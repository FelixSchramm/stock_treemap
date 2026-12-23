"""Browser tests for the shared analysis controls, navigation, and signal card (#230)."""

import json

import pytest
from test_web_analysis import _analysis, _patch_results
from test_web_shell import _client, _run

from portfolio_dashboard.exploration.theme_data import ThemeData, Zone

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
}
SIGNALS = {"available": True, "signals": {"fields": [], "reason": None, "note": "Test"}, "themes": []}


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
        const chart = all(view, "svg")[0];
        const zones = all(chart, "rect").filter(({ attributes }) => attributes.class === "zone");
        const crosses = all(chart, "path").filter(({ attributes }) => attributes.class === "marker");
        set("Zeitraum", "12");
        await tick();
        console.log(JSON.stringify({
          lines: all(chart, "polyline").map(({ attributes }) => attributes.style),
          legend: all(view, "li").map(text),
          zones: zones.map(({ attributes }) => [attributes.style, attributes.stroke ?? null]),
          crosses: crosses.map(text), requests: requests.slice(2),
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
        f"/api/analysis/MSFT?tab=technik&sub=trend-marken&currency=EUR&total=true&months={months}&compare="
        for months in [36, 12]
    ]


def test_company_and_controls_follow_tabs_and_each_tab_remembers_its_area(demo):
    """AC1: changes affect tab and sub-area links, including after leaving analysis."""
    result = _browser(
        demo,
        """
        await show("#/technik");
        set("Unternehmen", "B");
        set("Vergleich 1", "C");
        set("Renditebasis", "false");
        set("Zeitraum", "36");
        set("Währung", "USD");
        await show(area("Volumen"));
        await show(tab("Sentiment"));
        const sentiment = ["Unternehmen", "Vergleich 1", "Renditebasis", "Zeitraum", "Währung"].map(selected);
        await show(area("Optionen"));
        await show("#/handbuch/trend");
        const technique = tab("Technik");
        await show(technique);
        console.log(JSON.stringify({ sentiment, writes, technique, sentimentTab: tab("Sentiment") }));
        """,
    )

    query = "c=B&cur=USD&total=false&months=36&compare=C"
    assert result["sentiment"] == ["B", "C", "false", "36", "USD"]
    assert result["writes"][:2] == ["#/technik/signale?c=A", "#/technik/signale?c=B"]
    assert f"#/technik/signale?{query}" in result["writes"]
    assert result["technique"] == f"#/technik/volumen?{query}"
    assert result["sentimentTab"] == f"#/sentiment/optionen?{query}"


@pytest.mark.parametrize("sub", ["momentum", "volatilitaet", "volumen", "rendite-risiko"])
def test_technik_sub_areas_load_their_themes_except_returns_and_risk(demo, sub):
    """#232 AC3: the finished sub-areas ask for their themes; Rendite & Risiko follows later."""
    result = _browser(
        demo,
        f"""
        await show("#/technik/{sub}?c=A");
        console.log(JSON.stringify({{ requests: requests.slice(2), text: text(view) }}));
        """,
        payload={"available": False, "message": "Antwort der API"},
    )

    later = sub == "rendite-risiko"
    assert ("Diese Ansicht folgt in einem späteren Schritt." in result["text"]) == later
    assert ("Antwort der API" in result["text"]) != later
    assert len(result["requests"]) == (0 if later else 1)


def test_fresh_signals_route_restores_company_and_currency(demo):
    """AC2: the initial render reads the fragment and sends the restored controls to the API."""
    result = _browser(
        demo,
        """
        await show("#/technik/signale?c=B&cur=USD");
        console.log(JSON.stringify({
          selected: [selected("Unternehmen"), selected("Währung")],
          requests: requests.filter((path) => path.startsWith("/api/analysis/B?")),
          writes,
        }));
        """,
    )

    assert result == {
        "selected": ["B", "USD"],
        "requests": ["/api/analysis/B?tab=technik&sub=signale&currency=USD&total=true&months=12&compare="],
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

    assert result == {"address": "#/technik/signale?c=A", "sentiment": "#/sentiment?c=A", "company": "A"}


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
        "requests": ["/api/analysis/navigation", "/api/companies"],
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
        await show("#/sentiment");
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
        "three": "#/sentiment/analysten?c=A&compare=B%2CC%2CD",
        "removedOwn": "",
        "last": "#/sentiment/analysten?c=C&compare=D",
    }


def test_signal_card_renders_all_payload_fields_in_order(demo):
    """AC3: each stored label, value, detail, reason and handbook link reaches the UI."""
    payload = _analysis(demo, "MSFT", tab="technik", sub="signale")
    result = _browser(
        demo,
        """
        await show("#/technik/signale");
        const tiles = all(view, "div").filter((node) => node.attributes.class === "kpi");
        const fields = tiles.map((tile) => {
          const [label, value, ...rest] = tile.children;
          return {
            label: text(label),
            display: text(value.tag === "details" ? value.children[0] : value),
            reason: value.tag === "details" ? text(value.children[1]) : null,
            detail: rest.length > 1 ? text(rest[0]) : null,
            hints: all(tile, "a").map((link) => [link.attributes.href, text(link)]),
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
            "reason": field.get("reason"),
            "detail": field["detail"],
            "hints": [[f"#/handbuch/{hint['anchor']}", hint["label"]] for hint in field["hints"]],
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
        payload={"available": True, "signals": {"fields": [], "reason": "n. v. – Testgrund", "note": ""}},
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
