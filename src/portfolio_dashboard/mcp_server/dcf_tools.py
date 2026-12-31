"""MCP tools for three-case FCFF-DCF calculations and Depot portfolio fit (#521).

Reuses the existing pure domain modules (``dcf.py``, ``analysis_session.py``,
``analysis_scenarios.py``, ``fundamentals_normalization.py`` and
``valuation_detail.py``) without storing anything, fetching URLs, supplying
financial defaults or issuing buy/sell advice.
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.analysis_output import (
    FORECAST_YEARS,
    SCALAR_DRIVERS,
    SCENARIOS,
    SERIES_DRIVERS,
)
from portfolio_dashboard.analysis_scenarios import scenario_assumptions
from portfolio_dashboard.analysis_session import (
    HARD_BLOCKS,
    NO_REPORT_TEXT,
    NO_STATEMENTS_TEXT,
    SESSION_CONFIRMED,
    SESSION_ISSUE,
    SessionUnavailable,
    _document,
    _normalized,
)
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS
from portfolio_dashboard.dcf import (
    MODEL_VERSION,
    ScenarioValuationSet,
    _context,
    calculate_scenarios,
)
from portfolio_dashboard.fundamentals import (
    CapitalStructure,
    CurrentSharesPeriod,
    EvidenceKind,
    FieldProvenance,
    FlowPeriod,
    FundamentalField,
    FundamentalObservation,
    FundamentalReportSet,
    FundamentalSource,
    FundamentalUnit,
    InstantPeriod,
    IssuerKind,
    ManualAdjustment,
    PeriodKind,
    QualityIssue,
    QualityStatus,
    UnitKind,
    VerifiedFundamentalIdentity,
)
from portfolio_dashboard.fundamentals_normalization import (
    INFO_KEYS,
    PROVIDER,
    OwnerConfirmations,
    ProviderExpectation,
    ProviderStatements,
    build_report_set,
    normalize_statements,
)
from portfolio_dashboard.fundamentals_provider import convert_frame
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.intrinsic_models import InputReference, Scenario
from portfolio_dashboard.mcp_server.analysis_tools import (
    NO_STORED_ANALYSIS_MESSAGE,
    _norm_upper,
)
from portfolio_dashboard.mcp_server.depot_tools import (
    NO_WEIGHT_REASON,
    _figure,
    _format_decimal,
)
from portfolio_dashboard.mcp_server.value_facts import (
    _UUID4_RE,
    FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
    MASTER_BUNDLE_MISSING_MESSAGE,
    SHARE_REQUIRED_MESSAGE,
    FreshLoadService,
    _demo_analysis_for_company,
    _non_equity_reason_for_symbol,
    _resolve_stored_share,
    read_master_bundle,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    PositionActivity,
    ProviderMapping,
    QuoteUnit,
    ValueStatus,
)
from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import CORRELATION_WEEKS
from portfolio_dashboard.scenarios import (
    ManualPriority,
    ManualPurpose,
    ManualValue,
    ScenarioDocument,
)
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotError
from portfolio_dashboard.treemap import NO_CATEGORY_LABEL, group_categories
from portfolio_dashboard.value_facts import build_value_facts
from portfolio_dashboard.watchlist_quotes import UNVERIFIED_MAPPING
from portfolio_dashboard.watchlist_view import reason_label
from portfolio_dashboard.web.views.watchlist import NOT_CALCULATED_REASON

MANUAL_SUPPLEMENT_LABEL = "von Hand ergänzt"
NO_AMOUNT_REASON = "Kein Anlagebetrag angegeben."
NO_CATEGORY_REASON = "Für diese Aktie ist keine Kategorie hinterlegt."
NO_PRICE_REASON = "Aktueller Kurs fehlt."
NO_BASE_REVENUE_REASON = "Umsatzbasis des letzten Geschäftsjahres fehlt."
NO_CORRELATION_FOR_SHARE_REASON = (
    "Für dieses Wertpapier ist keine 49-Wochen-Korrelation gespeichert."
)
CURRENCY_MISMATCH_PRICE_REASON = (
    "Handelswährung ({trading}) und Berichtswährung ({reporting}) weichen ab; "
    "ohne Wechselkurs wird keine Sicherheitsmarge berechnet."
)

_PERIOD_END_TOLERANCE = timedelta(days=10)
_PERCENT_PRECISION = Decimal("0.01")
_MAX_TITLE_LEN = 500
_MAX_URL_LEN = 2000
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PERCENT_UNITS = frozenset({"%", "percent", "prozent"})
_FRACTION_UNITS = frozenset({"fraction", "anteil", "ratio"})
_SHARE_UNITS = frozenset({"shares", "stück", "stueck", "pieces"})

_FIELDS_BY_NAME: dict[str, FundamentalField] = {
    field.value: field for field in vd.EDITABLE_FIELDS
}
_SCENARIO_MAP: dict[str, Scenario] = {scenario.value: scenario for scenario in Scenario}
_REQUIRED_CASE_KEYS = frozenset(SCENARIOS)
_REQUIRED_SUPPLEMENT_FIELDS = frozenset(
    {
        "field",
        "period",
        "value",
        "source_title",
        "source_link",
        "source_date",
        "confirmed_by_owner",
    }
)
_CASH_FLOW_BLOCK_CODES = frozenset(
    {
        "historical_fcff_not_positive",
        "historical_ebit_not_positive",
        "nonpositive_sustainable_fcff",
        "no_positive_operating_value",
        "no_positive_common_equity_value",
    }
)


@dataclass(frozen=True, slots=True)
class _ValidatedSupplement:
    """One validated, owner-confirmed supplement for a missing DCF input."""

    field: str
    period: str
    value: Decimal
    unit: str
    currency: str | None
    source_title: str
    source_link: str
    source_date: str


@dataclass(frozen=True, slots=True)
class _LoadedDcfContext:
    """Normalized inputs gathered for either a stored share or a fresh-load UUID4."""

    document: ScenarioDocument
    symbol: str | None
    name: str | None
    isin: str | None
    venue: str | None
    trading_currency: str | None
    reporting_currency: str
    price: Decimal | None
    price_as_of: str | None
    price_reason: str | None
    fx_conversion: dict[str, object] | None
    base_revenue: Decimal | None
    base_revenue_as_of: str | None
    gaps: tuple[dict[str, object], ...]
    as_of: datetime


def _parse_decimal(raw: object, field_name: str) -> Decimal:
    """Parse one finite numeric JSON value as exact ``Decimal`` (rejecting booleans)."""
    if isinstance(raw, bool) or raw is None:
        raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")
        return raw
    if isinstance(raw, int | float):
        try:
            value = Decimal(str(raw))
        except InvalidOperation:
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.") from None
        if not value.is_finite():
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")
        return value
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.") from None
        if not value.is_finite():
            raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")
        return value
    raise ToolError(f"Ungültiger Zahlenwert für Feld '{field_name}'.")


def _validate_cases(cases: object) -> dict[str, dict[str, object]]:
    """Validate that exactly three DCF cases with all required scenario drivers are given.

    :param cases: Raw mapping keyed by ``cautious``, ``base``, ``optimistic``.
    :return: Normalized driver dicts ready for ``analysis_scenarios.scenario_assumptions``.
    :raises ToolError: Naming the offending field when any case or input is invalid.
    """
    if not isinstance(cases, Mapping):
        raise ToolError("Feld 'cases' muss ein Objekt mit cautious, base und optimistic sein.")
    provided = set(cases.keys())
    missing = sorted(_REQUIRED_CASE_KEYS - provided)
    extra = sorted(str(key) for key in (provided - _REQUIRED_CASE_KEYS))
    if missing:
        raise ToolError(
            f"Feld 'cases' benötigt genau drei Fälle (cautious, base, optimistic); "
            f"es fehlen: {', '.join(missing)}."
        )
    if extra:
        raise ToolError(
            f"Feld 'cases' erlaubt nur cautious, base und optimistic; "
            f"unbekannt: {', '.join(extra)}."
        )

    normalized: dict[str, dict[str, object]] = {}
    for case_name in SCENARIOS:
        raw_case = cases[case_name]
        prefix = f"cases.{case_name}"
        if not isinstance(raw_case, Mapping):
            raise ToolError(f"Feld '{prefix}' muss ein Objekt mit den Szenario-Eingaben sein.")

        entry: dict[str, object] = {}
        for name in SERIES_DRIVERS:
            field_path = f"{prefix}.{name}"
            if name not in raw_case or raw_case[name] is None:
                raise ToolError(f"Pflichtfeld '{field_path}' fehlt.")
            raw_series = raw_case[name]
            if not isinstance(raw_series, Sequence) or isinstance(raw_series, str | bytes):
                raise ToolError(f"Feld '{field_path}' muss eine Liste mit {FORECAST_YEARS} Werten sein.")
            if len(raw_series) != FORECAST_YEARS:
                raise ToolError(
                    f"Feld '{field_path}' benötigt genau {FORECAST_YEARS} Jahreswerte."
                )
            values = [_parse_decimal(item, f"{field_path}[{idx}]") for idx, item in enumerate(raw_series)]
            if name == "revenue_growth" and any(v <= -1 for v in values):
                raise ToolError(f"Feld '{field_path}': Umsatzwachstum muss größer als -1 sein.")
            if name == "ebit_margin" and any(v < -1 or v > 1 for v in values):
                raise ToolError(f"Feld '{field_path}': EBIT-Marge muss zwischen -1 und 1 liegen.")
            entry[name] = [str(v) for v in values]

        scalars: dict[str, Decimal] = {}
        for name in SCALAR_DRIVERS:
            field_path = f"{prefix}.{name}"
            if name not in raw_case or raw_case[name] is None:
                raise ToolError(f"Pflichtfeld '{field_path}' fehlt.")
            value = _parse_decimal(raw_case[name], field_path)
            if name == "tax_rate" and not (0 <= value < 1):
                raise ToolError(f"Feld '{field_path}': Steuersatz muss in [0, 1) liegen.")
            if name in ("da_pct_revenue", "capex_pct_revenue") and value < 0:
                raise ToolError(f"Feld '{field_path}' darf nicht negativ sein.")
            if name == "wacc" and value <= 0:
                raise ToolError(f"Feld '{field_path}': Diskontierungszins (wacc) muss größer als 0 sein.")
            if name == "terminal_growth" and value < 0:
                raise ToolError(f"Feld '{field_path}': Ewiges Wachstum darf nicht negativ sein.")
            if name == "sustainable_roic" and value <= 0:
                raise ToolError(f"Feld '{field_path}': Nachhaltiger ROIC muss größer als 0 sein.")
            scalars[name] = value
            entry[name] = str(value)

        if scalars["terminal_growth"] >= scalars["wacc"]:
            raise ToolError(
                f"Feld '{prefix}.terminal_growth' muss kleiner als '{prefix}.wacc' sein."
            )
        if scalars["terminal_growth"] >= scalars["sustainable_roic"]:
            raise ToolError(
                f"Feld '{prefix}.terminal_growth' muss kleiner als '{prefix}.sustainable_roic' sein."
            )

        raw_rationale = raw_case.get("rationale")
        if raw_rationale is None:
            rationale_text = f"Szenario {case_name}"
        elif isinstance(raw_rationale, Mapping):
            raw_text = raw_rationale.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                raise ToolError(f"Feld '{prefix}.rationale.text' darf nicht leer sein.")
            rationale_text = raw_text.strip()
        elif isinstance(raw_rationale, str):
            if not raw_rationale.strip():
                raise ToolError(f"Feld '{prefix}.rationale' darf nicht leer sein.")
            rationale_text = raw_rationale.strip()
        else:
            raise ToolError(f"Feld '{prefix}.rationale' muss Text sein.")
        entry["rationale"] = {"text": rationale_text}

        raw_phase = raw_case.get("investment_phase_reason")
        if raw_phase is not None:
            if not isinstance(raw_phase, str) or not raw_phase.strip():
                raise ToolError(f"Feld '{prefix}.investment_phase_reason' darf nicht leer sein.")
            entry["investment_phase_reason"] = raw_phase.strip()
        else:
            entry["investment_phase_reason"] = None

        normalized[case_name] = entry
    return normalized


def _validate_source_link(raw_link: object, field_name: str) -> str:
    """Validate that a supplement source link is text-only HTTPS URL syntax without fetching."""
    if not isinstance(raw_link, str):
        raise ToolError(f"Ergänzung für '{field_name}': 'source_link' fehlt oder ist kein Text.")
    link = raw_link.strip()
    if not link or len(link) > _MAX_URL_LEN:
        raise ToolError(f"Ergänzung für '{field_name}': 'source_link' ist leer oder zu lang.")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in link):
        raise ToolError(f"Ergänzung für '{field_name}': 'source_link' enthält ungültige Zeichen.")
    try:
        parts = urlsplit(link)
    except ValueError:
        raise ToolError(f"Ergänzung für '{field_name}': 'source_link' ist keine gültige URL.") from None
    if parts.scheme != "https" or not parts.hostname:
        raise ToolError(
            f"Ergänzung für '{field_name}': 'source_link' muss eine gültige https-URL sein."
        )
    return link


def _validate_iso_date(raw_date: object, label: str) -> str:
    """Validate a strict ``YYYY-MM-DD`` date string."""
    if not isinstance(raw_date, str):
        raise ToolError(f"{label}: 'source_date' fehlt oder ist kein Datum (JJJJ-MM-TT).")
    text = raw_date.strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ToolError(f"{label}: 'source_date' muss das Format JJJJ-MM-TT haben.")
    try:
        date.fromisoformat(text)
    except ValueError:
        raise ToolError(f"{label}: 'source_date' ist kein gültiges Datum.") from None
    return text


def _period_matches(period_obj: object, period_text: str) -> bool:
    """Return True when ``period_text`` matches a fundamental period label, ``FY<year>`` or ISO date."""
    target = period_text.strip()
    if isinstance(period_obj, FlowPeriod):
        short = f"FY{period_obj.end.year}"
        return (
            target.upper() == short
            or target.upper() == period_obj.fiscal_label.upper()
            or target == period_obj.end.isoformat()
        )
    if isinstance(period_obj, InstantPeriod | CurrentSharesPeriod):
        return target == period_obj.as_of.isoformat()
    return False


def _period_label_short(period_obj: object) -> str:
    """Return a concise identifier (``FY2025`` or ``YYYY-MM-DD``) for gaps and error texts."""
    if isinstance(period_obj, FlowPeriod):
        return f"FY{period_obj.end.year}"
    if isinstance(period_obj, InstantPeriod | CurrentSharesPeriod):
        return period_obj.as_of.isoformat()
    return ""


def _observation_unit_str(observation: FundamentalObservation, currency: str) -> tuple[str, str | None]:
    """Return ``(unit, currency)`` strings describing an observation's contract unit."""
    kind = vd.unit_kind(observation.field)
    if kind is UnitKind.RATE:
        return "fraction", None
    if kind is UnitKind.SHARES:
        return "shares", None
    return currency, currency


def _report_set_gaps(report_set: FundamentalReportSet) -> list[dict[str, object]]:
    """Build gap descriptors for every editable missing observation in ``report_set``."""
    gaps: list[dict[str, object]] = []
    for obs in report_set.effective_observations:
        if obs.field not in vd.EDITABLE_FIELDS or obs.status is ValueStatus.AVAILABLE:
            continue
        unit, ccy = _observation_unit_str(obs, report_set.currency)
        gaps.append(
            {
                "field": obs.field.value,
                "period": _period_label_short(obs.period),
                "unit": unit,
                "currency": ccy,
                "reason": f"{vd.FIELD_NAMES[obs.field]} fehlt.",
                "can_supplement": True,
                "code": obs.status.value,
            }
        )
    return gaps


def _merge_gaps(*groups: Sequence[dict[str, object]]) -> tuple[dict[str, object], ...]:
    """Deduplicate gap entries by ``(field, period)`` while preserving order."""
    seen: set[tuple[str, str | None]] = set()
    merged: list[dict[str, object]] = []
    for group in groups:
        for item in group:
            field_name = str(item.get("field", ""))
            period = item.get("period")
            period_key = str(period) if period is not None else None
            key = (field_name, period_key)
            if key not in seen:
                seen.add(key)
                merged.append(item)
    return tuple(merged)


def _gap_matches(gap: Mapping[str, object], field_name: str, period_text: str) -> bool:
    """Return True when ``gap`` describes ``field_name`` and ``period_text``."""
    if str(gap.get("field", "")).strip().lower() != field_name:
        return False
    gap_period = gap.get("period")
    if gap_period is None:
        return False
    return str(gap_period).strip().upper() == period_text.strip().upper()


def _parse_supplement_value_and_unit(
    field_name: str,
    raw_value: object,
    raw_unit: object,
    raw_currency: object,
    reporting_currency: str,
) -> tuple[Decimal, str, str | None]:
    """Validate supplement value, unit and currency against the field contract."""
    value = _parse_decimal(raw_value, field_name)
    unit_text = raw_unit.strip() if isinstance(raw_unit, str) and raw_unit.strip() else None
    currency_text = (
        raw_currency.strip().upper()
        if isinstance(raw_currency, str) and raw_currency.strip()
        else None
    )

    if field_name == "revenue":
        effective_ccy = currency_text or (unit_text.upper() if unit_text else None)
        if effective_ccy is None:
            raise ToolError(
                f"Ergänzung für '{field_name}': 'currency' fehlt (erwartet {reporting_currency})."
            )
        if effective_ccy != reporting_currency or (
            unit_text is not None and unit_text.upper() != reporting_currency
        ):
            raise ToolError(
                f"Ergänzung für '{field_name}': Währung '{effective_ccy}' passt nicht zur "
                f"Berichtswährung '{reporting_currency}'."
            )
        if value <= 0:
            raise ToolError(f"Ergänzung für '{field_name}' muss größer als 0 sein.")
        return value, reporting_currency, reporting_currency

    field_enum = _FIELDS_BY_NAME[field_name]
    kind = vd.unit_kind(field_enum)
    if kind is UnitKind.MONEY:
        effective_ccy = currency_text or (unit_text.upper() if unit_text else None)
        if effective_ccy is None:
            raise ToolError(
                f"Ergänzung für '{field_name}': 'currency' fehlt (erwartet {reporting_currency})."
            )
        if effective_ccy != reporting_currency or (
            unit_text is not None and unit_text.upper() != reporting_currency
        ):
            raise ToolError(
                f"Ergänzung für '{field_name}': Währung '{effective_ccy}' passt nicht zur "
                f"Berichtswährung '{reporting_currency}'."
            )
        if field_enum not in {FundamentalField.EBIT, FundamentalField.OPERATING_NWC} and value < 0:
            raise ToolError(f"Ergänzung für '{field_name}' darf nicht negativ sein.")
        return value, reporting_currency, reporting_currency

    if kind is UnitKind.RATE:
        if currency_text is not None:
            raise ToolError(
                f"Ergänzung für '{field_name}': Zinssatz/Steuersatz erwartet 'unit' (% oder fraction), keine Währung."
            )
        if unit_text is None:
            raise ToolError(
                f"Ergänzung für '{field_name}': 'unit' fehlt (erwartet '%' oder 'fraction')."
            )
        lower_unit = unit_text.lower()
        if lower_unit in _PERCENT_UNITS:
            with localcontext(_context()):
                value = value / Decimal(100)
            canonical_unit = "fraction"
        elif lower_unit in _FRACTION_UNITS:
            canonical_unit = "fraction"
        else:
            raise ToolError(
                f"Ergänzung für '{field_name}': Einheit '{unit_text}' ungültig (erwartet '%' oder 'fraction')."
            )
        if not (0 <= value < 1):
            raise ToolError(f"Ergänzung für '{field_name}': Steuersatz muss in [0, 1) liegen.")
        return value, canonical_unit, None

    if currency_text is not None:
        raise ToolError(
            f"Ergänzung für '{field_name}': Aktienzahl erwartet 'unit' ('shares'), keine Währung."
        )
    if unit_text is None or unit_text.lower() not in _SHARE_UNITS:
        raise ToolError(
            f"Ergänzung für '{field_name}': 'unit' fehlt oder ungültig (erwartet 'shares')."
        )
    if field_enum is FundamentalField.OUTSTANDING_SHARES and value <= 0:
        raise ToolError(f"Ergänzung für '{field_name}' muss größer als 0 sein.")
    if value < 0:
        raise ToolError(f"Ergänzung für '{field_name}' darf nicht negativ sein.")
    return value, "shares", None


def _latest_annual_end(observations: Sequence[FundamentalObservation]) -> date | None:
    """Return the newest complete fiscal-year EBIT end date in ``observations``."""
    annual_ends = [
        obs.period.end
        for obs in observations
        if obs.field is FundamentalField.EBIT
        and isinstance(obs.period, FlowPeriod)
        and obs.period.kind is PeriodKind.FISCAL_YEAR
        and obs.period.complete
    ]
    return max(annual_ends) if annual_ends else None


def _revenue_gap_if_missing(
    report_set: FundamentalReportSet,
    base_rev: Decimal | None,
) -> list[dict[str, object]]:
    """Return a single ``revenue`` gap for the latest fiscal year when ``base_rev`` is missing."""
    if base_rev is not None:
        return []
    latest_end = _latest_annual_end(report_set.effective_observations)
    if latest_end is None:
        return []
    return [
        {
            "field": "revenue",
            "period": f"FY{latest_end.year}",
            "unit": report_set.currency,
            "currency": report_set.currency,
            "reason": NO_BASE_REVENUE_REASON,
            "can_supplement": True,
            "code": "missing",
        }
    ]


def _apply_supplements(
    document: ScenarioDocument,
    gaps: Sequence[dict[str, object]],
    raw_supplements: object,
    base_revenue: Decimal | None,
    base_revenue_as_of: str | None,
    now: datetime,
) -> tuple[ScenarioDocument, Decimal | None, str | None, list[_ValidatedSupplement]]:
    """Validate and attach owner-confirmed supplements for missing fields only.

    Never overwrites an available own value and never fetches ``source_link``.
    """
    if raw_supplements is None:
        return document, base_revenue, base_revenue_as_of, []
    if not isinstance(raw_supplements, list):
        raise ToolError("Feld 'supplements' muss eine Liste sein.")

    reporting_currency = document.originals.currency
    effective_obs = list(document.effective_report_set().effective_observations)
    applied: list[_ValidatedSupplement] = []
    seen_keys: set[tuple[str, str]] = set()
    updated_doc = document
    resolved_revenue = base_revenue
    resolved_revenue_as_of = base_revenue_as_of

    for index, raw in enumerate(raw_supplements):
        if not isinstance(raw, Mapping):
            raise ToolError(f"Ergänzung #{index + 1} muss ein Objekt sein.")
        raw_field = raw.get("field")
        if not isinstance(raw_field, str) or not raw_field.strip():
            raise ToolError(f"Ergänzung #{index + 1}: Pflichtfeld 'field' fehlt.")
        field_name = raw_field.strip().lower()
        if field_name not in _FIELDS_BY_NAME and field_name != "revenue":
            raise ToolError(f"Ergänzung für unbekanntes oder nicht ergänzbares Feld '{field_name}'.")

        label = f"Ergänzung für '{field_name}'"
        if raw.get("confirmed_by_owner") is not True:
            raise ToolError(
                f"{label}: 'confirmed_by_owner' muss exakt true sein (erst nach ausdrücklicher Bestätigung)."
            )

        raw_period = raw.get("period")
        if not isinstance(raw_period, str) or not raw_period.strip():
            raise ToolError(f"{label}: Pflichtfeld 'period' fehlt.")
        period_text = raw_period.strip()

        raw_title = raw.get("source_title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise ToolError(f"{label}: Pflichtfeld 'source_title' fehlt.")
        source_title = raw_title.strip()
        if len(source_title) > _MAX_TITLE_LEN:
            raise ToolError(f"{label}: 'source_title' darf höchstens {_MAX_TITLE_LEN} Zeichen lang sein.")

        source_link = _validate_source_link(raw.get("source_link"), field_name)
        source_date = _validate_iso_date(raw.get("source_date"), label)

        value, unit, currency = _parse_supplement_value_and_unit(
            field_name,
            raw.get("value"),
            raw.get("unit"),
            raw.get("currency"),
            reporting_currency,
        )

        dup_key = (field_name, period_text.upper())
        if dup_key in seen_keys:
            raise ToolError(f"{label}: Doppelte Ergänzung für Zeitraum '{period_text}'.")
        seen_keys.add(dup_key)

        in_gaps = any(_gap_matches(gap, field_name, period_text) for gap in gaps)

        if field_name == "revenue":
            if resolved_revenue is not None:
                raise ToolError(
                    f"{label}: Eigener Wert ist bereits vorhanden und darf nicht ersetzt werden."
                )
            latest_end = _latest_annual_end(effective_obs)
            if latest_end is None or period_text.upper() not in {
                f"FY{latest_end.year}",
                latest_end.isoformat(),
            }:
                raise ToolError(
                    f"{label}: Ergänzung muss sich auf das letzte Geschäftsjahr "
                    f"('{f'FY{latest_end.year}' if latest_end is not None else ''}') beziehen."
                )
            latest_label = f"FY{latest_end.year}"
            if not (
                in_gaps
                or any(_gap_matches(gap, field_name, latest_label) for gap in gaps)
            ):
                raise ToolError(
                    f"{label}: Zeitraum '{period_text}' steht nicht in der Lückenliste (gaps)."
                )
            resolved_revenue = value
            resolved_revenue_as_of = latest_end.isoformat()
            applied.append(
                _ValidatedSupplement(
                    field_name,
                    latest_label,
                    value,
                    unit,
                    currency,
                    source_title,
                    source_link,
                    source_date,
                )
            )
            continue

        field_enum = _FIELDS_BY_NAME[field_name]
        matches = [
            obs
            for obs in effective_obs
            if obs.field is field_enum and _period_matches(obs.period, period_text)
        ]
        if not matches:
            raise ToolError(
                f"{label}: Zeitraum '{period_text}' passt zu keiner fehlenden Beobachtung in den Daten."
            )
        obs = matches[0]
        if obs.status is ValueStatus.AVAILABLE:
            raise ToolError(
                f"{label}: Eigener Wert für '{period_text}' ist bereits vorhanden und darf nicht ersetzt werden."
            )
        short_period = _period_label_short(obs.period)
        if not (
            in_gaps
            or any(_gap_matches(gap, field_name, short_period) for gap in gaps)
        ):
            raise ToolError(
                f"{label}: Feld steht nicht in der Lückenliste (gaps) und darf nicht ersetzt werden."
            )

        kind = vd.unit_kind(field_enum)
        fundamental_unit = FundamentalUnit(
            kind,
            Decimal(1),
            reporting_currency if kind is UnitKind.MONEY else None,
        )
        source_summary = f"{source_title} ({source_link}, {source_date})"
        replacement = FundamentalObservation(
            obs.field,
            value,
            ValueStatus.AVAILABLE,
            fundamental_unit,
            obs.period,
            obs.report,
            FieldProvenance(
                updated_doc.originals.identity.source,
                EvidenceKind.MANUAL,
                source_summary,
                f"manual supplement for {field_name}",
                MANUAL_SUPPLEMENT_LABEL,
                None,
            ),
        )
        adjustment = ManualAdjustment(
            obs,
            replacement,
            MANUAL_SUPPLEMENT_LABEL,
            now,
            now,
            "chat_confirmed",
            False,
        )
        manual = ManualValue(
            InputReference.from_report_set(updated_doc.originals),
            adjustment,
            ManualPurpose.SUPPLEMENT,
            ManualPriority.MANUAL_WHEN_CONFIRMED,
        )
        updated_doc = vd.add_manual(updated_doc, manual, now)
        effective_obs = list(updated_doc.effective_report_set().effective_observations)
        applied.append(
            _ValidatedSupplement(
                field_name,
                _period_label_short(obs.period),
                value,
                unit,
                currency,
                source_title,
                source_link,
                source_date,
            )
        )

    return updated_doc, resolved_revenue, resolved_revenue_as_of, applied


def _hard_block_payload(code: str, reason: str) -> dict[str, object]:
    """Return the structured refusal payload for hard blocks and unusable cash flows."""
    return {
        "available": False,
        "blocked": True,
        "code": code,
        "reason": reason,
        "cases": None,
        "supplements": [],
        "stored": False,
    }


def _extract_bundle_revenue_base(
    facts: Mapping[str, object],
    report_set: FundamentalReportSet,
) -> tuple[Decimal | None, str | None]:
    """Read the newest annual revenue matching ``report_set``'s latest fiscal year end."""
    annual_ends = [
        obs.period.end
        for obs in report_set.effective_observations
        if obs.field is FundamentalField.EBIT
        and isinstance(obs.period, FlowPeriod)
        and obs.period.kind is PeriodKind.FISCAL_YEAR
        and obs.period.complete
    ]
    if not annual_ends:
        return None, None
    latest_end = max(annual_ends)
    financials = facts.get("financials")
    if not isinstance(financials, Mapping):
        return None, None
    revs = financials.get("revenue")
    if not isinstance(revs, list):
        return None, None
    for item in reversed(revs):
        if not isinstance(item, Mapping):
            continue
        raw_val = item.get("value")
        raw_period = item.get("period")
        if raw_val is None or not isinstance(raw_period, Mapping):
            continue
        end_str = raw_period.get("end")
        if not isinstance(end_str, str):
            continue
        try:
            end_date = date.fromisoformat(end_str)
        except ValueError:
            continue
        if (
            abs(end_date - latest_end) <= _PERIOD_END_TOLERANCE
            and item.get("currency") == report_set.currency
        ):
            val = Decimal(str(raw_val))
            if val > 0:
                return val, end_str
    return None, None


def _extract_fresh_revenue_base(
    bundle: Mapping[str, object],
    report_set: FundamentalReportSet,
) -> tuple[Decimal | None, str | None]:
    """Read the newest annual revenue from a fresh-load ``analysis_bundle`` dict."""
    annual_ends = [
        obs.period.end
        for obs in report_set.effective_observations
        if obs.field is FundamentalField.EBIT
        and isinstance(obs.period, FlowPeriod)
        and obs.period.kind is PeriodKind.FISCAL_YEAR
        and obs.period.complete
    ]
    if not annual_ends:
        return None, None
    latest_end = max(annual_ends)
    sections = bundle.get("sections")
    if not isinstance(sections, Mapping):
        return None, None
    revenue_items = sections.get("revenue")
    if not isinstance(revenue_items, list):
        return None, None
    candidates = [
        fact
        for fact in revenue_items
        if isinstance(fact, Mapping) and str(fact.get("id", "")).startswith("revenue.FY")
    ]
    for fact in sorted(
        candidates,
        key=lambda item: str((item.get("period") or {}).get("end", "")),
        reverse=True,
    ):
        raw_val = fact.get("value")
        period = fact.get("period")
        if isinstance(raw_val, bool) or not isinstance(raw_val, int | float | Decimal):
            continue
        if not isinstance(period, Mapping) or not isinstance(period.get("end"), str):
            continue
        try:
            end_date = date.fromisoformat(period["end"])
        except ValueError:
            continue
        if (
            abs(end_date - latest_end) <= _PERIOD_END_TOLERANCE
            and fact.get("unit") == report_set.currency
        ):
            val = Decimal(str(raw_val))
            if val > 0:
                return val, period["end"]
    return None, None


def _convert_price_to_reporting(
    raw_price: Decimal | None,
    trading_currency: str | None,
    reporting_currency: str,
    fx_info: dict[str, object] | None,
) -> tuple[Decimal | None, str | None]:
    """Convert ``raw_price`` to ``reporting_currency`` using an explicit FX record if needed."""
    if raw_price is None or raw_price <= 0:
        return None, NO_PRICE_REASON
    if not trading_currency or trading_currency == reporting_currency:
        return raw_price, None
    if (
        isinstance(fx_info, Mapping)
        and fx_info.get("from") == trading_currency
        and fx_info.get("to") == reporting_currency
        and fx_info.get("rate") is not None
    ):
        rate = Decimal(str(fx_info["rate"]))
        if rate > 0:
            with localcontext(_context()):
                return raw_price * rate, None
    return None, CURRENCY_MISMATCH_PRICE_REASON.format(
        trading=trading_currency, reporting=reporting_currency
    )


def _document_from_exploration_bundle(
    analysis: Mapping[str, object],
    *,
    isin: str | None,
    now: datetime,
) -> tuple[ScenarioDocument | None, str | None, str | None]:
    """Build a ``ScenarioDocument`` from an exploration bundle when no ValuationDetail exists."""
    info = analysis.get("info") if isinstance(analysis.get("info"), Mapping) else {}
    reporting = info.get("financialCurrency")
    if not isinstance(reporting, str) or not reporting.strip():
        return None, "missing_reporting_currency", "Berichtswährung fehlt."
    reporting = reporting.strip().upper()
    trading = (
        (analysis.get("currencies") or {}).get(analysis["symbol"])
        if isinstance(analysis.get("currencies"), Mapping)
        else None
    ) or info.get("currency")
    trading = trading.strip().upper() if isinstance(trading, str) and trading.strip() else reporting

    income, inc_err = convert_frame(analysis.get("income"))
    balance, bal_err = convert_frame(analysis.get("balance"))
    cash, cash_err = convert_frame(analysis.get("cash"))
    if inc_err or bal_err or cash_err or income is None or balance is None or cash is None:
        return None, "missing_statements", NO_STATEMENTS_TEXT

    retrieved_raw = analysis.get("retrieved_at")
    try:
        retrieved_at = datetime.fromisoformat(retrieved_raw) if isinstance(retrieved_raw, str) else now
    except ValueError:
        retrieved_at = now

    dated_shares = None
    if "Ordinary Shares Number" in balance.rows:
        entries = [
            (end, val)
            for end, val in balance.rows["Ordinary Shares Number"].items()
            if val is not None and val > 0
        ]
        if entries:
            dated_shares = tuple(sorted(entries))
    if dated_shares is None:
        undated = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
        if isinstance(undated, int | float) and not isinstance(undated, bool) and undated > 0:
            dated_shares = ((retrieved_at.date(), Decimal(str(undated))),)
    if dated_shares is None:
        return None, "missing_shares", NO_STATEMENTS_TEXT

    filtered_info = {key: info.get(key) for key in INFO_KEYS}
    try:
        statements = ProviderStatements(
            retrieved_at,
            info=filtered_info,
            dated_shares=dated_shares,
            annual_income=income,
            annual_balance=balance,
            annual_cashflow=cash,
        )
        newest = income.period_ends()[0]
        symbol = str(analysis["symbol"])
        exchange = str(analysis.get("exchange") or "NMS")
        inst_id = isin or f"stored:{symbol}"
        listing = VerifiedListing(
            Instrument(
                InstrumentType.STOCK,
                instrument_id=inst_id,
                trading_venue=exchange,
                quote_unit=QuoteUnit(trading, Decimal(1)),
                provider_mapping=ProviderMapping(PROVIDER, symbol),
            ),
            equity_form=EquityForm.SHARE,
        )
        identity = VerifiedFundamentalIdentity(
            listing,
            inst_id,
            inst_id,
            FundamentalSource(PROVIDER, symbol),
            "consolidated",
            IssuerKind.NONFINANCIAL,
            SESSION_CONFIRMED,
            now,
        )
        expectation = ProviderExpectation(reporting, newest.month, newest.day)
        normalized = normalize_statements(identity, statements, expectation)
    except (KeyError, TypeError, ValueError):
        return None, "invalid_statements", NO_STATEMENTS_TEXT

    if normalized.numbers_withheld or normalized.bridge_date is None or normalized.shares_period is None:
        reason = " ".join((NO_REPORT_TEXT, *vd.blocking_texts(normalized.issues)))
        code = normalized.issues[0].code if normalized.issues else "incomplete_report"
        return None, code, reason

    report = build_report_set(
        normalized,
        CapitalStructure(
            identity.issuer_id,
            identity.source,
            normalized.shares_period.as_of,
            1,
            True,
            SESSION_CONFIRMED,
            now,
        ),
        f"{normalized.report.report_set_id}/mcp",
        OwnerConfirmations(True, True, True),
    )
    if report is None:
        return None, "incomplete_report", NO_REPORT_TEXT
    report = replace(report, qualifications=(*report.qualifications, SESSION_ISSUE))
    return vd.new_document(report, now), None, None


def _load_fresh_dcf_context(
    load_id: str,
    fresh_loads: FreshLoadService | None,
    now: datetime,
) -> tuple[_LoadedDcfContext | None, dict[str, object] | None]:
    """Load DCF inputs from a finished fresh-load UUID4."""
    if fresh_loads is None:
        return (
            None,
            {
                "available": False,
                "blocked": False,
                "load_id": load_id,
                "status": "fehlgeschlagen",
                "code": "fresh_load_not_configured",
                "reason": FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
                "cases": None,
                "supplements": [],
                "stored": False,
            },
        )
    error, result = fresh_loads.raw_result(load_id)
    if error is not None or result is None:
        return (
            None,
            {
                **(error or {"available": False, "reason": "Frischladung nicht verfügbar."}),
                "blocked": False,
                "cases": None,
                "supplements": [],
                "stored": False,
            },
        )

    valuation = result.get("valuation")
    val_code = valuation.get("code") if isinstance(valuation, Mapping) else None
    val_reason = valuation.get("reason") if isinstance(valuation, Mapping) else None
    if val_code in HARD_BLOCKS:
        return None, _hard_block_payload(str(val_code), str(val_reason or DCF_BLOCKS[str(val_code)]))

    value_facts = result.get("value_facts") if isinstance(result.get("value_facts"), Mapping) else {}
    vf_block = value_facts.get("valuation_block")
    if isinstance(vf_block, Mapping) and vf_block.get("code") in HARD_BLOCKS:
        code = str(vf_block["code"])
        return None, _hard_block_payload(code, str(vf_block.get("reason") or DCF_BLOCKS[code]))

    try:
        normalized = _normalized(result, now)
    except SessionUnavailable as exc:
        code = str(val_code) if isinstance(val_code, str) and val_code else "statements_unavailable"
        return None, _hard_block_payload(code, str(exc))

    bundle = result.get("bundle") if isinstance(result.get("bundle"), Mapping) else {}
    ticker = str(bundle.get("ticker") or "")
    digest = hashlib.sha256(ticker.encode("utf-8")).hexdigest()[:12]
    document = _document(normalized, f"mcp-{digest}", now)
    report = document.effective_report_set()

    currencies = value_facts.get("currencies") if isinstance(value_facts.get("currencies"), Mapping) else {}
    trading_ccy = (
        str(currencies["trading"])
        if currencies.get("trading")
        else normalized.identity.listing.instrument.quote_unit.currency
    )
    fx_info = currencies.get("fx_conversion") if isinstance(currencies.get("fx_conversion"), Mapping) else None
    sections = bundle.get("sections") if isinstance(bundle.get("sections"), Mapping) else {}
    raw_close = next(
        (
            f.get("value")
            for f in (sections.get("price") or ())
            if isinstance(f, Mapping) and f.get("id") == "price.last_close"
        ),
        None,
    )
    close_dec = Decimal(str(raw_close)) if isinstance(raw_close, int | float | Decimal) and not isinstance(raw_close, bool) else None
    price, price_reason = _convert_price_to_reporting(
        close_dec, trading_ccy, report.currency, dict(fx_info) if fx_info else None
    )
    base_rev, rev_as_of = _extract_fresh_revenue_base(bundle, report)
    vf_gaps = value_facts.get("gaps") if isinstance(value_facts.get("gaps"), list) else []
    gaps = _merge_gaps(vf_gaps, _report_set_gaps(report), _revenue_gap_if_missing(report, base_rev))

    exchange = next(
        (
            str(f["value"])
            for f in (sections.get("identity") or ())
            if isinstance(f, Mapping) and f.get("id") == "identity.exchange" and f.get("value")
        ),
        normalized.identity.listing.instrument.trading_venue,
    )
    name = None
    listing = value_facts.get("listing")
    if isinstance(listing, Mapping) and isinstance(listing.get("name"), Mapping):
        raw_name = listing["name"].get("value")
        if isinstance(raw_name, str) and raw_name.strip():
            name = raw_name.strip()

    return (
        _LoadedDcfContext(
            document=document,
            symbol=ticker or None,
            name=name,
            isin=None,
            venue=exchange,
            trading_currency=trading_ccy,
            reporting_currency=report.currency,
            price=price,
            price_as_of=str(bundle.get("as_of")) if bundle.get("as_of") else None,
            price_reason=price_reason,
            fx_conversion=dict(fx_info) if fx_info else None,
            base_revenue=base_rev,
            base_revenue_as_of=rev_as_of,
            gaps=gaps,
            as_of=now,
        ),
        None,
    )


def _load_stored_dcf_context(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    cleaned: str,
    *,
    db_path: Path | None,
    demo: bool,
    now: datetime,
) -> tuple[_LoadedDcfContext | None, dict[str, object] | None]:
    """Load DCF inputs for a stored share (preferring snapshot ``ValuationDetail``)."""
    target, company, error = _resolve_stored_share(coordinator, lock, cleaned)
    if error is not None or target is None:
        return (
            None,
            {
                **(error or {"available": False, "reason": NO_STORED_ANALYSIS_MESSAGE}),
                "blocked": False,
                "cases": None,
                "supplements": [],
                "stored": False,
            },
        )

    with lock:
        refused = _non_equity_reason_for_symbol(
            coordinator,
            symbol=target["symbol"] or target["ticker"],
            isin=target["isin"],
            company_key=target["company_key"],
        )
        try:
            val_overview = (
                coordinator.valuation_overview() if coordinator.status(pin=True).available else None
            )
        except SnapshotError:
            val_overview = None
        detail = None
        if val_overview is not None:
            for row in val_overview.rows:
                row_key = _norm_upper(row.key)
                row_detail = _norm_upper(row.detail_key)
                row_ticker = _norm_upper(row.ticker)
                if (
                    (target["company_key"] and _norm_upper(target["company_key"]) in (row_key, row_detail))
                    or (target["symbol"] and row_ticker == _norm_upper(target["symbol"]))
                    or (target["ticker"] and row_ticker == _norm_upper(target["ticker"]))
                ):
                    try:
                        detail = coordinator.valuation_detail(row.detail_key or row.key)
                    except SnapshotError:
                        detail = None
                    break

    if refused is not None:
        return None, _hard_block_payload("adhoc_not_equity", refused)

    company_key = target["company_key"]
    analysis = None
    bundle_error = None
    if isinstance(company_key, str):
        if demo:
            analysis = _demo_analysis_for_company(
                name=company.name if company else (target["name"] or company_key),
                symbol=(
                    (company.yahoo_symbol if company and company.yahoo_symbol else target["symbol"])
                    or company_key
                ),
                exchange=(company.exchange if company and company.exchange else target["venue"]) or "NMS",
                currency=(company.currency if company and company.currency else target["currency"]) or "USD",
                company_key=company_key,
                equity_form=company.equity_form if company else "share",
            )
        else:
            analysis, bundle_error = read_master_bundle(db_path, company_key)

    facts: dict[str, object] = {}
    if analysis is not None:
        facts = build_value_facts(
            analysis,
            as_of=now,
            source_kind="stored",
            isin=target["isin"],
        )
        vf_block = facts.get("valuation_block")
        if isinstance(vf_block, Mapping) and vf_block.get("code") in HARD_BLOCKS:
            code = str(vf_block["code"])
            return None, _hard_block_payload(code, str(vf_block.get("reason") or DCF_BLOCKS[code]))

    # Check hard blocks on an existing ValuationDetail identity as well.
    if detail is not None:
        identity = detail.document.originals.identity
        if identity.listing.equity_form is EquityForm.ADR:
            return None, _hard_block_payload("listing_adr", DCF_BLOCKS["listing_adr"])
        issuer_block = {
            "bank": "issuer_bank",
            "insurer": "issuer_insurer",
            "reit": "issuer_reit",
        }.get(identity.issuer_kind.value)
        if issuer_block is not None:
            return None, _hard_block_payload(issuer_block, DCF_BLOCKS[issuer_block])
        document = detail.document
    elif analysis is not None:
        document, err_code, err_reason = _document_from_exploration_bundle(
            analysis, isin=target["isin"], now=now
        )
        if document is None:
            return None, _hard_block_payload(err_code or "incomplete_report", err_reason or NO_REPORT_TEXT)
    else:
        return (
            None,
            {
                "available": False,
                "blocked": False,
                "next_step": "fresh_load",
                "reason": bundle_error or MASTER_BUNDLE_MISSING_MESSAGE,
                "cases": None,
                "supplements": [],
                "stored": False,
            },
        )

    report = document.effective_report_set()
    currencies = facts.get("currencies") if isinstance(facts.get("currencies"), Mapping) else {}
    trading_ccy = (
        str(currencies["trading"])
        if currencies.get("trading")
        else document.originals.identity.listing.instrument.quote_unit.currency
    )
    fx_info = currencies.get("fx_conversion") if isinstance(currencies.get("fx_conversion"), Mapping) else None

    raw_price: Decimal | None = None
    price_as_of: str | None = None
    if isinstance(facts.get("price"), Mapping):
        last_close = facts["price"].get("last_close")
        if isinstance(last_close, Mapping) and last_close.get("value") is not None:
            raw_price = Decimal(str(last_close["value"]))
            price_as_of = str(last_close.get("as_of")) if last_close.get("as_of") else None

    price, price_reason = _convert_price_to_reporting(
        raw_price, trading_ccy, report.currency, dict(fx_info) if fx_info else None
    )
    base_rev, rev_as_of = _extract_bundle_revenue_base(facts, report) if facts else (None, None)
    vf_gaps = facts.get("gaps") if isinstance(facts.get("gaps"), list) else []
    gaps = _merge_gaps(vf_gaps, _report_set_gaps(report), _revenue_gap_if_missing(report, base_rev))

    return (
        _LoadedDcfContext(
            document=document,
            symbol=target["symbol"],
            name=target["name"],
            isin=target["isin"],
            venue=target["venue"],
            trading_currency=trading_ccy,
            reporting_currency=report.currency,
            price=price,
            price_as_of=price_as_of,
            price_reason=price_reason,
            fx_conversion=dict(fx_info) if fx_info else None,
            base_revenue=base_rev,
            base_revenue_as_of=rev_as_of,
            gaps=gaps,
            as_of=now,
        ),
        None,
    )


def _safety_margin_percent(value: Decimal | None, price: Decimal | None) -> Decimal | None:
    """Compute ``(value - price) / value * 100`` rounded to 2 decimal places."""
    if value is None or value <= 0 or price is None:
        return None
    with localcontext(_context()):
        return ((value - price) / value * Decimal(100)).quantize(_PERCENT_PRECISION) + Decimal(0)


def _serialize_dcf_result(
    ctx: _LoadedDcfContext,
    valuation_set: ScenarioValuationSet,
    assumptions_by_name: Mapping[str, object],
    drivers_by_name: Mapping[str, Mapping[str, object]],
    applied_supplements: Sequence[_ValidatedSupplement],
    *,
    base_revenue: Decimal,
    base_revenue_as_of: str | None,
) -> dict[str, object]:
    """Serialize all three DCF cases, inputs used, supplements and quality markers."""
    as_of_iso = ctx.as_of.astimezone(UTC).isoformat()
    all_issues = [
        issue for calc in valuation_set.calculations for issue in calc.result.issues
    ]
    if applied_supplements:
        all_issues.append(QualityIssue(QualityStatus.MANUALLY_SUPPLEMENTED, "supplements"))

    # Block the entire response when no case produces a value due to unusable cash flow.
    if all(calc.result.value_per_share is None for calc in valuation_set.calculations):
        first_blocking = next(
            (issue for calc in valuation_set.calculations for issue in calc.result.issues if issue.blocking),
            None,
        )
        if first_blocking is not None and first_blocking.code in _CASH_FLOW_BLOCK_CODES:
            return _hard_block_payload(first_blocking.code, vd.explain_issue(first_blocking))

    serialized_cases: dict[str, dict[str, object]] = {}
    for calc in valuation_set.calculations:
        case_name = calc.result.scenario.value
        result = calc.result
        assumptions = assumptions_by_name[case_name]
        driver = drivers_by_name[case_name]
        value = result.value_per_share
        tv_share_pct = (
            result.terminal_value_share * Decimal(100)
            if result.terminal_value_share is not None
            else None
        )
        blocking_reason = (
            "; ".join(vd.blocking_texts(result.issues)) if value is None else None
        )
        margin_pct = _safety_margin_percent(value, ctx.price)
        margin_reason = None if margin_pct is not None else (blocking_reason or ctx.price_reason)
        tv_reason = None if tv_share_pct is not None else blocking_reason

        serialized_cases[case_name] = {
            "value_per_share": _figure(
                value,
                ctx.reporting_currency,
                as_of_iso,
                reason=blocking_reason,
                min_decimals=2,
            ),
            "safety_margin_percent": _figure(
                margin_pct,
                "%",
                as_of_iso,
                reason=margin_reason,
                min_decimals=2,
            ),
            "terminal_value_share_percent": _figure(
                tv_share_pct,
                "%",
                as_of_iso,
                reason=tv_reason,
                min_decimals=2,
            ),
            "terminal_value_dominant": calc.terminal_value_dominant,
            "inputs_used": {
                "revenue_growth": list(driver["revenue_growth"]),
                "ebit_margin": list(driver["ebit_margin"]),
                "tax_rate": driver["tax_rate"],
                "da_pct_revenue": driver["da_pct_revenue"],
                "capex_pct_revenue": driver["capex_pct_revenue"],
                "nwc_pct_revenue_change": driver["nwc_pct_revenue_change"],
                "wacc": driver["wacc"],
                "terminal_growth": driver["terminal_growth"],
                "sustainable_roic": driver["sustainable_roic"],
                "investment_phase_reason": driver["investment_phase_reason"],
                "rationale": driver["rationale"]["text"],
                "forecast_years": [
                    {
                        "year": year.year,
                        "period": {
                            "start": year.period.start.isoformat(),
                            "end": year.period.end.isoformat(),
                        },
                        "ebit": _format_decimal(year.ebit),
                        "operating_tax_rate": _format_decimal(year.operating_tax_rate),
                        "depreciation_amortization": _format_decimal(year.depreciation_amortization),
                        "capex": _format_decimal(year.capex),
                        "change_operating_nwc": _format_decimal(year.change_operating_nwc),
                    }
                    for year in assumptions.years
                ],
                "terminal_plan": {
                    "nopat": _format_decimal(assumptions.terminal.nopat),
                    "depreciation_amortization": _format_decimal(
                        assumptions.terminal.depreciation_amortization
                    ),
                    "capex": _format_decimal(assumptions.terminal.capex),
                    "change_operating_nwc": _format_decimal(
                        assumptions.terminal.change_operating_nwc
                    ),
                    "rationale": assumptions.terminal.rationale,
                },
            },
            "quality_status": sorted({issue.status.value for issue in result.issues}),
            "issues": [
                {
                    "status": issue.status.value,
                    "code": issue.code,
                    "text": vd.explain_issue(issue),
                    "blocking": issue.blocking,
                }
                for issue in result.issues
            ],
            "limitations": list(calc.limitations),
        }

    return {
        "available": True,
        "blocked": False,
        "share": {
            "symbol": ctx.symbol,
            "name": ctx.name,
            "isin": ctx.isin,
            "venue": ctx.venue,
            "trading_currency": ctx.trading_currency,
            "reporting_currency": ctx.reporting_currency,
            "as_of": as_of_iso,
        },
        "model_version": MODEL_VERSION,
        "price": _figure(
            ctx.price,
            ctx.reporting_currency,
            ctx.price_as_of,
            reason=ctx.price_reason,
            min_decimals=2,
        ),
        "fx_conversion": ctx.fx_conversion,
        "base_revenue": _figure(
            base_revenue,
            ctx.reporting_currency,
            base_revenue_as_of,
            min_decimals=2,
        ),
        "cases": serialized_cases,
        "supplements": [
            {
                "field": sup.field,
                "period": sup.period,
                "value": _format_decimal(sup.value),
                "unit": sup.unit,
                "currency": sup.currency,
                "source_title": sup.source_title,
                "source_link": sup.source_link,
                "source_date": sup.source_date,
                "confirmed_by_owner": True,
                "label": MANUAL_SUPPLEMENT_LABEL,
                "quality_status": QualityStatus.MANUALLY_SUPPLEMENTED.value,
            }
            for sup in applied_supplements
        ],
        "quality_status": sorted({issue.status.value for issue in all_issues}),
        "limitations": list(valuation_set.limitations),
        "stored": False,
    }


def _missing_fields_error(report_set: FundamentalReportSet, *, revenue_missing: bool) -> ToolError | None:
    """Return a ``ToolError`` naming every missing editable input still blocking DCF."""
    missing_labels: list[str] = []
    for obs in report_set.effective_observations:
        if obs.field not in vd.EDITABLE_FIELDS or obs.status is ValueStatus.AVAILABLE:
            continue
        period = _period_label_short(obs.period)
        missing_labels.append(f"{obs.field.value} ({period})" if period else obs.field.value)
    if revenue_missing:
        missing_labels.append("revenue")
    if not missing_labels:
        return None
    joined = ", ".join(dict.fromkeys(missing_labels))
    return ToolError(
        f"Fehlende Pflichtdaten für die DCF-Berechnung: {joined}. "
        "Bitte bestätigte Ergänzungen (supplements) mit Quelle angeben."
    )


def calculate_dcf_cases_tool(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    share: str,
    cases: object,
    supplements: object = None,
    *,
    db_path: Path | None = None,
    fresh_loads: FreshLoadService | None = None,
    demo: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """Calculate three DCF cases using the existing pure core without saving anything.

    :param coordinator: Active snapshot coordinator.
    :param lock: Lock protecting coordinator state.
    :param share: Stored share selector (key, ISIN, symbol or name) or fresh-load UUID4.
    :param cases: Mapping with exactly ``cautious``, ``base`` and ``optimistic`` drivers.
    :param supplements: Optional list of confirmed supplements for missing fields in ``gaps``.
    :param db_path: Path to ``master.sqlite`` (opened strictly read-only).
    :param fresh_loads: Optional ``FreshLoadService`` for UUID4 lookups.
    :param demo: When ``True``, use synthetic offline fixtures.
    :param clock: Reference valuation timestamp provider.
    :return: JSON-ready result with values, safety margins, terminal share, inputs and sources.
    :raises ToolError: On invalid inputs, missing fields without supplement, or invalid supplements.
    """
    if not isinstance(share, str) or not share.strip():
        raise ToolError(SHARE_REQUIRED_MESSAGE)
    cleaned = share.strip()
    validated_cases = _validate_cases(cases)
    now = clock()

    if _UUID4_RE.fullmatch(cleaned.lower()):
        ctx, error = _load_fresh_dcf_context(cleaned.lower(), fresh_loads, now)
    else:
        ctx, error = _load_stored_dcf_context(
            coordinator, lock, cleaned, db_path=db_path, demo=demo, now=now
        )
    if error is not None or ctx is None:
        return error or _hard_block_payload("unavailable", NO_REPORT_TEXT)

    # Hard blocks already returned above before inspecting supplements (AC7).
    updated_doc, base_rev, rev_as_of, applied = _apply_supplements(
        ctx.document,
        ctx.gaps,
        supplements,
        ctx.base_revenue,
        ctx.base_revenue_as_of,
        now,
    )
    effective_report = updated_doc.effective_report_set()
    if applied:
        rev_sup = any(sup.field == "revenue" for sup in applied)
        if rev_sup:
            effective_report = replace(
                effective_report,
                qualifications=(
                    *effective_report.qualifications,
                    QualityIssue(QualityStatus.MANUALLY_SUPPLEMENTED, "revenue"),
                ),
            )

    missing_err = _missing_fields_error(effective_report, revenue_missing=base_rev is None)
    if missing_err is not None:
        raise missing_err

    assert base_rev is not None
    assumptions_list = []
    assumptions_by_name = {}
    for case_name in SCENARIOS:
        scenario = _SCENARIO_MAP[case_name]
        assumptions = scenario_assumptions(
            validated_cases[case_name],
            effective_report,
            scenario,
            base_revenue=base_rev,
            valuation_at=now,
            confirmed_at=now,
            confirmation_reference="mcp-calculation",
        )
        assumptions_list.append(assumptions)
        assumptions_by_name[case_name] = assumptions

    valuation_set = calculate_scenarios(effective_report, tuple(assumptions_list))
    return _serialize_dcf_result(
        ctx,
        valuation_set,
        assumptions_by_name,
        validated_cases,
        applied,
        base_revenue=base_rev,
        base_revenue_as_of=rev_as_of,
    )


def _share_pct(part: Decimal, total: Decimal) -> Decimal:
    """Compute ``part / total * 100`` quantized to 2 decimals without ``-0``."""
    with localcontext(_context()):
        return (part / total * Decimal(100)).quantize(_PERCENT_PRECISION) + Decimal(0)


def _parse_amount_eur(raw: object) -> Decimal | None:
    """Validate optional nonnegative ``amount_eur`` investment amount."""
    if raw is None:
        return None
    amount = _parse_decimal(raw, "amount_eur")
    if amount < 0:
        raise ToolError("Feld 'amount_eur' darf nicht negativ sein.")
    return amount


def read_portfolio_fit(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    share: str,
    amount_eur: object = None,
) -> dict[str, object]:
    """Return holdings, before/after category & underlying weights, cluster figures and 49w correlation.

    :param coordinator: Active snapshot coordinator.
    :param lock: Lock protecting coordinator state.
    :param share: Share selector (key, ISIN, symbol or name).
    :param amount_eur: Optional additional investment amount in EUR (nonnegative).
    :return: JSON-ready portfolio fit answer using the shared MCP figure shape.
    :raises ToolError: On blank ``share`` or invalid ``amount_eur``.
    """
    if not isinstance(share, str) or not share.strip():
        raise ToolError(SHARE_REQUIRED_MESSAGE)
    cleaned = share.strip()
    amount = _parse_amount_eur(amount_eur)

    target, _company, error = _resolve_stored_share(coordinator, lock, cleaned)
    if error is not None:
        if error.get("ambiguous"):
            return error
        return {
            "available": False,
            "as_of": None,
            "reason": error.get("reason") or NO_STORED_ANALYSIS_MESSAGE,
        }
    assert target is not None

    with lock:
        banner = coordinator.status(pin=True)
        if not banner.available:
            return {"available": False, "as_of": None, "reason": banner.message}
        depot = coordinator.load()
        if not depot.available:
            return {
                "available": False,
                "as_of": None,
                "reason": depot.status_message or "Depotdaten nicht verfügbar.",
            }
        depot_risk = coordinator.depot_risk()
        watchlist = coordinator.watchlist_bundle()
        correlations = coordinator.watchlist_correlations()

    as_of = depot.snapshot.attempted_at.isoformat()
    target_isin = _norm_upper(target["isin"])
    target_symbol = _norm_upper(target["symbol"])
    target_ticker = _norm_upper(target["ticker"])

    # Locate held position group in the Depot valuation.
    held_group = None
    held_units = Decimal(0)
    held_value = Decimal(0)
    category: str | None = None
    underlying_isin = target_isin

    for group in depot.valuation.groups:
        active = [m.position for m in group.members if m.position.activity is PositionActivity.ACTIVE]
        if not active:
            continue
        first = active[0]
        g_isin = _norm_upper(first.instrument.instrument_id)
        g_ticker = _norm_upper(first.instrument.display_ticker)
        g_sym = (
            _norm_upper(first.instrument.provider_mapping.symbol)
            if first.instrument.provider_mapping is not None
            else None
        )
        matched = (
            (target_isin is not None and g_isin == target_isin)
            or (target_symbol is not None and (g_sym == target_symbol or g_ticker == target_symbol))
            or (target_ticker is not None and g_ticker == target_ticker)
        )
        if matched:
            held_group = group
            held_units = sum((p.quantity for p in active), Decimal(0))
            if group.amount_eur is not None:
                held_value = group.amount_eur
            if target_isin is None:
                target_isin = g_isin
            underlying_isin = g_isin
            cats = [c for c in group_categories(group) if c and c != NO_CATEGORY_LABEL]
            if cats:
                category = cats[0]
            if target_symbol is None and g_sym is not None:
                target_symbol = g_sym
            break

    # Fall back to Watchlist entry category/mapping when not directly held.
    if watchlist.available and (category is None or target_symbol is None):
        for entry in watchlist.entries:
            e_isin = _norm_upper(entry.item.isin)
            e_sym = _norm_upper(entry.item.mapping.symbol) if entry.item.mapping is not None else None
            e_ticker = _norm_upper(entry.item.ticker)
            if (
                (target_isin is not None and e_isin == target_isin)
                or (target_symbol is not None and (e_sym == target_symbol or e_ticker == target_symbol))
                or (target_ticker is not None and e_ticker == target_ticker)
            ):
                if category is None and entry.item.category and entry.item.category.strip():
                    category = entry.item.category.strip()
                if target_symbol is None and e_sym is not None:
                    target_symbol = e_sym
                break

    # Held weight from Depot valuation.
    depot_total_val = depot.valuation.total_eur
    held_val_fig = _figure(
        held_value if (held_group is None or held_group.amount_eur is not None) else None,
        "EUR",
        as_of,
        reason="Position im Depot nicht bewertbar." if held_group is not None and held_group.amount_eur is None else None,
        min_decimals=2,
    )
    if held_group is not None and held_group.weight_fraction is not None:
        held_weight_fig = _figure(
            (held_group.weight_fraction * Decimal(100)).quantize(_PERCENT_PRECISION) + Decimal(0),
            "%",
            as_of,
            min_decimals=2,
        )
    elif held_group is None and depot_total_val is not None and depot_total_val > 0:
        held_weight_fig = _figure(Decimal(0), "%", as_of, min_decimals=2)
    else:
        held_weight_fig = _figure(None, "%", as_of, reason=NO_WEIGHT_REASON, min_decimals=2)

    # Category and underlying exposure before/after amount_eur.
    risk_value = depot_risk.risk.value_eur.value if depot_risk is not None else None
    risk_as_of = depot_risk.risk.as_of.isoformat() if depot_risk is not None else as_of
    use_risk = depot_risk is not None and risk_value is not None and risk_value > 0
    denominator = risk_value if use_risk else depot_total_val
    has_denominator = denominator is not None and denominator > 0

    if use_risk and depot_risk is not None:
        risk = depot_risk.risk
        cat_before = (
            next(
                (c.exposure_eur for c in risk.categories if c.key == category),
                Decimal(0),
            )
            if category is not None
            else None
        )
        und_before = (
            next(
                (u.exposure_eur for u in risk.underlyings if _norm_upper(u.key) == underlying_isin),
                Decimal(0),
            )
            if underlying_isin is not None
            else None
        )
        contrib_item = (
            next(
                (
                    c
                    for c in risk.volatility.contributions
                    if _norm_upper(c.underlying) == underlying_isin
                ),
                None,
            )
            if underlying_isin is not None
            else None
        )
        cluster: dict[str, object] = {
            "available": True,
            "as_of": risk_as_of,
            "top_three_percent": _figure(
                risk.top_three_percent.value,
                "%",
                risk_as_of,
                reason=risk.top_three_percent.reason,
                min_decimals=2,
            ),
            "leverage_total": _figure(
                risk.leverage_eur.value,
                "EUR",
                risk_as_of,
                reason=risk.leverage_eur.reason,
                min_decimals=2,
            ),
            "volatility_annual_percent": _figure(
                risk.volatility.percent.value,
                "%",
                risk_as_of,
                reason=risk.volatility.percent.reason,
                min_decimals=2,
            ),
            "contribution_percent": _figure(
                contrib_item.percent.value if contrib_item is not None else None,
                "%",
                risk_as_of,
                reason=(
                    contrib_item.percent.reason
                    if contrib_item is not None
                    else "Aktie ist nicht als Basiswert im Depot enthalten."
                ),
                min_decimals=2,
            ),
            "underlyings": [
                {
                    "isin": item.key,
                    "name": depot_risk.names.get(item.key, item.key),
                    "exposure": _figure(item.exposure_eur, "EUR", risk_as_of, min_decimals=2),
                    "percent": _figure(item.percent, "%", risk_as_of, min_decimals=2),
                }
                for item in risk.underlyings
            ],
            "categories": [
                {
                    "category": item.key or NO_CATEGORY_LABEL,
                    "exposure": _figure(item.exposure_eur, "EUR", risk_as_of, min_decimals=2),
                    "percent": _figure(item.percent, "%", risk_as_of, min_decimals=2),
                }
                for item in risk.categories
            ],
        }
    else:
        cat_before = None
        if category is not None and has_denominator:
            total_cat = Decimal(0)
            for group in depot.valuation.groups:
                active = [m for m in group.members if m.position.activity is PositionActivity.ACTIVE]
                if not active or group.amount_eur is None:
                    continue
                if category in group_categories(group):
                    total_cat += group.amount_eur
            cat_before = total_cat
        und_before = held_value if (held_group is None or held_group.amount_eur is not None) else None
        cluster = {
            "available": False,
            "as_of": None,
            "reason": NOT_CALCULATED_REASON,
            "top_three_percent": _figure(None, "%", None, reason=NOT_CALCULATED_REASON, min_decimals=2),
            "leverage_total": _figure(None, "EUR", None, reason=NOT_CALCULATED_REASON, min_decimals=2),
            "volatility_annual_percent": _figure(None, "%", None, reason=NOT_CALCULATED_REASON, min_decimals=2),
            "contribution_percent": _figure(None, "%", None, reason=NOT_CALCULATED_REASON, min_decimals=2),
            "underlyings": [],
            "categories": [],
        }

    def _weight_pair(
        exposure_before: Decimal | None,
        missing_reason: str,
    ) -> dict[str, object]:
        """Build before/after weight figures for a given exposure."""
        if not has_denominator or denominator is None:
            return {
                "exposure_before": _figure(exposure_before, "EUR", risk_as_of, reason=missing_reason, min_decimals=2),
                "before_percent": _figure(None, "%", risk_as_of, reason=NO_WEIGHT_REASON, min_decimals=2),
                "after_percent": _figure(
                    None,
                    "%",
                    risk_as_of,
                    reason=NO_AMOUNT_REASON if amount is None else NO_WEIGHT_REASON,
                    min_decimals=2,
                ),
            }
        if exposure_before is None:
            return {
                "exposure_before": _figure(None, "EUR", risk_as_of, reason=missing_reason, min_decimals=2),
                "before_percent": _figure(None, "%", risk_as_of, reason=missing_reason, min_decimals=2),
                "after_percent": _figure(
                    None,
                    "%",
                    risk_as_of,
                    reason=NO_AMOUNT_REASON if amount is None else missing_reason,
                    min_decimals=2,
                ),
            }
        before_pct = _share_pct(exposure_before, denominator)
        after_pct = (
            _share_pct(exposure_before + amount, denominator + amount)
            if amount is not None and (denominator + amount) > 0
            else None
        )
        return {
            "exposure_before": _figure(exposure_before, "EUR", risk_as_of, min_decimals=2),
            "before_percent": _figure(before_pct, "%", risk_as_of, min_decimals=2),
            "after_percent": _figure(
                after_pct,
                "%",
                risk_as_of,
                reason=None if after_pct is not None else NO_AMOUNT_REASON,
                min_decimals=2,
            ),
        }

    # Stored 49-week correlation (index 0 of CORRELATION_WEEKS = (49, 25)).
    corr_figures = None
    if correlations is not None and target_symbol is not None:
        corr_figures = correlations.get(target_symbol)
        if corr_figures is None:
            corr_figures = next(
                (val for key, val in correlations.items() if key.upper() == target_symbol),
                None,
            )
    if corr_figures is None:
        if correlations is None:
            corr_reason = NOT_CALCULATED_REASON
        elif target_symbol is None:
            corr_reason = reason_label(UNVERIFIED_MAPPING)
        else:
            corr_reason = NO_CORRELATION_FOR_SHARE_REASON
        corr_49_fig = Figure(None, corr_reason)
    else:
        corr_49_fig = corr_figures[0]

    return {
        "available": True,
        "as_of": risk_as_of,
        "share": {
            "name": target["name"],
            "symbol": target_symbol,
            "isin": target_isin,
            "venue": target["venue"],
            "category": category,
        },
        "amount_eur": _figure(
            amount,
            "EUR",
            as_of,
            reason=None if amount is not None else NO_AMOUNT_REASON,
            min_decimals=2,
        ),
        "depot_total": _figure(
            denominator if has_denominator else None,
            "EUR",
            risk_as_of,
            reason=None if has_denominator else NO_WEIGHT_REASON,
            min_decimals=2,
        ),
        "held": {
            "in_depot": held_group is not None,
            "units": _figure(held_units, "Stück", as_of, min_decimals=0),
            "value": held_val_fig,
            "weight_percent": held_weight_fig,
        },
        "category_weight": {
            "category": category,
            **_weight_pair(cat_before, NO_CATEGORY_REASON),
        },
        "underlying_weight": {
            "underlying_isin": underlying_isin,
            **_weight_pair(und_before, "Basiswert-ISIN fehlt."),
        },
        "cluster": cluster,
        "correlation_49w": _figure(
            corr_49_fig.value,
            f"Korrelation ({CORRELATION_WEEKS[0]} Wochen)",
            risk_as_of,
            reason=corr_49_fig.reason,
            min_decimals=2,
        ),
    }


__all__ = [
    "MANUAL_SUPPLEMENT_LABEL",
    "calculate_dcf_cases_tool",
    "read_portfolio_fit",
]
