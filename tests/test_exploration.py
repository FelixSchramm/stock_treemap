"""Synthetic end-to-end coverage of every chart and the app navigation."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import handbook_view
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
    assert set(range(1, 30)) <= set(topics)
    assert list(TAB_GROUPS["Technik"])[0] == SIGNAL_AREA
    assert TAB_GROUPS["Technik"][SIGNAL_AREA] == ()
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
    assert len(fields) == 12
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
