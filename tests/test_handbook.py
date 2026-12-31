"""Handbook: anchors, code references, hints and the «Handbuch» view."""

import ast
import inspect
import os
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from test_valuation_detail_ui import WACC, open_detail
from test_valuation_ui import opened

from portfolio_dashboard import handbook, handbook_view, ui
from portfolio_dashboard.exploration import view as exploration_view
from portfolio_dashboard.exploration.help_texts import glossary_sections
from portfolio_dashboard.ui import (
    AREA_RADIO_KEY,
    COURSE_PERIOD_KEY,
    WATCHLIST_FILTER_QUERY_KEY,
)

ROOT = Path(__file__).parents[1]
APP = ROOT / "app.py"
LINK = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)\)")
SAMPLE = """# Titel

Einleitung mit [Kapitel 1](#eins).

<a id="eins"></a>
## 1 Erstes Kapitel

Kapiteltext.

<a id="abschnitt"></a>
### 1.1 Abschnitt

**Definition.** Erklärt die [Kennzahl](handbook.py#parse) kurz.

$$
x = 1
$$

$$
y = 2
$$

<a id="passage"></a>
**Besondere Größe.** Eine Passage ohne Überschrift.

```
# kein Titel
## keine Überschrift
```

![Bild](handbook_dcf.svg)

Nach dem Bild.
"""


@pytest.fixture
def demo(monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("PORTFOLIO_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", "Synthetic!A1:J400")
    return AppTest.from_file(str(APP), default_timeout=60)


def test_parse_splits_anchored_sections_and_passages():
    book = handbook.parse(SAMPLE)
    assert book.title == "Titel"
    assert book.intro == "Einleitung mit [Kapitel 1](#eins)."
    assert [(s.anchor, s.level, s.title, s.place) for s in book.sections] == [
        ("eins", 2, "1 Erstes Kapitel", "1 Erstes Kapitel"),
        ("abschnitt", 3, "1.1 Abschnitt", "1.1 Abschnitt"),
        ("passage", 0, "Besondere Größe", "1.1 Abschnitt"),
    ]
    with pytest.raises(ValueError, match="Anker doppelt"):
        handbook.parse(SAMPLE.replace('id="passage"', 'id="eins"'))
    with pytest.raises(ValueError, match="ohne Anker"):
        handbook.parse(SAMPLE.replace('<a id="abschnitt"></a>\n', ""))


def test_summary_takes_definition_and_first_formula():
    book = handbook.parse(SAMPLE)
    section = handbook.summary(book.section("abschnitt"))
    assert section == handbook.Summary(
        "abschnitt", "Abschnitt", "Erklärt die Kennzahl kurz.", "x = 1", "1.1 Abschnitt"
    )
    passage = handbook.summary(book.section("passage"))
    assert (passage.title, passage.text, passage.formula, passage.label) == (
        "Besondere Größe", "Eine Passage ohne Überschrift.", None, "1.1 Besondere Größe"
    )
    with pytest.raises(KeyError):
        book.section("fehlt")


TERMS_SAMPLE = """# Titel
<a id="begriffe"></a>
## Begriffe kurz erklärt

<a id="begriffe-seite"></a>
### Seite

<a id="begriff-eins"></a>
**Eins.** Erster Satz mit 100\u00a0€. Zweiter
Satz.
[Mehr dazu](#ziel)

<a id="ziel"></a>
## Ziel

<a id="passage"></a>
**Kein Begriff.** Außerhalb des Kapitels.
"""


def test_terms_are_the_passages_of_their_chapter_without_lead_and_link():
    assert handbook.terms(handbook.parse(TERMS_SAMPLE)) == (
        handbook.Term("begriff-eins", "Eins", "Erster Satz mit 100\u00a0€. Zweiter Satz.", "ziel"),
    )
    # #403: a title that is a question ends with its own mark.
    question = handbook.terms(handbook.parse(TERMS_SAMPLE.replace("**Eins.**", "**Was wurde aus 100?**")))
    assert (question[0].title, question[0].text[:5]) == ("Was wurde aus 100?", "Erste")
    with pytest.raises(ValueError, match="Begriff ohne Link am Ende: begriff-eins"):
        handbook.terms(handbook.parse(TERMS_SAMPLE.replace("[Mehr dazu](#ziel)", "Ohne Link.")))


def test_every_term_is_short_plain_and_leads_to_a_section():
    """#397 AC6; #403: a text may link further sections, which counts by its visible words."""
    book = handbook.load()
    terms = handbook.terms(book)
    details = {section.anchor for section in book.sections} - {term.anchor for term in terms}

    assert len(terms) >= 6
    assert len({term.title for term in terms}) == len(terms)
    for term in terms:
        assert term.anchor.startswith("begriff-") and term.title != term.anchor, term.anchor
        text = re.sub(r"\[([^\]]+)\]\(#[a-z0-9-]+\)", r"\1", term.text)
        assert 2 <= len(re.split(r"(?<=[.!?])\s+", text)) <= 4, term.anchor
        assert len(text) <= 450, term.anchor
        assert not re.search(r"[$`=\\_*\[\]<>]|\.py\b", text), term.anchor
        assert {term.detail, *re.findall(r"\]\(#([a-z0-9-]+)\)", term.text)} <= details, term.anchor


def test_every_term_of_a_view_model_is_in_the_handbook():
    """#397 AC6: a view model cannot name a term the handbook does not know; #398: nor can a heading.

    #403 AC5: and no term of the handbook is left without a mark.
    """
    used = {
        node.value
        for path in (handbook.PACKAGE_DIR / "web").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("begriff-")
    }
    # Section headings are literals of the browser code.
    headings = {
        anchor
        for path in (handbook.PACKAGE_DIR / "web" / "static" / "js").glob("*.js")
        for anchor in re.findall(r'"(begriff-[a-z0-9-]+)"', path.read_text(encoding="utf-8"))
    }

    assert used and headings
    assert (used | headings) == {term.anchor for term in handbook.terms(handbook.load())}


# #403 AC4: where each entry of "Glossar – Kennzahlen", which the web pages no longer show, is explained now:
# name in the glossary -> section or term and words that must stand there.
GLOSSARY_COVER = {
    "Umsatz": ("analyse-fundamental", "| Umsatz |"),
    "EBIT / Operating Income": ("analyse-fundamental", "EBIT (Operating Income)"),
    "Nettogewinn / Net Income": ("analyse-fundamental", "Nettogewinn (Net Income)"),
    "Brutto-, operative und Nettomarge": ("analyse-fundamental", "Brutto-, operative und Nettomarge"),
    "CFO / Operating Cash Flow": ("analyse-fundamental", "CFO (Operating Cash Flow)"),
    "Capex": ("analyse-fundamental", "| Capex |"),
    "FCF / Free Cash Flow": ("analyse-fundamental", "FCF (Free Cashflow)"),
    "TTM": ("analyse-fundamental", "TTM (Trailing Twelve Months)"),
    "ROIC": ("roic", "Kapitalrendite (ROIC)"),
    "SBC / Stock Based Compensation": ("analyse-fundamental", "SBC (Stock Based Compensation)"),
    "Working Capital": ("analyse-fundamental", "| Working Capital |"),
    "EPS": ("analyse-fundamental", "| EPS |"),
    "KGV / P/E": ("kgv", "Kurs-Gewinn-Verhältnis"),
    "Forward P/E": ("analyse-fundamental", "| Forward P/E |"),
    "EV/EBITDA": ("analyse-fundamental", "| EV/EBITDA |"),
    "Reverse DCF": ("reverse-dcf", "vom FCFF-Modell"),
    "Kursrendite": ("analyse-technik", "**Kursrendite**"),
    "Gesamtrendite-Näherung": ("analyse-technik", "**Gesamtrendite-Näherung**"),
    "Drawdown": ("kursrisiko", "Drawdown"),
    "Volatilität": ("kursrisiko", "Volatilität"),
    "OHLC / SMA": ("analyse-technik", "**OHLC**"),
    "EPS-Überraschung": ("analyse-sentiment", "EPS-Überraschung"),
    "Dividendenrendite TTM": ("begriff-dividendenrendite", "letzten zwölf Monate"),
    "Analysten-Spanne": ("analyse-sentiment", "**Analysten-Spanne**"),
    "Implizite Volatilität (IV)": ("optionen", "implizite Volatilität"),
    "Abrufstand / Meldestichtag": ("analyse-sentiment", "**Meldestichtag**"),
}


def test_every_glossary_figure_the_web_no_longer_lists_is_explained():
    """#403 AC4: a new glossary entry needs its place in the handbook as well."""
    body = dict(glossary_sections())["Kennzahlen"]
    names = [line.split("|")[1].strip() for line in body.splitlines()[2:] if line.startswith("|")]
    book = handbook.load()

    assert names == list(GLOSSARY_COVER)
    for name, (anchor, words) in GLOSSARY_COVER.items():
        assert words in book.section(anchor).body, name


def test_no_web_page_explains_in_a_title_attribute_or_an_old_hint_line():
    """#403 AC3, AC5: a phone shows no ``title``; only the theme switch has one."""
    static = handbook.PACKAGE_DIR / "web" / "static"
    for path in static.rglob("*.js"):
        source = path.read_text(encoding="utf-8")
        # ``{ title: heading }`` takes a key of an answer apart, it sets nothing.
        assert not re.search(r"""(?<![\w.$-])title:(?!\s*heading\b)|\.title\s*=|Attribute\(\s*["']title""", source), path.name
        assert "Im Handbuch: " not in source and "handbookLinks" not in source, path.name
    page = (static / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'\stitle="([^"]*)"', page) == ["Hell oder dunkel"]


def test_details_hold_further_content_only():
    """#403 AC5: lists, tables and forms; a new ``<details>`` needs its place here and in the docs."""
    static = handbook.PACKAGE_DIR / "web" / "static"
    found = {
        path.name: count
        for path in (static / "js").glob("*.js")
        if (count := len(re.findall(r"""el\(\s*["']details["']""", path.read_text(encoding="utf-8"))))
    }

    assert found == {
        "analysis.js": 1,  # usage notes and the glossaries of charts and sources
        "handbook.js": 1,  # table of contents
        "markets.js": 1,  # released events
        "positions.js": 1,  # all values of a position
        "theme.js": 1,  # table and CSV of a chart
        "valuation-detail.js": 1,  # all values of the overview
        "valuation-editor.js": 1,  # the form
        "view.js": 1,  # data status
    }
    index_html = (static / "index.html").read_text(encoding="utf-8")
    assert re.findall(r"""<details\b[^>]*>""", index_html) == [
        '<details id="status-areas" class="status-areas" hidden>',
    ]  # per-area data-age list in the status bar (#467)


def test_blocks_separate_images_from_markdown():
    body = handbook.parse(SAMPLE).section("passage").body
    assert handbook.blocks(body) == [
        "**Besondere Größe.** Eine Passage ohne Überschrift.\n\n```\n# kein Titel\n"
        "## keine Überschrift\n```",
        handbook.Image("Bild", handbook.PACKAGE_DIR / "handbook_dcf.svg"),
        "Nach dem Bild.",
    ]


def test_links_point_to_the_current_code_line_on_github():
    line = inspect.getsourcelines(handbook.parse)[1]
    url = handbook.REPOSITORY_URL + "src/portfolio_dashboard/handbook.py"
    assert handbook.resolve_link("handbook.py", "handbook.py#parse") == (
        f"handbook.py:{line}", f"{url}#L{line}"
    )
    assert handbook.resolve_link("handbook.py", "handbook.py#missing") == ("handbook.py", url)
    assert handbook.resolve_link("X", "../../docs/HANDBOOK.md") == (
        "X", handbook.REPOSITORY_URL + "docs/HANDBOOK.md"
    )
    assert handbook.resolve_link("H", "../../docs/WATCHLIST_VIEW.md#heatmap") == (
        "H", handbook.REPOSITORY_URL + "docs/WATCHLIST_VIEW.md#heatmap"
    )
    assert handbook.resolve_link("K", "#eins") == ("K", "#eins")
    assert handbook.resolve_link("Q", "https://example.org/a") == ("Q", "https://example.org/a")


def test_code_line_finds_members_and_names_inside_functions(tmp_path):
    source = tmp_path / "sample.py"
    source.write_text(
        "LIMIT = 3\n"
        "class Box:\n"
        "    size: int = 1\n"
        "    def area(self):\n"
        "        inner = 2\n"
        "        return inner\n"
        "def outer():\n"
        "    if True:\n"
        "        total = 1\n"
        "    def nested():\n"
        "        return total\n"
        "    return nested\n",
        encoding="utf-8",
    )
    lines = {symbol: handbook.code_line(source, symbol) for symbol in (
        "LIMIT", "Box", "Box.size", "Box.area", "Box.inner", "Box.area.inner",
        "outer.total", "outer.nested", "missing",
    )}
    assert lines == {
        "LIMIT": 1, "Box": 2, "Box.size": 3, "Box.area": 4, "Box.inner": None,
        "Box.area.inner": 5, "outer.total": 9, "outer.nested": 10, "missing": None,
    }
    assert handbook.code_line(tmp_path / "absent.py", "x") is None
    # A changed file is read again: the line follows the code.
    source.write_text("\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    later = source.stat().st_mtime_ns + 1_000_000_000
    os.utime(source, ns=(later, later))
    assert handbook.code_line(source, "outer.total") == 10


def test_every_reference_in_the_handbook_resolves():
    book = handbook.load()
    anchors = {section.anchor for section in book.sections}
    text = handbook.HANDBOOK_PATH.read_text(encoding="utf-8")
    targets = LINK.findall(text) + re.findall(r"!\[[^\]]*\]\(([^)\s]+)\)", text)
    assert len(targets) > 150
    for target in targets:
        if target.startswith("#"):
            assert target[1:] in anchors, target
        elif not target.startswith("https://"):
            path, _, symbol = target.partition("#")
            assert (handbook.PACKAGE_DIR / path).resolve().is_file(), target
            if symbol:
                assert handbook.code_line(handbook.PACKAGE_DIR / path, symbol), target


def test_every_hint_names_an_existing_section():
    exploration_anchors = {
        anchor
        for value in exploration_view.HANDBOOK_SECTIONS.values()
        for anchor in ((value,) if isinstance(value, str) else value)
    }
    used = set(ui.TECHNICAL_SECTIONS) | exploration_anchors
    for path in handbook.PACKAGE_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"hint", "hinted"}):
                used |= {const.value for arg in node.args for const in ast.walk(arg)
                         if isinstance(const, ast.Constant) and isinstance(const.value, str)}
    book = handbook.load()
    assert len(used) >= 20
    for anchor in used:
        assert handbook.summary(book.section(anchor)).text, anchor


def test_contents_lists_chapters_and_sections():
    book = handbook.parse(SAMPLE)
    assert handbook_view.contents(book) == (
        "- [1 Erstes Kapitel](#eins)\n    - [1.1 Abschnitt](#abschnitt)"
    )


def test_contents_has_a_section_per_analysis_tab_and_per_new_indicator():
    contents = handbook_view.contents(handbook.load())
    for anchor in (
        "analyse-technik", "analyse-fundamental", "analyse-sentiment",
        "widerstaende", "macd", "relative-staerke", "bollinger-baender", "atr-stop-abstand",
        "relatives-volumen", "on-balance-volume", "volumenprofil",
    ):
        assert f"](#{anchor})" in contents, anchor


@pytest.mark.parametrize(("anchor", "tab"), [
    ("analyse-technik", "Technik"),
    ("analyse-fundamental", "Fundamental"),
    ("analyse-sentiment", "Sentiment"),
])
def test_chapter_six_table_lists_each_theme_under_its_tab_area(anchor, tab):
    """The handbook table of a tab names the same areas and themes as the navigation."""
    areas: dict[str, tuple[int, ...]] = {}
    for line in handbook.load().section(anchor).body.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split(" | ")]
        if line.startswith("|") and (cells[1] == "–" or cells[1].isdigit()):
            themes = () if cells[1] == "–" else (int(cells[1]),)
            areas[cells[0]] = areas.get(cells[0], ()) + themes
    assert list(areas.items()) == list(exploration_view.TAB_GROUPS[tab].items())


def test_handbook_view_renders_every_chapter_and_section(demo):
    demo.run()
    assert demo.radio(key=AREA_RADIO_KEY).options[-1] == handbook_view.AREA
    demo.radio(key=AREA_RADIO_KEY).set_value(handbook_view.AREA).run()
    assert not demo.exception
    book = handbook.load()
    assert [h.value for h in demo.header] == [s.title for s in book.sections if s.level == 2]
    assert [h.value for h in demo.subheader] == [s.title for s in book.sections if s.level == 3]
    assert demo.expander[0].label == "Inhalt"
    assert not demo.get("html")  # no jump requested, no scrolling
    markdown = "\n".join(block.value for block in demo.markdown)
    assert any(block.value.startswith(f"**{book.title}.** ") for block in demo.markdown)
    assert "](#rsi)" in markdown and "technicals.py:" in markdown
    assert "](technicals.py#" not in markdown


def test_hint_jumps_to_the_section_and_back_keeps_the_depot_state(demo):
    demo.run()
    demo.segmented_control(key="_dashboard.course_period").set_value("Woche").run()
    hint = demo.button(key="handbook-open-positions-rsi")
    assert hint.label == "4.6 RSI (14)"
    hint.click().run()
    assert not demo.exception
    assert demo.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-rsi" in demo.get("html")[0].proto.body
    assert demo.button(key="handbook-back").label == "Zurück zu Depot"
    demo.run()  # any later run keeps the way back
    assert not demo.get("html")
    assert demo.button(key="handbook-back").label == "Zurück zu Depot"
    demo.button(key="handbook-back").click().run()
    assert not demo.exception
    assert demo.radio(key=AREA_RADIO_KEY).value == "Depot"
    assert demo.session_state[COURSE_PERIOD_KEY] == "Woche"
    assert demo.subheader[0].value == "Kursentwicklung · Woche"


def test_analysis_hint_returns_to_the_same_topic_group(demo, monkeypatch):
    def forbidden():
        raise AssertionError("Demo attempted a provider fetch")

    monkeypatch.setattr("portfolio_dashboard.exploration.data.fetch", forbidden)
    demo.run()
    tab = exploration_view.FUNDAMENTAL_AREA
    demo.radio(key=AREA_RADIO_KEY).set_value(tab).run()
    demo.selectbox(key=exploration_view.COMPANY_KEY).select_index(1).run()
    company = demo.selectbox(key=exploration_view.COMPANY_KEY).value
    demo.segmented_control(key=exploration_view.GROUP_KEYS[tab]).set_value("Kapital & Bilanz").run()
    demo.button(key="handbook-open-exploration-21-roic").click().run()
    assert not demo.exception
    assert demo.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-roic" in demo.get("html")[0].proto.body
    demo.button(key="handbook-back").click().run()
    assert not demo.exception
    assert demo.radio(key=AREA_RADIO_KEY).value == tab
    assert demo.segmented_control(key=exploration_view.GROUP_KEYS[tab]).value == "Kapital & Bilanz"
    assert demo.selectbox(key=exploration_view.COMPANY_KEY).value == company


def test_back_from_remembered_analysis_area_opens_technik(demo):
    """A session already reading the handbook can return after the area rename."""
    demo.session_state[ui.AREA_KEY] = handbook_view.AREA
    demo.session_state[handbook_view.ORIGIN_KEY] = ("Analyse", "roic")
    demo.run()
    demo.button(key="handbook-back").click().run()
    assert not demo.exception
    assert demo.radio(key=AREA_RADIO_KEY).value == exploration_view.TECHNIK_AREA


def test_leaving_the_handbook_by_the_selector_forgets_the_way_back(demo):
    demo.run()
    demo.button(key="handbook-open-positions-rsi").click().run()
    demo.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    demo.radio(key=AREA_RADIO_KEY).set_value(handbook_view.AREA).run()
    assert not demo.exception
    assert not [b for b in demo.button if b.key == "handbook-back"]
    assert handbook_view.ORIGIN_KEY not in demo.session_state


def test_watchlist_hint_returns_with_the_search_text(demo):
    demo.run()
    demo.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    demo.text_input(key=WATCHLIST_FILTER_QUERY_KEY).input("Demo").run()
    demo.button(key="handbook-open-watchlist-period-kursperioden").click().run()
    assert demo.button(key="handbook-back").label == "Zurück zu Watchlist"
    demo.button(key="handbook-back").click().run()
    assert not demo.exception
    assert demo.text_input(key=WATCHLIST_FILTER_QUERY_KEY).value == "Demo"


def test_unsaved_assumptions_survive_the_way_through_the_handbook(demo):
    app = open_detail()
    app.text_input(key=WACC).set_value("9").run()
    app.button(key="handbook-open-detail-calculation-dcf").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert app.button(key="handbook-back").label == "Zurück zu Fundamental"
    app.button(key="handbook-back").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == "Fundamental"
    assert app.segmented_control(key="exploration.group.fundamental").value == "Innerer Wert"
    assert app.subheader[1].value == "Details und Annahmen: Demo-Aktie A"
    assert app.text_input(key=WACC).value == "9"


@pytest.mark.parametrize("hint", [
    "valuation-measures-kursvergleich", "valuation-measures-zielpreis", "valuation-matrix-matrix",
])
def test_valuation_hint_returns_to_filtered_overview(demo, hint):
    """The handbook returns to the valuation sub-area with its own search filter."""
    app = opened(demo.run())
    app.text_input(key="valuation.query").set_value("us").run()
    app.button(key=f"handbook-open-{hint}").click().run()
    app.button(key="handbook-back").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == "Fundamental"
    assert app.segmented_control(key="exploration.group.fundamental").value == "Innerer Wert"
    assert app.text_input(key="valuation.query").value == "us"
