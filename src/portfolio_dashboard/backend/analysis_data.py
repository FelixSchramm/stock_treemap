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
from portfolio_dashboard.fundamentals_provider import (
    _quiet_provider_logs,
    classify_error,
    is_rate_limited,
)

from . import store
from .analysis_store import bundle_metadata, load_dataset, save_dataset, save_history

_LOG = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
_WEEKLY = {
    "income", "quarter_income", "balance", "cash", "quarter_cash", "earnings", "dividends",
    "estimates", "revenue_estimates", "eps_trend", "eps_revisions", "valuation", "edgar_fundamentals",
}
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


def _due_for_weekly(db, key, day):
    """Use the Berlin run day and the provider's local earnings calendar date."""
    if day.weekday() == 6:
        return True
    earnings = load_dataset(db, key, "earnings")
    yesterday = day - timedelta(days=1)
    return earnings is not None and any(
        pd.notna(stamp) and stamp.date() == yesterday for stamp in earnings.index
    )


def _sec_events(symbol, user_agent, request):
    """Load submissions using the existing SEC filing events loader."""
    events, status = edgar.filing_events(symbol, user_agent, now=request.clock(), require_access=request.check_time)
    if status is not None:
        raise data.DatasetUnavailable(status)
    return events


def _sec_fundamentals(client, symbol):
    """Normalize the verified SEC entity's company-wide facts via #149 and #150."""
    fetch = client.fetch(symbol)
    if fetch.status is not None:
        raise data.DatasetUnavailable(fetch.status)
    result = edgar.normalize_company_facts(
        fetch, issuer_id=f"SEC:{fetch.cik}", consolidation_scope="SEC company facts",
    )
    if result.status is not None:
        raise data.DatasetUnavailable(result.status)
    return result


def _record(db, key, name, read, *, day, clock, metadata=None):
    """Fetch independently, commit a valid result, or record a sanitized reason."""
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
        return True
    with db:
        store.record_fetch_failure(db, key, name, clock(), reason)
    return False


def _log_company(fetched, skipped, failed):
    """Log one company's dataset names without exposing the listing identity."""
    _LOG.info("Analyseabruf · geladen=%s · übersprungen=%s · fehlgeschlagen=%s",
              ",".join(fetched), ",".join(skipped), ",".join(failed))


def _refresh_company(db, company, *, ticker_factory, request, day, user_agent, sec_client):
    """Refresh independent resources only after verifying the registered listing."""
    key, symbol = company.key, company.yahoo_symbol
    listing = Company(company.name, symbol, company.exchange, company.currency, (), key, company.scale)
    fetched, failed = [], []
    planned = ("info", "prices", *data.DATASET_NAMES, "options", "sec_events", "edgar_fundamentals")
    record = partial(_record, db, key, day=day, clock=request.clock)
    weekly = _due_for_weekly(db, key, day)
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
        ok = record(name, read, metadata=metadata)
        (fetched if ok else failed).append(name)
        return ok

    try:
        if not fetch("info", lambda: request(info)):
            return False
        metadata = bundle_metadata(company, request.clock())
        if not user_agent and "sec_events" not in metadata["errors"]:
            metadata["errors"]["sec_events"] = edgar.STATUS_USER_AGENT_MISSING
        fetch("prices", lambda: request(lambda: data.fetch_history(stock)), metadata=metadata)
        calls = {name: partial(request, read) for name, read in data.dataset_calls(stock).items()}
        calls["options"] = lambda: data.fetch_options(stock, request.clock(), request)
        if user_agent and "sec_events" not in metadata["errors"]:
            calls["sec_events"] = lambda: request(lambda: _sec_events(symbol, user_agent, request))
            calls["edgar_fundamentals"] = lambda: request(lambda: _sec_fundamentals(sec_client, symbol))
        for name, read in calls.items():
            if name in _WEEKLY and not weekly:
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

    companies = tuple(c for c in store.list_companies(db) if only is None or c.key == only)[:limit]
    if only is not None and not companies:
        raise ValueError("Unknown company key")
    if not companies:
        return True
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
