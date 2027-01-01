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

_INSTRUMENT_COLUMNS = (
    "isin, name, typ, aktienform, anteilsklasse, basiswert_isin, kategorie, google_symbol, "
    "yahoo_symbol, yahoo_handelsplatz, waehrung, geprueft"
)
_INSTRUMENT_TYPES = {"Aktie": InstrumentType.STOCK, "ETF": InstrumentType.ETF, "Derivat": InstrumentType.DERIVATIVE}
_INSTRUMENT_LABELS = {kind: label for label, kind in _INSTRUMENT_TYPES.items()}
_BOOKING_COLUMNS = (
    "txn_id, fassung, datum, isin, art, stueck, kurs_eur, gebuehr_eur, steuern_eur, betrag_eur, "
    "bezug_txn_id, broker_ref, notiz, erfasst_am, grund, entfernt"
)
_AMOUNT_REQUIRED = {TransactionKind.BUY, TransactionKind.SAVINGS_PLAN, TransactionKind.SALE}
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

    def as_transaction(self) -> Transaction:
        """Return the ledger fields, with source row 0 because the database has no sheet rows."""
        booking = self.booking
        return Transaction(
            self.txn_id, booking.day, booking.isin, booking.kind, booking.quantity, 0,
            amount_eur=booking.amount_eur, reference=booking.reference, broker_ref=booking.broker_ref,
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


def _day_text(day: date) -> str:
    """Encode an execution or verification day as ISO date text."""
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("Ein Tag benötigt ein Datum.")
    return day.isoformat()


def _decimal_text(value: Decimal | None) -> str | None:
    """Encode an optional finite Decimal without rounding or relying on Decimal context."""
    if value is None:
        return None
    if not isinstance(value, Decimal):
        raise TypeError("Zahlen benötigen den Typ Decimal.")
    if not value.is_finite():
        raise ValueError("Zahlen müssen endlich sein.")
    text = format(value, "f") if value else "0"
    return text.rstrip("0").rstrip(".") if "." in text else text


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

    def add_instrument(self, record: InstrumentRecord) -> None:
        """Store an instrument, including its optional listing verification date."""
        self._db.execute(
            f"INSERT INTO instrument (konto_id, {_INSTRUMENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    def add_watchlist_entry(self, entry: WatchlistEntry) -> None:
        """Add one known instrument to the account's watchlist."""
        self._db.execute(
            "INSERT INTO watchlist (konto_id, isin, notiz, provisional) VALUES (?, ?, ?, ?)",
            (self._account_id, entry.isin, entry.note, entry.provisional),
        )

    def watchlist_entries(self) -> tuple[WatchlistEntry, ...]:
        """Return the account's watchlist entries by instrument ID."""
        rows = self._db.execute(
            "SELECT isin, notiz, provisional FROM watchlist WHERE konto_id = ? ORDER BY isin",
            (self._account_id,),
        )
        return tuple(WatchlistEntry(isin, note, bool(provisional)) for isin, note, provisional in rows)

    def add_manual_price(
        self, isin: str, price_eur: Decimal, *, source: PriceSource, day: date | None = None,
    ) -> None:
        """Append a manual price, with no quote day unless one was supplied."""
        price = _decimal_text(price_eur)
        if price is None or price_eur < 0:
            raise ValueError("Ein Kurs muss angegeben und darf nicht negativ sein.")
        day_text = _day_text(day) if day is not None else None
        self._begin_write()
        now = datetime.now(UTC).isoformat(timespec="microseconds")
        self._db.execute(
            "INSERT INTO kurs_manuell (konto_id, isin, nummer, datum, kurs_eur, quelle, erfasst_am) "
            "SELECT ?, ?, COALESCE(MAX(nummer), 0) + 1, ?, ?, ?, ? "
            "FROM kurs_manuell WHERE konto_id = ? AND isin = ?",
            (self._account_id, isin, day_text, price, source, now, self._account_id, isin),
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

    def add_derivative(self, inputs: DerivativeInputs) -> None:
        """Store the exact input values of one leverage row."""
        values = (
            inputs.factor_at_purchase, inputs.underlying_at_purchase, inputs.fx_at_purchase,
            inputs.price_at_purchase_eur, inputs.underlying_now, inputs.fx_now,
        )
        numbers = tuple(_decimal_text(value) for value in values)
        if any(value is None or value <= 0 for value in values):
            raise ValueError("Hebeldaten müssen vollständig und positiv sein.")
        self._db.execute(
            f"INSERT INTO derivat (konto_id, {_DERIVATIVE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    def add_booking(self, booking: Booking) -> BookingVersion:
        """Assign the next number using all versions, including removals."""
        self._begin_write()
        row = self._db.execute(
            "SELECT txn_id FROM buchung WHERE konto_id = ? "
            "ORDER BY length(ltrim(substr(txn_id, 2), '0')) DESC, ltrim(substr(txn_id, 2), '0') DESC LIMIT 1",
            (self._account_id,),
        ).fetchone()
        number = int(row[0][1:]) + 1 if row else 1
        return self._append(f"T{number:05d}", 1, booking, reason=None, removed=False)

    def correct_booking(self, txn_id: str, booking: Booking, *, reason: str) -> BookingVersion:
        """Append replacement fields under the existing ID of a valid booking."""
        return self._revise(txn_id, booking, reason)

    def remove_booking(self, txn_id: str, *, reason: str) -> BookingVersion:
        """Append a removal carrying the last valid booking's fields."""
        return self._revise(txn_id, None, reason)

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

    def _begin_write(self) -> None:
        """Reserve the writer slot before reading a number or version to increment."""
        if not self._db.in_transaction:
            self._db.execute("BEGIN IMMEDIATE")

    def _revise(self, txn_id: str, booking: Booking | None, reason: str) -> BookingVersion:
        """Advance the latest active version while holding the write lock."""
        self._begin_write()
        row = self._db.execute(
            f"SELECT {_BOOKING_COLUMNS} FROM buchung_gueltig WHERE konto_id = ? AND txn_id = ?",
            (self._account_id, txn_id),
        ).fetchone()
        if row is None:
            raise JournalDbError("Für diese Nummer gibt es keine gültige Buchung.")
        previous = self._read_version(row)
        return self._append(txn_id, previous.version + 1, booking or previous.booking,
                            reason=reason, removed=booking is None)

    def _append(
        self, txn_id: str, version: int, booking: Booking, *, reason: str | None, removed: bool
    ) -> BookingVersion:
        """Validate and insert one immutable version."""
        quantity, price, fee, tax, amount = (
            _decimal_text(value) for value in
            (booking.quantity, booking.price_eur, booking.fee_eur, booking.tax_eur, booking.amount_eur)
        )
        if quantity is None or booking.quantity <= 0:
            raise ValueError("Die Stückzahl muss positiv sein.")
        if amount is None and booking.kind in _AMOUNT_REQUIRED:
            raise ValueError("Für diese Buchungsart ist der Betrag erforderlich.")
        if (booking.amount_eur is not None and booking.amount_eur < 0
                or booking.price_eur is not None and booking.price_eur < 0):
            raise ValueError("Betrag und Kurs dürfen nicht negativ sein.")
        now = datetime.now(UTC)
        self._db.execute(
            f"INSERT INTO buchung (konto_id, {_BOOKING_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self._account_id, txn_id, version, _day_text(booking.day), booking.isin, booking.kind.value,
             quantity, price, fee, tax, amount, booking.reference, booking.broker_ref, booking.note,
             now.isoformat(), reason, int(removed)),
        )
        return BookingVersion(self._account_id, txn_id, version, booking, now, reason, removed)

    def _read_version(self, row: tuple) -> BookingVersion:
        """Decode one selected database version and its exact values."""
        (txn_id, version, day, isin, kind, quantity, price, fee, tax, amount, reference, broker_ref, note,
         recorded_at, reason, removed) = row
        booking = Booking(
            date.fromisoformat(day), isin, TransactionKind(kind), Decimal(quantity),
            amount_eur=_decimal_value(amount), price_eur=_decimal_value(price), fee_eur=_decimal_value(fee),
            tax_eur=_decimal_value(tax), reference=reference, broker_ref=broker_ref, note=note,
        )
        return BookingVersion(self._account_id, txn_id, version, booking, datetime.fromisoformat(recorded_at),
                              reason, bool(removed))
