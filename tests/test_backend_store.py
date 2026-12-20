"""SQLite master store contracts using temporary files and synthetic data."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from portfolio_dashboard.backend import store
from portfolio_dashboard.economic_calendar import EconomicEvent

DAY = date(2026, 12, 17)
STAMP = datetime(2026, 12, 18, 12, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    """Close each temporary WAL database after the test."""
    with closing(store.open_store(tmp_path / "master.db")) as connection:
        yield connection


def test_schema_and_reopen(tmp_path):
    """Reopening preserves schema and data without reapplying a migration."""
    path = tmp_path / "master.db"
    with closing(store.open_store(path)) as db, db:
        schema = list(db.execute("SELECT name, sql FROM sqlite_schema ORDER BY name"))
        assert {name for name, _ in schema if not name.startswith("sqlite_")} == {
            "runs", "companies", "prices", "datasets", "fetches", "results",
            "snapshots", "live_quotes", "alerts", "snapshot_publications", "live_publications", "request_queue",
        }
        version = db.execute("PRAGMA schema_version").fetchone()[0]
        store.upsert_alert(db, store.Alert("demo", DAY))
    with closing(store.open_store(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA schema_version").fetchone()[0] == version
        assert list(db.execute("SELECT name, sql FROM sqlite_schema ORDER BY name")) == schema
        assert store.get_alert(db, "demo", DAY) == store.Alert("demo", DAY)


def test_migration_rollback_and_newer_version(tmp_path):
    """A failed migration leaves its marker and previously committed schema intact."""
    path = tmp_path / "master.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE prices (demo TEXT)")
        with pytest.raises(sqlite3.OperationalError, match="already exists"):
            store.open_store(path)
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [("prices",)]
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        db.execute("PRAGMA user_version=6")
        with pytest.raises(ValueError, match="version"):
            store.open_store(path)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6


def test_failed_fetch_keeps_last_good_dataset(db):
    """Keep good data and its age alongside the latest failure reason."""
    dataset = store.Dataset("MSFT", "income", DAY, STAMP, {"z": Decimal("1.20"), "a": None})
    hint = dict[str, Decimal | None]
    with db:
        store.upsert_dataset(db, replace(dataset, payload={}))
        store.upsert_dataset(db, dataset)
    later = STAMP + timedelta(minutes=10)
    with db:
        store.record_fetch_failure(db, "MSFT", "income", later, "timeout")
    assert store.get_dataset(db, "MSFT", "income", hint) == dataset
    assert db.execute("SELECT payload FROM datasets").fetchone()[0] == '{"a":null,"z":"1.20"}'
    assert store.get_fetches(db, "MSFT", "income") == (
        store.Fetch("MSFT", "income", STAMP, "ok", None),
        store.Fetch("MSFT", "income", later, "failed", "timeout"),
    )


def test_retention_and_history(db):
    """The retention boundary is strict in UTC and applies only to fetches."""
    cutoff = STAMP - timedelta(days=90)
    older = (cutoff - timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=2)))
    dataset = store.Dataset("DEMO", "income", DAY, older, Decimal("0.1"))
    snapshot = store.Snapshot(older.date(), "demo", 1, older)
    with db:
        store.upsert_snapshot(db, snapshot)
        store.upsert_dataset(db, dataset)
        store.record_fetch_failure(db, "DEMO", "income", cutoff, "offline")
        assert store.prune_fetches(db, now=STAMP) == 1
    assert [f.attempted_at for f in store.get_fetches(db, "DEMO", "income")] == [cutoff]
    assert store.get_dataset(db, "DEMO", "income", Decimal) == dataset
    assert store.get_snapshot(db, older.date(), "demo", int) == snapshot


def test_snapshot_replaces_only_the_same_day_and_kind(db):
    """Both days and other snapshot kinds survive a repeated daily write."""
    first = store.Snapshot(DAY, "depot", 1, STAMP)
    second = replace(first, day=DAY + timedelta(days=1))
    other = replace(second, kind="watchlist")
    updated = replace(second, payload=2)
    with db:
        for record in (first, second, other, updated):
            store.upsert_snapshot(db, record)
    for record in (first, other, updated):
        assert store.get_snapshot(db, record.day, record.kind, int) == record
    assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 3


def test_metadata_prices_and_alerts(db):
    """Update typed rows, preserving price precision and missing values."""
    run = store.Run("demo", "daily", STAMP, None, "running", "v1")
    company = store.Company("DEMO", None, None, "Demo", "stock", None, None, ("demo",))
    price = store.Price("DEMO", DAY, None, None, None, None, None, None)
    alert = store.Alert("test", DAY)
    with db:
        store.upsert_run(db, run)
        store.upsert_company(db, company)
        store.upsert_price(db, price)
        store.upsert_alert(db, alert)
        store.upsert_alert(db, alert)
        run = replace(run, status="partial", finished_at=STAMP, error="timeout")
        company = replace(company, sources=("demo", "demo2"))
        price = replace(price, close=Decimal("123.0000000000000000001"), volume=100)
        store.upsert_run(db, run)
        store.upsert_company(db, company)
        store.upsert_price(db, price)
    assert store.get_run(db, run.id) == run
    assert store.get_company(db, company.key) == company
    assert store.get_price(db, price.key, DAY) == price
    assert store.get_alert(db, "test", DAY) == alert
    assert store.get_alert(db, "other", DAY) is None


def test_typed_results_and_live_quotes(db):
    """Persist dataclass payloads with independent scopes and latest-only quotes."""
    event = EconomicEvent("us_jobs", STAMP)
    result = store.Result("market", "DEMO", "event", DAY, event)
    other = replace(result, scope="depot")
    quote = store.LiveQuote("DEMO", STAMP, Decimal("1.20"))
    with db:
        store.upsert_result(db, result)
        store.upsert_result(db, other)
        result = replace(result, payload=replace(event, actual=Decimal(2)))
        store.upsert_result(db, result)
        store.upsert_live_quote(db, quote)
        quote = replace(quote, observed_at=STAMP + timedelta(minutes=15), payload=Decimal("1.21"))
        store.upsert_live_quote(db, quote)
    for r in (result, other):
        assert store.get_result(db, r.scope, r.key, r.name, EconomicEvent) == r
    assert store.get_live_quote(db, "DEMO", Decimal) == quote
    assert json.loads(db.execute("SELECT payload FROM live_quotes").fetchone()[0]) == "1.21"


def test_rollback_of_related_writes(db):
    """Database and attempt log roll back together when a later constraint fails."""
    with pytest.raises(sqlite3.IntegrityError), db:
        store.upsert_dataset(db, store.Dataset("X", "income", DAY, STAMP, 1))
        store.upsert_run(db, store.Run("demo", "daily", STAMP, None, "typo", "v1"))
    assert store.get_dataset(db, "X", "income", int) is None
    assert store.get_fetches(db, "X", "income") == ()


def test_reader_sees_one_committed_state(tmp_path):
    """A concurrent WAL commit becomes visible after the read transaction ends."""
    path = tmp_path / "master.db"
    alert = store.Alert("demo", DAY)
    with closing(store.open_store(path)) as reader, closing(store.open_store(path)) as writer:
        with reader:
            assert store.get_alert(reader, alert.kind, DAY) is None
            with writer:
                store.upsert_alert(writer, alert)
            assert store.get_alert(reader, alert.kind, DAY) is None
        assert store.get_alert(reader, alert.kind, DAY) == alert


def test_invalid_attempts_and_retention(db):
    """Reject blank reasons, offset-free clocks and invalid retention windows."""
    naive = STAMP.replace(tzinfo=None)
    with pytest.raises(ValueError, match="reason"):
        store.record_fetch_failure(db, "X", "income", STAMP, " ")
    with pytest.raises(ValueError, match="offset"):
        store.record_fetch_failure(db, "X", "income", naive, "offline")
    with pytest.raises(ValueError, match="offset"):
        store.prune_fetches(db, now=naive)
    with pytest.raises(ValueError, match="retention"):
        store.prune_fetches(db, -1)
    assert store.prune_fetches(db) == 0


def test_reader_can_open_during_write(tmp_path):
    """Opening a current WAL store reads the last commit during a pending write."""
    path = tmp_path / "master.db"
    alert = store.Alert("demo", DAY)
    with closing(store.open_store(path)) as writer, writer:
        store.upsert_alert(writer, alert)
        with closing(store.open_store(path)) as reader:
            assert store.get_alert(reader, alert.kind, DAY) is None
