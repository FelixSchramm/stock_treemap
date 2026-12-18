"""Unified 52-week closing high distance across Analyse, Depot and Watchlist (#160)."""

import os
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from streamlit.dataframe_util import convert_arrow_bytes_to_pandas_df
from streamlit.testing.v1 import AppTest

from portfolio_dashboard.config import CacheTTLs
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.summary import (
    NA,
    high_52w_from_bundle,
    key_figures,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.local_source import venue_calendar, venue_calendars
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
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.technicals import (
    HIGH_52W_WEEKS,
    INSUFFICIENT_HISTORY,
    High52wResult,
    SupportMethod,
    TechnicalSignals,
    Trend,
    high_52w_distance,
)
from portfolio_dashboard.treemap import (
    HIGH_52W_NOTE,
    NOT_AVAILABLE,
    TECH_HIGH_DISTANCE,
    Performance,
    build_comparison_table_rows,
    format_high_52w,
    sort_table_rows,
)
from portfolio_dashboard.ui import (
    AREA_RADIO_KEY,
    COURSE_PERIODS,
    SORT_FIELD_KEY,
    WATCHLIST_SORT_FIELD_KEY,
    WATCHLIST_SORT_ORDER_KEY,
)
from portfolio_dashboard.valuations import value_portfolio
from portfolio_dashboard.watchlist_quotes import (
    PERIODS,
    WatchlistEntry,
    WatchlistEntryStatus,
    WatchlistOrigin,
    WatchlistPeriodValue,
    sheet_entry,
)
from portfolio_dashboard.watchlist_refresh import WatchlistRefreshCoordinator
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    OPTIONAL_HEADERS,
    parse_watchlist_rows,
)
from portfolio_dashboard.watchlist_view import (
    SORT_BY_HIGH_52W,
    build_rows,
    sort_rows,
)

BASIS = AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE
EUR = QuoteUnit("EUR", Decimal("1"))
USD = QuoteUnit("USD", Decimal("1"))
BERLIN = "Europe/Berlin"
NY = "America/New_York"
APP_PATH = Path(__file__).parents[1] / "app.py"


def _calendar(
    holidays=(),
    start=date(2024, 1, 1),
    end=date(2027, 12, 31),
    open_time=time(9, 0),
    close_time=time(17, 30),
):
    """Build a deterministic weekday session calendar with explicit holidays."""
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    sessions = {day for day in days if day.weekday() < 5 and day not in holidays}
    return session_calendar(sessions, open_time, close_time, start, end)


def _history(
    cal,
    *,
    start=date(2024, 1, 1),
    end=date(2027, 12, 31),
    skip=(),
    overrides=None,
    default_close=80,
    basis=BASIS,
    tz=BERLIN,
    unit=EUR,
    retrieved_at=datetime(2027, 1, 1, tzinfo=UTC),
):
    """Build synthetic split-adjusted daily closes over ``cal``."""
    overrides = overrides or {}
    points = tuple(
        HistoryPoint(
            day,
            Decimal(str(overrides.get(day, default_close))),
            Decimal(0),
        )
        for day in sorted(cal.sessions)
        if start <= day <= end and day not in skip
    )
    return PriceHistory(
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, retrieved_at, None, "synthetic"),
        unit,
        tz,
        basis,
        points,
    )


def _berlin(*args):
    """Construct a Europe/Berlin aware datetime."""
    return datetime(*args, tzinfo=ZoneInfo(BERLIN))


def _analysis_bundle_from_history(
    history: PriceHistory,
    *,
    symbol="SYN1.F",
    exchange="FRA",
    retrieved_at: datetime,
    intraday_high_multiplier=1.0,
    extra_rows=None,
):
    """Build a synthetic exploration bundle from the same closing series."""
    rows = {point.session_date: float(point.close) for point in history.points}
    if extra_rows:
        rows.update(extra_rows)
    ordered = sorted(rows)
    close_values = [rows[d] for d in ordered]
    index = pd.to_datetime(ordered)
    frame = pd.DataFrame(
        {
            "Open": close_values,
            "High": [val * intraday_high_multiplier for val in close_values],
            "Low": [val * 0.95 for val in close_values],
            "Close": close_values,
            "Adj Close": close_values,
            "Volume": [1_000_000.0] * len(ordered),
        },
        index=index,
    )
    currency = history.unit.currency if history.unit is not None else "EUR"
    bundle = demo_bundle()
    bundle["symbol"] = symbol
    bundle["name"] = "Synthetik Aktie"
    bundle["exchange"] = exchange
    bundle["retrieved_at"] = retrieved_at.astimezone(UTC).isoformat()
    bundle["currencies"] = {**bundle["currencies"], symbol: currency}
    bundle["prices"] = {**bundle["prices"], symbol: frame}
    bundle["info"] = {
        **bundle["info"],
        "currency": currency,
        "exchangeTimezoneName": history.exchange_timezone,
    }
    return bundle


# --- AC1 & AC2: formula, window boundaries, start coverage, gaps, intraday ---


def test_formula_high_100_close_96_gives_minus_4_and_new_high_gives_0():
    """High 100 and close 96 yield -4 %; a new closing high yields 0 %."""
    assert HIGH_52W_WEEKS == 52
    cal = _calendar()
    as_of = date(2026, 10, 23)  # Friday
    now = _berlin(2026, 10, 23, 18, 0)

    below = _history(
        cal,
        overrides={date(2026, 6, 15): 100, as_of: 96},
        retrieved_at=now,
    )
    result = high_52w_distance(below, cal, now)
    assert result.percent == Decimal("-4")
    assert result.reason is None
    assert result.as_of_date == as_of
    assert result.window_start == date(2025, 10, 24)
    assert result.high_price == Decimal("100")
    assert result.high_date == date(2026, 6, 15)
    assert result.current_close == Decimal("96")
    assert result.currency == "EUR"

    new_high = _history(
        cal,
        overrides={date(2026, 6, 15): 100, as_of: 120},
        retrieved_at=now,
    )
    at_high = high_52w_distance(new_high, cal, now)
    assert at_high.percent == Decimal("0")
    assert at_high.high_price == Decimal("120")
    assert at_high.high_date == as_of

    tied_high = _history(
        cal,
        overrides={date(2026, 6, 15): 100, as_of: 100},
        retrieved_at=now,
    )
    tied = high_52w_distance(tied_high, cal, now)
    assert tied.percent == Decimal("0")
    assert tied.high_date == date(2026, 6, 15)


def test_window_boundary_includes_exact_52w_date_and_excludes_day_before():
    """A peak exactly 52 calendar weeks back counts; one calendar day earlier does not."""
    cal = _calendar()
    as_of = date(2026, 10, 23)  # Friday
    boundary = as_of - timedelta(weeks=52)  # Friday 2025-10-24
    outside = boundary - timedelta(days=1)  # Thursday 2025-10-23
    now = _berlin(2026, 10, 23, 18, 0)

    on_boundary = _history(
        cal,
        overrides={boundary: 100, as_of: 96},
        retrieved_at=now,
    )
    res_in = high_52w_distance(on_boundary, cal, now)
    assert res_in.percent == Decimal("-4")
    assert res_in.high_date == boundary

    before_boundary = _history(
        cal,
        overrides={outside: 200, date(2026, 5, 4): 100, as_of: 96},
        retrieved_at=now,
    )
    res_out = high_52w_distance(before_boundary, cal, now)
    assert res_out.percent == Decimal("-4")
    assert res_out.high_price == Decimal("100")
    assert res_out.high_date == date(2026, 5, 4)


def test_holiday_on_window_start_accepts_first_expected_session():
    """When window_start itself is an exchange holiday, coverage starts at the next session."""
    as_of = date(2026, 7, 3)  # Friday
    boundary = as_of - timedelta(weeks=52)  # Friday 2025-07-04 (holiday)
    first_session = date(2025, 7, 7)  # Monday
    cal = _calendar(holidays={boundary})
    now = _berlin(2026, 7, 3, 18, 0)

    h = _history(
        cal,
        start=first_session,
        end=as_of,
        overrides={first_session: 100, as_of: 96},
        retrieved_at=now,
    )
    result = high_52w_distance(h, cal, now)
    assert result.percent == Decimal("-4")
    assert result.high_date == first_session
    assert result.actual_start_date == first_session

    # Missing that first expected session makes the history too short.
    shorter = _history(
        cal,
        start=date(2025, 7, 8),
        end=as_of,
        overrides={as_of: 96},
        retrieved_at=now,
    )
    res_short = high_52w_distance(shorter, cal, now)
    assert res_short.percent is None
    assert res_short.reason == INSUFFICIENT_HISTORY
    assert res_short.actual_start_date == date(2025, 7, 8)


def test_open_session_excludes_running_bar_and_requires_post_close_fetch():
    """During an open session only completed closes count; stale pre-close history is rejected."""
    cal = _calendar()
    thursday = date(2026, 10, 22)
    friday = date(2026, 10, 23)
    during_friday = _berlin(2026, 10, 23, 12, 0)
    after_friday_close = _berlin(2026, 10, 23, 18, 0)

    # Running Friday bar has an extreme intraday spike (500) that must not affect Thursday's close.
    h = _history(
        cal,
        end=friday,
        overrides={date(2026, 4, 15): 100, thursday: 96, friday: 500},
        retrieved_at=during_friday,
    )
    open_res = high_52w_distance(h, cal, during_friday)
    assert open_res.percent == Decimal("-4")
    assert open_res.as_of_date == thursday
    assert open_res.high_price == Decimal("100")

    # After Friday's close, a history fetched at 12:00 is stale (could hold an intraday bar).
    stale = high_52w_distance(h, cal, after_friday_close)
    assert stale.percent is None
    assert stale.reason == "stale_history"

    # Once freshly fetched after Friday's close, Friday becomes the new closing high (0 %).
    refreshed = replace(
        h, provenance=replace(h.provenance, retrieved_at=after_friday_close)
    )
    closed_res = high_52w_distance(refreshed, cal, after_friday_close)
    assert closed_res.percent == Decimal("0")
    assert closed_res.as_of_date == friday
    assert closed_res.high_price == Decimal("500")


def test_gaps_missing_close_invalid_bars_and_calendar_checks():
    """Explicitly reject gaps, missing current close, invalid values and incomplete calendars."""
    cal = _calendar(holidays={date(2026, 5, 1)})
    as_of = date(2026, 10, 23)
    now = _berlin(2026, 10, 23, 18, 0)

    # Holiday on 2026-05-01 is NOT a gap.
    clean = _history(cal, overrides={date(2026, 4, 10): 100, as_of: 96}, retrieved_at=now)
    assert high_52w_distance(clean, cal, now).percent == Decimal("-4")

    # Missing expected session inside the 52-week window -> unexpected_gap.
    gapped = _history(cal, skip={date(2026, 5, 4)}, retrieved_at=now)
    gap_res = high_52w_distance(gapped, cal, now)
    assert gap_res.percent is None
    assert gap_res.reason == "unexpected_gap"

    # Missing close on as_of_date -> missing_current_close.
    no_last = _history(cal, skip={as_of}, retrieved_at=now)
    assert high_52w_distance(no_last, cal, now).reason == "missing_current_close"

    # Invalid closes inside the 52-week window -> invalid_history.
    for bad in ("0", "-5", "NaN", "Infinity"):
        bad_hist = _history(cal, overrides={date(2026, 6, 1): bad}, retrieved_at=now)
        assert high_52w_distance(bad_hist, cal, now).reason == "invalid_history"

    # Non-positive close strictly before window_start does not corrupt a complete 52W window
    # and does not count as valid pre-window history if the window start is missing.
    bad_old = _history(
        cal,
        start=date(2025, 10, 20),
        overrides={date(2025, 10, 20): 0, date(2026, 4, 10): 100, as_of: 96},
        retrieved_at=now,
    )
    assert high_52w_distance(bad_old, cal, now).percent == Decimal("-4")
    bad_old_only = _history(
        cal,
        start=date(2025, 10, 20),
        skip={date(2025, 10, 21), date(2025, 10, 22), date(2025, 10, 23), date(2025, 10, 24)},
        overrides={date(2025, 10, 20): 0, as_of: 96},
        retrieved_at=now,
    )
    assert high_52w_distance(bad_old_only, cal, now).reason == INSUFFICIENT_HISTORY

    # Duplicate session date -> invalid_history.
    dup = replace(clean, points=(*clean.points, clean.points[10]))
    assert high_52w_distance(dup, cal, now).reason == "invalid_history"

    # Calendar too short at window start or end, or unexpected bar on a holiday after as_of.
    short_cal = replace(cal, first_day=date(2025, 11, 1))
    assert high_52w_distance(clean, short_cal, now).reason == "calendar_incomplete"
    ended_cal = replace(cal, last_day=date(2026, 10, 22))
    assert high_52w_distance(clean, ended_cal, now).reason == "calendar_incomplete"
    sat_bar = replace(
        clean, points=(*clean.points, HistoryPoint(date(2026, 10, 24), Decimal(99), Decimal(0)))
    )
    assert high_52w_distance(sat_bar, cal, now).reason == "calendar_incomplete"

    # Unknown adjustment basis, missing history with warning, naive timestamp.
    assert high_52w_distance(replace(clean, adjustment_basis=None), cal, now).reason == (
        "unknown_adjustment_basis"
    )
    failed = replace(
        clean,
        status=ValueStatus.MISSING,
        points=(),
        warnings=(DataWarning("provider_failure", "Synthetic"),),
    )
    assert high_52w_distance(failed, cal, now).reason == "provider_failure"
    with pytest.raises(ValueError, match="timezone-aware"):
        high_52w_distance(clean, cal, datetime(2026, 10, 23, 18, 0))


# --- AC3 & AC4: three-view parity (Depot, Watchlist, Analyse) ----------------


def _run_three_views(
    cal,
    history: PriceHistory,
    *,
    now: datetime,
    live_quote_price: Decimal,
    intraday_high_multiplier: float = 1.0,
):
    """Run Depot, Watchlist and Analyse on the exact same listing, history and timestamp."""
    inst_id = "SYN-52W"
    identity = Instrument(
        InstrumentType.STOCK,
        instrument_id=inst_id,
        trading_venue="FRA",
        quote_unit=EUR,
    )
    listing = VerifiedListing(
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id=inst_id,
            trading_venue="FRA",
            quote_unit=EUR,
            provider_mapping=ProviderMapping("yfinance", "SYN52.F"),
        ),
        equity_form=EquityForm.SHARE,
    )

    class _Provider:
        def __init__(self):
            self.history_calls = 0

        def latest_quote(self, _instrument):
            prov = Provenance(
                ValuationSource.PROVIDER, now, observed_at=now, provider="yfinance"
            )
            return PriceObservation(
                Valuation(live_quote_price, ValueStatus.AVAILABLE, prov, EUR),
                BASIS,
            )

        def history(self, _instrument, _start, _end, *, minimum_points=2):
            self.history_calls += 1
            return history

    depot_provider = _Provider()
    pos = Position(
        name="Synthetik Aktie",
        quantity=Decimal("5"),
        instrument=identity,
        category="Synthetik",
        source_row=1,
        imported_at=now,
        valuation=Valuation(
            Decimal("96"), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, now), EUR
        ),
    )
    snap = PortfolioSnapshot(now, SnapshotStatus.COMPLETE, (pos,))
    depot_cache = QuoteCache(
        depot_provider,
        ttls=CacheTTLs(quotes_seconds=300, history_seconds=3600, holdings_seconds=300),
        clock=lambda: now,
    )
    depot_coord = PortfolioRefreshCoordinator(
        lambda _: snap,
        depot_cache,
        listings=(listing,),
        calendars={"FRA": cal},
        clock=lambda: now,
    )
    depot_bundle = depot_coord.load(refresh=True)
    depot_signals = depot_bundle.technical_signals[0]
    depot_row = build_comparison_table_rows(
        depot_bundle.valuation,
        depot_bundle.course_performances,
        technical_signals=depot_bundle.technical_signals,
    )[0]

    wl_provider = _Provider()
    wl_snap = parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        [["Synthetik Aktie", "96,00", "0,00", "0,00", "SYN52", "Aktie", "SYN52.F", "FRA", "EUR", "Synthetik"]],
        imported_at=now,
        number_locale=NumberLocale.GERMAN,
    ).snapshot
    wl_coord = WatchlistRefreshCoordinator(
        lambda _: wl_snap,
        calendars={"FRA": cal},
        provider_factory=lambda _listings: wl_provider,
        clock=lambda: now,
    )
    wl_bundle = wl_coord.load(refresh=True)
    wl_entry = wl_bundle.entries[0]
    wl_row = build_rows(wl_bundle.entries, "Heute")[0]

    analysis_bundle = _analysis_bundle_from_history(
        history,
        symbol="SYN52.F",
        exchange="FRA",
        retrieved_at=history.provenance.retrieved_at,
        intraday_high_multiplier=intraday_high_multiplier,
    )
    analysis_result = high_52w_from_bundle(analysis_bundle, sessions=cal, now=now)
    analysis_tile = key_figures(analysis_bundle, sessions=cal, now=now)[1]

    assert depot_provider.history_calls == 1
    assert wl_provider.history_calls == 1
    return depot_signals, depot_row, wl_entry, wl_row, analysis_result, analysis_tile


@pytest.mark.parametrize(
    ("scenario", "now", "overrides", "live_price", "expected_percent"),
    [
        (
            "closed_session",
            _berlin(2026, 10, 23, 22, 30),
            {date(2026, 5, 11): 100, date(2026, 10, 23): 96},
            Decimal("96"),
            Decimal("-4"),
        ),
        (
            "open_session_ignores_live_and_running_bar",
            _berlin(2026, 10, 23, 12, 0),
            {date(2026, 5, 11): 100, date(2026, 10, 22): 96, date(2026, 10, 23): 180},
            Decimal("190"),
            Decimal("-4"),
        ),
        (
            "high_on_exact_52w_boundary",
            _berlin(2026, 10, 23, 22, 30),
            {date(2025, 10, 24): 100, date(2026, 10, 23): 96},
            Decimal("96"),
            Decimal("-4"),
        ),
        (
            "high_one_day_before_boundary_excluded",
            _berlin(2026, 10, 23, 22, 30),
            {date(2025, 10, 23): 250, date(2026, 10, 23): 80},
            Decimal("80"),
            Decimal("0"),
        ),
    ],
)
def test_three_views_agree_on_same_listing_and_as_of_date(
    scenario, now, overrides, live_price, expected_percent
):
    """Depot, Watchlist and Analyse compute identical 52W distances across scenarios."""
    cal = venue_calendar("FRA", date(2026, 10, 23))
    assert cal is not None
    h = _history(
        cal,
        start=cal.first_day,
        end=date(2026, 10, 23),
        overrides=overrides,
        retrieved_at=now,
    )
    depot_signals, depot_row, wl_entry, wl_row, analysis_res, analysis_tile = _run_three_views(
        cal,
        h,
        now=now,
        live_quote_price=live_price,
        intraday_high_multiplier=1.5,  # Intraday High 50 % above Close must be ignored.
    )

    assert depot_signals.resolved_high_52w.percent == expected_percent, scenario
    assert wl_entry.high_52w.percent == expected_percent, scenario
    assert analysis_res.percent == expected_percent, scenario
    assert depot_row.to_display_dict()[TECH_HIGH_DISTANCE] == float(expected_percent)
    assert wl_row.to_display_dict()[TECH_HIGH_DISTANCE] == float(expected_percent)

    expected_analyse_value = "0,00 %" if expected_percent == 0 else "−4,00 %"
    assert analysis_tile.label == "Abstand zum Hoch"
    assert analysis_tile.value == expected_analyse_value
    assert "52 Kalenderwochen" in analysis_tile.help


def test_short_history_is_not_52w_in_any_view_and_preserves_147_trend_and_support():
    """210 trading days (< 52 calendar weeks) keep #147 trend/support but yield n. v. for 52W high."""
    cal = venue_calendar("FRA", date(2026, 10, 23))
    assert cal is not None
    sessions_up_to_as_of = sorted(d for d in cal.sessions if d <= date(2026, 10, 23))
    # 210 trading sessions (~10 months): enough for #147 (>= 200), too short for 52 calendar weeks.
    short_sessions = sessions_up_to_as_of[-210:]
    start_day = short_sessions[0]
    assert start_day > date(2026, 10, 23) - timedelta(weeks=52)
    now = _berlin(2026, 10, 23, 22, 30)

    # Rising closes -> uptrend & Fibonacci/52W-Low supports exist in #147, peak on day -20 (200),
    # then slight pullback to 192 (-4 % within the shorter span).
    overrides = {}
    for idx, day in enumerate(short_sessions):
        overrides[day] = Decimal("100") + Decimal("0.5") * idx
    overrides[short_sessions[-1]] = Decimal("192")
    # Peak is short_sessions[-2] = 100 + 0.5 * 208 = 204.0 -> make it clean 200.0
    overrides[short_sessions[-2]] = Decimal("200")
    for idx in range(len(short_sessions) - 20, len(short_sessions) - 2):
        overrides[short_sessions[idx]] = Decimal("195")

    h = _history(
        cal,
        start=start_day,
        end=date(2026, 10, 23),
        overrides=overrides,
        retrieved_at=now,
    )
    depot_signals, depot_row, wl_entry, wl_row, analysis_res, analysis_tile = _run_three_views(
        cal, h, now=now, live_quote_price=Decimal("192")
    )

    # #147 trend and support rules remain intact on 210 trading days.
    assert depot_signals.trend is not None
    assert depot_signals.sma200 is not None
    assert depot_signals.year_low is not None and depot_signals.year_high is not None
    support_methods = {c.method for zone in depot_signals.zones for c in zone.candidates}
    assert SupportMethod.FIBONACCI in support_methods
    assert SupportMethod.YEAR_LOW in support_methods

    # Unified 52-week display metric rejects the shorter history in Depot and Watchlist.
    assert depot_signals.resolved_high_52w.percent is None
    assert depot_signals.resolved_high_52w.reason == INSUFFICIENT_HISTORY
    assert depot_row.to_display_dict()[TECH_HIGH_DISTANCE] is None
    assert wl_entry.high_52w.percent is None
    assert wl_entry.high_52w.reason == INSUFFICIENT_HISTORY
    assert wl_row.to_display_dict()[TECH_HIGH_DISTANCE] is None
    assert f"Daten seit {start_day:%d.%m.%Y}" in " · ".join(depot_row.detail_lines())
    assert f"Daten seit {start_day:%d.%m.%Y}" in " · ".join(wl_row.detail_lines())

    # Analyse shows the actual period label and never claims "52 Wochen".
    assert analysis_res.percent is None
    assert analysis_res.reason == INSUFFICIENT_HISTORY
    assert analysis_tile.label == f"Abstand zum Hoch · seit {start_day:%d.%m.%Y}"
    assert analysis_tile.value == "−4,00 %"
    assert "52 Wochen" not in analysis_tile.help
    assert f"seit {start_day:%d.%m.%Y}" in analysis_tile.help


def test_open_session_preserves_147_live_price_for_trend_and_support():
    """During an open session #147 still uses the live quote while 52W distance uses last close."""
    cal = venue_calendar("FRA", date(2026, 10, 23))
    assert cal is not None
    during_friday = _berlin(2026, 10, 23, 12, 0)
    sessions = sorted(d for d in cal.sessions if d <= date(2026, 10, 22))
    overrides = {day: Decimal("100") + Decimal("0.2") * idx for idx, day in enumerate(sessions)}
    peak_day = sessions[-10]
    overrides[peak_day] = Decimal("200")
    overrides[date(2026, 10, 22)] = Decimal("192")  # -4 % below 200
    h = _history(
        cal,
        start=cal.first_day,
        end=date(2026, 10, 22),
        overrides=overrides,
        retrieved_at=during_friday,
    )
    depot_signals, *_ = _run_three_views(
        cal, h, now=during_friday, live_quote_price=Decimal("220")
    )
    # #147 uses the live quote (220) for current_price, trend and supports.
    assert depot_signals.current_price == Decimal("220")
    assert depot_signals.trend is Trend.UP
    assert depot_signals.next_support is not None
    # Unified 52-week distance strictly uses Thursday's completed close (192 vs 200 = -4 %).
    assert depot_signals.resolved_high_52w.percent == Decimal("-4")
    assert depot_signals.resolved_high_52w.as_of_date == date(2026, 10, 22)


def test_analyse_rejects_short_history_with_gap_and_timezone_mismatch():
    """A gapped short history or mismatched exchange timezone shows n. v. in Analyse."""
    cal = venue_calendar("FRA", date(2026, 10, 23))
    assert cal is not None
    now = _berlin(2026, 10, 23, 22, 30)
    short_sessions = sorted(d for d in cal.sessions if d <= date(2026, 10, 23))[-60:]
    h_gap = _history(
        cal,
        start=short_sessions[0],
        end=short_sessions[-1],
        skip={short_sessions[20]},
        retrieved_at=now,
    )
    bundle_gap = _analysis_bundle_from_history(h_gap, exchange="FRA", retrieved_at=now)
    tile_gap = key_figures(bundle_gap, sessions=cal, now=now)[1]
    assert tile_gap.value == NA
    assert tile_gap.chart is None
    assert "Lücke" in tile_gap.help

    h_full = _history(cal, start=cal.first_day, end=date(2026, 10, 23), retrieved_at=now)
    bundle_tz = _analysis_bundle_from_history(h_full, exchange="FRA", retrieved_at=now)
    bundle_tz["info"]["exchangeTimezoneName"] = NY
    tile_tz = key_figures(bundle_tz, sessions=cal, now=now)[1]
    assert tile_tz.value == NA
    assert "Börsenzeitzone" in tile_tz.help

    wrong_tz_history = replace(h_full, exchange_timezone=NY)
    depot_signals, _, wl_entry, _, _, _ = _run_three_views(
        cal, wrong_tz_history, now=now, live_quote_price=Decimal("80")
    )
    assert depot_signals.resolved_high_52w.reason == "exchange_timezone_mismatch"
    assert wl_entry.high_52w.reason == "exchange_timezone_mismatch"


def test_venue_calendar_matches_venue_calendars():
    """Single-venue calendar helper matches the full venue_calendars map."""
    ref = date(2026, 10, 31)
    all_cals = venue_calendars(ref)
    for venue in ("FRA", "GER", "NMS", "NYQ", "HKG"):
        assert venue_calendar(venue, ref) == all_cals[venue]
    assert venue_calendar("UNKNOWN", ref) is None


# --- AC3: sorting in Depot and Watchlist + Demo UI ---------------------------


def test_sorting_places_short_history_and_missing_values_last_in_depot_and_watchlist():
    """Both Depot and Watchlist sort 52W distance numerically with short/missing histories last."""
    t0 = datetime(2026, 10, 23, 18, 0, tzinfo=UTC)
    results = (
        ("AtHigh", High52wResult(Decimal("0"), as_of_date=date(2026, 10, 23), currency="EUR")),
        ("Down4", High52wResult(Decimal("-4"), as_of_date=date(2026, 10, 23), currency="EUR")),
        ("Down25", High52wResult(Decimal("-25.5"), as_of_date=date(2026, 10, 23), currency="EUR")),
        (
            "ShortHist",
            High52wResult(
                reason=INSUFFICIENT_HISTORY,
                as_of_date=date(2026, 10, 23),
                actual_start_date=date(2026, 4, 1),
                currency="EUR",
            ),
        ),
        ("NoMap", High52wResult(reason="unverified_instrument")),
    )

    # Depot sorting
    positions = tuple(
        Position(
            name=name,
            quantity=Decimal(1),
            instrument=Instrument(InstrumentType.STOCK, display_ticker=name.upper()),
            category="Test",
            source_row=idx,
            imported_at=t0,
            valuation=Valuation(
                Decimal(100), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, t0), EUR
            ),
        )
        for idx, (name, _) in enumerate(results, 1)
    )
    val = value_portfolio(PortfolioSnapshot(t0, SnapshotStatus.COMPLETE, positions), ())
    signals = tuple(TechnicalSignals(high_52w=res) for _, res in results)
    missing = (Performance(None),) * len(results)
    depot_rows = build_comparison_table_rows(
        val, dict.fromkeys(COURSE_PERIODS, missing), technical_signals=signals
    )
    shuffled_depot = [depot_rows[3], depot_rows[2], depot_rows[4], depot_rows[0], depot_rows[1]]
    assert [r.name for r in sort_table_rows(shuffled_depot, TECH_HIGH_DISTANCE, descending=True)] == [
        "AtHigh", "Down4", "Down25", "NoMap", "ShortHist",
    ]
    assert [r.name for r in sort_table_rows(shuffled_depot, TECH_HIGH_DISTANCE, descending=False)] == [
        "Down25", "Down4", "AtHigh", "NoMap", "ShortHist",
    ]
    assert depot_rows[3].to_display_dict()[TECH_HIGH_DISTANCE] is None

    # Watchlist sorting
    wl_items = parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        [
            [name, "100,00", "0", "0", name.upper(), "Aktie", f"{name}.F", "FRA", "EUR", "Test"]
            for name, _ in results
        ],
        imported_at=t0,
        number_locale=NumberLocale.GERMAN,
    ).snapshot.items
    wl_entries = tuple(
        WatchlistEntry(
            item,
            WatchlistEntryStatus.LIVE,
            "Anbieterdaten",
            tuple(WatchlistPeriodValue(p, Decimal("1"), WatchlistOrigin.PROVIDER) for p in PERIODS),
            Decimal("100"),
            EUR,
            WatchlistOrigin.PROVIDER,
            current_date=date(2026, 10, 23),
            market_open=False,
            retrieved_at=t0,
            high_52w=res,
        )
        if res.reason != "unverified_instrument"
        else sheet_entry(item)
        for item, (_, res) in zip(wl_items, results, strict=True)
    )
    wl_rows = build_rows(wl_entries, "Heute")
    shuffled_wl = [wl_rows[3], wl_rows[2], wl_rows[4], wl_rows[0], wl_rows[1]]
    assert [r.name for r in sort_rows(shuffled_wl, SORT_BY_HIGH_52W, descending=True)] == [
        "AtHigh", "Down4", "Down25", "NoMap", "ShortHist",
    ]
    assert [r.name for r in sort_rows(shuffled_wl, SORT_BY_HIGH_52W, descending=False)] == [
        "Down25", "Down4", "AtHigh", "NoMap", "ShortHist",
    ]
    assert wl_rows[3].to_display_dict()[TECH_HIGH_DISTANCE] is None
    assert format_high_52w(results[3][1], named=True) == (
        "Abstand 52W-Hoch: n. v. (zu kurze Kurshistorie, Daten seit 01.04.2026)"
    )


def test_demo_ui_shows_unified_52w_high_in_depot_watchlist_and_analyse(monkeypatch):
    """Demo renders sortable 52W high columns in Depot & Watchlist and unified tile in Analyse."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)

    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception

    # Depot
    depot_df = app.dataframe[0].value
    assert TECH_HIGH_DISTANCE in depot_df.columns
    assert depot_df[TECH_HIGH_DISTANCE].tolist() == [-3.23, -20.63]
    depot_display = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    )
    assert depot_display[TECH_HIGH_DISTANCE].tolist() == ["-3,23 %", "-20,63 %"]
    assert HIGH_52W_NOTE in [c.value for c in app.caption]
    app.selectbox(key=SORT_FIELD_KEY).set_value(TECH_HIGH_DISTANCE).run()
    assert not app.exception
    assert app.dataframe[0].value["Instrument"].tolist() == ["Demo-Aktie A", "Demo-Fonds B"]

    # Watchlist
    app.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    assert not app.exception
    wl_df = app.dataframe[0].value
    assert TECH_HIGH_DISTANCE in wl_df.columns
    assert HIGH_52W_NOTE in [c.value for c in app.caption]
    wl_display = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    ).set_index("Name")
    assert wl_display.loc["Demo-Aktie DE", TECH_HIGH_DISTANCE] == "0,00 %"
    assert wl_display.loc["Demo-ETF DE", TECH_HIGH_DISTANCE] == "-4,00 %"
    assert wl_display.loc["Demo-Aktie US", TECH_HIGH_DISTANCE] == "-12,50 %"
    assert wl_display.loc["Demo-Aktie NYSE", TECH_HIGH_DISTANCE] == NOT_AVAILABLE
    assert wl_display.loc["Demo-Krypto", TECH_HIGH_DISTANCE] == NOT_AVAILABLE
    assert wl_display.loc["Demo-ohne Kurs", TECH_HIGH_DISTANCE] == NOT_AVAILABLE
    assert any("Daten seit 02.03.2026" in m.value for m in app.markdown)

    app.selectbox(key=WATCHLIST_SORT_FIELD_KEY).set_value(SORT_BY_HIGH_52W).run()
    assert not app.exception
    assert app.dataframe[0].value["Name"].tolist() == [
        "Demo-Aktie DE",
        "Demo-ETF DE",
        "Demo-Aktie US",
        "Demo-Aktie NYSE",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    ]
    app.selectbox(key=WATCHLIST_SORT_ORDER_KEY).set_value("Aufsteigend").run()
    assert not app.exception
    assert app.dataframe[0].value["Name"].tolist() == [
        "Demo-Aktie US",
        "Demo-ETF DE",
        "Demo-Aktie DE",
        "Demo-Aktie NYSE",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    ]

    # Analyse
    app.radio(key=AREA_RADIO_KEY).set_value("Technik").run()
    assert not app.exception
    high_metric = next(m for m in app.metric if m.label == "Abstand zum Hoch")
    assert high_metric.value.endswith(" %")
    assert "52 Kalenderwochen" in high_metric.help


def test_analyse_rejects_stale_bundle_nan_boundary_and_missing_prices():
    """Analyse preserves bundle freshness, rejects NaN window closes, and handles missing frames."""
    cal = venue_calendar("FRA", date(2026, 10, 23))
    assert cal is not None
    during_friday = _berlin(2026, 10, 23, 12, 0)
    after_friday_close = _berlin(2026, 10, 23, 22, 30)

    # 1. Pre-close bundle evaluated after session close must report stale_history.
    stale_hist = _history(
        cal,
        start=cal.first_day,
        end=date(2026, 10, 23),
        overrides={date(2026, 10, 23): 500},
        retrieved_at=during_friday,
    )
    stale_bundle = _analysis_bundle_from_history(
        stale_hist, exchange="FRA", retrieved_at=during_friday
    )
    stale_res = high_52w_from_bundle(stale_bundle, sessions=cal, now=after_friday_close)
    assert stale_res.percent is None
    assert stale_res.reason == "stale_history"
    stale_tile = key_figures(stale_bundle, sessions=cal, now=after_friday_close)[1]
    assert stale_tile.value == NA
    assert "vor dem letzten Handelsschluss" in stale_tile.help

    # 2. NaN close on the first expected session of the 52-week window -> invalid_history (not short).
    window_start = date(2026, 10, 23) - timedelta(weeks=52)
    first_expected = min(day for day in cal.sessions if day >= window_start)
    nan_hist = _history(
        cal,
        start=first_expected,
        end=date(2026, 10, 23),
        overrides={date(2026, 5, 11): 100, date(2026, 10, 23): 96},
        retrieved_at=after_friday_close,
    )
    nan_bundle = _analysis_bundle_from_history(
        nan_hist,
        exchange="FRA",
        retrieved_at=after_friday_close,
        extra_rows={first_expected: float("nan")},
    )
    nan_res = high_52w_from_bundle(nan_bundle, sessions=cal, now=after_friday_close)
    assert nan_res.percent is None
    assert nan_res.reason == "invalid_history"
    nan_tile = key_figures(nan_bundle, sessions=cal, now=after_friday_close)[1]
    assert nan_tile.label == "Abstand zum Hoch"
    assert "seit" not in nan_tile.label
    assert nan_tile.value == NA
    assert "Tageskurse ungültig" in nan_tile.help

    # 3. Missing prices frame and info=None return history_unavailable without KeyError/AttributeError.
    failed_bundle = demo_bundle()
    failed_bundle["prices"] = {}
    failed_bundle["info"] = None
    failed_res = high_52w_from_bundle(failed_bundle, sessions=cal, now=after_friday_close)
    assert failed_res.percent is None
    assert failed_res.reason == "history_unavailable"
