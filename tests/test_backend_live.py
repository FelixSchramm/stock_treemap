"""Offline acceptance tests of live session selection, quotes and publication."""

import gzip
import json
import logging
import signal
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import yfinance
from test_backend_r2 import FakeS3
from test_watchlist_refresh import FULL_HEADERS, row
from yfinance.data import YfData

from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import live, live_data, markets, store
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.r2 import Publisher
from portfolio_dashboard.indices import Constituent, IndexBundle, IndexRow
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.market_data import AdjustmentBasis, HistoryPoint, PriceHistory
from portfolio_dashboard.market_overview import (
    MarketQuote,
    MarketSymbol,
    market_calendars,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.snapshot_source import (
    SnapshotCoordinator,
    SnapshotSource,
    _overlay_depot,
    _overlay_watchlist,
)
from portfolio_dashboard.treemap import Performance, build_table_rows
from portfolio_dashboard.valuations import FxRate, value_portfolio
from portfolio_dashboard.watchlist_quotes import (
    WatchlistBundle,
    demo_entry,
    sheet_entry,
)
from portfolio_dashboard.watchlist_sheet import parse_watchlist_rows
from portfolio_dashboard.watchlist_view import build_rows

BERLIN = ZoneInfo("Europe/Berlin")
PREVIOUS = date(2026, 12, 14)
DAILY = datetime(2026, 12, 14, 23, 15, tzinfo=BERLIN)
MORNING = datetime(2026, 12, 15, 10, tzinfo=BERLIN)
AFTERNOON = MORNING.replace(hour=16)
SATURDAY = datetime(2026, 12, 19, 12, tzinfo=BERLIN)
MANIFEST = "data/live/manifest.json"
GER = "SYN-GER.DE"
NMS = "SYNUS"
INDEX = "^SYNIDX"
ASSET = "SYNASSET=X"
ZONES = {"GER": "Europe/Berlin", "NMS": "America/New_York", "CCY": "Europe/London"}


def _metadata(symbol, venue, currency, value, now):
    """Make one synthetic v7 quote row with a real observation offset."""
    return {
        "symbol": symbol, "exchange": venue, "currency": currency,
        "exchangeTimezoneName": ZONES[venue], "regularMarketPrice": value,
        "regularMarketTime": int((now - timedelta(minutes=1)).timestamp()),
    }


def _seed_depot(db):
    """Store two verified holdings, nontrivial daily FX and exact reference closes."""
    instruments = tuple(
        Instrument(
            InstrumentType.STOCK, instrument_id=f"synthetic-{venue}", trading_venue=venue,
            quote_unit=QuoteUnit(currency, Decimal(1)), provider_mapping=ProviderMapping("yfinance", symbol),
        )
        for venue, currency, symbol in [("GER", "EUR", GER), ("NMS", "USD", NMS)]
    )
    verified = tuple(VerifiedListing(instrument, EquityForm.SHARE) for instrument in instruments)
    positions = tuple(
        Position(
            f"Synthetic holding {i}", Decimal(2), instrument, None, i, DAILY,
            valuation=Valuation(
                Decimal(price), ValueStatus.AVAILABLE,
                Provenance(ValuationSource.PROVIDER, DAILY, DAILY.replace(hour=hour), "yfinance"),
                instrument.quote_unit,
            ),
        )
        for i, (instrument, price, hour) in enumerate(zip(instruments, (100, 50), (17, 22), strict=True), 1)
    )
    snapshot = PortfolioSnapshot(DAILY, SnapshotStatus.COMPLETE, positions)
    fx = FxRate("USD", "EUR", Decimal("0.8"), Provenance(ValuationSource.PROVIDER, DAILY, DAILY, "yfinance"))
    valuation = value_portfolio(snapshot, verified, {"USD": fx})
    depot = DashboardBundle(
        True, snapshot, valuation, portfolio_returns(valuation),
        {"Heute": (Performance(Decimal(1)), Performance(Decimal(2)))}, {"Heute": (None, None)}, DAILY,
    )
    store.upsert_result(db, store.Result("depot", "", "bundle", PREVIOUS, depot))
    store.upsert_result(db, store.Result("depot", "", "listings", PREVIOUS, verified))
    # Exercise both input paths. Adj Close differs on purpose.
    store.upsert_company(db, store.Company(NMS, NMS, None, "Synthetic company", "stock",
                                          "USD", "NMS", ("depot",), Decimal(1), "share"))
    store.upsert_price(db, store.Price(NMS, PREVIOUS, None, None, None, Decimal(50), Decimal(9), None))
    german = instruments[0]
    history = PriceHistory(
        ValueStatus.AVAILABLE, positions[0].valuation.provenance, german.quote_unit,
        ZONES["GER"], AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        (HistoryPoint(PREVIOUS, Decimal(100), Decimal(0)),),
    )
    live_data.save_daily_closes(db, PREVIOUS, {german: history})


def _seed_watchlist(db, symbol=GER, *, exchange="GER", currency="EUR"):
    """Add one listing, by default shared with the Depot, and one unmapped Sheet row to the daily view."""
    snapshot = parse_watchlist_rows(
        FULL_HEADERS, [row(symbol=symbol, exchange=exchange, currency=currency), row(symbol="")],
        imported_at=DAILY, number_locale=NumberLocale.GERMAN,
    ).snapshot
    item, fallback = snapshot.items
    entry = demo_entry(item, (Decimal(2),) * 4, Decimal(100), QuoteUnit(currency, Decimal(1)), PREVIOUS, DAILY)
    store.upsert_result(db, store.Result(
        "watchlist", "", "bundle", PREVIOUS,
        WatchlistBundle(True, snapshot, (entry, sheet_entry(fallback)), DAILY),
    ))
    return entry


def _seed_markets(db, *, member_quote=None, fetched_at=DAILY):
    """Use the stored #198 schedule and optional synthetic market levels."""
    groups = {}
    indices = {}
    if member_quote is not None:
        items = (
            MarketSymbol("Synthetic index", INDEX, "Europa", "GER", "EUR", ZONES["GER"], "GER"),
            MarketSymbol("Synthetic currency", ASSET, "Devisen", "CCY", "USD", ZONES["CCY"], None),
        )
        groups = {"Synthetische Märkte": markets._market_group(
            tuple(MarketQuote(item, {"Heute": Decimal(1)}, Decimal(200), PREVIOUS,
                              closes=((PREVIOUS, Decimal(200)),)) for item in items)
        )}
        member = IndexRow(Constituent("Synthetic member", "SYNMEMBER"), member_quote, Decimal(1000), "EUR")
        indices = {"Synthetic index": markets._market_index(IndexBundle("Synthetic index", (member,), DAILY))}
    sessions = markets._venue_sessions(PREVIOUS, market_calendars(PREVIOUS))
    bundle = markets.MarketBundle(fetched_at, groups, indices, sessions, (), True)
    store.upsert_result(db, store.Result("markets", "", "bundle", PREVIOUS, bundle))


def _publish_daily(path, publisher):
    """Publish the stored daily results as the nightly run does, outside the recorded live operations."""
    with closing(store.open_store(path)) as db:
        publisher.publish_snapshot(db, path)
    publisher.client.operations.clear()


@pytest.fixture
def backend(tmp_path, monkeypatch):
    """Start the real CLI and production quote adapter against offline Yahoo and R2."""
    path = tmp_path / "master.sqlite"
    with closing(store.open_store(path)) as db, db:
        _seed_depot(db)
        _seed_markets(db)
        store.upsert_run(db, store.Run("daily", "daily", DAILY, DAILY, "ok", "synthetic"))
    monkeypatch.setenv("DEPOT_DB_PATH", str(path))
    monkeypatch.delenv("PORTFOLIO_SHEET_ID", raising=False)
    client = FakeS3()
    publisher = Publisher(client, "synthetic", tmp_path / "mirror")
    _publish_daily(path, publisher)
    load_publisher = Mock(return_value=publisher)
    monkeypatch.setattr(cli, "load_publisher", load_publisher)
    monkeypatch.setattr(live_data, "drop_broken_yahoo_cookie", lambda: None)
    fetch = Mock()
    monkeypatch.setattr(YfData, "get_raw_json", fetch)

    def history(*args, **kwargs):
        """Guard AC4, including a history call made outside the quote batch."""
        pytest.fail(f"Live tried to request history with period={kwargs.get('period')}")

    monkeypatch.setattr(yfinance.Ticker, "history", history)

    def start(at, *, quotes=None):
        """Set the clock and arrange a realistic but synthetic JSON response."""
        monkeypatch.setattr(cli, "run_live", partial(live.run_live, clock=lambda: at))
        payload = [
            _metadata(GER, "GER", "EUR", 110, at), _metadata(NMS, "NMS", "USD", 55, at),
            _metadata(INDEX, "GER", "EUR", 220, at),
            {**_metadata(ASSET, "CCY", "USD", 180, at), "regularMarketPreviousClose": 200},
        ] if quotes is None else quotes

        def respond(url, *, params, timeout):
            """Serve only symbols that the adapter requested."""
            assert url.endswith("/v7/finance/quote")
            assert timeout == 10 and params["formatted"] == "false"
            rows = {r["symbol"]: r for r in payload}
            return {"quoteResponse": {"result": [rows[s] for s in params["symbols"].split(",") if s in rows]}}

        fetch.reset_mock(side_effect=True)
        fetch.side_effect = respond
        return cli.main(["live"])

    return path, client, publisher, load_publisher, fetch, start


def _file(client, area):
    """Decode and verify the referenced R2 object."""
    entry = json.loads(client.objects[MANIFEST])["files"][area]
    key = f"data/live/{entry['object']}"
    data = client.objects[key]
    assert len(data) == entry["size"]
    assert entry["object"] == f"{area}-{entry['sha256'][:12]}.json.gz"
    return json.loads(gzip.decompress(data))


def _shown_depot(path, client, at):
    """Apply the published Depot file to the stored daily bundle, as the reader does."""
    with closing(store.open_store(path)) as db:
        daily = store.get_result(db, "depot", "", "bundle", DashboardBundle).payload
    bundle = _overlay_depot(daily, _file(client, "depot"), at)
    performances = bundle.performances_for("Kursentwicklung", "Heute")
    reasons = bundle.reasons_for("Kursentwicklung", "Heute")
    return build_table_rows(bundle.valuation, performances, period_reasons=reasons), reasons


def _shown_watchlist(path, client, at):
    """Apply the published Watchlist file to the stored daily bundle."""
    with closing(store.open_store(path)) as db:
        daily = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle).payload
    return build_rows(_overlay_watchlist(daily, _file(client, "watchlist"), at).entries, "Heute")


def test_live_today_shows_the_reference_date_of_the_live_run(backend):
    """#290 AC1: the daily Today refers to Wednesday, the Friday live run to Thursday."""
    path, client, publisher, _, _, start = backend
    wednesday, thursday = date(2026, 12, 16), date(2026, 12, 17)
    nightly = datetime(2026, 12, 17, 23, 15, tzinfo=BERLIN)
    with closing(store.open_store(path)) as db, db:
        entry = _seed_watchlist(db)
        watch = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle)
        today = replace(entry.periods[0], reference_date=wednesday)
        entries = (replace(entry, periods=(today, *entry.periods[1:])), *watch.payload.entries[1:])
        store.upsert_result(db, replace(watch, payload=replace(watch.payload, entries=entries)))
        depot = store.get_result(db, "depot", "", "bundle", DashboardBundle)
        performances = (Performance(Decimal(1), wednesday), Performance(Decimal(2), wednesday))
        store.upsert_result(db, replace(depot, payload=replace(
            depot.payload, course_performances={"Heute": performances},
        )))
        german = depot.payload.snapshot.positions[0].instrument
        history = PriceHistory(
            ValueStatus.AVAILABLE, Provenance(ValuationSource.PROVIDER, nightly, nightly, "yfinance"),
            german.quote_unit, ZONES["GER"], AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            (HistoryPoint(thursday, Decimal(100), Decimal(0)),),
        )
        live_data.save_daily_closes(db, thursday, {german: history})
        store.upsert_price(db, store.Price(NMS, thursday, None, None, None, Decimal(50), None, None))
        store.upsert_run(db, store.Run("nightly", "daily", nightly, nightly, "ok", "synthetic"))
    _publish_daily(path, publisher)

    morning = datetime(2026, 12, 18, 10, tzinfo=BERLIN)
    assert start(morning) == 0
    rows, _ = _shown_depot(path, client, morning)
    # The US holding still shows the daily change, so it keeps the daily date.
    assert [row.reference_date for row in rows] == ["17.12.2026", "16.12.2026"]
    assert _shown_watchlist(path, client, morning)[0].reference_date == "17.12.2026"

    afternoon = morning.replace(hour=16)
    assert start(afternoon) == 0
    rows, _ = _shown_depot(path, client, afternoon)
    assert [row.reference_date for row in rows] == ["17.12.2026", "17.12.2026"]

    # A failed fetch reuses the stored live price together with its date.
    later = afternoon + timedelta(minutes=15)
    assert start(later, quotes=[]) == 0
    assert _file(client, "depot")["positions"][0]["source"] == "cached_live"
    rows, _ = _shown_depot(path, client, later)
    assert [row.reference_date for row in rows] == ["17.12.2026", "17.12.2026"]
    assert _shown_watchlist(path, client, later)[0].reference_date == "17.12.2026"


def test_ac1_saturday_skips_provider_and_r2(backend, caplog):
    """A closed Saturday succeeds without network calls, live publication, log lines or run records."""
    path, client, _, load, fetch, start = backend
    with caplog.at_level(logging.INFO, logger=live.__name__):
        assert start(SATURDAY) == 0
    fetch.assert_not_called()
    load.assert_not_called()
    assert not client.operations
    assert not caplog.records
    with closing(store.open_store(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE kind='live'").fetchone()[0] == 0


def test_ac2_morning_only_fetches_ger_and_keeps_nms_close(backend):
    """At 10 Berlin, keep the US close and its timestamp with its daily change."""
    _, client, _, _, fetch, start = backend
    assert start(MORNING) == 0
    assert fetch.call_count == 1
    assert fetch.call_args.kwargs["params"]["symbols"] == GER
    depot = _file(client, "depot")
    german, american = depot["positions"]
    assert (german["price"], german["today"], german["source"]) == ("110", "10.0", "live")
    assert (american["price"], american["today"], american["source"]) == ("50", "2", "daily")
    assert american["observed_at"] == DAILY.replace(hour=22).isoformat()
    assert Decimal(depot["total_eur"]) == 300


def test_ac3_and_ac4_afternoon_batches_both_without_history(backend):
    """At 16 Berlin, publish the observed time of each quote and the revalued total."""
    path, client, publisher, _, fetch, start = backend
    assert start(AFTERNOON) == 0
    assert fetch.call_count == 1
    assert fetch.call_args.kwargs["params"]["symbols"] == f"{GER},{NMS}"
    depot = _file(client, "depot")
    german, american = depot["positions"]
    for position, venue in zip((german, american), ("GER", "NMS"), strict=True):
        observed = AFTERNOON.astimezone(ZoneInfo(ZONES[venue])) - timedelta(minutes=1)
        assert position["observed_at"] == observed.isoformat()
        assert position["today"] == "10.0"
    assert (Decimal(german["amount_eur"]), Decimal(american["amount_eur"])) == (220, 88)
    assert Decimal(depot["total_eur"]) == 308
    assert client.operations[-1] == ("put", MANIFEST)
    assert len(client.operations) == 4
    for key, data in client.objects.items():
        local = publisher.mirror / key.removeprefix("data/")
        assert local.read_bytes() == data
    with closing(store.open_store(path)) as db:
        assert store.get_live_quote(db, "depot", None).payload == depot
        assert db.execute("SELECT status FROM runs WHERE kind='live'").fetchone()[0] == "ok"


def test_ac5_held_lock_skips_without_loading_publisher(backend, monkeypatch):
    """The CLI obtains the common lock before any source or R2 access."""
    path, _, _, load, fetch, start = backend
    monkeypatch.setattr(live, "_LOCK_WAIT_SECONDS", 0)
    with backend_lock(path):
        assert start(AFTERNOON) == 0
    fetch.assert_not_called()
    load.assert_not_called()


def test_short_lock_delays_live_run_until_released(backend, monkeypatch):
    """#526 AC1: a lock released during the wait delays the run and records the later start time."""
    path, _, _, _, fetch, _ = backend
    released_at = AFTERNOON + timedelta(seconds=2)
    current = AFTERNOON
    held = backend_lock(path)
    held.__enter__()
    naps = []

    def release(seconds):
        """Release the lock and advance the clock on the first poll of the wait."""
        nonlocal current
        naps.append(seconds)
        current = released_at
        held.__exit__(None, None, None)

    def respond(url, *, params, timeout):
        """Return synthetic quotes for the requested symbols."""
        assert url.endswith("/v7/finance/quote")
        rows = {
            GER: _metadata(GER, "GER", "EUR", 110, AFTERNOON),
            NMS: _metadata(NMS, "NMS", "USD", 55, AFTERNOON),
        }
        return {"quoteResponse": {"result": [rows[s] for s in params["symbols"].split(",") if s in rows]}}

    fetch.side_effect = respond
    monkeypatch.setattr(cli, "run_live", partial(live.run_live, clock=lambda: current))
    monkeypatch.setattr("portfolio_dashboard.backend.lock.sleep", release)
    assert cli.main(["live"]) == 0
    assert naps == [1]
    assert fetch.call_count == 1
    with closing(store.open_store(path)) as db:
        status, started_at = db.execute("SELECT status, started_at FROM runs WHERE kind='live'").fetchone()
    assert status == "ok"
    assert started_at == released_at.isoformat()


def test_long_lock_skips_live_run_with_warning(backend, monkeypatch, caplog):
    """#526 AC2: a lock held for the whole wait skips the run and logs exactly one warning."""
    path, client, _, load, fetch, start = backend
    now = 100.0
    naps = []

    def fake_monotonic():
        """Return the synthetic monotonic clock without waiting."""
        return now

    def fake_sleep(seconds):
        """Advance the synthetic clock instead of sleeping."""
        nonlocal now
        naps.append(seconds)
        now += seconds

    monkeypatch.setattr("portfolio_dashboard.backend.lock.monotonic", fake_monotonic)
    monkeypatch.setattr("portfolio_dashboard.backend.lock.sleep", fake_sleep)
    with backend_lock(path), caplog.at_level(logging.INFO, logger=live.__name__):
        assert start(AFTERNOON) == 0
    assert sum(naps) == 120
    fetch.assert_not_called()
    load.assert_not_called()
    assert not client.operations
    with closing(store.open_store(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE kind='live'").fetchone()[0] == 0
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Live-Lauf ausgelassen: Backend-Sperre nach 120 Sekunden noch belegt."),
    ]


def test_live_lock_wait_fits_within_timeout():
    """#526 AC3: the 120s lock wait stays below the 240s wall-clock alarm covering wait and run."""
    assert live._LOCK_WAIT_SECONDS == 120
    assert live._LOCK_WAIT_SECONDS < cli._LIVE_TIMEOUT_SECONDS


def test_live_selection_only_checks_one_candidate_per_holding(backend, monkeypatch):
    """Resolving each holding should not scan the full registry."""
    _, _, _, _, _, start = backend
    resolve = Mock(wraps=live.resolve_listing)
    monkeypatch.setattr(live, "resolve_listing", resolve)
    assert start(AFTERNOON) == 0
    assert [len(call.args[1]) for call in resolve.call_args_list] == [1, 1]


def test_watchlist_and_market_levels_share_the_quote_batch(backend):
    """Share the Depot quote with the Watchlist and include levels but skip index members."""
    path, client, publisher, _, fetch, start = backend
    with closing(store.open_store(path)) as db, db:
        _seed_markets(db, member_quote=_seed_watchlist(db), fetched_at=DAILY + timedelta(hours=2))
    _publish_daily(path, publisher)
    assert start(AFTERNOON) == 0
    assert fetch.call_count == 1
    assert set(fetch.call_args.kwargs["params"]["symbols"].split(",")) == {GER, NMS, INDEX, ASSET}
    watch, sheet = _file(client, "watchlist")
    assert (watch["price"], watch["today"], watch["source"]) == ("110", "10.0", "live")
    assert (sheet["price"], sheet["observed_at"], sheet["source"]) == ("12.50", None, "daily")
    group = _file(client, "markets")["Synthetische Märkte"]
    assert {q["symbol"]: Decimal(q["today"]) for q in group["entries"]} == {INDEX: 10, ASSET: -10}
    assert (group["breadth"]["up"], group["breadth"]["down"]) == (1, 1)


@pytest.mark.parametrize("symbol,reference,percent", [("^STOXX", 160, 25), (INDEX, 100, 100)])
def test_live_change_of_a_stoxx_index_uses_its_previous_daily_bar(backend, symbol, reference, percent):
    """A STOXX bar on a day without a session is the reference, as in the daily run."""
    path, *_ = backend
    unit = QuoteUnit("EUR", Decimal(1))
    listing = live.LiveListing(("GER", symbol, unit), ZONES["GER"], "GER")
    sessions = markets._venue_sessions(PREVIOUS - timedelta(days=7), market_calendars(PREVIOUS), days=9)
    venue = next(venue for venue in sessions if venue.key == "GER")
    monday, sunday = MORNING - timedelta(days=1), PREVIOUS - timedelta(days=1)
    quote = {**_metadata(symbol, "GER", None, 200, monday), "quoteType": "INDEX"}
    observation = live_data.checked_quote({symbol: quote}, listing.key, listing.timezone, monday)
    closes = {PREVIOUS - timedelta(days=3): Decimal(100), sunday: Decimal(160)}
    with closing(store.open_store(path)) as db:
        price = live._change(db, listing, observation, venue, {}, closes)
    assert closes[price.reference_date] == reference
    assert price.percent == percent


@pytest.mark.parametrize("changes", [{"currency": "USD", "quoteType": "INDEX"}, {"currency": None}])
def test_live_quote_with_a_wrong_or_missing_currency_is_rejected(changes):
    """Only an index may lack its currency, and never contradict it."""
    row = {**_metadata(INDEX, "GER", "EUR", 200, MORNING), **changes}
    key = ("GER", INDEX, QuoteUnit("EUR", Decimal(1)))
    assert live_data.checked_quote({INDEX: row}, key, ZONES["GER"], MORNING) is None


def test_unfinished_daily_asset_bar_does_not_count_as_previous_close(backend):
    """Keep the live market price when the quote row names no previous close."""
    path, client, publisher, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        _seed_markets(db, member_quote=_seed_watchlist(db))
    _publish_daily(path, publisher)
    quotes = [
        _metadata(GER, "GER", "EUR", 110, AFTERNOON), _metadata(NMS, "NMS", "USD", 55, AFTERNOON),
        _metadata(INDEX, "GER", "EUR", 220, AFTERNOON), _metadata(ASSET, "CCY", "USD", 180, AFTERNOON),
    ]
    assert start(AFTERNOON, quotes=quotes) == 0
    _, asset = _file(client, "markets")["Synthetische Märkte"]["entries"]
    assert (asset["price"], asset["today"], asset["today_reason"]) == ("180", None, "missing_reference_close")


def test_live_24_hour_market_uses_provider_previous_close_without_reference_date(backend):
    """#528 AC2, AC5: 24-hour market uses regularMarketPreviousClose; indices ignore it."""
    path, client, publisher, _, _, start = backend
    stoxx = MarketSymbol("STOXX Europe 600", "^STOXX", "Europa", "ZRH", "EUR", "Europe/Zurich", "GER")
    with closing(store.open_store(path)) as db, db:
        _seed_markets(db, member_quote=_seed_watchlist(db), fetched_at=DAILY + timedelta(hours=2))
        market = store.get_result(db, "markets", "", "bundle", markets.MarketBundle)
        group = market.payload.groups["Synthetische Märkte"]
        idx_entry, asset_entry = group.entries
        # Stored bar of the day before is 84 (not 82).
        asset_entry = replace(asset_entry, quote=replace(asset_entry.quote, closes=((PREVIOUS, Decimal(84)),)))
        stoxx_entry = markets._market_entry(
            MarketQuote(stoxx, {"Heute": Decimal(1)}, Decimal(200), PREVIOUS, closes=((PREVIOUS, Decimal(200)),))
        )
        groups = {"Synthetische Märkte": replace(group, entries=(idx_entry, stoxx_entry, asset_entry))}
        store.upsert_result(db, replace(market, payload=replace(market.payload, groups=groups)))
    _publish_daily(path, publisher)
    stoxx_row = {
        **_metadata("^STOXX", "GER", "EUR", 220, AFTERNOON),
        "exchange": "ZRH", "exchangeTimezoneName": "Europe/Zurich", "regularMarketPreviousClose": 50,
    }
    quotes = [
        _metadata(GER, "GER", "EUR", 110, AFTERNOON),
        _metadata(NMS, "NMS", "USD", 55, AFTERNOON),
        {**_metadata(INDEX, "GER", "EUR", 220, AFTERNOON), "regularMarketPreviousClose": 50},
        stoxx_row,
        {**_metadata(ASSET, "CCY", "USD", 78, AFTERNOON), "regularMarketPreviousClose": 82},
    ]
    assert start(AFTERNOON, quotes=quotes) == 0
    idx, stoxx_out, asset = _file(client, "markets")["Synthetische Märkte"]["entries"]
    assert Decimal(idx["today"]) == 10
    assert Decimal(stoxx_out["today"]) == 10
    assert asset["price"] == "78"
    assert round(Decimal(asset["today"]), 2) == Decimal("-4.88")
    assert asset["today_reason"] is None
    assert asset["reference_date"] is None


@pytest.mark.parametrize("bad_prev", [None, 0, -1, True, float("nan"), float("inf"), "82"])
def test_live_24_hour_market_rejects_unusable_previous_close(backend, bad_prev):
    """#528 AC3: unusable regularMarketPreviousClose yields missing_reference_close with price kept."""
    path, client, publisher, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        _seed_markets(db, member_quote=_seed_watchlist(db), fetched_at=DAILY + timedelta(hours=2))
    _publish_daily(path, publisher)
    asset_row = _metadata(ASSET, "CCY", "USD", 78, AFTERNOON)
    if bad_prev is not None:
        asset_row["regularMarketPreviousClose"] = bad_prev
    quotes = [
        _metadata(GER, "GER", "EUR", 110, AFTERNOON),
        _metadata(NMS, "NMS", "USD", 55, AFTERNOON),
        _metadata(INDEX, "GER", "EUR", 220, AFTERNOON),
        asset_row,
    ]
    assert start(AFTERNOON, quotes=quotes) == 0
    _, asset = _file(client, "markets")["Synthetische Märkte"]["entries"]
    assert (asset["price"], asset["today"], asset["today_reason"], asset["reference_date"]) == (
        "78", None, "missing_reference_close", None,
    )


@pytest.mark.parametrize("bad_prev", [None, 0, -1, True, False, float("nan"), float("inf"), "82"])
def test_previous_close_parser_rejects_invalid_values(bad_prev):
    """#528: previous_close accepts only finite numbers above zero on matching rows."""
    row = {"symbol": ASSET, "regularMarketPreviousClose": bad_prev}
    assert live_data.previous_close({ASSET: row}, ASSET) is None
    assert live_data.previous_close({ASSET: {"symbol": "OTHER", "regularMarketPreviousClose": 82}}, ASSET) is None
    assert live_data.previous_close({ASSET: None}, ASSET) is None
    assert live_data.previous_close({ASSET: {"symbol": ASSET, "regularMarketPreviousClose": 82.5}}, ASSET) == Decimal("82.5")


@pytest.mark.parametrize("invalid", [
    {}, {"exchange": "FRA"}, {"currency": "USD"}, {"exchangeTimezoneName": "UTC"},
    {"regularMarketTime": 0}, {"regularMarketPrice": True},
    {"regularMarketTime": int((AFTERNOON + timedelta(hours=1)).timestamp())},
    {"regularMarketTime": int((AFTERNOON - timedelta(days=1)).timestamp())},
    {"regularMarketTime": int((AFTERNOON - timedelta(minutes=5)).timestamp())},
])
def test_failed_quote_preserves_previous_value_and_time(backend, invalid):
    """Missing, mismatched and stale responses cannot displace the last good quote."""
    path, client, _, _, _, start = backend
    assert start(AFTERNOON) == 0
    before = _file(client, "depot")["positions"][0]
    later = AFTERNOON + timedelta(minutes=15)
    quotes = [_metadata(NMS, "NMS", "USD", 60, later)]
    if invalid:
        quotes.append({**_metadata(GER, "GER", "EUR", 999, later), **invalid})
    assert start(later, quotes=quotes) == 0
    after = _file(client, "depot")["positions"][0]
    assert (after["price"], after["today"], after["observed_at"]) == (
        before["price"], before["today"], before["observed_at"],
    )
    assert after["quote_reason"] == "quote_fetch_failed"
    assert after["source"] == "cached_live"
    assert Decimal(_file(client, "depot")["total_eur"]) == 316
    with closing(store.open_store(path)) as db:
        assert [r[0] for r in db.execute("SELECT status FROM runs WHERE kind='live' ORDER BY started_at")] == [
            "ok", "partial",
        ]


def test_new_daily_baseline_removes_stale_live_quotes(backend):
    """An old live observation must never replace a newer daily baseline."""
    path, client, _, _, _, start = backend
    assert start(MORNING) == 0
    with closing(store.open_store(path)) as db, db:
        stamp = MORNING + timedelta(minutes=5)
        store.upsert_run(db, store.Run("new-daily", "daily", stamp, stamp, "partial", "synthetic"))
    assert start(MORNING + timedelta(minutes=15), quotes=[]) == 0
    german = _file(client, "depot")["positions"][0]
    assert (german["price"], german["source"], german["quote_reason"]) == ("100", "daily", "quote_fetch_failed")
    with closing(store.open_store(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM live_quotes WHERE key LIKE 'quote:%'").fetchone()[0] == 0


def test_stale_quote_preserves_newer_daily_observation(backend):
    """A delayed session quote cannot roll back a newer daily price."""
    path, client, publisher, _, _, start = backend
    observed = MORNING - timedelta(minutes=2)
    with closing(store.open_store(path)) as db, db:
        result = store.get_result(db, "depot", "", "bundle", DashboardBundle)
        bundle = result.payload
        german, american = bundle.snapshot.positions
        valuation = replace(german.valuation, provenance=replace(
            german.valuation.provenance, observed_at=observed, retrieved_at=observed,
        ))
        snapshot = replace(bundle.snapshot, positions=(replace(german, valuation=valuation), american))
        store.upsert_result(db, replace(result, payload=replace(bundle, snapshot=snapshot)))
    _publish_daily(path, publisher)
    delayed = _metadata(GER, "GER", "EUR", 90, MORNING - timedelta(minutes=5))
    assert start(MORNING, quotes=[delayed]) == 0
    german = _file(client, "depot")["positions"][0]
    assert (german["price"], german["observed_at"], german["source"], german["quote_reason"]) == (
        "100", observed.isoformat(), "daily", "quote_fetch_failed",
    )


def test_unregistered_price_series_cannot_supply_a_reference_close(backend):
    """An orphaned close has no evidence of the listing's venue or quote unit."""
    path, client, _, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        db.execute("DELETE FROM companies WHERE key = ?", (NMS,))
    assert start(AFTERNOON) == 0
    american = _file(client, "depot")["positions"][1]
    assert (american["today"], american["today_reason"], Decimal(american["amount_eur"])) == (
        None, "missing_reference_close", 88,
    )


def test_live_run_history_is_bounded(backend):
    """Keep recent live runs and retain old daily runs."""
    path, _, _, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        for i in range(50):
            stamp = DAILY + timedelta(minutes=i)
            store.upsert_run(db, store.Run(f"old-{i}", "live", stamp, stamp, "ok", "synthetic"))
    assert start(MORNING) == 0
    with closing(store.open_store(path)) as db:
        rows = dict(db.execute("SELECT kind, COUNT(*) FROM runs GROUP BY kind"))
        assert rows == {"daily": 1, "live": 50}
        assert db.execute("SELECT id FROM runs WHERE id = 'old-0'").fetchone() is None


@pytest.mark.parametrize(("close", "reason"), [(None, "missing_reference_close"), (Decimal(0), "zero_reference")])
def test_missing_or_zero_reference_keeps_valid_valuation(backend, close, reason):
    """A missing percent must leave the updated price and EUR value usable."""
    path, client, _, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        store.upsert_price(db, store.Price(NMS, PREVIOUS, None, None, None, close, None, None))
    assert start(AFTERNOON) == 0
    american = _file(client, "depot")["positions"][1]
    assert (american["today"], american["today_reason"], Decimal(american["amount_eur"])) == (None, reason, 88)
    assert american["reference_date"] is None
    rows, reasons = _shown_depot(path, client, AFTERNOON)
    assert (reasons[1], rows[1].reference_date) == (reason, "n. v.")


@pytest.mark.parametrize("old_cache", [False, True])
def test_daily_timezone_mismatch_keeps_today_unavailable_and_updates_value(backend, old_cache):
    """AC1 (#414): do not compute Heute from an unchecked stored close on a mismatch."""
    path, client, publisher, _, _, start = backend
    if old_cache:
        assert start(AFTERNOON) == 0
        assert _file(client, "depot")["positions"][1]["today"] == "10.0"
    with closing(store.open_store(path)) as db, db:
        _seed_watchlist(db, NMS, exchange="NMS", currency="USD")
        result = store.get_result(db, "depot", "", "bundle", DashboardBundle)
        bundle = replace(
            result.payload,
            course_performances={"Heute": (Performance(Decimal(1)), Performance(None))},
            period_reasons={"Heute": (None, "exchange_timezone_mismatch")},
        )
        store.upsert_result(db, replace(result, payload=bundle))
    _publish_daily(path, publisher)

    at = AFTERNOON + timedelta(minutes=5)
    assert start(at, quotes=[] if old_cache else None) == 0
    depot = _file(client, "depot")
    german, american = depot["positions"]
    source = "cached_live" if old_cache else "live"
    assert (german["today"], german["today_reason"]) == ("10.0", None)
    assert (
        american["price"],
        american["today"],
        american["today_reason"],
        american["reference_date"],
        american["source"],
        Decimal(american["amount_eur"]),
    ) == ("55", None, "exchange_timezone_mismatch", None, source, 88)
    watch = _file(client, "watchlist")[0]
    assert (watch["today"], watch["today_reason"], watch["source"]) == ("10.0", None, source)
    group = depot["groups"][1]
    assert (group["today"], group["today_reason"], Decimal(group["amount_eur"])) == (
        None, "exchange_timezone_mismatch", 88,
    )
    rows, reasons = _shown_depot(path, client, at)
    assert (reasons[1], rows[1].reference_date) == ("exchange_timezone_mismatch", "n. v.")
    assert rows[1].percent_label == "n. v."
    assert "Börsenzeitzone passt nicht zum Handelsplatz" in rows[1].status

    # A later failed fetch keeps the cached live quote without inventing a Today return.
    assert start(at + timedelta(minutes=5), quotes=[]) == 0
    cached = _file(client, "depot")["positions"][1]
    assert (cached["price"], cached["today"], cached["today_reason"], cached["source"]) == (
        "55", None, "exchange_timezone_mismatch", "cached_live",
    )


def test_time_limit_marks_run_failed_and_releases_lock(backend, monkeypatch):
    """Exercise the real alarm handler inside the yfinance request boundary."""
    path, client, _, load, fetch, _ = backend
    monkeypatch.setattr(cli, "run_live", partial(live.run_live, clock=lambda: AFTERNOON))

    def expire(*args, **kwargs):
        """Deliver the wall clock signal while the quote call is active."""
        signal.raise_signal(signal.SIGALRM)

    fetch.side_effect = expire
    alarm = Mock(wraps=signal.alarm)
    monkeypatch.setattr(cli.signal, "alarm", alarm)
    assert cli.main(["live"]) == 1
    assert [call.args for call in alarm.call_args_list] == [(240,), (0,)]
    load.assert_not_called()
    assert not client.operations
    with backend_lock(path), closing(store.open_store(path)) as db:
        status, error = db.execute("SELECT status, error FROM runs WHERE kind='live'").fetchone()
        assert (status, error) == ("failed", "Zeitlimit für den Live-Lauf erreicht.")


def test_pruning_keeps_previous_generation_and_other_r2_data(backend):
    """Repeated live publication keeps two generations and repairs the current one."""
    _, client, publisher, _, _, start = backend
    foreign = "data/core-000000000000.sqlite.gz"
    client.objects[foreign] = b"unrelated"
    old = []
    for i, value in enumerate((110, 120, 130)):
        now = MORNING + timedelta(minutes=i * 15)
        assert start(now, quotes=[_metadata(GER, "GER", "EUR", value, now)]) == 0
        old.append("data/live/" + json.loads(client.objects[MANIFEST])["files"]["depot"]["object"])
        if i == 0:
            del client.objects[old[0]]
        if i == 1:
            assert old[0] in client.objects
    assert old[0] not in client.objects and all(key in client.objects for key in old[1:])
    assert (publisher.mirror / Path(old[0]).relative_to("data")).exists() is False
    assert client.objects[foreign] == b"unrelated"


def test_interrupted_live_manifest_recovers_on_retry(backend, monkeypatch):
    """A lost PUT acknowledgement leaves the mirror readable and the next attempt recoverable."""
    _, client, publisher, _, _, start = backend
    assert start(MORNING) == 0
    put = client.put_object
    mirrored = publisher.mirror / "live/manifest.json"
    old_mirror = mirrored.read_bytes()

    def lose_ack(**kwargs):
        """Commit the R2 write and lose only the manifest acknowledgement."""
        reply = put(**kwargs)
        if kwargs["Key"] == MANIFEST:
            raise OSError("synthetic transport failure")
        return reply

    monkeypatch.setattr(client, "put_object", lose_ack)
    assert start(AFTERNOON) == 1
    remote = client.objects[MANIFEST]
    assert old_mirror == mirrored.read_bytes() != remote
    monkeypatch.setattr(client, "put_object", put)
    assert start(AFTERNOON + timedelta(minutes=15)) == 0
    assert mirrored.read_bytes() == client.objects[MANIFEST]
    for metadata in json.loads(remote)["files"].values():
        assert f"data/live/{metadata['object']}" in client.objects


def _shown_row(source, at):
    """Return symbol, Today and live time stamp of the first Watchlist row as an app reads it."""
    coordinator = SnapshotCoordinator(source, clock=lambda: at)
    live_at = coordinator.status().live_at
    entry = coordinator.watchlist_bundle().entries[0]
    return entry.item.mapping.symbol, entry.period("Heute").percent, live_at


@pytest.mark.parametrize("lost", ["core", "manifest", "acknowledgement"])
def test_unpublished_daily_results_keep_the_published_live_files(backend, monkeypatch, lost):
    """#291 AC1, AC3 and AC5: a new symbol on a Watchlist row stays invisible until its core is published."""
    path, client, publisher, load, fetch, start = backend
    new = "SYNNEW.DE"
    readers = {
        "r2": lambda: SnapshotSource.from_r2(client, "synthetic"),
        "mirror": lambda: SnapshotSource.from_dir(publisher.mirror),
    }

    def shown(at):
        """Read the first Watchlist row through R2 and through the mirror."""
        return {name: _shown_row(source(), at) for name, source in readers.items()}

    def live_files():
        """Return every live object in R2 and in the mirror."""
        remote = {key: data for key, data in client.objects.items() if key.startswith("data/live/")}
        return remote, {file.name: file.read_bytes() for file in (publisher.mirror / "live").iterdir()}

    with closing(store.open_store(path)) as db, db:
        _seed_watchlist(db)
    _publish_daily(path, publisher)
    assert start(MORNING) == 0
    assert json.loads(client.objects[MANIFEST])["core_sha256"] == client.manifest()["files"]["core"]["sha256"]
    old_row = (GER, Decimal("10.0"), MORNING)
    assert shown(MORNING) == {"r2": old_row, "mirror": old_row}
    before = live_files()

    # The next daily run stores another symbol on the same row, then its publication breaks off.
    put = client.put_object

    def break_off(**kwargs):
        """Fail before the core or manifest is written, or after the manifest was."""
        breaks = kwargs["Key"].startswith("data/core-" if lost == "core" else "data/manifest.json")
        if breaks and lost != "acknowledgement":
            raise OSError("synthetic transport failure")
        reply = put(**kwargs)
        if breaks:
            raise OSError("synthetic transport failure")
        return reply

    with closing(store.open_store(path)) as db, db:
        _seed_watchlist(db, new)
        store.upsert_company(db, store.Company(new, new, None, "Synthetic newcomer", "stock",
                                              "EUR", "GER", ("watchlist",), Decimal(1), "share"))
        store.upsert_price(db, store.Price(new, PREVIOUS, None, None, None, Decimal(100), None, None))
    monkeypatch.setattr(client, "put_object", break_off)
    with pytest.raises(OSError, match="synthetic transport failure"):
        _publish_daily(path, publisher)
    monkeypatch.setattr(client, "put_object", put)
    client.operations.clear()
    load.reset_mock()

    quotes = [_metadata(new, "GER", "EUR", 150, AFTERNOON), _metadata(GER, "GER", "EUR", 120, AFTERNOON)]
    assert start(AFTERNOON, quotes=quotes) == 1
    fetch.assert_not_called()
    load.assert_not_called()
    assert not client.operations and live_files() == before
    with closing(store.open_store(path)) as db:
        status, error = db.execute(
            "SELECT status, error FROM runs WHERE kind = 'live' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    assert (status, error) == (
        "failed", "Keine Live-Kurse: Die gespeicherten Tagesdaten sind noch nicht veröffentlicht.",
    )
    # With only the acknowledgement lost, R2 already serves the new core with its daily value.
    new_row = (new, Decimal(2), None) if lost == "acknowledgement" else old_row
    assert shown(AFTERNOON) == {"r2": new_row, "mirror": old_row}

    _publish_daily(path, publisher)
    assert shown(AFTERNOON) == {name: (new, Decimal(2), None) for name in readers}
    later = AFTERNOON + timedelta(minutes=15)
    assert start(later, quotes=[_metadata(new, "GER", "EUR", 150, later)]) == 0
    assert shown(later) == {name: (new, Decimal("50.0"), later) for name in readers}


@pytest.mark.parametrize("scope_and_name", [
    ("depot", "bundle"), ("depot", "listings"), ("watchlist", "bundle"), ("markets", "bundle"),
])
def test_every_daily_result_of_the_live_run_must_be_published(backend, scope_and_name):
    """#291: a stored change to any result the live files build on holds them back."""
    path, client, publisher, _, _, start = backend
    with closing(store.open_store(path)) as db, db:
        _seed_watchlist(db)
    _publish_daily(path, publisher)
    with closing(store.open_store(path)) as db, db:
        changed = db.execute(
            "UPDATE results SET payload = payload || ' ' WHERE scope = ? AND name = ?", scope_and_name
        )
        assert changed.rowcount == 1
    assert start(MORNING) == 1
    assert not client.operations


@pytest.mark.parametrize("cause", ["never published", "missing file", "damaged file"])
def test_live_run_needs_a_verifiable_published_core(backend, cause):
    """#291: without proof of the published results the live run publishes nothing."""
    path, client, _, _, _, start = backend
    core = path.with_name(f"{path.name}.snapshot") / client.manifest()["files"]["core"]["object"]
    if cause == "never published":
        with closing(store.open_store(path)) as db, db:
            db.execute("DELETE FROM snapshot_publications")
    elif cause == "missing file":
        core.unlink()
    else:
        core.write_bytes(core.read_bytes()[:-1])
    assert start(MORNING) == 1
    assert not client.operations


def test_write_during_the_quote_request_does_not_fail_the_live_run(backend):
    """#291: the check of the published core must not hold a read transaction; ``alert`` writes without the lock."""
    path, *_ = backend
    alert = store.Alert("synthetic", MORNING.date())

    def fetch(_symbols):
        """Let another process record an alert while the quotes are requested."""
        with closing(store.open_store(path)) as other, other:
            store.upsert_alert(other, alert)
        return {}

    publish = Mock()
    assert live.run_live(path, clock=lambda: MORNING, fetch=fetch, publish=publish).status == "partial"
    publish.assert_called_once()
    with closing(store.open_store(path)) as db:
        assert store.get_alert(db, alert.kind, alert.day) == alert


def test_yahoo_batches_are_bounded_and_continue_after_bad_response(monkeypatch):
    """An invalid batch cannot starve the following symbols."""
    symbols = tuple(f"SYN{i}" for i in range(51))
    quote = _metadata(symbols[-1], "GER", "EUR", 123, MORNING)
    transport = Mock(side_effect=[
        {"quoteResponse": {"result": None}}, {"quoteResponse": {"result": [None, quote]}},
    ])
    monkeypatch.setattr(YfData, "get_raw_json", transport)
    monkeypatch.setattr(live_data, "drop_broken_yahoo_cookie", lambda: None)
    assert live_data.yahoo_quotes(symbols) == {symbols[-1]: quote}
    assert [len(call.kwargs["params"]["symbols"].split(",")) for call in transport.call_args_list] == [50, 1]


def test_missing_database_and_midday_break_skip_provider(backend):
    """The CLI skips a missing baseline and a stored venue paused for lunch."""
    path, _, _, load, fetch, start = backend
    with closing(store.open_store(path)) as db, db:
        local = MORNING.astimezone(UTC)
        session = markets.TradingSession(
            local - timedelta(hours=1), local + timedelta(hours=2),
            local - timedelta(minutes=10), local + timedelta(minutes=20),
        )
        stored = markets.VenueSessions("Synthetic venue", "GER", ZONES["GER"], {MORNING.date(): session})
        store.upsert_result(db, store.Result("live", "", "sessions", PREVIOUS, (stored,)))
    assert start(MORNING) == 0
    path.unlink()
    assert start(MORNING) == 0
    fetch.assert_not_called()
    load.assert_not_called()


def _live_usd_depot(fx_rate: FxRate | None, *, include_eur: bool = False):
    """Build a synthetic Depot bundle and live USD quote for AC3/AC4 tests."""
    usd_unit = QuoteUnit("USD", Decimal(1))
    eur_unit = QuoteUnit("EUR", Decimal(1))
    us_inst = Instrument(
        InstrumentType.STOCK,
        instrument_id="synthetic-NMS",
        trading_venue="NMS",
        quote_unit=usd_unit,
        provider_mapping=ProviderMapping("yfinance", NMS),
    )
    eur_inst = Instrument(
        InstrumentType.STOCK,
        instrument_id="synthetic-GER",
        trading_venue="GER",
        quote_unit=eur_unit,
        provider_mapping=ProviderMapping("yfinance", GER),
    )
    us_val = (
        Valuation(
            Decimal("6.52"),
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.PROVIDER, DAILY, DAILY, "yfinance"),
            usd_unit,
        )
        if fx_rate is not None and (fx_rate.base_currency, fx_rate.quote_currency) == ("USD", "EUR")
        else Valuation(
            Decimal("6.10"),
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.SHEET, DAILY),
            eur_unit,
        )
    )
    positions = [Position("Synthetic US", Decimal("500"), us_inst, None, 1, DAILY, valuation=us_val)]
    verified = [VerifiedListing(us_inst, EquityForm.SHARE)]
    depot_listings = {1: live.LiveListing(("NMS", NMS, usd_unit), ZONES["NMS"], "NMS")}
    perfs = [Performance(None)]
    reasons = ["sheet_fallback" if fx_rate is None else None]
    prices = {
        depot_listings[1]: live.LivePrice(
            live_data.PriceObservation(
                Valuation(
                    Decimal("7.00"),
                    ValueStatus.AVAILABLE,
                    Provenance(ValuationSource.PROVIDER, AFTERNOON, AFTERNOON, "yfinance"),
                    usd_unit,
                ),
                AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            ),
            AFTERNOON.date(),
            live.price_change_percent(Decimal("7.00"), Decimal("6.52")),
            None,
            PREVIOUS,
        )
    }
    if include_eur:
        eur_pos = Position(
            "Synthetic GER",
            Decimal("10"),
            eur_inst,
            None,
            2,
            DAILY,
            valuation=Valuation(
                Decimal("100"),
                ValueStatus.AVAILABLE,
                Provenance(ValuationSource.PROVIDER, DAILY, DAILY, "yfinance"),
                eur_unit,
            ),
        )
        positions.append(eur_pos)
        verified.append(VerifiedListing(eur_inst, EquityForm.SHARE))
        depot_listings[2] = live.LiveListing(("GER", GER, eur_unit), ZONES["GER"], "GER")
        perfs.append(Performance(Decimal("0")))
        reasons.append(None)
        prices[depot_listings[2]] = live.LivePrice(
            live_data.PriceObservation(
                Valuation(
                    Decimal("110"),
                    ValueStatus.AVAILABLE,
                    Provenance(ValuationSource.PROVIDER, AFTERNOON, AFTERNOON, "yfinance"),
                    eur_unit,
                ),
                AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            ),
            AFTERNOON.date(),
            Decimal("10"),
            None,
            PREVIOUS,
        )
    snapshot = PortfolioSnapshot(DAILY, SnapshotStatus.COMPLETE, tuple(positions))
    fx_map = {"USD": fx_rate} if fx_rate is not None else {}
    valuation = value_portfolio(snapshot, tuple(verified), fx_map)
    bundle = DashboardBundle(
        True,
        snapshot,
        valuation,
        portfolio_returns(valuation),
        {"Heute": tuple(perfs)},
        {"Heute": tuple(reasons)},
        DAILY,
    )
    return bundle, tuple(verified), depot_listings, prices


def test_live_usd_quote_without_daily_fx_rate_keeps_daily_sheet_value():
    """AC3 (#455): without a USD rate, keep daily amount_eur/total/weights while showing live price and today."""
    bundle, verified, depot_listings, prices = _live_usd_depot(None)
    result = live._depot_view(bundle, verified, depot_listings, prices, set())
    us = result["positions"][0]
    assert us["amount_eur"] == Decimal("3050.00")
    assert us["weight_fraction"] == Decimal("1")
    assert result["total_eur"] == Decimal("3050.00")
    assert us["price"] == Decimal("7.00")
    assert us["unit"] == QuoteUnit("USD", Decimal(1))
    assert us["today"].quantize(Decimal("0.01")) == Decimal("7.36")
    assert us["valuation_status"] == "available"
    assert result["groups"][0]["amount_eur"] == Decimal("3050.00")
    assert result["groups"][0]["today"].quantize(Decimal("0.01")) == Decimal("7.36")

    # Mixed depot: EUR holding revalues while USD holding keeps its daily Sheet value.
    mixed_bundle, mixed_verified, mixed_listings, mixed_prices = _live_usd_depot(None, include_eur=True)
    mixed = live._depot_view(mixed_bundle, mixed_verified, mixed_listings, mixed_prices, set())
    by_row = {item["source_row"]: item for item in mixed["positions"]}
    assert by_row[1]["amount_eur"] == Decimal("3050.00")
    assert by_row[1]["price"] == Decimal("7.00")
    assert by_row[2]["amount_eur"] == Decimal("1100")
    assert mixed["total_eur"] == Decimal("4150.00")
    assert by_row[1]["weight_fraction"] + by_row[2]["weight_fraction"] == Decimal("1")


def test_live_usd_quote_with_reversed_daily_fx_rate_keeps_daily_value():
    """A misdirected daily FX rate must not revalue a live USD quote."""
    reversed_fx = FxRate("EUR", "USD", Decimal("1.06"), Provenance(ValuationSource.PROVIDER, DAILY, DAILY, "yfinance"))
    bundle, verified, depot_listings, prices = _live_usd_depot(reversed_fx)
    result = live._depot_view(bundle, verified, depot_listings, prices, set())
    assert result["positions"][0]["amount_eur"] == Decimal("3050.00")
    assert result["positions"][0]["price"] == Decimal("7.00")


def test_live_usd_quote_with_daily_fx_rate_revalues_normally():
    """AC4 (#455/#456): with a daily USD->EUR rate of 0.94, 500 * 7.00 * 0.94 = 3290.00 EUR."""
    fx = FxRate("USD", "EUR", Decimal("0.94"), Provenance(ValuationSource.PROVIDER, DAILY, DAILY, "yfinance"))
    bundle, verified, depot_listings, prices = _live_usd_depot(fx)
    result = live._depot_view(bundle, verified, depot_listings, prices, set())
    us = result["positions"][0]
    assert us["amount_eur"] == Decimal("3290.00")
    assert result["total_eur"] == Decimal("3290.00")
    assert us["price"] == Decimal("7.00")
    assert us["today"].quantize(Decimal("0.01")) == Decimal("7.36")
    assert us["valuation_status"] == "available"
