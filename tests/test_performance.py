"""Performance core (ADR 0017) with synthetic journals and prices only."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from portfolio_dashboard.backend.codec import decode, encode
from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.performance import (
    Performance,
    SaleRef,
    build_performance,
    xirr,
)

A, B, C = "XX0000000001", "XX0000000002", "XX0000000003"
K = TransactionKind
BUY_DAY, SALE_DAY, END = date(2025, 1, 2), date(2025, 6, 2), date(2026, 1, 2)
CENT = Decimal("0.01")


def d(value):
    return Decimal(str(value))


def txn(txn_id, day, isin, kind, qty, amount=None, reference=None, tax=None):
    return Transaction(txn_id, day, isin, kind, d(qty), 2,
                       None if amount is None else d(amount), reference,
                       tax_eur=None if tax is None else d(tax))


def prices(*pairs):
    return {day: d(close) for day, close in pairs}


TRADES = (
    txn("T1", BUY_DAY, A, K.BUY, 10, 1000),
    txn("T2", SALE_DAY, A, K.SALE, 5, 700),
)
CLOSES = {A: prices((BUY_DAY, 100), (SALE_DAY, 140))}
ETF = prices((BUY_DAY, 100), (SALE_DAY, 140), (END, 120))


def run(trades=TRADES, *, values=None, closes=None, etfs=None, **kwargs):
    kwargs.setdefault("as_of", END)
    return build_performance(
        trades,
        values={A: d(650)} if values is None else values,
        closes=CLOSES if closes is None else closes,
        etf_closes={"ETF": ETF} if etfs is None else etfs,
        **kwargs,
    )


def index(time_weighted):
    return [(p.day, p.level_eur) for p in time_weighted.index]


def test_net_purchases_gain_realised_and_open():
    result = run()
    assert result.net_purchases_eur.value == 300
    assert result.gain_eur.value == 350
    assert result.realized_eur.value == 200
    assert result.open_eur.value == 150
    assert result.value_eur.value == 650
    assert [(p.day, p.net_purchases_eur, p.value_eur, p.gain_eur) for p in result.curve] == [
        (BUY_DAY, 1000, 1000, 0),
        (SALE_DAY, 300, 700, 400),
        (END, 300, 650, 350),
    ]
    assert [(t.day, t.net_eur) for t in result.largest_trades] == [
        (BUY_DAY, 1000), (SALE_DAY, -700)]


def test_largest_trades_are_the_three_biggest_net_days_in_either_direction():
    days = [BUY_DAY + timedelta(days=n) for n in range(5)]
    trades = (
        txn("T1", days[0], A, K.BUY, 10, 500),
        txn("T2", days[1], A, K.BUY, 1, 300),
        txn("T3", days[1], A, K.SALE, 1, 250),  # net 50
        txn("T4", days[2], A, K.SALE, 5, 900),
        txn("T5", days[3], A, K.SAVINGS_PLAN, 1, 100),
        txn("T6", days[4], A, K.BUY, 1, 100),
    )
    assert [(t.day, t.net_eur) for t in run(trades).largest_trades] == [
        (days[2], -900), (days[0], 500), (days[3], 100)]


def test_etf_replication_buys_and_sells_at_the_days_close():
    (etf,) = run().comparisons
    assert etf.symbol == "ETF"
    assert etf.units.value == 5
    assert etf.value_eur.value == 600
    assert etf.gain_eur.value == 300
    assert etf.lead_eur.value == 50
    assert etf.xirr_percent.value is not None
    assert [(p.day, p.value_eur, p.gain_eur) for p in etf.curve] == [
        (BUY_DAY, 1000, 0), (SALE_DAY, 700, 400), (END, 600, 300)]


def test_xirr_of_one_year():
    start = date(2025, 1, 1)
    end = start + timedelta(days=365)
    assert xirr([(start, d(-1000)), (end, d(1100))]).value == d(10)
    result = run(TRADES[:1], values={A: d(1100)}, etfs={}, as_of=BUY_DAY + timedelta(days=365))
    assert result.xirr_percent.value == d(10)


@pytest.mark.parametrize(("flows", "reason"), [
    # 364 days of history.
    ([(0, -1000), (364, 1100)], "Weniger als ein Jahr"),
    ([], "Weniger als ein Jahr"),
    ([(0, -1000), (100 * 365, 1100)], "Historie über 50 Jahre"),
    # -100 + 230/(1+r) - 132/(1+r)^2 is zero at 10 % and at 20 %.
    ([(0, -100), (365, 230), (730, -132)], "Keine eindeutige"),
    # Zero at 100 % and, without changing sign, at 0 %.
    ([(0, -1000), (365, 4000), (730, -5000), (1095, 2000)], "Keine eindeutige"),
    # Nothing came back: no rate discounts the flows to zero.
    ([(0, -1000), (365, 0)], "Keine eindeutige"),
])
def test_xirr_without_a_figure_says_why(flows, reason):
    figure = xirr([(date(2025, 1, 1) + timedelta(days=n), d(a)) for n, a in flows])
    assert figure.value is None
    assert figure.reason.startswith(reason)


def test_xirr_finds_the_only_rate_of_flows_that_change_sign_often():
    start = date(2025, 1, 1)
    flows = [(start, -1000), (start + timedelta(100), 200), (start + timedelta(200), -300),
             (start + timedelta(365), 1210)]
    figure = xirr([(day, d(amount)) for day, amount in flows])
    assert 0 < figure.value < 20


def test_realised_plus_open_equals_gain_with_transfers_losses_and_busy_days():
    mid = date(2025, 3, 3)
    trades = (
        txn("T01", BUY_DAY, A, K.BUY, 3, 100),
        txn("T02", BUY_DAY, B, K.BUY, 100, "250.55"),
        txn("T03", BUY_DAY, C, K.TRANSFER_IN, 7, "70.07"),
        txn("T04", mid, A, K.SALE, 1, "41.17"),
        txn("T05", mid, A, K.SAVINGS_PLAN, 2, "83.33"),
        txn("T06", mid, A, K.SALE, 3, "99.99"),
        txn("T07", SALE_DAY, B, K.TRANSFER_OUT, 100),
        txn("T08", SALE_DAY, A, K.TRANSFER_IN, 9, reference="T07"),
        txn("T09", SALE_DAY, A, K.SALE, 4, "123.45"),
        txn("T10", SALE_DAY, C, K.TRANSFER_OUT, 7),  # total loss
    )
    result = run(trades, values={A: d("211.11")}, closes={}, etfs={})
    assert result.net_purchases_eur.value == d("239.34")
    assert result.gain_eur.value == d("-28.23")
    total = result.realized_eur.value + result.open_eur.value
    assert total.quantize(CENT) == result.gain_eur.value.quantize(CENT)
    assert result.open_eur.value != 0 and result.realized_eur.value != 0


def test_trade_without_a_session_uses_the_last_earlier_close():
    early = BUY_DAY - timedelta(days=3)
    result = run(etfs={"ETF": prices((early, 100), (SALE_DAY - timedelta(1), 140))})
    (etf,) = result.comparisons
    assert etf.units.value == 5
    assert etf.value_eur.value == 700
    assert result.curve[0].day == BUY_DAY  # not the ETF's earlier session


def test_closes_that_are_no_prices_count_as_missing():
    day = BUY_DAY + timedelta(days=1)
    result = run(TRADES[:1], closes={A: prices((BUY_DAY, 100), (day, -1))},
                 etfs={"ETF": prices((BUY_DAY, 100), (day, 0))})
    assert [p.value_eur for p in result.curve] == [1000, 1000, 650]
    assert result.comparisons[0].value_eur.value == 1000


def test_withdrawals_above_the_etf_value_only_stop_that_comparison():
    crashed = prices((BUY_DAY, 100), (SALE_DAY, 50), (END, 50))
    low, fine = run(etfs={"LOW": crashed, "ETF": ETF}).comparisons
    assert low.value_eur.value is None and low.lead_eur.value is None
    assert "Entnahmen" in low.gain_eur.reason and low.curve == ()
    assert fine.value_eur.value == 600


def test_selling_the_whole_etf_position_leaves_no_rounding_residue():
    # 100/3 + 100/3 is 1E-26 less than 200/3 in 28 digits.
    trades = (
        txn("T1", BUY_DAY, A, K.BUY, 1, 100),
        txn("T2", BUY_DAY + timedelta(days=1), A, K.BUY, 1, 100),
        txn("T3", SALE_DAY, A, K.SALE, 2, 200),
    )
    thirds = prices((BUY_DAY, 3))
    (etf,) = run(trades, values={}, etfs={"ETF": thirds}).comparisons
    assert etf.units.value == 0 and etf.value_eur.value == 0


def test_etf_without_a_close_for_the_first_trade_is_unavailable():
    late, empty = run(etfs={"LATE": prices((SALE_DAY, 1)), "NONE": {}}).comparisons
    assert late.units.value is None and empty.units.value is None
    assert late.units.reason.startswith("Kein ETF-Kurs")


def test_etf_series_need_not_cover_days_before_the_first_purchase():
    early = BUY_DAY - timedelta(days=30)
    trades = (txn("T0", early, B, K.TRANSFER_IN, 1, 0), *TRADES)
    result = run(trades, values={A: d(650), B: d(1)}, closes={**CLOSES, B: prices((early, 1))})
    (etf,) = result.comparisons
    assert etf.curve[0].day == early and etf.curve[0].value_eur == 0
    assert etf.value_eur.value == 600
    # Its own return would silently leave out the nights before the series starts.
    for figure in (etf.twr.total_percent, result.years[0].etf_percent["ETF"]):
        assert figure.value is None and "Kein ETF-Kurs" in figure.reason


def test_journal_without_any_cash_flow_still_has_a_gain():
    trades = (txn("T1", BUY_DAY, A, K.TRANSFER_IN, 1, 0),)
    result = run(trades, values={A: d(5)})
    assert result.gain_eur.value == 5 and result.largest_trades == ()
    assert result.comparisons[0].lead_eur.value == 5


@pytest.mark.parametrize(("trades", "kwargs", "reason"), [
    (TRADES, {"rejected_rows": 1}, "abgelehnte Zeilen"),
    ((*TRADES, txn("T3", END, B, K.SALE, 1, 5)), {}, "widersprüchlich"),
    ((), {}, "keine Transaktionen"),
    (TRADES, {"as_of": BUY_DAY}, "nach dem Stichtag"),
])
def test_faulty_journal_makes_everything_unavailable(trades, kwargs, reason):
    result = run(trades, **kwargs)
    (etf,) = result.comparisons
    figures = (
        result.net_purchases_eur, result.value_eur, result.gain_eur, result.realized_eur,
        result.open_eur, result.xirr_percent, etf.units, etf.value_eur, etf.gain_eur,
        etf.lead_eur, etf.xirr_percent, result.taxes_eur, result.dividends_eur,
        *(f for v in (result.after_tax, result.with_dividends)
          for f in (v.gain_eur, v.xirr_percent)),
        *(f for t in (result.twr, etf.twr) for f in (t.total_percent, t.annual_percent)),
    )
    assert all(f.value is None and reason in f.reason for f in figures)
    assert result.curve == etf.curve == result.largest_trades == ()
    assert result.twr.index == etf.twr.index == result.years == ()
    assert result.sales is None and result.missing_tax_entries == ()


@pytest.mark.parametrize("values", [{}, {A: None}])
def test_open_position_without_value_ends_the_curve_at_the_last_complete_day(values):
    result = run(values=values)
    for figure in (result.value_eur, result.gain_eur, result.realized_eur,
                   result.open_eur, result.xirr_percent):
        assert figure.value is None and "keinen Wert" in figure.reason
    assert [p.day for p in result.curve] == [BUY_DAY, SALE_DAY]
    (etf,) = result.comparisons
    assert etf.value_eur.value == 600 and etf.lead_eur.value is None
    assert [p.day for p in etf.curve] == [BUY_DAY, SALE_DAY]


def test_series_of_an_unvalued_position_is_not_carried_past_its_end():
    trades = (*TRADES, txn("T3", BUY_DAY, B, K.BUY, 1, 10))
    closes = {**CLOSES, B: prices((BUY_DAY, 10))}
    assert [p.day for p in run(trades, closes=closes).curve] == [BUY_DAY]
    valued = run(trades, closes=closes, values={A: d(650), B: d(10)})
    assert [p.day for p in valued.curve] == [BUY_DAY, SALE_DAY, END]


def test_sold_position_without_closes_only_hides_the_days_it_was_held():
    trades = (*TRADES, txn("T3", BUY_DAY, B, K.BUY, 1, 10), txn("T4", SALE_DAY, B, K.SALE, 1, 9))
    assert [p.day for p in run(trades).curve] == [SALE_DAY, END]


def test_days_without_a_close_for_a_held_position_are_left_out():
    result = run(closes={A: prices((SALE_DAY, 140))})
    assert [p.day for p in result.curve] == [SALE_DAY, END]
    assert result.gain_eur.value == 350


def test_result_survives_the_snapshot_codec():
    result = run()
    assert decode(Performance, json.loads(json.dumps(encode(result)))) == result


DAY1, DAY2, DAY3, DAY4, DAY5 = (BUY_DAY + timedelta(days=n) for n in range(5))


def test_time_weighted_return_of_two_days_is_the_product_of_the_factors():
    trades = (txn("T1", DAY1, A, K.BUY, 1, 100), txn("T2", DAY2, A, K.BUY, 1, 100))
    result = run(trades, values={A: d(189)}, closes={A: prices((DAY1, 110))},
                 etfs={}, as_of=DAY2)
    assert index(result.twr) == [(DAY1, 110), (DAY2, 99)]  # factors 1.10 and 0.90
    assert result.twr.total_percent.value == -1
    assert result.twr.annual_percent.value is None
    assert "Weniger als ein Jahr" in result.twr.annual_percent.reason


def test_days_without_capital_do_not_move_the_time_weighted_return():
    trades = (
        txn("T1", DAY1, A, K.BUY, 1, 100),
        txn("T2", DAY2, A, K.SALE, 1, 120),
        txn("T3", DAY5, A, K.BUY, 1, 200),
    )
    closes = {A: prices((DAY1, 110), (DAY3, 500), (DAY4, 50), (DAY5, 200))}
    etf = prices((DAY1, 10), (DAY2, 11), (DAY3, 30), (DAY4, 5), (DAY5, 8))
    result = run(trades, values={A: d(200)}, closes=closes, etfs={"ETF": etf}, as_of=DAY5)
    assert [level for _, level in index(result.twr)] == [110, 120, 120, 120, 120]
    assert result.twr.total_percent.value == 20
    # The ETF only earns the nights the portfolio held units: DAY1 to DAY2.
    assert [level for _, level in index(result.comparisons[0].twr)] == [100, 110, 110, 110, 110]
    assert result.comparisons[0].twr.total_percent.value == 10


def test_units_in_transit_stay_in_the_portfolio():
    trades = (
        txn("T1", DAY1, A, K.BUY, 1, 100),
        txn("T2", DAY2, A, K.TRANSFER_OUT, 1),
        txn("T3", DAY4, B, K.TRANSFER_IN, 1, reference="T2"),
    )
    closes = {A: prices((DAY1, 100)), B: prices((DAY4, 110))}
    etf = prices((DAY1, 10), (DAY3, 11), (DAY5, 12))
    result = run(trades, values={B: d(110)}, closes=closes, etfs={"ETF": etf}, as_of=DAY5,
                 dividends={A: prices((DAY3, 1))})
    # Without the units the days between would be a total loss of -100 %.
    assert [p.value_eur for p in result.curve] == [100, 100, 100, 110, 110]
    assert result.dividends_eur.value == 1
    assert result.twr.total_percent.value == d("11.1")  # 1.01 * 1.10
    assert result.comparisons[0].twr.total_percent.value == 20


def test_a_rounding_residue_is_no_negative_zero_return():
    result = run((txn("T1", DAY1, A, K.BUY, 1, 3),), values={A: d(3)},
                 closes={A: prices((DAY1, 3), (DAY2, 1))}, etfs={}, as_of=DAY3)
    assert str(result.twr.total_percent.value) == "0.000000"  # 1/3 * 3 is 1 - 1E-28


def test_etf_index_ends_with_the_portfolio_curve():
    result = run(TRADES[:1], values={}, closes={A: prices((BUY_DAY, 100))})
    (etf,) = result.comparisons
    assert [day for day, _ in index(etf.twr)] == [p.day for p in result.curve] == [BUY_DAY]
    assert etf.twr.total_percent.value == 20


def test_annual_time_weighted_return_from_one_year_of_history():
    end = DAY1 + timedelta(days=730)
    result = run((txn("T1", DAY1, A, K.BUY, 1, 100),), values={A: d(121)},
                 closes={A: prices((DAY1, 100))}, etfs={}, as_of=end)
    assert result.twr.total_percent.value == 21
    assert result.twr.annual_percent.value == 10


def test_a_gap_without_cash_flows_is_bridged_exactly():
    trades = (
        txn("T1", DAY1, A, K.BUY, 1, 100),
        txn("T2", DAY2, B, K.TRANSFER_IN, 1, 0),  # B has no close before DAY3
    )
    closes = {A: prices((DAY1, 110)), B: prices((DAY3, 11))}
    result = run(trades, values={A: d(110), B: d(11)}, closes=closes, etfs={}, as_of=DAY3)
    # The free unit needs no purchase, so DAY2 is incomplete but has no cash flow.
    assert [day for day, _ in index(result.twr)] == [DAY1, DAY3]
    assert result.twr.total_percent.value == d("21")


def test_a_missing_close_on_a_day_with_cash_flow_stops_the_time_weighted_return():
    trades = (txn("T1", DAY1, A, K.BUY, 1, 100), txn("T2", DAY2, B, K.BUY, 1, 10))
    closes = {A: prices((DAY1, 110), (DAY3, 120)), B: prices((DAY3, 11))}
    result = run(trades, values={A: d(120), B: d(11)}, closes=closes, etfs={}, as_of=DAY3)
    assert result.gain_eur.value == 21
    for figure in (result.twr.total_percent, result.twr.annual_percent,
                   result.years[0].twr_percent):
        assert figure.value is None and "fehlt ein Kurs" in figure.reason
    assert index(result.twr) == [(DAY1, 110)]


def test_booked_taxes_change_only_the_after_tax_variant():
    trades = (TRADES[0], txn("T2", SALE_DAY, A, K.SALE, 5, 700, tax=40))
    result = run(trades)
    assert result.gain_eur.value == 350 and result.realized_eur.value == 200
    assert result.taxes_eur.value == 40
    assert result.after_tax.gain_eur.value == 310
    assert result.with_dividends.gain_eur.value == 350
    assert result.after_tax.xirr_percent.value < result.xirr_percent.value
    assert result.with_dividends.xirr_percent == result.xirr_percent
    assert result.missing_tax_entries == ()


def test_missing_tax_entries_are_counted_and_named_not_taken_as_zero():
    result = run()
    assert result.missing_tax_entries == (SaleRef(SALE_DAY, A),)
    for figure in (result.taxes_eur, result.after_tax.gain_eur,
                   result.after_tax.xirr_percent, result.years[0].taxes_eur):
        assert figure.value is None and "nicht erfasst" in figure.reason
    assert result.gain_eur.value == 350
    partly = run((
        txn("T1", BUY_DAY, A, K.BUY, 10, 1000),
        txn("T2", SALE_DAY, A, K.SALE, 2, 300, tax=-5),  # a refund
        txn("T3", SALE_DAY, A, K.SALE, 3, 400),
    ))
    assert partly.taxes_eur.value == -5 and partly.after_tax.gain_eur.value == 355
    assert partly.missing_tax_entries == (SaleRef(SALE_DAY, A),)


def test_dividends_go_to_the_units_held_before_the_ex_date():
    ex_day = date(2025, 3, 3)
    trades = (
        txn("T1", BUY_DAY, A, K.BUY, 10, 1000),
        txn("T2", ex_day, A, K.BUY, 5, 500),
        txn("T3", ex_day, A, K.SALE, 4, 400, tax=0),
    )
    paid = {A: prices((ex_day, "0.30"), (BUY_DAY, 1), (END + timedelta(1), 1))}
    result = run(trades, values={A: d(1100)}, closes={A: prices((BUY_DAY, 100))},
                 etfs={}, dividends=paid)
    assert result.dividends_eur.value == 3
    assert result.gain_eur.value == 0
    assert result.with_dividends.gain_eur.value == 3
    assert result.with_dividends.xirr_percent.value > 0 == result.xirr_percent.value
    assert result.after_tax.gain_eur.value == 0
    # value + sales + dividends over previous value + purchases on the ex-date
    assert result.twr.total_percent.value == d("0.2")  # 1503 / 1500 on the ex-date


def test_ex_date_without_a_close_is_still_a_day_of_the_chain():
    ex_day = date(2025, 3, 3)
    result = run(TRADES[:1], values={A: d(1000)}, closes={A: prices((BUY_DAY, 100))},
                 etfs={}, dividends={A: prices((ex_day, 1)), B: prices((ex_day, 1))})
    assert [p.day for p in result.curve] == [BUY_DAY, ex_day, END]
    assert result.twr.total_percent.value == 1


def test_yearly_gains_add_up_and_a_partial_year_is_not_annualised():
    end = date(2026, 7, 1)
    bought = date(2024, 3, 1)
    closes = {A: prices((bought, 100), (date(2024, 12, 30), 110), (date(2025, 12, 30), 105))}
    etf = prices((bought, 10), (date(2024, 12, 30), 12), (date(2025, 12, 30), 9), (end, "9.9"))
    result = run((txn("T1", bought, A, K.BUY, 1, 100),), values={A: d("107.1")},
                 closes=closes, etfs={"ETF": etf}, as_of=end)
    assert [(y.year, y.gain_eur.value, y.net_purchases_eur) for y in result.years] == [
        (2024, 10, 100), (2025, -5, 0), (2026, d("2.1"), 0)]
    assert sum(y.gain_eur.value for y in result.years) == result.gain_eur.value
    assert [y.twr_percent.value for y in result.years] == [10, d("-4.545455"), 2]
    assert [y.xirr_percent.value for y in result.years] == [10, d("-4.545455"), 2]
    assert [y.etf_percent["ETF"].value for y in result.years] == [20, -25, 10]
    # Year ends are valued but are no curve points.
    assert date(2025, 12, 31) not in [p.day for p in result.curve]


@pytest.mark.parametrize(("trades", "values"), [
    # Bought again in November after months without capital.
    ((txn("T2", date(2024, 12, 2), A, K.SALE, 1, 100),
      txn("T3", date(2025, 11, 3), A, K.BUY, 1, 100)), {A: d(102)}),
    # Sold in January, nothing held afterwards.
    ((txn("T2", date(2025, 1, 31), A, K.SALE, 1, 102),), {}),
])
def test_months_without_capital_do_not_annualise_the_return_of_a_year(trades, values):
    bought = date(2024, 11, 1)
    result = run((txn("T1", bought, A, K.BUY, 1, 100), *trades), values=values,
                 closes={A: prices((bought, 100))}, etfs={}, as_of=date(2025, 12, 31))
    year = result.years[-1]
    assert (year.year, year.gain_eur.value) == (2025, 2)
    assert year.xirr_percent.value == year.twr_percent.value == 2


def test_a_year_without_any_capital_has_no_money_weighted_return():
    trades = (txn("T1", date(2024, 2, 1), A, K.BUY, 1, 100),
              txn("T2", date(2024, 3, 1), A, K.SALE, 1, 110))
    year = run(trades, values={}, closes={}, etfs={}, as_of=date(2025, 6, 2)).years[-1]
    assert year.gain_eur.value == 0 and year.twr_percent.value == 0
    assert year.xirr_percent.value is None and "Keine eindeutige" in year.xirr_percent.reason


def test_a_flat_year_returns_zero_without_a_minus_sign():
    result = run((txn("T1", date(2024, 2, 1), A, K.BUY, 1, 100),), values={A: d(100)},
                 closes={A: prices((date(2024, 2, 1), 100))}, etfs={})
    assert [str(y.xirr_percent.value) for y in result.years] == ["0.000000"] * 3


def test_years_carry_realised_gain_taxes_and_purchases_of_their_own_year():
    trades = (
        txn("T1", date(2024, 2, 1), A, K.BUY, 10, 1000),
        txn("T2", date(2025, 2, 3), A, K.SALE, 4, 600, tax=20),
        txn("T3", date(2026, 1, 2), A, K.BUY, 1, 100),
    )
    result = run(trades, values={A: d(700)}, closes={A: prices((date(2024, 2, 1), 100))},
                 etfs={})
    assert [(y.year, y.net_purchases_eur, y.realized_eur, y.taxes_eur.value)
            for y in result.years] == [
        (2024, 1000, 0, 0), (2025, -600, 200, 20), (2026, 100, 0, 0)]


def test_years_without_a_value_say_why_and_keep_journal_figures():
    closes = {A: prices((BUY_DAY, 100), (SALE_DAY, 140), (date(2025, 12, 31), 130))}
    result = run(values={}, closes=closes)
    last = result.years[-1]
    for figure in (last.gain_eur, last.xirr_percent, last.twr_percent):
        assert figure.value is None and "fehlt ein Wert" in figure.reason
    assert result.years[0].net_purchases_eur == 300
    assert result.years[0].realized_eur == 200
    assert result.years[0].gain_eur.value is not None
    assert "keinen Wert" in result.twr.total_percent.reason
    assert result.after_tax.gain_eur.value is None
    assert result.with_dividends.gain_eur.value is None


def test_year_end_past_an_unvalued_series_is_unknown():
    trades = (txn("T1", BUY_DAY, A, K.BUY, 1, 100),)
    result = run(trades, values={}, closes={A: prices((BUY_DAY, 100))}, etfs={},
                 as_of=date(2026, 6, 1))
    assert [y.gain_eur.value for y in result.years] == [None, None]


def test_etf_returns_without_closes_or_units():
    crashed = prices((BUY_DAY, 100), (SALE_DAY, 50), (END, 50))
    result = run(etfs={"LOW": crashed, "NONE": {}})
    low, none = result.comparisons
    assert low.value_eur.value is None
    assert low.twr.total_percent.value == -50  # independent of the amounts
    assert none.twr.total_percent.value is None
    assert result.years[0].etf_percent["LOW"].value == -50
    assert "Kein ETF-Kurs" in result.years[0].etf_percent["NONE"].reason


def test_sales_summary_counts_results_and_nets_each_instrument():
    isins = [f"XX00000000{n:02}" for n in range(1, 8)]
    proceeds = dict(zip(isins, (160, 40, 130, 100, 70, 110, 120)))
    trades = [txn(f"B{n}", BUY_DAY, isin, K.BUY, 2, 200) for n, isin in enumerate(isins)]
    trades += [txn(f"S{n}", SALE_DAY, isin, K.SALE, 1, proceeds[isin])
               for n, isin in enumerate(isins)]
    trades.append(txn("S9", END, isins[0], K.SALE, 1, 50))  # +60 and -50 net to +10
    summary = run(trades, values=dict.fromkeys(isins, d(1)), closes={}, etfs={}).sales
    assert (summary.gains, summary.gains_eur) == (4, 120)
    assert (summary.losses, summary.losses_eur) == (3, -140)
    assert summary.zero == 1
    assert [(r.isin, r.realized_eur) for r in summary.best] == [
        (isins[2], 30), (isins[6], 20), (isins[0], 10), (isins[5], 10), (isins[3], 0)]
    assert [(r.isin, r.realized_eur) for r in summary.weakest] == [
        (isins[1], -60), (isins[4], -30), (isins[3], 0), (isins[0], 10), (isins[5], 10)]


def test_sales_ranking_is_shorter_and_counts_knock_outs_and_cent_rounding():
    trades = (
        txn("T1", BUY_DAY, A, K.BUY, 3, 100),
        txn("T2", BUY_DAY, B, K.BUY, 1, 10),
        txn("T3", SALE_DAY, A, K.SALE, 1, "33.33"),  # a third of a cent short
        txn("T4", SALE_DAY, B, K.TRANSFER_OUT, 1),
    )
    summary = run(trades, values={A: d(1)}, closes={}, etfs={}).sales
    assert (summary.gains, summary.losses, summary.zero) == (0, 1, 1)
    assert summary.losses_eur == -10
    assert [r.isin for r in summary.best] == [A, B]
    assert [r.isin for r in summary.weakest] == [B, A]


def test_transaction_refuses_a_tax_that_is_no_decimal():
    with pytest.raises(ValueError, match="tax_eur"):
        Transaction("T1", BUY_DAY, A, K.SALE, d(1), 2, d(1), tax_eur=1.5)


def test_a_given_problem_makes_everything_unavailable_but_a_faulty_journal_names_its_own():
    split = run(problem="Synthetischer Grund.")
    assert split.value_eur.reason == split.gain_eur.reason == "Synthetischer Grund."
    assert split.curve == () and split.sales is None
    faulty = run(problem="Synthetischer Grund.", rejected_rows=1)
    assert faulty.value_eur.reason != "Synthetischer Grund."


PRIOR_BUY = date(2024, 2, 1)
PRIOR_SALE = date(2024, 6, 1)
PRIOR_CLOSE = date(2024, 12, 30)


def test_start_drops_positions_sold_before_it():
    trades = (
        txn("P1", PRIOR_BUY, A, K.BUY, 10, 100),
        txn("P2", PRIOR_SALE, A, K.SALE, 10, 80),
        txn("T1", BUY_DAY, A, K.BUY, 5, 500),
    )
    result = run(trades, start=BUY_DAY, values={A: d(600)}, closes={A: prices((BUY_DAY, 100))})
    assert result.net_purchases_eur.value == 500
    assert result.gain_eur.value == 100
    assert result.realized_eur.value == 0
    assert result.open_eur.value == 100
    assert (result.sales.gains, result.sales.losses, result.sales.zero) == (0, 0, 0)
    assert result.sales.best == result.sales.weakest == ()
    assert result.missing_tax_entries == ()
    assert result.curve[0].day == BUY_DAY
    assert result.years[0].year == BUY_DAY.year


@pytest.mark.parametrize(("after_trades", "values", "net", "realized", "open_gain"), [
    ((), {A: d(20)}, 12, 0, 8),
    ((txn("S1", SALE_DAY, A, K.SALE, 4, 20),), {}, -8, 8, 0),
])
def test_start_values_opening_holding_at_last_close_before_start(
    after_trades, values, net, realized, open_gain
):
    trades = (txn("P1", PRIOR_BUY, A, K.BUY, 4, 72), *after_trades)
    closes = {A: prices((PRIOR_CLOSE, 3), (date(2024, 12, 31), -1))}
    result = run(trades, start=BUY_DAY, values=values, closes=closes)
    assert result.net_purchases_eur.value == net
    assert result.gain_eur.value == 8
    assert result.realized_eur.value == realized
    assert result.open_eur.value == open_gain
    assert result.realized_eur.value + result.open_eur.value == result.gain_eur.value


def test_start_allows_zero_opening_close():
    trades = (txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),)
    result = run(trades, start=BUY_DAY, values={A: d(5)}, closes={A: prices((PRIOR_CLOSE, 0))},
                 etfs={})
    assert result.net_purchases_eur.value == 0
    assert result.gain_eur.value == 5


def test_start_etf_comparisons_invest_opening_value_and_hide_earlier_days():
    trades = (txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),)
    closes = {A: prices((PRIOR_BUY, 18), (PRIOR_CLOSE, 3))}
    etf_a = prices((PRIOR_BUY, 4), (PRIOR_CLOSE, 6), (BUY_DAY, 6), (END, 9))
    etf_b = prices((PRIOR_CLOSE, 3), (END, 4))
    result = run(
        trades,
        start=BUY_DAY,
        values={A: d(20)},
        closes=closes,
        etfs={"ETF1": etf_a, "ETF2": etf_b},
        dividends={A: prices((PRIOR_SALE, 1))},
    )
    assert result.dividends_eur.value == 0
    assert all(p.day >= BUY_DAY for p in result.curve)
    assert all(p.day >= BUY_DAY for p in result.twr.index)
    assert result.years[0].year == BUY_DAY.year
    e1, e2 = result.comparisons
    assert (e1.units.value, e1.value_eur.value, e1.gain_eur.value) == (2, 18, 6)
    assert (e2.units.value, e2.value_eur.value, e2.gain_eur.value) == (4, 16, 4)
    for etf in (e1, e2):
        assert all(p.day >= BUY_DAY for p in etf.curve)
        assert all(p.day >= BUY_DAY for p in etf.twr.index)


def test_start_opening_lot_is_sold_first_by_fifo():
    trades = (
        txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),
        # Small txn_id verifies the opening lot still sorts ahead on start.
        txn("0", BUY_DAY, A, K.BUY, 2, 10),
        txn("S1", SALE_DAY, A, K.SALE, 5, 30),
    )
    closes = {A: prices((PRIOR_CLOSE, 3), (BUY_DAY, 5), (SALE_DAY, 6))}
    result = run(trades, start=BUY_DAY, values={A: d(8)}, closes=closes, etfs={})
    assert result.net_purchases_eur.value == -8
    assert result.realized_eur.value == 13  # 30 - (4 * 3 + 1 * 5)
    assert result.open_eur.value == 3  # 8 - 5
    assert result.gain_eur.value == 16

    sold_on_start = (
        txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),
        txn("0", BUY_DAY, A, K.SALE, 4, 20),
    )
    same_day = run(sold_on_start, start=BUY_DAY, values={}, closes={A: prices((PRIOR_CLOSE, 3))},
                   etfs={})
    assert same_day.realized_eur.value == 8 and same_day.open_eur.value == 0


@pytest.mark.parametrize("arrival", [BUY_DAY, date(2025, 1, 10)])
def test_start_carries_linked_transfer_across_start_without_cash_flow(arrival):
    trades = (
        txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),
        txn("Z_OUT", date(2024, 12, 20), A, K.TRANSFER_OUT, 4),
        txn("A_IN", arrival, B, K.TRANSFER_IN, 2, reference="Z_OUT"),
    )
    closes = {A: prices((PRIOR_CLOSE, 3)), B: prices((arrival, 8))}
    result = run(
        trades, start=BUY_DAY, values={B: d(20)}, closes=closes,
        etfs={"ETF": prices((PRIOR_CLOSE, 6), (END, 9))},
    )
    assert result.net_purchases_eur.value == 12
    assert result.value_eur.value == 20
    assert result.gain_eur.value == 8
    assert result.realized_eur.value == 0
    assert result.open_eur.value == 8
    assert (result.sales.gains, result.sales.losses, result.sales.zero) == (0, 0, 0)
    assert all(p.value_eur > 0 for p in result.curve)
    assert result.comparisons[0].units.value == 2


def test_start_partial_transfer_in_transit_keeps_fifo_order():
    trades = (
        txn("P1", PRIOR_BUY, A, K.BUY, 10, 100),
        txn("Z_OUT", date(2024, 12, 20), A, K.TRANSFER_OUT, 4),
        txn("B1", BUY_DAY, A, K.BUY, 3, 60),
        txn("S1", date(2025, 1, 5), A, K.SALE, 7, 140),
        txn("A_IN", date(2025, 1, 10), B, K.TRANSFER_IN, 4, reference="Z_OUT"),
    )
    closes = {A: prices((PRIOR_CLOSE, 15)), B: prices((date(2025, 1, 10), 15))}
    result = run(trades, start=BUY_DAY, values={A: d(50), B: d(80)}, closes=closes, etfs={})
    # Opening A is 10 * 15 = 150; 4 units (60) go to B before S1 sells 6 opening + 1 from B1.
    assert result.net_purchases_eur.value == 70
    assert result.realized_eur.value == 30  # 140 - (6 * 15 + 1 * 20)
    assert result.open_eur.value == 30  # (50 - 40) + (80 - 60)
    assert result.gain_eur.value == 60


@pytest.mark.parametrize(("extra", "kwargs", "expected"), [
    ((txn("BAD", PRIOR_SALE, B, K.SALE, 1, 5),), {"start": BUY_DAY}, "widersprüchlich"),
    ((txn("BAD", PRIOR_SALE, B, K.SALE, 1, 5),), {"start": END + timedelta(1)}, "widersprüchlich"),
    ((), {"start": BUY_DAY, "rejected_rows": 1}, "abgelehnte Zeilen"),
])
def test_start_checks_full_journal_before_cutting(extra, kwargs, expected):
    result = run((*extra, *TRADES), **kwargs)
    assert result.value_eur.value is None and expected in result.value_eur.reason
    assert result.gain_eur.value is None and expected in result.gain_eur.reason
    assert result.curve == () and result.sales is None


@pytest.mark.parametrize(("trades", "closes", "start"), [
    ((txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),), {A: prices((BUY_DAY, 3))}, BUY_DAY),
    ((txn("P1", PRIOR_BUY, A, K.BUY, 4, 72),), {A: prices((PRIOR_CLOSE, -1))}, BUY_DAY),
    (TRADES, CLOSES, END + timedelta(1)),
    ((txn("P1", PRIOR_BUY, A, K.BUY, 4, 72), txn("P2", PRIOR_SALE, A, K.SALE, 4, 80)), {}, BUY_DAY),
])
def test_start_unavailable_cases_name_no_instrument(trades, closes, start):
    result = run(trades, closes=closes, start=start)
    for figure in (result.net_purchases_eur, result.value_eur, result.gain_eur,
                   result.twr.total_percent, result.comparisons[0].units):
        assert figure.value is None and figure.reason
        assert A not in figure.reason and B not in figure.reason and "ETF" not in figure.reason
    assert result.curve == () and result.years == () and result.sales is None


@pytest.mark.parametrize("start", [None, BUY_DAY - timedelta(days=30), BUY_DAY])
def test_start_before_or_on_first_booking_changes_nothing(start):
    assert run(start=start) == run()
