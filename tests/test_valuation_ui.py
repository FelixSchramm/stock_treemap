"""Area «Innerer Wert» (#79): AppTests with invented data, offline.

The demo and local entry points read synthetic snapshots. IP sockets are blocked.
"""

import os
import socket
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import portfolio_dashboard.fundamentals_loader as fundamentals_loader
import portfolio_dashboard.valuation_view as view
from portfolio_dashboard.exploration.view import (
    COMPANY_KEY,
    FUNDAMENTAL_AREA,
    GROUP_KEYS,
    VALUATION_AREA,
)
from portfolio_dashboard.fundamentals_demo import DEMO_VALUED_ID
from portfolio_dashboard.ui import AREA_KEY, AREA_RADIO_KEY, COURSE_PERIOD_KEY
from portfolio_dashboard.valuation_overview import (
    SCOPE_PORTFOLIO,
    SCOPE_WATCHLIST,
    SHOW_UNVALUED,
    SORT_BY_DISCOUNT,
)

APP_PATH = Path(__file__).parents[1] / "app.py"
COLUMNS = [
    "Name",
    "Ticker",
    "Bestand",
    "Kurs",
    "Vorsichtig",
    "Basis",
    "Optimistisch",
    "Kurs-Abschlag zum Basiswert (% des Basiswerts)",
    "Basiswert über Kurs (% des Kurses)",
    "Zielpreis (Basis)",
    "Status",
    "Datenstand",
]


def clean_environment(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)

    def no_network(*args, **kwargs):
        raise AssertionError("Valuation overview attempted network access")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)


@pytest.fixture
def demo(monkeypatch):
    clean_environment(monkeypatch)
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", "Synthetic!A1:J400")


@pytest.fixture
def local(monkeypatch, tmp_path):
    """Use a synthetic snapshot directory and fail on any provider initialization."""
    from test_snapshot_source import _configure_local_dir, _copy_demo_snapshot

    clean_environment(monkeypatch)
    directory = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, directory)

    def forbidden(*args, **kwargs):
        """Guard the obsolete fundamentals loader on the local entry point."""
        raise AssertionError("Snapshot app attempted to initialize a provider")

    monkeypatch.setattr(fundamentals_loader, "build_local_fundamentals_loader", forbidden)
    return directory


def new_app():
    return AppTest.from_file(str(APP_PATH), default_timeout=30)


def opened(app=None):
    app = app or new_app().run()
    app.session_state[GROUP_KEYS[FUNDAMENTAL_AREA]] = VALUATION_AREA
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA)
    return app.run()


def names(app):
    return app.dataframe[0].value["Name"].tolist()


def metrics(app):
    return {m.label: m.value for m in app.metric}


def expander_labels(app):
    return [e.label for e in app.expander]


# --- demo ------------------------------------------------------------------------------


def test_area_is_offered_and_shows_the_synthetic_overview(demo):
    app = new_app().run()
    assert app.radio(key=AREA_RADIO_KEY).options == [
        "Depot",
        "Watchlist",
        "Technik",
        "Fundamental",
        "Sentiment",
        "Handbuch",
    ]
    app = opened(app)
    assert not app.exception and not app.error
    assert [s.value for s in app.subheader][:3] == [
        "Innerer Wert",
        "DCF-Sicherheitsabschlag und SMA200-Status",
        "Bewertungsübersicht",
    ]
    assert list(app.dataframe[0].value.columns) == COLUMNS
    assert names(app) == [
        "Demo-Aktie A",
        "Demo-Aktie NYSE",
        "Demo-Aktie Trend",
        "Demo-Aktie US",
        "Demo-Aktie Wert",
        "Demo-Aktie Ziel",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    ]
    assert any("Nur synthetische Beispieldaten" in i.value for i in app.info)
    captions = " ".join(c.value for c in app.caption)
    assert "kein Kauf- oder Verkaufssignal" in captions
    assert "Bewertungsstand: 23.10.2026, 12:00 UTC" in captions
    assert "bezieht sich auf den Basiswert" in captions
    assert "nicht auf heute fortgeschrieben" in captions
    assert "bezieht sich auf den Kurs" in captions


def test_company_survives_switching_between_business_and_valuation(demo):
    """The valuation sub-area has its own controls and preserves the analysis selection."""
    app = new_app().run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    group_key = GROUP_KEYS[FUNDAMENTAL_AREA]
    assert app.segmented_control(key=group_key).options == [
        "Geschäft", "Kapital & Bilanz", "Bewertung", "Meldungen", "Innerer Wert",
    ]
    app.selectbox(key=COMPANY_KEY).select_index(1).run()
    company = app.selectbox(key=COMPANY_KEY).value
    app.segmented_control(key=group_key).set_value(VALUATION_AREA).run()
    assert not app.exception and not app.header
    assert [control.key for control in app.segmented_control] == [group_key]
    assert COMPANY_KEY not in [picker.key for picker in app.selectbox]
    app.text_input(key=view.QUERY_KEY).set_value("us").run()
    app.segmented_control(key=group_key).set_value("Geschäft").run()
    assert app.selectbox(key=COMPANY_KEY).value == company
    app.segmented_control(key=group_key).set_value(VALUATION_AREA).run()
    assert app.text_input(key=view.QUERY_KEY).value == "us"


def test_remembered_valuation_area_opens_its_fundamental_sub_area(demo):
    """Migrate the former top-level selection without loading company analysis."""
    app = new_app()
    app.session_state[AREA_KEY] = VALUATION_AREA
    app.run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == FUNDAMENTAL_AREA
    assert app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).value == VALUATION_AREA
    assert app.subheader[0].value == VALUATION_AREA
    assert "exploration.catalog.demo" not in app.session_state


def test_overlap_and_model_values_are_visible_with_text_status(demo):
    table = opened().dataframe[0].value
    first = table.iloc[0]
    assert first["Bestand"] == "im Depot und auf Watchlist"
    assert (first["Vorsichtig"], first["Basis"], first["Optimistisch"]) == (
        "106,98 EUR",
        "135,15 EUR",
        "192,86 EUR",
    )
    assert first["Kurs-Abschlag zum Basiswert (% des Basiswerts)"] == "+11,21 %"
    assert first["Basiswert über Kurs (% des Kurses)"] == "+12,63 %"
    assert first["Zielpreis (Basis)"] == "108,12 EUR"
    assert first["Status"] == "Bewertet"
    unvalued = table[table["Status"] != "Bewertet"]
    assert set(unvalued["Status"]) == {
        "Modell nicht unterstützt",
        "Annahmen fehlen",
        "Zuordnung fehlt",
    }
    for column in ("Vorsichtig", "Basis", "Optimistisch", "Zielpreis (Basis)"):
        assert set(unvalued[column]) == {"n. v."}  # missing, never 0


def test_coverage_follows_the_filter(demo):
    app = opened()
    assert metrics(app) == {
        "Betrachtete Aktien": "8",
        "Mit Modellwert": "4 von 8 (50 %)",
        "Alle drei Szenarien": "4",
        "Ohne Modellwert": "4",
    }
    assert any(
        "Ausgeschlossene Produktarten (nicht gezählt): ETF: 2." in c.value
        for c in app.caption
    )
    app.radio(key=view.SCOPE_KEY).set_value(SCOPE_PORTFOLIO).run()
    assert names(app) == [
        "Demo-Aktie A",
        "Demo-Aktie Trend",
        "Demo-Aktie Wert",
        "Demo-Aktie Ziel",
    ]
    assert metrics(app)["Mit Modellwert"] == "4 von 4 (100 %)"
    app.radio(key=view.SCOPE_KEY).set_value(SCOPE_WATCHLIST).run()
    assert "Demo-Aktie A" in names(app) and len(names(app)) == 5
    assert metrics(app)["Mit Modellwert"] == "1 von 5 (20 %)"
    app.text_input(key=view.QUERY_KEY).set_value("krypto").run()
    assert names(app) == ["Demo-Krypto"]
    assert metrics(app)["Mit Modellwert"] == "0 von 1 (0 %)"
    app.text_input(key=view.QUERY_KEY).set_value("gibt es nicht").run()
    assert not app.dataframe and any("Keine Aktien" in i.value for i in app.info)
    assert metrics(app)["Mit Modellwert"] == "n. v."


def test_filter_by_model_value_and_sorting_keep_missing_values_last(demo):
    app = opened()
    app.selectbox(key=view.SHOW_KEY).set_value(SHOW_UNVALUED).run()
    assert "Demo-Aktie A" not in names(app) and len(names(app)) == 4
    app.selectbox(key=view.SHOW_KEY).set_value("Alle Einträge").run()
    app.selectbox(key=view.SORT_FIELD_KEY).set_value(SORT_BY_DISCOUNT).run()
    expected = [
        "Demo-Aktie Wert",
        "Demo-Aktie Ziel",
        "Demo-Aktie A",
        "Demo-Aktie Trend",
    ]
    for order in ("Absteigend", "Aufsteigend"):
        app.selectbox(key=view.SORT_ORDER_KEY).set_value(order).run()
        want = expected if order == "Absteigend" else list(reversed(expected))
        assert names(app)[:4] == want
        assert app.dataframe[0].value["Basis"].tolist()[4:] == ["n. v."] * 4


def test_excluded_products_are_explained_apart_from_the_stocks(demo):
    app = opened()
    assert "Ausgeschlossene Produktarten (2)" in expander_labels(app)
    excluded = next(e for e in app.expander if e.label.startswith("Ausgeschlossene"))
    text = " ".join(m.value for m in excluded.markdown) + " ".join(
        c.value for c in excluded.caption
    )
    assert "Demo-Fonds B" in text and "Demo-ETF DE" in text
    assert "keinen solchen Wert" in text
    assert "Demo-Fonds B" not in names(app)


def test_compact_cards_show_every_field_without_hover_or_table(demo):
    app = opened()
    app.radio(key=view.LAYOUT_KEY).set_value(view.LAYOUT_COMPACT).run()
    assert not app.dataframe and not app.exception
    text = " ".join(m.value for m in app.markdown)
    for expected in (
        "Modellwert Basis: 135,15 EUR",
        "Kursvergleich (Basis)",
        "Abrufalter:",
        "Fachliches Alter: Jahresabschluss bis 31.12.2025",
        "Annahmenstand: Version demo-assumptions-v1",
        "manuell ergänzt:",
        "Status: Annahmen fehlen",
        "Grund: Im Watchlist-Blatt fehlt eine vollständige Yahoo-Zuordnung",
    ):
        assert expected in text
    app.radio(key=view.LAYOUT_KEY).set_value(view.LAYOUT_TABLE).run()
    assert app.dataframe and "Bewertungsdetails ohne Hover (8)" in expander_labels(app)


def test_notes_list_every_stock_without_full_valuation(demo):
    app = opened()
    assert "Datenstatus & Hinweise (4)" in expander_labels(app)
    notes = next(e for e in app.expander if e.label.startswith("Datenstatus"))
    text = " ".join(m.value for m in notes.markdown)
    assert "Demo-Aktie US" in text and "Annahmen fehlen" in text
    assert "Demo-Aktie A" not in text  # fully valued


def test_detail_entry_opens_the_detail_view_and_consumes_the_requested_key(demo):
    app = opened()
    assert view.DETAIL_KEY not in app.session_state
    select = app.selectbox(key=view.DETAIL_SELECT_KEY)
    assert (
        len(select.options) == 6
    )  # verified stocks only: 4 valued, unsupported, no assumptions
    app.button(key=view.DETAIL_BUTTON_KEY).click().run()
    assert view.DETAIL_KEY not in app.session_state  # read and cleared (#80)
    assert app.session_state[view.DETAIL_OPEN_KEY] == DEMO_VALUED_ID
    assert app.subheader[1].value == "Details und Annahmen: Demo-Aktie A"
    assert not app.exception


def test_choices_survive_switching_areas_and_the_period_is_untouched(demo):
    app = new_app().run()
    before = app.session_state[COURSE_PERIOD_KEY]
    app = opened(app)
    app.text_input(key=view.QUERY_KEY).set_value("us").run()
    app.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    assert app.text_input(key=view.QUERY_KEY).value == "us"
    assert names(app) == ["Demo-Aktie US"]
    app.radio(key=AREA_RADIO_KEY).set_value("Depot").run()
    assert app.session_state[COURSE_PERIOD_KEY] == before
    assert app.subheader[0].value == "Kursentwicklung · Heute"


def test_valuation_area_uses_only_native_keyboard_operable_widgets(demo):
    app = opened()
    assert {w.label for w in app.radio} >= {"Ansicht", "Bestand", "Darstellung"}
    assert app.text_input(key=view.QUERY_KEY).label.startswith("Suche")
    assert not app.get("plotly_chart") and not app.get("html")


# --- directory snapshot --------------------------------------------------------------


def test_overview_matches_stored_rows_kpis_and_matrix(local, monkeypatch):
    """AC4: display the published valuation overview, KPIs and matrix."""
    from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
    from portfolio_dashboard.valuation_overview import sort_rows

    expected = SnapshotCoordinator(SnapshotSource.from_dir(local)).valuation_overview()

    def forbidden(*args, **kwargs):
        """Fail if the UI tries to rebuild figures or classifications."""
        raise AssertionError("Stored valuation overview was recomputed")

    for name in ("coverage", "build_valuation_trend_matrix"):
        monkeypatch.setattr(view, name, forbidden)
    app = opened()
    assert not app.exception and not app.error
    rows = [row for row in sort_rows(expected.rows) if row.considered]
    assert app.dataframe[0].value.to_dict("records") == [row.to_display_dict() for row in rows]
    assert metrics(app) == {
        "Betrachtete Aktien": str(expected.kpis.considered),
        "Mit Modellwert": expected.kpis.coverage_label,
        "Alle drei Szenarien": str(expected.kpis.complete),
        "Ohne Modellwert": str(expected.kpis.without),
    }
    assert all(
        f"**{cell.title} ({len(cell.entries)})**" in [m.value for m in app.markdown]
        for cell in expected.matrix.cells
    )
    assert "valuation.load" not in [b.key for b in app.button]


def test_missing_overview_has_a_snapshot_message(local):
    """Keep Fundamental usable before valuation results have been published."""
    from test_snapshot_source import _rewrite_core

    _rewrite_core(local, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'valuation'"))
    app = opened()
    assert not app.exception and not app.error and not app.dataframe
    assert "Bewertungsdaten fehlen im Snapshot." in [i.value for i in app.info]


def test_missing_detail_returns_to_the_stored_overview(local):
    """Allow another selection when the stored row has no matching detail payload."""
    from test_snapshot_source import _rewrite_core

    _rewrite_core(local, lambda conn: conn.execute(
        "DELETE FROM results WHERE scope = 'valuation' AND name = 'detail'",
    ))
    app = opened()
    app.button(key=view.DETAIL_BUTTON_KEY).click().run()
    assert not app.exception and app.dataframe
    assert view.DETAIL_OPEN_KEY not in app.session_state
    assert "Bewertungsdetails fehlen im Snapshot." in [item.value for item in app.warning]


def test_the_global_refresh_button_rereads_the_directory_snapshot(local):
    """Use the next published overview after the existing snapshot refresh."""
    from test_snapshot_source import _rewrite_core

    app = opened()
    assert app.dataframe
    _rewrite_core(local, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'valuation'"))
    app.button(key="dashboard.refresh").click().run()
    assert not app.exception and not app.dataframe
    assert "Bewertungsdaten fehlen im Snapshot." in [i.value for i in app.info]


def test_invalid_valuation_payload_shows_a_safe_message(local):
    """Report a corrupt stored result without exposing payload content."""
    from test_snapshot_source import _rewrite_core

    from portfolio_dashboard.snapshot_source import SNAPSHOT_UNAVAILABLE_MESSAGE

    _rewrite_core(local, lambda conn: conn.execute(
        "UPDATE results SET payload = 'synthetic-private-text' WHERE scope = 'valuation' AND name = 'overview'"
    ))
    app = opened()
    assert not app.exception and not app.dataframe
    assert SNAPSHOT_UNAVAILABLE_MESSAGE in [w.value for w in app.warning]
    assert all("synthetic-private-text" not in w.value for w in app.warning)


def test_touch_targets_and_wrapping_styles_apply_to_the_area(demo):
    app = opened()
    styles = " ".join(m.value for m in app.markdown)
    assert "min-height: 2.75rem" in styles and "flex-wrap: wrap" in styles


def test_all_analysis_subareas_and_valuation_overview_render_without_legacy_paths(
    demo, monkeypatch
):
    """AC1 (#213): render every analysis sub-area and Innerer Wert when fetch/load/signals raise."""
    from portfolio_dashboard.exploration.charts import TAB_GROUPS

    def forbidden(*args, **kwargs):
        raise AssertionError("Legacy fetch, fundamentals load or technical calculation called")

    monkeypatch.setattr("portfolio_dashboard.exploration.data.fetch", forbidden)
    monkeypatch.setattr("portfolio_dashboard.fundamentals_loader.FundamentalsLoader.load", forbidden)
    monkeypatch.setattr("portfolio_dashboard.technicals.technical_signals", forbidden)

    app = new_app().run()
    for tab, groups in TAB_GROUPS.items():
        app.radio(key=AREA_RADIO_KEY).set_value(tab).run()
        assert not app.exception, tab
        for group in groups:
            app.segmented_control(key=GROUP_KEYS[tab]).set_value(group).run()
            assert not app.exception, (tab, group)
            if group == VALUATION_AREA:
                assert app.dataframe and len(app.dataframe[0].value) == 8
            else:
                assert app.header


def test_dcf_calculate_runs_only_after_an_editor_draft_change(demo, monkeypatch):
    """AC2 (#213): stored overview/detail never call DCF; editing a draft previews it."""
    import portfolio_dashboard.dcf as dcf
    import portfolio_dashboard.valuation_detail as vd
    import portfolio_dashboard.valuation_detail_view as dv

    plural_calls = []
    single_calls = []
    real_plural = dcf.calculate_scenarios
    real_single = dcf.calculate_scenario
    real_vd_single = vd.calculate_scenario

    def spy_plural(*args, **kwargs):
        plural_calls.append(args)
        return real_plural(*args, **kwargs)

    def spy_single(*args, **kwargs):
        single_calls.append(args)
        return real_single(*args, **kwargs)

    def spy_vd_single(*args, **kwargs):
        single_calls.append(args)
        return real_vd_single(*args, **kwargs)

    monkeypatch.setattr(dcf, "calculate_scenarios", spy_plural)
    monkeypatch.setattr(dcf, "calculate_scenario", spy_single)
    monkeypatch.setattr(vd, "calculate_scenario", spy_vd_single)

    # Rendering the overview and opening the detail view must not invoke DCF.
    app = opened()
    assert not app.exception and app.dataframe
    assert plural_calls == [] and single_calls == []

    app.button(key=view.DETAIL_BUTTON_KEY).click().run()
    assert not app.exception
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    assert plural_calls == [] and single_calls == []

    # Switching scenarios without editing must still use stored snapshot values only.
    app.radio(key=dv.SCENARIO_KEY).set_value("Optimistisch").run()
    assert not app.exception
    assert plural_calls == [] and single_calls == []

    # Changing a draft field triggers DCF preview calculation.
    app.radio(key=dv.SCENARIO_KEY).set_value("Basis").run()
    app.text_input(key="valuation.edit.base.wacc").set_value("9").run()
    assert not app.exception
    assert metrics(app)["Wert je Aktie (Basis)"] != "135,15 EUR"
    assert plural_calls == []
    assert len(single_calls) >= 1
