"""Tests of the web Handbuch (#240): API, Markdown renderer, info jumps and the way back."""

import json
import re

import pytest
from test_web_shell import _client, _run

from portfolio_dashboard import handbook
from portfolio_dashboard.exploration.charts import HANDBOOK_SECTIONS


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


def test_every_anchor_of_an_analysis_hint_exists_in_the_api_handbook(demo, book):
    """AC2: signal fields and theme cards link only into sections the handbook has."""
    cards, fields = {}, []
    for tab in demo.get("/api/analysis/navigation").json()["tabs"]:
        for sub in tab["subs"]:
            if sub["special"] == "valuation":
                continue
            body = demo.get("/api/analysis/MSFT", params={"tab": tab["key"], "sub": sub["key"]}).json()
            for theme in body["themes"]:
                cards[theme["number"]] = [hint["anchor"] for hint in theme["hints"]]
            fields += body["signals"]["fields"] if body["signals"] else []

    # As in Streamlit, every mapped theme card names its passages, the others none.
    assert {number: anchors for number, anchors in cards.items() if anchors} == {
        number: [value] if isinstance(value, str) else list(value)
        for number, value in HANDBOOK_SECTIONS.items()
    }
    used = {anchor for anchors in cards.values() for anchor in anchors}
    used |= {hint["anchor"] for field in fields for hint in field["hints"]}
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
        ), tabindex="0"), class_="formula"),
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


@pytest.mark.parametrize("hints", [[], [{"anchor": "macd", "label": "4.10 MACD (12/26/9)"}]])
def test_theme_card_links_its_handbook_sections_also_when_unavailable(hints):
    theme = {"title": "MACD", "status": "unavailable", "reason": "n. v.", "hints": hints}

    card = _run(
        f"""
        const {{ renderTheme }} = await load("theme.js");
        console.log(JSON.stringify(renderTheme({json.dumps(theme)})));
        """
    )

    links = [
        _node("p", "Im Handbuch: ", _node("a", hint["label"], href="#/handbuch/macd"), class_="hints")
        for hint in hints
    ]
    assert card["children"] == [_node("h2", "MACD"), *links, _node("p", "n. v.", class_="notice")]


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
