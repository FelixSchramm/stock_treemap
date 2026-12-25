"""Synthetic checks of the pure risk core (ADR 0017); all names and amounts are invented."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from portfolio_dashboard.backend.codec import decode, encode
from portfolio_dashboard.ledger import Lot, Transaction, TransactionKind, build_ledger
from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import (
    CORRELATION_WEEKS,
    Concentration,
    Leverage,
    Risk,
    RiskPosition,
    StressRule,
    build_risk,
    correlations,
    weekly_returns,
)

AS_OF = date(2026, 12, 25)
D = Decimal


def weekly(*returns, weeks=52, end=AS_OF):
    """``returns`` repeated over ``weeks`` Fridays up to ``end``."""
    return {end - timedelta(weeks=i): D(returns[i % len(returns)]) for i in range(weeks)}


def stock(isin="A", value="1000", **fields):
    return RiskPosition(isin, D(10), None if value is None else D(value), **fields)


def product(isin="P", value="700", underlying="A", **fields):
    return RiskPosition(
        isin, D(100), D(value), leveraged=True, underlying_isin=underlying, **fields)


def leverage(*, short=False, factor="2"):
    """100 units at 5 EUR; the underlying went from 100 to 120 EUR."""
    return Leverage(short, D(factor), D(5), D(100), D(120))


def risk(positions, *, data=None, returns=None, benchmark=None, lots=(), problem=None):
    return build_risk(
        positions, as_of=AS_OF, lots=lots, leverage=data or {},
        returns=returns or {}, benchmark=benchmark or {}, problem=problem)


def cases(result: Risk):
    return {case.rule: case for case in result.stress}


def test_leverage_exposure_is_negative_for_a_short_product():
    long = risk([product()], data={"P": leverage()})
    short = risk([product()], data={"P": leverage(short=True)})

    assert long.products[0].exposure_eur.value == D(1200)
    assert long.products[0].move_eur.value == D(12)
    assert short.products[0].exposure_eur.value == D(-1200)
    assert short.products[0].move_eur.value == D(-12)
    assert short.leverage_eur.value == D(-1200)


@pytest.mark.parametrize(("value", "loss"), [("700", "-240"), ("200", "-200")])
def test_a_long_product_loses_at_most_its_value(value, loss):
    result = cases(risk([product(value=value)], data={"P": leverage()}))

    assert result[StressRule.LARGEST_LEVERAGE].effect_eur.value == D(loss)
    assert result[StressRule.LARGEST_UNDERLYINGS].effect_eur.value == D(loss)
    assert result[StressRule.LEVERAGE_LOST].effect_eur.value == -D(value)


@pytest.mark.parametrize("fields", [
    {"short": False, "factor": "0"}, {"short": False, "factor": "-1"},
    {"short": False, "factor": "NaN"},
])
def test_leverage_data_must_be_positive(fields):
    with pytest.raises(ValueError):
        leverage(**fields)


def test_stock_and_product_count_as_one_underlying():
    result = risk(
        [stock(), product(), product("Q", "300", None), stock("B", "500")],
        data={"P": leverage()})

    # Q has no data and no underlying: listed with a reason and counted at its value.
    assert result.value_eur.value == D(2500)
    assert result.underlyings == (
        Concentration("A", D(2200), D("88.000000")),
        Concentration("B", D(500), D("20.000000")),
        Concentration("Q", D(300), D("12.000000")),
    )
    missing = result.products[1]
    assert (missing.isin, missing.underlying, missing.value_eur) == ("Q", "Q", D(300))
    assert missing.exposure_eur.value is None and "Derivate" in missing.exposure_eur.reason
    assert missing.move_eur == missing.exposure_eur
    assert result.leverage_eur.value is None
    assert [(u.underlying, u.exposure_eur.value) for u in result.leverage_underlyings] == [
        ("A", D(1200)), ("Q", None)]
    assert result.top_three_percent.value == D(120)


def test_a_product_without_data_counts_at_its_value_on_its_underlying():
    result = risk([stock(), product()])

    assert result.underlyings == (Concentration("A", D(1700), D(100)),)
    assert result.leverage_underlyings[0].exposure_eur.value is None
    assert cases(result)[StressRule.LARGEST_LEVERAGE].effect_eur.value is None


def test_top_three_and_two_largest_underlyings_leave_out_net_shorts():
    result = risk(
        [stock("A", "400"), stock("B", "300"), stock("C", "200"), stock("E", "100"),
         product("P", "100", "F")],
        data={"P": leverage(short=True)})

    assert result.top_three_percent.value == D("81.818182")
    first = cases(result)[StressRule.LARGEST_UNDERLYINGS]
    assert first.affected == ("A", "B")
    assert (first.effect_eur.value, first.percent.value) == (D(-140), D("-12.727273"))
    # A net short exposure is no setback of the leverage case.
    assert cases(result)[StressRule.LARGEST_LEVERAGE].effect_eur.value is None


def test_a_short_product_gains_when_its_underlying_falls():
    result = risk([stock("A", "2000"), product()], data={"P": leverage(short=True)})

    # Shares lose 400, the short product gains 240 on net exposure 800.
    assert cases(result)[StressRule.LARGEST_UNDERLYINGS].effect_eur.value == D(-160)


def test_category_concentration_and_the_category_with_the_largest_loss():
    result = risk(
        [stock("A", "1000", category="Chips"), stock("B", "1500", category="Auto"),
         product("P", "700", "A", category="Hebel"), stock("C", "100")],
        data={"P": leverage(factor="10")})

    assert [(c.key, c.exposure_eur) for c in result.categories] == [
        ("Hebel", D(6000)), ("Auto", D(1500)), ("Chips", D(1000)), (None, D(100))]
    # The product is capped at 700, so Auto (375) is not the largest loss.
    second = cases(result)[StressRule.WORST_CATEGORY]
    assert (second.affected, second.effect_eur.value) == (("Hebel",), D(-700))


def test_without_a_category_there_is_no_category_case():
    case = cases(risk([stock()]))[StressRule.WORST_CATEGORY]

    assert case.effect_eur.value is None and case.percent.reason == case.effect_eur.reason


def test_a_category_that_gains_is_no_setback():
    result = risk(
        [stock(), product(category="Hebel")], data={"P": leverage(short=True)})

    assert cases(result)[StressRule.WORST_CATEGORY].effect_eur.value is None


def test_most_volatile_position_loses_half_its_value():
    returns = {"A": weekly("0.02", "-0.02"), "B": weekly("0.05", "-0.05")}
    plain = cases(risk([stock(), stock("B", "400")], returns=returns))
    # 1200 EUR exposure on 200 EUR value swings six times as much as A.
    levered = cases(risk(
        [stock(), stock("B", "400"), product(value="200")], data={"P": leverage()},
        returns=returns))

    assert (plain[StressRule.MOST_VOLATILE].affected,
            plain[StressRule.MOST_VOLATILE].effect_eur.value) == (("B",), D(-200))
    assert (levered[StressRule.MOST_VOLATILE].affected,
            levered[StressRule.MOST_VOLATILE].effect_eur.value) == (("P",), D(-100))
    assert cases(risk([stock()]))[StressRule.MOST_VOLATILE].effect_eur.value is None


def test_alternating_weeks_give_the_annual_volatility():
    result = risk(
        [stock()], returns={"A": weekly("0.01", "-0.01")},
        benchmark=weekly("0.02", "-0.02")).volatility

    assert result.percent.value.quantize(D("0.01")) == D("7.28")
    assert result.benchmark_percent.value.quantize(D("0.01")) == D("14.56")
    assert result.without_leverage_percent == result.percent


def test_worst_week_names_the_weakest_week_of_the_portfolio():
    crash = AS_OF - timedelta(weeks=7)
    result = risk(
        [stock()], returns={"A": weekly("0.01", "-0.01") | {crash: D("-0.08")}}).volatility

    assert (result.worst_week_percent.value, result.worst_week) == (D(-8), crash)


def test_leverage_products_weigh_by_exposure_and_count_as_cash_without():
    result = risk(
        [stock(), product()], data={"P": leverage()},
        returns={"A": weekly("0.01", "-0.01")}).volatility
    plain = risk([stock()], returns={"A": weekly("0.01", "-0.01")}).volatility

    # (1000 + 1200) / 1700 of the underlying; without the product 1000 / 1700.
    assert result.percent.value == pytest.approx(plain.percent.value * 22 / 17, D("0.00001"))
    assert result.without_leverage_percent.value == pytest.approx(
        plain.percent.value * 10 / 17, D("0.00001"))


def test_volatility_without_leverage_needs_series_for_the_shares():
    # The product is 12000 of 13000 EUR exposure, but the shares alone have no series.
    result = risk(
        [stock("B"), product()], data={"P": leverage(factor="20")},
        returns={"A": weekly("0.01", "-0.01")}).volatility
    only_products = risk(
        [product()], data={"P": leverage()}, returns={"A": weekly("0.01", "-0.01")}).volatility

    assert result.percent.value is not None
    assert result.without_leverage_percent.value is None
    assert result.without_leverage_percent.reason
    assert only_products.without_leverage_percent.value == 0


def test_risk_contributions_add_up_to_100_percent():
    result = risk(
        [stock(), stock("B", "500"), stock("C", "700")],
        returns={
            "A": weekly("0.03", "-0.01", "0.02"), "B": weekly("-0.02", "0.01"),
            "C": weekly("0"),
        }).volatility

    shares = {c.underlying: c.percent.value for c in result.contributions}
    assert sum(shares.values()) == pytest.approx(D(100), D("0.00001"))
    assert shares["C"] == 0
    assert shares["A"] > 0


def test_a_portfolio_without_movement_has_no_contributions():
    result = risk([stock()], returns={"A": weekly("0")}).volatility

    assert result.percent.value == 0
    assert result.contributions[0].percent.value is None


@pytest.mark.parametrize(("weeks", "available"), [(25, False), (26, True)])
def test_volatility_needs_26_weeks(weeks, available):
    result = risk(
        [stock()], returns={"A": weekly("0.01", "-0.01", weeks=weeks)},
        lots=[Lot(AS_OF, "A", D(10), D(1000))])

    assert (result.volatility.percent.value is not None) is available
    assert (result.volatility.contributions[0].percent.value is not None) is available
    if not available:
        assert result.volatility.percent.reason
        assert result.underlyings and result.lots


@pytest.mark.parametrize(("other", "available"), [("100", True), ("101", False)])
def test_at_most_10_percent_of_the_exposure_may_lack_a_series(other, available):
    result = risk(
        [stock("A", "900"), stock("B", other)], returns={"A": weekly("0.01", "-0.01")})

    volatility = result.volatility
    assert (volatility.percent.value is not None) is available
    assert volatility.without_leverage_percent.reason == volatility.percent.reason
    assert volatility.contributions[1].percent.value is None
    assert volatility.contributions[1].percent.reason
    assert result.top_three_percent.value == D(100)


def test_old_weeks_do_not_count_as_a_series():
    stale = weekly("0.01", "-0.01", end=AS_OF - timedelta(weeks=30))
    future = weekly("0.5", weeks=4, end=AS_OF + timedelta(weeks=4))

    assert risk([stock()], returns={"A": stale}).volatility.percent.value is None
    result = risk([stock()], returns={"A": weekly("0.01", "-0.01") | future}).volatility
    assert result.percent.value.quantize(D("0.01")) == D("7.28")


def test_series_need_26_common_weeks():
    result = risk(
        [stock(), stock("B")],
        returns={
            "A": weekly("0.01", "-0.01", weeks=30),
            "B": weekly("0.01", "-0.01", weeks=30, end=AS_OF - timedelta(weeks=10)),
        }, benchmark=weekly("0.01", "-0.01")).volatility

    assert result.percent.value is None and "gemeinsame" in result.percent.reason
    assert result.benchmark_percent.value is not None


def test_a_benchmark_with_too_few_weeks_is_not_available():
    result = risk(
        [stock()], returns={"A": weekly("0.01", "-0.01")},
        benchmark=weekly("0.01", weeks=25)).volatility

    assert result.percent.value is not None
    assert result.benchmark_percent.value is None and result.benchmark_percent.reason


def test_a_position_without_a_value_keeps_leverage_and_holding_periods():
    result = risk(
        [stock(value=None), product()], data={"P": leverage()},
        lots=[Lot(AS_OF, "A", D(10), D(1000))])

    assert result.value_eur.value is None and result.top_three_percent.value is None
    assert result.underlyings == result.categories == ()
    assert result.volatility.percent.value is None
    assert all(case.effect_eur.value is None for case in result.stress)
    assert result.leverage_eur.value == D(1200)
    assert result.lots


def test_an_empty_depot_has_no_percentages():
    result = risk([])

    assert result.top_three_percent.reason == "Das Depot hat keinen Wert."
    assert result.leverage_eur.value == 0


def test_a_journal_problem_makes_everything_unavailable():
    result = risk(
        [stock()], problem="Testproblem.", lots=[Lot(AS_OF, "A", D(10), D(1000))])

    assert result.value_eur.reason == result.leverage_eur.reason == "Testproblem."
    assert result.underlyings == result.products == result.lots == ()
    assert [case.rule for case in result.stress] == list(StressRule)


def test_lots_keep_their_own_purchase_date_through_sales_and_transfers():
    def txn(number, day, kind, units, isin="A", **fields):
        return Transaction(f"T{number}", day, isin, kind, D(units), number, **fields)

    first, second = date(2023, 3, 1), date(2025, 8, 1)
    ledger = build_ledger([
        txn(1, first, TransactionKind.BUY, 10, amount_eur=D(100)),
        txn(2, second, TransactionKind.BUY, 5, amount_eur=D(60)),
        txn(3, date(2026, 1, 9), TransactionKind.SALE, 8, amount_eur=D(90)),
        txn(4, first, TransactionKind.BUY, 3, "B", amount_eur=D(30)),
        txn(5, date(2026, 2, 6), TransactionKind.TRANSFER_OUT, 3, "B"),
        txn(6, date(2026, 2, 9), TransactionKind.TRANSFER_IN, 3, "C", reference="T5"),
    ])

    result = risk([], lots=ledger.lots)

    assert [(lot.isin, lot.day, lot.quantity, lot.over_24_months) for lot in result.lots] == [
        ("A", first, D(2), True), ("C", first, D(3), True), ("A", second, D(5), False)]
    assert result.lots[0].days == (AS_OF - first).days


@pytest.mark.parametrize(("day", "as_of", "old"), [
    (date(2024, 12, 25), date(2026, 12, 25), False),
    (date(2024, 12, 24), date(2026, 12, 25), True),
    (date(2024, 2, 29), date(2026, 2, 28), False),
    (date(2024, 2, 29), date(2026, 3, 1), True),
])
def test_only_lots_older_than_24_months_are_marked(day, as_of, old):
    result = build_risk(
        [], as_of=as_of, lots=[Lot(day, "A", D(1), D(1))], leverage={}, returns={},
        benchmark={})

    assert result.lots[0].over_24_months is old


def test_the_result_survives_the_snapshot_codec():
    result = risk(
        [stock(category="Chips"), product()], data={"P": leverage()},
        returns={"A": weekly("0.01", "-0.01")}, benchmark=weekly("0.01", "-0.01"),
        lots=[Lot(AS_OF, "A", D(10), D(1000))])

    assert decode(Risk, encode(result)) == result


def test_the_reason_for_an_unusable_leverage_tab_reaches_every_leverage_figure():
    result = build_risk(
        [stock(), product()], as_of=AS_OF, lots=(), leverage={}, returns={}, benchmark={},
        leverage_problem="Das Blatt fehlt.")

    figures = [result.leverage_eur, result.products[0].exposure_eur, result.products[0].move_eur,
               result.leverage_underlyings[0].exposure_eur]
    assert {(figure.value, figure.reason) for figure in figures} == {(None, "Das Blatt fehlt.")}


def test_weekly_returns_use_the_last_close_of_each_completed_week():
    """2026-12-25 is a Friday, so its week is completed only on Saturday."""
    closes = {
        date(2026, 12, 4): D(100), date(2026, 12, 7): D(90), date(2026, 12, 10): D(110),
        date(2026, 12, 18): D(99), date(2026, 12, 25): D(198)}

    friday = weekly_returns(closes, AS_OF)
    assert friday == {date(2026, 12, 12): D("0.1"), date(2026, 12, 19): D("-0.1")}
    saturday = weekly_returns(closes, AS_OF + timedelta(days=1))
    assert saturday == friday | {date(2026, 12, 26): D(1)}


def test_weekly_returns_never_span_two_weeks_or_a_split():
    fridays = [date(2026, 11, 6) + timedelta(weeks=n) for n in range(6)]
    closes = dict.fromkeys(fridays, D(100))
    weeks = [day + timedelta(days=1) for day in fridays]

    gap = {day: close for day, close in closes.items() if day != fridays[2]}
    assert list(weekly_returns(gap, AS_OF)) == [weeks[1], weeks[4], weeks[5]]
    for split, lost in ((fridays[2], weeks[2]), (fridays[2] + timedelta(days=1), weeks[3])):
        returns = weekly_returns(closes, AS_OF, splits=(split,))
        assert list(returns) == [week for week in weeks[1:] if week != lost]


@pytest.mark.parametrize("offset", range(7))
def test_a_full_history_gives_52_returns_on_every_weekday(offset):
    """The window of ``build_risk`` and the week keys must fit together."""
    as_of = AS_OF + timedelta(days=offset)
    closes = {as_of - timedelta(days=n): D(100 + n % 3) for n in range(54 * 7)}
    start = as_of - timedelta(weeks=52)
    assert sum(start < week <= as_of for week in weekly_returns(closes, as_of)) == 52


@pytest.mark.parametrize(("factor", "expected"), [("1", D(1)), ("-1", D(-1)), ("2", D(1))])
def test_the_same_or_mirrored_returns_correlate_fully(factor, expected):
    """AC3 (#366)."""
    portfolio = weekly("0.01", "-0.02", "0.03")
    other = {week: value * D(factor) for week, value in portfolio.items()}

    assert [f.value for f in correlations(portfolio, other)] == [expected, expected]


@pytest.mark.parametrize(("weeks", "available"), [
    (49, (True, True)), (48, (False, True)), (25, (False, True)), (24, (False, False)),
])
def test_fewer_weeks_than_a_window_give_a_reason(weeks, available):
    """AC3 (#366): both series must have every week of the window."""
    portfolio = weekly("0.01", "-0.02", "0.03")
    figures = correlations(portfolio, weekly("0.01", "-0.02", "0.03", weeks=weeks))

    for count, figure, computed in zip(CORRELATION_WEEKS, figures, available, strict=True):
        assert figure == (
            figure if computed
            else Figure(None, f"Weniger als {count} gemeinsame Wochenrenditen."))
        assert (figure.value is not None) is computed


def test_the_newest_common_weeks_fill_a_window():
    """A week one series lacks is replaced by an older one; older weeks do not count."""
    portfolio = weekly("0.01", "-0.02", "0.03")
    other = dict(portfolio)
    del other[AS_OF]
    other[min(other)] = D(5)  # the oldest of 52, outside both windows

    assert [f.value for f in correlations(portfolio, other)] == [D(1), D(1)]


def test_returns_that_never_move_have_no_correlation():
    figures = correlations(weekly("0.01", "-0.02"), weekly("0"))

    assert set(figures) == {Figure(None, "Keine Kursbewegung im Zeitraum.")}


def test_the_volatility_keeps_its_weekly_returns():
    """The correlation reads the same returns, also after storing the result."""
    series = weekly("0.01", "-0.02", "0.03")
    result = risk([stock()], returns={"A": series})
    unavailable = risk([stock()])

    assert result.volatility.weekly == series
    assert decode(Risk, encode(result)) == result
    assert unavailable.volatility.weekly == {}
