"""Verify DatabaseJournalSource parity, isolation, source rows and failure handling (#491)."""

import shutil
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_watchlist_refresh import Response, Session, local_values

from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import load_config
from portfolio_dashboard.journal_db import database, open_journal
from portfolio_dashboard.journal_db.bookings import (
    Booking,
    BookingVersion,
    JournalRepository,
    WatchlistEntry,
)
from portfolio_dashboard.journal_db.sheet_import import import_frozen
from portfolio_dashboard.journal_source import (
    DatabaseJournalSource,
    JournalSource,
    SheetsJournalSource,
)
from portfolio_dashboard.ledger import TransactionKind
from portfolio_dashboard.local_source import DEPOT_VENUES, _coordinator
from portfolio_dashboard.models import (
    DataWarning,
    InstrumentType,
    Position,
    SnapshotStatus,
    Valuation,
    ValueStatus,
)
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
)
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    OPTIONAL_HEADERS,
    WatchlistRowStatus,
    parse_watchlist_rows,
)

NOW = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
STOCK_A = "XX0000000001"
STOCK_B = "XX0000000002"
FUND = "XX0000000003"
DERIVATIVE = "XX0000000004"
NAME_A = "Synthetic Alpha Share"
NAME_B = "Synthetic Beta Share"
NAME_FUND = "Synthetic Global ETF"
NAME_DERIV = "Synthetic Knock-Out"


@pytest.fixture
def db_path(tmp_path, monkeypatch) -> Path:
    """Provide an isolated private path outside the repository and snapshot folders."""
    for setting in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.delenv("JOURNAL_BACKUP_KEY_FILE", raising=False)
    private_dir = tmp_path / "private"
    private_dir.mkdir(mode=0o700)
    return private_dir / "journal.db"


@pytest.fixture
def parity_export() -> dict:
    """Synthetic export with partial sale, same-day repurchase, transfer, ETF and knock-out."""
    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            # Intentionally non-ISIN order to verify order-independent parity.
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                [STOCK_B, NAME_B, "Aktie", "share", "", "", "Growth", "NYSE:BETA", "BETA", "NYQ", "USD", "2026-01-01"],
                [DERIVATIVE, NAME_DERIV, "Derivat", "", "", STOCK_A, "Hebel"],
                [FUND, NAME_FUND, "ETF", "", "ausschüttend", "", "Index", "ETR:FND", "FND.DE", "GER", "EUR", "2026-01-01"],
                [STOCK_A, NAME_A, "Aktie", "share", "", "", "Core", "ETR:ALF", "ALF.DE", "GER", "EUR", "2026-01-01"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", STOCK_A, "Kauf", 10, "", "1,25", "", 100],
                # Repurchase placed before same-day partial sale in Sheet row order.
                ["T00003", "2026-01-03", STOCK_A, "Kauf", 2, "", "", "", 24],
                ["T00002", "2026-01-03", STOCK_A, "Verkauf", 4, "", "0,25", "3,75", 60],
                ["T00004", "2026-01-04", STOCK_A, "Ausbuchung", 2],
                ["T00005", "2026-01-04", STOCK_B, "Einbuchung", 2, "", "", "", "", "T00004"],
                ["T00006", "2026-01-05", FUND, "Sparplan", 5, "", "", "", 250],
                ["T00007", "2026-01-02", DERIVATIVE, "Kauf", 1, "", "", "", 11],
                ["T00008", "2026-01-03", DERIVATIVE, "Ausbuchung", 1],
            ],
            "kurse_manuell": [
                list(PRICE_COLUMNS),
                [STOCK_A, "2026-01-04", "17,00"],
                # Duplicate day: the later Sheet row must win in both paths.
                [STOCK_A, "2026-01-04", "17,25"],
                [STOCK_B, "2026-01-04", "25,50"],
                # Undated price exercises unknown_price_time warning parity.
                [FUND, "", "51,20"],
            ],
            "derivate": [list(LEVERAGE_COLUMNS), [DERIVATIVE, "Long", 3, 110, "0,9", 5, 95, "1,1"]],
            "watchlist": [[*BASIC_HEADERS, "ISIN", "notiz"], [NAME_A, 17, "", "", STOCK_A, "Synthetic note"]],
        },
    }


def _import_into(path: Path, frozen: dict) -> None:
    """Create a disposable database and apply a synthetic frozen export."""
    with closing(open_journal(path, create=True)) as db:
        report = import_frozen(db, frozen, apply=True)
    assert not report.rejected


def _strip_warning_rows(warnings: tuple[DataWarning, ...]) -> tuple[DataWarning, ...]:
    """Normalize source_row on warnings while keeping code, message and field."""
    return tuple(sorted(
        (replace(warning, source_row=None) for warning in warnings),
        key=lambda w: (w.code, w.field or "", w.message),
    ))


def _strip_valuation_rows(valuation: Valuation | None) -> Valuation | None:
    """Normalize warning row numbers inside a valuation."""
    if valuation is None:
        return None
    return replace(valuation, warnings=_strip_warning_rows(valuation.warnings))


def _normalized_positions(positions: tuple[Position, ...]) -> list[Position]:
    """Sort positions by instrument ID and normalize only source_row fields."""
    return sorted(
        (
            replace(
                position,
                source_row=1,
                valuation=_strip_valuation_rows(position.valuation),
                warnings=_strip_warning_rows(position.warnings),
            )
            for position in positions
        ),
        key=lambda p: p.instrument.instrument_id or "",
    )


def _sheet_payload(tables: tuple) -> dict:
    """Wrap raw table rows in the Sheets values:batchGet response envelope."""
    return {"valueRanges": [{"majorDimension": "ROWS", "values": rows} for rows in tables]}


def test_db_source_matches_sheet_path_and_leverage(db_path: Path, parity_export: dict):
    """AC1: Sheet and database paths produce equal positions, cost, ledger, listings and leverage."""
    _import_into(db_path, parity_export)
    raw = parity_export["tables"]
    config = load_settings(local_values()).app_config.source
    session = Session(
        Response(_sheet_payload((raw["instrumente"], raw["transaktionen"], raw["kurse_manuell"]))),
        Response(_sheet_payload((raw["derivate"],))),
    )
    sheet_source: JournalSource = SheetsJournalSource(config, session, DEPOT_VENUES)
    db_source: JournalSource = DatabaseJournalSource(db_path, DEPOT_VENUES)
    assert db_source.watchlist_reader is not None

    sheet_result = sheet_source.read_journal(NOW)
    db_result = db_source.read_journal(NOW)
    db_watchlist = db_source.watchlist_reader(NOW)
    sheet_leverage = sheet_source.read_leverage(NOW)
    db_leverage = db_source.read_leverage(NOW)

    assert db_result.snapshot.status is sheet_result.snapshot.status is SnapshotStatus.COMPLETE
    assert _normalized_positions(db_result.snapshot.positions) == _normalized_positions(
        sheet_result.snapshot.positions
    )
    assert {p.instrument.instrument_id for p in db_result.snapshot.positions} == {STOCK_A, STOCK_B, FUND}
    assert {p.instrument.instrument_id: p.cost_basis for p in db_result.snapshot.positions} == {
        p.instrument.instrument_id: p.cost_basis for p in sheet_result.snapshot.positions
    }
    assert _strip_warning_rows(db_result.snapshot.warnings) == _strip_warning_rows(
        sheet_result.snapshot.warnings
    )

    assert db_result.ledger is not None and sheet_result.ledger is not None
    assert db_result.ledger.holdings == sheet_result.ledger.holdings
    assert db_result.ledger.invalid == sheet_result.ledger.invalid
    assert sorted(db_result.ledger.lots, key=lambda lot: (lot.isin, lot.day, lot.quantity)) == sorted(
        sheet_result.ledger.lots, key=lambda lot: (lot.isin, lot.day, lot.quantity)
    )
    assert sorted(
        (sale.day, sale.isin, sale.txn_id, sale.proceeds_eur, sale.cost_eur, sale.realized_eur)
        for sale in db_result.ledger.sales
    ) == sorted(
        (sale.day, sale.isin, sale.txn_id, sale.proceeds_eur, sale.cost_eur, sale.realized_eur)
        for sale in sheet_result.ledger.sales
    )
    assert _strip_warning_rows(db_result.ledger.warnings) == _strip_warning_rows(
        sheet_result.ledger.warnings
    )

    assert len(db_result.listings) == len(sheet_result.listings) == 3
    assert set(db_result.listings) == set(sheet_result.listings)
    assert db_leverage == sheet_leverage
    assert DERIVATIVE in db_leverage.leverage
    assert db_watchlist.status is SnapshotStatus.COMPLETE
    assert [item.isin for item in db_watchlist.items] == [STOCK_A]

    for value in (repr(db_source), repr(db_result), repr(db_watchlist), repr(db_leverage)):
        for secret in (str(db_path), db_path.name, STOCK_A, STOCK_B, NAME_A, NAME_B):
            assert secret not in value


def test_unique_source_rows_and_local_read_selection(db_path: Path, parity_export: dict):
    """AC2: held instruments receive distinct stable source_rows used by read_selection."""
    _import_into(db_path, parity_export)
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)

    first = source.read_journal(NOW)
    second = source.read_journal(NOW)
    position_rows = [position.source_row for position in first.snapshot.positions]
    assert len(position_rows) == 3
    assert all(row > 0 for row in position_rows)
    assert len(set(position_rows)) == len(position_rows)
    assert position_rows == [position.source_row for position in second.snapshot.positions]
    assert first.tables is not None
    txn_rows = [txn.source_row for txn in first.tables.transactions]
    price_rows = [price.source_row for price in first.tables.prices]
    assert len(set(txn_rows)) == len(txn_rows) and all(row > 0 for row in txn_rows)
    assert len(set(price_rows)) == len(price_rows) and all(row > 0 for row in price_rows)

    coordinator = _coordinator(load_config({}), source)
    snapshot, mappings = coordinator.read_selection()
    assert snapshot.status is SnapshotStatus.COMPLETE
    by_row = {position.source_row: position.instrument.instrument_id for position in snapshot.positions}
    assert set(mappings) == set(by_row)
    assert {by_row[row]: listing.isin for row, listing in mappings.items()} == {
        STOCK_A: STOCK_A,
        STOCK_B: STOCK_B,
        FUND: FUND,
    }


def test_empty_initialized_database_is_complete_empty_depot(db_path: Path):
    """An initialized current database with no rows is a valid empty depot, not FAILED."""
    with closing(open_journal(db_path, create=True)):
        pass
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    result = source.read_journal(NOW)
    watchlist = source.read_watchlist(NOW)
    assert result.snapshot.status is SnapshotStatus.COMPLETE
    assert result.snapshot.positions == ()
    assert result.tables is not None
    assert result.tables.instruments == result.tables.transactions == result.tables.prices == ()
    assert result.ledger is not None and not result.ledger.holdings
    assert watchlist.status is SnapshotStatus.COMPLETE
    assert watchlist.items == () and watchlist.warnings == ()


def _assert_failed_without_path(result, leverage, path: Path, watchlist=None) -> None:
    """Verify fixed code, German text and absence of file path on all read methods."""
    assert result.snapshot.status is SnapshotStatus.FAILED
    assert result.snapshot.positions == ()
    assert result.tables is None and result.ledger is None
    assert len(result.snapshot.warnings) == 1
    warning = result.snapshot.warnings[0]
    assert warning.code == "journal_unavailable"
    assert "Journaldatenbank" in warning.message
    assert "database is locked" not in warning.message.casefold()
    assert str(path) not in warning.message and path.name not in warning.message

    if watchlist is not None:
        assert watchlist.status is SnapshotStatus.FAILED
        assert watchlist.items == ()
        assert len(watchlist.warnings) == 1
        wl_warning = watchlist.warnings[0]
        assert wl_warning.code == "journal_unavailable"
        assert "Journaldatenbank" in wl_warning.message
        assert str(path) not in wl_warning.message and path.name not in wl_warning.message

    assert leverage.complete is False and leverage.leverage == {}
    assert len(leverage.warnings) == 1
    lev_warning = leverage.warnings[0]
    assert lev_warning.code == "journal_unavailable"
    assert lev_warning.field == "derivate"
    assert str(path) not in lev_warning.message and path.name not in lev_warning.message


def test_missing_database_returns_failed_and_never_creates_file(db_path: Path):
    """AC3: a missing file yields FAILED without creating the database."""
    missing = db_path.with_name("missing.db")
    source = DatabaseJournalSource(missing, DEPOT_VENUES)
    _assert_failed_without_path(
        source.read_journal(NOW), source.read_leverage(NOW), missing, source.read_watchlist(NOW),
    )
    assert not missing.exists()


def test_locked_database_returns_failed_on_open_and_read(db_path: Path, monkeypatch):
    """AC3: a database locked during open or query yields FAILED without the path."""
    with closing(open_journal(db_path, create=True)):
        pass
    monkeypatch.setattr(database, "_BUSY_TIMEOUT_SECONDS", 0.05)
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)

    with closing(sqlite3.connect(db_path, isolation_level=None, timeout=0.05)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        _assert_failed_without_path(
            source.read_journal(NOW), source.read_leverage(NOW), db_path, source.read_watchlist(NOW),
        )

    real_open = database.open_current_journal
    holder: list[sqlite3.Connection] = []

    def open_then_lock(path: Path, *, read_only: bool) -> sqlite3.Connection:
        conn = real_open(path, read_only=read_only)
        writer = sqlite3.connect(db_path, isolation_level=None, timeout=0.05)
        writer.execute("BEGIN EXCLUSIVE")
        holder.append(writer)
        return conn

    monkeypatch.setattr(database, "open_current_journal", open_then_lock)
    try:
        journal_failed = source.read_journal(NOW)
        holder.pop().close()
        leverage_failed = source.read_leverage(NOW)
        holder.pop().close()
    finally:
        for conn in holder:
            conn.close()
    _assert_failed_without_path(journal_failed, leverage_failed, db_path)


def test_older_and_newer_schema_return_failed_without_modifying_file(
    db_path: Path, tmp_path: Path, monkeypatch,
):
    """AC3: older and newer schemas fail without migrating or changing bytes."""
    migrations = tmp_path / "older_migrations"
    migrations.mkdir()
    for sql_file in sorted(database._MIGRATIONS_DIR.glob("*.sql"))[:-1]:
        shutil.copy2(sql_file, migrations / sql_file.name)
    older_dir = tmp_path / "older_private"
    older_dir.mkdir(mode=0o700)
    older_path = older_dir / "older.db"
    with monkeypatch.context() as patch:
        patch.setattr(database, "_MIGRATIONS_DIR", migrations)
        with closing(open_journal(older_path, create=True)):
            pass
    older_bytes = older_path.read_bytes()
    older_source = DatabaseJournalSource(older_path, DEPOT_VENUES)
    _assert_failed_without_path(
        older_source.read_journal(NOW), older_source.read_leverage(NOW), older_path,
    )
    assert older_path.read_bytes() == older_bytes

    with closing(open_journal(db_path, create=True)) as db:
        latest = db.execute("PRAGMA user_version").fetchone()[0]
        db.execute(f"PRAGMA user_version = {latest + 1}")
    newer_bytes = db_path.read_bytes()
    newer_source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    _assert_failed_without_path(
        newer_source.read_journal(NOW), newer_source.read_leverage(NOW), db_path,
    )
    assert db_path.read_bytes() == newer_bytes


@pytest.mark.parametrize("statement", [
    "UPDATE instrument SET geprueft = '02.01.2026'",
    "INSERT INTO kurs_manuell VALUES (1, 'XX0000000001', 1, NULL, 'kaputt', 'hand', '2026-01-04T00:00:00+00:00')",
    "INSERT INTO buchung (konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur, erfasst_am, entfernt, "
    "pruefwert) VALUES (1, 'T00001', 1, '2026-01-02', 'XX0000000001', 'Kauf', '-7', '10', "
    "'2026-01-02T00:00:00+00:00', 0, printf('%064d', 0))",
])
def test_undecodable_value_returns_failed_without_the_value(db_path: Path, statement: str):
    """A stored value the schema accepts but the reader cannot use fails the read, not the caller."""
    with closing(open_journal(db_path, create=True)) as db, db:
        JournalRepository(db).add_instrument(InstrumentRecord(STOCK_A, NAME_A, InstrumentType.STOCK, 0))
        db.execute(statement)
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    result, leverage = source.read_journal(NOW), source.read_leverage(NOW)
    _assert_failed_without_path(result, leverage, db_path)
    for warning in (*result.snapshot.warnings, *leverage.warnings):
        assert warning.message == "Die Journaldatenbank konnte nicht gelesen werden."


def test_concurrent_commit_during_read_is_all_or_nothing(db_path: Path, monkeypatch):
    """AC4: a second connection committing mid-read is completely excluded from that snapshot."""
    with closing(open_journal(db_path, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            repo.add_instrument(InstrumentRecord(STOCK_A, NAME_A, InstrumentType.STOCK, 0))
            repo.add_booking(Booking(date(2026, 1, 2), STOCK_A, TransactionKind.BUY, Decimal(2), Decimal(20)))
        db.execute("PRAGMA journal_mode = WAL")

    committed = False
    original_valid_bookings = JournalRepository.valid_bookings

    def commit_before_bookings(self: JournalRepository):
        nonlocal committed
        if not committed:
            committed = True
            with closing(open_journal(db_path)) as writer_db:
                writer_repo = JournalRepository(writer_db)
                with writer_db:
                    writer_repo.add_instrument(
                        InstrumentRecord(STOCK_B, NAME_B, InstrumentType.STOCK, 0)
                    )
                    writer_repo.add_booking(
                        Booking(date(2026, 1, 3), STOCK_B, TransactionKind.BUY, Decimal(5), Decimal(50))
                    )
        return original_valid_bookings(self)

    monkeypatch.setattr(JournalRepository, "valid_bookings", commit_before_bookings)
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)

    during = source.read_journal(NOW)
    assert committed
    assert [p.instrument.instrument_id for p in during.snapshot.positions] == [STOCK_A]
    assert during.ledger is not None and set(during.ledger.holdings) == {STOCK_A}

    after = source.read_journal(NOW)
    assert {p.instrument.instrument_id for p in after.snapshot.positions} == {STOCK_A, STOCK_B}
    assert after.ledger is not None and set(after.ledger.holdings) == {STOCK_A, STOCK_B}


def test_internal_x_id_position_without_provider_listing(db_path: Path):
    """AC5: instruments with an X- internal ID appear as positions without a provider listing."""
    with closing(open_journal(db_path, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            assigned = repo.add_instrument_without_isin(
                InstrumentRecord("", "Synthetic Unlisted Asset", InstrumentType.STOCK, 0)
            )
            repo.add_booking(
                Booking(date(2026, 1, 5), assigned.isin, TransactionKind.BUY, Decimal(3), Decimal(90))
            )
            repo.add_manual_price(assigned.isin, Decimal(35), source="hand", day=date(2026, 1, 6))

    assert assigned.isin.startswith("X-")
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    result = source.read_journal(NOW)
    assert result.snapshot.status is SnapshotStatus.COMPLETE
    assert len(result.snapshot.positions) == 1
    position = result.snapshot.positions[0]
    assert position.instrument.instrument_id == assigned.isin
    assert position.instrument.source_isin == assigned.isin
    assert position.instrument.trading_venue is None
    assert position.instrument.quote_unit is None
    assert position.cost_basis.amount_eur == Decimal(90)
    assert result.listings == ()

    _, mappings = _coordinator(load_config({}), source).read_selection()
    assert mappings == {}


def test_read_journal_validates_timezone_and_handles_2000_bookings(db_path: Path):
    """Validate aware timestamps and document elapsed read time for 2,000 synthetic bookings."""
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    with pytest.raises(ValueError, match="timezone"):
        source.read_journal(datetime(2026, 2, 1, 12, 0))
    with pytest.raises(ValueError, match="timezone"):
        source.read_watchlist(datetime(2026, 2, 1, 12, 0))
    with pytest.raises(ValueError, match="timezone"):
        source.read_leverage(datetime(2026, 2, 1, 12, 0))

    with closing(open_journal(db_path, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            repo.add_instrument(InstrumentRecord(STOCK_A, NAME_A, InstrumentType.STOCK, 0))
            for index in range(1, 2001):
                repo._insert_version(BookingVersion(
                    1, f"T{index:05d}", 1,
                    Booking(date(2026, 1, 2), STOCK_A, TransactionKind.BUY, Decimal(1), Decimal(10)),
                    NOW, None, False,
                ))

    started = time.perf_counter()
    result = source.read_journal(NOW)
    elapsed_ms = (time.perf_counter() - started) * 1000
    print(f"DatabaseJournalSource.read_journal (2,000 bookings): {elapsed_ms:.1f} ms")
    assert result.snapshot.status is SnapshotStatus.COMPLETE
    assert len(result.snapshot.positions) == 1
    assert result.snapshot.positions[0].quantity == Decimal(2000)
    assert result.snapshot.positions[0].cost_basis.amount_eur == Decimal(20000)


def test_db_watchlist_matches_sheet_mappings_in_name_order(db_path: Path, parity_export: dict):
    """AC1 (#493): imported watchlist matches Sheet mappings in name order with empty Sheet columns."""
    from portfolio_dashboard.sheet_parser import NumberLocale

    unverified = "XX0000000005"
    unverified_name = "Synthetic Amber Unverified"
    tokyo, paris = "XX0000000006", "XX0000000007"
    parity_export["tables"]["instrumente"] += [
        [unverified, unverified_name, "Aktie", "share", "", "", "Watch"],
        # Exchanges outside DEPOT_VENUES are priced in the watchlist only.
        [tokyo, "Synthetic Tokyo Share", "Aktie", "share", "", "", "Watch", "TYO:9999", "9999.T", "JPX", "JPY", "2026-01-01"],
        [paris, "Synthetic Paris Share", "Aktie", "share", "", "", "Watch", "EPA:SYP", "SYP.PA", "PAR", "EUR", "2026-01-01"],
    ]
    wl_headers = [*BASIC_HEADERS, *OPTIONAL_HEADERS, "notiz"]
    wl_rows = [
        [NAME_FUND, "51,20", "0,5", "0,25", "FND", "ETF", "FND.DE", "GER", "EUR", "Index", FUND, "note fund"],
        [NAME_B, "25,50", "-1,0", "-0,25", "BETA", "Aktie", "BETA", "NYQ", "USD", "Growth", STOCK_B, "note b"],
        [unverified_name, "10,00", "2,0", "0,20", "", "Aktie", "", "", "", "Watch", unverified, "note amber"],
        [NAME_A, "17,25", "1,5", "0,25", "ALF", "Aktie", "ALF.DE", "GER", "EUR", "Core", STOCK_A, "note a"],
        [NAME_DERIV, "5,00", "0,1", "0,01", "", "Derivat", "", "", "", "Hebel", DERIVATIVE, "note deriv"],
        ["Synthetic Tokyo Share", "8,00", "0,1", "0,01", "9999", "Aktie", "9999.T", "JPX", "JPY", "Watch", tokyo, ""],
        ["Synthetic Paris Share", "9,00", "0,1", "0,01", "SYP", "Aktie", "SYP.PA", "PAR", "EUR", "Watch", paris, ""],
    ]
    parity_export["tables"]["watchlist"] = [wl_headers, *wl_rows]
    _import_into(db_path, parity_export)

    sheet_wl = parse_watchlist_rows(
        wl_headers, wl_rows, imported_at=NOW, number_locale=NumberLocale.GERMAN, header_row=4,
    ).snapshot
    db_wl = DatabaseJournalSource(db_path, DEPOT_VENUES).read_watchlist(NOW)
    assert db_wl.status is SnapshotStatus.COMPLETE
    assert [item.name for item in db_wl.items] == sorted(
        (item.name for item in sheet_wl.items), key=str.casefold
    )
    assert [item.source_row for item in db_wl.items] == list(range(1, len(wl_rows) + 1))

    sheet_by_isin = {item.isin: item for item in sheet_wl.items}
    for item in db_wl.items:
        sheet_item = sheet_by_isin[item.isin]
        assert item.name == sheet_item.name
        assert item.mapping == sheet_item.mapping
        assert item.instrument_type == sheet_item.instrument_type
        assert item.category == sheet_item.category
        assert item.ticker == sheet_item.ticker
        assert item.status is sheet_item.status
        assert _strip_warning_rows(item.warnings) == _strip_warning_rows(sheet_item.warnings)
        assert item.sheet_price.status is ValueStatus.MISSING
        assert item.sheet_price.price is None
        assert item.sheet_change_percent_points is None
        assert item.sheet_net_change_eur is None
        assert (item.mapping is not None) is (item.isin in {STOCK_A, STOCK_B, FUND, tokyo, paris})


def test_provisional_and_invalid_verified_listings_have_no_mapping(db_path: Path):
    """Provisional entries never map; non-provisional rows reuse depot verified_listings rules."""
    from portfolio_dashboard.instruments import EquityForm

    dup_a, dup_b, bad_ccy = "XX0000000011", "XX0000000012", "XX0000000013"
    prov_verified = "XX0000000014"
    with closing(open_journal(db_path, create=True)) as db, db:
        repo = JournalRepository(db)
        for record in (
            InstrumentRecord(dup_a, "Beta Dup A", InstrumentType.STOCK, 0,
                             equity_form=EquityForm.SHARE,
                             yahoo_symbol="DUP.DE", yahoo_venue="GER", currency="EUR",
                             verified_on=date(2026, 1, 1)),
            InstrumentRecord(dup_b, "Gamma Dup B", InstrumentType.STOCK, 0,
                             equity_form=EquityForm.SHARE,
                             yahoo_symbol="DUP.DE", yahoo_venue="GER", currency="EUR",
                             verified_on=date(2026, 1, 1)),
            InstrumentRecord(bad_ccy, "Delta Bad Ccy", InstrumentType.STOCK, 0,
                             equity_form=EquityForm.SHARE,
                             yahoo_symbol="BAD.DE", yahoo_venue="GER", currency="USD",
                             verified_on=date(2026, 1, 1)),
            InstrumentRecord(prov_verified, "Alpha Provisional", InstrumentType.STOCK, 0,
                             equity_form=EquityForm.SHARE,
                             yahoo_symbol="PRV.DE", yahoo_venue="GER", currency="EUR",
                             verified_on=date(2026, 1, 1)),
        ):
            repo.add_instrument(record)
        repo.add_watchlist_entry(WatchlistEntry(dup_a, provisional=False))
        repo.add_watchlist_entry(WatchlistEntry(bad_ccy, provisional=False))
        repo.add_watchlist_entry(WatchlistEntry(prov_verified, provisional=True))

    watchlist = DatabaseJournalSource(db_path, DEPOT_VENUES).read_watchlist(NOW)
    assert watchlist.status is SnapshotStatus.COMPLETE
    by_isin = {item.isin: item for item in watchlist.items}
    assert by_isin[prov_verified].status is WatchlistRowStatus.SHEET_ONLY
    assert by_isin[prov_verified].mapping is None
    assert by_isin[prov_verified].warnings == ()
    assert by_isin[dup_a].mapping is None
    assert [w.code for w in by_isin[dup_a].warnings] == ["duplicate_yahoo_symbol"]
    assert by_isin[dup_a].warnings[0].source_row == by_isin[dup_a].source_row
    assert by_isin[bad_ccy].mapping is None
    assert [w.code for w in by_isin[bad_ccy].warnings] == ["incomplete_listing"]
    assert by_isin[bad_ccy].warnings[0].source_row == by_isin[bad_ccy].source_row


def test_pin_snapshot_shares_one_snapshot_across_journal_watchlist_and_leverage(db_path: Path):
    """Pinned source serves depot, watchlist and leverage from the exact same SQLite snapshot."""
    with closing(open_journal(db_path, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(InstrumentRecord(STOCK_A, NAME_A, InstrumentType.STOCK, 0))
        repo.add_booking(Booking(date(2026, 1, 2), STOCK_A, TransactionKind.BUY, Decimal(2), Decimal(20)))
        repo.add_watchlist_entry(WatchlistEntry(STOCK_A, provisional=True))

    pinned = DatabaseJournalSource(db_path, DEPOT_VENUES).pin_snapshot()
    with closing(open_journal(db_path)) as writer, writer:
        writer_repo = JournalRepository(writer)
        writer_repo.add_instrument(InstrumentRecord(STOCK_B, NAME_B, InstrumentType.STOCK, 0))
        writer_repo.add_instrument(InstrumentRecord(DERIVATIVE, NAME_DERIV, InstrumentType.DERIVATIVE, 0))
        writer_repo.add_booking(Booking(date(2026, 1, 3), STOCK_B, TransactionKind.BUY, Decimal(1), Decimal(10)))
        writer_repo.add_watchlist_entry(WatchlistEntry(STOCK_B, provisional=True))
        writer.execute(
            "INSERT INTO derivat VALUES (1, ?, 'Long', '3', '10', '1', '5', '11', '1')",
            (DERIVATIVE,),
        )

    assert [p.instrument.instrument_id for p in pinned.read_journal(NOW).snapshot.positions] == [STOCK_A]
    assert [item.isin for item in pinned.read_watchlist(NOW).items] == [STOCK_A]
    assert pinned.read_leverage(NOW).leverage == {}

    fresh = DatabaseJournalSource(db_path, DEPOT_VENUES)
    assert {p.instrument.instrument_id for p in fresh.read_journal(NOW).snapshot.positions} == {STOCK_A, STOCK_B}
    assert {item.isin for item in fresh.read_watchlist(NOW).items} == {STOCK_A, STOCK_B}
    assert DERIVATIVE in fresh.read_leverage(NOW).leverage

    missing_pinned = DatabaseJournalSource(db_path.with_name("absent.db"), DEPOT_VENUES).pin_snapshot()
    _assert_failed_without_path(
        missing_pinned.read_journal(NOW),
        missing_pinned.read_leverage(NOW),
        db_path.with_name("absent.db"),
        missing_pinned.read_watchlist(NOW),
    )


def test_orphan_watchlist_row_fails_read(db_path: Path):
    """An orphan watchlist row (bypassed FK) fails cleanly with journal_unavailable."""
    with closing(open_journal(db_path, create=True)) as db:
        db.execute("PRAGMA foreign_keys = OFF")
        with db:
            db.execute("INSERT INTO watchlist (konto_id, isin, notiz, provisional) VALUES (1, ?, NULL, 1)", (STOCK_A,))
    source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    _assert_failed_without_path(
        source.read_journal(NOW), source.read_leverage(NOW), db_path, source.read_watchlist(NOW),
    )


def test_leverage_shares_validation_with_parse_leverage(db_path: Path):
    """AC4 (#493): invalid stored leverage rows yield the same invalid_leverage warning as Sheet parsing."""
    from portfolio_dashboard.sheet_tables import parse_leverage

    with closing(open_journal(db_path, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(InstrumentRecord(DERIVATIVE, NAME_DERIV, InstrumentType.DERIVATIVE, 0))
        repo.add_instrument(InstrumentRecord("X-00001", "Internal Deriv", InstrumentType.DERIVATIVE, 0))
        db.execute("INSERT INTO derivat VALUES (1, ?, 'Long', '0', '10', '1', '5', '11', '1')", (DERIVATIVE,))
        db.execute("INSERT INTO derivat VALUES (1, 'X-00001', 'Long', '3', '10', '1', '5', '11', '1')")

    db_leverage = DatabaseJournalSource(db_path, DEPOT_VENUES).read_leverage(NOW)
    _, sheet_warnings = parse_leverage([
        list(LEVERAGE_COLUMNS),
        [DERIVATIVE, "Long", 0, 10, 1, 5, 11, 1],
        ["X-00001", "Long", 3, 10, 1, 5, 11, 1],
    ])
    assert db_leverage.complete is True
    assert db_leverage.leverage == {}
    assert [
        (w.code, w.message, w.field) for w in db_leverage.warnings
    ] == [(w.code, w.message, w.field) for w in sheet_warnings]


def test_missing_leverage_row_matches_sheet_reduced_risk(db_path: Path, parity_export: dict):
    """AC4 (#493): a derivative without a derivat row gives the same warning and reduced risk as Sheet."""
    from portfolio_dashboard.portfolio_risk import (
        _NO_LEVERAGE_DATA,
        RiskPosition,
        build_risk,
    )
    from portfolio_dashboard.sheet_tables import parse_leverage

    parity_export["tables"]["derivate"] = [list(LEVERAGE_COLUMNS)]
    # Keep the derivative open so build_risk reports its missing leverage data.
    parity_export["tables"]["transaktionen"] = [
        row for row in parity_export["tables"]["transaktionen"] if row[0] != "T00008"
    ]
    _import_into(db_path, parity_export)

    db_source = DatabaseJournalSource(db_path, DEPOT_VENUES)
    db_journal = db_source.read_journal(NOW)
    db_leverage = db_source.read_leverage(NOW)
    sheet_leverage, sheet_warnings = parse_leverage([list(LEVERAGE_COLUMNS)])

    assert db_leverage.complete is True
    assert db_leverage.leverage == sheet_leverage == {}
    assert db_leverage.warnings == sheet_warnings == ()

    positions = (
        RiskPosition(STOCK_A, Decimal(4), Decimal(100), "Core"),
        RiskPosition(DERIVATIVE, Decimal(1), Decimal(11), "Hebel", True, STOCK_A),
    )
    risk_kwargs = {"as_of": NOW.date(), "lots": db_journal.ledger.lots, "returns": {}, "benchmark": {}}
    db_risk = build_risk(positions, leverage=db_leverage.leverage, **risk_kwargs)
    sheet_risk = build_risk(positions, leverage=sheet_leverage, **risk_kwargs)
    assert db_risk == sheet_risk
    assert db_risk.leverage_eur.value is None and db_risk.leverage_eur.reason == _NO_LEVERAGE_DATA
    assert db_risk.products[0].exposure_eur.value is None
    assert db_risk.products[0].exposure_eur.reason == _NO_LEVERAGE_DATA
