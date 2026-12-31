"""MCP preview and confirmed-save tools for versioned v1 value-analysis reports (#522).

Reuses the closed v1 contract (:mod:`portfolio_dashboard.analysis_report`), the
import preview helpers (:mod:`portfolio_dashboard.web.report_import`) and the
private repository (:mod:`portfolio_dashboard.analysis_report_store`) without
changing the report format, creating database files during preview, or logging
report contents or tokens.
"""

from __future__ import annotations

import hashlib
import math
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.analysis_report import (
    _ENVELOPE_KEYS,
    AnalysisReport,
    ReportOrigin,
    ReportValidationError,
    bind_report,
    decode_report,
    decode_report_object,
)
from portfolio_dashboard.analysis_report_store import (
    AnalysisReportRepository,
    IdentityStatus,
    ReportStoreError,
)
from portfolio_dashboard.mcp_server.analysis_tools import (
    REPORTS_NOT_CONFIGURED_MESSAGE,
    _report_db_missing,
)
from portfolio_dashboard.web.report_import import (
    _CONFLICT_STORE_CODES,
    _INTERNAL_STORE_MESSAGE,
    _INVALID_SCHEMA_MESSAGE,
    _PAYLOAD_TOO_LARGE_MESSAGE,
    _PREVIEW_EXPIRED_MESSAGE,
    _PREVIEW_NOT_FOUND_MESSAGE,
    _PREVIEW_TOKEN_INVALID_MESSAGE,
    _RETRYABLE_STORE_CODES,
    _STORAGE_ERROR_MESSAGE,
    _TOKEN_RE,
    _VALIDATION_MESSAGES,
    _WATCHLIST_NEW_NOTE,
    MAX_PREVIEWS,
    PREVIEW_TTL,
    _build_preview_payload,
    _payload_sha256,
    _safe_field_path,
    _watchlist_effect,
)

MCP_ORIGIN_LABEL = "Claude (MCP)"
_MAX_INPUT_DEPTH = 32
_MAX_INPUT_NODES = 10_000
_PREVIEW_NOTE = (
    "Vorschau speichert nichts und legt keine Watchlist-Aktion an. "
    "Erst nach ausdrücklichem Ja des Besitzers mit save_report(token) speichern."
)


@dataclass(frozen=True, slots=True)
class _McpPreviewRecord:
    """Bounded server-side binding from preview token to validated report."""

    report: AnalysisReport
    payload_sha256: str
    created_at: datetime
    expires_at: datetime


def _hash_token(token: str) -> str:
    """Return the SHA-256 hex key used to index preview records."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class McpReportPreviewStore:
    """Thread-safe, bounded, clock-driven preview store holding validated reports.

    Records stay valid until expiry (10 minutes) so repeating ``save_report``
    with the same token returns the already-saved report without duplicates.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl: timedelta = PREVIEW_TTL,
        max_previews: int = MAX_PREVIEWS,
    ) -> None:
        """Initialize an empty preview store bounded to ``max_previews`` entries.

        :param clock: Reference UTC clock for expiry checks.
        :param ttl: Validity duration of each issued preview token.
        :param max_previews: Maximum number of retained preview records.
        """
        self._clock = clock
        self._ttl = ttl
        self._max_previews = max_previews
        self._lock = threading.Lock()
        self._records: dict[str, _McpPreviewRecord] = {}

    def _now(self) -> datetime:
        """Return the current timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _is_expired(self, record: _McpPreviewRecord, now: datetime) -> bool:
        """Return True when ``now`` is outside ``[created_at, expires_at)``."""
        return not (record.created_at <= now < record.expires_at)

    def _evict_if_full(self, now: datetime) -> None:
        """Remove expired records first, then oldest entries, to cap memory."""
        for key, record in list(self._records.items()):
            if self._is_expired(record, now):
                self._records.pop(key, None)
        while len(self._records) >= self._max_previews:
            oldest = next(iter(self._records))
            self._records.pop(oldest, None)

    def create(self, *, report: AnalysisReport, payload_sha256: str) -> tuple[str, datetime]:
        """Issue an opaque preview token bound to ``report`` and ``payload_sha256``.

        :param report: Validated :class:`AnalysisReport`.
        :param payload_sha256: Canonical SHA-256 hex digest of ``report``.
        :return: Tuple ``(token, expires_at)``.
        """
        now = self._now()
        expires_at = now + self._ttl
        token = secrets.token_urlsafe(32)
        key = _hash_token(token)
        with self._lock:
            self._evict_if_full(now)
            self._records[key] = _McpPreviewRecord(
                report=report,
                payload_sha256=payload_sha256,
                created_at=now,
                expires_at=expires_at,
            )
        return token, expires_at

    def lookup(self, token: object) -> tuple[AnalysisReport, str]:
        """Return the validated ``(report, payload_sha256)`` for a live token.

        :param token: Opaque token passed to ``save_report``.
        :return: Tuple of validated report and canonical SHA-256 hex digest.
        :raises ToolError: With a German message when invalid, unknown or expired.
        """
        if type(token) is not str or not _TOKEN_RE.fullmatch(token):
            raise ToolError(_PREVIEW_TOKEN_INVALID_MESSAGE)
        now = self._now()
        key = _hash_token(token)
        with self._lock:
            record = self._records.get(key)
            if record is None:
                raise ToolError(_PREVIEW_NOT_FOUND_MESSAGE)
            if self._is_expired(record, now):
                self._records.pop(key, None)
                raise ToolError(_PREVIEW_EXPIRED_MESSAGE)
            return record.report, record.payload_sha256


def _convert_json_numbers(
    value: object,
    path: str = "",
    *,
    depth: int = 0,
    budget: list[int] | None = None,
) -> object:
    """Convert JSON ``float`` values from MCP arguments to exact ``Decimal`` objects.

    Rejects non-finite floats, unsupported Python types, deep nesting and
    excessive node counts before schema validation.
    """
    if budget is None:
        budget = [_MAX_INPUT_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_INPUT_DEPTH:
        raise ReportValidationError("invalid_value", path, "structure limit exceeded")
    if value is None or type(value) is bool or type(value) is int or type(value) is str:
        return value
    if isinstance(value, Decimal):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ReportValidationError("non_finite_value", path, "non-finite float")
        return Decimal(str(value))
    if isinstance(value, list):
        return [
            _convert_json_numbers(item, f"{path}[{index}]", depth=depth + 1, budget=budget)
            for index, item in enumerate(value)
        ]
    if isinstance(value, dict):
        result: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ReportValidationError("invalid_type", path, "string key required")
            child_path = f"{path}.{key}" if path else key
            result[key] = _convert_json_numbers(item, child_path, depth=depth + 1, budget=budget)
        return result
    raise ReportValidationError("invalid_type", path, "unsupported value type")


def _format_validation_error(exc: ReportValidationError) -> str:
    """Format a safe German validation message naming allowlisted field paths."""
    if exc.code == "payload_too_large":
        return _PAYLOAD_TOO_LARGE_MESSAGE
    field = _safe_field_path(exc)
    message = _VALIDATION_MESSAGES.get(exc.code, _INVALID_SCHEMA_MESSAGE)
    if field:
        return f"{_INVALID_SCHEMA_MESSAGE} Feld '{field}': {message}"
    return f"{_INVALID_SCHEMA_MESSAGE} {message}"


def _decode_report_input(report_input: object) -> AnalysisReport:
    """Decode either a raw JSON string or an already-parsed JSON dict as schema v1.

    :param report_input: Report payload supplied to ``preview_report``.
    :return: Validated immutable :class:`AnalysisReport`.
    :raises ToolError: With a safe German message naming failing fields.
    """
    try:
        if type(report_input) is str:
            return decode_report(report_input)
        if isinstance(report_input, dict):
            missing = sorted(_ENVELOPE_KEYS - set(report_input))
            if len(missing) > 1:
                fields = ", ".join(missing)
                raise ToolError(f"{_INVALID_SCHEMA_MESSAGE} Fehlende Pflichtfelder: {fields}.")
            converted = _convert_json_numbers(report_input)
            return decode_report_object(converted)
        raise ToolError(f"{_INVALID_SCHEMA_MESSAGE} Erwartet wird ein JSON-Objekt oder JSON-Text.")
    except ReportValidationError as exc:
        raise ToolError(_format_validation_error(exc)) from None


def _store_error_to_tool_error(exc: ReportStoreError) -> ToolError:
    """Convert a :class:`ReportStoreError` into a safe German :class:`ToolError`."""
    if exc.code in _CONFLICT_STORE_CODES or exc.code in ("invalid_input", "data"):
        return ToolError(str(exc))
    if exc.code in _RETRYABLE_STORE_CODES:
        return ToolError(_STORAGE_ERROR_MESSAGE)
    return ToolError(_INTERNAL_STORE_MESSAGE)


def _preview_watchlist_effect(
    report_store: AnalysisReportRepository,
    report: AnalysisReport,
    payload_sha256: str,
) -> dict[str, object]:
    """Compute the Watchlist effect without creating a missing SQLite database."""
    if _report_db_missing(report_store):
        return {
            "action": "enqueue_membership_intent",
            "creates_report": True,
            "creates_intent": True,
            "creates_replica_op": True,
            "identity_status": IdentityStatus.PROVISIONAL.value,
            "existing_report_id": None,
            "note": _WATCHLIST_NEW_NOTE,
        }
    return _watchlist_effect(report_store, report, payload_sha256)


def preview_report_tool(
    report_store: AnalysisReportRepository | None,
    preview_store: McpReportPreviewStore,
    report_input: object,
) -> dict[str, object]:
    """Validate a v1 value-analysis report and return a non-mutating preview.

    :param report_store: Configured report repository, or ``None`` when disabled.
    :param preview_store: Bounded preview token store.
    :param report_input: Schema v1 report as JSON object or JSON text.
    :return: Preview payload with summary, listing, DCF cases, sources, Watchlist
        effect and preview token; or a German unavailable hint when archive is off.
    :raises ToolError: On invalid report input or repository failures.
    """
    if report_store is None:
        return {
            "available": False,
            "stored": False,
            "reason": REPORTS_NOT_CONFIGURED_MESSAGE,
        }
    report = _decode_report_input(report_input)
    try:
        _, payload_sha256 = _payload_sha256(report)
        effect = _preview_watchlist_effect(report_store, report, payload_sha256)
    except ReportValidationError as exc:
        raise ToolError(_format_validation_error(exc)) from None
    except ReportStoreError as exc:
        raise _store_error_to_tool_error(exc) from None
    except OSError:
        raise ToolError(_STORAGE_ERROR_MESSAGE) from None

    token, expires_at = preview_store.create(report=report, payload_sha256=payload_sha256)
    payload = _build_preview_payload(
        report,
        token=token,
        expires_at=expires_at,
        payload_sha256=payload_sha256,
        watchlist_effect=effect,
    )
    payload["available"] = True
    payload["stored"] = False
    payload["origin_label"] = MCP_ORIGIN_LABEL
    payload["original_source"] = MCP_ORIGIN_LABEL
    payload["note"] = _PREVIEW_NOTE
    return payload


def save_report_tool(
    report_store: AnalysisReportRepository | None,
    preview_store: McpReportPreviewStore,
    token: str,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """Commit a previously previewed report under origin ``Claude (MCP)``.

    Uses :attr:`ReportOrigin.CLAUDE_IMPORT` as the repository enum key (no
    schema or format change) and stores ``"Claude (MCP)"`` as
    ``original_source`` on the identity row.

    :param report_store: Configured report repository, or ``None`` when disabled.
    :param preview_store: Bounded preview token store.
    :param token: Opaque preview token returned by ``preview_report``.
    :param clock: Reference UTC clock for ``archived_at``.
    :return: Saved report summary with ``created=True`` only on first write;
        or a German unavailable hint when the archive is off.
    :raises ToolError: On invalid, unknown or expired token, or store failures.
    """
    if report_store is None:
        return {
            "available": False,
            "saved": False,
            "reason": REPORTS_NOT_CONFIGURED_MESSAGE,
        }
    report, payload_sha256 = preview_store.lookup(token)
    try:
        ingested = bind_report(
            report,
            origin=ReportOrigin.CLAUDE_IMPORT,
            archived_at=clock().astimezone(UTC),
        )
        saved = report_store.save_report(
            ingested,
            original_source=MCP_ORIGIN_LABEL,
            verified_identity=None,
        )
    except ReportStoreError as exc:
        raise _store_error_to_tool_error(exc) from None
    except OSError:
        raise ToolError(_STORAGE_ERROR_MESSAGE) from None

    return {
        "available": True,
        "saved": True,
        "report_id": saved.report.report_id,
        "origin": saved.report.ingested.origin.value,
        "origin_label": MCP_ORIGIN_LABEL,
        "original_source": saved.report.identity.original_source,
        "run_id": saved.report.ingested.report.run_id,
        "created": saved.created,
        "archived_at": saved.report.ingested.archived_at.isoformat(),
        "identity_status": saved.report.identity.status.value,
        "watchlist_intent": {
            "intent_id": saved.intent.intent_id,
            "status": saved.intent.status.value,
        },
        "replica_op": {
            "op_id": saved.replica_op.op_id,
            "generation": saved.replica_op.generation,
            "op_type": saved.replica_op.op_type.value,
            "status": saved.replica_op.status.value,
        },
        "payload_sha256": payload_sha256,
    }


__all__ = [
    "MCP_ORIGIN_LABEL",
    "McpReportPreviewStore",
    "preview_report_tool",
    "save_report_tool",
]
