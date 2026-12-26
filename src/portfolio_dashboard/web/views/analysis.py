"""View models of the analysis tabs Technik, Fundamental and Sentiment (#229).

Pure functions: stored analysis results in, JSON-ready mappings out. Which themes a sub-area
shows comes from ``charts.TAB_GROUPS``, which variant answers the controls from
``comparison.stored_theme``, as in Streamlit. Themes include unformatted chart coordinates and
web-only value cells for readouts and details. Key figures and signal fields are stored preformatted.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext

from portfolio_dashboard.backend.adhoc import normalize_ticker
from portfolio_dashboard.exploration.charts import (
    DATA_ERRORS,
    GENERIC_FAILURE,
    SEC_EVENTS_TOPIC,
    SIGNAL_AREA,
    TAB_GROUPS,
    TITLES,
    VALUATION_AREA,
)
from portfolio_dashboard.exploration.comparison import (
    ComparisonData,
    stored_comparison,
    stored_theme,
)
from portfolio_dashboard.exploration.help_texts import (
    CONTEXT_TEXT,
    HELP_TITLE,
    SOURCE_TEXT,
    glossary_sections,
)
from portfolio_dashboard.exploration.key_figures_data import KeyFigure, KeyFiguresData
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES, Company
from portfolio_dashboard.exploration.signal_card_data import (
    SIGNAL_CARD_NOTE,
    CardField,
    SignalCardData,
)
from portfolio_dashboard.exploration.summary import note_sentence
from portfolio_dashboard.exploration.theme_data import (
    THEME_CONTROLS,
    AnalysisUnavailable,
    ThemeData,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, _german, technical_reason_label
from portfolio_dashboard.web.views.depot import _cell, _named, unavailable

CURRENCIES = ("EUR", "USD")
MAX_COMPARISONS = 3
MISSING_PANEL_VALUE = "Kein Wert in den gespeicherten Paneldaten."
NO_COMPANIES_MESSAGE = "Keine Unternehmen im Snapshot verfügbar."
# The term behind the heading of each theme card (#403).
THEME_TERMS = {
    1: "begriff-karte-kurs-euro",
    2: "begriff-karte-quartalsergebnisse",
    3: "begriff-karte-cashflow-quartal",
    4: "begriff-karte-kerzen",
    5: "begriff-karte-aus-100",
    6: "begriff-karte-monatsrenditen",
    7: "begriff-karte-verlust-hoch",
    8: "begriff-karte-rendite-risiko",
    9: "begriff-karte-cashflow-investitionen",
    10: "begriff-karte-wachstum-margen",
    11: "begriff-karte-reaktion-zahlen",
    12: "begriff-karte-historisches-kgv",
    13: "begriff-karte-marktvergleich",
    14: "begriff-karte-dividende-deckung",
    15: "begriff-karte-konsens",
    16: "begriff-karte-kursziele",
    17: "begriff-karte-insider",
    18: "begriff-karte-institutionen",
    19: "begriff-karte-optionen",
    20: "begriff-karte-bilanz",
    21: "begriff-karte-kapitalrendite",
    22: "begriff-karte-gewinnqualitaet",
    23: "begriff-karte-kapitalverwendung",
    24: "begriff-karte-je-aktie",
    25: "begriff-karte-schaetzungen",
    26: "begriff-karte-multiplikatoren",
    27: "begriff-karte-reverse-dcf",
    28: "begriff-karte-segmente",
    29: "begriff-karte-ueberleitung",
    30: "begriff-karte-trend",
    31: "begriff-rsi",
    32: "begriff-karte-macd",
    33: "begriff-karte-relative-staerke",
    34: "begriff-karte-bollinger",
    35: "begriff-karte-atr",
    36: "begriff-karte-relatives-volumen",
    37: "begriff-karte-obv",
    38: "begriff-karte-volumenprofil",
    SEC_EVENTS_TOPIC: "begriff-karte-sec",
}
USAGE_TEXT = (
    "Antippen oder die Pfeiltasten zeigen Einzelwerte. Alle Werte als Tabelle und der CSV-Download "
    "stehen in jeder Karte unter ‚Details‘."
)
# Group keys of the company picker with their labels, in display order.
COMPANY_GROUPS = {"depot": "Depot", "watchlist": "Watchlist", "standard": "Standardauswahl"}
# Handbook passage per field of the signal card; "Kurs" explains itself.
SIGNAL_TERMS = {
    "Trend": "begriff-trend",
    "RSI (14)": "begriff-rsi",
    "SMA20": "begriff-sma",
    "SMA50": "begriff-sma",
    "SMA200": "begriff-sma200",
    "Nächste Unterstützung": "begriff-unterstuetzung",
    "Nächster Widerstand": "begriff-widerstand",
    "Abstand zum 52-Wochen-Hoch": "begriff-hoch-52w",
    "Golden/Death Cross": "begriff-kreuzung",
    "SMA200-Status": "begriff-sma200",
    "Momentum 12–1": "begriff-momentum",
    "Boden-Kandidat": "begriff-boden-kandidat",
}
# Per key figure of the company header, by its label before " · " (a shorter history, the period).
FIGURE_TERMS = {
    "Abstand zum Hoch": "begriff-hoch-52w",
    "KGV": "begriff-kgv",
    "FCF-Marge": "begriff-fcf-marge",
    "ROIC": "begriff-roic",
    "Dividendenrendite": "begriff-dividendenrendite",
}
# A stored help is Streamlit's technical text; the field of the term only takes over how old the figure is.
_AS_OF = re.compile(r"Stand \d{2}\.\d{2}\.\d{4}(?:; kürzere Historie)?|Letzter Schlusskurs am \d{2}\.\d{2}\.\d{4}")
# Sub-areas without themes: one shows the signal card, the other has its own endpoint.
_SPECIAL = {SIGNAL_AREA: "signals", VALUATION_AREA: "valuation"}


def _key(name: str) -> str:
    """Turn the name of a tab or sub-area into the key the browser routes use.

    :param name: German name, for example "Ergebnisse & Erwartungen".
    :return: Key such as ``ergebnisse-erwartungen``.
    """
    text = name.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return "-".join(re.findall(r"[a-z0-9]+", text))


# Names of tab and sub-area per ``tab`` and ``sub`` query value, in display order.
AREAS = {
    _key(tab): {_key(group): (tab, group) for group in groups} for tab, groups in TAB_GROUPS.items()
}


def _adhoc_ticker(company: Company) -> str | None:
    """Return the verified public ticker of a company if the ad-hoc analysis takes this form."""
    try:
        return normalize_ticker(company.symbol) if company.symbol and not company.reason else None
    except ValueError:
        return None


def companies_view(companies: Iterable[Company]) -> dict[str, object]:
    """List the companies of the analysis tabs in Streamlit's order.

    :param companies: Stored companies, default picks first.
    :return: JSON-ready view model; a company with several origins is in the first group only.
        ``comparisons`` are the default picks Streamlit starts with, one more than fit, as the
        selected company cannot be compared with itself.
    """
    companies = tuple(companies)
    # By ``repr``, as Streamlit keys its options: the listing has to match, not only the symbol.
    keys = {repr(company.key): company.row_key for company in companies}
    entries = [
        {
            "key": company.row_key,
            "name": company.name,
            # All an ad-hoc assessment of this company sends (#342).
            "ticker": _adhoc_ticker(company),
            "group": next(
                (key for key, label in COMPANY_GROUPS.items() if label in company.origins), "standard"
            ),
        }
        for company in companies
    ]
    if not entries:
        return unavailable(NO_COMPANIES_MESSAGE)
    return {
        "available": True,
        "groups": [{"key": key, "label": label} for key, label in COMPANY_GROUPS.items()],
        "companies": entries,
        "comparisons": [
            keys[repr(company.key)] for company in DEFAULT_COMPANIES if repr(company.key) in keys
        ],
    }


def _controls(themes: Iterable[int]) -> list[str]:
    """Name the analysis controls the themes react to.

    :param themes: Theme numbers of a sub-area.
    :return: Those of ``compare``, ``currency``, ``total`` and ``months`` with an effect.
    """
    rules = [THEME_CONTROLS[number] for number in themes]
    effects = {
        "compare": any(rule.comparison for rule in rules),
        "currency": any(rule.currency for rule in rules),
        "total": any(rule.total for rule in rules),
        "months": any(rule.window for rule in rules),
    }
    return [name for name, effective in effects.items() if effective]


def help_view() -> dict[str, object]:
    """Return the help below the cards.

    Other than in Streamlit the operation is worded for the web app, and the glossary of key figures is left
    out: the marks and the handbook explain them.

    :return: JSON-ready view model with Markdown texts.
    """
    return {
        "usage": {"title": HELP_TITLE, "body": "\n\n".join((USAGE_TEXT, CONTEXT_TEXT, SOURCE_TEXT))},
        "glossary": [
            {"title": f"Glossar – {title}", "body": body}
            for title, body in glossary_sections() if title != "Kennzahlen"
        ],
    }


def navigation_view() -> dict[str, object]:
    """Describe tabs, sub-areas and their theme numbers.

    :return: JSON-ready view model; ``special`` marks the sub-areas that show no themes, and
        ``controls`` names the controls that change at least one theme of the sub-area.
    """
    return {
        "tabs": [
            {
                "key": _key(tab),
                "name": tab,
                "subs": [
                    {
                        "key": _key(group),
                        "name": group,
                        "special": _SPECIAL.get(group),
                        "themes": list(themes),
                        "controls": _controls(themes),
                    }
                    for group, themes in groups.items()
                ],
            }
            for tab, groups in TAB_GROUPS.items()
        ]
    }


def sub_area_themes(tab: str, sub: str) -> tuple[int, ...]:
    """Return the theme numbers of a sub-area.

    :param tab: Key of ``AREAS``.
    :param sub: Key of the sub-area within ``AREAS[tab]``.
    :return: Theme numbers in display order.
    """
    area, group = AREAS[tab][sub]
    return TAB_GROUPS[area][group]


def needs_comparisons(themes: Iterable[int]) -> bool:
    """Return whether one of the themes is drawn from the files of the comparison companies."""
    return any(THEME_CONTROLS[number].comparison for number in themes)


def _figure(figure: KeyFigure) -> dict[str, object]:
    """Build one key figure tile.

    :param figure: Stored key figure.
    :return: Cell with its label, ``term`` of the label and ``help``, the detail line of that term.
        An "n. v." has ``reason``; a figure stored without its own one falls back to its help.
    """
    delta = None
    if figure.delta is not None:
        # The stored change is text only: its sign is the tone, and "+0,0 %" has none.
        moved = re.search("[1-9]", figure.delta)
        tone = "neutral" if not moved else "down" if figure.delta.startswith("-") else "up"
        delta = {**_cell(figure.delta), "tone": tone}
    name = figure.label.partition(" · ")[0]
    # The label of the price names its currency: "Kurs in USD".
    term = "begriff-kursentwicklung" if name.split(" ")[0] == "Kurs" else FIGURE_TERMS.get(name)
    as_of = _AS_OF.search(figure.help)
    return {
        "label": figure.label,
        **({"term": term} if term else {}),
        **_cell(figure.value, reason=figure.reason or figure.help),
        "delta": delta,
        "chart": figure.chart or [],
        "chart_type": figure.chart_type,
        "help": as_of and as_of.group(),
    }


def _key_figures(header: KeyFiguresData | None) -> dict[str, object]:
    """Build the key figure row, or name why there is none.

    :param header: Stored key figures, ``None`` if the snapshot has none.
    :return: Tiles in display order and a German reason, which is ``None`` with tiles.
    """
    if header is None or not (header.figures or header.reason):
        return {"figures": [], "reason": "n. v. – Kennzahlen fehlen im Snapshot."}
    if header.reason is not None:
        return {"figures": [], "reason": header.reason}
    return {"figures": [_figure(figure) for figure in header.figures], "reason": None}


def _signal(field: CardField) -> dict[str, object]:
    """Build one signal field; "n. v." carries the reason of its stored code."""
    cell = _cell(field.value, reason=technical_reason_label(field.reason))
    if field.value.startswith(NOT_AVAILABLE):
        # The stored text goes on after "n. v.", which ``_cell`` takes for a value.
        cell["tone"] = "na"
    return {**_named(field.label, SIGNAL_TERMS), **cell, "detail": field.detail}


def _signals(card: SignalCardData | None) -> dict[str, object]:
    """Build the signal card, or name why there is none.

    :param card: Stored signal card, ``None`` if the snapshot has none.
    :return: Fields in display order, German reason without fields and the note below the card.
    """
    if card is None or not (card.fields or card.reason):
        card = SignalCardData((), "n. v. – Technische Signale fehlen im Snapshot.")
    return {
        "fields": [] if card.reason is not None else [_signal(field) for field in card.fields],
        "reason": card.reason,
        "note": SIGNAL_CARD_NOTE,
    }


def _theme_cell(value, kind: str, *, places: int | None = None, suffix: str = "") -> dict[str, object]:
    """Format a stored value for the web and preserve the original value for CSV."""
    if value is None:
        return _cell(NOT_AVAILABLE, reason=MISSING_PANEL_VALUE)
    if kind in ("date", "calendar_date"):
        display = date.fromisoformat(value[:10]).strftime("%d.%m.%Y")
    elif kind == "link":
        display = "Dokument öffnen"
    elif isinstance(value, bool):
        display = "Ja" if value else "Nein"
    elif kind in ("decimal", "number") or isinstance(value, (int, float)):
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("Expected a finite panel value.")
        if places is None:
            # Streamlit's tables show a float with at most four decimals; exact decimal values stay whole.
            if isinstance(value, float) and abs(value) >= 1e-4:
                number = Decimal(str(round(value, 4)))
            places = max(0, -number.as_tuple().exponent)
        with localcontext() as context:
            context.prec = max(context.prec, number.adjusted() + places + 2)
            display = _german(number, places)
        if suffix:
            display = f"{display} {suffix}"
        if type(value) is int and abs(value) >= 2**53:
            value = str(value)  # Keep the exported integer exact across JSON and JavaScript.
    else:
        display = str(value)
    return {**_cell(display, reason=MISSING_PANEL_VALUE), "value": value}


def _profile_texts(panel: dict) -> list[str]:
    """Describe each price level of a volume profile for the readout.

    :param panel: Stored ``hbar`` panel.
    :return: One German text per row of the panel, in stored order.
    :raises ValueError: Without the columns of the levels.
    """
    bars = panel["hbar"]
    lower, upper, volume = (
        panel["columns"].index(bars[role]) for role in ("lower_column", "upper_column", "value_column")
    )

    def shown(value: object, places: int) -> str:
        """Format one number of a level."""
        return _theme_cell(value, "number", places=places)["display"]

    return [
        f"Stufe {label} · {shown(row[lower], panel['precision'])}–{shown(row[upper], panel['precision'])} "
        f"{panel['y_title'] or ''} · {shown(row[volume], 0)} {panel['unit']}"
        for label, row in zip(panel["labels"], panel["rows"], strict=True)
    ]


def _signed(value: float, places: int) -> str:
    """Format a number in German notation with the sign of a change.

    :param value: Stored number.
    :param places: Number of decimal places.
    :return: Text such as ``+3,30``; what rounds to zero has no sign.
    """
    text = _german(Decimal(str(value)), places)
    return f"+{text}" if value > 0 and re.search("[1-9]", text) else text


def _heatmap_texts(panel: dict) -> dict:
    """Build every text of a heatmap, worded like the chart and hover labels of Streamlit.

    :param panel: Stored ``heatmap`` panel.
    :return: Axis labels, per cell its text and readout, and both ends of the colour scale.
    :raises TypeError: Without heatmap data.
    """
    matrix = panel["heatmap"]
    spec = matrix["text_format"]

    def name(value: object) -> str:
        """Write one axis label; numbers lose a trailing ``.0``."""
        return value if isinstance(value, str) else f"{value:g}".replace(".", ",")

    def shown(value: object) -> str:
        """Write the text of one cell: a stored text stays as it is."""
        if isinstance(value, str):
            return value
        if value is not None and spec:
            return format(value, spec).replace(".", ",")
        return _theme_cell(value, "number")["display"]

    def readout(row: str, column: str, value: object, shade: float | None) -> str:
        """Say one cell; a numeric cell names both axes, its value and the distance behind the colour."""
        place = f"{row} · {column}"
        if spec:
            place = f"{panel['y_title'] or ''}: {row} · {panel['x_title']}: {column}"
        if shade is None:
            return f"{place} · {NOT_AVAILABLE} ({MISSING_PANEL_VALUE})"
        if not spec:
            return f"{place} · {_signed(shade, 2)}%"
        exact = _theme_cell(value, "number", places=2, suffix=matrix["value_unit"])["display"]
        return f"{place} · Wert: {exact} · Abstand: {_signed(shade, 1)}%"

    columns, rows = [name(x) for x in matrix["x"]], [name(y) for y in matrix["y"]]
    return {
        "columns": columns,
        "rows": rows,
        "cells": [
            [
                {"text": shown(value), "readout": readout(row, column, value, shade)}
                for column, value, shade in zip(columns, texts, shades, strict=True)
            ]
            for row, texts, shades in zip(rows, matrix["text"], matrix["z"], strict=True)
        ],
        "low": f"{_signed(matrix['zmin'], 0)}{matrix['colorbar_suffix']}",
        "high": f"{_signed(matrix['zmax'], 0)}{matrix['colorbar_suffix']}",
    }


def _panel_view(panel: dict) -> dict | None:
    """Build readouts and details for a panel drawn by the web renderer."""
    if panel["kind"] not in ("line", "bar", "stack", "scatter", "candle", "heatmap", "waterfall", "hbar", "table"):
        return None
    series = panel["series"]
    x_type = panel["x_type"]
    explicit = bool(panel["columns"]) or panel["kind"] == "table"
    label_type = (panel["label_type"] or x_type) if explicit else x_type
    label = panel["x_name"] or ("Datum" if label_type == "date" else "Index")
    if explicit:
        columns = panel["columns"]
        types = [label_type, *panel["column_types"]]
        rows = [[x, *row] for x, row in zip(panel["labels"], panel["rows"], strict=True)]
    else:
        columns = [item["name"] for item in series]
        types = [label_type, *(["number"] * len(series))]
        # Match repeated coordinates by occurrence, while keeping each series' gaps.
        by_x = {}
        for column, item in enumerate(series, 1):
            counts = {}
            for x, y in zip(item["x"], item["y"], strict=True):
                matches = by_x.setdefault(x, [])
                occurrence = counts.get(x, 0)
                counts[x] = occurrence + 1
                if occurrence == len(matches):
                    matches.append([x, *([None] * len(series))])
                matches[occurrence][column] = y
        rows = [row for matches in by_x.values() for row in matches]
    suffix = panel["hover_unit"]
    if suffix is None:
        suffix = panel["unit"] if panel["y_title"] is None else panel["y_title"]
    x_values = dict.fromkeys(x for item in series for x in item["x"])
    x_values.update(dict.fromkeys(item["x"] for item in panel["overlays"] if item["kind"] == "marker"))
    view = {
        "x_values": [_theme_cell(x, x_type) for x in x_values],
        "hover": [
            [_theme_cell(y, "number", places=panel["precision"], suffix=(
                panel["y2_title"] if item["pane"] or item["axis"] == "y2" else suffix
            )) for y in item["y"]]
            for item in series
        ],
        "details": {
            "columns": [label, *columns], "types": types,
            "rows": [[_theme_cell(value, kind) for value, kind in zip(row, types, strict=True)] for row in rows],
        },
    }
    if panel["kind"] == "hbar":
        view["profile"] = _profile_texts(panel)
    elif panel["kind"] == "heatmap":
        view["heatmap"] = _heatmap_texts(panel)
    elif panel["kind"] == "waterfall":
        view["hover"] = [[
            _theme_cell(step["value"], "number", places=panel["precision"], suffix=suffix)
            for step in panel["steps"]
        ]]
    return view


def _theme_view(theme: ThemeData) -> dict:
    """Keep the stored drawing hints and add web-only presentation data."""
    data = json.loads(theme.to_json())
    data["panel_views"] = [_panel_view(panel) for panel in data["panels"]]
    data["term"] = THEME_TERMS.get(theme.number)
    if theme.number == SEC_EVENTS_TOPIC:
        # As in Streamlit: the running number of a filing says nothing.
        for view in data["panel_views"]:
            details = view["details"]
            for line in (details["columns"], details["types"], *details["rows"]):
                del line[0]
    return data


def _theme(
    number: int, results: Mapping[str, str], comparisons: list[ComparisonData],
    currency: str, total: bool, months: int, *, demo: bool,
) -> dict[str, object]:
    """Return one theme in its stored form; one that cannot be read becomes unavailable.

    :param number: Theme number.
    :param results: Stored analysis results of the selected company.
    :param comparisons: Variants of the selected company and its peers, empty without peers.
    :param currency: Comparison currency.
    :param total: Whether the return basis includes dividends.
    :param months: Window in months.
    :param demo: Whether the data is synthetic, which the source must say.
    :return: JSON form of ``ThemeData``.
    """
    try:
        theme = stored_theme(number, results, comparisons, currency, total, months)
        # Streamlit's card shows the first sentence of the note when there is no takeaway.
        theme.takeaway = theme.takeaway or note_sentence(theme.note)
        if demo:
            theme.source = "Synthetische Demonstration"
        return _theme_view(theme)
    except (*DATA_ERRORS, InvalidOperation, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, AnalysisUnavailable) else GENERIC_FAILURE
        return _theme_view(ThemeData(number, TITLES[number], status="unavailable", reason=reason))


def analysis_view(
    company: Company,
    results: Mapping[str, str],
    figures: KeyFiguresData | None,
    signals: SignalCardData | None,
    peers: Sequence[tuple[str, str, Mapping[str, str]]],
    tab: str,
    sub: str,
    *,
    currency: str,
    total: bool,
    months: int,
    demo: bool,
) -> dict[str, object]:
    """Build everything one sub-area shows for one company.

    :param company: Selected company.
    :param results: Its stored analysis results.
    :param figures: Its stored key figures.
    :param signals: Its stored signal card.
    :param peers: Symbol, name and stored results per comparison company, empty results if missing.
    :param tab: Key of ``AREAS``.
    :param sub: Key of the sub-area within ``AREAS[tab]``.
    :param currency: Entry of ``CURRENCIES``.
    :param total: Whether the return basis includes dividends.
    :param months: Entry of ``COMPARISON_WINDOWS``.
    :param demo: Whether the data is synthetic.
    :return: JSON-ready view model.
    """
    comparisons = [
        stored_comparison(symbol, name, stored, currency, total)
        for symbol, name, stored in ((company.symbol, company.name, results), *peers)
    ] if peers else []
    return {
        "available": True,
        "company": {
            "key": company.row_key,
            "name": company.name,
            "symbol": company.symbol,
            "currency": company.currency,
        },
        "tab": tab,
        "sub": sub,
        "key_figures": _key_figures(figures),
        "signals": _signals(signals) if AREAS[tab][sub][1] == SIGNAL_AREA else None,
        "themes": [
            _theme(number, results, comparisons, currency, total, months, demo=demo)
            for number in sub_area_themes(tab, sub)
        ],
    }
