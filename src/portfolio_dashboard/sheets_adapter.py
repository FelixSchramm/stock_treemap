"""One bounded, read-only Sheets REST request per explicit import attempt.

No environment/credential-file reads, discovery, retries, cache or UI wiring.
The host must authorize the owner before constructing a session or calling read.
The depot reads the journal tables of ADR 0012 in one ``values:batchGet``. The
optional tab Derivate has its own request, because one unknown tab fails a batch.
"""

import logging
import math
import re
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from urllib.parse import quote

from requests.exceptions import Timeout

from portfolio_dashboard.config import SourceConfig, SourceKind
from portfolio_dashboard.instruments import VerifiedListing
from portfolio_dashboard.ledger import Ledger
from portfolio_dashboard.models import DataWarning, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.portfolio_risk import Leverage
from portfolio_dashboard.sheet_parser import (
    SheetParseResult,
)
from portfolio_dashboard.sheet_tables import (
    LEVERAGE_RANGE,
    TABLE_RANGES,
    Tables,
    TableSchemaError,
    build_portfolio,
    parse_leverage,
    parse_tables,
)

SHEETS_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
_PRIVATE_READ = ContextVar("private_sheet_read", default=False)


class _TransportLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _PRIVATE_READ.get()


_TRANSPORT_LOG_FILTER = _TransportLogFilter()


@contextmanager
def _private_transport_diagnostics():
    # HTTP DEBUG records can contain full URLs or provider details.
    # Filters remain inert outside this context and do not silence other threads.
    for name in ("urllib3.connectionpool", "google.auth.transport.requests"):
        logging.getLogger(name).addFilter(_TRANSPORT_LOG_FILTER)
    token = _PRIVATE_READ.set(True)
    try:
        yield
    finally:
        _PRIVATE_READ.reset(token)


class SheetsConfigurationError(ValueError):
    """Neutral input error; never includes source or credential values."""


class SheetsResponse(Protocol):
    status_code: int

    def json(self, **kwargs: object) -> object: ...

    def close(self) -> None: ...


class SheetsSession(Protocol):
    """Host-authorized transport with the sole spreadsheets.readonly scope.

    Scope/identity verification and credential lifecycle belong to the host.
    Only GET is available to this adapter, including in synthetic transports.
    """

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> SheetsResponse: ...


def _timeout(value: float) -> float:
    if type(value) not in (int, float):
        raise SheetsConfigurationError("Timeout must be finite and positive.")
    try:
        valid = math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise SheetsConfigurationError("Timeout must be finite and positive.")
    return float(value)


@dataclass(frozen=True, slots=True, repr=False)
class SheetsReadResult:
    """Safe outer representation; parsed holdings still require protected access."""

    parsed: SheetParseResult

    @property
    def snapshot(self) -> PortfolioSnapshot:
        return self.parsed.snapshot

    def __repr__(self) -> str:
        return f"SheetsReadResult(status={self.snapshot.status.value!r})"


def _failed(attempted_at: datetime, code: str, message: str) -> SheetsReadResult:
    return SheetsReadResult(
        SheetParseResult(
            PortfolioSnapshot(
                attempted_at,
                SnapshotStatus.FAILED,
                warnings=(DataWarning(code, message),),
            )
        )
    )


def _http_failure(attempted_at: datetime, status: int) -> SheetsReadResult:
    if status == 401:
        code, message = (
            "sheet_authentication_failed",
            "Sheet identity was not accepted.",
        )
    elif status == 403:
        code, message = "sheet_permission_denied", "Sheet read permission was denied."
    elif status == 404:
        code, message = (
            "sheet_source_unavailable",
            "Configured Sheet source is unavailable.",
        )
    elif status == 429:
        code, message = "sheet_rate_limited", "Sheet read limit was reached."
    elif 500 <= status <= 599:
        code, message = "sheet_unavailable", "Sheet service is temporarily unavailable."
    else:
        code, message = "sheet_http_error", "Sheet read request did not succeed."
    return _failed(attempted_at, code, message)


def _reject_constant(value: str) -> None:
    raise ValueError("Invalid JSON number.")


def _failed_snapshot(attempted_at: datetime, code: str, message: str) -> PortfolioSnapshot:
    return PortfolioSnapshot(
        attempted_at, SnapshotStatus.FAILED, warnings=(DataWarning(code, message),)
    )


def _batch_url(source: SourceConfig, ranges: Sequence[str]) -> str:
    """``values:batchGet`` URL of the configured spreadsheet for fixed ranges."""
    if not isinstance(source, SourceConfig) or source.kind is not SourceKind.GOOGLE_SHEETS:
        raise SheetsConfigurationError("Explicit Google Sheets source required.")
    source_id = source.spreadsheet_id
    if not isinstance(source_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", source_id):
        raise SheetsConfigurationError("Spreadsheet identifier is missing or invalid.")
    query = "&".join(f"ranges={quote(r, safe='')}" for r in ranges)
    return (
        "https://sheets.googleapis.com/v4/spreadsheets/"
        f"{quote(source_id, safe='')}/values:batchGet?{query}"
    )


def _fetch_tables(
    session: SheetsSession, url: str, ranges: Sequence[str], *, timeout_seconds: float,
    attempted_at: datetime,
) -> list[list[list[object]]] | PortfolioSnapshot:
    """Fetch once and validate the envelope.

    :return: the rows per range, or a FAILED snapshot with a neutral code.
    """
    invalid = _failed_snapshot(
        attempted_at, "sheet_invalid_response", "Sheet response could not be interpreted.")
    try:
        with _private_transport_diagnostics():
            response = session.get(
                url,
                params={
                    "majorDimension": "ROWS",
                    "valueRenderOption": "UNFORMATTED_VALUE",
                    "dateTimeRenderOption": "SERIAL_NUMBER",
                    "fields": "valueRanges(majorDimension,values)",
                },
                timeout=timeout_seconds,
                allow_redirects=False,
                verify=True,
            )
            try:
                status = response.status_code
                if type(status) is not int:
                    return invalid
                if status == 400:
                    # The ranges are fixed, so only a tab that does not exist is left.
                    return _failed_snapshot(
                        attempted_at, "sheet_range_unavailable",
                        "A requested Sheet tab does not exist.")
                if status != 200:
                    return _http_failure(attempted_at, status).snapshot
                payload = response.json(parse_float=Decimal, parse_constant=_reject_constant)
            finally:
                response.close()
    except (Timeout, TimeoutError):
        return _failed_snapshot(attempted_at, "sheet_timeout", "Sheet read timed out.")
    except ValueError:
        return invalid
    except Exception:
        # Transport/auth exceptions can contain URLs, response bodies or tokens.
        return _failed_snapshot(
            attempted_at, "sheet_transport_error", "Sheet read could not be completed.")

    tables = payload.get("valueRanges") if isinstance(payload, dict) else None
    if not isinstance(tables, list) or len(tables) != len(ranges):
        return invalid
    values = []
    for entry, cell_range in zip(tables, ranges):
        match = re.search(r"!A([0-9]+):([A-Z])([0-9]+)$", cell_range)
        columns = ord(match.group(2)) - ord("A") + 1
        rows_allowed = int(match.group(3)) - int(match.group(1)) + 1
        rows = entry.get("values", []) if isinstance(entry, dict) else None
        if (
            not isinstance(entry, dict)
            or entry.get("majorDimension", "ROWS") != "ROWS"
            or not isinstance(rows, list)
            or len(rows) > rows_allowed
            or any(
                not isinstance(row, list)
                or len(row) > columns
                or any(
                    type(cell) not in (str, int, float, Decimal, bool, type(None))
                    for cell in row
                )
                for row in rows
            )
        ):
            return invalid
        values.append(rows)
    return values


@dataclass(frozen=True, slots=True, repr=False)
class JournalReadResult:
    """Snapshot plus the verified depot listings, the parsed tables (instruments,
    transactions, manual prices) and the ledger of the same request; a failed
    read has no tables and no ledger."""

    snapshot: PortfolioSnapshot
    listings: tuple[VerifiedListing, ...] = ()
    tables: Tables | None = None
    ledger: Ledger | None = None

    def __repr__(self) -> str:
        return f"JournalReadResult(status={self.snapshot.status.value!r})"


@dataclass(frozen=True, slots=True)
class JournalSheetsReader:
    """One read-only ``values:batchGet`` for Instrumente, Transaktionen, Kurse_manuell.

    Same transport rules as ``SheetsAdapter``: single GET, no redirects, TLS
    verification, neutral failures and private transport diagnostics.
    ``venues`` maps each supported Yahoo venue code to its required currency.
    """

    source: SourceConfig = field(repr=False)
    session: SheetsSession = field(repr=False)
    venues: Mapping[str, str] = field(repr=False)
    timeout_seconds: float = 10
    _url: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        url = _batch_url(self.source, TABLE_RANGES)
        object.__setattr__(self, "timeout_seconds", _timeout(self.timeout_seconds))
        object.__setattr__(self, "_url", url)

    def read(self, *, attempted_at: datetime) -> JournalReadResult:
        """Fetch once, validate the envelope, then parse and build the depot."""
        PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE)  # validates the clock
        values = _fetch_tables(
            self.session, self._url, TABLE_RANGES, timeout_seconds=self.timeout_seconds,
            attempted_at=attempted_at)
        if isinstance(values, PortfolioSnapshot):
            return JournalReadResult(values)
        try:
            parsed = parse_tables(*values)
        except TableSchemaError as exc:
            return JournalReadResult(
                _failed_snapshot(attempted_at, "sheet_schema_error", str(exc))
            )
        result = build_portfolio(parsed, imported_at=attempted_at, venues=self.venues)
        return JournalReadResult(result.snapshot, result.listings, parsed, result.ledger)


@dataclass(frozen=True, slots=True, repr=False)
class LeverageReadResult:
    """Leverage data per product ISIN of the optional tab Derivate. A warning
    without a row says why the whole tab gave no data. ``complete`` is False if
    an existing tab could not be used; a missing tab and bad rows are no failure."""

    leverage: Mapping[str, Leverage] = field(default_factory=dict)
    warnings: tuple[DataWarning, ...] = ()
    complete: bool = True

    def __repr__(self) -> str:
        return f"LeverageReadResult(complete={self.complete})"


def read_leverage(
    source: SourceConfig, session: SheetsSession, *, attempted_at: datetime,
    timeout_seconds: float = 10,
) -> LeverageReadResult:
    """Read the optional tab Derivate with its own single GET; failures are warnings.

    :param source: the configured spreadsheet.
    :param session: authorized read-only session.
    :param attempted_at: time of the read, with a time zone.
    """
    values = _fetch_tables(
        session, _batch_url(source, (LEVERAGE_RANGE,)), (LEVERAGE_RANGE,),
        timeout_seconds=_timeout(timeout_seconds), attempted_at=attempted_at)
    if isinstance(values, PortfolioSnapshot):
        if values.warnings[0].code == "sheet_range_unavailable":
            return LeverageReadResult(warnings=(
                DataWarning("leverage_tab_missing", "Das Blatt Derivate fehlt.", "derivate"),))
        return LeverageReadResult(complete=False, warnings=(DataWarning(
            values.warnings[0].code, "Das Blatt Derivate konnte nicht gelesen werden.",
            "derivate"),))
    try:
        leverage, warnings = parse_leverage(values[0])
    except TableSchemaError as exc:
        return LeverageReadResult(complete=False, warnings=(
            DataWarning("sheet_schema_error", str(exc), "derivate"),))
    return LeverageReadResult(leverage, warnings)
