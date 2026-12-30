"""Unit and disposable-SQLite tests for stored daily close completion (#529)."""

from contextlib import closing
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from portfolio_dashboard.backend import live_data, store
from portfolio_dashboard.local_source import venue_calendars
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
    PriceObservation,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import PricePeriod, price_period_returns

BERLIN = ZoneInfo("Europe/Berlin")
OCT_26 = date(2026, 10, 26)
OCT_27 = date(2026, 10, 27)
OCT_28 = date(2026, 10, 28)
SUNDAY = date(2026, 10, 25)
OLD_15 = date(2026, 10, 13)  # 15 days before Oct 28
OLD_14 = date(2026, 10, 14)  # exactly 14 days before Oct 28
MORNING = datetime(2026, 10, 28, 9, 40, tzinfo=BERLIN)
EVENING = datetime(2026, 10, 27, 23, 15, tzinfo=BERLIN)
EUR = QuoteUnit("EUR", Decimal(1))
USD = QuoteUnit("USD", Decimal(1))
CALENDARS = venue_calendars(OCT_28)
GER_CALENDAR = CALENDARS["GER"]


def _instrument(symbol="SYN.DE", venue="GER", unit=EUR):
    """Build one synthetic verified listing instrument."""
    return Instrument(
        InstrumentType.STOCK,
        instrument_id=f"synthetic-{venue}-{symbol}",
        trading_venue=venue,
        quote_unit=unit,
        provider_mapping=ProviderMapping("yfinance", symbol),
    )


def _key(instrument):
    """Return the ``ListingKey`` matching ``instrument``."""
    return (instrument.trading_venue, instrument.provider_mapping.symbol, instrument.quote_unit)


def _history(
    points,
    *,
    retrieved_at=MORNING,
    timezone="Europe/Berlin",
    unit=EUR,
    status=ValueStatus.AVAILABLE,
    adjustment=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
):
    """Build a synthetic ``PriceHistory`` with explicit metadata."""
    provenance = Provenance(ValuationSource.PROVIDER, retrieved_at, None, "yfinance")
    return PriceHistory(
        status,
        provenance,
        unit,
        timezone,
        adjustment,
        tuple(HistoryPoint(day, Decimal(str(close)), Decimal(0)) for day, close in points),
    )


def _quote(price, *, observed_at=MORNING, unit=EUR):
    """Build a synthetic live quote observation."""
    provenance = Provenance(ValuationSource.PROVIDER, observed_at, observed_at, "yfinance")
    return PriceObservation(
        Valuation(Decimal(str(price)), ValueStatus.AVAILABLE, provenance, unit),
        AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
    )


def test_ac1_dropped_close_is_restored_and_today_becomes_two_percent():
    """#529 AC1: restore Oct 27 close of 102 so Heute is 2 % instead of missing_reference_close."""
    instrument = _instrument()
    stored = {_key(instrument): {OCT_26: Decimal("100"), OCT_27: Decimal("102")}}
    fresh = _history([(OCT_26, "100")], retrieved_at=MORNING)
    quote = _quote("104.04", observed_at=MORNING)

    assert price_period_returns(fresh, quote, GER_CALENDAR, MORNING)[PricePeriod.TODAY].reason == (
        "missing_reference_close"
    )

    completed = live_data.complete_history(instrument, fresh, stored, GER_CALENDAR)

    assert completed.points == (
        HistoryPoint(OCT_26, Decimal("100"), Decimal(0)),
        HistoryPoint(OCT_27, Decimal("102"), Decimal(0)),
    )
    assert [warning.code for warning in completed.warnings] == [live_data.STORED_CLOSE_USED]
    today = price_period_returns(completed, quote, GER_CALENDAR, MORNING)[PricePeriod.TODAY]
    assert today.percent == Decimal("2")
    assert today.reference_date == OCT_27
    assert today.reason is None


def test_ac1_restored_point_is_inserted_in_chronological_order():
    """Completed history keeps ``points`` sorted by session date."""
    instrument = _instrument()
    stored = {_key(instrument): {OCT_26: Decimal("100"), OCT_27: Decimal("102")}}
    later = datetime(2026, 10, 28, 18, 0, tzinfo=BERLIN)
    fresh = _history([(OCT_26, "100"), (OCT_28, "104")], retrieved_at=later)

    completed = live_data.complete_history(instrument, fresh, stored, GER_CALENDAR)

    assert [point.session_date for point in completed.points] == [OCT_26, OCT_27, OCT_28]
    assert completed.points[1] == HistoryPoint(OCT_27, Decimal("102"), Decimal(0))


@pytest.mark.parametrize(
    ("fresh_points", "expected_added"),
    [
        ([(OCT_26, "100.4")], True),
        ([(OCT_26, "101")], False),
        ([(OCT_26, "50")], False),
        ([(OCT_28, "104")], False),
    ],
)
def test_ac2_overlap_tolerance_decides_whether_close_is_added(fresh_points, expected_added):
    """#529 AC2: latest earlier common day must agree within 0.5 %."""
    instrument = _instrument()
    stored = {_key(instrument): {OCT_26: Decimal("100"), OCT_27: Decimal("102")}}
    fresh = _history(fresh_points, retrieved_at=MORNING)

    completed = live_data.complete_history(instrument, fresh, stored, GER_CALENDAR)

    if expected_added:
        assert OCT_27 in {point.session_date for point in completed.points}
        assert [warning.code for warning in completed.warnings] == [live_data.STORED_CLOSE_USED]
    else:
        assert completed is fresh
        assert completed.warnings == ()


def test_ac2_latest_earlier_common_day_rejects_post_split_mismatch():
    """An earlier matching day cannot override a mismatch on the latest earlier common day."""
    instrument = _instrument()
    oct_23 = date(2026, 10, 23)
    stored = {
        _key(instrument): {
            oct_23: Decimal("100"),
            OCT_26: Decimal("100"),
            OCT_27: Decimal("102"),
        }
    }
    fresh = _history([(oct_23, "100"), (OCT_26, "50")], retrieved_at=MORNING)

    completed = live_data.complete_history(instrument, fresh, stored, GER_CALENDAR)

    assert completed is fresh


@pytest.mark.parametrize("bad_ref", [Decimal("0"), Decimal("NaN"), Decimal("-100")])
def test_ac2_invalid_reference_close_prevents_adding(bad_ref):
    """An invalid close on the latest earlier common day rejects the stored close."""
    instrument = _instrument()
    stored = {_key(instrument): {OCT_26: bad_ref, OCT_27: Decimal("102")}}
    fresh = _history([(OCT_26, "100")], retrieved_at=MORNING)

    assert live_data.complete_history(instrument, fresh, stored, GER_CALENDAR) is fresh


@pytest.mark.parametrize(
    ("stored_days", "history_kwargs", "instrument_kwargs", "calendar"),
    [
        # Session still running at retrieval time (Oct 27 closes at 17:30 CET).
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": datetime(2026, 10, 27, 17, 0, tzinfo=BERLIN)},
            {},
            GER_CALENDAR,
        ),
        # Non-session day (Sunday).
        (
            {date(2026, 10, 23): Decimal("100"), SUNDAY: Decimal("101")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        # Wrong exchange timezone for listing venue.
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": MORNING, "timezone": "America/New_York"},
            {},
            GER_CALENDAR,
        ),
        # Wrong unit in history.
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": MORNING, "unit": USD},
            {},
            GER_CALENDAR,
        ),
        # Unusable history statuses and adjustment basis.
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": MORNING, "status": ValueStatus.MISSING},
            {},
            GER_CALENDAR,
        ),
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": MORNING, "adjustment": None},
            {},
            GER_CALENDAR,
        ),
        # Unusable stored closes for the missing day.
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("0")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("NaN")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("sNaN")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("Infinity")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("-5")},
            {"retrieved_at": MORNING},
            {},
            GER_CALENDAR,
        ),
        # Missing calendar.
        (
            {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
            {"retrieved_at": MORNING},
            {},
            None,
        ),
    ],
)
def test_ac3_nothing_else_is_added(stored_days, history_kwargs, instrument_kwargs, calendar):
    """#529 AC3: invalid sessions, metadata, histories or stored values leave history unchanged."""
    instrument = _instrument(**instrument_kwargs)
    stored = {_key(instrument): stored_days}
    points = [(date(2026, 10, 23), "100")] if SUNDAY in stored_days else [(OCT_26, "100")]
    if history_kwargs.get("status") is ValueStatus.MISSING:
        points = []
    fresh = _history(points, **history_kwargs)

    completed = live_data.complete_history(instrument, fresh, stored, calendar)

    assert completed is fresh
    assert completed.warnings == ()


def test_ac3_other_venue_or_unit_in_store_is_ignored():
    """Stored closes from another venue or quote unit never complete the listing."""
    german = _instrument("SYN.DE", "GER", EUR)
    stored = {
        ("FRA", "SYN.DE", EUR): {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
        ("GER", "SYN.DE", USD): {OCT_26: Decimal("100"), OCT_27: Decimal("102")},
    }
    fresh = _history([(OCT_26, "100")], retrieved_at=MORNING)

    assert live_data.complete_history(german, fresh, stored, GER_CALENDAR) is fresh


def test_ac4_repeated_refreshes_merge_prune_and_preserve_rows(tmp_path):
    """#529 AC4: disposable SQLite fixture covering upgrade, merge, pruning and row preservation."""
    db_path = tmp_path / "master.sqlite"
    german = _instrument("SYN1.DE", "GER", EUR)
    other = _instrument("SYN2.DE", "GER", EUR)
    wrong_tz = _instrument("SYN3.DE", "GER", EUR)
    wrong_unit = _instrument("SYN4.DE", "GER", EUR)
    expired = _instrument("SYN5.DE", "GER", EUR)

    with closing(store.open_store(db_path)) as db:
        assert live_data.load_daily_closes(db) == {}
        with db:
            # Pre-fix persisted row with an unrelated result that must remain intact.
            store.upsert_result(db, store.Result("markets", "", "note", OCT_27, "keep-me"))
            store.upsert_result(
                db,
                store.Result(
                    "live",
                    "",
                    "closes",
                    OCT_27,
                    {
                        _key(german): {OLD_15: Decimal("90"), OLD_14: Decimal("95"), OCT_26: Decimal("100"), OCT_27: Decimal("102")},
                        _key(other): {OLD_15: Decimal("49"), OLD_14: Decimal("49.5"), OCT_27: Decimal("50.25")},
                        _key(wrong_tz): {OCT_27: Decimal("60")},
                        _key(wrong_unit): {OCT_27: Decimal("70")},
                        _key(expired): {OLD_15: Decimal("80")},
                    },
                ),
            )

        # Two morning runs without Oct 27 completed through complete_history keep 102.
        for _ in range(2):
            stored = live_data.load_daily_closes(db)
            fresh = _history([(OLD_15, "90"), (OLD_14, "95"), (OCT_26, "100")], retrieved_at=MORNING)
            completed = live_data.complete_history(german, fresh, stored, GER_CALENDAR)
            with db:
                live_data.save_daily_closes(db, OCT_28, {german: completed})

        after = live_data.load_daily_closes(db)
        assert after[_key(german)] == {
            OLD_14: Decimal("95"),
            OCT_26: Decimal("100"),
            OCT_27: Decimal("102"),
        }
        # Listing absent from this run keeps its recent exact Decimal closes and drops 15-day-old data.
        assert after[_key(other)] == {OLD_14: Decimal("49.5"), OCT_27: Decimal("50.25")}
        # Entry whose only close was 15 days old is dropped completely.
        assert _key(expired) not in after
        assert after[_key(wrong_tz)] == {OCT_27: Decimal("60")}
        assert after[_key(wrong_unit)] == {OCT_27: Decimal("70")}

        # Failed history keeps entry; wrong timezone or unit removes entry.
        failed = replace(_history([], status=ValueStatus.MISSING), unit=None, exchange_timezone=None)
        with db:
            live_data.save_daily_closes(
                db,
                OCT_28,
                {
                    other: failed,
                    wrong_tz: _history([(OCT_27, "60")], timezone="America/New_York"),
                    wrong_unit: _history([(OCT_27, "70")], unit=USD),
                },
            )

        final = live_data.load_daily_closes(db)
        assert final[_key(other)] == {OLD_14: Decimal("49.5"), OCT_27: Decimal("50.25")}
        assert _key(wrong_tz) not in final
        assert _key(wrong_unit) not in final
        assert store.get_result(db, "markets", "", "note", str).payload == "keep-me"


def test_ac4_usable_history_replaces_listing_entry_and_drops_empty_updates(tmp_path):
    """A usable history replaces its listing's entry without leaving stale pre-split dates."""
    db_path = tmp_path / "master.sqlite"
    german = _instrument("SYN1.DE", "GER", EUR)
    only_running = _instrument("SYN2.DE", "GER", EUR)
    with closing(store.open_store(db_path)) as db:
        with db:
            live_data.save_daily_closes(
                db,
                OCT_27,
                {
                    german: _history([(OLD_14, "95"), (OCT_26, "100"), (OCT_27, "102")], retrieved_at=EVENING),
                    only_running: _history([(OCT_27, "80")], retrieved_at=EVENING),
                },
            )
            live_data.save_daily_closes(
                db,
                OCT_28,
                {
                    german: _history([(OCT_26, "50")], retrieved_at=MORNING),
                    only_running: _history([(OCT_28, "81")], retrieved_at=MORNING),
                },
            )
        stored = live_data.load_daily_closes(db)
        assert stored == {_key(german): {OCT_26: Decimal("50")}}


def test_complete_listing_history_supports_non_exchange_market_key():
    """#530: key-based helper completes a market symbol whose exchange is not in EXCHANGES."""
    nyq = CALENDARS["NYQ"]
    ny_time = datetime(2026, 10, 28, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    key = ("SNP", "^GSPC", USD)
    stored = {key: {OCT_26: Decimal("5000"), OCT_27: Decimal("5050")}}
    fresh = _history([(OCT_26, "5000")], retrieved_at=ny_time, timezone="America/New_York", unit=USD)

    completed = live_data.complete_listing_history(key, "America/New_York", fresh, stored, nyq)

    assert completed.points == (
        HistoryPoint(OCT_26, Decimal("5000"), Decimal(0)),
        HistoryPoint(OCT_27, Decimal("5050"), Decimal(0)),
    )
    assert [warning.code for warning in completed.warnings] == [live_data.STORED_CLOSE_USED]
    assert live_data.complete_listing_history(key, "Europe/Berlin", fresh, stored, nyq) is fresh
    assert live_data.complete_listing_history(key, None, fresh, stored, nyq) is fresh


def test_save_listing_closes_upgrades_disposable_store_and_preserves_other_rows(tmp_path):
    """#530: saving market listing closes preserves existing entries and wrong metadata removes only its key."""
    db_path = tmp_path / "master.sqlite"
    nyq = CALENDARS["NYQ"]
    ny_time = datetime(2026, 10, 28, 10, 0, tzinfo=ZoneInfo("America/New_York"))
    depot_key = ("GER", "SYN.DE", EUR)
    sp500_key = ("SNP", "^GSPC", USD)
    wrong_key = ("FGI", "^FTSE", QuoteUnit("GBP", Decimal(1)))
    with closing(store.open_store(db_path)) as db:
        with db:
            store.upsert_result(
                db,
                store.Result(
                    "live", "", "closes", OCT_27,
                    {
                        depot_key: {OCT_27: Decimal("102")},
                        wrong_key: {OCT_27: Decimal("8000")},
                    },
                ),
            )
            store.upsert_result(db, store.Result("markets", "", "note", OCT_27, "keep-me"))
        with db:
            live_data.save_listing_closes(
                db,
                OCT_28,
                {
                    sp500_key: (
                        _history([(OCT_26, "5000"), (OCT_27, "5050")], retrieved_at=ny_time,
                                 timezone="America/New_York", unit=USD),
                        "America/New_York",
                        nyq,
                    ),
                    wrong_key: (
                        _history([(OCT_27, "8001")], retrieved_at=MORNING,
                                 timezone="Europe/Berlin", unit=QuoteUnit("GBP", Decimal(1))),
                        "Europe/London",
                        None,
                    ),
                },
            )
        final = live_data.load_daily_closes(db)
        assert final == {
            depot_key: {OCT_27: Decimal("102")},
            sp500_key: {OCT_26: Decimal("5000"), OCT_27: Decimal("5050")},
        }
        assert store.get_result(db, "markets", "", "note", str).payload == "keep-me"
