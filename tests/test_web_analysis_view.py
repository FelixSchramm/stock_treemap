"""Browser tests for the shared analysis controls, navigation, and signal card (#230)."""

import json

import pytest
from test_web_analysis import _analysis, _patch_results
from test_web_shell import _client, _run

from portfolio_dashboard.exploration.charts import TAB_GROUPS, TITLES, compute_theme
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.key_figures_data import KeyFigure, KeyFiguresData
from portfolio_dashboard.exploration.theme_data import ThemeData, Zone
from portfolio_dashboard.web.views.analysis import _key_figures

CATALOG = {
    "available": True,
    "groups": [
        {"key": "depot", "label": "Depot"},
        {"key": "watchlist", "label": "Watchlist"},
        {"key": "standard", "label": "Standardauswahl"},
    ],
    "companies": [
        {"group": group, "key": key, "name": name}
        for group, key, name in [
            ("depot", "A", "Alpha"),
            ("watchlist", "B", "Beta"),
            ("standard", "C", "Gamma"),
            ("standard", "D", "Delta"),
            ("standard", "E", "Epsilon"),
        ]
    ],
    "comparisons": [],
}
HEADER = {
    "company": {"key": "A", "name": "Alpha", "symbol": "A", "currency": "EUR"},
    "key_figures": {"figures": [], "reason": "n. v. – Keine Kennzahlen"},
}
SIGNALS = {
    "available": True, **HEADER, "signals": {"fields": [], "reason": None, "note": "Test"}, "themes": [],
}
HELP = {"usage": {"title": "Bedienung", "body": "So geht es."}, "glossary": [{"title": "Glossar – X", "body": "Wort"}]}


@pytest.fixture(scope="module")
def demo():
    """Provide the analysis API with the bundled synthetic snapshot."""
    return _client()


def _browser(demo, script, *, catalog=CATALOG, payload=SIGNALS, payload_file=None):
    """Run the shell with synthetic API responses and a stub for updating the address."""
    nav = demo.get("/api/analysis/navigation").json()
    data = json.dumps(payload) if payload_file is None else (
        f'JSON.parse((await import("node:fs")).readFileSync({json.dumps(str(payload_file))}, "utf8"))'
    )
    return _run(
        f"""
        const catalog = {json.dumps(catalog)};
        const navigation = {json.dumps(nav)};
        const payload = {data};
        const {{ showRoute }} = await load("shell.js");
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const requests = [];
        const writes = [];
        globalThis.history = {{ replaceState: (_, __, hash) => writes.push(hash) }};
        globalThis.fetch = async (path) => {{
          requests.push(path);
          const body = {{
            "/api/analysis/navigation": navigation,
            "/api/companies": catalog,
            "/api/analysis-help": {json.dumps(HELP)},
            "/api/handbook": {json.dumps(demo.get("/api/handbook").json())},
            "/api/handbook/terms": {json.dumps(demo.get("/api/handbook/terms").json())},
          }}[path] ?? payload;
          return new Response(JSON.stringify(body));
        }};
        const tick = () => new Promise(setImmediate);
        const show = async (hash) => {{ showRoute(hash, tabbar, view); await tick(); }};
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const input = (label) => all(view, "label").find((node) => node.children[0].data === label).children[1];
        const selected = (label) => all(input(label), "option").find((option) => "selected" in option.attributes)
          .attributes.value;
        const set = (label, value) => input(label).listeners.change({{ target: {{ value }} }});
        const area = (name) => all(view, "nav").flatMap((node) => all(node, "a"))
          .find((link) => text(link) === name).attributes.href;
        const tab = (name) => tabbar.children.find((link) => text(link) === name).attributes.href;
        {script}
        """
    )


def test_trend_area_draws_stored_smas_zones_and_crosses(demo, monkeypatch, tmp_path):
    """AC3: the Trend route draws the stored curves, both zone colors and the stored crosses."""
    def add_resistance(results):
        """Add a synthetic resistance to the demo theme, which only has supports."""
        key = "theme:30:default"
        theme = ThemeData.from_json(results[key])
        top = theme.panels[0].series[0].y[-1]
        theme.panels[0].overlays.append(Zone(top + 10, top + 12, "Widerstand", "down", line_width=1.5))
        return {**results, key: theme.to_json()}

    _patch_results(monkeypatch, "MSFT", add_resistance)
    payload = _analysis(demo, "MSFT", tab="technik", sub="trend-marken", months=36)
    payload_file = tmp_path / "trend.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    result = _browser(
        demo,
        """
        document.createElement("div").constructor.prototype.clientWidth = 350;
        globalThis.ResizeObserver = class {
          constructor(draw) { this.draw = draw; }
          observe() { this.draw(); }
        };
        await show("#/technik/trend-marken?c=MSFT&months=36");
        const chart = all(all(view, "article")[0], "svg")[0];
        const zones = all(chart, "rect").filter(({ attributes }) => attributes.class === "zone");
        const crosses = all(chart, "path").filter(({ attributes }) => attributes.class === "marker");
        set("Zeitraum", "12");
        await tick();
        console.log(JSON.stringify({
          lines: all(chart, "polyline").map(({ attributes }) => attributes.style),
          legend: all(view, "li").map(text),
          zones: zones.map(({ attributes }) => [attributes.style, attributes.stroke ?? null]),
          crosses: crosses.map(text), requests: requests.filter((path) => path.startsWith("/api/analysis/MSFT")),
        }));
        """,
        catalog=demo.get("/api/companies").json(),
        payload_file=payload_file,
    )
    panel = payload["themes"][0]["panels"][0]
    assert result["legend"] == ["Schlusskurs", "SMA20", "SMA50", "SMA200"]
    assert result["lines"] == [
        "stroke: var(--neutral-ink)", "stroke: var(--categorical-2)",
        "stroke: var(--categorical-7)", "stroke: var(--categorical-3)",
    ]
    assert len(result["zones"]) == sum(overlay["kind"] == "zone" for overlay in panel["overlays"])
    assert any("var(--finance-up)" in style for style, _ in result["zones"])
    assert any("var(--finance-down)" in style and stroke == "var(--finance-down)" for style, stroke in result["zones"])
    assert result["crosses"] == [
        item["label"] for item in panel["overlays"] if item["kind"] == "marker"
    ]
    assert set(result["crosses"]) == {"Golden Cross", "Death Cross"}
    assert result["requests"] == [
        f"/api/analysis/MSFT?tab=technik&sub=trend-marken&currency=EUR&total=true&months={months}&compare=ORCL%2C9988.HK%2CSAP.DE"
        for months in [36, 12]
    ]


def _cards(demo, tmp_path, company, sub, *, tab="fundamental"):
    """Open a themed sub-area with the demo answer of a company and read its theme cards."""
    payload = _analysis(demo, company, tab=tab, sub=sub)
    payload_file = tmp_path / f"{tab}.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    cards = _browser(
        demo,
        f"""
        document.createElement("div").constructor.prototype.clientWidth = 350;
        globalThis.ResizeObserver = class {{
          constructor(draw) {{ this.draw = draw; }}
          observe() {{ this.draw(); }}
        }};
        await show("#/{tab}/{sub}?c={company}");
        const isHint = ({{ attributes }}) => attributes.href.startsWith("#/handbuch/");
        console.log(JSON.stringify(all(view, "article").map((card) => ({{
          title: text(all(card, "h2")[0]),
          panels: all(card, "section").map((panel) => all(panel, "svg").length + all(panel, "table").length),
          notices: all(card, "p").filter((node) => node.attributes.class === "notice").map(text),
          columns: all(card, "th").filter((node) => node.attributes.scope === "col").map(text),
          links: all(card, "a").filter((link) => !isHint(link))
            .map(({{ attributes }}) => [attributes.href, attributes.target, attributes.rel]),
          handbook: all(card, "a").filter(isHint).map(({{ attributes }}) => attributes.href),
          marked: all(all(card, "h2")[0], "button").length,
        }}))));
        """,
        catalog=demo.get("/api/companies").json(),
        payload_file=payload_file,
    )
    return payload["themes"], cards


@pytest.mark.parametrize(("sub", "area"), [
    ("geschaeft", "Geschäft"),
    ("kapital-bilanz", "Kapital & Bilanz"),
    ("bewertung", "Bewertung"),
    ("meldungen", "Meldungen"),
])
def test_fundamental_sub_areas_draw_every_theme_of_the_demo_company(demo, tmp_path, sub, area):
    """#234 AC1: each theme has its card with a drawing per panel, or the stored reason."""
    themes, cards = _cards(demo, tmp_path, "MSFT", sub)

    assert [card["title"] for card in cards] == [TITLES[number] for number in TAB_GROUPS["Fundamental"][area]]
    for theme, card in zip(themes, cards, strict=True):
        if theme["number"] == 28:  # The only theme without a source; any other must be drawn.
            assert (card["panels"], card["notices"]) == ([], [theme["reason"]])
        else:
            assert theme["panels"] and card["panels"] == [1] * len(theme["panels"]), card["title"]
            assert card["notices"] == []


def test_filings_table_opens_documents_in_a_new_tab_without_row_numbers(demo, tmp_path):
    """#234 scope: the SEC table has the columns of Streamlit and links with ``rel=noopener``."""
    _, [card] = _cards(demo, tmp_path, "MSFT", "meldungen")

    assert card["columns"] == ["Datum", "Formular", "Items", "Bezeichnung", "Kritisch", "Link"]
    assert card["links"] == [
        [f"https://example.invalid/sec/{name}.htm", "_blank", "noopener"]
        for name in ("fuehrungswechsel", "quartalsbericht")
    ]
    # #403: the mark on the heading replaces the link below it.
    assert (card["marked"], card["handbook"]) == (1, [])


def test_filings_of_a_non_us_company_show_the_stored_reason(demo, tmp_path):
    """#234 AC2: SEC filings are not connected for a company outside the US."""
    _, cards = _cards(demo, tmp_path, "SAP.DE", "meldungen")

    assert cards == [{
        "title": "Meldungen (SEC)", "panels": [], "columns": [], "links": [], "handbook": [], "marked": 1,
        "notices": ["Noch nicht angebunden (edgar_us_only)."],
    }]


@pytest.mark.parametrize(("sub", "area"), [
    ("analysten", "Analysten"),
    ("ergebnisse-erwartungen", "Ergebnisse & Erwartungen"),
    ("eigentuemer-insider", "Eigentümer & Insider"),
    ("optionen", "Optionen"),
])
def test_sentiment_sub_areas_draw_every_theme_of_the_demo_company(demo, tmp_path, sub, area):
    """#235 AC1: each theme has its card with a drawing per panel."""
    themes, cards = _cards(demo, tmp_path, "MSFT", sub, tab="sentiment")

    assert [card["title"] for card in cards] == [TITLES[number] for number in TAB_GROUPS["Sentiment"][area]]
    for theme, card in zip(themes, cards, strict=True):
        assert theme["panels"] and card["panels"] == [1] * len(theme["panels"]), card["title"]
        assert card["notices"] == []


def test_company_without_options_shows_the_stored_reason(demo, monkeypatch, tmp_path):
    """#235 AC2: theme 19 computed without any option chain keeps its reason on the card."""
    stored = compute_theme(19, {**demo_bundle(), "options": {}})
    _patch_results(monkeypatch, "MSFT", lambda results: {**results, "theme:19:default": stored.to_json()})

    _, cards = _cards(demo, tmp_path, "MSFT", "optionen", tab="sentiment")

    assert cards == [{
        "title": "Optionsvolatilität", "panels": [], "columns": [], "links": [], "handbook": [], "marked": 1,
        "notices": ["Keine Optionsquotes erfüllen die Qualitätsfilter."],
    }]


def test_company_and_controls_follow_tabs_and_each_tab_remembers_its_area(demo):
    """AC1: changes affect tab and sub-area links, including after leaving analysis."""
    result = _browser(
        demo,
        """
        await show("#/technik");
        set("Unternehmen", "B");
        await show(area("Rendite & Risiko"));
        set("Vergleich 1", "C");
        set("Renditebasis", "false");
        set("Zeitraum", "36");
        set("Währung", "USD");
        await show(area("Volumen"));
        await show(tab("Sentiment"));
        const sentiment = selected("Unternehmen");
        await show(area("Optionen"));
        await show("#/handbuch/trend");
        const technique = tab("Technik");
        await show(technique);
        console.log(JSON.stringify({ sentiment, writes, technique, sentimentTab: tab("Sentiment") }));
        """,
    )

    query = "c=B&cur=USD&total=false&months=36&compare=C"
    assert result["sentiment"] == "B"
    assert result["writes"][:2] == ["#/technik/signale?c=A&compare=", "#/technik/signale?c=B&compare="]
    assert f"#/technik/rendite-risiko?{query}" in result["writes"]
    assert result["technique"] == f"#/technik/volumen?{query}"
    assert result["sentimentTab"] == f"#/sentiment/optionen?{query}"


@pytest.mark.parametrize("sub", ["momentum", "volatilitaet", "volumen", "rendite-risiko"])
def test_technik_sub_areas_load_their_themes(demo, sub):
    """Every theme sub-area of Technik asks for its themes (#232, #233)."""
    result = _browser(
        demo,
        f"""
        await show("#/technik/{sub}?c=A&compare=B,C");
        console.log(JSON.stringify({{
          requests: requests.filter((path) => path.startsWith("/api/analysis/A")), text: text(view),
        }}));
        """,
        payload={"available": False, "message": "Antwort der API"},
    )

    assert "Antwort der API" in result["text"]
    assert [request.partition("&compare=")[2] for request in result["requests"]] == ["B%2CC"]


def test_fresh_route_restores_company_and_currency(demo):
    """AC2: the initial render reads the fragment and sends the restored controls to the API."""
    result = _browser(
        demo,
        """
        await show("#/technik/momentum?c=B&cur=USD&compare=");
        console.log(JSON.stringify({
          selected: [selected("Unternehmen"), selected("Währung")],
          requests: requests.filter((path) => path.startsWith("/api/analysis/B?")),
          writes,
        }));
        """,
    )

    assert result == {
        "selected": ["B", "USD"],
        "requests": ["/api/analysis/B?tab=technik&sub=momentum&currency=USD&total=true&months=12&compare="],
        "writes": [],
    }


def test_default_company_is_kept_in_the_address_and_tab_links(demo):
    """The selected company survives a catalogue change after visiting the default route."""
    result = _browser(
        demo,
        """
        await show("#/technik");
        const address = writes.at(-1);
        const sentiment = tab("Sentiment");
        catalog.companies.reverse();
        await show(sentiment);
        console.log(JSON.stringify({ address, sentiment, company: selected("Unternehmen") }));
        """,
    )

    assert result == {
        "address": "#/technik/signale?c=A&compare=", "sentiment": "#/sentiment?c=A&compare=", "company": "A",
    }


def test_late_catalogue_does_not_update_the_route_that_replaced_it(demo):
    """Resolving the default company cannot rewrite a newer route or start a stale signal request."""
    result = _browser(
        demo,
        """
        const fetch = globalThis.fetch;
        let releaseCatalogue;
        globalThis.fetch = async (path) => {
          if (path === "/api/companies") {
            await new Promise((resolve) => { releaseCatalogue = resolve; });
          }
          return fetch(path);
        };
        await show("#/technik");
        await show("#/handbuch/trend");
        releaseCatalogue();
        await tick();
        await show("#/handbuch/trend");
        console.log(JSON.stringify({ writes, requests, technique: tab("Technik") }));
        """,
    )

    assert result == {
        "writes": [],
        # The handbook loads its text; no signal request follows the late catalogue.
        "requests": ["/api/analysis/navigation", "/api/handbook", "/api/companies", "/api/handbook"],
        "technique": "#/technik",
    }


def test_query_parser_defaults_invalid_parameters_and_caps_unique_peers():
    """Malformed controls fall back, and duplicate, empty and own comparison keys are skipped."""
    result = _run(
        """
        const { parseRoute } = await load("router.js");
        const { readAnalysisChoice, analysisHash } = await load("analysis-state.js");
        const route = parseRoute("#/technik/signale?c=A%26B&cur=CHF&total=1&months=constructor&compare=A%26B,,C,C,D,E,F");
        const choice = readAnalysisChoice(route.query);
        console.log(JSON.stringify({ choice, hash: analysisHash(route.tab.id, route.sub, choice) }));
        """
    )
    assert result == {
        "choice": {"company": "A&B", "compare": ["C", "D", "E"], "currency": "EUR", "total": "true", "months": "12"},
        "hash": "#/technik/signale?c=A%26B&compare=C%2CD%2CE",
    }


def test_grouped_search_and_three_distinct_comparisons(demo):
    """Search matches name and key, and peer options exclude the primary and the other peers."""
    result = _browser(
        demo,
        """
        await show("#/technik/rendite-risiko");
        const grouped = () => all(input("Unternehmen"), "optgroup").map((group) => group.attributes.label);
        const keys = (label) => all(input(label), "option").map((option) => option.attributes.value);
        const search = (value) => input("Suche").listeners.input({ target: { value } });
        const groups = grouped();
        search(" gAm ");
        const byName = keys("Unternehmen");
        search("d");
        const byKey = keys("Unternehmen");
        search("fehlt");
        const empty = text(all(view, "p").find((node) => node.attributes.role === "status"));
        search("");
        set("Vergleich 1", "B");
        set("Vergleich 2", "C");
        set("Vergleich 3", "D");
        const available = keys("Vergleich 1");
        const three = writes.at(-1);
        set("Unternehmen", "C");
        const removedOwn = selected("Vergleich 2");
        set("Vergleich 1", "");
        console.log(JSON.stringify({ groups, byName, byKey, empty, available, three, removedOwn, last: writes.at(-1) }));
        """,
    )

    assert result == {
        "groups": ["Depot", "Watchlist", "Standardauswahl"],
        "byName": ["A", "C"],
        "byKey": ["A", "D"],
        "empty": "Keine Unternehmen gefunden.",
        "available": ["", "B", "E"],
        "three": "#/technik/rendite-risiko?c=A&compare=B%2CC%2CD",
        "removedOwn": "",
        "last": "#/technik/rendite-risiko?c=C&compare=D",
    }


def test_signal_card_renders_all_payload_fields_in_order(demo):
    """AC3: each stored label, value, detail and reason reaches the UI; a label with a term is a mark."""
    payload = _analysis(demo, "MSFT", tab="technik", sub="signale")
    result = _browser(
        demo,
        """
        await show("#/technik/signale");
        const card = all(view, "section").at(-1);
        const tiles = all(card, "div").filter((node) => node.attributes.class === "kpi");
        const fields = tiles.map((tile) => {
          const [label, value, ...rest] = tile.children;
          return {
            label: text(label),
            display: text(value),
            marked: value.children[0].tag === "button",
            detail: rest.length ? text(rest[0]) : null,
            term: label.children[0].tag === "button",
            links: all(tile, "a").length,
          };
        });
        console.log(JSON.stringify({ fields, paragraphs: all(view, "p").map(text) }));
        """,
        payload=payload,
    )

    card = payload["signals"]
    assert any(field.get("reason") for field in card["fields"])
    assert result["fields"] == [
        {
            "label": field["label"],
            "display": field["display"],
            # A text that names its reason itself has no mark (#402 AC4).
            "marked": bool(field.get("reason")) and field["reason"] not in field["display"],
            "detail": field["detail"],
            # The line "Im Handbuch: …" is gone; the label leads there instead.
            "term": "term" in field,
            "links": 0,
        }
        for field in card["fields"]
    ]
    assert card["note"] in result["paragraphs"]


def test_unavailable_signals_and_unknown_company_show_reasons(demo):
    """An incomplete snapshot shows the reason, including for a company removed from the catalogue."""
    result = _browser(
        demo,
        """
        await show("#/technik/signale");
        const missing = all(view, "p").map(text);
        await show("#/technik/signale?c=ALT");
        console.log(JSON.stringify({
          missing, unknown: all(view, "p").map(text), option: selected("Unternehmen"), requests,
        }));
        """,
        payload={**SIGNALS, "signals": {"fields": [], "reason": "n. v. – Testgrund", "note": ""}},
    )

    assert "n. v. – Testgrund" in result["missing"]
    assert "Dieses Unternehmen ist im Snapshot nicht verfügbar." in result["unknown"]
    assert result["option"] == "ALT"
    assert not any(path.startswith("/api/analysis/ALT?") for path in result["requests"])


def test_slow_signal_answer_cannot_replace_the_latest_company(demo):
    """The newer choice remains visible when an older request completes after it."""
    result = _browser(
        demo,
        """
        const fetch = globalThis.fetch;
        let pending;
        globalThis.fetch = async (path) => {
          if (path.startsWith("/api/analysis/A?")) {
            return new Promise((resolve) => { pending = resolve; });
          }
          return fetch(path);
        };
        await show("#/technik/signale");
        set("Unternehmen", "B");
        await tick();
        pending(new Response(JSON.stringify({ available: false, message: "Veraltet" })));
        await tick();
        console.log(JSON.stringify(all(view, "p").map(text)));
        """,
        payload={"available": False, "message": "Neue Meldung"},
    )

    assert "Neue Meldung" in result
    assert "Veraltet" not in result


@pytest.mark.parametrize("endpoint", ["/api/companies", "/api/analysis/A?"])
def test_analysis_fetch_failure_shows_the_client_message(demo, endpoint):
    """A failed catalogue or signal request replaces the loading text with a reason."""
    messages = _browser(
        demo,
        f"""
        const fetch = globalThis.fetch;
        globalThis.fetch = async (path) => {{
          if (path.startsWith({json.dumps(endpoint)})) return new Response(null, {{ status: 503 }});
          return fetch(path);
        }};
        await show("#/technik/signale");
        console.log(JSON.stringify(all(view, "p").map(text)));
        """,
    )

    assert "Der Server meldet einen Fehler (HTTP 503)." in messages


def test_company_header_shows_every_stored_key_figure_above_the_themes(demo):
    """#330: heading, listing and tiles; the label is a mark with and without a value (#401 AC4)."""
    payload = _analysis(demo, "MSFT", tab="fundamental", sub="bewertung")
    payload["themes"] = []
    figures = payload["key_figures"]["figures"]
    figures[2] = {
        **figures[2], "display": "n. v.", "tone": "na", "reason": "EPS fehlt", "help": "EPS fehlt",
        "delta": None, "chart": [],
    }
    result = _browser(
        demo,
        """
        await show("#/fundamental/bewertung?c=A");
        const section = all(view, "section")[0];
        console.log(JSON.stringify({
          heading: [text(all(section, "h2")[0]), text(all(section, "p")[0])],
          tiles: all(section, "div").filter((node) => node.attributes.class === "kpi").map((tile) => ({
            text: text(tile), lines: all(tile, "polyline").length, bars: all(tile, "rect").length,
            marks: all(tile, "button").length,
            folded: all(tile, "details").length + all(tile, "summary").length,
          })),
        }));
        """,
        payload=payload,
    )

    assert result["heading"] == ["Microsoft", "Fundamental · MSFT · USD"]
    assert [tile["text"] for tile in result["tiles"]] == [
        f"{figure['label']}{figure['display']}{figure['delta']['display'] if figure['delta'] else ''}"
        for figure in figures
    ]
    assert [tile["marks"] for tile in result["tiles"]] == [1 + bool(figure.get("reason")) for figure in figures]
    assert [tile["folded"] for tile in result["tiles"]] == [0] * len(figures)
    assert [(tile["lines"], tile["bars"]) for tile in result["tiles"]] == [
        (0, 0) if not figure["chart"] else (0, len(figure["chart"])) if figure["chart_type"] == "bar" else (1, 0)
        for figure in figures
    ]


def test_a_tap_explains_a_figure_and_a_gap_names_only_its_reason(demo):
    """#401 AC1, AC2, AC5: ROIC and a KGV without value explain themselves; the handbook keeps the company."""
    payload = _analysis(demo, "MSFT", tab="technik", sub="signale")
    payload["key_figures"] = _key_figures(KeyFiguresData((
        KeyFigure("KGV", help="Kurs / EPS. Stand 30.06.2026: Verlust.", reason="Stand 30.06.2026: Verlust."),
        KeyFigure("ROIC", "12,0 %", help="NOPAT / Kapital. Stand 30.06.2026."),
    )))
    result = _browser(
        demo,
        """
        globalThis.innerHeight = 844;
        await show("#/technik/signale?c=B&compare=");
        const tap = async (name) => {
          const mark = all(view, "button").find((node) => text(node) === name);
          mark.listeners.click({ preventDefault() {}, detail: 1 });
          await tick();
          const field = document.body.children.find((node) => node.attributes.id === "term-field");
          const seen = { text: field.children.map(text), links: all(field, "a").map((a) => a.attributes.href) };
          mark.listeners.click({ preventDefault() {}, detail: 1 });
          return seen;
        };
        const fields = { roic: await tap("ROIC"), kgv: await tap("KGV"), gap: await tap("n. v.") };
        await show(fields.roic.links[0]);
        const back = all(view, "a").filter((a) => text(a).startsWith("Zurück zu"));
        console.log(JSON.stringify({ ...fields, back: back.map((a) => [text(a), a.attributes.href]) }));
        """,
        payload=payload,
    )

    title, explanation, detail, link = result["roic"]["text"]
    assert (title, detail, link) == ("ROIC", "Stand 30.06.2026", "Mehr im Handbuch")
    assert "Gewinn eine Firma" in explanation and "Hohe Werte" in explanation
    assert result["roic"]["links"] == ["#/handbuch/roic"]
    assert result["kgv"]["text"][0] == "KGV" and "Kurs geteilt durch den Gewinn" in result["kgv"]["text"][1]
    assert result["gap"] == {"text": ["Warum „n. v.“?", "Stand 30.06.2026: Verlust."], "links": []}
    assert result["back"] == [["Zurück zu Technik", "#/technik/signale?c=B&compare="]]


def test_missing_key_figures_name_their_reason(demo):
    """#330: without tiles the stored reason stands in their place."""
    texts = _browser(
        demo, 'await show("#/technik/signale?c=A"); console.log(JSON.stringify(all(view, "p").map(text)));'
    )

    assert "n. v. – Keine Kennzahlen" in texts


def test_first_visit_compares_with_the_default_companies_and_a_link_keeps_its_own(demo):
    """#335: the defaults of Streamlit without the company itself; an explicit choice, even none, stays."""
    result = _browser(
        demo,
        """
        const compared = () => requests.findLast((path) => path.startsWith("/api/analysis/A?")).split("compare=")[1];
        const seen = [];
        for (const query of ["c=A", "c=A&compare=E", "c=A&compare="]) {
          await show("#/technik/rendite-risiko?" + query);
          seen.push([compared(), writes.at(-1) ?? null]);
        }
        console.log(JSON.stringify(seen));
        """,
        catalog={**CATALOG, "comparisons": ["A", "B", "C", "D"]},
    )

    address = "#/technik/rendite-risiko?c=A&compare=B%2CC%2CD"
    assert result == [["B%2CC%2CD", address], ["E", address], ["", address]]


@pytest.mark.parametrize(("route", "labels"), [
    ("technik/signale", []),
    ("technik/trend-marken", ["Zeitraum"]),
    ("technik/momentum", ["Währung", "Renditebasis", "Zeitraum"]),
    ("technik/rendite-risiko", [
        "Vergleich 1", "Vergleich 2", "Vergleich 3", "Währung", "Renditebasis", "Zeitraum",
    ]),
    ("fundamental/meldungen", []),
])
def test_only_controls_with_an_effect_are_shown(demo, route, labels):
    """#335: search and company are always there, the others where a theme reacts to them."""
    shown = _browser(
        demo,
        f"""
        await show("#/{route}?c=A");
        console.log(JSON.stringify(all(view, "label").map((label) => label.children[0].data)));
        """,
    )

    assert shown == ["Suche", "Unternehmen", *labels]


@pytest.mark.parametrize(("sub", "titles"), [
    ("signale", ["Glossar – X"]), ("momentum", ["Bedienung", "Glossar – X"]),
])
def test_help_follows_the_content_and_its_failure_leaves_the_analysis(demo, sub, titles):
    """#335: usage notes stand below theme cards only; without the help the rest still works."""
    result = _browser(
        demo,
        f"""
        const help = () => all(view, "details").filter((node) => node.attributes.class === "data-status help")
          .map((node) => text(node.children[0]));
        await show("#/technik/{sub}?c=A");
        const titles = help();
        const fetch = globalThis.fetch;
        globalThis.fetch = async (path) => (
          path === "/api/analysis-help" ? new Response(null, {{ status: 503 }}) : fetch(path)
        );
        await show("#/technik/{sub}?c=A");
        console.log(JSON.stringify({{ titles, after: help(), text: text(view) }}));
        """,
    )

    assert result["titles"] == titles
    assert result["after"] == []
    assert "Alpha" in result["text"]
    assert "Glossar nicht geladen: Der Server meldet einen Fehler (HTTP 503)." in result["text"]


def test_glossary_stays_without_a_company_catalogue(demo):
    """As in Streamlit, a snapshot without companies still explains the terms."""
    texts = _browser(
        demo,
        'await show("#/technik/momentum"); console.log(JSON.stringify(all(view, "summary").map(text)));',
        catalog={"available": False, "message": "Keine Daten"},
    )

    assert texts == ["Glossar – X"]


def test_more_in_the_handbook_leads_back_to_the_same_company_and_area(demo, tmp_path):
    """#403 AC6: the link in the field of a theme card keeps the choice behind «Zurück zu …»."""
    payload_file = tmp_path / "momentum.json"
    payload_file.write_text(json.dumps(_analysis(demo, "MSFT", tab="technik", sub="momentum")), encoding="utf-8")

    result = _browser(
        demo,
        """
        globalThis.innerHeight = 844;
        document.createElement("div").constructor.prototype.clientWidth = 350;
        globalThis.ResizeObserver = class { observe() {} };
        await show("#/technik/momentum?c=B&compare=");
        const [mark] = all(all(all(view, "article")[0], "h2")[0], "button");
        mark.listeners.click({ preventDefault() {}, detail: 1 });
        await tick();
        const field = document.body.children.find((node) => node.attributes.id === "term-field");
        const more = all(field, "a")[0].attributes.href;
        await show(more);
        const [back] = all(view, "a").filter((link) => text(link).startsWith("Zurück"));
        await show(back.attributes.href);
        console.log(JSON.stringify({
          more, back: [text(back), back.attributes.href], company: selected("Unternehmen"),
          areas: all(view, "a").filter((link) => link.attributes["aria-current"]).map(text),
        }));
        """,
        payload_file=payload_file,
    )

    assert result == {
        "more": "#/handbuch/rsi", "back": ["Zurück zu Technik", "#/technik/momentum?c=B&compare="],
        "company": "B", "areas": ["Momentum"],
    }
