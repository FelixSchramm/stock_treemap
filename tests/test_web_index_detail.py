"""Tests for ``GET /api/markets/index/<name>`` and the index detail of the web app (#227).

The API is checked against the bundled demo snapshot and against the Streamlit index
detail, which reads the same loaders. The view runs against real answers, so a field the
server does not deliver fails here.
"""

import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache
from urllib.parse import quote

import pytest
from streamlit.testing.v1 import AppTest
from test_snapshot_source import (
    _build_live_payloads,
    _copy_demo_snapshot,
    _rewrite_core,
    _write_live_snapshot,
)
from test_web_depot import DAILY_AT, _by_label, _cells, _client
from test_web_markets import (
    OPEN_MARKS,
    TUESDAY,
    _bundle,
    _snapshot_with,
    _streamlit_markets,
    _terms_answer,
)
from test_web_treemap import _run, _view

from portfolio_dashboard import index_members, market_overview, start_view
from portfolio_dashboard.backend.markets import (
    MarketBundle,
    _market_group,
    _market_index,
)
from portfolio_dashboard.indices import IndexRow
from portfolio_dashboard.market_overview import MarketQuote
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, format_percent
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.web.views.markets import PERIODS, index_view

FIELDS = [
    "Unternehmen", "Kursentwicklung", "Kurs", "Marktkapitalisierung", "Anteil",
    "Yahoo-Ticker", "Kursstand", "Status",
]
PATH = "/api/markets/index/DAX?period=heute"


def _get(source: SnapshotSource, name: str = "DAX", period: str = "heute") -> dict:
    """Ask the server for the detail of one index."""
    response = _client(source, TUESDAY).get(
        f"/api/markets/index/{quote(name)}", params={"period": period}
    )
    assert response.status_code == 200, response.text
    return response.json()


@lru_cache
def _answer(period: str = "heute") -> str:
    """Return the server's DAX answer for the demo snapshot as JSON text."""
    return json.dumps(_get(SnapshotSource.from_demo(), period=period))


def _body(period: str = "heute") -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer(period))


def _members(body: dict) -> dict[str, dict]:
    """Index the fields of all members by company name."""
    return {member["name"]: _by_label(member["fields"]) for member in body["members"]}


def _with_dax_rows(change: Callable[[tuple[IndexRow, ...]], tuple[IndexRow, ...]]):
    """Return a bundle change that replaces the members of the DAX."""

    def apply(bundle: MarketBundle) -> MarketBundle:
        index = bundle.indices["DAX"].bundle
        changed = _market_index(replace(index, rows=change(index.rows)))
        return replace(bundle, indices={**bundle.indices, "DAX": changed})

    return apply


def test_dax_detail_of_the_demo_snapshot_shows_at_most_50_members():
    """AC3: the members of the snapshot, in its order, never more than the fixed limit."""
    body, stored = _body(), _bundle().indices["DAX"].bundle

    assert body["name"] == "DAX" and body["title"] == "DAX · Heute"
    assert 0 < len(body["members"]) <= index_members.TOP_N == 50
    assert [member["name"] for member in body["members"]] == [row.constituent.name for row in stored.rows]
    assert all([field["label"] for field in member["fields"]] == FIELDS for member in body["members"])


@pytest.mark.parametrize("key", PERIODS)
def test_level_members_and_tiles_follow_the_zeitraum(key):
    """Change, winner and member returns are those of the chosen period; tiles are sized by cap."""
    label, bundle, body = PERIODS[key], _bundle(), _body(key)
    index = bundle.indices["DAX"]
    dax = next(e.quote for e in bundle.groups["Weltindizes"].entries if e.quote.item.name == "DAX")

    level = body["level"]
    assert (level["label"], level["display"]) == ("DAX · Indexstand", market_overview.price_label(dax))
    assert level["change"]["display"] == format_percent(dax.percent(label))
    curve = level["curve"]
    assert curve["x"] == [day.isoformat() for day, _ in dax.closes]
    assert curve["y"] == [float(close) for _, close in dax.closes]
    assert curve["text"][0] == market_overview.price_label(replace(dax, price=dax.closes[0][1]))

    winner = index.periods[label].winner
    assert _by_label(body["kpis"])["Größter Gewinner"]["note"] == winner.name
    for member, row in zip(body["members"], index.bundle.rows, strict=True):
        assert _by_label(member["fields"])["Kursentwicklung"]["display"] == format_percent(row.percent(label))
    assert [tile["value"] for tile in body["tiles"]] == [float(tile.size) for tile in index.tiles]
    assert [tile["percent"]["display"] for tile in body["tiles"]] == [
        format_percent(index.bundle.rows[tile.row].percent(label)) for tile in index.tiles
    ]
    assert body["area"] == "Fläche: verfügbare Marktkapitalisierung"
    assert body["tiles"][0]["tooltip"][-1] == f"Flächenanteil: {_members(body)['Demo-Aktie DE']['Anteil']['display']}"


@pytest.mark.parametrize("key", ("heute", "jahr"))
def test_streamlit_shows_the_same_texts(key):
    """Level, KPIs, source line and member table are worded as in the Streamlit index detail."""
    loader = SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).markets_loader()
    app = AppTest.from_function(_streamlit_markets, default_timeout=30)
    app.query_params[start_view.INDEX_PARAM] = "DAX"
    app.session_state["_test.markets"] = {
        "load": loader.load_quotes,
        "index_loader": loader.load_index,
        "sessions": loader.sessions(),
        "clock": lambda: TUESDAY,
    }
    app.run()
    app.segmented_control(key=start_view.PERIOD_KEY).set_value(PERIODS[key]).run()
    assert not app.exception
    body = _body(key)
    level = body["level"]

    first, *rest = app.metric
    assert (first.label, first.value, first.delta) == (
        level["label"], level["display"], level["change"]["display"],
    )
    assert [(metric.label, metric.value) for metric in rest] == [
        (kpi["label"], kpi["display"]) for kpi in body["kpis"]
    ]
    captions = [caption.value for caption in app.caption]
    assert body["stand"] in captions
    assert all(kpi["note"] in captions for kpi in body["kpis"])
    table = app.dataframe[0].value
    members = _members(body)
    assert list(table["Unternehmen"]) == list(members)
    for column, field in (("Status", "Status"), ("Kursstand", "Kursstand"), ("Yahoo-Ticker", "Yahoo-Ticker")):
        assert [NOT_AVAILABLE if value == "NA" else value for value in table[column]] == [
            cells[field]["display"] for cells in members.values()
        ], column


def test_missing_member_values_show_nv_with_a_reason():
    """The demo member without a price says so in every cell that needs one."""
    body = _body()
    cells = _members(body)["Demo-ohne Kurs"]

    for label in ("Kursentwicklung", "Kurs", "Yahoo-Ticker", "Kursstand"):
        assert (cells[label]["display"], cells[label]["tone"]) == (NOT_AVAILABLE, "na"), label
    assert cells["Marktkapitalisierung"]["display"] == "5,00 Mrd. EUR"
    assert cells["Status"]["display"] == "Yahoo Finance · NA für diesen Zeitraum"
    assert all(cell.get("reason") for cell in _cells(body) if NOT_AVAILABLE in cell["display"])


def test_member_without_quote_or_cap_names_the_stored_note(tmp_path):
    """A failed or unconfirmed member stays in the table with its note as the reason."""

    def fail(rows):
        failed = IndexRow(rows[0].constituent, note="NA · Yahoo-Daten zurzeit nicht verfügbar")
        no_cap = replace(rows[1], market_cap=None, note="NA · Marktkapitalisierung nicht verfügbar")
        return (failed, no_cap, *rows[2:])

    body = _get(_snapshot_with(tmp_path, _with_dax_rows(fail)))
    failed, no_cap = list(_members(body).values())[:2]

    for label in ("Kursentwicklung", "Kurs", "Marktkapitalisierung", "Kursstand"):
        assert (failed[label]["display"], failed[label]["reason"]) == (
            NOT_AVAILABLE, "Yahoo-Daten zurzeit nicht verfügbar",
        ), label
    assert failed["Status"]["display"] == "NA · Yahoo-Daten zurzeit nicht verfügbar · NA für diesen Zeitraum"
    for label in ("Marktkapitalisierung", "Anteil"):
        assert (no_cap[label]["display"], no_cap[label]["reason"]) == (
            NOT_AVAILABLE, "Marktkapitalisierung nicht verfügbar",
        ), label
    assert no_cap["Kurs"]["display"] != NOT_AVAILABLE
    # Without a cap there is no tile, but the row stays.
    assert len(body["tiles"]) == len(body["members"]) - 2
    assert _by_label(body["kpis"])["Marktkapitalisierung"]["note"] == "4/6 Werte verfügbar"


def test_different_currencies_give_equal_tiles_and_no_sum(tmp_path):
    """Caps of different currencies are never added; every member gets the same area."""

    def mix(rows):
        return (replace(rows[0], currency="USD"), *rows[1:])

    body = _get(_snapshot_with(tmp_path, _with_dax_rows(mix)))

    assert [tile["value"] for tile in body["tiles"]] == [1.0] * len(body["members"])
    assert body["area"] == "Fläche: gleiche Kachelgrößen"
    assert "nicht addiert" in body["caption"]
    cap = _by_label(body["kpis"])["Marktkapitalisierung"]
    assert (cap["display"], cap["reason"]) == (
        NOT_AVAILABLE, "Keine gemeinsame Kapitalisierungswährung verfügbar",
    )
    assert _members(body)["Demo-Aktie DE"]["Anteil"]["reason"] == cap["reason"]
    assert body["tiles"][0]["tooltip"][-1] == "Gleiche Kachelgröße"


def test_index_without_any_gain_or_loss_says_so(tmp_path):
    """Winner and loser stay empty instead of naming an unchanged member."""

    def flatten(rows):
        flat = tuple(replace(value, percent=Decimal(0)) for value in rows[0].quote.periods)
        return (replace(rows[0], quote=replace(rows[0].quote, periods=flat)),)

    kpis = _by_label(_get(_snapshot_with(tmp_path, _with_dax_rows(flatten)))["kpis"])

    for title, reason in (
        ("Größter Gewinner", "Keine positive Kursentwicklung verfügbar"),
        ("Größter Verlierer", "Keine negative Kursentwicklung verfügbar"),
    ):
        assert (kpis[title]["display"], kpis[title]["reason"], kpis[title]["note"]) == (
            NOT_AVAILABLE, reason, reason,
        )


def test_level_is_left_out_without_a_current_index_value(tmp_path):
    """As in Streamlit, nothing is guessed; the members still show."""

    def drop_dax(bundle: MarketBundle) -> MarketBundle:
        quotes = [entry.quote for entry in bundle.groups["Weltindizes"].entries]
        quotes[0] = MarketQuote(quotes[0].item, dict.fromkeys(PERIOD_LABELS))
        return replace(bundle, groups={**bundle.groups, "Weltindizes": _market_group(tuple(quotes))})

    body = _get(_snapshot_with(tmp_path, drop_dax))

    assert body["level"] is None
    assert body["members"]


@pytest.mark.parametrize(
    "change",
    [
        lambda bundle: replace(bundle, indices={}),
        _with_dax_rows(lambda rows: tuple(IndexRow(row.constituent) for row in rows)),
        _with_dax_rows(lambda rows: ()),
    ],
)
def test_index_without_member_prices_shows_the_notice(tmp_path, change):
    """Streamlit's notice instead of a detail full of "n. v."."""
    body = _get(_snapshot_with(tmp_path, change))

    assert body == {"available": False, "message": start_view.NOT_AVAILABLE_TEXT}
    assert index_view(None, "DAX", "heute") == body


def test_unusable_snapshot_and_missing_market_data(tmp_path):
    """The answer names why there is nothing to show."""
    empty = tmp_path / "empty"
    empty.mkdir()
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'markets'"))

    assert _get(SnapshotSource.from_dir(empty)) == {
        "available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE,
    }
    assert _get(SnapshotSource.from_dir(directory)) == {
        "available": False, "message": start_view.NOT_AVAILABLE_TEXT,
    }


@pytest.mark.parametrize("name", index_members.members())
def test_every_index_with_members_answers_under_its_encoded_name(name):
    """Names with spaces and "&" reach the right index."""
    assert _get(SnapshotSource.from_demo(), name)["name"] == name


@pytest.mark.parametrize(
    ("path", "status", "detail"),
    [
        ("FTSE%20100", 404, "Für diesen Index sind keine Mitglieder hinterlegt."),
        ("dax", 404, "Für diesen Index sind keine Mitglieder hinterlegt."),
        ("DAX?period=seit-kauf", 422, "Unbekannter Zeitraum. Erlaubt sind: heute, woche, monat, jahr."),
    ],
)
def test_unknown_index_or_period_is_rejected(path, status, detail):
    """Only indices with fixed members and the four course periods exist."""
    response = _client(SnapshotSource.from_demo()).get(f"/api/markets/index/{path}")

    assert (response.status_code, response.json()["detail"]) == (status, detail)


def test_today_includes_a_newer_live_index_value(tmp_path):
    """The live overlay reaches the level of "Heute"; the members stay at the daily state (#203)."""
    directory = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    live_at = DAILY_AT + timedelta(minutes=30)
    _write_live_snapshot(directory, live_at, _build_live_payloads(coordinator, live_at))

    body = _get(SnapshotSource.from_dir(directory))

    assert body["level"]["change"] != _body()["level"]["change"]
    assert body["members"] == _body()["members"]


def _index_view(answers: dict[str, dict], script: str, sub: str = "DAX") -> object:
    """Run ``script`` on the drawn index detail as ``view``."""
    return _view(
        answers,
        f"""
        const {{ indexView, marketsView }} = await load("js/markets.js");
        const view = indexView({json.dumps(sub)});
        await flush();
        const charts = () => byClass(view, "line-chart");
        const drawCharts = () => observed.filter((one) => one.node.attributes.class === "line-chart")
          .forEach((one) => one.callback());
        const draw = () => observed.forEach((one) => one.callback());
        {script}""",
    )


def test_view_draws_level_curve_kpis_members_treemap_and_table():
    """AC1 in the view: the level with its curve, four KPIs, one tile and one row per member."""
    body = _body()

    result = _index_view(
        {PATH: body},
        """
        draw();
        const level = byClass(view, "kpi")[0];
        console.log(JSON.stringify({
          headings: all(view, "h2").map(text),
          back: all(view, "a").map((link) => [link.attributes.href, text(link)]),
          level: level.children.map(text),
          kpis: byClass(view, "kpi-label").map(text),
          line: all(charts()[0], "polyline").map((one) => one.attributes.points.split(" ").length),
          readout: text(byClass(charts()[0], "chart-readout")[0]),
          tiles: names(byClass(view, "treemap")[0]),
          rows: all(all(view, "tbody")[0], "tr").map((row) => row.children.map(text)),
          text: text(view), requests,
        }));
        """,
    )

    curve = body["level"]["curve"]
    assert result["headings"] == ["DAX · Heute", "Unternehmen im Index"]
    assert result["back"] == [["#/maerkte", "← Zurück zur Übersicht"]]
    assert result["level"] == [
        "DAX · Indexstand", body["level"]["display"], f"{body['level']['change']['display']} Heute",
    ]
    assert result["kpis"] == ["DAX · Indexstand", *(kpi["label"] for kpi in body["kpis"])]
    assert result["line"] == [len(curve["x"])]
    day = ".".join(reversed(curve["x"][-1].split("-")))
    assert result["readout"] == f"{day} · DAX {curve['text'][-1]}"
    assert result["tiles"] == [tile["tooltip"][0] for tile in body["tiles"]]
    assert [row[0] for row in result["rows"]] == [member["name"] for member in body["members"]]
    for expected in (body["stand"], body["caption"], body["level"]["help"]):
        assert expected in result["text"]
    assert not re.search("undefined|null|NaN|object Object", result["text"])
    assert result["requests"] == [PATH]


def test_curve_redraws_only_for_a_new_width():
    """A wrapping readout changes the height only and must not reset the chart."""
    result = _index_view(
        {PATH: _body()},
        """
        const chart = () => charts()[0].children.at(-1);
        drawCharts(); const first = chart();
        drawCharts(); const same = chart() === first;
        Object.defineProperty(charts()[0], "clientWidth", { value: 0, configurable: true });
        drawCharts(); const hidden = chart() === first;
        Object.defineProperty(charts()[0], "clientWidth", { value: 700 });
        drawCharts();
        console.log(JSON.stringify([same, hidden, first.attributes.width, chart().attributes.width]));
        """,
    )

    assert result == [True, True, "358", "700"]


@pytest.mark.parametrize("level", [None, "no closes"])
def test_view_without_level_or_curve_draws_no_chart(level):
    """Without a current value there is no level; without closes there is no curve."""
    body = _body()
    if level is None:
        body["level"] = None
    else:
        body["level"]["curve"] = {"name": "DAX", "x": [], "y": [], "text": []}

    result = _index_view(
        {PATH: body},
        'console.log(JSON.stringify([charts().length, byClass(view, "kpi-label").map(text)[0]]));',
    )

    assert result == [0, "Marktkapitalisierung" if level is None else "DAX · Indexstand"]


def test_zeitraum_choice_reloads_the_detail_and_is_shared_with_the_overview():
    """As in Streamlit, the chosen Zeitraum stays when going back to Märkte."""
    result = _index_view(
        {PATH: _body(), "/api/markets/index/DAX?period=woche": _body("woche")},
        """
        byClass(view, "segments")[0].children[1].listeners.click();
        await flush();
        marketsView();
        await flush();
        console.log(JSON.stringify([text(all(view, "h2")[0]), requests]));
        """,
    )

    assert result == [
        "DAX · Woche",
        [PATH, "/api/markets/index/DAX?period=woche", "/api/markets?period=woche"],
    ]


def test_unavailable_index_shows_the_reason_and_the_way_back():
    """The notice of the server and the back link remain."""
    result = _index_view(
        {PATH: {"available": False, "message": "Synthetischer Grund"}},
        'console.log(JSON.stringify([notes(view), all(view, "a").length, all(view, "table").length]));',
    )

    assert result == [["Synthetischer Grund"], 1, 0]


@pytest.mark.parametrize(
    ("sub", "requested"),
    [
        ("S%26P%20500", "/api/markets/index/S%26P%20500?period=heute"),
        ("S&P%20500", "/api/markets/index/S%26P%20500?period=heute"),
        # A broken escape is sent as text instead of stopping the view.
        ("DAX%", "/api/markets/index/DAX%25?period=heute"),
    ],
)
def test_route_opens_the_detail_of_the_named_index(sub, requested):
    """``#/maerkte/<index>`` asks for that index, however the address was typed."""
    result = _run(
        f"""
        const {{ showRoute }} = await load("js/shell.js");
        globalThis.ResizeObserver = class {{ observe() {{}} }};
        const requests = [];
        globalThis.fetch = (path) => {{ requests.push(path); return new Promise(() => {{}}); }};
        showRoute({json.dumps(f"#/maerkte/{sub}")}, document.createElement("nav"), document.createElement("main"));
        console.log(JSON.stringify(requests));
        """
    )

    assert result == [requested]


def test_level_figures_and_member_columns_explain_themselves():
    """#400: the marks of the index detail; the ``help`` of a figure is the detail line of its field."""
    body = _body()

    result = _index_view(
        {PATH: body, "/api/handbook/terms": _terms_answer()},
        OPEN_MARKS + "console.log(JSON.stringify(await openMarks(view)));",
    )

    assert [(label, title) for label, title, *_ in result] == [
        ("DAX · Indexstand", "Indexstand"),
        ("Marktkapitalisierung", "Marktkapitalisierung"),
        ("Unternehmen", "Unternehmen"),
        ("Kursentwicklung", "Kursentwicklung"),
        ("Marktkapitalisierung", "Marktkapitalisierung"),
        ("Anteil", "Anteil im Index"),
    ]
    for index, kpi in ((1, body["kpis"][0]), (2, body["kpis"][3])):
        assert kpi["help"] in result[index][2]
