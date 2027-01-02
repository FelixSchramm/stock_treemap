"""Tests for the browser code under ``web/static/``: DOM builder, API client and value cells."""

import json
import re
import socket
from pathlib import Path
from unittest.mock import Mock

import curl_cffi.requests
import js_runtime
import pytest
from fastapi.testclient import TestClient
from js_runtime import run_js
from test_backend_markets import index_provider as index_provider
from test_backend_markets import plain_markets as plain_markets
from test_backend_markets import sentiment_snapshot as sentiment_snapshot
from test_web_markets import AFTER_OUTAGE, SATURDAY, _downgrade, _markets_view
from test_web_markets import PATH as MARKETS_PATH
from test_web_markets import _body as markets_body
from test_web_markets import _get as markets_get

from portfolio_dashboard.market_sentiment import CATALOG
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import STATIC_DIR, create_app

FAKE_DOM = Path(__file__).resolve().parent / "fake_dom.mjs"
MARKUP_PARSING_APIS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write")


def _run(module: str, name: str, body: str) -> object:
    """Run ``body`` with the fake DOM and ``name`` imported from ``static/js/<module>``."""
    return run_js(
        f"await import({json.dumps(FAKE_DOM.as_uri())});\n"
        f"const {{ {name} }} = await import({json.dumps((STATIC_DIR / 'js' / module).as_uri())});\n"
        f"{body}"
    )


def _markup_parsing_uses(directory: Path) -> list[str]:
    """List ``file: API`` for every markup-parsing DOM API named in a file below ``directory``."""
    return [
        f"{path.relative_to(directory)}: {name}"
        for path in sorted(directory.rglob("*"))
        if path.is_file()
        for name in MARKUP_PARSING_APIS
        if name.encode() in path.read_bytes()
    ]


def test_static_files_name_no_markup_parsing_api():
    """AC2: browser code builds DOM with ``el()`` only."""
    assert _markup_parsing_uses(STATIC_DIR) == []


def test_static_check_reports_every_markup_parsing_api_in_nested_files(tmp_path):
    """AC2: the check fails for each of the four APIs, also below a subdirectory."""
    (tmp_path / "js").mkdir()
    (tmp_path / "js" / "bad.js").write_text(
        "a.innerHTML = x; a.outerHTML = x; a.insertAdjacentHTML('beforeend', x); document.write(x);",
        encoding="utf-8",
    )

    assert _markup_parsing_uses(tmp_path) == [f"js/bad.js: {name}" for name in MARKUP_PARSING_APIS]


def test_el_keeps_markup_in_children_as_literal_text():
    """AC1: data that looks like markup becomes the paragraph's text, not an element."""
    node = _run("dom.js", "el", "console.log(JSON.stringify(el('p', {}, '<script>x</script>')));")

    assert node == {"tag": "p", "attributes": {}, "children": ["<script>x</script>"]}


def test_el_sets_attributes_and_listeners_and_flattens_children():
    """Empty values are left out, ``on*`` registers a listener and nested children are flattened."""
    result = _run(
        "dom.js",
        "el",
        """
        const click = () => {};
        const node = el(
          "button",
          { type: "button", hidden: true, disabled: false, title: null, onclick: click },
          [0, [el("b", null, "x"), null]], false, undefined,
        );
        console.log(JSON.stringify({ node, listens: node.listeners.click === click }));
        """,
    )

    assert result == {
        "node": {
            "tag": "button",
            "attributes": {"type": "button", "hidden": ""},
            "children": ["0", {"tag": "b", "attributes": {}, "children": ["x"]}],
        },
        "listens": True,
    }


def test_el_sets_only_web_link_targets():
    """Links from data can only point to http(s) or relative targets."""
    urls = [
        "https://example.invalid/filing",
        "/static/index.html",
        "#/depot",
        "javascript:alert(1)",
        " Java\tScript:alert(1)",
        "data:text/html,x",
        "http://[",
    ]

    kept = _run(
        "dom.js",
        "el",
        f"""
        const urls = {json.dumps(urls)};
        console.log(JSON.stringify(urls.map((url) => [
          el("a", {{ href: url }}).attributes.href ?? null,
          el("img", {{ src: url }}).attributes.src ?? null,
        ])));
        """,
    )

    assert kept == [[url, url] for url in urls[:3]] + [[None, None]] * 4


def test_svg_creates_elements_in_the_svg_namespace():
    """The browser draws SVG only in its namespace; attributes follow the rules of ``el()``."""
    result = _run(
        "dom.js",
        "svg",
        """
        const { createElementNS } = document;
        const spaces = [];
        document.createElementNS = (space, tag) => { spaces.push(space); return createElementNS(space, tag); };
        const node = svg("svg", { viewBox: "0 0 1 1", role: null }, svg("title", null, "<b>x</b>"));
        console.log(JSON.stringify({ node, spaces }));
        """,
    )

    assert result == {
        "node": {
            "tag": "svg",
            "attributes": {"viewBox": "0 0 1 1"},
            "children": [{"tag": "title", "attributes": {}, "children": ["<b>x</b>"]}],
        },
        "spaces": ["http://www.w3.org/2000/svg"] * 2,
    }


def test_api_revalidates_with_etag_and_returns_cached_body_on_304():
    """AC3: the second call sends ``If-None-Match`` and a ``304`` yields the cached body."""
    result = _run(
        "api.js",
        "api",
        """
        const sent = [];
        const answers = [
          new Response('{"n": 1}', { headers: { ETag: '"v1"' } }),
          new Response(null, { status: 304 }),
        ];
        globalThis.fetch = async (path, { headers }) => { sent.push([path, headers]); return answers.shift(); };
        const bodies = [await api("/api/status"), await api("/api/status")];
        console.log(JSON.stringify({ bodies, sent }));
        """,
    )

    assert result == {
        "bodies": [{"n": 1}, {"n": 1}],
        "sent": [["/api/status", {}], ["/api/status", {"If-None-Match": '"v1"'}]],
    }


def test_api_cached_body_is_unaffected_by_callers_changing_it():
    """A view may sort its rows in place; the next ``304`` still yields the server's order."""
    result = _run(
        "api.js",
        "api",
        """
        const answers = [
          new Response("[1, 2, 3]", { headers: { ETag: '"v1"' } }),
          new Response(null, { status: 304 }),
        ];
        globalThis.fetch = async () => answers.shift();
        (await api("/api/depot")).reverse();
        console.log(JSON.stringify(await api("/api/depot")));
        """,
    )

    assert result == [1, 2, 3]


def test_api_cache_is_per_path_and_follows_the_latest_answer():
    """A new ``ETag`` replaces the cached one, an answer without one drops it."""
    result = _run(
        "api.js",
        "api",
        """
        const sent = [];
        const answers = [["1", '"a"'], ["2", '"o"'], ["3", '"b"'], ["4", null], ["5", null]];
        globalThis.fetch = async (path, { headers }) => {
          sent.push(headers["If-None-Match"] ?? null);
          const [body, etag] = answers.shift();
          return new Response(body, { headers: etag ? { ETag: etag } : {} });
        };
        const bodies = [];
        for (const path of ["/api/a", "/api/other", "/api/a", "/api/a", "/api/a"]) bodies.push(await api(path));
        console.log(JSON.stringify({ bodies, sent }));
        """,
    )

    assert result == {"bodies": [1, 2, 3, 4, 5], "sent": [None, None, '"a"', '"b"', None]}


def test_api_cache_drops_the_oldest_answers():
    """Every company and choice has a path of its own, so an app left open must not keep them all."""
    sent = _run(
        "api.js",
        "api",
        """
        const sent = [];
        globalThis.fetch = async (path, { headers }) => {
          sent.push(headers["If-None-Match"] ?? null);
          return new Response("1", { headers: { ETag: path } });
        };
        for (let n = 0; n <= 40; n += 1) await api(`/api/${n}`);
        sent.length = 0;
        await api("/api/40");
        await api("/api/0");
        console.log(JSON.stringify(sent));
        """,
    )

    assert sent == ["/api/40", None]


def test_api_reports_failures_in_german():
    """Failures reject with the server's reason or a German text (#317); a stray ``304`` is an error."""
    messages = _run(
        "api.js",
        "api",
        """
        const answers = [
          () => { throw new TypeError("offline"); },
          () => new Response('{"detail": "Für diesen Index sind keine Mitglieder hinterlegt."}', { status: 404 }),
          () => new Response('{"detail": [{"msg": "x"}]}', { status: 422 }),
          () => new Response('{"detail": " "}', { status: 503 }),
          () => new Response("Internal Server Error", { status: 500 }),
          () => new Response(null, { status: 304 }),
          () => new Response("not json"),
        ];
        globalThis.fetch = async () => answers.shift()();
        const messages = [];
        while (answers.length) {
          messages.push(await api("/api/status").then(() => null, (error) => error.message));
        }
        console.log(JSON.stringify(messages));
        """,
    )

    assert messages == [
        "Der Server ist nicht erreichbar.",
        "Für diesen Index sind keine Mitglieder hinterlegt.",
        "Der Server meldet einen Fehler (HTTP 422).",
        "Der Server meldet einen Fehler (HTTP 503).",
        "Der Server meldet einen Fehler (HTTP 500).",
        "Der Server meldet einen Fehler (HTTP 304).",
        "Die Antwort des Servers ist nicht lesbar.",
    ]


def test_cell_without_value_is_a_mark_for_its_reason():
    """#402 AC1: "n. v." with a reason is a button, without ``title`` and ``<details>``."""
    node = _run(
        "cell.js",
        "renderCell",
        "console.log(JSON.stringify(renderCell("
        "{ display: 'n. v.', value: null, tone: 'na', reason: 'Kurs fehlt' })));",
    )

    mark = {"type": "button", "class": "term", "popovertarget": "term-field", "aria-expanded": "false"}
    assert node == {
        "tag": "span",
        "attributes": {"class": "cell tone-na"},
        "children": [{"tag": "button", "attributes": mark, "children": ["n. v."]}],
    }


def test_cell_that_names_its_reason_has_no_mark():
    """#402 AC4."""
    display = "n. v. – kein Widerstand über dem Kurs"

    node = _run(
        "cell.js",
        "renderCell",
        f"console.log(JSON.stringify(renderCell({{ display: {json.dumps(display)}, tone: 'na', "
        "reason: 'kein Widerstand über dem Kurs' })));",
    )

    assert node == {"tag": "span", "attributes": {"class": "cell tone-na"}, "children": [display]}


def test_cell_shows_server_text_with_tone_class():
    """A value cell shows the server's ``display`` unchanged and its tone as a CSS class."""
    node = _run(
        "cell.js",
        "renderCell",
        "console.log(JSON.stringify(renderCell({ display: '+1,23 %', value: 1.23, tone: 'up' })));",
    )

    assert node == {"tag": "span", "attributes": {"class": "cell tone-up"}, "children": ["+1,23 %"]}


# Taps the "n. v." of a card, not the mark of its name, and reads the field it opens.
_REASON = """
globalThis.innerHeight = 844;
const reason = (card) => {
  const [mark] = byClass(card, "cell tone-na").flatMap((cell) => byClass(cell, "term"));
  if (!mark) return null;
  mark.listeners.click({ preventDefault() {}, detail: 1 });
  return text(document.body.children.find((one) => one.attributes.id === "term-field"));
};
"""


def test_markets_view_draws_sentiment_cards_with_badges_and_source_links():
    """#346 AC4: disclaimer, the cards, badges and links; only the market endpoint is asked."""
    body = markets_body()
    cards = body["market_sentiment"]["indicators"]
    stale_manual, missing = cards[0], cards[1]
    stale_manual.update(badges=["Veraltet", "Manuell"], warning="Synthetischer Ausfall")
    missing.update(
        display="n. v.", value=None, tone="na", reason="Synthetischer Grund", badges=["n. v."],
        as_of=None, rating=None,
    )

    result = _markets_view(
        {MARKETS_PATH: body},
        _REASON + """
        const list = byClass(view, "sentiment")[0];
        console.log(JSON.stringify({
          disclaimer: notes(view).filter((one) => one.includes("Handelssignale")),
          cards: list.children.map((card) => ({
            tag: card.tag,
            label: text(byClass(card, "kpi-label")[0]),
            badges: all(card, "span").filter((one) => one.attributes.class === "badge")
              .map((one) => [one.attributes["data-badge"], text(one)]),
            notes: notes(card),
            source: text(byClass(card, "note source")[0]),
            links: all(card, "a").map((link) => link.attributes),
            reason: reason(card),
          })),
          text: text(view),
          requests,
        }));
        """,
    )

    drawn = result["cards"]
    assert result["disclaimer"] == ["Stimmungsindikatoren sind keine Handelssignale."]
    assert [(card["tag"], card["label"]) for card in drawn] == [("li", card["label"]) for card in cards]
    assert [card["badges"] for card in drawn] == [
        [[badge, badge] for badge in card["badges"]] for card in cards
    ]
    assert [card["links"] for card in drawn] == [
        [{"href": card["source_url"], "target": "_blank", "rel": "noopener"}] for card in cards
    ]
    assert [card["source"] for card in drawn] == [
        f"Quelle: {card['source_name']} · {card['attribution']}" for card in cards
    ]
    assert drawn[0]["notes"] == [
        "Einheit: 0–100", "Einstufung: Greed", "Datenstand: 23.10.2026",
        "Abruf: 23.10.2026, 12:00 UTC", "Synthetischer Ausfall",
    ]
    # Without a value there is no data date to show; the cell opens its reason.
    assert drawn[1]["notes"] == ["Einheit: Punkte"]
    assert drawn[1]["reason"] == "Warum „n. v.“?Synthetischer Grund"
    assert not re.search("undefined|null|NaN|object Object", result["text"])
    # The company Sentiment tab has its own endpoint, which this view never asks.
    assert result["requests"] == [MARKETS_PATH]


def test_markets_view_draws_the_states_of_a_pi_run(sentiment_snapshot):
    """#347: the cards of a real Pi run in German, and the note for the previous schema."""

    def draw(source):
        """Draw the server's answer for ``source`` and collect the sentiment texts."""
        return _markets_view(
            {MARKETS_PATH: markets_get(source, now=AFTER_OUTAGE)},
            _REASON + """
            const badges = (card) => all(card, "span")
              .filter((one) => one.attributes.class === "badge").map(text);
            console.log(JSON.stringify({
              cards: byClass(view, "sentiment").flatMap((list) => list.children.map((card) => [
                badges(card), notes(card), text(card), reason(card),
              ])),
              notes: notes(view),
            }));
            """,
        )

    current = draw(SnapshotSource.from_dir(sentiment_snapshot))
    cards = current["cards"]
    assert [badges for badges, *_ in cards] == [
        ["Manuell"], ["Aktuell"], ["n. v."], ["Veraltet"], ["Aktuell"], ["Aktuell"],
    ]
    assert [notes for _, notes, *_ in cards] == [
        ["Einheit: 0–100", "Einstufung: Extreme Fear", "Datenstand: 24.12.2026",
         "Abruf: 27.12.2026, 22:15 UTC"],
        ["Einheit: Punkte", "Datenstand: 23.12.2026", "Abruf: 27.12.2026, 22:15 UTC"],
        ["Einheit: Punkte"],
        ["Einheit: %", "Datenstand: 22.12.2026", "Abruf: 23.12.2026, 22:15 UTC",
         "Der FRED-Abruf ist fehlgeschlagen."],
        ["Einheit: 0–1", "Datenstand: 18.12.2026", "Abruf: 27.12.2026, 22:15 UTC"],
        ["Einheit: 0–1", "Datenstand: 18.12.2026", "Abruf: 27.12.2026, 22:15 UTC"],
    ]
    assert cards[2][3] == "Warum „n. v.“?Kein freigegebener Abruf und kein manueller Wert."
    assert "Quelle: fred.stlouisfed.org · Cboe" in cards[1][2]
    assert "Quelle: data.ecb.europa.eu · EZB-Statistik (ECB statistics), New CISS [CISS.D.U2." in cards[4][2]
    assert "Stimmungsindikatoren sind keine Handelssignale." in current["notes"]

    previous = draw(_downgrade(sentiment_snapshot))
    assert previous["cards"] == []
    assert previous["notes"][-1] == (
        "Der gespeicherte Marktstand enthält noch keine Stimmungsindikatoren."
    )


def test_demo_draws_the_cards_offline_and_deterministically(monkeypatch):
    """#347 AC2: the demo opens no connection and draws the same cards every time."""
    # Every Python client resolves a name first; yfinance uses curl, which bypasses Python sockets.
    network = Mock(side_effect=OSError("Unexpected network call"))
    monkeypatch.setattr(socket, "getaddrinfo", network)
    monkeypatch.setattr(curl_cffi.requests.Session, "request", network)
    script = """
        console.log(JSON.stringify({
          cards: byClass(view, "sentiment")[0].children.map(text), requests,
        }));
        """

    first, second = (
        _markets_view({MARKETS_PATH: markets_get(SnapshotSource.from_demo(), now=SATURDAY)}, script)
        for _ in range(2)
    )

    assert first == second and first["requests"] == [MARKETS_PATH]
    for card, definition in zip(first["cards"], CATALOG.values(), strict=True):
        assert card.startswith(definition.name)
    network.assert_not_called()


def test_js_tests_skip_without_node_or_bun(monkeypatch):
    """Without a JS runtime the tests are skipped with a reason instead of failing."""
    monkeypatch.setattr(js_runtime, "JS_RUNTIME", None)

    with pytest.raises(pytest.skip.Exception, match="node or bun not found on PATH"):
        run_js("")


# Ad-hoc tickers of the analysis tabs (#156). ``route(path, sent)`` of each script is the server; time
# passes only through ``setTimeout``, so 20 minutes of polling take a moment.
ADHOC_BROWSER = """
const requests = [];
const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });
const realTimeout = setTimeout;
let clock = 0;
Date.now = () => clock;
globalThis.setTimeout = (run, delay) => setImmediate(() => { clock += delay; run(); });
globalThis.clearTimeout = clearImmediate;
globalThis.ResizeObserver = class { observe() {} };
let filed = 0;
globalThis.fetch = async (path, { method = "GET", headers = {}, body } = {}) => {
  const sent = body ? JSON.parse(body) : null;
  requests.push({ method, path, capability: headers["X-Adhoc-Capability"] ?? null, sent });
  if (method === "POST" && path === "/api/adhoc/requests") {
    const ticker = sent.ticker.trim().toUpperCase();
    filed += 1;
    return reply({ id: `${sent.kind}-${ticker}-${filed}`, ticker, capability: "secret-capability" });
  }
  return route(path, sent);
};
const settle = async () => {
  let before;
  do {
    before = requests.length;
    await new Promise((resolve) => realTimeout(resolve, 100));
  } while (requests.length !== before);
};
const status = (state, extra = {}) => ({
  status: state, label: { queued: "wartet", running: "läuft", done: "fertig" }[state] ?? state,
  reason: null, code: null, final: !["queued", "running"].includes(state), ...extra,
});
const all = (node, tag) => node.tag ? [
  ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
] : [];
const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
const asked = (prefix) => requests.filter(({ method, path }) => method === "GET" && path.startsWith(prefix)).length;
const page = document.createElement("main");
page.page = true;
"""
# The ticker field and a view on the page, for the scripts that import ``adhoc.js`` itself.
ADHOC_PARTS = """
const form = adhocForm("Hinweis", () => {});
const load = async (ticker) => {
  all(form, "input")[0].value = ticker;
  await form.listeners.submit({ preventDefault() {} });
};
const open = (ticker, options) => {
  chooseAdhoc(ticker);
  page.replaceChildren(adhocView(ticker, options));
};
"""
ADHOC_EXPORTS = "adhocChoice, adhocForm, adhocTickers, adhocView, chooseAdhoc"


def _adhoc(script: str) -> object:
    """Run ``script`` with ``adhoc.js`` in the fake browser."""
    return _run("adhoc.js", ADHOC_EXPORTS, ADHOC_BROWSER + ADHOC_PARTS + script)


def session_inputs(form: dict) -> dict:
    """Answer the confirmation form of a session with values the model accepts."""
    return {
        "issuer_kind": "nonfinancial", "equity_form": "share", "class_count": "one",
        **{check["key"]: True for check in form["checks"]},
        "values": {item["key"]: "21" if "Prozent" in item["label"] else "0" for item in form["values"]},
    }


@pytest.fixture(scope="module")
def adhoc_answers() -> dict:
    """Return the real answers of the demo server for one ticker and its assessment."""
    client = TestClient(create_app(SnapshotSource.from_demo()), client=("100.101.1.2", 50000))
    headers: dict[str, str] = {}

    def run(**body: object) -> tuple[str, dict]:
        """File a request, ask until it is final and return its id and result."""
        filed = client.post("/api/adhoc/requests", json=body, headers=headers).json()
        headers["X-Adhoc-Capability"] = filed["capability"]
        for _ in range(3):
            client.get(f"/api/adhoc/requests/{filed['id']}", headers=headers)
        return filed["id"], client.get(f"/api/adhoc/requests/{filed['id']}/result", headers=headers).json()["result"]

    facts_id, facts = run(kind="facts", ticker="ORCL")
    assessment_id, assessment = run(kind="assessment", ticker="ORCL", facts_id=facts_id, consent=True)
    inputs = session_inputs(facts["valuation"]["form"])

    def ask(path: str, body: dict) -> dict:
        """Return the answer to one calculation of the session."""
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    report = ask(f"/api/adhoc/requests/{facts_id}/valuation", inputs)
    proposal = ask(f"/api/adhoc/requests/{assessment_id}/scenarios", inputs)
    base = next(scenario for scenario in proposal["scenarios"] if scenario["key"] == "base")
    preview = ask("/api/dcf/preview", {"session": {"facts_id": facts_id, "inputs": inputs}, "draft": {
        "scenario": "base", "values": {**base["values"], "wacc": "11"}, "first_year_end": base["first_year_end"],
        "base_revision": proposal["base_revision"], "data_version": proposal["data_version"],
    }})
    return {
        "facts": facts, "assessment": assessment, "report": report, "proposal": proposal, "preview": preview,
        "inputs": inputs,
    }


def _server(answers: dict) -> str:
    """Serve finished requests with the real answers of the demo."""
    return f"""
const answers = {json.dumps(answers)};
const route = (path) => {{
  if (path.endsWith("/valuation")) return reply(answers.report);
  if (path.endsWith("/scenarios")) return reply(answers.proposal);
  if (path === "/api/dcf/preview") return reply(answers.preview);
  if (path.endsWith("/result")) return reply({{ result: path.includes("/assessment-")
    ? answers.assessment : answers.facts }});
  return reply(status("done"));
}};
// Answer every question of the session form as the server test does, then send it.
const confirm = async () => {{
  const session = all(page, "form")[0];
  const {{ choices, values, checks }} = answers.facts.valuation.form;
  all(session, "select").forEach((select, index) => (
    select.listeners.change({{ target: {{ value: answers.inputs[choices[index].key] }} }})));
  const boxes = all(session, "input");
  values.forEach(({{ key }}, index) => boxes[index].listeners.input({{ target: {{ value: answers.inputs.values[key] }} }}));
  checks.forEach((_, index) => boxes[values.length + index].listeners.change({{ target: {{ checked: true }} }}));
  await session.listeners.submit({{ preventDefault() {{}} }});
  await settle();
}};
const named = (label) => all(page, "button").find((node) => text(node) === label);
const assess = async () => {{
  const consent = all(page, "label").find((label) => text(label).startsWith("Ich stimme zu"));
  all(consent, "input")[0].checked = true;
  await named("Analyse anfordern").listeners.click();
  await settle();
}};
"""


@pytest.mark.parametrize(
    ("last", "shown"),
    [
        ({"state": "done"}, ["ORCL · ad hocDatenabruf wartet", "Stand der Fakten: 31.10.2026, 12:00 UTC"]),
        (
            {"state": "failed", "reason": "Nicht unterstützt: nur Aktien."},
            ["ORCL · ad hocDatenabruf wartet", "ORCL · ad hocNicht unterstützt: nur Aktien."],
        ),
    ],
)
def test_adhoc_shows_each_state_and_stops_asking_at_the_end(adhoc_answers, last, shown):
    """AC2: waiting, running, then done or failed with its German reason; nothing is asked afterwards."""
    result = _adhoc(
        _server(adhoc_answers).replace("const route", "const finished") + f"""
        const last = {json.dumps(last)};
        const answered = [status("queued"), status("running"), last.state === "done" ? status("done")
          : status(last.state, {{ label: `fehlgeschlagen: ${{last.reason}}`, reason: last.reason }})];
        const seen = [];
        const route = (path) => {{
          if (path.endsWith("/result") || !path.startsWith("/api/adhoc/requests/")) return finished(path);
          seen.push(text(page));
          return reply(answered.shift() ?? status("running"));
        }};
        await load("orcl");
        open("ORCL");
        await settle();
        console.log(JSON.stringify({{ seen, end: text(page), status: asked("/api/adhoc/requests/facts-ORCL-1") }}));
        """
    )

    assert result["seen"][:3] == [
        "ORCL · ad hocDatenabruf wartet", "ORCL · ad hocDatenabruf wartet", "ORCL · ad hocDatenabruf läuft",
    ]
    assert len(result["seen"]) == 3
    assert shown[1] in result["end"]
    # Three status questions, and only a finished request is asked for its result.
    assert result["status"] == (4 if last["state"] == "done" else 3)


@pytest.mark.parametrize("live", [True, False])
def test_adhoc_names_a_stopped_timer_after_five_minutes(live):
    """#438: the hint appears at 5:00 of waiting, goes with the next state and never shows in the demo."""
    result = _adhoc(
        f"""
        const drawn = {{}};
        const route = () => {{
          drawn[clock] = text(page);  // What the answer a second earlier has drawn.
          if (clock <= 300_000) return reply(status("queued"));
          return reply(clock === 301_000 ? status("running") : status("failed", {{ reason: "Aus." }}));
        }};
        await load("orcl");
        open("ORCL", {{ live: {json.dumps(live)}, interval: 1000 }});
        await settle();
        console.log(JSON.stringify([drawn[300_000], drawn[301_000], drawn[302_000]]));
        """
    )

    hints = [
        ". Der Pi startet den Auftrag von selbst, meist innerhalb einer Minute.",  # 4:59
        ". Der Lauf auf dem Pi scheint nicht aktiv zu sein. Der Auftrag bleibt gültig.",  # 5:00
        ". Die Fakten stehen meist nach etwa einer Minute da.",
    ]
    states = ["wartet", "wartet", "läuft"]
    assert result == [
        f"ORCL · ad hocDatenabruf {state}{hint if live else ''}" for state, hint in zip(states, hints)
    ]


def test_adhoc_never_calls_the_timer_stopped_on_an_old_answer():
    """#438: a "wartet" read minutes ago says nothing about now; only a new answer brings the hint."""
    result = _adhoc(
        """
        const route = () => {
          if (asked("/api/adhoc/") === 2) page.replaceChildren();  // The reader leaves the view.
          return reply(status("queued"));
        };
        await load("orcl");
        open("ORCL", { live: true });
        await settle();
        const left = asked("/api/adhoc/");
        clock = 360_000;
        open("ORCL", { live: true });
        const back = text(page);
        while (asked("/api/adhoc/") === left) await new Promise((resolve) => realTimeout(resolve, 1));
        await new Promise(setImmediate);
        console.log(JSON.stringify({ left, back, answered: text(page) }));
        page.replaceChildren();
        """
    )

    assert result["left"] == 2
    assert "Der Pi startet den Auftrag von selbst" in result["back"]
    assert "scheint nicht aktiv zu sein" in result["answered"]


@pytest.mark.parametrize("live", [True, False])
def test_adhoc_names_the_daily_limit_before_the_consent(adhoc_answers, live):
    """#438: a real server names the limit above the box and explains a running assessment."""
    result = _adhoc(
        _server(adhoc_answers).replace("const route", "const finished") + f"""
        const drawn = [];
        const route = (path) => {{
          if (!path.includes("/assessment-")) return finished(path);
          drawn.push(text(page));
          return reply(drawn.length === 1 ? status("running") : status("failed", {{ reason: "Aus." }}));
        }};
        await load("orcl");
        open("ORCL", {{ live: {json.dumps(live)} }});
        await settle();
        const before = text(page);
        await assess();
        console.log(JSON.stringify({{ before, running: drawn[1] }}));
        """
    )

    assert ("Höchstens fünf Einschätzungen pro Tag.Ich stimme zu" in result["before"]) is live
    assert "Einschätzung läuft" in result["running"]
    assert ("Einschätzung läuft. Das Sprachmodell kann einige Minuten brauchen." in result["running"]) is live


def test_adhoc_stops_asking_when_the_selection_changes():
    """AC2: the replaced view asks nothing more, the new one does."""
    result = _adhoc(
        """
        let switched = false;
        const route = (path) => {
          if (path.includes("BBB")) return reply(status("failed", { reason: "Keine Daten." }));
          if (asked("/api/adhoc/requests/facts-AAA") === 3 && !switched) {
            switched = true;
            queueMicrotask(() => open("BBB"));
          }
          return reply(status("running"));
        };
        await load("aaa");
        await load("bbb");
        open("AAA");
        await settle();
        console.log(JSON.stringify({
          first: asked("/api/adhoc/requests/facts-AAA"), second: asked("/api/adhoc/requests/facts-BBB"),
          shown: text(page),
        }));
        """
    )

    assert result == {"first": 3, "second": 1, "shown": "BBB · ad hocKeine Daten."}


def test_adhoc_gives_up_after_20_minutes_and_does_not_start_again():
    """AC2: a request that never ends is asked about for 20 minutes only."""
    result = _adhoc(
        """
        const route = () => reply(status("running"));
        await load("orcl");
        open("ORCL");
        await settle();
        const first = { asked: asked("/api/adhoc/"), minutes: clock / 60_000, shown: text(page) };
        open("ORCL");
        await settle();
        console.log(JSON.stringify({ first, again: asked("/api/adhoc/"), shown: text(page) }));
        """
    )

    shown = "ORCL · ad hocStatus unbekannt – später neu laden"
    # One question every two seconds.
    assert result == {"first": {"asked": 600, "minutes": 20, "shown": shown}, "again": 600, "shown": shown}


def test_adhoc_request_that_is_gone_is_final_and_other_errors_are_not():
    """An expired request stops the questions; an unreachable server does not."""
    result = _adhoc(
        """
        const answers = [() => reply({ detail: "Störung" }, 503), () => reply({ detail: "Nicht verfügbar." }, 404)];
        const route = () => answers.shift()();
        await load("orcl");
        open("ORCL");
        await settle();
        console.log(JSON.stringify({ asked: asked("/api/adhoc/"), shown: text(page) }));
        """
    )

    assert result == {"asked": 2, "shown": "ORCL · ad hocNicht verfügbar."}


def test_adhoc_keeps_three_tickers_in_memory_only():
    """AC1: a fourth ticker drops the oldest; nothing is stored and a reload starts empty."""
    script = """
        const route = () => reply(status("running"));
        const stored = [];
        const storage = new Proxy({}, { get: (_, name) => (...args) => stored.push([name, args]) });
        Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true });
        Object.defineProperty(globalThis, "sessionStorage", { value: storage, configurable: true });
        const before = adhocTickers();
        for (const ticker of ["orcl", "bbb", "ccc"]) await load(ticker);
        const three = adhocTickers();
        await load("ddd");
        chooseAdhoc("ORCL");
        const gone = adhocChoice();
        await load("bbb");
        console.log(JSON.stringify({
          before, three, four: adhocTickers(), gone, chosen: adhocChoice(), stored, requests,
        }));
    """

    result = _adhoc(script)

    assert result["before"] == []
    assert result["three"] == ["ORCL", "BBB", "CCC"]
    assert result["four"] == ["CCC", "DDD", "BBB"]
    assert (result["gone"], result["chosen"], result["stored"]) == (None, "BBB", [])
    # The capability of the first answer travels as a header, never in a path.
    assert [request["capability"] for request in result["requests"]] == [None] + ["secret-capability"] * 4
    assert not [request for request in result["requests"] if "secret" in request["path"]]
    # A reload is a new page: the module starts empty again.
    assert _adhoc("console.log(JSON.stringify(adhocTickers()));") == []


def test_adhoc_assessment_needs_the_ticked_consent(adhoc_answers):
    """AC3: the box starts unticked, nothing is sent without it, and the answer names its sources."""
    result = _adhoc(
        _server(adhoc_answers) + """
        await load("orcl");
        open("ORCL");
        await settle();
        const consent = all(page, "label").find((label) => text(label).startsWith("Ich stimme zu"));
        const tick = all(consent, "input")[0];
        const button = all(page, "button").find((node) => text(node) === "Analyse anfordern");
        const start = { ticked: tick.attributes.checked ?? null, disabled: button.disabled };
        const posts = () => requests.filter(({ method, sent }) => method === "POST" && sent.kind === "assessment");
        await button.listeners.click();
        const unticked = posts().length;
        tick.checked = true;
        tick.listeners.change({ target: tick });
        const enabled = !button.disabled;
        await button.listeners.click();
        await settle();
        // Source links only; the valuation links into the handbook.
        const links = all(page, "a").map((link) => link.attributes).filter((link) => link.target);
        console.log(JSON.stringify({
          start, unticked, enabled, sent: posts().map(({ sent }) => sent), shown: text(page), links,
          again: all(page, "button").filter((node) => text(node) === "Analyse anfordern").length,
        }));
        """
    )

    assert result["start"] == {"ticked": None, "disabled": True}
    assert (result["unticked"], result["enabled"]) == (0, True)
    assert result["sent"] == [{"kind": "assessment", "ticker": "ORCL", "facts_id": "facts-ORCL-1", "consent": True}]
    for part in (
        "LLM-Einschätzung, keine geprüfte Kennzahl",
        "Modell: Demo (kein Modellaufruf)",
        "Skill-Version: 3",
        "Stand der Fakten: 31.10.2026, 12:00 UTC",
        "Umsatz GJ 2026: 220,00 Mrd. USD · 30.06.2026 · Synthetisch",
        "Zahl nur durch eine Webquelle belegt.",
        "Treibervorschläge des Modells",
    ):
        assert part in result["shown"]
    assert result["links"][0] == {
        "href": "https://example.com/demo/geschaeftsmodell", "target": "_blank", "rel": "noopener noreferrer",
    }
    assert result["again"] == 0


@pytest.mark.parametrize("where", ["status", "result"])
def test_adhoc_discarded_assessment_shows_no_model_content(adhoc_answers, where):
    """AC3: a failed run and a result the view rejects both say only that it was discarded."""
    reason = "Ergebnis verworfen: Die Antwort des Modells hat die Prüfung nicht bestanden."
    result = _adhoc(
        _server(adhoc_answers).replace("const route", "const finished") + f"""
        const where = {json.dumps(where)};
        const reason = {json.dumps(reason)};
        const route = (path) => {{
          if (!path.includes("/assessment-")) return finished(path);
          if (where === "status") return reply(status("failed", {{ reason }}));
          return path.endsWith("/result") ? reply({{ result: {{ title: "T", rejected: reason }} }}) : finished(path);
        }};
        await load("orcl");
        open("ORCL");
        await settle();
        const consent = all(page, "label").find((label) => text(label).startsWith("Ich stimme zu"));
        const tick = all(consent, "input")[0];
        tick.checked = true;
        await all(page, "button").find((node) => text(node) === "Analyse anfordern").listeners.click();
        await settle();
        const retry = all(page, "label").find((label) => text(label).startsWith("Ich stimme zu"));
        console.log(JSON.stringify({{
          shown: text(page), ticked: retry ? all(retry, "input")[0].checked ?? false : null,
        }}));
        """
    )

    assert reason in result["shown"]
    assert "Zusammenfassung" not in result["shown"]
    assert "Modell:" not in result["shown"]
    # A failed run may be asked for again, with a new unticked consent.
    assert result["ticked"] == (False if where == "status" else None)


def test_adhoc_renders_unsafe_text_as_text(adhoc_answers):
    """Data that looks like markup stays text, and only web links are followed."""
    markup = "<img src=x onerror=alert(1)>"
    answers = json.loads(json.dumps(adhoc_answers))
    answers["facts"]["tables"][0]["rows"][0][0] = markup
    statement = answers["assessment"]["sections"][0]["statements"][0]
    statement["text"] = markup
    statement["sources"] = [{"text": markup, "url": "javascript:alert(1)"}]

    result = _adhoc(
        _server(answers) + """
        await load("orcl");
        open("ORCL");
        await settle();
        const consent = all(page, "label").find((label) => text(label).startsWith("Ich stimme zu"));
        all(consent, "input")[0].checked = true;
        await all(page, "button").find((node) => text(node) === "Analyse anfordern").listeners.click();
        await settle();
        const hostile = all(page, "a").filter((link) => text(link).includes("<img"));
        console.log(JSON.stringify({
          images: all(page, "img").length, literal: text(page).split("<img").length - 1,
          hrefs: hostile.map((link) => link.attributes.href ?? null),
        }));
        """
    )

    assert result == {"images": 0, "literal": 3, "hrefs": [None]}


def test_adhoc_preview_needs_the_confirmed_session_and_never_saves(adhoc_answers):
    """#342 AC1: nothing is calculated before the confirmation, and there is no button that saves."""
    result = _adhoc(
        _server(adhoc_answers) + """
        await load("orcl");
        open("ORCL");
        await settle();
        const editor = () => all(page, "details").find((node) => node.attributes.class === "editor");
        const session = all(page, "form")[0];
        const preset = [...all(session, "input").map((input) => input.attributes.value || input.attributes.checked),
          ...all(session, "option").filter((option) => "selected" in option.attributes).map((o) => o.attributes.value),
        ].filter(Boolean);
        const before = Boolean(editor());
        await confirm();
        const buttons = all(editor(), "button").map(text);
        const wacc = all(editor(), "input").find((input) => input.attributes.id === "draft-wacc");
        wacc.listeners.input({ target: { value: "11" } });
        await new Promise((resolve) => realTimeout(resolve, 200));
        const shown = text(page);
        const posts = requests.filter(({ method }) => method === "POST");
        // A changed answer withdraws the confirmation and with it every figure.
        all(all(page, "form")[0], "select")[0].listeners.change({ target: { value: "bank" } });
        console.log(JSON.stringify({
          preset, before, buttons, shown, posts: posts.map(({ path }) => path), sent: posts.at(-1).sent,
          capability: posts.at(-1).capability, confirmed: posts[1].sent, after: Boolean(editor()),
        }));
        """
    )

    assert (result["preset"], result["before"], result["after"]) == ([], False, False)
    assert not [label for label in result["buttons"] if "speichern" in label.lower()]
    assert result["posts"] == [
        "/api/adhoc/requests", "/api/adhoc/requests/facts-ORCL-1/valuation", "/api/dcf/preview",
    ]
    assert result["confirmed"] == adhoc_answers["inputs"]
    assert result["sent"]["session"] == {"facts_id": "facts-ORCL-1", "inputs": adhoc_answers["inputs"]}
    assert "identity" not in result["sent"]
    assert (result["sent"]["draft"]["values"]["wacc"], result["capability"]) == ("11", "secret-capability")
    assert "Die Annahmen gelten nur für diese Sitzung" in result["shown"]
    # The note in place of the missing button belongs to the hosted editor only (#503).
    assert adhoc_answers["report"]["editor"]["save_disabled"] not in result["shown"]
    assert "session_confirmed_inputs" in result["shown"]
    assert "Gespeichert (Revision" not in result["shown"]


def test_adhoc_inputs_explain_themselves_in_the_field(adhoc_answers):
    """#401 AC4: the help of an input is no ``title``, which a phone never shows."""
    values = adhoc_answers["facts"]["valuation"]["form"]["values"]
    result = _adhoc(
        _server(adhoc_answers) + """
        globalThis.innerHeight = 844;
        await load("orcl");
        open("ORCL");
        await settle();
        const session = all(page, "form")[0];
        const inputs = all(session, "input").filter((input) => input.attributes.type === "text");
        const marks = all(session, "p").filter((node) => node.attributes.class === "field-label")
          .map((line) => line.children[0]);
        console.log(JSON.stringify({
          inputs: inputs.map((input) => [input.attributes["aria-label"], input.attributes.title ?? null]),
          fields: marks.map((mark) => {
            mark.listeners.click({ preventDefault() {}, detail: 1 });
            const field = document.body.children.find((node) => node.attributes.id === "term-field");
            const seen = field.children.map(text);
            mark.listeners.click({ preventDefault() {}, detail: 1 });
            return seen;
          }),
        }));
        """
    )

    assert values and result["inputs"] == [[value["label"], None] for value in values]
    assert result["fields"] == [[value["label"], value["help"]] for value in values]


def test_adhoc_refused_confirmation_names_each_field(adhoc_answers):
    """#342 AC1: the reason of the server stands at the field, and there is still no editor."""
    result = _adhoc(
        _server(adhoc_answers).replace("const route", "const finished") + """
        const route = (path) => path.endsWith("/valuation")
          ? reply({ detail: "Es fehlen Bestätigungen.", errors: { reviewed: "Bitte bestätigen." } }, 422)
          : finished(path);
        await load("orcl");
        open("ORCL");
        await settle();
        await confirm();
        console.log(JSON.stringify({
          errors: all(page, "p").filter((node) => node.attributes.class === "field-error").map(text).filter(Boolean),
          editor: all(page, "details").some((node) => node.attributes.class === "editor"),
        }));
        """
    )

    assert result == {"errors": ["Fehler: Bitte bestätigen.", "Es fehlen Bestätigungen."], "editor": False}


@pytest.mark.parametrize("refused", [False, True])
def test_adhoc_proposal_fills_the_preview_only_while_the_server_accepts_it(adhoc_answers, refused):
    """#342 AC2 and AC3: three scenarios appear, and taking them over asks the server again."""
    result = _adhoc(
        _server(adhoc_answers).replace("const route", "const finished") + f"""
        let expired = false;
        const route = (path) => expired && path.endsWith("/scenarios")
          ? reply({{ detail: "Auftrag nicht verfügbar." }}, 404) : finished(path);
        const wacc = () => all(page, "input").find((input) => input.attributes.id === "draft-wacc").attributes.value;
        await load("orcl");
        open("ORCL");
        await settle();
        await assess();
        const early = Boolean(named("Für diese Sitzung übernehmen"));
        await confirm();
        const before = wacc();
        const shown = text(page);
        expired = {json.dumps(refused)};
        await named("Für diese Sitzung übernehmen").listeners.click();
        await settle();
        console.log(JSON.stringify({{ early, before, shown, after: wacc(), end: text(page) }}));
        """
    )

    assert (result["early"], result["before"]) == (False, "")
    assert "Szenarien aus den Treibern" in result["shown"]
    assert "Sicherheitsmarge" in result["shown"]
    assert result["after"] == ("" if refused else "9")
    assert ("Auftrag nicht verfügbar." in result["end"]) is refused
    assert ("Alle drei Szenarien stehen jetzt oben" in result["end"]) is not refused


def test_adhoc_offer_of_a_company_sends_only_its_ticker():
    """#342 AC4: the request of a stored company names nothing but the public ticker."""
    result = _run(
        "adhoc.js",
        "adhocChoice, adhocOffer",
        ADHOC_BROWSER + """
        const route = () => reply(status("queued"));
        let added = 0;
        const click = (node) => all(node, "button")[0].listeners.click();
        await click(adhocOffer("ORCL", () => { added += 1; }));
        // Already loaded in this session: chosen again without a second request.
        await click(adhocOffer("ORCL", () => { added += 1; }));
        console.log(JSON.stringify({ added, chosen: adhocChoice(), sent: requests.map(({ sent }) => sent) }));
        """,
    )

    assert result == {"added": 2, "chosen": "ORCL", "sent": [{"kind": "facts", "ticker": "ORCL"}]}


def test_adhoc_choice_stands_in_the_company_picker_of_the_analysis_tabs(adhoc_answers):
    """AC1 and AC4: a submitted ticker is chosen; companies and their controls work as before."""
    client = TestClient(create_app(SnapshotSource.from_demo()))
    api = {path: client.get(path).json() for path in ("/api/analysis/navigation", "/api/companies")}
    result = _run(
        "shell.js",
        "showRoute",
        ADHOC_BROWSER
        + _server(adhoc_answers).replace("const route", "const adhoc")
        + f"""
        const api = {json.dumps(api)};
        const route = (path) => {{
          if (api[path]) return reply(api[path]);
          if (path.startsWith("/api/analysis-help")) return reply({{ usage: {{ title: "x", body: "y" }}, glossary: [] }});
          if (path.startsWith("/api/analysis/")) return reply({{ available: false, message: "Themen von MSFT" }});
          return adhoc(path);
        }};
        const hashes = [];
        globalThis.history = {{ replaceState: (_, __, hash) => hashes.push(hash) }};
        const tabbar = document.createElement("nav");
        const show = async (hash) => {{ showRoute(hash, tabbar, page); await settle(); }};
        const picker = () => all(page, "label").find((label) => label.children[0].data === "Unternehmen").children[1];
        const chosen = () => all(picker(), "option").filter((option) => "selected" in option.attributes)
          .map((option) => option.attributes.value);
        const controls = () => all(page, "label").filter((label) => /^(Vergleich|Währung|Zeitraum|Rendite)/
          .test(label.children[0].data)).map((label) => [label.children[0].data, Boolean(label.hidden)]);
        await show("#/technik/rendite-risiko?c=MSFT");
        const before = {{ chosen: chosen(), groups: all(picker(), "optgroup").map((g) => g.attributes.label) }};
        const form = all(page, "form")[0];
        all(form, "input")[0].value = "orcl";
        await form.listeners.submit({{ preventDefault() {{}} }});
        await settle();
        const added = {{
          chosen: chosen(), groups: all(picker(), "optgroup").map((g) => g.attributes.label),
          controls: controls(), shown: text(page),
        }};
        await show("#/sentiment/analysten?c=MSFT");
        const sentiment = {{ chosen: chosen(), shown: text(page) }};
        picker().listeners.change({{ target: {{ value: "MSFT" }} }});
        await settle();
        console.log(JSON.stringify({{
          before, added, sentiment, hashes,
          back: {{ chosen: chosen(), controls: controls(), shown: text(page) }},
        }}));
        """,
    )

    assert result["before"]["chosen"] == ["MSFT"]
    assert "ad hoc" not in result["before"]["groups"]
    assert result["added"]["chosen"] == ["adhoc:ORCL"]
    assert result["added"]["groups"][-1] == "ad hoc"
    assert result["added"]["controls"] and all(hidden for _, hidden in result["added"]["controls"])
    assert "ORCL · ad hoc" in result["added"]["shown"]
    assert "Themen von MSFT" not in result["added"]["shown"]
    assert result["sentiment"]["chosen"] == ["adhoc:ORCL"]
    assert "Stand der Fakten" in result["sentiment"]["shown"]
    assert result["back"]["chosen"] == ["MSFT"]
    assert "Themen von MSFT" in result["back"]["shown"]
    assert "Stand der Fakten" not in result["back"]["shown"]
    # The ticker is never written into the address.
    assert not [address for address in result["hashes"] if "c=ORCL" in address or "adhoc" in address]


def test_adhoc_ticker_that_arrives_after_a_tab_change_never_contradicts_the_picker(adhoc_answers):
    """The next choice in the new tab draws the late ticker and shows it in the picker as well."""
    client = TestClient(create_app(SnapshotSource.from_demo()))
    api = {path: client.get(path).json() for path in ("/api/analysis/navigation", "/api/companies")}
    result = _run(
        "shell.js",
        "showRoute",
        ADHOC_BROWSER
        + _server(adhoc_answers).replace("const route", "const adhoc")
        + f"""
        const api = {json.dumps(api)};
        const route = (path) => {{
          if (api[path]) return reply(api[path]);
          if (path.startsWith("/api/analysis-help")) return reply({{ usage: {{ title: "x", body: "y" }}, glossary: [] }});
          if (path.startsWith("/api/analysis/")) return reply({{ available: false, message: "Themen von MSFT" }});
          return adhoc(path);
        }};
        globalThis.history = {{ replaceState() {{}} }};
        const tabbar = document.createElement("nav");
        const show = async (hash) => {{ showRoute(hash, tabbar, page); await settle(); }};
        const labelled = (name) => all(page, "label").find((label) => label.children[0].data === name);
        await show("#/technik/rendite-risiko?c=MSFT");
        const answer = globalThis.fetch;
        let release;
        globalThis.fetch = async (...args) => {{
          await new Promise((resolve) => {{ release = resolve; }});
          return answer(...args);
        }};
        const form = all(page, "form")[0];
        all(form, "input")[0].value = "orcl";
        const submitted = form.listeners.submit({{ preventDefault() {{}} }});
        globalThis.fetch = answer;
        await show("#/technik/rendite-risiko?c=MSFT");
        release();
        await submitted;
        labelled("Währung").children[1].listeners.change({{ target: {{ value: "USD" }} }});
        await settle();
        console.log(JSON.stringify({{
          chosen: all(labelled("Unternehmen").children[1], "option")
            .filter((option) => "selected" in option.attributes).map((option) => option.attributes.value),
          shown: text(page).includes("ORCL · ad hocSynthetische"), hidden: Boolean(labelled("Währung").hidden),
        }}));
        """,
    )

    assert result == {"chosen": ["adhoc:ORCL"], "shown": True, "hidden": True}


@pytest.mark.parametrize("live", [True, False])
def test_adhoc_waiting_texts_follow_the_catalogue_of_the_server(live):
    """#438: the analysis tabs tell the view whether a timer on the Pi answers."""
    client = TestClient(create_app(SnapshotSource.from_demo()))
    api = {path: client.get(path).json() for path in ("/api/analysis/navigation", "/api/companies")}
    api["/api/companies"]["adhoc"]["live"] = live
    result = _run(
        "shell.js",
        "showRoute",
        ADHOC_BROWSER
        + f"""
        const api = {json.dumps(api)};
        const route = (path) => {{
          if (api[path]) return reply(api[path]);
          if (path.startsWith("/api/analysis-help")) return reply({{ usage: {{ title: "x", body: "y" }}, glossary: [] }});
          if (path.startsWith("/api/analysis/")) return reply({{ available: false, message: "x" }});
          return reply(status("failed", {{ reason: "Aus." }}));
        }};
        globalThis.history = {{ replaceState() {{}} }};
        showRoute("#/technik/rendite-risiko?c=MSFT", document.createElement("nav"), page);
        await settle();
        const form = all(page, "form")[0];
        all(form, "input")[0].value = "orcl";
        const drawn = [];
        const answer = globalThis.fetch;
        globalThis.fetch = (path, options) => {{
          if (path.startsWith("/api/adhoc/requests/")) drawn.push(text(page));
          return answer(path, options);
        }};
        await form.listeners.submit({{ preventDefault() {{}} }});
        await settle();
        delete api["/api/companies"].adhoc;  // The operator withdraws the opt-in; the page stays open.
        showRoute("#/technik/momentum?c=MSFT", document.createElement("nav"), page);
        await settle();
        console.log(JSON.stringify({{ waiting: drawn[0], withdrawn: text(page) }}));
        """,
    )

    assert "Datenabruf wartet" in result["waiting"]
    assert ("Datenabruf wartet. Der Pi startet den Auftrag von selbst" in result["waiting"]) is live
    assert "ORCL · ad hocAus." in result["withdrawn"]


# Draws every chart at once, as the browser does after layout, and reads the built page.
_RENDITE_HARNESS = """
globalThis.ResizeObserver = class {
  constructor(callback) { this.callback = callback; }
  observe(node) { node.clientWidth = 360; this.callback(); }
};
const all = (node, found) => [...(found(node) ? [node] : []), ...(node.children ?? []).flatMap((c) => all(c, found))];
const tags = (root, tag) => all(root, (node) => node.tag === tag);
const classed = (root, name) => all(root, (node) => (node.attributes?.class ?? "").split(" ").includes(name));
const text = (node) => node.data ?? node.children.map(text).join("");
const show = async (answer) => {
  globalThis.fetch = async () => new Response(JSON.stringify(answer));
  const view = performanceView();
  await new Promise(setImmediate);
  return view;
};
"""


def _demo_answer(path: str) -> dict:
    """Return the server's answer of the demo snapshot."""
    return TestClient(create_app(SnapshotSource.from_demo())).get(path).json()


def _rendite(body: str) -> object:
    """Run ``body`` with ``performanceView``, the demo answer ``answer`` and the harness."""
    answer = json.dumps(_demo_answer("/api/depot/performance"))
    return _run(
        "depot-performance.js", "performanceView, visiblePanel",
        f"const answer = {answer};\n{_RENDITE_HARNESS}{body}",
    )


def test_rendite_draws_all_parts_in_order_from_the_demo_answer():
    """#362 AC1, AC6: the nine parts; every chart has its legend and a readout naming its series."""
    result = _rendite(
        """
        const view = await show(answer);
        const [select] = tags(view, "select");
        const [kpis] = classed(view, "performance");
        console.log(JSON.stringify({
          headings: tags(view, "h2").map(text),
          kpis: classed(kpis, "kpi-label").map(text),
          etf: [tags(select, "option").map(text), tags(select, "option").findIndex((o) => "selected" in o.attributes)],
          legends: classed(view, "theme-legend").map((list) => tags(list, "li").map(text)),
          dashes: classed(view, "theme-legend").map((list) => tags(list, "line")
            .map((line) => line.attributes["stroke-dasharray"] ?? "solid")),
          readouts: classed(view, "chart-readout").map(text),
          diamonds: classed(view, "marker").length,
          tables: classed(view, "figures").map((table) => table.attributes["aria-label"]),
          notes: tags(classed(view, "facts").at(-1), "li").length,
          handbook: classed(view, "hints").length,
          marks: classed(view, "term").map(text),
          hint: tags(view, "p").map(text).filter((line) => line.startsWith("Gepunktet")),
        }));
        """
    )

    assert result["headings"] == [
        "Vergleich mit fünf ETFs", "Wert der Anlagen in Euro",
        "Gewinn oder Verlust nach Abzug der Nettokäufe", "100 Euro seit dem ersten Kauf",
        "Rechenvarianten", "Jahr für Jahr", "Verkäufe", "Hinweise",
    ]
    assert result["kpis"][:2] == ["Gesamtergebnis seit dem ersten Kauf", "Vorsprung zum MSCI World"]
    assert result["kpis"][3:5] == ["Zeitgewichtet, Depot", "Zeitgewichtet, MSCI World"]
    assert result["etf"] == [["Nasdaq 100", "FTSE All-World", "S&P 500", "DAX"], 0]
    euro = ["Depot", "MSCI World", "Nasdaq 100", "Nettokäufe", "◆ größte Handelstage"]
    assert result["legends"] == [euro, euro, ["Depot", "MSCI World", "Nasdaq 100"]]
    # Line styles tell the series apart without colour.
    assert result["dashes"][0] == ["solid", "6 4 2 4", "2 4", "6 4"]
    value, gain, index = result["readouts"]
    for name in ("Depot 2.000,00 EUR", "MSCI World", "Nasdaq 100", "Nettokäufe 1.490,00 EUR"):
        assert value.startswith("23.10.2026 · ") and name in value
    assert "Depot +510,00 EUR" in gain
    assert "Depot" in index and "Nettokäufe" not in index
    assert result["diamonds"] == 6
    # #397: the labels of the seven top tiles replace the line "Im Handbuch"; a hint explains the mark.
    assert result["handbook"] == 0
    # #398 AC3: then headings and columns in page order; row names, "Anlage", "Jahr" and the ETF names have none.
    assert result["marks"] == [
        "Gesamtergebnis seit dem ersten Kauf", "Vorsprung zum MSCI World", "Geldgewichtete Rendite pro Jahr",
        "Zeitgewichtet, Depot", "Zeitgewichtet, MSCI World", "Realisiert", "Offen",
        "Vergleich mit fünf ETFs",
        "Endwert", "Gewinn", "Geldgewichtet pro Jahr", "Zeitgewichtet gesamt", "Zeitgewichtet pro Jahr",
        "Gewinn oder Verlust nach Abzug der Nettokäufe", "100 Euro seit dem ersten Kauf",
        "Rechenvarianten", "Gewinn", "Geldgewichtet pro Jahr",
        "Gebuchte Steuern", "Geschätzte Dividenden",
        "Nettokäufe", "Gewinn", "Realisiert", "Steuern", "Geldgewichtet", "Zeitgewichtet",
    ]
    assert result["hint"] == ["Gepunktet unterstrichen: antippen für eine kurze Erklärung."]
    assert result["tables"] == [
        "Vergleich mit ETFs", "Rechenvarianten", "Jahr für Jahr", "Jahresrenditen der ETFs",
        "Fünf beste Werte", "Fünf schwächste Werte",
    ]
    assert result["notes"] >= 5


def test_rendite_choices_change_the_shown_series_and_crop_only_the_euro_charts():
    """#362: another ETF keeps its own colour; "1 Jahr" crops two charts and no table or index."""
    result = _rendite(
        """
        const view = await show(answer);
        const strokes = () => classed(view, "theme-legend")
          .map((list) => tags(list, "line").map((line) => line.attributes.style));
        const points = () => classed(view, "line-chart")
          .map((chart) => classed(chart, "series")[0].attributes.points.split(" ").length);
        const tables = () => JSON.stringify(classed(view, "figures"));
        const before = { points: points(), tables: tables() };
        const [select] = tags(view, "select");
        select.listeners.change({ target: { value: "DAX" } });
        const legends = classed(view, "theme-legend").map((list) => tags(list, "li").map(text));
        const [range] = classed(view, "segments");
        const [, , year] = tags(range, "button");
        year.listeners.click();
        console.log(JSON.stringify({
          legends, strokes: strokes()[0], before: before.points, after: points(),
          pressed: tags(range, "button").map((button) => button.attributes["aria-pressed"]),
          sameTables: tables() === before.tables,
          empty: visiblePanel(answer.charts.euro[0].panel, answer.charts.days, "DAX", "2030-01-01"),
        }));
        """
    )

    assert result["legends"][0][:3] == ["Depot", "MSCI World", "DAX"]
    assert result["strokes"] == [
        "stroke: var(--categorical-1)", "stroke: var(--categorical-2)",
        "stroke: var(--categorical-6)", "stroke: var(--neutral-ink-secondary)",
    ]
    assert result["pressed"] == ["false", "false", "true"]
    value, gain, index = result["before"]
    assert result["after"][:2] == [53, 53]
    assert value == gain == index == result["after"][2]
    assert result["sameTables"]
    assert all(series["x"] == series["text"] == [] for series in result["empty"]["series"])
    assert result["empty"]["overlays"] == []


def test_rendite_without_a_result_shows_only_the_message():
    """#362 AC4: no result and no server both end in one note, without a JavaScript error."""
    result = _rendite(
        """
        const missing = await show({ available: false, message: "Noch nicht berechnet" });
        globalThis.fetch = async () => { throw new TypeError("offline"); };
        const offline = performanceView();
        await new Promise(setImmediate);
        console.log(JSON.stringify([text(missing), tags(missing, "table").length, text(offline)]));
        """
    )

    assert result[:2] == ["Noch nicht berechnet", 0]
    assert result[2] and "wird geladen" not in result[2]


def test_rendite_shows_start_note_right_after_data_date_when_present():
    """#597 AC2, AC4: start_note renders once below the data date, and never without it."""
    note_text = "Ab 03.06.2024: frühere Käufe und Verkäufe zählen nicht."
    result = _rendite(
        f"""
        const without = await show(answer);
        const withStart = await show({{ ...answer, start_note: {json.dumps(note_text)} }});
        const notes = (view) => classed(view, "note").map(text);
        console.log(JSON.stringify({{ without: notes(without), withStart: notes(withStart) }}));
        """
    )

    assert note_text not in result["without"]
    assert result["withStart"][:2] == ["Stand 23.10.2026", note_text]
    assert result["withStart"].count(note_text) == 1


@pytest.mark.parametrize("stored", [True, False])
def test_bestand_links_to_rendite_only_with_a_stored_result(stored):
    """#362 AC4: the line below the key figures is left out without a result."""
    answer = _demo_answer("/api/depot?period=heute")
    if not stored:
        answer["total_result"] = None

    result = _run(
        "depot.js", "depotView",
        f"""
        const answer = {json.dumps(answer)};
        {_RENDITE_HARNESS.replace("performanceView()", "depotView()")}
        const view = await show(answer);
        console.log(JSON.stringify(classed(view, "total-result").map((line) => [
          text(line), tags(line, "a").map((link) => link.attributes.href),
        ])));
        """,
    )

    assert result == ([[
        "Gesamtergebnis seit dem ersten Kauf: +510,00 EUR (Stand 23.10.2026) · Rendite ansehen",
        ["#/depot/rendite"],
    ]] if stored else [])


def _risiko(body: str) -> object:
    """Run ``body`` with ``riskView``, the demo answer ``answer`` and the page harness."""
    answer = json.dumps(_demo_answer("/api/depot/risk"))
    harness = _RENDITE_HARNESS.replace("performanceView()", "riskView()")
    return _run("depot-risk.js", "riskView", f"const answer = {answer};\n{harness}{body}")


def test_risiko_draws_the_seven_parts_in_order_from_the_demo_answer():
    """#365 AC1: key figures, concentration, leverage, stress, contribution, holding and reports."""
    result = _risiko(
        """
        const view = await show(answer);
        const [kpis] = classed(view, "performance");
        console.log(JSON.stringify({
          headings: tags(view, "h2").map(text),
          kpis: classed(kpis, "kpi-label").map(text),
          notes: classed(view, "note").map(text),
          tables: classed(view, "figures").map((table) => table.attributes["aria-label"]),
          names: classed(view, "bar-name").map(text),
          bars: classed(view, "share-bar").map((bar) => tags(bar, "rect")[0].attributes.width),
          cases: classed(view, "bar-list").flatMap((list) => classed(list, "kpi")).map(text),
          marked: classed(view, "badge").map(text),
          handbook: classed(view, "hints").length,
          marks: classed(view, "term").map(text),
        }));
        """
    )

    assert result["headings"] == [
        "Klumpen", "Hebelprodukte", "Rückschläge", "Risikobeitrag je Basiswert",
        "Haltedauer je Kauf", "Nächste Quartalszahlen",
    ]
    assert result["kpis"][:3] == [
        "Drei größte Basiswerte", "Schwankung pro Jahr, Depot", "Schwankung pro Jahr, MSCI World",
    ]
    assert "nicht addiert" in result["notes"][0]
    assert result["tables"] == ["Hebelprodukte", "Nächste Quartalszahlen"]
    # By underlying, by category, the risk contributions, then the purchases oldest first.
    assert result["names"][:6] == [
        "Demo-Aktie A", "Demo-Fonds B", "Demo-Technologie", "Demo-Welt",
        "Demo-Aktie A", "Demo-Fonds B",
    ]
    assert result["names"][6] == "Demo-Aktie Aüber 24 Monate"
    assert result["names"][-1] == "Demo-Hebelprodukt E"
    assert len(result["bars"]) == 6
    assert result["bars"][0].startswith("83.76") and result["bars"][0].endswith("%")
    assert len(result["cases"]) == 5
    for part in ("Basiswerte fallen um 20 %", "-525,22 EUR", "-24,09 %", "Betroffen: Demo-Aktie A"):
        assert part in result["cases"][0]
    assert result["marked"] == ["über 24 Monate"] * 4
    # #398 AC3, AC5: tiles, headings and the two columns; "Aktie", "Termin" and the names have none.
    assert result["handbook"] == 0
    assert result["marks"] == [
        "Drei größte Basiswerte", "Schwankung pro Jahr, Depot", "Schwankung pro Jahr, MSCI World",
        "Schwankung ohne Hebelprodukte", "Schwächste Woche", "Kursrisiko der Hebelprodukte",
        "Klumpen", "Kursrisiko", "Bei +1 % im Basiswert", "Rückschläge", "Risikobeitrag je Basiswert",
        "Haltedauer je Kauf",
    ]


def test_risiko_marks_negative_bars_and_replaces_empty_parts_with_their_sentence():
    """#365 AC2, AC4: an outlined bar with words; no products and no result show text only."""
    result = _risiko(
        """
        answer.concentration[0].rows[0].mark = "netto short";
        answer.leverage.table = { ...answer.leverage.table, rows: [], empty: "Keine Hebelprodukte im Depot." };
        const view = await show(answer);
        const missing = await show({ available: false, message: "Noch nicht berechnet" });
        console.log(JSON.stringify({
          badges: classed(view, "badge").map(text).filter((one) => one !== "über 24 Monate"),
          outlined: classed(view, "outlined").length,
          tables: classed(view, "figures").map((table) => table.attributes["aria-label"]),
          sentence: classed(view, "note").map(text).includes("Keine Hebelprodukte im Depot."),
          missing: [text(missing), tags(missing, "h2").length],
        }));
        """
    )

    assert result == {
        "badges": ["netto short"],
        "outlined": 1,
        "tables": ["Nächste Quartalszahlen"],
        "sentence": True,
        "missing": ["Noch nicht berechnet", 0],
    }


# ---------------------------------------------------------------------------
# Issue #549: report session, archival consent, Claude import and detail view
# ---------------------------------------------------------------------------

REPORT_ID_SAMPLE = "a" * 32


def _synthetic_session_payload(**overrides: object) -> dict:
    """Return a synthetic ``GET /api/reports/auth/session`` response."""
    base: dict[str, object] = {
        "authenticated": True,
        "owner": True,
        "auth_configured": True,
        "writer_enabled": True,
        "expires_at": "2026-12-31T18:00:00+00:00",
        "csrf_token": "synthetic-csrf-token-value",
        "archival_notice": {
            "version": 1,
            "text": (
                "Diese Einschätzung wird dauerhaft im privaten Berichtsarchiv gespeichert "
                "(abrufbar für Geräte im privaten Netz; Löschen nur nach ausdrücklicher Bestätigung)."
            ),
        },
    }
    base.update(overrides)
    return base


def _synthetic_preview_payload(**overrides: object) -> dict:
    """Return a synthetic ``POST /api/reports/import/preview`` response."""
    base: dict[str, object] = {
        "preview_token": "t" * 43,
        "expires_at": "2026-12-31T12:10:00+00:00",
        "payload_sha256": "b" * 64,
        "origin": "claude_import",
        "origin_label": "Claude-Import (extern)",
        "run_id": "run-synth-1",
        "completed_at": "2026-12-31T11:55:00+00:00",
        "as_of": "2026-12-31",
        "name": "Synthetik AG",
        "listing": {
            "name": "Synthetik AG",
            "symbol": "SYN.DE",
            "venue": "XETRA",
            "currency": "EUR",
            "isin": None,
            "share_form": "ordinary",
            "identity_status": "provisional",
        },
        "summary": [{"text": "Solide Bilanz <script>alert(1)</script>.", "source_ids": ["s1"]}],
        "opportunities": [{"text": "Wachsender Cashflow.", "source_ids": ["s1"]}],
        "risks": [{"text": "Kundendichte.", "source_ids": ["s2"]}],
        "metrics": {
            "latest_annual_revenue": {
                "label": "Letzter Jahresumsatz",
                "display_value": "1.200,50 EUR",
                "value": "1200.5",
                "unit": "EUR",
                "period": {"label": "GJ 2026", "start": "2026-01-01", "end": "2026-12-31"},
                "provenance": "Geschäftsbericht",
                "as_of": "2026-12-31",
                "source_ids": ["s1"],
                "reason": None,
            },
            "eligible_fcf": {
                "label": "Freier Cashflow (DCF)",
                "display_value": "n. v.",
                "value": None,
                "unit": None,
                "period": None,
                "provenance": "n. v.",
                "as_of": "2026-12-31",
                "source_ids": [],
                "reason": "Nicht ausgewiesen",
            },
        },
        "sources": [
            {
                "id": "s1",
                "kind": "filing",
                "label": "Jahresbericht 2026",
                "url": "https://example.invalid/bericht",
                "published_at": "2026-12-30",
                "reference": "S. 12",
            },
            {
                "id": "s2",
                "kind": "web",
                "label": "Unsicherer Link",
                "url": "javascript:alert(1)",
                "published_at": None,
                "reference": None,
            },
        ],
        "scenarios": {
            "status": "available",
            "origin": "claude_import",
            "as_of": "2026-12-31",
            "results": {
                "cautious": {
                    "label": "Vorsichtig", "display_value": "80,00 EUR je Aktie",
                    "value_per_share": "80", "unit": "EUR/share", "source_ids": ["s1"],
                },
                "base": {
                    "label": "Basis", "display_value": "100,00 EUR je Aktie",
                    "value_per_share": "100", "unit": "EUR/share", "source_ids": ["s1"],
                },
                "optimistic": {
                    "label": "Optimistisch", "display_value": "125,00 EUR je Aktie",
                    "value_per_share": "125", "unit": "EUR/share", "source_ids": ["s1"],
                },
            },
            "note": "Synthetisches Beispiel.",
        },
        "dcf_origin": "claude_import",
        "watchlist_effect": {
            "action": "enqueue_membership_intent",
            "creates_report": True,
            "creates_intent": True,
            "creates_replica_op": True,
            "identity_status": "provisional",
            "existing_report_id": None,
            "note": (
                "Ein Bericht und ein unverifizierter Watchlist-Eintrag (ausstehend) sowie ein "
                "unabhängiger R2-Abgleich werden vorgemerkt."
            ),
        },
        "note": "Vorschau erstellt keinen Bericht und keine Watchlist-Aktion.",
    }
    base.update(overrides)
    return base


def _synthetic_detail_payload(watchlist: dict, replica: dict | None = None) -> dict:
    """Return a synthetic ``GET /api/reports/<id>`` detail payload."""
    preview = _synthetic_preview_payload()
    return {
        "report_id": REPORT_ID_SAMPLE,
        "version": 1,
        "origin": "web_assessment",
        "origin_label": "Web-Einschätzung",
        "run_id": "assessment-ORCL-1",
        "payload_sha256": "c" * 64,
        "timestamps": {
            "completed_at": "2026-12-31T12:00:00+00:00",
            "as_of": "2026-12-31",
            "archived_at": "2026-12-31T12:01:00+00:00",
        },
        "listing": preview["listing"],
        "identity": {"status": "provisional"},
        "summary": preview["summary"],
        "opportunities": preview["opportunities"],
        "risks": preview["risks"],
        "metrics": preview["metrics"],
        "sources": preview["sources"],
        "scenarios": preview["scenarios"],
        "dcf_origin": "web_assessment",
        "latest_dcf_revision": 1,
        "dcf_revisions": [
            {
                "revision_number": 1,
                "calculated_at": "2026-12-31T12:05:00+00:00",
            },
        ],
        "watchlist_linked": watchlist.get("membership_state") == "present",
        "statuses": {
            "local": {
                "status": "saved",
                "label": "Lokal gespeichert",
                "version": 1,
                "archived_at": "2026-12-31T12:01:00+00:00",
            },
            "replica": replica or {
                "status": "pending",
                "label": "R2-Abgleich ausstehend",
                "reason": None,
            },
            "watchlist": watchlist,
        },
    }


def _js_modules(names: dict[str, str], body: str) -> object:
    """Import multiple modules from ``static/js/`` with the fake DOM and run ``body``."""
    imports = "\n".join(
        f"const {{ {exports} }} = await import({json.dumps((STATIC_DIR / 'js' / file).as_uri())});"
        for file, exports in names.items()
    )
    return run_js(f"await import({json.dumps(FAKE_DOM.as_uri())});\n{imports}\n{body}")


def test_firebase_web_adapter_uses_memory_and_supports_both_methods():
    """#559 AC3: initialize the injected modular SDK in memory and clear after each login."""
    result = _run(
        "auth/firebase.js", "loadFirebase",
        """
        const calls = [];
        const memory = {};
        const resolver = {};
        const auth = {};
        let verified = true;
        const credential = (method) => ({
          user: { emailVerified: verified, getIdToken: async () => "synthetic-" + method },
        });
        const sdk = {
          inMemoryPersistence: memory, browserPopupRedirectResolver: resolver,
          GoogleAuthProvider: class {},
          initializeAuth: (app, config) => {
            calls.push([app, config.persistence === memory, Object.keys(config)]);
            return auth;
          },
          signInWithPopup: (state, provider, popupResolver) => {
            calls.push([state === auth, provider instanceof sdk.GoogleAuthProvider, popupResolver === resolver]);
            return credential("google");
          },
          signInWithEmailAndPassword: (state, email, password) => {
            calls.push([state === auth, email, password]);
            return credential("password");
          },
          signOut: async (state) => { calls.push(["clear", state === auth]); },
          createUserWithEmailAndPassword: async (state, email, password) => {
            calls.push(["register", state === auth, email, password]);
            state.currentUser = "synthetic-user";
          },
          sendEmailVerification: async (user, action) => { calls.push(["verify", user, action]); },
          sendPasswordResetEmail: async (state, email, action) => {
            calls.push(["reset", state === auth, email, action]);
          },
        };
        const apps = { initializeApp: (config) => { calls.push(config); return "synthetic-app"; } };
        const provider = await loadFirebase(
          { project: "fake-project", apiKey: "fake-public-key", returnUrl: "https://landing.example.test/" },
          async () => [apps, sdk]);
        const google = await provider.google();
        await provider.clear();
        const password = await provider.password("test@example.test", "synthetic-password");
        await provider.clear();
        const signIns = calls.splice(0);
        verified = false;
        const unverified = [await provider.google(), await provider.password("test@example.test", "synthetic-password")];
        calls.splice(0);
        await provider.register("new@example.test", "synthetic-password");
        await provider.sendVerification();
        await provider.reset("new@example.test");
        console.log(JSON.stringify({
          calls: signIns, mails: calls, google, password, unverified, language: auth.languageCode,
        }));
        """,
    )
    assert result == {
        "calls": [
            {"projectId": "fake-project", "authDomain": "fake-project.firebaseapp.com", "apiKey": "fake-public-key"},
            ["synthetic-app", True, ["persistence"]], [True, True, True], ["clear", True],
            [True, "test@example.test", "synthetic-password"], ["clear", True],
        ],
        "mails": [
            ["register", True, "new@example.test", "synthetic-password"],
            ["verify", "synthetic-user", {"url": "https://landing.example.test/"}],
            ["reset", True, "new@example.test", {"url": "https://landing.example.test/"}],
        ],
        "google": "synthetic-google", "password": "synthetic-password", "unverified": [None, None], "language": "de",
    }


@pytest.mark.parametrize(("scenario", "message", "steps"), [
    ("success", "Angemeldet", ["load", "password", "exchange", "clear", "resume"]),
    ("cancel", "Anmeldung abgebrochen.", ["load", "google", "clear"]),
    ("blocked", "Das Google-Fenster wurde blockiert.", ["load", "google", "clear"]),
    ("denied", "Anmeldung fehlgeschlagen.", ["load", "google", "exchange", "clear"]),
    ("bad-exchange", "Anmeldung fehlgeschlagen.", ["load", "google", "exchange", "clear"]),
    ("status-failure", "Angemeldet", ["load", "google", "exchange", "clear", "resume"]),
    ("missing", "Anmeldung derzeit nicht verfügbar.", []),
    ("load-failure", "Anmeldung konnte nicht geladen werden.", ["load"]),
    ("clear-failure", "Anmeldung fehlgeschlagen.", ["load", "google", "exchange", "clear", "reload"]),
    ("signed-in", "Angemeldet", ["resume"]),
])
def test_public_login_locks_actions_and_reports_generic_results(scenario, message, steps):
    """#559 AC1–AC4: only the auth API runs, retries stay public and exchange clears transient state."""
    result = _run(
        "auth/login.js", "mountLogin",
        "const scenario = " + json.dumps(scenario) + ";\n" + """
        const elements = {};
        document.getElementById = (id) => elements[id] ??= document.createElement("test");
        const get = (name) => document.getElementById("auth-" + name);
        const calls = [];
        const steps = [];
        let settleExchange;
        const pending = new Promise((resolve) => { settleExchange = resolve; });
        globalThis.location = { reload() { steps.push("reload"); } };
        globalThis.fetch = async (path, options) => {
          calls.push([path, options]);
          if (options.method === "POST") {
            steps.push("exchange");
            await pending;
            return Response.json(scenario === "denied" || scenario === "bad-exchange"
              ? {detail: "synthetic-sensitive-error"} : { authenticated: true, owner: true },
              { status: scenario === "denied" ? 401 : 200 });
          }
          if (scenario === "status-failure" && calls.length === 1) return Response.json(null);
          return Response.json({ authenticated: scenario === "signed-in", owner: true, csrf_token: "synthetic-proof" });
        };
        const panel = { dataset: {project: "fake-project", apiKey: scenario === "missing" ? "" : "fake-public-key"} };
        await mountLogin(panel, (state) => { steps.push("resume"); return state.owner ? "Angemeldet" : "Fehler"; },
          async () => {
            steps.push("load");
            if (scenario === "load-failure") throw new Error("synthetic-sensitive-error");
            return {
              async google() {
                steps.push("google");
                if (scenario === "cancel") throw {code: "auth/popup-closed-by-user"};
                if (scenario === "blocked") throw {code: "auth/popup-blocked"};
                return "synthetic-id";
              },
              async password(email, password) {
                if (email === "test@example.test" && password === "synthetic-password") steps.push("password");
                return "synthetic-id";
              },
              async clear() {
                steps.push("clear");
                if (scenario === "clear-failure") throw new Error("synthetic-sensitive-error");
              },
            };
          });
        const before = [...steps];
        const initialMessage = get("message").textContent;
        get("email").value = "test@example.test";
        get("password").value = "synthetic-password";
        const submit = () => get("form").listeners.submit({preventDefault() {}});
        const click = () => get("google").listeners.click();
        const attempt = scenario === "success" ? submit() : click();
        await new Promise((resolve) => setImmediate(resolve));
        const busy = [get("actions").attributes["aria-busy"], get("message").textContent, get("google").disabled];
        if (scenario === "success") await Promise.all([submit(), click()]);
        settleExchange();
        await attempt;
        console.log(JSON.stringify({
          before, busy, calls, steps, initialMessage, message: get("message").textContent,
          focused: document.activeElement === get("google"), signedIn: get("actions").hidden === true,
        }));
        """,
    )
    assert result["steps"] == steps
    assert result["before"] == (["resume"] if scenario == "signed-in" else [])
    assert result["message"].startswith(message)
    assert result["signedIn"] == (scenario in {"success", "signed-in", "status-failure"})
    assert all(path == "/api/auth/session" and opts["cache"] == "no-store" for path, opts in result["calls"])
    posts = [options for _, options in result["calls"] if options.get("method") == "POST"]
    assert len(posts) == steps.count("exchange")
    if posts:
        assert posts[0]["redirect"] == "error"
        assert posts[0]["headers"] == {"Content-Type": "application/json", "X-CSRF-Token": "synthetic-proof"}
        assert json.loads(posts[0]["body"]) == {"id_token": "synthetic-id"}
    if scenario == "success":
        assert result["busy"] == ["true", "Anmeldung läuft …", True]
    if scenario == "status-failure":
        assert result["initialMessage"] == "Anmeldung derzeit nicht verfügbar. Bitte versuche es erneut."
    if scenario in {"cancel", "blocked", "denied", "load-failure"}:
        assert result["focused"]


# Public account views with a fake provider: `failures` names the error code one operation answers with,
# `snapshot()` is everything the page shows or holds and `logged` catches any console output.
_ACCOUNT_HARNESS = """
const elements = {};
document.getElementById = (id) => elements[id]
  ??= Object.assign(document.createElement("test"), { value: "", textContent: "" });
const get = (name) => document.getElementById("auth-" + name);
const logged = [];
const print = console.log;
for (const level of ["log", "info", "warn", "error", "debug"]) console[level] = (...args) => logged.push(args);
const calls = [];
const requests = [];
const failures = {};
let verified = true;
let gate = null;
globalThis.location = { reload() { calls.push("reload"); } };
globalThis.fetch = async (path, options) => {
  requests.push([path, options.method ?? "GET", options.body ?? ""]);
  return Response.json({ authenticated: options.method === "POST", owner: false, csrf_token: "synthetic-proof" });
};
const act = async (name, ...args) => {
  calls.push([name, ...args]);
  await gate;
  if (failures[name]) throw Object.assign(new Error("synthetic-sensitive-error"), { code: failures[name] });
};
const token = () => (verified ? "synthetic-id" : null);
const provider = {
  google: async () => { await act("google"); return token(); },
  password: async (email) => { await act("password", email); return token(); },
  register: (email, secret) => act("register", email, secret === "synthetic-password"),
  sendVerification: () => act("sendVerification"),
  reset: (email) => act("reset", email),
  clear: () => act("clear"),
};
const panel = { dataset: { project: "fake-project", apiKey: "fake-public-key" } };
await mountLogin(panel, () => "Für dieses Konto ist kein Depot verfügbar.", async () => provider);
const click = (name) => get(name).listeners.click();
const send = (name) => get(name).listeners.submit({ preventDefault() {} });
const fill = (values) => { for (const [name, value] of Object.entries(values)) get(name).value = value; };
const register = (values = {}) => {
  fill({ "new-email": "new@example.test", "new-password": "synthetic-password", "new-repeat": "synthetic-password",
    ...values });
  return send("register-form");
};
const shown = () => ["actions", "register-form", "pending", "recovery-form"].filter((name) => get(name).hidden === false);
const text = (name) => get(name).textContent;
const names = () => calls.map((call) => call[0]);
const posts = () => requests.filter(([, method]) => method === "POST");
const snapshot = () => Object.entries(elements).map(([id, element]) => [id, element.textContent, element.value]);
const leaks = () => JSON.stringify([snapshot(), logged, requests])
  .match(/synthetic-(password|sensitive-error)/g) ?? [];
"""


def _account_views(body: str) -> dict:
    """Run ``body`` against the mounted public views with an offline fake provider."""
    return _run("auth/login.js", "mountLogin", _ACCOUNT_HARNESS + body)


def test_registration_names_the_fields_to_correct_without_calling_the_provider():
    """#560 AC1: local validation hints at each field and focuses the first one to fix."""
    result = _account_views(
        """
        click("register");
        const heading = [shown(), text("heading"), document.activeElement === get("heading")];
        const attempts = [];
        for (const values of [
          { "new-email": "not-an-address", "new-password": "short", "new-repeat": "" },
          { "new-password": "synthetic-password", "new-repeat": "other-password" },
        ]) {
          fill(values);
          get("new-email").value ||= "new@example.test";
          await send("register-form");
          attempts.push({
            hints: ["new-email", "new-password", "new-repeat"].map((name) => text(name + "-error")),
            invalid: ["new-email", "new-password", "new-repeat"].map((name) => get(name).attributes["aria-invalid"]),
            focused: ["new-email", "new-repeat"].find((name) => document.activeElement === get(name)),
            message: text("message"),
          });
          get("new-email").value = "new@example.test";
        }
        click("register-cancel");
        print(JSON.stringify({ heading, attempts, calls, after: [shown(), get("new-email").value,
          get("new-password").value, text("new-repeat-error")] }));
        """
    )
    assert result["heading"] == [["register-form"], "Konto erstellen", True]
    first, second = result["attempts"]
    assert "name@example.de" in first["hints"][0] and "zu kurz" in first["hints"][1]
    assert first["hints"][2] and first["invalid"] == ["true", "true", "true"]
    assert first["focused"] == "new-email" and first["message"] == "Bitte korrigiere die markierten Felder."
    assert second["hints"][:2] == ["", ""] and second["hints"][2]
    assert second["invalid"] == ["false", "false", "true"] and second["focused"] == "new-repeat"
    assert result["calls"] == [] and result["after"] == [["actions"], "", "", ""]


def test_registration_creates_one_account_then_waits_for_a_fresh_verified_sign_in():
    """#560 AC1/AC2: one SDK call per submission, no data before verification, exactly one exchange."""
    result = _account_views(
        """
        click("register");
        let open;
        gate = new Promise((resolve) => { open = resolve; });
        const first = register({ "new-email": " new@example.test " });
        await new Promise((resolve) => setImmediate(resolve));
        const busy = [get("register-submit").disabled, get("register-cancel").disabled];
        const again = register();
        click("register-cancel");
        open();
        await Promise.all([first, again]);
        gate = null;
        const created = { shown: shown(), heading: text("heading"), address: text("pending-email"),
          message: text("message"), calls: calls.splice(0), posts: posts().length,
          passwords: [get("new-password").value, get("new-repeat").value] };

        await click("back");
        const returned = { shown: shown(), calls: calls.splice(0), address: text("pending-email") };

        verified = false;
        fill({ email: "new@example.test", password: "synthetic-password" });
        await send("form");
        const unverified = { shown: shown(), message: text("message"), calls: names(), posts: posts().length,
          password: get("password").value };
        calls.splice(0);

        await click("back");
        calls.splice(0);
        verified = true;
        fill({ email: "new@example.test", password: "synthetic-password" });
        await Promise.all([send("form"), send("form"), click("google")]);
        await send("form");
        print(JSON.stringify({ busy, created, returned, unverified, verified: {
          calls: names(), posts: posts(), message: text("message"), shown: shown() }, leaks: leaks() }));
        """
    )
    assert result["busy"] == [True, True]
    assert result["created"] == {
        "shown": ["pending"], "heading": "E-Mail bestätigen", "address": "new@example.test",
        "message": "E-Mail gesendet. Prüfe auch den Spam-Ordner.",
        "calls": [["register", "new@example.test", True], ["sendVerification"]], "posts": 0, "passwords": ["", ""],
    }
    assert result["returned"] == {"shown": ["actions"], "calls": [["clear"]], "address": ""}
    assert result["unverified"] == {
        "shown": ["pending"], "message": "Deine E-Mail-Adresse ist noch nicht bestätigt.",
        "calls": ["password"], "posts": 0, "password": "",
    }
    assert result["verified"]["calls"] == ["password", "clear"]
    assert result["verified"]["posts"] == [["/api/auth/session", "POST", '{"id_token":"synthetic-id"}']]
    assert result["verified"]["shown"] == []
    assert result["verified"]["message"] == "Für dieses Konto ist kein Depot verfügbar."
    assert result["leaks"] == []


def test_verification_resend_is_bounded_and_survives_throttling_and_expired_links():
    """#560 AC2: visible feedback per attempt, three sent mails at most, failures stay retryable."""
    result = _account_views(
        """
        click("register");
        failures.sendVerification = "auth/too-many-requests";
        await register();
        const first = [shown(), text("message")];
        const attempts = [];
        for (const code of ["auth/too-many-requests", "auth/network-request-failed", "", "", ""]) {
          failures.sendVerification = code;
          await click("resend");
          attempts.push([text("message"), get("resend").disabled]);
        }
        const limit = [document.activeElement === get("back")];
        await click("resend");
        await click("back");
        verified = false;
        fill({ email: "new@example.test", password: "synthetic-password" });
        await send("form");
        print(JSON.stringify({ first, attempts, limit, disabled: get("resend").disabled, returned: text("message"),
          sent: names().filter((name) => name === "sendVerification").length, leaks: leaks() }));
        """
    )
    throttled = "Zu viele Versuche. Warte ein paar Minuten und versuche es erneut."
    unsent = "Die E-Mail konnte nicht gesendet werden. Bitte versuche es erneut."
    sent = "E-Mail gesendet. Prüfe auch den Spam-Ordner. "
    assert result["first"] == [["pending"], throttled]
    assert result["attempts"] == [
        [throttled, False], [unsent, False], [sent + "Erneut senden geht noch 2-mal.", False],
        [sent + "Erneut senden geht noch 1-mal.", False], [sent + "Erneut senden ist jetzt ausgeschöpft.", True],
    ]
    assert result["limit"] == [True] and result["disabled"] is True
    assert result["returned"] == "Deine E-Mail-Adresse ist noch nicht bestätigt. Erneut senden ist jetzt ausgeschöpft."
    assert result["sent"] == 6 and result["leaks"] == []


@pytest.mark.parametrize(("operation", "code", "message"), [
    ("register", "auth/email-already-in-use", "Mit dieser Adresse konnte kein Konto erstellt werden."),
    ("register", "auth/too-many-requests", "Zu viele Versuche."),
    ("register", "auth/internal-error", "Registrierung fehlgeschlagen."),
    ("register", "auth/weak-password", "Bitte korrigiere das Passwort."),
    ("register", "auth/password-does-not-meet-requirements", "Bitte korrigiere das Passwort."),
    ("register", "auth/invalid-email", "Bitte korrigiere die E-Mail-Adresse."),
    ("google", "auth/account-exists-with-different-credential", "Diese Anmeldeart passt nicht zu deinem Konto."),
    ("password", "auth/too-many-requests", "Zu viele Versuche."),
])
def test_provider_refusals_stay_generic_and_never_join_accounts(operation, code, message):
    """#560 AC4: own texts only, no exchange or linking, and passwords leave the page."""
    result = _account_views(
        f"const operation = {json.dumps(operation)};\nfailures[operation] = {json.dumps(code)};\n" + """
        if (operation === "register") {
          click("register");
          await register();
        } else if (operation === "google") {
          await click("google");
        } else {
          fill({ email: "test@example.test", password: "synthetic-password" });
          await send("form");
        }
        print(JSON.stringify({ message: text("message"), shown: shown(), calls: names(), posts: posts(),
          focused: ["new-email", "new-password", "register-submit", "google", "submit"]
            .find((name) => document.activeElement === get(name)), leaks: leaks() }));
        """
    )
    field = {"auth/weak-password": "new-password", "auth/password-does-not-meet-requirements": "new-password",
             "auth/invalid-email": "new-email"}.get(code)
    assert result["message"].startswith(message)
    assert result["shown"] == (["register-form"] if operation == "register" else [])
    assert result["calls"] == ([operation] if operation == "register" else [operation, "clear"])
    trigger = {"register": "register-submit", "password": "submit"}.get(operation, operation)
    assert result["focused"] == (field or trigger)
    assert result["posts"] == [] and result["leaks"] == []


def test_recovery_answers_known_and_unknown_addresses_alike_and_cancel_clears_inputs():
    """#560 AC3: one outward confirmation, safe retry after refusals, empty fields on return."""
    result = _account_views(
        """
        click("forgot");
        const heading = [shown(), text("heading")];
        const recover = async (address, code = "") => {
          failures.reset = code;
          fill({ "recovery-email": address });
          await send("recovery-form");
          return snapshot().map(([id, shownText, value]) => [id, shownText, value && "typed"]);
        };
        const outcomes = [];
        for (const code of ["", "auth/user-not-found", "auth/user-disabled"]) {
          outcomes.push(await recover("test@example.test", code));
        }
        const sent = text("message");
        const refusals = [];
        for (const code of ["auth/too-many-requests", "auth/unauthorized-continue-uri"]) {
          await recover("test@example.test", code);
          refusals.push([text("message"), get("recovery-submit").disabled, get("recovery-email").value]);
        }
        const count = calls.length;
        await recover("not-an-address");
        const invalid = [text("recovery-email-error"), calls.length === count];
        click("recovery-cancel");
        const cancelled = [shown(), text("message"), get("recovery-email").value, text("recovery-email-error")];
        fill({ email: "test@example.test", password: "synthetic-password" });
        windowListeners.pagehide();
        print(JSON.stringify({ heading, outcomes, sent, refusals, invalid, cancelled,
          hidden: [get("email").value, get("password").value], posts: posts(), leaks: leaks() }));
        """
    )
    assert result["heading"] == [["recovery-form"], "Passwort zurücksetzen"]
    known, unknown, disabled = result["outcomes"]
    assert known == unknown == disabled
    assert result["sent"].startswith("Falls zu dieser Adresse ein Konto besteht")
    assert result["refusals"] == [
        ["Zu viele Versuche. Warte ein paar Minuten und versuche es erneut.", False, "test@example.test"],
        ["Die Anfrage ist fehlgeschlagen. Bitte versuche es erneut.", False, "test@example.test"],
    ]
    assert result["invalid"][0] and result["invalid"][1] is True
    assert result["cancelled"] == [["actions"], "", "", ""]
    assert result["hidden"] == ["", ""]
    assert result["posts"] == [] and result["leaks"] == []


def test_api_never_caches_private_paths_and_posts_raw_verbatim():
    """#549 AC4: private report/ad-hoc calls bypass the ETag cache and send raw JSON unchanged."""
    result = _run(
        "api.js",
        "api, post, postRaw, clearPrivateCache",
        """
        const calls = [];
        globalThis.fetch = async (path, options = {}) => {
          calls.push({ path, method: options.method ?? "GET", cache: options.cache ?? null,
            headers: options.headers ?? {}, body: options.body ?? null });
          return new Response('{"ok": true}', { headers: { ETag: '"private-v1"' } });
        };
        const raw = '{"a":1,"a":2}';
        await api("/api/reports");
        await api("/api/reports");
        await api("/api/reports/auth/session");
        await api("/api/adhoc/requests/abc");
        await postRaw("/api/reports/import/preview", raw, "application/json", { "X-Report-CSRF": "tok" });
        await post("/api/reports/auth/logout", {}, { "X-Report-CSRF": "tok" });
        clearPrivateCache();
        console.log(JSON.stringify(calls));
        """,
    )

    assert all(call["cache"] == "no-store" for call in result)
    assert all("If-None-Match" not in call["headers"] for call in result)
    assert result[4]["body"] == '{"a":1,"a":2}'
    assert result[4]["headers"]["X-Report-CSRF"] == "tok"
    assert result[5]["method"] == "POST"


def test_hosted_api_posts_use_the_current_owner_csrf_proof():
    """#558 AC3: a dashboard write carries an owner proof, and a member cannot submit."""
    result = _run(
        "api.js",
        "post",
        """
        document.documentElement = { dataset: { hosted: "true" } };
        const calls = [];
        let session = { owner: true, csrf_token: "proof-one" };
        globalThis.fetch = async (path, options = {}) => {
          calls.push([path, options.method ?? "GET", options.cache ?? null, options.headers ?? {}]);
          return new Response(JSON.stringify(path === "/api/auth/session" ? session : { queued: true }));
        };
        await post("/api/requests", {});
        session = { owner: true, csrf_token: "proof-two" };
        await post("/api/adhoc/requests", {}, { "X-Adhoc-Capability": "synthetic" });
        session = { owner: false, csrf_token: "member-proof" };
        const denied = await post("/api/requests", {}).catch((error) => error.status);
        console.log(JSON.stringify({ calls, denied }));
        """,
    )

    assert result == {
        "calls": [
            ["/api/auth/session", "GET", "no-store", {}],
            ["/api/requests", "POST", None, {"Content-Type": "application/json", "X-CSRF-Token": "proof-one"}],
            ["/api/auth/session", "GET", "no-store", {}],
            ["/api/adhoc/requests", "POST", "no-store", {
                "Content-Type": "application/json", "X-CSRF-Token": "proof-two", "X-Adhoc-Capability": "synthetic",
            }],
            ["/api/auth/session", "GET", "no-store", {}],
        ],
        "denied": 403,
    }


def test_report_session_controls_and_signout_clear_private_state():
    """#549 AC3/AC4: auth bar hides in demo, omits CSRF from snapshot and clears private state on sign-out."""
    owner_session = _synthetic_session_payload()
    result = _js_modules(
        {
            "report-session.js": (
                "getReportSession, loadReportSession, mountReportBar, onPrivateClear, "
                "reportWriteHeaders, signOutReportSession"
            ),
        },
        f"""
        const stored = [];
        const storage = new Proxy({{}}, {{ get: (_, name) => (...args) => stored.push([name, args]) }});
        Object.defineProperty(globalThis, "localStorage", {{ value: storage, configurable: true }});
        Object.defineProperty(globalThis, "sessionStorage", {{ value: storage, configurable: true }});
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;

        const answers = [
          () => new Response(JSON.stringify({{ detail: "Not Found" }}), {{ status: 404 }}),
          () => new Response(JSON.stringify({json.dumps(_synthetic_session_payload(authenticated=False, owner=False, csrf_token=None))})),
          () => new Response(JSON.stringify({json.dumps(owner_session)})),
          () => new Response(JSON.stringify({{ authenticated: false }})),
        ];
        const sent = [];
        globalThis.fetch = async (path, options = {{}}) => {{
          sent.push({{ path, method: options.method ?? "GET", csrf: options.headers?.["X-Report-CSRF"] ?? null }});
          return answers.shift()();
        }};

        let cleared = 0;
        onPrivateClear(() => {{ cleared += 1; }});
        const bar = document.createElement("div");
        mountReportBar(bar);
        await new Promise(setImmediate);
        const demoHidden = Boolean(bar.hidden);

        await loadReportSession({{ force: true }});
        const reader = {{
          text: text(bar),
          links: all(bar, "a").map((a) => [text(a), a.attributes.href]),
        }};

        await loadReportSession({{ force: true }});
        const snap = getReportSession();
        const ownerHasCsrfHeader = reportWriteHeaders()["X-Report-CSRF"] === "synthetic-csrf-token-value";
        const ownerBar = text(bar);

        const out = await signOutReportSession();
        const afterSnap = getReportSession();
        const afterHeaders = reportWriteHeaders();
        console.log(JSON.stringify({{
          demoHidden, reader, ownerBar, ownerHasCsrfHeader,
          snapHasCsrf: "csrf_token" in snap || "csrfToken" in snap,
          out, afterOwner: afterSnap.owner, afterCanWrite: afterSnap.canWrite,
          afterHeaders, cleared, stored, sent,
        }}));
        """,
    )

    assert result["demoHidden"] is True
    assert "Nur Lesezugriff" in result["reader"]["text"]
    assert result["reader"]["links"] == [
        ["Berichte", "#/berichte"],
        ["Claude-Import", "#/import"],
        ["Anmelden", "/api/reports/auth/login"],
    ]
    assert "Besitzer angemeldet" in result["ownerBar"]
    assert result["ownerHasCsrfHeader"] is True
    assert result["snapHasCsrf"] is False
    assert result["out"]["ok"] is True
    assert (result["afterOwner"], result["afterCanWrite"], result["afterHeaders"]) == (False, False, {})
    assert result["cleared"] == 1
    assert result["stored"] == []
    assert result["sent"][-1] == {
        "path": "/api/reports/auth/logout",
        "method": "POST",
        "csrf": "synthetic-csrf-token-value",
    }


@pytest.mark.parametrize(
    ("watchlist", "expected_badge", "expected_state"),
    [
        ({"status": "pending", "label": "Watchlist-Übertragung ausstehend", "membership_state": "absent"},
         "Ausstehend", "pending"),
        ({"status": "done", "last_outcome": "already_present", "label": "Watchlist-Übertragung abgeschlossen",
          "membership_state": "present"}, "Vorhanden", "present"),
        ({"status": "done", "last_outcome": "written", "label": "Watchlist-Übertragung abgeschlossen",
          "membership_state": "present"}, "Hinzugefügt", "added"),
        ({"status": "failed", "last_outcome": "conflict", "label": "Watchlist-Übertragung pausiert",
          "reason": "Mehrdeutiges Symbol", "membership_state": "ambiguous"}, "Prüfung nötig", "review"),
    ],
)
def test_adhoc_archival_consent_consequence_and_distinct_statuses(
    adhoc_answers, watchlist, expected_badge, expected_state,
):
    """#549 AC1: owner sees consequence before consent, sends archival_notice + CSRF, sees separate statuses."""
    owner_session = _synthetic_session_payload()
    detail = _synthetic_detail_payload(watchlist)
    result = _js_modules(
        {
            "report-session.js": "loadReportSession, signOutReportSession",
            "adhoc.js": ADHOC_EXPORTS,
        },
        ADHOC_BROWSER
        + ADHOC_PARTS
        + f"""
        const answers = {json.dumps(adhoc_answers)};
        const ownerSession = {json.dumps(owner_session)};
        const detail = {json.dumps(detail)};
        const reportId = {json.dumps(REPORT_ID_SAMPLE)};
        const extraHeaders = [];
        const baseFetch = globalThis.fetch;
        globalThis.fetch = async (path, options = {{}}) => {{
          extraHeaders.push({{ path, method: options.method ?? "GET", csrf: options.headers?.["X-Report-CSRF"] ?? null }});
          if (path === "/api/reports/auth/session") return reply(ownerSession);
          if (path === "/api/reports/auth/logout") return reply({{ authenticated: false }});
          if (path === `/api/reports/${{reportId}}`) return reply(detail);
          return baseFetch(path, options);
        }};
        const route = (path) => {{
          if (path.endsWith("/valuation")) return reply(answers.report);
          if (path.endsWith("/scenarios")) return reply(answers.proposal);
          if (path.endsWith("/result")) return reply({{ result: path.includes("/assessment-")
            ? answers.assessment : answers.facts }});
          if (path.includes("/assessment-")) return reply(status("done", {{
            archive: {{ state: "saved", report_id: reportId, code: null, reason: null }},
          }}));
          return reply(status("done"));
        }};
        await loadReportSession({{ force: true }});
        await load("orcl");
        open("ORCL", {{ live: true }});
        await settle();
        const beforeConsent = text(page);
        const named = (label) => all(page, "button").find((node) => text(node) === label);
        const button = named("Analyse anfordern");
        const modelBox = all(all(page, "label").find((l) => text(l).startsWith("Ich stimme zu")), "input")[0];
        const archiveBox = all(all(page, "label").find((l) => text(l).startsWith("Ich habe den Hinweis")), "input")[0];
        const initiallyDisabled = button.disabled;
        modelBox.checked = true;
        modelBox.listeners.change({{ target: modelBox }});
        const onlyModelDisabled = button.disabled;
        archiveBox.checked = true;
        archiveBox.listeners.change({{ target: archiveBox }});
        const bothEnabled = !button.disabled;
        await button.listeners.click();
        await settle();
        const afterSaved = text(page);
        const badges = all(page, "span")
          .filter((node) => node.attributes.class === "badge")
          .map((node) => [node.attributes["data-state"], text(node)]);
        const detailLinks = all(page, "a")
          .map((a) => a.attributes.href)
          .filter((href) => href?.startsWith("#/berichte/"));
        const sentAssessment = requests.find((r) => r.method === "POST" && r.sent?.kind === "assessment");
        const assessmentHeader = extraHeaders.find(
          (r) => r.method === "POST" && r.path === "/api/adhoc/requests" && r.csrf,
        );
        await signOutReportSession();
        const afterSignOut = text(page);
        console.log(JSON.stringify({{
          beforeConsent, initiallyDisabled, onlyModelDisabled, bothEnabled,
          sentAssessment: sentAssessment?.sent, hasCsrf: Boolean(assessmentHeader?.csrf),
          afterSaved, badges, detailLinks, afterSignOut,
          tickersAfterSignOut: adhocTickers(),
        }}));
        """,
    )

    assert "dauerhaft im privaten Berichtsarchiv gespeichert" in result["beforeConsent"]
    assert "Nur Fakten laden legt keinen Bericht und keinen Watchlist-Auftrag an." in result["beforeConsent"]
    assert (result["initiallyDisabled"], result["onlyModelDisabled"], result["bothEnabled"]) == (True, True, True)
    assert result["sentAssessment"] == {
        "kind": "assessment", "ticker": "ORCL", "facts_id": "facts-ORCL-1",
        "consent": True, "archival_notice": True,
    }
    assert result["hasCsrf"] is True
    assert "Bericht gespeichert" in result["afterSaved"]
    assert "Lokaler Speicher" in result["afterSaved"]
    assert "R2-Abgleich" in result["afterSaved"]
    assert "Watchlist" in result["afterSaved"]
    assert [expected_state, expected_badge] in result["badges"]
    assert result["detailLinks"] == [f"#/berichte/{REPORT_ID_SAMPLE}"]
    assert "Sitzung beendet" in result["afterSignOut"]
    assert result["tickersAfterSignOut"] == []


@pytest.mark.parametrize(
    ("session_overrides", "expected_fragment"),
    [
        ({"authenticated": False, "owner": False, "csrf_token": None}, "Nur Lesezugriff"),
        ({"writer_enabled": False}, "Schreibzugriffe auf Berichte sind derzeit deaktiviert"),
        ({"auth_configured": False, "authenticated": False, "owner": False, "csrf_token": None},
         "Besitzeranmeldung ist nicht eingerichtet"),
    ],
)
def test_adhoc_blocks_assessment_writes_for_non_owner_or_disabled_writer(
    adhoc_answers, session_overrides, expected_fragment,
):
    """#549 AC3: private readers and disabled writers see clear notices without an assessment button."""
    session = _synthetic_session_payload(**session_overrides)
    result = _js_modules(
        {"report-session.js": "loadReportSession", "adhoc.js": ADHOC_EXPORTS},
        ADHOC_BROWSER
        + ADHOC_PARTS
        + f"""
        const answers = {json.dumps(adhoc_answers)};
        const baseFetch = globalThis.fetch;
        globalThis.fetch = async (path, options = {{}}) => {{
          if (path === "/api/reports/auth/session") return reply({json.dumps(session)});
          return baseFetch(path, options);
        }};
        const route = (path) => path.endsWith("/result")
          ? reply({{ result: answers.facts }}) : reply(status("done"));
        const named = (label) => all(page, "button").find((node) => text(node) === label);
        await loadReportSession({{ force: true }});
        await load("orcl");
        open("ORCL", {{ live: true }});
        await settle();
        console.log(JSON.stringify({{
          shown: text(page),
          hasButton: Boolean(named("Analyse anfordern")),
          loginLinks: all(page, "a").map((a) => a.attributes.href).filter((h) => h?.includes("/auth/login")),
        }}));
        """,
    )

    assert expected_fragment in result["shown"]
    assert result["hasButton"] is False
    if expected_fragment == "Nur Lesezugriff":
        assert result["loginLinks"] == ["/api/reports/auth/login"]


def test_adhoc_shows_pending_and_unsaved_without_claiming_saved(adhoc_answers):
    """#549 AC3: pending and unsaved archive states never display 'Bericht gespeichert'."""
    owner_session = _synthetic_session_payload()
    result = _js_modules(
        {"report-session.js": "loadReportSession", "adhoc.js": ADHOC_EXPORTS},
        ADHOC_BROWSER
        + ADHOC_PARTS
        + f"""
        const answers = {json.dumps(adhoc_answers)};
        const states = [
          {{ state: "pending", report_id: null, code: null, reason: null }},
          {{ state: "unsaved", report_id: null, code: "storage_busy", reason: "Speicher ist belegt." }},
        ];
        const baseFetch = globalThis.fetch;
        globalThis.fetch = async (path, options = {{}}) => {{
          if (path === "/api/reports/auth/session") return reply({json.dumps(owner_session)});
          return baseFetch(path, options);
        }};
        let current = states[0];
        const route = (path) => {{
          if (path.endsWith("/result")) return reply({{ result: path.includes("/assessment-")
            ? answers.assessment : answers.facts }});
          if (path.includes("/assessment-")) return reply(status("done", {{ archive: current }}));
          return reply(status("done"));
        }};
        const named = (label) => all(page, "button").find((node) => text(node) === label);
        await loadReportSession({{ force: true }});
        await load("orcl");
        open("ORCL", {{ live: true }});
        await settle();
        const modelBox = all(all(page, "label").find((l) => text(l).startsWith("Ich stimme zu")), "input")[0];
        const archiveBox = all(all(page, "label").find((l) => text(l).startsWith("Ich habe den Hinweis")), "input")[0];
        modelBox.checked = true;
        archiveBox.checked = true;
        modelBox.listeners.change({{ target: modelBox }});
        await named("Analyse anfordern").listeners.click();
        await settle();
        const pendingText = text(page);

        current = states[1];
        await named("Status erneut prüfen").listeners.click();
        await settle();
        const unsavedText = text(page);
        console.log(JSON.stringify({{ pendingText, unsavedText }}));
        """,
    )

    assert "Archivierung ausstehend" in result["pendingText"]
    assert "Bericht gespeichert" not in result["pendingText"]
    assert "Archivierung fehlgeschlagen" in result["unsavedText"]
    assert "Speicher ist belegt." in result["unsavedText"]
    assert "ohne das Modell neu zu starten" in result["unsavedText"]
    assert "Bericht gespeichert" not in result["unsavedText"]


def test_import_preview_confirm_cancel_double_submit_and_safe_errors():
    """#549 AC2/AC3/AC4: preview shows all required fields, cancel discards, double submit runs once, bad file stays safe."""
    owner_session = _synthetic_session_payload()
    preview = _synthetic_preview_payload()
    confirm_answer = {
        "report_id": REPORT_ID_SAMPLE,
        "origin": "claude_import",
        "run_id": "run-synth-1",
        "created": True,
        "archived_at": "2026-12-31T12:02:00+00:00",
        "identity_status": "provisional",
        "watchlist_intent": {"intent_id": "i" * 32, "status": "pending"},
        "replica_op": {"op_id": "r" * 32, "generation": 1, "op_type": "upsert", "status": "pending"},
        "payload_sha256": "b" * 64,
    }
    result = _js_modules(
        {
            "report-session.js": "loadReportSession, signOutReportSession",
            "report-import.js": "importView, clearImportState",
        },
        f"""
        const ownerSession = {json.dumps(owner_session)};
        const preview = {json.dumps(preview)};
        const confirmAnswer = {json.dumps(confirm_answer)};
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const named = (label) => all(page, "button").find((n) => text(n) === label);
        const reply = (body, status = 200) => new Response(JSON.stringify(body), {{ status }});
        const realTimeout = setTimeout;
        const settle = () => new Promise((resolve) => realTimeout(resolve, 40));

        const sent = [];
        let previewMode = "valid";
        let releaseConfirm;
        globalThis.fetch = async (path, options = {{}}) => {{
          sent.push({{ path, method: options.method ?? "GET", csrf: options.headers?.["X-Report-CSRF"] ?? null,
            body: options.body ?? null }});
          if (path === "/api/reports/auth/session") return reply(ownerSession);
          if (path === "/api/reports/auth/logout") return reply({{ authenticated: false }});
          if (path === "/api/reports/import/preview") {{
            if (previewMode === "bad") {{
              return reply({{
                detail: "Ungültiges Berichtsformat.",
                errors: [{{ code: "missing_field", field: "summary", message: "Pflichtfeld fehlt." }}],
              }}, 422);
            }}
            if (previewMode === "deleted") {{
              return reply({{ ...preview, watchlist_effect: {{
                action: "deleted_replay",
                creates_report: false,
                creates_intent: false,
                creates_replica_op: false,
                identity_status: null,
                existing_report_id: null,
                note: "Der Bericht zu diesem Lauf wurde bereits gelöscht und wird nicht erneut angelegt.",
              }} }});
            }}
            return reply(preview);
          }}
          if (path === "/api/reports/import/confirm") {{
            if (previewMode === "deleted") return reply({{}}, 409);
            await new Promise((resolve) => {{ releaseConfirm = resolve; }});
            return reply(confirmAnswer);
          }}
          return reply({{}}, 404);
        }};

        await loadReportSession({{ force: true }});
        const page = document.createElement("main");
        page.page = true;
        page.replaceChildren(importView({{ href: "#/start", name: "Start" }}));
        await settle();

        const fileInput = all(page, "input").find((i) => i.attributes.type === "file");
        const submitPreview = () => all(page, "form")[0].listeners.submit({{ preventDefault() {{}} }});

        // 1. Bad file returns safe field error without echoing private text.
        previewMode = "bad";
        fileInput.files = [{{ name: "bad.json", size: 42, text: async () => '{{"secret":"PRIVATE_MARKER"}}' }}];
        await submitPreview();
        const badText = text(page);

        // 2. Oversized file rejected before upload.
        const beforeOversize = sent.length;
        fileInput.files = [{{ name: "big.json", size: 256 * 1024 + 1, text: async () => "PRIVATE_BIG" }}];
        await submitPreview();
        const oversizeSent = sent.length - beforeOversize;
        const oversizeText = text(page);

        // 3. Valid file -> preview -> cancel discards cleanly without calling confirm.
        previewMode = "valid";
        fileInput.files = [{{ name: "good.json", size: 120, text: async () => '{{"run_id":"run-synth-1"}}' }}];
        await submitPreview();
        const previewText = text(page);
        const sourceLinks = all(page, "a")
          .filter((a) => a.attributes.target === "_blank")
          .map((a) => [text(a), a.attributes.href ?? null]);
        await named("Abbrechen").listeners.click();
        const afterCancel = text(page);
        const confirmsAfterCancel = sent.filter((r) => r.path.endsWith("/confirm")).length;

        // 4. Deleted replay -> conflict message and no confirmation, even on a forced click.
        previewMode = "deleted";
        fileInput.files = [{{ name: "deleted.json", size: 120, text: async () => '{{"run_id":"run-synth-1"}}' }}];
        await submitPreview();
        const deletedText = text(page);
        const deletedBox = all(page, "input").find((i) => i.attributes.id === "import-confirm-check");
        const deletedButton = named("Import bestätigen und speichern");
        const deletedBoxHidden = !deletedBox;
        const deletedButtonDisabled = deletedButton.getAttribute("disabled") !== null;
        await deletedButton.listeners.click();
        const confirmsAfterDeleted = sent.filter((r) => r.path.endsWith("/confirm")).length;
        await named("Abbrechen").listeners.click();

        // 5. Valid file -> preview -> confirm -> rapid double click only submits once.
        previewMode = "valid";
        fileInput.files = [{{ name: "good.json", size: 120, text: async () => '{{"run_id":"run-synth-1"}}' }}];
        await submitPreview();
        const confirmBox = all(page, "input").find((i) => i.attributes.id === "import-confirm-check");
        confirmBox.checked = true;
        confirmBox.listeners.change({{ target: confirmBox }});
        const confirmButton = named("Import bestätigen und speichern");
        const firstClick = confirmButton.listeners.click();
        const secondClick = confirmButton.listeners.click();
        await settle();
        releaseConfirm();
        await Promise.all([firstClick, secondClick]);
        await settle();
        const confirmCalls = sent.filter((r) => r.path.endsWith("/confirm"));
        const resultText = text(page);
        const detailLinks = all(page, "a")
          .map((a) => a.attributes.href)
          .filter((h) => h?.startsWith("#/berichte/"));

        console.log(JSON.stringify({{
          badText, oversizeSent, oversizeText, previewText, sourceLinks,
          afterCancel, confirmsAfterCancel,
          deletedText, deletedBoxHidden, deletedButtonDisabled, confirmsAfterDeleted,
          confirmCount: confirmCalls.length,
          confirmHasCsrf: Boolean(confirmCalls[0]?.csrf),
          resultText, detailLinks,
        }}));
        """,
    )

    assert "Ungültiges Berichtsformat." in result["badText"]
    assert "summary: Pflichtfeld fehlt." in result["badText"]
    assert "PRIVATE_MARKER" not in result["badText"]
    assert result["oversizeSent"] == 0
    assert "256 KiB" in result["oversizeText"]
    assert "PRIVATE_BIG" not in result["oversizeText"]
    for part in (
        "Externe Analyse (von Ihnen bereitgestellt)",
        "für vorhandene Geräte im privaten Netz lesbar",
        "Synthetik AG",
        "SYN.DE · XETRA · EUR",
        "31.12.2026",
        "Solide Bilanz <script>alert(1)</script>.",
        "Claude-Import (extern)",
        "Vorläufig (ungeprüft)",
        "Neuer Bericht + Watchlist-Auftrag",
        "100,00 EUR je Aktie",
    ):
        assert part in result["previewText"]
    assert result["sourceLinks"] == [["Jahresbericht 2026", "https://example.invalid/bericht"]]
    assert "Vorschau verworfen" in result["afterCancel"]
    assert result["confirmsAfterCancel"] == 0
    assert "Konflikt – Speicherung gesperrt" in result["deletedText"]
    assert "wurde bereits gelöscht" in result["deletedText"]
    assert "Export für einen anderen Lauf" in result["deletedText"]
    assert "Identitätsstatus" not in result["deletedText"]
    assert "Vorhandenen Bericht öffnen" not in result["deletedText"]
    assert result["deletedBoxHidden"] is True
    assert result["deletedButtonDisabled"] is True
    assert result["confirmsAfterDeleted"] == 0
    assert result["confirmCount"] == 1
    assert result["confirmHasCsrf"] is True
    assert "Bericht gespeichert" in result["resultText"]
    assert "Lokaler Speicher" in result["resultText"]
    assert "R2-Abgleich" in result["resultText"]
    assert "Watchlist" in result["resultText"]
    assert result["detailLinks"] == [f"#/berichte/{REPORT_ID_SAMPLE}"]


def test_router_and_report_detail_keep_history_and_pdf_read_only():
    """#549 AC1/AC3: #/import and #/berichte/<id> work without changing the 8 main tabs or offering writes."""
    detail = _synthetic_detail_payload({
        "status": "done",
        "last_outcome": "written",
        "label": "Watchlist-Übertragung abgeschlossen",
        "membership_state": "present",
    })
    result = _js_modules(
        {"router.js": "TABS, parseRoute", "shell.js": "showRoute"},
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const reportId = {json.dumps(REPORT_ID_SAMPLE)};
        globalThis.fetch = async (path) => {{
          if (path === `/api/reports/${{reportId}}`) return new Response(JSON.stringify({json.dumps(detail)}));
          if (path === "/api/reports/auth/session") return new Response(JSON.stringify({json.dumps(
            _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None),
          )}));
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        view.page = true;

        showRoute(`#/berichte/${{reportId}}`, tabbar, view);
        await new Promise((resolve) => setTimeout(resolve, 40));
        const activeTabs = tabbar.children.filter((a) => a.attributes["aria-current"]).length;
        const detailLinks = all(view, "a").map((a) => [text(a), a.attributes.href ?? null]);
        const detailButtons = all(view, "button").map(text);
        const detailText = text(view);

        showRoute("#/berichte/not-hex", tabbar, view);
        const badIdText = text(view);

        showRoute("#/import", tabbar, view);
        await new Promise((resolve) => setTimeout(resolve, 40));
        const importText = text(view);

        console.log(JSON.stringify({{
          tabCount: TABS.length,
          activeTabs,
          detailLinks,
          detailButtons,
          detailText,
          badIdText,
          importText,
          badRouteFallsBack: parseRoute("#/berichte").tab.id,
        }}));
        """,
    )

    assert result["tabCount"] == 8
    assert result["activeTabs"] == 0
    assert result["detailButtons"] == []
    assert ["Als PDF herunterladen", f"/api/reports/{REPORT_ID_SAMPLE}/pdf"] in result["detailLinks"]
    assert ["PDF laden", f"/api/reports/{REPORT_ID_SAMPLE}/pdf?revision=1"] in result["detailLinks"]
    assert ["Jahresbericht 2026", "https://example.invalid/bericht"] in result["detailLinks"]
    assert all("javascript:" not in (href or "") for _, href in result["detailLinks"])
    assert "Synthetik AG" in result["detailText"]
    assert "Hinzugefügt" in result["detailText"]
    assert "Ungültige Berichtskennung." in result["badIdText"]
    assert "Nur Lesezugriff" in result["importText"]
    assert result["badRouteFallsBack"] == "berichte"


def test_watchlist_status_prioritizes_active_and_compact_done_states():
    """#549: retried intents stay pending over stale last_outcome; replay done omits false review badge."""
    result = _js_modules(
        {"report-status.js": "watchlistStatusView"},
        """
        const retried = watchlistStatusView({ status: "pending", last_outcome: "refused" });
        const replayDone = watchlistStatusView({ intent_id: "a".repeat(32), status: "done" });
        const absentDone = watchlistStatusView({ status: "done", membership_state: "absent" });
        const presentDone = watchlistStatusView({ status: "done", membership_state: "present" });
        console.log(JSON.stringify({ retried, replayDone, absentDone, presentDone }));
        """,
    )
    assert (result["retried"]["key"], result["retried"]["badge"]) == ("pending", "Ausstehend")
    assert (result["replayDone"]["key"], result["replayDone"]["badge"]) == ("none", "Abgeschlossen")
    assert (result["absentDone"]["key"], result["absentDone"]["badge"]) == ("review", "Prüfung nötig")
    assert (result["presentDone"]["key"], result["presentDone"]["badge"]) == ("present", "Vorhanden")


def test_adhoc_session_error_and_import_signout_race_and_verified_preview(adhoc_answers):
    """#549: session error shows retry; sign-out drops in-flight preview; verified replay shows Geprüft."""
    owner_session = _synthetic_session_payload()
    preview_payload = {
        "preview_token": "tok_race_test",
        "expires_at": "2026-12-20T12:10:00+00:00",
        "origin": "claude_import",
        "origin_label": "Claude-Import (extern)",
        "completed_at": "2026-12-20T11:30:00Z",
        "as_of": "2026-12-19",
        "name": "Synthetik AG",
        "listing": {"name": "Synthetik AG", "symbol": "SYN", "venue": "XETRA", "currency": "EUR"},
        "summary": [], "opportunities": [], "risks": [], "metrics": {}, "sources": [],
        "scenarios": {"status": "unavailable", "origin": "unavailable", "reason": "n. v."},
        "dcf_origin": "unavailable",
        "watchlist_effect": {"action": "unchanged_replay", "identity_status": "verified"},
    }
    result = _js_modules(
        {
            "report-session.js": "loadReportSession, signOutReportSession",
            "report-import.js": "importView",
            "adhoc.js": ADHOC_EXPORTS,
        },
        ADHOC_BROWSER
        + ADHOC_PARTS
        + f"""
        const answers = {json.dumps(adhoc_answers)};
        const ownerSession = {json.dumps(owner_session)};
        const previewPayload = {json.dumps(preview_payload)};
        let releasePreview = null;
        let holdPreview = true;
        let sessionMode = "error";
        const baseFetch = globalThis.fetch;
        globalThis.fetch = async (path, options = {{}}) => {{
          if (path === "/api/reports/auth/session") {{
            if (sessionMode === "error") {{
              return new Response(JSON.stringify({{ detail: "Sitzungsdienst ausgefallen." }}), {{ status: 500 }});
            }}
            return reply(ownerSession);
          }}
          if (path === "/api/reports/auth/logout") return reply({{ authenticated: false }});
          if (path === "/api/reports/import/preview") {{
            if (holdPreview) await new Promise((resolve) => {{ releasePreview = resolve; }});
            return reply(previewPayload);
          }}
          return baseFetch(path, options);
        }};
        const route = (path) => path.endsWith("/result")
          ? reply({{ result: answers.facts }}) : reply(status("done"));

        await loadReportSession({{ force: true }});
        await load("orcl");
        open("ORCL", {{ live: true }});
        await settle();
        const errorText = text(page);
        const hasRetry = all(page, "button").some((b) => text(b) === "Status erneut prüfen");
        const claimsUnconfigured = errorText.includes("Besitzeranmeldung ist nicht eingerichtet");

        sessionMode = "owner";
        await loadReportSession({{ force: true }});
        const view = importView();
        view.page = true;
        const previewInput = all(view, "input").find((i) => i.attributes.type === "file");
        const previewForm = all(view, "form")[0];
        previewInput.files = [{{ name: "export.json", size: 2, text: async () => "{{}}" }}];
        const previewRun = previewForm.listeners.submit({{ preventDefault() {{}} }});
        await settle();
        await signOutReportSession();
        releasePreview();
        await previewRun;
        await settle();
        const afterSignOutText = text(view);

        holdPreview = false;
        await loadReportSession({{ force: true }});
        const verifiedView = importView();
        verifiedView.page = true;
        const vInput = all(verifiedView, "input").find((i) => i.attributes.type === "file");
        const vForm = all(verifiedView, "form")[0];
        vInput.files = [{{ name: "export.json", size: 2, text: async () => "{{}}" }}];
        await vForm.listeners.submit({{ preventDefault() {{}} }});
        await settle();
        const verifiedText = text(verifiedView);

        console.log(JSON.stringify({{
          errorText, hasRetry, claimsUnconfigured,
          leakedPreview: afterSignOutText.includes("Vorschau der externen Analyse"),
          verifiedShown: verifiedText.includes("Geprüft"),
          provisionalShown: verifiedText.includes("Vorläufig (ungeprüft)"),
        }}));
        """,
    )
    assert result["hasRetry"] is True
    assert result["claimsUnconfigured"] is False
    assert "Anmeldestatus derzeit nicht verfügbar" in result["errorText"]
    assert result["leakedPreview"] is False
    assert result["verifiedShown"] is True
    assert result["provisionalShown"] is False


def test_api_build_query_and_fetch_report_history_no_store():
    """#550: buildQuery encodes parameters and fetchReportHistory bypasses the ETag cache."""
    result = _run(
        "api.js",
        "buildQuery, fetchReportHistory",
        """
        const calls = [];
        globalThis.fetch = async (path, options = {}) => {
          calls.push({ path, cache: options.cache ?? null, headers: options.headers ?? {} });
          if (path.includes("fail=1")) {
            return new Response(JSON.stringify({ detail: "Nicht verfügbar", code: "store_down" }), { status: 503 });
          }
          return new Response(JSON.stringify({ items: [], next_cursor: null }), {
            headers: { ETag: '"private-etag"' },
          });
        };
        const url = buildQuery("/api/reports", { symbol: "DEMOC", venue: "NMS", empty: "", missing: null });
        await fetchReportHistory({ symbol: "DEMOC", limit: 20 });
        let err = null;
        try {
          await fetchReportHistory({ fail: 1 });
        } catch (error) {
          err = { message: error.message, status: error.status, code: error.body?.code ?? null };
        }
        console.log(JSON.stringify({ url, calls, err }));
        """,
    )

    assert result["url"] == "/api/reports?symbol=DEMOC&venue=NMS"
    assert all(call["cache"] == "no-store" for call in result["calls"])
    assert all("If-None-Match" not in call["headers"] for call in result["calls"])
    assert result["err"] == {"message": "Nicht verfügbar", "status": 503, "code": "store_down"}


def test_report_archive_filters_pagination_and_reader_isolation():
    """Berichte shows company names and listing details, with filters and read-only access."""
    r_import = {
        "report_id": "1" * 32,
        "version": 1,
        "origin": "claude_import",
        "origin_label": "Claude-Import",
        "completed_at": "2026-12-30T10:00:00+00:00",
        "as_of": "2026-12-30",
        "archived_at": "2026-12-30T10:01:00+00:00",
        "name": "Synthetische <Firma> AG",
        "identity": {"symbol": "OLDIMP", "venue": "GER", "currency": "EUR", "status": "provisional"},
        "latest_dcf_revision": 2,
        "watchlist_linked": False,
        "statuses": {
            "local": {"status": "saved", "label": "Lokal gespeichert"},
            "replica": {"status": "acked", "label": "Gespiegelt"},
            "watchlist": {"status": "failed", "label": "Watchlist-Übertragung pausiert"},
        },
    }
    r_linked = {
        "report_id": "2" * 32,
        "version": 1,
        "origin": "web_assessment",
        "origin_label": "Web-Einschätzung",
        "completed_at": "2026-12-31T10:00:00+00:00",
        "as_of": "2026-12-31",
        "archived_at": "2026-12-31T10:01:00+00:00",
        "identity": {"symbol": "ACTV", "venue": "NMS", "currency": "USD", "status": "verified"},
        "latest_dcf_revision": None,
        "watchlist_linked": True,
        "statuses": {
            "local": {"status": "saved", "label": "Lokal gespeichert"},
            "replica": {"status": "pending", "label": "R2-Abgleich ausstehend"},
            "watchlist": {"status": "done", "label": "Abgeschlossen"},
        },
    }
    r_page2 = {**r_linked, "report_id": "3" * 32, "identity": {"symbol": "PAGE2", "venue": "NYQ", "currency": "USD", "status": "verified"}}
    reader_session = _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None)

    result = _js_modules(
        {"report-archive.js": "reportsArchiveView", "report-session.js": "loadReportSession"},
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const calls = [];
        globalThis.fetch = async (path) => {{
          calls.push(path);
          if (path === "/api/reports/auth/session") return new Response(JSON.stringify({json.dumps(reader_session)}));
          if (path.includes("cursor=page2")) {{
            return new Response(JSON.stringify({{ items: [{json.dumps(r_page2)}], next_cursor: null }}));
          }}
          if (path.startsWith("/api/reports?")) {{
            return new Response(JSON.stringify({{ items: [{json.dumps(r_import)}, {json.dumps(r_linked)}], next_cursor: "page2" }}));
          }}
          return new Response(JSON.stringify({{ detail: "unexpected" }}), {{ status: 500 }});
        }};
        await loadReportSession({{ force: true }});
        const view = reportsArchiveView("");
        view.page = true;
        await new Promise((resolve) => setTimeout(resolve, 40));
        const initialText = text(view);
        const headings = all(view, "h3").map(text);
        const buttons = all(view, "button").map(text);
        const removalAsked = initialText.includes("Auch die Berichte löschen?");

        const search = all(view, "input")[0];
        search.listeners.input({{ target: {{ value: "synthetische <firma>" }} }});
        const searchedHeadings = all(view, "h3").map(text);
        search.listeners.input({{ target: {{ value: "" }} }});

        const select = all(view, "select")[0];
        select.value = "removed";
        select.listeners.change({{ target: select }});
        const removedOnlyText = text(view);

        select.value = "unresolved";
        select.listeners.change({{ target: select }});
        const unresolvedText = text(view);

        select.value = "all";
        select.listeners.change({{ target: select }});
        const more = all(view, "button").find((b) => text(b) === "Weitere Berichte laden");
        more.listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const afterMoreText = text(view);

        console.log(JSON.stringify({{
          calls, buttons, removalAsked, headings, searchedHeadings,
          oldListingCount: initialText.split("OLDIMP · GER · EUR").length - 1,
          activeListingCount: initialText.split("ACTV · NMS · USD").length - 1,
          hasOldImport: initialText.includes("OLDIMP") && initialText.includes("Claude-Import"),
          removedOnlyHasOld: removedOnlyText.includes("OLDIMP"),
          removedOnlyHasActive: removedOnlyText.includes("ACTV"),
          unresolvedHasOld: unresolvedText.includes("OLDIMP"),
          afterMoreHasPage2: afterMoreText.includes("PAGE2"),
        }}));
        """,
    )

    assert all("/removal-decisions" not in call for call in result["calls"])
    assert result["removalAsked"] is False
    assert result["hasOldImport"] is True
    assert result["headings"] == ["Synthetische <Firma> AG", "ACTV · NMS · USD"]
    assert result["searchedHeadings"] == ["Synthetische <Firma> AG"]
    assert result["oldListingCount"] == result["activeListingCount"] == 1
    assert result["removedOnlyHasOld"] is True and result["removedOnlyHasActive"] is False
    assert result["unresolvedHasOld"] is True
    assert result["afterMoreHasPage2"] is True
    assert "Bericht löschen" not in result["buttons"]


def test_report_detail_revision_picker_safe_sources_and_stale_param():
    """#550 AC3: revision picker synchronizes date, scenario values and PDF href; sources stay safe."""
    base = _synthetic_detail_payload({"status": "done", "last_outcome": "written", "membership_state": "present"})
    long_url = "https://example.invalid/" + "very-long-segment-" * 6
    base["sources"] = [
        {"id": "S1", "kind": "filing", "label": "Sicherer Bericht", "url": long_url, "published_at": "2026-12-01"},
        {"id": "S2", "kind": "web", "label": "<script>alert(1)</script>", "url": "javascript:alert(1)"},
        {"id": "S3", "kind": "web", "label": "Creds", "url": "https://user:pass@example.invalid/x"},
    ]
    results = _synthetic_preview_payload()["scenarios"]["results"]
    results["base"].update(value_per_share="110", display_value="110,00 EUR je Aktie")
    base["dcf_revisions"] = [
        {
            "revision_number": 1,
            "revision_id": "a" * 32,
            "calculated_at": "2026-12-15T09:30:00+00:00",
            "scenarios": {
                "status": "available",
                "origin": "session_confirmed_inputs",
                "as_of": "2026-12-15",
                "results": results,
                "note": "Revisionsstand 1",
            },
        },
        {
            "revision_number": 2,
            "revision_id": "b" * 32,
            "calculated_at": "2026-12-20T14:00:00+00:00",
            "scenarios": {
                "status": "unavailable",
                "origin": "session_confirmed_inputs",
                "reason": "Daten für Revision 2 unvollständig.",
            },
        },
    ]
    reader_session = _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None)

    result = _js_modules(
        {"report-detail.js": "reportDetailView", "report-session.js": "loadReportSession"},
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const reportId = {json.dumps(REPORT_ID_SAMPLE)};
        globalThis.history = {{ replaceState: () => {{}} }};
        globalThis.fetch = async (path) => {{
          if (path === "/api/reports/auth/session") return new Response(JSON.stringify({json.dumps(reader_session)}));
          if (path === `/api/reports/${{reportId}}`) return new Response(JSON.stringify({json.dumps(base)}));
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};
        await loadReportSession({{ force: true }});
        const view = reportDetailView(reportId, null, "");
        view.page = true;
        await new Promise((resolve) => setTimeout(resolve, 40));

        const select = all(view, "select")[0];
        select.value = "1";
        select.listeners.change({{ target: select }});
        const rev1Links = all(view, "a").map((a) => [text(a), a.attributes.href ?? null]);
        const rev1Text = text(view);
        const localizedRows = all(view, "tr").filter((row) => row.children[0]?.attributes.scope === "row")
          .map((row) => row.children.slice(0, 2).map(text));

        select.value = "2";
        select.listeners.change({{ target: select }});
        const rev2Text = text(view);

        const staleView = reportDetailView(reportId, null, "revision=99");
        staleView.page = true;
        await new Promise((resolve) => setTimeout(resolve, 40));
        const staleText = text(staleView);

        console.log(JSON.stringify({{
          buttons: all(view, "button").length,
          rev1Links,
          localizedRows,
          rev1HasDate: rev1Text.includes("15.12.2026, 09:30 UTC"),
          rev2HasReason: rev2Text.includes("Daten für Revision 2 unvollständig."),
          staleWarns: staleText.includes("nicht verfügbar"),
          safeScriptText: rev1Text.includes("<script>alert(1)</script>"),
        }}));
        """,
    )

    assert result["buttons"] == 0
    assert result["localizedRows"] == [
        ["Letzter Jahresumsatz", "1.200,50 EUR"],
        ["Freier Cashflow (DCF)", "n. v."],
        ["Vorsichtig", "80,00 EUR je Aktie"],
        ["Basis", "110,00 EUR je Aktie"],
        ["Optimistisch", "125,00 EUR je Aktie"],
    ]
    assert result["rev1HasDate"] is True
    assert ["PDF für Revision 1 herunterladen", f"/api/reports/{REPORT_ID_SAMPLE}/pdf?revision=1"] in result["rev1Links"]
    assert ["Sicherer Bericht", long_url] in result["rev1Links"]
    assert all("javascript:" not in (href or "") for _, href in result["rev1Links"])
    assert all("user:pass" not in (href or "") for _, href in result["rev1Links"])
    assert result["rev2HasReason"] is True
    assert result["staleWarns"] is True
    assert result["safeScriptText"] is True


def test_report_detail_owner_retry_resolve_cancel_and_delete():
    """#550 AC4: owner retry without AI, resolve, cancel delete, confirm delete clears stale state."""
    detail = _synthetic_detail_payload({
        "intent_id": "d" * 32,
        "status": "failed",
        "label": "Watchlist-Übertragung pausiert",
        "reason": "Mehrdeutiges Symbol",
        "can_retry": True,
        "can_dismiss": True,
        "can_resolve": True,
        "membership_state": "absent",
        "resolution_options": [
            {"action": "retry", "label": "Retry"},
            {"action": "dismiss", "label": "Dismiss"},
            {
                "action": "associate_instrument",
                "label": "Zuordnen",
                "candidates": [{
                    "instrument_id": "XXDEMO000001",
                    "name": "Synthetik AG",
                    "symbol": "SYNT.DE",
                    "venue": "GER",
                    "currency": "EUR",
                    "isin": "XXDEMO000001",
                }],
            },
        ],
    })
    owner_session = _synthetic_session_payload()

    result = _js_modules(
        {"report-detail.js": "reportDetailView", "report-session.js": "loadReportSession"},
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const reportId = {json.dumps(REPORT_ID_SAMPLE)};
        const replaced = [];
        globalThis.history = {{ replaceState: (_, __, url) => replaced.push(url) }};
        const sent = [];
        globalThis.fetch = async (path, options = {{}}) => {{
          const method = options.method ?? "GET";
          const body = options.body ? JSON.parse(options.body) : null;
          sent.push({{ method, path, body, csrf: options.headers?.["X-Report-CSRF"] ?? null }});
          if (path === "/api/reports/auth/session") return new Response(JSON.stringify({json.dumps(owner_session)}));
          if (method === "GET" && path === `/api/reports/${{reportId}}`) {{
            return new Response(JSON.stringify({json.dumps(detail)}));
          }}
          if (method === "POST" && path.endsWith("/retry")) {{
            return new Response(JSON.stringify({{
              watchlist: {{ status: "pending", label: "Ausstehend", can_retry: false, can_dismiss: true, resolution_options: [] }},
              note: "Neuversuch ohne KI-Aufruf vorgemerkt.",
            }}));
          }}
          if (method === "POST" && path.endsWith("/resolve")) {{
            return new Response(JSON.stringify({{
              version: 2,
              identity: {{ status: "verified", verified_instrument_id: "XXDEMO000001" }},
              replica_op: {{ status: "pending", label: "R2-Abgleich ausstehend" }},
              watchlist: {{ status: "pending", label: "Ausstehend", can_retry: false, can_dismiss: true, resolution_options: [] }},
              note: "Instrument zugeordnet.",
            }}));
          }}
          if (method === "POST" && path.endsWith("/delete")) {{
            return new Response(JSON.stringify({{
              report_id: reportId,
              deleted: true,
              replica_op: {{ status: "pending", op_type: "delete", label: "R2-Löschung ausstehend" }},
              note: "Nur dieser Bericht wurde gelöscht; Sheet unverändert.",
            }}));
          }}
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};
        await loadReportSession({{ force: true }});
        const view = reportDetailView(reportId, null, "");
        view.page = true;
        await new Promise((resolve) => setTimeout(resolve, 40));

        // Cancel delete leaves detail unchanged.
        all(view, "button").find((b) => text(b) === "Bericht löschen").listeners.click();
        const confirmBtnBeforeCheck = all(view, "button").find((b) => text(b) === "Löschen bestätigen");
        const disabledBeforeCheck = Boolean(confirmBtnBeforeCheck.attributes.disabled === "" || confirmBtnBeforeCheck.attributes.disabled === true);
        all(view, "button").find((b) => text(b) === "Abbrechen").listeners.click();
        const stillShowingDetail = text(view).includes("Synthetik AG");

        // Retry without AI.
        all(view, "button").find((b) => text(b) === "Watchlist erneut versuchen").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));

        // Confirm delete.
        all(view, "button").find((b) => text(b) === "Bericht löschen").listeners.click();
        const delCheck = all(view, "input").find((i) => i.attributes.type === "checkbox");
        delCheck.checked = true;
        delCheck.listeners.change({{ target: delCheck }});
        all(view, "button").find((b) => text(b) === "Löschen bestätigen").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));

        console.log(JSON.stringify({{
          disabledBeforeCheck,
          stillShowingDetail,
          replaced,
          finalText: text(view),
          posts: sent.filter((s) => s.method === "POST"),
        }}));
        """,
    )

    assert result["disabledBeforeCheck"] is True
    assert result["stillShowingDetail"] is True
    assert result["replaced"] == ["#/berichte"]
    assert "Bericht gelöscht" in result["finalText"]
    assert "R2-Löschung ausstehend" in result["finalText"]
    assert [p["path"] for p in result["posts"]] == [
        f"/api/reports/{REPORT_ID_SAMPLE}/retry",
        f"/api/reports/{REPORT_ID_SAMPLE}/delete",
    ]
    assert result["posts"][1]["body"] == {"expected_version": 1, "confirmed": True}
    assert all(p["csrf"] == "synthetic-csrf-token-value" for p in result["posts"])


def test_report_detail_handles_stale_409_and_expired_401_without_faking_success():
    """#550 AC4: 409 shows conflict without clearing detail; 401 drops owner controls and prompts login."""
    detail = _synthetic_detail_payload({
        "intent_id": "d" * 32,
        "status": "failed",
        "label": "Pausiert",
        "can_retry": True,
        "can_dismiss": False,
        "resolution_options": [],
    })
    owner_session = _synthetic_session_payload()
    reader_session = _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None)

    result = _js_modules(
        {"report-detail.js": "reportDetailView", "report-session.js": "loadReportSession"},
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const reportId = {json.dumps(REPORT_ID_SAMPLE)};
        let step = 0;
        globalThis.fetch = async (path, options = {{}}) => {{
          if (path === "/api/reports/auth/session") {{
            return new Response(JSON.stringify(step < 2 ? {json.dumps(owner_session)} : {json.dumps(reader_session)}));
          }}
          if (options.method !== "POST" && path === `/api/reports/${{reportId}}`) {{
            return new Response(JSON.stringify({json.dumps(detail)}));
          }}
          if (path.endsWith("/retry")) {{
            step += 1;
            if (step === 1) {{
              return new Response(JSON.stringify({{ detail: "Veraltete Berichtsversion." }}), {{ status: 409 }});
            }}
            return new Response(JSON.stringify({{ detail: "Sitzung abgelaufen." }}), {{ status: 401 }});
          }}
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};
        await loadReportSession({{ force: true }});
        const view = reportDetailView(reportId, null, "");
        view.page = true;
        await new Promise((resolve) => setTimeout(resolve, 40));

        all(view, "button").find((b) => text(b) === "Watchlist erneut versuchen").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const after409 = text(view);

        all(view, "button").find((b) => text(b) === "Watchlist erneut versuchen").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const after401Text = text(view);
        const after401Buttons = all(view, "button").length;

        console.log(JSON.stringify({{ after409, after401Text, after401Buttons }}));
        """,
    )

    assert "Veraltete Berichtsversion." in result["after409"]
    assert "Synthetik AG" in result["after409"]
    assert "Besitzer-Sitzung ist abgelaufen" in result["after401Text"]
    assert result["after401Buttons"] == 0


def test_removal_decisions_banner_and_card_actions():
    """#550 AC5: owner removal prompt shows name, count, hal/R2 scope, safe defaults and reader isolation."""
    q_id = "e" * 32
    question = {
        "question_id": q_id,
        "membership_loss_key": "loss-1",
        "identity_key": "isin:XXDEMO000001",
        "symbol": "SYNT.DE",
        "venue": "GER",
        "currency": "EUR",
        "status": "pending",
        "deferred": False,
        "membership_state": "absent",
        "membership_ambiguous": False,
        "can_delete": True,
        "blocked_reason": None,
        "affected_report_ids": ["1" * 32, "2" * 32],
        "affected_reports": [
            {"report_id": "1" * 32, "version": 1, "name": "Synthetik AG", "completed_at": "2026-12-20T10:00:00+00:00"},
            {"report_id": "2" * 32, "version": 2, "name": "Synthetik AG", "completed_at": "2026-12-21T10:00:00+00:00"},
        ],
    }
    blocked_question = {
        **question,
        "question_id": "f" * 32,
        "can_delete": False,
        "membership_ambiguous": True,
        "blocked_reason": "Wieder in der Watchlist oder mehrdeutig.",
    }
    owner_session = _synthetic_session_payload()
    reader_session = _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None)

    result = _js_modules(
        {
            "report-removal.js": "createRemovalDecisionsSection, mountRemovalBanner",
            "report-session.js": "loadReportSession",
        },
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        let phase = "reader";
        const calls = [];
        globalThis.fetch = async (path, options = {{}}) => {{
          calls.push({{ path, method: options.method ?? "GET", body: options.body ? JSON.parse(options.body) : null }});
          if (path === "/api/reports/auth/session") {{
            return new Response(JSON.stringify(phase === "reader" ? {json.dumps(reader_session)} : {json.dumps(owner_session)}));
          }}
          if (path === "/api/reports/removal-decisions") {{
            return new Response(JSON.stringify({{ items: [{json.dumps(question)}] }}));
          }}
          if (path === "/api/reports/removal-decisions?include_deferred=true") {{
            return new Response(JSON.stringify({{ items: [{json.dumps(blocked_question)}] }}));
          }}
          if (options.method === "POST" && path.endsWith("/{q_id}")) {{
            return new Response(JSON.stringify({{
              action: "delete",
              deleted_report_ids: ["1".repeat(32), "2".repeat(32)],
              replica_ops: [{{ op_type: "delete", status: "pending", label: "R2-Löschung ausstehend" }}],
              note: "2 Berichte gelöscht.",
            }}));
          }}
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};

        const banner = document.createElement("div");
        mountRemovalBanner(banner);
        await loadReportSession({{ force: true }});
        await new Promise((resolve) => setTimeout(resolve, 40));
        const readerHidden = Boolean(banner.hidden);
        const readerCalls = calls.filter((c) => c.path.includes("removal-decisions")).length;

        phase = "owner";
        await loadReportSession({{ force: true }});
        await new Promise((resolve) => setTimeout(resolve, 40));
        const bannerText = text(banner);

        const sec = createRemovalDecisionsSection();
        await sec.refresh();
        const sectionText = text(sec.element);
        const buttons = all(sec.element, "button").map(text);

        // Open delete confirmation: must start unchecked and disabled.
        all(sec.element, "button").find((b) => text(b) === "Berichte löschen").listeners.click();
        const confirmBtn = all(sec.element, "button").find((b) => text(b) === "Löschen bestätigen");
        const startDisabled = Boolean(confirmBtn.attributes.disabled === "" || confirmBtn.attributes.disabled === true);
        // Find the confirmation checkbox specifically inside report-confirm-box:
        const box = all(sec.element, "div").find((d) => d.attributes.class === "report-confirm-box");
        const confirmCheck = all(box, "input")[0];
        confirmCheck.checked = true;
        confirmCheck.listeners.change({{ target: confirmCheck }});
        all(sec.element, "button").find((b) => text(b) === "Löschen bestätigen").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const afterDeleteText = text(sec.element);

        // Deferred + blocked question disables deletion.
        const deferredToggle = all(sec.element, "input").find((i) => i.attributes.type === "checkbox");
        deferredToggle.checked = true;
        deferredToggle.listeners.change({{ target: deferredToggle }});
        await new Promise((resolve) => setTimeout(resolve, 40));
        const blockedBtn = all(sec.element, "button").find((b) => text(b) === "Berichte löschen");
        const blockedDisabled = Boolean(blockedBtn.attributes.disabled === "" || blockedBtn.attributes.disabled === true);
        const blockedText = text(sec.element);

        console.log(JSON.stringify({{
          readerHidden, readerCalls, bannerText, sectionText, buttons,
          startDisabled, afterDeleteText, blockedDisabled, blockedText,
          deletePost: calls.find((c) => c.method === "POST"),
        }}));
        """,
    )

    assert result["readerHidden"] is True
    assert result["readerCalls"] == 0
    assert "Auch die Berichte löschen?" in result["bannerText"]
    assert "Synthetik AG" in result["bannerText"]
    assert "2 Berichte" in result["bannerText"]
    assert "hal und R2" in result["bannerText"]
    assert "Behalten" in result["buttons"]
    assert "Später" in result["buttons"]
    assert "Berichte löschen" in result["buttons"]
    assert result["startDisabled"] is True
    assert result["deletePost"]["body"]["versions"] == {"1" * 32: 1, "2" * 32: 2}
    assert "R2-Löschung ausstehend" in result["afterDeleteText"]
    assert result["blockedDisabled"] is True
    assert "Wieder in der Watchlist oder mehrdeutig." in result["blockedText"]


def test_removal_decisions_banner_sync_409_reload_401_notice_and_cleanup():
    """#550 review fixes: banner refreshes after decision, 409 reloads, 401 stays visible, detached stops."""
    q_id = "e" * 32
    question = {
        "question_id": q_id,
        "membership_loss_key": "loss-1",
        "identity_key": "isin:XXDEMO000001",
        "symbol": "SYNT.DE",
        "venue": "GER",
        "currency": "EUR",
        "status": "pending",
        "deferred": False,
        "membership_state": "absent",
        "membership_ambiguous": False,
        "can_delete": True,
        "blocked_reason": None,
        "affected_report_ids": ["1" * 32],
        "affected_reports": [
            {"report_id": "1" * 32, "version": 1, "name": "Synthetik AG", "completed_at": "2026-12-20T10:00:00+00:00"},
        ],
    }
    owner_session = _synthetic_session_payload()
    reader_session = _synthetic_session_payload(authenticated=False, owner=False, csrf_token=None)

    result = _js_modules(
        {
            "report-removal.js": "createRemovalDecisionsSection, mountRemovalBanner",
            "report-session.js": "loadReportSession",
        },
        f"""
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((c) => all(c, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        let phase = "open";
        let getCalls = 0;
        globalThis.fetch = async (path, options = {{}}) => {{
          if (path === "/api/reports/auth/session") {{
            return new Response(JSON.stringify(phase === "expired" ? {json.dumps(reader_session)} : {json.dumps(owner_session)}));
          }}
          if (path === "/api/reports/removal-decisions" && options.method !== "POST") {{
            getCalls += 1;
            const list = phase === "resolved" ? [] : [{json.dumps(question)}];
            return new Response(JSON.stringify({{ items: list }}));
          }}
          if (options.method === "POST" && path.endsWith("/{q_id}")) {{
            if (phase === "conflict") {{
              phase = "resolved";
              return new Response(JSON.stringify({{ detail: "Rückfrage ist nicht mehr offen." }}), {{ status: 409 }});
            }}
            if (phase === "expire-post") {{
              phase = "expired";
              return new Response(JSON.stringify({{ detail: "Sitzung abgelaufen." }}), {{ status: 401 }});
            }}
            phase = "resolved";
            return new Response(JSON.stringify({{
              action: "keep",
              deleted_report_ids: [],
              note: "Bericht bleibt erhalten.",
            }}));
          }}
          return new Response(JSON.stringify({{}}), {{ status: 404 }});
        }};

        const banner = document.createElement("div");
        const unmountBanner = mountRemovalBanner(banner);
        await loadReportSession({{ force: true }});
        await new Promise((resolve) => setTimeout(resolve, 40));
        const bannerBefore = Boolean(banner.hidden);

        const sec = createRemovalDecisionsSection();
        sec.element.page = true;
        await sec.refresh();
        all(sec.element, "button").find((b) => text(b) === "Berichte löschen").listeners.click();
        const singleDeleteText = text(sec.element);
        all(sec.element, "button").find((b) => text(b) === "Abbrechen").listeners.click();
        all(sec.element, "button").find((b) => text(b) === "Behalten").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const bannerAfterKeep = Boolean(banner.hidden);

        // Detach section: subsequent session change must not call GET for it again.
        sec.element.page = false;
        const callsBeforeDetachNotify = getCalls;
        await loadReportSession({{ force: true }});
        await new Promise((resolve) => setTimeout(resolve, 40));
        const extraCallsAfterDetach = getCalls - callsBeforeDetachNotify;

        // 409 conflict reloads stale card and keeps conflict message visible.
        phase = "conflict";
        const sec409 = createRemovalDecisionsSection();
        sec409.element.page = true;
        await sec409.refresh();
        all(sec409.element, "button").find((b) => text(b) === "Behalten").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const text409 = text(sec409.element);
        const keepButtons409 = all(sec409.element, "button").filter((b) => text(b) === "Behalten").length;

        // 401 on POST keeps expired-session alert + login link visible while removing owner buttons.
        phase = "expire-post";
        const sec401 = createRemovalDecisionsSection();
        sec401.element.page = true;
        await sec401.refresh();
        all(sec401.element, "button").find((b) => text(b) === "Behalten").listeners.click();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const hidden401 = Boolean(sec401.element.hidden);
        const text401 = text(sec401.element);
        const buttons401 = all(sec401.element, "button").length;
        const links401 = all(sec401.element, "a").map((a) => a.attributes.href);

        unmountBanner();
        console.log(JSON.stringify({{
          bannerBefore, bannerAfterKeep, singleDeleteText, extraCallsAfterDetach,
          text409, keepButtons409, hidden401, text401, buttons401, links401,
        }}));
        """,
    )

    assert result["bannerBefore"] is False
    assert "Es wird ausschließlich dieser 1 Bericht auf hal und R2 gelöscht." in result["singleDeleteText"]
    assert result["bannerAfterKeep"] is True
    assert result["extraCallsAfterDetach"] == 0
    assert "Rückfrage ist nicht mehr offen." in result["text409"]
    assert result["keepButtons409"] == 0
    assert result["hidden401"] is False
    assert "Besitzer-Sitzung ist abgelaufen" in result["text401"]
    assert result["buttons401"] == 0
    assert "/api/reports/auth/login" in result["links401"]




def test_closed_api_client_delivers_no_late_or_later_answer():
    """#561 AC3: after an account has gone, open and new requests never reach their callers."""
    result = _js_modules(
        {"api.js": "api, post, closeApi, onDenied"},
        """
        document.documentElement = { dataset: { hosted: "true" } };
        const requests = [];
        const replies = {};
        globalThis.fetch = (path, options = {}) => {
          requests.push([options.method ?? "GET", path, options.headers?.["If-None-Match"] ?? null]);
          return Promise.resolve(replies[path]?.()
            ?? new Response(JSON.stringify({ owner: true, csrf_token: "synthetic-proof" }), { headers: { ETag: '"1"' } }));
        };
        const tick = () => new Promise((resolve) => setTimeout(resolve, 10));
        const gate = () => {
          let open;
          const promise = new Promise((resolve) => { open = resolve; });
          return { promise, open };
        };
        const seen = [];
        const watch = (name, promise) => promise.then((value) => seen.push([name, value]),
          (error) => seen.push([name, error.status]));
        let denied = 0;
        onDenied(() => { denied += 1; });

        for (const [path, status] of [["/api/a", 401], ["/api/b", 403], ["/api/c", 404], ["/api/auth/session", 401]]) {
          replies[path] = () => Response.json({}, { status });
          await watch(path, api(path));
          delete replies[path];
        }
        const refusals = denied;
        seen.length = 0;
        // A member or an expired session signs out with its own proof; 204 has no body.
        replies["/api/auth/logout"] = () => new Response(null, { status: 204 });
        await watch("logout", post("/api/auth/logout", {}, { "X-CSRF-Token": "member-proof" }));
        const logout = requests.at(-1).slice(0, 2);

        await api("/api/status");
        const answered = gate();
        const failed = gate();
        const proof = gate();
        replies["/api/status"] = () => answered.promise;
        replies["/api/depot"] = () => failed.promise;
        watch("open answer", api("/api/status"));
        watch("open refusal", api("/api/depot"));
        replies["/api/auth/session"] = () => proof.promise;
        watch("open write", post("/api/requests", {}));
        await tick();
        const revalidated = requests.findLast(([, path]) => path === "/api/status")[2];
        closeApi();
        answered.open(Response.json({ private: "synthetic" }));
        failed.open(Response.json({}, { status: 401 }));
        proof.open(Response.json({ owner: true, csrf_token: "next-proof" }));
        await tick();
        delete replies["/api/status"];
        delete replies["/api/auth/session"];
        const sent = requests.length;
        watch("later read", api("/api/status"));
        watch("later write", post("/api/requests", {}));
        await tick();
        const afterwards = requests.length - sent;
        await watch("session", api("/api/auth/session").then((session) => session.owner));
        print();
        function print() {
          console.log(JSON.stringify({ refusals, denied, logout, revalidated, afterwards, seen,
            writes: requests.filter(([method, path]) => method === "POST" && path === "/api/requests").length }));
        }
        """,
    )

    assert result == {
        "refusals": 2, "denied": 2, "logout": ["POST", "/api/auth/logout"], "revalidated": '"1"',
        "afterwards": 0, "writes": 0, "seen": [["logout", None], ["session", True]],
    }


# The hosted dashboard guard with a fake page: `replies[path]` overrides the answer of one route, `state`
# is what the session route says otherwise and `gate()` holds an answer back.
_GUARD_HARNESS = """
const listeners = {};
const windowEvents = {};
document.addEventListener = (type, handler) => { listeners[type] = handler; };
globalThis.addEventListener = (type, handler) => { windowEvents[type] = handler; };
const signOutButton = document.createElement("button");
const viewHeading = document.createElement("h1");
document.getElementById = () => signOutButton;
document.querySelector = (selector) => (selector === "#view h1" ? viewHeading : null);
document.visibilityState = "visible";
const destinations = [];
globalThis.location = { hash: "#/depot/rendite?job=synthetic-job", replace: (url) => destinations.push(url) };
const requests = [];
const state = { authenticated: true, owner: true, csrf_token: "synthetic-proof" };
const replies = {};
globalThis.fetch = (path, options = {}) => {
  requests.push([options.method ?? "GET", path, options.headers?.["X-CSRF-Token"] ?? null]);
  return Promise.resolve(replies[path]?.() ?? Response.json(state));
};
const tick = () => new Promise((resolve) => setTimeout(resolve, 10));
const gate = () => {
  let open;
  const promise = new Promise((resolve) => { open = resolve; });
  return { promise, open };
};
const tab = (visibility) => {
  document.visibilityState = visibility;
  listeners.visibilitychange();
  return tick();
};
const secret = document.createElement("p");
const start = () => { document.body.append(secret); };
"""


def _guard(body: str) -> dict:
    """Run ``body`` against the hosted dashboard guard with an offline session route."""
    return _js_modules({"shell.js": "protectHostedShell", "api.js": "api"}, _GUARD_HARNESS + body)


def test_hosted_guard_covers_the_dashboard_until_the_newest_check_confirms_the_owner():
    """#561 AC2/AC4: a tab change covers private content at once; an outdated answer uncovers nothing."""
    result = _guard(
        """
        await protectHostedShell(start);
        const started = [document.body.hidden, document.body.children.length, signOutButton.hidden,
          document.activeElement === viewHeading];
        const isCovered = () => "data-covered" in document.body.attributes;
        await tab("hidden");
        const covered = [isCovered()];
        const held = gate();
        replies["/api/auth/session"] = () => held.promise;
        await tab("visible");
        covered.push(isCovered());
        await tab("hidden");
        document.visibilityState = "visible";
        held.open(Response.json(state));
        await tick();
        covered.push(isCovered());
        delete replies["/api/auth/session"];
        await tab("visible");
        covered.push(isCovered());
        console.log(JSON.stringify({ started, covered, destinations, kept: document.body.children.length }));
        """
    )

    assert result == {
        "started": [False, 1, False, True], "covered": [True, True, True, False],
        "destinations": [], "kept": 1,
    }


@pytest.mark.parametrize(("hosted", "expect_save_button"), [(True, False), (False, True)], ids=["hosted", "private"])
def test_valuation_detail_editor_previews_without_save_in_hosted_mode(hosted, expect_save_button):
    """#503 AC4/AC5: hosted DCF editor previews edits with no save button and shows the read-only text."""
    message = "Online nur zum Lesen. Aktualisiert wird jede Nacht."
    preview_note = "Eingaben gelten nur für die Vorschau und werden nicht gespeichert."
    detail_payload = {
        "available": True,
        "name": "Example Corp",
        "ticker": "EXM",
        "detail_lines": [],
        "intro": "DCF-Detail",
        "price_comparison": {"title": "Vergleich", "texts": [], "table": {"title": "T", "header": ["A"], "rows": []}},
        "notice": None,
        "data_notes": {"label": "Hinweise", "notes": [], "empty_note": "Keine."},
        "history": None,
        "manual": None,
        "scenario_choice": {"label": "Szenario", "default": "Basis"},
        "scenarios": [{
            "label": "Basis",
            "notices": [],
            "assumptions": None,
            "calculation": {
                "title": "Rechenweg", "title_term": None, "empty_note": "Leer",
                "caption": "", "kpis": [], "steps": [], "note": "",
            },
            "sensitivity": None,
            "limits": {"title": "Grenzen", "lines": []},
        }],
        "editor": {
            "note": None,
            "title": "Annahmen bearbeiten",
            "intro": [preview_note if hosted else "Privat-Hinweis"],
            "base_revision": 1,
            "data_version": "v1",
            "save_disabled": message if hosted else None,
            "period": {"title": "Zeitraum", "label": "Ende", "help": "", "caption": "", "min": "2026-01-01", "max": "2030-01-01"},
            "fields": {
                field_id: {"label": field_id, "help": "", "multiline": False, "max_length": None, "inputmode": "decimal"}
                for field_id in ("wacc", "growth", "roic", "margin", "t.da", "t.capex", "t.dnwc", "rationale", "t.rationale", "phase_reason")
            },
            "years": [],
            "rates": {"title": "Raten", "fields": ["wacc", "growth", "roic", "margin"]},
            "terminal": {"title": "Jahr 6", "fields": ["t.da", "t.capex", "t.dnwc"]},
            "phase": {"label": "Investitionsphase", "help": ""},
            "confirm_label": "Bestätigt",
            "scenarios": [{
                "key": "base",
                "label": "Basis",
                "notices": [],
                "save_label": "Szenario „Basis“ speichern",
                "values": {
                    field_id: "" for field_id in ("wacc", "growth", "roic", "margin", "t.da", "t.capex", "t.dnwc", "rationale", "t.rationale", "phase_reason")
                },
                "first_year_end": "2027-12-31",
                "confirmed": False,
                "investment_phase": False,
                "state": {"errors": {}, "year_titles": [], "terminal_note": "", "capex": None, "status": "Bereit", "preview": None, "gaps": None},
            }],
        },
    }
    preview_payload = {
        "available": True,
        "errors": {},
        "year_titles": [],
        "terminal_note": "",
        "capex": None,
        "status": "Vorschau aktualisiert",
        "gaps": None,
        "preview": {
            "notices": ["Vorschau aktiv"],
            "stored_note": None,
            "calculation": {
                "title": "Rechenweg", "title_term": None, "empty_note": "Vorschauwert",
                "caption": "", "kpis": [], "steps": [], "note": "",
            },
            "sensitivity": None,
            "limits": {"title": "Grenzen", "lines": []},
        },
    }
    result = _run(
        "valuation-detail.js",
        "openDetail",
        f"""
        const hosted = {json.dumps(hosted)};
        const detail = {json.dumps(detail_payload)};
        const preview = {json.dumps(preview_payload)};
        document.documentElement = {{ dataset: hosted ? {{ hosted: "true" }} : {{}} }};
        const sheet = document.createElement("dialog");
        const sheetTitle = document.createElement("h2");
        const sheetBody = document.createElement("div");
        sheet.showModal = () => {{ sheet.open = true; }};
        sheet.close = () => {{ sheet.open = false; }};
        document.getElementById = (id) => ({{ sheet, "sheet-title": sheetTitle, "sheet-body": sheetBody }}[id]);
        const timers = [];
        globalThis.setTimeout = (fn) => timers.push(fn);
        globalThis.clearTimeout = () => {{}};
        const posts = [];
        globalThis.fetch = async (path, {{ method = "GET", body }} = {{}}) => {{
          if (path === "/api/auth/session") {{
            return Response.json({{ authenticated: true, owner: true, csrf_token: "synthetic-proof" }});
          }}
          if (method === "POST") {{
            posts.push([path, JSON.parse(body)]);
            return Response.json(preview);
          }}
          return Response.json(detail);
        }};
        const find = (node, pred) => node?.tag
          ? [...(pred(node) ? [node] : []), ...(node.children ?? []).flatMap((child) => find(child, pred))]
          : [];
        const text = (node) => node?.tag ? (node.children ?? []).map(text).join("") : (node?.data ?? "");
        await openDetail({{ name: "Example Corp", ticker: "EXM", detail_key: "exm", detail_lines: [] }}, () => {{}});
        const wacc = find(sheetBody, (node) => node.attributes?.id === "draft-wacc")[0];
        wacc.listeners.input({{ target: {{ value: "10" }} }});
        for (const run of timers.splice(0)) run();
        await new Promise(setImmediate);
        await new Promise(setImmediate);
        const buttons = find(sheetBody, (node) => node.tag === "button").map(text);
        console.log(JSON.stringify({{
          hasSave: buttons.some((label) => label.includes("speichern")),
          posts: posts.map(([path]) => path),
          sentWacc: posts[0]?.[1]?.draft?.values?.wacc ?? null,
          shown: text(sheetBody),
        }}));
        """,
    )
    assert result["hasSave"] is expect_save_button
    assert result["posts"] == ["/api/dcf/preview"]
    assert result["sentWacc"] == "10"
    assert "Vorschau aktiv" in result["shown"]
    assert "Vorschau aktualisiert" in result["shown"]
    if hosted:
        assert message in result["shown"]
        assert preview_note in result["shown"]


@pytest.mark.parametrize(("dataset", "links"), [
    ({"hosted": "true"}, ["/accounts"]), ({"hosted": "true", "ownerOnly": "true"}, []),
], ids=["approval", "owner-only"])
def test_hosted_dashboard_links_to_the_accounts_unless_owner_only(dataset, links):
    """#505: an owner-only host has no ``/accounts`` page, so the status bar offers no link to it."""
    result = _guard(
        f"document.documentElement = {{ dataset: {json.dumps(dataset)} }};\n" + """
        const added = [];
        signOutButton.before = (node) => added.push(node.attributes.href);
        await protectHostedShell(start);
        console.log(JSON.stringify({ added, signOutHidden: signOutButton.hidden }));
        """
    )

    assert result == {"added": links, "signOutHidden": False}


@pytest.mark.parametrize("status", [401, 403])
def test_hosted_guard_covers_the_dashboard_from_the_refusal_on(status):
    """#561 AC2: a refused request hides private content at once, not only once the session route answers."""
    result = _guard(
        f"const status = {status};\n" + """
        await protectHostedShell(start);
        secret.focus();
        const held = gate();
        replies["/api/auth/session"] = () => held.promise;
        replies["/api/status"] = () => Response.json({}, { status });
        await api("/api/status").catch(() => {});
        const isCovered = () => "data-covered" in document.body.attributes;
        const covered = [isCovered()];
        // The browser takes the focus from an invisible element.
        document.activeElement = document.body;
        held.open(Response.json(state));
        await tick();
        covered.push(isCovered());
        console.log(JSON.stringify({ covered, focused: document.activeElement === secret, destinations }));
        """
    )

    assert result == {"covered": [True, False], "focused": True, "destinations": []}


@pytest.mark.parametrize("trigger", ["member", "signed-out", "offline", "refused-401", "refused-403", "report-403"])
def test_hosted_guard_ends_the_page_when_the_owner_is_no_longer_confirmed(trigger):
    """#561 AC2/AC3: another identity or an expired session empties the page and silences late answers."""
    result = _guard(
        "const trigger = " + json.dumps(trigger) + ";\n" + """
        await protectHostedShell(start);
        const delivered = [];
        const late = gate();
        replies["/api/depot"] = () => late.promise;
        api("/api/depot").then(() => delivered.push("depot"), () => delivered.push("depot error"));
        if (trigger !== "report-403") state.owner = false;
        if (trigger === "signed-out" || trigger === "refused-401") state.authenticated = false;
        if (trigger === "offline") replies["/api/auth/session"] = () => Promise.reject(new Error("synthetic"));
        if (trigger.includes("-")) {
          if (trigger === "signed-out") {
            await tab("hidden");
            await tab("visible");
          } else {
            const status = trigger.endsWith("401") ? 401 : 403;
            replies["/api/status"] = () => Response.json({}, { status });
            await api("/api/status").catch(() => {});
            await tick();
            delete replies["/api/status"];
          }
        } else {
          await tab("hidden");
          await tab("visible");
        }
        late.open(Response.json({ positions: "synthetic" }));
        await tick();
        const sent = requests.length;
        if (trigger !== "report-403") api("/api/status").then(() => delivered.push("later"));
        await tick();
        console.log(JSON.stringify({ destinations, delivered, sent: requests.length - sent,
          kept: document.body.children.length }));
        """
    )

    if trigger == "report-403":
        # The report archive has its own sign-in; the owner's app session is still confirmed.
        assert result == {"destinations": [], "delivered": ["depot"], "sent": 0, "kept": 1}
    else:
        assert result == {"destinations": ["/#/depot/rendite"], "delivered": [], "sent": 0, "kept": 0}


def test_hosted_sign_out_empties_the_page_and_warns_until_the_server_confirms():
    """#561 AC2/AC3: private content goes before the answer, and a failure is never reported as success."""
    result = _guard(
        """
        await protectHostedShell(start);
        const held = gate();
        replies["/api/auth/logout"] = () => held.promise;
        const sent = requests.length;
        const leaving = signOutButton.listeners.click();
        await tick();
        const page = () => document.body.children[0];
        const look = () => page().children.map((node) => node.textContent ?? null);
        const pending = [document.body.children.includes(secret), look().slice(0, 2), page().children[2].hidden];
        held.open(Response.json({ detail: "synthetic-sensitive-error" }, { status: 500 }));
        await leaving;
        const [heading, warning, retry] = page().children;
        const failed = [heading.textContent, warning.textContent, warning.attributes.role, retry.hidden,
          document.activeElement === heading, destinations.length];
        await tab("hidden");
        const covered = "data-covered" in document.body.attributes;
        await tab("visible");
        replies["/api/auth/logout"] = () => new Response(null, { status: 204 });
        await retry.listeners.click();
        console.log(JSON.stringify({ pending, failed, covered, destinations, calls: requests.slice(sent) }));
        """
    )

    assert result["pending"] == [False, ["Abmeldung läuft …", ""], True]
    heading, warning, role, retry_hidden, focused, destinations = result["failed"]
    assert heading == "Abmeldung nicht bestätigt" and "nicht bestätigt" in warning and role == "alert"
    assert "synthetic" not in warning
    # A tab change must not cover the warning for good.
    assert result["covered"] is False
    assert (retry_hidden, focused, destinations) == (False, True, 0)
    assert result["destinations"] == ["/"]
    assert result["calls"] == [
        ["GET", "/api/auth/session", None], ["POST", "/api/auth/logout", "synthetic-proof"],
    ] * 2


# The signed-in account view of the public page: `session` is what the server says, `logout` answers a
# sign-out and `onSession` leaves for the owner only.
_MEMBER_HARNESS = """
const elements = {};
document.getElementById = (id) => elements[id]
  ??= Object.assign(document.createElement("test"), { value: "", textContent: "" });
const get = (name) => document.getElementById("auth-" + name);
document.visibilityState = "visible";
const requests = [];
let logout = () => new Response(null, { status: 204 });
let status = () => Response.json({ ...session, csrf_token: "synthetic-proof" });
globalThis.fetch = async (path, options) => {
  requests.push(`${options.method ?? "GET"} ${path}`);
  return path === "/api/auth/logout" ? logout() : status();
};
const gate = () => {
  let open;
  const promise = new Promise((resolve) => { open = resolve; });
  return { promise, open };
};
const tick = () => new Promise((resolve) => setTimeout(resolve, 10));
const routed = [];
await mountLogin({ dataset: { project: "fake-project", apiKey: "fake-public-key" } }, (state) => {
  routed.push(state.owner);
  return state.owner && state.dashboard !== false ? "Depot wird geöffnet …" : "";
});
const shown = () => ["actions", "register-form", "pending", "recovery-form", "account"]
  .filter((name) => get(name).hidden === false);
const look = () => [shown(), get("heading").textContent, get("message").textContent, get("logout-retry").hidden];
const tab = (visibility) => {
  document.visibilityState = visibility;
  return document.listeners.visibilitychange();
};
"""


def _member(body: str, **session) -> dict:
    """Run ``body`` against the public page of a signed-in, by default approved, account."""
    session = {"authenticated": True, "owner": False, "account_state": "approved"} | session
    return _run("auth/login.js", "mountLogin", f"const session = {json.dumps(session)};\n" + _MEMBER_HARNESS + body)


@pytest.mark.parametrize(("state", "heading", "shown"), [
    ("waiting", "Wartet auf Freigabe", "waiting"), ("rejected", "Nicht freigegeben", "rejected"),
    (None, "Wartet auf Freigabe", "waiting"), ("toString", "Wartet auf Freigabe", "waiting"),
])
def test_an_account_without_approval_sees_only_why_and_can_ask_again(state, heading, shown):
    """#601 AC1/AC2/AC3: the waiting page asks the session API only; an unknown state stays closed."""
    result = _member(
        """
        const texts = () => ["approved", "waiting", "rejected"].filter((name) => get(name + "-text").hidden === false);
        const start = [get("heading").textContent, texts(), get("check").hidden, get("accounts").hidden];
        await get("check").listeners.click();
        const unchanged = look();
        session.account_state = "approved";
        await get("check").listeners.click();
        console.log(JSON.stringify({ start, unchanged, approved: [get("heading").textContent, texts(),
          get("check").hidden, get("message").textContent], paths: [...new Set(requests)] }));
        """,
        account_state=state,
    )
    assert result["start"] == [heading, [shown], False, True]
    still = "Noch nicht freigegeben." if shown == "waiting" else ""
    assert result["unchanged"] == [["account"], heading, still, True]
    assert result["approved"] == ["Mein Bereich", ["approved"], True, ""]
    assert result["paths"] == ["GET /api/auth/session"]


def test_only_the_owner_without_a_dataset_is_offered_the_account_page():
    """#601 AC4: members never see the link."""
    result = _member("console.log(JSON.stringify([look(), get('accounts').hidden]));", owner=True, dashboard=False)
    assert result == [[["account"], "Mein Bereich", "", True], False]


def test_owner_only_hides_the_account_link_in_the_account_view():
    """#505: an owner-only host never offers ``/accounts`` even without a dataset."""
    result = _run(
        "auth/login.js",
        "mountLogin",
        'const session = {"authenticated": true, "owner": true, "account_state": "approved", "dashboard": false};\n'
        + _MEMBER_HARNESS.replace(
            'dataset: { project: "fake-project", apiKey: "fake-public-key" }',
            'dataset: { project: "fake-project", apiKey: "fake-public-key", ownerOnly: "true" }',
        )
        + "console.log(JSON.stringify(get('accounts').hidden));",
    )
    assert result is True


@pytest.mark.parametrize(("status", "reason"), [
    (423, "Dieses Konto ist gesperrt."),
    (429, "Zu viele Versuche. Warte ein paar Minuten und versuche es erneut."),
])
def test_a_refused_exchange_names_the_reason_and_keeps_no_provider_session(status, reason):
    """#601 AC3, #506 AC5: the refused exchange names block or limit and shows no server text."""
    result = _account_views(
        f"const refusal = {status};" + """
        const answer = globalThis.fetch;
        globalThis.fetch = async (path, options) => (options.method === "POST"
          ? Response.json({ detail: "synthetic-sensitive-error" }, { status: refusal }) : answer(path, options));
        fill({ email: "member@example.test", password: "synthetic-password" });
        await send("form");
        print(JSON.stringify({ message: text("message"), calls: names(), leaks: leaks() }));
        """
    )
    assert result["message"] == reason
    assert result["calls"] == ["password", "clear"] and result["leaks"] == []


def test_member_account_view_hides_at_once_on_sign_out_and_warns_when_unconfirmed():
    """#561 AC1/AC2/AC4: sign-in returns immediately; the server decides whether it was a sign-out."""
    result = _member(
        """
        const start = [...look(), document.activeElement === get("heading"), get("logout").disabled];
        const held = gate();
        logout = () => held.promise;
        const leaving = get("logout").listeners.click();
        await tick();
        const pending = [...look(), get("google").disabled];
        held.open(new Response("{}", { status: 500 }));
        await leaving;
        const failed = [...look(), get("google").disabled, document.activeElement === get("heading")];
        logout = () => new Response(null, { status: 204 });
        await get("logout-retry").listeners.click();
        const confirmed = look();
        const sent = requests.length;
        await tab("hidden");
        await tab("visible");
        console.log(JSON.stringify({ start, pending, failed, confirmed, quiet: requests.length - sent }));
        """
    )

    assert result["start"] == [["account"], "Mein Bereich", "", True, True, False]
    assert result["pending"] == [["actions"], "Anmelden", "Abmeldung läuft …", True, True]
    shown, heading, message, retry_hidden, disabled, focused = result["failed"]
    assert (shown, heading, retry_hidden, disabled, focused) == (["actions"], "Anmelden", False, False, True)
    assert "nicht bestätigt" in message
    assert result["confirmed"] == [["actions"], "Anmelden", "Du bist abgemeldet.", True]
    assert result["quiet"] == 0


@pytest.mark.parametrize("change", ["same", "signed-out", "owner", "unreachable"])
@pytest.mark.parametrize("cause", ["tab", "restore"])
def test_member_account_view_rechecks_before_it_is_shown_again(change, cause):
    """#561 AC2/AC3: a second tab or a history restore cannot bring back an outdated account view."""
    result = _member(
        "const change = " + json.dumps(change) + ", cause = " + json.dumps(cause) + ";\n" + """
        get("new-email").focus();
        if (change === "signed-out") session.authenticated = false;
        if (change === "owner") session.owner = true;
        const held = gate();
        const answer = status;
        status = async () => { await held.promise; return change === "unreachable"
          ? Promise.reject(new Error("synthetic")) : answer(); };
        if (cause === "tab") await tab("hidden");
        else windowListeners.pagehide();
        const covered = get("account").hidden;
        const check = cause === "tab" ? tab("visible") : windowListeners.pageshow({ persisted: true });
        await tick();
        const waiting = get("account").hidden;
        held.open();
        await check;
        console.log(JSON.stringify({ covered, waiting, after: look(), routed,
          kept: document.activeElement === get("new-email") }));
        """
    )

    assert result["covered"] is True and result["waiting"] is True
    if change == "same":
        assert result["after"] == [["account"], "Mein Bereich", "", True]
        assert result["kept"] is True
    elif change == "owner":
        assert result["after"] == [[], "Angemeldet", "Depot wird geöffnet …", True]
        assert result["routed"] == [False, True]
    else:
        shown, heading, message, _ = result["after"]
        assert (shown, heading) == (["actions"], "Anmelden")
        assert message == ("Du bist abgemeldet." if change == "signed-out" else
                           "Deine Anmeldung konnte nicht geprüft werden. Bitte melde dich erneut an.")
