"""Public start page and Märkte view rendered from snapshot loaders; offline AppTest."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import (
    economic_calendar,
    index_members,
    market_overview,
    start_view,
)
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR
from portfolio_dashboard.backend.markets import TradingSession, VenueSessions
from portfolio_dashboard.demo import demo_watchlist_entries
from portfolio_dashboard.design import DARK, DOWN, UP
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.indices import Constituent, IndexBundle, IndexRow
from portfolio_dashboard.market_overview import ASSETS, GROUPS, MarketQuote, breadth
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.start_view import ASSETS_GROUP, build_market_figure

STAMP = datetime(2026, 10, 28, 22, 0, tzinfo=UTC)
_DAY = STAMP.date()
_DEMO_SESSIONS = (
    VenueSessions(
        "Frankfurt",
        "GER",
        "Europe/Berlin",
        {
            _DAY: TradingSession(
                datetime(2026, 10, 28, 8, 0, tzinfo=UTC),
                datetime(2026, 10, 28, 16, 30, tzinfo=UTC),
                None,
                None,
            )
        },
    ),
)


def demo_bundle(name="Demo-Index"):
    """Invented index whose members are the synthetic Watchlist entries."""
    return IndexBundle(name, tuple(
        IndexRow(Constituent(entry.item.name, entry.item.ticker), entry,
                 Decimal(10 - i) * 1_000_000_000, "EUR", "Synthetische Beispieldaten")
        for i, entry in enumerate(demo_watchlist_entries())
    ), STAMP)


def quotes_for(symbols, percent=Decimal("1.5")):
    """Build synthetic market quotes with deterministic closes and period returns."""
    closes = ((date(2025, 10, 28), Decimal("91.82")), (date(2026, 10, 27), Decimal(100)),
              (date(2026, 10, 28), Decimal(101)))
    return tuple(
        MarketQuote(item, {"Heute": percent if i else -percent, "Woche": None, "Monat": None,
                           "Jahr": Decimal(10)}, Decimal(101), date(2026, 10, 28), False, closes,
                    {"Heute": date(2026, 10, 27), "Jahr": date(2025, 10, 28)})
        for i, item in enumerate(symbols)
    )


def _synthetic_events() -> tuple[EconomicEvent, ...]:
    """Synthetic releases around the current clock."""
    now = datetime.now(UTC)
    return (
        EconomicEvent("us_jobs", now - timedelta(days=2), last=Decimal(165), actual=Decimal(150)),
        EconomicEvent("de_zew", now + timedelta(days=2), last=Decimal("28.1"), period="Nov"),
        EconomicEvent("us_cpi", now + timedelta(days=3), last=Decimal("0.3")),
        EconomicEvent("fed_rate", now + timedelta(days=50), tentative=True),
        EconomicEvent("ecb_rate", now + timedelta(days=60)),
    )


def _breadth_for(load):
    """Build a breadth loader backed by the same synthetic quote loader."""
    return lambda group, period: breadth(load(group)[1], period)


def landing():
    """Render the public start page with optional loaders from session state."""
    import streamlit as st

    from portfolio_dashboard import start_view as view

    options = st.session_state.get("_test.start_options", {})
    view.render(lambda: st.button("Login", key="auth.login", type="primary"), **options)


def _make_app(
    *,
    load=None,
    events_loader=None,
    index_loader=None,
    breadth_loader=None,
    sessions=_DEMO_SESSIONS,
    query_params=None,
) -> AppTest:
    """Create an AppTest running ``landing`` with the provided snapshot loaders."""
    app = AppTest.from_function(landing, default_timeout=30)
    app.session_state["_test.start_options"] = {
        "load": load,
        "events_loader": events_loader,
        "index_loader": index_loader,
        "breadth_loader": breadth_loader,
        "sessions": sessions,
    }
    if query_params:
        for key, value in query_params.items():
            app.query_params[key] = value
    return app


@pytest.fixture
def events():
    """Return synthetic events relative to the real clock."""
    return _synthetic_events()


@pytest.fixture
def requests():
    """Record quote requests and return synthetic quote tuples."""
    seen = []

    def load(group):
        seen.append(group)
        return STAMP, quotes_for(ASSETS if group == ASSETS_GROUP else GROUPS[group])

    return seen, load


def test_start_view_exposes_no_legacy_fetch_or_cache_helpers():
    """Legacy Yahoo fetch and Streamlit cache helpers are removed from start_view."""
    for name in (
        "cached_quotes",
        "cached_index",
        "cached_events",
        "cached_calendars",
        "index_market",
        "_recent_index",
        "_settled_index",
    ):
        assert not hasattr(start_view, name)


def test_landing_without_loaders_shows_login_and_notice_without_fetching(monkeypatch):
    """Anonymous landing without snapshot loaders never calls Yahoo or calendars."""
    def forbidden(*args, **kwargs):
        raise AssertionError("start_view must not fetch external data or calendars")

    monkeypatch.setattr(market_overview, "load_quotes", forbidden)
    monkeypatch.setattr(market_overview, "market_calendars", forbidden)
    monkeypatch.setattr(economic_calendar, "load_events", forbidden)
    monkeypatch.setattr(economic_calendar, "load_fixed_events", forbidden)

    app = _make_app(sessions=None).run()
    assert not app.exception and not app.error
    assert app.header[0].value == "Märkte im Überblick"
    assert app.button(key="auth.login").label == "Login"
    assert [info.value for info in app.info] == [start_view.NOT_AVAILABLE_TEXT]
    assert not app.subheader and not app.get("plotly_chart")


def test_start_page_shows_login_clock_breadth_treemap_and_tiles(requests, events):
    """Injected snapshot loaders render the full Märkte overview."""
    seen, load = requests
    app = _make_app(
        load=load,
        events_loader=lambda day: (events, True),
        breadth_loader=_breadth_for(load),
    ).run()
    assert not app.exception and not app.error
    assert app.header[0].value == "Märkte im Überblick"
    assert app.button(key="auth.login").label == "Login"
    labels = [metric.label for metric in app.metric]
    assert labels[:3] == ["Im Plus", "Stärkster Wert", "Schwächster Wert"]
    assert app.metric[0].value == "14 von 15"
    assert labels[3:5] == ["DAX", "S&P 500"]
    assert [metric.label for metric in app.metric[-4:]] == [item.name for item in ASSETS]
    assert len(app.get("plotly_chart")) == 1
    assert seen[:2] == ["Weltindizes", ASSETS_GROUP]


def test_trend_tiles_show_the_year_and_every_period_in_one_line(requests, events):
    """Trend tiles display one-year curves and all four periods inline."""
    _, load = requests
    app = _make_app(
        load=load,
        events_loader=lambda day: (events, True),
        breadth_loader=_breadth_for(load),
    ).run()
    tiles = app.metric[3:]
    assert len(tiles) == 2 + len(ASSETS)
    # Change and curve cover one year: quotes_for gives some symbols -1.5 % today,
    # which must not color the one-year curve.
    assert [tile.delta for tile in tiles] == ["+10,00 %"] * len(tiles)
    assert {tile.proto.delta_description for tile in tiles} == {"Jahr"}
    assert all(list(tile.proto.chart_data) == [91.82, 100.0, 101.0] for tile in tiles)
    lines = [block.value for block in app.markdown if 'class="start-periods"' in block.value]
    assert len(lines) == len(tiles)
    # DAX: -1.5 % today; quotes_for has no weekly or monthly value.
    for part in (f'Heute <span style="color:{DOWN}">-1,50 %</span>',
                 f'Woche <span style="color:{DARK["ink_muted"]}">n. v.</span>',
                 f'Monat <span style="color:{DARK["ink_muted"]}">n. v.</span>',
                 f'Jahr <span style="color:{UP}">+10,00 %</span>'):
        assert part in lines[0]
    assert f'Heute <span style="color:{UP}">+1,50 %</span>' in lines[1]  # S&P 500
    # No switch of its own; the treemap's period leaves the tiles alone.
    assert len(app.segmented_control) == 2
    app.segmented_control(key=start_view.PERIOD_KEY).set_value("Woche").run()
    assert not app.exception and [tile.delta for tile in app.metric[3:]] == ["+10,00 %"] * len(tiles)


def test_events_show_below_the_clock_with_next_rate_decisions(requests, events):
    """Upcoming releases and rate decisions render from the injected event loader."""
    _, load = requests
    app = _make_app(load=load, events_loader=lambda day: (events, True)).run()
    assert not app.exception and not app.error
    assert app.subheader[0].value == "Nächste Termine USA & Europa"
    text = " ".join(block.value for block in app.markdown)
    for name in ("US-Inflation (CPI)", "Fed-Zinsentscheid", "EZB-Zinsentscheid", "ZEW-Konjunkturerwartungen"):
        assert name in text
    assert "in 2 Tagen" in text and "Vorwert 0,30 % ggü. Vormonat" in text and "Termin vorläufig" in text
    # The released jobs report sits in the expander with its result.
    assert "Ergebnis 150 Tsd. neue Stellen" in text
    assert "Yahoo-Termine" not in " ".join(caption.value for caption in app.caption)


def test_events_failure_keeps_the_page_and_shows_a_neutral_notice(requests):
    """A failing events loader shows a neutral notice while quotes stay visible."""
    _, load = requests

    def broken(day):
        raise RuntimeError("synthetic-calendar-error")

    app = _make_app(load=load, events_loader=broken).run()
    assert not app.exception and len(app.get("plotly_chart")) == 1
    assert start_view.EVENTS_NOT_AVAILABLE in [info.value for info in app.info]
    assert "synthetic-calendar-error" not in str(app)


def test_without_yahoo_the_official_list_stays_with_a_hint(requests, events):
    """When yahoo_ok is False, the caption notes missing Yahoo events."""
    _, load = requests
    app = _make_app(load=load, events_loader=lambda day: (events, False)).run()
    assert not app.exception
    assert any("Yahoo-Termine und Vorwerte sind zurzeit nicht verfügbar" in caption.value
               for caption in app.caption)


def test_missing_optional_loaders_skip_clock_events_and_breadth_without_fallback(requests, monkeypatch):
    """Omitting sessions, events_loader and breadth_loader skips those blocks cleanly."""
    def forbidden(*args, **kwargs):
        raise AssertionError("Optional loaders must not fall back to local/Yahoo helpers")

    monkeypatch.setattr(market_overview, "market_calendars", forbidden)
    monkeypatch.setattr(economic_calendar, "load_events", forbidden)
    monkeypatch.setattr(economic_calendar, "load_fixed_events", forbidden)

    _, load = requests
    app = _make_app(load=load, sessions=None, events_loader=None, breadth_loader=None).run()
    assert not app.exception and not app.error
    assert not any('class="start-clock"' in block.value for block in app.markdown)
    assert not any(sub.value == "Nächste Termine USA & Europa" for sub in app.subheader)
    assert not any(metric.label == "Im Plus" for metric in app.metric)
    assert len(app.get("plotly_chart")) == 1


def test_curve_runs_from_the_reference_close_to_the_shown_value():
    """Period curve runs from reference close to the latest displayed quote."""
    closes = ((date(2026, 10, 20), Decimal(80)), (date(2026, 10, 21), Decimal(90)),
              (date(2026, 10, 27), Decimal(95)), (date(2026, 10, 28), Decimal(98)))
    # Running session: the newest bar is intraday, the tile shows the live quote.
    quote = MarketQuote(GROUPS["Weltindizes"][0], {"Woche": Decimal(10), "Monat": None},
                        Decimal(99), date(2026, 10, 28), True, closes, {"Woche": date(2026, 10, 21)})
    curve = start_view._period_curve(quote, "Woche")
    assert curve == [90.0, 95.0, 99.0]
    assert (curve[-1] - curve[0]) / curve[0] * 100 == pytest.approx(float(quote.percent("Woche")))
    assert start_view._period_curve(quote, "Monat") is None  # no change, no curve


def test_release_without_a_time_shows_only_its_day():
    """Events without a known release time render only the date and distance."""
    event = EconomicEvent("us_ism_mfg", datetime(2027, 1, 4, tzinfo=UTC), period="Dec",
                          tentative=True, time_known=False)
    html = start_view._event_html(event, datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
    assert "Mo 04.01. · in 20 Tagen" in html and "01:00" not in html and "Termin vorläufig" in html


def test_sector_view_and_period_switch_reuse_the_shared_loader(requests):
    """Switching group and period queries the injected quote and breadth loaders."""
    seen, load = requests
    app = _make_app(load=load, breadth_loader=_breadth_for(load)).run()
    app.segmented_control(key=start_view.GROUP_KEY).set_value("Branchen Europa").run()
    assert not app.exception and app.metric[0].value == "18 von 19"
    app.segmented_control(key=start_view.PERIOD_KEY).set_value("Woche").run()
    assert not app.exception and app.metric[0].value == "0 von 19"
    assert app.metric[1].value == "NA"
    assert "Branchen Europa" in seen


def test_unavailable_market_data_keeps_login_and_shows_a_neutral_notice():
    """A failing quote loader preserves Login and hides the internal error."""
    def broken(group):
        raise RuntimeError("synthetic-private-provider-error")

    app = _make_app(load=broken).run()
    assert not app.exception and app.button(key="auth.login")
    assert [info.value for info in app.info] == [start_view.NOT_AVAILABLE_TEXT]
    assert "synthetic-private-provider-error" not in str(app)


def index_levels():
    """Render index level tiles with the loader provided in session state."""
    import streamlit as st

    from portfolio_dashboard.start_view import render_index_level

    load = st.session_state.get("_test.load")
    render_index_level("DAX", "Heute", load=load)
    render_index_level("DAX", "Woche", load=load)
    render_index_level("Demo-Index", "Heute", load=load)  # no checked symbol: nothing shown


def test_index_page_level_tile_uses_the_shared_market_data(requests):
    """Index level tile reads exclusively from the passed quote loader."""
    seen, load = requests
    app = AppTest.from_function(index_levels, default_timeout=30)
    app.session_state["_test.load"] = load
    app.run()
    assert not app.exception
    assert [metric.label for metric in app.metric] == ["DAX · Indexstand", "DAX · Indexstand"]
    assert app.metric[0].value == "101,00 Pkt." and app.metric[0].delta == "-1,50 %"
    assert not app.metric[1].delta  # no weekly value: no invented change
    assert seen == ["Weltindizes", "Weltindizes", "Weltindizes"]


def test_index_page_level_tile_without_loader_renders_nothing(monkeypatch):
    """Omitting the quote loader yields no metric and triggers no Yahoo request."""
    def forbidden(*args, **kwargs):
        raise AssertionError("render_index_level must not fetch quotes")

    monkeypatch.setattr(market_overview, "load_quotes", forbidden)
    app = AppTest.from_function(index_levels, default_timeout=30).run()
    assert not app.exception
    assert not app.metric


def test_world_treemap_groups_by_region_with_equal_tiles():
    """World index treemap groups equal tiles under region parents."""
    quotes = quotes_for(GROUPS["Weltindizes"])
    trace = build_market_figure(quotes, "Heute").data[0]
    assert list(trace.ids[:3]) == ["Europa", "Amerika", "Asien"]
    assert list(trace.parents[:3]) == ["", "", ""] and set(trace.parents[3:]) == {"Europa", "Amerika", "Asien"}
    assert set(trace.values[3:]) == {1}
    assert trace.customdata[3][0] == "-1,50 %" and trace.customdata[4][0] == "+1,50 %"


def test_sector_treemap_is_flat():
    """Sector treemaps use a flat hierarchy without region parents."""
    trace = build_market_figure(quotes_for(GROUPS["Branchen USA"]), "Jahr").data[0]
    assert set(trace.parents) == {""} and len(trace.ids) == 11


def test_grouped_treemap_shows_the_path_bar_for_zooming_back_out():
    """Only grouped treemaps show the Plotly path bar."""
    grouped = build_market_figure(quotes_for(GROUPS["Weltindizes"]), "Heute").data[0]
    flat = build_market_figure(quotes_for(GROUPS["Branchen USA"]), "Heute").data[0]
    assert grouped.pathbar.visible is True and flat.pathbar.visible is False


def test_fixed_members_cover_only_world_indices_with_unique_tickers():
    """Fixed index member lists cover unique tickers within TOP_N."""
    members = index_members.members()
    names = {item.name for item in GROUPS["Weltindizes"]}
    assert set(members) <= names and "DAX" in members
    assert len(members["DAX"]) == 40 and len(members["Dow Jones"]) == 30
    # Only the largest members, so one click stays within Yahoo's rate limit.
    assert len(members["S&P 500"]) == len(members["Nikkei 225"]) == index_members.TOP_N
    assert max(len(rows) for rows in members.values()) == index_members.TOP_N
    for rows in members.values():
        tickers = [row.symbol for row in rows]
        assert len(tickers) == len(set(tickers)) and all(tickers)
        assert all(row.name for row in rows)


def click(symbol):
    """Simulate a Plotly treemap click selection event."""
    from types import SimpleNamespace

    import streamlit as st

    from portfolio_dashboard import start_view as view

    selection = SimpleNamespace(points=[{"id": symbol}] if symbol else [])
    st.session_state[view.TREEMAP_KEY] = SimpleNamespace(selection=selection)
    view._open_index()


@pytest.mark.parametrize(("symbol", "expected"), [("^GDAXI", "DAX"), ("^FTSE", None), ("Europa", None), (None, None)])
def test_tile_click_opens_only_indices_with_fixed_members(symbol, expected):
    """Treemap click opens only indices that have fixed members."""
    app = AppTest.from_function(click, args=(symbol,), default_timeout=30).run()
    assert not app.exception
    assert app.query_params.get(start_view.INDEX_PARAM) == expected
    assert bool(app.toast) is (symbol == "^FTSE")


def test_index_view_shows_companies_and_returns_to_the_overview(requests):
    """Index detail uses the injected index loader and navigates back."""
    _, load = requests
    loaded = []

    def load_index(name):
        loaded.append(name)
        return demo_bundle()

    app = _make_app(
        load=load,
        index_loader=load_index,
        breadth_loader=_breadth_for(load),
        query_params={start_view.INDEX_PARAM: "DAX"},
    ).run()
    assert not app.exception and loaded == ["DAX"]
    assert app.button(key="auth.login") and app.button(key="start.back")
    assert any("Weltindizes › DAX" in caption.value for caption in app.caption)
    assert app.subheader[0].value == "DAX · Heute" and len(app.dataframe) == 1
    assert [metric.label for metric in app.metric][1:3] == ["Marktkapitalisierung", "Größter Gewinner"]

    app.button(key="start.back").click().run()
    assert not app.exception and start_view.INDEX_PARAM not in app.query_params
    assert app.metric[0].label == "Im Plus" and not app.dataframe


def test_index_view_without_index_loader_shows_notice_without_fetching(monkeypatch):
    """Index detail without an index loader shows the neutral notice without fetching."""
    def forbidden(*args, **kwargs):
        raise AssertionError("Index detail must not fetch external data or calendars")

    from portfolio_dashboard.indices import IndicesLoader

    monkeypatch.setattr(market_overview, "load_quotes", forbidden)
    monkeypatch.setattr(market_overview, "market_calendars", forbidden)
    monkeypatch.setattr(economic_calendar, "load_events", forbidden)
    monkeypatch.setattr(economic_calendar, "load_fixed_events", forbidden)
    monkeypatch.setattr(IndicesLoader, "load", forbidden)

    app = _make_app(
        load=None,
        index_loader=None,
        query_params={start_view.INDEX_PARAM: "DAX"},
    ).run()
    assert not app.exception and not app.dataframe
    assert [info.value for info in app.info] == [start_view.NOT_AVAILABLE_TEXT]


def _detail(name="DAX", *, load=None, index_loads=None):
    """Open the index detail view and record loaded index names."""
    loaded = [] if index_loads is None else index_loads

    def load_index(selected):
        loaded.append(selected)
        return demo_bundle()

    app = _make_app(
        load=load,
        index_loader=load_index,
        query_params={start_view.INDEX_PARAM: name},
    )
    return app.run(), loaded


def test_index_detail_shows_level_change_and_one_year_curve_above_the_kpis():
    """Index detail shows the level tile, period delta and one-year curve."""
    # quotes_for gives the first symbol (DAX) minus the percent: -(-1.5) = +1.5 % today.
    app, _ = _detail(load=lambda group: (STAMP, quotes_for(GROUPS[group], Decimal("-1.5"))))
    assert not app.exception and not app.error
    level = app.metric[0]
    assert level.label == "DAX · Indexstand"
    assert level.value == "101,00 Pkt." and level.delta == "+1,50 %"
    assert level.proto.delta_description == "Heute"
    assert list(level.proto.chart_data) == [91.82, 100.0, 101.0]
    assert app.metric[1].label == "Marktkapitalisierung"
    app.segmented_control(key=start_view.PERIOD_KEY).set_value("Jahr").run()
    assert app.metric[0].delta == "+10,00 %" and app.metric[0].proto.delta_description == "Jahr"


@pytest.mark.parametrize("case", ["no_quote", "no_price", "provider_error"])
def test_index_without_a_level_still_shows_kpis_treemap_and_table(case):
    """Missing index level data hides only the level tile."""
    def quotes(group):
        if case == "provider_error":
            raise RuntimeError("synthetic-quote-error")
        found = quotes_for(GROUPS[group])
        if case == "no_quote":
            return STAMP, tuple(q for q in found if q.item.name != "DAX")
        return STAMP, tuple(replace(q, price=None) if q.item.name == "DAX" else q for q in found)

    app, _ = _detail(load=quotes)
    assert not app.exception and not app.error
    assert not any("Indexstand" in metric.label for metric in app.metric)
    assert app.metric[0].label == "Marktkapitalisierung"
    assert len(app.get("plotly_chart")) == 1 and len(app.dataframe) == 1
    assert "synthetic-quote-error" not in str(app)


def test_detail_picker_lists_the_indices_in_file_order_and_switches_the_detail(requests):
    """Detail selectbox switches indices and tracks URL query param changes."""
    _, load = requests
    app, index_loads = _detail(load=load)
    picker = app.selectbox(key=start_view.PICK_INDEX_KEY)
    assert picker.label == "Index" and picker.value == "DAX"
    assert list(picker.options) == list(index_members.members())
    picker.select("Nikkei 225").run()
    assert not app.exception and app.query_params[start_view.INDEX_PARAM] == "Nikkei 225"
    assert app.subheader[0].value == "Nikkei 225 · Heute" and index_loads == ["DAX", "Nikkei 225"]
    assert app.selectbox(key=start_view.PICK_INDEX_KEY).value == "Nikkei 225"
    assert app.metric[0].label == "Nikkei 225 · Indexstand"
    # A change of the URL alone (browser back) moves the box with it.
    app.query_params[start_view.INDEX_PARAM] = "Dow Jones"
    app.run()
    assert not app.exception and app.selectbox(key=start_view.PICK_INDEX_KEY).value == "Dow Jones"
    assert app.subheader[0].value == "Dow Jones · Heute"


def test_overview_picker_opens_the_detail_like_a_tile_click(requests):
    """Overview selectbox opens an index detail and resets on back."""
    _, load = requests
    index_loads = []

    def load_index(name):
        index_loads.append(name)
        return demo_bundle()

    app = _make_app(load=load, index_loader=load_index).run()
    opener = app.selectbox(key=start_view.OPEN_INDEX_KEY)
    assert opener.label == "Index öffnen" and opener.value is None
    assert list(opener.options) == list(index_members.members())
    opener.select("Hang Seng").run()
    assert not app.exception and app.query_params[start_view.INDEX_PARAM] == "Hang Seng"
    assert app.subheader[0].value == "Hang Seng · Heute" and index_loads == ["Hang Seng"]
    assert app.button(key="start.back") and app.selectbox(key=start_view.PICK_INDEX_KEY).value == "Hang Seng"
    app.button(key="start.back").click().run()
    assert not app.exception and app.selectbox(key=start_view.OPEN_INDEX_KEY).value is None


def test_unknown_index_parameter_shows_the_overview(requests):
    """Unknown index query parameter falls back to the overview."""
    _, load = requests
    app = _make_app(
        load=load,
        breadth_loader=_breadth_for(load),
        query_params={start_view.INDEX_PARAM: "FTSE 100"},
    ).run()
    assert not app.exception and app.metric[0].label == "Im Plus"


def test_all_rows_without_quote_say_not_available(requests):
    """An index bundle without any prices renders the neutral unavailable notice."""
    _, load = requests
    bundle = demo_bundle()
    empty = replace(bundle, rows=tuple(replace(row, quote=None) for row in bundle.rows))
    app = _make_app(
        load=load,
        index_loader=lambda name: empty,
        query_params={start_view.INDEX_PARAM: "DAX"},
    ).run()
    assert not app.exception and not app.dataframe
    assert any(start_view.NOT_AVAILABLE_TEXT in info.value for info in app.info)


def test_every_fixed_member_can_be_priced():
    """Every fixed constituent satisfies the price engine rules."""
    assert all(
        index_members.processable(member.symbol)
        for rows in index_members.members().values()
        for member in rows
    )
    assert all(len(rows) <= index_members.TOP_N for rows in index_members.members().values())


@pytest.mark.parametrize(("ticker", "expected"), [
    ("SAP.DE", True), ("BRK-B", True), ("0700.HK", True), ("RELIANCE.NS", True),
    ("M&M.NS", False), ("ABI.BR", False), ("NDA-FI.HE", False), ("XYZ.L", False),
])
def test_processable_follows_the_price_engine_rules(ticker, expected):
    """Verify ticker eligibility rules match the price engine."""
    assert index_members.processable(ticker) is expected


def test_demo_snapshot_markets_loader_renders_overview_and_index_detail():
    """SnapshotMarketsLoader from the bundled demo snapshot drives both Märkte views."""
    loader = SnapshotCoordinator(SnapshotSource.from_dir(Path(DEMO_SNAPSHOT_DIR))).markets_loader()
    app = _make_app(
        load=loader.load_quotes,
        events_loader=loader.load_events,
        index_loader=loader.load_index,
        breadth_loader=loader.load_breadth,
        sessions=loader.sessions(),
    ).run()
    assert not app.exception and not app.error
    assert any(metric.label == "Im Plus" for metric in app.metric)
    assert len(app.get("plotly_chart")) == 1

    app.query_params[start_view.INDEX_PARAM] = "DAX"
    app.run()
    assert not app.exception and not app.error
    assert app.subheader[0].value == "DAX · Heute"


def test_venue_clocks_reports_open_break_closed_and_unknown():
    """venue_clocks maps stored session windows without consulting calendars."""
    session = VenueSessions(
        "Demo",
        "GER",
        "Europe/Berlin",
        {
            date(2026, 10, 28): TradingSession(
                datetime(2026, 10, 28, 8, 0, tzinfo=UTC),
                datetime(2026, 10, 28, 16, 30, tzinfo=UTC),
                datetime(2026, 10, 28, 11, 0, tzinfo=UTC),
                datetime(2026, 10, 28, 12, 0, tzinfo=UTC),
            ),
            date(2026, 10, 29): None,
        },
    )
    statuses = [
        start_view.venue_clocks((session,), moment)[0].status
        for moment in (
            datetime(2026, 10, 28, 9, 0, tzinfo=UTC),
            datetime(2026, 10, 28, 11, 30, tzinfo=UTC),
            datetime(2026, 10, 28, 17, 0, tzinfo=UTC),
            datetime(2026, 10, 29, 9, 0, tzinfo=UTC),
            datetime(2026, 10, 30, 9, 0, tzinfo=UTC),
        )
    ]
    assert statuses == ["offen", "Mittagspause", "geschlossen", "geschlossen", "unbekannt"]
