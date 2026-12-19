"""Stored theme data: JSON round trip, drawing hints and the renderer's import boundary."""

import ast
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from portfolio_dashboard.design import COLORS, DARK, DOWN, UP, token_color
from portfolio_dashboard.exploration import theme_data
from portfolio_dashboard.exploration.theme_data import (
    AnalysisUnavailable,
    Band,
    HLine,
    Marker,
    PanelData,
    SeriesData,
    ThemeData,
    Zone,
    render_theme,
    slice_window,
)

DAYS = ["2026-01-02", "2026-01-05", "2026-01-06"]
# Modules the app must not need to draw stored themes (spec of epic #191).
FORBIDDEN_IMPORTS = {"calculations", "technicals", "dcf", "data", "charts"}


def _round_trip(theme):
    """Store and read back theme data.

    :param theme: theme data
    :return: theme data read from JSON
    """
    return ThemeData.from_json(theme.to_json())


def _render_violations(source):
    """List forbidden imports and comparisons of the theme number in a module.

    :param source: Python source text
    :return: violations, empty when the renderer only branches on kinds
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            parts = {part for alias in node.names for part in alias.name.split(".")}
        elif isinstance(node, ast.ImportFrom):
            parts = set((node.module or "").split(".")) | {alias.name for alias in node.names}
        else:
            parts = set()
        found += [f"line {node.lineno}: imports {part}" for part in sorted(parts & FORBIDDEN_IMPORTS)]
        if isinstance(node, (ast.Compare, ast.Match)):
            names = {
                item.attr if isinstance(item, ast.Attribute) else item.id
                for item in ast.walk(node)
                if isinstance(item, (ast.Attribute, ast.Name))
            }
            if "number" in names:
                found.append(f"line {node.lineno}: compares the theme number")
    return found


def test_renderer_neither_branches_on_the_theme_number_nor_imports_calculations():
    """AC4: the module of render_theme stays drawable without calculation modules."""
    assert _render_violations(Path(theme_data.__file__).read_text()) == []
    code = "import sys, portfolio_dashboard.exploration.theme_data; print(*sorted(sys.modules))"
    loaded = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.split()
    for module in (
        "portfolio_dashboard.exploration.calculations",
        "portfolio_dashboard.technicals",
        "portfolio_dashboard.dcf",
        "portfolio_dashboard.exploration.data",
        "portfolio_dashboard.exploration.charts",
        "yfinance",
    ):
        assert module not in loaded


def test_static_check_catches_number_branches_and_calculation_imports():
    source = (
        "from .calculations import rsi_series\n"
        "from .. import dcf\n"
        "def render(theme):\n"
        "    if theme.number == 12:\n"
        "        pass\n"
        "    match number:\n"
        "        case 1:\n"
        "            pass\n"
    )
    assert sorted(_render_violations(source)) == [
        "line 1: imports calculations",
        "line 2: imports dcf",
        "line 4: compares the theme number",
        "line 6: compares the theme number",
    ]


def test_colour_tokens_resolve_only_in_design():
    assert token_color("categorical:1") == COLORS[1]
    assert token_color(f"categorical:{len(COLORS) + 2}") == COLORS[2]
    assert (token_color("up"), token_color("down"), token_color("neutral")) == (UP, DOWN, DARK["ink"])
    for token in (COLORS[1], "categorical:", "categorical:x", "flat"):
        with pytest.raises(ValueError, match="colour token"):
            token_color(token)


def test_chart_panel_stores_tokens_iso_dates_and_gaps():
    theme = ThemeData(1, "Thema")
    frame = pd.DataFrame(
        {"Kurs": [1.5, np.inf, np.nan], "Anzahl": [1, 2, 3]},
        index=pd.Index(pd.to_datetime(DAYS), name="Datum"),
    )
    panel = theme.add("Kurs", frame, "EUR", colors={"Kurs": "up"})
    assert panel.x_type == "date" and panel.x_name == "Datum"
    assert panel.series[0] == SeriesData("Kurs", DAYS, [1.5, None, None], color="up")
    assert panel.series[1].y == [1, 2, 3] and panel.series[1].color is None
    assert '"2026-01-02"' in theme.to_json()
    stored = _round_trip(theme)
    assert stored == theme
    drawn = render_theme(stored).panels[0]
    assert [trace.marker.color for trace in drawn.figure.data] == [UP, COLORS[1]]
    assert drawn.figure.layout.yaxis.title.text == "EUR"
    expected = frame.replace(np.inf, np.nan)
    pd.testing.assert_frame_equal(drawn.data, expected, check_index_type=False)


def test_empty_chart_or_table_is_unavailable():
    theme = ThemeData(1, "Thema")
    with pytest.raises(AnalysisUnavailable, match="Kurs: keine ausreichenden Daten"):
        theme.add("Kurs", pd.Series([np.nan, np.inf], index=pd.to_datetime(DAYS[:2])))
    with pytest.raises(AnalysisUnavailable, match="Liste: keine Daten"):
        theme.table("Liste", pd.DataFrame())


def test_table_keeps_exact_values_dates_texts_and_labels():
    frame = pd.DataFrame(
        {
            "Betrag": [Decimal("1234.5600"), None],
            "Datum": pd.to_datetime(["2026-01-02", None]),
            "Zeitpunkt": [pd.Timestamp("2026-01-02 15:30"), pd.Timestamp("2026-01-05")],
            "Name": ["A", None],
            "Anzahl": [1, 2],
            "Quote": [0.5, np.nan],
        },
        index=pd.Index(["0y", "+1y"], name="Periode"),
    )
    theme = ThemeData(25, "Thema")
    theme.table("Tabelle", frame)
    text = theme.to_json()
    assert '"1234.5600"' in text and '"2026-01-02T15:30:00"' in text
    stored = ThemeData.from_json(text)
    assert stored.panels[0].column_types == ["decimal", "date", "date", "text", "number", "number"]
    drawn = render_theme(stored).panels[0]
    assert drawn.figure is None
    pd.testing.assert_frame_equal(drawn.data, frame)


def test_chart_with_details_rows_shows_them_instead_of_its_series():
    panel = PanelData(
        "line",
        "Bandbreite",
        "%",
        series=[SeriesData("Bandbreite", DAYS, [4.0, 3.0, 2.0])],
        labels=DAYS,
        columns=["Bandbreite", "Squeeze"],
        column_types=["number", "number"],
        rows=[[4.0, False], [3.0, False], [2.0, True]],
    )
    drawn = render_theme(_round_trip(ThemeData(34, "Thema", panels=[panel]))).panels[0]
    assert list(drawn.data.columns) == ["Bandbreite", "Squeeze"]
    assert drawn.data["Squeeze"].tolist() == [False, False, True]
    assert [trace.name for trace in drawn.figure.data] == ["Bandbreite"]


@pytest.mark.parametrize(
    "kind, trace_type, mode, barmode, hovermode",
    [
        ("line", "scatter", "lines", "group", "x unified"),
        ("bar", "bar", None, "group", "x unified"),
        ("stack", "bar", None, "stack", "x unified"),
        ("scatter", "scatter", "markers", "group", "closest"),
    ],
)
def test_panel_kinds_draw_their_trace_type(kind, trace_type, mode, barmode, hovermode):
    panel = PanelData(
        kind, "Kategorien", "Mrd. EUR", "category", series=[SeriesData("Umsatz", ["0y", "+1y"], [1.0, 2.0])]
    )
    fig = render_theme(_round_trip(ThemeData(25, "Thema", panels=[panel]))).panels[0].figure
    [trace] = fig.data
    assert (trace.type, getattr(trace, "mode", None)) == (trace_type, mode)
    assert (fig.layout.barmode, fig.layout.hovermode) == (barmode, hovermode)
    assert list(trace.x) == ["0y", "+1y"]


def test_overlays_draw_lines_zones_bands_and_grouped_markers():
    panel = PanelData(
        "line",
        "Kurs",
        "EUR",
        series=[
            SeriesData("Oberes Band", DAYS, [11.0, 12.0, None], color="categorical:2"),
            SeriesData("Unteres Band", DAYS, [9.0, 10.0, None]),
            SeriesData("Kurs", DAYS, [10.0, 11.0, 10.5], color="neutral"),
        ],
        overlays=[
            HLine(10.0),
            HLine(10.5, "Median"),
            Zone(9.5, 10.5, "Stärke 3", "up"),
            Band("Unteres Band", "Oberes Band"),
            Marker(DAYS[1], 11.0, "Golden Cross", "up"),
            Marker(DAYS[2], 10.5, "Golden Cross", "up"),
            Marker(DAYS[0], 10.0, "Death Cross", "down"),
            Marker(DAYS[0], 9.0, "Squeeze"),
        ],
    )
    fig = render_theme(_round_trip(ThemeData(30, "Thema", panels=[panel]))).panels[0].figure
    names = [trace.name for trace in fig.data]
    assert names == ["Oberes Band", "Unteres Band", "Kurs", None, "Golden Cross", "Death Cross", "Squeeze"]
    band = fig.data[3]
    assert band.fill == "toself" and band.fillcolor == COLORS[2] and band.hoverinfo == "skip"
    assert list(band.y) == [11.0, 12.0, 10.0, 9.0]  # gaps skipped, lower edge reversed
    golden, death, squeeze = fig.data[4:]
    assert list(golden.y) == [11.0, 10.5]
    assert (golden.marker.symbol, golden.marker.color) == ("triangle-up", UP)
    assert (death.marker.symbol, death.marker.color) == ("triangle-down", DOWN)
    assert (squeeze.marker.symbol, squeeze.marker.color) == ("diamond", DARK["ink"])
    lines = [shape for shape in fig.layout.shapes if shape.type == "line"]
    [zone] = [shape for shape in fig.layout.shapes if shape.type == "rect"]
    assert [line.y0 for line in lines] == [10.0, 10.5]
    assert (zone.y0, zone.y1, zone.fillcolor) == (9.5, 10.5, UP)
    assert [note.text for note in fig.layout.annotations] == ["Median", "Stärke 3"]


def test_lower_pane_and_secondary_axis_get_their_own_axes():
    panel = PanelData(
        "line",
        "Kurs und Volumen",
        series=[
            SeriesData("Kurs", DAYS, [10.0, 11.0, 12.0]),
            SeriesData("Spanne", DAYS, [1.0, 2.0, 3.0], axis="y2"),
            SeriesData("Volumen", DAYS, [100, 200, 300], pane=1),
        ],
    )
    fig = render_theme(ThemeData(4, "Thema", panels=[panel])).panels[0].figure
    price, spread, volume = fig.data
    assert price.yaxis == "y" and price.xaxis == "x"
    assert spread.yaxis == "y2" and fig.layout.yaxis2.overlaying == "y"
    assert volume.xaxis == "x2" and volume.yaxis not in ("y", "y2")


@pytest.mark.parametrize(
    "panel, message",
    [
        (PanelData("candle", "Kerzen"), "panel kind"),
        (PanelData("line", "Kurs", series=[SeriesData("Kurs", DAYS, [1, 2, 3], axis="y3")]), "axis"),
        (PanelData("line", "Kurs", series=[SeriesData("Kurs", DAYS, [1, 2, 3], color="#3A8A47")]), "colour token"),
        (PanelData("line", "Kurs", series=[SeriesData("Kurs", DAYS, [1, 2, 3])], overlays=[Band("a", "b")]), "Band series"),
        (PanelData("line", "Kurs", "", "time", series=[SeriesData("Kurs", DAYS, [1, 2, 3])]), "x type"),
        (PanelData("table", "Liste", labels=["a"], columns=["c"], column_types=["money"], rows=[[1]]), "column type"),
    ],
)
def test_renderer_rejects_unknown_hints(panel, message):
    with pytest.raises(ValueError, match=message):
        render_theme(ThemeData(1, "Thema", panels=[panel]))


def test_stored_json_with_unknown_overlay_or_field_is_rejected():
    text = ThemeData(1, "Thema", panels=[PanelData("line", "Kurs", overlays=[HLine(1.0)])]).to_json()
    with pytest.raises(ValueError, match="overlay kind"):
        ThemeData.from_json(text.replace('"hline"', '"arrow"'))
    with pytest.raises(TypeError):
        ThemeData.from_json(text.replace('"reason"', '"grund"'))


def test_slice_window_cuts_series_markers_and_dated_rows_only():
    chart = PanelData(
        "line",
        "Kurs",
        series=[SeriesData("Kurs", ["2025-01-15", "2025-06-30", "2025-12-31"], [1.0, 2.0, 3.0])],
        overlays=[HLine(2.0), Marker("2025-01-15", 1.0, "alt"), Marker("2025-12-31", 3.0, "neu")],
    )
    table = PanelData(
        "table", "Ereignisse", labels=["2025-01-15", "2025-12-31"], columns=["Wert"], column_types=["number"], rows=[[1], [3]]
    )
    labels = PanelData("bar", "Perioden", x_type="category", series=[SeriesData("Wert", ["0y"], [1.0])])
    theme = ThemeData(2, "Thema", note="Hinweis", panels=[chart, table, labels])
    stored = theme.to_json()
    cut = slice_window(theme, 6)
    assert cut.panels[0].series[0] == SeriesData("Kurs", ["2025-06-30", "2025-12-31"], [2.0, 3.0])
    assert cut.panels[0].overlays == [HLine(2.0), Marker("2025-12-31", 3.0, "neu")]
    assert (cut.panels[1].labels, cut.panels[1].rows) == (["2025-12-31"], [[3]])
    assert cut.panels[2] == labels and cut.note == "Hinweis"
    assert theme.to_json() == stored
    assert slice_window(ThemeData(2, "Thema", panels=[labels]), 6).panels == [labels]
