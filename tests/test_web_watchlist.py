"""Tests for ``GET /api/watchlist`` and the Watchlist view of the web app (#225).

The API is checked against ``watchlist_view`` and the Streamlit demo, which read the same
bundled snapshot. The view runs against real answers, so a field the server does not
deliver fails here.
"""

import json
import re
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache

import pytest
from streamlit.testing.v1 import AppTest
from test_snapshot_source import (
    _build_live_payloads,
    _copy_demo_snapshot,
    _rewrite_core,
    _write_live_snapshot,
)
from test_web_depot import DAILY_AT, _by_label, _cells, _client
from test_web_positions import FIELD, SHEET, _demo_streamlit
from test_web_treemap import _run, _view

from portfolio_dashboard.backend.export import SNAPSHOT_SCHEMA
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.technicals import High52wResult, MomentumResult
from portfolio_dashboard.treemap import (
    MOMENTUM_12_1_COLUMN,
    NOT_AVAILABLE,
    TECH_HIGH_DISTANCE,
    format_percent,
)
from portfolio_dashboard.ui import (
    AREA_RADIO_KEY,
    PERIOD_RADIO_KEY,
    WATCHLIST_AREA,
    heatmap_height,
)
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_sheet import SHEET_VALUE_LABEL
from portfolio_dashboard.watchlist_view import (
    SORT_FIELDS,
    build_kpis,
    build_rows,
    build_status_notes,
    sort_rows,
)
from portfolio_dashboard.web.views.watchlist import (
    CORRELATION_COLUMNS,
    NOT_CALCULATED_REASON,
    PERIODS,
    watchlist_view,
)

# Demo-Krypto has no Yahoo mapping, so "Heute" is its Sheet value.
SHEET_ROW = "Demo-Krypto"


def _bundle() -> WatchlistBundle:
    """Return the decoded Watchlist state of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).watchlist_bundle()


@lru_cache
def _answer(period: str = "heute") -> str:
    """Return the server's answer for the demo snapshot as JSON text."""
    response = _client(SnapshotSource.from_demo()).get("/api/watchlist", params={"period": period})
    assert response.status_code == 200, response.text
    return response.text


def _body(period: str = "heute") -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer(period))


def _rows_by_name(body: dict) -> dict[str, dict]:
    """Index the rows of one answer by name."""
    return {row["name"]: row for row in body["rows"]}


def _texts(lines: list[dict]) -> list[str]:
    """Return the detail lines as they read on the page."""
    return [line["label"] + line["text"] for line in lines]


def _streamlit_watchlist(monkeypatch, period: str) -> AppTest:
    """Open the Watchlist of the Streamlit demo in one Zeitraum."""
    app = _demo_streamlit(monkeypatch)
    app.radio(key=AREA_RADIO_KEY).set_value(WATCHLIST_AREA)
    app.run()
    app.segmented_control(key=PERIOD_RADIO_KEY).set_value(period)
    app.run()
    assert not app.exception
    return app


@pytest.mark.parametrize("key", PERIODS)
def test_api_has_the_rows_and_kpi_texts_of_watchlist_view(monkeypatch, key):
    """AC1: as many rows as ``build_rows``, and the KPI texts Streamlit shows."""
    label = PERIODS[key]
    entries = _bundle().entries
    body = _body(key)

    expected = sort_rows(build_rows(entries, label))
    assert len(body["rows"]) == len(build_rows(entries, label)) == 6
    assert [row["name"] for row in body["rows"]] == [row.name for row in expected]

    kpis = build_kpis(entries, label)
    assert [(kpi["display"], kpi["note"]) for kpi in body["kpis"]] == [
        (kpis.count_label, None),
        (kpis.coverage_label, kpis.coverage_note),
        (kpis.winner_label, kpis.winner_note),
        (kpis.loser_label, kpis.loser_note),
    ]

    app = _streamlit_watchlist(monkeypatch, label)
    assert [(metric.label, metric.value, metric.delta) for metric in app.metric] == [
        (kpi["label"], kpi["display"], kpi["note"] or "") for kpi in body["kpis"]
    ]
    captions = [caption.value for caption in app.caption]
    assert set(body["kpi_captions"]) <= set(captions)


@pytest.mark.parametrize("key", PERIODS)
def test_table_cells_show_the_streamlit_table(monkeypatch, key):
    """Column order and texts of every row equal the Streamlit dataframe.

    The web app adds the two correlation columns behind the 52-week distance (#366).
    """
    body = _body(key)

    frame = _streamlit_watchlist(monkeypatch, PERIODS[key]).dataframe[0].value

    columns = list(frame.columns)
    after_high = columns.index(TECH_HIGH_DISTANCE) + 1
    columns[after_high:after_high] = CORRELATION_COLUMNS
    for row in body["rows"]:
        assert [field["label"] for field in row["fields"]] == columns
    for row, (_, shown) in zip(body["rows"], frame.iterrows(), strict=True):
        cells = _by_label(row["fields"])
        for column, value in shown.items():
            # Streamlit formats these two numeric columns only when it draws them.
            if column in (MOMENTUM_12_1_COLUMN, TECH_HIGH_DISTANCE):
                value = (
                    NOT_AVAILABLE if value != value else format_percent(Decimal(str(value)))
                )
            assert cells[column]["display"] == value, (row["name"], column)


def test_every_missing_value_names_its_reason():
    """"n. v." carries a German reason, either in the text or with the cell."""
    for key in PERIODS:
        missing = [cell for cell in _cells(_body(key)) if NOT_AVAILABLE in cell["display"]]
        assert missing
        for cell in missing:
            assert cell.get("reason") or re.search(r"n\. v\. \(.+\)", cell["display"]), cell
    cells = _by_label(_rows_by_name(_body("woche"))[SHEET_ROW]["fields"])
    assert cells["Kursentwicklung (%)"] == {
        "label": "Kursentwicklung (%)", "display": "n. v.", "value": None, "tone": "na",
        "reason": "keine Yahoo-Zuordnung im Blatt", "term": "begriff-kursentwicklung",
    }
    # "na" lets the browser sort a missing ticker last.
    assert cells["Ticker"] == {"label": "Ticker", "display": "—", "value": None, "tone": "na"}


def test_sheet_fallback_value_shows_the_streamlit_source_label(monkeypatch):
    """AC3: the row, its tile, its sheet and the Streamlit table name the Sheet value alike."""
    row = _rows_by_name(_body())[SHEET_ROW]
    frame = _streamlit_watchlist(monkeypatch, "Heute").dataframe[0].value
    streamlit_row = frame[frame["Name"] == SHEET_ROW].iloc[0]

    cells = _by_label(row["fields"])
    assert cells["Quelle"]["display"] == streamlit_row["Quelle"] == SHEET_VALUE_LABEL
    assert cells["Kurs"]["display"] == streamlit_row["Kurs"]
    assert cells["Kurs"]["display"].endswith("(Sheet)")
    assert row["tag"] == "Sheet-Wert"
    assert f"Quelle: {SHEET_VALUE_LABEL}" in _texts(row["detail_lines"])
    assert f"Quelle: {SHEET_VALUE_LABEL}" in row["tooltip"]

    result = _list_view(
        _body(),
        f"""
        const row = rows(view).find((one) => text(all(one, "th")[0]) === {json.dumps(SHEET_ROW)});
        const tile = tiles(view).find((one) => text(all(one, "title")[0]).startsWith({json.dumps(SHEET_ROW)}));
        tap(row);
        console.log(JSON.stringify({{
          cells: all(row, "td").map(text), tile: all(tile, "text").map(text), sheet: items(),
        }}));
        """,
    )

    assert SHEET_VALUE_LABEL in result["cells"]
    assert result["tile"] == [SHEET_ROW, "-2,30 %", "Sheet-Wert"]
    assert result["sheet"] == _texts(row["detail_lines"])


def test_data_status_notes_are_those_of_streamlit():
    """The notes below the list come from ``build_status_notes``."""
    bundle = _bundle()

    status = _body()["data_status"]

    assert status["notes"] == list(build_status_notes(bundle.entries, bundle.snapshot.warnings))
    assert status["notes"]


@pytest.mark.parametrize("period", ["seit-kauf", "Heute", "quartal"])
def test_unknown_period_is_rejected(period):
    """The Watchlist knows the four course periods only."""
    response = _client(SnapshotSource.from_demo()).get(
        "/api/watchlist", params={"period": period}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Unbekannter Zeitraum. Erlaubt sind: heute, woche, monat, jahr."
    )
    assert tuple(PERIODS.values()) == PERIOD_LABELS


def test_unusable_snapshot_answers_with_its_reason(tmp_path):
    """Without a snapshot the view gets ``available: false`` and the German message."""
    body = _client(SnapshotSource.from_dir(tmp_path)).get("/api/watchlist").json()

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def test_snapshot_without_watchlist_says_so(tmp_path):
    """A snapshot without the Watchlist result is named, not shown as an empty list."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(
        directory, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'watchlist'")
    )

    body = _client(SnapshotSource.from_dir(directory)).get("/api/watchlist").json()

    assert body == {
        "available": False,
        "message": "Daten nicht verfügbar: Watchlist fehlt im Snapshot.",
    }


def test_every_period_includes_a_newer_live_file(tmp_path):
    """The live overlay reaches "Heute" and the price in every Zeitraum, as in Streamlit (#203)."""
    directory = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    first = coordinator.watchlist_bundle().entries[0].item.name
    live_at = DAILY_AT + timedelta(minutes=30)
    _write_live_snapshot(directory, live_at, _build_live_payloads(coordinator, live_at))

    client = _client(SnapshotSource.from_dir(directory))
    rows = {
        key: _rows_by_name(client.get("/api/watchlist", params={"period": key}).json())[first]
        for key in PERIODS
    }

    assert rows["heute"]["period"]["display"] == "+7,77 %"
    assert rows["woche"]["period"] == _rows_by_name(_body("woche"))[first]["period"]
    live_price = _by_label(rows["heute"]["fields"])["Kurs"]
    assert live_price != _by_label(_rows_by_name(_body())[first]["fields"])["Kurs"]
    assert all(_by_label(row["fields"])["Kurs"] == live_price for row in rows.values())


def test_cached_state_and_empty_watchlist_are_named():
    """A kept earlier state shows its message; an empty sheet tab has its own note."""
    bundle = _bundle()
    kept = replace(bundle, using_cached_stand=True, status_message="Stand von gestern (synthetisch)")
    assert watchlist_view(kept, "heute")["message"] == "Stand von gestern (synthetisch)"
    assert watchlist_view(bundle, "heute")["message"] is None

    empty = watchlist_view(replace(bundle, entries=()), "heute")
    assert (empty["rows"], empty["empty_note"]) == ([], "Das Watchlist-Blatt enthält keine Einträge.")

    result = _view(
        {"/api/watchlist?period=heute": empty},
        """
        const { watchlistView } = await load("js/watchlist.js");
        const view = watchlistView();
        await flush();
        console.log(JSON.stringify({
          notes: notes(view), kpis: byClass(view, "kpi").length, tables: all(view, "table").length,
        }));
        """,
    )

    assert result["notes"][0] == empty["empty_note"]
    assert (result["kpis"], result["tables"]) == (0, 0)


def _list_view(body: dict, script: str) -> object:
    """Run ``script`` on the drawn Watchlist view of ``body`` as ``view``."""
    return _view(
        {"/api/watchlist?period=heute": body},
        f"""{SHEET}
        const {{ watchlistView }} = await load("js/watchlist.js");
        const view = watchlistView();
        await flush();
        {script}""",
    )


def _tile_names(rows) -> list[str]:
    """Return the tooltip heading each row's tile starts with."""
    return [row.name + (f" ({row.ticker})" if row.ticker else "") for row in rows]


def test_category_filter_shows_only_its_rows():
    """AC2: "Demo" lists and draws the rows of that category and no other."""
    body = _body()
    assert body["filters"]["category"]["options"] == ["Alle", "Demo", "Ohne Kategorie"]
    rows = sort_rows(build_rows(_bundle().entries, "Heute"))

    result = _list_view(
        body,
        """
        const seen = {};
        for (const value of ["Demo", "Ohne Kategorie", "Alle"]) {
          select(view, "Kategorie", value);
          seen[value] = { list: listed(view), tiles: names(view), count: notes(view) };
        }
        console.log(JSON.stringify(seen));
        """,
    )

    for category in ("Demo", "Ohne Kategorie", "Alle"):
        wanted = [row for row in rows if category in ("Alle", row.category)]
        assert result[category]["list"] == [row.name for row in wanted]
        assert result[category]["tiles"] == _tile_names(wanted)
    assert len(result["Demo"]["list"]) == 4
    assert any(note.startswith("4 von 6 Einträgen sichtbar") for note in result["Demo"]["count"])
    assert any(note.startswith("Alle 6 Einträge") for note in result["Alle"]["count"])


def test_type_filter_and_search_act_together():
    """The search reads name, ticker, Yahoo symbol and category, as Streamlit's does."""
    result = _list_view(
        _body(),
        """
        const input = all(view, "input")[0];
        const search = (value) => {
          input.listeners.input({ target: { value } });
          return listed(view).sort();
        };
        const seen = [search("democ"), search("demo-ny"), search("krypto"), search(" DEMO ")];
        select(view, "Instrumenttyp", "ETF");
        seen.push(search("demo"));
        seen.push(search("democ"));
        console.log(JSON.stringify({
          seen, empty: notes(view), tiles: tiles(view).length, input: all(view, "input")[0] === input,
        }));
        """,
    )

    everything = sorted(row["name"] for row in _body()["rows"])
    assert result["seen"] == [
        ["Demo-Aktie US"],  # Yahoo symbol DEMOC
        ["Demo-Aktie NYSE"],
        [SHEET_ROW],
        everything,
        ["Demo-ETF DE"],
        [],
    ]
    assert "Keine Watchlist-Einträge für die Heatmap sichtbar." in result["empty"]
    assert "Keine Watchlist-Einträge für die aktuelle Filterauswahl." in result["empty"]
    assert result["tiles"] == 0
    # The field is not rebuilt, so it keeps the focus while typing.
    assert result["input"]


def test_every_sort_orders_list_and_tiles_like_streamlit():
    """All sort fields in both directions equal ``sort_rows``; missing values come last."""
    rows = build_rows(_bundle().entries, "Heute")

    result = _list_view(
        _body(),
        f"""
        const seen = [[null, null, listed(view), names(view)]];
        for (const field of {json.dumps(SORT_FIELDS)}) {{
          select(view, "Sortierung", field);
          for (const order of ["Absteigend", "Aufsteigend"]) {{
            select(view, "Reihenfolge", order);
            seen.push([field, order, listed(view), names(view)]);
          }}
        }}
        console.log(JSON.stringify(seen));
        """,
    )

    assert len(result) == 1 + 2 * len(SORT_FIELDS)
    for field, order, listed, drawn in result:
        expected = sort_rows(
            rows, field or SORT_FIELDS[0], descending=order != "Aufsteigend"
        )
        assert listed == [row.name for row in expected], (field, order)
        assert drawn == _tile_names(expected), (field, order)


def test_choices_survive_a_tab_change_and_fall_back_without_the_option():
    """The next visit keeps search, filter and order; a vanished category counts as "Alle"."""
    result = _list_view(
        _body(),
        """
        select(view, "Kategorie", "Ohne Kategorie");
        select(view, "Sortierung", "Name");
        select(view, "Reihenfolge", "Aufsteigend");
        all(view, "input")[0].listeners.input({ target: { value: "demo-" } });
        let next = watchlistView();
        await flush();
        const kept = [listed(next), all(next, "input")[0].attributes.value];
        answers["/api/watchlist?period=heute"].filters.category.options.pop();
        next = watchlistView();
        await flush();
        console.log(JSON.stringify([kept, listed(next).length]));
        """,
    )

    assert result == [[["Demo-Krypto", "Demo-ohne Kurs"], "demo-"], 6]


def _long_body(count: int) -> dict:
    """Return the demo answer with ``count`` synthetic rows named "Wert 00", "Wert 01", …"""
    body = _body()
    [first] = [row for row in body["rows"] if row["name"] == SHEET_ROW]
    names = [f"Wert {index:02}" for index in range(count)]
    body["rows"] = [
        {**first, "id": index, "name": name, "ticker": None, "search": [name]}
        for index, name in enumerate(names)
    ]
    return body


MORE = """
const more = (root = view) => all(root, "button").filter((button) => text(button).startsWith("Alle anzeigen"));
"""


def test_a_long_list_starts_with_20_rows_and_shows_all_on_request():
    """Tiles, count, search and order cover all rows; the button adds the rows left out."""
    result = _list_view(
        _long_body(45),
        MORE + """
        const search = all(view, "input")[0].listeners.input;
        const seen = {};
        const state = () => [listed(view).length, listed(view)[0], names(view).length, more().map(text)];
        seen.start = [...state(), notes(view).some((line) => line.startsWith("Alle 45 Einträge"))];
        search({ target: { value: "wert 4" } });
        seen.found = state();
        search({ target: { value: "" } });
        select(view, "Sortierung", "Name");
        select(view, "Reihenfolge", "Absteigend");
        seen.sorted = state();
        const [button] = more();
        seen.button = button.attributes;
        button.listeners.click();
        seen.all = state();
        seen.order = listed(view);
        // The keyboard goes on at the first new row, whose tap opens its sheet.
        seen.focus = text(document.activeElement);
        tap(rows(view)[44]);
        seen.sheet = sheetTitle.textContent;
        console.log(JSON.stringify(seen));
        """,
    )

    assert result["start"] == [20, "Wert 00", 45, ["Alle anzeigen (45)"], True]
    assert result["found"] == [5, "Wert 40", 5, []]
    assert result["sorted"] == [20, "Wert 44", 45, ["Alle anzeigen (45)"]]
    assert result["button"] == {"type": "button", "class": "action"}
    assert result["all"] == [45, "Wert 44", 45, []]
    assert result["order"] == [f"Wert {index:02}" for index in reversed(range(45))]
    assert (result["focus"], result["sheet"]) == ("Wert 24", "Wert 00")


def test_the_choice_to_show_all_rows_survives_search_and_tab_change():
    """Once asked for, the whole list stays, as search, filters and order do."""
    result = _list_view(
        _long_body(21),
        MORE + """
        more()[0].listeners.click();
        for (const value of ["wert 1", ""]) all(view, "input")[0].listeners.input({ target: { value } });
        const next = watchlistView();
        await flush();
        console.log(JSON.stringify([[view, next].map((one) => [listed(one).length, more(one).length])]));
        """,
    )

    assert result == [[[21, 0], [21, 0]]]


def test_view_draws_every_period_the_server_delivers():
    """The requested paths are valid for the server, and no field the view reads is missing."""
    answers = {f"/api/watchlist?period={key}": _body(key) for key in PERIODS}

    result = _view(
        answers,
        """
        const { watchlistView } = await load("js/watchlist.js");
        const view = watchlistView();
        const loading = text(view);
        await flush();
        const [periods] = byClass(view, "segments");
        const seen = [];
        for (const button of [...periods.children]) {
          button.listeners.click();
          await flush();
          seen.push({
            title: text(all(view, "h2")[0]),
            kpis: byClass(view, "kpi").map((kpi) => all(kpi, "p").map(text)[0]),
            tiles: tiles(view).length,
            text: text(view),
          });
        }
        console.log(JSON.stringify({ loading, requests, seen }));
        """,
    )

    assert result["loading"] == "Watchlist wird geladen …"
    assert result["requests"] == ["/api/watchlist?period=heute", *answers]
    for key, seen in zip(PERIODS, result["seen"], strict=True):
        body = answers[f"/api/watchlist?period={key}"]
        assert seen["title"] == body["title"]
        assert seen["kpis"] == [kpi["label"] for kpi in body["kpis"]]
        # Every row keeps its tile, also without a value.
        assert seen["tiles"] == 6
        for expected in (*body["kpi_captions"], body["heatmap_title"]):
            assert expected in seen["text"]
        assert not re.search("undefined|null|NaN|object", seen["text"])


def test_tap_on_a_tile_or_row_opens_the_detail_sheet():
    """The sheet names the row and lists every value and period; no line leads away."""
    body = _body()

    result = _list_view(
        body,
        """
        const read = () => ({
          title: sheetTitle.textContent, lines: items(),
          links: all(sheetBody, "a").map((link) => link.attributes.href),
        });
        tiles(view)[0].listeners.click();
        const fromTile = read();
        const last = rows(view).at(-1);
        tap(last);
        const fromRow = read();
        sheet.open = false;
        tap(last, {});
        console.log(JSON.stringify({ fromTile, fromRow, reason: sheet.open }));
        """,
    )

    first, last = body["rows"][0], body["rows"][-1]
    assert result["fromTile"] == {
        "title": f"{first['name']} ({first['ticker']})",
        "lines": _texts(first["detail_lines"]),
        "links": [],
    }
    assert (result["fromRow"]["title"], result["fromRow"]["lines"]) == (
        last["name"], _texts(last["detail_lines"]),
    )
    # All four periods are listed, so nothing needs another request.
    assert set(PERIOD_LABELS) <= {line["label"] for line in first["detail_lines"]}
    # A tap on "n. v." in the list shows the reason, not the sheet.
    assert result["reason"] is False


def test_route_opens_the_watchlist_view():
    """``#/watchlist`` shows the view instead of the placeholder."""
    result = _run(
        """
        const { showRoute } = await load("js/shell.js");
        globalThis.fetch = () => new Promise(() => {});
        const view = document.createElement("main");
        showRoute("#/watchlist", document.createElement("nav"), view);
        console.log(JSON.stringify(JSON.stringify(view)));
        """
    )

    assert "Watchlist wird geladen …" in result
    assert "folgt in einem späteren Schritt" not in result


@pytest.mark.parametrize("count", [1, 24, 25, 229, 254, 400])
def test_map_height_follows_the_streamlit_rule(count):
    """Many tiles make the map higher, so their labels fit."""
    height = _run(f"""
        const {{ mapHeight }} = await load("js/view.js");
        console.log(JSON.stringify(mapHeight({count})));
    """)

    assert height == heatmap_height(count)


def test_watchlist_map_grows_with_its_rows_and_shrinks_with_the_search():
    body = _body()
    body["rows"] = [{**body["rows"][0], "id": index, "name": f"Demo {index}", "search": [f"Demo {index}"]}
                    for index in range(100)]
    heights = _list_view(
        body,
        """
        const height = () => byClass(view, "treemap")[0].attributes.style;
        const before = height();
        all(view, "input")[0].listeners.input({ target: { value: "Demo 99" } });
        console.log(JSON.stringify([before, height()]));
        """,
    )

    assert heights == ["height: 784px", "height: 480px"]


def test_tile_tag_is_drawn_only_where_it_fits():
    """A third line appears below name and percentage if the tile is high enough."""
    drawn = _run(
        """
        const { render } = await load("kit/treemap.js");
        const draw = (width, height, tag) => {
          const tile = { value: 1, name: "Demo", percent: { display: "+1,25 %", value: 1.25 }, tag, tooltip: [] };
          const [node] = render([tile], width, height, 2, "Treemap").children;
          return node.children.slice(2).map((part) => part.children[0].data);
        };
        console.log(JSON.stringify([
          draw(150, 50, "Sheet-Wert"), draw(150, 49, "Sheet-Wert"),
          draw(80, 60, "zwischengespeichert"), draw(150, 60, null),
        ]));
        """
    )

    assert drawn == [
        ["Demo", "+1,25 %", "Sheet-Wert"],
        ["Demo", "+1,25 %"],
        ["Demo", "+1,25 %", "zwischen…"],
        ["Demo", "+1,25 %"],
    ]


def test_demo_rows_show_the_stored_correlations():
    body = _body()
    rows = _rows_by_name(body)

    def cells(name):
        found = _by_label(rows[name]["fields"])
        return [(found[c]["display"], found[c].get("reason")) for c in CORRELATION_COLUMNS]

    assert cells("Demo-Aktie US") == [("0,35", None), ("-0,12", None)]
    assert cells("Demo-Aktie NYSE") == [
        (NOT_AVAILABLE, "Weniger als 49 gemeinsame Wochenrenditen."), ("0,21", None)]
    assert cells(SHEET_ROW) == [(NOT_AVAILABLE, "keine Yahoo-Zuordnung im Blatt")] * 2
    assert not any(row["candidate"] for row in body["rows"])
    assert body["candidate_filter"]["label"] == "Unter Druck, nicht im Depot"
    note = body["candidate_filter"]["note"]
    assert "Eine Auswahlregel, keine Empfehlung." in note
    # NYSE has no 52-week high; the two rows without mapping have neither value.
    assert note.endswith("Daten dafür fehlen bei 3 von 6 Einträgen.")


def test_server_marks_the_rows_of_the_candidate_filter():
    """AC1 and AC2: the rule decides, and a held listing never matches."""
    bundle = _bundle()
    pressed = tuple(
        replace(entry, high_52w=High52wResult(Decimal(-30)),
                momentum_12_1=MomentumResult(Decimal(-5)))
        if entry.item.mapping is not None else entry
        for entry in bundle.entries
    )

    # One listing is held by its symbol (Demo-Aktie US), one by its ISIN (Demo-Aktie DE).
    body = watchlist_view(replace(bundle, entries=pressed), "heute", ("DEMOC", "XXDEMO000060"))

    assert sorted(row["name"] for row in body["rows"] if row["candidate"]) == [
        "Demo-Aktie NYSE", "Demo-ETF DE"]
    assert "(Abgleich über ISIN oder Yahoo-Symbol)" in body["candidate_filter"]["note"]
    assert body["candidate_filter"]["note"].endswith("bei 2 von 6 Einträgen.")


def test_the_isin_never_reaches_the_browser():
    """#388: it only serves the depot comparison."""
    assert any(entry.item.isin for entry in _bundle().entries)
    assert "XXDEMO" not in _answer()


def test_a_snapshot_from_before_the_isin_still_shows_the_watchlist(tmp_path):
    """AC6 (#388): a result of symbols only and items without the field."""
    def as_before(conn):
        conn.execute(
            "UPDATE results SET payload = ? WHERE scope = 'watchlist' AND name = 'held'",
            ('["DEMOC"]',),
        )
        where = "WHERE scope = 'watchlist' AND name = 'bundle'"
        (text,) = conn.execute(f"SELECT payload FROM results {where}").fetchone()
        assert '"isin"' in text
        bundle = json.loads(
            text, object_hook=lambda node: {k: v for k, v in node.items() if k != "isin"})
        conn.execute(f"UPDATE results SET payload = ? {where}", (json.dumps(bundle),))

    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, as_before, schema=SNAPSHOT_SCHEMA - 1)

    response = _client(SnapshotSource.from_dir(directory)).get("/api/watchlist")

    assert response.status_code == 200, response.text
    assert response.json() == _body()


@pytest.mark.parametrize("statement", [
    "DELETE FROM results WHERE scope = 'watchlist' AND name IN ('held', 'correlation')",
    "UPDATE results SET payload = '{' WHERE scope = 'watchlist' AND name IN ('held', 'correlation')",
], ids=["missing", "broken"])
def test_a_snapshot_without_the_results_shows_the_watchlist_as_before(tmp_path, statement):
    """AC5."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(statement))

    response = _client(SnapshotSource.from_dir(directory)).get("/api/watchlist")

    assert response.status_code == 200, response.text
    body, full = response.json(), _body()
    for row, before in zip(body["rows"], full["rows"], strict=True):
        cells = _by_label(row["fields"])
        for column in CORRELATION_COLUMNS:
            assert cells[column]["display"] == NOT_AVAILABLE
            assert cells[column]["reason"] == NOT_CALCULATED_REASON
        assert [f for f in row["fields"] if f["label"] not in CORRELATION_COLUMNS] == [
            f for f in before["fields"] if f["label"] not in CORRELATION_COLUMNS]
        assert not row["candidate"]
    assert body["kpis"] == full["kpis"]
    assert body["candidate_filter"]["note"].endswith(
        "bei 6 von 6 Einträgen (Depotabgleich noch nicht berechnet).")


def test_candidate_filter_combines_with_search_type_and_category():
    """AC4: list and tiles show the same selection, and the choice stays."""
    body = _body()
    marked = ["Demo-Aktie US", "Demo-ETF DE"]
    for row in body["rows"]:
        row["candidate"] = row["name"] in marked

    result = _list_view(
        body,
        """
        const [input, box] = all(view, "input");
        const state = () => ({ list: listed(view).sort(), tiles: tiles(view).length });
        const toggle = (checked) => box.listeners.change({ target: { checked } });
        const seen = [];
        toggle(true);
        seen.push(state());
        const counted = notes(view);
        select(view, "Instrumenttyp", "ETF");
        seen.push(state());
        select(view, "Instrumenttyp", "Alle");
        input.listeners.input({ target: { value: "aktie" } });
        seen.push(state());
        input.listeners.input({ target: { value: "" } });
        select(view, "Kategorie", "Ohne Kategorie");
        seen.push(state());
        select(view, "Kategorie", "Alle");
        const next = watchlistView();
        await flush();
        const kept = [all(next, "input")[1].attributes.checked !== undefined, listed(next).length];
        toggle(false);
        seen.push(state());
        console.log(JSON.stringify({ seen, counted, kept }));
        """,
    )

    assert [state["list"] for state in result["seen"][:4]] == [
        marked, ["Demo-ETF DE"], ["Demo-Aktie US"], []]
    assert [state["tiles"] for state in result["seen"]] == [2, 1, 1, 0, 6]
    assert any(note.startswith("2 von 6 Einträgen sichtbar") for note in result["counted"])
    assert body["candidate_filter"]["note"] in result["counted"]
    assert result["kept"] == [True, 2]


def test_headings_and_sheet_lines_carry_their_marks():
    """#399 AC3, AC7: every explained column and sheet line is a button, and no other."""
    body = _body()
    terms = _client(SnapshotSource.from_demo()).get("/api/handbook/terms").json()
    row = body["rows"][0]
    name = json.dumps(body["candidate_filter"]["label"])

    result = _view(
        {"/api/watchlist?period=heute": body, "/api/handbook/terms": terms},
        f"""{SHEET}{FIELD}
        const {{ watchlistView }} = await load("js/watchlist.js");
        const view = watchlistView();
        await flush();
        const marks = (root) => byClass(root, "term").map(text);
        const head = all(view, "thead")[0];
        const heads = all(head, "th").filter((th) => marks(th).length).map(text);
        await press(mark(head, "Korrelation Depot 49 W"));
        const explained = shown();
        const tiles_ = byClass(view, "kpi").map((kpi) => all(kpi, "p").slice(0, 1).flatMap(marks));
        const [rule] = byClass(view, "note").filter((one) => marks(one).includes({name}));
        const [toggle] = byClass(view, "switch");
        tap(rows(view)[0]);
        console.log(JSON.stringify({{
          heads, explained, opened: sheet.open, tiles: tiles_, rule: text(rule), toggle: marks(toggle),
          title: marks(all(sheetBody, "h3")[0]),
          lines: all(sheetBody, "li").map((item) => [marks(item), text(item)]),
        }}));
        """,
    )

    assert result["heads"] == [
        "Kursentwicklung (%)", "SMA200", "Kursmomentum 12–1 (%)", "Abstand 52W-Hoch (%)",
        *CORRELATION_COLUMNS, "Quelle", "Kursstand",
    ]
    title, explanation, _ = result["explained"]
    assert title == "Korrelation mit dem Depot"
    for part in ("Nahe 1", "um 0 kein Zusammenhang", "unter 0 eher entgegengesetzt"):
        assert part in explanation
    assert result["tiles"] == [[], [body["kpis"][1]["label"]], [], []]
    assert result["rule"] == body["candidate_filter"]["note"]
    assert result["toggle"] == []
    assert result["title"] == [body["title"]]
    assert result["lines"] == [
        [[line["label"]] if "term" in line else [], line["label"] + line["text"]]
        for line in row["detail_lines"]
    ]
    assert [line["label"] for line in row["detail_lines"] if "term" in line] == [
        "SMA200", "Kursmomentum 12–1 (%)", "Abstand 52W-Hoch", "Kursentwicklung Heute", "Quelle",
        "Kursstand", *PERIOD_LABELS,
    ]


def test_watchlist_listing_metadata_never_leaks_isin():
    """#550 AC1: mapped rows carry non-ISIN listing metadata; unmapped rows carry None."""
    body = _body()
    mapped = [row for row in body["rows"] if row["listing"] is not None]
    unmapped = [row for row in body["rows"] if row["listing"] is None]
    assert mapped and unmapped
    assert all(set(row["listing"]) == {"symbol", "venue", "currency"} for row in mapped)
    assert "XXDEMO" not in _answer()


def test_watchlist_links_unique_report_and_refuses_ambiguous_or_duplicate_symbol():
    """#550 AC1: unique rows open dated history; duplicate symbols or conflicting ISINs never guess."""
    result = _run(
        """
        const { matchWatchlistRowToReports } = await load("js/report-status.js");
        const rowA = { name: "Alpha", listing: { symbol: "ALPH.DE", venue: "GER", currency: "EUR" } };
        const rowDup1 = { name: "Dup 1", listing: { symbol: "DUPL", venue: "NMS", currency: "USD" } };
        const rowDup2 = { name: "Dup 2", listing: { symbol: "DUPL", venue: "NYQ", currency: "USD" } };
        const rowConflict = { name: "Conf", listing: { symbol: "CONF", venue: "NMS", currency: "USD" } };
        const rowNone = { name: "None", listing: { symbol: "NONE.DE", venue: "GER", currency: "EUR" } };
        const rowUnmapped = { name: "Raw", listing: null };
        const allRows = [rowA, rowDup1, rowDup2, rowConflict, rowNone, rowUnmapped];

        const reports = [
          {
            report_id: "1".repeat(32),
            completed_at: "2026-12-20T10:00:00+00:00",
            identity: { symbol: "ALPH.DE", venue: "GER", currency: "EUR", isin: "XX1" },
          },
          {
            report_id: "2".repeat(32),
            completed_at: "2026-12-30T10:00:00+00:00",
            identity: { symbol: "ALPH.DE", venue: "GER", currency: "EUR", isin: "XX1" },
          },
          {
            report_id: "3".repeat(32),
            completed_at: "2026-12-28T10:00:00+00:00",
            identity: { symbol: "DUPL", venue: "NMS", currency: "USD", isin: "XX2" },
          },
          {
            report_id: "4".repeat(32),
            completed_at: "2026-12-28T10:00:00+00:00",
            identity: { symbol: "CONF", venue: "NMS", currency: "USD", isin: "XX3" },
          },
          {
            report_id: "5".repeat(32),
            completed_at: "2026-12-29T10:00:00+00:00",
            identity: { symbol: "CONF", venue: "NMS", currency: "USD", isin: "XX4" },
          },
        ];

        console.log(JSON.stringify({
          linked: matchWatchlistRowToReports(rowA, allRows, reports),
          duplicate: matchWatchlistRowToReports(rowDup1, allRows, reports),
          conflict: matchWatchlistRowToReports(rowConflict, allRows, reports),
          none: matchWatchlistRowToReports(rowNone, allRows, reports),
          unmapped: matchWatchlistRowToReports(rowUnmapped, allRows, reports),
        }));
        """,
    )

    assert result["linked"]["state"] == "linked"
    assert result["linked"]["latest"]["report_id"] == "2" * 32
    assert result["linked"]["count"] == 2
    assert result["duplicate"]["state"] == "ambiguous"
    assert result["duplicate"]["latest"] is None
    assert result["conflict"]["state"] == "ambiguous"
    assert result["conflict"]["latest"] is None
    assert result["none"]["state"] == "none"
    assert result["unmapped"]["state"] == "unlinked"


def test_watchlist_sheet_shows_report_history_empty_and_unavailable_states():
    """#550 AC1: open sheet shows linked report links, explicit empty and unavailable states."""
    body = _body()
    row = next(item for item in body["rows"] if item["listing"] is not None)
    listing = row["listing"]
    report_id = "a" * 32

    result = _view(
        {"/api/watchlist?period=heute": body},
        f"""{SHEET}
        const {{ loadReportSession, resetReportSessionForTest }} = await load("js/report-session.js");
        const {{ watchlistView }} = await load("js/watchlist.js");
        const realFetch = globalThis.fetch;
        let mode = "linked";
        globalThis.fetch = async (path) => {{
          if (path === "/api/reports/auth/session") {{
            return new Response(JSON.stringify({{
              enabled: true, authenticated: false, owner: false, auth_configured: true, writer_enabled: false,
            }}));
          }}
          if (path.startsWith("/api/reports")) {{
            if (mode === "error") {{
              return new Response(JSON.stringify({{ detail: "Speicher vorübergehend nicht erreichbar." }}), {{ status: 503 }});
            }}
            return new Response(JSON.stringify({{
              items: mode === "empty" ? [] : [{{
                report_id: {json.dumps(report_id)},
                origin: "web_assessment",
                origin_label: "Web-Einschätzung",
                completed_at: "2026-12-30T10:00:00+00:00",
                identity: {json.dumps(listing)},
                latest_dcf_revision: 1,
                statuses: {{ replica: {{ status: "acked" }}, watchlist: {{ status: "done" }} }},
              }}],
              next_cursor: null,
            }}));
          }}
          return realFetch(path);
        }};
        await loadReportSession({{ force: true }});
        const view = watchlistView();
        await flush();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const target = rows(view).find((tr) => text(tr).includes({json.dumps(row["name"])}));
        tap(target);
        const linkedText = text(sheetBody);
        const linkedHrefs = all(sheetBody, "a").map((a) => a.attributes.href);

        mode = "empty";
        const {{ invalidateWatchlistReports }} = await load("js/watchlist.js");
        invalidateWatchlistReports();
        const emptyView = watchlistView();
        await flush();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const emptyTarget = rows(emptyView).find((tr) => text(tr).includes({json.dumps(row["name"])}));
        tap(emptyTarget);
        const emptyBarText = text(emptyView);
        const emptySheetText = text(sheetBody);

        mode = "error";
        invalidateWatchlistReports();
        const errorView = watchlistView();
        await flush();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const errorTarget = rows(errorView).find((tr) => text(tr).includes({json.dumps(row["name"])}));
        tap(errorTarget);
        const errorBarText = text(errorView);
        const errorSheetText = text(sheetBody);

        resetReportSessionForTest();
        console.log(JSON.stringify({{
          barText: text(view), linkedText, linkedHrefs,
          emptyBarText, emptySheetText,
          errorBarText, errorSheetText,
        }}));
        """,
    )

    assert "1 Bericht im Archiv" in result["barText"]
    assert "Neuesten Bericht öffnen" in result["linkedText"]
    assert f"#/berichte/{report_id}" in result["linkedHrefs"]
    assert "#/berichte?symbol=" in " ".join(result["linkedHrefs"])
    assert "Noch keine gespeicherten Berichte im Archiv." in result["emptyBarText"]
    assert "Noch keine gespeicherten Berichte im Archiv." in result["emptySheetText"]
    assert "Speicher vorübergehend nicht erreichbar." in result["errorBarText"]
    assert "Erneut laden" in result["errorBarText"]
    assert "Speicher vorübergehend nicht erreichbar." in result["errorSheetText"]


def test_watchlist_delayed_reports_do_not_overwrite_sheet_after_detach():
    """#550 review fix: resolving /api/reports after leaving Watchlist keeps another view's sheet intact."""
    body = _body()
    row = next(item for item in body["rows"] if item["listing"] is not None)
    result = _view(
        {"/api/watchlist?period=heute": body},
        f"""{SHEET}
        const {{ loadReportSession, resetReportSessionForTest }} = await load("js/report-session.js");
        const {{ invalidateWatchlistReports, watchlistView }} = await load("js/watchlist.js");
        const realFetch = globalThis.fetch;
        let resolveReports;
        globalThis.fetch = async (path) => {{
          if (path === "/api/reports/auth/session") {{
            return new Response(JSON.stringify({{
              enabled: true, authenticated: false, owner: false, auth_configured: true, writer_enabled: false,
            }}));
          }}
          if (path.startsWith("/api/reports")) {{
            return new Promise((resolve) => {{
              resolveReports = () => resolve(new Response(JSON.stringify({{ items: [], next_cursor: null }})));
            }});
          }}
          return realFetch(path);
        }};
        await loadReportSession({{ force: true }});
        invalidateWatchlistReports();
        const view = watchlistView();
        await flush();
        const target = rows(view).find((tr) => text(tr).includes({json.dumps(row["name"])}));
        tap(target);
        // Simulate navigating away and opening another view's sheet before /api/reports finishes.
        sheetBody.replaceChildren("Anderes Sheet");
        resolveReports();
        await flush();
        await new Promise((resolve) => setTimeout(resolve, 40));
        const kept = text(sheetBody);
        resetReportSessionForTest();
        console.log(JSON.stringify({{ kept }}));
        """,
    )
    assert result["kept"] == "Anderes Sheet"
