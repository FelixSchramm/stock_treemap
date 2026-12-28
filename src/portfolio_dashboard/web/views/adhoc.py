"""Ad-hoc analysis in the web app (#156, #342): view models and the fake adapter of the demo.

The view models turn a stored result of the #153 contract (the fact bundle of a ``facts``
request, the model answer of an ``assessment`` request) into German value cells, and the
temporary report of ``analysis_session`` into the preview editor and the three scenarios of
the model. In the demo ``DemoAdhocClient`` stands in for the inbox and the Pi worker. It
keeps everything in memory, invents every number and calls nothing.
"""

import json
from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.analysis_bundle import build_bundle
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


def assessment_view(result: Mapping, bundle: Mapping) -> dict[str, object]:
    """Describe the model answer of an ``assessment`` result with its sources.

    The answer is checked again as the runner checks it, so nothing the validator rejects
    is ever drawn.

    :param result: Stored result of ``backend.adhoc_llm``: ``output``, ``model``,
        ``skill_version`` and ``as_of``.
    :param bundle: Fact bundle of the originating ``facts`` result.
    :return: JSON-ready view model; a rejected answer has ``rejected`` and no model content.
    """
    rejected = {"title": ASSESSMENT_TITLE, "rejected": REJECTED_TEXT}
    try:
        public = public_bundle(bundle)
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

    sections = [
        {
            "title": title,
            "statements": [statement(f"{key}[{index}]", entry) for index, entry in enumerate(output[key])],
        }
        for key, title in STATEMENT_SECTIONS.items()
        if output[key]
    ]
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
    "schema_version": 1,
    "summary": [_demo_statement(
        "Der Umsatz stieg zuletzt um 8,64 % auf 220 Mrd. USD. Bei 10 % geforderter Rendite preist der Kurs "
        "ein FCF-Wachstum von 7,2 % ein.",
        "revenue.FY2026", "revenue.growth.FY2026", "rdcf.discount_rate.r10", "rdcf.implied_growth.r10",
    )],
    "business_model": [_demo_statement(
        "Erfundenes Beispiel: Wiederkehrende Software-Erlöse tragen den Großteil des Geschäfts.",
        urls=("https://example.com/demo/geschaeftsmodell",),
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
                    "output": _DEMO_OUTPUT, "model": DEMO_MODEL, "skill_version": 2,
                    "as_of": facts["bundle"]["as_of"], "warnings": [],
                })
        elif failure := DEMO_FAILURES.get(job.ticker):
            code, reason = failure
            self._store.report(job.id, "failed", reason=reason, code=code)
        else:
            self._store.finish(job.id, _demo_facts(job.ticker))
