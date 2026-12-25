"""Performance core (ADR 0017) with synthetic journals and prices only."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from portfolio_dashboard.backend.codec import decode, encode
from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.performance import Performance, build_performance, xirr

A, B, C = "XX0000000001", "XX0000000002", "XX0000000003"
K = TransactionKind
BUY_DAY, SALE_DAY, END = date(2025, 1, 2), date(2025, 6, 2), date(2026, 1, 2)
CENT = Decimal("0.01")


def d(value):
    return Decimal(str(value))


def txn(txn_id, day, isin, kind, qty, amount=None, reference=None):
    return Transaction(txn_id, day, isin, kind, d(qty), 2,
                       None if amount is None else d(amount), reference)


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
        etf.lead_eur, etf.xirr_percent,
    )
    assert all(f.value is None and reason in f.reason for f in figures)
    assert result.curve == etf.curve == result.largest_trades == ()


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
