"""Verify daily markets and the demo payload without provider or Sheet access."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from test_backend_daily import settings as settings
from test_backend_export import _read_gz_sqlite
from test_market_sentiment_fetch import BOTH, ECB_CSV, FakeFeeds
from test_market_sentiment_fetch import entry as manual_entry
from test_start_view import demo_bundle, quotes_for
from test_watchlist_refresh import FakeYahoo, close_of

from portfolio_dashboard import economic_calendar, index_members, market_overview
from portfolio_dashboard.backend import daily, export, markets, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.codec import decode, encode
from portfolio_dashboard.economic_calendar import BERLIN, EconomicEvent
from portfolio_dashboard.indices import (
    Constituent,
    IndexBundle,
    IndexMarketData,
    IndexRow,
    index_tiles,
)
from portfolio_dashboard.market_sentiment import (
    CATALOG,
    ReadingStatus,
    RetrievalKind,
    evaluate_status,
)
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.watchlist_quotes import PERIODS
from portfolio_dashboard.web.views.markets import markets_view

NOW = datetime(2026, 12, 23, 22, 15, tzinfo=UTC)
DAY = date(2026, 12, 23)
GROUPS = {**market_overview.GROUPS, market_overview.ASSETS_GROUP: market_overview.ASSETS}
EVENTS = (
    EconomicEvent("us_jobs", NOW - timedelta(days=7, seconds=1)),
    EconomicEvent("us_pce", NOW - timedelta(days=7)),
    EconomicEvent("us_cpi", NOW + timedelta(days=1), last=Decimal("0.3")),
    EconomicEvent("de_zew", NOW + timedelta(days=28), time_known=False),
    EconomicEvent("de_cpi", NOW + timedelta(days=28, seconds=1)),
    EconomicEvent("ecb_rate", NOW + timedelta(days=60)),
    EconomicEvent("ecb_rate", NOW + timedelta(days=90)),
    EconomicEvent("ecb_rate", NOW + timedelta(days=120)),
)
# Everything but the release before the look-back, the one after the window and the third decision.
KEPT_EVENTS = (*EVENTS[1:4], *EVENTS[5:7])


@pytest.fixture(autouse=True)
def fake_feeds(monkeypatch):
    """Answer the sentiment requests of a run without a connection; the ECB is asked without any setting."""
    monkeypatch.setattr(requests, "get", FakeFeeds())


@pytest.fixture(autouse=True)
def no_live_quotes(monkeypatch):
    """Avoid real v7 quote requests in market tests unless a test supplies rows."""
    monkeypatch.setattr(markets, "yahoo_quotes", lambda symbols: {})


@pytest.fixture
def index_provider(monkeypatch):
    """Supply synthetic Watchlist data through the real constituent loader."""
    examples = demo_bundle().rows
    names = {member.symbol: i for members in index_members.members().values()
             for i, member in enumerate(members)}

    def fetch(self, member, now, calendars):
        """Keep the supplied constituent and use a fake return and market cap."""
        example = examples[0]
        i = names.get(member.symbol, 0)
        percent = Decimal(3 if i % 2 == 0 else -2)
        quote = replace(example.quote, periods=tuple(replace(value, percent=percent)
                                                     for value in example.quote.periods))
        return IndexRow(member, quote, Decimal(100 + i), "EUR")

    monkeypatch.setattr(IndexMarketData, "fetch", fetch)


@pytest.fixture
def market_run(settings, index_provider, monkeypatch):
    """Run the actual CLI with fake quotes, members and calendar events."""
    yahoo = FakeYahoo(market_overview.market_calendars(DAY), lambda: NOW)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    yahoo.rejected.add("^MDAXI")
    events = Mock(return_value=(EVENTS, True))
    monkeypatch.setattr(economic_calendar, "load_events", events)
    load = Mock(wraps=market_overview.load_quotes)
    monkeypatch.setattr(market_overview, "load_quotes", load)
    run = partial(daily.run_daily, clock=lambda: NOW, ticker_factory=yahoo.factory)
    monkeypatch.setattr("portfolio_dashboard.backend.__main__.run_daily", run)
    monkeypatch.setattr(daily, "_load_bundles", Mock(side_effect=AssertionError("Unexpected Sheet access")))
    assert main(["daily", "markets"]) == 0
    assert [call.args[0] for call in load.call_args_list] == list(GROUPS.values())
    events.assert_called_once_with(DAY)
    with closing(store.open_store(settings.db_path)) as db:
        assert db.execute("SELECT status FROM runs").fetchone()[0] == "partial"
        result = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        assert result.as_of == DAY
        return result.payload


def test_daily_persists_dax_returns_curve_and_missing_quote(market_run):
    """AC1. The curve uses the annual reference and missing quotes keep an NA reason."""
    group = market_run.groups["Weltindizes"]
    dax, mdax = group.entries[:2]
    assert dax.quote.item.name == "DAX" and dax.status == "ok" and dax.reason is None
    assert set(dax.quote.percents) == set(PERIODS)
    assert all(value is not None for value in dax.quote.percents.values())
    assert dax.year_curve[0][0] == dax.quote.starts["Jahr"]
    assert len(dax.year_curve) > 200
    assert dax.year_curve[-1] == (DAY, Decimal(str(close_of(DAY))))
    first, last = dax.year_curve[0][1], dax.year_curve[-1][1]
    assert dax.quote.percents["Jahr"] == (last - first) / first * 100
    assert mdax.quote.item.name == "MDAX" and mdax.status == "NA"
    assert mdax.reason == "quote_unavailable" and not mdax.year_curve
    assert mdax.quote.percents == dict.fromkeys(PERIODS)
    assert mdax.quote.reasons == dict.fromkeys(PERIODS, mdax.reason)
    assert group.breadth["Heute"].quoted <= group.breadth["Heute"].total - 1


def test_daily_persists_all_index_bundles_kpis_and_treemap_inputs(market_run):
    """AC2. Every fixed index gets a bounded bundle and display-ready inputs."""
    assert market_run.indices.keys() == index_members.members().keys()
    for name, result in market_run.indices.items():
        assert result.bundle.name == name and result.bundle.fetched_at == NOW
        assert tuple(row.constituent for row in result.bundle.rows) == index_members.members()[name]
        assert result.member_count == len(result.tiles) == result.cap_count <= 50
        assert result.cap_currency == "EUR" and result.total_cap == sum(tile.size for tile in result.tiles)
        assert result.tiles[0].share == result.tiles[0].size / result.total_cap * 100
        assert result.periods.keys() == set(PERIODS)
        for kpis in result.periods.values():
            assert kpis.quoted == result.member_count
            assert kpis.winner.percent == Decimal(3) and kpis.loser.percent == Decimal(-2)


def test_reader_bounds_members_and_incomparable_caps_use_equal_tiles(monkeypatch):
    """Bound a longer list and preserve equal areas across different currencies."""
    members = tuple(Constituent(f"Demo {i}", f"SYN{i}") for i in range(51))
    monkeypatch.setattr(index_members, "members", lambda: {"Demo": members})
    assert index_members.FixedIndexReader().read("Demo") == members[:50]
    bundle = IndexBundle("Demo", (
        IndexRow(members[0], market_cap=Decimal(5), currency="EUR"),
        IndexRow(members[1], market_cap=Decimal(8), currency="USD"),
        IndexRow(members[2]),
    ), NOW)
    assert index_tiles(bundle) == tuple(markets.IndexTile(i, Decimal(1), None) for i in range(3))


def test_daily_persists_seven_calendar_days_and_regular_trading_hours(market_run, settings):
    """AC3. Frankfurt's holiday closures and Tokyo's break survive the SQLite round trip."""
    schedules = {venue.key: venue for venue in market_run.sessions}
    assert schedules.keys() == {key for _, key, _ in market_overview.CLOCK}
    week = {DAY + timedelta(days=i) for i in range(7)}
    for venue in schedules.values():
        assert venue.days.keys() == week
    frankfurt = schedules["GER"].days
    assert {day.day for day, session in frankfurt.items() if session is None} == {24, 25, 26, 27}
    session = frankfurt[DAY]
    assert session.opens == datetime.combine(DAY, time(9), BERLIN)
    assert session.closes == datetime.combine(DAY, time(17, 30), BERLIN)
    assert session.break_start is session.break_end is None
    tokyo = schedules["JPX"].days[DAY + timedelta(days=1)]
    assert tokyo.break_start.time() == time(11, 30) and tokyo.break_end.time() == time(12, 30)
    with closing(store.open_store(settings.db_path)) as db:
        live = store.get_result(db, "live", "", "sessions", tuple[markets.VenueSessions, ...])
        live_schedules = {venue.key: venue for venue in live.payload}
        assert live_schedules["NMS"].days[DAY - timedelta(days=1)].opens.time() == time(9, 30)
        assert live_schedules["FRA"].days[DAY].closes.time() == time(22)


def test_missing_calendar_dates_remain_unknown():
    """A missing calendar or an out-of-range date cannot imply a holiday."""
    ger = market_overview.market_calendars(DAY)["GER"]
    schedules = markets._venue_sessions(DAY, {"GER": replace(ger, last_day=DAY)})
    assert next(venue.days.keys() for venue in schedules if venue.key == "GER") == {DAY}
    assert next(venue.days for venue in schedules if venue.key == "JPX") == {}


def test_daily_keeps_the_release_window_and_the_next_two_rate_decisions(market_run):
    """#312, #416: keep both calendar bounds and the next two rate decisions, dropping the third."""
    assert market_run.yahoo_events_available and market_run.events == KEPT_EVENTS
    assert [(event.key, event.when.date()) for event in market_run.events] == [
        ("us_pce", date(2026, 12, 16)), ("us_cpi", date(2026, 12, 24)), ("de_zew", date(2027, 1, 20)),
        ("ecb_rate", date(2027, 2, 21)), ("ecb_rate", date(2027, 3, 23)),
    ]


def test_views_of_a_stored_run_show_recent_releases_and_the_next_decisions(
    settings, index_provider, monkeypatch,
):
    """#312 AC1-AC3: run with the official list and synthetic Yahoo events, then open the page."""
    now = datetime(2026, 11, 17, 6, 0, tzinfo=BERLIN)
    yahoo = (
        EconomicEvent("de_zew", now - timedelta(days=8), actual=Decimal("1.5")),
        EconomicEvent("de_cpi", now - timedelta(days=3), actual=Decimal("2.5")),
        EconomicEvent("ez_gdp", now + timedelta(hours=1)),
    )
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_yahoo_events", lambda start, end: yahoo)
    # This run lies before the dates of the synthetic ECB answer, which would all count as future.
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))
    assert daily.run_daily(settings, step="markets", clock=lambda: now).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload

    def page(at, part):
        """Return name and day of each entry the page shows at ``at``, per column."""
        return [[(entry["name"], entry["when"][3:9]) for entry in column[part]]
                for column in markets_view(bundle, "heute", at)["events"]["columns"]]

    zew, cpi = yahoo[:2]
    assert zew not in bundle.events and cpi in bundle.events
    assert page(now, "upcoming") == [
        [("US-PCE-Inflation", "25.11."), ("US-Arbeitsmarktbericht", "04.12."),
         ("Fed-Zinsentscheid", "09.12."), ("US-Inflation (CPI)", "10.12.")],
        [("BIP Eurozone (Schnellschätzung)", "17.11."), ("EZB-Zinsentscheid", "17.12.")],
    ]
    assert page(now, "released") == [[], [("Inflation Deutschland (vorläufig)", "14.11.")]]
    assert page(now + timedelta(hours=2), "upcoming")[1] == [("EZB-Zinsentscheid", "17.12.")]


def test_following_rate_decision_survives_after_next_one_passes(
    settings, index_provider, monkeypatch,
):
    """#416: keep the second decision per key so the views stay populated after the first passes."""
    run_at = datetime(2026, 12, 17, 6, 0, tzinfo=BERLIN)
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    # Return one past Yahoo event so the run stays "ok" (otherwise yahoo_available is False).
    monkeypatch.setattr(
        economic_calendar, "load_yahoo_events",
        lambda start, end: (EconomicEvent("de_cpi", run_at - timedelta(days=3), actual=Decimal("2.5")),),
    )
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))
    assert daily.run_daily(settings, step="markets", clock=lambda: run_at).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload

    def rates(at, column_index):
        """Return (name, DD.MM.) pairs for rate decisions shown in ``column_index`` at ``at``."""
        column = markets_view(bundle, "heute", at)["events"]["columns"][column_index]["upcoming"]
        return [(entry["name"], entry["when"][3:9]) for entry in column if entry["rate"]]

    # Before the 14:15 ECB decision, only the next decision per key is shown.
    assert rates(run_at, 0) == [("Fed-Zinsentscheid", "27.01.")]
    assert rates(run_at, 1) == [("EZB-Zinsentscheid", "17.12.")]
    # After the ECB decision passes at 14:15, the following one (04.02.) is still in the snapshot.
    assert rates(datetime(2026, 12, 17, 15, 0, tzinfo=BERLIN), 1) == [("EZB-Zinsentscheid", "04.02.")]
    # Same for the Fed after 27.01. passes.
    assert rates(datetime(2027, 1, 28, 6, 0, tzinfo=BERLIN), 0) == [("Fed-Zinsentscheid", "17.03.")]


def test_demo_markets_is_complete_and_round_trips_without_providers(monkeypatch):
    """AC4. The demo payload uses the same codec and every market group."""
    for module, name in ((market_overview, "load_quotes"), (economic_calendar, "load_events"),
                         (IndexMarketData, "fetch")):
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError("Unexpected provider call")))
    bundle = markets.demo_markets()
    restored = decode(markets.MarketBundle, encode(bundle))
    assert restored == bundle
    assert bundle.groups.keys() == GROUPS.keys()
    for name, group in bundle.groups.items():
        assert tuple(entry.quote.item for entry in group.entries) == GROUPS[name]
        assert all(entry.quote.price is not None and entry.year_curve for entry in group.entries)
        for entry in group.entries:
            quote = entry.quote
            dates = [point[0] for point in quote.closes]
            assert dates == sorted(dates) and len(set(dates)) == len(dates)
            assert quote.starts["Jahr"] < quote.starts["Monat"] < quote.starts["Woche"] < quote.starts["Heute"]
            assert quote.starts["Heute"] < quote.current_date == dates[-1]
            assert entry.year_curve[0][0] == quote.starts["Jahr"]
            assert entry.year_curve[-1] == (quote.current_date, quote.price)
            assert len(entry.year_curve) == 5
        assert group.breadth["Jahr"].quoted == len(group.entries)
    assert bundle.indices.keys() == index_members.members().keys()
    assert all(index.bundle.rows and index.tiles for index in bundle.indices.values())
    assert bundle.events and not bundle.yahoo_events_available
    assert bundle == markets.demo_markets()
    assert [reading.indicator_id for reading in bundle.sentiment] == list(CATALOG)
    assert all(reading.value is not None for reading in bundle.sentiment)
    assert {evaluate_status(reading, bundle.fetched_at) for reading in bundle.sentiment} == {
        ReadingStatus.FRESH, ReadingStatus.MANUAL_FALLBACK,
    }


def test_market_write_failure_keeps_previous_bundle(settings, index_provider, monkeypatch):
    """Retain the previous market result if saving a newer result raises."""
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_events", lambda day: (EVENTS, True))
    run = partial(daily.run_daily, settings, step="markets")
    assert run(clock=lambda: NOW).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        previous = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        previous_sources = store.get_result(db, "markets", "", "source_times", dict[str, datetime | None])
        assert previous.payload.groups["Weltindizes"].entries[0].quote.reasons == {
            "Woche": "period_unavailable", "Monat": "period_unavailable",
        }

    write = store.upsert_result

    def fail_after_write(db, result):
        """Inject a failure within the same transaction after the write."""
        write(db, result)
        if result.name == "source_times":
            raise sqlite3.OperationalError("synthetic write failure")

    monkeypatch.setattr(store, "upsert_result", fail_after_write)
    failed = run(clock=lambda: NOW + timedelta(days=1))
    assert failed.status == "failed" and failed.error == "Der Marktstand konnte nicht gespeichert werden."
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_result(db, "markets", "", "bundle", markets.MarketBundle) == previous
        assert store.get_result(db, "markets", "", "source_times", dict[str, datetime | None]) == previous_sources


def test_missing_yahoo_events_preserve_the_official_dates(settings, index_provider, monkeypatch):
    """Keep the supplied official events even when the Yahoo calendar is unavailable."""
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_events", lambda day: (EVENTS, False))
    run = daily.run_daily(settings, step="markets", clock=lambda: NOW)
    assert run.status == "partial" and run.error == markets.PARTIAL_MESSAGE
    with closing(store.open_store(settings.db_path)) as db:
        result = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        assert result.payload.events == KEPT_EVENTS
        assert not result.payload.yahoo_events_available


@pytest.fixture
def plain_markets(index_provider, monkeypatch):
    """Serve complete quotes and events, so that only the sentiment sources can fail."""
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_events", lambda day: (EVENTS, True))


def test_daily_stores_and_exports_all_sentiment_indicators(settings, plain_markets, monkeypatch, tmp_path):
    """AC1. The configured sources reach the exported snapshot with exact values and dates."""
    path = tmp_path / "sentiment.json"
    path.write_text(json.dumps([manual_entry("fear_and_greed", "22"), manual_entry("vdax_new", "19.80")]))
    http = FakeFeeds()
    monkeypatch.setattr(requests, "get", http)
    configured = replace(settings, fred_series=BOTH, manual_sentiment_path=path)
    assert daily.run_daily(configured, step="markets", clock=lambda: NOW).status == "ok"
    assert http.calls == ["VIXCLS", "BAMLH0A0HYM2", "ECB"]

    manifest = export.export_from_path(settings.db_path, tmp_path / "snapshot")
    assert manifest["snapshot_schema"] == export.SNAPSHOT_SCHEMA
    with closing(_read_gz_sqlite(tmp_path / "snapshot" / manifest["files"]["core"]["object"])) as core:
        core.row_factory = sqlite3.Row
        exported = store.get_result(core, "markets", "", "bundle", markets.MarketBundle).payload.sentiment
    assert [(r.indicator_id, str(r.value), r.as_of.isoformat(), r.retrieval) for r in exported] == [
        ("fear_and_greed", "22", "2026-12-23", RetrievalKind.MANUAL),
        ("vix", "18.450", "2026-12-22", RetrievalKind.OFFICIAL_CSV),
        ("vdax_new", "19.80", "2026-12-23", RetrievalKind.MANUAL),
        ("high_yield_spread", "3.05", "2026-12-22", RetrievalKind.OFFICIAL_CSV),
        ("ciss_euro", "0.0147", "2026-12-18", RetrievalKind.OFFICIAL_CSV),
        ("ciss_us", "0.0205", "2026-12-18", RetrievalKind.OFFICIAL_CSV),
    ]
    assert all(reading.fetched_at == NOW for reading in exported)
    # A feed reading is attributed by the catalog, a manual one also by its own source.
    assert [reading.source_url for reading in exported] == [
        "https://example.invalid/index", None, "https://example.invalid/index", None, None, None,
    ]
    assert all(CATALOG[reading.indicator_id].citation for reading in exported)


def test_failed_feed_is_partial_but_keeps_the_market_view(settings, plain_markets, tmp_path):
    """A retained reading keeps its source time in the bundle and the manifest (#580)."""
    with closing(store.open_store(settings.db_path)) as db:
        def refresh(now, feeds):
            """Refresh with all four quotes available and the supplied synthetic feeds."""
            return markets.refresh_markets(
                db, now, clock=lambda: now, fred_series=BOTH, http_get=feeds,
                quote_fetch=lambda symbols: _asset_quote_rows(now),
            )

        assert refresh(NOW, FakeFeeds())
        later = NOW + timedelta(days=1)
        assert not refresh(later, FakeFeeds({"VIXCLS": requests.Timeout("synthetic")}))
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert bundle.fetched_at == later and bundle.groups["Weltindizes"].entries[0].status == "ok"
    vix = bundle.sentiment[1]
    assert (vix.value, vix.as_of, vix.fetched_at, vix.reason) == (
        Decimal("18.450"), date(2026, 12, 22), NOW, "fred_unavailable",
    )
    manifest = export.export_from_path(settings.db_path, tmp_path / "snapshot")
    assert manifest["source_times"]["markets"] == {
        "oldest_at": NOW.isoformat(), "newest_at": later.isoformat(),
        "known_count": 2, "total_count": 2, "as_of": later.date().isoformat(),
    }


def test_disabled_sentiment_asks_only_the_ecb_and_stays_complete(settings, plain_markets, monkeypatch):
    """AC5. Without configuration only the ECB is asked and every other indicator has a reason."""
    http = FakeFeeds()
    monkeypatch.setattr(requests, "get", http)
    assert daily.run_daily(settings, step="markets", clock=lambda: NOW).status == "ok"
    assert http.calls == ["ECB"]
    with closing(store.open_store(settings.db_path)) as db:
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert [reading.indicator_id for reading in bundle.sentiment] == list(CATALOG)
    assert {(r.value, r.reason) for r in bundle.sentiment[:4]} == {(None, "feed_unapproved_no_manual")}
    assert [str(r.value) for r in bundle.sentiment[4:]] == ["0.0147", "0.0205"]


def test_failed_ecb_request_is_partial_but_keeps_the_market_view(settings, plain_markets, monkeypatch):
    """#412 AC3: the outage marks the run incomplete; the quotes are stored all the same."""
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": requests.Timeout("synthetic")}))
    run = daily.run_daily(settings, step="markets", clock=lambda: NOW)
    assert run.status == "partial" and run.error == markets.PARTIAL_MESSAGE
    with closing(store.open_store(settings.db_path)) as db:
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert [r.reason for r in bundle.sentiment[4:]] == ["ecb_unavailable"] * 2


def test_bundle_of_the_previous_schema_has_no_sentiment():
    """AC3. The field may be missing, and unusual decimals survive the round trip as text."""
    bundle = markets.demo_markets()
    encoded = encode(bundle)
    previous = {key: value for key, value in encoded.items() if key != "sentiment"}
    assert decode(markets.MarketBundle, previous) == replace(bundle, sentiment=())
    for text in ("18.450", "0.10", "1E+2", "-0.00"):
        exact = replace(bundle, sentiment=(replace(bundle.sentiment[0], value=Decimal(text)),))
        restored = decode(markets.MarketBundle, json.loads(json.dumps(encode(exact))))
        assert str(restored.sentiment[0].value) == text


@pytest.fixture
def sentiment_snapshot(plain_markets, tmp_path) -> Path:
    """Run the Pi market step twice and export the result as a snapshot.

    The second run is four days later. The HY spread feed fails then, the VIX is renewed,
    Fear & Greed comes from the manual file and nothing names the VDAX-NEW.

    :return: directory of the exported snapshot
    """
    manual = tmp_path / "sentiment.json"
    database = tmp_path / "master.sqlite"
    later_feeds = {
        "VIXCLS": b"observation_date,VIXCLS\n2026-12-23,19.25\n",
        "BAMLH0A0HYM2": requests.Timeout("synthetic"),
    }
    # The web app rejects a snapshot without a depot, which this run does not build.
    depot = SnapshotCoordinator(SnapshotSource.from_demo()).load()
    with closing(store.open_store(database)) as db:
        with db:
            store.upsert_result(db, store.Result("depot", "", "bundle", DAY, depot))
        refresh = partial(markets.refresh_markets, db, fred_series=BOTH, manual_sentiment_path=manual)
        for now, as_of, feeds, complete in (
            (NOW, "2026-12-23", {}, True),
            (NOW + timedelta(days=4), "2026-12-24", later_feeds, False),
        ):
            manual.write_text(json.dumps([
                manual_entry("fear_and_greed", "22", as_of, label="Extreme Fear"),
            ]))
            assert refresh(now, http_get=FakeFeeds(feeds)) is complete
    export.export_from_path(database, tmp_path / "snapshot")
    return tmp_path / "snapshot"


def test_refresh_markets_keeps_run_start_when_clock_passes_close(settings, monkeypatch, tmp_path):
    """AC5: the run start decides sessions and fetched_at while the clock timestamps quotes."""
    started = datetime(2026, 12, 23, 16, 29, 50, tzinfo=UTC)  # 17:29:50 CET, Xetra closes at 17:30
    observed = datetime(2026, 12, 23, 16, 29, 55, tzinfo=UTC)
    retrieved = datetime(2026, 12, 23, 16, 30, 5, tzinfo=UTC)  # 17:30:05 CET
    calendars = market_overview.market_calendars(DAY)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")

    class _Ticker:
        def __init__(self, inner):
            self.inner = inner

        def history(self, **kwargs):
            return self.inner.history(**kwargs)

        def get_history_metadata(self):
            return {**self.inner.get_history_metadata(), "regularMarketTime": observed}

    captured = {}

    class _StubIndexMarket(IndexMarketData):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured["clock"] = self._clock

        def fetch(self, member, now, cals):
            captured["now"] = now
            return IndexRow(member, None, Decimal(100), "EUR")

    monkeypatch.setattr(markets, "IndexMarketData", _StubIndexMarket)
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    def clock():
        return retrieved

    with closing(store.open_store(tmp_path / "markets.sqlite")) as db:
        markets.refresh_markets(db, started, ticker_factory=lambda s: _Ticker(yahoo.factory(s)),
                                clock=clock, fred_series=BOTH)
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert bundle.fetched_at == started
    assert captured["clock"] is clock and captured["now"] == started
    dax = bundle.groups["Weltindizes"].entries[0].quote
    assert dax.item.name == "DAX" and dax.market_open is True and dax.price == Decimal("111.11")
    assert all(dax.percent(period) is not None for period in PERIODS)


class _OverrideBarsTicker:
    """Wrap a fake ticker with explicit daily bar closes for targeted dates."""

    def __init__(self, inner, overrides):
        self.inner, self.overrides = inner, overrides

    def history(self, **kwargs):
        frame = self.inner.history(**kwargs).copy()
        for index in frame.index:
            override = self.overrides.get(index.date())
            if override is not None:
                frame.loc[index, "Close"] = override
        return frame

    def get_history_metadata(self):
        return self.inner.get_history_metadata()


def _asset_quote_row(item, price, observed: datetime, previous_close=...):
    """Build a synthetic v7 quote row for a MarketSymbol."""
    row = {
        "symbol": item.symbol,
        "exchange": item.exchange,
        "currency": item.currency,
        "exchangeTimezoneName": item.timezone,
        "regularMarketPrice": price,
        "regularMarketTime": int(observed.timestamp()),
    }
    if previous_close is not ...:
        row["regularMarketPreviousClose"] = previous_close
    return row


def _asset_quote_rows(observed: datetime):
    """Build a complete batch of synthetic v7 quotes."""
    return {item.symbol: _asset_quote_row(item, 80, observed, 82) for item in market_overview.ASSETS}


def test_refresh_markets_uses_previous_close_for_assets_and_leaves_others_unchanged(
    settings, index_provider, monkeypatch, tmp_path,
):
    """#528 AC1, AC5: one batched v7 request for the four ASSETS; calendars and STOXX stay unchanged."""
    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    day = started.date()
    observed = datetime(2026, 10, 28, 18, 0, 5, tzinfo=UTC)
    retrieved = datetime(2026, 10, 28, 18, 0, 10, tzinfo=UTC)
    calendars = market_overview.market_calendars(day)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    bars = {date(2026, 10, 21): 64.0, date(2026, 10, 27): 84.0, date(2026, 10, 28): 80.5}
    asset_symbols = tuple(item.symbol for item in market_overview.ASSETS)
    stoxx = next(item for item in market_overview.WORLD_INDICES if item.symbol == "^STOXX")
    dax = next(item for item in market_overview.WORLD_INDICES if item.symbol == "^GDAXI")
    calls = []
    clock_calls = 0

    def clock():
        nonlocal clock_calls
        clock_calls += 1
        return retrieved if calls else started

    def quote_fetch(symbols):
        calls.append(symbols)
        rows = {
            item.symbol: _asset_quote_row(item, 80, observed, 82)
            for item in market_overview.ASSETS
        }
        # Other markets carry a conflicting previous close that must be ignored.
        rows[stoxx.symbol] = _asset_quote_row(stoxx, 999, observed, 1)
        rows[dax.symbol] = _asset_quote_row(dax, 999, observed, 1)
        return rows

    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))
    with closing(store.open_store(tmp_path / "markets.sqlite")) as db:
        ok = markets.refresh_markets(
            db, started,
            ticker_factory=lambda s: _OverrideBarsTicker(yahoo.factory(s), bars) if s in asset_symbols
            else yahoo.factory(s),
            clock=clock,
            quote_fetch=quote_fetch,
        )
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert ok is True
    assert calls == [asset_symbols]
    assert clock_calls >= 1
    for entry in bundle.groups[market_overview.ASSETS_GROUP].entries:
        assert entry.status == "ok" and entry.reason is None
        assert entry.quote.price == Decimal("80")
        assert round(entry.quote.percent("Heute"), 2) == Decimal("-2.44")
        assert entry.quote.percent("Woche") == Decimal("25")
        assert "Heute" not in entry.quote.starts and not entry.quote.reasons
    # STOXX and DAX keep their daily-bar calculation.
    expected_today = (
        (Decimal(str(close_of(date(2026, 10, 28)))) - Decimal(str(close_of(date(2026, 10, 27)))))
        / Decimal(str(close_of(date(2026, 10, 27)))) * 100
    )
    world = {entry.quote.item.symbol: entry.quote for entry in bundle.groups["Weltindizes"].entries}
    assert world[stoxx.symbol].percent("Heute") == expected_today
    assert world[dax.symbol].percent("Heute") == expected_today


@pytest.mark.parametrize(
    ("bad_prev", "quote_day", "expected_price"),
    [
        (..., date(2026, 10, 28), Decimal("80")),
        (0, date(2026, 10, 28), Decimal("80")),
        (True, date(2026, 10, 28), Decimal("80")),
        (float("nan"), date(2026, 10, 28), Decimal("80")),
        ("82", date(2026, 10, 28), Decimal("80")),
        (82, date(2026, 10, 27), Decimal("80.5")),
    ],
)
def test_refresh_markets_rejects_unusable_asset_previous_close(
    index_provider, monkeypatch, tmp_path, bad_prev, quote_day, expected_price,
):
    """Unusable asset quotes leave the previous price source time in place (#528, #580)."""
    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    day = started.date()
    observed = datetime.combine(quote_day, time(12, 0), UTC)
    calendars = market_overview.market_calendars(day)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    bars = {date(2026, 10, 21): 64.0, date(2026, 10, 27): 84.0, date(2026, 10, 28): 80.5}
    asset_symbols = {item.symbol for item in market_overview.ASSETS}
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))
    with closing(store.open_store(tmp_path / "markets.sqlite")) as db:
        previous = started - timedelta(days=1)
        with db:
            store.upsert_result(db, store.Result(
                "markets", "", "bundle", previous.date(), replace(markets.demo_markets(), fetched_at=previous),
            ))
        ok = markets.refresh_markets(
            db, started,
            ticker_factory=lambda s: _OverrideBarsTicker(yahoo.factory(s), bars) if s in asset_symbols
            else yahoo.factory(s),
            clock=lambda: started + timedelta(seconds=10),
            quote_fetch=lambda symbols: {
                item.symbol: _asset_quote_row(item, 80, observed, bad_prev)
                for item in market_overview.ASSETS
            },
        )
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
        sources = store.get_result(db, "markets", "", "source_times", dict[str, datetime | None])
        assert sources.payload["quotes"] == previous
    assert ok is True
    for entry in bundle.groups[market_overview.ASSETS_GROUP].entries:
        assert entry.status == "ok" and entry.quote.price == expected_price
        assert entry.quote.percent("Heute") is None
        assert entry.quote.reasons["Heute"] == "missing_reference_close"


@pytest.mark.parametrize("mode", ["empty", "raise", "malformed", "partial"])
def test_refresh_markets_failed_quote_request_still_stores_bundle(
    monkeypatch, tmp_path, mode,
):
    """An incomplete v7 batch leaves prices usable and preserves their source time (#528, #580)."""
    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    calendars = market_overview.market_calendars(started.date())
    yahoo = FakeYahoo(calendars, lambda: started)
    assets = market_overview.ASSETS
    for item in assets:
        yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                  frame_exchange="GER")
    monkeypatch.setattr(markets, "_GROUPS", {market_overview.ASSETS_GROUP: assets})
    monkeypatch.setattr(index_members, "members", lambda: {})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    def quote_fetch(symbols):
        """Return a batch with missing quotes or simulate a transport failure."""
        if mode == "raise":
            raise RuntimeError("synthetic quote error")
        if mode == "malformed":
            return None
        if mode == "partial":
            return {symbols[0]: _asset_quote_rows(started)[symbols[0]]}
        return {}

    database = tmp_path / "markets.sqlite"
    with closing(store.open_store(database)) as db:
        def refresh(now, fetch):
            """Run the market step with a supplied v7 outcome."""
            assert markets.refresh_markets(
                db, now, ticker_factory=yahoo.factory, clock=lambda: now, quote_fetch=fetch,
            ) is True

        refresh(started, quote_fetch)
        sources = store.get_result(db, "markets", "", "source_times", dict[str, datetime | None])
        assert sources.payload["quotes"] is None
        previous = started + timedelta(minutes=5)
        refresh(previous, lambda symbols: _asset_quote_rows(previous))
        refresh(started + timedelta(minutes=10), quote_fetch)
        latest = started + timedelta(minutes=15)
        refresh(latest, quote_fetch)
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    entries = bundle.groups[market_overview.ASSETS_GROUP].entries
    assert len(entries) == 4
    for entry in entries[1:] if mode == "partial" else entries:
        assert entry.status == "ok" and entry.quote.price is not None
        assert entry.quote.percent("Heute") is None
        assert entry.quote.reasons["Heute"] == "missing_reference_close"
    assert bundle.fetched_at == latest
    manifest = export.export_from_path(database, tmp_path / "snapshot")
    assert manifest["source_times"]["markets"] == {
        "oldest_at": previous.isoformat(), "newest_at": bundle.fetched_at.isoformat(),
        "known_count": 2, "total_count": 2, "as_of": started.date().isoformat(),
    }


@pytest.mark.parametrize(("payload", "expected"), [
    ("{", None),
    ('"invalid"', None),
    ("{}", None),
    (json.dumps({"bundle_fetched_at": NOW.isoformat(), "quotes": NOW.replace(tzinfo=None).isoformat()}), None),
    (json.dumps({"bundle_fetched_at": NOW.isoformat(), "quotes": NOW.isoformat(), "sentiment": "invalid"}), NOW),
])
def test_refresh_markets_recovers_from_invalid_source_metadata(settings, plain_markets, payload, expected):
    """An incomplete refresh can replace malformed metadata without inventing a price time."""
    with closing(store.open_store(settings.db_path)) as db:
        assert markets.refresh_markets(db, NOW, clock=lambda: NOW, http_get=FakeFeeds())
        with db:
            db.execute("UPDATE results SET payload = ? WHERE scope = 'markets' AND name = 'source_times'",
                       (payload,))
        later = NOW + timedelta(days=1)
        assert markets.refresh_markets(db, later, clock=lambda: later, http_get=FakeFeeds())
        sources = store.get_result(db, "markets", "", "source_times", dict[str, datetime | None])
        assert sources.payload["bundle_fetched_at"] == later
        assert sources.payload["quotes"] == expected


def _market_key(item):
    """Build the stored-close ListingKey for one MarketSymbol."""
    from portfolio_dashboard.models import QuoteUnit

    return (item.exchange, item.symbol, QuoteUnit(item.currency, Decimal(1)))


def _seed_closes(db, day, closes):
    """Persist synthetic stored closes directly in ``live/closes``."""
    with db:
        store.upsert_result(db, store.Result("live", "", "closes", day, closes))


def _make_member_ticker_factory(yahoo, member_symbol, info_calls, bar_overrides=None):
    """Wrap a FakeYahoo factory so one index member also answers get_info()."""

    class _Ticker:
        def __init__(self, symbol):
            self.symbol = symbol
            self.inner = yahoo.factory(symbol)

        def get_info(self):
            info_calls.append(self.symbol)
            return {
                "symbol": self.symbol,
                "exchange": "GER",
                "currency": "EUR",
                "quoteType": "EQUITY",
                "exchangeTimezoneName": "Europe/Berlin",
                "marketCap": 12_000_000_000,
            }

        def history(self, **kwargs):
            frame = self.inner.history(**kwargs).copy()
            if bar_overrides and self.symbol in bar_overrides:
                for index in frame.index:
                    override = bar_overrides[self.symbol].get(index.date())
                    if override is not None:
                        frame.loc[index, "Close"] = override
            return frame

        def get_history_metadata(self):
            return self.inner.get_history_metadata()

    return _Ticker


def test_refresh_markets_completes_etf_and_member_and_logs_counts(monkeypatch, tmp_path, caplog):
    """#530 AC1, AC2, AC6: restore ETF and index member closes and log one count-only warning."""
    from portfolio_dashboard.backend import live_data
    from portfolio_dashboard.models import QuoteUnit

    started = datetime(2026, 10, 28, 9, 40, tzinfo=BERLIN)
    day = started.date()
    oct_26, oct_27 = date(2026, 10, 26), date(2026, 10, 27)
    etf = market_overview.EUROPE_SECTORS[0]
    member = Constituent("Synthetische Index AG", "SYN.DE")
    calendars = market_overview.market_calendars(day)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            overrides = {"quote": 104.04} if item.symbol == etf.symbol else {}
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER", **overrides)
    yahoo.add(member.symbol, "GER", "EUR", quote=104.04)
    yahoo.empty_closes.add(oct_27)

    etf_key = _market_key(etf)
    member_key = ("GER", member.symbol, QuoteUnit("EUR", Decimal(1)))
    info_calls = []
    factory = _make_member_ticker_factory(
        yahoo,
        member.symbol,
        info_calls,
        {etf.symbol: {oct_26: 100.0}, member.symbol: {oct_26: 100.0}},
    )
    monkeypatch.setattr(index_members, "members", lambda: {"Demo": (member,)})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    database = tmp_path / "markets.sqlite"
    previous = started - timedelta(days=1)
    with closing(store.open_store(database)) as db:
        with db:
            store.upsert_result(db, store.Result(
                "markets", "", "bundle", previous.date(), replace(markets.demo_markets(), fetched_at=previous),
            ))
        _seed_closes(db, oct_27, {
            etf_key: {oct_26: Decimal("100"), oct_27: Decimal("102")},
            member_key: {oct_26: Decimal("100"), oct_27: Decimal("102")},
        })
        with caplog.at_level("WARNING", logger=markets.__name__):
            markets.refresh_markets(db, started, ticker_factory=factory, clock=lambda: started,
                                    quote_fetch=lambda symbols: _asset_quote_rows(started))
        bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
        stored = live_data.load_daily_closes(db)

    etf_entry = next(
        e for e in bundle.groups["Branchen Europa"].entries if e.quote.item.symbol == etf.symbol
    )
    assert etf_entry.quote.percent("Heute") == Decimal("2")
    assert etf_entry.quote.start("Heute") == oct_27
    demo = bundle.indices["Demo"]
    assert demo.bundle.rows[0].percent("Heute") == Decimal("2")
    assert demo.periods["Heute"].quoted == 1
    assert stored[etf_key][oct_27] == Decimal("102")
    assert stored[member_key][oct_27] == Decimal("102")
    warnings = [r.getMessage() for r in caplog.records if r.name == markets.__name__]
    assert warnings == ["Gespeicherte Schlusskurse ergänzt · Titel=2 · Tage=2"]
    manifest = export.export_from_path(database, tmp_path / "snapshot")
    assert manifest["source_times"]["markets"]["oldest_at"] == previous.astimezone(UTC).isoformat()


def test_refresh_markets_and_depot_watchlist_share_store(monkeypatch, tmp_path):
    """#530 AC3: depot-watchlist listing A, markets ETF B and member C all survive both steps."""
    from portfolio_dashboard.backend import live_data
    from portfolio_dashboard.models import (
        Instrument,
        InstrumentType,
        ProviderMapping,
        QuoteUnit,
    )

    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    day = started.date()
    oct_27 = date(2026, 10, 27)
    eur = QuoteUnit("EUR", Decimal(1))
    depot_a = Instrument(
        InstrumentType.STOCK,
        instrument_id="synthetic-a",
        trading_venue="GER",
        quote_unit=eur,
        provider_mapping=ProviderMapping("yfinance", "AAA.DE"),
    )
    key_a = ("GER", "AAA.DE", eur)
    etf_b = market_overview.EUROPE_SECTORS[0]
    key_b = _market_key(etf_b)
    member_c = Constituent("Synthetische C AG", "CCC.DE")
    key_c = ("GER", member_c.symbol, eur)

    calendars = market_overview.market_calendars(day)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    yahoo.add(member_c.symbol, "GER", "EUR")
    factory = _make_member_ticker_factory(yahoo, member_c.symbol, [])
    monkeypatch.setattr(index_members, "members", lambda: {"Demo": (member_c,)})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    with closing(store.open_store(tmp_path / "shared.sqlite")) as db:
        _seed_closes(db, oct_27, {key_a: {oct_27: Decimal("50")}})
        markets.refresh_markets(db, started, ticker_factory=factory, clock=lambda: started)
        after_markets = live_data.load_daily_closes(db)
        assert {key_a, key_b, key_c} <= after_markets.keys()
        # A subsequent depot-watchlist save for A preserves B and C.
        with db:
            live_data.save_daily_closes(db, day, {})
        after_daily = live_data.load_daily_closes(db)
        assert {key_a, key_b, key_c} <= after_daily.keys()
        # Verify A is also kept when a fresh history for A replaces only A.
        from portfolio_dashboard.market_data import (
            AdjustmentBasis,
            HistoryPoint,
            PriceHistory,
            Provenance,
            ValuationSource,
            ValueStatus,
        )

        fresh_a = PriceHistory(
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.PROVIDER, started, None, "yfinance"),
            eur,
            "Europe/Berlin",
            AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            (HistoryPoint(oct_27, Decimal("55"), Decimal(0)),),
        )
        with db:
            live_data.save_daily_closes(db, day, {depot_a: fresh_a})
        after_replace_a = live_data.load_daily_closes(db)
        assert after_replace_a[key_a] == {oct_27: Decimal("55")}
        assert after_replace_a[key_b] == after_markets[key_b]
        assert after_replace_a[key_c] == after_markets[key_c]


def test_refresh_markets_excludes_assets_and_daily_bar_indices(monkeypatch, tmp_path):
    """#530 AC4: ASSETS and DAILY_BAR_INDICES are neither stored nor completed from manual entries."""
    from portfolio_dashboard.backend import live_data

    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    day = started.date()
    oct_26, oct_27 = date(2026, 10, 26), date(2026, 10, 27)
    calendars = market_overview.market_calendars(day)
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    excluded_items = (
        *market_overview.ASSETS,
        *(i for i in market_overview.WORLD_INDICES if i.symbol in market_overview.DAILY_BAR_INDICES),
    )
    excluded_keys = {_market_key(item) for item in excluded_items}
    monkeypatch.setattr(index_members, "members", lambda: {})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    # Clean run stores no excluded keys.
    with closing(store.open_store(tmp_path / "clean.sqlite")) as db:
        markets.refresh_markets(db, started, ticker_factory=yahoo.factory, clock=lambda: started)
        clean_stored = live_data.load_daily_closes(db)
        clean_bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload
    assert clean_stored.keys().isdisjoint(excluded_keys)
    # Non-EXCHANGES market symbols (e.g. ^GSPC with exchange SNP, calendar NYQ) are stored.
    sp500 = next(item for item in market_overview.WORLD_INDICES if item.symbol == "^GSPC")
    assert _market_key(sp500) in clean_stored

    # Manual stored closes on excluded keys change no value (even with missing Oct 27 bar).
    yahoo_gap = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo_gap.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                          frame_exchange=item.calendar or "GER")
    yahoo_gap.empty_closes.add(oct_27)
    with closing(store.open_store(tmp_path / "seeded.sqlite")) as db:
        _seed_closes(db, oct_27, {
            key: {oct_26: Decimal(str(close_of(oct_26))), oct_27: Decimal("999.99")}
            for key in excluded_keys
        })
        markets.refresh_markets(db, started, ticker_factory=yahoo_gap.factory, clock=lambda: started)
        seeded_bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload

    with closing(store.open_store(tmp_path / "unseeded.sqlite")) as db:
        markets.refresh_markets(db, started, ticker_factory=yahoo_gap.factory, clock=lambda: started)
        unseeded_bundle = store.get_result(db, "markets", "", "bundle", markets.MarketBundle).payload

    for group_name in (market_overview.ASSETS_GROUP, "Weltindizes"):
        seeded_by_sym = {e.quote.item.symbol: e.quote for e in seeded_bundle.groups[group_name].entries}
        unseeded_by_sym = {e.quote.item.symbol: e.quote for e in unseeded_bundle.groups[group_name].entries}
        for item in excluded_items:
            if item.symbol in seeded_by_sym:
                assert seeded_by_sym[item.symbol] == unseeded_by_sym[item.symbol]
                assert Decimal("999.99") not in dict(seeded_by_sym[item.symbol].closes).values()
    assert clean_bundle.groups[market_overview.ASSETS_GROUP].entries


def test_refresh_markets_does_not_add_price_requests(monkeypatch, tmp_path):
    """#530 AC5: stored closes add zero history, quote, info, or batched quote requests."""
    from portfolio_dashboard.models import QuoteUnit

    started = datetime(2026, 10, 28, 9, 40, tzinfo=BERLIN)
    oct_26, oct_27 = date(2026, 10, 26), date(2026, 10, 27)
    etf = market_overview.EUROPE_SECTORS[0]
    member = Constituent("Synthetische Index AG", "SYN.DE")
    calendars = market_overview.market_calendars(started.date())
    monkeypatch.setattr(index_members, "members", lambda: {"Demo": (member,)})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    def run_once(db_path, seed):
        yahoo = FakeYahoo(calendars, lambda: started)
        for symbols in GROUPS.values():
            for item in symbols:
                yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                          frame_exchange=item.calendar or "GER")
        yahoo.add(member.symbol, "GER", "EUR")
        yahoo.empty_closes.add(oct_27)
        info_calls, quote_batches = [], []
        factory = _make_member_ticker_factory(yahoo, member.symbol, info_calls)

        def quote_fetch(symbols):
            quote_batches.append(symbols)
            return {}

        with closing(store.open_store(db_path)) as db:
            if seed:
                _seed_closes(db, oct_27, {
                    _market_key(etf): {oct_26: Decimal("100"), oct_27: Decimal("102")},
                    ("GER", member.symbol, QuoteUnit("EUR", Decimal(1))): {
                        oct_26: Decimal("100"), oct_27: Decimal("102"),
                    },
                })
            markets.refresh_markets(
                db, started, ticker_factory=factory, clock=lambda: started, quote_fetch=quote_fetch
            )
        return len(yahoo.history_calls_all()), len(
            [c for c in yahoo.calls if c[1] == "quote"]
        ), len(info_calls), len(quote_batches)

    assert run_once(tmp_path / "without.sqlite", False) == run_once(tmp_path / "with.sqlite", True)


def test_refresh_markets_rolls_back_closes_on_bundle_write_failure(monkeypatch, tmp_path):
    """#530: closes share the bundle transaction and roll back on write failure."""
    from portfolio_dashboard.backend import live_data

    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    oct_27 = date(2026, 10, 27)
    calendars = market_overview.market_calendars(started.date())
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    monkeypatch.setattr(index_members, "members", lambda: {})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))
    etf_key = _market_key(market_overview.EUROPE_SECTORS[0])
    previous = {etf_key: {oct_27: Decimal("88")}}
    write = store.upsert_result

    def fail_on_closes(db, result):
        write(db, result)
        if result.name == "closes":
            raise sqlite3.OperationalError("synthetic closes write failure")

    db_path = tmp_path / "rollback.sqlite"
    with closing(store.open_store(db_path)) as db:
        _seed_closes(db, oct_27, previous)
    monkeypatch.setattr(store, "upsert_result", fail_on_closes)
    with closing(store.open_store(db_path)) as db:
        with pytest.raises(sqlite3.OperationalError):
            markets.refresh_markets(db, started, ticker_factory=yahoo.factory, clock=lambda: started)
        assert store.get_result(db, "markets", "", "bundle", markets.MarketBundle) is None
        assert live_data.load_daily_closes(db) == previous


def test_refresh_markets_keeps_usable_history_for_overlapping_member(monkeypatch, tmp_path):
    """A transient member failure preserves closes and the previous price source time (#530, #580)."""
    from portfolio_dashboard.backend import live_data
    from portfolio_dashboard.models import QuoteUnit

    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    oct_27 = date(2026, 10, 27)
    member = Constituent("Synthetische Doppelt AG", "DUP.DE")
    key = ("GER", member.symbol, QuoteUnit("EUR", Decimal(1)))
    calendars = market_overview.market_calendars(started.date())
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    yahoo.add(member.symbol, "GER", "EUR")
    member_history_calls = 0
    base_factory = _make_member_ticker_factory(yahoo, member.symbol, [])

    class _FlakyMemberTicker:
        def __init__(self, symbol):
            self.symbol = symbol
            self.inner = base_factory(symbol)

        def get_info(self):
            return self.inner.get_info()

        def history(self, **kwargs):
            nonlocal member_history_calls
            if self.symbol == member.symbol:
                member_history_calls += 1
                if member_history_calls == 2:
                    raise RuntimeError("transient provider failure")
            return self.inner.history(**kwargs)

        def get_history_metadata(self):
            return self.inner.get_history_metadata()

    monkeypatch.setattr(index_members, "members", lambda: {"A": (member,), "B": (member,)})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    database = tmp_path / "overlap.sqlite"
    previous = started - timedelta(days=1)
    with closing(store.open_store(database)) as db:
        with db:
            store.upsert_result(db, store.Result(
                "markets", "", "bundle", previous.date(), replace(markets.demo_markets(), fetched_at=previous),
            ))
        markets.refresh_markets(db, started, ticker_factory=_FlakyMemberTicker, clock=lambda: started,
                                quote_fetch=lambda symbols: _asset_quote_rows(started))
        stored = live_data.load_daily_closes(db)

    assert member_history_calls == 2
    assert key in stored and oct_27 in stored[key]
    manifest = export.export_from_path(database, tmp_path / "snapshot")
    assert manifest["source_times"]["markets"]["oldest_at"] == previous.isoformat()


def test_refresh_markets_mismatch_overrides_usable_history_for_overlapping_member(monkeypatch, tmp_path):
    """#530: a metadata mismatch for a duplicate member still removes its stored closes."""
    from portfolio_dashboard.backend import live_data
    from portfolio_dashboard.models import QuoteUnit

    started = datetime(2026, 10, 28, 18, 0, tzinfo=UTC)
    oct_27 = date(2026, 10, 27)
    member = Constituent("Synthetische Doppelt AG", "DUP.DE")
    key = ("GER", member.symbol, QuoteUnit("EUR", Decimal(1)))
    calendars = market_overview.market_calendars(started.date())
    yahoo = FakeYahoo(calendars, lambda: started)
    for symbols in GROUPS.values():
        for item in symbols:
            yahoo.add(item.symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone,
                      frame_exchange=item.calendar or "GER")
    yahoo.add(member.symbol, "GER", "EUR")
    member_meta_calls = 0
    base_factory = _make_member_ticker_factory(yahoo, member.symbol, [])

    class _MismatchMemberTicker:
        def __init__(self, symbol):
            self.symbol = symbol
            self.inner = base_factory(symbol)

        def get_info(self):
            return self.inner.get_info()

        def history(self, **kwargs):
            frame = self.inner.history(**kwargs).copy()
            if self.symbol == member.symbol and member_meta_calls == 1:
                frame.index = frame.index.tz_localize(None).tz_localize("America/New_York")
            return frame

        def get_history_metadata(self):
            nonlocal member_meta_calls
            meta = dict(self.inner.get_history_metadata())
            if self.symbol == member.symbol:
                member_meta_calls += 1
                if member_meta_calls == 2:
                    meta["exchangeTimezoneName"] = "America/New_York"
            return meta

    monkeypatch.setattr(index_members, "members", lambda: {"A": (member,), "B": (member,)})
    monkeypatch.setattr(economic_calendar, "load_events", Mock(return_value=((), True)))
    monkeypatch.setattr(requests, "get", FakeFeeds({"ECB": ECB_CSV.replace(b"2026-12", b"2026-10")}))

    with closing(store.open_store(tmp_path / "overlap_mismatch.sqlite")) as db:
        _seed_closes(db, oct_27, {key: {oct_27: Decimal("99")}})
        markets.refresh_markets(db, started, ticker_factory=_MismatchMemberTicker, clock=lambda: started)
        stored = live_data.load_daily_closes(db)

    assert member_meta_calls == 2
    assert key not in stored
