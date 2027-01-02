"""Atomic refresh coordinator for holdings, quotes, FX and period histories (M5-04).

Connects read-only Sheet imports and cached market data into a single atomic
``DashboardBundle``. If a refresh fails after a prior success, the complete
previous bundle is retained with its age so mixed half-finished states never
appear. Without a prior valid state, failures report "Daten nicht verfügbar".
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from portfolio_dashboard.instruments import VerifiedListing, resolve_listing
from portfolio_dashboard.market_data import (
    PriceHistory,
    PriceObservation,
    VerifiedFxPair,
)
from portfolio_dashboard.models import (
    DataWarning,
    Instrument,
    PortfolioSnapshot,
    Position,
    PositionActivity,
    SnapshotStatus,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_gaps import (
    JOURNAL_PRICE_NOTE,
    StoredCloses,
    choose_journal_price,
)
from portfolio_dashboard.price_periods import (
    PeriodReturn,
    PricePeriod,
    SessionCalendar,
    price_period_returns,
)
from portfolio_dashboard.quote_cache import (
    QuoteCache,
    choose_valuation,
    supports_period_return,
)
from portfolio_dashboard.returns import PortfolioReturns, portfolio_returns
from portfolio_dashboard.technicals import (
    TechnicalSignals,
    daily_sma200,
    experimental_bottom_candidate,
    high_52w_distance,
    momentum_12_1,
    technical_signals,
    unavailable_signals,
)

if TYPE_CHECKING:
    from portfolio_dashboard.sheets_adapter import JournalReadResult, SheetsReadResult
from portfolio_dashboard.treemap import (
    SHEET_UNKNOWN_QUOTE_STATUS,
    Performance,
    performance_from_period,
)
from portfolio_dashboard.valuations import (
    FxRate,
    PortfolioValuation,
    ValuationGroup,
    value_portfolio,
)
from portfolio_dashboard.watchlist_sheet import EXCHANGES

PERIOD_KEY_TO_ENUM = {
    "Heute": PricePeriod.TODAY,
    "Woche": PricePeriod.WEEK,
    "Monat": PricePeriod.MONTH,
    "Jahr": PricePeriod.YEAR,
}
DATA_UNAVAILABLE_TEXT = "Daten nicht verfügbar"
# Period performances, period reasons and the technical signals of one group.
PeriodResults = tuple[dict[str, Performance], dict[str, str | None], TechnicalSignals]


def _missing_periods(reason: str) -> PeriodResults:
    return ({p: Performance(None) for p in PERIOD_KEY_TO_ENUM},
            {p: reason for p in PERIOD_KEY_TO_ENUM},
            unavailable_signals(reason))


def _listing_technicals(
    history, results: Mapping[PricePeriod, PeriodReturn], calendar: SessionCalendar
) -> TechnicalSignals:
    """Technical signals from the already loaded history; no extra provider call.

    The series ends with the price of the first period that has one (today when
    the quote is current, otherwise the last completed close): closes of earlier
    calendar sessions, then that price on its session date.
    """
    currency = history.unit.currency if history.unit is not None else None
    current = next(
        (result for result in results.values() if result.current_price is not None),
        results[PricePeriod.TODAY],
    )
    if current.current_price is None or current.current_date is None:
        return unavailable_signals(current.reason or "history_unavailable", currency)
    closes = [
        point.close
        for point in sorted(history.points, key=lambda point: point.session_date)
        if point.session_date < current.current_date
        and point.session_date in calendar.sessions
    ]
    return technical_signals((*closes, current.current_price), currency)


def _listing_period_results(
    listing: VerifiedListing, quote_obs: PriceObservation | None,
    calendars: Mapping[str, SessionCalendar], cache: QuoteCache,
    now: datetime, *, refresh: bool,
) -> PeriodResults:
    """Evaluate quote and history from exactly one verified listing."""
    if quote_obs is None or quote_obs.valuation.status is not ValueStatus.AVAILABLE:
        return _missing_periods("quote_unavailable")
    venue = listing.instrument.trading_venue or "DEFAULT"
    calendar = calendars.get(venue) or calendars.get("DEFAULT")
    if calendar is None:
        return _missing_periods("calendar_incomplete")
    history = cache.history(listing.instrument, calendar.first_day, calendar.last_day,
                            refresh=refresh, sessions=calendar)
    exchange = EXCHANGES.get(venue)
    # Session dates and "today" would be read on the wrong clock.
    if exchange and history.exchange_timezone and history.exchange_timezone != exchange[0]:
        return _missing_periods("exchange_timezone_mismatch")
    results = price_period_returns(history, quote_obs, calendar, now)
    perfs, reasons = {}, {}
    for label, period in PERIOD_KEY_TO_ENUM.items():
        result = results[period]
        perfs[label] = replace(performance_from_period(result), warnings=history.warnings)
        reasons[label] = result.reason
    technicals = _listing_technicals(history, results, calendar)
    high_52w = high_52w_distance(history, calendar, now)
    return perfs, reasons, replace(
        technicals,
        daily_sma200=daily_sma200(history, calendar, now),
        momentum_12_1=momentum_12_1(history, calendar, now),
        high_52w=high_52w,
        high_distance_percent=high_52w.percent,
        high_reason=high_52w.reason,
        bottom_candidate=experimental_bottom_candidate(history, calendar, now),
    )


def format_snapshot_age(attempted_at: datetime, now: datetime) -> str:
    """Format the elapsed time between a snapshot timestamp and ``now`` in German.

    :param attempted_at: Timezone-aware timestamp of the snapshot.
    :param now: Timezone-aware reference clock time.
    :return: Human-readable German age string (e.g. ``"vor 5 Min."``).
    """
    delta_seconds = max(0, int((now - attempted_at).total_seconds()))
    if delta_seconds < 60:
        return f"vor {delta_seconds} Sek."
    minutes = delta_seconds // 60
    if minutes < 60:
        return f"vor {minutes} Min."
    hours, rem_minutes = divmod(minutes, 60)
    if hours < 24:
        if rem_minutes:
            return f"vor {hours} Std. {rem_minutes} Min."
        return f"vor {hours} Std."
    days = hours // 24
    return f"vor {days} Tag(en)"


def _format_timestamp(stamp: datetime) -> str:
    """Format an aware timestamp in standard German dashboard notation.

    :param stamp: Timezone-aware datetime.
    :return: Formatted timestamp string.
    """
    return stamp.strftime("%d.%m.%Y, %H:%M %Z")


@dataclass(frozen=True, slots=True)
class DashboardBundle:
    """Self-consistent, atomically swapped state for the dashboard UI."""

    available: bool
    snapshot: PortfolioSnapshot
    valuation: PortfolioValuation
    returns: PortfolioReturns
    course_performances: Mapping[str, tuple[Performance, ...]]
    period_reasons: Mapping[str, tuple[str | None, ...]]
    last_attempt_at: datetime
    using_cached_stand: bool = False
    status_message: str | None = None
    # Aligned with ``valuation.groups`` like the course performances.
    technical_signals: tuple[TechnicalSignals, ...] = ()

    def performances_for(self, view: str, period: str) -> tuple[Performance, ...]:
        """Return group-aligned performances for the active view and period.

        :param view: Active view name (course or personal view).
        :param period: Active course period name.
        :return: Tuple of Performance objects aligned with ``valuation.groups``.
        """
        if view == "Meine Entwicklung":
            return tuple(
                Performance(group.return_percent) for group in self.returns.groups
            )
        return self.course_performances.get(
            period, (Performance(None),) * len(self.valuation.groups)
        )

    def reasons_for(self, view: str, period: str) -> tuple[str | None, ...]:
        """Return group-aligned period reason codes for the active view and period.

        :param view: Active view name.
        :param period: Active course period name.
        :return: Tuple of optional reason codes aligned with ``valuation.groups``.
        """
        if view == "Meine Entwicklung":
            return (None,) * len(self.valuation.groups)
        return self.period_reasons.get(
            period, (None,) * len(self.valuation.groups)
        )

    def age_label(self, now: datetime | None = None) -> str:
        """Build a German timestamp and age description for the active snapshot.

        :param now: Optional current clock timestamp; defaults to ``last_attempt_at``.
        :return: Formatted timestamp and age string.
        """
        ref = now if now is not None else self.last_attempt_at
        stamp_text = _format_timestamp(self.snapshot.attempted_at)
        age_text = format_snapshot_age(self.snapshot.attempted_at, ref)
        return f"{stamp_text} (Alter: {age_text})"


def _ensure_sheet_unknown_warning(position: Position) -> Position:
    """Ensure manual Sheet valuations without quote time carry the required warning.

    :param position: Imported Position to inspect.
    :return: Position with ``sheet_value_quote_time_unknown`` warning if applicable.
    """
    quote = position.valuation
    if (
        quote is None
        or quote.status is not ValueStatus.AVAILABLE
        or quote.provenance.source is not ValuationSource.SHEET
        or quote.provenance.observed_at is not None
    ):
        return position
    if any(w.code == "sheet_value_quote_time_unknown" for w in quote.warnings):
        return position
    warning = DataWarning(
        "sheet_value_quote_time_unknown", SHEET_UNKNOWN_QUOTE_STATUS
    )
    return replace(
        position,
        valuation=replace(quote, warnings=quote.warnings + (warning,)),
    )


def _group_period_results(
    group: ValuationGroup,
    listings: tuple[VerifiedListing, ...],
    quote_map: Mapping[Instrument, PriceObservation],
    calendars: Mapping[str, SessionCalendar],
    cache: QuoteCache,
    now: datetime,
    *,
    refresh: bool,
    prepared_periods: Mapping[Instrument, PeriodResults] | None = None,
) -> PeriodResults:
    """Compute course performances and reason codes across all four periods for a group.

    :param group: Valuation group to evaluate.
    :param listings: Verified instrument listings.
    :param quote_map: Bundled quote observations keyed by listing instrument.
    :param calendars: Exchange session calendars keyed by trading venue or ``"DEFAULT"``.
    :param cache: QuoteCache used for history lookups.
    :param now: Aware evaluation timestamp.
    :param refresh: Whether to bypass history cache TTL.
    :return: Tuple of (period->Performance dict, period->reason dict, technical signals).
    """
    active = [
        m
        for m in group.members
        if m.position.activity is PositionActivity.ACTIVE
    ]
    if not active:
        return _missing_periods("inactive")

    first = active[0].position
    listing = resolve_listing(first.instrument, listings)
    valued = [m for m in active if m.amount_eur is not None]

    if listing is None or listing.instrument.provider_mapping is None:
        return _missing_periods("unverified_instrument")

    quote_obs = quote_map.get(listing.instrument)
    if quote_obs is None or quote_obs.valuation.status is not ValueStatus.AVAILABLE:
        return _missing_periods("quote_unavailable")

    if not valued:
        return _missing_periods("unavailable_value")

    if any(warning.code == JOURNAL_PRICE_NOTE for member in valued for warning in member.warnings):
        return _missing_periods("journal_price_fallback")

    if any(
        m.position.valuation is None
        or not supports_period_return(m.position.valuation)
        for m in valued
    ):
        return _missing_periods("sheet_fallback")

    if prepared_periods is not None and listing.instrument in prepared_periods:
        return prepared_periods[listing.instrument]
    return _listing_period_results(listing, quote_obs, calendars, cache, now, refresh=refresh)


class PortfolioRefreshCoordinator:
    """Coordinate atomic holdings and market-data refreshes with fallback retention."""

    def __init__(
        self,
        read_holdings: Callable[[datetime], SheetsReadResult | JournalReadResult | PortfolioSnapshot],
        cache: QuoteCache,
        *,
        listings: tuple[VerifiedListing, ...] | Callable[[], tuple[VerifiedListing, ...]] = (),
        selection_reader: Callable[[datetime], tuple[PortfolioSnapshot, Mapping[int, VerifiedListing]]] | None = None,
        fx_pairs: Mapping[str, VerifiedFxPair] | None = None,
        calendars: Mapping[str, SessionCalendar] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        journal: Callable[[], JournalReadResult | None] = lambda: None,
        stored_closes: StoredCloses | None = None,
    ) -> None:
        """Initialize the refresh coordinator.

        :param read_holdings: Read-only callable taking ``attempted_at`` and returning
            a ``JournalReadResult``, ``SheetsReadResult`` or ``PortfolioSnapshot``.
        :param cache: ``QuoteCache`` instance managing TTL and provider backoff.
        :param listings: Verified instrument listings registry, or a callable returning
            the registry read together with the latest holdings.
        :param selection_reader: Isolated Sheet reader for company selection; does not mutate quote mappings.
        :param fx_pairs: Optional mapping of foreign currency code to ``VerifiedFxPair``.
        :param calendars: Optional mapping of trading venue to ``SessionCalendar``.
        :param clock: Injectable timezone-aware clock callable.
        :param journal: Callable returning the journal read together with the latest holdings.
        :param stored_closes: Journal database price substitutes. None selects Sheet behavior.
        """
        self._journal_source = journal
        self._stored_closes = stored_closes
        self._selection_reader = selection_reader
        self._read_holdings = read_holdings
        self._cache = cache
        self._listings_source = listings if callable(listings) else (lambda: listings)
        self._listings = self._listings_source()
        self._fx_pairs = dict(fx_pairs) if fx_pairs is not None else {}
        self._calendars = dict(calendars) if calendars is not None else {}
        self._clock = clock
        self._last_bundle: DashboardBundle | None = None

    @property
    def listings(self) -> tuple[VerifiedListing, ...]:
        """The verified listing registry belonging to the latest holdings read."""
        return self._listings_source()

    @property
    def journal(self) -> JournalReadResult | None:
        """The journal behind the latest holdings, or None before the first good read."""
        return self._journal_source()

    def price_histories(self) -> dict[Instrument, PriceHistory]:
        """Expose the checked data already loaded for the current depot."""
        return self._cache.price_histories()

    @property
    def last_bundle(self) -> DashboardBundle | None:
        """Return the last successfully assembled atomic bundle, if any.

        :return: Last valid ``DashboardBundle`` or ``None``.
        """
        return self._last_bundle

    def _fetch_snapshot(self, attempted_at: datetime) -> PortfolioSnapshot:
        """Invoke the read-only holdings loader and unwrap ``SheetsReadResult``.

        :param attempted_at: Aware attempt timestamp.
        :return: Imported ``PortfolioSnapshot``.
        """
        try:
            try:
                result = self._read_holdings(attempted_at=attempted_at)
            except TypeError:
                result = self._read_holdings(attempted_at)
        except Exception:
            return PortfolioSnapshot(
                attempted_at,
                SnapshotStatus.FAILED,
                warnings=(
                    DataWarning(
                        "sheet_transport_error",
                        "Sheet read could not be completed.",
                    ),
                ),
            )
        if isinstance(result, PortfolioSnapshot):
            return result
        from portfolio_dashboard.sheets_adapter import (
            JournalReadResult,
            SheetsReadResult,
        )

        if isinstance(result, (SheetsReadResult, JournalReadResult)):
            return result.snapshot
        return result

    def read_selection(self) -> tuple[PortfolioSnapshot, Mapping[int, VerifiedListing]]:
        """Read mapped Sheet identities without fetching quotes or changing bundles."""
        if self._selection_reader is not None:
            return self._selection_reader(self._clock())
        snapshot = self._fetch_snapshot(self._clock())
        self._listings = self._listings_source()
        mappings = {}
        for position in snapshot.positions:
            listing = resolve_listing(position.instrument, self._listings)
            if listing is not None and listing.instrument.provider_mapping is None:
                listing = None
            if listing is not None:
                mappings[position.source_row] = listing
        return snapshot, mappings

    def _fallback_or_unavailable(
        self, now: datetime, failed_snapshot: PortfolioSnapshot | None = None
    ) -> DashboardBundle:
        """Return the atomic previous bundle with age or an unavailable bundle.

        :param now: Current aware timestamp of the failed attempt.
        :param failed_snapshot: Optional failed snapshot carrying error warnings.
        :return: Preserved previous ``DashboardBundle`` or unavailable bundle.
        """
        if self._last_bundle is not None:
            age = format_snapshot_age(self._last_bundle.snapshot.attempted_at, now)
            stamp = _format_timestamp(self._last_bundle.snapshot.attempted_at)
            msg = (
                f"Aktualisierung fehlgeschlagen – vorhandener Stand vom {stamp} "
                f"(Alter: {age}) bleibt unverändert erhalten."
            )
            return replace(
                self._last_bundle,
                last_attempt_at=now,
                using_cached_stand=True,
                status_message=msg,
            )

        snap = (
            failed_snapshot
            if failed_snapshot is not None
            else PortfolioSnapshot(
                now,
                SnapshotStatus.FAILED,
                warnings=(
                    DataWarning(
                        "data_unavailable",
                        "Kein gültiger Datenstand verfügbar.",
                    ),
                ),
            )
        )
        empty_val = value_portfolio(snap, self._listings)
        empty_ret = portfolio_returns(empty_val)
        return DashboardBundle(
            available=False,
            snapshot=snap,
            valuation=empty_val,
            returns=empty_ret,
            course_performances={p: () for p in PERIOD_KEY_TO_ENUM},
            period_reasons={p: () for p in PERIOD_KEY_TO_ENUM},
            last_attempt_at=now,
            using_cached_stand=False,
            status_message=(
                f"{DATA_UNAVAILABLE_TEXT}: Bestandsdaten konnten nicht geladen werden "
                "und es liegt kein vorheriger Stand vor."
            ),
        )

    def load(self, *, refresh: bool = False) -> DashboardBundle:
        """Load or refresh holdings and market data, swapping the bundle atomically.

        :param refresh: If True, bypass cache TTLs while respecting provider backoff.
        :return: Atomically consistent ``DashboardBundle``.
        """
        now = self._clock()
        try:
            raw_snapshot = self._cache.holdings(
                lambda: self._fetch_snapshot(now), refresh=refresh
            )
        except Exception:
            return self._fallback_or_unavailable(now)

        if raw_snapshot is None or raw_snapshot.status is SnapshotStatus.FAILED:
            return self._fallback_or_unavailable(now, raw_snapshot)

        if (
            any(w.code == "cached_holdings_snapshot" for w in raw_snapshot.warnings)
            and self._last_bundle is not None
        ):
            return self._fallback_or_unavailable(now, raw_snapshot)

        self._listings = self._listings_source()
        try:
            mapped_instruments: list[Instrument] = []
            seen_instruments: set[Instrument] = set()
            for pos in raw_snapshot.positions:
                if pos.activity is not PositionActivity.ACTIVE:
                    continue
                listing = resolve_listing(pos.instrument, self._listings)
                if (
                    listing is not None
                    and listing.instrument.provider_mapping is not None
                    and listing.instrument not in seen_instruments
                ):
                    seen_instruments.add(listing.instrument)
                    mapped_instruments.append(listing.instrument)

            quote_map = self._cache.quotes(mapped_instruments, refresh=refresh)
            # Verified identities without provider coverage stay in the registry so
            # their partial holdings still group; selected listings replace by key.
            active_listings: dict[tuple[str, str], VerifiedListing] = {
                (listing.instrument.instrument_id, listing.instrument.trading_venue): listing
                for listing in self._listings
                if listing.instrument.provider_mapping is None
            }

            enriched_positions: list[Position] = []
            needed_currencies: set[str] = set()
            for pos in raw_snapshot.positions:
                if pos.activity is not PositionActivity.ACTIVE:
                    enriched_positions.append(pos)
                    continue
                if self._stored_closes is not None and pos.valuation is not None:
                    # The shared import's Sheet price warnings describe the input candidate only.
                    pos = replace(pos, warnings=tuple(w for w in pos.warnings if w not in pos.valuation.warnings))
                listing = resolve_listing(pos.instrument, self._listings)
                if listing is not None and listing.instrument.provider_mapping is None:
                    listing = None
                if (
                    listing is not None
                    and listing.instrument.provider_mapping is not None
                ):
                    obs = quote_map[listing.instrument]
                    chosen = obs.valuation
                    if obs.valuation.status is not ValueStatus.AVAILABLE:
                        if self._stored_closes is None:
                            chosen = choose_valuation(obs.valuation, pos.valuation)
                        else:
                            chosen = choose_journal_price(
                                pos.valuation, obs.valuation, listing.instrument, self._stored_closes, now,
                            )
                        chosen = replace(
                            chosen,
                            warnings=chosen.warnings + (
                                DataWarning("quote_fetch_failed", "Kursabruf fehlgeschlagen"),
                            ),
                        )
                    updated_inst = (
                        replace(pos.instrument,
                                instrument_id=listing.instrument.instrument_id,
                                trading_venue=listing.instrument.trading_venue,
                                quote_unit=listing.instrument.quote_unit,
                                provider_mapping=listing.instrument.provider_mapping)
                    )
                    updated_pos = replace(pos, instrument=updated_inst, valuation=chosen)
                    active_listings[(listing.instrument.instrument_id,
                                     listing.instrument.trading_venue)] = listing
                else:
                    if self._stored_closes is None:
                        updated_pos = _ensure_sheet_unknown_warning(pos)
                    else:
                        updated_pos = replace(pos, valuation=choose_journal_price(
                            pos.valuation, None, pos.instrument, {}, now,
                        ))
                    updated_pos = replace(
                        updated_pos,
                        warnings=updated_pos.warnings + (
                            DataWarning("missing_quote_mapping", "Keine Kurszuordnung"),
                        ),
                    )

                enriched_positions.append(updated_pos)
                if (
                    updated_pos.valuation is not None
                    and updated_pos.valuation.status is ValueStatus.AVAILABLE
                    and updated_pos.valuation.unit is not None
                    and updated_pos.valuation.unit.currency != "EUR"
                ):
                    needed_currencies.add(updated_pos.valuation.unit.currency)

            fx_rates: dict[str, FxRate] = {}
            for currency in sorted(needed_currencies):
                pair = self._fx_pairs.get(currency)
                if pair is None:
                    continue
                fx_obs = self._cache.fx(pair, refresh=refresh)
                if (
                    fx_obs.status is ValueStatus.AVAILABLE
                    and fx_obs.rate is not None
                    and fx_obs.rate.is_finite()
                    and fx_obs.rate > Decimal(0)
                ):
                    fx_rates[currency] = FxRate(
                        pair.base_unit.currency,
                        pair.quote_unit.currency,
                        fx_obs.rate,
                        fx_obs.provenance,
                        fx_obs.warnings,
                    )

            for idx, (raw_pos, updated_pos) in enumerate(
                zip(raw_snapshot.positions, enriched_positions, strict=True)
            ):
                if updated_pos.activity is not PositionActivity.ACTIVE:
                    continue
                chosen = updated_pos.valuation
                if (
                    chosen is None
                    or chosen.status is not ValueStatus.AVAILABLE
                    or chosen.unit is None
                    or chosen.unit.currency == "EUR"
                ):
                    continue
                currency = chosen.unit.currency
                rate = fx_rates.get(currency)
                if (
                    rate is not None
                    and (rate.base_currency, rate.quote_currency) == (currency, "EUR")
                ):
                    continue
                missing_chosen = replace(chosen, price=None, status=ValueStatus.MISSING)
                if self._stored_closes is not None:
                    missing_chosen = replace(missing_chosen, warnings=(
                        *(w for w in chosen.warnings if w.code != JOURNAL_PRICE_NOTE),
                        DataWarning("missing_fx_rate", "Wechselkurs fehlt"),
                    ))
                    enriched_positions[idx] = replace(
                        updated_pos,
                        valuation=choose_journal_price(
                            raw_pos.valuation, missing_chosen, updated_pos.instrument, {}, now,
                        ),
                    )
                    continue
                fallback = choose_valuation(missing_chosen, raw_pos.valuation)
                if fallback is not missing_chosen:
                    enriched_positions[idx] = replace(
                        updated_pos,
                        valuation=replace(
                            fallback,
                            warnings=fallback.warnings + (
                                DataWarning("missing_fx_rate", "Wechselkurs fehlt"),
                            ),
                        ),
                    )

            enriched_snapshot = replace(
                raw_snapshot, positions=tuple(enriched_positions)
            )
            valuation = value_portfolio(
                enriched_snapshot, tuple(active_listings.values()), fx_rates
            )
            returns = portfolio_returns(valuation)

            course_perfs: dict[str, list[Performance]] = {
                p: [] for p in PERIOD_KEY_TO_ENUM
            }
            period_reasons: dict[str, list[str | None]] = {
                p: [] for p in PERIOD_KEY_TO_ENUM
            }
            technicals: list[TechnicalSignals] = []

            for group in valuation.groups:
                g_perfs, g_reasons, g_technicals = _group_period_results(
                    group,
                    tuple(active_listings.values()),
                    quote_map,
                    self._calendars,
                    self._cache,
                    now,
                    refresh=refresh,
                )
                for label in PERIOD_KEY_TO_ENUM:
                    course_perfs[label].append(g_perfs[label])
                    period_reasons[label].append(g_reasons[label])
                technicals.append(g_technicals)

            status_msg = None
            if refresh:
                status_msg = (
                    f"Daten erfolgreich aktualisiert ({_format_timestamp(now)})."
                )

            bundle = DashboardBundle(
                available=True,
                snapshot=enriched_snapshot,
                valuation=valuation,
                returns=returns,
                course_performances={
                    k: tuple(v) for k, v in course_perfs.items()
                },
                period_reasons={
                    k: tuple(v) for k, v in period_reasons.items()
                },
                last_attempt_at=now,
                using_cached_stand=False,
                status_message=status_msg,
                technical_signals=tuple(technicals),
            )
        except Exception:
            return self._fallback_or_unavailable(now)

        self._last_bundle = bundle
        return bundle
