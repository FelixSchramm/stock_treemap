"""Exercise the polling CLI, transport validation and recovery with synthetic inputs."""

import gzip
import json
import logging
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import ANY, Mock, call
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from test_backend_daily import (
    DEPOT_SYMBOLS,
    NOW,
    WATCHLIST_SYMBOLS,
    _depot_and_watchlist_metrics,
)
from test_backend_daily import settings as settings
from test_backend_daily import sources as sources
from test_backend_r2 import SETTINGS, FakeS3
from test_dcf import AT, flat_case
from test_fundamentals_config import entry as config_entry

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import (
    daily,
    depot_performance,
    depot_risk,
    performance_prices,
    requests,
    store,
    valuation,
)
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.performance_prices import (
    COMPARISON_ETFS,
    NOT_LOADED_REASON,
    StoredSeries,
)
from portfolio_dashboard.backend.r2 import Publisher
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.fundamentals_cache import store_key
from portfolio_dashboard.fundamentals_config import load_fundamental_subjects
from portfolio_dashboard.fundamentals_loader import (
    FundamentalsBundle,
    FundamentalsEntry,
    FundamentalsStatus,
)
from portfolio_dashboard.intrinsic_models import InputReference
from portfolio_dashboard.models import (
    PortfolioSnapshot,
    Position,
    Provenance,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.performance import DepotPerformance
from portfolio_dashboard.portfolio_risk import DepotRisk
from portfolio_dashboard.private_store import PrivateDatabase
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.request_client import LocalRequestClient
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.scenario_codec import encode_document
from portfolio_dashboard.scenarios import ScenarioRepository
from portfolio_dashboard.valuation_detail import new_document, save_scenario
from portfolio_dashboard.valuations import value_portfolio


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


def _stub_performance_yahoo(monkeypatch, *extra_symbols):
    """Install an offline Yahoo stub for ``refresh_performance_prices``."""
    from test_performance_prices import Yahoo

    yahoo = Yahoo()
    yahoo.now = NOW
    for symbol in (*COMPARISON_ETFS, *DEPOT_SYMBOLS, *extra_symbols):
        yahoo.add(symbol, {date(2025, 12, 9): 100, (NOW - timedelta(days=1)).date(): 105, NOW.date(): 110})
    defaults = performance_prices.refresh_performance_prices.__kwdefaults__
    monkeypatch.setitem(defaults, "ticker_factory", yahoo.ticker)
    monkeypatch.setitem(defaults, "sleep", lambda _: None)
    return yahoo


def _with_third_purchase(sources, monkeypatch):
    """Serve the two fixture positions plus a newly purchased third EUR position."""
    from test_refresh import _sheet_payload
    from test_watchlist_refresh import Response, Session

    depot_payload = _sheet_payload([
        [f"Synthetic stock {n}", "", "Aktie", n, "", "EUR", "", "", 10 * n, "", "", "Demo", ""]
        for n in (1, 2, 3)
    ])
    for values, symbol in zip(
        depot_payload["valueRanges"][0]["values"][1:], (*DEPOT_SYMBOLS, "SYN3.DE")
    ):
        values[3] = "share"
        values[8:12] = [symbol, "GER", "EUR", 46000]
    watch_transport = sources[0]()
    _, watch_response, derivate_response = watch_transport.events
    transport = Session(Response(depot_payload, 200), watch_response, derivate_response)
    transport.close = Mock()
    monkeypatch.setattr(daily, "build_readonly_session", Mock(return_value=transport))
    sources[1].add("SYN3.DE", "GER", "EUR")


def test_ac1_full_runs_selected_steps_and_publishes(queue, settings, sources, monkeypatch):
    """Run Depot and Watchlist, performance, risk, markets, valuation and publish under one lock."""
    bucket, publisher, _ = queue
    yahoo = _stub_performance_yahoo(monkeypatch)
    phases = _dispatch_mocks(monkeypatch, publisher)
    phases.attach_mock(Mock(wraps=daily._load_bundles), "load")
    monkeypatch.setattr(daily, "_load_bundles", phases.load)
    phases.attach_mock(Mock(wraps=daily.refresh_depot_performance), "performance")
    monkeypatch.setattr(daily, "refresh_depot_performance", phases.performance)
    phases.attach_mock(Mock(wraps=daily.refresh_depot_risk), "risk")
    monkeypatch.setattr(daily, "refresh_depot_risk", phases.risk)
    request_id = _submit(bucket)

    assert cli.main(["poll"]) == 0
    assert [record[0] for record in phases.mock_calls] == [
        "load", "performance", "risk", "markets", "valuation", "publish"]
    assert phases.performance.call_args.kwargs["request_prices"] is True
    assert phases.performance.call_args.kwargs["missing_only"] is True
    assert {symbol for symbol, _, _ in yahoo.requests} == {*COMPARISON_ETFS, *DEPOT_SYMBOLS}
    assert bucket.manifest()["files"]["core"]["object"]
    queued, running, done = _history(bucket, request_id)
    assert [entry["status"] for entry in (queued, running, done)] == ["queued", "running", "done"]
    assert running["run_id"] == done["run_id"]
    assert done["queued_at"] == done["started_at"] == done["finished_at"] == NOW.isoformat()
    assert f"inputs/requests/{request_id}.json" not in bucket.objects
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, done["run_id"]).kind == "request"
        assert {row["kind"] for row in db.execute("SELECT kind FROM snapshots")} == {"depot", "watchlist"}
        risk = store.get_result(db, "depot", "", "risk", DepotRisk)
        assert risk is not None and risk.as_of == NOW.date()
        assert {row.key for row in risk.payload.risk.underlyings} == {
            "XX0000000011", "XX0000000022"}


def test_full_request_after_purchase_loads_missing_and_renews_risk(
    queue, settings, sources, monkeypatch
):
    """#531 AC5: a full request after a purchase loads only the new series and includes it in risk."""
    bucket, publisher, _ = queue
    yahoo = _stub_performance_yahoo(monkeypatch, "SYN3.DE")
    _dispatch_mocks(monkeypatch, publisher)
    yesterday = NOW - timedelta(days=1)
    assert daily.run_daily(
        settings, step="depot-performance", clock=lambda: yesterday,
        ticker_factory=yahoo.ticker, sleep=lambda _: None,
    ).status == "ok"
    sources[0]()
    assert daily.run_daily(
        settings, step="depot-risk", clock=lambda: yesterday,
        ticker_factory=yahoo.ticker, sleep=lambda _: None,
    ).status == "ok"
    yahoo.requests.clear()

    _with_third_purchase(sources, monkeypatch)
    request_id = _submit(bucket)
    assert cli.main(["poll"]) == 0
    done = _history(bucket, request_id)[-1]
    assert done["status"] == "done"
    assert [symbol for symbol, _, _ in yahoo.requests] == ["SYN3.DE"]
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, done["run_id"]).status == "ok"
        perf = store.get_result(db, "depot", "", "performance", DepotPerformance)
        assert perf is not None and perf.payload.missing == {}
        risk = store.get_result(db, "depot", "", "risk", DepotRisk)
        assert risk is not None and risk.as_of == NOW.date()
        assert {row.key for row in risk.payload.risk.underlyings} == {
            "XX0000000011", "XX0000000022", "XX0000000033"}


def test_booking_refresh_waits_through_coalescing_window(queue, monkeypatch):
    """Keep the request queued until all bookings in its minute can reach the journal."""
    bucket, publisher, inputs = queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    run = Mock(side_effect=lambda db, path, run, *args, **kwargs: replace(run, status="ok"))
    monkeypatch.setattr(requests, "run_steps", run)
    client = LocalRequestClient(inputs, publisher.mirror, clock=lambda: bucket.now)
    manual = client.submit_refresh("full")
    booking, reused = client.submit_booking_refresh()
    assert not reused
    assert booking.id != manual.id
    remote = _submit(bucket, payload={"after_booking": True})

    assert cli.main(["poll"]) == 0
    assert _history(bucket, booking.id)[-1]["status"] == "queued"
    assert _history(bucket, manual.id)[-1]["status"] == "done"
    assert _history(bucket, remote)[-1]["status"] == "rejected"
    assert run.call_count == 1
    bucket.now += timedelta(seconds=59)
    assert client.submit_booking_refresh() == (booking, True)
    assert cli.main(["poll"]) == 0
    assert _history(bucket, booking.id)[-1]["status"] == "queued"
    assert (inputs / "requests" / f"{booking.id}.json").exists()
    assert run.call_count == 1

    bucket.now += timedelta(seconds=1)
    assert cli.main(["poll"]) == 0
    assert _history(bucket, booking.id)[-1]["status"] == "done"
    assert run.call_count == 2
    assert not (inputs / "requests" / f"{booking.id}.json").exists()


def test_full_request_failed_missing_series_is_partial_and_keeps_others(
    queue, settings, sources, monkeypatch
):
    """#531 AC4: a failed missing-price request stores partial performance and keeps other series."""
    bucket, publisher, _ = queue
    yahoo = _stub_performance_yahoo(monkeypatch)
    _dispatch_mocks(monkeypatch, publisher)
    assert daily.run_daily(
        settings, step="depot-performance", clock=lambda: NOW,
        ticker_factory=yahoo.ticker, sleep=lambda _: None,
    ).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        before = {
            key: store.get_dataset(db, key, "performance_prices", StoredSeries).payload
            for key in ("XX0000000011", "XX0000000022", *COMPARISON_ETFS)
        }

    _with_third_purchase(sources, monkeypatch)
    yahoo.requests.clear()
    yahoo.failures["SYN3.DE"] = ConnectionError("synthetic")

    request_id = _submit(bucket)
    assert cli.main(["poll"]) == 0
    done = _history(bucket, request_id)[-1]
    assert done["status"] == "done"
    assert depot_performance.PARTIAL_MESSAGE in done["reason"]
    assert [symbol for symbol, _, _ in yahoo.requests] == ["SYN3.DE"]
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, done["run_id"]).status == "partial"
        perf = store.get_result(db, "depot", "", "performance", DepotPerformance)
        assert perf is not None and perf.payload.missing == {"XX0000000033": NOT_LOADED_REASON}
        after = {
            key: store.get_dataset(db, key, "performance_prices", StoredSeries).payload
            for key in ("XX0000000011", "XX0000000022", *COMPARISON_ETFS)
        }
        assert after == before


def test_full_request_failing_risk_is_partial_and_keeps_previous_risk(
    queue, settings, sources, monkeypatch
):
    """#531 AC5: a failing depot-risk step marks the request partial and keeps previous risk."""
    bucket, publisher, _ = queue
    yahoo = _stub_performance_yahoo(monkeypatch)
    _dispatch_mocks(monkeypatch, publisher)
    yesterday = NOW - timedelta(days=1)
    assert daily.run_daily(
        settings, step="depot-risk", clock=lambda: yesterday,
        ticker_factory=yahoo.ticker, sleep=lambda _: None,
    ).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        previous = store.get_result(db, "depot", "", "risk", DepotRisk)
        assert previous is not None and previous.as_of == yesterday.date()

    sources[0]()
    monkeypatch.setattr(depot_risk, "build_risk", Mock(side_effect=RuntimeError("synthetic")))
    request_id = _submit(bucket)
    assert cli.main(["poll"]) == 0
    done = _history(bucket, request_id)[-1]
    assert done["status"] == "done"
    assert depot_risk.PARTIAL_MESSAGE in done["reason"]
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, done["run_id"]).status == "partial"
        assert store.get_result(db, "depot", "", "risk", DepotRisk) == previous


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("payload", [
    b" " * 5120, b"{", b"\xff", b'{"id":1,"id":2}', b"[" * 1500 + b"]" * 1500,
    {"kind": "shell"}, {"kind": []}, {"id": None}, {"requested_at": "2026-12-20"},
    {"requested_at": 1}, {"requested_at": "0001-01-01T00:00:00+01:00"},
    {"kind": "company", "key": "UNKNOWN"}, {"kind": "company", "key": None},
    {"kind": "company", "key": "\ud800"}, {"key": "MSFT"}, {"extra": True},
    {"after_booking": False}, {"after_booking": 1},
    {"kind": "valuation", "after_booking": True},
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


def test_a_local_request_waits_for_the_lock(queue, settings, monkeypatch):
    """The marker is gone once the run started, so it must not give up during a short live run."""
    bucket, publisher, inputs = queue
    _dispatch_mocks(monkeypatch, publisher)
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    request_id = _submit(bucket, kind="valuation", local=inputs)
    held = backend_lock(settings.db_path)
    held.__enter__()
    naps = []

    def release(seconds):
        """End the other command while the poll sleeps."""
        naps.append(seconds)
        held.__exit__(None, None, None)

    monkeypatch.setattr("portfolio_dashboard.backend.lock.sleep", release)
    assert cli.main(["poll"]) == 0
    assert naps == [1]
    assert _history(bucket, request_id)[-1]["status"] == "done"


def test_a_local_request_survives_a_lock_that_stays_busy(queue, settings, monkeypatch):
    """After the wait the poll ends without an error and leaves the request to the timer."""
    bucket, _, inputs = queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    monkeypatch.setattr(requests, "_LOCK_WAIT_SECONDS", 0.01)
    request_id = _submit(bucket, local=inputs)
    with backend_lock(settings.db_path):
        assert cli.main(["poll"]) == 0
    assert (inputs / "requests" / f"{request_id}.json").exists()
    assert not bucket.operations


def test_requests_of_another_kind_wake_the_next_run(queue, monkeypatch, tmp_path):
    """One run takes one kind; the marker starts the next run until nothing is left."""
    bucket, publisher, inputs = queue
    _dispatch_mocks(monkeypatch, publisher)
    marker = tmp_path / "wake" / "poll"
    monkeypatch.setenv("DEPOT_WAKE_DIR", str(marker.parent))
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    first = _submit(bucket, kind="valuation", local=inputs)
    second = _submit(bucket, kind="company", key="MSFT", at=NOW + timedelta(seconds=1), local=inputs)

    assert cli.main(["poll"]) == 0
    assert _history(bucket, first)[-1]["status"] == "done"
    assert _history(bucket, second)[-1]["status"] == "queued"
    marker.unlink()  # as the unit does
    assert cli.main(["poll"]) == 0
    assert _history(bucket, second)[-1]["status"] == "done"
    assert not marker.exists()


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
    monkeypatch.setenv("DEPOT_SNAPSHOT_DIR", str(publisher.mirror))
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
    written = json.loads((publisher.mirror / "run-request.json").read_text())
    assert (written["status"], written["reason"]) == ("failed", "Aktualisierung wurde unterbrochen.")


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


@pytest.fixture
def assumptions_queue(tmp_path, monkeypatch):
    """Build a synthetic valuation backend with revision 3 saved in the private store."""
    config = tmp_path / "fundamentals.toml"
    proof_dates = {"verified_at": AT, "class_count_verified_at": AT}
    values = (
        config_entry(**proof_dates),
        config_entry(isin="XX0000000002", symbol="SYN.B", share_class_id="synthetic-class-b", **proof_dates),
    )
    config.write_text("".join(
        "[[fundamental]]\n" + "".join(
            f"{key} = {json.dumps(value.isoformat() if isinstance(value, datetime) else value)}\n"
            for key, value in item.items()
        ) for item in values
    ), encoding="utf-8")
    private_dir = tmp_path / "private"
    env = {
        "DEPOT_DB_PATH": str(tmp_path / "master.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": str(private_dir),
        "PORTFOLIO_FUNDAMENTALS_FILE": str(config),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PORTFOLIO_WATCHLIST_RANGE", raising=False)
    monkeypatch.delenv("DEPOT_INPUTS_DIR", raising=False)
    settings = load_settings(env)
    owners = load_fundamental_subjects(str(config)).subjects
    listings = tuple(owner.identity.listing for owner in owners)
    source, base_assumptions = flat_case()
    entries = {}
    reports = {}
    for owner in owners:
        identity = owner.identity
        report_identity = replace(source.report, issuer_id=identity.issuer_id)
        report = replace(
            source, identity=identity, report=report_identity,
            input_version=f"{source.input_version}/{owner.owner_digest()}",
            capital_structure=owner.capital_structure(source.shares_period.as_of),
            observations=tuple(
                replace(o, report=report_identity, provenance=replace(o.provenance, source=identity.source))
                for o in source.observations
            ),
        )
        reports[owner] = report
        entries[identity.listing.instrument] = FundamentalsEntry(
            FundamentalsStatus.CURRENT, identity, report_set=report,
            retrieved_at=AT, last_checked_at=AT,
        )
    first_owner, second_owner = owners
    first_report = reports[first_owner]
    repository = ScenarioRepository(PrivateDatabase.for_backend(private_dir))
    doc = new_document(first_report, AT)
    for rev in (1, 2, 3):
        updated = replace(
            base_assumptions,
            inputs=InputReference.from_report_set(first_report),
            version=f"synthetic-v{rev}",
            safety_margin=Decimal("0.1") * rev,
        )
        doc = repository.save(save_scenario(doc, updated, AT + timedelta(minutes=rev)))
    assert doc.revision == 3

    snapshot = PortfolioSnapshot(
        AT, SnapshotStatus.COMPLETE,
        tuple(Position(
            f"Synthetic stock {n}", Decimal(1), listing.instrument, None, n, AT,
            valuation=Valuation(
                Decimal(80), ValueStatus.AVAILABLE,
                Provenance(ValuationSource.PROVIDER, AT, AT, "yfinance"), listing.instrument.quote_unit,
            ),
        ) for n, listing in enumerate(listings, 1)),
    )
    portfolio = value_portfolio(snapshot, listings)
    bundle = DashboardBundle(True, snapshot, portfolio, portfolio_returns(portfolio), {}, {}, AT)
    monkeypatch.setattr(daily, "_load_bundles", Mock(return_value=(bundle, None, listings, {}, None)))
    assert daily.run_daily(settings, step="depot-watchlist", clock=lambda: AT).status == "ok"

    def fake_load(instruments, *, refresh):
        """Return synthetic fundamentals without network access."""
        assert refresh
        return FundamentalsBundle({instrument: entries[instrument] for instrument in instruments}, AT)

    loader = Mock()
    loader.load.side_effect = fake_load
    monkeypatch.setattr(valuation, "_build_loader", Mock(return_value=loader))
    assert daily.run_daily(settings, step="valuation", clock=lambda: AT + timedelta(minutes=5)).status == "ok"

    bucket = RequestS3()
    bucket.now = AT + timedelta(minutes=10)
    inputs = tmp_path / "inputs"
    (inputs / "assumptions").mkdir(parents=True)
    (inputs / "requests").mkdir(parents=True)
    publisher = Publisher(bucket, SETTINGS["R2_BUCKET"], tmp_path / "mirror")
    monkeypatch.setattr(requests, "load_publisher", Mock(return_value=publisher))
    monkeypatch.setattr(cli, "run_poll", partial(requests.run_poll, clock=lambda: bucket.now))
    return bucket, publisher, inputs, settings, repository, owners, reports, doc, base_assumptions


def _assumption_bytes(doc, *, base_revision, request_id=None, extra=None):
    """Build an assumption submission matching the scenario_codec wire format."""
    body = json.loads(encode_document(doc))
    body["base_revision"] = base_revision
    if request_id is not None:
        body["id"] = request_id
    if extra:
        body.update(extra)
    return json.dumps(body).encode("utf-8")


def _submit_assumption(
    bucket, identity_key, payload: bytes, *, stamp=None, name=None, local: Path | None = None,
):
    """Write an assumption submission under inputs/assumptions/<identity key>/<ISO time>.json."""
    filename = name or f"{(stamp or bucket.now).isoformat()}.json"
    rel = f"{identity_key}/{filename}" if identity_key is not None else filename
    if local is None:
        key = f"inputs/assumptions/{rel}"
        bucket.objects[key] = payload
        return key
    target = local / "assumptions" / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target


def _published_detail(bucket, tmp_path, instrument_id):
    """Decode the published ValuationDetail directly from the R2 core snapshot."""
    core_name = bucket.manifest()["files"]["core"]["object"]
    core_path = tmp_path / f"{core_name}.sqlite"
    core_path.write_bytes(gzip.decompress(bucket.objects[f"data/{core_name}"]))
    with closing(sqlite3.connect(core_path)) as db:
        db.row_factory = sqlite3.Row
        return store.get_result(db, "valuation", instrument_id, "detail", valuation.ValuationDetail).payload


@pytest.mark.parametrize("local", [False, True])
def test_assumptions_ac1_base_revision_3_becomes_4_and_publishes(assumptions_queue, tmp_path, monkeypatch, local):
    """AC1: revision 3 with base_revision 3 becomes revision 4 and appears in published valuation."""
    bucket, _, inputs, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    identity_key = store_key(owner.fetch_key)
    updated_assumptions = replace(
        base_assumptions,
        inputs=InputReference.from_report_set(reports[owner]),
        version="synthetic-v4",
        safety_margin=Decimal("0.4"),
    )
    candidate = save_scenario(doc, updated_assumptions, bucket.now)
    request_id = str(uuid4())
    payload = _assumption_bytes(candidate, base_revision=3, request_id=request_id)
    submitted = _submit_assumption(bucket, identity_key, payload, local=inputs if local else None)
    _submit(bucket, kind="valuation", at=bucket.now, request_id=request_id, local=inputs if local else None)

    assert cli.main(["poll"]) == 0
    saved = repository.get(owner.identity)
    assert saved.revision == 4
    assert saved.scenarios[0].assumptions.safety_margin == Decimal("0.4")
    published = _published_detail(bucket, tmp_path, owner.identity.listing.instrument.instrument_id)
    assert published.revision == 4
    assert published.scenarios[0].saved.assumptions.safety_margin == Decimal("0.4")
    history = _history(bucket, request_id)
    assert [entry["status"] for entry in history] == ["queued", "running", "done"]
    if local:
        assert not submitted.exists()
        assert not (inputs / "requests" / f"{request_id}.json").exists()
    else:
        assert submitted not in bucket.objects
        assert f"inputs/requests/{request_id}.json" not in bucket.objects


def test_assumptions_without_request_file_or_id_publishes(assumptions_queue, tmp_path):
    """An assumption file without an explicit id still saves, runs valuation and reports done."""
    bucket, _, _, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    owner = owners[0]
    updated_assumptions = replace(
        base_assumptions,
        inputs=InputReference.from_report_set(reports[owner]),
        version="synthetic-v4",
        safety_margin=Decimal("0.25"),
    )
    candidate = save_scenario(doc, updated_assumptions, bucket.now)
    _submit_assumption(bucket, store_key(owner.fetch_key), _assumption_bytes(candidate, base_revision=3))

    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 4
    assert _published_detail(bucket, tmp_path, owner.identity.listing.instrument.instrument_id).revision == 4
    assert [entry["status"] for entry in bucket.statuses] == ["queued", "running", "done"]


@pytest.mark.parametrize("local", [False, True])
def test_assumptions_ac2_stale_base_revision_rejected_conflict(assumptions_queue, monkeypatch, local):
    """AC2: base_revision 2 while store has 3 is rejected with conflict and leaves store unchanged."""
    bucket, _, inputs, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    updated_assumptions = replace(
        base_assumptions,
        inputs=InputReference.from_report_set(reports[owner]),
        version="synthetic-stale",
        safety_margin=Decimal("0.45"),
    )
    stale = replace(save_scenario(doc, updated_assumptions, bucket.now), revision=2)
    request_id = str(uuid4())
    payload = _assumption_bytes(stale, base_revision=2, request_id=request_id)
    submitted = _submit_assumption(bucket, store_key(owner.fetch_key), payload, local=inputs if local else None)
    _submit(bucket, kind="valuation", at=bucket.now, request_id=request_id, local=inputs if local else None)

    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 3
    rejected, = _history(bucket, request_id)
    assert rejected["status"] == "rejected"
    assert rejected["code"] == "conflict"
    assert rejected["reason"]
    assert "data/manifest.json" not in bucket.objects
    if local:
        assert not submitted.exists()
        assert (inputs / "rejected" / f"{request_id}.json").read_bytes() == payload
        assert not (inputs / "requests" / f"{request_id}.json").exists()
    else:
        assert submitted not in bucket.objects
        assert bucket.objects[f"inputs/rejected/{request_id}.json"] == payload
        assert f"inputs/requests/{request_id}.json" not in bucket.objects


@pytest.mark.parametrize("local", [False, True])
def test_assumptions_ac3_unknown_identity_and_70kb_rejected(assumptions_queue, monkeypatch, local):
    """AC3: unknown identity and 70 KB assumption files are rejected with their reasons."""
    bucket, _, inputs, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    unknown_id = str(uuid4())
    unknown_payload = _assumption_bytes(doc, base_revision=3, request_id=unknown_id)
    unknown_target = _submit_assumption(
        bucket, "unknown-identity-key", unknown_payload,
        stamp=bucket.now, local=inputs if local else None,
    )
    big_payload = b" " * 70_000
    big_key = store_key(owner.fetch_key)
    big_target = _submit_assumption(
        bucket, big_key, big_payload,
        stamp=bucket.now + timedelta(seconds=1), local=inputs if local else None,
    )

    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 3
    unknown_status, = _history(bucket, unknown_id)
    assert unknown_status["status"] == "rejected"
    assert unknown_status["code"] == "unknown_identity"
    assert unknown_status["reason"]
    big_status, = [entry for entry in bucket.statuses if entry["id"] != unknown_id]
    assert big_status["status"] == "rejected"
    assert big_status["code"] == "invalid"
    assert "64 KiB" in big_status["reason"]
    if local:
        assert not unknown_target.exists()
        assert not big_target.exists()
        assert (inputs / "rejected" / f"{unknown_id}.json").read_bytes() == unknown_payload
        assert (inputs / "rejected" / f"{big_status['id']}.json").read_bytes() == big_payload
    else:
        assert unknown_target not in bucket.objects
        assert big_target not in bucket.objects
        assert big_target not in bucket.downloads
        assert bucket.objects[f"inputs/rejected/{unknown_id}.json"] == unknown_payload
        assert bucket.objects[f"inputs/rejected/{big_status['id']}.json"] == big_payload


@pytest.mark.parametrize("identity_key,name,payload", [
    (None, "stray.json", b"{}"),
    ("nested/path", "2026-12-20T10:00:00+00:00.json", b"{}"),
    ("abc", "not-a-date.json", b"{}"),
    ("abc", "2026-12-20.json", b"{}"),
    ("abc", "2026-12-20T10:00:00+00:00.json", b"{"),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":1,"version":1}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":1,"document":NaN,"base_revision":0}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":1,"document":{},"base_revision":0,"extra":1}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"id":"bad","version":1,"document":{},"base_revision":0}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":1,"document":{},"base_revision":true}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":1,"document":{},"base_revision":-1}'),
    ("abc", "2026-12-20T10:00:00+00:00.json", b'{"version":99,"document":{},"base_revision":0}'),
])
def test_assumptions_rejects_invalid_paths_and_payloads(assumptions_queue, identity_key, name, payload):
    """Malformed assumption paths and envelopes are quarantined as invalid without touching the store."""
    bucket, _, _, _, repository, owners, _, _, _ = assumptions_queue
    target = _submit_assumption(bucket, identity_key, payload, name=name)

    assert cli.main(["poll"]) == 0
    assert repository.get(owners[0].identity).revision == 3
    rejected, = bucket.statuses
    assert rejected["status"] == "rejected"
    assert rejected["code"] == "invalid"
    assert target not in bucket.objects
    assert bucket.objects[f"inputs/rejected/{rejected['id']}.json"] == payload


def test_assumptions_rejects_identity_mismatch_revision_mismatch_and_bad_version(assumptions_queue):
    """Reject a document whose identity, revision or version violates store invariants."""
    bucket, _, _, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    first_owner, second_owner = owners
    second_key = store_key(second_owner.fetch_key)

    # First owner's document placed under second owner's path.
    mismatch_id = str(uuid4())
    _submit_assumption(
        bucket, second_key, _assumption_bytes(doc, base_revision=3, request_id=mismatch_id),
        stamp=bucket.now,
    )
    # Envelope base_revision disagrees with embedded document.revision.
    rev_mismatch_id = str(uuid4())
    _submit_assumption(
        bucket, store_key(first_owner.fetch_key),
        _assumption_bytes(doc, base_revision=2, request_id=rev_mismatch_id),
        stamp=bucket.now + timedelta(seconds=1),
    )
    # Reused version with different safety_margin fails Repository._versions.
    bad_version_id = str(uuid4())
    reused = save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[first_owner]),
            version="synthetic-v3",
            safety_margin=Decimal("0.5"),
        ),
        bucket.now + timedelta(seconds=2),
    )
    _submit_assumption(
        bucket, store_key(first_owner.fetch_key),
        _assumption_bytes(reused, base_revision=3, request_id=bad_version_id),
        stamp=bucket.now + timedelta(seconds=2),
    )

    assert cli.main(["poll"]) == 0
    assert repository.get(first_owner.identity).revision == 3
    for request_id in (mismatch_id, rev_mismatch_id, bad_version_id):
        rejected, = _history(bucket, request_id)
        assert rejected["status"] == "rejected"
        assert rejected["code"] == "invalid"


def test_assumptions_local_symlinks_quarantined_without_reading_target(assumptions_queue, monkeypatch, tmp_path):
    """Symlinks in local assumptions/ are moved to rejected/ without following them."""
    bucket, _, inputs, _, repository, owners, _, doc, _ = assumptions_queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    outside = tmp_path / "outside.json"
    outside.write_bytes(_assumption_bytes(doc, base_revision=3))
    link_top = inputs / "assumptions" / "link.json"
    link_top.symlink_to(outside)
    sub = inputs / "assumptions" / store_key(owners[0].fetch_key)
    sub.mkdir(parents=True)
    link_nested = sub / f"{bucket.now.isoformat()}.json"
    link_nested.symlink_to(outside)

    assert cli.main(["poll"]) == 0
    assert repository.get(owners[0].identity).revision == 3
    assert len(bucket.statuses) == 2
    assert all(s["status"] == "rejected" and s["code"] == "invalid" for s in bucket.statuses)
    assert not link_top.exists()
    assert not link_nested.exists()
    assert outside.is_file()


def test_assumptions_duplicate_id_conflict_and_agreement(assumptions_queue, monkeypatch):
    """Conflicting copies with one id are rejected; identical copies apply once."""
    bucket, _, inputs, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    key = store_key(owner.fetch_key)
    v4_a = save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[owner]),
            version="synthetic-v4a",
            safety_margin=Decimal("0.4"),
        ),
        bucket.now,
    )
    v4_b = save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[owner]),
            version="synthetic-v4b",
            safety_margin=Decimal("0.45"),
        ),
        bucket.now,
    )
    bad_id = str(uuid4())
    _submit_assumption(bucket, key, _assumption_bytes(v4_a, base_revision=3, request_id=bad_id))
    _submit_assumption(bucket, key, _assumption_bytes(v4_b, base_revision=3, request_id=bad_id), local=inputs)
    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 3
    assert _history(bucket, bad_id)[-1]["code"] == "invalid"

    good_id = str(uuid4())
    same = _assumption_bytes(v4_a, base_revision=3, request_id=good_id)
    _submit_assumption(bucket, key, same)
    _submit_assumption(bucket, key, same, local=inputs)
    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 4
    assert [entry["status"] for entry in _history(bucket, good_id)] == ["queued", "running", "done"]


def test_assumptions_completed_receipt_cleans_up_without_conflict(assumptions_queue):
    """A leftover assumption file whose request_id already finished is cleaned up."""
    bucket, _, _, settings, repository, owners, _, doc, _ = assumptions_queue
    request_id = str(uuid4())
    with closing(store.open_store(settings.db_path)) as db, db:
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at, finished_at) VALUES (?, 'valuation', ?, ?)",
            (request_id, bucket.now.isoformat(), bucket.now.isoformat()),
        )
    target = _submit_assumption(
        bucket, store_key(owners[0].fetch_key),
        _assumption_bytes(doc, base_revision=3, request_id=request_id),
    )

    assert cli.main(["poll"]) == 0
    assert target not in bucket.objects
    assert not bucket.statuses
    assert repository.get(owners[0].identity).revision == 3


def test_assumptions_valid_and_invalid_share_id_rejects_without_saving(assumptions_queue, monkeypatch):
    """A valid copy must not save or overwrite rejected status when another copy with the same id failed."""
    bucket, _, inputs, _, repository, owners, reports, doc, base_assumptions = assumptions_queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    key = store_key(owner.fetch_key)
    request_id = str(uuid4())
    candidate = save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[owner]),
            version="synthetic-v4",
            safety_margin=Decimal("0.4"),
        ),
        bucket.now,
    )
    valid_bytes = _assumption_bytes(candidate, base_revision=3, request_id=request_id)
    invalid_bytes = json.dumps({
        "id": request_id, "version": 1, "document": {}, "base_revision": -1,
    }).encode("utf-8")
    valid_target = _submit_assumption(bucket, key, valid_bytes, stamp=bucket.now)
    invalid_target = _submit_assumption(
        bucket, key, invalid_bytes, stamp=bucket.now + timedelta(seconds=1), local=inputs,
    )
    paired = _submit(bucket, kind="valuation", at=bucket.now, request_id=request_id)

    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 3
    assert valid_target not in bucket.objects
    assert not invalid_target.exists()
    assert f"inputs/requests/{request_id}.json" not in bucket.objects
    assert paired
    rejected, = _history(bucket, request_id)
    assert rejected["status"] == "rejected"
    assert rejected["code"] == "invalid"
    assert (inputs / "rejected" / f"{request_id}.json").read_bytes() == invalid_bytes
    rejected_r2 = [v for k, v in bucket.objects.items() if k.startswith("inputs/rejected/")]
    assert rejected_r2 == [valid_bytes]


def test_assumptions_do_not_overwrite_protected_receipt_status(assumptions_queue):
    """Assumptions reusing an existing non-valuation or finished valuation id use fallback rejection ids."""
    bucket, publisher, _, settings, repository, owners, reports, doc, base_assumptions = assumptions_queue
    owner = owners[0]
    key = store_key(owner.fetch_key)
    full_id = str(uuid4())
    done_id = str(uuid4())
    with closing(store.open_store(settings.db_path)) as db, db:
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at, finished_at) VALUES (?, 'full', ?, ?)",
            (full_id, bucket.now.isoformat(), bucket.now.isoformat()),
        )
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at, finished_at) VALUES (?, 'valuation', ?, ?)",
            (done_id, bucket.now.isoformat(), bucket.now.isoformat()),
        )
    publisher._put(
        f"data/status/{full_id}.json",
        json.dumps({"id": full_id, "status": "done"}).encode("utf-8"),
        ContentType="application/json",
    )
    publisher._put(
        f"data/status/{done_id}.json",
        json.dumps({"id": done_id, "status": "done"}).encode("utf-8"),
        ContentType="application/json",
    )
    candidate = save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[owner]),
            version="synthetic-v4",
            safety_margin=Decimal("0.4"),
        ),
        bucket.now,
    )
    _submit_assumption(bucket, key, _assumption_bytes(candidate, base_revision=3, request_id=full_id), stamp=bucket.now)
    _submit_assumption(
        bucket, key,
        json.dumps({"id": full_id, "version": 1, "document": {}, "base_revision": -1}).encode("utf-8"),
        stamp=bucket.now + timedelta(seconds=1),
    )
    _submit_assumption(
        bucket, key,
        json.dumps({"id": done_id, "version": 1, "document": {}, "base_revision": -1}).encode("utf-8"),
        stamp=bucket.now + timedelta(seconds=2),
    )

    assert cli.main(["poll"]) == 0
    assert repository.get(owner.identity).revision == 3
    assert json.loads(bucket.objects[f"data/status/{full_id}.json"])["status"] == "done"
    assert json.loads(bucket.objects[f"data/status/{done_id}.json"])["status"] == "done"
    fallback_statuses = [
        json.loads(value) for name, value in bucket.objects.items()
        if name.startswith("data/status/") and name not in {f"data/status/{full_id}.json", f"data/status/{done_id}.json"}
    ]
    assert len(fallback_statuses) == 3
    assert all(s["status"] == "rejected" and s["code"] == "invalid" for s in fallback_statuses)


def test_ac5_full_request_keeps_dropped_close_from_previous_evening(
    queue, settings, sources, tmp_path, monkeypatch, caplog
):
    """#529 AC5: evening daily followed by morning full request with empty Oct 27 matches complete bars."""
    from datetime import UTC

    from portfolio_dashboard import local_source, watchlist_refresh
    from portfolio_dashboard.backend.live_data import DailyCloses
    from portfolio_dashboard.market_data import YFinanceProvider
    from portfolio_dashboard.refresh import PortfolioRefreshCoordinator
    from portfolio_dashboard.watchlist_refresh import WatchlistRefreshCoordinator

    bucket, publisher, _ = queue
    _dispatch_mocks(monkeypatch, publisher)
    monkeypatch.setattr(daily, "refresh_depot_performance", Mock(return_value=True))
    sheet, yahoo, _ = sources
    evening = datetime(2026, 10, 27, 22, 15, tzinfo=UTC)  # 23:15 CET
    morning = datetime(2026, 10, 28, 8, 40, tzinfo=UTC)  # 09:40 CET
    dropped = date(2026, 10, 27)
    current = [evening]
    yahoo.clock = lambda: current[0]
    provider = partial(YFinanceProvider, ticker_factory=yahoo.factory, clock=lambda: current[0])
    monkeypatch.setattr(local_source, "YFinanceProvider", provider)
    monkeypatch.setattr(
        local_source, "PortfolioRefreshCoordinator",
        partial(PortfolioRefreshCoordinator, clock=lambda: current[0]),
    )
    monkeypatch.setattr(
        watchlist_refresh, "WatchlistRefreshCoordinator",
        partial(WatchlistRefreshCoordinator, clock=lambda: current[0], provider_factory=provider),
    )

    baseline = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "baseline.sqlite"),
        "PORTFOLIO_MODE": "demo",
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": "/synthetic/private",
        "PORTFOLIO_FUNDAMENTALS_FILE": "/synthetic/fundamentals.toml",
        "PORTFOLIO_WATCHLIST_RANGE": "Watchlist!A1:J4",
    })
    sheet()
    assert daily.run_daily(baseline, step="depot-watchlist", clock=lambda: evening).status == "ok"
    sheet()
    assert daily.run_daily(settings, step="depot-watchlist", clock=lambda: evening).status == "ok"

    current[0] = morning
    sheet()
    assert daily.run_daily(baseline, step="depot-watchlist", clock=lambda: morning).status == "ok"

    bucket.now = morning
    yahoo.empty_closes = {dropped}
    sheet()
    request_id = _submit(bucket, kind="full", at=morning)
    with caplog.at_level(logging.INFO, logger=daily.__name__):
        assert cli.main(["poll"]) == 0
    assert _history(bucket, request_id)[-1]["status"] == "done"
    assert [record.getMessage() for record in caplog.records] == [
        "Gespeicherte Schlusskurse ergänzt · Titel=4 · Tage=4",
    ]
    for forbidden in (*DEPOT_SYMBOLS, *WATCHLIST_SYMBOLS, "Synthetic", "110", "111"):
        assert forbidden not in caplog.records[0].getMessage()
    assert _depot_and_watchlist_metrics(settings.db_path) == _depot_and_watchlist_metrics(baseline.db_path)
    with closing(store.open_store(settings.db_path)) as db:
        closes = store.get_result(db, "live", "", "closes", DailyCloses).payload
    assert all(dropped in days for days in closes.values())


def _assumption_candidate(owner, reports, doc, base_assumptions, at, *, version="synthetic-v4", margin="0.4"):
    """Build a synthetic updated scenario document based on ``doc``."""
    return save_scenario(
        doc,
        replace(
            base_assumptions,
            inputs=InputReference.from_report_set(reports[owner]),
            version=version,
            safety_margin=Decimal(margin),
        ),
        at,
    )


def _private_state(settings, instrument_id):
    """Read stored revisions and request receipts directly from the private SQLite store."""
    db_path = Path(settings.app_config.private_data_dir) / "private.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        revisions = [
            row[0] for row in db.execute(
                "SELECT revision FROM scenario_versions WHERE instrument_id = ? ORDER BY revision",
                (instrument_id,),
            ).fetchall()
        ]
        receipts = db.execute(
            "SELECT request_id, base_revision, revision FROM scenario_request_receipts "
            "WHERE instrument_id = ? ORDER BY revision",
            (instrument_id,),
        ).fetchall()
    return revisions, receipts


def _queue_row(settings, request_id):
    """Read one ``request_queue`` row from the master store as a dict or ``None``."""
    with closing(store.open_store(settings.db_path)) as db:
        row = db.execute("SELECT * FROM request_queue WHERE id = ?", (request_id,)).fetchone()
    return dict(row) if row is not None else None


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("paired", [True, False])
def test_assumptions_replay_after_private_commit_before_queue_receipt(
    assumptions_queue, tmp_path, monkeypatch, local, paired,
):
    """AC1: interrupting after private commit and before master enqueue replays to done with rev 4 once."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, inputs, settings, repository, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    request_id = str(uuid4()) if paired else None
    status_id = request_id or str(
        uuid5(NAMESPACE_URL, f"assumptions:{local}:{f'{identity_key}/{bucket.now.isoformat()}.json'!a}")
    )
    payload = _assumption_bytes(candidate, base_revision=3, request_id=request_id)
    submitted = _submit_assumption(bucket, identity_key, payload, local=inputs if local else None)
    if paired:
        _submit(bucket, kind="valuation", at=bucket.now, request_id=request_id, local=inputs if local else None)

    real_submit = ScenarioRepository.submit

    def stop_after_commit(self, *args, **kwargs):
        real_submit(self, *args, **kwargs)
        raise KeyboardInterrupt("synthetic stop after private commit")

    monkeypatch.setattr(ScenarioRepository, "submit", stop_after_commit)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])

    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert _queue_row(settings, status_id) is None
    assert "data/manifest.json" not in bucket.objects
    assert submitted.exists() if local else submitted in bucket.objects
    if paired:
        assert (inputs / "requests" / f"{request_id}.json").exists() if local else (
            f"inputs/requests/{request_id}.json" in bucket.objects
        )

    monkeypatch.setattr(ScenarioRepository, "submit", real_submit)
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert repository.get(owner.identity).scenarios[0].assumptions.safety_margin == Decimal("0.4")
    queued = _queue_row(settings, status_id)
    assert queued["kind"] == "valuation"
    assert queued["run_id"] and queued["finished_at"]
    published = _published_detail(bucket, tmp_path, instrument_id)
    assert published.revision == 4
    assert published.scenarios[0].saved.assumptions.safety_margin == Decimal("0.4")
    assert [entry["status"] for entry in _history(bucket, status_id)] == ["queued", "running", "done"]
    assert not submitted.exists() if local else submitted not in bucket.objects
    if paired:
        assert not (inputs / "requests" / f"{request_id}.json").exists() if local else (
            f"inputs/requests/{request_id}.json" not in bucket.objects
        )

    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert [entry["status"] for entry in _history(bucket, status_id)] == ["queued", "running", "done"]


@pytest.mark.parametrize("local", [False, True])
def test_assumptions_only_recovers_after_enqueue_before_dispatch(
    assumptions_queue, tmp_path, monkeypatch, local,
):
    """AC2: assumptions-only work interrupted after enqueue and before dispatch completes on restart."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, inputs, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    status_id = str(
        uuid5(NAMESPACE_URL, f"assumptions:{local}:{f'{identity_key}/{bucket.now.isoformat()}.json'!a}")
    )
    submitted = _submit_assumption(
        bucket, identity_key, _assumption_bytes(candidate, base_revision=3), local=inputs if local else None,
    )

    real_dispatch = requests._dispatch
    monkeypatch.setattr(requests, "_dispatch", Mock(side_effect=KeyboardInterrupt("stop before dispatch")))
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])

    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    queued = _queue_row(settings, status_id)
    assert queued["kind"] == "valuation"
    assert queued["run_id"] is None and queued["finished_at"] is None
    assert submitted.exists() if local else submitted in bucket.objects

    monkeypatch.setattr(requests, "_dispatch", real_dispatch)
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    finished = _queue_row(settings, status_id)
    assert finished["run_id"] and finished["finished_at"]
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    assert _history(bucket, status_id)[-1]["status"] == "done"
    assert not submitted.exists() if local else submitted not in bucket.objects


def test_assumptions_only_recovers_when_file_removed_after_enqueue(
    assumptions_queue, tmp_path, monkeypatch,
):
    """AC2: an enqueued valuation row finishes even if its assumption file vanished before restart."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, _, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    status_id = str(
        uuid5(NAMESPACE_URL, f"assumptions:{False}:{f'{identity_key}/{bucket.now.isoformat()}.json'!a}")
    )
    submitted = _submit_assumption(bucket, identity_key, _assumption_bytes(candidate, base_revision=3))

    real_dispatch = requests._dispatch
    monkeypatch.setattr(requests, "_dispatch", Mock(side_effect=KeyboardInterrupt("stop before dispatch")))
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])
    bucket.objects.pop(submitted)

    monkeypatch.setattr(requests, "_dispatch", real_dispatch)
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    finished = _queue_row(settings, status_id)
    assert finished["run_id"] and finished["finished_at"]
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    assert _history(bucket, status_id)[-1]["status"] == "done"


@pytest.mark.parametrize("local", [False, True])
def test_assumptions_only_not_stranded_by_older_company_request(
    assumptions_queue, tmp_path, monkeypatch, local,
):
    """AC2: an older company request in the first poll cannot strand an assumptions-only submission."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, inputs, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    marker = tmp_path / "wake" / "poll"
    monkeypatch.setenv("DEPOT_WAKE_DIR", str(marker.parent))
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    with closing(store.open_store(settings.db_path)) as db, db:
        store.upsert_company(
            db, store.Company("MSFT", "MSFT", None, "Synthetic company", "stock", "USD", "NMS", ("default",)),
        )
    monkeypatch.setattr(daily, "refresh_analysis_data", Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())

    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    company_id = _submit(
        bucket, kind="company", key="MSFT", at=bucket.now - timedelta(minutes=1),
        local=inputs if local else None,
    )
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    status_id = str(
        uuid5(NAMESPACE_URL, f"assumptions:{local}:{f'{identity_key}/{bucket.now.isoformat()}.json'!a}")
    )
    submitted = _submit_assumption(
        bucket, identity_key, _assumption_bytes(candidate, base_revision=3), local=inputs if local else None,
    )

    assert cli.main(["poll"]) == 0
    assert _history(bucket, company_id)[-1]["status"] == "done"
    assert _history(bucket, status_id)[-1]["status"] == "queued"
    assert marker.exists()
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    queued = _queue_row(settings, status_id)
    assert queued["run_id"] is None and queued["finished_at"] is None
    assert submitted.exists() if local else submitted in bucket.objects

    marker.unlink()
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    finished = _queue_row(settings, status_id)
    assert finished["run_id"] and finished["finished_at"]
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    assert [entry["status"] for entry in _history(bucket, status_id)] == ["queued", "queued", "running", "done"]
    assert not submitted.exists() if local else submitted not in bucket.objects
    assert not marker.exists()


@pytest.mark.parametrize(("paired", "local"), [(True, False), (False, False), (False, True)])
def test_assumptions_retry_after_final_status_failure_without_revaluation(
    assumptions_queue, tmp_path, monkeypatch, paired, local,
):
    """AC3: failed final status writes retry _finish only without extra revisions or valuations."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, inputs, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    if local:
        monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    request_id = str(uuid4()) if paired else None
    status_id = request_id or str(
        uuid5(NAMESPACE_URL, f"assumptions:{local}:{f'{identity_key}/{bucket.now.isoformat()}.json'!a}")
    )
    submitted = _submit_assumption(
        bucket, identity_key, _assumption_bytes(candidate, base_revision=3, request_id=request_id),
        local=inputs if local else None,
    )
    if paired:
        _submit(bucket, kind="valuation", at=bucket.now, request_id=request_id, local=inputs if local else None)

    valuation_spy = Mock(wraps=daily.refresh_valuation)
    monkeypatch.setattr(daily, "refresh_valuation", valuation_spy)

    bucket.fail_status = "done"
    assert cli.main(["poll"]) == 1
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    first_queue = _queue_row(settings, status_id)
    assert first_queue["run_id"] and first_queue["finished_at"]
    assert _history(bucket, status_id)[-1]["status"] == "running"
    assert valuation_spy.call_count == 1
    assert submitted.exists() if local else submitted in bucket.objects

    if not paired:
        # A second failure must still retain the assumptions-only input for another retry.
        assert cli.main(["poll"]) == 1
        assert valuation_spy.call_count == 1
        assert submitted.exists() if local else submitted in bucket.objects

    bucket.fail_status = None
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert valuation_spy.call_count == 1
    history = _history(bucket, status_id)
    assert [entry["status"] for entry in history] == ["queued", "running", "done"]
    assert history[-1]["run_id"] == first_queue["run_id"]
    assert not submitted.exists() if local else submitted not in bucket.objects
    if paired:
        assert not (inputs / "requests" / f"{request_id}.json").exists() if local else (
            f"inputs/requests/{request_id}.json" not in bucket.objects
        )

    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(status_id, 3, 4)])
    assert valuation_spy.call_count == 1
    assert [entry["status"] for entry in _history(bucket, status_id)] == ["queued", "running", "done"]


def test_assumptions_mismatched_replay_after_private_commit_rejects_conflict(
    assumptions_queue, monkeypatch,
):
    """AC4: reusing an uncommitted-to-queue request_id with a different payload rejects conflict."""
    bucket, _, _, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    request_id = str(uuid4())
    v4_a = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now, version="synthetic-v4a")
    v4_b = _assumption_candidate(
        owner, reports, doc, base_assumptions, bucket.now, version="synthetic-v4b", margin="0.45",
    )
    key = _submit_assumption(
        bucket, identity_key, _assumption_bytes(v4_a, base_revision=3, request_id=request_id),
    )

    real_submit = ScenarioRepository.submit

    def stop_after_commit(self, *args, **kwargs):
        real_submit(self, *args, **kwargs)
        raise KeyboardInterrupt("synthetic stop after private commit")

    monkeypatch.setattr(ScenarioRepository, "submit", stop_after_commit)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])

    monkeypatch.setattr(ScenarioRepository, "submit", real_submit)
    bucket.objects[key] = _assumption_bytes(v4_b, base_revision=3, request_id=request_id)
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(request_id, 3, 4)])
    assert _queue_row(settings, request_id) is None
    assert "data/manifest.json" not in bucket.objects
    rejected, = _history(bucket, request_id)
    assert rejected["status"] == "rejected"
    assert rejected["code"] == "conflict"
    assert key not in bucket.objects
    assert f"inputs/rejected/{request_id}.json" in bucket.objects


def test_assumptions_queued_and_completed_requests_reject_conflicting_reuse(
    assumptions_queue, tmp_path, monkeypatch,
):
    """AC4: conflicting reuse cannot replace queued, completed or same-path assumptions-only requests."""
    from uuid import NAMESPACE_URL, uuid5

    bucket, _, _, settings, repository, owners, reports, doc, base_assumptions = assumptions_queue
    owner, other_owner = owners
    instrument_id = owner.identity.listing.instrument.instrument_id
    other_id = other_owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    other_key = store_key(other_owner.fetch_key)

    queued_id = str(uuid4())
    v4_a = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now, version="synthetic-v4a")
    v4_b = _assumption_candidate(
        owner, reports, doc, base_assumptions, bucket.now, version="synthetic-v4b", margin="0.45",
    )
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(v4_a, base_revision=3, request_id=queued_id),
        stamp=bucket.now,
    )
    real_dispatch = requests._dispatch
    monkeypatch.setattr(requests, "_dispatch", Mock(side_effect=KeyboardInterrupt("stop before dispatch")))
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])

    # Submit a conflicting payload reusing the queued request_id before the next poll runs.
    monkeypatch.setattr(requests, "_dispatch", real_dispatch)
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(v4_b, base_revision=3, request_id=queued_id),
        stamp=bucket.now + timedelta(seconds=1),
    )
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(queued_id, 3, 4)])
    assert repository.get(owner.identity).scenarios[0].assumptions.safety_margin == Decimal("0.4")
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    assert _history(bucket, queued_id)[-1]["status"] == "done"
    invalid_conflicts = [
        entry for entry in bucket.statuses
        if entry["id"] != queued_id and entry["status"] == "rejected"
    ]
    assert len(invalid_conflicts) == 2
    assert all(entry["code"] == "invalid" for entry in invalid_conflicts)

    # Now reuse the completed request_id with conflicting payload, newer base_revision and other identity.
    v4_doc = repository.get(owner.identity)
    v5 = _assumption_candidate(
        owner, reports, v4_doc, base_assumptions, bucket.now + timedelta(minutes=1),
        version="synthetic-v5", margin="0.5",
    )
    other_doc = new_document(reports[other_owner], bucket.now + timedelta(minutes=1))
    before_statuses = len(bucket.statuses)
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(v4_b, base_revision=3, request_id=queued_id),
        stamp=bucket.now + timedelta(seconds=10),
    )
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(v5, base_revision=4, request_id=queued_id),
        stamp=bucket.now + timedelta(seconds=11),
    )
    _submit_assumption(
        bucket, other_key, _assumption_bytes(other_doc, base_revision=0, request_id=queued_id),
        stamp=bucket.now + timedelta(seconds=12),
    )
    assert cli.main(["poll"]) == 0
    assert json.loads(bucket.objects[f"data/status/{queued_id}.json"])["status"] == "done"
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(queued_id, 3, 4)])
    assert _private_state(settings, other_id) == ([], [])
    new_rejections = bucket.statuses[before_statuses:]
    assert len(new_rejections) == 3
    assert all(entry["id"] != queued_id and entry["status"] == "rejected" for entry in new_rejections)
    assert all(entry["code"] == "invalid" for entry in new_rejections)

    # Single conflicting submission against the completed request_id reports code="conflict".
    before_single = len(bucket.statuses)
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(v5, base_revision=4, request_id=queued_id),
        stamp=bucket.now + timedelta(seconds=20),
    )
    assert cli.main(["poll"]) == 0
    assert json.loads(bucket.objects[f"data/status/{queued_id}.json"])["status"] == "done"
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(queued_id, 3, 4)])
    single_rejection, = bucket.statuses[before_single:]
    assert single_rejection["id"] != queued_id
    assert (single_rejection["status"], single_rejection["code"]) == ("rejected", "conflict")

    # Same-path assumptions-only file without explicit id also preserves its completed status.
    same_stamp = bucket.now + timedelta(minutes=2)
    same_rel = f"{identity_key}/{same_stamp.isoformat()}.json"
    same_id = str(uuid5(NAMESPACE_URL, f"assumptions:{False}:{same_rel!a}"))
    v5_clean = _assumption_candidate(
        owner, reports, v4_doc, base_assumptions, same_stamp, version="synthetic-v5-clean", margin="0.5",
    )
    _submit_assumption(bucket, identity_key, _assumption_bytes(v5_clean, base_revision=4), stamp=same_stamp)
    assert cli.main(["poll"]) == 0
    assert json.loads(bucket.objects[f"data/status/{same_id}.json"])["status"] == "done"
    assert _private_state(settings, instrument_id)[0] == [1, 2, 3, 4, 5]

    v5_conflict = _assumption_candidate(
        owner, reports, v4_doc, base_assumptions, same_stamp, version="synthetic-v5-conflict", margin="0.55",
    )
    before_same = len(bucket.statuses)
    _submit_assumption(bucket, identity_key, _assumption_bytes(v5_conflict, base_revision=4), stamp=same_stamp)
    assert cli.main(["poll"]) == 0
    assert json.loads(bucket.objects[f"data/status/{same_id}.json"])["status"] == "done"
    assert _private_state(settings, instrument_id)[0] == [1, 2, 3, 4, 5]
    same_rejection, = bucket.statuses[before_same:]
    assert same_rejection["id"] != same_id
    assert (same_rejection["status"], same_rejection["code"]) == ("rejected", "conflict")

    # Malformed JSON at the same assumptions-only path must not overwrite the completed status.
    before_malformed = len(bucket.statuses)
    _submit_assumption(bucket, identity_key, b"{", stamp=same_stamp)
    assert cli.main(["poll"]) == 0
    assert json.loads(bucket.objects[f"data/status/{same_id}.json"])["status"] == "done"
    malformed_rejection, = bucket.statuses[before_malformed:]
    assert malformed_rejection["id"] != same_id
    assert (malformed_rejection["status"], malformed_rejection["code"]) == ("rejected", "invalid")


def test_assumptions_queued_valuation_survives_malformed_reuse(
    assumptions_queue, tmp_path, monkeypatch,
):
    """AC2/AC4: malformed assumption or paired request reusing a queued valuation id cannot strand it."""
    bucket, _, _, settings, _, owners, reports, doc, base_assumptions = assumptions_queue
    owner = owners[0]
    instrument_id = owner.identity.listing.instrument.instrument_id
    identity_key = store_key(owner.fetch_key)
    queued_id = str(uuid4())
    candidate = _assumption_candidate(owner, reports, doc, base_assumptions, bucket.now)
    _submit_assumption(
        bucket, identity_key, _assumption_bytes(candidate, base_revision=3, request_id=queued_id),
        stamp=bucket.now,
    )
    real_dispatch = requests._dispatch
    monkeypatch.setattr(requests, "_dispatch", Mock(side_effect=KeyboardInterrupt("stop before dispatch")))
    with pytest.raises(KeyboardInterrupt):
        cli.main(["poll"])

    # Drop a malformed assumption with the same explicit id and a malformed paired request file.
    monkeypatch.setattr(requests, "_dispatch", real_dispatch)
    _submit_assumption(
        bucket, identity_key,
        json.dumps({"id": queued_id, "version": 1, "document": {}, "base_revision": -1}).encode("utf-8"),
        stamp=bucket.now + timedelta(seconds=1),
    )
    bad_req = f"inputs/requests/{queued_id}.json"
    bucket.objects[bad_req] = b"{"
    assert cli.main(["poll"]) == 0
    assert _private_state(settings, instrument_id) == ([1, 2, 3, 4], [(queued_id, 3, 4)])
    assert _published_detail(bucket, tmp_path, instrument_id).revision == 4
    history = _history(bucket, queued_id)
    assert [entry["status"] for entry in history] == ["queued", "queued", "running", "done"]
    assert bad_req not in bucket.objects
    malformed_rejection, = [
        entry for entry in bucket.statuses
        if entry["id"] != queued_id and entry["status"] == "rejected"
    ]
    assert malformed_rejection["code"] == "invalid"

    # Also cover a queued valuation whose assumption file is already gone when a bad request arrives.
    orphan_id = str(uuid4())
    with closing(store.open_store(settings.db_path)) as db, db:
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at) VALUES (?, 'valuation', ?)",
            (orphan_id, bucket.now.isoformat()),
        )
    bad_orphan = f"inputs/requests/{orphan_id}.json"
    bucket.objects[bad_orphan] = b"{"
    assert cli.main(["poll"]) == 0
    assert [entry["status"] for entry in _history(bucket, orphan_id)] == ["queued", "running", "done"]
    assert bad_orphan not in bucket.objects


def test_full_request_stores_configured_performance_start(queue, settings, sources, monkeypatch):
    """AC6: a refresh request applies PORTFOLIO_PERFORMANCE_START like the nightly and single step."""
    start = date(2026, 6, 3)
    monkeypatch.setenv("PORTFOLIO_PERFORMANCE_START", start.isoformat())
    bucket, publisher, _ = queue
    yahoo = _stub_performance_yahoo(monkeypatch)
    _dispatch_mocks(monkeypatch, publisher)
    request_id = _submit(bucket)

    assert cli.main(["poll"]) == 0
    assert _history(bucket, request_id)[-1]["status"] == "done"
    with closing(store.open_store(settings.db_path)) as db:
        perf = store.get_result(db, "depot", "", "performance", DepotPerformance)
    assert perf is not None
    assert perf.payload.start == start

    sources[0]()
    step_run = daily.run_daily(
        load_settings(), step="depot-performance", clock=lambda: NOW,
        ticker_factory=yahoo.ticker, sleep=lambda _: None,
    )
    assert step_run.status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        step_perf = store.get_result(db, "depot", "", "performance", DepotPerformance)
    assert step_perf.payload.start == start
    assert step_perf.payload == perf.payload
