"""Refresh coordinator for the owner's own data (local and production mode).

Holdings and cost basis come from the Sheet journal (ADR 0012); owner-verified
EUR and US USD listings come from the tab Instrumente. Only those positions
receive provider quotes and course periods. Local mode reads the key from a
file, production from the server-side secrets.
"""

from collections.abc import Callable
from datetime import date, time, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import TYPE_CHECKING

from dateutil.easter import easter
from exchange_calendars.exchange_calendar_xams import XAMSExchangeCalendar
from exchange_calendars.exchange_calendar_xbom import XBOMExchangeCalendar
from exchange_calendars.exchange_calendar_xetr import XETRExchangeCalendar
from exchange_calendars.exchange_calendar_xhkg import XHKGExchangeCalendar
from exchange_calendars.exchange_calendar_xkrx import XKRXExchangeCalendar
from exchange_calendars.exchange_calendar_xmad import XMADExchangeCalendar
from exchange_calendars.exchange_calendar_xmil import XMILExchangeCalendar
from exchange_calendars.exchange_calendar_xnys import XNYSExchangeCalendar
from exchange_calendars.exchange_calendar_xpar import XPARExchangeCalendar
from exchange_calendars.exchange_calendar_xswx import XSWXExchangeCalendar
from exchange_calendars.exchange_calendar_xtai import XTAIExchangeCalendar
from exchange_calendars.exchange_calendar_xtks import XTKSExchangeCalendar

from portfolio_dashboard.config import AppConfig, SourceKind
from portfolio_dashboard.instruments import VerifiedListing, resolve_listing
from portfolio_dashboard.journal_source import (
    JournalSource,
    SheetsJournalSource,
    build_journal_source,
)
from portfolio_dashboard.market_data import (
    MarketDataProvider,
    VerifiedFxPair,
    YFinanceProvider,
)
from portfolio_dashboard.models import ProviderMapping, QuoteUnit, SnapshotStatus
from portfolio_dashboard.price_gaps import StoredCloses
from portfolio_dashboard.price_periods import SessionCalendar, session_calendar
from portfolio_dashboard.quote_cache import QuoteCache
from portfolio_dashboard.refresh import PortfolioRefreshCoordinator

if TYPE_CHECKING:
    from portfolio_dashboard.sheets_adapter import JournalReadResult

# Regular hours (Europe/Berlin) per supported Yahoo exchangeName code.
VENUE_HOURS = {
    "GER": (time(9), time(17, 30)),  # Xetra
    "FRA": (time(8), time(22)),
    "STU": (time(8), time(22)),
    "MUN": (time(8), time(22)),
    "DUS": (time(8), time(22)),
}
# US equity exchanges (Yahoo exchangeName) for the Watchlist (ADR 0011) and
# Depot USD listings (#456). They stay separate from VENUE_HOURS because of
# their America/New_York hours and holiday calendar.
US_VENUE_HOURS = {
    venue: (time(9, 30), time(16))  # America/New_York
    for venue in ("NMS", "NGM", "NCM", "NYQ", "ASE", "PCX")
}
# Unscheduled full-day closures (national days of mourning, 9/11, storm).
US_SPECIAL_CLOSURES = frozenset(
    {
        *(date(2001, 9, day) for day in range(11, 15)),
        date(2004, 6, 11),
        date(2007, 1, 2),
        date(2012, 10, 29),
        date(2012, 10, 30),
        date(2018, 12, 5),
        date(2025, 1, 9),
    }
)
# Library calendars that supply only the early closes of venues whose sessions are
# computed here. The other German venues keep their regular hours.
EARLY_CLOSE_SOURCES = {"GER": XETRExchangeCalendar, **dict.fromkeys(US_VENUE_HOURS, XNYSExchangeCalendar)}
# Further Watchlist/index exchanges (Yahoo exchangeName): regular hours in the
# exchange's own time zone and the exchange_calendars class supplying holidays.
# Midday breaks: LUNCH_BREAKS. Like the US venues they stay out of VENUE_HOURS.
# NSE (NSI) shares its trading holidays with BSE, the calendar the library provides.
INTL_VENUES = {
    "JPX": (time(9), time(15, 30), XTKSExchangeCalendar),
    "HKG": (time(9, 30), time(16), XHKGExchangeCalendar),
    "NSI": (time(9, 15), time(15, 30), XBOMExchangeCalendar),
    "KSC": (time(9), time(15, 30), XKRXExchangeCalendar),
    "TAI": (time(9), time(13, 30), XTAIExchangeCalendar),
    "PAR": (time(9), time(17, 30), XPARExchangeCalendar),
    "AMS": (time(9), time(17, 30), XAMSExchangeCalendar),
    "MIL": (time(9), time(17, 30), XMILExchangeCalendar),
    "MCE": (time(9), time(17, 30), XMADExchangeCalendar),
    "EBS": (time(9), time(17, 30), XSWXExchangeCalendar),
}
# Exchange-local midday trading breaks (#133); the other venues trade through.
LUNCH_BREAKS = {
    "JPX": (time(11, 30), time(12, 30)),
    "HKG": (time(12), time(13)),
}


def _holidays(year: int) -> set[date]:
    """Weekday closures shared by the German exchanges."""
    sunday = easter(year)
    return {
        date(year, 1, 1),
        sunday - timedelta(days=2),
        sunday + timedelta(days=1),
        date(year, 5, 1),
        date(year, 12, 24),
        date(year, 12, 25),
        date(year, 12, 26),
        date(year, 12, 31),
    }


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def us_holidays(year: int) -> set[date]:
    """Regular NYSE/Nasdaq weekday closures of one year, observed dates included.

    A fixed-date holiday on Saturday closes the Friday before, on Sunday the
    Monday after. New Year's Day is the exception: on a Saturday the exchanges
    stay open on 31 December, so that year contributes no closure for it.
    """
    may_31 = date(year, 5, 31)
    closed = {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),  # Presidents' Day
        easter(year) - timedelta(days=2),  # Good Friday
        may_31 - timedelta(days=may_31.weekday()),  # Memorial Day (last Monday)
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
    }
    fixed = [(date(year, 7, 4), True), (date(year, 12, 25), True)]
    if year >= 2022:
        fixed.append((date(year, 6, 19), True))  # Juneteenth
    for day, friday_substitute in fixed:
        if day.weekday() == 5 and friday_substitute:
            closed.add(day - timedelta(days=1))
        elif day.weekday() == 6:
            closed.add(day + timedelta(days=1))
        elif day.weekday() < 5:
            closed.add(day)
    new_year = date(year, 1, 1)
    if new_year.weekday() < 5:
        closed.add(new_year)
    elif new_year.weekday() == 6:
        closed.add(new_year + timedelta(days=1))
    return closed


def venue_calendar(venue: str, today: date) -> SessionCalendar | None:
    """Build the session calendar for one supported exchange around ``today``.

    :param venue: Yahoo exchangeName code (German, US or international venue).
    :param today: Reference exchange-local date.
    :return: ``SessionCalendar`` for ``venue``, or ``None`` if unsupported or outside bounds.
    """
    first, last = today - timedelta(days=400), today + timedelta(days=366)
    if venue in VENUE_HOURS or venue in US_VENUE_HOURS:
        years = range(first.year, last.year + 1)
        if venue in VENUE_HOURS:
            opens, closes = VENUE_HOURS[venue]
            closed = set().union(*(_holidays(year) for year in years))
        else:
            opens, closes = US_VENUE_HOURS[venue]
            closed = set().union(*(us_holidays(year) for year in years)) | US_SPECIAL_CLOSURES
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        sessions = [day for day in days if day.weekday() < 5 and day not in closed]
        early = _venue_early_closes(venue, opens, closes, first, last)
        return session_calendar(sessions, opens, closes, first, last, early_closes=early)
    if venue in INTL_VENUES:
        opens, closes, factory = INTL_VENUES[venue]
        span = _library_sessions(factory, first, last)
        if span is not None:
            return session_calendar(
                span[0], opens, closes, span[1], span[2], *LUNCH_BREAKS.get(venue, ()),
                early_closes=_early_closes(span, opens, closes),
            )
    return None


def venue_calendars(today: date) -> dict[str, SessionCalendar]:
    """Calendars spanning more than a year back and a year ahead of ``today``.

    German venues use Europe/Berlin dates and hours, US venues America/New_York,
    ``INTL_VENUES`` their own exchange time zone, with the midday break from
    ``LUNCH_BREAKS``. Early closes come from ``exchange_calendars`` for the US
    venues, Xetra and ``INTL_VENUES``.
    """
    first, last = today - timedelta(days=400), today + timedelta(days=366)
    years = range(first.year, last.year + 1)
    german_closed = set().union(*(_holidays(year) for year in years))
    us_closed = set().union(*(us_holidays(year) for year in years))
    us_closed |= US_SPECIAL_CLOSURES
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    calendars = {}
    for hours, closed in ((VENUE_HOURS, german_closed), (US_VENUE_HOURS, us_closed)):
        sessions = [day for day in days if day.weekday() < 5 and day not in closed]
        for venue, (opens, closes) in hours.items():
            early = _venue_early_closes(venue, opens, closes, first, last)
            calendars[venue] = session_calendar(sessions, opens, closes, first, last, early_closes=early)
    for venue, (opens, closes, factory) in INTL_VENUES.items():
        span = _library_sessions(factory, first, last)
        if span is not None:  # without a span the venue stays unsupported
            calendars[venue] = session_calendar(
                span[0], opens, closes, span[1], span[2], *LUNCH_BREAKS.get(venue, ()),
                early_closes=_early_closes(span, opens, closes),
            )
    return calendars


def _early_closes(span: tuple | None, opens: time, closes: time) -> dict[date, time]:
    """Early closes of a ``_library_sessions`` result that lie inside the regular hours.

    :param span: Result of ``_library_sessions``, or ``None``.
    :param opens: Regular opening time the app uses for the venue.
    :param closes: Regular closing time the app uses for the venue.
    :return: Closing time per shortened day; dates the library does not know are absent.
    """
    return {} if span is None else {day: close for day, close in span[3] if opens < close < closes}


def _venue_early_closes(venue: str, opens: time, closes: time, first: date, last: date) -> dict[date, time]:
    """Early closes for a venue whose sessions this module computes itself.

    :return: Empty for a venue without an entry in ``EARLY_CLOSE_SOURCES``.
    """
    factory = EARLY_CLOSE_SOURCES.get(venue)
    return _early_closes(None if factory is None else _library_sessions(factory, first, last), opens, closes)


@lru_cache(maxsize=64)
def _library_sessions(
    factory: type, first: date, last: date
) -> tuple[frozenset[date], date, date, tuple[tuple[date, time], ...]] | None:
    """Regular sessions of one ``exchange_calendars`` exchange calendar class.

    The span is clipped to the years the library has holidays recorded for, so a
    calendar never claims sessions it cannot know (price periods outside the span
    become "calendar_incomplete"). Cached because some calendars are slow to build.

    :param factory: exchange_calendars class, e.g. from ``INTL_VENUES``.
    :param first: First requested exchange-local date.
    :param last: Last requested exchange-local date.
    :return: Session dates, the first and last date the set is complete for and the
        exchange-local closing time of each shortened day, or ``None`` if the library
        covers no part of the requested span.
    """
    bound_min, bound_max = factory.bound_min(), factory.bound_max()
    span_first = max(first, bound_min.date()) if bound_min is not None else first
    span_last = min(last, bound_max.date()) if bound_max is not None else last
    if span_last < span_first:
        return None
    calendar = factory(start=span_first.isoformat(), end=span_last.isoformat())
    early = tuple(
        (day.date(), calendar.session_close(day).tz_convert(calendar.tz).time())
        for day in calendar.early_closes
    )
    return frozenset(day.date() for day in calendar.sessions), span_first, span_last, early


# Supported depot venues and their required currency: German EUR and US USD listings.
DEPOT_VENUES = {
    **{venue: "EUR" for venue in VENUE_HOURS},
    **dict.fromkeys(US_VENUE_HOURS, "USD"),
}
_USD_EUR_PAIR = VerifiedFxPair(
    QuoteUnit("USD", Decimal(1)),
    QuoteUnit("EUR", Decimal(1)),
    ProviderMapping("yfinance", "USDEUR=X"),
    "CCY",
)


def build_local_coordinator(
    config: AppConfig,
    session=None,
    *,
    provider_wrapper: Callable[[MarketDataProvider], MarketDataProvider] | None = None,
    source: JournalSource | None = None,
    stored_closes: StoredCloses | None = None,
) -> PortfolioRefreshCoordinator:
    """Local mode: reuse a read-only session or load the configured key file.

    :param config: Application runtime configuration.
    :param session: Optional shared read-only Google Sheets session.
    :param provider_wrapper: Optional wrapper around the market data provider.
    :param source: Optional pre-built journal source shared within one run.
    :param stored_closes: Completed provider closes for journal database valuation gaps.
    :return: Configured ``PortfolioRefreshCoordinator``.
    """
    if source is None:
        source = build_journal_source(config.source, DEPOT_VENUES, session=session)
    return _coordinator(
        config, source, provider_wrapper=provider_wrapper,
        stored_closes=(stored_closes or {}) if config.source.kind is SourceKind.JOURNAL_DB else None,
    )


def build_production_coordinator(
    config: AppConfig, service_account: object
) -> PortfolioRefreshCoordinator:
    """Production: ``[sheets_service_account]`` from the server secrets.

    Listings come from the Sheet tab Instrumente (ADR 0012); ``[[listing]]``
    secrets are no longer read.
    """
    from portfolio_dashboard.sheets_session import build_readonly_session_from_info

    session = build_readonly_session_from_info(service_account)
    return _coordinator(config, SheetsJournalSource(config.source, session, DEPOT_VENUES))


def _coordinator(
    config: AppConfig,
    source: JournalSource,
    *,
    provider_wrapper: Callable[[MarketDataProvider], MarketDataProvider] | None = None,
    stored_closes: StoredCloses | None = None,
) -> PortfolioRefreshCoordinator:
    """Holdings, cost basis and verified listings from one journal read."""
    journal: JournalReadResult | None = None

    def current_listings() -> tuple[VerifiedListing, ...]:
        """Verified listings of the latest good read."""
        return journal.listings if journal is not None else ()

    def read_holdings(attempted_at):
        nonlocal journal
        result = source.read_journal(attempted_at)
        if result.snapshot.status is not SnapshotStatus.FAILED:
            # Listings and journal always belong to the holdings they were read with.
            journal = result
        return result.snapshot

    def read_selection(attempted_at):
        # A catalog read must not replace the registry of the cached holdings.
        result = source.read_journal(attempted_at)
        if result.snapshot.status is SnapshotStatus.FAILED:
            return result.snapshot, {}
        mappings = {}
        for position in result.snapshot.positions:
            listing = resolve_listing(position.instrument, result.listings)
            if listing is not None:
                mappings[position.source_row] = listing
        return result.snapshot, mappings

    def resolve_provider_listing(instrument):
        return resolve_listing(instrument, current_listings())

    provider = YFinanceProvider((), listing_resolver=resolve_provider_listing)
    if provider_wrapper is not None:
        provider = provider_wrapper(provider)
    return PortfolioRefreshCoordinator(
        read_holdings,
        QuoteCache(provider, config.ttls),
        listings=current_listings,
        journal=lambda: journal,
        selection_reader=read_selection,
        fx_pairs={"USD": _USD_EUR_PAIR},
        calendars=venue_calendars(date.today()),
        stored_closes=stored_closes,
    )
