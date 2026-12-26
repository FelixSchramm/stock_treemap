"""View model of one stock's stored DCF detail for ``GET /api/valuation/<identity>`` (#237).

Pure functions: the stored ``ValuationDetail`` and its overview row in, a JSON-ready mapping
out. Tables and texts come from ``valuation_detail``, which Streamlit uses too, so both apps
show the same text. Nothing is recalculated: the browser picks the scenario and one of the
stored sensitivity grids. Value cells are those of ``views.depot``; their tone is neutral or
"na", since a model value is no buy or sell signal. Table cells carry no number, because the
snapshot stores their text only.
"""

import re
from collections.abc import Mapping, Sequence

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.fundamentals import FundamentalReportSet
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.treemap import NOT_AVAILABLE
from portfolio_dashboard.valuation_overview import (
    OverviewRow,
    ScenarioView,
    comparison_reason_text,
)
from portfolio_dashboard.valuation_snapshot import (
    ScenarioDetail,
    ValuationDetail,
    source_check_lines,
)
from portfolio_dashboard.web.views.depot import _cell, _kpi
from portfolio_dashboard.web.views.valuation import sheet_lines

DEMO_DETAIL_NOTE = "Demo: Alle Annahmen, manuellen Werte und Zahlen sind erfunden (synthetisch)."
_NO_SCENARIO_VALUE = "Für dieses Szenario liegt kein Wert vor"
_NO_STEP_VALUE = "Für diesen Rechenschritt liegt kein Wert vor"
_NO_MARGIN = "Kein Sicherheitsabschlag eingetragen"
# A grid cell without a value names the number of its reason below the grid.
_GRID_NOTE = re.compile(r"n\. v\. \((\d+)\)")
# Handbook passages of the columns of the price comparison.
_COMPARISON_TERMS = {
    "Wert je Aktie": "begriff-wert-je-aktie",
    "Zielpreis": "begriff-zielpreis",
    "Kurs zum Modellwert": "begriff-kurs-abschlag",
    "Modellwert zum Kurs": "begriff-wert-ueber-kurs",
    "Terminalwertanteil": "begriff-terminalwert",
}


def _table(title: str, header: Sequence[str], rows: list, caption: str | None = None) -> dict[str, object]:
    """Join the parts of one table; each row is its label followed by value cells."""
    return {"title": title, "caption": caption, "header": list(header), "rows": rows}


def _text_table(
    title: str,
    data: vd.TableData,
    missing: str,
    *,
    reasons: Mapping[str, str] | None = None,
    caption: str | None = None,
) -> dict[str, object]:
    """Turn a prepared text table into value cells.

    :param title: Accessible name of the table.
    :param data: Stored table; the first column labels the row.
    :param missing: Reason of an "n. v." cell.
    :param reasons: Other reasons by row label.
    :param caption: Explanation shown above the table.
    :return: JSON-ready table.
    """
    rows = [
        [label, *(_cell(text, reason=(reasons or {}).get(label, missing)) for text in values)]
        for label, *values in data.rows
    ]
    return _table(title, data.header, rows, caption)


def _result_cells(view: ScenarioView, saved: ScenarioDetail | None, currency: str) -> dict[str, dict]:
    """Build the stored results of one scenario.

    :param view: Scenario of the overview row, which names why there is no value.
    :param saved: Stored detail of the scenario, if it has assumptions.
    :param currency: Reporting currency.
    :return: Cells ``value``, ``target``, ``discount``, ``distance`` and ``share``.
    """
    value = None if saved is None else saved.value_per_share
    target = None if saved is None else saved.shown_target_price
    no_value = view.reason or _NO_SCENARIO_VALUE
    path = None if saved is None else saved.calculation_path
    cells = {
        "value": _cell(vd.format_per_share(value, currency), value, reason=no_value),
        "target": _cell(
            vd.format_per_share(target, currency), target, reason=no_value if value is None else _NO_MARGIN,
        ),
        "share": _cell(NOT_AVAILABLE if path is None else path.terminal_share, reason=no_value),
    }
    if saved is not None and saved.comparison_labels:
        discount, distance = saved.comparison_labels
        cells["discount"] = _cell(discount, saved.comparison.discount_to_model_percent)
        cells["distance"] = _cell(distance, saved.comparison.distance_to_model_percent)
        return cells
    if value is None:
        reason = no_value
    elif saved.comparison is None:
        reason = "Kein Kurs vorhanden"
    else:
        reason = f"Kein Kursvergleich: {comparison_reason_text(saved.comparison)}"
    cells["discount"] = cells["distance"] = _cell(NOT_AVAILABLE, reason=reason)
    return cells


def _price_comparison(row: OverviewRow, results: Mapping[Scenario, dict]) -> dict[str, object]:
    """Build the values of all scenarios and their comparison with the price.

    :param row: Overview row of the stock.
    :param results: Result cells per scenario.
    :return: JSON-ready section.
    """
    title = "Szenariowerte und Kursvergleich"
    comparison = f"Kursvergleich (Basis, gespeicherter Stand): {row.comparison_text}"
    if row.position_text:
        comparison += f" – {row.position_text}"
    header = (
        "Szenario", "Wert je Aktie", "Zielpreis", "Kurs zum Modellwert", "Modellwert zum Kurs",
        "Terminalwertanteil",
    )
    rows = [
        [vd.SCENARIO_LABELS[scenario], *(cells[key] for key in ("value", "target", "discount", "distance", "share"))]
        for scenario, cells in results.items()
    ]
    return {
        "title": title,
        "texts": [
            comparison,
            f"Persönlicher Zielpreis (Basis, gespeichert): {row.target_label} · "
            f"Sicherheitsabschlag: {row.margin_label}",
        ],
        "table": {**_table(title, header, rows), "terms": _COMPARISON_TERMS},
    }


def _assumptions(saved: ScenarioDetail, revision: int, currency: str) -> dict[str, object]:
    """Build the stored assumptions of one scenario, with their revision and reasons.

    :param saved: Stored detail of the scenario.
    :param revision: Revision of the stored scenario document.
    :param currency: Reporting currency.
    :return: JSON-ready section.
    """
    assumptions = saved.saved.assumptions
    confirmed = (
        "nicht bestätigt" if assumptions.confirmed_at is None
        else f"bestätigt am {vd.format_date(assumptions.confirmed_at)}"
    )
    lines = [
        f"Revision {revision}, Annahmenversion {assumptions.version}. "
        f"Bewertungsstichtag {vd.format_date(assumptions.valuation_at)}, {confirmed}.",
        f"{vd.SCALAR_LABELS['rationale']}: {assumptions.rationale}",
    ]
    missing = "Nicht eingetragen"
    money = f"Mio. {currency}"
    tables = []
    if assumptions.years:
        fields = (
            ("ebit", "ebit"),
            ("tax", "operating_tax_rate"),
            ("da", "depreciation_amortization"),
            ("capex", "capex"),
            ("dnwc", "change_operating_nwc"),
        )
        rows = []
        for name, attribute in fields:
            percent = vd.YEAR_FIELD_UNITS[name] == "percent"
            format_ = vd.format_percent if percent else vd.format_money
            label = vd.YEAR_FIELD_LABELS[name] + ("" if percent else f" ({money})")
            rows.append([
                label,
                *(_cell(format_(getattr(year, attribute)), reason=missing) for year in assumptions.years),
            ])
        header = ("Je Prognosejahr", *(f"GJ bis {vd.format_date(y.period.end)}" for y in assumptions.years))
        tables.append(_table("Annahmen je Prognosejahr", header, rows))
    rates = (
        ("wacc", assumptions.wacc, missing),
        ("growth", assumptions.terminal_growth, missing),
        ("roic", assumptions.sustainable_roic, missing),
        ("margin", assumptions.safety_margin, _NO_MARGIN),
    )
    tables.append(_table("Zinssätze und Wachstum", ("Annahme", "Wert"), [
        [vd.SCALAR_LABELS[name], _cell(vd.format_percent(value), reason=reason)] for name, value, reason in rates
    ]))
    terminal = assumptions.terminal
    if terminal is not None:
        amounts = (
            ("t.da", terminal.depreciation_amortization),
            ("t.capex", terminal.capex),
            ("t.dnwc", terminal.change_operating_nwc),
        )
        tables.append(_table("Nachhaltiges Folgejahr", ("Annahme", money), [
            [vd.SCALAR_LABELS[name], _cell(vd.format_money(value), reason=missing)] for name, value in amounts
        ]))
        lines.append(f"{vd.SCALAR_LABELS['t.rationale']}: {terminal.rationale}")
    if assumptions.investment_phase_reason is not None:
        lines.append(f"{vd.SCALAR_LABELS['phase_reason']}: {assumptions.investment_phase_reason}")
    return {"title": "Zukunftsannahmen", "lines": lines, "tables": tables}


def _calculation(
    view: ScenarioView,
    saved: ScenarioDetail | None,
    cells: Mapping[str, dict],
    *,
    caption: str | None = None,
) -> dict[str, object]:
    """Build the "Rechenweg" of one scenario.

    :param view: Scenario of the overview row.
    :param saved: Stored detail of the scenario, if it has assumptions.
    :param cells: Result cells of the scenario.
    :param caption: Label of an unsaved preview; without it the section shows the stored state.
    :return: JSON-ready section; ``empty_note`` instead of the steps without a stored path.
    """
    section = {"title": "Rechenweg", "title_term": "begriff-rechenweg"}
    if saved is None or saved.calculation_path is None:
        return {**section, "empty_note": vd.NO_PATH_TEXT}
    path = saved.calculation_path
    missing = view.reason or _NO_STEP_VALUE
    # The last two lines are margin and target price; both are also empty without a safety margin.
    margin_label, target_label = (label for label, _ in path.value_lines.rows[-2:])
    margin = {margin_label: _NO_MARGIN, target_label: missing if view.value is None else _NO_MARGIN}
    share_line = f"Terminalwertanteil am operativen Wert: {path.terminal_share}"
    # Title, stored table, own reasons by row, line and warning below.
    steps = (
        ("1. FCFF-Prognose und Barwerte", path.years, None, None, None),
        ("2. Restwert und operativer Wert", path.terminal, None, share_line, path.dominance_hint),
        ("3. Eigenkapitalbrücke", path.bridge, None, None, None),
        ("4. Aktienzahl und Wert je Aktie", path.value_lines, margin, None, None),
    )
    return {
        **section,
        "caption": caption or f"Szenario „{view.label}“ – gespeicherter Stand, unverändert.",
        "kpis": [
            _kpi(f"Wert je Aktie ({view.label})", cells["value"], term="begriff-wert-je-aktie"),
            _kpi("Zielpreis", cells["target"], term="begriff-zielpreis"),
            _kpi("Terminalwertanteil", cells["share"], term="begriff-terminalwert"),
        ],
        "steps": [
            {
                "title": title,
                "table": _text_table(title, data, missing, reasons=reasons),
                "note": note,
                "warning": warning,
            }
            for title, data, reasons, note, warning in steps
        ],
        "note": vd.TARGET_NOTE,
    }


def _grid(data: vd.TableData, notes: Sequence[str]) -> dict[str, object]:
    """Turn one sensitivity grid into cells; an empty one opens its numbered reason."""
    rows = []
    for label, *values in data.rows:
        cells = [label]
        for text in values:
            found = _GRID_NOTE.match(text)
            cells.append(
                {**_cell(text, reason=notes[int(found[1]) - 1]), "tone": "na"} if found else _cell(text)
            )
        rows.append(cells)
    return _table("Sensitivität: WACC und Wachstum", data.header, rows)


def _sensitivity(saved: ScenarioDetail, currency: str) -> dict[str, object] | None:
    """Build the stored grids of all step widths.

    :param saved: Stored detail of the scenario.
    :param currency: Reporting currency.
    :return: JSON-ready section, or ``None`` if the snapshot holds no grid.
    """
    if not saved.sensitivity:
        return None

    def steps(label: str, values, default) -> dict[str, object]:
        return {
            "label": label,
            "options": list(dict.fromkeys(vd.step_label(value) for value in values)),
            "default": vd.step_label(default),
        }

    return {
        "title": "Sensitivität: WACC und Wachstum",
        "title_term": "begriff-sensitivitaet",
        "text": vd.SENSITIVITY_TEXT,
        # The defaults are the middle widths, as in Streamlit.
        "wacc": steps(vd.STEP_WACC_LABEL, (v.wacc_step for v in saved.sensitivity), vd.WACC_STEPS[1]),
        "growth": steps(vd.STEP_GROWTH_LABEL, (v.growth_step for v in saved.sensitivity), vd.GROWTH_STEPS[1]),
        "variants": [
            {
                "wacc": vd.step_label(variant.wacc_step),
                "growth": vd.step_label(variant.growth_step),
                "table": None if variant.view.table is None else _grid(variant.view.table, variant.view.notes),
                "notes": list(variant.view.notes),
                "blocked": list(variant.view.blocked),
            }
            for variant in saved.sensitivity
        ],
        "footnote": vd.sensitivity_footnote(currency),
    }


def _limits(limitations: Sequence[str]) -> dict[str, object]:
    """Build the model limits of one scenario."""
    return {"title": "Modellgrenzen", "lines": list(vd.model_limit_lines(limitations))}


def _scenario(
    view: ScenarioView,
    saved: ScenarioDetail | None,
    cells: Mapping[str, dict],
    revision: int | None,
    currency: str,
) -> dict[str, object]:
    """Build everything that follows the choice of one scenario.

    :param view: Scenario of the overview row.
    :param saved: Stored detail of the scenario, if it has assumptions.
    :param cells: Result cells of the scenario.
    :param revision: Revision of the stored scenario document.
    :param currency: Reporting currency.
    :return: JSON-ready scenario.
    """
    if saved is None:
        notices = [f"Für „{view.label}“ sind noch keine Annahmen gespeichert."]
    elif view.value is None and view.reason:
        notices = [f"Kein Wert je Aktie: {view.reason}"]
    else:
        notices = []
    return {
        "label": view.label,
        "notices": notices,
        "assumptions": None if saved is None else _assumptions(saved, revision, currency),
        "calculation": _calculation(view, saved, cells),
        "sensitivity": None if saved is None else _sensitivity(saved, currency),
        "limits": _limits(() if saved is None else saved.limitations),
    }


def _history(report: FundamentalReportSet, detail: ValuationDetail) -> dict[str, object]:
    """Build the historical figures, the capital bridge and their sources."""
    currency = report.currency
    derived = "Für die Ableitung fehlt eine Angabe"
    tables = [
        _text_table(title, data, derived, caption=caption)
        for title, data, caption in (
            ("Historische Geschäftszahlen", detail.history, vd.history_caption(currency)),
            ("Kapitalbrücke", detail.bridge, vd.bridge_caption(currency)),
        )
        if data is not None
    ]
    return {
        "title": "Historische Geschäftszahlen",
        "tables": tables,
        "sources": {
            "label": "Quellen und Perioden aller Werte",
            "caption": vd.SOURCES_CAPTION,
            "notes": list(detail.sources),
            "empty_note": "Keine Werte vorhanden.",
        },
    }


def detail_view(row: OverviewRow, detail: ValuationDetail, *, demo: bool) -> dict[str, object]:
    """Build the stored DCF detail of one stock.

    :param row: Overview row of the stock.
    :param detail: Stored detail of the same stock.
    :param demo: Whether the data is synthetic.
    :return: JSON-ready view model.
    """
    report = detail.fundamentals.report_set
    currency = "" if report is None else report.currency
    saved = {item.saved.assumptions.scenario: item for item in detail.scenarios}
    views = {view.scenario: view for view in row.scenarios}
    results = {
        scenario: _result_cells(views[scenario], saved.get(scenario), currency)
        for scenario in vd.SCENARIO_ORDER
    }
    source_notes, mismatches = source_check_lines(detail.fundamentals)
    document = detail.document
    # Manual values of an earlier report are not applied, so they are not listed either.
    manual = (
        [text for _, text in vd.manual_lines(document)]
        if report is not None and document is not None
        and document.originals.input_version == report.input_version
        else []
    )
    return {
        "available": True,
        "demo_note": DEMO_DETAIL_NOTE if demo else None,
        "intro": vd.INTRO_TEXT,
        # As in the list, whose filter may no longer show the row after a save.
        "detail_lines": sheet_lines(row),
        "price_comparison": _price_comparison(row, results),
        "notice": None if report is not None else {"text": vd.NO_REPORT_TEXT, "lines": list(row.reasons)},
        "data_notes": {
            "label": "Offene Punkte und Hinweise zur Datenbasis",
            "notes": [
                *detail.data_notes,
                *source_notes,
                *(f"Abweichung über 1 %: {line}" for line in mismatches),
            ],
            "empty_note": "Keine offenen Punkte.",
        },
        "history": None if report is None else _history(report, detail),
        "manual": {"label": "Manuelle Ergänzungen und Normalisierungen", "notes": manual} if manual else None,
        "scenario_choice": {"label": "Szenario", "default": vd.SCENARIO_LABELS[Scenario.BASE]},
        "scenarios": [] if report is None else [
            _scenario(views[scenario], saved.get(scenario), results[scenario], detail.revision, currency)
            for scenario in vd.SCENARIO_ORDER
        ],
    }
