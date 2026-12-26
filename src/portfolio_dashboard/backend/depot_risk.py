"""The step ``depot-risk`` (ADR 0017) and its synthetic demo result.

It combines the journal and depot values of the run's Sheet read, the optional
tab Derivate, the stored price series of ``performance_prices`` and the stored
earnings dates into ``Result("depot", "", "risk")``. It requests no prices.
"""

import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal

import pandas as pd

from portfolio_dashboard.ledger import Lot
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.performance import _journal_problem
from portfolio_dashboard.portfolio_risk import (
    DepotRisk,
    Leverage,
    ReportDate,
    RiskPosition,
    build_risk,
    weekly_returns,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.sheets_adapter import JournalReadResult, LeverageReadResult

from . import store
from .analysis_store import company_key, load_dataset
from .depot_performance import (
    _DEMO_A,
    _DEMO_B,
    _DEMO_ETF_DAYS,
    _DEMO_ETF_PRICES,
    _DEMO_NAMES,
    _DEMO_PRICES,
    _demo_closes,
)
from .performance_prices import (
    _BRIDGE,
    COMPARISON_ETFS,
    SPLIT_REASON,
    PerformancePrices,
    _sources,
    load_performance_prices,
)

PARTIAL_MESSAGE = "Die Risiko-Berechnung ist unvollständig."
NO_LISTING_REASON = "Kein geprüftes Listing."
NO_REPORT_DATES_REASON = "Keine Berichtstermine gespeichert."
NO_FUTURE_REPORT_REASON = "Kein künftiger Berichtstermin gespeichert."
_WORLD = COMPARISON_ETFS[0]

_LOG = logging.getLogger(__name__)


def _positions(
    journal: JournalReadResult, records: Mapping[str, InstrumentRecord],
    values: Mapping[str, Decimal | None],
) -> list[RiskPosition]:
    """Every held ISIN of the journal. One the depot could not take over has no
    value, so that nothing becomes a partial sum."""
    positions = []
    for isin, holding in journal.ledger.holdings.items():
        if not holding.quantity:
            continue
        record = records.get(isin)
        positions.append(RiskPosition(
            isin, holding.quantity, values.get(isin),
            category=record.category if record else None,
            leveraged=record is not None
            and record.instrument_type is InstrumentType.DERIVATIVE,
            underlying_isin=record.underlying_isin if record else None,
        ))
    return positions


def _returns(prices: PerformancePrices, isin: str, day: date) -> dict[date, Decimal]:
    """Weekly returns of an observed series that reaches the valuation day."""
    series = prices.instruments.get(isin)
    # The series of a sold underlying ends with the sale.
    if series is None or series.estimated or day - max(series.closes) > _BRIDGE:
        return {}
    return weekly_returns(series.closes, day, splits=series.splits)


def _report_date(
    db: sqlite3.Connection, isin: str, symbol: str | None, day: date
) -> ReportDate:
    """The next stored report date after the valuation day."""
    if symbol is None:
        return ReportDate(isin, None, NO_LISTING_REASON)
    earnings = load_dataset(db, company_key(symbol), "earnings")
    if earnings is None:
        return ReportDate(isin, None, NO_REPORT_DATES_REASON)
    future = [stamp.date() for stamp in earnings.index if pd.notna(stamp) and stamp.date() > day]
    if not future:
        return ReportDate(isin, None, NO_FUTURE_REPORT_REASON)
    return ReportDate(isin, min(future))


def refresh_depot_risk(
    db: sqlite3.Connection, journal: JournalReadResult | None, depot: DashboardBundle | None,
    day: date, *, load_leverage: Callable[[], LeverageReadResult],
) -> bool:
    """Store the risk figures of the journal with the depot values of this run.

    Nothing raises: a failure keeps the previous result with its own date and
    must not block the depot, the other steps or publishing.

    :param journal: journal of the Sheet read behind ``depot``.
    :param depot: depot bundle of this run; its values are the position values.
    :param day: valuation day.
    :param load_leverage: reads the optional tab Derivate.
    :return: False if the tab exists but could not be used or nothing could be
        stored.
    """
    try:
        leverage = load_leverage()
        tables = journal.tables
        records = {record.isin: record for record in tables.instruments}
        positions = _positions(journal, records, {
            item.position.instrument.instrument_id: item.amount_eur
            for item in depot.valuation.positions})
        prices = load_performance_prices(db, journal, day)
        problem = _journal_problem(
            tables.transactions, journal.ledger, tables.rejected_rows, day)
        # A split while held makes the journal quantity itself wrong.
        if problem is None and any(
            prices.missing.get(p.isin) == SPLIT_REASON for p in positions
        ):
            problem = SPLIT_REASON
        underlyings = {p.underlying for p in positions}
        risk = build_risk(
            positions, as_of=day, lots=journal.ledger.lots, leverage=leverage.leverage,
            returns={isin: _returns(prices, isin, day) for isin in underlyings},
            benchmark=weekly_returns(prices.etfs[_WORLD].closes, day)
            if _WORLD in prices.etfs else {},
            problem=problem,
            # A warning without a row concerns the whole tab.
            leverage_problem=next(
                (w.message for w in leverage.warnings if w.source_row is None), None),
        )
        sources = _sources(tables)
        result = DepotRisk(
            risk,
            {isin: record.name for isin, record in records.items()
             if isin in underlyings.union(p.isin for p in positions)},
            tuple(
                _report_date(db, p.isin, sources[p.isin].symbol if p.isin in sources else None, day)
                for p in positions
                if p.isin in records
                and records[p.isin].instrument_type is InstrumentType.STOCK),
            leverage.warnings,
        )
        with db:
            store.upsert_result(db, store.Result("depot", "", "risk", day, result))
    except Exception as exc:
        # The exception text can contain private data.
        _LOG.warning("Risiko-Berechnung fehlgeschlagen · %s", type(exc).__name__)
        return False
    return leverage.complete


_DEMO_E = "XXDEMO000052"


def demo_depot_risk(as_of: date, open_values: Sequence[Decimal]) -> DepotRisk:
    """Synthetic result for the demo snapshot.

    The demo depot holds no leverage product, so the result adds an invented one
    on A; its total is higher than the depot's by that value.

    :param as_of: valuation day of the demo depot.
    :param open_values: EUR values of the demo depot positions A and B.
    """
    value_a, value_b = open_values
    # The lots left by the demo bookings of the performance, and one of the product.
    lots = (
        Lot(date(2023, 1, 6), _DEMO_A, Decimal(4), Decimal(320)),
        Lot(date(2024, 3, 8), _DEMO_A, Decimal(6), Decimal(540)),
        Lot(date(2023, 2, 3), _DEMO_B, Decimal(2), Decimal(320)),
        Lot(date(2024, 2, 2), _DEMO_B, Decimal(2), Decimal(340)),
        Lot(date(2026, 5, 8), _DEMO_E, Decimal(50), Decimal(150)),
    )
    risk = build_risk(
        (
            RiskPosition(_DEMO_A, Decimal(10), value_a, "Demo-Technologie"),
            RiskPosition(_DEMO_B, Decimal(4), value_b, "Demo-Welt"),
            RiskPosition(_DEMO_E, Decimal(50), Decimal(180), "Demo-Technologie", True, _DEMO_A),
        ),
        as_of=as_of, lots=lots,
        leverage={_DEMO_E: Leverage(False, Decimal(4), Decimal(3), Decimal(115), Decimal(120))},
        returns={isin: weekly_returns(_demo_closes(_DEMO_PRICES[isin]), as_of)
                 for isin in (_DEMO_A, _DEMO_B)},
        benchmark=weekly_returns(_demo_closes(tuple(zip(
            _DEMO_ETF_DAYS, _DEMO_ETF_PRICES[_WORLD], strict=True))), as_of),
    )
    return DepotRisk(
        risk,
        {_DEMO_A: _DEMO_NAMES[_DEMO_A], _DEMO_B: _DEMO_NAMES[_DEMO_B],
         _DEMO_E: "Demo-Hebelprodukt E"},
        (ReportDate(_DEMO_A, date(2026, 11, 12)),),
    )
