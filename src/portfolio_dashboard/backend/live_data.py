"""Daily close inputs and the batched Yahoo regular-market quote boundary."""

import sqlite3
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from portfolio_dashboard.local_source import venue_calendars
from portfolio_dashboard.market_data import (
    HistoryPoint,
    PriceHistory,
    PriceObservation,
    YFinanceProvider,
    _check_unit,
    _number,
    _Unavailable,
    drop_broken_yahoo_cookie,
)
from portfolio_dashboard.models import DataWarning, Instrument, QuoteUnit
from portfolio_dashboard.price_periods import (
    SessionCalendar,
    completed_sessions,
    history_problem,
)
from portfolio_dashboard.watchlist_sheet import EXCHANGES

from . import store

ListingKey = tuple[str, str, QuoteUnit]
DailyCloses = dict[ListingKey, dict[date, Decimal]]
STORED_CLOSE_USED = "stored_close_used"
_CLOSES_MAX_AGE = timedelta(days=14)
_OVERLAP_TOLERANCE = Decimal("0.005")
_STORED_CLOSE_WARNING = DataWarning(
    STORED_CLOSE_USED, "Fehlender Schlusskurs aus den gespeicherten Tagesdaten ergänzt."
)


def _listing_key(instrument: Instrument) -> ListingKey | None:
    """Build the stored-close key when venue, mapping and quote unit are present."""
    venue = instrument.trading_venue
    mapping = instrument.provider_mapping
    unit = instrument.quote_unit
    if venue is None or mapping is None or unit is None:
        return None
    return (venue, mapping.symbol, unit)


def load_daily_closes(db: sqlite3.Connection) -> DailyCloses:
    """Read the persisted completed closes map, or an empty dict if absent.

    :param db: Open SQLite master store connection.
    :return: Stored closes grouped by ``ListingKey`` and session date.
    """
    result = store.get_result(db, "live", "", "closes", DailyCloses)
    return result.payload if result is not None else {}


def complete_listing_history(
    key: ListingKey,
    timezone: str | None,
    history: PriceHistory,
    stored_closes: DailyCloses,
    calendar: SessionCalendar | None,
) -> PriceHistory:
    """Fill completed session gaps in one listing's history from matching stored closes.

    A stored close is added only when ``timezone`` is known, ``history`` is usable
    for its listing's time zone and unit, the day is a completed session missing
    from ``history``, the stored close is finite and above zero, and the latest
    earlier day present in both agrees within 0.5 % (rejecting pre-split data).

    :param key: ``(exchange, symbol, unit)`` selecting stored closes.
    :param timezone: Expected IANA exchange time zone for this listing.
    :param history: Fresh provider history before caching or calculation.
    :param stored_closes: Previously stored completed closes by ``ListingKey``.
    :param calendar: Session calendar for this listing's trading schedule.
    :return: Completed history with one ``stored_close_used`` warning, or ``history`` unchanged.
    """
    if calendar is None or timezone is None:
        return history
    stored = stored_closes.get(key)
    if (
        not stored
        or history_problem(history) is not None
        or history.exchange_timezone != timezone
        or history.unit != key[2]
    ):
        return history
    local = history.provenance.retrieved_at.astimezone(ZoneInfo(history.exchange_timezone))
    sessions = set(completed_sessions(calendar, local))
    fresh = {point.session_date: point.close for point in history.points}
    added: list[HistoryPoint] = []
    for session_date, close in sorted(stored.items()):
        if (
            session_date in fresh
            or session_date not in sessions
            or not close.is_finite()
            or close <= 0
        ):
            continue
        ref_day = max((d for d in stored if d < session_date and d in fresh), default=None)
        if ref_day is None:
            continue
        ref_stored = stored[ref_day]
        ref_fresh = fresh[ref_day]
        # Multiply instead of dividing so the 0.5 % boundary has no division rounding.
        if (
            not ref_stored.is_finite()
            or ref_stored <= 0
            or not ref_fresh.is_finite()
            or ref_fresh <= 0
            or abs(ref_stored - ref_fresh) > _OVERLAP_TOLERANCE * ref_fresh
        ):
            continue
        added.append(HistoryPoint(session_date, close, Decimal(0)))
    if not added:
        return history
    points = tuple(sorted((*history.points, *added), key=lambda point: point.session_date))
    return replace(history, points=points, warnings=(*history.warnings, _STORED_CLOSE_WARNING))


def complete_history(
    instrument: Instrument,
    history: PriceHistory,
    stored_closes: DailyCloses,
    calendar: SessionCalendar | None,
) -> PriceHistory:
    """Fill completed session gaps in one history from matching stored closes.

    A stored close is added only when ``history`` is usable for its listing's
    venue, time zone and unit, the day is a completed session missing from
    ``history``, the stored close is finite and above zero, and the latest
    earlier day present in both agrees within 0.5 % (rejecting pre-split data).

    :param instrument: Instrument whose ``ListingKey`` selects stored closes.
    :param history: Fresh provider history before caching or calculation.
    :param stored_closes: Previously stored completed closes by ``ListingKey``.
    :param calendar: Session calendar for ``instrument.trading_venue``.
    :return: Completed history with one ``stored_close_used`` warning, or ``history`` unchanged.
    """
    key = _listing_key(instrument)
    if key is None or key[0] not in EXCHANGES:
        return history
    return complete_listing_history(key, EXCHANGES[key[0]][0], history, stored_closes, calendar)


def save_listing_closes(
    db: sqlite3.Connection,
    day: date,
    histories: Mapping[ListingKey, tuple[PriceHistory, str | None, SessionCalendar | None]],
) -> None:
    """Merge recent completed closes keyed by ``ListingKey`` into the store.

    Closes of a usable history replace the entry of its listing; listings absent
    from ``histories`` or with an unusable history keep their entry. A history
    with a wrong time zone or unit removes the entry. Closes older than 14 days
    are dropped everywhere.

    :param db: Open SQLite master store connection.
    :param day: Run date in Europe/Berlin used for retention.
    :param histories: Mapping of ``ListingKey`` to ``(history, expected_timezone, calendar)``.
    """
    cutoff = day - _CLOSES_MAX_AGE
    closes: DailyCloses = {
        key: kept
        for key, days in load_daily_closes(db).items()
        if (kept := {d: price for d, price in days.items() if d >= cutoff})
    }
    for key, (history, expected_tz, calendar) in histories.items():
        if (
            (history.exchange_timezone is not None and history.exchange_timezone != expected_tz)
            or (history.unit is not None and history.unit != key[2])
        ):
            closes.pop(key, None)
            continue
        if calendar is None or history_problem(history) is not None:
            continue
        local = history.provenance.retrieved_at.astimezone(ZoneInfo(history.exchange_timezone))
        sessions = set(completed_sessions(calendar, local))
        updated = {
            point.session_date: point.close for point in history.points
            if point.session_date in sessions and point.session_date >= cutoff
        }
        if updated:
            closes[key] = updated
        else:
            closes.pop(key, None)
    store.upsert_result(db, store.Result("live", "", "closes", day, closes))


def save_daily_closes(db: sqlite3.Connection, day: date, histories: dict[Instrument, PriceHistory]) -> None:
    """Merge recent completed closes from the daily coordinators into the store.

    Closes of a usable history replace the entry of its listing; listings absent
    from ``histories`` or with an unusable history keep their entry. A history
    with a wrong time zone or unit removes the entry. Closes older than 14 days
    are dropped everywhere.

    :param db: Open SQLite master store connection.
    :param day: Run date in Europe/Berlin used for calendars and retention.
    :param histories: Histories returned by the daily coordinators.
    """
    calendars = venue_calendars(day)
    entries = {}
    for instrument, history in histories.items():
        key = _listing_key(instrument)
        if key is None:
            continue
        venue = key[0]
        expected_tz = EXCHANGES[venue][0] if venue in EXCHANGES else None
        entries[key] = (history, expected_tz, calendars.get(venue))
    save_listing_closes(db, day, entries)


def yahoo_quotes(symbols: tuple[str, ...]) -> dict[str, Mapping]:
    """Use yfinance's authenticated v7 quote transport, in bounded URL batches."""
    from yfinance.const import _QUERY1_URL_
    from yfinance.data import YfData

    from portfolio_dashboard.fundamentals_provider import _quiet_provider_logs

    results = {}
    with _quiet_provider_logs():
        drop_broken_yahoo_cookie()
        for start in range(0, len(symbols), 50):
            batch = symbols[start:start + 50]
            try:
                body = YfData().get_raw_json(
                    f"{_QUERY1_URL_}/v7/finance/quote",
                    params={"symbols": ",".join(batch), "formatted": "false"},
                    timeout=10,
                )
                rows = body["quoteResponse"]["result"]
                if not isinstance(rows, list):
                    continue
            except Exception:
                # The remote error can include the requested symbols.
                continue
            for row in rows:
                if isinstance(row, dict) and row.get("symbol") in batch:
                    results[row["symbol"]] = row
    return results


def checked_quote(
    quotes: Mapping[str, Mapping], key: ListingKey, timezone: str, now: datetime,
) -> PriceObservation | None:
    """Accept only a quote with the requested listing and exact unit metadata."""
    venue, symbol, unit = key
    row = quotes.get(symbol)
    if (not isinstance(row, Mapping) or row.get("symbol") != symbol or row.get("exchange") != venue
            or row.get("exchangeTimezoneName") != timezone):
        return None
    try:
        _check_unit(row.get("currency"), unit, index=row.get("quoteType") == "INDEX")
        return YFinanceProvider((), clock=lambda: now)._quote_from_metadata(row, ZoneInfo(timezone), unit)
    except _Unavailable:
        return None


def previous_close(quotes: Mapping[str, Mapping], symbol: str) -> Decimal | None:
    """Read ``regularMarketPreviousClose`` from an accepted quote row.

    :param quotes: Quote rows keyed by Yahoo symbol.
    :param symbol: Exact symbol whose accepted row is inspected.
    :return: Finite previous close above zero, or ``None`` if missing or unusable.
    """
    row = quotes.get(symbol)
    if not isinstance(row, Mapping) or row.get("symbol") != symbol:
        return None
    try:
        return _number(row.get("regularMarketPreviousClose"), positive=True)
    except _Unavailable:
        return None
