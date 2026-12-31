"""Local-only envelopes and atomic files of ad-hoc requests (#153).

``<DEPOT_INPUTS_DIR>/adhoc/`` holds ``requests/``, ``status/`` and ``results/`` with one
``<uuid4>.json`` each. The ordinary poller reads only ``requests/`` and ``assumptions/``
beside this folder, and nothing here reaches R2, the Sheet or a database. A request
records the SHA-256 of its session capability, never the capability itself, and counts
as absent 24 hours after it was filed. Wire format: ``docs/ADHOC_ANALYSIS.md``.
"""

import hmac
import json
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from portfolio_dashboard.backend.export import _write_atomic
from portfolio_dashboard.backend.wake import wake
from portfolio_dashboard.snapshot_source import _read_local_object

ADHOC_KINDS = ("facts",)  # Needs only a ticker.
ASSESSMENT_KIND = "assessment"  # Model assessment of finished facts (#155); needs their id and consent.
ADHOC_LIFETIME = timedelta(hours=24)
REPORT_STATES = ("running", "done", "failed", "rejected")
ARCHIVE_STATES = ("saved", "unsaved", "deleted")
_HEX32 = re.compile(r"[0-9a-f]{32}")
# Why the facts worker (#340) blocks a DCF: code in the facts -> German reason.
DCF_BLOCKS = {
    "issuer_bank": "Für Banken ist der DCF-Rechner nicht geeignet.",
    "issuer_insurer": "Für Versicherer ist der DCF-Rechner nicht geeignet.",
    "issuer_reit": "Für Immobiliengesellschaften (REITs) ist der DCF-Rechner nicht geeignet.",
    "issuer_kind_unknown": "Die Branche ist unbekannt oder gehört zum Finanzsektor, deshalb gibt es keinen DCF.",
    "listing_adr": "Für ADRs ist der DCF-Rechner nicht geeignet.",
    "listing_adr_possible": "Der Emittent sitzt nicht nachweislich in den USA; das Listing kann ein ADR sein.",
    "identity_unconfirmed": "Emittentenart und Aktienform sind nicht bestätigt, deshalb gibt es keinen inneren Wert.",
}
# Why an assessment is refused, before it is filed and again by the runner.
CONSENT_MISSING_TEXT = "Die Zustimmung zur Modell-Einschätzung fehlt."
FACTS_UNAVAILABLE_TEXT = "Die zugehörigen Fakten sind für diese Sitzung nicht verfügbar."
ARCHIVAL_NOTICE_VERSION = 1
ARCHIVAL_NOTICE_MISSING_TEXT = "Der Hinweis zur dauerhaften Archivierung wurde nicht bestätigt."
_FINAL_STATES = ("done", "failed", "rejected")
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,9}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
# A file of this store, or the temporary file an interrupted write left behind.
_OWN_FILE = re.compile(rf"({_UUID4})\.json|\.({_UUID4})\.json\.[^.]+\.tmp")


def normalize_ticker(value: str) -> str:
    """Trim and upper-case a ticker symbol.

    :param value: Ticker as typed.
    :return: One to ten characters ``A-Z 0-9 . -`` starting with a letter or digit.
    :raises ValueError: If the symbol does not have this form.
    """
    # Checked first, because upper-casing turns some non-ASCII letters into ASCII ones.
    ticker = value.strip().upper() if value.isascii() else ""
    if not _TICKER.fullmatch(ticker):
        raise ValueError("Ungültiges Börsenkürzel.")
    return ticker


def validate_archival_binding(owner_ref: str | None, notice_version: int | None) -> tuple[str, int]:
    """Validate a server-derived owner binding and archival notice version.

    :param owner_ref: Domain-separated SHA-256 hex digest of ``(issuer, subject)``.
    :param notice_version: Exact integer version of the acknowledged archival notice.
    :return: Validated ``(owner_ref, notice_version)`` pair.
    :raises ValueError: If either value is missing or malformed.
    """
    if not isinstance(owner_ref, str) or not _SHA256.fullmatch(owner_ref):
        raise ValueError("Ungültige Besitzerbindung für Archivierung.")
    if type(notice_version) is not int or notice_version != ARCHIVAL_NOTICE_VERSION:
        raise ValueError(ARCHIVAL_NOTICE_MISSING_TEXT)
    return owner_ref, notice_version


@dataclass(frozen=True, slots=True)
class ArchivalGrant:
    """Server-side authorization binding an assessment job to report archival.

    Stored separately under ``archival/<job.id>.json`` so ``requests/<job.id>.json``
    keeps its existing schema and raw provider subjects are never written.
    """

    id: str
    session: str = field(repr=False)
    ticker: str
    facts_id: str
    owner_ref: str = field(repr=False)
    archival_notice: bool
    notice_version: int
    granted_at: datetime


@dataclass(frozen=True, slots=True)
class ArchiveStatus:
    """Content-free archival state recorded beside an unexpired assessment job.

    Lives under ``archive_status/<job.id>.json`` and expires together with the job;
    never stores report payloads, prompts, tokens or raw statements.
    """

    id: str
    state: str
    report_id: str | None
    code: str | None
    reason: str | None
    attempts: int
    retryable: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AdhocJob:
    """One filed request; ``session`` is the SHA-256 of its session capability.

    Only an assessment has ``facts_id``, the request whose facts it reads, and ``consent``.
    """

    id: str
    kind: str
    ticker: str
    requested_at: datetime
    session: str = field(repr=False)
    facts_id: str | None = None
    consent: bool = False


class AdhocStore:
    """Files of the ad-hoc requests, shared by the web app and its local consumer."""

    def __init__(self, inputs_dir: Path, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        """Keep the folder ``adhoc`` of the backend inbox and the reference clock."""
        self._root = inputs_dir.expanduser().resolve() / "adhoc"
        self._clock = clock

    @property
    def root(self) -> Path:
        """Return the folder of the ad-hoc files; it exists once a request was filed."""
        return self._root

    def now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _write(self, folder: str, request_id: str, body: Mapping[str, object]) -> None:
        """Write one file atomically into a folder only the owner can open."""
        data = json.dumps(body, allow_nan=False).encode("utf-8")
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = self._root / folder
        directory.mkdir(mode=0o700, exist_ok=True)
        _write_atomic(directory / f"{request_id}.json", data)

    def _delete(self, folder: str, request_id: str) -> None:
        """Remove one file of this store if present (best-effort rollback)."""
        if not re.fullmatch(_UUID4, request_id):
            return
        try:
            (self._root / folder / f"{request_id}.json").unlink()
        except FileNotFoundError:
            return

    def _read(self, folder: str, request_id: str) -> dict[str, object] | None:
        """Read the JSON object of one request, or ``None`` if absent or unusable."""
        if not re.fullmatch(_UUID4, request_id):
            return None
        raw = _read_local_object(self._root / folder, f"{request_id}.json")
        if raw is None:
            return None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return body if isinstance(body, dict) and body.get("id") == request_id else None

    def _filed(self, request_id: str) -> AdhocJob | None:
        """Read one well-formed request record, whatever its age."""
        body = self._read("requests", request_id)
        if body is None:
            return None
        assessment = body.get("kind") == ASSESSMENT_KIND
        if body.keys() != {
            "id", "kind", "ticker", "requested_at", "session", *(("facts_id", "consent") if assessment else ()),
        }:
            return None
        kind, ticker, session = body["kind"], body["ticker"], body["session"]
        facts_id, consent = body.get("facts_id"), body.get("consent", False)
        try:
            requested_at = datetime.fromisoformat(body["requested_at"])
            if (
                requested_at.tzinfo is None or not (assessment or kind in ADHOC_KINDS)
                or normalize_ticker(ticker) != ticker or not _SHA256.fullmatch(session)
                or assessment and not (re.fullmatch(_UUID4, facts_id) and isinstance(consent, bool))
            ):
                return None
        except (AttributeError, TypeError, ValueError):
            return None
        return AdhocJob(request_id, kind, ticker, requested_at, session, facts_id, consent)

    def job(self, request_id: str) -> AdhocJob | None:
        """Return one request that has not expired.

        :param request_id: Canonical UUID4 of the request.
        :return: The job, or ``None`` if unknown, malformed or 24 hours old.
        """
        job = self._filed(request_id)
        return job if job is not None and self.now() - job.requested_at < ADHOC_LIFETIME else None

    def add(
        self, kind: str, ticker: str, session: str, *,
        facts_id: str | None = None, consent: bool = False,
        archival_owner_ref: str | None = None,
        archival_notice_version: int | None = None,
    ) -> AdhocJob:
        """File a new request.

        :param kind: One of ``ADHOC_KINDS`` or ``ASSESSMENT_KIND``.
        :param ticker: Normalized ticker, see ``normalize_ticker``.
        :param session: SHA-256 hex digest of the session capability.
        :param facts_id: Assessment only: the ``facts`` request whose result the model may read.
        :param consent: Assessment only: whether the owner agreed to this one model run.
        :param archival_owner_ref: Optional server-derived owner digest authorizing archival.
        :param archival_notice_version: Version of the acknowledged archival notice when archiving.
        :return: The filed job.
        """
        want_archival = archival_owner_ref is not None or archival_notice_version is not None
        if want_archival:
            if (
                kind != ASSESSMENT_KIND or consent is not True
                or not isinstance(facts_id, str) or not re.fullmatch(_UUID4, facts_id)
            ):
                raise ValueError("Archivierung ist nur für zugestimmte Einschätzungen zulässig.")
            owner_ref, notice_version = validate_archival_binding(
                archival_owner_ref, archival_notice_version,
            )
        job = AdhocJob(str(uuid4()), kind, ticker, self.now(), session, facts_id, consent)
        if want_archival:
            # Write the grant before the request file and wake signal so workers never
            # observe a job before its server-side archival authorization is durable.
            self._write("archival", job.id, {
                "id": job.id,
                "session": session,
                "ticker": ticker,
                "facts_id": facts_id,
                "owner_ref": owner_ref,
                "archival_notice": True,
                "notice_version": notice_version,
                "granted_at": job.requested_at.isoformat(),
            })
        try:
            self._write("requests", job.id, {
                "id": job.id, "kind": kind, "ticker": ticker,
                "requested_at": job.requested_at.isoformat(), "session": session,
                **({"facts_id": facts_id, "consent": consent} if kind == ASSESSMENT_KIND else {}),
            })
        except OSError:
            if want_archival:
                self._delete("archival", job.id)
            raise
        wake("adhoc")
        return job

    def archival_grant(
        self, request_id: str, *, expected_owner_ref: str | None = None,
    ) -> ArchivalGrant | None:
        """Return the verified server-side archival grant bound to an unexpired job.

        :param request_id: Canonical UUID4 of the assessment request.
        :param expected_owner_ref: Optional server-derived digest the grant must match.
        :return: Verified ``ArchivalGrant``, or ``None`` if absent, expired or mismatched.
        """
        job = self.job(request_id)
        if job is None or job.kind != ASSESSMENT_KIND or job.consent is not True:
            return None
        body = self._read("archival", request_id)
        if body is None or body.keys() != {
            "id", "session", "ticker", "facts_id", "owner_ref",
            "archival_notice", "notice_version", "granted_at",
        }:
            return None
        session, ticker, facts_id = body["session"], body["ticker"], body["facts_id"]
        owner_ref, notice_version = body["owner_ref"], body["notice_version"]
        if (
            body["id"] != job.id
            or not isinstance(session, str) or not hmac.compare_digest(session, job.session)
            or ticker != job.ticker
            or facts_id != job.facts_id
            or body["archival_notice"] is not True
            or type(notice_version) is not int or notice_version != ARCHIVAL_NOTICE_VERSION
            or not isinstance(owner_ref, str) or not _SHA256.fullmatch(owner_ref)
            or not isinstance(body["granted_at"], str)
        ):
            return None
        if expected_owner_ref is not None and (
            not _SHA256.fullmatch(expected_owner_ref)
            or not hmac.compare_digest(owner_ref, expected_owner_ref)
        ):
            return None
        try:
            granted_at = datetime.fromisoformat(body["granted_at"])
        except ValueError:
            return None
        if granted_at.tzinfo is None:
            return None
        return ArchivalGrant(
            job.id, session, ticker, facts_id, owner_ref, True, notice_version,
            granted_at.astimezone(UTC),
        )

    def jobs(self) -> list[AdhocJob]:
        """Return the unexpired requests, oldest first."""
        jobs = (self.job(path.stem) for path in (self._root / "requests").glob("*.json"))
        return sorted((job for job in jobs if job is not None), key=lambda job: (job.requested_at, job.id))

    def pending(self) -> list[AdhocJob]:
        """Return the unexpired requests without a final status, oldest first."""
        return [
            job for job in self.jobs()
            if (self._read("status", job.id) or {}).get("status") not in _FINAL_STATES
        ]

    def status(self, request_id: str) -> dict[str, object] | None:
        """Return what the consumer reported for an unexpired request, or ``None``."""
        return None if self.job(request_id) is None else self._read("status", request_id)

    def result(self, request_id: str) -> dict[str, object] | None:
        """Return the result of an unexpired request once it is reported as ``done``."""
        if (self.status(request_id) or {}).get("status") != "done":
            return None
        result = (self._read("results", request_id) or {}).get("result")
        return result if isinstance(result, dict) else None

    def report(
        self, request_id: str, status: str, *, reason: str | None = None, code: str | None = None,
    ) -> bool:
        """Consumer side: publish the state of a request.

        :param request_id: Canonical UUID4 of the request.
        :param status: One of ``REPORT_STATES``.
        :param reason: German text the owner may read.
        :param code: Stable failure code.
        :return: False if the request is unknown or expired; then nothing is written.
        """
        if status not in REPORT_STATES:
            raise ValueError("Unbekannter Auftragsstatus.")
        if self.job(request_id) is None:
            return False
        extra = {name: value for name, value in (("reason", reason), ("code", code)) if value}
        self._write("status", request_id, {"id": request_id, "status": status, **extra})
        return True

    def finish(self, request_id: str, result: Mapping[str, object]) -> bool:
        """Consumer side: store the result, then report ``done``.

        :param request_id: Canonical UUID4 of the request.
        :param result: JSON-ready result without NaN.
        :return: False if the request is unknown or expired; then nothing is written.
        """
        if self.job(request_id) is None:
            return False
        self._write("results", request_id, {"id": request_id, "result": dict(result)})
        return self.report(request_id, "done")

    def record_archive_status(
        self,
        request_id: str,
        state: str,
        *,
        report_id: str | None = None,
        code: str | None = None,
        reason: str | None = None,
        attempts: int = 1,
        retryable: bool = False,
    ) -> bool:
        """Record the content-free archival outcome for an unexpired assessment job.

        :param request_id: Canonical UUID4 of the assessment request.
        :param state: One of ``ARCHIVE_STATES``.
        :param report_id: Opaque 32-char hex report ID when known (required for ``saved``).
        :param code: Stable short error code when ``unsaved``.
        :param reason: Safe German status message when ``unsaved``.
        :param attempts: Positive archival attempt counter.
        :param retryable: Whether a later bounded recovery pass may retry.
        :return: ``False`` if the job is unknown or expired; then nothing is written.
        """
        if state not in ARCHIVE_STATES:
            raise ValueError("Unbekannter Archivierungsstatus.")
        if type(attempts) is not int or attempts < 1:
            raise ValueError("Ungültige Anzahl von Archivierungsversuchen.")
        if not isinstance(retryable, bool):
            raise ValueError("retryable muss ein Wahrheitswert sein.")
        if state == "saved" and (not isinstance(report_id, str) or not _HEX32.fullmatch(report_id)):
            raise ValueError("Ungültige Berichts-ID.")
        if report_id is not None and (not isinstance(report_id, str) or not _HEX32.fullmatch(report_id)):
            raise ValueError("Ungültige Berichts-ID.")
        job = self.job(request_id)
        if job is None or job.kind != ASSESSMENT_KIND:
            return False
        self._write("archive_status", request_id, {
            "id": request_id,
            "state": state,
            "report_id": report_id,
            "code": code if isinstance(code, str) and code else None,
            "reason": reason if isinstance(reason, str) and reason else None,
            "attempts": attempts,
            "retryable": retryable,
            "updated_at": self.now().isoformat(),
        })
        return True

    def archive_status(self, request_id: str) -> ArchiveStatus | None:
        """Return the recorded archival state for an unexpired job, or ``None``."""
        job = self.job(request_id)
        if job is None or job.kind != ASSESSMENT_KIND:
            return None
        body = self._read("archive_status", request_id)
        if body is None or body.keys() != {
            "id", "state", "report_id", "code", "reason", "attempts", "retryable", "updated_at",
        }:
            return None
        state, report_id = body["state"], body["report_id"]
        code, reason = body["code"], body["reason"]
        attempts, retryable = body["attempts"], body["retryable"]
        if (
            state not in ARCHIVE_STATES
            or type(attempts) is not int or attempts < 1
            or not isinstance(retryable, bool)
            or (state == "saved" and (not isinstance(report_id, str) or not _HEX32.fullmatch(report_id)))
            or (report_id is not None and (not isinstance(report_id, str) or not _HEX32.fullmatch(report_id)))
            or (code is not None and not isinstance(code, str))
            or (reason is not None and not isinstance(reason, str))
            or not isinstance(body["updated_at"], str)
        ):
            return None
        try:
            updated_at = datetime.fromisoformat(body["updated_at"])
        except ValueError:
            return None
        if updated_at.tzinfo is None:
            return None
        return ArchiveStatus(
            job.id, state, report_id, code, reason, attempts, retryable, updated_at.astimezone(UTC),
        )

    def cleanup(self) -> None:
        """Delete expired files of this store; other files and links stay.

        A file expires with its request record; without a usable record, 24 hours
        after it was last written.
        """
        cutoff = self.now() - ADHOC_LIFETIME
        # Requests last: their age decides about the other folders.
        for folder in ("status", "results", "archive_status", "archival", "requests"):
            for path in (self._root / folder).glob("*"):
                match = _OWN_FILE.fullmatch(path.name)
                if match is None:
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    job = self._filed(match[1] or match[2])
                    born = job.requested_at if job else datetime.fromtimestamp(info.st_mtime, UTC)
                    if born <= cutoff:
                        path.unlink()
                except FileNotFoundError:
                    continue
