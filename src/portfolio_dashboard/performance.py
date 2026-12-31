"""Portfolio performance from the journal and given EUR prices (ADR 0017); pure.

Net purchases, value and gain per day, the same cash flows invested in
comparison ETFs, money-weighted (XIRR) and time-weighted return, realised/open
gain, booked taxes, estimated dividends, yearly figures and the sales summary.
Money is exact ``Decimal``. A missing figure is ``None`` with a German reason,
never 0.

Closes and dividends are EUR per unit as traded on that day: the caller undoes
later splits and converts currencies.
"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from math import exp, expm1, fsum

from portfolio_dashboard.ledger import (
    INFLOWS,
    Ledger,
    Sale,
    Transaction,
    TransactionKind,
    build_ledger,
)

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_HALF_CENT = Decimal("0.005")
_PRECISION = Decimal("0.000001")
_SHORT_HISTORY = "Weniger als ein Jahr Historie."
_UNVALUED = "Mindestens eine offene Position hat keinen Wert."
_GAP = "An einem Tag mit Buchung oder Dividende fehlt ein Kurs."
_NO_ETF_CLOSE = "Kein ETF-Kurs am oder vor dem ersten Handelstag."
_START_AFTER_AS_OF = "Der Starttag liegt nach dem Stichtag."
_NO_OPENING_CLOSE = (
    "Für mindestens eine Anfangsposition fehlt ein Schlusskurs vor dem Starttag."
)
_EMPTY_AFTER_START = "Ab dem Starttag gibt es weder Anfangsbestand noch Buchungen."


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
class IndexPoint:
    day: date
    level_eur: Decimal


@dataclass(frozen=True, slots=True)
class TimeWeighted:
    """Return independent of when money came in. ``annual_percent`` is per
    365-day year; ``index`` is "100 Euro seit dem ersten Kauf" and ends before
    the first day whose factor is unknown."""

    total_percent: Figure
    annual_percent: Figure
    index: tuple[IndexPoint, ...] = ()


@dataclass(frozen=True, slots=True)
class Variant:
    gain_eur: Figure
    xirr_percent: Figure


@dataclass(frozen=True, slots=True)
class Year:
    """One calendar year, or its part since the first booking or up to the
    valuation day. No return is annualised."""

    year: int
    net_purchases_eur: Decimal
    gain_eur: Figure
    realized_eur: Decimal
    taxes_eur: Figure
    xirr_percent: Figure
    twr_percent: Figure
    etf_percent: Mapping[str, Figure]


@dataclass(frozen=True, slots=True)
class InstrumentResult:
    isin: str
    realized_eur: Decimal


@dataclass(frozen=True, slots=True)
class SalesSummary:
    """Disposals by result in whole cents; ``losses_eur`` is negative. ``best``
    and ``weakest`` rank each instrument's net realised result."""

    gains: int
    gains_eur: Decimal
    losses: int
    losses_eur: Decimal
    zero: int
    best: tuple[InstrumentResult, ...]
    weakest: tuple[InstrumentResult, ...]


@dataclass(frozen=True, slots=True)
class SaleRef:
    day: date
    isin: str


@dataclass(frozen=True, slots=True)
class Comparison:
    """The portfolio's daily net purchases invested in one ETF. ``lead_eur`` is
    the portfolio gain minus the ETF gain. ``twr`` follows the ETF's closes on
    the days the portfolio held units overnight."""

    symbol: str
    units: Figure
    value_eur: Figure
    gain_eur: Figure
    lead_eur: Figure
    xirr_percent: Figure
    twr: TimeWeighted
    curve: tuple[Point, ...] = ()


@dataclass(frozen=True, slots=True)
class Performance:
    """``gain_eur`` and ``xirr_percent`` are before taxes and without dividends;
    ``after_tax`` deducts the booked taxes, ``with_dividends`` adds the
    estimated ones. ``twr`` includes the estimated dividends."""

    as_of: date
    net_purchases_eur: Figure
    value_eur: Figure
    gain_eur: Figure
    realized_eur: Figure
    open_eur: Figure
    xirr_percent: Figure
    taxes_eur: Figure
    dividends_eur: Figure
    after_tax: Variant
    with_dividends: Variant
    twr: TimeWeighted
    curve: tuple[Point, ...] = ()
    comparisons: tuple[Comparison, ...] = ()
    largest_trades: tuple[TradeDay, ...] = ()
    years: tuple[Year, ...] = ()
    sales: SalesSummary | None = None
    missing_tax_entries: tuple[SaleRef, ...] = ()


@dataclass(frozen=True, slots=True)
class DepotPerformance:
    """The stored result of a run: the figures plus what a view needs to name
    instruments and disclose gaps. ``names`` is per ISIN, ``estimated`` lists
    the ISINs with an estimated price series, ``missing`` holds the German
    reason per ISIN or ETF symbol without a usable one and ``start`` is the
    optional first day applied to the calculation."""

    performance: Performance
    names: Mapping[str, str]
    estimated: tuple[str, ...]
    largest_estimated_share_percent: Decimal | None
    missing: Mapping[str, str]
    start: date | None = None


def xirr(flows: Sequence[tuple[date, Decimal]]) -> Figure:
    """Money-weighted return per 365-day year in percent.

    :param flows: cash flows in day order from the owner's side (paid in is
        negative), ending with the current value on the valuation day.
    :return: the only rate that discounts the flows to zero, else a reason.
    """
    if not flows or (flows[-1][0] - flows[0][0]).days < 365:
        return Figure(None, _SHORT_HISTORY)
    # A mistyped booking year would overflow the float powers below.
    if (flows[-1][0] - flows[0][0]).days > 50 * 365:
        return Figure(None, "Historie über 50 Jahre; Buchungsdaten prüfen.")
    return _rate(flows, 365)


def _rate(flows: Sequence[tuple[date, Decimal]], period_days: int) -> Figure:
    """The only rate per ``period_days`` in percent that discounts the flows to
    the first day to zero, else a reason."""
    terms = [((day - flows[0][0]).days / period_days, float(amount))
             for day, amount in flows]

    def npv(growth: float) -> float:
        """Present value of the flows at ``growth`` = ln(1 + rate)."""
        return fsum(amount * exp(-growth * years) for years, amount in terms)

    # Flows may change sign often, so look for every root: rates -99.99 % to
    # 2 200 000 % in steps of about one percent of (1 + rate).
    samples = [(x / 100, npv(x / 100) > 0) for x in range(-1000, 1001)]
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
    # Adding zero turns the "-0" of a flat period into 0.
    return Figure(Decimal(expm1(low) * 100).quantize(_PRECISION) + _ZERO)


def _last_close(
    days: Sequence[date], closes: Mapping[date, Decimal], day: date
) -> Decimal | None:
    """Close of ``day``, or of the last earlier day with one."""
    index = bisect_right(days, day)
    return closes[days[index - 1]] if index else None


def _cash_flows(
    transactions: Sequence[Transaction],
) -> tuple[dict[date, Decimal], dict[date, Decimal]]:
    """Gross purchases and sale proceeds per day.

    A linked transfer moves cost between ISINs and is no cash flow. A transfer-in
    without a reference carries its own cost, so it counts as a purchase;
    otherwise realised plus open gain would not add up to the total gain.
    """
    bought: dict[date, Decimal] = defaultdict(Decimal)
    sold: dict[date, Decimal] = defaultdict(Decimal)
    for txn in transactions:
        if txn.kind is TransactionKind.SALE:
            sold[txn.day] += txn.amount_eur
        elif txn.kind in INFLOWS and not (
            txn.kind is TransactionKind.TRANSFER_IN and txn.reference is not None
        ):
            bought[txn.day] += txn.amount_eur
    return bought, sold


def _units(txn: Transaction) -> Decimal:
    """Units the row adds to the holding; negative for an outflow."""
    return txn.quantity if txn.kind in INFLOWS else -txn.quantity


def _settled(transactions: Sequence[Transaction]) -> list[Transaction]:
    """The journal with linked transfers-out moved to the day of their transfer-in.

    Units in transit still belong to the portfolio, else the days between would
    look like a total loss.
    """
    arrivals = {txn.reference: txn.day for txn in transactions
                if txn.kind is TransactionKind.TRANSFER_IN}
    return [replace(txn, day=arrivals.get(txn.txn_id, txn.day)) for txn in transactions]


def _dividends(
    transactions: Sequence[Transaction],
    per_unit: Mapping[str, Mapping[date, Decimal]],
    as_of: date,
) -> dict[date, Decimal]:
    """Estimated gross dividends per ex-date for the units held before it."""
    rows: dict[str, list[Transaction]] = defaultdict(list)
    for txn in transactions:
        rows[txn.isin].append(txn)
    paid: dict[date, Decimal] = defaultdict(Decimal)
    for isin, amounts in per_unit.items():
        for ex_day, amount in amounts.items():
            if ex_day > as_of or amount <= 0:
                continue
            held = sum((_units(t) for t in rows.get(isin, ()) if t.day < ex_day), _ZERO)
            if held:
                paid[ex_day] += held * amount
    return dict(paid)


def _daily(
    transactions: Sequence[Transaction],
    closes: Mapping[str, Mapping[date, Decimal]],
    grid: Sequence[date],
    value: Decimal | None,
    unvalued: frozenset[str],
) -> dict[date, tuple[Decimal | None, bool]]:
    """Value and whether units are held after each ``grid`` day.

    The value is None if a held position has no close; ``grid`` ends on the
    valuation day, whose value is ``value``.
    """
    trades: dict[date, list[Transaction]] = defaultdict(list)
    for txn in transactions:
        trades[txn.day].append(txn)
    series = {isin: sorted(prices) for isin, prices in closes.items()}
    held: dict[str, Decimal] = defaultdict(Decimal)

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

    result = {}
    for day in grid:
        for txn in trades.get(day, ()):
            held[txn.isin] += _units(txn)
        # The last day is the depot value itself, so all areas agree.
        total = value if day == grid[-1] else day_value(day)
        result[day] = (total, any(held.values()))
    return result


def _curve(
    days: Mapping[date, tuple[Decimal | None, bool]],
    flows: Mapping[date, Decimal],
    shown: frozenset[date],
) -> tuple[Point, ...]:
    """Portfolio points of the complete days among ``shown``."""
    net, points = _ZERO, []
    for day, (value, _) in days.items():
        net += flows.get(day, _ZERO)
        if value is not None and day in shown:
            points.append(Point(day, net, value, value - net))
    return tuple(points)


def _portfolio_factors(
    days: Mapping[date, tuple[Decimal | None, bool]],
    bought: Mapping[date, Decimal],
    sold: Mapping[date, Decimal],
    dividends: Mapping[date, Decimal],
) -> dict[date, Decimal | None]:
    """(value + sales + dividends) / (previous value + purchases) per day."""
    factors: dict[date, Decimal | None] = {}
    previous = _ZERO
    for day, (value, _) in days.items():
        paid_in = bought.get(day, _ZERO)
        paid_out = sold.get(day, _ZERO) + dividends.get(day, _ZERO)
        if value is None:
            # Without cash flows the next complete day covers this one exactly.
            factors[day] = None if paid_in or paid_out else _ONE
            continue
        capital = previous + paid_in
        factors[day] = (value + paid_out) / capital if capital else _ONE
        previous = value
    return factors


def _etf_factors(
    series: Sequence[date],
    closes: Mapping[date, Decimal],
    days: Mapping[date, tuple[Decimal | None, bool]],
) -> dict[date, Decimal]:
    """Close-to-close factor per day; 1 if the portfolio held nothing overnight."""
    factors, previous, invested = {}, None, False
    for day, (_, held) in days.items():
        close = _last_close(series, closes, day)
        factors[day] = close / previous if invested and previous else _ONE
        previous, invested = close, held
    return factors


def _compound(factors: Iterable[Decimal | None]) -> Decimal | None:
    """Product of the daily factors; None if one is unknown."""
    growth = _ONE
    for factor in factors:
        if factor is None:
            return None
        growth *= factor
    return growth


def _percent(growth: Decimal) -> Figure:
    """A growth factor as return in percent."""
    # Adding zero turns a rounding residue of "-0" into 0, as in ``_rate``.
    return Figure(((growth - 1) * _HUNDRED).quantize(_PRECISION) + _ZERO)


def _time_weighted(
    factors: Mapping[date, Decimal | None],
    shown: frozenset[date],
    history_days: int,
    reason: str | None,
) -> TimeWeighted:
    """Chain the daily factors; ``reason`` says why there is no total."""
    level, index = _HUNDRED, []
    for day, factor in factors.items():
        if factor is None:
            break
        level *= factor
        if day in shown:
            index.append(IndexPoint(day, level.quantize(_PRECISION)))
    if reason is not None:
        total = annual = Figure(None, reason)
    else:
        growth = level / _HUNDRED
        total = _percent(growth)
        annual = (
            Figure(None, _SHORT_HISTORY) if history_days < 365
            else _percent(growth ** (Decimal(365) / history_days))
        )
    return TimeWeighted(total, annual, tuple(index))


def _unavailable_time_weighted(reason: str) -> TimeWeighted:
    """A time-weighted return without any figure."""
    missing = Figure(None, reason)
    return TimeWeighted(missing, missing)


def _unavailable_comparison(
    symbol: str, reason: str, twr: TimeWeighted | None = None
) -> Comparison:
    """A comparison without any money figure, for one common reason."""
    missing = Figure(None, reason)
    return Comparison(
        symbol, missing, missing, missing, missing, missing,
        twr or _unavailable_time_weighted(reason))


def _comparison(
    symbol: str,
    closes: Mapping[date, Decimal],
    flows: Mapping[date, Decimal],
    curve: Sequence[Point],
    days: Mapping[date, tuple[Decimal | None, bool]],
    shown: frozenset[date],
    as_of: date,
    gain: Figure,
) -> tuple[Comparison, dict[date, Decimal] | None]:
    """Buy units with every day's net purchase, sell them with every net sale.

    :return: the comparison and the ETF's daily factors, None if the closes
        start after the portfolio.
    """
    closes = {day: close for day, close in closes.items() if close > 0}
    series = sorted(closes)
    if not series or series[0] > min(flows, default=as_of):
        return _unavailable_comparison(symbol, _NO_ETF_CLOSE), None
    first = next(iter(days))
    if series[0] > first:  # units held before the first purchase, e.g. a free allotment
        factors, twr = None, _unavailable_time_weighted(_NO_ETF_CLOSE)
    else:
        factors = _etf_factors(series, closes, days)
        twr = _time_weighted(factors, shown, (as_of - first).days, None)
    units, held_after = _ZERO, []
    for day, amount in flows.items():
        close = _last_close(series, closes, day)
        units += amount / close
        if units < 0:
            if units * close < -_HALF_CENT:
                return _unavailable_comparison(
                    symbol, "Entnahmen übersteigen den Wert der ETF-Anteile.", twr), factors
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
        value = held * _last_close(series, closes, point.day) if held else _ZERO
        points.append(Point(
            point.day, point.net_purchases_eur, value, value - point.net_purchases_eur))
    value = units * _last_close(series, closes, as_of)
    own_gain = value - sum(flows.values(), _ZERO)
    return Comparison(
        symbol,
        Figure(units),
        Figure(value),
        Figure(own_gain),
        gain if gain.value is None else Figure(gain.value - own_gain),
        xirr([*((day, -amount) for day, amount in flows.items()), (as_of, value)]),
        twr,
        tuple(points),
    ), factors


def _taxes(sales: Sequence[Transaction]) -> Figure:
    """Booked tax of the sales; no sum if none of them has an entry."""
    booked = [txn.tax_eur for txn in sales if txn.tax_eur is not None]
    if sales and not booked:
        return Figure(None, "Steuern nicht erfasst.")
    return Figure(sum(booked, _ZERO))


def _variant(
    flows: Mapping[date, Decimal],
    extra: Mapping[date, Decimal],
    value: Figure,
    as_of: date,
) -> Variant:
    """Gain and XIRR when the owner also receives ``extra`` per day (tax < 0)."""
    if value.value is None:
        return Variant(value, value)
    received = {day: -amount for day, amount in flows.items()}
    for day, amount in extra.items():
        received[day] = received.get(day, _ZERO) + amount
    gain = value.value - sum(flows.values(), _ZERO) + sum(extra.values(), _ZERO)
    return Variant(
        Figure(gain), xirr([*sorted(received.items()), (as_of, value.value)]))


def _years(
    days: Mapping[date, tuple[Decimal | None, bool]],
    flows: Mapping[date, Decimal],
    disposals: Sequence[Sale],
    sale_rows: Sequence[Transaction],
    factors: Mapping[date, Decimal | None],
    etf_factors: Mapping[str, Mapping[date, Decimal] | None],
    comparisons: Sequence[Comparison],
    as_of: date,
) -> tuple[Year, ...]:
    """Figures per calendar year; ``days`` holds every earlier 31 December."""
    first = next(iter(days))
    result = []
    for year in range(first.year, as_of.year + 1):
        start = first if year == first.year else date(year - 1, 12, 31)
        end = min(date(year, 12, 31), as_of)
        opening = _ZERO if year == first.year else days[start][0]
        closing = days[end][0]
        traded = [(day, amount) for day, amount in flows.items() if day.year == year]
        net = sum((amount for _, amount in traded), _ZERO)
        in_year = [day for day in days if day.year == year]
        if opening is None or closing is None:
            gain = money_weighted = time_weighted = Figure(
                None, "Zum Jahresbeginn oder Jahresende fehlt ein Wert.")
        else:
            gain = Figure(closing - opening - net)
            # The period runs from the first to the last money in the portfolio;
            # empty months around it would annualise the return.
            money = [(day, amount) for day, amount in (
                (start, -opening), *((day, -amount) for day, amount in traded),
                (end, closing)) if amount]
            money_weighted = _rate(
                money, max((money[-1][0] - money[0][0]).days, 1) if money else 1)
            growth = _compound(factors[day] for day in in_year)
            time_weighted = Figure(None, _GAP) if growth is None else _percent(growth)
        result.append(Year(
            year,
            net,
            gain,
            sum((sale.realized_eur for sale in disposals if sale.day.year == year), _ZERO),
            _taxes([txn for txn in sale_rows if txn.day.year == year]),
            money_weighted,
            time_weighted,
            {
                c.symbol: c.twr.total_percent if etf_factors[c.symbol] is None
                else _percent(_compound(etf_factors[c.symbol][day] for day in in_year))
                for c in comparisons
            },
        ))
    return tuple(result)


def _sales_summary(disposals: Sequence[Sale]) -> SalesSummary:
    """Count and add up gains and losses; rank the instruments."""
    gains = [s.realized_eur for s in disposals if s.realized_eur >= _HALF_CENT]
    losses = [s.realized_eur for s in disposals if s.realized_eur <= -_HALF_CENT]
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for sale in disposals:
        totals[sale.isin] += sale.realized_eur
    ranked = sorted(
        (InstrumentResult(isin, total) for isin, total in totals.items()),
        key=lambda r: (r.realized_eur, r.isin))
    return SalesSummary(
        len(gains),
        sum(gains, _ZERO),
        len(losses),
        sum(losses, _ZERO),
        len(disposals) - len(gains) - len(losses),
        tuple(sorted(ranked, key=lambda r: (-r.realized_eur, r.isin))[:5]),
        tuple(ranked[:5]),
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


def _cut_at_start(
    transactions: Sequence[Transaction],
    closes: Mapping[str, Mapping[date, Decimal]],
    start: date,
) -> tuple[Sequence[Transaction], str | None]:
    """Turn a valid journal into an equivalent one starting on ``start``.

    Units left from bookings before ``start`` become one unlinked transfer-in
    per ISIN at the last non-negative EUR close before ``start``. A linked
    transfer-out before ``start`` whose transfer-in arrives on or after
    ``start`` is moved to ``start`` ahead of that day's bookings so its units
    stay in transit and carry their opening value without a cash flow.
    """
    if not any(txn.day < start for txn in transactions):
        return transactions, None
    in_transit = {
        txn.reference for txn in transactions
        if txn.kind is TransactionKind.TRANSFER_IN
        and txn.reference is not None
        and txn.day >= start
    }
    before = [
        txn for txn in transactions
        if txn.day < start and txn.txn_id not in in_transit
    ]
    carried = [
        txn for txn in transactions
        if txn.day < start and txn.txn_id in in_transit
    ]
    after = [txn for txn in transactions if txn.day >= start]
    opening_ledger = build_ledger(before)
    opening = []
    for isin, holding in opening_ledger.holdings.items():
        if not holding.quantity:
            continue
        earlier = {
            day: close for day, close in closes.get(isin, {}).items()
            if close >= 0 and day < start
        }
        if not earlier:
            return (), _NO_OPENING_CLOSE
        # Control prefixes keep opening lots (\x00) and carried transfers-out
        # (\x01) ahead of bookings on ``start`` in (day, txn_id) ledger order.
        opening.append(Transaction(
            f"\x00opening:{isin}", start, isin, TransactionKind.TRANSFER_IN,
            holding.quantity, 0, amount_eur=holding.quantity * earlier[max(earlier)],
        ))
    carried_ids = {txn.txn_id for txn in carried}
    moved = [replace(txn, txn_id=f"\x01{txn.txn_id}", day=start) for txn in carried]
    after = [
        replace(txn, reference=f"\x01{txn.reference}")
        if txn.reference in carried_ids else txn
        for txn in after
    ]
    cut = (*opening, *moved, *after)
    if not cut:
        return (), _EMPTY_AFTER_START
    return cut, None


def build_performance(
    transactions: Sequence[Transaction],
    *,
    as_of: date,
    values: Mapping[str, Decimal | None],
    closes: Mapping[str, Mapping[date, Decimal]],
    etf_closes: Mapping[str, Mapping[date, Decimal]],
    dividends: Mapping[str, Mapping[date, Decimal]] | None = None,
    rejected_rows: int = 0,
    problem: str | None = None,
    start: date | None = None,
) -> Performance:
    """Performance of the journal up to the valuation day.

    :param transactions: all accepted journal rows.
    :param as_of: valuation day of the depot values.
    :param values: EUR value per ISIN of the open positions on ``as_of``, taken
        from the stored depot bundle.
    :param closes: EUR closes per traded ISIN for the earlier days.
    :param etf_closes: EUR closes per comparison ETF symbol.
    :param dividends: estimated gross EUR per unit per traded ISIN and ex-date.
    :param rejected_rows: journal rows the parser refused.
    :param problem: why the quantities of a sound journal cannot be trusted,
        e.g. a split while held.
    :param start: optional first day to include; holdings from before it start
        at their last EUR close before ``start``.
    :return: figures, curves and comparisons; all "n. v." for a faulty journal
        or a given ``problem``.
    """
    ledger = build_ledger(transactions)
    problem = _journal_problem(transactions, ledger, rejected_rows, as_of) or problem
    if problem is None and start is not None:
        if start > as_of:
            problem = _START_AFTER_AS_OF
        else:
            cut, problem = _cut_at_start(transactions, closes, start)
            if problem is None and cut is not transactions:
                transactions = cut
                ledger = build_ledger(transactions)
    if problem is not None:
        missing = Figure(None, problem)
        variant = Variant(missing, missing)
        return Performance(
            as_of, missing, missing, missing, missing, missing, missing,
            missing, missing, variant, variant, _unavailable_time_weighted(problem),
            comparisons=tuple(_unavailable_comparison(s, problem) for s in etf_closes),
        )

    bought, sold = _cash_flows(transactions)
    flows = {
        day: amount for day in sorted({*bought, *sold})
        if (amount := bought.get(day, _ZERO) - sold.get(day, _ZERO))
    }
    net = sum(flows.values(), _ZERO)
    open_isins = [isin for isin, h in ledger.holdings.items() if h.quantity]
    unvalued = frozenset(isin for isin in open_isins if values.get(isin) is None)
    if unvalued:
        value = gain = realized = open_gain = money_weighted = Figure(None, _UNVALUED)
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
    moves = _settled(transactions)
    paid = _dividends(moves, dividends or {}, as_of)
    first = min(txn.day for txn in transactions)
    known = {txn.day for txn in transactions}.union(
        paid, *closes.values(), *etf_closes.values())
    shown = frozenset(day for day in known if first <= day < as_of) | {as_of}
    # Year ends are valued too, but are no points of a curve by themselves.
    year_ends = {date(year, 12, 31) for year in range(first.year, as_of.year)}
    days = _daily(moves, closes, sorted(shown | year_ends), value.value, unvalued)
    curve = _curve(days, flows, shown)

    factors = _portfolio_factors(days, bought, sold, paid)
    complete = frozenset(point.day for point in curve)
    gap = value.reason if value.value is None else _GAP if None in factors.values() else None
    time_weighted = _time_weighted(factors, complete, (as_of - first).days, gap)

    compared = [
        _comparison(symbol, prices, flows, curve, days, complete, as_of, gain)
        for symbol, prices in etf_closes.items()
    ]
    comparisons = tuple(comparison for comparison, _ in compared)

    sale_rows = sorted(
        (txn for txn in transactions if txn.kind is TransactionKind.SALE),
        key=lambda t: (t.day, t.txn_id))
    taxes = _taxes(sale_rows)
    taxed: dict[date, Decimal] = defaultdict(Decimal)
    for txn in sale_rows:
        if txn.tax_eur is not None:
            taxed[txn.day] -= txn.tax_eur
    largest = sorted(flows.items(), key=lambda flow: (-abs(flow[1]), flow[0]))[:3]
    return Performance(
        as_of, Figure(net), value, gain, realized, open_gain, money_weighted,
        taxes,
        Figure(sum(paid.values(), _ZERO)),
        Variant(taxes, taxes) if taxes.value is None
        else _variant(flows, taxed, value, as_of),
        _variant(flows, paid, value, as_of),
        time_weighted,
        curve,
        comparisons,
        tuple(TradeDay(day, amount) for day, amount in largest),
        _years(
            days, flows, ledger.sales, sale_rows, factors,
            {comparison.symbol: daily for comparison, daily in compared},
            comparisons, as_of),
        _sales_summary(ledger.sales),
        tuple(
            SaleRef(txn.day, txn.isin) for txn in sale_rows if txn.tax_eur is None),
    )
