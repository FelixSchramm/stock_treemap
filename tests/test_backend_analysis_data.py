"""Offline coverage of the daily analysis step and its SQLite data contract."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
from pandas.testing import assert_frame_equal, assert_series_equal
from test_edgar import CIK, companyfacts, fact, instant
from yfinance.exceptions import YFRateLimitError

from portfolio_dashboard import edgar
from portfolio_dashboard.analysis_bundle import build_bundle
from portfolio_dashboard.backend import analysis_codec, analysis_data, daily, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.analysis_store import (
    bundle_from_store,
    save_dataset,
)
from portfolio_dashboard.backend.settings import BackendSettings, load_settings
from portfolio_dashboard.config import (
    AppConfig,
    CacheTTLs,
    ConfigurationError,
    LoginConfig,
    Mode,
    Provider,
    SourceConfig,
)
from portfolio_dashboard.exploration import data
from portfolio_dashboard.exploration.charts import AnalysisUnavailable, build
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.web.views.adhoc import facts_view

WEDNESDAY = datetime(2026, 12, 16, 10, tzinfo=UTC)
BERLIN_SUNDAY = datetime(2026, 12, 19, 23, 30, tzinfo=UTC)
BAR_DAY = date(2026, 12, 15)
A, B, C = "SYNTH-A", "SYNTH-B", "SYNTH-C"
FRAME = pd.DataFrame({"row": [1.25]})
HISTORY = pd.DataFrame(
    {"Open": [2.67], "High": [3.25], "Low": [2.1], "Close": [3.12], "Adj Close": [3.01], "Volume": [120]},
    index=pd.DatetimeIndex([BAR_DAY], name="Date", tz="America/New_York"),
)


class FakeClock:
    """Advance only when a scripted request or sleep moves the clock."""

    def __init__(self, now):
        """Start at an explicit aware instant."""
        self.now = now
        self.sleeps = []

    def __call__(self):
        """Return the current UTC time."""
        return self.now

    def sleep(self, seconds):
        """Record and simulate the requested wait."""
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


class FakeYahoo:
    """Provide independent resources and log each provider operation."""

    def __init__(self, clock, faults=None, *, exchange="GER", currency="EUR"):
        """Use optional per-resource fault callbacks."""
        self.clock = clock
        self.faults = faults or {}
        self.calls = []
        self.exchange, self.currency = exchange, currency

    def ticker(self, symbol):
        """Build a synthetic ticker of the requested symbol."""
        def read(name, value):
            """Record one provider call and apply its scripted behavior."""
            self.calls.append((symbol, name, self.clock()))
            callback = self.faults.get((symbol, name), self.faults.get(name))
            return value if callback is None else callback(value)

        class Ticker:
            """Supply the provider attributes used by exploration."""

            @property
            def info(self_):
                """Read the listing verification data."""
                return read("info", {"symbol": symbol, "exchange": self.exchange,
                                     "currency": self.currency, "quoteType": "EQUITY"})

            def history(self_, *, period, auto_adjust, timeout):
                """Read the unadjusted ten-year daily bars."""
                assert (period, auto_adjust, timeout) == ("10y", False, 15)
                return read("prices", HISTORY)

            def get_earnings_dates(self_, *, limit):
                """Return a dated earnings observation."""
                assert limit == 48
                return read("earnings", pd.DataFrame({"Reported EPS": [1.25]},
                            index=pd.DatetimeIndex(["2026-12-15 17:00"], tz="America/New_York")))

            def get_valuation_measures(self_, *, periods):
                """Return provider valuation history."""
                assert periods is None
                return read("valuation", FRAME)

            def option_chain(self_, expiry):
                """Read the calls for one expiry."""
                return SimpleNamespace(calls=read(expiry, FRAME))

            def __getattr__(self_, name):
                """Cover the remaining lazy ticker properties."""
                resource = {
                    "income_stmt": "income", "quarterly_income_stmt": "quarter_income",
                    "balance_sheet": "balance", "cashflow": "cash", "quarterly_cashflow": "quarter_cash",
                    "analyst_price_targets": "targets", "upgrades_downgrades": "actions",
                    "insider_transactions": "insiders", "institutional_holders": "holders",
                    "major_holders": "major", "earnings_estimate": "estimates",
                    "revenue_estimate": "revenue_estimates", "sec_filings": "filings",
                }.get(name, name)
                value = {
                    "dividends": pd.Series(dtype=float, name="Dividends"),
                    "targets": {"mean": 3.25},
                    "filings": [{"date": BAR_DAY, "form": "10-K"}],
                    "options": ("2026-12-23", "2026-12-26", "2027-01-15", "2027-03-16"),
                }.get(resource, FRAME)
                return read(resource, value)

        return Ticker()


def make_settings(tmp_path):
    """Use a private temporary master database and synthetic settings."""
    return BackendSettings(tmp_path / "master.sqlite", AppConfig(
        Mode.LOCAL, SourceConfig(), Provider.YFINANCE, CacheTTLs(), LoginConfig(),
    ))


@pytest.fixture
def settings(tmp_path):
    """Provide fresh backend settings to each test."""
    return make_settings(tmp_path)


def register(settings, *keys, exchange="GER", currency="EUR", scale=Decimal(1), equity_form="share"):
    """Write verified synthetic companies to the registry."""
    with closing(store.open_store(settings.db_path)) as db, db:
        for key in keys:
            store.upsert_company(db, store.Company(
                key, key, None, f"Synthetic {key}", "stock", currency, exchange,
                ("default",), scale, equity_form,
            ))


def run(settings, clock, yahoo, **kwargs):
    """Execute a real run using the fake clock and provider."""
    kwargs.setdefault("step", "analysis-data")
    return daily.run_daily(settings, clock=clock, sleep=clock.sleep, ticker_factory=yahoo.ticker, **kwargs)


def store_demo_bundle(settings, expected):
    """Seed the analysis store with all datasets of the synthetic demo company."""
    key = expected["symbol"]
    stamp = datetime.fromisoformat(expected["retrieved_at"])
    register(settings, key, exchange=expected["exchange"], currency=expected["currencies"][key])
    metadata = {k: v for k, v in expected.items() if k not in {
        *data.DATASET_NAMES, "info", "options", "segments", "sec_events", "prices",
    }} | {"price_keys": {symbol: symbol for symbol in expected["prices"]}}
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, key, "bundle", metadata, stamp.date(), stamp)
        for name in expected.keys() - metadata.keys() - {"prices"}:
            save_dataset(db, key, name, expected[name], stamp.date(), stamp)
        for symbol, frame in expected["prices"].items():
            save_dataset(db, symbol, "prices", frame, frame.index[-1].date(), stamp)

def test_demo_bundle_round_trip(settings):
    """AC1: rebuild every demo value, including full pandas axes and SEC events."""
    expected = demo_bundle()
    store_demo_bundle(settings, expected)
    key = expected["symbol"]
    with closing(store.open_store(settings.db_path)) as db:
        encoded = store.get_dataset(db, key, "earnings", None).payload["frame"]
        assert encoded["index"]["tz"] == "America/New_York"
        assert encoded["split"] == expected["earnings"].to_json(
            orient="split", date_format="iso", date_unit="ns", double_precision=15,
        )
        actual = bundle_from_store(db, key)
    assert actual.keys() == expected.keys()
    for key, value in expected.items():
        if isinstance(value, pd.DataFrame):
            assert_frame_equal(actual[key], value)
        elif isinstance(value, pd.Series):
            assert_series_equal(actual[key], value)
        elif key in {"prices", "options"}:
            assert actual[key].keys() == value.keys()
            for name, frame in value.items():
                assert_frame_equal(actual[key][name], frame)
        else:
            assert actual[key] == value


def test_split_frame_preserves_timezone_and_nanosecond_cells():
    """Round-trip timestamps across an offset change and preserve their precision."""
    index = pd.DatetimeIndex(
        ["2026-03-08T06:59:59.123456789Z", "2026-03-08T07:00:00.987654321Z"],
        dtype="datetime64[ns, UTC]",
    ).tz_convert("America/New_York")
    frame = pd.DataFrame({"timestamp": index}, index=index)
    assert_frame_equal(analysis_codec.unpack(analysis_codec.pack(frame)), frame)


def test_option_expiry_order_survives_storage(settings):
    """Keep the existing time-of-day selection and valid empty call frames."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    expiries = ("2026-12-23", "2027-01-14", "2027-01-15", "2027-01-16")
    yahoo = FakeYahoo(clock, {"options": lambda _: expiries, expiries[0]: lambda frame: frame.iloc[:0]})
    assert run(settings, clock, yahoo).status == "ok"
    expected_order = [expiries[0], expiries[3], expiries[2]]
    assert [name for symbol, name, _ in yahoo.calls if symbol == A and name in expiries] == expected_order
    with closing(store.open_store(settings.db_path)) as db:
        chains = bundle_from_store(db, A)["options"]
        assert list(chains) == expected_order
        assert_frame_equal(chains[expiries[0]], FRAME.iloc[:0])


def test_daily_analysis_prunes_attempts_without_removing_last_good_data(settings):
    """Apply the store's 90-day attempt retention during the command that writes attempts."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    cutoff = WEDNESDAY - timedelta(days=90)
    old = cutoff - timedelta(seconds=1)
    recent = WEDNESDAY - timedelta(days=1)
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, A, "income", FRAME, old.date(), old)
        store.record_fetch_failure(db, A, "income", cutoff, "provider_error")
        # A recent lasting failure prevents catch-up so the test asserts retention, not a refetch.
        store.record_fetch_failure(db, A, "income", recent, "provider_empty")
    assert run(settings, clock, FakeYahoo(clock)).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        assert [f.attempted_at for f in store.get_fetches(db, A, "income")] == [cutoff, recent]
        assert_frame_equal(bundle_from_store(db, A)["income"], FRAME)
        assert store.get_dataset(db, A, "income", None).fetched_at == old


def test_income_failure_preserves_last_good_and_daily_run_is_partial(settings, caplog):
    """AC2: retain B's old income and commit A's independent datasets and prices."""
    register(settings, A, B)
    clock = FakeClock(BERLIN_SUNDAY)
    before = clock() - timedelta(days=7)
    old = pd.DataFrame({"row": [17.25]})
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, B, "income", old, before.date(), before)
    yahoo = FakeYahoo(clock, {(B, "income"): Mock(side_effect=RuntimeError("private synthetic response"))})
    with caplog.at_level("INFO", logger=analysis_data.__name__):
        result = run(settings, clock, yahoo)
    assert result.status == "partial"
    assert "private synthetic response" not in caplog.text
    assert len(caplog.records) == 2
    assert "fehlgeschlagen=income" in caplog.text
    assert B not in caplog.text
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_run(db, result.id) == result
        bundle = bundle_from_store(db, A)
        assert_frame_equal(bundle["income"], FRAME)
        assert_series_equal(bundle["dividends"], pd.Series(dtype=float, name="Dividends"))
        assert bundle["filings"] == [{"date": BAR_DAY, "form": "10-K"}]
        assert set(bundle["options"]) == {"2026-12-26", "2027-01-15", "2027-03-16"}
        assert set(bundle["prices"]) == {A, *data.BENCHMARKS, "EURUSD=X"}
        assert store.get_price(db, A, BAR_DAY) == store.Price(
            A, BAR_DAY, Decimal("2.67"), Decimal("3.25"), Decimal("2.1"),
            Decimal("3.12"), Decimal("3.01"), 120,
        )
        assert_frame_equal(bundle_from_store(db, B)["income"], old)
        assert store.get_dataset(db, B, "income", None).fetched_at == before
        failure = store.latest_fetch(db, B, "income")
        assert (failure.status, failure.reason) == ("failed", "provider_error")
    calls = Counter((symbol, name) for symbol, name, _ in yahoo.calls)
    assert calls[B, "income"] == 1
    assert {s: calls[s, "prices"] for s in data.extra_symbols(("EUR",))} == dict.fromkeys(data.extra_symbols(("EUR",)), 1)
    for (prior, _, t1), (symbol, _, t2) in zip(yahoo.calls, yahoo.calls[1:]):
        assert (t2 - t1).total_seconds() >= (2 if prior == A and symbol == B else 1)


_YAHOO_WEEKLY = analysis_data._WEEKLY - {"edgar_fundamentals"}


def _seed_weekly(settings, key, stamp, names=_YAHOO_WEEKLY):
    """Store recent successful weekly datasets for a synthetic company."""
    with closing(store.open_store(settings.db_path)) as db, db:
        for name in names:
            value = pd.Series(dtype=float, name="Dividends") if name == "dividends" else (
                pd.DataFrame({"Reported EPS": [1.0]},
                             index=pd.DatetimeIndex(["2026-12-01 17:00"], tz="America/New_York"))
                if name == "earnings" else FRAME
            )
            save_dataset(db, key, name, value, stamp.date(), stamp)


@pytest.mark.parametrize("earnings", [None, "2026-12-14 17:00", "2026-12-15 23:30"])
def test_berlin_run_calendar_and_local_earnings_date(settings, earnings):
    """AC3: with fresh weekly attempts, Wednesday refreshes only after A's prior local earnings day."""
    register(settings, A, B)
    now = WEDNESDAY.replace(hour=0) - timedelta(minutes=30)  # Tuesday UTC, Wednesday Berlin.
    clock = FakeClock(now)
    for key in (A, B):
        _seed_weekly(settings, key, now - timedelta(days=1))
    expected = {(A, name) for name in _YAHOO_WEEKLY} if earnings and "12-15" in earnings else set()
    if earnings is not None:
        frame = pd.DataFrame({"Reported EPS": [None]}, index=pd.DatetimeIndex([earnings], tz="America/New_York"))
        with closing(store.open_store(settings.db_path)) as db, db:
            save_dataset(db, A, "earnings", frame, BAR_DAY, now - timedelta(days=1))
    yahoo = FakeYahoo(clock)
    assert run(settings, clock, yahoo).status == "ok"
    assert {(symbol, name) for symbol, name, _ in yahoo.calls if name in _YAHOO_WEEKLY} == expected


def test_weekly_catch_up_fetches_missing_datasets_on_wednesday(settings):
    """AC1: a new share fetches and stores weekly datasets on its first weekday run."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock)
    assert run(settings, clock, yahoo).status == "ok"
    called = {name for symbol, name, _ in yahoo.calls if symbol == A}
    assert {"income", "balance", "cash", "valuation"} <= called
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        for name in ("income", "balance", "cash", "valuation"):
            assert_frame_equal(bundle[name], FRAME)


def test_weekly_catch_up_skips_recent_successes_and_fetches_daily(settings):
    """AC2: recent successful weekly datasets are skipped while daily datasets still refresh."""
    register(settings, A)
    _seed_weekly(settings, A, WEDNESDAY)
    friday = WEDNESDAY + timedelta(days=2)
    clock = FakeClock(friday)
    yahoo = FakeYahoo(clock)
    assert run(settings, clock, yahoo).status == "ok"
    called = {name for symbol, name, _ in yahoo.calls if symbol == A}
    assert not (called & _YAHOO_WEEKLY)
    assert {"info", "prices", "targets", "options"} <= called


@pytest.mark.parametrize("reason", [
    "yahoo_rate_limited", "access_restricted", "timeout", "provider_error",
])
def test_weekly_catch_up_retries_passing_failure_only(settings, reason):
    """AC3: a passing failure retries the affected weekly dataset on the next day."""
    register(settings, A)
    _seed_weekly(settings, A, WEDNESDAY)
    with closing(store.open_store(settings.db_path)) as db, db:
        store.record_fetch_failure(
            db, A, "income", WEDNESDAY + timedelta(minutes=1), reason,
            rate_limited=(reason == "yahoo_rate_limited"),
        )
    thursday = WEDNESDAY + timedelta(days=1)
    clock = FakeClock(thursday)
    yahoo = FakeYahoo(clock)
    assert run(settings, clock, yahoo).status == "ok"
    called = {name for symbol, name, _ in yahoo.calls if symbol == A and name in _YAHOO_WEEKLY}
    assert called == {"income"}


def test_weekly_catch_up_waits_for_sunday_after_lasting_failure(settings):
    """AC4: a lasting failure such as provider_empty is skipped midweek and retried on Sunday."""
    register(settings, A)
    _seed_weekly(settings, A, WEDNESDAY)
    with closing(store.open_store(settings.db_path)) as db, db:
        store.record_fetch_failure(db, A, "estimates", WEDNESDAY + timedelta(minutes=1), "provider_empty")
    thursday = WEDNESDAY + timedelta(days=1)
    yahoo_thu = FakeYahoo(FakeClock(thursday))
    assert run(settings, yahoo_thu.clock, yahoo_thu).status == "ok"
    assert not ({n for s, n, _ in yahoo_thu.calls if s == A and n in _YAHOO_WEEKLY})
    sunday = WEDNESDAY + timedelta(days=4)
    yahoo_sun = FakeYahoo(FakeClock(sunday))
    assert run(settings, yahoo_sun.clock, yahoo_sun).status == "ok"
    assert "estimates" in {n for s, n, _ in yahoo_sun.calls if s == A}


@pytest.mark.parametrize("attempt_at,run_at,due", [
    (datetime(2026, 12, 7, 10, tzinfo=UTC), datetime(2026, 12, 12, 10, tzinfo=UTC), False),
    (datetime(2026, 12, 7, 10, tzinfo=UTC), datetime(2026, 12, 14, 10, tzinfo=UTC), True),
    # 2026-12-07 23:30 UTC is Tuesday 2026-12-08 in Berlin -> only 6 Berlin calendar days on 2026-12-14.
    (datetime(2026, 12, 7, 23, 30, tzinfo=UTC), datetime(2026, 12, 14, 10, tzinfo=UTC), False),
])
def test_weekly_catch_up_respects_seven_berlin_calendar_days(settings, attempt_at, run_at, due):
    """AC5: catch-up triggers at seven Berlin calendar days, not earlier."""
    register(settings, A)
    _seed_weekly(settings, A, attempt_at)
    clock = FakeClock(run_at)
    yahoo = FakeYahoo(clock)
    assert run(settings, clock, yahoo).status == "ok"
    called = {name for symbol, name, _ in yahoo.calls if symbol == A and name in _YAHOO_WEEKLY}
    assert called == (_YAHOO_WEEKLY if due else set())


def test_five_throttles_stop_the_phase(settings, caplog):
    """AC4: count both attempts, stop immediately on the fifth and mark the remaining companies."""
    register(settings, A, B, C, "SYNTH-D")
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, {"info": Mock(side_effect=YFRateLimitError())})
    with caplog.at_level("INFO", logger=analysis_data.__name__):
        assert run(settings, clock, yahoo).status == "partial"
    assert [(s, n) for s, n, _ in yahoo.calls] == [(A, "info")] * 2 + [(B, "info")] * 2 + [(C, "info")]
    assert clock.sleeps == [60, 2, 60, 2]
    assert clock() - WEDNESDAY < timedelta(minutes=3)
    assert len(caplog.records) == 4
    with closing(store.open_store(settings.db_path)) as db:
        for key in (C, "SYNTH-D"):
            attempt = store.latest_fetch(db, key, "analysis-data")
            assert (attempt.status, attempt.reason) == ("rate_limited", "yahoo_throttle_limit")
        assert store.latest_fetch(db, B, "info").reason == "yahoo_rate_limited"
        assert bundle_from_store(db, C)["errors"]["analysis-data"] == "yahoo_throttle_limit"


@pytest.mark.parametrize("operation_time", [10_800, 10_760])
def test_three_hour_budget_checks_request_and_caps_backoff(settings, operation_time):
    """AC5: stop after a slow request or when its retry would exceed the phase budget."""
    register(settings, A, B)
    clock = FakeClock(WEDNESDAY)

    def slow(value):
        """Move time forward without sleeping outside the fake clock."""
        clock.now += timedelta(seconds=operation_time)
        if operation_time < 10_800:
            raise YFRateLimitError()
        return value

    yahoo = FakeYahoo(clock, {"info": slow})
    assert run(settings, clock, yahoo).status == "partial"
    assert len(yahoo.calls) == 1
    assert clock() - WEDNESDAY == timedelta(hours=3)
    assert clock.sleeps == ([] if operation_time == 10_800 else [40])
    with closing(store.open_store(settings.db_path)) as db:
        for key in (A, B):
            attempt = store.latest_fetch(db, key, "analysis-data")
            assert (attempt.status, attempt.reason) == ("rate_limited", "analysis_time_budget")


def test_throttle_recovers_without_restarting_options(settings):
    """Pace each individual chain and retry only the failed chain; successes reset the streak."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, {name: Mock(side_effect=[YFRateLimitError(), FRAME]) for name in
                             ("2026-12-23", "2027-01-15", "2027-03-16", "recommendations", "holders")})
    assert run(settings, clock, yahoo).status == "ok"
    options = [name for s, name, _ in yahoo.calls if s == A and (name == "options" or name.startswith("20"))]
    assert options == ["options", "2026-12-23", "2026-12-23", "2027-01-15", "2027-01-15", "2027-03-16", "2027-03-16"]
    assert clock.sleeps.count(60) == 5


def test_invalid_earnings_and_price_updates_keep_last_valid_data(settings):
    """Malformed inputs cannot replace good history or break the next earnings schedule."""
    register(settings, A)
    clock = FakeClock(BERLIN_SUNDAY)
    assert run(settings, clock, FakeYahoo(clock)).status == "ok"
    clock.now += timedelta(days=7)
    invalid = HISTORY.assign(Close=95, Volume=-1)
    yahoo = FakeYahoo(clock, {(A, "prices"): lambda value: invalid, "earnings": lambda value: FRAME})
    assert run(settings, clock, yahoo).status == "partial"
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        assert_frame_equal(bundle["prices"][A], data.dates(HISTORY))
        assert isinstance(bundle["earnings"].index, pd.DatetimeIndex)
        assert store.get_price(db, A, BAR_DAY).close == Decimal("3.12")
        for name in ("prices", "earnings"):
            assert store.latest_fetch(db, A, name).reason == "provider_unexpected_schema"


def test_default_yahoo_factory_exposes_throttling_and_restores_configuration(settings, monkeypatch):
    """The live entry point requests exceptions without persisting global yfinance changes."""
    import yfinance as yf

    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    initial = yf.config.debug.hide_exceptions

    def factory(symbol):
        """Check exception propagation at the point where real tickers would be created."""
        assert yf.config.debug.hide_exceptions is False
        return yahoo.ticker(symbol)

    yahoo = FakeYahoo(clock, {"options": lambda value: ()})
    monkeypatch.setattr(yf, "Ticker", factory)
    result = daily.run_daily(settings, step="analysis-data", clock=clock, sleep=clock.sleep)
    assert result.status == "ok"
    assert yf.config.debug.hide_exceptions == initial
    with closing(store.open_store(settings.db_path)) as db:
        assert bundle_from_store(db, A)["options"] == {}


def test_deadline_during_shared_price_fetch_keeps_company_data(settings):
    """An unfinished benchmark phase has the same limit and leaves good company data stored."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)

    def slow(frame):
        """Reach the phase deadline during the first shared history request."""
        clock.now = WEDNESDAY + timedelta(hours=3)
        return frame

    yahoo = FakeYahoo(clock, {("EURUSD=X", "prices"): slow})
    assert run(settings, clock, yahoo).status == "partial"
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        assert set(bundle["prices"]) == {A}
        assert all(store.latest_fetch(db, symbol, "prices").status == "rate_limited"
                   for symbol in data.extra_symbols(("EUR",)))


def test_sec_filings_stop_before_second_request_at_deadline(settings, monkeypatch):
    """The SEC loader must check the phase budget between its two HTTP calls."""
    register(settings, A, B, exchange="NMS", currency="USD")
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, exchange="NMS", currency="USD")
    settings = replace(settings, app_config=replace(settings.app_config, sec_user_agent="Synthetic Agent"))
    calls = []

    def fetch(url, headers):
        """Consume the budget while resolving the synthetic company's CIK."""
        calls.append(url)
        clock.now = WEDNESDAY + timedelta(hours=3)
        return json.dumps({"0": {"ticker": A, "cik_str": int(CIK)}}).encode()

    monkeypatch.setattr(edgar, "_http_get", fetch)
    monkeypatch.setattr(edgar._PROCESS_THROTTLE, "wait", Mock())
    assert run(settings, clock, yahoo).status == "partial"
    assert calls == [edgar.TICKERS_URL]
    with closing(store.open_store(settings.db_path)) as db:
        assert store.latest_fetch(db, B, "analysis-data").reason == "analysis_time_budget"


def test_sec_loader_results_and_last_good_on_error(settings, monkeypatch):
    """Persist normalized company facts and submissions using the existing loaders."""
    register(settings, A, exchange="NMS", currency="USD")
    clock = FakeClock(BERLIN_SUNDAY)
    yahoo = FakeYahoo(clock, exchange="NMS", currency="USD")
    settings = replace(settings, app_config=replace(settings.app_config, sec_user_agent="Synthetic Agent"))
    facts = companyfacts(OperatingIncomeLoss=[fact(100, "2026-01-31")],
                         LongTermDebtCurrent=[instant(25, "2026-01-31")])
    result = edgar.EdgarFetch(clock(), cik=CIK, facts=facts)
    client = Mock(spec=edgar.EdgarClient)
    client.fetch.side_effect = [result, edgar.EdgarFetch(clock(), status=edgar.STATUS_CIK_NOT_FOUND)]
    events = demo_bundle()["sec_events"]
    loader = Mock(side_effect=[(events, None), ((), edgar.STATUS_CIK_NOT_FOUND)])
    monkeypatch.setattr(edgar, "EdgarClient", Mock(return_value=client))
    monkeypatch.setattr(edgar, "filing_events", loader)
    assert run(settings, clock, yahoo).status == "ok"
    clock.now += timedelta(days=7)
    assert run(settings, clock, yahoo).status == "partial"
    assert loader.call_args.args == (A, "Synthetic Agent")
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        assert bundle["sec_events"] == events
        normalized = bundle["edgar_fundamentals"]
        assert normalized == edgar.normalize_company_facts(
            result, issuer_id=f"SEC:{CIK}", consolidation_scope="SEC company facts",
        )
        assert normalized.observations
        assert store.latest_fetch(db, A, "edgar_fundamentals").reason == edgar.STATUS_CIK_NOT_FOUND


@pytest.mark.parametrize("exchange,equity_form,reason,events_calls,facts_calls", [
    ("NYQ", None, edgar.STATUS_EQUITY_FORM_UNKNOWN, 0, 1),
    ("NYQ", "adr", edgar.STATUS_ADR_UNSUPPORTED, 0, 0),
    ("NYQ", "share", None, 1, 1),
    ("NMS", None, edgar.STATUS_EQUITY_FORM_UNKNOWN, 0, 1),
    ("NMS", "adr", edgar.STATUS_ADR_UNSUPPORTED, 0, 0),
    ("NMS", "share", None, 1, 1),
    ("GER", None, edgar.STATUS_US_ONLY, 0, 0),
])
def test_sec_requests_need_a_verified_equity_form(
    settings, monkeypatch, exchange, equity_form, reason, events_calls, facts_calls,
):
    """AC1, AC2: only verified shares request filings; company facts stay independent."""
    register(settings, A, exchange=exchange, currency="USD", equity_form=equity_form)
    clock = FakeClock(BERLIN_SUNDAY)
    yahoo = FakeYahoo(clock, exchange=exchange, currency="USD")
    settings = replace(settings, app_config=replace(settings.app_config, sec_user_agent="Synthetic Agent"))
    client = Mock(spec=edgar.EdgarClient)
    client.fetch.return_value = edgar.EdgarFetch(clock(), status=edgar.STATUS_CIK_NOT_FOUND)
    loader = Mock(return_value=(demo_bundle()["sec_events"], None))
    monkeypatch.setattr(edgar, "EdgarClient", Mock(return_value=client))
    monkeypatch.setattr(edgar, "filing_events", loader)
    run(settings, clock, yahoo)
    assert (loader.call_count, client.fetch.call_count) == (events_calls, facts_calls)
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
    assert bundle["errors"].get("sec_events") == reason
    assert ("sec_events" in bundle) is (reason is None)


@pytest.mark.parametrize("stored_form", [None, "share"])
def test_stale_filings_are_hidden_for_an_unverified_equity_form(settings, stored_form):
    """AC1, AC3: old filings and metadata never override the registry's unknown form."""
    expected = demo_bundle() | {"equity_form": stored_form}
    store_demo_bundle(settings, expected)
    key = expected["symbol"]
    register(settings, key, exchange="NYQ", currency="USD", equity_form=None)
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_dataset(db, key, "sec_events", None) is not None
        bundle = bundle_from_store(db, key)
    assert "sec_events" not in bundle
    assert bundle["errors"]["sec_events"] == edgar.STATUS_EQUITY_FORM_UNKNOWN
    with pytest.raises(AnalysisUnavailable, match=r"Aktienform ungeprüft \(edgar_equity_form_unknown\)"):
        build(39, bundle)
    facts = build_bundle(bundle, None, (), None, bundle.get("sec_events"),
                         as_of=datetime.fromisoformat(bundle["retrieved_at"]))
    count = {fact["id"]: fact for fact in facts["sections"]["sec_events"]}["sec.event_count"]
    assert (count["value"], count["reason"]) == (None, edgar.STATUS_EQUITY_FORM_UNKNOWN)
    assert "Aktienform ungeprüft (edgar_equity_form_unknown)." in str(facts_view({"bundle": facts}))


@pytest.mark.parametrize("stored_reason,reason", [
    (edgar.STATUS_EQUITY_FORM_UNKNOWN, None),
    (edgar.STATUS_USER_AGENT_MISSING, edgar.STATUS_USER_AGENT_MISSING),
])
def test_stored_unknown_form_does_not_outlive_its_verification(settings, stored_reason, reason):
    """A share verified after the last good fetch is no longer reported as unverified."""
    expected = demo_bundle() | {"equity_form": None, "errors": {"sec_events": stored_reason}}
    del expected["sec_events"]
    store_demo_bundle(settings, expected)
    key = expected["symbol"]
    register(settings, key, exchange="NYQ", currency="USD", equity_form="share")
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, key)
    assert bundle["errors"].get("sec_events") == reason


@pytest.mark.parametrize("scale,metadata,reason", [
    (None, {}, "unverified_listing"),
    (Decimal(1), {"currency": "JPY"}, "metadata_mismatch"),
])
def test_invalid_listing_never_fetches_company_history(settings, scale, metadata, reason):
    """Reject unverified and mismatched mappings before requesting analysis history."""
    register(settings, A, scale=scale)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, {"info": lambda info: info | metadata})
    assert run(settings, clock, yahoo).status == "partial"
    assert not any(s == A and name == "prices" for s, name, _ in yahoo.calls)
    with closing(store.open_store(settings.db_path)) as db:
        assert store.latest_fetch(db, A, "info").reason == reason


@pytest.mark.parametrize("pause", ["-1", "inf", "nan", "bad"])
def test_pause_setting_rejects_invalid_values(settings, pause):
    """Reject unusable delays without revealing configuration values."""
    with pytest.raises(ConfigurationError, match="DEPOT_FETCH_PAUSE"):
        load_settings({"DEPOT_DB_PATH": str(settings.db_path), "DEPOT_FETCH_PAUSE": pause})


def test_cli_selects_analysis_step_and_company(settings, monkeypatch):
    """Accept operator filters through the CLI and avoid Sheet reads for this step."""
    register(settings, A, B)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock)
    monkeypatch.setattr("portfolio_dashboard.backend.__main__.load_settings", lambda: settings)
    monkeypatch.setattr("portfolio_dashboard.backend.__main__.run_daily", lambda s, **kwargs: run(s, clock, yahoo, **kwargs))
    reader = Mock(side_effect=AssertionError("Unexpected Sheet read"))
    monkeypatch.setattr(daily, "_load_bundles", reader)
    assert main(["daily", "analysis-data", "--only", B, "--limit", "1"]) == 0
    assert {s for s, _, _ in yahoo.calls} == {B, *data.extra_symbols(("EUR",))}
    reader.assert_not_called()


def _http_error(status_code, *, text=None, payload=None, message="private synthetic provider detail"):
    """Build an exception shaped like a requests/curl_cffi HTTPError."""
    class _FakeResponse:
        def __init__(self):
            self.status_code = status_code
            self.text = text

        def json(self):
            if payload is not None:
                return payload
            if text is not None:
                return json.loads(text)
            raise ValueError("no json")

    error = RuntimeError(message)
    error.response = _FakeResponse()
    return error


def _no_fundamentals_error(symbol, *, json_only=False):
    """Build Yahoo's quoteSummary 404 for a symbol lacking fundamentals data."""
    payload = {
        "quoteSummary": {
            "result": None,
            "error": {
                "code": "Not Found",
                "description": f"No fundamentals data found for symbol: {symbol}",
            },
        }
    }
    text = None if json_only else json.dumps(payload)
    return _http_error(404, text=text, payload=payload if json_only else None,
                       message=f"404 Client Error for {symbol}: secret-url")


def test_optional_missing_and_empty_datasets_stay_ok(settings, caplog):
    """AC1, AC2: optional 404 no-fundamentals and empty answers record provider_empty without partial."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, {
        "filings": Mock(side_effect=_no_fundamentals_error(A)),
        "actions": Mock(side_effect=_no_fundamentals_error(A, json_only=True)),
        "insiders": lambda _: pd.DataFrame(),
    })
    with caplog.at_level("INFO", logger=analysis_data.__name__):
        assert run(settings, clock, yahoo).status == "ok"
    assert "secret-url" not in caplog.text
    assert A not in caplog.text
    assert "fehlgeschlagen=" in caplog.text
    record_line = caplog.records[0].getMessage()
    failed_part = record_line.split("fehlgeschlagen=", 1)[1]
    assert failed_part == ""
    skipped_part = record_line.split("übersprungen=", 1)[1].split(" · ", 1)[0]
    for name in ("filings", "actions", "insiders"):
        assert name in skipped_part.split(",")
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        for name in ("filings", "actions", "insiders"):
            attempt = store.latest_fetch(db, A, name)
            assert (attempt.status, attempt.reason) == ("failed", "provider_empty")
            assert bundle["errors"][name] == "provider_empty"
            assert name not in bundle


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("name", sorted(data.OPTIONAL_DATASETS))
def test_every_optional_dataset_accepts_provider_empty(settings, name, missing):
    """Every optional dataset treats an empty answer and the 404 "no fundamentals" as non-fatal."""
    register(settings, A)
    clock = FakeClock(BERLIN_SUNDAY)  # the statements are read on Sundays only
    answer = Mock(side_effect=_no_fundamentals_error(A)) if missing else lambda _: []
    yahoo = FakeYahoo(clock, {name: answer})
    assert run(settings, clock, yahoo).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        assert store.latest_fetch(db, A, name).reason == "provider_empty"


@pytest.mark.parametrize("case", [
    "http_500", "connection_error", "http_404_html", "http_404_other_desc",
    "http_404_wrong_root", "http_404_no_body",
])
def test_optional_real_errors_make_run_partial(settings, caplog, case):
    """AC3: HTTP 500, connection errors and unexpected 404s stay provider_error and partial."""
    errors = {
        "http_500": _http_error(500, text="<html>500 private synthetic detail</html>"),
        "connection_error": ConnectionError("private synthetic connection failure"),
        "http_404_html": _http_error(404, text="<html>404 Not Found private synthetic</html>"),
        "http_404_other_desc": _http_error(404, text=json.dumps({
            "quoteSummary": {"result": None, "error": {"code": "Not Found", "description": "Other 404"}},
        })),
        "http_404_wrong_root": _http_error(404, text=json.dumps({"other": {"error": {"code": "Not Found"}}})),
        "http_404_no_body": _http_error(404),
    }
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, {"actions": Mock(side_effect=errors[case])})
    with caplog.at_level("INFO", logger=analysis_data.__name__):
        assert run(settings, clock, yahoo).status == "partial"
    assert "private synthetic" not in caplog.text
    assert "fehlgeschlagen=actions" in caplog.text
    with closing(store.open_store(settings.db_path)) as db:
        attempt = store.latest_fetch(db, A, "actions")
        assert (attempt.status, attempt.reason) == ("failed", "provider_error")


@pytest.mark.parametrize("name,kind", [
    ("info", "404"),
    ("info", "empty"),
    ("prices", "404"),
    ("prices", "empty"),
    ("income", "404"),
    ("income", "empty"),
    ("balance", "empty"),
    ("cash", "empty"),
])
def test_required_resources_still_fail_on_404_or_empty(settings, name, kind):
    """AC4: info, prices and statements stay failures on 404 or empty answers."""
    if kind == "404":
        fault = Mock(side_effect=_no_fundamentals_error(A))
    elif name == "info":
        fault = lambda _: {}  # noqa: E731
    elif name == "prices":
        fault = lambda _: HISTORY.iloc[:0]  # noqa: E731
    else:
        fault = lambda _: pd.DataFrame()  # noqa: E731
    register(settings, A)
    clock = FakeClock(BERLIN_SUNDAY)
    yahoo = FakeYahoo(clock, {name: fault})
    assert run(settings, clock, yahoo).status == "partial"
    with closing(store.open_store(settings.db_path)) as db:
        assert store.latest_fetch(db, A, name).status == "failed"


def test_quarterly_statement_outage_stays_partial(settings):
    """A quarterly statement may be missing, but a failed request for it is still a failure."""
    register(settings, A)
    yahoo = FakeYahoo(FakeClock(BERLIN_SUNDAY), {"quarter_cash": Mock(side_effect=_http_error(500))})
    assert run(settings, yahoo.clock, yahoo).status == "partial"


def test_optional_dataset_429_still_counts_as_throttle(settings):
    """AC5: HTTP 429 on optional datasets retries and triggers the five-throttle stop."""
    register(settings, A, B, C)
    clock = FakeClock(WEDNESDAY)
    rate_limit = _http_error(429, text="rate limited")
    yahoo = FakeYahoo(clock, {"actions": Mock(side_effect=rate_limit),
                              "insiders": Mock(side_effect=rate_limit),
                              "holders": Mock(side_effect=rate_limit)})
    assert run(settings, clock, yahoo).status == "partial"
    assert clock.sleeps.count(60) == 2
    with closing(store.open_store(settings.db_path)) as db:
        assert store.latest_fetch(db, A, "actions").reason == "yahoo_rate_limited"
        assert store.latest_fetch(db, A, "insiders").reason == "yahoo_rate_limited"
        for pending in (A, B, C):
            assert store.latest_fetch(db, pending, "analysis-data").reason == "yahoo_throttle_limit"


def test_optional_provider_empty_preserves_last_good_value(settings, caplog):
    """AC6: previously stored optional data remains intact and no exception text leaks."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    stored = pd.DataFrame({"Firm": ["Synthetic Bank"]})
    before = clock() - timedelta(days=2)
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, A, "actions", stored, before.date(), before)
    yahoo = FakeYahoo(clock, {"actions": Mock(side_effect=_no_fundamentals_error(A))})
    with caplog.at_level("INFO", logger=analysis_data.__name__):
        assert run(settings, clock, yahoo).status == "ok"
    assert "secret-url" not in caplog.text
    assert A not in caplog.text
    with closing(store.open_store(settings.db_path)) as db:
        bundle = bundle_from_store(db, A)
        assert_frame_equal(bundle["actions"], stored)
        assert "actions" not in bundle["errors"]
        attempt = store.latest_fetch(db, A, "actions")
        assert (attempt.status, attempt.reason) == ("failed", "provider_empty")
        assert "secret-url" not in (attempt.reason or "")
        assert A not in (attempt.reason or "")


def test_store_migrates_existing_company_with_unknown_quote_unit(settings):
    """Keep v1 companies and require their quote metadata to be refreshed."""
    with closing(sqlite3.connect(settings.db_path)) as db, db:
        store._schema_v1(db)
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO companies VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (A, A, None, "Synthetic", "stock", "EUR", "GER", '["watchlist"]'))
    with closing(store.open_store(settings.db_path)) as db:
        company, = store.list_companies(db)
        assert company.key == A and company.scale is None and company.equity_form is None


def _register_with_sources(settings, entries):
    """Write synthetic companies with explicit source tuples."""
    with closing(store.open_store(settings.db_path)) as db, db:
        for key, sources in entries:
            store.upsert_company(db, store.Company(
                key, key, None, f"Synthetic {key}", "stock", "EUR", "GER",
                sources, Decimal(1), "share",
            ))


@pytest.mark.parametrize("b_sources", [("depot",), ("depot", "watchlist")])
def test_fetch_order_puts_depot_first(settings, b_sources):
    """AC1/AC3: Depot shares run before others, even if a depot share was fetched before."""
    _register_with_sources(settings, [(A, ("watchlist",)), (B, b_sources)])
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, B, "info", {"symbol": B}, (WEDNESDAY - timedelta(days=1)).date(),
                     WEDNESDAY - timedelta(days=1))
    yahoo = FakeYahoo(FakeClock(WEDNESDAY))
    assert run(settings, yahoo.clock, yahoo).status == "ok"
    assert [symbol for symbol, name, _ in yahoo.calls if name == "info"] == [B, A]


def test_fetch_order_puts_never_attempted_and_oldest_info_first(settings):
    """AC2: within a group, never-attempted shares come first, then oldest ``info`` attempt."""
    _register_with_sources(settings, [(A, ("watchlist",)), (B, ("watchlist",)), (C, ("watchlist",))])
    monday = WEDNESDAY - timedelta(days=2)
    tuesday = WEDNESDAY - timedelta(days=1)
    with closing(store.open_store(settings.db_path)) as db, db:
        save_dataset(db, A, "info", {"symbol": A}, tuesday.date(), tuesday)
        store.record_fetch_failure(db, B, "info", monday, "provider_error")
    yahoo = FakeYahoo(FakeClock(WEDNESDAY))
    assert run(settings, yahoo.clock, yahoo).status == "ok"
    assert [symbol for symbol, name, _ in yahoo.calls if name == "info"] == [C, B, A]


def test_fetch_order_rotates_after_stop(settings):
    """AC4: after a run stops during A's follow-up requests, the next run starts with B."""
    _register_with_sources(settings, [(A, ("watchlist",)), (B, ("watchlist",)), (C, ("watchlist",))])
    clock = FakeClock(WEDNESDAY)
    throttle = YFRateLimitError()
    first = FakeYahoo(clock, {name: Mock(side_effect=throttle) for name in ("actions", "insiders", "holders")})
    assert run(settings, clock, first).status == "partial"
    assert [symbol for symbol, name, _ in first.calls if name == "info"] == [A]
    clock.now += timedelta(minutes=5)
    second = FakeYahoo(clock)
    assert run(settings, clock, second).status == "ok"
    assert [symbol for symbol, name, _ in second.calls if name == "info"] == [B, C, A]


def test_fetch_order_applies_after_limit(settings):
    """Keep --limit selecting the first N companies by key before sorting."""
    _register_with_sources(settings, [(A, ("watchlist",)), (B, ("depot",)), (C, ("depot",))])
    yahoo = FakeYahoo(FakeClock(WEDNESDAY))
    assert run(settings, yahoo.clock, yahoo, limit=2).status == "ok"
    assert [symbol for symbol, name, _ in yahoo.calls if name == "info"] == [B, A]


def test_fetch_order_200_watchlist_and_20_depot_resumes_longest_waiting(settings):
    """AC6: 20 Depot shares run before 200 Watchlist shares; next run resumes longest-waiting."""
    depot_keys = [f"D{i:02d}" for i in range(20)]
    watchlist_keys = [f"W{i:03d}" for i in range(200)]
    _register_with_sources(
        settings,
        [(key, ("depot",)) for key in depot_keys] + [(key, ("watchlist",)) for key in watchlist_keys],
    )
    clock = FakeClock(WEDNESDAY)

    def advance_six_minutes(value):
        """Advance the fake clock so the 3-hour budget stops after 30 companies."""
        clock.now += timedelta(minutes=6)
        return value

    first = FakeYahoo(clock, {"prices": advance_six_minutes})
    assert run(settings, clock, first).status == "partial"
    first_info = [symbol for symbol, name, _ in first.calls if name == "info"]
    first_watch = first_info[20:]
    assert first_info[:20] == depot_keys
    assert 0 < len(first_watch) < len(watchlist_keys)
    assert first_watch == watchlist_keys[:len(first_watch)]
    with closing(store.open_store(settings.db_path)) as db:
        pending = store.latest_fetch(db, watchlist_keys[len(first_watch)], "analysis-data")
    assert pending is not None and pending.reason == "analysis_time_budget"

    clock.now += timedelta(minutes=5)
    second = FakeYahoo(clock, {"prices": advance_six_minutes})
    assert run(settings, clock, second).status == "partial"
    second_info = [symbol for symbol, name, _ in second.calls if name == "info"]
    second_watch = second_info[20:]
    assert second_info[:20] == depot_keys
    assert len(second_watch) > 0
    assert second_watch == watchlist_keys[len(first_watch):len(first_watch) + len(second_watch)]


def test_documented_missing_datasets_query(settings):
    """AC3: run the SQL query documented in docs/PI_BACKEND.md against a synthetic store."""
    doc_path = Path(__file__).resolve().parents[1] / "docs" / "PI_BACKEND.md"
    section = doc_path.read_text(encoding="utf-8").split("### Fehlende Datensätze finden", 1)[1]
    query = section.split("```sql\n", 1)[1].split("\n```", 1)[0]

    _register_with_sources(settings, [("SYN", ("depot",))])
    with closing(store.open_store(settings.db_path)) as db, db:
        for name in ("info", "balance", "cash", "valuation", "earnings"):
            save_dataset(db, "SYN", name, {"symbol": "SYN"}, WEDNESDAY.date(), WEDNESDAY)
        store.record_fetch_failure(db, "SYN", "income", WEDNESDAY, "yahoo_rate_limited")
        rows = db.execute(query).fetchall()

    assert len(rows) == 1
    key, name, last_attempt = rows[0]
    assert (key, name) == ("SYN", "income")
    assert last_attempt.endswith(" yahoo_rate_limited")
