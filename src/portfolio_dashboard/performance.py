"""Portfolio performance from the journal and given EUR prices (ADR 0017); pure.

Net purchases, value and gain per day, the same cash flows invested in
comparison ETFs, money-weighted return (XIRR) and realised/open gain. Money is
exact ``Decimal``. A missing figure is ``None`` with a German reason, never 0.

Closes are EUR per unit as traded on that day: the caller undoes later splits
and converts currencies.
"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import exp, expm1, fsum

from portfolio_dashboard.ledger import (
    INFLOWS,
    Ledger,
    Transaction,
    TransactionKind,
    build_ledger,
)

_ZERO = Decimal(0)
_HALF_CENT = Decimal("0.005")


@dataclass(frozen=True, slots=True)
class Figure:
    """One figure; without a ``value`` the ``reason`` says why."""

    value: Decimal | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Point:
    """One complete day of a curve; ``gain_eur`` is value minus net purchases."""

    day: date
    net_purchases_eur: Decimal
    value_eur: Decimal
    gain_eur: Decimal


@dataclass(frozen=True, slots=True)
class TradeDay:
    day: date
    net_eur: Decimal


@dataclass(frozen=True, slots=True)
class Comparison:
    """The portfolio's daily net purchases invested in one ETF. ``lead_eur`` is
    the portfolio gain minus the ETF gain."""

    symbol: str
    units: Figure
    value_eur: Figure
    gain_eur: Figure
    lead_eur: Figure
    xirr_percent: Figure
    curve: tuple[Point, ...] = ()


@dataclass(frozen=True, slots=True)
class Performance:
    as_of: date
    net_purchases_eur: Figure
    value_eur: Figure
    gain_eur: Figure
    realized_eur: Figure
    open_eur: Figure
    xirr_percent: Figure
    curve: tuple[Point, ...] = ()
    comparisons: tuple[Comparison, ...] = ()
    largest_trades: tuple[TradeDay, ...] = ()


def xirr(flows: Sequence[tuple[date, Decimal]]) -> Figure:
    """Money-weighted return per 365-day year in percent.

    :param flows: cash flows in day order from the owner's side (paid in is
        negative), ending with the current value on the valuation day.
    :return: the only rate that discounts the flows to zero, else a reason.
    """
    if not flows or (flows[-1][0] - flows[0][0]).days < 365:
        return Figure(None, "Weniger als ein Jahr Historie.")
    terms = [((day - flows[0][0]).days / 365, float(amount)) for day, amount in flows]
    # A mistyped booking year would overflow the float powers below.
    if terms[-1][0] > 50:
        return Figure(None, "Historie über 50 Jahre; Buchungsdaten prüfen.")

    def npv(growth: float) -> float:
        """Present value of the flows at ``growth`` = ln(1 + rate)."""
        return fsum(amount * exp(-growth * years) for years, amount in terms)

    # Flows may change sign often, so look for every root: rates -99.99 % to
    # 2 200 000 % in steps of about one percent of (1 + rate).
    samples = [(x / 100, value > 0) for x in range(-1000, 1001) if (value := npv(x / 100))]
    brackets = [(a, b) for a, b in zip(samples, samples[1:]) if a[1] != b[1]]
    if len(brackets) != 1:
        return Figure(None, "Keine eindeutige Lösung.")
    (low, positive), (high, _) = brackets[0]
    for _ in range(60):
        middle = (low + high) / 2
        if (npv(middle) > 0) == positive:
            low = middle
        else:
            high = middle
    return Figure(Decimal(expm1(low) * 100).quantize(Decimal("0.000001")))


def _last_close(
    days: Sequence[date], closes: Mapping[date, Decimal], day: date
) -> Decimal | None:
    """Close of ``day``, or of the last earlier day with one."""
    index = bisect_right(days, day)
    return closes[days[index - 1]] if index else None


def _net_purchases(transactions: Sequence[Transaction]) -> dict[date, Decimal]:
    """Nonzero cash flow per day in day order; purchases positive.

    A linked transfer moves cost between ISINs and is no cash flow. A transfer-in
    without a reference carries its own cost, so it counts as a purchase;
    otherwise realised plus open gain would not add up to the total gain.
    """
    flows: dict[date, Decimal] = defaultdict(Decimal)
    for txn in transactions:
        if txn.kind is TransactionKind.SALE:
            flows[txn.day] -= txn.amount_eur
        elif txn.kind in INFLOWS and not (
            txn.kind is TransactionKind.TRANSFER_IN and txn.reference is not None
        ):
            flows[txn.day] += txn.amount_eur
    return {day: flows[day] for day in sorted(flows) if flows[day]}


def _curve(
    transactions: Sequence[Transaction],
    flows: Mapping[date, Decimal],
    closes: Mapping[str, Mapping[date, Decimal]],
    grid: Sequence[date],
    value: Decimal | None,
    unvalued: frozenset[str],
) -> tuple[Point, ...]:
    """Portfolio points of the complete days; ``grid`` ends on the valuation day."""
    trades: dict[date, list[Transaction]] = defaultdict(list)
    for txn in transactions:
        trades[txn.day].append(txn)
    series = {isin: sorted(prices) for isin, prices in closes.items()}
    held: dict[str, Decimal] = defaultdict(Decimal)
    net = _ZERO

    def day_value(day: date) -> Decimal | None:
        """Value of the held units on ``day``; None if one has no close."""
        total = _ZERO
        for isin, quantity in held.items():
            if not quantity:
                continue
            days = series[isin]
            close = _last_close(days, closes[isin], day)
            # A series without a current value is not carried past its end.
            if close is None or (isin in unvalued and day > days[-1]):
                return None
            total += quantity * close
        return total

    points = []
    for day in grid:
        for txn in trades.get(day, ()):
            held[txn.isin] += txn.quantity if txn.kind in INFLOWS else -txn.quantity
        net += flows.get(day, _ZERO)
        # The last point is the depot value itself, so all areas agree.
        total = value if day == grid[-1] else day_value(day)
        if total is not None:
            points.append(Point(day, net, total, total - net))
    return tuple(points)


def _unavailable_comparison(symbol: str, reason: str) -> Comparison:
    """A comparison without any figure, for one common reason."""
    missing = Figure(None, reason)
    return Comparison(symbol, missing, missing, missing, missing, missing)


def _comparison(
    symbol: str,
    closes: Mapping[date, Decimal],
    flows: Mapping[date, Decimal],
    curve: Sequence[Point],
    as_of: date,
    gain: Figure,
) -> Comparison:
    """Buy units with every day's net purchase, sell them with every net sale."""
    closes = {day: close for day, close in closes.items() if close > 0}
    days = sorted(closes)
    if not days or days[0] > min(flows, default=as_of):
        return _unavailable_comparison(
            symbol, "Kein ETF-Kurs am oder vor dem ersten Handelstag.")
    units, held_after = _ZERO, []
    for day, amount in flows.items():
        close = _last_close(days, closes, day)
        units += amount / close
        if units < 0:
            if units * close < -_HALF_CENT:
                return _unavailable_comparison(
                    symbol, "Entnahmen übersteigen den Wert der ETF-Anteile.")
            units = _ZERO  # rounding residue of selling everything
        held_after.append(units)
    flow_days = list(flows)

    def units_on(day: date) -> Decimal:
        """ETF units held after the net purchases up to ``day``."""
        index = bisect_right(flow_days, day)
        return held_after[index - 1] if index else _ZERO

    points = []
    for point in curve:
        held = units_on(point.day)
        # Without units the series need not reach back to this day.
        value = held * _last_close(days, closes, point.day) if held else _ZERO
        points.append(Point(
            point.day, point.net_purchases_eur, value, value - point.net_purchases_eur))
    value = units * _last_close(days, closes, as_of)
    own_gain = value - sum(flows.values(), _ZERO)
    return Comparison(
        symbol,
        Figure(units),
        Figure(value),
        Figure(own_gain),
        gain if gain.value is None else Figure(gain.value - own_gain),
        xirr([*((day, -amount) for day, amount in flows.items()), (as_of, value)]),
        tuple(points),
    )


def _journal_problem(
    transactions: Sequence[Transaction], ledger: Ledger, rejected_rows: int, as_of: date
) -> str | None:
    """Why the journal cannot support any figure, or None."""
    if rejected_rows:
        return "Das Journal enthält abgelehnte Zeilen."
    if ledger.invalid:
        return "Das Journal ist in sich widersprüchlich."
    if not transactions:
        return "Das Journal enthält keine Transaktionen."
    if any(txn.day > as_of for txn in transactions):
        return "Das Journal enthält Buchungen nach dem Stichtag."
    return None


def build_performance(
    transactions: Sequence[Transaction],
    *,
    as_of: date,
    values: Mapping[str, Decimal | None],
    closes: Mapping[str, Mapping[date, Decimal]],
    etf_closes: Mapping[str, Mapping[date, Decimal]],
    rejected_rows: int = 0,
) -> Performance:
    """Performance of the journal up to the valuation day.

    :param transactions: all accepted journal rows.
    :param as_of: valuation day of the depot values.
    :param values: EUR value per ISIN of the open positions on ``as_of``, taken
        from the stored depot bundle.
    :param closes: EUR closes per traded ISIN for the earlier days.
    :param etf_closes: EUR closes per comparison ETF symbol.
    :param rejected_rows: journal rows the parser refused.
    :return: figures, curves and comparisons; all "n. v." for a faulty journal.
    """
    ledger = build_ledger(transactions)
    problem = _journal_problem(transactions, ledger, rejected_rows, as_of)
    if problem is not None:
        missing = Figure(None, problem)
        return Performance(
            as_of, missing, missing, missing, missing, missing, missing,
            comparisons=tuple(_unavailable_comparison(s, problem) for s in etf_closes),
        )

    flows = _net_purchases(transactions)
    net = sum(flows.values(), _ZERO)
    open_isins = [isin for isin, h in ledger.holdings.items() if h.quantity]
    unvalued = frozenset(isin for isin in open_isins if values.get(isin) is None)
    if unvalued:
        value = gain = realized = open_gain = money_weighted = Figure(
            None, "Mindestens eine offene Position hat keinen Wert.")
    else:
        total = sum((values[isin] for isin in open_isins), _ZERO)
        value = Figure(total)
        gain = Figure(total - net)
        realized = Figure(sum((sale.realized_eur for sale in ledger.sales), _ZERO))
        open_gain = Figure(total - sum((lot.cost_eur for lot in ledger.lots), _ZERO))
        money_weighted = xirr(
            [*((day, -amount) for day, amount in flows.items()), (as_of, total)])

    closes = {
        isin: {day: close for day, close in closes.get(isin, {}).items() if close >= 0}
        for isin in ledger.holdings
    }
    first = min(txn.day for txn in transactions)
    known = {txn.day for txn in transactions}.union(*closes.values(), *etf_closes.values())
    grid = [*sorted(day for day in known if first <= day < as_of), as_of]
    curve = _curve(transactions, flows, closes, grid, value.value, unvalued)
    largest = sorted(flows.items(), key=lambda flow: (-abs(flow[1]), flow[0]))[:3]
    return Performance(
        as_of, Figure(net), value, gain, realized, open_gain, money_weighted, curve,
        tuple(
            _comparison(symbol, prices, flows, curve, as_of, gain)
            for symbol, prices in etf_closes.items()
        ),
        tuple(TradeDay(day, amount) for day, amount in largest),
    )
