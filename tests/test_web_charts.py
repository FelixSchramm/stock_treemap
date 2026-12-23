"""Browser tests for candles, the volume profile and the Technik themes that use them (#232)."""

import json

import pytest
from test_web_analysis import _analysis, _patch_results
from test_web_shell import _client, _run
from test_web_theme import DOM

from portfolio_dashboard.exploration.theme_data import (
    HBarData,
    HLine,
    PanelData,
    SeriesData,
    ThemeData,
    Zone,
)
from portfolio_dashboard.web.views.analysis import _theme_view

# Four days: a gain, a loss, a day without a low, which must leave a gap, and a day without a move.
DAYS = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
PRICES = {"open": [10, 14, 12, 12], "high": [15, 16, 13, 13], "low": [9, 11, None, 11], "close": [14, 12, 12, 12]}


@pytest.fixture(scope="module")
def demo():
    """Provide the analysis API with the bundled synthetic snapshot."""
    return _client()


def _candle_panel(kinds=("open", "high", "low", "close")):
    """Build a synthetic candle panel with one average and the volume pane."""
    series = [SeriesData(kind.title(), DAYS, PRICES[kind], kind=kind) for kind in kinds]
    series.append(SeriesData("SMA 2", DAYS, [None, 13, 12, 12], color="categorical:1", kind="line"))
    series.append(SeriesData("Volumen", DAYS, [2, 4, 1, 3], pane=1, color="axis", kind="bar"))
    return PanelData("candle", "Kerzen", series=series, y_title="USD", y2_title="Mio. Aktien")


def _profile_panel(**changes):
    """Build a synthetic volume profile with three levels; the middle one is the POC."""
    fields = {
        "series": [SeriesData("Schlusskurs", DAYS[:2], [11, 25])],
        "unit": "Aktien", "x_title": "Aktien", "y_title": "USD", "x_name": "Preisstufe",
        "label_type": "number", "labels": [1, 2, 3],
        "columns": ["Untergrenze", "Obergrenze", "Volumen"], "column_types": ["number"] * 3,
        "rows": [[10.0, 20.0, 500_000.0], [20.0, 30.0, 2_000_000.0], [30.0, 40.0, 1_000_000.0]],
        "hbar": HBarData(
            "Profil", "Volumen", "Untergrenze", "Obergrenze", ["axis", "categorical:6", "categorical:2"],
        ),
        "overlays": [
            Zone(20, 40, color="categorical:2"), HLine(25, "POC", color="categorical:6", label_position="right"),
        ],
    } | changes
    return PanelData("hbar", "Profil", **fields)


def _view(panel):
    """Return the theme as the API serves it."""
    return _theme_view(ThemeData(99, "Test", panels=[panel]))


def _draw(view, script):
    """Render one theme card and inspect its chart."""
    return _run(
        DOM + f"""
        const {{ renderTheme }} = await load("theme.js");
        const card = renderTheme({json.dumps(view)});
        const chart = all(card, "svg")[0];
        const by = (tag, name) => all(chart, tag).filter((node) => node.attributes.class === name);
        const readout = () => text(all(card, "p").find((node) => node.attributes.class === "chart-readout"));
        {script}
        """
    )


def test_candles_use_the_up_and_down_tokens_above_the_volume_pane():
    """AC1: hollow up and filled down days; the volume bars start below every candle."""
    result = _draw(
        _view(_candle_panel()),
        """
        const candles = by("g", "candle up").concat(by("g", "candle down"));
        const numbers = (nodes, ...names) => nodes.flatMap(
          (node) => names.map((name) => Number(node.attributes[name])));
        console.log(JSON.stringify({
          candles: candles.map((candle) => [
            candle.attributes.class, ...candle.children.map((part) => part.attributes.style),
          ]),
          priceBottom: Math.max(...numbers(candles.map((candle) => candle.children[0]), "y1", "y2")),
          volumeTop: Math.min(...numbers(by("rect", "bar"), "y")),
          bodies: numbers(candles.map((candle) => candle.children[1]), "width", "height")
            .every((size) => size >= 1),
          volume: by("rect", "bar").map((bar) => bar.attributes.style),
          lines: by("polyline", "series").length,
          legend: all(card, "li").map((item) => [text(item), item.children[0].attributes.style]),
          readout: readout(),
        }));
        """,
    )

    up, down = "var(--finance-up)", "var(--finance-down)"
    assert result["candles"] == [
        # The third day has no low; the last closes at its open and counts as up.
        ["candle up", f"stroke: {up}", f"fill: var(--neutral-page); stroke: {up}"],
        ["candle up", f"stroke: {up}", f"fill: var(--neutral-page); stroke: {up}"],
        ["candle down", f"stroke: {down}", f"fill: {down}; stroke: {down}"],
    ]
    assert result["bodies"]
    assert result["priceBottom"] < result["volumeTop"]
    assert result["volume"] == ["fill: var(--neutral-axis)"] * 4
    assert result["lines"] == 1  # only the average; the four prices are candles
    assert result["legend"] == [
        ["Open", f"background: linear-gradient(90deg, {up} 50%, {down} 50%)"],
        ["SMA 2", "background: var(--categorical-2)"],
        ["Volumen", "background: var(--neutral-axis)"],
    ]
    assert result["readout"] == (
        "08.01.2026 · Eröffnung 12,00 USD · Hoch 13,00 USD · Tief 11,00 USD · Schluss 12,00 USD"
        " · SMA 2 12,00 USD · Volumen 3,00 Mio. Aktien"
    )


def test_candle_panel_without_all_four_prices_is_rejected():
    """A stored candle panel needs open, high, low and close."""
    view = _view(_candle_panel(kinds=("open", "high", "close")))

    result = _run(
        DOM + f"""
        const {{ render }} = await load("../kit/line.js");
        try {{
          render({json.dumps(view["panels"][0])}, 350, 300);
        }} catch (error) {{
          console.log(JSON.stringify(error.message));
        }}
        """
    )

    assert result == "Candle panel is missing series: low"


def test_volume_profile_marks_poc_and_value_area_from_the_stored_data():
    """AC2: stored colours on the bars, the zone over the price part and the labelled POC line."""
    view = _view(_profile_panel())
    assert view["panel_views"][0]["profile"] == [
        "Stufe 1 · 10,00–20,00 USD · 500.000 Aktien",
        "Stufe 2 · 20,00–30,00 USD · 2.000.000 Aktien",
        "Stufe 3 · 30,00–40,00 USD · 1.000.000 Aktien",
    ]

    result = _draw(
        view,
        """
        const bars = by("rect", "profile");
        const [zone] = by("rect", "zone");
        const [poc] = by("line", "hline");
        const n = (node, name) => Number(node.attributes[name]);
        console.log(JSON.stringify({
          fills: bars.map((bar) => bar.attributes.style),
          widths: bars.map((bar) => n(bar, "width") / n(bars[1], "width")),
          rising: n(bars[0], "y") > n(bars[1], "y") && n(bars[1], "y") > n(bars[2], "y"),
          zone: [n(zone, "y"), n(zone, "height"), n(zone, "x") + n(zone, "width")],
          area: [n(bars[2], "y"), n(bars[1], "y") + n(bars[1], "height") + 1],
          barsFrom: n(bars[0], "x"), lineTo: n(poc, "x2"),
          line: [n(poc, "y1"), n(bars[1], "y") + (n(bars[1], "height") + 1) / 2, poc.attributes.style],
          labels: all(chart, "text").map(text),
          pocLabel: n(all(chart, "text").find((node) => text(node) === "POC"), "x"),
          readout: readout(),
        }));
        """,
    )

    assert result["fills"] == [
        "fill: var(--neutral-axis)", "fill: var(--categorical-7)", "fill: var(--categorical-3)",
    ]
    assert result["widths"] == pytest.approx([0.25, 1, 0.5])
    assert result["rising"]  # higher prices higher up
    top, height, right = result["zone"]
    assert [top, top + height] == pytest.approx(result["area"])
    assert right < result["barsFrom"] < result["lineTo"]
    assert result["pocLabel"] < right  # beside the bars: the POC bar would hide its label
    assert result["line"][0] == pytest.approx(result["line"][1])
    assert result["line"][2] == "stroke: var(--categorical-7)"
    assert {"POC", "0", "2\xa0Mio. Aktien"} <= set(result["labels"])
    assert result["readout"] == "06.01.2026 · Schlusskurs 25,00 USD"  # without the bar axis title


def test_volume_profile_levels_are_read_by_tap_and_arrow_keys():
    """A tap beside the prices or the up and down arrows select a level; dates stay reachable."""
    result = _draw(
        _view(_profile_panel()),
        """
        const bars = by("rect", "profile");
        const marked = () => bars.map((bar) => "data-selected" in bar.attributes);
        const [crosshair] = by("line", "crosshair");
        let prevented = 0;
        const key = (name) => chart.listeners.keydown({ key: name, preventDefault: () => { prevented += 1; } });
        const steps = [];
        const note = () => steps.push([readout(), marked(), crosshair.attributes.visibility]);
        const tap = (clientX, clientY) => {
          chart.listeners.pointerdown({
            clientX, clientY, currentTarget: { getBoundingClientRect: () => ({ left: 10, top: 100 }) },
          });
          note();
        };
        tap(10 + Number(bars[2].attributes.x) + 1, 100 + Number(bars[2].attributes.y) + 1);
        key("ArrowDown"); note();
        key("ArrowDown"); key("ArrowDown"); note();
        key("ArrowUp"); note();
        key("Tab");
        tap(11, 100);
        console.log(JSON.stringify({ steps, prevented }));
        """,
    )

    level = "Stufe {} · {}–{} USD · {} Aktien"
    first = level.format(1, "10,00", "20,00", "500.000")
    second = level.format(2, "20,00", "30,00", "2.000.000")
    third = level.format(3, "30,00", "40,00", "1.000.000")
    assert result == {
        "prevented": 4,
        "steps": [
            [third, [False, False, True], "hidden"],
            [second, [False, True, False], "hidden"],
            [first, [True, False, False], "hidden"],  # stops at the lowest level
            [second, [False, True, False], "hidden"],
            ["05.01.2026 · Schlusskurs 11,00 USD", [False, False, False], "visible"],
        ],
    }


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"columns": ["Untergrenze", "Obergrenze", "Anzahl"]}, "requires interval and value columns"),
        ({"rows": [[10.0, 20.0, 1.0]]}, "colours must match"),
        ({"rows": [[20.0, 10.0, 1.0]] * 3}, "finite, ordered bounds"),
        ({"rows": [[10.0, None, 1.0]] * 3}, "finite, ordered bounds"),
        ({"rows": [[10.0, 20.0, -1.0]] * 3}, "finite, ordered bounds"),
    ],
)
def test_unreadable_volume_profile_is_rejected(changes, message):
    """The kit never draws a profile with made-up levels."""
    panel = json.loads(ThemeData(99, "Test", panels=[_profile_panel(**changes)]).to_json())["panels"][0]

    result = _run(
        DOM + f"""
        const {{ render }} = await load("../kit/line.js");
        try {{
          render({json.dumps(panel)}, 350, 300);
        }} catch (error) {{
          console.log(JSON.stringify(error.message));
        }}
        """
    )

    assert message in result


def test_stored_profile_without_a_level_column_shows_a_reason(demo, monkeypatch):
    """A profile the server cannot read makes only that theme unavailable."""
    def drop_column(results):
        """Rename a column the profile needs."""
        theme = ThemeData.from_json(results["theme:38:default"])
        theme.panels[0].columns[0] = "Anders"
        return {**results, "theme:38:default": theme.to_json()}

    _patch_results(monkeypatch, "MSFT", drop_column)

    themes = _analysis(demo, "MSFT", tab="technik", sub="volumen")["themes"]

    assert [theme["status"] for theme in themes] == ["ok", "ok", "ok", "unavailable"]
    assert themes[-1]["reason"].startswith("n. v.")


@pytest.mark.parametrize(
    ("sub", "numbers"), [("momentum", [31, 32, 33]), ("volatilitaet", [34, 35]), ("volumen", [4, 36, 37, 38])],
)
def test_all_themes_of_the_sub_area_render_for_the_demo_company(demo, tmp_path, sub, numbers):
    """AC3: every theme is available and draws one finite chart per panel."""
    themes = _analysis(demo, "MSFT", tab="technik", sub=sub)["themes"]
    assert [(theme["number"], theme["status"]) for theme in themes] == [(number, "ok") for number in numbers]
    data = tmp_path / "themes.json"
    data.write_text(json.dumps(themes), encoding="utf-8")

    result = _run(
        DOM + f"""
        const {{ readFileSync }} = await import("node:fs");
        const {{ renderTheme }} = await load("theme.js");
        const invalid = (node) => node.tag && (
          Object.values(node.attributes).some((value) => /\\b(?:NaN|Infinity|undefined)\\b/.test(value))
          || node.children.some(invalid)
        );
        console.log(JSON.stringify(JSON.parse(readFileSync({json.dumps(str(data))}, "utf8")).map((theme) => {{
          const card = renderTheme(theme);
          return [all(card, "section").map((panel) => all(panel, "svg").length), Boolean(invalid(card))];
        }})));
        """
    )

    assert result == [[[1] * len(theme["panels"]), False] for theme in themes]
