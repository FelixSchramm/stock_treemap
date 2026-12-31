"""Command line entry point for the headless portfolio backend."""

import argparse
import json
import logging
import os
import signal
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from portfolio_dashboard.analysis_report_capture import (
    load_report_store,
    recover_unarchived_assessments,
)
from portfolio_dashboard.analysis_report_store import ReportStoreError
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.fundamentals_config import FundamentalsConfigError
from portfolio_dashboard.watchlist_sync import (
    DEFAULT_DRAIN_LIMIT,
    cancel_watchlist_intent,
    default_forbidden_roots,
    drain_from_environ,
    get_watchlist_sync_status,
    retry_watchlist_intent,
)
from portfolio_dashboard.watchlist_writer import SheetsWriterCredentialError

from . import alerts, store
from .adhoc import AdhocStore
from .adhoc_facts import run_facts
from .adhoc_llm import run_assessments
from .daily import run_daily
from .export import export_demo, export_from_path
from .fundamentals_drafts import (
    FundamentalsDraftsError,
    load_fundamentals_file_setting,
    write_fundamentals_drafts,
)
from .live import LiveTimeout, run_live
from .metrics import format_summary, parse_utc_timestamp, read_summary_from_path
from .r2 import load_publisher, publish_from_path
from .requests import run_poll
from .settings import load_db_path, load_settings
from .verify import verify_directory, verify_r2

_LIVE_TIMEOUT_SECONDS = 240


def _live_timeout(_signum, _frame) -> None:
    """Interrupt the live command when its wall-clock budget expires."""
    raise LiveTimeout


def _publish_live(db, db_path, export) -> None:
    """Load R2 settings only when there is a live result to publish."""
    load_publisher().publish_live(db, db_path, export)


def _live_command() -> int:
    """Run the live command within its wall-clock budget and report sanitized errors."""
    handler = signal.signal(signal.SIGALRM, _live_timeout)
    signal.alarm(_LIVE_TIMEOUT_SECONDS)
    try:
        run = run_live(load_db_path(), publish=_publish_live)
    except LiveTimeout:
        print("Zeitlimit für den Live-Lauf erreicht.", file=sys.stderr)
        return 1
    except ConfigurationError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        print("Live-Lauf konnte nicht gestartet werden.", file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)
    if run is not None and run.error:
        print(run.error, file=sys.stderr)
    return int(run is not None and run.status == "failed")


def _adhoc_command() -> int:
    """Process the open ad-hoc requests once; needs neither database, Sheet nor R2 settings."""
    inputs = os.environ.get("DEPOT_INPUTS_DIR", "").strip()
    if os.environ.get("ADHOC_ENABLED", "").strip() != "1" or not inputs:
        print("Ad-hoc-Analyse ist nicht aktiviert: ADHOC_ENABLED=1 und DEPOT_INPUTS_DIR setzen.", file=sys.stderr)
        return 1
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if user_agent.startswith("<") or user_agent == "CHANGE_ME":
        print("Konfiguration ungültig: SEC_USER_AGENT.", file=sys.stderr)
        return 1
    adhoc_store = AdhocStore(Path(inputs))
    try:
        inputs_root = Path(inputs).expanduser().resolve()
        report_store = load_report_store(os.environ, forbidden_roots=(inputs_root,))
        if report_store is not None:
            # Recover unexpired unarchived completions before ``run_facts`` calls ``cleanup()``.
            recover_unarchived_assessments(adhoc_store, report_store)
        run_facts(adhoc_store, sec_user_agent=user_agent or None)
        # Without ADHOC_LLM_ENABLED=1 this only reports that the model is off.
        # Recovery already ran above in this pass, so do not burn a second retry attempt.
        run_assessments(adhoc_store, os.environ, report_store=report_store, recover=False)
        if report_store is not None:
            # One bounded drain outside ``llm.lock`` and ``archive.lock``;
            # failures pause durably without failing completed assessments.
            try:
                drain_from_environ(os.environ, forbidden_roots=(inputs_root,))
            except (ConfigurationError, ReportStoreError, SheetsWriterCredentialError):
                pass
    except ReportStoreError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError):
        print("Ad-hoc-Aufträge konnten nicht verarbeitet werden.", file=sys.stderr)
        return 1
    return 0


def _fundamentals_drafts_command(out_path: Path) -> int:
    """Create owner-completable mapping drafts without printing portfolio identifiers."""
    try:
        count = write_fundamentals_drafts(
            load_db_path(),
            out_path,
            fundamentals_file=load_fundamentals_file_setting(),
        )
    except FileExistsError:
        print("Die Ausgabedatei existiert bereits und wird nicht überschrieben.", file=sys.stderr)
        return 1
    except (ConfigurationError, FundamentalsConfigError, FundamentalsDraftsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError):
        print("Entwürfe für die Fundamentaldaten-Zuordnung konnten nicht erstellt werden.", file=sys.stderr)
        return 1
    print("1 Entwurf erstellt." if count == 1 else f"{count} Entwürfe erstellt.")
    return 0


def _watchlist_sync_command(
    *,
    status_only: bool = False,
    retry_id: str | None = None,
    cancel_id: str | None = None,
    limit: int = DEFAULT_DRAIN_LIMIT,
) -> int:
    """Service the watchlist outbox independently of model, depot and R2 settings."""
    try:
        roots = default_forbidden_roots(os.environ)
        if status_only or retry_id is not None or cancel_id is not None:
            report_store = load_report_store(os.environ, forbidden_roots=roots)
            if report_store is None:
                print("Watchlist-Synchronisation ist nicht aktiviert.", file=sys.stderr)
                return 1
            if retry_id is not None:
                intent = retry_watchlist_intent(report_store, retry_id)
                print(json.dumps({"intent_id": intent.intent_id, "status": intent.status.value}, sort_keys=True))
                return 0
            if cancel_id is not None:
                intent = cancel_watchlist_intent(report_store, cancel_id)
                print(json.dumps({"intent_id": intent.intent_id, "status": intent.status.value}, sort_keys=True))
                return 0
            summary = get_watchlist_sync_status(report_store, limit=limit)
            print(json.dumps(summary.to_dict(), sort_keys=True))
            return 0
        result = drain_from_environ(os.environ, forbidden_roots=roots, limit=limit)
        print(json.dumps(result.to_dict(), sort_keys=True))
        return 0 if result.status in ("ok", "busy") else 1
    except (ConfigurationError, ReportStoreError, SheetsWriterCredentialError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError):
        print("Watchlist-Synchronisation konnte nicht ausgeführt werden.", file=sys.stderr)
        return 1


def _positive_limit(text: str) -> int:
    """Require a positive integer for the company limit."""
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("--limit muss eine positive ganze Zahl sein.")
    return number


def main(argv: list[str] | None = None) -> int:
    """Run the requested backend command and return its process exit code."""
    parser = argparse.ArgumentParser(prog="python -m portfolio_dashboard.backend")
    commands = parser.add_subparsers(dest="command", required=True)
    daily = commands.add_parser("daily", help="Tagesstand aktualisieren")
    daily.add_argument(
        "step", nargs="?",
        choices=(
            "depot-watchlist", "depot-performance", "depot-risk", "valuation",
            "analysis-data", "analysis-results", "markets",
        ),
    )
    daily.add_argument("--only", metavar="UNTERNEHMENSSCHLÜSSEL", help="Analyse auf ein Unternehmen begrenzen")
    daily.add_argument("--limit", type=_positive_limit, metavar="N", help="Analyse auf N Unternehmen begrenzen")
    export = commands.add_parser("export", help="Snapshot in ein Verzeichnis exportieren")
    target = export.add_mutually_exclusive_group(required=True)
    target.add_argument("--dir", type=Path, metavar="PFAD", help="Zielverzeichnis für den Snapshot")
    target.add_argument("--demo", type=Path, metavar="PFAD", help="Synthetischen Demo-Snapshot erzeugen")
    commands.add_parser("publish", help="Snapshot veröffentlichen und Hauptdatenbank sichern")
    verify = commands.add_parser("verify", help="Veröffentlichten Snapshot prüfen")
    verify.add_argument("--dir", type=Path, metavar="PFAD", help="Lokales Snapshot-Verzeichnis statt R2 prüfen")
    commands.add_parser("live", help="Kurse während der Handelszeiten aktualisieren")
    commands.add_parser("poll", help="Aktualisierungsaufträge verarbeiten")
    commands.add_parser("adhoc", help="Offene Ad-hoc-Aufträge einmal verarbeiten")
    wsync = commands.add_parser(
        "watchlist-sync",
        help="Watchlist-Ausgangswarteschlange unabhängig vom Modell abarbeiten",
    )
    wsync_action = wsync.add_mutually_exclusive_group()
    wsync_action.add_argument(
        "--status", action="store_true", help="Kompakten Status ohne Schreibversuch anzeigen"
    )
    wsync_action.add_argument(
        "--retry", metavar="INTENT_ID", help="Pausierten Auftrag erneut zur Live-Prüfung einreihen"
    )
    wsync_action.add_argument(
        "--cancel", metavar="INTENT_ID", help="Noch nicht abgesendeten Auftrag abbrechen"
    )
    wsync.add_argument(
        "--limit",
        type=_positive_limit,
        default=DEFAULT_DRAIN_LIMIT,
        metavar="N",
        help="Maximale Anzahl Aufträge in diesem Lauf",
    )
    drafts = commands.add_parser(
        "fundamentals-drafts", help="Entwürfe für die Fundamentaldaten-Zuordnung erstellen",
    )
    drafts.add_argument("--out", required=True, type=Path, metavar="PFAD", help="Neue Zieldatei für die TOML-Entwürfe")
    metrics = commands.add_parser("metrics", help="Laufzeiten, Ausfallraten und Wartezeiten zusammenfassen")
    metrics.add_argument("--since", required=True, metavar="ISO", help="Inklusiver Startzeitpunkt mit Zeitzone")
    metrics.add_argument("--until", required=True, metavar="ISO", help="Exklusiver Endzeitpunkt mit Zeitzone")
    metrics.add_argument("--json", action="store_true", help="Zusammenfassung als JSON ausgeben")
    alert = commands.add_parser("alert", help="Betriebswarnung über Telegram senden")
    alert.add_argument("kind", choices=("update-failed",), help="Art der Warnung")
    args = parser.parse_args(argv)

    if args.command == "alert":
        try:
            raw_db = os.environ.get("DEPOT_DB_PATH", "").strip()
            db_path = Path(raw_db).expanduser().resolve() if raw_db and not raw_db.startswith("<") and raw_db != "CHANGE_ME" else None
            when = datetime.now(UTC)
            if db_path is not None and db_path.is_file():
                with closing(store.open_store(db_path)) as db:
                    alerts.notify_update_failed(db, when)
            else:
                alerts.notify_update_failed(None, when)
            return 0
        except (OSError, sqlite3.Error, ValueError):
            print("Warnung konnte nicht gesendet werden.", file=sys.stderr)
            return 1

    if args.command == "live":
        return _live_command()

    if args.command == "adhoc":
        return _adhoc_command()

    if args.command == "watchlist-sync":
        return _watchlist_sync_command(
            status_only=args.status,
            retry_id=args.retry,
            cancel_id=args.cancel,
            limit=args.limit,
        )

    if args.command == "fundamentals-drafts":
        return _fundamentals_drafts_command(args.out)

    if args.command == "metrics":
        since = parse_utc_timestamp(args.since)
        until = parse_utc_timestamp(args.until)
        if since is None or until is None or since >= until:
            print("Zeitfenster ungültig: --since und --until brauchen ISO-Zeitpunkte mit Zeitzone und since < until.", file=sys.stderr)
            return 1
        try:
            summary = read_summary_from_path(load_db_path(), since, until)
        except ConfigurationError as exc:
            print(exc, file=sys.stderr)
            return 1
        except (FileNotFoundError, OSError, sqlite3.Error, ValueError):
            print("Kennzahlen konnten nicht gelesen werden.", file=sys.stderr)
            return 1
        print(json.dumps(summary, sort_keys=True) if args.json else format_summary(summary))
        return 0

    if args.command == "poll":
        try:
            inputs = os.environ.get("DEPOT_INPUTS_DIR", "").strip()
            return run_poll(load_db_path(), Path(inputs).expanduser() if inputs else None)
        except ConfigurationError as exc:
            print(exc, file=sys.stderr)
        except (BotoCoreError, ClientError, OSError, RuntimeError, sqlite3.Error, ValueError):
            print("Aktualisierungsaufträge konnten nicht verarbeitet werden.", file=sys.stderr)
        return 1

    if args.command == "export":
        try:
            if args.demo is not None:
                export_demo(args.demo)
            else:
                export_from_path(load_db_path(), args.dir)
        except (ConfigurationError, TimeoutError) as exc:
            print(exc, file=sys.stderr)
            return 1
        except (OSError, RuntimeError, sqlite3.Error, ValueError):
            print("Snapshot-Export fehlgeschlagen.", file=sys.stderr)
            return 1
        return 0

    if args.command == "publish":
        try:
            publish_from_path(load_db_path())
        except (ConfigurationError, TimeoutError) as exc:
            print(exc, file=sys.stderr)
            return 1
        except (BotoCoreError, ClientError, OSError, RuntimeError, sqlite3.Error, ValueError):
            print("Snapshot-Veröffentlichung oder Sicherung fehlgeschlagen.", file=sys.stderr)
            return 1
        return 0

    if args.command == "verify":
        try:
            if args.dir is not None:
                result = verify_directory(args.dir)
            else:
                publisher = load_publisher()
                result = verify_r2(publisher.client, publisher.bucket)
        except ConfigurationError as exc:
            print(exc, file=sys.stderr)
            return 1
        except (BotoCoreError, ClientError, OSError, ValueError):
            print("Snapshot-Prüfung konnte nicht durchgeführt werden.", file=sys.stderr)
            return 1
        print(result.format_summary(), file=sys.stdout if result.ok else sys.stderr)
        return 0 if result.ok else 1

    try:
        settings = load_settings()
        publish = load_publisher().publish if args.step is None else None
        run = run_daily(settings, step=args.step, only=args.only, limit=args.limit, publish=publish)
    except (ConfigurationError, TimeoutError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (BotoCoreError, ClientError, OSError, RuntimeError, sqlite3.Error, ValueError):
        print("Tageslauf konnte nicht gestartet werden.", file=sys.stderr)
        return 1
    if run.error:
        print(run.error, file=sys.stderr)
    return 1 if run.status == "failed" else 0


if __name__ == "__main__":
    # Provider diagnostics can contain portfolio symbols and raw responses.
    logging.getLogger("yfinance").disabled = True
    logging.getLogger("portfolio_dashboard.backend.analysis_data").setLevel(logging.INFO)
    logging.getLogger("portfolio_dashboard.backend.metrics").setLevel(logging.INFO)
    logging.getLogger("portfolio_dashboard.backend.r2").setLevel(logging.INFO)
    logging.basicConfig(level=logging.WARNING)
    sys.exit(main())
