"""View model of the DCF editor in the web detail (#239): form, draft preview and the document to save.

Pure functions over the stored ``ValuationDetail``. Fields, validation, texts and arithmetic come
from ``valuation_detail``, which the Streamlit editor uses too; nothing is written here.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import DecimalException

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.dcf import LIMIT_INVESTMENT_PHASE
from portfolio_dashboard.intrinsic_models import Scenario, ScenarioAssumptions
from portfolio_dashboard.scenarios import SavedScenario, ScenarioDocument
from portfolio_dashboard.valuation_overview import ScenarioView
from portfolio_dashboard.valuation_snapshot import (
    ScenarioDetail,
    SensitivityVariant,
    ValuationDetail,
    editable_document,
)
from portfolio_dashboard.web.views.valuation_detail import (
    _calculation,
    _limits,
    _result_cells,
    _sensitivity,
)

KEEP_NOTE = (
    "Nicht gespeicherte Eingaben bleiben erhalten, bis die Seite neu geladen wird oder ein neuer Stand "
    "vorliegt, auch durch das Speichern eines anderen Szenarios."
)
# These may be negative, and the decimal keypad of a phone has no minus sign.
_SIGNED_FIELDS = ("ebit", "dnwc")


@dataclass(frozen=True)
class Draft:
    """Unsaved input of one scenario as the browser posts it.

    ``base_revision`` and ``data_version`` name the stored state the editor was opened on.
    """

    scenario: Scenario
    values: dict[str, str]
    first_year_end: str
    base_revision: int
    data_version: str
    confirmed: bool = False
    investment_phase: bool = False


class DraftConflict(ValueError):
    """The snapshot no longer holds the state the draft was opened on."""


def _current_document(detail: ValuationDetail, draft: Draft, now: datetime) -> ScenarioDocument:
    """Return the state the draft belongs to; never apply it to another one.

    :raises DraftConflict: If the revision or the data basis changed since the editor was opened.
    """
    document = editable_document(detail, now)
    if document is None or (document.revision, document.data_version) != (draft.base_revision, draft.data_version):
        raise DraftConflict
    return document


def _first_year_end(text: str) -> date | None:
    """Read the date field within the limits of the Streamlit date input."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    return day if vd.FIRST_YEAR_MIN <= day <= vd.FIRST_YEAR_MAX else None


def _form(draft: Draft, seed: vd.ScenarioForm) -> tuple[vd.ScenarioForm, bool]:
    """Turn the posted input into the editor form.

    :return: The form and whether its date is usable; without one it carries the date of ``seed``,
        so the other fields are still validated.
    """
    end = _first_year_end(draft.first_year_end)
    form = vd.ScenarioForm(
        {field_id: draft.values.get(field_id, "") for field_id in vd.FIELD_IDS},
        end or seed.first_year_end,
        draft.confirmed,
        draft.investment_phase,
    )
    return form, end is not None


def _build(
    document: ScenarioDocument, scenario: Scenario, form: vd.ScenarioForm, dated: bool, now: datetime,
) -> vd.Built:
    """Validate the form as the Streamlit editor does."""
    built = vd.build_assumptions(form, scenario, document, now=now, version=vd.next_assumptions_version(document))
    if dated:
        return built
    return vd.Built(None, {**built.errors, vd.FIRST_YEAR_ERROR_KEY: vd.FIRST_YEAR_ERROR}, built.terminal)


def _preview(
    detail: ValuationDetail, document: ScenarioDocument, scenario: Scenario, assumptions: ScenarioAssumptions,
) -> dict[str, object]:
    """Calculate valid, unsaved assumptions and describe them like a stored scenario of the detail.

    :return: Scenario view model without assumptions, which the form already shows.
    """
    currency = document.originals.currency
    calculation = vd.preview_calculation(document, assumptions)
    result = calculation.result
    report = document.effective_report_set()
    confirmed = vd.preview_assumptions(assumptions)
    draft = ScenarioDetail(
        SavedScenario(assumptions, document.model_version),
        result.value_per_share,
        None,
        (),
        vd.calculation_path(assumptions, result, calculation.limitations),
        tuple(
            SensitivityVariant(wacc, growth, vd.sensitivity_view(report, confirmed, wacc, growth))
            for wacc in vd.WACC_STEPS for growth in vd.GROWTH_STEPS
        ),
        calculation.limitations,
        result.target_price,
    )
    blocked = vd.blocking_texts(result.issues)
    view = ScenarioView(
        scenario, vd.SCENARIO_LABELS[scenario], result.value_per_share, currency,
        vd.format_per_share(result.value_per_share, currency), " · ".join(blocked) or None,
    )
    notices = [f"{vd.BLOCKED_TEXT} {view.reason}"] if blocked else []
    if LIMIT_INVESTMENT_PHASE in calculation.limitations:
        notices.append(vd.PHASE_NOTE + assumptions.investment_phase_reason)
    stored = next((item for item in detail.scenarios if item.saved.assumptions.scenario is scenario), None)
    return {
        "label": view.label,
        "notices": notices,
        "assumptions": None,
        "calculation": _calculation(
            view, draft, _result_cells(view, draft, currency),
            caption=vd.preview_caption(scenario, assumptions, currency),
        ),
        "sensitivity": _sensitivity(draft, currency),
        "limits": _limits(calculation.limitations),
        "stored_note": None if stored is None else (
            f"Gespeichert (Revision {detail.revision}): Wert je Aktie "
            f"{vd.format_per_share(stored.value_per_share, currency)}"
        ),
    }


def _state(
    detail: ValuationDetail,
    document: ScenarioDocument,
    scenario: Scenario,
    form: vd.ScenarioForm,
    dated: bool,
    now: datetime,
) -> dict[str, object]:
    """Describe everything of the editor that follows the input.

    :return: Field errors, status, derived texts and the preview of unsaved assumptions.
    """
    saved = document.scenario(scenario)
    currency = document.originals.currency
    changed = not dated or form != vd.seed_form(saved, document, now.astimezone(UTC).date())
    if changed:
        built = _build(document, scenario, form, dated, now)
    else:
        built = vd.Built(None if saved is None else saved.assumptions)
    errors = dict(built.errors)
    help_ = built.terminal
    terminal_note = capex = preview = None
    try:
        if help_ is not None:
            terminal_note = vd.terminal_note(help_, currency)
            if help_.required_capex is not None and help_.required_capex >= 0:
                capex = {
                    "label": vd.COPY_CAPEX_LABEL,
                    "text": vd.capex_note(help_.required_capex, currency),
                    "input": vd.money_input_rounded(help_.required_capex),
                }
        elif changed or saved is None:
            terminal_note = vd.TERMINAL_WAITING_TEXT
    except DecimalException:
        pass  # Derived figures of absurd inputs exceed the number format; the field errors still show.
    unsaved = vd.is_unsaved(saved, built.assumptions)
    status = vd.draft_status(document, saved, built)
    gaps = ()
    if unsaved:
        try:
            preview = _preview(detail, document, scenario, built.assumptions)
        except DecimalException:
            errors[vd.FORM_ERROR_KEY] = vd.GENERIC_ERROR
            status = ""  # It would announce a preview that is not there.
        gaps = vd.blocking_texts(built.assumptions.issues_for(document.effective_report_set()))
    return {
        "errors": errors,
        "status": status,
        "year_titles": [
            vd.year_title(form.first_year_end, n) if dated else f"Prognosejahr {n}"
            for n in range(1, vd.YEARS + 1)
        ],
        "terminal_note": terminal_note,
        "capex": capex,
        "gaps": {"title": vd.GAPS_TEXT, "lines": list(gaps)} if gaps else None,
        "preview": preview,
    }


def preview_view(detail: ValuationDetail, draft: Draft, now: datetime) -> dict[str, object]:
    """Calculate an unsaved draft; nothing is written.

    :param detail: Stored detail of the security.
    :param draft: Input of one scenario.
    :param now: Valuation time of the draft.
    :return: Editor state of this input.
    :raises DraftConflict: If the stored state changed since the editor was opened.
    """
    document = _current_document(detail, draft, now)
    seed = vd.seed_form(document.scenario(draft.scenario), document, now.astimezone(UTC).date())
    form, dated = _form(draft, seed)
    return _state(detail, document, draft.scenario, form, dated, now)


def document_to_save(
    detail: ValuationDetail, draft: Draft, now: datetime,
) -> tuple[ScenarioDocument | None, dict[str, str]]:
    """Validate a draft and put it into the scenario document.

    The assumptions are always built anew, so they carry today's valuation date and the current data basis.

    :param detail: Stored detail of the security.
    :param draft: Input of one scenario.
    :param now: Valuation and confirmation time.
    :return: Document to submit and no errors, or ``None`` and the field errors.
    :raises DraftConflict: If the stored state changed since the editor was opened.
    """
    document = _current_document(detail, draft, now)
    seed = vd.seed_form(document.scenario(draft.scenario), document, now.astimezone(UTC).date())
    form, dated = _form(draft, seed)
    built = _build(document, draft.scenario, form, dated, now)
    if built.assumptions is None:
        return None, dict(built.errors)
    try:
        # The backend computes what it stores; do not hand it numbers it cannot show.
        _preview(detail, document, draft.scenario, built.assumptions)
    except DecimalException:
        return None, {vd.FORM_ERROR_KEY: vd.GENERIC_ERROR}
    return vd.save_scenario(document, built.assumptions, now), {}


def _field(field_id: str, currency: str) -> dict[str, object]:
    """Describe one input with its label, unit and explanation."""
    unit = vd.field_unit(field_id, currency)
    multiline = field_id in vd.TEXT_FIELDS
    signed = field_id.split(".")[-1] in _SIGNED_FIELDS
    return {
        "label": vd.field_label(field_id) + (f" ({unit})" if unit else ""),
        "help": vd.field_help(field_id),
        "multiline": multiline,
        "max_length": vd.MAX_TEXT if multiline else None,
        "inputmode": None if multiline or signed else "decimal",
    }


def _scenario_form(
    detail: ValuationDetail, document: ScenarioDocument, scenario: Scenario, now: datetime,
) -> dict[str, object]:
    """Seed the form of one scenario from the stored state."""
    saved = document.scenario(scenario)
    seed = vd.seed_form(saved, document, now.astimezone(UTC).date())
    label = vd.SCENARIO_LABELS[scenario]
    stale = saved is not None and saved.assumptions.inputs != document.inputs
    return {
        "key": scenario.value,
        "label": label,
        "notices": [vd.STALE_BASIS_TEXT] if stale else [],
        "save_label": f"Szenario „{label}“ speichern",
        "values": dict(seed.values),
        "first_year_end": seed.first_year_end.isoformat(),
        "confirmed": seed.confirmed,
        "investment_phase": seed.investment_phase,
        "state": _state(detail, document, scenario, seed, True, now),
    }


def editor_view(
    detail: ValuationDetail, *, now: datetime, save_blocked: str | None,
) -> dict[str, object] | None:
    """Build the editor of one stock.

    :param detail: Stored detail of the security.
    :param now: Valuation time of a draft.
    :param save_blocked: Why saving is impossible, else ``None``.
    :return: JSON-ready editor, only its ``note`` without a current scenario state, ``None`` without a report.
    """
    if detail.fundamentals.report_set is None:
        return None
    document = editable_document(detail, now)
    if document is None:
        return {"note": vd.NO_CURRENT_STATE_TEXT}
    currency = document.originals.currency
    return {
        "note": None,
        "title": "Annahmen bearbeiten",
        "intro": [vd.EDITOR_INTRO, KEEP_NOTE],
        "help": {
            "label": vd.FIELD_HELP_LABEL,
            "caption": vd.field_help_caption(currency),
            "lines": [line.replace("**", "") for line in vd.field_help_lines(currency)],
        },
        "base_revision": document.revision,
        "data_version": document.data_version,
        "save_disabled": save_blocked,
        "period": {
            "title": vd.PERIOD_TITLE,
            "label": vd.FIRST_YEAR_LABEL,
            "help": vd.FIRST_YEAR_HELP,
            "caption": vd.first_year_caption(now, document.originals),
            "min": vd.FIRST_YEAR_MIN.isoformat(),
            "max": vd.FIRST_YEAR_MAX.isoformat(),
        },
        "fields": {field_id: _field(field_id, currency) for field_id in vd.FIELD_IDS},
        "years": [[f"y{n}.{name}" for name in vd.YEAR_FIELD_LABELS] for n in range(1, vd.YEARS + 1)],
        "rates": {"title": vd.RATES_TITLE, "fields": ["wacc", "growth", "roic", "margin"]},
        "terminal": {"title": vd.TERMINAL_TITLE, "fields": ["t.da", "t.capex", "t.dnwc"]},
        "phase": {"label": vd.PHASE_LABEL, "help": vd.PHASE_HELP},
        "confirm_label": vd.CONFIRM_LABEL,
        "scenarios": [_scenario_form(detail, document, scenario, now) for scenario in vd.SCENARIO_ORDER],
    }
