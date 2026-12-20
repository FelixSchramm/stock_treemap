"""Exercise the polling CLI, transport validation and recovery with synthetic inputs."""

import json
import os
from contextlib import closing
from datetime import timedelta
from functools import partial
from pathlib import Path
from unittest.mock import ANY, Mock, call
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from test_backend_daily import NOW
from test_backend_daily import settings as settings
from test_backend_daily import sources as sources
from test_backend_r2 import SETTINGS, FakeS3

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import daily, requests, store
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.r2 import Publisher


class RequestS3(FakeS3):
    """Add request-specific metadata, quarantine copying and status history."""

    def __init__(self):
        """Initialize the clock and history for synthetic writes."""
        super().__init__()
        self.now = NOW
        self.modified = {}
        self.statuses = []
        self.downloads = []
        self.fail_status = None

    def get_object(self, *, Bucket, Key):
        """Track reads and simulate an object disappearing between listing and reading."""
        self.downloads.append(Key)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return super().get_object(Bucket=Bucket, Key=Key)

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        """Track all successful status writes and allow an injected transport failure."""
        if Key.startswith("data/status/"):
            status = json.loads(Body)
            if status["status"] == self.fail_status:
                raise OSError("synthetic transport failure")
            self.statuses.append(status)
        self.modified[Key] = self.now
        return super().put_object(Bucket=Bucket, Key=Key, Body=Body, **kwargs)

    def list_objects_v2(self, **kwargs):
        """Return the size and modification time supplied by the S3 list API."""
        page = super().list_objects_v2(**kwargs)
        for obj in page["Contents"]:
            key = obj["Key"]
            obj.update(Size=len(self.objects[key]), LastModified=self.modified.get(key, self.now))
        return page

    def copy_object(self, *, Bucket, Key, CopySource):
        """Copy rejected bytes without downloading them to the backend."""
        source = CopySource["Key"]
        if source not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "CopyObject")
        return self.put_object(Bucket=Bucket, Key=Key, Body=self.objects[source])


@pytest.fixture
def queue(settings, tmp_path, monkeypatch):
    """Configure the real CLI with a fake R2 endpoint, synthetic company and fixed clock."""
    bucket = RequestS3()
    inputs = tmp_path / "inputs"
    (inputs / "requests").mkdir(parents=True)
    publisher = Publisher(bucket, SETTINGS["R2_BUCKET"], tmp_path / "mirror")
    monkeypatch.setattr(requests, "load_publisher", Mock(return_value=publisher))
    monkeypatch.setattr(cli, "run_poll", partial(requests.run_poll, clock=lambda: bucket.now))
    monkeypatch.delenv("DEPOT_INPUTS_DIR", raising=False)
    with closing(store.open_store(settings.db_path)) as db, db:
        store.upsert_company(
            db, store.Company("MSFT", "MSFT", None, "Synthetic company", "stock", "USD", "NMS", ("default",)),
        )
    return bucket, publisher, inputs


def _submit(bucket, *, kind="full", key=None, at=NOW, request_id=None, payload=None, local: Path | None = None):
    """Write one synthetic request, optionally overriding the raw bytes or payload fields."""
    request_id = request_id or str(uuid4())
    body = {"id": request_id, "kind": kind, "key": key, "requested_at": at.isoformat()}
    data = payload if isinstance(payload, bytes) else json.dumps(body | (payload or {})).encode()
    if local is None:
        bucket.objects[f"inputs/requests/{request_id}.json"] = data
    else:
        (local / "requests" / f"{request_id}.json").write_bytes(data)
    return request_id


def _history(bucket, request_id):
    """Read the status transitions observed by a polling app."""
    return [entry for entry in bucket.statuses if entry["id"] == request_id]


def _dispatch_mocks(monkeypatch, publisher):
    """Replace network phases with recorded calls and keep the real snapshot publisher."""
    phases = Mock()
    phases.markets.return_value = True
    phases.valuation.return_value = True
    phases.fetch.return_value = True
    monkeypatch.setattr(daily, "refresh_markets", phases.markets)
    monkeypatch.setattr(daily, "refresh_valuation", phases.valuation)
    monkeypatch.setattr(daily, "refresh_analysis_data", phases.fetch)
    monkeypatch.setattr(daily, "refresh_analysis_results", phases.compute)
    phases.attach_mock(Mock(wraps=publisher.publish_snapshot), "publish")
    monkeypatch.setattr(publisher, "publish_snapshot", phases.publish)
    monkeypatch.setattr(publisher, "backup", phases.backup)
    return phases


def test_ac1_full_runs_selected_steps_and_publishes(queue, settings, sources, monkeypatch):
    """Run Depot and Watchlist, markets, valuation, export and publish under one lock."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)
    phases.attach_mock(Mock(wraps=daily._load_bundles), "load")
    monkeypatch.setattr(daily, "_load_bundles", phases.load)
    request_id = _submit(bucket)

    assert cli.main(["poll"]) == 0
    assert [record[0] for record in phases.mock_calls] == ["load", "markets", "valuation", "publish"]
    assert bucket.manifest()["files"]["core"]["object"]
    queued, running, done = _history(bucket, request_id)
    assert [entry["status"] for entry in (queued, running, done)] == ["queued", "running", "done"]
    assert running["run_id"] == done["run_id"]
    assert done["queued_at"] == done["started_at"] == done["finished_at"] == NOW.isoformat()
    assert f"inputs/requests/{request_id}.json" not in bucket.objects
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, done["run_id"]).kind == "request"
        assert {row["kind"] for row in db.execute("SELECT kind FROM snapshots")} == {"depot", "watchlist"}


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("payload", [
    b" " * 5120, b"{", b"\xff", b'{"id":1,"id":2}', b"[" * 1500 + b"]" * 1500,
    {"kind": "shell"}, {"kind": []}, {"id": None}, {"requested_at": "2026-12-20"},
    {"requested_at": 1}, {"requested_at": "0001-01-01T00:00:00+01:00"},
    {"kind": "company", "key": "UNKNOWN"}, {"kind": "company", "key": None},
    {"kind": "company", "key": "\ud800"}, {"key": "MSFT"}, {"extra": True},
])
def test_ac2_rejects_bad_requests(queue, monkeypatch, local, payload):
    """Quarantine each invalid request with a sanitized status and no backend work."""
    bucket, _, inputs = queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    work = Mock()
    monkeypatch.setattr(requests, "load_settings", work)
    request_id = _submit(bucket, payload=payload, local=inputs if local else None)
    if local:
        original = (inputs / "requests" / f"{request_id}.json").read_bytes()
    else:
        original = bucket.objects[f"inputs/requests/{request_id}.json"]

    assert cli.main(["poll"]) == 0
    rejected, = _history(bucket, request_id)
    assert rejected["status"] == "rejected" and rejected["reason"]
    work.assert_not_called()
    if local:
        assert not (inputs / "requests" / f"{request_id}.json").exists()
        assert (inputs / "rejected" / f"{request_id}.json").read_bytes() == original
    else:
        assert f"inputs/requests/{request_id}.json" not in bucket.objects
        assert bucket.objects[f"inputs/rejected/{request_id}.json"] == original
    if len(original) > 4096:
        assert f"inputs/requests/{request_id}.json" not in bucket.downloads


def test_ac3_merges_company_requests_and_selects_oldest(queue, monkeypatch):
    """Oldest first across a paginated queue, merging all copies of the chosen group."""
    bucket, publisher, inputs = queue
    bucket.page_size = 1
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    phases = _dispatch_mocks(monkeypatch, publisher)
    valuation = _submit(bucket, kind="valuation", at=NOW - timedelta(minutes=1))
    first = _submit(bucket, kind="company", key="MSFT", at=NOW - timedelta(minutes=2))
    second = _submit(bucket, kind="company", key="MSFT", local=inputs)

    assert cli.main(["poll"]) == 0
    assert [record[0] for record in phases.mock_calls] == ["fetch", "compute", "publish"]
    assert phases.fetch.call_args.kwargs["only"] == phases.compute.call_args.kwargs["only"] == "MSFT"
    a, b = (_history(bucket, request_id)[-1] for request_id in (first, second))
    assert a["status"] == b["status"] == "done"
    assert a["run_id"] == b["run_id"]
    assert _history(bucket, valuation)[-1]["status"] == "queued"
    assert cli.main(["poll"]) == 0
    assert _history(bucket, valuation)[-1]["status"] == "done"


def test_ac4_seventh_full_is_rate_limited_until_berlin_midnight(queue, monkeypatch):
    """Count actual full runs, including failures, across separate poll calls."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)
    monkeypatch.setattr(daily, "_load_bundles", Mock(side_effect=OSError("synthetic provider failure")))
    bucket.now = NOW.replace(hour=22, minute=59)
    for _ in range(6):
        request_id = _submit(bucket)
        assert cli.main(["poll"]) == 1
        assert _history(bucket, request_id)[-1]["status"] == "failed"
    request_id = _submit(bucket)
    assert cli.main(["poll"]) == 0
    assert _history(bucket, request_id)[-1]["status"] == "rate_limited"
    assert f"inputs/requests/{request_id}.json" not in bucket.objects
    assert daily._load_bundles.call_count == 6
    phases.publish.assert_not_called()

    bucket.now += timedelta(minutes=1)
    request_id = _submit(bucket)
    assert cli.main(["poll"]) == 1
    assert _history(bucket, request_id)[-1]["status"] == "failed"
    assert daily._load_bundles.call_count == 7


def test_ac5_local_valuation_publishes_to_r2_and_mirror(queue, monkeypatch):
    """Read the configured local inbox and expose identical terminal status bytes."""
    bucket, publisher, inputs = queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    phases = _dispatch_mocks(monkeypatch, publisher)
    request_id = _submit(bucket, kind="valuation", local=inputs)
    name = f"{request_id}.json"

    assert cli.main(["poll"]) == 0
    assert not (inputs / "requests" / name).exists()
    assert not (inputs / "rejected").exists()
    assert [record[0] for record in phases.mock_calls] == ["valuation", "publish"]
    raw = bucket.objects[f"data/status/{name}"]
    assert json.loads(raw)["status"] == "done"
    assert (publisher.mirror / "status" / name).read_bytes() == raw


def test_publish_failure_is_reported_with_run_id(queue, monkeypatch):
    """Keep the request under the shared lock through publishing and report a safe failure."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)

    def fail_publish(_db, path):
        """Check lock ownership before injecting a private transport exception."""
        with pytest.raises(TimeoutError), backend_lock(path):
            pytest.fail("poll released its lock before publishing")
        raise OSError("synthetic private provider detail")

    phases.publish.side_effect = fail_publish
    request_id = _submit(bucket, kind="valuation")
    key = f"inputs/requests/{request_id}.json"
    bucket.objects[key] = bucket.objects[key].ljust(4096, b" ")
    assert cli.main(["poll"]) == 1
    _, running, final = _history(bucket, request_id)
    assert (final["status"], final["run_id"]) == ("failed", running["run_id"])
    assert final["reason"] == "Snapshot-Veröffentlichung fehlgeschlagen."
    assert key not in bucket.objects


def test_ac6_held_lock_exits_before_loading_bucket(queue, settings):
    """Skip immediately with exit code zero even when R2 initialization would fail."""
    bucket, _, _ = queue
    requests.load_publisher.side_effect = AssertionError("bucket was touched")
    _submit(bucket)
    with backend_lock(settings.db_path):
        assert cli.main(["poll"]) == 0
    requests.load_publisher.assert_not_called()
    assert not bucket.operations


def test_status_retention_leaves_recent_and_unmanaged_files(queue):
    """Remove only managed status files older than seven days in each destination."""
    bucket, publisher, _ = queue
    directory = publisher.mirror / "status"
    directory.mkdir(parents=True)
    names = [f"{uuid4()}.json", f"{uuid4()}.json", "unmanaged.json"]
    moments = (NOW - timedelta(days=8), NOW - timedelta(days=7), NOW - timedelta(days=8))
    for name, moment in zip(names, moments, strict=True):
        key = f"data/status/{name}"
        bucket.objects[key] = b"{}"
        bucket.modified[key] = moment
        file = directory / name
        file.write_bytes(b"{}")
        os.utime(file, (moment.timestamp(), moment.timestamp()))
    assert cli.main(["poll"]) == 0
    assert set(bucket.objects) == {f"data/status/{name}" for name in names[1:]}
    assert sorted(path.name for path in directory.iterdir()) == sorted(names[1:])


def test_durable_stale_hook_fires_once_after_nine_berlin_time(queue, monkeypatch):
    """Do not check before 09:00 Berlin time, then check once per day even across connections."""
    bucket, _, _ = queue
    hook = Mock()
    monkeypatch.setattr(requests, "check_stale_data", hook)
    bucket.now = NOW.replace(hour=7, minute=59)
    assert cli.main(["poll"]) == 0
    hook.assert_not_called()
    bucket.now += timedelta(minutes=1)
    assert cli.main(["poll"]) == 0
    assert cli.main(["poll"]) == 0
    bucket.now += timedelta(days=1, minutes=5)
    assert cli.main(["poll"]) == 0
    assert hook.call_args_list == [call(ANY, NOW.date()), call(ANY, NOW.date() + timedelta(days=1))]


def test_retry_after_status_write_failure_does_not_repeat_work(queue, monkeypatch):
    """A completed run has a durable receipt even if its final status could not be uploaded."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)
    request_id = _submit(bucket, kind="valuation")

    bucket.fail_status = "done"
    assert cli.main(["poll"]) == 1
    assert f"inputs/requests/{request_id}.json" in bucket.objects
    assert _history(bucket, request_id)[-1]["status"] == "running"
    bucket.fail_status = None
    assert cli.main(["poll"]) == 0
    assert [entry["status"] for entry in _history(bucket, request_id)] == ["queued", "running", "done"]
    phases.publish.assert_called_once()
    assert f"inputs/requests/{request_id}.json" not in bucket.objects


def test_interrupted_run_is_marked_failed_for_all_members(queue, monkeypatch):
    """An interrupted dispatch is reported with its original run ID without redoing work."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)
    phases.fetch.side_effect = KeyboardInterrupt
    ids = [_submit(bucket, kind="company", key="MSFT") for _ in range(2)]
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])
    assert cli.main(["poll"]) == 0
    for request_id in ids:
        _, running, final = _history(bucket, request_id)
        assert (final["status"], final["run_id"]) == ("failed", running["run_id"])
    phases.fetch.assert_called_once()
    phases.publish.assert_not_called()


def test_local_symlink_is_quarantined_without_reading_target(queue, monkeypatch, tmp_path):
    """Link entries cannot submit an outside file to the queue."""
    bucket, publisher, inputs = queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    phases = _dispatch_mocks(monkeypatch, publisher)
    request_id = str(uuid4())
    other = tmp_path / "outside" / "requests"
    other.mkdir(parents=True)
    _submit(bucket, kind="valuation", request_id=request_id, local=other.parent)
    (inputs / "requests" / f"{request_id}.json").symlink_to(other / f"{request_id}.json")

    assert cli.main(["poll"]) == 0
    assert _history(bucket, request_id)[-1]["status"] == "rejected"
    assert (inputs / "rejected" / f"{request_id}.json").is_symlink()
    assert (other / f"{request_id}.json").is_file()
    assert not phases.mock_calls


@pytest.mark.parametrize("disagree", [False, True])
def test_same_request_id_in_both_sources(queue, monkeypatch, disagree):
    """Identical copies share a dispatch and conflicting copies are quarantined."""
    bucket, publisher, inputs = queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    phases = _dispatch_mocks(monkeypatch, publisher)
    request_id = _submit(bucket, kind="valuation")
    _submit(bucket, kind="company" if disagree else "valuation", key="MSFT" if disagree else None,
            request_id=request_id, local=inputs)
    assert cli.main(["poll"]) == 0
    assert _history(bucket, request_id)[-1]["status"] == ("rejected" if disagree else "done")
    assert phases.publish.call_count == int(not disagree)
    assert not (inputs / "requests" / f"{request_id}.json").exists()
    assert f"inputs/requests/{request_id}.json" not in bucket.objects


def test_disappearing_input_and_non_uuid_filename(queue, monkeypatch):
    """Tolerate a deleted object and quarantine invalid names under a safe status ID."""
    bucket, publisher, _ = queue
    phases = _dispatch_mocks(monkeypatch, publisher)
    vanished = _submit(bucket)
    wrong = "inputs/requests/nested/wrong.json"
    bucket.objects[wrong] = b"{}"
    list_objects = bucket.list_objects_v2

    def disappearing_list(**kwargs):
        """Remove the object just after the list operation saw it."""
        page = list_objects(**kwargs)
        bucket.objects.pop(f"inputs/requests/{vanished}.json", None)
        return page

    monkeypatch.setattr(bucket, "list_objects_v2", disappearing_list)
    assert cli.main(["poll"]) == 0
    rejected, = bucket.statuses
    assert rejected["status"] == "rejected"
    assert f"inputs/rejected/{rejected['id']}.json" in bucket.objects
    assert not phases.mock_calls
