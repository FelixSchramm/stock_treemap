"""Tests for Telegram alerting, daily deduplication and stale-data checks."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests as http_requests
from test_backend_r2 import FakeS3

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import alerts, daily, live, markets, store
from portfolio_dashboard.backend import requests as backend_requests
from portfolio_dashboard.backend.r2 import Publisher
from portfolio_dashboard.market_overview import MarketQuote, MarketSymbol

BERLIN = ZoneInfo("Europe/Berlin")
ENV = {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "12345"}


@pytest.fixture
def db(tmp_path: Path):
    """Yield an open temporary master database."""
    with closing(store.open_store(tmp_path / "master.sqlite")) as conn:
        yield conn


def _fake_response(*, ok: bool = True, body: dict | None = None) -> Mock:
    """Return a minimal fake requests response."""
    response = Mock()
    response.ok = ok
    response.json.return_value = {"ok": True} if body is None else body
    return response


def test_failed_runs_deduplicate_per_day_via_fake_http(db, monkeypatch):
    """AC3: Two failed runs on the same Berlin day send one message; the next day sends another."""
    sent = []

    def fake_post(url, *, json, timeout):
        sent.append((url, json, timeout))
        return _fake_response()

    monkeypatch.setattr(http_requests, "post", fake_post)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", ENV["TELEGRAM_BOT_TOKEN"])
    monkeypatch.setenv("TELEGRAM_CHAT_ID", ENV["TELEGRAM_CHAT_ID"])

    day1 = datetime(2026, 12, 21, 20, 0, tzinfo=BERLIN)
    day1_later = datetime(2026, 12, 21, 23, 30, tzinfo=BERLIN)
    day2 = datetime(2026, 12, 22, 0, 5, tzinfo=BERLIN)

    assert alerts.notify_run_failed(db, "daily", day1) is True
    assert alerts.notify_run_failed(db, "live", day1_later) is False
    assert alerts.notify_run_failed(db, "request", day2) is True

    assert len(sent) == 2
    assert sent[0][0] == "https://api.telegram.org/bottest-token/sendMessage"
    assert sent[0][1]["chat_id"] == "12345"
    assert "Tageslauf fehlgeschlagen" in sent[0][1]["text"]
    assert "Auftragslauf fehlgeschlagen" in sent[1][1]["text"]
    assert sent[0][2] == 10


def test_stale_data_tuesday_alerts_and_sunday_is_quiet(db):
    """AC4: Tuesday 09:00 without a daily run since Monday 23:15 alerts; Sunday sends nothing."""
    messages = []

    def fake_sender(_token: str, _chat_id: str, text: str) -> bool:
        messages.append(text)
        return True

    tuesday = date(2026, 12, 22)
    sunday = date(2026, 12, 20)
    monday_early = store.Run(
        "old-run",
        "daily",
        datetime(2026, 12, 21, 8, 0, tzinfo=BERLIN).astimezone(UTC),
        datetime(2026, 12, 21, 8, 10, tzinfo=BERLIN).astimezone(UTC),
        "ok",
        "0.1.0",
    )
    monday_failed = store.Run(
        "failed-run",
        "daily",
        datetime(2026, 12, 21, 23, 15, tzinfo=BERLIN).astimezone(UTC),
        datetime(2026, 12, 21, 23, 20, tzinfo=BERLIN).astimezone(UTC),
        "failed",
        "0.1.0",
        "boom",
    )
    with db:
        store.upsert_run(db, monday_early)
        store.upsert_run(db, monday_failed)

    # Sunday: previous day is Saturday, no alert.
    assert alerts.check_stale_data(db, sunday, env=ENV, sender=fake_sender) is False
    assert messages == []

    # Tuesday: Monday 23:15 had no successful daily run.
    assert alerts.check_stale_data(db, tuesday, env=ENV, sender=fake_sender) is True
    assert len(messages) == 1
    assert "Depot-Daten veraltet" in messages[0]

    # Repeated check on the same day is deduplicated.
    assert alerts.check_stale_data(db, tuesday, env=ENV, sender=fake_sender) is False
    assert len(messages) == 1


def test_stale_data_silent_when_daily_succeeded_or_previous_was_holiday(db):
    """A partial daily run after 23:15 or a closed previous holiday suppresses the alert."""
    messages = []

    def fake_sender(_token: str, _chat_id: str, text: str) -> bool:
        messages.append(text)
        return True

    # Day after Christmas (2026-12-25 is closed on both GER and NYQ).
    assert alerts.check_stale_data(db, date(2026, 12, 26), env=ENV, sender=fake_sender) is False

    # Partial daily run after Monday 23:15 counts as successful.
    run = store.Run(
        "ok-partial",
        "daily",
        datetime(2026, 12, 21, 23, 15, tzinfo=BERLIN).astimezone(UTC),
        datetime(2026, 12, 21, 23, 25, tzinfo=BERLIN).astimezone(UTC),
        "partial",
        "0.1.0",
        "incomplete",
    )
    with db:
        store.upsert_run(db, run)
    assert alerts.check_stale_data(db, date(2026, 12, 22), env=ENV, sender=fake_sender) is False
    assert messages == []


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"TELEGRAM_BOT_TOKEN": "<Telegram-Bot-Token>", "TELEGRAM_CHAT_ID": "123"},
        {"TELEGRAM_BOT_TOKEN": "token", "TELEGRAM_CHAT_ID": "CHANGE_ME"},
        {"TELEGRAM_BOT_TOKEN": "   ", "TELEGRAM_CHAT_ID": "123"},
    ],
)
def test_missing_or_placeholder_credentials_do_not_send_or_mark_alert(db, env):
    """Unconfigured Telegram settings skip delivery and leave the alerts table empty."""
    sender = Mock(return_value=True)
    day = date(2026, 12, 22)
    assert alerts.send_alert(db, alerts.ALERT_RUN_FAILED, "msg", day, env=env, sender=sender) is False
    sender.assert_not_called()
    assert store.get_alert(db, alerts.ALERT_RUN_FAILED, day) is None


def test_http_errors_and_rejected_payloads_do_not_mark_alert(db, monkeypatch):
    """Failed Telegram calls return False and allow a later retry."""
    day = date(2026, 12, 22)
    monkeypatch.setattr(http_requests, "post", lambda *a, **kw: _fake_response(ok=False))
    assert alerts.send_alert(db, alerts.ALERT_RUN_FAILED, "msg", day, env=ENV) is False
    assert store.get_alert(db, alerts.ALERT_RUN_FAILED, day) is None

    monkeypatch.setattr(http_requests, "post", lambda *a, **kw: _fake_response(body={"ok": False}))
    assert alerts.send_alert(db, alerts.ALERT_RUN_FAILED, "msg", day, env=ENV) is False

    for malformed in ({}, []):
        monkeypatch.setattr(http_requests, "post", lambda *a, body=malformed, **kw: _fake_response(body=body))
        assert alerts.send_alert(db, alerts.ALERT_RUN_FAILED, "msg", day, env=ENV) is False
    assert store.get_alert(db, alerts.ALERT_RUN_FAILED, day) is None

    def boom(*_args, **_kwargs):
        raise http_requests.ConnectionError("secret-token")

    monkeypatch.setattr(http_requests, "post", boom)
    assert alerts.send_telegram("secret-token", "123", "msg") is False


def test_notify_run_failed_swallows_sqlite_errors(monkeypatch):
    """A transient DB lock error during failure alerting must not abort the caller."""
    monkeypatch.setattr(alerts, "send_alert", Mock(side_effect=sqlite3.OperationalError("database is locked")))
    when = datetime(2026, 12, 22, 10, 0, tzinfo=BERLIN)
    assert alerts.notify_run_failed(Mock(), "daily", when, env=ENV) is False


def test_has_recent_daily_success_ignores_naive_and_invalid_timestamps(db):
    """Malformed timestamps never crash the stale check or count as fresh."""
    with db:
        db.execute(
            "INSERT INTO runs (id, kind, started_at, finished_at, status, code_version) "
            "VALUES (?, 'daily', ?, ?, 'ok', '0.1.0')",
            ("naive", "2026-12-21T23:30:00", None),
        )
        db.execute(
            "INSERT INTO runs (id, kind, started_at, finished_at, status, code_version) "
            "VALUES (?, 'daily', ?, ?, 'ok', '0.1.0')",
            ("bad", "not-a-timestamp", None),
        )
    cutoff = datetime(2026, 12, 21, 23, 15, tzinfo=BERLIN)
    assert alerts.has_recent_daily_success(db, cutoff) is False


def test_update_failed_cli_and_hooks(db, tmp_path: Path, monkeypatch):
    """Verify update-failed CLI wiring, daily/live failure hooks and poll stale delegation."""
    sent = []

    def fake_sender(_token: str, _chat_id: str, text: str) -> bool:
        sent.append(text)
        return True

    now = datetime(2026, 12, 22, 10, 0, tzinfo=BERLIN)
    # Without DB: sends directly.
    assert alerts.notify_update_failed(None, now, env=ENV, sender=fake_sender) is True
    # With DB: deduplicated per day.
    assert alerts.notify_update_failed(db, now, env=ENV, sender=fake_sender) is True
    assert alerts.notify_update_failed(db, now + timedelta(hours=1), env=ENV, sender=fake_sender) is False
    assert len(sent) == 2

    # CLI alert update-failed works both with and without DEPOT_DB_PATH.
    monkeypatch.setattr(alerts, "send_telegram", fake_sender)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", ENV["TELEGRAM_BOT_TOKEN"])
    monkeypatch.setenv("TELEGRAM_CHAT_ID", ENV["TELEGRAM_CHAT_ID"])
    monkeypatch.delenv("DEPOT_DB_PATH", raising=False)
    assert cli.main(["alert", "update-failed"]) == 0
    assert len(sent) == 3

    db_path = tmp_path / "cli.sqlite"
    with closing(store.open_store(db_path)):
        pass
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    assert cli.main(["alert", "update-failed"]) == 0
    assert cli.main(["alert", "update-failed"]) == 0
    assert len(sent) == 4

    # poll's check_stale_data hook delegates to alerts.check_stale_data.
    delegated = Mock()
    monkeypatch.setattr(alerts, "check_stale_data", delegated)
    backend_requests.check_stale_data(db, date(2026, 12, 22))
    delegated.assert_called_once_with(db, date(2026, 12, 22))

    # daily.run_steps notifies on failed run.
    notified = Mock()
    monkeypatch.setattr(daily.alerts, "notify_run_failed", notified)
    run = daily.new_run("daily", now)
    result = daily.run_steps(
        db,
        db_path,
        run,
        ("depot-watchlist",),
        settings_loader=Mock(side_effect=RuntimeError("boom")),
        clock=lambda: now,
    )
    assert result.status == "failed"
    notified.assert_called_once()

    # live._run notifies on failed run.
    live_notified = Mock()
    monkeypatch.setattr(live.alerts, "notify_run_failed", live_notified)
    day = date(2026, 12, 21)
    session = live.TradingSession(
        datetime(2026, 12, 21, 9, 0, tzinfo=BERLIN),
        datetime(2026, 12, 21, 17, 30, tzinfo=BERLIN),
        None,
        None,
    )
    sessions = (live.VenueSessions("Xetra", "GER", "Europe/Berlin", {day: session}),)
    item = MarketSymbol("Synthetic index", "^SYN", "Europa", "GER", "EUR", "Europe/Berlin", "GER")
    group = markets._market_group(
        (MarketQuote(item, {"Heute": Decimal(1)}, Decimal(100), day, closes=((day, Decimal(100)),)),)
    )
    bundle = markets.MarketBundle(datetime(2026, 12, 21, 8, 0, tzinfo=BERLIN), {"Europa": group}, {}, sessions, (), True)
    with db:
        store.upsert_result(db, store.Result("markets", "", "bundle", day, bundle))
    Publisher(FakeS3(), "synthetic").publish_snapshot(db, db_path)
    publish = Mock(side_effect=RuntimeError("publish failed"))
    live_result = live._run(
        db,
        db_path,
        lambda: datetime(2026, 12, 21, 10, 0, tzinfo=BERLIN),
        lambda _symbols: {},
        publish,
    )
    publish.assert_called_once()
    assert live_result is not None and live_result.status == "failed"
    live_notified.assert_called_once()
