"""Verify journal source selection and parity with the existing Sheet readers."""

import pytest
from test_sheet_tables import (
    DERIV,
    LEVERAGE_COLUMNS,
    NOW,
    STOCK,
    VENUES,
    buy,
    instruments,
    journal,
    leverage_row,
    payload,
    prices,
    stock,
)
from test_watchlist_refresh import FULL_HEADERS, Response, Session, local_values, row
from test_watchlist_refresh import payload as watchlist_payload

from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import ConfigurationError, Mode, SourceKind, load_config
from portfolio_dashboard.journal_source import JournalSource, SheetsJournalSource
from portfolio_dashboard.mcp_server.__main__ import resolve_runtime
from portfolio_dashboard.models import SnapshotStatus
from portfolio_dashboard.sheets_adapter import JournalSheetsReader, read_leverage
from portfolio_dashboard.watchlist_refresh import WatchlistSheetsReader

MCP_SETTINGS = {
    "MCP_ENABLED": "1",
    "MCP_TOKEN": "synthetic-token-for-journal-source",
    "MCP_PUBLIC_HOST": "depot.example.invalid",
}


@pytest.mark.parametrize("selection", [{}, {"PORTFOLIO_SOURCE": "google_sheets"}])
def test_sheet_source_preserves_results_requests_and_safe_repr(selection):
    """AC1, AC4: compare populated results and GET options to the original readers."""
    config = load_settings(local_values(
        PORTFOLIO_WATCHLIST_RANGE="Watchlist!A1:K300", **selection,
    )).app_config.source
    amount = 9876
    name = stock()[1]
    journal_data = payload(instruments(stock()), journal(buy("T1", STOCK, 2, amount)), prices())
    watchlist_data = watchlist_payload(
        [[*row(name=name, price=amount), STOCK]], (*FULL_HEADERS, "ISIN"),
    )
    leverage_data = payload([list(LEVERAGE_COLUMNS), leverage_row(price=amount)])
    data = (journal_data, watchlist_data, leverage_data)
    original = Session(*(Response(entry) for entry in data))
    session = Session(*(Response(entry) for entry in data))
    source: JournalSource = SheetsJournalSource(config, session, VENUES)

    journal_result = source.read_journal(NOW)
    read_watchlist = source.watchlist_reader
    assert read_watchlist is not None
    watchlist = read_watchlist(NOW)
    leverage = source.read_leverage(NOW)

    assert journal_result == JournalSheetsReader(config, original, VENUES).read(attempted_at=NOW)
    assert watchlist == WatchlistSheetsReader(config, original).read(NOW)
    assert leverage == read_leverage(config, original, attempted_at=NOW)
    assert session.calls == original.calls
    assert journal_result.snapshot.positions[0].cost_basis.amount_eur == amount
    assert watchlist.items[0].isin == STOCK and watchlist.items[0].sheet_price.price == amount
    assert leverage.leverage[DERIV].price_eur == amount
    for result in (journal_result, watchlist, leverage):
        assert all(value not in repr(result) for value in (name, STOCK, DERIV, str(amount)))


def test_sheet_source_distinguishes_failure_from_empty_journal():
    """AC3: a successful read of header-only tables yields a usable empty journal."""
    config = load_settings(local_values()).app_config.source
    session = Session(
        Response(status=503),
        Response(payload(instruments(), journal(), prices())),
    )
    source: JournalSource = SheetsJournalSource(config, session, VENUES)
    assert source.watchlist_reader is None

    failed = source.read_journal(NOW)
    assert failed.snapshot.status is SnapshotStatus.FAILED
    assert failed.snapshot.warnings[0].code == "sheet_unavailable"
    assert failed.tables is None and failed.ledger is None

    empty = source.read_journal(NOW)
    assert empty.snapshot.status is SnapshotStatus.COMPLETE
    assert empty.snapshot.positions == ()
    assert empty.tables is not None
    assert empty.tables.instruments == empty.tables.transactions == empty.tables.prices == ()
    assert empty.ledger is not None and not empty.ledger.holdings


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ({"PORTFOLIO_SOURCE": "synthetic-private-value"}, "Nicht unterstützte Quelle: PORTFOLIO_SOURCE."),
        ({"PORTFOLIO_SOURCE": "journal_db"}, "Produktivkonfiguration fehlt: JOURNAL_DB_FILE."),
    ],
)
def test_invalid_or_incomplete_source_reports_fixed_message(selection, message):
    """Validate the selection without a database read or any Sheet configuration."""
    with pytest.raises(ConfigurationError) as backend:
        load_settings(selection)
    with pytest.raises(ConfigurationError) as mcp:
        resolve_runtime([], MCP_SETTINGS | selection)
    assert str(backend.value) == str(mcp.value) == message


def test_journal_db_source_accepted_without_sheet_settings():
    """With journal_db and JOURNAL_DB_FILE, neither backend nor MCP requires Sheet settings."""
    selection = {
        "DEPOT_DB_PATH": "/synthetic/master.sqlite",
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": "/synthetic/private.sqlite3",
        "PORTFOLIO_SNAPSHOT_DIR": "/synthetic/snapshots",
    }
    backend = load_settings(selection)
    assert backend.app_config.source.kind is SourceKind.JOURNAL_DB
    assert backend.app_config.source.spreadsheet_id is None
    assert backend.app_config.source.credentials_file is None
    assert "/synthetic/private.sqlite3" not in repr(backend.app_config.source)

    snapshot, _ = resolve_runtime([], MCP_SETTINGS | selection)
    assert snapshot.name == "dir"


@pytest.mark.parametrize("selection", [{}, {"PORTFOLIO_SOURCE": "journal_db"}])
def test_demo_ignores_journal_selection_without_source_settings(selection):
    """AC5: neither demo entry point requires a Sheet, its credentials or a database."""
    config = load_config(selection)
    assert config.mode is Mode.DEMO and config.source.kind is SourceKind.SYNTHETIC
    snapshot, _ = resolve_runtime(["--demo"], MCP_SETTINGS | selection)
    assert snapshot.name == "demo"
