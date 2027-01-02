"""Source-independent reads of the journal, watchlist and leverage inputs.

The Sheet adapter is imported only when a Sheet source is built, because the
app imports this module and must not load the adapter (test_runtime_guard.py).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, DecimalException
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from portfolio_dashboard.config import ConfigurationError, SourceConfig, SourceKind
from portfolio_dashboard.models import DataWarning, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.watchlist_sheet import WatchlistSnapshot

if TYPE_CHECKING:
    from portfolio_dashboard.journal_db.bookings import (
        DerivativeInputs,
        RecordedPrice,
        WatchlistEntry,
    )
    from portfolio_dashboard.ledger import Transaction
    from portfolio_dashboard.sheet_tables import InstrumentRecord
    from portfolio_dashboard.sheets_adapter import (
        JournalReadResult,
        JournalSheetsReader,
        LeverageReadResult,
        SheetsSession,
    )

_JOURNAL_UNAVAILABLE = "journal_unavailable"
_JOURNAL_READ_FAILED = "Die Journaldatenbank konnte nicht gelesen werden."


def journal_source_label(kind: SourceKind) -> str:
    """Return the German display name of the selected journal source.

    :param kind: Configured journal source kind.
    :return: ``"Journaldatenbank"`` for SQLite, ``"Sheet"`` otherwise.
    """
    return "Journaldatenbank" if kind is SourceKind.JOURNAL_DB else "Sheet"


def build_journal_source(
    config: SourceConfig,
    venues: Mapping[str, str],
    *,
    session: SheetsSession | None = None,
) -> JournalSource:
    """Build the configured journal source without creating a Google session for ``journal_db``.

    :param config: Validated source configuration.
    :param venues: Supported depot venues and required currencies.
    :param session: Optional authorized read-only Sheets session for ``google_sheets``.
    :return: ``DatabaseJournalSource`` or ``SheetsJournalSource``.
    :raises ConfigurationError: The selected source is unsupported or lacks its path.
    """
    if config.kind is SourceKind.JOURNAL_DB:
        if not config.journal_db_file:
            raise ConfigurationError("Produktivkonfiguration fehlt: JOURNAL_DB_FILE.")
        return DatabaseJournalSource(Path(config.journal_db_file), venues)
    if config.kind is SourceKind.GOOGLE_SHEETS:
        if session is None:
            from portfolio_dashboard.sheets_session import build_readonly_session

            session = build_readonly_session(config.credentials_file)
        return SheetsJournalSource(config, session, venues)
    raise ConfigurationError("Nicht unterstützte Quelle: PORTFOLIO_SOURCE.")


class JournalSource(Protocol):
    """Read each input independently for a caller-supplied attempt time."""

    def read_journal(self, attempted_at: datetime) -> JournalReadResult:
        """Return the depot snapshot, journal tables and ledger for the attempt."""
        ...

    @property
    def watchlist_reader(self) -> Callable[[datetime], WatchlistSnapshot] | None:
        """Return the watchlist read callable, or None if the source has no watchlist."""
        ...

    def read_leverage(self, attempted_at: datetime) -> LeverageReadResult:
        """Return the leverage inputs for the attempt."""
        ...


@dataclass(frozen=True, slots=True)
class SheetsJournalSource:
    """Delegate to the existing Sheet readers using an authorized read-only session."""

    source: SourceConfig = field(repr=False)
    session: SheetsSession = field(repr=False)
    venues: Mapping[str, str] = field(repr=False)
    _journal: JournalSheetsReader = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Validate the Sheet configuration without making a request."""
        from portfolio_dashboard.sheets_adapter import JournalSheetsReader

        object.__setattr__(
            self, "_journal", JournalSheetsReader(self.source, self.session, self.venues),
        )

    def read_journal(self, attempted_at: datetime) -> JournalReadResult:
        """Read the three journal tables with one request."""
        return self._journal.read(attempted_at=attempted_at)

    @property
    def watchlist_reader(self) -> Callable[[datetime], WatchlistSnapshot] | None:
        """Prepare the separate watchlist read when a range is configured."""
        if self.source.watchlist_range is None:
            return None
        from portfolio_dashboard.watchlist_refresh import WatchlistSheetsReader

        return WatchlistSheetsReader(self.source, self.session).read

    def read_leverage(self, attempted_at: datetime) -> LeverageReadResult:
        """Read the optional leverage tab separately from the journal."""
        from portfolio_dashboard.sheets_adapter import read_leverage

        return read_leverage(self.source, self.session, attempted_at=attempted_at)


@dataclass(frozen=True, slots=True)
class _DatabaseSnapshot:
    """All journal inputs captured from one read-only SQLite snapshot."""

    instruments: tuple[InstrumentRecord, ...]
    transactions: tuple[Transaction, ...]
    prices: tuple[tuple[str, tuple[RecordedPrice, ...]], ...]
    watchlist: tuple[WatchlistEntry, ...]
    derivatives: tuple[DerivativeInputs, ...]


def _read_database_snapshot(path: Path) -> _DatabaseSnapshot:
    """Open an existing current journal read-only and read all tables in one snapshot.

    :param path: Private path of the journal database.
    :return: Consistent snapshot of instruments, bookings, manual prices, watchlist and derivatives.
    :raises JournalDbError: The database cannot be opened or read, or has a different schema version.
    """
    from portfolio_dashboard.journal_db.bookings import JournalRepository
    from portfolio_dashboard.journal_db.database import (
        JournalDbError,
        open_current_journal,
    )

    try:
        with closing(open_current_journal(path, read_only=True)) as db, db:
            repo = JournalRepository(db)
            # Deferred BEGIN pins the snapshot at the first SELECT below so concurrent
            # commits are either fully included or fully excluded across all tables.
            db.execute("BEGIN")
            # Repository records carry source_row 0; number each table stably from 1 so
            # consumers that key positions by source_row never collide.
            instruments = tuple(
                replace(record, source_row=row)
                for row, record in enumerate(repo.instruments(), start=1)
            )
            transactions = tuple(
                replace(version.as_transaction(), source_row=row)
                for row, version in enumerate(repo.valid_bookings(), start=1)
            )
            prices = tuple(
                (record.isin, repo.manual_prices(record.isin))
                for record in instruments
            )
            watchlist = repo.watchlist_entries()
            known_isins = {record.isin for record in instruments}
            if any(entry.isin not in known_isins for entry in watchlist):
                raise JournalDbError(_JOURNAL_READ_FAILED)
            derivatives = tuple(
                item for record in instruments
                if (item := repo.derivative(record.isin)) is not None
            )
    except (sqlite3.Error, ValueError, DecimalException):
        # A value that cannot be decoded is a failed read; its error may quote the value.
        raise JournalDbError(_JOURNAL_READ_FAILED) from None
    return _DatabaseSnapshot(instruments, transactions, prices, watchlist, derivatives)


def _build_watchlist_snapshot(
    snapshot: _DatabaseSnapshot,
    venues: Mapping[str, str],
    attempted_at: datetime,
) -> WatchlistSnapshot:
    """Build a name-ordered ``WatchlistSnapshot`` from one database snapshot.

    :param snapshot: Consistent read-only journal snapshot.
    :param venues: Supported depot venues and required currencies.
    :param attempted_at: Time of the read, with a time zone.
    :return: Complete watchlist snapshot with empty Sheet-only columns.
    """
    from portfolio_dashboard.models import (
        Provenance,
        QuoteUnit,
        Valuation,
        ValuationSource,
        ValueStatus,
    )
    from portfolio_dashboard.sheet_tables import verified_listings
    from portfolio_dashboard.watchlist_sheet import (
        WatchlistItem,
        WatchlistRowStatus,
        _mapping,
    )

    instruments = {record.isin: record for record in snapshot.instruments}
    listings, listing_warnings = verified_listings(snapshot.instruments, venues)
    listing_by_isin = {listing.isin: listing for listing in listings}
    warnings_by_row: dict[int, list[DataWarning]] = {}
    for warning in listing_warnings:
        if warning.source_row is not None:
            warnings_by_row.setdefault(warning.source_row, []).append(warning)

    joined = sorted(
        ((entry, instruments[entry.isin]) for entry in snapshot.watchlist),
        key=lambda pair: (pair[1].name.casefold(), pair[1].isin),
    )
    provenance = Provenance(ValuationSource.SHEET, attempted_at)
    empty_price = Valuation(None, ValueStatus.MISSING, provenance, QuoteUnit("EUR", Decimal("1")))
    items: list[WatchlistItem] = []
    warnings: list[DataWarning] = []
    symbol_rows: dict[str, int] = {}
    for source_row, (entry, record) in enumerate(joined, start=1):
        row_warnings: list[DataWarning] = []
        listing = None if entry.provisional else listing_by_isin.get(entry.isin)
        if listing is not None and listing.instrument.provider_mapping is not None:
            provider = listing.instrument.provider_mapping
            candidate, status, mapping_warnings = _mapping(
                {
                    "symbol": provider.symbol,
                    "exchange": listing.instrument.trading_venue,
                    "currency": listing.instrument.quote_unit.currency,
                },
                record.instrument_type,
                False,
                source_row,
                symbol_rows,
            )
            row_warnings.extend(mapping_warnings)
        else:
            candidate = None
            status = WatchlistRowStatus.SHEET_ONLY
            if not entry.provisional:
                row_warnings.extend(
                    replace(warning, source_row=source_row)
                    for warning in warnings_by_row.get(record.source_row, ())
                )
        items.append(WatchlistItem(
            record.name,
            source_row,
            empty_price,
            None,
            None,
            status,
            candidate,
            None,
            record.instrument_type,
            record.category,
            tuple(row_warnings),
            record.isin,
        ))
        warnings.extend(row_warnings)
    return WatchlistSnapshot(attempted_at, SnapshotStatus.COMPLETE, tuple(items), tuple(warnings))


@dataclass(frozen=True, slots=True)
class DatabaseJournalSource:
    """Read the journal from a private SQLite database without creating or migrating it."""

    path: Path = field(repr=False)
    venues: Mapping[str, str] = field(repr=False)
    _snapshot: _DatabaseSnapshot | None = field(default=None, repr=False)
    _error: str | None = field(default=None, repr=False)

    def pin_snapshot(self) -> DatabaseJournalSource:
        """Read once and return a source that serves all inputs from that snapshot.

        :return: Source bound to the captured snapshot or its safe error message.
        """
        from portfolio_dashboard.journal_db.database import JournalDbError

        try:
            return DatabaseJournalSource(
                self.path, self.venues, _snapshot=_read_database_snapshot(self.path),
            )
        except JournalDbError as exc:
            return DatabaseJournalSource(self.path, self.venues, _error=str(exc))

    def _load(self) -> _DatabaseSnapshot:
        """Return the pinned snapshot/error, or read a fresh snapshot from disk."""
        from portfolio_dashboard.journal_db.database import JournalDbError

        if self._error is not None:
            raise JournalDbError(self._error)
        if self._snapshot is not None:
            return self._snapshot
        return _read_database_snapshot(self.path)

    def read_journal(self, attempted_at: datetime) -> JournalReadResult:
        """Read one consistent journal snapshot and build the depot with ``build_portfolio``.

        :param attempted_at: Time of the read, with a time zone.
        :return: Snapshot, verified listings, tables and ledger; ``FAILED`` on read errors.
        """
        from portfolio_dashboard.journal_db.database import JournalDbError
        from portfolio_dashboard.sheet_tables import (
            ManualPrice,
            Tables,
            build_portfolio,
        )
        from portfolio_dashboard.sheets_adapter import JournalReadResult

        PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE)  # validates the clock
        try:
            snapshot = self._load()
        except JournalDbError as exc:
            return JournalReadResult(PortfolioSnapshot(
                attempted_at, SnapshotStatus.FAILED,
                warnings=(DataWarning(_JOURNAL_UNAVAILABLE, str(exc)),),
            ))

        price_rows = count(1)
        prices = tuple(
            ManualPrice(isin, entry.price_eur, next(price_rows), entry.day)
            for isin, entries in snapshot.prices
            for entry in entries
        )
        tables = Tables(snapshot.instruments, snapshot.transactions, prices)
        result = build_portfolio(tables, imported_at=attempted_at, venues=self.venues)
        return JournalReadResult(result.snapshot, result.listings, tables, result.ledger)

    @property
    def watchlist_reader(self) -> Callable[[datetime], WatchlistSnapshot] | None:
        """Return the watchlist reader backed by the journal database."""
        return self.read_watchlist

    def read_watchlist(self, attempted_at: datetime) -> WatchlistSnapshot:
        """Build the watchlist snapshot from ``watchlist`` joined with ``instrument``.

        :param attempted_at: Time of the read, with a time zone.
        :return: Name-ordered watchlist snapshot; ``FAILED`` on read errors.
        """
        from portfolio_dashboard.journal_db.database import JournalDbError

        WatchlistSnapshot(attempted_at, SnapshotStatus.COMPLETE)  # validates the clock
        try:
            snapshot = self._load()
        except JournalDbError as exc:
            return WatchlistSnapshot(
                attempted_at, SnapshotStatus.FAILED,
                warnings=(DataWarning(_JOURNAL_UNAVAILABLE, str(exc)),),
            )
        return _build_watchlist_snapshot(snapshot, self.venues, attempted_at)

    def read_leverage(self, attempted_at: datetime) -> LeverageReadResult:
        """Read leverage inputs from one consistent read-only database snapshot.

        :param attempted_at: Time of the read, with a time zone.
        :return: Leverage inputs by product ISIN; ``complete=False`` on read errors.
        """
        from portfolio_dashboard.journal_db.database import JournalDbError
        from portfolio_dashboard.sheet_tables import leverage_from_inputs
        from portfolio_dashboard.sheets_adapter import LeverageReadResult

        PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE)  # validates the clock
        try:
            snapshot = self._load()
        except JournalDbError as exc:
            return LeverageReadResult(complete=False, warnings=(
                DataWarning(_JOURNAL_UNAVAILABLE, str(exc), "derivate"),
            ))
        entries = (
            (
                row,
                item.isin,
                item.direction,
                (
                    item.factor_at_purchase,
                    item.underlying_at_purchase,
                    item.fx_at_purchase,
                    item.price_at_purchase_eur,
                    item.underlying_now,
                    item.fx_now,
                ),
            )
            for row, item in enumerate(snapshot.derivatives, start=1)
        )
        leverage, warnings = leverage_from_inputs(entries)
        return LeverageReadResult(leverage, warnings)
