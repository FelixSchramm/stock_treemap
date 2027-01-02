"""Preview and confirm MCP bookings against the active SQLite journal."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from pathlib import Path
from secrets import token_urlsafe

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.booking_plan import (
    TOLERANCE_EUR,
    BookingEffect,
    PlanIssue,
    PlanIssueSeverity,
    SaleCostSummary,
    _clean_optional_text,
    _error,
    _fmt_eur,
    _parse_kind,
    _resolve_amount,
    _round_eur,
    _warning,
)
from portfolio_dashboard.config import SourceKind
from portfolio_dashboard.correction_plan import compute_affected_sales
from portfolio_dashboard.depot_row_plan import validate_new_instrument_fields
from portfolio_dashboard.journal_db import backup
from portfolio_dashboard.journal_db.bookings import (
    Booking,
    BookingVersion,
    JournalRepository,
)
from portfolio_dashboard.journal_db.database import (
    JournalDbError,
    active_journal_since,
    open_current_journal,
)
from portfolio_dashboard.journal_db.rules import (
    BookingRejected,
    booking_check_value,
    check_booking,
)
from portfolio_dashboard.journal_db.sheet_copy import (
    COPY_PENDING_MESSAGE,
    CopyOutcome,
)
from portfolio_dashboard.ledger import (
    INFLOWS,
    Transaction,
    TransactionKind,
    build_ledger,
)
from portfolio_dashboard.request_client import LocalRequestClient
from portfolio_dashboard.sheet_tables import InstrumentRecord, _isin

from .booking_tools import (
    _BERLIN,
    _NEW_POSITION_FIELDS,
    _TOKEN_RE,
    BATCH_ALL_SKIPPED_NOTE,
    BATCH_EMPTY_MESSAGE,
    BATCH_PREVIEW_ERRORS_NOTE,
    BATCH_ROWS_INVALID_MESSAGE,
    BATCH_TOO_LARGE_MESSAGE,
    BOOKING_DISABLED_MESSAGE,
    DEFAULT_LIST_CHANGES_LIMIT,
    INVALID_ACCEPT_WARNINGS_MESSAGE,
    INVALID_LIMIT_MESSAGE,
    INVALID_REMOVE_MESSAGE,
    JOURNAL_CHANGED_MESSAGE,
    JOURNAL_READ_ERROR_MESSAGE,
    MAX_BATCH_ROWS,
    MAX_LIST_CHANGES_LIMIT,
    MAX_PREVIEWS,
    PREVIEW_ERRORS_NOTE,
    PREVIEW_TOKEN_EXPIRED_MESSAGE,
    PREVIEW_TOKEN_INVALID_MESSAGE,
    PREVIEW_TOKEN_UNKNOWN_MESSAGE,
    PREVIEW_TTL,
    PREVIEW_WARNINGS_NOTE,
    READBACK_FAILED_MESSAGE,
    READBACK_MISMATCH_MESSAGE,
    REFRESH_QUEUE_FAILED_MESSAGE,
    _BookingRefresh,
    _copy_result,
    _disabled_commit_payload,
    _disabled_preview_payload,
    _hash_token,
    _matches_existing_transaction,
    _not_queued_refresh_payload,
    _parse_batch_row,
    _parse_correction_changes,
    _parse_iso_date,
    _parse_optional_decimal,
    _ParsedBatchRow,
    _serialize_affected_sale,
    _serialize_batch_issue,
    _serialize_decimal_opt,
    _serialize_effect,
    _serialize_issue,
    _units_at,
)

logger = logging.getLogger(__name__)

_INACTIVE = "Die Journaldatenbank ist nicht als aktives Journal markiert."
_READY = (
    "Vorschau speichert nichts in der Journaldatenbank. Zeige alle Buchungen, Auswirkungen und "
    "Warnungen vollständig an. Rufe commit_booking(token) erst nach einem ausdrücklichen Ja "
    "zu genau dieser Vorschau auf."
)
_BATCH_WARNINGS = (
    "Die Sammelvorschau enthält unbestätigte Warnungen. Zeige alle Warnungen an und setze "
    "accept_warnings=true in jeder ausdrücklich bestätigten Zeile einer neuen Vorschau."
)
_WRITE_FAILED = "Buchung konnte in der Journaldatenbank nicht gespeichert werden."
_BACKUP_PENDING = "Die Buchung ist gespeichert. Die Sicherung ist noch nicht abgeschlossen."
_REPLAY_PENDING = "Der Status nach dem Speichern ist nach dem Neustart unbekannt."
_WRITTEN = "Buchung in der Journaldatenbank gespeichert."
_ALREADY_WRITTEN = "Die Buchung ist bereits in der Journaldatenbank gespeichert."


@dataclass(frozen=True, slots=True, repr=False)
class _Entry:
    """One validated booking and any instrument created with it."""

    booking: BookingVersion
    instrument: InstrumentRecord | None
    summary: dict[str, object]
    confirmed: bool


@dataclass(slots=True, repr=False)
class _Preview:
    """Exact plan, state and expiry for a single-use token."""

    entries: tuple[_Entry, ...]
    fingerprint: str
    expires_at: datetime
    batch: bool
    result: dict[str, object] | None = None
    price: _ManualPrice | None = None


@dataclass(frozen=True, slots=True, repr=False)
class _ManualPrice:
    """One exact price to record on the stated quote day."""

    isin: str
    day: date
    price_eur: Decimal


_EDIT_FIELDS = {
    "date": "day", "units": "quantity", "isin": "isin", "kind": "kind",
    "price_eur": "price_eur", "amount_eur": "amount_eur", "fee_eur": "fee_eur",
    "tax_eur": "tax_eur", "broker_ref": "broker_ref", "note": "note",
}
_CHANGE_ID = re.compile(r"T[0-9]{5,19}:[1-9][0-9]{0,17}")


def _bounded(value: Decimal) -> bool:
    """Bound the fixed-point representation shared by booking and price previews."""
    return value.adjusted() <= 100 and value.as_tuple().exponent >= -100


def _booking(row: _ParsedBatchRow, today: date, issues: list[PlanIssue]) -> Booking | None:
    """Apply the shared trade amount rules with bounded exact decimal input."""
    values = (row.units, row.price_eur, row.amount_eur, row.fee_eur, row.tax_eur, row.fifo_cost_eur)
    if any(value is not None and not _bounded(value)
           for value in values):
        issues.append(_error("invalid_decimal", "Zahlenwert liegt außerhalb des unterstützten Bereichs."))
        return None
    if row.day > today:
        issues.append(_error("future_day", "Buchungsdatum liegt in der Zukunft."))
    if row.units <= 0:
        issues.append(_error("invalid_units", "Stückzahl muss eine positive Zahl sein."))
    if any(value is not None and value < 0 for value in (row.price_eur, row.amount_eur, row.fee_eur, row.fifo_cost_eur)):
        issues.append(_error("invalid_amount", "Kurs, Betrag, Gebühr und FIFO-Einstand dürfen nicht negativ sein."))
    inflow = row.parsed_kind in INFLOWS
    if inflow and row.tax_eur not in (None, Decimal(0)):
        issues.append(_error("unexpected_tax", "Bei Kauf oder Sparplan muss steuern_eur leer bleiben."))
    if inflow and row.fifo_cost_eur is not None:
        issues.append(_error("unexpected_fifo_cost", "Ein FIFO-Einstand vom Beleg ist nur bei einem Verkauf zulässig."))
    if issues:
        return None
    amount, fee = _resolve_amount(
        kind=row.parsed_kind, units=row.units, price_eur=row.price_eur,
        amount_eur=row.amount_eur, fee_eur=row.fee_eur, issues=issues,
    )
    if amount is None or issues:
        return None
    return Booking(
        row.day, row.isin, row.parsed_kind, row.units, amount_eur=amount, price_eur=row.price_eur,
        fee_eur=fee, tax_eur=None if inflow else row.tax_eur or Decimal(0),
        broker_ref=row.broker_ref, note=row.note,
    )


def _effect(
    txn: Transaction, current: list[Transaction], statement_cost: Decimal | None, warnings: list[PlanIssue],
) -> BookingEffect:
    """Calculate chronological quantity, cost and realised result with the journal ledger."""
    earlier = [item for item in current if (item.day, item.txn_id) < (txn.day, txn.txn_id)]
    before = build_ledger(earlier).holdings.get(txn.isin)
    after = build_ledger([*earlier, txn])
    holding = after.holdings.get(txn.isin)
    units_before = before.quantity if before else Decimal(0)
    units_after = holding.quantity if holding else Decimal(0)
    cost_before = before.remaining_cost_eur if before else Decimal(0)
    cost_after = holding.remaining_cost_eur if holding else Decimal(0)
    sale = None
    if txn.kind is TransactionKind.SALE:
        result = next(item for item in after.sales if item.txn_id == txn.txn_id)
        cost = _round_eur(result.cost_eur)
        tax = txn.tax_eur or Decimal(0)
        if statement_cost is not None and (difference := abs(_round_eur(statement_cost) - cost)) > TOLERANCE_EUR:
            warnings.append(_warning(
                "fifo_cost_difference",
                f"FIFO-Einstand laut Beleg ({_fmt_eur(statement_cost)}) weicht vom "
                f"berechneten Wert ({_fmt_eur(cost)}) ab (Differenz {_fmt_eur(difference)}).",
            ))
        sale = SaleCostSummary(
            cost, "berechnet", True, _round_eur(result.realized_eur), tax,
            _round_eur(result.realized_eur - tax),
        )
    return BookingEffect(
        units_before, units_after - units_before, units_after,
        _round_eur(cost_before), _round_eur(cost_after - cost_before), _round_eur(cost_after),
        False, sale is not None and units_after == 0, sale,
    )


def _row_summary(row: _ParsedBatchRow, txn: Transaction, booking: Booking) -> dict[str, object]:
    """Describe the stored fields without a Sheet location or formulas."""
    return {
        "row_index": row.input_index,
        "row_number": row.input_index + 1,
        "txn_id": txn.txn_id,
        "new_row": {
            "txn_id": txn.txn_id, "datum": txn.day.isoformat(), "isin": txn.isin, "art": txn.kind.value,
            "stueck": _serialize_decimal_opt(txn.quantity), "betrag_eur": _serialize_decimal_opt(txn.amount_eur),
            "kurs_eur": _serialize_decimal_opt(txn.price_eur), "gebuehr_eur": _serialize_decimal_opt(booking.fee_eur),
            "steuern_eur": _serialize_decimal_opt(txn.tax_eur), "broker_ref": txn.broker_ref, "notiz": booking.note,
        },
    }


def _booking_fields(booking: Booking) -> dict[str, object]:
    """Expose the editable booking fields and omit internal receipt metadata."""
    return {
        label: (value.isoformat() if isinstance(value, date) else
                _serialize_decimal_opt(value) if isinstance(value, Decimal) else
                value.value if isinstance(value, TransactionKind) else value)
        for label, name in _EDIT_FIELDS.items()
        if (value := getattr(booking, name)) is not None
    }


def _corrected_booking(
    before: Booking, fields: dict[str, object], today: date, issues: list[PlanIssue],
) -> Booking | None:
    """Apply the shared trade rules while preserving untouched journal fields."""
    if not fields or fields.keys() - _EDIT_FIELDS.keys():
        raise ToolError("Änderungen fehlen oder enthalten nicht unterstützte Felder.")
    if _parse_kind(before.kind.value) is None:
        raise ToolError("Diese Buchungsart kann nur entfernt werden.")
    updates = {_EDIT_FIELDS[name]: value for name, value in fields.items()}
    for name in ("broker_ref", "note"):
        if name in updates:
            updates[name] = _clean_optional_text(updates[name], name, issues)
    if issues:
        return None
    if "isin" in updates:
        updates["isin"] = _isin(updates["isin"])
        if updates["isin"] is None:
            raise ToolError("ISIN fehlt oder hat kein gültiges Format.")
    if "kind" in updates:
        updates["kind"] = _parse_kind(updates["kind"])
        if updates["kind"] is None:
            raise ToolError("Erlaubt sind Kauf, Sparplan und Verkauf.")
    edited = replace(before, **updates, anfrage_id=None)
    if edited.day > today or edited.quantity is None or edited.quantity <= 0:
        raise ToolError("Das Buchungsdatum und die positive Stückzahl müssen gültig sein.")
    if "tax_eur" in updates and edited.kind in INFLOWS and edited.tax_eur not in (None, Decimal(0)):
        raise ToolError("Bei Kauf oder Sparplan muss steuern_eur leer bleiben.")
    if not ({"units", "price_eur", "amount_eur", "fee_eur", "kind"} & fields.keys()):
        if edited.tax_eur is not None and not _bounded(edited.tax_eur):
            raise ToolError("Zahlenwert liegt außerhalb des unterstützten Bereichs.")
        return edited

    amount = edited.amount_eur
    if "amount_eur" not in fields:
        if edited.price_eur is not None:
            amount = None
        elif "units" in fields:
            issues.append(_warning("amount_kept", "Der bisherige Betrag wurde mangels Kurs beibehalten."))
    fee = edited.fee_eur
    keep_blank_fee = False
    if "fee_eur" not in fields and fee is None and edited.kind is before.kind and edited.kind in INFLOWS:
        # Without a price the amount is taken as given; otherwise a default fee in it must stay visible.
        keep_blank_fee = edited.price_eur is None
        if before.price_eur is not None and before.amount_eur is not None:
            implied_fee = before.amount_eur - before.quantity * before.price_eur
            if implied_fee >= 0:
                fee, keep_blank_fee = implied_fee, True
    price_issues: list[PlanIssue] = []
    row = _ParsedBatchRow(
        0, edited.isin, edited.day, edited.kind.value, edited.kind, edited.quantity,
        edited.price_eur, amount, fee,
        edited.tax_eur if edited.kind not in INFLOWS or "tax_eur" in fields else None,
        None, edited.broker_ref, edited.note,
    )
    resolved = _booking(row, today, price_issues)
    issues.extend(price_issues)
    if resolved is not None and keep_blank_fee:
        resolved = replace(resolved, fee_eur=None)
    return resolved


class DatabaseBookingService(_BookingRefresh):
    """Keep previews in memory and use immutable request IDs for committed retries."""

    def __init__(
        self, path: Path, *, source: SourceKind, writes_enabled: bool,
        refresh_client: LocalRequestClient | None = None,
        sheet_copy_runner: Callable[[], CopyOutcome] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind the service to one configured journal path and source."""
        super().__init__(refresh_client, clock, MAX_PREVIEWS)
        self._path = path
        self.enabled = writes_enabled and source is SourceKind.JOURNAL_DB
        self._sheet_copy_runner = sheet_copy_runner
        self._previews: dict[str, _Preview] = {}

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[tuple[sqlite3.Connection, str]]:
        """Require the active marker under the same lock as the read or write."""
        try:
            with closing(open_current_journal(self._path, read_only=not write)) as db, db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                since = active_journal_since(db)
                if since is None:
                    raise ToolError(_INACTIVE)
                yield db, since
        except BookingRejected:
            raise ToolError(JOURNAL_CHANGED_MESSAGE) from None
        except (JournalDbError, sqlite3.Error, ValueError, DecimalException, OverflowError):
            raise ToolError(_WRITE_FAILED if write else JOURNAL_READ_ERROR_MESSAGE) from None

    def preview_booking(self, *, booking_date: str, accept_warnings: bool = False, **fields: object) -> dict[str, object]:
        """Preview a single booking with the existing MCP field names."""
        return self._preview([{**fields, "date": booking_date}], accept_warnings=accept_warnings, batch=False)

    def preview_bookings(self, rows: list[object], *, accept_warnings: bool = False) -> dict[str, object]:
        """Preview one batch with row-specific acknowledgments of warnings."""
        return self._preview(rows, accept_warnings=accept_warnings, batch=True)

    def _preview(self, rows: list[object], *, accept_warnings: bool, batch: bool) -> dict[str, object]:
        """Plan in ledger order against a single read-only snapshot."""
        if not self.enabled:
            return _disabled_preview_payload(BOOKING_DISABLED_MESSAGE)
        if type(accept_warnings) is not bool:
            raise ToolError(INVALID_ACCEPT_WARNINGS_MESSAGE)
        if not isinstance(rows, list):
            raise ToolError(BATCH_ROWS_INVALID_MESSAGE)
        if not rows:
            raise ToolError(BATCH_EMPTY_MESSAGE)
        if len(rows) > MAX_BATCH_ROWS:
            raise ToolError(BATCH_TOO_LARGE_MESSAGE)

        parsed, errors = [], []
        for index, raw in enumerate(rows):
            confirmed = accept_warnings if not batch else False
            if batch and isinstance(raw, Mapping):
                raw = dict(raw)
                confirmed = raw.pop("accept_warnings", False)
                if type(confirmed) is not bool:
                    errors.append(_serialize_batch_issue(index, "invalid_accept_warnings", INVALID_ACCEPT_WARNINGS_MESSAGE))
                    continue
            row, problems = _parse_batch_row(index, raw)
            for problem in problems:
                if problem["code"] == "unknown_fields":
                    problem["message"] = f"Zeile {index + 1}: Unbekannte Felder."
                errors.append(problem)
            if row is not None:
                parsed.append((row, confirmed))

        with self._transaction() as (db, since):
            repo = JournalRepository(db)
            latest, instruments = repo.latest_bookings(), repo.instruments()
            number = repo.next_booking_number()
            active = [version for version in latest if not version.removed]
            txns = [version.as_transaction() for version in active]
        fingerprint = _hash_token(repr((since, latest, instruments)))
        before = list(txns)
        known = {item.isin for item in instruments}
        entries, warnings, skipped = [], [], []
        today = self._clock().astimezone(_BERLIN)
        for row, confirmed in sorted(parsed, key=lambda pair: (pair[0].day, pair[0].input_index)):
            try:
                entry = self._plan_row(
                    row, confirmed, today, number + len(entries), known, active, txns, stored=before,
                    skipped=skipped if batch else None, accept_warnings=accept_warnings,
                )
            except DecimalException:
                errors.append(_serialize_batch_issue(row.input_index, "invalid_decimal", "Zahlenwert ist zu groß."))
                continue
            if entry is None:
                continue
            planned, problems, notices = entry
            errors.extend(_serialize_batch_issue(row.input_index, issue.code, issue.message) for issue in problems)
            warnings.extend(_serialize_batch_issue(row.input_index, issue.code, issue.message) for issue in notices)
            if planned is not None:
                entries.append(planned)
                known.add(row.isin)
                active.append(planned.booking)
                txns.append(planned.booking.as_transaction())

        affected = compute_affected_sales(
            before_transactions=before, after_transactions=txns, before_ledger=build_ledger(before),
            after_ledger=build_ledger(txns), affected_isins={entry.booking.booking.isin for entry in entries},
        ) if entries and not errors else ()
        blocked = not errors and any(not entry.confirmed for entry in entries)
        token = expires_at = None
        if entries and not errors and not blocked:
            token, expires_at = self._store_preview(tuple(entries), fingerprint, batch=batch)

        planned_rows = [entry.summary for entry in entries] if not errors else []
        if token:
            note = _READY
        elif errors:
            note = BATCH_PREVIEW_ERRORS_NOTE if batch else PREVIEW_ERRORS_NOTE
        elif blocked:
            note = _BATCH_WARNINGS if batch else PREVIEW_WARNINGS_NOTE
        else:
            note = BATCH_ALL_SKIPPED_NOTE
        payload = {
            "available": True, "enabled": True, "stored": False, "can_commit": token is not None,
            "requires_warning_confirmation": blocked, "warnings_accepted": bool(token and warnings),
            "warnings": sorted(warnings, key=lambda issue: issue["row_index"]),
            "errors": sorted(errors, key=lambda issue: issue["row_index"]),
            "affected_sales": [
                {name: value for name, value in _serialize_affected_sale(sale).items() if name != "source_row"}
                for sale in affected
            ],
            "token": token, "expires_at": expires_at.isoformat() if expires_at else None, "note": note,
        }
        if batch:
            payload.update(
                total_rows=len(rows), planned_count=len(planned_rows), planned_rows=planned_rows,
                txn_ids=[item["txn_id"] for item in planned_rows], skipped_count=len(skipped), skipped=skipped,
            )
        elif planned_rows:
            payload.update(planned_rows[0])
        else:
            payload.update(_serialize_effect(None), txn_id=None, new_row=None)
        return _copy_result(payload)

    @staticmethod
    def _plan_row(
        row: _ParsedBatchRow, confirmed: bool, today: datetime, number: int,
        known: set[str], active: list[BookingVersion], txns: list[Transaction], *,
        stored: list[Transaction], skipped: list[dict[str, object]] | None, accept_warnings: bool,
    ) -> tuple[_Entry | None, list[PlanIssue] | tuple[PlanIssue, ...], list[PlanIssue] | tuple[PlanIssue, ...]] | None:
        """Check and project one row against the preceding valid rows of the batch."""
        problems: list[PlanIssue] = []
        booking = _booking(row, today.date(), problems)
        if booking is None:
            return None, problems, ()
        if row.isin not in known and _isin(row.isin) is None:
            return None, (_error("invalid_isin", "ISIN fehlt oder hat kein gültiges Format."),), ()
        for existing in txns:
            if row.broker_ref is not None and existing.broker_ref == row.broker_ref:
                # A reference repeated within the batch is not in the journal yet, so it must not be skipped.
                if skipped is not None and existing in stored and _matches_existing_transaction(row, existing):
                    skipped.append({
                        "row_index": row.input_index, "row_number": row.input_index + 1,
                        "existing_txn_id": existing.txn_id,
                        "reason": "Buchung mit dieser Broker-Referenz ist bereits im Journal vorhanden.",
                    })
                    return None
                return None, (_error(
                    "duplicate_broker_ref", f"Doppelte broker_ref: bereits vergeben in Transaktion {existing.txn_id}.",
                ),), ()

        instrument = None
        if row.isin not in known and row.parsed_kind in INFLOWS:
            new, problems, _ = validate_new_instrument_fields(
                isin=row.isin, **{name: getattr(row, name) for name in _NEW_POSITION_FIELDS},
            )
            if new is None:
                return None, problems, ()
            instrument = InstrumentRecord(source_row=0, **asdict(new))
        value = booking_check_value(booking.day, booking.isin, booking.kind, booking.quantity, booking.amount_eur)
        version = BookingVersion(1, f"T{number:05d}", 1, booking, today, None, False, value)
        check = check_booking(version, active, instrument_exists=row.isin in known or instrument is not None)
        if check.errors:
            return None, tuple(_error(issue.code, issue.message) for issue in check.errors), ()
        warnings = [
            _warning(issue.code, f"{issue.message} Transaktion {issue.txn_id}.") for issue in check.warnings
        ]
        txn = version.as_transaction()
        summary = _row_summary(row, txn, booking)
        summary.update(_serialize_effect(_effect(txn, txns, row.fifo_cost_eur, warnings)))
        summary.update(new_position=instrument is not None)
        if instrument is not None:
            details = asdict(instrument)
            del details["source_row"]
            details["instrument_type"] = instrument.instrument_type.value
            details["equity_form"] = instrument.equity_form.value if instrument.equity_form is not None else None
            summary["instrument"] = details
        warnings_confirmed = not warnings or confirmed or (accept_warnings and not check.warnings)
        return _Entry(version, instrument, summary, warnings_confirmed), (), warnings

    def _store_preview(
        self, entries: tuple[_Entry, ...], fingerprint: str, *, batch: bool = False,
        price: _ManualPrice | None = None,
    ) -> tuple[str, datetime]:
        """Retain a bounded set of short-lived tokens for exact plans."""
        token = token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._previews = {key: item for key, item in self._previews.items() if now < item.expires_at}
            if len(self._previews) >= self._max_previews:
                del self._previews[next(iter(self._previews))]
            expiry = now + PREVIEW_TTL
            self._previews[_hash_token(token)] = _Preview(entries, fingerprint, expiry, batch, price=price)
        return token, expiry

    def preview_correction(
        self, *, txn_id: str, changes: dict[str, object] | None = None, remove: bool = False,
        accept_warnings: bool = False, reason: str | None = None,
    ) -> dict[str, object]:
        """Preview an append-only correction or removal against the active journal."""
        if not self.enabled:
            return _disabled_preview_payload(BOOKING_DISABLED_MESSAGE)
        if type(accept_warnings) is not bool:
            raise ToolError(INVALID_ACCEPT_WARNINGS_MESSAGE)
        if type(remove) is not bool:
            raise ToolError(INVALID_REMOVE_MESSAGE)
        if type(txn_id) is not str or not txn_id.strip() or len(txn_id) > 64:
            raise ToolError("txn_id fehlt oder ist ungültig.")
        if remove and changes is not None:
            raise ToolError("Bei remove=true dürfen keine changes übergeben werden.")
        if reason is not None and (
            type(reason) is not str or not reason.strip() or len(reason) > 1024
            or any(ord(char) < 32 for char in reason)
        ):
            raise ToolError("Grund fehlt oder ist ungültig.")
        fields = {} if remove else _parse_correction_changes(changes)
        return self._preview_revision(
            txn_id.strip(), fields, remove=remove, accept_warnings=accept_warnings,
            reason=reason.strip() if reason is not None else ("Entfernung" if remove else "Korrektur"),
        )

    def list_changes(self, *, limit: int = DEFAULT_LIST_CHANGES_LIMIT) -> dict[str, object]:
        """List the journal's booking versions with IDs understood by preview_undo."""
        if not self.enabled:
            return dict(available=False, enabled=False, total_returned=0, changes=[], reason=BOOKING_DISABLED_MESSAGE)
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_CHANGES_LIMIT:
            raise ToolError(INVALID_LIMIT_MESSAGE)
        with self._transaction() as (db, _):
            repo = JournalRepository(db)
            latest = {item.txn_id: item.version for item in repo.latest_bookings()}
            versions = repo.recent_versions(limit)
        changes = [{
            "change_id": f"{item.txn_id}:{item.version}", "txn_ids": [item.txn_id], "version": item.version,
            "state": "geschrieben", "recorded_at": item.recorded_at.isoformat(),
            "reason": item.reason, "removed": item.removed, "booking": _booking_fields(item.booking),
            "can_undo": item.version == latest[item.txn_id],
        } for item in versions]
        return dict(available=True, enabled=True, total_returned=len(changes), changes=changes)

    def preview_undo(self, change_id: str) -> dict[str, object]:
        """Preview undoing the latest version, including restoring a removed booking."""
        if not self.enabled:
            return _disabled_preview_payload(BOOKING_DISABLED_MESSAGE)
        if type(change_id) is not str or not _CHANGE_ID.fullmatch(change_id):
            raise ToolError("Ungültige Änderungs-ID. Bitte eine ID aus list_changes verwenden.")
        txn_id, version = change_id.split(":")
        return self._preview_revision(
            txn_id, {}, remove=False, accept_warnings=True, reason=f"Rücknahme von {change_id}",
            undo_version=int(version),
        )

    def _preview_revision(
        self, txn_id: str, fields: dict[str, object], *, remove: bool, accept_warnings: bool,
        reason: str, undo_version: int | None = None,
    ) -> dict[str, object]:
        """Check the target version, displaced FIFO sales and resulting journal."""
        with self._transaction() as (db, since):
            repo = JournalRepository(db)
            history, latest, instruments = repo.history(txn_id), repo.latest_bookings(), repo.instruments()
        before = history[-1] if history else None
        today = self._clock().astimezone(_BERLIN)
        issues: list[PlanIssue] = []
        warnings: list[PlanIssue] = []
        affected_sales = []
        holdings = {}
        proposed = None
        if before is None or (before.removed and undo_version is None):
            issues.append(_error("booking_not_found", "Für diese Nummer gibt es keine gültige Buchung."))
        elif undo_version is not None and before.version != undo_version:
            issues.append(_error("newer_version", "Für diese Buchung gibt es bereits eine andere aktuelle Fassung."))
        else:
            active = [item for item in latest if not item.removed]
            if undo_version is not None:
                previous = history[-2] if len(history) > 1 else None
                booking = previous.booking if previous is not None else before.booking
                remove = previous is None or previous.removed
            elif remove:
                booking = before.booking
            else:
                findings: list[PlanIssue] = []
                booking = _corrected_booking(before.booking, fields, today.date(), findings)
                issues.extend(issue for issue in findings if issue.severity is PlanIssueSeverity.ERROR)
                if booking == replace(before.booking, anfrage_id=None):
                    issues.append(_error("no_change", "Die Änderungen entsprechen bereits dem aktuellen Stand."))
                warnings.extend(issue for issue in findings if issue.severity is PlanIssueSeverity.WARNING)
            if before.booking.reference or any(item.booking.reference == txn_id for item in active):
                issues.append(_error("linked_transfer_manual", "Verknüpfte Umbuchungen müssen manuell geprüft werden."))
            if booking is not None:
                proposed = replace(
                    before, version=before.version + 1, removed=remove, reason=reason, recorded_at=today,
                    booking=replace(booking, anfrage_id=None),
                )
                check = check_booking(proposed, active, instrument_exists=any(i.isin == booking.isin for i in instruments))
                issues.extend(_error(issue.code, issue.message) for issue in check.errors)
                warnings.extend(_warning(issue.code, issue.message) for issue in check.warnings)
                if not issues:
                    before_txns = [item.as_transaction() for item in active]
                    after_txns = [txn for txn in before_txns if txn.txn_id != txn_id]
                    if not remove:
                        after_txns.append(proposed.as_transaction())
                    before_ledger = build_ledger(before_txns)
                    after_ledger = build_ledger(after_txns)
                    for suffix, ledger in (("before", before_ledger), ("after", after_ledger)):
                        holding = ledger.holdings.get(before.booking.isin)
                        holdings[f"units_{suffix}"] = _serialize_decimal_opt(holding.quantity if holding else Decimal(0))
                        holdings[f"cost_{suffix}_eur"] = _serialize_decimal_opt(
                            holding.remaining_cost_eur if holding else Decimal(0), min_decimals=2,
                        )
                    affected_sales = [
                        {name: value for name, value in _serialize_affected_sale(sale).items() if name != "source_row"}
                        for sale in compute_affected_sales(
                            before_transactions=before_txns, after_transactions=after_txns,
                            before_ledger=before_ledger, after_ledger=after_ledger,
                            affected_isins={before.booking.isin, booking.isin},
                        )
                    ]

        token = expiry = None
        if not issues and proposed is not None and (not warnings or accept_warnings):
            token, expiry = self._store_preview(
                (_Entry(proposed, None, {}, accept_warnings),), _hash_token(repr((since, latest, instruments))),
            )
        return {
            "available": True, "enabled": True, "stored": False, "can_commit": token is not None,
            "txn_id": txn_id, "remove": remove, "reason": reason, **holdings,
            "isin": before.booking.isin if before else None,
            "new_isin": proposed.booking.isin if proposed else None,
            "undo_of": f"{txn_id}:{undo_version}" if undo_version is not None else None,
            "before_row": _booking_fields(before.booking) if before is not None and not before.removed else None,
            "after_row": _booking_fields(proposed.booking) if proposed is not None and not proposed.removed else None,
            "affected_sales": affected_sales,
            "warnings": [_serialize_issue(issue) for issue in warnings],
            "errors": [_serialize_issue(issue) for issue in issues],
            "requires_warning_confirmation": bool(warnings and not issues and not accept_warnings),
            "warnings_accepted": bool(warnings and token),
            "token": token, "expires_at": expiry.isoformat() if expiry else None,
            "note": _READY if token else PREVIEW_ERRORS_NOTE if issues else PREVIEW_WARNINGS_NOTE,
        }

    def preview_manual_price(self, *, isin: str, day: str, price_eur: object) -> dict[str, object]:
        """Preview a positive, dated EUR price for an existing instrument."""
        if not self.enabled:
            return _disabled_preview_payload(BOOKING_DISABLED_MESSAGE)
        if type(isin) is not str or not isin.strip() or len(isin) > 64:
            raise ToolError("Instrumentkennung fehlt oder ist ungültig.")
        quote_day = _parse_iso_date(day)
        value = _parse_optional_decimal(price_eur, "price_eur")
        if value is None or value <= 0 or not _bounded(value):
            raise ToolError("Der manuelle EUR-Kurs muss eine gültige positive Zahl sein.")
        if quote_day > self._clock().astimezone(_BERLIN).date():
            raise ToolError("Das Kursdatum liegt in der Zukunft.")
        with self._transaction() as (db, since):
            repo = JournalRepository(db)
            instrument = next((item for item in repo.instruments() if item.isin == isin.strip().upper()), None)
            if instrument is None:
                raise ToolError("Das Instrument fehlt im Journal.")
            state = (since, instrument, repo.manual_prices(instrument.isin))
        price = _ManualPrice(instrument.isin, quote_day, value)
        token, expiry = self._store_preview((), _hash_token(repr(state)), price=price)
        return dict(
            available=True, enabled=True, stored=False, can_commit=True, isin=price.isin, day=quote_day.isoformat(),
            price_eur=_serialize_decimal_opt(value), token=token, expires_at=expiry.isoformat(), note=_READY,
        )

    def commit_booking(self, token: str) -> dict[str, object]:
        """Commit exactly one preview or acknowledge its durable receipt."""
        if not self.enabled:
            return _disabled_commit_payload(BOOKING_DISABLED_MESSAGE)
        if type(token) is not str or not _TOKEN_RE.fullmatch(token):
            raise ToolError(PREVIEW_TOKEN_INVALID_MESSAGE)
        key = _hash_token(token)
        with self._lock:
            preview = self._previews.get(key)
            with self._transaction(write=True) as (db, since):
                now = self._clock()
                if preview is not None and now >= preview.expires_at:
                    raise ToolError(PREVIEW_TOKEN_EXPIRED_MESSAGE)
                repo = JournalRepository(db)
                written = repo.bookings_for_preview(key)
                if written:
                    if preview is not None and preview.result is not None:
                        return _copy_result(preview.result)
                    request_id = written[0].booking.anfrage_id
                    assert request_id is not None
                    expiry, row_tag = request_id.split(":", 2)[2].rsplit(":", 1)
                    if now >= datetime.fromisoformat(expiry):
                        raise ToolError(PREVIEW_TOKEN_EXPIRED_MESSAGE)
                    return self._receipt_after_restart(written, batch=row_tag.startswith("b"))
                if price_receipt := repo.price_request(key):
                    recorded, expiry = price_receipt
                    if now >= expiry:
                        raise ToolError(PREVIEW_TOKEN_EXPIRED_MESSAGE)
                    if preview is not None and preview.result is not None:
                        return _copy_result(preview.result)
                    return self._after_restart(self._price_receipt(
                        recorded.isin, recorded.day, recorded.price_eur, status="already_written",
                    ))

                if preview is None:
                    raise ToolError(PREVIEW_TOKEN_UNKNOWN_MESSAGE)
                if preview.price is not None:
                    price = preview.price
                    instrument = next((item for item in repo.instruments() if item.isin == price.isin), None)
                    prices = repo.manual_prices(price.isin)
                    if _hash_token(repr((since, instrument, prices))) != preview.fingerprint:
                        raise ToolError(JOURNAL_CHANGED_MESSAGE)
                    number = repo.add_manual_price(price.isin, price.price_eur, source="hand", day=price.day)
                    repo.record_price_request(key, price.isin, number, preview.expires_at)
                    result = self._price_receipt(price.isin, price.day, price.price_eur, status="written")
                else:
                    if _hash_token(repr((since, repo.latest_bookings(), repo.instruments()))) != preview.fingerprint:
                        raise ToolError(JOURNAL_CHANGED_MESSAGE)
                    written = self._write_bookings(repo, key, preview)

            if preview.price is None:
                result = self._readback(key, written, preview)
            else:
                try:
                    with self._transaction() as (db, _):
                        receipt = JournalRepository(db).price_request(key)
                    result["readback_verified"] = receipt is not None and (
                        receipt[0].isin, receipt[0].day, receipt[0].price_eur
                    ) == (price.isin, price.day, price.price_eur)
                    if not result["readback_verified"]:
                        result["message"] = READBACK_MISMATCH_MESSAGE
                except ToolError:
                    result.update(readback_verified=False, message=READBACK_FAILED_MESSAGE)
            try:
                backup.backup_after_write(self._path)
                result["backup"] = {"status": "complete"}
            except Exception as exc:
                # Only BackupError texts are fixed codes; other errors can name private paths.
                reason = exc if isinstance(exc, backup.BackupError) else type(exc).__name__
                logger.warning("booking_backup_pending reason=%s", reason)
                result["backup"] = {"status": "pending", "message": _BACKUP_PENDING}
            if preview.price is None and self._sheet_copy_runner is not None:
                try:
                    copy_outcome = self._sheet_copy_runner()
                    result["sheet_copy"] = copy_outcome.as_dict()
                except Exception as exc:
                    logger.warning("booking_sheet_copy_pending reason=%s", type(exc).__name__)
                    result["sheet_copy"] = {
                        "status": "pending",
                        "code": "copy_failed",
                        "message": COPY_PENDING_MESSAGE,
                    }
            try:
                result["refresh"] = self._queue_depot_refresh()
            except Exception:
                result["refresh"] = _not_queued_refresh_payload(reason=None, message=REFRESH_QUEUE_FAILED_MESSAGE)
            preview.result = result
            return _copy_result(result)

    @staticmethod
    def _write_bookings(repo: JournalRepository, key: str, preview: _Preview) -> list[BookingVersion]:
        """Write each planned booking or revision and bind its immutable retry receipt."""
        written = []
        for index, entry in enumerate(preview.entries):
            if entry.instrument is not None:
                repo.add_instrument(entry.instrument)
            tag = "b" if preview.batch else "s"
            request_id = f"preview:{key}:{preview.expires_at.isoformat()}:{tag}{index:02d}"
            planned = entry.booking
            booking = replace(planned.booking, anfrage_id=request_id)
            if planned.version == 1:
                stored = repo.add_booking(booking, bestaetigt=entry.confirmed)
            elif planned.removed:
                stored = repo.remove_booking(planned.txn_id, reason=planned.reason, request_id=request_id)
            else:
                history = repo.history(planned.txn_id)
                revise = repo.restore_booking if history[-1].removed else repo.correct_booking
                stored = revise(planned.txn_id, booking, reason=planned.reason, bestaetigt=entry.confirmed)
            if (stored.txn_id, stored.version) != (planned.txn_id, planned.version):
                raise ToolError(JOURNAL_CHANGED_MESSAGE)
            written.append(stored)
        return written

    @staticmethod
    def _price_receipt(isin: str, quote_day: date, price_eur: Decimal, *, status: str) -> dict[str, object]:
        """Report a new or previously recorded manual price."""
        return dict(
            available=True, enabled=True, written=True, status=status, isin=isin,
            day=quote_day.isoformat(), price_eur=_serialize_decimal_opt(price_eur),
            message="Manueller Kurs in der Journaldatenbank gespeichert.",
        )

    def _readback(self, key: str, written: list[BookingVersion], preview: _Preview) -> dict[str, object]:
        """Verify immutable rows and calculate quantities from a fresh read after commit."""
        result = self._receipt(written, batch=preview.batch, status="written", message=_WRITTEN)
        try:
            with self._transaction() as (db, _):
                repo = JournalRepository(db)
                stored = repo.bookings_for_preview(key)
                if written[0].version > 1:
                    result["readback_verified"] = stored == tuple(written)
                    if not result["readback_verified"]:
                        result["message"] = READBACK_MISMATCH_MESSAGE
                    return result
                txns = [version.as_transaction() for version in repo.valid_bookings()]
                active = {txn.txn_id: txn for txn in txns}
                bookings = []
                for version, entry in zip(written, preview.entries, strict=True):
                    txn = version.as_transaction()
                    before = _serialize_decimal_opt(_units_at(txns, txn.isin, txn.day, txn.txn_id, inclusive=False))
                    after = _serialize_decimal_opt(_units_at(txns, txn.isin, txn.day, txn.txn_id, inclusive=True))
                    bookings.append({
                        "txn_id": txn.txn_id, "isin": txn.isin, "units_before": before, "units_after": after,
                        "readback_verified": active.get(txn.txn_id) == txn and before == entry.summary["units_before"]
                        and after == entry.summary["units_after"],
                    })
        except ToolError:
            result.update(readback_verified=False, message=READBACK_FAILED_MESSAGE)
            return result
        verified = stored == tuple(written) and all(booking["readback_verified"] for booking in bookings)
        result["readback_verified"] = verified
        if not verified:
            result["message"] = READBACK_MISMATCH_MESSAGE
        if preview.batch:
            result["bookings"] = bookings
        else:
            result.update({name: bookings[0][name] for name in ("isin", "units_before", "units_after")})
        return result

    @staticmethod
    def _receipt(
        written: list[BookingVersion] | tuple[BookingVersion, ...], *, batch: bool, status: str, message: str,
    ) -> dict[str, object]:
        """Report a committed request regardless of later readback or follow-up failures."""
        result = {"available": True, "enabled": True, "written": True, "status": status, "message": message}
        if batch:
            result["txn_ids"] = [version.txn_id for version in written]
        else:
            version = written[0]
            result["txn_id"] = version.txn_id
            if version.version > 1:
                result.update(version=version.version, change_id=f"{version.txn_id}:{version.version}")
        return result

    def _receipt_after_restart(self, written: tuple[BookingVersion, ...], *, batch: bool) -> dict[str, object]:
        """Acknowledge the stored rows without repeating backup or refresh."""
        result = self._receipt(written, batch=batch, status="already_written", message=_ALREADY_WRITTEN)
        if self._sheet_copy_runner is not None:
            result["sheet_copy"] = {"status": "unknown", "message": _REPLAY_PENDING}
        return self._after_restart(result)

    @staticmethod
    def _after_restart(result: dict[str, object]) -> dict[str, object]:
        """Mark follow-up status unknown after replaying a durable receipt."""
        result["backup"] = {"status": "unknown", "message": _REPLAY_PENDING}
        refresh = _not_queued_refresh_payload(reason=None, message=_REPLAY_PENDING, label="unbekannt")
        refresh["status"] = "unknown"
        result["refresh"] = refresh
        return result
