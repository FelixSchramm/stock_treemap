"""Source-independent reads of the journal, watchlist and leverage inputs.

The Sheet adapter is imported only when a Sheet source is built, because the
app imports this module and must not load the adapter (test_runtime_guard.py).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from portfolio_dashboard.config import SourceConfig
from portfolio_dashboard.watchlist_sheet import WatchlistSnapshot

if TYPE_CHECKING:
    from portfolio_dashboard.sheets_adapter import (
        JournalReadResult,
        JournalSheetsReader,
        LeverageReadResult,
        SheetsSession,
    )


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
