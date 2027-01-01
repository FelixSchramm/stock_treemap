"""Analysis views and their guide on disposable journals with synthetic data."""

import re
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_dashboard.journal_db import database, open_journal
from portfolio_dashboard.journal_db.bookings import Booking, JournalRepository
from portfolio_dashboard.ledger import TransactionKind as Kind
from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import InstrumentRecord

DAY = date(2026, 1, 1)
LATER = date(2026, 1, 2)
PRICE_DAY = date(2026, 1, 3)
SHARE = InstrumentRecord("XX0000000001", "Synthetic share", InstrumentType.STOCK, 0)
BUY = Booking(DAY, SHARE.isin, Kind.BUY, Decimal("5"), Decimal("50"))
SELL = Booking(
    LATER, SHARE.isin, Kind.SALE, Decimal("2"), amount_eur=Decimal("9007199254740993.01"),
    price_eur=Decimal("4503599627370496.505"), fee_eur=Decimal("0.00000000000000001"),
    tax_eur=Decimal("-1.234567890123456789"),
)
GUIDE = Path(__file__).resolve().parents[1] / "docs" / "JOURNAL_DB.md"


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep host configuration out of the disposable journal."""
    for name in ("JOURNAL_DB_FILE", "PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "journal" / "journal.db"


@pytest.fixture
def db(journal: Path) -> Iterator[sqlite3.Connection]:
    """Open the current schema with a synthetic instrument."""
    with closing(open_journal(journal, create=True)) as connection:
        with connection:
            JournalRepository(connection).add_instrument(SHARE)
        yield connection


@pytest.fixture
def booked(db: sqlite3.Connection) -> sqlite3.Connection:
    """Post two purchases followed by a sale."""
    with db:
        repo = JournalRepository(db)
        repo.add_booking(BUY)
        repo.add_booking(replace(BUY, quantity=Decimal("3"), amount_eur=Decimal("30")))
        repo.add_booking(SELL)
    return db


def test_fact_quantities_match_ledger(booked: sqlite3.Connection) -> None:
    """The three fact rows account for exactly six remaining units."""
    rows = booked.execute("SELECT stueck_signiert FROM fakt_buchung ORDER BY txn_id").fetchall()
    assert rows == [("5",), ("3",), ("-2",)]
    versions = JournalRepository(booked).valid_bookings()
    ledger = build_ledger([version.as_transaction() for version in versions])
    assert sum(Decimal(quantity) for (quantity,) in rows) == ledger.holdings[SHARE.isin].quantity == Decimal("6")


def test_fact_signs_for_savings_and_transfers(db: sqlite3.Connection) -> None:
    """Sign fractional transfers without floating-point rounding."""
    quantity = Decimal("1.000000000000000001")
    transfer = replace(BUY, kind=Kind.TRANSFER_IN, quantity=quantity)
    with db:
        repo = JournalRepository(db)
        repo.add_booking(replace(BUY, kind=Kind.SAVINGS_PLAN))
        repo.add_booking(transfer)
        repo.add_booking(replace(transfer, day=LATER, kind=Kind.TRANSFER_OUT, amount_eur=None))

    assert db.execute("SELECT stueck_signiert, betrag_eur FROM fakt_buchung ORDER BY txn_id").fetchall() == [
        ("5", "50"), ("1.000000000000000001", "50"), ("-1.000000000000000001", None),
    ]


def test_fact_shows_current_version_until_removed(db: sqlite3.Connection) -> None:
    """Corrections replace the fact row and removals hide it immediately."""
    repo = JournalRepository(db)
    query = "SELECT txn_id, fassung, datum, stueck_signiert FROM fakt_buchung"
    with db:
        buy = repo.add_booking(BUY)
    assert db.execute(query).fetchall() == [(buy.txn_id, 1, DAY.isoformat(), "5")]

    with db:
        repo.correct_booking(buy.txn_id, replace(BUY, day=LATER, quantity=Decimal("3")), reason="Synthetic correction")
    assert db.execute(query).fetchall() == [(buy.txn_id, 2, LATER.isoformat(), "3")]

    with db:
        repo.remove_booking(buy.txn_id, reason="Synthetic removal")
    assert db.execute(query).fetchall() == []
    assert [version.version for version in repo.history(buy.txn_id)] == [1, 2, 3]
    assert db.execute("SELECT datum FROM dim_datum ORDER BY datum").fetchall() == [
        (DAY.isoformat(),), (LATER.isoformat(),),
    ]


def test_fact_keys_resolve_once_in_their_dimensions(booked: sqlite3.Connection) -> None:
    """Join the shared ISIN by its full account-specific key."""
    with booked:
        booked.execute("INSERT INTO konto (konto_id) VALUES (2)")
        repo = JournalRepository(booked, account_id=2)
        repo.add_instrument(replace(SHARE, name="Second synthetic share"))
        repo.add_booking(BUY)

    assert booked.execute("""
        SELECT f.konto_id, f.txn_id, i.name
        FROM fakt_buchung AS f
        JOIN dim_instrument AS i ON i.konto_id = f.konto_id AND i.isin = f.isin
        JOIN dim_konto AS k ON k.konto_id = f.konto_id
        JOIN dim_datum AS d ON d.datum = f.datum
        ORDER BY f.konto_id, f.txn_id
    """).fetchall() == [
        (1, "T00001", SHARE.name), (1, "T00002", SHARE.name), (1, "T00003", SHARE.name),
        (2, "T00001", "Second synthetic share"),
    ]


def test_guide_queries_return_counts_and_exact_money_text(booked: sqlite3.Connection) -> None:
    """Run the actual guide snippets and verify unrounded monetary fields."""
    section = GUIDE.read_text(encoding="utf-8").split("\n## Sternschema\n", 1)[1].split("\n## ", 1)[0]
    holdings, counts, sales = re.findall(r"```sql\n(.*?)\n```", section, re.DOTALL)
    assert booked.execute(holdings).fetchall() == [(SHARE.isin, SHARE.name, 6.0)]
    assert booked.execute(counts).fetchall() == [(DAY.isoformat(), "Kauf", 2), (LATER.isoformat(), "Verkauf", 1)]
    assert booked.execute(sales).fetchall() == [
        ("T00003", LATER.isoformat(), SHARE.isin, "9007199254740993.01",
         "0.00000000000000001", "-1.234567890123456789", "4503599627370496.505"),
    ]


def test_upgrade_from_schema_four_preserves_rows_and_constraints(
    journal: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrade prior history and prices with the shipped migration on a private temporary file."""
    shipped = database._MIGRATIONS_DIR
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    for path in sorted(shipped.glob("*.sql"))[:4]:
        shutil.copy(path, scripts)
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", scripts)
    snapshot = (
        "SELECT * FROM konto ORDER BY konto_id",
        "SELECT * FROM instrument ORDER BY konto_id, isin",
        "SELECT * FROM buchung ORDER BY konto_id, txn_id, fassung",
        "SELECT * FROM kurs_manuell ORDER BY konto_id, isin, nummer",
    )
    with closing(open_journal(journal, create=True)) as db, db:
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        repo = JournalRepository(db)
        repo.add_instrument(SHARE)
        buy = repo.add_booking(BUY)
        repo.correct_booking(buy.txn_id, replace(BUY, day=LATER), reason="Synthetic correction")
        sale = repo.add_booking(SELL)
        repo.remove_booking(sale.txn_id, reason="Synthetic removal")
        for day in (LATER, PRICE_DAY, PRICE_DAY, None):
            repo.add_manual_price(SHARE.isin, Decimal("10"), source="hand", day=day)
        before = [db.execute(query).fetchall() for query in snapshot]
        schema = set(db.execute("SELECT type, name, sql FROM sqlite_schema"))

    shutil.copy(shipped / "0005_star_views.sql", scripts)
    with closing(open_journal(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
        assert [db.execute(query).fetchall() for query in snapshot] == before
        upgraded_schema = set(db.execute("SELECT type, name, sql FROM sqlite_schema"))
        assert schema <= upgraded_schema
        assert {(kind, name) for kind, name, _ in upgraded_schema - schema} == {
            ("view", "dim_instrument"), ("view", "dim_konto"), ("view", "dim_datum"), ("view", "fakt_buchung"),
        }
        assert db.execute("SELECT txn_id, fassung FROM fakt_buchung").fetchall() == [(buy.txn_id, 2)]
        assert db.execute("SELECT datum FROM dim_datum ORDER BY datum").fetchall() == [
            (DAY.isoformat(),), (LATER.isoformat(),), (PRICE_DAY.isoformat(),),
        ]
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            db.execute("DELETE FROM instrument")
        with pytest.raises(sqlite3.IntegrityError, match="buchung_update"), db:
            db.execute("UPDATE buchung SET stueck = '1'")
        with pytest.raises(sqlite3.OperationalError, match="because it is a view"), db:
            db.execute("DELETE FROM fakt_buchung")
