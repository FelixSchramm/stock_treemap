"""Synthetic sessions and prices only; injected clock, no network."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
    PriceObservation,
)
from portfolio_dashboard.models import (
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import (
    PricePeriod,
    _target,
    price_period_returns,
    session_calendar,
)

USD = QuoteUnit("USD", Decimal(1))
EUR = QuoteUnit("EUR", Decimal(1))
BASIS = AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE
NY = "America/New_York"
OPEN, CLOSE = time(9, 30), time(16)


def sessions(holidays=(), start=date(2024, 1, 1), end=date(2029, 12, 31)):
    days = (start + timedelta(days=n) for n in range((end - start).days + 1))
    return session_calendar(
        (d for d in days if d.weekday() < 5 and d not in holidays),
        OPEN,
        CLOSE,
        start,
        end,
    )


def history(
    cal,
    *,
    start=date(2024, 1, 1),
    skip=(),
    overrides=None,
    basis=BASIS,
    split_on=None,
    tz=NY,
    unit=USD,
):
    overrides = overrides or {}
    points = tuple(
        HistoryPoint(
            d, Decimal(overrides.get(d, 100)), Decimal(2 if d == split_on else 0)
        )
        for d in sorted(cal.sessions)
        if start <= d and d not in skip
    )
    retrieved = datetime(2029, 1, 1, tzinfo=UTC)
    return PriceHistory(
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, retrieved, None, "synthetic"),
        unit,
        tz,
        basis,
        points,
    )


def quote(price, observed, unit=USD, basis=BASIS, *, retrieved=None):
    prov = Provenance(
        ValuationSource.PROVIDER,
        observed if retrieved is None else retrieved,
        observed,
        "synthetic",
    )
    return PriceObservation(
        Valuation(Decimal(price), ValueStatus.AVAILABLE, prov, unit), basis
    )


def ny(*args):
    return datetime(*args, tzinfo=ZoneInfo(NY))


def test_closed_market_uses_last_session_close_against_previous_close():
    cal = sessions()
    h = history(cal, overrides={date(2026, 10, 22): 100, date(2026, 10, 23): 103})
    r = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))[PricePeriod.TODAY]
    assert (r.market_open, r.current_date, r.reference_date) == (
        False,
        date(2026, 10, 23),
        date(2026, 10, 22),
    )
    assert r.percent == Decimal(3) and r.unit == USD


def test_running_market_uses_quote_against_previous_close():
    cal = sessions()
    h = history(cal, overrides={date(2026, 10, 22): 200, date(2026, 10, 23): 1})
    q = quote(190, ny(2026, 10, 23, 10, 58))
    r = price_period_returns(h, q, cal, ny(2026, 10, 23, 11))[PricePeriod.TODAY]
    assert r.market_open is True and r.percent == Decimal(-5)
    assert r.reference_date == date(2026, 10, 22)  # incomplete today bar ignored


@pytest.mark.parametrize("kind", ["none", "unit", "basis"])
def test_running_market_without_usable_quote_is_not_available(kind):
    cal = sessions()
    quotes = {
        "none": None,
        "unit": quote(100, ny(2026, 10, 23, 10), unit=EUR),
        "basis": quote(100, ny(2026, 10, 23, 10), basis=None),
    }
    out = price_period_returns(history(cal), quotes[kind], cal, ny(2026, 10, 23, 11))
    reason = {
        "none": "missing_quote",
        "unit": "unit_mismatch",
        "basis": "unknown_adjustment_basis",
    }[kind]
    assert {r.reason for r in out.values()} == {reason}
    assert all(
        r.market_open is True and r.current_date == date(2026, 10, 23)
        for r in out.values()
    )


def test_stale_quote_keeps_longer_periods_like_before_opening():
    """#532 AC1–AC3: stale_quote empties only Heute; longer periods reuse the last close."""
    cal = sessions()
    oct_15, oct_22, oct_23 = date(2026, 10, 15), date(2026, 10, 22), date(2026, 10, 23)
    h = history(cal, overrides={oct_15: 100, oct_22: 110})
    stale = quote(110, ny(2026, 10, 22, 17, 20))
    running = ny(2026, 10, 23, 9, 40)
    before_open = ny(2026, 10, 23, 8, 0)

    out = price_period_returns(h, stale, cal, running)
    pre = price_period_returns(h, None, cal, before_open)

    # AC1: only Heute is unavailable with stale_quote.
    today = out[PricePeriod.TODAY]
    assert today.percent is None and today.reason == "stale_quote"
    assert today.market_open is True and today.current_date == oct_23
    week = out[PricePeriod.WEEK]
    assert week.percent == Decimal(10)
    assert (week.current_date, week.reference_date) == (oct_22, oct_15)

    # AC2: Woche, Monat and Jahr match the pre-opening result.
    for period in (PricePeriod.WEEK, PricePeriod.MONTH, PricePeriod.YEAR):
        assert out[period].percent == pre[period].percent
        assert out[period].current_date == pre[period].current_date
        assert out[period].reference_date == pre[period].reference_date
        assert out[period].market_open is True

    # AC3: missing last completed close empties longer periods with missing_current_close.
    missing = price_period_returns(history(cal, skip=(oct_22,)), stale, cal, running)
    assert missing[PricePeriod.TODAY].reason == "stale_quote"
    for period in (PricePeriod.WEEK, PricePeriod.MONTH, PricePeriod.YEAR):
        assert missing[period].percent is None
        assert missing[period].reason == "missing_current_close"
        assert missing[period].current_date == oct_22
        assert missing[period].market_open is True

    # Unexpected bar after the last completed close keeps calendar_incomplete on longer periods.
    unexpected = history(cal, overrides={oct_22: 110})
    unexpected = replace(
        unexpected,
        points=(*unexpected.points, HistoryPoint(date(2026, 10, 24), Decimal(111), Decimal(0))),
    )
    bad = price_period_returns(unexpected, stale, cal, running)
    assert bad[PricePeriod.TODAY].reason == "stale_quote"
    for period in (PricePeriod.WEEK, PricePeriod.MONTH, PricePeriod.YEAR):
        assert bad[period].reason == "calendar_incomplete"
        assert bad[period].current_date is None and bad[period].market_open is None


@pytest.mark.parametrize(
    "now",
    [
        ny(2026, 10, 24, 12),  # Saturday
        ny(2026, 10, 25, 23),  # Sunday
        ny(2026, 10, 26, 8),  # Monday before open
    ],
)
def test_weekend_and_before_open_show_last_finished_session(now):
    cal = sessions()
    r = price_period_returns(history(cal), None, cal, now)[PricePeriod.TODAY]
    assert r.current_date == date(2026, 10, 23) and r.market_open is False


def test_holiday_session_is_skipped_for_today_and_week():
    cal = sessions(holidays={date(2026, 10, 22), date(2026, 10, 16)})
    h = history(
        cal,
        overrides={
            date(2026, 10, 21): 50,
            date(2026, 10, 15): 80,
            date(2026, 10, 23): 100,
        },
    )
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert out[PricePeriod.TODAY].reference_date == date(2026, 10, 21)
    week = out[PricePeriod.WEEK]
    assert week.target_date == date(2026, 10, 16)
    assert week.reference_date == date(2026, 10, 15)
    assert week.percent == Decimal(25)


def test_exchange_timezone_decides_the_local_session_date():
    cal = replace(sessions(), open_time=time(9), close_time=time(15))
    h = history(cal, tz="Asia/Tokyo")
    # 23:00 UTC on the 22nd is 08:00 JST on the 23rd: before open.
    before = price_period_returns(h, None, cal, datetime(2026, 10, 22, 23, tzinfo=UTC))
    assert before[PricePeriod.TODAY].current_date == date(2026, 10, 22)
    # 07:00 UTC on the 23rd is 16:00 JST: the 23rd has closed.
    after = price_period_returns(h, None, cal, datetime(2026, 10, 23, 7, tzinfo=UTC))
    assert after[PricePeriod.TODAY].current_date == date(2026, 10, 23)


TOKYO = "Asia/Tokyo"


def tokyo_sessions():
    return replace(
        sessions(),
        open_time=time(9),
        close_time=time(15, 30),
        break_start=time(11, 30),
        break_end=time(12, 30),
    )


def tokyo(*args):
    return datetime(*args, tzinfo=ZoneInfo(TOKYO))


@pytest.mark.parametrize(
    ("clock", "market_open"),
    [
        (time(11, 29), True),  # morning session
        (time(11, 30), False),  # break begins
        (time(12, 29), False),
        (time(12, 30), True),  # afternoon session
    ],
)
def test_midday_break_pauses_trading_but_keeps_todays_quote(clock, market_open):
    cal = tokyo_sessions()
    h = history(cal, tz=TOKYO, overrides={date(2026, 10, 22): 200})
    q = quote(190, tokyo(2026, 10, 23, 11, 29))
    now = datetime.combine(date(2026, 10, 23), clock, tzinfo=ZoneInfo(TOKYO))
    r = price_period_returns(h, q, cal, now)[PricePeriod.TODAY]
    assert r.market_open is market_open
    assert (r.current_date, r.reference_date) == (date(2026, 10, 23), date(2026, 10, 22))
    assert r.percent == Decimal(-5)


def test_midday_break_without_quote_keeps_the_session_date():
    cal = tokyo_sessions()
    out = price_period_returns(history(cal, tz=TOKYO), None, cal, tokyo(2026, 10, 23, 12))
    assert {r.reason for r in out.values()} == {"missing_quote"}
    assert all(
        r.market_open is False and r.current_date == date(2026, 10, 23)
        for r in out.values()
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (time(11, 30), None),
        (None, time(12, 30)),
        (time(12, 30), time(11, 30)),
        (OPEN, time(12)),  # must start after the open
        (time(12), CLOSE),  # and end before the close
    ],
)
def test_break_must_be_complete_and_inside_regular_hours(start, end):
    with pytest.raises(ValueError):
        replace(sessions(), break_start=start, break_end=end)


def test_naive_now_is_rejected():
    cal = sessions()
    with pytest.raises(ValueError):
        price_period_returns(history(cal), None, cal, datetime(2026, 10, 23, 17))


@pytest.mark.parametrize(
    ("period", "current", "target"),
    [
        (PricePeriod.WEEK, date(2026, 3, 3), date(2026, 2, 24)),
        (PricePeriod.MONTH, date(2026, 3, 31), date(2026, 2, 28)),
        (PricePeriod.MONTH, date(2028, 3, 31), date(2028, 2, 29)),
        (PricePeriod.MONTH, date(2026, 1, 31), date(2025, 12, 31)),
        (PricePeriod.MONTH, date(2026, 5, 31), date(2026, 4, 30)),
        (PricePeriod.YEAR, date(2028, 2, 29), date(2027, 2, 28)),
        (PricePeriod.YEAR, date(2026, 10, 23), date(2025, 10, 23)),
    ],
)
def test_calendar_targets_clamp_month_end_and_leap_day(period, current, target):
    assert _target(period, current) == target


def test_month_end_reference_falls_back_to_last_close_at_or_before_target():
    # 2026-02-28 is a Saturday: the reference is Friday the 27th.
    cal = sessions()
    h = history(cal, overrides={date(2026, 2, 27): 50, date(2026, 3, 31): 55})
    r = price_period_returns(h, None, cal, ny(2026, 3, 31, 17))[PricePeriod.MONTH]
    assert (r.target_date, r.reference_date) == (date(2026, 2, 28), date(2026, 2, 27))
    assert r.percent == Decimal(10)


def test_leap_day_year_reference():
    # 2027-02-28 is a Sunday: the reference is Friday the 26th.
    cal = sessions()
    h = history(cal, overrides={date(2027, 2, 26): 80, date(2028, 2, 29): 100})
    r = price_period_returns(h, None, cal, ny(2028, 2, 29, 17))[PricePeriod.YEAR]
    assert (r.target_date, r.reference_date) == (date(2027, 2, 28), date(2027, 2, 26))
    assert r.percent == Decimal(25)


def test_split_event_does_not_create_a_jump_or_get_adjusted_twice():
    cal = sessions()
    h = history(cal, split_on=date(2026, 10, 20))  # closes already comparable
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert out[PricePeriod.WEEK].percent == 0
    assert out[PricePeriod.TODAY].percent == 0


def test_unknown_adjustment_basis_is_not_available():
    cal = sessions()
    h = history(cal, basis=None)
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert {r.reason for r in out.values()} == {"unknown_adjustment_basis"}


def test_return_is_price_only_in_trading_currency_units():
    pence = QuoteUnit("GBP", Decimal("0.01"))
    cal = sessions()
    h = history(
        cal,
        unit=pence,
        overrides={date(2026, 10, 22): 100, date(2026, 10, 23): 101},
    )
    r = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))[PricePeriod.TODAY]
    assert r.percent == Decimal(1) and r.unit == pence


def test_insufficient_history_for_new_listing():
    cal = sessions()
    h = history(cal, start=date(2026, 10, 1))
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert out[PricePeriod.TODAY].available and out[PricePeriod.WEEK].available
    for period in (PricePeriod.MONTH, PricePeriod.YEAR):
        assert out[period].reason == "insufficient_history"
        assert out[period].target_date is not None and out[period].percent is None


def test_unexpected_gap_is_bounded_and_not_treated_as_holiday():
    cal = sessions()
    now = ny(2026, 10, 23, 17)
    gap = {date(2026, 10, 16), date(2026, 10, 15), date(2026, 10, 14)}
    week = price_period_returns(history(cal, skip=gap), None, cal, now)[
        PricePeriod.WEEK
    ]
    assert week.reason == "unexpected_gap" and week.reference_date == date(2026, 10, 16)
    # Two missing expected sessions are still bridged.
    ok = history(cal, skip={date(2026, 10, 16), date(2026, 10, 15)})
    bridged = price_period_returns(ok, None, cal, now)[PricePeriod.WEEK]
    assert bridged.reference_date == date(2026, 10, 14)


def test_missing_current_and_previous_close_give_reasons():
    cal = sessions()
    now = ny(2026, 10, 23, 17)
    no_current = history(cal, skip={date(2026, 10, 23)})
    out = price_period_returns(no_current, None, cal, now)
    assert {r.reason for r in out.values()} == {"missing_current_close"}
    no_prev = history(cal, skip={date(2026, 10, 22)})
    today = price_period_returns(no_prev, None, cal, now)[PricePeriod.TODAY]
    assert today.reason == "missing_reference_close"


def test_unavailable_history_and_zero_reference():
    cal = sessions()
    now = ny(2026, 10, 23, 17)
    bad = PriceHistory(ValueStatus.MISSING, history(cal).provenance)
    week = price_period_returns(bad, None, cal, now)[PricePeriod.WEEK]
    assert week.reason == "history_unavailable"
    zero = history(cal, overrides={date(2026, 10, 22): 0})
    today = price_period_returns(zero, None, cal, now)[PricePeriod.TODAY]
    assert today.reason == "zero_reference"


def test_calendar_ending_before_today_is_incomplete_not_bridged():
    cal = sessions(end=date(2026, 9, 30))
    h = history(sessions(end=date(2026, 10, 23)))  # newer bars exist
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert {r.reason for r in out.values()} == {"calendar_incomplete"}
    assert all(r.current_date is None and not r.available for r in out.values())


def test_calendar_starting_after_a_target_is_incomplete():
    cal = sessions(start=date(2026, 6, 1))
    out = price_period_returns(history(cal), None, cal, ny(2026, 10, 23, 17))
    assert out[PricePeriod.TODAY].available and out[PricePeriod.MONTH].available
    assert out[PricePeriod.YEAR].reason == "calendar_incomplete"


def test_history_bar_on_a_day_the_calendar_lacks_is_incomplete():
    cal = sessions(holidays={date(2026, 10, 23)})
    h = history(sessions())  # has a bar on the listed holiday
    out = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))
    assert {r.reason for r in out.values()} == {"calendar_incomplete"}


def test_missing_current_close_keeps_session_date_and_state():
    cal = sessions()
    h = history(cal, skip={date(2026, 10, 23)})
    r = price_period_returns(h, None, cal, ny(2026, 10, 23, 17))[PricePeriod.TODAY]
    assert r.reason == "missing_current_close"
    assert (r.current_date, r.market_open) == (date(2026, 10, 23), False)


@pytest.mark.parametrize(
    ("now", "market_open", "day"),
    [
        (ny(2026, 10, 23, 9, 29), False, date(2026, 10, 22)),
        (ny(2026, 10, 23, 9, 30), True, date(2026, 10, 23)),
        (ny(2026, 10, 23, 15, 59), True, date(2026, 10, 23)),
        (ny(2026, 10, 23, 16), False, date(2026, 10, 23)),
    ],
)
def test_open_and_close_boundaries(now, market_open, day):
    cal = sessions()
    q = quote(100, ny(2026, 10, 23, 9, 30))
    r = price_period_returns(history(cal), q, cal, now)[PricePeriod.TODAY]
    assert r.market_open is market_open and r.current_date == day


def test_quote_newer_than_run_start_but_not_after_retrieval_is_accepted():
    cal = sessions()
    now = ny(2026, 10, 23, 11)
    h = history(cal, overrides={date(2026, 10, 22): 100})
    q = quote(
        110,
        ny(2026, 10, 23, 11, 0, 40),
        retrieved=ny(2026, 10, 23, 11, 0, 41),
    )
    out = price_period_returns(h, q, cal, now)
    assert out[PricePeriod.TODAY].percent == Decimal(10)
    assert all(r.reason != "stale_quote" for r in out.values())


def test_quote_without_time_or_from_the_future_is_rejected():
    cal = sessions()
    now = ny(2026, 10, 23, 11)
    undated = quote(100, now)
    undated = replace(
        undated,
        valuation=replace(
            undated.valuation,
            provenance=replace(undated.valuation.provenance, observed_at=None),
        ),
    )
    future = quote(
        100,
        ny(2026, 10, 23, 11, 1),
        retrieved=ny(2026, 10, 23, 11, 0, 41),
    )
    out_undated = price_period_returns(history(cal), undated, cal, now)
    assert {r.reason for r in out_undated.values()} == {"missing_quote_time"}
    out_future = price_period_returns(history(cal), future, cal, now)
    assert out_future[PricePeriod.TODAY].reason == "stale_quote"
    for period in (PricePeriod.WEEK, PricePeriod.MONTH, PricePeriod.YEAR):
        assert out_future[period].reason is None
        assert out_future[period].current_date == date(2026, 10, 22)
