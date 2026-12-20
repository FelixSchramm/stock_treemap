"""Verify daily markets and the demo payload without provider or Sheet access."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from unittest.mock import Mock

import pytest
from test_backend_daily import settings as settings
from test_start_view import demo_bundle, quotes_for
from test_watchlist_refresh import FakeYahoo, close_of

from portfolio_dashboard import economic_calendar, index_members, market_overview
from portfolio_dashboard.backend import daily, markets, store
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
from portfolio_dashboard.watchlist_quotes import PERIODS

NOW = datetime(2026, 12, 23, 22, 15, tzinfo=UTC)
DAY = date(2026, 12, 23)
GROUPS = {**market_overview.GROUPS, market_overview.ASSETS_GROUP: market_overview.ASSETS}
EVENTS = (
    EconomicEvent("us_jobs", NOW - timedelta(seconds=1)),
    EconomicEvent("us_cpi", NOW + timedelta(days=1), last=Decimal("0.3")),
    EconomicEvent("de_zew", NOW + timedelta(days=14), time_known=False),
    EconomicEvent("ecb_rate", NOW + timedelta(days=14, seconds=1)),
)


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


def test_daily_keeps_the_next_fourteen_days_of_typed_events(market_run):
    """AC4. Both calendar bounds and the release's type and date are preserved."""
    assert market_run.yahoo_events_available and market_run.events == EVENTS[1:3]
    assert [(event.key, event.when.date()) for event in market_run.events] == [
        ("us_cpi", date(2026, 12, 24)), ("de_zew", date(2027, 1, 6)),
    ]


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


def test_market_write_failure_keeps_previous_bundle(settings, index_provider, monkeypatch):
    """Retain the previous market result if saving a newer result raises."""
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_events", lambda day: (EVENTS, True))
    run = partial(daily.run_daily, settings, step="markets")
    assert run(clock=lambda: NOW).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        previous = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        assert previous.payload.groups["Weltindizes"].entries[0].quote.reasons == {
            "Woche": "period_unavailable", "Monat": "period_unavailable",
        }

    write = store.upsert_result

    def fail_after_write(db, result):
        """Inject a failure within the same transaction after the write."""
        write(db, result)
        raise sqlite3.OperationalError("synthetic write failure")

    monkeypatch.setattr(store, "upsert_result", fail_after_write)
    failed = run(clock=lambda: NOW + timedelta(days=1))
    assert failed.status == "failed" and failed.error == "Der Marktstand konnte nicht gespeichert werden."
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_result(db, "markets", "", "bundle", markets.MarketBundle) == previous


def test_missing_yahoo_events_preserve_the_official_dates(settings, index_provider, monkeypatch):
    """Keep the supplied official events even when the Yahoo calendar is unavailable."""
    monkeypatch.setattr(market_overview, "load_quotes", lambda symbols, now, **kwargs: quotes_for(symbols))
    monkeypatch.setattr(economic_calendar, "load_events", lambda day: (EVENTS, False))
    run = daily.run_daily(settings, step="markets", clock=lambda: NOW)
    assert run.status == "partial" and run.error == markets.PARTIAL_MESSAGE
    with closing(store.open_store(settings.db_path)) as db:
        result = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        assert result.payload.events == EVENTS[1:3]
        assert not result.payload.yahoo_events_available
