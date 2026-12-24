"""Streamlit detail view of one security «Innerer Wert» (M8-11, #80).

Displays the stored history, saved manual supplements, calculation path,
sensitivity grid and model limits from the snapshot. Unsaved drafts entered in
the scenario editor are validated with ``valuation_detail`` and previewed with
``dcf`` without writing to disk; saving queues a new revision through
``DetailContext.on_submit_assumptions``. No buy/sell signal, no default
financial value.

Unsaved input lives in widget state under the prefixes below. It is retained while
other scenarios or sections are edited and dropped when the view is left or when
another revision is loaded.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from portfolio_dashboard import handbook_view
from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.fundamentals_loader import FundamentalsEntry
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.request_client import DEMO_SAVE_DISABLED_NOTE
from portfolio_dashboard.scenarios import ScenarioDocument
from portfolio_dashboard.valuation_detail import markdown_text
from portfolio_dashboard.valuation_overview import OverviewRow
from portfolio_dashboard.valuation_snapshot import (
    ScenarioDetail,
    ValuationDetail,
    editable_document,
    source_check_lines,
)

EDIT_PREFIX = "valuation.edit."
SENS_PREFIX = "valuation.sens."
DRAFT_PREFIXES = (EDIT_PREFIX, SENS_PREFIX)
SEED_KEY = "valuation.draft_seed"
NOTICE_KEY = "valuation.notice"
CONFLICT_RELOAD_KEY = "valuation.conflict_reload"
BACK_KEY = "valuation.detail_back"
SCENARIO_KEY = EDIT_PREFIX + "scenario"
ACTION_PREFIX = "valuation.act."
SAVE_KEY = ACTION_PREFIX + "save"
COPY_CAPEX_KEY = ACTION_PREFIX + "copy_capex"
SENS_WACC_KEY = SENS_PREFIX + "wacc_step"
SENS_GROWTH_KEY = SENS_PREFIX + "growth_step"

LEAVE_TEXT = (
    "Nicht gespeicherte Eingaben gehen beim Verlassen der Detailansicht verloren."
)


@dataclass(frozen=True, slots=True, repr=False)
class DetailContext:
    """What the detail view needs from the overview run."""

    row: OverviewRow
    stored: ValuationDetail
    now: datetime
    on_close: Callable[[], None]
    demo: bool = False
    on_submit_assumptions: Callable[[ScenarioDocument, int], None] | None = None
    save_disabled: bool = False
    conflict_text: str | None = None
    on_conflict_reload: Callable[[], None] | None = None


# --- state ---------------------------------------------------------------------------


def _drop_draft_inputs() -> None:
    """Delete the unsaved input; the chosen scenario tab is a view choice and stays."""
    for key in list(st.session_state):
        if (
            isinstance(key, str)
            and key.startswith(DRAFT_PREFIXES)
            and key != SCENARIO_KEY
        ):
            del st.session_state[key]


def clear_drafts() -> None:
    """Drop every unsaved input of the detail view (leaving, reloading)."""
    _drop_draft_inputs()
    st.session_state.pop(SEED_KEY, None)


def retain_drafts() -> None:
    """Streamlit drops widgets that are not drawn; keep the unsaved input.

    Covers the other scenarios of the open detail view and runs of other views,
    such as the Handbuch reached through a hint, so «Zurück» finds the input.
    """
    for key in list(st.session_state):
        if isinstance(key, str) and key.startswith(DRAFT_PREFIXES):
            st.session_state[key] = st.session_state[key]


def _seed(doc: ScenarioDocument) -> None:
    """New drafts whenever the stored basis changes (another revision, report, data)."""
    seed = (
        doc.inputs.instrument_id,
        doc.revision,
        doc.data_version,
        doc.originals.input_version,
    )
    if st.session_state.get(SEED_KEY) != seed:
        _drop_draft_inputs()
        st.session_state[SEED_KEY] = seed


def _key(scenario: Scenario, name: str) -> str:
    return f"{EDIT_PREFIX}{scenario.value}.{name}"


def _attempted_key(scenario: Scenario) -> str:
    return _key(scenario, "attempted")


def _mark_attempted(scenario: Scenario) -> None:
    st.session_state[_attempted_key(scenario)] = True


def _seed_scenario(scenario: Scenario, doc: ScenarioDocument, now: datetime) -> vd.ScenarioForm:
    """Seed missing widgets and return the form as published for this scenario."""
    today = now.astimezone(timezone.utc).date()
    base = vd.seed_form(doc.scenario(scenario), doc, today)
    for field_id, value in base.values.items():
        st.session_state.setdefault(_key(scenario, field_id), value)
    st.session_state.setdefault(_key(scenario, "first_year_end"), base.first_year_end)
    st.session_state.setdefault(_key(scenario, "confirmed"), base.confirmed)
    st.session_state.setdefault(
        _key(scenario, "investment_phase"), base.investment_phase
    )
    return base


def _form(scenario: Scenario) -> vd.ScenarioForm:
    return vd.ScenarioForm(
        {f: st.session_state.get(_key(scenario, f), "") for f in vd.FIELD_IDS},
        st.session_state[_key(scenario, "first_year_end")],
        bool(st.session_state.get(_key(scenario, "confirmed"), False)),
        bool(st.session_state.get(_key(scenario, "investment_phase"), False)),
    )


# --- small drawing helpers -----------------------------------------------------------


def _table(data: vd.TableData) -> None:
    """Real HTML table (readable by assistive technology), first column as row label."""
    frame = pd.DataFrame(list(data.rows), columns=list(data.header))
    st.table(frame.set_index(data.header[0]))


def _error(message: str | None, text: str | None, attempted: bool) -> None:
    """Field-near explanation: shown once something is typed or a save was tried."""
    if message and (attempted or (text or "").strip()):
        st.markdown(f":red[**Fehler:** {markdown_text(message)}]")


def _lines(lines) -> None:
    st.markdown("\n".join(f"- {markdown_text(line)}" for line in lines))


# --- sections ------------------------------------------------------------------------


def _render_summary(ctx: DetailContext) -> None:
    row = ctx.row
    st.markdown(
        f"**Status in der Übersicht:** {markdown_text(row.status_text)} · "
        f"**Kurs:** {markdown_text(row.price_label)}"
        + (f" ({markdown_text(row.price_source)})" if row.price_source else "")
    )
    st.caption(
        f"Kursvergleich (Basis, gespeicherter Stand): {row.comparison_text}"
        + (f" – {row.position_text}" if row.position_text else "")
    )
    st.caption(
        f"Persönlicher Zielpreis (Basis, gespeichert): {row.target_label} · "
        f"Sicherheitsabschlag: {row.margin_label}"
    )
    with st.expander("Datenstand und Hinweise", expanded=False):
        _lines(row.stand_lines)
        if row.notes:
            _lines(f"Hinweis: {n}" for n in row.notes)
        _render_source_check(ctx.stored.fundamentals)


def _render_source_check(entry: FundamentalsEntry | None) -> None:
    """Show the current reconciliation even when the saved report is older."""
    notes, mismatches = source_check_lines(entry)
    for note in notes:
        st.caption(note)
    if mismatches:
        st.markdown("**Abweichungen über 1 %**")
    for mismatch in mismatches:
        _lines((mismatch,))


def _draw_history(currency: str, history: vd.TableData | None, bridge: vd.TableData | None, sources) -> None:
    """Draw already prepared historical numbers and provenance."""
    st.subheader("Historische Geschäftszahlen")
    st.caption(vd.history_caption(currency))
    if history is not None:
        _table(history)
    st.caption(vd.bridge_caption(currency))
    if bridge is not None:
        _table(bridge)
    with st.expander(
        f"Quellen und Perioden aller Werte ({len(sources)})", expanded=False
    ):
        st.caption(vd.SOURCES_CAPTION)
        _lines(sources)


def _render_field_help(currency: str) -> None:
    with st.expander(vd.FIELD_HELP_LABEL, expanded=False):
        st.caption(vd.field_help_caption(currency))
        st.markdown(
            "\n\n".join(markdown_text_keep_bold(x) for x in vd.field_help_lines(currency))
        )


def markdown_text_keep_bold(text: str) -> str:
    """Escape the text but keep the ** emphasis pairs written by this module."""
    parts = text.split("**")
    return "**".join(markdown_text(p) for p in parts)


def _field(
    scenario: Scenario,
    field_id: str,
    currency: str,
    errors: Mapping[str, str],
    attempted: bool,
) -> None:
    unit = vd.field_unit(field_id, currency)
    label = vd.field_label(field_id) + (f" ({unit})" if unit else "")
    key = _key(scenario, field_id)
    if field_id in vd.TEXT_FIELDS:
        st.text_area(
            label,
            key=key,
            help=vd.field_help(field_id),
            max_chars=vd.MAX_TEXT,
            height=80,
        )
    else:
        st.text_input(label, key=key, help=vd.field_help(field_id))
    _error(errors.get(field_id), st.session_state.get(key), attempted)


def _pairs(scenario, field_ids, currency, errors, attempted) -> None:
    """Two fields per row; on a narrow screen the rows stack in reading order."""
    for start in range(0, len(field_ids), 2):
        columns = st.columns(2)
        for offset, field_id in enumerate(field_ids[start : start + 2]):
            with columns[offset]:
                _field(scenario, field_id, currency, errors, attempted)


def _copy_capex(scenario: Scenario) -> None:
    help_ = vd.terminal_help(_form(scenario))
    if (
        help_ is not None
        and help_.required_capex is not None
        and help_.required_capex >= 0
    ):
        st.session_state[_key(scenario, "t.capex")] = vd.money_input_rounded(
            help_.required_capex
        )


def _pick_scenario() -> Scenario:
    """Keep the selected scenario stable while drawing its editor or stored result."""
    labels = {s: vd.SCENARIO_LABELS[s] for s in vd.SCENARIO_ORDER}
    st.session_state.setdefault(SCENARIO_KEY, labels[Scenario.BASE])
    chosen = st.radio("Szenario", list(labels.values()), key=SCENARIO_KEY, horizontal=True)
    return next(s for s, label in labels.items() if label == chosen)


def _render_editor(ctx: DetailContext, doc: ScenarioDocument, editable: bool):
    """The scenario editor; returns (scenario, built assumptions or None, show_saved)."""
    st.subheader("Zukunftsannahmen")
    currency = doc.originals.currency
    st.caption(f"{vd.EDITOR_INTRO} {LEAVE_TEXT}")
    _render_field_help(currency)
    scenario = _pick_scenario()
    chosen = vd.SCENARIO_LABELS[scenario]
    saved = doc.scenario(scenario)
    if saved is None:
        st.info(f"Für „{chosen}“ sind noch keine Annahmen gespeichert.")
    elif saved.assumptions.inputs != doc.inputs:
        st.warning(vd.STALE_BASIS_TEXT)
    seed = _seed_scenario(scenario, doc, ctx.now)
    attempted = bool(st.session_state.get(_attempted_key(scenario)))
    form = _form(scenario)
    validate_draft = form != seed
    if validate_draft:
        built = vd.build_assumptions(
            form, scenario, doc, now=ctx.now, version=vd.next_assumptions_version(doc)
        )
    else:
        built = vd.Built(saved.assumptions if saved is not None else None)
    errors = built.errors

    st.markdown(f"**{vd.PERIOD_TITLE}**")
    st.date_input(
        vd.FIRST_YEAR_LABEL,
        key=_key(scenario, "first_year_end"),
        format="DD.MM.YYYY",
        min_value=vd.FIRST_YEAR_MIN,
        max_value=vd.FIRST_YEAR_MAX,
        help=vd.FIRST_YEAR_HELP,
    )
    if vd.FIRST_YEAR_ERROR_KEY in errors:
        st.markdown(
            f":red[**Fehler:** {markdown_text(errors[vd.FIRST_YEAR_ERROR_KEY])}]"
        )
    st.caption(vd.first_year_caption(ctx.now, doc.originals))
    for n in range(1, vd.YEARS + 1):
        with st.container(border=True):
            title = vd.year_title(st.session_state[_key(scenario, "first_year_end")], n)
            st.markdown(f"**{title}**")
            _pairs(
                scenario,
                [f"y{n}.{name}" for name in vd.YEAR_FIELD_LABELS],
                currency,
                errors,
                attempted,
            )
    with st.container(border=True):
        st.markdown(f"**{vd.RATES_TITLE}**")
        _pairs(
            scenario, ["wacc", "growth", "roic", "margin"], currency, errors, attempted
        )
    with st.container(border=True):
        st.markdown(f"**{vd.TERMINAL_TITLE}**")
        help_ = built.terminal
        if help_ is not None:
            st.caption(vd.terminal_note(help_, currency))
        elif validate_draft or saved is None:
            st.caption(vd.TERMINAL_WAITING_TEXT)
        _pairs(scenario, ["t.da", "t.capex", "t.dnwc"], currency, errors, attempted)
        if (
            help_ is not None
            and help_.required_capex is not None
            and help_.required_capex >= 0
        ):
            st.caption(vd.capex_note(help_.required_capex, currency))
            st.button(
                vd.COPY_CAPEX_LABEL,
                key=COPY_CAPEX_KEY,
                on_click=_copy_capex,
                args=(scenario,),
            )
    _field(scenario, "rationale", currency, errors, attempted)
    _field(scenario, "t.rationale", currency, errors, attempted)
    if st.checkbox(
        vd.PHASE_LABEL,
        key=_key(scenario, "investment_phase"),
        help=vd.PHASE_HELP,
    ):
        _field(scenario, "phase_reason", currency, errors, attempted)
    st.checkbox(vd.CONFIRM_LABEL, key=_key(scenario, "confirmed"))
    if vd.FORM_ERROR_KEY in errors:
        st.markdown(f":red[**Fehler:** {markdown_text(errors[vd.FORM_ERROR_KEY])}]")

    unsaved = vd.is_unsaved(saved, built.assumptions)
    status = vd.draft_status(doc, saved, built)
    if built.assumptions is None:
        st.warning(status)
    elif unsaved:
        st.info(status)
    else:
        st.caption(status)
    if built.assumptions is not None and unsaved:
        gaps = vd.blocking_texts(
            built.assumptions.issues_for(doc.effective_report_set())
        )
        if gaps:
            st.caption(vd.GAPS_TEXT)
            _lines(gaps)
    if ctx.demo:
        st.button(
            f"Szenario „{chosen}“ speichern",
            key=SAVE_KEY,
            disabled=True,
            help=DEMO_SAVE_DISABLED_NOTE,
        )
        st.caption(DEMO_SAVE_DISABLED_NOTE)
        return scenario, built.assumptions, saved, unsaved
    if ctx.on_submit_assumptions is None:
        st.caption("Entwürfe gelten für diese Sitzung.")
        return scenario, built.assumptions, saved, unsaved
    can_save = editable and not ctx.save_disabled
    if st.button(
        f"Szenario „{chosen}“ speichern",
        key=SAVE_KEY,
        disabled=not can_save,
        on_click=_mark_attempted,
        args=(scenario,),
    ):
        if built.assumptions is None:
            st.error(vd.NOT_SAVED_TEXT)
        else:
            ctx.on_submit_assumptions(
                vd.save_scenario(doc, built.assumptions, ctx.now),
                doc.revision,
            )
    return scenario, built.assumptions, saved, unsaved


def _result_metrics(label: str, value: str, target: str, terminal_share: str) -> None:
    """Show the three model results for the active scenario."""
    columns = st.columns(3)
    columns[0].metric(f"Wert je Aktie ({label})", value)
    columns[1].metric("Zielpreis", target)
    columns[2].metric("Terminalwertanteil", terminal_share)


def _render_calculation(
    doc: ScenarioDocument,
    scenario: Scenario,
    draft,
) -> None:
    """Preview an unsaved draft with ``dcf``; never recomputes stored results."""
    from portfolio_dashboard.dcf import LIMIT_INVESTMENT_PHASE

    currency = doc.originals.currency
    with handbook_view.hinted("dcf", "zielpreis", key="detail-calculation"):
        st.subheader("Rechenweg", width="content")
    if draft is None:
        st.caption(
            "Der Rechenweg erscheint, sobald ein Szenario vollständig und gültig eingetragen ist."
        )
        return
    calc = vd.preview_calculation(doc, draft)
    st.caption(vd.preview_caption(scenario, draft, currency))
    result = calc.result
    blocking = vd.blocking_texts(result.issues)
    if blocking:
        st.warning(vd.BLOCKED_TEXT)
        _lines(blocking)
    _result_metrics(
        vd.SCENARIO_LABELS[scenario], vd.format_per_share(result.value_per_share, currency),
        vd.format_per_share(result.target_price, currency), vd.format_percent(result.terminal_value_share),
    )
    if LIMIT_INVESTMENT_PHASE in calc.limitations:
        st.info(vd.PHASE_NOTE + markdown_text(draft.investment_phase_reason))
    _draw_calculation_path(vd.calculation_path(draft, result, calc.limitations))
    st.session_state["valuation.limitations"] = calc.limitations
    _render_sensitivity(doc, draft)


def _draw_calculation_path(path: vd.CalculationPath) -> None:
    """Draw the prepared tables for the four calculation steps."""
    st.markdown("**1. FCFF-Prognose und Barwerte**")
    _table(path.years)
    st.markdown("**2. Restwert und operativer Wert**")
    _table(path.terminal)
    st.markdown(f"**Terminalwertanteil** am operativen Wert: {path.terminal_share}")
    if path.dominance_hint:
        st.warning(path.dominance_hint)
    st.markdown("**3. Eigenkapitalbrücke**")
    _table(path.bridge)
    st.markdown("**4. Aktienzahl und Wert je Aktie**")
    _table(path.value_lines)
    st.caption(vd.TARGET_NOTE)


def _sensitivity_steps():
    """Render the common selectors for stored and draft sensitivity grids."""
    with handbook_view.hinted("szenarien", key="detail-sensitivity"):
        st.subheader("Sensitivität: WACC und Wachstum", width="content")
    st.caption(vd.SENSITIVITY_TEXT)
    st.session_state.setdefault(SENS_WACC_KEY, vd.WACC_STEPS[1])
    st.session_state.setdefault(SENS_GROWTH_KEY, vd.GROWTH_STEPS[1])
    columns = st.columns(2)
    with columns[0]:
        wacc_step = st.selectbox(
            vd.STEP_WACC_LABEL,
            vd.WACC_STEPS,
            format_func=vd.step_label,
            key=SENS_WACC_KEY,
        )
    with columns[1]:
        growth_step = st.selectbox(
            vd.STEP_GROWTH_LABEL,
            vd.GROWTH_STEPS,
            format_func=vd.step_label,
            key=SENS_GROWTH_KEY,
        )
    return wacc_step, growth_step


def _render_sensitivity(doc: ScenarioDocument, assumptions) -> None:
    """Compute a sensitivity grid for the current editor preview."""
    steps = _sensitivity_steps()
    view = vd.sensitivity_view(doc.effective_report_set(), vd.preview_assumptions(assumptions), *steps)
    _draw_sensitivity(view, doc.originals.currency)


def _draw_sensitivity(view: vd.SensitivityView, currency: str) -> None:
    """Draw a prepared sensitivity grid and the reasons for unavailable cells."""
    if view.table is None:
        st.warning("Die Sensitivität ist nicht berechenbar, weil:")
        _lines(view.blocked)
        return
    _table(view.table)
    if view.notes:
        st.caption("Nicht berechenbare Kombinationen (n. v.):")
        _lines(view.notes)
    st.caption(vd.sensitivity_footnote(currency))


def _render_limits(limitations) -> None:
    st.subheader("Modellgrenzen")
    _lines(vd.model_limit_lines(limitations or ()))


def _draw_stored_scenario(scenario: Scenario, saved: ScenarioDetail | None, currency: str) -> None:
    """Render the saved model result, path and selected sensitivity variant."""
    with handbook_view.hinted("dcf", "zielpreis", key="detail-calculation"):
        st.subheader("Rechenweg", width="content")
    if saved is None or saved.calculation_path is None:
        st.caption(vd.NO_PATH_TEXT)
        return
    path = saved.calculation_path
    target = saved.shown_target_price
    st.caption(f"Szenario „{vd.SCENARIO_LABELS[scenario]}“ – gespeicherter Stand, unverändert.")
    _result_metrics(
        vd.SCENARIO_LABELS[scenario],
        vd.format_per_share(saved.value_per_share, currency),
        vd.format_per_share(target, currency),
        path.terminal_share,
    )
    _draw_calculation_path(path)
    if saved.sensitivity:
        steps = _sensitivity_steps()
        selected = next(
            (variant.view for variant in saved.sensitivity if (variant.wacc_step, variant.growth_step) == steps),
            None,
        )
        if selected is not None:
            _draw_sensitivity(selected, currency)


def _render_snapshot_detail(ctx: DetailContext, detail: ValuationDetail) -> None:
    """Use stored detail except when the user has entered a valid changed draft."""
    report = detail.fundamentals.report_set
    if report is None:
        st.warning(vd.NO_REPORT_TEXT)
        _lines(ctx.row.reasons)
        return
    if detail.data_notes:
        with st.expander("Offene Punkte und Hinweise zur Datenbasis"):
            _lines(detail.data_notes)
    _draw_history(report.currency, detail.history, detail.bridge, detail.sources)
    doc = editable_document(detail, ctx.now)
    if doc is not None:
        _seed(doc)
        if doc.manual_values:
            st.subheader("Manuelle Ergänzungen und Normalisierungen")
            _lines(text for _, text in vd.manual_lines(doc))
        scenario, draft, _, unsaved = _render_editor(
            ctx, doc, editable=ctx.on_submit_assumptions is not None
        )
    else:
        st.info(vd.NO_CURRENT_STATE_TEXT)
        scenario, draft, unsaved = _pick_scenario(), None, False
    saved = next((item for item in detail.scenarios if item.saved.assumptions.scenario is scenario), None)
    if unsaved:
        _render_calculation(doc, scenario, draft)
        if saved is not None:
            st.caption(
                f"Gespeichert (Revision {detail.revision}): Wert je Aktie "
                f"{vd.format_per_share(saved.value_per_share, report.currency)}"
            )
        limitations = st.session_state.pop("valuation.limitations", ())
    else:
        _draw_stored_scenario(scenario, saved, report.currency)
        limitations = saved.limitations if saved is not None else ()
    _render_limits(limitations)


# --- entry point ---------------------------------------------------------------------


def render_detail(ctx: DetailContext) -> None:
    """Draw the detail view of one security from its published snapshot."""
    retain_drafts()
    row = ctx.row
    if st.button("Zurück zur Übersicht", key=BACK_KEY):
        clear_drafts()
        ctx.on_close()
        st.rerun()
    st.subheader(f"Details und Annahmen: {markdown_text(row.name)}")
    notice = st.session_state.pop(NOTICE_KEY, None)
    if notice:
        st.success(notice)
    st.caption(vd.INTRO_TEXT)
    if ctx.demo:
        st.info("Demo: Alle Annahmen, manuellen Werte und Zahlen sind erfunden (synthetisch).")
    if ctx.conflict_text:
        st.error(ctx.conflict_text)
        if ctx.on_conflict_reload is not None and st.button(
            "Gespeicherten Stand neu laden", key=CONFLICT_RELOAD_KEY
        ):
            clear_drafts()
            ctx.on_conflict_reload()
            st.rerun()
    _render_summary(ctx)
    _render_snapshot_detail(ctx, ctx.stored)
