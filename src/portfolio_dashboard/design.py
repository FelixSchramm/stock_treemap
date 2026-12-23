"""Shared CI 1.3 tokens, copied from Financial Pipeline (see EXPLORATION.md)."""

import json
from pathlib import Path

import plotly.graph_objects as go

CI = json.loads(Path(__file__).with_name("ci.json").read_text())
DARK = CI["color"]["neutral"]["dark"]
COLORS = [slot["hex"] for slot in CI["color"]["categorical"]["dark"]]
VALUE_COLORS = CI["color"]["diverging"]["returns_dark"]
UP = CI["color"]["finance"]["dark"]["up"]
DOWN = CI["color"]["finance"]["dark"]["down"]
FONT = CI["typography"]["font_family"]["stack_css"].replace("'", "")
# Colour names stored in theme data; only this module knows their hex values.
COLOR_TOKENS = {
    "up": UP, "down": DOWN, "neutral": DARK["ink"],
    "secondary": DARK["ink_secondary"], "axis": DARK["axis"],
}
COLOR_SCALES = {"diverging_returns": VALUE_COLORS}


def token_color(token: str) -> str:
    """Resolve a CI colour name of the theme data to its dark-mode hex value.

    :param token: ``categorical:<i>`` (palette slot, wraps around), ``up``, ``down``,
        ``neutral`` or ``axis``
    :return: hex colour
    :raises ValueError: for any other name, including raw hex values
    """
    prefix, _, slot = token.partition(":")
    if prefix == "categorical" and slot.isdigit():
        return COLORS[int(slot) % len(COLORS)]
    if token in COLOR_TOKENS:
        return COLOR_TOKENS[token]
    raise ValueError(f"Unknown colour token: {token!r}")


def color_scale(token: str) -> list[str]:
    """Resolve a CI colour-scale name of the theme data to its dark-mode stops.

    :param token: colour-scale token name (``diverging_returns``)
    :return: hex colour stops
    :raises ValueError: for any other name
    """
    if token in COLOR_SCALES:
        return COLOR_SCALES[token]
    raise ValueError(f"Unknown colour scale token: {token!r}")


def style_figure(fig: go.Figure) -> go.Figure:
    """Apply the same typography, surface and axes to all dashboard figures."""
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor=DARK["surface"],
        plot_bgcolor=DARK["surface"],
        colorway=COLORS,
        font=dict(family=FONT, color=DARK["ink"], size=13),
        hoverlabel=dict(bgcolor=DARK["page"], font=dict(family=FONT, size=13)),
        separators=",.",
        legend=dict(orientation="h", y=1.12, x=0),
        margin=dict(l=16, r=24, t=55, b=35),
    )
    fig.update_xaxes(showgrid=False, linecolor=DARK["axis"], zeroline=False)
    fig.update_yaxes(gridcolor=DARK["gridline"], zerolinecolor=DARK["axis"])
    return fig


def dashboard_css() -> str:
    """Use narrow selectors so controls retain Streamlit focus and accessibility."""
    return f"""<style>
    .stApp {{background: {DARK["page"]}; color: {DARK["ink"]};}}
    h1, h2, h3, [data-testid="stMetricValue"] {{font-family: {FONT};}}
    .stMainBlockContainer {{padding-top: 2rem; padding-bottom: 2rem;}}
    h1 {{font-size: 28px; border-bottom: 2px solid {DARK["forest_on_dark"]}; padding-bottom: 1rem;}}
    [data-testid="stMetric"] {{background: {DARK["surface"]}; border: 1px solid {DARK["border"]};
      border-radius: 12px; padding: 16px; font-variant-numeric: tabular-nums;}}
    [data-testid="stCaptionContainer"] {{color: {DARK["ink_secondary"]};}}
    </style>"""
