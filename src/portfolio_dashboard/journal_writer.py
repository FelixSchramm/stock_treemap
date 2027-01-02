"""Opt-in server-side Sheets writer for journal and side-tab changes (#510).

Sits beside ``watchlist_writer.py`` and reuses its writer session scope,
credential-separation check, grid decoder, A1 helpers and HTTP hardening.
Dashboard readers remain strictly ``spreadsheets.readonly``.

Every change set performs a fresh value+formula read before mutating, checks
headers, allowlists and formula absence across all targeted cells, persists a
``geplant`` record in a private ``0600`` SQLite change log, issues one bounded
``RAW`` ``values:batchUpdate`` request (no ``values.append``) and verifies the
result via a fresh read-back. With a private tab layout (``journal_layout.py``)
the same checks apply, but the change set goes out as one atomic
``spreadsheets:batchUpdate`` so copied formulas and dates keep their type.
Lost responses are resolved on the next read:
all cells present -> ``geschrieben``, none -> safe to repeat (``geplant``),
some or diverged -> ``unklar`` with a German hint and no automatic repair.

Residual access note (see ``docs/JOURNAL_WRITER.md``): Google Sheets file
sharing grants workbook-wide write access via ``SHEETS_WRITE_SCOPE``. Tab,
column, formula and Depot quantity restrictions are enforced here in code.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import stat
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from urllib.parse import quote

from requests.exceptions import Timeout

from portfolio_dashboard.analysis_report_store import (
    _FORBIDDEN_CONTROL_RE,
    _HEX32_RE,
    _check_forbidden_location,
    _check_private_regular,
    _normalize_forbidden_roots,
)
from portfolio_dashboard.config import ConfigurationError, _required, _text
from portfolio_dashboard.journal_db.database import JournalDbError, sheet_write_slot
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_parser import SHEET_HEADERS, _normal_header
from portfolio_dashboard.sheet_tables import (
    _SERIAL_EPOCH,
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
)
from portfolio_dashboard.sheets_adapter import (
    _private_transport_diagnostics,
    _reject_constant,
    _timeout,
)
from portfolio_dashboard.watchlist_writer import (
    _READ_FIELDS,
    _SHA256_RE,
    _SPREADSHEET_ID_RE,
    SheetsWriterSession,
    _cell_at,
    _col_letter,
    _decode_tab_grid,
    _format_a1_range,
    _GridCell,
    _group_row_targets,
    _http_error_code,
    _parse_a1_range,
    _quote_sheet_title,
    _same_credentials_file,
)

JOURNAL_CHANGE_LOG_FILENAME = "journal_change_log.sqlite3"
JOURNAL_CHANGE_LOG_APP_ID = 0x4A524E4C  # "JRNL"
JOURNAL_CHANGE_LOG_SCHEMA_VERSION = 1
_WORKBOOK_HASH_DOMAIN = "journal-workbook-v1"
_MAX_SERIAL_DAY = 99_999
_MAX_EXACT_JSON_INT = 2**53
_MAX_TOOL_LEN = 120
_MAX_TEXT_LEN = 500
_MAX_FORMULA_LEN = 2_000
_MAX_ROWS_PER_CHANGE_SET = 500
DEPOT_MIN_INSERT_ROW = 10
DEPOT_FORBIDDEN_COLUMNS = frozenset({"anzahl"})
DEPOT_ALLOWED_INVESTED_COLUMNS = frozenset({"investiert", "investiert (eur)"})
# Sheets returns the function name and separator of the workbook locale.
_DATE_FORMULA_RE = re.compile(
    r"=\s*(?:DATE|DATUM)\s*\(\s*([0-9]{4})\s*[;,]\s*([0-9]{1,2})\s*[;,]\s*([0-9]{1,2})\s*\)\s*",
    re.IGNORECASE,
)
_READ_FIELDS_WITH_SHEET_ID = (
    "sheets(properties(sheetId,title),"
    "data(startRow,startColumn,rowData(values("
    "userEnteredValue,effectiveValue,effectiveFormat/numberFormat/type))))"
)

_DDL_JOURNAL_CHANGES = (
    "CREATE TABLE journal_changes ("
    "change_id TEXT PRIMARY KEY "
    "CHECK (length(change_id) = 32 AND change_id NOT GLOB '*[^0-9a-f]*'), "
    "created_at TEXT NOT NULL CHECK (length(created_at) > 0), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "tool TEXT NOT NULL CHECK (length(tool) > 0 AND length(tool) <= 120), "
    "spreadsheet_id_hash TEXT NOT NULL "
    "CHECK (length(spreadsheet_id_hash) = 64 AND spreadsheet_id_hash NOT GLOB '*[^0-9a-f]*'), "
    "cells_before_json TEXT NOT NULL CHECK (json_valid(cells_before_json)), "
    "cells_after_json TEXT NOT NULL CHECK (json_valid(cells_after_json)), "
    "state TEXT NOT NULL CHECK (state IN ('geplant', 'geschrieben', 'unklar')), "
    "hint TEXT NOT NULL DEFAULT '')"
)
_CHANGE_LOG_SCHEMA = [("table", "journal_changes", _DDL_JOURNAL_CHANGES)]

_MESSAGES = {
    "writer_disabled": "Journal-Schreibzugriff ist deaktiviert.",
    "change_log_required": "Privates Änderungsprotokoll ist für Schreibvorgänge erforderlich.",
    "change_log_error": "Privates Änderungsprotokoll konnte nicht aktualisiert werden.",
    "missing_grant": "Schreibfreigabe fehlt.",
    "invalid_grant": "Schreibfreigabe ist ungültig.",
    "owner_mismatch": "Schreibfreigabe gehört nicht zum konfigurierten Besitzer.",
    "wrong_workbook": "Schreibfreigabe passt nicht zur konfigurierten Arbeitsmappe.",
    "grant_mismatch": "Schreibfreigabe passt nicht zu Auftrag oder Werkzeug.",
    "change_id_conflict": (
        "Diese Änderungs-ID ist bereits für einen anderen Änderungssatz belegt."
    ),
    "invalid_request": "Ungültige Journal-Schreibanfrage.",
    "invalid_cell_value": "Ungültiger Zellwert in der Schreibanfrage.",
    "tab_not_configured": "Tabellenblatt ist für den Journal-Schreiber nicht konfiguriert.",
    "forbidden_column": "Zielspalte ist für dieses Tabellenblatt nicht freigegeben.",
    "depot_insert_forbidden": "Neue Zeilen im Depot-Blatt sind nicht erlaubt.",
    "row_out_of_bounds": "Zielzeile liegt außerhalb des erlaubten Bereichs.",
    "unexpected_tab": "Unerwartetes oder fehlendes Tabellenblatt in der Antwort.",
    "changed_headers": "Tabellenüberschriften wurden geändert oder sind ungültig.",
    "formula_in_target": (
        "Eine Zielzelle oder Zielzeile enthält eine Formel; der gesamte Änderungssatz "
        "wurde gestoppt."
    ),
    "row_not_empty": (
        "Die Zielzeile für einen neuen Eintrag ist nicht leer; nichts wurde geschrieben."
    ),
    "cell_error_in_target": (
        "Eine Zielzelle enthält einen Sheet-Fehler; nichts wurde geschrieben."
    ),
    "before_mismatch": (
        "Der aktuelle Zellinhalt weicht vom erwarteten Vorher-Stand ab; nichts wurde geschrieben."
    ),
    "sheet_timeout": "Sheet-Anfrage hat das Zeitlimit überschritten.",
    "sheet_transport_error": "Sheet-Anfrage konnte nicht abgeschlossen werden.",
    "sheet_invalid_response": "Sheet-Antwort konnte nicht ausgewertet werden.",
    "sheet_authentication_failed": "Sheet-Identität wurde nicht akzeptiert.",
    "sheet_permission_denied": "Sheet-Berechtigung wurde verweigert.",
    "sheet_source_unavailable": "Konfigurierte Sheet-Quelle ist nicht verfügbar.",
    "sheet_range_unavailable": "Ein angeforderter Sheet-Bereich ist nicht verfügbar.",
    "sheet_rate_limited": "Sheet-Abruflimit wurde erreicht.",
    "sheet_unavailable": "Sheet-Dienst ist vorübergehend nicht verfügbar.",
    "sheet_http_error": "Sheet-Anfrage ist fehlgeschlagen.",
    "written": "Änderungssatz wurde geschrieben und per Rücklesung bestätigt.",
    "already_written": "Änderungssatz ist bereits vollständig im Sheet vorhanden.",
    "safe_to_repeat": (
        "Keine der Zielzellen wurde geschrieben; die Änderung ist sicher wiederholbar."
    ),
    "rejected_before_write": (
        "Schreibvorgang wurde vom Sheet vor der Übernahme abgelehnt; Wiederholung möglich."
    ),
    "write_outcome_unknown": (
        "Antwort auf den Schreibvorgang ist unklar oder verloren gegangen; vor einer "
        "Wiederholung bitte abgleichen. Keine automatische Reparatur."
    ),
    "write_response_mismatch": (
        "Schreibantwort stimmt nicht mit den Zielbereichen überein; Ergebnis unklar. "
        "Keine automatische Reparatur."
    ),
    "journal_db_write_guard": (
        "Das Sheet ist gesperrt. Die Journaldatenbank ist aktiv oder ihre Aktiv-Markierung konnte nicht geprüft werden."
    ),
    "readback_failed": (
        "Rückleseprüfung nach dem Schreiben fehlgeschlagen; Ergebnis unklar. "
        "Keine automatische Reparatur."
    ),
    "partial_write_unknown": (
        "Nur ein Teil der Änderungen ist im Sheet vorhanden; bitte manuell prüfen. "
        "Keine automatische Reparatur."
    ),
    "diverged_unknown": (
        "Zielzellen weichen vom erwarteten Vorher- und Nachher-Stand ab oder enthalten "
        "eine Formel; bitte manuell prüfen. Keine automatische Reparatur."
    ),
    "formula_not_preserved": (
        "Eine vorhandene Formel in einer betroffenen Zeile wurde verändert; bitte manuell "
        "prüfen. Keine automatische Reparatur."
    ),
    "change_not_found": "Änderungs-ID ist im Protokoll nicht vorhanden.",
    "formula_source_mismatch": (
        "Eine kopierte Formel stimmt nicht mit der Zeile darüber überein; "
        "nichts wurde geschrieben."
    ),
}

_LOG_ERRORS = {
    "path": "Privates Änderungsprotokoll benötigt ein eigenes absolutes Verzeichnis.",
    "permissions": (
        "Privates Änderungsprotokoll verweigert: Verzeichnis 0700 und Datei 0600 "
        "ohne Symlinks erforderlich."
    ),
    "incompatible": "Änderungsprotokoll-Datenbank hat ein inkompatibles Schema.",
    "corrupt": "Änderungsprotokoll-Datenbank ist beschädigt.",
    "conflict": "Änderungs-ID ist im Änderungsprotokoll bereits vorhanden.",
    "invalid_input": "Ungültige Eingabe für das Änderungsprotokoll.",
    "busy": "Änderungsprotokoll ist gesperrt.",
}


class JournalChangeLogError(ValueError):
    """Neutral error raised by the private SQLite journal change log."""

    def __init__(self, code: str) -> None:
        """:param code: Stable error code from ``_LOG_ERRORS``."""
        self.code = code
        super().__init__(_LOG_ERRORS[code])


class JournalTabRole(StrEnum):
    """Fixed set of tabs allowed for the journal writer."""

    TRANSACTIONS = "Transaktionen"
    PURCHASES = "Käufe"
    SALES = "Verkäufe"
    DEPOT = "Depot"
    INSTRUMENTS = "Instrumente"
    MANUAL_PRICES = "Kurse_manuell"
    WATCHLIST = "Watchlist"


class JournalChangeState(StrEnum):
    """Persisted lifecycle states in the private SQLite change log."""

    PLANNED = "geplant"
    WRITTEN = "geschrieben"
    UNKNOWN = "unklar"


class JournalWriteStatus(StrEnum):
    """Distinct outcome categories returned by ``apply`` and ``reconcile``."""

    WRITTEN = "written"
    ALREADY_WRITTEN = "already_written"
    SAFE_TO_REPEAT = "safe_to_repeat"
    REFUSED = "refused"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"


class CellKind(StrEnum):
    """Explicit cell type tags preserving numbers, dates, literal text and copied formulas."""

    EMPTY = "empty"
    TEXT = "text"
    NUMBER = "number"
    DATE = "date"
    FORMULA = "formula"


class RowWriteMode(StrEnum):
    """Whether a row change appends into a verified empty row or updates cells."""

    APPEND_EMPTY = "append_empty"
    UPDATE_EXISTING = "update_existing"


def _compute_workbook_hash(spreadsheet_id: str) -> str:
    """Return a domain-separated SHA-256 digest of ``spreadsheet_id``."""
    payload = f"{_WORKBOOK_HASH_DOMAIN}\0{spreadsheet_id}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_tool_name(value: object) -> str | None:
    """Validate a short non-empty tool identifier without control characters."""
    if type(value) is not str:
        return None
    if (
        not value
        or value != value.strip()
        or len(value) > _MAX_TOOL_LEN
        or _FORBIDDEN_CONTROL_RE.search(value)
    ):
        return None
    return value


def _validate_utc(value: object) -> str:
    """Validate an aware UTC timestamp and format it as ISO-8601."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise JournalChangeLogError("invalid_input")
    return value.astimezone(UTC).isoformat()


def _validate_opaque_id(value: object) -> str:
    """Validate a 32-character lowercase hex identifier."""
    if type(value) is not str or not _HEX32_RE.fullmatch(value):
        raise JournalChangeLogError("invalid_input")
    return value


def date_to_serial(day: date) -> int:
    """Convert a plain calendar date to a Google Sheets serial day number.

    :param day: Calendar date (``datetime`` is rejected).
    :return: Positive integer serial number using the 1899-12-30 epoch.
    """
    if type(day) is not date:
        raise ValueError("date value must be a plain datetime.date")
    serial = (day - _SERIAL_EPOCH).days
    if not 1 <= serial <= _MAX_SERIAL_DAY:
        raise ValueError("date outside supported Sheets serial range")
    return serial


def _decimal_to_json_number(value: Decimal) -> int | float:
    """Convert a finite ``Decimal`` to a JSON number without silent rounding."""
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError("number must be a finite Decimal")
    if value == value.to_integral_value():
        as_int = int(value)
        if abs(as_int) <= _MAX_EXACT_JSON_INT:
            return as_int
        raise ValueError("integer magnitude exceeds exact JSON number range")
    as_float = float(value)
    if not math.isfinite(as_float) or Decimal(str(as_float)) != value:
        raise ValueError("decimal cannot be represented exactly as a Sheets number")
    return as_float


@dataclass(frozen=True, slots=True)
class JournalCellValue:
    """Typed cell value preventing coercion between text, numbers, dates and formulas."""

    kind: CellKind
    text: str | None = None
    number: Decimal | None = None
    day: date | None = None
    formula: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CellKind):
            raise ValueError("invalid cell kind")
        if self.kind is CellKind.EMPTY:
            if (
                self.text is not None
                or self.number is not None
                or self.day is not None
                or self.formula is not None
            ):
                raise ValueError("empty cell must not carry a value")
        elif self.kind is CellKind.TEXT:
            if (
                type(self.text) is not str
                or not self.text
                or self.text != self.text.strip()
                or len(self.text) > _MAX_TEXT_LEN
                or _FORBIDDEN_CONTROL_RE.search(self.text)
                or self.number is not None
                or self.day is not None
                or self.formula is not None
            ):
                raise ValueError("invalid text cell value")
        elif self.kind is CellKind.NUMBER:
            if self.text is not None or self.day is not None or self.formula is not None:
                raise ValueError("number cell must not carry text, date or formula")
            _decimal_to_json_number(self.number)  # type: ignore[arg-type]
        elif self.kind is CellKind.DATE:
            if self.text is not None or self.number is not None or self.formula is not None:
                raise ValueError("date cell must not carry text, number or formula")
            date_to_serial(self.day)  # type: ignore[arg-type]
        elif self.kind is CellKind.FORMULA:
            if (
                type(self.formula) is not str
                or not self.formula.startswith("=")
                or len(self.formula) < 2
                or len(self.formula) > _MAX_FORMULA_LEN
                or _FORBIDDEN_CONTROL_RE.search(self.formula)
                or self.text is not None
                or self.number is not None
                or self.day is not None
            ):
                raise ValueError("invalid formula cell value")

    @classmethod
    def empty(cls) -> JournalCellValue:
        """Return an empty cell value."""
        return cls(CellKind.EMPTY)

    @classmethod
    def from_text(cls, value: str) -> JournalCellValue:
        """Return a literal text cell value (leading ``=`` stays literal text)."""
        return cls(CellKind.TEXT, text=value)

    @classmethod
    def from_number(cls, value: int | Decimal) -> JournalCellValue:
        """Return an exact numeric cell value; ``bool`` and ``float`` are rejected."""
        if type(value) is int:
            return cls(CellKind.NUMBER, number=Decimal(value))
        if type(value) is Decimal:
            return cls(CellKind.NUMBER, number=value)
        raise ValueError("number cell requires int or Decimal")

    @classmethod
    def from_date(cls, value: date) -> JournalCellValue:
        """Return a Sheet date cell value stored as its serial day number."""
        return cls(CellKind.DATE, day=value)

    @classmethod
    def from_formula(cls, formula: str) -> JournalCellValue:
        """Return an adapted formula cell value for ``updateCells`` only."""
        return cls(CellKind.FORMULA, formula=formula)

    def to_sheets_value(self) -> str | int | float:
        """Encode this literal value for a ``RAW`` ``values:batchUpdate`` request."""
        if self.kind is CellKind.EMPTY:
            return ""
        if self.kind is CellKind.TEXT:
            assert self.text is not None
            return self.text
        if self.kind is CellKind.NUMBER:
            assert self.number is not None
            return _decimal_to_json_number(self.number)
        if self.kind is CellKind.FORMULA:
            raise ValueError("formula cell cannot be encoded as a RAW value")
        assert self.day is not None
        return date_to_serial(self.day)

    def to_user_entered_value(self) -> dict[str, object]:
        """Encode this typed cell for ``spreadsheets:batchUpdate`` ``updateCells``."""
        if self.kind is CellKind.EMPTY:
            return {}
        if self.kind is CellKind.TEXT:
            assert self.text is not None
            return {"stringValue": self.text}
        if self.kind is CellKind.NUMBER:
            assert self.number is not None
            return {"numberValue": _decimal_to_json_number(self.number)}
        if self.kind is CellKind.DATE:
            assert self.day is not None
            return {"numberValue": date_to_serial(self.day)}
        assert self.formula is not None
        return {"formulaValue": self.formula}

    def to_log_dict(self) -> dict[str, object]:
        """Serialize this typed value losslessly for the SQLite change log."""
        if self.kind is CellKind.EMPTY:
            return {"type": CellKind.EMPTY.value}
        if self.kind is CellKind.TEXT:
            assert self.text is not None
            return {"type": CellKind.TEXT.value, "value": self.text}
        if self.kind is CellKind.NUMBER:
            assert self.number is not None
            return {"type": CellKind.NUMBER.value, "value": str(self.number)}
        if self.kind is CellKind.FORMULA:
            assert self.formula is not None
            return {"type": CellKind.FORMULA.value, "value": self.formula}
        assert self.day is not None
        return {
            "type": CellKind.DATE.value,
            "value": self.day.isoformat(),
            "serial": date_to_serial(self.day),
        }

    @classmethod
    def from_log_dict(cls, raw: object) -> JournalCellValue:
        """Restore a typed value strictly from its SQLite JSON representation."""
        if not isinstance(raw, dict):
            raise JournalChangeLogError("corrupt")
        kind = raw.get("type")
        if kind == CellKind.EMPTY.value and set(raw) == {"type"}:
            return cls.empty()
        if kind == CellKind.TEXT.value and set(raw) == {"type", "value"}:
            val = raw["value"]
            if type(val) is not str:
                raise JournalChangeLogError("corrupt")
            try:
                return cls.from_text(val)
            except ValueError:
                raise JournalChangeLogError("corrupt") from None
        if kind == CellKind.NUMBER.value and set(raw) == {"type", "value"}:
            val = raw["value"]
            if type(val) is not str:
                raise JournalChangeLogError("corrupt")
            try:
                return cls.from_number(Decimal(val))
            except (InvalidOperation, ValueError):
                raise JournalChangeLogError("corrupt") from None
        if kind == CellKind.DATE.value and set(raw) == {"type", "value", "serial"}:
            val, serial = raw["value"], raw["serial"]
            if type(val) is not str or type(serial) is not int:
                raise JournalChangeLogError("corrupt")
            try:
                parsed = date.fromisoformat(val)
                if date_to_serial(parsed) != serial:
                    raise ValueError("serial mismatch")
                return cls.from_date(parsed)
            except ValueError:
                raise JournalChangeLogError("corrupt") from None
        if kind == CellKind.FORMULA.value and set(raw) == {"type", "value"}:
            val = raw["value"]
            if type(val) is not str:
                raise JournalChangeLogError("corrupt")
            try:
                return cls.from_formula(val)
            except ValueError:
                raise JournalChangeLogError("corrupt") from None
        raise JournalChangeLogError("corrupt")

    def same_value(self, other: JournalCellValue) -> bool:
        """Return True when two typed values represent the exact same Sheet value."""
        if self.kind is not other.kind:
            return False
        if self.kind is CellKind.EMPTY:
            return True
        if self.kind is CellKind.TEXT:
            return self.text == other.text
        if self.kind is CellKind.NUMBER:
            assert self.number is not None and other.number is not None
            return self.number == other.number
        if self.kind is CellKind.FORMULA:
            return self.formula == other.formula
        return self.day == other.day

    def matches_cell(self, cell: _GridCell) -> bool:
        """Return True when a live ``CellData`` cell strictly matches this value."""
        if self.kind is CellKind.FORMULA:
            return cell.formula == self.formula
        if cell.formula is not None or cell.is_error:
            return False
        if self.kind is CellKind.EMPTY:
            return cell.is_completely_empty or (
                cell.entered_string == "" and cell.effective in (None, "")
            )
        if self.kind is CellKind.TEXT:
            assert self.text is not None
            return cell.entered_string == self.text and cell.effective == self.text
        if self.kind is CellKind.NUMBER:
            assert self.number is not None
            if (
                not cell.entered_present
                or cell.entered_string is not None
                or type(cell.effective) not in (int, Decimal)
            ):
                return False
            return Decimal(cell.effective) == self.number
        assert self.day is not None
        expected_serial = date_to_serial(self.day)
        if (
            not cell.entered_present
            or cell.entered_string is not None
            or type(cell.effective) not in (int, Decimal)
        ):
            return False
        return cell.effective == expected_serial


@dataclass(frozen=True, slots=True)
class TabPolicy:
    """Header schema and column write allowlist for one allowed journal/side tab.

    The fields after ``allow_row_update`` are set only by a private tab layout:
    ``title`` replaces the role name as sheet title, ``header_row`` is the complete
    first row in order, ``field_headers`` maps planner fields to sheet headers,
    ``formula_columns`` take the formula of the row above in a new row, and
    ``date_columns`` accept ``=DATE(y;m;d)`` as a date.
    """

    role: JournalTabRole
    expected_headers: tuple[str, ...] = field(repr=False)
    writable_columns: frozenset[str] = field(repr=False)
    max_rows: int
    column_count: int
    allow_row_append: bool
    allow_row_update: bool = True
    title: str | None = field(default=None, repr=False)
    header_row: tuple[str, ...] = field(default=(), repr=False)
    field_headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    formula_columns: frozenset[str] = field(default=frozenset(), repr=False)
    date_columns: frozenset[str] = field(default=frozenset(), repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.role, JournalTabRole):
            raise ConfigurationError("Konfiguration ungültig: Journal-Tabrolle.")
        if (
            type(self.column_count) is not int
            or not 1 <= self.column_count <= 26
            or type(self.max_rows) is not int
            or not 2 <= self.max_rows <= 20_000
            or type(self.allow_row_append) is not bool
            or type(self.allow_row_update) is not bool
        ):
            raise ConfigurationError("Konfiguration ungültig: Journal-Tabgrenzen.")
        if (
            not isinstance(self.expected_headers, tuple)
            or not self.expected_headers
            or len(self.expected_headers) > self.column_count
        ):
            raise ConfigurationError("Konfiguration ungültig: Journal-Tabüberschriften.")
        normalized_headers: list[str] = []
        for header in self.expected_headers:
            if type(header) is not str or not header.strip() or _FORBIDDEN_CONTROL_RE.search(header):
                raise ConfigurationError("Konfiguration ungültig: Journal-Tabüberschriften.")
            normalized_headers.append(_normal_header(header))
        if len(set(normalized_headers)) != len(normalized_headers):
            raise ConfigurationError("Konfiguration ungültig: Journal-Tabüberschriften.")
        if not isinstance(self.writable_columns, frozenset) or not self.writable_columns:
            raise ConfigurationError("Konfiguration ungültig: Journal-Schreibspalten.")
        normalized_writable: set[str] = set()
        header_set = set(normalized_headers)
        for col in self.writable_columns:
            if type(col) is not str or not col.strip() or _FORBIDDEN_CONTROL_RE.search(col):
                raise ConfigurationError("Konfiguration ungültig: Journal-Schreibspalten.")
            norm = _normal_header(col)
            if norm not in header_set:
                raise ConfigurationError("Konfiguration ungültig: Journal-Schreibspalten.")
            normalized_writable.add(norm)
        formulas = self.normalized_formula_columns()
        if (
            not formulas <= header_set
            or formulas & normalized_writable
            or not {_normal_header(col) for col in self.date_columns} <= header_set
            or not {_normal_header(col) for col in self.field_headers.values()} <= header_set
        ):
            raise ConfigurationError("Konfiguration ungültig: Journal-Spaltenzuordnung.")
        if self.role is JournalTabRole.DEPOT:
            if self.allow_row_append or formulas:
                raise ConfigurationError("Konfiguration ungültig: Depot-Zeileneinfügung.")
            if normalized_writable & DEPOT_FORBIDDEN_COLUMNS:
                raise ConfigurationError("Konfiguration ungültig: Depot-Anzahl ist gesperrt.")
            if len(normalized_writable) != 1 or not (
                normalized_writable <= DEPOT_ALLOWED_INVESTED_COLUMNS
            ):
                raise ConfigurationError(
                    "Konfiguration ungültig: Depot erlaubt nur die Spalte Investiert."
                )

    @property
    def range_a1(self) -> str:
        """Return the bounded A1 read range covering all configured tab columns."""
        return _format_a1_range(self.sheet_title, 0, 1, self.column_count - 1, self.max_rows)

    @property
    def sheet_title(self) -> str:
        """Return the tab title in the workbook (the role name unless a layout renames it)."""
        return self.role.value if self.title is None else self.title

    def normalized_writable_columns(self) -> frozenset[str]:
        """Return normalized lowercase column headers allowed for writes."""
        return frozenset(_normal_header(col) for col in self.writable_columns)

    def normalized_formula_columns(self) -> frozenset[str]:
        """Return normalized headers of columns that take the formula of the row above."""
        return frozenset(_normal_header(col) for col in self.formula_columns)


TRANSACTIONS_TAB_POLICY = TabPolicy(
    role=JournalTabRole.TRANSACTIONS,
    expected_headers=TRANSACTION_COLUMNS,
    writable_columns=frozenset(TRANSACTION_COLUMNS),
    max_rows=10_000,
    column_count=len(TRANSACTION_COLUMNS),
    allow_row_append=True,
    allow_row_update=True,
)
DEPOT_TAB_POLICY = TabPolicy(
    role=JournalTabRole.DEPOT,
    expected_headers=SHEET_HEADERS,
    writable_columns=frozenset({"Investiert (EUR)"}),
    max_rows=2_000,
    column_count=len(SHEET_HEADERS),
    allow_row_append=False,
    allow_row_update=True,
)


INSTRUMENTS_TAB_POLICY = TabPolicy(
    role=JournalTabRole.INSTRUMENTS,
    expected_headers=INSTRUMENT_COLUMNS,
    writable_columns=frozenset(
        col for col in INSTRUMENT_COLUMNS if col not in {"geprueft", "basiswert_isin"}
    ),
    max_rows=2_000,
    column_count=len(INSTRUMENT_COLUMNS),
    allow_row_append=True,
    allow_row_update=False,
)
MANUAL_PRICES_TAB_POLICY = TabPolicy(
    role=JournalTabRole.MANUAL_PRICES,
    expected_headers=PRICE_COLUMNS,
    writable_columns=frozenset(PRICE_COLUMNS),
    max_rows=2_000,
    column_count=len(PRICE_COLUMNS),
    allow_row_append=True,
    allow_row_update=False,
)


def _default_tab_policies() -> Mapping[JournalTabRole, TabPolicy]:
    """Return built-in policies for tabs whose schemas are defined in this repository."""
    return MappingProxyType({
        JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
        JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
        JournalTabRole.INSTRUMENTS: INSTRUMENTS_TAB_POLICY,
        JournalTabRole.MANUAL_PRICES: MANUAL_PRICES_TAB_POLICY,
    })


@dataclass(frozen=True, slots=True)
class JournalWriterConfig:
    """Server-side configuration binding the journal writer to one workbook and tab map."""

    enabled: bool = False
    spreadsheet_id: str | None = field(default=None, repr=False)
    expected_owner_ref: str | None = field(default=None, repr=False)
    tab_policies: Mapping[JournalTabRole, TabPolicy] = field(
        default_factory=_default_tab_policies
    )
    timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ConfigurationError("Konfiguration ungültig: Journal-Schreibschalter.")
        object.__setattr__(self, "timeout_seconds", _timeout(self.timeout_seconds))
        if self.expected_owner_ref is not None and (
            not isinstance(self.expected_owner_ref, str)
            or not _SHA256_RE.fullmatch(self.expected_owner_ref)
        ):
            raise ConfigurationError("Konfiguration ungültig: Besitzerbindung.")
        if not isinstance(self.tab_policies, Mapping):
            raise ConfigurationError("Konfiguration ungültig: Journal-Tabrichtlinien.")
        copied: dict[JournalTabRole, TabPolicy] = {}
        for role, policy in self.tab_policies.items():
            if not isinstance(role, JournalTabRole) or not isinstance(policy, TabPolicy):
                raise ConfigurationError("Konfiguration ungültig: Journal-Tabrichtlinien.")
            if policy.role is not role:
                raise ConfigurationError("Konfiguration ungültig: Journal-Tabrichtlinien.")
            copied[role] = policy
        object.__setattr__(self, "tab_policies", MappingProxyType(copied))
        if not self.enabled:
            return
        if not isinstance(self.spreadsheet_id, str) or not _SPREADSHEET_ID_RE.fullmatch(
            self.spreadsheet_id
        ):
            raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_SHEET_ID.")

    @property
    def has_layout(self) -> bool:
        """Return True when the tab policies come from a private tab layout."""
        return any(
            policy.field_headers or policy.formula_columns
            for policy in self.tab_policies.values()
        )


def load_journal_writer_config(
    environ: Mapping[str, str],
    *,
    tab_policies: Mapping[JournalTabRole, TabPolicy] | None = None,
) -> JournalWriterConfig:
    """Load opt-in journal writer configuration from process environment variables.

    Stays disabled unless ``JOURNAL_WRITES_ENABLED=1`` is explicitly set. Reuses
    ``WATCHLIST_WRITER_CREDENTIALS_FILE`` / ``WATCHLIST_WRITER_SHEET_ID`` when
    dedicated ``JOURNAL_WRITER_*`` settings are absent, and always refuses reuse
    of ``PORTFOLIO_SHEETS_CREDENTIALS_FILE``.

    :param environ: Environment mapping to read.
    :param tab_policies: Optional explicit tab policies (defaults to repository schemas).
    :return: Immutable :class:`JournalWriterConfig`.
    :raises ConfigurationError: On missing, conflicting or unsafe active settings.
    """
    policies = _default_tab_policies() if tab_policies is None else tab_policies
    if _text(environ, "JOURNAL_WRITES_ENABLED") != "1":
        return JournalWriterConfig(enabled=False, tab_policies=policies)

    sheet_id = _required(environ, "PORTFOLIO_SHEET_ID")
    writer_sheet_id = _text(environ, "JOURNAL_WRITER_SHEET_ID") or _text(
        environ, "WATCHLIST_WRITER_SHEET_ID"
    )
    if not writer_sheet_id or writer_sheet_id.startswith("<") or writer_sheet_id == "CHANGE_ME":
        raise ConfigurationError("Produktivkonfiguration fehlt: JOURNAL_WRITER_SHEET_ID.")
    if not _SPREADSHEET_ID_RE.fullmatch(sheet_id):
        raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_SHEET_ID.")
    if not _SPREADSHEET_ID_RE.fullmatch(writer_sheet_id) or not hmac.compare_digest(
        sheet_id, writer_sheet_id
    ):
        raise ConfigurationError("Konfiguration ungültig: JOURNAL_WRITER_SHEET_ID.")

    writer_creds = _text(environ, "JOURNAL_WRITER_CREDENTIALS_FILE") or _text(
        environ, "WATCHLIST_WRITER_CREDENTIALS_FILE"
    )
    if not writer_creds or writer_creds.startswith("<") or writer_creds == "CHANGE_ME":
        raise ConfigurationError("Produktivkonfiguration fehlt: JOURNAL_WRITER_CREDENTIALS_FILE.")
    reader_creds = _text(environ, "PORTFOLIO_SHEETS_CREDENTIALS_FILE")
    if reader_creds and _same_credentials_file(writer_creds, reader_creds):
        raise ConfigurationError("Konfiguration ungültig: JOURNAL_WRITER_CREDENTIALS_FILE.")

    issuer = _text(environ, "REPORTS_OIDC_ISSUER")
    subject = _text(environ, "REPORTS_OIDC_OWNER_SUBJECT")
    if bool(issuer) != bool(subject):
        raise ConfigurationError("Konfiguration ungültig: REPORTS_OIDC_OWNER_SUBJECT.")
    expected_owner_ref = compute_owner_ref(issuer, subject) if issuer and subject else None

    return JournalWriterConfig(
        enabled=True,
        spreadsheet_id=sheet_id,
        expected_owner_ref=expected_owner_ref,
        tab_policies=policies,
    )


@dataclass(frozen=True, slots=True)
class JournalWriteGrant:
    """Server-side authorization binding one journal operation to owner, workbook and tool."""

    owner_ref: str = field(repr=False)
    spreadsheet_id: str = field(repr=False)
    change_id: str
    tool: str
    granted_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class RowChange:
    """One bounded row append or cell update targeting an allowlisted tab."""

    tab: JournalTabRole
    row: int
    mode: RowWriteMode
    after: Mapping[str, JournalCellValue]
    before: Mapping[str, JournalCellValue] = field(default_factory=dict)

    def __repr__(self) -> str:
        return (
            f"RowChange(tab={self.tab!r}, row={self.row!r}, "
            f"mode={self.mode!r}, columns={len(self.after)})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class DepotRowInsert:
    """Guarded row insertion inside the ``Depot`` position block (never rows 2..9)."""

    insert_row: int
    neighbour_row: int
    block_first_row: int
    block_last_row: int
    after: Mapping[str, JournalCellValue]
    expected_neighbour_formulas: Mapping[str, str] = field(default_factory=dict)
    expected_sum_rows: tuple[tuple[int, Mapping[str, str]], ...] = ()

    def __repr__(self) -> str:
        return (
            f"DepotRowInsert(insert_row={self.insert_row!r}, "
            f"neighbour_row={self.neighbour_row!r}, columns={len(self.after)})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class JournalWriteRequest:
    """Client-safe journal change set excluding workbook IDs, raw ranges and credentials."""

    change_id: str
    tool: str
    rows: tuple[RowChange, ...]

    def __repr__(self) -> str:
        return (
            f"JournalWriteRequest(change_id={self.change_id!r}, "
            f"tool={self.tool!r}, rows={len(self.rows)})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class LoggedCell:
    """One cell entry persisted in ``cells_before_json`` / ``cells_after_json``."""

    tab: JournalTabRole
    row: int
    column: str
    col_index: int
    range_a1: str
    value: JournalCellValue

    def to_log_dict(self) -> dict[str, object]:
        """Serialize this cell entry for SQLite storage."""
        return {
            "tab": self.tab.value,
            "row": self.row,
            "column": self.column,
            "col_index": self.col_index,
            "range": self.range_a1,
            "value": self.value.to_log_dict(),
        }

    @classmethod
    def from_log_dict(cls, raw: object) -> LoggedCell:
        """Restore a cell entry strictly from SQLite JSON."""
        if not isinstance(raw, dict):
            raise JournalChangeLogError("corrupt")
        if set(raw) != {"tab", "row", "column", "col_index", "range", "value"}:
            raise JournalChangeLogError("corrupt")
        tab_raw, row, col, col_idx, range_a1, value_raw = (
            raw["tab"],
            raw["row"],
            raw["column"],
            raw["col_index"],
            raw["range"],
            raw["value"],
        )
        try:
            tab = JournalTabRole(tab_raw)
        except ValueError:
            raise JournalChangeLogError("corrupt") from None
        if (
            type(row) is not int
            or row < 2
            or type(col) is not str
            or not col
            or type(col_idx) is not int
            or not 0 <= col_idx < 26
            or _parse_a1_range(range_a1) is None
        ):
            raise JournalChangeLogError("corrupt")
        return cls(
            tab=tab,
            row=row,
            column=col,
            col_index=col_idx,
            range_a1=range_a1,
            value=JournalCellValue.from_log_dict(value_raw),
        )

    def same_cell(self, other: LoggedCell) -> bool:
        """Return True when target location and typed value match exactly."""
        return (
            self.tab is other.tab
            and self.row == other.row
            and _normal_header(self.column) == _normal_header(other.column)
            and self.col_index == other.col_index
            and self.range_a1 == other.range_a1
            and self.value.same_value(other.value)
        )


@dataclass(frozen=True, slots=True, repr=False)
class JournalChangeRecord:
    """Persisted audit record for one journal write attempt."""

    change_id: str
    created_at: datetime
    updated_at: datetime
    tool: str
    spreadsheet_id_hash: str
    cells_before: tuple[LoggedCell, ...]
    cells_after: tuple[LoggedCell, ...]
    state: JournalChangeState
    hint: str = ""

    def __repr__(self) -> str:
        return (
            f"JournalChangeRecord(change_id={self.change_id!r}, "
            f"tool={self.tool!r}, state={self.state.value!r}, cells={len(self.cells_after)})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class JournalWriteResult:
    """Structured outcome of a guarded journal write or reconciliation read."""

    status: JournalWriteStatus
    reason: str
    message: str
    change_id: str | None = None
    state: JournalChangeState | None = None
    written_ranges: tuple[str, ...] = ()
    safe_to_repeat: bool = False
    retryable: bool = False

    def __repr__(self) -> str:
        return (
            f"JournalWriteResult(status={self.status.value!r}, "
            f"reason={self.reason!r}, state={self.state.value if self.state else None!r}, "
            f"safe_to_repeat={self.safe_to_repeat!r})"
        )


def _encode_cells(cells: Sequence[LoggedCell]) -> str:
    """Serialize logged cells deterministically as UTF-8 JSON."""
    return json.dumps(
        [cell.to_log_dict() for cell in cells],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _decode_cells(raw_json: str) -> tuple[LoggedCell, ...]:
    """Deserialize logged cells strictly from SQLite JSON."""
    try:
        data = json.loads(raw_json, parse_float=Decimal, parse_constant=_reject_constant)
    except ValueError:
        raise JournalChangeLogError("corrupt") from None
    if not isinstance(data, list) or not data:
        raise JournalChangeLogError("corrupt")
    return tuple(LoggedCell.from_log_dict(item) for item in data)


def _same_plan(
    left_before: Sequence[LoggedCell],
    left_after: Sequence[LoggedCell],
    right_before: Sequence[LoggedCell],
    right_after: Sequence[LoggedCell],
) -> bool:
    """Return True when two change plans touch identical cells with identical values."""
    return (
        len(left_before) == len(right_before)
        and len(left_after) == len(right_after)
        and all(a.same_cell(b) for a, b in zip(left_before, right_before))
        and all(a.same_cell(b) for a, b in zip(left_after, right_after))
    )


class SqliteJournalChangeLog:
    """Private ``0600`` SQLite change log stored outside snapshot and public trees."""

    def __init__(
        self,
        directory: str | Path,
        *,
        forbidden_roots: Iterable[str | Path] = (),
    ) -> None:
        """Bind to a private ``0700`` directory holding ``journal_change_log.sqlite3``.

        :param directory: Explicit absolute directory outside snapshot/public/checkout trees.
        :param forbidden_roots: Additional directories the log must stay outside of.
        """
        if not directory:
            raise JournalChangeLogError("path")
        try:
            self._dir = Path(directory)
            self._forbidden = _normalize_forbidden_roots(forbidden_roots)
        except Exception:
            raise JournalChangeLogError("path") from None
        if not self._dir.is_absolute():
            raise JournalChangeLogError("path")
        self._db_path = self._dir / JOURNAL_CHANGE_LOG_FILENAME

    def __repr__(self) -> str:
        return "SqliteJournalChangeLog()"

    @property
    def db_path(self) -> Path:
        """Return the resolved target database path (never logged in errors)."""
        return self._db_path

    def _prepare_path(self) -> bool:
        """Enforce symlink-free ``0700`` directory, ``0600`` file and forbidden locations."""
        for part in (*reversed(self._dir.parents), self._dir):
            if part.is_symlink():
                raise JournalChangeLogError("permissions")
        try:
            _check_forbidden_location(self._dir.resolve(strict=False), self._forbidden)
        except Exception:
            raise JournalChangeLogError("path") from None
        try:
            self._dir.mkdir(mode=0o700, exist_ok=True)
            info = self._dir.lstat()
        except PermissionError:
            raise JournalChangeLogError("permissions") from None
        except OSError:
            raise JournalChangeLogError("path") from None
        if (
            not stat.S_ISDIR(info.st_mode)
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())
            or (os.name == "posix" and info.st_mode & 0o077)
        ):
            raise JournalChangeLogError("permissions")
        created = False
        try:
            fd = os.open(
                self._db_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
        except FileExistsError:
            pass
        except PermissionError:
            raise JournalChangeLogError("permissions") from None
        except OSError:
            raise JournalChangeLogError("path") from None
        else:
            os.close(fd)
            created = True
        try:
            _check_private_regular(self._db_path)
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = self._dir / f"{JOURNAL_CHANGE_LOG_FILENAME}{suffix}"
                if sidecar.exists() or sidecar.is_symlink():
                    _check_private_regular(sidecar)
        except Exception:
            raise JournalChangeLogError("permissions") from None
        return created

    @contextmanager
    def _transaction(self, *, write: bool):
        """Open a hardened SQLite connection and verify application ID and exact DDL."""
        created = self._prepare_path()
        connection = sqlite3.connect(
            self._db_path, timeout=5.0, isolation_level=None, check_same_thread=True
        )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA temp_store = MEMORY")
            connection.execute("PRAGMA secure_delete = ON")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("PRAGMA journal_mode = DELETE")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            app_id = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if created or (app_id == 0 and version == 0):
                existing = connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type IN ('table', 'index', 'trigger', 'view') "
                    "AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if existing:
                    raise JournalChangeLogError("incompatible")
                if not write:
                    yield connection, True
                    connection.execute("COMMIT")
                    return
                connection.execute(_DDL_JOURNAL_CHANGES)
                connection.execute(f"PRAGMA application_id = {JOURNAL_CHANGE_LOG_APP_ID}")
                connection.execute(f"PRAGMA user_version = {JOURNAL_CHANGE_LOG_SCHEMA_VERSION}")
            else:
                if (
                    app_id != JOURNAL_CHANGE_LOG_APP_ID
                    or version != JOURNAL_CHANGE_LOG_SCHEMA_VERSION
                ):
                    raise JournalChangeLogError("incompatible")
                objects = connection.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE type IN ('table', 'index', 'trigger', 'view') "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
                actual = [(row["type"], row["name"], row["sql"]) for row in objects]
                if actual != _CHANGE_LOG_SCHEMA:
                    raise JournalChangeLogError("incompatible")
                if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise JournalChangeLogError("corrupt")
            yield connection, False
            connection.execute("COMMIT")
        except JournalChangeLogError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        except sqlite3.OperationalError as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            code = "busy" if "locked" in str(exc).lower() else "corrupt"
            raise JournalChangeLogError(code) from None
        except sqlite3.IntegrityError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise JournalChangeLogError("conflict") from None
        except sqlite3.DatabaseError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise JournalChangeLogError("corrupt") from None
        finally:
            connection.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> JournalChangeRecord:
        """Convert a SQLite row into a typed :class:`JournalChangeRecord`."""
        try:
            state = JournalChangeState(row["state"])
            created_at = datetime.fromisoformat(row["created_at"]).astimezone(UTC)
            updated_at = datetime.fromisoformat(row["updated_at"]).astimezone(UTC)
        except ValueError:
            raise JournalChangeLogError("corrupt") from None
        return JournalChangeRecord(
            change_id=row["change_id"],
            created_at=created_at,
            updated_at=updated_at,
            tool=row["tool"],
            spreadsheet_id_hash=row["spreadsheet_id_hash"],
            cells_before=_decode_cells(row["cells_before_json"]),
            cells_after=_decode_cells(row["cells_after_json"]),
            state=state,
            hint=row["hint"],
        )

    def get(self, change_id: str) -> JournalChangeRecord | None:
        """Fetch one change record by ID, or ``None`` if absent."""
        cid = _validate_opaque_id(change_id)
        with self._transaction(write=False) as (conn, empty):
            if empty:
                return None
            row = conn.execute(
                "SELECT * FROM journal_changes WHERE change_id = ?", (cid,)
            ).fetchone()
            return None if row is None else self._row_to_record(row)

    def list_changes(self, *, limit: int = 100) -> tuple[JournalChangeRecord, ...]:
        """Return recent change records ordered newest first."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise JournalChangeLogError("invalid_input")
        with self._transaction(write=False) as (conn, empty):
            if empty:
                return ()
            rows = conn.execute(
                "SELECT * FROM journal_changes ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return tuple(self._row_to_record(row) for row in rows)

    def record_planned(
        self,
        *,
        change_id: str,
        tool: str,
        spreadsheet_id_hash: str,
        cells_before: Sequence[LoggedCell],
        cells_after: Sequence[LoggedCell],
        recorded_at: datetime,
    ) -> JournalChangeRecord:
        """Persist a ``geplant`` record atomically before issuing the Sheet write."""
        cid = _validate_opaque_id(change_id)
        clean_tool = _validate_tool_name(tool)
        if (
            clean_tool is None
            or not isinstance(spreadsheet_id_hash, str)
            or not _SHA256_RE.fullmatch(spreadsheet_id_hash)
            or not cells_before
            or len(cells_before) != len(cells_after)
        ):
            raise JournalChangeLogError("invalid_input")
        stamp = _validate_utc(recorded_at)
        before_json = _encode_cells(cells_before)
        after_json = _encode_cells(cells_after)
        with self._transaction(write=True) as (conn, _):
            conn.execute(
                "INSERT INTO journal_changes "
                "(change_id, created_at, updated_at, tool, spreadsheet_id_hash, "
                "cells_before_json, cells_after_json, state, hint) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    cid,
                    stamp,
                    stamp,
                    clean_tool,
                    spreadsheet_id_hash,
                    before_json,
                    after_json,
                    JournalChangeState.PLANNED.value,
                    "",
                ),
            )
            row = conn.execute(
                "SELECT * FROM journal_changes WHERE change_id = ?", (cid,)
            ).fetchone()
            return self._row_to_record(row)

    def set_state(
        self,
        change_id: str,
        state: JournalChangeState,
        *,
        updated_at: datetime,
        hint: str = "",
    ) -> JournalChangeRecord:
        """Update the persisted state and German hint of an existing change record."""
        cid = _validate_opaque_id(change_id)
        if (
            not isinstance(state, JournalChangeState)
            or type(hint) is not str
            or len(hint) > _MAX_TEXT_LEN
            or _FORBIDDEN_CONTROL_RE.search(hint)
        ):
            raise JournalChangeLogError("invalid_input")
        stamp = _validate_utc(updated_at)
        with self._transaction(write=True) as (conn, empty):
            if empty:
                raise JournalChangeLogError("invalid_input")
            cursor = conn.execute(
                "UPDATE journal_changes SET state = ?, updated_at = ?, hint = ? "
                "WHERE change_id = ?",
                (state.value, stamp, hint, cid),
            )
            if cursor.rowcount != 1:
                raise JournalChangeLogError("invalid_input")
            row = conn.execute(
                "SELECT * FROM journal_changes WHERE change_id = ?", (cid,)
            ).fetchone()
            return self._row_to_record(row)


def _validate_grant(
    grant: object,
    *,
    change_id: str,
    tool: str,
    config: JournalWriterConfig,
) -> str | None:
    """Verify server-side grant integrity, owner binding, workbook and identifiers."""
    if grant is None:
        return "missing_grant"
    if not isinstance(grant, JournalWriteGrant):
        return "invalid_grant"
    if (
        not isinstance(grant.owner_ref, str)
        or not _SHA256_RE.fullmatch(grant.owner_ref)
        or not isinstance(grant.spreadsheet_id, str)
        or not _SPREADSHEET_ID_RE.fullmatch(grant.spreadsheet_id)
        or type(grant.change_id) is not str
        or not _HEX32_RE.fullmatch(grant.change_id)
        or _validate_tool_name(grant.tool) is None
        or not isinstance(grant.granted_at, datetime)
        or grant.granted_at.utcoffset() != timedelta(0)
    ):
        return "invalid_grant"
    if config.expected_owner_ref is not None and not hmac.compare_digest(
        grant.owner_ref, config.expected_owner_ref
    ):
        return "owner_mismatch"
    if not hmac.compare_digest(grant.spreadsheet_id, config.spreadsheet_id or ""):
        return "wrong_workbook"
    if grant.change_id != change_id or grant.tool != tool:
        return "grant_mismatch"
    return None


def _validate_tab_headers(
    rows: Sequence[Sequence[_GridCell]],
    policy: TabPolicy,
) -> tuple[dict[str, int] | None, str | None]:
    """Verify row 1 exists without formulas and contains every expected header once."""
    if not rows:
        return None, "changed_headers"
    header_row = rows[0]
    for col in range(policy.column_count):
        cell = header_row[col] if col < len(header_row) else _GridCell()
        if cell.formula is not None:
            return None, "changed_headers"
    normalized = [
        _normal_header(header_row[col].effective) if col < len(header_row) else ""
        for col in range(policy.column_count)
    ]
    if policy.header_row:
        wanted = [_normal_header(header) for header in policy.header_row]
        if normalized != wanted + [""] * (policy.column_count - len(wanted)):
            return None, "changed_headers"
    mapping: dict[str, int] = {}
    for expected in policy.expected_headers:
        norm = _normal_header(expected)
        matches = [idx for idx, actual in enumerate(normalized) if actual == norm]
        if len(matches) != 1:
            return None, "changed_headers"
        mapping[norm] = matches[0]
    return mapping, None


def _literal_date(cell: _GridCell) -> _GridCell:
    """Return a ``=DATE(y;m;d)`` cell as the literal date it shows, others unchanged."""
    match = _DATE_FORMULA_RE.fullmatch(cell.formula or "")
    if match is None:
        return cell
    try:
        serial = date_to_serial(date(*(int(part) for part in match.groups())))
    except ValueError:
        return cell
    return replace(cell, formula=None) if cell.effective == serial else cell


def _with_literal_dates(rows: list[list[_GridCell]], policy: TabPolicy) -> list[list[_GridCell]]:
    """Decode typed-in date formulas in the date columns of ``policy``."""
    wanted = {_normal_header(header) for header in policy.date_columns}
    if not wanted or not rows:
        return rows
    for col, header in enumerate(rows[0]):
        if _normal_header(header.effective) in wanted:
            for row in rows[1:]:
                if col < len(row):
                    row[col] = _literal_date(row[col])
    return rows


def layout_row_blocker(
    rows: Sequence[Sequence[_GridCell]], row: int, policy: TabPolicy
) -> str | None:
    """Return why ``row`` of a layout tab cannot take a new entry, or ``None`` if it is free.

    Formulas already filled down from the row above and results spilled by an
    array formula do not occupy a row. Anything else does, such as a total row.
    """
    for col in range(policy.column_count):
        cell = _cell_at(rows, row - 1, col)
        if not cell.entered_present:
            continue
        if cell.formula is None:
            return "row_not_empty"
        if not _is_copy_of_row_above(cell.formula, _cell_at(rows, row - 2, col).formula, row):
            return "formula_in_target"
    return None


def _is_copy_of_row_above(formula: str, source: str | None, row: int) -> bool:
    """Return True when ``formula`` is ``source`` (from ``row - 1``) adapted to ``row``."""
    from portfolio_dashboard.depot_row_plan import adapt_formula_for_row

    try:
        return source is not None and formula == adapt_formula_for_row(
            source, from_row=row - 1, to_row=row
        )
    except ValueError:
        return False


def _entry_value(value: JournalCellValue) -> str | int | float:
    """Encode a cell for the A1 entries; only a layout change set may hold a formula.

    Its entries just name the written ranges, the cells go out as typed ``updateCells``.
    """
    if value.kind is CellKind.FORMULA:
        assert value.formula is not None
        return value.formula
    return value.to_sheets_value()


def _result(
    status: JournalWriteStatus,
    reason: str,
    *,
    change_id: str | None = None,
    state: JournalChangeState | None = None,
    written_ranges: tuple[str, ...] = (),
    safe_to_repeat: bool = False,
    retryable: bool = False,
) -> JournalWriteResult:
    """Build a structured result with fixed German messaging."""
    return JournalWriteResult(
        status=status,
        reason=reason,
        message=_MESSAGES.get(reason, reason),
        change_id=change_id,
        state=state,
        written_ranges=written_ranges,
        safe_to_repeat=safe_to_repeat,
        retryable=retryable,
    )


def _utc_now() -> datetime:
    """Return the current aware UTC timestamp."""
    return datetime.now(UTC)


class SheetsJournalWriter:
    """Guarded Sheets writer for ``Transaktionen``, ``Käufe``, ``Verkäufe`` and ``Depot``."""

    def __init__(
        self,
        config: JournalWriterConfig,
        session: SheetsWriterSession | None,
        *,
        change_log: SqliteJournalChangeLog | None = None,
        clock=None,
        journal_db_path: Path | None = None,
    ) -> None:
        """Create a writer bound strictly to ``config``.

        :param config: Server-side writer configuration (disabled by default).
        :param session: Host-authorized writer transport (unused while disabled).
        :param change_log: Private ``0600`` SQLite change log required for writes.
        :param clock: Optional callable returning aware UTC ``datetime``.
        """
        if not isinstance(config, JournalWriterConfig):
            raise ConfigurationError("Konfiguration ungültig: JournalWriterConfig.")
        self._config = config
        self._session = session
        self._journal_db_path = journal_db_path
        self._change_log = change_log
        self._clock = _utc_now if clock is None else clock

    def __repr__(self) -> str:
        return f"SheetsJournalWriter(enabled={self._config.enabled!r})"

    @property
    def enabled(self) -> bool:
        """Return True when the opt-in writer switch is on and a session is attached."""
        return self._config.enabled and self._session is not None

    @property
    def tab_policies(self) -> Mapping[JournalTabRole, TabPolicy]:
        """Return the immutable tab-policy mapping configured on this writer."""
        return self._config.tab_policies

    @property
    def has_layout(self) -> bool:
        """Return True when a private tab layout describes side tabs and ``Depot``."""
        return self._config.has_layout

    def read_tabs(
        self,
        roles: Sequence[JournalTabRole],
    ) -> tuple[dict[JournalTabRole, list[list[_GridCell]]] | None, str | None]:
        """Read bounded value+formula grids for configured tabs without mutating state.

        :param roles: Allowed tab roles configured in ``self._config.tab_policies``.
        :return: ``(grids, error_code)`` with ``grids=None`` on refusal or read error.
        """
        if not self.enabled:
            return None, "writer_disabled"
        if not roles or any(role not in self._config.tab_policies for role in roles):
            return None, "tab_not_configured"
        grids, _, err = self._read_tabs_full(roles, include_sheet_ids=False)
        return grids, err

    def read_tabs_with_sheet_ids(
        self,
        roles: Sequence[JournalTabRole],
    ) -> tuple[
        dict[JournalTabRole, list[list[_GridCell]]] | None,
        dict[JournalTabRole, int] | None,
        str | None,
    ]:
        """Read bounded value+formula grids and numeric ``sheetId``s for configured tabs.

        :param roles: Allowed tab roles configured in ``self._config.tab_policies``.
        :return: ``(grids, sheet_ids, error_code)``.
        """
        if not self.enabled:
            return None, None, "writer_disabled"
        if not roles or any(role not in self._config.tab_policies for role in roles):
            return None, None, "tab_not_configured"
        return self._read_tabs_full(roles, include_sheet_ids=True)

    def _preflight_common(
        self,
        *,
        change_id: object,
        tool: object,
        grant: JournalWriteGrant | None,
    ) -> str | None:
        """Check opt-in switch, change log availability, IDs and server-side grant."""
        if not self._config.enabled or self._session is None:
            return "writer_disabled"
        if self._change_log is None:
            return "change_log_required"
        clean_tool = _validate_tool_name(tool)
        if (
            type(change_id) is not str
            or not _HEX32_RE.fullmatch(change_id)
            or clean_tool is None
        ):
            return "invalid_request"
        return _validate_grant(
            grant, change_id=change_id, tool=clean_tool, config=self._config
        )

    def _preflight_rows(self, request: JournalWriteRequest) -> str | None:
        """Validate request structure and tab/column allowlists before any network call."""
        if not isinstance(request.rows, tuple) or not (
            1 <= len(request.rows) <= _MAX_ROWS_PER_CHANGE_SET
        ):
            return "invalid_request"
        seen_rows: set[tuple[JournalTabRole, int]] = set()
        for row_change in request.rows:
            if not isinstance(row_change, RowChange):
                return "invalid_request"
            if (
                not isinstance(row_change.tab, JournalTabRole)
                or type(row_change.row) is not int
                or not isinstance(row_change.mode, RowWriteMode)
                or not isinstance(row_change.after, Mapping)
                or not isinstance(row_change.before, Mapping)
            ):
                return "invalid_request"
            policy = self._config.tab_policies.get(row_change.tab)
            if policy is None:
                return "tab_not_configured"
            if not 2 <= row_change.row <= policy.max_rows:
                return "row_out_of_bounds"
            row_key = (row_change.tab, row_change.row)
            if row_key in seen_rows:
                return "invalid_request"
            seen_rows.add(row_key)
            if not row_change.after:
                return "invalid_request"
            allowed = policy.normalized_writable_columns()
            formula_columns = policy.normalized_formula_columns()
            after_norm: dict[str, JournalCellValue] = {}
            for col_name, val in row_change.after.items():
                if type(col_name) is not str or not isinstance(val, JournalCellValue):
                    return "invalid_cell_value"
                norm = _normal_header(col_name)
                if val.kind is CellKind.FORMULA and norm not in formula_columns:
                    return "invalid_cell_value"
                if row_change.tab is JournalTabRole.DEPOT and norm in DEPOT_FORBIDDEN_COLUMNS:
                    return "forbidden_column"
                if norm not in allowed | formula_columns or norm in after_norm:
                    return "forbidden_column"
                if norm in formula_columns and val.kind not in (CellKind.FORMULA, CellKind.EMPTY):
                    return "forbidden_column"
                after_norm[norm] = val
            if row_change.mode is RowWriteMode.APPEND_EMPTY:
                if row_change.tab is JournalTabRole.DEPOT or not policy.allow_row_append:
                    return "depot_insert_forbidden" if row_change.tab is JournalTabRole.DEPOT else "invalid_request"
                if row_change.before:
                    return "invalid_request"
                if any(val.kind is CellKind.EMPTY for val in after_norm.values()):
                    return "invalid_request"
            else:
                if not policy.allow_row_update:
                    return "invalid_request"
                before_norm: dict[str, JournalCellValue] = {}
                for col_name, val in row_change.before.items():
                    if type(col_name) is not str or not isinstance(val, JournalCellValue):
                        return "invalid_cell_value"
                    norm = _normal_header(col_name)
                    if val.kind is CellKind.FORMULA and norm not in formula_columns:
                        return "invalid_cell_value"
                    if norm in before_norm:
                        return "invalid_request"
                    before_norm[norm] = val
                if set(before_norm) != set(after_norm):
                    return "invalid_request"
                if any(before_norm[col].same_value(after_norm[col]) for col in after_norm):
                    return "invalid_request"
                # An undo may take back a copied formula or restore it, never replace one.
                if any(
                    CellKind.EMPTY not in (before_norm[col].kind, after_norm[col].kind)
                    for col in formula_columns & set(after_norm)
                ):
                    return "invalid_request"
        return None

    def _read_tabs(
        self, roles: Sequence[JournalTabRole]
    ) -> tuple[dict[JournalTabRole, list[list[_GridCell]]] | None, str | None]:
        """Fetch value+formula grids for the requested tabs in one bounded GET."""
        grids, _, err = self._read_tabs_full(roles, include_sheet_ids=False)
        return grids, err

    def _read_tabs_full(
        self,
        roles: Sequence[JournalTabRole],
        *,
        include_sheet_ids: bool,
    ) -> tuple[
        dict[JournalTabRole, list[list[_GridCell]]] | None,
        dict[JournalTabRole, int] | None,
        str | None,
    ]:
        """Fetch value+formula grids (and optionally ``sheetId``s) in one bounded GET."""
        assert self._config.spreadsheet_id is not None
        assert self._session is not None
        policies = [self._config.tab_policies[role] for role in roles]
        query = "&".join(f"ranges={quote(policy.range_a1, safe='')}" for policy in policies)
        url = (
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(self._config.spreadsheet_id, safe='')}?{query}"
        )
        fields = _READ_FIELDS_WITH_SHEET_ID if include_sheet_ids else _READ_FIELDS
        try:
            with _private_transport_diagnostics():
                response = self._session.get(
                    url,
                    params={"fields": fields},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = response.status_code
                    if type(status) is not int:
                        return None, None, "sheet_invalid_response"
                    if status != 200:
                        return None, None, _http_error_code(status)
                    payload = response.json(
                        parse_float=Decimal, parse_constant=_reject_constant
                    )
                finally:
                    response.close()
        except (Timeout, TimeoutError):
            return None, None, "sheet_timeout"
        except ValueError:
            return None, None, "sheet_invalid_response"
        except Exception:
            return None, None, "sheet_transport_error"

        if not isinstance(payload, dict):
            return None, None, "sheet_invalid_response"
        sheets = payload.get("sheets")
        if not isinstance(sheets, list) or len(sheets) != len(policies):
            return None, None, "unexpected_tab"
        by_title: dict[str, dict[str, object]] = {}
        for sheet in sheets:
            if not isinstance(sheet, dict):
                return None, None, "sheet_invalid_response"
            props = sheet.get("properties")
            title = props.get("title") if isinstance(props, dict) else None
            if not isinstance(title, str) or title in by_title:
                return None, None, "unexpected_tab"
            by_title[title] = sheet
        expected_titles = {policy.sheet_title for policy in policies}
        if set(by_title) != expected_titles:
            return None, None, "unexpected_tab"
        grids: dict[JournalTabRole, list[list[_GridCell]]] = {}
        sheet_ids: dict[JournalTabRole, int] = {}
        try:
            for policy in policies:
                sheet_obj = by_title[policy.sheet_title]
                grids[policy.role] = _with_literal_dates(
                    _decode_tab_grid(
                        sheet_obj,
                        expected_start_row=0,
                        expected_rows=policy.max_rows,
                        expected_cols=policy.column_count,
                    ),
                    policy,
                )
                if include_sheet_ids:
                    props = sheet_obj.get("properties")
                    sid = props.get("sheetId") if isinstance(props, dict) else None
                    if type(sid) is not int or sid < 0:
                        return None, None, "sheet_invalid_response"
                    sheet_ids[policy.role] = sid
        except ValueError:
            return None, None, "sheet_invalid_response"
        return grids, (sheet_ids if include_sheet_ids else None), None

    def _plan_from_snapshot(
        self,
        request: JournalWriteRequest,
        grids: Mapping[JournalTabRole, list[list[_GridCell]]],
    ) -> tuple[
        tuple[LoggedCell, ...] | None,
        tuple[LoggedCell, ...] | None,
        list[dict[str, object]] | None,
        tuple[JournalWriteStatus, str] | None,
    ]:
        """Validate headers, row emptiness and formula absence, returning the batch plan."""
        header_maps: dict[JournalTabRole, dict[str, int]] = {}
        for role, rows in grids.items():
            policy = self._config.tab_policies[role]
            mapping, hdr_err = _validate_tab_headers(rows, policy)
            if hdr_err is not None or mapping is None:
                return None, None, None, (JournalWriteStatus.REFUSED, hdr_err or "changed_headers")
            header_maps[role] = mapping

        cells_before: list[LoggedCell] = []
        cells_after: list[LoggedCell] = []
        entries: list[dict[str, object]] = []
        copied_formulas: dict[tuple[JournalTabRole, int, int], str] = {}
        for row_change in request.rows:
            policy = self._config.tab_policies[row_change.tab]
            rows = grids[row_change.tab]
            col_map = header_maps[row_change.tab]
            row_offset = row_change.row - 1
            for col_name, new_val in row_change.after.items():
                if new_val.kind is not CellKind.FORMULA:
                    continue
                assert new_val.formula is not None
                col_idx = col_map[_normal_header(col_name)]
                source = (
                    copied_formulas.get((row_change.tab, row_change.row - 1, col_idx))
                    or _cell_at(rows, row_offset - 1, col_idx).formula
                )
                if not _is_copy_of_row_above(new_val.formula, source, row_change.row):
                    return None, None, None, (
                        JournalWriteStatus.REFUSED,
                        "formula_source_mismatch",
                    )
                copied_formulas[(row_change.tab, row_change.row, col_idx)] = new_val.formula
            if row_change.mode is RowWriteMode.APPEND_EMPTY:
                if policy.header_row:
                    blocker = layout_row_blocker(rows, row_change.row, policy)
                    if blocker is not None:
                        return None, None, None, (JournalWriteStatus.CONFLICT, blocker)
                    checked_columns = [col_map[_normal_header(name)] for name in row_change.after]
                else:
                    checked_columns = list(range(policy.column_count))
                for col_idx in checked_columns:
                    cell = _cell_at(rows, row_offset, col_idx)
                    if cell.formula is not None:
                        return None, None, None, (JournalWriteStatus.REFUSED, "formula_in_target")
                    if not cell.is_completely_empty:
                        return None, None, None, (JournalWriteStatus.CONFLICT, "row_not_empty")
                col_values: dict[int, str | int | float] = {}
                for col_name, new_val in row_change.after.items():
                    norm = _normal_header(col_name)
                    col_idx = col_map[norm]
                    range_a1 = (
                        f"{_quote_sheet_title(policy.sheet_title)}!"
                        f"{_col_letter(col_idx)}{row_change.row}"
                    )
                    cells_before.append(
                        LoggedCell(
                            tab=row_change.tab,
                            row=row_change.row,
                            column=col_name,
                            col_index=col_idx,
                            range_a1=range_a1,
                            value=JournalCellValue.empty(),
                        )
                    )
                    cells_after.append(
                        LoggedCell(
                            tab=row_change.tab,
                            row=row_change.row,
                            column=col_name,
                            col_index=col_idx,
                            range_a1=range_a1,
                            value=new_val,
                        )
                    )
                    col_values[col_idx] = _entry_value(new_val)
                entries.extend(
                    _group_row_targets(policy.sheet_title, row_change.row, col_values)
                )
            else:
                before_by_norm = {
                    _normal_header(name): val for name, val in row_change.before.items()
                }
                target_indices = {col_map[_normal_header(name)] for name in row_change.after}
                if row_change.tab is JournalTabRole.DEPOT:
                    has_existing = any(
                        not _cell_at(rows, row_offset, col_idx).is_completely_empty
                        for col_idx in range(policy.column_count)
                        if col_idx not in target_indices
                    )
                    if not has_existing:
                        return (
                            None,
                            None,
                            None,
                            (JournalWriteStatus.REFUSED, "depot_insert_forbidden"),
                        )
                    qty_idx = col_map.get("anzahl")
                    if qty_idx is not None and qty_idx in target_indices:
                        return None, None, None, (JournalWriteStatus.REFUSED, "forbidden_column")
                col_values = {}
                for col_name, new_val in row_change.after.items():
                    norm = _normal_header(col_name)
                    col_idx = col_map[norm]
                    old_val = before_by_norm[norm]
                    cell = _cell_at(rows, row_offset, col_idx)
                    if cell.formula is not None and not old_val.matches_cell(cell):
                        return None, None, None, (JournalWriteStatus.REFUSED, "formula_in_target")
                    if cell.is_error and old_val.kind is not CellKind.FORMULA:
                        return (
                            None,
                            None,
                            None,
                            (JournalWriteStatus.CONFLICT, "cell_error_in_target"),
                        )
                    if not old_val.matches_cell(cell):
                        return None, None, None, (JournalWriteStatus.CONFLICT, "before_mismatch")
                    range_a1 = (
                        f"{_quote_sheet_title(policy.sheet_title)}!"
                        f"{_col_letter(col_idx)}{row_change.row}"
                    )
                    cells_before.append(
                        LoggedCell(
                            tab=row_change.tab,
                            row=row_change.row,
                            column=col_name,
                            col_index=col_idx,
                            range_a1=range_a1,
                            value=old_val,
                        )
                    )
                    cells_after.append(
                        LoggedCell(
                            tab=row_change.tab,
                            row=row_change.row,
                            column=col_name,
                            col_index=col_idx,
                            range_a1=range_a1,
                            value=new_val,
                        )
                    )
                    col_values[col_idx] = _entry_value(new_val)
                entries.extend(
                    _group_row_targets(policy.sheet_title, row_change.row, col_values)
                )

        cells_before.sort(key=lambda c: (c.tab.value, c.row, c.col_index))
        cells_after.sort(key=lambda c: (c.tab.value, c.row, c.col_index))
        return tuple(cells_before), tuple(cells_after), entries, None

    def _request_matches_record(
        self,
        request: JournalWriteRequest,
        record: JournalChangeRecord,
    ) -> bool:
        """Return True when ``request`` matches the cells and values of ``record``."""
        req_pairs: dict[tuple[JournalTabRole, int, str], tuple[JournalCellValue, JournalCellValue]] = {}
        for row_change in request.rows:
            before_norm = {
                _normal_header(name): val for name, val in row_change.before.items()
            }
            for col_name, new_val in row_change.after.items():
                norm = _normal_header(col_name)
                old_val = (
                    JournalCellValue.empty()
                    if row_change.mode is RowWriteMode.APPEND_EMPTY
                    else before_norm[norm]
                )
                req_pairs[(row_change.tab, row_change.row, norm)] = (old_val, new_val)
        rec_pairs = {
            (old.tab, old.row, _normal_header(old.column)): (old.value, new.value)
            for old, new in zip(record.cells_before, record.cells_after)
        }
        if set(req_pairs) != set(rec_pairs):
            return False
        return all(
            req_pairs[key][0].same_value(rec_pairs[key][0])
            and req_pairs[key][1].same_value(rec_pairs[key][1])
            for key in req_pairs
        )

    def _post_batch_update(
        self,
        entries: list[dict[str, object]],
    ) -> tuple[bool, JournalWriteStatus | None, str | None]:
        """Execute one bounded ``RAW`` ``values:batchUpdate`` request."""
        assert self._config.spreadsheet_id is not None
        assert self._session is not None
        url = (
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(self._config.spreadsheet_id, safe='')}/values:batchUpdate"
        )
        body: dict[str, object] = {
            "valueInputOption": "RAW",
            "includeValuesInResponse": True,
            "responseValueRenderOption": "UNFORMATTED_VALUE",
            "data": entries,
        }
        try:
            with sheet_write_slot(self._journal_db_path), _private_transport_diagnostics():
                response = self._session.post(
                    url,
                    json=body,
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = response.status_code
                    if type(status) is not int:
                        return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"
                    if status in (400, 401, 403, 404):
                        return False, JournalWriteStatus.REFUSED, _http_error_code(status)
                    if status != 200:
                        return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"
                    payload = response.json(
                        parse_float=Decimal, parse_constant=_reject_constant
                    )
                finally:
                    response.close()
        except JournalDbError:
            return False, JournalWriteStatus.REFUSED, "journal_db_write_guard"
        except Exception:
            return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"

        if not isinstance(payload, dict):
            return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
        responses = payload.get("responses")
        if not isinstance(responses, list) or len(responses) != len(entries):
            return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
        for entry, item in zip(entries, responses):
            if not isinstance(item, dict):
                return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
            expected = _parse_a1_range(entry["range"])
            actual = _parse_a1_range(item.get("updatedRange"))
            if expected is None or actual is None or actual != expected:
                return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
            expected_cells = len(entry["values"][0])  # type: ignore[index]
            updated_cells = item.get("updatedCells")
            if type(updated_cells) is not int or updated_cells != expected_cells:
                return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
        return True, None, None

    def _classify_read_state(
        self,
        *,
        cells_before: Sequence[LoggedCell],
        cells_after: Sequence[LoggedCell],
        after_grids: Mapping[JournalTabRole, list[list[_GridCell]]],
        before_grids: Mapping[JournalTabRole, list[list[_GridCell]]] | None = None,
    ) -> tuple[JournalChangeState, str]:
        """Classify live Sheet state against ``cells_before`` and ``cells_after``."""
        for role, rows in after_grids.items():
            policy = self._config.tab_policies[role]
            _, hdr_err = _validate_tab_headers(rows, policy)
            if hdr_err is not None:
                return JournalChangeState.UNKNOWN, "diverged_unknown"

        if before_grids is not None:
            touched_targets: dict[tuple[JournalTabRole, int], set[int]] = {}
            for cell in cells_after:
                touched_targets.setdefault((cell.tab, cell.row), set()).add(cell.col_index)
            for (role, row_num), target_cols in touched_targets.items():
                policy = self._config.tab_policies[role]
                row_offset = row_num - 1
                for col_idx in range(policy.column_count):
                    if col_idx in target_cols:
                        continue
                    old_formula = _cell_at(before_grids[role], row_offset, col_idx).formula
                    if old_formula is not None:
                        new_formula = _cell_at(after_grids[role], row_offset, col_idx).formula
                        if new_formula != old_formula:
                            return JournalChangeState.UNKNOWN, "formula_not_preserved"

        matched_after = 0
        matched_before = 0
        diverged = 0
        for old_cell, new_cell in zip(cells_before, cells_after):
            live = _cell_at(after_grids[new_cell.tab], new_cell.row - 1, new_cell.col_index)
            if new_cell.value.matches_cell(live):
                matched_after += 1
            elif old_cell.value.matches_cell(live):
                matched_before += 1
            else:
                diverged += 1

        total = len(cells_after)
        if matched_after == total:
            return JournalChangeState.WRITTEN, "written"
        if matched_before == total:
            return JournalChangeState.PLANNED, "safe_to_repeat"
        if matched_after > 0:
            return JournalChangeState.UNKNOWN, "partial_write_unknown"
        if diverged > 0:
            return JournalChangeState.UNKNOWN, "diverged_unknown"
        return JournalChangeState.UNKNOWN, "diverged_unknown"

    def _reconcile_record(
        self,
        record: JournalChangeRecord,
        now: datetime,
    ) -> JournalWriteResult:
        """Read-only reconciliation deciding ``geschrieben``, ``geplant`` or ``unklar``."""
        assert self._change_log is not None
        # Formula tampering cannot be cleared by re-reading target cells alone
        # because the original formula text is not stored in the change log.
        if (
            record.state is JournalChangeState.UNKNOWN
            and record.hint == _MESSAGES["formula_not_preserved"]
        ):
            return _result(
                JournalWriteStatus.UNKNOWN,
                "formula_not_preserved",
                change_id=record.change_id,
                state=JournalChangeState.UNKNOWN,
            )
        roles = tuple(dict.fromkeys(cell.tab for cell in record.cells_after))
        for role in roles:
            if role not in self._config.tab_policies:
                return _result(
                    JournalWriteStatus.REFUSED,
                    "tab_not_configured",
                    change_id=record.change_id,
                    state=record.state,
                )
        grids, read_err = self._read_tabs(roles)
        if read_err is not None or grids is None:
            return _result(
                JournalWriteStatus.UNKNOWN,
                read_err or "readback_failed",
                change_id=record.change_id,
                state=record.state,
            )
        new_state, reason = self._classify_read_state(
            cells_before=record.cells_before,
            cells_after=record.cells_after,
            after_grids=grids,
        )
        hint = "" if new_state is JournalChangeState.WRITTEN else _MESSAGES[reason]
        try:
            self._change_log.set_state(record.change_id, new_state, updated_at=now, hint=hint)
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.UNKNOWN,
                "change_log_error",
                change_id=record.change_id,
                state=record.state,
            )
        if new_state is JournalChangeState.WRITTEN:
            return _result(
                JournalWriteStatus.ALREADY_WRITTEN,
                "already_written",
                change_id=record.change_id,
                state=JournalChangeState.WRITTEN,
            )
        if new_state is JournalChangeState.PLANNED:
            return _result(
                JournalWriteStatus.SAFE_TO_REPEAT,
                "safe_to_repeat",
                change_id=record.change_id,
                state=JournalChangeState.PLANNED,
                safe_to_repeat=True,
                retryable=True,
            )
        return _result(
            JournalWriteStatus.UNKNOWN,
            reason,
            change_id=record.change_id,
            state=JournalChangeState.UNKNOWN,
        )

    def reconcile(
        self,
        change_id: str,
        tool: str,
        *,
        grant: JournalWriteGrant | None = None,
    ) -> JournalWriteResult:
        """Resolve a prior write record read-only with zero POST requests.

        :param change_id: 32-char lowercase hex change ID from the SQLite log.
        :param tool: Tool identifier matching the recorded change and grant.
        :param grant: Server-side authorization grant matching owner and workbook.
        :return: Reconciliation outcome distinguishing written, safe-to-repeat and unknown.
        """
        preflight_err = self._preflight_common(change_id=change_id, tool=tool, grant=grant)
        if preflight_err is not None:
            return _result(JournalWriteStatus.REFUSED, preflight_err)
        assert self._change_log is not None and self._config.spreadsheet_id is not None
        try:
            record = self._change_log.get(change_id)
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.REFUSED, "change_log_error", change_id=change_id
            )
        if record is None:
            return _result(
                JournalWriteStatus.REFUSED, "change_not_found", change_id=change_id
            )
        expected_hash = _compute_workbook_hash(self._config.spreadsheet_id)
        if not hmac.compare_digest(record.spreadsheet_id_hash, expected_hash):
            return _result(
                JournalWriteStatus.REFUSED, "wrong_workbook", change_id=change_id
            )
        if record.tool != tool:
            return _result(
                JournalWriteStatus.REFUSED, "grant_mismatch", change_id=change_id
            )
        if record.state is JournalChangeState.WRITTEN:
            return _result(
                JournalWriteStatus.ALREADY_WRITTEN,
                "already_written",
                change_id=record.change_id,
                state=JournalChangeState.WRITTEN,
            )
        now = self._clock().astimezone(UTC)
        return self._reconcile_record(record, now)

    def apply(
        self,
        request: JournalWriteRequest,
        *,
        grant: JournalWriteGrant | None = None,
    ) -> JournalWriteResult:
        """Apply one guarded journal change set in a single ``values:batchUpdate``.

        :param request: Client-safe change set targeting allowlisted tabs and columns.
        :param grant: Server-side write authorization grant.
        :return: Structured outcome without automatic retries or repairs.
        """
        if not isinstance(request, JournalWriteRequest):
            return _result(JournalWriteStatus.REFUSED, "invalid_request")
        preflight_err = self._preflight_common(
            change_id=request.change_id, tool=request.tool, grant=grant
        )
        if preflight_err is not None:
            return _result(JournalWriteStatus.REFUSED, preflight_err)
        row_err = self._preflight_rows(request)
        if row_err is not None:
            return _result(JournalWriteStatus.REFUSED, row_err, change_id=request.change_id)

        assert self._change_log is not None and self._config.spreadsheet_id is not None
        workbook_hash = _compute_workbook_hash(self._config.spreadsheet_id)
        try:
            existing = self._change_log.get(request.change_id)
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.REFUSED, "change_log_error", change_id=request.change_id
            )
        now = self._clock().astimezone(UTC)
        if existing is not None:
            if not hmac.compare_digest(existing.spreadsheet_id_hash, workbook_hash):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "wrong_workbook",
                    change_id=request.change_id,
                )
            if existing.tool != request.tool or not self._request_matches_record(
                request, existing
            ):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "change_id_conflict",
                    change_id=request.change_id,
                )
            if existing.state is JournalChangeState.WRITTEN:
                return _result(
                    JournalWriteStatus.ALREADY_WRITTEN,
                    "already_written",
                    change_id=request.change_id,
                    state=JournalChangeState.WRITTEN,
                )
            if existing.state is JournalChangeState.UNKNOWN:
                return self._reconcile_record(existing, now)

        roles = tuple(dict.fromkeys(row.tab for row in request.rows))
        before_grids, sheet_ids, read_err = self._read_tabs_full(
            roles, include_sheet_ids=self._config.has_layout
        )
        if read_err is not None or before_grids is None:
            return _result(
                JournalWriteStatus.REFUSED,
                read_err or "sheet_invalid_response",
                change_id=request.change_id,
            )

        cells_before, cells_after, entries, plan_err = self._plan_from_snapshot(
            request, before_grids
        )
        if (
            plan_err is not None
            or cells_before is None
            or cells_after is None
            or entries is None
        ):
            status, reason = plan_err or (JournalWriteStatus.REFUSED, "changed_headers")
            if (
                existing is not None
                and existing.state is JournalChangeState.PLANNED
                and reason in ("row_not_empty", "before_mismatch")
            ):
                rec_state, rec_reason = self._classify_read_state(
                    cells_before=existing.cells_before,
                    cells_after=existing.cells_after,
                    after_grids=before_grids,
                )
                if rec_state is not JournalChangeState.PLANNED:
                    hint = (
                        "" if rec_state is JournalChangeState.WRITTEN else _MESSAGES[rec_reason]
                    )
                    try:
                        self._change_log.set_state(
                            existing.change_id, rec_state, updated_at=now, hint=hint
                        )
                    except JournalChangeLogError:
                        return _result(
                            JournalWriteStatus.UNKNOWN,
                            "change_log_error",
                            change_id=existing.change_id,
                        )
                    if rec_state is JournalChangeState.WRITTEN:
                        return _result(
                            JournalWriteStatus.ALREADY_WRITTEN,
                            "already_written",
                            change_id=existing.change_id,
                            state=JournalChangeState.WRITTEN,
                        )
                    return _result(
                        JournalWriteStatus.UNKNOWN,
                        rec_reason,
                        change_id=existing.change_id,
                        state=JournalChangeState.UNKNOWN,
                    )
            return _result(status, reason, change_id=request.change_id)

        written_ranges = tuple(str(entry["range"]) for entry in entries)
        if existing is not None:
            if not _same_plan(
                existing.cells_before, existing.cells_after, cells_before, cells_after
            ):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "change_id_conflict",
                    change_id=request.change_id,
                )
        else:
            try:
                self._change_log.record_planned(
                    change_id=request.change_id,
                    tool=request.tool,
                    spreadsheet_id_hash=workbook_hash,
                    cells_before=cells_before,
                    cells_after=cells_after,
                    recorded_at=now,
                )
            except JournalChangeLogError as exc:
                reason = (
                    "change_id_conflict" if exc.code == "conflict" else "change_log_error"
                )
                return _result(
                    JournalWriteStatus.REFUSED, reason, change_id=request.change_id
                )

        if self._config.has_layout:
            assert sheet_ids is not None
            ok, err_status, err_reason = self._post_spreadsheet_batch_update(
                self._typed_requests(cells_after, sheet_ids)
            )
        else:
            ok, err_status, err_reason = self._post_batch_update(entries)
        if not ok:
            assert err_status is not None and err_reason is not None
            if err_status is JournalWriteStatus.REFUSED:
                try:
                    self._change_log.set_state(
                        request.change_id,
                        JournalChangeState.PLANNED,
                        updated_at=now,
                        hint=_MESSAGES["rejected_before_write"],
                    )
                except JournalChangeLogError:
                    return _result(
                        JournalWriteStatus.UNKNOWN,
                        "change_log_error",
                        change_id=request.change_id,
                        written_ranges=written_ranges,
                    )
                return _result(
                    JournalWriteStatus.REFUSED,
                    err_reason,
                    change_id=request.change_id,
                    state=JournalChangeState.PLANNED,
                    written_ranges=written_ranges,
                    safe_to_repeat=True,
                )
            try:
                self._change_log.set_state(
                    request.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=_MESSAGES[err_reason],
                )
            except JournalChangeLogError:
                pass
            return _result(
                JournalWriteStatus.UNKNOWN,
                err_reason,
                change_id=request.change_id,
                state=JournalChangeState.UNKNOWN,
                written_ranges=written_ranges,
            )

        after_grids, readback_err = self._read_tabs(roles)
        if readback_err is not None or after_grids is None:
            try:
                self._change_log.set_state(
                    request.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=_MESSAGES["readback_failed"],
                )
            except JournalChangeLogError:
                pass
            return _result(
                JournalWriteStatus.UNKNOWN,
                "readback_failed",
                change_id=request.change_id,
                state=JournalChangeState.UNKNOWN,
                written_ranges=written_ranges,
            )

        new_state, reason = self._classify_read_state(
            cells_before=cells_before,
            cells_after=cells_after,
            after_grids=after_grids,
            before_grids=before_grids,
        )
        hint = "" if new_state is JournalChangeState.WRITTEN else _MESSAGES[reason]
        try:
            self._change_log.set_state(
                request.change_id, new_state, updated_at=now, hint=hint
            )
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.UNKNOWN,
                "change_log_error",
                change_id=request.change_id,
                written_ranges=written_ranges,
            )
        if new_state is JournalChangeState.WRITTEN:
            return _result(
                JournalWriteStatus.WRITTEN,
                "written",
                change_id=request.change_id,
                state=JournalChangeState.WRITTEN,
                written_ranges=written_ranges,
            )
        if new_state is JournalChangeState.PLANNED:
            return _result(
                JournalWriteStatus.SAFE_TO_REPEAT,
                "safe_to_repeat",
                change_id=request.change_id,
                state=JournalChangeState.PLANNED,
                written_ranges=written_ranges,
                safe_to_repeat=True,
                retryable=True,
            )
        return _result(
            JournalWriteStatus.UNKNOWN,
            reason,
            change_id=request.change_id,
            state=JournalChangeState.UNKNOWN,
            written_ranges=written_ranges,
        )

    def _preflight_depot_insert(
        self,
        request: JournalWriteRequest,
        depot_insert: DepotRowInsert,
    ) -> str | None:
        """Validate a composite new-position write before any network call."""
        if not isinstance(depot_insert, DepotRowInsert):
            return "invalid_request"
        if JournalTabRole.DEPOT not in self._config.tab_policies:
            return "tab_not_configured"
        depot_policy = self._config.tab_policies[JournalTabRole.DEPOT]
        if (
            type(depot_insert.insert_row) is not int
            or type(depot_insert.neighbour_row) is not int
            or type(depot_insert.block_first_row) is not int
            or type(depot_insert.block_last_row) is not int
        ):
            return "invalid_request"
        if (
            depot_insert.block_first_row < DEPOT_MIN_INSERT_ROW
            or depot_insert.insert_row < DEPOT_MIN_INSERT_ROW
            or depot_insert.neighbour_row < DEPOT_MIN_INSERT_ROW
            or depot_insert.insert_row > depot_insert.block_last_row
            or depot_insert.neighbour_row != depot_insert.insert_row - 1
            or depot_insert.neighbour_row < depot_insert.block_first_row
            or depot_insert.block_last_row + 1 > depot_policy.max_rows
        ):
            return "row_out_of_bounds"
        if not depot_insert.after or not isinstance(depot_insert.after, Mapping):
            return "invalid_request"
        allowed_headers = {_normal_header(h) for h in depot_policy.expected_headers}
        seen_norm: set[str] = set()
        for col_name, val in depot_insert.after.items():
            if type(col_name) is not str or not isinstance(val, JournalCellValue):
                return "invalid_cell_value"
            norm = _normal_header(col_name)
            if norm not in allowed_headers or norm in seen_norm:
                return "forbidden_column"
            if val.kind is CellKind.EMPTY:
                return "invalid_request"
            if norm in DEPOT_FORBIDDEN_COLUMNS and val.kind is not CellKind.FORMULA:
                return "forbidden_column"
            seen_norm.add(norm)
        for row_change in request.rows:
            if row_change.tab is JournalTabRole.DEPOT:
                return "depot_insert_forbidden"
            if row_change.mode is not RowWriteMode.APPEND_EMPTY:
                return "invalid_request"
        return self._preflight_rows(request)

    def _group_update_cells_requests(
        self,
        *,
        sheet_id: int,
        row_number: int,
        col_values: Mapping[int, JournalCellValue],
    ) -> list[dict[str, object]]:
        """Build minimal contiguous ``updateCells`` requests preserving untouched cells."""
        def is_date(col: int) -> bool:
            """Return True when this cell also needs a date format to be shown as a date."""
            return self._config.has_layout and col_values[col].kind is CellKind.DATE

        runs: list[list[int]] = []
        for col in sorted(col_values):
            if runs and col == runs[-1][-1] + 1 and is_date(col) == is_date(runs[-1][-1]):
                runs[-1].append(col)
            else:
                runs.append([col])
        requests: list[dict[str, object]] = []
        for run in runs:
            # Dates get their own request because ``fields`` applies to every cell in it.
            cell_format = (
                {"userEnteredFormat": {"numberFormat": {"type": "DATE"}}} if is_date(run[0]) else {}
            )
            requests.append({
                "updateCells": {
                    "start": {
                        "sheetId": sheet_id,
                        "rowIndex": row_number - 1,
                        "columnIndex": run[0],
                    },
                    "rows": [
                        {
                            "values": [
                                {
                                    "userEnteredValue": col_values[c].to_user_entered_value(),
                                    **cell_format,
                                }
                                for c in run
                            ]
                        }
                    ],
                    "fields": (
                        "userEnteredValue,userEnteredFormat.numberFormat"
                        if cell_format
                        else "userEnteredValue"
                    ),
                }
            })
        return requests

    def _typed_requests(
        self,
        cells: Sequence[LoggedCell],
        sheet_ids: Mapping[JournalTabRole, int],
    ) -> list[dict[str, object]]:
        """Build the ``updateCells`` requests of one change set across all its tabs."""
        by_row: dict[tuple[JournalTabRole, int], dict[int, JournalCellValue]] = {}
        for cell in cells:
            by_row.setdefault((cell.tab, cell.row), {})[cell.col_index] = cell.value
        return [
            request
            for (role, row), col_values in by_row.items()
            for request in self._group_update_cells_requests(
                sheet_id=sheet_ids[role], row_number=row, col_values=col_values
            )
        ]

    def _post_spreadsheet_batch_update(
        self,
        requests: list[dict[str, object]],
    ) -> tuple[bool, JournalWriteStatus | None, str | None]:
        """Execute one atomic ``spreadsheets:batchUpdate`` request."""
        assert self._config.spreadsheet_id is not None
        assert self._session is not None
        url = (
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(self._config.spreadsheet_id, safe='')}:batchUpdate"
        )
        try:
            with sheet_write_slot(self._journal_db_path), _private_transport_diagnostics():
                response = self._session.post(
                    url,
                    json={"requests": requests},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = response.status_code
                    if type(status) is not int:
                        return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"
                    if status in (400, 401, 403, 404):
                        return False, JournalWriteStatus.REFUSED, _http_error_code(status)
                    if status != 200:
                        return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"
                    payload = response.json(
                        parse_float=Decimal, parse_constant=_reject_constant
                    )
                finally:
                    response.close()
        except JournalDbError:
            return False, JournalWriteStatus.REFUSED, "journal_db_write_guard"
        except Exception:
            return False, JournalWriteStatus.UNKNOWN, "write_outcome_unknown"

        if not isinstance(payload, dict):
            return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
        replies = payload.get("replies")
        if not isinstance(replies, list) or len(replies) != len(requests):
            return False, JournalWriteStatus.UNKNOWN, "write_response_mismatch"
        return True, None, None

    def _request_matches_depot_insert_record(
        self,
        request: JournalWriteRequest,
        depot_insert: DepotRowInsert,
        record: JournalChangeRecord,
    ) -> bool:
        """Return True when ``request`` + ``depot_insert`` exactly match ``record``."""
        req_pairs: dict[tuple[JournalTabRole, int, str], JournalCellValue] = {}
        for row_change in request.rows:
            for col_name, new_val in row_change.after.items():
                req_pairs[(row_change.tab, row_change.row, _normal_header(col_name))] = new_val
        for col_name, new_val in depot_insert.after.items():
            req_pairs[(JournalTabRole.DEPOT, depot_insert.insert_row, _normal_header(col_name))] = (
                new_val
            )
        rec_pairs = {
            (cell.tab, cell.row, _normal_header(cell.column)): cell.value
            for cell in record.cells_after
        }
        if set(req_pairs) != set(rec_pairs):
            return False
        return all(req_pairs[key].same_value(rec_pairs[key]) for key in req_pairs)

    def apply_with_depot_insert(
        self,
        request: JournalWriteRequest,
        *,
        depot_insert: DepotRowInsert,
        grant: JournalWriteGrant | None = None,
    ) -> JournalWriteResult:
        """Apply append rows plus one guarded ``Depot`` row insert in one HTTP request.

        Uses ``spreadsheets:batchUpdate`` (``insertDimension`` + typed
        ``updateCells``) so user-supplied strings starting with ``=`` remain
        literal ``stringValue`` entries and only adapted neighbour formulas use
        ``formulaValue``. Logs every cell in the SQLite change log and verifies
        all written cells, blank ``geprueft``, copied formulas and shifted sum
        formulas on read-back.
        """
        if not isinstance(request, JournalWriteRequest):
            return _result(JournalWriteStatus.REFUSED, "invalid_request")
        preflight_err = self._preflight_common(
            change_id=request.change_id, tool=request.tool, grant=grant
        )
        if preflight_err is not None:
            return _result(JournalWriteStatus.REFUSED, preflight_err)
        row_err = self._preflight_depot_insert(request, depot_insert)
        if row_err is not None:
            return _result(JournalWriteStatus.REFUSED, row_err, change_id=request.change_id)

        assert self._change_log is not None and self._config.spreadsheet_id is not None
        workbook_hash = _compute_workbook_hash(self._config.spreadsheet_id)
        try:
            existing = self._change_log.get(request.change_id)
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.REFUSED, "change_log_error", change_id=request.change_id
            )
        now = self._clock().astimezone(UTC)
        if existing is not None:
            if not hmac.compare_digest(existing.spreadsheet_id_hash, workbook_hash):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "wrong_workbook",
                    change_id=request.change_id,
                )
            if existing.tool != request.tool or not self._request_matches_depot_insert_record(
                request, depot_insert, existing
            ):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "change_id_conflict",
                    change_id=request.change_id,
                )
            if existing.state is JournalChangeState.WRITTEN:
                return _result(
                    JournalWriteStatus.ALREADY_WRITTEN,
                    "already_written",
                    change_id=request.change_id,
                    state=JournalChangeState.WRITTEN,
                )
            if existing.state is JournalChangeState.UNKNOWN:
                return self._reconcile_record(existing, now)

        roles = tuple(dict.fromkeys([*(row.tab for row in request.rows), JournalTabRole.DEPOT]))
        before_grids, sheet_ids, read_err = self._read_tabs_full(roles, include_sheet_ids=True)
        if read_err is not None or before_grids is None or sheet_ids is None:
            return _result(
                JournalWriteStatus.REFUSED,
                read_err or "sheet_invalid_response",
                change_id=request.change_id,
            )

        append_before, append_after, _, plan_err = self._plan_from_snapshot(request, before_grids)
        if plan_err is not None or append_before is None or append_after is None:
            status, reason = plan_err or (JournalWriteStatus.REFUSED, "changed_headers")
            return _result(status, reason, change_id=request.change_id)

        depot_policy = self._config.tab_policies[JournalTabRole.DEPOT]
        depot_rows = before_grids[JournalTabRole.DEPOT]
        depot_map, depot_hdr_err = _validate_tab_headers(depot_rows, depot_policy)
        if depot_hdr_err is not None or depot_map is None:
            return _result(
                JournalWriteStatus.REFUSED,
                depot_hdr_err or "changed_headers",
                change_id=request.change_id,
            )

        # Verify neighbour formulas and sum rows match the preview snapshot exactly.
        for col_name, expected_formula in depot_insert.expected_neighbour_formulas.items():
            col_idx = depot_map.get(_normal_header(col_name))
            if col_idx is None:
                return _result(
                    JournalWriteStatus.REFUSED, "changed_headers", change_id=request.change_id
                )
            live = _cell_at(depot_rows, depot_insert.neighbour_row - 1, col_idx)
            if live.formula != expected_formula:
                return _result(
                    JournalWriteStatus.CONFLICT, "before_mismatch", change_id=request.change_id
                )
        for sum_row, sum_formulas in depot_insert.expected_sum_rows:
            for col_name, expected_formula in sum_formulas.items():
                col_idx = depot_map.get(_normal_header(col_name))
                if col_idx is None:
                    return _result(
                        JournalWriteStatus.REFUSED, "changed_headers", change_id=request.change_id
                    )
                live = _cell_at(depot_rows, sum_row - 1, col_idx)
                if live.formula != expected_formula:
                    return _result(
                        JournalWriteStatus.CONFLICT, "before_mismatch", change_id=request.change_id
                    )

        cells_before = list(append_before)
        cells_after = list(append_after)
        depot_col_values: dict[int, JournalCellValue] = {}
        written_range_list: list[str] = []
        for col_name, new_val in depot_insert.after.items():
            norm = _normal_header(col_name)
            col_idx = depot_map[norm]
            range_a1 = (
                f"{_quote_sheet_title(depot_policy.sheet_title)}!"
                f"{_col_letter(col_idx)}{depot_insert.insert_row}"
            )
            cells_before.append(
                LoggedCell(
                    tab=JournalTabRole.DEPOT,
                    row=depot_insert.insert_row,
                    column=col_name,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=JournalCellValue.empty(),
                )
            )
            cells_after.append(
                LoggedCell(
                    tab=JournalTabRole.DEPOT,
                    row=depot_insert.insert_row,
                    column=col_name,
                    col_index=col_idx,
                    range_a1=range_a1,
                    value=new_val,
                )
            )
            depot_col_values[col_idx] = new_val
        cells_before.sort(key=lambda c: (c.tab.value, c.row, c.col_index))
        cells_after.sort(key=lambda c: (c.tab.value, c.row, c.col_index))

        # Build the single atomic spreadsheets:batchUpdate request.
        depot_sheet_id = sheet_ids[JournalTabRole.DEPOT]
        batch_requests: list[dict[str, object]] = [
            {
                "insertDimension": {
                    "range": {
                        "sheetId": depot_sheet_id,
                        "dimension": "ROWS",
                        "startIndex": depot_insert.insert_row - 1,
                        "endIndex": depot_insert.insert_row,
                    },
                    "inheritFromBefore": True,
                }
            }
        ]
        batch_requests.extend(
            self._group_update_cells_requests(
                sheet_id=depot_sheet_id,
                row_number=depot_insert.insert_row,
                col_values=depot_col_values,
            )
        )
        written_range_list.extend(
            str(entry["range"])
            for entry in _group_row_targets(
                depot_policy.sheet_title,
                depot_insert.insert_row,
                {idx: idx for idx in depot_col_values},
            )
        )
        for row_change in request.rows:
            policy = self._config.tab_policies[row_change.tab]
            col_map, _ = _validate_tab_headers(before_grids[row_change.tab], policy)
            assert col_map is not None
            row_col_values = {
                col_map[_normal_header(col_name)]: new_val
                for col_name, new_val in row_change.after.items()
            }
            batch_requests.extend(
                self._group_update_cells_requests(
                    sheet_id=sheet_ids[row_change.tab],
                    row_number=row_change.row,
                    col_values=row_col_values,
                )
            )
            written_range_list.extend(
                str(entry["range"])
                for entry in _group_row_targets(
                    policy.sheet_title,
                    row_change.row,
                    {idx: idx for idx in row_col_values},
                )
            )
        written_ranges = tuple(written_range_list)

        if existing is not None:
            if not _same_plan(
                existing.cells_before, existing.cells_after, cells_before, cells_after
            ):
                return _result(
                    JournalWriteStatus.REFUSED,
                    "change_id_conflict",
                    change_id=request.change_id,
                )
        else:
            try:
                self._change_log.record_planned(
                    change_id=request.change_id,
                    tool=request.tool,
                    spreadsheet_id_hash=workbook_hash,
                    cells_before=cells_before,
                    cells_after=cells_after,
                    recorded_at=now,
                )
            except JournalChangeLogError as exc:
                reason = (
                    "change_id_conflict" if exc.code == "conflict" else "change_log_error"
                )
                return _result(
                    JournalWriteStatus.REFUSED, reason, change_id=request.change_id
                )

        ok, err_status, err_reason = self._post_spreadsheet_batch_update(batch_requests)
        if not ok:
            assert err_status is not None and err_reason is not None
            if err_status is JournalWriteStatus.REFUSED:
                try:
                    self._change_log.set_state(
                        request.change_id,
                        JournalChangeState.PLANNED,
                        updated_at=now,
                        hint=_MESSAGES["rejected_before_write"],
                    )
                except JournalChangeLogError:
                    return _result(
                        JournalWriteStatus.UNKNOWN,
                        "change_log_error",
                        change_id=request.change_id,
                        written_ranges=written_ranges,
                    )
                return _result(
                    JournalWriteStatus.REFUSED,
                    err_reason,
                    change_id=request.change_id,
                    state=JournalChangeState.PLANNED,
                    written_ranges=written_ranges,
                    safe_to_repeat=True,
                )
            try:
                self._change_log.set_state(
                    request.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=_MESSAGES[err_reason],
                )
            except JournalChangeLogError:
                pass
            return _result(
                JournalWriteStatus.UNKNOWN,
                err_reason,
                change_id=request.change_id,
                state=JournalChangeState.UNKNOWN,
                written_ranges=written_ranges,
            )

        after_grids, readback_err = self._read_tabs(roles)
        if readback_err is not None or after_grids is None:
            try:
                self._change_log.set_state(
                    request.change_id,
                    JournalChangeState.UNKNOWN,
                    updated_at=now,
                    hint=_MESSAGES["readback_failed"],
                )
            except JournalChangeLogError:
                pass
            return _result(
                JournalWriteStatus.UNKNOWN,
                "readback_failed",
                change_id=request.change_id,
                state=JournalChangeState.UNKNOWN,
                written_ranges=written_ranges,
            )

        # Verify every written cell, blank geprueft and preserved/shifted Depot formulas.
        from portfolio_dashboard.depot_row_plan import shift_formula_for_row_insert

        new_state = JournalChangeState.WRITTEN
        reason = "written"
        for role, rows in after_grids.items():
            _, hdr_err = _validate_tab_headers(rows, self._config.tab_policies[role])
            if hdr_err is not None:
                new_state, reason = JournalChangeState.UNKNOWN, "diverged_unknown"
                break
        if new_state is JournalChangeState.WRITTEN:
            after_depot = after_grids[JournalTabRole.DEPOT]
            for sum_row, sum_formulas in depot_insert.expected_sum_rows:
                for col_name, old_formula in sum_formulas.items():
                    col_idx = depot_map[_normal_header(col_name)]
                    expected_shifted = shift_formula_for_row_insert(
                        old_formula,
                        insert_row=depot_insert.insert_row,
                        target_sheet=depot_policy.sheet_title,
                    )
                    if _cell_at(after_depot, sum_row, col_idx).formula != expected_shifted:
                        new_state, reason = JournalChangeState.UNKNOWN, "formula_not_preserved"
                        break
                if new_state is not JournalChangeState.WRITTEN:
                    break
        if new_state is JournalChangeState.WRITTEN:
            after_depot = after_grids[JournalTabRole.DEPOT]
            for col_name, old_formula in depot_insert.expected_neighbour_formulas.items():
                col_idx = depot_map[_normal_header(col_name)]
                expected_neighbour = shift_formula_for_row_insert(
                    old_formula,
                    insert_row=depot_insert.insert_row,
                    target_sheet=depot_policy.sheet_title,
                )
                if (
                    _cell_at(after_depot, depot_insert.neighbour_row - 1, col_idx).formula
                    != expected_neighbour
                ):
                    new_state, reason = JournalChangeState.UNKNOWN, "formula_not_preserved"
                    break
        if new_state is JournalChangeState.WRITTEN and JournalTabRole.INSTRUMENTS in after_grids:
            inst_map, _ = _validate_tab_headers(
                after_grids[JournalTabRole.INSTRUMENTS],
                self._config.tab_policies[JournalTabRole.INSTRUMENTS],
            )
            assert inst_map is not None
            geprueft_idx = inst_map["geprueft"]
            for row_change in request.rows:
                if row_change.tab is JournalTabRole.INSTRUMENTS:
                    g_cell = _cell_at(
                        after_grids[JournalTabRole.INSTRUMENTS],
                        row_change.row - 1,
                        geprueft_idx,
                    )
                    if not g_cell.is_completely_empty:
                        new_state, reason = JournalChangeState.UNKNOWN, "diverged_unknown"
                        break
        if new_state is JournalChangeState.WRITTEN:
            matched_after = sum(
                1
                for new_cell in cells_after
                if new_cell.value.matches_cell(
                    _cell_at(after_grids[new_cell.tab], new_cell.row - 1, new_cell.col_index)
                )
            )
            if matched_after != len(cells_after):
                new_state = JournalChangeState.UNKNOWN
                reason = "partial_write_unknown" if matched_after > 0 else "diverged_unknown"

        hint = "" if new_state is JournalChangeState.WRITTEN else _MESSAGES[reason]
        try:
            self._change_log.set_state(request.change_id, new_state, updated_at=now, hint=hint)
        except JournalChangeLogError:
            return _result(
                JournalWriteStatus.UNKNOWN,
                "change_log_error",
                change_id=request.change_id,
                written_ranges=written_ranges,
            )
        if new_state is JournalChangeState.WRITTEN:
            return _result(
                JournalWriteStatus.WRITTEN,
                "written",
                change_id=request.change_id,
                state=JournalChangeState.WRITTEN,
                written_ranges=written_ranges,
            )
        return _result(
            JournalWriteStatus.UNKNOWN,
            reason,
            change_id=request.change_id,
            state=JournalChangeState.UNKNOWN,
            written_ranges=written_ranges,
        )
