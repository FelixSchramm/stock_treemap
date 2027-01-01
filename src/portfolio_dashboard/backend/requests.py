"""Validate and process refresh requests from R2 and the optional local inbox."""

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from botocore.exceptions import ClientError

from portfolio_dashboard.fundamentals_cache import store_key
from portfolio_dashboard.fundamentals_config import (
    FundamentalSubjects,
    load_fundamental_subjects,
)
from portfolio_dashboard.private_store import PrivateDatabase, PrivateStorageError
from portfolio_dashboard.request_client import BOOKING_REFRESH_WINDOW
from portfolio_dashboard.scenario_codec import decode_document, encode_document
from portfolio_dashboard.scenarios import (
    ScenarioConflict,
    ScenarioDocument,
    ScenarioRepository,
)

from . import alerts, store
from .daily import new_run, run_steps
from .export import _write_atomic, write_run_status
from .lock import backend_lock
from .metrics import (
    parse_utc_timestamp,
    record_request_rate_limited,
    record_request_started,
    record_run,
)
from .r2 import Publisher, load_publisher
from .settings import load_settings
from .wake import wake

_INBOX = "inputs/requests/"
_ASSUMPTIONS = "inputs/assumptions/"
_REJECTED = "inputs/rejected/"
_STATUS = "data/status/"
_MAX_BYTES = 4096
_ASSUMPTION_MAX_BYTES = 64 * 1024
_ASSUMPTION_OVERSIZED = "Annahmen-Datei ist größer als 64 KiB."
_RETENTION = timedelta(days=7)
# Longer than most live runs, so a request filed during one starts right after it.
_LOCK_WAIT_SECONDS = 120
_BERLIN = ZoneInfo("Europe/Berlin")
_STEPS = {
    "full": ("depot-watchlist", "depot-performance", "depot-risk", "markets", "valuation"),
    "company": ("analysis-data", "analysis-results"),
    "valuation": ("valuation",),
}
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MISSING = {"404", "NoSuchKey", "NotFound"}


class _Rejected(ValueError):
    """Validation failure with a reason and optional code safe to expose to the app."""

    def __init__(self, reason: str, code: str | None = None, request_id: str | None = None) -> None:
        """Store the public reason, optional rejection code and validated request ID."""
        super().__init__(reason)
        self.code = code
        self.request_id = request_id


def _uuid_name(name: str, *, v4_only: bool = True) -> str | None:
    """Extract a canonical UUID from a flat JSON filename."""
    if len(name) != 41 or not name.endswith(".json"):
        return None
    try:
        value = UUID(name[:-5])
    except ValueError:
        return None
    if name == f"{value}.json" and (value.version == 4 or not v4_only and value.version == 5):
        return str(value)
    return None


def _unique_fields(pairs: list[tuple]) -> dict:
    """Reject ambiguous JSON objects with repeated field names."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _no_constant(value: str) -> None:
    """Reject non-standard NaN and Infinity JSON constants."""
    raise ValueError


def _iso_utc(value: object, message: str, *, code: str | None = None) -> datetime:
    """Parse a timezone-aware ISO 8601 timestamp and normalize it to UTC."""
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise _Rejected(message, code=code) from None


def _assumption_path(rel: str) -> tuple[str, datetime]:
    """Validate `<identity key>/<ISO time>.json` and return key and UTC timestamp."""
    parts = rel.split("/")
    if len(parts) != 2:
        raise _Rejected("Dateipfad der Annahmen entspricht nicht <Identität>/<ISO-Zeit>.json.", code="invalid")
    identity_key, name = parts
    if (
        not identity_key or identity_key in {".", ".."}
        or not re.fullmatch(r"[A-Za-z0-9._-]+", identity_key)
        or not name.endswith(".json")
    ):
        raise _Rejected("Dateipfad der Annahmen entspricht nicht <Identität>/<ISO-Zeit>.json.", code="invalid")
    stamp = _iso_utc(
        name[:-5], "Dateiname der Annahmen braucht einen ISO-Zeitpunkt mit Zeitzone.", code="invalid",
    )
    return identity_key, stamp


@dataclass(frozen=True)
class _Assumption:
    """A decoded assumption submission awaiting identity and revision checks."""

    request_id: str | None
    identity_key: str
    base_revision: int
    document: ScenarioDocument
    requested_at: datetime


def _parse_assumption(raw: bytes, identity_key: str, requested_at: datetime) -> _Assumption:
    """Validate the assumption envelope and decode the embedded ScenarioDocument."""
    if len(raw) > _ASSUMPTION_MAX_BYTES:
        raise _Rejected(_ASSUMPTION_OVERSIZED, code="invalid")
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise _Rejected("Annahmen-Datei enthält ungültiges JSON.", code="invalid") from None
    if type(body) is not dict:
        raise _Rejected("Annahmen-Datei hat ungültige Felder.", code="invalid")
    if body.keys() not in ({"version", "document", "base_revision"}, {"id", "version", "document", "base_revision"}):
        raise _Rejected("Annahmen-Datei hat ungültige Felder.", code="invalid")
    request_id = None
    if "id" in body:
        raw_id = body["id"]
        if type(raw_id) is not str or _uuid_name(f"{raw_id}.json") != raw_id:
            raise _Rejected("Annahmen-ID ist keine gültige UUID4.", code="invalid")
        request_id = raw_id
    base_revision = body["base_revision"]
    if type(base_revision) is not int or base_revision < 0:
        raise _Rejected("base_revision muss eine nicht negative ganze Zahl sein.", code="invalid", request_id=request_id)
    try:
        encoded = json.dumps({"version": body["version"], "document": body["document"]}, allow_nan=False)
        document = decode_document(encoded)
    except (PrivateStorageError, TypeError, ValueError, RecursionError):
        raise _Rejected(
            "Annahmen-Datei enthält kein gültiges Szenario-Dokument.", code="invalid", request_id=request_id,
        ) from None
    if document.revision != base_revision:
        raise _Rejected(
            "Annahmen-Revision stimmt nicht mit base_revision überein.", code="invalid", request_id=request_id,
        )
    return _Assumption(request_id, identity_key, base_revision, document, requested_at)


_SAME_REQUESTED_AT = object()


@dataclass(frozen=True)
class _Request:
    """A validated request with a normalized ordering timestamp."""

    kind: str
    key: str | None
    requested_at: datetime
    metric_requested_at: object = _SAME_REQUESTED_AT
    after_booking: bool = False


def _parse(raw: bytes, request_id: str, db, *, local: bool = False) -> _Request:
    """Check the wire format and allow only registered company keys."""
    if len(raw) > _MAX_BYTES:
        raise _Rejected("Auftrag ist größer als 4 KiB.")
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise _Rejected("Auftrag enthält ungültiges JSON.") from None
    required = {"id", "kind", "key", "requested_at"}
    if not isinstance(body, dict) or body.keys() not in (required, required | {"after_booking"}):
        raise _Rejected("Auftrag hat ungültige Felder.")
    if body["id"] != request_id:
        raise _Rejected("Auftrags-ID stimmt nicht mit dem Dateinamen überein.")
    kind, key = body["kind"], body["key"]
    if not isinstance(kind, str) or kind not in _STEPS:
        raise _Rejected("Unbekannte Auftragsart.")
    if kind == "company":
        if (
            not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", key)
            or store.get_company(db, key) is None
        ):
            raise _Rejected("Unbekannter Unternehmensschlüssel.")
    elif key is not None:
        raise _Rejected("Diese Auftragsart erwartet keinen Unternehmensschlüssel.")
    after_booking = "after_booking" in body
    if after_booking and (not local or kind != "full" or body["after_booking"] is not True):
        raise _Rejected("Auftrag hat ungültige Felder.")
    requested_at = _iso_utc(
        body["requested_at"], "Auftragszeitpunkt braucht ein ISO-Datum mit Zeitzone.",
    )
    return _Request(kind, key, requested_at, after_booking=after_booking)


@dataclass(frozen=True)
class _Entry:
    """An inbox filename and its source."""

    name: str
    local: bool
    size: int = 0
    prefix: str = _INBOX
    rel: str | None = None
    dir_fd: int | None = None
    is_dir: bool = False


@dataclass
class _Files:
    """Inbox operations and publication to R2 and the optional status mirror."""

    publisher: Publisher
    db_path: Path
    local_root: int | None
    local_requests: int | None
    local_assumptions: int | None = None

    def entries(self) -> Iterator[_Entry]:
        """Enumerate both sources, skipping local temporary writes."""
        for item in self.publisher._list(_INBOX):
            name = item["Key"].removeprefix(_INBOX)
            if name:
                yield _Entry(name, False, item["Size"])
        if self.local_requests is not None:
            for name in sorted(os.listdir(self.local_requests)):
                if name.endswith(".json"):
                    yield _Entry(name, True)

    def assumption_entries(self, stack: ExitStack) -> Iterator[_Entry]:
        """Enumerate assumption submissions without following local symlinks."""
        for item in self.publisher._list(_ASSUMPTIONS):
            rel = item["Key"].removeprefix(_ASSUMPTIONS)
            if rel:
                yield _Entry(rel, False, item["Size"], prefix=_ASSUMPTIONS, rel=rel)
        if self.local_assumptions is None:
            return
        for top in sorted(os.listdir(self.local_assumptions)):
            try:
                sub_fd = os.open(top, _DIR_FLAGS, dir_fd=self.local_assumptions)
            except FileNotFoundError:
                continue
            except OSError:
                try:
                    info = os.stat(top, dir_fd=self.local_assumptions, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if top.endswith(".json") or stat.S_ISLNK(info.st_mode):
                    yield _Entry(top, True, prefix=_ASSUMPTIONS, rel=top, dir_fd=self.local_assumptions)
                continue
            stack.callback(os.close, sub_fd)
            for name in sorted(os.listdir(sub_fd)):
                try:
                    info = os.stat(name, dir_fd=sub_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if name.endswith(".json") or stat.S_ISLNK(info.st_mode):
                    yield _Entry(
                        name, True, prefix=_ASSUMPTIONS, rel=f"{top}/{name}",
                        dir_fd=sub_fd, is_dir=stat.S_ISDIR(info.st_mode),
                    )

    def read(self, entry: _Entry, *, max_bytes: int = _MAX_BYTES, oversized: str = "Auftrag ist größer als 4 KiB.") -> bytes:
        """Bound reads and refuse to follow local links or open special files."""
        code = "invalid" if entry.prefix == _ASSUMPTIONS else None
        if entry.is_dir:
            raise _Rejected("Annahmen-Datei ist keine reguläre Datei.", code=code)
        if not entry.local:
            if entry.size > max_bytes:
                raise _Rejected(oversized, code=code)
            key = entry.prefix + (entry.rel if entry.rel is not None else entry.name)
            try:
                return self.publisher._get(key, max_bytes)
            except ClientError as error:
                if error.response["Error"]["Code"] in _MISSING:
                    raise FileNotFoundError from None
                raise
        src_fd = entry.dir_fd if entry.dir_fd is not None else self.local_requests
        info = os.stat(entry.name, dir_fd=src_fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            message = "Annahmen-Datei ist keine reguläre Datei." if code else "Auftrag ist keine reguläre Datei."
            raise _Rejected(message, code=code)
        fd = os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src_fd)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                message = "Annahmen-Datei ist keine reguläre Datei." if code else "Auftrag ist keine reguläre Datei."
                raise _Rejected(message, code=code)
            return source.read(max_bytes + 1)

    def remove(self, entry: _Entry, rejected_as: str | None = None) -> None:
        """Delete a processed input or move it to the quarantine."""
        if not entry.local:
            key = entry.prefix + (entry.rel if entry.rel is not None else entry.name)
            client, bucket = self.publisher.client, self.publisher.bucket
            if rejected_as is not None:
                try:
                    client.copy_object(
                        Bucket=bucket, Key=_REJECTED + rejected_as,
                        CopySource={"Bucket": bucket, "Key": key},
                    )
                except ClientError as error:
                    if error.response["Error"]["Code"] not in _MISSING:
                        raise
                    return
            client.delete_object(Bucket=bucket, Key=key)
            return
        if entry.is_dir:
            return
        src_fd = entry.dir_fd if entry.dir_fd is not None else self.local_requests
        try:
            if rejected_as is None:
                os.unlink(entry.name, dir_fd=src_fd)
            else:
                try:
                    os.mkdir("rejected", mode=0o700, dir_fd=self.local_root)
                except FileExistsError:
                    pass
                target = os.open("rejected", _DIR_FLAGS, dir_fd=self.local_root)
                try:
                    os.replace(entry.name, rejected_as, src_dir_fd=src_fd, dst_dir_fd=target)
                finally:
                    os.close(target)
        except FileNotFoundError:
            pass

    def _mirror_dir(self) -> Path | None:
        """Return the backend-owned status directory if the mirror is enabled."""
        if self.publisher.mirror is None:
            return None
        directory = self.publisher.mirror / "status"
        if directory.is_symlink():
            raise ValueError("Invalid status mirror directory")
        return directory

    def status(self, request_id: str, status: str, **fields) -> None:
        """Publish the same status bytes to each enabled destination."""
        name = f"{request_id}.json"
        data = json.dumps({"id": request_id, "status": status, **fields}).encode("utf-8")
        self.publisher._put(_STATUS + name, data, ContentType="application/json")
        directory = self._mirror_dir()
        if directory is not None:
            target = directory / name
            if target == self.db_path:
                raise ValueError("Status mirror would overwrite the master database")
            _write_atomic(target, data)

    def prune(self, cutoff: datetime) -> None:
        """Remove only managed status files older than the retention window."""
        expired = [
            item["Key"] for item in self.publisher._list(_STATUS)
            if _uuid_name(item["Key"].removeprefix(_STATUS), v4_only=False)
            and item["LastModified"] < cutoff
        ]
        for key in expired:
            self.publisher.client.delete_object(Bucket=self.publisher.bucket, Key=key)
        directory = self._mirror_dir()
        if directory is not None:
            for file in directory.glob("*.json"):
                info = file.lstat()
                if (
                    _uuid_name(file.name, v4_only=False) and stat.S_ISREG(info.st_mode)
                    and file != self.db_path and info.st_mtime < cutoff.timestamp()
                ):
                    file.unlink()


def _finish(files: _Files, request_id: str, entries: list[_Entry], receipt, run: store.Run | None) -> None:
    """Remove inputs only after both status destinations have acknowledged the result."""
    fields = {"queued_at": receipt["queued_at"], "finished_at": receipt["finished_at"]}
    if run is None:
        status = "rate_limited"
        fields["reason"] = "Tageslimit für vollständige Aktualisierungen erreicht."
    else:
        status = "failed" if run.status == "failed" else "done"
        fields.update(started_at=run.started_at.isoformat(), run_id=run.id)
        if run.error:
            fields["reason"] = run.error
    files.status(request_id, status, **fields)
    for entry in entries:
        files.remove(entry)


def _reject_entries(
    files: _Files, status_id: str, entries: list[_Entry], error: _Rejected, now: datetime,
) -> None:
    """Publish rejection status with optional code and quarantine the input files."""
    extra = {"code": error.code} if error.code is not None else {}
    files.status(status_id, "rejected", finished_at=now.isoformat(), reason=str(error), **extra)
    for entry in entries:
        files.remove(entry, f"{status_id}.json")


def _load_subjects() -> tuple[dict[str, object], str | None]:
    """Load verified fundamental subjects keyed by opaque store key."""
    settings = load_settings()
    path = settings.app_config.source.fundamentals_file
    owners = load_fundamental_subjects(path) if path else FundamentalSubjects()
    return (
        {store_key(subject.fetch_key): subject for subject in owners.subjects},
        settings.app_config.private_data_dir,
    )


def _protected_receipt(db, status_id: str) -> bool:
    """Return whether a queue receipt already owns status_id."""
    return db.execute(
        "SELECT 1 FROM request_queue WHERE id = ?", (status_id,),
    ).fetchone() is not None


def _rejection_id(status_id: str, entry_fallback: str, parsed: _Assumption) -> str:
    """Return a deterministic rejection status ID that cannot overwrite status_id."""
    if entry_fallback != status_id:
        return entry_fallback
    digest = hashlib.sha256(encode_document(parsed.document).encode("utf-8")).hexdigest()
    return str(uuid5(NAMESPACE_URL, f"assumptions-rejected:{entry_fallback}:{parsed.base_revision}:{digest}"))


def _reject_items(
    files: _Files,
    status_id: str,
    items: list[tuple[_Entry, str, _Assumption]],
    error: _Rejected,
    now: datetime,
) -> None:
    """Reject assumption items under non-colliding IDs so status_id stays intact."""
    for entry, entry_fallback, parsed in items:
        _reject_entries(files, _rejection_id(status_id, entry_fallback, parsed), [entry], error, now)


def _scan_assumptions(
    db, files: _Files, now: datetime, stack: ExitStack,
) -> tuple[dict[str, tuple[datetime, str, list[_Entry]]], dict[str, list[_Entry]], set[str]]:
    """Validate and apply assumption submissions, keeping entries until final status delivery."""
    grouped: dict[str, list[tuple[_Entry, str, _Assumption]]] = {}
    rejected_ids: set[str] = set()
    # Caller's ExitStack keeps local dir_fds alive until _finish removes completed entries.
    for entry in files.assumption_entries(stack):
        rel = entry.rel if entry.rel is not None else entry.name
        fallback_id = str(uuid5(NAMESPACE_URL, f"assumptions:{entry.local}:{rel!a}"))
        raw: bytes | None = None
        try:
            identity_key, requested_at = _assumption_path(rel)
            try:
                raw = files.read(entry, max_bytes=_ASSUMPTION_MAX_BYTES, oversized=_ASSUMPTION_OVERSIZED)
            except FileNotFoundError:
                continue
            parsed = _parse_assumption(raw, identity_key, requested_at)
        except _Rejected as error:
            if error.request_id is not None and not _protected_receipt(db, error.request_id):
                _reject_entries(files, error.request_id, [entry], error, now)
                rejected_ids.add(error.request_id)
            else:
                target_id = fallback_id
                if _protected_receipt(db, fallback_id):
                    digest = hashlib.sha256(raw if raw is not None else str(error).encode("utf-8")).hexdigest()
                    target_id = str(uuid5(NAMESPACE_URL, f"assumptions-rejected:{fallback_id}:{digest}"))
                _reject_entries(files, target_id, [entry], error, now)
            continue
        status_id = parsed.request_id or fallback_id
        grouped.setdefault(status_id, []).append((entry, fallback_id, parsed))

    accepted: dict[str, tuple[datetime, str, list[_Entry]]] = {}
    replays: dict[str, list[_Entry]] = {}
    if not grouped:
        return accepted, replays, rejected_ids

    subjects_cache: tuple[dict[str, object], str | None] | None = None
    repository: ScenarioRepository | None = None
    ordered = sorted(
        grouped.items(),
        key=lambda item: (min(p.requested_at for _, _, p in item[1]), item[0]),
    )
    for status_id, items in ordered:
        entries = [entry for entry, _, _ in items]
        if status_id in rejected_ids:
            for entry, entry_fallback, _ in items:
                files.remove(entry, f"{entry_fallback}.json")
            continue
        receipt = db.execute("SELECT * FROM request_queue WHERE id = ?", (status_id,)).fetchone()
        if receipt is not None and receipt["kind"] != "valuation":
            error = _Rejected("Annahmen-ID gehört bereits zu einer anderen Auftragsart.", code="invalid")
            _reject_items(files, status_id, items, error, now)
            continue
        unique = {(p.identity_key, p.base_revision, p.document) for _, _, p in items}
        if len(unique) != 1:
            error = _Rejected("Mehrere Annahmen-Dateien verwenden dieselbe ID.", code="invalid")
            if receipt is not None:
                _reject_items(files, status_id, items, error, now)
            else:
                _reject_entries(files, status_id, entries, error, now)
                rejected_ids.add(status_id)
            continue
        parsed = items[0][2]
        settled = receipt is not None and bool(receipt["run_id"] or receipt["finished_at"])

        if subjects_cache is None:
            subjects_cache = _load_subjects()
        subjects, directory = subjects_cache
        subject = subjects.get(parsed.identity_key)
        try:
            if subject is None:
                raise _Rejected("Unbekannte Wertpapier-Identität.", code="unknown_identity")
            if store_key(parsed.document.originals.identity.data_key) != parsed.identity_key:
                raise _Rejected("Annahmen-Identität stimmt nicht mit dem Pfad überein.", code="invalid")
            if directory is None:
                raise PrivateStorageError("path")
            if repository is None:
                repository = ScenarioRepository(PrivateDatabase.for_backend(directory))
            try:
                if settled:
                    matched = repository.verify_receipt(
                        status_id,
                        subject.identity,
                        parsed.document,
                        base_revision=parsed.base_revision,
                    )
                else:
                    matched = repository.submit(
                        status_id,
                        subject.identity,
                        parsed.document,
                        base_revision=parsed.base_revision,
                    )
            except ScenarioConflict:
                raise _Rejected(
                    "Konflikt: Gespeicherte Revision stimmt nicht mit base_revision überein.",
                    code="conflict",
                ) from None
            except PrivateStorageError:
                raise
            except ValueError:
                raise _Rejected("Annahmen-Version oder Änderungszeitpunkt ist ungültig.", code="invalid") from None
        except _Rejected as error:
            if receipt is not None:
                _reject_items(files, status_id, items, error, now)
            else:
                _reject_entries(files, status_id, entries, error, now)
                rejected_ids.add(status_id)
            continue

        if settled:
            # Retry final status delivery only when a matching private receipt owns this run.
            if matched is not None and receipt["run_id"]:
                replays[status_id] = entries
            else:
                for entry in entries:
                    files.remove(entry)
            continue

        if receipt is not None:
            accepted[status_id] = (parsed.requested_at, receipt["queued_at"], entries)
            continue

        queued_at = now.isoformat()
        with db:
            db.execute(
                "INSERT OR IGNORE INTO request_queue (id, kind, queued_at, requested_at) "
                "VALUES (?, 'valuation', ?, ?)",
                (status_id, queued_at, parsed.requested_at.astimezone(UTC).isoformat()),
            )
        accepted[status_id] = (parsed.requested_at, queued_at, entries)
    return accepted, replays, rejected_ids


def _scan(
    db, files: _Files, now: datetime,
    accepted_assumptions: dict[str, tuple[datetime, str, list[_Entry]]] | None = None,
    replay_assumptions: dict[str, list[_Entry]] | None = None,
    rejected_assumption_ids: set[str] | None = None,
):
    """Collect valid pending requests and finish any interrupted queue cleanup."""
    accepted_assumptions = accepted_assumptions or {}
    replay_assumptions = replay_assumptions or {}
    rejected_assumption_ids = rejected_assumption_ids or set()
    by_id: dict[str, list[_Entry]] = {}
    for entry in files.entries():
        request_id = _uuid_name(entry.name) or str(uuid5(NAMESPACE_URL, f"{entry.local}:{entry.name!a}"))
        by_id.setdefault(request_id, []).append(entry)

    pending = {}
    for request_id in dict.fromkeys((*by_id, *replay_assumptions)):
        entries = by_id.get(request_id, [])
        assumption_entries = replay_assumptions.get(request_id, [])
        if request_id in rejected_assumption_ids:
            for entry in entries:
                files.remove(entry)
            continue
        receipt = db.execute("SELECT * FROM request_queue WHERE id = ?", (request_id,)).fetchone()
        if receipt is not None and (receipt["run_id"] or receipt["finished_at"]):
            run = store.get_run(db, receipt["run_id"]) if receipt["run_id"] else None
            if run is not None and receipt["finished_at"] is None:
                finished = now.isoformat()
                run = replace(run, finished_at=now, status="failed", error="Aktualisierung wurde unterbrochen.")
                with db:
                    store.upsert_run(db, run)
                    db.execute("UPDATE request_queue SET finished_at = ? WHERE run_id = ?", (finished, run.id))
                write_run_status(run)
                record_run(run)
                receipt = dict(receipt, finished_at=finished)
            _finish(files, request_id, entries + assumption_entries, receipt, run)
            continue
        if not entries:
            continue

        queued_valuation = request_id in accepted_assumptions or (
            receipt is not None and receipt["kind"] == "valuation"
        )
        available = []
        try:
            requests = set()
            for entry in entries:
                if _uuid_name(entry.name) is None:
                    raise _Rejected("Dateiname ist keine UUID4 mit Endung .json.")
                try:
                    raw = files.read(entry)
                except FileNotFoundError:
                    continue
                available.append(entry)
                requests.add(_parse(raw, request_id, db, local=entry.local))
            if not available:
                continue
            if len(requests) != 1:
                raise _Rejected("Mehrere Aufträge verwenden dieselbe ID.")
        except _Rejected as error:
            if queued_valuation:
                for entry in entries:
                    files.remove(entry)
                continue
            _reject_entries(files, request_id, entries, error, now)
            continue

        request, = requests
        if queued_valuation and (request.kind != "valuation" or request.key is not None):
            for entry in entries:
                files.remove(entry)
            continue
        queued_at = receipt["queued_at"] if receipt else now.isoformat()
        with db:
            db.execute(
                "INSERT OR IGNORE INTO request_queue (id, kind, queued_at, requested_at) "
                "VALUES (?, ?, ?, ?)",
                (request_id, request.kind, queued_at, request.requested_at.astimezone(UTC).isoformat()),
            )
        files.status(request_id, "queued", queued_at=queued_at)
        if request.after_booking and (
            now - min(request.requested_at, datetime.fromisoformat(queued_at)) < BOOKING_REFRESH_WINDOW
        ):
            # A run could read the journal immediately, before the next booking has joined.
            continue
        pending_entries = available + (
            accepted_assumptions[request_id][2] if request_id in accepted_assumptions else []
        )
        pending[request_id] = (request, pending_entries, queued_at)
    for request_id, (requested_at, queued_at, assumption_entries) in accepted_assumptions.items():
        if request_id not in pending:
            files.status(request_id, "queued", queued_at=queued_at)
            pending[request_id] = (_Request("valuation", None, requested_at), assumption_entries, queued_at)
    for row in db.execute(
        "SELECT id, queued_at, requested_at FROM request_queue "
        "WHERE kind = 'valuation' AND run_id IS NULL AND finished_at IS NULL "
        "ORDER BY queued_at, id"
    ).fetchall():
        request_id = row["id"]
        if request_id in pending or request_id in rejected_assumption_ids:
            continue
        # Recover enqueued valuations even if their input object is already gone.
        raw_requested = row["requested_at"]
        parsed_requested = parse_utc_timestamp(raw_requested)
        ordering_at = parsed_requested or datetime.fromisoformat(row["queued_at"]).astimezone(UTC)
        files.status(request_id, "queued", queued_at=row["queued_at"])
        pending[request_id] = (
            _Request(
                "valuation",
                None,
                ordering_at,
                metric_requested_at=parsed_requested if parsed_requested is not None else raw_requested,
            ),
            [],
            row["queued_at"],
        )
    return pending


def _full_limit_reached(db, started: datetime) -> bool:
    """Count distinct full runs started within today's Berlin day, including failures."""
    day = started.astimezone(_BERLIN).date()
    bounds = [
        datetime.combine(bound, time.min, tzinfo=_BERLIN).astimezone(UTC).isoformat()
        for bound in (day, day + timedelta(days=1))
    ]
    return db.execute(
        """SELECT COUNT(DISTINCT r.id) FROM request_queue q JOIN runs r ON r.id = q.run_id
           WHERE q.kind = 'full' AND r.started_at >= ? AND r.started_at < ?""", bounds,
    ).fetchone()[0] >= 6


def _dispatch(db, files: _Files, pending: dict, clock: Callable[[], datetime]) -> bool:
    """Run only the oldest request and merge all pending requests for its kind and key."""
    if not pending:
        return False
    oldest_id = min(pending, key=lambda rid: (pending[rid][0].requested_at, rid))
    oldest = pending[oldest_id][0]
    group = {
        request_id: (entries, queued_at)
        for request_id, (request, entries, queued_at) in pending.items()
        if (request.kind, request.key) == (oldest.kind, oldest.key)
    }
    started = clock().astimezone(UTC)
    run = None
    if oldest.kind != "full" or not _full_limit_reached(db, started):
        run = new_run("request", started)
        for request_id, (_, queued_at) in group.items():
            files.status(request_id, "running", queued_at=queued_at,
                         started_at=started.isoformat(), run_id=run.id)
        with db:
            store.upsert_run(db, run)
            db.executemany("UPDATE request_queue SET run_id = ? WHERE id = ?",
                           ((run.id, request_id) for request_id in group))
        for request_id, (_, queued_at) in group.items():
            request = pending[request_id][0]
            record_request_started(
                kind=request.kind,
                requested_at=(
                    request.requested_at
                    if request.metric_requested_at is _SAME_REQUESTED_AT
                    else request.metric_requested_at
                ),
                queued_at=queued_at,
                started_at=started,
            )
        run = run_steps(
            db, files.db_path, run, _STEPS[oldest.kind], settings_loader=load_settings,
            clock=clock, only=oldest.key,
            publish=lambda conn, path, _day: files.publisher.publish_snapshot(conn, path),
        )

    finished_at = (clock().astimezone(UTC) if run is not None else started).isoformat()
    with db:
        db.executemany("UPDATE request_queue SET finished_at = ? WHERE id = ?",
                       ((finished_at, request_id) for request_id in group))
    if run is None:
        record_request_rate_limited(kind=oldest.kind, count=len(group))
    for request_id, (entries, queued_at) in group.items():
        _finish(files, request_id, entries, {"queued_at": queued_at, "finished_at": finished_at}, run)
    return run is not None and run.status == "failed"


def check_stale_data(db, day: date) -> None:
    """Alert once via Telegram when no successful daily run followed the last trading day."""
    alerts.check_stale_data(db, day)


def _check_once(db, now: datetime) -> None:
    """Invoke the hook once per Berlin day from 09:00 onwards."""
    local = now.astimezone(_BERLIN)
    day = local.date()
    kind = "stale_check"
    if local.hour < 9 or store.get_alert(db, kind, day) is not None:
        return
    check_stale_data(db, day)
    with db:
        db.execute("DELETE FROM alerts WHERE kind = ?", (kind,))
        store.upsert_alert(db, store.Alert(kind, day))


def _open_local(stack: ExitStack, path: Path | str, *, parent: int | None = None) -> int | None:
    """Open and pin a local directory without following a final symlink."""
    try:
        fd = os.open(path, _DIR_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        return None
    stack.callback(os.close, fd)
    return fd


def run_poll(
    db_path: Path, inputs_dir: Path | None = None, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Poll under the shared lock.

    When another command owns the lock, wait for it a while if a local request is there, otherwise
    return immediately; the timer tries again.
    """
    waiting = inputs_dir is not None and any((inputs_dir / "requests").glob("*.json"))
    with ExitStack() as stack:
        try:
            stack.enter_context(backend_lock(db_path, wait_seconds=_LOCK_WAIT_SECONDS if waiting else 0))
        except TimeoutError:
            return 0
        publisher = load_publisher()
        db = stack.enter_context(closing(store.open_store(db_path)))
        root = _open_local(stack, inputs_dir) if inputs_dir is not None else None
        requests = _open_local(stack, "requests", parent=root) if root is not None else None
        assumptions = _open_local(stack, "assumptions", parent=root) if root is not None else None
        files = _Files(publisher, db_path, root, requests, assumptions)
        now = clock().astimezone(UTC)
        _check_once(db, now)
        accepted_assumptions, replay_assumptions, rejected_assumption_ids = _scan_assumptions(
            db, files, now, stack,
        )
        pending = _scan(db, files, now, accepted_assumptions, replay_assumptions, rejected_assumption_ids)
        failed = _dispatch(db, files, pending, clock)
        if len({(request.kind, request.key) for request, _, _ in pending.values()}) > 1:
            # Only the oldest kind ran. The next run takes the next one, and the lock is free in between.
            wake("poll")
        cutoff = now - _RETENTION
        files.prune(cutoff)
        with db:
            db.execute("DELETE FROM request_queue WHERE COALESCE(finished_at, queued_at) < ?",
                       (cutoff.isoformat(),))
        return int(failed)
