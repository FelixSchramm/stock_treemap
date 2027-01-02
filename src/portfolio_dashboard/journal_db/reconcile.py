"""Compare a frozen Sheet export with one read-only journal snapshot."""

import json
import os
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Set
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from decimal import Decimal, localcontext
from enum import Enum
from pathlib import Path
from uuid import uuid4

from portfolio_dashboard.ledger import Transaction, build_ledger
from portfolio_dashboard.models import ValueStatus
from portfolio_dashboard.sheet_parser import NumberLocale, _number
from portfolio_dashboard.sheet_tables import (
    TRANSACTION_COLUMNS,
    TableSchemaError,
    _rows,
    parse_tables,
)
from portfolio_dashboard.valuations import _total

from .bookings import JournalRepository
from .database import JournalDbError
from .frozen import FrozenExportError, check_export_target
from .sheet_import import Report, derivative_rows, watchlist_rows


@dataclass
class Reconciliation:
    """Keep operator details separate from the public counts and codes."""

    differences: list[dict] = field(default_factory=list)
    equal_invalid: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def compare(self, code: str, sheet: dict, database: dict, *, skip: Set[str] = frozenset()) -> None:
        """Record one difference per ISIN and comparison code."""
        for isin in sorted((sheet.keys() | database.keys()) - skip):
            before, after = sheet.get(isin), database.get(isin)
            if before != after:
                self.differences.append({"code": code, "isin": isin, "sheet": before, "database": after})

    def summary(self) -> dict:
        """Return the only reconciliation data allowed on the terminal."""
        return {
            "differences": len(self.differences),
            "codes": dict(Counter(item["code"] for item in self.differences)),
            "equal_invalid": len(self.equal_invalid),
        }


def reconcile_frozen(db: sqlite3.Connection, frozen: dict) -> Reconciliation:
    """Compare the parsed Sheet and all active database inputs without writing."""
    report = Reconciliation()
    diagnostics = Report()
    raw = frozen["tables"]
    try:
        tables = parse_tables(raw["instrumente"], raw["transaktionen"], raw["kurse_manuell"])
        instruments = {item.isin: replace(item, source_row=0) for item in tables.instruments}
        derivatives = {}
        if "derivate" in raw:
            derivatives = {item.isin: item for item in derivative_rows(raw["derivate"], instruments, diagnostics)}
        watchlist = {
            item.isin: item for item in watchlist_rows(
                raw.get("watchlist", []), frozen["watchlist_header_row"], instruments, diagnostics,
            )
        }
    except TableSchemaError as exc:
        report.differences.append({"code": "invalid_schema", "table": exc.table, "row": 1})
        return report

    for warning in tables.warnings:
        # A malformed trade price is outside the ledger and the stored manual prices.
        if warning.code != "invalid_trade_price":
            diagnostics.rejected_row(warning.field, warning.source_row, warning.code)
    booking_cells = dict(_rows(raw["transaktionen"], TRANSACTION_COLUMNS, "transaktionen", 1))
    fees = []
    for txn in tables.transactions:
        fee, status = _number(booking_cells[txn.source_row]["gebuehr_eur"], NumberLocale.GERMAN, euro=True)
        if status is ValueStatus.INVALID:
            diagnostics.rejected_row("transaktionen", txn.source_row, "invalid_fee")
        if txn.isin not in instruments:
            diagnostics.rejected_row("transaktionen", txn.source_row, "unknown_instrument")
        fees.append(fee)
    report.differences.extend(diagnostics.rejected)
    sheet_prices = defaultdict(dict)
    for price in tables.prices:
        sheet_prices[price.isin][_price_day(price.day)] = price.price_eur

    repo = JournalRepository(db)
    with db:
        db.execute("BEGIN")
        db_instruments = {item.isin: item for item in repo.instruments()}
        versions = repo.valid_bookings()
        db_prices = {
            isin: prices for isin in db_instruments
            if (prices := {_price_day(p.day): p.price_eur for p in repo.manual_prices(isin)})
        }
        db_derivatives = {
            isin: item for isin in db_instruments if (item := repo.derivative(isin)) is not None
        }
        db_watchlist = {item.isin: item for item in repo.watchlist_entries()}

    db_transactions = tuple(
        replace(version.as_transaction(), source_row=row) for row, version in enumerate(versions, 1)
    )
    _compare_ledgers(report, tables.transactions, db_transactions)
    for code, values, db_values in (
        ("gebuehren", fees, (version.booking.fee_eur for version in versions)),
        ("steuern", (txn.tax_eur for txn in tables.transactions), (txn.tax_eur for txn in db_transactions)),
    ):
        report.compare(code, _totals(tables.transactions, values), _totals(db_transactions, db_values))
    report.compare("instrument", instruments, db_instruments)
    report.compare("watchlist", watchlist, db_watchlist)
    report.compare("kurse_manuell", sheet_prices, db_prices)
    report.compare("derivate", derivatives, db_derivatives)
    return report


def _price_day(day: date | None) -> str:
    """Key prices by quote day, including one undated price."""
    return day.isoformat() if day is not None else "undatiert"


def _totals(transactions, values) -> dict[str, Decimal | None]:
    """Sum booked values exactly and preserve the absence of a recorded value."""
    grouped = defaultdict(list)
    for txn, value in zip(transactions, values, strict=True):
        if value is not None:
            grouped[txn.isin].append(value)
    return {isin: _total(tuple(amounts)) for isin, amounts in grouped.items()}


def _compare_ledgers(
    report: Reconciliation, sheet: tuple[Transaction, ...], database: tuple[Transaction, ...],
) -> None:
    """Compare FIFO outputs at the same precision and match invalid reasons by ISIN."""
    amounts = [
        amount for txn in (*sheet, *database)
        for amount in (txn.quantity, txn.amount_eur) if amount
    ]
    with localcontext() as context:
        if amounts:
            # Keep all input places in sums, with guard digits for FIFO allocations.
            span = max(a.adjusted() for a in amounts) - min(a.as_tuple().exponent for a in amounts)
            context.prec += span + len(str(len(amounts)))
        left, right = _ledger_fields(sheet), _ledger_fields(database)
    sheet_invalid, db_invalid = left.pop("ungueltig"), right.pop("ungueltig")
    report.compare("ungueltig", sheet_invalid, db_invalid)
    report.equal_invalid = {
        isin: codes for isin, codes in sorted(sheet_invalid.items()) if codes == db_invalid.get(isin)
    }
    for code, values in left.items():
        report.compare(code, values, right[code], skip=sheet_invalid.keys() | db_invalid.keys())


def _ledger_fields(transactions: tuple[Transaction, ...]) -> dict[str, dict]:
    """Group holdings, open lots, disposals and ledger error codes for comparison."""
    ledger = build_ledger(transactions)
    by_row = {txn.source_row: txn.isin for txn in transactions}
    invalid = defaultdict(set)
    lots = defaultdict(list)
    sales = defaultdict(list)
    for warning in ledger.warnings:
        invalid[by_row[warning.source_row]].add(warning.code)
    for lot in ledger.lots:
        lots[lot.isin].append(lot)
    for sale in ledger.sales:
        # Sale equality omits the transaction ID. Keep it with the result for this comparison.
        sales[sale.isin].append(asdict(sale))
    return {
        "ungueltig": {isin: tuple(sorted(codes)) for isin, codes in invalid.items()},
        "bestand": {isin: holding.quantity for isin, holding in ledger.holdings.items() if holding.quantity},
        "einstand": {
            isin: holding.remaining_cost_eur for isin, holding in ledger.holdings.items()
            if holding.remaining_cost_eur
        },
        "lose": lots,
        "verkaeufe": sales,
    }


def check_report_target(path: Path) -> Path:
    """Require a new private report file outside every checkout."""
    try:
        return check_export_target(path)
    except FrozenExportError as exc:
        code = "report_exists" if str(exc) == "export_exists" else "report_location"
        raise FrozenExportError(code) from None
    except (JournalDbError, RuntimeError):
        raise FrozenExportError("report_location") from None


def save_report(path: Path, report: Reconciliation) -> None:
    """Publish a complete mode-0600 JSON report without replacing any existing file."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Revalidate after opening and keep every write relative to that directory.
        check_report_target(path)
        if not os.path.samestat(os.fstat(directory), path.parent.lstat()):
            raise FrozenExportError("report_location")
        temp_name = f".reconcile-{uuid4().hex}.tmp"
        fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                os.fchmod(output.fileno(), 0o600)
                json.dump(asdict(report), output, default=_json_value, allow_nan=False)
                output.write("\n")
            try:
                os.link(temp_name, path.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                raise FrozenExportError("report_exists") from None
        finally:
            os.unlink(temp_name, dir_fd=directory)
    finally:
        os.close(directory)


def _json_value(value: object) -> object:
    """Encode private typed fields while retaining exact decimal digits."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError("Unsupported report value")
