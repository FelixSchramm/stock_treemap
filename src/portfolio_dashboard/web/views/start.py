"""View model of the Start view (#228): market tiles with their curves and the upcoming releases.

Pure function: a ``MarketBundle`` and the current time in, a JSON-ready mapping out. The tiles are
those of the Streamlit start page (``start_view``): the indices of ``market_overview.SPARKLINES``
and the round-the-clock markets of ``ASSETS``. Every tile carries all Zeiträume at once, so the
browser switches the period of one tile without a request. A curve is
``market_overview.period_curve``, as Streamlit draws it: the stored closes from the reference of
the period to the shown value. Its numbers only shape the sparkline and are never shown as text.
"""

from collections.abc import Collection
from datetime import datetime

from portfolio_dashboard import market_overview
from portfolio_dashboard.backend.markets import MarketBundle, MarketEntry
from portfolio_dashboard.market_overview import MarketQuote
from portfolio_dashboard.web.views.depot import unavailable
from portfolio_dashboard.web.views.markets import _events, _quote_cells, _stand
from portfolio_dashboard.web.views.watchlist import PERIODS

# The period of the Streamlit tiles.
DEFAULT_PERIOD = "jahr"
TILE_NOTE = (
    "Veränderung und Kurve: Entwicklung im gewählten Zeitraum, vom Vergleichskurs bis zum aktuellen "
    "Stand; Kurve aus Tagesschlusskursen von Yahoo Finance. Heute: Veränderung zum vorherigen "
    "Handelstag bzw. Tagesbalken."
)


def _curve(quote: MarketQuote, label: str) -> list[float]:
    """Return the values of one sparkline, from the reference close to the shown value.

    :param quote: Stored quote, possibly with a newer live value.
    :param label: Zeitraum label.
    :return: Values oldest first, empty without a curve.
    """
    points = market_overview.period_curve(quote, label)
    if label == "Heute":
        # On a new trading day the live change compares with the last close, but the stored
        # reference date is still that of the daily run, one session earlier.
        points = points[-2:] if quote.percent(label) is not None else ()
    return [float(close) for _, close in points]


def _tile(entry: MarketEntry, details: Collection[str]) -> dict[str, object]:
    """Build one tile with change and curve of every Zeitraum.

    :param entry: Stored quote of the symbol.
    :param details: Names of the indices with a detail view.
    :return: JSON-ready tile.
    """
    quote = entry.quote
    price, percents = _quote_cells(entry)
    return {
        "name": quote.item.name,
        "detail": quote.item.name in details,
        "price": price,
        "periods": {
            key: {
                "change": percents[label],
                "curve": _curve(quote, label),
            }
            for key, label in PERIODS.items()
        },
    }


def start_view(bundle: MarketBundle | None, now: datetime) -> dict[str, object]:
    """Build everything the Start view shows.

    :param bundle: Stored market state with newer live values applied, or ``None``.
    :param now: Current time for the calendar, timezone-aware.
    :return: JSON-ready view model.
    """
    if bundle is None:
        return unavailable(market_overview.NOT_AVAILABLE_TEXT)

    indices = [
        entry for entry in bundle.groups["Weltindizes"].entries
        if entry.quote.item.name in market_overview.SPARKLINES
    ]
    assets = bundle.groups[market_overview.ASSETS_GROUP].entries
    return {
        "available": True,
        "periods": [{"key": key, "label": label} for key, label in PERIODS.items()],
        "default_period": DEFAULT_PERIOD,
        "tiles": [_tile(entry, bundle.indices) for entry in (*indices, *assets)],
        "note": TILE_NOTE,
        "events": _events(bundle, now),
        "stand": _stand(bundle),
    }
