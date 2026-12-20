"""Company analysis within the existing authorized Streamlit dashboard shell.

Layout follows the start page: company heading with pickers, a KPI row, one
fixed control bar and all topics of the chosen area as cards in a 2-column grid.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path

import pandas as pd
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
    build,
)
from .comparison import COMPARISON_WINDOWS as MONTHS
from .comparison import ComparisonData, render_comparison
from .data import fetch
from .demo import demo_bundle
from .selection import (
    DEFAULT_COMPANIES,
    Catalog,
    Company,
    combine_companies,
    demo_catalog,
)
from .signal_card_data import SignalCardData
from .summary import compute_key_figures, headline, note_sentence
from .technical_card import compute_signal_card
from .theme_data import THEME_CONTROLS, ThemeData, render_theme, slice_window

AREAS = (TECHNIK_AREA, FUNDAMENTAL_AREA, SENTIMENT_AREA)
STATE = "exploration.snapshot"
GROUP_KEYS = {tab: f"exploration.group.{tab.lower()}" for tab in TAB_GROUPS}
CURRENCY_KEY = "exploration.currency"
RETURN_KEY = "exploration.return"
MONTHS_KEY = "exploration.months"

CATALOG_KEY = "exploration.catalog"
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
    *, tab=TECHNIK_AREA, demo=True, refresh_clicked=False, load_companies=None,
    valuation: Callable[[], None] | None = None,
    sec_user_agent: str | None = None,
    snapshot: SnapshotCoordinator | None = None,
):
    """Render the analysis area below the dashboard header.

    :param tab: analysis tab selected in the dashboard
    :param demo: True uses synthetic data only
    :param refresh_clicked: reload the company list and the current analysis
    :param load_companies: callable reading the Sheet catalog, or None
    :param valuation: optional renderer for Fundamental’s valuation sub-area
    :param sec_user_agent: SEC User-Agent for live snapshots
    :param snapshot: optional published snapshot for company and chart data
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

    if snapshot is not None:
        _render_snapshot_analysis(snapshot, tab, group, demo)
    else:
        _render_analysis(
            tab=tab, group=group, demo=demo, refresh_clicked=refresh_clicked,
            load_companies=load_companies, sec_user_agent=sec_user_agent,
        )
    st.divider()
    glossary = Path(__file__).with_name("glossary.md").read_text(encoding="utf-8")
    for section in ("\n" + glossary).split("\n## ")[1:]:
        title, _, body = section.partition("\n")
        with st.expander(f"Glossar – {title}"):
            st.markdown(body.strip())


def _load_catalog(*, demo, refresh_clicked, load_companies, catalog_key):
    """Read the company list once per session or on explicit refresh.

    :param demo: use the synthetic catalog
    :param refresh_clicked: force a new read
    :param load_companies: Sheet loader or None
    :param catalog_key: session key including the mode suffix
    :return: Catalog
    """
    if catalog_key not in st.session_state or refresh_clicked:
        previous = st.session_state.get(catalog_key, Catalog())
        if demo:
            st.session_state[catalog_key] = demo_catalog()
        elif load_companies is None:
            st.session_state[catalog_key] = Catalog(
                notes=(
                    "Sheet-Anbindung ist nicht eingerichtet. Die Standardauswahl bleibt verfügbar.",
                )
            )
        else:
            with st.spinner("Unternehmensliste aus dem Sheet wird gelesen …"):
                try:
                    st.session_state[catalog_key] = load_companies(previous)
                except Exception:
                    st.session_state[catalog_key] = replace(
                        previous,
                        notes=(
                            "Sheet-Liste konnte nicht geladen werden. Standardauswahl und zuvor geladene Einträge bleiben verfügbar. ‚Aktualisieren‘ versucht es erneut.",
                        ),
                    )
    return st.session_state.get(catalog_key, Catalog())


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


def _load_bundle(*, demo, refresh_clicked, company, comparisons, mode, sec_user_agent):
    """Load or reuse the session snapshot of the selection.

    :param demo: synthetic data only
    :param refresh_clicked: force a new provider request
    :param company: selected company
    :param comparisons: comparison companies
    :param mode: ".demo" or ".live" session suffix
    :param sec_user_agent: SEC User-Agent for live snapshots
    :return: (bundle or None, failure text or None)
    """
    signature = (company, comparisons)
    snapshots = st.session_state.setdefault(STATE + mode, {})
    failures = st.session_state.setdefault(STATE + ".failures" + mode, {})
    if refresh_clicked or (signature not in snapshots and signature not in failures):
        with st.spinner("Analysedaten der gewählten Aktie werden geladen …"):
            try:
                result = (
                    demo_bundle(company, comparisons)
                    if demo
                    else fetch(company, comparisons, sec_user_agent=sec_user_agent)
                )
                if (
                    result.get("symbol") == company.symbol
                    and not result["prices"].get(company.symbol, pd.DataFrame()).empty
                ):
                    snapshots[signature] = result
                    failures.pop(signature, None)
                    # Bound memory usage without sharing data across sessions.
                    while len(snapshots) > 8:
                        del snapshots[next(iter(snapshots))]
                else:
                    failures[signature] = (
                        "n. v. – Kurse fehlen oder passen nicht zur Zuordnung. Ein vorhandener Stand dieser Auswahl bleibt erhalten. ‚Aktualisieren‘ versucht es erneut."
                    )
            except Exception:
                failures[signature] = (
                    "n. v. – Abruf fehlgeschlagen. Ein vorhandener Stand dieser Auswahl bleibt erhalten. ‚Aktualisieren‘ versucht es erneut."
                )
            while len(failures) > 8:
                del failures[next(iter(failures))]
    return snapshots.get(signature), failures.get(signature)


def _render_analysis(*, tab, group, demo, refresh_clicked, load_companies, sec_user_agent):
    """Render the shared selection and the topic cards for the active tab."""
    mode = ".demo" if demo else ".live"
    catalog = _load_catalog(
        demo=demo,
        refresh_clicked=refresh_clicked,
        load_companies=load_companies,
        catalog_key=CATALOG_KEY + mode,
    )
    companies = {
        repr(c.key): c for c in combine_companies(DEFAULT_COMPANIES, catalog.companies)
    }
    heading, pickers = st.columns((3, 2), vertical_alignment="center")
    with pickers:
        company, comparisons = _pick_companies(companies)
    with heading:
        st.header(company.name, anchor=False)
        details = [company.symbol, company.currency, "Yahoo Finance"]
        st.caption(f"{tab} · " + " · ".join(str(item) for item in details if item))
    if demo:
        st.info(
            "Nur synthetische Beispieldaten – auch für Microsoft, Oracle, Alibaba und SAP. Kein Sheet-, Yahoo- oder SEC-Zugriff."
        )
    for note in catalog.notes:
        st.warning(note)
    controls = (CURRENCY_KEY, RETURN_KEY, MONTHS_KEY)
    if company.reason:
        keep_state((*controls, COMPARE_KEY))
        st.info(company.reason)
        return
    bundle, failure = _load_bundle(
        demo=demo,
        refresh_clicked=refresh_clicked,
        company=company,
        comparisons=comparisons,
        mode=mode,
        sec_user_agent=sec_user_agent,
    )
    if failure:
        st.warning(failure)
    if bundle is None:
        keep_state(controls)
        st.info(
            "Für diese Auswahl sind noch keine Analysedaten verfügbar. Über ‚Aktualisieren‘ kannst du den Abruf erneut starten."
        )
        return
    stamp = pd.Timestamp(bundle["retrieved_at"])
    stamps = [
        f"{'Synthetischer Stand' if demo else 'Abrufstand'}: {stamp:%d.%m.%Y, %H:%M UTC}"
    ]
    for label, listed in (
        ("Depot", catalog.depot_at),
        ("Watchlist", catalog.watchlist_at),
    ):
        if listed:
            stamps.append(f"Listenstand {label}: {listed:%d.%m.%Y, %H:%M UTC}")
    st.caption(
        " · ".join(stamps) + " · Originalanalyse: Financial Pipeline V4 · CI 1.3"
    )
    if not demo and pd.Timestamp.now(tz="UTC") - stamp > pd.Timedelta(hours=1):
        st.warning(
            "Dieser Snapshot ist älter als eine Stunde. ‚Aktualisieren‘ lädt einen neuen Stand."
        )
    _render_key_figures(compute_key_figures(bundle))
    st.divider()
    if group == SIGNAL_AREA:
        # The card uses the listing's trading currency; the bar's controls stay remembered.
        keep_state(controls)
        render_signal_card(compute_signal_card(bundle))
        return
    if group == FILINGS_AREA:
        keep_state(controls)
        _render_card(SEC_EVENTS_TOPIC, bundle, demo)
        return
    currency, total, months = _render_controls()
    comparison_variants = {}
    _render_cards(
        TAB_GROUPS[tab][group],
        partial(
            _render_card, bundle=bundle, demo=demo, currency=currency, total=total,
            months=months, comparison_variants=comparison_variants,
        ),
    )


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


def _render_card(topic, bundle, demo, *, currency="EUR", total=True, months=12, comparison_variants=None):
    """Render one topic: main chart, takeaway and collapsed details.

    :param topic: topic number in ``TITLES``
    :param bundle: analysis bundle
    :param currency: comparison currency
    :param total: True for the total-return approximation
    :param months: comparison window in months
    :param demo: label the source as synthetic
    :param comparison_variants: per-company variants for the current page render
    :return: None
    """
    symbol = bundle["symbol"]
    _draw_card(
        topic, demo,
        lambda: build(topic, bundle, currency, total, months, comparison_variants=comparison_variants),
        lambda analysis: headline(analysis, (symbol, bundle.get("names", {}).get(symbol))),
        bundle.get("errors"),
    )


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
    """Show a copy of a topic figure at card height; charts.py stays untouched.

    :param figure: Plotly figure from ``charts.build``
    :param key: unique widget key
    :return: None
    """
    card = go.Figure(figure)
    card.update_layout(height=CARD_HEIGHT, margin=dict(l=8, r=12, t=40, b=24))
    st.plotly_chart(card, theme=None, width="stretch", key=key, config=PLOTLY_CONFIG)
