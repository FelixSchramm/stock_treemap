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
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from portfolio_dashboard.config import SourceConfig
from portfolio_dashboard.models import DataWarning, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.watchlist_sheet import WatchlistSnapshot

if TYPE_CHECKING:
    from portfolio_dashboard.journal_db.bookings import (
        BookingVersion,
        DerivativeInputs,
        RecordedPrice,
        WatchlistEntry,
    )
    from portfolio_dashboard.sheet_tables import InstrumentRecord
    from portfolio_dashboard.sheets_adapter import (
        JournalReadResult,
        JournalSheetsReader,
        LeverageReadResult,
        SheetsSession,
    )

_JOURNAL_UNAVAILABLE = "journal_unavailable"
_JOURNAL_READ_FAILED = "Die Journaldatenbank konnte nicht gelesen werden."
_LEVERAGE_READ_FAILED = "Die Hebeldaten konnten nicht gelesen werden."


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
    bookings: tuple[BookingVersion, ...]
    prices: tuple[tuple[str, tuple[RecordedPrice, ...]], ...]
    watchlist: tuple[WatchlistEntry, ...]
    derivatives: tuple[DerivativeInputs, ...]


def _read_database_snapshot(path: Path) -> _DatabaseSnapshot:
    """Open an existing current journal read-only and read all tables in one snapshot.

    :param path: Private path of the journal database.
    :return: Consistent snapshot of instruments, bookings, manual prices, watchlist and derivatives.
    :raises JournalDbError: The database cannot be opened or has a different schema version.
    :raises sqlite3.Error: Reading failed (for example because a lock blocked the query).
    """
    from portfolio_dashboard.journal_db.bookings import JournalRepository
    from portfolio_dashboard.journal_db.database import open_current_journal

    with closing(open_current_journal(path, read_only=True)) as db:
        repo = JournalRepository(db)
        with db:
            # Deferred BEGIN pins the snapshot at the first SELECT below so concurrent
            # commits are either fully included or fully excluded across all tables.
            db.execute("BEGIN")
            instruments = repo.instruments()
            bookings = repo.valid_bookings()
            prices = tuple(
                (record.isin, repo.manual_prices(record.isin))
                for record in instruments
            )
            watchlist = repo.watchlist_entries()
            derivatives = tuple(
                item for record in instruments
                if (item := repo.derivative(record.isin)) is not None
            )
    return _DatabaseSnapshot(instruments, bookings, prices, watchlist, derivatives)


@dataclass(frozen=True, slots=True)
class DatabaseJournalSource:
    """Read the journal from a private SQLite database without creating or migrating it."""

    path: Path = field(repr=False)
    venues: Mapping[str, str] = field(repr=False)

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
            snapshot = _read_database_snapshot(self.path)
        except JournalDbError as exc:
            return JournalReadResult(PortfolioSnapshot(
                attempted_at, SnapshotStatus.FAILED,
                warnings=(DataWarning(_JOURNAL_UNAVAILABLE, str(exc)),),
            ))
        except sqlite3.Error:
            return JournalReadResult(PortfolioSnapshot(
                attempted_at, SnapshotStatus.FAILED,
                warnings=(DataWarning(_JOURNAL_UNAVAILABLE, _JOURNAL_READ_FAILED),),
            ))

        # Repository records carry source_row 0; number each table stably from 1 so
        # consumers that key positions by source_row never collide.
        instruments = tuple(
            replace(record, source_row=row)
            for row, record in enumerate(snapshot.instruments, start=1)
        )
        transactions = tuple(
            replace(version.as_transaction(), source_row=row)
            for row, version in enumerate(snapshot.bookings, start=1)
        )
        price_rows = count(1)
        prices = tuple(
            ManualPrice(isin, entry.price_eur, next(price_rows), entry.day)
            for isin, entries in snapshot.prices
            for entry in entries
        )
        tables = Tables(instruments, transactions, prices)
        result = build_portfolio(tables, imported_at=attempted_at, venues=self.venues)
        return JournalReadResult(result.snapshot, result.listings, tables, result.ledger)

    @property
    def watchlist_reader(self) -> Callable[[datetime], WatchlistSnapshot] | None:
        """Return None because database watchlist reading is handled in a later issue."""
        return None

    def read_leverage(self, attempted_at: datetime) -> LeverageReadResult:
        """Read leverage inputs from one consistent read-only database snapshot.

        :param attempted_at: Time of the read, with a time zone.
        :return: Leverage inputs by product ISIN; ``complete=False`` on read errors.
        """
        from portfolio_dashboard.journal_db.database import JournalDbError
        from portfolio_dashboard.portfolio_risk import Leverage
        from portfolio_dashboard.sheets_adapter import LeverageReadResult

        PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE)  # validates the clock
        try:
            snapshot = _read_database_snapshot(self.path)
        except JournalDbError as exc:
            return LeverageReadResult(complete=False, warnings=(
                DataWarning(_JOURNAL_UNAVAILABLE, str(exc), "derivate"),
            ))
        except sqlite3.Error:
            return LeverageReadResult(complete=False, warnings=(
                DataWarning(_JOURNAL_UNAVAILABLE, _LEVERAGE_READ_FAILED, "derivate"),
            ))
        leverage = {
            item.isin: Leverage(
                item.direction == "Short",
                item.factor_at_purchase,
                item.price_at_purchase_eur,
                item.underlying_at_purchase * item.fx_at_purchase,
                item.underlying_now * item.fx_now,
            )
            for item in snapshot.derivatives
        }
        return LeverageReadResult(leverage)
