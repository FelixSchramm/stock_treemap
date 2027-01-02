"""Versioned journal bookings on disposable SQLite files with synthetic rows."""

import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest

from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_db import JournalDbError, database, open_journal
from portfolio_dashboard.journal_db.bookings import Booking, JournalRepository
from portfolio_dashboard.ledger import Lot, Transaction, TransactionKind, build_ledger
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import InstrumentRecord

A, B = "XX0000000001", "XX0000000002"
DAY = date(2026, 1, 1)
BUY = Booking(DAY, A, TransactionKind.BUY, Decimal("5"), Decimal("50"))


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create and seed a private synthetic journal outside the checkout."""
    for name in ("JOURNAL_DB_FILE", "PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "journal" / "journal.db"
    with closing(open_journal(path, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(InstrumentRecord(A, "Synthetic share", InstrumentType.STOCK, 0))
        repo.add_instrument(InstrumentRecord(B, "Synthetic fund", InstrumentType.ETF, 0))
    return path


def test_upgrade_from_schema_one_preserves_rows_and_enforces_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Apply the shipped 0002 to a disposable 0001 with a fixture-only sentinel row."""
    migration_dir = database._MIGRATIONS_DIR
    old_dir = tmp_path / "migrations"
    old_dir.mkdir()
    shutil.copy(migration_dir / "0001_journal.sql", old_dir)
    path = tmp_path / "journal" / "upgrade.db"
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", old_dir)
    with closing(open_journal(path, create=True)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        db.execute("CREATE TABLE fixture_only (value TEXT NOT NULL)")
        db.execute("INSERT INTO fixture_only VALUES ('preserved')")

    shutil.copy(migration_dir / "0002_bookings.sql", old_dir)
    with closing(open_journal(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT value FROM fixture_only").fetchall() == [("preserved",)]
        assert db.execute("SELECT konto_id FROM konto").fetchall() == [(1,)]
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        insert = (
            "INSERT INTO buchung (konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur, erfasst_am, "
            "entfernt) VALUES (?, 'T00001', 1, '2026-01-01', ?, 'Kauf', '5', '50', '2026-01-01T12:00:00+00:00', 0)"
        )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            db.execute(insert, (1, A))
        with db:
            JournalRepository(db).add_instrument(InstrumentRecord(A, "Synthetic share", InstrumentType.STOCK, 0))
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            db.execute(insert, (2, A))
        assert db.execute("SELECT * FROM buchung").fetchall() == []


def test_instrument_roundtrip_preserves_listing_and_share_class(journal: Path) -> None:
    """Keep the original listing fields and distinguish share form from fund class."""
    stock = InstrumentRecord(
        "XX0000000003", "Synthetic ADR", InstrumentType.STOCK, 0, equity_form=EquityForm.ADR,
        category="Synthetic category", google_symbol="SYN:ADR", yahoo_symbol="SYNTH.DE",
        yahoo_venue="GER", currency="EUR", verified_on=DAY,
    )
    fund = InstrumentRecord("XX0000000004", "Synthetic ETF", InstrumentType.ETF, 0, share_class="Acc")
    derivative = InstrumentRecord(
        "XX0000000005", "Synthetic derivative", InstrumentType.DERIVATIVE, 0, underlying_isin=stock.isin,
    )
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with db:
            for record in (stock, fund, derivative):
                repo.add_instrument(record)
        assert repo.instruments()[2:] == (stock, fund, derivative)
        assert db.execute("SELECT geprueft FROM instrument WHERE isin = ?", (stock.isin,)).fetchone() == (
            "2026-01-01",
        )


def test_decimal_roundtrip_and_storage(journal: Path) -> None:
    """Preserve exact values in canonical decimal text and recording times in UTC."""
    booking = replace(
        BUY, quantity=Decimal("0.123456789012"), amount_eur=Decimal("10.10"),
        price_eur=Decimal("1E+3"), fee_eur=Decimal("-0.00"), tax_eur=Decimal("-0.42"),
        broker_ref="SYNTH-01", note="Synthetic booking",
    )
    with closing(open_journal(journal)) as db, db:
        JournalRepository(db).add_booking(booking)
    with closing(open_journal(journal)) as db:
        (version,) = JournalRepository(db).valid_bookings()
        assert version.booking == booking
        assert version.recorded_at.tzinfo == UTC
        assert db.execute(
            "SELECT typeof(stueck), stueck, betrag_eur, kurs_eur, gebuehr_eur, steuern_eur, datum, erfasst_am "
            "FROM buchung"
        ).fetchone() == ("text", "0.123456789012", "10.1", "1000", "0", "-0.42", "2026-01-01",
                        version.recorded_at.isoformat())


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"quantity": 0.125}, TypeError),
        ({"fee_eur": 0.125}, TypeError),
        ({"quantity": Decimal("NaN")}, ValueError),
        ({"amount_eur": Decimal("Infinity")}, ValueError),
        ({"quantity": Decimal("0")}, ValueError),
        ({"quantity": None}, ValueError),
        ({"amount_eur": None}, ValueError),
        ({"amount_eur": Decimal("-1")}, ValueError),
        ({"price_eur": Decimal("-1")}, ValueError),
        ({"day": datetime(2026, 1, 1, tzinfo=UTC)}, TypeError),
    ],
)
def test_invalid_values_roll_back(journal: Path, fields: dict, error: type[Exception]) -> None:
    """Refuse invalid inputs and roll back all writes in the surrounding transaction."""
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with pytest.raises(error), db:
            repo.add_booking(BUY)
            repo.add_booking(replace(BUY, **fields), bestaetigt=True)
        assert not repo.valid_bookings()
        with db:
            assert repo.add_booking(BUY).txn_id == "T00001"


def test_correction_keeps_number_and_history(journal: Path) -> None:
    """Keep both versions of T00011 and allocate no T00012 for its correction."""
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with db:
            for _ in range(11):
                original = repo.add_booking(BUY, bestaetigt=True)
        with db:
            corrected = repo.correct_booking("T00011", replace(BUY, quantity=Decimal("6")), reason="Synthetic fix")
        first, second = repo.history("T00011")
        assert (first, second) == (original, corrected)
        assert [(v.txn_id, v.version, v.booking.quantity) for v in (first, second)] == [
            ("T00011", 1, Decimal("5")), ("T00011", 2, Decimal("6")),
        ]
        assert second.reason == "Synthetic fix"
        assert repo.valid_bookings()[-1] == second
        assert not repo.history("T00012")


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("UPDATE buchung SET stueck = '6'", "buchung_update"),
        ("DELETE FROM buchung", "buchung_delete"),
        ("INSERT OR REPLACE INTO buchung SELECT * FROM buchung", "buchung_fassung"),
    ],
)
def test_sql_cannot_overwrite_a_version(journal: Path, statement: str, error: str) -> None:
    """Protect history from direct SQL changes, including SQLite's REPLACE path."""
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with db:
            original = repo.add_booking(BUY)
        with pytest.raises(sqlite3.IntegrityError, match=error), db:
            db.execute(statement)
        assert repo.history(original.txn_id) == (original,)


def test_replace_by_rowid_cannot_drop_a_version(journal: Path) -> None:
    """Leave no hidden row number through which REPLACE deletes another booking."""
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with db:
            original = repo.add_booking(BUY)
        with pytest.raises(sqlite3.OperationalError, match="rowid"), db:
            db.execute(
                "INSERT OR REPLACE INTO buchung (rowid, konto_id, txn_id, fassung, datum, isin, art, stueck, "
                "erfasst_am, entfernt) SELECT 1, konto_id, 'T00002', 1, datum, isin, art, stueck, erfasst_am, 0 "
                "FROM buchung"
            )
        assert repo.valid_bookings() == (original,)


def test_removal_keeps_history_and_number_is_never_reused(journal: Path) -> None:
    """Keep the removal as version 2 and allocate T00004 after removing T00003."""
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        with db:
            for _ in range(3):
                original = repo.add_booking(BUY, bestaetigt=True)
            removed = repo.remove_booking("T00003", reason="Synthetic removal")
        assert removed.version == 2 and removed.removed and removed.booking == original.booking
        assert repo.history("T00003") == (original, removed)
        assert db.execute("SELECT entfernt FROM buchung WHERE txn_id = 'T00003' ORDER BY fassung").fetchall() == [
            (0,), (1,),
        ]
        assert [row.txn_id for row in repo.valid_bookings()] == ["T00001", "T00002"]
        with pytest.raises(JournalDbError, match="keine gültige Buchung"), db:
            repo.correct_booking("T00003", BUY, reason="Synthetic fix")
        with db:
            assert repo.add_booking(BUY, bestaetigt=True).txn_id == "T00004"


def test_next_number_uses_numeric_maximum_for_different_widths(journal: Path) -> None:
    """Compare the numeric values of existing IDs, independent of zero padding."""
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        first = repo.add_booking(BUY)
        for txn_id in ("T99999", "T000001"):
            db.execute(
                "INSERT INTO buchung (konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur, "
                "erfasst_am, entfernt, pruefwert) VALUES (1, ?, 1, ?, ?, 'Kauf', '5', '50', ?, 0, ?)",
                (txn_id, DAY.isoformat(), A, first.recorded_at.isoformat(), first.check_value),
            )
        assert repo.add_booking(BUY, bestaetigt=True).txn_id == "T100000"


def test_concurrent_writers_get_distinct_numbers(journal: Path) -> None:
    """Start two independent connections together and keep both allocated IDs."""
    ready = Barrier(2, timeout=5)

    def write() -> str:
        """Wait for the other connection, then commit a booking."""
        with closing(open_journal(journal)) as db, db:
            ready.wait()
            return JournalRepository(db).add_booking(BUY, bestaetigt=True).txn_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(write), pool.submit(write)
        assert sorted((first.result(), second.result())) == ["T00001", "T00002"]
    with closing(open_journal(journal)) as db:
        assert [row.txn_id for row in JournalRepository(db).valid_bookings()] == ["T00001", "T00002"]


def test_valid_rows_match_plain_ledger_with_same_day_order_and_transfer(journal: Path) -> None:
    """Use same-day outflow and transfer examples from the plain ledger tests."""
    day2 = date(2026, 1, 2)
    kinds = TransactionKind
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        repo.add_booking(BUY)
        repo.add_booking(Booking(DAY, A, kinds.BUY, Decimal("5"), Decimal("70")))
        repo.add_booking(Booking(DAY, A, kinds.SALE, Decimal("2"), Decimal("30")))
        repo.add_booking(Booking(day2, A, kinds.TRANSFER_OUT, Decimal("8")))
        repo.add_booking(Booking(day2, B, kinds.TRANSFER_IN, Decimal("3"), reference="T00004"))
        actual = tuple(version.as_transaction() for version in repo.valid_bookings())

    expected = (
        Transaction("T00001", DAY, A, kinds.BUY, Decimal("5"), 0, Decimal("50")),
        Transaction("T00002", DAY, A, kinds.BUY, Decimal("5"), 0, Decimal("70")),
        Transaction("T00003", DAY, A, kinds.SALE, Decimal("2"), 0, Decimal("30")),
        Transaction("T00004", day2, A, kinds.TRANSFER_OUT, Decimal("8"), 0),
        Transaction("T00005", day2, B, kinds.TRANSFER_IN, Decimal("3"), 0, reference="T00004"),
    )
    assert actual == expected
    ledger = build_ledger(actual)
    assert ledger == build_ledger(expected[::-1])
    assert ledger.lots == (Lot(DAY, B, Decimal("3"), Decimal("100")),)
    assert ledger.holdings[A].realized_eur == Decimal("10")
    assert not ledger.warnings
