"""Tests for ``GET /api/start``, the Start view and the sparkline of the web app (#228).

The API is checked against the bundled demo snapshot and against the Streamlit start page tiles,
which read the same loaders. The view runs against real answers, so a field the server does not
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
from test_web_depot import DAILY_AT, _cells, _client
from test_web_markets import (
    TUESDAY,
    _bundle,
    _snapshot_with,
    _streamlit_markets,
)
from test_web_treemap import _run, _view

from portfolio_dashboard import market_overview
from portfolio_dashboard.backend.markets import MarketBundle, _market_group
from portfolio_dashboard.market_overview import MarketQuote
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, format_percent
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.web.views.start import start_view
from portfolio_dashboard.web.views.watchlist import PERIODS

TILES = ("DAX", "S&P 500", "EUR/USD", "Gold", "Öl (Brent)", "Bitcoin")
PATH = "/api/start"


def _get(source: SnapshotSource) -> dict:
    """Ask the server for the Start view model."""
    response = _client(source, TUESDAY).get(PATH)
    assert response.status_code == 200, response.text
    return response.json()


@lru_cache
def _answer() -> str:
    """Return the server's answer for the demo snapshot as JSON text."""
    return json.dumps(_get(SnapshotSource.from_demo()))


def _body() -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer())


def _tiles(body: dict) -> dict[str, dict]:
    """Index the tiles by name."""
    return {tile["name"]: tile for tile in body["tiles"]}


def _quotes(bundle: MarketBundle) -> dict[str, MarketQuote]:
    """Index the stored quotes of the tiles by name."""
    return {
        entry.quote.item.name: entry.quote
        for group in ("Weltindizes", market_overview.ASSETS_GROUP)
        for entry in bundle.groups[group].entries
        if entry.quote.item.name in TILES
    }


def _with_quote(name: str, change):
    """Return a bundle change that replaces the stored quote of one tile."""

    def apply(bundle: MarketBundle) -> MarketBundle:
        groups = {
            group: _market_group(tuple(
                change(entry.quote) if entry.quote.item.name == name else entry.quote
                for entry in value.entries
            ))
            for group, value in bundle.groups.items()
        }
        return replace(bundle, groups=groups)

    return apply


def test_every_tile_of_the_demo_snapshot_has_a_change_cell_and_the_stored_points_per_period():
    """AC1: the six tiles of Streamlit, with change and curve of all four periods."""
    body, quotes = _body(), _quotes(_bundle())

    assert [tile["name"] for tile in body["tiles"]] == list(TILES)
    assert body["default_period"] == "jahr"
    assert [period["key"] for period in body["periods"]] == list(PERIODS)
    for tile in body["tiles"]:
        quote = quotes[tile["name"]]
        assert tile["price"]["display"] == market_overview.price_label(quote)
        assert list(tile["periods"]) == list(PERIODS)
        for key, shown in tile["periods"].items():
            label = PERIODS[key]
            assert shown["change"]["display"] == format_percent(quote.percent(label))
            stored = [float(close) for _, close in market_overview.period_curve(quote, label)]
            assert shown["curve"] == stored and len(stored) >= 2, (tile["name"], key)


def test_year_curve_is_the_one_of_the_snapshot():
    """The default curve is the stored annual curve of the market entry."""
    stored = {
        entry.quote.item.name: [float(close) for _, close in entry.year_curve]
        for group in _bundle().groups.values()
        for entry in group.entries
    }

    for tile in _body()["tiles"]:
        assert tile["periods"]["jahr"]["curve"] == stored[tile["name"]]


def test_only_indices_with_members_have_a_detail_and_the_calendar_is_that_of_maerkte():
    """Tap opens the index detail where one exists; dates and source line are those of Märkte."""
    body = _body()
    markets = _client(SnapshotSource.from_demo(), TUESDAY).get("/api/markets").json()

    assert {tile["name"]: tile["detail"] for tile in body["tiles"]} == {
        name: name in ("DAX", "S&P 500") for name in TILES
    }
    assert body["events"] == markets["events"]
    assert any(column["upcoming"] for column in body["events"]["columns"])
    assert body["stand"] == markets["stand"]


def test_streamlit_tiles_show_the_same_texts():
    """Price and one-year change are worded as in the tiles of the Streamlit start page."""
    loader = SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).markets_loader()
    app = AppTest.from_function(_streamlit_markets, default_timeout=30)
    app.session_state["_test.markets"] = {
        "load": loader.load_quotes,
        "sessions": loader.sessions(),
        "clock": lambda: TUESDAY,
    }
    app.run()
    assert not app.exception

    assert [(metric.label, metric.value, metric.delta) for metric in app.metric] == [
        (tile["name"], tile["price"]["display"], tile["periods"]["jahr"]["change"]["display"])
        for tile in _body()["tiles"]
    ]


def test_a_tile_without_data_shows_nv_with_a_reason_and_no_curve(tmp_path):
    """An unanswered symbol keeps its tile and says why."""
    empty = _with_quote("DAX", lambda quote: MarketQuote(quote.item, dict.fromkeys(PERIOD_LABELS)))

    dax = _tiles(_get(_snapshot_with(tmp_path, empty)))["DAX"]

    for cell in (dax["price"], *(shown["change"] for shown in dax["periods"].values())):
        assert (cell["display"], cell["tone"], cell["reason"]) == (NOT_AVAILABLE, "na", "kein aktueller Kurs")
    assert [shown["curve"] for shown in dax["periods"].values()] == [[]] * len(PERIODS)
    assert all(cell.get("reason") for cell in _cells(dax) if NOT_AVAILABLE in cell["display"])


def test_around_the_clock_market_without_a_reference_today_has_a_change_but_no_curve(tmp_path):
    """The market job stores no reference date for "Heute" of currencies and commodities."""
    no_today = _with_quote(
        "Gold",
        lambda quote: replace(quote, starts={k: v for k, v in quote.starts.items() if k != "Heute"}),
    )

    gold = _tiles(_get(_snapshot_with(tmp_path, no_today)))["Gold"]

    assert gold["periods"]["heute"]["curve"] == []
    assert gold["periods"]["heute"]["change"]["display"] != NOT_AVAILABLE
    assert gold["periods"]["jahr"]["curve"]


def test_live_file_reaches_the_tiles(tmp_path):
    """The curve ends at the live value the tile shows (#203)."""
    directory = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    live_at = DAILY_AT + timedelta(minutes=30)
    _write_live_snapshot(directory, live_at, _build_live_payloads(coordinator, live_at))
    live = SnapshotCoordinator(SnapshotSource.from_dir(directory)).markets_bundle()

    body = _get(SnapshotSource.from_dir(directory))

    dax = _tiles(body)["DAX"]
    assert dax["periods"]["heute"]["change"] != _tiles(_body())["DAX"]["periods"]["heute"]["change"]
    assert dax["periods"]["heute"]["curve"][-1] == float(_quotes(live)["DAX"].price)


@pytest.mark.parametrize(("today", "curve"), [(Decimal("-0.5"), [100, 99.5]), (None, [])])
def test_today_curve_of_a_new_trading_day_starts_at_the_last_close(tmp_path, today, curve):
    """The live change compares with the close of the daily run (100), not with the one before it (99)."""
    directory = _copy_demo_snapshot(tmp_path)
    live_at = DAILY_AT + timedelta(days=1)
    payloads = _build_live_payloads(SnapshotCoordinator(SnapshotSource.from_dir(directory)), live_at)
    (row,) = payloads["markets"]["Weltindizes"]["entries"]
    row.update(price=Decimal("99.5"), today=today, today_reason=None if today else "missing_reference_close")
    _write_live_snapshot(directory, live_at, payloads)

    shown = _tiles(_get(SnapshotSource.from_dir(directory)))["DAX"]["periods"]["heute"]

    assert shown["change"]["display"] == format_percent(today)
    assert shown["curve"] == curve


def test_unusable_snapshot_and_missing_market_data(tmp_path):
    """The answer names why there is nothing to show."""
    empty = tmp_path / "empty"
    empty.mkdir()
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'markets'"))
    notice = {"available": False, "message": market_overview.NOT_AVAILABLE_TEXT}

    assert _get(SnapshotSource.from_dir(empty)) == {
        "available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE,
    }
    assert _get(SnapshotSource.from_dir(directory)) == notice
    assert start_view(None, TUESDAY) == notice


def _sparkline(values: list[float]) -> dict | None:
    """Draw one sparkline and return the drawn element."""
    return _run(
        f"""
        const {{ sparkline }} = await load("kit/sparkline.js");
        console.log(JSON.stringify(sparkline({json.dumps(values)}, "Verlauf DAX, Jahr")));
        """
    )


def _points(drawing: dict) -> list[list[float]]:
    """Return the points of the polyline of a drawn sparkline."""
    (line,) = drawing["children"]
    return [[float(number) for number in pair.split(",")] for pair in line["attributes"]["points"].split(" ")]


def test_sparkline_draws_one_point_per_value_from_edge_to_edge():
    """AC1: values are evenly spaced, the highest near the top and the lowest near the bottom."""
    drawing = _sparkline([10, 30, 20])

    assert drawing["tag"] == "svg"
    assert drawing["attributes"]["viewBox"] == "0 0 100 32"
    assert drawing["attributes"]["preserveAspectRatio"] == "none"
    assert (drawing["attributes"]["role"], drawing["attributes"]["aria-label"]) == ("img", "Verlauf DAX, Jahr")
    assert drawing["children"][0]["attributes"]["vector-effect"] == "non-scaling-stroke"
    assert _points(drawing) == [[0, 30], [50, 2], [100, 16]]


def test_sparkline_of_equal_values_is_a_flat_line_in_the_middle():
    """No spread must not divide by zero."""
    assert _points(_sparkline([5, 5])) == [[0, 16], [100, 16]]


@pytest.mark.parametrize("values", [[], [7]])
def test_sparkline_needs_two_values(values):
    """One value is no course."""
    assert _sparkline(values) is None


def _start(body: dict, script: str) -> object:
    """Run ``script`` on the drawn Start view as ``view``."""
    return _view(
        {PATH: body},
        f"""
        const {{ startView }} = await load("js/start.js");
        const view = startView();
        await flush();
        const cards = () => byClass(view, "tile");
        const lines = (tile) => all(tile, "polyline").map((line) => line.attributes.points.split(" ").length);
        const period = (button) => text(byClass(button, "period")[0]);
        const pressed = (tile) => all(tile, "button")
          .filter((button) => button.attributes["aria-pressed"] === "true").map(period);
        const change = (tile) => text(byClass(tile, "tile-change")[0]);
        const click = (tile, label) => all(tile, "button").find((button) => period(button) === label).listeners.click();
        {script}""",
    )


def test_view_draws_every_tile_with_change_sparkline_and_the_upcoming_dates():
    """AC1 in the view: six tiles with their one-year change and curve, then the calendar."""
    body = _body()

    result = _start(
        body,
        """
        console.log(JSON.stringify({
          headings: all(view, "h2").map(text),
          names: cards().map((tile) => text(all(tile, "h3")[0])),
          changes: cards().map(change),
          lines: cards().map(lines),
          curve: byClass(view, "tile-curve tone-up").length + byClass(view, "tile-curve tone-down").length
            + byClass(view, "tile-curve tone-neutral").length,
          labels: cards().map((tile) => all(tile, "svg")[0].attributes["aria-label"]),
          pressed: cards().map(pressed),
          buttons: cards().map((tile) => all(tile, "button").map(text)),
          links: cards().map((tile) => all(tile, "a").map((link) => link.attributes.href)),
          events: byClass(view, "event-name").map(text),
          text: text(view), requests,
        }));
        """,
    )

    assert result["headings"] == ["Märkte im Überblick", body["events"]["title"]]
    assert result["names"] == list(TILES)
    assert result["changes"] == [
        f"{tile['periods']['jahr']['change']['display']}Jahr" for tile in body["tiles"]
    ]
    assert result["lines"] == [[len(tile["periods"]["jahr"]["curve"])] for tile in body["tiles"]]
    assert result["curve"] == len(TILES)
    assert result["labels"] == [f"Verlauf {name}, Jahr" for name in TILES]
    assert result["pressed"] == [["Jahr"]] * len(TILES)
    # Each Zeitraum button carries its own change, so all four stay visible.
    assert result["buttons"] == [
        [f"{label} {tile['periods'][key]['change']['display']}" for key, label in PERIODS.items()]
        for tile in body["tiles"]
    ]
    assert result["links"] == [["#/maerkte/DAX"], ["#/maerkte/S%26P%20500"], [], [], [], []]
    assert result["events"] == [
        event["name"] for column in body["events"]["columns"] for event in column["upcoming"]
    ]
    for expected in (body["stand"], body["note"], body["tiles"][0]["price"]["display"]):
        assert expected in result["text"]
    assert not re.search("undefined|null|NaN|object Object", result["text"])
    assert result["requests"] == [PATH]


def test_changing_the_period_of_one_tile_changes_only_that_tile():
    """AC2: change, curve and pressed button of the other tiles stay; no new request."""
    body = _body()

    result = _start(
        body,
        """
        const before = cards().map((tile) => JSON.stringify(tile));
        click(cards()[0], "Woche");
        console.log(JSON.stringify({
          changed: cards().map((tile, i) => JSON.stringify(tile) !== before[i]),
          change: change(cards()[0]), lines: lines(cards()[0]), pressed: pressed(cards()[0]), requests,
        }));
        """,
    )

    week = body["tiles"][0]["periods"]["woche"]
    assert result["changed"] == [True, False, False, False, False, False]
    assert result["change"] == f"{week['change']['display']}Woche"
    assert result["lines"] == [len(week["curve"])]
    assert result["pressed"] == ["Woche"]
    assert result["requests"] == [PATH]


def test_chosen_period_of_a_tile_survives_leaving_the_view():
    """As in Märkte, a choice lasts as long as the page."""
    result = _start(
        _body(),
        """
        click(cards()[1], "Monat");
        const again = startView();
        await flush();
        console.log(JSON.stringify(byClass(again, "tile").map(pressed)));
        """,
    )

    assert result == [["Jahr"], ["Monat"], ["Jahr"], ["Jahr"], ["Jahr"], ["Jahr"]]


def test_missing_change_is_plain_text_on_its_button_and_gives_its_reason_once_chosen():
    """A button must not hold the mark of "n. v."; the change line above carries it (#402)."""
    body = _body()
    body["tiles"][0]["periods"]["heute"]["change"] = {
        "display": "n. v.", "value": None, "tone": "na", "reason": "Kurs fehlt",
    }

    result = _start(
        body,
        """
        const [tile] = cards();
        const periods = () => all(byClass(tile, "tile-periods")[0], "button");
        const nested = periods().flatMap((button) => button.children.flatMap((one) => all(one, "button"))).length;
        click(tile, "Heute");
        const [mark] = byClass(byClass(tile, "tile-change")[0], "term");
        globalThis.innerHeight = 844;
        mark.listeners.click({ preventDefault() {}, detail: 1 });
        const field = document.body.children.find((one) => one.attributes.id === "term-field");
        console.log(JSON.stringify({
          nested, button: text(periods()[0]), change: change(tile), reason: text(field),
        }));
        """,
    )

    assert result == {
        "nested": 0, "button": "Heute n. v.", "change": "n. v.Heute", "reason": "Warum „n. v.“?Kurs fehlt",
    }


def test_period_without_a_curve_says_so():
    """A change without stored points draws no line."""
    body = _body()
    body["tiles"][0]["periods"]["jahr"]["curve"] = []

    result = _start(body, "console.log(JSON.stringify([lines(cards()[0]), notes(cards()[0])]));")

    assert result == [[], ["Jahr", "Keine Kurve für diesen Zeitraum."]]


def test_unavailable_start_shows_the_reason():
    """The notice of the server, nothing else."""
    result = _start(
        {"available": False, "message": "Synthetischer Grund"},
        "console.log(JSON.stringify([notes(view), cards().length]));",
    )

    assert result == [["Synthetischer Grund"], 0]


def test_route_opens_the_start_view():
    """``#/start`` and unknown addresses ask for the Start view model."""
    result = _run(
        """
        const { showRoute } = await load("js/shell.js");
        const requests = [];
        globalThis.fetch = (path) => { requests.push(path); return new Promise(() => {}); };
        for (const hash of ["#/start", ""]) {
          showRoute(hash, document.createElement("nav"), document.createElement("main"));
        }
        console.log(JSON.stringify(requests));
        """
    )

    assert result == [PATH, PATH]
