"""Browser tests for candles, the volume profile (#232), the heatmap, the waterfall (#233) and their themes."""

import json

import pytest
from test_web_analysis import RISK, _analysis, _patch_results, _themes
from test_web_shell import _client, _run
from test_web_theme import DOM

from portfolio_dashboard.exploration.theme_data import (
    HBarData,
    HeatmapData,
    HLine,
    PanelData,
    SeriesData,
    ThemeData,
    WaterfallStep,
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
    ("sub", "numbers"), [
        ("momentum", [31, 32, 33]), ("volatilitaet", [34, 35]), ("volumen", [4, 36, 37, 38]),
        ("rendite-risiko", [1, 5, 6, 7, 8, 13]),
    ],
)
def test_all_themes_of_the_sub_area_render_for_the_demo_company(demo, tmp_path, sub, numbers):
    """Every theme is available and draws one finite chart per panel; a table panel draws none."""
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

    assert result == [[[int(panel["kind"] != "table") for panel in theme["panels"]], False] for theme in themes]


def _matrix_panel(y=("Alpha (A)", "Beta (B)"), x=("01/2026", "02/2026", "03/2026"), **changes):
    """Build a synthetic heatmap whose values reach beyond an asymmetric range."""
    z = [[-30.0, -5.0, 0.0], [10.0, 30.0, None]]
    fields = {
        "x": list(x), "y": list(y), "z": z,
        "text": [["-30.0%", "-5.0%", "+0.0%"], ["+10.0%", "+30.0%", "n. v."]],
        "zmin": -10.0, "zmax": 20.0, "zmid": 0.0, "colorbar_title": "Rendite %", "colorbar_suffix": "%",
    } | changes
    data = HeatmapData(**fields)
    return PanelData(
        "heatmap", "Monate", x_type="category", labels=data.y, columns=data.x,
        column_types=["number"] * len(data.x), rows=data.z, heatmap=data,
    )


def _heatmap(view, width, script):
    """Draw the heatmap of a theme at one width with the kit and inspect its parts."""
    panel = view["panels"][0] | {"texts": view["panel_views"][0]["heatmap"], "label": "Monate"}
    return _run(
        DOM + f"""
        const {{ render }} = await load("../kit/heatmap.js");
        const card = document.createElement("div");
        card.append(...render({json.dumps(panel)}, {width}));
        const [chart] = all(card, "svg");
        const cells = all(chart, "g");
        const fills = () => cells.map((cell) => all(cell, "rect")[0].attributes.style);
        const texts = () => cells.map((cell) => text(all(cell, "text")[0]));
        const heads = () => chart.children.filter((node) => node.tag === "text").map(text);
        const paragraphs = () => all(card, "p").map(text);
        const readout = () => paragraphs()[0];
        {script}
        """
    )


def test_heatmap_shows_the_stored_texts_and_saturates_at_the_stored_range():
    """AC1: stored texts in the cells, end colours beyond ``zmin``/``zmax``, grey at ``zmid`` and in gaps."""
    result = _heatmap(
        _view(_matrix_panel()), 350,
        """
        console.log(JSON.stringify({
          texts: texts(), fills: fills(), heads: heads(),
          legend: all(card, "span").map(text), svgs: all(card, "svg").length,
        }));
        """,
    )

    mixed = "fill: color-mix(in srgb, var(--diverging-returns-{}) {}%, var(--diverging-returns-5))"
    assert result == {
        "texts": ["-30.0%", "-5.0%", "+0.0%", "+10.0%", "+30.0%", "n. v."],
        "fills": [
            mixed.format(1, 100), mixed.format(1, 50), mixed.format(9, 0),
            mixed.format(9, 50), mixed.format(9, 100), "fill: var(--diverging-missing)",
        ],
        "heads": ["01/2026", "02/2026", "03/2026", "Alpha (A)", "Beta (B)"],
        "legend": ["Rendite %", "-10%", "", "+20%"],  # the empty span is the colour gradient
        "svgs": 1,
    }


def test_heatmap_cells_are_read_by_tap_and_arrow_keys():
    """One cell at a time is marked and said; the keys stop at the edges and a gap names its reason."""
    result = _heatmap(
        _view(_matrix_panel()), 350,
        """
        let prevented = 0;
        const key = (name) => chart.listeners.keydown({ key: name, preventDefault: () => { prevented += 1; } });
        const marked = () => cells.flatMap((cell, i) => "data-selected" in cell.attributes ? [i] : []);
        const steps = [[readout(), marked()]];
        const note = () => steps.push([readout(), marked()]);
        key("ArrowDown"); note();
        key("ArrowDown"); key("ArrowRight"); key("ArrowLeft"); note();
        key("ArrowUp"); key("ArrowUp"); note();
        cells[3].listeners.pointerdown(); note();
        cells[0].listeners.pointerenter(); note();
        key("Tab");
        console.log(JSON.stringify({ steps, prevented }));
        """,
    )

    gap = "Beta (B) · 03/2026 · n. v. (Kein Wert in den gespeicherten Paneldaten.)"
    assert result == {
        "prevented": 6,
        "steps": [
            ["Alpha (A) · 03/2026 · 0,00%", []],
            [gap, [5]],
            ["Beta (B) · 02/2026 · +30,00%", [4]],
            ["Alpha (A) · 02/2026 · -5,00%", [1]],
            ["Beta (B) · 01/2026 · +10,00%", [3]],
            ["Alpha (A) · 01/2026 · -30,00%", [0]],
        ],
    }


def test_narrow_heatmap_swaps_months_and_companies():
    """Twelve months do not fit a phone: they become the rows, and every text stays readable."""
    months = [f"{month:02d}/2026" for month in range(1, 13)]
    names = ["Alpha (A)", "Beta (B)"]
    z = [[float(month) for month in range(12)], [-float(month) for month in range(12)]]
    text = [[f"{value:+.1f}%" for value in row] for row in z]
    view = _view(_matrix_panel(y=names, x=months, z=z, text=text))
    script = 'console.log(JSON.stringify({ heads: heads(), texts: texts(), readout: readout() }));'

    narrow, wide = _heatmap(view, 350, script), _heatmap(view, 1000, script)

    assert wide["heads"] == months + names
    assert wide["texts"] == text[0] + text[1]
    assert narrow["heads"] == names + months
    assert narrow["texts"] == [value for pair in zip(*text, strict=True) for value in pair]
    # Both open on the newest month of the first company.
    assert narrow["readout"] == wide["readout"] == "Alpha (A) · 12/2026 · +11,00%"


def test_numeric_heatmap_formats_cells_and_names_both_axes():
    """A matrix of numbers (Reverse DCF) uses its stored format and says value, distance and both axes."""
    panel = _matrix_panel(
        y=[8.0, 9.5], x=[0.0, 5.0, 10.0], z=[[-20.34, 17.6, 0.0], [None, 1.0, 2.0]],
        text=[[144.656, 1234.5, 9.0], [None, 1.0, 2.0]], text_format=".0f", value_unit="USD",
        colorbar_title="Abstand %", colorbar_suffix="",
    )
    panel.x_title, panel.y_title = "Wachstum (%)", "Rendite (%)"

    result = _heatmap(
        _view(panel), 350,
        """
        cells[0].listeners.pointerdown();
        console.log(JSON.stringify({ heads: heads(), texts: texts(), paragraphs: paragraphs() }));
        """,
    )

    assert result == {
        "heads": ["0", "5", "10", "8", "9,5"],
        "texts": ["145", "1234", "9", "n. v.", "1", "2"],
        "paragraphs": [
            "Rendite (%): 8 · Wachstum (%): 0 · Wert: 144,66 USD · Abstand: -20,3%",
            "Zeilen: Rendite (%) · Spalten: Wachstum (%)",
        ],
    }


def test_unknown_colour_scale_is_rejected():
    """The kit never guesses the colours of a scale it does not know."""
    view = _view(_matrix_panel())
    view["panels"][0]["heatmap"]["colorscale"] = "anders"

    result = _run(
        DOM + f"""
        const {{ render }} = await load("../kit/heatmap.js");
        try {{
          render({json.dumps(view["panels"][0] | {"texts": view["panel_views"][0]["heatmap"]})}, 350);
        }} catch (error) {{
          console.log(JSON.stringify(error.message));
        }}
        """
    )

    assert result == "Unknown colour scale token: anders"


def test_waterfall_floats_relative_steps_on_the_running_total():
    """Absolute and total bars start at zero, relative bars at the total before them; texts stay as stored."""
    steps = [
        WaterfallStep("Operativer CF", 99.0, "absolute", "99.00"),
        WaterfallStep("Cash-Capex", -33.0, "relative", "-33.00"),
        WaterfallStep("Zinsen", 4.0, "relative", "4.00"),
        WaterfallStep("Free Cashflow", 70.0, "total", "70.00"),
    ]
    panel = PanelData(
        "waterfall", "Überleitung", y_title="Mrd. USD", steps=steps,
        labels=["2026-06-30"], columns=["FCF"], column_types=["number"], rows=[[70.0]],
    )

    result = _draw(
        _view(panel),
        """
        const n = (node, name) => Number(node.attributes[name]);
        const bars = by("rect", "bar");
        const zero = n(all(chart, "text").find((node) => text(node) === "0"), "y");
        const texts = all(chart, "text");
        const above = bars.map((bar) => text(texts.find((node) => (
          n(node, "y") === n(bar, "y") - 4 && n(node, "x") === n(bar, "x") + n(bar, "width") / 2
        ))));
        const names = bars.map((bar) => text(texts.find((node) => (
          node.attributes["text-anchor"] === "middle" && n(node, "y") > zero
          && Math.abs(n(node, "x") - n(bar, "x") - n(bar, "width") / 2) < 0.01
        ))));
        const steps = [readout()];
        chart.listeners.keydown({ key: "ArrowLeft", preventDefault: () => {} });
        steps.push(readout());
        console.log(JSON.stringify({
          fills: bars.map((bar) => bar.attributes.style),
          tops: bars.map((bar) => n(bar, "y")), bottoms: bars.map((bar) => n(bar, "y") + n(bar, "height")),
          zero, above, names, steps,
        }));
        """,
    )

    assert result["fills"] == [
        "fill: var(--categorical-3)", "fill: var(--finance-down)", "fill: var(--finance-up)",
        "fill: var(--categorical-3)",
    ]
    tops, bottoms = result["tops"], result["bottoms"]
    assert [bottoms[0], bottoms[3]] == pytest.approx([result["zero"]] * 2)
    assert tops[1] == pytest.approx(tops[0])  # capex starts at the operating cash flow of 99
    assert bottoms[2] == pytest.approx(bottoms[1])  # the next step starts at 66
    assert tops[3] == pytest.approx(tops[2])  # the total shows 70
    assert result["above"] == ["99.00", "-33.00", "4.00", "70.00"]
    assert result["names"] == ["Operativer CF", "Cash-Capex", "Zinsen", "Free Cashflow"]
    assert result["steps"] == ["Free Cashflow · 70,00 Mrd. USD", "Zinsen · 4,00 Mrd. USD"]


def test_waterfall_draws_no_bar_on_an_unknown_total():
    """A missing step hides what depends on it until an absolute step sets the total again."""
    steps = [
        {"label": name, "value": value, "measure": measure, "text": ""}
        for name, value, measure in [
            ("A", 10, "absolute"), ("B", None, "relative"), ("C", 2, "relative"), ("D", 12, "total"),
            ("E", 5, "absolute"), ("F", -8, "relative"), ("G", 0, "total"),
        ]
    ]

    bars = _run(
        DOM + f"""
        const {{ waterfallSeries }} = await load("../kit/waterfall.js");
        console.log(JSON.stringify(waterfallSeries({json.dumps(steps)})[0].bars
          .map((bar) => bar && [bar.base, bar.end])));
        """
    )

    assert bars == [[0, 10], None, None, None, [0, 5], [5, -3], [0, -3]]


def test_monthly_returns_of_the_demo_show_the_stored_texts(demo):
    """AC1: theme 6 of the demo snapshot with two peers shows every stored text once."""
    theme = _themes(_analysis(demo, **RISK, compare="ORCL,SAP.DE"))[6]
    stored_texts = theme["panels"][0]["heatmap"]["text"]

    result = _draw(theme, 'console.log(JSON.stringify(all(chart, "g").map(text)));')

    # At phone width the months are the rows, so the stored matrix reads column by column.
    assert result == [value for column in zip(*stored_texts, strict=True) for value in column]


def test_indexed_prices_of_two_peers_are_three_lines_from_100(demo):
    """AC2: theme 5 draws one line per company, and all of them start at 100."""
    theme = _themes(_analysis(demo, **RISK, compare="ORCL,SAP.DE"))[5]

    result = _draw(
        theme,
        """
        const starts = by("polyline", "series").map((line) => line.attributes.points.split(" ")[0]);
        chart.listeners.pointerdown({
          clientX: 0, clientY: 0, currentTarget: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
        });
        console.log(JSON.stringify({ starts, readout: readout() }));
        """,
    )

    assert len(result["starts"]) == 3
    assert len(set(result["starts"])) == 1
    assert result["readout"].count("100,00 Start = 100") == 3


@pytest.mark.parametrize(
    ("compare", "names"),
    [
        ("ORCL", ["Microsoft (MSFT)", "Oracle (ORCL)"]),
        ("ORCL,SAP.DE", ["Microsoft (MSFT)", "Oracle (ORCL)", "SAP (SAP.DE)"]),
    ],
)
def test_risk_table_lists_one_row_per_chosen_company(demo, compare, names):
    """AC3: theme 8 has one row for the company and each comparison company."""
    theme = _themes(_analysis(demo, **RISK, compare=compare))[8]

    result = _run(
        DOM + f"""
        const {{ renderTheme }} = await load("theme.js");
        const card = renderTheme({json.dumps(theme)});
        const [body] = all(card, "tbody");
        console.log(JSON.stringify(body.children.map((row) => text(row.children[0]))));
        """
    )

    assert result == names


@pytest.mark.parametrize("owner", ["Synthetic Fund", "EXAMPLE FUND"])  # capitals are wider than digits
def test_long_category_names_do_not_print_over_each_other(owner):
    """#235: a name that would overlap its neighbour is left out; the readout still says every one."""
    names = [f"{owner} {letter}" for letter in "ABC"]
    result = _draw(
        _view(PanelData(
            "bar", "Anteile", unit="%", x_type="category", series=[SeriesData("Anteil", names, [6, 4, 3])],
        )),
        f"""
        const names = {json.dumps(names)};
        const axis = all(chart, "text").map(text).filter((label) => names.includes(label));
        const said = [];
        for (let step = 0; step < 3; step += 1) {{
          chart.listeners.keydown({{ key: step ? "ArrowLeft" : "ArrowRight", preventDefault() {{}} }});
          said.push(readout());
        }}
        console.log(JSON.stringify({{ axis, said }}));
        """,
    )

    assert result["axis"] == [names[0], names[2]]
    assert [line.split(" · ")[0] for line in result["said"]] == names[::-1]
