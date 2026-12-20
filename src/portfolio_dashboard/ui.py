"""Small native Streamlit helpers for the German dashboard shell."""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from html import escape

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from portfolio_dashboard import (
    handbook_view,
    start_view,
    valuation_detail_view,
    valuation_view,
    watchlist_view,
)
from portfolio_dashboard.design import dashboard_css, style_figure
from portfolio_dashboard.exploration import view as exploration_view
from portfolio_dashboard.exploration.selection import load_catalog
from portfolio_dashboard.fundamentals_loader import (
    LOADER_STATE_KEY as FUNDAMENTALS_LOADER_KEY,
)
from portfolio_dashboard.models import PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.refresh import (
    DATA_UNAVAILABLE_TEXT,
    DashboardBundle,
    PortfolioRefreshCoordinator,
    format_snapshot_age,
)
from portfolio_dashboard.request_client import (
    CONFLICT_TEXT,
    DEMO_DISABLED_NOTE,
    FULL_REFRESH_NOTE,
    NIGHTLY_NOTE,
    PARTIAL_SAVE_ERROR_TEXT,
    POLL_INTERVAL_SECONDS,
    STATUS_ERROR_TEXT,
    TIMEOUT_TEXT,
    RequestClient,
    RequestError,
    RequestStatusView,
    interpret_status,
)
from portfolio_dashboard.returns import PortfolioReturns, portfolio_returns
from portfolio_dashboard.sheets_adapter import SheetsConfigurationError
from portfolio_dashboard.sheets_session import SheetsCredentialError
from portfolio_dashboard.snapshot_source import (
    SnapshotCoordinator,
    SnapshotError,
    SnapshotMarketsLoader,
)
from portfolio_dashboard.technicals import Sma200Status, TechnicalSignals
from portfolio_dashboard.treemap import (
    ALL_FILTER,
    HIGH_52W_NOTE,
    MISSING_COLOR,
    MOMENTUM_12_1_COLUMN,
    MOMENTUM_12_1_NOTE,
    NOT_AVAILABLE,
    PERIOD_SORT_FIELDS,
    SMA200_COLUMN,
    SORT_BY_PERFORMANCE,
    SORT_BY_VALUE,
    SORT_FIELDS,
    TECH_HIGH_DISTANCE,
    TECH_RSI,
    TECH_STRENGTH,
    TECH_SUPPORT,
    TECH_SUPPORT_DISTANCE,
    TECH_TREND,
    TECHNICALS_NOTE,
    TILE_TEXT_COLOR,
    WEIGHT_COLUMN_LABEL,
    FilterCriteria,
    Performance,
    PortfolioKpis,
    PositionTableRow,
    TreemapModel,
    available_categories,
    build_comparison_table_rows,
    build_kpis,
    build_position_details,
    build_status_notes,
    build_treemap,
    color_for,
    filter_groups,
    format_eur,
    format_percent,
    format_price,
    format_rsi,
    sort_table_rows,
    trend_label_for_rank,
)
from portfolio_dashboard.valuation_overview import OverviewSource, collect_subjects
from portfolio_dashboard.valuations import PortfolioValuation
from portfolio_dashboard.watchlist_quotes import WatchlistBundle, WatchlistEntry
from portfolio_dashboard.watchlist_session import WatchlistLoader, session_loader
from portfolio_dashboard.widget_state import keep_state as _keep_state

COURSE_VIEW = "Kursentwicklung"
PERSONAL_VIEW = "Meine Entwicklung"
COURSE_PERIODS = ("Heute", "Woche", "Monat", "Jahr")
SINCE_PURCHASE = "Seit Kauf"
TYPE_FILTER_OPTIONS = (ALL_FILTER, "Aktie", "ETF", "Derivat")
SORT_DIRECTION_DESC = "Absteigend"
SORT_DIRECTION_ASC = "Aufsteigend"
SORT_DIRECTION_OPTIONS = (SORT_DIRECTION_DESC, SORT_DIRECTION_ASC)
TABLE_SORT_FIELDS = tuple(field for field in SORT_FIELDS if field != SORT_BY_PERFORMANCE)

# Public keys are the retained session state. COURSE_PERIOD_KEY holds the
# selected Zeitraum (a course period or "Seit Kauf"); the radio keeps its own
# widget key and is re-seeded from it on every run.
COURSE_PERIOD_KEY = "dashboard.course_period"
_PERIOD_WIDGET_KEY = "_dashboard.course_period"
PERIOD_RADIO_KEY = _PERIOD_WIDGET_KEY  # For AppTest lookups; the radio is no longer first.
HIDE_MISSING_COURSE_KEY = "dashboard.hide_missing_course"
_HIDE_MISSING_WIDGET_KEY = "_dashboard.hide_missing_course"
FILTER_TYPE_KEY = "dashboard.filter_type"
FILTER_CATEGORY_KEY = "dashboard.filter_category"
SORT_FIELD_KEY = "dashboard.sort_field"
REFRESH_BUTTON_KEY = "dashboard.refresh"
BUNDLE_STATE_KEY = "dashboard.bundle"
SNAPSHOT_VERSION_KEY = "_dashboard.snapshot_version"
PENDING_REQUEST_KEY = "dashboard.pending_request"
REQUEST_STATUS_KEY = "dashboard.request_status"
REQUEST_RELOAD_KEY = "dashboard.request_reload"
REQUEST_DETAIL_KEY = "dashboard.request_detail"

# Top-level Ansicht. "Kursentwicklung" and "Meine Entwicklung" stay derived from the
# Zeitraum inside the Depot; the Watchlist is a second area with its own state.
DEPOT_AREA = "Depot"
WATCHLIST_AREA = "Watchlist"
AREAS = (DEPOT_AREA, WATCHLIST_AREA)
VALUATION_AREA = exploration_view.VALUATION_AREA
# Removed area; a remembered session value opens Märkte (see render_dashboard).
INDICES_AREA = "Indizes"
AREA_KEY = "dashboard.area"
_AREA_WIDGET_KEY = "_dashboard.area"
AREA_RADIO_KEY = _AREA_WIDGET_KEY
WATCHLIST_BUNDLE_KEY = "dashboard.watchlist_bundle"
WATCHLIST_FILTER_QUERY_KEY = "watchlist.filter_query"
WATCHLIST_FILTER_TYPE_KEY = "watchlist.filter_type"
WATCHLIST_FILTER_CATEGORY_KEY = "watchlist.filter_category"
WATCHLIST_SORT_FIELD_KEY = "watchlist.sort_field"
WATCHLIST_SORT_ORDER_KEY = "watchlist.sort_order"
# Streamlit drops the state of widgets that are not rendered in a run; the area
# that is hidden keeps its filter and sort choices by re-assigning them.
_DEPOT_WIDGET_KEYS = (
    FILTER_TYPE_KEY,
    FILTER_CATEGORY_KEY,
    SORT_FIELD_KEY,
)
_WATCHLIST_WIDGET_KEYS = (
    WATCHLIST_FILTER_QUERY_KEY,
    WATCHLIST_FILTER_TYPE_KEY,
    WATCHLIST_FILTER_CATEGORY_KEY,
    WATCHLIST_SORT_FIELD_KEY,
    WATCHLIST_SORT_ORDER_KEY,
)

HEATMAP_MIN_TEXT_SIZE = 10  # Pixels; smaller tile text is hidden, not shrunk.
HEATMAP_MAX_HEIGHT = 1400  # Pixels; more tiles get smaller tiles, not a longer page.
WATCHLIST_NOT_CONFIGURED_TEXT = (
    "Die Watchlist ist nicht eingerichtet: PORTFOLIO_WATCHLIST_RANGE ist nicht gesetzt. "
    "Trage den Bereich des Watchlist-Blatts ein, z. B. im Format Blattname!A1:J300 "
    "(Grundspalten A–D, optionale Zusatzspalten bis T; siehe "
    "docs/DATA_SOURCE.md, Abschnitt „Watchlist-Blatt“). Das Depot ist davon nicht betroffen."
)
WATCHLIST_SINCE_PURCHASE_TEXT = (
    "„Seit Kauf“ gibt es in der Watchlist nicht (keine Einstände): angezeigt wird „Heute“. "
    "Die Auswahl im Depot bleibt erhalten, bis hier ein Zeitraum gewählt wird."
)
WATCHLIST_SPINNER_TEXT = (
    "Watchlist-Kurse werden abgerufen … Der erste Abruf kann bei vielen Einträgen "
    "mehrere Minuten dauern."
)


def _today() -> date:
    """Local calendar day; replaced in tests."""
    return date.today()

TECHNICAL_SECTIONS = (
    "trend",
    "sma200",
    "momentum",
    "hoch-52w",
    "unterstuetzungen",
    "rsi",
    "kreuzungen",
    "boden-kandidat",
)
"""Handbook sections behind the technical columns and details of the positions table."""

MOBILE_ACCESSIBILITY_CSS = """
<style>
/* Touch targets >= 44px (2.75rem) for iPhone/mobile usability */
div.stButton > button,
div[role="radiogroup"] label,
div[data-testid="stButtonGroup"] button,
div[data-baseweb="select"] > div,
div.stTextInput input,
details > summary {
    min-height: 2.75rem;
}
div[role="radiogroup"],
div[data-testid="stButtonGroup"] > div {
    flex-wrap: wrap;
    row-gap: 0.4rem;
}
/* Detail view tables (#80): scroll inside their box, never the page */
div[data-testid="stTable"] {
    overflow-x: auto;
    max-width: 100%;
}
/* Keyboard focus ring visibility */
div.stButton > button:focus-visible,
div[data-testid="stButtonGroup"] button:focus-visible,
div[role="radiogroup"] input:focus-visible + div,
div.stTextInput input:focus-visible,
details > summary:focus-visible {
    outline: 2px solid #8ab4f8 !important;
    outline-offset: 2px !important;
}
/* Handbook hints (docs/HANDBOOK.md): a quiet info icon with a 44px touch target.
   The label names the hint for screen readers only; the chevron is hidden. */
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"] {
    min-height: 2.75rem;
    min-width: 2.75rem;
    padding: 0 0.25rem;
    color: rgba(237, 239, 234, 0.45);
}
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"]:hover,
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"]:focus-visible {
    color: #8EBC91;
}
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"]:focus-visible {
    outline: 2px solid #8ab4f8 !important;
    outline-offset: 2px !important;
}
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"] [data-testid="stMarkdownContainer"] {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
}
/* Only the trailing chevron; if Streamlit moves it, it shows again, the icon never hides */
[class*="st-key-handbook-hint-"] button[data-testid="stPopoverButton"] > div > div[aria-hidden="true"]:last-child {
    display: none;
}
/* The icon stays next to its text on narrow screens; the text wraps instead */
div[data-testid="stHorizontalBlock"][class*="st-key-handbook-row-"] {
    flex-wrap: nowrap;
}
div[data-testid="stHorizontalBlock"][class*="st-key-handbook-row-"] > div[data-testid="stElementContainer"] {
    flex-shrink: 1;
    min-width: 0;
}
/* Long formulas scroll inside their line, never the page */
.katex-display {
    overflow-x: auto;
    overflow-y: hidden;
    padding-block: 0.25rem;
}
/* A jump to a handbook section keeps it below the app header */
[class*="st-key-handbook-section-"] {
    scroll-margin-top: 3.75rem;
}
/* Responsive wrapping on narrow iPhone viewports */
@media (max-width: 640px) {
    div[data-testid="stMetricValue"] {
        font-size: 1.25rem !important;
        word-break: break-word;
    }
    div[data-testid="stHorizontalBlock"] {
        flex-wrap: wrap;
    }
    div[data-testid="stTable"] table {
        font-size: 0.78rem;
    }
    div[data-testid="stTable"] th,
    div[data-testid="stTable"] td {
        padding: 0.25rem 0.35rem !important;
    }
}
</style>
"""


def render_accessibility_styles() -> None:
    """Inject mobile touch-target, wrapping and keyboard-focus styles."""
    st.markdown(MOBILE_ACCESSIBILITY_CSS, unsafe_allow_html=True)


def _remember_course_period() -> None:
    """Persist the selected Zeitraum; deselecting the active segment keeps it."""
    if st.session_state[_PERIOD_WIDGET_KEY] is not None:
        st.session_state[COURSE_PERIOD_KEY] = st.session_state[_PERIOD_WIDGET_KEY]


def _remember_area() -> None:
    """Persist the selected Ansicht in the public session key."""
    st.session_state[AREA_KEY] = st.session_state[_AREA_WIDGET_KEY]


def render_area_control(areas: Sequence[str] = AREAS) -> str:
    """Render the Ansicht radio and keep the choice in the session.

    :param areas: Offered top-level dashboard areas.
    :return: The selected area.
    """
    if st.session_state.get(AREA_KEY) not in areas:
        st.session_state[AREA_KEY] = DEPOT_AREA
    st.session_state[_AREA_WIDGET_KEY] = st.session_state[AREA_KEY]
    return st.radio(
        "Ansicht",
        tuple(areas),
        key=_AREA_WIDGET_KEY,
        on_change=_remember_area,
        horizontal=True,
    )


def render_view_controls(*, watchlist: bool = False) -> tuple[str, str]:
    """Render the Zeitraum segments and derive the view from the selection.

    The remembered Zeitraum is shared by Depot and Watchlist. The Watchlist offers
    only the four course periods: a remembered ``"Seit Kauf"`` is shown as ``"Heute"``
    there without overwriting the Depot choice (it changes only if the user picks a
    period in the Watchlist).

    :param watchlist: Offer only the four course periods (Watchlist area).
    :return: Tuple of (derived view, selected course period or ``"Seit Kauf"``).
    """
    options = COURSE_PERIODS if watchlist else (*COURSE_PERIODS, SINCE_PURCHASE)
    st.session_state.setdefault(COURSE_PERIOD_KEY, COURSE_PERIODS[0])
    remembered = st.session_state[COURSE_PERIOD_KEY]
    shown = remembered if remembered in options else COURSE_PERIODS[0]
    st.session_state[_PERIOD_WIDGET_KEY] = shown
    period = st.segmented_control(
        "Zeitraum",
        options,
        key=_PERIOD_WIDGET_KEY,
        on_change=_remember_course_period,
    ) or shown
    view = PERSONAL_VIEW if period == SINCE_PURCHASE else COURSE_VIEW
    return view, period


def _remember_missing_course_filter() -> None:
    """Retain the course-only toggle while the since-purchase view is active."""
    st.session_state[HIDE_MISSING_COURSE_KEY] = st.session_state[_HIDE_MISSING_WIDGET_KEY]


def render_kpis(
    kpis: PortfolioKpis,
    *,
    is_personal_view: bool = False,
    missing_course_count: int = 0,
    missing_course_eur: Decimal = Decimal(0),
) -> bool:
    """Render portfolio-wide header KPIs from the unfiltered valuation snapshot.

    :param kpis: Calculated PortfolioKpis object.
    :param is_personal_view: Whether to include the personal cost-basis comparison.
    :param missing_course_count: Number of valued tiles without the selected course return.
    :param missing_course_eur: Full EUR value of those tiles, before search/type filters.
    :return: Whether to hide tiles without the selected course return.
    """
    hide_missing = False
    cols = st.columns(4)
    with cols[0]:
        st.metric(
            "Bewerteter Depotwert",
            kpis.total_eur_label,
            delta=kpis.total_status_note,
            delta_color="off",
        )
        if not is_personal_view:
            st.session_state.setdefault(HIDE_MISSING_COURSE_KEY, True)
            st.session_state[_HIDE_MISSING_WIDGET_KEY] = st.session_state[HIDE_MISSING_COURSE_KEY]
            hide_missing = st.toggle(
                "Positionen ohne Kursentwicklung ausblenden",
                key=_HIDE_MISSING_WIDGET_KEY,
                on_change=_remember_missing_course_filter,
            )
            if hide_missing:
                st.caption(
                    f"{missing_course_count} Positionen ({format_eur(missing_course_eur)}) "
                    "ohne Kursentwicklung ausgeblendet"
                )
    with cols[1]:
        st.metric(
            "Aktive Positionen",
            kpis.active_positions_label,
            delta=kpis.coverage_label,
            delta_color="off",
        )
    with cols[2]:
        st.metric(
            "Größter Gewinner",
            kpis.winner_label,
            delta=kpis.winner_note,
            delta_color="off",
            delta_arrow="off",
            help=kpis.winner.name if kpis.winner is not None else None,
        )
    with cols[3]:
        st.metric(
            "Größter Verlierer",
            kpis.loser_label,
            delta=kpis.loser_note,
            delta_color="off",
            delta_arrow="off",
            help=kpis.loser.name if kpis.loser is not None else None,
        )
    st.caption(
        f"Depotkennzahlen (ungefilterter Gesamtbestand) · {kpis.total_status_note} · "
        f"{kpis.performance_reference_label}."
    )

    if is_personal_view:
        pcols = st.columns(3)
        with pcols[0]:
            st.metric("G/V seit Kauf (EUR)", kpis.personal_gain_label or NOT_AVAILABLE)
        with pcols[1]:
            st.metric("Rendite seit Kauf (%)", kpis.personal_return_label or NOT_AVAILABLE)
        with pcols[2]:
            st.metric(
                "Bewerteter Einstand",
                format_eur(kpis.personal_cost_basis_eur),
            )
        if kpis.personal_coverage_label:
            st.caption(f"Einstandsvergleich: {kpis.personal_coverage_label}.")
    return hide_missing


def render_filter_controls(
    valuation: PortfolioValuation,
) -> tuple[FilterCriteria, str]:
    """Render type/category filters and the table sort field for the Depot.

    :param valuation: Portfolio valuation snapshot to derive category options.
    :return: Tuple of (FilterCriteria, sort_by column name); sorting is descending.
    """
    st.session_state.setdefault(FILTER_TYPE_KEY, ALL_FILTER)
    st.session_state.setdefault(FILTER_CATEGORY_KEY, ALL_FILTER)
    st.session_state.setdefault(SORT_FIELD_KEY, SORT_BY_VALUE)
    if st.session_state[SORT_FIELD_KEY] not in TABLE_SORT_FIELDS:
        st.session_state[SORT_FIELD_KEY] = SORT_BY_VALUE

    categories = available_categories(valuation)
    if st.session_state.get(FILTER_CATEGORY_KEY) not in categories:
        st.session_state[FILTER_CATEGORY_KEY] = ALL_FILTER

    fcols = st.columns(3)
    with fcols[0]:
        instrument_type = st.selectbox(
            "Instrumenttyp",
            TYPE_FILTER_OPTIONS,
            key=FILTER_TYPE_KEY,
        )
    with fcols[1]:
        category = st.selectbox(
            "Kategorie",
            categories,
            key=FILTER_CATEGORY_KEY,
        )
    with fcols[2]:
        sort_by = st.selectbox(
            "Sortierung",
            TABLE_SORT_FIELDS,
            key=SORT_FIELD_KEY,
        )
    criteria = FilterCriteria(
        instrument_type=instrument_type,
        category=category,
    )
    return criteria, sort_by


def treemap_figure(
    model: TreemapModel, *, height: int = 480, min_text_size: int | None = None
) -> go.Figure:
    """Draw the prepared tiles; all values and colors come from the model.

    :param model: Prepared TreemapModel.
    :param height: Figure height in pixels.
    :param min_text_size: If set, tile text that would need a smaller font is hidden
        instead of shrunk to an unreadable size (values stay in tooltip and table).
    :return: Plotly Figure containing the treemap trace.
    """
    figure = go.Figure(
        go.Treemap(
            ids=[f"tile-{index}" for index in range(len(model.tiles))],
            labels=[tile.name for tile in model.tiles],
            parents=[""] * len(model.tiles),
            values=[float(tile.amount_eur) for tile in model.tiles],
            text=["<br>".join(escape(line) for line in tile.label) for tile in model.tiles],
            textinfo="text",
            hovertext=["<br>".join(escape(line) for line in tile.tooltip) for tile in model.tiles],
            hoverinfo="text",
            insidetextfont={"color": TILE_TEXT_COLOR},
            marker={"colors": [tile.color for tile in model.tiles], "line": {"width": 2}},
            sort=False,
        )
    )
    figure.update_layout(margin={"t": 0, "l": 0, "r": 0, "b": 0}, height=height)
    if min_text_size is not None:
        figure.update_layout(uniformtext={"minsize": min_text_size, "mode": "hide"})
    style_figure(figure)
    return figure.update_layout(margin={"t": 0, "l": 0, "r": 0, "b": 0})


def render_color_legend(
    model: TreemapModel,
    *,
    aria_label: str = "Farblegende der Treemap",
    area_note: str = "Fläche: EUR-Positionswert",
    access_note: str = (
        "Barrierefreiheit: Vorzeichen (+/−) und Text ergänzen die Farbcodierung; "
        "alle Detailwerte stehen ohne Hover in Tabelle und Positionsdetails bereit."
    ),
) -> None:
    """Render visible legend: symmetric around zero, plus the gray n. v. state.

    The defaults describe the Depot treemap; the Watchlist heatmap passes its own texts.

    :param model: Prepared TreemapModel.
    :param aria_label: Accessible name of the legend region.
    :param area_note: Sentence naming what the tile area means.
    :param access_note: Accessibility caption below the legend.
    """
    scale = model.scale_percent
    stops = ", ".join(
        f"{color_for(scale * Decimal(step) / 10, scale)}"
        for step in range(-10, 11)
    )
    st.markdown(
        f'<div role="region" aria-label="{escape(aria_label)}" '
        'style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:0.85rem">'
        '<span>Verlust</span>'
        f"<span>{escape(format_percent(-scale))}</span>"
        f'<div style="flex:1;min-width:120px;height:12px;border-radius:6px;'
        f'background:linear-gradient(to right, {stops})"></div>'
        f"<span>{escape(format_percent(scale))}</span>"
        '<span>Gewinn</span>'
        f'<span style="background:{MISSING_COLOR};color:{TILE_TEXT_COLOR};'
        f'padding:2px 8px;border-radius:4px">{NOT_AVAILABLE} (keine Kennzahl)</span></div>',
        unsafe_allow_html=True,
    )
    note = f"{area_note}. Farbskala symmetrisch um 0 %"
    if model.capped:
        note += "; größere Werte sind nur farblich begrenzt, Zahlen bleiben unverändert"
    st.caption(note + ".")
    st.caption(access_note)


def render_treemap(model: TreemapModel) -> None:
    """Render the treemap chart, color legend and omitted-positions notice.

    :param model: Prepared TreemapModel.
    """
    if not model.tiles:
        st.info("Keine Position für die Treemap sichtbar.")
    else:
        st.plotly_chart(treemap_figure(model), width="stretch", theme=None)
        render_color_legend(model)
    if model.omitted_count:
        st.caption(
            f"{model.omitted_count} Position(en) ohne positiven EUR-Wert: keine Kachel."
        )


def render_positions_table(
    rows: Sequence[PositionTableRow],
    *,
    total_active_count: int,
    filtered: bool = False,
) -> None:
    """Render the positions table including unvalued positions and portfolio weights.

    :param rows: Sorted sequence of PositionTableRow items.
    :param total_active_count: Total count of active instrument groups before filtering.
    :param filtered: Whether any type or category filter is currently active.
    """
    with handbook_view.hinted(*TECHNICAL_SECTIONS, key="positions"):
        st.subheader("Positionsübersicht", width="content")
    weight_note = (
        f"Spalte „{WEIGHT_COLUMN_LABEL}“ bezieht sich auch bei aktiven Filtern "
        "auf den gesamten bewerteten Depotbestand."
    )
    if filtered:
        st.caption(
            f"{len(rows)} von {total_active_count} aktiven Positionen sichtbar · {weight_note}"
        )
    else:
        st.caption(
            f"Alle {len(rows)} aktiven Positionen inkl. Datenlücken · {weight_note}"
        )
    st.caption(
        "Alle Zeiträume nebeneinander, unabhängig von der Zeitraum-Auswahl. "
        "Seit Kauf: Rendite in EUR; Jahr bis Heute: Kursentwicklung in Handelswährung."
    )
    display = (
        pd.DataFrame([row.to_display_dict() for row in rows])
        if rows else pd.DataFrame(
            columns=[
                "Instrument",
                SORT_BY_VALUE,
                *PERIOD_SORT_FIELDS,
                SMA200_COLUMN,
                MOMENTUM_12_1_COLUMN,
            ]
        )
    )
    # Keep percentages numeric for column-header sorting; format only the display.
    formatted = display.style.format(
        {
            SORT_BY_VALUE: "{:,.2f}",
            WEIGHT_COLUMN_LABEL: "{:,.2f}",
        },
        na_rep=NOT_AVAILABLE,
        decimal=",",
        thousands=".",
    ).format(
        lambda value: format_percent(Decimal(str(value))),
        subset=[
            column
            for column in (*PERIOD_SORT_FIELDS, MOMENTUM_12_1_COLUMN)
            if column in display
        ],
        na_rep=NOT_AVAILABLE,
    )
    formatted = _format_technical_columns(formatted, display, rows)
    st.dataframe(formatted, hide_index=True, width="stretch")
    if TECH_TREND in display:
        st.caption(TECHNICALS_NOTE)
    st.caption(MOMENTUM_12_1_NOTE)
    st.caption(HIGH_52W_NOTE)
    render_position_details(rows)


def _format_technical_columns(formatted, display: pd.DataFrame, rows: Sequence[PositionTableRow]):
    """German display of the numeric technical columns; sorting stays numeric."""
    if TECH_TREND not in display:
        return formatted
    formatted = formatted.format(
        lambda value: format_percent(Decimal(str(value))),
        subset=[TECH_SUPPORT_DISTANCE, TECH_HIGH_DISTANCE],
        na_rep=NOT_AVAILABLE,
    ).format(
        trend_label_for_rank, subset=[TECH_TREND], na_rep=NOT_AVAILABLE
    ).format(
        "{:.0f}", subset=[TECH_STRENGTH], na_rep=NOT_AVAILABLE
    ).format(
        lambda value: format_rsi(Decimal(str(value))), subset=[TECH_RSI], na_rep=NOT_AVAILABLE
    )
    # The price carries the row's trading currency, so it is formatted per row.
    for index, row in zip(display.index, rows, strict=True):
        currency = row.technicals.currency if row.technicals is not None else None
        formatted = formatted.format(
            lambda value, currency=currency: format_price(Decimal(str(value)), currency),
            subset=pd.IndexSlice[[index], [TECH_SUPPORT]],
            na_rep=NOT_AVAILABLE,
        )
    return formatted


def render_position_details(rows: Sequence[PositionTableRow]) -> None:
    """Render keyboard- and touch-accessible detail cards without requiring hover.

    Provides every tooltip field (and status/category) in a wrapping vertical
    layout for narrow iPhone screens, keyboard users, and tiny/unvalued positions.

    :param rows: Sequence of visible PositionTableRow items.
    """
    detail_blocks = build_position_details(rows)
    with st.expander(
        f"Positionsdetails ohne Hover ({len(detail_blocks)})", expanded=False
    ):
        if not detail_blocks:
            st.caption("Keine Positionen für die aktuelle Filterauswahl.")
        else:
            for block in detail_blocks:
                st.markdown(
                    f"**{escape(block[0])}**  \n"
                    + " · ".join(escape(line) for line in block[1:]),
                )


def render_data_status(notes: Sequence[str]) -> None:
    """Render position-referenced data status notes for fallbacks and gaps.

    :param notes: Sequence of German status strings from ``build_status_notes``.
    """
    with st.expander(f"Datenstatus & Hinweise ({len(notes)})", expanded=False):
        if not notes:
            st.caption("Alle aktiven Positionen sind vollständig mit aktuellen Kursen bewertet.")
        else:
            for note in notes:
                st.caption(f"• {note}")


_markdown_text = valuation_view.markdown_text


def render_watchlist_kpis(kpis: watchlist_view.WatchlistKpis, period: str) -> None:
    """Render the Watchlist header KPIs from the unfiltered entries.

    :param kpis: KPIs for the selected period.
    :param period: Selected course period.
    """
    cols = st.columns(4)
    with cols[0]:
        st.metric("Beobachtete Werte", kpis.count_label)
    with cols[1]:
        st.metric(
            f"Datenabdeckung ({period})",
            kpis.coverage_label,
            delta=kpis.coverage_note,
            delta_color="off",
            delta_arrow="off",
        )
    with cols[2]:
        st.metric(
            "Größter Gewinner",
            kpis.winner_label,
            delta=kpis.winner_note,
            delta_color="off",
            delta_arrow="off",
        )
    with cols[3]:
        st.metric(
            "Größter Verlierer",
            kpis.loser_label,
            delta=kpis.loser_note,
            delta_color="off",
            delta_arrow="off",
        )
    st.caption(
        "Watchlist-Kennzahlen (ungefilterter Gesamtbestand) · reine Kursentwicklung "
        "in Handelswährung, ohne Gewichtung und ohne Bezug zum Depot."
    )
    st.caption(kpis.coverage_detail)


def render_watchlist_filter_controls(
    entries: Sequence[WatchlistEntry],
) -> tuple[FilterCriteria, str, bool]:
    """Render search, type/category filters and sort controls of the Watchlist.

    :param entries: All entries, to derive the category options.
    :return: Tuple of (FilterCriteria, sort field, descending flag).
    """
    st.session_state.setdefault(WATCHLIST_FILTER_QUERY_KEY, "")
    st.session_state.setdefault(WATCHLIST_FILTER_TYPE_KEY, ALL_FILTER)
    st.session_state.setdefault(WATCHLIST_FILTER_CATEGORY_KEY, ALL_FILTER)
    st.session_state.setdefault(WATCHLIST_SORT_FIELD_KEY, watchlist_view.SORT_BY_PERFORMANCE)
    st.session_state.setdefault(WATCHLIST_SORT_ORDER_KEY, SORT_DIRECTION_DESC)
    categories = watchlist_view.available_categories(entries)
    if st.session_state[WATCHLIST_FILTER_CATEGORY_KEY] not in categories:
        st.session_state[WATCHLIST_FILTER_CATEGORY_KEY] = ALL_FILTER

    fcols = st.columns((2, 1, 1, 1, 1))
    with fcols[0]:
        query = st.text_input(
            "Suche (Name, Ticker, Yahoo-Symbol, Kategorie)",
            key=WATCHLIST_FILTER_QUERY_KEY,
        )
    with fcols[1]:
        instrument_type = st.selectbox(
            "Instrumenttyp",
            watchlist_view.TYPE_FILTER_OPTIONS,
            key=WATCHLIST_FILTER_TYPE_KEY,
        )
    with fcols[2]:
        category = st.selectbox("Kategorie", categories, key=WATCHLIST_FILTER_CATEGORY_KEY)
    with fcols[3]:
        sort_by = st.selectbox(
            "Sortierung", watchlist_view.SORT_FIELDS, key=WATCHLIST_SORT_FIELD_KEY
        )
    with fcols[4]:
        sort_order = st.selectbox(
            "Reihenfolge", SORT_DIRECTION_OPTIONS, key=WATCHLIST_SORT_ORDER_KEY
        )
    criteria = FilterCriteria(query=query, instrument_type=instrument_type, category=category)
    return criteria, sort_by, sort_order == SORT_DIRECTION_DESC


def heatmap_height(tile_count: int) -> int:
    """Figure height: 480 px up to 24 tiles, growing so 200+ tiles stay legible."""
    return min(HEATMAP_MAX_HEIGHT, max(480, 480 + (tile_count - 24) * 4))


def render_watchlist_heatmap(
    rows: Sequence[watchlist_view.WatchlistRow], period: str
) -> None:
    """Render the Watchlist heatmap: equal tiles for the filtered rows, then the legend.

    Tile order follows the sorted table; tooltips are a convenience only, the table
    and the details below carry every value without hover.

    :param rows: Filtered and sorted rows for ``period``.
    :param period: Selected course period.
    """
    st.subheader(f"Watchlist-Heatmap · {period}")
    if not rows:
        st.info("Keine Watchlist-Einträge für die Heatmap sichtbar.")
        return
    model = watchlist_view.build_watchlist_treemap(rows)
    st.plotly_chart(
        treemap_figure(
            model, height=heatmap_height(len(model.tiles)), min_text_size=HEATMAP_MIN_TEXT_SIZE
        ),
        width="stretch",
    )
    render_color_legend(
        model,
        aria_label="Farblegende der Watchlist-Heatmap",
        area_note="Fläche: gleich gewichtet je Watchlist-Wert",
        access_note=(
            "Barrierefreiheit: Vorzeichen (+/−) und Text ergänzen die Farbcodierung; "
            "„Sheet-Wert“ und „zwischengespeichert“ stehen in der Kachel. Alle Werte "
            "stehen ohne Hover in der Tabelle und in den Watchlist-Details bereit."
        ),
    )
    st.caption(
        f"{len(model.tiles)} Kacheln in der Reihenfolge der Tabelle (Auswahl „Sortierung“ "
        "und „Reihenfolge“). Bei vielen Einträgen oder schmalen Bildschirmen entfällt der Text kleiner Kacheln; "
        "die Werte stehen dann im Tooltip, in der Tabelle und in den Details."
    )


def render_watchlist_table(
    rows: Sequence[watchlist_view.WatchlistRow],
    *,
    total_count: int,
    filtered: bool,
) -> None:
    """Render the sortable Watchlist table and the details without hover.

    :param rows: Sorted rows for the selected period.
    :param total_count: Number of entries before filtering.
    :param filtered: Whether a search, type or category filter is active.
    """
    with handbook_view.hinted("sma200", "momentum", "hoch-52w", key="watchlist-table"):
        st.subheader("Watchlist-Übersicht", width="content")
    shown = (
        f"{len(rows)} von {total_count} Einträgen sichtbar"
        if filtered
        else f"Alle {len(rows)} Einträge"
    )
    st.caption(
        f"{shown} · n. v. = nicht verfügbar; fehlende Werte erscheinen nie als 0,00 %. "
        "Spalte „Quelle“ nennt die Herkunft des Werts der gewählten Periode. "
        f"Ein Klick auf „{MOMENTUM_12_1_COLUMN}“ oder „{TECH_HIGH_DISTANCE}“ sortiert "
        "die Tabelle numerisch; die Auswahl „Sortierung“ ordnet Tabelle und Heatmap numerisch."
    )
    if not rows:
        st.info("Keine Watchlist-Einträge für die aktuelle Filterauswahl.")
    else:
        display = pd.DataFrame([row.to_display_dict() for row in rows])
        formatted = display.style.format(
            lambda value: format_percent(Decimal(str(value))),
            subset=[MOMENTUM_12_1_COLUMN, TECH_HIGH_DISTANCE],
            na_rep=NOT_AVAILABLE,
        )
        st.dataframe(formatted, hide_index=True, width="stretch")
    st.caption(MOMENTUM_12_1_NOTE)
    st.caption(HIGH_52W_NOTE)
    render_watchlist_details(rows)


def render_watchlist_details(rows: Sequence[watchlist_view.WatchlistRow]) -> None:
    """Render every table field and all four periods per entry as wrapping text.

    One markdown element keeps 200+ entries fast; no hover or horizontal scrolling.

    :param rows: Visible rows.
    """
    with st.expander(f"Watchlist-Details ohne Hover ({len(rows)})", expanded=False):
        if not rows:
            st.caption("Keine Einträge für die aktuelle Filterauswahl.")
            return
        blocks = []
        for row in rows:
            head, *lines = row.detail_lines()
            blocks.append(
                f"**{_markdown_text(head)}**  \n"
                + "  \n".join(_markdown_text(line) for line in lines)
            )
        st.markdown("\n\n".join(blocks))


def render_watchlist_status(notes: Sequence[str]) -> None:
    """Render the row-referenced data status notes of the Watchlist.

    :param notes: German notes from ``watchlist_view.build_status_notes``.
    """
    with st.expander(f"Datenstatus & Hinweise ({len(notes)})", expanded=False):
        if not notes:
            st.caption("Alle Einträge zeigen aktuelle Anbieterdaten.")
        else:
            st.markdown("\n".join(f"- {_markdown_text(note)}" for note in notes))


def render_watchlist(
    factory: Callable[[], WatchlistLoader | None] | None,
    *,
    refresh_clicked: bool,
    demo: bool,
) -> None:
    """Render the Watchlist area: bundle, period, KPIs, filters, table and status.

    The loader is built once per session and calendar day (``session_loader``) and
    called behind a spinner, never unguarded: a cold start with 200+ rows takes minutes.

    :param factory: Builds the loader; ``None`` or a factory returning ``None`` shows
        the configuration notice (``PORTFOLIO_WATCHLIST_RANGE`` missing).
    :param refresh_clicked: Whether "Aktualisieren" was pressed in this run.
    :param demo: Whether the loader serves synthetic data.
    """
    st.divider()
    loader = None
    if factory is not None:
        try:
            loader, rebuilt = session_loader(st.session_state, factory, _today())
        except (SheetsConfigurationError, SheetsCredentialError) as exc:
            st.error(str(exc))
            return
        if rebuilt:  # New calendar window and cache: the old bundle no longer applies.
            st.session_state.pop(WATCHLIST_BUNDLE_KEY, None)
    if loader is None:
        st.info(WATCHLIST_NOT_CONFIGURED_TEXT)
        return

    if refresh_clicked or WATCHLIST_BUNDLE_KEY not in st.session_state:
        with st.spinner(WATCHLIST_SPINNER_TEXT):
            try:
                st.session_state[WATCHLIST_BUNDLE_KEY] = loader.load(refresh=refresh_clicked)
            except SnapshotError as exc:
                st.error(str(exc))
                return
    bundle: WatchlistBundle = st.session_state[WATCHLIST_BUNDLE_KEY]

    st.caption(
        f"{'Demo-Watchlist' if demo else 'Watchlist'} · {len(bundle.entries)} Einträge"
    )
    stamp = bundle.last_attempt_at.strftime("%d.%m.%Y, %H:%M %Z")
    if demo:
        st.caption(f"Datenstand (synthetisch): {stamp}")
    else:
        age = format_snapshot_age(bundle.last_attempt_at, datetime.now(UTC))
        st.caption(f"Datenstand: {stamp} (Alter: {age})")
    if demo:
        st.info("Nur synthetische Beispieldaten. Kein Zugriff auf echte Depot- oder Kursdaten.")
    if not bundle.available:
        st.error(
            bundle.status_message
            or f"{DATA_UNAVAILABLE_TEXT}: Keine gültigen Watchlist-Daten vorhanden."
        )
        return
    if bundle.using_cached_stand and bundle.status_message:
        st.warning(bundle.status_message)
    elif refresh_clicked and bundle.status_message:
        st.caption(bundle.status_message)

    st.divider()
    _, period = render_view_controls(watchlist=True)
    if st.session_state[COURSE_PERIOD_KEY] not in COURSE_PERIODS:
        st.caption(WATCHLIST_SINCE_PURCHASE_TEXT)
    with handbook_view.hinted("kursperioden", key="watchlist-period"):
        st.subheader(f"Watchlist · {period}", width="content")
    entries = bundle.entries
    notes = watchlist_view.build_status_notes(entries, bundle.snapshot.warnings)
    if not entries:
        st.info("Das Watchlist-Blatt enthält keine Einträge.")
        render_watchlist_status(notes)
        return
    render_watchlist_kpis(watchlist_view.build_kpis(entries, period), period)
    criteria, sort_by, descending = render_watchlist_filter_controls(entries)
    rows = watchlist_view.sort_rows(
        watchlist_view.build_rows(entries, period, criteria),
        sort_by,
        descending=descending,
    )
    render_watchlist_heatmap(rows, period)
    render_watchlist_table(
        rows,
        total_count=len(entries),
        filtered=bool(
            criteria.query.strip()
            or criteria.instrument_type != ALL_FILTER
            or criteria.category != ALL_FILTER
        ),
    )
    render_watchlist_status(notes)


def _valuation_watchlist(
    factory: Callable[[], WatchlistLoader | None] | None, *, load: bool
) -> WatchlistBundle | None:
    """The Watchlist bundle of the session; loaded only when ``load`` is set.

    The bundle held by the Watchlist area is reused as it is. A cold start with
    200+ rows takes minutes, so it happens only on an explicit action, behind the
    same spinner as in the Watchlist area.
    """
    held: WatchlistBundle | None = st.session_state.get(WATCHLIST_BUNDLE_KEY)
    if held is not None or not load or factory is None:
        return held
    try:
        loader, _ = session_loader(st.session_state, factory, _today())
    except (SheetsConfigurationError, SheetsCredentialError) as exc:
        st.error(str(exc))
        return None
    if loader is None:
        return None
    with st.spinner(WATCHLIST_SPINNER_TEXT):
        st.session_state[WATCHLIST_BUNDLE_KEY] = loader.load()
    return st.session_state[WATCHLIST_BUNDLE_KEY]


def render_valuation_area(
    source: OverviewSource,
    *,
    coordinator: PortfolioRefreshCoordinator | None,
    watchlist: Callable[[], WatchlistLoader | None] | None,
    refresh_clicked: bool,
    demo: bool,
) -> None:
    """The «Innerer Wert» area: shared data stand, explicit loading, overview.

    Depot and Watchlist prices are those of their own areas (same bundles, same
    stand); fundamentals come from the shared loader (#74) and are loaded and
    refreshed only by the load button or «Aktualisieren». The demo loads its
    invented data without a click. Storage errors are shown as their fixed message.
    """
    st.divider()
    st.subheader(VALUATION_AREA)
    if demo:
        st.info("Nur synthetische Beispieldaten. Kein Zugriff auf echte Depot- oder Kursdaten.")
    loader = st.session_state.get(FUNDAMENTALS_LOADER_KEY)
    loaded_before = valuation_view.LOADED_STATE_KEY in st.session_state
    clicked = valuation_view.render_load_button(
        loaded=loaded_before, configured=loader is not None
    )
    explicit = clicked or refresh_clicked
    stamps: list[str] = []

    portfolio = source.portfolio
    portfolio_signals: Sequence[TechnicalSignals] = source.portfolio_signals
    if portfolio is None and coordinator is not None:
        depot = st.session_state.get(BUNDLE_STATE_KEY)
        if depot is None:
            with st.spinner("Bestands- und Kursdaten werden aktualisiert …"):
                depot = coordinator.load()
                st.session_state[BUNDLE_STATE_KEY] = depot
        if depot.available:
            portfolio = depot.valuation
            portfolio_signals = depot.technical_signals
            stamps.append(f"Kurse Depot: {depot.age_label()}")
        else:
            st.warning(depot.status_message or f"{DATA_UNAVAILABLE_TEXT}: Keine gültigen Depotdaten.")
    elif portfolio is not None and demo:
        stamps.append(f"Kurse Depot (synthetisch): {portfolio.snapshot.attempted_at:%d.%m.%Y, %H:%M %Z}")

    bundle = _valuation_watchlist(watchlist, load=explicit or demo)
    entries = ()
    if bundle is None:
        stamps.append("Kurse Watchlist: noch nicht geladen oder nicht eingerichtet.")
    elif not bundle.available:
        stamps.append(bundle.status_message or "Watchlist-Daten nicht verfügbar.")
    else:
        entries = bundle.entries
        stamp = bundle.last_attempt_at.strftime("%d.%m.%Y, %H:%M %Z")
        if demo:
            stamps.append(f"Kurse Watchlist (synthetisch): {stamp}")
        else:
            age = format_snapshot_age(bundle.last_attempt_at, datetime.now(UTC))
            stamps.append(f"Kurse Watchlist: {stamp} (Alter: {age})")

    subjects = collect_subjects(
        portfolio, entries, source.registry(), portfolio_signals=portfolio_signals
    )
    state, loaded = valuation_view.current_state(
        source, loader, subjects, explicit=explicit, auto=demo
    )
    if loaded is not None and loaded.bundle is not None:
        checked = [e.last_checked_at for e in loaded.bundle.entries.values() if e.last_checked_at]
        if checked:
            stamps.append(
                f"Fundamentaldaten: letzter Abruf {max(checked):%d.%m.%Y, %H:%M %Z} "
                "(Abrufalter; das fachliche Alter der Abschlüsse steht je Aktie)"
            )
    valuation_view.render_overview(
        source,
        portfolio=portfolio,
        entries=entries,
        state=state,
        loaded=loaded,
        stamps=stamps,
        portfolio_signals=portfolio_signals,
    )


def _render_status_message(view: RequestStatusView) -> None:
    """Display one interpreted request status using the required German phrasing."""
    if view.state == "queued":
        st.info("Aktualisierung wartet auf Verarbeitung …")
    elif view.state == "running":
        st.info("Aktualisierung läuft …")
    elif view.state == "done":
        st.success("Aktualisierung fertig.")
    elif view.state == "conflict":
        st.error(CONFLICT_TEXT)
    elif view.state == "timeout":
        st.warning(TIMEOUT_TEXT)
    else:
        st.error(f"Aktualisierung {view.label}.")


@st.fragment(run_every=POLL_INTERVAL_SECONDS)
def _poll_pending_request(request_client: RequestClient) -> None:
    """Poll ``data/status/<id>.json`` every 10 s until final state or 30 min timeout."""
    pending = st.session_state.get(PENDING_REQUEST_KEY)
    if pending is None:
        return
    now = request_client.now()
    try:
        payload = request_client.read_status(pending.id)
    except RequestError:
        timeout_view = interpret_status(pending, None, now)
        if timeout_view.is_final:
            st.session_state.pop(PENDING_REQUEST_KEY, None)
            st.session_state[REQUEST_STATUS_KEY] = timeout_view
            st.rerun(scope="app")
        st.warning(STATUS_ERROR_TEXT)
        return
    view = interpret_status(pending, payload, now)
    if view.is_final:
        st.session_state.pop(PENDING_REQUEST_KEY, None)
        st.session_state[REQUEST_STATUS_KEY] = view
        if view.should_reload:
            st.session_state[REQUEST_RELOAD_KEY] = pending.id
        st.rerun(scope="app")
    _render_status_message(view)


def _submit_refresh_request(
    request_client: RequestClient, kind: str, key: str | None
) -> bool:
    """Submit a refresh request only when no other request is currently pending."""
    if st.session_state.get(PENDING_REQUEST_KEY) is not None:
        return False
    try:
        pending = request_client.submit_refresh(kind, key)
    except (RequestError, ValueError) as exc:
        st.error(str(exc))
        return False
    st.session_state[PENDING_REQUEST_KEY] = pending
    st.session_state.pop(REQUEST_STATUS_KEY, None)
    st.session_state.pop(REQUEST_DETAIL_KEY, None)
    st.rerun()
    return True


def _submit_assumptions_request(
    request_client: RequestClient, document, base_revision: int
) -> None:
    """Upload edited DCF assumptions and queue a paired valuation request."""
    if st.session_state.get(PENDING_REQUEST_KEY) is not None:
        return
    try:
        pending = request_client.submit_assumptions(
            document, base_revision=base_revision
        )
    except (RequestError, ValueError) as exc:
        message = str(exc)
        st.error(
            message
            if message == PARTIAL_SAVE_ERROR_TEXT
            else f"Nicht gespeichert: {message}"
        )
        return
    st.session_state[PENDING_REQUEST_KEY] = pending
    st.session_state.pop(REQUEST_STATUS_KEY, None)
    detail_key = valuation_view.open_detail_key(st.session_state)
    if detail_key is not None:
        st.session_state[REQUEST_DETAIL_KEY] = detail_key
    else:
        st.session_state.pop(REQUEST_DETAIL_KEY, None)
    st.rerun()


def render_dashboard(
    snapshot: PortfolioSnapshot,
    rows: list[dict[str, str | float]] | None,
    valuation: PortfolioValuation,
    performances: Callable[[str, str], Sequence[Performance]],
    *,
    returns: PortfolioReturns | None = None,
    coordinator: PortfolioRefreshCoordinator | None = None,
    period_reasons: Callable[[str, str], Sequence[str | None]] | None = None,
    demo: bool = True,
    watchlist: Callable[[], WatchlistLoader | None] | None = None,
    markets: Callable[[], SnapshotMarketsLoader] | None = None,
    overview: OverviewSource | None = None,
    technical_signals: Sequence[TechnicalSignals] | None = None,
    sec_user_agent: str | None = None,
    request_client: RequestClient | None = None,
) -> None:
    """Render the shell, refresh action, KPIs, filters, treemap, table and data status.

    The Ansicht radio switches between the Depot (Zeitraum ``Heute`` to ``Jahr`` is the
    course view, ``Seit Kauf`` the personal view) and the Watchlist. "Aktualisieren"
    refreshes the area that is shown; the other area keeps its loaded state.

    KPIs, treemap and positions table always use the same atomic ``valuation``
    snapshot. When ``coordinator`` is provided, clicking "Aktualisieren"
    performs an atomic holdings and market-data refresh, keeping the prior
    consistent snapshot with age on failure or reporting "Daten nicht verfügbar".

    :param snapshot: Portfolio snapshot being displayed.
    :param rows: Deprecated static row list (retained for call compatibility).
    :param valuation: Portfolio valuation derived from ``snapshot``.
    :param performances: Callback returning one Performance per group in ``valuation.groups``.
    :param returns: Optional precomputed PortfolioReturns for the personal view.
    :param coordinator: Optional PortfolioRefreshCoordinator for live/cached refreshes.
    :param period_reasons: Optional callback returning period reason codes per group.
    :param demo: False when ``coordinator`` delivers the owner's own data.
    :param watchlist: Builds the Watchlist loader once per session and day; ``None`` or
        a factory returning ``None`` shows the "PORTFOLIO_WATCHLIST_RANGE" notice.
    :param markets: Optional factory returning a snapshot Märkte loader.
    :param overview: Wiring of the «Innerer Wert» area (registry, scenario reader,
        clock). Without it, Fundamental offers only the analysis sub-areas.
    :param technical_signals: Technical signals aligned with ``valuation.groups`` when no
        ``coordinator`` supplies them (demo); ``None`` hides the numeric technical columns.
    :param sec_user_agent: SEC User-Agent from authorized live configuration.
    :param request_client: Optional R2 writer for backend refresh and assumption requests.
    """
    _ = rows
    render_accessibility_styles()
    st.markdown(dashboard_css(), unsafe_allow_html=True)
    active_request_client = request_client if not demo else None
    pending = (
        st.session_state.get(PENDING_REQUEST_KEY)
        if active_request_client is not None
        else None
    )
    reload_after_done = (
        st.session_state.pop(REQUEST_RELOAD_KEY, None) is not None
        if active_request_client is not None
        else False
    )
    header_cols = st.columns((4, 1))
    with header_cols[0]:
        st.title("Depot-Dashboard – Demo" if demo else "Depot-Dashboard")
    with header_cols[1]:
        refresh_clicked = st.button(
            "Aktualisieren",
            key=REFRESH_BUTTON_KEY,
            disabled=demo or pending is not None,
            help=DEMO_DISABLED_NOTE if demo else None,
        )
    if demo:
        st.caption(DEMO_DISABLED_NOTE)
    elif active_request_client is not None:
        if pending is not None:
            _poll_pending_request(active_request_client)
        elif (last_status := st.session_state.get(REQUEST_STATUS_KEY)) is not None:
            _render_status_message(last_status)

    local_refresh = refresh_clicked and active_request_client is None
    snapshot_coordinator = coordinator if isinstance(coordinator, SnapshotCoordinator) else None
    has_valuation = snapshot_coordinator is not None or overview is not None
    if snapshot_coordinator is not None:
        snapshot_banner = snapshot_coordinator.status(
            refresh=reload_after_done or local_refresh, pin=True
        )
        if not snapshot_banner.available:
            st.error(snapshot_banner.message)
            return
        if snapshot_banner.stale or snapshot_banner.failed_run is not None:
            st.warning(snapshot_banner.message)
        else:
            st.caption(snapshot_banner.message)
        if (
            reload_after_done
            or st.session_state.get(SNAPSHOT_VERSION_KEY) != snapshot_banner.version
        ):
            st.session_state[SNAPSHOT_VERSION_KEY] = snapshot_banner.version
            st.session_state.pop(BUNDLE_STATE_KEY, None)
            st.session_state.pop(WATCHLIST_BUNDLE_KEY, None)

    areas = (*AREAS, *exploration_view.AREAS)
    if not demo:
        areas = (*areas, start_view.AREA)
    areas = (*areas, handbook_view.AREA)
    current = st.session_state.get(AREA_KEY)
    requested = handbook_view.navigate(current) or current
    fundamental = exploration_view.FUNDAMENTAL_AREA
    fundamental_group = exploration_view.GROUP_KEYS[fundamental]
    if requested in ("Analyse", "Unternehmensanalyse"):
        st.session_state[AREA_KEY] = exploration_view.TECHNIK_AREA
    elif requested == VALUATION_AREA:
        st.session_state[AREA_KEY] = fundamental
        if has_valuation:
            st.session_state[fundamental_group] = VALUATION_AREA
    elif requested == INDICES_AREA:
        # Märkte shows the same indices; the demo has no Märkte and opens the Depot.
        st.session_state[AREA_KEY] = DEPOT_AREA if demo else start_view.AREA
    elif requested in areas:
        st.session_state[AREA_KEY] = requested
    selected = render_area_control(areas)
    showing_valuation = (
        selected == fundamental and has_valuation
        and st.session_state.get(fundamental_group) == VALUATION_AREA
    )
    if active_request_client is not None:
        on_analysis = selected in exploration_view.AREAS and not showing_valuation
        if on_analysis:
            st.caption(NIGHTLY_NOTE)
        elif selected in (DEPOT_AREA, WATCHLIST_AREA, start_view.AREA) or showing_valuation:
            st.caption(f"{FULL_REFRESH_NOTE} {NIGHTLY_NOTE}")
        if refresh_clicked:
            if on_analysis and snapshot_coordinator is not None:
                company_key = exploration_view.selected_company_key(
                    snapshot_coordinator, st.session_state
                )
                if company_key is not None:
                    _submit_refresh_request(active_request_client, "company", company_key)
                else:
                    st.warning("Kein Unternehmen für die Aktualisierung ausgewählt.")
            else:
                _submit_refresh_request(active_request_client, "full", None)
    if not showing_valuation:
        _keep_state(valuation_view.WIDGET_KEYS)
        valuation_detail_view.retain_drafts()
    if selected in exploration_view.AREAS and not showing_valuation:
        _keep_state([key for tab, key in exploration_view.GROUP_KEYS.items() if tab != selected])
    else:
        _keep_state(exploration_view.WIDGET_KEYS)
    if selected == handbook_view.AREA:
        _keep_state(_DEPOT_WIDGET_KEYS + _WATCHLIST_WIDGET_KEYS)
        st.divider()
        handbook_view.render()
        return
    if selected == start_view.AREA:
        _keep_state(_DEPOT_WIDGET_KEYS + _WATCHLIST_WIDGET_KEYS)
        st.divider()
        if markets is not None:
            try:
                markets_loader = markets()
                sessions = markets_loader.sessions()
            except SnapshotError as exc:
                st.error(str(exc))
                return
            start_view.render_markets(
                load=markets_loader.load_quotes,
                events_loader=markets_loader.load_events,
                index_loader=markets_loader.load_index,
                breadth_loader=markets_loader.load_breadth,
                sessions=sessions,
            )
        else:
            start_view.render_markets()
        return
    if selected in exploration_view.AREAS:
        _keep_state(_DEPOT_WIDGET_KEYS + _WATCHLIST_WIDGET_KEYS)
        def read_companies(previous):
            loader = None
            if watchlist is not None:
                try:
                    loader, _ = session_loader(st.session_state, watchlist, _today())
                except (SheetsConfigurationError, SheetsCredentialError):
                    st.warning("Watchlist-Konfiguration nicht verfügbar; die Depot-Auswahl bleibt nutzbar.")
            return load_catalog(coordinator, loader, previous)

        render_valuation = None
        if selected == fundamental and snapshot_coordinator is not None:
            last_status = st.session_state.get(REQUEST_STATUS_KEY)
            opened_detail = valuation_view.open_detail_key(st.session_state)
            conflict_text = (
                CONFLICT_TEXT
                if (
                    active_request_client is not None
                    and last_status is not None
                    and last_status.state == "conflict"
                    and opened_detail is not None
                    and st.session_state.get(REQUEST_DETAIL_KEY) == opened_detail
                )
                else None
            )

            def reload_after_conflict() -> None:
                """Clear conflict state and reload the latest snapshot."""
                st.session_state.pop(REQUEST_STATUS_KEY, None)
                st.session_state.pop(REQUEST_DETAIL_KEY, None)
                st.session_state[REQUEST_RELOAD_KEY] = "conflict-reload"

            render_valuation = partial(
                valuation_view.render_snapshot_overview,
                snapshot_coordinator,
                demo=demo,
                on_submit_assumptions=(
                    partial(_submit_assumptions_request, active_request_client)
                    if active_request_client is not None
                    else None
                ),
                save_disabled=pending is not None,
                conflict_text=conflict_text,
                on_conflict_reload=(
                    reload_after_conflict if conflict_text is not None else None
                ),
            )
        elif selected == fundamental and overview is not None:
            render_valuation = partial(
                render_valuation_area, overview, coordinator=coordinator, watchlist=watchlist,
                refresh_clicked=local_refresh, demo=demo,
            )
        exploration_view.render(
            tab=selected, demo=demo, refresh_clicked=local_refresh,
            load_companies=read_companies, valuation=render_valuation,
            sec_user_agent=sec_user_agent, snapshot=snapshot_coordinator,
        )
        return
    if selected == WATCHLIST_AREA:
        _keep_state(_DEPOT_WIDGET_KEYS)
        render_watchlist(watchlist, refresh_clicked=local_refresh, demo=demo)
        return
    _keep_state(_WATCHLIST_WIDGET_KEYS)

    active_bundle: DashboardBundle | None = None
    if coordinator is not None:
        if local_refresh or BUNDLE_STATE_KEY not in st.session_state:
            with st.spinner("Bestands- und Kursdaten werden aktualisiert …"):
                try:
                    active_bundle = coordinator.load(refresh=local_refresh)
                except SnapshotError as exc:
                    st.error(str(exc))
                    return
                st.session_state[BUNDLE_STATE_KEY] = active_bundle
        else:
            active_bundle = st.session_state[BUNDLE_STATE_KEY]

        if (
            isinstance(coordinator, SnapshotCoordinator)
            and st.session_state.get(COURSE_PERIOD_KEY) == SINCE_PURCHASE
        ):
            active_bundle = coordinator.load(daily=True)
        snapshot = active_bundle.snapshot
        valuation = active_bundle.valuation
        returns = active_bundle.returns
        performances = active_bundle.performances_for
        period_reasons = active_bundle.reasons_for
        technical_signals = active_bundle.technical_signals or None

    if demo:
        st.caption(f"Demo-Depot · {len(snapshot.positions)} Beispielpositionen")
    else:
        st.caption(f"Eigenes Depot · {len(snapshot.positions)} Positionen")
    timestamp = snapshot.attempted_at.strftime("%d.%m.%Y, %H:%M %Z")
    if demo:
        st.caption(f"Datenstand (synthetisch): {timestamp}")
    elif active_bundle is not None:
        st.caption(f"Datenstand: {active_bundle.age_label()}")
    else:
        st.caption(f"Datenstand (synthetisch): {timestamp}")

    if demo:
        st.info("Nur synthetische Beispieldaten. Kein Zugriff auf echte Depot- oder Kursdaten.")

    if active_bundle is not None:
        if not active_bundle.available or snapshot.status is SnapshotStatus.FAILED:
            st.error(
                active_bundle.status_message
                or f"{DATA_UNAVAILABLE_TEXT}: Keine gültigen Depotdaten vorhanden."
            )
            return
        if active_bundle.using_cached_stand and active_bundle.status_message:
            st.warning(active_bundle.status_message)
        elif demo and refresh_clicked:
            st.caption(f"Synthetischer Demo-Stand geprüft ({timestamp}).")
        elif refresh_clicked and active_bundle.status_message:
            st.caption(active_bundle.status_message)
    elif snapshot.status is SnapshotStatus.FAILED:
        st.error(f"{DATA_UNAVAILABLE_TEXT}: Bestandsabruf fehlgeschlagen.")
        return
    elif refresh_clicked:
        st.caption(f"Synthetischer Demo-Stand geprüft ({timestamp}).")

    st.divider()
    view, period = render_view_controls()
    is_personal = view == PERSONAL_VIEW
    current_performances = tuple(performances(view, period))
    current_reasons = (
        tuple(period_reasons(view, period))
        if period_reasons is not None
        else (None,) * len(valuation.groups)
    )
    resolved_returns = (
        returns
        if returns is not None
        else portfolio_returns(valuation)
    )

    with handbook_view.hinted("rendite-seit-kauf" if is_personal else "kursperioden",
                              key="depot-period"):
        st.subheader(f"{view} · {period}", width="content")
    if demo and is_personal:
        st.info("Rendite seit Kauf: n. v. – die Demo berechnet keine persönliche Rendite.")
    elif demo:
        st.caption("Die Demo zeigt feste, erfundene Beispielwerte für die Kursentwicklung.")

    kpis = build_kpis(
        valuation,
        current_performances,
        is_personal_view=is_personal,
        returns=resolved_returns,
    )
    missing_course_groups = [
        group
        for group, performance in zip(valuation.groups, current_performances)
        if performance.percent is None
        and group.amount_eur is not None
        and group.amount_eur > 0
    ]
    hide_missing = render_kpis(
        kpis,
        is_personal_view=is_personal,
        missing_course_count=len(missing_course_groups),
        missing_course_eur=sum((g.amount_eur for g in missing_course_groups), Decimal(0)),
    )

    criteria, sort_by = render_filter_controls(valuation)
    filtered_groups, filtered_performances = filter_groups(
        valuation, current_performances, criteria
    )
    table_rows = build_comparison_table_rows(
        valuation,
        {period: tuple(performances(COURSE_VIEW, period)) for period in COURSE_PERIODS},
        criteria=criteria,
        returns=resolved_returns,
        course_reasons=(
            {period: tuple(period_reasons(COURSE_VIEW, period)) for period in COURSE_PERIODS}
            if period_reasons is not None else None
        ),
        technical_signals=technical_signals,
    )
    sma200_results = tuple(row.daily_sma200 for row in table_rows)
    counts = Counter(result.status for result in sma200_results)
    with handbook_view.hinted("sma200", key="depot-sma200"):
        st.caption(
            f"{counts[Sma200Status.ABOVE]} von {len(sma200_results) - counts[None]} "
            f"auswertbaren Positionen über dem SMA200 · {counts[None]} ohne ausreichende Daten",
            width="content",
        )
    render_treemap(
        build_treemap(
            valuation,
            filtered_performances,
            groups=filtered_groups,
            hide_missing_performance=hide_missing,
            sma200_results=sma200_results,
        )
    )
    sorted_rows = sort_table_rows(table_rows, sort_by=sort_by)
    is_filtered = bool(
        criteria.instrument_type != ALL_FILTER
        or criteria.category != ALL_FILTER
    )
    render_positions_table(
        sorted_rows,
        total_active_count=kpis.active_group_count,
        filtered=is_filtered,
    )

    status_notes = build_status_notes(
        valuation,
        current_performances,
        is_personal_view=is_personal,
        returns=resolved_returns,
        period_reasons=current_reasons,
    )
    render_data_status(status_notes)
