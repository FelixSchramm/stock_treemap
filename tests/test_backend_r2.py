"""Exercise R2 publication, recovery and backups with an in-memory S3 client."""

import gzip
import hashlib
import io
import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import ANY, Mock

import pytest
from botocore.exceptions import ClientError
from test_analysis_report_store import _FakeClock, _sample_payload, _SeqIds
from test_backend_export import DAY, _seed_store, _snapshot_bytes

from portfolio_dashboard.analysis_report import (
    AvailableScenarios,
    ReportOrigin,
    ScenarioResult,
    bind_report,
    decode_report,
)
from portfolio_dashboard.analysis_report_store import (
    ReportStoreError,
    SqliteAnalysisReportStore,
    VerifiedIdentity,
)
from portfolio_dashboard.backend import r2, report_r2, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.config import ConfigurationError

MANIFEST = "data/manifest.json"
SETTINGS = {
    "R2_ACCOUNT_ID": "synthetic",
    "R2_ACCESS_KEY_ID": "synthetic-key",
    "R2_SECRET_ACCESS_KEY": "synthetic-secret",
    "R2_BUCKET": "synthetic-bucket",
}


class FakeS3:
    """Store bytes and etags, recording write order and optional pagination."""

    def __init__(self):
        """Start with an empty bucket."""
        self.objects = {}
        self.operations = []
        self.page_size = 1000

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        """Record an atomic write and return its ETag."""
        if kwargs.get("IfNoneMatch") == "*":
            assert Key not in self.objects
        self.operations.append(("put", Key))
        body = Body if isinstance(Body, bytes) else Body.read()
        self.objects[Key] = body
        return self.head_object(Bucket=Bucket, Key=Key)

    def head_object(self, *, Bucket, Key):
        """Return size and a content-dependent ETag or an S3 missing-object error."""
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        body = self.objects[Key]
        return {"ContentLength": len(body), "ETag": hashlib.sha256(body).hexdigest()}

    def get_object(self, *, Bucket, Key):
        """Return a readable body like an S3 download."""
        return {"Body": io.BytesIO(self.objects[Key])}

    def delete_object(self, *, Bucket, Key):
        """Record cleanup after the publication write."""
        self.operations.append(("delete", Key))
        self.objects.pop(Key, None)

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=""):
        """List a page of matching keys in order."""
        keys = sorted(key for key in self.objects if key.startswith(Prefix) and key > ContinuationToken)
        page = keys[:self.page_size]
        return {
            "Contents": [{"Key": key} for key in page],
            "IsTruncated": len(page) < len(keys),
            "NextContinuationToken": page[-1] if page else "",
        }

    def manifest(self):
        """Read the manifest currently visible to snapshot readers."""
        return json.loads(self.objects[MANIFEST])


@pytest.fixture
def setup(tmp_path):
    """Build a synthetic master and a new fake bucket for each test."""
    path = tmp_path / "master.sqlite"
    _seed_store(path)
    client = FakeS3()
    publisher = r2.Publisher(client, SETTINGS["R2_BUCKET"])
    with closing(store.open_store(path)) as db:
        yield path, db, client, publisher


def _change(db, value):
    """Change only one analysis output so the rest of the snapshot stays stable."""
    with db:
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", DAY, value))


def _analysis_key(client):
    """Return the analysis object named by the current manifest."""
    return "data/" + client.manifest()["files"]["analysis/AAA"]["object"]


def test_first_and_unchanged_publish(setup):
    """AC1: Upload data before the pointer and reuse the exact same objects."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    files = {"data/" + item["object"] for item in client.manifest()["files"].values()}
    assert {key for operation, key in client.operations[:-1] if operation == "put"} == files
    assert client.operations[-1] == ("put", MANIFEST)
    manifest_bytes = client.objects[MANIFEST]
    client.operations.clear()
    publisher.publish_snapshot(db, path)
    assert client.operations == [("put", MANIFEST)]
    assert client.objects[MANIFEST] == manifest_bytes
    assert [row[0] for row in db.execute("SELECT manifest FROM snapshot_publications ORDER BY slot")] == [
        manifest_bytes, manifest_bytes,
    ]


def test_publishes_prune_only_older_snapshot_objects(setup):
    """AC2: Keep two manifests across commits and prune after R2 switches the manifest."""
    path, db, client, publisher = setup
    client.page_size = 1
    foreign = ("data/live/manifest.json", "data/status/synthetic.json", "inputs/synthetic", "backup/synthetic")
    client.objects.update(dict.fromkeys(foreign, b"other"))
    publisher.publish_snapshot(db, path)
    first_manifest = client.objects[MANIFEST]
    first = _analysis_key(client)
    _change(db, "synthetic v2")
    publisher.publish_snapshot(db, path)
    assert first in client.objects
    second_manifest = client.objects[MANIFEST]
    second = _analysis_key(client)
    _change(db, "synthetic v3")
    client.operations.clear()
    publisher.publish_snapshot(db, path)
    assert first not in client.objects and second in client.objects
    assert client.operations == [("put", _analysis_key(client)), ("put", MANIFEST), ("delete", first)]
    assert all(client.objects[key] == b"other" for key in foreign)
    assert [row[0] for row in db.execute("SELECT manifest FROM snapshot_publications ORDER BY slot")] == [
        client.objects[MANIFEST], second_manifest,
    ]
    assert client.objects[MANIFEST] != first_manifest
    assert not (path.with_name(path.name + ".snapshot") / first.removeprefix("data/")).exists()


@pytest.mark.parametrize("damage", ["deleted", "size", "etag"])
@pytest.mark.parametrize("changed_export", [False, True])
def test_restores_last_manifest_objects(setup, caplog, damage, changed_export):
    """AC3: Use cached bytes to repair even objects absent from the new export."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    old = _analysis_key(client)
    body = client.objects[old]
    if changed_export:
        _change(db, "synthetic v2")
    if damage == "deleted":
        del client.objects[old]
    else:
        client.objects[old] = b"x" * (len(body) if damage == "etag" else len(body) + 1)
    client.operations.clear()
    with caplog.at_level(logging.INFO, logger=r2.__name__):
        publisher.publish_snapshot(db, path)
    assert client.objects[old] == body
    assert ("put", old) in client.operations[:-1]
    assert client.operations[-1] == ("put", MANIFEST)
    assert "restored" in caplog.text and old not in caplog.text


@pytest.mark.parametrize("committed", [False, True])
def test_retries_interrupted_manifest_write(setup, monkeypatch, committed):
    """Reconcile a pending write and keep the last manifest visible in R2."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    first = _analysis_key(client)
    put = client.put_object

    def fail_manifest(**kwargs):
        """Simulate transport failure immediately before or after a manifest write."""
        if kwargs["Key"] == MANIFEST:
            if committed:
                put(**kwargs)
            raise OSError("synthetic failure")
        return put(**kwargs)

    _change(db, "synthetic v2")
    monkeypatch.setattr(client, "put_object", fail_manifest)
    with pytest.raises(OSError, match="synthetic failure"):
        publisher.publish_snapshot(db, path)
    second = next(key for key in client.objects if key.startswith("data/analysis/AAA-") and key != first)
    assert _analysis_key(client) == (second if committed else first)
    assert first in client.objects
    monkeypatch.setattr(client, "put_object", put)
    _change(db, "synthetic v3")
    publisher.publish_snapshot(db, path)
    assert _analysis_key(client) not in {first, second}
    assert (first in client.objects) is not committed
    assert (second in client.objects) is committed
    assert db.execute("SELECT COUNT(*) FROM snapshot_publications").fetchone()[0] == 2


@pytest.mark.parametrize("existing_ok", [False, True])
def test_reuses_preexisting_objects_only_if_content_matches(setup, existing_ok):
    """Verify same-sized untracked objects before pointing a manifest at them."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    old = _analysis_key(client)
    with db:
        db.execute("DELETE FROM snapshot_publications")
    if not existing_ok:
        client.objects[old] = b"x" * len(client.objects[old])
    client.operations.clear()
    publisher.publish_snapshot(db, path)
    assert client.operations == ([("put", old)] if not existing_ok else []) + [("put", MANIFEST)]


def test_head_permission_failure_keeps_manifest(setup, monkeypatch):
    """Treat access failures distinctly from missing files."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    client.operations.clear()
    monkeypatch.setattr(client, "head_object", Mock(side_effect=ClientError(
        {"Error": {"Code": "403"}}, "HeadObject",
    )))
    with pytest.raises(ClientError, match="403"):
        publisher.publish_snapshot(db, path)
    assert not client.operations


def test_local_mirror_matches_bucket_and_prunes_old_objects(setup, tmp_path, monkeypatch):
    """AC5: Set DEPOT_SNAPSHOT_DIR and verify byte parity and local publish order."""
    path, db, client, _ = setup
    boto = Mock(return_value=client)
    monkeypatch.setattr(r2.boto3, "client", boto)
    mirror = tmp_path / "mirror"
    publisher = r2.load_publisher(SETTINGS | {"DEPOT_SNAPSHOT_DIR": str(mirror)})
    boto.assert_called_once_with(
        "s3", endpoint_url="https://synthetic.r2.cloudflarestorage.com", region_name="auto",
        aws_access_key_id=SETTINGS["R2_ACCESS_KEY_ID"], aws_secret_access_key=SETTINGS["R2_SECRET_ACCESS_KEY"],
        config=ANY,
    )
    assert boto.call_args.kwargs["config"].request_checksum_calculation == "when_required"
    write = r2._write_atomic
    order = []

    def observe(target, data):
        """Track atomic writes to the configured mirror only."""
        if target.is_relative_to(mirror):
            order.append(target.relative_to(mirror).as_posix())
        write(target, data)

    monkeypatch.setattr(r2, "_write_atomic", observe)
    for value in ("synthetic v1", "synthetic v2", "synthetic v3"):
        _change(db, value)
        order.clear()
        publisher.publish_snapshot(db, path)
        assert _snapshot_bytes(mirror) == {
            k.removeprefix("data/"): body for k, body in client.objects.items() if k.startswith("data/")
        }
        assert order[-1] == "manifest.json" and "manifest.json" not in order[:-1]


@pytest.mark.parametrize("cache_missing", [True, False])
def test_mirror_can_be_enabled_after_a_published_generation(setup, tmp_path, cache_missing):
    """Hydrate a missing or damaged cache entry from intact R2 data."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    old = _analysis_key(client).removeprefix("data/")
    cache = path.with_name(path.name + ".snapshot")
    if cache_missing:
        (cache / old).unlink()
    else:
        (cache / old).write_bytes(b"synthetic damaged cache")
    _change(db, "synthetic v2")
    publisher.mirror = tmp_path / "mirror"
    publisher.publish_snapshot(db, path)
    assert (publisher.mirror / old).read_bytes() == client.objects[f"data/{old}"]


@pytest.mark.parametrize("collision", ["cache", "symlink", "manifest", "object"])
def test_mirror_collision_does_not_replace_master(setup, tmp_path, collision):
    """Reject dangerous output locations before replacing the master or remote manifest."""
    path, db, client, publisher = setup
    publisher.publish_snapshot(db, path)
    manifest = client.objects[MANIFEST]
    client.operations.clear()
    publisher.mirror = tmp_path / "mirror"
    publisher.mirror.mkdir()
    if collision == "cache":
        publisher.mirror = path.with_name(path.name + ".snapshot")
    elif collision == "symlink":
        (publisher.mirror / "analysis").symlink_to(tmp_path, target_is_directory=True)
    else:
        name = "manifest.json" if collision == "manifest" else client.manifest()["files"]["core"]["object"]
        (publisher.mirror / name).symlink_to(path)
    with pytest.raises(ValueError, match="mirror"):
        publisher.publish_snapshot(db, path)
    assert client.objects[MANIFEST] == manifest
    assert not client.operations
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_compact_backup_and_retention(setup, tmp_path, monkeypatch):
    """AC4: Back up a valid master with empty result caches and keep 14 dated copies."""
    path, db, client, publisher = setup
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    directory = tmp_path / ".local/share/depot-backend/backups"
    directory.mkdir(parents=True)
    for offset in range(1, 17):
        (directory / f"master-{DAY - timedelta(days=offset)}.sqlite.gz").touch()
    (directory / "unrelated.gz").touch()
    _change(db, "synthetic payload removed from archive")
    publisher.backup(path, DAY)
    local = directory / f"master-{DAY}.sqlite.gz"
    assert local.stat().st_mode & 0o777 == 0o600
    assert client.objects[f"backup/{local.name}"] == local.read_bytes()
    raw = gzip.decompress(local.read_bytes())
    assert b"synthetic payload removed from archive" not in raw
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.deserialize(raw)
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for table in ("results", "live_quotes"):
            assert copy.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0
        for table in ("companies", "snapshots", "datasets"):
            assert copy.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] > 0
    assert {file.name for file in directory.glob("master-*.sqlite.gz")} == {
        f"master-{DAY - timedelta(days=offset)}.sqlite.gz" for offset in range(14)
    }
    assert (directory / "unrelated.gz").exists()
    client.operations.clear()
    publisher.backup(path, DAY)
    assert not client.operations


def test_backup_rejects_symlink(setup, tmp_path, monkeypatch):
    """Prevent a backup path from redirecting the archive upload to another file."""
    path, _, client, publisher = setup
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    directory = tmp_path / ".local/share/depot-backend/backups"
    directory.mkdir(parents=True)
    target = directory / f"master-{DAY}.sqlite.gz"
    target.symlink_to(tmp_path / "synthetic-other-file")
    with pytest.raises(ValueError, match="backup path"):
        publisher.backup(path, DAY)
    assert not client.operations


def test_snapshot_upload_failure_still_keeps_local_backup(setup, tmp_path, monkeypatch):
    """A failed remote publication must leave the day's valid local backup available."""
    path, db, client, publisher = setup
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    put = Mock(side_effect=OSError("synthetic transport failure"))
    monkeypatch.setattr(client, "put_object", put)

    with pytest.raises(OSError, match="synthetic transport failure"):
        publisher.publish(db, path, DAY)

    archive = tmp_path / f".local/share/depot-backend/backups/master-{DAY}.sqlite.gz"
    snapshot, backup = put.call_args_list
    assert snapshot.kwargs["Key"].startswith("data/")
    assert backup.kwargs["Key"] == f"backup/{archive.name}"
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.deserialize(gzip.decompress(archive.read_bytes()))
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("missing", SETTINGS)
def test_configuration_rejects_missing_settings(monkeypatch, missing):
    """Name the unavailable setting without initializing an S3 client."""
    boto = Mock()
    monkeypatch.setattr(r2.boto3, "client", boto)
    with pytest.raises(ConfigurationError, match=missing):
        r2.load_publisher(SETTINGS | {missing: "<required>"})
    boto.assert_not_called()


def test_client_rejects_invalid_endpoint_account(monkeypatch):
    """Reject account text that could alter the endpoint host."""
    boto = Mock()
    monkeypatch.setattr(r2.boto3, "client", boto)
    with pytest.raises(ConfigurationError, match="R2_ACCOUNT_ID"):
        r2.load_publisher(SETTINGS | {"R2_ACCOUNT_ID": "synthetic.invalid/"})
    boto.assert_not_called()


def test_publish_cli_uses_only_db_and_r2_configuration(setup, tmp_path, monkeypatch):
    """Run the standalone command without a Sheet and publish both deliverables."""
    path, _, client, _ = setup
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(r2.boto3, "client", Mock(return_value=client))
    monkeypatch.setenv("DEPOT_DB_PATH", str(path))
    monkeypatch.delenv("PORTFOLIO_SHEET_ID", raising=False)
    monkeypatch.delenv("DEPOT_SNAPSHOT_DIR", raising=False)
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    assert main(["publish"]) == 0
    assert MANIFEST in client.objects
    assert len([key for key in client.objects if key.startswith("backup/")]) == 1


def test_publish_dates_backup_after_lock_acquisition(setup, monkeypatch):
    """Use the Berlin date at run start even when the lock wait crosses midnight."""
    path, _, _, publisher = setup
    next_day = DAY + timedelta(days=1)
    clock = Mock()
    clock.now.side_effect = lambda tz: datetime.combine(DAY, time(23, 59), tz)

    @contextmanager
    def wait_across_midnight(*args, **kwargs):
        """Simulate acquiring the backend lock just after midnight in Berlin."""
        clock.now.side_effect = lambda tz: datetime.combine(next_day, time(), tz)
        yield

    publish = Mock()
    monkeypatch.setenv("DEPOT_DB_PATH", str(path))
    monkeypatch.setattr(r2, "load_publisher", Mock(return_value=publisher))
    monkeypatch.setattr(r2, "backend_lock", wait_across_midnight)
    monkeypatch.setattr(r2, "datetime", clock)
    monkeypatch.setattr(publisher, "publish", publish)

    assert main(["publish"]) == 0
    publish.assert_called_once_with(ANY, path, next_day)
    assert clock.now.call_args.args[0].key == "Europe/Berlin"


def test_publish_cli_missing_db_and_sanitized_errors(tmp_path, monkeypatch, capsys):
    """Keep a missing database missing and keep transport details off stderr."""
    path = tmp_path / "missing.db"
    monkeypatch.setenv("DEPOT_DB_PATH", str(path))
    monkeypatch.setattr(r2, "load_publisher", Mock())
    assert main(["publish"]) == 1
    assert not path.exists()
    assert "fehlgeschlagen" in capsys.readouterr().err
    monkeypatch.setattr(r2, "load_publisher", Mock(side_effect=ClientError(
        {"Error": {"Code": "403", "Message": "synthetic private transport detail"}}, "HeadObject",
    )))
    assert main(["publish"]) == 1
    assert "synthetic private" not in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Report R2 replica adapter tests (#546)
# ---------------------------------------------------------------------------


def _make_report_store(tmp_path: Path, name: str = "reports", *, max_attempts: int = 5):
    """Create an isolated synthetic SQLite report store with deterministic clock and IDs."""
    clock = _FakeClock()
    ids = _SeqIds()
    directory = tmp_path / name
    repo = SqliteAnalysisReportStore(directory, clock=clock, id_factory=ids, max_attempts=max_attempts)
    return repo, clock, ids, directory


def _make_ingested(
    *,
    run_id: str,
    origin: ReportOrigin = ReportOrigin.WEB_ASSESSMENT,
    completed_at: str = "2026-10-31T14:25:00+00:00",
    archived_at: datetime = datetime(2026, 10, 31, 15, 0, 0, tzinfo=UTC),
):
    """Build a validated synthetic IngestedReport."""
    report = decode_report(json.dumps(_sample_payload(run_id=run_id, completed_at=completed_at)))
    return bind_report(report, origin=origin, archived_at=archived_at)


def _make_scenarios(base_value: str, *, origin: str = "owner_dcf") -> AvailableScenarios:
    """Build valid three-scenario DCF results with exact Decimal values."""
    base = Decimal(base_value)
    return AvailableScenarios(
        origin=origin,
        as_of=datetime(2026, 10, 31, 16, 0, 0, tzinfo=UTC),
        cautious=ScenarioResult(base - Decimal("10.25"), "EUR/share", ("s1",)),
        base=ScenarioResult(base, "EUR/share", ("s1",)),
        optimistic=ScenarioResult(base + Decimal("15.75"), "EUR/share", ("s1",)),
        note="Synthetic DCF revision",
    )


def test_report_replica_web_and_import_revisions_idempotent(tmp_path: Path) -> None:
    """AC1: One private object per report with all revisions; retry adds no duplicates or intents."""
    repo, clock, _, _ = _make_report_store(tmp_path)
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    web = repo.save_report(
        _make_ingested(run_id="web-run-1", origin=ReportOrigin.WEB_ASSESSMENT),
        original_source="web_assessment",
    )
    verified = VerifiedIdentity(
        instrument_id="inst-syn-1",
        source="registry",
        verified_at=datetime(2026, 10, 31, 14, 0, 0, tzinfo=UTC),
    )
    claude = repo.save_report(
        _make_ingested(
            run_id="claude-run-1",
            origin=ReportOrigin.CLAUDE_IMPORT,
            completed_at="2026-10-30T12:00:00+00:00",
        ),
        original_source="claude_import",
        verified_identity=verified,
    )
    repo.attach_dcf_revision(
        web.report.report_id,
        _make_scenarios("100.123456"),
        calculated_at=clock(),
        idempotency_key="dcf-rev-1",
    )
    clock.advance(timedelta(minutes=5))
    repo.attach_dcf_revision(
        web.report.report_id,
        _make_scenarios("112.987654"),
        calculated_at=clock(),
        idempotency_key="dcf-rev-2",
    )

    intents_before = repo.list_intents()
    result = adapter.drain(repo)
    assert result.status == "ok" and result.acked == 2 and result.failed == 0

    web_key = report_r2.report_object_key(web.report.report_id)
    claude_key = report_r2.report_object_key(claude.report.report_id)
    assert set(client.objects) == {web_key, claude_key}

    web_env = report_r2.decode_replica_envelope(client.objects[web_key], expected_report_id=web.report.report_id)
    assert isinstance(web_env, report_r2.ReplicaReportEnvelope)
    assert web_env.origin is ReportOrigin.WEB_ASSESSMENT
    assert web_env.generation == 3
    assert len(web_env.dcf_revisions) == 2
    assert [rev.revision_number for rev in web_env.dcf_revisions] == [1, 2]
    assert web_env.dcf_revisions[0].scenarios.base.value_per_share == Decimal("100.123456")
    assert web_env.dcf_revisions[1].scenarios.base.value_per_share == Decimal("112.987654")
    assert web_env.identity.original_source == "web_assessment"

    claude_env = report_r2.decode_replica_envelope(client.objects[claude_key], expected_report_id=claude.report.report_id)
    assert isinstance(claude_env, report_r2.ReplicaReportEnvelope)
    assert claude_env.origin is ReportOrigin.CLAUDE_IMPORT
    assert claude_env.identity.verified_instrument_id == "inst-syn-1"
    assert claude_env.dcf_revisions == ()

    # Re-running drain and checking status adds no duplicates and never changes membership intents.
    client.operations.clear()
    second = adapter.drain(repo)
    assert second.processed == 0
    assert not client.operations
    assert repo.list_intents() == intents_before
    status = report_r2.get_replica_status(repo)
    assert status.local_active_count == 2 and status.synced_count == 2
    assert status.pending_count == 0 and status.failed_count == 0


def test_report_replica_unavailable_backoff_lost_ack_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: Local reads stay available; retry uses bounded backoff, recovers lost ack and restart."""
    repo, clock, ids, directory = _make_report_store(tmp_path, max_attempts=3)
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = repo.save_report(_make_ingested(run_id="resilient-1"))
    report_id = saved.report.report_id
    key = report_r2.report_object_key(report_id)

    # 1) R2 unavailable before write -> local report remains readable, status shows pending/retryable.
    orig_put = client.put_object
    monkeypatch.setattr(client, "put_object", Mock(side_effect=OSError("synthetic outage")))
    first = adapter.drain(repo)
    assert first.retried == 1 and first.acked == 0
    assert repo.get_report(report_id) is not None
    status = report_r2.get_replica_status(repo)
    assert status.local_active_count == 1
    assert status.synced_count == 0 and status.pending_count == 1
    assert status.items[0].local_state == "active"
    assert status.items[0].replica_status == "retryable"
    assert status.items[0].synced is False

    # Not due yet before first backoff expires.
    clock.advance(timedelta(seconds=report_r2.RETRY_BACKOFF_SECONDS[0] - 1))
    assert adapter.drain(repo).processed == 0

    # 2) Corrupted read-back after PUT must NOT mark synced.
    def write_corrupt(**kwargs):
        orig_put(**kwargs)
        client.objects[kwargs["Key"]] = b"{corrupt"
        return client.head_object(Bucket=kwargs["Bucket"], Key=kwargs["Key"])

    clock.advance(timedelta(seconds=1))
    monkeypatch.setattr(client, "put_object", write_corrupt)
    corrupt_run = adapter.drain(repo)
    assert corrupt_run.retried == 1 and corrupt_run.acked == 0
    assert report_r2.get_replica_status(repo).items[0].last_error_code == "readback_mismatch"

    # 3) Simulate process restart with fresh store/adapter and lost ack after a valid PUT.
    del client.objects[key]
    restarted_repo = SqliteAnalysisReportStore(directory, clock=clock, id_factory=ids, max_attempts=3)
    restarted_adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    def put_then_lose_ack(**kwargs):
        orig_put(**kwargs)
        raise OSError("lost acknowledgement")

    clock.advance(timedelta(seconds=report_r2.RETRY_BACKOFF_SECONDS[1]))
    monkeypatch.setattr(client, "put_object", put_then_lose_ack)
    recovered = restarted_adapter.drain(restarted_repo)
    assert recovered.acked == 1 and recovered.retried == 0
    final_status = report_r2.get_replica_status(restarted_repo)
    assert final_status.synced_count == 1
    assert final_status.items[0].replica_status == "acked"
    assert final_status.items[0].synced is True


def test_report_replica_lock_busy_and_permanent_auth_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dedicated replica lock returns busy; 403 fails permanently with fixed sanitized code."""
    repo, _, _, directory = _make_report_store(tmp_path)
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    repo.save_report(_make_ingested(run_id="auth-fail-1"))

    with backend_lock(directory / report_r2.REPLICA_LOCK_NAME, wait_seconds=0):
        assert adapter.drain(repo).status == "busy"

    monkeypatch.setattr(
        client,
        "head_object",
        Mock(
            side_effect=ClientError(
                {"Error": {"Code": "403", "Message": "secret-transport-detail"}},
                "HeadObject",
            )
        ),
    )
    outcome = adapter.drain(repo)
    assert outcome.failed == 1
    item = report_r2.get_replica_status(repo).items[0]
    assert item.local_state == "active"
    assert item.replica_status == "failed"
    assert item.last_error_code == "remote_auth"
    assert item.synced is False


def test_report_replica_tombstone_blocks_delayed_upload_and_old_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: Deletion is immediate locally, content-free remotely and cannot be revived."""
    repo, clock, _, _ = _make_report_store(tmp_path)
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    saved = repo.save_report(_make_ingested(run_id="del-run-1"))
    report_id = saved.report.report_id
    key = report_r2.report_object_key(report_id)
    assert adapter.drain(repo).acked == 1
    stale_gen1_bytes = client.objects[key]
    stale_env = report_r2.decode_replica_envelope(stale_gen1_bytes, expected_report_id=report_id)
    assert isinstance(stale_env, report_r2.ReplicaReportEnvelope)

    # Delete locally; simulate R2 outage so remote cleanup stays pending.
    clock.advance(timedelta(minutes=1))
    deleted = repo.delete_report(report_id)
    assert deleted.deleted is True
    assert repo.get_report(report_id) is None
    assert repo.list_history().items == ()

    orig_put = client.put_object
    monkeypatch.setattr(client, "put_object", Mock(side_effect=OSError("r2 down")))
    assert adapter.drain(repo).retried == 1
    pending_status = report_r2.get_replica_status(repo).items[0]
    assert pending_status.local_state == "deleted"
    assert pending_status.replica_status == "retryable"
    assert pending_status.synced is False

    # Restore R2 and drain the tombstone to the exact same key.
    monkeypatch.setattr(client, "put_object", orig_put)
    clock.advance(timedelta(seconds=report_r2.RETRY_BACKOFF_SECONDS[0]))
    assert adapter.drain(repo).acked == 1
    tombstone_raw = client.objects[key]
    tombstone_doc = json.loads(tombstone_raw.decode("utf-8"))
    assert set(tombstone_doc) == {"schema_version", "kind", "report_id", "generation", "deleted_at"}
    assert tombstone_doc["kind"] == "deleted"
    assert tombstone_doc["generation"] == 2
    assert b"BSAG.DE" not in tombstone_raw
    assert b"del-run-1" not in tombstone_raw

    # A delayed gen-1 upload attempting to write over the gen-2 tombstone is rejected.
    with pytest.raises(report_r2.ReplicaError) as stale_err:
        adapter._put_and_verify(
            key,
            stale_gen1_bytes,
            report_id=report_id,
            expected_envelope=stale_env,
        )
    assert stale_err.value.code == "stale_generation"
    assert client.objects[key] == tombstone_raw

    # Replaying an older envelope against tombstone metadata or the local store is rejected.
    with pytest.raises(report_r2.ReplicaError) as replay_err:
        report_r2.verify_restore_against_tombstones(stale_env, {report_id: 2})
    assert replay_err.value.code == "stale_generation"
    with pytest.raises(ReportStoreError) as store_err:
        repo.restore_report_snapshot(
            report_id=stale_env.report_id,
            generation=stale_env.generation,
            origin=stale_env.origin,
            run_id=stale_env.run_id,
            archived_at=stale_env.archived_at,
            created_at=stale_env.created_at,
            payload_sha256=stale_env.payload_sha256,
            report=stale_env.report,
            identity=stale_env.identity,
            dcf_revisions=stale_env.dcf_revisions,
        )
    assert store_err.value.code == "deleted_replay"


def test_report_replica_delayed_upload_during_delete_does_not_ack_stale_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If deletion commits mid-upload, the stale upsert is skipped and the tombstone runs next."""
    repo, clock, _, _ = _make_report_store(tmp_path)
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = repo.save_report(_make_ingested(run_id="race-del-1"))
    report_id = saved.report.report_id
    key = report_r2.report_object_key(report_id)

    orig_put = client.put_object
    deleted_once = False

    def delete_during_put(**kwargs):
        nonlocal deleted_once
        response = orig_put(**kwargs)
        if not deleted_once:
            deleted_once = True
            clock.advance(timedelta(seconds=5))
            repo.delete_report(report_id)
        return response

    monkeypatch.setattr(client, "put_object", delete_during_put)
    result = adapter.drain(repo)
    assert result.skipped == 1 and result.acked == 1
    assert repo.get_report(report_id) is None
    decoded = report_r2.decode_replica_envelope(client.objects[key], expected_report_id=report_id)
    assert isinstance(decoded, report_r2.ReplicaTombstone)
    assert decoded.generation == 2


def test_report_restore_rehearsal_paged_and_excludes_deleted(tmp_path: Path) -> None:
    """AC4: Paged offline restore rebuilds active reports with zero membership or replica actions."""
    src_repo, clock, _, _ = _make_report_store(tmp_path, "src-reports")
    client = FakeS3()
    client.page_size = 1
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    web = src_repo.save_report(
        _make_ingested(run_id="keep-web", origin=ReportOrigin.WEB_ASSESSMENT),
        original_source="web_assessment",
    )
    src_repo.attach_dcf_revision(
        web.report.report_id,
        _make_scenarios("85.50"),
        calculated_at=clock(),
        idempotency_key="rev-keep",
    )
    claude = src_repo.save_report(
        _make_ingested(
            run_id="keep-claude",
            origin=ReportOrigin.CLAUDE_IMPORT,
            completed_at="2026-10-29T10:00:00+00:00",
        ),
        original_source="claude_import",
    )
    gone = src_repo.save_report(_make_ingested(run_id="deleted-run"))
    clock.advance(timedelta(minutes=1))
    stale_gone_op_source = src_repo.read_replica_source(gone.report.report_id)
    assert stale_gone_op_source is not None
    stale_gone_bytes = report_r2.encode_replica_envelope(stale_gone_op_source)
    stale_gone_env = report_r2.decode_replica_envelope(stale_gone_bytes)
    assert isinstance(stale_gone_env, report_r2.ReplicaReportEnvelope)

    src_repo.delete_report(gone.report.report_id)
    assert adapter.drain(src_repo).acked == 3

    target_repo, _, _, _ = _make_report_store(tmp_path, "restore-target")
    client.operations.clear()
    rehearsal = adapter.rehearse_restore(target_repo)
    assert not client.operations  # Read-only against R2.
    assert set(rehearsal.restored_report_ids) == {web.report.report_id, claude.report.report_id}
    assert rehearsal.excluded_deleted_ids == (gone.report.report_id,)
    assert rehearsal.tombstone_generations == {gone.report.report_id: 2}
    assert rehearsal.watchlist_intents_created == 0
    assert rehearsal.replica_ops_created == 0
    assert target_repo.list_intents() == ()
    assert target_repo.list_replica_ops() == ()
    assert target_repo.get_report(gone.report.report_id) is None
    assert target_repo.has_tombstone(gone.report.report_id) == 2

    restored_web = target_repo.get_report(web.report.report_id)
    assert restored_web is not None
    assert restored_web.ingested.origin is ReportOrigin.WEB_ASSESSMENT
    assert restored_web.identity.original_source == "web_assessment"
    assert restored_web.ingested.archived_at == web.report.ingested.archived_at
    assert restored_web.ingested.report.as_of == web.report.ingested.report.as_of
    assert len(target_repo.list_dcf_revisions(web.report.report_id)) == 1
    history = target_repo.list_history()
    assert len(history.items) == 2
    assert all(item.watchlist_status is None and item.replica_status is None for item in history.items)

    # Restored store rejects stale replay of deleted report and rejects re-running on non-empty target.
    with pytest.raises(ReportStoreError) as replay_err:
        target_repo.restore_report_snapshot(
            report_id=stale_gone_env.report_id,
            generation=stale_gone_env.generation,
            origin=stale_gone_env.origin,
            run_id=stale_gone_env.run_id,
            archived_at=stale_gone_env.archived_at,
            created_at=stale_gone_env.created_at,
            payload_sha256=stale_gone_env.payload_sha256,
            report=stale_gone_env.report,
            identity=stale_gone_env.identity,
            dcf_revisions=stale_gone_env.dcf_revisions,
        )
    assert replay_err.value.code == "deleted_replay"
    with pytest.raises(report_r2.ReplicaError) as non_empty_err:
        adapter.rehearse_restore(target_repo)
    assert non_empty_err.value.code == "target_not_empty"


@pytest.mark.parametrize(
    "damage",
    ["oversized", "corrupt_json", "bad_version", "wrong_id", "bad_digest", "float_dcf", "dup_key"],
)
def test_report_restore_rejects_invalid_objects_without_writing(tmp_path: Path, damage: str) -> None:
    """AC4: Oversized, corrupt or incompatible objects abort restore before any target write."""
    src_repo, clock, _, _ = _make_report_store(tmp_path, "src-bad")
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = src_repo.save_report(_make_ingested(run_id="bad-obj-1"))
    src_repo.attach_dcf_revision(
        saved.report.report_id,
        _make_scenarios("50.00"),
        calculated_at=clock(),
        idempotency_key="rev-bad",
    )
    assert adapter.drain(src_repo).acked == 1
    key = report_r2.report_object_key(saved.report.report_id)
    doc = json.loads(client.objects[key].decode("utf-8"))

    if damage == "oversized":
        client.objects[key] = b"x" * (report_r2.MAX_ENVELOPE_BYTES + 1)
    elif damage == "corrupt_json":
        client.objects[key] = b"{not-json"
    elif damage == "bad_version":
        doc["schema_version"] = 99
        client.objects[key] = json.dumps(doc).encode("utf-8")
    elif damage == "wrong_id":
        doc["report_id"] = "f" * 32
        client.objects[key] = json.dumps(doc).encode("utf-8")
    elif damage == "bad_digest":
        doc["payload_sha256"] = "0" * 64
        client.objects[key] = json.dumps(doc).encode("utf-8")
    elif damage == "float_dcf":
        doc["dcf_revisions"][0]["scenarios"]["results"]["base"]["value_per_share"] = 50.0
        client.objects[key] = json.dumps(doc).encode("utf-8")
    elif damage == "dup_key":
        client.objects[key] = b'{"schema_version":1,"schema_version":1,"kind":"deleted"}'

    target_repo, _, _, _ = _make_report_store(tmp_path, "target-bad")
    with pytest.raises(report_r2.ReplicaError):
        adapter.rehearse_restore(target_repo)
    assert target_repo.is_empty_for_restore() is True


@pytest.mark.parametrize("fault", ["missing_token", "repeated_token", "unexpected_key", "vanished"])
def test_report_restore_rejects_incomplete_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """AC4: Incomplete or malformed paged listings fail closed without restoring partial data."""
    src_repo, _, _, _ = _make_report_store(tmp_path, "src-inc")
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = src_repo.save_report(_make_ingested(run_id="inc-1"))
    assert adapter.drain(src_repo).acked == 1
    key = report_r2.report_object_key(saved.report.report_id)

    if fault == "missing_token":
        monkeypatch.setattr(
            client,
            "list_objects_v2",
            lambda **_: {"Contents": [{"Key": key}], "IsTruncated": True},
        )
    elif fault == "repeated_token":
        monkeypatch.setattr(
            client,
            "list_objects_v2",
            lambda **_: {
                "Contents": [{"Key": key}],
                "IsTruncated": True,
                "NextContinuationToken": "loop-token",
            },
        )
    elif fault == "unexpected_key":
        client.objects["reports/v1/BSAG-company-name.json"] = b"{}"
    elif fault == "vanished":
        monkeypatch.setattr(
            client,
            "head_object",
            Mock(side_effect=ClientError({"Error": {"Code": "404"}}, "HeadObject")),
        )

    target_repo, _, _, _ = _make_report_store(tmp_path, "target-inc")
    with pytest.raises(report_r2.ReplicaError):
        adapter.rehearse_restore(target_repo)
    assert target_repo.is_empty_for_restore() is True


def test_report_prefix_isolation_and_snapshot_coexistence(setup, tmp_path: Path, monkeypatch) -> None:
    """AC5: Snapshot publishing/pruning ignores reports/v1/ and report adapter rejects foreign keys."""
    path, db, client, publisher = setup
    repo, _, _, _ = _make_report_store(tmp_path, "iso-reports")
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = repo.save_report(_make_ingested(run_id="iso-1"))
    assert adapter.drain(repo).acked == 1
    rep_key = report_r2.report_object_key(saved.report.report_id)
    rep_bytes = client.objects[rep_key]

    client.page_size = 1
    for value in ("v1", "v2", "v3"):
        _change(db, value)
        publisher.publish_snapshot(db, path)
    assert client.objects[rep_key] == rep_bytes

    for bad_key in (
        "data/manifest.json",
        "data/live/depot-0123456789ab.json.gz",
        "backup/master-2026-10-31.sqlite.gz",
        "reports/v1/BSAG.DE.json",
        "reports/v1/../data/manifest.json",
        "reports/v1/not-a-hex-id.json",
    ):
        with pytest.raises(report_r2.ReplicaError) as key_err:
            adapter._put(bad_key, b"{}")
        assert key_err.value.code == "invalid_key"
    assert not any(key == "reports/v1/BSAG.DE.json" for key in client.objects)

    boto = Mock(return_value=client)
    monkeypatch.setattr(r2.boto3, "client", boto)
    loaded = report_r2.load_report_replicator(SETTINGS)
    assert loaded.bucket == SETTINGS["R2_BUCKET"]
    boto.assert_called_once()
    boto.reset_mock()
    with pytest.raises(ConfigurationError, match="R2_BUCKET"):
        report_r2.load_report_replicator(SETTINGS | {"R2_BUCKET": "<required>"})
    boto.assert_not_called()


def test_report_replica_retries_incomplete_read_before_put(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Truncated pre-PUT GET (incomplete_read) retries with backoff instead of failing permanently."""
    repo, clock, _, _ = _make_report_store(tmp_path, "incomplete-retry")
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])
    saved = repo.save_report(_make_ingested(run_id="inc-retry-1"))
    report_id = saved.report.report_id
    key = report_r2.report_object_key(report_id)
    client.objects[key] = b"x" * 20

    orig_head = client.head_object

    def mismatched_head(**kwargs):
        meta = dict(orig_head(**kwargs))
        meta["ContentLength"] = 100
        return meta

    monkeypatch.setattr(client, "head_object", mismatched_head)
    first = adapter.drain(repo)
    assert first.retried == 1 and first.failed == 0
    item = report_r2.get_replica_status(repo).items[0]
    assert item.replica_status == "retryable"
    assert item.last_error_code == "incomplete_read"

    # Once remote disappears/becomes readable again, the retry uploads and verifies cleanly.
    del client.objects[key]
    monkeypatch.setattr(client, "head_object", orig_head)
    clock.advance(timedelta(seconds=report_r2.RETRY_BACKOFF_SECONDS[0]))
    second = adapter.drain(repo)
    assert second.acked == 1 and second.failed == 0
    assert report_r2.get_replica_status(repo).items[0].synced is True


def test_report_restore_rejects_duplicate_origin_run_id_without_writing(tmp_path: Path) -> None:
    """AC4: Two active R2 envelopes sharing (origin, run_id) fail closed before any target write."""
    src_a, _, _, _ = _make_report_store(tmp_path, "src-dup-a")
    src_b, _, _, _ = _make_report_store(tmp_path, "src-dup-b")
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    saved_a = src_a.save_report(_make_ingested(run_id="dup-run-1"))
    saved_b = src_b.save_report(_make_ingested(run_id="dup-run-1"))
    # Ensure distinct opaque report_ids by rewriting src_b envelope under a fresh id.
    source_b = src_b.read_replica_source(saved_b.report.report_id)
    assert source_b is not None
    alt_id = "f" * 32
    assert alt_id != saved_a.report.report_id
    dup_source = report_r2.ReplicaSource(
        report_id=alt_id,
        state=source_b.state,
        generation=source_b.generation,
        created_at=source_b.created_at,
        origin=source_b.origin,
        run_id=source_b.run_id,
        archived_at=source_b.archived_at,
        payload_sha256=source_b.payload_sha256,
        report=source_b.report,
        identity=source_b.identity,
        dcf_revisions=(),
    )
    assert adapter.drain(src_a).acked == 1
    client.objects[report_r2.report_object_key(alt_id)] = report_r2.encode_replica_envelope(dup_source)

    target_repo, _, _, _ = _make_report_store(tmp_path, "target-dup")
    with pytest.raises(report_r2.ReplicaError) as exc:
        adapter.rehearse_restore(target_repo)
    assert exc.value.code == "invalid_envelope"
    assert target_repo.is_empty_for_restore() is True


def test_report_restore_is_atomic_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC4: A mid-batch write error rolls back tombstones and earlier reports atomically."""
    src_repo, clock, _, _ = _make_report_store(tmp_path, "src-atomic")
    client = FakeS3()
    adapter = report_r2.ReportR2Adapter(client, SETTINGS["R2_BUCKET"])

    src_repo.save_report(_make_ingested(run_id="keep-1"))
    src_repo.save_report(_make_ingested(run_id="keep-2", completed_at="2026-10-30T10:00:00+00:00"))
    gone = src_repo.save_report(_make_ingested(run_id="gone-1"))
    clock.advance(timedelta(minutes=1))
    src_repo.delete_report(gone.report.report_id)
    assert adapter.drain(src_repo).acked == 3

    target_repo, _, _, _ = _make_report_store(tmp_path, "target-atomic")
    orig_insert = SqliteAnalysisReportStore._restore_report_snapshot_in_tx
    calls = 0

    def fail_second(connection, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise sqlite3.OperationalError("synthetic disk error")
        return orig_insert(connection, **kwargs)

    monkeypatch.setattr(SqliteAnalysisReportStore, "_restore_report_snapshot_in_tx", staticmethod(fail_second))
    with pytest.raises(ReportStoreError):
        adapter.rehearse_restore(target_repo)
    assert target_repo.is_empty_for_restore() is True
    assert target_repo.has_tombstone(gone.report.report_id) is None
