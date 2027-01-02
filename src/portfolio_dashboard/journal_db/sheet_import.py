"""Plan and atomically apply an import of frozen Sheet cells."""

import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from graphlib import CycleError, TopologicalSorter

from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.models import SnapshotStatus, ValueStatus
from portfolio_dashboard.sheet_parser import (
    NumberLocale,
    _missing,
    _normal_header,
    _number,
)
from portfolio_dashboard.sheet_tables import (
    LEVERAGE_COLUMNS,
    TRANSACTION_COLUMNS,
    TableSchemaError,
    _isin,
    _rows,
    parse_leverage,
    parse_tables,
)
from portfolio_dashboard.watchlist_sheet import parse_watchlist_rows

from .bookings import (
    Booking,
    BookingVersion,
    DerivativeInputs,
    JournalRepository,
    WatchlistEntry,
)
from .database import active_journal_since
from .rules import _field_error, booking_check_value

_REJECTED_CODES = {"invalid_instrument", "duplicate_isin", "invalid_transaction", "invalid_manual_price", "invalid_leverage"}


@dataclass
class Report:
    """Counts and fixed diagnostics safe for command output."""

    new: int = 0
    unchanged: int = 0
    changed: int = 0
    missing: int = 0
    rejected: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def rejected_row(self, table: str, row: int | None, code: str) -> None:
        """Locate rejected input without including any data values."""
        self.rejected.append({"table": table, "row": row, "code": code})

    def warning(self, table: str, row: int | None, code: str) -> None:
        """Locate a warning without including parser messages or values."""
        self.warnings.append({"table": table, "row": row, "code": code})

    def differs(self, before: object, after: object) -> bool:
        """Count one valid row according to its database state."""
        if before == after:
            self.unchanged += 1
            return False
        if before is None:
            self.new += 1
        else:
            self.changed += 1
        return True

    def as_dict(self) -> dict:
        """Return the public report and count affected rows rather than findings."""
        return {
            "new": self.new, "unchanged": self.unchanged, "changed": self.changed, "missing": self.missing,
            "rejected": len({(issue["table"], issue["row"]) for issue in self.rejected}),
            "warnings": len(self.warnings), "rejections": self.rejected, "warning_details": self.warnings,
        }


def import_frozen(
    db: sqlite3.Connection, frozen: dict, *, apply: bool = False, allow_removals: bool = False,
) -> Report:
    """Validate against one SQLite snapshot and commit all writes together on request."""
    report = Report()
    repo = JournalRepository(db)
    with db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if apply and active_journal_since(db) is not None:
            report.rejected_row("journal", None, "journal_already_active")
            return report
        try:
            writes = _plan(repo, frozen, report, allow_removals=allow_removals)
        except TableSchemaError as exc:
            report.rejected_row(exc.table, 1, "invalid_schema")
        else:
            if apply and not report.rejected:
                for write in writes:
                    write()
    return report


def _plan(repo: JournalRepository, frozen: dict, report: Report, *, allow_removals: bool) -> list[Callable[[], None]]:
    """Construct the write order only from parsed rows and the locked database state."""
    raw = frozen["tables"]
    tables = parse_tables(raw["instrumente"], raw["transaktionen"], raw["kurse_manuell"])
    for warning in tables.warnings:
        record = report.rejected_row if warning.code in _REJECTED_CODES else report.warning
        record(warning.field, warning.source_row, warning.code)

    writes = []
    instruments = {record.isin: record for record in repo.instruments()}
    for record in tables.instruments:
        normalized = replace(record, source_row=0)
        if report.differs(instruments.get(record.isin), normalized):
            writes.append(partial(repo.add_instrument, normalized, update_existing=True))
        instruments[record.isin] = normalized

    prices = {(price.isin, price.day): price for price in tables.prices}
    for price in tables.prices:
        if price.isin not in instruments:
            report.rejected_row("kurse_manuell", price.source_row, "unknown_instrument")
    current_prices = {
        (isin, price.day): price.price_eur
        for isin in dict.fromkeys(isin for isin, _ in prices if isin in instruments)
        for price in repo.manual_prices(isin)
    }
    for key, price in prices.items():
        if price.isin in instruments and report.differs(current_prices.get(key), price.price_eur):
            writes.append(partial(
                repo.add_manual_price, price.isin, price.price_eur, day=price.day, source="import",
            ))

    if "derivate" in raw:
        for inputs in derivative_rows(raw["derivate"], instruments, report):
            if report.differs(repo.derivative(inputs.isin), inputs):
                writes.append(partial(repo.add_derivative, inputs, update_existing=True))
    if "watchlist" in raw:
        current = {entry.isin: entry for entry in repo.watchlist_entries()}
        for entry in watchlist_rows(raw["watchlist"], frozen["watchlist_header_row"], instruments, report):
            if report.differs(current.get(entry.isin), entry):
                writes.append(partial(repo.add_watchlist_entry, entry, update_existing=True))
    writes.extend(_booking_writes(
        repo, tables.transactions, raw["transaktionen"], instruments, report, allow_removals=allow_removals,
    ))
    return writes


def derivative_rows(rows, instruments, report: Report) -> Iterable[DerivativeInputs]:
    """Validate leverage with the Sheet reader and keep all six raw inputs."""
    leverage, warnings = parse_leverage(rows)
    for warning in warnings:
        report.rejected_row("derivate", warning.source_row, warning.code)
    rejected = {warning.source_row for warning in warnings}
    for row, cells in _rows(rows, LEVERAGE_COLUMNS, "derivate", 1):
        if row in rejected:
            continue
        isin = _isin(cells["isin"])
        if isin not in instruments:
            report.rejected_row("derivate", row, "unknown_instrument")
            continue
        numbers = [_number(cells[name], NumberLocale.GERMAN, euro=name == "kurs_kauf_eur")[0]
                   for name in LEVERAGE_COLUMNS[2:]]
        yield DerivativeInputs(isin, "Short" if leverage[isin].short else "Long", *numbers)


def watchlist_rows(rows, header_row, instruments, report: Report) -> Iterable[WatchlistEntry]:
    """Resolve watchlist membership using explicit ISINs and keep raw notes."""
    if not rows:
        return
    parsed = parse_watchlist_rows(
        rows[0], rows[1:], imported_at=datetime.now(UTC), number_locale=NumberLocale.GERMAN, header_row=header_row,
    )
    excluded = {item.source_row for item in parsed.excluded_rows if item.reason == "invalid_row"}
    for warning in parsed.snapshot.warnings:
        record = (
            report.rejected_row
            if parsed.snapshot.status is SnapshotStatus.FAILED or warning.source_row in excluded
            else report.warning
        )
        record("watchlist", warning.source_row, warning.code)
    headers = [_normal_header(cell) for cell in rows[0]]
    notes = [index for index, header in enumerate(headers) if header == "notiz"]
    if len(notes) > 1:
        report.rejected_row("watchlist", header_row, "duplicate_column")
        return
    # The display reader ignores notes and treats invalid ISIN cells as empty.
    raw_columns = [index for index, header in enumerate(headers) if header in {"isin", "notiz"}]
    for item in parsed.excluded_rows:
        if item.reason == "empty":
            cells = rows[item.source_row - header_row]
            if any(index < len(cells) and not _missing(cells[index]) for index in raw_columns):
                report.rejected_row("watchlist", item.source_row, "invalid_name")
    seen = set()
    for item in parsed.snapshot.items:
        row, isin = item.source_row, item.isin
        if isin not in instruments:
            report.rejected_row("watchlist", row, "unknown_instrument")
        elif isin in seen:
            report.rejected_row("watchlist", row, "duplicate_isin")
        else:
            cells = rows[row - header_row]
            note = cells[notes[0]] if notes and notes[0] < len(cells) else None
            if note is not None and not isinstance(note, str):
                report.rejected_row("watchlist", row, "invalid_note")
                continue
            seen.add(isin)
            yield WatchlistEntry(isin, note or None, instruments[isin].verified_on is None)


def _booking_writes(repo, transactions, rows, instruments, report, *, allow_removals) -> Iterable[Callable[[], None]]:
    """Validate the final ledger and order the version inserts under SQL constraints."""
    previous = {version.txn_id: version for version in repo.latest_bookings()}
    raw = dict(_rows(rows, TRANSACTION_COLUMNS, "transaktionen", 1))
    row_numbers = {}
    active = {key: version for key, version in previous.items() if not version.removed}
    changes = {}
    now = datetime.now(UTC)
    for txn in transactions:
        key, row = txn.txn_id, txn.source_row
        if key in row_numbers:
            report.rejected_row("transaktionen", row_numbers[key], "duplicate_txn_id")
            report.rejected_row("transaktionen", row, "duplicate_txn_id")
            continue
        row_numbers[key] = row
        booking = _parse_booking(txn, raw[row], instruments, report)
        if booking is None:
            continue
        old = previous.get(key)
        comparable = replace(old.booking, anfrage_id=None) if old else None
        if old is not None and old.removed:
            report.changed += 1
        elif not report.differs(comparable, booking):
            continue
        version = BookingVersion(1, key, old.version + 1 if old else 1, booking, now, "import" if old else None, False)
        active[key] = changes[key] = version

    missing = {key for key, version in previous.items() if not version.removed and key not in row_numbers}
    report.missing = len(missing)
    if allow_removals:
        for key in sorted(missing):
            old = active.pop(key)
            changes[key] = BookingVersion(
                1, key, old.version + 1, replace(old.booking, anfrage_id=None), now, "import", True,
            )

    if report.rejected:
        return
    # Internal ledger row numbers must be positive, including for DB-only bookings.
    ledger_rows = list(active)
    ledger = build_ledger([
        replace(active[key].as_transaction(), source_row=index)
        for index, key in enumerate(ledger_rows, start=1)
    ])
    for warning in ledger.warnings:
        report.rejected_row("transaktionen", row_numbers.get(ledger_rows[warning.source_row - 1]), warning.code)
    if ledger.warnings:
        return

    hashes = {}
    for key, version in active.items():
        b = version.booking
        hashes[key] = booking_check_value(b.day, b.isin, b.kind, b.quantity, b.amount_eur)
    counts = Counter(hashes.values())
    for key, version in changes.items():
        if not version.removed and not version.booking.broker_ref and counts[hashes[key]] > 1:
            report.warning("transaktionen", row_numbers[key], "moegliche_dublette")

    # Release each existing broker reference before the version that takes it over.
    holders = {
        v.booking.broker_ref: key for key, v in previous.items() if not v.removed and v.booking.broker_ref
    }
    order = TopologicalSorter()
    for key, version in changes.items():
        holder = holders.get(version.booking.broker_ref)
        if not version.removed and holder is not None and holder != key:
            order.add(key, holder)
        else:
            order.add(key)
    try:
        ordered = tuple(order.static_order())
    except CycleError as exc:
        for key in dict.fromkeys(exc.args[1]):
            report.rejected_row("transaktionen", row_numbers[key], "broker_ref_cycle")
        return
    for key in ordered:
        yield partial(repo._insert_version, changes[key])


def _parse_booking(txn, cells, instruments, report) -> Booking | None:
    """Recover the two raw booking fields and check database-specific constraints."""
    fee, status = _number(cells["gebuehr_eur"], NumberLocale.GERMAN, euro=True)
    note = cells["notiz"]
    booking = Booking(
        txn.day, txn.isin, txn.kind, txn.quantity, txn.amount_eur, txn.price_eur, fee, txn.tax_eur,
        txn.reference, txn.broker_ref, note or None,
    )
    if not re.fullmatch(r"T[0-9]{5,}", txn.txn_id):
        code = "invalid_txn_id"
    elif txn.isin not in instruments:
        code = "unknown_instrument"
    elif status is ValueStatus.INVALID:
        code = "invalid_fee"
    elif note is not None and not isinstance(note, str):
        code = "invalid_note"
    elif error := _field_error(booking):
        code = error.code
    else:
        return booking
    report.rejected_row("transaktionen", txn.source_row, code)
    return None
