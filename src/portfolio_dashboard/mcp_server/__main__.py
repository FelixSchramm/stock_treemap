"""Run the private MCP service with uvicorn: ``python -m portfolio_dashboard.mcp_server [--demo]``.

Always binds ``127.0.0.1`` and serves only ``/mcp`` (stateless Streamable HTTP,
JSON responses). Requires ``MCP_ENABLED=1``, ``MCP_TOKEN`` (>= 32 printable
ASCII characters) and ``MCP_PUBLIC_HOST``; ``MCP_PORT`` defaults to ``8012``.
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path

import uvicorn

from portfolio_dashboard.analysis_report_store import (
    AnalysisReportRepository,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.backend.adhoc import AdhocStore
from portfolio_dashboard.backend.depot_performance import demo_journal_result
from portfolio_dashboard.backend.settings import (
    load_sheet_source,
    validate_journal_source,
)
from portfolio_dashboard.config import ConfigurationError, SourceKind
from portfolio_dashboard.journal_db.compare import (
    is_compare_enabled,
    read_compare_status,
)
from portfolio_dashboard.journal_db.database import (
    JournalDbError,
    configured_journal_path,
    open_current_journal,
)
from portfolio_dashboard.journal_db.sheet_copy import (
    CopyOutcome,
    is_sheet_copy_enabled,
    run_sheet_copy,
    snapshot_copy_environ,
)
from portfolio_dashboard.journal_layout import (
    JournalLayoutError,
    load_journal_layout,
)
from portfolio_dashboard.journal_source import (
    DatabaseJournalSource,
    JournalSource,
    SheetsJournalSource,
    journal_source_label,
)
from portfolio_dashboard.journal_writer import (
    JournalChangeLogError,
    JournalWriteGrant,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    load_journal_writer_config,
)
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.mcp_server.booking_tools import (
    BOOKING_MISCONFIGURED_MESSAGE,
    BookingService,
)
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.mcp_server.journal_db_watchlist import (
    DatabaseWatchlistChangeService,
)
from portfolio_dashboard.mcp_server.server import (
    LISTEN_HOST,
    McpSettings,
    create_mcp_app,
    load_settings,
)
from portfolio_dashboard.mcp_server.value_facts import FreshLoadService
from portfolio_dashboard.mcp_server.watchlist_tools import (
    WATCHLIST_MISCONFIGURED_MESSAGE,
    WatchlistChangeService,
)
from portfolio_dashboard.request_client import LocalRequestClient
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.sheets_session import build_readonly_session
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    SheetsWatchlistMembershipWriter,
    SheetsWriterCredentialError,
    SqliteTupleAssociationStore,
    TupleAssociationError,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    build_writer_session,
)

logger = logging.getLogger(__name__)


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
    validate_journal_source(environ)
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
    reader: JournalSource | None = None

    def read(attempted_at: datetime) -> JournalReadResult:
        """Build the authorized readonly session lazily and fetch the journal once."""
        nonlocal reader
        with lock:
            if reader is None:
                session = build_readonly_session(source.credentials_file)
                reader = SheetsJournalSource(source, session, DEPOT_VENUES)
            current = reader
        return current.read_journal(attempted_at)

    return read


def _build_journal_reader(
    environ: Mapping[str, str],
) -> Callable[[datetime], JournalReadResult] | None:
    """Build the journal reader for the validated ``PORTFOLIO_SOURCE``.

    With ``journal_db``, no Google session is built and Sheet settings may be missing.
    """
    if validate_journal_source(environ) is SourceKind.JOURNAL_DB:
        db_file = environ["JOURNAL_DB_FILE"].strip()
        return DatabaseJournalSource(Path(db_file), DEPOT_VENUES).read_journal
    return _build_sheet_journal_reader(environ)


def _build_journal_compare_status_provider(
    environ: Mapping[str, str],
) -> Callable[[], dict[str, object]] | None:
    """Read nightly comparison progress when ``JOURNAL_DB_FILE`` and compare mode are active."""
    path = configured_journal_path(environ)
    if path is None or not is_compare_enabled(environ):
        return None

    def read() -> dict[str, object]:
        """Return sanitized comparison counts and codes without leaking paths or values."""
        try:
            with closing(open_current_journal(path, read_only=True)) as db:
                return read_compare_status(db).as_dict()
        except (JournalDbError, sqlite3.Error, ValueError):
            return {"available": False, "code": "journal_unavailable"}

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


def _build_refresh_client(environ: Mapping[str, str]) -> LocalRequestClient | None:
    """Configure the local refresh request queue when inputs and snapshot dirs are set."""
    raw_inputs = environ.get("DEPOT_INPUTS_DIR", "").strip()
    raw_snapshot = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if (
        not raw_inputs
        or raw_inputs.startswith("<")
        or raw_inputs == "CHANGE_ME"
        or not raw_snapshot
        or raw_snapshot.startswith("<")
        or raw_snapshot == "CHANGE_ME"
    ):
        return None
    return LocalRequestClient(Path(raw_inputs), Path(raw_snapshot))


def _build_sheet_copy_runner(
    environ: Mapping[str, str],
    journal_path: Path,
) -> Callable[[], CopyOutcome] | None:
    """Build the opt-in Sheet copy callback when ``JOURNAL_SHEET_COPY_ENABLED=1``."""
    if not is_sheet_copy_enabled(environ):
        return None
    if validate_journal_source(environ) is not SourceKind.JOURNAL_DB:
        return None
    env_snapshot = snapshot_copy_environ(environ)

    def run() -> CopyOutcome:
        """Update the three read-only Sheet copy tabs from the active database."""
        return run_sheet_copy(
            journal_path, env_snapshot, session_factory=build_writer_session,
        )

    return run


def _build_booking_service(
    environ: Mapping[str, str],
    journal_reader: Callable[[datetime], JournalReadResult] | None,
    *,
    refresh_client: LocalRequestClient | None = None,
) -> BookingService | DatabaseBookingService | None:
    """Configure the opt-in booking service when ``JOURNAL_WRITES_ENABLED=1``.

    Returns ``None`` when the switch is off. Fails closed (never crashing the
    read-only MCP service and never inventing an owner identity) when enabled
    with missing or invalid writer, change-log or owner-binding configuration.
    ``JOURNAL_LAYOUT_FILE`` optionally names the private tab layout; an invalid
    file disables only the bookings and reports its German reason.
    """
    if environ.get("JOURNAL_WRITES_ENABLED", "").strip() != "1":
        return None
    source_kind = validate_journal_source(environ)
    if source_kind is SourceKind.JOURNAL_DB:
        journal_path = Path(environ["JOURNAL_DB_FILE"].strip())
        return DatabaseBookingService(
            journal_path,
            source=source_kind,
            writes_enabled=True,
            refresh_client=refresh_client,
            sheet_copy_runner=_build_sheet_copy_runner(environ, journal_path),
        )
    if journal_reader is None:
        return BookingService(
            writer=None,
            journal_reader=None,
            disabled_reason=BOOKING_MISCONFIGURED_MESSAGE,
        )
    forbidden_roots: list[Path] = []
    snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if snapshot_dir:
        snapshot_path = Path(snapshot_dir)
        if snapshot_path.is_absolute():
            forbidden_roots.append(snapshot_path)
    try:
        layout_file = environ.get("JOURNAL_LAYOUT_FILE", "").strip()
        config = load_journal_writer_config(
            environ,
            tab_policies=(
                load_journal_layout(layout_file, forbidden_roots=forbidden_roots)
                if layout_file
                else None
            ),
        )
        if not config.enabled or config.expected_owner_ref is None or config.spreadsheet_id is None:
            return BookingService(
                writer=None,
                journal_reader=None,
                disabled_reason=BOOKING_MISCONFIGURED_MESSAGE,
            )
        raw_log_dir = environ.get("JOURNAL_CHANGE_LOG_DIR", "").strip()
        if not raw_log_dir or raw_log_dir.startswith("<") or raw_log_dir == "CHANGE_ME":
            return BookingService(
                writer=None,
                journal_reader=None,
                disabled_reason=BOOKING_MISCONFIGURED_MESSAGE,
            )
        log_dir = Path(raw_log_dir)
        if not log_dir.is_absolute():
            return BookingService(
                writer=None,
                journal_reader=None,
                disabled_reason=BOOKING_MISCONFIGURED_MESSAGE,
            )
        change_log = SqliteJournalChangeLog(log_dir, forbidden_roots=tuple(forbidden_roots))
        writer_creds = (
            environ.get("JOURNAL_WRITER_CREDENTIALS_FILE", "").strip()
            or environ.get("WATCHLIST_WRITER_CREDENTIALS_FILE", "").strip()
        )
        reader_creds = environ.get("PORTFOLIO_SHEETS_CREDENTIALS_FILE", "").strip() or None
        session = build_writer_session(
            writer_creds,
            enabled=True,
            readonly_credentials_file=reader_creds,
        )
    except (ConfigurationError, JournalChangeLogError, SheetsWriterCredentialError) as exc:
        logger.warning("booking_service_disabled type=%s", type(exc).__name__)
        return BookingService(
            writer=None,
            journal_reader=None,
            disabled_reason=(
                str(exc)
                if isinstance(exc, JournalLayoutError)
                else BOOKING_MISCONFIGURED_MESSAGE
            ),
        )
    owner_ref = config.expected_owner_ref
    spreadsheet_id = config.spreadsheet_id
    db_file = environ.get("JOURNAL_DB_FILE", "").strip()
    writer = SheetsJournalWriter(
        config, session, change_log=change_log, journal_db_path=Path(db_file) if db_file else None,
    )

    def grant_factory(change_id: str, tool: str, granted_at: datetime) -> JournalWriteGrant:
        """Bind each booking write strictly to configured owner, workbook and tool."""
        return JournalWriteGrant(
            owner_ref=owner_ref,
            spreadsheet_id=spreadsheet_id,
            change_id=change_id,
            tool=tool,
            granted_at=granted_at,
        )

    return BookingService(
        writer=writer,
        journal_reader=journal_reader,
        grant_factory=grant_factory,
        change_log=change_log,
        refresh_client=refresh_client,
    )


def _build_watchlist_change_service(
    environ: Mapping[str, str],
) -> WatchlistChangeService | DatabaseWatchlistChangeService | None:
    """Configure opt-in Watchlist change tools when ``JOURNAL_WRITES_ENABLED=1``.

    Returns ``None`` when the switch is off. Fails closed without crashing the
    read-only MCP service when the Watchlist range, writer credentials,
    owner binding or change-log directory are missing or invalid.
    """
    if environ.get("JOURNAL_WRITES_ENABLED", "").strip() != "1":
        return None
    source_kind = validate_journal_source(environ)
    if source_kind is SourceKind.JOURNAL_DB:
        return DatabaseWatchlistChangeService(
            Path(environ["JOURNAL_DB_FILE"].strip()),
            allow_new=environ.get("WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS", "").strip() == "1",
        )
    raw_range = environ.get("PORTFOLIO_WATCHLIST_RANGE", "").strip()
    if not raw_range or raw_range.startswith("<") or raw_range == "CHANGE_ME":
        return WatchlistChangeService(
            writer=None,
            change_log=None,
            enabled=False,
            disabled_reason=WATCHLIST_MISCONFIGURED_MESSAGE,
        )
    try:
        jconfig = load_journal_writer_config(environ)
        if not jconfig.enabled or jconfig.expected_owner_ref is None or jconfig.spreadsheet_id is None:
            return WatchlistChangeService(
                writer=None,
                change_log=None,
                enabled=False,
                disabled_reason=WATCHLIST_MISCONFIGURED_MESSAGE,
            )
        raw_log_dir = environ.get("JOURNAL_CHANGE_LOG_DIR", "").strip()
        if not raw_log_dir or raw_log_dir.startswith("<") or raw_log_dir == "CHANGE_ME":
            return WatchlistChangeService(
                writer=None,
                change_log=None,
                enabled=False,
                disabled_reason=WATCHLIST_MISCONFIGURED_MESSAGE,
            )
        log_dir = Path(raw_log_dir)
        if not log_dir.is_absolute():
            return WatchlistChangeService(
                writer=None,
                change_log=None,
                enabled=False,
                disabled_reason=WATCHLIST_MISCONFIGURED_MESSAGE,
            )
        forbidden_roots: list[Path] = []
        snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
        if snapshot_dir:
            snapshot_path = Path(snapshot_dir)
            if snapshot_path.is_absolute():
                forbidden_roots.append(snapshot_path)
        allow_new_instruments = (
            environ.get("WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS", "").strip() == "1"
        )
        wl_config = WatchlistWriterConfig(
            enabled=True,
            spreadsheet_id=jconfig.spreadsheet_id,
            watchlist_range=raw_range,
            expected_owner_ref=jconfig.expected_owner_ref,
            allow_new_instruments=allow_new_instruments,
        )
        change_log = SqliteJournalChangeLog(log_dir, forbidden_roots=tuple(forbidden_roots))
        associations = SqliteTupleAssociationStore(
            log_dir, forbidden_roots=tuple(forbidden_roots)
        )
        writer_creds = (
            environ.get("JOURNAL_WRITER_CREDENTIALS_FILE", "").strip()
            or environ.get("WATCHLIST_WRITER_CREDENTIALS_FILE", "").strip()
        )
        reader_creds = environ.get("PORTFOLIO_SHEETS_CREDENTIALS_FILE", "").strip() or None
        session = build_writer_session(
            writer_creds,
            enabled=True,
            readonly_credentials_file=reader_creds,
        )
    except (
        ConfigurationError,
        JournalChangeLogError,
        SheetsWriterCredentialError,
        TupleAssociationError,
    ) as exc:
        logger.warning("watchlist_change_service_disabled type=%s", type(exc).__name__)
        return WatchlistChangeService(
            writer=None,
            change_log=None,
            enabled=False,
            disabled_reason=WATCHLIST_MISCONFIGURED_MESSAGE,
        )

    owner_ref = jconfig.expected_owner_ref
    spreadsheet_id = jconfig.spreadsheet_id
    db_file = environ.get("JOURNAL_DB_FILE", "").strip()
    writer = SheetsWatchlistMembershipWriter(
        wl_config, session, association_store=associations, journal_db_path=Path(db_file) if db_file else None,
    )

    def grant_factory(
        change_id: str, granted_at: datetime, allow_new_instrument: bool
    ) -> WatchlistWriteGrant:
        """Bind each Watchlist write to configured owner, workbook and intent."""
        return WatchlistWriteGrant(
            owner_ref=owner_ref,
            spreadsheet_id=spreadsheet_id,
            intent_id=change_id,
            report_id=change_id,
            granted_at=granted_at,
            allow_new_instrument=allow_new_instrument,
        )

    return WatchlistChangeService(
        writer=writer,
        change_log=change_log,
        grant_factory=grant_factory,
        spreadsheet_id=spreadsheet_id,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """Start uvicorn on ``127.0.0.1`` until the process stops.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    """
    try:
        source, settings = resolve_runtime(argv, os.environ)
    except ConfigurationError as exc:
        raise SystemExit(str(exc)) from None
    is_demo = source.name == "demo"
    source_kind = SourceKind.GOOGLE_SHEETS if is_demo else validate_journal_source(os.environ)
    journal_reader = demo_journal_result if is_demo else _build_journal_reader(os.environ)
    report_store = None if is_demo else _build_report_store(os.environ)
    master_db_path = None if is_demo else _build_master_db_path(os.environ)
    fresh_load_service = None if is_demo else _build_fresh_load_service(os.environ)
    refresh_client = None if is_demo else _build_refresh_client(os.environ)
    booking_service = (
        None
        if is_demo
        else _build_booking_service(os.environ, journal_reader, refresh_client=refresh_client)
    )
    watchlist_change_service = (
        _build_watchlist_change_service(os.environ) if not is_demo else None
    )
    journal_compare_status_provider = (
        None if is_demo else _build_journal_compare_status_provider(os.environ)
    )
    app = create_mcp_app(
        source,
        settings,
        journal_reader=journal_reader,
        report_store=report_store,
        master_db_path=master_db_path,
        fresh_load_service=fresh_load_service,
        booking_service=booking_service,
        watchlist_change_service=watchlist_change_service,
        refresh_client=refresh_client,
        journal_source_label=journal_source_label(source_kind),
        journal_compare_status_provider=journal_compare_status_provider,
    )
    # Keep proxy headers off and omit access logs so headers, paths and client IPs stay out of logs.
    uvicorn.run(app, host=LISTEN_HOST, port=settings.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
