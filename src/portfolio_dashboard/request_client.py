"""Write refresh requests and DCF assumption submissions to R2 or the local inbox and poll status.

Kept free of Streamlit and provider imports so the dashboard, the web app and tests can
exercise request validation, encoding and status transitions deterministically.
"""

import hashlib
import hmac
import json
import re
import secrets
import threading
from base64 import urlsafe_b64encode
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError

from portfolio_dashboard.backend.adhoc import (
    ADHOC_KINDS,
    ASSESSMENT_KIND,
    CONSENT_MISSING_TEXT,
    FACTS_UNAVAILABLE_TEXT,
    AdhocJob,
    AdhocStore,
    ArchivalGrant,
    ArchiveStatus,
    normalize_ticker,
    validate_archival_binding,
)
from portfolio_dashboard.backend.export import _write_atomic
from portfolio_dashboard.backend.wake import wake
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.fundamentals_cache import store_key
from portfolio_dashboard.scenario_codec import encode_document
from portfolio_dashboard.scenarios import ScenarioDocument
from portfolio_dashboard.snapshot_source import (
    _build_s3_client,
    _R2Settings,
    _read_local_object,
    validate_r2_settings,
)

REQUESTS_PREFIX = "inputs/requests/"
ASSUMPTIONS_PREFIX = "inputs/assumptions/"
STATUS_PREFIX = "data/status/"
ASSUMPTION_MAX_BYTES = 64 * 1024
POLL_INTERVAL_SECONDS = 10
POLL_TIMEOUT = timedelta(minutes=30)
BOOKING_REFRESH_WINDOW = timedelta(minutes=1)

VALID_KINDS = ("full", "company", "valuation")
_KEY_PATTERN = re.compile(r"[A-Za-z0-9._-]+")
# The form of ``secrets.token_urlsafe(32)``, so a client cannot choose a short session capability.
_CAPABILITY_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_MISSING_CODES = {"404", "NoSuchKey", "NotFound"}

CONFLICT_TEXT = "Annahmen wurden inzwischen geändert – bitte neu laden"
TIMEOUT_TEXT = "Status unbekannt – später neu laden"
NIGHTLY_NOTE = "Analysedaten aller Unternehmen werden nachts aktualisiert."
FULL_REFRESH_NOTE = "Depot, Watchlist, Märkte und Innerer Wert – dauert einige Minuten."
DEMO_DISABLED_NOTE = "Demo-Modus: Aktualisieren und Speichern sind deaktiviert."
DEMO_SAVE_DISABLED_NOTE = "Demo-Modus: Speichern ist deaktiviert."
REQUEST_ERROR_TEXT = "Auftrag konnte nicht an den Server gesendet werden."
PARTIAL_SAVE_ERROR_TEXT = (
    "Annahmen wurden hochgeladen, aber der Bewertungsauftrag konnte nicht "
    "gesendet werden – bitte später neu laden."
)
STATUS_ERROR_TEXT = "Auftragsstatus konnte nicht gelesen werden."


class RequestError(RuntimeError):
    """Safe German error raised when writing a request or reading its status fails."""


@dataclass(frozen=True, slots=True)
class PendingRequest:
    """In-flight backend request tracked in the user session."""

    id: str
    kind: str
    key: str | None
    submitted_at: datetime


@dataclass(frozen=True, slots=True)
class RequestStatusView:
    """User-facing interpretation of one status poll."""

    state: str
    label: str
    reason: str | None
    code: str | None
    is_final: bool
    should_reload: bool


def _normalize_request_id(request_id: str | None) -> str:
    """Return a canonical UUID4 string, generating one when omitted."""
    if request_id is None:
        return str(uuid4())
    if not isinstance(request_id, str):
        raise ValueError("Auftrags-ID ist keine gültige UUID4.")
    try:
        parsed = UUID(request_id)
    except ValueError:
        raise ValueError("Auftrags-ID ist keine gültige UUID4.") from None
    if parsed.version != 4 or str(parsed) != request_id:
        raise ValueError("Auftrags-ID ist keine gültige UUID4.")
    return request_id


def _validate_safe_key(value: object, label: str) -> str:
    """Restrict object path segments to the backend's safe character set."""
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or not _KEY_PATTERN.fullmatch(value)
    ):
        raise ValueError(f"Ungültiger {label}.")
    return value


def interpret_status(
    pending: PendingRequest,
    payload: Mapping[str, object] | None,
    now: datetime,
) -> RequestStatusView:
    """Translate a raw status JSON payload and elapsed time into UI state.

    :param pending: Pending request currently tracked in the session.
    :param payload: Decoded JSON object from ``data/status/<id>.json`` or ``None``.
    :param now: Current timezone-aware clock timestamp.
    :return: Interpreted status view with German display label and finality flags.
    """
    raw_status = payload.get("status") if isinstance(payload, Mapping) else None
    raw_reason = payload.get("reason") if isinstance(payload, Mapping) else None
    reason = raw_reason.strip() if isinstance(raw_reason, str) and raw_reason.strip() else None
    raw_code = payload.get("code") if isinstance(payload, Mapping) else None
    code = raw_code if isinstance(raw_code, str) else None

    if raw_status == "done":
        return RequestStatusView(
            state="done",
            label="fertig",
            reason=reason,
            code=code,
            is_final=True,
            should_reload=True,
        )
    if raw_status == "rejected" and code == "conflict":
        return RequestStatusView(
            state="conflict",
            label=CONFLICT_TEXT,
            reason=reason,
            code=code,
            is_final=True,
            should_reload=False,
        )
    if raw_status in ("failed", "rejected", "rate_limited"):
        label = f"fehlgeschlagen: {reason}" if reason else "fehlgeschlagen"
        return RequestStatusView(
            state="failed",
            label=label,
            reason=reason,
            code=code,
            is_final=True,
            should_reload=False,
        )
    if now.astimezone(UTC) - pending.submitted_at.astimezone(UTC) >= POLL_TIMEOUT:
        return RequestStatusView(
            state="timeout",
            label=TIMEOUT_TEXT,
            reason=None,
            code=None,
            is_final=True,
            should_reload=False,
        )
    if raw_status == "running":
        return RequestStatusView(
            state="running",
            label="läuft",
            reason=reason,
            code=code,
            is_final=False,
            should_reload=False,
        )
    return RequestStatusView(
        state="queued",
        label="wartet",
        reason=reason,
        code=code,
        is_final=False,
        should_reload=False,
    )


class RequestClient:
    """Minimal S3/R2 writer for ``inputs/`` and status reader for ``data/status/``."""

    def __init__(
        self,
        client: Any,
        bucket: str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Store the S3-compatible client, target bucket and reference clock."""
        self._client = client
        self._bucket = bucket
        self._clock = clock

    def now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _put_json(self, object_key: str, data: bytes) -> None:
        """Write UTF-8 JSON bytes to R2, translating transport errors safely."""
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=data,
                ContentType="application/json",
            )
        except (ClientError, BotoCoreError, OSError):
            raise RequestError(REQUEST_ERROR_TEXT) from None

    def _get_bytes(self, object_key: str) -> bytes | None:
        """Read one object from R2, or return ``None`` when it does not exist."""
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=object_key)
            with closing(response["Body"]) as body:
                return body.read()
        except ClientError as error:
            if error.response["Error"]["Code"] in _MISSING_CODES:
                return None
            raise RequestError(STATUS_ERROR_TEXT) from None
        except (BotoCoreError, OSError):
            raise RequestError(STATUS_ERROR_TEXT) from None

    def submit_refresh(
        self,
        kind: str,
        key: str | None = None,
        *,
        request_id: str | None = None,
    ) -> PendingRequest:
        """Upload one refresh request JSON under ``inputs/requests/<uuid4>.json``.

        :param kind: One of ``"full"``, ``"company"`` or ``"valuation"``.
        :param key: Verified company key when ``kind == "company"``, otherwise ``None``.
        :param request_id: Optional canonical UUID4 string (used to pair valuation runs).
        :return: ``PendingRequest`` describing the written object.
        """
        if kind not in VALID_KINDS:
            raise ValueError("Unbekannte Auftragsart.")
        if kind == "company":
            validated_key: str | None = _validate_safe_key(key, "Unternehmensschlüssel")
        elif key is not None:
            raise ValueError("Diese Auftragsart erwartet keinen Unternehmensschlüssel.")
        else:
            validated_key = None

        return self._submit_request(kind, validated_key, _normalize_request_id(request_id))

    def _submit_request(
        self, kind: str, key: str | None, request_id: str, *, after_booking: bool = False,
    ) -> PendingRequest:
        """File a validated request, optionally holding a local booking refresh for grouping."""
        submitted_at = self.now()
        body: dict[str, object] = {
            "id": request_id, "kind": kind, "key": key, "requested_at": submitted_at.isoformat(),
        }
        if after_booking:
            body["after_booking"] = True
        payload = json.dumps(body, allow_nan=False).encode("utf-8")
        self._put_json(f"{REQUESTS_PREFIX}{request_id}.json", payload)
        return PendingRequest(request_id, kind, key, submitted_at)

    def submit_assumptions(
        self,
        document: ScenarioDocument,
        *,
        base_revision: int,
        request_id: str | None = None,
    ) -> PendingRequest:
        """Upload a DCF assumption document and file a paired ``valuation`` request.

        :param document: Scenario document carrying the updated assumptions.
        :param base_revision: Revision the editor was opened with; must match ``document.revision``.
        :param request_id: Optional canonical UUID4 string for status correlation.
        :return: ``PendingRequest`` tracking the paired valuation job.
        """
        if type(base_revision) is not int or base_revision < 0:
            raise ValueError("base_revision muss eine nicht negative ganze Zahl sein.")
        if document.revision != base_revision:
            raise ValueError("Annahmen-Revision stimmt nicht mit base_revision überein.")

        identity_key = _validate_safe_key(
            store_key(document.originals.identity.data_key), "Wertpapier-Schlüssel"
        )
        normalized_id = _normalize_request_id(request_id)
        submitted_at = self.now()
        body = json.loads(encode_document(document))
        body["base_revision"] = base_revision
        body["id"] = normalized_id
        payload = json.dumps(body, allow_nan=False).encode("utf-8")
        if len(payload) > ASSUMPTION_MAX_BYTES:
            raise ValueError("Annahmen-Datei ist größer als 64 KiB.")

        # Write assumptions before the request so the backend never sees the request alone.
        assumption_key = f"{ASSUMPTIONS_PREFIX}{identity_key}/{submitted_at.isoformat()}.json"
        self._put_json(assumption_key, payload)
        try:
            return self.submit_refresh("valuation", request_id=normalized_id)
        except RequestError:
            raise RequestError(PARTIAL_SAVE_ERROR_TEXT) from None

    def read_status(self, request_id: str) -> dict[str, object] | None:
        """Read ``data/status/<id>.json`` or return ``None`` if absent or unreadable.

        :param request_id: Canonical UUID4 request identifier.
        :return: Decoded status mapping, or ``None`` when no status object exists yet.
        """
        raw = self._get_bytes(f"{STATUS_PREFIX}{_normalize_request_id(request_id)}.json")
        if raw is None:
            return None
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return decoded if isinstance(decoded, dict) else None


class LocalRequestClient(RequestClient):
    """Write to ``DEPOT_INPUTS_DIR`` and read the status mirrored into the snapshot directory."""

    def __init__(
        self,
        inputs_dir: Path,
        snapshot_dir: Path,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Store both directories, which stand for ``inputs/`` and ``data/`` of the bucket."""
        super().__init__(None, "", clock=clock)
        self._inputs = inputs_dir.expanduser().resolve()
        self._snapshot = snapshot_dir.expanduser().resolve()
        self._lock = threading.Lock()

    def _put_json(self, object_key: str, data: bytes) -> None:
        """Write one input file atomically, so ``poll`` never reads half of it."""
        try:
            _write_atomic(self._inputs / object_key.removeprefix("inputs/"), data)
        except OSError:
            raise RequestError(REQUEST_ERROR_TEXT) from None
        # Assumptions wait for the request that follows them.
        if object_key.startswith(REQUESTS_PREFIX):
            wake("poll")

    def _get_bytes(self, object_key: str) -> bytes | None:
        """Read one file of the snapshot directory, or return ``None`` when it does not exist."""
        return _read_local_object(self._snapshot, object_key.removeprefix("data/"))

    def _pending(
        self, kind: str, key: str | None, *, booking_at: datetime | None = None,
    ) -> PendingRequest | None:
        """Find a filed request, checking its collection window when sharing a booking refresh."""
        directory = self._inputs / "requests"
        for path in directory.glob("*.json"):
            try:
                body = json.loads(_read_local_object(directory, path.name))
                if (body["kind"], body["key"]) == (kind, key):
                    submitted_at = datetime.fromisoformat(body["requested_at"])
                    if booking_at is not None and (
                        body.get("after_booking") is not True
                        or submitted_at.tzinfo is None
                        or not timedelta(0) <= booking_at - submitted_at < BOOKING_REFRESH_WINDOW
                    ):
                        continue
                    return PendingRequest(_normalize_request_id(path.stem), kind, key, submitted_at)
            except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
                continue  # Just finished, or a foreign file that ``poll`` rejects.
        return None

    def submit_refresh(
        self,
        kind: str,
        key: str | None = None,
        *,
        request_id: str | None = None,
    ) -> PendingRequest:
        """File a refresh request, or return the pending one of the same kind and key.

        :param kind: One of ``VALID_KINDS``.
        :param key: Verified company key when ``kind == "company"``, otherwise ``None``.
        :param request_id: UUID4 of paired assumptions; such a request is never merged with another.
        :return: ``PendingRequest`` describing the new or reused file.
        """
        # Two devices may ask at the same time; only one of them may write.
        with self._lock:
            pending = self._pending(kind, key) if request_id is None else None
            return pending or super().submit_refresh(kind, key, request_id=request_id)

    def submit_booking_refresh(self) -> tuple[PendingRequest, bool]:
        """File a full refresh or join a booking request whose collection window is open.

        :return: The pending request and whether it was already in the inbox.
        """
        with self._lock:
            pending = self._pending("full", None, booking_at=self.now())
            if pending is not None:
                return pending, True
            return self._submit_request("full", None, str(uuid4()), after_booking=True), False


def bind_adhoc_capability(capability: str | None, account_id: str) -> str | None:
    """Derive a store capability scoped to the verified account, preserving invalid inputs for validation."""
    if capability is None or not _CAPABILITY_PATTERN.fullmatch(capability):
        return capability
    binding = hmac.digest(capability.encode("ascii"), f"hosted-adhoc:{account_id}".encode(), "sha256")
    return urlsafe_b64encode(binding).decode("ascii").rstrip("=")


def _session_hash(capability: str) -> str:
    """Return what the ad-hoc files store instead of the session capability."""
    return hashlib.sha256(capability.encode("utf-8")).hexdigest()


class AdhocRequestClient:
    """File ad-hoc requests and disclose their state and result to the originating session only.

    Local only: unlike ``RequestClient`` it never writes to R2 (#153).
    """

    def __init__(self, store: AdhocStore) -> None:
        """Store the file store of the ad-hoc requests."""
        self._store = store
        self._lock = threading.Lock()

    def submit(
        self, kind: str, ticker: str, capability: str | None = None, *,
        facts_id: str | None = None, consent: bool | None = None,
        archival_owner_ref: str | None = None,
        archival_notice_version: int | None = None,
    ) -> tuple[AdhocJob, str]:
        """File a request, or return the pending one of this session, kind, ticker and facts.

        :param kind: One of ``ADHOC_KINDS`` or ``ASSESSMENT_KIND``.
        :param ticker: Ticker as typed; it is normalized.
        :param capability: Capability of the session, ``None`` for its first request.
        :param facts_id: Assessment only: the finished ``facts`` request of this session.
        :param consent: Assessment only: ``True`` after the owner agreed to this one run.
        :param archival_owner_ref: Optional server-derived owner digest authorizing archival.
        :param archival_notice_version: Version of the acknowledged archival notice when archiving.
        :return: The job and the session capability, which is new if none was passed.
        :raises ValueError: With a German message if the request is not allowed.
        """
        assessment = kind == ASSESSMENT_KIND
        want_archival = archival_owner_ref is not None or archival_notice_version is not None
        if not assessment and (
            kind not in ADHOC_KINDS or facts_id is not None or consent is not None or want_archival
        ):
            raise ValueError("Unbekannte Auftragsart.")
        ticker = normalize_ticker(ticker)
        if assessment:
            if consent is not True:
                raise ValueError(CONSENT_MISSING_TEXT)
            if want_archival:
                archival_owner_ref, archival_notice_version = validate_archival_binding(
                    archival_owner_ref, archival_notice_version,
                )
            facts = self.owned(facts_id or "", capability)
            if facts is None or (facts.kind, facts.ticker) != ("facts", ticker) or self._store.result(facts.id) is None:
                raise ValueError(FACTS_UNAVAILABLE_TEXT)
        if capability is None:
            capability = secrets.token_urlsafe(32)
        elif not _CAPABILITY_PATTERN.fullmatch(capability):
            raise ValueError("Ungültiger Sitzungsschlüssel.")
        session = _session_hash(capability)

        def matches_archival(candidate: AdhocJob) -> bool:
            """Keep archived and temporary pending jobs strictly separated."""
            grant = self._store.archival_grant(candidate.id)
            if not want_archival:
                return grant is None
            return (
                grant is not None
                and grant.notice_version == archival_notice_version
                and hmac.compare_digest(grant.owner_ref, archival_owner_ref)
            )

        # Two requests of one session may arrive at once; only one of them may write.
        with self._lock:
            try:
                job = next(
                    (job for job in self._store.pending()
                     if (job.session, job.kind, job.ticker, job.facts_id) == (session, kind, ticker, facts_id)
                     and matches_archival(job)),
                    None,
                ) or self._store.add(
                    kind, ticker, session,
                    facts_id=facts_id, consent=assessment,
                    archival_owner_ref=archival_owner_ref,
                    archival_notice_version=archival_notice_version,
                )
            except OSError:
                raise RequestError(REQUEST_ERROR_TEXT) from None
        return job, capability

    def owned(self, request_id: str, capability: str | None) -> AdhocJob | None:
        """Return the unexpired job if the capability is the one of its session.

        :param request_id: Request identifier.
        :param capability: Capability of the asking session.
        :return: The job, or ``None`` if this session has no such unexpired request.
        """
        job = self._store.job(request_id)
        if job is None or capability is None or not hmac.compare_digest(job.session, _session_hash(capability)):
            return None
        return job

    def status(self, request_id: str, capability: str | None) -> RequestStatusView | None:
        """Interpret the state of a request.

        :param request_id: Request identifier.
        :param capability: Capability of the asking session.
        :return: The state, or ``None`` if this session has no such unexpired request.
        """
        job = self.owned(request_id, capability)
        if job is None:
            return None
        now = self._store.now()
        # Submitted "now": the browser decides when to give up, as with refresh requests.
        pending = PendingRequest(job.id, job.kind, job.ticker, now)
        return interpret_status(pending, self._store.status(job.id), now)

    def result(self, request_id: str, capability: str | None) -> dict[str, object] | None:
        """Return the result of a finished request.

        :param request_id: Request identifier.
        :param capability: Capability of the asking session.
        :return: The result, or ``None`` if this session has none.
        """
        job = self.owned(request_id, capability)
        return None if job is None else self._store.result(job.id)

    def archival_grant(
        self, request_id: str, capability: str | None, *, expected_owner_ref: str | None = None,
    ) -> ArchivalGrant | None:
        """Return the server-side archival grant for an owned unexpired assessment job."""
        job = self.owned(request_id, capability)
        if job is None:
            return None
        return self._store.archival_grant(job.id, expected_owner_ref=expected_owner_ref)

    def archive_status(self, request_id: str, capability: str | None) -> ArchiveStatus | None:
        """Return the content-free archival status for an owned unexpired assessment job."""
        job = self.owned(request_id, capability)
        if job is None:
            return None
        return self._store.archive_status(job.id)

    def cleanup(self) -> None:
        """Delete expired ad-hoc files."""
        self._store.cleanup()


def build_r2_request_client(settings: object) -> RequestClient:
    """Validate ``[r2]`` secrets and return a cached ``RequestClient``."""
    return _r2_request_client(validate_r2_settings(settings))


@lru_cache(maxsize=4)
def _r2_request_client(config: _R2Settings) -> RequestClient:
    """Reuse the S3 client for one validated R2 configuration."""
    try:
        client = _build_s3_client(config)
    except (BotoCoreError, ValueError):
        raise ConfigurationError("Produktivkonfiguration ungültig: r2.") from None
    return RequestClient(client, config.bucket)
