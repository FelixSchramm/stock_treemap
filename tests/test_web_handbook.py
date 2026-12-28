"""Tests of the web Handbuch (#240): API, Markdown renderer, info jumps and the way back."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from test_web_shell import _client, _run

from portfolio_dashboard import handbook
from portfolio_dashboard.exploration.charts import HANDBOOK_SECTIONS, TITLES
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import create_app


@pytest.fixture(scope="module")
def demo():
    """Serve the bundled synthetic snapshot."""
    return _client()


@pytest.fixture(scope="module")
def book(demo) -> dict:
    """Fetch the handbook once."""
    response = demo.get("/api/handbook")
    assert response.status_code == 200, response.text
    return response.json()


def _render(source: str) -> list:
    """Run the Markdown renderer on ``source`` and return its nodes."""
    return _run(
        f"""
        const {{ markdown }} = await load("markdown.js");
        console.log(JSON.stringify(markdown({json.dumps(source)})));
        """
    )


def _node(tag: str, *children, **attributes: str) -> dict:
    """Build the expected JSON of one element; ``class_`` stands for ``class``."""
    return {
        "tag": tag,
        "attributes": {name.rstrip("_").replace("_", "-"): value for name, value in attributes.items()},
        "children": list(children),
    }


def test_api_serves_every_section_with_links_to_the_code_on_github(book):
    stored = handbook.load()

    assert book["title"] == stored.title
    assert [(s["anchor"], s["level"], s["title"]) for s in book["sections"]] == [
        (s.anchor, s.level, s.title) for s in stored.sections
    ]
    texts = [book["intro"], *(section["body"] for section in book["sections"])]
    targets = [target for text in texts for target in re.findall(r"\]\(([^)\s]+)\)", text)]
    assert all(target.startswith(("#", "https://", "/api/handbook/images/")) for target in targets), targets
    line = handbook.code_line(handbook.PACKAGE_DIR / "valuations.py", "value_position")
    url = f"{handbook.REPOSITORY_URL}src/portfolio_dashboard/valuations.py#L{line}"
    body = next(s["body"] for s in book["sections"] if s["anchor"] == "eur-bewertung")
    assert f"[valuations.py:{line}]({url})" in body


def test_api_serves_the_pictures_of_the_handbook_and_no_other_file(demo, book):
    sources = [
        source
        for section in book["sections"]
        for source in re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", section["body"])
    ]

    assert sources == ["/api/handbook/images/handbook_dcf.svg"]
    picture = demo.get(sources[0])
    assert picture.status_code == 200
    assert picture.headers["content-type"].startswith("image/svg+xml")
    assert picture.content == (handbook.PACKAGE_DIR / "handbook_dcf.svg").read_bytes()
    assert demo.get("/api/handbook/images/dcf.py").status_code == 404


def test_api_serves_the_terms_without_a_snapshot(tmp_path):
    response = TestClient(create_app(SnapshotSource.from_dir(tmp_path))).get("/api/handbook/terms")

    assert response.status_code == 200
    terms = response.json()
    assert list(terms) == [term.anchor for term in handbook.terms(handbook.load())]
    offen = terms["begriff-offen"]
    assert (offen["title"], offen["detail"]) == ("Offen", "gesamtergebnis")
    assert offen["text"].startswith("Gewinn oder Verlust der Stücke")
    assert "Mehr dazu" not in offen["text"]


def test_every_theme_card_names_a_term_that_leads_to_its_sections(demo, book):
    """#403 AC1, AC2; signal fields by their terms (#401) link only into sections the handbook has."""
    cards, fields = {}, []
    for tab in demo.get("/api/analysis/navigation").json()["tabs"]:
        for sub in tab["subs"]:
            if sub["special"] == "valuation":
                continue
            body = demo.get("/api/analysis/MSFT", params={"tab": tab["key"], "sub": sub["key"]}).json()
            for theme in body["themes"]:
                cards[theme["number"]] = (tab["key"], theme["term"])
            fields += body["signals"]["fields"] if body["signals"] else []
    terms = demo.get("/api/handbook/terms").json()
    used = set()

    assert set(cards) == set(TITLES)
    for number, (tab, term) in cards.items():
        links = {terms[term]["detail"], *re.findall(r"\]\(#([a-z0-9-]+)\)", terms[term]["text"])}
        sections = HANDBOOK_SECTIONS.get(number, ())
        own = {sections} if isinstance(sections, str) else set(sections)
        # Without a section of its own a card leads to the chapter of its area.
        assert links == (own or {f"analyse-{tab}"}), number
        used |= links
    assert terms[cards[31][1]]["detail"] == "rsi"
    used |= {terms[field["term"]]["detail"] for field in fields if "term" in field}
    assert len(fields) > 10
    assert used - {section["anchor"] for section in book["sections"]} == set()


def test_renderer_makes_strong_text_and_a_table_with_the_same_cells():
    """AC1: ``**fett**`` becomes ``<strong>``, a table keeps every cell."""
    nodes = _render("Das ist **fett**.\n\n| A | B |\n| --- | --- |\n| 1 | **2** |\n|  | 4 \\| 5 |")

    assert nodes == [
        _node("p", "Das ist ", _node("strong", "fett"), "."),
        _node(
            "div",
            _node(
                "table",
                _node("thead", _node("tr", _node("th", "A", scope="col"), _node("th", "B", scope="col"))),
                _node(
                    "tbody",
                    _node("tr", _node("td", "1"), _node("td", _node("strong", "2"))),
                    _node("tr", _node("td"), _node("td", "4 ", "|", " 5")),
                ),
            ),
            class_="table-scroll md-table", role="region", aria_label="Tabelle", tabindex="0",
        ),
    ]


def test_renderer_builds_headings_lists_code_formulas_and_pictures():
    nodes = _render(
        "## Titel\n"
        "Erste Zeile\nzweite Zeile\n"
        "- eins\n  weiter\n- zwei\n\n"
        "1. a\n2. b\n\n"
        "```\n**roh**\n\n# roh\n```\n"
        "$$\nx_1 = \\frac{a}{b}\n$$\n"
        "![Bild](/api/handbook/images/x.svg)"
    )

    assert nodes == [
        _node("h2", "Titel"),
        _node("p", "Erste Zeile zweite Zeile"),
        _node("ul", _node("li", "eins weiter"), _node("li", "zwei")),
        _node("ol", _node("li", "a"), _node("li", "b")),
        _node("pre", _node("code", "**roh**\n\n# roh")),
        _node("div", _node("div", _node(
            "math",
            _node("msub", _node("mi", "x"), _node("mn", "1")),
            _node("mo", "="),
            _node("mfrac", _node("mi", "a"), _node("mi", "b")),
            display="block",
        )), class_="formula"),
        _node("img", src="/api/handbook/images/x.svg", alt="Bild"),
    ]


def test_renderer_reads_inline_marks_and_links_and_keeps_markup_as_text():
    [paragraph] = _render(
        "`a_b **x**` $M_t$ P\\_t g\\* *kursiv* 2 * 3 * 4 <script>x</script> "
        "[Kapitel **1**](#eins) [`dcf.py:3`](https://example.org/dcf.py#L3) [böse](javascript:alert)"
    )

    assert paragraph["children"] == [
        _node("code", "a_b **x**"), " ", _node("math", _node("msub", _node("mi", "M"), _node("mi", "t"))), " P", "_", "t g", "*", " ",
        _node("em", "kursiv"), " 2 * 3 * 4 <script>x</script> ",
        _node("a", "Kapitel ", _node("strong", "1"), href="#/handbuch/eins"),
        " ",
        _node("a", _node("code", "dcf.py:3"), href="https://example.org/dcf.py#L3", target="_blank", rel="noopener"),
        " ",
        _node("a", "böse", target="_blank", rel="noopener"),
    ]


def test_renderer_leaves_no_markdown_of_the_real_handbook_behind(book, tmp_path):
    """Every section of ``handbook.md`` renders completely, and every formula is typeset (#329)."""
    stored = tmp_path / "book.json"
    stored.write_text(json.dumps(book), encoding="utf-8")

    result = _run(
        f"""
        const {{ markdown }} = await load("markdown.js");
        const {{ readFileSync }} = await import("node:fs");
        const {{ intro, sections }} = JSON.parse(readFileSync({json.dumps(str(stored))}, "utf8"));
        const nodes = [intro, ...sections.map(({{ body }}) => body)].flatMap(markdown);
        const prose = [];
        const counts = {{}};
        const walk = (node) => {{
          if (!node.tag) return prose.push(node.data);
          counts[node.tag] = (counts[node.tag] ?? 0) + 1;
          if (node.tag !== "code" && node.tag !== "math") node.children.forEach(walk);
        }};
        nodes.forEach(walk);
        console.log(JSON.stringify({{ prose, counts }}));
        """
    )

    leftovers = [text for text in result["prose"] if re.search(r"\*\*|\]\(|`|\$|^\s*\||^#", text)]
    assert leftovers == []
    text = handbook.HANDBOOK_PATH.read_text(encoding="utf-8")
    assert result["counts"]["table"] == len(re.findall(r"^\| ?-{3}", text, re.M))
    blocks = re.findall(r"^\$\$\n(.+?)\n\$\$$", text, re.S | re.M)
    inline = re.findall(r"(?<!\\)\$[^$\n]+\$", re.sub(r"^\$\$\n.+?\n\$\$$", "", text, flags=re.S | re.M))
    parts = sum(block.count(r"\qquad") + 1 for block in blocks)
    # An unknown command would leave the source in a <pre> or <code>.
    assert "pre" not in result["counts"]
    assert result["counts"]["math"] == parts + len(inline)
    assert result["counts"]["li"] == len(re.findall(r"^(?:-|\d+\.) ", text, re.M))
    assert result["counts"]["img"] == 1


def _browse(demo, book, steps: str, *, companies: dict | None = None):
    """Run the shell on routes; ``show(hash)`` describes what the view holds afterwards."""
    navigation = demo.get("/api/analysis/navigation").json()
    catalog = companies or {"available": False, "message": "Keine Daten"}
    return _run(
        f"""
        const {{ showRoute }} = await load("shell.js");
        const responses = {{
          "/api/handbook": {json.dumps(book)},
          "/api/analysis/navigation": {json.dumps(navigation)},
          "/api/companies": {json.dumps(catalog)},
        }};
        globalThis.history = {{ replaceState: () => {{}} }};
        globalThis.fetch = async (path) => new Response(
          JSON.stringify(responses[path] ?? {{ available: false, message: "Keine Daten" }}),
        );
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const show = async (hash) => {{
          showRoute(hash, tabbar, view);
          await new Promise((resolve) => setTimeout(resolve, 20));
          const isBack = (link) => text(link).startsWith("Zurück");
          const back = all(view, "a").find(isBack);
          return {{
            tab: tabbar.children.find((link) => link.attributes["aria-current"]).children[0].data,
            area: all(view, "a").filter((link) => link.attributes["aria-current"]).map(text),
            back: back ? [text(back), back.attributes.href] : null,
            jumped: all(view, "section").filter((node) => node.scrolled).map((node) => [
              text(all(node, "h3")[0]), all(node, "a").some(isBack),
            ]),
            contentsOpen: all(view, "details").some((node) => "open" in node.attributes),
            text: text(view),
          }};
        }};
        {steps}
        """
    )


def test_back_returns_from_the_handbook_to_the_route_of_the_hint(demo, book):
    """AC3: ``#/technik/momentum`` → ``#/handbuch/macd`` → «Zurück» → ``#/technik/momentum``."""
    result = _browse(demo, book, """
        const start = await show("#/technik/momentum");
        const opened = await show("#/handbuch/macd");
        const returned = await show(opened.back[1]);
        console.log(JSON.stringify({ start, opened, returned }));
    """)

    opened, returned = result["opened"], result["returned"]
    assert opened["tab"] == "Handbuch"
    assert opened["back"] == ["Zurück zu Technik", "#/technik/momentum"]
    assert opened["jumped"] == [["4.10 MACD (12/26/9)", True]]
    assert not opened["contentsOpen"]
    assert (returned["tab"], returned["area"]) == ("Technik", ["Momentum"])
    assert returned == result["start"]


def test_back_exists_only_after_a_hint_and_survives_jumps_inside_the_handbook(demo, book):
    result = _browse(demo, book, """
        const steps = [];
        for (const hash of [
          "#/handbuch/macd",
          "#/depot", "#/handbuch", "#/handbuch/rsi",
          "#/depot", "#/handbuch/macd", "#/handbuch/rsi",
          "#/watchlist", "#/handbuch/gibt-es-nicht",
        ]) steps.push(await show(hash));
        console.log(JSON.stringify(steps));
    """)

    reloaded, _, tab_bar, contents_link, _, _, inside, _, unknown = result
    # A reloaded page and the tab bar have no hint to go back to.
    assert reloaded["back"] is None
    assert reloaded["jumped"] == [["4.10 MACD (12/26/9)", False]]
    assert (tab_bar["back"], tab_bar["jumped"], tab_bar["contentsOpen"]) == (None, [], True)
    assert contents_link["back"] is None
    assert inside["back"] == ["Zurück zu Depot", "#/depot"]
    assert inside["jumped"] == [["4.6 RSI (14)", True]]
    assert unknown["back"] == ["Zurück zu Watchlist", "#/watchlist"]
    assert unknown["jumped"] == []
    assert unknown["text"].index("Zurück zu Watchlist") < unknown["text"].index("Inhalt")


def test_jump_leaves_room_for_the_sticky_status_bar(demo, book):
    """The bar wraps to a different height on each screen; «Zurück» must not end up behind it."""
    result = _browse(demo, book, """
        document.querySelector = (selector) => (selector === ".statusbar" ? { offsetHeight: 92 } : null);
        await show("#/handbuch/macd");
        console.log(JSON.stringify(all(view, "section").filter((node) => node.scrolled)
          .map((node) => node.attributes.style)));
    """)

    assert result == ["scroll-margin-top: 92px"]


def test_only_sections_below_the_asked_one_may_be_laid_out_later(demo, book):
    """The height of a section above a jump must be known, or the text moves when scrolling up."""
    result = _browse(demo, book, """
        const seen = [];
        for (const hash of ["#/handbuch", "#/handbuch/macd"]) {
          await show(hash);
          const sections = all(view, "section");
          const at = sections.findIndex((node) => node.scrolled);
          const below = sections.map((node) => node.attributes.class === "below");
          seen.push([below.slice(0, at + 1).some(Boolean), below.slice(at + 1).every(Boolean)]);
        }
        console.log(JSON.stringify(seen));
    """)

    assert result == [[False, True], [False, True]]


def test_back_keeps_the_company_the_analysis_tab_wrote_into_the_address(demo, book):
    """The analysis tabs replace the address without a new route; «Zurück» must follow that."""
    companies = {
        "available": True,
        "groups": [{"key": "depot", "label": "Depot"}],
        "companies": [{"group": "depot", "key": "A", "name": "Alpha"}],
        "comparisons": [],
    }

    result = _browse(demo, book, """
        await show("#/technik/momentum");
        console.log(JSON.stringify(await show("#/handbuch/macd")));
    """, companies=companies)

    assert result["back"] == ["Zurück zu Technik", "#/technik/momentum?c=A&compare="]


def test_handbook_names_a_failed_request(demo):
    result = _run(
        """
        const { handbookView } = await load("handbook.js");
        globalThis.fetch = async () => { throw new TypeError("offline"); };
        const view = handbookView(null, null);
        await new Promise((resolve) => setTimeout(resolve, 20));
        console.log(JSON.stringify(view));
        """
    )

    assert result["children"] == [_node("p", "Der Server ist nicht erreichbar.", class_="note")]


def test_theme_card_heading_opens_its_field_also_when_unavailable(demo):
    """#403 AC1, AC2: the RSI card leads to its section; the trend card links all four of its sections."""
    terms = demo.get("/api/handbook/terms").json()
    result = _terms_page(f"""
        Object.assign(TERMS, {json.dumps(terms)});
        const {{ renderTheme }} = await load("theme.js");
        const links = (node) => node.tag === "a" ? [node.attributes.href] : (node.children ?? []).flatMap(links);
        for (const term of ["begriff-rsi", "begriff-karte-trend"]) {{
          const card = renderTheme({{ title: term, term, status: "unavailable", reason: "n. v." }});
          document.body.append(card);
          const [heading] = card.children;
          await tap(heading.children[0]);
          result[term] = [heading.tag, heading.children[0].attributes.class, links(field())];
          closeTerm();
        }}
        result.plain = renderTheme({{ title: "Ohne", status: "unavailable", reason: "n. v." }}).children[0];
    """)

    assert result["begriff-rsi"] == ["h2", "term", ["#/handbuch/rsi"]]
    assert result["begriff-karte-trend"] == ["h2", "term", [
        f"#/handbuch/{anchor}" for anchor in ("kreuzungen", "unterstuetzungen", "widerstaende", "trend")
    ]]
    assert result["plain"] == _node("h2", "Ohne")


def _formula(source: str) -> list:
    """Return the children of one inline formula."""
    [paragraph] = _render(f"${source}$")
    [node] = paragraph["children"]
    assert node["tag"] == "math", node
    return node["children"]


def test_formula_sets_limits_scripts_brackets_and_text():
    """#329: sums carry their limits, brackets grow only with ``left``, text keeps its outer spaces."""
    assert _formula(r"\sum_{k=1}^{n} P_{t}^2") == [
        _node(
            "munderover", _node("mo", "∑"),
            _node("mrow", _node("mi", "k"), _node("mo", "="), _node("mn", "1")), _node("mi", "n"),
        ),
        _node("msubsup", _node("mi", "P"), _node("mi", "t"), _node("mn", "2")),
    ]
    bracket = {"lspace": "0", "rspace": "0"}
    assert _formula(r"\left( x \right)|y|") == [
        _node(
            "mrow", _node("mo", "(", stretchy="true", **bracket), _node("mi", "x"),
            _node("mo", ")", stretchy="true", **bracket),
        ),
        _node("mo", "|", stretchy="false", **bracket), _node("mi", "y"), _node("mo", "|", stretchy="false", **bracket),
    ]
    assert _formula(r"\Delta") == [_node("mi", "Δ", mathvariant="normal")]
    assert _formula(r"0{,}05 \text{ in Tagen}\mathrm{D\&A}") == [
        _node("mn", "0,05"), _node("mtext", "\u00a0in Tagen"), _node("mi", "D&A", mathvariant="normal"),
    ]


def test_formula_tells_a_sign_from_a_minus():
    """#329: "≤ −20" keeps the sign at its number, "a − 1" is a difference."""
    assert _formula(r"a - 1 \le -20") == [
        _node("mi", "a"), _node("mo", "−"), _node("mn", "1"), _node("mo", "≤"),
        _node("mo", "−", form="prefix"), _node("mn", "20"),
    ]


@pytest.mark.parametrize("source", [r"\unbekannt{x}", r"\frac{a}", r"\left( x", "{x", r"\text{x", "x_"])
def test_unreadable_formula_stays_visible_as_source(source):
    """#329: nothing disappears and nothing hangs on a command or bracket the converter cannot read."""
    assert _render(f"$$\n{source}\n$$") == [_node("pre", _node("code", source))]
    assert _render(f"${source}$") == [_node("p", _node("code", source))]


# Terms as the server sends them, and a page with a sheet; ``tap`` is a pointer tap, ``key`` a key press.
_TERM_PAGE = """
const { termButton, termHint, loadTerms, closeTerm } = await load("term.js");
const { kpiTile } = await load("view.js");
const { el } = await load("dom.js");
const TERMS = {
  "begriff-a": { title: "Alpha", text: "Erster Satz. Zweiter Satz.", detail: "abschnitt-a" },
  "begriff-b": { title: "Beta", text: "Noch ein Satz. Und einer.", detail: "abschnitt-b" },
};
let fetched = 0;
let broken = false;
globalThis.fetch = async (path) => {
  if (path !== "/api/handbook/terms") return new Response(JSON.stringify({ available: false, message: "-" }));
  fetched += 1;
  return broken
    ? new Response(JSON.stringify({ detail: "Kaputt." }), { status: 500 })
    : new Response(JSON.stringify(TERMS));
};
const stored = {};
const storage = { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } };
Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true });
globalThis.innerHeight = 844;
document.documentElement.clientWidth = 390;
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const tile = (label, term, more = {}) => kpiTile({ label, display: "1 EUR", tone: "neutral", term, ...more });
const [one, two] = [tile("A-Kachel", "begriff-a"), tile("B-Kachel", "begriff-b", { note: "n", help: "Voller Name" })];
const elsewhere = el("p", null, "woanders");
document.body.append(one, two, elsewhere);
const [first, second] = [one, two].map((node) => node.children[0].children[0]);
const field = () => [...document.body.children, ...(globalThis.dialog?.children ?? [])]
  .find((node) => node.attributes.id === "term-field");
const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
const read = () => field()?.open
  ? field().children.map((node) => node.tag === "a" ? [text(node), node.attributes.href] : text(node))
  : null;
const expanded = () => [first, second].map((node) => node.attributes["aria-expanded"]);
const eventOn = (target, detail = 1) => ({
  target, detail, stopped: false, prevented: false,
  preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; },
});
let pointerHeld = false; // whether the last pointerdown was kept from the page
const tap = async (target, detail = 1) => {
  const pointer = eventOn(target, detail);
  document.listeners.pointerdown?.(pointer);
  pointerHeld = pointer.stopped && pointer.prevented;
  const click = eventOn(target, detail);
  document.listeners.click?.(click);
  const swallowed = click.stopped && click.prevented;
  if (!click.stopped) target.listeners.click?.(click);
  await settle();
  return swallowed;
};
const key = (name) => {
  let prevented = false;
  document.listeners.keydown?.({ key: name, preventDefault: () => { prevented = true; } });
  return prevented;
};
"""


def _terms_page(body: str) -> dict:
    """Run ``body`` on the page of ``_TERM_PAGE`` and return the ``result`` it fills."""
    return _run(f"{_TERM_PAGE}\nconst result = {{}};\n{body}\nconsole.log(JSON.stringify(result));")


def test_a_tap_on_a_mark_opens_switches_and_closes_the_one_field():
    """#397 AC1, AC2, AC10: title, text, detail line and link; one field, one expanded mark."""
    result = _terms_page("""
        result.button = first.attributes;
        await tap(first);
        result.first = [read(), expanded()];
        result.switched = [await tap(second), read(), expanded()];
        result.again = [await tap(second), read(), expanded()];
        await tap(first, 0);
        result.focus = document.activeElement === field();
        result.fields = document.body.children.filter((node) => node.attributes.id === "term-field").length;
        field().hidePopover();  // as the browser does for showModal()
        result.native = expanded();
        result.fetched = fetched;
    """)

    assert result["button"] == {
        "type": "button", "class": "term", "popovertarget": "term-field", "aria-expanded": "false",
    }
    assert result["first"] == [
        ["Alpha", "Erster Satz. Zweiter Satz.", ["Mehr im Handbuch", "#/handbuch/abschnitt-a"]],
        ["true", "false"],
    ]
    assert result["switched"] == [
        False,
        ["Beta", "Noch ein Satz. Und einer.", "Voller Name", ["Mehr im Handbuch", "#/handbuch/abschnitt-b"]],
        ["false", "true"],
    ]
    assert result["again"] == [False, None, ["false", "false"]]
    assert result["focus"] is True
    assert (result["fields"], result["native"], result["fetched"]) == (1, ["false", "false"], 1)


def test_the_field_closes_on_a_tap_elsewhere_escape_scrolling_and_a_new_page():
    """#397 AC2: the first tap elsewhere only closes; scrolling inside the field moves no label."""
    result = _terms_page("""
        const open = async () => { closeTerm(); await tap(first); };
        const isOpen = () => read() !== null;
        await open();
        result.inside = [await tap(field().children[1]), isOpen(), pointerHeld];
        result.elsewhere = [await tap(elsewhere), pointerHeld, isOpen(), await tap(elsewhere), pointerHeld];
        await open();
        document.listeners.pointerdown(eventOn(elsewhere));
        document.listeners.pointercancel({});  // the tap became a swipe
        let stopped = false;
        document.listeners.click({ preventDefault() {}, stopPropagation() { stopped = true; } });
        result.swipe = [stopped, isOpen()];
        await open();
        result.otherKey = [key("Tab"), isOpen()];
        document.activeElement = null;
        result.escape = [key("Escape"), isOpen(), document.activeElement === first, key("Escape")];
        first.rect = { top: 100, left: 40 };
        await open();
        const scrolled = (rect) => {
          first.rect = rect;
          document.listeners.scroll({});
          return isOpen();
        };
        result.scroll = [scrolled({ top: 100, left: 40 }), scrolled({ top: 76, left: 40 }), scrolled({ top: 75, left: 40 })];
        await open();
        result.sideways = [scrolled({ top: 75, left: 65 })];
        const { showRoute } = await load("shell.js");
        await open();
        showRoute("#/watchlist", el("nav"), el("main"));
        result.redraw = [isOpen(), expanded()];
    """)

    assert result["inside"] == [False, True, False]
    assert result["elsewhere"] == [True, True, False, False, False]
    assert result["swipe"] == [False, False]
    assert result["otherKey"] == [False, True]
    assert result["escape"] == [True, False, True, False]
    assert result["scroll"] == [True, True, False]
    assert result["sideways"] == [False]
    assert result["redraw"] == [False, ["false", "false"]]


def test_in_the_sheet_the_field_is_a_child_of_the_dialog_and_closes_with_it():
    """#397 AC3."""
    result = _terms_page("""
        globalThis.dialog = el("dialog");
        const content = el("p", null, "Inhalt");
        const mark = termButton("Im Blatt", "begriff-a");
        dialog.append(el("div", null, mark, content));
        document.body.append(dialog);
        await tap(mark);
        result.host = [field().parent === dialog, read()[0]];
        result.content = [await tap(content), read()];
        await tap(mark);
        dialog.listeners.close();
        result.closed = [read(), mark.attributes["aria-expanded"]];
        await tap(first);
        result.back = [field().parent === document.body, dialog.children.length];
        const { renderCell } = await load("cell.js");
        const cell = renderCell({ display: "n. v.", tone: "na", reason: "Kurs fehlt" });
        dialog.append(cell);
        await tap(cell.children[0]);
        result.reason = [field().parent === dialog, read()];
    """)

    assert result["host"] == [True, "Alpha"]
    assert result["content"] == [True, None]
    assert result["closed"] == [None, "false"]
    assert result["back"] == [True, 1]
    assert result["reason"] == [True, ["Warum „n. v.“?", "Kurs fehlt"]]


def test_a_reason_opens_in_the_same_field_without_a_handbook_link():
    """#402 AC1, AC3: one field; the marked label and "n. v." of a tile each open their own text."""
    result = _terms_page("""
        const missing = tile("C-Kachel", "begriff-a", { display: "n. v.", tone: "na", reason: "Kurs fehlt" });
        document.body.append(missing);
        const [name, reason] = [0, 1].map((i) => missing.children[i].children[0]);
        await tap(reason);
        result.reason = [read(), fetched, reason.attributes["aria-expanded"]];
        result.switched = [await tap(name), read()[0], reason.attributes["aria-expanded"]];
        result.back = [await tap(reason), read()[0], name.attributes["aria-expanded"]];
        result.again = [await tap(reason), read()];
        await tap(reason, 0);
        result.keyboard = [document.activeElement === field(), key("Escape"), read(),
            document.activeElement === reason];
        await tap(reason);
        result.elsewhere = [await tap(elsewhere), read()];
    """)

    field = ["Warum „n. v.“?", "Kurs fehlt"]
    assert result["reason"] == [field, 0, "true"]
    assert result["switched"] == [False, "Alpha", "false"]
    assert result["back"] == [False, "Warum „n. v.“?", "false"]
    assert result["again"] == [False, None]
    assert result["keyboard"] == [True, True, None, True]
    assert result["elsewhere"] == [True, None]


def test_a_tile_whose_note_gives_the_reason_has_no_mark():
    """#402 AC4: the note below the value is visible text of the same cell."""
    result = _terms_page("""
        const value = (note) => kpiTile(
          { label: "L", display: "n. v.", tone: "na", reason: "keine < 0 %", note },
        ).children[1].children[0];
        result.values = ["keine < 0 %", "Stand heute", null].map((note) => value(note).tag ?? value(note).data);
    """)

    assert result["values"] == ["n. v.", "button", "button"]


def test_a_redraw_that_removes_the_open_mark_closes_the_field():
    """#402 AC1: "n. v." stands in parts that new data replaces, unlike the labels of the figures."""
    result = _terms_page("""
        document.body.page = true;
        await tap(first);
        result.watched = [observed.target === document.body, observed.options];
        observed.callback();  // a change elsewhere keeps the field
        result.kept = read()[0];
        one.replaceChildren();
        observed.callback();
        result.gone = [read(), first.attributes["aria-expanded"]];
        observed.callback();  // nothing open
    """)

    assert result == {
        "watched": [True, {"childList": True, "subtree": True}],
        "kept": "Alpha",
        "gone": [None, "false"],
    }


def test_terms_that_cannot_be_loaded_show_the_reason_and_the_next_tap_tries_again():
    """#397 AC5; the same for a term the loaded list does not have."""
    result = _terms_page("""
        broken = true;
        await loadTerms().catch(() => {});  // the load ahead of the first tap
        await tap(first);
        result.failed = [read(), fetched];
        await tap(first);
        broken = false;
        await tap(first);
        result.retried = [read()[0], fetched];
        const unknown = termButton("Neu", "begriff-neu");
        document.body.append(unknown);
        await tap(unknown);
        result.unknown = read();
        TERMS["begriff-neu"] = { title: "Neuer Begriff", text: "A. B.", detail: "neu" };
        closeTerm();
        await tap(unknown);
        result.reloaded = [read()[0], fetched];
    """)

    assert result["failed"] == [["A-Kachel", "Kaputt."], 2]
    assert result["retried"] == ["Alpha", 3]
    assert result["unknown"] == ["Neu", "Für diesen Begriff gibt es keine Erklärung."]
    assert result["reloaded"] == ["Neuer Begriff", 4]


def test_the_hint_line_goes_once_a_field_was_opened_and_stays_without_storage():
    result = _terms_page("""
        result.before = text(termHint());
        await tap(first);
        result.after = termHint();
        closeTerm();
        const blocked = () => { throw new Error("blocked"); };
        Object.defineProperty(globalThis, "localStorage", { value: { getItem: blocked, setItem: blocked } });
        await tap(first);
        result.blocked = [read()[0], text(termHint())];
    """)

    line = "Gepunktet unterstrichen: antippen für eine kurze Erklärung."
    assert result == {"before": line, "after": None, "blocked": ["Alpha", line]}


def test_a_tile_without_a_term_is_as_before_and_one_with_a_term_has_no_title():
    """#397 AC4."""
    result = _terms_page("""
        result.plain = tile("Depotwert", undefined, { note: "ABC", help: "Voller Name" });
        result.marked = two.children.at(-1).attributes;
    """)

    assert result["plain"] == _node(
        "div",
        _node("p", "Depotwert", class_="kpi-label"),
        _node("span", "1 EUR", class_="cell tone-neutral"),
        _node("p", "ABC", class_="kpi-note"),
        class_="kpi",
    )
    assert result["marked"] == {"class": "kpi-note"}


def test_the_field_stands_below_the_tile_or_above_it_and_never_over_its_value():
    """#397 AC8: 16 px to the edges of a 390 px screen."""
    size, screen = {"width": 358, "height": 200}, {"width": 390, "height": 844}
    cases = {
        "top": ({"left": 16}, {"top": 100, "bottom": 180}, size),
        "bottom": ({"left": 16}, {"top": 700, "bottom": 780}, size),
        "right": ({"left": 207}, {"top": 100, "bottom": 180}, size),
        "narrow": ({"left": 207}, {"top": 100, "bottom": 180}, {"width": 250, "height": 200}),
        "cramped": ({"left": 16}, {"top": 150, "bottom": 700}, size),
        "cramped_below": ({"left": 16}, {"top": 100, "bottom": 700}, size),
    }

    result = _run(
        f"""
        const {{ fieldPosition }} = await load("term.js");
        const cases = {json.dumps(cases)};
        console.log(JSON.stringify(Object.fromEntries(Object.entries(cases).map(
          ([name, [label, tile, size]]) => [name, fieldPosition(label, tile, size, {json.dumps(screen)})],
        ))));
        """
    )

    assert result == {
        "top": {"left": 16, "top": 188, "maxHeight": 200},
        "bottom": {"left": 16, "top": 492, "maxHeight": 200},
        "right": {"left": 16, "top": 188, "maxHeight": 200},
        "narrow": {"left": 124, "top": 188, "maxHeight": 200},
        # Fits nowhere: the side with more room, and the field scrolls inside.
        "cramped": {"left": 16, "top": 16, "maxHeight": 126},
        "cramped_below": {"left": 16, "top": 708, "maxHeight": 120},
    }


def test_a_column_heading_opens_below_its_cell_with_the_text_of_its_term(demo):
    """#398 AC1, AC2, AC4, AC7: real texts and table of the demo; the field leaves the heading cell free."""
    terms = demo.get("/api/handbook/terms").json()
    table = demo.get("/api/depot/performance").json()["comparison"]

    result = _terms_page(f"""
        Object.assign(TERMS, {json.dumps(terms)});
        const {{ figureTable }} = await load("view.js");
        const node = figureTable({json.dumps(table)});
        document.body.append(node);
        const all = (root, tag) => [...(root.tag === tag ? [root] : []),
          ...(root.children ?? []).flatMap((child) => all(child, tag))];
        const headings = all(node, "thead").flatMap((head) => all(head, "th"));
        result.marked = headings.map((th) => th.children[0].tag ?? th.children[0].data);
        const cell = headings.at(-1);
        const button = cell.children[0];
        cell.rect = {{ top: 300, bottom: 344 }};
        button.rect = {{ top: 312, bottom: 332, left: 200 }};
        await tap(button);
        result.field = read();
        result.top = field().style.top;
    """)

    assert result["marked"] == ["Anlage", "button", "button", "button", "button", "button"]
    title, text, link = result["field"]
    assert title == "Zeitgewichtete Rendite pro Jahr"
    assert text.startswith("Die zeitgewichtete Rendite, umgerechnet auf ein Jahr.")
    assert link == ["Mehr im Handbuch", "#/handbuch/gesamtergebnis"]
    assert result["top"] == "352px"  # 8 px below the cell, not below the label
    assert terms["begriff-nettokaeufe"]["text"].startswith("Alle Käufe minus alle Verkäufe")
    assert "es wurde mehr verkauft als gekauft" in terms["begriff-nettokaeufe"]["text"]
    assert "wie heute zusammengesetzt" in terms["begriff-schwankung"]["text"]
    assert terms["begriff-schwankung"]["detail"] == "depotrisiko"
    # The same term heads "Rechenvarianten", where two rows do count taxes or dividends.
    assert "Dividenden und Steuern nur, wenn es dabeisteht" in terms["begriff-geldgewichtet"]["text"]
