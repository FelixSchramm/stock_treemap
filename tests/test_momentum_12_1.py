"""12-1 price momentum calculation, Depot/Watchlist parity, sorting and UI (#159)."""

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
from portfolio_dashboard.local_source import venue_calendars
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
    MomentumResult,
    TechnicalSignals,
    momentum_12_1,
)
from portfolio_dashboard.treemap import (
    MOMENTUM_12_1_COLUMN,
    MOMENTUM_12_1_NOTE,
    NOT_AVAILABLE,
    Performance,
    build_comparison_table_rows,
    format_momentum_12_1,
    sort_table_rows,
)
from portfolio_dashboard.ui import (
    AREA_RADIO_KEY,
    COURSE_PERIODS,
    PERIOD_RADIO_KEY,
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
    SORT_BY_MOMENTUM_12_1,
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
    end=date(2029, 12, 31),
    open_time=time(9, 0),
    close_time=time(17, 30),
    extra_sessions=(),
):
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    sessions = {d for d in days if d.weekday() < 5 and d not in holidays} | set(extra_sessions)
    return session_calendar(sessions, open_time, close_time, start, end)


def _history(
    cal,
    *,
    start=date(2024, 1, 1),
    end=date(2029, 12, 31),
    skip=(),
    overrides=None,
    basis=BASIS,
    split_on=None,
    tz=BERLIN,
    unit=EUR,
    retrieved_at=datetime(2029, 1, 1, tzinfo=UTC),
):
    overrides = overrides or {}
    points = tuple(
        HistoryPoint(
            day,
            Decimal(str(overrides.get(day, 100))),
            Decimal(2 if day == split_on else 0),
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
    return datetime(*args, tzinfo=ZoneInfo(BERLIN))


# --- AC1: formula and skipped-month invariance --------------------------------


def test_momentum_12_1_returns_plus_20_percent_and_ignores_skipped_month():
    """100 on the first reference date to 120 on the second gives +20 % regardless of the latest month."""
    cal = _calendar()
    # Friday 2026-10-23 after close -> as-of 2026-10-23; targets 2025-10-23 and 2026-09-23.
    base_overrides = {date(2025, 10, 23): 100, date(2026, 9, 23): 120}
    now_after_close = _berlin(2026, 10, 23, 18, 0)
    result = momentum_12_1(_history(cal, overrides=base_overrides), cal, now_after_close)
    assert result.percent == Decimal("20")
    assert result.reason is None
    assert (result.as_of_date, result.start_date, result.end_date) == (
        date(2026, 10, 23),
        date(2025, 10, 23),
        date(2026, 9, 23),
    )

    # Wild price swings throughout the skipped month (2026-09-24..2026-10-23) and intraday bar
    # on the next trading day do not alter the value for the same as-of date.
    disturbed = dict(base_overrides)
    for day in cal.sessions:
        if date(2026, 9, 23) < day <= date(2026, 10, 26):
            disturbed[day] = 999 if day.day % 2 == 0 else 1
    same_as_of_during_next_session = _berlin(2026, 10, 26, 11, 0)
    assert momentum_12_1(_history(cal, overrides=disturbed), cal, now_after_close) == result
    assert (
        momentum_12_1(_history(cal, overrides=disturbed), cal, same_as_of_during_next_session)
        == result
    )


# --- AC3: weekend/holiday, month-end, short history, missing reference, split basis ---


def test_momentum_12_1_weekend_and_holiday_targets_fall_back_to_prior_session():
    """Weekend and exchange holidays fall back to the preceding session without counting as gaps."""
    # As-of 2026-10-19 (Monday) -> 1m target 2026-09-19 (Saturday), 12m target 2025-10-19 (Sunday).
    # Also mark Friday 2026-09-18 and Thursday 2026-09-17 as holidays (> MAX_MISSING_SESSIONS closed days).
    # And mark Friday 2025-10-17 as a holiday.
    holidays = {date(2026, 9, 18), date(2026, 9, 17), date(2025, 10, 17)}
    cal = _calendar(holidays=holidays)
    h = _history(cal, overrides={date(2025, 10, 16): 80, date(2026, 9, 16): 100})
    result = momentum_12_1(h, cal, _berlin(2026, 10, 19, 18, 0))
    assert result.percent == Decimal("25")
    assert result.start_target == date(2025, 10, 19)
    assert result.start_date == date(2025, 10, 16)
    assert result.end_target == date(2026, 9, 19)
    assert result.end_date == date(2026, 9, 16)


@pytest.mark.parametrize(
    ("as_of", "start_target", "start_ref", "end_target", "end_ref", "extra"),
    [
        # March 31 (non-leap) -> Feb 28 (Saturday) falls back to Fri Feb 27.
        (date(2026, 3, 31), date(2025, 3, 31), date(2025, 3, 31), date(2026, 2, 28), date(2026, 2, 27), ()),
        # March 31 (leap) -> Feb 29 (Tuesday).
        (date(2028, 3, 31), date(2027, 3, 31), date(2027, 3, 31), date(2028, 2, 29), date(2028, 2, 29), ()),
        # Leap day Feb 29 -> 12m Feb 28 (Sunday -> Fri Feb 26), 1m Jan 29 (Saturday -> Fri Jan 28).
        (date(2028, 2, 29), date(2027, 2, 28), date(2027, 2, 26), date(2028, 1, 29), date(2028, 1, 28), ()),
        # May 31 -> April 30 clamp.
        (date(2026, 5, 31), date(2025, 5, 31), date(2025, 5, 30), date(2026, 4, 30), date(2026, 4, 30), (date(2026, 5, 31),)),
        # January 30 -> crosses year boundary to December 30.
        (date(2026, 1, 30), date(2025, 1, 30), date(2025, 1, 30), date(2025, 12, 30), date(2025, 12, 30), ()),
    ],
)
def test_momentum_12_1_month_end_and_leap_day_clamping(
    as_of, start_target, start_ref, end_target, end_ref, extra
):
    """Month-end and leap-day targets clamp identically to price_periods."""
    cal = _calendar(extra_sessions=extra)
    h = _history(cal, overrides={start_ref: 100, end_ref: 110})
    now = datetime.combine(as_of, time(18, 0), tzinfo=ZoneInfo(BERLIN))
    result = momentum_12_1(h, cal, now)
    assert result.percent == Decimal("10")
    assert result.as_of_date == as_of
    assert (result.start_target, result.start_date) == (start_target, start_ref)
    assert (result.end_target, result.end_date) == (end_target, end_ref)


def test_momentum_12_1_short_history_and_gap_rules():
    """Short history, bridged small gaps, excessive gaps, and invalid closes behave deterministically."""
    cal = _calendar()
    now = _berlin(2026, 10, 23, 18, 0)

    # Short history: begins after the 12-month target (IPO 6 months ago).
    short = _history(cal, start=date(2026, 4, 1))
    res_short = momentum_12_1(short, cal, now)
    assert res_short.percent is None and res_short.reason == "insufficient_history"

    # Two missing expected sessions at a reference date are still bridged (MAX_MISSING_SESSIONS = 2).
    bridged = _history(
        cal,
        skip={date(2025, 10, 23), date(2025, 10, 22), date(2026, 9, 23), date(2026, 9, 22)},
        overrides={date(2025, 10, 21): 100, date(2026, 9, 21): 90},
    )
    res_bridged = momentum_12_1(bridged, cal, now)
    assert res_bridged.percent == Decimal("-10")
    assert (res_bridged.start_date, res_bridged.end_date) == (date(2025, 10, 21), date(2026, 9, 21))

    # Three missing expected sessions at the 12m target -> unexpected_gap.
    gap_start = _history(cal, skip={date(2025, 10, 23), date(2025, 10, 22), date(2025, 10, 21)})
    assert momentum_12_1(gap_start, cal, now).reason == "unexpected_gap"

    # Three missing expected sessions at the 1m target -> unexpected_gap.
    gap_end = _history(cal, skip={date(2026, 9, 23), date(2026, 9, 22), date(2026, 9, 21)})
    assert momentum_12_1(gap_end, cal, now).reason == "unexpected_gap"

    # Zero denominator -> zero_reference; zero/negative/non-finite numerator -> invalid_history.
    assert momentum_12_1(_history(cal, overrides={date(2025, 10, 23): 0}), cal, now).reason == "zero_reference"
    for bad in ("0", "-5", "NaN", "Infinity"):
        assert (
            momentum_12_1(_history(cal, overrides={date(2026, 9, 23): bad}), cal, now).reason
            == "invalid_history"
        )
    for bad in ("-5", "NaN", "Infinity"):
        assert (
            momentum_12_1(_history(cal, overrides={date(2025, 10, 23): bad}), cal, now).reason
            == "invalid_history"
        )

    # Duplicate session date in history -> invalid_history.
    base = _history(cal)
    dup = replace(base, points=(*base.points, base.points[0]))
    assert momentum_12_1(dup, cal, now).reason == "invalid_history"

    # Calendar too short or unexpected newer bar -> calendar_incomplete.
    short_cal = _calendar(start=date(2026, 1, 1))
    assert momentum_12_1(_history(short_cal), short_cal, now).reason == "calendar_incomplete"
    ended_cal = _calendar(end=date(2026, 9, 30))
    assert momentum_12_1(base, ended_cal, now).reason == "calendar_incomplete"
    holiday_cal = _calendar(holidays={date(2026, 10, 23)})
    assert momentum_12_1(base, holiday_cal, now).reason == "calendar_incomplete"

    # History fetched before the 1-month reference session closed -> stale_history.
    stale = _history(cal, retrieved_at=_berlin(2026, 9, 23, 12, 0).astimezone(UTC))
    assert momentum_12_1(stale, cal, now).reason == "stale_history"
    # Even when the unclosed session bar is absent, do not bridge back or report unexpected_gap.
    stale_unbridged = _history(
        cal,
        end=date(2026, 9, 22),
        retrieved_at=_berlin(2026, 9, 23, 12, 0).astimezone(UTC),
    )
    stale_unbridged_res = momentum_12_1(stale_unbridged, cal, now)
    assert stale_unbridged_res.percent is None
    assert stale_unbridged_res.reason == "stale_history"
    stale_older = _history(
        cal,
        end=date(2026, 9, 18),
        retrieved_at=_berlin(2026, 9, 18, 18, 0).astimezone(UTC),
    )
    stale_older_res = momentum_12_1(stale_older, cal, now)
    assert stale_older_res.percent is None
    assert stale_older_res.reason == "stale_history"

    # Unavailable history carries its first warning code if present.
    missing = PriceHistory(ValueStatus.MISSING, base.provenance)
    assert momentum_12_1(missing, cal, now).reason == "history_unavailable"
    warned = replace(missing, warnings=(DataWarning("provider_failure", "Synthetic"),))
    assert momentum_12_1(warned, cal, now).reason == "provider_failure"

    # Naive now is rejected.
    with pytest.raises(ValueError, match="timezone-aware"):
        momentum_12_1(base, cal, datetime(2026, 10, 23, 18, 0))


def test_momentum_12_1_split_basis_and_trading_currency():
    """Split-adjusted closes are never double-adjusted; unknown basis is rejected; no FX applied."""
    cal = _calendar()
    now = _berlin(2026, 10, 23, 18, 0)
    pence = QuoteUnit("GBP", Decimal("0.01"))
    # Split event between the two reference dates; closes are already split-adjusted.
    split_history = _history(
        cal,
        split_on=date(2026, 4, 15),
        overrides={date(2025, 10, 23): 100, date(2026, 9, 23): 100},
        unit=pence,
    )
    res = momentum_12_1(split_history, cal, now)
    assert res.percent == Decimal("0")
    assert res.currency == "GBP"

    # Unknown adjustment basis is rejected.
    unknown = _history(cal, basis=None)
    assert momentum_12_1(unknown, cal, now).reason == "unknown_adjustment_basis"


# --- AC3: Depot and Watchlist parity for the same listing and as-of date ------


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 10, 23, 10, 0, tzinfo=UTC),  # running German session (12:00 CEST)
        datetime(2026, 10, 23, 17, 0, tzinfo=UTC),  # closed German session (19:00 CEST)
    ],
)
def test_depot_and_watchlist_match_for_same_listing_and_as_of_date(now):
    """Depot and Watchlist compute identical 12-1 momentum for the same listing without extra history calls."""
    calendars = venue_calendars(now.date())
    cal = calendars["GER"]
    prov = Provenance(ValuationSource.PROVIDER, now, observed_at=now, provider="yfinance")
    # Put 100 at 12m target and 120 at 1m target for both as-of dates (2026-10-22 and 2026-10-23).
    overrides = {
        date(2025, 10, 22): 100,
        date(2026, 9, 22): 120,
        date(2025, 10, 23): 100,
        date(2026, 9, 23): 125,
        date(2026, 10, 23): 1,  # intraday bar should never affect momentum
    }
    shared_history = _history(cal, start=cal.first_day, end=now.date(), overrides=overrides, retrieved_at=now)
    quote_obs = PriceObservation(
        Valuation(Decimal("135"), ValueStatus.AVAILABLE, prov, EUR), BASIS
    )

    class _Provider:
        def __init__(self):
            self.history_calls = 0

        def latest_quote(self, instrument):
            return quote_obs

        def history(self, instrument, start, end, *, minimum_points=2):
            self.history_calls += 1
            return shared_history

    # Depot refresh
    depot_provider = _Provider()
    identity = Instrument(
        InstrumentType.STOCK, instrument_id="SYN-PARITY", trading_venue="GER", quote_unit=EUR
    )
    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-PARITY",
            trading_venue="GER",
            quote_unit=EUR,
            provider_mapping=ProviderMapping("yfinance", "SYNP.DE"),
        ),
        EquityForm.SHARE,
    )
    snapshot = PortfolioSnapshot(
        now,
        SnapshotStatus.COMPLETE,
        (
            Position(
                name="Parität AG",
                quantity=Decimal(5),
                instrument=identity,
                category="Demo",
                source_row=1,
                imported_at=now,
                valuation=Valuation(
                    Decimal("100"), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, now), EUR
                ),
            ),
        ),
    )
    depot_coord = PortfolioRefreshCoordinator(
        lambda _: snapshot,
        QuoteCache(depot_provider, CacheTTLs(), clock=lambda: now),
        listings=(listing,),
        calendars=calendars,
        clock=lambda: now,
    )
    depot_bundle = depot_coord.load(refresh=True)

    # Watchlist refresh
    wl_provider = _Provider()
    wl_snapshot = parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        [["Parität AG", "100,00", "1,0", "1,0", "PAR", "Aktie", "SYNP.DE", "GER", "EUR", "Demo"]],
        imported_at=now,
        number_locale=NumberLocale.GERMAN,
    ).snapshot
    wl_coord = WatchlistRefreshCoordinator(
        lambda _: wl_snapshot,
        calendars=calendars,
        provider_factory=lambda _: wl_provider,
        clock=lambda: now,
    )
    wl_bundle = wl_coord.load(refresh=True)

    depot_momentum = depot_bundle.technical_signals[0].momentum_12_1
    wl_momentum = wl_bundle.entries[0].momentum_12_1
    assert depot_momentum == wl_momentum
    assert depot_momentum.percent == (Decimal("20") if now.hour == 10 else Decimal("25"))
    assert depot_provider.history_calls == 1
    assert wl_provider.history_calls == 1

    # Both table display dicts and detail lines agree.
    depot_row = build_comparison_table_rows(
        depot_bundle.valuation,
        depot_bundle.course_performances,
        returns=depot_bundle.returns,
        technical_signals=depot_bundle.technical_signals,
    )[0]
    wl_row = build_rows(wl_bundle.entries, "Heute")[0]
    assert depot_row.to_display_dict()[MOMENTUM_12_1_COLUMN] == wl_row.to_display_dict()[MOMENTUM_12_1_COLUMN]
    expected_detail = format_momentum_12_1(depot_momentum, named=True)
    assert expected_detail in depot_row.detail_lines()
    assert expected_detail in wl_row.detail_lines()


def test_depot_and_watchlist_reject_conflicting_timezone_for_momentum():
    """Both tabs reject a history whose exchange timezone contradicts the venue."""
    now = datetime(2026, 10, 23, 17, 0, tzinfo=UTC)
    calendars = venue_calendars(now.date())
    cal = calendars["GER"]
    prov = Provenance(ValuationSource.PROVIDER, now, observed_at=now, provider="yfinance")
    bad_history = _history(cal, start=cal.first_day, end=now.date(), tz=NY, retrieved_at=now)
    quote_obs = PriceObservation(
        Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, EUR), BASIS
    )

    class _Provider:
        def latest_quote(self, instrument):
            return quote_obs

        def history(self, instrument, start, end, *, minimum_points=2):
            return bad_history

    identity = Instrument(
        InstrumentType.STOCK, instrument_id="SYN-TZ", trading_venue="GER", quote_unit=EUR
    )
    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-TZ",
            trading_venue="GER",
            quote_unit=EUR,
            provider_mapping=ProviderMapping("yfinance", "SYNTZ.DE"),
        ),
        EquityForm.SHARE,
    )
    snapshot = PortfolioSnapshot(
        now,
        SnapshotStatus.COMPLETE,
        (
            Position(
                name="Zeitzone AG",
                quantity=Decimal(2),
                instrument=identity,
                category="Demo",
                source_row=1,
                imported_at=now,
                valuation=Valuation(
                    Decimal("100"), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, now), EUR
                ),
            ),
        ),
    )
    depot_bundle = PortfolioRefreshCoordinator(
        lambda _: snapshot,
        QuoteCache(_Provider(), CacheTTLs(), clock=lambda: now),
        listings=(listing,),
        calendars=calendars,
        clock=lambda: now,
    ).load(refresh=True)

    wl_snapshot = parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        [["Zeitzone AG", "100,00", "1,0", "1,0", "TZ", "Aktie", "SYNTZ.DE", "GER", "EUR", "Demo"]],
        imported_at=now,
        number_locale=NumberLocale.GERMAN,
    ).snapshot
    wl_bundle = WatchlistRefreshCoordinator(
        lambda _: wl_snapshot,
        calendars=calendars,
        provider_factory=lambda _: _Provider(),
        clock=lambda: now,
    ).load(refresh=True)

    assert depot_bundle.technical_signals[0].momentum_12_1 == MomentumResult(
        reason="exchange_timezone_mismatch"
    )
    assert wl_bundle.entries[0].momentum_12_1 == MomentumResult(
        reason="exchange_timezone_mismatch"
    )


# --- AC2: numeric sorting (positive, zero, negative, missing last) & methodology ---


def test_depot_and_watchlist_sort_momentum_numerically_with_missing_last():
    """Positive, zero and negative values sort numerically (not lexically); missing values stay last."""
    t0 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    cases = [
        ("PlusGross", Decimal("20.00")),
        ("PlusKlein", Decimal("2.50")),
        ("NullWert", Decimal("0.00")),
        ("MinusKlein", Decimal("-2.00")),
        ("MinusGross", Decimal("-15.00")),
        ("Fehlend", None),
    ]

    # Depot table rows
    positions = tuple(
        Position(
            name=name,
            quantity=Decimal(1),
            instrument=Instrument(InstrumentType.STOCK, display_ticker=name[:4].upper()),
            category="Demo",
            source_row=idx,
            imported_at=t0,
            valuation=Valuation(
                Decimal("100"), ValueStatus.AVAILABLE, Provenance(ValuationSource.SHEET, t0), EUR
            ),
        )
        for idx, (name, _) in enumerate(cases, start=1)
    )
    valuation = value_portfolio(PortfolioSnapshot(t0, SnapshotStatus.COMPLETE, positions), ())
    signals = tuple(
        TechnicalSignals(
            momentum_12_1=(
                MomentumResult(
                    val,
                    as_of_date=date(2026, 10, 22),
                    start_date=date(2025, 10, 22),
                    end_date=date(2026, 9, 22),
                    currency="EUR",
                )
                if val is not None
                else MomentumResult(reason="insufficient_history")
            )
        )
        for _, val in cases
    )
    missing_perf = (Performance(None),) * len(cases)
    depot_rows = build_comparison_table_rows(
        valuation, dict.fromkeys(COURSE_PERIODS, missing_perf), technical_signals=signals
    )
    # Shuffle input order before sorting
    shuffled_depot = (depot_rows[5], depot_rows[3], depot_rows[1], depot_rows[4], depot_rows[0], depot_rows[2])
    assert [r.name for r in sort_table_rows(shuffled_depot, MOMENTUM_12_1_COLUMN, descending=True)] == [
        "PlusGross", "PlusKlein", "NullWert", "MinusKlein", "MinusGross", "Fehlend",
    ]
    assert [r.name for r in sort_table_rows(shuffled_depot, MOMENTUM_12_1_COLUMN, descending=False)] == [
        "MinusGross", "MinusKlein", "NullWert", "PlusKlein", "PlusGross", "Fehlend",
    ]
    assert [r.to_display_dict()[MOMENTUM_12_1_COLUMN] for r in depot_rows] == [
        20.0, 2.5, 0.0, -2.0, -15.0, None,
    ]
    assert "Referenzdaten: 22.10.2025 bis 22.09.2026" in " · ".join(depot_rows[0].detail_lines())
    assert "jüngster Monat ausgeklammert" in " · ".join(depot_rows[0].detail_lines())
    assert f"{MOMENTUM_12_1_COLUMN}: {NOT_AVAILABLE} (zu kurze Kurshistorie)" in depot_rows[5].detail_lines()

    # Watchlist rows
    wl_items = parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        [
            [name, "100,00", "1,0", "1,0", name[:4].upper(), "Aktie", f"{name[:4]}.DE", "GER", "EUR", "Demo"]
            for name, _ in cases
        ],
        imported_at=t0,
        number_locale=NumberLocale.GERMAN,
    ).snapshot.items
    wl_entries = []
    for item, (_, val) in zip(wl_items, cases, strict=True):
        if val is None:
            wl_entries.append(sheet_entry(item, "insufficient_history"))
        else:
            wl_entries.append(
                WatchlistEntry(
                    item,
                    WatchlistEntryStatus.LIVE,
                    "Anbieterdaten",
                    tuple(WatchlistPeriodValue(p, Decimal("1"), WatchlistOrigin.PROVIDER) for p in PERIODS),
                    Decimal("100"),
                    EUR,
                    WatchlistOrigin.PROVIDER,
                    current_date=date(2026, 10, 22),
                    retrieved_at=t0,
                    momentum_12_1=MomentumResult(
                        val,
                        as_of_date=date(2026, 10, 22),
                        start_date=date(2025, 10, 22),
                        end_date=date(2026, 9, 22),
                        currency="EUR",
                    ),
                )
            )
    wl_rows = build_rows(wl_entries, "Heute")
    shuffled_wl = (wl_rows[5], wl_rows[3], wl_rows[1], wl_rows[4], wl_rows[0], wl_rows[2])
    assert [r.name for r in sort_rows(shuffled_wl, SORT_BY_MOMENTUM_12_1, descending=True)] == [
        "PlusGross", "PlusKlein", "NullWert", "MinusKlein", "MinusGross", "Fehlend",
    ]
    assert [r.name for r in sort_rows(shuffled_wl, SORT_BY_MOMENTUM_12_1, descending=False)] == [
        "MinusGross", "MinusKlein", "NullWert", "PlusKlein", "PlusGross", "Fehlend",
    ]
    assert [r.to_display_dict()[MOMENTUM_12_1_COLUMN] for r in wl_rows] == [
        20.0, 2.5, 0.0, -2.0, -15.0, None,
    ]
    assert "Referenzdaten: 22.10.2025 bis 22.09.2026" in " · ".join(wl_rows[0].detail_lines())
    assert f"{MOMENTUM_12_1_COLUMN}: {NOT_AVAILABLE} (zu kurze Kurshistorie)" in wl_rows[5].detail_lines()


def test_demo_depot_and_watchlist_render_momentum_sorting_and_methodology(monkeypatch):
    """Both Demo tables render formatted numeric 12-1 momentum, sort numerically, and show methodology."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception

    # Depot tab
    depot_df = app.dataframe[0].value
    assert MOMENTUM_12_1_COLUMN in depot_df.columns
    assert depot_df[MOMENTUM_12_1_COLUMN].tolist() == [11.4, -4.25]
    depot_display = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    )
    assert depot_display[MOMENTUM_12_1_COLUMN].tolist() == ["+11,40 %", "-4,25 %"]
    captions = [c.value for c in app.caption]
    assert MOMENTUM_12_1_NOTE in captions
    assert "splitbereinigter Tagesschlusskurse in Handelswährung" in MOMENTUM_12_1_NOTE
    assert "Referenzdaten" in MOMENTUM_12_1_NOTE
    assert "jüngste Monat bleibt ausgeklammert" in MOMENTUM_12_1_NOTE

    # Depot sorting by 12-1 momentum and invariance across period switches
    app.selectbox(key=SORT_FIELD_KEY).set_value(MOMENTUM_12_1_COLUMN).run()
    assert app.dataframe[0].value["Instrument"].tolist() == ["Demo-Aktie A", "Demo-Fonds B"]
    app.segmented_control(key=PERIOD_RADIO_KEY).set_value("Jahr").run()
    assert app.dataframe[0].value[MOMENTUM_12_1_COLUMN].tolist() == [11.4, -4.25]

    # Watchlist tab
    app.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    assert not app.exception
    wl_df = app.dataframe[0].value
    assert MOMENTUM_12_1_COLUMN in wl_df.columns
    assert MOMENTUM_12_1_NOTE in [c.value for c in app.caption]
    wl_display = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    ).set_index("Name")
    assert wl_display.loc["Demo-Aktie US", MOMENTUM_12_1_COLUMN] == "+24,60 %"
    assert wl_display.loc["Demo-Aktie DE", MOMENTUM_12_1_COLUMN] == "+8,50 %"
    assert wl_display.loc["Demo-ETF DE", MOMENTUM_12_1_COLUMN] == "0,00 %"
    assert wl_display.loc["Demo-Aktie NYSE", MOMENTUM_12_1_COLUMN] == "-6,15 %"
    assert wl_display.loc["Demo-Krypto", MOMENTUM_12_1_COLUMN] == NOT_AVAILABLE
    assert wl_display.loc["Demo-ohne Kurs", MOMENTUM_12_1_COLUMN] == NOT_AVAILABLE

    # Watchlist numeric sorting descending & ascending, missing values always last
    app.selectbox(key=WATCHLIST_SORT_FIELD_KEY).set_value(SORT_BY_MOMENTUM_12_1).run()
    assert app.dataframe[0].value["Name"].tolist() == [
        "Demo-Aktie US",
        "Demo-Aktie DE",
        "Demo-ETF DE",
        "Demo-Aktie NYSE",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    ]
    app.selectbox(key=WATCHLIST_SORT_ORDER_KEY).set_value("Aufsteigend").run()
    assert app.dataframe[0].value["Name"].tolist() == [
        "Demo-Aktie NYSE",
        "Demo-ETF DE",
        "Demo-Aktie DE",
        "Demo-Aktie US",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    ]
