"""Nightly Sheet-vs-database comparison and consecutive clean-day counter.

Imports new and changed rows from one in-memory frozen export, then compares
with ``reconcile_frozen`` and both journal readers. Stores only daily counts
and fixed codes (no names, ISINs, amounts, paths or Sheet IDs).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import DecimalException
from pathlib import Path
from typing import Literal

from portfolio_dashboard.config import SourceConfig
from portfolio_dashboard.journal_source import DatabaseJournalSource
from portfolio_dashboard.models import Position, SnapshotStatus, Valuation
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.sheet_tables import (
    build_portfolio,
    parse_leverage,
    parse_tables,
)
from portfolio_dashboard.sheets_adapter import SheetsSession
from portfolio_dashboard.sheets_session import SheetsCredentialError
from portfolio_dashboard.watchlist_sheet import WatchlistSnapshot, parse_watchlist_rows

from .database import JournalDbError, active_journal_since, open_current_journal
from .frozen import REQUIRED_TABLES, FrozenExportError, read_sheet
from .reconcile import reconcile_frozen
from .sheet_import import import_frozen

GOAL_CLEAN_DAYS = 28
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def is_compare_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether ``JOURNAL_COMPARE_ENABLED=1`` activates nightly comparisons.

    :param environ: Environment mapping to read; defaults to ``os.environ``.
    :return: ``True`` only when explicitly set to ``"1"``.
    """
    values = os.environ if environ is None else environ
    return values.get("JOURNAL_COMPARE_ENABLED", "").strip() == "1"


def _safe_code(raw: object) -> str:
    """Keep only short lowercase diagnostic codes so no values can leak."""
    return raw if isinstance(raw, str) and _SAFE_CODE.match(raw) else "unknown"


def sanitize_codes(codes: Mapping[str, int]) -> dict[str, int]:
    """Keep only safe diagnostic codes and sum counts if entries collapse to ``unknown``.

    :param codes: Mapping of raw code strings to counts.
    :return: Sorted mapping containing only safe lowercase codes with positive counts.
    """
    clean: Counter[str] = Counter()
    for key, value in codes.items():
        if value > 0:
            clean[_safe_code(key)] += int(value)
    return dict(sorted(clean.items()))


@dataclass(frozen=True, slots=True)
class CompareStatus:
    """Sanitized summary of consecutive clean comparison days."""

    clean_days: int
    goal_days: int = GOAL_CLEAN_DAYS
    last_day: str | None = None
    last_result: str | None = None
    last_differences: int = 0
    last_codes: dict[str, int] = field(default_factory=dict)
    last_runs: int = 0

    def as_dict(self) -> dict[str, object]:
        """Return the JSON-ready public status without paths, names, ISINs or amounts."""
        return {
            "clean_days": self.clean_days,
            "goal_days": self.goal_days,
            "label": f"{self.clean_days} von {self.goal_days}",
            "ready": self.clean_days >= self.goal_days,
            "last_day": self.last_day,
            "last_result": self.last_result,
            "last_differences": self.last_differences,
            "last_codes": dict(sorted(self.last_codes.items())),
            "last_runs": self.last_runs,
        }


@dataclass(frozen=True, slots=True)
class CompareOutcome:
    """Outcome of a single nightly comparison attempt."""

    status: Literal["ok", "abweichung", "skipped"]
    code: str | None = None
    differences: int = 0
    codes: dict[str, int] = field(default_factory=dict)
    imported_new: int = 0
    imported_changed: int = 0
    imported_unchanged: int = 0
    imported_missing: int = 0
    imported_rejected: int = 0


def _normalize_valuation(valuation: Valuation | None) -> Valuation | None:
    """Strip warning row numbers from a valuation for cross-source equality."""
    if valuation is None:
        return None
    normalized = tuple(
        sorted(
            (replace(w, source_row=None) for w in valuation.warnings),
            key=lambda w: (w.code, w.field or "", w.message),
        )
    )
    return replace(valuation, warnings=normalized)


def _group_positions(positions: tuple[Position, ...]) -> dict[tuple[str, str], list[Position]]:
    """Group positions by ``(instrument_id, trading_venue)`` with row numbers stripped."""
    grouped: dict[tuple[str, str], list[Position]] = defaultdict(list)
    for position in positions:
        key = (position.instrument.instrument_id or "", position.instrument.trading_venue or "")
        normalized = replace(
            position,
            source_row=1,
            valuation=_normalize_valuation(position.valuation),
            warnings=tuple(
                sorted(
                    (replace(w, source_row=None) for w in position.warnings),
                    key=lambda w: (w.code, w.field or "", w.message),
                )
            ),
        )
        grouped[key].append(normalized)
    for items in grouped.values():
        items.sort(key=repr)
    return grouped


def _watchlist_entries(snapshot: WatchlistSnapshot) -> dict[str | None, tuple]:
    """Index watchlist items by ISIN without the price columns only the Sheet has.

    Row warnings stay out as well: an error value in a live price cell is no
    difference, and every other warning already shows in the compared fields.
    """
    return {
        item.isin: (
            item.name,
            item.mapping,
            item.instrument_type,
            item.category,
            item.ticker,
            item.status,
        )
        for item in snapshot.items
    }


def _count_unequal(left: Mapping, right: Mapping) -> int:
    """Count the keys whose values differ or exist on one side only."""
    return sum(left.get(key) != right.get(key) for key in left.keys() | right.keys())


def _compare_readers(
    journal_path: Path,
    frozen: dict,
    venues: Mapping[str, str],
    attempted_at: datetime,
) -> Counter[str]:
    """Compare positions, listings, watchlist and leverage as both sources deliver them.

    Needs an export whose import rejected nothing, so every table can be parsed.
    """
    tables = frozen["tables"]
    sheet = build_portfolio(
        parse_tables(*(tables[name] for name in REQUIRED_TABLES)),
        imported_at=attempted_at, venues=venues,
    )
    sheet_watchlist = WatchlistSnapshot(attempted_at, SnapshotStatus.COMPLETE)
    if rows := tables.get("watchlist"):
        sheet_watchlist = parse_watchlist_rows(
            rows[0],
            rows[1:],
            imported_at=attempted_at,
            number_locale=NumberLocale.GERMAN,
            header_row=frozen["watchlist_header_row"],
        ).snapshot
    sheet_leverage = parse_leverage(tables["derivate"])[0] if "derivate" in tables else {}

    database = DatabaseJournalSource(journal_path, venues).pin_snapshot()
    journal = database.read_journal(attempted_at)
    watchlist = database.read_watchlist(attempted_at)
    leverage = database.read_leverage(attempted_at)
    return Counter({
        "reader_positions": (sheet.snapshot.status is not journal.snapshot.status) + _count_unequal(
            _group_positions(sheet.snapshot.positions), _group_positions(journal.snapshot.positions),
        ),
        "reader_listings": len(set(sheet.listings) ^ set(journal.listings)),
        "reader_watchlist": (sheet_watchlist.status is not watchlist.status) + _count_unequal(
            _watchlist_entries(sheet_watchlist), _watchlist_entries(watchlist),
        ),
        "reader_leverage": (not leverage.complete) + _count_unequal(sheet_leverage, leverage.leverage),
    })


def record_compare_result(
    db: sqlite3.Connection,
    day: date,
    outcome: CompareOutcome,
    checked_at: datetime,
    *,
    account_id: int = 1,
) -> None:
    """Persist one day's counts and codes; on repeated runs the same day, a difference wins.

    :param db: Open journal database connection at the current schema.
    :param day: Calendar day in Europe/Berlin for the comparison.
    :param outcome: Completed comparison outcome (``ok`` or ``abweichung``).
    :param checked_at: Timezone-aware check timestamp stored in UTC.
    :param account_id: Journal account identifier (defaults to ``1``).
    """
    if outcome.status not in ("ok", "abweichung"):
        raise ValueError("Only completed comparison outcomes can be recorded.")
    stamp = checked_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    codes = sanitize_codes(outcome.codes)
    new, changed = outcome.imported_new, outcome.imported_changed
    missing, rejected, runs = outcome.imported_missing, outcome.imported_rejected, 1
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT codes, import_neu, import_geaendert, import_fehlend, import_abgelehnt, laeufe "
            "FROM journal_vergleich WHERE konto_id = ? AND datum = ?",
            (account_id, day.isoformat()),
        ).fetchone()
        if existing is not None:
            old_codes = json.loads(existing[0])
            codes = {
                code: max(old_codes.get(code, 0), codes.get(code, 0))
                for code in old_codes.keys() | codes.keys()
            }
            new += existing[1]
            changed += existing[2]
            missing = max(missing, existing[3])
            rejected = max(rejected, existing[4])
            runs += existing[5]
        total = sum(codes.values())
        db.execute(
            "INSERT OR REPLACE INTO journal_vergleich ("
            "konto_id, datum, ergebnis, abweichungen, codes, import_neu, import_geaendert, "
            "import_unveraendert, import_fehlend, import_abgelehnt, laeufe, geprueft_am"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account_id, day.isoformat(), "abweichung" if total else "ok", total,
                json.dumps(codes, sort_keys=True), new, changed,
                outcome.imported_unchanged, missing, rejected, runs, stamp,
            ),
        )


def read_compare_status(db: sqlite3.Connection, *, account_id: int = 1) -> CompareStatus:
    """Count consecutive clean days from the most recent recorded comparison backwards.

    Days without a row neither increase nor reset the counter.

    :param db: Open journal database connection (read-only is sufficient).
    :param account_id: Journal account identifier (defaults to ``1``).
    :return: Sanitized ``CompareStatus`` ready for CLI and MCP output.
    """
    rows = db.execute(
        "SELECT datum, ergebnis, abweichungen, codes, laeufe "
        "FROM journal_vergleich WHERE konto_id = ? ORDER BY datum DESC",
        (account_id,),
    ).fetchall()
    if not rows:
        return CompareStatus(clean_days=0)
    streak = 0
    for _, status, _, _, _ in rows:
        if status != "ok":
            break
        streak += 1
    last_day, last_result, last_differences, last_codes_raw, last_runs = rows[0]
    parsed_codes = json.loads(last_codes_raw)
    safe_codes = sanitize_codes(parsed_codes) if isinstance(parsed_codes, dict) else {}
    return CompareStatus(
        clean_days=streak,
        goal_days=GOAL_CLEAN_DAYS,
        last_day=last_day,
        last_result=last_result,
        last_differences=int(last_differences),
        last_codes=safe_codes,
        last_runs=int(last_runs),
    )


def compare_frozen_export(
    db: sqlite3.Connection,
    journal_path: Path,
    frozen: dict,
    venues: Mapping[str, str],
    *,
    day: date,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> CompareOutcome:
    """Import new/changed rows from one frozen export, reconcile and compare both readers.

    Does not remove missing bookings. A rejected import row prevents all writes
    for that night and is recorded as a difference.

    :param db: Open read-write journal database connection at the current schema.
    :param journal_path: Private path used by ``DatabaseJournalSource``.
    :param frozen: In-memory frozen Sheet export (version 1 shape).
    :param venues: Supported depot venues and required currencies.
    :param day: Calendar day in Europe/Berlin under which the result is stored.
    :param clock: Injected UTC clock for timestamps.
    :return: Outcome with fixed codes and counts (or ``skipped`` if active/unreadable).
    """
    try:
        import_report = import_frozen(db, frozen, apply=True, allow_removals=False)
        if any(item.get("code") == "journal_already_active" for item in import_report.rejected):
            return CompareOutcome(status="skipped", code="journal_already_active")

        reconciliation = reconcile_frozen(db, frozen)
        now = clock().astimezone(UTC)
        codes: Counter[str] = Counter()
        for item in import_report.rejected:
            codes[_safe_code(item.get("code"))] += 1
        if import_report.missing:
            codes["missing_booking"] += import_report.missing
        seen_rejections = {
            (item.get("table"), item.get("row"), _safe_code(item.get("code")))
            for item in import_report.rejected
        }
        for diff in reconciliation.differences:
            safe = _safe_code(diff.get("code"))
            key = (diff.get("table"), diff.get("row"), safe)
            if "isin" not in diff and key in seen_rejections:
                continue
            codes[safe] += 1

        applied = not import_report.rejected
        if applied:
            codes += _compare_readers(journal_path, frozen, venues, now)
        rejected_count = len({(item.get("table"), item.get("row")) for item in import_report.rejected})
        total = sum(codes.values())
        outcome = CompareOutcome(
            status="ok" if total == 0 else "abweichung",
            differences=total,
            codes=dict(sorted(codes.items())),
            imported_new=import_report.new if applied else 0,
            imported_changed=import_report.changed if applied else 0,
            imported_unchanged=import_report.unchanged,
            imported_missing=import_report.missing,
            imported_rejected=rejected_count,
        )
        record_compare_result(db, day, outcome, now)
        return outcome
    except (JournalDbError, sqlite3.Error, ValueError, DecimalException, OSError):
        return CompareOutcome(status="skipped", code="compare_failed")


def run_nightly_compare(
    journal_path: Path,
    source: SourceConfig,
    venues: Mapping[str, str],
    *,
    day: date,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    session_factory: Callable[[str | None], SheetsSession],
) -> CompareOutcome:
    """Read one frozen export in memory and compare it against the journal database.

    Skips without recording anything when the database is unavailable, already
    marked active, or when the Sheet cannot be read.

    :param journal_path: Private path of the configured journal database.
    :param source: Configured Google Sheets source.
    :param venues: Supported depot venues and required currencies.
    :param day: Calendar day in Europe/Berlin under which the result is stored.
    :param clock: Injected UTC clock for timestamps.
    :param session_factory: Builds the authorized read-only Sheets session.
    :return: Outcome with counts and codes, or ``skipped`` with a safe code.
    """
    try:
        db = open_current_journal(journal_path, read_only=False)
    except JournalDbError:
        return CompareOutcome(status="skipped", code="journal_unavailable")
    with closing(db):
        try:
            with db:
                if active_journal_since(db) is not None:
                    return CompareOutcome(status="skipped", code="journal_already_active")
        except (JournalDbError, sqlite3.Error):
            return CompareOutcome(status="skipped", code="journal_unavailable")
        try:
            with closing(session_factory(source.credentials_file)) as session:
                frozen = read_sheet(source, session)
        except FrozenExportError as exc:
            return CompareOutcome(status="skipped", code=_safe_code(str(exc)))
        except (SheetsCredentialError, OSError, RuntimeError, ValueError):
            return CompareOutcome(status="skipped", code="sheet_unavailable")
        return compare_frozen_export(db, journal_path, frozen, venues, day=day, clock=clock)
