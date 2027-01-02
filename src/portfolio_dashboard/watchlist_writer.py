"""Opt-in server-side Sheets writer for validated Watchlist memberships (#544).

Kept strictly separate from the read-only ``sheets_session.py`` and
``sheets_adapter.py`` paths so dashboard readers retain
``spreadsheets.readonly``. Synchronizes a validated
:class:`~portfolio_dashboard.watchlist_identity.WatchlistCandidate` against a
single configured workbook using fresh value+formula reads, exact header and
layout checks, literal ``RAW`` string writes and read-back verification.

Residual access note (see ``docs/WATCHLIST_WRITER.md``): Google Sheets file
sharing can grant broader write access than individual cells. The field and
range allowlists, owner/workbook grant checks, blank ``geprueft`` invariant and
formula-preservation checks are enforced here in the adapter.
"""

from __future__ import annotations

import copy
import hmac
import json
import os
import re
import sqlite3
import stat
import threading
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qs, quote, urlsplit

from requests.exceptions import Timeout

from portfolio_dashboard.analysis_report_store import (
    _FORBIDDEN_CONTROL_RE,
    _HEX32_RE,
    IdentityStatus,
    _check_forbidden_location,
    _check_private_regular,
    _normalize_forbidden_roots,
)
from portfolio_dashboard.config import (
    ConfigurationError,
    WatchlistRange,
    _required,
    _text,
    parse_watchlist_range,
)
from portfolio_dashboard.journal_db.database import JournalDbError, sheet_write_slot
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_parser import NumberLocale, _normal_header
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    INSTRUMENTS_RANGE,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    TableSchemaError,
    _columns,
    _isin,
    parse_tables,
)
from portfolio_dashboard.sheets_adapter import (
    _private_transport_diagnostics,
    _reject_constant,
    _timeout,
)
from portfolio_dashboard.watchlist_identity import (
    InstrumentProposal,
    ProvisionalMatch,
    ResolutionAction,
    WatchlistCandidate,
    WatchlistLayout,
    WatchlistProposal,
    resolve_watchlist_candidate,
)
from portfolio_dashboard.watchlist_refresh import MAX_WATCHLIST_ROWS
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    OPTIONAL_HEADERS,
    WatchlistRowStatus,
    parse_watchlist_rows,
)

SHEETS_WRITE_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
TUPLE_ASSOC_FILENAME = "watchlist_tuple_intents.sqlite3"
TUPLE_ASSOC_APP_ID = 0x574C5441  # "WLTA"
TUPLE_ASSOC_SCHEMA_VERSION = 1
_INSTRUMENT_MAX_ROWS = 2_000
_INSTRUMENT_COLUMN_COUNT = len(INSTRUMENT_COLUMNS)
_DISALLOWED_WATCHLIST_TABS = frozenset({
    "instrumente",
    "transaktionen",
    "kurse_manuell",
    "derivate",
})
_READ_FIELDS = (
    "sheets(properties(title),"
    "data(startRow,startColumn,rowData(values("
    "userEnteredValue,effectiveValue,effectiveFormat/numberFormat/type))))"
)
_SPREADSHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_A1_RANGE_RE = re.compile(
    r"^(?P<sheet>'(?:[^']|'')+'|[^'!\r\n]+)!"
    r"(?P<c1>[A-Z])(?P<r1>[1-9][0-9]*)"
    r"(?::(?P<c2>[A-Z])(?P<r2>[1-9][0-9]*))?$"
)
_VALUE_TYPES = {
    "numberValue": (int, Decimal),
    "stringValue": (str,),
    "boolValue": (bool,),
    "errorValue": (dict,),
}
_BASIC_FIELDS = ("name", "sheet_price_eur", "sheet_change_percent", "sheet_net_change_eur")
_OPTIONAL_FIELDS = (
    "ticker", "instrument_type", "symbol", "exchange", "currency", "category", "isin",
)
_MAPPING_FIELDS = ("symbol", "exchange", "currency")
_INPUT_FIELDS = ("name", "isin")
_FORBIDDEN_INSTRUMENT_WRITE_FIELDS = frozenset({
    "geprueft", "basiswert_isin", "google_symbol",
})
_MAX_TEXT_LENGTHS = {
    "name": 200,
    "category": 80,
    "share_class": 80,
    "ticker": 32,
}
_REFUSAL_REVIEW_REASONS = frozenset({
    "unsupported_security_type",
    "incompatible_share_metadata",
    "invalid_isin",
    "invalid_symbol",
    "unsupported_venue",
    "invalid_currency",
    "symbol_venue_conflict",
    "currency_venue_conflict",
    "incomplete_listing_tuple",
    "missing_master_data",
    "missing_equity_form",
    "missing_share_class",
    "layout_missing_isin_column",
    "layout_missing_mapping_columns",
    "formula_layout_requires_isin",
})

_DDL_TUPLE_LINKS = (
    "CREATE TABLE tuple_intent_links ("
    "symbol TEXT NOT NULL CHECK (length(symbol) > 0 AND symbol = upper(trim(symbol))), "
    "venue TEXT NOT NULL CHECK (length(venue) > 0 AND venue = upper(trim(venue))), "
    "currency TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(trim(currency))), "
    "intent_id TEXT NOT NULL UNIQUE "
    "CHECK (length(intent_id) = 32 AND intent_id NOT GLOB '*[^0-9a-f]*'), "
    "report_id TEXT NOT NULL "
    "CHECK (length(report_id) = 32 AND report_id NOT GLOB '*[^0-9a-f]*'), "
    "state TEXT NOT NULL CHECK (state IN ('prepared', 'confirmed', 'unknown')), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "PRIMARY KEY (symbol, venue, currency))"
)
_TUPLE_SCHEMA = [("table", "tuple_intent_links", _DDL_TUPLE_LINKS)]

_MESSAGES = {
    "journal_db_write_guard": (
        "Das Sheet ist gesperrt. Die Journaldatenbank ist aktiv oder ihre Aktiv-Markierung konnte nicht geprüft werden."
    ),
    "writer_disabled": "Watchlist-Schreibzugriff ist deaktiviert.",
    "missing_grant": "Schreibfreigabe fehlt.",
    "invalid_grant": "Schreibfreigabe ist ungültig.",
    "owner_mismatch": "Schreibfreigabe gehört nicht zum konfigurierten Besitzer.",
    "wrong_workbook": "Schreibfreigabe passt nicht zur konfigurierten Arbeitsmappe.",
    "grant_mismatch": "Schreibfreigabe passt nicht zu Auftrag oder Bericht.",
    "invalid_request": "Ungültige Schreibanfrage.",
    "invalid_range": "Konfigurierter Watchlist-Bereich ist ungültig oder nicht zulässig.",
    "invalid_cell_text": "Unzulässiger oder zu langer Zelltext.",
    "unexpected_tab": "Unerwartetes oder fehlendes Tabellenblatt in der Antwort.",
    "changed_headers": "Tabellenüberschriften wurden geändert oder sind ungültig.",
    "incompatible_layout": "Watchlist-Layout oder Formeln sind nicht kompatibel.",
    "partial_existing_instrument": (
        "Unvollständige oder doppelte Zeile in Instrumente gefunden; keine automatische Reparatur."
    ),
    "partial_existing_watchlist_row": (
        "Unvollständige Zeile in der Watchlist gefunden; keine automatische Änderung."
    ),
    "instrument_write_not_permitted": "Das Anlegen neuer Zeilen in Instrumente ist nicht freigegeben.",
    "association_store_required": (
        "Privater Zuordnungsspeicher ist für Vorschläge ohne ISIN erforderlich."
    ),
    "association_store_error": "Privater Zuordnungsspeicher konnte nicht aktualisiert werden.",
    "tuple_intent_conflict": (
        "Für dieses Listing liegt bereits ein abweichender offener Auftrag ohne ISIN vor."
    ),
    "uncertain_previous_write": (
        "Früherer Schreibversuch für dieses Listing hat keinen bestätigten Status; kein automatischer Neuversuch."
    ),
    "watchlist_range_full": "Im Watchlist-Bereich ist keine kompatible freie Zeile mehr verfügbar.",
    "instrument_range_full": "In Instrumente ist keine freie Zeile mehr verfügbar.",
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
    "write_outcome_unknown": (
        "Schreibantwort ist unsicher; Ergebnis unbekannt, kein automatischer Neuversuch."
    ),
    "write_response_mismatch": (
        "Schreibantwort stimmt nicht mit dem angeforderten Bereich überein; Ergebnis unbekannt."
    ),
    "readback_failed": (
        "Rückleseprüfung nach dem Schreiben fehlgeschlagen; Ergebnis unbekannt."
    ),
    "verification_mismatch": (
        "Rückgelesene Zellen weichen vom erwarteten literalen Inhalt ab; Ergebnis unbekannt."
    ),
    "formula_not_preserved": (
        "Vorhandene Formel wurde nach dem Schreiben verändert; Ergebnis unbekannt."
    ),
    "concurrent_divergence": (
        "Abweichende Daten wurden gleichzeitig im Sheet erkannt; Konflikt."
    ),
}

_ASSOC_ERRORS = {
    "path": "Privater Zuordnungsspeicher benötigt ein eigenes absolutes Verzeichnis.",
    "permissions": (
        "Privater Zuordnungsspeicher verweigert: Verzeichnis 0700 und Datei 0600 ohne Symlinks erforderlich."
    ),
    "incompatible": "Zuordnungsdatenbank hat ein inkompatibles Schema.",
    "corrupt": "Zuordnungsdatenbank ist beschädigt.",
    "conflict": "Abweichende Zuordnung für dieses Listing bereits vorhanden.",
    "invalid_input": "Ungültige Eingabe für den Zuordnungsspeicher.",
    "busy": "Zuordnungsspeicher ist gesperrt.",
}


class SheetsWriterCredentialError(ValueError):
    """Neutral credential error; never leaks key material, emails or paths."""


class TupleAssociationError(ValueError):
    """Neutral error raised by private ISIN-less tuple-to-intent stores."""

    def __init__(self, code: str) -> None:
        """:param code: Stable error code from ``_ASSOC_ERRORS``."""
        self.code = code
        super().__init__(_ASSOC_ERRORS[code])


class MembershipWriteStatus(StrEnum):
    """Distinct outcome categories of one bounded Watchlist sync attempt."""

    WRITTEN = "written"
    ALREADY_PRESENT = "already_present"
    CONFLICT = "conflict"
    REFUSED = "refused"
    UNKNOWN = "unknown"


class TupleAssociationState(StrEnum):
    """Lifecycle state of an ISIN-less tuple-to-intent reconciliation link."""

    PREPARED = "prepared"
    CONFIRMED = "confirmed"
    UNKNOWN = "unknown"


class WriterResponse(Protocol):
    """Minimal HTTP response surface used by the Sheets writer adapter."""

    status_code: int

    def json(self, **kwargs: object) -> object: ...

    def close(self) -> None: ...


class SheetsWriterSession(Protocol):
    """Host-authorized Sheets transport limited to the single opt-in writer scope."""

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> WriterResponse: ...

    def post(
        self,
        url: str,
        *,
        json: dict[str, object],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> WriterResponse: ...


@dataclass(frozen=True, slots=True)
class WatchlistWriterConfig:
    """Server-side configuration restricting writes to one fixed workbook and range."""

    enabled: bool = False
    spreadsheet_id: str | None = field(default=None, repr=False)
    watchlist_range: str | None = field(default=None, repr=False)
    allow_new_instruments: bool = False
    expected_owner_ref: str | None = field(default=None, repr=False)
    timeout_seconds: float = 10.0
    max_watchlist_rows: int = MAX_WATCHLIST_ROWS

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or type(self.allow_new_instruments) is not bool:
            raise ConfigurationError("Konfiguration ungültig: Watchlist-Schreibschalter.")
        object.__setattr__(self, "timeout_seconds", _timeout(self.timeout_seconds))
        if (
            type(self.max_watchlist_rows) is not int
            or not 2 <= self.max_watchlist_rows <= MAX_WATCHLIST_ROWS
        ):
            raise ConfigurationError("Konfiguration ungültig: Watchlist-Zeilenlimit.")
        if self.expected_owner_ref is not None and (
            not isinstance(self.expected_owner_ref, str)
            or not _SHA256_RE.fullmatch(self.expected_owner_ref)
        ):
            raise ConfigurationError("Konfiguration ungültig: Besitzerbindung.")
        if not self.enabled:
            return
        if not isinstance(self.spreadsheet_id, str) or not _SPREADSHEET_ID_RE.fullmatch(
            self.spreadsheet_id
        ):
            raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_SHEET_ID.")
        parsed = _validated_watchlist_range(
            self.watchlist_range, max_rows=self.max_watchlist_rows
        )
        if parsed is None:
            raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_WATCHLIST_RANGE.")


def _unquote_sheet_title(raw_sheet: str) -> str:
    """Return the unquoted tab title from an A1 sheet token."""
    if raw_sheet.startswith("'") and raw_sheet.endswith("'"):
        return raw_sheet[1:-1].replace("''", "'")
    return raw_sheet


def _quote_sheet_title(title: str) -> str:
    """Quote a sheet title safely for Google Sheets A1 notation."""
    escaped = title.replace("'", "''")
    return f"'{escaped}'"


def _col_letter(index: int) -> str:
    """Convert a 0-based single-letter column index (0..25) to ``A..Z``."""
    return chr(ord("A") + index)


def _format_a1_range(
    sheet_title: str, start_col: int, start_row: int, end_col: int, end_row: int
) -> str:
    """Format a bounded single-row or rectangular A1 range with quoted tab name."""
    return (
        f"{_quote_sheet_title(sheet_title)}!"
        f"{_col_letter(start_col)}{start_row}:{_col_letter(end_col)}{end_row}"
    )


def _parse_a1_range(cell_range: object) -> tuple[str, int, int, int, int] | None:
    """Parse ``Tab!A1`` or ``Tab!A1:C5`` into ``(title, c1, r1, c2, r2)`` (0-based cols)."""
    if not isinstance(cell_range, str):
        return None
    match = _A1_RANGE_RE.fullmatch(cell_range)
    if match is None:
        return None
    title = _unquote_sheet_title(match.group("sheet"))
    c1 = ord(match.group("c1")) - ord("A")
    r1 = int(match.group("r1"))
    c2 = ord(match.group("c2")) - ord("A") if match.group("c2") is not None else c1
    r2 = int(match.group("r2")) if match.group("r2") is not None else r1
    if c2 < c1 or r2 < r1:
        return None
    return title, c1, r1, c2, r2


def _validated_watchlist_range(
    cell_range: object, *, max_rows: int = MAX_WATCHLIST_ROWS
) -> tuple[WatchlistRange, str] | None:
    """Validate Watchlist range bounds and forbid journal/registry tab names."""
    try:
        parsed = parse_watchlist_range(cell_range)
    except ConfigurationError:
        return None
    if parsed.row_count < 2 or parsed.row_count > max_rows:
        return None
    raw_sheet = parsed.cell_range.rsplit("!", 1)[0]
    title = _unquote_sheet_title(raw_sheet)
    if not title or title.strip().casefold() in _DISALLOWED_WATCHLIST_TABS:
        return None
    return parsed, title


def _same_credentials_file(left: str, right: str) -> bool:
    """Return True when two paths resolve to or share the same credential file."""
    try:
        left_path = Path(left).expanduser()
        right_path = Path(right).expanduser()
        if left_path.resolve(strict=False) == right_path.resolve(strict=False):
            return True
        if left_path.exists() and right_path.exists():
            return os.path.samefile(left_path, right_path)
        return False
    except OSError:
        return left == right


def load_watchlist_writer_config(environ: Mapping[str, str]) -> WatchlistWriterConfig:
    """Load opt-in Watchlist writer configuration from process environment variables.

    Stays disabled unless ``REPORTS_ENABLED=1``, ``REPORTS_WRITER_ENABLED=1`` and
    ``WATCHLIST_WRITER_ENABLED=1`` are all explicitly set. Requires a distinct
    ``WATCHLIST_WRITER_CREDENTIALS_FILE`` and matching ``WATCHLIST_WRITER_SHEET_ID``.

    :param environ: Environment mapping to read.
    :return: Immutable :class:`WatchlistWriterConfig`.
    :raises ConfigurationError: On missing, conflicting or unsafe active settings.
    """
    if (
        _text(environ, "REPORTS_ENABLED") != "1"
        or _text(environ, "REPORTS_WRITER_ENABLED") != "1"
        or _text(environ, "WATCHLIST_WRITER_ENABLED") != "1"
    ):
        return WatchlistWriterConfig(enabled=False)

    sheet_id = _required(environ, "PORTFOLIO_SHEET_ID")
    writer_sheet_id = _required(environ, "WATCHLIST_WRITER_SHEET_ID")
    if not _SPREADSHEET_ID_RE.fullmatch(sheet_id):
        raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_SHEET_ID.")
    if not _SPREADSHEET_ID_RE.fullmatch(writer_sheet_id) or not hmac.compare_digest(
        sheet_id, writer_sheet_id
    ):
        raise ConfigurationError("Konfiguration ungültig: WATCHLIST_WRITER_SHEET_ID.")

    watchlist_range = _required(environ, "PORTFOLIO_WATCHLIST_RANGE")
    if _validated_watchlist_range(watchlist_range) is None:
        raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_WATCHLIST_RANGE.")

    writer_creds = _required(environ, "WATCHLIST_WRITER_CREDENTIALS_FILE")
    reader_creds = _text(environ, "PORTFOLIO_SHEETS_CREDENTIALS_FILE")
    if reader_creds and _same_credentials_file(writer_creds, reader_creds):
        raise ConfigurationError("Konfiguration ungültig: WATCHLIST_WRITER_CREDENTIALS_FILE.")

    issuer = _text(environ, "REPORTS_OIDC_ISSUER")
    subject = _text(environ, "REPORTS_OIDC_OWNER_SUBJECT")
    if bool(issuer) != bool(subject):
        raise ConfigurationError("Konfiguration ungültig: REPORTS_OIDC_OWNER_SUBJECT.")
    expected_owner_ref = compute_owner_ref(issuer, subject) if issuer and subject else None

    return WatchlistWriterConfig(
        enabled=True,
        spreadsheet_id=sheet_id,
        watchlist_range=watchlist_range,
        allow_new_instruments=_text(environ, "WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS") == "1",
        expected_owner_ref=expected_owner_ref,
    )


def _credential_error() -> SheetsWriterCredentialError:
    """Return a neutral credential error message."""
    return SheetsWriterCredentialError(
        "Schreib-Service-Account-Schlüssel fehlt, ist gesperrt oder ungültig."
    )


def build_writer_session(
    credentials_file: str,
    *,
    enabled: bool = False,
    readonly_credentials_file: str | None = None,
) -> Any:
    """Build an opt-in write-scoped ``AuthorizedSession`` separate from ``sheets_session``.

    Refuses while disabled or when the path matches ``readonly_credentials_file``.
    Never exposes file paths, parse errors or key material.

    :param credentials_file: Path to the dedicated writer service-account JSON key.
    :param enabled: Explicit opt-in flag; defaults to ``False``.
    :param readonly_credentials_file: Optional reader key path to forbid reuse.
    :return: ``AuthorizedSession`` scoped solely to ``SHEETS_WRITE_SCOPE``.
    """
    if enabled is not True or not isinstance(credentials_file, str) or not credentials_file.strip():
        raise _credential_error()
    if readonly_credentials_file is not None:
        if not isinstance(readonly_credentials_file, str) or _same_credentials_file(
            credentials_file, readonly_credentials_file
        ):
            raise _credential_error()
    try:
        info = json.loads(Path(credentials_file).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - never leak key contents or path
        raise _credential_error() from None
    return build_writer_session_from_info(info, enabled=enabled)


def build_writer_session_from_info(info: object, *, enabled: bool = False) -> Any:
    """Build an opt-in write-scoped ``AuthorizedSession`` from service-account fields.

    :param info: Mapping parsed from a dedicated writer service-account key.
    :param enabled: Explicit opt-in flag; defaults to ``False``.
    :return: ``AuthorizedSession`` scoped solely to ``SHEETS_WRITE_SCOPE``.
    """
    if enabled is not True:
        raise _credential_error()
    try:
        if not isinstance(info, Mapping) or info.get("type") != "service_account":
            raise ValueError
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account

        credentials = service_account.Credentials.from_service_account_info(
            dict(info), scopes=[SHEETS_WRITE_SCOPE]
        )
    except Exception:  # noqa: BLE001 - never leak key contents
        raise _credential_error() from None
    return AuthorizedSession(credentials)


@dataclass(frozen=True, slots=True)
class WatchlistWriteGrant:
    """Server-side authorization binding one write attempt to owner, workbook and intent."""

    owner_ref: str = field(repr=False)
    spreadsheet_id: str = field(repr=False)
    intent_id: str
    report_id: str
    granted_at: datetime
    allow_new_instrument: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class MembershipWriteRequest:
    """Client-safe membership sync input; excludes ranges, workbook IDs and credentials."""

    intent_id: str
    report_id: str
    candidate: WatchlistCandidate

    def __repr__(self) -> str:
        return (
            f"MembershipWriteRequest(intent_id={self.intent_id!r}, "
            f"report_id={self.report_id!r})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class MembershipWriteResult:
    """Structured outcome of a membership write attempt without leaking private text."""

    status: MembershipWriteStatus
    reason: str
    message: str
    resolution_action: ResolutionAction | None = None
    identity_status: IdentityStatus | None = None
    verified_instrument_id: str | None = None
    provisional_match: ProvisionalMatch | None = None
    written_ranges: tuple[str, ...] = ()
    retryable: bool = False

    def __repr__(self) -> str:
        return (
            f"MembershipWriteResult(status={self.status.value!r}, "
            f"reason={self.reason!r}, retryable={self.retryable!r})"
        )


@runtime_checkable
class WatchlistMembershipWriter(Protocol):
    """Narrow membership interface replaceable by the later journal writer (#477-#482)."""

    def ensure_membership(
        self,
        request: MembershipWriteRequest,
        *,
        grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Ensure one validated candidate exists on the Watchlist."""
        ...


@dataclass(frozen=True, slots=True)
class TupleIntentAssociation:
    """Minimal private association linking an ISIN-less exact tuple to its intent."""

    symbol: str
    venue: str
    currency: str
    intent_id: str
    report_id: str
    state: TupleAssociationState
    updated_at: datetime


@runtime_checkable
class TupleAssociationStore(Protocol):
    """Private persistence boundary for ISIN-less tuple-to-intent reconciliation."""

    def get_by_tuple(
        self, symbol: str, venue: str, currency: str
    ) -> TupleIntentAssociation | None:
        """Return the recorded association for an exact listing tuple, if any."""
        ...

    def record_prepared(
        self,
        symbol: str,
        venue: str,
        currency: str,
        *,
        intent_id: str,
        report_id: str,
        updated_at: datetime,
    ) -> TupleIntentAssociation:
        """Persist a ``prepared`` association atomically before mutating the Sheet."""
        ...

    def mark_confirmed(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``confirmed`` after verified read-back."""
        ...

    def mark_unknown(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``unknown`` after uncertain write/verification."""
        ...

    def delete_prepared(self, intent_id: str) -> None:
        """Delete a ``prepared`` link only after an unambiguous pre-mutation rejection."""
        ...


def _validate_tuple_key(symbol: object, venue: object, currency: object) -> tuple[str, str, str]:
    """Validate and canonicalize an exact ``(symbol, venue, currency)`` key."""
    if not (
        isinstance(symbol, str)
        and isinstance(venue, str)
        and isinstance(currency, str)
    ):
        raise TupleAssociationError("invalid_input")
    sym, ven, cur = symbol.strip().upper(), venue.strip().upper(), currency.strip().upper()
    if not sym or not ven or len(cur) != 3:
        raise TupleAssociationError("invalid_input")
    if _FORBIDDEN_CONTROL_RE.search(sym + ven + cur):
        raise TupleAssociationError("invalid_input")
    return sym, ven, cur


def _validate_utc(value: object) -> str:
    """Validate an aware UTC timestamp and format it as ISO-8601."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise TupleAssociationError("invalid_input")
    return value.astimezone(UTC).isoformat()


def _validate_opaque_id(value: object) -> str:
    """Validate a 32-character lowercase hex identifier."""
    if type(value) is not str or not _HEX32_RE.fullmatch(value):
        raise TupleAssociationError("invalid_input")
    return value


class InMemoryTupleAssociationStore:
    """Thread-safe offline implementation of :class:`TupleAssociationStore`."""

    def __init__(self) -> None:
        """Initialize an empty in-memory association map."""
        self._lock = threading.Lock()
        self._by_tuple: dict[tuple[str, str, str], TupleIntentAssociation] = {}
        self._by_intent: dict[str, tuple[str, str, str]] = {}

    def get_by_tuple(
        self, symbol: str, venue: str, currency: str
    ) -> TupleIntentAssociation | None:
        """Return the stored association for ``(symbol, venue, currency)``."""
        key = _validate_tuple_key(symbol, venue, currency)
        with self._lock:
            return self._by_tuple.get(key)

    def record_prepared(
        self,
        symbol: str,
        venue: str,
        currency: str,
        *,
        intent_id: str,
        report_id: str,
        updated_at: datetime,
    ) -> TupleIntentAssociation:
        """Store a new ``prepared`` record unless the tuple or intent is already linked."""
        key = _validate_tuple_key(symbol, venue, currency)
        iid = _validate_opaque_id(intent_id)
        rid = _validate_opaque_id(report_id)
        _validate_utc(updated_at)
        with self._lock:
            if key in self._by_tuple or iid in self._by_intent:
                raise TupleAssociationError("conflict")
            record = TupleIntentAssociation(
                symbol=key[0],
                venue=key[1],
                currency=key[2],
                intent_id=iid,
                report_id=rid,
                state=TupleAssociationState.PREPARED,
                updated_at=updated_at.astimezone(UTC),
            )
            self._by_tuple[key] = record
            self._by_intent[iid] = key
            return record

    def _update(
        self, intent_id: str, state: TupleAssociationState, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Update the lifecycle state of an existing record."""
        iid = _validate_opaque_id(intent_id)
        _validate_utc(updated_at)
        with self._lock:
            key = self._by_intent.get(iid)
            if key is None:
                raise TupleAssociationError("invalid_input")
            existing = self._by_tuple[key]
            updated = TupleIntentAssociation(
                symbol=existing.symbol,
                venue=existing.venue,
                currency=existing.currency,
                intent_id=existing.intent_id,
                report_id=existing.report_id,
                state=state,
                updated_at=updated_at.astimezone(UTC),
            )
            self._by_tuple[key] = updated
            return updated

    def mark_confirmed(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``confirmed``."""
        return self._update(intent_id, TupleAssociationState.CONFIRMED, updated_at)

    def mark_unknown(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``unknown``."""
        return self._update(intent_id, TupleAssociationState.UNKNOWN, updated_at)

    def delete_prepared(self, intent_id: str) -> None:
        """Remove a ``prepared`` association only."""
        iid = _validate_opaque_id(intent_id)
        with self._lock:
            key = self._by_intent.get(iid)
            if key is None:
                return
            if self._by_tuple[key].state is TupleAssociationState.PREPARED:
                self._by_tuple.pop(key, None)
                self._by_intent.pop(iid, None)


class SqliteTupleAssociationStore:
    """Private SQLite store for ISIN-less tuple-to-intent links without schema migration."""

    def __init__(
        self,
        directory: str | Path,
        *,
        forbidden_roots: Iterable[str | Path] = (),
    ) -> None:
        """Bind to a private ``0700`` directory holding ``0600`` SQLite storage.

        :param directory: Explicit absolute directory outside public/snapshot/ad-hoc trees.
        :param forbidden_roots: Additional directories storage must stay outside of.
        """
        if not directory:
            raise TupleAssociationError("path")
        try:
            self._dir = Path(directory)
            self._forbidden = _normalize_forbidden_roots(forbidden_roots)
        except Exception:
            raise TupleAssociationError("path") from None
        if not self._dir.is_absolute():
            raise TupleAssociationError("path")
        self._db_path = self._dir / TUPLE_ASSOC_FILENAME

    def _prepare_path(self) -> bool:
        """Validate directory/file ownership, modes and symlinks; create file on first use."""
        for part in (*reversed(self._dir.parents), self._dir):
            if part.is_symlink():
                raise TupleAssociationError("permissions")
        try:
            _check_forbidden_location(self._dir.resolve(strict=False), self._forbidden)
        except Exception:
            raise TupleAssociationError("path") from None
        try:
            self._dir.mkdir(mode=0o700, exist_ok=True)
            info = self._dir.lstat()
        except PermissionError:
            raise TupleAssociationError("permissions") from None
        except OSError:
            raise TupleAssociationError("path") from None
        if (
            not stat.S_ISDIR(info.st_mode)
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())
            or (os.name == "posix" and info.st_mode & 0o077)
        ):
            raise TupleAssociationError("permissions")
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
            raise TupleAssociationError("permissions") from None
        except OSError:
            raise TupleAssociationError("path") from None
        else:
            os.close(fd)
            created = True
        try:
            _check_private_regular(self._db_path)
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = self._dir / f"{TUPLE_ASSOC_FILENAME}{suffix}"
                if sidecar.exists() or sidecar.is_symlink():
                    _check_private_regular(sidecar)
        except Exception:
            raise TupleAssociationError("permissions") from None
        return created

    @contextmanager
    def _transaction(self, *, write: bool):
        """Open a hardened SQLite connection and validate schema before use."""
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
            if write:
                connection.execute("BEGIN IMMEDIATE")
            else:
                connection.execute("BEGIN")
            app_id = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if created or (app_id == 0 and version == 0):
                existing = connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type IN ('table', 'index', 'trigger', 'view') "
                    "AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if existing:
                    raise TupleAssociationError("incompatible")
                if not write:
                    yield connection, True
                    connection.execute("COMMIT")
                    return
                connection.execute(_DDL_TUPLE_LINKS)
                connection.execute(f"PRAGMA application_id = {TUPLE_ASSOC_APP_ID}")
                connection.execute(f"PRAGMA user_version = {TUPLE_ASSOC_SCHEMA_VERSION}")
            else:
                if app_id != TUPLE_ASSOC_APP_ID or version != TUPLE_ASSOC_SCHEMA_VERSION:
                    raise TupleAssociationError("incompatible")
                objects = connection.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE type IN ('table', 'index', 'trigger', 'view') "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                ).fetchall()
                actual = [(row["type"], row["name"], row["sql"]) for row in objects]
                if actual != _TUPLE_SCHEMA:
                    raise TupleAssociationError("incompatible")
                if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise TupleAssociationError("corrupt")
            yield connection, False
            connection.execute("COMMIT")
        except TupleAssociationError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        except sqlite3.OperationalError as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            code = "busy" if "locked" in str(exc).lower() else "corrupt"
            raise TupleAssociationError(code) from None
        except sqlite3.IntegrityError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise TupleAssociationError("conflict") from None
        except sqlite3.DatabaseError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise TupleAssociationError("corrupt") from None
        finally:
            connection.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> TupleIntentAssociation:
        """Convert a database row to :class:`TupleIntentAssociation`."""
        return TupleIntentAssociation(
            symbol=row["symbol"],
            venue=row["venue"],
            currency=row["currency"],
            intent_id=row["intent_id"],
            report_id=row["report_id"],
            state=TupleAssociationState(row["state"]),
            updated_at=datetime.fromisoformat(row["updated_at"]).astimezone(UTC),
        )

    def get_by_tuple(
        self, symbol: str, venue: str, currency: str
    ) -> TupleIntentAssociation | None:
        """Return the stored association for ``(symbol, venue, currency)``, if any."""
        key = _validate_tuple_key(symbol, venue, currency)
        with self._transaction(write=False) as (conn, empty):
            if empty:
                return None
            row = conn.execute(
                "SELECT * FROM tuple_intent_links WHERE symbol = ? AND venue = ? AND currency = ?",
                key,
            ).fetchone()
            return None if row is None else self._row_to_record(row)

    def record_prepared(
        self,
        symbol: str,
        venue: str,
        currency: str,
        *,
        intent_id: str,
        report_id: str,
        updated_at: datetime,
    ) -> TupleIntentAssociation:
        """Persist a new ``prepared`` record atomically before Sheet mutation."""
        key = _validate_tuple_key(symbol, venue, currency)
        iid = _validate_opaque_id(intent_id)
        rid = _validate_opaque_id(report_id)
        stamp = _validate_utc(updated_at)
        with self._transaction(write=True) as (conn, _):
            existing = conn.execute(
                "SELECT 1 FROM tuple_intent_links "
                "WHERE (symbol = ? AND venue = ? AND currency = ?) OR intent_id = ?",
                (*key, iid),
            ).fetchone()
            if existing is not None:
                raise TupleAssociationError("conflict")
            conn.execute(
                "INSERT INTO tuple_intent_links "
                "(symbol, venue, currency, intent_id, report_id, state, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*key, iid, rid, TupleAssociationState.PREPARED.value, stamp),
            )
            row = conn.execute(
                "SELECT * FROM tuple_intent_links WHERE intent_id = ?", (iid,)
            ).fetchone()
            return self._row_to_record(row)

    def _update(
        self, intent_id: str, state: TupleAssociationState, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Transition an existing link to ``state``."""
        iid = _validate_opaque_id(intent_id)
        stamp = _validate_utc(updated_at)
        with self._transaction(write=True) as (conn, _):
            cursor = conn.execute(
                "UPDATE tuple_intent_links SET state = ?, updated_at = ? WHERE intent_id = ?",
                (state.value, stamp, iid),
            )
            if cursor.rowcount != 1:
                raise TupleAssociationError("invalid_input")
            row = conn.execute(
                "SELECT * FROM tuple_intent_links WHERE intent_id = ?", (iid,)
            ).fetchone()
            return self._row_to_record(row)

    def mark_confirmed(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``confirmed``."""
        return self._update(intent_id, TupleAssociationState.CONFIRMED, updated_at)

    def mark_unknown(
        self, intent_id: str, *, updated_at: datetime
    ) -> TupleIntentAssociation:
        """Mark an existing association ``unknown``."""
        return self._update(intent_id, TupleAssociationState.UNKNOWN, updated_at)

    def delete_prepared(self, intent_id: str) -> None:
        """Delete a ``prepared`` association only."""
        iid = _validate_opaque_id(intent_id)
        with self._transaction(write=True) as (conn, _):
            conn.execute(
                "DELETE FROM tuple_intent_links WHERE intent_id = ? AND state = ?",
                (iid, TupleAssociationState.PREPARED.value),
            )


@dataclass(frozen=True, slots=True)
class _GridCell:
    """Decoded Google Sheets ``CellData`` keeping entered formulas and literal strings distinct."""

    effective: object = None
    formula: str | None = None
    entered_string: str | None = None
    entered_present: bool = False
    is_error: bool = False
    is_percent: bool = False

    @property
    def is_completely_empty(self) -> bool:
        """Return True when neither user-entered nor effective content exists."""
        return not self.entered_present and self.effective is None and not self.is_error

    @property
    def is_blank_formula(self) -> bool:
        """Return True when a formula cell currently evaluates cleanly to blank."""
        return self.formula is not None and not self.is_error and self.effective in (None, "")


_EMPTY_CELL = _GridCell()


def _parse_grid_cell(raw: object) -> _GridCell:
    """Decode one ``CellData`` dict strictly without coercing formulas or errors."""
    if not isinstance(raw, dict):
        raise ValueError("invalid cell")
    entered = raw.get("userEnteredValue", {})
    effective = raw.get("effectiveValue", {})
    cell_format = raw.get("effectiveFormat", {})
    if (
        not isinstance(entered, dict)
        or len(entered) > 1
        or not isinstance(effective, dict)
        or len(effective) > 1
        or not isinstance(cell_format, dict)
    ):
        raise ValueError("invalid cell")
    number_format = cell_format.get("numberFormat", {})
    if not isinstance(number_format, dict):
        raise ValueError("invalid cell format")
    format_type = number_format.get("type", "")
    if not isinstance(format_type, str):
        raise ValueError("invalid cell format")
    is_percent = format_type == "PERCENT"

    formula: str | None = None
    entered_string: str | None = None
    entered_present = bool(entered)
    if entered:
        (ekind, econtent), = entered.items()
        if ekind == "formulaValue":
            if not isinstance(econtent, str) or not econtent.startswith("=") or len(econtent) < 2:
                raise ValueError("invalid formula")
            formula = econtent
        elif ekind == "stringValue":
            if type(econtent) is not str:
                raise ValueError("invalid entered string")
            entered_string = econtent
        elif type(econtent) not in _VALUE_TYPES.get(ekind, ()):
            raise ValueError("invalid entered value")

    eff_val: object = None
    is_error = False
    if effective:
        (kind, content), = effective.items()
        if type(content) not in _VALUE_TYPES.get(kind, ()):
            raise ValueError("invalid effective value")
        if kind == "errorValue":
            eff_val = "#ERROR!"
            is_error = True
        else:
            eff_val = content
    return _GridCell(
        effective=eff_val,
        formula=formula,
        entered_string=entered_string,
        entered_present=entered_present,
        is_error=is_error,
        is_percent=is_percent,
    )


def _decode_tab_grid(
    sheet: object,
    *,
    expected_start_row: int,
    expected_rows: int,
    expected_cols: int,
) -> list[list[_GridCell]]:
    """Decode one ``Sheet`` object's grid while checking exact bounds and offsets."""
    if not isinstance(sheet, dict):
        raise ValueError("invalid sheet")
    data_list = sheet.get("data")
    if not isinstance(data_list, list) or len(data_list) != 1:
        raise ValueError("invalid sheet data")
    data = data_list[0]
    if not isinstance(data, dict):
        raise ValueError("invalid grid data")
    start_row = data.get("startRow", 0)
    start_col = data.get("startColumn", 0)
    if type(start_row) is not int or type(start_col) is not int:
        raise ValueError("invalid grid offset")
    if start_row != expected_start_row or start_col != 0:
        raise ValueError("unexpected grid offset")
    row_data = data.get("rowData", [])
    if not isinstance(row_data, list) or len(row_data) > expected_rows:
        raise ValueError("invalid row count")
    rows: list[list[_GridCell]] = []
    for entry in row_data:
        if not isinstance(entry, dict):
            raise ValueError("invalid row")
        values = entry.get("values", [])
        if not isinstance(values, list) or len(values) > expected_cols:
            raise ValueError("invalid column count")
        rows.append([_parse_grid_cell(cell) for cell in values])
    return rows


def _cell_at(rows: Sequence[Sequence[_GridCell]], row_offset: int, col: int) -> _GridCell:
    """Return the cell at ``(row_offset, col)`` or ``_EMPTY_CELL`` when omitted."""
    if row_offset >= len(rows):
        return _EMPTY_CELL
    row = rows[row_offset]
    return row[col] if col < len(row) else _EMPTY_CELL


@dataclass(frozen=True, slots=True)
class _ValidatedWatchlistLayout:
    """Validated Watchlist header mapping and formula-layout signature."""

    columns: dict[str, int]
    layout: WatchlistLayout
    required_formula_cols: frozenset[int]
    all_formula_cols: frozenset[int]


def _validate_watchlist_headers_and_layout(
    rows: Sequence[Sequence[_GridCell]],
    *,
    first_row: int,
    last_row: int,
    column_count: int,
) -> tuple[_ValidatedWatchlistLayout | None, str | None]:
    """Validate Watchlist headers strictly and classify formula-backed columns."""
    if not rows:
        return None, "changed_headers"
    header_row = rows[0]
    for col in range(column_count):
        cell = header_row[col] if col < len(header_row) else _EMPTY_CELL
        if cell.formula is not None:
            return None, "changed_headers"
    header_values = [
        header_row[col].effective if col < len(header_row) else None
        for col in range(column_count)
    ]
    normalized = [_normal_header(val) for val in header_values]
    columns: dict[str, int] = {}
    for title, field_name in zip(BASIC_HEADERS, _BASIC_FIELDS):
        matches = [i for i, h in enumerate(normalized[:4]) if h == _normal_header(title)]
        if len(matches) != 1:
            return None, "changed_headers"
        columns[field_name] = matches[0]
    for title, field_name in zip(OPTIONAL_HEADERS, _OPTIONAL_FIELDS):
        matches = [
            i for i, h in enumerate(normalized) if i >= 4 and h == _normal_header(title)
        ]
        if len(matches) > 1:
            return None, "changed_headers"
        if len(matches) == 1:
            columns[field_name] = matches[0]

    data_row_count = last_row - first_row
    input_cols = {columns[f] for f in _INPUT_FIELDS if f in columns}
    mapping_cols = (
        {f: columns[f] for f in _MAPPING_FIELDS}
        if all(f in columns for f in _MAPPING_FIELDS)
        else {}
    )
    formula_cols_any: set[int] = set()
    rows_with_formulas: list[set[int]] = []
    for offset in range(1, data_row_count + 1):
        row_formulas = {
            col for col in range(column_count) if _cell_at(rows, offset, col).formula is not None
        }
        if row_formulas & input_cols:
            return None, "incompatible_layout"
        if row_formulas:
            formula_cols_any.update(row_formulas)
            rows_with_formulas.append(row_formulas)

    present_mapping_formula_cols = {
        f for f in _MAPPING_FIELDS if f in columns and columns[f] in formula_cols_any
    }
    if mapping_cols:
        if 0 < len(present_mapping_formula_cols) < len(_MAPPING_FIELDS):
            return None, "incompatible_layout"
        formula_backed_mapping = len(present_mapping_formula_cols) == len(_MAPPING_FIELDS)
    else:
        if present_mapping_formula_cols:
            return None, "incompatible_layout"
        formula_backed_mapping = False

    required_formula_cols: set[int] = set()
    if formula_backed_mapping:
        mapping_idx = set(mapping_cols.values())
        required_formula_cols.update(mapping_idx)
        matching_rows = [rf for rf in rows_with_formulas if mapping_idx <= rf]
        if matching_rows:
            required_formula_cols.update(set.intersection(*matching_rows))
    elif rows_with_formulas:
        # Preserve tab-wide prefilled formulas (such as price columns) consistently.
        required_formula_cols.update(set.intersection(*rows_with_formulas))

    return (
        _ValidatedWatchlistLayout(
            columns=columns,
            layout=WatchlistLayout(
                has_isin_column="isin" in columns,
                has_mapping_columns=bool(mapping_cols),
                formula_backed_mapping=formula_backed_mapping,
            ),
            required_formula_cols=frozenset(required_formula_cols),
            all_formula_cols=frozenset(formula_cols_any),
        ),
        None,
    )


def _validate_instrument_headers(
    rows: Sequence[Sequence[_GridCell]],
) -> tuple[dict[str, int] | None, str | None]:
    """Validate ``Instrumente`` header row strictly with no formula headers."""
    if not rows:
        return None, "changed_headers"
    header_row = rows[0]
    for col in range(_INSTRUMENT_COLUMN_COUNT):
        cell = header_row[col] if col < len(header_row) else _EMPTY_CELL
        if cell.formula is not None:
            return None, "changed_headers"
    headers = [
        header_row[col].effective if col < len(header_row) else None
        for col in range(_INSTRUMENT_COLUMN_COUNT)
    ]
    try:
        return _columns(headers, INSTRUMENT_COLUMNS, "instrumente"), None
    except TableSchemaError:
        return None, "changed_headers"


def _validate_text_cell(value: str, field_name: str) -> str | None:
    """Reject control characters and oversized text; keep leading ``=`` literal."""
    if type(value) is not str:
        return "invalid_cell_text"
    if not value or value != value.strip() or _FORBIDDEN_CONTROL_RE.search(value):
        return "invalid_cell_text"
    if len(value) > _MAX_TEXT_LENGTHS.get(field_name, 120):
        return "invalid_cell_text"
    return None


def _validate_candidate_texts(candidate: WatchlistCandidate) -> str | None:
    """Validate free-text fields in ``candidate`` before any read or write."""
    for field_name in ("name", "category", "share_class", "ticker"):
        value = getattr(candidate, field_name)
        if value is None:
            continue
        if type(value) is not str:
            return "invalid_cell_text"
        stripped = value.strip()
        if not stripped:
            continue
        error = _validate_text_cell(stripped, field_name)
        if error is not None:
            return error
    return None


def _validate_grant(
    grant: object,
    request: MembershipWriteRequest,
    config: WatchlistWriterConfig,
) -> str | None:
    """Verify server-side grant integrity, owner binding, workbook and IDs."""
    if grant is None:
        return "missing_grant"
    if not isinstance(grant, WatchlistWriteGrant):
        return "invalid_grant"
    if (
        not isinstance(grant.owner_ref, str)
        or not _SHA256_RE.fullmatch(grant.owner_ref)
        or not isinstance(grant.spreadsheet_id, str)
        or not _SPREADSHEET_ID_RE.fullmatch(grant.spreadsheet_id)
        or type(grant.intent_id) is not str
        or not _HEX32_RE.fullmatch(grant.intent_id)
        or type(grant.report_id) is not str
        or not _HEX32_RE.fullmatch(grant.report_id)
        or not isinstance(grant.granted_at, datetime)
        or grant.granted_at.utcoffset() != timedelta(0)
        or type(grant.allow_new_instrument) is not bool
    ):
        return "invalid_grant"
    if config.expected_owner_ref is not None and not hmac.compare_digest(
        grant.owner_ref, config.expected_owner_ref
    ):
        return "owner_mismatch"
    if not hmac.compare_digest(grant.spreadsheet_id, config.spreadsheet_id or ""):
        return "wrong_workbook"
    if grant.intent_id != request.intent_id or grant.report_id != request.report_id:
        return "grant_mismatch"
    return None


def _norm_raw_token(value: object) -> str | None:
    """Strip and uppercase scalar strings from raw Sheet cells."""
    if not isinstance(value, str):
        return None
    stripped = value.strip().upper()
    return stripped or None


def _has_partial_instrument_row(
    inst_rows: Sequence[Sequence[_GridCell]],
    inst_columns: Mapping[str, int],
    parsed_rows: frozenset[int],
    candidate: WatchlistCandidate,
) -> bool:
    """Return True if a dropped/duplicate raw ``Instrumente`` row matches ISIN or symbol."""
    cand_isin = _isin(candidate.isin) if isinstance(candidate.isin, str) else None
    cand_symbol = _norm_raw_token(candidate.symbol)
    isin_col = inst_columns["isin"]
    sym_col = inst_columns["yahoo_symbol"]
    for offset in range(1, len(inst_rows)):
        source_row = offset + 1
        if source_row in parsed_rows:
            continue
        row_isin = _norm_raw_token(_cell_at(inst_rows, offset, isin_col).effective)
        row_sym = _norm_raw_token(_cell_at(inst_rows, offset, sym_col).effective)
        if (cand_isin is not None and row_isin == cand_isin) or (
            cand_symbol is not None and row_sym == cand_symbol
        ):
            return True
    return False


def _has_partial_watchlist_row(
    wl_rows: Sequence[Sequence[_GridCell]],
    wl_columns: Mapping[str, int],
    parsed_rows: frozenset[int],
    *,
    first_row: int,
    candidate: WatchlistCandidate,
    fallback_rows: frozenset[int] = frozenset(),
) -> bool:
    """Return True if a dropped or fallback Watchlist row carries matching ISIN or symbol."""
    cand_isin = _isin(candidate.isin) if isinstance(candidate.isin, str) else None
    cand_symbol = _norm_raw_token(candidate.symbol)
    isin_col = wl_columns.get("isin")
    sym_col = wl_columns.get("symbol")
    for offset in range(1, len(wl_rows)):
        source_row = first_row + offset
        is_fallback = source_row in fallback_rows
        if source_row in parsed_rows and not is_fallback:
            continue
        row_isin = (
            _norm_raw_token(_cell_at(wl_rows, offset, isin_col).effective)
            if isin_col is not None
            else None
        )
        row_sym = (
            _norm_raw_token(_cell_at(wl_rows, offset, sym_col).effective)
            if sym_col is not None
            else None
        )
        if is_fallback:
            if cand_symbol is not None and row_sym == cand_symbol:
                return True
            continue
        if (cand_isin is not None and row_isin == cand_isin) or (
            cand_symbol is not None and row_sym == cand_symbol
        ):
            return True
    return False


def _instrument_type_label(kind: InstrumentType) -> str:
    """Return the German Sheet label for a supported instrument type."""
    if kind is InstrumentType.STOCK:
        return "Aktie"
    if kind is InstrumentType.ETF:
        return "ETF"
    raise ValueError("unsupported instrument type")


def _find_unused_watchlist_row(
    rows: Sequence[Sequence[_GridCell]],
    wl_layout: _ValidatedWatchlistLayout,
    *,
    first_row: int,
    last_row: int,
    column_count: int,
    target_cols: frozenset[int],
) -> int | None:
    """Return the first compatible unused Watchlist row number, or ``None`` if full."""
    data_row_count = last_row - first_row
    for offset in range(1, data_row_count + 1):
        compatible = True
        for col in target_cols:
            if not _cell_at(rows, offset, col).is_completely_empty:
                compatible = False
                break
        if not compatible:
            continue
        for col in wl_layout.required_formula_cols:
            if col in target_cols or _cell_at(rows, offset, col).formula is None:
                compatible = False
                break
        if not compatible:
            continue
        for col in range(column_count):
            if col in target_cols:
                continue
            cell = _cell_at(rows, offset, col)
            if cell.formula is not None:
                if not cell.is_blank_formula:
                    compatible = False
                    break
            elif not cell.is_completely_empty:
                compatible = False
                break
        if compatible:
            return first_row + offset
    return None


def _find_empty_instrument_row(rows: Sequence[Sequence[_GridCell]]) -> int | None:
    """Return the first completely blank row in ``Instrumente`` (2..2000), or ``None``."""
    for offset in range(1, _INSTRUMENT_MAX_ROWS):
        if all(
            _cell_at(rows, offset, col).is_completely_empty
            for col in range(_INSTRUMENT_COLUMN_COUNT)
        ):
            return offset + 1
    return None


def _group_row_targets(
    sheet_title: str,
    row_number: int,
    col_values: Mapping[int, str],
) -> list[dict[str, object]]:
    """Build minimal contiguous A1 ``values:batchUpdate`` entries for one row."""
    sorted_cols = sorted(col_values)
    entries: list[dict[str, object]] = []
    start = end = sorted_cols[0]
    for col in sorted_cols[1:]:
        if col == end + 1:
            end = col
        else:
            entries.append({
                "range": _format_a1_range(sheet_title, start, row_number, end, row_number),
                "majorDimension": "ROWS",
                "values": [[col_values[c] for c in range(start, end + 1)]],
            })
            start = end = col
    entries.append({
        "range": _format_a1_range(sheet_title, start, row_number, end, row_number),
        "majorDimension": "ROWS",
        "values": [[col_values[c] for c in range(start, end + 1)]],
    })
    return entries


def _watchlist_target_values(
    proposal: WatchlistProposal,
    wl_layout: _ValidatedWatchlistLayout,
) -> dict[int, str]:
    """Return allowlisted literal string cells for a Watchlist row write."""
    cols = wl_layout.columns
    values: dict[int, str] = {cols["name"]: proposal.name}
    if proposal.preserve_formula_columns:
        # Formula-backed mapping rows write Position and ISIN only.
        if proposal.isin is not None and "isin" in cols:
            values[cols["isin"]] = proposal.isin
        return values
    if proposal.isin is not None and "isin" in cols:
        values[cols["isin"]] = proposal.isin
    for field_name, val in (
        ("symbol", proposal.symbol),
        ("exchange", proposal.venue),
        ("currency", proposal.currency),
    ):
        if val is not None and field_name in cols and cols[field_name] not in wl_layout.all_formula_cols:
            values[cols[field_name]] = val
    if (
        proposal.instrument_type is not None
        and "instrument_type" in cols
        and cols["instrument_type"] not in wl_layout.all_formula_cols
    ):
        values[cols["instrument_type"]] = _instrument_type_label(proposal.instrument_type)
    return values


def _instrument_target_values(
    proposal: InstrumentProposal,
    inst_columns: Mapping[str, int],
) -> dict[int, str]:
    """Return allowlisted literal string cells for a new ``Instrumente`` row.

    ``geprueft``, ``basiswert_isin`` and ``google_symbol`` are never included.
    """
    field_map: dict[str, str] = {
        "isin": proposal.isin,
        "name": proposal.name,
        "typ": _instrument_type_label(proposal.instrument_type),
        "yahoo_symbol": proposal.yahoo_symbol,
        "yahoo_handelsplatz": proposal.yahoo_venue,
        "waehrung": proposal.currency,
    }
    if proposal.instrument_type is InstrumentType.STOCK and proposal.equity_form is not None:
        field_map["aktienform"] = proposal.equity_form.value
    if proposal.instrument_type is InstrumentType.ETF and proposal.share_class is not None:
        field_map["anteilsklasse"] = proposal.share_class
    if proposal.category is not None:
        field_map["kategorie"] = proposal.category
    assert not (set(field_map) & _FORBIDDEN_INSTRUMENT_WRITE_FIELDS)
    return {inst_columns[name]: val for name, val in field_map.items()}


def _http_error_code(status: int) -> str:
    """Map an HTTP status code to a fixed neutral Sheet error code."""
    if status == 400:
        return "sheet_range_unavailable"
    if status == 401:
        return "sheet_authentication_failed"
    if status == 403:
        return "sheet_permission_denied"
    if status == 404:
        return "sheet_source_unavailable"
    if status == 429:
        return "sheet_rate_limited"
    if 500 <= status <= 599:
        return "sheet_unavailable"
    return "sheet_http_error"


def _result(
    status: MembershipWriteStatus,
    reason: str,
    *,
    message: str | None = None,
    resolution_action: ResolutionAction | None = None,
    identity_status: IdentityStatus | None = None,
    verified_instrument_id: str | None = None,
    provisional_match: ProvisionalMatch | None = None,
    written_ranges: tuple[str, ...] = (),
) -> MembershipWriteResult:
    """Build a structured result with fixed message and ``retryable=False``."""
    return MembershipWriteResult(
        status=status,
        reason=reason,
        message=message if message is not None else _MESSAGES.get(reason, reason),
        resolution_action=resolution_action,
        identity_status=identity_status,
        verified_instrument_id=verified_instrument_id,
        provisional_match=provisional_match,
        written_ranges=written_ranges,
        retryable=False,
    )


def _utc_now() -> datetime:
    """Return the current aware UTC timestamp."""
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class _SheetSnapshot:
    """Freshly fetched value+formula grids for Watchlist and ``Instrumente``."""

    watchlist_rows: list[list[_GridCell]]
    instrument_rows: list[list[_GridCell]]


@dataclass(frozen=True, slots=True)
class WatchlistPlanSnapshot:
    """Read-only snapshot and resolution produced for preview/commit coordination."""

    watchlist_title: str
    first_row: int
    last_row: int
    column_count: int
    watchlist_rows: tuple[tuple[_GridCell, ...], ...]
    instrument_rows: tuple[tuple[_GridCell, ...], ...]
    watchlist_columns: Mapping[str, int]
    instrument_columns: Mapping[str, int]
    formula_backed_mapping: bool
    resolution: Any
    target_watchlist_row: int | None = None
    watchlist_targets: Mapping[int, str] | None = None
    target_instrument_row: int | None = None
    instrument_targets: Mapping[int, str] | None = None
    written_ranges: tuple[str, ...] = ()
    allow_new_instruments: bool = False


class SheetsWatchlistMembershipWriter:
    """Bounded, opt-in Sheets writer enforcing identity, formulas and read-back."""

    def __init__(
        self,
        config: WatchlistWriterConfig,
        session: SheetsWriterSession | None,
        *,
        association_store: TupleAssociationStore | None = None,
        clock=None,
        journal_db_path: Path | None = None,
    ) -> None:
        """Create a writer bound strictly to ``config``.

        :param config: Server-side writer configuration (disabled by default).
        :param session: Host-authorized writer transport (unused while disabled).
        :param association_store: Private store required for ISIN-less proposals.
        :param clock: Optional callable returning aware UTC ``datetime``.
        """
        if not isinstance(config, WatchlistWriterConfig):
            raise ConfigurationError("Konfiguration ungültig: WatchlistWriterConfig.")
        self._config = config
        self._session = session
        self._journal_db_path = journal_db_path
        self._associations = association_store
        self._clock = _utc_now if clock is None else clock
        self._parsed_range: tuple[WatchlistRange, str] | None = (
            _validated_watchlist_range(
                config.watchlist_range, max_rows=config.max_watchlist_rows
            )
            if config.enabled
            else None
        )

    def __repr__(self) -> str:
        return f"SheetsWatchlistMembershipWriter(enabled={self._config.enabled!r})"

    def _read_snapshot(self) -> tuple[_SheetSnapshot | None, str | None]:
        """Fetch Watchlist and ``Instrumente`` values+formulas in one bounded GET."""
        assert self._parsed_range is not None
        assert self._config.spreadsheet_id is not None
        if self._session is None:
            return None, "writer_disabled"
        wl_range, wl_title = self._parsed_range
        url = (
            "https://sheets.googleapis.com/v4/spreadsheets/"
            f"{quote(self._config.spreadsheet_id, safe='')}"
            f"?ranges={quote(wl_range.cell_range, safe='')}"
            f"&ranges={quote(INSTRUMENTS_RANGE, safe='')}"
        )
        try:
            with _private_transport_diagnostics():
                response = self._session.get(
                    url,
                    params={"fields": _READ_FIELDS},
                    timeout=self._config.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                )
                try:
                    status = response.status_code
                    if type(status) is not int:
                        return None, "sheet_invalid_response"
                    if status != 200:
                        return None, _http_error_code(status)
                    payload = response.json(
                        parse_float=Decimal, parse_constant=_reject_constant
                    )
                finally:
                    response.close()
        except (Timeout, TimeoutError):
            return None, "sheet_timeout"
        except ValueError:
            return None, "sheet_invalid_response"
        except Exception:
            return None, "sheet_transport_error"

        if not isinstance(payload, dict):
            return None, "sheet_invalid_response"
        sheets = payload.get("sheets")
        if not isinstance(sheets, list) or len(sheets) != 2:
            return None, "unexpected_tab"
        by_title: dict[str, object] = {}
        for sheet in sheets:
            if not isinstance(sheet, dict):
                return None, "sheet_invalid_response"
            props = sheet.get("properties")
            title = props.get("title") if isinstance(props, dict) else None
            if not isinstance(title, str) or title in by_title:
                return None, "unexpected_tab"
            by_title[title] = sheet
        if set(by_title) != {wl_title, "Instrumente"}:
            return None, "unexpected_tab"
        try:
            wl_rows = _decode_tab_grid(
                by_title[wl_title],
                expected_start_row=wl_range.first_row - 1,
                expected_rows=wl_range.row_count,
                expected_cols=wl_range.column_count,
            )
            inst_rows = _decode_tab_grid(
                by_title["Instrumente"],
                expected_start_row=0,
                expected_rows=_INSTRUMENT_MAX_ROWS,
                expected_cols=_INSTRUMENT_COLUMN_COUNT,
            )
        except ValueError:
            return None, "sheet_invalid_response"
        return _SheetSnapshot(wl_rows, inst_rows), None

    def _parse_and_resolve(
        self,
        snapshot: _SheetSnapshot,
        candidate: WatchlistCandidate,
        now: datetime,
    ):
        """Validate headers/layout, guard partial rows and run the pure decision table."""
        assert self._parsed_range is not None
        wl_range, _ = self._parsed_range
        wl_layout, err = _validate_watchlist_headers_and_layout(
            snapshot.watchlist_rows,
            first_row=wl_range.first_row,
            last_row=wl_range.last_row,
            column_count=wl_range.column_count,
        )
        if err is not None or wl_layout is None:
            return None, None, None, (MembershipWriteStatus.REFUSED, err or "changed_headers")
        inst_columns, inst_err = _validate_instrument_headers(snapshot.instrument_rows)
        if inst_err is not None or inst_columns is None:
            return None, None, None, (MembershipWriteStatus.REFUSED, inst_err or "changed_headers")

        inst_values = [
            [
                _cell_at(snapshot.instrument_rows, r, c).effective
                for c in range(_INSTRUMENT_COLUMN_COUNT)
            ]
            for r in range(len(snapshot.instrument_rows))
        ]
        try:
            parsed_tables = parse_tables(inst_values, [TRANSACTION_COLUMNS], [PRICE_COLUMNS])
        except TableSchemaError:
            return None, None, None, (MembershipWriteStatus.REFUSED, "changed_headers")

        wl_values = [
            [
                _cell_at(snapshot.watchlist_rows, r, c).effective
                for c in range(wl_range.column_count)
            ]
            for r in range(len(snapshot.watchlist_rows))
        ]
        percent_cells = {
            (wl_range.first_row + r, c)
            for r in range(len(snapshot.watchlist_rows))
            for c in range(wl_range.column_count)
            if _cell_at(snapshot.watchlist_rows, r, c).is_percent
        }
        parsed_wl = parse_watchlist_rows(
            wl_values[0],
            wl_values[1:],
            imported_at=now,
            number_locale=NumberLocale.GERMAN,
            header_row=wl_range.first_row,
            percent_cells=percent_cells,
        ).snapshot

        parsed_inst_rows = frozenset(rec.source_row for rec in parsed_tables.instruments)
        if _has_partial_instrument_row(
            snapshot.instrument_rows, inst_columns, parsed_inst_rows, candidate
        ):
            return None, None, None, (MembershipWriteStatus.CONFLICT, "partial_existing_instrument")
        parsed_wl_rows = frozenset(item.source_row for item in parsed_wl.items)
        fallback_wl_rows = frozenset(
            item.source_row
            for item in parsed_wl.items
            if item.status is WatchlistRowStatus.FALLBACK
        )
        if _has_partial_watchlist_row(
            snapshot.watchlist_rows,
            wl_layout.columns,
            parsed_wl_rows,
            first_row=wl_range.first_row,
            candidate=candidate,
            fallback_rows=fallback_wl_rows,
        ):
            return (
                None,
                None,
                None,
                (MembershipWriteStatus.CONFLICT, "partial_existing_watchlist_row"),
            )

        resolution = resolve_watchlist_candidate(
            candidate,
            instruments=parsed_tables.instruments,
            watchlist_items=parsed_wl.items,
            layout=wl_layout.layout,
        )
        return resolution, wl_layout, inst_columns, None

    def _post_batch_update(
        self,
        entries: list[dict[str, object]],
    ) -> tuple[bool, MembershipWriteStatus | None, str | None]:
        """Execute one bounded ``values:batchUpdate`` with ``valueInputOption=RAW``."""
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
                        return False, MembershipWriteStatus.UNKNOWN, "write_outcome_unknown"
                    if status in (400, 401, 403, 404):
                        return False, MembershipWriteStatus.REFUSED, _http_error_code(status)
                    if status != 200:
                        return False, MembershipWriteStatus.UNKNOWN, "write_outcome_unknown"
                    payload = response.json(
                        parse_float=Decimal, parse_constant=_reject_constant
                    )
                finally:
                    response.close()
        except JournalDbError:
            return False, MembershipWriteStatus.REFUSED, "journal_db_write_guard"
        except Exception:
            return False, MembershipWriteStatus.UNKNOWN, "write_outcome_unknown"

        if not isinstance(payload, dict):
            return False, MembershipWriteStatus.UNKNOWN, "write_response_mismatch"
        responses = payload.get("responses")
        if not isinstance(responses, list) or len(responses) != len(entries):
            return False, MembershipWriteStatus.UNKNOWN, "write_response_mismatch"
        for entry, item in zip(entries, responses):
            if not isinstance(item, dict):
                return False, MembershipWriteStatus.UNKNOWN, "write_response_mismatch"
            expected = _parse_a1_range(entry["range"])
            actual = _parse_a1_range(item.get("updatedRange"))
            if expected is None or actual is None or actual != expected:
                return False, MembershipWriteStatus.UNKNOWN, "write_response_mismatch"
            expected_cells = len(entry["values"][0])  # type: ignore[index]
            updated_cells = item.get("updatedCells")
            if type(updated_cells) is not int or updated_cells != expected_cells:
                return False, MembershipWriteStatus.UNKNOWN, "write_response_mismatch"
        return True, None, None

    def _verify_readback(
        self,
        *,
        before: _SheetSnapshot,
        after: _SheetSnapshot,
        wl_row: int,
        inst_row: int | None,
        wl_targets: Mapping[int, str],
        inst_targets: Mapping[int, str],
        inst_columns: Mapping[str, int],
        candidate: WatchlistCandidate,
        now: datetime,
    ) -> tuple[MembershipWriteStatus, str] | None:
        """Verify literal cells, untouched formulas, blank ``geprueft`` and membership."""
        assert self._parsed_range is not None
        wl_range, _ = self._parsed_range
        wl_offset = wl_row - wl_range.first_row

        for col, expected_text in wl_targets.items():
            cell = _cell_at(after.watchlist_rows, wl_offset, col)
            if cell.formula is not None or cell.is_error:
                return MembershipWriteStatus.UNKNOWN, "verification_mismatch"
            if cell.entered_string != expected_text or cell.effective != expected_text:
                if cell.entered_string is not None and cell.entered_string != expected_text:
                    return MembershipWriteStatus.CONFLICT, "concurrent_divergence"
                return MembershipWriteStatus.UNKNOWN, "verification_mismatch"

        for col in range(wl_range.column_count):
            if col in wl_targets:
                continue
            old_formula = _cell_at(before.watchlist_rows, wl_offset, col).formula
            if old_formula is not None:
                new_formula = _cell_at(after.watchlist_rows, wl_offset, col).formula
                if new_formula != old_formula:
                    return MembershipWriteStatus.UNKNOWN, "formula_not_preserved"

        if inst_row is not None:
            inst_offset = inst_row - 1
            for col, expected_text in inst_targets.items():
                cell = _cell_at(after.instrument_rows, inst_offset, col)
                if cell.formula is not None or cell.is_error:
                    return MembershipWriteStatus.UNKNOWN, "verification_mismatch"
                if cell.entered_string != expected_text or cell.effective != expected_text:
                    if cell.entered_string is not None and cell.entered_string != expected_text:
                        return MembershipWriteStatus.CONFLICT, "concurrent_divergence"
                    return MembershipWriteStatus.UNKNOWN, "verification_mismatch"
            geprueft_cell = _cell_at(
                after.instrument_rows, inst_offset, inst_columns["geprueft"]
            )
            if not geprueft_cell.is_completely_empty:
                return MembershipWriteStatus.UNKNOWN, "verification_mismatch"

        resolution, _, _, err = self._parse_and_resolve(after, candidate, now)
        if err is not None or resolution is None:
            return err if err is not None else (MembershipWriteStatus.UNKNOWN, "readback_failed")
        if resolution.action is not ResolutionAction.ALREADY_PRESENT:
            return MembershipWriteStatus.CONFLICT, "concurrent_divergence"
        return None

    def _reconcile_present_association(
        self,
        request: MembershipWriteRequest,
        resolution,
        now: datetime,
    ) -> MembershipWriteResult:
        """Confirm an existing ISIN-less tuple link when reconciliation proves presence."""
        if (
            not (isinstance(request.candidate.isin, str) and request.candidate.isin.strip())
            and resolution.provisional_match is not None
            and self._associations is not None
        ):
            pm = resolution.provisional_match
            try:
                existing = self._associations.get_by_tuple(pm.symbol, pm.venue, pm.currency)
                if (
                    existing is not None
                    and existing.intent_id == request.intent_id
                    and existing.state is not TupleAssociationState.CONFIRMED
                ):
                    self._associations.mark_confirmed(request.intent_id, updated_at=now)
            except TupleAssociationError:
                return _result(
                    MembershipWriteStatus.UNKNOWN,
                    "association_store_error",
                    resolution_action=resolution.action,
                    identity_status=resolution.identity_status,
                    provisional_match=resolution.provisional_match,
                )
        return _result(
            MembershipWriteStatus.ALREADY_PRESENT,
            resolution.reason,
            message=resolution.explanation,
            resolution_action=resolution.action,
            identity_status=resolution.identity_status,
            verified_instrument_id=resolution.verified_instrument_id,
            provisional_match=resolution.provisional_match,
        )

    def _preflight_request(
        self,
        request: MembershipWriteRequest,
        grant: WatchlistWriteGrant | None,
    ) -> str | None:
        """Run non-network guards before any Sheet read or write."""
        if not self._config.enabled or self._parsed_range is None or self._session is None:
            return "writer_disabled"
        if (
            not isinstance(request, MembershipWriteRequest)
            or type(request.intent_id) is not str
            or not _HEX32_RE.fullmatch(request.intent_id)
            or type(request.report_id) is not str
            or not _HEX32_RE.fullmatch(request.report_id)
            or not isinstance(request.candidate, WatchlistCandidate)
        ):
            return "invalid_request"
        grant_err = _validate_grant(grant, request, self._config)
        if grant_err is not None:
            return grant_err
        return _validate_candidate_texts(request.candidate)

    def inspect_membership(
        self,
        request: MembershipWriteRequest,
        *,
        grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Read and resolve live Sheet membership without ever issuing a write.

        Confirms a matching ISIN-less tuple association when the fresh Sheet
        already holds the row so lost acknowledgements converge read-only.

        :param request: Client-safe membership request.
        :param grant: Server-side write authorization grant.
        :return: Resolution outcome with zero POST requests performed.
        """
        err = self._preflight_request(request, grant)
        if err is not None:
            return _result(MembershipWriteStatus.REFUSED, err)
        now = self._clock().astimezone(UTC)
        snapshot, read_err = self._read_snapshot()
        if read_err is not None or snapshot is None:
            return _result(MembershipWriteStatus.REFUSED, read_err or "sheet_invalid_response")
        resolution, _, _, parse_err = self._parse_and_resolve(snapshot, request.candidate, now)
        if parse_err is not None or resolution is None:
            status, reason = parse_err or (MembershipWriteStatus.REFUSED, "changed_headers")
            return _result(status, reason)
        if resolution.action is ResolutionAction.ALREADY_PRESENT:
            return self._reconcile_present_association(request, resolution, now)
        if resolution.action is ResolutionAction.NEEDS_REVIEW:
            outcome = (
                MembershipWriteStatus.REFUSED
                if resolution.reason in _REFUSAL_REVIEW_REASONS
                else MembershipWriteStatus.CONFLICT
            )
            return _result(
                outcome,
                resolution.reason,
                message=resolution.explanation,
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                provisional_match=resolution.provisional_match,
            )
        return _result(
            MembershipWriteStatus.REFUSED,
            resolution.reason,
            message=resolution.explanation,
            resolution_action=resolution.action,
            identity_status=resolution.identity_status,
            verified_instrument_id=resolution.verified_instrument_id,
            provisional_match=resolution.provisional_match,
        )

    def ensure_membership(
        self,
        request: MembershipWriteRequest,
        *,
        grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Synchronize one validated membership decision to the configured Sheet.

        Guard order:
        1. Opt-in switch and valid server-side range/workbook configuration.
        2. Valid server-side grant matching owner, workbook, intent and report.
        3. Untrusted text safety checks (control chars/length; ``=`` stays literal).
        4. Fresh value+formula read, tab/header/layout checks and pure re-resolution.
        5. Permission check for new ``Instrumente`` rows and tuple-association guard.
        6. One bounded ``RAW`` ``values:batchUpdate`` plus read-back verification.

        :param request: Client-safe membership request (no range/workbook/credential).
        :param grant: Server-side write authorization grant.
        :return: Distinct :class:`MembershipWriteResult` without automatic retries.
        """
        preflight_err = self._preflight_request(request, grant)
        if preflight_err is not None:
            return _result(MembershipWriteStatus.REFUSED, preflight_err)
        assert grant is not None

        now = self._clock().astimezone(UTC)
        before, read_err = self._read_snapshot()
        if read_err is not None or before is None:
            return _result(MembershipWriteStatus.REFUSED, read_err or "sheet_invalid_response")

        resolution, wl_layout, inst_columns, parse_err = self._parse_and_resolve(
            before, request.candidate, now
        )
        if parse_err is not None or resolution is None or wl_layout is None or inst_columns is None:
            status, reason = parse_err or (MembershipWriteStatus.REFUSED, "changed_headers")
            return _result(status, reason)

        if resolution.action is ResolutionAction.ALREADY_PRESENT:
            return self._reconcile_present_association(request, resolution, now)

        if resolution.action is ResolutionAction.NEEDS_REVIEW:
            outcome = (
                MembershipWriteStatus.REFUSED
                if resolution.reason in _REFUSAL_REVIEW_REASONS
                else MembershipWriteStatus.CONFLICT
            )
            return _result(
                outcome,
                resolution.reason,
                message=resolution.explanation,
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                provisional_match=resolution.provisional_match,
            )

        assert resolution.watchlist_proposal is not None
        wl_proposal = resolution.watchlist_proposal
        inst_proposal = resolution.instrument_proposal

        if inst_proposal is not None and not (
            self._config.allow_new_instruments and grant.allow_new_instrument
        ):
            return _result(
                MembershipWriteStatus.REFUSED,
                "instrument_write_not_permitted",
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                provisional_match=resolution.provisional_match,
            )

        is_isinless = resolution.action is ResolutionAction.ADD_WATCHLIST_CANDIDATE
        if is_isinless:
            assert resolution.provisional_match is not None
            if self._associations is None:
                return _result(
                    MembershipWriteStatus.REFUSED,
                    "association_store_required",
                    resolution_action=resolution.action,
                    identity_status=resolution.identity_status,
                    provisional_match=resolution.provisional_match,
                )
            pm = resolution.provisional_match
            try:
                existing_assoc = self._associations.get_by_tuple(pm.symbol, pm.venue, pm.currency)
            except TupleAssociationError:
                return _result(MembershipWriteStatus.REFUSED, "association_store_error")
            if existing_assoc is not None:
                if (
                    existing_assoc.intent_id == request.intent_id
                    and existing_assoc.state is not TupleAssociationState.CONFIRMED
                ):
                    return _result(
                        MembershipWriteStatus.UNKNOWN,
                        "uncertain_previous_write",
                        resolution_action=resolution.action,
                        identity_status=resolution.identity_status,
                        provisional_match=pm,
                    )
                return _result(
                    MembershipWriteStatus.CONFLICT,
                    "tuple_intent_conflict",
                    resolution_action=resolution.action,
                    identity_status=resolution.identity_status,
                    provisional_match=pm,
                )

        wl_range, wl_title = self._parsed_range
        wl_targets = _watchlist_target_values(wl_proposal, wl_layout)
        wl_row = _find_unused_watchlist_row(
            before.watchlist_rows,
            wl_layout,
            first_row=wl_range.first_row,
            last_row=wl_range.last_row,
            column_count=wl_range.column_count,
            target_cols=frozenset(wl_targets),
        )
        if wl_row is None:
            return _result(
                MembershipWriteStatus.REFUSED,
                "watchlist_range_full",
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                verified_instrument_id=resolution.verified_instrument_id,
                provisional_match=resolution.provisional_match,
            )

        inst_targets: dict[int, str] = {}
        inst_row: int | None = None
        entries: list[dict[str, object]] = []
        if inst_proposal is not None:
            inst_row = _find_empty_instrument_row(before.instrument_rows)
            if inst_row is None:
                return _result(
                    MembershipWriteStatus.REFUSED,
                    "instrument_range_full",
                    resolution_action=resolution.action,
                    identity_status=resolution.identity_status,
                    provisional_match=resolution.provisional_match,
                )
            inst_targets = _instrument_target_values(inst_proposal, inst_columns)
            entries.extend(_group_row_targets("Instrumente", inst_row, inst_targets))
        entries.extend(_group_row_targets(wl_title, wl_row, wl_targets))
        written_ranges = tuple(str(entry["range"]) for entry in entries)

        prepared_assoc = False
        if is_isinless:
            assert self._associations is not None and resolution.provisional_match is not None
            pm = resolution.provisional_match
            try:
                self._associations.record_prepared(
                    pm.symbol,
                    pm.venue,
                    pm.currency,
                    intent_id=request.intent_id,
                    report_id=request.report_id,
                    updated_at=now,
                )
                prepared_assoc = True
            except TupleAssociationError as exc:
                reason = (
                    "tuple_intent_conflict"
                    if exc.code == "conflict"
                    else "association_store_error"
                )
                status = (
                    MembershipWriteStatus.CONFLICT
                    if exc.code == "conflict"
                    else MembershipWriteStatus.REFUSED
                )
                return _result(status, reason, provisional_match=pm)

        ok, err_status, err_reason = self._post_batch_update(entries)
        if not ok:
            assert err_status is not None and err_reason is not None
            if prepared_assoc and self._associations is not None:
                try:
                    if err_status is MembershipWriteStatus.REFUSED:
                        self._associations.delete_prepared(request.intent_id)
                    else:
                        self._associations.mark_unknown(request.intent_id, updated_at=now)
                except TupleAssociationError:
                    return _result(
                        MembershipWriteStatus.UNKNOWN,
                        "write_outcome_unknown",
                        resolution_action=resolution.action,
                        identity_status=resolution.identity_status,
                        provisional_match=resolution.provisional_match,
                        written_ranges=written_ranges,
                    )
            return _result(
                err_status,
                err_reason,
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                verified_instrument_id=resolution.verified_instrument_id,
                provisional_match=resolution.provisional_match,
                written_ranges=written_ranges,
            )

        after, readback_err = self._read_snapshot()
        if readback_err is not None or after is None:
            if prepared_assoc and self._associations is not None:
                try:
                    self._associations.mark_unknown(request.intent_id, updated_at=now)
                except TupleAssociationError:
                    pass
            return _result(
                MembershipWriteStatus.UNKNOWN,
                "readback_failed",
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                verified_instrument_id=resolution.verified_instrument_id,
                provisional_match=resolution.provisional_match,
                written_ranges=written_ranges,
            )

        verify_err = self._verify_readback(
            before=before,
            after=after,
            wl_row=wl_row,
            inst_row=inst_row,
            wl_targets=wl_targets,
            inst_targets=inst_targets,
            inst_columns=inst_columns,
            candidate=request.candidate,
            now=now,
        )
        if verify_err is not None:
            v_status, v_reason = verify_err
            if prepared_assoc and self._associations is not None:
                try:
                    self._associations.mark_unknown(request.intent_id, updated_at=now)
                except TupleAssociationError:
                    pass
            return _result(
                v_status,
                v_reason,
                resolution_action=resolution.action,
                identity_status=resolution.identity_status,
                verified_instrument_id=resolution.verified_instrument_id,
                provisional_match=resolution.provisional_match,
                written_ranges=written_ranges,
            )

        if prepared_assoc and self._associations is not None:
            try:
                self._associations.mark_confirmed(request.intent_id, updated_at=now)
            except TupleAssociationError:
                return _result(
                    MembershipWriteStatus.UNKNOWN,
                    "association_store_error",
                    resolution_action=resolution.action,
                    identity_status=resolution.identity_status,
                    provisional_match=resolution.provisional_match,
                    written_ranges=written_ranges,
                )

        return _result(
            MembershipWriteStatus.WRITTEN,
            resolution.reason,
            message=resolution.explanation,
            resolution_action=resolution.action,
            identity_status=resolution.identity_status,
            verified_instrument_id=resolution.verified_instrument_id,
            provisional_match=resolution.provisional_match,
            written_ranges=written_ranges,
        )

    def read_watchlist_snapshot(
        self,
    ) -> tuple[
        tuple[str, int, int, int, list[list[_GridCell]], list[list[_GridCell]], _ValidatedWatchlistLayout, dict[str, int]]
        | None,
        tuple[MembershipWriteStatus, str] | None,
    ]:
        """Read and header-validate live Watchlist and ``Instrumente`` grids read-only."""
        if not self._config.enabled or self._parsed_range is None or self._session is None:
            return None, (MembershipWriteStatus.REFUSED, "writer_disabled")
        wl_range, wl_title = self._parsed_range
        snapshot, read_err = self._read_snapshot()
        if read_err is not None or snapshot is None:
            return None, (MembershipWriteStatus.REFUSED, read_err or "sheet_invalid_response")
        wl_layout, err = _validate_watchlist_headers_and_layout(
            snapshot.watchlist_rows,
            first_row=wl_range.first_row,
            last_row=wl_range.last_row,
            column_count=wl_range.column_count,
        )
        if err is not None or wl_layout is None:
            return None, (MembershipWriteStatus.REFUSED, err or "changed_headers")
        inst_columns, inst_err = _validate_instrument_headers(snapshot.instrument_rows)
        if inst_err is not None or inst_columns is None:
            return None, (MembershipWriteStatus.REFUSED, inst_err or "changed_headers")
        return (
            (
                wl_title,
                wl_range.first_row,
                wl_range.last_row,
                wl_range.column_count,
                snapshot.watchlist_rows,
                snapshot.instrument_rows,
                wl_layout,
                inst_columns,
            ),
            None,
        )

    def inspect_plan(
        self,
        candidate: WatchlistCandidate,
    ) -> tuple[WatchlistPlanSnapshot | None, tuple[MembershipWriteStatus, str] | None]:
        """Read, resolve and plan an add mutation without issuing any POST or DB write.

        :param candidate: Candidate metadata evaluated with #536 identity rules.
        :return: ``(plan_snapshot, error_tuple)``.
        """
        if not self._config.enabled or self._parsed_range is None or self._session is None:
            return None, (MembershipWriteStatus.REFUSED, "writer_disabled")
        if not isinstance(candidate, WatchlistCandidate):
            return None, (MembershipWriteStatus.REFUSED, "invalid_request")
        text_err = _validate_candidate_texts(candidate)
        if text_err is not None:
            return None, (MembershipWriteStatus.REFUSED, text_err)
        now = self._clock().astimezone(UTC)
        snapshot, read_err = self._read_snapshot()
        if read_err is not None or snapshot is None:
            return None, (MembershipWriteStatus.REFUSED, read_err or "sheet_invalid_response")
        resolution, wl_layout, inst_columns, parse_err = self._parse_and_resolve(
            snapshot, candidate, now
        )
        if parse_err is not None or resolution is None or wl_layout is None or inst_columns is None:
            return None, parse_err or (MembershipWriteStatus.REFUSED, "changed_headers")

        wl_range, wl_title = self._parsed_range
        wl_row: int | None = None
        wl_targets: dict[int, str] | None = None
        inst_row: int | None = None
        inst_targets: dict[int, str] | None = None
        written_ranges: tuple[str, ...] = ()

        if resolution.watchlist_proposal is not None:
            wl_targets = _watchlist_target_values(resolution.watchlist_proposal, wl_layout)
            wl_row = _find_unused_watchlist_row(
                snapshot.watchlist_rows,
                wl_layout,
                first_row=wl_range.first_row,
                last_row=wl_range.last_row,
                column_count=wl_range.column_count,
                target_cols=frozenset(wl_targets),
            )
            if wl_row is None:
                return None, (MembershipWriteStatus.REFUSED, "watchlist_range_full")
            entries: list[dict[str, object]] = []
            if resolution.instrument_proposal is not None and self._config.allow_new_instruments:
                inst_row = _find_empty_instrument_row(snapshot.instrument_rows)
                if inst_row is None:
                    return None, (MembershipWriteStatus.REFUSED, "instrument_range_full")
                inst_targets = _instrument_target_values(
                    resolution.instrument_proposal, inst_columns
                )
                entries.extend(_group_row_targets("Instrumente", inst_row, inst_targets))
            entries.extend(_group_row_targets(wl_title, wl_row, wl_targets))
            written_ranges = tuple(str(entry["range"]) for entry in entries)

        return (
            WatchlistPlanSnapshot(
                watchlist_title=wl_title,
                first_row=wl_range.first_row,
                last_row=wl_range.last_row,
                column_count=wl_range.column_count,
                watchlist_rows=tuple(tuple(row) for row in snapshot.watchlist_rows),
                instrument_rows=tuple(tuple(row) for row in snapshot.instrument_rows),
                watchlist_columns=dict(wl_layout.columns),
                instrument_columns=dict(inst_columns),
                formula_backed_mapping=wl_layout.layout.formula_backed_mapping,
                resolution=resolution,
                target_watchlist_row=wl_row,
                watchlist_targets=wl_targets,
                target_instrument_row=inst_row,
                instrument_targets=inst_targets,
                written_ranges=written_ranges,
                allow_new_instruments=self._config.allow_new_instruments,
            ),
            None,
        )

    def post_values_batch_update(
        self,
        entries: list[dict[str, object]],
    ) -> tuple[bool, MembershipWriteStatus | None, str | None]:
        """Send one bounded ``RAW`` ``values:batchUpdate`` through the writer session."""
        if not self._config.enabled or self._session is None:
            return False, MembershipWriteStatus.REFUSED, "writer_disabled"
        return self._post_batch_update(entries)


def cell_empty() -> dict[str, object]:
    """Return an empty Google Sheets ``CellData`` dictionary for offline fakes."""
    return {}


def cell_value(value: object, *, number_format: str | None = None) -> dict[str, object]:
    """Return a literal Google Sheets ``CellData`` dictionary for offline fakes."""
    if value is None:
        return {}
    if isinstance(value, bool):
        typed: dict[str, object] = {"boolValue": value}
    elif isinstance(value, (int, Decimal)):
        typed = {"numberValue": value}
    elif isinstance(value, float):
        typed = {"numberValue": Decimal(str(value))}
    elif isinstance(value, str):
        typed = {"stringValue": value}
    else:
        raise TypeError("unsupported cell value")
    cell: dict[str, object] = {
        "userEnteredValue": dict(typed),
        "effectiveValue": dict(typed),
    }
    if number_format is not None:
        cell["effectiveFormat"] = {"numberFormat": {"type": number_format}}
    return cell


def cell_formula(formula: str, evaluated: object = "") -> dict[str, object]:
    """Return a formula-backed Google Sheets ``CellData`` dictionary for offline fakes."""
    cell: dict[str, object] = {"userEnteredValue": {"formulaValue": formula}}
    if evaluated is None:
        cell["effectiveValue"] = {}
    elif isinstance(evaluated, dict):
        cell["effectiveValue"] = {"errorValue": dict(evaluated)}
    elif isinstance(evaluated, bool):
        cell["effectiveValue"] = {"boolValue": evaluated}
    elif isinstance(evaluated, (int, Decimal)):
        cell["effectiveValue"] = {"numberValue": evaluated}
    elif isinstance(evaluated, str):
        cell["effectiveValue"] = {"stringValue": evaluated}
    else:
        raise TypeError("unsupported formula evaluation")
    return cell


class _FakeHttpResponse:
    """Minimal offline response double matching :class:`WriterResponse`."""

    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload
        self.closed = False

    def json(self, **kwargs: object) -> object:
        """Return a deep copy decoded similarly to ``requests`` JSON parsing."""
        if isinstance(self._payload, Exception):
            raise self._payload
        return copy.deepcopy(self._payload)

    def close(self) -> None:
        """Mark the response closed."""
        self.closed = True


class FakeSheetsSession:
    """Offline Google Sheets REST fake holding formula and literal ``CellData`` grids."""

    def __init__(self, workbooks: Mapping[str, Mapping[str, list[list[dict[str, object]]]]]) -> None:
        """Initialize with synthetic ``spreadsheet_id -> tab -> CellData grid`` maps."""
        self.workbooks: dict[str, dict[str, list[list[dict[str, object]]]]] = copy.deepcopy(
            dict(workbooks)
        )
        self.requests: list[dict[str, object]] = []
        self.get_hook = None
        self.post_hook = None
        self.evaluate_formula_bug = False
        self.tamper_formula_on_post: tuple[str, int, int, str] | None = None
        self.corrupt_updated_range: str | None = None
        self.unexpected_tab_title: str | None = None
        self.drop_post_response = False
        self.apply_only_first_entries: int | None = None
        self.sheet_ids: dict[str, dict[str, int]] = {}

    def _sheet_id_map(self, workbook_id: str, workbook: Mapping[str, object]) -> dict[str, int]:
        """Return deterministic numeric ``sheetId``s for tabs in ``workbook``."""
        custom = self.sheet_ids.get(workbook_id)
        if custom is not None:
            return dict(custom)
        return {title: idx for idx, title in enumerate(workbook)}

    def _parse_workbook_id(self, url: str) -> str | None:
        """Extract the workbook ID from a Sheets REST URL."""
        parsed = urlsplit(url)
        prefix = "/v4/spreadsheets/"
        if not parsed.path.startswith(prefix):
            return None
        rest = parsed.path[len(prefix):]
        return rest.split("/", 1)[0].split(":", 1)[0] or None

    def _ensure_cell(self, tab: list[list[dict[str, object]]], row_idx: int, col_idx: int) -> None:
        """Extend a fake tab grid up to ``(row_idx, col_idx)`` with empty cells."""
        while len(tab) <= row_idx:
            tab.append([])
        while len(tab[row_idx]) <= col_idx:
            tab[row_idx].append({})

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> WriterResponse:
        """Serve one bounded ``spreadsheets.get`` response from synthetic grids."""
        self.requests.append({
            "method": "GET",
            "url": url,
            "params": dict(params),
            "timeout": timeout,
            "allow_redirects": allow_redirects,
            "verify": verify,
        })
        if self.get_hook is not None:
            override = self.get_hook(len(self.requests))
            if override is not None:
                if isinstance(override, Exception):
                    raise override
                return override
        workbook_id = self._parse_workbook_id(url)
        workbook = self.workbooks.get(workbook_id or "")
        if workbook is None:
            return _FakeHttpResponse(404, {})
        query = parse_qs(urlsplit(url).query)
        ranges = query.get("ranges", [])
        include_sheet_id = "sheetId" in params.get("fields", "")
        id_map = self._sheet_id_map(workbook_id or "", workbook)
        sheets_payload: list[dict[str, object]] = []
        for idx, raw_range in enumerate(ranges):
            parsed = _parse_a1_range(raw_range)
            if parsed is None:
                return _FakeHttpResponse(400, {})
            title, c1, r1, c2, r2 = parsed
            tab = workbook.get(title)
            if tab is None:
                return _FakeHttpResponse(400, {})
            row_data: list[dict[str, object]] = []
            for r in range(r1 - 1, min(r2, len(tab))):
                row = tab[r]
                row_data.append({
                    "values": [
                        copy.deepcopy(row[c]) if c < len(row) else {}
                        for c in range(c1, min(c2 + 1, len(row)))
                    ]
                })
            reported_title = (
                self.unexpected_tab_title
                if idx == 0 and self.unexpected_tab_title is not None
                else title
            )
            props: dict[str, object] = {"title": reported_title}
            if include_sheet_id:
                props["sheetId"] = id_map[title]
            sheets_payload.append({
                "properties": props,
                "data": [{
                    "startRow": r1 - 1,
                    "startColumn": c1,
                    "rowData": row_data,
                }],
            })
        return _FakeHttpResponse(200, {"sheets": sheets_payload})

    def _apply_spreadsheet_batch_update(
        self,
        workbook_id: str,
        workbook: dict[str, list[list[dict[str, object]]]],
        body: Mapping[str, object],
    ) -> WriterResponse:
        """Apply atomic ``insertDimension`` and ``updateCells`` requests in memory."""
        requests = body.get("requests")
        if not isinstance(requests, list):
            return _FakeHttpResponse(400, {})
        id_to_title = {
            sid: title for title, sid in self._sheet_id_map(workbook_id, workbook).items()
        }
        replies: list[dict[str, object]] = []
        for req in requests:
            if not isinstance(req, dict):
                return _FakeHttpResponse(400, {})
            if "insertDimension" in req:
                payload = req["insertDimension"]
                if not isinstance(payload, dict):
                    return _FakeHttpResponse(400, {})
                rng = payload.get("range")
                if not isinstance(rng, dict) or rng.get("dimension") != "ROWS":
                    return _FakeHttpResponse(400, {})
                title = id_to_title.get(rng.get("sheetId"))  # type: ignore[arg-type]
                start_idx = rng.get("startIndex")
                end_idx = rng.get("endIndex")
                if (
                    title is None
                    or type(start_idx) is not int
                    or type(end_idx) is not int
                    or start_idx < 0
                    or end_idx <= start_idx
                ):
                    return _FakeHttpResponse(400, {})
                tab = workbook[title]
                count = end_idx - start_idx
                from portfolio_dashboard.depot_row_plan import (
                    shift_formula_for_row_insert,
                )

                for row_cells in tab:
                    for cell in row_cells:
                        entered = cell.get("userEnteredValue")
                        if isinstance(entered, dict) and "formulaValue" in entered:
                            formula = entered["formulaValue"]
                            for _ in range(count):
                                formula = shift_formula_for_row_insert(
                                    formula,
                                    insert_row=start_idx + 1,
                                    target_sheet=title,
                                )
                            entered["formulaValue"] = formula
                for _ in range(count):
                    tab.insert(start_idx, [])
                replies.append({})
            elif "updateCells" in req:
                payload = req["updateCells"]
                if not isinstance(payload, dict) or payload.get("fields") not in (
                    "userEnteredValue",
                    "userEnteredValue,userEnteredFormat.numberFormat",
                ):
                    return _FakeHttpResponse(400, {})
                start = payload.get("start")
                rows_payload = payload.get("rows")
                if not isinstance(start, dict) or not isinstance(rows_payload, list):
                    return _FakeHttpResponse(400, {})
                title = id_to_title.get(start.get("sheetId"))  # type: ignore[arg-type]
                row_idx = start.get("rowIndex")
                col_idx = start.get("columnIndex")
                if (
                    title is None
                    or type(row_idx) is not int
                    or type(col_idx) is not int
                    or row_idx < 0
                    or col_idx < 0
                ):
                    return _FakeHttpResponse(400, {})
                tab = workbook[title]
                for r_off, row_obj in enumerate(rows_payload):
                    if not isinstance(row_obj, dict):
                        return _FakeHttpResponse(400, {})
                    values = row_obj.get("values", [])
                    if not isinstance(values, list):
                        return _FakeHttpResponse(400, {})
                    for c_off, cell_obj in enumerate(values):
                        if not isinstance(cell_obj, dict):
                            return _FakeHttpResponse(400, {})
                        self._ensure_cell(tab, row_idx + r_off, col_idx + c_off)
                        existing_format = (
                            tab[row_idx + r_off][col_idx + c_off].get("effectiveFormat")
                            if payload["fields"] == "userEnteredValue"
                            else cell_obj.get("userEnteredFormat")
                        )
                        entered = cell_obj.get("userEnteredValue", {})
                        if not isinstance(entered, dict):
                            return _FakeHttpResponse(400, {})
                        if not entered:
                            written: dict[str, object] = {}
                        elif "formulaValue" in entered:
                            written = {
                                "userEnteredValue": copy.deepcopy(entered),
                                "effectiveValue": {},
                            }
                        else:
                            # Like a real response, numbers are read back as Decimal.
                            written = cell_value(next(iter(entered.values())))
                        if existing_format is not None:
                            written["effectiveFormat"] = copy.deepcopy(existing_format)
                        tab[row_idx + r_off][col_idx + c_off] = written
                replies.append({})
            else:
                return _FakeHttpResponse(400, {})
        if self.tamper_formula_on_post is not None:
            t_tab, t_row, t_col, t_formula = self.tamper_formula_on_post
            self._ensure_cell(workbook[t_tab], t_row - 1, t_col)
            workbook[t_tab][t_row - 1][t_col] = cell_formula(t_formula, "")
        if self.drop_post_response:
            raise Timeout("synthetic response loss after commit")
        return _FakeHttpResponse(200, {"replies": replies})

    def post(
        self,
        url: str,
        *,
        json: dict[str, object],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> WriterResponse:
        """Apply one ``values:batchUpdate`` request literally when ``RAW`` is requested."""
        self.requests.append({
            "method": "POST",
            "url": url,
            "json": copy.deepcopy(json),
            "timeout": timeout,
            "allow_redirects": allow_redirects,
            "verify": verify,
        })
        if self.post_hook is not None:
            override = self.post_hook(len(self.requests))
            if override is not None:
                if isinstance(override, Exception):
                    raise override
                return override
        workbook_id = self._parse_workbook_id(url)
        workbook = self.workbooks.get(workbook_id or "")
        if workbook is None:
            return _FakeHttpResponse(404, {})
        if urlsplit(url).path.endswith(":batchUpdate") and not urlsplit(url).path.endswith(
            "/values:batchUpdate"
        ):
            return self._apply_spreadsheet_batch_update(workbook_id or "", workbook, json)
        value_mode = json.get("valueInputOption")
        data = json.get("data")
        if value_mode != "RAW" or not isinstance(data, list):
            return _FakeHttpResponse(400, {})
        responses: list[dict[str, object]] = []
        for idx, entry in enumerate(data):
            if (
                self.apply_only_first_entries is not None
                and idx >= self.apply_only_first_entries
            ):
                break
            parsed = _parse_a1_range(entry.get("range"))
            if parsed is None:
                return _FakeHttpResponse(400, {})
            title, c1, r1, c2, r2 = parsed
            tab = workbook.get(title)
            if tab is None or r1 != r2:
                return _FakeHttpResponse(400, {})
            values = entry.get("values", [])
            row_values = values[0] if values else []
            if len(values) != 1 or len(row_values) != c2 - c1 + 1:
                return _FakeHttpResponse(400, {})
            for offset, val in enumerate(row_values):
                col = c1 + offset
                self._ensure_cell(tab, r1 - 1, col)
                existing_format = tab[r1 - 1][col].get("effectiveFormat")
                if self.evaluate_formula_bug and isinstance(val, str) and val.startswith("="):
                    written = cell_formula(val, 2)
                else:
                    written = cell_value(val)
                if existing_format is not None:
                    written["effectiveFormat"] = copy.deepcopy(existing_format)
                tab[r1 - 1][col] = written
            reported_range = (
                self.corrupt_updated_range
                if self.corrupt_updated_range is not None
                else entry["range"]
            )
            responses.append({
                "updatedRange": reported_range,
                "updatedCells": len(row_values),
            })
        if self.tamper_formula_on_post is not None:
            t_tab, t_row, t_col, t_formula = self.tamper_formula_on_post
            self._ensure_cell(workbook[t_tab], t_row - 1, t_col)
            workbook[t_tab][t_row - 1][t_col] = cell_formula(t_formula, "")
        if self.drop_post_response:
            raise Timeout("synthetic response loss after commit")
        return _FakeHttpResponse(200, {"responses": responses})


class FakeWatchlistMembershipWriter:
    """Offline in-memory fake implementing :class:`WatchlistMembershipWriter`."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        spreadsheet_id: str = "synthetic-workbook",
        expected_owner_ref: str | None = None,
        allow_new_instruments: bool = False,
    ) -> None:
        """Initialize an empty in-memory membership fake."""
        self._config = WatchlistWriterConfig(
            enabled=enabled,
            spreadsheet_id=spreadsheet_id if enabled else None,
            watchlist_range="'Watchlist'!A1:K50" if enabled else None,
            allow_new_instruments=allow_new_instruments,
            expected_owner_ref=expected_owner_ref,
        )
        self._by_isin: dict[str, str] = {}
        self._by_tuple: dict[tuple[str, str, str], str] = {}
        self.recorded: list[tuple[str, WatchlistCandidate]] = []

    def inspect_membership(
        self,
        request: MembershipWriteRequest,
        *,
        grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Read in-memory membership state without recording a new entry."""
        if not self._config.enabled:
            return _result(MembershipWriteStatus.REFUSED, "writer_disabled")
        if (
            not isinstance(request, MembershipWriteRequest)
            or type(request.intent_id) is not str
            or not _HEX32_RE.fullmatch(request.intent_id)
            or type(request.report_id) is not str
            or not _HEX32_RE.fullmatch(request.report_id)
            or not isinstance(request.candidate, WatchlistCandidate)
        ):
            return _result(MembershipWriteStatus.REFUSED, "invalid_request")
        grant_err = _validate_grant(grant, request, self._config)
        if grant_err is not None:
            return _result(MembershipWriteStatus.REFUSED, grant_err)
        text_err = _validate_candidate_texts(request.candidate)
        if text_err is not None:
            return _result(MembershipWriteStatus.REFUSED, text_err)
        cand = request.candidate
        isin = _isin(cand.isin) if isinstance(cand.isin, str) else None
        key = (
            _norm_raw_token(cand.symbol),
            _norm_raw_token(cand.venue),
            _norm_raw_token(cand.currency),
        )
        if (isin is not None and isin in self._by_isin) or (
            all(part is not None for part in key) and key in self._by_tuple
        ):
            return _result(
                MembershipWriteStatus.ALREADY_PRESENT,
                "already_present_provisional",
                resolution_action=ResolutionAction.ALREADY_PRESENT,
                identity_status=IdentityStatus.PROVISIONAL,
            )
        return _result(
            MembershipWriteStatus.REFUSED,
            "new_unverified_candidate" if isin is None else "reuse_existing_unverified_instrument",
            resolution_action=ResolutionAction.ADD_WATCHLIST_CANDIDATE
            if isin is None
            else ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT,
            identity_status=IdentityStatus.PROVISIONAL,
        )

    def ensure_membership(
        self,
        request: MembershipWriteRequest,
        *,
        grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Validate grants and record unique synthetic memberships in memory."""
        if not self._config.enabled:
            return _result(MembershipWriteStatus.REFUSED, "writer_disabled")
        if (
            not isinstance(request, MembershipWriteRequest)
            or type(request.intent_id) is not str
            or not _HEX32_RE.fullmatch(request.intent_id)
            or type(request.report_id) is not str
            or not _HEX32_RE.fullmatch(request.report_id)
            or not isinstance(request.candidate, WatchlistCandidate)
        ):
            return _result(MembershipWriteStatus.REFUSED, "invalid_request")
        grant_err = _validate_grant(grant, request, self._config)
        if grant_err is not None:
            return _result(MembershipWriteStatus.REFUSED, grant_err)
        text_err = _validate_candidate_texts(request.candidate)
        if text_err is not None:
            return _result(MembershipWriteStatus.REFUSED, text_err)
        cand = request.candidate
        isin = _isin(cand.isin) if isinstance(cand.isin, str) else None
        key = (
            (_norm_raw_token(cand.symbol), _norm_raw_token(cand.venue), _norm_raw_token(cand.currency))
        )
        if isin is not None and isin in self._by_isin:
            return _result(
                MembershipWriteStatus.ALREADY_PRESENT,
                "already_present_provisional",
                resolution_action=ResolutionAction.ALREADY_PRESENT,
                identity_status=IdentityStatus.PROVISIONAL,
            )
        if all(part is not None for part in key) and key in self._by_tuple:
            return _result(
                MembershipWriteStatus.ALREADY_PRESENT,
                "already_present_provisional",
                resolution_action=ResolutionAction.ALREADY_PRESENT,
                identity_status=IdentityStatus.PROVISIONAL,
            )
        self.recorded.append((request.intent_id, cand))
        if isin is not None:
            self._by_isin[isin] = request.intent_id
        if all(part is not None for part in key):
            self._by_tuple[(key[0], key[1], key[2])] = request.intent_id  # type: ignore[index]
        return _result(
            MembershipWriteStatus.WRITTEN,
            "new_unverified_candidate" if isin is None else "reuse_existing_unverified_instrument",
            resolution_action=ResolutionAction.ADD_WATCHLIST_CANDIDATE
            if isin is None
            else ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT,
            identity_status=IdentityStatus.PROVISIONAL,
        )
