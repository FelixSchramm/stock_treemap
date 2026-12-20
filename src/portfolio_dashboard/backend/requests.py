"""Validate and process refresh requests from R2 and the optional local inbox."""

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

from . import store
from .daily import new_run, run_steps
from .export import _write_atomic
from .lock import backend_lock
from .r2 import Publisher, load_publisher
from .settings import load_settings

_INBOX = "inputs/requests/"
_REJECTED = "inputs/rejected/"
_STATUS = "data/status/"
_MAX_BYTES = 4096
_RETENTION = timedelta(days=7)
_BERLIN = ZoneInfo("Europe/Berlin")
_STEPS = {
    "full": ("depot-watchlist", "markets", "valuation"),
    "company": ("analysis-data", "analysis-results"),
    "valuation": ("valuation",),
}
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MISSING = {"404", "NoSuchKey", "NotFound"}


class _Rejected(ValueError):
    """Validation failure with a reason safe to expose to the app."""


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


@dataclass(frozen=True)
class _Request:
    """A validated request with a normalized ordering timestamp."""

    kind: str
    key: str | None
    requested_at: datetime


def _parse(raw: bytes, request_id: str, db) -> _Request:
    """Check the wire format and allow only registered company keys."""
    if len(raw) > _MAX_BYTES:
        raise _Rejected("Auftrag ist größer als 4 KiB.")
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise _Rejected("Auftrag enthält ungültiges JSON.") from None
    if not isinstance(body, dict) or body.keys() != {"id", "kind", "key", "requested_at"}:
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
    try:
        stamp = datetime.fromisoformat(body["requested_at"])
        if stamp.tzinfo is None:
            raise ValueError
        requested_at = stamp.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        raise _Rejected("Auftragszeitpunkt braucht ein ISO-Datum mit Zeitzone.") from None
    return _Request(kind, key, requested_at)


@dataclass(frozen=True)
class _Entry:
    """An inbox filename and its source."""

    name: str
    local: bool
    size: int = 0


@dataclass
class _Files:
    """Inbox operations and publication to R2 and the optional status mirror."""

    publisher: Publisher
    db_path: Path
    local_root: int | None
    local_requests: int | None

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

    def read(self, entry: _Entry) -> bytes:
        """Bound reads and refuse to follow local links or open special files."""
        if not entry.local:
            if entry.size > _MAX_BYTES:
                raise _Rejected("Auftrag ist größer als 4 KiB.")
            try:
                return self.publisher._get(_INBOX + entry.name, _MAX_BYTES)
            except ClientError as error:
                if error.response["Error"]["Code"] in _MISSING:
                    raise FileNotFoundError from None
                raise
        info = os.stat(entry.name, dir_fd=self.local_requests, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise _Rejected("Auftrag ist keine reguläre Datei.")
        fd = os.open(
            entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.local_requests,
        )
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise _Rejected("Auftrag ist keine reguläre Datei.")
            return source.read(_MAX_BYTES + 1)

    def remove(self, entry: _Entry, rejected_as: str | None = None) -> None:
        """Delete a processed input or move it to the quarantine."""
        if not entry.local:
            key = _INBOX + entry.name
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
        try:
            if rejected_as is None:
                os.unlink(entry.name, dir_fd=self.local_requests)
            else:
                try:
                    os.mkdir("rejected", mode=0o700, dir_fd=self.local_root)
                except FileExistsError:
                    pass
                target = os.open("rejected", _DIR_FLAGS, dir_fd=self.local_root)
                try:
                    os.replace(entry.name, rejected_as, src_dir_fd=self.local_requests, dst_dir_fd=target)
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


def _scan(db, files: _Files, now: datetime):
    """Collect valid pending requests and finish any interrupted queue cleanup."""
    by_id: dict[str, list[_Entry]] = {}
    for entry in files.entries():
        request_id = _uuid_name(entry.name) or str(uuid5(NAMESPACE_URL, f"{entry.local}:{entry.name!a}"))
        by_id.setdefault(request_id, []).append(entry)

    pending = {}
    for request_id, entries in by_id.items():
        receipt = db.execute("SELECT * FROM request_queue WHERE id = ?", (request_id,)).fetchone()
        if receipt is not None and (receipt["run_id"] or receipt["finished_at"]):
            run = store.get_run(db, receipt["run_id"]) if receipt["run_id"] else None
            if run is not None and receipt["finished_at"] is None:
                finished = now.isoformat()
                run = replace(run, finished_at=now, status="failed", error="Aktualisierung wurde unterbrochen.")
                with db:
                    store.upsert_run(db, run)
                    db.execute("UPDATE request_queue SET finished_at = ? WHERE run_id = ?", (finished, run.id))
                receipt = dict(receipt, finished_at=finished)
            _finish(files, request_id, entries, receipt, run)
            continue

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
                requests.add(_parse(raw, request_id, db))
            if not available:
                continue
            if len(requests) != 1:
                raise _Rejected("Mehrere Aufträge verwenden dieselbe ID.")
        except _Rejected as error:
            files.status(request_id, "rejected", finished_at=now.isoformat(), reason=str(error))
            for entry in entries:
                files.remove(entry, f"{request_id}.json")
            continue

        request, = requests
        queued_at = receipt["queued_at"] if receipt else now.isoformat()
        with db:
            db.execute(
                "INSERT OR IGNORE INTO request_queue (id, kind, queued_at) VALUES (?, ?, ?)",
                (request_id, request.kind, queued_at),
            )
        files.status(request_id, "queued", queued_at=queued_at)
        pending[request_id] = (request, available, queued_at)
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
        run = run_steps(
            db, files.db_path, run, _STEPS[oldest.kind], settings_loader=load_settings,
            clock=clock, only=oldest.key,
            publish=lambda conn, path, _day: files.publisher.publish_snapshot(conn, path),
        )

    finished_at = (clock().astimezone(UTC) if run is not None else started).isoformat()
    with db:
        db.executemany("UPDATE request_queue SET finished_at = ? WHERE id = ?",
                       ((finished_at, request_id) for request_id in group))
    for request_id, (entries, queued_at) in group.items():
        _finish(files, request_id, entries, {"queued_at": queued_at, "finished_at": finished_at}, run)
    return run is not None and run.status == "failed"


def check_stale_data(db, day: date) -> None:
    """Provide the daily hook for the stale-data check implemented in #202."""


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
    """Poll under the shared lock and return immediately when another command owns it."""
    with ExitStack() as stack:
        try:
            stack.enter_context(backend_lock(db_path))
        except TimeoutError:
            return 0
        publisher = load_publisher()
        db = stack.enter_context(closing(store.open_store(db_path)))
        root = _open_local(stack, inputs_dir) if inputs_dir is not None else None
        requests = _open_local(stack, "requests", parent=root) if root is not None else None
        files = _Files(publisher, db_path, root, requests)
        now = clock().astimezone(UTC)
        _check_once(db, now)
        failed = _dispatch(db, files, _scan(db, files, now), clock)
        cutoff = now - _RETENTION
        files.prune(cutoff)
        with db:
            db.execute("DELETE FROM request_queue WHERE COALESCE(finished_at, queued_at) < ?",
                       (cutoff.isoformat(),))
        return int(failed)
