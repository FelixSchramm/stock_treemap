"""Tests for backend snapshot verification, switch-over runbook and scenario import."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from conftest import copy_snapshot, real_copy
from test_backend_r2 import FakeS3
from test_dcf import AT, flat_case
from test_fundamentals_config import entry as config_entry

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import export, store, verify
from portfolio_dashboard.backend.analysis_store import company_key
from portfolio_dashboard.backend.export import SNAPSHOT_SCHEMA
from portfolio_dashboard.backend.r2 import Publisher
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.demo import DEMO_TIMESTAMP
from portfolio_dashboard.fundamentals_config import load_fundamental_subjects
from portfolio_dashboard.private_store import APPLICATION_ID, PrivateDatabase
from portfolio_dashboard.scenarios import ScenarioRepository
from portfolio_dashboard.valuation_detail import new_document, save_scenario

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_scenarios.py"
RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "PI_BACKEND.md"


class _Missing404S3(FakeS3):
    """FakeS3 variant that raises botocore ClientError 404 like real R2."""

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return super().get_object(Bucket=Bucket, Key=Key)


def _write_manifest(directory: Path, manifest: dict) -> None:
    """Persist a modified manifest JSON file."""
    (directory / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _read_manifest(directory: Path) -> dict:
    """Read manifest.json from a snapshot directory."""
    return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))


def _seed_fresh_store(db_path: Path, now: datetime) -> None:
    """Create a synthetic master DB stamped at ``now`` with a Depot bundle and two companies."""
    day = now.date()
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("run-now", "daily", now, now, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("depot", "", "bundle", day, {"cash": "10"}))
        store.upsert_snapshot(db, store.Snapshot(day, "depot", {"cash": "10"}, now))
        for symbol in ("AAA", "BBB"):
            key = company_key(symbol)
            store.upsert_company(
                db,
                store.Company(
                    key, symbol, None, f"{symbol} Synthetic", "stock", "USD", "NMS",
                    ("default",), Decimal("1"), "share",
                ),
            )
            store.upsert_result(db, store.Result("analysis", key, "theme:1:default", day, "{}"))


def _seed_two_stocks_three_revisions(private_dir: Path) -> list[tuple[str, int, str]]:
    """Create a synthetic private store with two stocks and three revisions each."""
    config = private_dir.parent / "fundamentals.toml"
    if not config.exists():
        proof_dates = {"verified_at": AT, "class_count_verified_at": AT}
        values = (
            config_entry(**proof_dates),
            config_entry(isin="XX0000000002", symbol="SYN.B", share_class_id="synthetic-class-b", **proof_dates),
        )
        config.write_text(
            "".join(
                "[[fundamental]]\n"
                + "".join(
                    f"{key} = {json.dumps(value.isoformat() if isinstance(value, datetime) else value)}\n"
                    for key, value in item.items()
                )
                for item in values
            ),
            encoding="utf-8",
        )
    owners = load_fundamental_subjects(str(config)).subjects
    source, base_assumptions = flat_case()
    repository = ScenarioRepository(PrivateDatabase.for_backend(private_dir))
    for offset, owner in enumerate(owners):
        identity = owner.identity
        report_identity = replace(source.report, issuer_id=identity.issuer_id)
        report = replace(
            source,
            identity=identity,
            report=report_identity,
            input_version=f"{source.input_version}/{owner.owner_digest()}",
            capital_structure=owner.capital_structure(source.shares_period.as_of),
            observations=tuple(
                replace(o, report=report_identity, provenance=replace(o.provenance, source=identity.source))
                for o in source.observations
            ),
        )
        doc = new_document(report, AT + timedelta(days=offset))
        for rev in (1, 2, 3):
            updated = replace(
                base_assumptions,
                inputs=doc.inputs,
                version=f"synthetic-v{rev}",
                safety_margin=Decimal("0.1") * rev,
            )
            doc = repository.save(save_scenario(doc, updated, AT + timedelta(days=offset, minutes=rev)))
        assert doc.revision == 3
    with closing(sqlite3.connect(private_dir / "private.sqlite3")) as conn:
        return conn.execute(
            "SELECT instrument_id, revision, payload FROM scenario_versions ORDER BY instrument_id, revision"
        ).fetchall()


def test_verify_dir_passes_on_fresh_demo_export(demo_export_dir: Path, capsys):
    """AC1: verify --dir passes on a fresh demo export relative to DEMO_TIMESTAMP."""
    snapshot_dir = demo_export_dir

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is True
    assert result.errors == ()
    assert result.snapshot_schema == SNAPSHOT_SCHEMA
    assert result.objects_checked == 5
    assert result.companies_checked == 4
    summary = result.format_summary()
    assert "bestanden" in summary
    assert f"Schema: {SNAPSHOT_SCHEMA}" in summary

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return (DEMO_TIMESTAMP + timedelta(hours=1)).astimezone(tz) if tz else DEMO_TIMESTAMP + timedelta(hours=1)

    with patch.object(verify, "datetime", _FixedDatetime):
        exit_code = cli.main(["verify", "--dir", str(snapshot_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "bestanden" in captured.out
    assert captured.err == ""


def test_verify_dir_passes_with_wall_clock_now(tmp_path: Path, capsys):
    """CLI verify --dir succeeds without clock patching on a current snapshot."""
    db_path = tmp_path / "master.sqlite"
    snapshot_dir = tmp_path / "snap"
    _seed_fresh_store(db_path, datetime.now(UTC) - timedelta(minutes=5))
    export.export_from_path(db_path, snapshot_dir)

    exit_code = cli.main(["verify", "--dir", str(snapshot_dir)])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "bestanden" in captured.out
    assert "Unternehmen geprüft: 2" in captured.out


def test_verify_fails_on_deleted_analysis_file(demo_export_dir: Path, tmp_path: Path, capsys):
    """AC2: A deleted analysis file fails with a German reason naming the file."""
    snapshot_dir = copy_snapshot(demo_export_dir, tmp_path / "demo")
    manifest = _read_manifest(snapshot_dir)
    deleted_obj = manifest["files"]["analysis/MSFT"]["object"]
    (snapshot_dir / deleted_obj).unlink()

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("fehlt" in err and deleted_obj in err for err in result.errors)

    exit_code = cli.main(["verify", "--dir", str(snapshot_dir)])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert deleted_obj in captured.err
    assert "fehlgeschlagen" in captured.err


def test_verify_fails_on_wrong_hash_and_tampered_bytes(demo_export_dir: Path, tmp_path: Path):
    """AC2: Wrong manifest sha256 or mutated object bytes fail naming the file."""
    snapshot_dir = copy_snapshot(demo_export_dir, tmp_path / "demo")
    manifest = _read_manifest(snapshot_dir)
    target_obj = manifest["files"]["analysis/ORCL"]["object"]
    path = real_copy(snapshot_dir / target_obj)
    path.write_bytes(path.read_bytes() + b"tampered")

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("SHA-256" in err and target_obj in err for err in result.errors)
    assert any("Dateigröße" in err and target_obj in err for err in result.errors)

    # Same size, wrong sha256 recorded in manifest.
    snapshot_dir_b = copy_snapshot(demo_export_dir, tmp_path / "demo_b")
    manifest = _read_manifest(snapshot_dir_b)
    manifest["files"]["analysis/ORCL"]["sha256"] = "0" * 64
    _write_manifest(snapshot_dir_b, manifest)

    result = verify.verify_directory(snapshot_dir_b, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("SHA-256" in err and target_obj in err for err in result.errors)


def test_verify_fails_on_higher_snapshot_schema(demo_export_dir: Path, tmp_path: Path):
    """AC2: A higher snapshot_schema fails with a German reason naming the version."""
    snapshot_dir = copy_snapshot(demo_export_dir, tmp_path / "demo")
    manifest = _read_manifest(snapshot_dir)
    higher = SNAPSHOT_SCHEMA + 1
    manifest["snapshot_schema"] = higher
    _write_manifest(snapshot_dir, manifest)

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("snapshot_schema" in err and str(higher) in err and str(SNAPSHOT_SCHEMA) in err for err in result.errors)


def test_verify_checks_freshness_company_coverage_and_edge_cases(demo_export_dir: Path, tmp_path: Path):
    """Stale timestamp, future timestamp, missing manifest/core/company and symlinks fail."""
    snapshot_dir = copy_snapshot(demo_export_dir, tmp_path / "demo")

    stale = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=30))
    assert stale.ok is False
    assert any("zu alt" in err for err in stale.errors)

    future = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP - timedelta(minutes=1))
    assert future.ok is False
    assert any("Zukunft" in err for err in future.errors)

    # Drop one company's entry from manifest.files while keeping its object on disk.
    manifest = _read_manifest(snapshot_dir)
    del manifest["files"]["analysis/SAP.DE"]
    _write_manifest(snapshot_dir, manifest)
    missing_company = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert missing_company.ok is False
    assert any("SAP.DE" in err and "Analysedatei fehlt" in err for err in missing_company.errors)

    # Corrupt core objects (non-gzip, truncated gzip -> EOFError, corrupt deflate -> zlib.error)
    # fail cleanly with a German message naming the core object.
    corrupt_dir = copy_snapshot(demo_export_dir, tmp_path / "corrupt")
    for payload in (b"not-gzip", b"\x1f\x8b\x08\x00", b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff\xff\xff\xff"):
        manifest = _read_manifest(corrupt_dir)
        core_obj = manifest["files"]["core"]["object"]
        (corrupt_dir / core_obj).write_bytes(payload)
        manifest["files"]["core"]["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest["files"]["core"]["size"] = len(payload)
        _write_manifest(corrupt_dir, manifest)
        unreadable = verify.verify_directory(corrupt_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
        assert unreadable.ok is False
        assert any(core_obj in err and "nicht gelesen" in err for err in unreadable.errors)

    # Invalid JSON manifest and missing directory.
    (corrupt_dir / "manifest.json").write_text("{broken", encoding="utf-8")
    invalid_json = verify.verify_directory(corrupt_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert invalid_json.ok is False
    assert any("UTF-8-JSON" in err for err in invalid_json.errors)

    missing_dir = verify.verify_directory(tmp_path / "does-not-exist", now=DEMO_TIMESTAMP)
    assert missing_dir.ok is False
    assert any("Manifest fehlt" in err for err in missing_dir.errors)

    # Symlinked object is rejected as absent.
    link_dir = copy_snapshot(demo_export_dir, tmp_path / "linked")
    link_manifest = _read_manifest(link_dir)
    obj_name = link_manifest["files"]["analysis/MSFT"]["object"]
    obj_path = link_dir / obj_name
    outside = tmp_path / "outside.sqlite.gz"
    obj_path.rename(outside)
    obj_path.symlink_to(outside)
    symlink_res = verify.verify_directory(link_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert symlink_res.ok is False
    assert any(obj_name in err and "fehlt" in err for err in symlink_res.errors)

    # Naive now raises ValueError.
    with pytest.raises(ValueError, match="timezone-aware"):
        verify.verify_directory(link_dir, now=datetime(2026, 10, 23, 12, 0))


def test_verify_r2_and_cli_default_target(tmp_path: Path, capsys):
    """Default CLI verify checks R2 via load_publisher and handles defects and config errors."""
    now = datetime.now(UTC) - timedelta(minutes=10)
    db_path = tmp_path / "master.sqlite"
    snap_dir = tmp_path / "snap"
    _seed_fresh_store(db_path, now)
    manifest = export.export_from_path(db_path, snap_dir)

    client = _Missing404S3()
    bucket = "synthetic-bucket"
    client.put_object(Bucket=bucket, Key="data/manifest.json", Body=(snap_dir / "manifest.json").read_bytes())
    for entry in manifest["files"].values():
        name = entry["object"]
        client.put_object(Bucket=bucket, Key=f"data/{name}", Body=(snap_dir / name).read_bytes())

    ok_result = verify.verify_r2(client, bucket, now=now + timedelta(minutes=10))
    assert ok_result.ok is True
    assert ok_result.source == f"r2://{bucket}/data"

    with patch.object(cli, "load_publisher", return_value=Publisher(client, bucket)):
        assert cli.main(["verify"]) == 0
    assert "bestanden" in capsys.readouterr().out

    # Delete one analysis object in R2.
    deleted = manifest["files"]["analysis/AAA"]["object"]
    client.delete_object(Bucket=bucket, Key=f"data/{deleted}")
    failed = verify.verify_r2(client, bucket, now=now + timedelta(minutes=10))
    assert failed.ok is False
    assert any(deleted in err and "fehlt" in err for err in failed.errors)

    # Missing manifest in R2.
    empty = _Missing404S3()
    assert verify.verify_r2(empty, bucket, now=now).ok is False

    # Missing R2 configuration exits 1 cleanly.
    with patch.object(cli, "load_publisher", side_effect=ConfigurationError("Backend-Konfiguration fehlt: R2_BUCKET.")):
        assert cli.main(["verify"]) == 1
    assert "R2_BUCKET" in capsys.readouterr().err


def test_import_scenarios_copies_two_stocks_three_revisions_idempotently(tmp_path: Path):
    """AC3: import_scenarios.py copies two stocks x three revisions; re-run changes nothing."""
    source_dir = tmp_path / "source_private"
    target_dir = tmp_path / "target_private"
    expected_rows = _seed_two_stocks_three_revisions(source_dir)
    assert len(expected_rows) == 6
    assert len({row[0] for row in expected_rows}) == 2

    source_file = source_dir / "private.sqlite3"
    env = {**os.environ, "PORTFOLIO_PRIVATE_DATA_DIR": str(target_dir)}

    first = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr
    assert "6 Revisionen kopiert" in first.stdout
    assert "2 Aktien" in first.stdout

    target_file = target_dir / "private.sqlite3"
    with closing(sqlite3.connect(target_file)) as conn:
        actual_rows = conn.execute(
            "SELECT instrument_id, revision, payload FROM scenario_versions ORDER BY instrument_id, revision"
        ).fetchall()
    assert actual_rows == expected_rows

    before_bytes = target_file.read_bytes()
    second = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert second.returncode == 0, second.stderr
    assert "0 Revisionen kopiert" in second.stdout
    assert "6 unverändert übersprungen" in second.stdout
    assert target_file.read_bytes() == before_bytes


def test_import_scenarios_rejects_conflicts_and_invalid_inputs(tmp_path: Path):
    """Conflicting revisions, missing env/file and incompatible DB abort without mutating target."""
    source_dir = tmp_path / "source_private"
    target_dir = tmp_path / "target_private"
    rows = _seed_two_stocks_three_revisions(source_dir)
    source_file = source_dir / "private.sqlite3"
    env = {**os.environ, "PORTFOLIO_PRIVATE_DATA_DIR": str(target_dir)}

    # Missing env var.
    missing_env = {k: v for k, v in os.environ.items() if k != "PORTFOLIO_PRIVATE_DATA_DIR"}
    res = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=missing_env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 1
    assert "PORTFOLIO_PRIVATE_DATA_DIR" in res.stderr

    # Missing source file.
    res = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path / "missing.sqlite3")],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 1
    assert "Quelldatei" in res.stderr

    # Incompatible SQLite file.
    bad_db = tmp_path / "bad.sqlite3"
    with closing(sqlite3.connect(bad_db)) as conn:
        conn.execute("CREATE TABLE other (x INTEGER)")
        conn.commit()
    res = subprocess.run(
        [sys.executable, str(SCRIPT), str(bad_db)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert res.returncode == 1

    # Seed target with first stock/rev 1 matching source, then tamper rev 1 in a copy of source.
    first_import = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert first_import.returncode == 0
    target_file = target_dir / "private.sqlite3"
    before = target_file.read_bytes()

    tampered_source = tmp_path / "tampered.sqlite3"
    tampered_source.write_bytes(source_file.read_bytes())
    inst_id, rev, payload = rows[0]
    parsed = json.loads(payload)
    parsed["document"]["changed_at"] = "2026-10-24T00:00:00+00:00"
    with closing(sqlite3.connect(tampered_source)) as conn:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
        conn.execute(
            "UPDATE scenario_versions SET payload = ? WHERE instrument_id = ? AND revision = ?",
            (json.dumps(parsed), inst_id, rev),
        )
        conn.commit()
    conflict = subprocess.run(
        [sys.executable, str(SCRIPT), str(tampered_source)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert conflict.returncode == 1
    assert "Konflikt" in conflict.stderr
    assert target_file.read_bytes() == before


def test_import_scenarios_supports_v3_source_and_preserves_target_receipts(
    tmp_path: Path, monkeypatch
):
    """Importing from schema 3 upgrades target to 4 and leaves existing receipts intact."""
    import portfolio_dashboard.private_store as storage
    from portfolio_dashboard.scenarios import ScenarioRepository

    source_dir = tmp_path / "source_v3"
    target_dir = tmp_path / "target_v4"
    with monkeypatch.context() as previous_app:
        previous_app.setattr(storage, "SCHEMA_VERSION", 3)
        rows = _seed_two_stocks_three_revisions(source_dir)
    source_file = source_dir / "private.sqlite3"
    with closing(sqlite3.connect(source_file)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3

    env = {**os.environ, "PORTFOLIO_PRIVATE_DATA_DIR": str(target_dir)}
    first = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr

    # Record a receipt-backed revision 4 in the target, then re-run import from v3.
    target_repo = ScenarioRepository(PrivateDatabase.for_backend(target_dir))
    first_inst_id = rows[0][0]
    with closing(sqlite3.connect(target_dir / "private.sqlite3")) as conn:
        rev3_payload = conn.execute(
            "SELECT payload FROM scenario_versions WHERE instrument_id = ? AND revision = 3",
            (first_inst_id,),
        ).fetchone()[0]
    from portfolio_dashboard.scenario_codec import decode_document

    rev3 = decode_document(rev3_payload)
    rev4 = target_repo.submit(
        "req-import-keep", rev3.originals.identity, rev3, base_revision=3
    )
    assert rev4.revision == 4

    rerun = subprocess.run(
        [sys.executable, str(SCRIPT), str(source_file)],
        env=env, capture_output=True, text=True, check=False,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert "6 unverändert übersprungen" in rerun.stdout
    with closing(sqlite3.connect(target_dir / "private.sqlite3")) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute(
            "SELECT request_id, revision FROM scenario_request_receipts"
        ).fetchall() == [("req-import-keep", 4)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_runbook_umstellung_section_order():
    """Runbook documents Umstellung in the required order plus scenario import."""
    text = RUNBOOK.read_text(encoding="utf-8")
    assert "## Umstellung" in text
    section = text.split("## Umstellung", 1)[1]
    markers = [
        "R2 und Env-Datei einrichten",
        "backend_update.sh --ref agents/pi-backend",
        "backend daily",
        "backend verify",
        "App lokal gegen R2",
        "[r2]",
        "main",
    ]
    positions = [section.index(marker) for marker in markers]
    assert positions == sorted(positions)
    assert "scripts/import_scenarios.py" in section
    assert "VALUATION_DETAIL.md" in section


def test_verify_rejects_stale_depot_despite_fresh_manifest_on_dir_and_r2(tmp_path: Path):
    """AC2/AC3 (#467): dir and fake R2 verify reject a five-day-old Depot after a company-only run."""
    from portfolio_dashboard.backend import store

    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct23_day = oct23.date()
    oct28_1159 = datetime(2026, 10, 28, 11, 59, tzinfo=UTC)
    oct28_1200 = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    oct28_day = oct28_1159.date()

    db_path = tmp_path / "master.sqlite"
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", oct23, oct23, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("depot", "", "bundle", oct23_day, {"cash": "10"}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "depot", {"cash": "10"}, oct23))
        store.upsert_company(db, store.Company("AAA", "AAA", None, "AAA", "stock", "USD", "NMS", ("default",)))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct23_day, oct23, {"rows": 2}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct23_day, '{"v":2}'))

    # Request-only company refresh moves generated_at forward while Depot remains Oct 23.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("req-1", "request", oct28_1159, oct28_1159, "ok", "0.1.0"))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct28_day, oct28_1159, {"rows": 3}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct28_day, '{"v":2}'))

    snap_dir = tmp_path / "snap"
    manifest = export.export_from_path(db_path, snap_dir)
    client = _Missing404S3()
    bucket = "synthetic-bucket"
    client.put_object(Bucket=bucket, Key="data/manifest.json", Body=(snap_dir / "manifest.json").read_bytes())
    for entry in manifest["files"].values():
        name = entry["object"]
        client.put_object(Bucket=bucket, Key=f"data/{name}", Body=(snap_dir / name).read_bytes())

    dir_res = verify.verify_directory(snap_dir, now=oct28_1200)
    r2_res = verify.verify_r2(client, bucket, now=oct28_1200)
    for res in (dir_res, r2_res):
        assert res.ok is False
        assert res.depot_fallback is False
        assert res.depot_at == oct23
        assert any("source_times.depot" in err and "2026-10-23T12:00:00+00:00" in err and "120.0 h" in err for err in res.errors)

    # Actual Depot refresh clears verification even when optional areas (watchlist, markets) are absent.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("depot", "", "bundle", oct28_day, {"cash": "12"}))
        store.upsert_snapshot(db, store.Snapshot(oct28_day, "depot", {"cash": "12"}, oct28_1159))
    fresh_dir = tmp_path / "fresh"
    fresh_manifest = export.export_from_path(db_path, fresh_dir)
    assert "watchlist" not in fresh_manifest["source_times"]
    assert verify.verify_directory(fresh_dir, now=oct28_1200).ok is True


def test_verify_threshold_fallback_and_unknown_depot_age(demo_export_dir: Path, tmp_path: Path):
    """AC2 (#467): 30h threshold stays distinct from UI calendar; legacy fallback and unknown age are clear."""
    # Legacy manifest without source_times uses clear fallback.
    legacy_dir = copy_snapshot(demo_export_dir, tmp_path / "legacy")
    legacy_manifest = _read_manifest(legacy_dir)
    legacy_manifest.pop("source_times", None)
    _write_manifest(legacy_dir, legacy_manifest)
    legacy = verify.verify_directory(legacy_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert legacy.ok is True
    assert legacy.depot_fallback is True
    assert "Rückfall auf generated_at" in legacy.format_summary()

    snap_dir = copy_snapshot(demo_export_dir, tmp_path / "modern")
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct28_1200 = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)

    # Weekend boundary: Friday Oct 23 12:00 UTC to Monday Oct 26 07:00 UTC is 67h >= 30h verifier limit.
    manifest = _read_manifest(snap_dir)
    manifest["generated_at"] = datetime(2026, 10, 26, 6, 55, tzinfo=UTC).isoformat()
    manifest["source_times"] = {
        "depot": {
            "oldest_at": oct23.isoformat(),
            "newest_at": oct23.isoformat(),
            "known_count": 1,
            "total_count": 1,
            "as_of": "2026-10-23",
        },
    }
    _write_manifest(snap_dir, manifest)
    weekend = verify.verify_directory(snap_dir, now=datetime(2026, 10, 26, 7, 0, tzinfo=UTC))
    assert weekend.ok is False
    assert any("67.0 h" in err for err in weekend.errors)

    # 25h old Depot is under the 30h verifier threshold (even though UI trading-day rule marks it stale).
    tue_1200 = datetime(2026, 10, 27, 11, 0, tzinfo=UTC)
    manifest["generated_at"] = oct28_1200.isoformat()
    manifest["source_times"]["depot"] = {
        "oldest_at": tue_1200.isoformat(),
        "newest_at": tue_1200.isoformat(),
        "known_count": 1,
        "total_count": 1,
        "as_of": "2026-10-27",
    }
    _write_manifest(snap_dir, manifest)
    assert verify.verify_directory(snap_dir, now=oct28_1200).ok is True

    # Invalid / missing / date-only / future depot timestamps all fail cleanly.
    bad_cases = [
        ({}, "source_times.depot fehlt"),
        ({"depot": "bad"}, "kein JSON-Objekt"),
        ({"depot": {"oldest_at": None, "newest_at": None, "as_of": "2026-10-23"}}, "2026-10-23"),
        ({"depot": {"oldest_at": oct28_1200.isoformat(), "newest_at": oct23.isoformat()}}, "unbekannt"),
        ({"depot": {"oldest_at": (oct28_1200 + timedelta(minutes=5)).isoformat(), "newest_at": (oct28_1200 + timedelta(minutes=5)).isoformat()}}, "Zukunft"),
    ]
    for source_times, expected in bad_cases:
        manifest["source_times"] = source_times
        _write_manifest(snap_dir, manifest)
        res = verify.verify_directory(snap_dir, now=oct28_1200)
        assert res.ok is False
        assert any(expected in err for err in res.errors), (source_times, res.errors)

    manifest["source_times"] = "invalid"
    _write_manifest(snap_dir, manifest)
    non_dict = verify.verify_directory(snap_dir, now=oct28_1200)
    assert non_dict.ok is False
    assert any("kein JSON-Objekt" in err for err in non_dict.errors)


def _backup_sqlite_safe(source_file: Path, target_file: Path) -> None:
    """Create a consistent SQLite-safe copy with owner-only permissions."""
    target_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(f"{source_file.resolve().as_uri()}?mode=ro", uri=True)) as src, closing(
        sqlite3.connect(target_file)
    ) as dst:
        src.backup(dst)
    target_file.chmod(0o600)


def _rehearse_restore(
    master_backup: Path,
    private_backup: Path | None,
    target_root: Path,
    *,
    expected_receipt_ids: tuple[str, ...] = (),
) -> tuple[bool, list[str]]:
    """Restore both synthetic artifacts into new directories and check consistency.

    Never mutates the backup files and never opens a missing private path with
    ``PrivateDatabase.for_backend`` (which would create an empty database).
    """
    import gzip

    errors: list[str] = []
    target_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    restored_master = target_root / "master.sqlite"
    private_dir = target_root / "private"
    private_dir.mkdir(mode=0o700, exist_ok=True)
    restored_private = private_dir / "private.sqlite3"

    if not master_backup.is_file():
        errors.append("Master-Sicherung fehlt.")
        return False, errors
    try:
        raw_master = gzip.decompress(master_backup.read_bytes())
        restored_master.write_bytes(raw_master)
        restored_master.chmod(0o600)
        with closing(sqlite3.connect(f"{restored_master.as_uri()}?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                errors.append("Master-Sicherung: integrity_check fehlgeschlagen.")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                errors.append("Master-Sicherung: foreign_key_check fehlgeschlagen.")
    except (OSError, EOFError, sqlite3.DatabaseError):
        errors.append("Master-Sicherung ist beschädigt oder unlesbar.")
        return False, errors

    if private_backup is None or not private_backup.is_file():
        errors.append(
            "Unvollständige Wiederherstellung: separate private Sicherung (private.sqlite3) fehlt."
        )
        return False, errors

    try:
        _backup_sqlite_safe(private_backup, restored_private)
    except (OSError, sqlite3.DatabaseError):
        if restored_private.exists():
            restored_private.unlink()
        errors.append(
            "Unvollständige Wiederherstellung: private Sicherung ist beschädigt."
        )
        return False, errors

    with closing(sqlite3.connect(f"{restored_private.as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            errors.append("Private Sicherung: integrity_check fehlgeschlagen.")
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            errors.append("Private Sicherung: foreign_key_check fehlgeschlagen.")
        if conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            errors.append("Private Sicherung: unbekannte application_id.")
        if conn.execute("PRAGMA user_version").fetchone()[0] != 4:
            errors.append("Private Sicherung: unerwartete Schemaversion.")
        private_receipts = {
            row[0] for row in conn.execute("SELECT request_id FROM scenario_request_receipts")
        }

    with closing(sqlite3.connect(f"{restored_master.as_uri()}?mode=ro", uri=True)) as conn:
        queued_valuation_ids = {
            row[0]
            for row in conn.execute("SELECT id FROM request_queue WHERE kind = 'valuation'")
        }
    missing_receipts = sorted(
        set(expected_receipt_ids) & queued_valuation_ids - private_receipts
    )
    if missing_receipts:
        errors.append(
            "Unpassender Wiederherstellungspunkt: Beleg(e) fehlen in der privaten Sicherung: "
            + ", ".join(missing_receipts)
        )
    return not errors, errors


def _seed_restore_drill_environment(tmp_path: Path, monkeypatch):
    """Build isolated original master + private stores with 3+ revisions and a DCF receipt."""
    from portfolio_dashboard.backend import daily, valuation
    from portfolio_dashboard.backend.settings import load_settings
    from portfolio_dashboard.dcf import calculate_scenario
    from portfolio_dashboard.fundamentals_loader import (
        FundamentalsBundle,
        FundamentalsEntry,
        FundamentalsStatus,
    )
    from portfolio_dashboard.models import (
        PortfolioSnapshot,
        Position,
        Provenance,
        SnapshotStatus,
        Valuation,
        ValuationSource,
        ValueStatus,
    )
    from portfolio_dashboard.refresh import DashboardBundle
    from portfolio_dashboard.returns import portfolio_returns
    from portfolio_dashboard.scenario_codec import decode_document
    from portfolio_dashboard.valuations import value_portfolio

    fake_home = tmp_path / "home"
    fake_home.mkdir(mode=0o700)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    orig_root = tmp_path / "original"
    orig_private = orig_root / "private"
    orig_private.mkdir(mode=0o700, parents=True)
    orig_master = orig_root / "master.sqlite"
    orig_config = orig_root / "fundamentals.toml"

    # Seed two synthetic stocks with 3 revisions each using the shared fixture helper.
    initial_rows = _seed_two_stocks_three_revisions(orig_private)
    assert len(initial_rows) == 6
    first_inst_id = initial_rows[0][0]
    rev3_payload = next(
        payload for inst_id, rev, payload in initial_rows if inst_id == first_inst_id and rev == 3
    )
    rev3_doc = decode_document(rev3_payload)

    # Commit a 4th revision with a DCF request receipt in the same transaction.
    request_id = "11111111-1111-4111-8111-111111111111"
    sunday = AT + timedelta(days=3, hours=12)
    source, base_assumptions = flat_case()
    updated_assumptions = replace(
        base_assumptions,
        inputs=rev3_doc.inputs,
        version="synthetic-v4-receipt",
        safety_margin=Decimal("0.2"),
    )
    candidate_doc = save_scenario(rev3_doc, updated_assumptions, sunday)
    repository = ScenarioRepository(PrivateDatabase.for_backend(orig_private))
    rev4_doc = repository.submit(
        request_id, rev3_doc.originals.identity, candidate_doc, base_revision=3
    )
    assert rev4_doc.revision == 4

    owners = load_fundamental_subjects(str(orig_config)).subjects
    listings = tuple(owner.identity.listing for owner in owners)
    entries = {}
    for owner in owners:
        identity = owner.identity
        report_identity = replace(source.report, issuer_id=identity.issuer_id)
        report = replace(
            source,
            identity=identity,
            report=report_identity,
            input_version=f"{source.input_version}/{owner.owner_digest()}",
            capital_structure=owner.capital_structure(source.shares_period.as_of),
            observations=tuple(
                replace(o, report=report_identity, provenance=replace(o.provenance, source=identity.source))
                for o in source.observations
            ),
        )
        entries[identity.listing.instrument] = FundamentalsEntry(
            FundamentalsStatus.CURRENT,
            identity,
            report_set=report,
            retrieved_at=AT,
            last_checked_at=sunday,
        )

    def fake_load_bundles(config, stored_closes, *, day, source=None):
        snapshot = PortfolioSnapshot(
            sunday,
            SnapshotStatus.COMPLETE,
            tuple(
                Position(
                    f"Synthetic stock {idx}",
                    Decimal(1),
                    listing.instrument,
                    None,
                    idx,
                    sunday,
                    valuation=Valuation(
                        Decimal(80),
                        ValueStatus.AVAILABLE,
                        Provenance(ValuationSource.PROVIDER, sunday, AT, "yfinance"),
                        listing.instrument.quote_unit,
                    ),
                )
                for idx, listing in enumerate(listings, 1)
            ),
        )
        portfolio = value_portfolio(snapshot, listings)
        bundle = DashboardBundle(True, snapshot, portfolio, portfolio_returns(portfolio), {}, {}, sunday)
        return bundle, None, listings, {}, None

    class _FakeLoader:
        def load(self, instruments, *, refresh):
            return FundamentalsBundle({inst: entries[inst] for inst in instruments}, sunday)

    env = {
        "DEPOT_DB_PATH": str(orig_master),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": str(orig_private),
        "PORTFOLIO_FUNDAMENTALS_FILE": str(orig_config),
    }
    monkeypatch.setattr(daily, "_load_bundles", fake_load_bundles)
    monkeypatch.setattr(valuation, "_build_loader", lambda *args, **kwargs: _FakeLoader())
    settings = load_settings(env)
    assert daily.run_daily(settings, step="depot-watchlist", clock=lambda: sunday).status == "ok"
    assert daily.run_daily(settings, step="valuation", clock=lambda: sunday).status == "ok"

    # Seed historical rows that the compact backup must preserve and live_quotes it must empty.
    first_listing = next(
        listing for listing in listings if listing.instrument.instrument_id == first_inst_id
    )
    with closing(store.open_store(orig_master)) as db, db:
        first_symbol = first_listing.instrument.provider_mapping.symbol
        store.upsert_price(
            db,
            store.Price(first_symbol, sunday.date(), Decimal("79"), Decimal("81"), Decimal("78"), Decimal("80"), None, 10),
        )
        store.upsert_dataset(db, store.Dataset(first_symbol, "info", sunday.date(), sunday, {"synthetic": True}))
        store.upsert_live_quote(db, store.LiveQuote(first_symbol, sunday, {"price": Decimal("80")}))
        store.upsert_alert(db, store.Alert("daily_failed", sunday.date()))
        val_run_id = db.execute("SELECT id FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()[0]
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at, run_id, finished_at) VALUES (?, 'valuation', ?, ?, ?)",
            (request_id, sunday.isoformat(), val_run_id, sunday.isoformat()),
        )

    expected_dcf = calculate_scenario(
        rev4_doc.effective_report_set(), rev4_doc.scenarios[0].assumptions
    ).result

    return {
        "home": fake_home,
        "sunday": sunday,
        "orig_master": orig_master,
        "orig_private": orig_private,
        "orig_config": orig_config,
        "request_id": request_id,
        "first_instrument": first_listing.instrument,
        "rev3_doc": rev3_doc,
        "candidate_doc": candidate_doc,
        "rev4_doc": rev4_doc,
        "expected_value_per_share": expected_dcf.value_per_share,
    }


def test_restore_drill_recovers_master_and_private_and_rebuilds_valuation(tmp_path: Path, monkeypatch):
    """AC1/AC2 (#470): backup both stores, restore to empty dirs, verify history and rebuild valuation."""
    import gzip

    from portfolio_dashboard.backend import daily, valuation
    from portfolio_dashboard.backend.settings import load_settings
    from portfolio_dashboard.scenarios import ScenarioConflict

    ctx = _seed_restore_drill_environment(tmp_path, monkeypatch)
    day = ctx["sunday"].date()
    orig_master_before = ctx["orig_master"].read_bytes()
    orig_private_before = (ctx["orig_private"] / "private.sqlite3").read_bytes()

    with closing(sqlite3.connect(ctx["orig_private"] / "private.sqlite3")) as conn:
        expected_versions = conn.execute(
            "SELECT instrument_id, revision, payload FROM scenario_versions ORDER BY instrument_id, revision"
        ).fetchall()
        expected_receipts = conn.execute(
            "SELECT request_id, identity_key, base_revision, intent_sha256, instrument_id, revision "
            "FROM scenario_request_receipts ORDER BY request_id"
        ).fetchall()
    assert len(expected_versions) == 7
    assert len(expected_receipts) == 1

    # Create both synthetic backup artifacts using SQLite-safe copies.
    client = FakeS3()
    publisher = Publisher(client, "synthetic-bucket")
    publisher.backup(ctx["orig_master"], day)
    master_backup = ctx["home"] / f".local/share/depot-backend/backups/master-{day}.sqlite.gz"
    assert master_backup.is_file()
    assert (master_backup.stat().st_mode & 0o777) == 0o600
    assert client.objects[f"backup/{master_backup.name}"] == master_backup.read_bytes()

    private_backup = tmp_path / "private_backups" / f"private-{day}.sqlite3"
    _backup_sqlite_safe(ctx["orig_private"] / "private.sqlite3", private_backup)
    # Private store must stay separate and never be uploaded to fake R2.
    assert not any("private" in key for key in client.objects)

    # Restore both artifacts into brand-new empty directories.
    restore_root = tmp_path / "restored"
    ok, errors = _rehearse_restore(
        master_backup,
        private_backup,
        restore_root,
        expected_receipt_ids=(ctx["request_id"],),
    )
    assert ok is True, errors
    restored_master = restore_root / "master.sqlite"
    restored_private = restore_root / "private"
    restored_private_file = restored_private / "private.sqlite3"
    assert (restored_master.stat().st_mode & 0o777) == 0o600
    assert (restored_private.stat().st_mode & 0o777) == 0o700
    assert (restored_private_file.stat().st_mode & 0o777) == 0o600

    # AC1: integrity checks, full revision history and committed request receipt preserved.
    with closing(sqlite3.connect(restored_private_file)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute(
            "SELECT instrument_id, revision, payload FROM scenario_versions ORDER BY instrument_id, revision"
        ).fetchall() == expected_versions
        assert conn.execute(
            "SELECT request_id, identity_key, base_revision, intent_sha256, instrument_id, revision "
            "FROM scenario_request_receipts ORDER BY request_id"
        ).fetchall() == expected_receipts

    restored_repo = ScenarioRepository(PrivateDatabase.for_backend(restored_private))
    verified = restored_repo.verify_receipt(
        ctx["request_id"],
        ctx["rev3_doc"].originals.identity,
        ctx["candidate_doc"],
        base_revision=3,
    )
    assert verified is not None and verified.revision == 4

    # Duplicate replay check on restored store: exact replay returns rev 4, tampered reuse conflicts.
    replayed = restored_repo.submit(
        ctx["request_id"],
        ctx["rev3_doc"].originals.identity,
        ctx["candidate_doc"],
        base_revision=3,
    )
    assert replayed.revision == 4
    with closing(sqlite3.connect(restored_private_file)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scenario_versions").fetchone()[0] == 7
        assert conn.execute("SELECT COUNT(*) FROM scenario_request_receipts").fetchone()[0] == 1
    tampered = save_scenario(
        ctx["rev3_doc"],
        replace(ctx["candidate_doc"].scenarios[0].assumptions, version="synthetic-v4-tampered"),
        ctx["sunday"],
    )
    with pytest.raises(ScenarioConflict):
        restored_repo.submit(
            ctx["request_id"],
            ctx["rev3_doc"].originals.identity,
            tampered,
            base_revision=3,
        )

    # AC2: compact master keeps historical rows while results and live_quotes start empty.
    with closing(store.open_store(restored_master)) as db:
        assert [row[0] for row in db.execute("PRAGMA integrity_check")] == ["ok"]
        for empty_table in ("results", "live_quotes"):
            assert db.execute(f"SELECT COUNT(*) FROM {empty_table}").fetchone()[0] == 0
        for kept_table in ("runs", "companies", "prices", "datasets", "fetches", "snapshots", "alerts", "request_queue"):
            assert db.execute(f"SELECT COUNT(*) FROM {kept_table}").fetchone()[0] > 0
        assert tuple(db.execute(
            "SELECT id, kind FROM request_queue WHERE id = ?", (ctx["request_id"],)
        ).fetchone()) == (ctx["request_id"], "valuation")

    # Rebuild with fake providers and verify the exported snapshot valuation matches rev 4.
    rebuild_time = ctx["sunday"] + timedelta(minutes=10)
    restored_env = {
        "DEPOT_DB_PATH": str(restored_master),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": str(restored_private),
        "PORTFOLIO_FUNDAMENTALS_FILE": str(ctx["orig_config"]),
    }
    restored_settings = load_settings(restored_env)
    assert daily.run_daily(restored_settings, step="depot-watchlist", clock=lambda: rebuild_time).status == "ok"
    assert daily.run_daily(restored_settings, step="valuation", clock=lambda: rebuild_time).status == "ok"

    restored_snap = tmp_path / "restored_snapshot"
    manifest = export.export_from_path(restored_master, restored_snap)
    assert verify.verify_directory(restored_snap, now=rebuild_time + timedelta(minutes=1)).ok is True
    core_bytes = gzip.decompress((restored_snap / manifest["files"]["core"]["object"]).read_bytes())
    with closing(sqlite3.connect(":memory:")) as core_db:
        core_db.row_factory = sqlite3.Row
        core_db.deserialize(core_bytes)
        overview = store.get_result(core_db, "valuation", "", "overview", valuation.ValuationOverview).payload
        detail = store.get_result(
            core_db, "valuation", ctx["first_instrument"].instrument_id, "detail", valuation.ValuationDetail
        ).payload
    assert detail.revision == 4
    assert detail.scenarios[0].saved.assumptions == ctx["rev4_doc"].scenarios[0].assumptions
    assert detail.scenarios[0].value_per_share == ctx["expected_value_per_share"]
    restored_row = next(
        row for row in overview.rows if row.key == ctx["first_instrument"].instrument_id
    )
    assert restored_row.base.value == ctx["expected_value_per_share"]

    # Originals remain untouched throughout the rehearsal.
    assert ctx["orig_master"].read_bytes() == orig_master_before
    assert (ctx["orig_private"] / "private.sqlite3").read_bytes() == orig_private_before


def test_restore_drill_reports_missing_damaged_and_mismatched_backups(tmp_path: Path, monkeypatch):
    """AC3 (#470): report missing, corrupt, mismatched and import-only gaps without touching originals."""
    from portfolio_dashboard.private_store import PrivateStorageError

    ctx = _seed_restore_drill_environment(tmp_path, monkeypatch)
    day = ctx["sunday"].date()
    orig_master_before = ctx["orig_master"].read_bytes()
    orig_private_before = (ctx["orig_private"] / "private.sqlite3").read_bytes()

    client = FakeS3()
    publisher = Publisher(client, "synthetic-bucket")
    publisher.backup(ctx["orig_master"], day)
    master_backup = ctx["home"] / f".local/share/depot-backend/backups/master-{day}.sqlite.gz"

    # Case 1: Missing separate private backup -> incomplete, no silent empty private.sqlite3 created.
    missing_target = tmp_path / "restore_missing"
    ok, errors = _rehearse_restore(master_backup, None, missing_target)
    assert ok is False
    assert any("private Sicherung" in err and "fehlt" in err for err in errors)
    assert not (missing_target / "private" / "private.sqlite3").exists()

    # Case 2: Damaged private backup -> incomplete, PrivateDatabase refuses silent recreation.
    damaged_backup = tmp_path / "damaged_private.sqlite3"
    damaged_backup.write_bytes(b"not a valid sqlite database")
    damaged_target = tmp_path / "restore_damaged"
    ok, errors = _rehearse_restore(master_backup, damaged_backup, damaged_target)
    assert ok is False
    assert any("beschädigt" in err for err in errors)
    assert not (damaged_target / "private" / "private.sqlite3").exists()

    corrupt_dir = tmp_path / "corrupt_direct"
    corrupt_dir.mkdir(mode=0o700)
    corrupt_file = corrupt_dir / "private.sqlite3"
    corrupt_file.write_bytes(b"not a valid sqlite database")
    corrupt_file.chmod(0o600)
    with pytest.raises(PrivateStorageError, match="beschädigt"):
        with PrivateDatabase.for_backend(corrupt_dir).transaction():
            pass

    # Case 3: Broken foreign key in receipt table -> integrity/FK check rejects backup.
    broken_fk_backup = tmp_path / "broken_fk_private.sqlite3"
    _backup_sqlite_safe(ctx["orig_private"] / "private.sqlite3", broken_fk_backup)
    with closing(sqlite3.connect(broken_fk_backup)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(
            "UPDATE scenario_request_receipts SET base_revision = 98, revision = 99 WHERE request_id = ?",
            (ctx["request_id"],),
        )
    fk_target = tmp_path / "restore_fk"
    ok, errors = _rehearse_restore(master_backup, broken_fk_backup, fk_target)
    assert ok is False
    assert any("foreign_key_check" in err for err in errors)

    # Case 4: Mismatched recovery point (master knows request_id, older private backup lacks receipt).
    older_private_backup = tmp_path / "older_private.sqlite3"
    _backup_sqlite_safe(ctx["orig_private"] / "private.sqlite3", older_private_backup)
    with closing(sqlite3.connect(older_private_backup)) as conn, conn:
        conn.execute("DELETE FROM scenario_request_receipts WHERE request_id = ?", (ctx["request_id"],))
        conn.execute(
            "DELETE FROM scenario_versions WHERE instrument_id = ? AND revision = 4",
            (ctx["rev3_doc"].inputs.instrument_id,),
        )
    mismatch_target = tmp_path / "restore_mismatch"
    ok, errors = _rehearse_restore(
        master_backup,
        older_private_backup,
        mismatch_target,
        expected_receipt_ids=(ctx["request_id"],),
    )
    assert ok is False
    assert any("Wiederherstellungspunkt" in err and ctx["request_id"] in err for err in errors)

    # Case 5: import_scenarios.py alone copies scenario_versions but omits replay receipts.
    import_target = tmp_path / "import_only_private"
    private_backup = tmp_path / "full_private.sqlite3"
    _backup_sqlite_safe(ctx["orig_private"] / "private.sqlite3", private_backup)
    env = {**os.environ, "PORTFOLIO_PRIVATE_DATA_DIR": str(import_target)}
    res = subprocess.run(
        [sys.executable, str(SCRIPT), str(private_backup)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    with closing(sqlite3.connect(import_target / "private.sqlite3")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scenario_versions").fetchone()[0] == 7
        assert conn.execute("SELECT COUNT(*) FROM scenario_request_receipts").fetchone()[0] == 0

    # Originals untouched after all failure rehearsals.
    assert ctx["orig_master"].read_bytes() == orig_master_before
    assert (ctx["orig_private"] / "private.sqlite3").read_bytes() == orig_private_before


def test_runbook_restore_drill_documentation():
    """AC4 (#470): PI_BACKEND.md and PRIVATE_SCENARIOS.md document the combined recovery drill."""
    pi_backend = RUNBOOK.read_text(encoding="utf-8")
    private_scenarios = (RUNBOOK.parent / "PRIVATE_SCENARIOS.md").read_text(encoding="utf-8")

    section = pi_backend.split("#### Gemeinsame Wiederherstellung", 1)[1]
    for marker in (
        "master-<YYYY-MM-DD>.sqlite.gz",
        "private.sqlite3",
        "results",
        "live_quotes",
        "PRAGMA integrity_check",
        "PRAGMA foreign_key_check",
        "scenario_request_receipts",
        "request_queue",
        "scripts/import_scenarios.py",
        "uv run --locked pytest -q tests/test_backend_r2.py tests/test_backend_verify.py",
    ):
        assert marker in section, marker

    assert "PI_BACKEND.md#gemeinsame-wiederherstellung-von-hauptdatenbank-und-privater-dcf-historie" in private_scenarios
    assert "scenario_request_receipts" in private_scenarios
    assert "scripts/import_scenarios.py" in private_scenarios
    assert "private.sqlite3" in private_scenarios
