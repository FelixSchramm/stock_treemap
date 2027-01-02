"""Offline tests of the daily CLI, coordination, persistence and process lock."""

import logging
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from unittest.mock import Mock

import pandas as pd
import pytest
import test_watchlist_refresh
from requests.exceptions import Timeout
from test_performance_prices import Yahoo
from test_refresh import _sheet_payload
from test_watchlist_refresh import FakeYahoo, Response, Session, payload, row

from portfolio_dashboard import local_source, watchlist_refresh
from portfolio_dashboard.backend import __main__ as backend_cli
from portfolio_dashboard.backend import (
    daily,
    depot_performance,
    depot_risk,
    lock,
    store,
    watchlist_risk,
)
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.analysis_store import save_dataset
from portfolio_dashboard.backend.live_data import DailyCloses
from portfolio_dashboard.backend.performance_prices import (
    COMPARISON_ETFS,
    SPLIT_REASON,
    PerformancePrices,
    PriceSeries,
)
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import ConfigurationError, Mode, parse_watchlist_range
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.market_data import YFinanceProvider
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    ProviderMapping,
    QuoteUnit,
    ValueStatus,
)
from portfolio_dashboard.performance import DepotPerformance, Figure, build_performance
from portfolio_dashboard.portfolio_risk import DepotRisk, ReportDate
from portfolio_dashboard.refresh import DashboardBundle, PortfolioRefreshCoordinator
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    InstrumentRecord,
)
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_refresh import WatchlistRefreshCoordinator

NOW = datetime(2026, 10, 28, 15, tzinfo=UTC)
DAY = NOW.date()
DEPOT_SYMBOLS = ("SYN1.DE", "SAP.DE")
WATCHLIST_SYMBOLS = ("SYN2.DE", "SAP.DE", "SYN-ETF.DE")


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Set only synthetic environment values and record the actual database path."""
    variables = {
        "DEPOT_DB_PATH": str(tmp_path / "master.sqlite"),
        "PORTFOLIO_MODE": "demo",
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": "/synthetic/private",
        "PORTFOLIO_FUNDAMENTALS_FILE": "/synthetic/fundamentals.toml",
        "PORTFOLIO_WATCHLIST_RANGE": "Watchlist!A1:J4",
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)
    return load_settings(variables)


@pytest.fixture
def sources(settings, monkeypatch):
    """Serve two journal positions and three Watchlist rows via the real readers."""
    depot_payload = _sheet_payload([
        [f"Synthetic stock {n}", "", "Aktie", n, "", "EUR", "", "", 10 * n, "", "", "Demo", ""]
        for n in (1, 2)
    ])
    for values, symbol in zip(depot_payload["valueRanges"][0]["values"][1:], DEPOT_SYMBOLS):
        values[3] = "share"
        values[8:12] = [symbol, "GER", "EUR", 46000]
    watch_payload = payload([
        row(name=f"Synthetic watch {n}", symbol=symbol, kind="ETF" if n == 3 else "Aktie")
        for n, symbol in enumerate(WATCHLIST_SYMBOLS, 1)
    ])
    calendars = local_source.venue_calendars(DAY)
    yahoo = FakeYahoo(calendars, lambda: NOW)
    for symbol in set(DEPOT_SYMBOLS + WATCHLIST_SYMBOLS):
        yahoo.add(symbol, "GER", "EUR")
    provider = partial(YFinanceProvider, ticker_factory=yahoo.factory, clock=lambda: NOW)
    monkeypatch.setattr(local_source, "YFinanceProvider", provider)
    monkeypatch.setattr(
        local_source, "PortfolioRefreshCoordinator", partial(PortfolioRefreshCoordinator, clock=lambda: NOW)
    )
    monkeypatch.setattr(
        watchlist_refresh, "WatchlistRefreshCoordinator",
        partial(WatchlistRefreshCoordinator, clock=lambda: NOW, provider_factory=provider),
    )
    monkeypatch.setattr(local_source, "venue_calendars", lambda _: calendars)
    monkeypatch.setattr(watchlist_refresh, "venue_calendars", lambda _: calendars)
    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.run_daily",
        partial(daily.run_daily, clock=lambda: NOW),
    )
    build = daily.build_local_coordinator
    coordinators = []

    def build_depot(config, session, *, provider_wrapper=None, source=None, stored_closes=None):
        """Capture the real coordinator so AC1 can compare persisted and computed bundles."""
        coordinator = build(
            config, session=session, provider_wrapper=provider_wrapper, source=source, stored_closes=stored_closes,
        )
        coordinators.append(coordinator)
        return coordinator

    monkeypatch.setattr(daily, "build_local_coordinator", build_depot)

    def sheet(fail=None):
        """Install a fresh session with an optional HTTP failure for one scope;
        the tab Derivate does not exist."""
        transport = Session(
            Response(depot_payload, 503 if fail == "depot" else 200),
            Response(watch_payload, 503 if fail == "watchlist" else 200),
            Response({}, 400),
        )
        transport.close = Mock()
        monkeypatch.setattr(daily, "build_readonly_session", Mock(return_value=transport))
        return transport

    sheet()
    return sheet, yahoo, coordinators


def _runs(db):
    """Read typed run rows without assuming a random ID's ordering."""
    return [store.get_run(db, row["id"]) for row in db.execute("SELECT id FROM runs")]


def test_daily_persists_bundles_and_verified_companies(settings, sources):
    """AC1 and AC6: preserve both computed bundles and deduplicate company sources."""
    sheet, _, coordinators = sources
    transport = sheet()
    assert main(["daily", "depot-watchlist", "--only", "SYN1.DE", "--limit", "1"]) == 0
    transport.close.assert_called_once_with()
    assert len(transport.calls) == 2  # one read per source, including for registration
    with closing(store.open_store(settings.db_path)) as db:
        run, = _runs(db)
        assert (run.kind, run.status, run.error, run.finished_at) == ("daily", "ok", None, NOW)
        depot = store.get_result(db, "depot", "", "bundle", DashboardBundle)
        watchlist = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle)
        assert depot.as_of == watchlist.as_of == DAY
        assert depot.payload == coordinators[0].last_bundle
        assert len(depot.payload.snapshot.positions) == 2
        assert len(watchlist.payload.entries) == 3
        for scope, result in (("depot", depot), ("watchlist", watchlist)):
            snapshot = store.get_snapshot(db, DAY, scope, type(result.payload))
            assert snapshot.payload == result.payload
            assert snapshot.written_at == NOW
        assert {row["key"] for row in db.execute("SELECT key FROM companies")} == (
            {"SYN1.DE", "SYN2.DE"} | {company.symbol for company in DEFAULT_COMPANIES}
        )
        both = store.get_company(db, "SAP.DE")
        assert both.sources == ("depot", "watchlist", "default")
        assert both.isin == "XX0000000022"
        assert store.get_company(db, "SYN2.DE").sources == ("watchlist",)
        closes = store.get_result(db, "live", "", "closes", DailyCloses).payload
        assert {symbol for _, symbol, _ in closes} == set(DEPOT_SYMBOLS + WATCHLIST_SYMBOLS)
        assert all(DAY not in days and DAY - timedelta(days=1) in days for days in closes.values())


@pytest.mark.parametrize("publication_fails", [False, True])
def test_daily_runs_analysis_after_depot_and_watchlist(settings, sources, monkeypatch, publication_fails):
    """The full command registers companies and computes results after the partial fetch."""
    monkeypatch.delenv("PORTFOLIO_FUNDAMENTALS_FILE")

    def analysis(db, started, **kwargs):
        """Check the inputs passed to the analysis step during a full run."""
        assert started == NOW
        assert store.get_company(db, "SYN1.DE").scale == 1
        assert store.get_company(db, "SYN1.DE").equity_form == "share"
        assert store.get_company(db, "SYN2.DE").scale == 1
        assert store.get_result(db, "valuation", "", "overview", None) is not None
        assert kwargs["pause"] == 1
        results.assert_not_called()
        return False

    performance = Mock(return_value=True)
    monkeypatch.setattr(daily, "refresh_depot_performance", performance)
    phase = Mock(side_effect=analysis)
    monkeypatch.setattr(daily, "refresh_analysis_data", phase)
    results = Mock(wraps=daily.refresh_analysis_results)
    monkeypatch.setattr(daily, "refresh_analysis_results", results)

    def markets(db, started, **kwargs):
        """Check that the full daily command reaches markets after analysis."""
        assert started == NOW
        results.assert_called_once()
        return True

    market_phase = Mock(side_effect=markets)
    monkeypatch.setattr(daily, "refresh_markets", market_phase)

    def publish(db, path, day):
        """Check that the completed run and results are visible under the same lock."""
        assert day == DAY and path == settings.db_path
        market_phase.assert_called_once()
        assert _runs(db)[0].status == "partial"
        with pytest.raises(TimeoutError), lock.backend_lock(path):
            pytest.fail("daily released the lock before publishing")
        if publication_fails:
            raise OSError("synthetic transport failure")

    publisher = Mock()
    publisher.publish.side_effect = publish
    monkeypatch.setattr(backend_cli, "load_publisher", Mock(return_value=publisher))
    assert main(["daily"]) == int(publication_fails)
    performance.assert_called_once()
    assert performance.call_args.kwargs["request_prices"] is True
    assert performance.call_args.kwargs["missing_only"] is False
    phase.assert_called_once()
    results.assert_called_once()
    market_phase.assert_called_once()
    publisher.publish.assert_called_once()
    with closing(store.open_store(settings.db_path)) as db:
        run, = _runs(db)
        if publication_fails:
            assert run.status == "failed" and run.error == "Snapshot-Veröffentlichung oder Sicherung fehlgeschlagen."
        else:
            assert run.status == "partial" and run.error == "Analysedaten sind unvollständig."
        assert store.get_snapshot(db, DAY, "depot", DashboardBundle) is not None
        assert store.get_result(db, "analysis", "SYN1.DE", "theme:19:default", str) is not None


@pytest.mark.parametrize("failure", ["depot", "watchlist", "sqlite"])
def test_daily_failure_keeps_previous_results_and_snapshots(settings, sources, monkeypatch, capsys, failure):
    """AC2: a failed read or late write leaves the previous daily data intact."""
    sheet, _, _ = sources
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        tables = ("results", "snapshots", "companies")
        before = {table: [tuple(r) for r in db.execute(f"SELECT * FROM {table}")] for table in tables}

    sheet(fail=failure)
    if failure == "sqlite":
        monkeypatch.setattr(
            store, "upsert_company", Mock(side_effect=sqlite3.OperationalError("synthetic private detail"))
        )
    else:
        # A changed depot result would expose a half-write after a Watchlist failure.
        sources[1].specs["SYN1.DE"]["quote"] = 321.0
    assert main(["daily", "depot-watchlist"]) == 1
    assert "synthetic private detail" not in capsys.readouterr().err
    with closing(store.open_store(settings.db_path)) as db:
        runs = _runs(db)
        assert {run.status for run in runs} == {"ok", "failed"}
        failed, = (run for run in runs if run.status == "failed")
        assert failed.finished_at == NOW and failed.error
        assert {table: [tuple(r) for r in db.execute(f"SELECT * FROM {table}")] for table in tables} == before


@pytest.fixture
def series(monkeypatch):
    """Serve the price series of both synthetic positions and the ETFs to the CLI."""
    yahoo = Yahoo()
    yahoo.now = NOW
    for symbol in (*COMPARISON_ETFS, *DEPOT_SYMBOLS):
        yahoo.add(symbol, {date(2025, 12, 9): 100, DAY: 110})
    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.run_daily",
        partial(daily.run_daily, clock=lambda: NOW, ticker_factory=yahoo.ticker, sleep=lambda _: None),
    )
    return yahoo


def _results(settings):
    """The stored depot bundle and performance with their dates, and all runs."""
    with closing(store.open_store(settings.db_path)) as db:
        return (
            store.get_result(db, "depot", "", "bundle", DashboardBundle),
            store.get_result(db, "depot", "", "performance", DepotPerformance),
            _runs(db),
        )


def test_the_performance_ends_at_the_depot_total_of_the_same_run(settings, sources, series):
    """AC1: the step alone refreshes the depot and stores a result that agrees with it."""
    assert main(["daily", "depot-performance"]) == 0
    bundle, stored, (run,) = _results(settings)
    assert (run.status, run.error) == ("ok", None)
    assert stored.as_of == bundle.as_of == DAY
    result, total = stored.payload.performance, bundle.payload.valuation.total_eur
    assert total and result.value_eur == Figure(total)
    assert (result.curve[-1].day, result.curve[-1].value_eur) == (DAY, total)
    assert [c.symbol for c in result.comparisons] == list(COMPARISON_ETFS)
    assert all(c.value_eur.value for c in result.comparisons)
    assert stored.payload.names == {
        "XX0000000011": "Synthetic stock 1", "XX0000000022": "Synthetic stock 2"}
    assert stored.payload.missing == {} and stored.payload.estimated == ()


def test_a_failed_price_request_stores_the_result_as_partial(settings, sources, series):
    """The other series and the depot values still give a result with a named gap."""
    series.failures["SYN1.DE"] = OSError("synthetic private detail")
    assert main(["daily", "depot-performance"]) == 0
    _, stored, (run,) = _results(settings)
    assert (run.status, run.error) == ("partial", depot_performance.PARTIAL_MESSAGE)
    assert list(stored.payload.missing) == ["XX0000000011"]
    assert stored.payload.performance.gain_eur.value is not None
    assert stored.payload.performance.twr.total_percent.value is None


def test_an_etf_without_a_series_is_still_listed_with_a_reason(settings, sources, series):
    """The comparison must not silently shrink to the ETFs that could be loaded."""
    series.failures["EUNL.DE"] = OSError("synthetic private detail")
    assert main(["daily", "depot-performance"]) == 0
    _, stored, _ = _results(settings)
    comparisons = {c.symbol: c.value_eur for c in stored.payload.performance.comparisons}
    assert list(comparisons) == list(COMPARISON_ETFS)
    assert comparisons["EUNL.DE"].value is None and comparisons["EUNL.DE"].reason
    assert list(stored.payload.missing) == ["EUNL.DE"]


def test_a_rejected_journal_row_makes_the_performance_unavailable(settings, sources, series):
    """A row without an ISIN leaves every position valued, but the sums would be partial."""
    sheet, _, _ = sources
    transport = sheet()
    depot, watchlist, _ = transport.events
    body = depot.json()
    body["valueRanges"][1]["values"].append(
        ["T00003", 46000, "", "Kauf", 1, "", "", "", 5, "", "", ""])
    transport.events = iter((Response(body), watchlist))
    assert main(["daily", "depot-performance"]) == 0
    bundle, stored, _ = _results(settings)
    assert bundle.payload.valuation.total_eur
    assert stored.payload.performance.gain_eur == Figure(
        None, "Das Journal enthält abgelehnte Zeilen.")


def test_a_split_while_held_makes_the_whole_performance_unavailable(settings, sources, series):
    """The core cannot know about the split, so the step passes the reason on."""
    series.add("SYN1.DE", {date(2025, 12, 9): 100, DAY: 110}, splits={date(2026, 3, 2): 2})
    assert main(["daily", "depot-performance"]) == 0
    _, stored, _ = _results(settings)
    result = stored.payload.performance
    assert result.value_eur == result.gain_eur == Figure(None, SPLIT_REASON)
    assert result.curve == () and result.twr.total_percent.reason == SPLIT_REASON


def test_a_failing_performance_step_keeps_the_old_result_and_publishes(
    settings, sources, series, monkeypatch, caplog
):
    """AC3: the run is partial, the old result keeps its date and the depot goes out."""
    sheet, _, _ = sources
    assert main(["daily", "depot-performance"]) == 0
    _, before, _ = _results(settings)

    sheet()
    later = NOW + timedelta(days=1)
    monkeypatch.setattr(
        depot_performance, "load_performance_prices",
        Mock(side_effect=RuntimeError("synthetic private detail")),
    )
    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())
    publish = Mock()
    def clock():
        return later

    with caplog.at_level(logging.WARNING):
        run = daily.run_daily(
            settings, clock=clock, publish=publish,
            ticker_factory=series.ticker, sleep=lambda _: None,
        )
    assert (run.status, run.error) == ("partial", depot_performance.PARTIAL_MESSAGE)
    publish.assert_called_once()
    assert "synthetic private detail" not in caplog.text
    bundle, after, _ = _results(settings)
    assert bundle.as_of == later.date()
    assert after == before and after.as_of == DAY
    daily.refresh_markets.assert_called_once()
    assert daily.refresh_markets.call_args.kwargs["clock"] is clock


def test_a_request_run_uses_the_stored_closes_only(settings, sources, series):
    """AC4: a ``full`` request renews the last point without any price history request."""
    sheet, _, _ = sources
    assert main(["daily", "depot-performance"]) == 0
    series.requests.clear()
    sheet()
    with closing(store.open_store(settings.db_path)) as db:
        run = daily.run_steps(
            db, settings.db_path, daily.new_run("request", NOW),
            ("depot-watchlist", "depot-performance"), settings_loader=lambda: settings,
            clock=lambda: NOW, ticker_factory=series.ticker,
        )
    assert (run.status, run.error) == ("ok", None)
    assert series.requests == []
    bundle, stored, _ = _results(settings)
    assert stored.payload.performance.value_eur.value == bundle.payload.valuation.total_eur
    assert stored.payload.performance.comparisons[0].value_eur.value


STOCK_1, STOCK_2, PRODUCT = "XX0000000011", "XX0000000022", "XX0000000033"
LEVERAGE_ROW = [PRODUCT, "long", 4, 100, 1, 3, 110, 1]


def _tab(*rows, headers=LEVERAGE_COLUMNS):
    """A response of the tab Derivate."""
    return Response({"valueRanges": [{"majorDimension": "ROWS", "values": [list(headers), *rows]}]})


def _with_product(sheet, tab):
    """Add a leverage product on the first stock and answer the tab with ``tab``."""
    transport = sheet()
    depot, watchlist, _ = transport.events
    body = depot.json()
    for table, line in zip(body["valueRanges"], (
        [PRODUCT, "Synthetic product", "Derivat", "", "", STOCK_1, "Hebel", "", "", "", "", ""],
        ["T00003", 46000, PRODUCT, "Kauf", 50, "", "", "", 150, "", "", ""],
        [PRODUCT, "", 4],
    )):
        if line not in table["values"]:
            table["values"].append(line)
    transport.events = iter((Response(body), watchlist, tab))
    return transport


def _risk(settings):
    """The stored risk row and the depot bundle, and the newest run."""
    with closing(store.open_store(settings.db_path)) as db:
        return (
            store.get_result(db, "depot", "", "risk", DepotRisk),
            store.get_result(db, "depot", "", "bundle", DashboardBundle),
            _runs(db)[-1],
        )


def _weekly_closes(series, *symbols):
    """Give the symbols a close on every Wednesday of more than a year."""
    for n, symbol in enumerate(symbols):
        series.add(symbol, {DAY - timedelta(weeks=w): 100 + (w * (n + 2)) % 7 for w in range(60)})


def _full_run(settings, series, monkeypatch, *, now=NOW):
    """A complete nightly run whose later steps are replaced."""
    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())
    publish = Mock()
    run = daily.run_daily(settings, clock=lambda: now, publish=publish,
                          ticker_factory=series.ticker, sleep=lambda _: None)
    return run, publish


def test_the_nightly_risk_agrees_with_the_depot_of_the_same_run(
    settings, sources, series, monkeypatch
):
    """AC3 (#364): journal, tab, depot values, series and names end in one result."""
    _with_product(sources[0], _tab(LEVERAGE_ROW))
    _weekly_closes(series, *COMPARISON_ETFS, *DEPOT_SYMBOLS)
    run, publish = _full_run(settings, series, monkeypatch)
    assert (run.status, run.error) == ("ok", None)
    publish.assert_called_once()
    stored, bundle, _ = _risk(settings)
    assert stored.as_of == bundle.as_of == DAY
    risk, total = stored.payload.risk, bundle.payload.valuation.total_eur
    assert total and risk.value_eur == Figure(total)
    # 50 units at 3 EUR with leverage 4, the underlying rose by 10 %.
    assert risk.leverage_eur.value == risk.products[0].exposure_eur.value == 660
    assert risk.products[0].underlying == STOCK_1
    assert [c.key for c in risk.categories if c.exposure_eur == 660] == ["Hebel"]
    assert risk.volatility.percent.value and risk.volatility.benchmark_percent.value
    assert abs(sum(c.percent.value for c in risk.volatility.contributions) - 100) < 1
    assert [lot.isin for lot in risk.lots] == [STOCK_1, STOCK_2, PRODUCT]
    assert stored.payload.names == {
        STOCK_1: "Synthetic stock 1", STOCK_2: "Synthetic stock 2", PRODUCT: "Synthetic product"}
    assert stored.payload.leverage_warnings == ()


@pytest.mark.parametrize(("tab", "status", "reason"), [
    (Response({}, 400), "ok", "Das Blatt Derivate fehlt."),
    (_tab(headers=["isin"]), "partial",
     "derivate: Spalte 'richtung' fehlt oder ist mehrfach vorhanden."),
    (Timeout("synthetic private detail"), "partial",
     "Das Blatt Derivate konnte nicht gelesen werden."),
], ids=["missing", "header", "timeout"])
def test_an_unusable_leverage_tab_costs_only_the_leverage_figures(
    settings, sources, series, tab, status, reason
):
    """AC1 (#364): the depot and the other figures stay; the reason is stored."""
    _with_product(sources[0], tab)
    assert main(["daily", "depot-risk"]) == 0
    stored, bundle, run = _risk(settings)
    assert (run.status, run.error) == (
        status, None if status == "ok" else depot_risk.PARTIAL_MESSAGE)
    assert len(bundle.payload.snapshot.positions) == 3
    risk = stored.payload.risk
    assert risk.value_eur == Figure(bundle.payload.valuation.total_eur)
    assert risk.leverage_eur == risk.products[0].exposure_eur == Figure(None, reason)
    assert [w.message for w in stored.payload.leverage_warnings] == [reason]


def test_an_invalid_leverage_row_is_stored_with_its_number(settings, sources, series):
    """AC2 (#364): the other rows still count and the run is complete."""
    _with_product(sources[0], _tab([STOCK_2, "synthetic private detail"], LEVERAGE_ROW))
    assert main(["daily", "depot-risk"]) == 0
    stored, _, run = _risk(settings)
    assert run.status == "ok"
    assert stored.payload.risk.leverage_eur.value == 660
    assert [w.source_row for w in stored.payload.leverage_warnings] == [2]
    assert "synthetic private detail" not in repr(stored)


def test_a_failing_risk_step_keeps_the_old_result_and_publishes(
    settings, sources, series, monkeypatch, caplog
):
    """AC4 (#364): the run is partial and the depot and later steps go on."""
    assert main(["daily", "depot-risk"]) == 0
    before, _, _ = _risk(settings)
    assert before.as_of == DAY
    sources[0]()
    monkeypatch.setattr(
        depot_risk, "build_risk", Mock(side_effect=RuntimeError("synthetic private detail")))
    later = NOW + timedelta(days=1)
    with caplog.at_level(logging.WARNING):
        run, publish = _full_run(settings, series, monkeypatch, now=later)
    assert (run.status, run.error) == ("partial", depot_risk.PARTIAL_MESSAGE)
    publish.assert_called_once()
    daily.refresh_markets.assert_called_once()
    assert "synthetic private detail" not in caplog.text
    after, bundle, _ = _risk(settings)
    assert after == before and bundle.as_of == later.date()


def test_only_future_report_dates_are_stored(settings, sources, series):
    """AC5 (#364): today is no future date; every stock without one says why."""
    def save(symbol, *days):
        """Store an earnings frame like the analysis step."""
        index = pd.DatetimeIndex(days, tz="America/New_York")
        with closing(store.open_store(settings.db_path)) as db, db:
            save_dataset(db, symbol, "earnings", pd.DataFrame({"Reported EPS": 1.0}, index), DAY, NOW)

    save("SYN1.DE", "2027-01-29 16:30", "2026-10-29 07:00", "2026-10-28 16:30", "2026-07-29")
    _with_product(sources[0], _tab(LEVERAGE_ROW))
    assert main(["daily", "depot-risk"]) == 0
    first, second = _risk(settings)[0].payload.report_dates  # none for the product
    assert first == ReportDate(STOCK_1, date(2026, 10, 29))
    assert second == ReportDate(STOCK_2, None, depot_risk.NO_REPORT_DATES_REASON)

    save("SAP.DE", "2026-10-28 23:30", "2026-07-29")
    transport = sources[0]()
    depot, watchlist, tab = transport.events
    body = depot.json()
    body["valueRanges"][0]["values"][1][11] = ""  # the first listing is no longer verified
    transport.events = iter((Response(body), watchlist, tab))
    assert main(["daily", "depot-risk"]) == 0
    assert _risk(settings)[0].payload.report_dates[:2] == (
        ReportDate(STOCK_1, None, depot_risk.NO_LISTING_REASON),
        ReportDate(STOCK_2, None, depot_risk.NO_FUTURE_REPORT_REASON))


@pytest.mark.parametrize(("line", "reason"), [
    # Held, but without a row in Instrumente: the depot total leaves it out.
    (["T00003", 46000, "XX0000000044", "Kauf", 1, "", "", "", 5, "", "", ""],
     "Mindestens eine offene Position hat keinen Wert."),
    (["T00003", 46000, "", "Kauf", 1, "", "", "", 5, "", "", ""],
     "Das Journal enthält abgelehnte Zeilen."),
], ids=["unknown", "rejected"])
def test_an_incomplete_journal_gives_no_partial_risk(settings, sources, series, line, reason):
    """The depot still has a total, but the risk must not be taken from a part."""
    transport = sources[0]()
    depot, watchlist, tab = transport.events
    body = depot.json()
    body["valueRanges"][1]["values"].append(line)
    transport.events = iter((Response(body), watchlist, tab))
    assert main(["daily", "depot-risk"]) == 0
    stored, bundle, _ = _risk(settings)
    assert bundle.payload.valuation.total_eur
    assert stored.payload.risk.value_eur == Figure(None, reason)


def test_a_split_while_held_makes_the_risk_unavailable(settings, sources, series, monkeypatch):
    """The journal quantity is wrong after the split, so every weight would be too."""
    series.add("SYN1.DE", {date(2025, 12, 9): 100, DAY: 110}, splits={date(2026, 3, 2): 2})
    _full_run(settings, series, monkeypatch)
    assert _risk(settings)[0].payload.risk.value_eur == Figure(None, SPLIT_REASON)


def test_an_underlying_sold_long_ago_has_no_weekly_returns():
    """Its series ends with the sale and would cut the window of all others."""
    closes = {DAY - timedelta(weeks=w): 100 for w in range(2, 60)}
    prices = PerformancePrices({"A": PriceSeries(closes, {})}, {}, {}, 0, None)
    assert depot_risk._returns(prices, "A", DAY) == {}
    current = {"A": PriceSeries(closes | {DAY: 100}, {}), "B": PriceSeries({DAY: 1}, {}, True)}
    prices = replace(prices, instruments=current)
    assert depot_risk._returns(prices, "A", DAY)
    assert depot_risk._returns(prices, "B", DAY) == depot_risk._returns(prices, "C", DAY) == {}


def test_one_failing_quote_is_partial_with_missing_reason(settings, sources):
    """AC3: a failing quote retains the position and the existing reason codes."""
    _, yahoo, _ = sources
    yahoo.rejected.add("SYN1.DE")
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        run, = _runs(db)
        assert run.status == "partial" and run.error
        bundle = store.get_result(db, "depot", "", "bundle", DashboardBundle).payload
        failed, healthy = bundle.snapshot.positions
        assert failed.valuation.status is ValueStatus.MISSING
        assert failed.valuation.warnings[0].code == "provider_failure"
        assert bundle.period_reasons["Heute"][0] == "quote_unavailable"
        assert healthy.valuation.status is ValueStatus.AVAILABLE


def test_watchlist_metadata_mismatch_is_partial_and_excludes_company(settings, sources):
    """A contradictory provider response cannot register a Watchlist listing."""
    _, yahoo, _ = sources
    yahoo.specs["SYN2.DE"]["symbol"] = "SYN-OTHER.DE"
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert _runs(db)[0].status == "partial"
        assert store.get_company(db, "SYN2.DE") is None


@pytest.mark.parametrize("existing", [False, True])
def test_company_key_collision_fails_without_replacing_data(settings, sources, monkeypatch, existing):
    """Distinct symbols that share a sanitized key must never be merged."""
    companies = tuple(
        replace(DEFAULT_COMPANIES[0], symbol=symbol)
        for symbol in ("SYN=A", "SYN?A")
    )
    if existing:
        with closing(store.open_store(settings.db_path)) as db, db:
            store.upsert_company(
                db, store.Company("SYN_A", "SYN=A", None, "Synthetic", "stock", "USD", "NMS", ("default",))
            )
        companies = companies[1:]
    monkeypatch.setattr(daily, "DEFAULT_COMPANIES", companies)
    assert main(["daily", "depot-watchlist"]) == 1
    with closing(store.open_store(settings.db_path)) as db:
        assert _runs(db)[0].status == "failed"
        assert store.get_result(db, "depot", "", "bundle", DashboardBundle) is None
        stored = store.get_company(db, "SYN_A")
        assert (stored.yahoo_symbol if stored else None) == ("SYN=A" if existing else None)


def test_disabling_watchlist_clears_current_state_and_keeps_history(settings, sources, monkeypatch):
    """Removing the last Watchlist source must retire its result and companies."""
    sheet, _, _ = sources
    assert main(["daily", "depot-watchlist"]) == 0
    assert main(["daily", "analysis-results", "--only", "SYN2.DE"]) == 0
    assert main(["daily", "analysis-results", "--only", "SAP.DE"]) == 0
    monkeypatch.delenv("PORTFOLIO_WATCHLIST_RANGE")
    sheet()
    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.run_daily",
        partial(daily.run_daily, clock=lambda: NOW + timedelta(days=1)),
    )
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_result(db, "watchlist", "", "bundle", WatchlistBundle) is None
        # The held listings (#366) go with it; the depot results stay.
        assert store.get_result(db, "watchlist", "", "held", tuple[str, ...]) is None
        assert db.execute("SELECT 1 FROM results WHERE scope = 'depot'").fetchone()
        assert store.get_snapshot(db, DAY, "watchlist", WatchlistBundle) is not None
        assert store.get_company(db, "SYN2.DE") is None
        assert store.get_company(db, "SAP.DE").sources == ("depot", "default")
        analysis_keys = db.execute("SELECT DISTINCT key FROM results WHERE scope='analysis'")
        assert {key for (key,) in analysis_keys} == {"SAP.DE"}


def test_failed_results_step_still_prunes_old_fetches(settings, sources, monkeypatch):
    """Apply the fetch retention policy even if the later result phase fails."""
    monkeypatch.delenv("PORTFOLIO_FUNDAMENTALS_FILE")
    old = NOW - timedelta(days=91)
    with closing(store.open_store(settings.db_path)) as db, db:
        store.record_fetch_failure(db, "SYN1.DE", "prices", old, "provider_error")
    monkeypatch.setattr(daily, "refresh_depot_performance", Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_data", Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock(side_effect=RuntimeError))
    publisher = Mock()
    monkeypatch.setattr(backend_cli, "load_publisher", Mock(return_value=publisher))
    assert main(["daily"]) == 1
    publisher.publish.assert_not_called()
    with closing(store.open_store(settings.db_path)) as db:
        assert _runs(db)[0].status == "failed"
        assert not store.get_fetches(db, "SYN1.DE", "prices")


def test_daily_without_watchlist_and_with_berlin_day(settings, sources, monkeypatch):
    """A configured depot can run alone, and snapshots use the Berlin date."""
    monkeypatch.delenv("PORTFOLIO_WATCHLIST_RANGE")
    after_midnight = NOW.replace(hour=23, minute=30)
    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.run_daily",
        partial(daily.run_daily, clock=lambda: after_midnight),
    )
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_snapshot(db, DAY + timedelta(days=1), "depot", DashboardBundle)
        assert store.get_result(db, "watchlist", "", "bundle", WatchlistBundle) is None


def test_daily_subprocess_is_headless(settings):
    """AC4: execute the installed module and persist a synthetic empty depot."""
    script = '''
import logging
import runpy
import sys
from unittest.mock import Mock

from portfolio_dashboard import sheets_session
from portfolio_dashboard.sheet_tables import INSTRUMENT_COLUMNS, PRICE_COLUMNS, TRANSACTION_COLUMNS

response = Mock(status_code=200)
response.json.return_value = {"valueRanges": [
    {"majorDimension": "ROWS", "values": [list(columns)]}
    for columns in (INSTRUMENT_COLUMNS, TRANSACTION_COLUMNS, PRICE_COLUMNS)
]}
def get(*args, **kwargs):
    """Emit a synthetic private diagnostic during the run."""
    logging.getLogger("yfinance").error("synthetic private provider detail")
    return response
sheets_session.build_readonly_session = Mock(return_value=Mock(get=get))
sys.argv = ["portfolio_dashboard.backend", "daily", "depot-watchlist"]
try:
    runpy.run_module("portfolio_dashboard.backend", run_name="__main__")
except SystemExit as result:
    assert result.code == 0
assert "streamlit" not in sys.modules
'''
    env = os.environ.copy()
    env.pop("PORTFOLIO_WATCHLIST_RANGE")
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, check=True, timeout=120,
        capture_output=True, text=True,
    )
    assert "synthetic private provider detail" not in result.stderr
    with closing(store.open_store(settings.db_path)) as db:
        assert _runs(db)[0].status == "ok"


def test_daily_times_out_without_touching_db(settings, monkeypatch, capsys):
    """AC5: contend with a second process for the full wait using fake time."""
    script = """
import sys
from pathlib import Path
from portfolio_dashboard.backend.lock import backend_lock
with backend_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read()
"""
    now = [0]
    monkeypatch.setattr(lock, "monotonic", lambda: now[0])

    def advance(seconds):
        """Move the monotonic clock without sleeping."""
        now[0] += seconds

    monkeypatch.setattr(lock, "sleep", advance)
    open_db = Mock(side_effect=AssertionError("database opened before lock"))
    monkeypatch.setattr(store, "open_store", open_db)
    with subprocess.Popen(
        [sys.executable, "-c", script, str(settings.db_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as other:
        try:
            assert other.stdout.readline().strip() == "locked"
            assert main(["daily", "depot-watchlist"]) == 1
            assert now[0] == 600
            assert "Backend-Sperre belegt" in capsys.readouterr().err
            open_db.assert_not_called()
            assert not settings.db_path.exists()
        finally:
            other.communicate(timeout=10)


def test_lock_retries_after_final_sleep(tmp_path, monkeypatch):
    """Acquire a lock released during the last polling interval."""
    now = [0.0]

    def advance(seconds):
        """Advance the clock through the final polling interval."""
        now[0] += seconds

    def try_lock(fd, operation):
        """Simulate a lock released halfway through a one-second wait."""
        if now[0] < 0.5:
            raise BlockingIOError

    monkeypatch.setattr(lock, "monotonic", lambda: now[0])
    monkeypatch.setattr(lock, "sleep", advance)
    monkeypatch.setattr(lock, "flock", try_lock)
    with lock.backend_lock(tmp_path / "master.sqlite", wait_seconds=1):
        assert now[0] == 1


def test_backend_settings_reuse_local_validation(settings):
    """Read only configuration, force the backend source and validate the watchlist range."""
    assert settings.app_config.mode is Mode.LOCAL
    assert settings.app_config.source.spreadsheet_id == "synthetic-source"
    assert settings.app_config.source.credentials_file == "/synthetic/key.json"
    assert settings.app_config.private_data_dir == "/synthetic/private"
    assert settings.app_config.source.fundamentals_file == "/synthetic/fundamentals.toml"
    assert parse_watchlist_range(settings.app_config.source.watchlist_range).row_count == 4
    with pytest.raises(ConfigurationError, match="PORTFOLIO_WATCHLIST_RANGE"):
        load_settings(os.environ | {"PORTFOLIO_WATCHLIST_RANGE": "invalid"})


def test_missing_db_path_returns_failure(monkeypatch, capsys):
    """Report the invalid setting by name before opening a database."""
    monkeypatch.delenv("DEPOT_DB_PATH", raising=False)
    assert main(["daily", "depot-watchlist"]) == 1
    assert "DEPOT_DB_PATH" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["daily", "unknown"], ["daily", "--limit", "0"],
                                 ["daily", "--limit", "x"]])
def test_cli_rejects_invalid_arguments(argv):
    """Reject missing commands, unknown steps and invalid limits at the CLI boundary."""
    with pytest.raises(SystemExit) as error:
        main(argv)
    assert error.value.code == 2


def _wavy(day):
    """A price that is the same on every day of a week, so holidays do not matter."""
    return 100 + (day.toordinal() - 1) // 7 * 4 % 11


@pytest.fixture
def twins(sources, series, monkeypatch):
    """Depot stocks and Watchlist listings with one common price history; one
    listing is quoted in USD."""
    monkeypatch.setattr(test_watchlist_refresh, "close_of", _wavy)
    days = (DAY - timedelta(days=n) for n in range(420))
    closes = {day: _wavy(day) for day in days if day.weekday() < 5}
    for symbol in DEPOT_SYMBOLS:
        series.add(symbol, closes)
    sheet, yahoo, _ = sources
    yahoo.add("SYNUS", "NMS", "USD", exchangeTimezoneName="America/New_York")
    transport = sheet()
    depot, _, tab = transport.events
    watchlist = payload([
        row(name="Synthetic twin", symbol="SYN2.DE"),
        row(name="Synthetic held", symbol="SAP.DE"),
        row(name="Synthetic US", symbol="SYNUS", exchange="NMS", currency="USD"),
    ])
    transport.events = iter((depot, Response(watchlist), tab))
    return depot


def _save_usd_rate(settings):
    """Store a constant EUR/USD history like the analysis step."""
    index = pd.DatetimeIndex([DAY - timedelta(days=n) for n in range(500, -1, -1)])
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, "EURUSD=X", "prices", pd.DataFrame({"Close": 1.25}, index), DAY, NOW)


def _watchlist_results(settings):
    """The stored held symbols and correlations."""
    with closing(store.open_store(settings.db_path)) as db:
        return (
            store.get_result(db, "watchlist", "", "held", tuple[str, ...]),
            store.get_result(db, "watchlist", "", "correlation", dict[str, tuple[Figure, ...]]),
        )


def test_the_nightly_run_stores_held_listings_and_correlations(
    settings, twins, series, monkeypatch
):
    """AC3 (#366): equal EUR returns correlate fully, also after converting USD."""
    _save_usd_rate(settings)
    run, _ = _full_run(settings, series, monkeypatch)
    assert (run.status, run.error) == ("ok", None)
    held, stored = _watchlist_results(settings)
    assert held.payload == ("SAP.DE", "SYN1.DE", STOCK_1, STOCK_2)
    assert stored.as_of == DAY
    assert stored.payload == dict.fromkeys(("SYN2.DE", "SAP.DE", "SYNUS"), (Figure(Decimal(1)),) * 2)
    # The histories of the Watchlist refresh are enough: no price request for them.
    assert not {"SYN2.DE", "SYNUS", "EURUSD=X"} & {request[0] for request in series.requests}


def test_a_currency_without_a_rate_history_gives_no_correlation(
    settings, twins, series, monkeypatch
):
    """AC3 (#366)."""
    _full_run(settings, series, monkeypatch)
    stored = _watchlist_results(settings)[1].payload
    reason = "Keine gespeicherte Wechselkurs-Historie für USD."
    assert stored["SYNUS"] == (Figure(None, reason),) * 2
    assert stored["SYN2.DE"] == (Figure(Decimal(1)),) * 2


def test_a_complete_sale_releases_the_listing_without_the_risk_step(
    settings, twins, series, monkeypatch
):
    """AC2 (#366): every run that reads the Watchlist renews the held listings."""
    _full_run(settings, series, monkeypatch)
    before = _watchlist_results(settings)
    body = twins.json()
    body["valueRanges"][1]["values"].append(
        ["T00003", 46000, STOCK_2, "Verkauf", 2, "", "", "", 25, "", "", ""])
    daily.build_readonly_session.return_value.events = iter(
        (Response(body), Response(payload([row(symbol="SYN2.DE")])), Response({}, 400)))

    assert main(["daily", "depot-watchlist"]) == 0

    held, correlation = _watchlist_results(settings)
    assert held.payload == ("SYN1.DE", STOCK_1)
    assert correlation == before[1]


def test_a_failing_correlation_keeps_the_old_result_and_publishes(
    settings, twins, series, monkeypatch, caplog
):
    _full_run(settings, series, monkeypatch)
    before = _watchlist_results(settings)[1]
    monkeypatch.setattr(
        watchlist_risk, "watchlist_correlations",
        Mock(side_effect=RuntimeError("synthetic private detail")))
    body = twins.json()
    daily.build_readonly_session.return_value.events = iter(
        (Response(body), Response(payload([row(symbol="SYN2.DE")])), Response({}, 400)))

    with caplog.at_level(logging.WARNING):
        run, publish = _full_run(settings, series, monkeypatch)

    assert (run.status, run.error) == ("partial", watchlist_risk.PARTIAL_MESSAGE)
    publish.assert_called_once()
    assert "synthetic private detail" not in caplog.text
    assert _watchlist_results(settings)[1] == before


@pytest.mark.parametrize(("isin", "held"), [
    ("XX0000000022", ("SAP.DE", "XX0000000022")),
    ("XX0000000011", ("SYN1.DE", "XX0000000011"))])
def test_a_faulty_journal_counts_as_held(isin, held):
    """A rejected or inconsistent row cannot prove a sale."""
    records = (
        Mock(isin="XX0000000011", yahoo_symbol="syn1.de"),
        Mock(isin="XX0000000022", yahoo_symbol="SAP.DE"),
    )
    for ledger, tables in (
        (Mock(holdings={}, invalid=frozenset({isin})), Mock(incomplete=frozenset())),
        (Mock(holdings={}, invalid=frozenset()), Mock(incomplete=frozenset({isin}))),
    ):
        tables.instruments = records
        assert watchlist_risk.held_identifiers(Mock(ledger=ledger, tables=tables)) == held


def test_a_held_security_without_a_yahoo_symbol_is_known_by_its_isin():
    """AC2 (#388): a sold security leaves neither its ISIN nor its symbol."""
    ledger = Mock(
        holdings={STOCK_1: Mock(quantity=1), STOCK_2: Mock(quantity=0)}, invalid=frozenset())
    tables = Mock(incomplete=frozenset(), instruments=(
        Mock(isin=STOCK_1, yahoo_symbol=None), Mock(isin=STOCK_2, yahoo_symbol="SAP.DE")))

    assert watchlist_risk.held_identifiers(Mock(ledger=ledger, tables=tables)) == (STOCK_1,)


def test_runs_hide_only_the_deprecations_inside_yfinance():
    """yfinance shows them again when it is imported, so the order is tested in a new process."""
    code = """
import warnings
from portfolio_dashboard.backend.daily import _hide_yfinance_deprecations

def warn(module, category):
    warnings.warn_explicit(f"{module} {category.__name__}", category, "file.py", 1, module=module, registry={})

import pandas.errors
import yfinance
warn("yfinance.utils", pandas.errors.Pandas4Warning)
_hide_yfinance_deprecations()
warnings.filterwarnings("default", category=DeprecationWarning, module="portfolio_dashboard")
for module in ("yfinance.utils", "portfolio_dashboard.daily"):
    for category in (pandas.errors.Pandas4Warning, UserWarning, FutureWarning):
        warn(module, category)
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    shown = re.findall(r"Warning: (\S+) (\w+)", result.stderr)
    assert shown == [
        ("yfinance.utils", "Pandas4Warning"),  # before the filter: the test sees what it hides
        ("yfinance.utils", "UserWarning"), ("yfinance.utils", "FutureWarning"),
        ("portfolio_dashboard.daily", "Pandas4Warning"),
        ("portfolio_dashboard.daily", "UserWarning"), ("portfolio_dashboard.daily", "FutureWarning"),
    ]


def _depot_and_watchlist_metrics(db_path):
    """Extract period returns, SMA200, 52w distance, momentum, trend and RSI for comparison."""
    with closing(store.open_store(db_path)) as db:
        depot = store.get_result(db, "depot", "", "bundle", DashboardBundle).payload
        watchlist = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle).payload
    depot_tech = depot.technical_signals[0]
    depot_metrics = (
        {period: (values[0].percent, reasons[0]) for period, values in depot.course_performances.items()
         for reasons in (depot.period_reasons[period],)},
        depot_tech.daily_sma200,
        depot_tech.high_52w,
        depot_tech.momentum_12_1,
        depot_tech.trend,
        depot_tech.rsi,
    )
    watch_entry = watchlist.entries[0]
    watch_metrics = (
        {value.period: (value.percent, value.reason) for value in watch_entry.periods},
        watch_entry.daily_sma200,
        watch_entry.high_52w,
        watch_entry.momentum_12_1,
    )
    return depot_metrics, watch_metrics


def _run_depot_watchlist_at(settings, sources, at, *, empty_closes=()):
    """Execute ``depot-watchlist`` at a fixed timestamp with optional empty Yahoo closes."""
    sheet, yahoo, _ = sources
    previous_clock = yahoo.clock
    previous_empty = set(yahoo.empty_closes)
    yahoo.clock = lambda: at
    yahoo.empty_closes = set(empty_closes)
    sheet()
    try:
        with closing(store.open_store(settings.db_path)) as db:
            return daily.run_steps(
                db, settings.db_path, daily.new_run("daily", at), ("depot-watchlist",),
                settings_loader=lambda: settings, clock=lambda: at,
            )
    finally:
        yahoo.clock = previous_clock
        yahoo.empty_closes = previous_empty


def test_ac5_dropped_previous_close_matches_complete_bars_and_logs_counts_only(
    tmp_path, sources, monkeypatch, caplog
):
    """#529 AC5 & AC6: restore dropped Oct 27 close in Depot and Watchlist with one count-only warning."""
    evening = datetime(2026, 10, 27, 22, 15, tzinfo=UTC)  # 23:15 CET
    morning = datetime(2026, 10, 28, 8, 40, tzinfo=UTC)  # 09:40 CET
    dropped = date(2026, 10, 27)
    _, yahoo, coordinators = sources
    # Keep YFinanceProvider and coordinators aligned with the mutable run clock.
    current = [evening]
    provider = partial(YFinanceProvider, ticker_factory=yahoo.factory, clock=lambda: current[0])
    monkeypatch.setattr(local_source, "YFinanceProvider", provider)
    monkeypatch.setattr(
        local_source, "PortfolioRefreshCoordinator",
        partial(PortfolioRefreshCoordinator, clock=lambda: current[0]),
    )
    monkeypatch.setattr(
        watchlist_refresh, "WatchlistRefreshCoordinator",
        partial(WatchlistRefreshCoordinator, clock=lambda: current[0], provider_factory=provider),
    )

    def make_settings(name):
        """Create an isolated SQLite settings instance inside ``tmp_path``."""
        variables = {
            "DEPOT_DB_PATH": str(tmp_path / f"{name}.sqlite"),
            "PORTFOLIO_MODE": "demo",
            "PORTFOLIO_SHEET_ID": "synthetic-source",
            "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
            "PORTFOLIO_PRIVATE_DATA_DIR": "/synthetic/private",
            "PORTFOLIO_FUNDAMENTALS_FILE": "/synthetic/fundamentals.toml",
            "PORTFOLIO_WATCHLIST_RANGE": "Watchlist!A1:J4",
        }
        return load_settings(variables)

    baseline = make_settings("baseline")
    restored = make_settings("restored")

    current[0] = evening
    assert _run_depot_watchlist_at(baseline, sources, evening).status == "ok"
    with caplog.at_level(logging.INFO, logger=daily.__name__):
        assert _run_depot_watchlist_at(restored, sources, evening).status == "ok"
    assert not caplog.records

    current[0] = morning
    assert _run_depot_watchlist_at(baseline, sources, morning).status == "ok"
    with caplog.at_level(logging.INFO, logger=daily.__name__):
        first = _run_depot_watchlist_at(restored, sources, morning, empty_closes={dropped})
    assert (first.status, first.error) == ("ok", None)
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Gespeicherte Schlusskurse ergänzt · Titel=4 · Tage=4"),
    ]
    logged = caplog.records[0].getMessage()
    for forbidden in (*DEPOT_SYMBOLS, *WATCHLIST_SYMBOLS, "Synthetic", "110", "111"):
        assert forbidden not in logged

    restored_metrics = _depot_and_watchlist_metrics(restored.db_path)
    assert restored_metrics == _depot_and_watchlist_metrics(baseline.db_path)
    assert restored_metrics[0][0]["Heute"][0] is not None
    assert restored_metrics[0][1].status is not None
    assert restored_metrics[0][2].percent is not None
    assert restored_metrics[1][0]["Heute"][0] is not None
    # Completed history entered the cache so price_histories() exposes it too.
    cached = next(
        history for instrument, history in coordinators[-1].price_histories().items()
        if instrument.provider_mapping.symbol == DEPOT_SYMBOLS[0]
    )
    assert dropped in {point.session_date for point in cached.points}
    assert [warning.code for warning in cached.warnings] == ["stored_close_used"]

    # A second morning refresh with the same empty bar still keeps the close in SQLite.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=daily.__name__):
        second = _run_depot_watchlist_at(restored, sources, morning, empty_closes={dropped})
    assert (second.status, second.error) == ("ok", None)
    assert [record.getMessage() for record in caplog.records] == [
        "Gespeicherte Schlusskurse ergänzt · Titel=4 · Tage=4",
    ]
    with closing(store.open_store(restored.db_path)) as db:
        closes = store.get_result(db, "live", "", "closes", DailyCloses).payload
    assert all(dropped in days for days in closes.values())
    assert {symbol for _, symbol, _ in closes} == set(DEPOT_SYMBOLS + WATCHLIST_SYMBOLS)


def _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows, *, depot_rows=(), held=False):
    """Serve synthetic Instrumente rows and US Watchlist rows to ``daily depot-watchlist``."""
    depot_payload = _sheet_payload([])
    depot_payload["valueRanges"][0]["values"] = [list(INSTRUMENT_COLUMNS), *instrument_rows]
    depot_payload["valueRanges"][1]["values"].extend(depot_rows)
    watch_payload = payload(watch_rows)
    calendars = local_source.venue_calendars(DAY)
    yahoo = FakeYahoo(calendars, lambda: NOW)
    for item in watch_rows:
        yahoo.add(item[6], item[7], item[8])
    if held:
        yahoo.add("USDEUR=X", "CCY", "EUR")
    provider = partial(YFinanceProvider, ticker_factory=yahoo.factory, clock=lambda: NOW)
    monkeypatch.setattr(local_source, "YFinanceProvider", provider)
    monkeypatch.setattr(
        local_source, "PortfolioRefreshCoordinator", partial(PortfolioRefreshCoordinator, clock=lambda: NOW)
    )
    monkeypatch.setattr(
        watchlist_refresh, "WatchlistRefreshCoordinator",
        partial(WatchlistRefreshCoordinator, clock=lambda: NOW, provider_factory=provider),
    )
    monkeypatch.setattr(local_source, "venue_calendars", lambda _: calendars)
    monkeypatch.setattr(watchlist_refresh, "venue_calendars", lambda _: calendars)
    monkeypatch.setattr(
        "portfolio_dashboard.backend.__main__.run_daily",
        partial(daily.run_daily, clock=lambda: NOW),
    )
    transport = Session(Response(depot_payload), Response(watch_payload), Response({}, 400))
    transport.close = Mock()
    monkeypatch.setattr(daily, "build_readonly_session", Mock(return_value=transport))
    return yahoo


@pytest.mark.parametrize("instrument_rows,expected_form", [
    # AC1: checked matching stock record with share
    ([["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000]], "share"),
    # AC2: checked matching stock record with adr
    ([["XX0000000011", "Synthetic 1", "Aktie", "adr", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000]], "adr"),
    # AC3: unchecked record
    ([["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", ""]], None),
    # AC3: different venue
    ([["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NYQ", "USD", 46000]], None),
    # AC3: different currency
    ([["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "EUR", 46000]], None),
    # AC3: no record at all
    ([], None),
    # AC4: two checked records with the same symbol (different venues/forms)
    ([
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
        ["XX0000000022", "Synthetic 2", "Aktie", "adr", "", "", "Demo", "", "SYN1", "NYQ", "USD", 46000],
    ], None),
    # AC4: second checked record lacks equity_form (excluded from verified_listings)
    ([
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
        ["XX0000000022", "Synthetic 2", "Aktie", "", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
    ], None),
    # One checked and one unchecked record with the same symbol uses the checked one
    ([
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
        ["XX0000000022", "Synthetic 2", "Aktie", "adr", "", "", "Demo", "", "SYN1", "NMS", "USD", ""],
    ], "share"),
])
def test_watchlist_equity_form_from_checked_instrument_record(
    settings, monkeypatch, instrument_rows, expected_form,
):
    """AC1-AC4: Watchlist shares take equity_form only from a unique checked matching record."""
    watch_rows = [row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1")]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        company = store.get_company(db, "SYN1")
    assert company.sources == ("watchlist",)
    assert company.equity_form == expected_form


@pytest.mark.parametrize("depot_form", ["share", "adr"])
def test_depot_and_watchlist_us_share_keeps_depot_equity_form(settings, monkeypatch, depot_form):
    """AC5: a US share in both Depot and Watchlist keeps the Depot listing's equity form."""
    instrument_rows = [
        ["XX0000000011", "Synthetic 1", "Aktie", depot_form, "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
    ]
    depot_rows = [["T00001", 46000, "XX0000000011", "Kauf", 1, "", "", "", 10, "", "", ""]]
    watch_rows = [row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1")]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows, depot_rows=depot_rows, held=True)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        depot = store.get_result(db, "depot", "", "bundle", DashboardBundle).payload
        watchlist = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle).payload
        company = store.get_company(db, "SYN1")
    assert company.sources == ("depot", "watchlist")
    assert company.equity_form == depot_form

    # Even if an instrument record disagreed, the Depot listing's form must win.
    conflicting = "share" if depot_form == "adr" else "adr"
    listings = (VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="XX0000000011",
            trading_venue="NMS",
            quote_unit=QuoteUnit("USD", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "SYN1"),
        ),
        equity_form=EquityForm(depot_form),
        isin="XX0000000011",
    ),)
    records = (InstrumentRecord(
        "XX0000000011", "Synthetic 1", InstrumentType.STOCK, 2,
        equity_form=EquityForm(conflicting), yahoo_symbol="SYN1",
        yahoo_venue="NMS", currency="USD", verified_on=DAY,
    ),)
    with closing(store.open_store(settings.db_path)) as db, db:
        daily._register_companies(db, depot, watchlist, listings, records)
        updated = store.get_company(db, "SYN1")
    assert updated.sources == ("depot", "watchlist")
    assert updated.equity_form == depot_form


def test_watchlist_without_type_registers_from_checked_stock_record(settings, monkeypatch):
    """AC1: an untyped Watchlist share uses the unique checked matching stock record."""
    instrument_rows = [
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
    ]
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=""),
    ]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        company = store.get_company(db, "SYN1")
    assert company is not None
    assert company.sources == ("watchlist",)
    assert company.equity_form == "share"


@pytest.mark.parametrize("kind,form,dist", [
    ("ETF", "", "acc"),
    ("Derivat", "", ""),
])
def test_watchlist_without_type_skips_checked_non_stock(settings, monkeypatch, kind, form, dist):
    """AC2: an untyped Watchlist row matching a checked ETF or derivative is not registered."""
    instrument_rows = [
        ["XX0000000011", "Synthetic 1", kind, form, dist, "", "Demo", "", "SYN1", "NMS", "USD", 46000],
    ]
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=""),
    ]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_company(db, "SYN1") is None


@pytest.mark.parametrize("instrument_rows", [
    # No record at all
    [],
    # Record without check date
    [["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", ""]],
    # Different venue
    [["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NYQ", "USD", 46000]],
    # Different currency
    [["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "EUR", 46000]],
    # Two checked records with the same symbol
    [
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
        ["XX0000000022", "Synthetic 2", "Aktie", "adr", "", "", "Demo", "", "SYN1", "NYQ", "USD", 46000],
    ],
])
def test_watchlist_without_type_skips_unmatched_or_ambiguous_records(
    settings, monkeypatch, instrument_rows,
):
    """AC3: an untyped Watchlist row is not registered without a unique checked match."""
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=""),
    ]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_company(db, "SYN1") is None


@pytest.mark.parametrize("watch_kind,instrument_rows,registered", [
    # Contradicting checked ETF record -> excluded
    (
        "Aktie",
        [["XX0000000011", "Synthetic 1", "ETF", "", "acc", "", "Demo", "", "SYN1", "NMS", "USD", 46000]],
        False,
    ),
    # Contradicting checked derivative record -> excluded
    (
        "Aktie",
        [["XX0000000011", "Synthetic 1", "Derivat", "", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000]],
        False,
    ),
    # Explicit Watchlist ETF contradicts checked stock record -> excluded
    (
        "ETF",
        [["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000]],
        False,
    ),
    # Explicit Watchlist stock without checked record still counts
    ("Aktie", [], True),
])
def test_watchlist_explicit_type_respects_checked_record(
    settings, monkeypatch, watch_kind, instrument_rows, registered,
):
    """AC4: an explicit Watchlist type counts unless it contradicts the checked record."""
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=watch_kind),
    ]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        company = store.get_company(db, "SYN1")
    if registered:
        assert company is not None
        assert company.sources == ("watchlist",)
        assert company.equity_form is None
    else:
        assert company is None


def test_depot_and_watchlist_without_type_stays_one_company(settings, monkeypatch):
    """AC5: an untyped Watchlist row merges with the active Depot listing without overriding it."""
    instrument_rows = [
        ["XX0000000011", "Synthetic 1", "Aktie", "adr", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
    ]
    depot_rows = [["T00001", 46000, "XX0000000011", "Kauf", 1, "", "", "", 10, "", "", ""]]
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=""),
    ]
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows, depot_rows=depot_rows, held=True)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        company = store.get_company(db, "SYN1")
    assert company is not None
    assert company.sources == ("depot", "watchlist")
    assert company.isin == "XX0000000011"
    assert company.equity_form == "adr"
    assert company.exchange == "NMS"
    assert company.currency == "USD"
    assert company.scale == Decimal(1)


def test_watchlist_price_failure_keeps_registered_company_and_analysis(settings, monkeypatch):
    """AC7: a failing Watchlist price keeps an existing company and analysis until row or record disappears."""
    instrument_rows = [
        ["XX0000000011", "Synthetic 1", "Aktie", "share", "", "", "Demo", "", "SYN1", "NMS", "USD", 46000],
        ["XX0000000022", "Synthetic 2", "Aktie", "share", "", "", "Demo", "", "SYN2", "NMS", "USD", 46000],
        ["XX0000000033", "Microsoft", "Aktie", "share", "", "", "Demo", "", "MSFT", "NMS", "USD", 46000],
    ]
    watch_rows = [
        row(name="Synthetic 1", symbol="SYN1", exchange="NMS", currency="USD", ticker="SYN1", kind=""),
    ]
    # Run 1: SYN1 loads price and is registered; store a synthetic analysis result.
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db, db:
        first_run_ids = {run.id for run in _runs(db)}
        assert store.get_company(db, "SYN1") is not None
        assert store.get_company(db, "MSFT").sources == ("default",)
        store.upsert_result(db, store.Result("analysis", "SYN1", "summary", DAY, {"ok": True}))

    # Run 2: SYN1 fails to load price; brand-new SYN2 and default-only MSFT also fail to load price.
    two_rows = watch_rows + [
        row(name="Synthetic 2", symbol="SYN2", exchange="NMS", currency="USD", ticker="SYN2", kind=""),
        row(name="Microsoft", symbol="MSFT", exchange="NMS", currency="USD", ticker="MSFT", kind=""),
    ]
    yahoo = _us_watchlist_sources(monkeypatch, instrument_rows, two_rows)
    yahoo.rejected.update({"SYN1", "SYN2", "MSFT"})
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        second_run = next(run for run in _runs(db) if run.id not in first_run_ids)
        assert second_run.status == "partial"
        assert store.get_company(db, "SYN1") is not None
        assert store.get_result(db, "analysis", "SYN1", "summary", None) is not None
        assert store.get_company(db, "SYN2") is None
        assert store.get_company(db, "MSFT").sources == ("default",)

    # Run 3: metadata mismatch still excludes the Watchlist company.
    yahoo = _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    yahoo.specs["SYN1"]["symbol"] = "SYN-OTHER"
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_company(db, "SYN1") is None
        assert store.get_result(db, "analysis", "SYN1", "summary", None) is None

    # Re-register SYN1, then verify removing its checked record removes company and analysis.
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "SYN1", "summary", DAY, {"ok": True}))
    yahoo = _us_watchlist_sources(monkeypatch, [], watch_rows)
    yahoo.rejected.add("SYN1")
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_company(db, "SYN1") is None
        assert store.get_result(db, "analysis", "SYN1", "summary", None) is None

    # Re-register SYN1, then verify removing the Watchlist row removes company and analysis.
    _us_watchlist_sources(monkeypatch, instrument_rows, watch_rows)
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db, db:
        store.upsert_result(db, store.Result("analysis", "SYN1", "summary", DAY, {"ok": True}))
    _us_watchlist_sources(monkeypatch, instrument_rows, [])
    assert main(["daily", "depot-watchlist"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_company(db, "SYN1") is None
        assert store.get_result(db, "analysis", "SYN1", "summary", None) is None


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ("", None), ("   ", None), ("2024-06-03", date(2024, 6, 3)),
    (" 2024-06-03 ", date(2024, 6, 3)),
])
def test_performance_start_setting_accepts_empty_and_iso_date(tmp_path, raw, expected):
    """AC1/AC2: unset or blank disables the start day; ISO YYYY-MM-DD is parsed and hidden from repr."""
    env = {
        "DEPOT_DB_PATH": str(tmp_path / "master.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
    }
    if raw is not None:
        env["PORTFOLIO_PERFORMANCE_START"] = raw
    loaded = load_settings(env)
    assert loaded.performance_start == expected
    if expected is not None:
        assert expected.isoformat() not in repr(loaded)


@pytest.mark.parametrize("raw", [
    "03.06.2024", "2024-13-01", "20240603", "2024-02-30", "<Startdatum>",
])
def test_performance_start_setting_rejects_invalid_values_without_echo(tmp_path, raw):
    """AC3: invalid dates raise ConfigurationError naming the variable without echoing the value."""
    env = {
        "DEPOT_DB_PATH": str(tmp_path / "master.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PERFORMANCE_START": raw,
    }
    with pytest.raises(ConfigurationError) as error:
        load_settings(env)
    message = str(error.value)
    assert "PORTFOLIO_PERFORMANCE_START" in message
    assert raw not in message


def test_combine_filters_positions_sold_before_start():
    """AC1/AC2/AC5: start cuts figures and excludes earlier closed instruments from metadata."""
    start = date(2024, 6, 3)
    as_of = date(2025, 6, 3)
    txns = (
        Transaction("T1", date(2022, 1, 10), "OLD", TransactionKind.BUY, Decimal(10), 1,
                    amount_eur=Decimal(1000)),
        Transaction("T2", date(2023, 5, 5), "OLD", TransactionKind.SALE, Decimal(10), 2,
                    amount_eur=Decimal(1200), tax_eur=Decimal(0)),
        Transaction("T3", date(2022, 2, 10), "MISS", TransactionKind.BUY, Decimal(1), 3,
                    amount_eur=Decimal(100)),
        Transaction("T4", date(2023, 8, 10), "MISS", TransactionKind.SALE, Decimal(1), 4,
                    amount_eur=Decimal(110), tax_eur=Decimal(0)),
        Transaction("T5", date(2022, 3, 1), "HOLD", TransactionKind.BUY, Decimal(1), 5,
                    amount_eur=Decimal(100)),
        Transaction("T6", date(2022, 4, 1), "EST", TransactionKind.BUY, Decimal(1), 6,
                    amount_eur=Decimal(900)),
    )
    instruments = {
        "OLD": PriceSeries({date(2022, 1, 10): Decimal(100), date(2023, 5, 5): Decimal(120)},
                           {}, estimated=True),
        "HOLD": PriceSeries({
            date(2022, 3, 1): Decimal(100), date(2024, 5, 31): Decimal(400),
            start: Decimal(400), as_of: Decimal(500),
        }, {}),
        "EST": PriceSeries({
            date(2022, 4, 1): Decimal(900), date(2024, 5, 31): Decimal(100),
            start: Decimal(100), as_of: Decimal(100),
        }, {}, estimated=True),
    }
    prices = PerformancePrices(
        instruments=instruments,
        etfs={},
        missing={"MISS": "fehlt", "EUNL.DE": "fehlt"},
        estimated_count=2,
        largest_estimated_share_percent=Decimal("99.9"),
    )
    names = {"OLD": "Old Co", "MISS": "Missing Co", "HOLD": "Hold Co", "EST": "Est Co"}
    values = {"HOLD": Decimal(500), "EST": Decimal(100)}

    full = depot_performance._combine(txns, prices, as_of=as_of, values=values, names=names)
    assert full.start is None
    assert set(full.names) == {"OLD", "MISS", "HOLD", "EST"}
    assert full.estimated == ("EST", "OLD")
    assert full.missing == {"MISS": "fehlt", "EUNL.DE": "fehlt"}
    assert full.largest_estimated_share_percent == Decimal("99.9")

    cut = depot_performance._combine(
        txns, prices, as_of=as_of, values=values, names=names, start=start)
    expected = build_performance(
        txns, as_of=as_of, values=values,
        closes={isin: s.closes for isin, s in instruments.items()},
        etf_closes={symbol: {} for symbol in COMPARISON_ETFS},
        start=start,
    )
    assert cut.start == start
    assert cut.performance == expected
    assert cut.names == {"HOLD": "Hold Co", "EST": "Est Co"}
    assert cut.estimated == ("EST",)
    assert cut.missing == {"EUNL.DE": "fehlt"}
    assert cut.largest_estimated_share_percent == Decimal(20)


def test_combine_excludes_sold_only_estimated_instrument_at_start():
    """AC5: when the only estimated instrument was sold before start, the share becomes zero."""
    start = date(2024, 6, 3)
    as_of = date(2025, 6, 3)
    txns = (
        Transaction("T1", date(2022, 1, 10), "OLD", TransactionKind.BUY, Decimal(1), 1,
                    amount_eur=Decimal(100)),
        Transaction("T2", date(2023, 5, 5), "OLD", TransactionKind.SALE, Decimal(1), 2,
                    amount_eur=Decimal(120), tax_eur=Decimal(0)),
        Transaction("T3", date(2022, 3, 1), "HOLD", TransactionKind.BUY, Decimal(1), 3,
                    amount_eur=Decimal(100)),
    )
    instruments = {
        "OLD": PriceSeries({date(2022, 1, 10): Decimal(100), date(2023, 5, 5): Decimal(120)},
                           {}, estimated=True),
        "HOLD": PriceSeries({date(2022, 3, 1): Decimal(100), date(2024, 5, 31): Decimal(110),
                             as_of: Decimal(120)}, {}),
    }
    prices = PerformancePrices(
        instruments=instruments, etfs={}, missing={},
        estimated_count=1, largest_estimated_share_percent=Decimal(50),
    )
    cut = depot_performance._combine(
        txns, prices, as_of=as_of, values={"HOLD": Decimal(120)},
        names={"OLD": "Old Co", "HOLD": "Hold Co"}, start=start)
    assert cut.estimated == ()
    assert cut.names == {"HOLD": "Hold Co"}
    assert cut.largest_estimated_share_percent == Decimal(0)


def test_combine_keeps_in_transit_and_guards_unavailable_start():
    """In-transit transfers stay active across start; failing cuts yield None for estimated share."""
    start = date(2024, 6, 3)
    as_of = date(2025, 6, 3)
    txns = (
        Transaction("T1", date(2023, 1, 1), "SRC", TransactionKind.BUY, Decimal(1), 1,
                    amount_eur=Decimal(100)),
        Transaction("T2", date(2024, 5, 30), "SRC", TransactionKind.TRANSFER_OUT, Decimal(1), 2),
        Transaction("T3", date(2024, 6, 5), "DST", TransactionKind.TRANSFER_IN, Decimal(1), 3,
                    reference="T2"),
    )
    prices = PerformancePrices(
        instruments={"SRC": PriceSeries({date(2024, 5, 30): Decimal(100)}, {}, estimated=True)},
        etfs={}, missing={"DST": "fehlt"}, estimated_count=1,
        largest_estimated_share_percent=Decimal(100),
    )
    names = {"SRC": "Source", "DST": "Dest"}

    # Missing opening close on DST is not needed because DST arrives after start,
    # but start > as_of and rejected_rows must still keep active metadata and return None share.
    future = depot_performance._combine(
        txns, prices, as_of=date(2024, 6, 1), values={"DST": Decimal(100)},
        names=names, start=start)
    assert future.names == names
    assert future.estimated == ("SRC",)
    assert future.missing == {"DST": "fehlt"}
    assert future.largest_estimated_share_percent is None

    rejected = depot_performance._combine(
        txns, prices, as_of=as_of, values={"DST": Decimal(100)},
        names=names, rejected_rows=1, start=start)
    assert rejected.names == names
    assert rejected.largest_estimated_share_percent is None


def test_nightly_and_step_store_the_configured_performance_start(settings, sources, series, monkeypatch):
    """AC6: step depot-performance and full nightly run persist the same start day and figures."""
    start = date(2026, 6, 3)
    configured = replace(settings, performance_start=start)
    sheet, _, _ = sources

    step_run = daily.run_daily(
        configured, step="depot-performance", clock=lambda: NOW,
        ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (step_run.status, step_run.error) == ("ok", None)
    _, step_result, _ = _results(configured)

    sheet()
    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())
    nightly_run = daily.run_daily(
        configured, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (nightly_run.status, nightly_run.error) == ("ok", None)
    _, nightly_result, _ = _results(configured)

    assert step_result.payload.start == start
    assert nightly_result.payload.start == start
    assert nightly_result.payload == step_result.payload


def _daily_parity_export() -> dict:
    """Build synthetic Sheet tables matching the depot daily fixture plus one derivative."""
    from portfolio_dashboard.sheet_tables import PRICE_COLUMNS, TRANSACTION_COLUMNS

    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                ["XX0000000011", "Synthetic stock 1", "Aktie", "share", "", "", "Core", "", "SYN1.DE", "GER", "EUR", "2026-01-01"],
                ["XX0000000022", "Synthetic stock 2", "Aktie", "share", "", "", "Core", "", "SAP.DE", "GER", "EUR", "2026-01-01"],
                ["XX0000000033", "Synthetic turbo", "Derivat", "", "", "XX0000000011", "Hebel"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", "XX0000000011", "Kauf", 1, "", "", "", 100],
                ["T00002", "2026-01-03", "XX0000000022", "Kauf", 2, "", "", "", 200],
                ["T00003", "2026-01-04", "XX0000000033", "Kauf", 1, "", "", "", 10],
                ["T00004", "2026-01-05", "XX0000000033", "Ausbuchung", 1],
            ],
            "kurse_manuell": [list(PRICE_COLUMNS)],
            "derivate": [list(LEVERAGE_COLUMNS), ["XX0000000033", "Long", 3, 10, 1, 100, 1, 110]],
        },
    }


@pytest.mark.disable_socket
def test_journal_db_daily_matches_sheet_without_google_access(
    tmp_path, sources, series, monkeypatch
):
    """AC2, AC3: journal_db stores the same depot, performance and risk results with zero Google access."""
    from test_journal_source_db import (
        _import_into,
        _normalized_positions,
        _sheet_payload,
    )

    from portfolio_dashboard import sheets_adapter, sheets_session
    from portfolio_dashboard.journal_source import DatabaseJournalSource

    raw = _daily_parity_export()
    tables = raw["tables"]
    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    private_dir = tmp_path / "private_journal"
    private_dir.mkdir(mode=0o700)
    journal_db = private_dir / "journal.db"
    _import_into(journal_db, raw)

    # Guard: stub non-journal steps so both runs finish cleanly and compare only depot/perf/risk.
    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())
    sheet_transport = Session(
        Response(_sheet_payload((tables["instrumente"], tables["transaktionen"], tables["kurse_manuell"]))),
        Response(_sheet_payload((tables["derivate"],))),
    )
    sheet_transport.close = Mock()
    monkeypatch.setattr(daily, "build_readonly_session", Mock(return_value=sheet_transport))
    sheet_settings = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "sheet_ok.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
    })
    sheet_run = daily.run_daily(
        sheet_settings, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (sheet_run.status, sheet_run.error) == ("ok", None)

    # Run 2: journal_db with NO Sheet settings and strict Google/credentials guards.
    for key in (
        "PORTFOLIO_SHEET_ID",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE",
        "PORTFOLIO_WATCHLIST_RANGE",
    ):
        monkeypatch.delenv(key, raising=False)

    def fail_google(*_args, **_kwargs):
        pytest.fail("Google session or Sheet reader must not be used for journal_db")

    monkeypatch.setattr(daily, "build_readonly_session", fail_google)
    monkeypatch.setattr(sheets_session, "build_readonly_session", fail_google)
    monkeypatch.setattr(sheets_adapter, "JournalSheetsReader", fail_google)
    monkeypatch.setattr(sheets_adapter, "read_leverage", fail_google)
    for loader in ("from_service_account_file", "from_service_account_info"):
        monkeypatch.setattr(f"google.oauth2.service_account.Credentials.{loader}", fail_google)
    monkeypatch.setattr(
        "google.auth.transport.requests.AuthorizedSession.request", fail_google
    )

    read_calls = 0
    original_read = DatabaseJournalSource.read_journal

    def spy_read(self, attempted_at):
        nonlocal read_calls
        read_calls += 1
        return original_read(self, attempted_at)

    monkeypatch.setattr(DatabaseJournalSource, "read_journal", spy_read)

    db_settings = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "db_ok.sqlite"),
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(journal_db),
    })
    db_run = daily.run_daily(
        db_settings, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (db_run.status, db_run.error) == ("ok", None)
    assert read_calls == 1  # one journal read per run shared by depot, performance, risk, companies

    with closing(store.open_store(sheet_settings.db_path)) as sdb, closing(
        store.open_store(db_settings.db_path)
    ) as ddb:
        s_depot = store.get_result(sdb, "depot", "", "bundle", DashboardBundle).payload
        d_depot = store.get_result(ddb, "depot", "", "bundle", DashboardBundle).payload
        sheet_positions = _normalized_positions(s_depot.snapshot.positions)
        # A missing Sheet candidate is a Sheet diagnostic, even with a usable provider quote.
        assert all(
            [(w.code, w.field) for w in position.warnings] == [("missing_price", "kurse_manuell")]
            for position in sheet_positions
        )
        assert _normalized_positions(d_depot.snapshot.positions) == [
            replace(position, warnings=()) for position in sheet_positions
        ]
        assert d_depot.valuation.total_eur == s_depot.valuation.total_eur
        assert {p.position.instrument.instrument_id: p.amount_eur for p in d_depot.valuation.positions} == {
            p.position.instrument.instrument_id: p.amount_eur for p in s_depot.valuation.positions
        }
        assert store.get_result(ddb, "depot", "", "performance", DepotPerformance).payload == (
            store.get_result(sdb, "depot", "", "performance", DepotPerformance).payload
        )
        assert store.get_result(ddb, "depot", "", "risk", DepotRisk).payload == (
            store.get_result(sdb, "depot", "", "risk", DepotRisk).payload
        )
        d_watchlist = store.get_result(ddb, "watchlist", "", "bundle", WatchlistBundle).payload
        assert d_watchlist.available is True and d_watchlist.entries == ()
        assert {row["key"] for row in ddb.execute("SELECT key FROM companies")} == (
            set(DEPOT_SYMBOLS) | {company.symbol for company in DEFAULT_COMPANIES}
        )


@pytest.mark.disable_socket
def test_journal_db_daily_watchlist_held_and_missing_leverage_match_sheet(
    tmp_path, sources, series, monkeypatch
):
    """AC1, AC2, AC4, AC5 (#493): watchlist, held filter and missing leverage match Sheet in one snapshot."""
    from test_journal_source_db import _import_into, _sheet_payload

    from portfolio_dashboard import journal_source
    from portfolio_dashboard.models import SnapshotStatus
    from portfolio_dashboard.sheet_tables import PRICE_COLUMNS, TRANSACTION_COLUMNS
    from portfolio_dashboard.watchlist_quotes import (
        WatchlistEntryStatus,
        WatchlistOrigin,
    )
    from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS, OPTIONAL_HEADERS
    from portfolio_dashboard.watchlist_view import is_candidate

    wl_headers = [*BASIC_HEADERS, *OPTIONAL_HEADERS]
    wl_rows = [
        ["Synthetic stock 1", "100,00", "1,0", "1,00", "SYN1", "Aktie", "SYN1.DE", "GER", "EUR", "Core", "XX0000000011"],
        ["Synthetic stock 2", "200,00", "-0,5", "-1,00", "SAP", "Aktie", "SAP.DE", "GER", "EUR", "Core", "XX0000000022"],
        ["Synthetic watch only", "50,00", "0,5", "0,25", "", "Aktie", "", "", "", "Watch", "XX0000000044"],
    ]
    raw = {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                ["XX0000000011", "Synthetic stock 1", "Aktie", "share", "", "", "Core", "", "SYN1.DE", "GER", "EUR", "2026-01-01"],
                ["XX0000000022", "Synthetic stock 2", "Aktie", "share", "", "", "Core", "", "SAP.DE", "GER", "EUR", "2026-01-01"],
                ["XX0000000033", "Synthetic turbo", "Derivat", "", "", "XX0000000011", "Hebel"],
                ["XX0000000044", "Synthetic watch only", "Aktie", "share", "", "", "Watch"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", "XX0000000011", "Kauf", 1, "", "", "", 100],
                ["T00002", "2026-01-03", "XX0000000033", "Kauf", 1, "", "", "", 10],
            ],
            "kurse_manuell": [list(PRICE_COLUMNS)],
            "derivate": [list(LEVERAGE_COLUMNS)],
            "watchlist": [wl_headers, *wl_rows],
        },
    }
    tables = raw["tables"]
    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    private_dir = tmp_path / "private_wl_daily"
    private_dir.mkdir(mode=0o700)
    journal_db = private_dir / "journal.db"
    _import_into(journal_db, raw)

    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())

    sheet_transport = Session(
        Response(_sheet_payload((tables["instrumente"], tables["transaktionen"], tables["kurse_manuell"]))),
        Response(payload(wl_rows, wl_headers)),
        Response(_sheet_payload((tables["derivate"],))),
    )
    sheet_transport.close = Mock()
    monkeypatch.setattr(daily, "build_readonly_session", Mock(return_value=sheet_transport))
    sheet_settings = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "sheet_wl.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_WATCHLIST_RANGE": "Watchlist!A4:K20",
    })
    sheet_run = daily.run_daily(
        sheet_settings, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (sheet_run.status, sheet_run.error) == ("ok", None)

    for key in ("PORTFOLIO_SHEET_ID", "PORTFOLIO_SHEETS_CREDENTIALS_FILE", "PORTFOLIO_WATCHLIST_RANGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        daily, "build_readonly_session", lambda *_: pytest.fail("Google session opened"),
    )
    snapshot_reads = 0
    original_read = journal_source._read_database_snapshot

    def spy_snapshot(path):
        nonlocal snapshot_reads
        snapshot_reads += 1
        return original_read(path)

    monkeypatch.setattr(journal_source, "_read_database_snapshot", spy_snapshot)
    db_settings = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "db_wl.sqlite"),
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(journal_db),
    })
    db_run = daily.run_daily(
        db_settings, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert (db_run.status, db_run.error) == ("ok", None)
    assert snapshot_reads == 1

    with closing(store.open_store(sheet_settings.db_path)) as sdb, closing(
        store.open_store(db_settings.db_path)
    ) as ddb:
        s_wl = store.get_result(sdb, "watchlist", "", "bundle", WatchlistBundle).payload
        d_wl = store.get_result(ddb, "watchlist", "", "bundle", WatchlistBundle).payload
        assert d_wl.snapshot.status is SnapshotStatus.COMPLETE
        s_by_isin = {entry.item.isin: entry for entry in s_wl.entries}
        d_by_isin = {entry.item.isin: entry for entry in d_wl.entries}
        assert set(d_by_isin) == set(s_by_isin)
        for isin in ("XX0000000011", "XX0000000022"):
            assert d_by_isin[isin].item.mapping == s_by_isin[isin].item.mapping
            assert d_by_isin[isin].price == s_by_isin[isin].price
            assert d_by_isin[isin].periods == s_by_isin[isin].periods
            assert d_by_isin[isin].item.sheet_price.status is ValueStatus.MISSING
            assert d_by_isin[isin].item.sheet_change_percent_points is None
        prov = d_by_isin["XX0000000044"]
        assert prov.status is WatchlistEntryStatus.UNAVAILABLE
        assert prov.price is None and prov.price_origin is WatchlistOrigin.NONE
        assert prov.period("Heute").percent is None

        s_held = store.get_result(sdb, "watchlist", "", "held", tuple[str, ...]).payload
        d_held = store.get_result(ddb, "watchlist", "", "held", tuple[str, ...]).payload
        assert d_held == s_held
        assert is_candidate(d_by_isin["XX0000000011"], d_held) is is_candidate(
            s_by_isin["XX0000000011"], s_held
        ) is False

        s_risk = store.get_result(sdb, "depot", "", "risk", DepotRisk).payload
        d_risk = store.get_result(ddb, "depot", "", "risk", DepotRisk).payload
        assert d_risk == s_risk
        assert d_risk.risk.leverage_eur.value is None


def test_journal_db_unavailable_fails_without_path_and_keeps_snapshot(
    tmp_path, sources, series, monkeypatch
):
    """AC4: an unavailable journal database fails safely, keeps the last snapshot and hides its path."""
    from test_journal_source_db import _import_into

    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    for key in ("PORTFOLIO_SHEET_ID", "PORTFOLIO_SHEETS_CREDENTIALS_FILE", "PORTFOLIO_WATCHLIST_RANGE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        daily, "build_readonly_session", lambda *_: pytest.fail("Google session opened"),
    )

    private_dir = tmp_path / "private_unavailable"
    private_dir.mkdir(mode=0o700)
    journal_db = private_dir / "secret_journal.sqlite"
    _import_into(journal_db, _daily_parity_export())
    for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
        monkeypatch.setattr(daily, name, Mock(return_value=True))
    monkeypatch.setattr(daily, "refresh_analysis_results", Mock())

    settings_db = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "master_db.sqlite"),
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(journal_db),
    })
    ok_run = daily.run_daily(
        settings_db, clock=lambda: NOW, ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert ok_run.status == "ok"
    with closing(store.open_store(settings_db.db_path)) as db:
        before = {
            table: [tuple(r) for r in db.execute(f"SELECT * FROM {table}")]
            for table in ("results", "snapshots", "companies")
        }

    # Remove the database file so the next run hits JournalDbError.
    journal_db.unlink()
    publish = Mock()
    failed_run = daily.run_daily(
        settings_db, clock=lambda: NOW, publish=publish,
        ticker_factory=series.ticker, sleep=lambda _: None,
    )
    publish.assert_not_called()
    assert failed_run.status == "failed"
    assert failed_run.error is not None
    assert "Journaldatenbank" in failed_run.error
    assert str(journal_db) not in failed_run.error
    assert journal_db.name not in failed_run.error
    assert str(private_dir) not in failed_run.error
    with closing(store.open_store(settings_db.db_path)) as db:
        after = {
            table: [tuple(r) for r in db.execute(f"SELECT * FROM {table}")]
            for table in ("results", "snapshots", "companies")
        }
    assert after == before


def test_journal_db_partial_reason_names_source(tmp_path, sources, series, monkeypatch):
    """Run status partial wording names the Journaldatenbank instead of Sheet."""
    from test_journal_source_db import _import_into

    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    private_dir = tmp_path / "private_partial"
    private_dir.mkdir(mode=0o700)
    journal_db = private_dir / "journal.db"
    _import_into(journal_db, _daily_parity_export())
    monkeypatch.setattr(
        daily, "build_readonly_session", lambda *_: pytest.fail("Google session opened"),
    )
    # Force one quote failure so _partial(depot, None) is True.
    sources[1].specs["SYN1.DE"]["quote"] = None
    settings_db = load_settings({
        "DEPOT_DB_PATH": str(tmp_path / "master_partial.sqlite"),
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(journal_db),
    })
    run = daily.run_daily(
        settings_db, step="depot-watchlist", clock=lambda: NOW,
        ticker_factory=series.ticker, sleep=lambda _: None,
    )
    assert run.status == "partial"
    assert run.error == "Journaldatenbank- oder Kursdaten sind unvollständig."
