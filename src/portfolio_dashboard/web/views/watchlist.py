"""View model of the Watchlist view for ``GET /api/watchlist`` (#225).

Pure functions: a ``WatchlistBundle`` in, a JSON-ready mapping out. Rows, KPIs, heatmap
and notes come from the ``watchlist_view`` functions Streamlit uses, so both apps show
the same text. Value cells are those of ``views.depot``. The browser filters and sorts
the delivered rows like ``watchlist_view.matches`` and ``sort_rows`` and formats nothing:
``search`` holds the texts its search looks into, ``scale`` the colour scale a row needs
on its own and ``detail_lines`` the lines of "Watchlist-Details ohne Hover".

Only the web app has the candidate filter and the correlation columns (ADR 0017); both
read stored results, and the browser only filters the rows marked here.
"""

from collections.abc import Collection, Mapping

from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import CORRELATION_WEEKS
from portfolio_dashboard.treemap import (
    HIGH_52W_NOTE,
    MOMENTUM_12_1_COLUMN,
    MOMENTUM_12_1_NOTE,
    NOT_AVAILABLE,
    SMA200_COLUMN,
    TECH_HIGH_DISTANCE,
    _german,
    format_percent,
    technical_reason_label,
)
from portfolio_dashboard.watchlist_quotes import (
    DATA_UNAVAILABLE_TEXT,
    UNVERIFIED_MAPPING,
    WatchlistBundle,
    WatchlistEntry,
)
from portfolio_dashboard.watchlist_view import (
    _HEATMAP_ORIGIN_TAGS,
    CANDIDATE_FILTER_LABEL,
    CANDIDATE_MIN_BELOW_HIGH,
    NO_VALUE,
    SORT_BY_PERFORMANCE,
    SORT_FIELDS,
    TYPE_FILTER_OPTIONS,
    WatchlistKpis,
    WatchlistRow,
    available_categories,
    build_kpis,
    build_rows,
    build_status_notes,
    build_watchlist_treemap,
    is_candidate,
    lacks_candidate_data,
    reason_label,
    sort_rows,
)
from portfolio_dashboard.web.views.depot import PERIODS as DEPOT_PERIODS
from portfolio_dashboard.web.views.depot import (
    SINCE_PURCHASE_PERIOD,
    _cell,
    _hints,
    _kpi,
    unavailable,
)

# The Watchlist knows no purchase data, so it has the four course periods only.
PERIODS = {key: label for key, label in DEPOT_PERIODS.items() if key != SINCE_PURCHASE_PERIOD}

CORRELATION_COLUMNS = tuple(f"Korrelation Depot {weeks} W" for weeks in CORRELATION_WEEKS)
NOT_CALCULATED_REASON = "Noch nicht berechnet."
CORRELATION_NOTE = (
    "Korrelation Depot: Wochenrenditen in EUR gegen das Depot mit heutigen Gewichten, über die "
    "jüngsten 49 bzw. 25 gemeinsamen Wochen. 1 heißt gleichläufig, 0 ohne Zusammenhang, "
    "−1 gegenläufig."
)


def _correlation_cells(
    entry: WatchlistEntry, correlations: Mapping[str, tuple[Figure, ...]] | None,
) -> dict[str, dict[str, object]]:
    """Build the correlation cells of one row from the stored result.

    :param correlations: figures per Yahoo symbol; None if the snapshot has none.
    :return: cell per column of ``CORRELATION_COLUMNS``.
    """
    mapping = entry.item.mapping
    figures = None if correlations is None or mapping is None else correlations.get(mapping.symbol)
    if figures is None:
        reason = (reason_label(UNVERIFIED_MAPPING) if correlations is not None and mapping is None
                  else NOT_CALCULATED_REASON)
        figures = (Figure(None, reason),) * len(CORRELATION_COLUMNS)
    return {
        column: _cell(
            NOT_AVAILABLE if figure.value is None else _german(figure.value, 2),
            figure.value, reason=figure.reason,
        )
        for column, figure in zip(CORRELATION_COLUMNS, figures, strict=True)
    }


def _candidate_note(
    entries: tuple[WatchlistEntry, ...], held_symbols: Collection[str] | None,
) -> str:
    """Name the rule of the candidate filter and how many entries lack data for it.

    :param held_symbols: None if the depot comparison is not stored; then every
        entry lacks it.
    """
    missing = (len(entries) if held_symbols is None
               else sum(lacks_candidate_data(entry) for entry in entries))
    unknown = " (Depotabgleich noch nicht berechnet)" if held_symbols is None else ""
    return (
        f"Filter „{CANDIDATE_FILTER_LABEL}“: mindestens {CANDIDATE_MIN_BELOW_HIGH} % unter dem "
        "52-Wochen-Hoch, Kursmomentum 12–1 unter 0 % und nicht im Depot (Abgleich über das "
        "Yahoo-Symbol). Eine Auswahlregel, keine Empfehlung. Daten dafür fehlen bei "
        f"{missing} von {len(entries)} Einträgen{unknown}."
    )


def _row(
    row: WatchlistRow, entry: WatchlistEntry, held_symbols: Collection[str] | None,
    correlations: Mapping[str, tuple[Figure, ...]] | None,
) -> dict[str, object]:
    """Build one row with its cells, heatmap tile data and detail lines.

    :param row: Row of the selected Zeitraum.
    :param entry: Entry the row was built from, for the numbers and reason codes.
    :return: JSON-ready row.
    """
    value = entry.period(row.period)
    momentum, high = row.momentum_12_1, row.high_52w
    cells = {
        "Name": _cell(row.name),
        SORT_BY_PERFORMANCE: _cell(
            row.percent_label, row.percent, reason=reason_label(value.reason), signed=True,
        ),
        # Streamlit's column text names the reason itself.
        SMA200_COLUMN: _cell(row.sma200_label),
        MOMENTUM_12_1_COLUMN: _cell(
            format_percent(momentum.percent), momentum.percent,
            reason=technical_reason_label(momentum.reason), signed=True,
        ),
        TECH_HIGH_DISTANCE: _cell(
            format_percent(high.percent), high.percent,
            reason=technical_reason_label(high.reason),
        ),
        # Tone "na" sorts a missing ticker last, as ``sort_rows`` does.
        "Ticker": _cell(row.ticker) if row.ticker
        else {"display": NO_VALUE, "value": None, "tone": "na"},
        "Typ": _cell(row.instrument_type),
        "Kategorie": _cell(row.category),
        "Handelsplatz": _cell(row.venue),
        "Kurs": _cell(row.price_label, entry.price, reason=row.status),
        "Quelle": _cell(row.source),
        "Referenzdatum": _cell(row.reference_date),
        "Kursstand": _cell(row.quote_time),
        "Status": _cell(row.status),
    }
    cells.update(_correlation_cells(entry, correlations))
    columns = list(row.to_display_dict())
    after_high = columns.index(TECH_HIGH_DISTANCE) + 1
    columns[after_high:after_high] = CORRELATION_COLUMNS
    # A one-row model yields the tooltip exactly as Streamlit's tile shows it.
    model = build_watchlist_treemap((row,))
    return {
        "id": row.source_row,
        "name": row.name,
        "ticker": row.ticker,
        "search": [
            text for text in (row.name, row.ticker, row.symbol, entry.item.category) if text
        ],
        "kind": row.instrument_type,
        "category": row.category,
        "period": cells[SORT_BY_PERFORMANCE],
        "candidate": is_candidate(entry, held_symbols),
        "scale": {
            "low": _cell(format_percent(-model.scale_percent), -model.scale_percent, signed=True),
            "high": _cell(format_percent(model.scale_percent), model.scale_percent, signed=True),
        },
        "tag": _HEATMAP_ORIGIN_TAGS.get(row.origin),
        "tooltip": list(model.tiles[0].tooltip),
        # Columns of the Streamlit table, plus the correlations behind the 52-week distance.
        "fields": [{"label": label, **cells[label]} for label in columns],
        # The first line is the heading of the sheet.
        "detail_lines": list(row.detail_lines()[1:]),
    }


def _kpis(
    kpis: WatchlistKpis, rows: tuple[WatchlistRow, ...], period: str
) -> list[dict[str, object]]:
    """Build the header KPIs with the labels and values of ``ui.render_watchlist_kpis``.

    :param kpis: KPIs of the unfiltered Watchlist.
    :param rows: All rows, for the numbers behind the KPI texts.
    :param period: Selected Zeitraum label.
    :return: KPIs in display order.
    """
    measured = [row.percent for row in rows if row.percent is not None]
    entries = [
        _kpi("Beobachtete Werte", _cell(kpis.count_label, len(rows))),
        _kpi(
            f"Datenabdeckung ({period})",
            _cell(kpis.coverage_label, len(measured)),
            kpis.coverage_note,
        ),
    ]
    for label, percent, display, note in (
        (
            "Größter Gewinner", max((p for p in measured if p > 0), default=None),
            kpis.winner_label, kpis.winner_note,
        ),
        (
            "Größter Verlierer", min((p for p in measured if p < 0), default=None),
            kpis.loser_label, kpis.loser_note,
        ),
    ):
        cell = _cell(display, percent, reason=note or kpis.coverage_detail, signed=True)
        entries.append(_kpi(label, cell, note))
    return entries


def watchlist_view(
    bundle: WatchlistBundle, period: str, held_symbols: Collection[str] | None = None,
    correlations: Mapping[str, tuple[Figure, ...]] | None = None,
) -> dict[str, object]:
    """Build everything the Watchlist view shows for one Zeitraum.

    :param bundle: Loaded Watchlist state with newer live values applied.
    :param period: Key of ``PERIODS``.
    :param held_symbols: Stored Yahoo symbols of the held securities, if any.
    :param correlations: Stored correlations per Yahoo symbol, if any.
    :return: JSON-ready view model.
    :raises KeyError: If ``period`` is not a key of ``PERIODS``.
    """
    label = PERIODS[period]
    if not bundle.available:
        return unavailable(
            bundle.status_message
            or f"{DATA_UNAVAILABLE_TEXT}: Keine gültigen Watchlist-Daten vorhanden."
        )

    entries = bundle.entries
    by_row = {entry.item.source_row: entry for entry in entries}
    # Streamlit's default order: best Kursentwicklung first, "n. v." last.
    rows = sort_rows(build_rows(entries, label))
    kpis = build_kpis(entries, label)
    return {
        "available": True,
        # Set when the Pi could not refresh and kept the previous state.
        "message": bundle.status_message if bundle.using_cached_stand else None,
        "period": period,
        "periods": [{"key": key, "label": name} for key, name in PERIODS.items()],
        "title": f"Watchlist · {label}",
        "heatmap_title": f"Watchlist-Heatmap · {label}",
        "empty_note": None if entries else "Das Watchlist-Blatt enthält keine Einträge.",
        "kpis": _kpis(kpis, rows, label),
        "kpi_captions": [
            (
                "Watchlist-Kennzahlen (ungefilterter Gesamtbestand) · reine Kursentwicklung "
                "in Handelswährung, ohne Gewichtung und ohne Bezug zum Depot."
            ),
            kpis.coverage_detail,
        ],
        # The first option of each filter is its default.
        "filters": {
            "instrument_type": {"label": "Instrumenttyp", "options": list(TYPE_FILTER_OPTIONS)},
            "category": {"label": "Kategorie", "options": list(available_categories(entries))},
            "sort": {"label": "Sortierung", "options": list(SORT_FIELDS)},
        },
        "candidate_filter": {
            "label": CANDIDATE_FILTER_LABEL,
            "note": _candidate_note(entries, held_symbols),
        },
        "correlation_note": CORRELATION_NOTE,
        "rows": [
            _row(row, by_row[row.source_row], held_symbols, correlations) for row in rows
        ],
        "table_caption": (
            "n. v. = nicht verfügbar; fehlende Werte erscheinen nie als 0,00 %. "
            "Spalte „Quelle“ nennt die Herkunft des Werts der gewählten Periode."
        ),
        "table_notes": [MOMENTUM_12_1_NOTE, HIGH_52W_NOTE],
        "hints": {
            "period": _hints("kursperioden"),
            "technical": _hints("sma200", "momentum", "hoch-52w"),
        },
        "data_status": {
            "label": "Datenstatus & Hinweise",
            "notes": list(build_status_notes(entries, bundle.snapshot.warnings)),
            "empty_note": "Alle Einträge zeigen aktuelle Anbieterdaten.",
        },
    }
