"""Value-analysis facts MCP tools and single-worker fresh-load service (#520).

Stored shares load read-only from the master SQLite database (``mode=ro``) plus
snapshot metadata and never trigger provider calls. New shares use the existing
``backend.adhoc_facts.run_facts`` worker on one background thread with strict
deduplication, a daily cap of 20 requests and zero model/assessment execution.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard import edgar
from portfolio_dashboard.backend.adhoc import AdhocStore, normalize_ticker
from portfolio_dashboard.backend.adhoc_facts import run_facts
from portfolio_dashboard.backend.analysis_store import bundle_from_store
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import Company as ExplorationCompany
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.mcp_server.analysis_tools import (
    EXTERNAL_CONTENT_NOTE,
    NO_STORED_ANALYSIS_MESSAGE,
    _norm_upper,
    _search_universe,
)
from portfolio_dashboard.mcp_server.depot_tools import (
    AMBIGUOUS_NAME_REASON,
    _resolve_candidates,
)
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotError
from portfolio_dashboard.value_facts import build_value_facts

FRESH_LOAD_DAILY_LIMIT = 20
_BERLIN = ZoneInfo("Europe/Berlin")
_MCP_SESSION_HASH = hashlib.sha256(b"depot-mcp-fresh-load").hexdigest()
_UUID4_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)

_FRESH_LOAD_STATE_LABELS = {
    None: "wartet",
    "running": "läuft",
    "done": "fertig",
    "failed": "fehlgeschlagen",
    "rejected": "fehlgeschlagen",
}

SHARE_REQUIRED_MESSAGE = "Bitte Aktie (Name, Symbol, ISIN, Schlüssel) oder Frischlade-ID angeben."
MASTER_DB_NOT_CONFIGURED_MESSAGE = (
    "Hauptdatenbank ist nicht konfiguriert (DEPOT_DB_PATH). "
    "Für gespeicherte Rohdaten fehlt der Lesezugriff; eine Frischladung kann gestartet werden."
)
MASTER_DB_UNAVAILABLE_MESSAGE = (
    "Hauptdatenbank konnte nicht lesend geöffnet werden."
)
MASTER_BUNDLE_MISSING_MESSAGE = (
    "Für diese Aktie sind keine Rohdaten in der Hauptdatenbank gespeichert. "
    "Als nächster Schritt kann eine Frischladung gestartet werden."
)
FRESH_LOAD_NOT_CONFIGURED_MESSAGE = (
    "Frischladung ist nicht konfiguriert (DEPOT_INPUTS_DIR fehlt)."
)
FRESH_LOAD_NOT_FOUND_MESSAGE = "Frischladung nicht gefunden oder abgelaufen."
FRESH_LOAD_PENDING_MESSAGE = "Frischladung wartet auf den nächsten freien Abrufplatz."
FRESH_LOAD_RUNNING_MESSAGE = "Frischladung läuft derzeit."
FRESH_LOAD_MISSING_RESULT_MESSAGE = "Ergebnis der Frischladung fehlt oder ist unvollständig."
NON_EQUITY_REFUSED_MESSAGE = (
    "Nicht unterstützt: Die Wertanalyse gilt nur für Aktien, nicht für ETFs oder Derivate."
)
DAILY_LIMIT_REACHED_MESSAGE = (
    f"Das Tageslimit von {FRESH_LOAD_DAILY_LIMIT} Frischladungen ist erreicht. "
    "Bitte morgen erneut versuchen."
)
_NON_EQUITY_KINDS = frozenset({"etf", "derivative"})


def read_master_bundle(
    db_path: Path | None,
    company_key: str,
) -> tuple[dict[str, object] | None, str | None]:
    """Read one stored company's exploration bundle strictly read-only from the master DB.

    Never creates directories or database files, never runs migrations and never
    leaks filesystem paths or SQLite exception messages.

    :param db_path: Path to ``master.sqlite`` or ``None`` when unconfigured.
    :param company_key: Registered company key in the master DB.
    :return: ``(bundle, None)`` when available, otherwise ``(None, german_reason)``.
    """
    if db_path is None:
        return None, MASTER_DB_NOT_CONFIGURED_MESSAGE
    try:
        resolved = db_path.expanduser().resolve()
        if not resolved.is_file():
            return None, MASTER_DB_UNAVAILABLE_MESSAGE
        with closing(sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.autocommit = False
            try:
                bundle = bundle_from_store(db, company_key)
            finally:
                db.rollback()
    except KeyError:
        return None, MASTER_BUNDLE_MISSING_MESSAGE
    except (OSError, sqlite3.Error, ValueError):
        return None, MASTER_DB_UNAVAILABLE_MESSAGE
    return bundle, None


def _non_equity_reason_for_symbol(
    coordinator: SnapshotCoordinator,
    *,
    symbol: str | None = None,
    isin: str | None = None,
    company_key: str | None = None,
) -> str | None:
    """Return a German refusal message when the snapshot marks a security as non-equity."""
    norm_sym = _norm_upper(symbol)
    norm_isin = _norm_upper(isin)
    norm_key = _norm_upper(company_key)

    try:
        companies = coordinator.companies
    except SnapshotError:
        companies = ()
    if norm_key is not None:
        for company in companies:
            if company.key.upper() == norm_key and (company.kind or "").strip().lower() in _NON_EQUITY_KINDS:
                return NON_EQUITY_REFUSED_MESSAGE
    if norm_sym is not None:
        for company in companies:
            if _norm_upper(company.yahoo_symbol) == norm_sym and (company.kind or "").strip().lower() in _NON_EQUITY_KINDS:
                return NON_EQUITY_REFUSED_MESSAGE

    try:
        depot = coordinator.load()
    except SnapshotError:
        depot = None
    if depot is not None and depot.available:
        for group in depot.valuation.groups:
            for member in group.members:
                pos = member.position
                inst = pos.instrument
                if inst.instrument_type is InstrumentType.STOCK:
                    continue
                pos_isin = _norm_upper(inst.instrument_id)
                pos_ticker = _norm_upper(inst.display_ticker)
                pos_sym = _norm_upper(inst.provider_mapping.symbol) if inst.provider_mapping else None
                if (
                    (norm_isin and pos_isin == norm_isin)
                    or (norm_sym and (pos_sym == norm_sym or pos_ticker == norm_sym))
                ):
                    return NON_EQUITY_REFUSED_MESSAGE
    return None


def _german_status(raw_status: dict[str, object] | None) -> str:
    """Map an ``AdhocStore`` status record to the German MCP state label."""
    code = raw_status.get("status") if raw_status is not None else None
    return _FRESH_LOAD_STATE_LABELS.get(code if isinstance(code, str) else None, "fehlgeschlagen")


class FreshLoadService:
    """Queue and execute MCP fresh-load jobs on a single background worker thread.

    Only ``facts`` jobs are ever created or executed; the model assessment worker
    and its budget are never touched.
    """

    def __init__(
        self,
        store: AdhocStore | None,
        *,
        sec_user_agent: str | None = None,
        ticker_factory: Callable | None = None,
        sec_client: edgar.EdgarClient | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_daily: int = FRESH_LOAD_DAILY_LIMIT,
    ) -> None:
        """Configure the fresh-load queue.

        :param store: Local ``AdhocStore`` (``None`` disables fresh loads cleanly).
        :param sec_user_agent: Optional ``SEC_USER_AGENT`` passed to ``run_facts``.
        :param ticker_factory: Optional provider factory override for offline tests.
        :param sec_client: Optional SEC client override for offline tests.
        :param sleep: Pause callable between provider requests.
        :param clock: Reference clock for Berlin daily-limit accounting.
        :param max_daily: Maximum number of fresh loads per Berlin calendar day.
        """
        self._store = store
        self._sec_user_agent = sec_user_agent
        self._ticker_factory = ticker_factory
        self._sec_client = sec_client
        self._sleep = sleep
        self._clock = clock
        self._max_daily = max_daily
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        # Track current Berlin-day job IDs in memory so 25-hour DST fallback days cannot exceed max_daily.
        self._daily_day: date | None = None
        self._daily_ids: set[str] = set()

    def _daily_used_locked(self) -> int:
        """Count ``facts`` jobs filed on the current Berlin calendar day."""
        assert self._store is not None
        today = self._clock().astimezone(_BERLIN).date()
        if self._daily_day != today:
            self._daily_day = today
            self._daily_ids = set()
        store_ids = {
            job.id
            for job in self._store.jobs()
            if job.kind == "facts" and job.requested_at.astimezone(_BERLIN).date() == today
        }
        return len(self._daily_ids | store_ids)

    def _has_pending_facts_locked(self) -> bool:
        """Return True when at least one open ``facts`` job remains in the store."""
        assert self._store is not None
        return any(job.kind == "facts" for job in self._store.pending())

    def _ensure_worker_locked(self) -> None:
        """Start the single background worker thread if none is currently alive."""
        if self._worker is not None and self._worker.is_alive():
            return
        worker = threading.Thread(
            target=self._run_worker,
            name="mcp-fresh-load-worker",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _run_worker(self) -> None:
        """Drain open ``facts`` jobs sequentially via ``adhoc_facts.run_facts``."""
        assert self._store is not None
        while True:
            done = run_facts(
                self._store,
                sec_user_agent=self._sec_user_agent,
                ticker_factory=self._ticker_factory,
                sec_client=self._sec_client,
                sleep=self._sleep,
                include_value_facts=True,
            )
            with self._lock:
                # Stop when no jobs were processed (e.g. external lock held) to avoid busy-spinning.
                if done == 0 or not self._has_pending_facts_locked():
                    self._worker = None
                    return

    def wait_for_idle(self, timeout: float = 5.0) -> bool:
        """Wait for the active background worker thread to finish (primarily for tests).

        :param timeout: Maximum seconds to wait.
        :return: ``True`` if no worker thread is running when returning.
        """
        with self._lock:
            worker = self._worker
        if worker is None:
            return True
        worker.join(timeout=timeout)
        return not worker.is_alive()

    def start(
        self,
        symbol: str,
        *,
        rejected_reason: str | None = None,
    ) -> dict[str, object]:
        """Enqueue a fresh load for ``symbol`` or return the existing open job ID.

        :param symbol: Ticker symbol to fetch.
        :param rejected_reason: Optional German refusal when already known to be non-equity.
        :return: JSON-ready dict containing ``accepted``, ``load_id``, ``symbol``, ``status`` and quota info.
        :raises ToolError: With a German message when ``symbol`` is syntactically invalid.
        """
        if not isinstance(symbol, str):
            raise ToolError("Ungültiges Börsenkürzel.")
        try:
            ticker = normalize_ticker(symbol)
        except ValueError as exc:
            raise ToolError(str(exc)) from None

        if rejected_reason is not None:
            return {
                "accepted": False,
                "load_id": None,
                "symbol": ticker,
                "status": "fehlgeschlagen",
                "reused": False,
                "code": "adhoc_not_equity",
                "reason": rejected_reason,
                "daily_used": None,
                "daily_limit": self._max_daily,
            }

        if self._store is None:
            return {
                "accepted": False,
                "load_id": None,
                "symbol": ticker,
                "status": "fehlgeschlagen",
                "reused": False,
                "code": "fresh_load_not_configured",
                "reason": FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
                "daily_used": None,
                "daily_limit": self._max_daily,
            }

        with self._lock:
            self._store.cleanup()
            daily_used = self._daily_used_locked()
            for pending in self._store.pending():
                if pending.kind == "facts" and pending.ticker == ticker:
                    status = _german_status(self._store.status(pending.id))
                    self._ensure_worker_locked()
                    return {
                        "accepted": True,
                        "load_id": pending.id,
                        "symbol": ticker,
                        "status": status,
                        "reused": True,
                        "daily_used": daily_used,
                        "daily_limit": self._max_daily,
                    }
            if daily_used >= self._max_daily:
                return {
                    "accepted": False,
                    "load_id": None,
                    "symbol": ticker,
                    "status": "fehlgeschlagen",
                    "reused": False,
                    "code": "daily_limit_reached",
                    "reason": DAILY_LIMIT_REACHED_MESSAGE,
                    "daily_used": daily_used,
                    "daily_limit": self._max_daily,
                }
            job = self._store.add("facts", ticker, _MCP_SESSION_HASH)
            self._daily_ids.add(job.id)
            self._ensure_worker_locked()
            return {
                "accepted": True,
                "load_id": job.id,
                "symbol": ticker,
                "status": "wartet",
                "reused": False,
                "daily_used": daily_used + 1,
                "daily_limit": self._max_daily,
            }

    def raw_result(self, load_id: str) -> tuple[dict[str, object] | None, dict[str, object] | None]:
        """Return ``(error_or_status_payload, raw_result_dict)`` for a fresh-load UUID4.

        :param load_id: Canonical UUID4 returned by :meth:`start`.
        :return: ``(None, result_dict)`` when finished, otherwise ``(status_payload, None)``.
        """
        if self._store is None:
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": None,
                    "status": "fehlgeschlagen",
                    "code": "fresh_load_not_configured",
                    "reason": FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
                },
                None,
            )
        job = self._store.job(load_id)
        if job is None or job.kind != "facts":
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": None,
                    "status": "fehlgeschlagen",
                    "code": "load_not_found",
                    "reason": FRESH_LOAD_NOT_FOUND_MESSAGE,
                },
                None,
            )
        raw_status = self._store.status(load_id)
        status = _german_status(raw_status)
        if status == "wartet":
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": job.ticker,
                    "status": status,
                    "reason": FRESH_LOAD_PENDING_MESSAGE,
                },
                None,
            )
        if status == "läuft":
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": job.ticker,
                    "status": status,
                    "reason": FRESH_LOAD_RUNNING_MESSAGE,
                },
                None,
            )
        if status == "fehlgeschlagen":
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": job.ticker,
                    "status": status,
                    "code": raw_status.get("code") if raw_status else None,
                    "reason": (raw_status.get("reason") if raw_status else None)
                    or "Die Frischladung ist fehlgeschlagen.",
                },
                None,
            )
        result = self._store.result(load_id)
        if not isinstance(result, dict):
            return (
                {
                    "available": False,
                    "load_id": load_id,
                    "symbol": job.ticker,
                    "status": "fehlgeschlagen",
                    "code": "result_incomplete",
                    "reason": FRESH_LOAD_MISSING_RESULT_MESSAGE,
                },
                None,
            )
        return None, result

    def status_and_facts(self, load_id: str) -> dict[str, object]:
        """Return the German status and, once done, the unified value-analysis facts.

        :param load_id: Canonical UUID4 returned by :meth:`start`.
        :return: JSON-ready status dict or full value-facts payload when ``fertig``.
        """
        error, result = self.raw_result(load_id)
        if error is not None or result is None:
            return error or {
                "available": False,
                "load_id": load_id,
                "symbol": None,
                "status": "fehlgeschlagen",
                "code": "result_incomplete",
                "reason": FRESH_LOAD_MISSING_RESULT_MESSAGE,
            }
        facts = result.get("value_facts")
        if not isinstance(facts, dict):
            job = self._store.job(load_id) if self._store is not None else None
            return {
                "available": False,
                "load_id": load_id,
                "symbol": job.ticker if job is not None else None,
                "status": "fehlgeschlagen",
                "code": "result_incomplete",
                "reason": FRESH_LOAD_MISSING_RESULT_MESSAGE,
            }
        return {
            "available": True,
            "load_id": load_id,
            "status": "fertig",
            "external_content_note": EXTERNAL_CONTENT_NOTE,
            **facts,
        }


def start_fresh_load_tool(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    fresh_loads: FreshLoadService | None,
    symbol: str,
) -> dict[str, object]:
    """Validate non-equity refusals from the snapshot and enqueue one fresh load.

    :param coordinator: Active snapshot coordinator.
    :param lock: Lock protecting coordinator state.
    :param fresh_loads: Configured ``FreshLoadService`` or ``None``.
    :param symbol: Ticker symbol to load.
    :return: JSON-ready enqueue or refusal response.
    """
    if not isinstance(symbol, str):
        raise ToolError("Ungültiges Börsenkürzel.")
    try:
        ticker = normalize_ticker(symbol)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    with lock:
        try:
            rejected = (
                _non_equity_reason_for_symbol(coordinator, symbol=ticker)
                if coordinator.status(pin=True).available
                else None
            )
        except SnapshotError:
            rejected = None
    if fresh_loads is None:
        if rejected is not None:
            return {
                "accepted": False,
                "load_id": None,
                "symbol": ticker,
                "status": "fehlgeschlagen",
                "reused": False,
                "code": "adhoc_not_equity",
                "reason": rejected,
                "daily_used": None,
                "daily_limit": FRESH_LOAD_DAILY_LIMIT,
            }
        return {
            "accepted": False,
            "load_id": None,
            "symbol": ticker,
            "status": "fehlgeschlagen",
            "reused": False,
            "code": "fresh_load_not_configured",
            "reason": FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
            "daily_used": None,
            "daily_limit": FRESH_LOAD_DAILY_LIMIT,
        }
    return fresh_loads.start(ticker, rejected_reason=rejected)


def _demo_analysis_for_company(
    name: str,
    symbol: str,
    exchange: str,
    currency: str,
    company_key: str,
    equity_form: str | None,
) -> dict[str, object]:
    """Build an offline synthetic bundle for ``--demo`` mode without network access."""
    form = EquityForm.SHARE if equity_form == "share" else (EquityForm.ADR if equity_form == "adr" else None)
    return demo_bundle(
        ExplorationCompany(
            name=name,
            symbol=symbol,
            exchange=exchange,
            currency=currency,
            origins=("demo",),
            row_key=company_key,
            scale=Decimal(1),
            equity_form=form,
        )
    )


def _resolve_stored_share(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    cleaned: str,
) -> tuple[dict[str, object] | None, object | None, dict[str, object] | None]:
    """Resolve ``cleaned`` against Depot, Watchlist and registered companies.

    :param coordinator: Active snapshot coordinator.
    :param lock: Lock protecting coordinator state.
    :param cleaned: Non-empty stripped share selector.
    :return: ``(target_dict, company_or_none, error_payload_or_none)``.
    """
    with lock:
        banner = coordinator.status(pin=True)
        if not banner.available:
            return None, None, {"available": False, "status": None, "reason": banner.message}
        universe = _search_universe(coordinator)
        companies_by_key = {company.key.upper(): company for company in coordinator.companies}
        target_upper = cleaned.upper()

        target = next(
            (item for item in universe if _norm_upper(item["company_key"]) == target_upper),
            None,
        )
        if target is None:
            isin_matches = [item for item in universe if _norm_upper(item["isin"]) == target_upper]
            target = next(
                (item for item in isin_matches if item["company_key"] is not None),
                isin_matches[0] if isin_matches else None,
            )
        if target is None:
            sym_matches = [
                item
                for item in universe
                if _norm_upper(item["symbol"]) == target_upper
                or _norm_upper(item["ticker"]) == target_upper
            ]
            target = next(
                (item for item in sym_matches if item["company_key"] is not None),
                sym_matches[0] if sym_matches else None,
            )
        if target is None:
            catalog = [
                {
                    "isin": item["isin"],
                    "name": item["name"],
                    "ticker": item["symbol"] or item["ticker"],
                }
                for item in universe
            ]
            matches = _resolve_candidates(cleaned, catalog)
            if len(matches) > 1:
                return (
                    None,
                    None,
                    {
                        "available": False,
                        "status": None,
                        "ambiguous": True,
                        "candidates": matches,
                        "reason": AMBIGUOUS_NAME_REASON,
                    },
                )
            if len(matches) == 1:
                match = matches[0]
                name_matches = [
                    item
                    for item in universe
                    if item["isin"] == match["isin"]
                    and item["name"] == match["name"]
                    and (item["symbol"] or item["ticker"]) == match["ticker"]
                ]
                target = next(
                    (item for item in name_matches if item["company_key"] is not None),
                    name_matches[0] if name_matches else None,
                )

        if target is None:
            return (
                None,
                None,
                {
                    "available": False,
                    "status": None,
                    "next_step": "fresh_load",
                    "reason": NO_STORED_ANALYSIS_MESSAGE,
                },
            )

        company_key = target["company_key"]
        company = companies_by_key.get(company_key.upper()) if isinstance(company_key, str) else None
    return target, company, None


def read_value_facts(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    share: str,
    *,
    db_path: Path | None = None,
    fresh_loads: FreshLoadService | None = None,
    demo: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """Return value-analysis facts for a stored share or a fresh-load UUID4.

    :param coordinator: Active snapshot coordinator.
    :param lock: Lock protecting coordinator state.
    :param share: Stored share selector (key, ISIN, symbol or name) or fresh-load UUID4.
    :param db_path: Path to the master SQLite database (opened strictly read-only).
    :param fresh_loads: Optional ``FreshLoadService`` for UUID4 lookups.
    :param demo: When ``True``, use synthetic offline fixtures instead of ``master.sqlite``.
    :param clock: Reference timestamp provider.
    :return: JSON-ready value-facts response with uniform shape for stored and fresh shares.
    :raises ToolError: When ``share`` is blank or not text.
    """
    if not isinstance(share, str) or not share.strip():
        raise ToolError(SHARE_REQUIRED_MESSAGE)
    cleaned = share.strip()
    if _UUID4_RE.fullmatch(cleaned.lower()):
        if fresh_loads is None:
            return {
                "available": False,
                "load_id": cleaned.lower(),
                "symbol": None,
                "status": "fehlgeschlagen",
                "code": "fresh_load_not_configured",
                "reason": FRESH_LOAD_NOT_CONFIGURED_MESSAGE,
            }
        return fresh_loads.status_and_facts(cleaned.lower())

    target, company, error = _resolve_stored_share(coordinator, lock, cleaned)
    if error is not None or target is None:
        return error or {
            "available": False,
            "status": None,
            "next_step": "fresh_load",
            "reason": NO_STORED_ANALYSIS_MESSAGE,
        }

    with lock:
        refused = _non_equity_reason_for_symbol(
            coordinator,
            symbol=target["symbol"] or target["ticker"],
            isin=target["isin"],
            company_key=target["company_key"],
        )
    if refused is not None:
        return {
            "available": False,
            "status": "fehlgeschlagen",
            "code": "adhoc_not_equity",
            "reason": refused,
        }

    company_key = target["company_key"]
    if not isinstance(company_key, str):
        return {
            "available": False,
            "status": None,
            "next_step": "fresh_load",
            "reason": NO_STORED_ANALYSIS_MESSAGE,
        }

    if demo:
        analysis = _demo_analysis_for_company(
            name=company.name if company else (target["name"] or company_key),
            symbol=(company.yahoo_symbol if company and company.yahoo_symbol else target["symbol"]) or company_key,
            exchange=(company.exchange if company and company.exchange else target["venue"]) or "NMS",
            currency=(company.currency if company and company.currency else target["currency"]) or "USD",
            company_key=company_key,
            equity_form=company.equity_form if company else "share",
        )
        bundle_error = None
    else:
        analysis, bundle_error = read_master_bundle(db_path, company_key)

    if analysis is None:
        return {
            "available": False,
            "status": None,
            "next_step": "fresh_load",
            "reason": bundle_error or MASTER_BUNDLE_MISSING_MESSAGE,
        }

    facts = build_value_facts(
        analysis,
        as_of=clock(),
        source_kind="stored",
        isin=target["isin"],
        company_facts=analysis.get("edgar_fundamentals"),  # type: ignore[arg-type]
    )
    return {
        "available": True,
        "load_id": None,
        "status": "fertig",
        "external_content_note": EXTERNAL_CONTENT_NOTE,
        **facts,
    }


__all__ = [
    "FRESH_LOAD_DAILY_LIMIT",
    "FreshLoadService",
    "read_master_bundle",
    "read_value_facts",
    "start_fresh_load_tool",
]
