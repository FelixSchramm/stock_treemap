"""Exercise R2 publication, recovery and backups with an in-memory S3 client."""

import gzip
import hashlib
import io
import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from unittest.mock import ANY, Mock

import pytest
from botocore.exceptions import ClientError
from test_backend_export import DAY, _seed_store, _snapshot_bytes

from portfolio_dashboard.backend import r2, store
from portfolio_dashboard.backend.__main__ import main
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
