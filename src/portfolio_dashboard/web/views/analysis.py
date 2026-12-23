"""View models of the analysis tabs Technik, Fundamental and Sentiment (#229).

Pure functions: stored analysis results in, JSON-ready mappings out. Which themes a sub-area
shows comes from ``charts.TAB_GROUPS``, which variant answers the controls from
``comparison.stored_theme``, as in Streamlit. A theme is its ``ThemeData`` as stored, so its
numbers are plain chart data; key figures and signal fields are value cells of ``views.depot``.
Their texts are stored preformatted, so these cells have no ``value``.
"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence

from portfolio_dashboard.exploration.charts import (
    DATA_ERRORS,
    GENERIC_FAILURE,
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
from portfolio_dashboard.exploration.key_figures_data import KeyFigure, KeyFiguresData
from portfolio_dashboard.exploration.selection import Company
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
from portfolio_dashboard.treemap import NOT_AVAILABLE, technical_reason_label
from portfolio_dashboard.web.views.depot import _cell, _hints, unavailable

CURRENCIES = ("EUR", "USD")
MAX_COMPARISONS = 3
NO_COMPANIES_MESSAGE = "Keine Unternehmen im Snapshot verfügbar."
# Group keys of the company picker with their labels, in display order.
COMPANY_GROUPS = {"depot": "Depot", "watchlist": "Watchlist", "standard": "Standardauswahl"}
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


def companies_view(companies: Iterable[Company]) -> dict[str, object]:
    """List the companies of the analysis tabs in Streamlit's order.

    :param companies: Stored companies, default picks first.
    :return: JSON-ready view model; a company with several origins is in the first group only.
    """
    entries = [
        {
            "key": company.row_key,
            "name": company.name,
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
    }


def navigation_view() -> dict[str, object]:
    """Describe tabs, sub-areas and their theme numbers.

    :return: JSON-ready view model; ``special`` marks the sub-areas that show no themes.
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
    """Build one key figure tile; its help text names the reason of an "n. v."."""
    delta = None
    if figure.delta is not None:
        # The stored change is text only: its sign is the tone, and "+0,0 %" has none.
        moved = re.search("[1-9]", figure.delta)
        tone = "neutral" if not moved else "down" if figure.delta.startswith("-") else "up"
        delta = {**_cell(figure.delta), "tone": tone}
    return {
        "label": figure.label,
        **_cell(figure.value, reason=figure.help),
        "delta": delta,
        "chart": figure.chart or [],
        "chart_type": figure.chart_type,
        "help": figure.help,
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
    return {"label": field.label, **cell, "detail": field.detail, "hints": _hints(field.anchor)}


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
        return json.loads(theme.to_json())
    except (*DATA_ERRORS, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, AnalysisUnavailable) else GENERIC_FAILURE
        return json.loads(
            ThemeData(number, TITLES[number], status="unavailable", reason=reason).to_json()
        )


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
