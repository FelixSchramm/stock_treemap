"""Refresh and publish the compact Today view using daily data and live quotes."""

import gzip
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from portfolio_dashboard import market_overview
from portfolio_dashboard.instruments import (
    VerifiedListing,
    _validate_registry,
    resolve_listing,
)
from portfolio_dashboard.market_data import PriceObservation
from portfolio_dashboard.models import Instrument, PositionActivity, QuoteUnit
from portfolio_dashboard.price_periods import price_change_percent
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.valuations import value_portfolio
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_sheet import EXCHANGES, WatchlistRowStatus

from . import alerts, store
from .analysis_store import company_key
from .codec import encode
from .export import (
    LAST_RUNS_LIMIT,
    SNAPSHOT_SCHEMA,
    _write_atomic,
    _write_object,
    write_run_status,
)
from .live_data import (
    DailyCloses,
    ListingKey,
    checked_quote,
    previous_close,
    yahoo_quotes,
)
from .lock import backend_lock
from .markets import GroupBreadth, MarketBundle, TradingSession, VenueSessions
from .metrics import record_live_skipped, record_run
from .r2 import published_core

_LOG = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
_US_VENUES = {"NMS", "NGM", "NCM", "ASE", "PCX"}
_LOCK_WAIT_SECONDS = 120


class LiveTimeout(BaseException):
    """Stop the live run even inside a library that catches Exception."""


class _UnpublishedDaily(Exception):
    """The stored daily results differ from the published core."""


@dataclass(frozen=True)
class LiveListing:
    """The verified Yahoo quote identity and its separate trading schedule."""

    key: ListingKey
    timezone: str
    calendar: str | None

    @property
    def symbol(self) -> str:
        """Return the exact Yahoo symbol used to deduplicate the transport batch."""
        return self.key[1]


@dataclass(frozen=True)
class LivePrice:
    """A checked observation and its computed Today fields for reuse on failure."""

    observation: PriceObservation
    day: date
    percent: Decimal | None
    reason: str | None
    reference_date: date | None = None  # Day of the close behind ``percent``.

    def display(self, source: str) -> dict:
        """Return the fields required by a reader of the live files."""
        stamp = self.observation.valuation
        return {
            "price": stamp.price, "unit": stamp.unit, "observed_at": stamp.provenance.observed_at,
            "current_date": self.day, "today": self.percent, "today_reason": self.reason,
            "reference_date": self.reference_date, "source": source,
        }


def _listing(instrument: Instrument) -> LiveListing | None:
    """Select a checked listing supported by the stored trading calendars."""
    venue, mapping, unit = instrument.trading_venue, instrument.provider_mapping, instrument.quote_unit
    if venue in EXCHANGES and mapping is not None and mapping.provider == "yfinance" and unit is not None:
        return LiveListing((venue, mapping.symbol, unit), EXCHANGES[venue][0], venue)
    return None


def _in_session(session: TradingSession, stamp: datetime) -> bool:
    """Use the stored offset-aware times and skip the midday break."""
    return session.opens <= stamp < session.closes and not (
        session.break_start is not None and session.break_start <= stamp < session.break_end
    )


def _schedule(schedules: dict[str, VenueSessions], key: str | None) -> VenueSessions | None:
    """Use the shared NYSE hours for US venues in older daily market bundles."""
    if key is None:
        return None
    return schedules.get(key) or (schedules.get("NYQ") if key in _US_VENUES else None)


def _session(venue: VenueSessions | None, now: datetime) -> TradingSession | None:
    """Find the regular session on the venue's own date."""
    return venue.days.get(now.astimezone(ZoneInfo(venue.timezone)).date()) if venue is not None else None


def _close_from_prices(db: sqlite3.Connection, listing: LiveListing, day: date) -> Decimal | None:
    """Read the exact unrounded Close from a compatible stored price series."""
    venue, symbol, unit = listing.key
    company = store.get_company(db, company_key(symbol))
    if company is None or (company.yahoo_symbol, company.exchange, company.currency, company.scale) != (
        symbol, venue, unit.currency, unit.scale_to_currency,
    ):
        return None
    price = store.get_price(db, company.key, day)
    value = price.close if price is not None else None
    return value if value is not None and value.is_finite() and value >= 0 else None


def _change(
    db: sqlite3.Connection, listing: LiveListing, observation: PriceObservation,
    venue: VenueSessions | None, closes: dict[date, Decimal], market_closes: dict[date, Decimal | None],
    *, previous_close: Decimal | None = None,
) -> LivePrice:
    """Use the previous regular session close, never an older substitute.

    24-hour markets use the provider's ``previous_close`` without a reference date;
    ``DAILY_BAR_INDICES`` have no sessions to go by and use the previous daily bar.
    """
    observed = observation.valuation.provenance.observed_at
    day = observed.astimezone(ZoneInfo(listing.timezone)).date()
    if listing.calendar is None:
        if previous_close is None or not previous_close.is_finite() or previous_close <= 0:
            return LivePrice(observation, day, None, "missing_reference_close")
        return LivePrice(
            observation, day, price_change_percent(observation.valuation.price, previous_close), None,
        )
    if venue is None or listing.symbol in market_overview.DAILY_BAR_INDICES:
        previous = max((d for d in market_closes if d < day), default=None)
    else:
        previous = max((d for d, session in venue.days.items() if d < day and session), default=None)
        if previous is None:
            # The original #198 schedule starts on the day it was fetched.
            calendar = market_overview.market_calendars(day).get(listing.calendar)
            if calendar is not None:
                previous = max((d for d in calendar.sessions if d < day), default=None)
    if previous is None:
        return LivePrice(observation, day, None, "missing_reference_close")
    reference = closes.get(previous, market_closes.get(previous))
    if reference is None:
        reference = _close_from_prices(db, listing, previous)
    if reference is None:
        return LivePrice(observation, day, None, "missing_reference_close")
    if reference == 0:
        return LivePrice(observation, day, None, "zero_reference")
    return LivePrice(observation, day, price_change_percent(observation.valuation.price, reference), None, previous)


def _market_close_references(
    quote: market_overview.MarketQuote, venue: VenueSessions | None, fetched_at: datetime,
) -> dict[date, Decimal | None]:
    """Keep unfinished daily bars as gaps so a return cannot use a partial close."""
    timezone = venue.timezone if venue is not None else quote.item.timezone
    day = fetched_at.astimezone(ZoneInfo(timezone)).date()
    session = venue.days.get(day) if venue is not None else None
    return {
        d: price if d < day or (session is not None and session.closes <= fetched_at) else None
        for d, price in quote.closes if d <= day
    }


def _daily_price(price, unit, observed_at, day, percent, reason) -> dict:
    """Preserve the daily value and any source-supplied time."""
    return {
        "price": price, "unit": unit, "observed_at": observed_at, "current_date": day,
        "today": percent, "today_reason": reason, "source": "daily",
    }


def _display(listing: LiveListing | None, prices: dict, fallback: dict, failed: set[LiveListing]) -> dict:
    """Use the last daily or live value and expose failures without resetting its time."""
    live = prices.get(listing)
    display = live.display("cached_live" if listing in failed else "live") if live is not None else fallback
    return {**display, "quote_reason": "quote_fetch_failed" if listing in failed else None}


def _depot_view(
    depot: DashboardBundle, verified: tuple[VerifiedListing, ...], depot_listings: dict,
    prices: dict, failed: set[LiveListing],
) -> dict:
    """Revalue all holdings using checked quotes and the daily FX rates."""
    positions, daily_groups = [], {}
    for group, performance, reason in zip(
        depot.valuation.groups, depot.performances_for("Kursentwicklung", "Heute"),
        depot.reasons_for("Kursentwicklung", "Heute"), strict=True,
    ):
        for member in group.members:
            daily_groups[member.position.source_row] = performance.percent, reason
    fx = {
        value.fx_rate.base_currency: value.fx_rate
        for value in depot.valuation.positions
        if value.fx_rate is not None
    }
    display = {}
    revalued = False
    for position in depot.snapshot.positions:
        row = position.source_row
        listing = depot_listings.get(row)
        live = prices.get(listing)
        valuation = position.valuation
        observed = valuation.provenance.observed_at if valuation is not None else None
        percent, reason = daily_groups[row]
        fallback = _daily_price(
            valuation.price if valuation is not None else None,
            valuation.unit if valuation is not None else None, observed,
            observed.date() if observed is not None else None, percent, reason,
        )
        display[row] = _display(listing, prices, fallback, failed)
        use_live = False
        if live is not None:
            unit = live.observation.valuation.unit
            currency = unit.currency if unit is not None else None
            rate = fx.get(currency) if currency is not None else None
            # Without a matching daily rate to EUR, keep the daily EUR valuation.
            use_live = (
                currency == "EUR"
                or (
                    rate is not None
                    and (rate.base_currency, rate.quote_currency) == (currency, "EUR")
                )
            )
        if use_live:
            positions.append(replace(position, valuation=live.observation.valuation))
            revalued = True
        else:
            positions.append(position)

    valuation = depot.valuation
    if revalued:
        snapshot = replace(depot.snapshot, positions=tuple(positions))
        valuation = value_portfolio(snapshot, verified, fx)
    groups = []
    for group in valuation.groups:
        first = next((value for value in group.members if value.position.activity is PositionActivity.ACTIVE),
                     group.members[0])
        quote = display[first.position.source_row]
        groups.append({
            "source_rows": [value.position.source_row for value in group.members],
            "amount_eur": group.amount_eur, "weight_fraction": group.weight_fraction,
            "today": quote["today"], "today_reason": quote["today_reason"],
        })
    return {
        "total_eur": valuation.total_eur, "status": valuation.status.value,
        "positions": [{
            "source_row": value.position.source_row, **display[value.position.source_row],
            "amount_eur": value.amount_eur, "weight_fraction": value.weight_fraction,
            "valuation_status": value.status.value,
        } for value in valuation.positions],
        "groups": groups,
    }


def _watchlist_view(watchlist: WatchlistBundle | None, listings: dict, prices: dict, failed: set) -> list:
    """Keep row order and replace only the Today figures."""
    rows = []
    for entry in watchlist.entries if watchlist is not None else ():
        row = entry.item.source_row
        today = entry.period("Heute")
        fallback = _daily_price(entry.price, entry.price_unit, None, entry.current_date, today.percent, today.reason)
        rows.append({"source_row": row, **_display(listings.get(row), prices, fallback, failed)})
    return rows


def _markets_view(markets: MarketBundle | None, listings: dict, prices: dict, failed: set) -> dict:
    """Refresh market levels and Today breadth from the same displayed prices."""
    groups = {}
    for name, group in markets.groups.items() if markets is not None else ():
        rows, quotes = [], []
        for entry in group.entries:
            quote = entry.quote
            symbol = quote.item.symbol
            listing = listings[symbol]
            fallback = _daily_price(
                quote.price, listing.key[2] if quote.price is not None else None,
                None, quote.current_date, quote.percent("Heute"), quote.reasons.get("Heute"),
            )
            row = _display(listing, prices, fallback, failed)
            rows.append({"symbol": symbol, **row})
            quotes.append(replace(quote, percents={"Heute": row["today"]}))
        breadth = market_overview.breadth(quotes, "Heute")
        groups[name] = {
            "entries": rows, "breadth": GroupBreadth(
                breadth.up, breadth.down, breadth.quoted, breadth.total,
                breadth.best.item.symbol if breadth.best else None,
                breadth.worst.item.symbol if breadth.worst else None,
            ),
        }
    return groups


def _json(value) -> bytes:
    """Serialize exact values and ordered manifest keys."""
    return json.dumps(encode(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _export(payloads: dict, directory: Path, db_path: Path, generated: datetime, core: str) -> dict:
    """Write all live files and a manifest that names the daily core behind their rows."""
    files = {
        area: _write_object(directory, area, gzip.compress(_json(payload), mtime=0),
                            generated.astimezone(_BERLIN).date().isoformat(), db_path, suffix=".json.gz")
        for area, payload in payloads.items()
    }
    manifest = {
        "snapshot_schema": SNAPSHOT_SCHEMA, "generated_at": generated.isoformat(),
        "code_version": version("portfolio-dashboard"), "core_sha256": core, "files": files,
    }
    path = directory / "manifest.json"
    if path.resolve() == db_path:
        raise ValueError("Live export would overwrite the master database")
    _write_atomic(path, _json(manifest))
    return manifest


def _run(
    db: sqlite3.Connection, db_path: Path, clock: Callable[[], datetime], fetch: Callable,
    publisher: Callable,
) -> store.Run | None:
    """Select eligible listings under the lock, then persist and publish one run."""
    started = clock()
    daily = db.execute(
        "SELECT started_at FROM runs WHERE kind = 'daily' AND status IN ('ok', 'partial') "
        "ORDER BY julianday(started_at) DESC LIMIT 1"
    ).fetchone()
    cutoff = datetime.fromisoformat(daily[0]) if daily is not None else None
    if cutoff is not None:
        with db:
            store.prune_live_quotes(db, cutoff)

    saved = store.get_result(db, "live", "", "sessions", tuple[VenueSessions, ...])
    market_result = store.get_result(db, "markets", "", "bundle", MarketBundle)
    markets = market_result.payload if market_result is not None else None
    sessions = saved.payload if saved is not None else markets.sessions if markets is not None else ()
    schedules = {venue.key: venue for venue in sessions}
    if not any(_in_session(session, started) for venue in sessions if (session := _session(venue, started))):
        return None

    depot_result = store.get_result(db, "depot", "", "bundle", DashboardBundle)
    watch_result = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle)
    registry = store.get_result(db, "depot", "", "listings", tuple[VerifiedListing, ...])
    depot = depot_result.payload if depot_result is not None else None
    watchlist = watch_result.payload if watch_result is not None else None
    verified = registry.payload if registry is not None else ()
    _validate_registry(verified)
    by_listing = {
        (listing.instrument.instrument_id, listing.instrument.trading_venue): listing for listing in verified
    }
    depot_listings, daily_observations = {}, {}
    timezone_mismatch: set[LiveListing] = set()
    daily_reasons = (
        {
            member.position.source_row: reason
            for group, reason in zip(
                depot.valuation.groups, depot.reasons_for("Kursentwicklung", "Heute"), strict=True,
            )
            for member in group.members
        }
        if depot is not None else {}
    )
    for position in depot.snapshot.positions if depot is not None else ():
        if position.activity is PositionActivity.ACTIVE:
            instrument = position.instrument
            candidate = by_listing.get((instrument.instrument_id, instrument.trading_venue))
            verified_listing = resolve_listing(instrument, (candidate,)) if candidate is not None else None
            if verified_listing is not None and (listing := _listing(verified_listing.instrument)) is not None:
                depot_listings[position.source_row] = listing
                if daily_reasons.get(position.source_row) == "exchange_timezone_mismatch":
                    timezone_mismatch.add(listing)
                valuation = position.valuation
                if valuation is not None and valuation.provenance.provider == "yfinance":
                    observed = valuation.provenance.observed_at
                    if observed is not None:
                        daily_observations[listing] = max(observed, daily_observations.get(listing, observed))
    watch_listings = {}
    for entry in watchlist.entries if watchlist is not None else ():
        if entry.item.status is WatchlistRowStatus.MAPPED:
            m = entry.item.mapping
            watch_listings[entry.item.source_row] = LiveListing(
                (m.exchange, m.symbol, QuoteUnit(m.currency, Decimal(1))), m.timezone, m.exchange,
            )
    market_listings, market_closes = {}, {}
    for group in markets.groups.values() if markets is not None else ():
        for entry in group.entries:
            quote = entry.quote
            item = quote.item
            listing = LiveListing((item.exchange, item.symbol, QuoteUnit(item.currency, Decimal(1))), item.timezone, item.calendar)
            market_listings[item.symbol] = listing
            venue = _schedule(schedules, item.calendar)
            market_closes[listing] = _market_close_references(quote, venue, markets.fetched_at)

    listings = dict.fromkeys((*depot_listings.values(), *watch_listings.values(), *market_listings.values()))
    venues = {listing: _schedule(schedules, listing.calendar) for listing in listings}
    opened = {listing for listing, venue in venues.items() if listing.calendar is None or (
        (session := _session(venue, started)) is not None and _in_session(session, started)
    )}
    if not opened:
        return None
    daily_closes = store.get_result(db, "live", "", "closes", DailyCloses)
    closes = daily_closes.payload if daily_closes is not None else {}
    run = store.Run(uuid4().hex, "live", started, None, "running", version("portfolio-dashboard"))
    with db:
        store.upsert_run(db, run)
        db.execute(
            "DELETE FROM runs WHERE kind = 'live' AND id NOT IN ("
            "SELECT id FROM runs WHERE kind = 'live' ORDER BY rowid DESC LIMIT ?)",
            (LAST_RUNS_LIMIT,),
        )

    try:
        with db:  # End the read transaction: a write by another process must not fail this run.
            core = published_core(db, db_path)
        if core is None:
            raise _UnpublishedDaily
        try:
            quotes = fetch(tuple(sorted({listing.symbol for listing in opened})))
        except Exception:
            quotes = {}
        now = clock()
        prices, failed = {}, set()
        with db:
            for listing in listings:
                key = "quote:" + _json(listing.key).decode()
                prior = store.get_live_quote(db, key, LivePrice)
                if prior is not None:
                    prices[listing] = prior.payload
                if listing not in opened:
                    continue
                observation = checked_quote(quotes, listing.key, listing.timezone, now)
                observed = observation.valuation.provenance.observed_at if observation is not None else None
                session = _session(venues[listing], started)
                if (observed is None or (cutoff is not None and observed < cutoff)
                        or observed < daily_observations.get(listing, observed)
                        or (session is not None and not _in_session(session, observed))
                        or (prior is not None and prior.observed_at > observed)
                        or (session is None and observed.astimezone(ZoneInfo(listing.timezone)).date()
                            != started.astimezone(ZoneInfo(listing.timezone)).date())):
                    failed.add(listing)
                    continue
                previous = previous_close(quotes, listing.symbol) if listing.calendar is None else None
                if listing in timezone_mismatch:
                    # Do not replace a daily time-zone mismatch with an unchecked stored close.
                    day = observation.valuation.provenance.observed_at.astimezone(ZoneInfo(listing.timezone)).date()
                    price = LivePrice(observation, day, None, "exchange_timezone_mismatch")
                else:
                    price = _change(
                        db, listing, observation, venues[listing],
                        closes.get(listing.key, {}), market_closes.get(listing, {}),
                        previous_close=previous,
                    )
                prices[listing] = price
                store.upsert_live_quote(db, store.LiveQuote(key, observed.astimezone(UTC), price))

            payloads = {
                "depot": _depot_view(depot, verified, depot_listings, prices, failed) if depot is not None else None,
                "watchlist": _watchlist_view(watchlist, watch_listings, prices, failed),
                "markets": _markets_view(markets, market_listings, prices, failed),
            }
            for area, payload in payloads.items():
                store.upsert_live_quote(db, store.LiveQuote(area, now, payload))

        publisher(db, db_path, lambda target: _export(payloads, target, db_path, now, core))
        status = "partial" if failed else "ok"
        error = "Einzelne Live-Kurse konnten nicht aktualisiert werden." if failed else None
    except LiveTimeout:
        status, error = "failed", "Zeitlimit für den Live-Lauf erreicht."
    except _UnpublishedDaily:
        status, error = "failed", (
            "Keine Live-Kurse: Die gespeicherten Tagesdaten sind noch nicht veröffentlicht."
        )
    except Exception:
        status, error = "failed", "Live-Lauf oder Veröffentlichung fehlgeschlagen."
    result = replace(run, finished_at=clock(), status=status, error=error)
    write_run_status(result)
    with db:
        store.upsert_run(db, result)
    if result.status == "failed":
        alerts.notify_run_failed(db, result.kind, result.finished_at)
    record_run(result)
    return result


def run_live(
    db_path: Path, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    fetch: Callable[[tuple[str, ...]], Mapping] = yahoo_quotes, publish: Callable,
) -> store.Run | None:
    """Run one live cycle, waiting for the backend lock before skipping."""
    with ExitStack() as stack:
        try:
            stack.enter_context(backend_lock(db_path, wait_seconds=_LOCK_WAIT_SECONDS))
        except TimeoutError:
            _LOG.warning(
                "Live-Lauf ausgelassen: Backend-Sperre nach %g Sekunden noch belegt.",
                _LOCK_WAIT_SECONDS,
            )
            record_live_skipped(wait_seconds=_LOCK_WAIT_SECONDS, reason="lock_busy")
            return None
        if not db_path.is_file():
            return None
        db = stack.enter_context(closing(store.open_store(db_path)))
        return _run(db, db_path, clock, fetch, publish)
