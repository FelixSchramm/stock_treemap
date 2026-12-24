"""View model of Fundamental › Innerer Wert for ``GET /api/valuation`` (#236).

Pure functions: the stored ``ValuationOverview`` in, a JSON-ready mapping out. Rows, matrix
and notes come from the ``valuation_overview`` functions Streamlit uses, so both apps show
the same text. Unlike Depot and Watchlist the server applies the filters and the sorting,
because the KPIs and the matrix follow them and the browser formats nothing. Value cells are
those of ``views.depot``; their tone is always neutral, since the overview draws no buy or
sell signal.
"""

from datetime import datetime

from portfolio_dashboard.refresh import _format_timestamp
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
    MISSING_STAMP_TEXT,
    NO_EXCLUDED_NOTE,
    NO_ROWS_NOTE,
    NO_VISIBLE_NOTE,
    SCOPE_OPTIONS,
    SHOW_OPTIONS,
    SORT_FIELDS,
    SORT_ORDER_OPTIONS,
    Coverage,
    OverviewRow,
    ValuationTrendMatrix,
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
from portfolio_dashboard.valuation_snapshot import ValuationOverview
from portfolio_dashboard.web.views.depot import _cell, _hints, _kpi


def _row(row: OverviewRow) -> dict[str, object]:
    """Build one table row with its cells and the lines of its detail sheet.

    :param row: Considered row of the overview.
    :return: JSON-ready row.
    """
    no_comparison = row.base.reason or row.comparison_text
    no_target = row.base.reason or (
        "Sicherheitsabschlag im Basisszenario fehlt" if row.base_safety_margin is None
        else row.comparison_text
    )
    # Number and reason of each column of ``to_display_dict``, in its order.
    facts = (
        (None, None),  # Name
        (None, "Kein Ticker hinterlegt"),
        (None, None),  # Bestand
        (None, "Kein Kurs vorhanden"),
        *((view.value, view.reason) for view in row.scenarios),
        (row.discount, no_comparison),
        (row.distance, no_comparison),
        (None, no_target),
        (None, None),  # Status
        (None, None),  # Datenstand
    )
    return {
        "id": row.index,
        "name": row.name,
        "ticker": row.ticker,
        # Names the stored detail at ``/api/valuation/<detail_key>``; ``None`` without one.
        "detail_key": row.detail_key,
        "fields": [
            {"label": label, **_cell(display, value, reason=reason)}
            for (label, display), (value, reason) in zip(row.to_display_dict().items(), facts, strict=True)
        ],
        # The first line is the heading of the sheet.
        "detail_lines": list(row.detail_lines()[1:]),
    }


def _kpis(figures: Coverage) -> list[dict[str, object]]:
    """Build the coverage KPIs with the labels and values of the Streamlit metrics.

    :param figures: Coverage of the rows in the current filter.
    :return: KPIs in display order.
    """
    return [
        _kpi("Betrachtete Aktien", _cell(str(figures.considered), figures.considered)),
        _kpi(
            "Mit Modellwert",
            _cell(
                figures.coverage_label, figures.valued if figures.considered else None,
                reason="Keine Aktie im aktuellen Filter",
            ),
        ),
        _kpi("Alle drei Szenarien", _cell(str(figures.complete), figures.complete)),
        _kpi("Ohne Modellwert", _cell(str(figures.without), figures.without)),
    ]


def _matrix(matrix: ValuationTrendMatrix) -> dict[str, object]:
    """Build the 2x2 matrix, row by row, with the titles outside its fields.

    :param matrix: Matrix in the current filter and sort order.
    :return: JSON-ready matrix.
    """
    cells = []
    for margin_status in MATRIX_ROW_ORDER:
        for trend_band in MATRIX_COLUMN_ORDER:
            cell = matrix.cell(margin_status, trend_band)
            entries = []
            for item in cell.entries:
                heading, listing, comparison, stand = matrix_entry_texts(item)
                entries.append({"heading": heading, "listing": listing, "lines": [comparison, stand]})
            cells.append({"title": f"{cell.title} ({len(cell.entries)})", "entries": entries})
    return {
        "title": MATRIX_TITLE,
        "hints": _hints("matrix"),
        "caption": MATRIX_CAPTION,
        "empty_note": None if matrix.considered_count else MATRIX_EMPTY_NOTE,
        "cells": cells,
        "cell_empty_note": MATRIX_CELL_EMPTY_NOTE,
        "summary": matrix_summary(matrix),
        "unassigned": {
            "label": "Nicht zugeordnete Titel",
            "notes": ["".join(unassigned_texts(item)) for item in matrix.unassigned],
            "empty_note": ALL_ASSIGNED_NOTE,
        },
    }


def valuation_view(
    overview: ValuationOverview,
    *,
    valuation_at: datetime | None,
    demo: bool,
    scope: str,
    query: str,
    show: str,
    sort_by: str,
    descending: bool,
) -> dict[str, object]:
    """Build everything the overview shows for one choice of filters and sorting.

    :param overview: Stored overview of the snapshot.
    :param valuation_at: Time of the valuation run, if the snapshot names it.
    :param demo: Whether the data is synthetic.
    :param scope: One of ``SCOPE_OPTIONS``.
    :param query: Search text for name, ticker and category.
    :param show: One of ``SHOW_OPTIONS``.
    :param sort_by: One of ``SORT_FIELDS``.
    :param descending: Sort direction.
    :return: JSON-ready view model.
    """
    rows = overview.rows
    visible = filter_rows(rows, scope=scope, query=query, show=show)
    ordered = sort_rows(visible, sort_by, descending=descending)
    considered = [r for r in ordered if r.considered]
    filtered = len(visible) != len(rows)
    figures = coverage(visible) if filtered else overview.kpis
    excluded = excluded_kinds_caption(figures)
    stamp = MISSING_STAMP_TEXT if valuation_at is None else _format_timestamp(valuation_at)
    return {
        "available": True,
        "demo_note": DEMO_VIEW_NOTE if demo else None,
        "explain": {"text": EXPLAIN_TEXT, "hints": _hints("dcf")},
        "stand": f"Bewertungsstand: {stamp}",
        # The first option of each filter is its default.
        "filters": {
            "scope": {"label": "Bestand", "options": list(SCOPE_OPTIONS)},
            "show": {"label": "Anzeige", "options": list(SHOW_OPTIONS)},
            "sort": {"label": "Sortierung", "options": list(SORT_FIELDS)},
            "order": {"label": "Reihenfolge", "options": list(SORT_ORDER_OPTIONS)},
        },
        "empty_note": None if rows else NO_ROWS_NOTE,
        "kpis": _kpis(figures),
        "kpi_captions": [COVERAGE_CAPTION, *([excluded] if excluded else [])],
        "measures": {"text": MEASURES_TEXT, "hints": _hints("kursvergleich", "zielpreis")},
        "matrix": _matrix(filter_matrix(overview.matrix, considered)),
        "table_title": "Bewertungsübersicht",
        "table_caption": table_caption(len(considered), filtered=filtered),
        "no_rows_note": NO_VISIBLE_NOTE,
        "rows": [_row(row) for row in considered],
        "excluded": {
            "label": "Ausgeschlossene Produktarten",
            "caption": EXCLUDED_EXPLANATION,
            "notes": [excluded_text(r) for r in ordered if not r.considered],
            "empty_note": NO_EXCLUDED_NOTE,
        },
        "data_status": {
            "label": "Datenstatus & Hinweise",
            "notes": [
                *overview.notes,
                *(f"{row.name}: {status_note(row)}" for row in open_rows(ordered)),
            ],
            "empty_note": ALL_VALUED_NOTE,
        },
    }
