"""Owner-operated CLI for private journal exports, imports and comparisons."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from decimal import DecimalException
from pathlib import Path

from portfolio_dashboard.backend.settings import load_sheet_source
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.sheets_adapter import SheetsConfigurationError
from portfolio_dashboard.sheets_session import (
    SheetsCredentialError,
    build_readonly_session,
)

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
    source = load_sheet_source(os.environ)
    with closing(build_readonly_session(source.credentials_file)) as session:
        frozen = read_sheet(source, session)
    save_export(target, frozen)
    return {"code": "exported"}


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
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            print(json.dumps(_export(args.file)))
            return 0
        path = configured_journal_path()
        if path is None:
            raise FrozenExportError("journal_not_configured")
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
        print(json.dumps(report.as_dict()))
        return int(bool(report.rejected))
    except FrozenExportError as exc:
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
