"""Protected report history, detail, deletion and watchlist recovery routes (#547).

Installs read endpoints for private app devices (``GET /api/reports`` and
``GET /api/reports/{report_id}``) and owner-only guarded endpoints for
deletion, conflict resolution, safe retry and removal decisions after a
confirmed Watchlist removal:

- ``GET /api/reports`` (private reader, paged, filterable, newest first)
- ``GET /api/reports/removal-decisions`` (owner only)
- ``POST /api/reports/removal-decisions/{question_id}`` (owner + writer only)
- ``GET /api/reports/{report_id}`` (private reader)
- ``GET /api/reports/{report_id}/pdf`` (private reader, on-demand A4 PDF)
- ``POST /api/reports/{report_id}/delete`` (owner + writer only)
- ``POST /api/reports/{report_id}/retry`` (owner + writer only)
- ``POST /api/reports/{report_id}/resolve`` (owner + writer only)

All handlers run authorization checks before parsing query parameters, reading
request bodies or touching storage. Responses are HTML/JS-escaped JSON with
``Cache-Control: private, no-store`` headers. No ``GET`` performs a write, no
action calls Claude, and no request ever sets ``geprueft`` or writes arbitrary
Sheet cells.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import Response

from portfolio_dashboard.analysis_report import (
    ReportOrigin,
    _format_decimal,
    _format_temporal,
    _reject_constant,
    _unique_object_pairs,
)
from portfolio_dashboard.analysis_report_store import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ConfirmedMembership,
    DcfRevision,
    HistoryCursor,
    HistoryEntry,
    IdentityStatus,
    MembershipState,
    RemovalDecisionKind,
    RemovalQuestion,
    RemovalQuestionStatus,
    ReplicaOp,
    ReplicaOpStatus,
    ReplicaOpType,
    ReportIdentity,
    ReportStoreError,
    SqliteAnalysisReportStore,
    StoredReport,
    VerifiedIdentity,
    WatchlistIntent,
    WatchlistIntentStatus,
    WatchlistRecoveryAction,
    WatchlistSyncPhase,
    WatchlistSyncState,
)
from portfolio_dashboard.report_pdf import (
    ReportPdfError,
    render_report_pdf,
    safe_pdf_filename,
)
from portfolio_dashboard.sheet_tables import InstrumentRecord, InstrumentType
from portfolio_dashboard.watchlist_identity import (
    WatchlistCandidate,
    _check_instrument_compatibility,
    _norm_upper,
    _normalize_candidate,
)
from portfolio_dashboard.watchlist_sync import stable_identity_key
from portfolio_dashboard.watchlist_writer import _MESSAGES as _WRITER_MESSAGES
from portfolio_dashboard.web.report_access import (
    _SECURITY_HEADERS,
    ReportAccess,
    _utc_now,
)
from portfolio_dashboard.web.report_import import (
    _decode_utf8,
    _ImportHttpError,
    _metric_view,
    _read_bounded_body,
    _safe_json_response,
    _scenarios_view,
    _statement_view,
    _store_error_response,
)

REPORTS_LIST_PATH = "/api/reports"
REPORTS_REMOVAL_DECISIONS_PATH = "/api/reports/removal-decisions"
REPORTS_REMOVAL_DECISION_PATH = "/api/reports/removal-decisions/{question_id}"
REPORT_DETAIL_PATH = "/api/reports/{report_id}"
REPORT_PDF_PATH = "/api/reports/{report_id}/pdf"
REPORT_DELETE_PATH = "/api/reports/{report_id}/delete"
REPORT_RETRY_PATH = "/api/reports/{report_id}/retry"
REPORT_RESOLVE_PATH = "/api/reports/{report_id}/resolve"

logger = logging.getLogger(__name__)

MAX_ACTION_BYTES = 16 * 1024
_MAX_REVISION_DIGITS = 10
_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")
_SAFE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

_ALLOWED_LIST_PARAMS = frozenset({
    "limit", "cursor", "instrument_id", "symbol", "venue", "currency", "identity_status",
})
_ALLOWED_PDF_PARAMS = frozenset({"revision", "revision_id"})
_ALLOWED_REMOVAL_LIST_PARAMS = frozenset({"include_deferred"})
_DELETE_KEYS = frozenset({"expected_version", "confirmed"})
_RETRY_REQUIRED_KEYS = frozenset({"expected_version"})
_RETRY_ALLOWED_KEYS = frozenset({"expected_version", "expected_intent_status"})
_RESOLVE_DISMISS_KEYS = frozenset({"action", "expected_version", "confirmed"})
_RESOLVE_ASSOCIATE_KEYS = frozenset({"action", "expected_version", "instrument_id", "confirmed"})
_REMOVAL_BASE_KEYS = frozenset({"action", "membership_loss_key", "report_ids", "confirmed"})
_REMOVAL_ALLOWED_KEYS = frozenset({
    "action", "membership_loss_key", "report_ids", "versions", "confirmed",
})

_STORE_UNAVAILABLE_MESSAGE = "Berichtsspeicher ist derzeit nicht verfügbar."
_STORAGE_ERROR_MESSAGE = "Berichtsspeicher konnte derzeit nicht erreicht werden."
_REPORT_NOT_FOUND_MESSAGE = "Der angeforderte Bericht wurde nicht gefunden."
_REVISION_NOT_FOUND_MESSAGE = "Die angeforderte DCF-Revision wurde nicht gefunden."
_INVALID_REVISION_MESSAGE = "Ungültiger Revisionsparameter."
_PDF_RENDER_ERROR_MESSAGE = "PDF-Erstellung ist derzeit fehlgeschlagen."
_QUESTION_NOT_FOUND_MESSAGE = "Die angeforderte Entfernungsrückfrage wurde nicht gefunden."
_INTENT_NOT_FOUND_MESSAGE = "Für diesen Bericht liegt kein Watchlist-Auftrag vor."
_INVALID_JSON_MESSAGE = "Ungültiges JSON-Format."
_INVALID_QUERY_MESSAGE = "Ungültiger Filter- oder Seitenparameter."
_INVALID_CURSOR_MESSAGE = "Ungültiger Seiten-Cursor."
_CONFIRMATION_REQUIRED_MESSAGE = "Explizite Bestätigung (confirmed: true) ist erforderlich."
_STALE_VERSION_MESSAGE = "Der Bericht wurde zwischenzeitlich geändert. Bitte neu laden."
_STALE_INTENT_MESSAGE = "Der Status des Watchlist-Auftrags hat sich zwischenzeitlich geändert."
_CATALOG_UNAVAILABLE_MESSAGE = (
    "Für die Zuordnung ist kein aktueller Instrumentenkatalog verfügbar."
)
_INSTRUMENT_NOT_FOUND_MESSAGE = (
    "Das gewählte Instrument ist im aktuellen Katalog nicht eindeutig verfügbar."
)
_INSTRUMENT_NOT_VERIFIED_MESSAGE = (
    "Nur bereits geprüfte Instrumente dürfen zugeordnet werden; geprueft wird hier nie gesetzt."
)
_INSTRUMENT_AMBIGUOUS_MESSAGE = (
    "Das gewählte Instrument ist im aktuellen Katalog mehrdeutig."
)
_INSTRUMENT_ISIN_CONFLICT_MESSAGE = (
    "Die ISIN des gewählten Instruments weicht vom Bericht ab."
)
_INSTRUMENT_ALREADY_VERIFIED_MESSAGE = (
    "Der Bericht ist bereits mit einem anderen geprüften Instrument verknüpft."
)
_RETRY_NOTE = "Watchlist-Übertragung wurde ohne erneute KI-Einschätzung erneut vorgemerkt."
_DISMISS_INTENT_NOTE = "Offene Watchlist-Aktion verworfen; der Bericht bleibt erhalten."
_DISMISS_QUESTION_NOTE = "Entfernungsrückfrage zurückgestellt; keine Berichte wurden gelöscht."
_KEEP_QUESTION_NOTE = "Alle betroffenen Berichte bleiben erhalten; die Rückfrage ist erledigt."
_DELETE_REPORT_NOTE = (
    "Bericht lokal gelöscht; R2-Löschung ist ausstehend. Watchlist-Zeilen werden nicht entfernt."
)
_ASSOCIATE_NOTE = (
    "Geprüftes Instrument zugeordnet und sichere Watchlist-Übertragung erneut vorgemerkt."
)

_ORIGIN_LABELS: dict[ReportOrigin, str] = {
    ReportOrigin.WEB_ASSESSMENT: "Web-Einschätzung",
    ReportOrigin.CLAUDE_IMPORT: "Claude-Import (extern)",
}
_REPLICA_LABELS: dict[ReplicaOpStatus, str] = {
    ReplicaOpStatus.PENDING: "R2-Abgleich ausstehend",
    ReplicaOpStatus.CLAIMED: "R2-Abgleich läuft",
    ReplicaOpStatus.RETRYABLE: "R2-Abgleich wartet auf Neuversuch",
    ReplicaOpStatus.ACKED: "R2-Abgleich bestätigt",
    ReplicaOpStatus.FAILED: "R2-Abgleich fehlgeschlagen",
    ReplicaOpStatus.SUPERSEDED: "Durch neuere Version ersetzt",
}
_REPLICA_DELETE_LABELS: dict[ReplicaOpStatus, str] = {
    ReplicaOpStatus.PENDING: "R2-Löschung ausstehend",
    ReplicaOpStatus.CLAIMED: "R2-Löschung läuft",
    ReplicaOpStatus.RETRYABLE: "R2-Löschung wartet auf Neuversuch",
    ReplicaOpStatus.ACKED: "R2-Löschung bestätigt",
    ReplicaOpStatus.FAILED: "R2-Löschung fehlgeschlagen",
    ReplicaOpStatus.SUPERSEDED: "Durch neuere Version ersetzt",
}
_WATCHLIST_LABELS: dict[WatchlistIntentStatus, str] = {
    WatchlistIntentStatus.PENDING: "Watchlist-Übertragung ausstehend",
    WatchlistIntentStatus.CLAIMED: "Watchlist-Übertragung läuft",
    WatchlistIntentStatus.RETRYABLE: "Watchlist-Übertragung wartet auf Neuversuch",
    WatchlistIntentStatus.DONE: "Watchlist-Übertragung abgeschlossen",
    WatchlistIntentStatus.FAILED: "Watchlist-Übertragung pausiert",
    WatchlistIntentStatus.CANCELLED: "Watchlist-Aktion verworfen",
}
_REASON_MESSAGES: dict[str, str] = {
    **_WRITER_MESSAGES,
    "incomplete_listing_tuple": (
        "Listing-Angaben (Symbol, Handelsplatz, Währung) sind unvollständig."
    ),
    "reconcile_unsupported": (
        "Ein früherer Schreibversuch kann hier nicht automatisch abgeglichen werden."
    ),
    "sibling_write_uncertain": (
        "Ein anderer offener Schreibversuch für dasselbe Listing ist noch ungeklärt."
    ),
    "lock_busy": "Die Watchlist-Synchronisation ist derzeit belegt.",
    "lock_error": "Die Watchlist-Synchronisation konnte keine Sperre setzen.",
    "missing_grant": "Schreibfreigabe fehlt.",
    "invalid_clock": "Ungültiger Zeitstempel für die Watchlist-Synchronisation.",
    "manual_retry": "Manueller Neuversuch ohne erneute KI-Einschätzung vorgemerkt.",
    "owner_resolved": "Vom Besitzer geprüftes Instrument zugeordnet und erneut vorgemerkt.",
    "cancelled_by_owner": "Offene Watchlist-Aktion wurde vom Besitzer verworfen.",
    "report_deleted": "Zugehöriger Bericht wurde gelöscht.",
    "lease_exhausted": "Wiederholte Verarbeitung ohne Abschluss; bitte prüfen.",
    "transient_error": "Vorübergehender Fehler; Neuversuch möglich.",
    "equity_form_conflict": "Die Wertpapierform (Aktie/ADR) weicht vom Instrument ab.",
    "share_class_conflict": "Die Anteilsklasse weicht vom Instrument ab.",
    "missing_instrument_equity_form": "Im Instrumentenkatalog fehlt die Wertpapierform.",
    "missing_instrument_share_class": "Im Instrumentenkatalog fehlt die Anteilsklasse.",
    "incompatible_share_metadata": "Die Wertpapier-Metadaten sind nicht kompatibel.",
    "instrument_type_conflict": "Der Wertpapiertyp ist nicht kompatibel.",
    "unsupported_security_type": "Der Wertpapiertyp wird nicht unterstützt.",
    "instrument_missing_listing": "Im Instrumentenkatalog fehlen Listing-Angaben.",
    "incomplete_instrument_listing": "Im Instrumentenkatalog sind Listing-Angaben unvollständig.",
    "listing_symbol_conflict": "Das Symbol weicht vom gewählten Instrument ab.",
    "listing_venue_conflict": "Der Handelsplatz weicht vom gewählten Instrument ab.",
    "listing_currency_conflict": "Die Währung weicht vom gewählten Instrument ab.",
}
_REPLICA_REASON_MESSAGES: dict[str, str] = {
    "lease_exhausted": "R2-Verarbeitung wurde zu oft unterbrochen; erneuter Versuch nötig.",
    "transient_error": "Vorübergehender R2-Fehler; automatischer Neuversuch ausstehend.",
    "incomplete_read": "Unvollständige R2-Antwort; Abgleich wird wiederholt.",
    "timeout": "R2-Anfrage hat das Zeitlimit überschritten.",
}
_MEMBERSHIP_BLOCK_MESSAGES: dict[str, str] = {
    "present": "Löschen blockiert: Die Zeile ist wieder in der Watchlist vorhanden.",
    "ambiguous": "Löschen blockiert: Die Watchlist-Zugehörigkeit ist mehrdeutig.",
    "stale": "Löschen blockiert: Der letzte Watchlist-Abgleich ist veraltet.",
    "unavailable": "Löschen blockiert: Die aktuelle Watchlist-Zugehörigkeit konnte nicht geprüft werden.",
    "unknown": "Löschen blockiert: Es liegt keine bestätigte Watchlist-Entfernung vor.",
}
_CONFLICT_STORE_CODES = frozenset({
    "conflict",
    "deleted_replay",
    "transition",
    "dispatched",
    "stale_version",
    "question_not_pending",
    "question_mismatch",
    "membership_not_absent",
    "membership_ambiguous",
})
_RETRYABLE_STORE_CODES = frozenset({"busy", "path", "permissions"})


@dataclass(frozen=True, slots=True)
class MembershipRecheckResult:
    """Result of a read-only second check of current Watchlist membership."""

    state: Literal["absent", "present", "ambiguous", "stale", "unavailable"]
    observed_at: datetime | None = None
    reason: str | None = None


def _safe_text(value: str, *, max_len: int) -> str | None:
    """Validate a trimmed single-line query/body string without control characters."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or _SAFE_CONTROL_RE.search(cleaned):
        return None
    return cleaned


def _encode_cursor(cursor: HistoryCursor) -> str:
    """Encode a :class:`HistoryCursor` as an opaque URL-safe base64 string."""
    raw = json.dumps(
        [cursor.completed_epoch_us, cursor.archived_epoch_us, cursor.report_id],
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> HistoryCursor:
    """Strictly decode an opaque cursor token back into a :class:`HistoryCursor`."""
    if not _CURSOR_RE.fullmatch(token):
        raise _ImportHttpError(422, {"detail": _INVALID_CURSOR_MESSAGE})
    padded = token + "=" * ((4 - len(token) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise _ImportHttpError(422, {"detail": _INVALID_CURSOR_MESSAGE}) from None
    if not isinstance(data, list) or len(data) != 3:
        raise _ImportHttpError(422, {"detail": _INVALID_CURSOR_MESSAGE})
    completed_us, archived_us, report_id = data
    if (
        type(completed_us) is not int
        or type(archived_us) is not int
        or type(report_id) is not str
    ):
        raise _ImportHttpError(422, {"detail": _INVALID_CURSOR_MESSAGE})
    try:
        return HistoryCursor(
            completed_epoch_us=completed_us,
            archived_epoch_us=archived_us,
            report_id=report_id,
        )
    except ReportStoreError:
        raise _ImportHttpError(422, {"detail": _INVALID_CURSOR_MESSAGE}) from None


def _parse_single_query_params(
    request: Request,
    allowed: frozenset[str],
) -> dict[str, str]:
    """Reject unknown or repeated query parameters cleanly."""
    seen: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed or key in seen:
            raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE})
        seen[key] = value
    return seen


def _parse_strict_json_object(raw_bytes: bytes) -> dict[str, object]:
    """Parse strict UTF-8 JSON object without duplicate keys or non-finite numbers."""
    text = _decode_utf8(raw_bytes)
    try:
        data = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
        )
    except Exception:
        raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE}) from None
    if not isinstance(data, dict):
        raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
    return data


def _require_positive_int(data: Mapping[str, object], key: str) -> int:
    """Require an exact non-boolean positive integer field."""
    value = data.get(key)
    if type(value) is not int or value < 1:
        raise _ImportHttpError(422, {"detail": f"Feld '{key}' muss eine positive Ganzzahl sein."})
    return value


def _require_confirmed(data: Mapping[str, object]) -> None:
    """Require explicit ``confirmed: true`` on destructive or resolving actions."""
    if type(data.get("confirmed")) is not bool or data.get("confirmed") is not True:
        raise _ImportHttpError(422, {"detail": _CONFIRMATION_REQUIRED_MESSAGE})


def _reason_text(code: str | None) -> str | None:
    """Map a fixed error/reason code to a safe German explanation."""
    if code is None:
        return None
    return _REASON_MESSAGES.get(code, "Aktion pausiert; bitte Details prüfen.")


def _replica_reason_text(code: str | None) -> str | None:
    """Map a fixed R2 replication error code to a safe German explanation."""
    if code is None:
        return None
    return _REPLICA_REASON_MESSAGES.get(code, "R2-Abgleich pausiert; erneuter Versuch steht aus.")


def _store_error_to_response(exc: ReportStoreError) -> Response:
    """Map store errors to safe HTTP status codes and German messages."""
    if exc.code == "not_found":
        return _safe_json_response({"detail": str(exc)}, status_code=404)
    if exc.code in _CONFLICT_STORE_CODES:
        return _safe_json_response({"detail": str(exc)}, status_code=409)
    if exc.code in _RETRYABLE_STORE_CODES:
        return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)
    return _store_error_response(exc)


def _identity_view(identity: ReportIdentity) -> dict[str, object]:
    """Serialize separated report identity metadata without leaking internal paths."""
    return {
        "symbol": identity.symbol,
        "venue": identity.venue,
        "currency": identity.currency,
        "isin": identity.isin,
        "share_form": identity.share_form,
        "status": identity.status.value,
        "original_source": identity.original_source,
        "verified_instrument_id": identity.verified_instrument_id,
        "verified_source": identity.verified_source,
        "verified_at": None if identity.verified_at is None else identity.verified_at.isoformat(),
    }


def _membership_index(
    memberships: Sequence[ConfirmedMembership],
) -> tuple[dict[str, ConfirmedMembership], set[str], set[str]]:
    """Index confirmed memberships and record ISINs/symbols with a ``PRESENT`` row."""
    by_key: dict[str, ConfirmedMembership] = {}
    present_isins: set[str] = set()
    present_symbols: set[str] = set()
    for member in memberships:
        by_key[member.identity_key] = member
        if member.state is MembershipState.PRESENT:
            if member.isin is not None:
                present_isins.add(member.isin)
            if member.symbol is not None:
                present_symbols.add(member.symbol)
    return by_key, present_isins, present_symbols


def _identity_membership_state(
    identity: ReportIdentity,
    members_by_key: Mapping[str, ConfirmedMembership],
) -> str:
    """Return ``present``, ``absent`` or ``unknown`` for a report's stable identity."""
    ident = stable_identity_key(
        identity.isin, identity.symbol, identity.venue, identity.currency,
    )
    if ident is None:
        return "unknown"
    member = members_by_key.get(ident[1])
    if member is None:
        return "unknown"
    return member.state.value


def _is_member_ambiguous(
    member: ConfirmedMembership,
    memberships: Sequence[ConfirmedMembership],
) -> bool:
    """Return True when another ``PRESENT`` confirmed membership shares ISIN or symbol."""
    for other in memberships:
        if other.identity_key == member.identity_key or other.state is not MembershipState.PRESENT:
            continue
        if member.isin is not None and other.isin == member.isin:
            return True
        if member.symbol is not None and other.symbol == member.symbol:
            return True
    return False


def _replica_summary_view(status: ReplicaOpStatus | None) -> dict[str, object]:
    """Serialize compact replica status for list rows."""
    if status is None:
        return {
            "status": "none",
            "label": "Kein R2-Eintrag vorgemerkt",
            "pending": False,
        }
    return {
        "status": status.value,
        "label": _REPLICA_LABELS[status],
        "pending": status in (
            ReplicaOpStatus.PENDING,
            ReplicaOpStatus.CLAIMED,
            ReplicaOpStatus.RETRYABLE,
        ),
    }


def _replica_detail_view(op: ReplicaOp | None) -> dict[str, object]:
    """Serialize the latest R2 replication operation independently from local save and Sheet."""
    if op is None:
        return {
            "op_id": None,
            "op_type": None,
            "generation": None,
            "status": "none",
            "label": "Kein R2-Eintrag vorgemerkt",
            "pending": False,
            "attempts": 0,
            "max_attempts": 0,
            "next_attempt_at": None,
            "last_error_code": None,
            "reason": None,
            "finished_at": None,
        }
    labels = _REPLICA_DELETE_LABELS if op.op_type is ReplicaOpType.DELETE else _REPLICA_LABELS
    pending = op.status in (
        ReplicaOpStatus.PENDING,
        ReplicaOpStatus.CLAIMED,
        ReplicaOpStatus.RETRYABLE,
    )
    return {
        "op_id": op.op_id,
        "op_type": op.op_type.value,
        "generation": op.generation,
        "status": op.status.value,
        "label": labels[op.status],
        "pending": pending,
        "attempts": op.attempts,
        "max_attempts": op.max_attempts,
        "next_attempt_at": op.next_attempt_at.isoformat() if pending else None,
        "last_error_code": op.last_error_code,
        "reason": _replica_reason_text(op.last_error_code),
        "finished_at": None if op.finished_at is None else op.finished_at.isoformat(),
    }


def _watchlist_summary_view(status: WatchlistIntentStatus | None) -> dict[str, object]:
    """Serialize compact watchlist intent status for list rows."""
    if status is None:
        return {
            "status": "none",
            "label": "Kein Watchlist-Auftrag",
            "pending": False,
        }
    return {
        "status": status.value,
        "label": _WATCHLIST_LABELS[status],
        "pending": status in (
            WatchlistIntentStatus.PENDING,
            WatchlistIntentStatus.CLAIMED,
            WatchlistIntentStatus.RETRYABLE,
        ),
    }


def _compatible_instruments_for(
    stored: StoredReport,
    instrument_provider: Callable[[], Sequence[InstrumentRecord]] | None,
) -> tuple[list[dict[str, object]], list[InstrumentRecord]]:
    """Return validated, already-verified compatible instruments for explicit owner review."""
    if instrument_provider is None:
        return [], []
    try:
        records = tuple(instrument_provider())
    except OSError:
        return [], []
    listing = stored.ingested.report.listing
    candidate = WatchlistCandidate.from_report_listing(listing)
    normalized, error = _normalize_candidate(candidate)
    if error is not None or normalized is None:
        return [], []

    isin_counts: dict[str, int] = {}
    listing_counts: dict[tuple[str, str, str], int] = {}
    for rec in records:
        norm_isin = _norm_upper(rec.isin)
        if norm_isin is not None:
            isin_counts[norm_isin] = isin_counts.get(norm_isin, 0) + 1
        if rec.verified_on is not None:
            sym = _norm_upper(rec.yahoo_symbol)
            ven = _norm_upper(rec.yahoo_venue)
            cur = _norm_upper(rec.currency)
            if sym is not None and ven is not None and cur is not None:
                key = (sym, ven, cur)
                listing_counts[key] = listing_counts.get(key, 0) + 1

    options: list[dict[str, object]] = []
    matched: list[InstrumentRecord] = []
    for rec in records:
        if rec.verified_on is None:
            continue
        norm_isin = _norm_upper(rec.isin)
        if norm_isin is None or isin_counts.get(norm_isin, 0) != 1:
            continue
        if normalized.isin is not None and normalized.isin != norm_isin:
            continue
        if _check_instrument_compatibility(normalized, rec) is not None:
            continue
        sym = _norm_upper(rec.yahoo_symbol)
        ven = _norm_upper(rec.yahoo_venue)
        cur = _norm_upper(rec.currency)
        if sym is None or ven is None or cur is None or listing_counts.get((sym, ven, cur), 0) != 1:
            continue
        matched.append(rec)
        options.append({
            "instrument_id": norm_isin,
            "name": rec.name,
            "symbol": rec.yahoo_symbol,
            "venue": rec.yahoo_venue,
            "currency": rec.currency,
            "isin": norm_isin,
            "share_form": None if rec.equity_form is None else rec.equity_form.value,
            "instrument_type": rec.instrument_type.value,
            "verified_on": rec.verified_on.isoformat(),
        })
    return options, matched


def _validate_selected_instrument(
    stored: StoredReport,
    instrument_id: str,
    records: Sequence[InstrumentRecord],
) -> tuple[InstrumentRecord, str]:
    """Re-verify that an explicitly chosen instrument is verified, unique and compatible."""
    norm_id = _norm_upper(instrument_id)
    if norm_id is None:
        raise _ImportHttpError(422, {"detail": "Ungültige Instrumenten-ID."})
    matches = [rec for rec in records if _norm_upper(rec.isin) == norm_id]
    if not matches:
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_NOT_FOUND_MESSAGE})
    if len(matches) != 1:
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_AMBIGUOUS_MESSAGE})
    record = matches[0]
    if record.verified_on is None:
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_NOT_VERIFIED_MESSAGE})
    if stored.identity.isin is not None and _norm_upper(stored.identity.isin) != norm_id:
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_ISIN_CONFLICT_MESSAGE})
    if (
        stored.identity.status is IdentityStatus.VERIFIED
        and stored.identity.verified_instrument_id is not None
        and _norm_upper(stored.identity.verified_instrument_id) != norm_id
    ):
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_ALREADY_VERIFIED_MESSAGE})

    listing = stored.ingested.report.listing
    candidate = WatchlistCandidate.from_report_listing(listing)
    normalized, error = _normalize_candidate(candidate)
    if error is not None or normalized is None:
        raise _ImportHttpError(409, {"detail": _reason_text(error) or "Ungültiges Listing."})
    compat_error = _check_instrument_compatibility(normalized, record)
    if compat_error is not None:
        raise _ImportHttpError(
            409,
            {"detail": _reason_text(compat_error) or "Instrument ist nicht kompatibel."},
        )
    # Guard against a second verified record sharing the same exact listing tuple.
    same_listing = [
        rec for rec in records
        if rec.verified_on is not None
        and _norm_upper(rec.isin) != norm_id
        and _norm_upper(rec.yahoo_symbol) == normalized.symbol
        and _norm_upper(rec.yahoo_venue) == normalized.venue
        and _norm_upper(rec.currency) == normalized.currency
    ]
    if same_listing:
        raise _ImportHttpError(409, {"detail": _INSTRUMENT_AMBIGUOUS_MESSAGE})
    if record.instrument_type is InstrumentType.DERIVATIVE:
        raise _ImportHttpError(409, {"detail": _reason_text("unsupported_security_type")})
    return record, norm_id


def _watchlist_detail_view(
    stored: StoredReport,
    intent: WatchlistIntent | None,
    sync_state: WatchlistSyncState | None,
    membership_state: str,
    instrument_provider: Callable[[], Sequence[InstrumentRecord]] | None,
) -> dict[str, object]:
    """Serialize independent Sheet/watchlist status, conflict reasons and resolution options."""
    if intent is None:
        return {
            "intent_id": None,
            "status": "none",
            "phase": "none",
            "label": "Kein Watchlist-Auftrag",
            "attempts": 0,
            "total_attempts": 0,
            "max_attempts": 0,
            "next_attempt_at": None,
            "last_attempt_at": None,
            "finished_at": None,
            "last_outcome": None,
            "last_error_code": None,
            "reason": None,
            "recovery_action": WatchlistRecoveryAction.NONE.value,
            "dispatched": False,
            "membership_state": membership_state,
            "can_retry": False,
            "can_resolve": False,
            "can_dismiss": False,
            "resolution_options": [],
        }

    dispatched = sync_state is not None and sync_state.dispatched_at is not None
    error_code = (
        sync_state.last_error_code
        if sync_state is not None and sync_state.last_error_code is not None
        else intent.last_error_code
    )
    phase = (
        sync_state.phase.value
        if sync_state is not None
        else (
            WatchlistSyncPhase.DONE.value
            if intent.status is WatchlistIntentStatus.DONE
            else WatchlistSyncPhase.CANCELLED.value
            if intent.status is WatchlistIntentStatus.CANCELLED
            else WatchlistSyncPhase.PAUSED.value
            if intent.status is WatchlistIntentStatus.FAILED
            else WatchlistSyncPhase.QUEUED.value
        )
    )
    recovery_action = (
        sync_state.recovery_action.value
        if sync_state is not None
        else (
            WatchlistRecoveryAction.WAIT_RETRY.value
            if intent.status is WatchlistIntentStatus.RETRYABLE
            else WatchlistRecoveryAction.EXPLICIT_RETRY.value
            if intent.status is WatchlistIntentStatus.FAILED
            else WatchlistRecoveryAction.NONE.value
        )
    )
    can_retry = intent.status in (WatchlistIntentStatus.FAILED, WatchlistIntentStatus.RETRYABLE)
    can_dismiss = (
        intent.status in (
            WatchlistIntentStatus.PENDING,
            WatchlistIntentStatus.RETRYABLE,
            WatchlistIntentStatus.FAILED,
        )
        and not dispatched
    )
    resolution_options: list[dict[str, object]] = []
    if can_retry:
        resolution_options.append({
            "action": "retry",
            "label": "Ohne erneute KI-Einschätzung erneut versuchen",
        })
    if can_dismiss:
        resolution_options.append({
            "action": "dismiss",
            "label": "Offene Watchlist-Aktion verwerfen (Bericht bleibt erhalten)",
        })
    can_resolve = can_dismiss and intent.status in (
        WatchlistIntentStatus.PENDING,
        WatchlistIntentStatus.RETRYABLE,
        WatchlistIntentStatus.FAILED,
    )
    if can_resolve:
        candidates, _ = _compatible_instruments_for(stored, instrument_provider)
        if candidates:
            resolution_options.append({
                "action": "associate_instrument",
                "label": "Kompatibles geprüftes Instrument zuordnen",
                "candidates": candidates,
            })

    return {
        "intent_id": intent.intent_id,
        "status": intent.status.value,
        "phase": phase,
        "label": _WATCHLIST_LABELS[intent.status],
        "attempts": intent.attempts,
        "total_attempts": intent.attempts if sync_state is None else sync_state.total_attempts,
        "max_attempts": intent.max_attempts,
        "next_attempt_at": (
            intent.next_attempt_at.isoformat()
            if intent.status in (WatchlistIntentStatus.PENDING, WatchlistIntentStatus.RETRYABLE)
            else None
        ),
        "last_attempt_at": (
            None
            if sync_state is None or sync_state.last_attempt_at is None
            else sync_state.last_attempt_at.isoformat()
        ),
        "finished_at": None if intent.finished_at is None else intent.finished_at.isoformat(),
        "last_outcome": None if sync_state is None else sync_state.last_outcome,
        "last_error_code": error_code,
        "reason": _reason_text(error_code),
        "recovery_action": recovery_action,
        "dispatched": dispatched,
        "membership_state": membership_state,
        "can_retry": can_retry,
        "can_resolve": can_resolve,
        "can_dismiss": can_dismiss,
        "resolution_options": resolution_options,
    }


def _history_entry_view(
    entry: HistoryEntry,
    members_by_key: Mapping[str, ConfirmedMembership],
) -> dict[str, object]:
    """Serialize one summary row for ``GET /api/reports`` without removal questions."""
    membership_state = _identity_membership_state(entry.identity, members_by_key)
    return {
        "report_id": entry.report_id,
        "version": entry.generation,
        "origin": entry.origin.value,
        "origin_label": _ORIGIN_LABELS[entry.origin],
        "run_id": entry.run_id,
        "completed_at": entry.completed_at.isoformat(),
        "as_of": _format_temporal(entry.as_of),
        "archived_at": entry.archived_at.isoformat(),
        "identity": _identity_view(entry.identity),
        "latest_dcf_revision": entry.latest_dcf_revision,
        "watchlist_linked": membership_state == MembershipState.PRESENT.value,
        "statuses": {
            "local": {"status": "saved", "label": "Lokal gespeichert"},
            "replica": _replica_summary_view(entry.replica_status),
            "watchlist": _watchlist_summary_view(entry.watchlist_status),
        },
    }


def _dcf_revision_view(revision: DcfRevision) -> dict[str, object]:
    """Serialize one append-only DCF revision."""
    scenarios = revision.scenarios
    if hasattr(scenarios, "by_scenario"):
        scenario_payload: dict[str, object] = {
            "status": "available",
            "origin": scenarios.origin,
            "as_of": _format_temporal(scenarios.as_of),
            "results": {
                case.value: {
                    "value_per_share": _format_decimal(result.value_per_share),
                    "unit": result.unit,
                    "source_ids": list(result.source_ids),
                }
                for case, result in scenarios.by_scenario().items()
            },
            "note": scenarios.note,
        }
    else:
        scenario_payload = {
            "status": "unavailable",
            "origin": scenarios.origin,
            "reason": scenarios.reason,
            "source_ids": list(scenarios.source_ids),
            "as_of": None if scenarios.as_of is None else _format_temporal(scenarios.as_of),
        }
    return {
        "revision_number": revision.revision_number,
        "revision_id": revision.revision_id,
        "version": revision.generation,
        "calculated_at": revision.calculated_at.isoformat(),
        "recorded_at": revision.recorded_at.isoformat(),
        "payload_sha256": revision.payload_sha256,
        "scenarios": scenario_payload,
    }


def _check_membership_for_delete(
    question: RemovalQuestion,
    memberships: Sequence[ConfirmedMembership],
    membership_checker: Callable[[str], MembershipRecheckResult] | None,
) -> tuple[bool, str | None, str, bool]:
    """Return ``(can_delete, blocked_reason, membership_state, ambiguous)``."""
    by_key = {m.identity_key: m for m in memberships}
    member = by_key.get(question.identity_key)
    if member is None:
        return False, _MEMBERSHIP_BLOCK_MESSAGES["unknown"], "unknown", False
    ambiguous = _is_member_ambiguous(member, memberships)
    if question.status is not RemovalQuestionStatus.PENDING:
        return False, _MEMBERSHIP_BLOCK_MESSAGES["present"], member.state.value, ambiguous
    if member.state is not MembershipState.ABSENT:
        return False, _MEMBERSHIP_BLOCK_MESSAGES["present"], member.state.value, ambiguous
    if ambiguous:
        return False, _MEMBERSHIP_BLOCK_MESSAGES["ambiguous"], member.state.value, True
    if membership_checker is not None:
        try:
            recheck = membership_checker(question.identity_key)
        except OSError:
            return False, _MEMBERSHIP_BLOCK_MESSAGES["unavailable"], "unavailable", False
        if recheck.state != "absent":
            default_msg = _MEMBERSHIP_BLOCK_MESSAGES.get(
                recheck.state, _MEMBERSHIP_BLOCK_MESSAGES["unavailable"],
            )
            return False, default_msg, recheck.state, recheck.state == "ambiguous"
    return True, None, member.state.value, False


def _removal_question_view(
    question: RemovalQuestion,
    *,
    report_store: SqliteAnalysisReportStore,
    memberships: Sequence[ConfirmedMembership],
    membership_checker: Callable[[str], MembershipRecheckResult] | None,
) -> dict[str, object]:
    """Serialize one owner-only pending removal question with exact bound report versions."""
    by_key = {m.identity_key: m for m in memberships}
    member = by_key.get(question.identity_key)
    can_delete, blocked_reason, membership_state, ambiguous = _check_membership_for_delete(
        question, memberships, membership_checker,
    )
    affected_reports: list[dict[str, object]] = []
    for report_id in question.affected_report_ids:
        stored = report_store.get_report(report_id)
        if stored is None:
            can_delete = False
            blocked_reason = blocked_reason or "Mindestens ein betroffener Bericht ist nicht mehr aktiv."
            continue
        affected_reports.append({
            "report_id": stored.report_id,
            "version": stored.generation,
            "name": stored.ingested.report.listing.name,
            "origin": stored.ingested.origin.value,
            "run_id": stored.ingested.report.run_id,
            "completed_at": _format_temporal(stored.ingested.report.completed_at),
            "symbol": stored.identity.symbol,
            "venue": stored.identity.venue,
            "currency": stored.identity.currency,
        })
    return {
        "question_id": question.question_id,
        "membership_loss_key": question.membership_loss_key,
        "identity_key": question.identity_key,
        "identity_kind": None if member is None else member.identity_kind,
        "isin": None if member is None else member.isin,
        "symbol": None if member is None else member.symbol,
        "venue": None if member is None else member.venue,
        "currency": None if member is None else member.currency,
        "status": question.status.value,
        "deferred": question.dismissed_at is not None,
        "dismissed_at": None if question.dismissed_at is None else question.dismissed_at.isoformat(),
        "detected_at": question.detected_at.isoformat(),
        "updated_at": question.updated_at.isoformat(),
        "membership_state": membership_state,
        "membership_ambiguous": ambiguous,
        "can_delete": can_delete and len(affected_reports) == len(question.affected_report_ids),
        "blocked_reason": blocked_reason,
        "affected_report_ids": list(question.affected_report_ids),
        "affected_reports": affected_reports,
    }


def _parse_report_id_or_404(report_id: str) -> str:
    """Validate opaque 32-hex report ID; invalid values yield 404 to hide structure."""
    if not _HEX32_RE.fullmatch(report_id):
        raise _ImportHttpError(404, {"detail": _REPORT_NOT_FOUND_MESSAGE})
    return report_id


def _build_report_detail_payload(
    stored: StoredReport,
    revisions: Sequence[DcfRevision],
    replica_ops: Sequence[ReplicaOp],
    intent: WatchlistIntent | None,
    sync_state: WatchlistSyncState | None,
    members_by_key: Mapping[str, ConfirmedMembership],
    instrument_provider: Callable[[], Sequence[InstrumentRecord]] | None,
) -> dict[str, object]:
    """Build the sanitized detail dictionary shared by JSON detail and PDF export."""
    report = stored.ingested.report
    latest_op = replica_ops[-1] if replica_ops else None
    membership_state = _identity_membership_state(stored.identity, members_by_key)
    return {
        "report_id": stored.report_id,
        "version": stored.generation,
        "origin": stored.ingested.origin.value,
        "origin_label": _ORIGIN_LABELS[stored.ingested.origin],
        "run_id": report.run_id,
        "payload_sha256": stored.payload_sha256,
        "timestamps": {
            "completed_at": _format_temporal(report.completed_at),
            "as_of": _format_temporal(report.as_of),
            "archived_at": stored.ingested.archived_at.isoformat(),
        },
        "listing": {
            "name": report.listing.name,
            "symbol": report.listing.symbol,
            "venue": report.listing.venue,
            "currency": report.listing.currency,
            "isin": report.listing.isin,
            "share_form": (
                None if report.listing.share_form is None else report.listing.share_form.value
            ),
        },
        "identity": _identity_view(stored.identity),
        "summary": [_statement_view(item) for item in report.summary],
        "opportunities": [_statement_view(item) for item in report.opportunities],
        "risks": [_statement_view(item) for item in report.risks],
        "metrics": {
            name: _metric_view(metric) for name, metric in report.metrics.by_name().items()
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
        "scenarios": _scenarios_view(report),
        "dcf_origin": report.scenarios.origin,
        "latest_dcf_revision": revisions[-1].revision_number if revisions else None,
        "dcf_revisions": [_dcf_revision_view(rev) for rev in revisions],
        "watchlist_linked": membership_state == MembershipState.PRESENT.value,
        "statuses": {
            "local": {
                "status": "saved",
                "label": "Lokal gespeichert",
                "version": stored.generation,
                "archived_at": stored.ingested.archived_at.isoformat(),
            },
            "replica": _replica_detail_view(latest_op),
            "watchlist": _watchlist_detail_view(
                stored, intent, sync_state, membership_state, instrument_provider,
            ),
        },
    }


def _select_pdf_revision(
    params: Mapping[str, str],
    revisions: Sequence[DcfRevision],
) -> DcfRevision | None:
    """Resolve the requested DCF revision without ever falling back to latest."""
    has_num = "revision" in params
    has_id = "revision_id" in params
    if has_num and has_id:
        raise _ImportHttpError(422, {"detail": _INVALID_REVISION_MESSAGE})
    if has_num:
        raw_num = params["revision"]
        if (
            not raw_num
            or len(raw_num) > _MAX_REVISION_DIGITS
            or not raw_num.isascii()
            or not raw_num.isdigit()
        ):
            raise _ImportHttpError(422, {"detail": _INVALID_REVISION_MESSAGE})
        rev_num = int(raw_num)
        if rev_num < 1:
            raise _ImportHttpError(422, {"detail": _INVALID_REVISION_MESSAGE})
        match = next((rev for rev in revisions if rev.revision_number == rev_num), None)
        if match is None:
            raise _ImportHttpError(404, {"detail": _REVISION_NOT_FOUND_MESSAGE})
        return match
    if has_id:
        raw_id = params["revision_id"]
        if not _HEX32_RE.fullmatch(raw_id):
            raise _ImportHttpError(404, {"detail": _REVISION_NOT_FOUND_MESSAGE})
        match = next((rev for rev in revisions if rev.revision_id == raw_id), None)
        if match is None:
            raise _ImportHttpError(404, {"detail": _REVISION_NOT_FOUND_MESSAGE})
        return match
    return revisions[-1] if revisions else None


def _parse_removal_ids_and_versions(
    data: Mapping[str, object],
    *,
    require_versions: bool,
) -> tuple[str, list[str], dict[str, int] | None]:
    """Validate ``membership_loss_key``, ``report_ids`` and optional ``versions`` mapping."""
    loss_key_raw = data.get("membership_loss_key")
    loss_key = _safe_text(loss_key_raw, max_len=256) if isinstance(loss_key_raw, str) else None
    if loss_key is None:
        raise _ImportHttpError(422, {"detail": "Ungültiger membership_loss_key."})
    raw_ids = data.get("report_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise _ImportHttpError(422, {"detail": "report_ids muss eine nicht-leere Liste sein."})
    report_ids: list[str] = []
    for item in raw_ids:
        if type(item) is not str or not _HEX32_RE.fullmatch(item):
            raise _ImportHttpError(422, {"detail": "Ungültige Berichts-ID in report_ids."})
        report_ids.append(item)
    if len(set(report_ids)) != len(report_ids):
        raise _ImportHttpError(422, {"detail": "report_ids darf keine Duplikate enthalten."})

    raw_versions = data.get("versions")
    if raw_versions is None:
        if require_versions:
            raise _ImportHttpError(422, {"detail": "Für das Löschen sind aktuelle versions erforderlich."})
        return loss_key, report_ids, None
    if not isinstance(raw_versions, dict):
        raise _ImportHttpError(422, {"detail": "versions muss ein Objekt aus ID und Version sein."})
    versions: dict[str, int] = {}
    for key, value in raw_versions.items():
        if type(key) is not str or not _HEX32_RE.fullmatch(key) or type(value) is not int or value < 1:
            raise _ImportHttpError(422, {"detail": "Ungültiger Eintrag in versions."})
        versions[key] = value
    if set(versions.keys()) != set(report_ids):
        raise _ImportHttpError(
            422,
            {"detail": "versions muss exakt die angegebenen report_ids abdecken."},
        )
    return loss_key, report_ids, versions


def install_report_routes(
    app: FastAPI,
    *,
    report_access: ReportAccess,
    report_store: SqliteAnalysisReportStore | None,
    clock: Callable[[], datetime] = _utc_now,
    membership_checker: Callable[[str], MembershipRecheckResult] | None = None,
    instrument_provider: Callable[[], Sequence[InstrumentRecord]] | None = None,
) -> None:
    """Register protected report archive, detail, deletion and recovery routes on ``app``.

    :param app: FastAPI application with ``ReportAccess`` middleware installed.
    :param report_access: Active report access coordinator.
    :param report_store: Private SQLite report repository; ``None`` fails closed with ``503``.
    :param clock: Reference UTC clock for server-assigned association timestamps.
    :param membership_checker: Optional read-only authoritative second check before deletion.
    :param instrument_provider: Optional read-only provider of current ``InstrumentRecord`` rows.
    """

    @app.get(REPORTS_LIST_PATH)
    async def list_reports(request: Request) -> Response:
        """List paged report summaries newest first for private app devices (no writes)."""
        report_access.private_reader(request)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            params = _parse_single_query_params(request, _ALLOWED_LIST_PARAMS)
            limit = DEFAULT_PAGE_SIZE
            if "limit" in params:
                raw_limit = params["limit"]
                if not raw_limit.isascii() or not raw_limit.isdigit():
                    raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE})
                limit = int(raw_limit)
                if not 1 <= limit <= MAX_PAGE_SIZE:
                    raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE})
            cursor = _decode_cursor(params["cursor"]) if "cursor" in params else None
            identity_status: IdentityStatus | None = None
            if "identity_status" in params:
                try:
                    identity_status = IdentityStatus(params["identity_status"])
                except ValueError:
                    raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE}) from None

            def _opt_param(name: str, max_len: int) -> str | None:
                if name not in params:
                    return None
                cleaned = _safe_text(params[name], max_len=max_len)
                if cleaned is None:
                    raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE})
                return cleaned

            page = report_store.list_history(
                limit=limit,
                cursor=cursor,
                symbol=_opt_param("symbol", 32),
                venue=_opt_param("venue", 64),
                currency=_opt_param("currency", 8),
                identity_status=identity_status,
                instrument_id=_opt_param("instrument_id", 128),
            )
            members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response({
            "items": [_history_entry_view(item, members_by_key) for item in page.items],
            "next_cursor": None if page.next_cursor is None else _encode_cursor(page.next_cursor),
        })

    # Register literal removal-decisions routes before /api/reports/{report_id}.
    @app.get(REPORTS_REMOVAL_DECISIONS_PATH)
    async def list_removal_decisions(request: Request) -> Response:
        """List pending removal decisions for the authenticated owner only (no writes)."""
        report_access.require_owner(request, require_writer=False)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            params = _parse_single_query_params(request, _ALLOWED_REMOVAL_LIST_PARAMS)
            include_deferred = False
            if "include_deferred" in params:
                raw_flag = params["include_deferred"].lower()
                if raw_flag not in ("true", "false"):
                    raise _ImportHttpError(422, {"detail": _INVALID_QUERY_MESSAGE})
                include_deferred = raw_flag == "true"
            questions = report_store.list_removal_questions(status=RemovalQuestionStatus.PENDING)
            memberships = report_store.list_confirmed_memberships()
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        items = [
            _removal_question_view(
                question,
                report_store=report_store,
                memberships=memberships,
                membership_checker=membership_checker,
            )
            for question in questions
            if include_deferred or question.dismissed_at is None
        ]
        return _safe_json_response({"items": items})

    @app.post(REPORTS_REMOVAL_DECISION_PATH)
    async def decide_removal_question(request: Request, question_id: str) -> Response:
        """Apply owner-only keep, dismiss (defer) or checked delete on a removal question."""
        report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            qid = _parse_report_id_or_404(question_id) if _HEX32_RE.fullmatch(question_id) else None
            if qid is None:
                return _safe_json_response({"detail": _QUESTION_NOT_FOUND_MESSAGE}, status_code=404)
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_ACTION_BYTES)
            data = _parse_strict_json_object(raw_bytes)
            if set(data) - _REMOVAL_ALLOWED_KEYS or not _REMOVAL_BASE_KEYS.issubset(data):
                raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
            action = data.get("action")
            if action not in ("keep", "dismiss", "delete"):
                raise _ImportHttpError(422, {"detail": "Ungültige Aktion (nur keep, dismiss, delete)."})
            _require_confirmed(data)
            loss_key, report_ids, versions = _parse_removal_ids_and_versions(
                data, require_versions=(action == "delete"),
            )

            all_questions = report_store.list_removal_questions()
            question = next((item for item in all_questions if item.question_id == qid), None)
            if question is None:
                return _safe_json_response({"detail": _QUESTION_NOT_FOUND_MESSAGE}, status_code=404)
            if (
                question.membership_loss_key != loss_key
                or tuple(sorted(report_ids)) != question.affected_report_ids
            ):
                return _safe_json_response(
                    {"detail": "Die übermittelten Berichte oder Schlüssel passen nicht zur Rückfrage."},
                    status_code=409,
                )

            if action == "dismiss":
                if question.status is not RemovalQuestionStatus.PENDING:
                    return _safe_json_response(
                        {"detail": "Diese Entfernungsrückfrage ist nicht mehr offen."},
                        status_code=409,
                    )
                deferred = report_store.defer_removal_question(qid)
                return _safe_json_response({
                    "question_id": deferred.question_id,
                    "action": "dismiss",
                    "status": deferred.status.value,
                    "deferred": True,
                    "dismissed_at": (
                        None if deferred.dismissed_at is None else deferred.dismissed_at.isoformat()
                    ),
                    "deleted_report_ids": [],
                    "note": _DISMISS_QUESTION_NOTE,
                })

            if action == "keep":
                decision, created, _ = report_store.record_removal_decision_checked(
                    qid,
                    loss_key,
                    report_ids,
                    RemovalDecisionKind.KEEP,
                    expected_versions=versions,
                )
                return _safe_json_response({
                    "decision_id": decision.decision_id,
                    "question_id": qid,
                    "action": "keep",
                    "created": created,
                    "affected_report_ids": list(decision.affected_report_ids),
                    "deleted_report_ids": [],
                    "decided_at": decision.decided_at.isoformat(),
                    "note": _KEEP_QUESTION_NOTE,
                })

            # Explicit deletion: confirm question is still pending before invoking
            # the authoritative second membership check, then re-verify everything
            # inside one DB write transaction.
            if question.status is not RemovalQuestionStatus.PENDING:
                return _safe_json_response(
                    {"detail": "Diese Entfernungsrückfrage ist nicht mehr offen."},
                    status_code=409,
                )
            memberships = report_store.list_confirmed_memberships()
            can_delete, blocked_reason, _, _ = _check_membership_for_delete(
                question, memberships, membership_checker,
            )
            if not can_delete:
                return _safe_json_response(
                    {"detail": blocked_reason or _MEMBERSHIP_BLOCK_MESSAGES["unavailable"]},
                    status_code=409,
                )
            decision, created, delete_results = report_store.record_removal_decision_checked(
                qid,
                loss_key,
                report_ids,
                RemovalDecisionKind.DELETE,
                expected_versions=versions,
                require_absent_unambiguous=True,
            )
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response({
            "decision_id": decision.decision_id,
            "question_id": qid,
            "action": "delete",
            "created": created,
            "affected_report_ids": list(decision.affected_report_ids),
            "deleted_report_ids": [res.report_id for res in delete_results if res.deleted],
            "decided_at": decision.decided_at.isoformat(),
            "replica_ops": [
                {
                    "report_id": res.report_id,
                    "op_id": res.delete_op.op_id,
                    "generation": res.delete_op.generation,
                    "op_type": res.delete_op.op_type.value,
                    "status": res.delete_op.status.value,
                    "label": _REPLICA_DELETE_LABELS[res.delete_op.status],
                }
                for res in delete_results
            ],
            "note": _DELETE_REPORT_NOTE,
        })

    @app.get(REPORT_DETAIL_PATH)
    async def get_report_detail(request: Request, report_id: str) -> Response:
        """Return full report detail, evidence, DCF revisions and independent statuses."""
        report_access.private_reader(request)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            rid = _parse_report_id_or_404(report_id)
            stored = report_store.get_report(rid)
            if stored is None:
                return _safe_json_response({"detail": _REPORT_NOT_FOUND_MESSAGE}, status_code=404)
            revisions = report_store.list_dcf_revisions(rid)
            replica_ops = report_store.list_replica_ops(rid)
            intents = report_store.list_intents(rid)
            intent = intents[0] if intents else None
            sync_state = (
                report_store.get_watchlist_sync_state(intent.intent_id)
                if intent is not None
                else None
            )
            members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response(
            _build_report_detail_payload(
                stored,
                revisions,
                replica_ops,
                intent,
                sync_state,
                members_by_key,
                instrument_provider,
            )
        )

    @app.get(REPORT_PDF_PATH)
    async def get_report_pdf(request: Request, report_id: str) -> Response:
        """Render a private on-demand A4 PDF copy of a selected report revision."""
        report_access.private_reader(request)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            rid = _parse_report_id_or_404(report_id)
            params = _parse_single_query_params(request, _ALLOWED_PDF_PARAMS)
            stored = report_store.get_report(rid)
            if stored is None:
                return _safe_json_response({"detail": _REPORT_NOT_FOUND_MESSAGE}, status_code=404)
            revisions = report_store.list_dcf_revisions(rid)
            selected = _select_pdf_revision(params, revisions)
            replica_ops = report_store.list_replica_ops(rid)
            intents = report_store.list_intents(rid)
            intent = intents[0] if intents else None
            sync_state = (
                report_store.get_watchlist_sync_state(intent.intent_id)
                if intent is not None
                else None
            )
            members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
            detail = _build_report_detail_payload(
                stored,
                revisions,
                replica_ops,
                intent,
                sync_state,
                members_by_key,
                None,
            )
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        selected_view = None if selected is None else _dcf_revision_view(selected)
        filename = safe_pdf_filename(rid, None if selected is None else selected.revision_number)
        try:
            pdf_bytes = render_report_pdf(
                detail,
                selected_revision=selected_view,
                total_revisions=len(revisions),
            )
        except ReportPdfError:
            return _safe_json_response({"detail": _PDF_RENDER_ERROR_MESSAGE}, status_code=500)
        except Exception as exc:
            logger.error("report_pdf_render_failed error_type=%s", type(exc).__name__)
            return _safe_json_response({"detail": _PDF_RENDER_ERROR_MESSAGE}, status_code=500)

        return Response(
            content=pdf_bytes,
            status_code=200,
            media_type="application/pdf",
            headers={
                **_SECURITY_HEADERS,
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    @app.post(REPORT_DELETE_PATH)
    async def delete_report_route(request: Request, report_id: str) -> Response:
        """Delete one exact report version and enqueue a pending content-free R2 deletion."""
        report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            rid = _parse_report_id_or_404(report_id)
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_ACTION_BYTES)
            data = _parse_strict_json_object(raw_bytes)
            if set(data) != _DELETE_KEYS:
                raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
            _require_confirmed(data)
            expected_version = _require_positive_int(data, "expected_version")
            result = report_store.delete_report_if_version(rid, expected_version)
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response({
            "report_id": result.report_id,
            "deleted": result.deleted,
            "version": result.generation,
            "cancelled_intent": (
                None
                if result.cancelled_intent is None
                else {
                    "intent_id": result.cancelled_intent.intent_id,
                    "status": result.cancelled_intent.status.value,
                }
            ),
            "replica_op": _replica_detail_view(result.delete_op),
            "note": _DELETE_REPORT_NOTE,
        })

    @app.post(REPORT_RETRY_PATH)
    async def retry_report_watchlist(request: Request, report_id: str) -> Response:
        """Re-queue a paused or retryable watchlist intent without calling Claude."""
        report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            rid = _parse_report_id_or_404(report_id)
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_ACTION_BYTES)
            data = _parse_strict_json_object(raw_bytes)
            if set(data) - _RETRY_ALLOWED_KEYS or not _RETRY_REQUIRED_KEYS.issubset(data):
                raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
            expected_version = _require_positive_int(data, "expected_version")
            expected_intent_status = data.get("expected_intent_status")
            if expected_intent_status is not None and type(expected_intent_status) is not str:
                raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})

            stored = report_store.get_report(rid)
            if stored is None:
                return _safe_json_response({"detail": _REPORT_NOT_FOUND_MESSAGE}, status_code=404)
            if stored.generation != expected_version:
                return _safe_json_response({"detail": _STALE_VERSION_MESSAGE}, status_code=409)
            intents = report_store.list_intents(rid)
            if not intents:
                return _safe_json_response({"detail": _INTENT_NOT_FOUND_MESSAGE}, status_code=404)
            intent = intents[0]
            expected_status: WatchlistIntentStatus | None = None
            if expected_intent_status is not None:
                try:
                    expected_status = WatchlistIntentStatus(expected_intent_status)
                except ValueError:
                    return _safe_json_response({"detail": _STALE_INTENT_MESSAGE}, status_code=409)
            if (
                expected_status is not None
                and intent.status is not expected_status
            ):
                return _safe_json_response({"detail": _STALE_INTENT_MESSAGE}, status_code=409)
            updated = report_store.request_intent_retry(
                intent.intent_id,
                expected_generation=expected_version,
                expected_status=expected_status,
            )
            sync_state = report_store.get_watchlist_sync_state(updated.intent_id)
            members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
            membership_state = _identity_membership_state(stored.identity, members_by_key)
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response({
            "report_id": rid,
            "version": stored.generation,
            "watchlist": _watchlist_detail_view(
                stored, updated, sync_state, membership_state, instrument_provider,
            ),
            "note": _RETRY_NOTE,
        })

    @app.post(REPORT_RESOLVE_PATH)
    async def resolve_report_conflict(request: Request, report_id: str) -> Response:
        """Dismiss a pending watchlist action or link a validated verified instrument."""
        report_access.require_owner(request, require_writer=True)
        if report_store is None:
            return _safe_json_response({"detail": _STORE_UNAVAILABLE_MESSAGE}, status_code=503)
        try:
            rid = _parse_report_id_or_404(report_id)
            raw_bytes = await _read_bounded_body(request, max_bytes=MAX_ACTION_BYTES)
            data = _parse_strict_json_object(raw_bytes)
            action = data.get("action")
            if action == "dismiss":
                if set(data) != _RESOLVE_DISMISS_KEYS:
                    raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
            elif action == "associate_instrument":
                if set(data) != _RESOLVE_ASSOCIATE_KEYS:
                    raise _ImportHttpError(422, {"detail": _INVALID_JSON_MESSAGE})
            else:
                raise _ImportHttpError(
                    422,
                    {"detail": "Ungültige Aktion (nur dismiss oder associate_instrument)."},
                )
            _require_confirmed(data)
            expected_version = _require_positive_int(data, "expected_version")

            stored = report_store.get_report(rid)
            if stored is None:
                return _safe_json_response({"detail": _REPORT_NOT_FOUND_MESSAGE}, status_code=404)
            if stored.generation != expected_version:
                return _safe_json_response({"detail": _STALE_VERSION_MESSAGE}, status_code=409)
            intents = report_store.list_intents(rid)
            if not intents:
                return _safe_json_response({"detail": _INTENT_NOT_FOUND_MESSAGE}, status_code=404)
            intent = intents[0]

            if action == "dismiss":
                updated_intent = report_store.cancel_intent(
                    intent.intent_id,
                    expected_generation=expected_version,
                )
                sync_state = report_store.get_watchlist_sync_state(updated_intent.intent_id)
                members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
                membership_state = _identity_membership_state(stored.identity, members_by_key)
                return _safe_json_response({
                    "report_id": rid,
                    "version": stored.generation,
                    "action": "dismiss",
                    "identity": _identity_view(stored.identity),
                    "watchlist": _watchlist_detail_view(
                        stored, updated_intent, sync_state, membership_state, instrument_provider,
                    ),
                    "note": _DISMISS_INTENT_NOTE,
                })

            raw_instrument_id = data.get("instrument_id")
            instrument_id = (
                _safe_text(raw_instrument_id, max_len=128)
                if isinstance(raw_instrument_id, str)
                else None
            )
            if instrument_id is None:
                raise _ImportHttpError(422, {"detail": "Ungültige Instrumenten-ID."})
            if intent.status not in (
                WatchlistIntentStatus.PENDING,
                WatchlistIntentStatus.RETRYABLE,
                WatchlistIntentStatus.FAILED,
            ):
                raise ReportStoreError("transition")
            existing_sync_state = report_store.get_watchlist_sync_state(intent.intent_id)
            if existing_sync_state is not None and existing_sync_state.dispatched_at is not None:
                raise ReportStoreError("dispatched")
            if instrument_provider is None:
                return _safe_json_response({"detail": _CATALOG_UNAVAILABLE_MESSAGE}, status_code=503)
            try:
                records = tuple(instrument_provider())
            except OSError:
                return _safe_json_response({"detail": _CATALOG_UNAVAILABLE_MESSAGE}, status_code=503)
            _, verified_id = _validate_selected_instrument(stored, instrument_id, records)
            verified_identity = VerifiedIdentity(
                instrument_id=verified_id,
                source="instrumente",
                verified_at=clock().astimezone(UTC),
            )
            updated_stored, updated_intent, replica_op = report_store.associate_verified_instrument(
                rid,
                expected_generation=expected_version,
                verified_identity=verified_identity,
            )
            sync_state = report_store.get_watchlist_sync_state(updated_intent.intent_id)
            members_by_key, _, _ = _membership_index(report_store.list_confirmed_memberships())
            membership_state = _identity_membership_state(updated_stored.identity, members_by_key)
        except _ImportHttpError as exc:
            return _safe_json_response(exc.payload, status_code=exc.status_code)
        except ReportStoreError as exc:
            return _store_error_to_response(exc)
        except OSError:
            return _safe_json_response({"detail": _STORAGE_ERROR_MESSAGE}, status_code=503)

        return _safe_json_response({
            "report_id": rid,
            "version": updated_stored.generation,
            "action": "associate_instrument",
            "identity": _identity_view(updated_stored.identity),
            "replica_op": _replica_detail_view(replica_op),
            "watchlist": _watchlist_detail_view(
                updated_stored, updated_intent, sync_state, membership_state, instrument_provider,
            ),
            "note": _ASSOCIATE_NOTE,
        })


__all__ = [
    "MAX_ACTION_BYTES",
    "REPORTS_LIST_PATH",
    "REPORTS_REMOVAL_DECISION_PATH",
    "REPORTS_REMOVAL_DECISIONS_PATH",
    "REPORT_DELETE_PATH",
    "REPORT_DETAIL_PATH",
    "REPORT_PDF_PATH",
    "REPORT_RESOLVE_PATH",
    "REPORT_RETRY_PATH",
    "MembershipRecheckResult",
    "install_report_routes",
]
