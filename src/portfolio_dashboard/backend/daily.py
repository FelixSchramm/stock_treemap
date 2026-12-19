"""Refresh and persist the Depot and Watchlist daily state."""

import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import version
from uuid import uuid4
from zoneinfo import ZoneInfo

from portfolio_dashboard.config import AppConfig
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.instruments import VerifiedListing
from portfolio_dashboard.local_source import build_local_coordinator
from portfolio_dashboard.models import (
    InstrumentType,
    PositionActivity,
    SnapshotStatus,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.sheets_session import (
    SheetsCredentialError,
    build_readonly_session,
)
from portfolio_dashboard.watchlist_quotes import WatchlistBundle, WatchlistOrigin
from portfolio_dashboard.watchlist_refresh import build_local_watchlist_coordinator

from . import store
from .lock import backend_lock
from .settings import BackendSettings

_BERLIN = ZoneInfo("Europe/Berlin")
_WAIT_SECONDS = 600
_COMPANY_KEY_CONFLICT = "Mehrere Yahoo-Symbole ergeben denselben Unternehmensschlüssel."


class _DailyError(RuntimeError):
    """An operator-facing error containing no private data."""


def _load_bundles(
    config: AppConfig,
) -> tuple[DashboardBundle, WatchlistBundle | None, tuple[VerifiedListing, ...]]:
    """Refresh both configured sources using one authenticated read-only session."""
    with closing(build_readonly_session(config.source.credentials_file)) as session:
        coordinator = build_local_coordinator(config, session=session)
        depot = coordinator.load(refresh=True)
        if not depot.available or depot.using_cached_stand:
            raise _DailyError("Depot-Daten konnten nicht aktualisiert werden.")
        watchlist_coordinator = build_local_watchlist_coordinator(config, session=session)
        watchlist = watchlist_coordinator.load(refresh=True) if watchlist_coordinator else None
        if watchlist is not None and (not watchlist.available or watchlist.using_cached_stand):
            raise _DailyError("Watchlist-Daten konnten nicht aktualisiert werden.")
    return depot, watchlist, coordinator.listings


def _partial(depot: DashboardBundle, watchlist: WatchlistBundle | None) -> bool:
    """Recognize incomplete imports and failed provider refreshes from the bundles."""
    return (
        depot.snapshot.status is SnapshotStatus.PARTIAL
        or any(
            warning.code in {"quote_fetch_failed", "cached_provider_value"}
            for position in depot.snapshot.positions
            for warning in position.warnings + (
                position.valuation.warnings if position.valuation is not None else ()
            )
        )
        or any("history_unavailable" in reasons for reasons in depot.period_reasons.values())
        or (watchlist is not None and (
            watchlist.snapshot.status is SnapshotStatus.PARTIAL
            or any(
                entry.item.mapping is not None and entry.price_origin is not WatchlistOrigin.PROVIDER
                for entry in watchlist.entries
            )
        ))
    )


def _register_companies(
    db: sqlite3.Connection,
    depot: DashboardBundle,
    watchlist: WatchlistBundle | None,
    listings: tuple[VerifiedListing, ...],
) -> None:
    """Register verified equities once per Yahoo key and keep their source labels."""
    companies: dict[str, store.Company] = {}

    def add(
        symbol: str, isin: str | None, name: str, currency: str | None,
        exchange: str | None, source: str,
    ) -> None:
        """Merge sources while keeping the first source's listing metadata."""
        key = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
        company = companies.get(key)
        if company is None:
            companies[key] = store.Company(
                key, symbol, isin, name, InstrumentType.STOCK.value, currency, exchange, (source,)
            )
        elif symbol != company.yahoo_symbol:
            raise _DailyError(_COMPANY_KEY_CONFLICT)
        elif source not in company.sources:
            companies[key] = replace(company, sources=company.sources + (source,))

    by_listing = {
        (listing.instrument.instrument_id, listing.instrument.trading_venue): listing
        for listing in listings
    }
    for position in depot.snapshot.positions:
        instrument = position.instrument
        listing = by_listing.get((instrument.instrument_id, instrument.trading_venue))
        mapping = listing.instrument.provider_mapping if listing is not None else None
        if (
            position.activity is PositionActivity.ACTIVE
            and instrument.instrument_type is InstrumentType.STOCK
            and mapping is not None
            and mapping.provider == "yfinance"
        ):
            add(
                mapping.symbol, listing.isin, position.name, listing.instrument.quote_unit.currency,
                instrument.trading_venue, "depot",
            )

    if watchlist is not None:
        for entry in watchlist.entries:
            mapping = entry.item.mapping
            if (
                mapping is not None
                and mapping.instrument_type is InstrumentType.STOCK
                and entry.price_origin in {WatchlistOrigin.PROVIDER, WatchlistOrigin.CACHED_PROVIDER}
            ):
                add(
                    mapping.symbol, None, entry.item.name, mapping.currency, mapping.exchange, "watchlist",
                )

    for company in DEFAULT_COMPANIES:
        add(company.symbol, None, company.name, company.currency, company.exchange, "default")
    previous = dict(db.execute("SELECT key, yahoo_symbol FROM companies"))
    for company in companies.values():
        if company.key in previous and previous[company.key] != company.yahoo_symbol:
            raise _DailyError(_COMPANY_KEY_CONFLICT)
        store.upsert_company(db, company)
    db.executemany("DELETE FROM companies WHERE key = ?", ((key,) for key in previous.keys() - companies.keys()))


def run_daily(
    settings: BackendSettings, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> store.Run:
    """Log the run and atomically replace the current bundles and today's snapshots."""
    with backend_lock(settings.db_path, wait_seconds=_WAIT_SECONDS), closing(
        store.open_store(settings.db_path)
    ) as db:
        started = clock()
        day = started.astimezone(_BERLIN).date()
        run = store.Run(uuid4().hex, "daily", started, None, "running", version("portfolio-dashboard"))
        with db:
            store.upsert_run(db, run)

        failure = "Depot und Watchlist konnten nicht geladen werden."
        try:
            depot, watchlist, listings = _load_bundles(settings.app_config)
            partial = _partial(depot, watchlist)
            finished = clock()
            result = replace(
                run,
                finished_at=finished,
                status="partial" if partial else "ok",
                error="Sheet- oder Kursdaten sind unvollständig." if partial else None,
            )
            failure = "Der Tagesstand konnte nicht gespeichert werden."
            with db:
                for scope, bundle in (("depot", depot), ("watchlist", watchlist)):
                    if bundle is None:
                        db.execute("DELETE FROM results WHERE scope = ? AND key = '' AND name = 'bundle'", (scope,))
                    else:
                        store.upsert_result(db, store.Result(scope, "", "bundle", day, bundle))
                        store.upsert_snapshot(db, store.Snapshot(day, scope, bundle, finished))
                _register_companies(db, depot, watchlist, listings)
                store.upsert_run(db, result)
            return result
        except Exception as exc:
            if isinstance(exc, (_DailyError, SheetsCredentialError)):
                failure = str(exc)
            result = replace(run, finished_at=clock(), status="failed", error=failure)
            with db:
                store.upsert_run(db, result)
            return result
