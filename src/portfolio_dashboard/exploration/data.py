"""Yahoo and SEC snapshots for verified listings; no import-time I/O."""

import json
import re
from functools import partial
from importlib.metadata import version

import pandas as pd

from ..local_source import US_VENUE_HOURS
from .selection import Company

# Explicit FX conventions: series contains quote currency per USD, except EUR/GBP.
FX = {
    "EUR": ("EURUSD=X", False),
    "GBP": ("GBPUSD=X", False),
    "HKD": ("USDHKD=X", True),
    "JPY": ("USDJPY=X", True),
    "CHF": ("USDCHF=X", True),
    "CAD": ("USDCAD=X", True),
    "AUD": ("AUDUSD=X", False),
    "CNY": ("USDCNY=X", True),
    "SEK": ("USDSEK=X", True),
    "DKK": ("USDDKK=X", True),
    "NOK": ("USDNOK=X", True),
}


# Resources where an empty result is a valid answer rather than a failure.
EMPTY_IS_ANSWER = {"dividends"}
# Yahoo datasets that some listings lack for good, for example quarterly statements of companies that
# report every half-year: empty or 404 "no fundamentals" does not fail a run.
OPTIONAL_DATASETS = frozenset({
    "filings", "actions", "insiders", "recommendations", "holders", "major", "targets",
    "quarter_income", "quarter_cash", "earnings",
    "estimates", "revenue_estimates", "eps_trend", "eps_revisions",
})
# Yahoo industry keys start with the kind: "banks-regional", "insurance-life", "reit-office".
BLOCKED_INDUSTRIES = {
    "banks": "issuer_bank",
    "insurance": "issuer_insurer",
    "reit": "issuer_reit",
}
BENCHMARKS = {"SPY", "QQQ", "^GSPC", "^NDX"}


def extra_symbols(currencies):
    """Return the benchmark and FX histories needed by the selected currencies."""
    return sorted(BENCHMARKS | {FX[c][0] for c in set(currencies) | {"EUR"} if c in FX})


def dates(frame):
    """Normalize provider timestamps to their local trading day."""
    frame = frame.copy()
    frame.index = pd.to_datetime(frame.index).tz_localize(None).normalize()
    return frame.sort_index()


def currency_code(value):
    """Recognize an uppercase three-letter currency code."""
    return (
        value if isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) else None
    )


def sec_coverage_status(bundle: dict) -> str | None:
    """Return the SEC coverage reason for the listing in a live or demo snapshot."""
    from .. import edgar

    if bundle["exchange"] not in US_VENUE_HOURS:
        return edgar.STATUS_US_ONLY
    if bundle["equity_form"] == "adr":
        return edgar.STATUS_ADR_UNSUPPORTED
    # Without a verified form an ADR would look like a company without filings.
    if bundle["equity_form"] != "share":
        return edgar.STATUS_EQUITY_FORM_UNKNOWN
    return None


class DatasetUnavailable(ValueError):
    """An expected provider failure with a reason safe for storage and display."""


def fetch_info(stock, company):
    """Require provider metadata to match the verified equity and quote unit."""
    info = stock.info
    if (
        info.get("symbol") != company.symbol
        or info.get("quoteType") != "EQUITY"
        or info.get("exchange") != company.exchange
        or currency_code(info.get("currency")) != company.currency
        or company.scale != 1
    ):
        raise DatasetUnavailable("metadata_mismatch")
    return info


def fetch_history(stock):
    """Retrieve ten years of daily prices with unadjusted and adjusted closes."""
    frame = dates(stock.history(period="10y", auto_adjust=False, timeout=15)).dropna(subset=["Close"])
    if frame.empty:
        raise DatasetUnavailable("history_empty")
    return frame


def _is_no_fundamentals_404(error: BaseException) -> bool:
    """Recognize Yahoo's HTTP 404 answer saying no fundamentals exist for the symbol."""
    response = getattr(error, "response", None)
    if getattr(response, "status_code", None) != 404:
        return False
    text = getattr(response, "text", None)
    try:
        if isinstance(text, str):
            payload = json.loads(text)
        elif callable(getattr(response, "json", None)):
            payload = response.json()
        else:
            return False
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    summary = payload.get("quoteSummary")
    err = summary.get("error") if isinstance(summary, dict) else None
    if not isinstance(err, dict):
        return False
    return (
        err.get("code") == "Not Found"
        and isinstance(err.get("description"), str)
        and err["description"].startswith("No fundamentals data found for symbol:")
    )


def _dataset_value(name, read):
    """Reject missing resources except a valid empty dividend history."""
    try:
        value = read()
    except Exception as exc:
        if name in OPTIONAL_DATASETS and _is_no_fundamentals_404(exc):
            raise DatasetUnavailable("provider_empty") from None
        raise
    if value is None or (len(value) == 0 and name not in EMPTY_IS_ANSWER):
        raise DatasetUnavailable("provider_empty")
    return value


_DATASET_READS = {
    "income": lambda stock: stock.income_stmt,
    "quarter_income": lambda stock: stock.quarterly_income_stmt,
    "balance": lambda stock: stock.balance_sheet,
    "cash": lambda stock: stock.cashflow,
    "quarter_cash": lambda stock: stock.quarterly_cashflow,
    "earnings": lambda stock: stock.get_earnings_dates(limit=48),
    "dividends": lambda stock: stock.dividends,
    "targets": lambda stock: stock.analyst_price_targets,
    "recommendations": lambda stock: stock.recommendations,
    "actions": lambda stock: stock.upgrades_downgrades,
    "insiders": lambda stock: stock.insider_transactions,
    "holders": lambda stock: stock.institutional_holders,
    "major": lambda stock: stock.major_holders,
    "estimates": lambda stock: stock.earnings_estimate,
    "revenue_estimates": lambda stock: stock.revenue_estimate,
    "eps_trend": lambda stock: stock.eps_trend,
    "eps_revisions": lambda stock: stock.eps_revisions,
    "valuation": lambda stock: stock.get_valuation_measures(periods=None),
    "filings": lambda stock: stock.sec_filings,
}
DATASET_NAMES = tuple(_DATASET_READS)


def dataset_calls(stock):
    """Build independent, lazy read functions for the analysis datasets."""
    return {name: partial(_dataset_value, name, partial(read, stock))
            for name, read in _DATASET_READS.items()}


def fetch_options(stock, now, request=lambda read: read()):
    """Read expiries and the nearest distinct call chains for 7, 30 and 90 days."""
    stamp = pd.Timestamp(now).tz_convert("UTC").tz_localize(None)
    today = stamp.normalize()
    available = [expiry for expiry in request(lambda: stock.options)
                 if (pd.Timestamp(expiry) - today).days >= 7]
    chains = {}
    for horizon in (7, 30, 90):
        if not available:
            break
        expiry = min(available, key=lambda d: abs((pd.Timestamp(d) - stamp).days - horizon))
        available.remove(expiry)
        calls = request(lambda: stock.option_chain(expiry).calls)
        if calls is None:
            raise DatasetUnavailable("provider_empty")
        chains[expiry] = calls
    return chains


def fetch(company: Company, comparisons=(), *, sec_user_agent: str | None = None,
          ticker_factory=None, sleep=None, clock=lambda: pd.Timestamp.now(tz="UTC")):
    """Fetch only selected, metadata-checked listings and explicit US benchmarks.

    :param company: primary listing.
    :param comparisons: other listings for price comparisons.
    :param sec_user_agent: configured User-Agent for SEC filing events.
    :param ticker_factory: optional provider factory.
    :param sleep: optional pause hook called between provider requests.
    :param clock: snapshot time source.
    :return: snapshot of available data and resource-level errors.
    """
    if ticker_factory is None:
        import yfinance as yf

        ticker_factory = yf.Ticker

    started = False

    def request(read):
        """Apply optional spacing without changing interactive fetch defaults."""
        nonlocal started
        if started and sleep is not None:
            sleep(1)
        started = True
        return read()

    if company.reason or not company.symbol:
        raise ValueError("Yahoo-Zuordnung fehlt.")
    now = pd.Timestamp(clock()).tz_convert("UTC")
    selected = tuple({c.key: c for c in (company, *comparisons)}.values())
    if len(selected) > 4 or any(c.reason or not c.symbol for c in selected):
        raise ValueError("Ungültige Vergleichsauswahl.")
    if len({c.symbol for c in selected}) != len(selected):
        raise ValueError("Widersprüchliche Zuordnungen desselben Yahoo-Symbols.")
    bundle = {
        "retrieved_at": now.isoformat(),
        "version": version("yfinance"),
        "symbol": company.symbol,
        "name": company.name,
        "exchange": company.exchange,
        "equity_form": company.equity_form.value if company.equity_form else None,
        "comparison_symbols": tuple(c.symbol for c in selected),
        "names": {c.symbol: f"{c.name} ({c.symbol})" for c in selected},
        "currencies": {},
        "prices": {},
        "errors": {},
        "synthetic": False,
    }
    stocks = {}
    for item in selected:
        try:
            stock = ticker_factory(item.symbol)
            info = request(lambda: fetch_info(stock, item))
            frame = request(lambda: fetch_history(stock))
            bundle["prices"][item.symbol] = frame
            bundle["currencies"][item.symbol] = item.currency
            stocks[item.symbol] = stock
            if item.symbol == company.symbol:
                bundle["info"] = info
        except Exception:
            bundle["errors"][item.symbol] = (
                "n. v. – Kurse fehlen oder Yahoo-Metadaten passen nicht zur Sheet-Zuordnung."
            )
    if company.symbol not in stocks:
        return bundle
    status = sec_coverage_status(bundle)
    if status is None:
        from .. import edgar

        events, status = request(lambda: edgar.filing_events(company.symbol, sec_user_agent, now=now))
        if status is None:
            bundle["sec_events"] = events
    if status is not None:
        bundle["errors"]["sec_events"] = status
    for symbol in extra_symbols(bundle["currencies"].values()):
        try:
            stock = ticker_factory(symbol)
            bundle["prices"][symbol] = request(lambda: fetch_history(stock))
            if symbol in BENCHMARKS:
                bundle["currencies"][symbol] = "USD"
        except Exception:
            bundle["errors"][symbol] = (
                "n. v. – Benchmark- oder FX-Reihe nicht verfügbar."
            )
    stock = stocks[company.symbol]
    for name, read in dataset_calls(stock).items():
        try:
            bundle[name] = request(read)
        except Exception:  # noqa: BLE001
            bundle["errors"][name] = "Anbieterressource nicht verfügbar."

    try:
        bundle["options"] = fetch_options(stock, now, request)
    except Exception:
        bundle["errors"]["options"] = "n. v. – Optionsdaten nicht verfügbar."
    return bundle


def statement(bundle, name, columns):
    """Chronological reported amounts in financialCurrency; missing stays missing."""
    return bundle[name].reindex(columns).T.sort_index().dropna(how="all")


def prices(bundle, symbols=None, currency="EUR", total=True):
    """Explicit native currencies; past-only FX, maximum seven calendar days."""
    if currency not in ("EUR", "USD"):
        raise ValueError("Display currency must be EUR or USD")
    symbols = symbols if symbols is not None else bundle["comparison_symbols"]
    raw = bundle["prices"]
    result = {}
    for symbol in symbols:
        series = raw[symbol]["Adj Close" if total else "Close"].copy()
        series = series.where(series.gt(0) & series.lt(float("inf")))
        native = bundle["currencies"][symbol]

        def usd_per_unit(code):
            """Align known past exchange rates to the symbol’s trading days."""
            if code == "USD":
                return 1.0
            pair, inverse = FX[code]
            rate = raw[pair]["Close"].reindex(
                series.index, method="ffill", tolerance=pd.Timedelta(days=7)
            )
            rate = rate.where(rate.gt(0) & rate.lt(float("inf")))
            return 1 / rate if inverse else rate

        if native != currency:
            series = series * usd_per_unit(native) / usd_per_unit(currency)
        result[symbol] = series
    return pd.concat(result, axis=1)
