"""Typed repository for the account's instruments, bookings and other journal inputs."""

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import LEVERAGE_COLUMNS, InstrumentRecord

from .database import JournalDbError
from .rules import (
    BookingCheck,
    BookingIssue,
    BookingRejected,
    _day_text,
    _decimal_text,
    _field_error,
    booking_check_value,
    check_booking,
)

_INSTRUMENT_COLUMNS = (
    "isin, name, typ, aktienform, anteilsklasse, basiswert_isin, kategorie, google_symbol, "
    "yahoo_symbol, yahoo_handelsplatz, waehrung, geprueft"
)
_INSTRUMENT_TYPES = {"Aktie": InstrumentType.STOCK, "ETF": InstrumentType.ETF, "Derivat": InstrumentType.DERIVATIVE}
_INSTRUMENT_LABELS = {kind: label for label, kind in _INSTRUMENT_TYPES.items()}
_BOOKING_COLUMNS = (
    "txn_id, fassung, datum, isin, art, stueck, kurs_eur, gebuehr_eur, steuern_eur, betrag_eur, "
    "bezug_txn_id, broker_ref, notiz, erfasst_am, grund, entfernt, pruefwert, anfrage_id"
)
_DERIVATIVE_COLUMNS = ", ".join(LEVERAGE_COLUMNS)
PriceSource = Literal["hand", "import"]


@dataclass(frozen=True, slots=True)
class Booking:
    """The booking fields supplied by the caller, without its assigned ID and version."""

    day: date
    isin: str
    kind: TransactionKind
    quantity: Decimal
    amount_eur: Decimal | None = None
    price_eur: Decimal | None = None
    fee_eur: Decimal | None = None
    tax_eur: Decimal | None = None
    reference: str | None = None
    broker_ref: str | None = None
    note: str | None = None
    anfrage_id: str | None = None


@dataclass(frozen=True, slots=True)
class BookingVersion:
    """One immutable version returned by the repository."""

    account_id: int
    txn_id: str
    version: int
    booking: Booking
    recorded_at: datetime
    reason: str | None
    removed: bool
    check_value: str = ""

    def as_transaction(self) -> Transaction:
        """Return the ledger fields, with source row 0 because the database has no sheet rows."""
        booking = self.booking
        return Transaction(
            self.txn_id, booking.day, booking.isin, booking.kind, booking.quantity, 0,
            amount_eur=booking.amount_eur, reference=booking.reference or None, broker_ref=booking.broker_ref or None,
            tax_eur=booking.tax_eur, price_eur=booking.price_eur,
        )


@dataclass(frozen=True, slots=True)
class WatchlistEntry:
    """A watchlist instrument and the account's notes and verification status."""

    isin: str
    note: str | None = None
    provisional: bool = False


@dataclass(frozen=True, slots=True)
class RecordedPrice:
    """An EUR price with separate quote day and recording time."""

    isin: str
    price_eur: Decimal
    day: date | None
    source: PriceSource
    recorded_at: datetime

    @property
    def day_label(self) -> str:
        """Report the quote day or explain that it is unknown."""
        return "Kursstand unbekannt" if self.day is None else self.day.isoformat()


@dataclass(frozen=True, slots=True)
class DerivativeInputs:
    """The raw leverage inputs in LEVERAGE_COLUMNS order, before any FX conversion."""

    isin: str
    direction: Literal["Long", "Short"]
    factor_at_purchase: Decimal
    underlying_at_purchase: Decimal
    fx_at_purchase: Decimal
    price_at_purchase_eur: Decimal
    underlying_now: Decimal
    fx_now: Decimal


def _update_existing(columns: tuple[str, ...]) -> str:
    """Build the update clause for trusted column names after the ISIN key."""
    updates = ", ".join(f"{name} = excluded.{name}" for name in columns[1:])
    return f" ON CONFLICT (konto_id, isin) DO UPDATE SET {updates}"


def _decimal_value(value: str | None) -> Decimal | None:
    """Decode an optional exact decimal from SQLite text."""
    return None if value is None else Decimal(value)


class JournalRepository:
    """Read and append rows on a connection from open_journal for one account.

    Use a connection context manager around writes to commit or roll back the unit of work.
    """

    def __init__(self, db: sqlite3.Connection, *, account_id: int = 1) -> None:
        """Bind the repository to an open connection and one account."""
        self._db = db
        self._account_id = account_id

    def add_instrument(self, record: InstrumentRecord, *, update_existing: bool = False) -> None:
        """Store instrument data, optionally updating the same key in place."""
        update = _update_existing(tuple(_INSTRUMENT_COLUMNS.split(", "))) if update_existing else ""
        self._db.execute(
            f"INSERT INTO instrument (konto_id, {_INSTRUMENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            + update,
            (self._account_id, record.isin, record.name, _INSTRUMENT_LABELS[record.instrument_type],
             record.equity_form.value if record.equity_form is not None else None, record.share_class,
             record.underlying_isin, record.category, record.google_symbol, record.yahoo_symbol,
             record.yahoo_venue, record.currency,
             _day_text(record.verified_on) if record.verified_on is not None else None),
        )

    def add_instrument_without_isin(self, record: InstrumentRecord) -> InstrumentRecord:
        """Assign a permanent internal ID to an instrument with an empty ISIN."""
        if record.isin:
            raise ValueError("Für eine interne Nummer muss die ISIN leer sein.")
        self._begin_write()
        row = self._db.execute(
            "SELECT isin FROM instrument_intern WHERE konto_id = ? "
            "ORDER BY length(ltrim(substr(isin, 3), '0')) DESC, ltrim(substr(isin, 3), '0') DESC LIMIT 1",
            (self._account_id,),
        ).fetchone()
        number = int(row[0][2:]) + 1 if row else 1
        assigned = replace(record, isin=f"X-{number:05d}")
        self.add_instrument(assigned)
        return assigned

    def instruments(self) -> tuple[InstrumentRecord, ...]:
        """Return the account's instruments by ISIN, with source row 0."""
        rows = self._db.execute(
            f"SELECT {_INSTRUMENT_COLUMNS} FROM instrument WHERE konto_id = ? ORDER BY isin",
            (self._account_id,),
        )
        return tuple(
            InstrumentRecord(
                isin, name, _INSTRUMENT_TYPES[kind], 0,
                EquityForm(form) if form is not None else None, share_class, underlying, category, google, yahoo,
                venue, currency, date.fromisoformat(verified) if verified is not None else None,
            )
            for isin, name, kind, form, share_class, underlying, category, google, yahoo, venue, currency, verified
            in rows
        )

    def add_watchlist_entry(self, entry: WatchlistEntry, *, update_existing: bool = False) -> None:
        """Store watchlist metadata for one known instrument."""
        update = (
            " ON CONFLICT (konto_id, isin) DO UPDATE SET notiz = excluded.notiz, "
            "provisional = excluded.provisional, aktiv = 1, fassung = fassung + 1"
        ) if update_existing else ""
        self._db.execute(
            "INSERT INTO watchlist (konto_id, isin, notiz, provisional) VALUES (?, ?, ?, ?)" + update,
            (self._account_id, entry.isin, entry.note, entry.provisional),
        )

    def watchlist_entries(self) -> tuple[WatchlistEntry, ...]:
        """Return the account's watchlist entries by instrument ID."""
        rows = self._db.execute(
            "SELECT isin, notiz, provisional FROM watchlist WHERE konto_id = ? AND aktiv = 1 ORDER BY isin",
            (self._account_id,),
        )
        return tuple(WatchlistEntry(isin, note, bool(provisional)) for isin, note, provisional in rows)

    def watchlist_membership(self) -> tuple[tuple[str, bool, int], ...]:
        """Include inactive memberships so removing and re-adding invalidates stale previews."""
        return tuple(self._db.execute(
            "SELECT isin, aktiv, fassung FROM watchlist WHERE konto_id = ? ORDER BY isin",
            (self._account_id,),
        ))

    def set_watchlist_membership(self, entry: WatchlistEntry, *, enabled: bool) -> None:
        """Switch membership while retaining the existing notes and instrument."""
        self._db.execute(
            "INSERT INTO watchlist (konto_id, isin, notiz, provisional, aktiv) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (konto_id, isin) DO UPDATE SET aktiv = excluded.aktiv, fassung = fassung + 1 "
            "WHERE aktiv <> excluded.aktiv",
            (self._account_id, entry.isin, entry.note, entry.provisional, enabled),
        )

    def watchlist_candidate_listings(self) -> dict[str, tuple[str, str, str]]:
        """Read provisional listing hints separately from instrument quote mappings."""
        return {
            isin: (symbol, venue, currency)
            for isin, symbol, venue, currency in self._db.execute(
                "SELECT isin, symbol, handelsplatz, waehrung FROM watchlist_kandidat WHERE konto_id = ?",
                (self._account_id,),
            )
        }

    def add_watchlist_candidate_listing(self, isin: str, listing: tuple[str, str, str]) -> None:
        """Store the exact input tuple of a new ISIN-less membership."""
        self._db.execute(
            "INSERT INTO watchlist_kandidat VALUES (?, ?, ?, ?, ?)",
            (self._account_id, isin, *listing),
        )

    def add_manual_price(
        self, isin: str, price_eur: Decimal, *, source: PriceSource, day: date | None = None,
    ) -> int:
        """Append a manual price, with no quote day unless one was supplied."""
        price = _decimal_text(price_eur)
        if price is None or price_eur < 0:
            raise ValueError("Ein Kurs muss angegeben und darf nicht negativ sein.")
        day_text = _day_text(day) if day is not None else None
        self._begin_write()
        now = datetime.now(UTC).isoformat(timespec="microseconds")
        return self._db.execute(
            "INSERT INTO kurs_manuell (konto_id, isin, nummer, datum, kurs_eur, quelle, erfasst_am) "
            "SELECT ?, ?, COALESCE(MAX(nummer), 0) + 1, ?, ?, ?, ? "
            "FROM kurs_manuell WHERE konto_id = ? AND isin = ? RETURNING nummer",
            (self._account_id, isin, day_text, price, source, now, self._account_id, isin),
        ).fetchone()[0]

    def record_price_request(self, key: str, isin: str, number: int, expires_at: datetime) -> None:
        """Store a receipt in the same transaction as the manual price."""
        self._db.execute(
            "INSERT INTO kurs_manuell_anfrage VALUES (?, ?, ?, ?, ?)",
            (self._account_id, key, isin, number, expires_at.isoformat()),
        )

    def price_request(self, key: str) -> tuple[RecordedPrice, datetime] | None:
        """Read the exact immutable price and expiry of a previously committed token."""
        row = self._db.execute(
            "SELECT p.isin, p.datum, p.kurs_eur, p.quelle, p.erfasst_am, a.ablauf "
            "FROM kurs_manuell_anfrage AS a JOIN kurs_manuell AS p USING (konto_id, isin, nummer) "
            "WHERE a.konto_id = ? AND a.anfrage_id = ?",
            (self._account_id, key),
        ).fetchone()
        if row is None:
            return None
        isin, day, price, source, recorded_at, expiry = row
        return (
            RecordedPrice(isin, Decimal(price), date.fromisoformat(day), source, datetime.fromisoformat(recorded_at)),
            datetime.fromisoformat(expiry),
        )

    def manual_prices(self, isin: str) -> tuple[RecordedPrice, ...]:
        """Return the newest entry per quote day, with the newest day first and the undated entry last."""
        # The number decides, not the recording time: a system clock can step back between two entries.
        rows = self._db.execute(
            "SELECT datum, kurs_eur, quelle, erfasst_am FROM ("
            "SELECT *, ROW_NUMBER() OVER (PARTITION BY datum ORDER BY nummer DESC) AS rang "
            "FROM kurs_manuell WHERE konto_id = ? AND isin = ?"
            ") WHERE rang = 1 ORDER BY datum DESC",
            (self._account_id, isin),
        )
        return tuple(
            RecordedPrice(isin, Decimal(price), date.fromisoformat(day) if day is not None else None,
                          source, datetime.fromisoformat(recorded_at))
            for day, price, source, recorded_at in rows
        )

    def add_derivative(self, inputs: DerivativeInputs, *, update_existing: bool = False) -> None:
        """Store the exact input values of one leverage row."""
        values = (
            inputs.factor_at_purchase, inputs.underlying_at_purchase, inputs.fx_at_purchase,
            inputs.price_at_purchase_eur, inputs.underlying_now, inputs.fx_now,
        )
        numbers = tuple(_decimal_text(value) for value in values)
        if any(value is None or value <= 0 for value in values):
            raise ValueError("Hebeldaten müssen vollständig und positiv sein.")
        update = _update_existing(LEVERAGE_COLUMNS) if update_existing else ""
        self._db.execute(
            f"INSERT INTO derivat (konto_id, {_DERIVATIVE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)" + update,
            (self._account_id, inputs.isin, inputs.direction, *numbers),
        )

    def derivative(self, isin: str) -> DerivativeInputs | None:
        """Return stored leverage inputs, or None when no row exists."""
        row = self._db.execute(
            f"SELECT {_DERIVATIVE_COLUMNS} FROM derivat WHERE konto_id = ? AND isin = ?",
            (self._account_id, isin),
        ).fetchone()
        if row is None:
            return None
        instrument_id, direction, *numbers = row
        return DerivativeInputs(instrument_id, direction, *(Decimal(value) for value in numbers))

    def add_booking(self, booking: Booking, *, bestaetigt: bool = False) -> BookingVersion:
        """Assign the next number using all versions, including removals."""
        self._begin_write()
        if replay := self._replay(booking):
            return replay
        proposed = BookingVersion(
            self._account_id, f"T{self.next_booking_number():05d}", 1, booking, datetime.now(UTC), None, False,
        )
        return self._append(proposed, bestaetigt=bestaetigt)

    def next_booking_number(self) -> int:
        """Find the next booking number in the caller's snapshot, including removals."""
        row = self._db.execute(
            "SELECT txn_id FROM buchung WHERE konto_id = ? "
            "ORDER BY length(ltrim(substr(txn_id, 2), '0')) DESC, ltrim(substr(txn_id, 2), '0') DESC LIMIT 1",
            (self._account_id,),
        ).fetchone()
        return int(row[0][1:]) + 1 if row else 1

    def bookings_for_preview(self, key: str) -> tuple[BookingVersion, ...]:
        """Find the immutable receipt rows under a preview's request-ID prefix."""
        prefix = f"preview:{key}"
        rows = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung WHERE konto_id = ? AND anfrage_id >= ? AND anfrage_id < ? "
            "ORDER BY anfrage_id",
            (self._account_id, f"{prefix}:", f"{prefix};"),
        )
        return tuple(self._read_version(row) for row in rows)

    def correct_booking(
        self, txn_id: str, booking: Booking, *, reason: str, bestaetigt: bool = False,
    ) -> BookingVersion:
        """Append replacement fields under the existing ID of a valid booking."""
        self._begin_write()
        if replay := self._replay(booking, txn_id=txn_id, reason=reason):
            return replay
        return self._revise(txn_id, booking, reason, bestaetigt=bestaetigt)

    def remove_booking(self, txn_id: str, *, reason: str, request_id: str | None = None) -> BookingVersion:
        """Append a removal carrying the last valid booking's fields."""
        self._begin_write()
        return self._revise(txn_id, None, reason, bestaetigt=False, request_id=request_id)

    def restore_booking(
        self, txn_id: str, booking: Booking, *, reason: str, bestaetigt: bool = False,
    ) -> BookingVersion:
        """Restore fields after a removal by appending to the same history."""
        self._begin_write()
        latest = self.history(txn_id)
        if not latest or not latest[-1].removed:
            raise JournalDbError("Für diese Nummer gibt es keine entfernte Buchung.")
        return self._append(
            replace(latest[-1], version=latest[-1].version + 1, booking=booking,
                    recorded_at=datetime.now(UTC), reason=reason, removed=False),
            bestaetigt=bestaetigt,
        )

    def recent_versions(self, limit: int) -> tuple[BookingVersion, ...]:
        """Read a bounded list of booking versions, most recently recorded first."""
        rows = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung WHERE konto_id = ? "
            "ORDER BY erfasst_am DESC, txn_id DESC, fassung DESC LIMIT ?",
            (self._account_id, limit),
        )
        return tuple(self._read_version(row) for row in rows)

    def history(self, txn_id: str) -> tuple[BookingVersion, ...]:
        """Return every version of a booking, in order from first to last."""
        rows = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung WHERE konto_id = ? AND txn_id = ? ORDER BY fassung",
            (self._account_id, txn_id),
        )
        return tuple(self._read_version(row) for row in rows)

    def valid_bookings(self) -> tuple[BookingVersion, ...]:
        """Return current bookings in the ledger's order of day and transaction ID."""
        rows = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung_gueltig WHERE konto_id = ? ORDER BY datum, txn_id",
            (self._account_id,),
        )
        return tuple(self._read_version(row) for row in rows)

    def latest_bookings(self) -> tuple[BookingVersion, ...]:
        """Return the latest version per ID, including removals."""
        rows = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung AS b WHERE konto_id = ? AND fassung = ("
            "SELECT MAX(v.fassung) FROM buchung AS v WHERE v.konto_id = b.konto_id AND v.txn_id = b.txn_id"
            ") ORDER BY txn_id",
            (self._account_id,),
        )
        return tuple(self._read_version(row) for row in rows)

    def _begin_write(self) -> None:
        """Reserve the writer slot before reading a number or version to increment."""
        if not self._db.in_transaction:
            self._db.execute("BEGIN IMMEDIATE")

    def _replay(
        self, booking: Booking, *, txn_id: str | None = None, reason: str | None = None,
    ) -> BookingVersion | None:
        """Return the original version for an identical request, even after a later revision."""
        if not isinstance(booking.anfrage_id, str):
            return None
        row = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung WHERE konto_id = ? AND anfrage_id = ?",
            (self._account_id, booking.anfrage_id),
        ).fetchone()
        if row is None:
            return None
        stored = self._read_version(row)
        same_target = stored.version == 1 if txn_id is None else stored.version > 1 and stored.txn_id == txn_id
        # Fields first: comparing a signaling NaN raises.
        if same_target and stored.reason == reason and _field_error(booking) is None and stored.booking == booking:
            return stored
        raise BookingRejected(BookingCheck(errors=(BookingIssue(
            "request_id_conflict", "Die Anfrage-ID gehört bereits zu einer anderen Änderung.",
        ),)))

    def _revise(
        self, txn_id: str, booking: Booking | None, reason: str, *, bestaetigt: bool, request_id: str | None = None,
    ) -> BookingVersion:
        """Advance the latest active version while holding the write lock."""
        row = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung_gueltig WHERE konto_id = ? AND txn_id = ?",
            (self._account_id, txn_id),
        ).fetchone()
        if row is None:
            raise JournalDbError("Für diese Nummer gibt es keine gültige Buchung.")
        previous = self._read_version(row)
        proposed = BookingVersion(
            self._account_id, txn_id, previous.version + 1,
            booking if booking is not None else replace(previous.booking, anfrage_id=request_id),
            datetime.now(UTC), reason, booking is None,
        )
        return self._append(proposed, bestaetigt=bestaetigt)

    def _append(self, proposed: BookingVersion, *, bestaetigt: bool) -> BookingVersion:
        """Validate and insert one immutable version."""
        booking = proposed.booking
        instrument_exists = self._db.execute(
            "SELECT 1 FROM instrument WHERE konto_id = ? AND isin = ?", (self._account_id, booking.isin),
        ).fetchone() is not None
        check = check_booking(proposed, self.valid_bookings(), instrument_exists=instrument_exists)
        if check.errors or (check.warnings and bestaetigt is not True):
            raise BookingRejected(check)
        return self._insert_version(proposed)

    def _insert_version(self, proposed: BookingVersion) -> BookingVersion:
        """Insert a version after the caller validates the resulting journal."""
        booking = proposed.booking
        quantity, price, fee, tax, amount = (
            _decimal_text(value) for value in
            (booking.quantity, booking.price_eur, booking.fee_eur, booking.tax_eur, booking.amount_eur)
        )
        value = booking_check_value(booking.day, booking.isin, booking.kind, booking.quantity, booking.amount_eur)
        self._db.execute(
            f"INSERT INTO buchung (konto_id, {_BOOKING_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account_id, proposed.txn_id, proposed.version, _day_text(booking.day), booking.isin, booking.kind.value,
             quantity, price, fee, tax, amount, booking.reference, booking.broker_ref, booking.note,
             proposed.recorded_at.isoformat(), proposed.reason, int(proposed.removed), value, booking.anfrage_id),
        )
        return replace(proposed, check_value=value)

    def _read_version(self, row: tuple) -> BookingVersion:
        """Decode one selected database version and its exact values."""
        (txn_id, version, day, isin, kind, quantity, price, fee, tax, amount, reference, broker_ref, note,
         recorded_at, reason, removed, check_value, anfrage_id) = row
        booking = Booking(
            date.fromisoformat(day), isin, TransactionKind(kind), Decimal(quantity),
            amount_eur=_decimal_value(amount), price_eur=_decimal_value(price), fee_eur=_decimal_value(fee),
            tax_eur=_decimal_value(tax), reference=reference, broker_ref=broker_ref, note=note, anfrage_id=anfrage_id,
        )
        return BookingVersion(self._account_id, txn_id, version, booking, datetime.fromisoformat(recorded_at),
                              reason, bool(removed), check_value)
