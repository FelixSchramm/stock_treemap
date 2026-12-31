"""Publish and back up the Pi backend through the private R2 S3 API."""

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable, Iterator, Mapping, Set
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from portfolio_dashboard.config import ConfigurationError

from . import store
from .export import _write_atomic, export_snapshot
from .lock import backend_lock

_LOG = logging.getLogger(__name__)
_SNAPSHOT_OBJECT = re.compile(r"(?:core|analysis/[A-Za-z0-9._-]+)-[0-9a-f]{12}\.sqlite\.gz")
_LIVE_OBJECT = re.compile(r"(?:depot|watchlist|markets)-[0-9a-f]{12}\.json\.gz")
_BACKUP_FILE = re.compile(r"master-\d{4}-\d{2}-\d{2}\.sqlite\.gz")
_BERLIN = ZoneInfo("Europe/Berlin")
# The daily results a live run combines with its quotes.
_LIVE_BASE_QUERY = """SELECT scope, name, payload FROM results WHERE key = '' AND (scope, name) IN (VALUES
    ('depot', 'bundle'), ('depot', 'listings'), ('watchlist', 'bundle'), ('markets', 'bundle'))
    ORDER BY scope, name"""


def _files(manifest: dict, pattern: re.Pattern, suffix: str) -> dict[str, tuple[int, str]]:
    """Index exporter metadata by validated relative object name."""
    files = {}
    for entry in manifest["files"].values():
        name, size, digest = entry["object"], entry["size"], entry["sha256"]
        if (not pattern.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not name.endswith(f"-{digest[:12]}{suffix}") or type(size) is not int or size < 1):
            raise ValueError("Invalid snapshot object metadata")
        files[name] = (size, digest)
    return files


def _matches(data: bytes, metadata: tuple[int, str]) -> bool:
    """Check the exact bytes against the exporter's size and digest."""
    return (len(data), hashlib.sha256(data).hexdigest()) == metadata


def _snapshot_cache(db_path: Path) -> Path:
    """Return the directory that keeps the published daily objects beside the master database."""
    return db_path.with_name(f"{db_path.name}.snapshot")


def published_core(db: sqlite3.Connection, db_path: Path) -> str | None:
    """Name the published core that holds the daily results a live run would read now.

    Only a confirmed publication counts. After a lost acknowledgement the core may already be
    in R2, but the mirror still has the previous one.

    :param db: Open master database connection.
    :param db_path: Path to the master database.
    :return: SHA-256 of the core file, or ``None`` if the stored results are not published.
    """
    current = db.execute("SELECT manifest FROM snapshot_publications WHERE slot = 1").fetchone()
    if current is None:
        return None
    entry = json.loads(current[0])["files"]["core"]
    try:
        data = (_snapshot_cache(db_path) / entry["object"]).read_bytes()
    except FileNotFoundError:
        return None
    if not _matches(data, (entry["size"], entry["sha256"])):
        return None
    with closing(sqlite3.connect(":memory:")) as core:
        core.deserialize(gzip.decompress(data))
        published = core.execute(_LIVE_BASE_QUERY).fetchall()
    stored = [tuple(row) for row in db.execute(_LIVE_BASE_QUERY)]
    return entry["sha256"] if stored == published else None


def _promote(db: sqlite3.Connection, table: str) -> None:
    """Commit the in-flight publication and retain its immediate predecessor."""
    with db:
        db.execute(f"DELETE FROM {table} WHERE slot = 2")
        db.execute(f"UPDATE {table} SET slot = 2 WHERE slot = 1")
        db.execute(f"UPDATE {table} SET slot = 1 WHERE slot = 0")


def _prune_dir(directory: Path, keep: Set[str], db_path: Path, pattern: re.Pattern, paths: tuple[str, ...]) -> None:
    """Remove obsolete managed files from a cache or mirror directory."""
    for glob in paths:
        for path in directory.glob(glob):
            name = path.relative_to(directory).as_posix()
            if pattern.fullmatch(name) and name not in keep and path.resolve() != db_path:
                path.unlink()


@dataclass(repr=False)
class Publisher:
    """Publish under the caller's backend lock using an S3 client and optional mirror."""

    client: Any
    bucket: str
    mirror: Path | None = None

    def _head(self, key: str) -> dict | None:
        """Return S3 metadata, treating only a missing object as absent."""
        try:
            return self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise

    def _get(self, key: str, limit: int) -> bytes:
        """Read at most the expected length plus one byte and close the response."""
        with closing(self.client.get_object(Bucket=self.bucket, Key=key)["Body"]) as body:
            return body.read(limit + 1)

    def _put(self, key: str, body, **options) -> dict:
        """Write bytes or a seekable file to the configured private bucket."""
        return self.client.put_object(Bucket=self.bucket, Key=key, Body=body, **options)

    def _ensure_object(
        self, cache: Path, prefix: str, name: str, metadata: tuple[int, str], last_etag: str | None,
    ) -> str:
        """Reuse a verified object or upload verified cache bytes over a missing or changed copy."""
        key = prefix + name
        size, _ = metadata
        head = self._head(key)
        if head is not None and head["ContentLength"] == size:
            etag = head["ETag"]
            if last_etag == etag or (last_etag is None and _matches(self._get(key, size), metadata)):
                return etag
        data = (cache / name).read_bytes()
        if not _matches(data, metadata):
            raise ValueError("Invalid cached snapshot object")
        etag = self._put(key, data)["ETag"]
        if last_etag is not None:
            _LOG.info("restored snapshot object")
        return etag

    def _list(self, prefix: str) -> Iterator[dict]:
        """List every object under the requested prefix."""
        options = {}
        while True:
            page = self.client.list_objects_v2(Bucket=self.bucket, Prefix=prefix, **options)
            yield from page.get("Contents", ())
            if not page.get("IsTruncated"):
                break
            options = {"ContinuationToken": page["NextContinuationToken"]}

    def _prune_remote(self, keep: Set[str], prefix: str, pattern: re.Pattern) -> None:
        """Remove obsolete snapshot objects without touching other R2 data."""
        stale = {
            name for item in self._list(prefix)
            if pattern.fullmatch(name := item["Key"].removeprefix(prefix)) and name not in keep
        }
        for name in sorted(stale):
            self.client.delete_object(Bucket=self.bucket, Key=prefix + name)

    def publish_snapshot(self, db: sqlite3.Connection, db_path: Path) -> None:
        """Export, repair, publish manifest last and retain one older generation."""
        self._publish(db, db_path, lambda target: export_snapshot(db, target))

    def publish_live(self, db: sqlite3.Connection, db_path: Path, export: Callable[[Path], dict]) -> None:
        """Publish the live manifest and its objects in the R2 and mirror live subdirectories."""
        self._publish(db, db_path, export, live=True)

    def _publish(
        self, db: sqlite3.Connection, db_path: Path, export: Callable[[Path], dict], *, live: bool = False,
    ) -> None:
        """Commit a manifest generation with verified objects and interruptible retries."""
        if live:
            table, prefix, suffix = "live_publications", "data/live/", ".json.gz"
            pattern, paths = _LIVE_OBJECT, ("*.json.gz",)
            cache = db_path.with_name(f"{db_path.name}.live")
            mirror = self.mirror / "live" if self.mirror is not None else None
        else:
            table, prefix, suffix = "snapshot_publications", "data/", ".sqlite.gz"
            pattern, paths = _SNAPSHOT_OBJECT, ("core-*.sqlite.gz", "analysis/*.sqlite.gz")
            cache = _snapshot_cache(db_path)
            mirror = self.mirror
        manifest_key = prefix + "manifest.json"
        if (mirror == cache or cache.is_symlink() or (cache / "analysis").is_symlink()
                or (mirror is not None and (mirror.is_symlink() or (mirror / "analysis").is_symlink()))):
            raise ValueError("Invalid snapshot cache or mirror directory")
        cache.mkdir(mode=0o700, exist_ok=True)
        pending = db.execute(f"SELECT manifest FROM {table} WHERE slot = 0").fetchone()
        if pending is not None:
            # The PUT may have succeeded even if its acknowledgment was lost.
            head = self._head(manifest_key)
            raw = pending[0]
            if head is not None and head["ContentLength"] == len(raw) and self._get(manifest_key, len(raw)) == raw:
                _promote(db, table)
        current = db.execute(f"SELECT manifest, etags FROM {table} WHERE slot = 1").fetchone()
        last, last_etags = (_files(json.loads(current[0]), pattern, suffix), json.loads(current[1])) if current else ({}, {})
        previous = db.execute(f"SELECT manifest FROM {table} WHERE slot = 2").fetchone()
        older = _files(json.loads(previous[0]), pattern, suffix).keys() if previous else set()
        _prune_dir(cache, last.keys() | older, db_path, pattern, paths)
        files = _files(export(cache), pattern, suffix)
        manifest = (cache / "manifest.json").read_bytes()
        objects = last | files
        tags = {
            name: self._ensure_object(cache, prefix, name, metadata, last_etags.get(name))
            for name, metadata in objects.items()
        }
        if mirror is not None:
            for name, metadata in objects.items():
                path = mirror / name
                if path.resolve() == db_path:
                    raise ValueError("Snapshot mirror would overwrite the master database")
                try:
                    data = (cache / name).read_bytes()
                except FileNotFoundError:
                    data = b""
                if not _matches(data, metadata):
                    data = self._get(prefix + name, metadata[0])
                    if not _matches(data, metadata):
                        raise ValueError("Invalid snapshot mirror source")
                _write_atomic(path, data)
            if (mirror / "manifest.json").resolve() == db_path:
                raise ValueError("Snapshot mirror would overwrite the master database")

        with db:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES (0, ?, ?)",
                       (manifest, json.dumps({name: tags[name] for name in files})))
        self._put(manifest_key, manifest, ContentType="application/json")
        _promote(db, table)
        if mirror is not None:
            _write_atomic(mirror / "manifest.json", manifest)
            _prune_dir(mirror, objects.keys(), db_path, pattern, paths)
        self._prune_remote(objects.keys(), prefix, pattern)
        _prune_dir(cache, objects.keys(), db_path, pattern, paths)

    def backup(self, db_path: Path, day: date) -> None:
        """Keep the day's compact local backup and upload it once per R2 key."""
        directory = Path.home() / ".local/share/depot-backend/backups"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / f"master-{day.isoformat()}.sqlite.gz"
        if target.resolve() == db_path or target.is_symlink():
            raise ValueError("Invalid local backup path")
        if not target.is_file():
            with tempfile.TemporaryDirectory(dir=directory) as tmp:
                scratch = Path(tmp) / "scratch.sqlite"
                compact = Path(tmp) / "compact.sqlite"
                compressed = Path(tmp) / target.name
                with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as source, closing(
                    sqlite3.connect(scratch)
                ) as copy:
                    source.backup(copy)
                    with copy:
                        copy.execute("DELETE FROM results")
                        copy.execute("DELETE FROM live_quotes")
                    copy.execute("VACUUM INTO ?", (str(compact),))
                with compact.open("rb") as source, compressed.open("wb") as raw:
                    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as zipped:
                        shutil.copyfileobj(source, zipped)
                    raw.flush()
                    os.fsync(raw.fileno())
                compressed.chmod(0o600)
                compressed.replace(target)
        try:
            key = f"backup/{target.name}"
            if self._head(key) is None:
                with target.open("rb") as body:
                    self._put(key, body, IfNoneMatch="*")
        finally:
            backups = sorted(path for path in directory.iterdir() if _BACKUP_FILE.fullmatch(path.name))
            for old in backups[:-14]:
                if old.resolve() != db_path:
                    old.unlink()

    def publish(self, db: sqlite3.Connection, db_path: Path, day: date) -> None:
        """Publish the snapshot and attempt the database backup under the caller's lock.

        :param db: Open master database connection.
        :param db_path: Path to the master database.
        :param day: Backup date in Europe/Berlin.
        """
        try:
            self.publish_snapshot(db, db_path)
        finally:
            self.backup(db_path, day)


def _load_r2_client_and_bucket(values: Mapping[str, str] | None = None) -> tuple[Any, str]:
    """Validate R2 environment settings and return the server-side S3 client and bucket."""
    values = os.environ if values is None else values
    names = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")
    settings = []
    for name in names:
        setting = values.get(name, "").strip()
        if not setting or setting.startswith("<") or setting == "CHANGE_ME":
            raise ConfigurationError(f"Backend-Konfiguration fehlt: {name}.")
        settings.append(setting)
    account, access_key, secret_key, bucket = settings
    if not re.fullmatch(r"[A-Za-z0-9]+", account):
        raise ConfigurationError("Backend-Konfiguration ungültig: R2_ACCOUNT_ID.")
    client = boto3.client(
        "s3", endpoint_url=f"https://{account}.r2.cloudflarestorage.com", region_name="auto",
        aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        config=Config(request_checksum_calculation="when_required"),
    )
    return client, bucket


def load_publisher(values: Mapping[str, str] | None = None) -> Publisher:
    """Read R2 settings independently of any Sheet or quote-provider configuration."""
    values = os.environ if values is None else values
    client, bucket = _load_r2_client_and_bucket(values)
    mirror = values.get("DEPOT_SNAPSHOT_DIR", "").strip()
    return Publisher(client, bucket, Path(mirror).expanduser().resolve() if mirror else None)


def publish_from_path(db_path: Path) -> None:
    """Run a standalone publication under the same lock as the daily command.

    :param db_path: Path to the existing master database.
    """
    publisher = load_publisher()
    with backend_lock(db_path, wait_seconds=600):
        day = datetime.now(_BERLIN).date()
        if not db_path.is_file():
            raise FileNotFoundError("Master database not found")
        with closing(store.open_store(db_path)) as db:
            publisher.publish(db, db_path, day)
