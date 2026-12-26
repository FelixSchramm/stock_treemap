"""Tests for ``GET /api/markets`` and the Märkte view of the web app (#226).

The API is checked against the bundled demo snapshot with a fake clock and against the
Streamlit Märkte view, which reads the same loaders. The view runs against real answers,
so a field the server does not deliver fails here.
"""

import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from streamlit.testing.v1 import AppTest
from test_backend_markets import index_provider as index_provider
from test_backend_markets import plain_markets as plain_markets
from test_backend_markets import sentiment_snapshot as sentiment_snapshot
from test_snapshot_source import (
    SNAPSHOT_SCHEMA,
    _build_live_payloads,
    _copy_demo_snapshot,
    _rewrite_core,
    _write_live_snapshot,
)
from test_web_depot import DAILY_AT, _by_label, _cells, _client
from test_web_treemap import _run, _view

from portfolio_dashboard import economic_calendar, market_overview, start_view
from portfolio_dashboard.backend import store
from portfolio_dashboard.backend.markets import MarketBundle, _market_group
from portfolio_dashboard.demo import DEMO_TIMESTAMP
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.market_overview import MarketQuote
from portfolio_dashboard.market_sentiment import (
    CATALOG,
    REASON_TEXTS,
    RetrievalKind,
    SentimentReading,
)
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.treemap import NOT_AVAILABLE, format_percent
from portfolio_dashboard.watchlist_quotes import PERIODS as PERIOD_LABELS
from portfolio_dashboard.web.views.markets import PERIODS, _reason, markets_view
from portfolio_dashboard.web.views.start import start_view as web_start_view

BERLIN = ZoneInfo("Europe/Berlin")
# The demo snapshot stores the sessions from Friday 2026-10-23 for seven days.
TUESDAY = datetime(2026, 10, 27, 10, 0, tzinfo=BERLIN)
SATURDAY = datetime(2026, 10, 24, 10, 0, tzinfo=BERLIN)
# Shortly after the second run of ``sentiment_snapshot``.
AFTER_OUTAGE = datetime(2026, 12, 27, 22, 30, tzinfo=UTC)
VENUES = ("Tokio", "Hongkong", "Frankfurt", "London", "New York")
PATH = "/api/markets?period=heute"
# Taps every mark below ``root`` and reads the field it opens: [label, title, text, links]; an "n. v." is
# skipped. Needs ``all``, ``byClass`` and ``text``.
OPEN_MARKS = """
globalThis.innerHeight = 844;
const openMarks = async (root, field = () => document.body.children.find((one) => one.attributes.id === "term-field")) => {
  const seen = [];
  for (const mark of byClass(root, "term")) {
    mark.listeners.click({ preventDefault() {}, detail: 1 });
    await new Promise((resolve) => setTimeout(resolve, 10));
    const [title, ...rest] = field().children;
    if (!text(title).startsWith("Warum")) {
      seen.push([text(mark), text(title), rest.map(text).join(" "), all(field(), "a").map((a) => a.attributes.href)]);
    }
    mark.listeners.click({ preventDefault() {}, detail: 1 });
  }
  return seen;
};
"""


def _terms_answer() -> dict:
    """Return the server's explanations of all terms."""
    return _client(SnapshotSource.from_demo()).get("/api/handbook/terms").json()


def _bundle() -> MarketBundle:
    """Return the decoded market state of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).markets_bundle()


def _get(source: SnapshotSource, period: str = "heute", now: datetime = TUESDAY) -> dict:
    """Ask the server for the Märkte view model."""
    response = _client(source, now).get("/api/markets", params={"period": period})
    assert response.status_code == 200, response.text
    return response.json()


@lru_cache
def _answer(period: str = "heute") -> str:
    """Return the server's answer for the demo snapshot as JSON text."""
    return json.dumps(_get(SnapshotSource.from_demo(), period))


def _body(period: str = "heute") -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer(period))


def _symbols(body: dict) -> dict[str, dict]:
    """Index all symbols of one answer by group and name."""
    groups = [*body["groups"], {"name": market_overview.ASSETS_GROUP, **body["assets"]}]
    return {
        f"{group['name']}/{symbol['name']}": symbol
        for group in groups
        for symbol in group["symbols"]
    }


def _snapshot_with(
    tmp_path: Path, change: Callable[[MarketBundle], MarketBundle]
) -> SnapshotSource:
    """Copy the demo snapshot and replace its stored market result."""
    directory = _copy_demo_snapshot(tmp_path)
    bundle = change(_bundle())
    result = store.Result("markets", "", "bundle", bundle.fetched_at.date(), bundle)
    _rewrite_core(directory, lambda conn: store.upsert_result(conn, result))
    return SnapshotSource.from_dir(directory)


@pytest.mark.parametrize("key", PERIODS)
def test_every_group_has_its_symbols_with_period_cells(key):
    """AC1: all groups and assets in order, each symbol with all four periods."""
    label, bundle, body = PERIODS[key], _bundle(), _body(key)
    groups = [*body["groups"], {"name": market_overview.ASSETS_GROUP, **body["assets"]}]
    expected = {**market_overview.GROUPS, market_overview.ASSETS_GROUP: market_overview.ASSETS}

    assert [group["name"] for group in groups] == list(expected)
    for group in groups:
        entries = bundle.groups[group["name"]].entries
        assert [symbol["name"] for symbol in group["symbols"]] == [
            item.name for item in expected[group["name"]]
        ]
        for symbol, entry in zip(group["symbols"], entries, strict=True):
            fields = _by_label(symbol["fields"])
            assert list(fields) == ["Name", "Kurs", *PERIOD_LABELS]
            for period in PERIOD_LABELS:
                assert fields[period]["display"] == format_percent(entry.quote.percent(period))
            assert fields["Kurs"]["display"] == market_overview.price_label(entry.quote)
            assert symbol["period"] == {
                name: value for name, value in fields[label].items() if name not in ("label", "term")
            }


def test_a_symbol_without_data_shows_nv_with_a_reason(tmp_path):
    """AC1: price and all periods of an unanswered symbol say "n. v." and why."""

    def drop_dax(bundle: MarketBundle) -> MarketBundle:
        quotes = [entry.quote for entry in bundle.groups["Weltindizes"].entries]
        quotes[0] = MarketQuote(quotes[0].item, dict.fromkeys(PERIOD_LABELS))
        groups = {**bundle.groups, "Weltindizes": _market_group(tuple(quotes))}
        return replace(bundle, groups=groups)

    body = _get(_snapshot_with(tmp_path, drop_dax))

    dax = _symbols(body)["Weltindizes/DAX"]
    for field in dax["fields"][1:]:
        assert (field["display"], field["tone"], field["reason"]) == (
            NOT_AVAILABLE, "na", "kein aktueller Kurs",
        ), field["label"]
    assert dax["period"]["reason"] == "kein aktueller Kurs"
    world = body["groups"][0]
    assert world["kpis"][0]["note"].endswith("· 1 ohne Kurs")
    assert all(cell.get("reason") for cell in _cells(body) if NOT_AVAILABLE in cell["display"])


def test_breadth_without_any_quote_says_so(tmp_path):
    """A group without a single return names no strongest or weakest value."""

    def drop_world(bundle: MarketBundle) -> MarketBundle:
        quotes = tuple(
            MarketQuote(entry.quote.item, dict.fromkeys(PERIOD_LABELS))
            for entry in bundle.groups["Weltindizes"].entries
        )
        return replace(bundle, groups={**bundle.groups, "Weltindizes": _market_group(quotes)})

    kpis = _get(_snapshot_with(tmp_path, drop_world))["groups"][0]["kpis"]

    assert kpis[0]["display"] == "0 von 15"
    for kpi in kpis[1:]:
        assert (kpi["display"], kpi["reason"], kpi["note"]) == (
            NOT_AVAILABLE,
            "Keine Kursentwicklung verfügbar",
            "Keine Kursentwicklung verfügbar",
        )


@pytest.mark.parametrize(
    ("name", "price", "expected"),
    [
        ("DAX", Decimal("24123.456"), "24.123,46 Pkt."),
        ("Technologie", Decimal("230.5"), "230,50 USD"),
        ("Banken", Decimal("31.2"), "31,20 EUR"),
        ("EUR/USD", Decimal("1.08765"), "1,0876"),
        ("Gold", Decimal("2650.1"), "2.650,10 USD"),
        ("Bitcoin", Decimal("95123.6"), "95.124 EUR"),
        ("DAX", None, NOT_AVAILABLE),
    ],
)
def test_price_label_writes_each_market_in_its_own_unit(name, price, expected):
    """Index points, ETF and commodity prices in their currency, the rate without one."""
    symbols = (
        item
        for group in (*market_overview.GROUPS.values(), market_overview.ASSETS)
        for item in group
    )
    item = next(item for item in symbols if item.name == name)

    assert market_overview.price_label(MarketQuote(item, {}, price)) == expected


@pytest.mark.parametrize(
    "code",
    [
        "quote_unavailable", "period_unavailable", "missing_quote", "unit_mismatch",
        "missing_quote_time", "stale_quote", "calendar_incomplete", "history_unavailable",
        "unknown_adjustment_basis", "insufficient_history", "invalid_history", "zero_reference",
        "unexpected_gap", "missing_current_close", "missing_reference_close",
    ],
)
def test_every_reason_code_of_a_market_quote_has_a_german_label(code):
    """No code of ``price_periods`` or the market job falls back to the neutral text."""
    assert _reason(code) != "Grund nicht verfügbar"
    assert _reason(code) != code


@pytest.mark.parametrize(
    ("now", "open_venues", "status_elsewhere"),
    [
        (TUESDAY, {"Frankfurt", "London"}, "geschlossen"),
        (SATURDAY, set(), "geschlossen"),
        # Beyond the stored sessions nothing is guessed.
        (datetime(2026, 12, 23, 10, 0, tzinfo=BERLIN), set(), "unbekannt"),
    ],
)
def test_clock_follows_the_stored_sessions(now, open_venues, status_elsewhere):
    """AC2: a venue is open on Tuesday 10:00 Berlin and closed on Saturday."""
    clock = _get(SnapshotSource.from_demo(), now=now)["clock"]

    assert [venue["label"] for venue in clock] == list(VENUES)
    assert {venue["label"]: venue["status"] for venue in clock} == {
        label: "offen" if label in open_venues else status_elsewhere for label in VENUES
    }
    assert clock[2]["time"] == "10:00"


def _events_of_two_weeks() -> tuple[EconomicEvent, ...]:
    """Synthetic releases from two days before ``TUESDAY`` to fourteen days after."""
    def at(month: int, day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(2026, month, day, hour, minute, tzinfo=BERLIN)

    return (
        EconomicEvent("us_jobs", at(10, 25, 14, 30), last=Decimal(165), actual=Decimal(150)),
        EconomicEvent("de_zew", at(10, 27, 11), last=Decimal("28.1"), period="Nov"),
        EconomicEvent("ecb_rate", at(10, 29, 14, 15), tentative=True),
        EconomicEvent("us_cpi", at(11, 10, 9), last=Decimal("0.3")),
    )


def test_events_are_listed_with_german_dates(tmp_path):
    """AC3: one column per region with date, distance, values and the released ones apart."""
    source = _snapshot_with(
        tmp_path,
        lambda bundle: replace(bundle, events=_events_of_two_weeks(), yahoo_events_available=True),
    )

    events = _get(source)["events"]

    usa, europe = events["columns"]
    assert (usa["name"], europe["name"]) == ("USA", "Europa")
    assert usa["upcoming"] == [{
        "when": "Di 10.11., 09:00 · in 14 Tagen",
        "name": "US-Inflation (CPI)",
        "meta": "Inflation · Vorwert 0,30 % ggü. Vormonat",
        "rate": False,
    }]
    assert europe["upcoming"] == [
        {
            "when": "Di 27.10., 11:00 · heute",
            "name": "ZEW-Konjunkturerwartungen",
            "meta": "Konjunktur · Zeitraum Nov · Vorwert 28,10 Punkte",
            "rate": False,
        },
        {
            "when": "Do 29.10., 14:15 · in 2 Tagen",
            "name": "EZB-Zinsentscheid",
            "meta": "Zinsen · Termin vorläufig",
            "rate": True,
        },
    ]
    assert usa["released"] == [{
        "when": "So 25.10., 14:30 · vor 2 Tagen",
        "name": "US-Arbeitsmarktbericht",
        "meta": (
            "Arbeitsmarkt · Ergebnis 150 Tsd. neue Stellen · Vorwert 165 Tsd. neue Stellen"
        ),
        "rate": False,
    }]
    assert europe["released"] == []
    assert events["notes"] == [economic_calendar.SOURCE_NOTE]
    assert events["empty_note"] == "Keine Termine in den nächsten vier Wochen."


def test_missing_yahoo_events_are_named():
    """The demo snapshot has no Yahoo events and says so below the calendar."""
    assert _body()["events"]["notes"] == [
        economic_calendar.SOURCE_NOTE, economic_calendar.YAHOO_MISSING_NOTE,
    ]


def _streamlit_markets():
    """Render the Streamlit Märkte view with the options from session state."""
    import streamlit as st

    from portfolio_dashboard import start_view as view

    view.render_markets(**st.session_state["_test.markets"])


@pytest.mark.parametrize("key", ("heute", "jahr"))
def test_streamlit_shows_the_same_texts(key):
    """Clock, calendar, breadth and prices are worded as in the Streamlit Märkte view."""
    loader = SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).markets_loader()
    app = AppTest.from_function(_streamlit_markets, default_timeout=30)
    app.session_state["_test.markets"] = {
        "load": loader.load_quotes,
        "events_loader": loader.load_events,
        "breadth_loader": loader.load_breadth,
        "sessions": loader.sessions(),
        "clock": lambda: TUESDAY,
    }
    app.run()
    app.segmented_control(key=start_view.PERIOD_KEY).set_value(PERIODS[key]).run()
    body = _body(key)
    symbols = _symbols(body)

    for group in body["groups"]:
        app.segmented_control(key=start_view.GROUP_KEY).set_value(group["name"]).run()
        assert not app.exception
        assert [(metric.label, metric.value) for metric in app.metric][:3] == [
            (kpi["label"], kpi["display"]) for kpi in group["kpis"]
        ]
        assert group["kpis"][0]["note"] in [caption.value for caption in app.caption]

    prices = {symbol["name"]: symbol["fields"][1]["display"] for symbol in symbols.values()}
    tiles = [(metric.label, metric.value) for metric in app.metric][3:]
    assert tiles == [(label, prices[label]) for label, _ in tiles] and len(tiles) == 6

    markdown = "".join(element.value for element in app.markdown)
    for venue in body["clock"]:
        assert f"{venue['time']} · {venue['status']}" in markdown
    releases = [event for column in body["events"]["columns"] for event in column["upcoming"]]
    assert releases
    for event in releases:
        assert all(event[part] in markdown for part in ("when", "name", "meta"))
    captions = " ".join(caption.value for caption in app.caption)
    assert body["stand"].rpartition(" · ")[2] in captions
    assert all(note in captions for note in body["events"]["notes"])


def test_index_detail_flag_and_caption_follow_the_snapshot():
    """Only indices with stored members link to a detail view."""
    body, indices = _body(), _bundle().indices
    world, usa, europe = body["groups"]

    assert {symbol["name"] for symbol in world["symbols"] if symbol["detail"]} == set(indices)
    assert not any(symbol["detail"] for symbol in (*usa["symbols"], *europe["symbols"]))
    assert world["caption"].startswith(market_overview.INDEX_NOTE + " Antippen von DAX, ")
    assert usa["caption"] == europe["caption"] == market_overview.SECTOR_NOTE
    # A tile names its region only where a group mixes them.
    assert world["symbols"][0]["tag"] == "Europa"
    assert usa["symbols"][0]["tag"] is None


def test_today_includes_a_newer_live_file(tmp_path):
    """The live overlay reaches "Heute" (#203), and the week change follows the live price (#315)."""
    directory = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    live_at = DAILY_AT + timedelta(minutes=30)
    _write_live_snapshot(directory, live_at, _build_live_payloads(coordinator, live_at))
    source = SnapshotSource.from_dir(directory)

    today, week = (_symbols(_get(source, key))["Weltindizes/DAX"] for key in ("heute", "woche"))

    assert today["period"] != _symbols(_body())["Weltindizes/DAX"]["period"]
    assert week["period"]["display"] == "+12,24 %"  # live 110 against the stored week close 98


@pytest.mark.parametrize("period", ["seit-kauf", "Heute", ""])
def test_unknown_period_is_rejected(period):
    """Only the four course periods are offered."""
    response = _client(SnapshotSource.from_demo()).get("/api/markets", params={"period": period})

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Unbekannter Zeitraum. Erlaubt sind: heute, woche, monat, jahr."
    )


def test_unusable_snapshot_answers_with_its_reason(tmp_path):
    """Without a snapshot the view gets ``available: false`` and the German message."""
    body = _client(SnapshotSource.from_dir(tmp_path)).get("/api/markets").json()

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def test_snapshot_without_market_data_says_so(tmp_path):
    """A snapshot without the market result shows the Streamlit notice, not empty groups."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(
        directory, lambda conn: conn.execute("DELETE FROM results WHERE scope = 'markets'")
    )

    body = _get(SnapshotSource.from_dir(directory))

    assert body == {"available": False, "message": start_view.NOT_AVAILABLE_TEXT}
    assert markets_view(None, "heute", TUESDAY) == body


def _markets_view(answers: dict[str, dict], script: str) -> object:
    """Run ``script`` on the drawn Märkte view as ``view``."""
    return _view(
        answers,
        f"""
        const {{ marketsView }} = await load("js/markets.js");
        const view = marketsView();
        const loading = text(view);
        await flush();
        const groupButtons = () => byClass(view, "segments")[1].children;
        const hrefs = (node) => all(node, "a").map((link) => link.attributes.href);
        const map = () => byClass(view, "treemap")[0];
        {script}""",
    )


def test_view_draws_clock_calendar_breadth_treemap_and_tables():
    """The view shows every part of the answer; indices with members are links."""
    body = _body()

    result = _markets_view(
        {PATH: body},
        """
        console.log(JSON.stringify({
          loading,
          headings: all(view, "h2").map(text),
          clock: byClass(view, "clock")[0].children.map((box) => [box.attributes["data-status"], text(box)]),
          events: [...byClass(view, "event"), ...byClass(view, "event rate")].map(text),
          pressed: groupButtons().map((button) => button.attributes["aria-pressed"]),
          kpis: byClass(byClass(view, "kpis")[0], "kpi-label").map(text),
          tiles: names(map()),
          tileLinks: hrefs(map()),
          tableLinks: hrefs(all(view, "table")[0]),
          rows: all(view, "tbody").map((part) => all(part, "tr").length),
          text: text(view),
        }));
        """,
    )

    world = body["groups"][0]
    assert result["loading"] == "Märkte wird geladen …"
    assert result["headings"] == [
        "Börsenuhr", body["events"]["title"], world["title"], body["assets"]["title"],
        body["market_sentiment"]["title"],
    ]
    assert result["clock"] == [
        [venue["status"], f"{venue['label']}{venue['time']} · {venue['status']}"]
        for venue in body["clock"]
    ]
    assert result["events"] == [
        event["when"] + event["name"] + event["meta"]
        for column in body["events"]["columns"]
        for event in column["upcoming"]
    ]
    assert result["pressed"] == ["true", "false", "false"]
    assert result["kpis"] == [kpi["label"] for kpi in world["kpis"]]
    assert result["tiles"] == [symbol["tooltip"][0] for symbol in world["symbols"]]
    links = [symbol["name"] for symbol in world["symbols"] if symbol["detail"]]
    assert result["tileLinks"] == result["tableLinks"] and len(result["tileLinks"]) == len(links)
    assert result["tileLinks"][0] == "#/maerkte/DAX"
    assert "#/maerkte/S%26P%20500" in result["tileLinks"]
    assert "#/maerkte/FTSE%20100" not in result["tileLinks"]
    assert result["rows"] == [len(world["symbols"]), len(body["assets"]["symbols"])]
    # Europe has no release in the demo calendar, so its column says so.
    for expected in (world["caption"], body["stand"], body["events"]["empty_note"]):
        assert expected in result["text"]
    assert not re.search("undefined|null|NaN|object Object", result["text"])


def test_group_and_period_choice_redraw_and_survive_a_tab_change():
    """"Ansicht" swaps breadth, treemap and table; the next visit keeps group and Zeitraum."""
    result = _markets_view(
        {PATH: _body(), "/api/markets?period=woche": _body("woche")},
        """
        const seen = () => ({
          title: text(all(view, "h2")[2]), tiles: tiles(map()).length, links: hrefs(map()).length,
          rows: all(all(view, "tbody")[0], "tr").length,
          pressed: groupButtons().map((button) => button.attributes["aria-pressed"]),
        });
        const switcher = byClass(view, "segments")[1];
        groupButtons()[2].listeners.click();
        const europe = seen();
        const sameSwitcher = switcher === byClass(view, "segments")[1];
        byClass(view, "segments")[0].children[1].listeners.click();
        await flush();
        const week = seen();
        const next = marketsView();
        await flush();
        console.log(JSON.stringify({
          europe, week, sameSwitcher, next: text(all(next, "h2")[2]), requests,
        }));
        """,
    )

    sectors = {
        "title": "Branchen Europa · Heute", "tiles": 19, "links": 0, "rows": 19,
        "pressed": ["false", "false", "true"],
    }
    assert result["europe"] == sectors
    assert result["week"] == {**sectors, "title": "Branchen Europa · Woche"}
    # The buttons stay, so a keyboard user keeps the focus on the chosen group.
    assert result["sameSwitcher"]
    assert result["next"] == "Branchen Europa · Woche"
    assert result["requests"] == [PATH, *["/api/markets?period=woche"] * 2]


def test_view_shows_missing_values_released_events_and_no_empty_clock():
    """Released releases are collapsed, "n. v." opens its reason, without sessions no clock."""
    bundle = replace(_bundle(), sessions=(), events=_events_of_two_weeks())
    quotes = list(entry.quote for entry in bundle.groups["Weltindizes"].entries)
    quotes[0] = MarketQuote(quotes[0].item, dict.fromkeys(PERIOD_LABELS))
    groups = {**bundle.groups, "Weltindizes": _market_group(tuple(quotes))}
    body = markets_view(replace(bundle, groups=groups), "heute", TUESDAY)

    result = _markets_view(
        {PATH: body},
        """
        console.log(JSON.stringify({
          headings: all(view, "h2").map(text),
          released: all(view, "details").filter((one) => one.attributes.class === "data-status")
            .map((one) => [text(all(one, "summary")[0]), all(one, "li").length]),
          dax: all(all(view, "tbody")[0], "tr")[0].children.slice(1, 3)
            .map((cell) => [text(cell), all(cell, "button").map((mark) => mark.attributes.class)]),
          text: text(view),
        }));
        """,
    )

    assert "Börsenuhr" not in result["headings"]
    assert result["released"] == [["Zuletzt veröffentlicht", 1]]
    assert result["dax"] == [[NOT_AVAILABLE, ["term"]]] * 2
    assert "Keine Termine in den nächsten vier Wochen." not in result["text"]


def test_unavailable_markets_show_only_the_reason():
    """The view replaces everything by the message of the server."""
    result = _markets_view(
        {PATH: {"available": False, "message": "Synthetischer Grund"}},
        "console.log(JSON.stringify([notes(view), all(view, \"table\").length]));",
    )

    assert result == [["Synthetischer Grund"], 0]


def test_routes_open_the_view_and_the_index_detail():
    """``#/maerkte`` shows the view; an index link reads back as that index."""
    result = _run(
        """
        const { showRoute } = await load("js/shell.js");
        const { parseRoute } = await load("js/router.js");
        globalThis.fetch = () => new Promise(() => {});
        const shown = (hash) => {
          const view = document.createElement("main");
          showRoute(hash, document.createElement("nav"), view);
          return JSON.stringify(view);
        };
        const { tab, sub } = parseRoute("#/maerkte/S%26P%20500");
        console.log(JSON.stringify([
          shown("#/maerkte"), shown("#/maerkte/DAX"), [tab.id, decodeURIComponent(sub)],
        ]));
        """
    )
    overview, index, route = result

    assert "Märkte wird geladen …" in overview
    assert "DAX wird geladen …" in index and "Zurück zur Übersicht" in index
    assert "folgt in einem späteren Schritt" not in overview + index
    assert route == ["maerkte", "S&P 500"]


def _previous_schema(tmp_path: Path) -> SnapshotSource:
    """Copy the demo snapshot and write its market result without indicators, in the previous schema."""
    return _downgrade(_copy_demo_snapshot(tmp_path))


def _downgrade(directory: Path) -> SnapshotSource:
    """Drop the indicators from the snapshot in ``directory`` and use the previous schema."""

    def drop_sentiment(conn):
        where = "WHERE scope = 'markets' AND name = 'bundle'"
        payload = json.loads(conn.execute(f"SELECT payload FROM results {where}").fetchone()[0])
        del payload["sentiment"]
        conn.execute(f"UPDATE results SET payload = ? {where}", (json.dumps(payload),))

    _rewrite_core(directory, drop_sentiment, schema=SNAPSHOT_SCHEMA - 1)
    return SnapshotSource.from_dir(directory)


def _cards(*readings: SentimentReading, now: datetime = SATURDAY) -> list[dict]:
    """Return the sentiment cards of the demo bundle with other readings."""
    bundle = replace(_bundle(), sentiment=readings)
    return markets_view(bundle, "heute", now)["market_sentiment"]["indicators"]


def _reading(indicator_id="vix", retrieval=RetrievalKind.OFFICIAL_CSV, value="17.35",
             age=0, **fields) -> SentimentReading:
    """Build one synthetic reading observed ``age`` days before ``SATURDAY``."""
    if value is None:
        return SentimentReading(indicator_id, retrieval, **fields)
    return SentimentReading(
        indicator_id, retrieval, Decimal(value), SATURDAY.date() - timedelta(days=age),
        DEMO_TIMESTAMP, **fields,
    )


def test_demo_snapshot_shows_all_indicators_with_source_and_dates():
    """#346 AC1: every indicator carries its text, unit, source, attribution and both dates."""
    section = _get(SnapshotSource.from_demo(), now=SATURDAY)["market_sentiment"]
    cards = section["indicators"]

    assert section["title"] == "Marktstimmung"
    assert section["disclaimer"] == "Stimmungsindikatoren sind keine Handelssignale."
    assert [(card["id"], card["label"]) for card in cards] == [
        (definition.id, definition.name) for definition in CATALOG.values()
    ]
    assert [(card["display"], card["unit"], card["tone"]) for card in cards] == [
        ("61,00", "0–100", "neutral"), ("17,35", "Punkte", "neutral"),
        ("16,80", "Punkte", "neutral"), ("3,05", "%", "neutral"),
        ("0,042", "0–1", "neutral"), ("0,068", "0–1", "neutral"),
    ]
    assert [(card["status"], card["retrieval_kind"], card["badges"]) for card in cards] == [
        ("manual_fallback", "manual", ["Manuell"]), ("fresh", "official_csv", ["Aktuell"]),
        ("manual_fallback", "manual", ["Manuell"]), ("fresh", "official_csv", ["Aktuell"]),
        ("fresh", "official_csv", ["Aktuell"]), ("fresh", "official_csv", ["Aktuell"]),
    ]
    assert [card["as_of"] for card in cards] == ["23.10.2026", "22.10.2026"] * 2 + ["22.10.2026"] * 2
    assert {card["fetched_at"] for card in cards} == {"23.10.2026, 12:00 UTC"}
    assert [card["rating"] for card in cards] == ["Greed", None, None, None, None, None]
    assert all(card["warning"] is None and "reason" not in card for card in cards)
    # A manual entry names its own address; a feed reading takes the one of the catalog.
    assert [(card["source_name"], card["source_url"]) for card in cards] == [
        ("example.invalid", "https://example.invalid/demo"),
        ("fred.stlouisfed.org", CATALOG["vix"].source_url),
        ("example.invalid", "https://example.invalid/demo"),
        ("fred.stlouisfed.org", CATALOG["high_yield_spread"].source_url),
        ("data.ecb.europa.eu", CATALOG["ciss_euro"].source_url),
        ("data.ecb.europa.eu", CATALOG["ciss_us"].source_url),
    ]
    # #412 AC6: the ECB is named; the card writes "Quelle:" before the citation itself.
    assert [card["attribution"] for card in cards[4:]] == [
        f"EZB-Statistik (ECB statistics), New CISS [CISS.D.{area}.Z0Z.4F.EC.SS_CIN.IDX]"
        for area in ("U2", "US")
    ]
    assert cards[1]["attribution"] == CATALOG["vix"].citation
    assert cards[3]["attribution"] == CATALOG["high_yield_spread"].citation


def test_a_typed_in_value_is_not_attributed_to_fred():
    """A manual entry keeps the citation of the series without the FRED retrieval."""
    card, = _cards(_reading(retrieval=RetrievalKind.MANUAL))

    assert card["attribution"] == "Cboe, CBOE Volatility Index: VIX [VIXCLS]"


@pytest.mark.parametrize(("retrieval", "reason"), [
    (RetrievalKind.UNAPPROVED_DISABLED, "feed_unapproved_no_manual"),
    (RetrievalKind.OFFICIAL_CSV, "fred_unavailable"),
    (RetrievalKind.OFFICIAL_CSV, "ecb_unavailable"),
    (RetrievalKind.OFFICIAL_CSV, "ecb_unreadable"),
    (RetrievalKind.MANUAL, "manual_invalid_value"),
])
def test_a_missing_value_says_why_and_is_never_zero(retrieval, reason):
    """#346 AC2: "n. v." with the German reason, no number and no data date."""
    card, = _cards(_reading(retrieval=retrieval, value=None, fetched_at=DEMO_TIMESTAMP,
                            reason=reason))

    assert (card["display"], card["value"], card["tone"]) == (NOT_AVAILABLE, None, "na")
    assert card["reason"] == REASON_TEXTS[reason]
    assert (card["status"], card["badges"]) == ("unavailable", [NOT_AVAILABLE])
    assert card["as_of"] is None and card["warning"] is None
    assert card["source_url"] == CATALOG["vix"].source_url


@pytest.mark.parametrize(("retrieval", "badges"), [
    (RetrievalKind.OFFICIAL_CSV, ["Veraltet"]),
    (RetrievalKind.MANUAL, ["Veraltet", "Manuell"]),
])
def test_a_value_older_than_four_days_is_stale(retrieval, badges):
    """#346 AC5: a stale manual entry keeps both badges and its observation date."""
    card, = _cards(_reading(retrieval=retrieval, age=5))

    assert (card["status"], card["badges"]) == ("stale", badges)
    assert (card["as_of"], card["fetched_at"]) == ("19.10.2026", "23.10.2026, 12:00 UTC")


@pytest.mark.parametrize(("age", "badges"), [(14, ["Aktuell"]), (15, ["Veraltet"])])
def test_the_stress_index_shows_three_decimals_and_stays_current_for_two_weeks(age, badges):
    """#412 AC1, AC2: "0,015" with the exact number behind it, and 14 days before it is stale."""
    euro, vix = _cards(_reading("ciss_euro", value="0.0147", age=age), _reading(age=5))

    assert (euro["label"], euro["display"], euro["value"]) == ("Stressindex Euroraum (EZB)", "0,015", 0.0147)
    assert euro["badges"] == badges and vix["badges"] == ["Veraltet"]


def test_a_snapshot_with_the_four_older_readings_still_answers(tmp_path):
    """#412 AC6: a market state written before the stress index shows the four cards it holds."""
    directory = _copy_demo_snapshot(tmp_path)

    def drop_stress_index(conn):
        where = "WHERE scope = 'markets' AND name = 'bundle'"
        payload = json.loads(conn.execute(f"SELECT payload FROM results {where}").fetchone()[0])
        payload["sentiment"] = payload["sentiment"][:4]
        conn.execute(f"UPDATE results SET payload = ? {where}", (json.dumps(payload),))

    _rewrite_core(directory, drop_stress_index, schema=SNAPSHOT_SCHEMA - 1)
    body = _get(SnapshotSource.from_dir(directory), now=SATURDAY)

    assert [card["id"] for card in body["market_sentiment"]["indicators"]] == list(CATALOG)[:4]


def test_a_retained_value_names_the_outage():
    """A value with a reason stays a value and carries the reason as a warning."""
    card, = _cards(_reading(reason="fred_unavailable"))

    assert (card["display"], card["warning"]) == ("17,35", REASON_TEXTS["fred_unavailable"])
    assert "reason" not in card


@pytest.mark.parametrize("value", ["1e15", "-1e1000000"])
def test_a_number_too_large_to_show_is_named_instead_of_failing(value):
    """A manual file may hold any finite number; the answer stays valid JSON."""
    card, = _cards(_reading(retrieval=RetrievalKind.MANUAL, value=value))

    json.dumps(card, allow_nan=False)
    assert (card["display"], card["value"], card["badges"]) == (NOT_AVAILABLE, None, [NOT_AVAILABLE])
    assert card["reason"] == "Der gespeicherte Wert ist zu groß für die Anzeige."
    assert card["as_of"] is None and card["warning"] is None


def test_a_broken_character_in_a_rating_does_not_fail_the_answer():
    """JSON allows half an emoji in a manual label; the UTF-8 answer replaces only that."""
    card, = _cards(_reading(retrieval=RetrievalKind.MANUAL, label="Hoch \ud83d"))

    json.dumps(card, ensure_ascii=False).encode()
    assert (card["display"], card["rating"]) == ("17,35", "Hoch ?")


def test_previous_schema_answers_with_a_placeholder(tmp_path):
    """#346 AC3: a snapshot without indicators keeps the view and names them as missing."""
    body = _get(_previous_schema(tmp_path))

    assert body["available"] and body["groups"]
    assert body["market_sentiment"]["indicators"] == []
    assert body["market_sentiment"]["empty_note"] == (
        "Der gespeicherte Marktstand enthält noch keine Stimmungsindikatoren."
    )
    result = _markets_view(
        {PATH: body},
        """
        console.log(JSON.stringify({
          headings: all(view, "h2").map(text), lists: byClass(view, "sentiment").length,
          notes: notes(view), text: text(view),
        }));
        """,
    )
    assert result["headings"][-1] == "Marktstimmung"
    assert result["lists"] == 0
    assert result["notes"][-2:] == [
        body["market_sentiment"]["disclaimer"], body["market_sentiment"]["empty_note"],
    ]
    assert not re.search("undefined|null|NaN|object Object", result["text"])


def test_the_pi_run_reaches_the_answer_with_every_state(sentiment_snapshot):
    """#347 AC1: Pi run, export and server, for the current and the previous schema."""
    body = _get(SnapshotSource.from_dir(sentiment_snapshot), now=AFTER_OUTAGE)
    cards = body["market_sentiment"]["indicators"]

    keys = ("id", "display", "unit", "status", "badges", "as_of", "fetched_at", "warning")
    second_run, first_run = "27.12.2026, 22:15 UTC", "23.12.2026, 22:15 UTC"
    # The VIX is four days old and still current, the spread is five days old and stale.
    assert [tuple(card[key] for key in keys) for card in cards] == [
        ("fear_and_greed", "22,00", "0–100", "manual_fallback", ["Manuell"],
         "24.12.2026", second_run, None),
        ("vix", "19,25", "Punkte", "fresh", ["Aktuell"], "23.12.2026", second_run, None),
        ("vdax_new", NOT_AVAILABLE, "Punkte", "unavailable", [NOT_AVAILABLE], None, second_run, None),
        ("high_yield_spread", "3,05", "%", "stale", ["Veraltet"],
         "22.12.2026", first_run, "Der FRED-Abruf ist fehlgeschlagen."),
        # Nine days old and still current; halves round to the even digit.
        ("ciss_euro", "0,015", "0–1", "fresh", ["Aktuell"], "18.12.2026", second_run, None),
        ("ciss_us", "0,020", "0–1", "fresh", ["Aktuell"], "18.12.2026", second_run, None),
    ]
    assert [card["attribution"] for card in cards] == [
        "CNN Business, Fear & Greed Index",
        "Cboe, CBOE Volatility Index: VIX [VIXCLS], abgerufen über FRED, "
        "Federal Reserve Bank of St. Louis",
        "STOXX, VDAX-NEW",
        "ICE Data Indices, ICE BofA US High Yield Index Option-Adjusted Spread "
        "[BAMLH0A0HYM2], abgerufen über FRED, Federal Reserve Bank of St. Louis",
        "EZB-Statistik (ECB statistics), New CISS [CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX]",
        "EZB-Statistik (ECB statistics), New CISS [CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX]",
    ]
    assert cards[0]["rating"] == "Extreme Fear"
    assert cards[2]["reason"] == "Kein freigegebener Abruf und kein manueller Wert."

    previous = _get(_downgrade(sentiment_snapshot), now=AFTER_OUTAGE)
    assert previous["available"] and previous["groups"] == body["groups"]
    assert previous["market_sentiment"] == {**body["market_sentiment"], "indicators": []}


NEXT_DAY = date(2026, 10, 26)  # the first trading day after the demo state
LIVE_AT = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)


def _with_live_dax(directory: Path, *, source: str = "live", price: Decimal | None = Decimal(95)) -> MarketBundle:
    """Add a live file with one DAX quote of the next trading day and return the merged markets."""
    row = {
        "symbol": "^GDAXI", "price": price, "unit": None, "observed_at": LIVE_AT,
        "current_date": NEXT_DAY, "today": Decimal(-5), "today_reason": None,
        "source": source, "quote_reason": None,
    }
    _write_live_snapshot(directory, LIVE_AT, {"markets": {"Weltindizes": {"entries": [row]}}})
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory), clock=lambda: LIVE_AT)
    return coordinator.markets_bundle()


def test_live_price_moves_week_month_and_year_with_their_curves_and_breadth(tmp_path):
    """#315 AC1: both apps' shared state compares the live price with the stored start closes."""
    daily = _bundle().groups["Weltindizes"]
    bundle = _with_live_dax(_copy_demo_snapshot(tmp_path))
    group = bundle.groups["Weltindizes"]
    dax = group.entries[0]

    assert dax.quote.item.symbol == "^GDAXI" and daily.entries[0].quote.price == 100
    assert [round(dax.quote.percent(label), 2) for label in ("Woche", "Monat", "Jahr")] == [
        Decimal("-3.06"), Decimal("-2.06"), Decimal("-1.04"),
    ]
    for label in ("Woche", "Monat", "Jahr"):
        assert market_overview.period_curve(dax.quote, label)[-1] == (NEXT_DAY, Decimal(95))
        before, after = daily.breadth[label], group.breadth[label]
        assert (after.up, after.down) == (before.up - 1, before.down + 1)  # DAX turns negative
    assert group.breadth["Woche"].worst == "^GDAXI" != daily.breadth["Woche"].worst
    assert dax.year_curve[-1] == (NEXT_DAY, Decimal(95))

    table = markets_view(bundle, "woche", LIVE_AT)["groups"][0]["symbols"][0]
    assert table["period"]["display"] == format_percent(dax.quote.percent("Woche"))
    tile = web_start_view(bundle, LIVE_AT)["tiles"][0]
    assert tile["name"] == "DAX"
    for key in ("woche", "monat", "jahr"):
        assert tile["periods"][key]["change"]["display"] == format_percent(dax.quote.percent(PERIODS[key]))
        assert tile["periods"][key]["curve"][-1] == 95.0


def test_live_price_without_a_start_close_shows_na_with_a_reason(tmp_path):
    """#315 AC2: last night's change never stays beside a live price."""

    def change(bundle):
        """Drop the DAX week close; the daily run had no month reference at all."""
        group = bundle.groups["Weltindizes"]
        dax, *rest = group.entries
        quote = dax.quote
        quote = replace(
            quote,
            closes=tuple(point for point in quote.closes if point[0] != quote.start("Woche")),
            percents={**quote.percents, "Monat": None},
            starts={**quote.starts, "Monat": None},
            reasons={**quote.reasons, "Monat": "insufficient_history"},
        )
        entries = (replace(dax, quote=quote), *rest)
        return replace(bundle, groups={**bundle.groups, "Weltindizes": replace(group, entries=entries)})

    _snapshot_with(tmp_path, change)
    quote = _with_live_dax(tmp_path / "snapshot").groups["Weltindizes"].entries[0].quote

    assert quote.percent("Woche") is None and quote.percent("Monat") is None
    assert quote.reasons["Woche"] == "missing_reference_close"
    assert quote.reasons["Monat"] == "insufficient_history"
    assert market_overview.period_curve(quote, "Woche") == ()
    assert round(quote.percent("Jahr"), 2) == Decimal("-1.04")


def test_live_price_after_a_daily_run_without_a_price_names_the_missing_start_close(tmp_path):
    """#315 AC2: the reason beside a live price never claims that there is no current price."""

    def change(bundle):
        """Store the DAX as the daily run does when its request fails."""
        dax, *rest = (entry.quote for entry in bundle.groups["Weltindizes"].entries)
        failed = MarketQuote(dax.item, dict.fromkeys(PERIOD_LABELS))
        return replace(bundle, groups={**bundle.groups, "Weltindizes": _market_group((failed, *rest))})

    _snapshot_with(tmp_path, change)
    bundle = _with_live_dax(tmp_path / "snapshot")

    fields = {
        field["label"]: field for field in markets_view(bundle, "woche", LIVE_AT)["groups"][0]["symbols"][0]["fields"]
    }
    assert fields["Kurs"]["display"] == "95,00 Pkt."
    for label in ("Woche", "Monat", "Jahr"):
        assert fields[label]["display"] == NOT_AVAILABLE
        assert fields[label]["reason"] == _reason("missing_reference_close") != _reason("quote_unavailable")


@pytest.mark.parametrize(("source", "price"), [("daily", Decimal(95)), ("live", None)])
def test_without_a_live_price_the_longer_periods_stay(tmp_path, source, price):
    """#315 AC3: a daily row or a live row without a price keeps changes, curves and breadth."""
    daily = _bundle().groups["Weltindizes"]
    group = _with_live_dax(_copy_demo_snapshot(tmp_path), source=source, price=price).groups["Weltindizes"]

    for label in ("Woche", "Monat", "Jahr"):
        assert group.entries[0].quote.percent(label) == daily.entries[0].quote.percent(label)
        assert group.entries[0].quote.start(label) == daily.entries[0].quote.start(label)
        assert group.breadth[label] == daily.breadth[label]
    assert group.entries[0].year_curve == daily.entries[0].year_curve


def test_names_carry_their_terms_instead_of_a_hint_line():
    """#400: headings, breadth figures, period columns and sentiment cards name their handbook term."""
    body = _body()

    assert "hints" not in body
    assert [group["title_term"] for group in body["groups"]] == [
        "begriff-weltindizes", "begriff-branchen", "begriff-branchen",
    ]
    assert body["assets"]["title_term"] == "begriff-devisen-rohstoffe"
    assert [kpi["term"] for kpi in body["groups"][0]["kpis"]] == [
        "begriff-marktbreite", "begriff-staerkster-wert", "begriff-staerkster-wert",
    ]
    fields = body["groups"][0]["symbols"][0]["fields"]
    assert {field["label"]: field["term"] for field in fields if "term" in field} == dict.fromkeys(
        PERIOD_LABELS, "begriff-kursentwicklung"
    )
    assert [one["term"] for one in body["market_sentiment"]["indicators"]] == [
        "begriff-fear-and-greed", "begriff-vix", "begriff-vdax-new", "begriff-high-yield-spread",
        "begriff-stressindex", "begriff-stressindex",
    ]


def test_marks_explain_the_figures_and_lead_to_the_sections_linked_before():
    """#400 AC1, AC5: every mark of all three groups; the former "Im Handbuch" targets stay reachable."""
    result = _markets_view(
        {PATH: _body(), "/api/handbook/terms": _terms_answer()},
        OPEN_MARKS + """
        const seen = [];
        for (const button of groupButtons()) {
          button.listeners.click();
          seen.push(...await openMarks(view));
        }
        console.log(JSON.stringify({ seen, hints: byClass(view, "hints").length }));
        """,
    )

    fields = {label: (title, explanation, links) for label, title, explanation, links in result["seen"]}
    assert {
        "Börsenuhr", "Weltindizes · Heute", "Branchen USA · Heute", "Branchen Europa · Heute",
        "Devisen & Rohstoffe", "Im Plus", "Stärkster Wert", "Schwächster Wert", *PERIOD_LABELS,
        *(definition.name for definition in CATALOG.values()),
    } == set(fields)
    # #412 AC7: both cards share one term.
    for name in ("Stressindex Euroraum (EZB)", "Stressindex USA (EZB)"):
        title, explanation, links = fields[name]
        assert title == "Stressindex" and links == ["#/handbuch/marktstimmung"]
        assert "Mehr im Handbuch" in explanation and "Über einzelne Aktien sagt er nichts" in explanation
    title, explanation, links = fields["VIX"]
    assert title == "VIX" and links == ["#/handbuch/marktstimmung"]
    assert "Hohe Werte heißen Nervosität" in explanation and "sagt der VIX nicht" in explanation
    # The help of the server is the detail line of the field.
    assert "Werte mit positiver Entwicklung" in fields["Im Plus"][1]
    assert {f"#/handbuch/{anchor}" for anchor in ("boersenuhr", "marktbreite", "weltindizes")} <= {
        link for *_, links in result["seen"] for link in links
    }
    assert result["hints"] == 0
