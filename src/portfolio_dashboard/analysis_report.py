"""Versioned, pure report contract for AI stock assessments (#537).

This module defines the immutable report model (``schema_version = 1``), a strict
JSON decoder that rejects malformed, duplicated, non-finite, unapproved or dangling
content, a canonical JSON encoder preserving exact ``Decimal`` values, and an
explicit ingestion wrapper that binds server-side origin and archival timestamps
outside the untrusted payload.

Standard library plus existing pure enums/helpers only: no storage, network calls,
citation dereferencing, PDFs or automatic investment judgments. The contract and
producer example are documented in ``docs/ANALYSIS_REPORT.md``.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import NoReturn
from urllib.parse import urlsplit

from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.sheet_tables import _isin

SCHEMA_VERSION = 1
MAX_REPORT_BYTES = 256 * 1024
MAX_TEXT_LENGTH = 2000
MAX_SHORT_TEXT_LENGTH = 256
MAX_URL_LENGTH = 2048
MAX_LIST_LENGTH = 50
MAX_ABS_NUMBER = Decimal("1e100")

_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SOURCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
_SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,19}")
_VENUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\- ]{0,31}")
_CURRENCY_RE = re.compile(r"[A-Z]{3}")
_PER_SHARE_UNIT_RE = re.compile(r"([A-Z]{3})/share")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_UTC_DATETIME_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)"
)
# Reject C0 controls, DEL, C1 controls, and BiDi override/isolate characters.
_FORBIDDEN_SINGLE_LINE_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_FORBIDDEN_MULTI_LINE_RE = re.compile(
    r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)

_ENVELOPE_KEYS = frozenset({
    "schema_version",
    "run_id",
    "completed_at",
    "as_of",
    "listing",
    "summary",
    "opportunities",
    "risks",
    "metrics",
    "sources",
    "scenarios",
})
_LISTING_REQUIRED = frozenset({"name", "symbol", "venue", "currency"})
_LISTING_OPTIONAL = frozenset({"isin", "share_form"})
_STATEMENT_KEYS = frozenset({"text", "source_ids"})
_SOURCE_REQUIRED = frozenset({"id", "kind", "label"})
_SOURCE_OPTIONAL = frozenset({"url", "published_at", "reference"})
_PERIOD_REQUIRED = frozenset({"label", "end"})
_PERIOD_OPTIONAL = frozenset({"start"})
_METRIC_NAMES = (
    "last_close",
    "market_cap",
    "latest_annual_revenue",
    "revenue_yoy_growth",
    "eligible_fcf",
)
_METRIC_REQUIRED = frozenset({"value", "provenance", "as_of"})
_METRIC_OPTIONAL = frozenset({"unit", "period", "source_ids", "reason"})
_SCENARIO_NAMES = tuple(s.value for s in Scenario)
_AVAILABLE_REQUIRED = frozenset({"status", "origin", "as_of", "results"})
_AVAILABLE_OPTIONAL = frozenset({"note"})
_UNAVAILABLE_REQUIRED = frozenset({"status", "origin", "reason"})
_UNAVAILABLE_OPTIONAL = frozenset({"source_ids", "as_of"})
_SCENARIO_RESULT_KEYS = frozenset({"value_per_share", "unit", "source_ids"})


class SourceKind(Enum):
    """Allowed provenance categories for report sources."""

    FILING = "filing"
    MARKET_DATA = "market_data"
    FUNDAMENTALS = "fundamentals"
    MODEL = "model"
    WEB = "web"


class ReportOrigin(Enum):
    """Trusted ingestion origin attached outside the untrusted report JSON."""

    WEB_ASSESSMENT = "web_assessment"
    CLAUDE_IMPORT = "claude_import"


class ReportValidationError(ValueError):
    """Raised when an analysis report violates the v1 contract."""

    def __init__(self, code: str, path: str, detail: str = "") -> None:
        """Keep a machine-readable error code and location without raw payload dumps."""
        message = f"{code} at {path}" if path else code
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)
        self.code = code
        self.path = path
        self.detail = detail


def _fail(code: str, path: str, detail: str = "") -> NoReturn:
    """Raise a :class:`ReportValidationError` with the given code and path."""
    raise ReportValidationError(code, path, detail)


def _reject_surrogates_and_controls(
    value: str, path: str, *, multiline: bool = False, code: str = "invalid_value"
) -> None:
    """Reject control characters, BiDi overrides and lone surrogates in text."""
    pattern = _FORBIDDEN_MULTI_LINE_RE if multiline else _FORBIDDEN_SINGLE_LINE_RE
    if pattern.search(value):
        _fail(code, path, "contains disallowed control characters")


def _require_text(
    value: object,
    path: str,
    *,
    max_length: int = MAX_SHORT_TEXT_LENGTH,
    multiline: bool = False,
    code: str = "invalid_value",
) -> str:
    """Validate a non-blank bounded string without unsafe control characters."""
    if type(value) is not str:
        _fail("invalid_type", path, "string required")
    if len(value) > max_length:
        _fail(code, path, f"exceeds {max_length} characters")
    _reject_surrogates_and_controls(value, path, multiline=multiline, code=code)
    if not value.strip():
        _fail(code, path, "must not be blank")
    return value


def _require_currency(value: object, path: str) -> str:
    """Validate a three-letter uppercase ASCII ISO 4217 currency code."""
    text = _require_text(value, path, max_length=16, code="invalid_currency")
    if not _CURRENCY_RE.fullmatch(text):
        _fail("invalid_currency", path, "expected 3 uppercase ASCII letters")
    return text


def _parse_utc_datetime(value: object, path: str) -> datetime:
    """Parse a strict ISO 8601 UTC timestamp (``Z`` or ``+00:00``)."""
    text = _require_text(value, path, max_length=40, code="invalid_date")
    if not _UTC_DATETIME_RE.fullmatch(text):
        _fail("invalid_date", path, "expected ISO 8601 UTC timestamp")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        _fail("invalid_date", path, "invalid calendar date or time")
    if parsed.utcoffset() != timedelta(0):
        _fail("invalid_date", path, "UTC offset required")
    return parsed.astimezone(timezone.utc)


def _parse_date(value: object, path: str) -> date:
    """Parse a strict ISO 8601 calendar date (``YYYY-MM-DD``)."""
    text = _require_text(value, path, max_length=10, code="invalid_date")
    if not _DATE_RE.fullmatch(text):
        _fail("invalid_date", path, "expected YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        _fail("invalid_date", path, "invalid calendar date")


def _parse_date_or_utc(value: object, path: str) -> date | datetime:
    """Parse either an ISO date (``YYYY-MM-DD``) or an ISO UTC timestamp."""
    text = _require_text(value, path, max_length=40, code="invalid_date")
    if _DATE_RE.fullmatch(text):
        return _parse_date(text, path)
    if _UTC_DATETIME_RE.fullmatch(text):
        return _parse_utc_datetime(text, path)
    _fail("invalid_date", path, "expected YYYY-MM-DD or ISO 8601 UTC timestamp")


def _validate_https_url(value: object, path: str) -> str:
    """Accept only absolute ``https://`` URLs with a host and no credentials.

    URLs are stored as attribution only and are never dereferenced.
    """
    if type(value) is not str:
        _fail("invalid_type", path, "string required")
    if not value or len(value) > MAX_URL_LENGTH:
        _fail("invalid_url", path, "URL length out of bounds")
    _reject_surrogates_and_controls(value, path, code="invalid_url")
    if (
        not value.startswith("https://")
        or not value.isprintable()
        or any(ch.isspace() for ch in value)
        or "\\" in value
    ):
        _fail("invalid_url", path, "absolute https URL required")
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        _ = parts.port  # Validates numeric port range without network access.
    except ValueError:
        _fail("invalid_url", path, "malformed URL")
    if (
        parts.scheme != "https"
        or not hostname
        or "@" in parts.netloc
        or parts.netloc.endswith(":")
        or parts.username is not None
        or parts.password is not None
    ):
        _fail("invalid_url", path, "https URL without credentials required")
    return value


def _require_object(
    value: object,
    path: str,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> Mapping[str, object]:
    """Validate that ``value`` is a dict containing only approved keys."""
    if not isinstance(value, dict):
        _fail("invalid_type", path, "JSON object required")
    allowed = required | optional
    unexpected = sorted(set(value) - allowed)
    if unexpected:
        _fail("unexpected_field", f"{path}.{unexpected[0]}" if path else unexpected[0])
    missing = sorted(required - set(value))
    if missing:
        _fail("missing_field", f"{path}.{missing[0]}" if path else missing[0])
    return value


def _parse_decimal_number(value: object, path: str) -> Decimal:
    """Validate a finite JSON number (never bool or string) as ``Decimal``."""
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        _fail("invalid_type", path, "finite JSON number required")
    try:
        number = Decimal(value) if isinstance(value, int) else value
    except (InvalidOperation, ValueError):
        _fail("non_finite_value", path, "unparseable number")
    if not number.is_finite():
        _fail("non_finite_value", path, "non-finite number")
    if number.copy_abs() > MAX_ABS_NUMBER:
        _fail("invalid_value", path, "number magnitude out of bounds")
    if number != 0 and number.adjusted() < -30:
        _fail("invalid_value", path, "number exponent out of bounds")
    return Decimal(0) if number == 0 else number


def _parse_source_ids(
    value: object,
    path: str,
    known_sources: frozenset[str],
    *,
    allow_empty: bool,
) -> tuple[str, ...]:
    """Validate a list of unique, non-dangling source references."""
    if not isinstance(value, list):
        _fail("invalid_type", path, "list of source IDs required")
    if len(value) > MAX_LIST_LENGTH:
        _fail("invalid_value", path, f"exceeds {MAX_LIST_LENGTH} entries")
    if not allow_empty and not value:
        _fail("invalid_value", path, "at least one source reference required")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        item_path = f"{path}[{index}]"
        source_id = _require_text(item, item_path, max_length=64)
        if source_id not in known_sources:
            _fail("dangling_source", item_path, "unknown source ID")
        if source_id in seen:
            _fail("duplicate_source", item_path, "duplicate source reference")
        seen.add(source_id)
        result.append(source_id)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class ReportListing:
    """Instrument listing metadata preserved in the report envelope."""

    name: str
    symbol: str
    venue: str
    currency: str
    isin: str | None = None
    share_form: EquityForm | None = None

    def __post_init__(self) -> None:
        _require_text(self.name, "listing.name")
        if not _SYMBOL_RE.fullmatch(_require_text(self.symbol, "listing.symbol", max_length=20)):
            _fail("invalid_value", "listing.symbol", "invalid symbol format")
        venue = _require_text(self.venue, "listing.venue", max_length=32)
        if venue != venue.strip() or not _VENUE_RE.fullmatch(venue):
            _fail("invalid_value", "listing.venue", "invalid venue format")
        _require_currency(self.currency, "listing.currency")
        if self.isin is not None:
            isin = _require_text(self.isin, "listing.isin", max_length=12)
            if _isin(isin) != isin:
                _fail("invalid_isin", "listing.isin", "invalid ISIN format")
        if self.share_form is not None and not isinstance(self.share_form, EquityForm):
            _fail("invalid_type", "listing.share_form", "EquityForm required")


@dataclass(frozen=True, slots=True)
class ReportSource:
    """One attribution source referenced by statements, metrics or scenarios."""

    id: str
    kind: SourceKind
    label: str
    url: str | None = None
    published_at: date | datetime | None = None
    reference: str | None = None

    def __post_init__(self) -> None:
        sid = _require_text(self.id, "sources.id", max_length=64)
        if not _SOURCE_ID_RE.fullmatch(sid):
            _fail("invalid_value", "sources.id", "invalid source ID format")
        if not isinstance(self.kind, SourceKind):
            _fail("invalid_type", "sources.kind", "SourceKind required")
        _require_text(self.label, "sources.label")
        if self.url is not None:
            _validate_https_url(self.url, "sources.url")
        elif self.kind is SourceKind.WEB:
            _fail("invalid_url", "sources.url", "web source requires an https URL")
        if self.published_at is not None:
            _validate_date_or_utc(self.published_at, "sources.published_at")
        if self.reference is not None:
            _require_text(self.reference, "sources.reference")


@dataclass(frozen=True, slots=True)
class ReportStatement:
    """One prose finding bound to one or more source IDs."""

    text: str
    source_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_text(self.text, "statement.text", max_length=MAX_TEXT_LENGTH, multiline=True)
        if not isinstance(self.source_ids, tuple) or not self.source_ids:
            _fail("invalid_value", "statement.source_ids", "non-empty tuple required")


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    """Period label and date bounds for a metric."""

    label: str
    end: date
    start: date | None = None

    def __post_init__(self) -> None:
        _require_text(self.label, "period.label", max_length=64)
        if type(self.end) is not date:
            _fail("invalid_date", "period.end", "date required")
        if self.start is not None:
            if type(self.start) is not date:
                _fail("invalid_date", "period.start", "date required")
            if self.start > self.end:
                _fail("invalid_date", "period.start", "start must not be after end")


@dataclass(frozen=True, slots=True)
class ReportMetric:
    """One factual metric with explicit unit, period, provenance and gap reason."""

    value: Decimal | None
    unit: str | None
    period: ReportPeriod | None
    provenance: str
    as_of: date | datetime
    source_ids: tuple[str, ...] = ()
    reason: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.provenance, "metric.provenance", max_length=64)
        _validate_date_or_utc(self.as_of, "metric.as_of")
        if self.value is None:
            if self.reason is None:
                _fail("missing_reason", "metric.reason", "missing value requires a reason")
            _require_text(self.reason, "metric.reason")
        else:
            _parse_decimal_number(self.value, "metric.value")
            if self.reason is not None:
                _fail("unexpected_reason", "metric.reason", "present value must not set reason")
            if self.unit is None:
                _fail("invalid_unit", "metric.unit", "present value requires a unit")
            if self.period is None:
                _fail("missing_field", "metric.period", "present value requires a period")
            if not self.source_ids:
                _fail("invalid_value", "metric.source_ids", "present value requires a source")
        if self.unit is not None:
            _require_text(self.unit, "metric.unit", max_length=16)
        if self.period is not None and not isinstance(self.period, ReportPeriod):
            _fail("invalid_type", "metric.period", "ReportPeriod required")


@dataclass(frozen=True, slots=True)
class ReportMetrics:
    """The five required supporting metrics of a v1 report."""

    last_close: ReportMetric
    market_cap: ReportMetric
    latest_annual_revenue: ReportMetric
    revenue_yoy_growth: ReportMetric
    eligible_fcf: ReportMetric

    def by_name(self) -> dict[str, ReportMetric]:
        """:return: metrics keyed by their canonical JSON field name."""
        return {
            "last_close": self.last_close,
            "market_cap": self.market_cap,
            "latest_annual_revenue": self.latest_annual_revenue,
            "revenue_yoy_growth": self.revenue_yoy_growth,
            "eligible_fcf": self.eligible_fcf,
        }


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    """One labeled per-share valuation scenario result."""

    value_per_share: Decimal
    unit: str
    source_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        value = _parse_decimal_number(self.value_per_share, "scenarios.value_per_share")
        if value < 0:
            _fail("invalid_value", "scenarios.value_per_share", "must not be negative")
        _validate_per_share_unit(self.unit, "scenarios.unit")
        if not isinstance(self.source_ids, tuple) or not self.source_ids:
            _fail("invalid_value", "scenarios.source_ids", "non-empty tuple required")


@dataclass(frozen=True, slots=True)
class AvailableScenarios:
    """Three complete scenario results sharing one per-share currency unit."""

    origin: str
    as_of: date | datetime
    cautious: ScenarioResult
    base: ScenarioResult
    optimistic: ScenarioResult
    note: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.origin, "scenarios.origin", max_length=64)
        _validate_date_or_utc(self.as_of, "scenarios.as_of")
        units = {self.cautious.unit, self.base.unit, self.optimistic.unit}
        if len(units) != 1:
            _fail("invalid_unit", "scenarios.results", "all three scenarios must share one unit")
        if self.note is not None:
            _require_text(self.note, "scenarios.note", max_length=MAX_TEXT_LENGTH, multiline=True)

    def by_scenario(self) -> dict[Scenario, ScenarioResult]:
        """:return: the three results keyed by :class:`Scenario`."""
        return {
            Scenario.CAUTIOUS: self.cautious,
            Scenario.BASE: self.base,
            Scenario.OPTIMISTIC: self.optimistic,
        }


@dataclass(frozen=True, slots=True)
class UnavailableScenarios:
    """Explicit gap when three scenario results are not available."""

    origin: str
    reason: str
    source_ids: tuple[str, ...] = ()
    as_of: date | datetime | None = None

    def __post_init__(self) -> None:
        _require_text(self.origin, "scenarios.origin", max_length=64)
        _require_text(self.reason, "scenarios.reason")
        if self.as_of is not None:
            _validate_date_or_utc(self.as_of, "scenarios.as_of")


ReportScenarios = AvailableScenarios | UnavailableScenarios


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    """Untrusted report payload validated against schema v1 (no server metadata)."""

    schema_version: int
    run_id: str
    completed_at: datetime
    as_of: date | datetime
    listing: ReportListing
    summary: tuple[ReportStatement, ...]
    opportunities: tuple[ReportStatement, ...]
    risks: tuple[ReportStatement, ...]
    metrics: ReportMetrics
    sources: tuple[ReportSource, ...]
    scenarios: ReportScenarios

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            _fail("unsupported_schema_version", "schema_version")
        run_id = _require_text(self.run_id, "run_id", max_length=128)
        if not _RUN_ID_RE.fullmatch(run_id):
            _fail("invalid_value", "run_id", "invalid run ID format")
        _validate_utc_datetime(self.completed_at, "completed_at")
        _validate_date_or_utc(self.as_of, "as_of")
        if not self.summary:
            _fail("empty_summary", "summary", "summary must contain at least one statement")
        if not self.sources:
            _fail("invalid_value", "sources", "at least one source is required")
        known_ids: set[str] = set()
        for source in self.sources:
            if source.id in known_ids:
                _fail("duplicate_source", "sources", "duplicate source ID")
            known_ids.add(source.id)
        known = frozenset(known_ids)
        for name, items in (
            ("summary", self.summary),
            ("opportunities", self.opportunities),
            ("risks", self.risks),
        ):
            for index, statement in enumerate(items):
                _check_known(statement.source_ids, f"{name}[{index}].source_ids", known)
        for metric_name, metric in self.metrics.by_name().items():
            _validate_metric_contract(metric_name, metric, self.listing.currency)
            _check_known(metric.source_ids, f"metrics.{metric_name}.source_ids", known)
        if isinstance(self.scenarios, AvailableScenarios):
            for scenario, result in self.scenarios.by_scenario().items():
                _check_known(
                    result.source_ids,
                    f"scenarios.results.{scenario.value}.source_ids",
                    known,
                )
        else:
            _check_known(self.scenarios.source_ids, "scenarios.source_ids", known)


@dataclass(frozen=True, slots=True)
class IngestedReport:
    """Validated report bound to server-controlled origin and archival time."""

    report: AnalysisReport
    origin: ReportOrigin
    archived_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.report, AnalysisReport):
            _fail("invalid_type", "report", "AnalysisReport required")
        if not isinstance(self.origin, ReportOrigin):
            _fail("invalid_type", "origin", "ReportOrigin required")
        _validate_utc_datetime(self.archived_at, "archived_at")


def bind_report(
    report: AnalysisReport, *, origin: ReportOrigin, archived_at: datetime
) -> IngestedReport:
    """Bind trusted ingestion metadata to an already validated report.

    :param report: Validated :class:`AnalysisReport` from untrusted input.
    :param origin: Server-verified source channel of the report.
    :param archived_at: Server-assigned UTC archival timestamp.
    :return: Immutable :class:`IngestedReport` separating payload from metadata.
    """
    return IngestedReport(report=report, origin=origin, archived_at=archived_at)


def _validate_utc_datetime(value: object, path: str) -> None:
    """Validate that a Python datetime object is timezone-aware UTC."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        _fail("invalid_date", path, "UTC datetime required")


def _validate_date_or_utc(value: object, path: str) -> None:
    """Validate that a Python value is a plain ``date`` or a UTC ``datetime``."""
    if isinstance(value, datetime):
        _validate_utc_datetime(value, path)
    elif type(value) is not date:
        _fail("invalid_date", path, "date or UTC datetime required")


def _validate_per_share_unit(unit: str, path: str) -> str:
    """Validate a ``<ISO4217>/share`` unit and return its currency code."""
    match = _PER_SHARE_UNIT_RE.fullmatch(unit)
    if match is None:
        _fail("invalid_unit", path, "expected <CUR>/share")
    return match.group(1)


def _check_known(source_ids: tuple[str, ...], path: str, known: frozenset[str]) -> None:
    """Ensure every referenced source ID is declared in ``sources``."""
    for index, source_id in enumerate(source_ids):
        if source_id not in known:
            _fail("dangling_source", f"{path}[{index}]", "unknown source ID")


def _validate_metric_contract(
    name: str, metric: ReportMetric, listing_currency: str
) -> None:
    """Enforce unit and value domain constraints specific to each metric."""
    path = f"metrics.{name}"
    if metric.unit is not None:
        if name == "last_close":
            currency = _validate_per_share_unit(metric.unit, f"{path}.unit")
            if currency != listing_currency:
                _fail("invalid_currency", f"{path}.unit", "must match listing currency")
        elif name == "revenue_yoy_growth":
            if metric.unit != "fraction":
                _fail("invalid_unit", f"{path}.unit", "expected fraction")
        else:
            _require_currency(metric.unit, f"{path}.unit")
    if metric.value is not None:
        if name in {"last_close", "market_cap"} and metric.value <= 0:
            _fail("invalid_value", f"{path}.value", "must be positive")
        elif name == "latest_annual_revenue" and metric.value < 0:
            _fail("invalid_value", f"{path}.value", "must not be negative")
        elif name == "revenue_yoy_growth" and metric.value <= Decimal(-1):
            _fail("invalid_value", f"{path}.value", "must be greater than -1")


def _unique_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a dict while rejecting duplicate JSON keys at any nesting level."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate_key", key, "duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(token: str) -> NoReturn:
    """Reject non-standard JSON constants (``NaN``, ``Infinity``, ``-Infinity``)."""
    _fail("non_finite_value", "", f"disallowed JSON constant {token}")


def _parse_decimal(token: str) -> Decimal:
    """Parse floating-point JSON numbers as exact finite ``Decimal`` values."""
    try:
        value = Decimal(token)
    except InvalidOperation:
        _fail("non_finite_value", "", "invalid decimal number")
    if not value.is_finite():
        _fail("non_finite_value", "", "non-finite decimal number")
    return value


def _parse_listing(raw: object) -> ReportListing:
    """Decode and validate the ``listing`` object."""
    data = _require_object(raw, "listing", _LISTING_REQUIRED, _LISTING_OPTIONAL)
    isin_raw = data.get("isin")
    isin = None if isin_raw is None else _require_text(isin_raw, "listing.isin", max_length=12)
    share_form_raw = data.get("share_form")
    share_form: EquityForm | None = None
    if share_form_raw is not None:
        form_text = _require_text(share_form_raw, "listing.share_form", max_length=16)
        try:
            share_form = EquityForm(form_text)
        except ValueError:
            _fail("invalid_value", "listing.share_form", "expected share or adr")
    return ReportListing(
        name=_require_text(data["name"], "listing.name"),
        symbol=_require_text(data["symbol"], "listing.symbol", max_length=20),
        venue=_require_text(data["venue"], "listing.venue", max_length=32),
        currency=_require_currency(data["currency"], "listing.currency"),
        isin=isin,
        share_form=share_form,
    )


def _parse_sources(raw: object) -> tuple[ReportSource, ...]:
    """Decode and validate the ``sources`` list."""
    if not isinstance(raw, list):
        _fail("invalid_type", "sources", "list of sources required")
    if not raw:
        _fail("invalid_value", "sources", "at least one source is required")
    if len(raw) > MAX_LIST_LENGTH:
        _fail("invalid_value", "sources", f"exceeds {MAX_LIST_LENGTH} entries")
    sources: list[ReportSource] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        path = f"sources[{index}]"
        data = _require_object(item, path, _SOURCE_REQUIRED, _SOURCE_OPTIONAL)
        source_id = _require_text(data["id"], f"{path}.id", max_length=64)
        if source_id in seen:
            _fail("duplicate_source", f"{path}.id", "duplicate source ID")
        seen.add(source_id)
        kind_text = _require_text(data["kind"], f"{path}.kind", max_length=32)
        try:
            kind = SourceKind(kind_text)
        except ValueError:
            _fail("invalid_value", f"{path}.kind", "unknown source kind")
        url_raw = data.get("url")
        url = None if url_raw is None else _validate_https_url(url_raw, f"{path}.url")
        pub_raw = data.get("published_at")
        published_at = (
            None if pub_raw is None else _parse_date_or_utc(pub_raw, f"{path}.published_at")
        )
        ref_raw = data.get("reference")
        reference = (
            None if ref_raw is None else _require_text(ref_raw, f"{path}.reference")
        )
        sources.append(
            ReportSource(
                id=source_id,
                kind=kind,
                label=_require_text(data["label"], f"{path}.label"),
                url=url,
                published_at=published_at,
                reference=reference,
            )
        )
    return tuple(sources)


def _parse_statements(
    raw: object, path: str, known_sources: frozenset[str], *, allow_empty: bool
) -> tuple[ReportStatement, ...]:
    """Decode and validate a list of cited statements."""
    if not isinstance(raw, list):
        _fail("invalid_type", path, "list of statements required")
    if len(raw) > MAX_LIST_LENGTH:
        _fail("invalid_value", path, f"exceeds {MAX_LIST_LENGTH} entries")
    if not allow_empty and not raw:
        _fail("empty_summary" if path == "summary" else "invalid_value", path)
    statements: list[ReportStatement] = []
    for index, item in enumerate(raw):
        item_path = f"{path}[{index}]"
        data = _require_object(item, item_path, _STATEMENT_KEYS)
        statements.append(
            ReportStatement(
                text=_require_text(
                    data["text"],
                    f"{item_path}.text",
                    max_length=MAX_TEXT_LENGTH,
                    multiline=True,
                ),
                source_ids=_parse_source_ids(
                    data["source_ids"],
                    f"{item_path}.source_ids",
                    known_sources,
                    allow_empty=False,
                ),
            )
        )
    return tuple(statements)


def _parse_period(raw: object, path: str) -> ReportPeriod:
    """Decode and validate a metric period object."""
    data = _require_object(raw, path, _PERIOD_REQUIRED, _PERIOD_OPTIONAL)
    start_raw = data.get("start")
    start = None if start_raw is None else _parse_date(start_raw, f"{path}.start")
    return ReportPeriod(
        label=_require_text(data["label"], f"{path}.label", max_length=64),
        end=_parse_date(data["end"], f"{path}.end"),
        start=start,
    )


def _parse_metric(
    raw: object, path: str, known_sources: frozenset[str]
) -> ReportMetric:
    """Decode and validate one supporting metric."""
    data = _require_object(raw, path, _METRIC_REQUIRED, _METRIC_OPTIONAL)
    value_raw = data["value"]
    value = None if value_raw is None else _parse_decimal_number(value_raw, f"{path}.value")
    unit_raw = data.get("unit")
    unit = None if unit_raw is None else _require_text(unit_raw, f"{path}.unit", max_length=16)
    period_raw = data.get("period")
    period = None if period_raw is None else _parse_period(period_raw, f"{path}.period")
    if "source_ids" not in data:
        source_ids: tuple[str, ...] = ()
    else:
        source_ids = _parse_source_ids(
            data["source_ids"],
            f"{path}.source_ids",
            known_sources,
            allow_empty=(value is None),
        )
    reason_raw = data.get("reason")
    reason = None if reason_raw is None else _require_text(reason_raw, f"{path}.reason")
    return ReportMetric(
        value=value,
        unit=unit,
        period=period,
        provenance=_require_text(data["provenance"], f"{path}.provenance", max_length=64),
        as_of=_parse_date_or_utc(data["as_of"], f"{path}.as_of"),
        source_ids=source_ids,
        reason=reason,
    )


def _parse_metrics(raw: object, known_sources: frozenset[str]) -> ReportMetrics:
    """Decode and validate all five required supporting metrics."""
    data = _require_object(raw, "metrics", frozenset(_METRIC_NAMES))
    parsed = {
        name: _parse_metric(data[name], f"metrics.{name}", known_sources)
        for name in _METRIC_NAMES
    }
    return ReportMetrics(**parsed)


def _parse_scenarios(raw: object, known_sources: frozenset[str]) -> ReportScenarios:
    """Decode either three complete scenario results or an unavailable reason."""
    if not isinstance(raw, dict):
        _fail("invalid_type", "scenarios", "JSON object required")
    status = raw.get("status")
    if status == "available":
        data = _require_object(raw, "scenarios", _AVAILABLE_REQUIRED, _AVAILABLE_OPTIONAL)
        results_raw = _require_object(
            data["results"], "scenarios.results", frozenset(_SCENARIO_NAMES)
        )
        results: dict[str, ScenarioResult] = {}
        for scenario_name in _SCENARIO_NAMES:
            item_path = f"scenarios.results.{scenario_name}"
            item = _require_object(results_raw[scenario_name], item_path, _SCENARIO_RESULT_KEYS)
            results[scenario_name] = ScenarioResult(
                value_per_share=_parse_decimal_number(
                    item["value_per_share"], f"{item_path}.value_per_share"
                ),
                unit=_require_text(item["unit"], f"{item_path}.unit", max_length=16),
                source_ids=_parse_source_ids(
                    item["source_ids"],
                    f"{item_path}.source_ids",
                    known_sources,
                    allow_empty=False,
                ),
            )
        note_raw = data.get("note")
        note = (
            None
            if note_raw is None
            else _require_text(
                note_raw, "scenarios.note", max_length=MAX_TEXT_LENGTH, multiline=True
            )
        )
        return AvailableScenarios(
            origin=_require_text(data["origin"], "scenarios.origin", max_length=64),
            as_of=_parse_date_or_utc(data["as_of"], "scenarios.as_of"),
            cautious=results["cautious"],
            base=results["base"],
            optimistic=results["optimistic"],
            note=note,
        )
    if status == "unavailable":
        data = _require_object(raw, "scenarios", _UNAVAILABLE_REQUIRED, _UNAVAILABLE_OPTIONAL)
        source_ids = (
            ()
            if "source_ids" not in data
            else _parse_source_ids(
                data["source_ids"], "scenarios.source_ids", known_sources, allow_empty=True
            )
        )
        as_of_raw = data.get("as_of")
        as_of = None if as_of_raw is None else _parse_date_or_utc(as_of_raw, "scenarios.as_of")
        return UnavailableScenarios(
            origin=_require_text(data["origin"], "scenarios.origin", max_length=64),
            reason=_require_text(data["reason"], "scenarios.reason"),
            source_ids=source_ids,
            as_of=as_of,
        )
    _fail("invalid_scenarios", "scenarios.status", "expected available or unavailable")


def decode_report_object(raw: object) -> AnalysisReport:
    """Validate an already-parsed JSON object against schema v1.

    Callers parsing untrusted JSON must use :func:`_unique_object_pairs`,
    :func:`_reject_constant` and :func:`_parse_decimal` so duplicate keys,
    non-finite constants and floating-point rounding are rejected before
    validation.

    :param raw: Parsed JSON value from an untrusted producer.
    :return: Validated immutable :class:`AnalysisReport`.
    :raises ReportValidationError: If any schema, type, reference or safety rule fails.
    """
    envelope = _require_object(raw, "", _ENVELOPE_KEYS)
    version = envelope["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        _fail("unsupported_schema_version", "schema_version", "only version 1 is supported")

    sources = _parse_sources(envelope["sources"])
    known_sources = frozenset(source.id for source in sources)
    return AnalysisReport(
        schema_version=version,
        run_id=_require_text(envelope["run_id"], "run_id", max_length=128),
        completed_at=_parse_utc_datetime(envelope["completed_at"], "completed_at"),
        as_of=_parse_date_or_utc(envelope["as_of"], "as_of"),
        listing=_parse_listing(envelope["listing"]),
        summary=_parse_statements(
            envelope["summary"], "summary", known_sources, allow_empty=False
        ),
        opportunities=_parse_statements(
            envelope["opportunities"], "opportunities", known_sources, allow_empty=True
        ),
        risks=_parse_statements(
            envelope["risks"], "risks", known_sources, allow_empty=True
        ),
        metrics=_parse_metrics(envelope["metrics"], known_sources),
        sources=sources,
        scenarios=_parse_scenarios(envelope["scenarios"], known_sources),
    )


def _parse_report_json(payload: str | bytes) -> object:
    """Parse bounded report JSON before applying schema validation.

    :param payload: Raw JSON text or UTF-8 bytes from an untrusted producer.
    :return: Parsed JSON with exact decimal numbers and unique keys.
    :raises ReportValidationError: If the input exceeds the size limit or is invalid JSON.
    """
    if isinstance(payload, bytes):
        if len(payload) > MAX_REPORT_BYTES:
            _fail("payload_too_large", "", f"exceeds {MAX_REPORT_BYTES} bytes")
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            _fail("invalid_json", "", "invalid UTF-8")
    elif type(payload) is str:
        if (
            len(payload) > MAX_REPORT_BYTES
            or len(payload.encode("utf-8", "surrogatepass")) > MAX_REPORT_BYTES
        ):
            _fail("payload_too_large", "", f"exceeds {MAX_REPORT_BYTES} bytes")
        text = payload
    else:
        _fail("invalid_type", "", "JSON string or UTF-8 bytes required")
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
            parse_float=_parse_decimal,
        )
    except ReportValidationError:
        raise
    except (ValueError, RecursionError):
        _fail("invalid_json", "", "malformed JSON")


def decode_report(payload: str | bytes) -> AnalysisReport:
    """Strictly decode a version 1 analysis report JSON document.

    :param payload: Raw JSON text or UTF-8 bytes from an untrusted producer.
    :return: Validated immutable :class:`AnalysisReport`.
    :raises ReportValidationError: If any schema, type, reference or safety rule fails.
    """
    return decode_report_object(_parse_report_json(payload))


def _format_temporal(value: date | datetime) -> str:
    """Format a date or UTC datetime canonically for JSON output."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value.isoformat()


def _format_decimal(value: Decimal) -> str:
    """Serialize a finite bounded ``Decimal`` as an exact JSON number token."""
    if not value.is_finite() or value.copy_abs() > MAX_ABS_NUMBER:
        _fail("non_finite_value", "", "non-finite or out-of-bounds decimal")
    if value == 0:
        return "0"
    return format(value, "f")


def _dump_json(value: object) -> str:
    """Serialize allowlisted Python values without converting ``Decimal`` to float."""
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if isinstance(value, Decimal):
        return _format_decimal(value)
    if type(value) is str:
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_dump_json(item) for item in value) + "]"
    if isinstance(value, dict):
        items = (
            f"{json.dumps(key, ensure_ascii=False)}:{_dump_json(item)}"
            for key, item in value.items()
        )
        return "{" + ",".join(items) + "}"
    _fail("invalid_type", "", f"unsupported value type {type(value).__name__}")


def _report_to_payload(report: AnalysisReport) -> dict[str, object]:
    """Convert an :class:`AnalysisReport` into its canonical JSON-ready dict."""
    def period_dict(period: ReportPeriod | None) -> dict[str, object] | None:
        if period is None:
            return None
        return {
            "label": period.label,
            "start": None if period.start is None else period.start.isoformat(),
            "end": period.end.isoformat(),
        }

    def statement_dict(statement: ReportStatement) -> dict[str, object]:
        return {"text": statement.text, "source_ids": list(statement.source_ids)}

    def metric_dict(metric: ReportMetric) -> dict[str, object]:
        return {
            "value": metric.value,
            "unit": metric.unit,
            "period": period_dict(metric.period),
            "provenance": metric.provenance,
            "as_of": _format_temporal(metric.as_of),
            "source_ids": list(metric.source_ids),
            "reason": metric.reason,
        }

    if isinstance(report.scenarios, AvailableScenarios):
        scenarios: dict[str, object] = {
            "status": "available",
            "origin": report.scenarios.origin,
            "as_of": _format_temporal(report.scenarios.as_of),
            "results": {
                scenario.value: {
                    "value_per_share": result.value_per_share,
                    "unit": result.unit,
                    "source_ids": list(result.source_ids),
                }
                for scenario, result in report.scenarios.by_scenario().items()
            },
            "note": report.scenarios.note,
        }
    else:
        scenarios = {
            "status": "unavailable",
            "origin": report.scenarios.origin,
            "reason": report.scenarios.reason,
            "source_ids": list(report.scenarios.source_ids),
            "as_of": (
                None if report.scenarios.as_of is None else _format_temporal(report.scenarios.as_of)
            ),
        }

    return {
        "schema_version": report.schema_version,
        "run_id": report.run_id,
        "completed_at": _format_temporal(report.completed_at),
        "as_of": _format_temporal(report.as_of),
        "listing": {
            "name": report.listing.name,
            "symbol": report.listing.symbol,
            "venue": report.listing.venue,
            "currency": report.listing.currency,
            "isin": report.listing.isin,
            "share_form": None if report.listing.share_form is None else report.listing.share_form.value,
        },
        "summary": [statement_dict(item) for item in report.summary],
        "opportunities": [statement_dict(item) for item in report.opportunities],
        "risks": [statement_dict(item) for item in report.risks],
        "metrics": {
            name: metric_dict(metric) for name, metric in report.metrics.by_name().items()
        },
        "sources": [
            {
                "id": source.id,
                "kind": source.kind.value,
                "label": source.label,
                "url": source.url,
                "published_at": (
                    None if source.published_at is None else _format_temporal(source.published_at)
                ),
                "reference": source.reference,
            }
            for source in report.sources
        ],
        "scenarios": scenarios,
    }


def encode_report(report: AnalysisReport) -> str:
    """Encode a validated report as deterministic UTF-8 JSON with exact decimals.

    :param report: Validated :class:`AnalysisReport`.
    :return: Canonical JSON string matching schema v1.
    """
    if not isinstance(report, AnalysisReport):
        _fail("invalid_type", "", "AnalysisReport required")
    return _dump_json(_report_to_payload(report))


__all__ = [
    "SCHEMA_VERSION",
    "MAX_REPORT_BYTES",
    "AnalysisReport",
    "AvailableScenarios",
    "IngestedReport",
    "ReportListing",
    "ReportMetric",
    "ReportMetrics",
    "ReportOrigin",
    "ReportPeriod",
    "ReportScenarios",
    "ReportSource",
    "ReportStatement",
    "ReportValidationError",
    "ScenarioResult",
    "SourceKind",
    "UnavailableScenarios",
    "bind_report",
    "decode_report",
    "decode_report_object",
    "encode_report",
]
