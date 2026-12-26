"""View model of the Depot view for ``GET /api/depot`` (#222).

Pure functions: a ``DashboardBundle`` in, a JSON-ready mapping out. Numbers, texts and
reasons come from the ``treemap`` functions Streamlit uses, so both apps show the same
text. Every figure is a value cell ``{display, value, tone}``; a cell showing "n. v."
also carries a German ``reason``. Names, labels and notes are plain strings. The browser
filters and sorts the delivered positions itself and formats nothing. A sort option names
the entry of ``fields`` to sort by, except "Name", which stands for the position's ``name``;
a text column has no ``value`` and sorts by ``display``. ``scale`` holds the ends of the
colour scale a position needs on its own; the widest one among the visible tiles is the
scale Streamlit's ``color_scale`` yields for them, so the browser needs no rule or format.
``term`` names the handbook passage a label, column heading or detail line opens; the key
is left out where the name explains itself.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal

from portfolio_dashboard import handbook
from portfolio_dashboard.models import SnapshotStatus
from portfolio_dashboard.refresh import (
    DATA_UNAVAILABLE_TEXT,
    PERIOD_KEY_TO_ENUM,
    DashboardBundle,
)
from portfolio_dashboard.technicals import Sma200Status
from portfolio_dashboard.treemap import (
    BOTTOM_CANDIDATE_LABEL,
    MOMENTUM_12_1_COLUMN,
    NO_CATEGORY_LABEL,
    NOT_AVAILABLE,
    SMA200_COLUMN,
    SORT_BY_VALUE,
    TABLE_PERIODS,
    TABLE_SORT_FIELDS,
    TECH_HIGH_DISTANCE,
    TECH_RSI,
    TECH_STRENGTH,
    TECH_SUPPORT,
    TECH_SUPPORT_DISTANCE,
    TECH_TREND,
    TECHNICALS_NOTE,
    TYPE_FILTER_OPTIONS,
    WEIGHT_COLUMN_LABEL,
    Performance,
    PortfolioKpis,
    PositionTableRow,
    available_categories,
    build_comparison_table_rows,
    build_kpis,
    build_status_notes,
    build_table_rows,
    build_treemap,
    color_scale,
    filter_groups,
    format_eur,
    format_momentum_12_1,
    format_percent,
    format_price,
    format_rsi,
    format_sma200,
    group_categories,
    import_warning_note,
    personal_performances,
    sort_table_rows,
    technical_detail_lines,
    technical_reason_label,
    trend_label_for_rank,
)
from portfolio_dashboard.valuations import PortfolioValuation, ValuationGroup

# ``period`` query values and the Zeitraum segments they stand for, in control order.
PERIODS = {
    "heute": "Heute",
    "woche": "Woche",
    "monat": "Monat",
    "jahr": "Jahr",
    "seit-kauf": "Seit Kauf",
}
DEFAULT_PERIOD = "heute"
# "Seit Kauf" always reads the daily state, never the live file (same rule as Streamlit).
SINCE_PURCHASE_PERIOD = "seit-kauf"
# View names as ``DashboardBundle.performances_for`` knows them.
_COURSE_VIEW = "Kursentwicklung"
_PERSONAL_VIEW = "Meine Entwicklung"
# Handbook passage per column of the list; "Alle Werte" in the sheet shows the same names.
_FIELD_TERMS = {
    "Seit Kauf (%)": "begriff-seit-kauf",
    **{f"{period} (%)": "begriff-kursentwicklung" for period in PERIOD_KEY_TO_ENUM},
    TECH_TREND: "begriff-trend",
    **dict.fromkeys(
        (TECH_SUPPORT, TECH_SUPPORT_DISTANCE, TECH_STRENGTH), "begriff-unterstuetzung",
    ),
    TECH_RSI: "begriff-rsi",
    TECH_HIGH_DISTANCE: "begriff-hoch-52w",
    SMA200_COLUMN: "begriff-sma200",
    MOMENTUM_12_1_COLUMN: "begriff-momentum",
    WEIGHT_COLUMN_LABEL: "begriff-anteil",
    "Datenstand": "begriff-datenstand",
    "Referenzdatum": "begriff-referenzdatum",
    "Kurszuordnung": "begriff-kurszuordnung",
    "Status": "begriff-status",
}
# The names that open the technical lines of the sheet, as the formatters of ``treemap`` write them.
_LINE_TERMS = {
    SMA200_COLUMN: "begriff-sma200",
    MOMENTUM_12_1_COLUMN: "begriff-momentum",
    "Trend": "begriff-trend",
    "Nächste Unterstützung": "begriff-unterstuetzung",
    "Unterstützungszonen": "begriff-unterstuetzung",
    "RSI (14)": "begriff-rsi",
    "Abstand 52W-Hoch": "begriff-hoch-52w",
    "Kreuzungssignal": "begriff-kreuzung",
    "Boden-Kandidat": "begriff-boden-kandidat",
    BOTTOM_CANDIDATE_LABEL: "begriff-boden-kandidat",
}


def unavailable(message: str) -> dict[str, object]:
    """Describe a Depot without usable data.

    :param message: German reason shown instead of the view.
    :return: JSON-ready view model.
    """
    return {"available": False, "message": message}


def _cell(
    display: str,
    value: Decimal | int | None = None,
    *,
    reason: str | None = None,
    signed: bool = False,
) -> dict[str, object]:
    """Build one value cell.

    :param display: Final German text.
    :param value: Number behind the text, used by the browser to sort and size.
    :param reason: Cause shown when ``display`` contains "n. v.".
    :param signed: Whether the sign of ``value`` is a gain or a loss.
    :return: ``{display, value, tone}``, plus ``reason`` for "n. v.".
    """
    if display == NOT_AVAILABLE:
        tone = "na"
        reason = reason or "Grund nicht verfügbar"
    elif signed and value is not None:
        # The tone follows the shown two decimals: "0,00 %" is neutral.
        rounded = round(value, 2)
        tone = "up" if rounded > 0 else "down" if rounded < 0 else "neutral"
    else:
        tone = "neutral"
    cell = {
        "display": display,
        "value": None if value is None else float(value),
        "tone": tone,
    }
    if reason and NOT_AVAILABLE in display:
        cell["reason"] = reason
    return cell


def _named(label: str, terms: Mapping[str, str]) -> dict[str, str]:
    """Return a label and, where the handbook explains it, its term.

    :param label: Visible name.
    :param terms: Handbook passage per explained name.
    :return: ``{label}``, plus ``term``.
    """
    term = terms.get(label)
    return {"label": label, "term": term} if term else {"label": label}


def _line(line: str, terms: Mapping[str, str]) -> dict[str, str]:
    """Split one detail line of Streamlit behind its name, which can then carry a mark.

    :param line: "<name>: <text>"; a name of ``terms`` may also be followed by " (<note>)".
    :param terms: Handbook passage per explained name.
    :return: ``{label, text}``, plus ``term``; label and text together are ``line``.
    """
    label = next(
        (name for name in terms if line.startswith((f"{name}:", f"{name} ("))),
        line.partition(":")[0],
    )
    return {**_named(label, terms), "text": line[len(label):]}


def _technical_cells(row: PositionTableRow) -> dict[str, dict[str, object]]:
    """Build the technical table columns of one position.

    :param row: Comparison table row with technical signals.
    :return: Cell per column header.
    """
    signals = row.technicals
    values = {
        field: row.technical_value(field)
        for field in (
            TECH_TREND, TECH_SUPPORT, TECH_SUPPORT_DISTANCE,
            TECH_STRENGTH, TECH_RSI, TECH_HIGH_DISTANCE,
        )
    }
    support_reason = technical_reason_label(signals.support_reason)
    strength = values[TECH_STRENGTH]
    return {
        TECH_TREND: _cell(
            trend_label_for_rank(values[TECH_TREND]), values[TECH_TREND],
            reason=technical_reason_label(signals.trend_reason),
        ),
        TECH_SUPPORT: _cell(
            format_price(values[TECH_SUPPORT], signals.currency), values[TECH_SUPPORT],
            reason=support_reason,
        ),
        TECH_SUPPORT_DISTANCE: _cell(
            format_percent(values[TECH_SUPPORT_DISTANCE]), values[TECH_SUPPORT_DISTANCE],
            reason=support_reason,
        ),
        TECH_STRENGTH: _cell(
            NOT_AVAILABLE if strength is None else f"{strength:.0f}", strength,
            reason=support_reason,
        ),
        TECH_RSI: _cell(
            format_rsi(values[TECH_RSI]), values[TECH_RSI],
            reason=technical_reason_label(signals.rsi_reason),
        ),
        TECH_HIGH_DISTANCE: _cell(
            format_percent(values[TECH_HIGH_DISTANCE]), values[TECH_HIGH_DISTANCE],
            reason=technical_reason_label(signals.resolved_high_52w.reason),
        ),
    }


def _position(
    valuation: PortfolioValuation,
    group: ValuationGroup,
    performance: Performance,
    row: PositionTableRow,
    period_rows: dict[str, PositionTableRow],
    period: str,
) -> dict[str, object]:
    """Build one position with its cells, tooltip, table columns and technical lines.

    :param valuation: Valuation the group belongs to.
    :param group: Valuation group of the position.
    :param performance: Performance of the selected Zeitraum.
    :param row: Comparison table row of the position (all periods).
    :param period_rows: The same position's table row per Zeitraum, with that period's status.
    :param period: Selected Zeitraum label.
    :return: JSON-ready position.
    """
    # For an unvalued position every period's status names the valuation cause.
    status = period_rows[period].status
    sma200 = row.daily_sma200
    momentum = row.momentum_12_1
    cells = {
        "Instrument": _cell(row.name),
        SORT_BY_VALUE: _cell(row.amount_eur_label, row.amount_eur, reason=status),
        **{
            f"{label} (%)": _cell(
                period_rows[label].percent_label, period_rows[label].percent,
                reason=period_rows[label].status, signed=True,
            )
            for label in TABLE_PERIODS
        },
        **(_technical_cells(row) if row.technicals is not None else {}),
        SMA200_COLUMN: _cell(
            NOT_AVAILABLE if sma200.status is None else sma200.status.value,
            reason=technical_reason_label(sma200.reason),
        ),
        MOMENTUM_12_1_COLUMN: _cell(
            format_percent(momentum.percent), momentum.percent,
            reason=technical_reason_label(momentum.reason), signed=True,
        ),
        "Ticker": _cell(row.ticker or "—"),
        "Typ": _cell(row.instrument_type),
        "Kategorie": _cell(row.category),
        "Stückzahl": _cell(row.quantity_label, row.quantity),
        "Währung": _cell(row.currency, reason=status),
        WEIGHT_COLUMN_LABEL: _cell(
            row.weight_label, row.weight_percent,
            reason=status if row.amount_eur is None
            else "Ohne positiven Gesamtwert gibt es keinen Anteil",
        ),
        "Datenstand": _cell(row.as_of, reason=status),
        "Referenzdatum": _cell(
            row.reference_date,
            reason="Für mindestens einen Zeitraum ist kein Referenzdatum gespeichert",
        ),
        "Kurszuordnung": _cell(row.quote_mapping),
        # The status text is itself the reason, so it never gets one of its own.
        "Status": {"display": row.status, "value": None, "tone": "neutral"},
    }
    tiles = build_treemap(
        # A one-group model yields the tooltip exactly as Streamlit's tile shows it.
        valuation, (performance,), groups=(group,), sma200_results=(sma200,),
    ).tiles
    categories = group_categories(group)
    scale, _ = color_scale((performance.percent,))
    sheet_rows = {member.position.source_row for member in group.members}
    return {
        "id": row.source_row,
        "name": row.name,
        "ticker": row.ticker,
        "kind": row.instrument_type,
        "categories": list(categories) or [NO_CATEGORY_LABEL],
        "currency": cells["Währung"],
        "quantity": cells["Stückzahl"],
        "value_eur": cells[SORT_BY_VALUE],
        "weight": cells[WEIGHT_COLUMN_LABEL],
        "period": cells[f"{period} (%)"],
        "scale": {
            "low": _cell(format_percent(-scale), -scale, signed=True),
            "high": _cell(format_percent(scale), scale, signed=True),
        },
        "tooltip": list(tiles[0].tooltip) if tiles else [],
        # Counted by the browser over the filtered positions; None without enough data.
        "above_sma200": None if sma200.status is None else sma200.status is Sma200Status.ABOVE,
        # Import warnings about this position. A position is numbered by its row in the table
        # "instrumente"; the same row of the journal or price table is about another product.
        "warnings": list(dict.fromkeys(
            import_warning_note(warning) for warning in valuation.snapshot.warnings
            if warning.field == "instrumente" and warning.source_row in sheet_rows
        )),
        # Column order and set of the Streamlit table.
        "fields": [
            {**_named(label, _FIELD_TERMS), **cells[label]} for label in row.to_display_dict()
        ],
        "technical_lines": [
            _line(line, _LINE_TERMS)
            for line in (
                # ``named`` leaves the name out of an available status.
                f"{SMA200_COLUMN}: {format_sma200(sma200)}",
                format_momentum_12_1(momentum, named=True),
                *(technical_detail_lines(row.technicals) if row.technicals is not None else ()),
            )
        ],
    }


def _hints(*anchors: str) -> list[dict[str, str]]:
    """Name the handbook sections a Streamlit hint links to.

    :param anchors: Section anchors in ``handbook.md``.
    :return: Anchor and link label per section.
    """
    book = handbook.load()
    return [
        {"anchor": anchor, "label": handbook.summary(book.section(anchor)).label}
        for anchor in anchors
    ]


def _kpi(
    label: str, cell: dict[str, object], note: str | None = None, term: str | None = None,
) -> dict[str, object]:
    """Join a KPI label and its small line below with the value cell.

    :param label: Name of the figure.
    :param cell: Value cell.
    :param note: Small line below the value.
    :param term: Handbook passage the label opens; without one the key is left out.
    :return: JSON-ready KPI.
    """
    kpi = {"label": label, **cell, "note": note}
    if term:
        kpi["term"] = term
    return kpi


def _kpis(kpis: PortfolioKpis, *, personal: bool) -> list[dict[str, object]]:
    """Build the header KPIs with the labels and values of ``ui.render_kpis``.

    :param kpis: Portfolio-wide KPIs of the selected Zeitraum.
    :param personal: Whether to add the since-purchase comparison.
    :return: KPIs in display order.
    """
    entries = [
        _kpi(
            "Bewerteter Depotwert",
            _cell(kpis.total_eur_label, kpis.total_eur, reason=kpis.total_status_note),
            kpis.total_status_note,
            term="begriff-depotwert",
        ),
        _kpi(
            "Aktive Positionen",
            _cell(kpis.active_positions_label, kpis.active_group_count),
            kpis.coverage_label,
        ),
    ]
    for label, performer, display, note in (
        ("Größter Gewinner", kpis.winner, kpis.winner_label, kpis.winner_note),
        ("Größter Verlierer", kpis.loser, kpis.loser_label, kpis.loser_note),
    ):
        cell = _cell(
            display, None if performer is None else performer.percent,
            reason=note or kpis.performance_reference_label, signed=True,
        )
        # The full name, since the line below may show only the ticker; the field shows it.
        kpi = _kpi(label, cell, note, term="begriff-groesster-gewinner")
        entries.append({**kpi, "help": performer and performer.name})
    if personal:
        coverage = kpis.personal_coverage_label
        entries += [
            _kpi(
                "G/V seit Kauf (EUR)",
                _cell(
                    kpis.personal_gain_label or NOT_AVAILABLE, kpis.personal_gain_eur,
                    reason=coverage, signed=True,
                ),
                term="begriff-seit-kauf",
            ),
            _kpi(
                "Rendite seit Kauf (%)",
                _cell(
                    kpis.personal_return_label or NOT_AVAILABLE, kpis.personal_return_percent,
                    reason=coverage, signed=True,
                ),
                term="begriff-seit-kauf",
            ),
            _kpi(
                "Bewerteter Einstand",
                _cell(
                    format_eur(kpis.personal_cost_basis_eur), kpis.personal_cost_basis_eur,
                    reason=coverage,
                ),
            ),
        ]
    return entries


def _hide_missing(
    groups: Sequence[ValuationGroup], performances: Sequence[Performance]
) -> dict[str, object]:
    """Describe the switch that hides valued positions without a course return.

    :param groups: All valuation groups, independent of the filters.
    :param performances: Performances aligned with ``groups``.
    :return: Switch label, default and the note shown while it is on.
    """
    amounts = [
        group.amount_eur
        for group, performance in zip(groups, performances, strict=True)
        if performance.percent is None and group.amount_eur is not None and group.amount_eur > 0
    ]
    return {
        "label": "Positionen ohne Kursentwicklung ausblenden",
        "default": True,
        "note": (
            f"{len(amounts)} Positionen ({format_eur(sum(amounts, Decimal(0)))}) "
            "ohne Kursentwicklung ausgeblendet"
        ),
    }


def depot_view(bundle: DashboardBundle, period: str) -> dict[str, object]:
    """Build everything the Depot view shows for one Zeitraum.

    :param bundle: Loaded depot state; the daily one for "seit-kauf", otherwise the one with
        newer live values applied.
    :param period: Key of ``PERIODS``.
    :return: JSON-ready view model.
    :raises KeyError: If ``period`` is not a key of ``PERIODS``.
    """
    label = PERIODS[period]
    if not bundle.available or bundle.snapshot.status is SnapshotStatus.FAILED:
        return unavailable(
            bundle.status_message
            or f"{DATA_UNAVAILABLE_TEXT}: Keine gültigen Depotdaten vorhanden."
        )

    personal = period == SINCE_PURCHASE_PERIOD
    view = _PERSONAL_VIEW if personal else _COURSE_VIEW
    valuation = bundle.valuation
    returns = bundle.returns
    signals = bundle.technical_signals or None
    performances = bundle.performances_for(view, label)
    course = {p: bundle.performances_for(_COURSE_VIEW, p) for p in PERIOD_KEY_TO_ENUM}
    reasons = {p: bundle.reasons_for(_COURSE_VIEW, p) for p in PERIOD_KEY_TO_ENUM}

    rows = build_comparison_table_rows(
        valuation, course, returns=returns, course_reasons=reasons, technical_signals=signals,
    )
    # One table per Zeitraum keeps each period's own status; rows keyed by their sheet row.
    tables = {
        "Seit Kauf": build_table_rows(
            valuation, personal_performances(returns), is_personal_view=True, returns=returns,
        ),
        **{
            p: build_table_rows(valuation, course[p], period_reasons=reasons[p])
            for p in PERIOD_KEY_TO_ENUM
        },
    }
    by_row = {name: {row.source_row: row for row in table} for name, table in tables.items()}
    # Active groups in the order the table builders use.
    active = dict(zip(
        (row.source_row for row in rows),
        zip(*filter_groups(valuation, performances), strict=True),
        strict=True,
    ))

    kpis = build_kpis(valuation, performances, is_personal_view=personal, returns=returns)
    return {
        "available": True,
        # Set when the Pi could not refresh and kept the previous state.
        "message": bundle.status_message if bundle.using_cached_stand else None,
        "period": period,
        "periods": [{"key": key, "label": name} for key, name in PERIODS.items()],
        "title": f"{view} · {label}",
        "title_term": "begriff-seit-kauf" if personal else "begriff-kursentwicklung",
        "kpis": _kpis(kpis, personal=personal),
        "kpi_caption": (
            "Depotkennzahlen (ungefilterter Gesamtbestand) · "
            f"{kpis.total_status_note} · {kpis.performance_reference_label}."
        ),
        "coverage_note": (
            f"Einstandsvergleich: {kpis.personal_coverage_label}."
            if kpis.personal_coverage_label else None
        ),
        "hide_missing": None if personal else _hide_missing(valuation.groups, performances),
        # The first option of each filter is its default.
        "filters": {
            "instrument_type": {"label": "Instrumenttyp", "options": list(TYPE_FILTER_OPTIONS)},
            "category": {"label": "Kategorie", "options": list(available_categories(valuation))},
            "sort": {"label": "Sortierung", "options": list(TABLE_SORT_FIELDS)},
        },
        # Streamlit's default order: largest value first, unvalued last.
        "positions": [
            _position(
                valuation, *active[row.source_row], row,
                {name: table[row.source_row] for name, table in by_row.items()}, label,
            )
            for row in sort_table_rows(rows)
        ],
        "table_captions": {
            "weight": (
                f"Spalte „{WEIGHT_COLUMN_LABEL}“ bezieht sich auch bei aktiven Filtern "
                "auf den gesamten bewerteten Depotbestand."
            ),
            "periods": (
                "Alle Zeiträume nebeneinander, unabhängig von der Zeitraum-Auswahl. "
                "Seit Kauf: Rendite in EUR; Jahr bis Heute: Kursentwicklung in Handelswährung."
            ),
        },
        # The method of the columns is in their terms and the handbook.
        "table_notes": [] if signals is None else [TECHNICALS_NOTE],
        "data_status": {
            "label": "Datenstatus & Hinweise",
            "notes": list(build_status_notes(
                valuation, performances, is_personal_view=personal, returns=returns,
                period_reasons=bundle.reasons_for(view, label),
            )),
            "empty_note": "Alle aktiven Positionen sind vollständig mit aktuellen Kursen bewertet.",
        },
    }
