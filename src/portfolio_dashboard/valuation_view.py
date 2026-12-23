"""Streamlit view of the valuation overview «Innerer Wert» (M8-10, #79).

All figures come from the published snapshot; this module draws filters, key
figures, the DCF/SMA200 matrix, table, compact cards and status notes. No
provider or Sheet access happens here, no buy/sell signal is drawn and no
missing value is shown as zero.
"""

from collections.abc import Callable, Sequence

import streamlit as st

from portfolio_dashboard import handbook_view, valuation_detail, valuation_detail_view
from portfolio_dashboard.refresh import _format_timestamp
from portfolio_dashboard.scenarios import ScenarioDocument
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotError
from portfolio_dashboard.valuation_overview import (
    ALL_ASSIGNED_NOTE,
    ALL_VALUED_NOTE,
    COVERAGE_CAPTION,
    DEMO_VIEW_NOTE,
    EXCLUDED_EXPLANATION,
    EXPLAIN_TEXT,
    MATRIX_CAPTION,
    MATRIX_CELL_EMPTY_NOTE,
    MATRIX_COLUMN_ORDER,
    MATRIX_EMPTY_NOTE,
    MATRIX_ROW_ORDER,
    MATRIX_TITLE,
    MEASURES_TEXT,
    MISSING_DETAIL_MESSAGE,
    MISSING_OVERVIEW_MESSAGE,
    MISSING_STAMP_TEXT,
    NO_EXCLUDED_NOTE,
    NO_ROWS_NOTE,
    NO_VISIBLE_NOTE,
    SCOPE_ALL,
    SCOPE_OPTIONS,
    SHOW_ALL,
    SHOW_OPTIONS,
    SORT_ASC,
    SORT_BY_NAME,
    SORT_DESC,
    SORT_FIELDS,
    SORT_ORDER_OPTIONS,
    Coverage,
    OverviewRow,
    ValuationTrendMatrix,
    build_valuation_trend_matrix,
    coverage,
    excluded_kinds_caption,
    excluded_text,
    filter_matrix,
    filter_rows,
    matrix_entry_texts,
    matrix_summary,
    open_rows,
    sort_rows,
    status_note,
    table_caption,
    unassigned_texts,
)

SCOPE_KEY = "valuation.scope"
QUERY_KEY = "valuation.query"
SHOW_KEY = "valuation.show"
SORT_FIELD_KEY = "valuation.sort_field"
SORT_ORDER_KEY = "valuation.sort_order"
LAYOUT_KEY = "valuation.layout"
DETAIL_SELECT_KEY = "valuation.detail_select"
DETAIL_BUTTON_KEY = "valuation.detail_open"
# Entry to the detail/assumption view (#80): the ``instrument_id`` of the verified
# security the user wants to open, or absent. The view of #80 reads and clears it.
DETAIL_KEY = "valuation.detail_key"
# The security whose detail view is open (set from DETAIL_KEY, which is consumed).
DETAIL_OPEN_KEY = "valuation.detail_current"
WIDGET_KEYS = (
    SCOPE_KEY,
    QUERY_KEY,
    SHOW_KEY,
    SORT_FIELD_KEY,
    SORT_ORDER_KEY,
    LAYOUT_KEY,
)

LAYOUT_TABLE = "Tabelle"
LAYOUT_COMPACT = "Kompakt (Karten)"
LAYOUT_OPTIONS = (LAYOUT_TABLE, LAYOUT_COMPACT)


markdown_text = valuation_detail.markdown_text


# --- drawing ---------------------------------------------------------------------------


def render_filters() -> tuple[str, str, str, str, bool, str]:
    """Scope, search, model-value filter, sort and layout (all with session keys)."""
    st.session_state.setdefault(SCOPE_KEY, SCOPE_ALL)
    st.session_state.setdefault(QUERY_KEY, "")
    st.session_state.setdefault(SHOW_KEY, SHOW_ALL)
    st.session_state.setdefault(SORT_FIELD_KEY, SORT_BY_NAME)
    st.session_state.setdefault(SORT_ORDER_KEY, SORT_ASC)
    st.session_state.setdefault(LAYOUT_KEY, LAYOUT_TABLE)
    scope = st.radio("Bestand", SCOPE_OPTIONS, key=SCOPE_KEY, horizontal=True)
    columns = st.columns((2, 1, 1, 1))
    with columns[0]:
        query = st.text_input("Suche (Name, Ticker, Kategorie)", key=QUERY_KEY)
    with columns[1]:
        show = st.selectbox("Anzeige", SHOW_OPTIONS, key=SHOW_KEY)
    with columns[2]:
        sort_by = st.selectbox("Sortierung", SORT_FIELDS, key=SORT_FIELD_KEY)
    with columns[3]:
        order = st.selectbox("Reihenfolge", SORT_ORDER_OPTIONS, key=SORT_ORDER_KEY)
    layout = st.radio("Darstellung", LAYOUT_OPTIONS, key=LAYOUT_KEY, horizontal=True)
    return scope, query, show, sort_by, order == SORT_DESC, layout


def render_kpis(figures: Coverage) -> None:
    """Coverage of the computable stocks relative to the stocks of the filter."""
    columns = st.columns(4)
    with columns[0]:
        st.metric("Betrachtete Aktien", str(figures.considered))
    with columns[1]:
        st.metric(
            "Mit Modellwert",
            figures.coverage_label,
            help="Berechenbare Aktien (mindestens ein Szenariowert) im Verhältnis zu den "
            "im aktuellen Filter betrachteten Aktien.",
        )
    with columns[2]:
        st.metric("Alle drei Szenarien", str(figures.complete))
    with columns[3]:
        st.metric("Ohne Modellwert", str(figures.without))
    st.caption(COVERAGE_CAPTION)
    excluded = excluded_kinds_caption(figures)
    if excluded:
        st.caption(excluded)


def render_matrix(matrix: ValuationTrendMatrix) -> None:
    """Render the 2x2 DCF safety-margin vs. daily SMA200 matrix above the table.

    Uses only native Streamlit layout containers and Markdown so desktop renders
    a 2x2 grid and narrow screens stack each self-labelled quadrant cleanly.

    :param matrix: Matrix in the current filter and sort order.
    """
    with handbook_view.hinted("matrix", key="valuation-matrix"):
        st.subheader(MATRIX_TITLE, width="content")
    st.caption(MATRIX_CAPTION)
    if not matrix.considered_count:
        st.caption(MATRIX_EMPTY_NOTE)
        return
    for margin_status in MATRIX_ROW_ORDER:
        columns = st.columns(2)
        for column, trend_band in zip(columns, MATRIX_COLUMN_ORDER, strict=True):
            cell = matrix.cell(margin_status, trend_band)
            with column:
                with st.container(border=True):
                    st.markdown(f"**{markdown_text(cell.title)} ({len(cell.entries)})**")
                    if not cell.entries:
                        st.caption(MATRIX_CELL_EMPTY_NOTE)
                        continue
                    lines = []
                    for item in cell.entries:
                        heading, listing, comparison, stand = matrix_entry_texts(item)
                        lines.append(
                            f"- **{markdown_text(heading)}**{markdown_text(listing)}  \n"
                            f"  {markdown_text(comparison)}  \n"
                            f"  {markdown_text(stand)}"
                        )
                    st.markdown("\n".join(lines))
    st.caption(matrix_summary(matrix))
    with st.expander(
        f"Nicht zugeordnete Titel ({len(matrix.unassigned)})", expanded=False
    ):
        if not matrix.unassigned:
            st.caption(ALL_ASSIGNED_NOTE)
        else:
            st.markdown(
                "\n".join(
                    f"- **{markdown_text(name)}**{markdown_text(rest)}"
                    for name, rest in map(unassigned_texts, matrix.unassigned)
                )
            )


def render_table(rows: Sequence[OverviewRow], layout: str) -> None:
    """Sortable table or wrapping cards; the details never need hover."""
    if layout == LAYOUT_TABLE:
        st.dataframe(
            [row.to_display_dict() for row in rows], hide_index=True, width="stretch"
        )
    blocks = []
    for row in rows:
        head, *lines = row.detail_lines()
        blocks.append(
            f"**{markdown_text(head)}**  \n"
            + "  \n".join(markdown_text(x) for x in lines)
        )
    if layout == LAYOUT_COMPACT:
        st.markdown("\n\n".join(blocks))
        return
    with st.expander(f"Bewertungsdetails ohne Hover ({len(rows)})", expanded=False):
        st.markdown("\n\n".join(blocks))


def render_excluded(rows: Sequence[OverviewRow]) -> None:
    """Excluded product kinds, explained apart from the valued stocks."""
    with st.expander(f"Ausgeschlossene Produktarten ({len(rows)})", expanded=False):
        st.caption(EXCLUDED_EXPLANATION)
        if not rows:
            st.caption(NO_EXCLUDED_NOTE)
        else:
            st.markdown("\n".join(f"- {markdown_text(excluded_text(r))}" for r in rows))


def render_notes(rows: Sequence[OverviewRow], global_notes: Sequence[str]) -> None:
    """Row-referenced reasons for every stock without (full) model value."""
    incomplete = open_rows(rows)
    count = len(incomplete) + len(global_notes)
    with st.expander(f"Datenstatus & Hinweise ({count})", expanded=False):
        if not count:
            st.caption(ALL_VALUED_NOTE)
        lines = [f"- {markdown_text(n)}" for n in global_notes]
        lines.extend(
            f"- **{markdown_text(row.name)}**: {markdown_text(status_note(row))}" for row in incomplete
        )
        if lines:
            st.markdown("\n".join(lines))


def render_detail_entry(rows: Sequence[OverviewRow]) -> None:
    """Entry to the detail/assumption view (#80): remembers the choice, then opens it."""
    openable = [r for r in rows if r.detail_key is not None]
    st.subheader("Details und Annahmen")
    if not openable:
        st.caption("Für keinen Eintrag im Filter ist eine Detailansicht möglich.")
        return
    labels = [f"{r.name} ({r.membership}) – {r.status_text}" for r in openable]
    chosen = st.selectbox(
        "Aktie für die Detailansicht",
        range(len(openable)),
        format_func=lambda i: labels[i],
        key=DETAIL_SELECT_KEY,
    )
    if st.button("Detail- und Annahmenansicht öffnen", key=DETAIL_BUTTON_KEY):
        st.session_state[DETAIL_KEY] = openable[chosen].detail_key
        st.rerun()


def open_detail_key(state) -> str | None:
    """Read and consume the requested security; it stays open in its own key."""
    requested = state.pop(DETAIL_KEY, None)
    if requested is not None:
        state[DETAIL_OPEN_KEY] = requested
    return state.get(DETAIL_OPEN_KEY)


def close_detail(state) -> None:
    state.pop(DETAIL_OPEN_KEY, None)


def render_snapshot_overview(
    snapshot: SnapshotCoordinator,
    *,
    demo: bool,
    on_submit_assumptions: Callable[[ScenarioDocument, int], None] | None = None,
    save_disabled: bool = False,
    conflict_text: str | None = None,
    on_conflict_reload: Callable[[], None] | None = None,
) -> None:
    """Draw the stored valuation overview or the selected stored security detail."""
    st.divider()
    st.subheader("Innerer Wert")
    if demo:
        st.info(DEMO_VIEW_NOTE)
    try:
        overview = snapshot.valuation_overview()
        if overview is None:
            st.info(MISSING_OVERVIEW_MESSAGE)
            return
        valuation_at = snapshot.valuation_at
        opened = open_detail_key(st.session_state)
        if opened is not None:
            row = next((row for row in overview.rows if row.detail_key == opened), None)
            detail = snapshot.valuation_detail(opened) if row is not None else None
            if detail is not None:
                valuation_detail_view.render_detail(valuation_detail_view.DetailContext(
                    row, detail, valuation_at or snapshot.daily_at,
                    lambda: close_detail(st.session_state),
                    demo=demo,
                    on_submit_assumptions=on_submit_assumptions,
                    save_disabled=save_disabled,
                    conflict_text=conflict_text,
                    on_conflict_reload=on_conflict_reload,
                ))
                return
            close_detail(st.session_state)
            valuation_detail_view.clear_drafts()
            st.warning(MISSING_DETAIL_MESSAGE)
    except SnapshotError as exc:
        close_detail(st.session_state)
        valuation_detail_view.clear_drafts()
        st.warning(str(exc))
        return
    with handbook_view.hinted("dcf", key="valuation-model"):
        st.caption(EXPLAIN_TEXT, width="content")
    stamp = _format_timestamp(valuation_at) if valuation_at is not None else MISSING_STAMP_TEXT
    st.caption(f"Bewertungsstand: {stamp}")
    _draw_overview(overview.rows, overview.notes, figures=overview.kpis, matrix=overview.matrix)


def _draw_overview(rows, notes, *, figures=None, matrix=None):
    """Apply display filters and draw the valuation results."""
    scope, query, show, sort_by, descending, layout = render_filters()
    visible = filter_rows(rows, scope=scope, query=query, show=show)
    ordered = sort_rows(visible, sort_by, descending=descending)
    if not rows:
        st.info(NO_ROWS_NOTE)
        return
    render_kpis(figures if figures is not None and len(visible) == len(rows) else coverage(visible))
    with handbook_view.hinted("kursvergleich", "zielpreis", key="valuation-measures"):
        st.caption(MEASURES_TEXT, width="content")
    considered = [r for r in ordered if r.considered]
    render_matrix(build_valuation_trend_matrix(considered) if matrix is None else filter_matrix(matrix, considered))
    st.subheader("Bewertungsübersicht")
    st.caption(table_caption(len(considered), filtered=len(visible) != len(rows)))
    if considered:
        render_table(considered, layout)
    else:
        st.info(NO_VISIBLE_NOTE)
    render_excluded([r for r in ordered if not r.considered])
    render_notes(ordered, notes)
    render_detail_entry(considered)
