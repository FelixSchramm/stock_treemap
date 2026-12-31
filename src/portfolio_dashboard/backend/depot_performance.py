"""The step ``depot-performance`` (ADR 0017) and its synthetic demo result.

It combines the journal of the run's Sheet read, the values of the depot bundle
and the price series of ``performance_prices`` into
``Result("depot", "", "performance")``.
"""

import logging
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from portfolio_dashboard.ledger import Transaction, TransactionKind, build_ledger
from portfolio_dashboard.models import InstrumentType, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.performance import (
    DepotPerformance,
    _cut_at_start,
    _journal_problem,
    _settled,
    _units,
    build_performance,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.sheet_tables import InstrumentRecord, Tables
from portfolio_dashboard.sheets_adapter import JournalReadResult

from . import store
from .performance_prices import (
    COMPARISON_ETFS,
    PerformancePrices,
    PriceSeries,
    _largest_estimated_share,
    load_performance_prices,
    refresh_performance_prices,
)

PARTIAL_MESSAGE = "Die Rendite-Berechnung ist unvollständig."

_LOG = logging.getLogger(__name__)


def _active_scope(
    transactions: Sequence[Transaction],
    prices: PerformancePrices,
    *,
    as_of: date,
    start: date | None,
    rejected_rows: int,
) -> tuple[set[str], Decimal | None]:
    """Return the ISINs and largest estimated share from ``start`` on.

    Without ``start``, every traded ISIN and the full-history share apply.
    """
    if start is None:
        return {txn.isin for txn in transactions}, prices.largest_estimated_share_percent
    settled = _settled(transactions)
    held_before: dict[str, Decimal] = {}
    for txn in settled:
        if txn.day < start:
            held_before[txn.isin] = held_before.get(txn.isin, Decimal(0)) + _units(txn)
    active = {isin for isin, qty in held_before.items() if qty} | {
        txn.isin for txn in settled if txn.day >= start
    }
    instruments = {
        isin: series for isin, series in prices.instruments.items() if isin in active
    }
    if not any(series.estimated for series in instruments.values()):
        return active, Decimal(0)
    if (
        _journal_problem(transactions, build_ledger(transactions), rejected_rows, as_of) is not None
        or start > as_of
    ):
        return active, None
    closes = {isin: series.closes for isin, series in prices.instruments.items()}
    cut, problem = _cut_at_start(transactions, closes, start)
    if problem is not None:
        return active, None
    return active, _largest_estimated_share(_settled(cut), instruments, as_of)


def _combine(
    transactions: Sequence[Transaction], prices: PerformancePrices, *, as_of: date,
    values: Mapping[str, Decimal | None], names: Mapping[str, str], rejected_rows: int = 0,
    start: date | None = None,
) -> DepotPerformance:
    """Run the performance core on the series and keep what a view needs beside it.

    :param values: EUR value per ISIN of the open positions on ``as_of``.
    :param names: instrument name per ISIN.
    :param start: optional first day to include; excludes earlier closed positions.
    """
    performance = build_performance(
        transactions, as_of=as_of, values=values,
        closes={isin: series.closes for isin, series in prices.instruments.items()},
        dividends={isin: series.dividends for isin, series in prices.instruments.items()},
        # An ETF without a series is still listed, as "n. v.".
        etf_closes={
            symbol: prices.etfs[symbol].closes if symbol in prices.etfs else {}
            for symbol in COMPARISON_ETFS
        },
        rejected_rows=rejected_rows, problem=prices.problem, start=start,
    )
    active, largest_share = _active_scope(
        transactions, prices, as_of=as_of, start=start, rejected_rows=rejected_rows)
    missing = prices.missing if start is None else {
        key: reason for key, reason in prices.missing.items()
        if key in active or key in COMPARISON_ETFS
    }
    return DepotPerformance(
        performance,
        {isin: name for isin, name in names.items() if isin in active},
        tuple(sorted(
            isin for isin, series in prices.instruments.items()
            if series.estimated and isin in active
        )),
        largest_share,
        missing,
        start,
    )


def refresh_depot_performance(
    db: sqlite3.Connection, journal: JournalReadResult | None, depot: DashboardBundle | None,
    started: datetime, day: date, *, request_prices: bool, missing_only: bool = False,
    start: date | None = None,
    **request_options,
) -> bool:
    """Store the performance of the journal with the depot values of this run.

    Nothing raises: a failure keeps the previous result with its own date and
    must not block the depot, the other steps or publishing.

    :param journal: journal of the Sheet read behind ``depot``.
    :param depot: depot bundle of this run; its values are the last point.
    :param day: valuation day.
    :param request_prices: False uses the stored price series only.
    :param missing_only: True requests only series missing for the current listing.
    :param start: optional first day to include in the performance calculation.
    :param request_options: passed to ``refresh_performance_prices``.
    :return: False if a price request failed or nothing could be stored.
    """
    try:
        complete = not request_prices or refresh_performance_prices(
            db, journal, started, missing_only=missing_only, **request_options)
        result = _combine(
            journal.tables.transactions, load_performance_prices(db, journal, day),
            as_of=day,
            values={item.position.instrument.instrument_id: item.amount_eur
                    for item in depot.valuation.positions},
            names={record.isin: record.name for record in journal.tables.instruments},
            rejected_rows=journal.tables.rejected_rows,
            start=start,
        )
        with db:
            store.upsert_result(db, store.Result("depot", "", "performance", day, result))
    except Exception as exc:
        # The exception text can contain private data.
        _LOG.warning("Rendite-Berechnung fehlgeschlagen · %s", type(exc).__name__)
        return False
    return complete


# Invented bookings: day, ISIN, kind, units, amount and booked tax in EUR.
_DEMO_A, _DEMO_B, _DEMO_C, _DEMO_D = (
    "XXDEMO000011", "XXDEMO000029", "XXDEMO000037", "XXDEMO000045")
_DEMO_NAMES = {
    _DEMO_A: "Demo-Aktie A", _DEMO_B: "Demo-Fonds B",
    _DEMO_C: "Demo-Aktie C", _DEMO_D: "Demo-Zertifikat D",
}
_DEMO_BOOKINGS = (
    (date(2023, 1, 6), _DEMO_A, TransactionKind.BUY, 6, "480", None),
    (date(2023, 2, 3), _DEMO_B, TransactionKind.SAVINGS_PLAN, 2, "320", None),
    (date(2023, 5, 5), _DEMO_C, TransactionKind.BUY, 10, "500", None),
    (date(2024, 2, 2), _DEMO_B, TransactionKind.SAVINGS_PLAN, 2, "340", None),
    (date(2024, 3, 8), _DEMO_A, TransactionKind.BUY, 6, "540", None),
    (date(2024, 4, 5), _DEMO_D, TransactionKind.BUY, 20, "300", None),
    (date(2024, 11, 8), _DEMO_C, TransactionKind.SALE, 10, "350", "0"),
    (date(2025, 2, 7), _DEMO_D, TransactionKind.SALE, 20, "420", "31.65"),
    (date(2025, 6, 6), _DEMO_A, TransactionKind.SALE, 2, "220", "10.55"),
)
# Invented prices: straight lines between these Fridays, with a weekly ripple.
_DEMO_PRICES = {
    _DEMO_A: ((date(2023, 1, 6), 80), (date(2024, 3, 8), 90), (date(2025, 6, 6), 110),
              (date(2026, 10, 23), 120)),
    _DEMO_B: ((date(2023, 2, 3), 160), (date(2024, 2, 2), 170), (date(2026, 10, 23), 200)),
    _DEMO_C: ((date(2023, 5, 5), 50), (date(2024, 3, 8), 44), (date(2024, 11, 8), 35)),
}
_DEMO_ETF_DAYS = (date(2023, 1, 6), date(2024, 1, 5), date(2025, 1, 3), date(2025, 4, 4),
                  date(2026, 10, 23))
_DEMO_ETF_PRICES = dict(zip(COMPARISON_ETFS, (
    (68, 82, 100, 92, 115), (95, 108, 128, 118, 148), (380, 440, 590, 500, 650),
    (520, 760, 980, 800, 1200), (115, 118, 126, 121, 134),
), strict=True))
_DEMO_RIPPLE_PERCENT = (0, 2, -1, 3, 1, -3, -2, 1)


def _demo_closes(
    anchors: Sequence[tuple[date, int]], ripple: Sequence[int] = _DEMO_RIPPLE_PERCENT
) -> dict[date, Decimal]:
    """Weekly closes through the anchors, which lie whole weeks apart."""
    closes = {}
    for (start, low), (end, high) in pairwise(anchors):
        weeks = (end - start).days // 7
        for week in range(weeks):
            line = low + Decimal((high - low) * week) / weeks
            closes[start + timedelta(weeks=week)] = (
                line * (100 + ripple[week % len(ripple)]) / 100).quantize(Decimal("0.01"))
    day, price = anchors[-1]
    closes[day] = Decimal(price)
    return closes


def demo_depot_performance(as_of: date, open_values: Sequence[Decimal]) -> DepotPerformance:
    """Synthetic result over several years for the demo snapshot.

    :param as_of: valuation day of the demo depot.
    :param open_values: EUR values of the demo depot positions A and B.
    """
    transactions = tuple(
        Transaction(
            f"D{row:02}", day, isin, kind, Decimal(units), row, amount_eur=Decimal(amount),
            tax_eur=None if tax is None else Decimal(tax))
        for row, (day, isin, kind, units, amount, tax) in enumerate(_DEMO_BOOKINGS, 1)
    )
    instruments = {
        isin: PriceSeries(_demo_closes(anchors), {})
        for isin, anchors in _DEMO_PRICES.items()
    }
    instruments[_DEMO_A] = PriceSeries(instruments[_DEMO_A].closes, {
        date(2024, 5, 10): Decimal("1.20"), date(2025, 5, 9): Decimal("1.35"),
        date(2026, 5, 8): Decimal("1.50"),
    })
    # D has no listing: a line between its own two prices, as for every estimate.
    instruments[_DEMO_D] = PriceSeries(
        _demo_closes(((date(2024, 4, 5), 15), (date(2025, 2, 7), 21)), (0,)), {},
        estimated=True)
    etfs = {
        symbol: PriceSeries(_demo_closes(tuple(zip(_DEMO_ETF_DAYS, prices, strict=True))), {})
        for symbol, prices in _DEMO_ETF_PRICES.items()
    }
    prices = PerformancePrices(
        instruments, etfs, {}, 1,
        _largest_estimated_share(_settled(transactions), instruments, as_of))
    return _combine(
        transactions, prices, as_of=as_of, names=_DEMO_NAMES,
        values=dict(zip((_DEMO_A, _DEMO_B), open_values, strict=True)))


def demo_journal_result(attempted_at: datetime) -> JournalReadResult:
    """Build the synthetic journal matching ``demo_depot_performance``.

    :param attempted_at: Timezone-aware synthetic read timestamp.
    :return: Complete ``JournalReadResult`` with demo instruments, bookings and FIFO ledger.
    """
    types = {
        _DEMO_A: InstrumentType.STOCK,
        _DEMO_B: InstrumentType.ETF,
        _DEMO_C: InstrumentType.STOCK,
        _DEMO_D: InstrumentType.DERIVATIVE,
    }
    instruments = tuple(
        InstrumentRecord(isin=isin, name=name, instrument_type=types[isin], source_row=row)
        for row, (isin, name) in enumerate(_DEMO_NAMES.items(), start=2)
    )
    transactions = tuple(
        Transaction(
            f"D{row:02}", day, isin, kind, Decimal(units), row,
            amount_eur=Decimal(amount),
            tax_eur=None if tax is None else Decimal(tax),
        )
        for row, (day, isin, kind, units, amount, tax) in enumerate(_DEMO_BOOKINGS, start=1)
    )
    tables = Tables(instruments, transactions, ())
    snapshot = PortfolioSnapshot(attempted_at=attempted_at, status=SnapshotStatus.COMPLETE)
    return JournalReadResult(snapshot, (), tables, build_ledger(transactions))
