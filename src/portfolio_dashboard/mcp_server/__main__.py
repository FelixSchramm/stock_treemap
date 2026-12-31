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

import uvicorn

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


def main(argv: Sequence[str] | None = None) -> None:
    """Start uvicorn on ``127.0.0.1`` until the process stops.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    """
    try:
        source, settings = resolve_runtime(argv, os.environ)
    except ConfigurationError as exc:
        raise SystemExit(str(exc)) from None
    journal_reader = (
        demo_journal_result if source.name == "demo" else _build_sheet_journal_reader(os.environ)
    )
    app = create_mcp_app(source, settings, journal_reader=journal_reader)
    # Keep proxy headers off and omit access logs so headers, paths and client IPs stay out of logs.
    uvicorn.run(app, host=LISTEN_HOST, port=settings.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
