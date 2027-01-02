"""Switch checks, activation, rollback export, deactivation, migration 0009 and guide (#696).

Every database, export, backup envelope and clock is synthetic and local; no network or sleeping.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_dashboard.config import SourceConfig, SourceKind
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_db import __main__ as cli
from portfolio_dashboard.journal_db import (
    backup,
    compare,
    database,
    open_journal,
    switch,
)
from portfolio_dashboard.journal_db.bookings import (
    Booking,
    JournalRepository,
    WatchlistEntry,
)
from portfolio_dashboard.journal_db.database import (
    JournalDbError,
    active_journal_since,
    open_current_journal,
    sheet_write_slot,
)
from portfolio_dashboard.journal_db.frozen import FrozenExportError
from portfolio_dashboard.journal_db.sheet_import import import_frozen
from portfolio_dashboard.ledger import TransactionKind
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
)
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS, OPTIONAL_HEADERS

SHARE_A = "XX0000000001"
SHARE_B = "XX0000000002"
DERIV = "XX0000000003"
SHARE_C = "XX0000000004"
NEW_BOUGHT = "XX0000000005"
NEW_WATCHED = "XX0000000006"
NAME_A = "Synthetic Alpha Secret"
NAME_B = "Synthetic Beta Secret"
NAME_C = "Synthetic Gamma Secret"
NAME_DERIV = "Synthetic KnockOut Secret"
SHEET_ID = "synthetic-private-sheet-id-99"
AMOUNT_SECRET = "12345,67"
START_DAY = date(2026, 3, 1)
SWITCH_DAY = START_DAY + timedelta(days=27)  # 28th consecutive day: 2026-03-28
SWITCH_NOW = datetime(2026, 3, 28, 22, 0, tzinfo=UTC)


def _clock(moment: datetime):
    """Return a deterministic UTC clock callable."""
    return lambda: moment


def _day_clock(day: date, hour: int = 21, minute: int = 0):
    """Return a deterministic UTC clock on ``day``."""
    return _clock(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC))


def _export() -> dict:
    """Build a synthetic frozen Sheet export."""
    wl_headers = [*BASIC_HEADERS, *OPTIONAL_HEADERS, "notiz"]
    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                [SHARE_A, NAME_A, "Aktie", "share", "", "", "Core", "ETR:ALF", "ALF.DE", "GER", "EUR", "2026-01-01"],
                [SHARE_B, NAME_B, "Aktie", "share", "", "", "Growth", "NYSE:BETA", "BETA", "NYQ", "USD", "2026-01-01"],
                [DERIV, NAME_DERIV, "Derivat", "", "", SHARE_A, "Hebel"],
                [SHARE_C, NAME_C, "Aktie", "share", "", "", "Core", "ETR:GAM", "GAM.DE", "GER", "EUR", "2026-01-01"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", SHARE_A, "Kauf", 10, "", "1,00", "", AMOUNT_SECRET],
                ["T00002", "2026-01-03", SHARE_B, "Kauf", 5, "", "0,50", "", "500,00"],
                ["T00003", "2026-01-04", DERIV, "Kauf", 1, "", "", "", "11,00"],
            ],
            "kurse_manuell": [
                list(PRICE_COLUMNS),
                [SHARE_A, "2026-01-05", "17,25"],
            ],
            "derivate": [
                list(LEVERAGE_COLUMNS),
                [DERIV, "Long", 3, 110, "0,9", 5, 95, "1,1"],
            ],
            "watchlist": [
                wl_headers,
                [NAME_A, "17,25", "1,0", "0,15", "ALF", "Aktie", "ALF.DE", "GER", "EUR", "Core", SHARE_A, "initial"],
            ],
        },
    }


def _secrets(journal_path: Path) -> tuple[str, ...]:
    """Values that must never appear in CLI or status diagnostics."""
    return (
        NAME_A,
        NAME_B,
        NAME_C,
        NAME_DERIV,
        SHARE_A,
        SHARE_B,
        SHARE_C,
        DERIV,
        SHEET_ID,
        AMOUNT_SECRET,
        "12345.67",
        str(journal_path),
        journal_path.name,
    )


def _write_backup_marker(journal_path: Path, stamp: datetime, *, pending: bool = False) -> Path:
    """Create a synthetic local backup envelope matching ``backup.py`` naming rules."""
    spool = journal_path.with_name(journal_path.name + ".backups")
    spool.mkdir(mode=0o700, exist_ok=True)
    os.chmod(spool, 0o700)
    suffix = ".pending" if pending else ""
    name = f"journal-{stamp.astimezone(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{'a' * 32}.sqlite.gz.enc{suffix}"
    envelope = spool / name
    envelope.write_bytes(b"synthetic-envelope")
    os.chmod(envelope, 0o600)
    return envelope


def _journal_with_clean_days(tmp_path: Path, clean_days: int = 28) -> Path:
    """Create a private journal imported from ``_export()`` with ``clean_days`` clean comparisons."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "private" / "journal.db"
    frozen = _export()
    with closing(open_journal(path, create=True)) as db:
        report = import_frozen(db, frozen, apply=True)
        assert not report.rejected
        for offset in range(clean_days):
            day = START_DAY + timedelta(days=offset)
            outcome = compare.compare_frozen_export(
                db, path, frozen, DEPOT_VENUES, day=day, clock=_day_clock(day),
            )
            assert outcome.status == "ok"
            assert outcome.differences == 0
    return path


def _run_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], path: Path, *args: str) -> tuple[int, dict]:
    """Run ``journal_db.__main__`` against ``path`` and decode its JSON line."""
    monkeypatch.setenv("JOURNAL_DB_FILE", str(path))
    code = cli.main(list(args))
    out = capsys.readouterr().out.strip()
    assert out
    for secret in _secrets(path):
        assert secret not in out
    return code, json.loads(out)


def test_migration_0009_upgrades_schema_8_and_enforces_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disposable upgrade from schema 8 preserves all rows and validates ``journal_wechsel`` rules."""
    shipped = database._MIGRATIONS_DIR
    v8_dir = tmp_path / "migrations_v8"
    v8_dir.mkdir()
    for sql in sorted(shipped.glob("*.sql")):
        if int(sql.name.split("_", 1)[0]) <= 8:
            shutil.copy2(sql, v8_dir / sql.name)

    path = tmp_path / "private" / "journal_v8.db"
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", v8_dir)
    with closing(open_journal(path, create=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (8,)
        with db:
            repo = JournalRepository(db)
            repo.add_instrument(InstrumentRecord(SHARE_A, NAME_A, InstrumentType.STOCK, 0))
            repo.add_booking(Booking(date(2026, 1, 2), SHARE_A, TransactionKind.BUY, Decimal("2"), amount_eur=Decimal("20")))
            repo.add_watchlist_entry(WatchlistEntry(SHARE_A, "keep"))
            repo.add_manual_price(SHARE_A, Decimal("11.50"), source="hand", day=date(2026, 1, 3))
            db.execute("INSERT INTO journal_aktiv VALUES (1, '2026-02-01T00:00:00Z')")
        compare.record_compare_result(
            db, START_DAY, compare.CompareOutcome(status="ok"), _day_clock(START_DAY)(),
        )

    monkeypatch.setattr(database, "_MIGRATIONS_DIR", shipped)
    with closing(open_journal(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (9,)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert len(JournalRepository(db).valid_bookings()) == 1
        assert len(JournalRepository(db).watchlist_entries()) == 1
        assert len(JournalRepository(db).manual_prices(SHARE_A)) == 1
        assert active_journal_since(db) == "2026-02-01T00:00:00Z"
        assert compare.read_compare_status(db).clean_days == 1
        assert db.execute("SELECT COUNT(*) FROM journal_wechsel").fetchone() == (0,)

        # Valid row succeeds.
        with db:
            db.execute(
                "INSERT INTO journal_wechsel VALUES (1, 1, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '[]', NULL, NULL)"
            )
        # Integrity constraints reject malformed rows.
        bad_inserts = [
            "INSERT INTO journal_wechsel VALUES (2, 1, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '[]', NULL, NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 99, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '[]', NULL, NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 1, 'not-a-timestamp', '{}', '{}', '{}', '[]', NULL, NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 1, '2026-02-01T00:00:00Z', '[]', '{}', '{}', '[]', NULL, NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 1, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '{}', NULL, NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 1, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '[]', '2026-02-02T00:00:00Z', NULL)",
            "INSERT INTO journal_wechsel VALUES (1, 1, '2026-02-01T00:00:00Z', '{}', '{}', '{}', '[]', NULL, 'abc')",
        ]
        for sql in bad_inserts:
            with pytest.raises(sqlite3.IntegrityError):
                with db:
                    db.execute("DELETE FROM journal_wechsel")
                    db.execute(sql)


def test_ac1_switch_check_and_activate_refuse_each_condition_with_its_own_code(tmp_path: Path) -> None:
    """AC1: 27 clean days, stale compare, stale backup, pending upload and active marker each fail distinctly."""
    # 27 clean days -> compare_days_insufficient
    path_27 = _journal_with_clean_days(tmp_path / "c27", clean_days=27)
    _write_backup_marker(path_27, SWITCH_NOW - timedelta(hours=2))
    before = path_27.read_bytes()
    check_27 = switch.switch_check(path_27, clock=_clock(SWITCH_NOW))
    assert not check_27.ready
    assert check_27.codes == ["compare_days_insufficient"]
    assert path_27.read_bytes() == before
    with pytest.raises(switch.SwitchError) as exc:
        switch.activate(path_27, clock=_clock(SWITCH_NOW))
    assert exc.value.code == "compare_days_insufficient"
    assert path_27.read_bytes() == before

    # Ready base for remaining cases.
    path = _journal_with_clean_days(tmp_path / "c28", clean_days=28)

    # No backup at all (read-only switch-check must not create .backups/).
    no_backup = switch.switch_check(path, clock=_clock(SWITCH_NOW))
    assert not no_backup.ready
    assert no_backup.codes == ["backup_too_old"]
    assert not path.with_name(path.name + ".backups").exists()

    # Backup older than 24 hours -> backup_too_old
    old_envelope = _write_backup_marker(path, SWITCH_NOW - timedelta(hours=25))
    check_old_bkp = switch.switch_check(path, clock=_clock(SWITCH_NOW))
    assert not check_old_bkp.ready
    assert check_old_bkp.codes == ["backup_too_old"]
    with pytest.raises(switch.SwitchError) as exc:
        switch.activate(path, clock=_clock(SWITCH_NOW))
    assert exc.value.code == "backup_too_old"

    # Fresh backup but pending upload -> backup_pending
    old_envelope.unlink()
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    pending = _write_backup_marker(path, SWITCH_NOW - timedelta(minutes=10), pending=True)
    check_pending = switch.switch_check(path, clock=_clock(SWITCH_NOW))
    assert not check_pending.ready
    assert check_pending.codes == ["backup_pending"]
    with pytest.raises(switch.SwitchError) as exc:
        switch.activate(path, clock=_clock(SWITCH_NOW))
    assert exc.value.code == "backup_pending"

    # Last comparison older than 2 days -> compare_too_old
    pending.unlink()
    stale_now = SWITCH_NOW + timedelta(days=3)
    _write_backup_marker(path, stale_now - timedelta(hours=1))
    check_stale = switch.switch_check(path, clock=_clock(stale_now))
    assert not check_stale.ready
    assert check_stale.codes == ["compare_too_old"]
    with pytest.raises(switch.SwitchError) as exc:
        switch.activate(path, clock=_clock(stale_now))
    assert exc.value.code == "compare_too_old"

    # Unsafe backup dir permissions -> backup_location
    spool = path.with_name(path.name + ".backups")
    os.chmod(spool, 0o755)
    try:
        bad_dir = switch.switch_check(path, clock=_clock(SWITCH_NOW))
        assert not bad_dir.ready
        assert "backup_location" in bad_dir.codes
    finally:
        os.chmod(spool, 0o700)

    # All green -> activate succeeds, second activate fails with journal_already_active.
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    switch.activate(path, clock=_clock(SWITCH_NOW))
    with pytest.raises(switch.SwitchError) as exc:
        switch.activate(path, clock=_clock(SWITCH_NOW))
    assert exc.value.code == "journal_already_active"


def test_ac2_after_activate_import_compare_and_sheet_writers_refuse_while_db_bookings_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: active marker stops import, compare and Sheet writers; database bookings succeed."""
    path = _journal_with_clean_days(tmp_path)
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    switch.activate(path, clock=_clock(SWITCH_NOW))

    frozen = _export()
    with closing(open_current_journal(path, read_only=False)) as db:
        report = import_frozen(db, frozen, apply=True)
        assert any(item["code"] == "journal_already_active" for item in report.rejected)

    source = SourceConfig(
        SourceKind.GOOGLE_SHEETS,
        spreadsheet_id=SHEET_ID,
        credentials_file="/nonexistent/synthetic.json",
        watchlist_range="'Watchlist'!A4:L20",
    )
    outcome = compare.run_nightly_compare(
        path, source, DEPOT_VENUES, day=SWITCH_DAY + timedelta(days=1),
        clock=_clock(SWITCH_NOW),
        session_factory=lambda _: pytest.fail("Sheet session must not open after activation"),
    )
    assert outcome.status == "skipped"
    assert outcome.code == "journal_already_active"

    with pytest.raises(JournalDbError, match="gesperrt"):
        with sheet_write_slot(path):
            pytest.fail("Sheet writer slot must refuse while active")

    monkeypatch.setattr(backup, "backup_after_write", lambda _: None)
    service = DatabaseBookingService(
        path, source=SourceKind.JOURNAL_DB, writes_enabled=True, clock=_clock(SWITCH_NOW),
    )
    preview = service.preview_booking(
        booking_date="2026-03-28", isin=SHARE_A, kind="Kauf", units="3", amount_eur="45",
    )
    assert preview["token"], preview
    receipt = service.commit_booking(preview["token"])
    assert receipt["txn_id"] == "T00004"
    with closing(open_current_journal(path, read_only=True)) as db:
        assert len(JournalRepository(db).valid_bookings()) == 4


def test_ac3_ac4_ac5_end_to_end_switch_changes_export_deactivate_and_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """AC3, AC4, AC5: full cycle from import through 28 clean days, changes, export, rollback and 0 diffs."""
    path = _journal_with_clean_days(tmp_path)
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    orig_activate = switch.activate
    monkeypatch.setattr(switch, "activate", lambda p: orig_activate(p, clock=_clock(SWITCH_NOW)))
    orig_check = switch.switch_check
    monkeypatch.setattr(switch, "switch_check", lambda p: orig_check(p, clock=_clock(SWITCH_NOW)))

    code, payload = _run_cli(monkeypatch, capsys, path, "switch-check")
    assert code == 0
    assert payload["ready"] is True
    assert payload["codes"] == []

    code, payload = _run_cli(monkeypatch, capsys, path, "activate")
    assert code == 0
    assert payload["code"] == "activated"
    assert active_journal_since(_open_ro(path)) == "2026-03-28T22:00:00Z"

    # AC5: deactivate without export is refused and explains what to do.
    code, payload = _run_cli(monkeypatch, capsys, path, "deactivate")
    assert code == 1
    assert payload["code"] == "changes_export_missing"
    assert "changes-since-switch" in payload["message"]

    # Make one purchase and one correction in the active database.
    with closing(open_current_journal(path, read_only=False)) as db, db:
        repo = JournalRepository(db)
        bought = repo.add_booking(Booking(
            date(2026, 3, 29), SHARE_A, TransactionKind.BUY, Decimal("2"),
            fee_eur=Decimal("1.50"), amount_eur=Decimal("201.50"),
        ))
        assert bought.txn_id == "T00004"
        repo.correct_booking(
            "T00001",
            Booking(
                date(2026, 1, 2), SHARE_A, TransactionKind.BUY, Decimal("10"),
                fee_eur=Decimal("1.00"), amount_eur=Decimal("12345.67"), note="korrigiert",
            ),
            reason="Notiz ergänzt",
        )

    export_file = tmp_path / "private" / "changes.json"
    code, payload = _run_cli(monkeypatch, capsys, path, "changes-since-switch", str(export_file))
    assert code == 0
    assert payload["code"] == "changes_exported"
    assert payload["counts"] == {
        "instrumente": 0,
        "transaktionen": 2,
        "removed_bookings": 0,
        "watchlist": 0,
        "removed_watchlist": 0,
        "kurse_manuell": 0,
    }
    assert stat.S_IMODE(export_file.stat().st_mode) == 0o600

    exported = json.loads(export_file.read_text(encoding="utf-8"))
    assert exported["columns"]["transaktionen"] == list(TRANSACTION_COLUMNS)
    assert exported["columns"]["kurse_manuell"] == list(PRICE_COLUMNS)
    assert exported["columns"]["watchlist"] == [*BASIC_HEADERS, *OPTIONAL_HEADERS, "notiz"]
    assert len(exported["transaktionen"]) == 2
    assert [row[0] for row in exported["transaktionen"]] == ["T00001", "T00004"]
    assert exported["transaktionen"][0][11] == "korrigiert"
    assert exported["transaktionen"][1][6] == "1,5"
    assert exported["transaktionen"][1][8] == "201,5"
    assert exported["removed_bookings"] == []
    assert exported["watchlist"] == []
    assert exported["removed_watchlist"] == []
    assert exported["kurse_manuell"] == []

    # A stale export after a further change is refused by deactivate.
    with closing(open_current_journal(path, read_only=False)) as db, db:
        JournalRepository(db).add_manual_price(SHARE_A, Decimal("18.40"), source="hand", day=date(2026, 3, 29))
    code, payload = _run_cli(monkeypatch, capsys, path, "deactivate")
    assert code == 1
    assert payload["code"] == "changes_export_stale"
    assert "changes-since-switch" in payload["message"]

    # Re-export captures ALL changes since the switch (keeps original baseline).
    export_file_2 = tmp_path / "private" / "changes_2.json"
    code, payload = _run_cli(monkeypatch, capsys, path, "changes-since-switch", str(export_file_2))
    assert code == 0
    assert payload["counts"]["transaktionen"] == 2
    assert payload["counts"]["kurse_manuell"] == 1
    exported_2 = json.loads(export_file_2.read_text(encoding="utf-8"))
    assert exported_2["kurse_manuell"] == [[SHARE_A, "2026-03-29", "18,4"]]

    # Deactivate now succeeds and loses nothing in the database.
    code, payload = _run_cli(monkeypatch, capsys, path, "deactivate")
    assert code == 0
    assert payload["code"] == "deactivated"
    with closing(open_current_journal(path, read_only=True)) as db:
        assert active_journal_since(db) is None
        repo = JournalRepository(db)
        assert len(repo.history("T00001")) == 2
        assert len(repo.valid_bookings()) == 4

    # AC4: manual entry of the exported rows into the synthetic Sheet yields 0 differences.
    updated_sheet = _export()
    tx_rows = updated_sheet["tables"]["transaktionen"]
    for row in exported_2["transaktionen"]:
        replaced = False
        for index in range(1, len(tx_rows)):
            if tx_rows[index][0] == row[0]:
                tx_rows[index] = list(row)
                replaced = True
                break
        if not replaced:
            tx_rows.append(list(row))
    updated_sheet["tables"]["kurse_manuell"].extend(exported_2["kurse_manuell"])

    with closing(open_current_journal(path, read_only=False)) as db:
        outcome = compare.compare_frozen_export(
            db, path, updated_sheet, DEPOT_VENUES,
            day=SWITCH_DAY + timedelta(days=1),
            clock=_clock(SWITCH_NOW + timedelta(days=1)),
        )
    assert outcome.status == "ok"
    assert outcome.differences == 0
    assert outcome.codes == {}


def test_changes_export_covers_watchlist_and_removals_and_refuses_overwrite(tmp_path: Path) -> None:
    """Export includes watchlist additions/removals and pre-switch booking removals in Sheet order."""
    path = _journal_with_clean_days(tmp_path)
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    switch.activate(path, clock=_clock(SWITCH_NOW))

    with closing(open_current_journal(path, read_only=False)) as db, db:
        repo = JournalRepository(db)
        repo.remove_booking("T00002", reason="Storno")
        temp = repo.add_booking(Booking(
            date(2026, 3, 29), SHARE_A, TransactionKind.BUY, Decimal("1"), amount_eur=Decimal("10"),
        ))
        repo.remove_booking(temp.txn_id, reason="Tippfehler")
        repo.set_watchlist_membership(WatchlistEntry(SHARE_A), enabled=False)
        repo.add_watchlist_entry(WatchlistEntry(SHARE_C, "neu", provisional=False))

    target = tmp_path / "private" / "export.json"
    counts = switch.export_changes_since_switch(path, target, clock=_clock(SWITCH_NOW + timedelta(minutes=5)))
    assert counts == {
        "instrumente": 0,
        "transaktionen": 0,
        "removed_bookings": 1,
        "watchlist": 1,
        "removed_watchlist": 1,
        "kurse_manuell": 0,
    }
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["removed_bookings"][0][0] == "T00002"
    assert data["watchlist"][0][10] == SHARE_C
    assert data["watchlist"][0][11] == "neu"
    assert data["removed_watchlist"][0][10] == SHARE_A

    with pytest.raises(FrozenExportError, match="export_exists"):
        switch.export_changes_since_switch(path, target)

    # Deactivation succeeds after the export.
    info = switch.deactivate(path)
    assert info["active_since"] == "2026-03-28T22:00:00Z"


def test_way_back_with_new_instruments_and_watchlist_entries_has_no_differences(tmp_path: Path) -> None:
    """Instruments first stored after the switch reach the Sheet with their bookings and watchlist rows."""
    path = _journal_with_clean_days(tmp_path)
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    switch.activate(path, clock=_clock(SWITCH_NOW))
    with closing(open_current_journal(path, read_only=False)) as db, db:
        repo = JournalRepository(db)
        for isin, name in ((NEW_BOUGHT, "Synthetic Bought"), (NEW_WATCHED, "Synthetic Watched")):
            repo.add_instrument(InstrumentRecord(
                isin, name, InstrumentType.STOCK, 0, EquityForm.SHARE, category="Core",
                yahoo_symbol="NEW.DE", yahoo_venue="GER", currency="EUR",
            ))
        repo.add_booking(Booking(
            date(2026, 3, 29), NEW_BOUGHT, TransactionKind.BUY, Decimal("2"), amount_eur=Decimal("20"),
        ))
        repo.set_watchlist_membership(WatchlistEntry(NEW_WATCHED, provisional=True), enabled=True)
        repo.set_watchlist_membership(WatchlistEntry(SHARE_C), enabled=True)

    target = tmp_path / "private" / "changes.json"
    counts = switch.export_changes_since_switch(path, target, clock=_clock(SWITCH_NOW))
    assert counts == {
        "instrumente": 2, "transaktionen": 1, "removed_bookings": 0,
        "watchlist": 2, "removed_watchlist": 0, "kurse_manuell": 0,
    }
    exported = json.loads(target.read_text(encoding="utf-8"))
    assert exported["columns"]["instrumente"] == list(INSTRUMENT_COLUMNS)
    switch.deactivate(path)

    sheet = _export()
    for table in ("instrumente", "transaktionen", "watchlist"):
        sheet["tables"][table].extend(exported[table])
    with closing(open_current_journal(path, read_only=False)) as db:
        outcome = compare.compare_frozen_export(
            db, path, sheet, DEPOT_VENUES, day=SWITCH_DAY + timedelta(days=1), clock=_clock(SWITCH_NOW),
        )
    assert (outcome.status, outcome.codes) == ("ok", {})
    assert outcome.imported_new == outcome.imported_changed == 0


def test_changes_export_leaves_internal_ids_out_of_the_sheet_rows(tmp_path: Path) -> None:
    """A watchlist candidate without ISIN keeps its listing, but its database-only ID is not exported."""
    path = _journal_with_clean_days(tmp_path)
    _write_backup_marker(path, SWITCH_NOW - timedelta(hours=1))
    switch.activate(path, clock=_clock(SWITCH_NOW))
    with closing(open_current_journal(path, read_only=False)) as db, db:
        repo = JournalRepository(db)
        added = repo.add_instrument_without_isin(InstrumentRecord("", "Synthetic Candidate", InstrumentType.STOCK, 0))
        repo.set_watchlist_membership(WatchlistEntry(added.isin, provisional=True), enabled=True)
        repo.add_watchlist_candidate_listing(added.isin, ("CAND.DE", "GER", "EUR"))

    target = tmp_path / "private" / "changes.json"
    switch.export_changes_since_switch(path, target, clock=_clock(SWITCH_NOW))
    exported = json.loads(target.read_text(encoding="utf-8"))
    assert exported["instrumente"] == []
    assert exported["watchlist"] == [
        ["Synthetic Candidate", "", "", "", "", "Aktie", "CAND.DE", "GER", "EUR", "", "", ""],
    ]


def test_marker_without_baseline_refuses_export_and_deactivation(tmp_path: Path) -> None:
    """A marker that ``activate`` did not set has no baseline, so no export can claim to be complete."""
    path = _journal_with_clean_days(tmp_path)
    with closing(open_current_journal(path, read_only=False)) as db, db:
        db.execute("INSERT INTO journal_aktiv VALUES (1, '2026-03-28T22:00:00Z')")

    target = tmp_path / "private" / "changes.json"
    with pytest.raises(switch.SwitchError) as exc:
        switch.export_changes_since_switch(path, target)
    assert exc.value.code == "switch_baseline_missing"
    assert not target.exists()
    with pytest.raises(switch.SwitchError) as exc:
        switch.deactivate(path)
    assert exc.value.code == "changes_export_missing"


def test_deactivate_refuses_when_inactive(tmp_path: Path) -> None:
    """Deactivating an inactive database fails cleanly with ``journal_not_active``."""
    path = _journal_with_clean_days(tmp_path)
    with pytest.raises(switch.SwitchError) as exc:
        switch.deactivate(path)
    assert exc.value.code == "journal_not_active"


def test_ac6_every_setting_in_guide_table_exists_in_env_example() -> None:
    """AC6: every environment variable listed in ``docs/JOURNAL_DB.md`` settings table is in ``.env.example``."""
    repo_root = Path(__file__).resolve().parents[1]
    guide = (repo_root / "docs" / "JOURNAL_DB.md").read_text(encoding="utf-8")
    env_example = (repo_root / ".env.example").read_text(encoding="utf-8")

    match = re.search(r"### Einstellungen\s+(.*?)(?:\n### |\n## |\Z)", guide, re.DOTALL)
    assert match is not None, "Missing '### Einstellungen' section in docs/JOURNAL_DB.md"
    section = match.group(1)
    settings = re.findall(r"^\|\s*`([A-Z][A-Z0-9_]*)`\s*\|", section, re.MULTILINE)
    assert len(settings) >= 8

    defined = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", env_example, re.MULTILINE))
    missing = [name for name in settings if name not in defined]
    assert missing == [], f"Settings missing from .env.example: {missing}"


def _open_ro(path: Path) -> sqlite3.Connection:
    """Open ``path`` read-only to assert stored marker state."""
    return open_current_journal(path, read_only=True)
