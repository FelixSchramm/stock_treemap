"""Index constituents with Yahoo prices and market caps; session-local, read-only loading.

A reader (``index_members.FixedIndexReader``) declares the constituents, Yahoo supplies
checked identity/currency metadata. Returns use the same exchange calendars and price
engine as the Watchlist. Company market caps are not free-float weights or official
index weights. Different currencies are never added or compared as if they were the
same unit.
"""

import re
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from portfolio_dashboard.local_source import venue_calendars
from portfolio_dashboard.market_data import (
    PriceHistory,
    YFinanceProvider,
    drop_broken_yahoo_cookie,
)
from portfolio_dashboard.models import QuoteUnit
from portfolio_dashboard.price_periods import SessionCalendar
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.watchlist_quotes import WatchlistEntry, WatchlistEntryStatus
from portfolio_dashboard.watchlist_refresh import (
    _provider_entry,
    session_running,
    watchlist_listing,
)
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    EXCHANGES,
    parse_watchlist_rows,
)

PROVIDER_FAILURE_NOTE = "NA · Yahoo-Daten zurzeit nicht verfügbar"
INFO_KEYS = ("symbol", "quoteType", "currency", "exchange", "exchangeTimezoneName", "marketCap")


class IndexSourceError(ValueError):
    """Only neutral, displayable messages; never transport details."""


@dataclass(frozen=True, repr=False)
class Constituent:
    name: str
    symbol: str | None
    note: str | None = None


@dataclass(frozen=True, repr=False)
class IndexRow:
    constituent: Constituent
    quote: WatchlistEntry | None = None
    market_cap: Decimal | None = None
    currency: str | None = None
    note: str | None = None

    def percent(self, period: str) -> Decimal | None:
        return self.quote.period(period).percent if self.quote is not None else None

    def status(self, period: str) -> str:
        """:return: Source or gap note of the member table, the same in both apps."""
        status = self.note or "Yahoo Finance"
        if self.percent(period) is None:
            status += " · NA für diesen Zeitraum"
        return status


@dataclass(frozen=True, repr=False)
class IndexBundle:
    name: str
    rows: tuple[IndexRow, ...]
    fetched_at: datetime
    available: bool = True
    warning: str | None = None

    @property
    def cap_currency(self) -> str | None:
        currencies = {r.currency for r in self.rows if r.market_cap is not None}
        return next(iter(currencies)) if len(currencies) == 1 else None

    @property
    def total_cap(self) -> Decimal | None:
        if self.cap_currency is None:
            return None
        return sum((r.market_cap for r in self.rows if r.market_cap is not None), Decimal(0))


@dataclass(frozen=True)
class IndexMove:
    """The member name and return shown for an index extreme."""

    name: str
    percent: Decimal


@dataclass(frozen=True)
class IndexPeriodKpis:
    """Constituent coverage and extremes for one period."""

    quoted: int
    winner: IndexMove | None
    loser: IndexMove | None


@dataclass(frozen=True)
class IndexTile:
    """A treemap input referencing a member by position in the bundle."""

    row: int
    size: Decimal
    share: Decimal | None


def money_label(value: Decimal | None, currency: str | None) -> str:
    """:return: Amount scaled to Mio./Mrd./Bio. with its currency, ``NA`` without a value."""
    if value is None:
        return "NA"
    for scale, suffix in ((Decimal("1e12"), "Bio."), (Decimal("1e9"), "Mrd."), (Decimal("1e6"), "Mio.")):
        if value >= scale:
            return f"{value / scale:.2f}".replace(".", ",") + f" {suffix} {currency}"
    return f"{value:.2f}".replace(".", ",") + f" {currency}"


def index_period_kpis(bundle: IndexBundle, period: str) -> IndexPeriodKpis:
    """Count quoted members and select the largest gain and loss, if any."""
    moves = [IndexMove(row.constituent.name, percent) for row in bundle.rows
             if (percent := row.percent(period)) is not None]
    return IndexPeriodKpis(
        len(moves),
        max((move for move in moves if move.percent > 0), key=lambda move: move.percent, default=None),
        min((move for move in moves if move.percent < 0), key=lambda move: move.percent, default=None),
    )


def index_tiles(bundle: IndexBundle) -> tuple[IndexTile, ...]:
    """Size by comparable market caps, or assign equal sizes without them."""
    total = bundle.total_cap
    if total is None:
        return tuple(IndexTile(i, Decimal(1), None) for i in range(len(bundle.rows)))
    return tuple(
        IndexTile(i, row.market_cap, row.market_cap / total * 100)
        for i, row in enumerate(bundle.rows) if row.market_cap is not None
    )


def _positive(value) -> Decimal | None:
    if isinstance(value, (str, bool)) or value is None:
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number > 0 else None
    except (ValueError, InvalidOperation):
        return None


def _ticker(symbol):
    import yfinance

    drop_broken_yahoo_cookie()
    return yfinance.Ticker(symbol)


class IndexMarketData:
    """Bounded per-symbol requests; no country, exchange or currency inference."""

    def __init__(
        self,
        ticker_factory=_ticker,
        *,
        cache_info=False,
        clock=lambda: datetime.now(UTC),
        history_completer: Callable[
            [tuple[str, str, QuoteUnit], str, PriceHistory, SessionCalendar], PriceHistory
        ] | None = None,
    ):
        self._ticker = ticker_factory
        self._clock = clock
        self._history_completer = history_completer
        # Identity and market cap change at most daily; prices are fetched on every
        # load. With ``cache_info`` the info fields are kept per UTC day, but only
        # after they passed the identity, venue and market-cap checks.
        self._infos = {} if cache_info else None

    def _info(self, ticker, symbol: str, day) -> tuple[object, bool]:
        """:return: (info, True if it came from the daily cache)."""
        cached = self._infos.get(symbol) if self._infos is not None else None
        if cached is not None and cached[0] == day:
            return cached[1], True
        return ticker.get_info(), False

    def _remember(self, symbol: str, day, info: Mapping) -> None:
        """Keep only checked, complete answers; throttled partial ones are retried."""
        if self._infos is not None:
            self._infos[symbol] = (day, {key: info.get(key) for key in INFO_KEYS})

    def fetch(self, constituent: Constituent, now: datetime, calendars) -> IndexRow:
        if constituent.note or not constituent.symbol:
            return IndexRow(constituent, note=constituent.note)
        try:
            ticker = self._ticker(constituent.symbol)
            info, cached = self._info(ticker, constituent.symbol, now.date())
            if not isinstance(info, Mapping) or (
                info.get("symbol") != constituent.symbol or info.get("quoteType") != "EQUITY"
                or not isinstance(info.get("currency"), str)
                or not re.fullmatch(r"[A-Z]{3}", info["currency"])
                or not isinstance(info.get("exchange"), str) or not info["exchange"]
            ):
                return IndexRow(constituent, note="NA · Yahoo-Zuordnung nicht bestätigt")
            currency, exchange = info["currency"], info["exchange"]
            cap = _positive(info.get("marketCap"))
            row = IndexRow(constituent, market_cap=cap, currency=currency)
            if exchange not in EXCHANGES or exchange not in calendars:
                return replace(row, note="NA · Kursverlauf für diesen Handelsplatz wird noch angebunden")
            if info.get("exchangeTimezoneName") != EXCHANGES[exchange][0]:
                return IndexRow(constituent, note="NA · Yahoo-Handelsplatz nicht bestätigt")
            if not cached and cap is not None:
                self._remember(constituent.symbol, now.date(), info)
            snapshot = parse_watchlist_rows(
                (*BASIC_HEADERS, "Yahoo-Symbol", "Handelsplatz", "Währung"),
                [[constituent.name, None, None, None, constituent.symbol, exchange, currency]],
                imported_at=now, number_locale=NumberLocale.GERMAN,
            ).snapshot
            item = snapshot.items[0]
            if item.mapping is None:
                return IndexRow(constituent, note="NA · Yahoo-Zuordnung nicht bestätigt")
            listing = watchlist_listing(item)
            provider = YFinanceProvider(
                (listing,), ticker_factory=lambda _: ticker, clock=self._clock,
            )
            calendar = calendars[exchange]
            history = provider.history(listing.instrument, calendar.first_day, now.date() + timedelta(days=1))
            if self._history_completer is not None:
                key = (exchange, item.mapping.symbol, listing.instrument.quote_unit)
                history = self._history_completer(key, item.mapping.timezone, history, calendar)
            quote_obs = (
                provider.latest_quote(listing.instrument)
                if session_running(calendar, item.mapping.timezone, now) else None
            )
            entry = _provider_entry(item, history, quote_obs, calendar, now)
            if entry.status is WatchlistEntryStatus.METADATA_MISMATCH:
                return IndexRow(constituent, note="NA · Yahoo-Metadaten widersprechen sich")
            return replace(row, quote=entry, note=(
                "NA · Marktkapitalisierung nicht verfügbar" if cap is None else None
            ))
        except Exception:
            return IndexRow(constituent, note=PROVIDER_FAILURE_NOTE)


class IndicesLoader:
    """One owner's session: cache each selected index, never all index data globally."""

    def __init__(self, reader, market=None, *, clock=lambda: datetime.now(UTC), workers=4):
        self._reader = reader
        self._market = market if market is not None else IndexMarketData()
        self._clock = clock
        self._workers = workers
        self._names = None
        self._bundles = {}

    def list_indices(self, *, refresh=False):
        if self._names is None or refresh:
            self._names = self._reader.list_indices()
        return self._names

    def load(self, name: str, *, refresh=False) -> IndexBundle:
        now = self._clock()
        previous = self._bundles.get(name)
        if previous and previous.fetched_at.date() == now.date() and not refresh:
            return previous
        try:
            members = self._reader.read(name)
        except IndexSourceError as exc:
            if previous is not None:
                return replace(previous, warning="Aktualisierung fehlgeschlagen · letzter geladener Stand bleibt sichtbar.")
            return IndexBundle(name, (), now, available=False, warning=str(exc))
        from portfolio_dashboard.fundamentals_provider import _quiet_provider_logs

        calendars = venue_calendars(now.date())
        # Yahoo may log private symbols/URLs. Keep its logging disabled throughout
        # this bounded batch; workers do not mutate Streamlit state or log flags.
        with _quiet_provider_logs(), ThreadPoolExecutor(max_workers=self._workers) as pool:
            rows = tuple(pool.map(lambda member: self._market.fetch(member, now, calendars), members))
        bundle = IndexBundle(name, rows, now)
        self._bundles[name] = bundle
        return bundle
