"""Figure fingerprints of analysis themes, frozen before a theme moves to ``ThemeData``.

``tests/theme_figures.json`` holds, per demo company, theme and window, what
``build(...)`` drew before the conversion: trace types, names, x values, y
values, horizontal lines, axis titles, table cells and the theme note. The
old figures did not depend on currency or return basis; the writer checks that.

Before converting another theme, add it to ``CONVERTED`` and run
``uv run --locked python tests/theme_figures.py`` on the unchanged code.
"""

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from portfolio_dashboard.exploration.charts import AnalysisUnavailable, build
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES

PATH = Path(__file__).with_name("theme_figures.json")
TECHNIK_SEC = tuple(range(30, 40))
CONVERTED = (
    1, 2, 3, 4, 6, 9, 10, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29,
    *TECHNIK_SEC,
)
SYMBOLS = ("MSFT", "SAP.DE", "9988.HK")
VARIANTS = tuple((currency, total) for currency in ("EUR", "USD") for total in (True, False))
VARIANT_THEMES = (6, 33)
WINDOWS = {**dict.fromkeys((1, 2), (6, 12, 36, 60)), **dict.fromkeys(range(30, 38), (6, 12))}


def company_bundle(symbol):
    """Return the demo bundle with the given default company selected.

    :param symbol: Yahoo symbol of a default company
    :return: synthetic analysis bundle
    """
    if symbol == "MSFT":
        return demo_bundle()
    company = next(c for c in DEFAULT_COMPANIES if c.symbol == symbol)
    return demo_bundle(company)


def cases():
    """List every frozen combination of company, theme and window.

    :return: tuples of symbol, theme number and months
    """
    return [
        (symbol, number, months)
        for symbol in SYMBOLS
        for number in CONVERTED
        for months in WINDOWS.get(number, (12,))
    ]


def key(symbol, number, months):
    """Name one combination in the fixture file.

    :param symbol: company symbol
    :param number: theme number
    :param months: window in months
    :return: fixture key
    """
    return f"{symbol}|{number}|{months}"


def _x(values):
    """Summarise x values exactly: dates as ISO text, labels as text.

    :param values: trace x array
    :return: count, first, last and a hash of all values
    """
    items = list(values)
    if items and isinstance(items[0], (np.datetime64, pd.Timestamp)):
        items = [pd.Timestamp(item).isoformat() for item in items]
    items = [str(item) for item in items]
    digest = hashlib.sha256("|".join(items).encode()).hexdigest()[:16]
    return {"n": len(items), "first": items[:1], "last": items[-1:], "sha": digest}


def _variant_key(currency, total):
    """Name one currency/return-basis variant of a variant-dependent theme.

    :param currency: comparison currency
    :param total: True for total return, False for price return
    :return: variant key
    """
    return f"{currency}|{'total' if total else 'price'}"


def _y(values):
    """Keep every y value in order, including gaps.

    :param values: trace y array
    :return: JSON numbers at higher precision than the comparison tolerance, or None
    """
    return [None if np.isnan(v) else float(f"{v:.12g}") for v in values]


def _matrix(values):
    """Keep a 2D numeric or text matrix in row-major order.

    :param values: 2D array-like
    :return: nested list of JSON values
    """
    return [
        [
            None
            if (v is None or (isinstance(v, (float, np.floating)) and np.isnan(v)))
            else float(f"{v:.12g}")
            if isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool)
            else str(v)
            for v in row
        ]
        for row in values
    ]


def _trace_summary(trace, detailed=False):
    """Summarise one Plotly trace according to its type.

    :param trace: Plotly trace object
    :param detailed: include drawing hints for Technik and SEC references
    :return: JSON-ready dict
    """
    if trace.type == "candlestick":
        return {
            "type": trace.type,
            "name": trace.name,
            "xaxis": trace.xaxis,
            "yaxis": trace.yaxis,
            "x": _x(trace.x),
            "open": _y(trace.open),
            "high": _y(trace.high),
            "low": _y(trace.low),
            "close": _y(trace.close),
        }
    if trace.type == "heatmap":
        return {
            "type": trace.type,
            "name": trace.name,
            "x": [float(f"{v:.12g}") if isinstance(v, (int, float, np.integer, np.floating)) else str(v) for v in trace.x],
            "y": [float(f"{v:.12g}") if isinstance(v, (int, float, np.integer, np.floating)) else str(v) for v in trace.y],
            "z": _matrix(trace.z),
            "text": _matrix(trace.text),
            "zmin": float(f"{trace.zmin:.12g}"),
            "zmax": float(f"{trace.zmax:.12g}"),
            "zmid": float(f"{trace.zmid:.12g}"),
            "colorscale": [list(stop) for stop in trace.colorscale],
        }
    if trace.type == "waterfall":
        return {
            "type": trace.type,
            "name": trace.name,
            "x": _x(trace.x),
            "y": _y(trace.y),
            "measure": list(trace.measure),
            "text": [str(item) for item in trace.text],
        }
    summary = {
        "type": trace.type,
        "name": trace.name,
        "mode": getattr(trace, "mode", None),
        "x": _x(trace.x),
        "y": _y(trace.y),
    }
    if getattr(trace, "xaxis", None) is not None:
        summary["xaxis"] = trace.xaxis
    if getattr(trace, "yaxis", None) is not None:
        summary["yaxis"] = trace.yaxis
    if getattr(trace, "text", None) is not None:
        summary["text"] = [str(item) for item in trace.text]
    if detailed:
        summary["hover"] = trace.hovertemplate
        summary["line"] = trace.line.to_plotly_json() if trace.type == "scatter" else None
        summary["marker"] = (
            trace.marker.to_plotly_json() if trace.type == "bar" or trace.mode == "markers" else None
        )
        if trace.type == "bar" and trace.orientation == "h":
            summary.update(
                orientation=trace.orientation, volume=_y(trace.x), width=_y(trace.width),
                bounds=_matrix(trace.customdata),
            )
            del summary["x"]
    return summary


def _cell(value):
    """Return a table cell as a float when numeric, else as text.

    :param value: cell value
    :return: float, None for a gap, or text
    """
    if isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool):
        return None if math.isnan(float(value)) else float(value)
    if value is None or value is pd.NaT:
        return None
    return str(value)


def fingerprint(analysis, detailed=False):
    """Summarise everything a theme shows: figures, tables and texts.

    :param analysis: ``Analysis`` returned by ``build``
    :param detailed: include drawing hints and source for Technik and SEC references
    :return: JSON-ready summary
    """
    panels = []
    for panel in analysis.panels:
        data = panel.data
        entry = {
            "title": panel.title,
            "unit": panel.unit,
            "columns": [str(column) for column in data.columns],
            "index_name": data.index.name,
            "index": _x(data.index),
        }
        if panel.figure is None:
            entry["cells"] = [[_cell(v) for v in row] for row in data.itertuples(index=False)]
        else:
            fig = panel.figure
            entry["yaxis"] = fig.layout.yaxis.title.text
            if fig.layout.xaxis.title.text is not None:
                entry["xaxis"] = fig.layout.xaxis.title.text
            if "yaxis2" in fig.layout and fig.layout.yaxis2.title.text is not None:
                entry["yaxis2"] = fig.layout.yaxis2.title.text
            entry["traces"] = [_trace_summary(trace, detailed) for trace in fig.data]
            entry["hlines"] = [
                shape.y0 for shape in fig.layout.shapes if shape.type == "line" and shape.y0 == shape.y1
            ]
            entry["annotations"] = [note.text for note in fig.layout.annotations]
            if detailed:
                entry.update(
                    shapes=[shape.to_plotly_json() for shape in fig.layout.shapes],
                    annotations=[note.to_plotly_json() for note in fig.layout.annotations],
                    height=fig.layout.height,
                    hovermode=fig.layout.hovermode,
                    y_range=list(fig.layout.yaxis.range) if fig.layout.yaxis.range else None,
                )
        panels.append(entry)
    result = {"note": analysis.note, "takeaway": analysis.takeaway, "panels": panels}
    if detailed:
        result["source"] = analysis.source
    return result


def outcome(make, detailed=False):
    """Fingerprint a theme or record its unavailable reason.

    :param make: callable returning an ``Analysis``
    :param detailed: include drawing hints and source for Technik and SEC references
    :return: fingerprint or ``{"unavailable": reason}``
    """
    try:
        return fingerprint(make(), detailed)
    except AnalysisUnavailable as exc:
        return {"unavailable": str(exc)}


def same(expected, actual, path="$"):
    """Compare two fingerprints, numbers with a relative tolerance.

    The frozen figures come from ARM (hal); x86 CI runners differ in the last
    bits, seen up to ~1e-8 relative, hence ``rel_tol=1e-7``.

    :param expected: frozen fingerprint
    :param actual: new fingerprint
    :param path: location for the failure message
    :return: None; raises AssertionError on the first difference
    """
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        assert math.isclose(expected, actual, rel_tol=1e-7, abs_tol=1e-9), f"{path}: {expected} != {actual}"
    elif isinstance(expected, dict) and isinstance(actual, dict):
        assert expected.keys() == actual.keys(), f"{path}: {sorted(expected)} != {sorted(actual)}"
        for name in expected:
            same(expected[name], actual[name], f"{path}.{name}")
    elif isinstance(expected, list) and isinstance(actual, list):
        assert len(expected) == len(actual), f"{path}: {len(expected)} != {len(actual)} items"
        for index, (left, right) in enumerate(zip(expected, actual)):
            same(left, right, f"{path}[{index}]")
    else:
        assert expected == actual, f"{path}: {expected!r} != {actual!r}"


def write():
    """Freeze the current ``build`` output for cases without a pre-conversion reference.

    :return: None
    """
    frozen = json.loads(PATH.read_text()) if PATH.exists() else {}
    for symbol, number, months in cases():
        name = key(symbol, number, months)
        if name in frozen:
            continue
        bundle = company_bundle(symbol)
        results = {
            _variant_key(currency, total): outcome(
                lambda c=currency, t=total: build(number, bundle, c, t, months),
                detailed=number in TECHNIK_SEC,
            )
            for currency, total in VARIANTS
        }
        if number in VARIANT_THEMES:
            frozen[name] = {"variants": results}
        else:
            first, *others = results.values()
            for other in others:
                same(first, other)
            frozen[name] = first
    lines = [
        f"{json.dumps(name)}: {json.dumps(frozen[name], ensure_ascii=False, sort_keys=True)}"
        for name in sorted(frozen)
    ]
    PATH.write_text("{\n" + ",\n".join(lines) + "\n}\n")


if __name__ == "__main__":
    write()
