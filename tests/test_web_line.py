"""Tests for the line chart of the web app's SVG kit (``static/kit/line.js``, #227)."""

import json
from datetime import date, timedelta

import pytest
from test_web_treemap import _run

from portfolio_dashboard.web.tokens import CI

WIDTH, HEIGHT = 360, 240

# ``draw`` renders one chart; the other helpers read the drawn elements.
HARNESS = """
const { render, niceTicks, dateTicks, color } = await load("kit/line.js");
const all = (node, tag) => (node.children ?? []).flatMap(
  (child) => [...(child.tag === tag ? [child] : []), ...all(child, tag)],
);
const text = (node) => node.data ?? node.children.map(text).join("");
const classed = (node, tag, name) => all(node, tag).filter((one) => one.attributes.class === name);
const points = (line) => line.attributes.points.split(" ").map((pair) => pair.split(",").map(Number));
const draw = (chart) => {
  const [readout, drawing] = render({ label: "Test", ...chart }, width, height);
  return { readout, drawing };
};
// Position of the y label with this text.
const labelY = (drawing, label) => Number(all(drawing, "text").find((one) => text(one) === label).attributes.y);
"""


def _days(count: int, start: date = date(2026, 1, 1)) -> list[str]:
    """Return consecutive ISO dates."""
    return [(start + timedelta(days=i)).isoformat() for i in range(count)]


def _line(body: str, chart: dict | None = None) -> object:
    """Run ``body`` with the harness and ``chart`` as a constant of that name."""
    return _run(
        f"const [width, height] = {json.dumps([WIDTH, HEIGHT])};\n"
        f"const chart = {json.dumps(chart)};\n{HARNESS}{body}"
    )


def _series(name: str, y: list, **hints) -> dict:
    """Build one series over consecutive days."""
    return {"name": name, "x": _days(len(y)), "y": y, **hints}


def test_250_points_become_one_polyline_from_the_left_to_the_right_plot_edge():
    """AC1: first and last x of the polyline are the plot edges, the x in between ascend."""
    result = _line(
        """
        const { drawing } = draw(chart);
        const lines = classed(drawing, "polyline", "series");
        const [axis] = classed(drawing, "line", "axis");
        console.log(JSON.stringify({
          count: lines.length, points: points(lines[0]),
          edges: [Number(axis.attributes.x1), Number(axis.attributes.x2)],
          grid: classed(drawing, "line", "grid").map((one) => [Number(one.attributes.x1), Number(one.attributes.x2)]),
        }));
        """,
        {"series": [_series("Index", [100 + i % 7 for i in range(250)])]},
    )

    left, right = result["edges"]
    xs = [x for x, _ in result["points"]]
    assert result["count"] == 1 and len(xs) == 250
    assert (xs[0], xs[-1]) == (pytest.approx(left), pytest.approx(right))
    assert 0 < left < right <= WIDTH
    assert xs == sorted(xs) and len(set(xs)) == 250
    assert result["grid"] and all(edges == [left, right] for edges in result["grid"])
    assert all(0 <= y <= HEIGHT for _, y in result["points"])


def test_time_axis_places_points_by_date_not_by_position():
    """A gap of days in the data is a gap of width on the axis."""
    chart = {"series": [{"name": "a", "x": ["2026-01-01", "2026-01-02", "2026-01-11"], "y": [1, 2, 3]}]}

    result = _line('console.log(JSON.stringify(points(all(draw(chart).drawing, "polyline")[0])));', chart)

    first, second, last = (x for x, _ in result)
    assert (second - first) / (last - first) == pytest.approx(0.1)


def test_marker_stored_with_a_time_stays_on_its_day_in_every_time_zone(monkeypatch):
    """Stored themes carry markers such as ``2022-04-08T00:00:00``, which a browser reads as local time."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    days = _days(3)
    result = _line(
        """
        const { readout, drawing } = draw(chart);
        drawing.listeners.keydown({ key: "ArrowLeft", preventDefault: () => {} });
        const [marker] = classed(drawing, "path", "marker");
        const [, middle] = points(all(drawing, "polyline")[0]);
        console.log(JSON.stringify([text(readout), Number(marker.attributes.d.split(" ")[1]), middle[0]]));
        """,
        {
            "series": [_series("a", [1, 2, 3])],
            "overlays": [{"kind": "marker", "x": f"{days[1]}T00:00:00", "y": 2, "text": "Signal"}],
        },
    )

    readout, marker_x, point_x = result
    assert readout == "02.01.2026 · a 2,00 · Signal"
    assert marker_x == pytest.approx(point_x)


def test_zone_is_one_rectangle_between_its_low_and_high():
    """AC2: the rectangle spans the plot width from ``high`` down to ``low``."""
    result = _line(
        """
        const { drawing } = draw(chart);
        const rects = all(drawing, "rect");
        const [axis] = classed(drawing, "line", "axis");
        console.log(JSON.stringify({
          rects: rects.map((one) => one.attributes), axis: axis.attributes,
          high: labelY(drawing, "80"), low: labelY(drawing, "20"), texts: all(drawing, "text").map(text),
        }));
        """,
        {
            "series": [_series("a", [0, 100])],
            "overlays": [{"kind": "zone", "low": 20, "high": 80, "label": "Neutral", "color": "up"}],
        },
    )

    (rect,) = result["rects"]
    assert rect["y"] == str(result["high"])
    assert float(rect["y"]) + float(rect["height"]) == pytest.approx(result["low"])
    assert float(rect["x"]) == float(result["axis"]["x1"])
    assert float(rect["x"]) + float(rect["width"]) == pytest.approx(float(result["axis"]["x2"]))
    assert rect["style"] == "fill: var(--finance-up); fill-opacity: 0.1"
    assert "Neutral" in result["texts"]


def test_band_fills_between_the_two_named_series_and_breaks_at_a_gap():
    """AC2: each area runs along the upper series and back along the lower one."""
    chart = {
        "series": [
            _series("Kurs", [5, 5, 5, 5, 5]),
            _series("Unten", [1, 2, 3, 2, 1], color="categorical:1"),
            _series("Oben", [7, 8, None, 8, 7], color="categorical:2"),
        ],
        "overlays": [{"kind": "band", "lower": "Unten", "upper": "Oben", "fill": True}],
    }

    result = _line(
        """
        const { drawing } = draw(chart);
        const lines = all(drawing, "polyline").map((one) => [one.attributes.style, points(one)]);
        const areas = all(drawing, "polygon");
        console.log(JSON.stringify({
          lines, areas: areas.map(points), styles: areas.map((one) => one.attributes.style),
          off: all(draw({ ...chart, overlays: [{ ...chart.overlays[0], fill: false }] }).drawing, "polygon").length,
        }));
        """,
        chart,
    )

    lower = next(line for style, line in result["lines"] if style == "stroke: var(--categorical-2)")
    upper = [line for style, line in result["lines"] if style == "stroke: var(--categorical-3)"]
    left, right = result["areas"]
    assert left == upper[0] + lower[:2][::-1]
    assert right == upper[1] + lower[3:][::-1]
    assert set(result["styles"]) == {"fill: var(--categorical-3); fill-opacity: 0.15"}
    assert result["off"] == 0


@pytest.mark.parametrize(
    "overlay",
    [
        {"kind": "band", "lower": "a", "upper": "fehlt"},
        {"kind": "band", "lower": "a", "upper": "b"},
        {"kind": "sonstiges"},
    ],
)
def test_band_without_two_series_on_one_axis_and_unknown_overlays_fail(overlay):
    """A band over a missing series or across axes is a broken theme, not a silent gap."""
    chart = {"series": [_series("a", [1, 2]), _series("b", [3, 4], axis="y2")], "overlays": [overlay]}

    message = _line(
        "try { draw(chart); console.log(null); } catch (error) { console.log(JSON.stringify(error.message)); }",
        chart,
    )

    assert message and ("Band needs two series" in message or "Unknown overlay" in message)


def test_hline_and_markers_sit_at_their_values():
    """A dashed rule across the plot; gains and losses as triangles, other markers as diamonds."""
    days = _days(3)
    result = _line(
        """
        const { drawing } = draw(chart);
        const [rule] = classed(drawing, "line", "hline");
        console.log(JSON.stringify({
          rule: rule.attributes, at: labelY(drawing, "60"), texts: all(drawing, "text").map(text),
          markers: classed(drawing, "path", "marker").map((one) => [one.attributes.d, text(one)]),
        }));
        """,
        {
            "series": [_series("a", [0, 60, 100])],
            "overlays": [
                {"kind": "hline", "value": 60, "label": "Marke"},
                {"kind": "marker", "x": days[0], "y": 60, "color": "up", "label": "Kauf"},
                {"kind": "marker", "x": days[1], "y": 60, "color": "down", "text": "Signal"},
                {"kind": "marker", "x": days[2], "y": 60},
            ],
        },
    )

    assert float(result["rule"]["y1"]) == float(result["rule"]["y2"]) == result["at"]
    assert result["rule"]["stroke-dasharray"] == "2 4"
    assert "Marke" in result["texts"]
    (up, up_title), (down, down_title), (diamond, _) = result["markers"]
    assert (up_title, down_title) == ("Kauf", "Signal")
    # A triangle has three corners, its tip above (gain) or below (loss) the value.
    assert (up.count("L"), down.count("L"), diamond.count("L")) == (2, 2, 3)
    assert float(up.split()[2]) < result["at"] < float(down.split()[2])


def test_overlay_values_widen_the_axis():
    """A line above all data is still inside the plot."""
    result = _line(
        'console.log(JSON.stringify(Number(classed(draw(chart).drawing, "line", "hline")[0].attributes.y1)));',
        {"series": [_series("a", [1, 2])], "overlays": [{"kind": "hline", "value": 9}]},
    )

    assert 0 <= result <= HEIGHT


def test_zones_neither_stretch_the_axis_nor_leave_the_plot():
    """#251: a zone far away is not drawn, one across the edge ends there; labels do not overlap."""
    overlays = [
        {"kind": "zone", "low": 1, "high": 2, "label": "fern"},
        {"kind": "zone", "low": 90, "high": 104, "label": "Rand"},
        {"kind": "zone", "low": 110.0, "high": 111, "label": "schwach"},
        {"kind": "zone", "low": 110.1, "high": 112, "label": "stark", "line_width": 1.5},
    ]
    result = _line(
        """
        const { drawing } = draw(chart);
        console.log(JSON.stringify({
          zones: classed(drawing, "rect", "zone").map(({ attributes: a }) => [Number(a.y), Number(a.height)]),
          texts: all(drawing, "text").map(text), bottom: labelY(drawing, "100"),
        }));
        """,
        {"series": [_series("a", [100, 120])], "overlays": overlays},
    )

    assert len(result["zones"]) == 3
    assert result["zones"][0][0] + result["zones"][0][1] == pytest.approx(result["bottom"])
    assert all(top >= 0 and height > 0 for top, height in result["zones"])
    assert {"Rand", "stark"} <= set(result["texts"])
    assert not {"fern", "schwach", "0"} & set(result["texts"])


def test_y2_has_its_own_scale_with_labels_on_the_right():
    """Two series of very different size both use the whole height."""
    result = _line(
        """
        const { drawing } = draw(chart);
        const [axis] = classed(drawing, "line", "axis");
        console.log(JSON.stringify({
          right: Number(axis.attributes.x2),
          heights: all(drawing, "polyline").map((one) => points(one).map(([, y]) => y)),
          labels: all(drawing, "text").map((one) => [text(one), Number(one.attributes.x)]),
        }));
        """,
        {"series": [_series("a", [0, 10]), _series("b", [0, 1000], axis="y2")]},
    )

    assert result["heights"][0] == result["heights"][1]
    right_labels = [label for label, x in result["labels"] if x > result["right"]]
    assert "1.000" in right_labels
    assert result["right"] < WIDTH - 20


def test_second_pane_lies_below_the_first_with_its_own_axis():
    """Pane 1 starts below pane 0; ``pane_heights`` sets the shares."""
    chart = {"series": [_series("a", [1, 2]), _series("b", [1000, 2000], pane=1)]}

    result = _line(
        """
        const heights = (one) => all(draw(one).drawing, "polyline").map((line) => points(line).map(([, y]) => y));
        console.log(JSON.stringify([heights(chart), heights({ ...chart, pane_heights: [0.5, 0.5] })]));
        """,
        chart,
    )

    for upper, lower in result:
        assert max(upper) < min(lower)
    default, even = result
    assert max(default[0]) - min(default[0]) > max(even[0]) - min(even[0])


def test_gaps_split_the_line_and_a_lonely_point_stays_visible():
    """``null`` is never drawn as zero; a run of one point is a dot."""
    result = _line(
        """
        const { drawing } = draw(chart);
        console.log(JSON.stringify([
          all(drawing, "polyline").map((one) => points(one).length), all(drawing, "circle").length,
        ]));
        """,
        {"series": [_series("a", [1, 2, None, 3, None, 4, 5, 6])]},
    )

    assert result == [[2, 3], 1]


def test_series_colors_come_from_the_tokens():
    """Unnamed series take the categorical slots in order; CI names map to their variables."""
    result = _line(
        """
        const styles = all(draw(chart).drawing, "polyline").map((one) => one.attributes.style);
        console.log(JSON.stringify([styles, [color("categorical:7"), color("neutral"), color("down")]]));
        """,
        {"series": [_series("a", [1, 2]), _series("b", [2, 3])]},
    )

    assert result[0] == ["stroke: var(--categorical-1)", "stroke: var(--categorical-2)"]
    assert len(CI["color"]["categorical"]["dark"]) == 7  # the kit wraps after the last slot
    assert result[1] == ["var(--categorical-1)", "var(--neutral-ink)", "var(--finance-down)"]


@pytest.mark.parametrize(
    ("first", "last", "labels"),
    [
        ("2026-03-02", "2026-03-30", ["02.03.", "16.03.", "30.03."]),
        ("2025-03-01", "2026-03-01", ["Mär 25", "Aug 25", "Mär 26"]),
        ("2020-01-01", "2026-01-01", ["2020", "2023", "2026"]),
        # Two days cannot carry three different labels.
        ("2026-03-02", "2026-03-03", ["02.03.", "03.03."]),
        ("2026-03-02", "2026-03-02", ["02.03."]),
    ],
)
def test_date_ticks_are_german_and_fit_the_span(first, last, labels):
    """Days up to a quarter, months up to three years, years beyond."""
    result = _line(
        f"console.log(JSON.stringify(dateTicks(Date.parse('{first}'), Date.parse('{last}'), 3)"
        ".map((tick) => tick.label)));"
    )

    assert result == labels


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [(0, 100, [0, 20, 40, 60, 80, 100]), (3, 97, [0, 20, 40, 60, 80, 100]), (-1, 1, [-1, -0.5, 0, 0.5, 1])],
)
def test_ticks_are_round_and_enclose_the_values(low, high, expected):
    """Steps of 1, 2 or 5 times a power of ten."""
    assert _line(f"console.log(JSON.stringify(niceTicks({low}, {high}, 5)));") == pytest.approx(expected)


@pytest.mark.parametrize(
    ("low", "high"),
    # The last pair is one ratio computed twice: rounding noise must not become the scale.
    [(0, 0), (250, 250), (-3, -3), (23.33333333333333, 23.333333333333336)],
)
def test_ticks_of_one_value_leave_room_around_it(low, high):
    """A flat series sits inside its axis instead of on a degenerate one."""
    ticks = _line(f"console.log(JSON.stringify(niceTicks({low}, {high}, 4)));")

    assert ticks[0] < low <= high < ticks[-1]
    assert len(ticks) <= 7


def test_readout_starts_at_the_last_point_and_follows_finger_and_arrow_keys():
    """Tap or hover picks the nearest date; the server's text wins over the number."""
    days = _days(3, date(2026, 10, 20))
    result = _line(
        """
        const { readout, drawing } = draw(chart);
        const [crosshair] = classed(drawing, "line", "crosshair");
        const [axis] = classed(drawing, "line", "axis");
        const [left, right] = [Number(axis.attributes.x1), Number(axis.attributes.x2)];
        drawing.getBoundingClientRect = () => ({ left: 16 });
        const seen = () => [text(readout), Number(crosshair.attributes.x1), crosshair.attributes.visibility];
        const states = [seen()];
        const tap = (x) => drawing.listeners.pointerdown({ clientX: 16 + x, currentTarget: drawing });
        tap(left); states.push(seen());
        drawing.listeners.pointermove({ clientX: 16 + (left + right) / 2 + 3, currentTarget: drawing });
        states.push(seen());
        let prevented = 0;
        const press = (key) => drawing.listeners.keydown({ key, preventDefault: () => { prevented += 1; } });
        press("ArrowRight"); press("ArrowRight"); states.push(seen());
        press("ArrowLeft"); press("Tab"); states.push(seen());
        tap(-50); states.push(seen());
        console.log(JSON.stringify({ states, prevented, left, right, focusable: drawing.attributes.tabindex }));
        """,
        {
            "series": [
                {"name": "DAX", "x": days, "y": [1, 2, 3], "text": ["1 Pkt.", "2 Pkt.", "3 Pkt."]},
                {"name": "Schnitt", "x": days, "y": [None, 1.5, 2.5]},
            ],
            "overlays": [{"kind": "marker", "x": days[1], "y": 2, "text": "Signal"}],
        },
    )

    left, right = result["left"], result["right"]
    first = "20.10.2026 · DAX 1 Pkt."
    middle = "21.10.2026 · DAX 2 Pkt. · Schnitt 1,50 · Signal"
    last = "22.10.2026 · DAX 3 Pkt. · Schnitt 2,50"
    assert [state[0] for state in result["states"]] == [last, first, middle, last, middle, first]
    assert result["states"][0][2] == "hidden"
    assert [state[2] for state in result["states"][1:]] == ["visible"] * 5
    assert [state[1] for state in result["states"][1:4]] == pytest.approx([left, (left + right) / 2, right])
    # Only the arrow keys are taken over from the page.
    assert result["prevented"] == 3
    assert result["focusable"] == "0"


def test_chart_without_any_point_says_so():
    """Empty series give a note instead of a broken drawing."""
    result = _line(
        'console.log(JSON.stringify(render({ series: [{ name: "a", x: [], y: [] }], label: "x" }, 360, 240)));'
    )

    assert result == [
        {"tag": "p", "attributes": {"class": "note"}, "children": ["Keine Daten für dieses Diagramm."]}
    ]


@pytest.mark.parametrize("kind", ["bar", "stack"])
def test_bars_group_or_stack_by_category_and_sign(kind):
    """Grouped bars sit side by side, while signed stacks share x and accumulate away from zero."""
    result = _line(
        """
        const { drawing, readout } = draw(chart);
        const bars = classed(drawing, "rect", "bar").map(({ attributes: {x, y, width, height, style} }) => (
          [Number(x), Number(y), Number(width), Number(height), style]
        ));
        console.log(JSON.stringify({ bars, zero: labelY(drawing, "0"), readout: text(readout) }));
        """,
        {
            "kind": kind, "x_type": "category", "precision": 1, "unit": "EUR",
            "series": [
                {"name": "A", "x": ["2025", "2024", "2026"], "y": [2, -2, None]},
                {"name": "B", "x": ["2025", "2024"], "y": [3, -3], "color_by_sign": True},
            ],
        },
    )
    a_pos, a_neg, b_pos, b_neg = result["bars"]
    zero = result["zero"]
    assert a_pos[0] < a_neg[0]
    assert a_pos[1] + a_pos[3] == pytest.approx(zero)
    assert a_neg[1] == pytest.approx(zero)
    assert b_pos[4] == "fill: var(--finance-up)"
    assert b_neg[4] == "fill: var(--finance-down)"
    assert result["readout"] == "2026"
    if kind == "bar":
        assert b_pos[0] == pytest.approx(a_pos[0] + a_pos[2])
        assert b_pos[1] + b_pos[3] == pytest.approx(zero)
        assert b_neg[1] == pytest.approx(zero)
    else:
        assert b_pos[0] == a_pos[0]
        assert b_neg[0] == a_neg[0]
        assert b_pos[1] + b_pos[3] == pytest.approx(a_pos[1])
        assert b_neg[1] == pytest.approx(a_neg[1] + a_neg[3])


def test_numeric_scatter_uses_numeric_spacing_and_a_fixed_y_range():
    """Points carry numeric x coordinates and a marker can share this numeric axis."""
    result = _line(
        """
        const { drawing, readout } = draw(chart);
        drawing.listeners.keydown({ key: "ArrowLeft", preventDefault: () => {} });
        const dots = classed(drawing, "circle", "point").map(({ attributes }) => (
          [Number(attributes.cx), Number(attributes.cy)]
        ));
        console.log(JSON.stringify({
          dots, polylines: all(drawing, "polyline").length, readout: text(readout),
          marker: Number(classed(drawing, "path", "marker")[0].attributes.d.split(" ")[1]),
          rangeLabels: [labelY(drawing, "0"), labelY(drawing, "100")],
        }));
        """,
        {
            "kind": "scatter", "x_type": "number", "y_range": [0, 100], "precision": 1, "unit": "EUR",
            "series": [{"name": "Punkt", "x": [1.5, 2.5, 11.5], "y": [10, 20, 50]}],
            "overlays": [{"kind": "marker", "x": 2.5, "y": 20, "label": "Marke"}],
        },
    )
    (first, _), (second, _), (last, y) = result["dots"]
    assert result["marker"] == second
    assert (second - first) / (last - first) == pytest.approx(0.1)
    assert y == pytest.approx(sum(result["rangeLabels"]) / 2)
    assert result["polylines"] == 0
    assert result["readout"] == "2,5 · Punkt 20,0 EUR · Marke"


def test_decimal_stack_adds_exact_text_as_numbers():
    """Stored decimals are encoded as strings, including negative values in a stack."""
    result = _line(
        """
        const { drawing, readout } = draw(chart);
        const bars = classed(drawing, "rect", "bar").map(({ attributes: {y, height} }) => (
          [Number(y), Number(height)]
        ));
        console.log(JSON.stringify({ bars, readout: text(readout) }));
        """,
        {
            "kind": "stack", "x_type": "category",
            "series": [{"name": name, "x": ["A"], "y": [value]} for name, value in [("X", "-2.5"), ("Y", "-3.5")]],
        },
    )
    (first, size), (second, _) = result["bars"]
    assert second == pytest.approx(first + size)
    assert result["readout"] == "A · X -2,50 · Y -3,50"
