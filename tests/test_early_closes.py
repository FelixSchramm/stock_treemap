"""Real closing times on shortened trading days (#166); synthetic bars, no network."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from conftest import copy_demo_snapshot

from portfolio_dashboard.backend import markets
from portfolio_dashboard.demo import DEMO_TIMESTAMP
from portfolio_dashboard.local_source import (
    _early_closes,
    venue_calendar,
    venue_calendars,
)
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
    PriceObservation,
)
from portfolio_dashboard.market_overview import market_calendars, market_clock
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import (
    PricePeriod,
    completed_sessions,
    price_period_returns,
    session_calendar,
    session_closed_between,
)
from portfolio_dashboard.quote_cache import QuoteCache
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.technicals import (
    daily_sma200,
    high_52w_distance,
    momentum_12_1,
)
from portfolio_dashboard.watchlist_refresh import session_running

NY_NAME = "America/New_York"
NY = ZoneInfo(NY_NAME)
HALF_DAY = date(2026, 11, 27)  # day after Thanksgiving: NYSE closes at 13:00
USD = QuoteUnit("USD", Decimal(1))
BASIS = AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE
CALENDARS = market_calendars(date(2026, 11, 27))
NYQ = CALENDARS["NYQ"]


def ny(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), NY).astimezone(UTC)


def bars(retrieved_at, end=HALF_DAY, calendar=NYQ):
    """One rising synthetic close per session up to ``end``."""
    days = sorted(d for d in calendar.sessions if d <= end)
    return PriceHistory(
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, retrieved_at, None, "synthetic"),
        USD,
        NY_NAME,
        BASIS,
        tuple(HistoryPoint(d, Decimal(100 + i), Decimal(0)) for i, d in enumerate(days)),
    )


@pytest.mark.parametrize(("hour", "minute", "open_"), [(12, 59, True), (13, 0, False)])
def test_nyse_half_day_closes_at_one(hour, minute, open_):
    now = ny(HALF_DAY, hour, minute)
    assert session_running(NYQ, NY_NAME, now) is open_
    assert (HALF_DAY in set(completed_sessions(NYQ, now.astimezone(NY)))) is not open_
    clocks = {clock.label: clock.status for clock in market_clock(now, CALENDARS)}
    assert clocks["New York"] == ("offen" if open_ else "geschlossen")


def test_period_returns_use_the_quote_until_one_and_the_close_from_one():
    history = bars(ny(HALF_DAY, 13, 5))
    observed = ny(HALF_DAY, 12, 58)
    quote = PriceObservation(
        Valuation(
            Decimal(999), ValueStatus.AVAILABLE,
            Provenance(ValuationSource.PROVIDER, observed, observed, "synthetic"), USD,
        ),
        BASIS,
    )
    before = price_period_returns(history, quote, NYQ, ny(HALF_DAY, 12, 59))[PricePeriod.TODAY]
    after = price_period_returns(history, quote, NYQ, ny(HALF_DAY, 13))[PricePeriod.TODAY]
    assert (before.market_open, before.current_price) == (True, Decimal(999))
    assert (after.market_open, after.current_price) == (False, history.points[-1].close)
    assert after.current_date == HALF_DAY


class CountingProvider:
    """History stamped with the fetch time; counts the fetches."""

    def __init__(self, clock):
        self.clock = clock
        self.calls = 0

    def history(self, instrument, start, end, *, minimum_points=2):
        self.calls += 1
        return bars(self.clock())


@pytest.mark.parametrize(
    ("fetched", "shown", "calls"),
    [((12, 30), (13, 5), 2), ((13, 5), (16, 5), 1)],
    ids=["before-early-close", "after-early-close"],
)
def test_cached_history_is_stale_only_across_the_early_close(fetched, shown, calls):
    now = [ny(HALF_DAY, *fetched)]
    provider = CountingProvider(lambda: now[0])
    cache = QuoteCache(provider, clock=lambda: now[0])
    instrument = Instrument(InstrumentType.STOCK, trading_venue="NYQ")
    for moment in (now[0], ny(HALF_DAY, *shown)):
        now[0] = moment
        cache.history(instrument, NYQ.first_day, NYQ.last_day, sessions=NYQ)
    assert provider.calls == calls


@pytest.mark.parametrize(("hour", "minute", "stale"), [(12, 30, True), (13, 5, False)])
def test_technicals_accept_a_history_fetched_after_the_early_close(hour, minute, stale):
    history = bars(ny(HALF_DAY, hour, minute))
    results = [
        daily_sma200(history, NYQ, ny(HALF_DAY, 14)),
        high_52w_distance(history, NYQ, ny(HALF_DAY, 14)),
        # One month before 28 December the reference session is the half day.
        momentum_12_1(history, venue_calendar("NYQ", date(2026, 12, 28)), ny(date(2026, 12, 28), 17)),
    ]
    assert [result.reason == "stale_history" for result in results] == [stale] * 3


def test_normal_days_and_venues_without_early_closes_keep_their_hours():
    normal = date(2026, 11, 25)
    assert session_running(NYQ, NY_NAME, ny(normal, 15, 59))
    assert not session_running(NYQ, NY_NAME, ny(normal, 16))
    frankfurt = CALENDARS["FRA"]
    assert not frankfurt.early_closes
    assert frankfurt.close_on(date(2026, 12, 30)) == time(22)
    plain = session_calendar([normal], time(9), time(17), normal, normal)
    assert plain.close_on(normal) == time(17)
    since = datetime(2026, 11, 25, 12, tzinfo=UTC)
    assert not session_closed_between(plain, "UTC", since, since + timedelta(hours=4))


@pytest.mark.parametrize(
    ("venue", "day", "closes"),
    [
        ("NMS", date(2026, 12, 24), time(13)),
        ("GER", date(2026, 12, 30), time(14)),
        ("PAR", date(2026, 12, 24), time(14, 5)),
        ("HKG", date(2026, 12, 24), time(12)),
        ("LSE", date(2026, 12, 24), time(12, 30)),
    ],
)
def test_early_closes_come_from_each_venues_library_calendar(venue, day, closes):
    assert market_calendars(date(2026, 12, 1))[venue].close_on(day) == closes


def test_single_venue_calendar_has_the_same_early_closes():
    today = date(2026, 12, 1)
    for venue, calendar in venue_calendars(today).items():
        assert venue_calendar(venue, today).early_closes == calendar.early_closes


def test_stored_sessions_of_a_half_day_close_early_without_a_break():
    day = date(2026, 12, 23)
    venues = [("Hongkong", "HKG", "Asia/Hong_Kong")]
    (hkg,) = markets._venue_sessions(day, market_calendars(day), venues=venues, days=2)
    full, half = hkg.days[day], hkg.days[date(2026, 12, 24)]
    assert (full.closes.time(), full.break_start.time()) == (time(16), time(12))
    assert (half.closes.time(), half.break_start, half.break_end) == (time(12), None, None)
    after = datetime(2026, 12, 24, 12, 30, tzinfo=ZoneInfo("Asia/Hong_Kong"))
    assert markets.venue_clocks((hkg,), after)[0].status == "geschlossen"


def test_library_closes_outside_the_regular_hours_are_ignored():
    day = date(2026, 12, 24)
    span = (frozenset({day}), day, day, ((day, time(18)),))
    assert _early_closes(span, time(9), time(17)) == {}
    assert _early_closes(None, time(9), time(17)) == {}


@pytest.mark.parametrize("closes", [time(9), time(17), time(18)])
def test_calendar_rejects_an_early_close_outside_the_regular_hours(closes):
    day = date(2026, 12, 24)
    with pytest.raises(ValueError, match="early close"):
        session_calendar([day], time(9), time(17), day, day, early_closes={day: closes})


def test_snapshot_written_before_early_closes_still_loads(tmp_path):
    # The committed demo snapshot predates this change and stores regular closing times.
    source = SnapshotSource.from_dir(copy_demo_snapshot(tmp_path / "snapshot"))
    bundle = SnapshotCoordinator(source, clock=lambda: DEMO_TIMESTAMP).markets_bundle()
    assert any(session for venue in bundle.sessions for session in venue.days.values())
