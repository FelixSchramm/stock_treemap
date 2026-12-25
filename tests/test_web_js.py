"""Tests for the browser code under ``web/static/``: DOM builder, API client and value cells."""

import json
import re
import socket
from pathlib import Path
from unittest.mock import Mock

import curl_cffi.requests
import js_runtime
import pytest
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
from portfolio_dashboard.web.server import STATIC_DIR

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


def test_cell_without_value_shows_reason_as_title_and_expandable_text():
    """AC4: "n. v." carries its reason as ``title`` and as text that opens on tap."""
    node = _run(
        "cell.js",
        "renderCell",
        "console.log(JSON.stringify(renderCell("
        "{ display: 'n. v.', value: null, tone: 'na', reason: 'Kurs fehlt' })));",
    )

    assert node == {
        "tag": "details",
        "attributes": {"class": "cell tone-na", "title": "Kurs fehlt"},
        "children": [
            {"tag": "summary", "attributes": {}, "children": ["n. v."]},
            {"tag": "span", "attributes": {"class": "cell-reason"}, "children": ["Kurs fehlt"]},
        ],
    }


def test_cell_shows_server_text_with_tone_class():
    """A value cell shows the server's ``display`` unchanged and its tone as a CSS class."""
    node = _run(
        "cell.js",
        "renderCell",
        "console.log(JSON.stringify(renderCell({ display: '+1,23 %', value: 1.23, tone: 'up' })));",
    )

    assert node == {"tag": "span", "attributes": {"class": "cell tone-up"}, "children": ["+1,23 %"]}


def test_markets_view_draws_sentiment_cards_with_badges_and_source_links():
    """#346 AC4: disclaimer, four cards, badges and links; only the market endpoint is asked."""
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
        """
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
            text: text(card),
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
    assert "n. v.Synthetischer Grund" in drawn[1]["text"]
    assert not re.search("undefined|null|NaN|object Object", result["text"])
    # The company Sentiment tab has its own endpoint, which this view never asks.
    assert result["requests"] == [MARKETS_PATH]


def test_markets_view_draws_the_states_of_a_pi_run(sentiment_snapshot):
    """#347: the cards of a real Pi run in German, and the note for the previous schema."""

    def draw(source):
        """Draw the server's answer for ``source`` and collect the sentiment texts."""
        return _markets_view(
            {MARKETS_PATH: markets_get(source, now=AFTER_OUTAGE)},
            """
            const badges = (card) => all(card, "span")
              .filter((one) => one.attributes.class === "badge").map(text);
            console.log(JSON.stringify({
              cards: byClass(view, "sentiment").flatMap((list) => list.children.map((card) => [
                badges(card), notes(card), text(card),
              ])),
              notes: notes(view),
            }));
            """,
        )

    current = draw(SnapshotSource.from_dir(sentiment_snapshot))
    cards = current["cards"]
    assert [badges for badges, _, _ in cards] == [["Manuell"], ["Aktuell"], ["n. v."], ["Veraltet"]]
    assert [notes for _, notes, _ in cards] == [
        ["Einheit: 0–100", "Einstufung: Extreme Fear", "Datenstand: 24.12.2026",
         "Abruf: 27.12.2026, 22:15 UTC"],
        ["Einheit: Punkte", "Datenstand: 23.12.2026", "Abruf: 27.12.2026, 22:15 UTC"],
        ["Einheit: Punkte"],
        ["Einheit: %", "Datenstand: 22.12.2026", "Abruf: 23.12.2026, 22:15 UTC",
         "Der FRED-Abruf ist fehlgeschlagen."],
    ]
    assert "n. v.Kein freigegebener Abruf und kein manueller Wert." in cards[2][2]
    assert "Quelle: fred.stlouisfed.org · Cboe" in cards[1][2]
    assert "Stimmungsindikatoren sind keine Handelssignale." in current["notes"]

    previous = draw(_downgrade(sentiment_snapshot))
    assert previous["cards"] == []
    assert previous["notes"][-1] == (
        "Der gespeicherte Marktstand enthält noch keine Stimmungsindikatoren."
    )


def test_demo_draws_the_four_cards_offline_and_deterministically(monkeypatch):
    """#347 AC2: the demo opens no connection and draws the same four cards every time."""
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
