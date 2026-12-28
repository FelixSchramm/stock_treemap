"""Tests for the treemap kit and the Depot view of the web app (#223).

The view runs against real answers of ``GET /api/depot``, so a field the server does not
deliver fails here.
"""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from itertools import combinations
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from js_runtime import run_js
from test_web_depot import _demo_bundle, _revalued

from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.treemap import color_for
from portfolio_dashboard.web.server import STATIC_DIR, create_app
from portfolio_dashboard.web.tokens import CI
from portfolio_dashboard.web.views.depot import PERIODS, depot_view

FAKE_DOM = Path(__file__).resolve().parent / "fake_dom.mjs"
# Content width of a 390 px phone: the view has 16 px padding on both sides.
PHONE_WIDTH = 390 - 2 * CI["spacing_px"]["m"]
MAP_HEIGHT = 480

# ``answers`` maps a path to its JSON body; any other request fails like a dead server.
HARNESS = """
const all = (node, tag) => (node.children ?? []).flatMap(
  (child) => [...(child.tag === tag ? [child] : []), ...all(child, tag)],
);
const text = (node) => node.data ?? node.children.map(text).join("");
const byClass = (node, name) => (node.children ?? []).flatMap(
  (child) => [...(child.attributes?.class === name ? [child] : []), ...byClass(child, name)],
);
const flush = () => new Promise((resolve) => setImmediate(resolve));
const prototype = Object.getPrototypeOf(document.createElement("div"));
prototype.clientWidth = mapWidth;
prototype.clientHeight = mapHeight;
const observed = [];
globalThis.ResizeObserver = class {
  constructor(callback) { this.callback = callback; }
  observe(node) { observed.push({ node, callback: this.callback }); }
};
const requests = [];
const respond = (body) => ({ ok: true, status: 200, headers: new Map(), text: async () => JSON.stringify(body) });
globalThis.fetch = async (path) => {
  requests.push(path);
  if (!(path in answers)) throw new TypeError(`no answer for ${path}`);
  return respond(answers[path]);
};
// Outer <svg>, its tiles and what they say.
const tiles = (root) => all(all(root, "svg")[0] ?? root, "svg");
const labels = (root) => tiles(root).map((tile) => all(tile, "text").map(text));
const notes = (root) => byClass(root, "note").map(text);
const names = (root) => tiles(root).map((tile) => text(all(tile, "title")[0]).split("\\n")[0]);
const { depotView } = await load("js/depot.js");
"""


def _run(body: str) -> object:
    """Run ``body`` with the fake DOM and ``load("<path below static>")``."""
    return run_js(
        f"await import({json.dumps(FAKE_DOM.as_uri())});\n"
        f"const load = (name) => import({json.dumps(STATIC_DIR.as_uri())} + '/' + name);\n"
        f"{body}"
    )


def _view(answers: dict[str, dict], body: str, width: float = PHONE_WIDTH) -> object:
    """Run ``body`` with ``depotView`` and a server that gives ``answers`` by path."""
    return _run(
        f"const answers = {json.dumps(answers)};\n"
        f"const [mapWidth, mapHeight] = {json.dumps([width, MAP_HEIGHT])};\n{HARNESS}{body}"
    )


def _path(period: str) -> str:
    """Return the request path of one period."""
    return f"/api/depot?period={period}"


def _body(*percents: str | None, prices: dict[int, str] | None = None, **changes) -> dict:
    """Build the server's answer for "Heute" from the changed synthetic demo depot.

    :param percents: Today's percentages of the two positions; none keeps the demo's.
    :param prices: New price per source row.
    :param changes: Fields replaced on the second position.
    :return: JSON-ready view model.
    """

    def change(position):
        """Apply price and field changes to one position."""
        if prices and position.source_row in prices:
            price = Decimal(prices[position.source_row])
            position = replace(position, valuation=replace(position.valuation, price=price))
        return replace(position, **changes) if position.source_row == 2 else position

    bundle = _demo_bundle()
    if prices or changes:
        bundle = _revalued(bundle, change)
    if percents:
        today = tuple(
            replace(performance, percent=None if percent is None else Decimal(percent))
            for performance, percent in zip(
                bundle.course_performances["Heute"], percents, strict=True
            )
        )
        bundle = replace(bundle, course_performances={**bundle.course_performances, "Heute": today})
    return depot_view(bundle, "heute")


def _layout(values: list[float], width: float, height: float) -> list[dict]:
    """Return the rectangles of ``layout`` for plain values."""
    return _run(
        f"""
        const {{ layout }} = await load("kit/treemap.js");
        const items = {json.dumps(values)}.map((value) => ({{ value }}));
        console.log(JSON.stringify(layout(items, {width}, {height})));
        """
    )


def _assert_tiled(boxes: list[dict], values: list[float], width: float, height: float) -> None:
    """Check proportional areas, no overlap and no gap for one layout."""
    assert len(boxes) == len(values)
    for box, value in zip(boxes, values, strict=True):
        share = value / sum(values) * width * height
        assert box["width"] * box["height"] == pytest.approx(share, rel=0.005)
        assert box["x"] >= 0 and box["y"] >= 0
        assert box["x"] + box["width"] <= width + 1e-6
        assert box["y"] + box["height"] <= height + 1e-6
    for a, b in combinations(boxes, 2):
        across = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
        down = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
        assert across <= 1e-6 or down <= 1e-6
    # Inside the area, without overlap and with its full size there is no room for a gap.
    assert sum(box["width"] * box["height"] for box in boxes) == pytest.approx(width * height)


def test_layout_tiles_the_area_in_proportion():
    """AC1: the example of Bruls et al. in 600×400, with the arrangement of the paper."""
    values = [6, 6, 4, 3, 2, 2, 1]

    boxes = _layout(values, 600, 400)

    _assert_tiled(boxes, values, 600, 400)
    # The two largest share the left half, as in figure 4 of the paper; slices would not.
    assert [round(boxes[0][key]) for key in ("x", "y", "width", "height")] == [0, 0, 300, 200]
    assert [round(boxes[1][key]) for key in ("x", "y", "width", "height")] == [0, 200, 300, 200]


@pytest.mark.parametrize(
    ("values", "width", "height"),
    [
        ([], 358, 480),
        ([5], 358, 480),
        ([1, 7, 3, 7, 2], 358, 480),
        ([1000 / 1.3**index for index in range(40)], 358, 480),
        ([1_000_000, 0.01, 0.01], 965, 480),
        ([1] * 12, 965, 480),
    ],
    ids=["empty", "single", "unsorted", "forty", "tiny", "equal"],
)
def test_layout_keeps_the_item_order_for_any_input(values, width, height):
    """Rectangles belong to their items by index, whatever the order and size of the values."""
    boxes = _layout(values, width, height)

    if values:
        _assert_tiled(boxes, values, width, height)
    else:
        assert boxes == []


def _hex(fill: str) -> str:
    """Resolve a tile colour to the hex value the browser paints."""
    diverging = CI["color"]["diverging"]
    tokens = {f"returns-{slot}": value for slot, value in enumerate(diverging["returns_dark"], 1)}
    tokens["missing"] = diverging["missing"]
    if match := re.fullmatch(r"var\(--diverging-([\w-]+)\)", fill):
        return tokens[match[1]].lower()
    match = re.fullmatch(
        r"color-mix\(in srgb, var\(--diverging-([\w-]+)\) ([\d.e-]+)%, var\(--diverging-([\w-]+)\)\)",
        fill,
    )
    end, base = (bytes.fromhex(tokens[match[index]][1:]) for index in (1, 3))
    share = float(match[2]) / 100
    return "#" + "".join(f"{round(b + (e - b) * share):02x}" for e, b in zip(end, base, strict=True))


def test_tile_colours_equal_the_streamlit_scale():
    """AC2: every colour, including both ends, zero and "n. v.", is the one Streamlit paints."""
    percents = [None, 0, 0.004, 1.25, -0.8, 5, -5, 10, -10, 72.4, -99]

    fills = _run(
        f"""
        const {{ tileColor }} = await load("kit/treemap.js");
        console.log(JSON.stringify({json.dumps(percents)}.map((percent) => tileColor(percent, 10))));
        """
    )

    expected = [
        color_for(None if percent is None else Decimal(str(percent)), Decimal(10))
        for percent in percents
    ]
    assert [_hex(fill) for fill in fills] == expected


def test_opposite_percentages_get_mirror_tones():
    """AC2: +5 % and −5 % differ only in the end of the scale they lean to."""
    up, down = _run(
        """
        const { tileColor } = await load("kit/treemap.js");
        console.log(JSON.stringify([tileColor(5, 8), tileColor(-5, 8)]));
        """
    )

    assert up != down
    assert up.replace("returns-9", "returns-1") == down


def test_value_beyond_the_scale_keeps_its_exact_label():
    """AC2: an outlier has the end colour, its exact percentage and a note about the limit."""
    result = _view(
        {_path("heute"): _body("72.4", "-0.8")},
        """
        const view = depotView();
        await flush();
        console.log(JSON.stringify({
          labels: labels(view),
          fills: tiles(view).map((tile) => all(tile, "rect")[0].attributes.style.replace("fill: ", "")),
          legend: all(byClass(view, "treemap-legend")[0], "span").map(text),
          notes: notes(view),
        }));
        """,
    )

    assert result["labels"] == [["Demo-Aktie A", "+72,40 %"], ["Demo-Fonds B", "-0,80 %"]]
    assert [_hex(fill) for fill in result["fills"]] == [
        color_for(Decimal("72.4"), Decimal(50)), color_for(Decimal("-0.8"), Decimal(50)),
    ]
    assert result["legend"] == [
        "Verlust", "-50,00 %", "", "+50,00 %", "Gewinn", "n. v. (keine Kennzahl)",
    ]
    assert (
        "Fläche: EUR-Positionswert. Farbskala symmetrisch um 0 %; größere Werte sind nur "
        "farblich begrenzt, Zahlen bleiben unverändert."
    ) in result["notes"]


def test_labels_appear_only_where_the_whole_percentage_fits():
    """A smaller tile shows only its name, a tiny one nothing but its tooltip; a number is never shortened."""
    drawn = _run(
        """
        const { render } = await load("kit/treemap.js");
        const draw = (width, height, name, display) => {
          const tile = { value: 1, name, percent: { display, value: null }, tooltip: [name, "Typ: Aktie"] };
          const [node] = render([tile], width, height, 1, "Treemap").children;
          const [title, , ...texts] = node.children;
          return [title.children[0].data, texts.map((part) => part.children[0].data)];
        };
        console.log(JSON.stringify([
          draw(120, 60, "Beispiel Technologie Holding", "+1,25 %"),
          draw(120, 60, "Beispiel", "+1,25 %"),
          draw(60, 60, "Beispiel", "+12,34 %"),
          draw(120, 30, "Beispiel", "+1,25 %"),
          draw(45, 45, "Beispiel", "+1,25 %"),
          draw(30, 45, "Beispiel", "+1,25 %"),
          draw(120, 19, "Beispiel", "+1,25 %"),
        ]));
        """
    )

    tooltip = "Beispiel\nTyp: Aktie"
    assert drawn == [
        ["Beispiel Technologie Holding\nTyp: Aktie", ["Beispiel Tech…", "+1,25 %"]],
        [tooltip, ["Beispiel", "+1,25 %"]],
        [tooltip, ["Beispiel"]],
        [tooltip, ["Beispiel"]],
        [tooltip, ["Beisp…"]],
        [tooltip, []],
        [tooltip, []],
    ]


@pytest.mark.parametrize("change", [{"prices": {2: "0"}}, {"valuation": None}], ids=["zero", "missing"])
def test_position_without_positive_value_is_counted_but_not_drawn(change):
    """AC3: a worthless or unvalued position has no tile, and the note below the map counts it."""
    body = _body(**change)
    assert not body["positions"][1]["value_eur"]["value"]

    result = _view(
        {_path("heute"): body},
        """
        const view = depotView();
        await flush();
        console.log(JSON.stringify({ names: names(view), notes: notes(view) }));
        """,
    )

    assert result["names"] == ["Demo-Aktie A (DEMO-A)"]
    assert "1 Position(en) ohne positiven EUR-Wert: keine Kachel." in result["notes"]


def test_view_fits_a_390_px_phone():
    """AC4: the map is as wide as its container, and tiles and their texts stay inside it."""
    body = _body()
    first = body["positions"][0]
    body["positions"] = [
        {**first, "value_eur": {**first["value_eur"], "value": 90_000 / 1.3**index},
         "name": f"Beispiel Technologie Holding {index}"}
        for index in range(30)
    ]

    result = _view(
        {_path("heute"): body},
        """
        const view = depotView();
        await flush();
        const [map] = all(view, "svg");
        console.log(JSON.stringify({
          map: [map.attributes.width, map.attributes.viewBox, map.attributes["font-size"]],
          tiles: tiles(view).map(({ attributes: { x, y, width, height } }) => (
            { x: Number(x), y: Number(y), width: Number(width), height: Number(height) }
          )),
          labels: labels(view),
        }));
        """,
    )

    assert PHONE_WIDTH == 358
    assert result["map"][:2] == ["358", "0 0 358 480"]
    _assert_tiled(
        result["tiles"], [p["value_eur"]["value"] for p in body["positions"]], 358, MAP_HEIGHT
    )
    labelled = [
        (tile, texts) for tile, texts in zip(result["tiles"], result["labels"], strict=True) if texts
    ]
    assert 0 < len(labelled) < 30
    for tile, texts in labelled:
        assert max(map(len, texts)) * 0.6 * float(result["map"][2]) < tile["width"]


def test_line_font_grows_with_the_tile_and_keeps_every_line_inside():
    """The percentage follows the area alone; a long name shrinks, never below 12 px."""
    cases = [
        ["+1,25 %", 2, 570, 480],
        ["+1,25 %", 2, 274, 260],
        ["+1,25 %", 2, 274, 220],
        ["Beispiel Technologie Holding", 2, 274, 260],
        ["Beispiel Technologie Holding AG", 2, 100, 100],
        ["+1,25 %", 2, 70, 40],
        ["+1,25 %", 2, 2000, 60],
    ]

    sizes = _run(
        f"""
        const {{ lineFont }} = await load("kit/treemap.js");
        console.log(JSON.stringify({json.dumps(cases)}.map(([line, count, width, height]) => (
          lineFont(line, count, {{ width, height }})
        ))));
        """
    )

    assert sizes == [32, 26, 24, 14, 12, 12, 15]


def test_stylesheet_has_no_phone_rule_wider_than_the_content():
    """AC4: below the desktop breakpoint no fixed width exceeds the 358 px of a phone."""
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    phone = css.partition("@media (min-width: 1024px)")[0]

    widths = [int(value) for value in re.findall(r"[^-\w](?:min-)?width: (\d+)px", phone)]
    assert widths and max(widths) <= PHONE_WIDTH
    # A plain ``1fr`` column grows with its content; the areas of the tab bar are short words.
    columns = re.findall(r"grid-template-columns: ([^;]+);", phone)
    assert [value for value in columns if "minmax(0, 1fr)" not in value] == ["repeat(4, 1fr)"]


def test_view_draws_every_period_the_server_delivers():
    """The requested paths are valid for the server, and no field the view reads is missing."""
    now = datetime(2026, 10, 23, 13, 0, tzinfo=UTC)
    client = TestClient(create_app(SnapshotSource.from_demo(), clock=lambda: now))
    answers = {}
    for period in PERIODS:
        response = client.get(_path(period))
        assert response.status_code == 200
        answers[_path(period)] = response.json()

    result = _view(
        answers,
        """
        const view = depotView();
        const loading = text(view);
        await flush();
        const [periods] = byClass(view, "segments");
        const seen = [];
        for (const button of [...periods.children]) {
          button.listeners.click();
          await flush();
          seen.push({
            pressed: periods.children.filter((one) => one.attributes["aria-pressed"] === "true").map(text),
            sameButton: periods.children.includes(button),
            title: text(all(view, "h2")[0]),
            kpis: byClass(view, "kpi").map((kpi) => text(kpi)),
            marks: byClass(view, "kpi").map((kpi) => byClass(kpi, "term").length),
            switches: all(view, "input").filter((input) => input.attributes.type === "checkbox").length,
            labels: labels(view),
            text: text(view),
          });
        }
        console.log(JSON.stringify({ loading, requests, seen }));
        """,
    )

    assert result["loading"] == "Depot wird geladen …"
    assert result["requests"] == [_path("heute"), *map(_path, PERIODS)]
    for (key, label), seen in zip(PERIODS.items(), result["seen"], strict=True):
        body = answers[_path(key)]
        assert (seen["pressed"], seen["sameButton"]) == ([label], True)
        assert seen["title"] == body["title"]
        assert seen["kpis"] == [kpi["label"] + kpi["display"] + (kpi["note"] or "") for kpi in body["kpis"]]
        assert seen["marks"] == [
            ("term" in kpi) + ("reason" in kpi and kpi["reason"] not in (kpi["note"] or ""))
            for kpi in body["kpis"]
        ]
        # "Seit Kauf" has no switch and keeps tiles without a value.
        assert seen["switches"] == (key != "seit-kauf")
        assert seen["labels"] == [
            [position["name"], position["period"]["display"]] for position in body["positions"]
        ]
        assert body["kpi_caption"] in seen["text"]
        assert not re.search("undefined|null|NaN|object", seen["text"])


def test_filters_and_switch_redraw_the_map_and_survive_a_tab_change():
    """Type, category and switch act on the tiles only, and the next visit keeps them."""
    body = _body("1.25", None, category=None)
    assert body["filters"]["category"]["options"] == ["Alle", "Demo", "Ohne Kategorie"]

    result = _view(
        {_path("heute"): body},
        """
        let view = depotView();
        await flush();
        const steps = {};
        const note = (step) => {
          const below = notes(byClass(view, "depot map-area")[0]); // not those of the list
          steps[step] = { names: names(view), notes: below, kpis: byClass(view, "kpi").length };
        };
        const choose = (index, value) => all(view, "select")[index].listeners.change({ target: { value } });
        const hide = (checked) => all(view, "input")[0].listeners.change({ target: { checked } });
        note("default");
        hide(false);
        note("shown");
        choose(0, "Aktie");
        note("type");
        choose(0, "Derivat");
        note("none");
        choose(0, "Alle");
        choose(1, "Ohne Kategorie");
        note("category");
        view = depotView();
        await flush();
        note("next visit");
        const selected = all(view, "select").slice(0, 2).flatMap((select) => all(select, "option"))
          .filter((option) => "selected" in option.attributes).map(text);
        const checked = "checked" in all(view, "input")[0].attributes;
        // The category disappears from the data: its default applies again.
        answers["/api/depot?period=heute"].filters.category.options.pop();
        view = depotView();
        await flush();
        note("category gone");
        console.log(JSON.stringify({ steps, selected, checked }));
        """,
    )

    steps = result["steps"]
    first, second = "Demo-Aktie A (DEMO-A)", "Demo-Fonds B (DEMO-B)"
    scale = "Fläche: EUR-Positionswert. Farbskala symmetrisch um 0 %."
    assert {step["kpis"] for step in steps.values()} == {4}
    assert steps["default"]["names"] == [first]
    assert steps["default"]["notes"] == [scale, body["hide_missing"]["note"]]
    assert body["hide_missing"]["note"].startswith("1 Positionen (800,00 EUR)")
    assert (steps["shown"]["names"], steps["shown"]["notes"]) == ([first, second], [scale])
    assert steps["type"]["names"] == [first]
    assert (steps["none"]["names"], steps["none"]["notes"]) == (
        [], ["Keine Position für die Treemap sichtbar."],
    )
    assert steps["category"]["names"] == steps["next visit"]["names"] == [second]
    assert (result["selected"], result["checked"]) == (["Alle", "Ohne Kategorie"], False)
    assert steps["category gone"]["names"] == [first, second]


def test_category_with_inner_spaces_still_filters():
    """Without a ``value`` the browser reports an option's text with its spaces collapsed."""
    body = _body(category="Tech  Growth")

    result = _view(
        {_path("heute"): body},
        """
        const view = depotView();
        await flush();
        const select = all(view, "select")[1];
        const option = all(select, "option").find((one) => text(one).startsWith("Tech"));
        const value = option.attributes.value ?? text(option).trim().replace(/\\s+/g, " ");
        select.listeners.change({ target: { value } });
        console.log(JSON.stringify(names(view)));
        """,
    )

    assert result == ["Demo-Fonds B (DEMO-B)"]


def test_scale_follows_the_visible_tiles():
    """The widest visible percentage sets both ends; below 1 % the scale stays at ±1 %."""
    result = _view(
        {_path("heute"): _body("0.4", "-12.34")},
        """
        const view = depotView();
        await flush();
        const ends = () => all(byClass(view, "treemap-legend")[0], "span").map(text).filter((end) => end.endsWith("%"));
        const seen = [ends()];
        all(view, "select")[0].listeners.change({ target: { value: "Aktie" } });
        seen.push(ends());
        console.log(JSON.stringify(seen));
        """,
    )

    assert result == [["-12,34 %", "+12,34 %"], ["-1,00 %", "+1,00 %"]]


def test_slow_answer_does_not_replace_a_later_choice():
    """Two quick taps show the last chosen period, whatever arrives last."""
    today = _body()
    result = _view(
        {},
        f"""
        const today = {json.dumps(today)};
        const open = {{}};
        globalThis.fetch = (path) => new Promise((resolve) => {{ open[path.split("=")[1]] = resolve; }});
        const answer = async (period) => {{
          open[period](respond({{ ...today, title: period }}));
          await flush();
        }};
        const view = depotView();
        await answer("heute");
        const [content] = byClass(view, "depot");
        const [periods] = byClass(view, "segments");
        const steps = [];
        const note = () => steps.push([text(all(view, "h2")[0]), content.attributes["aria-busy"] ?? null]);
        note();
        periods.children[1].listeners.click();
        periods.children[2].listeners.click();
        note();
        await answer("monat");
        note();
        await answer("woche");
        note();
        console.log(JSON.stringify(steps));
        """,
    )

    assert result == [["heute", None], ["heute", "true"], ["monat", None], ["monat", None]]


def test_failures_replace_the_view_and_a_period_tap_recovers():
    """A dead server or a missing snapshot shows its German text instead of old figures."""
    message = "Daten nicht verfügbar: synthetischer Grund."
    kept = {**_body(), "message": "Aktualisierung fehlgeschlagen – synthetischer Hinweis"}
    result = _view(
        {
            _path("heute"): _body(), _path("monat"): {"available": False, "message": message},
            _path("jahr"): kept,
        },
        """
        const view = depotView();
        await flush();
        const [periods, content] = view.children;
        const seen = [];
        for (const index of [1, 2, 3]) {
          periods.children[index].listeners.click();
          await flush();
          seen.push(index < 3 ? text(content) : text(byClass(view, "notice")[0]));
        }
        delete answers["/api/depot?period=jahr"];
        const next = depotView();
        await flush();
        seen.push(text(next));
        console.log(JSON.stringify(seen));
        """,
    )

    assert result == [
        "Der Server ist nicht erreichbar.", message, kept["message"],
        "Der Server ist nicht erreichbar.",
    ]


def test_map_is_redrawn_when_its_width_changes():
    """Turning the phone redraws the map; without a size, as in a closed view, nothing happens."""
    result = _view(
        {_path("heute"): _body()},
        """
        const view = depotView();
        await flush();
        const [{ node, callback }] = observed;
        const widths = [];
        for (const width of [688, 0]) {
          node.clientWidth = width;
          callback();
          widths.push(all(view, "svg")[0].attributes.width);
        }
        console.log(JSON.stringify({ widths, observed: observed.length, sameNode: byClass(view, "treemap")[0] === node }));
        """,
    )

    assert result == {"widths": ["688", "688"], "observed": 1, "sameNode": True}


def test_sma200_breadth_counts_the_filtered_positions_like_streamlit():
    """#334: evaluable and missing results follow the filters; an empty selection counts nothing."""
    body = _body("1.25", "2.5")
    first, second = body["positions"][:2]
    third = {**second, "id": 99, "name": "Dritte"}
    body["positions"] = [first, second, third]
    for position, above, kind in zip(body["positions"], (True, False, None), ("Aktie", "Aktie", "ETF"), strict=True):
        position.update(above_sma200=above, kind=kind)
    body["filters"]["instrument_type"]["options"] = ["Alle", "Aktie", "ETF", "Derivat"]

    shown = _view(
        {_path("heute"): body},
        """
        const view = depotView();
        await flush();
        const breadth = () => text(byClass(byClass(view, "breadth")[0], "note")[0]);
        const seen = [breadth()];
        for (const value of ["Aktie", "ETF", "Derivat"]) {
          all(view, "select")[0].listeners.change({ target: { value } });
          seen.push(breadth());
        }
        const links = all(byClass(view, "breadth")[0], "a").length;
        console.log(JSON.stringify({ seen, links }));
        """,
    )

    assert shown["seen"] == [
        "1 von 2 auswertbaren Positionen über dem SMA200 · 1 ohne ausreichende Daten",
        "1 von 2 auswertbaren Positionen über dem SMA200 · 0 ohne ausreichende Daten",
        "0 von 0 auswertbaren Positionen über dem SMA200 · 1 ohne ausreichende Daten",
        "0 von 0 auswertbaren Positionen über dem SMA200 · 0 ohne ausreichende Daten",
    ]
    # The line "Im Handbuch" is gone; the column "SMA200" explains the term.
    assert shown["links"] == 0
