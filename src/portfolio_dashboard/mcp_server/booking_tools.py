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

import copy
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from datetime import date as calendar_date
from decimal import Decimal
from types import MappingProxyType
from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.analysis_report_store import _HEX32_RE
from portfolio_dashboard.booking_plan import (
    TOLERANCE_EUR,
    BookingEffect,
    BookingInput,
    BookingPlan,
    PlanIssue,
    _clean_optional_text,
    _parse_kind,
    _resolve_amount,
    plan_booking,
)
from portfolio_dashboard.correction_plan import (
    AffectedSale,
    SideTabNote,
    compute_affected_sales,
    is_blank_cell,
    later_oversell_issue,
    plan_correction,
)
from portfolio_dashboard.depot_row_plan import (
    NewInstrumentInput,
    plan_new_position_rows,
    validate_new_instrument_fields,
)
from portfolio_dashboard.journal_layout import (
    LayoutPlanner,
    LayoutTargets,
    backdated_warnings,
    side_tab_for,
)
from portfolio_dashboard.journal_writer import (
    _MESSAGES as _WRITER_MESSAGES,
)
from portfolio_dashboard.journal_writer import (
    DEPOT_ALLOWED_INVESTED_COLUMNS,
    DEPOT_FORBIDDEN_COLUMNS,
    CellKind,
    DepotRowInsert,
    JournalCellValue,
    JournalChangeLogError,
    JournalChangeRecord,
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriteRequest,
    JournalWriteStatus,
    RowChange,
    RowWriteMode,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    _validate_tab_headers,
)
from portfolio_dashboard.ledger import (
    INFLOWS,
    Transaction,
    TransactionKind,
    build_ledger,
)
from portfolio_dashboard.mcp_server.dcf_tools import _parse_decimal
from portfolio_dashboard.mcp_server.depot_tools import _format_decimal
from portfolio_dashboard.mcp_server.report_tools import _hash_token
from portfolio_dashboard.models import SnapshotStatus
from portfolio_dashboard.request_client import (
    STATUS_ERROR_TEXT,
    TIMEOUT_TEXT,
    LocalRequestClient,
    PendingRequest,
    RequestClient,
    RequestError,
    _normalize_request_id,
    interpret_status,
)
from portfolio_dashboard.sheet_parser import _normal_header
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
    TableSchemaError,
    _isin,
    parse_tables,
)
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.watchlist_writer import _cell_at, _GridCell
from portfolio_dashboard.web.report_import import _TOKEN_RE, MAX_PREVIEWS, PREVIEW_TTL

logger = logging.getLogger(__name__)

REFRESH_KIND = "full"
REFRESH_DISABLED_MESSAGE = "Für den MCP-Dienst ist keine Dashboard-Aktualisierung konfiguriert."
REFRESH_NONE_MESSAGE = "Es liegt noch kein Aktualisierungsauftrag nach einer Buchung vor."
REFRESH_UNKNOWN_MESSAGE = "Für diese Auftrags-ID liegt kein Aktualisierungsstatus vor."
REFRESH_QUEUED_MESSAGE = (
    "Dashboard-Aktualisierung wurde eingereiht (Status: wartet). "
    "Kurse und Analysen folgen im normalen nächtlichen Lauf."
)
REFRESH_REUSED_MESSAGE = (
    "Vorhandener Aktualisierungsauftrag wird mitbenutzt (Status: wartet). "
    "Kurse und Analysen folgen im normalen nächtlichen Lauf."
)
REFRESH_ALREADY_WRITTEN_MESSAGE = (
    "Die Buchung war bereits gespeichert; es wurde kein weiterer "
    "Aktualisierungsauftrag eingereiht. Kurse und Analysen folgen im normalen "
    "nächtlichen Lauf."
)
REFRESH_QUEUE_FAILED_MESSAGE = (
    "Die Buchung ist gespeichert; die Dashboard-Aktualisierung konnte nicht "
    "eingereiht werden und läuft spätestens mit dem nächsten nächtlichen Lauf."
)
REFRESH_NOT_CONFIGURED_MESSAGE = (
    "Die Buchung ist gespeichert; es ist keine Aktualisierungs-Warteschlange "
    "konfiguriert, daher übernimmt der nächste nächtliche Lauf."
)
INVALID_REFRESH_REQUEST_ID_MESSAGE = "Auftrags-ID ist keine gültige UUID4."
INTERNAL_REFRESH_STATUS_ERROR_MESSAGE = "Aktualisierungsstatus konnte nicht gelesen werden."

COMMIT_TOOL_NAME = "commit_booking"
COMMIT_CORRECTION_TOOL_NAME = "commit_correction"
COMMIT_UNDO_TOOL_NAME = "commit_undo"
DEFAULT_LIST_CHANGES_LIMIT = 50
MAX_LIST_CHANGES_LIMIT = 1000
CORRECTION_PREVIEW_READY_NOTE = (
    "Korrekturvorschau speichert nichts im Sheet oder Protokoll. Zeige beide Zeilen "
    "(vorher/nachher), Stückzahl, Kosten, betroffene spätere Verkäufe, Nebenblätter und "
    "Warnungen vollständig an, frage ausdrücklich nach und rufe commit_booking(token) erst "
    "nach einem ausdrücklichen Ja zu genau dieser Vorschau auf."
)
CORRECTION_PREVIEW_WARNINGS_NOTE = (
    "Die Korrekturvorschau enthält Warnungen und hat deshalb noch kein Token erhalten. "
    "Zeige alle Details und Warnungen vollständig an. Nur nach ausdrücklicher Bestätigung "
    "des Besitzers darfst du preview_correction erneut mit accept_warnings=true aufrufen."
)
CORRECTION_PREVIEW_ERRORS_NOTE = (
    "Die Korrekturvorschau enthält Fehler und kann nicht ausgeführt werden. "
    "Es wurde kein Token vergeben."
)
UNDO_PREVIEW_READY_NOTE = (
    "Rücknahmevorschau speichert nichts im Sheet oder Protokoll. Zeige alle betroffenen "
    "Zellen (aktuell/wiederhergestellt) und betroffenen Verkäufe vollständig an, frage "
    "ausdrücklich nach und rufe commit_booking(token) erst nach einem ausdrücklichen Ja "
    "zu genau dieser Vorschau auf."
)
UNDO_PREVIEW_ERRORS_NOTE = (
    "Die Rücknahme ist nicht möglich; es wurde kein Token vergeben und nichts wird geändert."
)
INVALID_CHANGE_ID_MESSAGE = (
    "Ungültige Änderungs-ID; erwartet wird eine 32-stellige Hex-ID aus list_changes."
)
INVALID_LIMIT_MESSAGE = (
    f"limit muss eine ganze Zahl zwischen 1 und {MAX_LIST_CHANGES_LIMIT} sein."
)
INVALID_CHANGES_OBJECT_MESSAGE = "changes muss ein Objekt mit Feldänderungen sein."
INVALID_REMOVE_MESSAGE = "remove muss ein Wahrheitswert (true/false) sein."
CHANGE_NOT_FOUND_MESSAGE = "Änderungs-ID ist im Änderungsprotokoll nicht vorhanden."
CHANGE_NOT_WRITTEN_MESSAGE = (
    "Diese Änderung wurde noch nicht geschrieben und kann nicht rückgängig gemacht werden."
)
CHANGE_STATE_UNKNOWN_MESSAGE = (
    "Diese Änderung hat den Status 'unklar'; bitte zuerst prüfen/abgleichen, bevor sie "
    "rückgängig gemacht wird."
)
UNDO_FORMULA_UNSUPPORTED_MESSAGE = (
    "Änderungen mit Formeln (z. B. eingefügte Depot-Zeilen) können nicht automatisch "
    "rückgängig gemacht werden; bitte manuell prüfen."
)
UNDO_NO_CHANGES_MESSAGE = "Diese Änderung enthält keine wiederherstellbaren Zelländerungen."
UNDO_CORRUPT_RECORD_MESSAGE = (
    "Protokolleintrag kann nicht eindeutig zugeordnet werden; bitte manuell prüfen."
)
_CORRECTION_SIDE_TABS = (
    JournalTabRole.PURCHASES,
    JournalTabRole.SALES,
    JournalTabRole.DEPOT,
)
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
MAX_BATCH_ROWS = 50
BATCH_ROWS_INVALID_MESSAGE = "rows muss eine Liste von Buchungsobjekten sein."
BATCH_EMPTY_MESSAGE = "Mindestens eine Buchungszeile ist erforderlich."
BATCH_TOO_LARGE_MESSAGE = f"Höchstens {MAX_BATCH_ROWS} Buchungszeilen je Vorschau sind erlaubt."
BATCH_PREVIEW_READY_NOTE = (
    "Sammelvorschau speichert nichts im Sheet oder Protokoll. Zeige alle geplanten Zeilen, "
    "übersprungenen Zeilen und Warnungen vollständig an, frage ausdrücklich nach und rufe "
    "commit_booking(token) erst nach einem ausdrücklichen Ja zu genau dieser Vorschau auf."
)
BATCH_PREVIEW_WARNINGS_NOTE = (
    "Die Sammelvorschau enthält Warnungen und hat deshalb noch kein Token erhalten. "
    "Zeige alle Zeilen und Warnungen vollständig an. Nur nach ausdrücklicher Bestätigung "
    "des Besitzers darfst du preview_bookings erneut mit accept_warnings=true aufrufen."
)
BATCH_PREVIEW_ERRORS_NOTE = (
    "Die Sammelvorschau enthält Fehler; es wurde kein Token vergeben und nichts wird gebucht."
)
BATCH_ALL_SKIPPED_NOTE = (
    "Alle Zeilen mit bekannter broker_ref sind bereits im Journal vorhanden; "
    "es gibt nichts zu buchen und es wurde kein Token vergeben."
)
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
_BATCH_REQUIRED_FIELDS = ("isin", "date", "kind", "units")
_NEW_POSITION_FIELDS = (
    "name",
    "instrument_type",
    "category",
    "equity_form",
    "share_class",
    "google_symbol",
    "yahoo_symbol",
    "yahoo_venue",
    "currency",
)
_BATCH_ROW_FIELDS = frozenset(
    {
        "isin",
        "date",
        "kind",
        "units",
        "price_eur",
        "amount_eur",
        "fee_eur",
        "tax_eur",
        "broker_ref",
        "note",
        "fifo_cost_eur",
        *_NEW_POSITION_FIELDS,
    }
)
_ONE_NEW_POSITION_PER_BATCH_MESSAGE = (
    "Pro Sammelvorschau kann höchstens eine neue Position angelegt werden; "
    "bitte weitere neue Positionen einzeln buchen."
)
_MIXED_NEW_POSITION_MESSAGE = (
    "Mit Layoutdatei können eine neue Position und Buchungen auf bestehende Positionen "
    "nicht in derselben Vorschau stehen; bitte getrennt buchen."
)
_PARTIAL_INSTRUMENT_MESSAGE = (
    "Für ISIN '{isin}' existiert bereits eine unvollständige oder doppelte Zeile in "
    "'Instrumente'; keine automatische Ergänzung."
)
_UNKNOWN_DEPOT_INSERT_MESSAGE = (
    "Ein früherer Depot-Zeileneinfügevorgang hat den Status 'unklar'; bitte zuerst prüfen."
)
_NEW_POSITION_TABS = (
    JournalTabRole.TRANSACTIONS,
    JournalTabRole.INSTRUMENTS,
    JournalTabRole.MANUAL_PRICES,
    JournalTabRole.DEPOT,
)


@dataclass(frozen=True, slots=True)
class _ParsedBatchRow:
    """Validated single input row from ``preview_bookings`` before planning."""

    input_index: int
    isin: str
    day: calendar_date
    kind: str
    parsed_kind: TransactionKind
    units: Decimal
    price_eur: Decimal | None
    amount_eur: Decimal | None
    fee_eur: Decimal | None
    tax_eur: Decimal | None
    fifo_cost_eur: Decimal | None
    broker_ref: str | None
    note: str | None
    name: str | None = None
    instrument_type: str | None = None
    category: str | None = None
    equity_form: str | None = None
    share_class: str | None = None
    google_symbol: str | None = None
    yahoo_symbol: str | None = None
    yahoo_venue: str | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class _PlannedRowEntry:
    """One planned journal row bound inside a single- or multi-row preview."""

    txn_id: str
    isin: str
    trade_day: calendar_date
    target_row: int
    planned_cells: Mapping[str, JournalCellValue]
    units_before: Decimal


@dataclass(slots=True)
class _BookingPreviewRecord:
    """Server-side preview state bound to one SHA-256-indexed opaque token."""

    change_id: str
    entries: tuple[_PlannedRowEntry, ...]
    row_changes: tuple[RowChange, ...]
    journal_fingerprint: str
    created_at: datetime
    expires_at: datetime
    tool: str = COMMIT_TOOL_NAME
    is_batch: bool = False
    is_correction: bool = False
    is_undo: bool = False
    undo_of: str | None = None
    remove: bool = False
    skipped: tuple[dict[str, object], ...] = ()
    affected_sales: tuple[dict[str, object], ...] = ()
    fingerprint_tabs: tuple[JournalTabRole, ...] = ()
    depot_insert: DepotRowInsert | None = None
    first_result: dict[str, object] | None = None

    def __repr__(self) -> str:
        ids = [entry.txn_id for entry in self.entries]
        return (
            f"_BookingPreviewRecord(tool={self.tool!r}, txn_ids={ids!r}, "
            f"is_batch={self.is_batch!r}, committed={self.first_result is not None!r})"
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
    if cell.kind is CellKind.FORMULA:
        return cell.formula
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


def _grid_fingerprint(
    grids: Mapping[JournalTabRole, Sequence[Sequence[_GridCell]]],
    *,
    ignore_results: bool = False,
) -> str:
    """Compute a SHA-256 fingerprint over all non-empty cells (values and formulas).

    :param ignore_results: Leave formula results outside ``Transaktionen`` out, because
        live prices in ``Depot`` change between preview and commit.
    """
    canonical: dict[str, list[list[object]]] = {}
    for role in sorted(grids, key=lambda item: item.value):
        entries: list[list[object]] = []
        for row_idx, row in enumerate(grids[role]):
            for col_idx, cell in enumerate(row):
                if cell.is_completely_empty:
                    continue
                if (
                    ignore_results
                    and role is not JournalTabRole.TRANSACTIONS
                    and (cell.formula is not None or not cell.entered_present)
                ):
                    if cell.formula is not None:
                        entries.append([row_idx, col_idx, cell.formula])
                    continue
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
    """Read reserved ``txn_id``s and highest ``unklar`` transaction row without creating DB."""
    reserved_ids, max_unknown_rows, _ = _reserved_all_tabs_from_log(change_log)
    return reserved_ids, max_unknown_rows.get(JournalTabRole.TRANSACTIONS, 1)


def _reserved_all_tabs_from_log(
    change_log: SqliteJournalChangeLog | None,
) -> tuple[set[str], dict[JournalTabRole, int], bool]:
    """Read reserved IDs, highest ``unklar`` row per tab and pending Depot inserts."""
    if change_log is None or not change_log.db_path.exists():
        return set(), {}, False
    try:
        records = change_log.list_changes(limit=_MAX_CHANGE_LOG_SCAN)
    except JournalChangeLogError:
        raise ToolError(CHANGE_LOG_READ_ERROR_MESSAGE) from None
    reserved_ids: set[str] = set()
    max_unknown_rows: dict[JournalTabRole, int] = {}
    has_unknown_depot_insert = False
    for record in records:
        # Include cells_before so removed or undone booking IDs stay retired forever.
        for cell in (*record.cells_before, *record.cells_after):
            if (
                cell.tab is JournalTabRole.TRANSACTIONS
                and _normal_header(cell.column) == "txn_id"
                and cell.value.kind is CellKind.TEXT
                and cell.value.text is not None
            ):
                reserved_ids.add(cell.value.text)
        for cell in record.cells_after:
            if record.state is JournalChangeState.UNKNOWN:
                if cell.row > max_unknown_rows.get(cell.tab, 1):
                    max_unknown_rows[cell.tab] = cell.row
                if cell.tab is JournalTabRole.DEPOT and cell.value.kind is CellKind.FORMULA:
                    has_unknown_depot_insert = True
    return reserved_ids, max_unknown_rows, has_unknown_depot_insert


def _grid_header_map(
    grid: Sequence[Sequence[_GridCell]],
    required_headers: Sequence[str],
    table_label: str,
) -> tuple[dict[str, str], dict[str, int]]:
    """Return ``(norm -> original_header, norm -> col_index)`` or raise ``ToolError``."""
    if not grid:
        raise ToolError(f"Überschriften in '{table_label}' fehlen oder sind ungültig.")
    headers: dict[str, str] = {}
    col_map: dict[str, int] = {}
    for col_idx, cell in enumerate(grid[0]):
        if cell.formula is not None:
            raise ToolError(f"Überschriften in '{table_label}' enthalten eine Formel.")
        if type(cell.effective) is str:
            text = cell.effective.strip()
            norm = _normal_header(text)
            if norm:
                if norm in col_map:
                    raise ToolError(
                        f"Überschrift '{text}' in '{table_label}' ist mehrfach vorhanden."
                    )
                headers[norm] = text
                col_map[norm] = col_idx
    for expected in required_headers:
        if _normal_header(expected) not in col_map:
            raise ToolError(
                f"Pflichtspalte '{expected}' fehlt in '{table_label}'."
            )
    return headers, col_map


def _has_partial_instrument_isin(
    inst_grid: Sequence[Sequence[_GridCell]],
    inst_col_map: Mapping[str, int],
    target_isin: str,
) -> bool:
    """Return True if any raw ``Instrumente`` row already carries ``target_isin``."""
    isin_col = inst_col_map["isin"]
    for row in inst_grid[1:]:
        cell = row[isin_col] if isin_col < len(row) else _GridCell()
        if type(cell.effective) is str and cell.effective.strip().upper() == target_isin:
            return True
    return False


def _price_exists_for_isin(
    price_grid: Sequence[Sequence[_GridCell]],
    price_col_map: Mapping[str, int],
    target_isin: str,
) -> bool:
    """Return True if ``Kurse_manuell`` already has a row for ``target_isin``."""
    isin_col = price_col_map["isin"]
    for row in price_grid[1:]:
        cell = row[isin_col] if isin_col < len(row) else _GridCell()
        if type(cell.effective) is str and cell.effective.strip().upper() == target_isin:
            return True
    return False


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


def _target_arguments(targets: LayoutTargets | None) -> dict[str, object]:
    """Return the ``plan_booking`` arguments for the tabs of a private layout."""
    if targets is None:
        return {}
    return {
        "side_tab_target": targets.side_tab_target,
        "depot_row": targets.depot_row,
        "current_invested_eur": targets.current_invested_eur,
    }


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
        if not expected.matches_cell(cell):
            return False
    return True


def _serialize_tx_row(row_map: Mapping[str, JournalCellValue]) -> dict[str, str | None] | None:
    """Serialize all 12 ``Transaktionen`` columns from a typed cell mapping."""
    if not row_map:
        return None
    return {
        col: _serialize_cell_value(row_map[col]) if col in row_map else None
        for col in TRANSACTION_COLUMNS
    }


def _serialize_affected_sale(sale: AffectedSale) -> dict[str, object]:
    """Serialize one sale whose FIFO cost or realised result changes."""
    return {
        "txn_id": sale.txn_id,
        "source_row": sale.source_row,
        "date": sale.day.isoformat(),
        "isin": sale.isin,
        "proceeds_eur": _format_decimal(sale.proceeds_eur, min_decimals=2),
        "tax_before_eur": _format_decimal(sale.tax_before_eur, min_decimals=2),
        "tax_after_eur": _format_decimal(sale.tax_after_eur, min_decimals=2),
        "fifo_cost_before_eur": _format_decimal(sale.fifo_cost_before_eur, min_decimals=2),
        "fifo_cost_after_eur": _format_decimal(sale.fifo_cost_after_eur, min_decimals=2),
        "realized_before_tax_before_eur": _format_decimal(
            sale.realized_before_tax_before_eur, min_decimals=2
        ),
        "realized_before_tax_after_eur": _format_decimal(
            sale.realized_before_tax_after_eur, min_decimals=2
        ),
        "realized_after_tax_before_eur": _format_decimal(
            sale.realized_after_tax_before_eur, min_decimals=2
        ),
        "realized_after_tax_after_eur": _format_decimal(
            sale.realized_after_tax_after_eur, min_decimals=2
        ),
    }


def _serialize_side_tab_note(note: SideTabNote) -> dict[str, object]:
    """Serialize one side-tab inspection note for preview output."""
    return {
        "tab": note.tab,
        "status": note.status,
        "row": note.row,
        "message": note.message,
    }


def _parse_correction_changes(raw: object) -> dict[str, object]:
    """Convert raw JSON-like correction fields into typed ``date``/``Decimal``/text values."""
    if not isinstance(raw, Mapping):
        raise ToolError(INVALID_CHANGES_OBJECT_MESSAGE)
    parsed: dict[str, object] = {}
    for key, value in raw.items():
        if type(key) is not str:
            parsed[str(key)] = value
            continue
        if key == "date":
            parsed[key] = _parse_iso_date(value)
        elif key in ("units", "price_eur", "amount_eur", "fee_eur", "tax_eur"):
            parsed[key] = _parse_optional_decimal(value, key)
        elif key in ("isin", "kind", "broker_ref", "note"):
            parsed[key] = _parse_optional_text(value, key)
        else:
            parsed[key] = value
    return parsed


def _serialize_change_record(record: JournalChangeRecord) -> dict[str, object]:
    """Format one ``JournalChangeRecord`` for ``list_changes`` output."""
    txn_ids = sorted(
        {
            cell.value.text
            for cell in (*record.cells_before, *record.cells_after)
            if cell.tab is JournalTabRole.TRANSACTIONS
            and _normal_header(cell.column) == "txn_id"
            and cell.value.kind is CellKind.TEXT
            and cell.value.text is not None
        }
    )
    tabs = sorted({cell.tab.value for cell in (*record.cells_before, *record.cells_after)})
    # Side tab formulas are copies an undo can take back; a Depot formula means a new row.
    has_formula = any(
        cell.value.kind is CellKind.FORMULA and cell.tab is JournalTabRole.DEPOT
        for cell in (*record.cells_before, *record.cells_after)
    )
    return {
        "change_id": record.change_id,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "tool": record.tool,
        "state": record.state.value,
        "hint": record.hint,
        "txn_ids": txn_ids,
        "tabs": tabs,
        "cells_before": [
            {
                "tab": cell.tab.value,
                "row": cell.row,
                "column": cell.column,
                "range_a1": cell.range_a1,
                "value": _serialize_cell_value(cell.value),
            }
            for cell in record.cells_before
        ],
        "cells_after": [
            {
                "tab": cell.tab.value,
                "row": cell.row,
                "column": cell.column,
                "range_a1": cell.range_a1,
                "value": _serialize_cell_value(cell.value),
            }
            for cell in record.cells_after
        ],
        "can_undo": record.state is JournalChangeState.WRITTEN and not has_formula,
    }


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
    """Return a deep copy of a cached commit payload so callers cannot mutate it."""
    return copy.deepcopy(dict(payload))


def _serialize_batch_issue(row_index: int, code: str, message: str) -> dict[str, object]:
    """Format one warning or error with 0-based ``row_index`` and 1-based German row label."""
    prefix = f"Zeile {row_index + 1}: "
    return {
        "row_index": row_index,
        "row_number": row_index + 1,
        "code": code,
        "message": message if message.startswith(prefix) else f"{prefix}{message}",
    }


def _parse_batch_row(
    row_index: int, raw: object
) -> tuple[_ParsedBatchRow | None, list[dict[str, object]]]:
    """Validate one raw batch row, collecting every field error without short-circuiting."""
    if not isinstance(raw, Mapping):
        return None, [
            _serialize_batch_issue(row_index, "invalid_row", "Buchungszeile muss ein Objekt sein.")
        ]

    errors: list[dict[str, object]] = []
    unknown = sorted(str(key) for key in raw if type(key) is not str or key not in _BATCH_ROW_FIELDS)
    if unknown:
        errors.append(
            _serialize_batch_issue(
                row_index,
                "unknown_fields",
                f"Unbekannte Felder: {', '.join(unknown)}.",
            )
        )

    for required in _BATCH_REQUIRED_FIELDS:
        if required not in raw or raw[required] is None:
            errors.append(
                _serialize_batch_issue(
                    row_index,
                    f"missing_{required}",
                    f"Pflichtfeld '{required}' fehlt.",
                )
            )

    raw_isin = raw.get("isin")
    normalized_isin: str | None = None
    if "isin" in raw and raw_isin is not None:
        if type(raw_isin) is not str or not raw_isin.strip():
            errors.append(
                _serialize_batch_issue(row_index, "invalid_isin", "ISIN fehlt oder ist ungültig.")
            )
        else:
            normalized_isin = raw_isin.strip().upper()

    parsed_day: calendar_date | None = None
    if "date" in raw and raw.get("date") is not None:
        try:
            parsed_day = _parse_iso_date(raw.get("date"))
        except ToolError as exc:
            errors.append(_serialize_batch_issue(row_index, "invalid_day", str(exc)))

    raw_kind = raw.get("kind")
    parsed_kind: TransactionKind | None = None
    cleaned_kind: str | None = None
    if "kind" in raw and raw_kind is not None:
        if type(raw_kind) is not str or not raw_kind.strip():
            errors.append(
                _serialize_batch_issue(
                    row_index, "unsupported_kind", "Buchungsart fehlt oder ist ungültig."
                )
            )
        else:
            cleaned_kind = raw_kind.strip()
            parsed_kind = _parse_kind(cleaned_kind)
            if parsed_kind is None:
                errors.append(
                    _serialize_batch_issue(
                        row_index,
                        "unsupported_kind",
                        "Nicht unterstützte Buchungsart; erlaubt sind nur Kauf, Sparplan und Verkauf.",
                    )
                )

    parsed_units: Decimal | None = None
    if "units" in raw and raw.get("units") is not None:
        try:
            parsed_units = _parse_decimal(raw.get("units"), "units")
        except ToolError as exc:
            errors.append(_serialize_batch_issue(row_index, "invalid_units", str(exc)))

    decimals: dict[str, Decimal | None] = {}
    for field_name in ("price_eur", "amount_eur", "fee_eur", "tax_eur", "fifo_cost_eur"):
        try:
            decimals[field_name] = _parse_optional_decimal(raw.get(field_name), field_name)
        except ToolError as exc:
            decimals[field_name] = None
            errors.append(_serialize_batch_issue(row_index, f"invalid_{field_name}", str(exc)))

    text_issues: list[PlanIssue] = []
    broker_ref = _clean_optional_text(raw.get("broker_ref"), "broker_ref", text_issues)
    note = _clean_optional_text(raw.get("note"), "notiz", text_issues)
    for issue in text_issues:
        errors.append(_serialize_batch_issue(row_index, issue.code, issue.message))

    opt_texts: dict[str, str | None] = {}
    for field_name in _NEW_POSITION_FIELDS:
        try:
            opt_texts[field_name] = _parse_optional_text(raw.get(field_name), field_name)
        except ToolError as exc:
            opt_texts[field_name] = None
            errors.append(_serialize_batch_issue(row_index, f"invalid_{field_name}", str(exc)))

    if (
        errors
        or normalized_isin is None
        or parsed_day is None
        or cleaned_kind is None
        or parsed_kind is None
        or parsed_units is None
    ):
        return None, errors

    return (
        _ParsedBatchRow(
            input_index=row_index,
            isin=normalized_isin,
            day=parsed_day,
            kind=cleaned_kind,
            parsed_kind=parsed_kind,
            units=parsed_units,
            price_eur=decimals["price_eur"],
            amount_eur=decimals["amount_eur"],
            fee_eur=decimals["fee_eur"],
            tax_eur=decimals["tax_eur"],
            fifo_cost_eur=decimals["fifo_cost_eur"],
            broker_ref=broker_ref,
            note=note,
            name=opt_texts["name"],
            instrument_type=opt_texts["instrument_type"],
            category=opt_texts["category"],
            equity_form=opt_texts["equity_form"],
            share_class=opt_texts["share_class"],
            google_symbol=opt_texts["google_symbol"],
            yahoo_symbol=opt_texts["yahoo_symbol"],
            yahoo_venue=opt_texts["yahoo_venue"],
            currency=opt_texts["currency"],
        ),
        [],
    )


def _matches_existing_transaction(row: _ParsedBatchRow, existing: Transaction) -> bool:
    """Return True when ``row`` is valid and matches ``existing`` across key booking fields."""
    if (existing.day, existing.isin, existing.kind, existing.quantity) != (
        row.day,
        row.isin,
        row.parsed_kind,
        row.units,
    ):
        return False
    if row.units <= _ZERO:
        return False
    if row.parsed_kind in INFLOWS and (
        (row.tax_eur is not None and row.tax_eur != _ZERO)
        or row.fifo_cost_eur is not None
    ):
        return False
    if any(
        value is not None and value < _ZERO
        for value in (row.price_eur, row.amount_eur, row.fee_eur, row.fifo_cost_eur)
    ):
        return False
    if (
        row.price_eur is not None
        and existing.price_eur is not None
        and row.price_eur != existing.price_eur
    ):
        return False
    resolve_issues: list[PlanIssue] = []
    resolved_amount, _ = _resolve_amount(
        kind=row.parsed_kind,
        units=row.units,
        price_eur=row.price_eur,
        amount_eur=row.amount_eur,
        fee_eur=row.fee_eur,
        issues=resolve_issues,
    )
    if resolve_issues or resolved_amount is None:
        return False
    if (
        existing.amount_eur is not None
        and abs(resolved_amount - existing.amount_eur) > TOLERANCE_EUR
    ):
        return False
    if row.parsed_kind is TransactionKind.SALE:
        expected_tax = row.tax_eur if row.tax_eur is not None else _ZERO
        existing_tax = existing.tax_eur if existing.tax_eur is not None else _ZERO
        if abs(expected_tax - existing_tax) > TOLERANCE_EUR:
            return False
    return True


def _is_distinct_ref_duplicate_warning(
    broker_ref: str | None,
    row_key: tuple[calendar_date, str, TransactionKind, Decimal],
    cumulative: Sequence[Transaction],
) -> bool:
    """Return True when every matching row carries a different non-empty ``broker_ref``."""
    if broker_ref is None:
        return False
    matches = [
        txn
        for txn in cumulative
        if (txn.day, txn.isin, txn.kind, txn.quantity) == row_key
    ]
    return bool(matches) and all(
        txn.broker_ref is not None and txn.broker_ref != broker_ref for txn in matches
    )


def _planned_transaction(
    plan: BookingPlan,
    row: _ParsedBatchRow,
    target_row: int,
) -> Transaction:
    """Build a ``Transaction`` from a checked ``BookingPlan`` for subsequent batch planning."""
    amount_cell = plan.planned_cells.get("betrag_eur")
    tax_cell = plan.planned_cells.get("steuern_eur")
    return Transaction(
        txn_id=plan.txn_id,
        day=row.day,
        isin=row.isin,
        kind=row.parsed_kind,
        quantity=row.units,
        source_row=target_row,
        amount_eur=amount_cell.number if amount_cell is not None else None,
        broker_ref=row.broker_ref,
        tax_eur=tax_cell.number if tax_cell is not None else None,
        price_eur=row.price_eur,
    )


def _unavailable_refresh_status(reason: str) -> dict[str, object]:
    """Build the neutral disabled response for ``get_refresh_status``."""
    return {
        "available": False,
        "id": None,
        "kind": REFRESH_KIND,
        "status": "unavailable",
        "label": "nicht verfügbar",
        "reason": reason,
        "code": None,
        "final": True,
        "reload": False,
        "booking_written": None,
        "message": reason,
    }


def _refresh_message(state: str, label: str, *, booking_written: bool | None) -> str:
    """Format a German status sentence without ever marking a booking as failed."""
    if booking_written is True:
        if state == "done":
            return (
                "Die Buchung ist gespeichert; die Dashboard-Aktualisierung ist fertig. "
                "Kurse und Analysen folgen im normalen nächtlichen Lauf."
            )
        if state == "failed":
            return (
                "Die Buchung bleibt gespeichert; die Dashboard-Aktualisierung ist "
                f"fehlgeschlagen ({label})."
            )
        if state == "running":
            return "Die Buchung ist gespeichert; die Dashboard-Aktualisierung läuft."
        if state == "queued":
            return REFRESH_QUEUED_MESSAGE
        if state == "timeout":
            return f"Die Buchung bleibt gespeichert; {label}."
        return f"Die Buchung bleibt gespeichert; Aktualisierungsstatus: {label}."
    if state == "done":
        return (
            "Die Dashboard-Aktualisierung ist fertig. "
            "Kurse und Analysen folgen im normalen nächtlichen Lauf."
        )
    if state == "failed":
        return f"Die Dashboard-Aktualisierung ist fehlgeschlagen ({label})."
    if state == "running":
        return "Die Dashboard-Aktualisierung läuft."
    if state == "queued":
        return "Die Dashboard-Aktualisierung wartet auf Ausführung."
    return label


def read_refresh_status(
    client: RequestClient | None,
    request_id: str | None = None,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    pending: PendingRequest | None = None,
    booking_written: bool | None = None,
) -> dict[str, object]:
    """Read and interpret the status of one Depot refresh request.

    :param client: Configured :class:`RequestClient`, or ``None`` when unavailable.
    :param request_id: Canonical UUID4 request ID, or ``None`` when none was queued.
    :param clock: Reference UTC clock for timeout interpretation.
    :param pending: Optional tracked request carrying the original ``submitted_at``.
    :param booking_written: ``True`` only for requests known to follow a written booking.
    :return: JSON-ready status mapping with German ``label`` and ``message``.
    :raises ToolError: When ``request_id`` is not a canonical UUID4 string.
    """
    if client is None:
        return _unavailable_refresh_status(REFRESH_DISABLED_MESSAGE)
    if request_id is None:
        return {
            "available": True,
            "id": None,
            "kind": REFRESH_KIND,
            "status": "none",
            "label": "kein Auftrag",
            "reason": None,
            "code": None,
            "final": True,
            "reload": False,
            "booking_written": None,
            "message": REFRESH_NONE_MESSAGE,
        }
    try:
        normalized_id = _normalize_request_id(request_id)
    except ValueError:
        raise ToolError(INVALID_REFRESH_REQUEST_ID_MESSAGE) from None
    now = clock().astimezone(UTC)
    reason = None
    try:
        payload = client.read_status(normalized_id)
    except RequestError:
        payload = None
        reason = STATUS_ERROR_TEXT
    if reason is not None or (payload is None and pending is None):
        reason = reason or REFRESH_UNKNOWN_MESSAGE
        return {
            "available": True,
            "id": normalized_id,
            "kind": REFRESH_KIND,
            "status": "unknown",
            "label": TIMEOUT_TEXT,
            "reason": reason,
            "code": None,
            "final": False,
            "reload": False,
            "booking_written": booking_written,
            "message": _refresh_message("unknown", reason, booking_written=booking_written),
        }
    tracked = (
        pending
        if pending is not None and pending.id == normalized_id
        else PendingRequest(normalized_id, REFRESH_KIND, None, now)
    )
    view = interpret_status(tracked, payload, now)
    return {
        "available": True,
        "id": normalized_id,
        "kind": REFRESH_KIND,
        "status": view.state,
        "label": view.label,
        "reason": view.reason,
        "code": view.code,
        "final": view.is_final,
        "reload": view.should_reload,
        "booking_written": booking_written,
        "message": _refresh_message(view.state, view.label, booking_written=booking_written),
    }


def _not_queued_refresh_payload(
    *,
    reason: str | None,
    message: str,
    label: str = "nicht eingereiht",
) -> dict[str, object]:
    """Build the commit ``refresh`` payload when no new request was queued."""
    return {
        "id": None,
        "kind": REFRESH_KIND,
        "status": "not_queued",
        "label": label,
        "final": True,
        "reload": False,
        "queued": False,
        "reused": False,
        "booking_written": True,
        "reason": reason,
        "message": message,
    }


class _BookingRefresh:
    """Track refresh requests for a booking service under its commit lock."""

    def __init__(
        self, refresh_client: LocalRequestClient | None, clock: Callable[[], datetime], max_previews: int,
    ) -> None:
        """Share the clock, lock and request tracking with the booking coordinator."""
        self._refresh_client = refresh_client
        self._clock = clock
        self._max_previews = max_previews
        self._lock = threading.Lock()
        self._booking_refreshes: dict[str, PendingRequest] = {}

    @property
    def has_refresh_client(self) -> bool:
        """Return True when a refresh request client is wired into this service."""
        return self._refresh_client is not None

    def _queue_depot_refresh(self) -> dict[str, object]:
        """Queue or coalesce one ``full`` refresh request without failing the booking.

        Must be called while ``self._lock`` is held.
        """
        if self._refresh_client is None:
            return _not_queued_refresh_payload(
                reason=REFRESH_DISABLED_MESSAGE,
                message=REFRESH_NOT_CONFIGURED_MESSAGE,
            )
        try:
            pending, reused = self._refresh_client.submit_booking_refresh()
        except (RequestError, OSError, ValueError) as exc:
            logger.warning("booking_refresh_queue_failed type=%s", type(exc).__name__)
            reason = str(exc) if isinstance(exc, RequestError) else REFRESH_QUEUE_FAILED_MESSAGE
            return _not_queued_refresh_payload(
                reason=reason,
                message=REFRESH_QUEUE_FAILED_MESSAGE,
            )
        self._booking_refreshes.pop(pending.id, None)
        self._booking_refreshes[pending.id] = pending
        if len(self._booking_refreshes) > self._max_previews:
            del self._booking_refreshes[next(iter(self._booking_refreshes))]
        return {
            "id": pending.id,
            "kind": REFRESH_KIND,
            "status": "queued",
            "label": "wartet",
            "final": False,
            "reload": False,
            "queued": True,
            "reused": reused,
            "booking_written": True,
            "reason": None,
            "message": REFRESH_REUSED_MESSAGE if reused else REFRESH_QUEUED_MESSAGE,
        }

    def get_refresh_status(self, request_id: str | None = None) -> dict[str, object]:
        """Return the status of one refresh request, or the latest booking refresh.

        :param request_id: Optional canonical UUID4 from ``commit_booking``'s ``refresh.id``.
        :return: Status payload with German ``label`` and ``booking_written`` flag.
        :raises ToolError: When ``request_id`` is not a canonical UUID4 string.
        """
        with self._lock:
            client = self._refresh_client
            if client is None:
                return _unavailable_refresh_status(REFRESH_DISABLED_MESSAGE)
            if request_id is None:
                request_id = next(reversed(self._booking_refreshes), None)
            pending = self._booking_refreshes.get(request_id) if request_id is not None else None
        return read_refresh_status(
            client,
            request_id,
            clock=self._clock,
            pending=pending,
            booking_written=True if pending is not None else None,
        )


class BookingService(_BookingRefresh):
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
        refresh_client: LocalRequestClient | None = None,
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
        :param refresh_client: Optional local client queueing Depot refreshes after commits.
        :param clock: Reference UTC clock for ``today`` and token expiry checks.
        :param ttl: Token validity duration (defaults to 10 minutes).
        :param max_previews: Maximum retained preview records in memory.
        :param disabled_reason: German reason returned when writes are unavailable.
        """
        super().__init__(refresh_client, clock, max_previews)
        self._writer = writer
        self._journal_reader = journal_reader
        self._grant_factory = grant_factory
        self._change_log = change_log
        self._ttl = ttl
        self._disabled_reason = disabled_reason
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

    def _read_instruments(self, now: datetime) -> Mapping[str, InstrumentRecord]:
        """Read ``Instrumente`` records via the uncached read-only reader."""
        assert self._journal_reader is not None
        try:
            result = self._journal_reader(now)
        except Exception:
            raise ToolError(INSTRUMENTS_UNAVAILABLE_MESSAGE) from None
        if result.snapshot.status is SnapshotStatus.FAILED or result.tables is None:
            raise ToolError(INSTRUMENTS_UNAVAILABLE_MESSAGE)
        return {rec.isin: rec for rec in result.tables.instruments}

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

    def _fingerprint(
        self, grids: Mapping[JournalTabRole, Sequence[Sequence[_GridCell]]]
    ) -> str:
        """Fingerprint ``grids`` the same way for preview and commit."""
        assert self._writer is not None
        return _grid_fingerprint(grids, ignore_results=self._writer.has_layout)

    def _booking_tabs(
        self, kinds: Sequence[TransactionKind], *, new_position: bool
    ) -> tuple[JournalTabRole, ...]:
        """Return every tab a booking preview reads, in one request."""
        assert self._writer is not None
        tabs = _NEW_POSITION_TABS if new_position else (JournalTabRole.TRANSACTIONS,)
        if self._writer.has_layout:
            tabs = (*tabs, *(side_tab_for(kind) for kind in kinds), JournalTabRole.DEPOT)
        return tuple(dict.fromkeys(tabs))

    def _depot_layout(self) -> dict[str, object]:
        """Return title and ISIN header of ``Depot`` for planning a new position row."""
        assert self._writer is not None
        policy = self._writer.tab_policies.get(JournalTabRole.DEPOT)
        if policy is None or not policy.field_headers:
            return {}
        return {
            "depot_title": policy.sheet_title,
            "depot_isin_header": policy.field_headers["isin"],
        }

    def _depot_header_map(
        self, depot_grid: Sequence[Sequence[_GridCell]]
    ) -> tuple[dict[str, str], dict[str, int]]:
        """Return the ``Depot`` columns a new position row may fill."""
        assert self._writer is not None
        expected = self._writer.tab_policies[JournalTabRole.DEPOT].expected_headers
        headers, col_map = _grid_header_map(depot_grid, expected, "Depot")
        known = {_normal_header(header) for header in expected}
        return (
            {norm: text for norm, text in headers.items() if norm in known},
            {norm: col for norm, col in col_map.items() if norm in known},
        )

    def _store_preview(
        self,
        *,
        entries: Sequence[_PlannedRowEntry],
        row_changes: tuple[RowChange, ...],
        journal_fingerprint: str,
        now: datetime,
        tool: str = COMMIT_TOOL_NAME,
        is_batch: bool = False,
        is_correction: bool = False,
        is_undo: bool = False,
        undo_of: str | None = None,
        remove: bool = False,
        skipped: Sequence[dict[str, object]] = (),
        affected_sales: Sequence[dict[str, object]] = (),
        fingerprint_tabs: Sequence[JournalTabRole] = (),
        depot_insert: DepotRowInsert | None = None,
    ) -> tuple[str, datetime]:
        """Bind a new opaque preview token to ``entries`` and ``journal_fingerprint``."""
        token = secrets.token_urlsafe(32)
        key = _hash_token(token)
        expires_at = now + self._ttl
        record = _BookingPreviewRecord(
            change_id=secrets.token_hex(16),
            entries=tuple(entries),
            row_changes=row_changes,
            journal_fingerprint=journal_fingerprint,
            created_at=now,
            expires_at=expires_at,
            tool=tool,
            is_batch=is_batch,
            is_correction=is_correction,
            is_undo=is_undo,
            undo_of=undo_of,
            remove=remove,
            skipped=tuple(copy.deepcopy(dict(item)) for item in skipped),
            affected_sales=tuple(copy.deepcopy(dict(item)) for item in affected_sales),
            fingerprint_tabs=tuple(fingerprint_tabs),
            depot_insert=depot_insert,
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
        name: str | None = None,
        instrument_type: str | None = None,
        category: str | None = None,
        equity_form: str | None = None,
        share_class: str | None = None,
        google_symbol: str | None = None,
        yahoo_symbol: str | None = None,
        yahoo_venue: str | None = None,
        currency: str | None = None,
        accept_warnings: bool = False,
    ) -> dict[str, object]:
        """Validate one trade and return a non-mutating preview plus optional token.

        Writes nothing to Google Sheets and creates no SQLite change log file.
        For a first purchase of an unknown ISIN, ``name``, ``instrument_type``
        (``Aktie`` or ``ETF``) and ``category`` are required; ``geprueft`` stays
        empty. Existing instruments are always reused unchanged. Errors never
        receive a token; warnings receive a token only when ``accept_warnings=True``.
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
        parsed_name = _parse_optional_text(name, "name")
        parsed_inst_type = _parse_optional_text(instrument_type, "instrument_type")
        parsed_category = _parse_optional_text(category, "category")
        parsed_equity_form = _parse_optional_text(equity_form, "equity_form")
        parsed_share_class = _parse_optional_text(share_class, "share_class")
        parsed_google = _parse_optional_text(google_symbol, "google_symbol")
        parsed_yahoo_sym = _parse_optional_text(yahoo_symbol, "yahoo_symbol")
        parsed_yahoo_venue = _parse_optional_text(yahoo_venue, "yahoo_venue")
        parsed_currency = _parse_optional_text(currency, "currency")

        now = self._now()
        today = now.astimezone(_BERLIN).date()
        instruments = self._read_instruments(now)
        known_isins = frozenset(instruments)
        normalized_isin = isin.strip().upper()
        parsed_kind = _parse_kind(kind)
        is_new_purchase = (
            _isin(normalized_isin) is not None
            and normalized_isin not in known_isins
            and parsed_kind in INFLOWS
        )

        all_grids: dict[JournalTabRole, list[list[_GridCell]]] | None = None
        new_instrument = None
        missing_fields: list[str] = []
        extra_errors: list[dict[str, str]] = []
        if is_new_purchase:
            new_instrument, inst_issues, missing_fields = validate_new_instrument_fields(
                isin=normalized_isin,
                name=parsed_name,
                instrument_type=parsed_inst_type,
                category=parsed_category,
                equity_form=parsed_equity_form,
                share_class=parsed_share_class,
                google_symbol=parsed_google,
                yahoo_symbol=parsed_yahoo_sym,
                yahoo_venue=parsed_yahoo_venue,
                currency=parsed_currency,
            )
            extra_errors.extend(_serialize_issue(issue) for issue in inst_issues)
        layout: LayoutPlanner | None = None
        uses_layout = (
            self._writer is not None
            and self._writer.has_layout
            and parsed_kind is not None
            and (normalized_isin in known_isins or new_instrument is not None)
        )
        if uses_layout or new_instrument is not None:
            assert parsed_kind is not None
            all_grids = self._read_plan_grids(
                self._booking_tabs((parsed_kind,), new_position=new_instrument is not None)
            )
            tx_grid = all_grids[JournalTabRole.TRANSACTIONS]
        else:
            tx_grid = self._read_transactions_grid()

        raw_tables = _parse_transactions_grid(tx_grid)
        reserved_ids, max_unknown_rows, has_unknown_depot_insert = _reserved_all_tabs_from_log(
            self._change_log
        )
        next_row = max(_last_non_empty_row(tx_grid), max_unknown_rows.get(JournalTabRole.TRANSACTIONS, 1)) + 1

        effective_known_isins = (
            known_isins | {normalized_isin}
            if is_new_purchase and new_instrument is not None
            else known_isins
        )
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
        targets = None
        if uses_layout:
            assert all_grids is not None and parsed_kind is not None
            layout = LayoutPlanner(self._writer.tab_policies, all_grids, max_unknown_rows)
            identity = new_instrument or instruments[normalized_isin]
            targets, layout_issues = layout.targets(
                isin=normalized_isin,
                kind=parsed_kind,
                name=identity.name,
                google_symbol=identity.google_symbol,
                in_new_position=new_instrument is not None,
            )
            extra_errors.extend(_serialize_issue(issue) for issue in layout_issues)
        plan = plan_booking(
            trade,
            existing_transactions=raw_tables.transactions,
            known_isins=effective_known_isins,
            today=today,
            next_transaction_row=next_row,
            reserved_txn_ids=reserved_ids,
            **_target_arguments(targets),
        )

        errors = list(extra_errors)
        for issue in plan.errors:
            if is_new_purchase and issue.code == "unknown_isin":
                continue
            errors.append(_serialize_issue(issue))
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

        new_pos_plan = None
        if is_new_purchase and new_instrument is not None and not errors and all_grids is not None:
            inst_grid = all_grids[JournalTabRole.INSTRUMENTS]
            price_grid = all_grids[JournalTabRole.MANUAL_PRICES]
            depot_grid = all_grids[JournalTabRole.DEPOT]
            _, inst_col_map = _grid_header_map(inst_grid, INSTRUMENT_COLUMNS, "Instrumente")
            _, price_col_map = _grid_header_map(price_grid, PRICE_COLUMNS, "Kurse_manuell")
            depot_headers, depot_col_map = self._depot_header_map(depot_grid)
            if _has_partial_instrument_isin(inst_grid, inst_col_map, normalized_isin):
                errors.append(
                    {
                        "code": "partial_existing_instrument",
                        "message": _PARTIAL_INSTRUMENT_MESSAGE.format(isin=normalized_isin),
                    }
                )
            elif has_unknown_depot_insert:
                errors.append(
                    {
                        "code": "unknown_depot_insert",
                        "message": _UNKNOWN_DEPOT_INSERT_MESSAGE,
                    }
                )
            else:
                inst_row = max(
                    _last_non_empty_row(inst_grid),
                    max_unknown_rows.get(JournalTabRole.INSTRUMENTS, 1),
                ) + 1
                price_row = max(
                    _last_non_empty_row(price_grid),
                    max_unknown_rows.get(JournalTabRole.MANUAL_PRICES, 1),
                ) + 1
                amount_cell = plan.planned_cells.get("betrag_eur")
                fee_cell = plan.planned_cells.get("gebuehr_eur")
                assert amount_cell is not None and amount_cell.number is not None
                new_pos_plan, pos_issues = plan_new_position_rows(
                    instrument=new_instrument,
                    trade_day=parsed_day,
                    units=parsed_units,
                    price_eur=parsed_price,
                    resolved_amount_eur=amount_cell.number,
                    fee_eur=fee_cell.number if fee_cell is not None else None,
                    instrument_row=inst_row,
                    price_row=price_row,
                    price_already_exists=_price_exists_for_isin(
                        price_grid, price_col_map, normalized_isin
                    ),
                    depot_rows=depot_grid,
                    depot_headers=depot_headers,
                    depot_header_map=depot_col_map,
                    **self._depot_layout(),
                )
                errors.extend(_serialize_issue(issue) for issue in pos_issues)

        warnings = [_serialize_issue(issue) for issue in plan.warnings]
        if layout is not None:
            warnings.extend(
                _serialize_issue(issue)
                for issue in backdated_warnings(raw_tables.transactions, plan, normalized_isin)
            )
        can_issue_token = not errors and (not warnings or accept_warnings)

        combined_changes = (
            (*plan.row_changes, *new_pos_plan.row_changes)
            if new_pos_plan is not None
            else plan.row_changes
        )
        serialized_changes = (
            []
            if journal_incomplete_error or errors
            else [_serialize_row_change(change) for change in combined_changes]
        )
        if new_pos_plan is not None and not errors:
            di = new_pos_plan.depot_insert
            serialized_changes.append(
                {
                    "tab": JournalTabRole.DEPOT.value,
                    "row": di.insert_row,
                    "mode": "insert_row",
                    "neighbour_row": di.neighbour_row,
                    "after": {
                        col: (val.formula if val.kind is CellKind.FORMULA else _serialize_cell_value(val))
                        for col, val in di.after.items()
                    },
                }
            )

        token: str | None = None
        expires_at: str | None = None
        if can_issue_token:
            assert plan.effect is not None
            fp_grids = (
                all_grids if all_grids is not None else {JournalTabRole.TRANSACTIONS: tx_grid}
            )
            fingerprint = self._fingerprint(fp_grids)
            entry = _PlannedRowEntry(
                txn_id=plan.txn_id,
                isin=normalized_isin,
                trade_day=parsed_day,
                target_row=next_row,
                planned_cells=dict(plan.planned_cells),
                units_before=plan.effect.quantity_before,
            )
            issued_token, issued_expiry = self._store_preview(
                entries=(entry,),
                row_changes=combined_changes,
                journal_fingerprint=fingerprint,
                now=now,
                fingerprint_tabs=tuple(fp_grids),
                depot_insert=new_pos_plan.depot_insert if new_pos_plan is not None else None,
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
            "new_position": bool(new_pos_plan is not None and not errors),
            "instrument_reused": bool(normalized_isin in known_isins),
            "missing_fields": missing_fields,
            "row_changes": serialized_changes,
            "warnings": warnings,
            "errors": errors,
            "token": token,
            "expires_at": expires_at,
            "note": note_text,
        }
        if new_pos_plan is not None and not errors:
            di = new_pos_plan.depot_insert
            payload["new_instrument_row"] = new_pos_plan.instrument_row
            payload["new_price_row"] = new_pos_plan.price_row
            payload["price_skipped_existing"] = new_pos_plan.price_skipped_existing
            payload["depot_insert_row"] = di.insert_row
            payload["depot_neighbour_row"] = di.neighbour_row
            payload["geprueft_remains_empty"] = True
        payload.update(_serialize_effect(None if journal_incomplete_error else plan.effect))
        return payload

    def preview_bookings(
        self,
        rows: Sequence[object],
        *,
        accept_warnings: bool = False,
    ) -> dict[str, object]:
        """Validate up to 50 bookings sequentially and issue one shared preview token.

        Plans rows in ``(date, input_index)`` order so later rows build on earlier
        ones (for example purchase then sale in the same batch). Rows whose
        ``broker_ref`` already matches a journal row are listed as skipped instead
        of planned; identical rows without a ``broker_ref`` remain warnings.
        Writes nothing to Google Sheets and creates no SQLite change log file.
        """
        if not self.enabled:
            return _disabled_preview_payload(self._disabled_reason)
        if type(accept_warnings) is not bool:
            raise ToolError(INVALID_ACCEPT_WARNINGS_MESSAGE)
        if not isinstance(rows, list):
            raise ToolError(BATCH_ROWS_INVALID_MESSAGE)
        if not rows:
            raise ToolError(BATCH_EMPTY_MESSAGE)
        if len(rows) > MAX_BATCH_ROWS:
            raise ToolError(BATCH_TOO_LARGE_MESSAGE)

        parsed_rows: list[_ParsedBatchRow] = []
        errors: list[dict[str, object]] = []
        for idx, raw in enumerate(rows):
            parsed, row_errors = _parse_batch_row(idx, raw)
            if row_errors:
                errors.extend(row_errors)
            elif parsed is not None:
                parsed_rows.append(parsed)

        if not parsed_rows:
            errors.sort(key=lambda item: int(item["row_index"]))
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "requires_warning_confirmation": False,
                "warnings_accepted": False,
                "total_rows": len(rows),
                "planned_count": 0,
                "skipped_count": 0,
                "txn_ids": [],
                "planned_rows": [],
                "skipped": [],
                "row_changes": [],
                "warnings": [],
                "errors": errors,
                "token": None,
                "expires_at": None,
                "note": BATCH_PREVIEW_ERRORS_NOTE,
            }

        now = self._now()
        today = now.astimezone(_BERLIN).date()
        instruments = self._read_instruments(now)
        known_isins = set(instruments)
        ordered_rows = sorted(parsed_rows, key=lambda item: (item.day, item.input_index))
        needs_new_position_check = any(
            _isin(row.isin) is not None
            and row.isin not in known_isins
            and row.parsed_kind in INFLOWS
            and row.name is not None
            and row.instrument_type is not None
            and row.category is not None
            for row in parsed_rows
        )
        assert self._writer is not None
        has_layout = self._writer.has_layout
        booking_tabs = self._booking_tabs(
            [row.parsed_kind for row in ordered_rows], new_position=needs_new_position_check
        )
        all_grids: dict[JournalTabRole, list[list[_GridCell]]] | None = None
        if needs_new_position_check or has_layout:
            all_grids = self._read_plan_grids(booking_tabs)
            tx_grid = all_grids[JournalTabRole.TRANSACTIONS]
        else:
            tx_grid = self._read_transactions_grid()
        raw_tables = _parse_transactions_grid(tx_grid)
        reserved_ids, max_unknown_rows, has_unknown_depot_insert = _reserved_all_tabs_from_log(
            self._change_log
        )
        next_row = (
            max(_last_non_empty_row(tx_grid), max_unknown_rows.get(JournalTabRole.TRANSACTIONS, 1))
            + 1
        )

        cumulative_transactions = list(raw_tables.transactions)
        cumulative_isins = set(known_isins)
        created_new_isin: str | None = None
        new_instrument: NewInstrumentInput | None = None
        batch_depot_insert: DepotRowInsert | None = None
        existing_by_ref: dict[str, list[Transaction]] = {}
        for txn in raw_tables.transactions:
            if txn.broker_ref is not None:
                existing_by_ref.setdefault(txn.broker_ref, []).append(txn)

        layout = (
            LayoutPlanner(self._writer.tab_policies, all_grids, max_unknown_rows)
            if has_layout and all_grids is not None
            else None
        )
        skipped: list[dict[str, object]] = []
        planned_rows: list[dict[str, object]] = []
        planned_entries: list[_PlannedRowEntry] = []
        all_row_changes: list[RowChange] = []
        warnings: list[dict[str, object]] = []

        for row in ordered_rows:
            if row.broker_ref is not None and row.broker_ref in existing_by_ref:
                existing_matches = existing_by_ref[row.broker_ref]
                matched = next(
                    (txn for txn in existing_matches if _matches_existing_transaction(row, txn)),
                    None,
                )
                if matched is not None:
                    skipped.append(
                        {
                            "row_index": row.input_index,
                            "row_number": row.input_index + 1,
                            "existing_txn_id": matched.txn_id,
                            "broker_ref": row.broker_ref,
                            "isin": row.isin,
                            "date": row.day.isoformat(),
                            "kind": row.parsed_kind.value,
                            "units": _format_decimal(row.units),
                            "reason": (
                                f"Zeile {row.input_index + 1} übersprungen: "
                                f"broker_ref '{row.broker_ref}' ist bereits als "
                                f"Transaktion {matched.txn_id} im Journal vorhanden."
                            ),
                        }
                    )
                    continue

            row_is_new_purchase = (
                _isin(row.isin) is not None
                and row.isin not in cumulative_isins
                and row.parsed_kind in INFLOWS
            )
            row_new_instrument = None
            row_extra_errors: list[dict[str, str]] = []
            if row_is_new_purchase:
                if created_new_isin is not None and created_new_isin != row.isin:
                    errors.append(
                        _serialize_batch_issue(
                            row.input_index,
                            "multiple_new_positions",
                            _ONE_NEW_POSITION_PER_BATCH_MESSAGE,
                        )
                    )
                    continue
                row_new_instrument, inst_issues, _ = validate_new_instrument_fields(
                    isin=row.isin,
                    name=row.name,
                    instrument_type=row.instrument_type,
                    category=row.category,
                    equity_form=row.equity_form,
                    share_class=row.share_class,
                    google_symbol=row.google_symbol,
                    yahoo_symbol=row.yahoo_symbol,
                    yahoo_venue=row.yahoo_venue,
                    currency=row.currency,
                )
                row_extra_errors.extend(_serialize_issue(issue) for issue in inst_issues)
                if row_new_instrument is not None:
                    new_instrument = row_new_instrument

            targets = None
            if layout is not None and (row.isin in cumulative_isins or row_new_instrument):
                in_new_position = row_new_instrument is not None or row.isin == created_new_isin
                if planned_entries and in_new_position != (created_new_isin is not None):
                    row_extra_errors.append(
                        {
                            "code": "mixed_new_position",
                            "message": _MIXED_NEW_POSITION_MESSAGE,
                        }
                    )
                else:
                    identity = (
                        instruments[row.isin] if row.isin in instruments else new_instrument
                    )
                    targets, layout_issues = layout.targets(
                        isin=row.isin,
                        kind=row.parsed_kind,
                        name=identity.name,
                        google_symbol=identity.google_symbol,
                        in_new_position=in_new_position,
                    )
                    row_extra_errors.extend(_serialize_issue(issue) for issue in layout_issues)

            row_known_isins = (
                cumulative_isins | {row.isin}
                if row_is_new_purchase and row_new_instrument is not None
                else cumulative_isins
            )
            trade = BookingInput(
                isin=row.isin,
                day=row.day,
                kind=row.kind,
                units=row.units,
                price_eur=row.price_eur,
                amount_eur=row.amount_eur,
                fee_eur=row.fee_eur,
                tax_eur=row.tax_eur,
                broker_ref=row.broker_ref,
                note=row.note,
                fifo_cost_eur=row.fifo_cost_eur,
            )
            plan = plan_booking(
                trade,
                existing_transactions=cumulative_transactions,
                known_isins=row_known_isins,
                today=today,
                next_transaction_row=next_row,
                reserved_txn_ids=reserved_ids,
                **_target_arguments(targets),
            )

            row_errors = list(row_extra_errors)
            for issue in plan.errors:
                if row_is_new_purchase and issue.code == "unknown_isin":
                    continue
                row_errors.append(_serialize_issue(issue))
            if row.isin in raw_tables.incomplete and not any(
                item["code"] == "existing_journal_invalid" for item in row_errors
            ):
                row_errors.append(
                    {
                        "code": "existing_journal_invalid",
                        "message": (
                            f"Bestehendes Journal enthält ungültige Zeile für ISIN '{row.isin}'; "
                            "Buchung kann nicht sicher geprüft werden."
                        ),
                    }
                )

            row_new_pos_plan = None
            if (
                row_is_new_purchase
                and row_new_instrument is not None
                and not row_errors
                and all_grids is not None
            ):
                inst_grid = all_grids[JournalTabRole.INSTRUMENTS]
                price_grid = all_grids[JournalTabRole.MANUAL_PRICES]
                depot_grid = all_grids[JournalTabRole.DEPOT]
                _, inst_col_map = _grid_header_map(inst_grid, INSTRUMENT_COLUMNS, "Instrumente")
                _, price_col_map = _grid_header_map(price_grid, PRICE_COLUMNS, "Kurse_manuell")
                depot_headers, depot_col_map = self._depot_header_map(depot_grid)
                if _has_partial_instrument_isin(inst_grid, inst_col_map, row.isin):
                    row_errors.append(
                        {
                            "code": "partial_existing_instrument",
                            "message": _PARTIAL_INSTRUMENT_MESSAGE.format(isin=row.isin),
                        }
                    )
                elif has_unknown_depot_insert:
                    row_errors.append(
                        {
                            "code": "unknown_depot_insert",
                            "message": _UNKNOWN_DEPOT_INSERT_MESSAGE,
                        }
                    )
                else:
                    inst_row = (
                        max(
                            _last_non_empty_row(inst_grid),
                            max_unknown_rows.get(JournalTabRole.INSTRUMENTS, 1),
                        )
                        + 1
                    )
                    price_row = (
                        max(
                            _last_non_empty_row(price_grid),
                            max_unknown_rows.get(JournalTabRole.MANUAL_PRICES, 1),
                        )
                        + 1
                    )
                    amount_cell = plan.planned_cells.get("betrag_eur")
                    fee_cell = plan.planned_cells.get("gebuehr_eur")
                    assert amount_cell is not None and amount_cell.number is not None
                    row_new_pos_plan, pos_issues = plan_new_position_rows(
                        instrument=row_new_instrument,
                        trade_day=row.day,
                        units=row.units,
                        price_eur=row.price_eur,
                        resolved_amount_eur=amount_cell.number,
                        fee_eur=fee_cell.number if fee_cell is not None else None,
                        instrument_row=inst_row,
                        price_row=price_row,
                        price_already_exists=_price_exists_for_isin(
                            price_grid, price_col_map, row.isin
                        ),
                        depot_rows=depot_grid,
                        depot_headers=depot_headers,
                        depot_header_map=depot_col_map,
                        **self._depot_layout(),
                    )
                    row_errors.extend(_serialize_issue(issue) for issue in pos_issues)

            for err in row_errors:
                errors.append(
                    _serialize_batch_issue(row.input_index, err["code"], err["message"])
                )

            row_key = (row.day, row.isin, row.parsed_kind, row.units)
            plan_warnings = list(plan.warnings)
            if layout is not None:
                plan_warnings.extend(backdated_warnings(cumulative_transactions, plan, row.isin))
            for warn in plan_warnings:
                if warn.code == "possible_duplicate" and _is_distinct_ref_duplicate_warning(
                    row.broker_ref, row_key, cumulative_transactions
                ):
                    continue
                warnings.append(
                    _serialize_batch_issue(row.input_index, warn.code, warn.message)
                )

            if row_errors:
                continue

            assert plan.effect is not None
            planned_entries.append(
                _PlannedRowEntry(
                    txn_id=plan.txn_id,
                    isin=row.isin,
                    trade_day=row.day,
                    target_row=next_row,
                    planned_cells=dict(plan.planned_cells),
                    units_before=plan.effect.quantity_before,
                )
            )
            if layout is None:
                all_row_changes.extend(plan.row_changes)
            else:
                # Several trades of one position share one ``Investiert`` cell, added below.
                layout.accept(plan, row.isin, row.parsed_kind)
                all_row_changes.extend(
                    change for change in plan.row_changes if change.tab is not JournalTabRole.DEPOT
                )
            if row_new_pos_plan is not None:
                all_row_changes.extend(row_new_pos_plan.row_changes)
                batch_depot_insert = row_new_pos_plan.depot_insert
                created_new_isin = row.isin
                cumulative_isins.add(row.isin)
            elif (
                batch_depot_insert is not None
                and row.isin == created_new_isin
                and plan.effect.invested_after_eur is not None
            ):
                updated_after = dict(batch_depot_insert.after)
                for col_name, col_val in list(updated_after.items()):
                    if (
                        _normal_header(col_name) in DEPOT_ALLOWED_INVESTED_COLUMNS
                        and col_val.kind is not CellKind.FORMULA
                    ):
                        updated_after[col_name] = JournalCellValue.from_number(
                            plan.effect.invested_after_eur
                        )
                batch_depot_insert = replace(
                    batch_depot_insert, after=MappingProxyType(updated_after)
                )
            row_summary: dict[str, object] = {
                "row_index": row.input_index,
                "row_number": row.input_index + 1,
                "txn_id": plan.txn_id,
                "target_row": next_row,
                "new_row": _serialize_new_row(plan),
                "new_position": row_new_pos_plan is not None,
            }
            row_summary.update(_serialize_effect(plan.effect))
            planned_rows.append(row_summary)

            cumulative_transactions.append(_planned_transaction(plan, row, next_row))
            reserved_ids.add(plan.txn_id)
            next_row += 1

        if layout is not None:
            all_row_changes.extend(layout.depot_changes())

        errors.sort(key=lambda item: int(item["row_index"]))
        warnings.sort(key=lambda item: int(item["row_index"]))
        skipped.sort(key=lambda item: int(item["row_index"]))

        has_errors = bool(errors)
        has_planned = bool(planned_entries)
        can_issue_token = (not has_errors) and has_planned and (not warnings or accept_warnings)

        serialized_row_changes = (
            []
            if has_errors
            else [_serialize_row_change(change) for change in all_row_changes]
        )
        if batch_depot_insert is not None and not has_errors:
            serialized_row_changes.append(
                {
                    "tab": JournalTabRole.DEPOT.value,
                    "row": batch_depot_insert.insert_row,
                    "mode": "insert_row",
                    "neighbour_row": batch_depot_insert.neighbour_row,
                    "after": {
                        col: (
                            val.formula
                            if val.kind is CellKind.FORMULA
                            else _serialize_cell_value(val)
                        )
                        for col, val in batch_depot_insert.after.items()
                    },
                }
            )

        token: str | None = None
        expires_at: str | None = None
        if can_issue_token:
            fp_grids = (
                all_grids
                if all_grids is not None and (batch_depot_insert is not None or has_layout)
                else {JournalTabRole.TRANSACTIONS: tx_grid}
            )
            fingerprint = self._fingerprint(fp_grids)
            issued_token, issued_expiry = self._store_preview(
                entries=planned_entries,
                row_changes=tuple(all_row_changes),
                journal_fingerprint=fingerprint,
                now=now,
                is_batch=True,
                skipped=skipped,
                fingerprint_tabs=tuple(fp_grids),
                depot_insert=batch_depot_insert,
            )
            token = issued_token
            expires_at = issued_expiry.isoformat()
            note_text = BATCH_PREVIEW_READY_NOTE
        elif has_errors:
            note_text = BATCH_PREVIEW_ERRORS_NOTE
        elif not has_planned:
            note_text = BATCH_ALL_SKIPPED_NOTE
        else:
            note_text = BATCH_PREVIEW_WARNINGS_NOTE

        return {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": can_issue_token,
            "requires_warning_confirmation": bool(
                not has_errors and has_planned and warnings and not accept_warnings
            ),
            "warnings_accepted": bool(
                not has_errors and has_planned and warnings and accept_warnings
            ),
            "total_rows": len(rows),
            "planned_count": 0 if has_errors else len(planned_rows),
            "skipped_count": len(skipped),
            "txn_ids": [] if has_errors else [entry.txn_id for entry in planned_entries],
            "planned_rows": [] if has_errors else planned_rows,
            "skipped": skipped,
            "row_changes": serialized_row_changes,
            "warnings": warnings,
            "errors": errors,
            "token": token,
            "expires_at": expires_at,
            "note": note_text,
        }

    def _build_batch_readback_result(
        self,
        record: _BookingPreviewRecord,
        status: JournalWriteStatus,
        written_ranges: tuple[str, ...],
        message: str,
    ) -> dict[str, object]:
        """Read back ``Transaktionen`` once after a batch commit and verify every row."""
        assert self._writer is not None
        grids, read_err = self._writer.read_tabs((JournalTabRole.TRANSACTIONS,))
        if read_err is not None or grids is None:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_ids": [entry.txn_id for entry in record.entries],
                "target_rows": [entry.target_row for entry in record.entries],
                "written_ranges": list(written_ranges),
                "skipped": copy.deepcopy(list(record.skipped)),
                "readback_verified": False,
                "bookings": [
                    {
                        "txn_id": entry.txn_id,
                        "isin": entry.isin,
                        "target_row": entry.target_row,
                        "units_before": _format_decimal(entry.units_before),
                        "units_after": None,
                        "readback_verified": False,
                    }
                    for entry in record.entries
                ],
                "message": READBACK_FAILED_MESSAGE,
            }

        tx_grid = grids[JournalTabRole.TRANSACTIONS]
        try:
            readback_tables = _parse_transactions_grid(tx_grid)
        except ToolError:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_ids": [entry.txn_id for entry in record.entries],
                "target_rows": [entry.target_row for entry in record.entries],
                "written_ranges": list(written_ranges),
                "skipped": copy.deepcopy(list(record.skipped)),
                "readback_verified": False,
                "bookings": [
                    {
                        "txn_id": entry.txn_id,
                        "isin": entry.isin,
                        "target_row": entry.target_row,
                        "units_before": _format_decimal(entry.units_before),
                        "units_after": None,
                        "readback_verified": False,
                    }
                    for entry in record.entries
                ],
                "message": READBACK_MISMATCH_MESSAGE,
            }

        bookings: list[dict[str, object]] = []
        all_verified = True
        for entry in record.entries:
            cells_ok = _verify_row_cells(tx_grid, entry.target_row, entry.planned_cells)
            found_row = any(
                txn.txn_id == entry.txn_id
                and txn.isin == entry.isin
                and txn.source_row == entry.target_row
                for txn in readback_tables.transactions
            )
            units_before_readback = _units_at(
                readback_tables.transactions,
                entry.isin,
                entry.trade_day,
                entry.txn_id,
                inclusive=False,
            )
            units_after_readback = _units_at(
                readback_tables.transactions,
                entry.isin,
                entry.trade_day,
                entry.txn_id,
                inclusive=True,
            )
            verified = (
                cells_ok
                and found_row
                and entry.isin not in readback_tables.incomplete
                and units_before_readback == entry.units_before
                and units_after_readback is not None
            )
            if not verified:
                all_verified = False
            bookings.append(
                {
                    "txn_id": entry.txn_id,
                    "isin": entry.isin,
                    "target_row": entry.target_row,
                    "units_before": _format_decimal(
                        units_before_readback
                        if units_before_readback is not None
                        else entry.units_before
                    ),
                    "units_after": (
                        None
                        if units_after_readback is None
                        else _format_decimal(units_after_readback)
                    ),
                    "readback_verified": verified,
                }
            )
        return {
            "available": True,
            "enabled": True,
            "written": True,
            "status": status.value,
            "change_id": record.change_id,
            "txn_ids": [entry.txn_id for entry in record.entries],
            "target_rows": [entry.target_row for entry in record.entries],
            "written_ranges": list(written_ranges),
            "skipped": copy.deepcopy(list(record.skipped)),
            "readback_verified": all_verified,
            "bookings": bookings,
            "message": message if all_verified else READBACK_MISMATCH_MESSAGE,
        }

    def preview_correction(
        self,
        *,
        txn_id: str,
        changes: dict[str, object] | None = None,
        remove: bool = False,
        accept_warnings: bool = False,
        reason: str | None = None,
    ) -> dict[str, object]:
        """Preview correcting or removing one existing booking without writing.

        Keeps ``txn_id`` unchanged on edits, leaves an empty row on removal (with
        its ``txn_id`` retired via the change log), recalculates configured side
        tabs and lists every later sale whose FIFO result changes.
        """
        if not self.enabled:
            return _disabled_preview_payload(self._disabled_reason)
        if reason is not None:
            raise ToolError("Ein eigener Korrekturgrund ist nur für die Journaldatenbank verfügbar.")
        if type(accept_warnings) is not bool:
            raise ToolError(INVALID_ACCEPT_WARNINGS_MESSAGE)
        if type(remove) is not bool:
            raise ToolError(INVALID_REMOVE_MESSAGE)
        if type(txn_id) is not str or not txn_id.strip():
            raise ToolError("txn_id fehlt oder ist ungültig.")
        if remove and changes is not None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "requires_warning_confirmation": False,
                "warnings_accepted": False,
                "txn_id": txn_id.strip(),
                "remove": True,
                "target_row": None,
                "before_row": None,
                "after_row": None,
                "row_changes": [],
                "affected_sales": [],
                "side_tab_notes": [],
                "warnings": [],
                "errors": [
                    {
                        "code": "conflicting_args",
                        "message": "Bei remove=true dürfen keine changes übergeben werden.",
                    }
                ],
                "token": None,
                "expires_at": None,
                "note": CORRECTION_PREVIEW_ERRORS_NOTE,
            }
        parsed_changes = None if remove else _parse_correction_changes(changes)

        assert self._writer is not None
        now = self._now()
        today = now.astimezone(_BERLIN).date()
        instruments_by_isin = self._read_instruments(now)
        tab_policies = self._writer.tab_policies
        roles = [JournalTabRole.TRANSACTIONS]
        for side_role in _CORRECTION_SIDE_TABS:
            if side_role in tab_policies:
                roles.append(side_role)
        grids = self._read_plan_grids(tuple(roles))

        plan = plan_correction(
            txn_id=txn_id,
            changes=parsed_changes,
            remove=remove,
            grids=grids,
            tab_policies=tab_policies,
            instruments_by_isin=instruments_by_isin,
            known_isins=frozenset(instruments_by_isin),
            today=today,
        )
        errors = [_serialize_issue(issue) for issue in plan.errors]
        warnings = [_serialize_issue(issue) for issue in plan.warnings]
        affected_sales = [_serialize_affected_sale(sale) for sale in plan.affected_sales]
        side_tab_notes = [_serialize_side_tab_note(note) for note in plan.side_tab_notes]
        can_issue_token = not errors and (not warnings or accept_warnings)

        token: str | None = None
        expires_at: str | None = None
        if can_issue_token:
            assert plan.isin is not None and plan.target_row is not None
            assert plan.units_before is not None
            fingerprint = self._fingerprint(grids)
            entry = _PlannedRowEntry(
                txn_id=plan.txn_id,
                isin=plan.new_isin or plan.isin,
                trade_day=today,
                target_row=plan.target_row,
                planned_cells=dict(plan.after_row),
                units_before=plan.units_before,
            )
            issued_token, issued_expiry = self._store_preview(
                entries=(entry,),
                row_changes=plan.row_changes,
                journal_fingerprint=fingerprint,
                now=now,
                tool=COMMIT_CORRECTION_TOOL_NAME,
                is_correction=True,
                remove=remove,
                affected_sales=affected_sales,
                fingerprint_tabs=tuple(roles),
            )
            token = issued_token
            expires_at = issued_expiry.isoformat()
            note_text = CORRECTION_PREVIEW_READY_NOTE
        elif errors:
            note_text = CORRECTION_PREVIEW_ERRORS_NOTE
        else:
            note_text = CORRECTION_PREVIEW_WARNINGS_NOTE

        return {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": can_issue_token,
            "requires_warning_confirmation": bool(not errors and warnings and not accept_warnings),
            "warnings_accepted": bool(not errors and warnings and accept_warnings),
            "txn_id": plan.txn_id,
            "isin": plan.isin,
            "new_isin": plan.new_isin,
            "remove": remove,
            "target_row": plan.target_row,
            "before_row": _serialize_tx_row(plan.before_row),
            "after_row": _serialize_tx_row(plan.after_row),
            "tx_units_before": _serialize_decimal_opt(plan.tx_units_before),
            "tx_units_after": _serialize_decimal_opt(plan.tx_units_after),
            "units_before": _serialize_decimal_opt(plan.units_before),
            "units_after": _serialize_decimal_opt(plan.units_after),
            "tx_amount_before_eur": _serialize_decimal_opt(
                plan.tx_amount_before_eur, min_decimals=2
            ),
            "tx_amount_after_eur": _serialize_decimal_opt(
                plan.tx_amount_after_eur, min_decimals=2
            ),
            "cost_before_eur": _serialize_decimal_opt(plan.cost_before_eur, min_decimals=2),
            "cost_after_eur": _serialize_decimal_opt(plan.cost_after_eur, min_decimals=2),
            "affected_sales": [] if errors else affected_sales,
            "row_changes": (
                [] if errors else [_serialize_row_change(change) for change in plan.row_changes]
            ),
            "side_tab_notes": side_tab_notes,
            "warnings": warnings,
            "errors": errors,
            "token": token,
            "expires_at": expires_at,
            "note": note_text,
        }

    def list_changes(self, *, limit: int = DEFAULT_LIST_CHANGES_LIMIT) -> dict[str, object]:
        """List persisted journal change-log records newest first without creating the DB."""
        if not self.enabled:
            return {
                "available": False,
                "enabled": False,
                "total_returned": 0,
                "changes": [],
                "reason": self._disabled_reason,
            }
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_CHANGES_LIMIT:
            raise ToolError(INVALID_LIMIT_MESSAGE)
        if self._change_log is None or not self._change_log.db_path.exists():
            return {
                "available": True,
                "enabled": True,
                "total_returned": 0,
                "changes": [],
            }
        try:
            records = self._change_log.list_changes(limit=limit)
        except JournalChangeLogError:
            raise ToolError(CHANGE_LOG_READ_ERROR_MESSAGE) from None
        serialized = [_serialize_change_record(record) for record in records]
        return {
            "available": True,
            "enabled": True,
            "total_returned": len(serialized),
            "changes": serialized,
        }

    def preview_undo(self, change_id: str) -> dict[str, object]:
        """Preview restoring the exact logged ``cells_before`` of a written change.

        Refuses without a token if the change is missing, not ``geschrieben``,
        contains formulas, or if any logged cell changed in the Sheet since.
        """
        if not self.enabled:
            return _disabled_preview_payload(self._disabled_reason)
        if type(change_id) is not str or not _HEX32_RE.fullmatch(change_id):
            raise ToolError(INVALID_CHANGE_ID_MESSAGE)

        def _error_payload(code: str, message: str) -> dict[str, object]:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "undo_of": change_id,
                "original_tool": None,
                "row_changes": [],
                "cells_to_restore": [],
                "affected_sales": [],
                "warnings": [],
                "errors": [{"code": code, "message": message}],
                "token": None,
                "expires_at": None,
                "note": UNDO_PREVIEW_ERRORS_NOTE,
            }

        if self._change_log is None or not self._change_log.db_path.exists():
            return _error_payload("change_not_found", CHANGE_NOT_FOUND_MESSAGE)
        try:
            record = self._change_log.get(change_id)
        except JournalChangeLogError:
            raise ToolError(CHANGE_LOG_READ_ERROR_MESSAGE) from None
        if record is None:
            return _error_payload("change_not_found", CHANGE_NOT_FOUND_MESSAGE)
        if record.state is JournalChangeState.PLANNED:
            return _error_payload("change_not_written", CHANGE_NOT_WRITTEN_MESSAGE)
        if record.state is JournalChangeState.UNKNOWN:
            return _error_payload("change_state_unknown", CHANGE_STATE_UNKNOWN_MESSAGE)
        if len(record.cells_before) != len(record.cells_after) or not record.cells_after:
            return _error_payload("corrupt_record", UNDO_CORRUPT_RECORD_MESSAGE)
        assert self._writer is not None
        tab_policies = self._writer.tab_policies
        formula_columns = {
            role: policy.normalized_formula_columns() for role, policy in tab_policies.items()
        }
        if any(
            cell.value.kind is CellKind.FORMULA
            and _normal_header(cell.column) not in formula_columns.get(cell.tab, ())
            for cell in (*record.cells_before, *record.cells_after)
        ):
            return _error_payload("undo_formula_unsupported", UNDO_FORMULA_UNSUPPORTED_MESSAGE)

        pairs: list[tuple[object, object]] = []
        roles_ordered: list[JournalTabRole] = []
        for before_cell, after_cell in zip(record.cells_before, record.cells_after):
            if (
                before_cell.tab is not after_cell.tab
                or before_cell.row != after_cell.row
                or before_cell.col_index != after_cell.col_index
                or before_cell.column != after_cell.column
            ):
                return _error_payload("corrupt_record", UNDO_CORRUPT_RECORD_MESSAGE)
            if after_cell.tab not in tab_policies:
                return _error_payload(
                    "tab_not_configured",
                    f"Tabellenblatt '{after_cell.tab.value}' ist nicht konfiguriert.",
                )
            policy = tab_policies[after_cell.tab]
            norm_col = _normal_header(after_cell.column)
            if (
                after_cell.tab is JournalTabRole.DEPOT and norm_col in DEPOT_FORBIDDEN_COLUMNS
            ) or norm_col not in (
                policy.normalized_writable_columns() | formula_columns[after_cell.tab]
            ):
                return _error_payload(
                    "forbidden_column",
                    f"Spalte '{after_cell.column}' in '{after_cell.tab.value}' ist gesperrt.",
                )
            if after_cell.tab not in roles_ordered:
                roles_ordered.append(after_cell.tab)
            if not before_cell.value.same_value(after_cell.value):
                pairs.append((before_cell, after_cell))

        if not pairs:
            return _error_payload("no_undo_changes", UNDO_NO_CHANGES_MESSAGE)

        live_grids = self._read_plan_grids(tuple(roles_ordered))
        col_maps: dict[JournalTabRole, dict[str, int]] = {}
        for role in roles_ordered:
            col_map, hdr_err = _validate_tab_headers(live_grids[role], tab_policies[role])
            if hdr_err is not None or col_map is None:
                return _error_payload(
                    hdr_err or "changed_headers",
                    _WRITER_MESSAGES[hdr_err or "changed_headers"],
                )
            col_maps[role] = col_map

        grouped_before: dict[tuple[JournalTabRole, int], dict[str, JournalCellValue]] = {}
        grouped_after: dict[tuple[JournalTabRole, int], dict[str, JournalCellValue]] = {}
        cells_to_restore: list[dict[str, object]] = []
        for before_cell, after_cell in pairs:
            if col_maps[after_cell.tab].get(_normal_header(after_cell.column)) != after_cell.col_index:
                return _error_payload("changed_headers", _WRITER_MESSAGES["changed_headers"])
            live = _cell_at(live_grids[after_cell.tab], after_cell.row - 1, after_cell.col_index)
            is_copied_formula = (
                after_cell.value.kind is CellKind.FORMULA and after_cell.value.matches_cell(live)
            )
            if live.formula is not None and not is_copied_formula:
                return _error_payload(
                    "formula_in_target",
                    f"Zelle {after_cell.range_a1} ({after_cell.column}) enthält eine Formel; "
                    "Rücknahme abgelehnt.",
                )
            if live.is_error and not is_copied_formula:
                return _error_payload(
                    "cell_error_in_target",
                    f"Zelle {after_cell.range_a1} ({after_cell.column}) enthält einen "
                    "Sheet-Fehler; Rücknahme abgelehnt.",
                )
            if not after_cell.value.matches_cell(live):
                return _error_payload(
                    "cell_changed_since",
                    f"Zelle {after_cell.range_a1} ({after_cell.column}) wurde seit Änderung "
                    f"{change_id} verändert; Rücknahme abgelehnt. Bitte manuell prüfen.",
                )
            key = (after_cell.tab, after_cell.row)
            grouped_before.setdefault(key, {})[after_cell.column] = after_cell.value
            grouped_after.setdefault(key, {})[after_cell.column] = before_cell.value
            cells_to_restore.append(
                {
                    "tab": after_cell.tab.value,
                    "row": after_cell.row,
                    "column": after_cell.column,
                    "range_a1": after_cell.range_a1,
                    "current": _serialize_cell_value(after_cell.value),
                    "restored": _serialize_cell_value(before_cell.value),
                }
            )

        undo_changes = tuple(
            RowChange(
                tab=tab,
                row=row,
                mode=RowWriteMode.UPDATE_EXISTING,
                before=MappingProxyType(grouped_before[(tab, row)]),
                after=MappingProxyType(grouped_after[(tab, row)]),
            )
            for tab, row in sorted(grouped_before, key=lambda item: (item[0].value, item[1]))
        )

        affected_sales: list[dict[str, object]] = []
        if JournalTabRole.TRANSACTIONS in live_grids:
            tx_grid = live_grids[JournalTabRole.TRANSACTIONS]
            header_map = _header_col_map(tx_grid)
            before_raw = _grid_to_raw_rows(tx_grid)
            after_raw = [list(row) for row in before_raw]
            touched_rows: set[int] = set()
            for before_cell, after_cell in pairs:
                if after_cell.tab is not JournalTabRole.TRANSACTIONS:
                    continue
                row_offset = after_cell.row - 1
                while len(after_raw) <= row_offset:
                    after_raw.append([None] * len(header_map))
                col_idx = header_map.get(_normal_header(after_cell.column))
                if col_idx is not None:
                    while len(after_raw[row_offset]) <= col_idx:
                        after_raw[row_offset].append(None)
                    after_raw[row_offset][col_idx] = before_cell.value.to_sheets_value()
                touched_rows.add(after_cell.row)
            before_tables = parse_tables([INSTRUMENT_COLUMNS], before_raw, [PRICE_COLUMNS])
            after_tables = parse_tables([INSTRUMENT_COLUMNS], after_raw, [PRICE_COLUMNS])
            before_ledger = build_ledger(before_tables.transactions)
            after_ledger = build_ledger(after_tables.transactions)
            affected_isins = {
                txn.isin
                for txn in (*before_tables.transactions, *after_tables.transactions)
                if txn.source_row in touched_rows
            }
            new_invalid = (after_ledger.invalid - before_ledger.invalid) & affected_isins
            if new_invalid:
                oversell = later_oversell_issue(
                    after_tables.transactions,
                    after_ledger,
                    new_invalid,
                    action_label="Rücknahme",
                )
                if oversell is not None:
                    return _error_payload(oversell.code, oversell.message)
                return _error_payload(
                    "journal_validation_failed",
                    "Die Rücknahme würde zu einem inkonsistenten Journal führen.",
                )
            affected_sales = [
                _serialize_affected_sale(sale)
                for sale in compute_affected_sales(
                    before_transactions=before_tables.transactions,
                    after_transactions=after_tables.transactions,
                    before_ledger=before_ledger,
                    after_ledger=after_ledger,
                    affected_isins=affected_isins,
                )
            ]

        now = self._now()
        fingerprint = self._fingerprint(live_grids)
        token, expires_at = self._store_preview(
            entries=(),
            row_changes=undo_changes,
            journal_fingerprint=fingerprint,
            now=now,
            tool=COMMIT_UNDO_TOOL_NAME,
            is_undo=True,
            undo_of=change_id,
            affected_sales=affected_sales,
            fingerprint_tabs=tuple(roles_ordered),
        )
        return {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": True,
            "undo_of": change_id,
            "original_tool": record.tool,
            "row_changes": [_serialize_row_change(change) for change in undo_changes],
            "cells_to_restore": cells_to_restore,
            "affected_sales": affected_sales,
            "warnings": [],
            "errors": [],
            "token": token,
            "expires_at": expires_at.isoformat(),
            "note": UNDO_PREVIEW_READY_NOTE,
        }

    def _build_multi_tab_readback_result(
        self,
        record: _BookingPreviewRecord,
        status: JournalWriteStatus,
        written_ranges: tuple[str, ...],
        message: str,
    ) -> dict[str, object]:
        """Read back all touched tabs once after a correction or undo commit."""
        assert self._writer is not None
        roles = tuple(dict.fromkeys(change.tab for change in record.row_changes))
        grids, read_err = self._writer.read_tabs(roles)
        base: dict[str, object] = {
            "available": True,
            "enabled": True,
            "written": True,
            "status": status.value,
            "tool": record.tool,
            "change_id": record.change_id,
            "written_ranges": list(written_ranges),
            "affected_sales": copy.deepcopy(list(record.affected_sales)),
        }
        if record.is_correction and record.entries:
            entry = record.entries[0]
            base["txn_id"] = entry.txn_id
            base["isin"] = entry.isin
            base["target_row"] = entry.target_row
            base["remove"] = record.remove
        if record.is_undo:
            base["undo_of"] = record.undo_of
        if read_err is not None or grids is None:
            base["readback_verified"] = False
            base["message"] = READBACK_FAILED_MESSAGE
            return base

        try:
            all_ok = all(
                _verify_row_cells(grids[change.tab], change.row, change.after)
                for change in record.row_changes
            )
            if record.is_correction and record.entries and JournalTabRole.TRANSACTIONS in grids:
                tx_grid = grids[JournalTabRole.TRANSACTIONS]
                readback_tables = _parse_transactions_grid(tx_grid)
                entry = record.entries[0]
                if record.remove:
                    row_present = any(
                        txn.txn_id == entry.txn_id for txn in readback_tables.transactions
                    )
                    row_blank = all(
                        is_blank_cell(_cell_at(tx_grid, entry.target_row - 1, col_idx))
                        for col_idx in range(len(TRANSACTION_COLUMNS))
                    )
                    if row_present or not row_blank:
                        all_ok = False
                else:
                    found = any(
                        txn.txn_id == entry.txn_id and txn.source_row == entry.target_row
                        for txn in readback_tables.transactions
                    )
                    if not found or entry.isin in readback_tables.incomplete:
                        all_ok = False
        except ToolError:
            all_ok = False

        base["readback_verified"] = all_ok
        base["message"] = message if all_ok else READBACK_MISMATCH_MESSAGE
        return base

    def _build_readback_result(
        self,
        record: _BookingPreviewRecord,
        status: JournalWriteStatus,
        written_ranges: tuple[str, ...],
        message: str,
    ) -> dict[str, object]:
        """Read back ``Transaktionen`` after commit to verify ``txn_id`` and units."""
        if record.is_correction or record.is_undo:
            return self._build_multi_tab_readback_result(record, status, written_ranges, message)
        if record.is_batch:
            return self._build_batch_readback_result(record, status, written_ranges, message)
        assert self._writer is not None
        entry = record.entries[0]
        grids, read_err = self._writer.read_tabs((JournalTabRole.TRANSACTIONS,))
        if read_err is not None or grids is None:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_id": entry.txn_id,
                "isin": entry.isin,
                "target_row": entry.target_row,
                "written_ranges": list(written_ranges),
                "units_before": _format_decimal(entry.units_before),
                "units_after": None,
                "readback_verified": False,
                "message": READBACK_FAILED_MESSAGE,
            }

        tx_grid = grids[JournalTabRole.TRANSACTIONS]
        try:
            cells_ok = _verify_row_cells(tx_grid, entry.target_row, entry.planned_cells)
            readback_tables = _parse_transactions_grid(tx_grid)
        except ToolError:
            return {
                "available": True,
                "enabled": True,
                "written": True,
                "status": status.value,
                "change_id": record.change_id,
                "txn_id": entry.txn_id,
                "isin": entry.isin,
                "target_row": entry.target_row,
                "written_ranges": list(written_ranges),
                "units_before": _format_decimal(entry.units_before),
                "units_after": None,
                "readback_verified": False,
                "message": READBACK_MISMATCH_MESSAGE,
            }

        found_row = any(
            txn.txn_id == entry.txn_id
            and txn.isin == entry.isin
            and txn.source_row == entry.target_row
            for txn in readback_tables.transactions
        )
        units_before_readback = _units_at(
            readback_tables.transactions,
            entry.isin,
            entry.trade_day,
            entry.txn_id,
            inclusive=False,
        )
        units_after_readback = _units_at(
            readback_tables.transactions,
            entry.isin,
            entry.trade_day,
            entry.txn_id,
            inclusive=True,
        )
        verified = (
            cells_ok
            and found_row
            and entry.isin not in readback_tables.incomplete
            and units_before_readback == entry.units_before
            and units_after_readback is not None
        )
        return {
            "available": True,
            "enabled": True,
            "written": True,
            "status": status.value,
            "change_id": record.change_id,
            "txn_id": entry.txn_id,
            "isin": entry.isin,
            "target_row": entry.target_row,
            "written_ranges": list(written_ranges),
            "units_before": _format_decimal(
                units_before_readback
                if units_before_readback is not None
                else entry.units_before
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

            live_grids = self._read_plan_grids(record.fingerprint_tabs)
            live_fingerprint = self._fingerprint(live_grids)
            if not hmac.compare_digest(live_fingerprint, record.journal_fingerprint):
                raise ToolError(JOURNAL_CHANGED_MESSAGE)

            request = JournalWriteRequest(
                change_id=record.change_id,
                tool=record.tool,
                rows=_strip_empty_append_cells(record.row_changes),
            )
            grant = self._grant_factory(record.change_id, record.tool, now)
            if record.depot_insert is not None:
                result = self._writer.apply_with_depot_insert(
                    request,
                    depot_insert=record.depot_insert,
                    grant=grant,
                )
            else:
                result = self._writer.apply(request, grant=grant)

            if result.status in (JournalWriteStatus.WRITTEN, JournalWriteStatus.ALREADY_WRITTEN):
                payload = self._build_readback_result(
                    record,
                    result.status,
                    result.written_ranges,
                    result.message,
                )
                if record.depot_insert is not None:
                    payload["depot_insert_row"] = record.depot_insert.insert_row
                if result.status is JournalWriteStatus.WRITTEN:
                    payload["refresh"] = self._queue_depot_refresh()
                else:
                    payload["refresh"] = _not_queued_refresh_payload(
                        reason=None,
                        message=REFRESH_ALREADY_WRITTEN_MESSAGE,
                        label="nicht erneut eingereiht",
                    )
                record.first_result = payload
                return _copy_result(payload)

            if result.status is JournalWriteStatus.UNKNOWN:
                if record.is_correction or record.is_undo:
                    payload = {
                        "available": True,
                        "enabled": True,
                        "written": False,
                        "status": result.status.value,
                        "tool": record.tool,
                        "change_id": record.change_id,
                        "written_ranges": list(result.written_ranges),
                        "affected_sales": copy.deepcopy(list(record.affected_sales)),
                        "readback_verified": False,
                        "message": result.message,
                    }
                    if record.is_correction and record.entries:
                        entry = record.entries[0]
                        payload["txn_id"] = entry.txn_id
                        payload["isin"] = entry.isin
                        payload["target_row"] = entry.target_row
                        payload["remove"] = record.remove
                    if record.is_undo:
                        payload["undo_of"] = record.undo_of
                elif record.is_batch:
                    payload = {
                        "available": True,
                        "enabled": True,
                        "written": False,
                        "status": result.status.value,
                        "change_id": record.change_id,
                        "txn_ids": [entry.txn_id for entry in record.entries],
                        "target_rows": [entry.target_row for entry in record.entries],
                        "written_ranges": list(result.written_ranges),
                        "skipped": copy.deepcopy(list(record.skipped)),
                        "readback_verified": False,
                        "bookings": [
                            {
                                "txn_id": entry.txn_id,
                                "isin": entry.isin,
                                "target_row": entry.target_row,
                                "units_before": _format_decimal(entry.units_before),
                                "units_after": None,
                                "readback_verified": False,
                            }
                            for entry in record.entries
                        ],
                        "message": result.message,
                    }
                else:
                    entry = record.entries[0]
                    payload = {
                        "available": True,
                        "enabled": True,
                        "written": False,
                        "status": result.status.value,
                        "change_id": record.change_id,
                        "txn_id": entry.txn_id,
                        "isin": entry.isin,
                        "target_row": entry.target_row,
                        "written_ranges": list(result.written_ranges),
                        "units_before": _format_decimal(entry.units_before),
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
    "COMMIT_CORRECTION_TOOL_NAME",
    "COMMIT_TOOL_NAME",
    "COMMIT_UNDO_TOOL_NAME",
    "INTERNAL_REFRESH_STATUS_ERROR_MESSAGE",
    "JOURNAL_CHANGED_MESSAGE",
    "MAX_BATCH_ROWS",
    "REFRESH_DISABLED_MESSAGE",
    "REFRESH_KIND",
    "BookingService",
    "read_refresh_status",
]
