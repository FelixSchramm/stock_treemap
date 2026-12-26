"""Tests for the position list and detail sheet of the web Depot (#224)."""

import json
import os
from dataclasses import replace

from streamlit.testing.v1 import AppTest
from test_web_depot import APP_PATH, _client, _demo_bundle, _depot, _revalued
from test_web_treemap import _body, _path, _view

from portfolio_dashboard import handbook
from portfolio_dashboard.models import DataWarning
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.treemap import WEIGHT_COLUMN_LABEL
from portfolio_dashboard.ui import FILTER_TYPE_KEY
from portfolio_dashboard.web.views.depot import depot_view

# Stand-ins for the dialog of ``index.html`` and helpers to read list and sheet.
SHEET = """
const sheet = { open: false, scrollTop: 0, showModal() { this.open = true; } };
const sheetTitle = {};
const sheetBody = document.createElement("div");
document.getElementById = (id) => ({ sheet, "sheet-title": sheetTitle, "sheet-body": sheetBody })[id];
const rows = (view) => all(view, "tbody").flatMap((body) => all(body, "tr"));
const listed = (view) => rows(view).map((row) => text(all(row, "th")[0]));
const tap = (row, within = null) => row.listeners.click({ target: { closest: () => within } });
const items = () => all(sheetBody, "li").map(text);
const select = (view, label, value) => {
  const found = all(view, "label").find((one) => text(one).startsWith(label));
  all(found, "select")[0].listeners.change({ target: { value } });
};
"""

# Puts the sheet into a dialog, opens marks as a tap does and reads the one field; needs ``SHEET``.
FIELD = """
globalThis.innerHeight = 844;
const dialog = document.createElement("dialog");
dialog.append(sheetBody);
const mark = (root, name) => byClass(root, "term").find((one) => text(one) === name);
const field = () => [...document.body.children, ...dialog.children]
  .find((node) => node.attributes.id === "term-field");
const shown = () => (field()?.open ? field().children.map(text) : null);
const event = (target) => ({
  target, detail: 1, stopped: false,
  preventDefault() {}, stopPropagation() { this.stopped = true; },
});
const press = async (button) => { button.listeners.click(event(button)); await flush(); };
"""


def _demo_streamlit(monkeypatch) -> AppTest:
    """Run the Streamlit demo, which reads the same bundled snapshot."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    return app


def _list_view(body: dict, script: str) -> object:
    """Run ``script`` on the drawn Depot view of ``body`` as ``view``."""
    return _view(
        {_path("heute"): body},
        f"{SHEET}const view = depotView();\nawait flush();\n{script}",
    )


def _named(*entries: tuple[str, str]) -> dict:
    """Return the demo answer with one synthetic position per name and ticker."""
    body = _body()
    first = body["positions"][0]
    body["positions"] = [
        {**first, "id": index, "name": name, "ticker": ticker}
        for index, (name, ticker) in enumerate(entries)
    ]
    return body


def test_sorting_by_weight_descending_puts_the_largest_position_first():
    """AC1: "Depotanteil" sorts by value, both ways, with "n. v." always last."""
    positions = [
        {
            "id": index,
            "name": name,
            "fields": [{
                "label": WEIGHT_COLUMN_LABEL,
                "display": "n. v." if value is None else f"{value},00 %",
                "value": value,
                "tone": "na" if value is None else "neutral",
            }],
        }
        for index, (name, value) in enumerate(
            [("Zehn", 10), ("Ohne", None), ("Sechzig", 60), ("Neun", 9), ("Auch Neun", 9)]
        )
    ]

    result = _view(
        {},
        f"""
        const {{ sortPositions }} = await load("js/positions.js");
        const positions = {json.dumps(positions)};
        const order = (column, ascending) => sortPositions(positions, column, ascending).map((p) => p.name);
        console.log(JSON.stringify([
          order({json.dumps(WEIGHT_COLUMN_LABEL)}, false),
          order({json.dumps(WEIGHT_COLUMN_LABEL)}, true),
          order("Name", false),
          order("RSI (14)", false),
          positions.map((p) => p.name),
        ]));
        """,
    )

    assert result == [
        ["Sechzig", "Zehn", "Auch Neun", "Neun", "Ohne"],
        ["Auch Neun", "Neun", "Zehn", "Sechzig", "Ohne"],
        ["Zehn", "Sechzig", "Ohne", "Neun", "Auch Neun"],
        # A sort option without a field (no technical signals) leaves the name order.
        ["Auch Neun", "Neun", "Ohne", "Sechzig", "Zehn"],
        ["Zehn", "Ohne", "Sechzig", "Neun", "Auch Neun"],
    ]


def test_sort_controls_reorder_the_list_and_survive_a_tab_change():
    """AC1: the default is value descending; the chosen column and direction stay."""
    result = _list_view(
        _body(),
        f"""
        const steps = [listed(view)];
        select(view, "Sortierung", "Name");
        steps.push(listed(view));
        select(view, "Sortierung", {json.dumps(WEIGHT_COLUMN_LABEL)});
        steps.push(listed(view));
        select(view, "Reihenfolge", "Aufsteigend");
        steps.push(listed(view));
        const next = depotView();
        await flush();
        steps.push(listed(next));
        console.log(JSON.stringify(steps));
        """,
    )

    large, small = "Demo-Aktie A", "Demo-Fonds B"
    assert result == [
        [large, small],
        [small, large],  # "Name" descends from Z to A, as in Streamlit
        [large, small],
        [small, large],
        [small, large],
    ]


def test_search_filters_the_list_by_name_or_ticker_without_case():
    """AC2: "net" keeps names and tickers that contain it; the field and the map stay."""
    body = _named(
        ("Beispiel Netzwerk", "BSP"), ("Beispiel Bank", "NET-B"),
        ("Magnet Werke", None), ("Beispiel Chemie", "CHE"),
    )

    result = _list_view(
        body,
        """
        const input = all(view, "input").find((one) => one.attributes.type === "search");
        const seen = [];
        for (const value of ["net", " NeT ", "che", "xyz", ""]) {
          input.listeners.input({ target: { value } });
          seen.push({
            names: listed(view).sort(),
            count: notes(view).find((one) => one.includes("Depotbestand.")).split(" · ")[0],
            empty: notes(view).includes("Keine Positionen für die aktuelle Filterauswahl."),
            tiles: tiles(view).length,
          });
        }
        input.listeners.input({ target: { value: "net" } });
        const next = depotView();
        await flush();
        console.log(JSON.stringify({
          seen, sameField: all(view, "input").includes(input),
          kept: all(next, "input").find((one) => one.attributes.type === "search").attributes.value,
        }));
        """,
    )

    net = ["Beispiel Bank", "Beispiel Netzwerk", "Magnet Werke"]
    assert [step["names"] for step in result["seen"]] == [
        net, net, ["Beispiel Chemie"], [],
        ["Beispiel Bank", "Beispiel Chemie", "Beispiel Netzwerk", "Magnet Werke"],
    ]
    assert [step["count"] for step in result["seen"]] == [
        "3 von 4 aktiven Positionen sichtbar", "3 von 4 aktiven Positionen sichtbar",
        "1 von 4 aktiven Positionen sichtbar", "0 von 4 aktiven Positionen sichtbar",
        "Alle 4 aktiven Positionen inkl. Datenlücken",
    ]
    assert [step["empty"] for step in result["seen"]] == [False, False, False, True, False]
    assert {step["tiles"] for step in result["seen"]} == {4}
    assert (result["sameField"], result["kept"]) == (True, "net")


def test_list_shows_the_columns_captions_and_notes_of_the_streamlit_table(monkeypatch):
    """Columns, captions and the type filter of the list read as in Streamlit."""
    app = _demo_streamlit(monkeypatch)
    columns = list(app.dataframe[0].value.columns)
    everything = [caption.value for caption in app.caption]
    app.selectbox(key=FILTER_TYPE_KEY).set_value("ETF").run()
    filtered = [caption.value for caption in app.caption]
    body = _depot(SnapshotSource.from_demo(), "heute")

    result = _list_view(
        body,
        """
        const heads = all(all(view, "thead")[0], "th").map(text);
        const shown = notes(view);
        const [status] = byClass(view, "data-status");
        all(view, "select")[0].listeners.change({ target: { value: "ETF" } });
        console.log(JSON.stringify({
          heads, shown, filtered: notes(view), listed: listed(view), status: text(status),
        }));
        """,
    )

    assert result["heads"] == columns
    for notes, captions in ((result["shown"], everything), (result["filtered"], filtered)):
        listing = [note for note in notes if "Depotbestand." in note or "Zeiträume" in note]
        assert len(listing) == 2 and set(listing) <= set(captions)
    assert set(body["table_notes"]) <= set(result["shown"])
    assert result["listed"] == ["Demo-Fonds B"]
    assert result["status"].startswith(
        f"Datenstatus & Hinweise ({len(body['data_status']['notes'])})"
    )


def test_sheet_of_a_demo_position_shows_every_streamlit_tooltip_field(monkeypatch):
    """AC3: each field label of the Streamlit tile tooltip is a line of the sheet."""
    app = _demo_streamlit(monkeypatch)
    trace = json.loads(app.get("plotly_chart")[0].proto.spec)["data"][0]
    tooltips = [hover.split("<br>") for hover in trace["hovertext"]]

    result = _list_view(
        _depot(SnapshotSource.from_demo(), "heute"),
        """
        console.log(JSON.stringify(rows(view).map((row) => {
          tap(row);
          const [details] = all(sheetBody, "details").filter((one) => text(one.children[0]) === "Alle Werte");
          return { title: sheetTitle.textContent, lines: items(), open: "open" in details.attributes };
        })));
        """,
    )

    def labels(lines: list[str]) -> set[str]:
        """Return the field names of tooltip or sheet lines."""
        return {line.split(":")[0] for line in lines}

    sheets = {sheet["title"]: sheet for sheet in result}
    assert len(tooltips) == len(sheets) == 2
    for title, *lines in tooltips:
        assert {"Typ", "Wert", "Entwicklung", "Referenzdatum"} <= labels(lines)
        assert labels(lines) <= labels(sheets[title]["lines"])
    assert not any(sheet["open"] for sheet in result)


def test_sheet_shows_technical_lines_status_and_handbook_links():
    """The sheet carries technical lines, data status and all values; no line leads away."""
    body = _depot(SnapshotSource.from_demo(), "heute")
    position = body["positions"][0]

    result = _list_view(
        body,
        """
        tap(rows(view)[0]);
        console.log(JSON.stringify({
          open: sheet.open, lines: items(), labels: all(sheetBody, "dt").map(text),
          links: all(sheetBody, "a").length, headings: all(sheetBody, "h3").map(text),
          marked: all(sheetBody, "dt").flatMap((term) => byClass(term, "term")).map(text),
          status: all(sheetBody, "li").map((item) => byClass(item, "term").map(text)).at(-1),
        }));
        """,
    )

    assert result["open"]
    assert result["headings"] == [body["title"], "Technik", "Datenstatus"]
    assert {line["label"] + line["text"] for line in position["technical_lines"]} <= set(
        result["lines"]
    )
    (status,) = [field for field in position["fields"] if field["label"] == "Status"]
    assert f"Status: {status['display']}" in result["lines"]
    assert result["labels"] == [field["label"] for field in position["fields"]]
    assert result["links"] == 0
    assert result["marked"] == [field["label"] for field in position["fields"] if "term" in field]
    assert result["status"] == ["Status"]


def test_position_without_a_tile_shows_its_values_and_import_warnings():
    """An unvalued position has no tooltip: all values are open and its warnings named."""
    warnings = (
        DataWarning("synthetic_gap", "Synthetischer Hinweis.", "instrumente", 2),
        DataWarning("synthetic_txn", "Synthetischer Journalhinweis.", "transaktionen", 2),
        DataWarning("synthetic_note", "Synthetischer Gesamthinweis."),
    )
    bundle = _demo_bundle()
    bundle = replace(bundle, snapshot=replace(bundle.snapshot, warnings=warnings))
    body = depot_view(
        _revalued(
            bundle,
            lambda position: replace(position, valuation=None)
            if position.source_row == 2 else position,
        ),
        "heute",
    )

    result = _list_view(
        body,
        """
        tap(rows(view)[1]);
        const [details] = all(sheetBody, "details").filter((one) => text(one.children[0]) === "Alle Werte");
        console.log(JSON.stringify({
          title: sheetTitle.textContent, lines: items(), open: "open" in details.attributes,
          notes: notes(sheetBody),
        }));
        """,
    )

    note = "Import-Hinweis (synthetic_gap): Zeile 2: Synthetischer Hinweis."
    assert [position["warnings"] for position in body["positions"]] == [[], [note]]
    # A warning without a row, or with a row of another table, belongs to no position; it stays in
    # the data status of the view.
    for text in ("Gesamthinweis", "Journalhinweis"):
        assert any(text in entry for entry in body["data_status"]["notes"])
    assert result["title"] == "Demo-Fonds B (DEMO-B)"
    assert note in result["lines"]
    assert result["open"]
    assert result["notes"] == [
        "Ohne positiven EUR-Wert keine Kachel; alle Werte stehen unten."
    ]


def test_tiles_open_the_sheet_by_tap_and_keyboard_but_a_reason_does_not():
    """A tile is a button; a tap on "n. v." in the table only opens its reason (#402 AC2)."""
    result = _list_view(
        _body(),
        """
        const [tile] = tiles(view);
        const opened = [];
        const probe = (act) => {
          sheet.open = false;
          sheetTitle.textContent = null;
          act();
          opened.push(sheet.open && sheetTitle.textContent);
        };
        const press = (key) => tile.listeners.keydown({ key, preventDefault() {} });
        probe(() => tile.listeners.click());
        probe(() => press("Enter"));
        probe(() => press(" "));
        probe(() => press("Tab"));
        probe(() => tap(rows(view)[1]));
        const [row] = rows(view).filter((one) => byClass(one, "term").length);
        probe(() => row.listeners.click({ target: byClass(row, "term")[0] }));
        console.log(JSON.stringify({
          opened, role: tile.attributes.role, tabindex: tile.attributes.tabindex,
        }));
        """,
    )

    first, second = "Demo-Aktie A (DEMO-A)", "Demo-Fonds B (DEMO-B)"
    assert result == {
        "opened": [first, first, first, False, second, False],
        "role": "button",
        "tabindex": "0",
    }


def _terms(node: object) -> set[str]:
    """Return every term a view model names, wherever it stands."""
    if isinstance(node, list):
        return set().union(*map(_terms, node))
    if not isinstance(node, dict):
        return set()
    own = {value for key, value in node.items() if key in ("term", "title_term")}
    return own.union(*map(_terms, node.values()))


def test_every_section_the_pages_linked_before_is_still_reachable_from_them():
    """#399 AC4, AC6: each term exists and leads on to the sections of the former links."""
    detail = {term.anchor: term.detail for term in handbook.terms(handbook.load())}
    client = _client(SnapshotSource.from_demo())
    both = {"kursperioden", "sma200", "momentum", "hoch-52w"}
    pages = {
        "/api/depot": both | {
            "rendite-seit-kauf", "trend", "unterstuetzungen", "rsi", "kreuzungen",
            "boden-kandidat",
        },
        "/api/watchlist": both,
    }

    for path, linked in pages.items():
        used = _terms(client.get(path).json())
        assert used <= set(detail), path
        assert linked <= {detail[anchor] for anchor in used}, path


def test_a_heading_and_a_name_in_the_sheet_open_their_field_and_nothing_else():
    """#399 AC1, AC2: a heading opens no position; in the sheet a tap beside closes the field."""
    terms = _client(SnapshotSource.from_demo()).get("/api/handbook/terms").json()

    result = _view(
        {_path("heute"): _depot(SnapshotSource.from_demo(), "heute"), "/api/handbook/terms": terms},
        f"""{SHEET}{FIELD}
        const view = depotView();
        await flush();
        const head = all(view, "thead")[0];
        await press(mark(head, "RSI (14)"));
        const heading = {{ field: shown(), sheet: sheet.open, row: "click" in all(head, "tr")[0].listeners }};
        tap(rows(view)[0]);
        const [values] = all(sheetBody, "details");
        await press(mark(values, "SMA200"));
        const inSheet = {{ field: shown(), inside: field().parent === dialog }};
        const beside = all(values, "dd")[0];
        const [pointer, click] = [event(beside), event(beside)];
        document.listeners.pointerdown(pointer);
        document.listeners.click(click);
        console.log(JSON.stringify({{
          heading, inSheet, after: [shown(), pointer.stopped, click.stopped, sheet.open],
        }}));
        """,
    )

    title, explanation, _ = result["heading"]["field"]
    assert title == "RSI (14)"
    assert "Über 70" in explanation and "Unter 30" in explanation
    assert (result["heading"]["sheet"], result["heading"]["row"]) == (False, False)
    assert result["inSheet"]["field"][0] == "SMA200"
    assert result["inSheet"]["inside"] is True
    assert result["after"] == [None, True, True, True]
