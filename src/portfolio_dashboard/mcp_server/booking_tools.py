"""MCP preview and token-confirmed commit tools for bookings (#512).

Connects :func:`portfolio_dashboard.booking_plan.plan_booking` to
:class:`portfolio_dashboard.journal_writer.SheetsJournalWriter` with an explicit
two-step preview/confirm flow:

- ``preview_booking`` is strictly read-only: it never writes to Google Sheets
  and never creates or mutates ``journal_change_log.sqlite3``.
- ``commit_booking(token)`` accepts only an opaque preview token, serializes
  commits under a single lock, re-reads the raw journal grid, refuses with
  ``"Bitte neue Vorschau"`` on any change, hands the stored plan to the writer
  and verifies ``txn_id`` plus units before/after from a fresh read-back.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from datetime import date as calendar_date
from decimal import Decimal
from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.booking_plan import (
    BookingEffect,
    BookingInput,
    BookingPlan,
    PlanIssue,
    plan_booking,
)
from portfolio_dashboard.journal_writer import (
    _MESSAGES as _WRITER_MESSAGES,
)
from portfolio_dashboard.journal_writer import (
    CellKind,
    JournalCellValue,
    JournalChangeLogError,
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriteRequest,
    JournalWriteStatus,
    RowChange,
    RowWriteMode,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
)
from portfolio_dashboard.ledger import Transaction, build_ledger
from portfolio_dashboard.mcp_server.dcf_tools import _parse_decimal
from portfolio_dashboard.mcp_server.depot_tools import _format_decimal
from portfolio_dashboard.mcp_server.report_tools import _hash_token
from portfolio_dashboard.models import SnapshotStatus
from portfolio_dashboard.sheet_parser import _normal_header
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    TableSchemaError,
    parse_tables,
)
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.watchlist_writer import _GridCell
from portfolio_dashboard.web.report_import import _TOKEN_RE, MAX_PREVIEWS, PREVIEW_TTL

COMMIT_TOOL_NAME = "commit_booking"
BOOKING_DISABLED_MESSAGE = (
    "Buchungen sind deaktiviert (JOURNAL_WRITES_ENABLED muss exakt 1 sein)."
)
BOOKING_MISCONFIGURED_MESSAGE = (
    "Buchungen sind nicht verfügbar: Konfiguration für Schreibzugriff oder "
    "Änderungsprotokoll ist unvollständig oder ungültig."
)
JOURNAL_CHANGED_MESSAGE = (
    "Das Journal hat sich seit der Vorschau geändert. Bitte neue Vorschau erstellen."
)
PREVIEW_TOKEN_INVALID_MESSAGE = (
    "Vorschau-Token ist ungültig. Bitte neue Vorschau erstellen."
)
PREVIEW_TOKEN_UNKNOWN_MESSAGE = (
    "Vorschau-Token ist unbekannt. Bitte neue Vorschau erstellen."
)
PREVIEW_TOKEN_EXPIRED_MESSAGE = (
    "Vorschau-Token ist abgelaufen (maximal 10 Minuten gültig). Bitte neue Vorschau erstellen."
)
PREVIEW_READY_NOTE = (
    "Vorschau speichert nichts im Sheet oder Protokoll. Zeige die gesamte Vorschau "
    "vollständig an (neue Zeile, Stückzahl und Kosten vor/nach, realisiertes Ergebnis, "
    "Warnungen), frage ausdrücklich nach und rufe commit_booking(token) erst nach einem "
    "ausdrücklichen Ja zu genau dieser Vorschau auf."
)
PREVIEW_WARNINGS_NOTE = (
    "Die Vorschau enthält Warnungen und hat deshalb noch kein Token erhalten. "
    "Zeige die Vorschau und alle Warnungen vollständig an. Nur nach ausdrücklicher "
    "Bestätigung des Besitzers darfst du preview_booking erneut mit accept_warnings=true aufrufen."
)
PREVIEW_ERRORS_NOTE = (
    "Die Vorschau enthält Fehler und kann nicht gebucht werden. Es wurde kein Token vergeben."
)
READBACK_FAILED_MESSAGE = (
    "Buchung wurde geschrieben, aber die anschließende Rücklesung des Journals ist fehlgeschlagen."
)
READBACK_MISMATCH_MESSAGE = (
    "Buchung wurde gemeldet, aber die zurückgelesene Zeile stimmt nicht mit der Vorschau überein."
)
INVALID_DATE_MESSAGE = "Ungültiges Buchungsdatum; erwartet wird JJJJ-MM-TT."
INVALID_TEXT_MESSAGE = "Ungültige Texteingabe für Feld '{field}'."
INVALID_ACCEPT_WARNINGS_MESSAGE = "accept_warnings muss ein Wahrheitswert (true/false) sein."
INSTRUMENTS_UNAVAILABLE_MESSAGE = (
    "Instrumentenliste aus dem Sheet konnte nicht gelesen werden; keine Vorschau erstellt."
)
JOURNAL_READ_ERROR_MESSAGE = "Transaktionsjournal konnte nicht gelesen werden."
CHANGE_LOG_READ_ERROR_MESSAGE = "Änderungsprotokoll konnte nicht gelesen werden."
JOURNAL_HEADER_ERROR_MESSAGE = (
    "Überschriften in 'Transaktionen' sind ungültig oder unvollständig."
)

_BERLIN = ZoneInfo("Europe/Berlin")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ZERO = Decimal("0")
_MAX_CHANGE_LOG_SCAN = 1000
_ERROR_CELL_SENTINEL = "#ERROR"


@dataclass(slots=True)
class _BookingPreviewRecord:
    """Server-side preview state bound to one SHA-256-indexed opaque token."""

    change_id: str
    txn_id: str
    isin: str
    trade_day: calendar_date
    target_row: int
    row_changes: tuple[RowChange, ...]
    planned_cells: Mapping[str, JournalCellValue]
    units_before: Decimal
    journal_fingerprint: str
    created_at: datetime
    expires_at: datetime
    first_result: dict[str, object] | None = None

    def __repr__(self) -> str:
        return (
            f"_BookingPreviewRecord(txn_id={self.txn_id!r}, "
            f"target_row={self.target_row!r}, committed={self.first_result is not None!r})"
        )


def _disabled_preview_payload(reason: str) -> dict[str, object]:
    """Build the neutral disabled response for ``preview_booking``."""
    return {
        "available": False,
        "enabled": False,
        "stored": False,
        "can_commit": False,
        "token": None,
        "expires_at": None,
        "reason": reason,
    }


def _disabled_commit_payload(reason: str) -> dict[str, object]:
    """Build the neutral disabled response for ``commit_booking``."""
    return {
        "available": False,
        "enabled": False,
        "written": False,
        "reason": reason,
    }


def _parse_iso_date(raw: object) -> calendar_date:
    """Parse a strict ``YYYY-MM-DD`` calendar date or raise ``ToolError``."""
    if type(raw) is not str or not _ISO_DATE_RE.fullmatch(raw.strip()):
        raise ToolError(INVALID_DATE_MESSAGE)
    try:
        return calendar_date.fromisoformat(raw.strip())
    except ValueError:
        raise ToolError(INVALID_DATE_MESSAGE) from None


def _parse_optional_decimal(raw: object, field_name: str) -> Decimal | None:
    """Parse an optional finite numeric argument via ``dcf_tools._parse_decimal``."""
    if raw is None:
        return None
    return _parse_decimal(raw, field_name)


def _parse_optional_text(raw: object, field_name: str) -> str | None:
    """Accept only ``None`` or ``str`` for optional text fields."""
    if raw is None:
        return None
    if type(raw) is not str:
        raise ToolError(INVALID_TEXT_MESSAGE.format(field=field_name))
    return raw


def _serialize_cell_value(cell: JournalCellValue) -> str | None:
    """Format one ``JournalCellValue`` as exact JSON-safe text or ``None``."""
    if cell.kind is CellKind.EMPTY:
        return None
    if cell.kind is CellKind.TEXT:
        return cell.text
    if cell.kind is CellKind.NUMBER:
        assert cell.number is not None
        return _format_decimal(cell.number)
    assert cell.day is not None
    return cell.day.isoformat()


def _serialize_row_change(change: RowChange) -> dict[str, object]:
    """Format one ``RowChange`` for transparent preview display."""
    payload: dict[str, object] = {
        "tab": change.tab.value,
        "row": change.row,
        "mode": change.mode.value,
        "after": {col: _serialize_cell_value(val) for col, val in change.after.items()},
    }
    if change.before:
        payload["before"] = {col: _serialize_cell_value(val) for col, val in change.before.items()}
    return payload


def _serialize_issue(issue: PlanIssue) -> dict[str, str]:
    """Serialize one ``PlanIssue`` with German message and stable code."""
    return {"code": issue.code, "message": issue.message}


def _serialize_decimal_opt(value: Decimal | None, *, min_decimals: int = 0) -> str | None:
    """Format an optional ``Decimal`` as exact plain decimal text."""
    return None if value is None else _format_decimal(value, min_decimals=min_decimals)


def _serialize_effect(effect: BookingEffect | None) -> dict[str, object]:
    """Build exact before/after quantity, cost and realised-result fields."""
    if effect is None:
        return {
            "units_before": None,
            "units_delta": None,
            "units_after": None,
            "cost_before_eur": None,
            "cost_delta_eur": None,
            "cost_after_eur": None,
            "invested_reset": False,
            "complete_sale": False,
            "realized": None,
        }
    realized: dict[str, object] | None = None
    if effect.sale is not None:
        sale = effect.sale
        realized = {
            "fifo_cost_eur": _format_decimal(sale.fifo_cost_eur, min_decimals=2),
            "fifo_cost_source": sale.fifo_cost_source,
            "fifo_cost_is_calculated": sale.fifo_cost_is_calculated,
            "realized_before_tax_eur": _format_decimal(
                sale.realized_before_tax_eur, min_decimals=2
            ),
            "tax_eur": _format_decimal(sale.tax_eur, min_decimals=2),
            "realized_after_tax_eur": _format_decimal(
                sale.realized_after_tax_eur, min_decimals=2
            ),
        }
    return {
        "units_before": _format_decimal(effect.quantity_before),
        "units_delta": _format_decimal(effect.quantity_delta),
        "units_after": _format_decimal(effect.quantity_after),
        "cost_before_eur": _serialize_decimal_opt(effect.invested_before_eur, min_decimals=2),
        "cost_delta_eur": _serialize_decimal_opt(effect.invested_delta_eur, min_decimals=2),
        "cost_after_eur": _serialize_decimal_opt(effect.invested_after_eur, min_decimals=2),
        "invested_reset": effect.invested_reset,
        "complete_sale": effect.complete_sale,
        "realized": realized,
    }


def _grid_cell_token(cell: _GridCell) -> list[object]:
    """Encode a decoded ``_GridCell`` preserving type, formula, literal text and flags."""
    eff = cell.effective
    if isinstance(eff, Decimal):
        eff_val: object = format(eff, "f")
    elif isinstance(eff, dict):
        eff_val = json.dumps(eff, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    else:
        eff_val = eff
    return [
        cell.formula,
        cell.entered_string,
        cell.entered_present,
        cell.is_error,
        cell.is_percent,
        type(eff).__name__,
        eff_val,
    ]


def _grid_fingerprint(grids: Mapping[JournalTabRole, Sequence[Sequence[_GridCell]]]) -> str:
    """Compute a SHA-256 fingerprint over all non-empty cells (values and formulas)."""
    canonical: dict[str, list[list[object]]] = {}
    for role in sorted(grids, key=lambda item: item.value):
        entries: list[list[object]] = []
        for row_idx, row in enumerate(grids[role]):
            for col_idx, cell in enumerate(row):
                if not cell.is_completely_empty:
                    entries.append([row_idx, col_idx, *_grid_cell_token(cell)])
        canonical[role.value] = entries
    encoded = json.dumps(canonical, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _grid_to_raw_rows(grid: Sequence[Sequence[_GridCell]]) -> list[list[object]]:
    """Convert a ``_GridCell`` matrix into plain values accepted by ``parse_tables``."""
    rows: list[list[object]] = []
    for row in grid:
        raw_row: list[object] = []
        for cell in row:
            if cell.is_error:
                raw_row.append(_ERROR_CELL_SENTINEL)
            elif cell.is_completely_empty:
                raw_row.append(None)
            else:
                raw_row.append(cell.effective)
        rows.append(raw_row)
    return rows


def _last_non_empty_row(grid: Sequence[Sequence[_GridCell]]) -> int:
    """Return the 1-based index of the last row containing any non-empty cell."""
    last = 0
    for idx, row in enumerate(grid, start=1):
        if any(not cell.is_completely_empty for cell in row):
            last = idx
    return max(last, 1)


def _header_col_map(grid: Sequence[Sequence[_GridCell]]) -> dict[str, int]:
    """Return normalized header -> 0-based column index for ``Transaktionen`` row 1."""
    if not grid:
        raise ToolError(JOURNAL_HEADER_ERROR_MESSAGE)
    header_map: dict[str, int] = {}
    for col_idx, cell in enumerate(grid[0]):
        if cell.formula is not None:
            raise ToolError(JOURNAL_HEADER_ERROR_MESSAGE)
        if type(cell.effective) is str:
            norm = _normal_header(cell.effective)
            if norm:
                header_map[norm] = col_idx
    return header_map


def _parse_transactions_grid(grid: Sequence[Sequence[_GridCell]]):
    """Parse ``Transaktionen`` via :func:`sheet_tables.parse_tables`."""
    raw_tx = _grid_to_raw_rows(grid)
    try:
        return parse_tables([INSTRUMENT_COLUMNS], raw_tx, [PRICE_COLUMNS])
    except TableSchemaError:
        raise ToolError(JOURNAL_HEADER_ERROR_MESSAGE) from None


def _reserved_state_from_log(
    change_log: SqliteJournalChangeLog | None,
) -> tuple[set[str], int]:
    """Read reserved ``txn_id``s and highest ``unklar`` row without creating the log DB."""
    if change_log is None or not change_log.db_path.exists():
        return set(), 1
    try:
        records = change_log.list_changes(limit=_MAX_CHANGE_LOG_SCAN)
    except JournalChangeLogError:
        raise ToolError(CHANGE_LOG_READ_ERROR_MESSAGE) from None
    reserved_ids: set[str] = set()
    max_unknown_row = 1
    for record in records:
        for cell in record.cells_after:
            if cell.tab is not JournalTabRole.TRANSACTIONS:
                continue
            if (
                _normal_header(cell.column) == "txn_id"
                and cell.value.kind is CellKind.TEXT
                and cell.value.text is not None
            ):
                reserved_ids.add(cell.value.text)
            if record.state is JournalChangeState.UNKNOWN and cell.row > max_unknown_row:
                max_unknown_row = cell.row
    return reserved_ids, max_unknown_row


def _strip_empty_append_cells(rows: tuple[RowChange, ...]) -> tuple[RowChange, ...]:
    """Drop ``CellKind.EMPTY`` entries from ``APPEND_EMPTY`` rows for ``SheetsJournalWriter``.

    ``booking_plan.plan_booking`` emits all 12 journal columns including empty ones,
    whereas ``SheetsJournalWriter`` rejects empty cells inside ``APPEND_EMPTY`` writes
    because it already verifies the full target row is empty before writing.
    """
    cleaned: list[RowChange] = []
    for row_change in rows:
        if row_change.mode is RowWriteMode.APPEND_EMPTY:
            non_empty = {
                col: val for col, val in row_change.after.items() if val.kind is not CellKind.EMPTY
            }
            if not non_empty:
                raise ToolError("Geplante Zeile enthält keine zu schreibenden Werte.")
            cleaned.append(replace(row_change, after=non_empty))
        else:
            cleaned.append(row_change)
    return tuple(cleaned)


def _units_at(
    transactions: Sequence[Transaction],
    isin: str,
    trade_day: calendar_date,
    txn_id: str,
    *,
    inclusive: bool,
) -> Decimal | None:
    """Compute held units for ``isin`` from ``transactions`` before or through ``txn_id``."""
    cutoff = (trade_day, txn_id)
    subset = [
        txn
        for txn in transactions
        if ((txn.day, txn.txn_id) <= cutoff if inclusive else (txn.day, txn.txn_id) < cutoff)
    ]
    ledger = build_ledger(subset)
    if isin in ledger.invalid:
        return None
    holding = ledger.holdings.get(isin)
    return _ZERO if holding is None else holding.quantity


def _verify_row_cells(
    tx_grid: Sequence[Sequence[_GridCell]],
    target_row: int,
    planned_cells: Mapping[str, JournalCellValue],
) -> bool:
    """Verify every previewed column in ``target_row`` matches the read-back Sheet."""
    header_map = _header_col_map(tx_grid)
    row_offset = target_row - 1
    row = tx_grid[row_offset] if 0 <= row_offset < len(tx_grid) else ()
    for col_name, expected in planned_cells.items():
        col_idx = header_map.get(_normal_header(col_name))
        if col_idx is None:
            return False
        cell = row[col_idx] if col_idx < len(row) else _GridCell()
        if expected.kind is CellKind.EMPTY:
            if not cell.is_completely_empty:
                return False
        elif not expected.matches_cell(cell):
            return False
    return True


def _serialize_new_row(plan: BookingPlan) -> dict[str, str | None] | None:
    """Serialize all 12 journal columns for preview display when available."""
    if not plan.planned_cells:
        return None
    return {
        col: _serialize_cell_value(plan.planned_cells[col])
        if col in plan.planned_cells
        else None
        for col in TRANSACTION_COLUMNS
    }


def _copy_result(payload: Mapping[str, object]) -> dict[str, object]:
    """Return a shallow copy of a cached commit payload with copied lists."""
    copied: dict[str, object] = {}
    for key, value in payload.items():
        copied[key] = list(value) if isinstance(value, list) else value
    return copied


class BookingService:
    """Stateful preview/confirm coordinator for guarded Sheet bookings.

    Holds a single lock across commit operations so parallel calls with the same
    token (or different tokens) execute at most one write on the Sheet.
    """

    def __init__(
        self,
        *,
        writer: SheetsJournalWriter | None,
        journal_reader: Callable[[datetime], JournalReadResult] | None,
        grant_factory: Callable[[str, str, datetime], JournalWriteGrant] | None = None,
        change_log: SqliteJournalChangeLog | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl: timedelta = PREVIEW_TTL,
        max_previews: int = MAX_PREVIEWS,
        disabled_reason: str = BOOKING_DISABLED_MESSAGE,
    ) -> None:
        """Initialize the coordinator; disabled whenever ``writer`` is absent or off.

        :param writer: Configured :class:`SheetsJournalWriter`, or ``None`` when off.
        :param journal_reader: Uncached callable returning ``JournalReadResult`` for ``Instrumente``.
        :param grant_factory: Server-side callable creating a ``JournalWriteGrant``.
        :param change_log: Optional private change log inspected read-only during preview.
        :param clock: Reference UTC clock for ``today`` and token expiry checks.
        :param ttl: Token validity duration (defaults to 10 minutes).
        :param max_previews: Maximum retained preview records in memory.
        :param disabled_reason: German reason returned when writes are unavailable.
        """
        self._writer = writer
        self._journal_reader = journal_reader
        self._grant_factory = grant_factory
        self._change_log = change_log
        self._clock = clock
        self._ttl = ttl
        self._max_previews = max_previews
        self._disabled_reason = disabled_reason
        self._lock = threading.Lock()
        self._records: dict[str, _BookingPreviewRecord] = {}

    def __repr__(self) -> str:
        return f"BookingService(enabled={self.enabled!r})"

    @property
    def enabled(self) -> bool:
        """Return True only when writer, reader and grant factory are active."""
        return (
            self._writer is not None
            and self._writer.enabled
            and self._journal_reader is not None
            and self._grant_factory is not None
        )

    def _now(self) -> datetime:
        """Return the current timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _is_expired(self, record: _BookingPreviewRecord, now: datetime) -> bool:
        """Return True when ``now`` lies outside ``[created_at, expires_at)``."""
        return not (record.created_at <= now < record.expires_at)

    def _evict_if_full(self, now: datetime) -> None:
        """Evict expired entries first, then oldest entries, to bound memory."""
        for key, record in list(self._records.items()):
            if self._is_expired(record, now):
                self._records.pop(key, None)
        while len(self._records) >= self._max_previews:
            oldest = next(iter(self._records))
            self._records.pop(oldest, None)

    def _read_known_isins(self, now: datetime) -> frozenset[str]:
        """Read ``Instrumente`` via the uncached read-only reader to verify ISINs."""
        assert self._journal_reader is not None
        try:
            result = self._journal_reader(now)
        except Exception:
            raise ToolError(INSTRUMENTS_UNAVAILABLE_MESSAGE) from None
        if result.snapshot.status is SnapshotStatus.FAILED or result.tables is None:
            raise ToolError(INSTRUMENTS_UNAVAILABLE_MESSAGE)
        return frozenset(rec.isin for rec in result.tables.instruments)

    def _read_transactions_grid(self) -> list[list[_GridCell]]:
        """Read the fresh raw ``Transaktionen`` value+formula grid via the writer."""
        assert self._writer is not None
        grids, err = self._writer.read_tabs((JournalTabRole.TRANSACTIONS,))
        if err is not None or grids is None:
            raise ToolError(_WRITER_MESSAGES.get(err or "", JOURNAL_READ_ERROR_MESSAGE))
        return grids[JournalTabRole.TRANSACTIONS]

    def _read_plan_grids(
        self, roles: Sequence[JournalTabRole]
    ) -> dict[JournalTabRole, list[list[_GridCell]]]:
        """Read fresh value+formula grids for all tabs referenced by a stored plan."""
        assert self._writer is not None
        grids, err = self._writer.read_tabs(roles)
        if err is not None or grids is None:
            raise ToolError(_WRITER_MESSAGES.get(err or "", JOURNAL_READ_ERROR_MESSAGE))
        return grids

    def _store_preview(
        self,
        *,
        plan: BookingPlan,
        isin: str,
        trade_day: calendar_date,
        target_row: int,
        journal_fingerprint: str,
        now: datetime,
    ) -> tuple[str, datetime]:
        """Bind a new opaque preview token to ``plan`` and ``journal_fingerprint``."""
        assert plan.effect is not None
        token = secrets.token_urlsafe(32)
        key = _hash_token(token)
        expires_at = now + self._ttl
        record = _BookingPreviewRecord(
            change_id=secrets.token_hex(16),
            txn_id=plan.txn_id,
            isin=isin,
            trade_day=trade_day,
            target_row=target_row,
            row_changes=plan.row_changes,
            planned_cells=dict(plan.planned_cells),
            units_before=plan.effect.quantity_before,
            journal_fingerprint=journal_fingerprint,
            created_at=now,
            expires_at=expires_at,
        )
        with self._lock:
            self._evict_if_full(now)
            self._records[key] = record
        return token, expires_at

    def preview_booking(
        self,
        *,
        isin: str,
        booking_date: str,
        kind: str,
        units: str | float | int,
        price_eur: str | float | int | None = None,
        amount_eur: str | float | int | None = None,
        fee_eur: str | float | int | None = None,
        tax_eur: str | float | int | None = None,
        broker_ref: str | None = None,
        note: str | None = None,
        fifo_cost_eur: str | float | int | None = None,
        accept_warnings: bool = False,
    ) -> dict[str, object]:
        """Validate one trade and return a non-mutating preview plus optional token.

        Writes nothing to Google Sheets and creates no SQLite change log file.
        Errors never receive a token; warnings receive a token only when
        ``accept_warnings=True``.
        """
        if not self.enabled:
            return _disabled_preview_payload(self._disabled_reason)
        if type(accept_warnings) is not bool:
            raise ToolError(INVALID_ACCEPT_WARNINGS_MESSAGE)
        if type(isin) is not str or not isin.strip():
            raise ToolError("ISIN fehlt oder ist ungültig.")
        if type(kind) is not str or not kind.strip():
            raise ToolError("Buchungsart fehlt oder ist ungültig.")

        parsed_day = _parse_iso_date(booking_date)
        parsed_units = _parse_decimal(units, "units")
        parsed_price = _parse_optional_decimal(price_eur, "price_eur")
        parsed_amount = _parse_optional_decimal(amount_eur, "amount_eur")
        parsed_fee = _parse_optional_decimal(fee_eur, "fee_eur")
        parsed_tax = _parse_optional_decimal(tax_eur, "tax_eur")
        parsed_fifo = _parse_optional_decimal(fifo_cost_eur, "fifo_cost_eur")
        parsed_ref = _parse_optional_text(broker_ref, "broker_ref")
        parsed_note = _parse_optional_text(note, "note")

        now = self._now()
        today = now.astimezone(_BERLIN).date()
        known_isins = self._read_known_isins(now)
        tx_grid = self._read_transactions_grid()
        raw_tables = _parse_transactions_grid(tx_grid)
        reserved_ids, max_unknown_row = _reserved_state_from_log(self._change_log)
        next_row = max(_last_non_empty_row(tx_grid), max_unknown_row) + 1

        normalized_isin = isin.strip().upper()
        trade = BookingInput(
            isin=normalized_isin,
            day=parsed_day,
            kind=kind,
            units=parsed_units,
            price_eur=parsed_price,
            amount_eur=parsed_amount,
            fee_eur=parsed_fee,
            tax_eur=parsed_tax,
            broker_ref=parsed_ref,
            note=parsed_note,
            fifo_cost_eur=parsed_fifo,
        )
        plan = plan_booking(
            trade,
            existing_transactions=raw_tables.transactions,
            known_isins=known_isins,
            today=today,
            next_transaction_row=next_row,
            reserved_txn_ids=reserved_ids,
        )

        errors = [_serialize_issue(issue) for issue in plan.errors]
        journal_incomplete_error = normalized_isin in raw_tables.incomplete and not any(
            item["code"] == "existing_journal_invalid" for item in errors
        )
        if journal_incomplete_error:
            errors.append(
                {
                    "code": "existing_journal_invalid",
                    "message": (
                        f"Bestehendes Journal enthält ungültige Zeile für ISIN '{normalized_isin}'; "
                        "Buchung kann nicht sicher geprüft werden."
                    ),
                }
            )
        warnings = [_serialize_issue(issue) for issue in plan.warnings]
        can_issue_token = not errors and (not warnings or accept_warnings)

        token: str | None = None
        expires_at: str | None = None
        if can_issue_token:
            fingerprint = _grid_fingerprint({JournalTabRole.TRANSACTIONS: tx_grid})
            issued_token, issued_expiry = self._store_preview(
                plan=plan,
                isin=normalized_isin,
                trade_day=parsed_day,
                target_row=next_row,
                journal_fingerprint=fingerprint,
                now=now,
            )
            token = issued_token
            expires_at = issued_expiry.isoformat()
            note_text = PREVIEW_READY_NOTE
        elif errors:
            note_text = PREVIEW_ERRORS_NOTE
        else:
            note_text = PREVIEW_WARNINGS_NOTE

        payload: dict[str, object] = {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": can_issue_token,
            "requires_warning_confirmation": bool(not errors and warnings and not accept_warnings),
            "warnings_accepted": bool(not errors and warnings and accept_warnings),
            "txn_id": plan.txn_id if not errors else None,
            "target_row": next_row if not errors else None,
            "new_row": None if journal_incomplete_error else _serialize_new_row(plan),
            "row_changes": (
                []
                if journal_incomplete_error
                else [_serialize_row_change(change) for change in plan.row_changes]
            ),
            "warnings": warnings,
            "errors": errors,
            "token": token,
            "expires_at": expires_at,
            "note": note_text,
        }
        payload.update(_serialize_effect(None if journal_incomplete_error else plan.effect))
        return payload

    def _build_readback_result(
        self,
        record: _BookingPreviewRecord,
        status: JournalWriteStatus,
        written_ranges: tuple[str, ...],
        message: str,
    ) -> dict[str, object]:
        """Read back ``Transaktionen`` after commit to verify ``txn_id`` and units."""
        assert self._writer is not None
        grids, read_err = self._writer.read_tabs((JournalTabRole.TRANSACTIONS,))
        if read_err is not None or grids is None:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_id": record.txn_id,
                "isin": record.isin,
                "target_row": record.target_row,
                "written_ranges": list(written_ranges),
                "units_before": _format_decimal(record.units_before),
                "units_after": None,
                "readback_verified": False,
                "message": READBACK_FAILED_MESSAGE,
            }

        tx_grid = grids[JournalTabRole.TRANSACTIONS]
        try:
            cells_ok = _verify_row_cells(tx_grid, record.target_row, record.planned_cells)
            readback_tables = _parse_transactions_grid(tx_grid)
        except ToolError:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_id": record.txn_id,
                "isin": record.isin,
                "target_row": record.target_row,
                "written_ranges": list(written_ranges),
                "units_before": _format_decimal(record.units_before),
                "units_after": None,
                "readback_verified": False,
                "message": READBACK_MISMATCH_MESSAGE,
            }

        found_row = any(
            txn.txn_id == record.txn_id
            and txn.isin == record.isin
            and txn.source_row == record.target_row
            for txn in readback_tables.transactions
        )
        units_before_readback = _units_at(
            readback_tables.transactions,
            record.isin,
            record.trade_day,
            record.txn_id,
            inclusive=False,
        )
        units_after_readback = _units_at(
            readback_tables.transactions,
            record.isin,
            record.trade_day,
            record.txn_id,
            inclusive=True,
        )
        verified = (
            cells_ok
            and found_row
            and record.isin not in readback_tables.incomplete
            and units_before_readback == record.units_before
            and units_after_readback is not None
        )
        return {
            "available": True,
            "enabled": True,
            "written": True,
            "status": status.value,
            "change_id": record.change_id,
            "txn_id": record.txn_id,
            "isin": record.isin,
            "target_row": record.target_row,
            "written_ranges": list(written_ranges),
            "units_before": _format_decimal(
                units_before_readback
                if units_before_readback is not None
                else record.units_before
            ),
            "units_after": (
                None if units_after_readback is None else _format_decimal(units_after_readback)
            ),
            "readback_verified": verified,
            "message": message if verified else READBACK_MISMATCH_MESSAGE,
        }

    def commit_booking(self, token: str) -> dict[str, object]:
        """Commit a previously previewed booking strictly from its opaque ``token``.

        Serializes parallel calls under ``self._lock`` so two concurrent commits
        of the same token execute at most one write and return identical results.
        """
        if not self.enabled:
            return _disabled_commit_payload(self._disabled_reason)
        if type(token) is not str or not _TOKEN_RE.fullmatch(token):
            raise ToolError(PREVIEW_TOKEN_INVALID_MESSAGE)

        key = _hash_token(token)
        assert self._writer is not None and self._grant_factory is not None
        with self._lock:
            now = self._now()
            record = self._records.get(key)
            if record is None:
                raise ToolError(PREVIEW_TOKEN_UNKNOWN_MESSAGE)
            if self._is_expired(record, now):
                self._records.pop(key, None)
                raise ToolError(PREVIEW_TOKEN_EXPIRED_MESSAGE)
            if record.first_result is not None:
                return _copy_result(record.first_result)

            roles = tuple(dict.fromkeys(change.tab for change in record.row_changes))
            live_grids = self._read_plan_grids(roles)
            live_fingerprint = _grid_fingerprint(live_grids)
            if not hmac.compare_digest(live_fingerprint, record.journal_fingerprint):
                raise ToolError(JOURNAL_CHANGED_MESSAGE)

            request = JournalWriteRequest(
                change_id=record.change_id,
                tool=COMMIT_TOOL_NAME,
                rows=_strip_empty_append_cells(record.row_changes),
            )
            grant = self._grant_factory(record.change_id, COMMIT_TOOL_NAME, now)
            result = self._writer.apply(request, grant=grant)

            if result.status in (JournalWriteStatus.WRITTEN, JournalWriteStatus.ALREADY_WRITTEN):
                payload = self._build_readback_result(
                    record,
                    result.status,
                    result.written_ranges,
                    result.message,
                )
                record.first_result = payload
                return _copy_result(payload)

            if result.status is JournalWriteStatus.UNKNOWN:
                payload = {
                    "available": True,
                    "enabled": True,
                    "written": False,
                    "status": result.status.value,
                    "change_id": record.change_id,
                    "txn_id": record.txn_id,
                    "isin": record.isin,
                    "target_row": record.target_row,
                    "written_ranges": list(result.written_ranges),
                    "units_before": _format_decimal(record.units_before),
                    "units_after": None,
                    "readback_verified": False,
                    "message": result.message,
                }
                # Cache uncertain outcomes so repeated calls never trigger a second write.
                record.first_result = payload
                return _copy_result(payload)

            if result.reason in ("row_not_empty", "before_mismatch", "changed_headers"):
                raise ToolError(JOURNAL_CHANGED_MESSAGE)
            raise ToolError(result.message)


__all__: list[str] = [
    "BOOKING_DISABLED_MESSAGE",
    "BOOKING_MISCONFIGURED_MESSAGE",
    "COMMIT_TOOL_NAME",
    "JOURNAL_CHANGED_MESSAGE",
    "BookingService",
]
