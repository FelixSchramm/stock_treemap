"""Tests for the experimental bottom-candidate rule and Depot details (#162)."""

import os
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from streamlit.dataframe_util import convert_arrow_bytes_to_pandas_df
from streamlit.testing.v1 import AppTest

from portfolio_dashboard.config import CacheTTLs
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
    PriceObservation,
)
from portfolio_dashboard.models import (
    DataWarning,
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import session_calendar
from portfolio_dashboard.quote_cache import QuoteCache
from portfolio_dashboard.refresh import PortfolioRefreshCoordinator
from portfolio_dashboard.technicals import (
    BOTTOM_DRAWDOWN_THRESHOLD,
    INSUFFICIENT_HISTORY,
    SWING_WINDOW,
    BottomCandidateResult,
    ConfirmedLow,
    TechnicalSignals,
    Trend,
    experimental_bottom_candidate,
    high_52w_distance,
    unavailable_signals,
)
from portfolio_dashboard.treemap import (
    BOTTOM_CANDIDATE_LABEL,
    NOT_AVAILABLE,
    Performance,
    build_comparison_table_rows,
    format_bottom_candidate,
)
from portfolio_dashboard.ui import COURSE_PERIODS

D = Decimal
BASIS = AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE
EUR = QuoteUnit("EUR", D("1"))
BERLIN = "Europe/Berlin"
APP_PATH = Path(__file__).parents[1] / "app.py"


def _calendar(
    holidays=(),
    start=date(2025, 1, 1),
    end=date(2027, 6, 30),
    open_time=time(9, 0),
    close_time=time(17, 30),
):
    """Build a deterministic weekday session calendar with optional holidays."""
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    sessions = {day for day in days if day.weekday() < 5 and day not in holidays}
    return session_calendar(sessions, open_time, close_time, start, end)


def _after_close(day: date, close_time: time = time(17, 30)) -> datetime:
    """Return an aware timestamp immediately after the exchange close."""
    return datetime.combine(day, close_time, tzinfo=ZoneInfo(BERLIN)) + timedelta(minutes=1)


def _before_close(day: date, close_time: time = time(17, 30)) -> datetime:
    """Return an aware timestamp during regular hours before the close."""
    return datetime.combine(day, close_time, tzinfo=ZoneInfo(BERLIN)) - timedelta(minutes=30)


def _make_history(
    sessions: list[date],
    closes: list[Decimal],
    *,
    retrieved_at: datetime,
    timezone: str = BERLIN,
    basis: AdjustmentBasis | None = BASIS,
    status: ValueStatus = ValueStatus.AVAILABLE,
    warnings: tuple[DataWarning, ...] = (),
) -> PriceHistory:
    """Build a synthetic ``PriceHistory`` from aligned session dates and closes."""
    points = tuple(
        HistoryPoint(day, price, D(0)) for day, price in zip(sessions, closes, strict=True)
    )
    return PriceHistory(
        status=status,
        provenance=Provenance(
            ValuationSource.PROVIDER, retrieved_at, observed_at=retrieved_at, provider="yfinance"
        ),
        unit=EUR,
        exchange_timezone=timezone,
        adjustment_basis=basis,
        points=points,
        warnings=warnings,
    )


def _candidate_series(
    *,
    high: str = "100",
    low1: str = "70",
    low2: str = "74",
    final_close: str = "80",
    base_late: str = "77",
    extra_tail: tuple[str, ...] = (),
) -> tuple[object, list[date], list[Decimal], int, int, int]:
    """Construct a deterministic >1-year series with two clear swing lows.

    Structure relative to the default evaluation index ``eval_idx`` (around 275):
    - Early peak ``high`` well inside the 52-calendar-week window.
    - First swing low at ``low1_idx`` surrounded by higher closes.
    - Second swing low at ``low2_idx = eval_idx - SWING_WINDOW`` so ``eval_idx``
      is the exact 5th following session (first confirmation day).
    - Last 50 sessions hover around ``base_late`` so ``final_close > SMA50``.
    """
    cal = _calendar()
    all_sessions = sorted(cal.sessions)
    # Index 275 covers > 52 calendar weeks (~261 weekday sessions) with margin.
    eval_idx = 275
    low2_idx = eval_idx - SWING_WINDOW
    low1_idx = low2_idx - 25
    total = eval_idx + 1 + len(extra_tail)
    sessions = all_sessions[:total]

    closes = [D(base_late)] * total
    # Place the 52-week high clearly inside [eval_day - 52w, eval_day].
    closes[eval_idx - 200] = D(high)
    # First local low (well before low2, surrounded by higher closes).
    closes[low1_idx] = D(low1)
    # Second local low at low2_idx = eval_idx - 5.
    closes[low2_idx] = D(low2)
    closes[eval_idx] = D(final_close)
    for offset, value in enumerate(extra_tail, start=1):
        closes[eval_idx + offset] = D(value)

    return cal, sessions, closes, low1_idx, low2_idx, eval_idx


# --- Core rule & acceptance tests -------------------------------------------


def test_first_confirmation_day_requires_five_completed_following_sessions():
    """The second low contributes only after the close of the 5th following session."""
    cal, sessions, closes, low1_idx, low2_idx, eval_idx = _candidate_series(
        extra_tail=("81", "81", "82", "82", "83")
    )
    day_4 = sessions[low2_idx + SWING_WINDOW - 1]
    day_5 = sessions[eval_idx]
    assert eval_idx - low2_idx == SWING_WINDOW == 5

    # Full history retrieved after the latest bar in the fixture.
    full_history = _make_history(sessions, closes, retrieved_at=_after_close(sessions[-1]))

    # Day +4 after close: only 4 following sessions -> second low is NOT confirmed.
    res_day4 = experimental_bottom_candidate(full_history, cal, _after_close(day_4))
    assert res_day4.available is True
    assert res_day4.is_candidate is False
    assert res_day4.higher_low_met is False
    assert res_day4.latest_low == ConfirmedLow(sessions[low1_idx], D("70"))
    assert res_day4.previous_low is None

    # Day +5 before market close (intraday): as-of date is still day +4 -> NOT confirmed.
    res_day5_intraday = experimental_bottom_candidate(
        full_history, cal, _before_close(day_5)
    )
    assert res_day5_intraday == res_day4

    # Day +5 after close, but history was fetched BEFORE day +5 close -> stale_history (n. v.).
    stale_history = _make_history(sessions, closes, retrieved_at=_before_close(day_5))
    res_day5_stale = experimental_bottom_candidate(
        stale_history, cal, _after_close(day_5)
    )
    assert res_day5_stale.available is False
    assert res_day5_stale.reason == "stale_history"

    # Day +5 after close with fresh history -> FIRST confirmation day triggers candidate!
    res_day5 = experimental_bottom_candidate(full_history, cal, _after_close(day_5))
    assert res_day5.available is True
    assert res_day5.is_candidate is True
    assert res_day5.drawdown_met is True
    assert res_day5.above_sma50_met is True
    assert res_day5.higher_low_met is True
    assert res_day5.as_of_date == day_5
    assert res_day5.window_start == day_5 - timedelta(weeks=52)
    assert res_day5.previous_low == ConfirmedLow(sessions[low1_idx], D("70"))
    assert res_day5.latest_low == ConfirmedLow(sessions[low2_idx], D("74"))
    assert res_day5.current_close == D("80")
    assert res_day5.sma50 is not None and res_day5.current_close > res_day5.sma50


def test_later_prices_never_retroactively_trigger_earlier_historical_signal():
    """Evaluating at an earlier date ignores later bars completely (no look-ahead)."""
    cal, sessions, closes, _, low2_idx, eval_idx = _candidate_series(
        extra_tail=("80", "80", "80", "80", "80")
    )
    day_4 = sessions[low2_idx + SWING_WINDOW - 1]
    day_5 = sessions[eval_idx]

    full_history = _make_history(sessions, closes, retrieved_at=_after_close(sessions[-1]))
    truncated_history = _make_history(
        sessions[:eval_idx], closes[:eval_idx], retrieved_at=_after_close(day_4)
    )

    # Confirm day +5 IS a candidate on the full history.
    assert experimental_bottom_candidate(full_history, cal, _after_close(day_5)).is_candidate

    # Evaluating day +4 with future bars present must match the truncated history identically.
    at_day4_with_future = experimental_bottom_candidate(
        full_history, cal, _after_close(day_4)
    )
    at_day4_truncated = experimental_bottom_candidate(
        truncated_history, cal, _after_close(day_4)
    )
    assert at_day4_with_future == at_day4_truncated
    assert at_day4_with_future.is_candidate is False

    # Also test a later surge that puts close above SMA50 on day +6 while day +5 was below.
    cal2, sessions2, closes2, _, _, eval_idx2 = _candidate_series(
        final_close="75", base_late="77", extra_tail=("80",)
    )
    day_5_b = sessions2[eval_idx2]
    day_6_b = sessions2[eval_idx2 + 1]
    hist_with_surge = _make_history(
        sessions2, closes2, retrieved_at=_after_close(day_6_b)
    )
    res_day5_b = experimental_bottom_candidate(
        hist_with_surge, cal2, _after_close(day_5_b)
    )
    res_day6_b = experimental_bottom_candidate(
        hist_with_surge, cal2, _after_close(day_6_b)
    )
    assert res_day6_b.is_candidate is True
    assert res_day5_b.is_candidate is False
    assert res_day5_b.above_sma50_met is False


@pytest.mark.parametrize(
    ("high", "close", "expected_met"),
    [
        ("100", "80", True),
        ("100", "80.01", False),
        # Rounds to -20,00 % for display, but exact drawdown is -19.996 % > -20 %.
        ("100", "80.004", False),
        ("100", "79.996", True),
        # Repeating decimal boundary: 2.4 / 3 = 0.8 exact (-20 %).
        ("3", "2.4", True),
        ("3", "2.400001", False),
    ],
)
def test_drawdown_threshold_is_evaluated_before_rounding(high, close, expected_met):
    """Exact pre-rounding comparison against -20 % using the 52-week closing high."""
    assert BOTTOM_DRAWDOWN_THRESHOLD == D("-20")
    base = str(D(close) * D("0.95"))
    low1 = str(D(close) * D("0.85"))
    low2 = str(D(close) * D("0.90"))
    cal, sessions, closes, _, _, eval_idx = _candidate_series(
        high=high, low1=low1, low2=low2, final_close=close, base_late=base
    )
    day = sessions[eval_idx]
    history = _make_history(sessions, closes, retrieved_at=_after_close(day))

    res = experimental_bottom_candidate(history, cal, _after_close(day))
    high_res = high_52w_distance(history, cal, _after_close(day))
    assert res.available is True
    assert res.drawdown_percent == high_res.percent
    assert res.drawdown_met is expected_met
    assert res.above_sma50_met is True
    assert res.higher_low_met is True
    assert res.is_candidate is expected_met


def test_each_condition_missed_individually_and_equal_lows_tie():
    """Missing any single criterion prevents the candidate; equal lows do not count."""
    # 1. Only drawdown missed (high 100, close 80.01 -> -19.99 %).
    cal, sessions, closes, _, _, eval_idx = _candidate_series(
        high="100", low1="70", low2="74", final_close="80.01", base_late="77"
    )
    day = sessions[eval_idx]
    res_dd = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert (res_dd.available, res_dd.is_candidate) == (True, False)
    assert (res_dd.drawdown_met, res_dd.above_sma50_met, res_dd.higher_low_met) == (
        False,
        True,
        True,
    )

    # 2a. Only SMA50 missed (close strictly below SMA50).
    cal, sessions, closes, _, _, eval_idx = _candidate_series(
        high="100", low1="70", low2="74", final_close="76", base_late="78"
    )
    day = sessions[eval_idx]
    res_sma_below = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert (res_sma_below.available, res_sma_below.is_candidate) == (True, False)
    assert (
        res_sma_below.drawdown_met,
        res_sma_below.above_sma50_met,
        res_sma_below.higher_low_met,
    ) == (True, False, True)

    # 2b. Only SMA50 missed via exact equality (close == SMA50).
    cal, sessions, closes, low1_idx, low2_idx, eval_idx = _candidate_series(
        high="100", low1="70", low2="74", final_close="77", base_late="77"
    )
    # Adjust one non-swing session in the last 50 so sum of last 50 == 77 * 50 exactly.
    # Current dips inside last 50 are low1 (-7) and low2 (-3), total deficit = -10.
    closes[eval_idx - 10] = D("87")
    day = sessions[eval_idx]
    res_sma_eq = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert res_sma_eq.sma50 == D("77")
    assert res_sma_eq.current_close == D("77")
    assert (
        res_sma_eq.drawdown_met,
        res_sma_eq.above_sma50_met,
        res_sma_eq.higher_low_met,
    ) == (True, False, True)
    assert res_sma_eq.is_candidate is False

    # 3a. Only higher low missed: equal lows (tie, "Gleichstand der Tiefs").
    cal, sessions, closes, _, _, eval_idx = _candidate_series(
        high="100", low1="74", low2="74", final_close="80", base_late="77"
    )
    day = sessions[eval_idx]
    res_tie = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert (res_tie.available, res_tie.is_candidate) == (True, False)
    assert (res_tie.drawdown_met, res_tie.above_sma50_met, res_tie.higher_low_met) == (
        True,
        True,
        False,
    )
    assert res_tie.previous_low is not None and res_tie.latest_low is not None
    assert res_tie.previous_low.close == res_tie.latest_low.close == D("74")

    # 3b. Only higher low missed: second low is lower than the first.
    cal, sessions, closes, _, _, eval_idx = _candidate_series(
        high="100", low1="74", low2="70", final_close="80", base_late="77"
    )
    day = sessions[eval_idx]
    res_lower = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert (res_lower.drawdown_met, res_lower.above_sma50_met, res_lower.higher_low_met) == (
        True,
        True,
        False,
    )
    assert res_lower.is_candidate is False

    # 3c. Only higher low missed: zero confirmed lows (monotonic decline + flat tail).
    cal, sessions, closes, low1_idx, low2_idx, eval_idx = _candidate_series(
        high="100", low1="77", low2="77", final_close="80", base_late="77"
    )
    day = sessions[eval_idx]
    res_none = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert res_none.available is True
    assert res_none.previous_low is None and res_none.latest_low is None
    assert (res_none.drawdown_met, res_none.above_sma50_met, res_none.higher_low_met) == (
        True,
        True,
        False,
    )


def test_flat_bottom_counts_as_one_confirmed_low_reusing_147_rule():
    """Two consecutive equal closes at a low produce a single confirmed low."""
    cal, sessions, closes, low1_idx, low2_idx, eval_idx = _candidate_series(
        high="100", low1="70", low2="74", final_close="80", base_late="77"
    )
    # Turn low2 into a 2-day flat bottom (low2_idx - 1 and low2_idx both 74).
    closes[low2_idx - 1] = D("74")
    day = sessions[eval_idx]
    res = experimental_bottom_candidate(
        _make_history(sessions, closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    # First day of the flat bottom is low2_idx - 1; second day does not count again.
    assert res.previous_low == ConfirmedLow(sessions[low1_idx], D("70"))
    assert res.latest_low == ConfirmedLow(sessions[low2_idx - 1], D("74"))
    assert res.is_candidate is True


def test_52w_window_boundary_and_insufficient_or_invalid_history():
    """Missing coverage, gaps, invalid closes, holidays, and peak outside 52 weeks."""
    cal, sessions, closes, _, _, eval_idx = _candidate_series()
    day = sessions[eval_idx]
    window_start = day - timedelta(weeks=52)

    # Peak 1 session BEFORE window_start does not count toward the 52-week high.
    pre_window_closes = list(closes)
    pre_window_closes[eval_idx - 200] = D("77")  # remove peak inside window
    first_in_window = next(i for i, d in enumerate(sessions) if d >= window_start)
    assert first_in_window >= 1
    pre_window_closes[first_in_window - 1] = D("150")
    res_old_peak = experimental_bottom_candidate(
        _make_history(sessions, pre_window_closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert res_old_peak.available is True
    assert res_old_peak.high_price == D("80")
    assert res_old_peak.drawdown_met is False

    # Short history starting after first expected session in 52w window -> insufficient_history.
    short_sessions = sessions[first_in_window + 5:]
    short_closes = closes[first_in_window + 5:]
    res_short = experimental_bottom_candidate(
        _make_history(short_sessions, short_closes, retrieved_at=_after_close(day)),
        cal,
        _after_close(day),
    )
    assert res_short.available is False
    assert res_short.reason == INSUFFICIENT_HISTORY
    assert res_short.actual_start_date == short_sessions[0]

    # Unexpected gap inside the 52w window -> unexpected_gap.
    gap_idx = eval_idx - 100
    gap_history = _make_history(
        sessions[:gap_idx] + sessions[gap_idx + 1:],
        closes[:gap_idx] + closes[gap_idx + 1:],
        retrieved_at=_after_close(day),
    )
    res_gap = experimental_bottom_candidate(gap_history, cal, _after_close(day))
    assert res_gap.available is False
    assert res_gap.reason == "unexpected_gap"

    # Exchange holiday removed from calendar is NOT a gap.
    holiday_cal = replace(cal, sessions=cal.sessions - {sessions[gap_idx]})
    res_holiday = experimental_bottom_candidate(gap_history, holiday_cal, _after_close(day))
    assert res_holiday.available is True
    assert res_holiday.is_candidate is True

    # Missing current close.
    no_last = _make_history(
        sessions[:-1], closes[:-1], retrieved_at=_after_close(day)
    )
    assert experimental_bottom_candidate(no_last, cal, _after_close(day)).reason == (
        "missing_current_close"
    )

    # Unavailable / warned / unknown adjustment basis / invalid close / naive clock.
    base_history = _make_history(sessions, closes, retrieved_at=_after_close(day))
    missing_hist = replace(base_history, status=ValueStatus.MISSING, points=())
    assert experimental_bottom_candidate(missing_hist, cal, _after_close(day)).reason == (
        "history_unavailable"
    )
    warned_hist = replace(
        missing_hist, warnings=(DataWarning("provider_failure", "Synthetic"),)
    )
    assert experimental_bottom_candidate(warned_hist, cal, _after_close(day)).reason == (
        "provider_failure"
    )
    unknown_basis = replace(base_history, adjustment_basis=None)
    assert experimental_bottom_candidate(unknown_basis, cal, _after_close(day)).reason == (
        "unknown_adjustment_basis"
    )
    bad_closes = list(closes)
    bad_closes[eval_idx - 10] = D("NaN")
    bad_hist = _make_history(sessions, bad_closes, retrieved_at=_after_close(day))
    assert experimental_bottom_candidate(bad_hist, cal, _after_close(day)).reason == (
        "invalid_history"
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        experimental_bottom_candidate(base_history, cal, _after_close(day).replace(tzinfo=None))

    # Sparse calendar with full 52w span but < 50 sessions -> insufficient_history.
    sparse_days = [sessions[i] for i in range(0, eval_idx + 1, 10)]
    if day not in sparse_days:
        sparse_days.append(day)
    sparse_cal = session_calendar(
        sparse_days, time(9, 0), time(17, 30), cal.first_day, cal.last_day
    )
    sparse_hist = _make_history(
        sparse_days, [D("80")] * len(sparse_days), retrieved_at=_after_close(day)
    )
    res_sparse = experimental_bottom_candidate(sparse_hist, sparse_cal, _after_close(day))
    assert res_sparse.available is False
    assert res_sparse.reason == INSUFFICIENT_HISTORY


# --- Detail formatting, refresh integration & UI ----------------------------


def test_detail_formatting_covers_candidate_missed_and_unavailable_states():
    """Positionsdetails explain the experimental rule, criteria breakdown, and n. v."""
    candidate = BottomCandidateResult(
        available=True,
        is_candidate=True,
        drawdown_met=True,
        above_sma50_met=True,
        higher_low_met=True,
        drawdown_percent=D("-20.00"),
        as_of_date=date(2026, 10, 22),
        window_start=date(2025, 10, 23),
        high_price=D("100"),
        high_date=date(2026, 1, 15),
        current_close=D("80"),
        sma50=D("77.50"),
        previous_low=ConfirmedLow(date(2026, 8, 10), D("70")),
        latest_low=ConfirmedLow(date(2026, 10, 15), D("74")),
        currency="EUR",
    )
    cand_text = format_bottom_candidate(candidate)
    assert BOTTOM_CANDIDATE_LABEL in cand_text
    assert "experimentelle Beobachtung" in cand_text
    assert "23.10.2025–22.10.2026" in cand_text
    assert "-20,00 %" in cand_text
    assert "80,00 EUR" in cand_text and "77,50 EUR" in cand_text
    assert "70,00 EUR (10.08.2026)" in cand_text
    assert "74,00 EUR (15.10.2026)" in cand_text
    assert "offen" not in cand_text

    missed = replace(candidate, is_candidate=False, drawdown_met=False, drawdown_percent=D("-19.99"))
    missed_text = format_bottom_candidate(missed)
    assert BOTTOM_CANDIDATE_LABEL not in missed_text
    assert "experimentelle Beobachtung" in missed_text
    assert "nicht erfüllt (2/3)" in missed_text
    assert "(offen, ≤ -20 %)" in missed_text
    assert "(erfüllt, über SMA50)" in missed_text
    assert "(erfüllt, höheres Tief)" in missed_text

    one_low = replace(
        candidate,
        is_candidate=False,
        higher_low_met=False,
        previous_low=None,
        latest_low=ConfirmedLow(date(2026, 8, 10), D("70")),
    )
    assert "nur 1 bestätigtes Tief 70,00 EUR (10.08.2026) (offen" in format_bottom_candidate(
        one_low
    )

    zero_lows = replace(
        candidate, is_candidate=False, higher_low_met=False, previous_low=None, latest_low=None
    )
    assert "keine bestätigten Tiefs im Bezugszeitraum (offen" in format_bottom_candidate(
        zero_lows
    )

    short = BottomCandidateResult(
        reason=INSUFFICIENT_HISTORY, actual_start_date=date(2026, 3, 2), currency="EUR"
    )
    short_text = format_bottom_candidate(short)
    assert BOTTOM_CANDIDATE_LABEL not in short_text
    assert f"{NOT_AVAILABLE} (zu kurze Kurshistorie, Daten seit 02.03.2026)" in short_text

    unmapped = unavailable_signals("unverified_instrument")
    assert f"{NOT_AVAILABLE} (keine verifizierte Kurszuordnung)" in format_bottom_candidate(
        unmapped.bottom_candidate
    )


def test_refresh_coordinator_evaluates_bottom_candidate_without_extra_history_lookups():
    """Refresh attaches bottom_candidate from the already-fetched history and checks timezone."""
    cal, sessions, closes, low1_idx, low2_idx, eval_idx = _candidate_series()
    day = sessions[eval_idx]
    now = _after_close(day).astimezone(UTC)

    class _Provider:
        def __init__(self, timezone: str = BERLIN) -> None:
            self.history_calls = 0
            self.timezone = timezone

        def latest_quote(self, instrument):
            prov = Provenance(ValuationSource.PROVIDER, now, observed_at=now, provider="yfinance")
            return PriceObservation(Valuation(D("80"), ValueStatus.AVAILABLE, prov, EUR), BASIS)

        def history(self, instrument, start, end, *, minimum_points=2):
            self.history_calls += 1
            return _make_history(
                sessions, closes, retrieved_at=now, timezone=self.timezone
            )

    class _CountingCache(QuoteCache):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.history_lookups = 0

        def history(self, *args, **kwargs):
            self.history_lookups += 1
            return super().history(*args, **kwargs)

    identity = Instrument(InstrumentType.STOCK, instrument_id="SYN-BOT", trading_venue="FRA", quote_unit=EUR)
    listing = VerifiedListing(
        instrument=replace(identity, provider_mapping=ProviderMapping("yfinance", "SYNBOT.F")),
        equity_form=EquityForm.SHARE,
    )
    snapshot = PortfolioSnapshot(
        now,
        SnapshotStatus.COMPLETE,
        (
            Position(
                name="Boden Synthetik",
                quantity=D("5"),
                instrument=identity,
                category="Synthetik",
                source_row=1,
                imported_at=now,
                valuation=Valuation(D("80"), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, now), EUR),
            ),
        ),
    )

    provider = _Provider()
    cache = _CountingCache(
        provider, ttls=CacheTTLs(quotes_seconds=300, history_seconds=3600, holdings_seconds=300),
        clock=lambda: now,
    )
    coordinator = PortfolioRefreshCoordinator(
        lambda _: snapshot, cache, listings=(listing,), calendars={"FRA": cal}, clock=lambda: now
    )
    bundle = coordinator.load(refresh=True)
    assert bundle.available
    assert cache.history_lookups == 1
    assert provider.history_calls == 1
    bottom = bundle.technical_signals[0].bottom_candidate
    assert bottom.available is True
    assert bottom.is_candidate is True
    assert bottom.previous_low == ConfirmedLow(sessions[low1_idx], D("70"))
    assert bottom.latest_low == ConfirmedLow(sessions[low2_idx], D("74"))

    # Detail lines of the built table row contain the full candidate line.
    rows = build_comparison_table_rows(
        bundle.valuation,
        dict.fromkeys(COURSE_PERIODS, (Performance(None),)),
        technical_signals=bundle.technical_signals,
    )
    detail = " · ".join(rows[0].detail_lines())
    assert BOTTOM_CANDIDATE_LABEL in detail
    assert f"({sessions[low1_idx]:%d.%m.%Y})" in detail
    assert f"({sessions[low2_idx]:%d.%m.%Y})" in detail

    # Conflicting exchange timezone turns bottom_candidate into n. v.
    bad_provider = _Provider(timezone="America/New_York")
    bad_cache = _CountingCache(
        bad_provider, ttls=CacheTTLs(quotes_seconds=300, history_seconds=3600, holdings_seconds=300),
        clock=lambda: now,
    )
    bad_coordinator = PortfolioRefreshCoordinator(
        lambda _: snapshot, bad_cache, listings=(listing,), calendars={"FRA": cal}, clock=lambda: now
    )
    bad_bundle = bad_coordinator.load(refresh=True)
    assert bad_bundle.technical_signals[0].bottom_candidate == BottomCandidateResult(
        reason="exchange_timezone_mismatch"
    )


def test_demo_depot_details_show_experimental_bottom_and_single_bottom_rule(monkeypatch):
    """Demo Depot shows one bottom rule: Stabilisierung in Trend, experimental note in details."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception

    displayed = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    )
    assert displayed["Trend"].tolist() == ["Aufwärtstrend", "Stabilisierung"]
    assert "Bodenbildung" not in displayed["Trend"].tolist()

    detail_blocks = [block.value for block in app.markdown if "Unterstützungszonen" in block.value]
    assert len(detail_blocks) == 2
    assert all("Bodenbildung" not in block for block in detail_blocks)

    # Demo-Aktie A: sufficient data, drawdown criterion open -> not a candidate.
    aktie_a = detail_blocks[0]
    assert BOTTOM_CANDIDATE_LABEL not in aktie_a
    assert "experimentelle Beobachtung" in aktie_a
    assert "nicht erfüllt (2/3)" in aktie_a
    assert "23.10.2025–22.10.2026" in aktie_a
    assert "(offen, ≤ -20 %)" in aktie_a
    assert "(erfüllt, über SMA50)" in aktie_a

    # Demo-Fonds B: all three criteria met -> shows experimental bottom candidate.
    fonds_b = detail_blocks[1]
    assert BOTTOM_CANDIDATE_LABEL in fonds_b
    assert "experimentelle Beobachtung" in fonds_b
    assert "23.10.2025–22.10.2026" in fonds_b
    assert "-20,63 %" in fonds_b
    assert "200,00 EUR" in fonds_b and "197,40 EUR" in fonds_b
    assert "191,00 EUR (20.07.2026)" in fonds_b
    assert "194,80 EUR (08.10.2026)" in fonds_b
    assert Trend.BOTTOMING.value == "Stabilisierung"
    assert "Bodenbildung" not in TechnicalSignals(trend=Trend.SIDEWAYS).trend_rule
