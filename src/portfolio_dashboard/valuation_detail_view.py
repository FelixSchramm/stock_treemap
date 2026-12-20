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
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import pandas as pd
import streamlit as st

from portfolio_dashboard import handbook_view
from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.fundamentals_loader import (
    NOTE_DEFERRED,
    FundamentalsEntry,
    FundamentalsStatus,
)
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.request_client import DEMO_SAVE_DISABLED_NOTE
from portfolio_dashboard.scenarios import ScenarioDocument
from portfolio_dashboard.valuation_detail import markdown_text
from portfolio_dashboard.valuation_overview import OverviewRow
from portfolio_dashboard.valuation_snapshot import ScenarioDetail, ValuationDetail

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

INTRO_TEXT = (
    "Modellschätzung aus einem FCFF-DCF mit Ihren eigenen Annahmen: kein Kauf- oder "
    "Verkaufssignal, kein Konfidenzintervall, keine Prognose. Beträge stehen in Millionen "
    "der Berichtswährung (Mio.), Raten in Prozent, der Wert je Aktie in der Berichtswährung. "
    "Fehlende Werte erscheinen als „fehlt“ oder „n. v.“, nie als 0."
)
LEAVE_TEXT = (
    "Nicht gespeicherte Eingaben gehen beim Verlassen der Detailansicht verloren."
)
STEP_WACC_LABEL = "Schrittweite WACC"
STEP_GROWTH_LABEL = "Schrittweite Wachstum g"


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
    base = vd.form_from_saved(doc.scenario(scenario), doc, today)
    values = {field_id: base.text(field_id) for field_id in vd.FIELD_IDS}
    for field_id, value in values.items():
        st.session_state.setdefault(_key(scenario, field_id), value)
    st.session_state.setdefault(_key(scenario, "first_year_end"), base.first_year_end)
    st.session_state.setdefault(_key(scenario, "confirmed"), base.confirmed)
    st.session_state.setdefault(
        _key(scenario, "investment_phase"), base.investment_phase
    )
    return replace(base, values=values)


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
    if entry is None:
        return
    if entry.edgar_status is not None:
        if entry.edgar_status == NOTE_DEFERRED:
            st.caption("SEC EDGAR wird beim nächsten Laden erneut berücksichtigt.")
        else:
            basis = "yfinance" if entry.report_set is not None else "n. v."
            st.caption(
                f"SEC EDGAR nicht verfügbar ({entry.edgar_status}). Datenbasis {basis}."
            )
    if entry.report_set is None or entry.report_set.report_source is None:
        return
    control = {
        FundamentalsStatus.CURRENT: "Vergleichswerte von yfinance.",
        FundamentalsStatus.CACHED: "Vergleichswerte aus einem früheren yfinance-Abruf.",
    }.get(entry.control_status, "yfinance-Vergleichsdaten fehlen.")
    st.caption(f"Datenbasis SEC EDGAR. {control}")
    if entry.source_mismatches:
        st.markdown("**Abweichungen über 1 %**")
    for mismatch in entry.source_mismatches:
        unit = vd.unit_hint(mismatch.field, entry.report_set.currency)
        _lines(
            (
                f"{vd.FIELD_NAMES[mismatch.field]} · {vd.period_label(mismatch.period)} · "
                f"EDGAR {vd.format_money(mismatch.edgar_value)} {unit} · "
                f"yfinance {vd.format_money(mismatch.yfinance_value)} {unit} · "
                f"{vd.format_percent(mismatch.deviation)} ({mismatch.code})",
            )
        )


def _draw_history(currency: str, history: vd.TableData | None, bridge: vd.TableData | None, sources) -> None:
    """Draw already prepared historical numbers and provenance."""
    st.subheader("Historische Geschäftszahlen")
    st.caption(
        f"Anbieterwerte je Geschäftsjahr in Mio. {currency} (Steuersatz in Prozent); ein Stern (*) kennzeichnet einen "
        "bestätigten manuellen Wert, „fehlt“ eine Lücke. ΔNWC und FCFF sind aus den Angaben "
        "abgeleitet (EBIT × (1 − Steuersatz) + D&A − Capex − ΔNWC); die Rechnung selbst steht im Rechenweg."
    )
    if history is not None:
        _table(history)
    st.caption(
        f"Kapitalbrücke in Mio. {currency}, Aktienzahl in Mio. Stück; * = bestätigter manueller Wert:"
    )
    if bridge is not None:
        _table(bridge)
    with st.expander(
        f"Quellen und Perioden aller Werte ({len(sources)})", expanded=False
    ):
        st.caption(
            "Je Wert: Periode, Quelle und Abruf bzw. die Herkunft der manuellen Ergänzung. "
            "Veröffentlichungsdaten stehen bei den Werten, für die sie vorliegen."
        )
        _lines(sources)


def _render_field_help(currency: str) -> None:
    with st.expander("Felder und Einheiten erklärt", expanded=False):
        st.caption(
            f"Beträge in Mio. {currency} (Dezimalkomma oder -punkt, ohne Tausendertrennzeichen), "
            "Raten in Prozent. Die Hilfe steht auch als Tooltip am Feld, hier ohne Hover."
        )
        lines = []
        for name in vd.YEAR_FIELD_LABELS:
            unit = "%" if name == "tax" else f"Mio. {currency}"
            lines.append(
                f"**{vd.YEAR_FIELD_LABELS[name]}** je Prognosejahr ({unit}): {vd.YEAR_FIELD_HELP[name]}"
            )
        for field_id in (
            "wacc",
            "growth",
            "roic",
            "margin",
            "t.da",
            "t.capex",
            "t.dnwc",
            "rationale",
            "t.rationale",
            "phase_reason",
        ):
            unit = vd.field_unit(field_id, currency)
            lines.append(
                f"**{vd.SCALAR_LABELS[field_id]}**"
                + (f" ({unit})" if unit else "")
                + f": {vd.SCALAR_HELP[field_id]}"
            )
        lines.append(
            "**FCFF** je Jahr = EBIT × (1 − Steuersatz) + D&A − Capex − ΔNWC. Der Restwert entsteht aus dem "
            "nachhaltigen Folgejahr (Jahr 6): NOPAT = NOPAT Jahr 5 × (1 + g) (wird abgeleitet), "
            "Netto-Reinvestition = NOPAT × g ÷ ROIC."
        )
        st.markdown("\n\n".join(markdown_text_keep_bold(x) for x in lines))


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
    st.caption(
        "Ab hier stehen Ihre eigenen Annahmen, getrennt von den Geschäftszahlen oben. Es gibt keine "
        "Vorgabewerte: Ohne vollständige, gültige und bestätigte Annahmen entsteht kein Wert. "
        "Annahmen gelten für genau diese Datenbasis; nach einer geänderten Datenbasis oder einem "
        "neuen Bericht müssen sie hier geprüft und erneut gespeichert werden. "
        + LEAVE_TEXT
    )
    _render_field_help(currency)
    scenario = _pick_scenario()
    chosen = vd.SCENARIO_LABELS[scenario]
    saved = doc.scenario(scenario)
    if saved is None:
        st.info(f"Für „{chosen}“ sind noch keine Annahmen gespeichert.")
    elif saved.assumptions.inputs != doc.inputs:
        st.warning(
            "Die gespeicherten Annahmen gehören zu einer früheren Datenbasis und liefern keinen Wert, "
            "bis sie hier geprüft und erneut gespeichert werden. Die Felder zeigen die früheren Zahlen "
            "als Ausgangspunkt; die Bestätigung muss neu gegeben werden."
        )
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

    st.markdown("**Prognosezeitraum**")
    st.date_input(
        "Das erste Prognosejahr endet am",
        key=_key(scenario, "first_year_end"),
        format="DD.MM.YYYY",
        min_value=datetime(2000, 1, 1).date(),
        max_value=datetime(2100, 12, 31).date(),
        help="Vier weitere Jahre folgen jeweils zwölf Monate später. Das erste Jahr muss nach dem Bewertungsstichtag beginnen.",
    )
    if vd.FIRST_YEAR_ERROR_KEY in errors:
        st.markdown(
            f":red[**Fehler:** {markdown_text(errors[vd.FIRST_YEAR_ERROR_KEY])}]"
        )
    last = max((p.end for p in vd.annual_periods(doc.originals)), default=None)
    st.caption(
        f"Bewertungsstichtag (t = 0): {vd.format_date(ctx.now)}"
        + (
            f" · letzter berichteter Jahresabschluss: {vd.format_date(last)}"
            if last
            else ""
        )
        + ". Die Cashflows fallen jeweils am Jahresende an."
    )
    for n in range(1, vd.YEARS + 1):
        with st.container(border=True):
            end = vd.add_years(
                st.session_state[_key(scenario, "first_year_end")], n - 1
            )
            st.markdown(
                f"**Prognosejahr {n}** (Geschäftsjahr bis {vd.format_date(end)})"
            )
            _pairs(
                scenario,
                [f"y{n}.{name}" for name in vd.YEAR_FIELD_LABELS],
                currency,
                errors,
                attempted,
            )
    with st.container(border=True):
        st.markdown("**Zinssätze und Wachstum**")
        _pairs(
            scenario, ["wacc", "growth", "roic", "margin"], currency, errors, attempted
        )
    with st.container(border=True):
        st.markdown("**Nachhaltiges Folgejahr (Jahr 6) für den Restwert**")
        help_ = built.terminal
        if help_ is not None:
            st.caption(
                f"Abgeleitet: NOPAT Jahr 5 = {vd.format_money(help_.nopat_5)} Mio. {currency}; "
                f"NOPAT Folgejahr = NOPAT Jahr 5 × (1 + g) = {vd.format_money(help_.nopat_6)} Mio. {currency}; "
                f"nötige Netto-Reinvestition = NOPAT × g ÷ ROIC = {vd.format_money(help_.net_reinvestment, 4)} "
                f"Mio. {currency}, also Capex + ΔNWC − D&A."
            )
        elif validate_draft or saved is None:
            st.caption(
                "Sobald EBIT und Steuersatz von Jahr 5 sowie g und ROIC gültig eingetragen sind, "
                "erscheinen hier NOPAT des Folgejahres und die nötige Netto-Reinvestition."
            )
        _pairs(scenario, ["t.da", "t.capex", "t.dnwc"], currency, errors, attempted)
        if (
            help_ is not None
            and help_.required_capex is not None
            and help_.required_capex >= 0
        ):
            st.caption(
                f"Mit den eingetragenen D&A und ΔNWC passt Capex = {vd.format_money(help_.required_capex, 4)} Mio. {currency}."
            )
            st.button(
                "Capex des Folgejahres entsprechend eintragen",
                key=COPY_CAPEX_KEY,
                on_click=_copy_capex,
                args=(scenario,),
            )
    _field(scenario, "rationale", currency, errors, attempted)
    _field(scenario, "t.rationale", currency, errors, attempted)
    if st.checkbox(
        "Investitionsphase",
        key=_key(scenario, "investment_phase"),
        help=(
            "Für Unternehmen, die heute stark investieren (positives EBIT in jedem Historienjahr, "
            "aber negativer historischer FCFF): Der negative Cashflow sperrt die Rechnung dann nicht, "
            "sondern erscheint als Modellgrenze. EBIT ≤ 0 und ein nicht positiver nachhaltiger FCFF "
            "des Folgejahres bleiben gesperrt. Ein Grund ist Pflicht."
        ),
    ):
        _field(scenario, "phase_reason", currency, errors, attempted)
    st.checkbox(
        "Ich bestätige diese Annahmen als meine eigenen und habe sie geprüft "
        "(ohne Bestätigung liefert das gespeicherte Szenario keinen Wert)",
        key=_key(scenario, "confirmed"),
    )
    if vd.FORM_ERROR_KEY in errors:
        st.markdown(f":red[**Fehler:** {markdown_text(errors[vd.FORM_ERROR_KEY])}]")

    # Status of the draft against the stored scenario.
    unsaved = validate_draft and built.assumptions is not None and (
        saved is None
        or vd.content_key(saved.assumptions) != vd.content_key(built.assumptions)
    )
    if built.assumptions is None:
        open_fields = [vd.field_label(f) for f in errors if f in vd.FIELD_IDS]
        st.warning(
            "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind"
            + (
                f" ({len(open_fields)} Felder offen oder fehlerhaft)."
                if open_fields
                else "."
            )
        )
    elif unsaved:
        st.info(
            "Nicht gespeicherte Änderungen: Die Vorschau unten ist noch nicht gespeichert."
        )
    else:
        st.caption(
            f"Gespeichert: Revision {doc.revision}, Annahmenversion {saved.assumptions.version}."
        )
    if built.assumptions is not None and unsaved:
        gaps = vd.blocking_texts(
            built.assumptions.issues_for(doc.effective_report_set())
        )
        if gaps:
            st.caption(
                "Beim Speichern in diesem Stand liefert das Szenario in der Übersicht keinen Wert, weil:"
            )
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
            st.error(
                "Nicht gespeichert: Bitte die markierten Felder korrigieren. "
                "Es wurden keine Teilwerte gespeichert."
            )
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


def _calculation_basis(draft, unsaved: bool) -> str:
    """Label of the calculation path; an unconfirmed scenario is never a saved value."""
    if draft.confirmed_at is None:
        return (
            "Vorschau ("
            + ("nicht gespeichert, " if unsaved else "")
            + "rechnerisch als bestätigt behandelt; gespeichert kein Wert in der Übersicht)"
        )
    if unsaved:
        return "Vorschau (nicht gespeichert, rechnerisch als bestätigt behandelt)"
    return "gespeicherter Stand, unverändert"


def _render_calculation(
    doc: ScenarioDocument,
    scenario: Scenario,
    draft,
    unsaved: bool,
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
    basis = _calculation_basis(draft, unsaved)
    calc = vd.preview_calculation(doc, draft)
    st.caption(
        f"Szenario „{vd.SCENARIO_LABELS[scenario]}“ – {basis}. Alle Beträge in Mio. {currency}, "
        "ungerundet gerechnet und nur für die Anzeige gerundet. Diskontfaktor je Prognosejahr n = "
        "1 ÷ (1 + WACC)^n mit vollen Jahren, unabhängig vom gewählten Datum des Jahresendes "
        "(Modellvertrag, ADR 0010); das laufende Geschäftsjahr entfällt im Modell."
    )
    result = calc.result
    blocking = vd.blocking_texts(result.issues)
    if blocking:
        st.warning("In diesem Stand ergibt sich kein Wert je Aktie, weil:")
        _lines(blocking)
    _result_metrics(
        vd.SCENARIO_LABELS[scenario], vd.format_per_share(result.value_per_share, currency),
        vd.format_per_share(result.target_price, currency), vd.format_percent(result.terminal_value_share),
    )
    if LIMIT_INVESTMENT_PHASE in calc.limitations:
        st.info(
            "Investitionsphase: negativer historischer Cashflow zugelassen. Grund: "
            + markdown_text(draft.investment_phase_reason)
        )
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
    st.caption(
        "Der Zielpreis ist ein persönlicher Abschlag auf den Modellwert; er verändert den DCF-Wert nicht "
        "und ist keine Empfehlung."
    )


def _sensitivity_steps():
    """Render the common selectors for stored and draft sensitivity grids."""
    with handbook_view.hinted("szenarien", key="detail-sensitivity"):
        st.subheader("Sensitivität: WACC und Wachstum", width="content")
    st.caption(
        "Wert je Aktie bei abweichendem WACC (Zeilen) und Wachstum g (Spalten) um die Werte des "
        "Szenarios (● = das Szenario selbst). Jede Zelle wird einschließlich der nötigen Reinvestition "
        "neu gerechnet. Die Schrittweiten sind reine Anzeigeparameter, keine Annahmen."
    )
    st.session_state.setdefault(SENS_WACC_KEY, vd.WACC_STEPS[1])
    st.session_state.setdefault(SENS_GROWTH_KEY, vd.GROWTH_STEPS[1])
    columns = st.columns(2)
    with columns[0]:
        wacc_step = st.selectbox(
            STEP_WACC_LABEL,
            vd.WACC_STEPS,
            format_func=lambda s: f"{vd.format_step(s)} Prozentpunkte",
            key=SENS_WACC_KEY,
        )
    with columns[1]:
        growth_step = st.selectbox(
            STEP_GROWTH_LABEL,
            vd.GROWTH_STEPS,
            format_func=lambda s: f"{vd.format_step(s)} Prozentpunkte",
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
    st.caption(
        f"Währung: {currency} je Aktie. Liegt der WACC über dem nachhaltigen ROIC, "
        "senkt höheres Wachstum den Wert, weil die nötige Reinvestition mehr kostet, als sie erbringt."
    )


def _render_limits(limitations) -> None:
    st.subheader("Modellgrenzen")
    texts = list(vd.limitation_texts(limitations or ()))
    texts.append(
        "Die Spanne zwischen vorsichtigem und optimistischem Szenario zeigt nur, wie stark die Annahmen "
        "wirken; sie ist keine sichere Prognose und kein Konfidenzintervall."
    )
    texts.append(
        "Analystenziele und Marktpreise fließen nicht in den inneren Wert ein; es gibt kein Kauf- oder "
        "Verkaufsurteil."
    )
    _lines(dict.fromkeys(texts))


def _draw_stored_scenario(scenario: Scenario, saved: ScenarioDetail | None, currency: str) -> None:
    """Render the saved model result, path and selected sensitivity variant."""
    with handbook_view.hinted("dcf", "zielpreis", key="detail-calculation"):
        st.subheader("Rechenweg", width="content")
    if saved is None or saved.calculation_path is None:
        st.caption("n. v. – Kein Rechenweg für dieses Szenario im Snapshot.")
        return
    path = saved.calculation_path
    target = saved.target_price
    if target is None and saved.value_per_share is not None and saved.comparison is not None:
        # Schema 1 stored the target as part of the price comparison.
        target = saved.comparison.calculation.result.target_price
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
        st.warning("Für diese Aktie liegen keine verwertbaren Fundamentaldaten vor.")
        _lines(ctx.row.reasons)
        return
    if detail.data_notes:
        with st.expander("Offene Punkte und Hinweise zur Datenbasis"):
            _lines(detail.data_notes)
    _draw_history(report.currency, detail.history, detail.bridge, detail.sources)
    doc = detail.document
    compatible = doc is not None and doc.originals.input_version == report.input_version
    if compatible or detail.revision is None:
        doc = doc if compatible else vd.new_document(report, ctx.now)
        _seed(doc)
        if doc.manual_values:
            st.subheader("Manuelle Ergänzungen und Normalisierungen")
            _lines(text for _, text in vd.manual_lines(doc))
        scenario, draft, _, unsaved = _render_editor(
            ctx, doc, editable=ctx.on_submit_assumptions is not None
        )
    else:
        st.info("Der Editor benötigt einen aktuellen Szenariostand im Snapshot.")
        scenario, draft, unsaved = _pick_scenario(), None, False
    saved = next((item for item in detail.scenarios if item.saved.assumptions.scenario is scenario), None)
    if unsaved:
        _render_calculation(doc, scenario, draft, unsaved)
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
    st.caption(INTRO_TEXT)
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
