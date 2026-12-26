"""View models of the Märkte view (#226) and its index detail (#227).

Pure functions: a ``MarketBundle`` and the current time in, a JSON-ready mapping out. Clock,
calendar, prices and percentages come from the functions Streamlit uses, so both apps show the
same text. Value cells are those of ``views.depot``. ``groups`` are the treemap groups of
``market_overview.GROUPS``, ``assets`` the round-the-clock markets of ``ASSETS``. ``detail``
marks a symbol with an index detail and ``scale`` names the colour scale it needs on its own.
``market_sentiment`` holds the market-wide indicators of ``docs/MARKET_SENTIMENT.md``; they are
unrelated to the company ``Sentiment`` tab.

The index detail shows what ``start_view`` and ``index_detail`` show for one index: its level
from the world index quotes (with a newer live value) and the members of the daily state.
"""

from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from portfolio_dashboard import economic_calendar, index_members, market_overview
from portfolio_dashboard.backend.markets import (
    MarketBundle,
    MarketEntry,
    MarketGroup,
    MarketIndex,
    venue_clocks,
)
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.indices import IndexRow, money_label
from portfolio_dashboard.market_sentiment import (
    CATALOG,
    REASON_TEXTS,
    ReadingStatus,
    RetrievalKind,
    SentimentReading,
    evaluate_status,
)
from portfolio_dashboard.treemap import (
    NOT_AVAILABLE,
    _german,
    color_scale,
    format_percent,
    format_price,
    technical_reason_label,
)
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.watchlist_view import reason_label
from portfolio_dashboard.web.views.depot import _cell, _kpi, _named, unavailable
from portfolio_dashboard.web.views.watchlist import PERIODS

# Codes of ``price_periods`` and of the market job that the shared labels do not name.
_REASONS = {
    "missing_quote": "kein aktueller Kurs",
    "unit_mismatch": "Währung oder Kurseinheit unklar",
    "period_unavailable": "keine Kursdaten für diesen Zeitraum",
}
_NO_MOVE = "Keine Kursentwicklung verfügbar"
_SENTIMENT_BADGES = {
    ReadingStatus.FRESH: "Aktuell",
    ReadingStatus.STALE: "Veraltet",
    ReadingStatus.MANUAL_FALLBACK: "Manuell",
    ReadingStatus.UNAVAILABLE: NOT_AVAILABLE,
}
# Handbook passages of the names this view marks; the browser code names the heading "Börsenuhr".
_GROUP_TERMS = {
    "Weltindizes": "begriff-weltindizes",
    "Branchen USA": "begriff-branchen",
    "Branchen Europa": "begriff-branchen",
}
_COLUMN_TERMS = {
    **dict.fromkeys(PERIOD_LABELS, "begriff-kursentwicklung"),
    "Kursentwicklung": "begriff-kursentwicklung",
    "Marktkapitalisierung": "begriff-marktkapitalisierung",
    "Anteil": "begriff-indexanteil",
}
_SENTIMENT_TERMS = {
    "fear_and_greed": "begriff-fear-and-greed",
    "vix": "begriff-vix",
    "vdax_new": "begriff-vdax-new",
    "high_yield_spread": "begriff-high-yield-spread",
    "ciss_euro": "begriff-stressindex",
    "ciss_us": "begriff-stressindex",
}
# A manual file may hold any finite number; far larger ones break the formatter and JSON.
_SENTIMENT_LIMIT = Decimal("1e15")


def _reason(code: str | None) -> str:
    """Name a reason code in German, never as a raw code.

    :param code: Reason code of a market quote, or ``None``.
    :return: Fixed German label.
    """
    return _REASONS.get(code) or technical_reason_label(code)


def _scale(percent: Decimal | None) -> dict[str, object]:
    """Build the colour scale a tile needs on its own.

    :param percent: Shown percentage of the tile.
    :return: Value cells of both ends.
    """
    scale, _ = color_scale((percent,))
    return {
        "low": _cell(format_percent(-scale), -scale, signed=True),
        "high": _cell(format_percent(scale), scale, signed=True),
    }


def _quote_cells(entry: MarketEntry) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    """Build price and period cells of one stored quote.

    :param entry: Stored quote of the symbol.
    :return: Price cell, and one change cell per Zeitraum label.
    """
    quote = entry.quote
    percents = {
        period: _cell(
            format_percent(quote.percent(period)), quote.percent(period),
            reason=_reason(quote.reasons.get(period)), signed=True,
        )
        for period in PERIOD_LABELS
    }
    price = _cell(market_overview.price_label(quote), quote.price, reason=_reason(entry.reason))
    return price, percents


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
    price, percents = _quote_cells(entry)
    return {
        "name": name,
        "detail": name in details,
        "tag": tag,
        "period": percents[label],
        "scale": _scale(quote.percent(label)),
        "tooltip": [f"{name} · {quote.item.symbol}", f"{label}: {percents[label]['display']}"],
        "fields": [
            {"label": "Name", **_cell(name)},
            {"label": "Kurs", **price},
            *({**_named(period, _COLUMN_TERMS), **cell} for period, cell in percents.items()),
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
        term="begriff-marktbreite",
    )
    entries = [{**up, "help": f"{name}, {label}: Werte mit positiver Entwicklung; n. v. zählt nicht."}]
    for title, symbol in (("Stärkster Wert", summary.best), ("Schwächster Wert", summary.worst)):
        quote = quotes.get(symbol)
        percent = quote.percent(label) if quote else None
        cell = _cell(format_percent(percent), percent, reason=_NO_MOVE, signed=True)
        entries.append(
            _kpi(title, cell, quote.item.name if quote else _NO_MOVE, term="begriff-staerkster-wert")
        )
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
        "title_term": _GROUP_TERMS[name],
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
        "empty_note": "Keine Termine in den nächsten vier Wochen.",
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


def _indicator(reading: SentimentReading, now: datetime) -> dict[str, object]:
    """Build one market sentiment card.

    :param reading: Stored reading of one indicator.
    :param now: Current time for the status, timezone-aware.
    :return: JSON-ready indicator.
    """
    definition = CATALOG[reading.indicator_id]
    status = evaluate_status(reading, now)
    manual = reading.retrieval is RetrievalKind.MANUAL
    value = reading.value
    reason = REASON_TEXTS.get(reading.reason)
    if value is not None and value.copy_abs() >= _SENTIMENT_LIMIT:
        value, status = None, ReadingStatus.UNAVAILABLE
        reason = "Der gespeicherte Wert ist zu groß für die Anzeige."
    badges = [_SENTIMENT_BADGES[status]]
    if manual and status is ReadingStatus.STALE:
        badges.append(_SENTIMENT_BADGES[ReadingStatus.MANUAL_FALLBACK])
    # A feed reading stores no address; a manual entry names its own.
    source_url = reading.source_url or definition.source_url
    display = NOT_AVAILABLE if value is None else _german(value, definition.decimals)
    return {
        "id": definition.id,
        "label": definition.name,
        "term": _SENTIMENT_TERMS[definition.id],
        "unit": definition.unit,
        **_cell(display, value, reason=reason),
        # A manual label may hold half an emoji (a lone surrogate), which UTF-8 cannot carry.
        "rating": reading.label and reading.label.encode("utf-8", "replace").decode(),
        "status": status.value,
        "retrieval_kind": reading.retrieval.value,
        "badges": badges,
        # A retained value may come with the outage that kept it from being renewed.
        "warning": None if value is None else reason,
        "as_of": None if value is None else f"{reading.as_of:%d.%m.%Y}",
        "fetched_at": (
            f"{reading.fetched_at.astimezone(UTC):%d.%m.%Y, %H:%M} UTC" if reading.fetched_at else None
        ),
        "source_name": urlsplit(source_url).hostname,
        "source_url": source_url,
        # A value typed in by hand was not retrieved through FRED, so it must not say so. The card
        # writes "Quelle:" itself, which the ECB's prescribed wording starts with as well.
        "attribution": (
            definition.citation.partition(", abgerufen über ")[0] if manual else definition.citation
        ).removeprefix("Quelle: "),
    }


def _market_sentiment(
    readings: tuple[SentimentReading, ...], now: datetime
) -> dict[str, object]:
    """Build the market-wide sentiment section.

    :param readings: Stored readings; empty for a snapshot written before schema 3.
    :param now: Current time for the status, timezone-aware.
    :return: JSON-ready section.
    """
    return {
        "title": "Marktstimmung",
        "disclaimer": "Stimmungsindikatoren sind keine Handelssignale.",
        "empty_note": "Der gespeicherte Marktstand enthält noch keine Stimmungsindikatoren.",
        "indicators": [_indicator(reading, now) for reading in readings],
    }


def _stand(bundle: MarketBundle) -> str:
    """Name source and age of the market state.

    :param bundle: Stored market state.
    :return: Source line of the view.
    """
    return (
        "Kurse: Yahoo Finance, teils verzögert · "
        f"Stand: {bundle.fetched_at.astimezone(UTC):%d.%m.%Y, %H:%M} UTC. Keine Anlageberatung."
    )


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
            "title_term": "begriff-devisen-rohstoffe",
            "symbols": [_symbol(entry, label, ()) for entry in bundle.groups[assets].entries],
        },
        "market_sentiment": _market_sentiment(bundle.sentiment, now),
        "stand": _stand(bundle),
    }


def _level(bundle: MarketBundle, name: str, label: str) -> dict[str, object] | None:
    """Build level, change and one-year curve as ``start_view.render_index_level`` shows them.

    :param bundle: Stored market state.
    :param name: Name of the index.
    :param label: Selected Zeitraum label.
    :return: JSON-ready level, or ``None`` without a current value: nothing is guessed.
    """
    quote = next(
        (entry.quote for entry in bundle.groups["Weltindizes"].entries if entry.quote.item.name == name),
        None,
    )
    if quote is None or quote.price is None:
        return None
    change = quote.percent(label)
    return {
        "label": f"{name} · Indexstand",
        "term": "begriff-indexstand",
        **_cell(market_overview.price_label(quote), quote.price),
        "period": label,
        "change": _cell(
            format_percent(change), change, reason=_reason(quote.reasons.get(label)), signed=True,
        ),
        "help": f"Yahoo Finance ({quote.item.symbol}); Kurve: Tagesschlusskurse eines Jahres.",
        # A series of the line kit; ``text`` is what its readout shows for a point.
        "curve": {
            "name": name,
            "color": "neutral",
            "x": [day.isoformat() for day, _ in quote.closes],
            "y": [float(close) for _, close in quote.closes],
            "text": [
                market_overview.price_label(replace(quote, price=close)) for _, close in quote.closes
            ],
        },
    }


def _index_kpis(index: MarketIndex, label: str) -> list[dict[str, object]]:
    """Build the four KPIs with the labels and values of ``index_detail.render_bundle``.

    :param index: Stored members with their KPIs.
    :param label: Selected Zeitraum label.
    :return: KPIs in display order.
    """
    kpis = index.periods[label]
    size = index.member_count
    covered = (
        f"{index.cap_count}/{size} Werte verfügbar" if index.cap_currency
        else "Keine gemeinsame Kapitalisierungswährung verfügbar"
    )
    total = index.total_cap
    cap = _cell(
        NOT_AVAILABLE if total is None else money_label(total, index.cap_currency), total, reason=covered,
    )
    entries = [{
        **_kpi("Marktkapitalisierung", cap, covered, term="begriff-marktkapitalisierung"),
        "help": "Summe verfügbarer Unternehmenswerte. Keine offizielle Indexgewichtung.",
    }]
    for title, move, missing in (
        ("Größter Gewinner", kpis.winner, "Keine positive Kursentwicklung verfügbar"),
        ("Größter Verlierer", kpis.loser, "Keine negative Kursentwicklung verfügbar"),
    ):
        percent = move.percent if move else None
        cell = _cell(format_percent(percent), percent, reason=missing, signed=True)
        entries.append(_kpi(title, cell, move.name if move else missing))
    entries.append({
        **_kpi(
            "Unternehmen", _cell(str(size), size), f"{kpis.quoted}/{size} mit Kursentwicklung ({label})",
            term="begriff-indexunternehmen",
        ),
        "help": "Unternehmen in der angezeigten Liste; keine Depotpositionen.",
    })
    return entries


def _member(row: IndexRow, share: Decimal | None, label: str, *, comparable: bool) -> dict[str, object]:
    """Build one row of the member table.

    :param row: Stored member.
    :param share: Share of the total market cap in percent, or ``None``.
    :param label: Selected Zeitraum label.
    :param comparable: Whether the market caps of the index share one currency.
    :return: JSON-ready member with its cells.
    """
    quote = row.quote
    # Without a quote the note of the row is the only known cause.
    missing = (
        reason_label(quote.period(label).reason) if quote else (row.note or "").removeprefix("NA · ")
    )
    percent = row.percent(label)
    price = quote.price if quote else None
    currency = quote.price_unit.currency if quote and quote.price_unit else None
    day = quote.current_date if quote else None
    cap = row.market_cap
    symbol = row.constituent.symbol
    cells = {
        "Unternehmen": _cell(row.constituent.name),
        "Kursentwicklung": _cell(format_percent(percent), percent, reason=missing, signed=True),
        "Kurs": _cell(format_price(price, currency), price, reason=missing),
        "Marktkapitalisierung": _cell(
            NOT_AVAILABLE if cap is None else money_label(cap, row.currency), cap,
            reason="Marktkapitalisierung nicht verfügbar" if quote else missing,
        ),
        "Anteil": _cell(
            NOT_AVAILABLE if share is None else format_percent(share).lstrip("+"), share,
            reason="Marktkapitalisierung nicht verfügbar" if comparable
            else "Keine gemeinsame Kapitalisierungswährung verfügbar",
        ),
        "Yahoo-Ticker": _cell(symbol or NOT_AVAILABLE, reason="Kein Ticker hinterlegt"),
        "Kursstand": _cell(f"{day:%d.%m.%Y}" if day else NOT_AVAILABLE, reason=missing),
        "Status": _cell(row.status(label)),
    }
    return {
        "name": row.constituent.name,
        "fields": [{**_named(name, _COLUMN_TERMS), **cell} for name, cell in cells.items()],
    }


def index_view(bundle: MarketBundle | None, name: str, period: str) -> dict[str, object]:
    """Build everything the detail of one index shows for one Zeitraum.

    :param bundle: Stored market state with newer live values applied, or ``None``.
    :param name: Index with fixed members (``index_members.members``).
    :param period: Key of ``PERIODS``.
    :return: JSON-ready view model.
    :raises KeyError: If ``period`` is not a key of ``PERIODS``.
    """
    label = PERIODS[period]
    index = bundle.indices.get(name) if bundle else None
    # Streamlit's rule: without any return the detail is a notice, not a table of "n. v.".
    if index is None or not any(kpi.quoted for kpi in index.periods.values()):
        return unavailable(market_overview.NOT_AVAILABLE_TEXT)

    rows = index.bundle.rows
    comparable = index.total_cap is not None
    shares = {tile.row: tile.share for tile in index.tiles}
    members = [_member(row, shares.get(i), label, comparable=comparable) for i, row in enumerate(rows)]
    tiles = []
    for tile in index.tiles:
        row, fields = rows[tile.row], members[tile.row]["fields"]
        cells = {field["label"]: field for field in fields}
        percent = cells["Kursentwicklung"]
        tiles.append({
            "name": row.constituent.name,
            "value": float(tile.size),
            "percent": percent,
            "scale": _scale(row.percent(label)),
            "tooltip": [
                f"{row.constituent.name} · {cells['Yahoo-Ticker']['display']}",
                f"Kursentwicklung ({label}): {percent['display']}",
                f"Marktkapitalisierung: {cells['Marktkapitalisierung']['display']}",
                f"Flächenanteil: {cells['Anteil']['display']}" if comparable else "Gleiche Kachelgröße",
            ],
        })
    sizes = (
        "Unternehmensgrößen, keine offiziellen Indexgewichte. "
        "Unternehmen ohne Marktkapitalisierung bleiben in der Liste sichtbar."
        if comparable else
        "Gleiche Kachelgrößen: keine vergleichbaren Marktkapitalisierungen verfügbar. "
        "Verschiedene Währungen werden nicht addiert."
    )
    return {
        "available": True,
        "name": name,
        "period": period,
        "periods": [{"key": key, "label": text} for key, text in PERIODS.items()],
        "title": f"{name} · {label}",
        "stand": index_members.source_note(index.bundle.fetched_at.astimezone(UTC)),
        "level": _level(bundle, name, label),
        "kpis": _index_kpis(index, label),
        "tiles": tiles,
        "area": "Fläche: " + ("verfügbare Marktkapitalisierung" if comparable else "gleiche Kachelgrößen"),
        "caption": f"Kursentwicklung ohne Dividenden, in Handelswährung. {sizes}",
        "members": members,
    }
