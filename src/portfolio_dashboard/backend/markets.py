"""Prepare the public market tab and its synthetic equivalent for snapshot storage."""

import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from portfolio_dashboard import economic_calendar, index_members, market_overview
from portfolio_dashboard.demo import DEMO_TIMESTAMP, demo_watchlist_entries
from portfolio_dashboard.economic_calendar import BERLIN, EconomicEvent
from portfolio_dashboard.indices import (
    Constituent,
    IndexBundle,
    IndexMarketData,
    IndexPeriodKpis,
    IndexRow,
    IndexTile,
    IndicesLoader,
    index_period_kpis,
    index_tiles,
)
from portfolio_dashboard.market_data import PriceHistory
from portfolio_dashboard.market_overview import MarketQuote, MarketSymbol, VenueClock
from portfolio_dashboard.market_sentiment import RetrievalKind, SentimentReading
from portfolio_dashboard.models import QuoteUnit
from portfolio_dashboard.price_periods import (
    SessionCalendar,
    history_problem,
    shift_months,
)
from portfolio_dashboard.watchlist_quotes import PERIODS
from portfolio_dashboard.watchlist_sheet import EXCHANGES

from . import store
from .codec import decode
from .live_data import (
    ListingKey,
    checked_quote,
    complete_listing_history,
    load_daily_closes,
    previous_close,
    save_listing_closes,
    yahoo_quotes,
)
from .market_sentiment_fetch import refresh_sentiment

_LOG = logging.getLogger(__name__)

_GROUPS = {**market_overview.GROUPS, market_overview.ASSETS_GROUP: market_overview.ASSETS}
_LIVE_VENUES = {
    **{key: (label, key, timezone) for label, key, timezone in market_overview.CLOCK},
    **{key: (key, key, timezone) for key, (timezone, _, _) in EXCHANGES.items()},
}
PARTIAL_MESSAGE = "Marktdaten sind unvollständig."


@dataclass(frozen=True)
class MarketEntry:
    """A market symbol with its display status and the curve matching its annual return."""

    quote: MarketQuote
    status: str
    reason: str | None
    year_curve: tuple[tuple[date, Decimal], ...]


@dataclass(frozen=True)
class GroupBreadth:
    """Breadth counts and references to the strongest and weakest symbols."""

    up: int
    down: int
    quoted: int
    total: int
    best: str | None
    worst: str | None


@dataclass(frozen=True)
class MarketGroup:
    """Quotes in display order and breadth for each period."""

    entries: tuple[MarketEntry, ...]
    breadth: dict[str, GroupBreadth]


@dataclass(frozen=True)
class MarketIndex:
    """Member detail, market-cap and return KPIs, and treemap inputs."""

    bundle: IndexBundle
    cap_currency: str | None
    total_cap: Decimal | None
    cap_count: int
    member_count: int
    periods: dict[str, IndexPeriodKpis]
    tiles: tuple[IndexTile, ...]


@dataclass(frozen=True)
class TradingSession:
    """Regular open and close, with the optional midday break."""

    opens: datetime
    closes: datetime
    break_start: datetime | None
    break_end: datetime | None


@dataclass(frozen=True)
class VenueSessions:
    """Known dates of one venue. A null session means a scheduled closure."""

    label: str
    key: str
    timezone: str
    days: dict[date, TradingSession | None]


def venue_clocks(sessions: tuple[VenueSessions, ...], now: datetime) -> tuple[VenueClock, ...]:
    """Derive ``VenueClock`` states directly from stored snapshot ``VenueSessions``."""
    result = []
    for venue in sessions:
        local = now.astimezone(ZoneInfo(venue.timezone))
        day = local.date()
        if day not in venue.days:
            status = "unbekannt"
        else:
            session = venue.days[day]
            if session is None:
                status = "geschlossen"
            elif (
                session.break_start is not None
                and session.break_end is not None
                and session.break_start <= local < session.break_end
            ):
                status = "Mittagspause"
            elif session.opens <= local < session.closes:
                status = "offen"
            else:
                status = "geschlossen"
        result.append(VenueClock(venue.label, local, status))
    return tuple(result)


@dataclass(frozen=True)
class MarketBundle:
    """Complete daily market result, using exact numbers and dated series."""

    fetched_at: datetime  # Run start used for session boundaries.
    groups: dict[str, MarketGroup]
    indices: dict[str, MarketIndex]
    sessions: tuple[VenueSessions, ...]
    events: tuple[EconomicEvent, ...]
    yahoo_events_available: bool
    # Catalog order; empty when decoded from a snapshot written before schema 3.
    sentiment: tuple[SentimentReading, ...] = ()


def _market_entry(quote: MarketQuote) -> MarketEntry:
    """Keep the price-period engine's reasons and explain any remaining gaps."""
    reason = (quote.reasons.get("Heute") or "quote_unavailable") if quote.price is None else None
    reasons = {period: quote.reasons.get(period) or reason or "period_unavailable"
               for period in PERIODS if quote.percent(period) is None}
    return MarketEntry(
        replace(quote, reasons=reasons), "NA" if reason else "ok", reason,
        market_overview.period_curve(quote, "Jahr"),
    )


def group_breadth(quotes: Sequence[MarketQuote], period: str) -> GroupBreadth:
    """Count the breadth of one period and name the extremes by their symbols.

    :param quotes: Quotes of one market group.
    :param period: Zeitraum label.
    :return: Breadth as the market bundle stores it.
    """
    row = market_overview.breadth(quotes, period)
    return GroupBreadth(
        row.up, row.down, row.quoted, row.total,
        row.best.item.symbol if row.best else None,
        row.worst.item.symbol if row.worst else None,
    )


def _market_group(quotes: tuple[MarketQuote, ...]) -> MarketGroup:
    """Store period breadth with symbol references into the group's entries."""
    periods = {period: group_breadth(quotes, period) for period in PERIODS}
    return MarketGroup(tuple(map(_market_entry, quotes)), periods)


def _market_index(bundle: IndexBundle) -> MarketIndex:
    """Use the same member KPIs and tile rules as the existing index detail."""
    return MarketIndex(
        bundle, bundle.cap_currency, bundle.total_cap,
        sum(row.market_cap is not None for row in bundle.rows), len(bundle.rows),
        {period: index_period_kpis(bundle, period) for period in PERIODS},
        index_tiles(bundle),
    )


def _venue_sessions(
    day: date, calendars: dict[str, SessionCalendar], *, venues=market_overview.CLOCK, days: int = 7,
) -> tuple[VenueSessions, ...]:
    """Prepare exchange-local times, keeping unknown dates absent."""
    results = []
    for label, key, timezone in venues:
        calendar = calendars.get(key)
        zone = ZoneInfo(timezone)
        sessions = {}
        if calendar is not None:
            for offset in range(days):
                current = day + timedelta(days=offset)
                if not calendar.first_day <= current <= calendar.last_day:
                    continue
                sessions[current] = None
                if current in calendar.sessions:
                    closes = calendar.close_on(current)
                    # A half day that ends at the break (Hong Kong) has no break.
                    pause = calendar.break_start is not None and calendar.break_end < closes
                    sessions[current] = TradingSession(
                        datetime.combine(current, calendar.open_time, zone),
                        datetime.combine(current, closes, zone),
                        datetime.combine(current, calendar.break_start, zone) if pause else None,
                        datetime.combine(current, calendar.break_end, zone) if pause else None,
                    )
        results.append(VenueSessions(label, key, timezone, sessions))
    return tuple(results)


def _previous_quote_source(db: sqlite3.Connection) -> datetime | None:
    """Read the last market price source time, with the bundle time for legacy writes."""
    previous = store.get_result(db, "markets", "", "bundle", MarketBundle)
    if previous is None:
        return None
    stamp = previous.payload.fetched_at
    row = db.execute(
        "SELECT payload FROM results WHERE scope = 'markets' AND key = '' "
        "AND name = 'source_times' AND as_of = ?", (previous.as_of.isoformat(),),
    ).fetchone()
    if row is None:
        return stamp
    try:
        sources = json.loads(row[0])
        if not isinstance(sources, dict):
            return None
        if decode(datetime, sources.get("bundle_fetched_at")) != stamp:
            return stamp
        return decode(datetime | None, sources.get("quotes"))
    except (TypeError, ValueError):
        return None


def refresh_markets(
    db: sqlite3.Connection, now: datetime, *, ticker_factory=None, fred_series: Collection[str] = (),
    manual_sentiment_path: Path | None = None, http_get: Callable | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    quote_fetch: Callable[[tuple[str, ...]], Mapping] | None = None,
) -> bool:
    """Collect and atomically store the current market view. Return whether it is complete.

    A sentiment source that is switched off does not make the view incomplete.
    """
    day = now.astimezone(BERLIN).date()
    calendars = market_overview.market_calendars(day)
    stored_closes = load_daily_closes(db)
    lock = threading.Lock()
    collected: dict[ListingKey, tuple[PriceHistory, str, SessionCalendar]] = {}
    filled: dict[ListingKey, set[date]] = {}
    retained_history = False

    def history_completer(
        key: ListingKey, timezone: str, history: PriceHistory, calendar: SessionCalendar,
    ) -> PriceHistory:
        """Complete one history from in-memory closes and collect it for saving."""
        nonlocal retained_history
        completed = complete_listing_history(key, timezone, history, stored_closes, calendar)
        added = (
            {point.session_date for point in completed.points}
            - {point.session_date for point in history.points}
            if completed is not history else set()
        )
        mismatch = (
            (completed.exchange_timezone is not None and completed.exchange_timezone != timezone)
            or (completed.unit is not None and completed.unit != key[2])
        )
        with lock:
            previous = collected.get(key)
            # Keep an earlier usable history for overlapping index members if a
            # later fetch fails transiently without a metadata mismatch.
            keep_previous = (
                previous is not None
                and history_problem(previous[0]) is None
                and history_problem(completed) is not None
                and not mismatch
            )
            if keep_previous:
                retained_history = True
            else:
                collected[key] = (completed, timezone, calendar)
            if added:
                filled.setdefault(key, set()).update(added)
        return completed

    fetch = quote_fetch if quote_fetch is not None else yahoo_quotes
    try:
        rows = fetch(tuple(item.symbol for item in market_overview.ASSETS))
    except Exception:
        rows = {}
    if not isinstance(rows, Mapping):
        rows = {}
    checked_at = clock()
    asset_quotes = {}
    for item in market_overview.ASSETS:
        key = (item.exchange, item.symbol, QuoteUnit(item.currency, Decimal(1)))
        observation = checked_quote(rows, key, item.timezone, checked_at)
        if observation is not None:
            asset_quotes[item.symbol] = (observation, previous_close(rows, item.symbol))
    ticker = {"ticker_factory": ticker_factory} if ticker_factory is not None else {}
    groups = {
        group: _market_group(market_overview.load_quotes(
            symbols, now, calendars=calendars, clock=clock, history_completer=history_completer,
            **({"asset_quotes": asset_quotes} if group == market_overview.ASSETS_GROUP else {}),
            **ticker,
        ))
        for group, symbols in _GROUPS.items()
    }
    loader = IndicesLoader(
        index_members.FixedIndexReader(),
        IndexMarketData(cache_info=True, clock=clock, history_completer=history_completer, **ticker),
        clock=lambda: now,
    )
    indices = {name: _market_index(loader.load(name)) for name in loader.list_indices()}
    events, yahoo_available = economic_calendar.load_events(day)
    # The views filter by their own time: keep recent releases, the window, and two decisions per
    # rate key so the following one stays visible after the next one passes.
    since = now - timedelta(days=economic_calendar.LOOKBACK_DAYS)
    ahead = {event for column in economic_calendar.upcoming(events, now).values() for event in column}
    for key in economic_calendar.RATE_KEYS:
        ahead.update(sorted(
            (event for event in events if event.when >= now and event.key == key),
            key=lambda event: event.when,
        )[:2])
    kept = tuple(event for event in events if since <= event.when < now or event in ahead)
    sentiment = refresh_sentiment(
        db, now, fred_series=fred_series, manual_path=manual_sentiment_path, http_get=http_get,
    )
    bundle = MarketBundle(
        now, groups, indices, _venue_sessions(day, calendars), kept, yahoo_available, sentiment,
    )
    with db:
        # Only a refresh without quote or history fallbacks advances the price source time.
        quote_fallback = (
            retained_history or bool(filled)
            or len(asset_quotes) < len(market_overview.ASSETS)
            or any(entry.quote.percent("Heute") is None
                   for entry in groups[market_overview.ASSETS_GROUP].entries)
        )
        quote_source_at = _previous_quote_source(db) if quote_fallback else now
        sentiment_source_at = min(
            (reading.fetched_at for reading in sentiment if reading.value is not None and reading.fetched_at),
            default=None,
        )
        store.upsert_result(db, store.Result("markets", "", "bundle", day, bundle))
        store.upsert_result(db, store.Result("markets", "", "source_times", day, {
            "bundle_fetched_at": now, "quotes": quote_source_at, "sentiment": sentiment_source_at,
        }))
        sessions = _venue_sessions(day - timedelta(days=14), calendars, venues=_LIVE_VENUES.values(), days=21)
        store.upsert_result(db, store.Result("live", "", "sessions", day, sessions))
        save_listing_closes(db, day, collected)
    if filled:
        _LOG.warning(
            "Gespeicherte Schlusskurse ergänzt · Titel=%d · Tage=%d",
            len(filled),
            sum(len(days) for days in filled.values()),
        )
    return (
        yahoo_available
        and all(entry.reason is None for group in groups.values() for entry in group.entries)
        and all(index.bundle.available and any(kpi.quoted for kpi in index.periods.values())
                for index in indices.values())
        and all(reading.reason is None or reading.retrieval is RetrievalKind.UNAPPROVED_DISABLED
                for reading in sentiment)
    )


def _demo_quote(item: MarketSymbol, index: int, day: date) -> MarketQuote:
    """Compute an internally consistent series and returns from invented closes."""
    starts = dict(zip(PERIODS, (
        day - timedelta(days=1), day - timedelta(days=7), shift_months(day, 1), shift_months(day, 12),
    ), strict=True))
    base = Decimal(100 + index)
    move = Decimal(1 if index % 2 == 0 else -1)
    closes = {start: base - move * (i + 1) for i, start in enumerate(starts.values())}
    return MarketQuote(
        item, {period: (base - closes[start]) / closes[start] * 100 for period, start in starts.items()},
        base, day, False, (*sorted(closes.items()), (day, base)), starts,
    )


def _demo_sentiment(day: date) -> tuple[SentimentReading, ...]:
    """Return invented readings for all indicators, four from a feed and two manual."""
    def manual(indicator_id: str, value: str, label: str | None = None) -> SentimentReading:
        """Build a manual reading with a reserved example address as its source."""
        return SentimentReading(
            indicator_id, RetrievalKind.MANUAL, Decimal(value), day, DEMO_TIMESTAMP,
            "https://example.invalid/demo", label, DEMO_TIMESTAMP,
        )

    def feed(indicator_id: str, value: str) -> SentimentReading:
        """Build a feed reading for the previous day."""
        return SentimentReading(
            indicator_id, RetrievalKind.OFFICIAL_CSV, Decimal(value), day - timedelta(days=1), DEMO_TIMESTAMP,
        )

    return (manual("fear_and_greed", "61", "Greed"), feed("vix", "17.35"),
            manual("vdax_new", "16.80"), feed("high_yield_spread", "3.05"),
            feed("ciss_euro", "0.042"), feed("ciss_us", "0.068"))


def demo_markets() -> MarketBundle:
    """Build the demo snapshot input from synthetic quotes, members and events."""
    day = DEMO_TIMESTAMP.astimezone(BERLIN).date()
    groups = {
        group: _market_group(tuple(_demo_quote(item, i, day) for i, item in enumerate(symbols)))
        for group, symbols in _GROUPS.items()
    }
    rows = tuple(
        IndexRow(Constituent(entry.item.name, entry.item.ticker), entry,
                 Decimal(10 - i) * 1_000_000_000, "EUR")
        for i, entry in enumerate(demo_watchlist_entries())
    )
    indices = {
        name: _market_index(IndexBundle(name, rows, DEMO_TIMESTAMP)) for name in index_members.members()
    }
    events = (EconomicEvent("us_cpi", DEMO_TIMESTAMP + timedelta(days=7)),)
    return MarketBundle(
        DEMO_TIMESTAMP, groups, indices, _venue_sessions(day, market_overview.market_calendars(day)),
        events, False, _demo_sentiment(day),
    )
