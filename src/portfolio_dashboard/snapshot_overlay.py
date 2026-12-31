"""Pure live-quote overlay helpers for daily snapshot bundles.

Applies precomputed live payloads for Depot, Watchlist and Märkte onto decoded
daily bundles without performing file, network, provider, or UI access.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from portfolio_dashboard.backend.codec import decode
from portfolio_dashboard.backend.markets import (
    GroupBreadth,
    MarketBundle,
    MarketGroup,
    group_breadth,
)
from portfolio_dashboard.market_overview import period_curve
from portfolio_dashboard.models import (
    DataWarning,
    PositionActivity,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import price_change_percent
from portfolio_dashboard.refresh import DashboardBundle, format_snapshot_age
from portfolio_dashboard.treemap import Performance
from portfolio_dashboard.valuations import EurValuationStatus, ValuationGroup
from portfolio_dashboard.watchlist_quotes import (
    PERIODS,
    WatchlistBundle,
    WatchlistEntry,
    WatchlistEntryStatus,
    WatchlistOrigin,
    WatchlistPeriodValue,
)


@dataclass(frozen=True, slots=True)
class LiveOverlayResult:
    """Result of applying optional live overlays onto decoded daily bundles."""

    depot: DashboardBundle
    watchlist: WatchlistBundle | None
    markets: MarketBundle | None
    applied: tuple[str, ...]
    retry_needed: bool


def is_live_overlay_active(
    daily_generated_at: datetime,
    daily_core_sha256: str | None,
    live_generated_at: datetime,
    live_core_sha256: str | None,
) -> bool:
    """Return whether a live manifest is newer than and bound to the loaded core.

    Live rows carry only row numbers, which another core can assign to different
    listings, so both recency and exact ``core_sha256`` equality are required.

    :param daily_generated_at: Generation timestamp of the daily manifest.
    :param daily_core_sha256: SHA-256 hex digest of the loaded daily core file.
    :param live_generated_at: Generation timestamp of the live manifest.
    :param live_core_sha256: Core SHA-256 digest declared by the live manifest.
    :return: True when the live overlay may be applied to the daily bundles.
    """
    return (
        live_generated_at > daily_generated_at
        and bool(daily_core_sha256)
        and live_core_sha256 == daily_core_sha256
    )


def apply_live_overlays(
    depot: DashboardBundle,
    watchlist: WatchlistBundle | None,
    markets: MarketBundle | None,
    payloads: Mapping[str, object | None],
    live_at: datetime,
    *,
    expected_areas: Collection[str] = (),
) -> LiveOverlayResult:
    """Apply decoded live payloads for Depot, Watchlist and Märkte without I/O.

    :param depot: Daily Depot bundle.
    :param watchlist: Daily Watchlist bundle, or ``None`` if absent.
    :param markets: Daily Märkte bundle, or ``None`` if absent.
    :param payloads: Mapping from area name to decoded live payload (or ``None``).
    :param live_at: Generation timestamp of the live manifest.
    :param expected_areas: Area names listed in the live manifest for retry tracking.
    :return: Updated bundles, applied area names, and whether any expected area failed.
    """
    live_depot = _overlay_depot(depot, payloads.get("depot"), live_at)
    live_watchlist = (
        watchlist
        if watchlist is None
        else _overlay_watchlist(watchlist, payloads.get("watchlist"), live_at)
    )
    live_markets = (
        markets
        if markets is None
        else _overlay_markets(markets, payloads.get("markets"), live_at)
    )
    applied = tuple(
        area
        for area, before, after in (
            ("depot", depot, live_depot),
            ("watchlist", watchlist, live_watchlist),
            ("markets", markets, live_markets),
        )
        if after is not before
    )
    retry_needed = any(
        area in expected_areas and before is not None and area not in applied
        for area, before in (("depot", depot), ("watchlist", watchlist), ("markets", markets))
    )
    return LiveOverlayResult(live_depot, live_watchlist, live_markets, applied, retry_needed)


def _overlay_depot(
    daily: DashboardBundle, live_payload: object, live_at: datetime
) -> DashboardBundle:
    """Apply precomputed live depot valuations and Today returns without recalculating."""
    if not isinstance(live_payload, dict):
        return daily
    try:
        total_eur = decode(Decimal | None, live_payload.get("total_eur"))
        raw_positions = live_payload.get("positions", ())
        raw_groups = live_payload.get("groups", ())
        if not isinstance(raw_positions, list) or not isinstance(raw_groups, list):
            return daily
        pos_updates: dict[int, dict[str, Any]] = {}
        for item in raw_positions:
            if not isinstance(item, dict) or type(item.get("source_row")) is not int:
                return daily
            pos_updates[item["source_row"]] = item
        group_updates: dict[tuple[int, ...], dict[str, Any]] = {}
        for item in raw_groups:
            if not isinstance(item, dict) or not isinstance(item.get("source_rows"), list):
                return daily
            rows_key = tuple(sorted(item["source_rows"]))
            group_updates[rows_key] = item

        updated_positions = []
        updated_pos_vals = []
        by_row = {}
        for pv in daily.valuation.positions:
            row = pv.position.source_row
            live_row = pos_updates.get(row)
            if live_row is None:
                updated_positions.append(pv.position)
                updated_pos_vals.append(pv)
                by_row[row] = pv
                continue
            source = live_row.get("source")
            position = pv.position
            if source in ("live", "cached_live"):
                price = decode(Decimal | None, live_row.get("price"))
                unit = decode(QuoteUnit | None, live_row.get("unit"))
                observed_at = decode(datetime | None, live_row.get("observed_at"))
                if price is not None and unit is not None:
                    prov_source = (
                        ValuationSource.CACHED_PROVIDER
                        if source == "cached_live"
                        else ValuationSource.PROVIDER
                    )
                    provenance = Provenance(
                        prov_source,
                        observed_at or live_at,
                        observed_at=observed_at,
                        provider="yfinance",
                    )
                    warnings = ()
                    if live_row.get("quote_reason") == "quote_fetch_failed":
                        warnings = (DataWarning("quote_fetch_failed", "Kursabruf fehlgeschlagen"),)
                    position = replace(
                        position,
                        valuation=Valuation(
                            price=price,
                            unit=unit,
                            status=ValueStatus.AVAILABLE,
                            provenance=provenance,
                            warnings=warnings,
                        ),
                    )
            amount_eur = decode(Decimal | None, live_row.get("amount_eur"))
            weight_fraction = decode(Decimal | None, live_row.get("weight_fraction"))
            val_status_raw = live_row.get("valuation_status")
            val_status = (
                EurValuationStatus(val_status_raw)
                if isinstance(val_status_raw, str)
                else pv.status
            )
            new_pv = replace(
                pv,
                position=position,
                amount_eur=amount_eur,
                weight_fraction=weight_fraction,
                status=val_status,
            )
            updated_positions.append(position)
            updated_pos_vals.append(new_pv)
            by_row[row] = new_pv

        daily_today_perfs = daily.course_performances.get(
            "Heute", (Performance(None),) * len(daily.valuation.groups)
        )
        daily_today_reasons = daily.period_reasons.get(
            "Heute", (None,) * len(daily.valuation.groups)
        )
        updated_groups = []
        today_perfs = []
        today_reasons = []
        for idx, group in enumerate(daily.valuation.groups):
            members = tuple(by_row[m.position.source_row] for m in group.members)
            rows_key = tuple(sorted(m.position.source_row for m in group.members))
            live_group = group_updates.get(rows_key)
            if live_group is None:
                updated_groups.append(replace(group, members=members))
                today_perfs.append(daily_today_perfs[idx])
                today_reasons.append(daily_today_reasons[idx])
                continue
            amount_eur = decode(Decimal | None, live_group.get("amount_eur"))
            weight_fraction = decode(Decimal | None, live_group.get("weight_fraction"))
            today = decode(Decimal | None, live_group.get("today"))
            today_reason = live_group.get("today_reason")
            first = next(
                (m for m in members if m.position.activity is PositionActivity.ACTIVE),
                members[0],
            )
            live_row = pos_updates.get(first.position.source_row, {})
            if live_row.get("source") == "daily":
                reference = daily_today_perfs[idx]
            else:
                # Files of the previous version have no reference date, which stays "n. v.".
                reference = Performance(None, decode(date | None, live_row.get("reference_date")))
            updated_groups.append(
                ValuationGroup(members, amount_eur, weight_fraction)
            )
            today_perfs.append(
                replace(reference, percent=today)
            )
            today_reasons.append(today_reason if isinstance(today_reason, str) else None)
    except (TypeError, ValueError, KeyError, IndexError, InvalidOperation, OverflowError):
        return daily

    new_snapshot = replace(
        daily.snapshot,
        attempted_at=live_at,
        positions=tuple(updated_positions),
    )
    new_valuation = replace(
        daily.valuation,
        snapshot=new_snapshot,
        positions=tuple(updated_pos_vals),
        groups=tuple(updated_groups),
        total_eur=total_eur,
    )
    return replace(
        daily,
        snapshot=new_snapshot,
        valuation=new_valuation,
        course_performances={**daily.course_performances, "Heute": tuple(today_perfs)},
        period_reasons={**daily.period_reasons, "Heute": tuple(today_reasons)},
        last_attempt_at=live_at,
    )


def _overlay_watchlist(
    daily: WatchlistBundle, live_payload: object, live_at: datetime
) -> WatchlistBundle:
    """Apply live price and Today fields to a decoded ``WatchlistBundle``."""
    if not isinstance(live_payload, list):
        return daily
    try:
        updates = {
            item["source_row"]: item
            for item in live_payload
            if isinstance(item, dict) and type(item.get("source_row")) is int
        }
        entries: list[WatchlistEntry] = []
        for entry in daily.entries:
            row = updates.get(entry.item.source_row)
            if row is None or row.get("source") not in ("live", "cached_live"):
                entries.append(entry)
                continue
            source = row["source"]
            cached = source == "cached_live"
            today = decode(Decimal | None, row.get("today"))
            raw_reason = row.get("today_reason")
            reason = raw_reason if isinstance(raw_reason, str) and raw_reason.strip() else None
            if today is None:
                new_today = WatchlistPeriodValue(
                    "Heute",
                    None,
                    WatchlistOrigin.NONE,
                    reason or "quote_unavailable",
                )
            else:
                new_today = WatchlistPeriodValue(
                    "Heute",
                    today,
                    WatchlistOrigin.CACHED_PROVIDER if cached else WatchlistOrigin.PROVIDER,
                    reason,
                    decode(date | None, row.get("reference_date")),
                )
            price = decode(Decimal | None, row.get("price"))
            unit = decode(QuoteUnit | None, row.get("unit"))
            observed_at = decode(datetime | None, row.get("observed_at"))
            current_date = decode(date | None, row.get("current_date"))
            price_origin = entry.price_origin
            if price is not None and unit is not None:
                price_origin = (
                    WatchlistOrigin.CACHED_PROVIDER if cached else WatchlistOrigin.PROVIDER
                )
            entries.append(
                replace(
                    entry,
                    status=WatchlistEntryStatus.CACHED if cached else WatchlistEntryStatus.LIVE,
                    periods=(new_today, *entry.periods[1:]),
                    price=price if price is not None else entry.price,
                    price_unit=unit if unit is not None else entry.price_unit,
                    price_origin=price_origin,
                    current_date=current_date or entry.current_date,
                    retrieved_at=observed_at or entry.retrieved_at,
                    age_text=format_snapshot_age(observed_at, live_at) if cached and observed_at else None,
                )
            )
    except (TypeError, ValueError, KeyError, InvalidOperation, OverflowError):
        return daily
    return replace(daily, entries=tuple(entries), last_attempt_at=live_at)


def _overlay_markets(
    daily: MarketBundle, live_payload: object, live_at: datetime
) -> MarketBundle:
    """Apply live market quotes to a decoded ``MarketBundle``.

    The live file carries price and Today. Week, month and year compare a live price with the
    stored close at the start of the period, and their breadth follows.

    :param daily: Market result of the daily run.
    :param live_payload: Decoded JSON of the live markets file.
    :param live_at: Generation time of the live file.
    :return: Updated bundle, or ``daily`` if the payload is unusable.
    """
    if not isinstance(live_payload, dict):
        return daily
    try:
        groups: dict[str, MarketGroup] = {}
        for name, group in daily.groups.items():
            raw_group = live_payload.get(name)
            if not isinstance(raw_group, dict) or not isinstance(raw_group.get("entries"), list):
                groups[name] = group
                continue
            by_symbol = {
                item["symbol"]: item
                for item in raw_group["entries"]
                if isinstance(item, dict) and isinstance(item.get("symbol"), str)
            }
            new_entries = []
            for entry in group.entries:
                row = by_symbol.get(entry.quote.item.symbol)
                if row is None or row.get("source") not in ("live", "cached_live"):
                    new_entries.append(entry)
                    continue
                price = decode(Decimal | None, row.get("price"))
                current_date = decode(date | None, row.get("current_date"))
                today = decode(Decimal | None, row.get("today"))
                raw_reason = row.get("today_reason")
                reason = raw_reason if isinstance(raw_reason, str) and raw_reason.strip() else None
                percents = {**entry.quote.percents, "Heute": today}
                reasons = dict(entry.quote.reasons)
                if today is None:
                    reasons["Heute"] = reason or "quote_unavailable"
                else:
                    reasons.pop("Heute", None)
                starts = dict(entry.quote.starts)
                if price is not None:
                    closes = dict(entry.quote.closes)
                    for period in PERIODS[1:]:
                        start_close = closes.get(entry.quote.start(period))
                        if start_close:
                            percents[period] = price_change_percent(price, start_close)
                        else:
                            # Never keep last night's change beside a live price.
                            percents[period] = starts[period] = None
                            # Without a daily price the stored reason names that price, which now exists.
                            if entry.quote.price is None or period not in reasons:
                                reasons[period] = "missing_reference_close"
                quote = replace(
                    entry.quote,
                    percents=percents,
                    price=price if price is not None else entry.quote.price,
                    current_date=current_date or entry.quote.current_date,
                    starts=starts,
                    reasons=reasons,
                )
                status = "ok" if quote.price is not None else entry.status
                entry_reason = None if quote.price is not None else entry.reason
                new_entries.append(replace(
                    entry, quote=quote, status=status, reason=entry_reason,
                    year_curve=period_curve(quote, "Jahr") if price is not None else entry.year_curve,
                ))
            quotes = [entry.quote for entry in new_entries]
            breadth = dict(group.breadth)
            breadth.update({period: group_breadth(quotes, period) for period in PERIODS[1:]})
            if "breadth" in raw_group:
                breadth["Heute"] = decode(GroupBreadth, raw_group["breadth"])
            groups[name] = MarketGroup(tuple(new_entries), breadth)
    except (TypeError, ValueError, KeyError, InvalidOperation, OverflowError):
        return daily
    return replace(daily, fetched_at=live_at, groups=groups)
