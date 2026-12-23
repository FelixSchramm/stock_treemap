"""View model of the Märkte view for ``GET /api/markets`` (#226).

Pure functions: a ``MarketBundle`` and the current time in, a JSON-ready mapping out. Clock,
calendar, prices and percentages come from the functions Streamlit uses, so both apps show the
same text. Value cells are those of ``views.depot``. ``groups`` are the treemap groups of
``market_overview.GROUPS``, ``assets`` the round-the-clock markets of ``ASSETS``. ``detail``
marks a symbol with an index detail and ``scale`` names the colour scale it needs on its own.
"""

from collections.abc import Collection
from datetime import UTC, datetime

from portfolio_dashboard import economic_calendar, market_overview
from portfolio_dashboard.backend.markets import (
    MarketBundle,
    MarketEntry,
    MarketGroup,
    venue_clocks,
)
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.treemap import (
    color_scale,
    format_percent,
    technical_reason_label,
)
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.web.views.depot import _cell, _hints, _kpi, unavailable
from portfolio_dashboard.web.views.watchlist import PERIODS

# Codes of ``price_periods`` and of the market job that the shared labels do not name.
_REASONS = {
    "missing_quote": "kein aktueller Kurs",
    "unit_mismatch": "Währung oder Kurseinheit unklar",
    "period_unavailable": "keine Kursdaten für diesen Zeitraum",
}
_NO_MOVE = "Keine Kursentwicklung verfügbar"


def _reason(code: str | None) -> str:
    """Name a reason code in German, never as a raw code.

    :param code: Reason code of a market quote, or ``None``.
    :return: Fixed German label.
    """
    return _REASONS.get(code) or technical_reason_label(code)


def _symbol(
    entry: MarketEntry, label: str, details: Collection[str], *, tag: str | None = None
) -> dict[str, object]:
    """Build one symbol with its table cells and treemap tile data.

    :param entry: Stored quote of the symbol.
    :param label: Selected Zeitraum label.
    :param details: Names of the indices with a detail view.
    :param tag: Third line of the tile.
    :return: JSON-ready symbol.
    """
    quote = entry.quote
    name = quote.item.name
    percents = {
        period: _cell(
            format_percent(quote.percent(period)), quote.percent(period),
            reason=_reason(quote.reasons.get(period)), signed=True,
        )
        for period in PERIOD_LABELS
    }
    price = _cell(market_overview.price_label(quote), quote.price, reason=_reason(entry.reason))
    scale, _ = color_scale((quote.percent(label),))
    return {
        "name": name,
        "detail": name in details,
        "tag": tag,
        "period": percents[label],
        "scale": {
            "low": _cell(format_percent(-scale), -scale, signed=True),
            "high": _cell(format_percent(scale), scale, signed=True),
        },
        "tooltip": [f"{name} · {quote.item.symbol}", f"{label}: {percents[label]['display']}"],
        "fields": [
            {"label": "Name", **_cell(name)},
            {"label": "Kurs", **price},
            *({"label": period, **cell} for period, cell in percents.items()),
        ],
    }


def _breadth(name: str, group: MarketGroup, label: str) -> list[dict[str, object]]:
    """Build the breadth KPIs with the labels and values of ``start_view._render_breadth``.

    :param name: Name of the group.
    :param group: Stored quotes and breadth of the group.
    :param label: Selected Zeitraum label.
    :return: KPIs in display order.
    """
    summary = group.breadth[label]
    quotes = {entry.quote.item.symbol: entry.quote for entry in group.entries}
    up = _kpi(
        "Im Plus",
        _cell(f"{summary.up} von {summary.total}", summary.up),
        f"{summary.down} im Minus · {summary.total - summary.quoted} ohne Kurs",
    )
    entries = [{**up, "help": f"{name}, {label}: Werte mit positiver Entwicklung; n. v. zählt nicht."}]
    for title, symbol in (("Stärkster Wert", summary.best), ("Schwächster Wert", summary.worst)):
        quote = quotes.get(symbol)
        percent = quote.percent(label) if quote else None
        cell = _cell(format_percent(percent), percent, reason=_NO_MOVE, signed=True)
        entries.append(_kpi(title, cell, quote.item.name if quote else _NO_MOVE))
    return entries


def _group(
    name: str, group: MarketGroup, label: str, details: Collection[str]
) -> dict[str, object]:
    """Build one treemap group.

    :param name: Name of the group in ``market_overview.GROUPS``.
    :param group: Stored quotes and breadth of the group.
    :param label: Selected Zeitraum label.
    :param details: Names of the indices with a detail view.
    :return: JSON-ready group.
    """
    # Streamlit nests the tiles by region; here a tile names its region where they differ.
    mixed = len({entry.quote.item.group for entry in group.entries}) > 1
    symbols = [
        _symbol(entry, label, details, tag=entry.quote.item.group if mixed else None)
        for entry in group.entries
    ]
    caption = market_overview.INDEX_NOTE if name == "Weltindizes" else market_overview.SECTOR_NOTE
    linked = ", ".join(symbol["name"] for symbol in symbols if symbol["detail"])
    if linked:
        caption += f" Antippen von {linked} zeigt die einzelnen Unternehmen."
    return {
        "name": name,
        "title": f"{name} · {label}",
        "kpis": _breadth(name, group, label),
        "symbols": symbols,
        "caption": caption,
    }


def _release(event: EconomicEvent, now: datetime, *, released: bool) -> dict[str, object]:
    """Build one calendar entry with the lines Streamlit shows.

    :param event: Release to show.
    :param now: Current time, timezone-aware.
    :param released: Whether to add the actual value.
    :return: JSON-ready entry.
    """
    when, meta = economic_calendar.event_texts(event, now, released=released)
    return {
        "when": when,
        "name": event.kind.name,
        "meta": meta,
        "rate": event.key in economic_calendar.RATE_KEYS,
    }


def _events(bundle: MarketBundle, now: datetime) -> dict[str, object]:
    """Build the calendar with one column each for the USA and Europe.

    :param bundle: Stored market state.
    :param now: Current time, timezone-aware.
    :return: JSON-ready calendar.
    """
    coming = economic_calendar.upcoming(bundle.events, now)
    released = economic_calendar.last_released(bundle.events, now)
    notes = [economic_calendar.SOURCE_NOTE]
    if not bundle.yahoo_events_available:
        notes.append(economic_calendar.YAHOO_MISSING_NOTE)
    return {
        "title": "Nächste Termine USA & Europa",
        # The snapshot keeps the next 14 days only.
        "empty_note": "Keine Termine in den nächsten 14 Tagen.",
        "released_label": "Zuletzt veröffentlicht",
        "columns": [
            {
                "name": column,
                "upcoming": [_release(event, now, released=False) for event in coming[column]],
                "released": [_release(event, now, released=True) for event in released[column]],
            }
            for column in coming
        ],
        "notes": notes,
    }


def markets_view(bundle: MarketBundle | None, period: str, now: datetime) -> dict[str, object]:
    """Build everything the Märkte view shows for one Zeitraum.

    :param bundle: Stored market state with newer live values applied, or ``None``.
    :param period: Key of ``PERIODS``.
    :param now: Current time for the clock and the calendar, timezone-aware.
    :return: JSON-ready view model.
    :raises KeyError: If ``period`` is not a key of ``PERIODS``.
    """
    label = PERIODS[period]
    if bundle is None:
        return unavailable(market_overview.NOT_AVAILABLE_TEXT)

    assets = market_overview.ASSETS_GROUP
    return {
        "available": True,
        "period": period,
        "periods": [{"key": key, "label": name} for key, name in PERIODS.items()],
        "clock": [
            {"label": venue.label, "time": f"{venue.local_time:%H:%M}", "status": venue.status}
            for venue in venue_clocks(bundle.sessions, now)
        ],
        "events": _events(bundle, now),
        "groups": [
            _group(name, bundle.groups[name], label, bundle.indices)
            for name in market_overview.GROUPS
        ],
        "assets": {
            "title": assets,
            "symbols": [_symbol(entry, label, ()) for entry in bundle.groups[assets].entries],
        },
        "stand": (
            "Kurse: Yahoo Finance, teils verzögert · "
            f"Stand: {bundle.fetched_at.astimezone(UTC):%d.%m.%Y, %H:%M} UTC. Keine Anlageberatung."
        ),
        "hints": {
            "clock": _hints("boersenuhr"),
            "groups": _hints("marktbreite", "weltindizes"),
        },
    }
