"""View model of Depot › Rendite for ``GET /api/depot/performance`` (#362, ADR 0017).

Pure functions: the stored ``DepotPerformance`` in, a JSON-ready mapping out; no figure is
calculated here. Figures are value cells ``{display, value, tone}`` as in ``views/depot.py``,
charts are panels for ``static/kit/line.js`` with the final readout text per point, and tables
are rows of cells. The browser only picks the comparison ETF, crops the time axis and draws.
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from decimal import Decimal

from portfolio_dashboard.performance import (
    Comparison,
    DepotPerformance,
    Figure,
    InstrumentResult,
    Performance,
    Point,
    TimeWeighted,
    TradeDay,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, format_eur, format_percent
from portfolio_dashboard.web.views.depot import _cell, _kpi

NOT_CALCULATED_MESSAGE = "Rendite noch nicht berechnet, nächster Tageslauf."
TOTAL_LABEL = "Gesamtergebnis seit dem ersten Kauf"
_MSCI_WORLD = "EUNL.DE"
# Name and palette slot per comparison ETF; the portfolio has slot 0. The slot belongs to the
# ETF, so no series changes its colour with the selection.
ETFS = {
    _MSCI_WORLD: ("MSCI World", 1),
    "VWCE.DE": ("FTSE All-World", 2),
    "SXR8.DE": ("S&P 500", 3),
    "SXRV.DE": ("Nasdaq 100", 4),
    "EXS1.DE": ("DAX", 5),
}
# The first one is preselected; MSCI World is always shown.
_SELECTABLE = ("SXRV.DE", "VWCE.DE", "SXR8.DE", "EXS1.DE")


def _money(figure: Figure, *, signed: bool = False, reason: str | None = None) -> dict[str, object]:
    """Build the value cell of a EUR figure.

    :param figure: Stored figure.
    :param signed: Whether it is a gain or loss.
    :param reason: More specific cause than the figure's own for a missing value.
    :return: Value cell.
    """
    return _cell(
        format_eur(figure.value, signed=signed), figure.value,
        reason=reason or figure.reason, signed=signed,
    )


def _percent(figure: Figure, reason: str | None = None) -> dict[str, object]:
    """Build the value cell of a return in percent; parameters as in ``_money``."""
    return _cell(
        format_percent(figure.value), figure.value, reason=reason or figure.reason, signed=True,
    )


def _day(day: date) -> str:
    """Format a day as ``TT.MM.JJJJ``."""
    return day.strftime("%d.%m.%Y")


def _name(result: DepotPerformance, key: str) -> str:
    """Name an ISIN or ETF symbol; an ISIN without a row in the Sheet names itself."""
    return ETFS[key][0] if key in ETFS else result.names.get(key, key)


def _table(
    label: str, columns: Iterable[str], rows: list, empty: str = "Keine Einträge.",
    terms: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Describe one table; the first cell of a row is its heading.

    :param label: Accessible name of the table.
    :param columns: Column headings.
    :param rows: Rows of value cells.
    :param empty: Sentence shown instead of a table without rows.
    :param terms: Handbook passage per column heading that opens one; without any the key is left out.
    :return: Table of the view model.
    """
    table = {"label": label, "columns": list(columns), "rows": rows, "empty": empty}
    if terms:
        table["terms"] = dict(terms)
    return table


def _total_label(start: date | None) -> str:
    """Title the total result, naming ``start`` when configured."""
    return TOTAL_LABEL if start is None else f"Gesamtergebnis seit {_day(start)}"


def _start_note(start: date) -> str:
    """Explain how a configured start day treats earlier bookings and holdings."""
    return (
        f"Ab {_day(start)}: frühere Käufe und Verkäufe zählen nicht, "
        "bereits gehaltene Stücke gehen mit ihrem Wert zu diesem Tag ein."
    )


def total_result(result: DepotPerformance | None) -> dict[str, object] | None:
    """Build the line below the key figures of Bestand.

    :param result: Stored performance, None before the first run.
    :return: Value cell with label and data date, or None without a result.
    """
    if result is None:
        return None
    performance = result.performance
    return {
        "label": _total_label(result.start),
        "note": f"Stand {_day(performance.as_of)}",
        **_money(performance.gain_eur, signed=True),
    }


def _annual_note(twr: TimeWeighted, reason: str | None = None) -> str:
    """Write the yearly time-weighted return below the total one."""
    annual = twr.annual_percent
    if annual.value is None:
        return f"pro Jahr {NOT_AVAILABLE}: {reason or annual.reason}"
    return f"pro Jahr {format_percent(annual.value)}"


def _kpis(result: DepotPerformance) -> list[dict[str, object]]:
    """Build the key figures; the euro lead stands right before the time-weighted pair."""
    performance = result.performance
    msci = next(c for c in performance.comparisons if c.symbol == _MSCI_WORLD)
    reason = result.missing.get(_MSCI_WORLD)
    return [
        _kpi(
            _total_label(result.start), _money(performance.gain_eur, signed=True),
            "Wert minus Nettokäufe, vor Steuern, ohne Dividenden", term="begriff-gesamtergebnis",
        ),
        _kpi(
            "Vorsprung zum MSCI World", _money(msci.lead_eur, signed=True, reason=reason),
            "gleiche Käufe und Verkäufe im ETF", term="begriff-vorsprung",
        ),
        _kpi(
            "Geldgewichtete Rendite pro Jahr", _percent(performance.xirr_percent),
            term="begriff-geldgewichtet",
        ),
        _kpi(
            "Zeitgewichtet, Depot", _percent(performance.twr.total_percent),
            _annual_note(performance.twr), term="begriff-zeitgewichtet",
        ),
        _kpi(
            "Zeitgewichtet, MSCI World", _percent(msci.twr.total_percent, reason),
            _annual_note(msci.twr, reason), term="begriff-zeitgewichtet",
        ),
        _kpi(
            "Realisiert", _money(performance.realized_eur, signed=True), "verkaufte Stücke, FIFO",
            term="begriff-realisiert",
        ),
        _kpi(
            "Offen", _money(performance.open_eur, signed=True), "gehaltene Stücke",
            term="begriff-offen",
        ),
    ]


def _comparison_table(result: DepotPerformance) -> dict[str, object]:
    """Set the portfolio beside the same net purchases in each ETF."""
    performance = result.performance

    def row(
        name: str, value: Figure, gain: Figure, xirr: Figure, twr: TimeWeighted,
        reason: str | None = None,
    ) -> list[dict[str, object]]:
        return [
            _cell(name), _money(value, reason=reason), _money(gain, signed=True, reason=reason),
            _percent(xirr, reason), _percent(twr.total_percent, reason),
            _percent(twr.annual_percent, reason),
        ]

    return {
        **_table(
            "Vergleich mit ETFs",
            ("Anlage", "Endwert", "Gewinn", "Geldgewichtet pro Jahr", "Zeitgewichtet gesamt",
             "Zeitgewichtet pro Jahr"),
            [
                row(
                    "Depot", performance.value_eur, performance.gain_eur, performance.xirr_percent,
                    performance.twr,
                ),
                *(
                    row(
                        _name(result, c.symbol), c.value_eur, c.gain_eur, c.xirr_percent, c.twr,
                        result.missing.get(c.symbol),
                    )
                    for c in performance.comparisons
                ),
            ],
            terms={
                "Endwert": "begriff-endwert",
                "Gewinn": "begriff-gewinn",
                "Geldgewichtet pro Jahr": "begriff-geldgewichtet",
                "Zeitgewichtet gesamt": "begriff-zeitgewichtet",
                "Zeitgewichtet pro Jahr": "begriff-zeitgewichtet-jahr",
            },
        ),
        "note": (
            "Jeder ETF kauft und verkauft an denselben Tagen für dieselben Beträge. Die "
            "zeitgewichtete Rendite des Depots enthält geschätzte Dividenden, Endwert, Gewinn "
            "und geldgewichtete Rendite nicht."
        ),
    }


def _series(
    name: str, color: str, points: Iterable[tuple[date, Decimal]], *,
    dash: str = "solid", width: int = 2, signed: bool = False, option: str | None = None,
) -> dict[str, object]:
    """Build one series of a panel; ``option`` shows it only while that ETF is selected."""
    points = tuple(points)
    series = {
        "name": name, "color": color, "dash": dash, "width": width,
        "x": [day.isoformat() for day, _ in points],
        # Cents are finer than a pixel; the unrounded figures would triple the size of the numbers.
        "y": [float(round(value, 2)) for _, value in points],
        "text": [format_eur(value, signed=signed) for _, value in points],
    }
    if option:
        series["option"] = option
    return series


def _etf_series(
    result: DepotPerformance, comparison: Comparison,
    points: Iterable[tuple[date, Decimal]], *, signed: bool = False,
) -> dict[str, object]:
    """Build the series of one ETF with its own colour."""
    name = _name(result, comparison.symbol)
    fixed = comparison.symbol == _MSCI_WORLD
    return _series(
        name, f"categorical:{ETFS[comparison.symbol][1]}", points, signed=signed,
        dash="dashdot" if fixed else "dot", option=None if fixed else name,
    )


def _trade_text(trade: TradeDay) -> str:
    """Name one of the largest trade days."""
    kind = "Nettokauf" if trade.net_eur > 0 else "Nettoverkauf"
    return f"{kind} {format_eur(abs(trade.net_eur))}"


def _euro_chart(
    result: DepotPerformance, title: str, value_of: Callable[[Point], Decimal], *,
    signed: bool = False, term: str | None = None,
) -> dict[str, object]:
    """Build a chart in euros: portfolio, ETFs, net purchases and the largest trade days.

    :param result: Stored performance.
    :param title: Heading and accessible name.
    :param value_of: The figure of a curve point this chart shows.
    :param signed: Whether that figure is a gain or loss.
    :param term: Handbook passage the heading opens; without one the heading is plain text.
    :return: Title, term, panel and the note why a curve ends early or bridges days.
    """
    performance = result.performance
    curve = performance.curve
    shown = {point.day: value_of(point) for point in curve}
    note = None
    if performance.value_eur.value is None:
        note = f"Die Kurven enden am letzten vollständigen Tag: {performance.value_eur.reason}"
    elif performance.twr.total_percent.value is None:
        # The curves hold complete days only, so the kit draws a straight line over the others.
        note = "Tage, an denen der Kurs einer gehaltenen Position fehlt, sind in den Kurven überbrückt."
    return {
        "title": title,
        "term": term,
        "note": note,
        "panel": {
            "label": title,
            "series": [
                _series("Depot", "categorical:0", shown.items(), width=3, signed=signed),
                *(
                    _etf_series(result, c, ((p.day, value_of(p)) for p in c.curve), signed=signed)
                    for c in performance.comparisons
                ),
                _series(
                    "Nettokäufe", "secondary", ((p.day, p.net_purchases_eur) for p in curve),
                    dash="dash",
                ),
            ],
            "overlays": [
                {
                    "kind": "marker", "x": trade.day.isoformat(), "y": float(round(shown[trade.day], 2)),
                    "text": _trade_text(trade),
                }
                for trade in performance.largest_trades if trade.day in shown
            ],
        },
    }


def _index_chart(result: DepotPerformance) -> dict[str, object]:
    """Build the 100-EUR index chart from the time-weighted series."""
    performance = result.performance
    title = (
        "100 Euro seit dem ersten Kauf" if result.start is None
        else f"100 Euro seit {_day(result.start)}"
    )
    reason = performance.twr.total_percent.reason
    return {
        "title": title,
        "term": "begriff-zeitgewichtet",
        "note": "Zeitgewichtet, mit geschätzten Dividenden."
        + (f" Depot {NOT_AVAILABLE}: {reason}" if reason else ""),
        "panel": {
            "label": title,
            "series": [
                _series(
                    "Depot", "categorical:0",
                    ((p.day, p.level_eur) for p in performance.twr.index), width=3,
                ),
                *(
                    _etf_series(result, c, ((p.day, p.level_eur) for p in c.twr.index))
                    for c in performance.comparisons
                ),
            ],
            "overlays": [],
        },
    }


def _charts(result: DepotPerformance) -> dict[str, object]:
    """Build the three charts, the ETF selection and the crops of the euro charts.

    Most curves have the same days, so ``days`` lists each sequence once and the ``x`` of a
    series is its position there.
    """
    as_of = result.performance.as_of
    euro = [
        _euro_chart(result, "Wert der Anlagen in Euro", lambda point: point.value_eur),
        _euro_chart(
            result, "Gewinn oder Verlust nach Abzug der Nettokäufe",
            lambda point: point.gain_eur, signed=True, term="begriff-nettokaeufe",
        ),
    ]
    index = _index_chart(result)
    days: dict[tuple[str, ...], int] = {}
    for chart in (*euro, index):
        for series in chart["panel"]["series"]:
            series["x"] = days.setdefault(tuple(series["x"]), len(days))
    return {
        "etf": {"label": "Vergleichs-ETF", "options": [ETFS[s][0] for s in _SELECTABLE]},
        # The first day each choice still shows; the browser only drops earlier points.
        "ranges": [
            {"label": "Gesamt", "from": None},
            *(
                {"label": label, "from": (as_of - timedelta(days=365 * years)).isoformat()}
                for label, years in (("3 Jahre", 3), ("1 Jahr", 1))
            ),
        ],
        "days": list(days),
        "euro": euro,
        "index": index,
    }


def _variants(performance: Performance) -> dict[str, object]:
    """Set the main figures beside those after taxes and with estimated dividends."""
    rows = [
        [_cell(name), _money(gain, signed=True), _percent(xirr)]
        for name, gain, xirr in (
            ("Vor Steuern, ohne Dividenden", performance.gain_eur, performance.xirr_percent),
            (
                "Nach gebuchten Steuern", performance.after_tax.gain_eur,
                performance.after_tax.xirr_percent,
            ),
            (
                "Mit geschätzten Dividenden", performance.with_dividends.gain_eur,
                performance.with_dividends.xirr_percent,
            ),
        )
    ]
    return {
        "table": _table(
            "Rechenvarianten", ("Variante", "Gewinn", "Geldgewichtet pro Jahr"), rows,
            terms={"Gewinn": "begriff-gewinn", "Geldgewichtet pro Jahr": "begriff-geldgewichtet"},
        ),
        "kpis": [
            _kpi("Gebuchte Steuern", _money(performance.taxes_eur), term="begriff-steuern"),
            _kpi(
                "Geschätzte Dividenden", _money(performance.dividends_eur),
                term="begriff-dividenden-geschaetzt",
            ),
        ],
    }


def _years(result: DepotPerformance, empty: str) -> dict[str, object]:
    """Build the calendar years of the portfolio and the yearly returns of the ETFs."""
    performance = result.performance
    symbols = [c.symbol for c in performance.comparisons]
    return {
        "table": _table(
            "Jahr für Jahr",
            ("Jahr", "Nettokäufe", "Gewinn", "Realisiert", "Steuern", "Geldgewichtet",
             "Zeitgewichtet"),
            [
                [
                    _cell(str(year.year)), _money(Figure(year.net_purchases_eur)),
                    _money(year.gain_eur, signed=True),
                    _money(Figure(year.realized_eur), signed=True), _money(year.taxes_eur),
                    _percent(year.xirr_percent), _percent(year.twr_percent),
                ]
                for year in performance.years
            ],
            empty,
            terms={
                "Nettokäufe": "begriff-nettokaeufe",
                "Gewinn": "begriff-gewinn",
                "Realisiert": "begriff-realisiert",
                "Steuern": "begriff-steuern",
                # Not annualised, unlike the column of the comparison.
                "Geldgewichtet": "begriff-geldgewichtet-kalenderjahr",
                "Zeitgewichtet": "begriff-zeitgewichtet",
            },
        ),
        "etf_table": _table(
            "Jahresrenditen der ETFs",
            ("Jahr", "Depot", *(_name(result, symbol) for symbol in symbols)),
            [
                [
                    _cell(str(year.year)), _percent(year.twr_percent),
                    *(
                        _percent(year.etf_percent[symbol], result.missing.get(symbol))
                        for symbol in symbols
                    ),
                ]
                for year in performance.years
            ],
            empty,
        ),
        "note": (
            "Das erste Jahr zählt "
            + ("ab der ersten Buchung" if result.start is None else f"ab dem {_day(result.start)}")
            + f", das laufende bis zum {_day(performance.as_of)}. "
            "Keine Rendite ist auf ein Jahr hochgerechnet."
        ),
    }


def _ranking(
    result: DepotPerformance, label: str, entries: Iterable[InstrumentResult],
) -> dict[str, object]:
    """Build the list of the best or weakest instruments."""
    return _table(
        label, ("Wert", "Realisiert"),
        [
            [_cell(_name(result, one.isin)), _money(Figure(one.realized_eur), signed=True)]
            for one in entries
        ],
        "Keine Verkäufe.",
    )


def _sales(result: DepotPerformance, empty: str) -> dict[str, object]:
    """Build number and sum of gains and losses and the two rankings."""
    sales = result.performance.sales
    if sales is None:
        return {"kpis": [], "tables": [], "note": empty}
    return {
        "kpis": [
            _kpi(label, _money(Figure(amount), signed=True), f"Verkäufe: {count}")
            for label, amount, count in (
                ("Gewinne", sales.gains_eur, sales.gains),
                ("Verluste", sales.losses_eur, sales.losses),
            )
        ],
        "tables": [
            _ranking(result, "Fünf beste Werte", sales.best),
            _ranking(result, "Fünf schwächste Werte", sales.weakest),
        ],
        "note": f"Verkäufe ohne Gewinn oder Verlust: {sales.zero}.",
    }


def _notes(result: DepotPerformance) -> list[str]:
    """Name the data date, every estimate and gap, and the limits of the return."""
    performance = result.performance
    notes = [
        f"Stand {_day(performance.as_of)} aus dem letzten Lauf des Backends. Live-Kurse ändern die "
        "Rendite nicht, sie kann deshalb untertags vom Depotwert im Bestand abweichen.",
    ]
    if result.estimated:
        names = ", ".join(_name(result, isin) for isin in result.estimated)
        share = result.largest_estimated_share_percent
        notes.append(
            "Geschätzte Kursreihen, linear zwischen eigenen Handelspreisen und dem letzten "
            f"manuellen Kurs: {names}."
            + ("" if share is None else
               f" Höchster Anteil am Depotwert an einem Tag: {format_percent(share).lstrip('+')}.")
        )
    else:
        notes.append("Keine Kursreihe ist geschätzt.")
    notes.append(
        "Dividenden sind geschätzt: Stückzahl vor dem Ex-Tag mal Bruttodividende je Stück in Euro."
    )
    if performance.missing_tax_entries:
        sales = ", ".join(
            f"{_name(result, sale.isin)} ({_day(sale.day)})"
            for sale in performance.missing_tax_entries
        )
        notes.append(f"Steuern nicht erfasst bei: {sales}.")
    elif performance.taxes_eur.value is not None:
        notes.append("Alle Verkäufe haben einen Steuereintrag.")
    notes.append(
        "Die zeitgewichtete Rendite zeigt die Auswahl der Werte, unabhängig davon, wann Geld "
        "floss. Sie reagiert stark auf Tage mit wenig Kapital; ein Tag ohne Kapital zählt als "
        "unverändert. Sie enthält geschätzte Dividenden, weil die ETFs ihre mit einrechnen."
    )
    notes.extend(
        f"Ohne Kursreihe: {_name(result, key)}. {reason}"
        for key, reason in result.missing.items()
    )
    return notes


def performance_view(result: DepotPerformance) -> dict[str, object]:
    """Build everything Depot › Rendite shows.

    :param result: Stored performance of the snapshot.
    :return: JSON-ready view model.
    """
    performance = result.performance
    # Net purchases are only missing for a faulty journal, which also empties years and sales.
    empty = f"{NOT_AVAILABLE}: {performance.net_purchases_eur.reason or 'Grund nicht verfügbar'}"
    view = {
        "available": True,
        "data_date": _day(performance.as_of),
        "kpis": _kpis(result),
        "comparison": _comparison_table(result),
        "charts": _charts(result),
        "variants": _variants(performance),
        "years": _years(result, empty),
        "sales": _sales(result, empty),
        "notes": _notes(result),
    }
    if result.start is not None:
        view["start_note"] = _start_note(result.start)
    return view
