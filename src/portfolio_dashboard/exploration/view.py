"""Company analysis within the existing authorized Streamlit dashboard shell.

Layout follows the start page: company heading with pickers, a KPI row, one
fixed control bar and all topics of the chosen area as cards in a 2-column grid.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from .. import handbook_view
from ..refresh import _format_timestamp
from ..snapshot_source import SnapshotCoordinator, SnapshotError
from ..widget_state import keep_state
from .charts import (
    DATA_ERRORS,
    FILINGS_AREA,
    FUNDAMENTAL_AREA,
    GENERIC_FAILURE,
    SEC_EVENTS_TOPIC,
    SENTIMENT_AREA,
    SIGNAL_AREA,
    TAB_GROUPS,
    TECHNIK_AREA,
    TITLES,
    VALUATION_AREA,
    AnalysisUnavailable,
)
from .comparison import COMPARISON_WINDOWS as MONTHS
from .comparison import ComparisonData, render_comparison
from .selection import DEFAULT_COMPANIES, Company
from .signal_card_data import SignalCardData
from .summary import note_sentence
from .theme_data import THEME_CONTROLS, ThemeData, render_theme, slice_window

AREAS = (TECHNIK_AREA, FUNDAMENTAL_AREA, SENTIMENT_AREA)
GROUP_KEYS = {tab: f"exploration.group.{tab.lower()}" for tab in TAB_GROUPS}
CURRENCY_KEY = "exploration.currency"
RETURN_KEY = "exploration.return"
MONTHS_KEY = "exploration.months"

COMPANY_KEY = "exploration.company"
COMPARE_KEY = "exploration.comparisons"
# Retain the selection when Streamlit removes widgets from hidden areas.
WIDGET_KEYS = (*GROUP_KEYS.values(), CURRENCY_KEY, RETURN_KEY, MONTHS_KEY, COMPANY_KEY, COMPARE_KEY)

# Topics whose method needs more than the card's takeaway: handbook passage(s) per topic.
HANDBOOK_SECTIONS: dict[int, str | tuple[str, ...]] = {
    7: "kursrisiko",
    8: "kursrisiko",
    12: "kgv",
    19: "optionen",
    21: "roic",
    27: "reverse-dcf",
    30: ("trend", "unterstuetzungen", "widerstaende", "kreuzungen"),
    31: "rsi",
    32: "macd",
    33: "relative-staerke",
    34: "bollinger-baender",
    35: "atr-stop-abstand",
    36: "relatives-volumen",
    37: "on-balance-volume",
    38: "volumenprofil",
    SEC_EVENTS_TOPIC: "sec-meldungen",
}

CARD_HEIGHT = 280
RETURN_BASES = ("Gesamtrendite-Näherung", "Kursrendite")
PLOTLY_CONFIG = {"displaylogo": False, "scrollZoom": False}


def render(
    *, tab=TECHNIK_AREA, demo=True,
    valuation: Callable[[], None] | None = None,
    snapshot: SnapshotCoordinator | None = None,
):
    """Render the analysis area below the dashboard header from a snapshot.

    :param tab: analysis tab selected in the dashboard
    :param demo: True uses synthetic data only
    :param valuation: optional renderer for Fundamental’s valuation sub-area
    :param snapshot: published snapshot for company and chart data
    :return: None
    """
    groups = tuple(g for g in TAB_GROUPS[tab] if g != VALUATION_AREA or valuation is not None)
    group_key = GROUP_KEYS[tab]
    if group_key in st.session_state and st.session_state[group_key] not in groups:
        del st.session_state[group_key]
    group = st.segmented_control(
        "Bereich", groups, default=groups[0], key=group_key, required=True
    ) or groups[0]
    if group == VALUATION_AREA:
        valuation()
        return

    if snapshot is None:
        keep_state((CURRENCY_KEY, RETURN_KEY, MONTHS_KEY, COMPANY_KEY, COMPARE_KEY))
        st.info("Keine Unternehmen im Snapshot verfügbar.")
    else:
        _render_snapshot_analysis(snapshot, tab, group, demo)
    st.divider()
    glossary = Path(__file__).with_name("glossary.md").read_text(encoding="utf-8")
    for section in ("\n" + glossary).split("\n## ")[1:]:
        title, _, body = section.partition("\n")
        with st.expander(f"Glossar – {title}"):
            st.markdown(body.strip())


def _pick_companies(companies):
    """Render company and comparison pickers.

    :param companies: selectable companies keyed by ``repr(key)``
    :return: (company, comparisons)
    """
    if st.session_state.get(COMPANY_KEY) not in companies:
        st.session_state.pop(COMPANY_KEY, None)
    selected = st.selectbox(
        "Unternehmen",
        list(companies),
        format_func=lambda key: companies[key].label,
        key=COMPANY_KEY,
    )
    company = companies[selected]
    if company.reason:
        return company, ()
    candidates = {
        key: c
        for key, c in companies.items()
        if c.symbol != company.symbol and not c.reason
    }
    current = st.session_state.get(COMPARE_KEY)
    if current is not None:
        st.session_state[COMPARE_KEY] = [key for key in current if key in candidates]
    compare_keys = st.multiselect(
        "Vergleichswerte (max. 3)",
        list(candidates),
        default=(
            [repr(c.key) for c in DEFAULT_COMPANIES if repr(c.key) in candidates][:3]
            if current is None
            else None
        ),
        format_func=lambda key: candidates[key].label,
        max_selections=3,
        key=COMPARE_KEY,
    )
    return company, tuple(candidates[key] for key in compare_keys)


def stored_companies(snapshot: SnapshotCoordinator) -> dict[str, Company]:
    """Return stored companies with default picks first, keyed by ``repr(key)``.

    :param snapshot: Snapshot coordinator exposing stored companies.
    :return: Ordered mapping from widget key string to ``Company``.
    """
    origin_labels = {"default": "Standardauswahl", "depot": "Depot", "watchlist": "Watchlist"}
    preferred = {company.symbol: i for i, company in enumerate(DEFAULT_COMPANIES)}
    stored = sorted(snapshot.companies, key=lambda company: preferred.get(company.yahoo_symbol, len(preferred)))
    companies = {}
    for item in stored:
        company = Company(
            item.name, item.yahoo_symbol, item.exchange, item.currency,
            tuple(origin_labels.get(origin, origin) for origin in item.sources), item.key, item.scale,
        )
        companies[repr(company.key)] = company
    return companies


def selected_company_key(snapshot: SnapshotCoordinator, state: Mapping[str, object]) -> str | None:
    """Return the backend row key of the company currently shown on analysis tabs.

    :param snapshot: Snapshot coordinator exposing stored companies.
    :param state: Streamlit session state mapping.
    :return: Safe company key string, or ``None`` if no companies are available.
    """
    companies = stored_companies(snapshot)
    if not companies:
        return None
    selected = state.get(COMPANY_KEY)
    if selected not in companies:
        selected = next(iter(companies))
    return companies[selected].row_key


def _render_snapshot_analysis(snapshot: SnapshotCoordinator, tab: str, group: str, demo: bool) -> None:
    """Draw the selected company's stored views and load peers for comparison cards."""
    companies = stored_companies(snapshot)
    controls = (CURRENCY_KEY, RETURN_KEY, MONTHS_KEY)
    if not companies:
        keep_state((*controls, COMPANY_KEY, COMPARE_KEY))
        st.info("Keine Unternehmen im Snapshot verfügbar.")
        return
    heading, pickers = st.columns((3, 2), vertical_alignment="center")
    with pickers:
        company, comparisons = _pick_companies(companies)
    with heading:
        st.header(company.name, anchor=False)
        st.caption(" · ".join(item for item in (tab, company.symbol, company.currency) if item))
    if demo:
        st.info("Nur synthetische Beispieldaten.")
    try:
        results = snapshot.analysis_results(company.row_key)
        if not results:
            keep_state(controls)
            st.info(
                f"Analysedaten noch nicht berechnet · Letzter Lauf: {_format_timestamp(snapshot.last_run_at)}"
            )
            return
        figures, signal = snapshot.analysis_header(company.row_key)
    except SnapshotError as exc:
        keep_state(controls)
        st.warning(str(exc))
        return
    if figures is not None and (figures.figures or figures.reason):
        _render_key_figures(figures)
    else:
        st.caption("n. v. – Kennzahlen fehlen im Snapshot.")
    st.divider()
    if group == SIGNAL_AREA:
        keep_state(controls)
        render_signal_card(signal or SignalCardData((), "n. v. – Technische Signale fehlen im Snapshot."))
        return
    if group == FILINGS_AREA:
        keep_state(controls)
        currency, total, months = "EUR", True, 12
    else:
        currency, total, months = _render_controls()

    topics = TAB_GROUPS[tab][group]
    comparison_data = []
    if comparisons and any(THEME_CONTROLS[topic].comparison for topic in topics):
        name = f"comparison:{currency}:{'total' if total else 'price'}"
        for item in (company, *comparisons):
            try:
                variants = results if item is company else snapshot.analysis_results(item.row_key)
                comparison_data.append(ComparisonData.from_json(variants[name]))
            except (SnapshotError, KeyError, TypeError, ValueError, RecursionError):
                comparison_data.append(ComparisonData(
                    item.symbol, item.name, currency, total,
                    reason=f"n. v. – Vergleichsdaten für {item.name} fehlen oder sind ungültig.",
                ))

    def draw(topic):
        """Draw one stored theme with the current controls."""
        _draw_card(
            topic, demo,
            lambda: _stored_theme(topic, results, comparison_data, currency, total, months),
            lambda analysis: analysis.takeaway or note_sentence(analysis.note),
        )

    if group == FILINGS_AREA:
        draw(SEC_EVENTS_TOPIC)
    else:
        _render_cards(topics, draw)


def _stored_theme(topic, results, comparisons, currency, total, months):
    """Select and render a stored variant or assemble the requested comparison."""
    controls = THEME_CONTROLS[topic]
    if controls.comparison and comparisons:
        return render_theme(render_comparison(topic, comparisons, months))
    name = f"theme:{topic}:{controls.variant(currency, total, months)}"
    if name not in results:
        raise AnalysisUnavailable("n. v. – Thema fehlt im Snapshot.")
    theme = ThemeData.from_json(results[name])
    return render_theme(slice_window(theme, months) if controls.window == "slice" else theme)


def _render_cards(topics, draw):
    """Arrange topic cards and the control legend in the shared grid."""
    for start in range(0, len(topics), 2):
        columns = st.columns(2)
        for column, topic in zip(columns, topics[start : start + 2]):
            with column:
                draw(topic)
    with st.expander("Bedienung und Einordnung"):
        st.markdown(
            "Hover zeigt Einzelwerte. Ziehen zoomt in den Chart; Doppelklick setzt den Ausschnitt zurück. Ein Klick auf einen Legendeneintrag blendet die Reihe aus. Weitere Panels, alle Werte als Tabelle und der CSV-Download stehen in jeder Karte unter ‚Details‘."
        )
        st.markdown(
            "Geschäftszahlen verwenden die gemeldete Berichtswährung und die jeweiligen Perioden. Nicht angebundene Datenquellen bleiben als solche sichtbar. Währung, Renditebasis und Zeitraum gelten für Kurs- und Marktvergleiche. Snapshot-Daten wie Analysten und Optionen sind keine historische Zeitreihe. Die ursprünglichen V1–V4-Analysen bleiben unverändert in der Financial Pipeline."
        )
        st.markdown(
            "[Originalanalyse und Methodik](https://github.com/FelixSchramm/real-time-stock-market-pipeline/tree/52133fcaba5a734567880cab191a826d1ade6bab/data_exploration/v4)"
        )


def _render_key_figures(header):
    """Render the KPI row; any failure leaves the tiles at "n. v.".

    :param header: prepared key figures
    :return: None
    """
    if header.reason is not None:
        st.caption(header.reason)
        return
    figures = header.figures
    for column, figure in zip(st.columns(len(figures)), figures):
        column.metric(
            figure.label,
            figure.value,
            figure.delta,
            chart_data=figure.chart,
            chart_type=figure.chart_type,
            help=figure.help,
        )


def render_signal_card(card: SignalCardData) -> None:
    """Render the stored technical signal fields or their unavailable warning.

    :param card: signal card data
    :return: None
    """
    if card.reason is not None:
        st.warning(card.reason)
        return
    fields = card.fields
    with st.container(border=True):
        st.markdown("**Technische Signale**")
        for start in range(0, len(fields), 3):
            row = zip(st.columns(3), fields[start : start + 3])
            for index, (column, field) in enumerate(row, start):
                with column:
                    with handbook_view.hinted(field.anchor, key=f"exploration-signal-{index}"):
                        st.markdown(field.label, width="content")
                    st.markdown(f"**{field.value}**")
                    if field.detail:
                        st.caption(field.detail)
        st.caption(
            "Berechnung wie in Depot und Watchlist aus den Schlusskursen in Handelswährung, "
            "unabhängig von der Währungsauswahl. Keine Anlageempfehlung."
        )


def _months_label(months):
    """Label a comparison window: "6 Monate", "1 Jahr", "3 Jahre".

    :param months: window length in months
    :return: German label
    """
    if months % 12:
        return f"{months} Monate"
    return f"{months // 12} Jahr" + ("e" if months > 12 else "")


def _render_controls():
    """Render the fixed control bar valid for every chart of the page.

    :return: (currency, total, months)
    """
    controls = st.columns((1, 2, 2))
    with controls[0]:
        currency = (
            st.segmented_control(
                "Währung",
                ("EUR", "USD"),
                default="EUR",
                key=CURRENCY_KEY,
                required=True,
            )
            or "EUR"
        )
    with controls[1]:
        basis = (
            st.segmented_control(
                "Renditebasis",
                RETURN_BASES,
                default=RETURN_BASES[0],
                key=RETURN_KEY,
                required=True,
            )
            or RETURN_BASES[0]
        )
    with controls[2]:
        months = (
            st.segmented_control(
                "Zeitraum",
                MONTHS,
                default=12,
                format_func=_months_label,
                key=MONTHS_KEY,
                required=True,
            )
            or 12
        )
    st.caption(
        "Währung, Renditebasis und Zeitraum gelten für Kurs- und Marktvergleiche. "
        "„Trend und Unterstützungen“, „RSI (14)“, „MACD“ und „Volatilität“ nutzen "
        "splitbereinigte Kurse in Handelswährung (Zeitraum gilt). „Kurs in Euro“ und „Kurs und "
        "Quartalsergebnisse“ zeigen stets den "
        "splitbereinigten, nicht dividendenbereinigten Kurs in EUR (Zeitraum gilt). "
        "Die Kerzen zeigen 60 Handelstage und das Volumenprofil 252 Handelstage in Handelswährung. "
        "Der Zeitraum gilt für relatives Volumen und OBV. „Reaktion auf Quartalszahlen“ zeigt "
        "USD-Gesamtrenditen über die volle Historie, das KGV die volle Historie, "
        "Dividenden fünf Jahre, Monatsrenditen die letzten zwölf vollständigen Monate. "
        "Geschäftszahlen bleiben in Berichtswährung."
    )
    return currency, basis == RETURN_BASES[0], months


def _draw_card(topic, demo, load, takeaway_text, errors=None):
    """Draw a prepared chart or table with its takeaway and details."""
    with st.container(border=True):
        if topic in HANDBOOK_SECTIONS:
            sections = HANDBOOK_SECTIONS[topic]
            anchors = (sections,) if isinstance(sections, str) else sections
            with handbook_view.hinted(*anchors, key=f"exploration-{topic}"):
                st.markdown(f"**{TITLES[topic]}**", width="content")
        else:
            st.markdown(f"**{TITLES[topic]}**")
        try:
            analysis = load()
        except (*DATA_ERRORS, RecursionError) as exc:
            reason = str(exc) if isinstance(exc, AnalysisUnavailable) else GENERIC_FAILURE
            st.warning(reason)
            if reason == GENERIC_FAILURE and errors:
                with st.expander("Datenstatus"):
                    for resource, reason in errors.items():
                        st.write(f"{resource}: {reason}")
            return
        table_options = {}
        if topic == SEC_EVENTS_TOPIC:
            table_options = {
                "hide_index": True,
                "column_config": {
                    "Datum": st.column_config.DateColumn(format="DD.MM.YYYY"),
                    "Link": st.column_config.LinkColumn(display_text="Dokument öffnen"),
                },
            }
        main = next(
            (i for i, p in enumerate(analysis.panels) if p.figure is not None), None
        )
        if main is not None:
            _chart(analysis.panels[main].figure, f"exploration.{topic}.{main}")
        else:
            st.dataframe(analysis.panels[0].data, width="stretch", height=CARD_HEIGHT, **table_options)
        try:
            takeaway = takeaway_text(analysis)
        except DATA_ERRORS:
            takeaway = note_sentence(analysis.note)
        st.caption(takeaway)
        with st.expander("Details"):
            st.caption(
                "Quelle: "
                + ("Synthetische Demonstration" if demo else analysis.source)
                + " · "
                + analysis.note
            )
            for index, panel in enumerate(analysis.panels):
                st.markdown(f"**{panel.title}**")
                if panel.figure is not None and index != main:
                    _chart(panel.figure, f"exploration.{topic}.{index}")
                st.dataframe(panel.data, width="stretch", **table_options)
                st.download_button(
                    "CSV herunterladen",
                    panel.data.to_csv().encode("utf-8-sig"),
                    file_name=f"analyse_{topic:02d}_{index}.csv",
                    mime="text/csv",
                    key=f"exploration.csv.{topic}.{index}",
                )


def _chart(figure, key):
    """Show a copy of a topic figure at card height.

    :param figure: Plotly figure from ``render_theme``
    :param key: unique widget key
    :return: None
    """
    card = go.Figure(figure)
    card.update_layout(height=CARD_HEIGHT, margin=dict(l=8, r=12, t=40, b=24))
    st.plotly_chart(card, theme=None, width="stretch", key=key, config=PLOTLY_CONFIG)
