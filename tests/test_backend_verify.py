"""Tests for backend snapshot verification, switch-over runbook and scenario import."""

import hashlib
import json
import os
import shutil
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
    """Create a synthetic master DB stamped at ``now`` with two companies."""
    day = now.date()
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("run-now", "daily", now, now, "ok", "0.1.0"))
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


@pytest.fixture(scope="module")
def demo_export_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Export the synthetic demo snapshot once per test module for fast copying."""
    target = tmp_path_factory.mktemp("demo_export") / "demo"
    export.export_demo(target)
    return target


def _copy_demo(source: Path, dest: Path) -> Path:
    """Copy the pre-built demo snapshot into an isolated test directory."""
    shutil.copytree(source, dest)
    return dest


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
    snapshot_dir = _copy_demo(demo_export_dir, tmp_path / "demo")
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
    snapshot_dir = _copy_demo(demo_export_dir, tmp_path / "demo")
    manifest = _read_manifest(snapshot_dir)
    target_obj = manifest["files"]["analysis/ORCL"]["object"]
    path = snapshot_dir / target_obj
    path.write_bytes(path.read_bytes() + b"tampered")

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("SHA-256" in err and target_obj in err for err in result.errors)
    assert any("Dateigröße" in err and target_obj in err for err in result.errors)

    # Same size, wrong sha256 recorded in manifest.
    snapshot_dir_b = _copy_demo(demo_export_dir, tmp_path / "demo_b")
    manifest = _read_manifest(snapshot_dir_b)
    manifest["files"]["analysis/ORCL"]["sha256"] = "0" * 64
    _write_manifest(snapshot_dir_b, manifest)

    result = verify.verify_directory(snapshot_dir_b, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("SHA-256" in err and target_obj in err for err in result.errors)


def test_verify_fails_on_higher_snapshot_schema(demo_export_dir: Path, tmp_path: Path):
    """AC2: A higher snapshot_schema fails with a German reason naming the version."""
    snapshot_dir = _copy_demo(demo_export_dir, tmp_path / "demo")
    manifest = _read_manifest(snapshot_dir)
    higher = SNAPSHOT_SCHEMA + 1
    manifest["snapshot_schema"] = higher
    _write_manifest(snapshot_dir, manifest)

    result = verify.verify_directory(snapshot_dir, now=DEMO_TIMESTAMP + timedelta(hours=1))
    assert result.ok is False
    assert any("snapshot_schema" in err and str(higher) in err and str(SNAPSHOT_SCHEMA) in err for err in result.errors)


def test_verify_checks_freshness_company_coverage_and_edge_cases(demo_export_dir: Path, tmp_path: Path):
    """Stale timestamp, future timestamp, missing manifest/core/company and symlinks fail."""
    snapshot_dir = _copy_demo(demo_export_dir, tmp_path / "demo")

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
    corrupt_dir = _copy_demo(demo_export_dir, tmp_path / "corrupt")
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
    link_dir = _copy_demo(demo_export_dir, tmp_path / "linked")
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
