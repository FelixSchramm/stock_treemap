"""Owner-operated CLI for journal exports, imports, comparisons and recovery."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from decimal import DecimalException
from pathlib import Path

from portfolio_dashboard.backend.settings import (
    load_sheet_source,
    validate_journal_source,
)
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.sheets_adapter import SheetsConfigurationError
from portfolio_dashboard.sheets_session import (
    SheetsCredentialError,
    build_readonly_session,
)

from . import backup, switch
from .compare import read_compare_status
from .database import JournalDbError, configured_journal_path, open_current_journal
from .frozen import (
    FrozenExportError,
    check_export_target,
    load_export,
    read_sheet,
    save_export,
)
from .reconcile import check_report_target, reconcile_frozen, save_report
from .sheet_import import import_frozen


class _Parser(argparse.ArgumentParser):
    """Keep arbitrary arguments out of diagnostics."""

    def error(self, message: str) -> None:
        """Exit with a fixed code even for malformed arguments."""
        self.exit(2, '{"code":"invalid_arguments"}\n')


def _export(path: Path) -> dict:
    """Authorize the owner-operated read before collecting any Sheet cells."""
    target = check_export_target(path)
    validate_journal_source(os.environ)
    source = load_sheet_source(os.environ)
    with closing(build_readonly_session(source.credentials_file)) as session:
        frozen = read_sheet(source, session)
    save_export(target, frozen)
    return {"code": "exported"}


def _backup_after_import(path: Path) -> str:
    """Report backup failures separately from the already committed import."""
    try:
        backup.backup_after_write(path)
    except backup.BackupError as exc:
        return str(exc)
    except (JournalDbError, sqlite3.Error, OSError, RuntimeError, OverflowError):
        return "backup_local_failed"
    return "backup_complete"


def main(argv: list[str] | None = None) -> int:
    """Run one command and only emit counts, table identifiers, row numbers and codes."""
    parser = _Parser(prog="python -m portfolio_dashboard.journal_db", description="Privates Journal verwalten.")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="Sheet-Bereiche einmal in eine private JSON-Datei lesen.")
    export.add_argument("file", type=Path, metavar="DATEI")
    importer = commands.add_parser("import", help="Eingefrorene Datei prüfen und Änderungen zählen.")
    importer.add_argument("file", type=Path, metavar="DATEI")
    importer.add_argument("--apply", action="store_true", help="Geprüfte Änderungen speichern.")
    importer.add_argument("--allow-removals", action="store_true", help="Fehlende Buchungen zur Entfernung vormerken.")
    reconcile = commands.add_parser("reconcile", help="Eingefrorenen Export mit der Datenbank abgleichen.")
    reconcile.add_argument("file", type=Path, metavar="DATEI")
    reconcile.add_argument("--report", type=Path, required=True, metavar="BERICHT", help="Pfad für den privaten Bericht.")
    backup_cmd = commands.add_parser("backup", help="Journaldatenbank verschlüsselt sichern.")
    backup_cmd.add_argument("--pending", action="store_true", help="Ausstehende Sicherungen übertragen.")
    key_cmd = commands.add_parser("backup-key", help="Einen neuen Sicherungsschlüssel anlegen.")
    key_cmd.add_argument("--create", type=Path, required=True, metavar="DATEI")
    restore_cmd = commands.add_parser("restore", help="Eine Sicherung als neue private Datei wiederherstellen.")
    restore_cmd.add_argument("file", type=Path, metavar="DATEI")
    restore_cmd.add_argument("target", type=Path, metavar="ZIEL")
    check_cmd = commands.add_parser("restore-check", help="Wiederherstellung proben und neuere Buchungen zählen.")
    check_cmd.add_argument("file", type=Path, metavar="DATEI")
    commands.add_parser("compare-status", help="Fortschritt des nächtlichen Journalvergleichs anzeigen.")
    commands.add_parser("switch-check", help="Bedingungen für die Umstellung auf die Journaldatenbank prüfen.")
    commands.add_parser("activate", help="Aktiv-Markierung nach bestandener Prüfung setzen.")
    commands.add_parser("deactivate", help="Aktiv-Markierung nach Export aller Änderungen entfernen.")
    changes_cmd = commands.add_parser(
        "changes-since-switch", help="Änderungen seit der Umstellung in eine private Datei (0600) exportieren.",
    )
    changes_cmd.add_argument("file", type=Path, metavar="DATEI")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            print(json.dumps(_export(args.file)))
            return 0
        if args.command == "backup-key":
            backup.create_key(args.create)
            print(json.dumps({"code": "backup_key_created"}))
            return 0
        if args.command == "restore":
            backup.restore(args.file, args.target)
            print(json.dumps({"code": "restored"}))
            return 0
        path = configured_journal_path()
        if path is None:
            raise FrozenExportError("journal_not_configured")
        if args.command == "backup":
            if args.pending:
                backup.send_pending(path)
            else:
                backup.backup_after_write(path)
            print(json.dumps({"code": "backup_complete"}))
            return 0
        if args.command == "restore-check":
            newer = backup.restore_check(args.file, path)
            print(json.dumps({"code": "restore_checked", "newer_bookings": newer}))
            return 0
        if args.command == "compare-status":
            with closing(open_current_journal(path, read_only=True)) as db:
                status = read_compare_status(db)
            print(json.dumps(status.as_dict(), ensure_ascii=False))
            return 0
        if args.command == "switch-check":
            check = switch.switch_check(path)
            print(json.dumps(check.as_dict(), ensure_ascii=False))
            return int(not check.ready)
        if args.command == "activate":
            since = switch.activate(path)
            print(json.dumps({"code": "activated", "active_since": since}))
            return 0
        if args.command == "changes-since-switch":
            counts = switch.export_changes_since_switch(path, args.file)
            print(json.dumps({"code": "changes_exported", "counts": counts}))
            return 0
        if args.command == "deactivate":
            info = switch.deactivate(path)
            print(json.dumps({"code": "deactivated", **info}))
            return 0
        if args.command == "reconcile":
            target = check_report_target(args.report)
            frozen = load_export(args.file)
            with closing(open_current_journal(path, read_only=True)) as db:
                comparison = reconcile_frozen(db, frozen)
            save_report(target, comparison)
            print(json.dumps(comparison.summary()))
            return int(bool(comparison.differences))
        frozen = load_export(args.file)
        with closing(open_current_journal(path, read_only=not args.apply)) as db:
            report = import_frozen(db, frozen, apply=args.apply, allow_removals=args.allow_removals)
            written = db.total_changes
        result = report.as_dict()
        if written:
            result["backup"] = _backup_after_import(path)
        print(json.dumps(result))
        return int(bool(report.rejected))
    except switch.SwitchError as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False))
        return 1
    except (FrozenExportError, backup.BackupError) as exc:
        code = str(exc)
    except (ConfigurationError, SheetsConfigurationError, SheetsCredentialError):
        code = "sheet_configuration"
    except (JournalDbError, sqlite3.Error):
        code = "journal_unavailable"
    except OSError:
        code = "file_unavailable"
    except (ValueError, DecimalException, RecursionError):
        code = "invalid_export"
    print(json.dumps({"code": code}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
