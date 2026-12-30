"""Tests for backend runtime, failure rate and request queue wait metrics (#471)."""

import json
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import daily, live, metrics, requests, store
from portfolio_dashboard.backend.lock import backend_lock

BASE = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
SINCE = datetime(2026, 12, 30, 11, 0, 0, tzinfo=UTC)
UNTIL = datetime(2026, 12, 30, 13, 0, 0, tzinfo=UTC)


def _make_store(tmp_path: Path) -> Path:
    """Create and initialize a temporary master database."""
    path = tmp_path / "master.sqlite"
    store.open_store(path).close()
    return path


def _insert_run(
    db: sqlite3.Connection,
    run_id: str,
    kind: str,
    started_at: str,
    finished_at: str | None,
    status: str,
    *,
    code_version: str = "1.0.0",
    error: str | None = None,
) -> None:
    """Insert a raw runs row directly to cover valid and malformed timestamps."""
    db.execute(
        "INSERT INTO runs (id, kind, started_at, finished_at, status, code_version, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, kind, started_at, finished_at, status, code_version, error),
    )


def _insert_request(
    db: sqlite3.Connection,
    request_id: str,
    kind: str,
    queued_at: str,
    *,
    requested_at: str | None = None,
    run_id: str | None = None,
    finished_at: str | None = None,
) -> None:
    """Insert a raw request_queue row directly."""
    db.execute(
        "INSERT INTO request_queue (id, kind, queued_at, requested_at, run_id, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (request_id, kind, queued_at, requested_at, run_id, finished_at),
    )


def test_ac1_run_summary_mean_failure_rate_and_running_exclusion(tmp_path):
    """AC1: 2s/4s/6s ok/partial/failed report mean 4s, 1/3 failures, running excluded."""
    path = _make_store(tmp_path)
    with closing(store.open_store(path)) as db, db:
        _insert_run(
            db, "r-ok", "daily",
            BASE.isoformat(), (BASE + timedelta(seconds=2)).isoformat(), "ok",
        )
        _insert_run(
            db, "r-partial", "daily",
            (BASE + timedelta(minutes=1)).isoformat(),
            (BASE + timedelta(minutes=1, seconds=4)).isoformat(),
            "partial",
        )
        _insert_run(
            db, "r-failed", "daily",
            (BASE + timedelta(minutes=2)).isoformat(),
            (BASE + timedelta(minutes=2, seconds=6)).isoformat(),
            "failed",
        )
        _insert_run(
            db, "r-running", "daily",
            (BASE + timedelta(minutes=3)).isoformat(), None, "running",
        )
        # Outside window (exactly at exclusive until bound) must not enter counts.
        _insert_run(
            db, "r-outside", "daily",
            UNTIL.isoformat(), (UNTIL + timedelta(seconds=100)).isoformat(), "failed",
        )

    summary = metrics.read_summary_from_path(path, SINCE, UNTIL)
    assert summary["empty"] is False
    row = summary["runs"]["by_kind"]["daily"]
    assert row == {
        "completed_count": 3,
        "ok_count": 1,
        "partial_count": 1,
        "failed_count": 1,
        "running_count": 1,
        "other_status_count": 0,
        "failure_rate": pytest.approx(1 / 3, abs=1e-6),
        "failure_ratio": "1/3",
        "duration_count": 3,
        "invalid_duration_count": 0,
        "mean_runtime_s": 4.0,
        "max_runtime_s": 6.0,
    }
    text = metrics.format_summary(summary)
    assert "Ausfälle=1/3" in text
    assert "partial=1" in text
    assert "running=1" in text
    assert "Ø-Laufzeit=4 s" in text


def test_ac1_empty_window_and_invalid_run_durations(tmp_path):
    """AC1: empty windows are explicit and invalid/inverted durations never become 0."""
    path = _make_store(tmp_path)
    empty = metrics.read_summary_from_path(path, SINCE, UNTIL)
    assert empty["empty"] is True
    assert empty["runs"]["empty"] is True
    assert empty["requests"]["empty"] is True
    assert "Keine Läufe oder Aufträge im gewählten Zeitraum." in metrics.format_summary(empty)

    with closing(store.open_store(path)) as db, db:
        _insert_run(
            db, "r-bad-end", "daily",
            BASE.isoformat(), "not-a-timestamp", "failed",
        )
        _insert_run(
            db, "r-inverted", "daily",
            (BASE + timedelta(minutes=1)).isoformat(),
            BASE.isoformat(), "ok",
        )
        _insert_run(
            db, "r-naive-end", "daily",
            (BASE + timedelta(minutes=2)).isoformat(),
            "2026-12-30T12:03:00", "ok",
        )
    summary = metrics.read_summary_from_path(path, SINCE, UNTIL)
    row = summary["runs"]["by_kind"]["daily"]
    assert row["completed_count"] == 3
    assert row["duration_count"] == 0
    assert row["invalid_duration_count"] == 3
    assert row["mean_runtime_s"] is None
    assert row["max_runtime_s"] is None


def test_ac2_request_total_and_post_admission_waits_and_invalid_timestamps(tmp_path):
    """AC2: 12:00:00 -> 12:00:20 -> 12:00:30 gives 30s total / 10s post-admission; bad times excluded."""
    path = _make_store(tmp_path)
    with closing(store.open_store(path)) as db, db:
        _insert_run(
            db, "run-1", "request",
            (BASE + timedelta(seconds=30)).isoformat(),
            (BASE + timedelta(seconds=35)).isoformat(), "ok",
        )
        _insert_request(
            db, "req-valid", "full",
            queued_at=(BASE + timedelta(seconds=20)).isoformat(),
            requested_at=BASE.isoformat(),
            run_id="run-1",
            finished_at=(BASE + timedelta(seconds=35)).isoformat(),
        )
        _insert_request(
            db, "req-missing-sub", "full",
            queued_at=(BASE + timedelta(seconds=20)).isoformat(),
            requested_at=None,
            run_id="run-1",
            finished_at=(BASE + timedelta(seconds=35)).isoformat(),
        )
        _insert_request(
            db, "req-naive-sub", "full",
            queued_at="2026-12-30T12:00:20",  # naive queued_at -> invalid post-admission
            requested_at="2026-12-30T12:00:00",  # naive requested_at -> invalid total
            run_id="run-1",
            finished_at=(BASE + timedelta(seconds=35)).isoformat(),
        )
        _insert_request(
            db, "req-future-sub", "full",
            queued_at=(BASE + timedelta(seconds=40)).isoformat(),  # after start -> invalid
            requested_at=(BASE + timedelta(seconds=50)).isoformat(),  # after start -> invalid
            run_id="run-1",
            finished_at=(BASE + timedelta(seconds=55)).isoformat(),
        )

    summary = metrics.read_summary_from_path(path, SINCE, UNTIL)
    row = summary["requests"]["by_kind"]["full"]
    assert row["started_count"] == 4
    assert row["total_wait_count"] == 1
    assert row["missing_submission_wait_count"] == 1
    assert row["invalid_total_wait_count"] == 2
    assert row["mean_total_wait_s"] == 30.0
    assert row["max_total_wait_s"] == 30.0
    assert row["post_admission_wait_count"] == 2
    assert row["invalid_post_admission_wait_count"] == 2
    assert row["mean_post_admission_wait_s"] == 10.0
    assert row["max_post_admission_wait_s"] == 10.0


def test_ac3_merged_requests_rate_limited_and_pre_v6_read_only(tmp_path):
    """AC3: two merged requests count as two waits and one run; rate-limited excluded from starts."""
    path = _make_store(tmp_path)
    with closing(store.open_store(path)) as db, db:
        _insert_run(
            db, "run-merged", "request",
            (BASE + timedelta(seconds=30)).isoformat(),
            (BASE + timedelta(seconds=36)).isoformat(), "ok",
        )
        _insert_request(
            db, "req-a", "company",
            queued_at=(BASE + timedelta(seconds=20)).isoformat(),
            requested_at=BASE.isoformat(),
            run_id="run-merged",
            finished_at=(BASE + timedelta(seconds=36)).isoformat(),
        )
        _insert_request(
            db, "req-b", "company",
            queued_at=(BASE + timedelta(seconds=25)).isoformat(),
            requested_at=(BASE + timedelta(seconds=10)).isoformat(),
            run_id="run-merged",
            finished_at=(BASE + timedelta(seconds=36)).isoformat(),
        )
        _insert_request(
            db, "req-limited", "full",
            queued_at=(BASE + timedelta(seconds=5)).isoformat(),
            requested_at=BASE.isoformat(),
            run_id=None,
            finished_at=(BASE + timedelta(seconds=15)).isoformat(),
        )

    summary = metrics.read_summary_from_path(path, SINCE, UNTIL)
    assert summary["runs"]["by_kind"]["request"]["completed_count"] == 1
    company = summary["requests"]["by_kind"]["company"]
    assert company["started_count"] == 2
    assert company["total_wait_count"] == 2
    assert company["mean_total_wait_s"] == 25.0  # (30 + 20) / 2
    assert company["mean_post_admission_wait_s"] == 7.5  # (10 + 5) / 2
    full = summary["requests"]["by_kind"]["full"]
    assert full["started_count"] == 0
    assert full["rate_limited_count"] == 1
    assert full["mean_total_wait_s"] is None

    # Pre-v6 database without request_queue.requested_at remains readable.
    legacy = tmp_path / "legacy.sqlite"
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, started_at TEXT NOT NULL, "
            "finished_at TEXT, status TEXT NOT NULL, code_version TEXT NOT NULL, error TEXT)"
        )
        db.execute(
            "CREATE TABLE request_queue (id TEXT PRIMARY KEY, kind TEXT NOT NULL, "
            "queued_at TEXT NOT NULL, run_id TEXT, finished_at TEXT)"
        )
        db.execute(
            "INSERT INTO runs VALUES ('r1', 'request', ?, ?, 'ok', '1.0', NULL)",
            ((BASE + timedelta(seconds=30)).isoformat(), (BASE + timedelta(seconds=34)).isoformat()),
        )
        db.execute(
            "INSERT INTO request_queue VALUES ('q1', 'valuation', ?, 'r1', ?)",
            ((BASE + timedelta(seconds=20)).isoformat(), (BASE + timedelta(seconds=34)).isoformat()),
        )
    legacy_summary = metrics.read_summary_from_path(legacy, SINCE, UNTIL)
    val = legacy_summary["requests"]["by_kind"]["valuation"]
    assert val["started_count"] == 1
    assert val["total_wait_count"] == 0
    assert val["missing_submission_wait_count"] == 1
    assert val["mean_total_wait_s"] is None
    assert val["mean_post_admission_wait_s"] == 10.0


def test_v5_to_v6_migration_preserves_existing_request_queue_rows(tmp_path):
    """Opening a v5 master database adds nullable requested_at without losing rows."""
    path = tmp_path / "v5.sqlite"
    store.open_store(path).close()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE request_queue")
        db.execute(
            "CREATE TABLE request_queue (id TEXT PRIMARY KEY NOT NULL, kind TEXT NOT NULL, "
            "queued_at TEXT NOT NULL, run_id TEXT REFERENCES runs(id), finished_at TEXT)"
        )
        db.execute(
            "INSERT INTO request_queue (id, kind, queued_at) VALUES ('old-id', 'valuation', ?)",
            (BASE.isoformat(),),
        )
        db.execute("PRAGMA user_version=5")
    with closing(store.open_store(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        row = db.execute("SELECT id, kind, queued_at, requested_at FROM request_queue").fetchone()
        assert tuple(row) == ("old-id", "valuation", BASE.isoformat(), None)


def test_ac3_live_lock_skip_emits_distinct_metric_event(tmp_path, monkeypatch, caplog):
    """AC3: skipped live cycle logs live_skipped separately from failed runs."""
    path = _make_store(tmp_path)
    now = 0.0

    def fake_monotonic():
        """Return synthetic monotonic time."""
        return now

    def fake_sleep(seconds):
        """Advance synthetic monotonic time."""
        nonlocal now
        now += seconds

    monkeypatch.setattr("portfolio_dashboard.backend.lock.monotonic", fake_monotonic)
    monkeypatch.setattr("portfolio_dashboard.backend.lock.sleep", fake_sleep)
    with backend_lock(path), caplog.at_level(logging.INFO, logger=metrics.__name__):
        assert live.run_live(path, clock=lambda: BASE, publish=Mock()) is None
    assert [r.getMessage() for r in caplog.records if r.name == metrics.__name__] == [
        "backend_metric event=live_skipped kind=live reason=lock_busy wait_s=120.000 count=1",
    ]
    with closing(store.open_store(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE kind='live'").fetchone()[0] == 0


def test_instrumentation_daily_and_dispatch_events(tmp_path, monkeypatch, caplog):
    """Instrumentation emits stable run_finished, merged request_started and rate_limited events."""
    path = _make_store(tmp_path)
    ticks = iter([BASE, BASE + timedelta(seconds=2), BASE + timedelta(seconds=5), BASE + timedelta(seconds=8)])

    def tick():
        """Return deterministic sequential UTC timestamps."""
        return next(ticks)

    with closing(store.open_store(path)) as db:
        run_ok = daily.new_run("daily", tick())
        with db:
            store.upsert_run(db, run_ok)
        with caplog.at_level(logging.INFO, logger=metrics.__name__):
            result_ok = daily.run_steps(
                db, path, run_ok, (), settings_loader=Mock(), clock=tick,
            )
            assert result_ok.status == "ok"

            run_fail = daily.new_run("daily", tick())
            with db:
                store.upsert_run(db, run_fail)
            result_fail = daily.run_steps(
                db, path, run_fail, ("depot-watchlist",),
                settings_loader=Mock(side_effect=RuntimeError("SECRET-ERR-TOKEN")),
                clock=tick,
            )
            assert result_fail.status == "failed"

    messages = [r.getMessage() for r in caplog.records]
    assert messages == [
        "backend_metric event=run_finished kind=daily status=ok duration_s=2.000 count=1",
        "backend_metric event=run_finished kind=daily status=failed duration_s=3.000 count=1",
    ]
    assert "SECRET-ERR-TOKEN" not in "\n".join(messages)

    # Dispatch merges two company requests into one run (two waits, one run).
    class _FakeFiles:
        def __init__(self, db_path: Path):
            self.db_path = db_path
            self.publisher = Mock()

        def status(self, *_args, **_kwargs):
            """Discard status updates in this unit test."""

        def remove(self, *_args, **_kwargs):
            """Discard entry removals in this unit test."""

    t_sub_a = BASE
    t_sub_b = BASE + timedelta(seconds=10)
    t_adm_a = BASE + timedelta(seconds=20)
    t_adm_b = BASE + timedelta(seconds=25)
    t_start = BASE + timedelta(seconds=30)
    t_end = BASE + timedelta(seconds=36)
    dispatch_ticks = iter([t_start, t_end, t_end])
    monkeypatch.setattr(requests, "load_settings", Mock())
    monkeypatch.setattr(
        requests,
        "run_steps",
        lambda db, _path, run, *_a, **_kw: _finish_fake_run(db, run, t_end),
    )

    caplog.clear()
    with closing(store.open_store(path)) as db:
        with db:
            _insert_request(db, "req-1", "company", t_adm_a.isoformat(), requested_at=t_sub_a.isoformat())
            _insert_request(db, "req-2", "company", t_adm_b.isoformat(), requested_at=t_sub_b.isoformat())
        pending = {
            "req-1": (requests._Request("company", "SYNTH_KEY", t_sub_a), [], t_adm_a.isoformat()),
            "req-2": (requests._Request("company", "SYNTH_KEY", t_sub_b), [], t_adm_b.isoformat()),
        }
        with caplog.at_level(logging.INFO, logger=metrics.__name__):
            assert requests._dispatch(db, _FakeFiles(path), pending, lambda: next(dispatch_ticks)) is False

    assert [r.getMessage() for r in caplog.records] == [
        "backend_metric event=request_started kind=company total_wait_s=30.000 post_admission_wait_s=10.000 count=1",
        "backend_metric event=request_started kind=company total_wait_s=20.000 post_admission_wait_s=5.000 count=1",
        "backend_metric event=run_finished kind=request status=ok duration_s=6.000 count=1",
    ]
    assert "SYNTH_KEY" not in caplog.text

    # Rate-limited full request emits request_rate_limited without request_started.
    caplog.clear()
    monkeypatch.setattr(requests, "_full_limit_reached", lambda _db, _started: True)
    with closing(store.open_store(path)) as db:
        with db:
            _insert_request(db, "req-lim", "full", t_adm_a.isoformat(), requested_at=t_sub_a.isoformat())
        pending = {
            "req-lim": (requests._Request("full", None, t_sub_a), [], t_adm_a.isoformat()),
        }
        with caplog.at_level(logging.INFO, logger=metrics.__name__):
            assert requests._dispatch(db, _FakeFiles(path), pending, lambda: t_start) is False
    assert [r.getMessage() for r in caplog.records] == [
        "backend_metric event=request_rate_limited kind=full count=1",
    ]


def test_recovered_valuation_without_submission_time_logs_missing(tmp_path, monkeypatch, caplog):
    """Recovered valuation rows with NULL requested_at never treat queued_at as submission time."""
    path = _make_store(tmp_path)
    t_adm = BASE + timedelta(seconds=20)
    t_start = BASE + timedelta(seconds=30)
    t_end = BASE + timedelta(seconds=34)

    class _FakeFiles:
        def __init__(self, db_path: Path):
            self.db_path = db_path
            self.publisher = Mock()

        def entries(self):
            """Return no live inbox entries to force DB recovery."""
            return iter(())

        def status(self, *_args, **_kwargs):
            """Discard status updates in this unit test."""

        def remove(self, *_args, **_kwargs):
            """Discard entry removals in this unit test."""

    monkeypatch.setattr(requests, "load_settings", Mock())
    monkeypatch.setattr(
        requests,
        "run_steps",
        lambda db, _path, run, *_a, **_kw: _finish_fake_run(db, run, t_end),
    )
    ticks = iter([t_start, t_end, t_end])
    with closing(store.open_store(path)) as db:
        with db:
            _insert_request(db, "req-rec", "valuation", t_adm.isoformat(), requested_at=None)
        pending = requests._scan(db, _FakeFiles(path), t_adm)
        assert "req-rec" in pending
        assert pending["req-rec"][0].metric_requested_at is None
        with caplog.at_level(logging.INFO, logger=metrics.__name__):
            assert requests._dispatch(db, _FakeFiles(path), pending, lambda: next(ticks)) is False

    assert [r.getMessage() for r in caplog.records] == [
        "backend_metric event=request_started kind=valuation total_wait=missing "
        "post_admission_wait_s=10.000 count=1",
        "backend_metric event=run_finished kind=request status=ok duration_s=4.000 count=1",
    ]

    # A recovered row with a non-empty invalid requested_at logs invalid, not missing.
    caplog.clear()
    ticks_invalid = iter([t_start, t_end, t_end])
    with closing(store.open_store(path)) as db:
        with db:
            db.execute("UPDATE request_queue SET run_id = NULL, finished_at = NULL WHERE id = 'req-rec'")
            db.execute("UPDATE request_queue SET requested_at = '2026-12-30T12:00:00' WHERE id = 'req-rec'")
        pending = requests._scan(db, _FakeFiles(path), t_adm)
        assert pending["req-rec"][0].metric_requested_at == "2026-12-30T12:00:00"
        with caplog.at_level(logging.INFO, logger=metrics.__name__):
            assert requests._dispatch(db, _FakeFiles(path), pending, lambda: next(ticks_invalid)) is False

    assert [r.getMessage() for r in caplog.records] == [
        "backend_metric event=request_started kind=valuation total_wait=invalid "
        "post_admission_wait_s=10.000 count=1",
        "backend_metric event=run_finished kind=request status=ok duration_s=4.000 count=1",
    ]


def _finish_fake_run(db: sqlite3.Connection, run: store.Run, finished_at: datetime) -> store.Run:
    """Complete a fake dispatched run and emit its completion metric."""
    done = store.Run(run.id, run.kind, run.started_at, finished_at, "ok", run.code_version)
    with db:
        store.upsert_run(db, done)
    metrics.record_run(done)
    return done


def test_ac4_privacy_redacts_identifiers_and_cli_works(tmp_path, monkeypatch, capsys, caplog):
    """AC4: synthetic identifying text never appears in JSON, text or log metric output."""
    path = _make_store(tmp_path)
    sentinels = [
        "SYNTH-RUN-ID-SECRET",
        "SYNTH-REQ-ID-SECRET",
        "SYNTH-ERROR-TEXT-SECRET",
        "SYNTH-VERSION-SECRET",
        "SYNTH-COMPANY-ISIN-DE0000000001",
    ]
    with closing(store.open_store(path)) as db, db:
        _insert_run(
            db,
            sentinels[0],
            sentinels[4],
            BASE.isoformat(),
            (BASE + timedelta(seconds=5)).isoformat(),
            "failed",
            code_version=sentinels[3],
            error=sentinels[2],
        )
        _insert_request(
            db,
            sentinels[1],
            sentinels[4],
            (BASE + timedelta(seconds=1)).isoformat(),
            requested_at=BASE.isoformat(),
            run_id=sentinels[0],
            finished_at=(BASE + timedelta(seconds=5)).isoformat(),
        )

    fake_run = store.Run(
        sentinels[0], sentinels[4], BASE, BASE + timedelta(seconds=5), "failed", sentinels[3], sentinels[2],
    )
    with caplog.at_level(logging.INFO, logger=metrics.__name__):
        metrics.record_run(fake_run)
        metrics.record_live_skipped(wait_seconds=120, reason=sentinels[2])
        metrics.record_request_started(
            kind=sentinels[4], requested_at=None, queued_at=BASE, started_at=BASE + timedelta(seconds=5),
        )
        metrics.record_request_rate_limited(kind=sentinels[4], count=1)

    monkeypatch.setenv("DEPOT_DB_PATH", str(path))
    assert cli.main([
        "metrics", "--since", SINCE.isoformat(), "--until", UNTIL.isoformat(), "--json",
    ]) == 0
    json_out = capsys.readouterr().out
    parsed = json.loads(json_out)
    assert "other" in parsed["runs"]["by_kind"]
    assert "other" in parsed["requests"]["by_kind"]

    assert cli.main(["metrics", "--since", SINCE.isoformat(), "--until", UNTIL.isoformat()]) == 0
    text_out = capsys.readouterr().out

    combined = "\n".join((json_out, text_out, caplog.text))
    for secret in sentinels:
        assert secret not in combined

    # Invalid windows fail cleanly with exit code 1.
    assert cli.main(["metrics", "--since", "2026-12-30T11:00:00", "--until", UNTIL.isoformat()]) == 1
    assert cli.main(["metrics", "--since", UNTIL.isoformat(), "--until", SINCE.isoformat()]) == 1
