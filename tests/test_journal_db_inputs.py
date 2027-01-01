"""Synthetic journal inputs and a disposable SQLite upgrade from schema 2."""

import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from threading import Barrier

import pytest

from portfolio_dashboard.journal_db import bookings as repository
from portfolio_dashboard.journal_db import database, open_journal
from portfolio_dashboard.journal_db.bookings import (
    DerivativeInputs,
    JournalRepository,
    WatchlistEntry,
)
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import (
    LEVERAGE_COLUMNS,
    InstrumentRecord,
    ManualPrice,
    _latest_prices,
)

DAY = date(2026, 1, 2)
RECORDED = datetime(2026, 4, 1, tzinfo=UTC)
SHARE = InstrumentRecord("XX0000000001", "Synthetic share", InstrumentType.STOCK, 0)
DERIVATIVE = InstrumentRecord("XX0000000002", "Synthetic derivative", InstrumentType.DERIVATIVE, 0)
INTERNAL = replace(SHARE, isin="")
LEVERAGE = DerivativeInputs(
    DERIVATIVE.isin, "Short", Decimal("4.00"), Decimal("125.0"), Decimal("0.80"),
    Decimal("3.00"), Decimal("137.50"), Decimal("0.81"),
)


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an isolated file path outside the checkout."""
    for name in ("JOURNAL_DB_FILE", "PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "journal" / "inputs.db"


@pytest.fixture
def backward_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start at RECORDED and step back one hour per price write, like a corrected system clock."""
    hours = count()

    class BackwardClock(datetime):
        """Make the recording time contradict the insertion order."""

        @classmethod
        def now(cls, tz=None):
            """Return the next synthetic recording time in the requested timezone."""
            return (RECORDED - timedelta(hours=next(hours))).astimezone(tz)

    monkeypatch.setattr(repository, "datetime", BackwardClock)


def test_upgrade_from_schema_two_preserves_records_and_constraints(
    journal: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrade actual schema 2 data and confirm older rows and references survive."""
    migration_dir = database._MIGRATIONS_DIR
    old_dir = tmp_path / "migrations-v2"
    old_dir.mkdir()
    for name in ("0001_journal.sql", "0002_bookings.sql"):
        shutil.copy(migration_dir / name, old_dir)
    preexisting_internal = replace(INTERNAL, isin="X-00005")
    with monkeypatch.context() as old:
        old.setattr(database, "_MIGRATIONS_DIR", old_dir)
        with closing(open_journal(journal, create=True)) as db, db:
            assert db.execute("PRAGMA user_version").fetchone() == (2,)
            repo = JournalRepository(db)
            repo.add_instrument(SHARE)
            repo.add_instrument(preexisting_internal)
            db.executemany(
                "INSERT INTO buchung (konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur, erfasst_am, "
                "grund, entfernt) VALUES (1, 'T00001', ?, ?, ?, 'Kauf', '1', ?, '2026-01-01T12:00:00+00:00', ?, 0)",
                [(1, DAY.isoformat(), SHARE.isin, "12.34", None), (2, DAY.isoformat(), SHARE.isin, "12", "Synthetic")],
            )
            versions = db.execute("SELECT * FROM buchung ORDER BY fassung").fetchall()

    shutil.copy(migration_dir / "0003_inputs.sql", old_dir)
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", old_dir)
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT konto_id FROM konto").fetchall() == [(1,)]
        assert repo.instruments() == (preexisting_internal, SHARE)
        assert db.execute("SELECT * FROM buchung ORDER BY fassung").fetchall() == versions
        assert db.execute("SELECT * FROM buchung_gueltig").fetchall() == versions[1:]
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            repo.add_watchlist_entry(WatchlistEntry(DERIVATIVE.isin))
        with db:
            assert repo.add_instrument_without_isin(INTERNAL).isin == "X-00006"
            repo.add_watchlist_entry(WatchlistEntry(SHARE.isin))


@pytest.mark.usefixtures("backward_clock")
def test_latest_dated_price_matches_sheet_and_uses_last_entry_per_day(journal: Path) -> None:
    """AC1: a dated quote wins, and the last entry of a day counts even if the clock stepped back."""
    older = date(2026, 1, 1)
    sheet_prices = [
        ManualPrice(SHARE.isin, Decimal(price), row, day)
        for row, (price, day) in enumerate(
            [("9.00", None), ("8.20", DAY), ("8.50", DAY), ("8.70", older)], start=2,
        )
    ]
    with closing(open_journal(journal, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(SHARE)
        for quote in sheet_prices:
            repo.add_manual_price(quote.isin, quote.price_eur, source="import", day=quote.day)
        latest, earlier, undated = repo.manual_prices(SHARE.isin)
        sheet_latest = _latest_prices(sheet_prices)[SHARE.isin]
        assert (latest.price_eur, latest.day) == (sheet_latest.price_eur, sheet_latest.day) == (Decimal("8.50"), DAY)
        assert latest.day_label == "2026-01-02"
        assert (earlier.day, undated.day) == (older, None)
        assert db.execute("SELECT COUNT(*) FROM kurs_manuell").fetchone() == (4,)


@pytest.mark.usefixtures("backward_clock")
def test_undated_import_is_reported_as_unknown_with_empty_day(journal: Path) -> None:
    """AC2: the import timestamp does not fill the empty quote day."""
    with closing(open_journal(journal, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(SHARE)
        assert repo.manual_prices(SHARE.isin) == ()
        repo.add_manual_price(SHARE.isin, Decimal("9.00"), source="import")
        quote, = repo.manual_prices(SHARE.isin)
        assert (quote.day, quote.day_label, quote.recorded_at) == (None, "Kursstand unbekannt", RECORDED)
        assert (quote.source, quote.price_eur) == ("import", Decimal("9"))
        assert db.execute("SELECT datum, kurs_eur FROM kurs_manuell").fetchone() == (None, "9")


@pytest.mark.parametrize(("statement", "reason"), [
    ("UPDATE kurs_manuell SET kurs_eur = '0'", "kurs_manuell_update"),
    ("DELETE FROM kurs_manuell", "kurs_manuell_delete"),
    ("INSERT OR REPLACE INTO kurs_manuell SELECT * FROM kurs_manuell", "kurs_manuell_nummer"),
])
def test_manual_prices_are_append_only(journal: Path, statement: str, reason: str) -> None:
    """All write paths preserve recorded prices, including INSERT OR REPLACE."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            repo.add_instrument(SHARE)
            repo.add_manual_price(SHARE.isin, Decimal("9"), source="hand")
        with pytest.raises(sqlite3.IntegrityError, match=reason), db:
            db.execute(statement)
        assert repo.manual_prices(SHARE.isin)[0].price_eur == Decimal("9")


def test_manual_price_checks_instrument_source_day_and_value(journal: Path) -> None:
    """Invalid manual prices fail without creating rows; zero is a known value."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            repo.add_instrument(SHARE)
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            repo.add_manual_price(DERIVATIVE.isin, Decimal("1"), source="hand")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
            repo.add_manual_price(SHARE.isin, Decimal("1"), source="formula")
        with pytest.raises(TypeError, match="Datum"), db:
            repo.add_manual_price(SHARE.isin, Decimal("1"), source="hand", day=RECORDED)
        for price in (None, Decimal("-0.01")):
            with pytest.raises(ValueError, match="Kurs"), db:
                repo.add_manual_price(SHARE.isin, price, source="hand")
        with db:
            repo.add_manual_price(SHARE.isin, Decimal("0"), source="hand")
        assert db.execute("SELECT nummer, kurs_eur FROM kurs_manuell").fetchall() == [(1, "0")]


@pytest.mark.parametrize(("field", "value", "column"), [
    ("yahoo_symbol", "SYNTH", "yahoo_symbol"),
    ("verified_on", DAY, "geprueft"),
])
def test_internal_instrument_refuses_provider_fields(
    journal: Path, field: str, value: str | date, column: str,
) -> None:
    """AC3: Yahoo mapping and verification are forbidden on insert and update."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_listing"), db:
            repo.add_instrument_without_isin(replace(INTERNAL, **{field: value}))
        with db:
            instrument = repo.add_instrument_without_isin(INTERNAL)
        assert instrument.isin == "X-00001"
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_listing"), db:
            db.execute(f"UPDATE instrument SET {column} = 'synthetic' WHERE isin = ?", (instrument.isin,))


def test_internal_instrument_supports_watchlist_and_manual_price(journal: Path) -> None:
    """AC3: the assigned internal identity is a normal reference for other inputs."""
    with closing(open_journal(journal, create=True)) as db, db:
        repo = JournalRepository(db)
        instrument = repo.add_instrument_without_isin(INTERNAL)
        entry = WatchlistEntry("X-00001", "Synthetic note", provisional=True)
        repo.add_watchlist_entry(entry)
        repo.add_manual_price(instrument.isin, Decimal("9"), source="hand")
        assert repo.instruments() == (instrument,)
        assert repo.watchlist_entries() == (entry,)
        assert repo.manual_prices(instrument.isin)[0].source == "hand"


def test_internal_number_cannot_be_reused_after_deletion(journal: Path) -> None:
    """Permanent IDs are account-scoped and survive deletion of the assigned instrument."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        with pytest.raises(ValueError, match="ISIN"), db:
            repo.add_instrument_without_isin(SHARE)
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_format"), db:
            repo.add_instrument(replace(INTERNAL, isin="X-invalid"))
        with db:
            first = repo.add_instrument_without_isin(INTERNAL)
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_identity"), db:
            db.execute("UPDATE instrument SET isin = 'X-00002'")
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_update"), db:
            db.execute("UPDATE instrument_intern SET isin = 'X-00002'")
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_delete"), db:
            db.execute("DELETE FROM instrument_intern")
        with db:
            db.execute("DELETE FROM instrument")
        with pytest.raises(sqlite3.IntegrityError, match="instrument_intern_reuse"), db:
            repo.add_instrument(first)
        with db:
            assert repo.add_instrument_without_isin(INTERNAL).isin == "X-00002"
            db.execute("INSERT INTO konto (konto_id) VALUES (2)")
            assert JournalRepository(db, account_id=2).add_instrument_without_isin(INTERNAL).isin == first.isin


def test_concurrent_internal_ids_cross_numeric_width(journal: Path) -> None:
    """Two committed allocations use distinct numbers even across different digit widths."""
    with closing(open_journal(journal, create=True)) as db, db:
        JournalRepository(db).add_instrument(replace(INTERNAL, isin="X-99999"))
    ready = Barrier(2, timeout=5)

    def allocate() -> str:
        """Allocate once on a separate connection after both writers have opened it."""
        with closing(open_journal(journal)) as db, db:
            ready.wait()
            return JournalRepository(db).add_instrument_without_isin(INTERNAL).isin

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(allocate) for _ in range(2)]
        assert {task.result() for task in pending} == {"X-100000", "X-100001"}


def test_missing_derivative_stays_missing_and_leverage_columns_round_trip(journal: Path) -> None:
    """AC4: a derivative row carries the raw inputs, or remains missing entirely."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        with db:
            repo.add_instrument(DERIVATIVE)
        assert repo.derivative(DERIVATIVE.isin) is None
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
            repo.add_derivative(replace(LEVERAGE, direction="invalid"))
        for factor in (Decimal(0), None):
            with pytest.raises(ValueError, match="Hebeldaten"), db:
                repo.add_derivative(replace(LEVERAGE, factor_at_purchase=factor))
        with db:
            repo.add_derivative(LEVERAGE)
        assert repo.derivative(DERIVATIVE.isin) == LEVERAGE
        columns = ", ".join(LEVERAGE_COLUMNS)
        assert db.execute(f"SELECT {columns} FROM derivat").fetchone() == (
            DERIVATIVE.isin, "Short", "4", "125", "0.8", "3", "137.5", "0.81",
        )


def test_watchlist_rejects_unknown_instrument_and_same_account_duplicate(journal: Path) -> None:
    """AC5: the same instrument ID can occur in two accounts with different notes."""
    with closing(open_journal(journal, create=True)) as db:
        repo = JournalRepository(db)
        other = JournalRepository(db, account_id=2)
        entry = WatchlistEntry(SHARE.isin, "Synthetic note")
        with db:
            repo.add_instrument(SHARE)
            repo.add_watchlist_entry(entry)
            db.execute("INSERT INTO konto (konto_id) VALUES (2)")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            other.add_watchlist_entry(entry)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), db:
            repo.add_watchlist_entry(replace(entry, provisional=True))
        with db:
            other.add_instrument(SHARE)
            other.add_watchlist_entry(replace(entry, note=None))
        assert repo.watchlist_entries() == (entry,)
        assert other.watchlist_entries() == (replace(entry, note=None),)
