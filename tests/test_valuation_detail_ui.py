"""Detail view «Innerer Wert» (#80): AppTests with invented data, offline.

All UI tests render from the demo snapshot (or directly via
``valuation_detail_view.render_detail`` with a snapshot ``ValuationDetail``).
Domain persistence tests exercise ``valuation_detail`` and
``ScenarioRepository`` directly. IP sockets are blocked.
"""

from dataclasses import replace
from decimal import Decimal

import pytest
from streamlit.testing.v1 import AppTest
from test_valuation_ui import clean_environment, names, opened

import portfolio_dashboard.valuation_detail as vd
import portfolio_dashboard.valuation_detail_view as dv
import portfolio_dashboard.valuation_view as view
from portfolio_dashboard.fundamentals_demo import DEMO_VALUED_ID
from portfolio_dashboard.intrinsic_models import Scenario

WACC = "valuation.edit.base.wacc"
GROWTH = "valuation.edit.base.growth"
CONFIRMED = "valuation.edit.base.confirmed"
PHASE = "valuation.edit.base.investment_phase"
PHASE_REASON = "valuation.edit.base.phase_reason"
SAVE = dv.SAVE_KEY


def _snapshot_detail_app(
    *,
    detail_key=DEMO_VALUED_ID,
    demo=False,
    on_submit=None,
    save_disabled=False,
    conflict_text=None,
    on_conflict_reload=None,
    mutate_detail=None,
):
    """Render ``dv.render_detail`` directly from the demo snapshot."""
    from portfolio_dashboard.snapshot_source import (
        SnapshotCoordinator,
        shared_demo_source,
    )

    coordinator = SnapshotCoordinator(shared_demo_source(), demo=True)
    overview = coordinator.valuation_overview()
    row = next(r for r in overview.rows if r.detail_key == detail_key)
    detail = coordinator.valuation_detail(detail_key)
    if mutate_detail is not None:
        detail = mutate_detail(detail)
    valuation_at = coordinator.valuation_at or coordinator.daily_at

    def page():
        import streamlit as st

        import portfolio_dashboard.valuation_detail_view as detail_view

        detail_view.render_detail(detail_view.DetailContext(
            row=st.session_state["_test.row"],
            stored=st.session_state["_test.detail"],
            now=st.session_state["_test.now"],
            on_close=lambda: st.session_state.__setitem__("_test.closed", True),
            demo=st.session_state["_test.demo"],
            on_submit_assumptions=st.session_state["_test.on_submit"],
            save_disabled=st.session_state["_test.save_disabled"],
            conflict_text=st.session_state["_test.conflict_text"],
            on_conflict_reload=st.session_state["_test.on_conflict_reload"],
        ))

    app = AppTest.from_function(page, default_timeout=30)
    app.session_state["_test.row"] = row
    app.session_state["_test.detail"] = detail
    app.session_state["_test.now"] = valuation_at
    app.session_state["_test.demo"] = demo
    app.session_state["_test.on_submit"] = on_submit
    app.session_state["_test.save_disabled"] = save_disabled
    app.session_state["_test.conflict_text"] = conflict_text
    app.session_state["_test.on_conflict_reload"] = on_conflict_reload
    return app.run()


def _demo_detail_data(detail_key=DEMO_VALUED_ID):
    """Return ``(detail, valuation_at)`` from the bundled demo snapshot."""
    from portfolio_dashboard.snapshot_source import (
        SnapshotCoordinator,
        shared_demo_source,
    )

    coordinator = SnapshotCoordinator(shared_demo_source(), demo=True)
    return coordinator.valuation_detail(detail_key), coordinator.valuation_at or coordinator.daily_at


def open_detail(app=None, label="Demo-Aktie A"):
    if app is None:
        app = opened()
    select = app.selectbox(key=view.DETAIL_SELECT_KEY)
    index = next(i for i, o in enumerate(select.options) if o.startswith(label))
    select.select_index(index)
    app.button(key=view.DETAIL_BUTTON_KEY).click().run()
    assert not app.exception
    return app


def metrics(app):
    return {m.label: m.value for m in app.metric}


def text(app):
    return " ".join(
        [m.value for m in app.markdown]
        + [c.value for c in app.caption]
        + [i.value for i in app.info]
        + [w.value for w in app.warning]
        + [e.value for e in app.error]
        + [s.value for s in app.success]
    )


def base_table(app, first_cell):
    return next(t.value for t in app.table if first_cell in t.value.index)


@pytest.fixture
def demo(monkeypatch):
    clean_environment(monkeypatch)
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", "Synthetic!A1:J400")


# --- opening and closing ------------------------------------------------------------------


def test_detail_opens_from_the_overview_and_consumes_the_requested_key(demo):
    app = opened()
    assert view.DETAIL_KEY not in app.session_state
    app.button(key=view.DETAIL_BUTTON_KEY).click().run()
    assert view.DETAIL_KEY not in app.session_state  # read and cleared
    assert app.session_state[view.DETAIL_OPEN_KEY] == DEMO_VALUED_ID
    assert [s.value for s in app.subheader] == [
        "Innerer Wert",
        "Details und Annahmen: Demo-Aktie A",
        "Historische Geschäftszahlen",
        "Manuelle Ergänzungen und Normalisierungen",
        "Zukunftsannahmen",
        "Rechenweg",
        "Sensitivität: WACC und Wachstum",
        "Modellgrenzen",
    ]
    assert not app.dataframe  # the overview is not drawn behind the detail view


def test_open_detail_keeps_draft_across_sub_area_and_tab_changes(demo):
    """Navigating through analysis and Depot retains the open security and its draft."""
    app = open_detail(opened())
    app.text_input(key=WACC).set_value("9").run()
    group_key = "exploration.group.fundamental"
    app.segmented_control(key=group_key).set_value("Geschäft").run()
    app.radio(key="_dashboard.area").set_value("Depot").run()
    app.radio(key="_dashboard.area").set_value("Fundamental").run()
    app.segmented_control(key=group_key).set_value("Innerer Wert").run()
    assert not app.exception
    assert app.session_state[view.DETAIL_OPEN_KEY] == DEMO_VALUED_ID
    assert app.text_input(key=WACC).value == "9"


def test_back_returns_to_the_overview_and_drops_unsaved_input(demo):
    app = open_detail(opened())
    app.text_input(key=WACC).set_value("9").run()
    assert WACC in app.session_state
    app.button(key=dv.BACK_KEY).click().run()
    assert view.DETAIL_OPEN_KEY not in app.session_state
    assert WACC not in app.session_state
    assert app.dataframe and names(app)[0] == "Demo-Aktie A"
    app = open_detail(app)
    assert app.text_input(key=WACC).value == "10"  # back to the stored value


def test_demo_detail_says_that_everything_is_invented(demo):
    app = open_detail(opened())
    assert "erfunden (synthetisch)" in text(app)
    assert "kein Kauf- oder Verkaufssignal" in text(app)
    assert "Konfidenzintervall" in text(app)


# --- reading: history, sources, calculation path, sensitivity ----------------------------


def test_history_sources_and_future_assumptions_are_separate_sections(demo):
    app = open_detail(opened())
    history = base_table(app, "EBIT")
    assert list(history.columns) == [
        "GJ bis 31.12.2022",
        "GJ bis 31.12.2023",
        "GJ bis 31.12.2024",
        "GJ bis 31.12.2025",
    ]
    assert history.loc["EBIT"].tolist()[-1] == "150,00"
    assert history.loc["Steuersatz"].tolist()[0] == "20,00 % *"  # manual, marked
    labels = [e.label for e in app.expander]
    assert any(label.startswith("Quellen und Perioden aller Werte") for label in labels)
    sources = next(
        e for e in app.expander if e.label.startswith("Quellen und Perioden")
    )
    joined = " ".join(m.value for m in sources.markdown)
    assert "Geschäftsjahr 01.01.2025–31.12.2025" in joined
    assert "Anbieter yfinance, Zeile" in joined
    assert "manuell, Quelle:" in joined and "Original: fehlt" in joined
    subheaders = [s.value for s in app.subheader]
    assert subheaders.index("Historische Geschäftszahlen") < subheaders.index(
        "Zukunftsannahmen"
    )


def test_calculation_path_matches_the_documented_reference(demo):
    app = open_detail(opened())
    assert metrics(app) == {
        "Wert je Aktie (Basis)": "135,15 EUR",
        "Zielpreis": "108,12 EUR",
        "Terminalwertanteil": "73,89 %",
    }
    years = base_table(app, "= FCFF")
    assert years.loc["= FCFF"].tolist() == [
        "80,00",
        "88,00",
        "96,00",
        "104,00",
        "112,00",
    ]
    assert years.loc["Barwert"].tolist()[0] == "72,73"
    bridge = base_table(app, "= Wert des Eigenkapitals der Stammaktionäre")
    assert (
        bridge.loc["= Wert des Eigenkapitals der Stammaktionäre"].iloc[0] == "1.351,50"
    )
    shown = text(app)
    assert "unverändert" in shown  # nothing edited: stored state
    assert "Terminalwertanteil" in shown


def test_other_scenarios_calculate_their_own_documented_values(demo):
    app = open_detail(opened())
    for label, expected in (
        ("Vorsichtig", "106,98 EUR"),
        ("Optimistisch", "192,86 EUR"),
    ):
        app.radio(key=dv.SCENARIO_KEY).set_value(label).run()
        assert metrics(app)[f"Wert je Aktie ({label})"] == expected


def test_terminal_dominance_and_model_limits_are_visible(demo):
    app = open_detail(opened())
    app.radio(key=dv.SCENARIO_KEY).set_value("Optimistisch").run()
    assert metrics(app)["Terminalwertanteil"] == "80,58 %"
    assert any("Terminalwertdominanz" in w.value for w in app.warning)
    shown = text(app)
    assert "keine sichere Prognose" in shown
    assert "kein Konfidenzintervall" in shown
    assert "Analystenziele" in shown


def test_sensitivity_is_compact_and_explains_invalid_combinations(demo):
    app = open_detail(opened())
    grid = base_table(app, "WACC 10,00 %")
    assert grid.shape == (5, 5)
    assert grid.loc["WACC 10,00 %", "g 2,00 %"] == "135,15 ●"
    app.text_input(key=WACC).set_value("4").run()  # draft preview with a low WACC
    app.selectbox(key=dv.SENS_WACC_KEY).select_index(2)
    app.selectbox(key=dv.SENS_GROWTH_KEY).select_index(2).run()
    wide = base_table(app, "WACC 4,00 %")
    cells = [c for row in wide.values.tolist() for c in row]
    assert any(c.startswith("n. v. (") for c in cells)
    assert any("g ≥ WACC" in c.value or "g < 0" in c.value for c in app.markdown)


# --- editing: preview, save, versions ----------------------------------------------------


def test_changing_an_assumption_updates_the_preview_but_stores_nothing(demo, monkeypatch):
    """AC4: a valid changed draft is calculated without an object read or write."""
    from portfolio_dashboard.snapshot_source import SnapshotSource

    build = vd.build_assumptions
    calculate = vd.preview_calculation
    builds = []
    calls = []

    def build_draft(form, *args, **kwargs):
        """Track whether the editor rebuilds assumptions from a saved form."""
        builds.append(form.text("wacc"))
        return build(form, *args, **kwargs)

    def preview(document, draft):
        """Detect recalculation of an unchanged stored scenario."""
        calls.append(draft.wacc)
        return calculate(document, draft)

    monkeypatch.setattr(vd, "build_assumptions", build_draft)
    monkeypatch.setattr(vd, "preview_calculation", preview)
    app = open_detail(opened())
    coordinator = app.session_state["demo.coordinator"]
    before = coordinator.valuation_detail(DEMO_VALUED_ID)
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    assert builds == calls == []

    def forbidden(*args, **kwargs):
        """A draft edit must never load another object."""
        raise AssertionError("Draft edit attempted a snapshot object read")

    monkeypatch.setattr(SnapshotSource, "read_object", forbidden)
    app.text_input(key=WACC).set_value("9").run()
    assert not app.exception
    value = metrics(app)["Wert je Aktie (Basis)"]
    assert value != "135,15 EUR"
    assert "Nicht gespeicherte Änderungen" in text(app)
    assert "Vorschau (nicht gespeichert" in text(app)
    assert builds == ["9"]
    assert calls == [Decimal("0.09")]
    assert coordinator.valuation_detail(DEMO_VALUED_ID) == before
    assert app.button(key=SAVE).disabled is True
    assert "Demo-Modus" in text(app)
    grid = base_table(app, "WACC 9,00 %")
    assert grid.loc["WACC 9,00 %", "g 2,00 %"].startswith(value.split(" ")[0])


def test_unrelated_publication_preserves_the_valuation_stand(tmp_path, monkeypatch):
    """Keep the saved data timestamp and draft basis when an unrelated run publishes."""
    from test_snapshot_source import (
        _configure_local_dir,
        _copy_demo_snapshot,
        _load_manifest,
        _write_manifest,
    )

    clean_environment(monkeypatch)
    directory = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, directory)
    manifest = _load_manifest(directory)
    manifest["generated_at"] = "2027-01-03T08:00:00+00:00"
    _write_manifest(directory, manifest)

    app = opened()
    assert "Bewertungsstand: 23.10.2026, 12:00 UTC" in text(app)
    app = open_detail(app)
    assert "Bewertungsstichtag (t = 0): 23.10.2026" in text(app)
    app.text_input(key=WACC).set_value("9").run()
    assert metrics(app)["Wert je Aktie (Basis)"] != "135,15 EUR"


def test_previous_schema_keeps_stored_detail_visible(tmp_path, monkeypatch):
    """Render a previous-schema result whose editor document was never exported."""
    from test_snapshot_source import (
        SNAPSHOT_SCHEMA,
        _configure_local_dir,
        _copy_demo_snapshot,
        _rewrite_core,
    )

    clean_environment(monkeypatch)
    directory = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, directory)
    _rewrite_core(directory, lambda conn: conn.execute(
        "UPDATE results SET payload = json_remove(payload, '$.document', "
        "'$.scenarios[0].target_price', '$.scenarios[1].target_price', '$.scenarios[2].target_price') "
        "WHERE scope = 'valuation' AND key = ? AND name = 'detail'",
        (DEMO_VALUED_ID,),
    ), schema=SNAPSHOT_SCHEMA - 1)
    app = open_detail(opened())
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    assert metrics(app)["Zielpreis"] == "108,12 EUR"
    assert not app.text_input
    assert any("Editor benötigt einen aktuellen Szenariostand" in item.value for item in app.info)


def test_explicit_save_creates_a_new_revision_and_reopening_keeps_it(demo):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    app.text_input(key=WACC).set_value("9").run()
    new_value = metrics(app)["Wert je Aktie (Basis)"]
    assert new_value != "135,15 EUR"
    app.button(key=SAVE).click().run()
    assert not app.exception and not app.error
    assert len(submitted) == 1
    document, base_revision = submitted[0]
    assert base_revision == 1 and document.revision == 1
    saved = document.scenario(Scenario.BASE).assumptions
    assert str(saved.wacc) == "0.09" and saved.version == "a2"
    assert saved.confirmed_at is not None and saved.inputs == document.inputs
    # The other scenario keeps its previous version.
    assert (
        document.scenario(Scenario.CAUTIOUS).assumptions.version
        == "demo-assumptions-v1"
    )
    # Re-opening with the newly saved snapshot detail shows the new value unchanged.
    stored_doc = replace(document, revision=base_revision + 1)
    reopened = _snapshot_detail_app(
        mutate_detail=lambda detail: replace(detail, document=stored_doc, revision=stored_doc.revision)
    )
    assert reopened.text_input(key=WACC).value == "9"


def test_save_drops_the_loaded_state_and_reads_it_again(demo):
    reloaded = []
    app = _snapshot_detail_app(
        conflict_text="Daten wurden geändert.",
        on_conflict_reload=lambda: reloaded.append(True),
    )
    app.text_input(key=WACC).set_value("9").run()
    assert app.text_input(key=WACC).value == "9"
    app.button(key=dv.CONFLICT_RELOAD_KEY).click().run()
    assert reloaded == [True]
    # Reload cleared the draft and re-seeded the editor from the stored value.
    assert app.text_input(key=WACC).value == "10"


def test_invalid_input_is_explained_at_the_field_and_nothing_is_stored(demo):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    app.text_input(key=WACC).set_value("abc")
    app.text_input(key=GROWTH).set_value("10").run()
    shown = text(app)
    assert "Fehler:" in shown
    assert "Keine gültige Zahl" in shown
    assert "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind" in shown
    # Stored snapshot remains shown unchanged; draft preview is not computed.
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    app.button(key=SAVE).click().run()
    assert "Nicht gespeichert" in text(app)
    assert submitted == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("valuation.edit.base.wacc", "0", "größer als 0"),
        ("valuation.edit.base.growth", "12", "unter dem WACC"),
        ("valuation.edit.base.y1.tax", "100", "unter 100 %"),
        ("valuation.edit.base.y2.capex", "-3", "positiver Betrag"),
        ("valuation.edit.base.margin", "100", "unter 100 %"),
        ("valuation.edit.base.t.capex", "40", "Netto-Reinvestition"),
        ("valuation.edit.base.rationale", "", "Begründung"),
    ],
)
def test_each_invalid_field_gets_its_own_message(demo, field, value, message):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    widget = (
        app.text_area(key=field)
        if field.endswith("rationale")
        else app.text_input(key=field)
    )
    widget.set_value(value).run()
    if not value:
        app.button(key=SAVE).click().run()
    assert message in text(app)
    assert "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind" in text(app)
    app.button(key=SAVE).click().run()
    assert submitted == []


def test_unconfirmed_assumptions_save_but_give_no_value_in_the_overview(demo):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    app.checkbox(key=CONFIRMED).set_value(False).run()
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"  # preview arithmetic
    assert "Annahmen noch nicht bestätigt" in text(app)
    app.button(key=SAVE).click().run()
    assert len(submitted) == 1
    doc, _ = submitted[0]
    assert doc.scenario(Scenario.BASE).assumptions.confirmed_at is None
    assert vd.blocking_texts(doc.issues_for(Scenario.BASE))


def test_unconfirmed_calculation_is_always_a_preview_never_a_saved_value(demo):
    app = _snapshot_detail_app()
    app.checkbox(key=CONFIRMED).set_value(False).run()
    shown = text(app)
    assert "Vorschau (nicht gespeichert, rechnerisch als bestätigt behandelt" in shown
    assert "gespeichert kein Wert in der Übersicht" in shown
    assert "Gespeichert (Revision 1): Wert je Aktie 135,15 EUR" in shown


def test_investment_phase_needs_a_reason_before_calculation_and_saves_it(demo):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    assert not app.checkbox(key=PHASE).value
    app.checkbox(key=PHASE).check().run()
    assert "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind" in text(app)
    app.button(key=SAVE).click().run()
    assert "Nicht gespeichert" in text(app)
    assert "Bitte eine kurze Begründung angeben." in text(app)
    assert submitted == []
    app.text_area(key=PHASE_REASON).set_value("Rechenzentrumsausbau").run()
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    app.button(key=SAVE).click().run()
    assert not app.exception and not app.error
    assert len(submitted) == 1
    saved = submitted[0][0].scenario(Scenario.BASE).assumptions
    assert saved.investment_phase_reason == "Rechenzentrumsausbau"


def test_investment_phase_values_negative_history_and_shows_the_reason(demo):
    million = Decimal(1_000_000)

    def make_negative(detail):
        report = detail.fundamentals.report_set
        bad_report = replace(
            report,
            # High capex makes historical FCFF negative while EBIT stays positive.
            observations=tuple(
                replace(obs, value=200 * million)
                if obs.field.value == "capex" and obs.period and obs.period.end.year == 2025
                else obs
                for obs in report.observations
            ),
        )
        return replace(
            detail,
            fundamentals=replace(detail.fundamentals, report_set=bad_report),
            document=replace(detail.document, originals=bad_report),
        )

    app = _snapshot_detail_app(mutate_detail=make_negative)
    app.checkbox(key=PHASE).check().run()
    app.text_area(key=PHASE_REASON).set_value("Rechenzentrumsausbau").run()
    assert not app.exception
    assert metrics(app)["Wert je Aktie (Basis)"] == "135,15 EUR"
    assert (
        "Investitionsphase: negativer historischer Cashflow zugelassen. "
        "Grund: Rechenzentrumsausbau"
    ) in [i.value for i in app.info]
    assert "FCFF in einem Historienjahr nicht positiv" not in text(app)


def test_the_scenario_choice_survives_a_save(demo):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    app.radio(key=dv.SCENARIO_KEY).set_value("Vorsichtig").run()
    key = "valuation.edit.cautious.wacc"
    current = Decimal(app.text_input(key=key).value.replace(",", "."))
    app.text_input(key=key).set_value(str(current + 1)).run()
    app.button(key=SAVE).click().run()
    assert not app.exception and not app.error
    assert len(submitted) == 1 and submitted[0][1] == 1
    assert app.radio(key=dv.SCENARIO_KEY).value == "Vorsichtig"


def test_invalid_draft_still_shows_the_stored_states_model_limits(demo):
    app = open_detail(opened())
    app.radio(key=dv.SCENARIO_KEY).set_value("Optimistisch").run()
    assert any("Terminalwertdominanz" in c.value for c in app.markdown)
    app.text_input(key="valuation.edit.optimistic.wacc").set_value("abc").run()
    assert metrics(app)["Wert je Aktie (Optimistisch)"] == "192,86 EUR"
    assert any("Terminalwertdominanz" in c.value for c in app.markdown)


def test_sensitivity_steps_do_not_trigger_the_widget_default_warning(demo, caplog):
    caplog.set_level("WARNING")
    app = open_detail(opened())
    app.selectbox(key=dv.SENS_WACC_KEY).select_index(2).run()
    assert not app.exception
    assert app.selectbox(key=dv.SENS_WACC_KEY).index == 2
    assert not [r for r in caplog.records if "default value" in r.getMessage()]


def test_capex_helper_inserts_a_value_the_form_accepts(demo):
    app = open_detail(opened())
    app.text_input(key="valuation.edit.base.y5.ebit").set_value("100")
    app.text_input(key="valuation.edit.base.y5.tax").set_value("20")
    app.text_input(key=GROWTH).set_value("2")
    app.text_input(key="valuation.edit.base.roic").set_value("13")
    app.text_input(key="valuation.edit.base.t.da").set_value("10")
    app.text_input(key="valuation.edit.base.t.dnwc").set_value("0").run()
    app.button(key=dv.COPY_CAPEX_KEY).click().run()
    assert not app.exception
    value = app.text_input(key="valuation.edit.base.t.capex").value
    assert len(value.split(",")[-1]) <= vd.MAX_FRACTION_DIGITS
    vd.parse_number(value)  # accepted by the form's own parser
    assert "Nachkommastellen" not in text(app)


def test_competing_editors_get_a_conflict_instead_of_a_lost_update(demo):
    reloaded = []
    app = _snapshot_detail_app(
        conflict_text="Daten wurden geändert. Bitte neu laden.",
        on_conflict_reload=lambda: reloaded.append(True),
    )
    app.text_input(key=WACC).set_value("9").run()
    assert "Daten wurden geändert" in text(app)
    assert app.text_input(key=WACC).value == "9"  # input stays visible
    app.button(key=dv.CONFLICT_RELOAD_KEY).click().run()
    assert reloaded == [True]
    assert app.text_input(key=WACC).value == "10"


# --- manual supplements and normalizations (module tests) ------------------------------


def test_manual_normalization_needs_reason_and_source_and_keeps_the_original():
    detail, now = _demo_detail_data()
    doc = detail.document
    item = next(
        i for i in vd.manual_items(doc)
        if i.original.field.value == "ebit" and i.original.period.end.year == 2025
    )
    manual, errors = vd.build_manual(doc, item, vd.ManualForm("155", "", "", False, False), now=now)
    assert manual is None
    assert "Begründung" in errors["reason"]
    assert "Quellenhinweis" in errors["source"]
    manual, errors = vd.build_manual(
        doc, item, vd.ManualForm("155", "Einmalertrag bereinigt (erfunden)", "Beleg 7 (erfunden)", True, False),
        now=now,
    )
    assert not errors and manual is not None
    updated = vd.add_manual(doc, manual, now)
    stored_manual = next(m for m in updated.manual_values if m.adjustment.original.field.value == "ebit")
    assert stored_manual.adjustment.original.value == Decimal(150_000_000)
    assert stored_manual.adjustment.replacement.value == Decimal(155_000_000)
    assert stored_manual.purpose.value == "normalization"


def test_reset_restores_the_automatic_source_and_marks_assumptions_for_review():
    detail, now = _demo_detail_data()
    doc = detail.document
    manual = next(
        m for m in doc.manual_values
        if m.adjustment.original.field.value == "operating_tax_rate"
        and m.adjustment.original.period.end.year == 2022
    )
    updated = vd.reset_manual(doc, manual, now)
    assert len(updated.manual_values) == len(doc.manual_values) - 1
    assert any(i.blocking for i in updated.issues_for(Scenario.BASE))


def test_provider_suggestions_are_hints_and_never_adopted(demo):
    app = open_detail(opened())
    assert "Manuelle Ergänzungen und Normalisierungen" in [s.value for s in app.subheader]
    # Snapshot detail renders saved manual values read-only without manual editor inputs.
    assert not any(w.key.startswith("valuation.manual.") for w in app.text_input)
    assert not any(w.key.startswith("valuation.manual.") for w in app.text_area)


# --- a security without stored assumptions -----------------------------------------------


def test_security_without_assumptions_starts_empty_and_never_invents_values(demo):
    app = open_detail(opened(), label="Demo-Aktie US")
    shown = text(app)
    assert "noch keine Annahmen gespeichert" in shown
    assert not app.metric
    assert app.text_input(key=WACC).value == ""
    assert "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind" in shown
    # The open data points are named, not hidden.
    assert "Offene Punkte und Hinweise zur Datenbasis" in " ".join(e.label for e in app.expander)
    opened_points = next(e for e in app.expander if e.label.startswith("Offene Punkte"))
    points = " ".join(m.value for m in opened_points.markdown)
    assert "Operativer Steuersatz" in points
    assert "EBIT-Definition noch nicht bestätigt" in " ".join(
        m.value for m in opened_points.markdown
    )
    assert not app.session_state["demo.coordinator"].valuation_detail("DEMO-FUNDAMENTALS-C").scenarios


def test_first_save_for_a_new_security_creates_revision_one_with_a_gap_state(demo):
    submitted = []
    app = _snapshot_detail_app(
        detail_key="DEMO-FUNDAMENTALS-C",
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev)),
    )
    prefix = "valuation.edit.base."
    for field_id, value in _base_values().items():
        key = prefix + field_id
        if field_id.endswith("rationale"):
            app.text_area(key=key).set_value(value)
        else:
            app.text_input(key=key).set_value(value)
    app.run()
    assert not app.exception
    app.checkbox(key=CONFIRMED).check().run()
    app.button(key=SAVE).click().run()
    assert not app.exception and not app.error
    assert len(submitted) == 1
    document, base_revision = submitted[0]
    assert base_revision == 0 and document.revision == 0
    assert document.scenario(Scenario.BASE) is not None
    assert document.scenario(Scenario.CAUTIOUS) is None
    assert any(i.blocking for i in document.issues_for(Scenario.BASE))


def _base_values():
    result = {}
    for n, ebit in enumerate((160, 170, 180, 190, 200), 1):
        result.update(
            {
                f"y{n}.ebit": str(ebit),
                f"y{n}.tax": "20",
                f"y{n}.da": "20",
                f"y{n}.capex": "48",
                f"y{n}.dnwc": "20",
            }
        )
    result.update(
        {
            "wacc": "10",
            "growth": "2",
            "roic": "10",
            "t.da": "20",
            "t.capex": "52,64",
            "t.dnwc": "0",
            "rationale": "erfunden",
            "t.rationale": "erfunden",
        }
    )
    return result


def test_unsupported_security_explains_why_there_is_no_editor(demo):
    app = open_detail(opened(), label="Demo-Aktie NYSE")
    assert any("keine verwertbaren Fundamentaldaten" in w.value for w in app.warning)
    assert not app.text_input


# --- privacy, keyboard, mobile ------------------------------------------------------------


def test_private_texts_never_reach_logs_or_output(demo, caplog, capsys):
    submitted = []
    app = _snapshot_detail_app(
        on_submit=lambda doc, base_rev: submitted.append((doc, base_rev))
    )
    app.text_area(key="valuation.edit.base.rationale").set_value("geheimer-grund-4711").run()
    with caplog.at_level("DEBUG"):
        app.button(key=SAVE).click().run()
    out = capsys.readouterr()
    for channel in (caplog.text, out.out, out.err):
        assert "4711" not in channel


def test_editor_uses_only_native_labelled_keyboard_widgets_with_units(demo):
    app = open_detail(opened())
    assert not app.get("plotly_chart") and not app.get("html")
    labels = [w.label for w in app.text_input]
    assert "WACC (Kapitalkostensatz) (%)" in labels
    assert "Jahr 1: EBIT (Mio. EUR)" in labels
    assert "Jahr 3: Operativer Steuersatz (%)" in labels
    assert "Folgejahr: Investitionen (Capex) (Mio. EUR)" in labels
    assert all(label for label in labels)
    expanders = " ".join(e.label for e in app.expander)
    assert "Felder und Einheiten erklärt" in expanders
    explained = next(
        e for e in app.expander if e.label == "Felder und Einheiten erklärt"
    )
    body = " ".join(m.value for m in explained.markdown)
    assert "Operativer Steuersatz" in body and "ROIC" in body and "FCFF" in body
    assert app.date_input and app.date_input[0].label.startswith(
        "Das erste Prognosejahr"
    )
    assert all(w.disabled for w in app.button if w.key == SAVE)


def test_ui_text_has_no_buy_sell_or_analyst_target_wording(demo):
    shown = text(open_detail(opened())).lower()
    for forbidden in (
        "kaufen",
        "verkaufen",
        "kaufempfehlung",
        "unterbewertet",
        "kursziel",
    ):
        assert forbidden not in shown


# --- wiring: the protected store, owner/loopback rules ------------------------------------------


def test_production_wiring_saves_through_the_protected_store_only_on_loopback(
    monkeypatch, tmp_path
):
    import streamlit as st

    from portfolio_dashboard.fundamentals_demo import (
        demo_fundamentals_loader,
        demo_registry,
    )
    from portfolio_dashboard.private_store import PrivateDatabase, PrivateStorageError
    from portfolio_dashboard.scenarios import ScenarioConflict, ScenarioRepository

    clean_environment(monkeypatch)
    for key, value in {
        "PORTFOLIO_MODE": "local",
        "PORTFOLIO_SHEET_ID": "synthetic-source-id",
        "PORTFOLIO_SHEET_RANGE": "'Synthetic tab'!A1:M10",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/nonexistent/synthetic-credential.json",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PORTFOLIO_PRIVATE_DATA_DIR", str(tmp_path / "private"))
    address = {"value": "127.0.0.1"}
    original = st.get_option
    monkeypatch.setattr(
        st,
        "get_option",
        lambda key: address["value"] if key == "server.address" else original(key),
    )
    loader = demo_fundamentals_loader()
    instrument = next(
        listing.instrument
        for listing in demo_registry()
        if listing.instrument.instrument_id == DEMO_VALUED_ID
    )
    entry = loader.load([instrument]).entry(instrument)
    repository = ScenarioRepository(PrivateDatabase())

    document = vd.new_document(entry.report_set, _demo_detail_data()[1])
    saved = repository.save(document)
    assert saved.revision == 1
    assert repository.get(entry.identity) == saved
    assert (tmp_path / "private" / "private.sqlite3").exists()

    with pytest.raises(ScenarioConflict):
        repository.save(document)

    address["value"] = "0.0.0.0"
    for call in (
        lambda: repository.save(saved),
        lambda: repository.get(entry.identity),
    ):
        with pytest.raises(PrivateStorageError) as error:
            call()
        assert error.value.code == "local"


def test_saving_a_storage_failure_shows_the_fixed_message_and_keeps_the_input(demo):
    def failing(document, base_revision):
        import streamlit as st

        st.error("Nicht gespeichert. Private Datenbank wird gerade verwendet.")

    app = _snapshot_detail_app(on_submit=failing)
    app.text_input(key=WACC).set_value("9").run()
    app.button(key=SAVE).click().run()
    assert not app.exception
    assert any("Private Datenbank wird gerade verwendet" in e.value for e in app.error)
    assert "Nicht gespeichert" in " ".join(e.value for e in app.error)
    assert app.text_input(key=WACC).value == "9"


# --- a new report ---------------------------------------------------------------------------


def test_a_new_report_blocks_editing_until_it_is_adopted_and_then_flags_everything(
    demo,
):
    def make_stale(detail):
        newer = replace(detail.fundamentals.report_set, input_version="newer-report")
        return replace(
            detail,
            fundamentals=replace(detail.fundamentals, report_set=newer),
        )

    app = _snapshot_detail_app(mutate_detail=make_stale)
    assert not app.exception
    assert not app.text_input and not app.text_area
    assert any("Editor benötigt einen aktuellen Szenariostand" in i.value for i in app.info)


@pytest.mark.parametrize(
    "case", ["both", "edgar_failed", "control_failed", "control_cached"]
)
def test_edgar_detail_displays_actual_reconciliation_or_failure(demo, case):
    """``_render_source_check`` displays the stored reconciliation or failure."""
    from test_edgar import http_error
    from test_fundamentals_loader import (
        DAY,
        Clock,
        build,
        edgar_facts,
        edgar_provider,
        failed,
        instrument,
        us_subject,
        usd_control,
    )

    subject = us_subject()
    clock = Clock()
    payload = http_error(404) if case == "edgar_failed" else edgar_facts()
    edgar, _, _ = edgar_provider(clock, payload)
    control = failed() if case == "control_failed" else usd_control()
    loader, _, _ = build(subject, script=(control, failed()), clock=clock, edgar=edgar)
    item = instrument(subject)
    loaded = loader.load([item]).entry(item)

    if case == "control_cached":
        clock.advance(DAY)
        loaded = loader.load([item]).entry(item)

    def page():
        import streamlit as st

        import portfolio_dashboard.valuation_detail_view as detail_view

        detail_view._render_source_check(st.session_state["_test.entry"])

    app = AppTest.from_function(page, default_timeout=30)
    app.session_state["_test.entry"] = loaded
    app.run()
    assert not app.exception
    shown = text(app)
    if case == "edgar_failed":
        assert "SEC EDGAR nicht verfügbar (empty). Datenbasis yfinance." in shown
        assert "source_mismatch_ebit" not in shown
    elif case == "control_failed":
        assert "Datenbasis SEC EDGAR. yfinance-Vergleichsdaten fehlen." in shown
    else:
        expected = (
            "Vergleichswerte aus einem früheren yfinance-Abruf."
            if case == "control_cached"
            else "Vergleichswerte von yfinance."
        )
        assert f"Datenbasis SEC EDGAR. {expected}" in shown
        assert vd.markdown_text("source_mismatch_ebit") in shown
        assert "EDGAR 180,00 Mio. USD" in shown
        assert "yfinance 150,00 Mio. USD" in shown
        assert "16,67 %" in shown
