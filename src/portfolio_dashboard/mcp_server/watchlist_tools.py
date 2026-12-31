"""MCP preview and token-confirmed commit tools for Watchlist changes (#514).

Supports adding and removing one share using the same preview/confirm contract
as :mod:`portfolio_dashboard.mcp_server.booking_tools`:

- ``action="add"`` reuses :mod:`portfolio_dashboard.watchlist_identity` and
  :class:`portfolio_dashboard.watchlist_writer.SheetsWatchlistMembershipWriter`.
- ``action="remove"`` clears only the literal input cells of the single matched
  row while preserving all formula cells, and refuses to write unless both
  ``ISIN`` and ``Yahoo-Symbol`` still match at commit time.
- Every attempted write is recorded in :class:`SqliteJournalChangeLog`.
"""

from __future__ import annotations

import copy
import hmac
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_writer import (
    _MESSAGES as _WRITER_MESSAGES,
)
from portfolio_dashboard.journal_writer import (
    CellKind,
    JournalCellValue,
    JournalChangeLogError,
    JournalChangeState,
    JournalTabRole,
    LoggedCell,
    SqliteJournalChangeLog,
    _compute_workbook_hash,
)
from portfolio_dashboard.mcp_server.booking_tools import (
    _disabled_commit_payload,
    _disabled_preview_payload,
    _grid_fingerprint,
)
from portfolio_dashboard.mcp_server.report_tools import _hash_token
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import _isin
from portfolio_dashboard.watchlist_identity import (
    CandidateResolution,
    ResolutionAction,
    WatchlistCandidate,
)
from portfolio_dashboard.watchlist_writer import (
    _MESSAGES as _WL_MESSAGES,
)
from portfolio_dashboard.watchlist_writer import (
    MembershipWriteRequest,
    MembershipWriteStatus,
    SheetsWatchlistMembershipWriter,
    WatchlistWriteGrant,
    _cell_at,
    _col_letter,
    _GridCell,
    _group_row_targets,
    _quote_sheet_title,
)
from portfolio_dashboard.web.report_import import _TOKEN_RE, MAX_PREVIEWS, PREVIEW_TTL

COMMIT_WATCHLIST_TOOL_NAME = "commit_watchlist_change"
WATCHLIST_DISABLED_MESSAGE = (
    "Watchlist-Änderungen sind deaktiviert (JOURNAL_WRITES_ENABLED=1 und "
    "PORTFOLIO_WATCHLIST_RANGE erforderlich)."
)
WATCHLIST_MISCONFIGURED_MESSAGE = (
    "Watchlist-Änderungen sind nicht verfügbar: Konfiguration für Schreibzugriff, "
    "Watchlist-Bereich oder Änderungsprotokoll ist unvollständig oder ungültig."
)
WATCHLIST_CHANGED_MESSAGE = (
    "Die Watchlist oder Instrumente haben sich seit der Vorschau geändert. "
    "Bitte neue Vorschau erstellen."
)
WATCHLIST_TOKEN_INVALID_MESSAGE = (
    "Vorschau-Token ist ungültig. Bitte neue Vorschau erstellen."
)
WATCHLIST_TOKEN_UNKNOWN_MESSAGE = (
    "Vorschau-Token ist unbekannt. Bitte neue Vorschau erstellen."
)
WATCHLIST_TOKEN_EXPIRED_MESSAGE = (
    "Vorschau-Token ist abgelaufen (maximal 10 Minuten gültig). Bitte neue Vorschau erstellen."
)
WATCHLIST_PREVIEW_READY_NOTE = (
    "Vorschau speichert nichts im Sheet oder Protokoll. Zeige die gesamte Vorschau "
    "vollständig an, frage ausdrücklich nach und rufe commit_watchlist_change(token) "
    "erst nach einem ausdrücklichen Ja zu genau dieser Vorschau auf."
)
WATCHLIST_ALREADY_PRESENT_NOTE = (
    "Die Aktie ist bereits auf der Watchlist vorhanden; es ist nichts zu tun."
)
WATCHLIST_REVIEW_NOTE = (
    "Klärung erforderlich; es wurde kein Vorschau-Token vergeben."
)
WATCHLIST_READBACK_FAILED_MESSAGE = (
    "Watchlist-Änderung wurde gesendet, aber die Rücklesung ist fehlgeschlagen; Ergebnis unklar."
)
WATCHLIST_READBACK_MISMATCH_MESSAGE = (
    "Rückgelesene Watchlist-Zeile weicht von der Vorschau ab; bitte manuell prüfen."
)
_INVALID_ACTION_MESSAGE = "Ungültige Aktion; erlaubt sind nur 'add' oder 'remove'."
_MAX_CELL_TEXT_LOG_LEN = 500

_QUESTION_BY_REASON: dict[str, str] = {
    "missing_equity_form": (
        "Soll die Stammaktie ('share') oder ein ADR ('adr') auf die Watchlist? "
        "Bitte gib equity_form ausdrücklich an."
    ),
    "equity_form_conflict": (
        "Die angegebene Aktienform widerspricht dem bestehenden Eintrag (Stammaktie vs. ADR). "
        "Welche Form ist gemeint?"
    ),
    "missing_share_class": (
        "Welche ETF-Anteilsklasse ist gemeint? Bitte gib share_class ausdrücklich an."
    ),
    "share_class_conflict": (
        "Die angegebene Anteilsklasse widerspricht dem bestehenden ETF-Eintrag. "
        "Welche Anteilsklasse ist gemeint?"
    ),
    "incompatible_share_metadata": (
        "Stimmen Wertpapiertyp, Aktienform ('share'/'adr') und Anteilsklasse? "
        "Bitte prüfe und ergänze die Angaben."
    ),
    "similar_name_requires_review": (
        "Ein ähnlicher Name steht bereits im Sheet. Handelt es sich um dasselbe Wertpapier "
        "(bitte ISIN angeben) oder um ein anderes?"
    ),
}
_TYPE_MAP: dict[str, InstrumentType] = {
    "aktie": InstrumentType.STOCK,
    "etf": InstrumentType.ETF,
    "derivat": InstrumentType.DERIVATIVE,
}


@dataclass(slots=True)
class _WatchlistPreviewRecord:
    """Server-side preview state bound to one SHA-256-indexed opaque token."""

    change_id: str
    action: str  # "add" | "remove"
    fingerprint: str
    cells_before: tuple[LoggedCell, ...]
    cells_after: tuple[LoggedCell, ...]
    created_at: datetime
    expires_at: datetime
    watchlist_title: str
    target_watchlist_row: int
    written_ranges: tuple[str, ...]
    # Add fields
    candidate: WatchlistCandidate | None = None
    resolution_action: str | None = None
    allow_new_instrument: bool = False
    target_instrument_row: int | None = None
    # Remove fields
    expected_isin: str | None = None
    expected_symbol: str | None = None
    clear_col_indices: tuple[int, ...] = ()
    preserved_formulas: tuple[tuple[int, str, str], ...] = ()
    first_result: dict[str, object] | None = None

    def __repr__(self) -> str:
        return (
            f"_WatchlistPreviewRecord(action={self.action!r}, "
            f"row={self.target_watchlist_row!r}, committed={self.first_result is not None!r})"
        )


def _review_question(resolution: CandidateResolution) -> str:
    """Return a German clarification question for a ``NEEDS_REVIEW`` decision."""
    return _QUESTION_BY_REASON.get(resolution.reason, resolution.explanation)


def _copy_result(payload: Mapping[str, object]) -> dict[str, object]:
    """Return a deep copy of a cached commit payload so callers cannot mutate it."""
    return copy.deepcopy(dict(payload))


def _norm_upper_cell(cell: _GridCell) -> str | None:
    """Return stripped uppercase text from a cell's effective value, or ``None``."""
    if cell.is_error or type(cell.effective) is not str:
        return None
    stripped = cell.effective.strip().upper()
    return stripped or None


def _cell_to_log_value(cell: _GridCell) -> JournalCellValue | None:
    """Encode a clearable literal cell for ``SqliteJournalChangeLog``, or ``None``."""
    if cell.formula is not None or cell.is_error:
        return None
    if cell.entered_string is not None:
        if not cell.entered_string or len(cell.entered_string) > _MAX_CELL_TEXT_LOG_LEN:
            return None
        stripped = cell.entered_string.strip()
        if not stripped or stripped != cell.entered_string:
            return None
        try:
            return JournalCellValue.from_text(cell.entered_string)
        except ValueError:
            return None
    if cell.entered_present and type(cell.effective) in (int, Decimal):
        try:
            return JournalCellValue.from_number(cell.effective)
        except ValueError:
            return None
    return None


def _parse_optional_str(raw: object, field_name: str) -> str | None:
    """Accept only ``None`` or ``str`` for optional text arguments."""
    if raw is None:
        return None
    if type(raw) is not str:
        raise ToolError(f"Ungültige Texteingabe für Feld '{field_name}'.")
    return raw


def _parse_instrument_type(raw: str | None) -> tuple[InstrumentType | None, str | None]:
    """Parse ``instrument_type`` strictly without inferring missing types."""
    if raw is None or not raw.strip():
        return None, None
    parsed = _TYPE_MAP.get(raw.strip().casefold())
    if parsed is None:
        return None, "Ungültiger Wertpapiertyp; erlaubt sind nur 'Aktie' oder 'ETF'."
    return parsed, None


def _parse_equity_form(raw: str | None) -> tuple[EquityForm | None, str | None]:
    """Parse ``equity_form`` strictly (``share`` or ``adr``)."""
    if raw is None or not raw.strip():
        return None, None
    try:
        return EquityForm(raw.strip().casefold()), None
    except ValueError:
        return None, "Ungültige Aktienform; bitte 'share' oder 'adr' ausdrücklich angeben."


def _snapshot_fingerprint(
    watchlist_rows: tuple[tuple[_GridCell, ...], ...] | list[list[_GridCell]],
    instrument_rows: tuple[tuple[_GridCell, ...], ...] | list[list[_GridCell]],
) -> str:
    """Compute a SHA-256 fingerprint across Watchlist and ``Instrumente`` grids."""
    return _grid_fingerprint({
        JournalTabRole.WATCHLIST: watchlist_rows,
        JournalTabRole.INSTRUMENTS: instrument_rows,
    })


class WatchlistChangeService:
    """Stateful preview/confirm coordinator for adding or removing one Watchlist share."""

    def __init__(
        self,
        *,
        writer: SheetsWatchlistMembershipWriter | None,
        change_log: SqliteJournalChangeLog | None,
        grant_factory: Callable[[str, datetime, bool], WatchlistWriteGrant] | None = None,
        spreadsheet_id: str | None = None,
        enabled: bool = True,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl: timedelta = PREVIEW_TTL,
        max_previews: int = MAX_PREVIEWS,
        disabled_reason: str = WATCHLIST_DISABLED_MESSAGE,
    ) -> None:
        """Create the coordinator; disabled whenever writer, log or grant factory is missing."""
        self._writer = writer
        self._change_log = change_log
        self._grant_factory = grant_factory
        self._spreadsheet_id = spreadsheet_id
        self._enabled = bool(enabled)
        self._clock = clock
        self._ttl = ttl
        self._max_previews = max_previews
        self._disabled_reason = disabled_reason
        self._lock = threading.Lock()
        self._records: dict[str, _WatchlistPreviewRecord] = {}

    def __repr__(self) -> str:
        return f"WatchlistChangeService(enabled={self.enabled!r})"

    @property
    def enabled(self) -> bool:
        """Return True only when writer, change log, workbook and grant factory are active."""
        return (
            self._enabled
            and self._writer is not None
            and self._change_log is not None
            and self._grant_factory is not None
            and self._spreadsheet_id is not None
        )

    def _now(self) -> datetime:
        """Return the current timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _is_expired(self, record: _WatchlistPreviewRecord, now: datetime) -> bool:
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

    def _store_preview(self, record: _WatchlistPreviewRecord) -> str:
        """Bind a new opaque preview token to ``record``."""
        token = secrets.token_urlsafe(32)
        key = _hash_token(token)
        with self._lock:
            self._evict_if_full(record.created_at)
            self._records[key] = record
        return token

    def _header_names_by_col(
        self,
        wl_rows: list[list[_GridCell]],
        column_count: int,
    ) -> dict[int, str]:
        """Return column index -> row-1 header text for readable preview payloads."""
        names: dict[int, str] = {}
        if not wl_rows:
            return names
        header_row = wl_rows[0]
        for col in range(column_count):
            cell = header_row[col] if col < len(header_row) else _GridCell()
            if type(cell.effective) is str and cell.effective.strip():
                names[col] = cell.effective.strip()
        return names

    def _preview_add(
        self,
        *,
        isin: str | None,
        symbol: str | None,
        venue: str | None,
        currency: str | None,
        name: str | None,
        instrument_type: str | None,
        equity_form: str | None,
        share_class: str | None,
        category: str | None,
        ticker: str | None,
    ) -> dict[str, object]:
        """Preview adding one share via #536 identity rules and writer."""
        assert self._writer is not None
        parsed_type, type_err = _parse_instrument_type(instrument_type)
        if type_err is not None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": "needs_review",
                "reason": "invalid_instrument_type",
                "question": type_err,
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }
        parsed_form, form_err = _parse_equity_form(equity_form)
        if form_err is not None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": "needs_review",
                "reason": "invalid_equity_form",
                "question": form_err,
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        candidate = WatchlistCandidate(
            name=name,
            symbol=symbol,
            venue=venue,
            currency=currency,
            isin=isin,
            instrument_type=parsed_type,
            equity_form=parsed_form,
            share_class=share_class,
            category=category,
            ticker=ticker,
        )
        plan, err = self._writer.inspect_plan(candidate)
        if err is not None or plan is None:
            status, reason = err or (MembershipWriteStatus.REFUSED, "sheet_invalid_response")
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": status.value,
                "reason": reason,
                "question": _WL_MESSAGES.get(reason, reason),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        resolution = plan.resolution
        if resolution.action is ResolutionAction.ALREADY_PRESENT:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": "already_present",
                "resolution_action": resolution.action.value,
                "reason": resolution.reason,
                "matched_instrument_isin": resolution.matched_instrument_isin,
                "matched_watchlist_row": resolution.matched_watchlist_row,
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_ALREADY_PRESENT_NOTE,
            }
        if resolution.action is ResolutionAction.NEEDS_REVIEW:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": "needs_review",
                "resolution_action": resolution.action.value,
                "reason": resolution.reason,
                "question": _review_question(resolution),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }
        if (
            resolution.instrument_proposal is not None
            and not plan.allow_new_instruments
        ):
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "add",
                "status": "refused",
                "resolution_action": resolution.action.value,
                "reason": "instrument_write_not_permitted",
                "question": (
                    "Das Anlegen neuer Zeilen in 'Instrumente' ist nicht freigegeben "
                    "(WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS=1 erforderlich)."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        assert plan.target_watchlist_row is not None and plan.watchlist_targets is not None
        wl_headers = {col: hdr for hdr, col in plan.watchlist_columns.items()}
        wl_row_header_text = self._header_names_by_col(
            [list(plan.watchlist_rows[0])] if plan.watchlist_rows else [],
            plan.column_count,
        )
        inst_headers = {col: hdr for hdr, col in plan.instrument_columns.items()}

        cells_before: list[LoggedCell] = []
        cells_after: list[LoggedCell] = []
        wl_preview: dict[str, str] = {}
        for col_idx, val_text in sorted(plan.watchlist_targets.items()):
            label = wl_row_header_text.get(col_idx, wl_headers.get(col_idx, str(col_idx)))
            range_a1 = (
                f"{_quote_sheet_title(plan.watchlist_title)}!"
                f"{_col_letter(col_idx)}{plan.target_watchlist_row}"
            )
            cells_before.append(
                LoggedCell(
                    tab=JournalTabRole.WATCHLIST,
                    row=plan.target_watchlist_row,
                    column=label,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=JournalCellValue.empty(),
                )
            )
            cells_after.append(
                LoggedCell(
                    tab=JournalTabRole.WATCHLIST,
                    row=plan.target_watchlist_row,
                    column=label,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=JournalCellValue.from_text(val_text),
                )
            )
            wl_preview[label] = val_text

        inst_preview: dict[str, str] | None = None
        if plan.target_instrument_row is not None and plan.instrument_targets is not None:
            inst_preview = {}
            for col_idx, val_text in sorted(plan.instrument_targets.items()):
                col_name = inst_headers[col_idx]
                range_a1 = (
                    f"{_quote_sheet_title(JournalTabRole.INSTRUMENTS.value)}!"
                    f"{_col_letter(col_idx)}{plan.target_instrument_row}"
                )
                cells_before.append(
                    LoggedCell(
                        tab=JournalTabRole.INSTRUMENTS,
                        row=plan.target_instrument_row,
                        column=col_name,
                        col_index=col_idx,
                        range_a1=range_a1,
                        value=JournalCellValue.empty(),
                    )
                )
                cells_after.append(
                    LoggedCell(
                        tab=JournalTabRole.INSTRUMENTS,
                        row=plan.target_instrument_row,
                        column=col_name,
                        col_index=col_idx,
                        range_a1=range_a1,
                        value=JournalCellValue.from_text(val_text),
                    )
                )
                inst_preview[col_name] = val_text

        now = self._now()
        expires_at = now + self._ttl
        record = _WatchlistPreviewRecord(
            change_id=secrets.token_hex(16),
            action="add",
            fingerprint=_snapshot_fingerprint(plan.watchlist_rows, plan.instrument_rows),
            cells_before=tuple(cells_before),
            cells_after=tuple(cells_after),
            created_at=now,
            expires_at=expires_at,
            watchlist_title=plan.watchlist_title,
            target_watchlist_row=plan.target_watchlist_row,
            written_ranges=plan.written_ranges,
            candidate=candidate,
            resolution_action=resolution.action.value,
            allow_new_instrument=plan.target_instrument_row is not None,
            target_instrument_row=plan.target_instrument_row,
        )
        token = self._store_preview(record)
        return {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": True,
            "action": "add",
            "status": "ready",
            "resolution_action": resolution.action.value,
            "target_watchlist_row": plan.target_watchlist_row,
            "watchlist_changes": wl_preview,
            "target_instrument_row": plan.target_instrument_row,
            "instrument_changes": inst_preview,
            "geprueft_remains_empty": True if inst_preview is not None else None,
            "written_ranges": list(plan.written_ranges),
            "token": token,
            "expires_at": expires_at.isoformat(),
            "note": WATCHLIST_PREVIEW_READY_NOTE,
        }

    def _preview_remove(
        self,
        *,
        isin: str | None,
        symbol: str | None,
    ) -> dict[str, object]:
        """Preview clearing only literal input cells of one Watchlist row."""
        assert self._writer is not None
        norm_isin = _isin(isin) if isin is not None else None
        if norm_isin is None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "missing_isin_for_removal",
                "question": (
                    "Zum Entfernen einer Aktie von der Watchlist wird eine gültige ISIN "
                    "benötigt. Welche ISIN soll entfernt werden?"
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }
        expected_symbol_arg = symbol.strip().upper() if symbol and symbol.strip() else None

        snap, err = self._writer.read_watchlist_snapshot()
        if err is not None or snap is None:
            status, reason = err or (MembershipWriteStatus.REFUSED, "sheet_invalid_response")
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": status.value,
                "reason": reason,
                "question": _WL_MESSAGES.get(reason, reason),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }
        (
            wl_title,
            first_row,
            last_row,
            column_count,
            wl_rows,
            inst_rows,
            wl_layout,
            _,
        ) = snap

        isin_col = wl_layout.columns.get("isin")
        sym_col = wl_layout.columns.get("symbol")
        if isin_col is None or sym_col is None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "layout_missing_identity_columns",
                "question": (
                    "Die Watchlist benötigt die Spalten ISIN und Yahoo-Symbol, um eine Zeile "
                    "sicher zu entfernen."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        matches: list[int] = []
        for offset in range(1, last_row - first_row + 1):
            row_isin = _norm_upper_cell(_cell_at(wl_rows, offset, isin_col))
            if row_isin == norm_isin:
                matches.append(offset)
        if not matches:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "not_found",
                "reason": "watchlist_isin_not_found",
                "isin": norm_isin,
                "token": None,
                "expires_at": None,
                "note": "Die ISIN wurde in der Watchlist nicht gefunden; es ist nichts zu tun.",
            }
        if len(matches) > 1:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "duplicate_watchlist_isin",
                "question": (
                    f"Die ISIN {norm_isin} kommt mehrfach auf der Watchlist vor; "
                    "bitte manuell bereinigen."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        row_offset = matches[0]
        wl_row = first_row + row_offset
        live_symbol = _norm_upper_cell(_cell_at(wl_rows, row_offset, sym_col))
        if live_symbol is None:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "missing_symbol_for_removal",
                "question": (
                    f"Die Watchlist-Zeile {wl_row} für {norm_isin} hat kein auswertbares "
                    "Yahoo-Symbol; automatisches Entfernen ist gesperrt."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }
        if expected_symbol_arg is not None and expected_symbol_arg != live_symbol:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "watchlist_symbol_conflict",
                "question": (
                    f"Symbol-Abweichung für {norm_isin}: erwartet '{expected_symbol_arg}', "
                    f"im Sheet steht '{live_symbol}'. Bitte bestätige das richtige Wertpapier."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        header_names = self._header_names_by_col(wl_rows, column_count)
        cells_before: list[LoggedCell] = []
        cells_after: list[LoggedCell] = []
        cleared_preview: dict[str, str] = {}
        clear_col_indices: list[int] = []
        preserved_formulas: list[tuple[int, str, str]] = []
        clear_targets: dict[int, str] = {}
        for col_idx in range(column_count):
            cell = _cell_at(wl_rows, row_offset, col_idx)
            label = header_names.get(col_idx, _col_letter(col_idx))
            if cell.formula is not None:
                preserved_formulas.append((col_idx, label, cell.formula))
                continue
            if cell.is_completely_empty or (
                cell.entered_string == "" and cell.effective in (None, "")
            ):
                continue
            log_val = _cell_to_log_value(cell)
            if log_val is None:
                return {
                    "available": True,
                    "enabled": True,
                    "stored": False,
                    "can_commit": False,
                    "action": "remove",
                    "status": "refused",
                    "reason": "unsupported_cell_type",
                    "question": (
                        f"Zelle '{label}' in Zeile {wl_row} kann nicht verlustfrei "
                        "protokolliert und geleert werden."
                    ),
                    "token": None,
                    "expires_at": None,
                    "note": WATCHLIST_REVIEW_NOTE,
                }
            range_a1 = f"{_quote_sheet_title(wl_title)}!{_col_letter(col_idx)}{wl_row}"
            cells_before.append(
                LoggedCell(
                    tab=JournalTabRole.WATCHLIST,
                    row=wl_row,
                    column=label,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=log_val,
                )
            )
            cells_after.append(
                LoggedCell(
                    tab=JournalTabRole.WATCHLIST,
                    row=wl_row,
                    column=label,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=JournalCellValue.empty(),
                )
            )
            cleared_preview[label] = (
                log_val.text if log_val.kind is CellKind.TEXT and log_val.text is not None
                else str(log_val.number)
            )
            clear_col_indices.append(col_idx)
            clear_targets[col_idx] = ""

        if not clear_col_indices:
            return {
                "available": True,
                "enabled": True,
                "stored": False,
                "can_commit": False,
                "action": "remove",
                "status": "needs_review",
                "reason": "no_input_cells_to_clear",
                "question": (
                    f"Zeile {wl_row} enthält keine Eingabezellen zum Leeren (nur Formeln)."
                ),
                "token": None,
                "expires_at": None,
                "note": WATCHLIST_REVIEW_NOTE,
            }

        entries = _group_row_targets(wl_title, wl_row, clear_targets)
        written_ranges = tuple(str(entry["range"]) for entry in entries)
        now = self._now()
        expires_at = now + self._ttl
        record = _WatchlistPreviewRecord(
            change_id=secrets.token_hex(16),
            action="remove",
            fingerprint=_snapshot_fingerprint(wl_rows, inst_rows),
            cells_before=tuple(cells_before),
            cells_after=tuple(cells_after),
            created_at=now,
            expires_at=expires_at,
            watchlist_title=wl_title,
            target_watchlist_row=wl_row,
            written_ranges=written_ranges,
            expected_isin=norm_isin,
            expected_symbol=live_symbol,
            clear_col_indices=tuple(clear_col_indices),
            preserved_formulas=tuple(preserved_formulas),
        )
        token = self._store_preview(record)
        return {
            "available": True,
            "enabled": True,
            "stored": False,
            "can_commit": True,
            "action": "remove",
            "status": "ready",
            "target_watchlist_row": wl_row,
            "isin": norm_isin,
            "symbol": live_symbol,
            "cleared_cells": cleared_preview,
            "preserved_formula_columns": [label for _, label, _ in preserved_formulas],
            "written_ranges": list(written_ranges),
            "token": token,
            "expires_at": expires_at.isoformat(),
            "note": WATCHLIST_PREVIEW_READY_NOTE,
        }

    def preview_watchlist_change(
        self,
        *,
        action: str,
        isin: str | None = None,
        symbol: str | None = None,
        venue: str | None = None,
        currency: str | None = None,
        name: str | None = None,
        instrument_type: str | None = None,
        equity_form: str | None = None,
        share_class: str | None = None,
        category: str | None = None,
        ticker: str | None = None,
    ) -> dict[str, object]:
        """Validate adding or removing one Watchlist share without mutating state."""
        if not self.enabled:
            return _disabled_preview_payload(self._disabled_reason)
        if type(action) is not str or action.strip().casefold() not in ("add", "remove"):
            raise ToolError(_INVALID_ACTION_MESSAGE)
        clean_isin = _parse_optional_str(isin, "isin")
        clean_symbol = _parse_optional_str(symbol, "symbol")
        clean_venue = _parse_optional_str(venue, "venue")
        clean_currency = _parse_optional_str(currency, "currency")
        clean_name = _parse_optional_str(name, "name")
        clean_type = _parse_optional_str(instrument_type, "instrument_type")
        clean_form = _parse_optional_str(equity_form, "equity_form")
        clean_class = _parse_optional_str(share_class, "share_class")
        clean_category = _parse_optional_str(category, "category")
        clean_ticker = _parse_optional_str(ticker, "ticker")
        if action.strip().casefold() == "add":
            return self._preview_add(
                isin=clean_isin,
                symbol=clean_symbol,
                venue=clean_venue,
                currency=clean_currency,
                name=clean_name,
                instrument_type=clean_type,
                equity_form=clean_form,
                share_class=clean_class,
                category=clean_category,
                ticker=clean_ticker,
            )
        return self._preview_remove(isin=clean_isin, symbol=clean_symbol)

    def _ensure_planned_record(self, record: _WatchlistPreviewRecord, now: datetime) -> None:
        """Record a ``PLANNED`` audit row, or reuse an identical ``PLANNED`` row on retry."""
        assert self._change_log is not None and self._spreadsheet_id is not None
        workbook_hash = _compute_workbook_hash(self._spreadsheet_id)
        try:
            existing = self._change_log.get(record.change_id)
            if existing is not None:
                if (
                    existing.state is JournalChangeState.PLANNED
                    and hmac.compare_digest(existing.spreadsheet_id_hash, workbook_hash)
                    and existing.tool == COMMIT_WATCHLIST_TOOL_NAME
                ):
                    return
                raise ToolError(_WRITER_MESSAGES["change_log_error"])
            self._change_log.record_planned(
                change_id=record.change_id,
                tool=COMMIT_WATCHLIST_TOOL_NAME,
                spreadsheet_id_hash=workbook_hash,
                cells_before=record.cells_before,
                cells_after=record.cells_after,
                recorded_at=now,
            )
        except JournalChangeLogError:
            raise ToolError(_WRITER_MESSAGES["change_log_error"]) from None

    def _commit_add(self, record: _WatchlistPreviewRecord, now: datetime) -> dict[str, object]:
        """Commit a previewed Watchlist add via #536 writer and log it in SQLite."""
        assert (
            self._writer is not None
            and self._change_log is not None
            and self._grant_factory is not None
            and self._spreadsheet_id is not None
            and record.candidate is not None
        )
        self._ensure_planned_record(record, now)

        request = MembershipWriteRequest(
            intent_id=record.change_id,
            report_id=record.change_id,
            candidate=record.candidate,
        )
        grant = self._grant_factory(record.change_id, now, record.allow_new_instrument)
        result = self._writer.ensure_membership(request, grant=grant)

        if result.status in (
            MembershipWriteStatus.WRITTEN,
            MembershipWriteStatus.ALREADY_PRESENT,
        ):
            is_written = result.status is MembershipWriteStatus.WRITTEN
            new_state = (
                JournalChangeState.WRITTEN if is_written else JournalChangeState.PLANNED
            )
            hint = "" if is_written else WATCHLIST_ALREADY_PRESENT_NOTE
            try:
                self._change_log.set_state(
                    record.change_id,
                    new_state,
                    updated_at=now,
                    hint=hint,
                )
            except JournalChangeLogError:
                payload = {
                    "available": True,
                    "enabled": True,
                    "written": is_written,
                    "status": JournalChangeState.UNKNOWN.value,
                    "action": "add",
                    "change_id": record.change_id,
                    "target_watchlist_row": record.target_watchlist_row,
                    "written_ranges": list(result.written_ranges),
                    "readback_verified": False,
                    "message": _WRITER_MESSAGES["change_log_error"],
                }
                record.first_result = payload
                return _copy_result(payload)
            payload = {
                "available": True,
                "enabled": True,
                "written": is_written,
                "status": result.status.value,
                "action": "add",
                "change_id": record.change_id,
                "resolution_action": record.resolution_action,
                "target_watchlist_row": record.target_watchlist_row,
                "target_instrument_row": record.target_instrument_row,
                "written_ranges": list(result.written_ranges),
                "readback_verified": True,
                "message": result.message,
            }
            record.first_result = payload
            return _copy_result(payload)

        if result.status is MembershipWriteStatus.UNKNOWN:
            try:
                self._change_log.set_state(
                    record.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=result.message,
                )
            except JournalChangeLogError:
                pass
            payload = {
                "available": True,
                "enabled": True,
                "written": False,
                "status": result.status.value,
                "action": "add",
                "change_id": record.change_id,
                "target_watchlist_row": record.target_watchlist_row,
                "written_ranges": list(result.written_ranges),
                "readback_verified": False,
                "message": result.message,
            }
            record.first_result = payload
            return _copy_result(payload)

        try:
            self._change_log.set_state(
                record.change_id,
                JournalChangeState.PLANNED,
                updated_at=now,
                hint=_WRITER_MESSAGES["rejected_before_write"],
            )
        except JournalChangeLogError:
            pass
        if result.status is MembershipWriteStatus.CONFLICT:
            raise ToolError(WATCHLIST_CHANGED_MESSAGE)
        raise ToolError(result.message)

    def _commit_remove(
        self,
        record: _WatchlistPreviewRecord,
        live_snap,
        now: datetime,
    ) -> dict[str, object]:
        """Verify ISIN+symbol match, clear literal input cells only and verify formulas."""
        assert (
            self._writer is not None
            and self._change_log is not None
            and self._spreadsheet_id is not None
        )
        wl_title, first_row, _, _, wl_rows, _, wl_layout, _ = live_snap
        row_offset = record.target_watchlist_row - first_row
        isin_col = wl_layout.columns.get("isin")
        sym_col = wl_layout.columns.get("symbol")
        if isin_col is None or sym_col is None:
            raise ToolError(WATCHLIST_CHANGED_MESSAGE)
        live_isin = _norm_upper_cell(_cell_at(wl_rows, row_offset, isin_col))
        live_symbol = _norm_upper_cell(_cell_at(wl_rows, row_offset, sym_col))
        if live_isin != record.expected_isin or live_symbol != record.expected_symbol:
            raise ToolError(WATCHLIST_CHANGED_MESSAGE)
        for col_idx, _, expected_formula in record.preserved_formulas:
            if _cell_at(wl_rows, row_offset, col_idx).formula != expected_formula:
                raise ToolError(WATCHLIST_CHANGED_MESSAGE)
        for before_cell in record.cells_before:
            live_cell = _cell_at(wl_rows, row_offset, before_cell.col_index)
            if not before_cell.value.matches_cell(live_cell):
                raise ToolError(WATCHLIST_CHANGED_MESSAGE)

        self._ensure_planned_record(record, now)

        clear_targets = {col_idx: "" for col_idx in record.clear_col_indices}
        entries = _group_row_targets(wl_title, record.target_watchlist_row, clear_targets)
        ok, err_status, err_reason = self._writer.post_values_batch_update(entries)
        if not ok:
            reason = err_reason or "write_outcome_unknown"
            message = _WRITER_MESSAGES.get(reason, _WL_MESSAGES.get(reason, reason))
            if err_status is MembershipWriteStatus.REFUSED:
                try:
                    self._change_log.set_state(
                        record.change_id,
                        JournalChangeState.PLANNED,
                        updated_at=now,
                        hint=_WRITER_MESSAGES["rejected_before_write"],
                    )
                except JournalChangeLogError:
                    pass
                raise ToolError(message)
            try:
                self._change_log.set_state(
                    record.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=message,
                )
            except JournalChangeLogError:
                pass
            payload = {
                "available": True,
                "enabled": True,
                "written": False,
                "status": "unknown",
                "action": "remove",
                "change_id": record.change_id,
                "target_watchlist_row": record.target_watchlist_row,
                "isin": record.expected_isin,
                "symbol": record.expected_symbol,
                "written_ranges": list(record.written_ranges),
                "readback_verified": False,
                "message": message,
            }
            record.first_result = payload
            return _copy_result(payload)

        after_snap, read_err = self._writer.read_watchlist_snapshot()
        if read_err is not None or after_snap is None:
            try:
                self._change_log.set_state(
                    record.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=WATCHLIST_READBACK_FAILED_MESSAGE,
                )
            except JournalChangeLogError:
                pass
            payload = {
                "available": True,
                "enabled": True,
                "written": True,
                "status": "unknown",
                "action": "remove",
                "change_id": record.change_id,
                "target_watchlist_row": record.target_watchlist_row,
                "isin": record.expected_isin,
                "symbol": record.expected_symbol,
                "written_ranges": list(record.written_ranges),
                "readback_verified": False,
                "message": WATCHLIST_READBACK_FAILED_MESSAGE,
            }
            record.first_result = payload
            return _copy_result(payload)

        _, after_first_row, _, _, after_wl_rows, _, _, _ = after_snap
        after_offset = record.target_watchlist_row - after_first_row
        formulas_ok = all(
            _cell_at(after_wl_rows, after_offset, col_idx).formula == expected_formula
            for col_idx, _, expected_formula in record.preserved_formulas
        )
        cleared_ok = all(
            JournalCellValue.empty().matches_cell(_cell_at(after_wl_rows, after_offset, col_idx))
            for col_idx in record.clear_col_indices
        )
        if not formulas_ok or not cleared_ok:
            hint_key = "formula_not_preserved" if not formulas_ok else "diverged_unknown"
            try:
                self._change_log.set_state(
                    record.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=_WRITER_MESSAGES[hint_key],
                )
            except JournalChangeLogError:
                pass
            payload = {
                "available": True,
                "enabled": True,
                "written": True,
                "status": "unknown",
                "action": "remove",
                "change_id": record.change_id,
                "target_watchlist_row": record.target_watchlist_row,
                "isin": record.expected_isin,
                "symbol": record.expected_symbol,
                "written_ranges": list(record.written_ranges),
                "readback_verified": False,
                "message": (
                    _WRITER_MESSAGES[hint_key]
                    if not formulas_ok
                    else WATCHLIST_READBACK_MISMATCH_MESSAGE
                ),
            }
            record.first_result = payload
            return _copy_result(payload)

        try:
            self._change_log.set_state(
                record.change_id,
                JournalChangeState.WRITTEN,
                updated_at=now,
                hint="",
            )
        except JournalChangeLogError:
            payload = {
                "available": True,
                "enabled": True,
                "written": True,
                "status": "unknown",
                "action": "remove",
                "change_id": record.change_id,
                "target_watchlist_row": record.target_watchlist_row,
                "isin": record.expected_isin,
                "symbol": record.expected_symbol,
                "written_ranges": list(record.written_ranges),
                "readback_verified": False,
                "message": _WRITER_MESSAGES["change_log_error"],
            }
            record.first_result = payload
            return _copy_result(payload)

        payload = {
            "available": True,
            "enabled": True,
            "written": True,
            "status": "written",
            "action": "remove",
            "change_id": record.change_id,
            "target_watchlist_row": record.target_watchlist_row,
            "isin": record.expected_isin,
            "symbol": record.expected_symbol,
            "cleared_columns": [cell.column for cell in record.cells_before],
            "preserved_formula_columns": [label for _, label, _ in record.preserved_formulas],
            "written_ranges": list(record.written_ranges),
            "readback_verified": True,
            "message": "Watchlist-Zeile wurde geleert; alle Formeln blieben unverändert.",
        }
        record.first_result = payload
        return _copy_result(payload)

    def commit_watchlist_change(self, token: str) -> dict[str, object]:
        """Commit one previewed Watchlist change strictly from its opaque ``token``."""
        if not self.enabled:
            return _disabled_commit_payload(self._disabled_reason)
        if type(token) is not str or not _TOKEN_RE.fullmatch(token):
            raise ToolError(WATCHLIST_TOKEN_INVALID_MESSAGE)

        key = _hash_token(token)
        assert self._writer is not None
        with self._lock:
            now = self._now()
            record = self._records.get(key)
            if record is None:
                raise ToolError(WATCHLIST_TOKEN_UNKNOWN_MESSAGE)
            if self._is_expired(record, now):
                self._records.pop(key, None)
                raise ToolError(WATCHLIST_TOKEN_EXPIRED_MESSAGE)
            if record.first_result is not None:
                return _copy_result(record.first_result)

            live_snap, err = self._writer.read_watchlist_snapshot()
            if err is not None or live_snap is None:
                _, reason = err or (MembershipWriteStatus.REFUSED, "sheet_invalid_response")
                raise ToolError(_WL_MESSAGES.get(reason, reason))
            _, _, _, _, live_wl_rows, live_inst_rows, _, _ = live_snap
            live_fp = _snapshot_fingerprint(live_wl_rows, live_inst_rows)
            if not hmac.compare_digest(live_fp, record.fingerprint):
                raise ToolError(WATCHLIST_CHANGED_MESSAGE)

            if record.action == "add":
                return self._commit_add(record, now)
            return self._commit_remove(record, live_snap, now)


__all__: list[str] = [
    "COMMIT_WATCHLIST_TOOL_NAME",
    "WATCHLIST_CHANGED_MESSAGE",
    "WATCHLIST_DISABLED_MESSAGE",
    "WATCHLIST_MISCONFIGURED_MESSAGE",
    "WatchlistChangeService",
]
