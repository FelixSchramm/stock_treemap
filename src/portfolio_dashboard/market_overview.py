"""Public market overview for the start page: fixed symbols, no Sheet, no secrets.

Every symbol below was checked once against Yahoo's history metadata
(exchangeName, exchange time zone, currency); ``YFinanceProvider`` rejects each
response that differs, and the time zone is checked here. Index and sector-ETF
returns use the same exchange calendars and price engine as the Watchlist.
Values stay in their own currency or index points: nothing is converted or added.
Sector ETFs stand in for sector indices, which Yahoo does not carry reliably.
"""

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from exchange_calendars.exchange_calendar_xlon import XLONExchangeCalendar

from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.local_source import (
    _early_closes,
    _library_sessions,
    venue_calendars,
)
from portfolio_dashboard.market_data import (
    PriceHistory,
    PriceObservation,
    YFinanceProvider,
    _ticker,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    ProviderMapping,
    QuoteUnit,
    ValueStatus,
)
from portfolio_dashboard.price_periods import (
    PricePeriod,
    SessionCalendar,
    _target,
    price_change_percent,
    price_period_returns,
    session_calendar,
)
from portfolio_dashboard.refresh import PERIOD_KEY_TO_ENUM
from portfolio_dashboard.treemap import NOT_AVAILABLE, _german
from portfolio_dashboard.watchlist_quotes import PERIODS
from portfolio_dashboard.watchlist_refresh import session_running

NY, BERLIN = "America/New_York", "Europe/Berlin"
NOT_AVAILABLE_TEXT = "Marktdaten sind zurzeit nicht verfügbar. Später erneut versuchen."
SECTOR_NOTE = "Branchen über Sektor-ETFs (Select Sector SPDR bzw. iShares STOXX Europe 600) als Näherung."
INDEX_NOTE = "Indexstände in Punkten, ohne Währungsumrechnung."


@dataclass(frozen=True)
class MarketSymbol:
    """One checked Yahoo symbol; ``calendar`` None marks a 24-hour market."""

    name: str
    symbol: str
    group: str
    exchange: str  # Yahoo exchangeName
    currency: str
    timezone: str  # Yahoo exchangeTimezoneName
    calendar: str | None  # key of market_calendars()


WORLD_INDICES = (
    MarketSymbol("DAX", "^GDAXI", "Europa", "GER", "EUR", BERLIN, "GER"),
    MarketSymbol("MDAX", "^MDAXI", "Europa", "GER", "EUR", BERLIN, "GER"),
    # GER gives the STOXX indices their trading hours only, see DAILY_BAR_INDICES.
    MarketSymbol("Euro Stoxx 50", "^STOXX50E", "Europa", "ZRH", "EUR", "Europe/Zurich", "GER"),
    MarketSymbol("STOXX Europe 600", "^STOXX", "Europa", "ZRH", "EUR", "Europe/Zurich", "GER"),
    MarketSymbol("FTSE 100", "^FTSE", "Europa", "FGI", "GBP", "Europe/London", "LSE"),
    MarketSymbol("CAC 40", "^FCHI", "Europa", "PAR", "EUR", "Europe/Paris", "PAR"),
    MarketSymbol("SMI", "^SSMI", "Europa", "EBS", "CHF", "Europe/Zurich", "EBS"),
    MarketSymbol("S&P 500", "^GSPC", "Amerika", "SNP", "USD", NY, "NYQ"),
    MarketSymbol("Nasdaq 100", "^NDX", "Amerika", "NIM", "USD", NY, "NYQ"),
    MarketSymbol("Dow Jones", "^DJI", "Amerika", "DJI", "USD", NY, "NYQ"),
    MarketSymbol("Russell 2000", "^RUT", "Amerika", "WCB", "USD", NY, "NYQ"),
    MarketSymbol("Nikkei 225", "^N225", "Asien", "OSA", "JPY", "Asia/Tokyo", "JPX"),
    MarketSymbol("Hang Seng", "^HSI", "Asien", "HKG", "HKD", "Asia/Hong_Kong", "HKG"),
    MarketSymbol("KOSPI", "^KS11", "Asien", "KSC", "KRW", "Asia/Seoul", "KSC"),
    MarketSymbol("Nifty 50", "^NSEI", "Asien", "NSI", "INR", "Asia/Kolkata", "NSI"),
)
# Yahoo's daily bars of these indices follow no exchange calendar: there is one for 24 December 2026,
# when Xetra was closed, and none for some German trading days. Changes use the bars as they are.
DAILY_BAR_INDICES = frozenset({"^STOXX50E", "^STOXX"})
# Select Sector SPDR ETFs (NYSE Arca) for the eleven S&P 500 sectors.
US_SECTORS = tuple(
    MarketSymbol(name, symbol, "USA", "PCX", "USD", NY, "PCX")
    for name, symbol in (
        ("Technologie", "XLK"), ("Finanzen", "XLF"), ("Energie", "XLE"),
        ("Gesundheit", "XLV"), ("Industrie", "XLI"), ("Zyklischer Konsum", "XLY"),
        ("Basiskonsum", "XLP"), ("Versorger", "XLU"), ("Grundstoffe", "XLB"),
        ("Immobilien", "XLRE"), ("Kommunikation", "XLC"),
    )
)
# iShares STOXX Europe 600 sector ETFs on Xetra.
EUROPE_SECTORS = tuple(
    MarketSymbol(name, symbol, "Europa", "GER", "EUR", BERLIN, "GER")
    for name, symbol in (
        ("Banken", "EXV1.DE"), ("Telekommunikation", "EXV2.DE"), ("Technologie", "EXV3.DE"),
        ("Gesundheit", "EXV4.DE"), ("Automobile", "EXV5.DE"), ("Rohstoffe", "EXV6.DE"),
        ("Chemie", "EXV7.DE"), ("Bau & Material", "EXV8.DE"), ("Reisen & Freizeit", "EXV9.DE"),
        ("Öl & Gas", "EXH1.DE"), ("Finanzdienstleister", "EXH2.DE"),
        ("Nahrungsmittel & Getränke", "EXH3.DE"), ("Industriegüter", "EXH4.DE"),
        ("Versicherungen", "EXH5.DE"), ("Medien", "EXH6.DE"), ("Konsumgüter", "EXH7.DE"),
        ("Einzelhandel", "EXH8.DE"), ("Versorger", "EXH9.DE"), ("Immobilien", "EXI5.DE"),
    )
)
GROUPS = {
    "Weltindizes": WORLD_INDICES,
    "Branchen USA": US_SECTORS,
    "Branchen Europa": EUROPE_SECTORS,
}
ASSETS_GROUP = "Devisen & Rohstoffe"
# Currencies, commodities and crypto trade around the clock: change to the prior daily bar.
ASSETS = (
    MarketSymbol("EUR/USD", "EURUSD=X", "Devisen", "CCY", "USD", "Europe/London", None),
    MarketSymbol("Gold", "GC=F", "Rohstoffe", "CMX", "USD", NY, None),
    MarketSymbol("Öl (Brent)", "BZ=F", "Rohstoffe", "NYM", "USD", NY, None),
    MarketSymbol("Bitcoin", "BTC-EUR", "Krypto", "CCC", "EUR", "UTC", None),
)
SPARKLINES = ("DAX", "S&P 500")
# Börsenuhr: label, calendar key, exchange time zone.
CLOCK = (
    ("Tokio", "JPX", "Asia/Tokyo"),
    ("Hongkong", "HKG", "Asia/Hong_Kong"),
    ("Frankfurt", "GER", BERLIN),
    ("London", "LSE", "Europe/London"),
    ("New York", "NYQ", NY),
)
LONDON_HOURS = (time(8), time(16, 30))  # London Stock Exchange, Europe/London


@dataclass(frozen=True)
class MarketQuote:
    item: MarketSymbol
    percents: dict[str, Decimal | None]  # period label -> percent, None = NA
    price: Decimal | None = None
    current_date: date | None = None
    market_open: bool | None = None
    closes: tuple[tuple[date, Decimal], ...] = ()  # daily closes of the last year
    # period label -> date of the close the percent compares with, None = NA
    starts: dict[str, date | None] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)

    def percent(self, period: str) -> Decimal | None:
        return self.percents.get(period)

    def start(self, period: str) -> date | None:
        return self.starts.get(period)


@dataclass(frozen=True)
class VenueClock:
    label: str
    local_time: datetime
    status: str  # "offen", "Mittagspause", "geschlossen" or "unbekannt"


@dataclass(frozen=True)
class Breadth:
    up: int
    down: int
    quoted: int
    total: int
    best: MarketQuote | None
    worst: MarketQuote | None


def market_calendars(today: date) -> dict[str, SessionCalendar]:
    """``venue_calendars`` plus London, which only the overview uses."""
    calendars = venue_calendars(today)
    window = calendars["GER"]
    span = _library_sessions(XLONExchangeCalendar, window.first_day, window.last_day)
    if span is not None:
        calendars["LSE"] = session_calendar(
            span[0], *LONDON_HOURS, span[1], span[2], early_closes=_early_closes(span, *LONDON_HOURS)
        )
    return calendars


def _listing(item: MarketSymbol) -> VerifiedListing:
    # Technical registry key like the Watchlist's; carries no product identity.
    return VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id=f"market:{item.exchange}:{item.symbol}",
            trading_venue=item.exchange,
            quote_unit=QuoteUnit(item.currency, Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", item.symbol),
        ),
        equity_form=EquityForm.SHARE,
    )


def _close_period(closes, period: str) -> tuple[Decimal | None, date | None]:
    """Change since the last daily close on or before the period's target date, without a calendar.

    Used for 24-hour markets and ``DAILY_BAR_INDICES``.

    :param closes: Daily closes, oldest first.
    :param period: ``Woche``, ``Monat`` or ``Jahr``.
    :return: Percent and reference date, both None if the closes do not reach back that far.
    """
    day, last = closes[-1]
    target = _target(PERIOD_KEY_TO_ENUM[period], day)
    reference = next(((d, close) for d, close in reversed(closes) if d <= target), None)
    if reference is None or not reference[1]:
        return None, None
    return (last - reference[1]) / reference[1] * 100, reference[0]


def _last_year(closes, starts: dict[str, date | None]) -> tuple[tuple[date, Decimal], ...]:
    """Closes from the one-year reference close on: enough for every period's curve."""
    start = starts.get("Jahr") or _target(PricePeriod.YEAR, closes[-1][0])
    return tuple(point for point in closes if point[0] >= start)


def _fetch(
    item, now, calendars, ticker_factory, clock, asset_quotes=None, history_completer=None,
) -> MarketQuote:
    empty = MarketQuote(item, dict.fromkeys(PERIODS))
    calendar = calendars.get(item.calendar)
    if item.calendar is not None and calendar is None:
        return empty  # never invent sessions for a venue without a calendar
    try:
        listing = _listing(item)
        provider = YFinanceProvider(
            (listing,), ticker_factory=ticker_factory,
            clock=clock,
        )
        start = calendar.first_day if calendar else now.date() - timedelta(days=370)
        history = provider.history(listing.instrument, start, now.date() + timedelta(days=1))
        if history_completer is not None and calendar is not None and item.symbol not in DAILY_BAR_INDICES:
            key = (item.exchange, item.symbol, QuoteUnit(item.currency, Decimal(1)))
            history = history_completer(key, item.timezone, history, calendar)
        if history.status is not ValueStatus.AVAILABLE or history.exchange_timezone != item.timezone:
            return empty
        closes = tuple((point.session_date, point.close) for point in history.points)
        if calendar is None:
            day, last = closes[-1]
            change, reasons = None, {"Heute": "missing_reference_close"}
            entry = asset_quotes.get(item.symbol) if asset_quotes else None
            if entry is not None:
                observation, previous = entry
                observed = observation.valuation.provenance.observed_at
                if observed.astimezone(ZoneInfo(item.timezone)).date() == day:
                    last = observation.valuation.price
                    closes = (*closes[:-1], (day, last))
                    if previous is not None and previous.is_finite() and previous > 0:
                        change, reasons = price_change_percent(last, previous), {}
            percents, starts = {**empty.percents, "Heute": change}, {}
            for label in PERIODS[1:]:
                percents[label], starts[label] = _close_period(closes, label)
            return MarketQuote(
                item, percents, last, day, closes=_last_year(closes, starts),
                starts=starts, reasons=reasons,
            )
        if item.symbol in DAILY_BAR_INDICES:
            (_, previous), (day, last) = closes[-2:]
            change = (last - previous) / previous * 100 if previous else None
            percents, starts = {**empty.percents, "Heute": change}, {}
            for label in PERIODS[1:]:
                percents[label], starts[label] = _close_period(closes, label)
            return MarketQuote(item, percents, last, day, closes=_last_year(closes, starts), starts=starts)
        quote = (
            provider.latest_quote(listing.instrument)
            if session_running(calendar, item.timezone, now) else None
        )
        results = price_period_returns(history, quote, calendar, now)
        today = results[PricePeriod.TODAY]
        shown = next(
            (result for result in results.values() if result.current_price is not None),
            today,
        )
        periods = {label: results[PERIOD_KEY_TO_ENUM[label]] for label in PERIODS}
        starts = {label: result.reference_date if result.percent is not None else None
                  for label, result in periods.items()}
        return MarketQuote(
            item,
            {label: result.percent for label, result in periods.items()},
            shown.current_price,
            shown.current_date,
            today.market_open,
            _last_year(closes, starts),
            starts,
            {label: result.reason for label, result in periods.items() if result.reason},
        )
    except Exception:
        return empty


def load_quotes(
    symbols: Sequence[MarketSymbol],
    now: datetime,
    *,
    ticker_factory: Callable = _ticker,
    calendars: dict[str, SessionCalendar] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    asset_quotes: Mapping[str, tuple[PriceObservation, Decimal | None]] | None = None,
    history_completer: Callable[
        [tuple[str, str, QuoteUnit], str, PriceHistory, SessionCalendar], PriceHistory
    ] | None = None,
) -> tuple[MarketQuote, ...]:
    """One bounded request batch; a failing symbol becomes NA, never an error."""
    from portfolio_dashboard.fundamentals_provider import _quiet_provider_logs

    calendars = calendars if calendars is not None else market_calendars(now.date())
    with _quiet_provider_logs(), ThreadPoolExecutor(max_workers=8) as pool:
        return tuple(pool.map(
            lambda item: _fetch(
                item, now, calendars, ticker_factory, clock, asset_quotes, history_completer
            ),
            symbols,
        ))


def period_curve(quote: MarketQuote, period: str) -> tuple[tuple[date, Decimal], ...]:
    """Return dated closes from the period reference to the displayed quote."""
    start = quote.start(period)
    if start is None or quote.price is None or quote.current_date is None:
        return ()
    return (
        *((day, close) for day, close in quote.closes if start <= day < quote.current_date),
        (quote.current_date, quote.price),
    )


def price_label(quote: MarketQuote) -> str:
    """Current value as the market tiles show it: index points or the price in its currency."""
    if quote.price is None:
        return NOT_AVAILABLE
    symbol = quote.item.symbol
    if symbol.startswith("^"):  # every world index, no other symbol
        return f"{_german(quote.price, 2)} Pkt."
    unit = "" if symbol == "EURUSD=X" else f" {quote.item.currency}"
    return _german(quote.price, {"EURUSD=X": 4, "BTC-EUR": 0}.get(symbol, 2)) + unit


def market_clock(now: datetime, calendars: dict[str, SessionCalendar]) -> tuple[VenueClock, ...]:
    """Status of each ``CLOCK`` exchange at ``now`` in its own time; no data access."""
    result = []
    for label, key, timezone in CLOCK:
        local = now.astimezone(ZoneInfo(timezone))
        calendar = calendars.get(key)
        if calendar is None or not calendar.first_day <= local.date() <= calendar.last_day:
            status = "unbekannt"
        elif local.date() in calendar.sessions and calendar.open_time <= local.time() < calendar.close_on(local.date()):
            status = "Mittagspause" if calendar.in_break(local.time()) else "offen"
        else:
            status = "geschlossen"
        result.append(VenueClock(label, local, status))
    return tuple(result)


def breadth(quotes: Sequence[MarketQuote], period: str) -> Breadth:
    """Gainers, losers and extremes; NA values count as neither."""
    quoted = [q for q in quotes if q.percent(period) is not None]
    return Breadth(
        sum(q.percent(period) > 0 for q in quoted),
        sum(q.percent(period) < 0 for q in quoted),
        len(quoted),
        len(quotes),
        max(quoted, key=lambda q: q.percent(period), default=None),
        min(quoted, key=lambda q: q.percent(period), default=None),
    )
