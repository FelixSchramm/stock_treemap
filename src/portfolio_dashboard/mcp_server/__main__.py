"""Run the private MCP service with uvicorn: ``python -m portfolio_dashboard.mcp_server [--demo]``.

Always binds ``127.0.0.1`` and serves only ``/mcp`` (stateless Streamable HTTP,
JSON responses). Requires ``MCP_ENABLED=1``, ``MCP_TOKEN`` (>= 32 printable
ASCII characters) and ``MCP_PUBLIC_HOST``; ``MCP_PORT`` defaults to ``8012``.
"""

from __future__ import annotations

import argparse
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path

import uvicorn

from portfolio_dashboard.analysis_report_store import (
    AnalysisReportRepository,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.backend.adhoc import AdhocStore
from portfolio_dashboard.backend.depot_performance import demo_journal_result
from portfolio_dashboard.backend.settings import load_sheet_source
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.mcp_server.server import (
    LISTEN_HOST,
    McpSettings,
    create_mcp_app,
    load_settings,
)
from portfolio_dashboard.mcp_server.value_facts import FreshLoadService
from portfolio_dashboard.sheets_adapter import JournalReadResult, JournalSheetsReader
from portfolio_dashboard.sheets_session import build_readonly_session
from portfolio_dashboard.snapshot_source import SnapshotSource


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command line arguments for the MCP service.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    :return: Parsed namespace with ``demo`` boolean.
    """
    parser = argparse.ArgumentParser(
        prog="python -m portfolio_dashboard.mcp_server",
        description="Privaten Lese-MCP-Dienst auf 127.0.0.1 starten.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="mitgelieferten synthetischen Snapshot ausliefern",
    )
    return parser.parse_args(argv)


def resolve_runtime(
    argv: Sequence[str] | None,
    environ: Mapping[str, str],
) -> tuple[SnapshotSource, McpSettings]:
    """Validate MCP settings and resolve the snapshot source without leaking values.

    :param argv: Command line arguments without program name.
    :param environ: Process environment mapping.
    :return: Snapshot source and validated ``McpSettings``.
    :raises ConfigurationError: With a German message containing no configuration value.
    """
    args = parse_args(argv)
    settings = load_settings(environ)
    if args.demo:
        return SnapshotSource.from_demo(), settings
    snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if not snapshot_dir:
        raise ConfigurationError("MCP-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR (oder --demo).")
    return SnapshotSource.from_dir(snapshot_dir), settings


def _build_sheet_journal_reader(
    environ: Mapping[str, str],
) -> Callable[[datetime], JournalReadResult] | None:
    """Create a lazy read-only Sheet journal reader, returning ``None`` when unconfigured.

    Missing or unreadable Sheet credentials never block startup; only
    ``list_transactions`` reports the failure while snapshot tools keep working.
    """
    if not environ.get("PORTFOLIO_SHEET_ID", "").strip() or not environ.get(
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE", ""
    ).strip():
        return None
    try:
        source = load_sheet_source(environ)
    except ConfigurationError:
        return None
    lock = threading.Lock()
    reader: JournalSheetsReader | None = None

    def read(attempted_at: datetime) -> JournalReadResult:
        """Build the authorized readonly session lazily and fetch the journal once."""
        nonlocal reader
        with lock:
            if reader is None:
                session = build_readonly_session(source.credentials_file)
                reader = JournalSheetsReader(source, session, DEPOT_VENUES)
            current = reader
        return current.read(attempted_at=attempted_at)

    return read


def _build_report_store(environ: Mapping[str, str]) -> AnalysisReportRepository | None:
    """Configure a read-only report archive handle, returning ``None`` when unconfigured.

    Never creates directories or database files; missing archives return a German
    hint from the report tools while all other tools keep working.
    """
    if environ.get("REPORTS_ENABLED", "").strip() == "0":
        return None
    raw_dir = environ.get("REPORTS_DIR", "").strip()
    if not raw_dir:
        return None
    path = Path(raw_dir)
    if not path.is_absolute():
        return None
    forbidden_roots: list[Path] = []
    snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if snapshot_dir:
        snapshot_path = Path(snapshot_dir)
        if snapshot_path.is_absolute():
            forbidden_roots.append(snapshot_path)
    return SqliteAnalysisReportStore(path, forbidden_roots=tuple(forbidden_roots))


def _build_master_db_path(environ: Mapping[str, str]) -> Path | None:
    """Return the configured master database path or ``None`` when unset."""
    raw = environ.get("DEPOT_DB_PATH", "").strip()
    if not raw or raw.startswith("<") or raw == "CHANGE_ME":
        return None
    return Path(raw).expanduser().resolve()


def _build_fresh_load_service(environ: Mapping[str, str]) -> FreshLoadService | None:
    """Configure the single-worker fresh-load queue from ``DEPOT_INPUTS_DIR`` when set."""
    raw_inputs = environ.get("DEPOT_INPUTS_DIR", "").strip()
    if not raw_inputs or raw_inputs.startswith("<") or raw_inputs == "CHANGE_ME":
        return None
    sec_user_agent = environ.get("SEC_USER_AGENT", "").strip() or None
    return FreshLoadService(AdhocStore(Path(raw_inputs)), sec_user_agent=sec_user_agent)


def main(argv: Sequence[str] | None = None) -> None:
    """Start uvicorn on ``127.0.0.1`` until the process stops.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    """
    try:
        source, settings = resolve_runtime(argv, os.environ)
    except ConfigurationError as exc:
        raise SystemExit(str(exc)) from None
    is_demo = source.name == "demo"
    journal_reader = demo_journal_result if is_demo else _build_sheet_journal_reader(os.environ)
    report_store = None if is_demo else _build_report_store(os.environ)
    master_db_path = None if is_demo else _build_master_db_path(os.environ)
    fresh_load_service = None if is_demo else _build_fresh_load_service(os.environ)
    app = create_mcp_app(
        source,
        settings,
        journal_reader=journal_reader,
        report_store=report_store,
        master_db_path=master_db_path,
        fresh_load_service=fresh_load_service,
    )
    # Keep proxy headers off and omit access logs so headers, paths and client IPs stay out of logs.
    uvicorn.run(app, host=LISTEN_HOST, port=settings.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
