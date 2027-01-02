"""Private journal snapshots, durable R2 uploads and owner-operated restores."""

import gzip
import os
import re
import sqlite3
import stat
import zlib
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.r2 import Publisher, load_publisher
from portfolio_dashboard.config import ConfigurationError

from .database import (
    JournalDbError,
    _check_location,
    _is_private,
    open_current_journal,
    open_journal,
)

_PREFIX = "backup/journal/"
_MAGIC = b"JOURNAL-BACKUP\x01"
_NONCE_SIZE = 12
_STAMP = "%Y%m%dT%H%M%S%fZ"
_NAME = re.compile(r"journal-([0-9]{8}T[0-9]{12}Z)-[0-9a-f]{32}\.sqlite\.gz\.enc")
_PENDING = ".pending"


class BackupError(Exception):
    """Fixed diagnostic code suitable for owner-facing output."""


@dataclass(frozen=True, slots=True)
class BackupStatus:
    """Read-only summary of local uploaded and pending backup envelopes."""

    last_uploaded_at: datetime | None
    pending_count: int


def read_backup_status(path: Path) -> BackupStatus:
    """Inspect ``<db>.backups/`` without creating directories or contacting R2.

    :param path: Configured private journal database path.
    :return: Latest confirmed upload timestamp in UTC and number of pending files.
    :raises BackupError: The backup directory exists with unsafe permissions or links.
    """
    spool = path.with_name(path.name + ".backups")
    if not spool.exists() and not spool.is_symlink():
        return BackupStatus(last_uploaded_at=None, pending_count=0)
    with _private_parent(spool / "upload.lock") as directory:
        last_uploaded: datetime | None = None
        pending = 0
        for entry in os.listdir(directory):
            stripped = entry.removesuffix(_PENDING)
            if stripped != entry and _NAME.fullmatch(stripped):
                pending += 1
            elif match := _NAME.fullmatch(entry):
                try:
                    stamp = datetime.strptime(match[1], _STAMP).replace(tzinfo=UTC)
                except ValueError:
                    continue
                if last_uploaded is None or stamp > last_uploaded:
                    last_uploaded = stamp
        return BackupStatus(last_uploaded_at=last_uploaded, pending_count=pending)


@contextmanager
def _private_parent(path: Path, *, forbidden_bits: int = 0o077) -> Iterator[int]:
    """Anchor operations to a verified private directory outside published paths."""
    try:
        if not path.is_absolute() or path.parent != path.parent.resolve() or path.name in {"", ".."}:
            raise BackupError("backup_location")
        _check_location(path)
    except (JournalDbError, RuntimeError):  # resolve() reports a symlink loop as RuntimeError.
        raise BackupError("backup_location") from None
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not _is_private(info, forbidden_bits) or not os.path.samestat(info, path.parent.lstat()):
            raise BackupError("backup_location")
        yield fd
    finally:
        os.close(fd)


def _write_new(directory: int, name: str, data: bytes) -> None:
    """Publish complete mode-0600 bytes under a new name and sync the directory entry."""
    temp = f".journal-{uuid4().hex}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.link(temp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    finally:
        os.unlink(temp, dir_fd=directory)
    os.fsync(directory)


def _read_file(path: Path | str, *, directory: int | None = None, limit: int = -1) -> bytes:
    """Read a regular file, requiring owner-only access for keys and queued copies."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or (
            directory is not None and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)
        ):
            raise OSError("Invalid backup file")
        return file.read(limit)


def create_key(path: Path) -> None:
    """Create a new raw 256-bit AES key without replacing any file."""
    with _private_parent(path, forbidden_bits=0o022) as directory:
        try:
            _write_new(directory, path.name, AESGCM.generate_key(bit_length=256))
        except FileExistsError:
            raise BackupError("backup_key_exists") from None


def _load_key() -> AESGCM:
    """Require a configured, private 32-byte key before any R2 access."""
    setting = os.environ.get("JOURNAL_BACKUP_KEY_FILE", "")
    if not setting:
        raise BackupError("backup_key_missing")
    path = Path(setting)
    try:
        with _private_parent(path, forbidden_bits=0o022) as directory:
            key = _read_file(path.name, directory=directory, limit=33)
    except FileNotFoundError:
        raise BackupError("backup_key_missing") from None
    except (OSError, ValueError, BackupError):
        raise BackupError("backup_key_invalid") from None
    if len(key) != 32:
        raise BackupError("backup_key_invalid")
    return AESGCM(key)


def _decrypt(cipher: AESGCM, data: bytes) -> bytes:
    """Authenticate the entire envelope before using any decrypted bytes."""
    if not data.startswith(_MAGIC):
        raise BackupError("backup_invalid")
    end = len(_MAGIC) + _NONCE_SIZE
    try:
        return cipher.decrypt(data[len(_MAGIC):end], data[end:], _MAGIC)
    except (InvalidTag, ValueError, OverflowError):
        raise BackupError("backup_invalid") from None


@contextmanager
def _spool(path: Path) -> Iterator[tuple[Path, int]]:
    """Open the journal's adjacent private backup directory, creating it as needed."""
    with _private_parent(path) as parent:
        spool = path.with_name(path.name + ".backups")
        with suppress(FileExistsError):
            os.mkdir(spool.name, 0o700, dir_fd=parent)
        os.fsync(parent)
    with _private_parent(spool / "upload.lock") as directory:
        yield spool, directory


def backup_after_write(path: Path) -> None:
    """Save a committed journal snapshot locally before attempting R2 delivery."""
    cipher = _load_key()
    with closing(sqlite3.connect(":memory:")) as copy:
        with closing(open_current_journal(path, read_only=True)) as source:
            stamp = datetime.now(UTC).strftime(_STAMP)
            source.execute("BEGIN")
            source.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            source.backup(copy)
        # VACUUM on the in-memory copy makes snapshots of WAL journals standalone.
        copy.execute("PRAGMA temp_store = MEMORY")
        copy.execute("VACUUM")
        compressed = gzip.compress(copy.serialize(), mtime=0)
    nonce = os.urandom(_NONCE_SIZE)
    encrypted = _MAGIC + nonce + cipher.encrypt(nonce, compressed, _MAGIC)
    with _spool(path) as (spool, directory):
        _write_new(directory, f"journal-{stamp}-{uuid4().hex}.sqlite.gz.enc{_PENDING}", encrypted)
        _send_pending(spool, directory, cipher)


def send_pending(path: Path) -> None:
    """Retry durable encrypted copies even when the live database is unavailable."""
    cipher = _load_key()
    with _spool(path) as (spool, directory):
        _send_pending(spool, directory, cipher)


def _send_pending(spool: Path, directory: int, cipher: AESGCM) -> None:
    """Serialize delivery and pruning while other writers can queue snapshots."""
    now = datetime.now(UTC)
    try:
        with backend_lock(spool / "upload"):
            try:
                publisher = load_publisher()
                failure = None
                for pending in sorted(os.listdir(directory)):
                    name = pending.removesuffix(_PENDING)
                    if name != pending and _NAME.fullmatch(name):
                        try:
                            data = _read_file(pending, directory=directory)
                            _decrypt(cipher, data)
                            _upload(publisher, _PREFIX + name, data)
                        except (BackupError, OSError) as exc:
                            # Leave this copy for inspection and still send other valid snapshots.
                            failure = exc
                            continue
                        os.replace(pending, name, src_dir_fd=directory, dst_dir_fd=directory)
                        os.fsync(directory)
                if failure is not None:
                    raise failure
                keys = (item["Key"] for item in publisher._list(_PREFIX))
                names = (key.removeprefix(_PREFIX) for key in keys if key.startswith(_PREFIX))
                for stale in _expired(names, now):
                    publisher.client.delete_object(Bucket=publisher.bucket, Key=_PREFIX + stale)
            finally:
                for stale in _expired(os.listdir(directory), now):
                    os.unlink(stale, dir_fd=directory)
                os.fsync(directory)
    except (ConfigurationError, BotoCoreError, ClientError, TimeoutError):
        raise BackupError("backup_pending") from None


def _upload(publisher: Publisher, key: str, data: bytes) -> None:
    """Publish once per snapshot, recognizing a committed PUT after a lost reply."""
    head = publisher._head(key)
    if head is None:
        publisher._put(key, data, IfNoneMatch="*")
    elif head["ContentLength"] != len(data) or publisher._get(key, len(data)) != data:
        raise BackupError("backup_object_conflict")


def _expired(names: Iterable[str], now: datetime) -> list[str]:
    """Keep every copy in 48 hours, the latest copy on each of 30 UTC days and the newest copy of all."""
    first_day = now.date() - timedelta(days=29)
    recent = now - timedelta(hours=48)
    stamps = {}
    daily = {}
    for name in sorted(names):
        if match := _NAME.fullmatch(name):
            try:
                stamp = datetime.strptime(match[1], _STAMP).replace(tzinfo=UTC)
            except ValueError:
                continue
            stamps[name] = stamp
            if stamp.date() >= first_day:
                daily[stamp.date()] = name
    # Without bookings no new copy arrives, so the newest one must outlive the 30 days.
    keep = {*daily.values(), max(stamps, default=None)}
    return [name for name, stamp in stamps.items() if stamp < recent and name not in keep]


@contextmanager
def _restored(file: Path) -> Iterator[tuple[bytes, sqlite3.Connection]]:
    """Authenticate, decompress and check a temporary private journal before use."""
    cipher = _load_key()
    encrypted = _read_file(file)
    with TemporaryDirectory() as temp:
        scratch = Path(temp).resolve() / "restore.sqlite"
        try:
            data = gzip.decompress(_decrypt(cipher, encrypted))
        except (gzip.BadGzipFile, EOFError, zlib.error):
            raise BackupError("backup_invalid") from None
        fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
        try:
            # Migrating the scratch file accepts copies from before a schema upgrade; the data stay as saved.
            db = open_journal(scratch)
        except JournalDbError:
            raise BackupError("backup_invalid") from None
        with closing(db):
            try:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
                    "PRAGMA foreign_key_check"
                ).fetchone() is not None:
                    raise BackupError("backup_invalid")
            except sqlite3.Error:
                raise BackupError("backup_invalid") from None
            yield data, db


def restore(file: Path, target: Path) -> None:
    """Recover a checked journal into a new private file without overwriting anything."""
    with _private_parent(target) as directory:
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                os.stat(target.name + suffix, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise BackupError("restore_target_exists")
        with _restored(file) as (data, _):
            try:
                _write_new(directory, target.name, data)
            except FileExistsError:
                raise BackupError("restore_target_exists") from None


def restore_check(file: Path, live: Path) -> int:
    """Count bookings with a version in the live journal newer than the restored one."""
    with _restored(file) as (_, backup), closing(open_current_journal(live, read_only=True)) as journal:
        query = "SELECT konto_id, txn_id, max(fassung) FROM buchung GROUP BY konto_id, txn_id"
        versions = {(account, txn): version for account, txn, version in backup.execute(query)}
        return sum(version > versions.get((account, txn), 0) for account, txn, version in journal.execute(query))
