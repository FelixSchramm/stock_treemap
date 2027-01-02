"""Preview and confirm MCP bookings against the active SQLite journal."""

import logging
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
    SaleCostSummary,
    _error,
    _fmt_eur,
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
    INVALID_ACCEPT_WARNINGS_MESSAGE,
    JOURNAL_CHANGED_MESSAGE,
    JOURNAL_READ_ERROR_MESSAGE,
    MAX_BATCH_ROWS,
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
    _ParsedBatchRow,
    _serialize_affected_sale,
    _serialize_batch_issue,
    _serialize_decimal_opt,
    _serialize_effect,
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


def _booking(row: _ParsedBatchRow, today: date, issues: list[PlanIssue]) -> Booking | None:
    """Apply the shared trade amount rules with bounded exact decimal input."""
    values = (row.units, row.price_eur, row.amount_eur, row.fee_eur, row.tax_eur, row.fifo_cost_eur)
    if any(value is not None and (value.adjusted() > 100 or value.as_tuple().exponent < -100)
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


class DatabaseBookingService(_BookingRefresh):
    """Keep previews in memory and use immutable request IDs for committed retries."""

    def __init__(
        self, path: Path, *, source: SourceKind, writes_enabled: bool,
        refresh_client: LocalRequestClient | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind the service to one configured journal path and source."""
        super().__init__(refresh_client, clock, MAX_PREVIEWS)
        self._path = path
        self.enabled = writes_enabled and source is SourceKind.JOURNAL_DB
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
            token = token_urlsafe(32)
            with self._lock:
                now = self._clock()
                self._previews = {key: item for key, item in self._previews.items() if now < item.expires_at}
                if len(self._previews) >= self._max_previews:
                    del self._previews[next(iter(self._previews))]
                expires_at = now + PREVIEW_TTL
                self._previews[_hash_token(token)] = _Preview(tuple(entries), fingerprint, expires_at, batch)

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
                if preview is None:
                    raise ToolError(PREVIEW_TOKEN_UNKNOWN_MESSAGE)
                if _hash_token(repr((since, repo.latest_bookings(), repo.instruments()))) != preview.fingerprint:
                    raise ToolError(JOURNAL_CHANGED_MESSAGE)
                written = []
                for index, entry in enumerate(preview.entries):
                    if entry.instrument is not None:
                        repo.add_instrument(entry.instrument)
                    tag = "b" if preview.batch else "s"
                    request_id = f"preview:{key}:{preview.expires_at.isoformat()}:{tag}{index:02d}"
                    stored = repo.add_booking(replace(entry.booking.booking, anfrage_id=request_id), bestaetigt=entry.confirmed)
                    if stored.txn_id != entry.booking.txn_id:
                        raise ToolError(JOURNAL_CHANGED_MESSAGE)
                    written.append(stored)

            result = self._readback(key, written, preview)
            try:
                backup.backup_after_write(self._path)
                result["backup"] = {"status": "complete"}
            except Exception as exc:
                # Only BackupError texts are fixed codes; other errors can name private paths.
                reason = exc if isinstance(exc, backup.BackupError) else type(exc).__name__
                logger.warning("booking_backup_pending reason=%s", reason)
                result["backup"] = {"status": "pending", "message": _BACKUP_PENDING}
            try:
                result["refresh"] = self._queue_depot_refresh()
            except Exception:
                result["refresh"] = _not_queued_refresh_payload(reason=None, message=REFRESH_QUEUE_FAILED_MESSAGE)
            preview.result = result
            return _copy_result(result)

    def _readback(self, key: str, written: list[BookingVersion], preview: _Preview) -> dict[str, object]:
        """Verify immutable rows and calculate quantities from a fresh read after commit."""
        result = self._receipt(written, batch=preview.batch, status="written", message=_WRITTEN)
        try:
            with self._transaction() as (db, _):
                repo = JournalRepository(db)
                stored = repo.bookings_for_preview(key)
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
            result["txn_id"] = written[0].txn_id
        return result

    def _receipt_after_restart(self, written: tuple[BookingVersion, ...], *, batch: bool) -> dict[str, object]:
        """Acknowledge the stored rows without repeating backup or refresh."""
        result = self._receipt(written, batch=batch, status="already_written", message=_ALREADY_WRITTEN)
        result["backup"] = {"status": "unknown", "message": _REPLAY_PENDING}
        refresh = _not_queued_refresh_payload(reason=None, message=_REPLAY_PENDING, label="unbekannt")
        refresh["status"] = "unknown"
        result["refresh"] = refresh
        return result
