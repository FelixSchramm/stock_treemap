"""Stagger and persist the nightly Yahoo and EDGAR analysis datasets."""

import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import InvalidOperation
from functools import partial
from zoneinfo import ZoneInfo

import pandas as pd

from portfolio_dashboard import edgar
from portfolio_dashboard.exploration import data
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.fundamentals_normalization import (
    FAILURE_ACCESS_RESTRICTED,
    FAILURE_PROVIDER_ERROR,
    FAILURE_TIMEOUT,
)
from portfolio_dashboard.fundamentals_provider import (
    _quiet_provider_logs,
    classify_error,
    is_rate_limited,
)

from . import store
from .analysis_store import (
    bundle_metadata,
    save_dataset,
    save_history,
    selected_companies,
    weekly_refresh_due,
)

_LOG = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
_WEEKLY = {
    "income", "quarter_income", "balance", "cash", "quarter_cash", "earnings", "dividends",
    "estimates", "revenue_estimates", "eps_trend", "eps_revisions", "valuation", "edgar_fundamentals",
}
_PASSING_REASONS = frozenset({
    "yahoo_rate_limited",
    FAILURE_ACCESS_RESTRICTED,
    FAILURE_TIMEOUT,
    FAILURE_PROVIDER_ERROR,
})
_STEP = "analysis-data"


class _PhaseStopped(Exception):
    """The request budget or the consecutive throttle limit was exhausted."""


@dataclass
class _Requests:
    """Share the time and throttle budget across dataset requests."""

    clock: Callable[[], datetime]
    sleep: Callable[[float], None]
    deadline: datetime
    pause: float
    delay: float = 0
    throttles: int = 0

    def check_time(self):
        """Stop before the next request or write once the phase budget expires."""
        if self.clock() >= self.deadline:
            raise _PhaseStopped("analysis_time_budget")

    def __call__(self, read):
        """Pace one read, retrying a throttle once within the shared budget."""
        for attempt in range(2):
            self.check_time()
            if self.delay:
                remaining = (self.deadline - self.clock()).total_seconds()
                if remaining > 0:
                    self.sleep(min(self.delay, remaining))
                self.check_time()
            self.delay = self.pause
            with _quiet_provider_logs():
                try:
                    value = read()
                except Exception as exc:
                    if not is_rate_limited(exc):
                        self.throttles = 0
                        raise
                    self.throttles += 1
                    if self.throttles >= 5:
                        raise _PhaseStopped("yahoo_throttle_limit") from None
                    if attempt:
                        raise data.DatasetUnavailable("yahoo_rate_limited") from None
                    self.delay = max(self.pause, 60)
                else:
                    self.throttles = 0
                    self.check_time()
                    return value


def _sec_events(symbol, user_agent, request):
    """Load submissions using the existing SEC filing events loader."""
    events, status = edgar.filing_events(symbol, user_agent, now=request.clock(), require_access=request.check_time)
    if status is not None:
        raise data.DatasetUnavailable(status)
    return events


def _sec_fundamentals(client, symbol, *, for_valuation=False):
    """Normalize the verified SEC entity's company-wide facts via #149 and #150.

    :param client: SEC client.
    :param symbol: exchange ticker of a US listing.
    :param for_valuation: keep only the newest unambiguous consecutive years.
    :return: normalized company facts.
    """
    fetch = client.fetch(symbol)
    if fetch.status is not None:
        raise data.DatasetUnavailable(fetch.status)
    result = edgar.normalize_company_facts(
        fetch, issuer_id=f"SEC:{fetch.cik}", consolidation_scope="SEC company facts",
        for_valuation=for_valuation,
    )
    if result.status is not None:
        raise data.DatasetUnavailable(result.status)
    return result


def _record_reason(db, key, name, read, *, day, clock, metadata=None):
    """Fetch independently, commit a valid result, or record a sanitized reason.

    :return: ``None`` when stored, otherwise the recorded failure reason.
    """
    try:
        value = read()
        if name == "earnings" and (
            not isinstance(value, pd.DataFrame) or not isinstance(value.index, pd.DatetimeIndex)
        ):
            raise data.DatasetUnavailable("provider_unexpected_schema")
        stamp = clock()
        with db:
            if name == "prices":
                save_history(db, key, value, stamp)
                if metadata is not None:
                    save_dataset(db, key, "bundle", metadata | {"retrieved_at": stamp.isoformat()}, day, stamp)
            else:
                save_dataset(db, key, name, value, day, stamp)
    except (_PhaseStopped, sqlite3.Error):
        raise
    except data.DatasetUnavailable as exc:
        reason = str(exc)
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        reason = "provider_unexpected_schema"
    except Exception as exc:
        # Provider exception text can contain private data.
        reason = classify_error(exc)
    else:
        return None
    with db:
        store.record_fetch_failure(db, key, name, clock(), reason)
    return reason


def _record(db, key, name, read, *, day, clock, metadata=None):
    """Fetch and store one dataset, returning whether the read succeeded."""
    return _record_reason(db, key, name, read, day=day, clock=clock, metadata=metadata) is None


def _log_company(fetched, skipped, failed):
    """Log one company's dataset names without exposing the listing identity."""
    _LOG.info("Analyseabruf · geladen=%s · übersprungen=%s · fehlgeschlagen=%s",
              ",".join(fetched), ",".join(skipped), ",".join(failed))


def _weekly_catch_up_due(db, key, name, day):
    """Return True when a weekly dataset should be retried or filled outside its regular day.

    :param db: SQLite master store connection.
    :param key: company key.
    :param name: dataset name in ``_WEEKLY``.
    :param day: Berlin calendar date of the run.
    :return: whether to fetch the dataset now.
    """
    attempt = store.latest_fetch(db, key, name)
    if attempt is None:
        return True
    if attempt.status != "ok" and attempt.reason in _PASSING_REASONS:
        return True
    # Use the Berlin calendar day so late-UTC attempts do not age a day early.
    return (day - attempt.attempted_at.astimezone(_BERLIN).date()).days >= 7


def _fetch_order(db, company):
    """Order Depot companies first, then never-attempted and oldest ``info`` attempts.

    :param db: SQLite master store connection.
    :param company: registered company record.
    :return: sort key tuple placing Depot and longest-waiting shares first.
    """
    attempt = store.latest_fetch(db, company.key, "info")
    return (
        "depot" not in company.sources,
        attempt is not None,
        attempt.attempted_at if attempt is not None else None,
        company.key,
    )


def _refresh_company(db, company, *, ticker_factory, request, day, user_agent, sec_client):
    """Refresh independent resources only after verifying the registered listing."""
    key, symbol = company.key, company.yahoo_symbol
    listing = Company(company.name, symbol, company.exchange, company.currency, (), key, company.scale)
    fetched, failed = [], []
    planned = ("info", "prices", *data.DATASET_NAMES, "options", "sec_events", "edgar_fundamentals")
    record = partial(_record_reason, db, key, day=day, clock=request.clock)
    weekly = weekly_refresh_due(db, key, day)
    stock = None

    def info():
        """Create the Yahoo ticker lazily so factory failures share the fetch policy."""
        nonlocal stock
        if not symbol or company.scale != 1 or not company.exchange or not company.currency:
            raise data.DatasetUnavailable("unverified_listing")
        # A failed get_info can leave yfinance's one-shot info flag set.
        stock = ticker_factory(symbol)
        return data.fetch_info(stock, listing)

    def fetch(name, read, *, metadata=None):
        """Record outcome for the company's single summary line."""
        reason = record(name, read, metadata=metadata)
        if reason is None:
            fetched.append(name)
        elif not (name in data.OPTIONAL_DATASETS and reason == "provider_empty"):
            # Some listings genuinely lack optional Yahoo datasets.
            failed.append(name)
        return reason is None

    try:
        if not fetch("info", lambda: request(info)):
            return False
        metadata = bundle_metadata(company, request.clock())
        coverage = metadata["errors"].get("sec_events")
        if not user_agent and coverage is None:
            metadata["errors"]["sec_events"] = edgar.STATUS_USER_AGENT_MISSING
        fetch("prices", lambda: request(lambda: data.fetch_history(stock)), metadata=metadata)
        calls = {name: partial(request, read) for name, read in data.dataset_calls(stock).items()}
        calls["options"] = lambda: data.fetch_options(stock, request.clock(), request)
        if user_agent and coverage is None:
            calls["sec_events"] = lambda: request(lambda: _sec_events(symbol, user_agent, request))
        # Company facts do not depend on the equity form, so an unverified one keeps them.
        if user_agent and coverage in (None, edgar.STATUS_EQUITY_FORM_UNKNOWN):
            calls["edgar_fundamentals"] = lambda: request(lambda: _sec_fundamentals(sec_client, symbol))
        for name, read in calls.items():
            if name in _WEEKLY and not weekly and not _weekly_catch_up_due(db, key, name, day):
                continue
            fetch(name, read)
        return not failed
    finally:
        skipped = [name for name in planned if name not in fetched and name not in failed]
        _log_company(fetched, skipped, failed)


def refresh_analysis_data(db, started, *, ticker_factory=None, sleep=time.sleep,
                          clock=lambda: datetime.now(UTC), pause=1, sec_user_agent=None,
                          only=None, limit=None):
    """Return True for a complete analysis phase, False if any data is stale or deferred."""
    if ticker_factory is None:
        import yfinance as yf

        previous = yf.config.debug.hide_exceptions
        yf.config.debug.hide_exceptions = False
        try:
            return refresh_analysis_data(
                db, started, ticker_factory=yf.Ticker, sleep=sleep, clock=clock, pause=pause,
                sec_user_agent=sec_user_agent, only=only, limit=limit,
            )
        finally:
            yf.config.debug.hide_exceptions = previous

    companies = selected_companies(db, only, limit)
    if not companies:
        return True
    companies = sorted(companies, key=partial(_fetch_order, db))
    day = started.astimezone(_BERLIN).date()
    request = _Requests(clock, sleep, clock() + timedelta(hours=3), pause)
    sec_client = edgar.EdgarClient(sec_user_agent, clock=clock, require_access=request.check_time)
    extra = data.extra_symbols(c.currency for c in companies)
    complete = True
    for i, company in enumerate(companies):
        try:
            if i:
                request.delay = max(request.delay, 2)
            ok = _refresh_company(db, company, ticker_factory=ticker_factory, request=request,
                                  day=day, user_agent=sec_user_agent, sec_client=sec_client)
            complete = complete and ok
        except _PhaseStopped as exc:
            with db:
                for pending in companies[i:]:
                    store.record_fetch_failure(db, pending.key, _STEP, clock(), str(exc), rate_limited=True)
            for _ in companies[i + 1:]:
                _log_company((), (_STEP,), ())
            return False
    for i, symbol in enumerate(extra):
        try:
            ok = _record(db, symbol, "prices",
                         lambda: request(lambda: data.fetch_history(ticker_factory(symbol))),
                         day=day, clock=clock)
            complete = complete and ok
        except _PhaseStopped as exc:
            with db:
                for pending in extra[i:]:
                    store.record_fetch_failure(db, pending, "prices", clock(), str(exc), rate_limited=True)
            return False
    return complete
