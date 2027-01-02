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
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from portfolio_dashboard.config import SourceConfig
from portfolio_dashboard.journal_source import (
    DatabaseJournalSource,
    SheetsJournalSource,
)
from portfolio_dashboard.models import DataWarning, Position, SnapshotStatus, Valuation
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.sheet_tables import LEVERAGE_RANGE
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


def _json_dumps(value: object) -> str:
    """Serialize frozen cells while preserving ``Decimal`` digits as JSON numbers."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_json_dumps(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(k)}:{_json_dumps(v)}" for k, v in value.items()) + "}"
    return json.dumps(value, allow_nan=False)


class _FrozenResponse:
    """Minimal in-memory response object matching ``sheets_adapter._fetch_tables``."""

    def __init__(self, status_code: int, payload: dict[str, object] | None = None) -> None:
        self.status_code = status_code
        self._text = _json_dumps(payload) if payload is not None else "{}"

    def json(self, *, parse_float=None, parse_constant=None) -> object:
        """Decode the serialized payload using the caller's exact decimal parser."""
        return json.loads(self._text, parse_float=parse_float, parse_constant=parse_constant)

    def close(self) -> None:
        """No-op for the in-memory response."""


class _FrozenSession:
    """Serve one in-memory frozen export to ``SheetsJournalSource`` without network I/O."""

    def __init__(self, frozen: dict) -> None:
        self._tables = frozen["tables"]

    def get(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
        timeout: float | None = None,
        allow_redirects: bool = False,
        verify: bool = True,
    ) -> _FrozenResponse:
        """Return raw table rows for journal or leverage ``values:batchGet`` requests."""
        ranges = parse_qs(urlsplit(url).query).get("ranges", [])
        if ranges == [LEVERAGE_RANGE]:
            if "derivate" not in self._tables:
                return _FrozenResponse(400)
            return _FrozenResponse(
                200,
                {"valueRanges": [{"majorDimension": "ROWS", "values": self._tables["derivate"]}]},
            )
        return _FrozenResponse(
            200,
            {
                "valueRanges": [
                    {"majorDimension": "ROWS", "values": self._tables[name]}
                    for name in REQUIRED_TABLES
                ]
            },
        )


def _strip_warnings(warnings: tuple[DataWarning, ...]) -> tuple[tuple[str, str, str], ...]:
    """Normalize warnings by stripping row numbers while keeping code, field and message."""
    return tuple(sorted((w.code, w.field or "", w.message) for w in warnings))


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


def _watchlist_entries(snapshot: WatchlistSnapshot) -> tuple[dict[str, tuple], int]:
    """Index watchlist items by ISIN and count rows without an ISIN."""
    indexed: dict[str, tuple] = {}
    missing_isin = 0
    for item in snapshot.items:
        comparable = (
            item.name,
            item.mapping,
            item.instrument_type,
            item.category,
            item.ticker,
            item.status,
            _strip_warnings(item.warnings),
        )
        if item.isin is None:
            missing_isin += 1
        else:
            indexed[item.isin] = comparable
    return indexed, missing_isin


def _compare_readers(
    journal_path: Path,
    frozen: dict,
    source: SourceConfig,
    venues: Mapping[str, str],
    attempted_at: datetime,
) -> Counter[str]:
    """Compare positions, listings, watchlist and leverage from both journal readers."""
    codes: Counter[str] = Counter()
    sheet_source = SheetsJournalSource(source, _FrozenSession(frozen), venues)
    db_source = DatabaseJournalSource(journal_path, venues).pin_snapshot()

    sheet_journal = sheet_source.read_journal(attempted_at)
    db_journal = db_source.read_journal(attempted_at)
    if (
        sheet_journal.snapshot.status is not db_journal.snapshot.status
        or _strip_warnings(sheet_journal.snapshot.warnings)
        != _strip_warnings(db_journal.snapshot.warnings)
    ):
        codes["reader_positions"] += 1
    sheet_positions = _group_positions(sheet_journal.snapshot.positions)
    db_positions = _group_positions(db_journal.snapshot.positions)
    for key in sorted(sheet_positions.keys() | db_positions.keys()):
        if sheet_positions.get(key) != db_positions.get(key):
            codes["reader_positions"] += 1

    listing_diff = len(set(sheet_journal.listings) ^ set(db_journal.listings))
    if listing_diff:
        codes["reader_listings"] += listing_diff

    db_watchlist = db_source.read_watchlist(attempted_at)
    wl_rows = frozen["tables"].get("watchlist", [])
    if wl_rows:
        sheet_watchlist = parse_watchlist_rows(
            wl_rows[0],
            wl_rows[1:],
            imported_at=attempted_at,
            number_locale=NumberLocale.GERMAN,
            header_row=frozen["watchlist_header_row"],
        ).snapshot
    else:
        sheet_watchlist = WatchlistSnapshot(attempted_at, SnapshotStatus.COMPLETE, (), ())
    if sheet_watchlist.status is not db_watchlist.status:
        codes["reader_watchlist"] += 1
    sheet_wl, sheet_missing_isin = _watchlist_entries(sheet_watchlist)
    db_wl, db_missing_isin = _watchlist_entries(db_watchlist)
    if sheet_missing_isin != db_missing_isin:
        codes["reader_watchlist"] += abs(sheet_missing_isin - db_missing_isin)
    for isin in sorted(sheet_wl.keys() | db_wl.keys()):
        if sheet_wl.get(isin) != db_wl.get(isin):
            codes["reader_watchlist"] += 1

    sheet_leverage = sheet_source.read_leverage(attempted_at)
    db_leverage = db_source.read_leverage(attempted_at)
    sheet_lev_warnings = _strip_warnings(sheet_leverage.warnings)
    if "derivate" not in frozen["tables"]:
        sheet_lev_warnings = tuple(w for w in sheet_lev_warnings if w[0] != "leverage_tab_missing")
    if (
        sheet_leverage.complete is not db_leverage.complete
        or sheet_lev_warnings != _strip_warnings(db_leverage.warnings)
    ):
        codes["reader_leverage"] += 1
    for isin in sorted(sheet_leverage.leverage.keys() | db_leverage.leverage.keys()):
        if sheet_leverage.leverage.get(isin) != db_leverage.leverage.get(isin):
            codes["reader_leverage"] += 1

    return codes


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
    day_text = day.isoformat()
    stamp = checked_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe_codes = sanitize_codes(outcome.codes)
    total = sum(safe_codes.values())
    status = "ok" if total == 0 else "abweichung"
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT ergebnis, abweichungen, codes, import_neu, import_geaendert, "
            "import_unveraendert, import_fehlend, import_abgelehnt, laeufe "
            "FROM journal_vergleich WHERE konto_id = ? AND datum = ?",
            (account_id, day_text),
        ).fetchone()
        if existing is None:
            db.execute(
                "INSERT INTO journal_vergleich ("
                "konto_id, datum, ergebnis, abweichungen, codes, import_neu, import_geaendert, "
                "import_unveraendert, import_fehlend, import_abgelehnt, laeufe, geprueft_am"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    account_id,
                    day_text,
                    status,
                    total,
                    json.dumps(dict(sorted(safe_codes.items())), sort_keys=True),
                    outcome.imported_new,
                    outcome.imported_changed,
                    outcome.imported_unchanged,
                    outcome.imported_missing,
                    outcome.imported_rejected,
                    stamp,
                ),
            )
            return

        (
            old_status,
            old_diff,
            old_codes_raw,
            old_new,
            old_changed,
            old_unchanged,
            old_missing,
            old_rejected,
            old_runs,
        ) = existing
        runs = old_runs + 1
        if old_status == "abweichung" and status == "ok":
            # A difference earlier on the same day stays decisive.
            db.execute(
                "UPDATE journal_vergleich SET laeufe = ?, geprueft_am = ? "
                "WHERE konto_id = ? AND datum = ?",
                (runs, stamp, account_id, day_text),
            )
            return
        if old_status == "abweichung" and status == "abweichung":
            old_codes = json.loads(old_codes_raw)
            merged = {
                key: max(int(old_codes.get(key, 0)), int(safe_codes.get(key, 0)))
                for key in sorted(old_codes.keys() | safe_codes.keys())
            }
            diff_total = sum(merged.values())
            new_count = old_new + outcome.imported_new
            changed_count = old_changed + outcome.imported_changed
            unchanged_count = outcome.imported_unchanged
            missing_count = max(old_missing, outcome.imported_missing)
            rejected_count = max(old_rejected, outcome.imported_rejected)
            merged_codes = merged
            final_status = "abweichung"
        elif status == "abweichung":
            diff_total = total
            merged_codes = safe_codes
            final_status = "abweichung"
            new_count = outcome.imported_new
            changed_count = outcome.imported_changed
            unchanged_count = outcome.imported_unchanged
            missing_count = outcome.imported_missing
            rejected_count = outcome.imported_rejected
        else:
            diff_total = 0
            merged_codes = {}
            final_status = "ok"
            new_count = old_new + outcome.imported_new
            changed_count = old_changed + outcome.imported_changed
            unchanged_count = outcome.imported_unchanged
            missing_count = 0
            rejected_count = 0
        db.execute(
            "UPDATE journal_vergleich SET ergebnis = ?, abweichungen = ?, codes = ?, "
            "import_neu = ?, import_geaendert = ?, import_unveraendert = ?, import_fehlend = ?, "
            "import_abgelehnt = ?, laeufe = ?, geprueft_am = ? "
            "WHERE konto_id = ? AND datum = ?",
            (
                final_status,
                diff_total,
                json.dumps(dict(sorted(merged_codes.items())), sort_keys=True),
                new_count,
                changed_count,
                unchanged_count,
                missing_count,
                rejected_count,
                runs,
                stamp,
                account_id,
                day_text,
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
    source: SourceConfig,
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
    :param source: Configured Google Sheets source metadata.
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

        codes.update(_compare_readers(journal_path, frozen, source, venues, now))

        applied = not import_report.rejected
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
        return compare_frozen_export(db, journal_path, frozen, source, venues, day=day, clock=clock)
