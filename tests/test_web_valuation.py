"""Tests for ``GET /api/valuation`` and Fundamental › Innerer Wert of the web app (#236).

The API is checked against the stored overview and the Streamlit demo, which read the same
bundled snapshot. The view runs against real answers, so a field the server does not
deliver fails here.
"""

import json
from dataclasses import replace
from functools import lru_cache
from urllib.parse import urlencode

import pytest
from test_snapshot_source import _copy_demo_snapshot, _rewrite_core
from test_valuation_ui import expander_labels, metrics, opened
from test_web_depot import _by_label, _cells, _client
from test_web_positions import SHEET, _demo_streamlit
from test_web_shell import _run

import portfolio_dashboard.valuation_view as streamlit_view
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.valuation_overview import (
    MISSING_OVERVIEW_MESSAGE,
    NO_ROWS_NOTE,
    SCOPE_WATCHLIST,
    SHOW_UNVALUED,
    SHOW_VALUED,
    SORT_BY_DISCOUNT,
    SORT_BY_TICKER,
    SORT_DESC,
    build_valuation_trend_matrix,
    coverage,
    sort_rows,
)
from portfolio_dashboard.valuation_snapshot import ValuationOverview
from portfolio_dashboard.web.server import UNKNOWN_FILTER_MESSAGE
from portfolio_dashboard.web.views.valuation import _row, valuation_view

# The Streamlit widget of each query parameter of the endpoint.
WIDGETS = {
    "scope": ("radio", streamlit_view.SCOPE_KEY),
    "q": ("text_input", streamlit_view.QUERY_KEY),
    "show": ("selectbox", streamlit_view.SHOW_KEY),
    "sort": ("selectbox", streamlit_view.SORT_FIELD_KEY),
    "order": ("selectbox", streamlit_view.SORT_ORDER_KEY),
}


def _overview() -> ValuationOverview:
    """Return the stored overview of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).valuation_overview()


@lru_cache
def _answer(query: str = "") -> str:
    """Return the server's answer for the demo snapshot as JSON text."""
    response = _client(SnapshotSource.from_demo()).get(f"/api/valuation?{query}")
    assert response.status_code == 200, response.text
    return response.text


def _body(**params: str) -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer(urlencode(params)))


def _displays(row: dict) -> dict[str, str]:
    """Return the table texts of one row by column."""
    return {field["label"]: field["display"] for field in row["fields"]}


@pytest.mark.parametrize("params", [
    {},
    {"scope": SCOPE_WATCHLIST},
    {"q": "us"},
    {"q": "gibt es nicht"},
    {"show": SHOW_UNVALUED, "sort": SORT_BY_TICKER},
    {"show": SHOW_VALUED, "sort": SORT_BY_DISCOUNT, "order": SORT_DESC},
])
def test_api_rows_kpis_and_matrix_show_the_streamlit_texts(monkeypatch, params):
    """AC1: with the demo snapshot both apps show the same rows and KPI texts."""
    body = _body(**params)
    app = opened(_demo_streamlit(monkeypatch))
    for name, value in params.items():
        widget, key = WIDGETS[name]
        getattr(app, widget)(key=key).set_value(value)
        app.run()
    assert not app.exception

    table = app.dataframe[0].value.to_dict("records") if app.dataframe else []
    assert [_displays(row) for row in body["rows"]] == table
    assert {kpi["label"]: kpi["display"] for kpi in body["kpis"]} == metrics(app)

    markdown = [item.value for item in app.markdown]
    matrix = body["matrix"]
    # Without any considered stock both apps show the note instead of the four fields.
    if not matrix["empty_note"]:
        assert all(f"**{cell['title']}**" in markdown for cell in matrix["cells"])
    captions = [caption.value for caption in app.caption]
    matrix_caption = matrix["empty_note"] or matrix["summary"]
    assert {body["table_caption"], *body["kpi_captions"], matrix_caption} <= set(captions)
    labels = expander_labels(app)
    for section in (body["excluded"], body["data_status"]):
        assert f"{section['label']} ({len(section['notes'])})" in labels


def test_default_answer_holds_the_stored_rows_and_the_stored_texts():
    """AC1: rows follow ``sort_rows`` and ``to_display_dict``; details are the rows' lines."""
    body = _body()
    rows = [row for row in sort_rows(_overview().rows) if row.considered]

    assert [_displays(row) for row in body["rows"]] == [row.to_display_dict() for row in rows]
    assert [row["detail_lines"] for row in body["rows"]] == [list(row.detail_lines()[1:]) for row in rows]
    assert body["stand"] == "Bewertungsstand: 23.10.2026, 12:00 UTC"
    assert body["demo_note"] and body["empty_note"] is None
    assert [hint["anchor"] for hint in body["matrix"]["hints"]] == ["matrix"]


def test_a_stock_without_assumptions_says_so():
    """AC2: the status is "Annahmen fehlen", and its missing values name that reason."""
    body = _body()
    row = next(row for row in body["rows"] if row["name"] == "Demo-Aktie US")
    fields = _by_label(row["fields"])

    assert fields["Status"]["display"] == "Annahmen fehlen"
    assert (fields["Basis"]["display"], fields["Basis"]["reason"]) == ("n. v.", "Annahmen fehlen")
    assert any(note.startswith("Demo-Aktie US: Annahmen fehlen – ") for note in body["data_status"]["notes"])


def test_missing_values_carry_a_reason_and_no_value_is_coloured_as_a_signal():
    """Every "n. v." names its cause; a discount is neither gain nor loss."""
    cells = list(_cells(_body()))

    assert {cell["tone"] for cell in cells} == {"neutral", "na"}
    missing = [cell for cell in cells if "n. v." in cell["display"]]
    assert missing and all(cell["reason"] != "Grund nicht verfügbar" for cell in missing)
    empty = _body(q="gibt es nicht")
    assert _by_label(empty["kpis"])["Mit Modellwert"]["reason"] == "Keine Aktie im aktuellen Filter"
    assert _by_label(empty["kpis"])["Mit Modellwert"]["value"] is None


def test_a_target_price_missing_for_the_safety_margin_names_it():
    """A valued row without a safety margin has no target price, for that reason."""
    valued = next(row for row in _overview().rows if row.has_model_value)

    row = _row(replace(valued, base_safety_margin=None, target_label="n. v."))

    assert _by_label(row["fields"])["Zielpreis (Basis)"]["reason"] == "Sicherheitsabschlag im Basisszenario fehlt"


def test_an_overview_without_rows_says_that_there_is_nothing():
    """Neither depot nor Watchlist entries: the Streamlit sentence instead of a table."""
    overview = ValuationOverview((), coverage(()), build_valuation_trend_matrix(()), ())

    body = valuation_view(
        overview, valuation_at=None, demo=False,
        scope="Alle", query="", show="Alle Einträge", sort_by="Name", descending=False,
    )

    assert body["empty_note"] == NO_ROWS_NOTE
    assert body["rows"] == [] and body["demo_note"] is None
    assert body["stand"] == "Bewertungsstand: n. v. – Zeitstempel fehlt im Snapshot."


@pytest.mark.parametrize("name", ["scope", "show", "sort", "order"])
def test_an_unknown_choice_is_rejected(name):
    """Only the offered options filter and sort."""
    response = _client(SnapshotSource.from_demo()).get("/api/valuation", params={name: "x"})

    assert response.status_code == 422
    assert response.json() == {"detail": UNKNOWN_FILTER_MESSAGE}


@pytest.mark.parametrize(("statement", "message"), [
    ("DELETE FROM results WHERE scope = 'valuation'", MISSING_OVERVIEW_MESSAGE),
    ("UPDATE results SET payload = '[]' WHERE scope = 'valuation'", SNAPSHOT_UNAVAILABLE_MESSAGE),
])
def test_a_missing_or_broken_overview_answers_with_its_reason(tmp_path, statement, message):
    """Valuation results not yet published, or unreadable ones."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(statement))

    body = _client(SnapshotSource.from_dir(directory)).get("/api/valuation").json()

    assert body == {"available": False, "message": message}


def test_unusable_snapshot_answers_with_its_reason(tmp_path):
    """Without a snapshot the view gets ``available: false`` and the German message."""
    body = _client(SnapshotSource.from_dir(tmp_path)).get("/api/valuation").json()

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def _browser(script: str, *queries: dict[str, str]) -> object:
    """Open ``#/fundamental/innerer-wert`` in the shell with the demo answers and run ``script``.

    :param script: Module code using ``view``, ``requests`` and the helpers of ``SHEET``.
    :param queries: Parameters of each further request the script triggers, in the browser's order.
    :return: Parsed JSON the script prints.
    """
    client = _client(SnapshotSource.from_demo())
    paths = ["/api/analysis/navigation", "/api/companies", "/api/valuation?"]
    paths += [f"/api/valuation?{urlencode(query)}" for query in queries]
    answers = {path: client.get(path).json() for path in paths}
    return _run(
        f"""
        const answers = {json.dumps(answers)};
        const {{ showRoute }} = await load("shell.js");
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const requests = [];
        globalThis.history = {{ replaceState: () => {{}} }};
        globalThis.fetch = async (path) => {{
          requests.push(path);
          return new Response(JSON.stringify(answers[path] ?? {{ available: false, message: `? ${{path}}` }}));
        }};
        const tick = () => new Promise((resolve) => setTimeout(resolve, 20));
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const classed = (node, name) => all(node, "div").filter((one) => one.attributes.class === name);
        {SHEET}
        showRoute("#/fundamental/innerer-wert", tabbar, view);
        await tick();
        {script}
        """
    )


def test_view_shows_kpis_matrix_and_table_without_company_controls():
    """Scope: no company picker and no analysis controls, as in Streamlit (#181)."""
    body = _body()

    shown = _browser("""
        const [kpis] = classed(view, "kpis");
        tap(rows(view)[0]);
        console.log(JSON.stringify({
          labels: all(view, "label").map((label) => label.children[0].data),
          current: all(view, "a").filter((link) => link.attributes["aria-current"]).map(text),
          kpis: classed(kpis, "kpi").map((tile) => tile.children.slice(0, 2).map(text)),
          matrix: classed(view, "matrix").flatMap((matrix) => all(matrix, "h3")).map(text),
          entries: classed(view, "matrix").flatMap((matrix) => all(matrix, "strong")).map(text),
          headings: all(view, "h2").map(text),
          table: rows(view).map((row) => [text(all(row, "th")[0]), ...all(row, "td").map(text)]),
          sections: all(view, "summary").map(text).filter((label) => label.endsWith(")")),
          sheet: [sheetTitle.textContent, items()],
          requests,
        }));
    """)

    assert shown["labels"] == ["Suche", "Bestand", "Anzeige", "Sortierung", "Reihenfolge"]
    assert shown["current"] == ["Innerer Wert"]
    assert shown["kpis"] == [[kpi["label"], kpi["display"]] for kpi in body["kpis"]]
    assert shown["matrix"] == [cell["title"] for cell in body["matrix"]["cells"]]
    assert shown["entries"] == [
        entry["heading"] for cell in body["matrix"]["cells"] for entry in cell["entries"]
    ]
    assert shown["headings"] == [body["matrix"]["title"], body["table_title"]]
    # A cell with a reason shows its text and, after a tap, the reason.
    assert shown["table"] == [
        [row["name"], *(field["display"] + field.get("reason", "") for field in row["fields"][1:])]
        for row in body["rows"]
    ]
    assert shown["sections"][-2:] == ["Ausgeschlossene Produktarten (2)", "Datenstatus & Hinweise (4)"]
    first = body["rows"][0]
    assert shown["sheet"] == [f"{first['name']} ({first['ticker']})", first["detail_lines"]]
    assert shown["requests"] == ["/api/analysis/navigation", "/api/companies", "/api/valuation?"]


def test_filters_request_the_chosen_rows_and_keep_their_fields():
    """Filters and search redraw what the server answers; the search field is not rebuilt."""
    unvalued = {"scope": "Alle", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}
    searched = {"scope": "Alle", "q": "us", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(
        f"""
        const search = all(view, "input")[0];
        select(view, "Anzeige", {json.dumps(SHOW_UNVALUED)});
        await tick();
        const unvalued = listed(view);
        search.listeners.input({{ target: {{ value: "us" }} }});
        await tick();
        console.log(JSON.stringify({{
          unvalued, searched: listed(view), kept: all(view, "input")[0] === search,
        }}));
        """,
        unvalued,
        searched,
    )

    assert shown == {
        "unvalued": [row["name"] for row in _body(**unvalued)["rows"]],
        "searched": ["Demo-Aktie US"],
        "kept": True,
    }


def test_an_answer_from_a_newer_snapshot_updates_the_valuation_stand():
    """The time above the filters belongs to the rows below them, not to the first answer."""
    query = {"scope": "Alle", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(
        f"""
        const search = all(view, "input")[0];
        answers[{json.dumps(f"/api/valuation?{urlencode(query)}")}].stand = "Bewertungsstand: neu";
        select(view, "Anzeige", {json.dumps(SHOW_UNVALUED)});
        await tick();
        console.log(JSON.stringify({{
          stands: all(view, "p").map(text).filter((line) => line.startsWith("Bewertungsstand")),
          kept: all(view, "input").length === 1 && all(view, "input")[0] === search,
        }}));
        """,
        query,
    )

    assert shown == {"stands": ["Bewertungsstand: neu"], "kept": True}
