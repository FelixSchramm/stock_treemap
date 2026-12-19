"""Stored form of an analysis theme: plain data plus library-neutral drawing hints.

The Pi computes a theme once (``charts.compute_theme``) and stores ``ThemeData`` as
JSON; any renderer draws it. ``render_theme`` draws it with Plotly and branches only
on panel and overlay kinds, never on the theme number. This module must not import
calculation modules (``calculations``, ``technicals``, ``dcf``, ``exploration/data``),
so the app can draw stored themes without them. See "Theme-Daten" in EXPLORATION.md.
"""

import json
import math
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ..design import COLORS, DARK, DOWN, UP, color_scale, style_figure, token_color

CHART_KINDS = ("line", "bar", "stack", "scatter", "candle", "heatmap", "waterfall")
SERIES_KINDS = ("line", "bar", "open", "high", "low", "close")
OHLC_KINDS = ("open", "high", "low", "close")
WATERFALL_MEASURES = ("absolute", "relative", "total")
# Markers never rely on colour alone (CI note): direction also shows as a triangle.
MARKER_SYMBOLS = {"up": "triangle-up", "down": "triangle-down"}


class AnalysisUnavailable(ValueError):
    """A safe, user-facing explanation of an invalid financial analysis."""


@dataclass
class Panel:
    """One drawn panel: title, details table, Plotly figure (None for a table) and unit."""

    title: str
    data: pd.DataFrame
    figure: go.Figure | None = None
    unit: str = ""


@dataclass
class Analysis:
    """A drawn topic as the app shows it: panels, note, source and takeaway."""

    title: str
    note: str = ""
    panels: list[Panel] = field(default_factory=list)
    source: str = "Yahoo Finance / yfinance"
    takeaway: str = ""

    def add(self, title, data, unit="", kind="line", *, colors=None):
        """Append a chart panel drawn directly from a frame (themes not yet in ``ThemeData``).

        :param title: panel title
        :param data: series or frame, one trace per column
        :param unit: y-axis unit
        :param kind: ``line``, ``bar``, ``stack`` or ``scatter``
        :param colors: hex colour per column, default palette by position
        :return: the Plotly figure for further traces
        """
        data = _clean_frame(title, data)
        fig = go.Figure()
        for i, col in enumerate(data.columns):
            color = (colors or {}).get(col, COLORS[i % len(COLORS)])
            fig.add_trace(_trace(kind, str(col), data.index, data[col], unit, color))
        _layout(fig, kind, unit)
        self.panels.append(Panel(title, data, fig, unit))
        return fig

    def table(self, title, data):
        """Append a table panel.

        :param title: panel title
        :param data: non-empty frame
        :return: None
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        self.panels.append(Panel(title, data))


@dataclass
class SeriesData:
    """One plotted series.

    :param name: legend name, also the column name in the details table
    :param x: x values in the panel's ``x_type`` (dates as ISO text)
    :param y: numbers, ``None`` for a gap
    :param axis: ``y`` or ``y2`` (secondary axis)
    :param pane: 0 = main pane, 1 = lower pane (e.g. volume)
    :param color: CI colour name, ``None`` = ``categorical:<position in the panel>``
    :param kind: optional per-series role (``line``, ``bar``, ``open``, ``high``,
        ``low``, ``close``); ``None`` uses the panel kind
    :param text: optional per-point hover label
    """

    name: str
    x: list
    y: list
    axis: str = "y"
    pane: int = 0
    color: str | None = None
    kind: str | None = None
    text: list[str] | None = None

    def __post_init__(self):
        """Keep invalid series hints out of stored themes."""
        if len(self.x) != len(self.y):
            raise ValueError("Series x and y must have the same length.")
        if self.axis not in ("y", "y2"):
            raise ValueError("Series axis must be 'y' or 'y2'.")
        if type(self.pane) is not int or self.pane not in (0, 1):
            raise ValueError("Series pane must be 0 or 1.")
        if self.color is not None:
            token_color(self.color)
        if self.kind is not None and self.kind not in SERIES_KINDS:
            raise ValueError(f"Unknown series kind: {self.kind!r}")
        if self.text is not None and len(self.text) != len(self.x):
            raise ValueError("Series text must have the same length as x.")


@dataclass
class HLine:
    """Horizontal line at ``value``."""

    value: float
    label: str = ""
    kind: str = field(default="hline", init=False)


@dataclass
class Zone:
    """Horizontal zone between ``low`` and ``high``."""

    low: float
    high: float
    label: str = ""
    color: str | None = None
    kind: str = field(default="zone", init=False)

    def __post_init__(self):
        """Check the optional CI colour token."""
        if self.color is not None:
            token_color(self.color)


@dataclass
class Band:
    """Filled area between two series of the panel, named ``lower`` and ``upper``."""

    lower: str
    upper: str
    kind: str = field(default="band", init=False)


@dataclass
class Marker:
    """Single marked point; markers with the same label and colour share one legend entry.

    Unnamed markers that carry ``text`` stay individual hover-only points.
    """

    x: object
    y: float
    label: str = ""
    color: str | None = None
    text: str | None = None
    kind: str = field(default="marker", init=False)

    def __post_init__(self):
        """Check the optional CI colour token."""
        if self.color is not None:
            token_color(self.color)


@dataclass
class HeatmapData:
    """Matrix and colour mapping of a ``heatmap`` panel.

    :param x: column labels
    :param y: row labels
    :param z: row-major matrix of numbers (``None`` for gaps)
    :param text: row-major cell text (formatted strings or numbers)
    :param zmin: lower end of the colour scale
    :param zmax: upper end of the colour scale
    :param zmid: midpoint of the colour scale
    :param colorscale: CI colour-scale token name
    :param colorbar_title: colour-bar title
    :param colorbar_suffix: optional suffix for colour-bar ticks
    :param text_format: optional format for numeric ``text`` cells (e.g. ``".0f"``)
    :param value_unit: unit shown for numeric ``text`` cells on hover
    """

    x: list
    y: list
    z: list[list]
    text: list[list]
    zmin: float
    zmax: float
    zmid: float = 0.0
    colorscale: str = "diverging_returns"
    colorbar_title: str = ""
    colorbar_suffix: str = ""
    text_format: str = ""
    value_unit: str = ""

    def __post_init__(self):
        """Validate colour-scale token, finite bounds and matrix shape."""
        color_scale(self.colorscale)
        if not all(math.isfinite(float(v)) for v in (self.zmin, self.zmax, self.zmid)):
            raise ValueError("Heatmap zmin, zmax and zmid must be finite numbers.")
        if len(self.z) != len(self.y) or len(self.text) != len(self.y):
            raise ValueError("Heatmap z and text rows must match y labels.")
        for row in self.z:
            if len(row) != len(self.x):
                raise ValueError("Heatmap z columns must match x labels.")
        for row in self.text:
            if len(row) != len(self.x):
                raise ValueError("Heatmap text columns must match x labels.")


@dataclass
class WaterfallStep:
    """One step of a ``waterfall`` panel.

    :param label: step label on the x-axis
    :param value: numeric value of the step
    :param measure: ``absolute``, ``relative`` or ``total``
    :param text: formatted value label shown on the bar
    """

    label: str
    value: float
    measure: str
    text: str = ""

    def __post_init__(self):
        """Validate the step measure."""
        if self.measure not in WATERFALL_MEASURES:
            raise ValueError(f"Unknown waterfall measure: {self.measure!r}")


OVERLAYS = {"hline": HLine, "zone": Zone, "band": Band, "marker": Marker}


@dataclass
class PanelData:
    """One panel: a chart of series and overlays, or a table.

    ``labels``, ``columns``, ``column_types`` and ``rows`` are the table of a ``table``
    panel and, for a chart, its details rows; empty for a chart means the details
    are its series (one column each).

    :param kind: ``line``, ``bar``, ``stack``, ``scatter``, ``candle``, ``heatmap``,
        ``waterfall`` or ``table``
    :param title: panel title
    :param unit: y-axis unit
    :param x_type: ``date``, ``category`` or ``number`` for series x, marker x and row labels
    :param x_name: name of the x values (index of the details table)
    :param series: plotted series
    :param overlays: ``HLine``, ``Zone``, ``Band`` and ``Marker`` items
    :param labels: row labels
    :param columns: column names
    :param column_types: ``number``, ``date``, ``decimal`` (exact text) or ``text`` per column
    :param rows: cell values per row
    :param x_title: optional x-axis title
    :param y_title: optional y-axis title override when different from ``unit``
    :param y2_title: optional lower-pane y-axis title
    :param height: optional figure height in pixels
    :param heatmap: matrix data for a ``heatmap`` panel
    :param steps: ordered steps for a ``waterfall`` panel
    :param label_type: optional row-label type when different from ``x_type``
    """

    kind: str
    title: str
    unit: str = ""
    x_type: str = "date"
    x_name: str | None = None
    series: list[SeriesData] = field(default_factory=list)
    overlays: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    column_types: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)
    x_title: str = ""
    y_title: str | None = None
    y2_title: str = ""
    height: int | None = None
    heatmap: HeatmapData | None = None
    steps: list[WaterfallStep] = field(default_factory=list)
    label_type: str | None = None


@dataclass
class ThemeData:
    """Stored result of one theme; ``status`` is ``ok`` or ``unavailable`` with a German ``reason``."""

    number: int
    title: str
    status: str = "ok"
    reason: str = ""
    note: str = ""
    takeaway: str = ""
    panels: list[PanelData] = field(default_factory=list)

    def add(self, title, data, unit="", kind="line", *, colors=None):
        """Append a chart panel with one series per column of ``data``.

        :param title: panel title
        :param data: series or frame indexed by dates, labels or numbers
        :param unit: y-axis unit
        :param kind: ``line``, ``bar``, ``stack`` or ``scatter``
        :param colors: CI colour name per column, default by position
        :return: the new panel, e.g. for overlays
        """
        data = _clean_frame(title, data)
        x_type, x = _encode_index(data.index)
        series = [
            SeriesData(
                str(col), x, [_encode_number(v) for v in data.iloc[:, i].tolist()],
                color=(colors or {}).get(col),
            )
            for i, col in enumerate(data.columns)
        ]
        panel = PanelData(kind, title, unit, x_type, _text(data.index.name), series)
        self.panels.append(panel)
        return panel

    def table(self, title, data):
        """Append a table panel with all rows of ``data``.

        :param title: panel title
        :param data: frame; index becomes the row labels
        :return: None
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        self.panels.append(PanelData("table", title, **_encode_table(data)))

    def candle(
        self,
        title,
        data,
        *,
        ohlc_name,
        price_unit,
        volume,
        volume_name,
        volume_unit,
        lines=(),
        height=550,
    ):
        """Append a candlestick panel with optional moving-average lines and volume pane.

        :param title: panel title
        :param data: frame with ``Open``, ``High``, ``Low``, ``Close`` (used for details)
        :param ohlc_name: legend name of the candlestick trace
        :param price_unit: y-axis title of the price pane
        :param volume: volume series shown as bars in pane 1
        :param volume_name: legend name of the volume bars
        :param volume_unit: y-axis title of the volume pane
        :param lines: column names of overlay lines on pane 0
        :param height: figure height in pixels
        :return: the new panel
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        x_type, x = _encode_index(data.index)
        series = [
            SeriesData(
                ohlc_name if kind == "open" else col,
                x,
                [_encode_number(v) for v in data[col].tolist()],
                kind=kind,
            )
            for col, kind in zip(("Open", "High", "Low", "Close"), OHLC_KINDS)
        ]
        for i, col in enumerate(lines):
            series.append(
                SeriesData(
                    col,
                    x,
                    [_encode_number(v) for v in data[col].tolist()],
                    color=f"categorical:{i + 1}",
                    kind="line",
                )
            )
        series.append(
            SeriesData(
                volume_name,
                x,
                [_encode_number(v) for v in volume.tolist()],
                pane=1,
                color="axis",
                kind="bar",
            )
        )
        panel = PanelData(
            "candle",
            title,
            x_type=x_type,
            series=series,
            y_title=price_unit,
            y2_title=volume_unit,
            height=height,
            **{k: v for k, v in _encode_table(data).items() if k not in ("x_type",)},
        )
        self.panels.append(panel)
        return panel

    def heatmap(
        self,
        title,
        data,
        *,
        z=None,
        text=None,
        zmin,
        zmax,
        zmid=0.0,
        colorscale="diverging_returns",
        colorbar_title="",
        colorbar_suffix="",
        text_format="",
        value_unit="",
        x_title="",
        y_title="",
        height=390,
    ):
        """Append a heatmap panel backed by ``data`` as its details table.

        :param title: panel title
        :param data: details frame (rows = y, columns = x)
        :param z: optional matrix overriding ``data`` values for colours
        :param text: optional matrix of cell text or numeric values
        :param zmin: lower bound of the colour scale
        :param zmax: upper bound of the colour scale
        :param zmid: midpoint of the colour scale
        :param colorscale: CI colour-scale token name
        :param colorbar_title: colour-bar title
        :param colorbar_suffix: optional suffix for colour-bar ticks
        :param text_format: optional format for numeric ``text`` cells
        :param value_unit: unit shown for numeric ``text`` cells on hover
        :param x_title: optional x-axis title
        :param y_title: optional y-axis title
        :param height: figure height in pixels
        :return: the new panel
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        z_source = data.to_numpy() if z is None else z
        t_source = data.to_numpy() if text is None else text
        x = [_encode(value) for value in data.columns.tolist()]
        y = [_encode(value) for value in data.index.tolist()]
        z_matrix = [[_encode_number(value) for value in row] for row in z_source]
        t_matrix = [[_encode(value) for value in row] for row in t_source]
        panel = PanelData(
            "heatmap",
            title,
            x_title=x_title,
            y_title=y_title or None,
            height=height,
            heatmap=HeatmapData(
                x=x,
                y=y,
                z=z_matrix,
                text=t_matrix,
                zmin=float(zmin),
                zmax=float(zmax),
                zmid=float(zmid),
                colorscale=colorscale,
                colorbar_title=colorbar_title,
                colorbar_suffix=colorbar_suffix,
                text_format=text_format,
                value_unit=value_unit,
            ),
            **_encode_table(data),
        )
        self.panels.append(panel)
        return panel

    def waterfall(self, title, data, steps, *, unit, height=390):
        """Append a waterfall panel with ordered steps.

        :param title: panel title
        :param data: details frame
        :param steps: sequence of ``WaterfallStep`` items
        :param unit: y-axis title and hover unit
        :param height: figure height in pixels
        :return: the new panel
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        panel = PanelData(
            "waterfall",
            title,
            y_title=unit,
            height=height,
            steps=[
                WaterfallStep(step.label, _encode_number(step.value), step.measure, step.text)
                for step in steps
            ],
            **_encode_table(data),
        )
        self.panels.append(panel)
        return panel

    def scatter(self, title, groups, data, *, x_title="", y_title="", height=None):
        """Append a numeric scatter panel with custom details table.

        :param title: panel title
        :param groups: iterable of ``(name, x_values, y_values, color, text)`` tuples
        :param data: details frame
        :param x_title: x-axis title
        :param y_title: y-axis title
        :param height: optional figure height in pixels
        :return: the new panel
        """
        if data.empty:
            raise AnalysisUnavailable(f"{title}: keine Daten.")
        series = [
            SeriesData(
                name,
                [_encode_number(v) for v in x_values],
                [_encode_number(v) for v in y_values],
                color=color,
                text=list(text) if text is not None else None,
            )
            for name, x_values, y_values, color, text in groups
        ]
        table_fields = _encode_table(data)
        label_type = table_fields.pop("x_type")
        panel = PanelData(
            "scatter",
            title,
            x_type="number",
            label_type=None if label_type == "number" else label_type,
            series=series,
            x_title=x_title,
            y_title=y_title or None,
            height=height,
            **table_fields,
        )
        self.panels.append(panel)
        return panel

    def to_json(self) -> str:
        """Serialise for storage: dates ISO, numbers as JSON numbers, exact values as text.

        :return: JSON text
        """
        return json.dumps(asdict(self), default=_encode, ensure_ascii=False, allow_nan=False)

    @classmethod
    def from_json(cls, text: str) -> "ThemeData":
        """Read stored theme data; unknown fields or overlay kinds raise.

        :param text: JSON text from ``to_json``
        :return: theme data
        """
        raw = json.loads(text)
        panels = []
        for panel in raw.pop("panels"):
            series = [SeriesData(**item) for item in panel.pop("series", [])]
            overlays = [_overlay(item) for item in panel.pop("overlays", [])]
            heatmap_raw = panel.pop("heatmap", None)
            heatmap = HeatmapData(**heatmap_raw) if heatmap_raw is not None else None
            steps = [WaterfallStep(**item) for item in panel.pop("steps", [])]
            panels.append(
                PanelData(**panel, series=series, overlays=overlays, heatmap=heatmap, steps=steps)
            )
        return cls(**raw, panels=panels)


def _overlay(raw: dict):
    """Build an overlay from its stored form.

    :param raw: stored overlay with ``kind``
    :return: overlay object
    """
    kind = raw.pop("kind")
    if kind not in OVERLAYS:
        raise ValueError(f"Unknown overlay kind: {kind!r}")
    return OVERLAYS[kind](**raw)


@dataclass(frozen=True)
class ThemeControls:
    """Controls of the control bar that change a theme's result.

    :param currency: depends on the comparison currency
    :param total: depends on the return basis
    :param window: ``None``; ``slice`` (the window only cuts stored series, see
        ``slice_window``) or ``values`` (the window changes values or texts)
    :param comparison: built from per-company comparison data (#209)
    """

    currency: bool = False
    total: bool = False
    window: str | None = None
    comparison: bool = False


_SLICE = ThemeControls(window="slice")
_VALUES = ThemeControls(window="values")
_COMPARISON = ThemeControls(currency=True, total=True, window="values", comparison=True)
THEME_CONTROLS = dict.fromkeys(range(1, 40), ThemeControls()) | {
    1: _SLICE,
    # The Ereignisse table is numbered 0..n-1 and event bounds depend on the first trading day.
    2: _VALUES,
    5: _COMPARISON,
    6: _COMPARISON,
    7: _COMPARISON,
    8: _COMPARISON,
    13: _COMPARISON,
    30: _SLICE,
    31: _SLICE,
    32: _VALUES,  # the takeaway names the last crossing inside the window
    33: ThemeControls(currency=True, total=True, window="values"),
    34: _SLICE,
    35: _SLICE,
    36: _VALUES,  # the takeaway counts skipped days inside the window
    37: _VALUES,
}


def render_theme(theme: ThemeData) -> Analysis:
    """Draw stored theme data with Plotly.

    :param theme: theme data
    :return: analysis with one panel per stored panel
    :raises AnalysisUnavailable: with the stored reason for an unavailable theme
    """
    if theme.status != "ok":
        raise AnalysisUnavailable(theme.reason)
    analysis = Analysis(theme.title, theme.note, takeaway=theme.takeaway)
    for panel in theme.panels:
        if panel.kind == "table":
            analysis.panels.append(Panel(panel.title, _table_frame(panel), unit=panel.unit))
        else:
            figure, data = _chart(panel)
            analysis.panels.append(Panel(panel.title, data, figure, panel.unit))
    return analysis


def slice_window(theme: ThemeData, months: int) -> ThemeData:
    """Cut date series, markers and date-labelled rows to the last ``months`` months.

    The latest series or row date ends the window. A marker-only theme uses its last marker.

    :param theme: theme data computed for a longer window
    :param months: window in months
    :return: new theme data; the input stays unchanged
    """
    dated = [panel for panel in theme.panels if panel.x_type == "date"]
    stamps = [stamp for panel in dated for item in panel.series for stamp in _dates(item.x)]
    stamps.extend(
        stamp
        for panel in dated
        if panel.label_type in (None, "date")
        for stamp in _dates(panel.labels)
    )
    if not any(pd.notna(stamp) for stamp in stamps):
        stamps = _dates([item.x for panel in dated for item in panel.overlays if isinstance(item, Marker)])
    end = max((stamp for stamp in stamps if pd.notna(stamp)), default=None)
    if end is None:
        return replace(theme)
    start = end - pd.DateOffset(months=months)
    panels = []
    for panel in theme.panels:
        if panel.x_type != "date":
            panels.append(panel)
            continue
        series = []
        for item in panel.series:
            keep = [stamp >= start for stamp in _dates(item.x)]
            text = _kept(item.text, keep) if item.text is not None else None
            series.append(replace(item, x=_kept(item.x, keep), y=_kept(item.y, keep), text=text))
        overlays = [
            item
            for item in panel.overlays
            if not isinstance(item, Marker) or start <= _dates([item.x])[0] <= end
        ]
        keep = (
            [stamp >= start for stamp in _dates(panel.labels)]
            if panel.label_type in (None, "date")
            else [True] * len(panel.labels)
        )
        panels.append(
            replace(
                panel,
                series=series,
                overlays=overlays,
                labels=_kept(panel.labels, keep),
                rows=_kept(panel.rows, keep),
            )
        )
    return replace(theme, panels=panels)


def _dates(values: list) -> list[pd.Timestamp]:
    """Read stored ISO dates.

    :param values: ISO texts
    :return: timestamps
    """
    # Calendar windows follow the displayed local dates, including across DST.
    return [pd.Timestamp(stamp).tz_localize(None) for stamp in values]


def _kept(values: list, keep: list[bool]) -> list:
    """Keep the items whose flag is set.

    :param values: items
    :param keep: one flag per item
    :return: kept items
    """
    return [value for value, flag in zip(values, keep) if flag]


def _clean_frame(title, data) -> pd.DataFrame:
    """Turn chart input into a frame without infinities; reject empty input.

    :param title: panel title for the error text
    :param data: series or frame
    :return: cleaned copy
    """
    data = data.to_frame() if isinstance(data, pd.Series) else data.copy()
    data = data.replace([np.inf, -np.inf], np.nan)
    if data.empty or data.isna().all().all():
        raise AnalysisUnavailable(f"{title}: keine ausreichenden Daten.")
    return data


def _trace(kind, name, x, y, unit, color, *, text=None, x_title="", y_title="", explicit_kind=False):
    """Build one Plotly trace of a chart panel.

    :param kind: trace kind
    :param name: series name
    :param x: x values
    :param y: y values
    :param unit: unit for the hover text
    :param color: hex colour
    :param text: optional per-point hover text
    :param x_title: optional x-axis title for scatter hover labels
    :param y_title: optional y-axis title for scatter hover labels
    :param explicit_kind: True when ``kind`` came from ``SeriesData.kind``
    :return: bar or scatter trace
    """
    if kind in ("bar", "stack"):
        return go.Bar(
            x=x,
            y=y,
            name=name,
            marker_color=color,
            hovertemplate=(
                f"%{{x}}<br>{name}: %{{y:,.2f}} {unit}<extra></extra>"
                if not explicit_kind
                else None
            ),
        )
    if kind == "scatter" and text is not None:
        return go.Scatter(
            x=x,
            y=y,
            name=name or None,
            mode="markers",
            text=text,
            marker=dict(color=color, size=9),
            hovertemplate=(
                f"%{{text}}<br>{x_title}: %{{x:+.2f}}<br>{y_title}: %{{y:+.2f}}<extra></extra>"
                if x_title
                else "%{text}<br>%{x:+.2f}<br>%{y:+.2f}<extra></extra>"
            ),
        )
    if kind == "scatter" and x_title:
        return go.Scatter(
            x=x,
            y=y,
            name=name or None,
            mode="markers",
            marker=dict(color=color, size=8),
            hovertemplate=f"{x_title}: %{{x:.2f}}<br>{y_title}: %{{y:.2f}}<extra>%{{fullData.name}}</extra>",
        )
    if explicit_kind and kind == "line":
        return go.Scatter(
            x=x,
            y=y,
            name=name or None,
            line=dict(color=color, width=2),
            connectgaps=False,
            hovertemplate=f"{name}: %{{y:,.2f}} {unit}<extra></extra>" if unit else None,
        )
    args = dict(
        x=x,
        y=y,
        name=name,
        hovertemplate=f"%{{x}}<br>{name}: %{{y:,.2f}} {unit}<extra></extra>",
    )
    return go.Scatter(
        **args,
        mode="markers" if kind == "scatter" else "lines",
        line=dict(color=color, width=2),
        marker=dict(color=color, size=8),
        connectgaps=False,
    )


def _layout(fig, kind, unit, *, x_title="", y_title=None, y2_title="", height=None, split=False):
    """Apply the shared chart layout and CI styling.

    :param fig: figure
    :param kind: panel kind
    :param unit: y-axis title
    :param x_title: optional x-axis title
    :param y_title: optional y-axis title override
    :param y2_title: optional lower-pane y-axis title
    :param height: optional figure height in pixels
    :param split: True when the figure uses subplots
    :return: None
    """
    y_axis = unit if y_title is None else y_title
    settings = {"height": height or 340}
    if kind in ("line", "bar", "stack", "scatter") and not x_title:
        settings["hovermode"] = "closest" if kind == "scatter" else "x unified"
        settings["barmode"] = "stack" if kind == "stack" else "group"
    elif kind == "stack":
        settings["barmode"] = "stack"
    if x_title:
        settings["xaxis_title"] = x_title
    if kind == "candle":
        settings["xaxis_rangeslider_visible"] = False
    if split:
        fig.update_yaxes(title_text=y_axis, row=1, col=1)
        if y2_title:
            fig.update_yaxes(title_text=y2_title, row=2, col=1)
    elif y_axis:
        settings["yaxis_title"] = y_axis
    fig.update_layout(**settings)
    style_figure(fig)


def _heatmap_trace(panel: PanelData) -> go.Heatmap:
    """Build the Plotly heatmap trace for a ``heatmap`` panel.

    :param panel: heatmap panel
    :return: configured heatmap trace
    """
    if panel.heatmap is None:
        raise ValueError("Heatmap panel requires heatmap data.")
    hm = panel.heatmap
    colorbar = dict(title=hm.colorbar_title)
    if hm.colorbar_suffix:
        colorbar["ticksuffix"] = hm.colorbar_suffix
    common = dict(
        x=hm.x,
        y=hm.y,
        z=hm.z,
        colorscale=color_scale(hm.colorscale),
        zmin=hm.zmin,
        zmax=hm.zmax,
        zmid=hm.zmid,
        text=hm.text,
        textfont_color="white",
        colorbar=colorbar,
    )
    if hm.text_format:
        y_label = panel.y_title or ""
        return go.Heatmap(
            **common,
            customdata=hm.text,
            texttemplate=f"%{{text:{hm.text_format}}}",
            hovertemplate=(
                f"{panel.x_title}: %{{x:.0f}} · {y_label}: %{{y:.0f}}"
                f"<br>Wert: %{{customdata:.2f}} {hm.value_unit}"
                "<br>Abstand: %{z:+.1f}%<extra></extra>"
            ),
        )
    return go.Heatmap(
        **common,
        texttemplate="%{text}",
        hoverongaps=False,
        hovertemplate="%{y} · %{x}<br>%{z:+.2f}%<extra></extra>",
    )


def _waterfall_trace(panel: PanelData) -> go.Waterfall:
    """Build the Plotly waterfall trace for a ``waterfall`` panel.

    :param panel: waterfall panel
    :return: configured waterfall trace
    """
    if not panel.steps:
        raise ValueError("Waterfall panel requires steps.")
    unit = panel.unit if panel.y_title is None else panel.y_title
    return go.Waterfall(
        x=[step.label for step in panel.steps],
        y=[step.value for step in panel.steps],
        measure=[step.measure for step in panel.steps],
        increasing=dict(marker_color=token_color("up")),
        decreasing=dict(marker_color=token_color("down")),
        totals=dict(marker_color=token_color("categorical:2")),
        text=[step.text for step in panel.steps],
        hovertemplate=f"%{{x}}: %{{y:,.2f}} {unit}<extra></extra>",
    )


def _add_candles(fig: go.Figure, panel: PanelData, split: bool) -> list[SeriesData]:
    """Add the candlestick trace and return the remaining non-OHLC series.

    :param fig: target figure
    :param panel: candle panel
    :param split: True when the figure uses subplots
    :return: remaining series in order
    """
    ohlc = {item.kind: item for item in panel.series if item.kind in OHLC_KINDS}
    missing = [kind for kind in OHLC_KINDS if kind not in ohlc]
    if missing:
        raise ValueError(f"Candle panel is missing series: {', '.join(missing)}.")
    trace = go.Candlestick(
        x=_decode_x(ohlc["open"].x, panel.x_type),
        open=_numbers(ohlc["open"].y),
        high=_numbers(ohlc["high"].y),
        low=_numbers(ohlc["low"].y),
        close=_numbers(ohlc["close"].y),
        name=ohlc["open"].name,
        increasing=dict(line_color=UP, fillcolor=DARK["surface"]),
        decreasing=dict(line_color=DOWN, fillcolor=DOWN),
    )
    if split:
        fig.add_trace(trace, row=1, col=1)
    else:
        fig.add_trace(trace)
    return [item for item in panel.series if item.kind not in OHLC_KINDS]


def _chart(panel: PanelData):
    """Draw a chart panel and rebuild its details table.

    :param panel: chart panel
    :return: figure and details frame
    """
    if panel.kind not in CHART_KINDS:
        raise ValueError(f"Unknown panel kind: {panel.kind!r}")
    panes = 1 + max((item.pane for item in panel.series), default=0)
    secondary = any(item.axis == "y2" for item in panel.series)
    split = panes > 1 or secondary
    subplot_args = (
        dict(row_heights=[0.75, 0.25], vertical_spacing=0.08)
        if panel.kind == "candle" and panes == 2 and not secondary
        else {}
    )
    fig = (
        make_subplots(
            rows=panes,
            cols=1,
            shared_xaxes=True,
            specs=[[{"secondary_y": secondary}]] * panes,
            **subplot_args,
        )
        if split
        else go.Figure()
    )
    main = dict(row=1, col=1) if split else {}
    y_axis = panel.unit if panel.y_title is None else panel.y_title
    decoded = []
    if panel.kind == "heatmap":
        fig.add_trace(_heatmap_trace(panel))
    elif panel.kind == "waterfall":
        fig.add_trace(_waterfall_trace(panel))
    else:
        remaining = _add_candles(fig, panel, split) if panel.kind == "candle" else panel.series
        for i, item in enumerate(remaining):
            x, y = _decode_x(item.x, panel.x_type), _numbers(item.y)
            decoded.append((item.name, x, y))
            color = token_color(item.color or f"categorical:{i}")
            trace = _trace(
                item.kind or panel.kind,
                item.name,
                x,
                y,
                panel.unit,
                color,
                text=item.text,
                x_title=panel.x_title,
                y_title=y_axis,
                explicit_kind=item.kind is not None,
            )
            if split:
                fig.add_trace(trace, row=item.pane + 1, col=1, secondary_y=item.axis == "y2")
            else:
                fig.add_trace(trace)
    markers = {}
    individual_markers = []
    for overlay in panel.overlays:
        if overlay.kind == "hline":
            label = {"annotation_text": overlay.label} if overlay.label else {}
            fig.add_hline(y=overlay.value, line_dash="dot", **label, **main)
        elif overlay.kind == "zone":
            label = (
                {
                    "annotation_text": overlay.label,
                    "annotation_position": "right",
                    "annotation_font": dict(size=10, color=DARK["ink_secondary"]),
                }
                if overlay.label
                else {}
            )
            fig.add_hrect(
                y0=overlay.low,
                y1=overlay.high,
                fillcolor=token_color(overlay.color or "neutral"),
                opacity=0.10,
                line_width=0,
                layer="below",
                **label,
                **main,
            )
        elif overlay.kind == "band":
            fig.add_trace(_band(panel, overlay, fig))
        elif overlay.kind == "marker":
            if overlay.text is not None and not overlay.label:
                individual_markers.append(overlay)
            else:
                markers.setdefault((overlay.label, overlay.color), []).append(overlay)
        else:
            raise ValueError(f"Unknown overlay kind: {overlay.kind!r}")
    for (label, color), points in markers.items():
        fig.add_trace(
            go.Scatter(
                x=_decode_x([point.x for point in points], panel.x_type),
                y=[point.y for point in points],
                mode="markers",
                name=label,
                marker=dict(
                    symbol=MARKER_SYMBOLS.get(color, "diamond"),
                    color=token_color(color or "neutral"),
                    size=11,
                ),
                hovertemplate=f"{label}<br>%{{x}}<br>%{{y:,.2f}} {panel.unit}<extra></extra>",
            ),
            **main,
        )
    for point in individual_markers:
        fig.add_trace(
            go.Scatter(
                x=_decode_x([point.x], panel.x_type),
                y=[point.y],
                mode="markers",
                showlegend=False,
                marker=dict(
                    symbol=MARKER_SYMBOLS.get(point.color, "diamond"),
                    color=token_color(point.color or "neutral"),
                    size=12,
                ),
                text=[point.text],
                hovertemplate="%{x}<br>%{text}<extra></extra>",
            ),
            **main,
        )
    _layout(
        fig,
        panel.kind,
        panel.unit,
        x_title=panel.x_title,
        y_title=panel.y_title,
        y2_title=panel.y2_title,
        height=panel.height,
        split=split,
    )
    if panel.columns or not decoded:
        return fig, _table_frame(panel)
    data = pd.concat([pd.Series(y, index=x, name=name) for name, x, y in decoded], axis=1)
    data.index.name = panel.x_name
    return fig, data


def _band(panel: PanelData, band: Band, fig: go.Figure) -> go.Scatter:
    """Fill the area bounded by two series on their shared axes.

    :param panel: chart panel
    :param band: names of the lower and upper series
    :param fig: figure with the panel's series in order
    :return: filled outline with a break at each gap
    """
    names = [item.name for item in panel.series]
    if band.lower not in names or band.upper not in names:
        raise ValueError(f"Band series missing: {band.lower!r}, {band.upper!r}")
    position = names.index(band.upper)
    upper = fig.data[position]
    lower = fig.data[names.index(band.lower)]
    if (upper.xaxis, upper.yaxis) != (lower.xaxis, lower.yaxis):
        raise ValueError("Band series must share an axis and pane.")
    bounds = pd.DataFrame({
        "upper": pd.Series(upper.y, index=upper.x),
        "lower": pd.Series(lower.y, index=lower.x),
    })
    # Each missing boundary point ends one polygon and starts a new one.
    segment = bounds.isna().any(axis=1).cumsum()
    x, y = [], []
    for _, run in bounds.dropna().groupby(segment, sort=False):
        if x:
            x.append(None)
            y.append(None)
        x.extend([*run.index, *run.index[::-1]])
        y.extend([*run.upper, *run.lower[::-1]])
    return go.Scatter(
        x=x, y=y, xaxis=upper.xaxis, yaxis=upper.yaxis,
        fill="toself",
        fillcolor=token_color(panel.series[position].color or f"categorical:{position}"),
        opacity=0.15,
        line_width=0,
        hoverinfo="skip",
        showlegend=False,
    )


def _text(value) -> str | None:
    """Return a name as text, keeping a missing name missing.

    :param value: index or column name
    :return: text or None
    """
    return None if value is None else str(value)


def _iso(value) -> str:
    """Write a date as ISO text, without time when it is midnight and naive.

    :param value: date-like value
    :return: ISO text
    """
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None and stamp == stamp.normalize():
        return stamp.date().isoformat()
    return stamp.isoformat()


def _encode(value):
    """Convert one value to JSON: ISO dates, plain numbers, exact values as text, gaps as None.

    :param value: cell, label or point value
    :return: JSON-compatible value
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else None
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return None
    if isinstance(value, (datetime, date, np.datetime64)):
        return _iso(value)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _encode_number(value):
    """Encode one chart value; text or other provider data never reaches a series.

    :param value: cell of a chart column
    :return: JSON number, exact text for a ``Decimal``, or None for a gap
    :raises ValueError: for a value that is not a number
    """
    encoded = _encode(value)
    if encoded is None or isinstance(value, Decimal) or isinstance(encoded, (int, float)):
        return encoded
    raise ValueError(f"Expected a numeric chart value, got {type(value).__name__}.")


def _encode_values(values: pd.Series | pd.Index) -> list:
    """Convert a column or index to JSON values.

    :param values: pandas values
    :return: list of JSON-compatible values
    """
    return [_encode(value) for value in values.tolist()]


def _encode_index(index: pd.Index) -> tuple[str, list]:
    """Classify and convert x values or row labels.

    :param index: pandas index
    :return: x type and JSON values
    """
    if isinstance(index, pd.DatetimeIndex) or index.inferred_type in ("date", "datetime"):
        kind = "date"
    elif pd.api.types.is_numeric_dtype(index):
        kind = "number"
    else:
        kind = "category"
    return kind, _encode_values(index)


def _column_type(values: pd.Series) -> str:
    """Classify a table column for exact decoding.

    :param values: column
    :return: ``date``, ``number``, ``decimal`` or ``text``
    """
    if pd.api.types.is_datetime64_any_dtype(values):
        return "date"
    if pd.api.types.is_numeric_dtype(values):
        return "number"
    if pd.api.types.infer_dtype(values, skipna=True) in ("date", "datetime"):
        return "date"
    present = values.dropna()
    if len(present) and all(isinstance(value, Decimal) for value in present):
        return "decimal"
    return "text"


def _encode_table(frame: pd.DataFrame) -> dict:
    """Convert a frame into the table fields of a panel.

    :param frame: table
    :return: ``x_type``, ``x_name``, ``labels``, ``columns``, ``column_types`` and ``rows``
    """
    x_type, labels = _encode_index(frame.index)
    values = [frame.iloc[:, i] for i in range(frame.shape[1])]
    cells = [_encode_values(column) for column in values]
    return {
        "x_type": x_type,
        "x_name": _text(frame.index.name),
        "labels": labels,
        "columns": [str(column) for column in frame.columns],
        "column_types": [_column_type(column) for column in values],
        "rows": [list(row) for row in zip(*cells)],
    }


def _numbers(values: list) -> np.ndarray:
    """Read stored numbers; gaps become NaN, whole numbers stay integers.

    :param values: JSON numbers or None
    :return: numeric array
    """
    # Exact amounts are stored as decimal text. An integer alongside a gap
    # also needs an object array to avoid rounding through float64.
    dtype = object if None in values and any(isinstance(v, int) for v in values) else None
    numbers = [Decimal(v) if isinstance(v, str) else v for v in values]
    return np.array([np.nan if v is None else v for v in numbers], dtype=dtype)


def _date_index(values: list) -> pd.Index:
    """Decode ISO dates while preserving local times on both sides of a DST change.

    :param values: ISO dates or timestamps, optionally with UTC offsets
    :return: datetime index, or an object index for mixed offsets
    """
    return pd.Index([pd.Timestamp(value) for value in values]) if values else pd.DatetimeIndex([])


def _decode_x(values: list, x_type: str) -> pd.Index:
    """Read stored x values or row labels.

    :param values: JSON values
    :param x_type: ``date``, ``category`` or ``number``
    :return: pandas index
    """
    if x_type == "date":
        return _date_index(values)
    if x_type == "number":
        return pd.Index(_numbers(values))
    if x_type == "category":
        return pd.Index(values)
    raise ValueError(f"Unknown x type: {x_type!r}")


def _decode_column(values: list, kind: str) -> pd.Series:
    """Read one stored table column.

    :param values: JSON values
    :param kind: column type
    :return: column with its original kind of values
    """
    if kind == "number":
        return pd.Series(_numbers(values))
    if kind == "date":
        return pd.Series(_date_index(values))
    if kind == "decimal":
        return pd.Series([None if value is None else Decimal(value) for value in values], dtype=object)
    if kind == "text":
        return pd.Series(values)
    raise ValueError(f"Unknown column type: {kind!r}")


def _table_frame(panel: PanelData) -> pd.DataFrame:
    """Rebuild the table of a panel.

    :param panel: panel with table fields
    :return: frame with row labels and typed columns
    """
    columns = [
        _decode_column([row[i] for row in panel.rows], kind)
        for i, kind in enumerate(panel.column_types)
    ]
    frame = pd.DataFrame(dict(enumerate(columns)))
    frame.columns = panel.columns
    frame.index = _decode_x(panel.labels, panel.label_type or panel.x_type)
    frame.index.name = panel.x_name
    return frame
