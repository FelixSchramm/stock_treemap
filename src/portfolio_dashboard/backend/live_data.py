"""Daily close inputs and the batched Yahoo regular-market quote boundary."""

import sqlite3
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from portfolio_dashboard.local_source import venue_calendars
from portfolio_dashboard.market_data import (
    PriceHistory,
    PriceObservation,
    YFinanceProvider,
    _check_unit,
    _number,
    _Unavailable,
    drop_broken_yahoo_cookie,
)
from portfolio_dashboard.models import Instrument, QuoteUnit
from portfolio_dashboard.price_periods import completed_sessions, history_problem
from portfolio_dashboard.watchlist_sheet import EXCHANGES

from . import store

ListingKey = tuple[str, str, QuoteUnit]
DailyCloses = dict[ListingKey, dict[date, Decimal]]


def save_daily_closes(db: sqlite3.Connection, day: date, histories: dict[Instrument, PriceHistory]) -> None:
    """Keep recent completed closes already fetched by the daily coordinators."""
    calendars = venue_calendars(day)
    closes: DailyCloses = {}
    for instrument, history in histories.items():
        venue = instrument.trading_venue
        if (history_problem(history) is not None or venue not in calendars
                or history.exchange_timezone != EXCHANGES[venue][0]
                or history.unit != instrument.quote_unit):
            continue
        local = history.provenance.retrieved_at.astimezone(ZoneInfo(history.exchange_timezone))
        sessions = set(completed_sessions(calendars[venue], local))
        closes[(venue, instrument.provider_mapping.symbol, history.unit)] = {
            point.session_date: point.close for point in history.points
            if point.session_date in sessions and point.session_date >= day - timedelta(days=14)
        }
    store.upsert_result(db, store.Result("live", "", "closes", day, closes))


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
