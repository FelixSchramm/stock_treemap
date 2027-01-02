"""One-way read-only copy of the active SQLite journal into three dedicated Sheet tabs.

Writes only ``Kopie Transaktionen``, ``Kopie Instrumente`` and ``Kopie Watchlist``
using ``valueInputOption=RAW`` after verifying each tab is empty or already carries
this module's marker in cell ``A1``. Never touches any existing tab, formula or
formatting, and never reads changes back.
"""

from __future__ import annotations

import hmac
import os
import re
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

from portfolio_dashboard.config import ConfigurationError, SourceKind, _text
from portfolio_dashboard.sheet_tables import INSTRUMENT_COLUMNS, TRANSACTION_COLUMNS

from .bookings import _INSTRUMENT_LABELS, JournalRepository
from .database import JournalDbError, active_journal_since, open_current_journal
from .rules import _day_text, _decimal_text

COPY_TRANSACTIONS_TAB = "Kopie Transaktionen"
COPY_INSTRUMENTS_TAB = "Kopie Instrumente"
COPY_WATCHLIST_TAB = "Kopie Watchlist"
COPY_TABS: tuple[str, ...] = (
    COPY_TRANSACTIONS_TAB,
    COPY_INSTRUMENTS_TAB,
    COPY_WATCHLIST_TAB,
)
_ALLOWED_TABS = frozenset(COPY_TABS)

WATCHLIST_COPY_COLUMNS: tuple[str, ...] = ("isin", "name", "notiz", "vorlaeufig")
COPY_MARKER_PREFIX = "Nur-Lese-Kopie aus der Journaldatenbank"
COPY_NOTICE_SUFFIX = "Änderungen hier haben keine Wirkung."

COPY_UPDATED_MESSAGE = "Sheet-Kopie aktualisiert."
COPY_NOT_UPDATED_MESSAGE = "Kopie nicht aktualisiert"
COPY_PENDING_MESSAGE = "Kopie nicht aktualisiert – Aktualisierung steht aus."
COPY_SKIPPED_INACTIVE_MESSAGE = "Kopie übersprungen: Datenbankjournal ist nicht aktiv."

_DEFAULT_TIMEOUT_SECONDS = 15.0
_BERLIN = ZoneInfo("Europe/Berlin")
_SPREADSHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
_SAFE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_COPY_RANGE_RE = re.compile(
    r"^(?P<sheet>'(?:[^']|'')+'|[^'!\r\n]+)"
    r"(?:!(?P<c1>[A-Z]+)(?P<r1>[1-9][0-9]*)(?::(?P<c2>[A-Z]+)(?P<r2>[1-9][0-9]*))?)?$"
)
_READ_FIELDS = (
    "sheets(properties(title,gridProperties(rowCount,columnCount)),"
    "data(startRow,startColumn,rowData(values(userEnteredValue))))"
)

CopyEnvKeys: tuple[str, ...] = (
    "JOURNAL_SHEET_COPY_ENABLED",
    "PORTFOLIO_SOURCE",
    "PORTFOLIO_SHEET_ID",
    "JOURNAL_WRITER_SHEET_ID",
    "WATCHLIST_WRITER_SHEET_ID",
    "JOURNAL_WRITER_CREDENTIALS_FILE",
    "WATCHLIST_WRITER_CREDENTIALS_FILE",
    "PORTFOLIO_SHEETS_CREDENTIALS_FILE",
)


class SheetCopyError(ValueError):
    """Fixed error code for refused or failed copy operations; never carries private data."""


@dataclass(frozen=True, slots=True)
class SheetCopyConfig:
    """Validated settings for the one-way copy into the three dedicated Sheet tabs."""

    enabled: bool = False
    spreadsheet_id: str | None = field(default=None, repr=False)
    tabs: tuple[str, ...] = COPY_TABS
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class CopyOutcome:
    """Sanitized result of one Sheet copy attempt."""

    status: Literal["updated", "not_updated", "pending", "skipped"]
    code: str | None = None
    message: str = ""
    copied_at: str | None = None
    row_counts: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        """Return a client-safe payload without paths, Sheet IDs or row values."""
        payload: dict[str, object] = {"status": self.status, "message": self.message}
        if self.code is not None:
            payload["code"] = self.code
        return payload


def is_sheet_copy_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether ``JOURNAL_SHEET_COPY_ENABLED=1`` enables the Sheet copy.

    :param environ: Environment mapping to read; defaults to ``os.environ``.
    :return: ``True`` only when explicitly set to ``"1"``.
    """
    values = os.environ if environ is None else environ
    return values.get("JOURNAL_SHEET_COPY_ENABLED", "").strip() == "1"


def snapshot_copy_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """Keep only the settings needed by the copy runner, dropping unrelated secrets.

    :param environ: Process or test environment mapping.
    :return: Copy containing only ``CopyEnvKeys``.
    """
    return {key: environ[key] for key in CopyEnvKeys if key in environ}


def _col_index(letters: str) -> int:
    """Convert an uppercase A1 column label (``A``, ``Z``, ``AA``) to a 1-based index."""
    result = 0
    for char in letters:
        result = result * 26 + (ord(char) - 64)
    return result


def _col_letter(index: int) -> str:
    """Convert a 1-based column index to an uppercase A1 column label."""
    if index < 1:
        raise ValueError("Column index must be positive.")
    chars: list[str] = []
    remaining = index
    while remaining > 0:
        remaining, rem = divmod(remaining - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _quote_tab(tab: str) -> str:
    """Format a validated copy tab name as a single-quoted A1 sheet reference."""
    if tab not in _ALLOWED_TABS:
        raise SheetCopyError("range_not_allowed")
    return f"'{tab}'"


def validate_copy_range(cell_range: object) -> str:
    """Validate that a Sheet range targets exclusively one of the three copy tabs.

    :param cell_range: Whole-tab or bounded A1 range string.
    :return: Exact validated tab title.
    :raises SheetCopyError: With code ``range_not_allowed`` for anything outside ``COPY_TABS``.
    """
    if not isinstance(cell_range, str) or not (match := _COPY_RANGE_RE.fullmatch(cell_range)):
        raise SheetCopyError("range_not_allowed")
    raw_sheet = match.group("sheet")
    title = (
        raw_sheet[1:-1].replace("''", "'")
        if raw_sheet.startswith("'") and raw_sheet.endswith("'")
        else raw_sheet
    )
    if title not in _ALLOWED_TABS:
        raise SheetCopyError("range_not_allowed")
    if match.group("r1") is not None and match.group("r2") is not None:
        if (
            _col_index(match.group("c1")) > _col_index(match.group("c2"))
            or int(match.group("r1")) > int(match.group("r2"))
        ):
            raise SheetCopyError("range_not_allowed")
    return title


def _validate_tabs(tabs: object) -> tuple[str, ...]:
    """Reject any configured tab tuple that is empty, duplicated or outside ``COPY_TABS``."""
    if not isinstance(tabs, tuple) or not tabs or len(set(tabs)) != len(tabs):
        raise SheetCopyError("range_not_allowed")
    for tab in tabs:
        if not isinstance(tab, str) or tab not in _ALLOWED_TABS:
            raise SheetCopyError("range_not_allowed")
    return tabs


def load_sheet_copy_config(
    environ: Mapping[str, str],
) -> tuple[SheetCopyConfig, str | None, str | None]:
    """Load and validate copy settings and separate writer credential paths.

    Reuses ``JOURNAL_WRITER_*`` or ``WATCHLIST_WRITER_*`` settings and refuses
    reuse of ``PORTFOLIO_SHEETS_CREDENTIALS_FILE``.

    :param environ: Environment mapping to read.
    :return: ``(config, writer_credentials_file, readonly_credentials_file)``.
    :raises ConfigurationError: On missing, conflicting or unsafe active settings.
    """
    if not is_sheet_copy_enabled(environ):
        return SheetCopyConfig(enabled=False), None, None

    writer_sheet_id = _text(environ, "JOURNAL_WRITER_SHEET_ID") or _text(
        environ, "WATCHLIST_WRITER_SHEET_ID"
    )
    if not writer_sheet_id or writer_sheet_id.startswith("<") or writer_sheet_id == "CHANGE_ME":
        raise ConfigurationError("Produktivkonfiguration fehlt: JOURNAL_WRITER_SHEET_ID.")
    if not _SPREADSHEET_ID_RE.fullmatch(writer_sheet_id):
        raise ConfigurationError("Konfiguration ungültig: JOURNAL_WRITER_SHEET_ID.")
    reader_sheet_id = _text(environ, "PORTFOLIO_SHEET_ID")
    if reader_sheet_id and (
        not _SPREADSHEET_ID_RE.fullmatch(reader_sheet_id)
        or not hmac.compare_digest(reader_sheet_id, writer_sheet_id)
    ):
        raise ConfigurationError("Konfiguration ungültig: JOURNAL_WRITER_SHEET_ID.")

    writer_creds = _text(environ, "JOURNAL_WRITER_CREDENTIALS_FILE") or _text(
        environ, "WATCHLIST_WRITER_CREDENTIALS_FILE"
    )
    if not writer_creds or writer_creds.startswith("<") or writer_creds == "CHANGE_ME":
        raise ConfigurationError("Produktivkonfiguration fehlt: JOURNAL_WRITER_CREDENTIALS_FILE.")
    reader_creds = _text(environ, "PORTFOLIO_SHEETS_CREDENTIALS_FILE") or None
    if reader_creds is not None:
        from portfolio_dashboard.watchlist_writer import _same_credentials_file

        if _same_credentials_file(writer_creds, reader_creds):
            raise ConfigurationError("Konfiguration ungültig: JOURNAL_WRITER_CREDENTIALS_FILE.")

    return (
        SheetCopyConfig(enabled=True, spreadsheet_id=writer_sheet_id, tabs=COPY_TABS),
        writer_creds,
        reader_creds,
    )


def _marker_text(copied_at: datetime) -> str:
    """Format the row-1 marker carrying the copy timestamp and read-only warning."""
    local_stamp = copied_at.astimezone(_BERLIN).strftime("%d.%m.%Y %H:%M:%S %Z")
    return f"{COPY_MARKER_PREFIX} – Stand: {local_stamp} – {COPY_NOTICE_SUFFIX}"


def _pad_rows(rows: list[list[str]], width: int) -> list[list[str]]:
    """Pad every row to a rectangular grid of plain strings for bounded RAW updates."""
    return [row + [""] * (width - len(row)) for row in rows]


def _read_copy_tables(
    journal_path: Path, copied_at: datetime,
) -> dict[str, list[list[str]]] | None:
    """Read valid bookings, instruments and active watchlist entries from one snapshot.

    Returns ``None`` when the database does not carry the active marker.
    """
    marker = _marker_text(copied_at)
    with closing(open_current_journal(journal_path, read_only=True)) as db, db:
        db.execute("BEGIN")
        if active_journal_since(db) is None:
            return None
        repo = JournalRepository(db)
        bookings = repo.valid_bookings()
        instruments = repo.instruments()
        watchlist = repo.watchlist_entries()

    names = {record.isin: record.name for record in instruments}

    txn_rows: list[list[str]] = [[marker], list(TRANSACTION_COLUMNS)]
    for version in bookings:
        b = version.booking
        txn_rows.append([
            version.txn_id,
            _day_text(b.day),
            b.isin,
            b.kind.value,
            _decimal_text(b.quantity) or "",
            _decimal_text(b.price_eur) or "",
            _decimal_text(b.fee_eur) or "",
            _decimal_text(b.tax_eur) or "",
            _decimal_text(b.amount_eur) or "",
            b.reference or "",
            b.broker_ref or "",
            b.note or "",
        ])

    inst_rows: list[list[str]] = [[marker], list(INSTRUMENT_COLUMNS)]
    for record in instruments:
        inst_rows.append([
            record.isin,
            record.name,
            _INSTRUMENT_LABELS[record.instrument_type],
            record.equity_form.value if record.equity_form is not None else "",
            record.share_class or "",
            record.underlying_isin or "",
            record.category or "",
            record.google_symbol or "",
            record.yahoo_symbol or "",
            record.yahoo_venue or "",
            record.currency or "",
            _day_text(record.verified_on) if record.verified_on is not None else "",
        ])

    wl_rows: list[list[str]] = [[marker], list(WATCHLIST_COPY_COLUMNS)]
    for entry in watchlist:
        wl_rows.append([
            entry.isin,
            names.get(entry.isin, ""),
            entry.note or "",
            "Ja" if entry.provisional else "Nein",
        ])

    return {
        COPY_TRANSACTIONS_TAB: _pad_rows(txn_rows, len(TRANSACTION_COLUMNS)),
        COPY_INSTRUMENTS_TAB: _pad_rows(inst_rows, len(INSTRUMENT_COLUMNS)),
        COPY_WATCHLIST_TAB: _pad_rows(wl_rows, len(WATCHLIST_COPY_COLUMNS)),
    }


def _http_error_code(status: int) -> str:
    """Map HTTP status codes to fixed, non-leaky diagnostic identifiers."""
    if status in (401, 403):
        return "sheet_forbidden"
    if status == 404:
        return "sheet_not_found"
    if status == 429:
        return "sheet_rate_limited"
    if 400 <= status < 500:
        return "sheet_request_rejected"
    return "sheet_unavailable"


def _inspect_tab(sheet_obj: Mapping[str, Any]) -> tuple[bool, int, int, int, int]:
    """Check whether a tab is empty or carries this writer's plain-text A1 marker.

    :param sheet_obj: Entry from ``spreadsheets.get`` ``sheets[]``.
    :return: ``(allowed, grid_rows, grid_cols, max_row, max_col)``.
    """
    props = sheet_obj.get("properties")
    grid_props = props.get("gridProperties") if isinstance(props, Mapping) else None
    grid_rows = grid_props.get("rowCount", 0) if isinstance(grid_props, Mapping) else 0
    grid_cols = grid_props.get("columnCount", 0) if isinstance(grid_props, Mapping) else 0
    if type(grid_rows) is not int or grid_rows < 0:
        grid_rows = 0
    if type(grid_cols) is not int or grid_cols < 0:
        grid_cols = 0

    is_empty = True
    has_marker = False
    max_row = 0
    max_col = 0
    data_list = sheet_obj.get("data")
    if isinstance(data_list, list):
        for grid in data_list:
            if not isinstance(grid, Mapping):
                return False, grid_rows, grid_cols, max_row, max_col
            start_row = grid.get("startRow", 0)
            start_col = grid.get("startColumn", 0)
            if type(start_row) is not int or start_row < 0 or type(start_col) is not int or start_col < 0:
                return False, grid_rows, grid_cols, max_row, max_col
            row_data = grid.get("rowData")
            if not isinstance(row_data, list):
                continue
            for r_offset, row in enumerate(row_data):
                if not isinstance(row, Mapping):
                    continue
                values = row.get("values")
                if not isinstance(values, list):
                    continue
                for c_offset, cell in enumerate(values):
                    if not isinstance(cell, Mapping):
                        continue
                    uev = cell.get("userEnteredValue")
                    if not isinstance(uev, Mapping) or not uev:
                        continue
                    if set(uev.keys()) == {"stringValue"} and uev["stringValue"] == "":
                        continue
                    is_empty = False
                    row_num = start_row + r_offset + 1
                    col_num = start_col + c_offset + 1
                    if row_num > max_row:
                        max_row = row_num
                    if col_num > max_col:
                        max_col = col_num
                    if row_num == 1 and col_num == 1:
                        text = uev.get("stringValue")
                        if (
                            set(uev.keys()) == {"stringValue"}
                            and isinstance(text, str)
                            and text.startswith(COPY_MARKER_PREFIX)
                        ):
                            has_marker = True
    return (is_empty or has_marker), grid_rows, grid_cols, max_row, max_col


class SheetCopyWriter:
    """Strictly allowlisted one-way writer for the three read-only journal copy tabs."""

    def __init__(self, config: SheetCopyConfig, session: Any) -> None:
        """Bind the writer to validated settings and a separate write-scoped session."""
        self._config = config
        self._session = session

    def write(
        self,
        tables: Mapping[str, list[list[str]]],
        *,
        copied_at: datetime,
    ) -> CopyOutcome:
        """Validate tabs, check ownership markers, clear old rows and write ``RAW`` strings.

        :param tables: Mapping from copy tab title to rectangular string rows.
        :param copied_at: Timestamp recorded in row 1 of each tab.
        :return: Sanitized :class:`CopyOutcome`.
        """
        if self._config.enabled is not True:
            return CopyOutcome(status="skipped", code="copy_disabled", message=COPY_NOT_UPDATED_MESSAGE)
        spreadsheet_id = self._config.spreadsheet_id
        if not isinstance(spreadsheet_id, str) or not _SPREADSHEET_ID_RE.fullmatch(spreadsheet_id):
            return CopyOutcome(status="pending", code="invalid_sheet_config", message=COPY_PENDING_MESSAGE)
        try:
            tabs = _validate_tabs(self._config.tabs)
            for tab_name in tables:
                if tab_name not in _ALLOWED_TABS:
                    raise SheetCopyError("range_not_allowed")
            for tab in tabs:
                if tab not in tables or not tables[tab]:
                    raise SheetCopyError("missing_copy_data")
                validate_copy_range(_quote_tab(tab))
        except SheetCopyError as exc:
            code = str(exc) if _SAFE_CODE_RE.match(str(exc)) else "range_not_allowed"
            return CopyOutcome(status="not_updated", code=code, message=COPY_NOT_UPDATED_MESSAGE)

        from portfolio_dashboard.sheets_adapter import (
            _private_transport_diagnostics,
            _reject_constant,
        )

        # Step 1: read all requested copy tabs in one bounded GET.
        get_ranges = [_quote_tab(tab) for tab in tabs]
        for cell_range in get_ranges:
            validate_copy_range(cell_range)
        query = "&".join(f"ranges={quote(cell_range, safe='')}" for cell_range in get_ranges)
        base_url = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(spreadsheet_id, safe='')}"
        try:
            with _private_transport_diagnostics():
                response = self._session.get(
                    f"{base_url}?{query}",
                    params={"fields": _READ_FIELDS},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = response.status_code
                    if type(status) is not int:
                        return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
                    if status != 200:
                        return CopyOutcome(status="pending", code=_http_error_code(status), message=COPY_PENDING_MESSAGE)
                    payload = response.json(parse_float=Decimal, parse_constant=_reject_constant)
                finally:
                    response.close()
        except (TimeoutError, OSError):
            return CopyOutcome(status="pending", code="sheet_unavailable", message=COPY_PENDING_MESSAGE)
        except Exception:
            return CopyOutcome(status="pending", code="sheet_transport_error", message=COPY_PENDING_MESSAGE)

        if not isinstance(payload, Mapping) or not isinstance(payload.get("sheets"), list):
            return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)

        by_title: dict[str, Mapping[str, Any]] = {}
        for sheet_obj in payload["sheets"]:
            if not isinstance(sheet_obj, Mapping):
                return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
            props = sheet_obj.get("properties")
            title = props.get("title") if isinstance(props, Mapping) else None
            if not isinstance(title, str) or title not in _ALLOWED_TABS or title not in tabs:
                return CopyOutcome(status="not_updated", code="range_not_allowed", message=COPY_NOT_UPDATED_MESSAGE)
            if title in by_title:
                return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
            by_title[title] = sheet_obj

        if any(tab not in by_title for tab in tabs):
            return CopyOutcome(status="not_updated", code="missing_tab", message=COPY_NOT_UPDATED_MESSAGE)

        # Step 2: refuse before any write if any tab holds foreign content or is too small.
        clear_ranges: list[str] = []
        update_entries: list[dict[str, object]] = []
        row_counts: dict[str, int] = {}
        for tab in tabs:
            rows = tables[tab]
            row_count = len(rows)
            col_count = len(rows[0])
            allowed, grid_rows, grid_cols, max_row, max_col = _inspect_tab(by_title[tab])
            if not allowed:
                return CopyOutcome(status="not_updated", code="foreign_content", message=COPY_NOT_UPDATED_MESSAGE)
            if (grid_rows and row_count > grid_rows) or (grid_cols and col_count > grid_cols):
                return CopyOutcome(status="not_updated", code="tab_too_small", message=COPY_NOT_UPDATED_MESSAGE)
            clear_rows = max(grid_rows, max_row, row_count)
            clear_cols = max(grid_cols, max_col, col_count)
            clear_range = f"{_quote_tab(tab)}!A1:{_col_letter(clear_cols)}{clear_rows}"
            validate_copy_range(clear_range)
            clear_ranges.append(clear_range)

            update_range = f"{_quote_tab(tab)}!A1:{_col_letter(col_count)}{row_count}"
            validate_copy_range(update_range)
            # Ensure every cell leaves as a literal string so RAW never parses formulas.
            str_rows = [[cell if isinstance(cell, str) else str(cell) for cell in row] for row in rows]
            update_entries.append({
                "range": update_range,
                "majorDimension": "ROWS",
                "values": str_rows,
            })
            # Data rows exclude row 1 (marker) and row 2 (headers).
            row_counts[tab] = max(0, row_count - 2)

        # Step 3: clear all three tabs so fewer rows leave no stale data behind.
        try:
            with _private_transport_diagnostics():
                clear_response = self._session.post(
                    f"{base_url}/values:batchClear",
                    json={"ranges": clear_ranges},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = clear_response.status_code
                    if type(status) is not int:
                        return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
                    if status != 200:
                        return CopyOutcome(status="pending", code=_http_error_code(status), message=COPY_PENDING_MESSAGE)
                    clear_payload = clear_response.json(parse_float=Decimal, parse_constant=_reject_constant)
                finally:
                    clear_response.close()
        except Exception:
            return CopyOutcome(status="pending", code="sheet_clear_failed", message=COPY_PENDING_MESSAGE)

        if isinstance(clear_payload, Mapping) and isinstance(clear_payload.get("clearedRanges"), list):
            try:
                for cleared in clear_payload["clearedRanges"]:
                    validate_copy_range(cleared)
            except SheetCopyError:
                return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)

        # Step 4: write all values with valueInputOption="RAW".
        try:
            with _private_transport_diagnostics():
                write_response = self._session.post(
                    f"{base_url}/values:batchUpdate",
                    json={"valueInputOption": "RAW", "data": update_entries},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = write_response.status_code
                    if type(status) is not int:
                        return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
                    if status != 200:
                        return CopyOutcome(status="pending", code=_http_error_code(status), message=COPY_PENDING_MESSAGE)
                    write_payload = write_response.json(parse_float=Decimal, parse_constant=_reject_constant)
                finally:
                    write_response.close()
        except Exception:
            return CopyOutcome(status="pending", code="sheet_write_failed", message=COPY_PENDING_MESSAGE)

        responses = write_payload.get("responses") if isinstance(write_payload, Mapping) else None
        if not isinstance(responses, list) or len(responses) != len(update_entries):
            return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
        for tab, item in zip(tabs, responses, strict=True):
            updated_range = item.get("updatedRange") if isinstance(item, Mapping) else None
            try:
                if validate_copy_range(updated_range) != tab:
                    return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)
            except SheetCopyError:
                return CopyOutcome(status="pending", code="sheet_invalid_response", message=COPY_PENDING_MESSAGE)

        return CopyOutcome(
            status="updated",
            message=COPY_UPDATED_MESSAGE,
            copied_at=copied_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            row_counts=row_counts,
        )


def run_sheet_copy(
    journal_path: Path,
    environ: Mapping[str, str],
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    session_factory: Callable[..., Any],
) -> CopyOutcome:
    """Read the active database snapshot and update the three read-only Sheet copy tabs.

    :param journal_path: Private path of the active SQLite journal database.
    :param environ: Environment containing copy and separate writer settings.
    :param clock: Injected UTC clock for the row-1 copy timestamp.
    :param session_factory: Builds the separate write-scoped Sheets session.
    :return: Sanitized :class:`CopyOutcome`; never raises for DB, config or transport errors.
    """
    if not is_sheet_copy_enabled(environ):
        return CopyOutcome(status="skipped", code="copy_disabled", message=COPY_NOT_UPDATED_MESSAGE)
    source = environ.get("PORTFOLIO_SOURCE", "").strip() or SourceKind.GOOGLE_SHEETS
    if source != SourceKind.JOURNAL_DB:
        return CopyOutcome(status="skipped", code="source_not_journal_db", message=COPY_SKIPPED_INACTIVE_MESSAGE)
    try:
        config, writer_creds, reader_creds = load_sheet_copy_config(environ)
    except ConfigurationError:
        return CopyOutcome(status="pending", code="copy_misconfigured", message=COPY_PENDING_MESSAGE)
    if not config.enabled or writer_creds is None:
        return CopyOutcome(status="skipped", code="copy_disabled", message=COPY_NOT_UPDATED_MESSAGE)

    copied_at = clock().astimezone(UTC)
    try:
        tables = _read_copy_tables(journal_path, copied_at)
    except (JournalDbError, sqlite3.Error, ValueError, DecimalException, OSError):
        return CopyOutcome(status="pending", code="journal_unavailable", message=COPY_PENDING_MESSAGE)
    if tables is None:
        return CopyOutcome(status="skipped", code="journal_not_active", message=COPY_SKIPPED_INACTIVE_MESSAGE)

    try:
        session = session_factory(
            writer_creds, enabled=True, readonly_credentials_file=reader_creds,
        )
    except Exception:
        return CopyOutcome(status="pending", code="writer_credentials_invalid", message=COPY_PENDING_MESSAGE)
    with closing(session):
        return SheetCopyWriter(config, session).write(tables, copied_at=copied_at)
