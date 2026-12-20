"""Verify deterministic directory snapshot export, manifest integrity and demo snapshot."""

import gzip
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_dashboard.backend import export, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.analysis_store import company_key
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR, SNAPSHOT_SCHEMA
from portfolio_dashboard.demo import DEMO_TIMESTAMP

NOW = datetime(2026, 10, 23, 22, 15, tzinfo=UTC)
LATER = datetime(2026, 10, 24, 6, 0, tzinfo=UTC)
DAY = date(2026, 10, 23)


def _seed_store(db_path: Path) -> None:
    """Create a small synthetic master DB covering every exported table and scope."""
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("run-1", "daily", NOW, NOW, "ok", "0.1.0"))
        for symbol, name in (("AAA", "Alpha Synthetic"), ("BRK/B", "Beta Synthetic")):
            key = company_key(symbol)
            store.upsert_company(
                db,
                store.Company(
                    key, symbol, None, name, "stock", "USD", "NMS", ("default",),
                    Decimal("0.01"), "share",
                ),
            )
            store.upsert_result(db, store.Result("analysis", key, "theme:1:default", DAY, '{"v":1}'))
            store.upsert_result(db, store.Result("analysis", key, "comparison:EUR:total", DAY, '{"c":1}'))
            store.upsert_result(db, store.Result("analysis", key, "signal_card", DAY, '{"s":1}'))
            store.upsert_result(db, store.Result("analysis", key, "key_figures", DAY, {"k": "1.25"}))
        store.upsert_result(db, store.Result("depot", "", "bundle", DAY, {"cash": Decimal("10.50")}))
        store.upsert_result(db, store.Result("depot", "", "listings", DAY, []))
        store.upsert_result(db, store.Result("watchlist", "", "bundle", DAY, {"items": []}))
        store.upsert_result(db, store.Result("valuation", "", "overview", DAY, {"rows": []}))
        store.upsert_result(db, store.Result("valuation", "AAA", "detail", DAY, {"assumptions": Decimal("0.08")}))
        store.upsert_result(db, store.Result("markets", "", "bundle", DAY, {"groups": {}}))
        store.upsert_snapshot(db, store.Snapshot(DAY, "depot", {"cash": Decimal("10.50")}, NOW))
        store.upsert_dataset(db, store.Dataset("AAA", "info", DAY, NOW, {"ignored": True}))
        store.upsert_price(db, store.Price("AAA", DAY, Decimal("1"), None, None, Decimal("2"), None, 100))
        store.upsert_live_quote(db, store.LiveQuote("AAA", NOW, {"p": Decimal("2")}))
        store.upsert_alert(db, store.Alert("daily_failed", DAY))


def _snapshot_bytes(directory: Path) -> dict[str, bytes]:
    """Read every regular file below ``directory`` keyed by its relative POSIX path."""
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _read_gz_sqlite(path: Path) -> sqlite3.Connection:
    """Decompress a ``.sqlite.gz`` file into an in-memory SQLite connection."""
    conn = sqlite3.connect(":memory:")
    conn.deserialize(gzip.decompress(path.read_bytes()))
    return conn


def test_export_twice_produces_identical_object_names_and_bytes(tmp_path):
    """AC1: repeated exports of an unchanged DB yield identical names and bytes."""
    db_path = tmp_path / "master.sqlite"
    _seed_store(db_path)
    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    out_c = tmp_path / "out_c"

    export.export_from_path(db_path, out_a, clock=lambda: NOW)
    export.export_from_path(db_path, out_b, clock=lambda: NOW)
    files_a = _snapshot_bytes(out_a)
    assert files_a == _snapshot_bytes(out_b)

    # Advancing only the export clock must keep data object names and bytes identical.
    export.export_from_path(db_path, out_c, clock=lambda: LATER)
    files_c = _snapshot_bytes(out_c)
    assert files_a.keys() == files_c.keys()
    for name in files_a:
        if name != "manifest.json":
            assert files_a[name] == files_c[name]
    assert files_a["manifest.json"] != files_c["manifest.json"]


def test_changing_one_company_changes_only_affected_objects(tmp_path):
    """AC2: mutating one company's theme affects only its analysis file and manifest."""
    db_path = tmp_path / "master.sqlite"
    _seed_store(db_path)
    first = export.export_from_path(db_path, tmp_path / "first", clock=lambda: NOW)

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", DAY, '{"v":2}'))
    second = export.export_from_path(db_path, tmp_path / "second", clock=lambda: NOW)

    assert second["files"]["core"]["object"] == first["files"]["core"]["object"]
    assert second["files"]["analysis/BRK_B"]["object"] == first["files"]["analysis/BRK_B"]["object"]
    assert second["files"]["analysis/AAA"]["object"] != first["files"]["analysis/AAA"]["object"]

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "AAA", "signal_card", DAY, '{"s":2}'))
    third = export.export_from_path(db_path, tmp_path / "third", clock=lambda: NOW)

    assert third["files"]["core"]["object"] != second["files"]["core"]["object"]
    assert third["files"]["analysis/AAA"]["object"] == second["files"]["analysis/AAA"]["object"]
    assert third["files"]["analysis/BRK_B"]["object"] == second["files"]["analysis/BRK_B"]["object"]


def test_manifest_hashes_match_and_manifest_is_written_last(tmp_path, monkeypatch):
    """AC3: every manifest digest matches its file and manifest.json is written last."""
    db_path = tmp_path / "master.sqlite"
    out_dir = tmp_path / "snapshot"
    _seed_store(db_path)

    written: list[str] = []
    real_write = export._write_atomic

    def spy_write(path: Path, data: bytes) -> None:
        written.append(path.relative_to(out_dir).as_posix())
        real_write(path, data)

    monkeypatch.setattr(export, "_write_atomic", spy_write)
    manifest = export.export_from_path(db_path, out_dir, clock=lambda: NOW)

    assert written[-1] == "manifest.json"
    assert set(written[:-1]) == {entry["object"] for entry in manifest["files"].values()}
    assert manifest["snapshot_schema"] == SNAPSHOT_SCHEMA
    assert manifest["generated_at"] == NOW.isoformat()
    assert json.loads((out_dir / "manifest.json").read_text(encoding="utf-8")) == manifest

    for logical, entry in manifest["files"].items():
        obj_path = out_dir / entry["object"]
        raw = obj_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        assert entry["sha256"] == digest
        assert entry["size"] == len(raw)
        assert entry["as_of"] == DAY.isoformat()
        assert obj_path.name.endswith(f"-{digest[:12]}.sqlite.gz")
        with closing(_read_gz_sqlite(obj_path)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SNAPSHOT_SCHEMA
            if logical == "core":
                scale = conn.execute("SELECT scale FROM companies WHERE key='AAA'").fetchone()[0]
                assert scale == "0.01"
                depot_json = conn.execute(
                    "SELECT payload FROM results WHERE scope='depot' AND name='bundle'"
                ).fetchone()[0]
                assert json.loads(depot_json) == {"cash": "10.50"}
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                assert tables == {"companies", "results", "snapshots", "runs"}
            else:
                names = {row[0] for row in conn.execute("SELECT name FROM results")}
                assert names == {"theme:1:default", "comparison:EUR:total"}


def test_core_keeps_400_day_snapshots_and_bounded_runs_per_kind(tmp_path):
    """Bound exported snapshots to 400 days and keep the latest run of every kind."""
    db_path = tmp_path / "master.sqlite"
    with closing(store.open_store(db_path)) as db, db:
        oldest_daily = NOW - timedelta(days=90)
        store.upsert_run(db, store.Run("daily-old", "daily", oldest_daily, oldest_daily, "ok", "0.1.0"))
        for i in range(60):
            stamp = NOW + timedelta(minutes=i)
            store.upsert_run(db, store.Run(f"live-{i:02d}", "live", stamp, stamp, "ok", "0.1.0"))
        for offset in range(451):
            snap_day = DAY - timedelta(days=offset)
            store.upsert_snapshot(db, store.Snapshot(snap_day, "depot", {"d": offset}, NOW))

    manifest = export.export_from_path(db_path, tmp_path / "out", clock=lambda: NOW)
    core_path = tmp_path / "out" / manifest["files"]["core"]["object"]
    with closing(_read_gz_sqlite(core_path)) as conn:
        days = [row[0] for row in conn.execute("SELECT day FROM snapshots ORDER BY day")]
        assert len(days) == 401
        assert days[0] == (DAY - timedelta(days=400)).isoformat()
        assert days[-1] == DAY.isoformat()

        run_ids = [row[0] for row in conn.execute("SELECT id FROM runs")]
        assert len(run_ids) == 51
        assert "daily-old" in run_ids
        assert "live-59" in run_ids
        assert "live-09" not in run_ids


def test_export_rejects_unsafe_company_key_and_missing_db(tmp_path):
    """Fail cleanly before writing files for invalid keys, missing DB or wrong version."""
    bad_db = tmp_path / "bad.sqlite"
    out_dir = tmp_path / "out"
    with closing(store.open_store(bad_db)) as db, db:
        store.upsert_result(db, store.Result("analysis", "../escape", "theme:1:default", DAY, "{}"))
    with pytest.raises(ValueError, match="Invalid company key"):
        export.export_from_path(bad_db, out_dir, clock=lambda: NOW)
    assert not out_dir.exists()

    old_db = tmp_path / "old.sqlite"
    with closing(store.open_store(old_db)) as db, db:
        db.execute("PRAGMA user_version=1")
    with pytest.raises(ValueError, match="Unsupported master database version"):
        export.export_from_path(old_db, out_dir, clock=lambda: NOW)

    with pytest.raises(FileNotFoundError):
        export.export_from_path(tmp_path / "missing.sqlite", out_dir, clock=lambda: NOW)


def test_export_cli_dir_reads_only_and_cleans_up_temp_on_failure(tmp_path, monkeypatch):
    """CLI export --dir reads the DB read-only and leaves no temp file on failure."""
    db_path = tmp_path / "master.sqlite"
    out_dir = tmp_path / "out"
    _seed_store(db_path)
    before = db_path.read_bytes()

    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.setenv("PORTFOLIO_SHEET_ID", "synthetic-sheet-id")
    monkeypatch.setenv("PORTFOLIO_SHEETS_CREDENTIALS_FILE", str(tmp_path / "creds.json"))
    assert main(["export", "--dir", str(out_dir)]) == 0
    assert (out_dir / "manifest.json").exists()
    assert db_path.read_bytes() == before

    assert main(["export", "--dir", str(out_dir)]) == 0
    assert not list(out_dir.rglob("*.tmp"))

    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.export_from_path",
        lambda *a, **k: (_ for _ in ()).throw(TimeoutError("busy")),
    )
    assert main(["export", "--dir", str(out_dir)]) == 1


def test_write_atomic_removes_temp_file_on_replace_error(tmp_path, monkeypatch):
    """Ensure failed atomic writes do not leave sibling temporary files behind."""
    target = tmp_path / "manifest.json"
    monkeypatch.setattr(export.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        export._write_atomic(target, b"{}")
    assert not list(tmp_path.iterdir())


def test_backend_export_imports_without_streamlit():
    """Keep backend export free of Streamlit at import time."""
    result = subprocess.run(
        [sys.executable, "-c", "import sys, portfolio_dashboard.backend.export; assert 'streamlit' not in sys.modules"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0


def test_demo_snapshot_matches_regenerated_decompressed_content(tmp_path):
    """AC4: regenerating the demo snapshot matches the committed decompressed SQLite files."""
    regen_dir = tmp_path / "demo_snapshot"
    assert main(["export", "--demo", str(regen_dir)]) == 0

    committed_manifest = json.loads((DEMO_SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
    regen_manifest = json.loads((regen_dir / "manifest.json").read_text(encoding="utf-8"))

    assert committed_manifest["snapshot_schema"] == regen_manifest["snapshot_schema"] == SNAPSHOT_SCHEMA
    assert committed_manifest["generated_at"] == regen_manifest["generated_at"] == DEMO_TIMESTAMP.isoformat()
    assert committed_manifest["code_version"] == regen_manifest["code_version"]
    assert committed_manifest["files"].keys() == regen_manifest["files"].keys()

    for logical, committed_entry in committed_manifest["files"].items():
        regen_entry = regen_manifest["files"][logical]
        committed_path = DEMO_SNAPSHOT_DIR / committed_entry["object"]
        regen_path = regen_dir / regen_entry["object"]
        committed_raw = committed_path.read_bytes()
        assert hashlib.sha256(committed_raw).hexdigest() == committed_entry["sha256"]
        assert len(committed_raw) == committed_entry["size"]
        assert committed_entry["as_of"] == regen_entry["as_of"]
        assert gzip.decompress(committed_raw) == gzip.decompress(regen_path.read_bytes())


def test_demo_snapshot_contains_only_synthetic_fixtures():
    """AC5: the committed demo snapshot matches the repository's synthetic fixtures only."""
    from portfolio_dashboard.backend import analysis_results, markets
    from portfolio_dashboard.demo import demo_snapshot, demo_watchlist_bundle
    from portfolio_dashboard.exploration.demo import demo_bundle
    from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
    from portfolio_dashboard.refresh import DashboardBundle
    from portfolio_dashboard.watchlist_quotes import WatchlistBundle

    manifest = json.loads((DEMO_SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
    expected_keys = {company_key(company.symbol) for company in DEFAULT_COMPANIES}
    assert set(manifest["files"]) == {"core", *(f"analysis/{key}" for key in expected_keys)}

    core_path = DEMO_SNAPSHOT_DIR / manifest["files"]["core"]["object"]
    with closing(_read_gz_sqlite(core_path)) as conn:
        company_keys = {row[0] for row in conn.execute("SELECT key FROM companies")}
        assert company_keys == expected_keys
        run_ids = [row[0] for row in conn.execute("SELECT id FROM runs")]
        assert run_ids == ["demo"]

        conn.row_factory = sqlite3.Row
        depot = store.get_result(conn, "depot", "", "bundle", DashboardBundle)
        assert depot is not None and depot.payload.snapshot == demo_snapshot()
        watchlist = store.get_result(conn, "watchlist", "", "bundle", WatchlistBundle)
        assert watchlist is not None and watchlist.payload == demo_watchlist_bundle()
        market = store.get_result(conn, "markets", "", "bundle", markets.MarketBundle)
        assert market is not None and market.payload == markets.demo_markets()
        overview = conn.execute(
            "SELECT payload FROM results WHERE scope='valuation' AND key='' AND name='overview'"
        ).fetchone()[0]
        assert "Demo-Aktie A" in overview
        detail_keys = {
            row[0] for row in conn.execute("SELECT key FROM results WHERE scope='valuation' AND name='detail'")
        }
        assert detail_keys

    for company in DEFAULT_COMPANIES:
        key = company_key(company.symbol)
        analysis_path = DEMO_SNAPSHOT_DIR / manifest["files"][f"analysis/{key}"]["object"]
        expected_rows = {
            name: payload
            for name, payload in analysis_results._results(demo_bundle(company))
            if name.startswith(("theme:", "comparison:"))
        }
        with closing(_read_gz_sqlite(analysis_path)) as conn:
            actual_rows = {
                row[0]: json.loads(row[1])
                for row in conn.execute("SELECT name, payload FROM results ORDER BY name")
            }
        assert actual_rows == expected_rows
