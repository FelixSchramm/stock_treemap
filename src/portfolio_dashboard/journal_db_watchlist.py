"""Watchlist membership in the active journal, shared by MCP and report sync."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import DecimalException
from pathlib import Path

from portfolio_dashboard.journal_db.bookings import JournalRepository, WatchlistEntry
from portfolio_dashboard.journal_db.database import (
    JournalDbError,
    active_journal_since,
    open_current_journal,
)
from portfolio_dashboard.journal_source import (
    _build_watchlist_snapshot,
    _DatabaseSnapshot,
)
from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.watchlist_identity import (
    ResolutionAction,
    WatchlistCandidate,
    resolve_watchlist_candidate,
)
from portfolio_dashboard.watchlist_writer import (
    _HEX32_RE,
    MembershipWriteRequest,
    MembershipWriteResult,
    MembershipWriteStatus,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    _result,
    _validate_candidate_texts,
    _validate_grant,
)

logger = logging.getLogger(__name__)
JOURNAL_WATCHLIST_UNAVAILABLE = "Die aktive Journaldatenbank ist für Watchlist-Änderungen nicht verfügbar."


@dataclass(frozen=True, repr=False)
class DatabaseWatchlistSnapshot:
    """Inputs used for both validation and optimistic concurrency."""

    since: str
    instruments: tuple[InstrumentRecord, ...]
    entries: tuple[WatchlistEntry, ...]
    membership: tuple[tuple[str, bool, int], ...]
    held: frozenset[str]


@dataclass(frozen=True, repr=False)
class MembershipPlan:
    """One exact membership change and an optional unverified instrument insert."""

    isin: str
    provisional: bool
    instrument: InstrumentRecord | None = None
    listing: tuple[str, str, str] | None = None


@contextmanager
def watchlist_transaction(path: Path, *, write: bool = False) -> Iterator[tuple[JournalRepository, str]]:
    """Hold the selected journal's activation state for the whole operation."""
    try:
        with closing(open_current_journal(path, read_only=not write)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            since = active_journal_since(db)
            if since is None:
                raise JournalDbError(JOURNAL_WATCHLIST_UNAVAILABLE)
            yield JournalRepository(db), since
    except (JournalDbError, sqlite3.Error, ValueError, DecimalException, OverflowError):
        raise JournalDbError(JOURNAL_WATCHLIST_UNAVAILABLE) from None


def watchlist_snapshot(repo: JournalRepository, since: str) -> DatabaseWatchlistSnapshot:
    """Read the identity and membership state under the caller's lock."""
    ledger = build_ledger([version.as_transaction() for version in repo.valid_bookings()])
    candidates = repo.watchlist_candidate_listings()
    instruments = []
    for item in repo.instruments():
        if listing := candidates.get(item.isin):
            symbol, venue, currency = listing
            # Only the identity planner sees these hints. Provider mappings stay unset on internal instruments.
            item = replace(item, yahoo_symbol=symbol, yahoo_venue=venue, currency=currency)
        instruments.append(item)
    return DatabaseWatchlistSnapshot(
        since, tuple(instruments), repo.watchlist_entries(), repo.watchlist_membership(), frozenset(ledger.holdings),
    )


def plan_watchlist_add(
    snapshot: DatabaseWatchlistSnapshot, candidate: WatchlistCandidate, now: datetime, *, allow_new: bool,
) -> tuple[MembershipPlan | None, MembershipWriteResult]:
    """Apply the shared Watchlist identity rules to the database's current rows."""
    if error := _validate_candidate_texts(candidate):
        return None, _result(MembershipWriteStatus.REFUSED, error)
    items = _build_watchlist_snapshot(
        _DatabaseSnapshot(snapshot.instruments, (), (), snapshot.entries, ()), {}, now,
    ).items
    resolution = resolve_watchlist_candidate(
        candidate, instruments=snapshot.instruments, watchlist_items=items, held_isins=snapshot.held,
    )
    action = resolution.action
    if action is ResolutionAction.ALREADY_PRESENT:
        return None, _result(MembershipWriteStatus.ALREADY_PRESENT, resolution.reason, resolution_action=action)
    if action is ResolutionAction.NEEDS_REVIEW:
        internal_id = resolution.matched_instrument_isin
        if (
            resolution.reason == "provisional_instrument_match" and internal_id is not None
            and internal_id.startswith("X-")
            and any(key == internal_id and not active for key, active, _ in snapshot.membership)
        ):
            action = ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT
            return MembershipPlan(internal_id, True), _result(
                MembershipWriteStatus.REFUSED, "ready", resolution_action=action,
            )
        return None, _result(MembershipWriteStatus.CONFLICT, resolution.reason, resolution_action=action)

    proposal = resolution.watchlist_proposal
    assert proposal is not None
    if action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT:
        plan = MembershipPlan(proposal.isin, resolution.verified_instrument_id is None)
    else:
        if resolution.instrument_proposal is not None and not allow_new:
            return None, _result(MembershipWriteStatus.REFUSED, "instrument_write_not_permitted", resolution_action=action)
        if proposal.instrument_type is None:
            return None, _result(MembershipWriteStatus.CONFLICT, "missing_instrument_type")
        instrument = InstrumentRecord(
            proposal.isin or "", proposal.name, proposal.instrument_type, 0,
            equity_form=candidate.equity_form, share_class=candidate.share_class, category=proposal.category,
        )
        if proposal.isin is None:
            assert proposal.symbol is not None and proposal.venue is not None and proposal.currency is not None
            plan = MembershipPlan("", True, instrument, (proposal.symbol, proposal.venue, proposal.currency))
        else:
            plan = MembershipPlan(proposal.isin, True, replace(
                instrument, yahoo_symbol=proposal.symbol, yahoo_venue=proposal.venue, currency=proposal.currency,
            ))
    return plan, _result(MembershipWriteStatus.REFUSED, "ready", resolution_action=action)


def apply_membership(repo: JournalRepository, plan: MembershipPlan, *, enabled: bool) -> str:
    """Write the instrument and membership atomically, retaining data on removal."""
    isin = plan.isin
    if plan.instrument is not None:
        if isin:
            repo.add_instrument(plan.instrument)
        else:
            isin = repo.add_instrument_without_isin(plan.instrument).isin
    repo.set_watchlist_membership(WatchlistEntry(isin, provisional=plan.provisional), enabled=enabled)
    if plan.listing is not None:
        repo.add_watchlist_candidate_listing(isin, plan.listing)
    return isin


def backup_watchlist(path: Path) -> bool:
    """Request a journal backup without leaking paths or rolling back a committed change."""
    from portfolio_dashboard.journal_db import backup

    try:
        backup.backup_after_write(path)
    except Exception as exc:
        reason = exc if isinstance(exc, backup.BackupError) else type(exc).__name__
        logger.warning("watchlist_backup_pending reason=%s", reason)
        return False
    return True


class DatabaseWatchlistMembershipWriter:
    """Authorize and apply already-confirmed report intents to the active journal."""

    def __init__(self, path: Path, config: WatchlistWriterConfig) -> None:
        """Bind to the configured path and read grant binding from server settings."""
        self._path = path
        self._config = config

    def inspect_membership(
        self, request: MembershipWriteRequest, *, grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Inspect the selected journal without writing during intent reconciliation."""
        return self._membership(request, grant, write=False)

    def ensure_membership(
        self, request: MembershipWriteRequest, *, grant: WatchlistWriteGrant | None = None,
    ) -> MembershipWriteResult:
        """Apply one confirmed report intent under the journal's write lock."""
        return self._membership(request, grant, write=True)

    def _membership(
        self, request: MembershipWriteRequest, grant: WatchlistWriteGrant | None, *, write: bool,
    ) -> MembershipWriteResult:
        """Validate the server-side owner grant before opening the journal."""
        if self._config.expected_owner_ref is None:
            return _result(MembershipWriteStatus.REFUSED, "missing_grant")
        if (
            not isinstance(request, MembershipWriteRequest)
            or not isinstance(request.candidate, WatchlistCandidate)
            or not isinstance(request.intent_id, str) or not _HEX32_RE.fullmatch(request.intent_id)
            or not isinstance(request.report_id, str) or not _HEX32_RE.fullmatch(request.report_id)
        ):
            return _result(MembershipWriteStatus.REFUSED, "invalid_request")
        if error := _validate_grant(grant, request, self._config):
            return _result(MembershipWriteStatus.REFUSED, error)
        assert grant is not None
        try:
            with watchlist_transaction(self._path, write=write) as (repo, since):
                plan, result = plan_watchlist_add(
                    watchlist_snapshot(repo, since), request.candidate, grant.granted_at,
                    allow_new=self._config.allow_new_instruments and grant.allow_new_instrument,
                )
                if plan is None or not write:
                    return result
                apply_membership(repo, plan, enabled=True)
        except JournalDbError:
            return _result(MembershipWriteStatus.REFUSED, "journal_db_unavailable", message=JOURNAL_WATCHLIST_UNAVAILABLE)
        backup_watchlist(self._path)
        return replace(result, status=MembershipWriteStatus.WRITTEN, reason="written", message="Watchlist gespeichert.")
