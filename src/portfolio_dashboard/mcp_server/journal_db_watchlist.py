"""Preview and confirm membership changes in the active SQLite journal."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.journal_db.database import JournalDbError
from portfolio_dashboard.journal_db_watchlist import (
    DatabaseWatchlistSnapshot,
    MembershipPlan,
    apply_membership,
    backup_watchlist,
    plan_watchlist_add,
    watchlist_snapshot,
    watchlist_transaction,
)
from portfolio_dashboard.watchlist_identity import WatchlistCandidate
from portfolio_dashboard.watchlist_writer import MembershipWriteStatus

from .booking_tools import _copy_result, _hash_token
from .watchlist_tools import (
    _INVALID_ACTION_MESSAGE,
    _TOKEN_RE,
    MAX_PREVIEWS,
    PREVIEW_TTL,
    WATCHLIST_CHANGED_MESSAGE,
    WATCHLIST_REVIEW_NOTE,
    WATCHLIST_TOKEN_EXPIRED_MESSAGE,
    WATCHLIST_TOKEN_INVALID_MESSAGE,
    WATCHLIST_TOKEN_UNKNOWN_MESSAGE,
    _parse_equity_form,
    _parse_instrument_type,
    _parse_optional_str,
)


@dataclass(slots=True, repr=False)
class _Preview:
    """One exact change bound to the short-lived confirmation token."""

    plan: MembershipPlan
    snapshot: DatabaseWatchlistSnapshot
    action: str
    expires_at: datetime
    result: dict[str, object] | None = None


class DatabaseWatchlistChangeService:
    """Manage private, short-lived previews using the same membership rules as report sync."""

    enabled = True

    def __init__(
        self, path: Path, *, allow_new: bool, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Bind to the journal selected by the authenticated MCP configuration."""
        self._path = path
        self._allow_new = allow_new
        self._clock = clock
        self._previews: dict[str, _Preview] = {}
        self._lock = Lock()

    def preview_watchlist_change(self, *, action: str, **fields: object) -> dict[str, object]:
        """Resolve the candidate or check the exact membership to be removed."""
        if type(action) is not str or (action := action.strip().casefold()) not in ("add", "remove"):
            raise ToolError(_INVALID_ACTION_MESSAGE)
        clean = {name: (_parse_optional_str(value, name) or "").strip() or None for name, value in fields.items()}
        instrument_type, type_error = _parse_instrument_type(clean.pop("instrument_type", None))
        equity_form, form_error = _parse_equity_form(clean.pop("equity_form", None))
        if action == "add" and (type_error or form_error):
            raise ToolError(type_error or form_error)
        candidate = WatchlistCandidate(**clean, instrument_type=instrument_type, equity_form=equity_form)
        now = self._clock()
        try:
            with watchlist_transaction(self._path) as (repo, since):
                snapshot = watchlist_snapshot(repo, since)
                if action == "add":
                    plan, result = plan_watchlist_add(snapshot, candidate, now, allow_new=self._allow_new)
                    status = "needs_review" if result.status is MembershipWriteStatus.CONFLICT else result.status.value
                    reason = result.reason
                else:
                    plan, status, reason = self._plan_remove(snapshot, candidate)
        except JournalDbError as exc:
            raise ToolError(str(exc)) from None

        payload = dict(
            available=True, enabled=True, stored=False, can_commit=plan is not None, action=action,
            status="ready" if plan else status, reason=reason, token=None, expires_at=None,
            note=WATCHLIST_REVIEW_NOTE if status == "needs_review" else "Keine Watchlist-Änderung erforderlich.",
        )
        if plan is not None:
            token = token_urlsafe(32)
            with self._lock:
                now = self._clock()
                self._previews = {key: item for key, item in self._previews.items() if now < item.expires_at}
                if len(self._previews) >= MAX_PREVIEWS:
                    del self._previews[next(iter(self._previews))]
                expiry = now + PREVIEW_TTL
                self._previews[_hash_token(token)] = _Preview(plan, snapshot, action, expiry)
            payload.update(
                isin=plan.isin or None, symbol=candidate.symbol, venue=candidate.venue,
                currency=candidate.currency, in_portfolio=plan.isin in snapshot.held,
                token=token, expires_at=expiry.isoformat(), provisional=plan.provisional,
                note="Die Vorschau speichert nichts. Zeige sie vollständig an und rufe "
                     "commit_watchlist_change erst nach einem ausdrücklichen Ja auf.",
            )
            if plan.instrument is not None:
                item = plan.instrument
                symbol, venue, currency = plan.listing or (item.yahoo_symbol, item.yahoo_venue, item.currency)
                payload["instrument"] = dict(
                    name=item.name, instrument_type=item.instrument_type.value, category=item.category,
                    equity_form=item.equity_form.value if item.equity_form else None, share_class=item.share_class,
                    symbol=symbol, venue=venue, currency=currency,
                )
        return payload

    @staticmethod
    def _plan_remove(
        snapshot: DatabaseWatchlistSnapshot, candidate: WatchlistCandidate,
    ) -> tuple[MembershipPlan | None, str, str]:
        """Identify one current member, allowing membership removal for a held instrument."""
        isin = (candidate.isin or "").upper()
        if not isin:
            return None, "needs_review", "missing_isin_for_removal"
        entry = next((item for item in snapshot.entries if item.isin == isin), None)
        if entry is None:
            return None, "not_found", "watchlist_isin_not_found"
        instrument = next(item for item in snapshot.instruments if item.isin == isin)
        if candidate.symbol and candidate.symbol.upper() != (instrument.yahoo_symbol or "").upper():
            return None, "needs_review", "watchlist_symbol_conflict"
        return MembershipPlan(isin, entry.provisional), "ready", "ready"

    def commit_watchlist_change(self, token: str) -> dict[str, object]:
        """Apply a confirmed plan exactly once while its token is live."""
        if type(token) is not str or not _TOKEN_RE.fullmatch(token):
            raise ToolError(WATCHLIST_TOKEN_INVALID_MESSAGE)
        with self._lock:
            preview = self._previews.get(_hash_token(token))
            if preview is None:
                raise ToolError(WATCHLIST_TOKEN_UNKNOWN_MESSAGE)
            if self._clock() >= preview.expires_at:
                raise ToolError(WATCHLIST_TOKEN_EXPIRED_MESSAGE)
            try:
                with watchlist_transaction(self._path, write=True) as (repo, since):
                    if preview.result is not None:
                        return _copy_result(preview.result)
                    if watchlist_snapshot(repo, since) != preview.snapshot:
                        raise ToolError(WATCHLIST_CHANGED_MESSAGE)
                    isin = apply_membership(repo, preview.plan, enabled=preview.action == "add")
            except JournalDbError as exc:
                raise ToolError(str(exc)) from None
            preview.result = dict(
                available=True, enabled=True, written=True, status="written", action=preview.action, isin=isin,
                backup={"status": "complete" if backup_watchlist(self._path) else "pending"},
                message="Watchlist-Mitgliedschaft in der Journaldatenbank gespeichert.",
            )
            return _copy_result(preview.result)
