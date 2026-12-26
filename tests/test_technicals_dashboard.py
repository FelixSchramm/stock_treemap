"""Technical signals in the refresh bundle, the positions table and the demo (#144)."""

import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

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
    Sma200Result,
    Sma200Status,
    SupportCandidate,
    SupportMethod,
    SupportZone,
    TechnicalSignals,
    Trend,
    daily_sma200,
    unavailable_signals,
)
from portfolio_dashboard.treemap import (
    NOT_AVAILABLE,
    SMA200_COLUMN,
    SORT_FIELDS,
    TECHNICAL_FIELDS,
    TECHNICALS_NOTE,
    Performance,
    build_comparison_table_rows,
    build_table_rows,
    build_treemap,
    sort_table_rows,
)
from portfolio_dashboard.ui import (
    COURSE_PERIODS,
    FILTER_CATEGORY_KEY,
    FILTER_TYPE_KEY,
    PERIOD_RADIO_KEY,
    SORT_FIELD_KEY,
)
from portfolio_dashboard.valuations import value_portfolio

EUR = QuoteUnit("EUR", Decimal("1"))
T0 = datetime(2026, 10, 23, 10, 0, tzinfo=UTC)  # Friday, 12:00 in Frankfurt
APP_PATH = Path(__file__).parents[1] / "app.py"


def _weekdays(first: date, last: date) -> list[date]:
    days, day = [], first
    while day <= last:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


SESSIONS = _weekdays(date(2025, 9, 1), date(2026, 10, 23))
CALENDAR = session_calendar(SESSIONS, time(9, 0), time(17, 30), SESSIONS[0], SESSIONS[-1])


class _Provider:
    """Offline provider: rising synthetic closes, one live quote at T0."""

    def __init__(self) -> None:
        self.history_calls = 0

    def latest_quote(self, instrument):
        prov = Provenance(ValuationSource.PROVIDER, T0, observed_at=T0, provider="yfinance")
        return PriceObservation(
            Valuation(Decimal("140"), ValueStatus.AVAILABLE, prov, EUR),
            AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        )

    def history(self, instrument, start, end, *, minimum_points=2):
        self.history_calls += 1
        prov = Provenance(ValuationSource.PROVIDER, T0, observed_at=T0, provider="yfinance")
        points = tuple(
            HistoryPoint(day, Decimal(80) + Decimal("0.2") * index, Decimal(0))
            for index, day in enumerate(SESSIONS[:-1])
        ) + (HistoryPoint(SESSIONS[-1], Decimal(1), Decimal(0)),)
        return PriceHistory(
            ValueStatus.AVAILABLE, prov, EUR, "Europe/Berlin",
            AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE, points,
        )


class _CountingCache(QuoteCache):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.history_lookups = 0

    def history(self, *args, **kwargs):
        self.history_lookups += 1
        return super().history(*args, **kwargs)


def _position(row, name, instrument, price="100"):
    return Position(
        name=name, quantity=Decimal(3), instrument=instrument, category="Synthetik",
        source_row=row, imported_at=T0,
        valuation=Valuation(Decimal(price), ValueStatus.AVAILABLE,
                            Provenance(ValuationSource.SHEET, T0), EUR),
    )


def _coordinator():
    identity = Instrument(InstrumentType.STOCK, instrument_id="SYN-1",
                          trading_venue="FRA", quote_unit=EUR)
    listing = VerifiedListing(
        instrument=Instrument(InstrumentType.STOCK, instrument_id="SYN-1",
                              trading_venue="FRA", quote_unit=EUR,
                              provider_mapping=ProviderMapping("yfinance", "SYN1.F")),
        equity_form=EquityForm.SHARE,
    )
    unmapped = Instrument(InstrumentType.ETF, display_ticker="OHNE")
    snapshot = PortfolioSnapshot(T0, SnapshotStatus.COMPLETE, (
        _position(1, "Synthetik Aktie", identity),
        _position(2, "Ohne Zuordnung", unmapped),
    ))
    provider = _Provider()
    cache = _CountingCache(
        provider, ttls=CacheTTLs(quotes_seconds=300, history_seconds=3600,
                                 holdings_seconds=300),
        clock=lambda: T0,
    )
    coordinator = PortfolioRefreshCoordinator(
        lambda _: snapshot, cache, listings=(listing,),
        calendars={"FRA": CALENDAR}, clock=lambda: T0,
    )
    return coordinator, cache, provider


def test_bundle_carries_signals_from_the_loaded_history_without_extra_lookups():
    coordinator, cache, provider = _coordinator()
    bundle = coordinator.load(refresh=True)
    assert bundle.available
    assert len(bundle.technical_signals) == len(bundle.valuation.groups) == 2
    by_name = {
        group.members[0].position.name: signals
        for group, signals in zip(bundle.valuation.groups, bundle.technical_signals)
    }
    mapped = by_name["Synthetik Aktie"]
    # The series ends with the "Heute" price: the live quote during the session.
    assert mapped.current_price == Decimal("140")
    assert mapped.currency == "EUR"
    assert mapped.trend is Trend.UP
    assert mapped.next_support is not None
    assert mapped.daily_sma200 == Sma200Result(Sma200Status.ABOVE)
    # One history lookup and one provider call for the one mapped listing:
    # the technical signals reuse the history of the course periods.
    assert cache.history_lookups == 1
    assert provider.history_calls == 1
    unmapped = by_name["Ohne Zuordnung"]
    assert unmapped.trend is None
    assert unmapped.trend_reason == "unverified_instrument"
    assert unmapped.next_support is None
    assert unmapped.daily_sma200.reason == "unverified_instrument"


def _sma_history(last_price="100", *, count=200, retrieved_at=T0):
    """Build flat synthetic closes through the session preceding T0."""
    days = SESSIONS[-count - 1:-1]
    points = tuple(HistoryPoint(day, Decimal(100), Decimal(0)) for day in days[:-1])
    return PriceHistory(
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, retrieved_at, provider="yfinance"),
        EUR, "Europe/Berlin", AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        points + (HistoryPoint(days[-1], Decimal(last_price), Decimal(0)),),
    )


def _load_with_history_zone(monkeypatch, zone):
    """Refresh the synthetic Frankfurt listing, open at T0, with a history reporting ``zone``."""
    coordinator, cache, provider = _coordinator()
    fetch_history = provider.history

    def with_zone(*args, **kwargs):
        """Return synthetic bars with the given exchange metadata."""
        return replace(fetch_history(*args, **kwargs), exchange_timezone=zone)

    monkeypatch.setattr(provider, "history", with_zone)
    bundle = coordinator.load(refresh=True)
    assert bundle.available
    assert cache.history_lookups == provider.history_calls == 1
    # The position value comes from the current quote, whatever the history says.
    assert bundle.valuation.groups[0].amount_eur == Decimal("420")
    return bundle


def test_depot_rejects_history_when_its_timezone_conflicts_with_venue(monkeypatch):
    """A verified Frankfurt listing cannot use New York times to select its daily closes."""
    bundle = _load_with_history_zone(monkeypatch, "America/New_York")
    signals = bundle.technical_signals[0]
    assert signals == unavailable_signals("exchange_timezone_mismatch")
    for label in COURSE_PERIODS:
        assert bundle.course_performances[label][0].percent is None, label
        assert bundle.period_reasons[label][0] == "exchange_timezone_mismatch", label
        row = build_table_rows(
            bundle.valuation, bundle.course_performances[label],
            period_reasons=bundle.period_reasons[label],
        )
        status = {entry.name: entry.status for entry in row}["Synthetik Aktie"]
        assert "Börsenzeitzone passt nicht zum Handelsplatz" in status, label


def test_depot_keeps_results_when_history_timezone_matches_venue(monkeypatch):
    bundle = _load_with_history_zone(monkeypatch, "Europe/Berlin")
    for label in COURSE_PERIODS:
        assert bundle.course_performances[label][0].percent is not None, label
        assert bundle.period_reasons[label][0] is None, label
    signals = bundle.technical_signals[0]
    assert signals.trend is Trend.UP
    assert signals.daily_sma200 == Sma200Result(Sma200Status.ABOVE)


def test_depot_history_without_timezone_is_reported_as_missing_history(monkeypatch):
    """No time zone is no contradiction: the reason stays the one for unusable histories."""
    bundle = _load_with_history_zone(monkeypatch, None)
    for label in COURSE_PERIODS:
        assert bundle.period_reasons[label][0] == "history_unavailable", label
    assert bundle.technical_signals[0].trend_reason == "history_unavailable"
    assert bundle.technical_signals[0].daily_sma200.reason == "history_unavailable"


def test_sma200_rejects_a_newer_bar_on_a_day_missing_from_the_calendar():
    """The last completed close is uncertain when the history contradicts the calendar."""
    history = _sma_history(count=201)
    calendar = replace(CALENDAR, sessions=CALENDAR.sessions - {history.points[-1].session_date})
    assert daily_sma200(history, calendar, T0) == Sma200Result(reason="calendar_incomplete")


@pytest.mark.parametrize(("price", "status"), [
    ("100.000001", Sma200Status.ABOVE),
    ("100.000000000000000000000000001", Sma200Status.ABOVE),
    ("100", Sma200Status.AT),
    ("99.999999", Sma200Status.BELOW),
])
def test_sma200_compares_200_closes_without_display_rounding(price, status):
    """The last close can be strictly above or below even at the same display price."""
    assert daily_sma200(_sma_history(price), CALENDAR, T0) == Sma200Result(status)


def test_sma200_excludes_the_running_bar_and_requires_a_fresh_post_close_history():
    """The intraday bar joins the window only after a fresh fetch at the close."""
    history = _sma_history(count=201)
    history = replace(history, points=(
        replace(history.points[0], close=Decimal(9000)),
        *history.points[1:],
        HistoryPoint(SESSIONS[-1], Decimal(1), Decimal(0)),
    ))
    close = T0.replace(hour=15, minute=30)
    assert daily_sma200(history, CALENDAR, T0).status is Sma200Status.AT
    assert daily_sma200(history, CALENDAR, close).reason == "stale_history"
    refreshed = replace(history, provenance=replace(history.provenance, retrieved_at=close))
    assert daily_sma200(refreshed, CALENDAR, close).status is Sma200Status.BELOW


def test_sma200_cannot_fill_a_missing_session_with_an_older_close():
    """The newest 200 expected sessions must all have a usable price."""
    short = _sma_history(count=199)
    assert daily_sma200(short, CALENDAR, T0).reason == "insufficient_history"
    full = _sma_history(count=201)
    gap = replace(full, points=full.points[:10] + full.points[11:])
    assert daily_sma200(gap, CALENDAR, T0).reason == "insufficient_history"
    no_close = replace(full, points=full.points[:-1])
    assert daily_sma200(no_close, CALENDAR, T0).reason == "missing_current_close"


@pytest.mark.parametrize("price", ["0", "-1", "NaN", "Infinity"])
def test_sma200_rejects_unusable_closes(price):
    """Invalid values anywhere in the window prevent a comparison."""
    assert daily_sma200(_sma_history(price), CALENDAR, T0).reason == "invalid_history"


def test_sma200_rejects_unreliable_history_or_calendar():
    """An unavailable source, unknown basis or calendar cannot yield a status."""
    history = _sma_history()
    duplicate = replace(history, points=(*history.points, history.points[0]))
    assert daily_sma200(duplicate, CALENDAR, T0).reason == "invalid_history"
    unknown_basis = replace(history, adjustment_basis=None)
    assert daily_sma200(unknown_basis, CALENDAR, T0).reason == "unknown_adjustment_basis"
    missing = replace(history, status=ValueStatus.MISSING, points=())
    assert daily_sma200(missing, CALENDAR, T0).reason == "history_unavailable"
    warned = replace(missing, warnings=(DataWarning("provider_failure", "Synthetic"),))
    assert daily_sma200(warned, CALENDAR, T0).reason == "provider_failure"
    incomplete = replace(CALENDAR, last_day=SESSIONS[-2])
    assert daily_sma200(history, incomplete, T0).reason == "calendar_incomplete"
    no_sessions = replace(CALENDAR, sessions=frozenset())
    assert daily_sma200(history, no_sessions, T0).reason == "calendar_incomplete"
    with pytest.raises(ValueError, match="timezone-aware"):
        daily_sma200(history, CALENDAR, T0.replace(tzinfo=None))


def _signals(trend, support=None, strength=1, rsi=None, high=None):
    zone = None
    if support is not None:
        methods = list(SupportMethod)[:strength]
        zone = SupportZone(Decimal(support), tuple(
            SupportCandidate(Decimal(support), method, method.value) for method in methods
        ))
    return TechnicalSignals(
        current_price=Decimal(100), currency="USD", trend=trend,
        zones=(zone,) if zone else (), next_support=zone,
        support_reason=None if zone else "no_support_below",
        rsi=None if rsi is None else Decimal(rsi), rsi_reason=None if rsi else "insufficient_history",
        high_distance_percent=None if high is None else Decimal(high),
    )


def _rows(signals):
    names = ("Alpha", "Beta", "Gamma", "Delta")[: len(signals)]
    snapshot = PortfolioSnapshot(T0, SnapshotStatus.COMPLETE, tuple(
        _position(i, name, Instrument(InstrumentType.STOCK, display_ticker=name.upper()))
        for i, name in enumerate(names, 1)
    ))
    valuation = value_portfolio(snapshot, ())
    missing = (Performance(None),) * len(names)
    return build_comparison_table_rows(
        valuation, dict.fromkeys(COURSE_PERIODS, missing), technical_signals=signals,
    )


SIGNALS = (
    _signals(Trend.BOTTOMING, "95", strength=3, rsi="28.5", high="-20"),
    _signals(Trend.UP, "99", strength=1, rsi="65", high="-1.5"),
    unavailable_signals("unverified_instrument"),
    _signals(Trend.DOWN, None, rsi="45", high="-40"),
)


def test_technical_columns_follow_heute_and_stay_numeric():
    rows = _rows(SIGNALS)
    display = rows[0].to_display_dict()
    columns = list(display)
    start = columns.index("Heute (%)") + 1
    assert columns[start:start + len(TECHNICAL_FIELDS)] == list(TECHNICAL_FIELDS)
    assert display["Trend"] == 2.0  # rank; the label is display formatting only
    assert display["Nächste Unterstützung"] == 95.0
    assert display["Abstand Unterstützung (%)"] == -5.0
    assert display["Stärke"] == 3.0
    assert display["RSI (14)"] == 28.5
    assert display["Abstand 52W-Hoch (%)"] == -20.0
    unavailable = rows[2].to_display_dict()
    assert all(unavailable[field] is None for field in TECHNICAL_FIELDS)


def test_all_technical_columns_are_sortable_with_missing_values_last():
    rows = _rows(SIGNALS)
    assert set(TECHNICAL_FIELDS) <= set(SORT_FIELDS)

    def order(field):
        return [row.name for row in sort_table_rows(rows, sort_by=field)]

    assert order("Trend") == ["Beta", "Alpha", "Delta", "Gamma"]
    assert order("Nächste Unterstützung") == ["Beta", "Alpha", "Delta", "Gamma"]
    assert order("Abstand Unterstützung (%)") == ["Beta", "Alpha", "Delta", "Gamma"]
    assert order("Stärke") == ["Alpha", "Beta", "Delta", "Gamma"]
    assert order("RSI (14)") == ["Beta", "Delta", "Alpha", "Gamma"]
    assert order("Abstand 52W-Hoch (%)") == ["Beta", "Alpha", "Delta", "Gamma"]
    ascending = [row.name for row in sort_table_rows(rows, sort_by="RSI (14)", descending=False)]
    assert ascending == ["Alpha", "Delta", "Beta", "Gamma"]


def test_details_list_zones_rule_crossing_and_reasons_without_hover():
    rows = _rows(SIGNALS)
    alpha = " · ".join(rows[0].detail_lines())
    assert "Trend: Stabilisierung (Regel: Kurs < SMA200" in alpha
    assert "Unterstützungszonen: 95,00 USD (Stärke 3: Swing-Tief, Gleitender Durchschnitt, Fibonacci)" in alpha
    assert "Nächste Unterstützung: 95,00 USD (-5,00 %, Stärke 3)" in alpha
    assert "RSI (14): 28,50 (überverkauft)" in alpha
    assert "Abstand 52W-Hoch: -20,00 %" in alpha
    assert "Kreuzungssignal: keines" in alpha
    gamma = " · ".join(rows[2].detail_lines())
    assert f"Trend: {NOT_AVAILABLE} (keine verifizierte Kurszuordnung)" in gamma
    delta = " · ".join(rows[3].detail_lines())
    assert f"Nächste Unterstützung: {NOT_AVAILABLE} (keine Unterstützung unter dem Kurs)" in delta


def test_demo_table_shows_formatted_technical_columns_and_the_note(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    table = app.dataframe[0].value
    columns = table.columns.tolist()
    start = columns.index("Heute (%)") + 1
    assert columns[start:start + len(TECHNICAL_FIELDS)] == list(TECHNICAL_FIELDS)
    displayed = convert_arrow_bytes_to_pandas_df(
        app.dataframe[0].proto.arrow_data.styler.display_values
    )
    assert displayed["Trend"].tolist() == ["Aufwärtstrend", "Stabilisierung"]
    assert displayed["Nächste Unterstützung"].tolist() == ["113,90 EUR", "190,45 EUR"]
    assert displayed["Abstand Unterstützung (%)"].tolist() == ["-5,08 %", "-4,78 %"]
    assert displayed["Stärke"].tolist() == ["2", "2"]
    assert displayed["RSI (14)"].tolist() == ["61,35 (neutral)", "27,80 (überverkauft)"]
    assert table[SMA200_COLUMN].tolist() == ["Über SMA200", "Unter SMA200"]
    chart = json.loads(app.get("plotly_chart")[0].proto.spec)["data"][0]
    assert [tile.split("<br>")[-1] for tile in chart["text"]] == table[SMA200_COLUMN].tolist()
    assert "1 von 2 auswertbaren Positionen über dem SMA200 · 0 ohne ausreichende Daten" in [
        caption.value for caption in app.caption
    ]
    assert TECHNICALS_NOTE in [caption.value for caption in app.caption]
    details = [block.value for block in app.markdown if "Unterstützungszonen" in block.value]
    assert len(details) == 2
    assert "Death Cross" in details[1]

    # The period selection of the treemap does not change the new columns.
    for period in ("Jahr", "Seit Kauf"):
        app.segmented_control(key=PERIOD_RADIO_KEY).set_value(period).run()
        assert not app.exception
        current = app.dataframe[0].value
        assert current[list(TECHNICAL_FIELDS)].equals(table[list(TECHNICAL_FIELDS)])
        assert current[SMA200_COLUMN].equals(table[SMA200_COLUMN])

    app.selectbox(key=SORT_FIELD_KEY).set_value("RSI (14)").run()
    assert app.dataframe[0].value["Instrument"].tolist() == ["Demo-Aktie A", "Demo-Fonds B"]


def test_sma200_breadth_counts_filtered_active_groups_once():
    """Include ties and unvalued positions, count group members once, and show zero coverage."""
    instrument = Instrument(InstrumentType.STOCK, instrument_id="SYN-BREITE", trading_venue="FRA")
    listing = VerifiedListing(instrument, EquityForm.SHARE)
    tied = _position(3, "Gleichstand", Instrument(InstrumentType.ETF))
    missing = _position(4, "Ohne Historie", Instrument(InstrumentType.DERIVATIVE))
    inactive = _position(5, "Inaktiv", Instrument(InstrumentType.STOCK))
    snapshot = PortfolioSnapshot(T0, SnapshotStatus.COMPLETE, (
        _position(1, "Über SMA", instrument),
        _position(2, "Teilposition", instrument),
        replace(tied, category="Weitere", valuation=None),
        missing,
        replace(inactive, quantity=Decimal(0)),
    ))
    valuation = value_portfolio(snapshot, (listing,))
    signals = (
        TechnicalSignals(daily_sma200=Sma200Result(Sma200Status.ABOVE)),
        TechnicalSignals(daily_sma200=Sma200Result(Sma200Status.AT)),
        unavailable_signals("insufficient_history"),
        TechnicalSignals(daily_sma200=Sma200Result(Sma200Status.ABOVE)),
    )
    performances = (Performance(Decimal(2)), Performance(None), Performance(Decimal(-3)), Performance(None))
    app = AppTest.from_string("""
import streamlit as st
from portfolio_dashboard.ui import render_dashboard

snapshot, valuation, signals, performances = st.session_state["sma_fixture"]
render_dashboard(snapshot, None, valuation, lambda *_: performances, technical_signals=signals)
""", default_timeout=30)
    app.session_state["sma_fixture"] = snapshot, valuation, signals, performances

    def assert_breadth(above, available, missing_count):
        """Check the rendered summary for the current filter selection."""
        assert not app.exception
        assert (
            f"{above} von {available} auswertbaren Positionen über dem SMA200 · "
            f"{missing_count} ohne ausreichende Daten"
        ) in [caption.value for caption in app.caption]

    app.run()
    assert_breadth(1, 2, 1)
    assert app.dataframe[0].value[SMA200_COLUMN].tolist() == [
        "Über SMA200", "n. v. (zu kurze Kurshistorie)", "Auf SMA200",
    ]
    chart = json.loads(app.get("plotly_chart")[0].proto.spec)["data"][0]
    baseline = build_treemap(valuation, performances)
    assert chart["values"] == [float(tile.amount_eur) for tile in baseline.tiles]
    assert chart["marker"]["colors"] == [tile.color for tile in baseline.tiles]
    assert chart["text"][1].endswith("SMA200: n. v.")
    assert chart["hovertext"][1].endswith("SMA200: n. v. (zu kurze Kurshistorie)")
    with pytest.raises(ValueError, match="one SMA200 result"):
        build_treemap(valuation, performances, sma200_results=())

    app.selectbox(key=FILTER_TYPE_KEY).set_value("Aktie").run()
    assert_breadth(1, 1, 0)
    app.selectbox(key=FILTER_TYPE_KEY).set_value("Derivat").run()
    assert_breadth(0, 0, 1)
    app.selectbox(key=FILTER_CATEGORY_KEY).set_value("Weitere").run()
    assert_breadth(0, 0, 0)
    assert app.dataframe[0].value.empty
    assert SMA200_COLUMN in app.dataframe[0].value
