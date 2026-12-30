"""SQLite master store. Use `with db:` to commit or roll back a logical update."""

import json
import sqlite3
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .codec import decode, encode, field_types


@dataclass(frozen=True)
class Run:
    id: str
    kind: str
    started_at: datetime
    finished_at: datetime | None
    status: str
    code_version: str
    error: str | None = None


@dataclass(frozen=True)
class Company:
    key: str
    yahoo_symbol: str | None
    isin: str | None
    name: str
    kind: str
    currency: str | None
    exchange: str | None
    sources: tuple[str, ...]
    scale: Decimal | None = None
    equity_form: str | None = None


@dataclass(frozen=True)
class Price:
    key: str
    day: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    adj_close: Decimal | None
    volume: int | None


@dataclass(frozen=True)
class Dataset[T]:
    key: str
    name: str
    as_of: date
    fetched_at: datetime
    payload: T


@dataclass(frozen=True)
class Fetch:
    key: str
    name: str
    attempted_at: datetime
    status: str
    reason: str | None


@dataclass(frozen=True)
class Result[T]:
    scope: str
    key: str
    name: str
    as_of: date
    payload: T


@dataclass(frozen=True)
class Snapshot[T]:
    day: date
    kind: str
    payload: T
    written_at: datetime


@dataclass(frozen=True)
class LiveQuote[T]:
    key: str
    observed_at: datetime
    payload: T


@dataclass(frozen=True)
class Alert:
    kind: str
    day: date


def _schema_v1(db: sqlite3.Connection) -> None:
    """Create the initial tables within the caller's migration transaction."""
    for statement in (
        """CREATE TABLE runs (
            id TEXT NOT NULL PRIMARY KEY, kind TEXT NOT NULL, started_at TEXT NOT NULL,
            finished_at TEXT, status TEXT NOT NULL CHECK(status IN ('running','ok','partial','failed')),
            code_version TEXT NOT NULL, error TEXT)""",
        """CREATE TABLE companies (
            key TEXT NOT NULL PRIMARY KEY, yahoo_symbol TEXT, isin TEXT, name TEXT NOT NULL,
            kind TEXT NOT NULL, currency TEXT, exchange TEXT, sources TEXT NOT NULL)""",
        """CREATE TABLE prices (
            key TEXT NOT NULL, day TEXT NOT NULL, open TEXT, high TEXT, low TEXT, close TEXT,
            adj_close TEXT, volume INTEGER, PRIMARY KEY(key, day))""",
        """CREATE TABLE datasets (
            key TEXT NOT NULL, name TEXT NOT NULL, as_of TEXT NOT NULL, fetched_at TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(key, name))""",
        """CREATE TABLE fetches (
            key TEXT NOT NULL, name TEXT NOT NULL, attempted_at TEXT NOT NULL,
            status TEXT NOT NULL, reason TEXT, PRIMARY KEY(key, name, attempted_at))""",
        """CREATE TABLE results (
            scope TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, as_of TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(scope, key, name))""",
        """CREATE TABLE snapshots (
            day TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, written_at TEXT NOT NULL,
            PRIMARY KEY(day, kind))""",
        """CREATE TABLE live_quotes (
            key TEXT NOT NULL PRIMARY KEY, observed_at TEXT NOT NULL, payload TEXT NOT NULL)""",
        """CREATE TABLE alerts (
            kind TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(kind, day))""",
    ):
        db.execute(statement)


def _schema_v2(db: sqlite3.Connection) -> None:
    """Keep the original listing verification fields alongside the company."""
    db.execute("ALTER TABLE companies ADD COLUMN scale TEXT")
    db.execute("ALTER TABLE companies ADD COLUMN equity_form TEXT")


def _schema_v3(db: sqlite3.Connection) -> None:
    """Keep the current, previous and in-flight R2 publications."""
    db.execute(
        """CREATE TABLE snapshot_publications (
        slot INTEGER PRIMARY KEY CHECK(slot IN (0,1,2)),
        manifest BLOB NOT NULL, etags TEXT NOT NULL)"""
    )



def _schema_v4(db: sqlite3.Connection) -> None:
    """Track in-flight and retained live manifests independently of the daily snapshot."""
    db.execute(
        """CREATE TABLE live_publications (
        slot INTEGER PRIMARY KEY CHECK(slot IN (0,1,2)),
        manifest BLOB NOT NULL, etags TEXT NOT NULL)"""
    )


def _schema_v5(db: sqlite3.Connection) -> None:
    """Keep refresh requests tied to their run until status retention expires."""
    db.execute(
        """CREATE TABLE request_queue (
        id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL, queued_at TEXT NOT NULL,
        run_id TEXT REFERENCES runs(id), finished_at TEXT)"""
    )


def _schema_v6(db: sqlite3.Connection) -> None:
    """Keep optional request submission time for end-to-end queue wait metrics."""
    db.execute("ALTER TABLE request_queue ADD COLUMN requested_at TEXT")


_MIGRATIONS = (_schema_v1, _schema_v2, _schema_v3, _schema_v4, _schema_v5, _schema_v6)


def open_store(path: str | Path) -> sqlite3.Connection:
    """Open a WAL database and apply pending migrations atomically under a writer lock."""
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        if db.execute("PRAGMA user_version").fetchone()[0] != len(_MIGRATIONS):
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if not 0 <= version <= len(_MIGRATIONS):
                    raise ValueError(f"Unsupported master database version {version}")
                for target, migrate in enumerate(_MIGRATIONS[version:], start=version + 1):
                    migrate(db)
                    db.execute(f"PRAGMA user_version={target}")
        db.row_factory = sqlite3.Row
        # A caller's transaction must also cover reads before its first write.
        db.autocommit = False
        return db
    except BaseException:
        db.close()
        raise


def _upsert(db: sqlite3.Connection, table: str, keys: tuple[str, ...], record) -> None:
    """Bind the fields of an internal row type; JSON columns use the shared codec."""
    columns = [f.name for f in fields(record)]
    values = []
    for column in columns:
        value = encode(getattr(record, column))
        if column in ("sources", "payload"):
            value = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        values.append(value)
    updates = [f"{c}=excluded.{c}" for c in columns if c not in keys]
    action = "UPDATE SET " + ", ".join(updates) if updates else "NOTHING"
    db.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
        f"ON CONFLICT ({', '.join(keys)}) DO {action}", values,
    )


def _unpack(cls, row: sqlite3.Row, payload_type: type | None = None):
    """Restore SQLite scalars and JSON columns using the record's declared types."""
    values = {}
    for name, hint in field_types(cls).items():
        value = row[name]
        if name in ("sources", "payload"):
            value = json.loads(value)
        values[name] = value if name == "payload" and payload_type is None else decode(
            payload_type if name == "payload" else hint, value
        )
    return cls(**values)


def _get(db, table, cls, payload_type=None, **key):
    """Read one row by its complete primary key, or return None."""
    where = " AND ".join(f"{name}=?" for name in key)
    row = db.execute(
        f"SELECT * FROM {table} WHERE {where}", tuple(encode(v) for v in key.values())
    ).fetchone()
    return None if row is None else _unpack(cls, row, payload_type)


def upsert_run(db: sqlite3.Connection, run: Run) -> None:
    """Insert a run or update its state."""
    _upsert(db, "runs", ("id",), run)


def get_run(db: sqlite3.Connection, run_id: str) -> Run | None:
    """Read one run by ID."""
    return _get(db, "runs", Run, id=run_id)


def upsert_company(db: sqlite3.Connection, company: Company) -> None:
    """Store the latest company metadata."""
    _upsert(db, "companies", ("key",), company)


def get_company(db: sqlite3.Connection, key: str) -> Company | None:
    """Read company metadata by key."""
    return _get(db, "companies", Company, key=key)


def list_companies(db: sqlite3.Connection) -> tuple[Company, ...]:
    """Read the registered companies in stable key order."""
    return tuple(_unpack(Company, row) for row in db.execute("SELECT * FROM companies ORDER BY key"))


def upsert_price(db: sqlite3.Connection, price: Price) -> None:
    """Store an exact price bar for one trading day."""
    _upsert(db, "prices", ("key", "day"), price)


def get_price(db: sqlite3.Connection, key: str, day: date) -> Price | None:
    """Read the bar for one company and trading day."""
    return _get(db, "prices", Price, key=key, day=day)


def _record_fetch(db: sqlite3.Connection, key: str, name: str, attempted_at: datetime,
                  status: str, reason: str | None) -> None:
    """Use UTC for attempt keys so retention and chronological ordering agree."""
    if attempted_at.utcoffset() is None:
        raise ValueError("fetch attempt requires a UTC offset")
    fetch = Fetch(key, name, attempted_at.astimezone(UTC), status, reason)
    _upsert(db, "fetches", ("key", "name", "attempted_at"), fetch)


def upsert_dataset[T](db: sqlite3.Connection, dataset: Dataset[T]) -> None:
    """Store a good dataset and record its successful fetch in the same transaction."""
    _upsert(db, "datasets", ("key", "name"), dataset)
    _record_fetch(db, dataset.key, dataset.name, dataset.fetched_at, "ok", None)


def get_dataset[T](db: sqlite3.Connection, key: str, name: str, payload_type: type[T] | None) -> Dataset[T] | None:
    """Return the last good payload and dates, with None selecting native JSON."""
    return _get(db, "datasets", Dataset, payload_type, key=key, name=name)


def record_fetch_failure(db: sqlite3.Connection, key: str, name: str, attempted_at: datetime,
                         reason: str, *, rate_limited: bool = False) -> None:
    """Record a failed attempt while retaining the last good dataset."""
    if not reason.strip():
        raise ValueError("fetch failure requires a reason")
    _record_fetch(db, key, name, attempted_at, "rate_limited" if rate_limited else "failed", reason)


def latest_fetch(db: sqlite3.Connection, key: str, name: str) -> Fetch | None:
    """Read the latest attempt without loading its history."""
    row = db.execute(
        "SELECT * FROM fetches WHERE key=? AND name=? ORDER BY attempted_at DESC LIMIT 1", (key, name)
    ).fetchone()
    return None if row is None else _unpack(Fetch, row)


def get_fetches(db: sqlite3.Connection, key: str, name: str) -> tuple[Fetch, ...]:
    """Read attempts for one dataset, oldest first."""
    rows = db.execute(
        "SELECT * FROM fetches WHERE key=? AND name=? ORDER BY attempted_at", (key, name)
    )
    return tuple(_unpack(Fetch, row) for row in rows)


def prune_fetches(db: sqlite3.Connection, older_than_days: int = 90, *, now: datetime | None = None) -> int:
    """Remove only fetch attempts strictly older than the retention window."""
    if older_than_days < 0:
        raise ValueError("retention must be nonnegative")
    stamp = now if now is not None else datetime.now(UTC)
    if stamp.utcoffset() is None:
        raise ValueError("retention requires a UTC offset")
    cutoff = stamp.astimezone(UTC) - timedelta(days=older_than_days)
    return db.execute("DELETE FROM fetches WHERE attempted_at < ?", (encode(cutoff),)).rowcount


def upsert_result[T](db: sqlite3.Connection, result: Result[T]) -> None:
    """Replace the named result within its scope."""
    _upsert(db, "results", ("scope", "key", "name"), result)


def get_result[T](db: sqlite3.Connection, scope: str, key: str, name: str, payload_type: type[T]) -> Result[T] | None:
    """Read a named result and its as-of date."""
    return _get(db, "results", Result, payload_type, scope=scope, key=key, name=name)


def upsert_snapshot[T](db: sqlite3.Connection, snapshot: Snapshot[T]) -> None:
    """Replace just one day and kind of snapshot."""
    _upsert(db, "snapshots", ("day", "kind"), snapshot)


def get_snapshot[T](db: sqlite3.Connection, day: date, kind: str, payload_type: type[T]) -> Snapshot[T] | None:
    """Read one historical daily state."""
    return _get(db, "snapshots", Snapshot, payload_type, day=day, kind=kind)


def upsert_live_quote[T](db: sqlite3.Connection, quote: LiveQuote[T]) -> None:
    """Replace the live quote for its key."""
    _upsert(db, "live_quotes", ("key",), quote)


def get_live_quote[T](db: sqlite3.Connection, key: str, payload_type: type[T]) -> LiveQuote[T] | None:
    """Read the last live quote and its observation time."""
    return _get(db, "live_quotes", LiveQuote, payload_type, key=key)


def prune_live_quotes(db: sqlite3.Connection, cutoff: datetime) -> None:
    """Remove live data whose observation predates the new daily baseline."""
    rows = db.execute(
        "SELECT key, observed_at FROM live_quotes WHERE julianday(observed_at) <= julianday(?)",
        (cutoff.isoformat(),),
    ).fetchall()
    db.executemany("DELETE FROM live_quotes WHERE key = ?", (
        (key,) for key, observed in rows if datetime.fromisoformat(observed) < cutoff
    ))


def upsert_alert(db: sqlite3.Connection, alert: Alert) -> None:
    """Mark an alert kind as recorded for the day, including on retries."""
    _upsert(db, "alerts", ("kind", "day"), alert)


def get_alert(db: sqlite3.Connection, kind: str, day: date) -> Alert | None:
    """Read the alert marker for one kind and day."""
    return _get(db, "alerts", Alert, kind=kind, day=day)
