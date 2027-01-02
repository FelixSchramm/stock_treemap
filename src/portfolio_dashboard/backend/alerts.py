"""Telegram alerting and daily stale-data checks for the unattended Pi backend."""

import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests

from portfolio_dashboard.local_source import venue_calendar

from . import store

Sender = Callable[[str, str, str], bool]

ALERT_RUN_FAILED = "run_failed"
ALERT_UPDATE_FAILED = "update_failed"
ALERT_STALE_DATA = "stale_data"
ALERT_JOURNAL_COMPARE = "journal_compare_diff"
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

STALE_DATA_MESSAGE = (
    "Depot-Daten veraltet: Seit dem letzten Handelstag (23:15 Uhr) "
    "liegt kein erfolgreicher Tageslauf vor."
)
UPDATE_FAILED_MESSAGE = (
    "Depot-Backend: Code-Update fehlgeschlagen. Die bisherige Version bleibt aktiv."
)

_RUN_LABELS = {
    "daily": "Tageslauf",
    "live": "Live-Lauf",
    "request": "Auftragslauf",
}
_BERLIN = ZoneInfo("Europe/Berlin")
_DAILY_CUTOFF = time(23, 15)
_TIMEOUT_SECONDS = 10


def run_failed_message(run_kind: str) -> str:
    """Build a German failure alert without holdings, values or raw error details.

    :param run_kind: Backend run kind (``daily``, ``live`` or ``request``).
    :return: Sanitized German Telegram message.
    """
    label = _RUN_LABELS.get(run_kind, "Lauf")
    return f"Depot-Backend: {label} fehlgeschlagen. Bitte Protokoll auf dem Pi prüfen."


def journal_compare_diff_message(differences: int, codes: Mapping[str, int]) -> str:
    """Build a German alert for comparison differences using only counts and codes.

    :param differences: Total number of differences recorded for the day.
    :param codes: Difference counts keyed by fixed comparison codes.
    :return: Sanitized German Telegram message without holdings, ISINs, amounts or paths.
    """
    clean: dict[str, int] = {}
    for code, count in codes.items():
        if count > 0:
            key = code if _SAFE_CODE.match(code) else "unknown"
            clean[key] = clean.get(key, 0) + int(count)
    summary = ", ".join(f"{code}={count}" for code, count in sorted(clean.items()))
    return (
        f"Depot-Backend: Journalvergleich meldet {differences} Abweichung(en)"
        + (f" ({summary})." if summary else ".")
    )


def load_telegram_config(values: Mapping[str, str] | None = None) -> tuple[str, str] | None:
    """Read Telegram bot credentials from the environment, ignoring placeholders.

    :param values: Optional environment mapping; defaults to ``os.environ``.
    :return: ``(token, chat_id)`` when configured, otherwise ``None``.
    """
    source = os.environ if values is None else values
    token = source.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = source.get("TELEGRAM_CHAT_ID", "").strip()
    for value in (token, chat_id):
        if not value or value.startswith("<") or value == "CHANGE_ME":
            return None
    return token, chat_id


def send_telegram(token: str, chat_id: str, text: str) -> bool:
    """Send one plain-text Telegram message without leaking the bot token on failure.

    :param token: Telegram bot API token.
    :param chat_id: Target chat identifier.
    :param text: Sanitized German alert text.
    :return: ``True`` when Telegram accepted the message, otherwise ``False``.
    """
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=_TIMEOUT_SECONDS,
        )
        if not response.ok:
            return False
        payload = response.json()
    except (requests.RequestException, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is True


def send_alert(
    db: sqlite3.Connection,
    kind: str,
    text: str,
    day: date,
    *,
    env: Mapping[str, str] | None = None,
    sender: Sender | None = None,
) -> bool:
    """Send at most one alert per kind and Berlin calendar day.

    :param db: Open master database connection.
    :param kind: Alert kind stored in the ``alerts`` table.
    :param text: Sanitized German message body.
    :param day: Calendar day in Europe/Berlin used for deduplication.
    :param env: Optional environment mapping for Telegram settings.
    :param sender: Optional delivery function replacing ``send_telegram``.
    :return: ``True`` if a new alert was delivered and recorded.
    """
    if store.get_alert(db, kind, day) is not None:
        return False
    config = load_telegram_config(env)
    if config is None:
        return False
    deliver = send_telegram if sender is None else sender
    if not deliver(config[0], config[1], text):
        return False
    with db:
        store.upsert_alert(db, store.Alert(kind, day))
    return True


def notify_run_failed(
    db: sqlite3.Connection,
    run_kind: str,
    when: datetime,
    *,
    env: Mapping[str, str] | None = None,
    sender: Sender | None = None,
) -> bool:
    """Send the daily deduplicated alert for a failed backend run.

    :param db: Open master database connection.
    :param run_kind: Backend run kind (``daily``, ``live`` or ``request``).
    :param when: Timezone-aware timestamp when the failure occurred.
    :param env: Optional environment mapping for Telegram settings.
    :param sender: Optional delivery function replacing ``send_telegram``.
    :return: ``True`` if a new alert was delivered and recorded.
    """
    day = when.astimezone(_BERLIN).date()
    try:
        return send_alert(db, ALERT_RUN_FAILED, run_failed_message(run_kind), day, env=env, sender=sender)
    except sqlite3.Error:
        return False


def notify_journal_compare_diff(
    db: sqlite3.Connection,
    differences: int,
    codes: Mapping[str, int],
    day: date,
    *,
    env: Mapping[str, str] | None = None,
    sender: Sender | None = None,
) -> bool:
    """Send the daily deduplicated alert for journal comparison differences.

    :param db: Open master database connection.
    :param differences: Total number of differences recorded for the day.
    :param codes: Difference counts keyed by fixed comparison codes.
    :param day: Calendar day in Europe/Berlin used for deduplication.
    :param env: Optional environment mapping for Telegram settings.
    :param sender: Optional delivery function replacing ``send_telegram``.
    :return: ``True`` if a new alert was delivered and recorded.
    """
    try:
        return send_alert(
            db,
            ALERT_JOURNAL_COMPARE,
            journal_compare_diff_message(differences, codes),
            day,
            env=env,
            sender=sender,
        )
    except sqlite3.Error:
        return False


def notify_update_failed(
    db: sqlite3.Connection | None,
    when: datetime,
    *,
    env: Mapping[str, str] | None = None,
    sender: Sender | None = None,
) -> bool:
    """Send the alert for a failed code update, deduplicated when a database is available.

    :param db: Open master database connection, or ``None`` during bootstrap.
    :param when: Timezone-aware timestamp when the update failed.
    :param env: Optional environment mapping for Telegram settings.
    :param sender: Optional delivery function replacing ``send_telegram``.
    :return: ``True`` if an alert was delivered.
    """
    if db is not None:
        day = when.astimezone(_BERLIN).date()
        return send_alert(db, ALERT_UPDATE_FAILED, UPDATE_FAILED_MESSAGE, day, env=env, sender=sender)
    config = load_telegram_config(env)
    if config is None:
        return False
    deliver = send_telegram if sender is None else sender
    return deliver(config[0], config[1], UPDATE_FAILED_MESSAGE)


def is_trading_day(day: date) -> bool:
    """Return whether German or US cash equities have a regular session on ``day``.

    :param day: Calendar date to check.
    :return: ``True`` if ``GER`` or ``NYQ`` is open on ``day``.
    """
    return any(
        (calendar := venue_calendar(venue, day)) is not None and day in calendar.sessions
        for venue in ("GER", "NYQ")
    )


def has_recent_daily_success(db: sqlite3.Connection, cutoff: datetime) -> bool:
    """Return whether a successful daily run finished or started at or after ``cutoff``.

    :param db: Open master database connection.
    :param cutoff: Timezone-aware lower bound timestamp.
    :return: ``True`` if an ``ok`` or ``partial`` daily run meets ``cutoff``.
    """
    target = cutoff.astimezone(UTC)
    rows = db.execute(
        "SELECT started_at, finished_at FROM runs WHERE kind = 'daily' AND status IN ('ok', 'partial')"
    ).fetchall()
    for started_at, finished_at in rows:
        raw = finished_at or started_at
        try:
            stamp = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            continue
        if stamp.tzinfo is None:
            continue
        if stamp.astimezone(UTC) >= target:
            return True
    return False


def check_stale_data(
    db: sqlite3.Connection,
    day: date,
    *,
    env: Mapping[str, str] | None = None,
    sender: Sender | None = None,
) -> bool:
    """Alert when yesterday was a trading day without a successful daily run since 23:15.

    :param db: Open master database connection.
    :param day: Current Berlin calendar date (normally checked at 09:00).
    :param env: Optional environment mapping for Telegram settings.
    :param sender: Optional delivery function replacing ``send_telegram``.
    :return: ``True`` if a stale-data alert was delivered and recorded.
    """
    previous = day - timedelta(days=1)
    if not is_trading_day(previous):
        return False
    cutoff = datetime.combine(previous, _DAILY_CUTOFF, tzinfo=_BERLIN).astimezone(UTC)
    if has_recent_daily_success(db, cutoff):
        return False
    return send_alert(db, ALERT_STALE_DATA, STALE_DATA_MESSAGE, day, env=env, sender=sender)
