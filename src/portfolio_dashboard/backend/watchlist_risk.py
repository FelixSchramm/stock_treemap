"""Held listings and portfolio correlations of the Watchlist (ADR 0017).

Both are optional rows of the core file. ``held_identifiers`` needs the journal
only and follows every run that reads the Watchlist. The correlations follow the step
``depot-risk``: Watchlist histories of the same run, the exchange rate histories
the analysis has stored and the portfolio returns of the stored risk. Nothing
here requests a price.
"""

import logging
import sqlite3
from collections.abc import Collection, Mapping
from datetime import date
from decimal import Decimal

import pandas as pd

from portfolio_dashboard.exploration import data
from portfolio_dashboard.market_data import PriceHistory
from portfolio_dashboard.models import Instrument
from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import (
    CORRELATION_WEEKS,
    DepotRisk,
    Volatility,
    correlations,
    weekly_returns,
)
from portfolio_dashboard.price_periods import history_problem
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_refresh import watchlist_listing
from portfolio_dashboard.watchlist_sheet import WatchlistMapping, WatchlistRowStatus

from . import store
from .analysis_store import load_dataset
from .performance_prices import _BRIDGE, STALE_REASON

PARTIAL_MESSAGE = "Die Watchlist-Korrelation ist unvollständig."
NO_SERIES_REASON = "Keine Kursreihe."

_LOG = logging.getLogger(__name__)


def held_identifiers(journal: JournalReadResult) -> tuple[str, ...]:
    """Every ISIN the journal holds and its Yahoo symbol in ``Instrumente``.

    A Watchlist row is held if its ISIN or its symbol is among them. Both kinds
    share one tuple, so a result stored with symbols only stays readable. An ISIN
    with a faulty journal counts as held, because a sale cannot be ruled out.
    """
    held = {isin for isin, holding in journal.ledger.holdings.items() if holding.quantity}
    held |= journal.ledger.invalid | journal.tables.incomplete
    symbols = {
        record.yahoo_symbol.upper() for record in journal.tables.instruments
        if record.isin in held and record.yahoo_symbol}
    return tuple(sorted(held | symbols))


def _eur_closes(
    history: PriceHistory, mapping: WatchlistMapping, rates: Mapping[str, pd.DataFrame]
) -> dict[date, Decimal] | None:
    """Closes in EUR at the rate of the day or of up to seven days earlier.

    :param rates: stored exchange rate history per Yahoo pair.
    :return: None if the currency has no stored exchange rate history.
    """
    closes = pd.DataFrame(
        {"Close": [float(point.close) for point in history.points]},
        index=pd.DatetimeIndex([point.session_date for point in history.points]))
    bundle = {
        "prices": {**rates, mapping.symbol: closes},
        "currencies": {mapping.symbol: mapping.currency},
    }
    try:
        frame = data.prices(bundle, (mapping.symbol,), total=False)
    except KeyError:
        return None
    return {
        stamp.date(): Decimal(str(value))
        for stamp, value in frame[mapping.symbol].dropna().items()}


def _returns(
    history: PriceHistory | None, mapping: WatchlistMapping,
    rates: Mapping[str, pd.DataFrame], day: date,
) -> tuple[dict[date, Decimal], str | None]:
    """Weekly EUR returns of one listing, or why there are none."""
    if (history is None or history_problem(history) is not None
            or history.exchange_timezone != mapping.timezone):
        return {}, NO_SERIES_REASON
    closes = _eur_closes(history, mapping, rates)
    if closes is None:
        return {}, f"Keine gespeicherte Wechselkurs-Historie für {mapping.currency}."
    # Also catches an exchange rate history that ends too early.
    if not closes or day - max(closes) > _BRIDGE:
        return {}, STALE_REASON
    return weekly_returns(closes, day), None


def _rates(db: sqlite3.Connection, currencies: Collection[str]) -> dict[str, pd.DataFrame]:
    """Stored exchange rate history per pair needed to convert into EUR."""
    pairs = {data.FX[code][0] for code in {*currencies, "EUR"} if code in data.FX}
    frames = {pair: load_dataset(db, pair, "prices") for pair in pairs}
    return {pair: frame for pair, frame in frames.items() if frame is not None}


def watchlist_correlations(
    db: sqlite3.Connection, watchlist: WatchlistBundle,
    histories: Mapping[Instrument, PriceHistory], portfolio: Volatility, day: date,
) -> dict[str, tuple[Figure, ...]]:
    """Correlations per window of ``CORRELATION_WEEKS`` by Yahoo symbol.

    :param histories: histories the Watchlist refresh of this run has loaded.
    :param portfolio: volatility of the stored risk; its reason applies to every
        listing.
    :param day: valuation day.
    """
    mapped = [
        entry.item for entry in watchlist.entries
        if entry.item.status is WatchlistRowStatus.MAPPED]
    rates = _rates(db, {item.mapping.currency for item in mapped})
    result = {}
    for item in mapped:
        own, reason = _returns(
            histories.get(watchlist_listing(item).instrument), item.mapping, rates, day)
        reason = portfolio.percent.reason or reason
        result[item.mapping.symbol] = (
            (Figure(None, reason),) * len(CORRELATION_WEEKS) if reason
            else correlations(portfolio.weekly, own))
    return result


def refresh_watchlist_correlations(
    db: sqlite3.Connection, watchlist: WatchlistBundle | None,
    histories: Mapping[Instrument, PriceHistory], day: date,
) -> bool:
    """Store the correlations with the portfolio returns of the risk of ``day``.

    Nothing raises. Without a risk of this day the previous result stays.

    :return: False if the correlations could not be stored.
    """
    try:
        risk = store.get_result(db, "depot", "", "risk", DepotRisk)
        if watchlist is None or risk is None or risk.as_of != day:
            return True
        result = watchlist_correlations(
            db, watchlist, histories, risk.payload.risk.volatility, day)
        with db:
            store.upsert_result(db, store.Result("watchlist", "", "correlation", day, result))
    except Exception as exc:
        # The exception text can contain private data.
        _LOG.warning("Watchlist-Korrelation fehlgeschlagen · %s", type(exc).__name__)
        return False
    return True


def demo_watchlist_correlations() -> dict[str, tuple[Figure, ...]]:
    """Invented correlations of the mapped demo rows; DEMOD has too little history."""
    def figures(*values: str) -> tuple[Figure, ...]:
        return tuple(Figure(Decimal(value)) for value in values)

    return {
        "DEMOA.DE": figures("0.62", "0.48"),
        "DEMOB.F": figures("0.91", "0.88"),
        "DEMOC": figures("0.35", "-0.12"),
        "DEMOD": (
            Figure(None, "Weniger als 49 gemeinsame Wochenrenditen."), *figures("0.21")),
    }
