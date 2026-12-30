"""Daily EUR closes and gross dividends for the performance core (ADR 0017).

``refresh_performance_prices`` requests and stores the series,
``load_performance_prices`` reads them without any request. Every instrument
ever traded gets the first available source: owner-verified EUR listing,
owner-verified US listing converted at the EUR/USD close of the day, else an
estimate between the owner's own prices.

Closes and dividends of traded instruments are stored as traded on their day,
because journal quantities are historical. The ETFs stay split-adjusted: their
units are simulated, so a split must not change the value.
"""

import logging
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import prod
from zoneinfo import ZoneInfo

import pandas as pd

from portfolio_dashboard.exploration import data
from portfolio_dashboard.ledger import INFLOWS, Transaction, TransactionKind
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.market_data import _fill_newest_close, _ticker
from portfolio_dashboard.performance import _daily, _settled, _units
from portfolio_dashboard.sheet_tables import (
    ManualPrice,
    Tables,
    _latest_prices,
    verified_listings,
)
from portfolio_dashboard.sheets_adapter import JournalReadResult

from . import store
from .analysis_data import _PhaseStopped, _record, _Requests

COMPARISON_ETFS = ("EUNL.DE", "VWCE.DE", "SXR8.DE", "SXRV.DE", "EXS1.DE")
SPLIT_REASON = "Split während der Haltedauer; die Regel dafür ist noch offen (ADR 0012)."
NOT_LOADED_REASON = "Noch keine Kursreihe geladen."
STALE_REASON = "Die Kursreihe endet zu früh."
NO_PRICE_REASON = "Kein geprüftes Listing und kein eigener Kurs."

_LOG = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
_NAME = "performance_prices"
_BUDGET = timedelta(hours=1)
# Longest time an earlier close stands in for a day, e.g. over the holidays.
_BRIDGE = timedelta(days=7)
# The volatility needs 52 weekly returns, however young a position is.
_RISK_HISTORY = timedelta(weeks=53)
_ZERO, _ONE = Decimal(0), Decimal(1)


@dataclass(frozen=True, slots=True)
class PriceSeries:
    """EUR closes and gross EUR dividends per unit and ex-date; an estimated
    series is interpolated and has no dividends. ``splits`` are the days on
    which closes as traded jump."""

    closes: Mapping[date, Decimal]
    dividends: Mapping[date, Decimal]
    estimated: bool = False
    splits: tuple[date, ...] = ()


@dataclass(frozen=True, slots=True)
class PerformancePrices:
    """Series per traded ISIN and per ETF symbol. ``missing`` holds the German
    reason of every ISIN or symbol without a usable series.
    ``largest_estimated_share_percent`` is the highest share all estimated
    instruments together had of the portfolio value on any day; None if no day
    is complete."""

    instruments: Mapping[str, PriceSeries]
    etfs: Mapping[str, PriceSeries]
    missing: Mapping[str, str]
    estimated_count: int
    largest_estimated_share_percent: Decimal | None

    @property
    def problem(self) -> str | None:
        """Why the whole performance is "n. v.", or None: after a split while
        held, the journal quantity itself is wrong."""
        return SPLIT_REASON if SPLIT_REASON in self.missing.values() else None


@dataclass(frozen=True, slots=True)
class StoredSeries:
    """One loaded series with the listing and journal range it was loaded for;
    ``last`` is None while units are held."""

    symbol: str
    venue: str
    first: date
    last: date | None
    closes: Mapping[date, Decimal]
    dividends: Mapping[date, Decimal]
    splits: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class _Source:
    symbol: str
    venue: str
    currency: str


_EURUSD = _Source("EURUSD=X", "CCY", "USD")


@dataclass(frozen=True, slots=True)
class _Job:
    """One series to load; ``key`` is the ISIN or the ETF symbol."""

    key: str
    source: _Source
    first: date
    last: date | None


def _sources(tables: Tables) -> dict[str, _Source]:
    """Owner-verified EUR or US listing per ISIN."""
    listings, _ = verified_listings(tables.instruments, DEPOT_VENUES)
    return {
        listing.isin: _Source(
            listing.instrument.provider_mapping.symbol,
            listing.instrument.trading_venue,
            listing.instrument.quote_unit.currency,
        ) for listing in listings
    }


def _periods(journal: JournalReadResult) -> dict[str, tuple[date, date | None]]:
    """First booking and last holding day per ISIN with a consistent journal; the
    last day is None while units are held."""
    days: dict[str, list[date]] = defaultdict(list)
    for txn in _settled(journal.tables.transactions):
        days[txn.isin].append(txn.day)
    return {
        isin: (min(days[isin]), None if holding.quantity else max(days[isin]))
        for isin, holding in journal.ledger.holdings.items()
    }


def _amounts(column: pd.Series) -> dict[date, Decimal]:
    """Positive amounts per day; zero means no event or no price."""
    amounts = {stamp.date(): Decimal(str(value)) for stamp, value in column.items()}
    if any(not amount.is_finite() or amount < 0 for amount in amounts.values()):
        raise data.DatasetUnavailable("provider_unexpected_schema")
    return {day: amount for day, amount in amounts.items() if amount}


def _fetch(
    ticker_factory: Callable, source: _Source, start: date, end: date
) -> tuple[dict[date, Decimal], dict[date, Decimal], dict[date, Decimal]]:
    """Split-adjusted closes and dividends and the split ratios of one response.

    :param start: first day.
    :param end: day after the last one.
    """
    ticker = ticker_factory(source.symbol)
    frame = ticker.history(
        start=start.isoformat(), end=end.isoformat(), interval="1d", auto_adjust=False,
        actions=True, timeout=15, raise_errors=True)
    metadata = ticker.get_history_metadata()
    if frame.empty:
        raise data.DatasetUnavailable("history_empty")
    if (metadata.get("symbol"), metadata.get("exchangeName"), metadata.get("currency")) != (
        source.symbol, source.venue, source.currency
    ):
        raise data.DatasetUnavailable("metadata_mismatch")
    if pd.isna(frame["Close"].iloc[-1]):
        frame = _fill_newest_close(frame, metadata)
    frame = data.dates(frame)
    if not frame.index.is_unique:
        raise data.DatasetUnavailable("provider_unexpected_schema")
    # A split or dividend may stand in a row without a close.
    return (_amounts(frame["Close"].dropna()), _amounts(frame["Dividends"]),
            _amounts(frame["Stock Splits"]))


def _as_traded(
    amounts: Mapping[date, Decimal], ratios: Mapping[date, Decimal]
) -> dict[date, Decimal]:
    """Undo the adjustment: times all split ratios dated after the day."""
    return {
        day: amount * prod((ratio for split, ratio in ratios.items() if split > day), start=_ONE)
        for day, amount in amounts.items()
    }


def _to_eur(
    amounts: Mapping[date, Decimal], rates: Mapping[date, Decimal]
) -> dict[date, Decimal]:
    """Convert USD at the EUR/USD close of the day or the last earlier one."""
    days, result = sorted(rates), {}
    for day, amount in amounts.items():
        index = bisect_right(days, day)
        if not index or day - days[index - 1] > _BRIDGE:
            raise data.DatasetUnavailable("fx_history_incomplete")
        result[day] = amount / rates[days[index - 1]]
    return result


def _stored(db, key: str) -> StoredSeries | None:
    """The last good series of an ISIN or ETF symbol."""
    record = store.get_dataset(db, key, _NAME, StoredSeries)
    return None if record is None else record.payload


def refresh_performance_prices(
    db, journal: JournalReadResult, started: datetime, *, ticker_factory: Callable = _ticker,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC), pause: float = 1,
    missing_only: bool = False,
) -> bool:
    """Load open positions and ETFs completely and each sold instrument once.

    A sold instrument is loaded again only if its journal range or listing
    changed. With ``missing_only``, only instruments and comparison ETFs without
    a stored series for their current listing are requested. A failed request
    keeps the stored series.

    :param db: open master store.
    :param journal: journal of a successful Sheet read.
    :param started: start of the run; its Berlin day is the valuation day.
    :param pause: seconds between two requests.
    :param missing_only: True skips series already stored for the current listing.
    :return: True if every request succeeded, False for a partial run.
    """
    day = started.astimezone(_BERLIN).date()
    periods = _periods(journal)
    if not periods:
        return True
    sources = _sources(journal.tables)
    year_ago = day - _RISK_HISTORY
    begin = min(year_ago, *(first for first, _ in periods.values()))
    jobs: list[_Job] = []
    unchanged = 0
    for symbol in COMPARISON_ETFS:
        source = _Source(symbol, "GER", "EUR")
        stored = _stored(db, symbol) if missing_only else None
        if stored is not None and (stored.symbol, stored.venue) == (source.symbol, source.venue):
            unchanged += 1
            continue
        jobs.append(_Job(symbol, source, begin, None))
    for isin, (first, last) in periods.items():
        if isin not in sources:
            continue
        source, stored = sources[isin], _stored(db, isin)
        same_listing = stored is not None and (stored.symbol, stored.venue) == (source.symbol, source.venue)
        if same_listing and (missing_only or (last is not None and (stored.first, stored.last) == (first, last))):
            unchanged += 1
            continue
        jobs.append(_Job(isin, source, first, last))

    request = _Requests(clock, sleep, clock() + _BUDGET, pause)
    end = day + timedelta(days=1)
    rates: dict[date, Decimal] | None = None

    def usd_rates() -> dict[date, Decimal]:
        """EUR/USD closes, requested once per run and only for a US listing."""
        nonlocal rates
        if rates is None:
            rates = {}
            rates, _, _ = request(
                lambda: _fetch(ticker_factory, _EURUSD, begin - 2 * _BRIDGE, end))
        if not rates:
            raise data.DatasetUnavailable("fx_history_unavailable")
        return rates

    def read(job: _Job) -> StoredSeries:
        """Request one series up to today, so that later splits are known."""
        start = (min(job.first, year_ago) if job.last is None else job.first) - _BRIDGE
        fx = usd_rates() if job.source.currency == "USD" else None
        closes, dividends, ratios = request(
            lambda: _fetch(ticker_factory, job.source, start, end))
        if job.key not in COMPARISON_ETFS:
            closes, dividends = _as_traded(closes, ratios), _as_traded(dividends, ratios)
        until = job.last or day
        closes, dividends = (
            {d: amount for d, amount in amounts.items() if d <= until}
            for amounts in (closes, dividends))
        if not closes or until - max(closes) > _BRIDGE:
            # Must not replace a better stored series or end the retries of a sold one.
            raise data.DatasetUnavailable("history_incomplete")
        if fx is not None:
            closes, dividends = _to_eur(closes, fx), _to_eur(dividends, fx)
        return StoredSeries(job.source.symbol, job.source.venue, job.first, job.last,
                            closes, dividends, tuple(sorted(ratios)))

    loaded = 0
    for i, job in enumerate(jobs):
        try:
            loaded += _record(db, job.key, _NAME, lambda job=job: read(job), day=day, clock=clock)
        except _PhaseStopped as exc:
            with db:
                for pending in jobs[i:]:
                    store.record_fetch_failure(
                        db, pending.key, _NAME, clock(), str(exc), rate_limited=True)
            break
    _LOG.info("Rendite-Kurse · geladen=%d · unverändert=%d · fehlgeschlagen=%d",
              loaded, unchanged, len(jobs) - loaded)
    return loaded == len(jobs)


def _trade_price(txn: Transaction, linked: bool) -> Decimal | None:
    """Price per unit of one booking, by the statement or its amount."""
    price = txn.price_eur or (txn.amount_eur or _ZERO) / txn.quantity
    if price:
        return price
    # A free allotment or a linked transfer says nothing about the price; any
    # other outflow without proceeds is a total loss, e.g. a knock-out.
    return None if linked or txn.kind in INFLOWS else _ZERO


def _interpolated(
    transactions: Iterable[Transaction], linked: frozenset[str], manual: ManualPrice | None,
    first: date, last: date, day: date,
) -> dict[date, Decimal]:
    """Linear estimate per weekday between the owner's prices; flat outside them.

    :param transactions: bookings of one ISIN in journal order.
    :param linked: IDs of the transfers-out another ISIN took over.
    :param manual: latest price from ``Kurse_manuell``; undated means ``day``.
    """
    known: dict[date, Decimal] = {}
    for txn in transactions:
        price = _trade_price(txn, txn.txn_id in linked)
        if price is not None:
            known[txn.day] = price
    if manual is not None:
        known.setdefault(min(manual.day or day, day), manual.price_eur)
    if not known:
        return {}
    days = sorted(known)
    weekdays = (first + timedelta(days=n) for n in range((last - first).days + 1))
    result = {}
    for current in sorted({first, *(d for d in days if first <= d <= last),
                           *(d for d in weekdays if d.weekday() < 5)}):
        right = bisect_left(days, current)
        if right == len(days):
            result[current] = known[days[-1]]
        elif right == 0 or days[right] == current:
            result[current] = known[days[right]]
        else:
            before, after = days[right - 1], days[right]
            result[current] = known[before] + (known[after] - known[before]) * (
                current - before).days / (after - before).days
    return result


def _largest_estimated_share(
    moves: list[Transaction], instruments: Mapping[str, PriceSeries], day: date
) -> Decimal | None:
    """Highest share of the estimated instruments in the value of a complete day."""
    if not any(series.estimated for series in instruments.values()):
        return _ZERO
    closes = {txn.isin: instruments[txn.isin].closes if txn.isin in instruments else {}
              for txn in moves}
    known = {txn.day for txn in moves}.union(*closes.values())
    # ``_daily`` reserves its last day for the depot value, which is not needed here.
    grid = [*sorted(d for d in known if d <= day), date.max]
    estimated = [txn for txn in moves
                 if txn.isin in instruments and instruments[txn.isin].estimated]
    total = _daily(moves, closes, grid, None, frozenset())
    part = _daily(estimated, closes, grid, None, frozenset())
    return max((part[d][0] / total[d][0] * 100 for d in grid if total[d][0]), default=None)


def load_performance_prices(db, journal: JournalReadResult, day: date) -> PerformancePrices:
    """Stored and estimated series for the journal, without any request.

    :param db: open master store.
    :param journal: journal of a successful Sheet read.
    :param day: valuation day.
    :return: usable series and the reason of every missing one.
    """
    sources, periods = _sources(journal.tables), _periods(journal)
    manual = _latest_prices(journal.tables.prices)
    bookings: dict[str, list[Transaction]] = defaultdict(list)
    for txn in sorted(journal.tables.transactions, key=lambda t: (t.day, t.txn_id)):
        bookings[txn.isin].append(txn)
    linked = frozenset(txn.reference for txn in journal.tables.transactions
                       if txn.kind is TransactionKind.TRANSFER_IN and txn.reference is not None)
    moves = [txn for txn in _settled(journal.tables.transactions) if txn.isin in periods]

    def held_over(isin: str, split: date) -> bool:
        """Whether units bought before the split day were still held on it."""
        return sum((_units(t) for t in moves if t.isin == isin and t.day < split), _ZERO) > 0

    instruments: dict[str, PriceSeries] = {}
    missing: dict[str, str] = {}
    for isin, (first, last) in periods.items():
        until = last or day
        if isin not in sources:
            closes = _interpolated(bookings[isin], linked, manual.get(isin), first, until, day)
            if closes:
                instruments[isin] = PriceSeries(closes, {}, estimated=True)
            else:
                missing[isin] = NO_PRICE_REASON
            continue
        stored = _stored(db, isin)
        if stored is None or (stored.symbol, stored.venue) != (
            sources[isin].symbol, sources[isin].venue
        ):
            missing[isin] = NOT_LOADED_REASON
        elif any(held_over(isin, split) for split in stored.splits):
            missing[isin] = SPLIT_REASON
        elif until - max(stored.closes) > _BRIDGE:
            missing[isin] = STALE_REASON
        else:
            instruments[isin] = PriceSeries(
                stored.closes, stored.dividends, splits=stored.splits)

    etfs = {}
    for symbol in COMPARISON_ETFS:
        stored = _stored(db, symbol)
        if stored is not None and day - max(stored.closes) <= _BRIDGE:
            etfs[symbol] = PriceSeries(stored.closes, stored.dividends)
        else:
            missing[symbol] = NOT_LOADED_REASON if stored is None else STALE_REASON
    return PerformancePrices(
        instruments, etfs, missing,
        sum(series.estimated for series in instruments.values()),
        _largest_estimated_share(moves, instruments, day),
    )
