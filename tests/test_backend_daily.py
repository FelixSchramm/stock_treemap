"""Offline tests of the daily CLI, coordination, persistence and process lock."""

import logging
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from unittest.mock import Mock

import pytest
from test_performance_prices import Yahoo
from test_refresh import _sheet_payload
from test_watchlist_refresh import FakeYahoo, Response, Session, payload, row

from portfolio_dashboard import local_source, watchlist_refresh
from portfolio_dashboard.backend import __main__ as backend_cli
from portfolio_dashboard.backend import daily, depot_performance, lock, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.live_data import DailyCloses
from portfolio_dashboard.backend.performance_prices import (
    COMPARISON_ETFS,
    SPLIT_REASON,
)
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import ConfigurationError, Mode, parse_watchlist_range
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.market_data import YFinanceProvider
from portfolio_dashboard.models import ValueStatus
from portfolio_dashboard.performance import DepotPerformance, Figure
from portfolio_dashboard.refresh import DashboardBundle, PortfolioRefreshCoordinator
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

    def build_depot(config, session):
        """Capture the real coordinator so AC1 can compare persisted and computed bundles."""
        coordinator = build(config, session=session)
        coordinators.append(coordinator)
        return coordinator

    monkeypatch.setattr(daily, "build_local_coordinator", build_depot)

    def sheet(fail=None):
        """Install a fresh session with an optional HTTP failure for one scope."""
        transport = Session(
            Response(depot_payload, 503 if fail == "depot" else 200),
            Response(watch_payload, 503 if fail == "watchlist" else 200),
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
    depot, watchlist = transport.events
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
    with caplog.at_level(logging.WARNING):
        run = daily.run_daily(
            settings, clock=lambda: later, publish=publish,
            ticker_factory=series.ticker, sleep=lambda _: None,
        )
    assert (run.status, run.error) == ("partial", depot_performance.PARTIAL_MESSAGE)
    publish.assert_called_once()
    assert "synthetic private detail" not in caplog.text
    bundle, after, _ = _results(settings)
    assert bundle.as_of == later.date()
    assert after == before and after.as_of == DAY
    daily.refresh_markets.assert_called_once()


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
