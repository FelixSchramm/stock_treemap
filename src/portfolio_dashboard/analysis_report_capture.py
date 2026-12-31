"""Pure, web-free capture and bounded recovery of authorized assessment reports (#541).

Maps validated web assessment completions strictly from allowlisted public facts onto
the versioned v1 report contract (:mod:`portfolio_dashboard.analysis_report`), persists
them atomically via :class:`AnalysisReportRepository`, recovers unarchived completions
within the raw job lifetime without re-running the model, and binds confirmed web DCF
revisions to the exact originating report.

Kept free of FastAPI, Starlette, Streamlit and ``portfolio_dashboard.web`` imports so
the headless backend runner stays lightweight and decoupled from the web stack.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portfolio_dashboard.analysis_output import Finding
from portfolio_dashboard.analysis_report import (
    _SOURCE_ID_RE,
    AnalysisReport,
    ReportListing,
    ReportMetric,
    ReportMetrics,
    ReportOrigin,
    ReportPeriod,
    ReportScenarios,
    ReportSource,
    ReportStatement,
    ReportValidationError,
    SourceKind,
    UnavailableScenarios,
    _parse_date,
    _parse_utc_datetime,
    _validate_https_url,
    _validate_metric_contract,
    bind_report,
)
from portfolio_dashboard.analysis_report_store import (
    AnalysisReportRepository,
    ReportStoreError,
    SqliteAnalysisReportStore,
    _encode_scenarios,
)
from portfolio_dashboard.backend.adhoc import (
    ASSESSMENT_KIND,
    DCF_BLOCKS,
    AdhocStore,
    ArchiveStatus,
)
from portfolio_dashboard.backend.lock import backend_lock

MAX_ARCHIVE_ATTEMPTS = 5
_RETRYABLE_STORE_CODES = frozenset({"busy", "path", "permissions"})

LEGACY_OPPORTUNITIES_MISSING_TEXT = (
    "Chancen fehlen: Legacy-Einschätzung (Schema v1) enthält keinen eigenen Chancen-Abschnitt."
)
SCENARIOS_UNAVAILABLE_TEXT = "Öffentliche Web-Einschätzung enthält keine bestätigten DCF-Szenarien."
UNSAVED_STORAGE_TEXT = (
    "Bericht konnte nicht im Archiv gespeichert werden; das vorläufige Ergebnis bleibt "
    "bis zum regulären Ablauf verfügbar."
)
UNSAVED_SCENARIOS_TEXT = "DCF-Revision konnte nicht im Archiv gespeichert werden."
ARCHIVE_CONFLICT_TEXT = "Ein Bericht zu dieser Lauf-ID existiert bereits mit abweichendem Inhalt."
FACTS_UNAVAILABLE_ARCHIVE_TEXT = (
    "Zugehörige Fakten sind nicht mehr verfügbar; der Bericht konnte nicht archiviert werden."
)
FACTS_INVALID_ARCHIVE_TEXT = (
    "Zugehörige Fakten sind ungültig oder passen nicht zum Auftrag; keine Archivierung."
)
REPORT_INVALID_ARCHIVE_TEXT = (
    "Die Einschätzung konnte nicht in das Berichtsformat überführt werden; keine Archivierung."
)
REPORT_ABSENT_TEXT = "Kein aktiver archivierter Bericht für diesen Lauf vorhanden."
REPORT_MISMATCH_TEXT = "Der gespeicherte Bericht passt nicht zu diesem Auftrag."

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

_logger = logging.getLogger(__name__)


def _day(iso: str) -> str:
    """Write an ISO date in German."""
    return date.fromisoformat(iso).strftime("%d.%m.%Y")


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


def _source(fact: Mapping) -> str:
    """Name the source of a fact."""
    return _SOURCES.get(fact["source"], fact["source"])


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


@dataclass(frozen=True, slots=True)
class ArchiveOutcome:
    """Result of one archival or bounded recovery attempt for an assessment job."""

    state: str
    report_id: str | None
    created: bool
    code: str | None
    reason: str | None
    attempts: int
    retryable: bool


class _ArchiveInputError(Exception):
    """Permanent input/validation refusal preventing report persistence."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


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
    from portfolio_dashboard.backend.adhoc_llm import (
        _checked_output,
        _Failure,
        public_bundle,
    )

    origin_facts_id = _resolve_facts_id(result, facts_id, bundle_facts_id)
    public = public_bundle(bundle)
    bundle_as_of = _parse_temporal_utc(public["as_of"], "as_of")
    result_as_of = _parse_temporal_utc(result["as_of"], "as_of")
    if result_as_of != bundle_as_of:
        raise ValueError("as_of_mismatch")
    completed = _parse_utc_datetime(result.get("completed_at"), "completed_at") if completed_at is None else completed_at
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
            origin=ReportOrigin.WEB_ASSESSMENT.value,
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


def load_report_store(
    environ: Mapping[str, str],
    *,
    forbidden_roots: tuple[Path, ...] = (),
) -> SqliteAnalysisReportStore | None:
    """Return the configured report store when archival writes are explicitly enabled.

    :param environ: Process environment mapping.
    :param forbidden_roots: Additional directories the SQLite store must stay outside of.
    :return: Configured :class:`SqliteAnalysisReportStore`, or ``None`` while disabled.
    :raises ReportStoreError: If ``REPORTS_DIR`` is set to a relative path.
    """
    if (
        environ.get("REPORTS_ENABLED", "").strip() != "1"
        or environ.get("REPORTS_WRITER_ENABLED", "").strip() != "1"
    ):
        return None
    raw_dir = environ.get("REPORTS_DIR", "").strip()
    if not raw_dir:
        return None
    path = Path(raw_dir)
    if not path.is_absolute():
        raise ReportStoreError("path")
    return SqliteAnalysisReportStore(path, forbidden_roots=forbidden_roots)


def _record_status(
    store: AdhocStore,
    request_id: str,
    outcome: ArchiveOutcome,
) -> None:
    """Persist the content-free archive status record without crashing post-processing."""
    try:
        store.record_archive_status(
            request_id,
            outcome.state,
            report_id=outcome.report_id,
            code=outcome.code,
            reason=outcome.reason,
            attempts=outcome.attempts,
            retryable=outcome.retryable,
        )
    except OSError:
        _logger.warning("Archivierungsstatus konnte nicht gespeichert werden.")


def _build_ingested_report(store: AdhocStore, request_id: str) -> AnalysisReport:
    """Verify the completed assessment against its originating public facts and build v1."""
    from portfolio_dashboard.analysis_bundle import (
        SCHEMA_VERSION as BUNDLE_SCHEMA_VERSION,
    )
    from portfolio_dashboard.analysis_output import (
        SCHEMA_VERSION as OUTPUT_SCHEMA_VERSION,
    )
    from portfolio_dashboard.backend.adhoc_llm import public_bundle

    job = store.job(request_id)
    if job is None or job.kind != ASSESSMENT_KIND or job.consent is not True or not job.facts_id:
        raise _ArchiveInputError("facts_unavailable", FACTS_UNAVAILABLE_ARCHIVE_TEXT)
    grant = store.archival_grant(job.id)
    if grant is None:
        raise _ArchiveInputError("archival_missing", REPORT_INVALID_ARCHIVE_TEXT)
    result = store.result(job.id)
    if result is None:
        raise _ArchiveInputError("report_invalid", REPORT_INVALID_ARCHIVE_TEXT)
    facts_job = store.job(job.facts_id)
    facts_result = store.result(job.facts_id)
    if (
        facts_job is None
        or facts_result is None
        or facts_job.kind != "facts"
        or not hmac.compare_digest(facts_job.session, job.session)
        or not hmac.compare_digest(grant.session, job.session)
        or facts_job.ticker != job.ticker
        or grant.ticker != job.ticker
        or grant.facts_id != job.facts_id
    ):
        raise _ArchiveInputError("facts_unavailable", FACTS_UNAVAILABLE_ARCHIVE_TEXT)
    try:
        raw_bundle = facts_result["bundle"]
        public = public_bundle(raw_bundle)
    except (AttributeError, KeyError, TypeError):
        raise _ArchiveInputError("facts_invalid", FACTS_INVALID_ARCHIVE_TEXT) from None
    if public.get("schema_version") != BUNDLE_SCHEMA_VERSION or public.get("ticker") != job.ticker:
        raise _ArchiveInputError("facts_invalid", FACTS_INVALID_ARCHIVE_TEXT)
    if result.get("facts_id") != job.facts_id:
        raise _ArchiveInputError("facts_invalid", FACTS_INVALID_ARCHIVE_TEXT)
    valuation = facts_result.get("valuation")
    valuation_code = valuation.get("code") if isinstance(valuation, Mapping) else None
    if type(valuation_code) is not str:
        valuation_code = None
    try:
        built = assessment_report(
            result,
            raw_bundle,
            run_id=job.id,
            facts_id=job.facts_id,
            bundle_facts_id=job.facts_id,
            valuation_code=valuation_code,
        )
    except (AttributeError, KeyError, TypeError, ValueError, ReportValidationError):
        raise _ArchiveInputError("report_invalid", REPORT_INVALID_ARCHIVE_TEXT) from None
    if built.output_schema_version != OUTPUT_SCHEMA_VERSION:
        raise _ArchiveInputError("unsupported_schema_version", REPORT_INVALID_ARCHIVE_TEXT)
    return built.report


def archive_assessment(
    store: AdhocStore,
    request_id: str,
    report_store: AnalysisReportRepository,
    *,
    max_attempts: int = MAX_ARCHIVE_ATTEMPTS,
) -> ArchiveOutcome:
    """Persist one completed, authorized assessment once without re-running the model.

    :param store: Local ad-hoc file store holding the job, grant and temporary result.
    :param request_id: Assessment request identifier.
    :param report_store: Target report repository (SQLite on hal in production).
    :param max_attempts: Upper bound on transient recovery attempts before stopping.
    :return: :class:`ArchiveOutcome` describing the durable or observable failure state.
    """
    job = store.job(request_id)
    if job is None or job.kind != ASSESSMENT_KIND or job.consent is not True:
        return ArchiveOutcome("temporary", None, False, None, None, 0, False)
    if store.archival_grant(job.id) is None:
        return ArchiveOutcome("temporary", None, False, None, None, 0, False)
    if (store.status(job.id) or {}).get("status") != "done":
        return ArchiveOutcome("skipped", None, False, None, None, 0, False)

    try:
        # Serialize archival separately from ``llm.lock`` so concurrent passes
        # cannot clobber a terminal ``saved``/``deleted`` status or double-count attempts.
        with backend_lock(store.root / "archive"):
            return _archive_assessment_locked(store, job.id, report_store, max_attempts=max_attempts)
    except TimeoutError:
        return ArchiveOutcome("skipped", None, False, None, None, 0, False)
    except OSError:
        return ArchiveOutcome("unsaved", None, False, "storage_error", UNSAVED_STORAGE_TEXT, 1, True)


def _archive_assessment_locked(
    store: AdhocStore,
    request_id: str,
    report_store: AnalysisReportRepository,
    *,
    max_attempts: int,
) -> ArchiveOutcome:
    """Persist one authorized assessment while holding ``adhoc/archive.lock``."""
    previous = store.archive_status(request_id)
    if previous is not None and previous.state in ("saved", "deleted"):
        return ArchiveOutcome(
            previous.state, previous.report_id, False, previous.code, previous.reason,
            previous.attempts, False,
        )
    if previous is not None and previous.state == "unsaved" and (
        not previous.retryable or previous.attempts >= max_attempts
    ):
        return ArchiveOutcome(
            "unsaved", None, False, previous.code, previous.reason, previous.attempts, False,
        )
    attempts = 1 if previous is None else previous.attempts + 1

    try:
        report = _build_ingested_report(store, request_id)
        ingested = bind_report(
            report,
            origin=ReportOrigin.WEB_ASSESSMENT,
            archived_at=store.now(),
        )
        saved = report_store.save_report(
            ingested,
            original_source=ReportOrigin.WEB_ASSESSMENT.value,
        )
    except _ArchiveInputError as exc:
        outcome = ArchiveOutcome("unsaved", None, False, exc.code, exc.reason, attempts, False)
        _record_status(store, request_id, outcome)
        return outcome
    except ReportStoreError as exc:
        if exc.code == "deleted_replay":
            outcome = ArchiveOutcome("deleted", None, False, None, None, attempts, False)
            _record_status(store, request_id, outcome)
            return outcome
        if exc.code == "conflict":
            outcome = ArchiveOutcome(
                "unsaved", None, False, "archive_conflict", ARCHIVE_CONFLICT_TEXT, attempts, False,
            )
            _record_status(store, request_id, outcome)
            return outcome
        retryable = exc.code in _RETRYABLE_STORE_CODES and attempts < max_attempts
        outcome = ArchiveOutcome(
            "unsaved", None, False, f"storage_{exc.code}", UNSAVED_STORAGE_TEXT, attempts, retryable,
        )
        _record_status(store, request_id, outcome)
        return outcome
    except OSError:
        retryable = attempts < max_attempts
        outcome = ArchiveOutcome(
            "unsaved", None, False, "storage_error", UNSAVED_STORAGE_TEXT, attempts, retryable,
        )
        _record_status(store, request_id, outcome)
        return outcome

    outcome = ArchiveOutcome(
        "saved", saved.report.report_id, saved.created, None, None, attempts, False,
    )
    _record_status(store, request_id, outcome)
    return outcome


def recover_unarchived_assessments(
    store: AdhocStore,
    report_store: AnalysisReportRepository,
    *,
    max_attempts: int = MAX_ARCHIVE_ATTEMPTS,
) -> list[ArchiveOutcome]:
    """Recover unexpired authorized ``done`` assessments before cleanup without LLM calls.

    :param store: Local ad-hoc file store.
    :param report_store: Target report repository.
    :param max_attempts: Upper bound on transient retry attempts per job.
    :return: Outcomes for every eligible job attempted in this pass.
    """
    outcomes: list[ArchiveOutcome] = []
    for job in store.jobs():
        if job.kind != ASSESSMENT_KIND or job.consent is not True:
            continue
        if (store.status(job.id) or {}).get("status") != "done":
            continue
        if store.archival_grant(job.id) is None:
            continue
        previous = store.archive_status(job.id)
        if previous is not None and previous.state in ("saved", "deleted"):
            continue
        if previous is not None and previous.state == "unsaved" and (
            not previous.retryable or previous.attempts >= max_attempts
        ):
            continue
        outcomes.append(archive_assessment(store, job.id, report_store, max_attempts=max_attempts))
    return outcomes


def pick_scenario_source_ids(report: AnalysisReport) -> tuple[str, ...]:
    """Choose a known source ID from ``report.sources`` for attached DCF revisions."""
    for source in report.sources:
        if source.id == "rdcf.base_fcf":
            return (source.id,)
    for source in report.sources:
        if source.kind is SourceKind.FUNDAMENTALS:
            return (source.id,)
    return (report.sources[0].id,)


def attach_web_scenarios(
    report_store: AnalysisReportRepository,
    *,
    run_id: str,
    ticker: str,
    bundle_as_of: datetime,
    build_scenarios: Callable[[AnalysisReport], tuple[ReportScenarios | None, str | None]],
    calculated_at: datetime,
) -> dict[str, object]:
    """Attach confirmed web DCF results strictly to the exact originating report.

    Never creates a report, never touches watchlist intents, never overwrites imported
    Claude reports, and treats identical normalized scenario payloads as idempotent replays.

    :param report_store: Private report repository.
    :param run_id: Assessment job ID bound to ``ReportOrigin.WEB_ASSESSMENT``.
    :param ticker: Normalized ticker symbol of the assessment job.
    :param bundle_as_of: UTC cut-off timestamp of the originating facts bundle.
    :param build_scenarios: Callback deriving ``AvailableScenarios`` (or a block reason)
        using sources from the exact stored report.
    :param calculated_at: UTC timestamp of the confirmed DCF calculation.
    :return: JSON-ready binding summary without private forms or internal error strings.
    """
    try:
        stored = report_store.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, run_id)
    except ReportStoreError as exc:
        return {
            "state": "unsaved",
            "report_id": None,
            "revision_number": None,
            "created": False,
            "code": f"storage_{exc.code}",
            "reason": UNSAVED_SCENARIOS_TEXT,
        }
    if stored is None:
        return {
            "state": "absent",
            "report_id": None,
            "revision_number": None,
            "created": False,
            "reason": REPORT_ABSENT_TEXT,
        }
    report = stored.ingested.report
    if (
        stored.ingested.origin is not ReportOrigin.WEB_ASSESSMENT
        or report.run_id != run_id
        or report.listing.symbol != ticker
        or report.as_of != bundle_as_of
    ):
        return {
            "state": "mismatch",
            "report_id": None,
            "revision_number": None,
            "created": False,
            "reason": REPORT_MISMATCH_TEXT,
        }
    scenarios, block_reason = build_scenarios(report)
    if scenarios is None:
        return {
            "state": "blocked",
            "report_id": stored.report_id,
            "revision_number": None,
            "created": False,
            "reason": block_reason or SCENARIOS_UNAVAILABLE_TEXT,
        }
    try:
        canonical = _encode_scenarios(scenarios)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
        revision, created = report_store.attach_dcf_revision(
            stored.report_id,
            scenarios,
            calculated_at=calculated_at.astimezone(UTC),
            idempotency_key=f"web-dcf-{digest}",
        )
    except ReportStoreError as exc:
        if exc.code in ("not_found", "deleted_replay"):
            return {
                "state": "absent",
                "report_id": None,
                "revision_number": None,
                "created": False,
                "reason": REPORT_ABSENT_TEXT,
            }
        return {
            "state": "unsaved",
            "report_id": stored.report_id,
            "revision_number": None,
            "created": False,
            "code": f"storage_{exc.code}",
            "reason": UNSAVED_SCENARIOS_TEXT,
        }
    except OSError:
        return {
            "state": "unsaved",
            "report_id": stored.report_id,
            "revision_number": None,
            "created": False,
            "code": "storage_error",
            "reason": UNSAVED_SCENARIOS_TEXT,
        }
    return {
        "state": "attached" if created else "unchanged",
        "report_id": stored.report_id,
        "revision_number": revision.revision_number,
        "created": created,
        "reason": None,
    }


def format_archive_status(
    *,
    grant_present: bool,
    archive_status: ArchiveStatus | None,
) -> dict[str, object] | None:
    """Return a compact, content-free archive status view for authorized jobs only."""
    if not grant_present and archive_status is None:
        return None
    if archive_status is None:
        return {"state": "pending", "report_id": None, "code": None, "reason": None}
    return {
        "state": archive_status.state,
        "report_id": archive_status.report_id,
        "code": archive_status.code,
        "reason": archive_status.reason,
    }
