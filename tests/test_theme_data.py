"""Stored theme data: JSON round trip, drawing hints and the renderer's import boundary."""

import ast
import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from portfolio_dashboard.design import (
    COLORS,
    DARK,
    DOWN,
    UP,
    VALUE_COLORS,
    color_scale,
    token_color,
)
from portfolio_dashboard.exploration import theme_data
from portfolio_dashboard.exploration.theme_data import (
    AnalysisUnavailable,
    Band,
    HBarData,
    HeatmapData,
    HLine,
    Marker,
    PanelData,
    SeriesData,
    ThemeData,
    WaterfallStep,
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
        if isinstance(node, ast.Attribute) and node.attr == "number":
            found.append(f"line {node.lineno}: reads the theme number")
        if isinstance(node, (ast.Compare, ast.Match)):
            names = {
                item.id
                for item in ast.walk(node)
                if isinstance(item, ast.Name)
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
    """Exercise both import forms and both forms of topic dispatch."""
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
        "line 4: reads the theme number",
        "line 6: compares the theme number",
    ]


def test_colour_tokens_resolve_only_in_design():
    """Resolve palette slots, semantic tokens and colour scales through the shared design."""
    assert token_color("categorical:1") == COLORS[1]
    assert token_color(f"categorical:{len(COLORS) + 2}") == COLORS[2]
    assert (
        token_color("up"),
        token_color("down"),
        token_color("neutral"),
        token_color("axis"),
    ) == (UP, DOWN, DARK["ink"], DARK["axis"])
    for token in (COLORS[1], "categorical:", "categorical:x", "flat"):
        with pytest.raises(ValueError, match="colour token"):
            token_color(token)
    assert color_scale("diverging_returns") == VALUE_COLORS
    with pytest.raises(ValueError, match="colour scale"):
        color_scale("rainbow")


def test_chart_panel_stores_tokens_iso_dates_and_gaps():
    """Keep chart values, colour selection and missing points through storage."""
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
    """Reject a panel with no usable chart points or table rows."""
    theme = ThemeData(1, "Thema")
    with pytest.raises(AnalysisUnavailable, match="Kurs: keine ausreichenden Daten"):
        theme.add("Kurs", pd.Series([np.nan, np.inf], index=pd.to_datetime(DAYS[:2])))
    with pytest.raises(AnalysisUnavailable, match="Liste: keine Daten"):
        theme.table("Liste", pd.DataFrame())


def test_table_keeps_exact_values_dates_texts_and_labels():
    """Reconstruct typed table columns and preserve decimal scale."""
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
    """Show stored detail columns even when only one of them is plotted."""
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
    """Map each stored chart kind to its trace and layout settings."""
    panel = PanelData(
        kind, "Kategorien", "Mrd. EUR", "category", series=[SeriesData("Umsatz", ["0y", "+1y"], [1.0, 2.0])]
    )
    fig = render_theme(_round_trip(ThemeData(25, "Thema", panels=[panel]))).panels[0].figure
    [trace] = fig.data
    assert (trace.type, getattr(trace, "mode", None)) == (trace_type, mode)
    assert (fig.layout.barmode, fig.layout.hovermode) == (barmode, hovermode)
    assert list(trace.x) == ["0y", "+1y"]


def test_overlays_draw_lines_zones_bands_and_grouped_markers():
    """Draw each overlay and group markers with the same label and colour."""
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
    """Assign each series to the requested plot area."""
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
        (PanelData("pie", "Kreis"), "panel kind"),
        (PanelData("candle", "Kerzen"), "missing series"),
        (PanelData("heatmap", "Matrix"), "requires heatmap"),
        (PanelData("waterfall", "Fluss"), "requires steps"),
        (PanelData("line", "Kurs", series=[SeriesData("Kurs", DAYS, [1, 2, 3])], overlays=[Band("a", "b")]), "Band series"),
        (PanelData("line", "Kurs", "", "time", series=[SeriesData("Kurs", DAYS, [1, 2, 3])]), "x type"),
        (PanelData("table", "Liste", labels=["a"], columns=["c"], column_types=["money"], rows=[[1]]), "column type"),
    ],
)
def test_renderer_rejects_unknown_hints(panel, message):
    """Report an unsupported or inconsistent drawing hint when rendering."""
    with pytest.raises(ValueError, match=message):
        render_theme(ThemeData(1, "Thema", panels=[panel]))


def test_stored_json_with_unknown_overlay_or_field_is_rejected():
    """Reject unknown overlay types and theme fields when reading JSON."""
    text = ThemeData(1, "Thema", panels=[PanelData("line", "Kurs", overlays=[HLine(1.0)])]).to_json()
    with pytest.raises(ValueError, match="overlay kind"):
        ThemeData.from_json(text.replace('"hline"', '"arrow"'))
    with pytest.raises(TypeError):
        ThemeData.from_json(text.replace('"reason"', '"grund"'))


def test_slice_window_cuts_series_markers_and_dated_rows_only():
    """Slice dated data without changing categorical panels or the stored input."""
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


@pytest.mark.parametrize(
    "hint, value", [("axis", "y3"), ("pane", -1), ("pane", 2), ("color", "#123456")]
)
def test_invalid_series_hint_is_rejected_by_codec(hint, value):
    """Malformed hints cannot enter a theme through the JSON reader."""
    theme = ThemeData(1, "Thema")
    theme.add("Kurs", pd.Series([1]))
    raw = json.loads(theme.to_json())
    raw["panels"][0]["series"][0][hint] = value
    with pytest.raises(ValueError):
        ThemeData.from_json(json.dumps(raw))


def test_series_rejects_unpaired_coordinates():
    """Every stored point has both coordinates, including gaps."""
    with pytest.raises(ValueError, match="same length"):
        SeriesData("Kurs", DAYS, [10])


@pytest.mark.parametrize("overlay", [Zone, Marker])
def test_overlay_rejects_raw_colour(overlay):
    """A colour override is always a library-neutral token."""
    with pytest.raises(ValueError, match="colour token"):
        overlay(1, 2, color="#123456")


def test_slice_window_of_table_only_theme_uses_dated_row_labels():
    """Use the latest table date when a theme contains no chart."""
    theme = ThemeData(2, "Ereignisse")
    theme.table("Liste", pd.DataFrame(
        {"Wert": [1, 2, 3]},
        index=[date(2024, 2, 28), date(2024, 2, 29), date(2024, 8, 31)],
    ))
    panel, = slice_window(_round_trip(theme), 6).panels
    assert panel.labels == ["2024-02-29", "2024-08-31"]
    assert panel.rows == [[2], [3]]


def test_mixed_utc_offsets_keep_local_times_in_series_tables_and_windows():
    """The ISO codec retains offsets and slices by the local calendar."""
    # March 30 is the inclusive six-month cutoff, before the offset changes that day.
    dates = pd.to_datetime(["2025-03-29", "2025-03-30", "2025-09-30"]).tz_localize("Europe/Berlin")
    theme = ThemeData(1, "Thema")
    theme.add("Kurs", pd.Series([1, 2, 3], index=dates))
    theme.table("Meldungen", pd.DataFrame({"Datum": dates}, index=dates))
    stored = _round_trip(theme)
    panels = render_theme(stored).panels
    assert [stamp.isoformat() for stamp in panels[0].data.index] == [d.isoformat() for d in dates]
    assert [stamp.isoformat() for stamp in panels[1].data["Datum"]] == [d.isoformat() for d in dates]
    cut = slice_window(stored, 6)
    assert cut.panels[0].series[0].y == [2, 3]
    assert cut.panels[1].labels == [d.isoformat() for d in dates[1:]]


def test_band_respects_secondary_axis_and_gaps_in_either_boundary():
    """Never fill across a missing boundary or between different axes."""
    panel = PanelData(
        "line", "Korridor", x_type="number",
        series=[
            SeriesData("Tief", [1, 2, 3, 4], [1, None, 2, 3], axis="y2"),
            SeriesData("Hoch", [1, 2, 3, 4], [3, 5, 6, 8], axis="y2"),
        ],
        overlays=[Band("Tief", "Hoch")],
    )
    theme = ThemeData(1, "Thema", panels=[panel])
    band = render_theme(theme).panels[0].figure.data[-1]
    assert band.yaxis == "y2"
    assert list(band.x) == [1, 1, None, 3, 4, 4, 3]
    assert list(band.y) == [3, 1, None, 6, 8, 3, 2]
    panel.series[0].axis = "y"
    with pytest.raises(ValueError, match="share an axis"):
        render_theme(theme)


def test_codec_encodes_direct_overlay_and_accepts_defaults_for_empty_collections():
    """Direct drawing hints use the same ISO date and exact decimal encoding as tables."""
    day = date(2026, 1, 2)
    panel = PanelData("line", "Kurs", overlays=[Marker(day, Decimal("10.5000"))])
    theme = ThemeData(1, "Thema", panels=[panel, PanelData("table", "Liste")])
    raw = json.loads(theme.to_json())
    assert raw["panels"][0]["overlays"][0]["x"] == "2026-01-02"
    assert raw["panels"][0]["overlays"][0]["y"] == "10.5000"
    del raw["panels"][1]["series"], raw["panels"][1]["overlays"]
    assert ThemeData.from_json(json.dumps(raw)).panels[1] == PanelData("table", "Liste")


@pytest.mark.parametrize(
    "bars, bounds, reason",
    [
        (None, (10, 11), "requires interval"),
        (HBarData("Volumen", "Wert", "fehlt", "Bis", ["axis"]), (10, 11), "requires interval"),
        (HBarData("Volumen", "Wert", "Von", "Bis", []), (10, 11), "colours must match"),
        (HBarData("Volumen", "Wert", "Von", "Bis", ["axis"]), (11, 10), "ordered bounds"),
    ],
)
def test_hbar_rejects_inconsistent_interval_data(bars, bounds, reason):
    """A malformed stored bar profile cannot be drawn with misleading widths or colours."""
    theme = ThemeData(38, "Profil")
    theme.add(
        "Profil", pd.Series([10], index=pd.to_datetime(DAYS[:1]), name="Kurs"),
        kind="hbar", date_hover=True, hbar=bars,
        details=pd.DataFrame({"Von": [bounds[0]], "Bis": [bounds[1]], "Wert": [100]}),
    )
    with pytest.raises(ValueError, match=reason):
        render_theme(_round_trip(theme))


def test_hbar_codec_rejects_raw_colors():
    """The snapshot reader accepts only CI tokens for interval bar colours."""
    theme = ThemeData(38, "Profil", panels=[
        PanelData("hbar", "Profil", hbar=HBarData("Volumen", "Wert", "Von", "Bis", ["axis"])),
    ])
    with pytest.raises(ValueError, match="colour token"):
        ThemeData.from_json(theme.to_json().replace('"axis"]', '"#123456"]'))


@pytest.mark.parametrize("kind", ["chart", "table"])
def test_nullable_integer_keeps_every_digit_in_details(kind):
    """Missing counts must not force adjacent integers through float64."""
    count = 2**53 + 1
    frame = pd.DataFrame({"Anzahl": pd.array([count, None], dtype="Int64")})
    theme = ThemeData(1, "Thema")
    if kind == "chart":
        theme.add("Anzahl", frame)
    else:
        theme.table("Anzahl", frame)
    panel = render_theme(_round_trip(theme)).panels[0]
    assert int(panel.data.iloc[0, 0]) == count
    assert pd.isna(panel.data.iloc[1, 0])


def test_exact_chart_amount_keeps_precision_in_details():
    """Chart details and CSV export retain the stored decimal scale."""
    amount = Decimal("1234567890.010000000001")
    theme = ThemeData(1, "Thema")
    theme.add("Betrag", pd.Series([amount, None], name="EUR"))
    assert str(render_theme(_round_trip(theme)).panels[0].data.iloc[0, 0]) == str(amount)


def test_marker_only_panel_renders_without_detail_series():
    """An overlay can be the only trace in a panel."""
    panel = PanelData("scatter", "Meldung", overlays=[Marker(DAYS[0], 5, "Ereignis")])
    drawn = render_theme(_round_trip(ThemeData(1, "Thema", panels=[panel]))).panels[0]
    assert drawn.data.empty
    assert list(drawn.figure.data[0].y) == [5]


def test_slice_excludes_markers_after_the_last_data_point():
    """Markers outside either end of the visible window are omitted."""
    panel = PanelData("line", "Kurs", series=[SeriesData("Kurs", DAYS, [1, 2, 3])],
                      overlays=[Marker("2026-01-07", 5)])
    assert slice_window(ThemeData(1, "Thema", panels=[panel]), 6).panels[0].overlays == []


def test_mixed_offset_object_dates_keep_date_semantics():
    """A frame assembled from offset-bearing timestamps still has dated rows."""
    dates = [pd.Timestamp("2025-03-29T10:00:00+01:00"), pd.Timestamp("2025-09-30T10:00:00+02:00")]
    theme = ThemeData(1, "Thema")
    theme.table("Meldungen", pd.DataFrame({"Datum": dates}, index=dates))
    stored = _round_trip(theme)
    panel = slice_window(stored, 6).panels[0]
    assert panel.labels == [dates[-1].isoformat()]
    assert render_theme(stored).panels[0].data["Datum"].tolist() == dates


def test_marker_only_window_ends_at_last_marker():
    """When markers supply the only dates, slice relative to the latest marker."""
    old, new = Marker("2024-01-02", 1), Marker("2026-01-02", 2)
    theme = ThemeData(1, "Thema", panels=[PanelData("scatter", "Meldungen", overlays=[old, new])])
    assert slice_window(theme, 6).panels[0].overlays == [new]


def test_candle_panel_round_trips_with_lines_and_volume_pane():
    """Store OHLC, overlay lines and pane-1 volume bars through JSON and render two panes."""
    frame = pd.DataFrame(
        {
            "Open": [10.0, 11.0, 12.0],
            "High": [12.0, 13.0, 14.0],
            "Low": [9.0, 10.0, 11.0],
            "Close": [11.0, 10.5, 13.5],
            "SMA 20": [10.0, 10.5, 11.0],
            "Volume": [1e6, 2e6, 3e6],
        },
        index=pd.to_datetime(DAYS),
    )
    theme = ThemeData(4, "Kerzen")
    theme.candle(
        "Letzte Tage",
        frame,
        ohlc_name="OHLC USD",
        price_unit="USD",
        volume=frame["Volume"] / 1e6,
        volume_name="Volumen",
        volume_unit="Mio. Aktien",
        lines=("SMA 20",),
    )
    drawn = render_theme(_round_trip(theme)).panels[0]
    candle, line, volume = drawn.figure.data
    assert (candle.type, line.type, volume.type) == ("candlestick", "scatter", "bar")
    assert candle.name == "OHLC USD"
    assert candle.yaxis == line.yaxis == "y" and volume.yaxis == "y2"
    assert drawn.figure.layout.yaxis.title.text == "USD"
    assert drawn.figure.layout.yaxis2.title.text == "Mio. Aktien"
    pd.testing.assert_frame_equal(drawn.data, frame)


def test_heatmap_panel_validates_shape_bounds_and_scale_token():
    """Reject malformed heatmap metadata and round-trip valid numeric and text heatmaps."""
    with pytest.raises(ValueError, match="colour scale"):
        HeatmapData(["a"], ["r"], [[1.0]], [["1"]], -1, 1, colorscale="custom")
    with pytest.raises(ValueError, match="finite"):
        HeatmapData(["a"], ["r"], [[1.0]], [["1"]], -1, float("inf"))
    with pytest.raises(ValueError, match="rows must match"):
        HeatmapData(["a"], ["r1", "r2"], [[1.0]], [["1"]], -1, 1)
    with pytest.raises(ValueError, match="z columns"):
        HeatmapData(["a", "b"], ["r"], [[1.0]], [["1", "2"]], -1, 1)
    with pytest.raises(ValueError, match="text columns"):
        HeatmapData(["a", "b"], ["r"], [[1.0, 2.0]], [["1"]], -1, 1)

    frame = pd.DataFrame([[1.5, np.nan]], index=["MSFT"], columns=["10/2025", "11/2025"])
    theme = ThemeData(6, "Monate")
    theme.heatmap(
        "Renditen",
        frame,
        text=[["+1.5%", "n. v."]],
        zmin=-10,
        zmax=10,
        zmid=0,
        colorbar_title="Rendite %",
        colorbar_suffix="%",
    )
    drawn = render_theme(_round_trip(theme)).panels[0]
    [trace] = drawn.figure.data
    assert (trace.type, trace.zmin, trace.zmax, trace.zmid) == ("heatmap", -10, 10, 0)
    assert list(trace.z[0]) == [1.5, None]
    assert list(trace.text[0]) == ["+1.5%", "n. v."]


def test_waterfall_panel_validates_measures_and_preserves_order():
    """Keep step order, values and totals through storage."""
    with pytest.raises(ValueError, match="waterfall measure"):
        WaterfallStep("X", 1.0, "sum")
    frame = pd.DataFrame({"A": [10.0], "B": [3.0], "C": [7.0]})
    theme = ThemeData(29, "Wasserfall")
    theme.waterfall(
        "Überleitung",
        frame,
        [
            WaterfallStep("A", 10.0, "absolute", "10.00"),
            WaterfallStep("B", -3.0, "relative", "-3.00"),
            WaterfallStep("C", 7.0, "total", "7.00"),
        ],
        unit="Mrd. USD",
    )
    [trace] = render_theme(_round_trip(theme)).panels[0].figure.data
    assert list(trace.measure) == ["absolute", "relative", "total"]
    assert list(trace.y) == [10.0, -3.0, 7.0]


def test_series_kind_text_and_individual_marker_validation():
    """Validate optional per-series role/text and preserve unnamed hover markers."""
    with pytest.raises(ValueError, match="series kind"):
        SeriesData("S", DAYS, [1, 2, 3], kind="pie")
    with pytest.raises(ValueError, match="same length as x"):
        SeriesData("S", DAYS, [1, 2, 3], text=["only-one"])

    panel = PanelData(
        "line",
        "Kurs",
        series=[SeriesData("Kurs", DAYS, [10.0, 11.0, 12.0])],
        overlays=[
            Marker(DAYS[0], 10.0, color="up", text="Event A"),
            Marker(DAYS[2], 12.0, color="down", text="Event B"),
        ],
    )
    fig = render_theme(_round_trip(ThemeData(2, "Thema", panels=[panel]))).panels[0].figure
    _, first, second = fig.data
    assert first.showlegend is False and second.showlegend is False
    assert (first.name, second.name) == (None, None)
    assert (list(first.text), list(second.text)) == (["Event A"], ["Event B"])


def test_scatter_with_date_details_index_keeps_both_types():
    """Numeric scatter x values can coexist with date-indexed details rows."""
    details = pd.DataFrame(
        {"x": [1.0, 2.0], "y": [3.0, -1.0]},
        index=pd.Index(pd.to_datetime(DAYS[:2]), name="Datum"),
    )
    theme = ThemeData(11, "Reaktion")
    theme.scatter(
        "Reaktion",
        [("", [1.0, 2.0], [3.0, -1.0], "categorical:1", ["E1", "E2"])],
        details,
        x_title="Überraschung (%)",
        y_title="Kurs (%)",
        height=350,
    )
    stored = _round_trip(theme)
    assert stored.panels[0].x_type == "number"
    assert stored.panels[0].label_type == "date"
    drawn = render_theme(stored).panels[0]
    assert list(drawn.figure.data[0].text) == ["E1", "E2"]
    assert drawn.figure.layout.xaxis.title.text == "Überraschung (%)"
    pd.testing.assert_frame_equal(drawn.data, details)


def test_slice_window_preserves_non_date_label_type():
    """A date-series panel with numbered row labels does not crash during window slicing."""
    panel = PanelData(
        "line",
        "Kurs",
        series=[SeriesData("Kurs", ["2025-01-02", "2026-01-02"], [1.0, 2.0])],
        label_type="number",
        labels=[0, 1],
        columns=["Wert"],
        column_types=["number"],
        rows=[[10], [20]],
    )
    cut = slice_window(ThemeData(1, "Thema", panels=[panel]), 6).panels[0]
    assert cut.series[0].x == ["2026-01-02"]
    assert cut.labels == [0, 1] and cut.rows == [[10], [20]]


def test_slice_window_filters_series_text_with_points():
    """Keep per-point hover text aligned when slicing a dated series."""
    panel = PanelData(
        "scatter",
        "Meldungen",
        series=[SeriesData("S", ["2025-01-02", "2026-01-02"], [1.0, 2.0], text=["old", "new"])],
    )
    cut = slice_window(ThemeData(1, "Thema", panels=[panel]), 6).panels[0]
    assert cut.series[0].x == ["2026-01-02"]
    assert cut.series[0].y == [2.0]
    assert cut.series[0].text == ["new"]


def test_stack_panel_keeps_stack_barmode_with_x_title():
    """Setting x_title must not silently switch a stack panel back to grouped bars."""
    panel = PanelData(
        "stack",
        "Stapel",
        x_title="Periode",
        series=[
            SeriesData("A", ["2025"], [1.0]),
            SeriesData("B", ["2025"], [2.0]),
        ],
    )
    fig = render_theme(ThemeData(1, "Thema", panels=[panel])).panels[0].figure
    assert fig.layout.barmode == "stack"
    assert fig.layout.xaxis.title.text == "Periode"


def test_line_axis_ignores_zones_and_refits_on_slice():
    """Zones do not stretch a line chart's axis, also for stored and sliced data (#251)."""
    def panel(**hints):
        return PanelData(
            "line", "Kurs", "EUR",
            **{
                "series": [SeriesData("Kurs", ["2025-01-02", "2026-01-02", "2026-01-05"], [300.0, 100.0, 110.0])],
                "overlays": [Zone(295.0, 305.0, "Stärke 1", "down")],
                **hints,
            },
        )

    def axis(theme):
        return render_theme(theme).panels[0].figure.layout.yaxis.range

    stored = _round_trip(ThemeData(1, "Thema", panels=[panel()]))
    assert list(axis(slice_window(stored, 6))) == pytest.approx([99.5, 110.5])
    # An explicit range wins; without zones Plotly's autorange stays.
    assert list(axis(ThemeData(1, "Thema", panels=[panel(y_range=[0.0, 200.0])]))) == [0.0, 200.0]
    assert axis(ThemeData(1, "Thema", panels=[panel(overlays=[])])) is None
    flat = panel(series=[SeriesData("Kurs", DAYS, [100.0, 100.0, 100.0])])
    assert list(axis(ThemeData(1, "Thema", panels=[flat]))) == [95.0, 105.0]
