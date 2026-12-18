"""Synthetic end-to-end coverage of every chart and the app navigation."""

from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import handbook_view
from portfolio_dashboard.design import DOWN, UP
from portfolio_dashboard.exploration.calculations import (
    decimal_closes,
    support_band_bounds,
)
from portfolio_dashboard.exploration.charts import (
    SIGNAL_AREA,
    TAB_GROUPS,
    TITLES,
    AnalysisUnavailable,
    build,
    cash,
    pe_series,
)
from portfolio_dashboard.exploration.data import prices
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.exploration.summary import headline
from portfolio_dashboard.exploration.technical_card import bundle_signals, card_fields
from portfolio_dashboard.exploration.view import (
    COMPANY_KEY,
    COMPARE_KEY,
    CURRENCY_KEY,
    FUNDAMENTAL_AREA,
    GROUP_KEYS,
    MONTHS_KEY,
    RETURN_KEY,
    TECHNIK_AREA,
)
from portfolio_dashboard.technicals import technical_signals
from portfolio_dashboard.treemap import format_price
from portfolio_dashboard.ui import AREA_KEY, AREA_RADIO_KEY


@pytest.fixture
def bundle():
    return demo_bundle()


@pytest.mark.parametrize("number", sorted(TITLES))
def test_all_topics_render_real_plotly_traces_from_synthetic_data(bundle, number):
    if number == 28:
        with pytest.raises(AnalysisUnavailable, match="Noch nicht angebunden"):
            build(number, bundle)
        return
    analysis = build(number, bundle)
    assert analysis.panels and analysis.note
    for panel in analysis.panels:
        assert not panel.data.empty
        if panel.figure is not None:
            assert len(panel.figure.data) > 0
            panel.figure.to_json()


@pytest.mark.parametrize("currency", ["EUR", "USD"])
@pytest.mark.parametrize("total", [False, True])
def test_comparison_choices_have_identical_rebased_start(bundle, currency, total):
    frame = build(5, bundle, currency, total, 36).panels[0].data
    np.testing.assert_allclose(frame.iloc[0], 100)
    assert len(frame) > 500


def test_fx_is_directional_and_never_uses_future_or_stale_rates():
    days = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-10"])
    raw = {
        "MSFT": pd.DataFrame({"Close": [100, 100, 100]}, index=days),
        "EURUSD=X": pd.DataFrame({"Close": [2]}, index=days[1:2]),
    }
    actual = prices(
        {"prices": raw, "currencies": {"MSFT": "USD"}}, ("MSFT",), "EUR", False
    ).MSFT
    assert np.isnan(actual.iloc[0])
    assert actual.iloc[1] == 50
    assert np.isnan(actual.iloc[2])
    # A native EUR series does not depend on FX being available.
    raw = {"SAP.DE": pd.DataFrame({"Close": [100, 110, 120]}, index=days)}
    assert (
        prices(
            {"prices": raw, "currencies": {"SAP.DE": "EUR"}}, ("SAP.DE",), "EUR", False
        ).iloc[-1, 0]
        == 120
    )


def test_fcf_mismatch_is_rejected(bundle):
    bundle["cash"].loc["Free Cash Flow"] *= 2
    with pytest.raises(ValueError, match="Anbieter-FCF"):
        cash(bundle)


def test_financial_currency_and_reverse_dcf_snapshot_are_checked(bundle):
    bundle["info"]["financialCurrency"] = None
    with pytest.raises(ValueError, match="Berichtswährung"):
        build(9, bundle)
    bundle["info"]["financialCurrency"] = "USD"
    bundle["info"]["marketCap"] *= 2
    with pytest.raises(ValueError, match="5 %"):
        build(27, bundle)


def test_pe_only_uses_known_consecutive_earnings_and_invalidates_gaps():
    eps = pd.to_datetime(
        ["2025-01-15", "2025-04-15", "2025-07-15", "2025-10-15", "2026-04-15"]
    )
    dates = pd.date_range("2025-10-15", "2026-04-17")
    bundle = {
        "symbol": "MSFT",
        "earnings": pd.DataFrame({"Reported EPS": [1] * 5}, index=eps),
        "prices": {"MSFT": pd.DataFrame({"Close": 100}, index=dates)},
    }
    result = pe_series(bundle)
    assert np.isnan(result.iloc[0])
    assert result.iloc[1] == 25
    assert np.isnan(result.loc["2026-04-16"])


def test_missing_optional_resource_does_not_affect_other_topics(bundle):
    del bundle["options"]
    assert build(9, bundle).panels
    with pytest.raises(KeyError):
        build(19, bundle)


def test_groups_cover_every_topic_exactly_once():
    topics = [topic for groups in TAB_GROUPS.values() for group in groups.values() for topic in group]
    assert sorted(topics) == sorted(TITLES)
    assert len(TITLES) == 30
    assert set(range(1, 31)) <= set(topics)
    assert list(TAB_GROUPS["Technik"])[:2] == [SIGNAL_AREA, "Trend & Marken"]
    assert TAB_GROUPS["Technik"][SIGNAL_AREA] == ()
    assert 30 in TAB_GROUPS["Technik"]["Trend & Marken"]
    assert 4 in TAB_GROUPS["Technik"]["Volumen"]
    assert 27 in TAB_GROUPS["Fundamental"]["Bewertung"]
    assert 19 in TAB_GROUPS["Sentiment"]["Optionen"]


def test_ui_all_topics_offline_and_return_to_depot(monkeypatch):
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def forbidden():
        raise AssertionError("Demo attempted a provider fetch")

    monkeypatch.setattr("portfolio_dashboard.exploration.view.fetch", forbidden)
    app = AppTest.from_file(
        str(Path(__file__).parents[1] / "app.py"), default_timeout=30
    ).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception
    assert app.header[0].value == "Microsoft"
    assert [m.label for m in app.metric] == [
        "Kurs in USD · 1 Jahr",
        "Abstand zum Hoch",
        "KGV",
        "FCF-Marge",
        "ROIC",
        "Dividendenrendite",
    ]
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA
    for tab, groups in TAB_GROUPS.items():
        app.radio(key=AREA_RADIO_KEY).set_value(tab).run()
        for group, topics in groups.items():
            if not topics:
                continue
            app.segmented_control(key=GROUP_KEYS[tab]).set_value(group).run()
            assert not app.exception, group
            assert app.segmented_control(key=CURRENCY_KEY).value == "EUR"
            # The control bar stays visible for every area with topics.
            for key in (RETURN_KEY, MONTHS_KEY):
                assert app.segmented_control(key=key).value is not None
            titles = [m.value for m in app.markdown]
            for topic in topics:
                assert f"**{TITLES[topic]}**" in titles, (group, topic)
            details = [e for e in app.expander if e.label == "Details"]
            expected = len(topics) - (28 in topics)
            assert len(details) == expected, group
            assert len(app.get("plotly_chart")) >= expected, group
            assert [e.label for e in app.expander][-3:] == [
                "Glossar – Kennzahlen",
                "Glossar – Diagramme",
                "Glossar – Datenquellen",
            ]
            if 28 in topics:
                assert len(app.warning) == 1, group
                assert "nicht angebunden" in app.warning[0].value
            else:
                assert not app.warning, group
    app.segmented_control(key=MONTHS_KEY).set_value(60).run()
    assert not app.exception
    app.radio(key=AREA_RADIO_KEY).set_value("Depot").run()
    assert not app.exception
    assert app.dataframe[0].value["Instrument"].tolist() == [
        "Demo-Aktie A",
        "Demo-Fonds B",
    ]


@pytest.mark.parametrize("legacy_area", ["Analyse", "Unternehmensanalyse"])
def test_legacy_analysis_area_opens_technik(monkeypatch, legacy_area):
    """Both persisted area names open the default technical sub-area."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30)
    app.session_state[AREA_KEY] = legacy_area
    app.run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == TECHNIK_AREA
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA


def test_technik_opens_with_the_signal_card_offline(monkeypatch):
    """The first sub-area shows the card for the selected stock without any provider call."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def forbidden(*_):
        raise AssertionError("Demo attempted a provider fetch")

    monkeypatch.setattr("portfolio_dashboard.exploration.view.fetch", forbidden)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception and not app.warning
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA
    assert not app.get("plotly_chart")
    texts = [m.value for m in app.markdown]
    assert "**Technische Signale**" in texts
    fields = card_fields(bundle_signals(demo_bundle(DEFAULT_COMPANIES[0])))
    assert len(fields) == 13
    for field in fields:
        assert field.label in texts and f"**{field.value}**" in texts
    # Signale hides the control bar while keeping its persisted selections intact.
    assert {c.key for c in app.segmented_control}.isdisjoint({CURRENCY_KEY, RETURN_KEY, MONTHS_KEY})
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volumen").run()
    app.segmented_control(key=CURRENCY_KEY).set_value("USD").run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value(SIGNAL_AREA).run()
    assert CURRENCY_KEY not in {c.key for c in app.segmented_control}
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volumen").run()
    assert app.segmented_control(key=CURRENCY_KEY).value == "USD"
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value(SIGNAL_AREA).run()
    # A field's hint leads to its handbook section.
    app.button(key="handbook-open-exploration-signal-6-unterstuetzungen").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-unterstuetzungen" in app.get("html")[0].proto.body


def test_remembered_indices_area_opens_the_depot_in_demo_mode(monkeypatch):
    """Märkte is not offered in the demo, so the removed Indizes area falls back to Depot."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30)
    app.session_state[AREA_KEY] = "Indizes"
    app.run()
    assert not app.exception and not app.error
    assert app.radio(key=AREA_RADIO_KEY).value == "Depot"
    assert "Indizes" not in app.radio(key=AREA_RADIO_KEY).options
    assert app.dataframe


def test_tabs_share_controls_and_remember_their_sub_area(monkeypatch):
    """Shared controls and the last sub-area survive navigation through the dashboard."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.selectbox(key=COMPANY_KEY).select_index(1).run()
    company = app.selectbox(key=COMPANY_KEY).value
    comparisons = app.multiselect(key=COMPARE_KEY).value
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Rendite & Risiko").run()
    app.segmented_control(key=CURRENCY_KEY).set_value("USD").run()
    app.segmented_control(key=RETURN_KEY).set_value("Kursrendite").run()
    app.segmented_control(key=MONTHS_KEY).set_value(36).run()

    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    assert not app.exception
    assert app.selectbox(key=COMPANY_KEY).value == company
    assert app.multiselect(key=COMPARE_KEY).value == comparisons
    assert app.segmented_control(key=CURRENCY_KEY).value == "USD"
    assert app.segmented_control(key=RETURN_KEY).value == "Kursrendite"
    assert app.segmented_control(key=MONTHS_KEY).value == 36
    assert app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).value == "Geschäft"

    app.radio(key=AREA_RADIO_KEY).set_value("Depot").run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == "Rendite & Risiko"
    assert app.selectbox(key=COMPANY_KEY).value == company


@pytest.mark.parametrize("missing_bundle", [False, True], ids=["unavailable-company", "missing-bundle"])
def test_tab_remembers_sub_area_when_a_company_has_no_analysis(monkeypatch, missing_bundle):
    """A missing analysis must not discard the tab's last sub-area."""
    from portfolio_dashboard.exploration.selection import demo_catalog

    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    app.multiselect(key=COMPARE_KEY).set_value([]).run()
    app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).set_value("Bewertung").run()
    app.segmented_control(key=MONTHS_KEY).set_value(36).run()
    company = app.selectbox(key=COMPANY_KEY).value
    if missing_bundle:
        monkeypatch.setattr("portfolio_dashboard.exploration.view.demo_bundle", lambda *_: {})
        app.selectbox(key=COMPANY_KEY).select_index(1).run()
    else:
        unavailable = next(c for c in demo_catalog().companies if c.reason)
        app.selectbox(key=COMPANY_KEY).set_value(repr(unavailable.key)).run()
    assert not app.exception
    assert [control.key for control in app.segmented_control] == [GROUP_KEYS[FUNDAMENTAL_AREA]]
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.selectbox(key=COMPANY_KEY).set_value(company).run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    assert not app.exception
    assert app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).value == "Bewertung"
    assert app.multiselect(key=COMPARE_KEY).value == []
    assert app.segmented_control(key=MONTHS_KEY).value == 36


def test_failed_live_refresh_preserves_old_snapshot(monkeypatch):
    from portfolio_dashboard.exploration import view

    monkeypatch.setattr(view, "fetch", lambda *args: {"prices": {}, "errors": {}})

    def wrapper():
        import streamlit as st

        from portfolio_dashboard.exploration import view
        from portfolio_dashboard.exploration.demo import demo_bundle
        from portfolio_dashboard.exploration.selection import Catalog, demo_catalog

        company = demo_catalog().companies[0]
        st.session_state[view.COMPANY_KEY] = repr(company.key)
        st.session_state[view.COMPARE_KEY] = []
        st.session_state[view.CATALOG_KEY + ".live"] = Catalog(depot=(company,))
        st.session_state[view.STATE + ".live"] = {(company, ()): demo_bundle(company)}
        view.render(
            demo=False, refresh_clicked=True, load_companies=lambda previous: previous
        )

    app = AppTest.from_function(wrapper).run()
    assert not app.exception
    assert any("vorhandener Stand" in w.value for w in app.warning)
    held = app.session_state[view.STATE + ".live"]
    assert len(held) == 1
    assert next(iter(held.values()))["retrieved_at"] == demo_bundle()["retrieved_at"]


def _trend_bundle(closes, *, currency="USD", symbol="SYNTH", start="2024-01-02"):
    """Build a minimal synthetic bundle for theme 30 chart-data tests."""
    index = pd.bdate_range(start, periods=len(closes))
    return {
        "symbol": symbol,
        "name": "Synthetik AG",
        "comparison_symbols": (symbol,),
        "names": {symbol: f"Synthetik AG ({symbol})"},
        "currencies": {symbol: currency},
        "prices": {symbol: pd.DataFrame({"Close": closes}, index=index)},
        "info": {"currency": currency},
        "retrieved_at": "2026-10-31T12:00:00+00:00",
    }


def test_trend_chart_marks_single_golden_cross_and_excludes_outside_window():
    """AC1: single upward SMA50/SMA200 cross in window gives one Golden Cross marker."""
    # 150 days at 120, 150 days at 80 (SMA50=80 < SMA200=90), then 60 days at 140.
    # For k in 1..50 after index 299:
    #   SMA50(299+k)  = 80 + 1.2*k
    #   SMA200(299+k) = 90 + 0.1*k   (140 replaces 120, +20/200 = +0.1 per day)
    # Equality at 80 + 1.2*k = 90 + 0.1*k -> 1.1*k = 10 -> k = 9.09..., so first k with
    # SMA50 > SMA200 is k = 10 (index 309).
    closes = [120.0] * 150 + [80.0] * 150 + [140.0] * 60
    synthetic = _trend_bundle(closes)
    expected_date = synthetic["prices"]["SYNTH"].index[309]

    analysis = build(30, synthetic, months=6)
    fig = analysis.panels[0].figure
    golden = [trace for trace in fig.data if trace.name == "Golden Cross"]
    death = [trace for trace in fig.data if trace.name == "Death Cross"]
    assert len(golden) == 1
    assert list(golden[0].x) == [expected_date]
    assert golden[0].marker.symbol == "triangle-up"
    assert "%{x|" in golden[0].hovertemplate
    assert death == []

    # Mirror series crosses downward once (Death Cross) at the same index 309.
    mirror = _trend_bundle([80.0] * 150 + [120.0] * 150 + [60.0] * 60)
    mirror_fig = build(30, mirror, months=6).panels[0].figure
    mirror_death = [trace for trace in mirror_fig.data if trace.name == "Death Cross"]
    assert len(mirror_death) == 1
    assert list(mirror_death[0].x) == [mirror["prices"]["SYNTH"].index[309]]
    assert mirror_death[0].marker.symbol == "triangle-down"
    assert [trace for trace in mirror_fig.data if trace.name == "Golden Cross"] == []

    # Extending 200 flat days after the cross pushes index 309 outside the 6-month window.
    later = _trend_bundle(closes + [140.0] * 200)
    later_fig = build(30, later, months=6).panels[0].figure
    assert [trace for trace in later_fig.data if trace.name == "Golden Cross"] == []
    assert [trace for trace in later_fig.data if trace.name == "Death Cross"] == []


def test_trend_chart_smas_match_technical_signals_and_use_full_history():
    """AC2: last-date SMAs match technical_signals to 2 decimals; full history seeds SMA200."""
    t = np.arange(450)
    closes = 100.0 + 0.15 * t + 8.0 * np.sin(t / 15.0)
    synthetic = _trend_bundle(closes, currency="EUR", symbol="SYNTH.DE")

    analysis_usd_ctrl = build(30, synthetic, currency="USD", total=True, months=6)
    analysis_eur_ctrl = build(30, synthetic, currency="EUR", total=False, months=6)
    panel = analysis_usd_ctrl.panels[0]
    table = panel.data

    # Currency and total-return controls do not alter the trading-currency series.
    pd.testing.assert_frame_equal(table, analysis_eur_ctrl.panels[0].data)
    assert panel.unit == "EUR"
    assert panel.figure.layout.yaxis.title.text == "EUR"
    assert table.index.name == "Datum"
    assert list(table.columns) == ["Schlusskurs", "SMA20", "SMA50", "SMA200"]
    # 450 sessions total with a 6-month window: SMA200 exists from the very first visible day.
    assert not pd.isna(table["SMA200"].iloc[0])

    _, decimals = decimal_closes(synthetic["prices"]["SYNTH.DE"]["Close"])
    signals = technical_signals(decimals, "EUR")
    traces = {trace.name: trace for trace in panel.figure.data}
    for col, expected in (
        ("SMA20", signals.sma20),
        ("SMA50", signals.sma50),
        ("SMA200", signals.sma200),
    ):
        assert expected is not None
        assert round(Decimal(str(table[col].iloc[-1])), 2) == round(expected, 2)
        assert round(Decimal(str(traces[col].y[-1])), 2) == round(expected, 2)


def test_trend_chart_support_bands_match_zones_and_highlight_next_support(bundle):
    """AC3: bands match technical_signals.zones in count and bounds; next_support is highlighted."""
    analysis = build(30, bundle, months=12)
    fig = analysis.panels[0].figure
    _, decimals = decimal_closes(bundle["prices"][bundle["symbol"]]["Close"])
    signals = technical_signals(decimals, bundle["currencies"][bundle["symbol"]])

    assert signals.zones and signals.next_support is not None
    shapes = list(fig.layout.shapes)
    annotations = list(fig.layout.annotations)
    assert len(shapes) == len(signals.zones)
    assert len(annotations) == len(signals.zones)

    highlighted_indices = []
    for index, (shape, annotation, zone) in enumerate(zip(shapes, annotations, signals.zones)):
        low, high = support_band_bounds(zone)
        assert shape.type == "rect"
        assert shape.y0 == pytest.approx(low)
        assert shape.y1 == pytest.approx(high)
        assert annotation.text == f"Stärke {zone.strength}"
        if shape.line.width and shape.line.width > 0:
            highlighted_indices.append(index)

    expected_highlight = signals.zones.index(signals.next_support)
    assert highlighted_indices == [expected_highlight]
    assert shapes[expected_highlight].opacity > max(
        s.opacity for i, s in enumerate(shapes) if i != expected_highlight
    )
    takeaway = headline(analysis)
    assert signals.trend.value in takeaway
    assert f"Stärke {signals.next_support.strength}" in takeaway

    # Strictly falling series has no support below the current close, only resistances above it.
    falling = _trend_bundle(np.linspace(200.0, 50.0, 260))
    falling_analysis = build(30, falling, months=12)
    assert not [s for s in falling_analysis.panels[0].figure.layout.shapes if s.fillcolor == UP]
    assert "keine Unterstützung unter dem Kurs" in headline(falling_analysis)


def test_trend_chart_resistance_bands_match_zones_and_highlight_next_resistance():
    """Bands above the price mirror the supports in a second colour; the nearest one is highlighted."""
    t = np.arange(450)
    synthetic = _trend_bundle(100.0 + 0.15 * t + 8.0 * np.sin(t / 15.0))
    analysis = build(30, synthetic, months=12)
    fig = analysis.panels[0].figure
    _, decimals = decimal_closes(synthetic["prices"]["SYNTH"]["Close"])
    signals = technical_signals(decimals, "USD")
    assert signals.resistance_zones and signals.next_resistance is not None

    shapes = [s for s in fig.layout.shapes if s.fillcolor == DOWN]
    assert len(shapes) == len(signals.resistance_zones)
    # Supports keep their bands and colour; resistances are drawn after them.
    assert len([s for s in fig.layout.shapes if s.fillcolor == UP]) == len(signals.zones)
    annotations = list(fig.layout.annotations)[len(signals.zones):]
    highlighted = []
    for index, (shape, annotation, zone) in enumerate(zip(shapes, annotations, signals.resistance_zones)):
        low, high = support_band_bounds(zone)
        assert shape.y0 == pytest.approx(low)
        assert shape.y1 == pytest.approx(high)
        assert annotation.text == f"Stärke {zone.strength}"
        if shape.line.width:
            highlighted.append(index)
    assert highlighted == [signals.resistance_zones.index(signals.next_resistance)]
    takeaway = headline(analysis)
    assert f"nächster Widerstand bei {format_price(signals.next_resistance.price, 'USD')}" in takeaway
    assert f"Stärke {signals.next_resistance.strength})" in takeaway

    # A close at its high has no resistance: no red band, and the takeaway says why.
    at_high = build(30, _trend_bundle(np.linspace(50.0, 200.0, 260)), months=12)
    assert not [s for s in at_high.panels[0].figure.layout.shapes if s.fillcolor == DOWN]
    assert "nächster Widerstand: n. v. (kein Widerstand über dem Kurs)" in headline(at_high)


def test_trend_chart_short_history_omits_sma200_and_notes_reason():
    """AC4: 150 sessions omit the SMA200 trace and note the missing-history reason."""
    closes = np.linspace(100.0, 130.0, 150)
    synthetic = _trend_bundle(closes)

    analysis = build(30, synthetic, months=12)
    panel = analysis.panels[0]
    trace_names = [trace.name for trace in panel.figure.data]
    assert "Schlusskurs" in trace_names
    assert "SMA20" in trace_names
    assert "SMA50" in trace_names
    assert "SMA200" not in trace_names
    assert "Golden Cross" not in trace_names
    assert "Death Cross" not in trace_names
    assert panel.data["SMA200"].isna().all()

    expected_note = "SMA200 n. v. – weniger als 200 Handelstage"
    assert expected_note in headline(analysis)
    assert expected_note in analysis.note

    # Very short history (< 20 sessions) draws only the close line without failing.
    tiny = build(30, _trend_bundle(np.linspace(100.0, 105.0, 10)), months=6)
    assert [trace.name for trace in tiny.panels[0].figure.data] == ["Schlusskurs"]
    assert expected_note in headline(tiny)

    # Empty or non-positive last close raises AnalysisUnavailable instead of showing 0.
    with pytest.raises(AnalysisUnavailable):
        build(30, _trend_bundle([np.nan, np.inf]), months=6)
    with pytest.raises(AnalysisUnavailable):
        build(30, _trend_bundle([100.0, 0.0]), months=6)


def test_technik_trend_and_marken_renders_takeaway_details_and_handbook_hints(monkeypatch):
    """UI check: Technik > Trend & Marken shows card, takeaway, Details table and 4.1/4.5/4.7 hints."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Trend & Marken").run()
    assert not app.exception and not app.warning
    assert f"**{TITLES[30]}**" in [m.value for m in app.markdown]
    captions = [c.value for c in app.caption]
    assert any("Trend: Aufwärtstrend" in text and "Stärke 2" in text for text in captions)
    assert list(app.dataframe[0].value.columns) == ["Schlusskurs", "SMA20", "SMA50", "SMA200"]
    # Handbook hint offers jumps to sections 4.1, 4.5 and 4.7.
    for anchor in ("trend", "unterstuetzungen", "kreuzungen"):
        assert app.button(key=f"handbook-open-exploration-30-{anchor}") is not None
    app.button(key="handbook-open-exploration-30-kreuzungen").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-kreuzungen" in app.get("html")[0].proto.body
