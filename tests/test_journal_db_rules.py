"""Booking rules and schema upgrades on disposable, synthetic SQLite journals."""

import hashlib
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest

from portfolio_dashboard.journal_db import JournalDbError, database, open_journal
from portfolio_dashboard.journal_db.bookings import Booking, JournalRepository
from portfolio_dashboard.journal_db.rules import BookingRejected
from portfolio_dashboard.ledger import TransactionKind as Kind
from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import InstrumentRecord

DAY = date(2026, 1, 1)
LATER = date(2026, 1, 2)
SHARE = InstrumentRecord("XX0000000001", "Synthetic share", InstrumentType.STOCK, 0)
BUY = Booking(DAY, SHARE.isin, Kind.BUY, Decimal("3"), Decimal("30"))
SELL = replace(BUY, day=LATER, kind=Kind.SALE)
LEGACY_INSERT = (
    "INSERT INTO buchung (konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur, "
    "broker_ref, erfasst_am, entfernt) VALUES (1, ?, ?, '2026-01-01', ?, 'Kauf', ?, '30.0', "
    "?, '2026-01-01T12:00:00+00:00', ?)"
)
SQL_COPY = (
    "INSERT OR REPLACE INTO buchung SELECT konto_id, ?, 1, datum, isin, art, stueck, kurs_eur, "
    "gebuehr_eur, steuern_eur, betrag_eur, bezug_txn_id, ?, notiz, erfasst_am, grund, entfernt, ?, ? "
    "FROM buchung WHERE konto_id = 1 AND txn_id = 'T00001' AND fassung = 1"
)


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a private unused path and keep host configuration out of the tests."""
    for name in ("JOURNAL_DB_FILE", "PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "journal" / "journal.db"


@pytest.fixture
def seeded(journal: Path) -> Path:
    """Create the current schema with one instrument in each of two accounts."""
    with closing(open_journal(journal, create=True)) as db, db:
        db.execute("INSERT INTO konto (konto_id) VALUES (2)")
        for account in (1, 2):
            JournalRepository(db, account_id=account).add_instrument(SHARE)
    return journal


@pytest.fixture
def upgrade_script(journal: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create schema 3 using shipped scripts and return the reserved path for 0004."""
    shipped = database._MIGRATIONS_DIR
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    for path in sorted(shipped.glob("*.sql"))[:3]:
        shutil.copy(path, scripts)
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", scripts)
    with closing(open_journal(journal, create=True)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        JournalRepository(db).add_instrument(SHARE)
    return shipped / "0004_booking_rules.sql"


def test_broker_reference_is_unique_only_for_active_bookings(seeded: Path) -> None:
    """AC1: reject the same reference within an account and allow it across accounts."""
    booking = replace(BUY, broker_ref="SYNTH-01")
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        first = repo.add_booking(booking)
        other = JournalRepository(db, account_id=2).add_booking(booking)
        assert other.txn_id == first.txn_id
        with pytest.raises(BookingRejected) as duplicate:
            repo.add_booking(booking, bestaetigt=True)
        assert {issue.code for issue in duplicate.value.check.errors} == {"duplicate_broker_ref"}
        assert repo.valid_bookings() == (first,)
        corrected = repo.correct_booking(first.txn_id, booking, reason="Synthetic correction")
        assert corrected.version == 2
        with pytest.raises(sqlite3.IntegrityError, match="buchung_broker_ref"):
            db.execute(SQL_COPY, ("T00002", booking.broker_ref, first.check_value, None))
        repo.remove_booking(first.txn_id, reason="Synthetic removal")
        assert repo.add_booking(booking).txn_id == "T00002"


@pytest.mark.parametrize("reference", [None, ""])
def test_duplicate_confirmation_keeps_both_partial_fills(seeded: Path, reference: str | None) -> None:
    """AC2: report the existing ID and leave the journal unchanged until confirmation."""
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        partial = replace(BUY, broker_ref=reference, anfrage_id="SYNTH-PARTIAL")
        first = repo.add_booking(BUY)
        with pytest.raises(BookingRejected) as rejected:
            repo.add_booking(partial)
        (warning,) = rejected.value.check.warnings
        assert (warning.code, warning.txn_id) == ("moegliche_dublette", first.txn_id)
        assert not rejected.value.check.errors
        assert repo.valid_bookings() == (first,)
        second = repo.add_booking(partial, bestaetigt=True)
        assert second.txn_id != first.txn_id
        assert first.booking.quantity == second.booking.quantity == Decimal("3")
        assert repo.valid_bookings() == (first, second)


def test_decimal_spellings_have_one_check_value(seeded: Path) -> None:
    """AC3: equal decimals hash the same canonical ordered JSON fields."""
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        for text in ("10", "10.0", "1E+1"):
            repo.add_booking(replace(BUY, quantity=Decimal(text)), bestaetigt=True)
        expected = hashlib.sha256(b'["2026-01-01","XX0000000001","Kauf","10","30"]').hexdigest()
        assert db.execute("SELECT pruefwert FROM buchung ORDER BY txn_id").fetchall() == [(expected,)] * 3


@pytest.mark.parametrize(("fields", "code"), [
    ({"kind": Kind.SALE, "quantity": Decimal("4")}, "negative_holding"),
    ({"quantity": Decimal("0")}, "invalid_quantity"),
    ({"kind": "synthetic-unknown"}, "invalid_kind"),
    ({"amount_eur": None}, "missing_amount"),
    ({"kind": Kind.TRANSFER_IN, "reference": "T00001"}, "invalid_reference"),
    ({"kind": Kind.TRANSFER_IN, "amount_eur": None}, "missing_amount"),
    ({"reference": "T00001"}, "invalid_reference"),
    ({"isin": "XX0000000002"}, "unknown_instrument"),
    ({"anfrage_id": ""}, "invalid_request_id"),
    ({"anfrage_id": []}, "invalid_request_id"),
])
def test_invalid_booking_is_not_stored(seeded: Path, fields: dict, code: str) -> None:
    """AC4: even an explicitly confirmed booking cannot bypass an error."""
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        first = repo.add_booking(BUY)
        with pytest.raises(BookingRejected) as rejected:
            repo.add_booking(replace(BUY, **fields), bestaetigt=True)
        assert {issue.code for issue in rejected.value.check.errors} == {code}
        assert repo.valid_bookings() == (first,)
        assert not repo.history("T00002")


@pytest.mark.parametrize("remove", [False, True])
def test_change_cannot_invalidate_later_sale(seeded: Path, remove: bool) -> None:
    """AC5: neither reducing nor removing the purchase may create an uncovered sale."""
    buy_five = replace(BUY, quantity=Decimal("5"))
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        buy = repo.add_booking(buy_five)
        sale = repo.add_booking(replace(buy_five, day=LATER, kind=Kind.SALE))
        with pytest.raises(BookingRejected) as rejected:
            if remove:
                repo.remove_booking(buy.txn_id, reason="Synthetic removal")
            else:
                repo.correct_booking(buy.txn_id, BUY, reason="Synthetic correction")
        assert {issue.code for issue in rejected.value.check.errors} == {"negative_holding"}
        assert repo.valid_bookings() == (buy, sale)
        assert repo.history(buy.txn_id) == (buy,)


def test_request_replays_original_version_and_compares_all_content(seeded: Path) -> None:
    """AC6: IDs are account-scoped and remain reserved after correction and removal."""
    initial = replace(BUY, anfrage_id="SYNTH-REQUEST")
    correction = replace(initial, anfrage_id="SYNTH-EDIT", note="Synthetic correction")
    with closing(open_journal(seeded)) as db, db:
        repo = JournalRepository(db)
        first = repo.add_booking(initial)
        assert repo.add_booking(replace(initial, quantity=Decimal("3.00"))) == first
        with pytest.raises(BookingRejected) as rejected:
            repo.add_booking(replace(initial, fee_eur=Decimal("1")), bestaetigt=True)
        assert rejected.value.check.errors[0].code == "request_id_conflict"
        with pytest.raises(BookingRejected):
            repo.add_booking(replace(initial, quantity=Decimal("sNaN")))
        assert repo.valid_bookings() == (first,)
        other = JournalRepository(db, account_id=2).add_booking(initial)
        assert other.txn_id == first.txn_id
        corrected = repo.correct_booking(first.txn_id, correction, reason="Synthetic")
        removed = repo.remove_booking(first.txn_id, reason="Synthetic")
        assert removed.booking.anfrage_id is None
        assert repo.add_booking(initial) == first
        assert repo.correct_booking(first.txn_id, correction, reason="Synthetic") == corrected
        with pytest.raises(BookingRejected):
            repo.correct_booking(first.txn_id, correction, reason="Other reason")
        with pytest.raises(BookingRejected):
            repo.add_booking(correction)
        assert repo.history(first.txn_id) == (first, corrected, removed)
        assert not repo.valid_bookings()


@pytest.mark.parametrize(("booking", "code"), [
    (replace(BUY, anfrage_id="SYNTH-RACE"), None),
    (replace(BUY, broker_ref="SYNTH-RACE"), "duplicate_broker_ref"),
    (BUY, "moegliche_dublette"),
    (SELL, "negative_holding"),
])
def test_concurrent_bookings_use_the_committed_journal(seeded: Path, booking: Booking, code: str | None) -> None:
    """Serialize independent connections before duplicate, replay and holding checks."""
    if booking.kind is Kind.SALE:
        with closing(open_journal(seeded)) as db, db:
            JournalRepository(db).add_booking(BUY)
    ready = Barrier(2, timeout=5)

    def write() -> tuple[str | None, str | None]:
        """Reach the write lock at the same time and return the booking or issue code."""
        try:
            with closing(open_journal(seeded)) as db, db:
                ready.wait()
                return JournalRepository(db).add_booking(booking).txn_id, None
        except BookingRejected as rejected:
            return None, (rejected.check.errors or rejected.check.warnings)[0].code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(write), pool.submit(write)
        number = "T00002" if booking.kind is Kind.SALE else "T00001"
        assert {first.result(), second.result()} == ({(number, None), (None, code)} if code else {(number, None)})
    with closing(open_journal(seeded)) as db:
        assert db.execute(
            "SELECT count(*) FROM buchung WHERE art = ?", (booking.kind.value,),
        ).fetchone() == (1,)


def test_upgrade_preserves_versions_and_protects_integrity(
    journal: Path, upgrade_script: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrade actual schema 3 rows, including a removed version with a reused reference."""
    with closing(open_journal(journal)) as db, db:
        db.executemany(LEGACY_INSERT, [
            ("T00001", 1, SHARE.isin, "3.00", "SYNTH-01", 0),
            ("T00001", 2, SHARE.isin, "3.00", "SYNTH-01", 1),
            ("T00002", 1, SHARE.isin, "3E+0", "SYNTH-01", 0),
        ])
        before = db.execute("SELECT * FROM buchung ORDER BY txn_id, fassung").fetchall()
    shutil.copy(upgrade_script, database._MIGRATIONS_DIR)
    with closing(open_journal(journal)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        after = db.execute("SELECT * FROM buchung ORDER BY txn_id, fassung").fetchall()
        assert [row[:-2] for row in after] == before
        expected = hashlib.sha256(b'["2026-01-01","XX0000000001","Kauf","3","30"]').hexdigest()
        assert [row[-2:] for row in after] == [(expected, None)] * 3
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="buchung_update"):
            db.execute("UPDATE buchung SET pruefwert = ?", (expected,))
        with pytest.raises(sqlite3.IntegrityError, match="buchung_pruefwert"):
            db.execute(SQL_COPY, ("T00003", None, None, None))
        repo = JournalRepository(db)
        with pytest.raises(BookingRejected) as rejected:
            repo.add_booking(BUY)
        assert rejected.value.check.warnings[0].txn_id == "T00002"
        third = repo.add_booking(replace(BUY, anfrage_id="SYNTH-03"), bestaetigt=True)
        with pytest.raises(sqlite3.IntegrityError, match="buchung_anfrage"):
            db.execute(SQL_COPY, ("T00004", None, expected, third.booking.anfrage_id))
        assert repo.valid_bookings()[-1] == third
        with monkeypatch.context() as old:
            scripts = database._MIGRATIONS_DIR
            previous = scripts.parent / "previous"
            previous.mkdir()
            for script in sorted(scripts.glob("*.sql"))[:3]:
                shutil.copy(script, previous)
            old.setattr(database, "_MIGRATIONS_DIR", previous)
            with pytest.raises(JournalDbError, match="neuer"):
                open_journal(journal)


def test_upgraded_inconsistency_blocks_only_its_own_instrument(journal: Path, upgrade_script: Path) -> None:
    """Schema 3 accepted uncovered sales; they must stay repairable one by one."""
    second, third = "XX0000000002", "XX0000000003"
    with closing(open_journal(journal)) as db, db:
        for isin in (second, third):
            JournalRepository(db).add_instrument(replace(SHARE, isin=isin))
        for txn_id, isin in (("T00001", SHARE.isin), ("T00002", SHARE.isin), ("T00003", second)):
            db.execute(LEGACY_INSERT.replace("'Kauf'", "'Verkauf'"), (txn_id, 1, isin, "3", None, 0))
    shutil.copy(upgrade_script, database._MIGRATIONS_DIR)
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        repo.add_booking(replace(BUY, isin=third))
        with pytest.raises(BookingRejected) as rejected:
            repo.add_booking(replace(SELL, isin=third, quantity=Decimal("4")))
        assert [issue.code for issue in rejected.value.check.errors] == ["negative_holding"]
        with pytest.raises(BookingRejected):
            repo.add_booking(SELL)
        repo.remove_booking("T00001", reason="Synthetic repair")
        repo.correct_booking("T00002", BUY, reason="Synthetic repair")
        repo.add_booking(SELL)
        repo.correct_booking("T00003", replace(BUY, isin=second), reason="Synthetic repair")
        assert not build_ledger([version.as_transaction() for version in repo.valid_bookings()]).invalid


@pytest.mark.parametrize("collision", [True, False])
def test_failed_upgrade_rolls_back_schema_and_data(journal: Path, upgrade_script: Path, collision: bool) -> None:
    """Refuse collisions or unparseable legacy values and leave the previous schema intact."""
    with closing(open_journal(journal)) as db, db:
        db.execute(LEGACY_INSERT, ("T00001", 1, SHARE.isin, "3", "SYNTH-01", 0))
        db.execute(LEGACY_INSERT, (
            "T00002", 1, SHARE.isin, "3" if collision else "ungültig", "SYNTH-01" if collision else None, 0,
        ))
        before = db.execute("SELECT * FROM buchung ORDER BY txn_id").fetchall()
        schema = db.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall()
    applied = Path(shutil.copy(upgrade_script, database._MIGRATIONS_DIR))
    with pytest.raises(JournalDbError):
        open_journal(journal)
    applied.unlink()
    with closing(open_journal(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT * FROM buchung ORDER BY txn_id").fetchall() == before
        assert db.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall() == schema
