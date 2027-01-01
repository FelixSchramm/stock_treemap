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

    export.export_from_path(db_path, out_a)
    export.export_from_path(db_path, out_b)
    assert _snapshot_bytes(out_a) == _snapshot_bytes(out_b)


def test_changing_one_company_changes_only_affected_objects(tmp_path):
    """AC2: mutating one company's theme affects only its analysis file and manifest."""
    db_path = tmp_path / "master.sqlite"
    _seed_store(db_path)
    first = export.export_from_path(db_path, tmp_path / "first")

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", DAY, '{"v":2}'))
    second = export.export_from_path(db_path, tmp_path / "second")

    assert second != first
    assert second["files"]["core"]["object"] == first["files"]["core"]["object"]
    assert second["files"]["analysis/BRK_B"]["object"] == first["files"]["analysis/BRK_B"]["object"]
    assert second["files"]["analysis/AAA"]["object"] != first["files"]["analysis/AAA"]["object"]

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "AAA", "signal_card", DAY, '{"s":2}'))
    third = export.export_from_path(db_path, tmp_path / "third")

    assert third != second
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
        """Record each object before delegating to the real atomic write."""
        written.append(path.relative_to(out_dir).as_posix())
        real_write(path, data)

    monkeypatch.setattr(export, "_write_atomic", spy_write)
    manifest = export.export_from_path(db_path, out_dir)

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
                assert set(conn.execute("SELECT scope, key, name FROM results")) == {
                    ("depot", "", "bundle"), ("depot", "", "listings"), ("watchlist", "", "bundle"),
                    ("valuation", "", "overview"), ("valuation", "AAA", "detail"), ("markets", "", "bundle"),
                    ("analysis", "AAA", "signal_card"), ("analysis", "AAA", "key_figures"),
                    ("analysis", "BRK_B", "signal_card"), ("analysis", "BRK_B", "key_figures"),
                }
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

    manifest = export.export_from_path(db_path, tmp_path / "out")
    core_path = tmp_path / "out" / manifest["files"]["core"]["object"]
    with closing(_read_gz_sqlite(core_path)) as conn:
        days = [row[0] for row in conn.execute("SELECT day FROM snapshots ORDER BY day")]
        assert len(days) == 400
        assert days[0] == (DAY - timedelta(days=399)).isoformat()
        assert days[-1] == DAY.isoformat()

        run_ids = [row[0] for row in conn.execute("SELECT id FROM runs")]
        assert len(run_ids) == 51
        assert "daily-old" in run_ids
        assert "live-59" in run_ids
        assert "live-09" not in run_ids


def test_core_carries_the_time_but_not_the_payload_of_a_day(tmp_path):
    """The core does not grow with the content of past days, which the master database keeps."""
    db_path = tmp_path / "master.sqlite"
    _seed_store(db_path)
    first = export.export_from_path(db_path, tmp_path / "first")
    payload = {"d": [f"{i:x}" for i in range(20_000)]}
    with closing(store.open_store(db_path)) as db, db:
        for offset in range(1, 31):
            stamp = NOW - timedelta(days=offset)
            store.upsert_snapshot(db, store.Snapshot(DAY - timedelta(days=offset), "valuation", payload, stamp))

    manifest = export.export_from_path(db_path, tmp_path / "later")
    assert manifest["files"]["core"]["size"] < first["files"]["core"]["size"] + 2_000
    with closing(_read_gz_sqlite(tmp_path / "later" / manifest["files"]["core"]["object"])) as conn:
        rows = conn.execute("SELECT day, kind, payload, written_at FROM snapshots WHERE day < ?", (DAY.isoformat(),))
        assert set(rows) == {
            ((DAY - timedelta(days=offset)).isoformat(), "valuation", "null", (NOW - timedelta(days=offset)).isoformat())
            for offset in range(1, 31)
        }
    with closing(store.open_store(db_path)) as db:
        for offset in range(1, 31):
            assert store.get_snapshot(db, DAY - timedelta(days=offset), "valuation", dict[str, list[str]]).payload == payload


def test_export_includes_company_without_results(tmp_path):
    """A daily run limited to another company still exports an empty analysis file."""
    db_path = tmp_path / "master.sqlite"
    _seed_store(db_path)
    with closing(store.open_store(db_path)) as db, db:
        db.execute("DELETE FROM results WHERE scope='analysis' AND key='BRK_B'")

    out_dir = tmp_path / "snapshot"
    manifest = export.export_from_path(db_path, out_dir)
    entry = manifest["files"]["analysis/BRK_B"]
    assert entry["as_of"] is None
    with closing(_read_gz_sqlite(out_dir / entry["object"])) as db:
        assert db.execute("SELECT count(*) FROM results").fetchone()[0] == 0


def test_export_rejects_unsafe_company_key_and_missing_db(tmp_path):
    """Fail cleanly before writing files for invalid keys, missing DB or wrong version."""
    bad_db = tmp_path / "bad.sqlite"
    out_dir = tmp_path / "out"
    with closing(store.open_store(bad_db)) as db, db:
        store.upsert_company(
            db, store.Company("../escape", "../escape", None, "Synthetic", "stock", "USD", None, ()),
        )
    with pytest.raises(ValueError, match="Invalid company key"):
        export.export_from_path(bad_db, out_dir)
    assert not out_dir.exists()

    old_db = tmp_path / "old.sqlite"
    with closing(store.open_store(old_db)) as db, db:
        db.execute("PRAGMA user_version=1")
    with pytest.raises(ValueError, match="Unsupported master database version"):
        export.export_from_path(old_db, out_dir)

    with pytest.raises(FileNotFoundError):
        export.export_from_path(tmp_path / "missing.sqlite", out_dir)


def test_empty_master_exports_only_core(tmp_path):
    """An initialized master without runs or data has stable manifest metadata."""
    db_path = tmp_path / "master.sqlite"
    store.open_store(db_path).close()

    manifest = export.export_from_path(db_path, tmp_path / "out")
    assert manifest["generated_at"] == "1970-01-01T00:00:00+00:00"
    assert set(manifest["files"]) == {"core"}
    assert manifest["files"]["core"]["as_of"] is None


def test_v2_master_can_still_export_and_migrate(tmp_path):
    """Keep local export read-only on a pre-publication master before upgrading it."""
    path = tmp_path / "master.sqlite"
    _seed_store(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE snapshot_publications")
        db.execute("DROP TABLE live_publications")
        db.execute("DROP TABLE request_queue")
        db.execute("PRAGMA user_version=2")
    export.export_from_path(path, tmp_path / "snapshot")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    with closing(store.open_store(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert store.get_company(db, "AAA") is not None
        assert db.execute("SELECT COUNT(*) FROM snapshot_publications").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM live_publications").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM request_queue").fetchone()[0] == 0


@pytest.mark.parametrize("logical_name", ["manifest.json", "core", "analysis/AAA"])
def test_export_cannot_replace_master_named_as_export_file(tmp_path, logical_name):
    """The selected output directory must never let export overwrite its source."""
    seed = tmp_path / "seed.sqlite"
    _seed_store(seed)
    manifest = export.export_from_path(seed, tmp_path / "initial")
    target = tmp_path / "target"
    db_path = target / (logical_name if logical_name == "manifest.json" else manifest["files"][logical_name]["object"])
    db_path.parent.mkdir(parents=True)
    seed.rename(db_path)
    original = db_path.read_bytes()

    with pytest.raises(ValueError, match="overwrite the master database"):
        export.export_from_path(db_path, target)
    assert db_path.read_bytes() == original


def test_failed_export_preserves_previous_manifest_and_objects(tmp_path, monkeypatch):
    """An interrupted export leaves every object in the published manifest readable."""
    db_path = tmp_path / "master.sqlite"
    out_dir = tmp_path / "snapshot"
    _seed_store(db_path)
    export.export_from_path(db_path, out_dir)
    previous_files = _snapshot_bytes(out_dir)
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", DAY, '{"v":2}'))

    write_atomic = export._write_atomic

    def fail_on_manifest(path, data):
        """Simulate a failure after writing the new data objects."""
        if path.name == "manifest.json":
            raise OSError("disk full")
        write_atomic(path, data)

    monkeypatch.setattr(export, "_write_atomic", fail_on_manifest)
    with pytest.raises(OSError, match="disk full"):
        export.export_from_path(db_path, out_dir)
    assert {name: (out_dir / name).read_bytes() for name in previous_files} == previous_files


def test_export_cli_dir_reads_only_and_handles_lock_timeout(tmp_path, monkeypatch):
    """CLI export --dir uses just the DB path and reports a busy lock."""
    db_path = tmp_path / "master.sqlite"
    out_dir = tmp_path / "out"
    _seed_store(db_path)
    before = db_path.read_bytes()

    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.delenv("PORTFOLIO_SHEET_ID", raising=False)
    monkeypatch.delenv("PORTFOLIO_SHEETS_CREDENTIALS_FILE", raising=False)
    monkeypatch.setenv("DEPOT_FETCH_PAUSE", "invalid")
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


def test_demo_snapshot_matches_regenerated_decompressed_content(tmp_path, monkeypatch):
    """AC4: regenerating the demo snapshot matches the committed decompressed SQLite files."""
    monkeypatch.setenv("PORTFOLIO_MODE", "production")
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
        _assert_same_snapshot_content(
            gzip.decompress(committed_raw), gzip.decompress(regen_path.read_bytes()), logical
        )


def _snapshot_rows(raw: bytes) -> dict[str, list[tuple]]:
    """Return every table of a serialized SQLite file as primary-key ordered rows."""
    conn = sqlite3.connect(":memory:")
    conn.deserialize(raw)
    with closing(conn):
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {name: conn.execute(f'SELECT * FROM "{name}" ORDER BY 1, 2, 3').fetchall() for name in names}


def _decode_payload(value):
    """Decode JSON text, also JSON nested in a JSON string, so nested values can be compared."""
    while isinstance(value, str) and value[:1] in '{["':
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        if decoded == value:
            return value
        value = decoded
    return value


def _first_difference(want, got, path="$"):
    """Return a short description of the first mismatch, or None when both match.

    Floats match with ``rel=1e-7``: the committed snapshot is generated on ARM (hal)
    and x86 CI runners differ in the last bits (seen up to ~1e-8 relative). JSON text,
    also nested inside payloads, is decoded first. Reporting only the first mismatch keeps
    pytest from rendering a diff of the whole payload, which ran past the CI timeout.
    """
    want, got = _decode_payload(want), _decode_payload(got)
    if isinstance(want, float) or isinstance(got, float):
        if isinstance(want, (int, float)) and isinstance(got, (int, float)) and got == pytest.approx(
            want, rel=1e-7, abs=1e-12
        ):
            return None
        return f"{path}: expected {want!r}, got {got!r}"
    if isinstance(want, dict) and isinstance(got, dict):
        if want.keys() != got.keys():
            return f"{path}: keys differ, missing {sorted(want.keys() - got.keys())[:5]}, extra {sorted(got.keys() - want.keys())[:5]}"
        for key in want:
            found = _first_difference(want[key], got[key], f"{path}.{key}")
            if found:
                return found
        return None
    if isinstance(want, (list, tuple)) and isinstance(got, (list, tuple)):
        if len(want) != len(got):
            return f"{path}: length {len(want)} != {len(got)}"
        for index, (left, right) in enumerate(zip(want, got, strict=True)):
            found = _first_difference(left, right, f"{path}[{index}]")
            if found:
                return found
        return None
    if want != got:
        return f"{path}: expected {str(want)[:80]!r}, got {str(got)[:80]!r}"
    return None


def _assert_same_snapshot_content(committed: bytes, regenerated: bytes, logical: str) -> None:
    """Compare two snapshot SQLite files row by row, tolerating last-digit float noise.

    Floats from numpy/libm differ in the last bits between ARM (where the committed
    snapshot was generated) and x86 CI runners, so a byte comparison is too strict.
    Mismatches are reported per row to keep the assertion message small.
    """
    expected, actual = _snapshot_rows(committed), _snapshot_rows(regenerated)
    assert expected.keys() == actual.keys(), logical
    for table, rows in expected.items():
        assert len(rows) == len(actual[table]), f"{logical}:{table} row count"
        for want, got in zip(rows, actual[table], strict=True):
            location = f"{logical}:{table}:{want[:2]}"
            assert want[:2] == got[:2], location
            difference = _first_difference(
                [_decode_payload(item) for item in want], [_decode_payload(item) for item in got], location
            )
            assert difference is None, difference


def test_demo_performance_covers_every_part_and_exports_identically(tmp_path, demo_export_dir):
    """AC5 (#361): several years, all kinds of bookings, five ETFs, one estimate."""
    from portfolio_dashboard.performance import DepotPerformance
    from portfolio_dashboard.refresh import DashboardBundle

    first, second = demo_export_dir, tmp_path / "second"
    export.export_demo(second)
    files = sorted(p.relative_to(first) for p in first.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(second) for p in second.rglob("*") if p.is_file())
    assert all((first / name).read_bytes() == (second / name).read_bytes() for name in files)

    manifest = json.loads((first / "manifest.json").read_text(encoding="utf-8"))
    with closing(_read_gz_sqlite(first / manifest["files"]["core"]["object"])) as conn:
        conn.row_factory = sqlite3.Row
        depot = store.get_result(conn, "depot", "", "bundle", DashboardBundle).payload
        stored = store.get_result(conn, "depot", "", "performance", DepotPerformance).payload
    result = stored.performance
    assert result.value_eur.value == result.curve[-1].value_eur == depot.valuation.total_eur
    assert len(result.years) >= 3
    assert any(day.net_eur > 0 for day in result.largest_trades)
    assert result.sales.gains and result.sales.losses
    assert result.taxes_eur.value > 0 and result.dividends_eur.value > 0
    assert len(result.comparisons) == 5 and all(c.value_eur.value for c in result.comparisons)
    assert {c.lead_eur.value > 0 for c in result.comparisons} == {True, False}
    assert len(stored.estimated) == 1 and stored.largest_estimated_share_percent > 0
    assert stored.estimated[0] in stored.names
    assert stored.missing == {} and result.twr.total_percent.value is not None


def test_demo_risk_covers_every_part_and_exports_identically(tmp_path, demo_export_dir):
    """AC6 (#364): two categories, a leverage product, old and young lots, a report date."""
    from portfolio_dashboard.portfolio_risk import DepotRisk

    export.export_demo(tmp_path / "second")
    objects = []
    for directory in (demo_export_dir, tmp_path / "second"):
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        objects.append(directory / manifest["files"]["core"]["object"])
    assert objects[0].name == objects[1].name
    assert objects[0].read_bytes() == objects[1].read_bytes()

    with closing(_read_gz_sqlite(objects[0])) as conn:
        conn.row_factory = sqlite3.Row
        stored = store.get_result(conn, "depot", "", "risk", DepotRisk)
    risk = stored.payload.risk
    assert len({category.key for category in risk.categories}) == 2
    assert len(risk.products) == 1 and risk.leverage_eur.value > 0
    assert {lot.over_24_months for lot in risk.lots} == {True, False}
    assert any(report.day > stored.as_of for report in stored.payload.report_dates)
    assert all(case.effect_eur.value < 0 for case in risk.stress)
    volatility = risk.volatility
    assert volatility.percent.value > 0 and volatility.benchmark_percent.value > 0
    assert abs(sum(c.percent.value for c in volatility.contributions) - 100) < 1
    assert {lot.isin for lot in risk.lots} == set(stored.payload.names)


def test_demo_snapshot_contains_only_synthetic_fixtures():
    """AC5: the committed demo snapshot matches the repository's synthetic fixtures only."""
    from portfolio_dashboard.backend import analysis_results, markets
    from portfolio_dashboard.backend.depot_performance import demo_depot_performance
    from portfolio_dashboard.backend.depot_risk import demo_depot_risk
    from portfolio_dashboard.demo import demo_snapshot, demo_watchlist_bundle
    from portfolio_dashboard.exploration.demo import demo_bundle
    from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
    from portfolio_dashboard.performance import DepotPerformance
    from portfolio_dashboard.portfolio_risk import DepotRisk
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
        performance = store.get_result(conn, "depot", "", "performance", DepotPerformance)
        values = [item.amount_eur for item in depot.payload.valuation.positions]
        assert performance.payload == demo_depot_performance(performance.as_of, values)
        risk = store.get_result(conn, "depot", "", "risk", DepotRisk)
        assert risk.payload == demo_depot_risk(risk.as_of, values)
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
        difference = _first_difference(expected_rows, actual_rows, key)
        assert difference is None, difference


def test_company_only_run_advances_generation_without_advancing_depot_source_time(tmp_path):
    """AC1 (#466): a newer company-only run advances generated_at while Depot stays on Oct 23."""
    db_path = tmp_path / "master.sqlite"
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct23_day = date(2026, 10, 23)
    oct28 = datetime(2026, 10, 28, 11, 59, tzinfo=UTC)
    oct28_day = date(2026, 10, 28)

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", oct23, oct23, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("depot", "", "bundle", oct23_day, {"cash": "10"}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "depot", {"cash": "10"}, oct23))
        store.upsert_result(db, store.Result("watchlist", "", "bundle", oct23_day, {"items": []}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "watchlist", {"items": []}, oct23))
        store.upsert_result(db, store.Result("markets", "", "bundle", oct23_day, {"fetched_at": oct23.isoformat()}))
        store.upsert_result(
            db,
            store.Result(
                "valuation", "PRIVATE-ID-1", "detail", oct23_day,
                {"fundamentals": {"last_checked_at": oct23.isoformat(), "retrieved_at": oct23.isoformat()}},
            ),
        )
        for symbol in ("AAA", "BRK/B"):
            key = company_key(symbol)
            store.upsert_company(db, store.Company(key, symbol, None, symbol, "stock", "USD", "NMS", ("default",)))
            store.upsert_dataset(db, store.Dataset(key, "prices", oct23_day, oct23, {"rows": 1}))
            store.upsert_result(db, store.Result("analysis", key, "theme:1:default", oct23_day, '{"v":1}'))

    first = export.export_from_path(db_path, tmp_path / "first")
    assert first["generated_at"] == oct23.isoformat()
    for area in ("depot", "watchlist", "markets", "fundamentals", "analysis"):
        assert first["source_times"][area] == {
            "oldest_at": oct23.isoformat(),
            "newest_at": oct23.isoformat(),
            "known_count": 1 if area != "analysis" else 2,
            "total_count": 1 if area != "analysis" else 2,
            "as_of": oct23_day.isoformat(),
        }

    # Add a successful company-only run for AAA at 2026-10-28 11:59 UTC.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("req-1", "request", oct28, oct28, "ok", "0.1.0"))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct28_day, oct28, {"rows": 2}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct28_day, '{"v":2}'))

    second = export.export_from_path(db_path, tmp_path / "second")
    assert second["generated_at"] == oct28.isoformat()
    for area in ("depot", "watchlist", "markets", "fundamentals"):
        assert second["source_times"][area]["oldest_at"] == oct23.isoformat()
        assert second["source_times"][area]["newest_at"] == oct23.isoformat()
    assert second["source_times"]["analysis"] == {
        "oldest_at": oct23.isoformat(),
        "newest_at": oct28.isoformat(),
        "known_count": 2,
        "total_count": 2,
        "as_of": oct28_day.isoformat(),
    }
    assert second["files"]["analysis/AAA"]["source_time"]["oldest_at"] == oct28.isoformat()
    assert second["files"]["analysis/BRK_B"]["source_time"]["oldest_at"] == oct23.isoformat()


def test_valuation_refresh_and_failed_fetches_preserve_source_times(tmp_path):
    """AC2/AC3/AC4 (#466): recalculation and failed fetches cannot advance data timestamps."""
    db_path = tmp_path / "master.sqlite"
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct23_day = date(2026, 10, 23)
    oct28_recalc = datetime(2026, 10, 28, 14, 0, tzinfo=UTC)
    oct28_day = date(2026, 10, 28)

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", oct23, oct23, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("watchlist", "", "bundle", oct23_day, {"items": []}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "watchlist", {"items": []}, oct23))
        store.upsert_result(db, store.Result("markets", "", "bundle", oct23_day, {"fetched_at": oct23.isoformat()}))
        store.upsert_company(db, store.Company("AAA", "AAA", None, "AAA", "stock", "USD", "NMS", ("default",)))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct23_day, oct23, {"rows": 1}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct23_day, '{"v":1}'))
        store.upsert_result(
            db,
            store.Result(
                "valuation", "PRIVATE-ISIN-001", "detail", oct23_day,
                {"fundamentals": {"last_checked_at": oct23.isoformat(), "retrieved_at": oct23.isoformat()}},
            ),
        )
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "valuation", {"rows": []}, oct23))

    # Recalculate valuation after failed attempts without changing fundamental inputs or analysis dataset.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("val-1", "request", oct28_recalc, oct28_recalc, "partial", "0.1.0"))
        store.upsert_snapshot(db, store.Snapshot(oct28_day, "valuation", {"rows": []}, oct28_recalc))
        store.upsert_result(
            db,
            store.Result(
                "valuation", "PRIVATE-ISIN-001", "detail", oct28_day,
                {
                    "fundamentals": {
                        "last_checked_at": oct23.isoformat(),
                        "retrieved_at": oct23.isoformat(),
                        "last_attempt_at": oct28_recalc.isoformat(),
                    }
                },
            ),
        )
        store.record_fetch_failure(db, "AAA", "prices", oct28_recalc, "timeout")

    recalculated = export.export_from_path(db_path, tmp_path / "recalc")
    assert recalculated["generated_at"] == oct28_recalc.isoformat()
    assert recalculated["source_times"]["fundamentals"] == {
        "oldest_at": oct23.isoformat(),
        "newest_at": oct23.isoformat(),
        "known_count": 1,
        "total_count": 1,
        "as_of": oct28_day.isoformat(),
    }
    for unchanged in ("watchlist", "markets", "analysis"):
        assert recalculated["source_times"][unchanged]["oldest_at"] == oct23.isoformat()
        assert recalculated["source_times"][unchanged]["newest_at"] == oct23.isoformat()

    # Add a newer input and an entry without timestamp to verify mixed-age coverage and privacy.
    oct28_fresh = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(
            db,
            store.Result(
                "valuation", "PRIVATE-ISIN-002", "detail", oct28_day,
                {"fundamentals": {"last_checked_at": None, "retrieved_at": oct28_fresh.isoformat()}},
            ),
        )
        store.upsert_result(
            db,
            store.Result(
                "valuation", "PRIVATE-ISIN-003", "detail", oct28_day,
                {"fundamentals": {"last_checked_at": None, "retrieved_at": None}},
            ),
        )

    mixed = export.export_from_path(db_path, tmp_path / "mixed")
    assert mixed["source_times"]["fundamentals"] == {
        "oldest_at": oct23.isoformat(),
        "newest_at": oct28_fresh.isoformat(),
        "known_count": 2,
        "total_count": 3,
        "as_of": oct28_day.isoformat(),
    }
    manifest_text = json.dumps(mixed)
    assert "PRIVATE-ISIN-001" not in manifest_text
    assert "PRIVATE-ISIN-002" not in manifest_text
    assert "PRIVATE-ISIN-003" not in manifest_text


def test_absent_watchlist_and_date_only_sources_never_invent_exact_times(tmp_path):
    """AC3 (#466): absent areas have no entry and date-only or malformed inputs keep null times."""
    db_path = tmp_path / "master.sqlite"
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", NOW, NOW, "ok", "0.1.0"))
        # Leftover snapshot row must not create a Watchlist timestamp when results are absent.
        store.upsert_snapshot(db, store.Snapshot(DAY, "watchlist", {"items": []}, NOW))
        # Date-only depot (no matching snapshot row) and markets (no fetched_at).
        store.upsert_result(db, store.Result("depot", "", "bundle", DAY, {"cash": "10"}))
        store.upsert_result(db, store.Result("markets", "", "bundle", DAY, {"groups": {}}))
        # Naive timestamp must not be accepted as exact UTC.
        store.upsert_result(db, store.Result("valuation", "X", "detail", DAY, {
            "fundamentals": {"last_checked_at": "2026-10-23T12:00:00"},
        }))
        store.upsert_company(db, store.Company("AAA", "AAA", None, "AAA", "stock", "USD", "NMS", ("default",)))
        store.upsert_company(db, store.Company("BBB", "BBB", None, "BBB", "stock", "USD", "NMS", ("default",)))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", DAY, '{"v":1}'))

    manifest = export.export_from_path(db_path, tmp_path / "out")
    source_times = manifest["source_times"]
    assert "watchlist" not in source_times
    for area in ("depot", "markets", "fundamentals"):
        assert source_times[area] == {
            "oldest_at": None,
            "newest_at": None,
            "known_count": 0,
            "total_count": 1,
            "as_of": DAY.isoformat(),
        }
    assert source_times["analysis"] == {
        "oldest_at": None,
        "newest_at": None,
        "known_count": 0,
        "total_count": 2,
        "as_of": DAY.isoformat(),
    }
    assert manifest["files"]["analysis/AAA"]["source_time"] == {
        "oldest_at": None,
        "newest_at": None,
        "known_count": 0,
        "total_count": 1,
        "as_of": DAY.isoformat(),
    }
    assert "source_time" not in manifest["files"]["analysis/BBB"]


@pytest.mark.parametrize("metadata", ["older", "malformed_json", "wrong_type", "invalid_time"])
def test_market_source_times_require_matching_bundle_metadata(tmp_path, metadata):
    """Use legacy times after a rollback and omit unusable source metadata (#580)."""
    db_path = tmp_path / "master.sqlite"
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("markets", "", "bundle", DAY, {"fetched_at": NOW}))
        source = NOW - timedelta(hours=1)
        payload = {
            "bundle_fetched_at": source if metadata == "older" else NOW,
            "quotes": source,
            "sentiment": "2026-10-23T12:00:00",
        }
        store.upsert_result(db, store.Result(
            "markets", "", "source_times", DAY, [] if metadata == "wrong_type" else payload,
        ))
        if metadata == "malformed_json":
            db.execute("UPDATE results SET payload = '{' WHERE scope = 'markets' AND name = 'source_times'")

    manifest = export.export_from_path(db_path, tmp_path / "out")
    oldest = {"older": NOW.isoformat(), "invalid_time": source.isoformat()}.get(metadata)
    assert manifest["source_times"]["markets"] == {
        "oldest_at": oldest,
        "newest_at": oldest,
        "known_count": int(oldest is not None),
        "total_count": 1 if metadata == "older" else 2,
        "as_of": DAY.isoformat(),
    }
