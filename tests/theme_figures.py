"""Figure fingerprints of analysis themes, frozen before a theme moves to ``ThemeData``.

``tests/theme_figures.json`` holds, per demo company, theme and window, what
``build(...)`` drew before the conversion: trace types, names, x values, y
summaries, horizontal lines, axis titles, table cells and the theme note. The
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
CONVERTED = (1, 3, 9, 10, 12, 14, 15, 16, 17, 18, 20, 21, 22, 24, 25, 26, 28)
SYMBOLS = ("MSFT", "SAP.DE", "9988.HK")
VARIANTS = tuple((currency, total) for currency in ("EUR", "USD") for total in (True, False))
WINDOWS = {1: (6, 12, 36, 60)}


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


def _y(values):
    """Summarise y values by position so a shift, scale or gap shows up.

    :param values: trace y array
    :return: count, gap mask hash, sum, minimum, maximum and position-weighted sum
    """
    y = np.asarray(values, dtype=float)
    gaps = "".join("1" if math.isnan(v) else "0" for v in y)
    finite = np.nan_to_num(y)
    return {
        "n": len(y),
        "gaps": hashlib.sha256(gaps.encode()).hexdigest()[:16],
        "sum": float(finite.sum()),
        "min": float(np.nanmin(y)) if (~np.isnan(y)).any() else None,
        "max": float(np.nanmax(y)) if (~np.isnan(y)).any() else None,
        "weighted": float((finite * np.arange(1, len(y) + 1)).sum()),
    }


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


def fingerprint(analysis):
    """Summarise everything a theme shows: figures, tables and texts.

    :param analysis: ``Analysis`` returned by ``build``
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
            entry["traces"] = [
                {
                    "type": trace.type,
                    "name": trace.name,
                    "mode": getattr(trace, "mode", None),
                    "x": _x(trace.x),
                    "y": _y(trace.y),
                }
                for trace in fig.data
            ]
            entry["hlines"] = [
                shape.y0 for shape in fig.layout.shapes if shape.type == "line" and shape.y0 == shape.y1
            ]
            entry["annotations"] = [note.text for note in fig.layout.annotations]
        panels.append(entry)
    return {"note": analysis.note, "takeaway": analysis.takeaway, "panels": panels}


def outcome(make):
    """Fingerprint a theme or record its unavailable reason.

    :param make: callable returning an ``Analysis``
    :return: fingerprint or ``{"unavailable": reason}``
    """
    try:
        return fingerprint(make())
    except AnalysisUnavailable as exc:
        return {"unavailable": str(exc)}


def same(expected, actual, path="$"):
    """Compare two fingerprints, numbers with a relative tolerance.

    :param expected: frozen fingerprint
    :param actual: new fingerprint
    :param path: location for the failure message
    :return: None; raises AssertionError on the first difference
    """
    if isinstance(expected, float) and isinstance(actual, (int, float)):
        assert math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-9), f"{path}: {expected} != {actual}"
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
    """Freeze the current ``build`` output of every case into the fixture file.

    :return: None
    """
    frozen = {}
    for symbol, number, months in cases():
        bundle = company_bundle(symbol)
        results = [
            outcome(lambda c=currency, t=total: build(number, bundle, c, t, months))
            for currency, total in VARIANTS
        ]
        for other in results[1:]:
            same(results[0], other)
        frozen[key(symbol, number, months)] = results[0]
    lines = [
        f"{json.dumps(name)}: {json.dumps(frozen[name], ensure_ascii=False, sort_keys=True)}"
        for name in sorted(frozen)
    ]
    PATH.write_text("{\n" + ",\n".join(lines) + "\n}\n")


if __name__ == "__main__":
    write()
