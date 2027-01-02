"""Bounded single-writer delivery and reconciliation for watchlist intents (#545).

Connects the durable ``watchlist_intents`` outbox in ``analysis_reports.sqlite3``
to :class:`~portfolio_dashboard.watchlist_writer.WatchlistMembershipWriter` under
its own lock (``watchlist_sync.lock``), strictly separated from the model lock
(``adhoc/llm.lock``), archival capture lock (``adhoc/archive.lock``) and ordinary
read/refresh locks (``<DEPOT_DB_PATH>.lock``).

Key invariants:
- Fresh Sheet reads happen before every write or reconciliation decision.
- Guaranteed pre-write transient failures retry with bounded backoff
  (1, 5 and 30 minutes, then pause). Permission errors, conflicts, unsupported
  layouts and ambiguous post-dispatch outcomes pause immediately.
- Already dispatched work is reconciled read-only first; only an exact
  ``ALREADY_PRESENT`` (mark done) or compatible ``ADD_WATCHLIST_EXISTING_INSTRUMENT``
  (append missing Watchlist row without overwriting ``Instrumente``) converges
  automatically. Unproven outcomes pause for owner review.
- Status summaries and log entries stay content-free (opaque IDs, fixed codes,
  timestamps and counts only — no payloads, names, symbols, ISINs or secrets).
- Authoritative complete Sheet refreshes observe stable membership identities and
  queue at most one pending owner question per verified disappearance linked to
  active reports. Reappearance invalidates a stale pending question.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from portfolio_dashboard.analysis_report_store import (
    MAX_KEY_LENGTH,
    MembershipOrigin,
    MembershipState,
    RemovalQuestionStatus,
    ReportStoreError,
    SqliteAnalysisReportStore,
    WatchlistIntent,
    WatchlistIntentStatus,
    WatchlistRecoveryAction,
    WatchlistSyncPhase,
    WatchlistSyncState,
)
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.settings import validate_journal_source
from portfolio_dashboard.config import ConfigurationError, SourceKind, _text
from portfolio_dashboard.journal_db_watchlist import DatabaseWatchlistMembershipWriter
from portfolio_dashboard.models import SnapshotStatus
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_tables import _isin
from portfolio_dashboard.watchlist_identity import ResolutionAction, WatchlistCandidate
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_sheet import WatchlistRowStatus, WatchlistSnapshot
from portfolio_dashboard.watchlist_writer import (
    MembershipWriteRequest,
    MembershipWriteResult,
    MembershipWriteStatus,
    SheetsWatchlistMembershipWriter,
    SqliteTupleAssociationStore,
    WatchlistMembershipWriter,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    build_writer_session,
    load_watchlist_writer_config,
)

SYNC_LOCK_NAME = "watchlist_sync"
RETRY_BACKOFF_SECONDS: tuple[int, int, int] = (60, 300, 1800)
DEFAULT_DRAIN_LIMIT = 20
DEFAULT_LEASE_SECONDS = 300
DEFAULT_STATUS_LIMIT = 50

_LOG = logging.getLogger(__name__)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_SPREADSHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]+")
_TRANSIENT_PREWRITE_REASONS = frozenset({
    "sheet_timeout",
    "sheet_transport_error",
    "sheet_rate_limited",
    "sheet_unavailable",
    # The journal transaction rolls back as a whole, so this outcome never hides a stored entry.
    "journal_db_unavailable",
})
_CREDENTIAL_PAUSE_REASONS = frozenset({
    "sheet_authentication_failed",
    "sheet_permission_denied",
    "writer_disabled",
    "missing_grant",
    "invalid_grant",
    "owner_mismatch",
    "wrong_workbook",
    "grant_mismatch",
    "instrument_write_not_permitted",
})
_LAYOUT_PAUSE_REASONS = frozenset({
    "changed_headers",
    "incompatible_layout",
    "unexpected_tab",
    "layout_missing_isin_column",
    "layout_missing_mapping_columns",
    "formula_layout_requires_isin",
    "watchlist_range_full",
    "instrument_range_full",
    "invalid_range",
    "sheet_range_unavailable",
})
_UNRELIABLE_REFRESH_WARNINGS = frozenset({
    "cached_holdings_snapshot",
    "watchlist_row_limit",
})
_SAFE_ERROR_CODE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")


@dataclass(frozen=True, slots=True)
class SyncItemStatus:
    """Content-free status view of one watchlist membership intent."""

    intent_id: str
    report_id: str
    status: str
    phase: str
    attempts: int
    total_attempts: int
    last_attempt_at: str | None
    next_attempt_at: str | None
    last_outcome: str | None
    last_error_code: str | None
    recovery_action: str
    dispatched: bool

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe dictionary containing no private report fields."""
        return {
            "intent_id": self.intent_id,
            "report_id": self.report_id,
            "status": self.status,
            "phase": self.phase,
            "attempts": self.attempts,
            "total_attempts": self.total_attempts,
            "last_attempt_at": self.last_attempt_at,
            "next_attempt_at": self.next_attempt_at,
            "last_outcome": self.last_outcome,
            "last_error_code": self.last_error_code,
            "recovery_action": self.recovery_action,
            "dispatched": self.dispatched,
        }


@dataclass(frozen=True, slots=True)
class SyncDrainResult:
    """Compact content-free summary of one bounded drain invocation."""

    status: str
    processed: int = 0
    completed: int = 0
    retried: int = 0
    paused: int = 0
    skipped: int = 0
    error_code: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe summary dictionary."""
        return {
            "status": self.status,
            "processed": self.processed,
            "completed": self.completed,
            "retried": self.retried,
            "paused": self.paused,
            "skipped": self.skipped,
            "error_code": self.error_code,
        }


@dataclass(frozen=True, slots=True)
class SyncStatusSummary:
    """Aggregate content-free queue health and recovery overview."""

    counts: dict[str, int]
    items: tuple[SyncItemStatus, ...]
    pending_removal_questions: int
    confirmed_memberships: int

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-safe dictionary safe for CLI or operator views."""
        return {
            "counts": dict(self.counts),
            "items": [item.to_dict() for item in self.items],
            "pending_removal_questions": self.pending_removal_questions,
            "confirmed_memberships": self.confirmed_memberships,
        }


@dataclass(frozen=True, slots=True)
class MembershipObservationResult:
    """Summary of observing one Watchlist refresh snapshot."""

    observed: bool
    reason: str
    present_count: int = 0
    confirmed_removed_count: int = 0
    skipped_conflicts: int = 0
    questions_created: int = 0
    questions_invalidated: int = 0


def _clean_token(value: object) -> str | None:
    """Normalize a non-blank string to stripped uppercase, or return ``None``."""
    if not isinstance(value, str):
        return None
    stripped = value.strip().upper()
    return stripped or None


def _safe_error_code(raw: str | None, fallback: str) -> str:
    """Ensure only fixed short ASCII error codes enter storage or logs."""
    if isinstance(raw, str) and _SAFE_ERROR_CODE_RE.fullmatch(raw):
        return raw
    return fallback


def stable_identity_key(
    isin: str | None,
    symbol: str | None,
    venue: str | None,
    currency: str | None,
) -> tuple[str, str, str | None, str | None, str | None, str | None] | None:
    """Build a canonical stable identity tuple from ISIN or exact listing tuple.

    Never derives keys from names, tickers or row numbers.

    :param isin: Optional ISIN string.
    :param symbol: Optional Yahoo symbol.
    :param venue: Optional Yahoo exchangeName.
    :param currency: Optional ISO-4217 trading currency.
    :return: ``(identity_kind, identity_key, isin, symbol, venue, currency)`` or ``None``.
    """
    norm_sym = _clean_token(symbol)
    norm_ven = _clean_token(venue)
    norm_cur = _clean_token(currency)
    parsed_isin = _isin(isin) if isinstance(isin, str) else None
    if parsed_isin is not None:
        complete_tuple = all(part is not None for part in (norm_sym, norm_ven, norm_cur))
        return (
            "isin",
            f"isin:{parsed_isin}",
            parsed_isin,
            norm_sym if complete_tuple else None,
            norm_ven if complete_tuple else None,
            norm_cur if complete_tuple else None,
        )
    if isinstance(isin, str) and isin.strip():
        return None
    if norm_sym and norm_ven and norm_cur and len(norm_cur) == 3:
        return ("tuple", f"tuple:{norm_sym}:{norm_ven}:{norm_cur}", None, norm_sym, norm_ven, norm_cur)
    return None


def identity_digest(identity_key: str) -> str:
    """Return a SHA-256 hex digest for storing identity references content-free."""
    return hashlib.sha256(identity_key.encode("utf-8")).hexdigest()


def _recovery_action_for(result: MembershipWriteResult) -> WatchlistRecoveryAction:
    """Map a non-retryable writer result to a concise recovery action."""
    if result.status is MembershipWriteStatus.UNKNOWN:
        return WatchlistRecoveryAction.RECONCILE
    if result.reason in _CREDENTIAL_PAUSE_REASONS:
        return WatchlistRecoveryAction.FIX_CREDENTIALS
    if result.reason in _LAYOUT_PAUSE_REASONS:
        return WatchlistRecoveryAction.FIX_LAYOUT
    if result.reason == "uncertain_previous_write":
        return WatchlistRecoveryAction.RECONCILE
    return WatchlistRecoveryAction.MANUAL_REVIEW


def _is_guaranteed_prewrite_transient(result: MembershipWriteResult) -> bool:
    """True only when a transient failure occurred provably before any write."""
    return (
        result.status is MembershipWriteStatus.REFUSED
        and not result.written_ranges
        and result.reason in _TRANSIENT_PREWRITE_REASONS
    )


def _default_phase_for(intent: WatchlistIntent) -> str:
    """Infer a display phase for legacy v1 intents lacking a sync-state row."""
    if intent.status is WatchlistIntentStatus.DONE:
        return WatchlistSyncPhase.DONE.value
    if intent.status is WatchlistIntentStatus.CANCELLED:
        return WatchlistSyncPhase.CANCELLED.value
    if intent.status is WatchlistIntentStatus.FAILED:
        return WatchlistSyncPhase.PAUSED.value
    return WatchlistSyncPhase.QUEUED.value


def _default_recovery_for(intent: WatchlistIntent, state: WatchlistSyncState | None) -> str:
    """Infer a concise recovery action when no explicit state row exists."""
    if state is not None:
        return state.recovery_action.value
    if intent.status is WatchlistIntentStatus.RETRYABLE:
        return WatchlistRecoveryAction.WAIT_RETRY.value
    if intent.status is WatchlistIntentStatus.FAILED:
        return WatchlistRecoveryAction.EXPLICIT_RETRY.value
    return WatchlistRecoveryAction.NONE.value


def _next_backoff(retry_step: int) -> tuple[int | None, int, bool]:
    """Return ``(delay_seconds_or_None, next_retry_step, pause_now)``."""
    if retry_step < len(RETRY_BACKOFF_SECONDS):
        return RETRY_BACKOFF_SECONDS[retry_step], retry_step + 1, False
    return None, retry_step, True


def _utc_now() -> datetime:
    """Return the current aware UTC timestamp."""
    return datetime.now(UTC)


def _inspect_or_none(
    writer: WatchlistMembershipWriter,
    request: MembershipWriteRequest,
    grant: WatchlistWriteGrant,
) -> MembershipWriteResult | None:
    """Call ``inspect_membership`` when supported by ``writer``."""
    inspector = getattr(writer, "inspect_membership", None)
    if callable(inspector):
        return inspector(request, grant=grant)
    return None


def _record_transient_retry(
    report_store: SqliteAnalysisReportStore,
    intent: WatchlistIntent,
    sync_state: WatchlistSyncState | None,
    *,
    digest: str,
    error_code: str,
    increment_attempt: bool,
    clear_dispatched: bool,
    keep_dispatched_phase: bool,
) -> bool:
    """Schedule the next bounded backoff step or pause after exhausting 1/5/30 min.

    :return: ``True`` when paused, ``False`` when scheduled for retry.
    """
    current_step = 0 if sync_state is None else sync_state.retry_step
    delay, next_step, pause = _next_backoff(current_step)
    if pause or delay is None:
        recovery = (
            WatchlistRecoveryAction.RECONCILE
            if keep_dispatched_phase and not clear_dispatched
            else WatchlistRecoveryAction.EXPLICIT_RETRY
        )
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token or "",
            phase=WatchlistSyncPhase.PAUSED,
            retry_step=current_step,
            outcome="refused",
            error_code=error_code,
            recovery_action=recovery,
            identity_digest=digest,
            permanent=True,
            increment_attempt=increment_attempt,
            clear_dispatched=clear_dispatched,
        )
        return True
    phase = (
        WatchlistSyncPhase.DISPATCHED
        if keep_dispatched_phase and not clear_dispatched
        else WatchlistSyncPhase.QUEUED
    )
    report_store.record_intent_sync_outcome(
        intent.intent_id,
        claim_token=intent.claim_token or "",
        phase=phase,
        retry_step=next_step,
        outcome="transient_retry",
        error_code=error_code,
        recovery_action=WatchlistRecoveryAction.WAIT_RETRY,
        identity_digest=digest,
        retry_after_seconds=delay,
        permanent=False,
        increment_attempt=increment_attempt,
        clear_dispatched=clear_dispatched,
    )
    return False


def _handle_write_result(
    report_store: SqliteAnalysisReportStore,
    intent: WatchlistIntent,
    sync_state: WatchlistSyncState | None,
    *,
    result: MembershipWriteResult,
    ident: tuple[str, str, str | None, str | None, str | None, str | None],
    digest: str,
    already_dispatched: bool,
    increment_attempt: bool,
) -> str:
    """Persist the outcome of one writer attempt and return ``completed|retried|paused``."""
    kind, key, isin, symbol, venue, currency = ident
    error_code = _safe_error_code(result.reason, "sync_failed")
    if result.status is MembershipWriteStatus.WRITTEN:
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token or "",
            phase=WatchlistSyncPhase.DONE,
            retry_step=0 if sync_state is None else sync_state.retry_step,
            outcome="written",
            error_code=None,
            recovery_action=WatchlistRecoveryAction.NONE,
            identity_digest=digest,
            increment_attempt=increment_attempt,
            confirmed_membership=(kind, key, isin, symbol, venue, currency, MembershipOrigin.APP_CREATED),
        )
        return "completed"
    if result.status is MembershipWriteStatus.ALREADY_PRESENT:
        origin = MembershipOrigin.APP_CREATED if already_dispatched else MembershipOrigin.OBSERVED
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token or "",
            phase=WatchlistSyncPhase.DONE,
            retry_step=0 if sync_state is None else sync_state.retry_step,
            outcome="already_present",
            error_code=None,
            recovery_action=WatchlistRecoveryAction.NONE,
            identity_digest=digest,
            increment_attempt=increment_attempt,
            confirmed_membership=(kind, key, isin, symbol, venue, currency, origin),
        )
        return "completed"
    if _is_guaranteed_prewrite_transient(result):
        paused = _record_transient_retry(
            report_store,
            intent,
            sync_state,
            digest=digest,
            error_code=error_code,
            increment_attempt=increment_attempt,
            clear_dispatched=not already_dispatched,
            keep_dispatched_phase=already_dispatched,
        )
        return "paused" if paused else "retried"

    outcome = (
        "conflict"
        if result.status is MembershipWriteStatus.CONFLICT
        else "unknown"
        if result.status is MembershipWriteStatus.UNKNOWN
        else "refused"
    )
    clear_dispatched = (
        not already_dispatched
        and not result.written_ranges
        and result.status in (MembershipWriteStatus.REFUSED, MembershipWriteStatus.CONFLICT)
    )
    report_store.record_intent_sync_outcome(
        intent.intent_id,
        claim_token=intent.claim_token or "",
        phase=WatchlistSyncPhase.PAUSED,
        retry_step=0 if sync_state is None else sync_state.retry_step,
        outcome=outcome,
        error_code=error_code,
        recovery_action=_recovery_action_for(result),
        identity_digest=digest,
        permanent=True,
        increment_attempt=increment_attempt,
        clear_dispatched=clear_dispatched,
    )
    return "paused"


def _process_one_intent(
    report_store: SqliteAnalysisReportStore,
    writer: WatchlistMembershipWriter,
    intent: WatchlistIntent,
    *,
    spreadsheet_id: str,
    owner_ref: str,
    allow_new_instruments: bool,
    now: datetime,
) -> str:
    """Process one claimed intent under the single-writer lock.

    :return: ``"completed"``, ``"retried"``, ``"paused"`` or ``"skipped"``.
    """
    if intent.claim_token is None:
        return "skipped"
    stored = report_store.get_report(intent.report_id)
    if stored is None:
        return "skipped"

    candidate = WatchlistCandidate.from_report_listing(stored.ingested.report.listing)
    ident = stable_identity_key(
        candidate.isin, candidate.symbol, candidate.venue, candidate.currency
    )
    if ident is None:
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token,
            phase=WatchlistSyncPhase.PAUSED,
            retry_step=0,
            outcome="refused",
            error_code="incomplete_listing_tuple",
            recovery_action=WatchlistRecoveryAction.MANUAL_REVIEW,
            permanent=True,
            increment_attempt=True,
        )
        return "paused"

    kind, key, isin, symbol, venue, currency = ident
    digest = identity_digest(key)
    sync_state = report_store.get_watchlist_sync_state(intent.intent_id)
    already_dispatched = sync_state is not None and sync_state.dispatched_at is not None
    request = MembershipWriteRequest(
        intent_id=intent.intent_id,
        report_id=intent.report_id,
        candidate=candidate,
    )
    grant = WatchlistWriteGrant(
        owner_ref=owner_ref,
        spreadsheet_id=spreadsheet_id,
        intent_id=intent.intent_id,
        report_id=intent.report_id,
        granted_at=now,
        allow_new_instrument=allow_new_instruments,
    )

    if already_dispatched:
        inspected = _inspect_or_none(writer, request, grant)
        if inspected is None:
            report_store.record_intent_sync_outcome(
                intent.intent_id,
                claim_token=intent.claim_token,
                phase=WatchlistSyncPhase.PAUSED,
                retry_step=0 if sync_state is None else sync_state.retry_step,
                outcome="unknown",
                error_code="reconcile_unsupported",
                recovery_action=WatchlistRecoveryAction.RECONCILE,
                identity_digest=digest,
                permanent=True,
                increment_attempt=False,
            )
            return "paused"
        if inspected.status is MembershipWriteStatus.ALREADY_PRESENT:
            report_store.record_intent_sync_outcome(
                intent.intent_id,
                claim_token=intent.claim_token,
                phase=WatchlistSyncPhase.DONE,
                retry_step=0 if sync_state is None else sync_state.retry_step,
                outcome="already_present",
                error_code=None,
                recovery_action=WatchlistRecoveryAction.NONE,
                identity_digest=digest,
                increment_attempt=True,
                confirmed_membership=(kind, key, isin, symbol, venue, currency, MembershipOrigin.APP_CREATED),
            )
            return "completed"
        if _is_guaranteed_prewrite_transient(inspected):
            paused = _record_transient_retry(
                report_store,
                intent,
                sync_state,
                digest=digest,
                error_code=_safe_error_code(inspected.reason, "sheet_unavailable"),
                increment_attempt=True,
                clear_dispatched=False,
                keep_dispatched_phase=True,
            )
            return "paused" if paused else "retried"
        # Converge safely when a prior crash created the Instrumente row before Watchlist.
        if inspected.resolution_action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT:
            result = writer.ensure_membership(request, grant=grant)
            return _handle_write_result(
                report_store,
                intent,
                sync_state,
                result=result,
                ident=ident,
                digest=digest,
                already_dispatched=True,
                increment_attempt=True,
            )
        if inspected.status is MembershipWriteStatus.CONFLICT or inspected.status is MembershipWriteStatus.UNKNOWN:
            return _handle_write_result(
                report_store,
                intent,
                sync_state,
                result=inspected,
                ident=ident,
                digest=digest,
                already_dispatched=True,
                increment_attempt=True,
            )
        if inspected.reason in _CREDENTIAL_PAUSE_REASONS | _LAYOUT_PAUSE_REASONS:
            return _handle_write_result(
                report_store,
                intent,
                sync_state,
                result=inspected,
                ident=ident,
                digest=digest,
                already_dispatched=True,
                increment_attempt=True,
            )
        # Fresh Sheet does not prove the dispatched write succeeded; never blindly append.
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token,
            phase=WatchlistSyncPhase.PAUSED,
            retry_step=0 if sync_state is None else sync_state.retry_step,
            outcome="unknown",
            error_code="uncertain_previous_write",
            recovery_action=WatchlistRecoveryAction.RECONCILE,
            identity_digest=digest,
            permanent=True,
            increment_attempt=True,
        )
        return "paused"

    if report_store.has_unresolved_dispatched_sibling(intent.intent_id, digest):
        report_store.record_intent_sync_outcome(
            intent.intent_id,
            claim_token=intent.claim_token,
            phase=WatchlistSyncPhase.PAUSED,
            retry_step=0 if sync_state is None else sync_state.retry_step,
            outcome="conflict",
            error_code="sibling_write_uncertain",
            recovery_action=WatchlistRecoveryAction.RECONCILE,
            identity_digest=digest,
            permanent=True,
            increment_attempt=True,
        )
        return "paused"

    # Pre-check read-only first when supported so ALREADY_PRESENT, outages,
    # conflicts and unsupported layouts never mark an intent as dispatched.
    inspected = _inspect_or_none(writer, request, grant)
    if inspected is not None:
        if inspected.status is MembershipWriteStatus.ALREADY_PRESENT:
            report_store.record_intent_sync_outcome(
                intent.intent_id,
                claim_token=intent.claim_token,
                phase=WatchlistSyncPhase.DONE,
                retry_step=0 if sync_state is None else sync_state.retry_step,
                outcome="already_present",
                error_code=None,
                recovery_action=WatchlistRecoveryAction.NONE,
                identity_digest=digest,
                increment_attempt=True,
                confirmed_membership=(kind, key, isin, symbol, venue, currency, MembershipOrigin.OBSERVED),
            )
            return "completed"
        if _is_guaranteed_prewrite_transient(inspected):
            paused = _record_transient_retry(
                report_store,
                intent,
                sync_state,
                digest=digest,
                error_code=_safe_error_code(inspected.reason, "sheet_unavailable"),
                increment_attempt=True,
                clear_dispatched=False,
                keep_dispatched_phase=False,
            )
            return "paused" if paused else "retried"
        if (
            inspected.resolution_action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST
            and not allow_new_instruments
        ):
            report_store.record_intent_sync_outcome(
                intent.intent_id,
                claim_token=intent.claim_token,
                phase=WatchlistSyncPhase.PAUSED,
                retry_step=0 if sync_state is None else sync_state.retry_step,
                outcome="refused",
                error_code="instrument_write_not_permitted",
                recovery_action=WatchlistRecoveryAction.FIX_CREDENTIALS,
                identity_digest=digest,
                permanent=True,
                increment_attempt=True,
            )
            return "paused"
        if inspected.resolution_action not in (
            ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT,
            ResolutionAction.ADD_WATCHLIST_CANDIDATE,
            ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST,
        ):
            return _handle_write_result(
                report_store,
                intent,
                sync_state,
                result=inspected,
                ident=ident,
                digest=digest,
                already_dispatched=False,
                increment_attempt=True,
            )

    try:
        # Commit durable dispatched marker before any possible Sheet POST.
        # Fails with transition if cancelled or report deleted in the meantime.
        sync_state = report_store.mark_intent_dispatched(
            intent.intent_id,
            claim_token=intent.claim_token,
            identity_digest=digest,
        )
    except ReportStoreError:
        return "skipped"

    result = writer.ensure_membership(request, grant=grant)
    return _handle_write_result(
        report_store,
        intent,
        sync_state,
        result=result,
        ident=ident,
        digest=digest,
        already_dispatched=False,
        increment_attempt=False,
    )


def drain_watchlist_intents(
    report_store: SqliteAnalysisReportStore,
    writer: WatchlistMembershipWriter,
    *,
    lock_dir: str | Path,
    spreadsheet_id: str | None,
    owner_ref: str | None,
    allow_new_instruments: bool = False,
    limit: int = DEFAULT_DRAIN_LIMIT,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    clock: Callable[[], datetime] = _utc_now,
) -> SyncDrainResult:
    """Drain up to ``limit`` due watchlist intents under a dedicated non-blocking lock.

    Separate from ``adhoc/llm.lock``, ``adhoc/archive.lock`` and ``<DEPOT_DB_PATH>.lock``.

    :param report_store: Private SQLite report store.
    :param writer: Watchlist membership writer adapter.
    :param lock_dir: Private directory holding ``watchlist_sync.lock``.
    :param spreadsheet_id: Configured fixed workbook ID.
    :param owner_ref: Server-derived SHA-256 owner binding.
    :param allow_new_instruments: Whether new ``Instrumente`` rows may be created.
    :param limit: Maximum intents to process in this pass (``>= 1``).
    :param lease_seconds: Lease window before a crashed worker's claim can be reclaimed.
    :param clock: Injectable UTC clock.
    :return: Content-free :class:`SyncDrainResult`.
    """
    if type(limit) is not int or limit < 1:
        return SyncDrainResult(status="error", error_code="invalid_limit")
    if (
        not isinstance(spreadsheet_id, str)
        or not _SPREADSHEET_ID_RE.fullmatch(spreadsheet_id)
        or not isinstance(owner_ref, str)
        or not _SHA256_RE.fullmatch(owner_ref)
    ):
        return SyncDrainResult(status="disabled", error_code="missing_grant")

    lock_dir_path = Path(lock_dir)
    if not lock_dir_path.exists():
        return SyncDrainResult(status="ok")
    lock_target = lock_dir_path / SYNC_LOCK_NAME
    if lock_target.with_name(lock_target.name + ".lock").is_symlink():
        return SyncDrainResult(status="error", error_code="lock_error")
    try:
        with backend_lock(lock_target, wait_seconds=0):
            processed = completed = retried = paused = skipped = 0
            for _ in range(limit):
                now = clock()
                if not isinstance(now, datetime) or now.utcoffset() != timedelta(0):
                    return SyncDrainResult(
                        status="error",
                        processed=processed,
                        completed=completed,
                        retried=retried,
                        paused=paused,
                        skipped=skipped,
                        error_code="invalid_clock",
                    )
                intent = report_store.claim_intent(lease_seconds=lease_seconds)
                if intent is None:
                    break
                processed += 1
                try:
                    outcome = _process_one_intent(
                        report_store,
                        writer,
                        intent,
                        spreadsheet_id=spreadsheet_id,
                        owner_ref=owner_ref,
                        allow_new_instruments=allow_new_instruments,
                        now=now.astimezone(UTC),
                    )
                except ReportStoreError as exc:
                    if exc.code == "transition":
                        # Concurrently cancelled or report deleted after dispatch.
                        outcome = "skipped"
                    else:
                        _LOG.warning(
                            "Watchlist-Sync Speicherfehler · intent=%s · code=%s",
                            intent.intent_id,
                            _safe_error_code(exc.code, "store_error"),
                        )
                        return SyncDrainResult(
                            status="error",
                            processed=processed,
                            completed=completed,
                            retried=retried,
                            paused=paused,
                            skipped=skipped,
                            error_code=_safe_error_code(exc.code, "store_error"),
                        )
                if outcome == "completed":
                    completed += 1
                elif outcome == "retried":
                    retried += 1
                elif outcome == "paused":
                    paused += 1
                else:
                    skipped += 1
            _LOG.info(
                "Watchlist-Sync Lauf · processed=%d · completed=%d · retried=%d · paused=%d · skipped=%d",
                processed,
                completed,
                retried,
                paused,
                skipped,
            )
            return SyncDrainResult(
                status="ok",
                processed=processed,
                completed=completed,
                retried=retried,
                paused=paused,
                skipped=skipped,
            )
    except TimeoutError:
        return SyncDrainResult(status="busy", error_code="lock_busy")
    except OSError:
        return SyncDrainResult(status="error", error_code="lock_error")
    except ReportStoreError as exc:
        return SyncDrainResult(
            status="error",
            error_code=_safe_error_code(exc.code, "store_error"),
        )


def cancel_watchlist_intent(
    report_store: SqliteAnalysisReportStore,
    intent_id: str,
) -> WatchlistIntent:
    """Cancel an undispatched intent; raises ``ReportStoreError('dispatched')`` if sent.

    :param report_store: Private SQLite report store.
    :param intent_id: Opaque 32-char lowercase hex intent ID.
    :return: Updated cancelled :class:`WatchlistIntent`.
    """
    return report_store.cancel_intent(intent_id)


def retry_watchlist_intent(
    report_store: SqliteAnalysisReportStore,
    intent_id: str,
) -> WatchlistIntent:
    """Explicitly re-queue a paused or retryable intent without restarting AI.

    :param report_store: Private SQLite report store.
    :param intent_id: Opaque 32-char lowercase hex intent ID.
    :return: Updated queued :class:`WatchlistIntent`.
    """
    return report_store.request_intent_retry(intent_id)


def get_watchlist_sync_status(
    report_store: SqliteAnalysisReportStore,
    *,
    limit: int = DEFAULT_STATUS_LIMIT,
) -> SyncStatusSummary:
    """Return a concise, content-free overview of intents, recovery actions and questions.

    :param report_store: Private SQLite report store.
    :param limit: Maximum item rows returned (counts always cover all intents).
    :return: :class:`SyncStatusSummary` containing zero payloads, symbols or credentials.
    """
    if type(limit) is not int or limit < 1:
        raise ReportStoreError("invalid_input")
    intents = report_store.list_intents()
    states = {row.intent_id: row for row in report_store.list_watchlist_sync_states()}
    counts: dict[str, int] = dict(Counter(item.status.value for item in intents))
    ordered = sorted(
        intents,
        key=lambda item: (item.updated_at, item.intent_id),
        reverse=True,
    )
    items: list[SyncItemStatus] = []
    for intent in ordered[:limit]:
        state = states.get(intent.intent_id)
        items.append(
            SyncItemStatus(
                intent_id=intent.intent_id,
                report_id=intent.report_id,
                status=intent.status.value,
                phase=_default_phase_for(intent) if state is None else state.phase.value,
                attempts=intent.attempts,
                total_attempts=intent.attempts if state is None else state.total_attempts,
                last_attempt_at=(
                    None
                    if state is None or state.last_attempt_at is None
                    else state.last_attempt_at.isoformat()
                ),
                next_attempt_at=(
                    intent.next_attempt_at.isoformat()
                    if intent.status in (WatchlistIntentStatus.PENDING, WatchlistIntentStatus.RETRYABLE)
                    else None
                ),
                last_outcome=None if state is None else state.last_outcome,
                last_error_code=(
                    state.last_error_code
                    if state is not None and state.last_error_code is not None
                    else intent.last_error_code
                ),
                recovery_action=_default_recovery_for(intent, state),
                dispatched=state is not None and state.dispatched_at is not None,
            )
        )
    pending_questions = len(
        report_store.list_removal_questions(status=RemovalQuestionStatus.PENDING)
    )
    confirmed_count = sum(
        1
        for member in report_store.list_confirmed_memberships()
        if member.state is MembershipState.PRESENT
    )
    return SyncStatusSummary(
        counts=counts,
        items=tuple(items),
        pending_removal_questions=pending_questions,
        confirmed_memberships=confirmed_count,
    )


def observe_watchlist_membership(
    report_store: SqliteAnalysisReportStore,
    bundle_or_snapshot: WatchlistBundle | WatchlistSnapshot,
    *,
    authoritative: bool = True,
    using_cached_stand: bool = False,
    now: datetime | None = None,
) -> MembershipObservationResult:
    """Compare an authoritative, complete Watchlist refresh against confirmed memberships.

    Never treats a failed refresh, partial/clipped range, cached snapshot, row reorder,
    broken ``FALLBACK`` row or identity conflict as removal. Creates at most one
    pending owner question per confirmed disappearance linked to active reports,
    and invalidates a stale pending question on reappearance.

    :param report_store: Private SQLite report store.
    :param bundle_or_snapshot: Fresh :class:`WatchlistBundle` or :class:`WatchlistSnapshot`.
    :param authoritative: Must be ``True`` for an authoritative Sheet read.
    :param using_cached_stand: Explicit stale-cache flag when passing a bare snapshot.
    :param now: Optional aware UTC timestamp; defaults to ``snapshot.attempted_at``.
    :return: Content-free :class:`MembershipObservationResult`.
    """
    if not authoritative:
        return MembershipObservationResult(False, "non_authoritative")
    if isinstance(bundle_or_snapshot, WatchlistBundle):
        if not bundle_or_snapshot.available:
            return MembershipObservationResult(False, "refresh_failed")
        if bundle_or_snapshot.using_cached_stand or using_cached_stand:
            return MembershipObservationResult(False, "cached_snapshot")
        snapshot = bundle_or_snapshot.snapshot
    elif isinstance(bundle_or_snapshot, WatchlistSnapshot):
        if using_cached_stand:
            return MembershipObservationResult(False, "cached_snapshot")
        snapshot = bundle_or_snapshot
    else:
        return MembershipObservationResult(False, "invalid_snapshot")

    if snapshot.status is SnapshotStatus.FAILED:
        return MembershipObservationResult(False, "refresh_failed")
    if snapshot.status is not SnapshotStatus.COMPLETE:
        return MembershipObservationResult(False, "partial_snapshot")
    warning_codes = {w.code for w in snapshot.warnings}
    if warning_codes & _UNRELIABLE_REFRESH_WARNINGS:
        return MembershipObservationResult(False, "unreliable_snapshot")

    observed_at = snapshot.attempted_at if now is None else now
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() != timedelta(0):
        return MembershipObservationResult(False, "invalid_clock")
    observed_at = observed_at.astimezone(UTC)

    has_ambiguous_rows = any(
        item.status is WatchlistRowStatus.FALLBACK
        or any(w.code == "invalid_isin" for w in item.warnings)
        for item in snapshot.items
    )
    isin_counts: Counter[str] = Counter()
    symbol_counts: Counter[str] = Counter()
    for item in snapshot.items:
        parsed_isin = _isin(item.isin) if isinstance(item.isin, str) else None
        if parsed_isin is not None:
            isin_counts[parsed_isin] += 1
        if item.mapping is not None:
            sym = _clean_token(item.mapping.symbol)
            if sym is not None:
                symbol_counts[sym] += 1

    present_map: dict[str, tuple[str, str, str | None, str | None, str | None, str | None]] = {}
    skipped_conflicts = 0
    block_removals = has_ambiguous_rows
    for item in snapshot.items:
        if item.status is WatchlistRowStatus.FALLBACK:
            skipped_conflicts += 1
            continue
        parsed_isin = _isin(item.isin) if isinstance(item.isin, str) else None
        if parsed_isin is not None:
            if isin_counts[parsed_isin] != 1:
                skipped_conflicts += 1
                continue
            sym = ven = cur = None
            if item.mapping is not None:
                sym = _clean_token(item.mapping.symbol)
                ven = _clean_token(item.mapping.exchange)
                cur = _clean_token(item.mapping.currency)
                if sym is not None and symbol_counts[sym] != 1:
                    skipped_conflicts += 1
                    continue
            key = f"isin:{parsed_isin}"
            present_map[key] = (key, "isin", parsed_isin, sym, ven, cur)
            continue
        if item.status is WatchlistRowStatus.MAPPED and item.mapping is not None:
            sym = _clean_token(item.mapping.symbol)
            ven = _clean_token(item.mapping.exchange)
            cur = _clean_token(item.mapping.currency)
            if sym is None or ven is None or cur is None or symbol_counts[sym] != 1:
                skipped_conflicts += 1
                continue
            if has_ambiguous_rows:
                skipped_conflicts += 1
                continue
            key = f"tuple:{sym}:{ven}:{cur}"
            if len(key) > MAX_KEY_LENGTH:
                block_removals = True
                skipped_conflicts += 1
                continue
            present_map[key] = (key, "tuple", None, sym, ven, cur)

    prior_memberships = report_store.list_confirmed_memberships()
    absent_keys: list[str] = []
    for prior in prior_memberships:
        if prior.state is not MembershipState.PRESENT:
            continue
        if prior.identity_key in present_map:
            continue
        if block_removals:
            skipped_conflicts += 1
            continue
        if prior.identity_kind == "isin" and prior.isin is not None and isin_counts[prior.isin] > 0:
            skipped_conflicts += 1
            continue
        if prior.symbol is not None and symbol_counts[prior.symbol] > 0:
            skipped_conflicts += 1
            continue
        absent_keys.append(prior.identity_key)

    removed_count, questions_created, questions_invalidated = report_store.apply_membership_observation(
        present=tuple(present_map.values()),
        absent_keys=tuple(absent_keys),
        observed_at=observed_at,
    )
    return MembershipObservationResult(
        observed=True,
        reason="ok",
        present_count=len(present_map),
        confirmed_removed_count=removed_count,
        skipped_conflicts=skipped_conflicts,
        questions_created=questions_created,
        questions_invalidated=questions_invalidated,
    )


def load_watchlist_sync_runtime(
    environ: Mapping[str, str],
    *,
    forbidden_roots: Iterable[str | Path] = (),
) -> tuple[SqliteAnalysisReportStore, WatchlistMembershipWriter, WatchlistWriterConfig, Path] | None:
    """Build the opt-in watchlist sync runtime without requiring model or depot settings.

    :param environ: Process environment mapping.
    :param forbidden_roots: Additional directories SQLite storage must stay outside of.
    :return: ``(report_store, writer, writer_config, lock_dir)`` or ``None`` while disabled.
    :raises ConfigurationError: If active writer configuration is incomplete or conflicting.
    :raises ReportStoreError: If ``REPORTS_DIR`` is missing or invalid.
    """
    database_selected = validate_journal_source(environ) is SourceKind.JOURNAL_DB
    if database_selected:
        if any(_text(environ, key) != "1" for key in (
            "REPORTS_ENABLED", "REPORTS_WRITER_ENABLED", "WATCHLIST_WRITER_ENABLED", "JOURNAL_WRITES_ENABLED",
        )):
            return None
        issuer = _text(environ, "REPORTS_OIDC_ISSUER")
        subject = _text(environ, "REPORTS_OIDC_OWNER_SUBJECT")
        if bool(issuer) != bool(subject):
            raise ConfigurationError("Konfiguration ungültig: REPORTS_OIDC_OWNER_SUBJECT.")
        config = WatchlistWriterConfig(
            spreadsheet_id="journal_db",
            expected_owner_ref=compute_owner_ref(issuer, subject) if issuer and subject else None,
            allow_new_instruments=_text(environ, "WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS") == "1",
        )
    else:
        config = load_watchlist_writer_config(environ)
        if not config.enabled:
            return None
    raw_dir = environ.get("REPORTS_DIR", "").strip()
    if not raw_dir:
        raise ReportStoreError("path")
    reports_dir = Path(raw_dir)
    if not reports_dir.is_absolute():
        raise ReportStoreError("path")
    roots = list(forbidden_roots)
    raw_inputs = environ.get("DEPOT_INPUTS_DIR", "").strip()
    if raw_inputs:
        roots.append(Path(raw_inputs).expanduser().resolve())
    writer_creds = environ.get("WATCHLIST_WRITER_CREDENTIALS_FILE", "").strip()
    reader_creds = environ.get("PORTFOLIO_SHEETS_CREDENTIALS_FILE", "").strip() or None
    report_store = SqliteAnalysisReportStore(reports_dir, forbidden_roots=roots)
    db_file = _text(environ, "JOURNAL_DB_FILE")
    if database_selected:
        return report_store, DatabaseWatchlistMembershipWriter(Path(db_file), config), config, reports_dir
    associations = SqliteTupleAssociationStore(reports_dir, forbidden_roots=roots)
    has_grant_binding = (
        isinstance(config.spreadsheet_id, str)
        and _SPREADSHEET_ID_RE.fullmatch(config.spreadsheet_id) is not None
        and isinstance(config.expected_owner_ref, str)
        and _SHA256_RE.fullmatch(config.expected_owner_ref) is not None
    )
    session: Any = (
        build_writer_session(
            writer_creds,
            enabled=True,
            readonly_credentials_file=reader_creds,
        )
        if has_grant_binding
        else None
    )
    writer = SheetsWatchlistMembershipWriter(
        config, session, association_store=associations, journal_db_path=Path(db_file) if db_file else None,
    )
    return report_store, writer, config, reports_dir


def drain_from_environ(
    environ: Mapping[str, str],
    *,
    forbidden_roots: Iterable[str | Path] = (),
    limit: int = DEFAULT_DRAIN_LIMIT,
) -> SyncDrainResult:
    """Load runtime config from ``environ`` and run one bounded watchlist drain."""
    runtime = load_watchlist_sync_runtime(environ, forbidden_roots=forbidden_roots)
    if runtime is None:
        return SyncDrainResult(status="disabled", error_code="writer_disabled")
    report_store, writer, config, lock_dir = runtime
    try:
        return drain_watchlist_intents(
            report_store,
            writer,
            lock_dir=lock_dir,
            spreadsheet_id=config.spreadsheet_id,
            owner_ref=config.expected_owner_ref,
            allow_new_instruments=config.allow_new_instruments,
            limit=limit,
        )
    finally:
        close = getattr(getattr(writer, "_session", None), "close", None)
        if callable(close):
            close()


def default_forbidden_roots(environ: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Return normalized ``DEPOT_INPUTS_DIR`` root if configured."""
    env = os.environ if environ is None else environ
    raw = env.get("DEPOT_INPUTS_DIR", "").strip()
    return (Path(raw).expanduser().resolve(),) if raw else ()


__all__ = [
    "DEFAULT_DRAIN_LIMIT",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_STATUS_LIMIT",
    "RETRY_BACKOFF_SECONDS",
    "SYNC_LOCK_NAME",
    "MembershipObservationResult",
    "SyncDrainResult",
    "SyncItemStatus",
    "SyncStatusSummary",
    "cancel_watchlist_intent",
    "default_forbidden_roots",
    "drain_from_environ",
    "drain_watchlist_intents",
    "get_watchlist_sync_status",
    "identity_digest",
    "load_watchlist_sync_runtime",
    "observe_watchlist_membership",
    "retry_watchlist_intent",
    "stable_identity_key",
]
