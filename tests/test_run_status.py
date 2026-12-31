"""The web app says that the last backend run failed, also when nothing was published (#289)."""

import json
from contextlib import closing
from dataclasses import replace
from datetime import UTC, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from js_runtime import run_js
from test_backend_live import (
    AFTERNOON,
    DAILY,
    MORNING,
    _publish_daily,
    _seed_depot,
    _seed_markets,
)
from test_backend_r2 import FakeS3

from portfolio_dashboard.backend import daily, export, live, store
from portfolio_dashboard.backend.r2 import Publisher
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.treemap import Performance
from portfolio_dashboard.web.server import STATIC_DIR, create_app

PUBLISH_FAILED = "Snapshot-Veröffentlichung oder Sicherung fehlgeschlagen."
NEXT_DAY = DAILY + timedelta(days=1)


@pytest.fixture
def backend(tmp_path, monkeypatch):
    """Publish one synthetic daily state to a fake R2 and the mirror the web app reads."""
    path = tmp_path / "master.sqlite"
    with closing(store.open_store(path)) as db, db:
        _seed_depot(db)
        _seed_markets(db)
        store.upsert_snapshot(db, store.Snapshot(DAILY.date(), "depot", {}, DAILY))
        store.upsert_run(db, store.Run("daily", "daily", DAILY, DAILY, "ok", "synthetic"))
    publisher = Publisher(FakeS3(), "synthetic", tmp_path / "mirror")
    monkeypatch.setenv("DEPOT_SNAPSHOT_DIR", str(publisher.mirror))
    _publish_daily(path, publisher)
    return path, publisher


def _daily_run(path, publisher, at):
    """Publish as the nightly run does; the steps themselves are not under test."""
    with closing(store.open_store(path)) as db:
        run = daily.new_run("daily", at)
        return daily.run_steps(
            db, path, run, (), settings_loader=lambda: None, clock=lambda: at,
            publish=lambda conn, db_path, _day: publisher.publish_snapshot(conn, db_path),
        )


def _break_publication(monkeypatch, publisher, key="data/manifest.json"):
    """Let the fake R2 fail instead of replacing the manifest."""
    put = publisher.client.put_object

    def fail(**kwargs):
        """Raise a transport error that names private details."""
        if kwargs["Key"] == key:
            raise OSError("synthetic secret /private/path")
        return put(**kwargs)

    monkeypatch.setattr(publisher.client, "put_object", fail)
    return lambda: monkeypatch.setattr(publisher.client, "put_object", put)


def _web(publisher, at):
    """Return the status and the Depot as the web app serves them from the mirror."""
    client = TestClient(create_app(SnapshotSource.from_dir(publisher.mirror), clock=lambda: at))
    return client.get("/api/status").json(), client.get("/api/depot").json()


def test_failed_daily_publication_is_shown_until_the_next_successful_run(backend, monkeypatch):
    """AC1, AC2 and AC4: the notice names the run; stand and values stay, then the notice goes."""
    path, publisher = backend
    at = NEXT_DAY - timedelta(hours=1)
    good_status, good_depot = _web(publisher, at)
    assert (good_status["stale"], good_status["reason"]) == (False, None)
    with closing(store.open_store(path)) as db, db:
        bundle = store.get_result(db, "depot", "", "bundle", DashboardBundle).payload
        bundle = replace(bundle, course_performances={"Heute": (Performance(Decimal(7)), Performance(Decimal(2)))})
        store.upsert_result(db, store.Result("depot", "", "bundle", DAILY.date(), bundle))
    restore = _break_publication(monkeypatch, publisher)

    result = _daily_run(path, publisher, at)

    assert (result.status, result.error) == ("failed", PUBLISH_FAILED)
    status, depot = _web(publisher, at)
    assert status["stale"] is True
    assert status["reason"] == f"Letzter Tageslauf fehlgeschlagen ({PUBLISH_FAILED})"
    assert status["reason"] in status["message"]
    assert (status["generated_at"], status["live_at"]) == (good_status["generated_at"], None)
    assert status["last_run"] == {
        "kind": "daily", "status": "failed",
        "started_at": at.astimezone(UTC).isoformat(), "finished_at": at.astimezone(UTC).isoformat(),
    }
    assert depot == good_depot
    text = (publisher.mirror / "run-daily.json").read_text()
    assert "secret" not in text and "private" not in text
    assert set(json.loads(text)) == {"kind", "status", "started_at", "finished_at", "reason"}
    # A successful step run publishes nothing, so the stand is still the one of before the failure.
    with closing(store.open_store(path)) as db:
        step = daily.run_steps(
            db, path, daily.new_run("daily", at), (), settings_loader=lambda: None, clock=lambda: at,
        )
    assert step.status == "ok"
    assert _web(publisher, at) == (status, depot)

    restore()
    later = at + timedelta(minutes=5)
    assert _daily_run(path, publisher, later).status == "ok"
    status, depot = _web(publisher, later)
    assert (status["stale"], status["reason"]) == (False, None)
    assert depot != good_depot


def test_failed_live_run_is_shown_and_a_successful_one_removes_it(backend, monkeypatch):
    """AC1 and AC2 for the live run, whose record never reaches the daily core."""
    path, publisher = backend
    restore = _break_publication(monkeypatch, publisher, "data/live/manifest.json")

    def live_run(at):
        """Run one live cycle without any quote."""
        return live.run_live(path, clock=lambda: at, fetch=lambda _symbols: {}, publish=publisher.publish_live)

    assert live_run(MORNING).status == "failed"
    status, _ = _web(publisher, MORNING)
    assert status["reason"] == "Letzter Live-Lauf fehlgeschlagen (Live-Lauf oder Veröffentlichung fehlgeschlagen.)"
    assert status["live_at"] is None

    restore()
    assert live_run(MORNING + timedelta(minutes=15)).status == "partial"
    status, _ = _web(publisher, AFTERNOON)
    assert "fehlgeschlagen" not in status["message"]
    assert status["last_run"]["kind"] == "live"


def test_successful_live_run_keeps_the_notice_of_a_failed_daily_run(backend, monkeypatch):
    """A failed daily run stays visible like a published one: only a newer daily run removes it."""
    path, publisher = backend
    with closing(store.open_store(path)) as db:
        run = daily.new_run("daily", MORNING - timedelta(hours=1))

        def broken():
            """Fail before anything is read or published."""
            raise ValueError("synthetic secret")

        daily.run_steps(db, path, run, (), settings_loader=broken, clock=lambda: MORNING - timedelta(hours=1))
    assert live.run_live(
        path, clock=lambda: MORNING, fetch=lambda _symbols: {}, publish=publisher.publish_live,
    ).status == "partial"

    status, _ = _web(publisher, MORNING)

    assert status["reason"] == "Letzter Tageslauf fehlgeschlagen (Backend-Konfiguration konnte nicht geladen werden.)"
    assert status["last_run"]["kind"] == "live"


def _status_file(**changes):
    """Return a valid status of a failed daily run after the published one, with ``changes``."""
    return json.dumps({
        "kind": "daily", "status": "failed", "started_at": NEXT_DAY.isoformat(),
        "finished_at": NEXT_DAY.isoformat(), "reason": "Synthetischer Grund.",
    } | changes).encode()


@pytest.mark.parametrize("data", [
    None,
    b"",
    b"\xff",
    b"[1]",
    b"null",
    b'{"kind": "daily"}',
    b"[" * 100_000,
    _status_file(kind="live"),
    _status_file(status="running"),
    _status_file(started_at=None),
    _status_file(finished_at="2026-12-15T23:15:00"),
    _status_file(started_at="0001-01-01T00:00:00+14:00"),
    _status_file(finished_at="9999-12-31T23:59:59-14:00"),
    _status_file(reason=1),
    _status_file(started_at=DAILY.isoformat(), finished_at=DAILY.isoformat()),
    _status_file(
        started_at=(DAILY - timedelta(days=1)).isoformat(), finished_at=(DAILY - timedelta(days=1)).isoformat(),
    ),
], ids=[
    "missing", "empty", "not-utf8", "list", "null", "incomplete", "nested", "other-kind", "running",
    "no-start", "naive-end", "start-before-utc-range", "end-after-utc-range", "number-reason", "same-time",
    "older",
])
def test_missing_broken_or_older_status_file_changes_nothing(backend, data):
    """AC3: only a complete status newer than every published run counts."""
    _, publisher = backend
    before = _web(publisher, NEXT_DAY)
    if data is not None:
        (publisher.mirror / "run-daily.json").write_bytes(data)

    assert _web(publisher, NEXT_DAY) == before


def test_symlinked_status_file_is_ignored(backend, tmp_path):
    """The reader follows no link out of the mirror."""
    _, publisher = backend
    outside = tmp_path / "outside.json"
    outside.write_bytes(_status_file())
    before = _web(publisher, NEXT_DAY)
    (publisher.mirror / "run-daily.json").symlink_to(outside)

    assert _web(publisher, NEXT_DAY) == before


def test_newer_valid_status_file_is_shown(backend):
    """The counterpart of the broken files: the same content without a defect is used."""
    _, publisher = backend
    (publisher.mirror / "run-daily.json").write_bytes(_status_file())

    status, _ = _web(publisher, NEXT_DAY)

    assert status["reason"] == "Letzter Tageslauf fehlgeschlagen (Synthetischer Grund.)"


@pytest.mark.parametrize("publication_fails", [False, True])
def test_failing_status_write_does_not_change_the_run(backend, monkeypatch, caplog, publication_fails):
    """AC4: the run keeps its result; the log names no path or exception."""
    path, publisher = backend
    (publisher.mirror / "run-daily.json").mkdir()
    (publisher.mirror / "run-live.json").mkdir()
    if publication_fails:
        _break_publication(monkeypatch, publisher)
        _break_publication(monkeypatch, publisher, "data/live/manifest.json")

    result = _daily_run(path, publisher, NEXT_DAY)
    live_result = live.run_live(
        path, clock=lambda: MORNING + timedelta(days=1), fetch=lambda _symbols: {}, publish=publisher.publish_live,
    )

    assert result.status == ("failed" if publication_fails else "ok")
    assert live_result.status == ("failed" if publication_fails else "partial")
    with closing(store.open_store(path)) as db:
        assert store.get_run(db, result.id) == result
        assert store.get_run(db, live_result.id) == live_result
    assert caplog.messages.count("Laufstatus konnte nicht geschrieben werden.") == 2
    assert str(publisher.mirror) not in caplog.text
    assert not list(publisher.mirror.glob(".run-*"))


def test_no_status_file_without_a_mirror(backend, monkeypatch, tmp_path):
    """Without ``DEPOT_SNAPSHOT_DIR`` nothing is written, in particular not into the working directory."""
    path, publisher = backend
    monkeypatch.delenv("DEPOT_SNAPSHOT_DIR")
    monkeypatch.chdir(tmp_path)

    assert _daily_run(path, publisher, NEXT_DAY).status == "ok"
    assert not list(tmp_path.rglob("run-*.json"))


def test_status_line_shows_the_failed_run_in_the_browser(backend):
    """The status bar renders the server answer for a failed run as a warning."""
    _, publisher = backend
    export.write_run_status(store.Run("x", "daily", NEXT_DAY, NEXT_DAY, "failed", "synthetic", "Synthetischer Grund."))
    status, _ = _web(publisher, NEXT_DAY)

    shown = run_js(f"""
        const {{ showStatus }} = await import({json.dumps((STATIC_DIR / "js" / "status.js").as_uri())});
        globalThis.fetch = async () => ({{
          ok: true, status: 200, headers: new Map(), text: async () => {json.dumps(json.dumps(status))},
        }});
        const node = {{ className: "", textContent: "" }};
        await showStatus(node);
        console.log(JSON.stringify([node.textContent, node.className]));
        """)

    assert shown == [status["message"], "stale"]
    assert "Letzter Tageslauf fehlgeschlagen (Synthetischer Grund.)" in shown[0]
