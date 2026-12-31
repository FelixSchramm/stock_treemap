"""Facts worker of the ad-hoc analysis (#340): one public snapshot per filed ticker.

``run_facts`` takes the open ``facts`` jobs of ``backend.adhoc``, checks the listing against
the provider's own metadata, loads public data through ``exploration.data`` and the SEC
client and stores the fact bundle for the originating session. It needs neither the master
database nor the Sheet nor R2, and it registers no listing. Invocation, result and failure
codes: ``docs/ADHOC_ANALYSIS.md``.
"""

import logging
import re
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal

from portfolio_dashboard import edgar
from portfolio_dashboard.analysis_bundle import build_bundle
from portfolio_dashboard.analysis_session import HARD_BLOCKS, encode_statements
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS, AdhocStore
from portfolio_dashboard.backend.analysis_data import _sec_fundamentals
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.exploration import data
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.fundamentals_provider import is_rate_limited
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.local_source import US_VENUE_HOURS
from portfolio_dashboard.value_facts import build_value_facts
from portfolio_dashboard.watchlist_sheet import EXCHANGES

_LOG = logging.getLogger(__name__)

# Code -> (reported status, German reason). ``rejected`` means that the listing is unsuitable.
FAILURES = {
    "adhoc_not_equity": ("rejected", "Nicht unterstützt: Die Ad-hoc-Analyse gilt nur für Aktien."),
    "adhoc_identity_mismatch": ("rejected", "Der Anbieter meldet zu diesem Kürzel ein anderes Wertpapier."),
    "adhoc_unknown_venue": ("rejected", "Der Börsenplatz ist unbekannt oder wird nicht unterstützt."),
    "adhoc_unknown_currency": ("rejected", "Die Handelswährung ist unbekannt oder passt nicht zum Börsenplatz."),
    "adhoc_data_unavailable": ("failed", "Für dieses Kürzel sind keine Daten verfügbar."),
    "yahoo_rate_limited": (
        "failed",
        "Der Datenanbieter hat den Abruf vorübergehend gedrosselt (zu viele Anfragen). "
        "Bitte später erneut versuchen.",
    ),
    "interrupted": ("failed", "Der Datenabruf wurde unterbrochen."),
}
_CURRENCIES = {"USD", *data.FX, *(currency for _, _, currency in EXCHANGES.values() if currency)}
_ADR_NAME = re.compile(r"\b(?:ADR|ADS|GDR)S?\b|\bDEPOSITARY\b", re.IGNORECASE)


class _Failure(Exception):
    """End of a job without a result; the only argument is a code from ``FAILURES``."""


def _listing(ticker: str, info: Mapping) -> Company:
    """Accept only an equity whose metadata name the ticker, a known venue and its currency.

    :param ticker: Normalized ticker of the request.
    :param info: Yahoo metadata of that ticker.
    :return: Temporary listing. Its equity form stays open: metadata prove no common share.
    """
    symbol, exchange = info.get("symbol"), info.get("exchange")
    if not symbol:
        raise _Failure("adhoc_data_unavailable")
    if symbol != ticker:
        raise _Failure("adhoc_identity_mismatch")
    if info.get("quoteType") != "EQUITY":
        raise _Failure("adhoc_not_equity")
    if exchange not in EXCHANGES:
        raise _Failure("adhoc_unknown_venue")
    currency = data.currency_code(info.get("currency"))
    if currency not in _CURRENCIES or EXCHANGES[exchange][2] not in (None, currency):
        raise _Failure("adhoc_unknown_currency")
    names = f"{info.get('longName')} {info.get('shortName')}"
    form = EquityForm.ADR if _ADR_NAME.search(names) else None
    return Company(ticker, ticker, exchange, currency, ("ad hoc",), ticker, Decimal(1), form)


def _dcf_block(company: Company, info: Mapping) -> str | None:
    """Say why the metadata rule out a cash flow valuation; unknown counts as ruled out.

    :param company: Accepted listing.
    :param info: Yahoo metadata of the listing.
    :return: Code from ``DCF_BLOCKS``, or ``None`` for a listing without such a sign.
    """
    if company.equity_form is EquityForm.ADR:
        return "listing_adr"
    industry, sector = info.get("industryKey"), info.get("sectorKey")
    if not industry or not sector:
        return "issuer_kind_unknown"
    if block := data.BLOCKED_INDUSTRIES.get(industry.split("-")[0]):
        return block
    if sector == "financial-services":
        return "issuer_kind_unknown"
    # Yahoo rarely marks an ADR, but its issuer is always foreign.
    if company.exchange in US_VENUE_HOURS and info.get("country") != "United States":
        return "listing_adr_possible"
    return None


def _statements(stock: object, analysis: Mapping, sleep: Callable[[float], None]) -> str | None:
    """Keep the raw annual statements, from which a session may build its report (#342).

    :param stock: Provider object of the accepted listing.
    :param analysis: Loaded snapshot; only the dated share counts are requested in addition.
    :param sleep: Pause before that request.
    :return: Stored form, or ``None`` if the statements or the dated share counts are unusable.
    """
    sleep(1)
    try:
        shares = stock.get_shares_full()
    except Exception as exc:
        _LOG.warning("Ad-hoc-Aktienzahl nicht verfügbar (%s).", type(exc).__name__)
        return None
    return encode_statements(analysis, shares)


class _RateLimitProxy:
    """Wrap a Yahoo ticker object so throttling inside ``data.fetch`` is preserved."""

    def __init__(self, target: object, state: list[bool]) -> None:
        """Keep the underlying ticker and shared ``[throttled]`` flag."""
        self._target = target
        self._state = state

    def _guard(self, read: Callable[[], object]) -> object:
        """Run ``read`` unless already throttled, recording provider rate limits."""
        if self._state[0]:
            raise RuntimeError("rate_limited")
        try:
            return read()
        except Exception as exc:
            if is_rate_limited(exc):
                self._state[0] = True
            raise

    @property
    def info(self) -> dict:
        """Read provider metadata through the rate-limit guard."""
        return self._guard(lambda: self._target.info)  # type: ignore[return-value]

    def history(self, *args, **kwargs):
        """Read daily price history through the rate-limit guard."""
        return self._guard(lambda: self._target.history(*args, **kwargs))

    def get_shares_full(self, *args, **kwargs):
        """Read dated share counts through the rate-limit guard."""
        return self._guard(lambda: self._target.get_shares_full(*args, **kwargs))

    def get_valuation_measures(self, *args, **kwargs):
        """Read historical valuation measures through the rate-limit guard."""
        return self._guard(lambda: self._target.get_valuation_measures(*args, **kwargs))

    def __getattr__(self, name: str) -> object:
        """Expose remaining dataset attributes with rate-limit detection."""
        if self._state[0]:
            raise RuntimeError("rate_limited")
        try:
            attr = getattr(self._target, name)
        except Exception as exc:
            if is_rate_limited(exc):
                self._state[0] = True
            raise
        if callable(attr):
            return lambda *args, **kwargs: self._guard(lambda: attr(*args, **kwargs))
        return attr


def _facts(
    ticker: str, *, ticker_factory: Callable, sec_client: edgar.EdgarClient, sec_user_agent: str | None,
    sleep: Callable[[float], None], clock: Callable[[], datetime],
    include_value_facts: bool = False,
) -> dict[str, object]:
    """Load one listing and build its result; nothing is kept outside the return value."""
    throttled = [False]

    def wrapped_factory(symbol: str) -> _RateLimitProxy:
        """Wrap every ticker created during this job to preserve throttling errors."""
        return _RateLimitProxy(ticker_factory(symbol), throttled)

    stock = wrapped_factory(ticker)
    info = stock.info or {}
    company = _listing(ticker, info)
    analysis = data.fetch(
        company, sec_user_agent=sec_user_agent,
        sleep=lambda seconds: None if throttled[0] else sleep(seconds),
        clock=clock,
        # The checked ticker again: it keeps its metadata, so they are not requested twice.
        ticker_factory=lambda symbol: stock if symbol == ticker else wrapped_factory(symbol),
    )
    if throttled[0]:
        raise _Failure("yahoo_rate_limited")
    if ticker not in analysis["prices"]:
        raise _Failure("adhoc_data_unavailable")
    errors = analysis["errors"]
    block = _dcf_block(company, info)
    if block is not None:
        errors["reverse_dcf"] = block
    company_facts = None
    # As in the nightly run (#261): company facts need no equity form, but never cover an ADR.
    coverage = data.sec_coverage_status(analysis)
    if coverage in (None, edgar.STATUS_EQUITY_FORM_UNKNOWN):
        try:
            # The years a report set would use: two periods with one end date would share a fact id.
            company_facts = _sec_fundamentals(sec_client, ticker, for_valuation=True)
        except data.DatasetUnavailable as exc:
            errors["edgar_fundamentals"] = str(exc)
    else:
        errors["edgar_fundamentals"] = coverage
    code = block or "identity_unconfirmed"
    now = clock()
    valuation = {"code": code, "reason": DCF_BLOCKS[code]}
    statements = None if code in HARD_BLOCKS else _statements(stock, analysis, sleep)
    if throttled[0]:
        raise _Failure("yahoo_rate_limited")
    result: dict[str, object] = {
        "bundle": build_bundle(
            analysis, None, None, None, analysis.get("sec_events"), as_of=now, company_facts=company_facts,
        ),
        "statements": statements,
        "valuation": valuation,
    }
    if include_value_facts:
        result["value_facts"] = build_value_facts(
            analysis,
            as_of=now,
            source_kind="fresh_load",
            valuation_block=valuation,
            company_facts=company_facts,
        )
    return result


def run_facts(
    store: AdhocStore,
    *,
    sec_user_agent: str | None = None,
    ticker_factory: Callable | None = None,
    sec_client: edgar.EdgarClient | None = None,
    sleep: Callable[[float], None] = time.sleep,
    include_value_facts: bool = False,
) -> int:
    """Delete expired files, then process every open ``facts`` job once, oldest first.

    :param store: Files of the ad-hoc requests; its clock dates the facts.
    :param sec_user_agent: ``SEC_USER_AGENT``; without it no SEC request is made.
    :param ticker_factory: Yahoo ticker by symbol; ``None`` uses yfinance.
    :param sec_client: Client of the SEC company facts; ``None`` builds one.
    :param sleep: Pause between Yahoo requests.
    :param include_value_facts: Attach the unified MCP ``value_facts`` payload to results.
    :return: Number of processed jobs; 0 if another worker is running.
    """
    store.cleanup()
    if not store.pending():
        return 0
    if ticker_factory is None:
        import yfinance as yf

        # yfinance keeps a file of every symbol it looked up; here it ends with the run.
        with tempfile.TemporaryDirectory(prefix="adhoc-facts-") as scratch:
            yf.set_tz_cache_location(scratch)
            return run_facts(
                store, sec_user_agent=sec_user_agent, ticker_factory=yf.Ticker, sec_client=sec_client,
                sleep=sleep, include_value_facts=include_value_facts,
            )
    if sec_client is None:
        sec_client = edgar.EdgarClient(sec_user_agent, clock=store.now)
    done = 0
    try:
        with backend_lock(store.root / "facts"):
            for job in store.pending():
                if job.kind != "facts":
                    continue
                done += 1
                try:
                    # We hold the lock, so the process that reported this state is gone.
                    if store.status(job.id) is not None:
                        raise _Failure("interrupted")
                    # False: it expired while an earlier job was running.
                    if store.report(job.id, "running"):
                        store.finish(job.id, _facts(
                            job.ticker, ticker_factory=ticker_factory, sec_client=sec_client,
                            sec_user_agent=sec_user_agent, sleep=sleep, clock=store.now,
                            include_value_facts=include_value_facts,
                        ))
                except Exception as exc:
                    if isinstance(exc, _Failure):
                        code = str(exc)
                    elif is_rate_limited(exc):
                        code = "yahoo_rate_limited"
                    else:
                        code = "adhoc_data_unavailable"
                    if not isinstance(exc, _Failure):
                        # Only the type: the text can name the listing or quote the provider.
                        _LOG.warning("Ad-hoc-Datenabruf fehlgeschlagen (%s).", type(exc).__name__)
                    status, reason = FAILURES[code]
                    store.report(job.id, status, reason=reason, code=code)
    except TimeoutError:
        return done
    return done
