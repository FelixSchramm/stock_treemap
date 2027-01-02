"""Refresh and persist the daily Depot, performance, risk, Watchlist, valuation,
analysis and market state."""

import logging
import os
import sqlite3
import warnings
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from portfolio_dashboard import local_source
from portfolio_dashboard.analysis_report_capture import load_report_store
from portfolio_dashboard.analysis_report_store import ReportStoreError
from portfolio_dashboard.config import AppConfig, SourceKind
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.instruments import VerifiedListing
from portfolio_dashboard.journal_db.compare import (
    is_compare_enabled,
    run_nightly_compare,
    sanitize_codes,
)
from portfolio_dashboard.journal_db.database import configured_journal_path
from portfolio_dashboard.journal_db.sheet_copy import (
    is_sheet_copy_enabled,
    run_sheet_copy,
)
from portfolio_dashboard.journal_source import (
    JournalSource,
    build_journal_source,
    journal_source_label,
)
from portfolio_dashboard.local_source import build_local_coordinator
from portfolio_dashboard.market_data import (
    FxObservation,
    MarketDataProvider,
    PriceHistory,
    PriceObservation,
    VerifiedFxPair,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    PositionActivity,
    SnapshotStatus,
)
from portfolio_dashboard.price_periods import SessionCalendar
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.sheets_adapter import JournalReadResult, LeverageReadResult
from portfolio_dashboard.sheets_session import (
    SheetsCredentialError,
    build_readonly_session,
)
from portfolio_dashboard.watchlist_quotes import (
    WatchlistBundle,
    WatchlistEntryStatus,
    WatchlistOrigin,
)
from portfolio_dashboard.watchlist_refresh import build_local_watchlist_coordinator
from portfolio_dashboard.watchlist_sync import (
    default_forbidden_roots,
    observe_watchlist_membership,
)

from . import alerts, store
from .analysis_data import refresh_analysis_data
from .analysis_results import refresh_analysis_results
from .analysis_store import company_key
from .depot_performance import PARTIAL_MESSAGE as PERFORMANCE_PARTIAL_MESSAGE
from .depot_performance import refresh_depot_performance
from .depot_risk import PARTIAL_MESSAGE as RISK_PARTIAL_MESSAGE
from .depot_risk import refresh_depot_risk
from .export import write_run_status
from .live_data import (
    DailyCloses,
    ListingKey,
    complete_history,
    load_daily_closes,
    save_daily_closes,
)
from .lock import backend_lock
from .markets import PARTIAL_MESSAGE as MARKETS_PARTIAL_MESSAGE
from .markets import refresh_markets
from .metrics import record_run
from .settings import BackendSettings
from .valuation import PARTIAL_MESSAGE, refresh_valuation
from .watchlist_risk import PARTIAL_MESSAGE as CORRELATION_PARTIAL_MESSAGE
from .watchlist_risk import held_identifiers, refresh_watchlist_correlations

_BERLIN = ZoneInfo("Europe/Berlin")
_LOG = logging.getLogger(__name__)
_WAIT_SECONDS = 600
_COMPANY_KEY_CONFLICT = "Mehrere Yahoo-Symbole ergeben denselben Unternehmensschlüssel."


class _DailyError(RuntimeError):
    """An operator-facing error containing no private data."""


def _observe_watchlist_safely(
    db_path: Path, watchlist: WatchlistBundle, now: datetime
) -> None:
    """Observe confirmed Watchlist memberships without blocking ordinary refreshes."""
    try:
        roots = (db_path.resolve().parent, *default_forbidden_roots(os.environ))
        report_store = load_report_store(os.environ, forbidden_roots=roots)
        if report_store is None:
            return
        observe_watchlist_membership(
            report_store,
            watchlist,
            authoritative=True,
            using_cached_stand=watchlist.using_cached_stand,
            now=now,
        )
    except (ReportStoreError, OSError, ValueError):
        _LOG.warning("Watchlist-Mitgliedschaft konnte nicht abgeglichen werden.")


class _StoredCloseProvider:
    """Delegate provider calls and fill completed session gaps in ``history()``."""

    def __init__(
        self,
        provider: MarketDataProvider,
        stored_closes: DailyCloses,
        calendars: Mapping[str, SessionCalendar],
        filled: dict[ListingKey, set[date]],
    ) -> None:
        """Initialize the wrapper around one coordinator's provider.

        :param provider: Underlying market data provider.
        :param stored_closes: Stored completed closes read before the refresh.
        :param calendars: Exchange session calendars keyed by trading venue.
        :param filled: Run-wide mapping collecting restored ``(listing, dates)``.
        """
        self._provider = provider
        self._stored_closes = stored_closes
        self._calendars = calendars
        self._filled = filled

    def latest_quote(self, instrument: Instrument) -> PriceObservation:
        """Forward quote fetches unchanged."""
        return self._provider.latest_quote(instrument)

    def fx(self, pair: VerifiedFxPair) -> FxObservation:
        """Forward FX fetches unchanged."""
        return self._provider.fx(pair)

    def history(
        self, instrument: Instrument, start: date, end: date, *, minimum_points: int = 2
    ) -> PriceHistory:
        """Fetch one history and fill completed gaps before it enters the cache."""
        raw = self._provider.history(instrument, start, end, minimum_points=minimum_points)
        completed = complete_history(
            instrument, raw, self._stored_closes, self._calendars.get(instrument.trading_venue)
        )
        if completed is not raw:
            added = {point.session_date for point in completed.points} - {
                point.session_date for point in raw.points
            }
            key = (instrument.trading_venue, instrument.provider_mapping.symbol, instrument.quote_unit)
            self._filled.setdefault(key, set()).update(added)
        return completed


def _depot_refresh_error(config: AppConfig, depot: DashboardBundle) -> str:
    """Return a safe operator-facing error message naming the selected source."""
    if config.source.kind is SourceKind.JOURNAL_DB:
        for warning in depot.snapshot.warnings:
            if warning.code == "journal_unavailable":
                return f"Depot-Daten konnten nicht aktualisiert werden: {warning.message}"
        return "Depot-Daten konnten nicht aus der Journaldatenbank aktualisiert werden."
    return "Depot-Daten konnten nicht aktualisiert werden."


def _load_bundles(
    config: AppConfig,
    stored_closes: DailyCloses | None = None,
    *,
    day: date | None = None,
    source: JournalSource | None = None,
) -> tuple[
    DashboardBundle, WatchlistBundle | None, tuple[VerifiedListing, ...],
    dict[Instrument, PriceHistory], JournalReadResult | None,
]:
    """Refresh the configured sources without creating a Google session for ``journal_db``.

    :param config: Application runtime configuration.
    :param stored_closes: Completed closes for history gaps and journal database valuation.
    :param day: Run date in Europe/Berlin used for exchange calendars.
    :param source: Pinned database source of this run; ``None`` reads the Sheet.
    :return: Depot bundle, optional Watchlist bundle, listings, histories and journal.
    """
    filled: dict[ListingKey, set[date]] = {}
    wrapper = None
    if stored_closes:
        calendars = local_source.venue_calendars(day or date.today())

        def wrapper(provider: MarketDataProvider) -> MarketDataProvider:
            """Wrap a coordinator provider so only ``history()`` adds stored closes."""
            return _StoredCloseProvider(provider, stored_closes, calendars, filled)

    session_ctx = (
        nullcontext()
        if config.source.kind is SourceKind.JOURNAL_DB
        else closing(build_readonly_session(config.source.credentials_file))
    )
    with session_ctx as session:
        coordinator = build_local_coordinator(
            config, session=session, provider_wrapper=wrapper, source=source, stored_closes=stored_closes,
        )
        depot = coordinator.load(refresh=True)
        if not depot.available or depot.using_cached_stand:
            raise _DailyError(_depot_refresh_error(config, depot))
        watchlist_coordinator = build_local_watchlist_coordinator(
            config, session=session, provider_wrapper=wrapper, source=source
        )
        watchlist = watchlist_coordinator.load(refresh=True) if watchlist_coordinator else None
        if watchlist is not None and (not watchlist.available or watchlist.using_cached_stand):
            raise _DailyError("Watchlist-Daten konnten nicht aktualisiert werden.")
    histories = coordinator.price_histories()
    if watchlist_coordinator is not None:
        histories.update(watchlist_coordinator.price_histories())
    if filled:
        _LOG.warning(
            "Gespeicherte Schlusskurse ergänzt · Titel=%d · Tage=%d",
            len(filled),
            sum(len(days) for days in filled.values()),
        )
    return depot, watchlist, coordinator.listings, histories, coordinator.journal


def _load_leverage(
    config: AppConfig, now: datetime, *, source: JournalSource | None = None,
) -> LeverageReadResult:
    """Read the optional leverage inputs from the pinned source of this run or the Sheet."""
    if source is not None:
        return source.read_leverage(now)
    with closing(build_readonly_session(config.source.credentials_file)) as session:
        sheet = build_journal_source(config.source, local_source.DEPOT_VENUES, session=session)
        return sheet.read_leverage(now)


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
    instruments: Sequence[InstrumentRecord] = (),
) -> None:
    """Register verified equities once per Yahoo key and keep their source labels."""
    companies: dict[str, store.Company] = {}
    checked_by_symbol: dict[str, list[InstrumentRecord]] = {}
    for record in instruments:
        if record.verified_on is not None and record.yahoo_symbol:
            checked_by_symbol.setdefault(record.yahoo_symbol, []).append(record)

    def checked_watchlist_record(
        symbol: str, venue: str, currency: str
    ) -> InstrumentRecord | None:
        """Return the unique checked matching record for a Watchlist listing."""
        matches = checked_by_symbol.get(symbol, ())
        if len(matches) != 1:
            return None
        record = matches[0]
        if record.yahoo_venue == venue and record.currency == currency:
            return record
        return None

    def add(
        symbol: str, isin: str | None, name: str, currency: str | None,
        exchange: str | None, source: str, scale: Decimal | None, equity_form: str | None = None,
    ) -> None:
        """Merge sources while keeping the first source's listing metadata."""
        key = company_key(symbol)
        company = companies.get(key)
        if company is None:
            companies[key] = store.Company(
                key, symbol, isin, name, InstrumentType.STOCK.value, currency, exchange,
                (source,), scale, equity_form,
            )
        elif symbol != company.yahoo_symbol:
            raise _DailyError(_COMPANY_KEY_CONFLICT)
        elif source not in company.sources:
            companies[key] = replace(
                company, sources=company.sources + (source,),
                equity_form=company.equity_form or equity_form,
            )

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
                instrument.trading_venue, "depot", listing.instrument.quote_unit.scale_to_currency,
                listing.equity_form.value,
            )

    previous = {company.key: company for company in store.list_companies(db)}
    if watchlist is not None:
        for entry in watchlist.entries:
            mapping = entry.item.mapping
            if mapping is None:
                continue
            record = checked_watchlist_record(mapping.symbol, mapping.exchange, mapping.currency)
            watchlist_type = mapping.instrument_type
            resolved_type = (
                record.instrument_type
                if watchlist_type is None and record is not None
                else watchlist_type
            )
            if resolved_type is not InstrumentType.STOCK:
                continue
            if (
                watchlist_type is not None
                and record is not None
                and watchlist_type is not record.instrument_type
            ):
                continue
            price_loaded = entry.price_origin in {
                WatchlistOrigin.PROVIDER, WatchlistOrigin.CACHED_PROVIDER
            }
            prior = previous.get(company_key(mapping.symbol))
            keep_existing = (
                entry.status is not WatchlistEntryStatus.METADATA_MISMATCH
                and prior is not None
                and prior.yahoo_symbol == mapping.symbol
                and "watchlist" in prior.sources
            )
            if price_loaded or keep_existing:
                add(
                    mapping.symbol, None, entry.item.name, mapping.currency, mapping.exchange,
                    "watchlist", Decimal(1),
                    record.equity_form.value
                    if record is not None and record.equity_form is not None
                    else None,
                )

    for company in DEFAULT_COMPANIES:
        add(company.symbol, None, company.name, company.currency, company.exchange,
            "default", company.scale, company.equity_form.value)
    for company in companies.values():
        if company.key in previous and previous[company.key].yahoo_symbol != company.yahoo_symbol:
            raise _DailyError(_COMPANY_KEY_CONFLICT)
        store.upsert_company(db, company)
    removed = [(key,) for key in previous.keys() - companies.keys()]
    db.executemany("DELETE FROM results WHERE scope = 'analysis' AND key = ?", removed)
    db.executemany("DELETE FROM companies WHERE key = ?", removed)


def run_daily(
    settings: BackendSettings, *, step: str | None = None, only: str | None = None,
    limit: int | None = None, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    publish: Callable[[sqlite3.Connection, Path, date], None] | None = None,
    ticker_factory=None, sleep=None,
) -> store.Run:
    """Run the selected daily steps in order under one lock and run record."""
    with backend_lock(settings.db_path, wait_seconds=_WAIT_SECONDS), closing(
        store.open_store(settings.db_path)
    ) as db:
        run = new_run("daily", clock())
        with db:
            store.upsert_run(db, run)
        if step is None:
            steps = (
                "depot-watchlist", "depot-performance", "depot-risk", "valuation",
                "analysis-data", "analysis-results", "markets",
            )
        elif step in ("depot-performance", "depot-risk"):
            # The journal is not stored, so the step needs the Sheet read of its own run.
            steps = ("depot-watchlist", step)
        else:
            steps = (step,)
        return run_steps(
            db, settings.db_path, run, steps, settings_loader=lambda: settings, clock=clock,
            only=only, limit=limit, publish=publish if step is None else None,
            ticker_factory=ticker_factory, sleep=sleep,
        )


def new_run(kind: str, started: datetime) -> store.Run:
    """Create the run record before refreshing any data."""
    return store.Run(uuid4().hex, kind, started, None, "running", version("portfolio-dashboard"))


def _hide_yfinance_deprecations() -> None:
    """Keep the deprecation warnings yfinance causes in its own code out of the journal.

    A run logged thousands of them and nobody here can act on them. yfinance adds a filter that
    shows them when it is imported, so this one must come later, and ``PYTHONWARNINGS`` has no
    effect. Other warnings, those of our own code and the test suite are not affected.
    """
    import yfinance  # noqa: F401

    warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"yfinance\.")


def _run_journal_compare(
    db: sqlite3.Connection, settings: BackendSettings, day: date, clock: Callable[[], datetime],
) -> None:
    """Run the opt-in nightly Sheet-vs-DB comparison without affecting the depot run."""
    if not is_compare_enabled():
        return
    source = settings.app_config.source
    journal_path = configured_journal_path()
    if source.kind is not SourceKind.GOOGLE_SHEETS or journal_path is None:
        return
    try:
        outcome = run_nightly_compare(
            journal_path, source, local_source.DEPOT_VENUES,
            day=day, clock=clock, session_factory=build_readonly_session,
        )
        if outcome.status == "skipped":
            _LOG.warning("Journalvergleich übersprungen code=%s", outcome.code)
        elif outcome.status == "abweichung":
            codes = sanitize_codes(outcome.codes)
            summary = ",".join(f"{code}={count}" for code, count in codes.items())
            _LOG.warning("Journalvergleich Abweichung anzahl=%d codes=%s", outcome.differences, summary)
            alerts.notify_journal_compare_diff(db, outcome.differences, codes, day)
    except Exception:
        # The run is already published and recorded; nothing here may turn it into a failure.
        _LOG.warning("Journalvergleich fehlgeschlagen code=compare_failed")


def _run_journal_sheet_copy(
    settings: BackendSettings, clock: Callable[[], datetime],
) -> None:
    """Update the opt-in read-only Sheet copy without affecting the depot run."""
    if not is_sheet_copy_enabled():
        return
    source = settings.app_config.source
    journal_path = configured_journal_path()
    if source.kind is not SourceKind.JOURNAL_DB or journal_path is None:
        return
    try:
        from portfolio_dashboard.watchlist_writer import build_writer_session

        outcome = run_sheet_copy(
            journal_path, os.environ, clock=clock, session_factory=build_writer_session,
        )
        if outcome.status != "updated":
            _LOG.warning(
                "Journal-Sheet-Kopie nicht aktualisiert status=%s code=%s",
                outcome.status, outcome.code,
            )
    except Exception:
        # The run is already published and recorded; nothing here may turn it into a failure.
        _LOG.warning("Journal-Sheet-Kopie fehlgeschlagen code=copy_failed")


def run_steps(
    db: sqlite3.Connection, db_path: Path, run: store.Run, steps: tuple[str, ...], *,
    settings_loader: Callable[[], BackendSettings], clock: Callable[[], datetime],
    only: str | None = None, limit: int | None = None,
    publish: Callable[[sqlite3.Connection, Path, date], None] | None = None,
    ticker_factory=None, sleep=None,
) -> store.Run:
    """Refresh selected phases and optionally publish under the caller's lock."""
    _hide_yfinance_deprecations()
    started = run.started_at
    day = started.astimezone(_BERLIN).date()
    failure = "Backend-Konfiguration konnte nicht geladen werden."
    try:
        settings = settings_loader()
        reasons = []
        depot = journal = watchlist = journal_source = None
        histories = {}
        for step in steps:
            match step:
                case "depot-watchlist":
                    source_kind = settings.app_config.source.kind
                    failure = (
                        "Depot und Watchlist konnten nicht aus der Journaldatenbank geladen werden."
                        if source_kind is SourceKind.JOURNAL_DB
                        else "Depot und Watchlist konnten nicht geladen werden."
                    )
                    with db:
                        stored_closes = load_daily_closes(db)
                    if source_kind is SourceKind.JOURNAL_DB:
                        journal_source = build_journal_source(
                            settings.app_config.source, local_source.DEPOT_VENUES
                        ).pin_snapshot()
                    depot, watchlist, listings, histories, journal = _load_bundles(
                        settings.app_config, stored_closes, day=day, source=journal_source)
                    if _partial(depot, watchlist):
                        reasons.append(f"{journal_source_label(source_kind)}- oder Kursdaten sind unvollständig.")
                    failure = "Der Tagesstand konnte nicht gespeichert werden."
                    written_at = clock()
                    with db:
                        for scope, bundle in (("depot", depot), ("watchlist", watchlist)):
                            if bundle is None:
                                # Only the Watchlist can be absent; its optional rows go too.
                                db.execute("DELETE FROM results WHERE scope = 'watchlist'")
                            else:
                                store.upsert_result(db, store.Result(scope, "", "bundle", day, bundle))
                                store.upsert_snapshot(db, store.Snapshot(day, scope, bundle, written_at))
                        # Also in a request run, so a new purchase leaves the Watchlist filter.
                        if watchlist is not None and journal is not None:
                            store.upsert_result(db, store.Result(
                                "watchlist", "", "held", day, held_identifiers(journal)))
                        instruments = (
                            journal.tables.instruments
                            if journal is not None and journal.tables is not None
                            else ()
                        )
                        _register_companies(db, depot, watchlist, listings, instruments)
                        store.upsert_result(db, store.Result("depot", "", "listings", day, listings))
                        save_daily_closes(db, day, histories)
                        store.prune_live_quotes(db, started)
                    if watchlist is not None:
                        _observe_watchlist_safely(db_path, watchlist, clock())
                case "depot-performance":
                    options = {"ticker_factory": ticker_factory, "sleep": sleep}
                    # A request run loads only missing series and renews the last point.
                    if not refresh_depot_performance(
                        db, journal, depot, started, day, request_prices=True,
                        missing_only=run.kind == "request", clock=clock, pause=settings.fetch_pause,
                        start=settings.performance_start,
                        **{name: value for name, value in options.items() if value is not None},
                    ):
                        reasons.append(PERFORMANCE_PARTIAL_MESSAGE)
                case "depot-risk":
                    if not refresh_depot_risk(
                        db, journal, depot, day,
                        load_leverage=lambda: _load_leverage(
                            settings.app_config, clock(), source=journal_source
                        ),
                    ):
                        reasons.append(RISK_PARTIAL_MESSAGE)
                    if not refresh_watchlist_correlations(db, watchlist, histories, day):
                        reasons.append(CORRELATION_PARTIAL_MESSAGE)
                case "valuation":
                    failure = "Innerer Wert konnte nicht vorbereitet werden. Depot- und Bewertungsdaten prüfen."
                    if not refresh_valuation(db, settings, day, clock):
                        reasons.append(PARTIAL_MESSAGE)
                case "analysis-data":
                    failure = "Die Analysedaten konnten nicht verarbeitet werden."
                    kwargs = {"sleep": sleep} if sleep is not None else {}
                    if not refresh_analysis_data(
                        db, started, clock=clock, pause=settings.fetch_pause,
                        sec_user_agent=settings.app_config.sec_user_agent, ticker_factory=ticker_factory,
                        only=only, limit=limit, **kwargs,
                    ):
                        reasons.append("Analysedaten sind unvollständig.")
                    with db:
                        store.prune_fetches(db, now=started)
                case "analysis-results":
                    failure = "Die Analyseergebnisse konnten nicht gespeichert werden."
                    refresh_analysis_results(db, day, only=only, limit=limit)
                case "markets":
                    failure = "Der Marktstand konnte nicht gespeichert werden."
                    if not refresh_markets(
                        db, started, ticker_factory=ticker_factory, fred_series=settings.fred_series,
                        manual_sentiment_path=settings.manual_sentiment_path, clock=clock,
                    ):
                        reasons.append(MARKETS_PARTIAL_MESSAGE)
        result = replace(run, finished_at=clock(), status="partial" if reasons else "ok",
                         error=" ".join(reasons) or None)
        with db:
            store.prune_live_quotes(db, started)
            store.upsert_run(db, result)
        if publish is not None:
            failure = (
                "Snapshot-Veröffentlichung oder Sicherung fehlgeschlagen." if run.kind == "daily"
                else "Snapshot-Veröffentlichung fehlgeschlagen."
            )
            publish(db, db_path, day)
            # A successful step run publishes nothing and so must not clear the notice of a failed run.
            write_run_status(result)
        record_run(result)
        if run.kind == "daily" and publish is not None:
            _run_journal_compare(db, settings, day, clock)
            _run_journal_sheet_copy(settings, clock)
        return result
    except Exception as exc:
        if isinstance(exc, (_DailyError, SheetsCredentialError)):
            failure = str(exc)
        result = replace(run, finished_at=clock(), status="failed", error=failure)
        # Before the database write, which may be what failed.
        write_run_status(result)
        with db:
            store.upsert_run(db, result)
        alerts.notify_run_failed(db, result.kind, result.finished_at)
        record_run(result)
        return result
