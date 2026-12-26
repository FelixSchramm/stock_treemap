"""Portfolio risk from positions, FIFO lots, leverage data and weekly returns (ADR 0017); pure.

Concentration by underlying and category, leverage exposure, five stress cases,
volatility and risk contributions of today's weights, the correlation of other
listings with them, and the age of the remaining lots. Exposure and effects are signed EUR, percentages refer to the
portfolio value. A missing figure is ``None`` with a German reason, never 0.

The leverage exposure is a linear approximation, never a price for a product. A
product without leverage data counts at its value.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import Enum
from statistics import StatisticsError, correlation, mean, stdev

from portfolio_dashboard.ledger import Lot
from portfolio_dashboard.models import DataWarning
from portfolio_dashboard.performance import _PRECISION, _UNVALUED, Figure

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
CORRELATION_WEEKS = (49, 25)
_WEEKS = 52
_MIN_WEEKS = 26
_MAX_UNCOVERED = Decimal("0.1")
_UNDERLYING_FALL = Decimal("0.2")
_CATEGORY_FALL = Decimal("0.25")
_POSITION_FALL = Decimal("0.5")
_NO_LEVERAGE_DATA = "Keine Hebeldaten im Blatt Derivate."
_NO_VALUE = "Das Depot hat keinen Wert."
_UNCOVERED = (
    "Für mehr als 10 % der Positionssumme gibt es keine Kursreihe mit mindestens "
    "26 Wochen.")
_FEW_WEEKS = "Weniger als 26 gemeinsame Wochenrenditen."
_NO_MOVEMENT = "Keine Kursbewegung im Zeitraum."


@dataclass(frozen=True, slots=True)
class RiskPosition:
    """One open position. ``leveraged`` marks a product of type Derivat, whose
    ``underlying_isin`` is the ``basiswert_isin`` of its instrument row."""

    isin: str
    quantity: Decimal
    value_eur: Decimal | None
    category: str | None = None
    leveraged: bool = False
    underlying_isin: str | None = None

    @property
    def underlying(self) -> str:
        """ISIN under which the position is concentrated."""
        if self.leveraged and self.underlying_isin:
            return self.underlying_isin
        return self.isin


@dataclass(frozen=True, slots=True)
class Leverage:
    """Leverage data of one product; underlying prices are EUR at purchase and now."""

    short: bool
    factor: Decimal
    price_eur: Decimal
    underlying_purchase_eur: Decimal
    underlying_now_eur: Decimal

    def __post_init__(self) -> None:
        for value in (self.factor, self.price_eur, self.underlying_purchase_eur,
                      self.underlying_now_eur):
            if not (isinstance(value, Decimal) and value.is_finite() and value > 0):
                raise ValueError("leverage data must be positive Decimals")

    def exposure(self, quantity: Decimal) -> Decimal:
        """EUR that move with the underlying; negative for a short product."""
        amount = (quantity * self.price_eur * self.factor * self.underlying_now_eur
                  / self.underlying_purchase_eur)
        return -amount if self.short else amount


@dataclass(frozen=True, slots=True)
class Concentration:
    """One underlying ISIN or category; ``key`` None is "no category"."""

    key: str | None
    exposure_eur: Decimal
    percent: Decimal


@dataclass(frozen=True, slots=True)
class LeverageProduct:
    """``move_eur`` is the effect of a 1 % rise of the underlying. ``underlying``
    is the product's own ISIN if no underlying is named."""

    isin: str
    underlying: str
    value_eur: Decimal | None
    exposure_eur: Figure
    move_eur: Figure


@dataclass(frozen=True, slots=True)
class LeverageUnderlying:
    """All leverage products on one underlying."""

    underlying: str
    exposure_eur: Figure
    move_eur: Figure


class StressRule(Enum):
    """The fixed stress cases, each on its own with all else unchanged."""

    LARGEST_UNDERLYINGS = "largest_underlyings"
    WORST_CATEGORY = "worst_category"
    MOST_VOLATILE = "most_volatile"
    LARGEST_LEVERAGE = "largest_leverage"
    LEVERAGE_LOST = "leverage_lost"


@dataclass(frozen=True, slots=True)
class StressCase:
    """``affected`` names what the rule picked: underlying ISINs, the category,
    the position ISIN or the leverage product ISINs."""

    rule: StressRule
    affected: tuple[str, ...]
    effect_eur: Figure
    percent: Figure


@dataclass(frozen=True, slots=True)
class Contribution:
    """Share of one underlying in the variance of the weekly portfolio return."""

    underlying: str
    percent: Figure


@dataclass(frozen=True, slots=True)
class Volatility:
    """Percent per year with today's weights; ``worst_week`` is the date key of
    the weakest week. ``weekly`` holds the portfolio returns behind ``percent``
    and is empty without it."""

    percent: Figure
    benchmark_percent: Figure
    without_leverage_percent: Figure
    worst_week_percent: Figure
    worst_week: date | None = None
    contributions: tuple[Contribution, ...] = ()
    weekly: Mapping[date, Decimal] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LotAge:
    isin: str
    day: date
    quantity: Decimal
    days: int
    over_24_months: bool


@dataclass(frozen=True, slots=True)
class Risk:
    """``leverage_eur`` is the net exposure of all leverage products; ``lots``
    are oldest first."""

    as_of: date
    value_eur: Figure
    top_three_percent: Figure
    underlyings: tuple[Concentration, ...]
    categories: tuple[Concentration, ...]
    leverage_eur: Figure
    products: tuple[LeverageProduct, ...]
    leverage_underlyings: tuple[LeverageUnderlying, ...]
    stress: tuple[StressCase, ...]
    volatility: Volatility
    lots: tuple[LotAge, ...]


@dataclass(frozen=True, slots=True)
class ReportDate:
    """Next report date of one open stock; without one ``reason`` says why."""

    isin: str
    day: date | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class DepotRisk:
    """The stored result of a run: the figures plus what a view needs beside
    them. ``names`` is per ISIN of the positions and their underlyings, as far
    as Instrumente has a row; ``leverage_warnings`` are the notes on the tab
    Derivate."""

    risk: Risk
    names: Mapping[str, str]
    report_dates: tuple[ReportDate, ...]
    leverage_warnings: tuple[DataWarning, ...] = ()


def weekly_returns(
    closes: Mapping[date, Decimal], as_of: date, *, splits: Sequence[date] = ()
) -> dict[date, Decimal]:
    """Returns of the completed weeks (0.01 is +1 %), keyed by their Saturday.

    A week needs a close of its own and one in the week before, else its return
    would cover several weeks.

    :param closes: positive closes per day.
    :param as_of: valuation day; a week is completed from its Saturday on.
    :param splits: split days of closes as traded, which jump on them.
    """
    last: dict[date, date] = {}
    for day in sorted(closes):
        week = day + timedelta(days=(5 - day.weekday()) % 7)
        if week <= as_of:
            last[week] = day
    returns = {}
    for week, day in last.items():
        before = last.get(week - timedelta(weeks=1))
        if before is not None and not any(before < split <= day for split in splits):
            returns[week] = closes[day] / closes[before] - 1
    return returns


def correlations(
    portfolio: Mapping[date, Decimal], other: Mapping[date, Decimal]
) -> tuple[Figure, ...]:
    """Correlation per window of ``CORRELATION_WEEKS``, over the newest weeks
    both series of weekly returns have.

    :param portfolio: ``Volatility.weekly``.
    :param other: weekly EUR returns keyed alike.
    """
    common = sorted(portfolio.keys() & other.keys())
    figures = []
    for count in CORRELATION_WEEKS:
        weeks = common[-count:]
        if len(weeks) < count:
            figures.append(Figure(None, f"Weniger als {count} gemeinsame Wochenrenditen."))
            continue
        try:
            value = correlation(
                [float(portfolio[week]) for week in weeks],
                [float(other[week]) for week in weeks])
        except StatisticsError:  # one side never moved
            figures.append(Figure(None, _NO_MOVEMENT))
        else:
            figures.append(Figure(Decimal(value).quantize(_PRECISION)))
    return tuple(figures)


def _share(amount: Decimal, value: Decimal) -> Decimal:
    """``amount`` in percent of the portfolio value."""
    # Adding zero turns "-0" into 0.
    return (amount / value * _HUNDRED).quantize(_PRECISION) + _ZERO


def _lot_ages(lots: Sequence[Lot], as_of: date) -> tuple[LotAge, ...]:
    """Age per remaining lot, oldest first."""
    today = (as_of.year, as_of.month, as_of.day)
    return tuple(
        LotAge(
            lot.isin, lot.day, lot.quantity, (as_of - lot.day).days,
            # Compared as numbers, so a 29 February needs no special case.
            (lot.day.year + 2, lot.day.month, lot.day.day) < today)
        for lot in sorted(lots, key=lambda lot: (lot.day, lot.isin)))


def _move(exposure: Figure) -> Figure:
    """Effect of a 1 % rise of the underlying."""
    if exposure.value is None:
        return exposure
    return Figure(exposure.value / _HUNDRED)


def _net(exposures: Iterable[Figure]) -> Figure:
    """Sum of the exposures; no partial sum if one is unknown."""
    total = _ZERO
    for figure in exposures:
        if figure.value is None:
            return figure
        total += figure.value
    return Figure(total)


def _product(
    position: RiskPosition, exposure: Decimal | None, missing: str
) -> LeverageProduct:
    """One row of the leverage list; without data ``missing`` says why."""
    figure = Figure(exposure, None if exposure is not None else missing)
    return LeverageProduct(
        position.isin, position.underlying, position.value_eur, figure, _move(figure))


def _leverage_underlyings(
    products: Sequence[LeverageProduct],
) -> tuple[LeverageUnderlying, ...]:
    """Leverage exposure per underlying."""
    grouped: dict[str, list[Figure]] = defaultdict(list)
    for product in products:
        grouped[product.underlying].append(product.exposure_eur)
    result = []
    for underlying, exposures in grouped.items():
        total = _net(exposures)
        result.append(LeverageUnderlying(underlying, total, _move(total)))
    return tuple(result)


def _concentration(
    pairs: Iterable[tuple[str | None, Decimal]], value: Decimal
) -> tuple[Concentration, ...]:
    """Exposure per key, largest first."""
    totals: dict[str | None, Decimal] = defaultdict(Decimal)
    for key, amount in pairs:
        totals[key] += amount
    return tuple(
        Concentration(key, amount, _share(amount, value))
        for key, amount in sorted(totals.items(), key=lambda t: (-t[1], t[0] or "")))


def _fall(
    positions: Iterable[RiskPosition], amounts: Mapping[str, Decimal], fall: Decimal
) -> Decimal:
    """Effect of the underlyings falling by ``fall``; a long position loses at
    most its value and a short one gains."""
    return sum((max(-fall * amounts[p.isin], -p.value_eur) for p in positions), _ZERO)


def _case(
    rule: StressRule, affected: tuple[str, ...], effect: Decimal, value: Decimal
) -> StressCase:
    """A stress case with its effect in euros and percent."""
    return StressCase(
        rule, affected, Figure(effect + _ZERO), Figure(_share(effect, value)))


def _no_case(rule: StressRule, reason: str) -> StressCase:
    """A stress case nothing qualifies for."""
    missing = Figure(None, reason)
    return StressCase(rule, (), missing, missing)


def _stress(
    positions: Sequence[RiskPosition],
    amounts: Mapping[str, Decimal],
    value: Decimal,
    underlyings: Sequence[Concentration],
    leverage_underlyings: Mapping[str, Decimal],
    series: Mapping[str, Mapping[date, Decimal]],
) -> tuple[StressCase, ...]:
    """The five stress cases in the order of ``StressRule``.

    :param leverage_underlyings: exposure per underlying of the products with
        leverage data.
    :param series: weekly returns per underlying with enough weeks.
    """

    def on(keys: Sequence[str]) -> list[RiskPosition]:
        return [p for p in positions if p.underlying in keys]

    largest = tuple(c.key for c in underlyings if c.exposure_eur > 0)[:2]
    first = (
        _case(StressRule.LARGEST_UNDERLYINGS, largest,
              _fall(on(largest), amounts, _UNDERLYING_FALL), value)
        if largest else
        _no_case(StressRule.LARGEST_UNDERLYINGS, "Kein Basiswert mit Kursrisiko."))

    effects = {
        category: _fall(
            [p for p in positions if p.category == category], amounts, _CATEGORY_FALL)
        for category in {p.category for p in positions if p.category}
    }
    worst = min(effects, key=lambda name: (effects[name], name), default=None)
    # A category of short products gains, which is no setback.
    if worst is not None and effects[worst] < 0:
        second = _case(StressRule.WORST_CATEGORY, (worst,), effects[worst], value)
    else:
        second = _no_case(
            StressRule.WORST_CATEGORY, "Keine Kategorie verliert bei fallenden Kursen.")

    # A product swings as much more than its underlying as its exposure exceeds
    # its value.
    swings = {
        p.isin: abs(amounts[p.isin]) / p.value_eur * stdev(series[p.underlying].values())
        for p in positions if p.underlying in series and p.value_eur
    }
    if swings:
        isin = min(swings, key=lambda i: (-swings[i], i))
        lost = next(p.value_eur for p in positions if p.isin == isin) * _POSITION_FALL
        third = _case(StressRule.MOST_VOLATILE, (isin,), -lost, value)
    else:
        third = _no_case(
            StressRule.MOST_VOLATILE, "Keine Position mit mindestens 26 Wochenrenditen.")

    long_only = {key: amount for key, amount in leverage_underlyings.items() if amount > 0}
    if long_only:
        key = min(long_only, key=lambda k: (-long_only[k], k))
        fourth = _case(
            StressRule.LARGEST_LEVERAGE, (key,),
            _fall(on((key,)), amounts, _UNDERLYING_FALL), value)
    else:
        fourth = _no_case(
            StressRule.LARGEST_LEVERAGE,
            "Kein Long-Kursrisiko aus Hebelprodukten mit Hebeldaten.")

    products = [p for p in positions if p.leveraged]
    fifth = _case(
        StressRule.LEVERAGE_LOST, tuple(p.isin for p in products),
        -sum((p.value_eur for p in products), _ZERO), value)
    return first, second, third, fourth, fifth


def _weekly(
    amounts: Mapping[str, Decimal],
    series: Mapping[str, Mapping[date, Decimal]],
    weeks: Sequence[date],
    value: Decimal,
) -> dict[str, list[Decimal]]:
    """Part of each underlying with a series in the weekly portfolio return."""
    return {
        key: [amount / value * series[key][week] for week in weeks]
        for key, amount in amounts.items() if key in series
    }


def _total(parts: Mapping[str, Sequence[Decimal]], count: int) -> list[Decimal]:
    """Weekly portfolio return; underlyings without a series do not move it."""
    return [sum((part[i] for part in parts.values()), _ZERO) for i in range(count)]


def _annual(returns: Sequence[Decimal]) -> Figure:
    """Sample standard deviation of weekly returns as percent per year."""
    deviation = stdev(returns) * Decimal(_WEEKS).sqrt()
    return Figure((deviation * _HUNDRED).quantize(_PRECISION))


def _uncovered(
    positions: Sequence[RiskPosition],
    amounts: Mapping[str, Decimal],
    series: Mapping[str, Mapping[date, Decimal]],
) -> bool:
    """Whether more than 10 % of the exposure has no price series."""
    gross = sum((abs(amounts[p.isin]) for p in positions), _ZERO)
    missing = sum(
        (abs(amounts[p.isin]) for p in positions if p.underlying not in series), _ZERO)
    return missing > gross * _MAX_UNCOVERED


def _unavailable_volatility(
    reason: str, underlyings: Sequence[Concentration] = (), benchmark: Figure | None = None
) -> Volatility:
    """No portfolio figure, for one common reason."""
    missing = Figure(None, reason)
    return Volatility(
        missing, benchmark or missing, missing, missing,
        contributions=tuple(Contribution(c.key, missing) for c in underlyings))


def _volatility(
    positions: Sequence[RiskPosition],
    amounts: Mapping[str, Decimal],
    value: Decimal,
    underlyings: Sequence[Concentration],
    series: Mapping[str, Mapping[date, Decimal]],
    benchmark: Mapping[date, Decimal],
) -> Volatility:
    """Volatility, worst week and risk contributions of today's weights.

    :param series: weekly returns per underlying with enough weeks.
    :param benchmark: weekly returns of the MSCI World within the same window.
    """
    reason = _UNCOVERED if _uncovered(positions, amounts, series) else None
    weeks: list[date] = []
    if reason is None:
        weeks = sorted(set.intersection(*(set(s) for s in series.values())))
        if len(weeks) < _MIN_WEEKS:
            reason = _FEW_WEEKS

    # The same weeks as the portfolio, so both figures compare.
    compared = [
        benchmark[week] for week in (weeks if reason is None else sorted(benchmark))
        if week in benchmark]
    world = (
        _annual(compared) if len(compared) >= _MIN_WEEKS
        else Figure(None, "Für den MSCI World fehlen Wochenrenditen."))
    if reason is not None:
        return _unavailable_volatility(reason, underlyings, world)

    parts = _weekly({c.key: c.exposure_eur for c in underlyings}, series, weeks, value)
    returns = _total(parts, len(weeks))
    unleveraged = [p for p in positions if not p.leveraged]
    cash = {p.underlying: amounts[p.isin] for p in unleveraged}
    # Large products can cover the portfolio while the shares alone lack series.
    without_leverage = (
        Figure(None, _UNCOVERED) if _uncovered(unleveraged, amounts, series)
        else _annual(_total(_weekly(cash, series, weeks, value), len(weeks))))
    worst, worst_week = min(zip(returns, weeks, strict=True))

    average = mean(returns)
    deviations = [r - average for r in returns]
    variance = sum((d * d for d in deviations), _ZERO)

    def contribution(key: str) -> Figure:
        """Covariance with the portfolio in percent of its variance."""
        if key not in parts:
            return Figure(None, "Keine Kursreihe.")
        if not variance:
            return Figure(None, _NO_MOVEMENT)
        covariance = sum(
            (x * d for x, d in zip(parts[key], deviations, strict=True)), _ZERO)
        return Figure(_share(covariance, variance))

    return Volatility(
        _annual(returns),
        world,
        without_leverage,
        Figure(_share(worst, Decimal(1))),
        worst_week,
        tuple(Contribution(c.key, contribution(c.key)) for c in underlyings),
        dict(zip(weeks, returns, strict=True)),
    )


def _unavailable(
    as_of: date,
    reason: str,
    *,
    leverage_eur: Figure | None = None,
    products: tuple[LeverageProduct, ...] = (),
    leverage_underlyings: tuple[LeverageUnderlying, ...] = (),
    lots: tuple[LotAge, ...] = (),
) -> Risk:
    """A result without any figure that needs the portfolio value."""
    missing = Figure(None, reason)
    return Risk(
        as_of, missing, missing, (), (), leverage_eur or missing, products,
        leverage_underlyings, tuple(_no_case(rule, reason) for rule in StressRule),
        _unavailable_volatility(reason), lots)


def build_risk(
    positions: Sequence[RiskPosition],
    *,
    as_of: date,
    lots: Sequence[Lot],
    leverage: Mapping[str, Leverage],
    returns: Mapping[str, Mapping[date, Decimal]],
    benchmark: Mapping[date, Decimal],
    problem: str | None = None,
    leverage_problem: str | None = None,
) -> Risk:
    """Risk of the open positions on the valuation day.

    :param positions: all open positions, one per ISIN.
    :param as_of: valuation day.
    :param lots: remaining FIFO lots of the journal (``Ledger.lots``).
    :param leverage: leverage data per product ISIN.
    :param returns: weekly EUR returns (0.01 is +1 %) per underlying ISIN, keyed
        by the same date for the same completed week. Only observed prices; an
        estimated series would understate the swings.
    :param benchmark: weekly EUR returns of the MSCI World, keyed alike.
    :param problem: why the journal cannot be trusted, e.g. rejected rows.
    :param leverage_problem: why there is no leverage data at all, e.g. a tab
        that could not be read.
    :return: the figures; all "n. v." for a given ``problem``. A position without
        a value leaves only leverage exposure and holding periods.
    """
    if problem is not None:
        return _unavailable(as_of, problem)
    known = {
        p.isin: leverage[p.isin].exposure(p.quantity)
        for p in positions if p.leveraged and p.isin in leverage
    }
    products = tuple(
        _product(p, known.get(p.isin), leverage_problem or _NO_LEVERAGE_DATA)
        for p in positions if p.leveraged)
    leverage_eur = _net(product.exposure_eur for product in products)
    by_underlying = _leverage_underlyings(products)
    ages = _lot_ages(lots, as_of)

    unvalued = any(p.value_eur is None for p in positions)
    value = None if unvalued else sum((p.value_eur for p in positions), _ZERO)
    if not value:
        return _unavailable(
            as_of, _UNVALUED if unvalued else _NO_VALUE, leverage_eur=leverage_eur,
            products=products, leverage_underlyings=by_underlying, lots=ages)

    amounts = {p.isin: known.get(p.isin, p.value_eur) for p in positions}
    underlyings = _concentration(
        ((p.underlying, amounts[p.isin]) for p in positions), value)
    categories = _concentration(
        ((p.category, amounts[p.isin]) for p in positions), value)
    top = [c.exposure_eur for c in underlyings if c.exposure_eur > 0][:3]

    start = as_of - timedelta(weeks=_WEEKS)

    def window(weekly: Mapping[date, Decimal]) -> dict[date, Decimal]:
        """The returns of the last 52 weeks."""
        return {week: r for week, r in weekly.items() if start < week <= as_of}

    series = {}
    for p in positions:
        # A product without a named underlying has no series of its own.
        if p.leveraged and not p.underlying_isin:
            continue
        recent = window(returns.get(p.underlying, {}))
        if len(recent) >= _MIN_WEEKS:
            series[p.underlying] = recent

    # Only products with data, so one without does not hide the whole stress case.
    known_underlyings: dict[str, Decimal] = defaultdict(Decimal)
    for p in positions:
        if p.isin in known:
            known_underlyings[p.underlying] += known[p.isin]

    return Risk(
        as_of,
        Figure(value),
        Figure(_share(sum(top, _ZERO), value)),
        underlyings,
        categories,
        leverage_eur,
        products,
        by_underlying,
        _stress(positions, amounts, value, underlyings, known_underlyings, series),
        _volatility(positions, amounts, value, underlyings, series, window(benchmark)),
        ages,
    )
