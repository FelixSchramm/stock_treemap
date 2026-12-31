"""Isolated private R2 replica adapter for versioned AI analysis reports (#546).

Mirrors accepted reports and content-free deletion markers from the local SQLite
``replica_ops`` queue to ``reports/v1/<opaque-id>.json`` inside the existing
configured ``R2_BUCKET``. Uses the same server-side S3 client factory as
:mod:`portfolio_dashboard.backend.r2` without touching ``data/``, ``data/live/``,
``backup/`` or snapshot retention.

Key guarantees:
- Keys are derived strictly from opaque 32-char lowercase hex ``report_id``
  values; caller-selected keys, names, symbols, ISINs and paths are rejected.
- Single-writer bounded queue consumption under a dedicated ``report_r2.lock``
  sibling lock, separate from depot, watchlist, archive and model locks.
- Authoritative SQLite generation checks before and after network operations,
  plus verified read-back before acknowledging any upload or deletion marker.
- Content-free tombstones replace deleted reports at the exact same key; stale
  generations or delayed uploads can never revive a deleted report.
- Read-only paginated restore reader for offline rehearsal against an isolated
  empty store, rejecting oversized, corrupt, incompatible or incomplete reads
  and creating zero watchlist intents or replica operations.

Contract and recovery guidance live in ``docs/REPORT_R2_REPLICA.md``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from portfolio_dashboard.analysis_report import (
    SCHEMA_VERSION as REPORT_SCHEMA_VERSION,
)
from portfolio_dashboard.analysis_report import (
    AnalysisReport,
    ReportOrigin,
    ReportValidationError,
    _parse_decimal,
    _reject_constant,
    _unique_object_pairs,
    decode_report_object,
    encode_report,
)
from portfolio_dashboard.analysis_report_store import (
    DEFAULT_PAGE_SIZE,
    MAX_KEY_LENGTH,
    MAX_PAGE_SIZE,
    MAX_SOURCE_LENGTH,
    DcfRevision,
    IdentityStatus,
    ReplicaOpStatus,
    ReplicaOpType,
    ReplicaSource,
    ReportIdentity,
    ReportStoreError,
    SqliteAnalysisReportStore,
    _decode_scenarios,
    _encode_scenarios,
    _parse_utc,
    _require_clean_text,
    _require_opaque_id,
    _require_sha256_digest,
    _require_utc,
)

from .lock import backend_lock
from .r2 import _load_r2_client_and_bucket

REPORT_PREFIX = "reports/v1/"
ENVELOPE_SCHEMA_VERSION = 1
MAX_ENVELOPE_BYTES = 1024 * 1024
MAX_DCF_REVISIONS = 500
MAX_LIST_PAGES = 10_000
RETRY_BACKOFF_SECONDS: tuple[int, ...] = (60, 300, 1800, 3600)
DEFAULT_DRAIN_LIMIT = 20
DEFAULT_LEASE_SECONDS = 300
REPLICA_LOCK_NAME = "report_r2"

_LOG = logging.getLogger(__name__)
_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_REPORT_KEY_RE = re.compile(r"reports/v1/([0-9a-f]{32})\.json")
_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_RETRYABLE_S3_CODES = frozenset({
    "408",
    "429",
    "500",
    "502",
    "503",
    "504",
    "InternalError",
    "RequestTimeout",
    "ServiceUnavailable",
    "SlowDown",
    "SlowDownWrite",
})

_REPORT_ENVELOPE_KEYS = frozenset({
    "schema_version",
    "kind",
    "report_id",
    "generation",
    "origin",
    "run_id",
    "archived_at",
    "created_at",
    "payload_sha256",
    "report",
    "identity",
    "dcf_revisions",
})
_TOMBSTONE_KEYS = frozenset({
    "schema_version",
    "kind",
    "report_id",
    "generation",
    "deleted_at",
})
_IDENTITY_KEYS = frozenset({
    "symbol",
    "venue",
    "currency",
    "isin",
    "share_form",
    "identity_status",
    "original_source",
    "verified_instrument_id",
    "verified_source",
    "verified_at",
})
_REVISION_KEYS = frozenset({
    "revision_number",
    "revision_id",
    "generation",
    "idempotency_key",
    "calculated_at",
    "recorded_at",
    "payload_sha256",
    "scenarios",
})

_ERRORS = {
    "invalid_key": "Ungültiger R2-Objektschlüssel für Berichtsreplik.",
    "oversized": "Berichtsreplik überschreitet die zulässige Maximalgröße.",
    "corrupt": "Berichtsreplik ist beschädigt oder unvollständig.",
    "incompatible": "Berichtsreplik hat ein unbekanntes oder inkompatibles Format.",
    "invalid_envelope": "Berichtsreplik enthält ungültige Metadaten.",
    "incomplete_read": "Unvollständige R2-Lesung; Wiederherstellung abgebrochen.",
    "stale_generation": "Veraltete Generation verweigert; neuere Fassung bleibt erhalten.",
    "tombstone_conflict": "Löschmarkierung hat Vorrang; Bericht wird nicht wiederhergestellt.",
    "generation_conflict": "Widersprüchlicher R2-Inhalt für dieselbe Generation.",
    "readback_mismatch": "R2-Rückleseprüfung hat Abweichung festgestellt.",
    "remote_unavailable": "R2 ist vorübergehend nicht erreichbar.",
    "remote_auth": "R2-Zugriff wurde verweigert.",
    "remote_error": "R2-Operation fehlgeschlagen.",
    "target_not_empty": "Wiederherstellungsprobe erfordert einen leeren Zielspeicher.",
}
_RETRYABLE_REPLICA_CODES = frozenset({"incomplete_read", "readback_mismatch", "remote_unavailable"})


class ReplicaError(ValueError):
    """Fixed error code and German message without payload, path or credential leaks."""

    def __init__(self, code: str) -> None:
        """:param code: Stable error code from ``_ERRORS``."""
        self.code = code
        super().__init__(_ERRORS[code])


@dataclass(frozen=True, slots=True)
class ReplicaReportEnvelope:
    """Validated active report envelope read from or verified against ``reports/v1/``."""

    report_id: str
    generation: int
    origin: ReportOrigin
    run_id: str
    archived_at: datetime
    created_at: datetime
    payload_sha256: str
    report: AnalysisReport
    identity: ReportIdentity
    dcf_revisions: tuple[DcfRevision, ...]


@dataclass(frozen=True, slots=True)
class ReplicaTombstone:
    """Content-free deletion marker stored at ``reports/v1/<opaque-id>.json``."""

    report_id: str
    generation: int
    deleted_at: datetime


ReplicaEnvelope = ReplicaReportEnvelope | ReplicaTombstone


@dataclass(frozen=True, slots=True)
class ReplicaItemStatus:
    """Content-free separation between local save state and R2 replication state."""

    report_id: str
    local_state: str
    local_generation: int
    op_id: str | None
    op_type: str | None
    replica_status: str | None
    replica_generation: int | None
    synced: bool
    attempts: int
    max_attempts: int
    next_attempt_at: str | None
    last_error_code: str | None
    updated_at: str | None
    finished_at: str | None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe summary dictionary containing no report content."""
        return {
            "report_id": self.report_id,
            "local_state": self.local_state,
            "local_generation": self.local_generation,
            "op_id": self.op_id,
            "op_type": self.op_type,
            "replica_status": self.replica_status,
            "replica_generation": self.replica_generation,
            "synced": self.synced,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "next_attempt_at": self.next_attempt_at,
            "last_error_code": self.last_error_code,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
        }


@dataclass(frozen=True, slots=True)
class ReplicaStatusSummary:
    """Aggregate content-free replication health keeping local saves distinct from R2."""

    counts: dict[str, int]
    items: tuple[ReplicaItemStatus, ...]
    local_active_count: int
    local_deleted_count: int
    synced_count: int
    pending_count: int
    failed_count: int

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe dictionary safe for operator or UI status views."""
        return {
            "counts": dict(self.counts),
            "items": [item.to_dict() for item in self.items],
            "local_active_count": self.local_active_count,
            "local_deleted_count": self.local_deleted_count,
            "synced_count": self.synced_count,
            "pending_count": self.pending_count,
            "failed_count": self.failed_count,
        }


@dataclass(frozen=True, slots=True)
class ReplicaDrainResult:
    """Content-free summary of one bounded replication drain run."""

    status: str
    processed: int = 0
    acked: int = 0
    retried: int = 0
    failed: int = 0
    skipped: int = 0
    error_code: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe summary dictionary."""
        return {
            "status": self.status,
            "processed": self.processed,
            "acked": self.acked,
            "retried": self.retried,
            "failed": self.failed,
            "skipped": self.skipped,
            "error_code": self.error_code,
        }


@dataclass(frozen=True, slots=True)
class RestoreRehearsalResult:
    """Summary of an offline restore rehearsal into an isolated empty store."""

    restored_report_ids: tuple[str, ...]
    excluded_deleted_ids: tuple[str, ...]
    tombstone_generations: dict[str, int]
    watchlist_intents_created: int
    replica_ops_created: int


def report_object_key(report_id: str) -> str:
    """Derive the sole permitted R2 key for an opaque 32-char lowercase hex report ID.

    :param report_id: Opaque 32-char lowercase hex identifier.
    :return: Key of the form ``reports/v1/<opaque-id>.json``.
    :raises ReplicaError: If ``report_id`` is not a valid opaque ID.
    """
    if type(report_id) is not str or not _HEX32_RE.fullmatch(report_id):
        raise ReplicaError("invalid_key")
    return f"{REPORT_PREFIX}{report_id}.json"


def _assert_report_key(key: str) -> str:
    """Reject any object key outside the strict ``reports/v1/<32-hex>.json`` pattern."""
    if type(key) is not str:
        raise ReplicaError("invalid_key")
    match = _REPORT_KEY_RE.fullmatch(key)
    if match is None:
        raise ReplicaError("invalid_key")
    return match.group(1)


def _sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def _json_dumps(value: object) -> str:
    """Serialize metadata deterministically without NaN/Infinity tokens."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _is_retryable_client_error(error: ClientError) -> bool:
    """Classify S3/R2 ClientError codes into transient vs. permanent."""
    code = str(error.response.get("Error", {}).get("Code", ""))
    return code in _RETRYABLE_S3_CODES


def _client_error_code(error: ClientError) -> str:
    """Map an S3/R2 ClientError to a fixed safe error code without raw messages."""
    code = str(error.response.get("Error", {}).get("Code", ""))
    if code in {"401", "403", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch"}:
        return "remote_auth"
    if code in _RETRYABLE_S3_CODES:
        return "remote_unavailable"
    return "remote_error"


def _validate_identity_link(identity: ReportIdentity, report: AnalysisReport) -> None:
    """Verify separated identity metadata matches the report listing and status rules."""
    if (
        identity.symbol != report.listing.symbol
        or identity.venue != report.listing.venue
        or identity.currency != report.listing.currency
        or identity.isin != report.listing.isin
        or identity.share_form
        != (None if report.listing.share_form is None else report.listing.share_form.value)
    ):
        raise ReplicaError("invalid_envelope")
    try:
        _require_clean_text(identity.original_source, MAX_SOURCE_LENGTH)
        if identity.status is IdentityStatus.PROVISIONAL:
            if (
                identity.verified_instrument_id is not None
                or identity.verified_source is not None
                or identity.verified_at is not None
            ):
                raise ReplicaError("invalid_envelope")
        elif identity.status is IdentityStatus.VERIFIED:
            if (
                identity.verified_instrument_id is None
                or identity.verified_source is None
                or identity.verified_at is None
            ):
                raise ReplicaError("invalid_envelope")
            _require_clean_text(identity.verified_instrument_id, MAX_KEY_LENGTH)
            _require_clean_text(identity.verified_source, MAX_SOURCE_LENGTH)
            _require_utc(identity.verified_at)
        else:
            raise ReplicaError("invalid_envelope")
    except ReportStoreError:
        raise ReplicaError("invalid_envelope") from None


def encode_replica_envelope(source: ReplicaSource) -> bytes:
    """Serialize an authoritative local report or deletion marker to canonical UTF-8 JSON.

    Splices canonical ``encode_report`` and ``_encode_scenarios`` payloads directly so
    exact ``Decimal`` representations are preserved without float round-trips.

    :param source: Authoritative :class:`ReplicaSource` read from SQLite.
    :return: Canonical UTF-8 JSON bytes bounded by ``MAX_ENVELOPE_BYTES``.
    :raises ReplicaError: If source metadata is invalid or exceeds size limits.
    """
    if not isinstance(source, ReplicaSource):
        raise ReplicaError("invalid_envelope")
    report_object_key(source.report_id)
    if type(source.generation) is not int or source.generation < 1:
        raise ReplicaError("invalid_envelope")

    if source.state == "deleted":
        if source.generation < 2 or source.deleted_at is None:
            raise ReplicaError("invalid_envelope")
        try:
            deleted_iso = _require_utc(source.deleted_at).isoformat()
        except ReportStoreError:
            raise ReplicaError("invalid_envelope") from None
        # Content-free deletion marker: no report content, origin, run_id or listing.
        raw = _json_dumps({
            "schema_version": ENVELOPE_SCHEMA_VERSION,
            "kind": "deleted",
            "report_id": source.report_id,
            "generation": source.generation,
            "deleted_at": deleted_iso,
        }).encode("utf-8")
        if len(raw) > MAX_ENVELOPE_BYTES:
            raise ReplicaError("oversized")
        return raw

    if (
        source.state != "active"
        or source.origin is None
        or source.run_id is None
        or source.archived_at is None
        or source.payload_sha256 is None
        or source.report is None
        or source.identity is None
    ):
        raise ReplicaError("invalid_envelope")
    if len(source.dcf_revisions) > MAX_DCF_REVISIONS:
        raise ReplicaError("oversized")
    try:
        archived_iso = _require_utc(source.archived_at).isoformat()
        created_iso = _require_utc(source.created_at).isoformat()
        _require_clean_text(source.run_id, MAX_KEY_LENGTH)
        _require_sha256_digest(source.payload_sha256)
    except ReportStoreError:
        raise ReplicaError("invalid_envelope") from None
    if source.run_id != source.report.run_id or source.report.schema_version != REPORT_SCHEMA_VERSION:
        raise ReplicaError("invalid_envelope")
    _validate_identity_link(source.identity, source.report)

    report_json = encode_report(source.report)
    if _sha256_bytes(report_json.encode("utf-8")) != source.payload_sha256:
        raise ReplicaError("invalid_envelope")

    rev_chunks: list[str] = []
    last_gen = 1
    seen_idem: set[str] = set()
    for expected_num, rev in enumerate(source.dcf_revisions, start=1):
        if (
            not isinstance(rev, DcfRevision)
            or rev.report_id != source.report_id
            or rev.revision_number != expected_num
            or rev.generation > source.generation
            or rev.generation <= last_gen
            or rev.idempotency_key in seen_idem
        ):
            raise ReplicaError("invalid_envelope")
        try:
            _require_opaque_id(rev.revision_id)
            _require_clean_text(rev.idempotency_key, MAX_KEY_LENGTH)
            calc_iso = _require_utc(rev.calculated_at).isoformat()
            rec_iso = _require_utc(rev.recorded_at).isoformat()
            _require_sha256_digest(rev.payload_sha256)
            scenarios_json = _encode_scenarios(rev.scenarios)
        except ReportStoreError:
            raise ReplicaError("invalid_envelope") from None
        if _sha256_bytes(scenarios_json.encode("utf-8")) != rev.payload_sha256:
            raise ReplicaError("invalid_envelope")
        rev_chunks.append(
            "{"
            f'"calculated_at":{_json_dumps(calc_iso)},'
            f'"generation":{rev.generation},'
            f'"idempotency_key":{_json_dumps(rev.idempotency_key)},'
            f'"payload_sha256":{_json_dumps(rev.payload_sha256)},'
            f'"recorded_at":{_json_dumps(rec_iso)},'
            f'"revision_id":{_json_dumps(rev.revision_id)},'
            f'"revision_number":{rev.revision_number},'
            f'"scenarios":{scenarios_json}'
            "}"
        )
        last_gen = rev.generation
        seen_idem.add(rev.idempotency_key)

    identity = source.identity
    identity_json = _json_dumps({
        "symbol": identity.symbol,
        "venue": identity.venue,
        "currency": identity.currency,
        "isin": identity.isin,
        "share_form": identity.share_form,
        "identity_status": identity.status.value,
        "original_source": identity.original_source,
        "verified_instrument_id": identity.verified_instrument_id,
        "verified_source": identity.verified_source,
        "verified_at": None if identity.verified_at is None else _require_utc(identity.verified_at).isoformat(),
    })
    revisions_json = "[" + ",".join(rev_chunks) + "]"
    # Top-level keys in sorted order to match canonical JSON output.
    encoded = (
        "{"
        f'"archived_at":{_json_dumps(archived_iso)},'
        f'"created_at":{_json_dumps(created_iso)},'
        f'"dcf_revisions":{revisions_json},'
        f'"generation":{source.generation},'
        f'"identity":{identity_json},'
        '"kind":"report",'
        f'"origin":{_json_dumps(source.origin.value)},'
        f'"payload_sha256":{_json_dumps(source.payload_sha256)},'
        f'"report":{report_json},'
        f'"report_id":{_json_dumps(source.report_id)},'
        f'"run_id":{_json_dumps(source.run_id)},'
        f'"schema_version":{ENVELOPE_SCHEMA_VERSION}'
        "}"
    ).encode("utf-8")
    if len(encoded) > MAX_ENVELOPE_BYTES:
        raise ReplicaError("oversized")
    return encoded


def _parse_identity_dict(raw: object) -> ReportIdentity:
    """Validate and decode the separated identity dict inside an active report envelope."""
    if not isinstance(raw, dict) or set(raw) != _IDENTITY_KEYS:
        raise ReplicaError("incompatible")
    try:
        status = IdentityStatus(raw["identity_status"])
        verified_at = None if raw["verified_at"] is None else _parse_utc(raw["verified_at"])
        symbol = _require_clean_text(raw["symbol"], 32)
        venue = _require_clean_text(raw["venue"], 64)
        currency = _require_clean_text(raw["currency"], 8)
        original_source = _require_clean_text(raw["original_source"], MAX_SOURCE_LENGTH)
        isin = None if raw["isin"] is None else _require_clean_text(raw["isin"], 12)
        share_form = None if raw["share_form"] is None else _require_clean_text(raw["share_form"], 16)
        verified_instrument_id = (
            None
            if raw["verified_instrument_id"] is None
            else _require_clean_text(raw["verified_instrument_id"], MAX_KEY_LENGTH)
        )
        verified_source = (
            None
            if raw["verified_source"] is None
            else _require_clean_text(raw["verified_source"], MAX_SOURCE_LENGTH)
        )
    except (ReportStoreError, TypeError, ValueError):
        raise ReplicaError("invalid_envelope") from None
    return ReportIdentity(
        symbol=symbol,
        venue=venue,
        currency=currency,
        isin=isin,
        share_form=share_form,
        status=status,
        original_source=original_source,
        verified_instrument_id=verified_instrument_id,
        verified_source=verified_source,
        verified_at=verified_at,
    )


def _parse_revision_list(
    raw: object,
    *,
    report_id: str,
    envelope_generation: int,
) -> tuple[DcfRevision, ...]:
    """Validate and decode all ordered DCF revisions inside an active report envelope."""
    if not isinstance(raw, list):
        raise ReplicaError("incompatible")
    if len(raw) > MAX_DCF_REVISIONS:
        raise ReplicaError("oversized")
    revisions: list[DcfRevision] = []
    last_gen = 1
    seen_idem: set[str] = set()
    seen_rev_ids: set[str] = set()
    for expected_num, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or set(item) != _REVISION_KEYS:
            raise ReplicaError("incompatible")
        rev_num = item["revision_number"]
        rev_gen = item["generation"]
        if (
            type(rev_num) is not int
            or rev_num != expected_num
            or type(rev_gen) is not int
            or rev_gen <= last_gen
            or rev_gen > envelope_generation
        ):
            raise ReplicaError("invalid_envelope")
        try:
            rev_id = _require_opaque_id(item["revision_id"])
            idem_key = _require_clean_text(item["idempotency_key"], MAX_KEY_LENGTH)
            calculated_at = _parse_utc(item["calculated_at"])
            recorded_at = _parse_utc(item["recorded_at"])
            payload_sha = _require_sha256_digest(item["payload_sha256"])
        except ReportStoreError:
            raise ReplicaError("invalid_envelope") from None
        if idem_key in seen_idem or rev_id in seen_rev_ids:
            raise ReplicaError("invalid_envelope")
        scenarios_raw = item["scenarios"]
        if not isinstance(scenarios_raw, dict):
            raise ReplicaError("incompatible")
        try:
            scenarios = _decode_scenarios(_json_dumps(scenarios_raw))
            canonical_scenarios = _encode_scenarios(scenarios)
        except (ReportStoreError, TypeError, ValueError):
            raise ReplicaError("corrupt") from None
        if _sha256_bytes(canonical_scenarios.encode("utf-8")) != payload_sha:
            raise ReplicaError("corrupt")
        revisions.append(
            DcfRevision(
                report_id=report_id,
                revision_number=rev_num,
                revision_id=rev_id,
                generation=rev_gen,
                idempotency_key=idem_key,
                calculated_at=calculated_at,
                recorded_at=recorded_at,
                scenarios=scenarios,
                payload_sha256=payload_sha,
            )
        )
        last_gen = rev_gen
        seen_idem.add(idem_key)
        seen_rev_ids.add(rev_id)
    return tuple(revisions)


def decode_replica_envelope(
    raw: bytes,
    *,
    expected_report_id: str | None = None,
) -> ReplicaEnvelope:
    """Strictly decode and verify one R2 replica envelope or deletion marker.

    :param raw: Raw UTF-8 JSON bytes read from ``reports/v1/<opaque-id>.json``.
    :param expected_report_id: Optional opaque ID derived from the object key; when
        supplied, mismatched ``report_id`` fields are rejected.
    :return: :class:`ReplicaReportEnvelope` or :class:`ReplicaTombstone`.
    :raises ReplicaError: If oversized, corrupt, incompatible or digest-mismatched.
    """
    if not isinstance(raw, bytes) or not raw:
        raise ReplicaError("corrupt")
    if len(raw) > MAX_ENVELOPE_BYTES:
        raise ReplicaError("oversized")
    if expected_report_id is not None:
        report_object_key(expected_report_id)
    try:
        text = raw.decode("utf-8")
        data = json.loads(
            text,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
            parse_float=_parse_decimal,
        )
    except (UnicodeDecodeError, ValueError, RecursionError, ReportValidationError):
        raise ReplicaError("corrupt") from None
    if not isinstance(data, dict):
        raise ReplicaError("incompatible")
    version = data.get("schema_version")
    if type(version) is not int or version != ENVELOPE_SCHEMA_VERSION:
        raise ReplicaError("incompatible")
    kind = data.get("kind")
    report_id = data.get("report_id")
    generation = data.get("generation")
    if (
        type(report_id) is not str
        or not _HEX32_RE.fullmatch(report_id)
        or (expected_report_id is not None and report_id != expected_report_id)
        or type(generation) is not int
        or generation < 1
    ):
        raise ReplicaError("invalid_envelope")

    if kind == "deleted":
        if set(data) != _TOMBSTONE_KEYS:
            raise ReplicaError("incompatible")
        if generation < 2:
            raise ReplicaError("invalid_envelope")
        try:
            deleted_at = _parse_utc(data["deleted_at"])
        except ReportStoreError:
            raise ReplicaError("invalid_envelope") from None
        return ReplicaTombstone(
            report_id=report_id,
            generation=generation,
            deleted_at=deleted_at,
        )

    if kind != "report" or set(data) != _REPORT_ENVELOPE_KEYS:
        raise ReplicaError("incompatible")
    try:
        origin = ReportOrigin(data["origin"])
        run_id = _require_clean_text(data["run_id"], MAX_KEY_LENGTH)
        archived_at = _parse_utc(data["archived_at"])
        created_at = _parse_utc(data["created_at"])
        payload_sha = _require_sha256_digest(data["payload_sha256"])
        report = decode_report_object(data["report"])
    except (ReportStoreError, ReportValidationError, TypeError, ValueError):
        raise ReplicaError("corrupt") from None
    if report.run_id != run_id:
        raise ReplicaError("invalid_envelope")
    canonical_report = encode_report(report)
    if _sha256_bytes(canonical_report.encode("utf-8")) != payload_sha:
        raise ReplicaError("corrupt")
    identity = _parse_identity_dict(data["identity"])
    _validate_identity_link(identity, report)
    revisions = _parse_revision_list(
        data["dcf_revisions"],
        report_id=report_id,
        envelope_generation=generation,
    )
    return ReplicaReportEnvelope(
        report_id=report_id,
        generation=generation,
        origin=origin,
        run_id=run_id,
        archived_at=archived_at,
        created_at=created_at,
        payload_sha256=payload_sha,
        report=report,
        identity=identity,
        dcf_revisions=revisions,
    )


def verify_restore_against_tombstones(
    envelope: ReplicaReportEnvelope,
    tombstones: Mapping[str, int],
) -> None:
    """Reject restoring any active report envelope superseded by a deletion marker.

    :param envelope: Decoded active report envelope.
    :param tombstones: Mapping of ``report_id -> deletion generation``.
    :raises ReplicaError: If the report has a deletion marker at any generation.
    """
    if envelope.report_id in tombstones:
        tomb_gen = tombstones[envelope.report_id]
        if tomb_gen >= envelope.generation:
            raise ReplicaError("stale_generation")
        raise ReplicaError("tombstone_conflict")


@dataclass(repr=False)
class ReportR2Adapter:
    """Isolated single-prefix adapter for ``reports/v1/<opaque-id>.json`` objects."""

    client: Any
    bucket: str

    def _head(self, key: str) -> dict | None:
        """Return object metadata for a validated report key, or ``None`` if absent."""
        _assert_report_key(key)
        try:
            return self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if str(error.response.get("Error", {}).get("Code", "")) in _MISSING_CODES:
                return None
            raise

    def _get_bounded(self, key: str, limit: int = MAX_ENVELOPE_BYTES) -> bytes:
        """Read at most ``limit + 1`` bytes and close the response body."""
        _assert_report_key(key)
        with closing(self.client.get_object(Bucket=self.bucket, Key=key)["Body"]) as body:
            data = body.read(limit + 1)
        if not isinstance(data, bytes):
            raise ReplicaError("corrupt")
        if len(data) > limit:
            raise ReplicaError("oversized")
        return data

    def _put(self, key: str, body: bytes) -> dict:
        """Write private JSON bytes strictly inside ``reports/v1/<opaque-id>.json``."""
        _assert_report_key(key)
        return self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
        )

    def _read_remote(self, key: str, *, report_id: str) -> tuple[bytes, ReplicaEnvelope] | None:
        """Fetch, size-check and strictly decode the current remote object if present."""
        head = self._head(key)
        if head is None:
            return None
        content_length = head.get("ContentLength")
        if type(content_length) is not int or content_length < 1:
            raise ReplicaError("corrupt")
        if content_length > MAX_ENVELOPE_BYTES:
            raise ReplicaError("oversized")
        data = self._get_bounded(key, MAX_ENVELOPE_BYTES)
        if len(data) != content_length:
            raise ReplicaError("incomplete_read")
        envelope = decode_replica_envelope(data, expected_report_id=report_id)
        return data, envelope

    def _verify_remote_bytes(self, key: str, expected: bytes, *, report_id: str) -> bool:
        """Read back a written object and confirm exact byte equality and schema validity."""
        try:
            remote = self._read_remote(key, report_id=report_id)
        except (ReplicaError, OSError, TimeoutError, BotoCoreError, ClientError):
            return False
        if remote is None:
            return False
        remote_bytes, _ = remote
        return (
            len(remote_bytes) == len(expected)
            and _sha256_bytes(remote_bytes) == _sha256_bytes(expected)
            and remote_bytes == expected
        )

    def _put_and_verify(
        self,
        key: str,
        expected: bytes,
        *,
        report_id: str,
        expected_envelope: ReplicaEnvelope,
    ) -> str:
        """Write an envelope without regressing generations or reviving tombstones."""
        remote = self._read_remote(key, report_id=report_id)
        if remote is not None:
            remote_bytes, remote_env = remote
            if remote_env.generation > expected_envelope.generation:
                raise ReplicaError("stale_generation")
            if isinstance(remote_env, ReplicaTombstone) and isinstance(
                expected_envelope, ReplicaReportEnvelope
            ):
                raise ReplicaError("tombstone_conflict")
            if remote_env.generation == expected_envelope.generation:
                if remote_bytes == expected:
                    return "already_synced"
                raise ReplicaError("generation_conflict")

        try:
            self._put(key, expected)
        except (OSError, TimeoutError, BotoCoreError) as exc:
            # Ambiguous outcome: the write may have succeeded before the error arrived.
            if self._verify_remote_bytes(key, expected, report_id=report_id):
                return "recovered"
            raise ReplicaError("remote_unavailable") from exc
        except ClientError as exc:
            if _is_retryable_client_error(exc):
                if self._verify_remote_bytes(key, expected, report_id=report_id):
                    return "recovered"
                raise ReplicaError("remote_unavailable") from exc
            raise ReplicaError(_client_error_code(exc)) from exc

        if not self._verify_remote_bytes(key, expected, report_id=report_id):
            raise ReplicaError("readback_mismatch")
        return "uploaded"

    def _list_report_keys(self) -> list[tuple[str, str]]:
        """Page through ``reports/v1/`` and fail closed on incomplete or unexpected listings."""
        seen_tokens: set[str] = set()
        seen_keys: set[str] = set()
        result: list[tuple[str, str]] = []
        options: dict[str, str] = {}
        for _ in range(MAX_LIST_PAGES):
            try:
                page = self.client.list_objects_v2(
                    Bucket=self.bucket,
                    Prefix=REPORT_PREFIX,
                    **options,
                )
            except ClientError as exc:
                raise ReplicaError(_client_error_code(exc)) from exc
            except (OSError, TimeoutError, BotoCoreError) as exc:
                raise ReplicaError("remote_unavailable") from exc
            if not isinstance(page, dict):
                raise ReplicaError("incomplete_read")
            truncated = page.get("IsTruncated")
            if type(truncated) is not bool:
                raise ReplicaError("incomplete_read")
            contents = page.get("Contents", ())
            if not isinstance(contents, (list, tuple)):
                raise ReplicaError("incomplete_read")
            for item in contents:
                if not isinstance(item, dict):
                    raise ReplicaError("incomplete_read")
                key = item.get("Key")
                report_id = _assert_report_key(key)
                if key in seen_keys:
                    raise ReplicaError("incomplete_read")
                seen_keys.add(key)
                result.append((key, report_id))
            if not truncated:
                return result
            token = page.get("NextContinuationToken")
            if type(token) is not str or not token or token in seen_tokens:
                raise ReplicaError("incomplete_read")
            seen_tokens.add(token)
            options = {"ContinuationToken": token}
        raise ReplicaError("incomplete_read")

    def drain(
        self,
        report_store: SqliteAnalysisReportStore,
        *,
        limit: int = DEFAULT_DRAIN_LIMIT,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> ReplicaDrainResult:
        """Consume up to ``limit`` due replication ops under an isolated single-writer lock.

        :param report_store: Private SQLite report store owning ``replica_ops``.
        :param limit: Maximum operations processed in this invocation.
        :param lease_seconds: Claim lease duration before stale recovery is allowed.
        :return: Content-free :class:`ReplicaDrainResult`.
        """
        if type(limit) is not int or limit < 1:
            return ReplicaDrainResult(status="error", error_code="invalid_limit")
        if type(lease_seconds) is not int or lease_seconds < 1:
            return ReplicaDrainResult(status="error", error_code="invalid_lease")

        lock_dir = Path(report_store._directory)
        if not lock_dir.exists():
            return ReplicaDrainResult(status="ok")
        lock_target = lock_dir / REPLICA_LOCK_NAME
        if lock_target.with_name(lock_target.name + ".lock").is_symlink():
            return ReplicaDrainResult(status="error", error_code="lock_error")
        try:
            with backend_lock(lock_target, wait_seconds=0):
                return self._drain_locked(report_store, limit=limit, lease_seconds=lease_seconds)
        except TimeoutError:
            return ReplicaDrainResult(status="busy")
        except OSError:
            return ReplicaDrainResult(status="error", error_code="lock_error")

    def _drain_locked(
        self,
        report_store: SqliteAnalysisReportStore,
        *,
        limit: int,
        lease_seconds: int,
    ) -> ReplicaDrainResult:
        """Execute bounded sequential delivery while holding ``report_r2.lock``."""
        processed = acked = retried = failed = skipped = 0
        for _ in range(limit):
            op = report_store.claim_replica_op(lease_seconds=lease_seconds)
            if op is None:
                break
            assert op.claim_token is not None
            processed += 1

            try:
                source = report_store.read_replica_source(op.report_id)
            except ReportStoreError:
                self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code="source_corrupt",
                    permanent=True,
                )
                failed += 1
                continue

            if source is None:
                self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code="source_missing",
                    permanent=True,
                )
                failed += 1
                continue

            if op.op_type is ReplicaOpType.UPSERT:
                if source.state != "active" or source.generation != op.generation:
                    self._fail_or_retry(
                        report_store,
                        op.op_id,
                        op.claim_token,
                        op.attempts,
                        error_code="stale_generation",
                        permanent=True,
                    )
                    skipped += 1
                    continue
            elif op.op_type is ReplicaOpType.DELETE:
                if source.state != "deleted" or source.generation != op.generation:
                    self._fail_or_retry(
                        report_store,
                        op.op_id,
                        op.claim_token,
                        op.attempts,
                        error_code="source_state_mismatch",
                        permanent=True,
                    )
                    failed += 1
                    continue

            try:
                payload = encode_replica_envelope(source)
                expected_envelope = decode_replica_envelope(payload, expected_report_id=op.report_id)
                key = report_object_key(op.report_id)
            except ReplicaError as exc:
                self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code=exc.code,
                    permanent=True,
                )
                failed += 1
                continue

            try:
                self._put_and_verify(
                    key,
                    payload,
                    report_id=op.report_id,
                    expected_envelope=expected_envelope,
                )
            except ReplicaError as exc:
                retryable = exc.code in _RETRYABLE_REPLICA_CODES
                outcome = self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code=exc.code,
                    permanent=not retryable,
                )
                if outcome is ReplicaOpStatus.RETRYABLE:
                    retried += 1
                elif outcome is ReplicaOpStatus.FAILED:
                    failed += 1
                else:
                    skipped += 1
                continue
            except ClientError as exc:
                code = _client_error_code(exc)
                outcome = self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code=code,
                    permanent=not _is_retryable_client_error(exc),
                )
                if outcome is ReplicaOpStatus.RETRYABLE:
                    retried += 1
                elif outcome is ReplicaOpStatus.FAILED:
                    failed += 1
                else:
                    skipped += 1
                continue
            except (OSError, TimeoutError, BotoCoreError):
                outcome = self._fail_or_retry(
                    report_store,
                    op.op_id,
                    op.claim_token,
                    op.attempts,
                    error_code="remote_unavailable",
                    permanent=False,
                )
                if outcome is ReplicaOpStatus.RETRYABLE:
                    retried += 1
                elif outcome is ReplicaOpStatus.FAILED:
                    failed += 1
                else:
                    skipped += 1
                continue

            # Recheck authoritative local state before acknowledging so a concurrent
            # deletion or newer DCF revision supersedes this claim cleanly.
            post_source = report_store.read_replica_source(op.report_id)
            if (
                post_source is None
                or post_source.state != source.state
                or post_source.generation != op.generation
            ):
                skipped += 1
                continue
            try:
                report_store.finish_replica_op(op.op_id, claim_token=op.claim_token)
            except ReportStoreError as exc:
                if exc.code == "transition":
                    skipped += 1
                    continue
                raise
            acked += 1
            _LOG.info("report replica synced")

        return ReplicaDrainResult(
            status="ok",
            processed=processed,
            acked=acked,
            retried=retried,
            failed=failed,
            skipped=skipped,
        )

    @staticmethod
    def _fail_or_retry(
        report_store: SqliteAnalysisReportStore,
        op_id: str,
        claim_token: str,
        attempts: int,
        *,
        error_code: str,
        permanent: bool,
    ) -> ReplicaOpStatus | None:
        """Schedule bounded backoff retry or fail permanently, ignoring superseded claims."""
        delay = RETRY_BACKOFF_SECONDS[min(max(attempts - 1, 0), len(RETRY_BACKOFF_SECONDS) - 1)]
        try:
            updated = report_store.retry_replica_op(
                op_id,
                claim_token=claim_token,
                retry_after_seconds=0 if permanent else delay,
                error_code=error_code,
                permanent=permanent,
            )
        except ReportStoreError as exc:
            if exc.code == "transition":
                return None
            raise
        return updated.status

    def read_all_envelopes(self) -> tuple[list[ReplicaReportEnvelope], dict[str, ReplicaTombstone]]:
        """Read and strictly validate every object under ``reports/v1/`` without writing.

        Fails closed on incomplete listings, unexpected keys, oversized, corrupt or
        incompatible objects so callers never restore from partial reads.

        :return: ``(active_envelopes, tombstones_by_report_id)``.
        :raises ReplicaError: On any incomplete, invalid or conflicting object.
        """
        keys = self._list_report_keys()
        actives: list[ReplicaReportEnvelope] = []
        tombstones: dict[str, ReplicaTombstone] = {}
        seen_run_keys: set[tuple[ReportOrigin, str]] = set()
        for key, report_id in keys:
            try:
                remote = self._read_remote(key, report_id=report_id)
            except ClientError as exc:
                raise ReplicaError(_client_error_code(exc)) from exc
            except (OSError, TimeoutError, BotoCoreError) as exc:
                raise ReplicaError("remote_unavailable") from exc
            if remote is None:
                # Object disappeared between listing and read -> incomplete read.
                raise ReplicaError("incomplete_read")
            _, envelope = remote
            if isinstance(envelope, ReplicaTombstone):
                tombstones[envelope.report_id] = envelope
            else:
                run_key = (envelope.origin, envelope.run_id)
                if run_key in seen_run_keys:
                    raise ReplicaError("invalid_envelope")
                seen_run_keys.add(run_key)
                actives.append(envelope)
        actives.sort(key=lambda item: (item.report.completed_at, item.archived_at, item.report_id))
        return actives, tombstones

    def rehearse_restore(self, target_store: SqliteAnalysisReportStore) -> RestoreRehearsalResult:
        """Rebuild saved reports into an isolated empty store with zero membership actions.

        Never writes to R2, never modifies an existing non-empty store, excludes deleted
        reports, records content-free tombstones and aborts before any write when any
        remote object is missing, oversized, corrupt, incompatible or incomplete.

        :param target_store: Empty isolated :class:`SqliteAnalysisReportStore`.
        :return: :class:`RestoreRehearsalResult`.
        :raises ReplicaError: If target is non-empty or remote validation fails.
        """
        if not target_store.is_empty_for_restore():
            raise ReplicaError("target_not_empty")
        actives, tombstones = self.read_all_envelopes()
        tombstone_gens = {rid: marker.generation for rid, marker in tombstones.items()}

        filtered_actives: list[ReplicaReportEnvelope] = []
        for envelope in actives:
            if envelope.report_id in tombstones:
                verify_restore_against_tombstones(envelope, tombstone_gens)
                continue
            filtered_actives.append(envelope)

        applied = target_store.restore_snapshot_batch(
            tombstones=[
                (marker.report_id, marker.generation, marker.deleted_at)
                for marker in tombstones.values()
            ],
            reports=[
                {
                    "report_id": envelope.report_id,
                    "generation": envelope.generation,
                    "origin": envelope.origin,
                    "run_id": envelope.run_id,
                    "archived_at": envelope.archived_at,
                    "created_at": envelope.created_at,
                    "payload_sha256": envelope.payload_sha256,
                    "report": envelope.report,
                    "identity": envelope.identity,
                    "dcf_revisions": envelope.dcf_revisions,
                }
                for envelope in filtered_actives
            ],
        )
        if not applied:
            raise ReplicaError("target_not_empty")
        restored_ids = [envelope.report_id for envelope in filtered_actives]

        return RestoreRehearsalResult(
            restored_report_ids=tuple(restored_ids),
            excluded_deleted_ids=tuple(sorted(tombstones)),
            tombstone_generations=tombstone_gens,
            watchlist_intents_created=len(target_store.list_intents()),
            replica_ops_created=len(target_store.list_replica_ops()),
        )


def get_replica_status(
    report_store: SqliteAnalysisReportStore,
    *,
    limit: int = DEFAULT_PAGE_SIZE,
) -> ReplicaStatusSummary:
    """Return content-free R2 replication status keeping local saves separate from sync.

    A locally saved report is only counted as ``synced`` when its latest replica
    operation is ``acked`` at the authoritative local generation.

    :param report_store: Private SQLite report store.
    :param limit: Maximum items to include (``1..200``).
    :return: :class:`ReplicaStatusSummary`.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise ReportStoreError("invalid_input")
    rows = report_store.list_replica_status_rows(limit=limit)
    counts: Counter[str] = Counter()
    items: list[ReplicaItemStatus] = []
    local_active = local_deleted = synced_count = pending_count = failed_count = 0
    for row in rows:
        if row.local_state == "active":
            local_active += 1
        elif row.local_state == "deleted":
            local_deleted += 1
        status_label = None if row.replica_status is None else row.replica_status.value
        counts[status_label or "none"] += 1
        synced = (
            row.replica_status is ReplicaOpStatus.ACKED
            and row.replica_generation == row.local_generation
        )
        if synced:
            synced_count += 1
        elif row.replica_status in {
            ReplicaOpStatus.PENDING,
            ReplicaOpStatus.CLAIMED,
            ReplicaOpStatus.RETRYABLE,
        }:
            pending_count += 1
        elif row.replica_status is ReplicaOpStatus.FAILED:
            failed_count += 1
        items.append(
            ReplicaItemStatus(
                report_id=row.report_id,
                local_state=row.local_state,
                local_generation=row.local_generation,
                op_id=row.op_id,
                op_type=None if row.op_type is None else row.op_type.value,
                replica_status=status_label,
                replica_generation=row.replica_generation,
                synced=synced,
                attempts=row.attempts,
                max_attempts=row.max_attempts,
                next_attempt_at=(
                    None if row.next_attempt_at is None else row.next_attempt_at.isoformat()
                ),
                last_error_code=row.last_error_code,
                updated_at=None if row.updated_at is None else row.updated_at.isoformat(),
                finished_at=None if row.finished_at is None else row.finished_at.isoformat(),
            )
        )
    return ReplicaStatusSummary(
        counts=dict(sorted(counts.items())),
        items=tuple(items),
        local_active_count=local_active,
        local_deleted_count=local_deleted,
        synced_count=synced_count,
        pending_count=pending_count,
        failed_count=failed_count,
    )


def load_report_replicator(values: Mapping[str, str] | None = None) -> ReportR2Adapter:
    """Create a :class:`ReportR2Adapter` from the existing server-side R2 configuration.

    :param values: Optional environment mapping; defaults to ``os.environ``.
    :return: Configured :class:`ReportR2Adapter` using ``R2_BUCKET``.
    """
    client, bucket = _load_r2_client_and_bucket(values)
    return ReportR2Adapter(client, bucket)


__all__ = [
    "DEFAULT_DRAIN_LIMIT",
    "DEFAULT_LEASE_SECONDS",
    "ENVELOPE_SCHEMA_VERSION",
    "MAX_DCF_REVISIONS",
    "MAX_ENVELOPE_BYTES",
    "REPORT_PREFIX",
    "REPLICA_LOCK_NAME",
    "RETRY_BACKOFF_SECONDS",
    "ReplicaDrainResult",
    "ReplicaEnvelope",
    "ReplicaError",
    "ReplicaItemStatus",
    "ReplicaReportEnvelope",
    "ReplicaStatusSummary",
    "ReplicaTombstone",
    "ReportR2Adapter",
    "RestoreRehearsalResult",
    "decode_replica_envelope",
    "encode_replica_envelope",
    "get_replica_status",
    "load_report_replicator",
    "report_object_key",
    "verify_restore_against_tombstones",
]
