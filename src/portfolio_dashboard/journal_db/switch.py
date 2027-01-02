"""Checked switch-over, rollback export and deactivation of the journal database.

Every check and diagnostic emits only fixed codes, counts and timestamps;
never names, ISINs, amounts, paths or Sheet IDs.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from portfolio_dashboard.sheet_tables import PRICE_COLUMNS, TRANSACTION_COLUMNS
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS, OPTIONAL_HEADERS

from . import backup
from .bookings import _INSTRUMENT_LABELS, JournalRepository
from .compare import GOAL_CLEAN_DAYS, read_compare_status
from .database import active_journal_since, open_current_journal
from .frozen import check_export_target
from .rules import _day_text, _decimal_text

BACKUP_MAX_AGE = timedelta(hours=24)
COMPARE_MAX_AGE_DAYS = 2
_BERLIN = ZoneInfo("Europe/Berlin")
WATCHLIST_EXPORT_COLUMNS: tuple[str, ...] = (*BASIC_HEADERS, *OPTIONAL_HEADERS, "notiz")

_EXPORT_COMMAND = "python -m portfolio_dashboard.journal_db changes-since-switch DATEI"


@dataclass(frozen=True, slots=True)
class SwitchCheckItem:
    """One yes/no precondition for activating the journal database."""

    check: str
    ok: bool
    code: str
    message: str

    def as_dict(self) -> dict[str, object]:
        """Return a sanitized JSON representation."""
        return {
            "check": self.check,
            "ok": self.ok,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class SwitchCheckResult:
    """Complete read-only result of ``switch-check``."""

    checks: tuple[SwitchCheckItem, ...]

    @property
    def ready(self) -> bool:
        """Return ``True`` only when every precondition passes."""
        return all(item.ok for item in self.checks)

    @property
    def codes(self) -> list[str]:
        """Return the ordered list of failing precondition codes."""
        return [item.code for item in self.checks if not item.ok]

    def as_dict(self) -> dict[str, object]:
        """Return the sanitized CLI payload."""
        return {
            "ready": self.ready,
            "checks": [item.as_dict() for item in self.checks],
            "codes": self.codes,
        }


class SwitchError(ValueError):
    """Refusal with a fixed code and a safe German explanation."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        checks: tuple[SwitchCheckItem, ...] = (),
    ) -> None:
        """Store the refusal code, German text and optional check details."""
        super().__init__(code)
        self.code = code
        self.message = message
        self.checks = checks

    def as_dict(self) -> dict[str, object]:
        """Return a sanitized CLI error payload."""
        payload: dict[str, object] = {"code": self.code, "message": self.message}
        if self.checks:
            payload["codes"] = [item.code for item in self.checks if not item.ok]
            payload["checks"] = [item.as_dict() for item in self.checks]
        return payload


def _utc_stamp(value: datetime) -> str:
    """Format an aware timestamp as the UTC text required by SQLite CHECK rules."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _german_decimal(value: Decimal | None) -> str:
    """Format an optional decimal with a German comma and no exponent."""
    text = _decimal_text(value)
    return "" if text is None else text.replace(".", ",")


def _state_maps(
    db: sqlite3.Connection, account_id: int,
) -> tuple[dict[str, int], dict[str, int], dict[str, tuple[int, int]]]:
    """Read per-key high-water marks for bookings, manual prices and watchlist rows."""
    bookings = {
        txn_id: int(version)
        for txn_id, version in db.execute(
            "SELECT txn_id, MAX(fassung) FROM buchung WHERE konto_id = ? GROUP BY txn_id ORDER BY txn_id",
            (account_id,),
        )
    }
    prices = {
        isin: int(number)
        for isin, number in db.execute(
            "SELECT isin, MAX(nummer) FROM kurs_manuell WHERE konto_id = ? GROUP BY isin ORDER BY isin",
            (account_id,),
        )
    }
    watchlist = {
        isin: (int(active), int(version))
        for isin, active, version in db.execute(
            "SELECT isin, aktiv, fassung FROM watchlist WHERE konto_id = ? ORDER BY isin",
            (account_id,),
        )
    }
    return bookings, prices, watchlist


def _state_digest(
    bookings: Mapping[str, int],
    prices: Mapping[str, int],
    watchlist: Mapping[str, tuple[int, int]],
) -> str:
    """Hash the canonical high-water marks to detect changes made after an export."""
    payload = json.dumps(
        {
            "b": sorted(bookings.items()),
            "k": sorted(prices.items()),
            "w": [[isin, active, version] for isin, (active, version) in sorted(watchlist.items())],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _evaluate_checks(
    db: sqlite3.Connection,
    path: Path,
    now: datetime,
    *,
    account_id: int = 1,
) -> SwitchCheckResult:
    """Evaluate every switch precondition from one database snapshot and local backup dir."""
    items: list[SwitchCheckItem] = []

    already_active = active_journal_since(db) is not None
    items.append(SwitchCheckItem(
        check="not_active",
        ok=not already_active,
        code="journal_already_active" if already_active else "ok",
        message=(
            "Nein: Die Journaldatenbank ist bereits aktiv."
            if already_active
            else "Ja: Die Journaldatenbank ist noch nicht aktiv."
        ),
    ))

    status = read_compare_status(db, account_id=account_id)
    enough_days = status.clean_days >= GOAL_CLEAN_DAYS
    items.append(SwitchCheckItem(
        check="compare_days",
        ok=enough_days,
        code="ok" if enough_days else "compare_days_insufficient",
        message=(
            f"Ja: {status.clean_days} von {GOAL_CLEAN_DAYS} sauberen Tagen in Folge."
            if enough_days
            else f"Nein: Erst {status.clean_days} von {GOAL_CLEAN_DAYS} sauberen Tagen in Folge."
        ),
    ))

    today = now.astimezone(_BERLIN).date()
    last_day = date.fromisoformat(status.last_day) if status.last_day is not None else None
    age_days = (today - last_day).days if last_day is not None else None
    compare_recent = age_days is not None and 0 <= age_days <= COMPARE_MAX_AGE_DAYS
    if last_day is None:
        recent_message = "Nein: Es liegt noch kein nächtlicher Vergleich vor."
    elif age_days < 0:
        recent_message = "Nein: Das Datum des letzten Vergleichs liegt in der Zukunft."
    elif age_days > COMPARE_MAX_AGE_DAYS:
        recent_message = f"Nein: Der letzte Vergleich ist {age_days} Tage alt (höchstens {COMPARE_MAX_AGE_DAYS} erlaubt)."
    else:
        recent_message = f"Ja: Der letzte Vergleich ist {age_days} Tag(e) alt."
    items.append(SwitchCheckItem(
        check="compare_recent",
        ok=compare_recent,
        code="ok" if compare_recent else "compare_too_old",
        message=recent_message,
    ))

    try:
        backup_status = backup.read_backup_status(path)
    except backup.BackupError as exc:
        items.append(SwitchCheckItem(
            check="backup_recent",
            ok=False,
            code=str(exc),
            message="Nein: Das Sicherungsverzeichnis kann nicht sicher geprüft werden.",
        ))
        items.append(SwitchCheckItem(
            check="no_pending_backups",
            ok=False,
            code=str(exc),
            message="Nein: Ausstehende Sicherungs-Uploads können nicht geprüft werden.",
        ))
    else:
        backup_ok = (
            backup_status.last_uploaded_at is not None
            and (now.astimezone(UTC) - backup_status.last_uploaded_at) <= BACKUP_MAX_AGE
        )
        items.append(SwitchCheckItem(
            check="backup_recent",
            ok=backup_ok,
            code="ok" if backup_ok else "backup_too_old",
            message=(
                "Ja: Erfolgreiche Sicherung in den letzten 24 Stunden vorhanden."
                if backup_ok
                else "Nein: Keine erfolgreiche Sicherung in den letzten 24 Stunden."
            ),
        ))
        pending_ok = backup_status.pending_count == 0
        items.append(SwitchCheckItem(
            check="no_pending_backups",
            ok=pending_ok,
            code="ok" if pending_ok else "backup_pending",
            message=(
                "Ja: Keine ausstehenden Sicherungs-Uploads."
                if pending_ok
                else f"Nein: {backup_status.pending_count} ausstehende Sicherungs-Upload(s) vorhanden."
            ),
        ))

    return SwitchCheckResult(checks=tuple(items))


def switch_check(
    path: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    account_id: int = 1,
) -> SwitchCheckResult:
    """Check all activation preconditions without modifying the database or filesystem.

    :param path: Private path of the configured journal database.
    :param clock: Injected UTC clock for age checks.
    :param account_id: Journal account identifier (defaults to ``1``).
    :return: Structured yes/no check results with fixed codes.
    """
    now = clock().astimezone(UTC)
    with closing(open_current_journal(path, read_only=True)) as db, db:
        db.execute("BEGIN")
        return _evaluate_checks(db, path, now, account_id=account_id)


def activate(
    path: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    account_id: int = 1,
) -> str:
    """Set the active marker and record the switch baseline if every check passes.

    :param path: Private path of the configured journal database.
    :param clock: Injected UTC clock for timestamps and age checks.
    :param account_id: Journal account identifier (defaults to ``1``).
    :return: Stored UTC activation timestamp.
    :raises SwitchError: One or more preconditions failed; nothing is changed.
    """
    now = clock().astimezone(UTC)
    stamp = _utc_stamp(now)
    with closing(open_current_journal(path, read_only=False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        result = _evaluate_checks(db, path, now, account_id=account_id)
        if not result.ready:
            first = result.codes[0]
            raise SwitchError(
                first,
                "Die Umstellung wurde abgelehnt, weil nicht alle Bedingungen erfüllt sind.",
                checks=result.checks,
            )
        bookings, prices, watchlist = _state_maps(db, account_id)
        db.execute("INSERT INTO journal_aktiv (singleton, aktiv_seit) VALUES (1, ?)", (stamp,))
        db.execute(
            "INSERT INTO journal_wechsel ("
            "singleton, konto_id, aktiv_seit, buchung_stand, kurs_stand, watchlist_stand, "
            "exportiert_am, export_stand"
            ") VALUES (1, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                account_id,
                stamp,
                json.dumps(bookings, sort_keys=True, separators=(",", ":")),
                json.dumps(prices, sort_keys=True, separators=(",", ":")),
                json.dumps({isin: version for isin, (_, version) in watchlist.items()}, sort_keys=True, separators=(",", ":")),
            ),
        )
    return stamp


def _write_private_json(target: Path, payload: Mapping[str, object]) -> None:
    """Atomically write a mode-0600 JSON file without overwriting any existing file."""
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent) as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, target)


def export_changes_since_switch(
    path: Path,
    target: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    account_id: int = 1,
) -> dict[str, int]:
    """Export all changes made since activation to a private 0600 JSON file.

    Rows follow the column order of the Sheet tables so they can be entered
    manually on the way back to Google Sheets. Records the exported state hash
    so ``deactivate`` knows every change up to this moment was exported.

    :param path: Private path of the configured active journal database.
    :param target: New private destination path outside repo, web and snapshot dirs.
    :param clock: Injected UTC clock for the export timestamp.
    :param account_id: Journal account identifier (defaults to ``1``).
    :return: Counts per exported table (no values, names, ISINs or paths).
    :raises SwitchError: The database is not marked active.
    :raises FrozenExportError: Target path is unsafe or already exists.
    """
    checked_target = check_export_target(target)
    now = clock().astimezone(UTC)
    exported_at = _utc_stamp(now)

    with closing(open_current_journal(path, read_only=False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        since = active_journal_since(db)
        if since is None:
            raise SwitchError("journal_not_active", "Die Journaldatenbank ist nicht aktiv.")
        since_dt = datetime.fromisoformat(since)

        baseline_row = db.execute(
            "SELECT aktiv_seit, buchung_stand, kurs_stand, watchlist_stand "
            "FROM journal_wechsel WHERE singleton = 1 AND konto_id = ?",
            (account_id,),
        ).fetchone()
        if baseline_row is not None and baseline_row[0] == since:
            base_bookings: dict[str, int] | None = json.loads(baseline_row[1])
            base_prices: dict[str, int] | None = json.loads(baseline_row[2])
            base_watchlist: dict[str, int] | None = json.loads(baseline_row[3])
            has_matching_baseline = True
        else:
            base_bookings = None
            base_prices = None
            base_watchlist = None
            has_matching_baseline = False

        cur_bookings, cur_prices, cur_watchlist = _state_maps(db, account_id)
        digest = _state_digest(cur_bookings, cur_prices, cur_watchlist)

        repo = JournalRepository(db, account_id=account_id)
        transactions: list[list[str]] = []
        removed_bookings: list[list[str]] = []
        active_changed = []
        removed_changed = []
        for version in repo.latest_bookings():
            changed = (
                version.version > base_bookings.get(version.txn_id, 0)
                if base_bookings is not None
                else version.recorded_at >= since_dt
            )
            if not changed:
                continue
            if version.removed:
                if base_bookings is None or version.txn_id in base_bookings:
                    removed_changed.append(version)
            else:
                active_changed.append(version)

        def _booking_row(version) -> list[str]:
            b = version.booking
            return [
                version.txn_id,
                _day_text(b.day),
                b.isin,
                b.kind.value,
                _german_decimal(b.quantity),
                _german_decimal(b.price_eur),
                _german_decimal(b.fee_eur),
                _german_decimal(b.tax_eur),
                _german_decimal(b.amount_eur),
                b.reference or "",
                b.broker_ref or "",
                b.note or "",
            ]

        active_changed.sort(key=lambda v: (v.booking.day, v.txn_id))
        removed_changed.sort(key=lambda v: (v.booking.day, v.txn_id))
        transactions = [_booking_row(v) for v in active_changed]
        removed_bookings = [_booking_row(v) for v in removed_changed]

        latest_prices: dict[tuple[str, str], str] = {}
        price_query = db.execute(
            "SELECT isin, nummer, datum, kurs_eur, erfasst_am "
            "FROM kurs_manuell WHERE konto_id = ? ORDER BY isin, nummer",
            (account_id,),
        ).fetchall()
        for isin, number, day_text, price_text, recorded_at in price_query:
            changed = (
                int(number) > base_prices.get(isin, 0)
                if base_prices is not None
                else datetime.fromisoformat(recorded_at) >= since_dt
            )
            if changed:
                latest_prices[(isin, day_text or "")] = _german_decimal(Decimal(price_text))
        price_rows = [
            [isin, day_text, price_value]
            for (isin, day_text), price_value in sorted(latest_prices.items())
        ]

        instruments = {record.isin: record for record in repo.instruments()}
        candidates = repo.watchlist_candidate_listings()
        watchlist_rows: list[list[str]] = []
        removed_watchlist: list[list[str]] = []
        wl_query = db.execute(
            "SELECT isin, notiz, aktiv, fassung FROM watchlist WHERE konto_id = ? ORDER BY isin",
            (account_id,),
        ).fetchall()
        for isin, note, active_flag, version in wl_query:
            changed = base_watchlist is None or int(version) > base_watchlist.get(isin, 0)
            if not changed:
                continue
            record = instruments.get(isin)
            if record is None:
                name, inst_type, symbol, venue, currency, category = "", "", "", "", "", ""
            else:
                name = record.name
                inst_type = _INSTRUMENT_LABELS[record.instrument_type]
                category = record.category or ""
                if isin in candidates:
                    symbol, venue, currency = candidates[isin]
                else:
                    symbol = record.yahoo_symbol or ""
                    venue = record.yahoo_venue or ""
                    currency = record.currency or ""
            row = [
                name, "", "", "", "", inst_type, symbol, venue, currency, category, isin, note or "",
            ]
            if active_flag:
                watchlist_rows.append(row)
            elif base_watchlist is None or isin in base_watchlist:
                removed_watchlist.append(row)

        payload: dict[str, object] = {
            "version": 1,
            "active_since": since,
            "exported_at": exported_at,
            "columns": {
                "transaktionen": list(TRANSACTION_COLUMNS),
                "watchlist": list(WATCHLIST_EXPORT_COLUMNS),
                "kurse_manuell": list(PRICE_COLUMNS),
            },
            "transaktionen": transactions,
            "removed_bookings": removed_bookings,
            "watchlist": watchlist_rows,
            "removed_watchlist": removed_watchlist,
            "kurse_manuell": price_rows,
        }
        _write_private_json(checked_target, payload)

        if has_matching_baseline:
            db.execute(
                "UPDATE journal_wechsel SET exportiert_am = ?, export_stand = ? "
                "WHERE singleton = 1 AND konto_id = ?",
                (exported_at, digest, account_id),
            )
        else:
            # Without a recorded switch baseline, anchor only rows created strictly before activation.
            pre_bookings = {
                v.txn_id: v.version for v in repo.latest_bookings() if v.recorded_at < since_dt
            }
            pre_prices = {
                isin: int(number)
                for isin, number, recorded_at in db.execute(
                    "SELECT isin, MAX(nummer), MAX(erfasst_am) FROM kurs_manuell "
                    "WHERE konto_id = ? GROUP BY isin",
                    (account_id,),
                )
                if datetime.fromisoformat(recorded_at) < since_dt
            }
            db.execute(
                "INSERT OR REPLACE INTO journal_wechsel ("
                "singleton, konto_id, aktiv_seit, buchung_stand, kurs_stand, watchlist_stand, "
                "exportiert_am, export_stand"
                ") VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    account_id,
                    since,
                    json.dumps(pre_bookings, sort_keys=True, separators=(",", ":")),
                    json.dumps(pre_prices, sort_keys=True, separators=(",", ":")),
                    "{}",
                    exported_at,
                    digest,
                ),
            )

    return {
        "transaktionen": len(transactions),
        "removed_bookings": len(removed_bookings),
        "watchlist": len(watchlist_rows),
        "removed_watchlist": len(removed_watchlist),
        "kurse_manuell": len(price_rows),
    }


def deactivate(path: Path, *, account_id: int = 1) -> dict[str, str]:
    """Remove the active marker only after all changes since the switch were exported.

    Does not delete any bookings, instruments, prices, watchlist rows or compare history.

    :param path: Private path of the configured journal database.
    :param account_id: Journal account identifier (defaults to ``1``).
    :return: Sanitized summary with previous ``active_since`` and ``exported_at``.
    :raises SwitchError: The database is not active or changes were not exported yet.
    """
    with closing(open_current_journal(path, read_only=False)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        since = active_journal_since(db)
        if since is None:
            raise SwitchError("journal_not_active", "Die Journaldatenbank ist nicht aktiv.")
        row = db.execute(
            "SELECT aktiv_seit, exportiert_am, export_stand "
            "FROM journal_wechsel WHERE singleton = 1 AND konto_id = ?",
            (account_id,),
        ).fetchone()
        if row is None or row[0] != since or row[1] is None or row[2] is None:
            raise SwitchError(
                "changes_export_missing",
                f"Deaktivierung abgelehnt: Bitte zuerst alle Änderungen seit der Umstellung mit "
                f"'{_EXPORT_COMMAND}' exportieren.",
            )
        cur_bookings, cur_prices, cur_watchlist = _state_maps(db, account_id)
        current_digest = _state_digest(cur_bookings, cur_prices, cur_watchlist)
        if current_digest != row[2]:
            raise SwitchError(
                "changes_export_stale",
                f"Deaktivierung abgelehnt: Nach dem letzten Export wurden weitere Änderungen gespeichert. "
                f"Bitte '{_EXPORT_COMMAND}' erneut ausführen.",
            )
        db.execute("DELETE FROM journal_wechsel WHERE singleton = 1")
        db.execute("DELETE FROM journal_aktiv WHERE singleton = 1")
        return {"active_since": since, "exported_at": str(row[1])}
