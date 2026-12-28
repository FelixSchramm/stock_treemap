"""Independent financial invariants retained from the V4 analysis."""

import unittest
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from portfolio_dashboard.exploration import calculations as calc
from portfolio_dashboard.technicals import rsi


def test_obv_adds_higher_subtracts_lower_and_leaves_equal_closes_unchanged():
    """AC1: unchanged closes leave OBV unchanged regardless of volume."""
    close = pd.Series([10, 11, 11, 10])
    volume = pd.Series([100, 200, 300, 400])
    assert calc.on_balance_volume(close, volume).tolist() == [0, 200, 200, -200]


def test_relative_volume_uses_fifty_previous_observations_excluding_today():
    """AC2: fifty observations of 100 make 250 equal to 2.5 times normal volume."""
    volume = pd.Series([100] * 50 + [250])
    expected = pd.Series([2.5], index=[50], name="Relatives Volumen")
    pd.testing.assert_series_equal(calc.relative_volume(volume), expected)


def test_dividend_yield_counts_the_twelve_months_up_to_each_day():
    """#431: on 1 June 2026 the ex-days from 2 June 2025 count, not calendar 2025."""
    dividends = pd.Series(
        [1.0, 2.0, 4.0, 8.0],
        index=pd.to_datetime(["2025-06-01", "2025-06-02", "2026-06-01", "2026-06-02"]),
    )
    close = pd.Series([100.0], index=pd.to_datetime(["2026-06-01"]))
    assert calc.dividend_yield(dividends, close).tolist() == [6.0]


def _profile_history(step_volumes):
    """Build 252 sessions in four price steps with exact target volume totals."""
    close = np.repeat([1.5, 2.5, 3.5, 4.5], 63)
    history = pd.DataFrame(
        {"High": close, "Low": close, "Close": close, "Volume": 0.125},
        index=pd.bdate_range("2024-01-02", periods=len(close)),
    )
    history.loc[history.index[::63], "Volume"] = np.asarray(step_volumes) - 62 * 0.125
    history.loc[history.index[0], "Low"] = 1
    history.loc[history.index[-1], "High"] = 5
    return history


@pytest.mark.parametrize(
    ("volumes", "poc", "area", "included"),
    [
        ([10, 60, 20, 10], 2, (2, 3), 80),
        ([10, 60, 10, 20], 2, (2, 3), 70),
        ([20, 10, 10, 60], 4, (3, 4), 70),
        ([40, 40, 10, 10], 1, (1, 2), 80),
        ([10, 70, 10, 10], 2, (2, 2), 70),
    ],
)
def test_volume_profile_grows_from_poc_towards_larger_neighbour(volumes, poc, area, included):
    """AC3: POC is one-based, value area is contiguous, and growth ties go upwards."""
    result = calc.volume_profile(_profile_history(volumes), bins=4)
    assert result.steps["Volumen"].to_list() == volumes
    assert result.poc == poc
    assert result.value_area == area
    assert result.steps.loc[area[0]:area[1], "Volumen"].sum() == included


def test_missing_volume_blocks_only_the_profile_at_thirty_percent():
    """AC4: relative volume and OBV retain data across a run of unusable volumes."""
    history = _profile_history([10, 60, 20, 10])
    history["Volume"] = 100.0
    history.loc[history.index[51:127], "Volume"] = [0, np.nan, np.inf, -100] * 19
    history.loc[history.index[51:127], "Close"] = 100
    with pytest.raises(calc.VolumeProfileUnavailable, match=r"76 von 252.*mehr als 20 %"):
        calc.volume_profile(history, bins=4)

    relative = calc.relative_volume(history["Volume"])
    assert relative.index.to_list() == history.index[[50, *range(127, 252)]].to_list()
    assert relative.eq(1).all()

    obv = calc.on_balance_volume(history["Close"], history["Volume"])
    assert obv.index.to_list() == history.index[[*range(51), *range(127, 252)]].to_list()
    assert obv.iloc[50:52].to_list() == [0, 100]


def test_volume_profile_uses_only_latest_sessions_and_accepts_fifty_missing():
    """The threshold is strict and omitted sessions contribute neither prices nor volume."""
    recent = _profile_history([10, 60, 20, 10])
    earlier = recent.iloc[:1].set_axis([recent.index[0] - pd.Timedelta(days=1)])
    earlier = earlier.assign(High=1000, Volume=1000)
    recent.loc[recent.index[1:51], ["High", "Volume"]] = [500, 0]
    profile = calc.volume_profile(pd.concat([earlier, recent]), bins=4)
    assert profile.missing_sessions == 50
    assert profile.steps["Obergrenze"].iloc[-1] == 5
    assert profile.steps["Volumen"].sum() == 100 - 50 * 0.125
    recent.loc[recent.index[51], "Volume"] = 0
    with pytest.raises(calc.VolumeProfileUnavailable, match="51 von 252"):
        calc.volume_profile(recent)


def test_volume_profile_bins_typical_price_and_includes_highest_edge():
    """A session on a boundary goes to the higher step, except at the upper edge."""
    history = _profile_history([10, 60, 20, 10])
    history.loc[history.index[1], ["High", "Low", "Close"]] = [3, 1.5, 1.5]
    history.loc[history.index[-1], ["High", "Low", "Close"]] = 5
    result = calc.volume_profile(history, bins=4)
    assert result.steps["Volumen"].to_list() == [9.875, 60.125, 20, 10]


def test_profile_preserves_volume_at_decimal_price_extremes():
    """Rounding a typical price must keep the session inside its price range."""
    price = np.array([0.05] + [0.1] * 251)
    history = pd.DataFrame({"High": price, "Low": price, "Close": price, "Volume": 1})
    profile = calc.volume_profile(history, bins=2)
    assert profile.steps["Volumen"].to_list() == [1, 251]
    assert profile.poc == 2


def test_profile_rejects_missing_nullable_price():
    """A missing high on a traded session makes the typical price unavailable."""
    history = _profile_history([10, 60, 20, 10]).astype("Float64")
    history.loc[history.index[0], "High"] = pd.NA
    with pytest.raises(calc.VolumeProfileUnavailable, match="fehlen gültige Tageskurse"):
        calc.volume_profile(history)


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("short", "braucht 252 Handelstage"),
        ("bad_close", "fehlen gültige Tageskurse"),
        ("bad_high", "fehlen gültige Tageskurse"),
        ("flat", "fehlt eine positive Preisspanne"),
    ],
)
def test_volume_profile_rejects_unusable_price_history(kind, reason):
    """A short, invalid or flat history cannot establish a full set of price steps."""
    history = _profile_history([10, 60, 20, 10])
    if kind == "short":
        history = history.iloc[1:]
    elif kind == "bad_close":
        history.loc[history.index[-1], "Close"] = 10
    elif kind == "bad_high":
        history.loc[history.index[-1], "High"] = np.inf
    else:
        history[["High", "Low", "Close"]] = 10
    with pytest.raises(calc.VolumeProfileUnavailable, match=reason):
        calc.volume_profile(history)


class V4Finance(unittest.TestCase):
    """Verify investor-relevant invariants with independently checkable examples."""

    def test_dcf_constant_perpetuity_and_inverse(self):
        """Zero growth on both horizons must reduce to FCF / discount rate."""
        self.assertAlmostEqual(calc.equity_value(100, 0, 0.1, terminal=0), 1000)
        value = calc.equity_value(67, 0.12, 0.1)
        self.assertAlmostEqual(calc.implied_growth(67, value, 0.1), 0.12)
        self.assertGreater(calc.equity_value(67, 0.12, 0.08), value)
        with self.assertRaises(ValueError):
            calc.equity_value(100, 0.1, 0.02, terminal=0.025)

    def test_roic_uses_average_capital_and_requires_prior_year(self):
        """Opening 100, closing 200 and NOPAT 30 produce a 20% return."""
        dates = pd.to_datetime(["2024-06-30", "2025-06-30"])
        income = pd.DataFrame(
            {
                "Operating Income": [40, 40],
                "Tax Provision": [10, 10],
                "Pretax Income": [40, 40],
            },
            index=dates,
        )
        capital = pd.Series([100, 200], index=dates)
        actual = calc.roic(income, capital)
        self.assertTrue(np.isnan(actual.iloc[0]))
        self.assertAlmostEqual(actual.iloc[1], 20)
        capital.index = pd.to_datetime(["2023-06-30", "2025-06-30"])
        self.assertTrue(calc.roic(income, capital).isna().all())

    def test_ttm_does_not_sum_four_nonconsecutive_quarters(self):
        """A skipped quarter must invalidate rolling-four results."""
        frame = pd.DataFrame(
            {"CF": [1, 2, 3, 4]},
            index=pd.to_datetime(
                ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
            ),
        )
        self.assertEqual(calc.trailing_four(frame).iloc[-1, 0], 10)
        frame.index = pd.to_datetime(
            ["2025-03-31", "2025-06-30", "2025-12-31", "2026-03-31"]
        )
        self.assertTrue(calc.trailing_four(frame).isna().all().all())

    def test_prior_high_is_not_reset_at_display_start(self):
        """A past high of 200 remains the reference for a displayed 100 price."""
        frame = pd.Series([200, 100, 150], index=pd.date_range("2024-01-01", periods=3))
        np.testing.assert_allclose(calc.drawdown(frame).iloc[1:], [-50, -25])

    def test_option_spread_crossed_market_and_staleness(self):
        """A valid IV is insufficient when the option cannot be sensibly quoted."""
        now = pd.Timestamp("2026-11-01", tz="UTC")
        calls = pd.DataFrame(
            {
                "strike": [100] * 5,
                "bid": [10, 0, 12, 5, 10],
                "ask": [11, 11, 10, 15, 11],
                "openInterest": [20] * 5,
                "impliedVolatility": [0.3] * 5,
                "lastTradeDate": [now - pd.Timedelta(days=d) for d in [1, 1, 1, 1, 5]],
            }
        )
        self.assertEqual(list(calc.valid_calls(calls, 100, now).index), [0])

    def test_complete_months_preserve_missing_month(self):
        """Current month and unknown returns cannot appear as completed returns."""
        frame = pd.DataFrame(
            {"x": [100, 110, np.nan, 121, 150]},
            index=pd.to_datetime(
                ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-01"]
            ),
        )
        result = calc.monthly_returns(frame, "2026-05-15")
        self.assertEqual(result.index[-1], pd.Timestamp("2026-04-30"))
        self.assertAlmostEqual(result.iloc[1, 0], 10)
        self.assertTrue(result.iloc[-2:].isna().all().all())


# Wilder's published RSI example: 15 closes give the first RSI 70.46, 20 closes give 57.92.
WILDER_CLOSES = [
    44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
    45.89, 46.03, 45.61, 46.28, 46.28, 46.00, 46.03, 46.41, 46.22, 45.64,
]  # fmt: skip


def _days(values, start="2026-01-02"):
    """Build a business-day series from plain values."""
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def test_rsi_series_matches_wilders_reference_values():
    """Seed = simple mean of the first 14 changes; no value before the 15th close."""
    result = calc.rsi_series(_days(WILDER_CLOSES))
    assert result.iloc[:14].isna().all()
    assert round(result.iloc[14], 2) == Decimal("70.46")
    assert round(result.iloc[19], 2) == Decimal("57.92")


def test_rsi_series_last_value_matches_technicals_rsi():
    """The charted RSI is the signal-card RSI: same rule, equal to two decimals."""
    rng = np.random.default_rng(7)
    close = _days(100 + np.cumsum(rng.normal(0, 1, 400)))
    for size in (15, 16, 60, 400):
        part = close.iloc[:size]
        exact = rsi([Decimal(str(value)) for value in part])
        assert calc.rsi_series(part).iloc[-1] == exact


def test_rsi_series_without_losses_flat_or_short_history():
    """No losses give 100, a flat series 50 and fewer than 15 closes stay NaN, never 0."""
    assert calc.rsi_series(_days(range(1, 31))).iloc[-1] == 100
    assert calc.rsi_series(_days([5.0] * 30)).iloc[-1] == 50
    assert calc.rsi_series(_days(range(1, 15))).isna().all()


def test_macd_matches_hand_computed_second_day():
    """Closes 10 and 11: EMA12 = 10 + 2/13, EMA26 = 10 + 2/27, signal = 0.2 * MACD."""
    frame, up, down = calc.macd_frame(_days([10, 11]))
    second = frame.iloc[1]
    assert round(second["EMA12"], 6) == 10.153846
    assert round(second["EMA26"], 6) == 10.074074
    assert round(second["MACD"], 6) == 0.079772
    assert round(second["Signal"], 6) == 0.015954
    assert round(second["Histogramm"], 6) == 0.063818
    assert frame.iloc[0][["MACD", "Signal", "Histogramm"]].eq(0).all()
    # The seed day is no observation: the first rise is not a crossing.
    assert len(up) == 0 and len(down) == 0


def test_macd_crossings_follow_the_histogram_sign():
    """A jump from a flat run crosses once; the decay back below the signal crosses down."""
    flat = [10.0] * 5
    close = _days(flat + [12.0] * 60)
    frame, up, down = calc.macd_frame(close)
    # Flat days have histogram 0 and no crossing; the jump day opens it above zero.
    assert list(up) == [close.index[5]]
    assert len(down) == 1 and down[0] > up[0]
    before = frame["Histogramm"].shift().loc[down[0]]
    assert before >= 0 and frame["Histogramm"].loc[down[0]] < 0
    # A drop mirrors it, and a jump on the third close is the earliest countable crossing.
    _, up_drop, down_drop = calc.macd_frame(_days(flat + [8.0]))
    assert list(down_drop) == [_days(flat + [8.0]).index[5]] and len(up_drop) == 0
    _, early, _ = calc.macd_frame(_days([10.0, 10.0, 12.0]))
    assert len(early) == 1


def test_relative_strength_ends_at_109_09_for_120_against_110():
    """Stock 100 -> 120 against benchmark 100 -> 110 gives RS 100 * 1.2 / 1.1 at the end."""
    index = pd.to_datetime(["2026-01-02", "2026-12-31"])
    frame = calc.relative_strength(
        pd.Series([100.0, 120.0], index), pd.Series([100.0, 110.0], index), 12
    )
    assert frame["Relative Stärke"].iloc[0] == 100
    assert round(frame["Relative Stärke"].iloc[-1], 2) == 109.09


def test_relative_strength_average_uses_full_history_and_same_factor():
    """Window starts 2026-06-01: ratio 0.5, 1.0, 1.0909; SMA2 0.75, 1.0455 rebased by 100 / 1.0."""
    index = pd.to_datetime(["2026-01-01", "2026-06-01", "2026-12-01"])
    frame = calc.relative_strength(
        pd.Series([50.0, 100.0, 120.0], index),
        pd.Series([100.0, 100.0, 110.0], index),
        7,
        span=2,
    )
    assert list(frame.index) == list(index[1:])
    np.testing.assert_allclose(frame["Relative Stärke"], [100, 109.090909], atol=1e-6)
    # Defined on the first window day because the average saw the day before.
    np.testing.assert_allclose(frame["SMA2"], [75, 104.545455], atol=1e-6)


@pytest.mark.parametrize(
    ("closes", "expected"),
    [([10] * 20, [10, 10, 10, 0]), ([9, 11] * 10, [10, 12, 8, 40])],
    ids=["flat", "alternating"],
)
def test_bollinger_matches_hand_computed_examples(closes, expected):
    """AC1/AC2: population std is 0 for constant closes and 1 for 9 and 11."""
    frame = calc.bollinger_frame(_days(closes))
    bands = frame[["SMA20", "Oberes Band", "Unteres Band", "Bandbreite"]]
    assert bands.iloc[:-1].isna().all().all()
    np.testing.assert_allclose(bands.iloc[-1], expected)
    assert frame["Squeeze"].isna().all()


def test_bollinger_squeeze_uses_trailing_126_bandwidths_and_includes_ties():
    """The first eligible session is 145, and a wider band ends the squeeze."""
    frame = calc.bollinger_frame(_days([9, 11] * 73 + [14]))
    assert frame["Squeeze"].iloc[:144].isna().all()
    assert frame["Squeeze"].iloc[144:].tolist() == [True, True, False]


def test_atr_keeps_constant_true_range_and_stop_values():
    """AC3: True Range and ATR are 2, giving a stop 4 below the close."""
    ohlc = pd.DataFrame({"High": 11, "Low": 9, "Close": 10}, index=_days([10] * 15).index)
    frame = calc.atr_frame(ohlc)
    assert frame["True Range"].eq(2).all()
    assert frame["ATR (14)"].iloc[:13].isna().all()
    stop = frame[["ATR (14)", "Stop-Abstand", "Stop-Abstand (%)", "Stop-Niveau"]]
    np.testing.assert_allclose(stop.iloc[13:], [[2, 4, 40, 6], [2, 4, 40, 6]])
    assert calc.atr_frame(ohlc.iloc[:13])["ATR (14)"].isna().all()


@pytest.mark.parametrize(("high", "low", "close"), [(13, 12, 12.5), (8, 7, 7.5)])
def test_atr_uses_previous_close_across_gaps_and_smooths_from_mean(high, low, close):
    """AC4: a gap from 10 gives TR 3, with Wilder weighting after the 14-day seed."""
    ohlc = pd.DataFrame(
        {"High": [12] + [11] * 13 + [high], "Low": [8] + [9] * 13 + [low],
         "Close": [10] * 14 + [close]},
        index=_days([10] * 15).index,
    )
    frame = calc.atr_frame(ohlc)
    assert frame["True Range"].iloc[0] == 4
    assert frame["True Range"].iloc[-1] == 3
    seed = (4 + 13 * 2) / 14
    assert frame["ATR (14)"].iloc[13] == pytest.approx(seed)
    assert frame["ATR (14)"].iloc[-1] == pytest.approx((13 * seed + 3) / 14)


def _ramp_value(flows):
    """Hand-listed years 1..10 at 10 %, plus a 2.5 % perpetuity after year 10."""
    explicit = sum(flow / 1.1**t for t, flow in enumerate(flows, 1))
    return explicit + flows[-1] * 1.025 / (0.10 - 0.025) / 1.1**10


def test_implied_target_fcf_recovers_the_year_three_cash_flow_of_the_ramp():
    """AC4: base -10 rises linearly to F = 50 in year 3, then 5 % growth to year 10."""
    flows = [10, 30, 50] + [50 * 1.05**k for k in range(1, 8)]
    market_cap = _ramp_value(flows)
    assert calc.implied_target_fcf(-10, market_cap, 0.10) == pytest.approx(
        50, abs=1e-6
    )


def test_implied_target_fcf_is_nan_when_even_f_equal_to_market_cap_falls_short():
    """AC4: with F = market cap = 0.5 the path -6.5, -3, 0.5, ... is worth less than 0.5."""
    flows = [-6.5, -3, 0.5] + [0.5 * 1.05**k for k in range(1, 8)]
    assert _ramp_value(flows) < 0.5
    assert np.isnan(calc.implied_target_fcf(-10, 0.5, 0.10))


@pytest.mark.parametrize(
    "changes",
    [
        {"discount": 0.025},
        {"ramp_years": 0},
        {"ramp_years": 11},
        {"growth_after": -1},
        {"market_cap": 0},
    ],
)
def test_implied_target_fcf_rejects_invalid_assumptions(changes):
    """Discount above terminal growth, ramp within the horizon, positive market cap."""
    arguments = {"base_fcf": -10, "market_cap": 1000, "discount": 0.10} | changes
    with pytest.raises(ValueError, match="Invalid DCF"):
        calc.implied_target_fcf(**arguments)
