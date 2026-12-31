"""Aggregate backend runtime, failure rates and request queue waits safely.

Emitted log events and read-only SQLite summaries expose only aggregated
durations (seconds), integer counts, bounded kinds and bounded states. No run
IDs, request IDs, error messages, company keys, symbols or paths are included.
"""

import logging
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import store
from .export import _parse_utc_timestamp

_LOG = logging.getLogger(__name__)

RUN_KINDS = ("daily", "live", "request")
RUN_STATUSES = ("running", "ok", "partial", "failed")
REQUEST_KINDS = ("full", "company", "valuation")
SKIP_REASONS = ("lock_busy",)


def parse_utc_timestamp(raw: object) -> datetime | None:
    """Parse a timezone-aware ISO-8601 string or datetime into UTC.

    Naive, date-only, empty or malformed values return ``None`` and are never
    treated as zero duration or coerced to a local timezone.

    :param raw: Candidate timestamp string or datetime instance.
    :return: Timezone-aware UTC datetime, or ``None`` if invalid.
    """
    if isinstance(raw, datetime):
        if raw.tzinfo is None or raw.utcoffset() is None:
            return None
        return raw.astimezone(UTC)
    return _parse_utc_timestamp(raw)


def _bounded(value: object, allowed: tuple[str, ...]) -> str:
    """Map unbounded values into a fixed allowlist with ``other`` fallback.

    :param value: Raw kind, status or reason string.
    :param allowed: Permitted canonical labels.
    :return: ``value`` when allowed, otherwise ``"other"``.
    """
    return value if isinstance(value, str) and value in allowed else "other"


def _duration_s(start: object, end: object) -> float | None:
    """Return non-negative elapsed seconds between two valid UTC timestamps.

    :param start: Start timestamp candidate.
    :param end: End timestamp candidate.
    :return: Elapsed seconds, or ``None`` when either value is invalid or inverted.
    """
    start_dt = parse_utc_timestamp(start)
    end_dt = parse_utc_timestamp(end)
    if start_dt is None or end_dt is None:
        return None
    seconds = (end_dt - start_dt).total_seconds()
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _stats(values: list[float]) -> tuple[float | None, float | None]:
    """Return rounded mean and max seconds, or ``(None, None)`` when empty.

    :param values: Valid non-negative durations in seconds.
    :return: ``(mean_s, max_s)`` pair.
    """
    if not values:
        return None, None
    return round(sum(values) / len(values), 6), round(max(values), 6)


def record_run(run: store.Run) -> None:
    """Log one structured completion event for a backend run.

    :param run: Finished run record; IDs, versions and error texts are omitted.
    """
    kind = _bounded(run.kind, RUN_KINDS)
    status = _bounded(run.status, RUN_STATUSES)
    duration = _duration_s(run.started_at, run.finished_at)
    if duration is None:
        _LOG.info(
            "backend_metric event=run_finished kind=%s status=%s duration_s=invalid count=1",
            kind, status,
        )
    else:
        _LOG.info(
            "backend_metric event=run_finished kind=%s status=%s duration_s=%.3f count=1",
            kind, status, duration,
        )


def record_live_skipped(*, wait_seconds: float, reason: str = "lock_busy") -> None:
    """Log a skipped live cycle separately from failed runs.

    :param wait_seconds: Lock wait budget exhausted before skipping (seconds).
    :param reason: Bounded skip reason label.
    """
    safe_reason = _bounded(reason, SKIP_REASONS)
    wait = max(0.0, float(wait_seconds)) if math.isfinite(wait_seconds) else 0.0
    _LOG.info(
        "backend_metric event=live_skipped kind=live reason=%s wait_s=%.3f count=1",
        safe_reason, wait,
    )


def record_request_started(
    *,
    kind: str,
    requested_at: object,
    queued_at: object,
    started_at: object,
) -> None:
    """Log queue wait metrics for one started request without exposing its ID.

    :param kind: Bounded request kind (``full``, ``company`` or ``valuation``).
    :param requested_at: Submission timestamp when available, or ``None``.
    :param queued_at: Worker admission timestamp from ``request_queue``.
    :param started_at: Associated run ``started_at`` timestamp.
    """
    safe_kind = _bounded(kind, REQUEST_KINDS)
    if requested_at is None or (isinstance(requested_at, str) and not requested_at.strip()):
        total_part = "total_wait=missing"
    else:
        total = _duration_s(requested_at, started_at)
        total_part = "total_wait=invalid" if total is None else f"total_wait_s={total:.3f}"
    post = _duration_s(queued_at, started_at)
    post_part = "post_admission_wait=invalid" if post is None else f"post_admission_wait_s={post:.3f}"
    _LOG.info(
        "backend_metric event=request_started kind=%s %s %s count=1",
        safe_kind, total_part, post_part,
    )


def record_request_rate_limited(*, kind: str, count: int) -> None:
    """Log requests rejected by the daily limit separately from started runs.

    :param kind: Bounded request kind.
    :param count: Number of requests in the merged rate-limited group.
    """
    safe_kind = _bounded(kind, REQUEST_KINDS)
    safe_count = max(0, int(count))
    _LOG.info(
        "backend_metric event=request_rate_limited kind=%s count=%d",
        safe_kind, safe_count,
    )


def _in_window(stamp: datetime | None, since: datetime, until: datetime) -> bool:
    """Return whether ``stamp`` lies inside the half-open ``[since, until)`` window.

    :param stamp: Validated UTC datetime or ``None``.
    :param since: Inclusive window start in UTC.
    :param until: Exclusive window end in UTC.
    :return: ``True`` when inside the window.
    """
    return stamp is not None and since <= stamp < until


def _has_column(db: sqlite3.Connection, table: str, column: str) -> bool:
    """Check whether ``table`` already contains ``column`` for pre-v6 read-only DBs.

    :param db: Open SQLite connection.
    :param table: Table name.
    :param column: Column name.
    :return: ``True`` if the column exists.
    """
    return any(row[1] == column for row in db.execute(f"PRAGMA table_info({table})"))


def summarize_metrics(db: sqlite3.Connection, since: datetime, until: datetime) -> dict[str, Any]:
    """Compute aggregated run and request queue metrics for ``[since, until)``.

    :param db: Open SQLite master database connection (read-only is sufficient).
    :param since: Inclusive timezone-aware window start.
    :param until: Exclusive timezone-aware window end (strictly after ``since``).
    :return: Privacy-safe summary mapping containing only counts, durations and bounded labels.
    """
    since_dt = parse_utc_timestamp(since)
    until_dt = parse_utc_timestamp(until)
    if since_dt is None or until_dt is None:
        raise ValueError("since and until require timezone-aware timestamps")
    if since_dt >= until_dt:
        raise ValueError("since must be earlier than until")

    run_buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "ok": 0, "partial": 0, "failed": 0, "running": 0, "other": 0,
        "durations": [], "invalid_durations": 0,
    })
    # Select only bounded labels and timestamps; omit id, error and code_version.
    for raw_kind, raw_started, raw_finished, raw_status in db.execute(
        "SELECT kind, started_at, finished_at, status FROM runs"
    ):
        started_dt = parse_utc_timestamp(raw_started)
        if not _in_window(started_dt, since_dt, until_dt):
            continue
        bucket = run_buckets[_bounded(raw_kind, RUN_KINDS)]
        status = _bounded(raw_status, RUN_STATUSES)
        bucket[status] += 1
        if status in ("ok", "partial", "failed"):
            duration = _duration_s(started_dt, raw_finished)
            if duration is None:
                bucket["invalid_durations"] += 1
            else:
                bucket["durations"].append(duration)

    runs_by_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted(run_buckets):
        bucket = run_buckets[kind]
        completed = bucket["ok"] + bucket["partial"] + bucket["failed"]
        mean_s, max_s = _stats(bucket["durations"])
        runs_by_kind[kind] = {
            "completed_count": completed,
            "ok_count": bucket["ok"],
            "partial_count": bucket["partial"],
            "failed_count": bucket["failed"],
            "running_count": bucket["running"],
            "other_status_count": bucket["other"],
            "failure_rate": round(bucket["failed"] / completed, 6) if completed else None,
            "failure_ratio": f"{bucket['failed']}/{completed}" if completed else None,
            "duration_count": len(bucket["durations"]),
            "invalid_duration_count": bucket["invalid_durations"],
            "mean_runtime_s": mean_s,
            "max_runtime_s": max_s,
        }

    req_buckets: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "started": 0, "rate_limited": 0, "pending": 0,
        "total_waits": [], "missing_submission": 0, "invalid_total": 0,
        "post_waits": [], "invalid_post": 0,
    })
    has_queue = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'request_queue'"
    ).fetchone() is not None
    if has_queue:
        requested_expr = (
            "q.requested_at" if _has_column(db, "request_queue", "requested_at") else "NULL"
        )
        # Select only bounded labels and timestamps; omit request/run IDs.
        for raw_kind, raw_requested, raw_queued, raw_finished, has_run, raw_run_started in db.execute(
            f"SELECT q.kind, {requested_expr}, q.queued_at, q.finished_at, "
            "q.run_id IS NOT NULL, r.started_at "
            "FROM request_queue q LEFT JOIN runs r ON r.id = q.run_id"
        ):
            queued_dt = parse_utc_timestamp(raw_queued)
            requested_dt = parse_utc_timestamp(raw_requested)
            finished_dt = parse_utc_timestamp(raw_finished)
            run_started_dt = parse_utc_timestamp(raw_run_started)
            if has_run:
                anchor = run_started_dt or queued_dt
                if not _in_window(anchor, since_dt, until_dt):
                    continue
                bucket = req_buckets[_bounded(raw_kind, REQUEST_KINDS)]
                bucket["started"] += 1
                if raw_requested is None or (isinstance(raw_requested, str) and not raw_requested.strip()):
                    bucket["missing_submission"] += 1
                else:
                    total_wait = _duration_s(requested_dt, run_started_dt)
                    if total_wait is None:
                        bucket["invalid_total"] += 1
                    else:
                        bucket["total_waits"].append(total_wait)
                post_wait = _duration_s(queued_dt, run_started_dt)
                if post_wait is None:
                    bucket["invalid_post"] += 1
                else:
                    bucket["post_waits"].append(post_wait)
            elif raw_finished is not None:
                anchor = finished_dt or queued_dt
                if not _in_window(anchor, since_dt, until_dt):
                    continue
                req_buckets[_bounded(raw_kind, REQUEST_KINDS)]["rate_limited"] += 1
            else:
                anchor = queued_dt or requested_dt
                if not _in_window(anchor, since_dt, until_dt):
                    continue
                req_buckets[_bounded(raw_kind, REQUEST_KINDS)]["pending"] += 1

    requests_by_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted(req_buckets):
        bucket = req_buckets[kind]
        mean_total, max_total = _stats(bucket["total_waits"])
        mean_post, max_post = _stats(bucket["post_waits"])
        requests_by_kind[kind] = {
            "started_count": bucket["started"],
            "rate_limited_count": bucket["rate_limited"],
            "pending_count": bucket["pending"],
            "total_wait_count": len(bucket["total_waits"]),
            "missing_submission_wait_count": bucket["missing_submission"],
            "invalid_total_wait_count": bucket["invalid_total"],
            "mean_total_wait_s": mean_total,
            "max_total_wait_s": max_total,
            "post_admission_wait_count": len(bucket["post_waits"]),
            "invalid_post_admission_wait_count": bucket["invalid_post"],
            "mean_post_admission_wait_s": mean_post,
            "max_post_admission_wait_s": max_post,
        }

    runs_empty = not runs_by_kind
    requests_empty = not requests_by_kind
    return {
        "window": {"since": since_dt.isoformat(), "until": until_dt.isoformat()},
        "empty": runs_empty and requests_empty,
        "runs": {"empty": runs_empty, "by_kind": runs_by_kind},
        "requests": {"empty": requests_empty, "by_kind": requests_by_kind},
    }


def read_summary_from_path(db_path: Path, since: datetime, until: datetime) -> dict[str, Any]:
    """Open the master database read-only and return its metrics summary.

    :param db_path: Path to the SQLite master database.
    :param since: Inclusive timezone-aware window start.
    :param until: Exclusive timezone-aware window end.
    :return: Aggregated metrics mapping.
    """
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError("Master database not found")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.autocommit = False
        try:
            return summarize_metrics(db, since, until)
        finally:
            db.rollback()


def _fmt_seconds(value: float | None) -> str:
    """Format a duration in seconds or return ``n. v.`` when unavailable.

    :param value: Elapsed seconds or ``None``.
    :return: German display string.
    """
    if value is None:
        return "n. v."
    return f"{value:g} s"


def format_summary(summary: dict[str, Any]) -> str:
    """Render a metrics summary mapping as concise German operator text.

    :param summary: Dictionary returned by :func:`summarize_metrics`.
    :return: Multi-line human-readable report.
    """
    window = summary["window"]
    lines = [f"Zeitraum (UTC, [since, until)): {window['since']} bis {window['until']}"]
    if summary["empty"]:
        lines.append("Keine Läufe oder Aufträge im gewählten Zeitraum.")
        return "\n".join(lines)

    runs = summary["runs"]
    if runs["empty"]:
        lines.append("Läufe: keine im gewählten Zeitraum.")
    else:
        lines.append("Läufe:")
        for kind, row in runs["by_kind"].items():
            ratio = row["failure_ratio"] or "n. v."
            lines.append(
                f"  {kind}: abgeschlossen={row['completed_count']} "
                f"(ok={row['ok_count']}, partial={row['partial_count']}, "
                f"failed={row['failed_count']}), running={row['running_count']}, "
                f"Ausfälle={ratio}, Ø-Laufzeit={_fmt_seconds(row['mean_runtime_s'])}, "
                f"Max-Laufzeit={_fmt_seconds(row['max_runtime_s'])}"
                + (
                    f", ungültige_Dauer={row['invalid_duration_count']}"
                    if row["invalid_duration_count"]
                    else ""
                )
            )

    requests = summary["requests"]
    if requests["empty"]:
        lines.append("Aufträge: keine im gewählten Zeitraum.")
    else:
        lines.append("Aufträge:")
        for kind, row in requests["by_kind"].items():
            lines.append(
                f"  {kind}: gestartet={row['started_count']}, "
                f"rate_limited={row['rate_limited_count']}, "
                f"offen={row['pending_count']}, "
                f"Ø-Gesamtwartezeit={_fmt_seconds(row['mean_total_wait_s'])} "
                f"(n={row['total_wait_count']}), "
                f"Ø-Wartezeit nach Annahme={_fmt_seconds(row['mean_post_admission_wait_s'])} "
                f"(n={row['post_admission_wait_count']})"
                + (
                    f", fehlende_Einreichungszeit={row['missing_submission_wait_count']}"
                    if row["missing_submission_wait_count"]
                    else ""
                )
                + (
                    f", ungültige_Gesamtwartezeit={row['invalid_total_wait_count']}"
                    if row["invalid_total_wait_count"]
                    else ""
                )
                + (
                    f", ungültige_Wartezeit nach Annahme={row['invalid_post_admission_wait_count']}"
                    if row["invalid_post_admission_wait_count"]
                    else ""
                )
            )
    return "\n".join(lines)
