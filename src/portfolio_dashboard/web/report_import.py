"""Protected preview and confirmation routes for Claude report imports (#542).

Adds ``POST /api/reports/import/preview`` and ``POST /api/reports/import/confirm``
behind the existing private-network boundary, owner session and CSRF checks
(:class:`ReportAccess`). Enforces a hard 256 KiB streaming cap before parsing,
strict UTF-8 JSON without duplicate keys or non-finite constants, schema v1
validation and provenance checks, and binds confirmation to the normalized
preview hash, verified owner identity and a 10-minute expiry.

The server always assigns ``ReportOrigin.CLAUDE_IMPORT``, keeps imported listing
identities ``provisional``, spends no model quota and never dereferences URLs.
All JSON output escapes HTML/JS-significant characters on the wire while keeping
plain text intact after JSON decoding.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext

from fastapi import FastAPI, Request
from fastapi.responses import Response

from portfolio_dashboard.analysis_report import (
    MAX_ABS_NUMBER,
    MAX_REPORT_BYTES,
    AnalysisReport,
    AvailableScenarios,
    ReportMetric,
    ReportOrigin,
    ReportScenarios,
    ReportStatement,
    ReportValidationError,
    _format_decimal,
    _format_temporal,
    _parse_decimal,
    _reject_constant,
    _unique_object_pairs,
    bind_report,
    decode_report,
    decode_report_object,
    encode_report,
)
from portfolio_dashboard.analysis_report_store import (
    AnalysisReportRepository,
    IdentityStatus,
    ReportStoreError,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, _german
from portfolio_dashboard.valuation_rows import SCENARIO_LABELS
from portfolio_dashboard.web.report_access import (
    _SECURITY_HEADERS,
    ReportAccess,
    _raw_headers,
    _utc_now,
)

IMPORT_PREVIEW_PATH = "/api/reports/import/preview"
IMPORT_CONFIRM_PATH = "/api/reports/import/confirm"
PREVIEW_TTL = timedelta(minutes=10)
MAX_PREVIEWS = 64

_METRIC_LABELS = {
    "last_close": "Letzter Schlusskurs",
    "market_cap": "Marktkapitalisierung",
    "latest_annual_revenue": "Letzter Jahresumsatz",
    "revenue_yoy_growth": "Umsatzwachstum (Vorjahr)",
    "eligible_fcf": "Freier Cashflow (DCF)",
}
_AMOUNT_SCALES = ((12, "Bio."), (9, "Mrd."), (6, "Mio."))

_CONFIRM_KEYS = frozenset({"preview_token", "confirmed", "report"})
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_SAFE_FIELD_PATH_RE = re.compile(r"[A-Za-z0-9_.\[\]]{1,128}")

_CONTENT_TYPE_MESSAGE = "Inhaltstyp muss application/json (UTF-8) sein."
_BAD_CONTENT_LENGTH_MESSAGE = "Ungültige Content-Length-Angabe."
_PAYLOAD_TOO_LARGE_MESSAGE = "Bericht überschreitet die maximale Größe von 256 KiB."
_INVALID_UTF8_MESSAGE = "Anfrage ist kein gültiges UTF-8."
_INVALID_SCHEMA_MESSAGE = "Ungültiges Berichtsformat."
_STORE_UNAVAILABLE_MESSAGE = "Berichtsspeicher ist derzeit nicht verfügbar."
_STORAGE_ERROR_MESSAGE = "Bericht konnte derzeit nicht im Archiv gespeichert werden."
_INTERNAL_STORE_MESSAGE = "Interner Fehler beim Zugriff auf den Berichtsspeicher."
_CONFIRMATION_REQUIRED_MESSAGE = "Explizite Bestätigung (confirmed: true) ist erforderlich."
_PREVIEW_TOKEN_INVALID_MESSAGE = "Vorschau-Token ist ungültig."
_PREVIEW_NOT_FOUND_MESSAGE = "Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen."
_PREVIEW_EXPIRED_MESSAGE = "Die Vorschau ist abgelaufen (maximal 10 Minuten gültig). Bitte erneut prüfen."
_PREVIEW_FOREIGN_MESSAGE = "Die Vorschau gehört zu einem anderen Konto."
_PREVIEW_MISMATCH_MESSAGE = "Der Inhalt stimmt nicht mit der geprüften Vorschau überein."
_ORIGIN_LABEL = "Claude-Import (extern)"
_PREVIEW_NOTE = "Vorschau erstellt keinen Bericht und keine Watchlist-Aktion."
_WATCHLIST_NEW_NOTE = (
    "Ein Bericht und ein unverifizierter Watchlist-Eintrag (ausstehend) sowie ein "
    "unabhängiger R2-Abgleich werden vorgemerkt."
)
_WATCHLIST_REPLAY_NOTE = (
    "Dieser identische Import ist bereits archiviert; eine Bestätigung legt keinen "
    "zweiten Bericht und keine weitere Aktion an."
)
_WATCHLIST_CONFLICT_NOTE = (
    "Zu dieser Lauf-ID existiert bereits ein Bericht mit abweichendem Inhalt; "
    "die Bestätigung wird als Konflikt abgelehnt."
)

_VALIDATION_MESSAGES: dict[str, str] = {
    "payload_too_large": _PAYLOAD_TOO_LARGE_MESSAGE,
    "invalid_json": "Ungültiges JSON-Format.",
    "invalid_type": "Ungültiger Datentyp für dieses Feld.",
    "missing_field": "Pflichtfeld fehlt.",
    "unexpected_field": "Unzulässiges oder nicht unterstütztes Feld.",
    "duplicate_key": "Doppelter JSON-Schlüssel ist nicht erlaubt.",
    "non_finite_value": "Nur endliche Zahlen sind zulässig.",
    "unsupported_schema_version": "Nicht unterstützte Schema-Version (nur Version 1).",
    "invalid_value": "Feldwert ist ungültig oder außerhalb der erlaubten Grenzen.",
    "invalid_date": "Ungültiges Datum oder fehlender UTC-Zeitstempel.",
    "invalid_currency": "Ungültiger ISO-4217-Währungscode.",
    "invalid_unit": "Ungültige Einheit für diese Kennzahl.",
    "invalid_isin": "Ungültiges ISIN-Format.",
    "invalid_url": "Nur absolute https://-URLs ohne Zugangsdaten sind zulässig.",
    "dangling_source": "Quellenverweis zeigt auf keine deklarierte Quelle.",
    "duplicate_source": "Doppelte Quellen-ID oder doppelter Quellenverweis.",
    "empty_summary": "Die Zusammenfassung darf nicht leer sein.",
    "missing_reason": "Für fehlende Kennzahlen ist ein Grund erforderlich.",
    "unexpected_reason": "Vorhandene Kennzahlen dürfen keinen Fehlgrund enthalten.",
    "invalid_scenarios": "Szenarien müssen vollständig (available) oder begründet (unavailable) sein.",
}

_RETRYABLE_STORE_CODES = frozenset({"busy", "path", "permissions"})
_CONFLICT_STORE_CODES = frozenset({"conflict", "deleted_replay"})


class _ImportHttpError(Exception):
    """Controlled HTTP rejection with a fixed safe German message."""

    def __init__(self, status_code: int, payload: Mapping[str, object]) -> None:
        """Store HTTP status code and JSON-ready safe error payload."""
        super().__init__(str(payload.get("detail", "")))
        self.status_code = status_code
        self.payload = dict(payload)


def _safe_json_dumps(payload: object) -> bytes:
    """Serialize JSON while escaping HTML/JS-significant characters on the wire."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    encoded = (
        encoded.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return encoded.encode("utf-8")


def _safe_json_response(payload: object, *, status_code: int = 200) -> Response:
    """Return a non-cacheable JSON response with HTML/JS-safe wire escaping."""
    return Response(
        content=_safe_json_dumps(payload),
        status_code=status_code,
        media_type="application/json",
        headers=_SECURITY_HEADERS,
    )


def _safe_field_path(exc: ReportValidationError) -> str:
    """Return an allowlisted field path or an empty string for untrusted keys."""
    if exc.code in ("duplicate_key", "unexpected_field"):
        return ""
    path = exc.path
    return path if _SAFE_FIELD_PATH_RE.fullmatch(path) else ""


def _validation_error_response(exc: ReportValidationError) -> Response:
    """Convert a ``ReportValidationError`` into a safe 413 or 422 JSON response."""
    if exc.code == "payload_too_large":
        return _safe_json_response({"detail": _PAYLOAD_TOO_LARGE_MESSAGE}, status_code=413)
    field = _safe_field_path(exc)
    message = _VALIDATION_MESSAGES.get(exc.code, _INVALID_SCHEMA_MESSAGE)
    return _safe_json_response(
        {
            "detail": _INVALID_SCHEMA_MESSAGE,
            "errors": [{"code": exc.code, "field": field, "message": message}],
        },
        status_code=422,
    )


def _field_error(code: str, field: str, message: str, *, status_code: int = 422) -> _ImportHttpError:
    """Build a structured safe validation error matching the 422 response contract."""
    return _ImportHttpError(
        status_code,
        {
            "detail": _INVALID_SCHEMA_MESSAGE if status_code == 422 else message,
            "errors": [{"code": code, "field": field, "message": message}],
        },
    )


def _validate_content_type(request: Request) -> None:
    """Require a single ``application/json`` Content-Type header with optional UTF-8 charset."""
    values = _raw_headers(request, "content-type")
    if len(values) != 1:
        raise _ImportHttpError(415, {"detail": _CONTENT_TYPE_MESSAGE})
    try:
        raw = values[0].decode("ascii")
    except UnicodeDecodeError:
        raise _ImportHttpError(415, {"detail": _CONTENT_TYPE_MESSAGE}) from None
    parts = [part.strip() for part in raw.split(";")]
    if not parts or parts[0].lower() != "application/json":
        raise _ImportHttpError(415, {"detail": _CONTENT_TYPE_MESSAGE})
    for param in parts[1:]:
        if not param:
            continue
        key, sep, value = param.partition("=")
        if not sep or key.strip().lower() != "charset":
            raise _ImportHttpError(415, {"detail": _CONTENT_TYPE_MESSAGE})
        charset = value.strip().strip('"').lower()
        if charset != "utf-8":
            raise _ImportHttpError(415, {"detail": _CONTENT_TYPE_MESSAGE})


def _check_content_length(request: Request, max_bytes: int) -> None:
    """Reject malformed, conflicting or oversized ``Content-Length`` headers up front."""
    values = _raw_headers(request, "content-length")
    if not values:
        return
    if len(values) != 1:
        raise _ImportHttpError(400, {"detail": _BAD_CONTENT_LENGTH_MESSAGE})
    try:
        raw = values[0].decode("ascii").strip()
    except UnicodeDecodeError:
        raise _ImportHttpError(400, {"detail": _BAD_CONTENT_LENGTH_MESSAGE}) from None
    if not raw or not raw.isascii() or not raw.isdigit():
        raise _ImportHttpError(400, {"detail": _BAD_CONTENT_LENGTH_MESSAGE})
    if int(raw) > max_bytes:
        raise _ImportHttpError(413, {"detail": _PAYLOAD_TOO_LARGE_MESSAGE})


async def _read_bounded_body(request: Request, *, max_bytes: int = MAX_REPORT_BYTES) -> bytes:
    """Stream the request body while enforcing a hard byte cap without trusting headers.

    :param request: Incoming FastAPI request.
    :param max_bytes: Maximum accepted raw byte count.
    :return: Complete raw request body bytes within ``max_bytes``.
    :raises _ImportHttpError: ``415``, ``400`` or ``413`` before buffering beyond ``max_bytes``.
    """
    _validate_content_type(request)
    _check_content_length(request, max_bytes)
    buffer = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buffer) + len(chunk) > max_bytes:
            raise _ImportHttpError(413, {"detail": _PAYLOAD_TOO_LARGE_MESSAGE})
        buffer.extend(chunk)
    return bytes(buffer)


def _decode_utf8(raw_bytes: bytes) -> str:
    """Decode raw request bytes strictly as UTF-8."""
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise _field_error("invalid_json", "", _INVALID_UTF8_MESSAGE) from None


def _hash_token(token: str) -> str:
    """Return the SHA-256 hex key used to index server-side preview records."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _payload_sha256(report: AnalysisReport) -> tuple[str, str]:
    """Encode a report canonically and return ``(canonical_json, sha256_hex)``.

    :param report: Validated :class:`AnalysisReport`.
    :return: Tuple of canonical JSON text and its lowercase SHA-256 hex digest.
    :raises ReportValidationError: If canonical expansion exceeds ``MAX_REPORT_BYTES``.
    """
    canonical = encode_report(report)
    canonical_bytes = canonical.encode("utf-8")
    if len(canonical_bytes) > MAX_REPORT_BYTES:
        raise ReportValidationError("payload_too_large", "", "canonical payload too large")
    return canonical, hashlib.sha256(canonical_bytes).hexdigest()


@dataclass(frozen=True, slots=True)
class _PreviewRecord:
    """Content-free server-side preview binding record."""

    payload_sha256: str
    owner_ref: str
    created_at: datetime
    expires_at: datetime


class ImportPreviewStore:
    """Thread-safe, bounded, clock-driven store of normalized import preview bindings.

    Records stay valid until expiry (10 minutes) so replaying an exact confirmed
    import returns the same stored report without creating duplicates.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = _utc_now,
        ttl: timedelta = PREVIEW_TTL,
        max_previews: int = MAX_PREVIEWS,
    ) -> None:
        """Create an empty preview store bounded to ``max_previews`` records."""
        self._clock = clock
        self._ttl = ttl
        self._max_previews = max_previews
        self._lock = threading.Lock()
        self._records: dict[str, _PreviewRecord] = {}

    def _now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _is_expired(self, record: _PreviewRecord, now: datetime) -> bool:
        """Return True when ``now`` falls outside ``[created_at, expires_at)``."""
        return not (record.created_at <= now < record.expires_at)

    def _evict_if_full(self, now: datetime) -> None:
        """Drop expired records first, then oldest entries, to bound memory strictly."""
        for key, record in list(self._records.items()):
            if self._is_expired(record, now):
                self._records.pop(key, None)
        while len(self._records) >= self._max_previews:
            oldest = next(iter(self._records))
            self._records.pop(oldest, None)

    def create(self, *, owner_ref: str, payload_sha256: str) -> tuple[str, datetime]:
        """Issue an opaque preview token bound to ``owner_ref`` and ``payload_sha256``."""
        now = self._now()
        expires_at = now + self._ttl
        token = secrets.token_urlsafe(32)
        key = _hash_token(token)
        with self._lock:
            self._evict_if_full(now)
            self._records[key] = _PreviewRecord(
                payload_sha256=payload_sha256,
                owner_ref=owner_ref,
                created_at=now,
                expires_at=expires_at,
            )
        return token, expires_at

    def verify(self, token: str, *, owner_ref: str, payload_sha256: str) -> None:
        """Verify that ``token`` is live and bound to the exact owner and normalized payload.

        :param token: Opaque preview token submitted with confirmation.
        :param owner_ref: Verified owner reference from the active server session.
        :param payload_sha256: SHA-256 hex digest of the revalidated canonical report.
        :raises _ImportHttpError: ``403`` for unknown, expired or foreign previews;
            ``409`` when the submitted report differs from the previewed payload.
        """
        now = self._now()
        key = _hash_token(token)
        with self._lock:
            record = self._records.get(key)
            if record is None:
                raise _ImportHttpError(403, {"detail": _PREVIEW_NOT_FOUND_MESSAGE})
            if self._is_expired(record, now):
                self._records.pop(key, None)
                raise _ImportHttpError(403, {"detail": _PREVIEW_EXPIRED_MESSAGE})
        if not hmac.compare_digest(record.owner_ref, owner_ref):
            raise _ImportHttpError(403, {"detail": _PREVIEW_FOREIGN_MESSAGE})
        if not hmac.compare_digest(record.payload_sha256, payload_sha256):
            raise _ImportHttpError(409, {"detail": _PREVIEW_MISMATCH_MESSAGE})


def _statement_view(statement: ReportStatement) -> dict[str, object]:
    """Serialize one cited statement for the import preview response."""
    return {"text": statement.text, "source_ids": list(statement.source_ids)}


def _report_number(value: Decimal) -> str:
    """Format a report number without rounding a nonzero value to zero."""
    places = -value.adjusted() if 0 < value.copy_abs() <= Decimal("0.005") else 2
    return _german(value, places)


def _report_value_label(value: Decimal | None, unit: str | None) -> str:
    """Format a validated report value for both the web view and PDF."""
    if value is None:
        return NOT_AVAILABLE
    assert unit is not None  # Report metrics with values and all DCF results have units.
    with localcontext() as context:
        # A valid report can exceed the default precision, even before converting to percent.
        context.prec = max(len(value.as_tuple().digits), MAX_ABS_NUMBER.adjusted() + 5)
        if unit.endswith("/share"):
            return f"{_report_number(value)} {unit.removesuffix('/share')} je Aktie"
        if unit == "fraction":
            percent = _report_number(value.scaleb(2)).rstrip("0").rstrip(",")
            return f"{percent} %"
        for exponent, suffix in _AMOUNT_SCALES:
            if value.copy_abs() >= 10**exponent:
                amount = _german(value.scaleb(-exponent), 2).rstrip("0").rstrip(",")
                return f"{amount} {suffix} {unit}"
        return f"{_report_number(value)} {unit}"


def _metric_view(name: str, metric: ReportMetric) -> dict[str, object]:
    """Serialize a metric with its exact decimal value and German display text."""
    period = (
        None
        if metric.period is None
        else {
            "label": metric.period.label,
            "start": None if metric.period.start is None else metric.period.start.isoformat(),
            "end": metric.period.end.isoformat(),
        }
    )
    return {
        "label": _METRIC_LABELS[name],
        "display_value": _report_value_label(metric.value, metric.unit),
        "value": None if metric.value is None else _format_decimal(metric.value),
        "unit": metric.unit,
        "period": period,
        "provenance": metric.provenance,
        "as_of": _format_temporal(metric.as_of),
        "source_ids": list(metric.source_ids),
        "reason": metric.reason,
    }


def _scenarios_view(scenarios: ReportScenarios) -> dict[str, object]:
    """Serialize available or unavailable DCF scenarios with exact decimal strings."""
    if isinstance(scenarios, AvailableScenarios):
        return {
            "status": "available",
            "origin": scenarios.origin,
            "as_of": _format_temporal(scenarios.as_of),
            "results": {
                scenario.value: {
                    "label": SCENARIO_LABELS[scenario],
                    "display_value": _report_value_label(result.value_per_share, result.unit),
                    "value_per_share": _format_decimal(result.value_per_share),
                    "unit": result.unit,
                    "source_ids": list(result.source_ids),
                }
                for scenario, result in scenarios.by_scenario().items()
            },
            "note": scenarios.note,
        }
    return {
        "status": "unavailable",
        "origin": scenarios.origin,
        "reason": scenarios.reason,
        "source_ids": list(scenarios.source_ids),
        "as_of": None if scenarios.as_of is None else _format_temporal(scenarios.as_of),
    }


def _watchlist_effect(
    report_store: AnalysisReportRepository,
    report: AnalysisReport,
    payload_sha256: str,
) -> dict[str, object]:
    """Describe the intended durable effect without modifying the report store."""
    key = report_store.lookup_report_key(ReportOrigin.CLAUDE_IMPORT, report.run_id)
    if key.deleted:
        return {
            "action": "deleted_replay",
            "creates_report": False,
            "creates_intent": False,
            "creates_replica_op": False,
            "identity_status": None,
            "existing_report_id": None,
            "note": str(ReportStoreError("deleted_replay")),
        }
    existing = key.report
    if existing is None:
        return {
            "action": "enqueue_membership_intent",
            "creates_report": True,
            "creates_intent": True,
            "creates_replica_op": True,
            "identity_status": IdentityStatus.PROVISIONAL.value,
            "existing_report_id": None,
            "note": _WATCHLIST_NEW_NOTE,
        }
    if hmac.compare_digest(existing.payload_sha256, payload_sha256):
        return {
            "action": "unchanged_replay",
            "creates_report": False,
            "creates_intent": False,
            "creates_replica_op": False,
            "identity_status": existing.identity.status.value,
            "existing_report_id": existing.report_id,
            "note": _WATCHLIST_REPLAY_NOTE,
        }
    return {
        "action": "conflict",
        "creates_report": False,
        "creates_intent": False,
        "creates_replica_op": False,
        "identity_status": existing.identity.status.value,
        "existing_report_id": existing.report_id,
        "note": _WATCHLIST_CONFLICT_NOTE,
    }


def _store_error_response(exc: ReportStoreError) -> Response:
    """Map a ``ReportStoreError`` to a safe HTTP status code and German message."""
    if exc.code in _CONFLICT_STORE_CODES:
        return _safe_json_response({"detail": str(exc)}, status_code=409)
    if exc.code in _RETRYABLE_STORE_CODES:
        return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)
    if exc.code in ("invalid_input", "data"):
        return _safe_json_response({"detail": str(exc)}, status_code=422)
    return _safe_json_response({"detail": _INTERNAL_STORE_MESSAGE}, status_code=500)


def _build_preview_payload(
    report: AnalysisReport,
    *,
    token: str,
    expires_at: datetime,
    payload_sha256: str,
    watchlist_effect: Mapping[str, object],
) -> dict[str, object]:
    """Assemble the human-review preview response for a validated report."""
    return {
        "preview_token": token,
        "expires_at": expires_at.isoformat(),
        "payload_sha256": payload_sha256,
        "origin": ReportOrigin.CLAUDE_IMPORT.value,
        "origin_label": _ORIGIN_LABEL,
        "run_id": report.run_id,
        "completed_at": _format_temporal(report.completed_at),
        "as_of": _format_temporal(report.as_of),
        "name": report.listing.name,
        "listing": {
            "name": report.listing.name,
            "symbol": report.listing.symbol,
            "venue": report.listing.venue,
            "currency": report.listing.currency,
            "isin": report.listing.isin,
            "share_form": None if report.listing.share_form is None else report.listing.share_form.value,
            "identity_status": IdentityStatus.PROVISIONAL.value,
        },
        "summary": [_statement_view(item) for item in report.summary],
        "opportunities": [_statement_view(item) for item in report.opportunities],
        "risks": [_statement_view(item) for item in report.risks],
        "metrics": {
            name: _metric_view(name, metric) for name, metric in report.metrics.by_name().items()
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
        "scenarios": _scenarios_view(report.scenarios),
        "dcf_origin": report.scenarios.origin,
        "watchlist_effect": dict(watchlist_effect),
        "note": _PREVIEW_NOTE,
    }


def _parse_confirm_envelope(raw_bytes: bytes) -> tuple[str, AnalysisReport]:
    """Strictly parse and revalidate the confirmation envelope and nested report."""
    text = _decode_utf8(raw_bytes)
    try:
        raw = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
            parse_float=_parse_decimal,
        )
    except ReportValidationError:
        raise
    except (ValueError, RecursionError):
        raise _field_error("invalid_json", "", _VALIDATION_MESSAGES["invalid_json"]) from None

    if not isinstance(raw, dict):
        raise _field_error("invalid_type", "", _VALIDATION_MESSAGES["invalid_type"])
    unexpected = sorted(set(raw) - _CONFIRM_KEYS)
    if unexpected:
        raise _field_error("unexpected_field", "", _VALIDATION_MESSAGES["unexpected_field"])
    missing = sorted(_CONFIRM_KEYS - set(raw))
    if missing:
        raise _field_error("missing_field", missing[0], _VALIDATION_MESSAGES["missing_field"])

    confirmed = raw["confirmed"]
    if type(confirmed) is not bool or confirmed is not True:
        raise _field_error("confirmation_required", "confirmed", _CONFIRMATION_REQUIRED_MESSAGE)

    token = raw["preview_token"]
    if type(token) is not str or not _TOKEN_RE.fullmatch(token):
        raise _field_error("invalid_preview_token", "preview_token", _PREVIEW_TOKEN_INVALID_MESSAGE)

    report = decode_report_object(raw["report"])
    return token, report


def install_report_import_routes(
    app: FastAPI,
    *,
    report_access: ReportAccess,
    report_store: AnalysisReportRepository | None,
    clock: Callable[[], datetime] = _utc_now,
    previews: ImportPreviewStore | None = None,
) -> ImportPreviewStore:
    """Register protected Claude-import preview and confirm routes on ``app``.

    :param app: FastAPI application with ``ReportAccess`` already installed.
    :param report_access: Active report access coordinator enforcing private peer,
        trusted Host, owner session, Origin/CSRF and writer switch.
    :param report_store: Private report repository; when ``None``, both routes fail
        closed with ``503``.
    :param clock: Reference UTC clock for preview expiry and server archival timestamps.
    :param previews: Optional preview store override for offline unit tests.
    :return: The active :class:`ImportPreviewStore` instance.
    """
    preview_store = previews if previews is not None else ImportPreviewStore(clock=clock)

    @app.post(IMPORT_PREVIEW_PATH)
    async def import_preview(request: Request) -> Response:
        """Validate a v1 Claude export and return a non-mutating preview bound for 10 minutes."""
        owner = report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_REPORT_BYTES)
            text = _decode_utf8(raw_bytes)
            report = decode_report(text)
            _, payload_sha256 = _payload_sha256(report)
            effect = _watchlist_effect(report_store, report, payload_sha256)
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportValidationError as exc:
            return _validation_error_response(exc)
        except ReportStoreError as exc:
            return _store_error_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)
        token, expires_at = preview_store.create(
            owner_ref=owner.owner_ref,
            payload_sha256=payload_sha256,
        )
        return _safe_json_response(
            _build_preview_payload(
                report,
                token=token,
                expires_at=expires_at,
                payload_sha256=payload_sha256,
                watchlist_effect=effect,
            ),
            status_code=200,
        )

    @app.post(IMPORT_CONFIRM_PATH)
    async def import_confirm(request: Request) -> Response:
        """Revalidate and commit an exact owner-confirmed preview as ``claude_import``."""
        owner = report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_REPORT_BYTES)
            token, report = _parse_confirm_envelope(raw_bytes)
            _, payload_sha256 = _payload_sha256(report)
            preview_store.verify(
                token,
                owner_ref=owner.owner_ref,
                payload_sha256=payload_sha256,
            )
            ingested = bind_report(
                report,
                origin=ReportOrigin.CLAUDE_IMPORT,
                archived_at=clock().astimezone(UTC),
            )
            saved = report_store.save_report(
                ingested,
                original_source=ReportOrigin.CLAUDE_IMPORT.value,
                verified_identity=None,
            )
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportValidationError as exc:
            return _validation_error_response(exc)
        except ReportStoreError as exc:
            return _store_error_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)
        return _safe_json_response(
            {
                "report_id": saved.report.report_id,
                "origin": saved.report.ingested.origin.value,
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
            },
            status_code=200,
        )

    return preview_store


__all__ = [
    "IMPORT_PREVIEW_PATH",
    "IMPORT_CONFIRM_PATH",
    "MAX_PREVIEWS",
    "PREVIEW_TTL",
    "ImportPreviewStore",
    "install_report_import_routes",
]
