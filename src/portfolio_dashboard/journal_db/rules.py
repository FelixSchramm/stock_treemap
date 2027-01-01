"""Booking checks shared by the journal write paths."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import TYPE_CHECKING

from portfolio_dashboard.ledger import TransactionKind, build_ledger

if TYPE_CHECKING:
    from .bookings import Booking, BookingVersion


@dataclass(frozen=True, slots=True)
class BookingIssue:
    """Fixed code and text, with the matching booking ID for a duplicate warning."""

    code: str
    message: str
    txn_id: str | None = None


@dataclass(frozen=True, slots=True)
class BookingCheck:
    """Findings from the proposed change to the active journal."""

    errors: tuple[BookingIssue, ...] = ()
    warnings: tuple[BookingIssue, ...] = ()


class BookingRejected(ValueError):
    """The write was refused because of errors or unconfirmed warnings."""

    def __init__(self, check: BookingCheck) -> None:
        """Expose findings to the caller without adding booking values to the message."""
        self.check = check
        super().__init__((check.errors or check.warnings)[0].message)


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


def booking_check_value(day: date, isin: str, kind: TransactionKind, quantity: Decimal, amount: Decimal | None) -> str:
    """Hash the unambiguous canonical encoding of the five duplicate-check fields."""
    fields = (_day_text(day), isin, kind.value, _decimal_text(quantity), _decimal_text(amount))
    return sha256(json.dumps(fields, separators=(",", ":")).encode("ascii")).hexdigest()


def _field_error(booking: Booking) -> BookingIssue | None:
    """Validate fields before passing the booking to the FIFO ledger."""
    _day_text(booking.day)
    if not isinstance(booking.kind, TransactionKind):
        return BookingIssue("invalid_kind", "Die Buchungsart ist unbekannt.")
    try:
        for value in (booking.quantity, booking.amount_eur, booking.price_eur, booking.fee_eur, booking.tax_eur):
            _decimal_text(value)
    except ValueError:
        return BookingIssue("invalid_decimal", "Zahlen müssen endlich sein.")
    if booking.quantity is None or booking.quantity <= 0:
        return BookingIssue("invalid_quantity", "Die Stückzahl muss positiv sein.")
    if ((booking.amount_eur is not None and booking.amount_eur < 0)
            or (booking.price_eur is not None and booking.price_eur < 0)):
        return BookingIssue("invalid_amount_or_price", "Betrag und Kurs dürfen nicht negativ sein.")
    if booking.reference and booking.kind is not TransactionKind.TRANSFER_IN:
        return BookingIssue("invalid_reference", "Nur eine Einbuchung darf auf eine Ausbuchung verweisen.")
    if booking.anfrage_id is not None and (not isinstance(booking.anfrage_id, str) or not booking.anfrage_id):
        return BookingIssue("invalid_request_id", "Die Anfrage-ID muss ein nicht leerer Text sein.")
    return None


def check_booking(
    proposed: BookingVersion, current: Sequence[BookingVersion], *, instrument_exists: bool,
) -> BookingCheck:
    """Report errors the change would cause in the account journal, or a possible duplicate."""
    if not proposed.removed and not instrument_exists:
        return BookingCheck(errors=(BookingIssue("unknown_instrument", "Das Instrument fehlt im Journal."),))
    if not proposed.removed and (error := _field_error(proposed.booking)) is not None:
        return BookingCheck(errors=(error,))
    others = [version for version in current if version.txn_id != proposed.txn_id]
    active = others if proposed.removed else [proposed, *others]

    # The position serves as source row, so that each ledger warning leads back to its instrument.
    ledger = build_ledger([replace(version.as_transaction(), source_row=row) for row, version in enumerate(active, 1)])
    if ledger.warnings:
        # An instrument that was inconsistent before must block neither other bookings nor its own repair.
        tolerated = build_ledger([version.as_transaction() for version in current]).invalid
        if not proposed.removed:
            tolerated -= {proposed.booking.isin}
        errors = tuple(dict.fromkeys(
            BookingIssue(warning.code, warning.message) for warning in ledger.warnings
            if active[warning.source_row - 1].booking.isin not in tolerated
        ))
        if errors:
            return BookingCheck(errors=errors)

    booking = proposed.booking
    if not proposed.removed and not booking.broker_ref:
        value = booking_check_value(booking.day, booking.isin, booking.kind, booking.quantity, booking.amount_eur)
        for version in others:
            if version.check_value == value:
                return BookingCheck(warnings=(BookingIssue(
                    "moegliche_dublette", "Eine mögliche Dublette ist bereits im Journal.", version.txn_id,
                ),))
    return BookingCheck()
