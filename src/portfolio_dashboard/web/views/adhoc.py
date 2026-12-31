"""Ad-hoc analysis in the web app (#156, #342): view models and the fake adapter of the demo.

The view models turn a stored result of the #153 contract (the fact bundle of a ``facts``
request, the model answer of an ``assessment`` request) into German value cells, and the
temporary report of ``analysis_session`` into the preview editor and the three scenarios of
the model. In the demo ``DemoAdhocClient`` stands in for the inbox and the Pi worker. It
keeps everything in memory, invents every number and calls nothing.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.analysis_bundle import build_bundle
from portfolio_dashboard.analysis_output import Finding
from portfolio_dashboard.analysis_report import (
    _SOURCE_ID_RE,
    AnalysisReport,
    ReportListing,
    ReportMetric,
    ReportMetrics,
    ReportPeriod,
    ReportSource,
    ReportStatement,
    ReportValidationError,
    SourceKind,
    UnavailableScenarios,
    _parse_date,
    _parse_utc_datetime,
    _validate_https_url,
    _validate_metric_contract,
)
from portfolio_dashboard.analysis_scenarios import (
    INPUT_MISMATCH,
    INVALID_OUTPUT,
    REVENUE_BASE_UNAVAILABLE,
    AnalysisScenarioError,
)
from portfolio_dashboard.analysis_session import (
    SESSION_ISSUE,
    SessionUnavailable,
    confirmation_form,
    encode_statements,
    proposal_form,
    proposed_scenarios,
)
from portfolio_dashboard.backend.adhoc import (
    ASSESSMENT_KIND,
    DCF_BLOCKS,
    AdhocJob,
    AdhocStore,
)
from portfolio_dashboard.backend.adhoc_llm import (
    FAILURES,
    _checked_output,
    _Failure,
    public_bundle,
)
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.refresh import _format_timestamp
from portfolio_dashboard.request_client import AdhocRequestClient, RequestStatusView
from portfolio_dashboard.treemap import NOT_AVAILABLE, _german
from portfolio_dashboard.valuation_overview import ScenarioView, comparison_reason_text
from portfolio_dashboard.valuation_snapshot import ValuationDetail
from portfolio_dashboard.web.views.depot import _cell
from portfolio_dashboard.web.views.valuation_detail import (
    _calculation,
    _history,
    _limits,
    _table,
)
from portfolio_dashboard.web.views.valuation_editor import (
    Draft,
    editor_view,
    preview_view,
)

ASSESSMENT_TITLE = "LLM-Einschätzung, keine geprüfte Kennzahl"
REJECTED_TEXT = FAILURES["invalid_output"][1]
WEB_SOURCED_NOTE = "Zahl nur durch eine Webquelle belegt."
LEGACY_OPPORTUNITIES_MISSING_TEXT = (
    "Chancen fehlen: Legacy-Einschätzung (Schema v1) enthält keinen eigenen Chancen-Abschnitt."
)
SCENARIOS_UNAVAILABLE_TEXT = "Öffentliche Web-Einschätzung enthält keine bestätigten DCF-Szenarien."
DRIVERS_TITLE = "Treibervorschläge des Modells"
DRIVERS_CAPTION = (
    "Beim Umsatzwachstum ist der erste Wert das gesamte Wachstum seit dem letzten berichteten "
    "Geschäftsjahr, auch über ein noch nicht berichtetes Jahr hinweg."
)
DEMO_NOTE = (
    "Demo: Jedes Kürzel liefert erfundene Daten, nichts wird abgerufen oder gespeichert. Zum Ausprobieren: "
    "ETF (nicht unterstützt), FEHLER (Abruf scheitert), BANK (ohne Bewertung), "
    "VERWORFEN (Einschätzung verworfen)."
)
DEMO_FACTS_NOTE = "Synthetische Demonstration: Alle Angaben sind erfunden."
LIVE_NOTE = (
    "Nur Aktien. Der Pi bearbeitet den Auftrag von selbst, die Fakten stehen meist nach etwa einer Minute da. "
    "Nach 24 Stunden verfällt er. Kürzel und Angaben gelten nur für diese Sitzung."
)
FACTS_NOTE = "Angaben der Anbieter, nicht vom Eigentümer geprüft. Sie gelten nur für diese Sitzung."
SESSION_NOTICE = vd.explain_issue(SESSION_ISSUE)
SESSION_SAVE_NOTE = "Angaben einer Sitzung werden nicht gespeichert."
NO_DRAFT_TEXT = "Noch keine Annahmen für diese Sitzung. „Annahmen bearbeiten“ rechnet eine Vorschau."
PROPOSAL_TITLE = "Szenarien aus den Treibern (von der App gerechnet)"
PROPOSAL_NOTE = (
    "Die Treiber sind Vorschläge des Modells, gerechnet hat die App. Die Sicherheitsmarge ist der Abschlag "
    "des letzten Schlusskurses zum Modellwert."
)
# Why a model answer gives no scenarios; the arithmetic has not run.
PROPOSAL_FAILURES = {
    INVALID_OUTPUT: REJECTED_TEXT,
    INPUT_MISMATCH: "Die Einschätzung gehört zu einem anderen Kürzel.",
    REVENUE_BASE_UNAVAILABLE: (
        "Der letzte Jahresumsatz fehlt oder passt nicht zum letzten Geschäftsjahr der Bewertung, "
        "deshalb gibt es keine Szenarien."
    ),
}
PROPOSAL_OVERFLOW_TEXT = "Die Treiber ergeben Beträge außerhalb des Zahlenbereichs, deshalb gibt es keine Szenarien."
DEMO_MODEL = "Demo (kein Modellaufruf)"
# Demo symbols whose facts fail: code and German reason.
DEMO_FAILURES = {
    "ETF": ("adhoc_not_equity", "Nicht unterstützt: Die Ad-hoc-Analyse gilt nur für Aktien."),
    "FEHLER": ("adhoc_data_unavailable", "Für dieses Kürzel sind keine Daten verfügbar."),
}

# Bundle sections the app lists. The DCF comes from the preview editor instead.
SECTION_TITLES = {
    "identity": "Unternehmen",
    "price": "Kurs",
    "revenue": "Umsatz",
    "multiples": "Bewertungskennzahlen",
    "estimates": "Analystenschätzungen",
    "reverse_dcf": "Reverse DCF",
    "sec_events": "SEC-Meldungen",
}
TABLE_HEADER = ("Angabe", "Wert", "Stand", "Quelle")
STATEMENT_SECTIONS = {
    "summary": "Zusammenfassung",
    "business_model": "Geschäftsmodell",
    "opportunities": "Chancen",
    "risks": "Risiken",
    "plausibility": "Plausibilität",
    "events": "Ereignisse",
}
SCENARIOS = {scenario.value: vd.SCENARIO_LABELS[scenario] for scenario in vd.SCENARIO_ORDER}
DRIVER_LABELS = {
    "revenue_growth": "Umsatzwachstum, Jahre 1 bis 5",
    "ebit_margin": "EBIT-Marge, Jahre 1 bis 5",
    "tax_rate": "Steuerquote",
    "da_pct_revenue": "Abschreibungen je Umsatz",
    "capex_pct_revenue": "Investitionen je Umsatz",
    "nwc_pct_revenue_change": "Betriebskapital je Umsatzänderung",
    "wacc": "Kapitalkosten (WACC)",
    "terminal_growth": "Ewiges Wachstum",
    "sustainable_roic": "Nachhaltige Kapitalrendite (ROIC)",
    "investment_phase_reason": "Grund der Investitionsphase",
}
_LABELS = {
    "identity.ticker": "Kürzel",
    "identity.name": "Name",
    "identity.exchange": "Börsenplatz",
    "identity.trading_currency": "Handelswährung",
    "identity.reporting_currency": "Berichtswährung",
    "price.market_cap": "Börsenwert",
    "price.last_close": "Letzter Schlusskurs",
    "price.high_52w": "52-Wochen-Hoch",
    "price.low_52w": "52-Wochen-Tief",
    "revenue": "Umsatz",
    "multiple.trailing_pe": "KGV (letzte zwölf Monate)",
    "multiple.forward_pe": "KGV (erwartet)",
    "multiple.price_to_book": "Kurs-Buchwert-Verhältnis",
    "multiple.price_to_sales": "Kurs-Umsatz-Verhältnis",
    "multiple.ev_to_ebitda": "EV zu EBITDA",
    "multiple.ev_to_revenue": "EV zu Umsatz",
    "pe_history": "Historisches KGV",
    "estimate.eps": "Schätzung: Gewinn je Aktie",
    "estimate.revenue": "Schätzung: Umsatz",
    "rdcf.base_fcf": "Freier Cashflow (Ausgangswert)",
    "rdcf.market_cap": "Börsenwert",
    "rdcf.terminal_growth": "Ewiges Wachstum",
    "rdcf.years": "Prognosezeitraum",
    "rdcf.ramp_years": "Jahre bis zum positiven Cashflow",
    "rdcf.growth_after_ramp": "Wachstum danach",
    "sec.window_days": "Betrachteter Zeitraum",
    "sec.event_count": "Anzahl Meldungen",
}
_RATE_LABELS = {
    "rdcf.discount_rate": "Geforderte Rendite, Variante {} %",
    "rdcf.implied_growth": "Eingepreistes FCF-Wachstum bei {} % Rendite",
    "rdcf.implied_fcf_year3": "Nötiger FCF in Jahr 3 bei {} % Rendite",
}
_ESTIMATE_PARTS = {
    "eps": "Gewinn je Aktie", "revenue": "Umsatz", "price_target": "Kursziel",
    "current_year": "laufendes Jahr", "next_year": "nächstes Jahr",
    "avg": "Mittel", "mean": "Mittel", "median": "Median", "low": "Tief", "high": "Hoch",
    "numberOfAnalysts": "Anzahl Analysten",
}
_COUNT_UNITS = {"years": " Jahre", "days": " Tage", "count": "", "shares": " Stück"}
_SOURCES = {
    "synthetic": "Synthetisch",
    "app": "Berechnung der App",
    "yahoo": "Yahoo Finance",
    "yfinance": "Yahoo Finance",
    "sec-edgar": "SEC EDGAR",
}
_REASONS = {
    "not_available": "Nicht verfügbar.",
    "not_in_provider_metadata": "Nicht in den Angaben des Anbieters enthalten.",
    "not_reported": "Nicht gemeldet.",
    "not_loaded": "Nicht geladen.",
    "currency_unknown": "Die Währung ist unbekannt.",
    "reporting_currency_unknown": "Die Berichtswährung ist unbekannt.",
    "currency_mismatch": "Handels- und Berichtswährung unterscheiden sich.",
    "unknown_unit": "Die Einheit ist unbekannt.",
    "prices_unavailable": "Keine Kurse verfügbar.",
    "history_shorter_than_52_weeks": "Die Kurshistorie ist kürzer als 52 Wochen.",
    "history_unavailable": "Die Kurshistorie ist nicht verfügbar.",
    "calendar_incomplete": "Der Börsenkalender deckt die Kurse nicht ab.",
    "exchange_timezone_mismatch": "Die Börsenzeitzone passt nicht zum Handelsplatz.",
    "missing_current_close": "Der Schlusskurs der letzten abgeschlossenen Sitzung fehlt.",
    "unexpected_gap": "In der Kurshistorie fehlen Handelstage.",
    "invalid_history": "Die Tageskurse sind ungültig.",
    "report_set_unavailable": "Keine Fundamentaldaten verfügbar.",
    "resource_unavailable": "Beim Anbieter nicht verfügbar.",
    "revenue_unavailable": "Kein Umsatz verfügbar.",
    "periods_not_consecutive": "Die Geschäftsjahre folgen nicht aufeinander.",
    "revenue_missing_or_base_not_positive": "Der Umsatz fehlt oder der Vorjahreswert ist nicht positiv.",
    "cash_flow_unavailable": "Keine Cashflow-Daten verfügbar.",
    "cash_flow_rows_missing": "Cashflow-Zeilen fehlen.",
    "provider_fcf_inconsistent": "Die Cashflow-Angaben des Anbieters widersprechen sich.",
    "market_values_unavailable": "Börsenwert, Aktienzahl oder Kurs fehlt.",
    "market_cap_inconsistent": "Der Börsenwert passt nicht zu Aktienzahl und Kurs.",
    "no_solution_in_search_range": "Im Suchbereich gibt es keine Lösung.",
    "reconciliation_unavailable": "Kein Quellenabgleich möglich.",
    "edgar_equity_form_unknown": "Aktienform ungeprüft (edgar_equity_form_unknown).",
    "edgar_adr_unsupported": "SEC-Daten werden für ADRs nicht abgerufen.",
    "edgar_us_only": "SEC-Daten gibt es nur für US-Börsenplätze.",
    "edgar_user_agent_missing": "Auf dem Server fehlt die Kennung für SEC-Abrufe.",
    **DCF_BLOCKS,
}


def _day(iso: str) -> str:
    """Write an ISO date in German."""
    return vd.format_date(date.fromisoformat(iso))


def _label(fact_id: str) -> str:
    """Name one fact id of ``analysis_bundle``; an id without a name stays itself."""
    if label := _LABELS.get(fact_id):
        return label
    head, _, tail = fact_id.rpartition(".")
    if head == "revenue":
        return f"Umsatz GJ {tail.removeprefix('FY')}"
    if head == "revenue.growth":
        return f"Umsatzwachstum GJ {tail.removeprefix('FY')}"
    if head == "pe_history":
        return f"KGV zum {_day(tail)}"
    if head == "sec.event":
        return f"Meldung {tail}"
    if head in _RATE_LABELS:
        return _RATE_LABELS[head].format(int(tail[1:]))
    if fact_id.startswith("estimate."):
        return "Schätzung: " + ", ".join(_ESTIMATE_PARTS.get(part, part) for part in fact_id.split(".")[1:])
    return fact_id


def _reason(code: str | None) -> str:
    """Say in German why a fact has no value."""
    code = code or ""
    if text := _REASONS.get(code):
        return text
    if code.startswith(("missing:", "invalid:")):
        return "Fehlt beim Anbieter oder ist dort unbrauchbar."
    return f"Nicht verfügbar ({code or 'ohne Angabe'})."


def _amount(number: Decimal, unit: str | None) -> str:
    """Write a number of the bundle in German with its unit."""
    if unit == "fraction":
        return f"{_german(number * 100, 2)} %"
    if unit == "x":
        return f"{_german(number, 1)}x"
    places = 0 if number == number.to_integral_value() else 2
    if unit is None:
        return _german(number, places)
    if unit in _COUNT_UNITS and abs(number) < 1_000_000:
        return _german(number, places) + _COUNT_UNITS[unit]
    if unit.endswith("/share"):
        return f"{_german(number, 2)} {unit.removesuffix('/share')} je Aktie"
    name = _COUNT_UNITS.get(unit, f" {unit}")
    for size, word in ((Decimal("1e9"), "Mrd."), (Decimal("1e6"), "Mio.")):
        if abs(number) >= size:
            return f"{_german(number / size, 2)} {word}{name}"
    return f"{_german(number, 2)}{name}"


def _fact_cell(fact: Mapping) -> dict[str, object]:
    """Build the value cell of one fact; a missing value is "n. v." with its reason."""
    value = fact["value"]
    if value is None:
        return _cell(NOT_AVAILABLE, reason=_reason(fact.get("reason")))
    return _cell(value if isinstance(value, str) else _amount(Decimal(str(value)), fact.get("unit")))


def _dated(fact: Mapping) -> str:
    """Name the period of a fact, or without one the day it was retrieved."""
    period = fact.get("period") or {}
    if "start" in period:
        return f"{_day(period['start'])} – {_day(period['end'])}"
    if day := period.get("date") or period.get("end"):
        return _day(day)
    return f"Abruf {_day(fact['as_of'][:10])}"


def _source(fact: Mapping) -> str:
    """Name the source of a fact."""
    return _SOURCES.get(fact["source"], fact["source"])


def facts_view(result: Mapping) -> dict[str, object]:
    """List the dated facts and the reverse DCF of a ``facts`` result.

    :param result: Stored result with the fact bundle in ``bundle``.
    :return: JSON-ready view model; every table row is a label and three value cells.
    """
    bundle = result["bundle"]
    return {
        "ticker": bundle["ticker"],
        "as_of": _format_timestamp(datetime.fromisoformat(bundle["as_of"])),
        "tables": [
            {
                "title": title,
                "caption": None,
                "header": list(TABLE_HEADER),
                "rows": [
                    [_label(fact["id"]), _fact_cell(fact), _cell(_dated(fact)), _cell(_source(fact))]
                    for fact in bundle["sections"][section]
                ],
            }
            for section, title in SECTION_TITLES.items()
        ],
    }


def listing_view(result: Mapping, now: datetime) -> dict[str, object]:
    """Add to the facts what the session has to confirm for a valuation, or why there is none.

    :param result: Stored result of a ``facts`` request.
    :param now: Current time.
    :return: ``facts_view`` with a note and ``valuation``: the ``form`` or its ``note``.
    """
    try:
        valuation = {"form": confirmation_form(result, now), "note": None}
    except SessionUnavailable as exc:
        valuation = {"form": None, "note": str(exc)}
    return {
        **facts_view(result),
        "note": DEMO_FACTS_NOTE if result["bundle"]["synthetic"] else FACTS_NOTE,
        "valuation": valuation,
    }


def session_view(detail: ValuationDetail, now: datetime) -> dict[str, object]:
    """Describe the temporary report of a session with an editor that cannot save.

    :param detail: Report of ``analysis_session.session_detail``.
    :param now: Valuation time.
    :return: JSON-ready view model; its scenarios are empty until a draft is previewed.
    """
    report = detail.document.effective_report_set()
    scenarios = []
    for scenario in vd.SCENARIO_ORDER:
        view = ScenarioView(scenario, vd.SCENARIO_LABELS[scenario], None, report.currency, NOT_AVAILABLE, None)
        scenarios.append({
            "label": view.label,
            "notices": [],
            "assumptions": None,
            "calculation": {**_calculation(view, None, {}), "empty_note": NO_DRAFT_TEXT},
            "sensitivity": None,
            "limits": _limits(()),
        })
    return {
        "notice": SESSION_NOTICE,
        "data_notes": {
            "label": "Offene Punkte und Hinweise zur Datenbasis",
            "notes": list(detail.data_notes),
            "empty_note": "Keine offenen Punkte.",
        },
        "history": _history(report, detail),
        "scenario_choice": {"label": "Szenario", "default": vd.SCENARIO_LABELS[Scenario.BASE]},
        "scenarios": scenarios,
        "editor": editor_view(detail, now=now, save_blocked=SESSION_SAVE_NOTE),
    }


def session_preview(detail: ValuationDetail, draft: Draft, now: datetime) -> dict[str, object]:
    """Calculate an unsaved draft on the temporary report and mark its result.

    :param detail: Report of ``analysis_session.session_detail``.
    :param draft: Input of one scenario.
    :param now: Valuation time.
    :return: Editor state as for a stored stock; its preview names the session inputs.
    :raises DraftConflict: If the draft was opened on other confirmations or facts.
    """
    state = preview_view(detail, draft, now)
    if state["preview"]:
        state["preview"]["notices"].append(SESSION_NOTICE)
    return state


def proposal_view(
    detail: ValuationDetail, result: Mapping, bundle: Mapping, now: datetime,
) -> dict[str, object]:
    """Value the three driver sets of a model answer on the temporary report.

    :param detail: Report of ``analysis_session.session_detail``.
    :param result: Stored result of the ``assessment`` request.
    :param bundle: Fact bundle of the originating ``facts`` result.
    :param now: Valuation time.
    :return: Values with their margins, and one form per scenario for the preview editor.
    :raises ValueError: With a German reason if the answer gives no scenarios.
    """
    document = detail.document
    try:
        proposed = proposed_scenarios(detail, result["output"], public_bundle(bundle), now)
        forms = []
        for assumptions in proposed.assumptions:
            form = proposal_form(assumptions)
            draft = Draft(
                assumptions.scenario, dict(form.values), form.first_year_end.isoformat(),
                document.revision, document.data_version, form.confirmed, form.investment_phase,
            )
            forms.append({
                "key": assumptions.scenario.value,
                "values": draft.values,
                "first_year_end": draft.first_year_end,
                "confirmed": draft.confirmed,
                "investment_phase": draft.investment_phase,
                "state": session_preview(detail, draft, now),
            })
    except AnalysisScenarioError as exc:
        raise ValueError(PROPOSAL_FAILURES[exc.code]) from None
    except ArithmeticError:
        raise ValueError(PROPOSAL_OVERFLOW_TEXT) from None
    rows: list[list[object]] = [["Wert je Aktie"], ["Letzter Schlusskurs"], ["Sicherheitsmarge"]]
    for comparison in (proposed.comparisons.get(scenario) for scenario in vd.SCENARIO_ORDER):
        blocked = " · ".join(vd.blocking_texts(comparison.calculation.result.issues)) or None
        price, margin = comparison.price_major, comparison.discount_to_model_percent
        cells = (
            _cell(
                vd.format_per_share(comparison.model_value, comparison.reporting_currency),
                comparison.model_value, reason=blocked,
            ),
            _cell(
                NOT_AVAILABLE if price is None else vd.format_per_share(price, comparison.price_currency),
                price, reason="Kein Kurs vorhanden",
            ),
            _cell(
                NOT_AVAILABLE if margin is None else f"{_german(margin, 2)} %", margin,
                reason=None if margin is not None else blocked or (
                    f"Kein Kursvergleich: {comparison_reason_text(comparison)}"
                ),
            ),
        )
        for row, cell in zip(rows, cells, strict=True):
            row.append(cell)
    return {
        "title": PROPOSAL_TITLE,
        "notes": [SESSION_NOTICE, PROPOSAL_NOTE],
        "table": _table(
            PROPOSAL_TITLE, ("Ergebnis", *(vd.SCENARIO_LABELS[scenario] for scenario in vd.SCENARIO_ORDER)), rows,
        ),
        "base_revision": document.revision,
        "data_version": document.data_version,
        "scenarios": forms,
        "apply_label": "Für diese Sitzung übernehmen",
    }


def _driver(value: object) -> str:
    """Write one proposed driver; all numbers of a driver set are fractions."""
    if value is None:
        return "keiner"
    if isinstance(value, str):
        return value
    values = value if isinstance(value, list) else [value]
    return " · ".join(_amount(Decimal(str(item)), "fraction") for item in values)


@dataclass(frozen=True, slots=True)
class AssessmentReport:
    """Validated v1 report plus assessment metadata kept outside the closed envelope."""

    report: AnalysisReport
    facts_id: str | None
    model: str
    skill_version: int
    output_schema_version: int
    warnings: tuple[Finding, ...]
    opportunities_reason: str | None = None


def _resolve_facts_id(
    result: Mapping,
    facts_id: str | None,
    bundle_facts_id: str | None,
) -> str | None:
    """Verify that result, expected id and bundle id refer to the same facts job."""
    stored = result.get("facts_id")
    if stored is not None and (type(stored) is not str or not stored.strip()):
        raise ValueError("facts_id_invalid")
    if facts_id is not None and (type(facts_id) is not str or not facts_id.strip()):
        raise ValueError("facts_id_invalid")
    if bundle_facts_id is not None and (type(bundle_facts_id) is not str or not bundle_facts_id.strip()):
        raise ValueError("facts_id_invalid")
    if stored is not None and facts_id is not None and stored != facts_id:
        raise ValueError("facts_id_mismatch")
    origin = facts_id if facts_id is not None else stored
    if bundle_facts_id is not None and (origin is None or bundle_facts_id != origin):
        raise ValueError("facts_id_mismatch")
    return origin


def _parse_temporal_utc(value: object, path: str) -> datetime:
    """Parse an ISO 8601 timestamp into UTC, rejecting naive or malformed values."""
    if type(value) is not str or not value.strip():
        raise ReportValidationError("invalid_date", path, "ISO 8601 timestamp required")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ReportValidationError("invalid_date", path, "invalid timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ReportValidationError("invalid_date", path, "timezone offset required")
    return parsed.astimezone(UTC)


def _source_id(prefix: str, raw: str) -> str:
    """Return a deterministic source id compatible with ``analysis_report``."""
    if prefix == "fact" and _SOURCE_ID_RE.fullmatch(raw):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def _source_kind(section: str, fact: Mapping) -> SourceKind:
    """Map a bundle section and source name onto a ``SourceKind``."""
    source = fact["source"]
    if source == "app":
        return SourceKind.MODEL
    if source == "sec-edgar":
        return SourceKind.FILING if section == "sec_events" else SourceKind.FUNDAMENTALS
    if section == "sec_events":
        return SourceKind.FILING
    if section in ("revenue", "fundamentals", "reconciliation"):
        return SourceKind.FUNDAMENTALS
    return SourceKind.MARKET_DATA


def _report_source_for_fact(
    section: str, fact: Mapping, registry: dict[str, ReportSource]
) -> str:
    """Register a sanitized ``ReportSource`` for a bundle fact and return its id."""
    sid = _source_id("fact", fact["id"])
    if sid in registry:
        return sid
    url_raw = fact.get("url")
    url: str | None = None
    if url_raw is not None:
        url = _validate_https_url(url_raw, f"sources.{sid}.url")
    published_raw = fact.get("published_at")
    published_at: date | datetime | None = None
    if isinstance(published_raw, str) and published_raw.strip():
        if len(published_raw) == 10 and published_raw[4] == "-":
            published_at = _parse_date(published_raw, f"sources.{sid}.published_at")
        else:
            published_at = _parse_temporal_utc(published_raw, f"sources.{sid}.published_at")
    reference_raw = fact.get("reference")
    reference = (
        reference_raw[:256]
        if isinstance(reference_raw, str) and reference_raw.strip()
        else None
    )
    label = f"{_label(fact['id'])} ({_source(fact)})"[:256]
    registry[sid] = ReportSource(
        id=sid,
        kind=_source_kind(section, fact),
        label=label,
        url=url,
        published_at=published_at,
        reference=reference,
    )
    return sid


def _report_source_for_url(url: str, registry: dict[str, ReportSource]) -> str:
    """Register a sanitized web ``ReportSource`` for a cited https URL and return its id."""
    checked = _validate_https_url(url, "sources.url")
    sid = _source_id("web", checked)
    if sid not in registry:
        registry[sid] = ReportSource(id=sid, kind=SourceKind.WEB, label=checked[:256], url=checked)
    return sid


def _decimal_value(raw: object) -> Decimal | None:
    """Convert a JSON number (never bool) into an exact finite ``Decimal``."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float, Decimal)):
        return None
    try:
        value = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _metric_from_fact(
    name: str,
    fact: Mapping | None,
    section: str | None,
    *,
    bundle_as_of: datetime,
    listing_currency: str,
    registry: dict[str, ReportSource],
    fallback_reason: str,
    period_label: str | None = None,
) -> ReportMetric:
    """Map one allowlisted bundle fact onto a ``ReportMetric`` without hiding gaps."""
    if fact is None or section is None:
        return ReportMetric(
            value=None, unit=None, period=None, provenance="app", as_of=bundle_as_of,
            reason=fallback_reason,
        )
    provenance = fact["source"][:64] if isinstance(fact.get("source"), str) and fact["source"].strip() else "app"
    try:
        fact_as_of = _parse_temporal_utc(fact.get("as_of"), f"metrics.{name}.as_of")
    except ReportValidationError:
        fact_as_of = bundle_as_of
    raw_value = fact.get("value")
    if raw_value is None:
        return ReportMetric(
            value=None, unit=None, period=None, provenance=provenance, as_of=fact_as_of,
            reason=_reason(fact.get("reason"))[:256],
        )
    value = _decimal_value(raw_value)
    if value is None:
        return ReportMetric(
            value=None, unit=None, period=None, provenance=provenance, as_of=fact_as_of,
            reason=_reason(fact.get("reason"))[:256],
        )
    unit_raw = fact.get("unit")
    if name == "last_close":
        unit = f"{unit_raw}/share" if isinstance(unit_raw, str) and unit_raw else None
        if unit != f"{listing_currency}/share":
            return ReportMetric(
                value=None, unit=None, period=None, provenance=provenance, as_of=fact_as_of,
                reason=_reason("currency_mismatch"),
            )
    elif name == "revenue_yoy_growth":
        unit = "fraction" if unit_raw == "fraction" else None
    else:
        unit = unit_raw if isinstance(unit_raw, str) and unit_raw else None
    period_raw = fact.get("period") or {}
    period: ReportPeriod | None = None
    try:
        if "end" in period_raw and isinstance(period_raw["end"], str):
            end = _parse_date(period_raw["end"], f"metrics.{name}.period.end")
            start = (
                _parse_date(period_raw["start"], f"metrics.{name}.period.start")
                if isinstance(period_raw.get("start"), str)
                else None
            )
            label = period_label or period_raw.get("label") or f"FY{end.year}"
            period = ReportPeriod(label=str(label)[:64], end=end, start=start)
        elif "date" in period_raw and isinstance(period_raw["date"], str):
            day = _parse_date(period_raw["date"], f"metrics.{name}.period.end")
            period = ReportPeriod(label=(period_label or day.isoformat())[:64], end=day)
        elif name == "market_cap":
            day = fact_as_of.date()
            period = ReportPeriod(label=f"Stand {day.isoformat()}", end=day)
    except ReportValidationError:
        period = None
    if unit is None or period is None:
        return ReportMetric(
            value=None, unit=None, period=None, provenance=provenance, as_of=fact_as_of,
            reason="Zeitraum oder Einheit fehlt.",
        )
    try:
        candidate = ReportMetric(
            value=value, unit=unit, period=period, provenance=provenance, as_of=fact_as_of,
            source_ids=("placeholder",),
        )
        _validate_metric_contract(name, candidate, listing_currency)
    except ReportValidationError as exc:
        reason = (
            "Währung oder Einheit ungültig."
            if exc.code in ("invalid_currency", "invalid_unit")
            else "Wert außerhalb des zulässigen Bereichs."
        )
        return ReportMetric(
            value=None, unit=None, period=None, provenance=provenance, as_of=fact_as_of,
            reason=reason,
        )
    sid = _report_source_for_fact(section, fact, registry)
    return ReportMetric(
        value=value, unit=unit, period=period, provenance=provenance, as_of=fact_as_of,
        source_ids=(sid,),
    )


def _latest_revenue_facts(
    public: Mapping,
) -> tuple[Mapping | None, Mapping | None, str | None]:
    """Select the newest ``revenue.FY*`` fact and its matching ``revenue.growth.FY*`` fact."""
    annual = [
        fact for fact in public["sections"]["revenue"]
        if fact["id"].startswith("revenue.FY") and isinstance((fact.get("period") or {}).get("end"), str)
    ]
    if not annual:
        fallback = next(iter(public["sections"]["revenue"]), None)
        return fallback, None, None
    latest = max(annual, key=lambda fact: fact["period"]["end"])
    token = latest["id"].removeprefix("revenue.")
    latest_end = latest["period"]["end"]
    growth = next(
        (
            fact for fact in public["sections"]["revenue"]
            if fact["id"].startswith("revenue.growth.")
            and (fact.get("period") or {}).get("end") == latest_end
        ),
        None,
    )
    return latest, growth, token


def assessment_report(
    result: Mapping,
    bundle: Mapping,
    *,
    run_id: str,
    completed_at: datetime | None = None,
    facts_id: str | None = None,
    bundle_facts_id: str | None = None,
    valuation_code: str | None = None,
) -> AssessmentReport:
    """Map a validated assessment and its originating public facts into ``AnalysisReport``.

    Only allowlisted public facts (``public_bundle``) enter the validator and the report
    model; private overrides, owner assumptions, prompts, secrets and raw statements are
    excluded. Legacy schema v1 outputs without ``opportunities`` stay readable with an
    explicit reason and never convert a positive scenario into a factual claim.

    :param result: Stored result of ``backend.adhoc_llm``: ``output``, ``model``,
        ``skill_version``, ``as_of`` (and optionally ``facts_id``, ``completed_at``).
    :param bundle: Originating fact bundle of the ``facts`` request.
    :param run_id: Stable identifier for the assessment run.
    :param completed_at: UTC completion timestamp; falls back to ``result["completed_at"]``.
    :param facts_id: Expected originating facts request id.
    :param bundle_facts_id: Facts request id that produced ``bundle``.
    :param valuation_code: Optional block code from ``DCF_BLOCKS``; unknown codes are ignored.
    :return: ``AssessmentReport`` containing the validated v1 ``AnalysisReport`` and metadata.
    :raises ValueError: If validation, origin binding or timestamp checks fail.
    """
    origin_facts_id = _resolve_facts_id(result, facts_id, bundle_facts_id)
    public = public_bundle(bundle)
    bundle_as_of = _parse_temporal_utc(public["as_of"], "as_of")
    result_as_of = _parse_temporal_utc(result["as_of"], "as_of")
    if result_as_of != bundle_as_of:
        raise ValueError("as_of_mismatch")
    if completed_at is None:
        completed = _parse_utc_datetime(result.get("completed_at"), "completed_at")
    else:
        completed = completed_at
    model = result.get("model")
    if type(model) is not str or not model.strip():
        raise ValueError("invalid_model")
    skill_version = result.get("skill_version")
    if type(skill_version) is not int or skill_version < 1:
        raise ValueError("invalid_skill_version")

    raw = json.dumps(result["output"], ensure_ascii=False).encode("utf-8", "surrogatepass")
    try:
        output, findings = _checked_output(raw, public)
    except _Failure as exc:
        raise ValueError(exc.detail or exc.code) from None

    fact_locations = {
        fact["id"]: (section, fact)
        for section, items in public["sections"].items()
        for fact in items
    }
    identity = {fact["id"]: fact for fact in public["sections"]["identity"]}
    symbol = identity["identity.ticker"]["value"]
    name = identity.get("identity.name", {}).get("value") or symbol
    venue = identity["identity.exchange"]["value"]
    currency = identity["identity.trading_currency"]["value"]
    listing = ReportListing(name=name, symbol=symbol, venue=venue, currency=currency)

    registry: dict[str, ReportSource] = {}

    def map_statements(entries: list[Mapping]) -> tuple[ReportStatement, ...]:
        mapped: list[ReportStatement] = []
        for entry in entries:
            source_ids: list[str] = []
            seen: set[str] = set()
            for fact_id in entry.get("fact_ids", []):
                section, fact = fact_locations[fact_id]
                sid = _report_source_for_fact(section, fact, registry)
                if sid not in seen:
                    seen.add(sid)
                    source_ids.append(sid)
            for url in entry.get("urls", []):
                sid = _report_source_for_url(url, registry)
                if sid not in seen:
                    seen.add(sid)
                    source_ids.append(sid)
            mapped.append(ReportStatement(text=entry["text"], source_ids=tuple(source_ids)))
        return tuple(mapped)

    summary = map_statements(output["summary"])
    if "opportunities" in output:
        opportunities = map_statements(output["opportunities"])
        opportunities_reason = None
    else:
        opportunities = ()
        opportunities_reason = LEGACY_OPPORTUNITIES_MISSING_TEXT
    risks = map_statements(output["risks"])

    rev_fact, growth_fact, rev_token = _latest_revenue_facts(public)
    fcf_loc = fact_locations.get("rdcf.base_fcf")
    close_loc = fact_locations.get("price.last_close")
    cap_loc = fact_locations.get("price.market_cap")
    metrics = ReportMetrics(
        last_close=_metric_from_fact(
            "last_close", close_loc[1] if close_loc else None, close_loc[0] if close_loc else None,
            bundle_as_of=bundle_as_of, listing_currency=currency, registry=registry,
            fallback_reason=_reason("prices_unavailable"),
        ),
        market_cap=_metric_from_fact(
            "market_cap", cap_loc[1] if cap_loc else None, cap_loc[0] if cap_loc else None,
            bundle_as_of=bundle_as_of, listing_currency=currency, registry=registry,
            fallback_reason=_reason("market_values_unavailable"),
        ),
        latest_annual_revenue=_metric_from_fact(
            "latest_annual_revenue", rev_fact, "revenue" if rev_fact else None,
            bundle_as_of=bundle_as_of, listing_currency=currency, registry=registry,
            fallback_reason=_reason("revenue_unavailable"),
            period_label=rev_token,
        ),
        revenue_yoy_growth=_metric_from_fact(
            "revenue_yoy_growth", growth_fact, "revenue" if growth_fact else None,
            bundle_as_of=bundle_as_of, listing_currency=currency, registry=registry,
            fallback_reason=_reason("revenue_missing_or_base_not_positive"),
            period_label=rev_token,
        ),
        eligible_fcf=_metric_from_fact(
            "eligible_fcf", fcf_loc[1] if fcf_loc else None, fcf_loc[0] if fcf_loc else None,
            bundle_as_of=bundle_as_of, listing_currency=currency, registry=registry,
            fallback_reason=_reason("cash_flow_unavailable"),
        ),
    )

    scenario_reason = DCF_BLOCKS.get(valuation_code, SCENARIOS_UNAVAILABLE_TEXT)
    report = AnalysisReport(
        schema_version=1,
        run_id=run_id,
        completed_at=completed,
        as_of=bundle_as_of,
        listing=listing,
        summary=summary,
        opportunities=opportunities,
        risks=risks,
        metrics=metrics,
        sources=tuple(registry.values()),
        scenarios=UnavailableScenarios(
            origin="web_assessment",
            reason=scenario_reason,
            as_of=bundle_as_of,
        ),
    )
    warnings = tuple(finding for finding in findings if not finding.blocking)
    return AssessmentReport(
        report=report,
        facts_id=origin_facts_id,
        model=model,
        skill_version=skill_version,
        output_schema_version=output["schema_version"],
        warnings=warnings,
        opportunities_reason=opportunities_reason,
    )


def assessment_view(
    result: Mapping,
    bundle: Mapping,
    *,
    facts_id: str | None = None,
    bundle_facts_id: str | None = None,
) -> dict[str, object]:
    """Describe the model answer of an ``assessment`` result with its sources.

    The answer is checked again as the runner checks it, so nothing the validator rejects
    is ever drawn.

    :param result: Stored result of ``backend.adhoc_llm``: ``output``, ``model``,
        ``skill_version`` and ``as_of``.
    :param bundle: Fact bundle of the originating ``facts`` result.
    :param facts_id: Expected originating facts request id.
    :param bundle_facts_id: Facts request id that produced ``bundle``.
    :return: JSON-ready view model; a rejected answer has ``rejected`` and no model content.
    """
    rejected = {"title": ASSESSMENT_TITLE, "rejected": REJECTED_TEXT}
    try:
        _resolve_facts_id(result, facts_id, bundle_facts_id)
        public = public_bundle(bundle)
        if _parse_temporal_utc(result["as_of"], "as_of") != _parse_temporal_utc(public["as_of"], "as_of"):
            return rejected
        # Surrogates pass into the bytes, so the validator sees and refuses them.
        raw = json.dumps(result["output"], ensure_ascii=False).encode("utf-8", "surrogatepass")
        output, findings = _checked_output(raw, public)
        meta = [
            f"Modell: {result['model']}",
            f"Skill-Version: {result['skill_version']}",
            f"Stand der Fakten: {_format_timestamp(datetime.fromisoformat(result['as_of']))}",
        ]
        drivers = output["scenario_drivers"]
        # The validator leaves some drivers without an upper bound; one too large to write is rejected here.
        values = {name: [_driver(drivers[key].get(name)) for key in SCENARIOS] for name in DRIVER_LABELS}
    except (_Failure, ArithmeticError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return rejected
    facts = {fact["id"]: fact for section in public["sections"].values() for fact in section}
    web_sourced = {finding.path for finding in findings if finding.code == "web_sourced_number"}
    values["investment_phase_reason"] = [
        f"{reason} ({WEB_SOURCED_NOTE})"
        if f"scenario_drivers.{key}.investment_phase_reason" in web_sourced else reason
        for key, reason in zip(SCENARIOS, values["investment_phase_reason"])
    ]

    def statement(path: str, entry: Mapping) -> dict[str, object]:
        """Join one statement with what it cites."""
        sources = [facts[fact_id] for fact_id in entry.get("fact_ids", [])]
        return {
            "text": entry["text"],
            "flag": WEB_SOURCED_NOTE if path in web_sourced else None,
            "sources": [
                *(
                    {
                        "text": " · ".join(
                            (f"{_label(fact['id'])}: {_fact_cell(fact)['display']}", _dated(fact), _source(fact))
                        ),
                        "url": fact.get("url"),
                    }
                    for fact in sources
                ),
                *({"text": url, "url": url} for url in entry.get("urls", [])),
            ],
        }

    sections = []
    for key, title in STATEMENT_SECTIONS.items():
        if key not in output:
            if key == "opportunities":
                sections.append({
                    "title": title,
                    "statements": [{"text": LEGACY_OPPORTUNITIES_MISSING_TEXT, "flag": None, "sources": []}],
                })
            continue
        if output[key]:
            sections.append({
                "title": title,
                "statements": [statement(f"{key}[{index}]", entry) for index, entry in enumerate(output[key])],
            })
    sections += [
        {
            "title": f"Begründung Szenario „{title}“",
            "statements": [statement(f"scenario_drivers.{key}.rationale", drivers[key]["rationale"])],
        }
        for key, title in SCENARIOS.items()
    ]
    return {
        "title": ASSESSMENT_TITLE,
        "rejected": None,
        "meta": meta,
        "sections": sections,
        "drivers": {
            "title": DRIVERS_TITLE,
            "caption": DRIVERS_CAPTION,
            "header": ["Treiber", *SCENARIOS.values()],
            "rows": [[label, *map(_cell, values[name])] for name, label in DRIVER_LABELS.items()],
        },
    }


def _demo_statement(text: str, *fact_ids: str, urls: tuple[str, ...] = ()) -> dict[str, object]:
    """Build one invented statement of the demo answer."""
    return {"text": text, "fact_ids": list(fact_ids), "urls": list(urls)}


def _demo_drivers(
    growth: list[float], margin: float, wacc: float, terminal: float, roic: float, text: str,
) -> dict[str, object]:
    """Build one invented driver set of the demo answer."""
    return {
        "revenue_growth": growth,
        "ebit_margin": [margin] * 5,
        "tax_rate": 0.2,
        "da_pct_revenue": 0.04,
        "capex_pct_revenue": 0.08,
        "nwc_pct_revenue_change": 0.01,
        "wacc": wacc,
        "terminal_growth": terminal,
        "sustainable_roic": roic,
        "investment_phase_reason": None,
        "rationale": _demo_statement(text, "revenue.growth.FY2026"),
    }


# Invented answer about the invented facts of ``demo_bundle``; it passes the same validator.
_DEMO_OUTPUT = {
    "schema_version": 2,
    "summary": [_demo_statement(
        "Der Umsatz stieg zuletzt um 8,64 % auf 220 Mrd. USD. Bei 10 % geforderter Rendite preist der Kurs "
        "ein FCF-Wachstum von 7,2 % ein.",
        "revenue.FY2026", "revenue.growth.FY2026", "rdcf.discount_rate.r10", "rdcf.implied_growth.r10",
    )],
    "business_model": [_demo_statement(
        "Erfundenes Beispiel: Wiederkehrende Software-Erlöse tragen den Großteil des Geschäfts.",
        urls=("https://example.com/demo/geschaeftsmodell",),
    )],
    "opportunities": [_demo_statement(
        "Das Umsatzwachstum lag zuletzt bei 8,64 %; Analysten erwarten für das laufende Jahr im Mittel 12 USD "
        "Gewinn je Aktie.",
        "revenue.growth.FY2026", "estimate.eps.current_year.avg",
    )],
    "risks": [
        _demo_statement(
            "Das KGV lag zuletzt bei 29 nach 30 im Jahr davor; eine niedrigere Bewertung würde den Kurs belasten.",
            "pe_history.2026-06-30", "pe_history.2025-06-30",
        ),
        _demo_statement(
            "Ein einzelner Großkunde soll für 40 % des Umsatzes stehen.",
            urls=("https://example.com/demo/kundenstruktur",),
        ),
    ],
    "plausibility": [_demo_statement(
        "Handels- und Berichtswährung stimmen überein, der Reverse DCF ist damit vergleichbar.",
        "identity.trading_currency", "identity.reporting_currency",
    )],
    "events": [_demo_statement(
        "Am 23.10.2026 meldete das Unternehmen einen Wechsel in einem Führungsgremium.", "sec.event.1",
    )],
    "scenario_drivers": {
        "cautious": _demo_drivers(
            [0.1236, 0.05, 0.05, 0.04, 0.04], 0.3, 0.1, 0.02, 0.12,
            "Das Jahreswachstum bleibt unter dem letzten Umsatzplus von 8,64 %.",
        ),
        "base": _demo_drivers(
            [0.1664, 0.08, 0.07, 0.06, 0.05], 0.32, 0.09, 0.025, 0.15,
            "Das Jahreswachstum startet nahe dem letzten Umsatzplus von 8,64 % und normalisiert sich.",
        ),
        "optimistic": _demo_drivers(
            [0.21, 0.1, 0.09, 0.08, 0.07], 0.34, 0.08, 0.03, 0.18,
            "Das Jahreswachstum liegt über dem letzten Umsatzplus von 8,64 %.",
        ),
    },
}


def _demo_facts(ticker: str) -> dict[str, object]:
    """Invent the facts of any ticker, in the form of ``backend.adhoc_facts``."""
    analysis = demo_bundle(Company(
        f"Synthetisch {ticker}", ticker, "NYQ", "USD", ("ad hoc",), ticker, equity_form=EquityForm.SHARE,
    ))
    as_of = datetime.fromisoformat(analysis["retrieved_at"])
    code = "issuer_bank" if ticker == "BANK" else "identity_unconfirmed"
    # Rows a valuation needs and the demo of the analysis tabs does not have.
    added = {
        "cash": {"Depreciation And Amortization": 9e9},
        "balance": {
            "Current Assets": 90e9, "Current Liabilities": 60e9, "Current Debt": 5e9, "Ordinary Shares Number": 7e9,
        },
    }
    statements = analysis | {
        name: pd.concat([analysis[name], pd.DataFrame(rows, index=analysis[name].columns).T])
        for name, rows in added.items()
    }
    statements["info"] = analysis["info"] | {"quoteType": "EQUITY"}
    return {
        "bundle": build_bundle(analysis, None, (), None, analysis["sec_events"], as_of=as_of),
        "statements": encode_statements(statements, pd.Series([7e9], index=[pd.Timestamp(as_of.date())])),
        "valuation": {"code": code, "reason": DCF_BLOCKS[code]},
    }


class _MemoryStore(AdhocStore):
    """``AdhocStore`` that keeps its records in memory, so the demo writes no file."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        """Keep the records by folder and request id."""
        super().__init__(Path("adhoc-demo"), clock=clock)  # The folder is never used.
        self._records: dict[tuple[str, str], str] = {}

    def _write(self, folder: str, request_id: str, body: Mapping[str, object]) -> None:
        """Keep one record as the text a file would hold."""
        self._records[folder, request_id] = json.dumps(body, allow_nan=False)

    def _delete(self, folder: str, request_id: str) -> None:
        """Drop one in-memory record if present."""
        self._records.pop((folder, request_id), None)

    def _read(self, folder: str, request_id: str) -> dict[str, object] | None:
        """Return a copy of one record, or ``None``."""
        text = self._records.get((folder, request_id))
        return None if text is None else json.loads(text)

    def jobs(self) -> list[AdhocJob]:
        """Return the unexpired requests, oldest first."""
        jobs = (self.job(request_id) for folder, request_id in list(self._records) if folder == "requests")
        return sorted((job for job in jobs if job is not None), key=lambda job: (job.requested_at, job.id))

    def cleanup(self) -> None:
        """Drop the records of expired requests."""
        # Listed first: a request filed meanwhile is not touched.
        keys = list(self._records)
        live = {job.id for job in self.jobs()}
        for key in keys:
            if key[1] not in live:
                self._records.pop(key, None)


class DemoAdhocClient(AdhocRequestClient):
    """The #153 contract over memory, with an invented consumer in place of the Pi.

    Every status question moves a request one step: waiting, running, finished.
    """

    def __init__(self, clock: Callable[[], datetime]) -> None:
        """Keep an empty in-memory inbox with the clock of the app."""
        super().__init__(_MemoryStore(clock))

    def status(self, request_id: str, capability: str | None) -> RequestStatusView | None:
        """Return the state of a request of this session, then let the invented consumer move on."""
        with self._lock:
            view = super().status(request_id, capability)
            if view is not None and not view.is_final:
                self._advance(request_id)
        return view

    def _advance(self, request_id: str) -> None:
        """Move one request a step, as the consumer does between two questions."""
        job = self._store.job(request_id)
        if job is None:
            return
        if self._store.status(job.id) is None:
            self._store.report(job.id, "running")
        elif job.kind == ASSESSMENT_KIND:
            facts = self._store.result(job.facts_id)
            if job.ticker == "VERWORFEN" or facts is None:
                status, reason = FAILURES["invalid_output"]
                self._store.report(job.id, status, reason=reason, code="invalid_output")
            else:
                self._store.finish(job.id, {
                    "output": _DEMO_OUTPUT, "facts_id": job.facts_id, "model": DEMO_MODEL, "skill_version": 3,
                    "as_of": facts["bundle"]["as_of"],
                    "completed_at": self._store.now().astimezone(UTC).isoformat(),
                    "warnings": [],
                })
        elif failure := DEMO_FAILURES.get(job.ticker):
            code, reason = failure
            self._store.report(job.id, "failed", reason=reason, code=code)
        else:
            self._store.finish(job.id, _demo_facts(job.ticker))
