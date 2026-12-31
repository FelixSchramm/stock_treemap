"""Tests for value-analysis facts MCP tools and single-worker fresh loads (#520).

All fixtures are synthetic and strictly offline. Covers AC1 through AC7.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from starlette.testclient import TestClient
from test_edgar import AGENT, CIK, FakeFetcher, companyfacts, fact

import portfolio_dashboard.backend.adhoc_llm as adhoc_llm
from portfolio_dashboard import edgar
from portfolio_dashboard.backend import adhoc_facts, analysis_store, store
from portfolio_dashboard.backend.adhoc import ASSESSMENT_KIND, DCF_BLOCKS, AdhocStore
from portfolio_dashboard.backend.export import _populate_demo_store, export_snapshot
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import Company as ExplorationCompany
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.mcp_server.server import McpSettings, create_mcp_app
from portfolio_dashboard.mcp_server.value_facts import (
    FRESH_LOAD_DAILY_LIMIT,
    FreshLoadService,
    read_master_bundle,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.value_facts import build_value_facts

NOW = datetime(2026, 10, 30, 15, tzinfo=UTC)
TEST_TOKEN = "T" * 40
PUBLIC_HOST = "mcp.example.test"
MCP_HEADERS = {
    "X-API-Key": TEST_TOKEN,
    "Host": PUBLIC_HOST,
    "Origin": "https://claude.ai",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_ATTRIBUTES = {
    "income_stmt": "income",
    "cashflow": "cash",
    "balance_sheet": "balance",
    "analyst_price_targets": "targets",
    "earnings_estimate": "estimates",
    "revenue_estimate": "revenue_estimates",
}


class _RateLimitError(RuntimeError):
    """Synthetic HTTP 429 provider throttling error."""

    class _Response:
        status_code = 429

    response = _Response()


def _rpc(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    """Build one JSON-RPC 2.0 request envelope."""
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


def _call_tool(client: TestClient, name: str, arguments: dict, req_id: int = 1) -> tuple[bool, object]:
    """Invoke an MCP tool over ``/mcp`` and return ``(is_error, payload)``."""
    response = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json=_rpc("tools/call", {"name": name, "arguments": arguments}, req_id=req_id),
    )
    assert response.status_code == 200
    result = response.json()["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result.get("structuredContent") or json.loads(result["content"][0]["text"])


def _complete_synthetic_bundle(
    symbol: str = "SYN1",
    *,
    exchange: str = "NMS",
    trading_currency: str = "USD",
    reporting_currency: str = "USD",
    equity_form: EquityForm | None = EquityForm.SHARE,
    info_overrides: dict | None = None,
    include_balance_equity: bool = True,
    missing_capex_fy2025: bool = False,
    stale_balance: bool = False,
    drop_fx: bool = False,
) -> dict:
    """Build a deterministic synthetic exploration bundle for value-facts tests."""
    company = ExplorationCompany(
        name="Synthetic Alpha Corp",
        symbol=symbol,
        exchange=exchange,
        currency=trading_currency,
        origins=("depot",),
        row_key=symbol,
        scale=Decimal(1),
        equity_form=equity_form,
    )
    bundle = demo_bundle(company)
    bundle["info"]["financialCurrency"] = reporting_currency
    bundle["info"]["currency"] = trading_currency
    bundle["info"]["longName"] = "Synthetic Alpha Corp"
    bundle["info"]["industryKey"] = "software-infrastructure"
    bundle["info"]["sectorKey"] = "technology"
    bundle["info"]["country"] = "United States"
    bundle["info"]["trailingPE"] = 25.0
    bundle["info"]["forwardPE"] = 22.0
    bundle["info"]["priceToBook"] = 6.0
    bundle["info"]["priceToSalesTrailing12Months"] = 8.0

    # Add Stockholders Equity and Total Assets (absent from base demo_bundle).
    if include_balance_equity:
        balance = bundle["balance"].copy()
        cols = list(balance.columns)
        factor = np.linspace(0.75, 1.1, len(cols))
        balance.loc["Stockholders Equity"] = [120e9 * f for f in factor]
        balance.loc["Total Assets"] = [300e9 * f for f in factor]
        bundle["balance"] = balance

    # Historical P/B and P/S rows in valuation dataframe.
    bundle["valuation"] = pd.DataFrame(
        {
            "2024-06-30": [28.0, 25.0, 20.0, 5.2, 7.1],
            "2025-06-30": [30.0, 26.0, 22.0, 5.8, 7.6],
            "2026-06-30": [29.0, 24.0, 21.0, 5.5, 7.4],
            "Current": [31.0, 27.0, 23.0, 6.0, 8.0],
        },
        index=["Trailing P/E", "Forward P/E", "Enterprise Value/EBITDA", "Price/Book", "Price/Sales"],
    )

    if missing_capex_fy2025:
        cash = bundle["cash"].copy()
        fy2025 = next(col for col in cash.columns if pd.Timestamp(col).year == 2025)
        cash.loc["Capital Expenditure", fy2025] = np.nan
        bundle["cash"] = cash

    if stale_balance:
        balance = bundle["balance"].copy()
        bundle["balance"] = balance.iloc[:, :-1]

    if drop_fx:
        for fx_sym in ("EURUSD=X", "USDHKD=X"):
            bundle["prices"].pop(fx_sym, None)

    if info_overrides:
        bundle["info"].update(info_overrides)

    return bundle


def _integer_volume(frame: pd.DataFrame) -> pd.DataFrame:
    """Round synthetic float volumes to integers for ``analysis_store.save_history``."""
    copy = frame.copy()
    copy["Volume"] = copy["Volume"].round().astype("int64")
    return copy


def _write_master_and_snapshot(
    tmp_path: Path,
    bundles: dict[str, dict],
    *,
    company_kinds: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """Populate a synthetic master SQLite database and export a matching snapshot dir."""
    db_path = tmp_path / "master.sqlite"
    snap_dir = tmp_path / "snapshot"
    day = NOW.date()
    kinds = company_kinds or {}
    with closing(store.open_store(db_path)) as db:
        _populate_demo_store(db)
        with db:
            for key, bundle in bundles.items():
                sym = bundle["symbol"]
                comp = store.Company(
                    key=key,
                    yahoo_symbol=sym,
                    isin=f"US00000000{len(key):02d}"[:12],
                    name=bundle["name"],
                    kind=kinds.get(key, "stock"),
                    currency=bundle["currencies"][sym],
                    exchange=bundle["exchange"],
                    sources=("depot",),
                    scale=Decimal(1),
                    equity_form=bundle.get("equity_form"),
                )
                store.upsert_company(db, comp)
                meta = analysis_store.bundle_metadata(comp, NOW)
                meta["currencies"][sym] = bundle["currencies"][sym]
                meta["price_keys"] = {s: s for s in bundle["prices"] if s != sym}
                meta["price_keys"][sym] = key
                analysis_store.save_history(db, key, _integer_volume(bundle["prices"][sym]), NOW)
                analysis_store.save_dataset(db, key, "bundle", meta, day, NOW)
                for s, frame in bundle["prices"].items():
                    if s != sym:
                        analysis_store.save_history(db, s, _integer_volume(frame), NOW)
                for ds_name in (
                    "info",
                    "income",
                    "balance",
                    "cash",
                    "estimates",
                    "revenue_estimates",
                    "targets",
                    "valuation",
                ):
                    if ds_name in bundle:
                        analysis_store.save_dataset(db, key, ds_name, bundle[ds_name], day, NOW)
        export_snapshot(db, snap_dir)
    return db_path, snap_dir


class _FakeYahoo:
    """Serve synthetic Yahoo data under any ticker and optionally gate/throttle."""

    def __init__(
        self,
        *,
        info_overrides: dict | None = None,
        throttle_on: str | None = None,
        started: threading.Event | None = None,
        release: threading.Event | None = None,
        track_concurrency: dict | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self.info_overrides = info_overrides or {}
        self.throttle_on = throttle_on
        self.started = started
        self.release = release
        self.track = track_concurrency
        self.base = _complete_synthetic_bundle()

    def _enter(self, symbol: str, name: str) -> None:
        self.calls.append((symbol, name))
        if self.track is not None and name == "history":
            with self.track["lock"]:
                self.track["active"] += 1
                self.track["max_active"] = max(self.track["max_active"], self.track["active"])
        if self.started is not None and name == "history":
            self.started.set()
        if self.release is not None and name == "history":
            self.release.wait(timeout=5)
        if name == self.throttle_on:
            raise _RateLimitError("429 Too Many Requests PRIVATE")

    def _leave(self, name: str) -> None:
        if self.track is not None and name == "history":
            with self.track["lock"]:
                self.track["active"] -= 1

    def ticker(self, symbol: str) -> object:
        yahoo = self
        prices = yahoo.base["prices"][yahoo.base["symbol"]].copy()

        class _Ticker:
            _info = None

            @property
            def info(self) -> dict:
                if self._info is None:
                    yahoo._enter(symbol, "info")
                    self._info = yahoo.base["info"] | {
                        "symbol": symbol,
                        "quoteType": "EQUITY",
                        "exchange": "NYQ",
                        "currency": "USD",
                        "financialCurrency": "USD",
                        "longName": "Synthetic New Corp",
                        "industryKey": "software-infrastructure",
                        "sectorKey": "technology",
                        "country": "United States",
                    } | yahoo.info_overrides
                return self._info

            def history(self, **_) -> pd.DataFrame:
                yahoo._enter(symbol, "history")
                try:
                    return prices
                finally:
                    yahoo._leave("history")

            def get_shares_full(self) -> pd.Series:
                yahoo._enter(symbol, "shares")
                return pd.Series([7e9], index=[pd.Timestamp("2026-10-29")])

            def get_valuation_measures(self, **_) -> pd.DataFrame:
                yahoo._enter(symbol, "valuation")
                return yahoo.base["valuation"]

            def __getattr__(self, name: str) -> object:
                if name not in _ATTRIBUTES:
                    raise AttributeError(name)
                yahoo._enter(symbol, name)
                return yahoo.base[_ATTRIBUTES[name]]

        return _Ticker()


def _make_sec_client(clock, ticker: str = "NEW1") -> edgar.EdgarClient:
    """Create an offline SEC client serving one synthetic company-facts response."""
    facts_url = edgar.COMPANYFACTS_URL.format(cik=CIK)
    fetcher = FakeFetcher(
        {
            edgar.TICKERS_URL: {"0": {"cik_str": int(CIK), "ticker": ticker, "title": "Synthetic"}},
            facts_url: companyfacts(OperatingIncomeLoss=[fact(130, "2025-12-31")]),
        }
    )
    return edgar.EdgarClient(AGENT, fetcher=fetcher, clock=clock, throttle=edgar.RequestThrottle(0))


def _assert_same_shape(a: object, b: object, path: str = "$") -> None:
    """Recursively verify that stored and fresh-loaded value facts share the same keys."""
    assert type(a) is type(b) or (a is None or b is None), f"type mismatch at {path}: {type(a)} vs {type(b)}"
    if isinstance(a, dict) and isinstance(b, dict):
        assert set(a.keys()) == set(b.keys()), f"key mismatch at {path}: {set(a)} vs {set(b)}"
        for key in a:
            if key in ("fx_conversion", "external_content", "period"):
                continue
            _assert_same_shape(a[key], b[key], f"{path}.{key}")


def test_ac1_stored_share_returns_without_provider_and_missing_capex_nulls_fcf(tmp_path: Path):
    """AC1: stored share returns immediately from read-only master DB; missing capex nulls FCF."""
    bundle = _complete_synthetic_bundle("SYN1", missing_capex_fy2025=True)
    db_path, snap_dir = _write_master_and_snapshot(tmp_path, {"SYN1": bundle})
    mtime_before = db_path.stat().st_mtime_ns

    app = create_mcp_app(
        SnapshotSource.from_dir(snap_dir),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        master_db_path=db_path,
    )
    with TestClient(app) as client:
        is_error, data = _call_tool(client, "get_value_facts", {"share": "SYN1"})

    assert is_error is False
    assert data["available"] is True
    assert data["status"] == "fertig"
    assert data["source_kind"] == "stored"
    assert data["listing"]["symbol"]["value"] == "SYN1"
    assert len(data["financials"]["years"]) == 5
    fy2025_idx = data["financials"]["years"].index("FY2025")
    assert data["financials"]["capex"][fy2025_idx]["value"] is None
    assert data["financials"]["free_cash_flow"][fy2025_idx]["value"] is None
    assert "Capex" in data["financials"]["free_cash_flow"][fy2025_idx]["reason"]
    # Other years remain populated with full provenance.
    fy2026_idx = data["financials"]["years"].index("FY2026")
    assert data["financials"]["free_cash_flow"][fy2026_idx]["value"] is not None
    assert data["financials"]["revenue"][fy2026_idx]["currency"] == "USD"
    assert data["financials"]["revenue"][fy2026_idx]["source"] == "yahoo"
    assert data["financials"]["revenue"][fy2026_idx]["period"]["label"] == "FY2026"
    assert data["financials"]["revenue"][fy2026_idx]["as_of"]
    assert data["derived"]["equity_ratio"][fy2026_idx]["value"] is not None
    assert data["derived"]["return_on_equity"][fy2026_idx]["value"] is not None
    assert data["multiples"]["historical"]["pe"]
    assert data["multiples"]["historical"]["pb"]
    assert data["multiples"]["historical"]["ps"]
    assert data["technicals"]["trend"]["value"] is not None
    assert data["technicals"]["distance_to_52w_high"]["value"] is not None
    assert data["technicals"]["volatility_annualized"]["value"] is not None
    # Master DB was opened strictly read-only.
    assert db_path.stat().st_mtime_ns == mtime_before


def test_ac1_missing_master_db_never_creates_file(tmp_path: Path):
    """Read-only master DB helper refuses missing files without creating them."""
    missing = tmp_path / "does_not_exist" / "master.sqlite"
    bundle, reason = read_master_bundle(missing, "SYN1")
    assert bundle is None
    assert reason
    assert not missing.exists()
    assert not missing.parent.exists()


def test_ac2_currency_mismatch_shows_fx_conversion_or_refuses_ratio():
    """AC2: trading and reporting currencies are both named and never silently mixed."""
    # Case 1: EUR trading vs USD reporting with stored EURUSD=X -> conversion shown.
    with_fx = _complete_synthetic_bundle(
        "EUR1.DE", exchange="GER", trading_currency="EUR", reporting_currency="USD"
    )
    facts_fx = build_value_facts(with_fx, as_of=NOW, source_kind="stored")
    assert facts_fx["currencies"]["trading"] == "EUR"
    assert facts_fx["currencies"]["reporting"] == "USD"
    assert facts_fx["currencies"]["match"] is False
    assert facts_fx["currencies"]["fx_conversion"] is not None
    assert facts_fx["currencies"]["fx_conversion"]["pair"] == "EURUSD=X"
    pe = facts_fx["multiples"]["current"]["pe_trailing"]
    assert pe["value"] is not None
    assert pe["fx_conversion"]["from"] == "EUR"
    assert pe["fx_conversion"]["to"] == "USD"
    # Provider ratios are withheld when currencies differ so no unshown FX mix leaks.
    assert facts_fx["multiples"]["provider_current"]["trailing_pe"]["value"] is None
    assert "weichen ab" in facts_fx["multiples"]["provider_current"]["trailing_pe"]["reason"]
    assert all(item["value"] is None for item in facts_fx["multiples"]["historical"]["pe"])

    # Case 2: No FX rate stored -> ratios stay None with German currency-mismatch reason.
    no_fx = _complete_synthetic_bundle(
        "EUR2.DE", exchange="GER", trading_currency="EUR", reporting_currency="USD", drop_fx=True
    )
    facts_no_fx = build_value_facts(no_fx, as_of=NOW, source_kind="stored")
    assert facts_no_fx["currencies"]["trading"] == "EUR"
    assert facts_no_fx["currencies"]["reporting"] == "USD"
    for name in ("pe_trailing", "pe_forward", "pb", "ps"):
        fig = facts_no_fx["multiples"]["current"][name]
        assert fig["value"] is None
        assert "EUR" in fig["reason"] and "USD" in fig["reason"]


def test_ac3_and_ac6_fresh_load_returns_fast_same_shape_and_never_starts_assessment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """AC3 & AC6: start_fresh_load returns within 1s, matches stored shape, never touches LLM."""
    def _forbid_llm(*_args, **_kwargs):
        raise AssertionError("assessment worker must never run")

    monkeypatch.setattr(adhoc_llm, "run_assessment", _forbid_llm)
    monkeypatch.setattr(adhoc_llm, "run_assessments", _forbid_llm)
    stored_bundle = _complete_synthetic_bundle("SYN1")
    db_path, snap_dir = _write_master_and_snapshot(tmp_path, {"SYN1": stored_bundle})
    adhoc_store = AdhocStore(tmp_path / "inputs", clock=lambda: NOW)
    yahoo = _FakeYahoo()
    service = FreshLoadService(
        adhoc_store,
        sec_user_agent=AGENT,
        ticker_factory=yahoo.ticker,
        sec_client=_make_sec_client(adhoc_store.now, "NEW1"),
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    app = create_mcp_app(
        SnapshotSource.from_dir(snap_dir),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        master_db_path=db_path,
        fresh_load_service=service,
    )
    with TestClient(app) as client:
        _, stored_facts = _call_tool(client, "get_value_facts", {"share": "SYN1"}, req_id=1)

        t0 = time.monotonic()
        is_error, started = _call_tool(client, "start_fresh_load", {"symbol": "NEW1"}, req_id=2)
        elapsed = time.monotonic() - t0
        assert is_error is False
        assert elapsed < 1.0
        assert started["accepted"] is True
        load_id = started["load_id"]
        assert load_id
        assert started["status"] in ("wartet", "läuft")

        assert service.wait_for_idle(timeout=5)
        is_error, fresh_facts = _call_tool(client, "get_value_facts", {"share": load_id}, req_id=3)
        assert is_error is False
        assert fresh_facts["available"] is True
        assert fresh_facts["status"] == "fertig"
        assert fresh_facts["source_kind"] == "fresh_load"

    # Strip per-call envelope metadata differences before comparing exact fact shapes.
    _assert_same_shape(stored_facts, fresh_facts)
    # AC6: only facts jobs exist, never assessment jobs, and MCP modules never import adhoc_llm.
    assert [job.kind for job in adhoc_store.jobs()] == ["facts"]
    assert all(job.kind != ASSESSMENT_KIND for job in adhoc_store.jobs())
    assert "adhoc_llm" not in Path(adhoc_facts.__file__).read_text(encoding="utf-8")
    assert "adhoc_llm" not in (
        Path(adhoc_facts.__file__).parents[1] / "mcp_server" / "value_facts.py"
    ).read_text(encoding="utf-8")


def test_ac4_single_worker_dedup_daily_limit_and_throttling(tmp_path: Path):
    """AC4: one load at a time, duplicate open ID reused, max 20/day, 429 ends with German reason."""
    # Subtest 1: deduplication & single-worker serialization & wartet/läuft states.
    started_ev = threading.Event()
    release_ev = threading.Event()
    track = {"active": 0, "max_active": 0, "lock": threading.Lock()}
    adhoc_store = AdhocStore(tmp_path / "inputs1", clock=lambda: NOW)
    yahoo = _FakeYahoo(started=started_ev, release=release_ev, track_concurrency=track)
    service = FreshLoadService(
        adhoc_store,
        sec_user_agent=None,
        ticker_factory=yahoo.ticker,
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    first = service.start("NEW1")
    assert started_ev.wait(timeout=3)
    running_state = service.status_and_facts(first["load_id"])
    assert running_state["status"] == "läuft"

    # Repeated request for open load returns the exact same ID.
    repeat = service.start("new1")
    assert repeat["accepted"] is True
    assert repeat["reused"] is True
    assert repeat["load_id"] == first["load_id"]

    # A second distinct symbol queues as wartet while the first is still running.
    second = service.start("NEW2")
    assert second["accepted"] is True
    assert second["load_id"] != first["load_id"]
    assert service.status_and_facts(second["load_id"])["status"] == "wartet"

    release_ev.set()
    assert service.wait_for_idle(timeout=5)
    assert track["max_active"] == 1
    assert service.status_and_facts(first["load_id"])["status"] == "fertig"
    assert service.status_and_facts(second["load_id"])["status"] == "fertig"

    # Subtest 2: daily cap of 20 requests.
    cap_store = AdhocStore(tmp_path / "inputs2", clock=lambda: NOW)
    cap_service = FreshLoadService(
        cap_store,
        ticker_factory=_FakeYahoo().ticker,
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    for i in range(FRESH_LOAD_DAILY_LIMIT):
        job = cap_store.add("facts", f"CAP{i}", "a" * 64)
        cap_store.report(job.id, "done")
    refused = cap_service.start("OVER21")
    assert refused["accepted"] is False
    assert refused["status"] == "fehlgeschlagen"
    assert refused["code"] == "daily_limit_reached"
    assert "20" in refused["reason"]

    # Next Berlin day resets the daily counter.
    tomorrow = NOW + timedelta(days=1)
    cap_service_tomorrow = FreshLoadService(
        cap_store,
        ticker_factory=_FakeYahoo().ticker,
        sleep=lambda _: None,
        clock=lambda: tomorrow,
    )
    allowed = cap_service_tomorrow.start("OVER21")
    assert allowed["accepted"] is True
    assert cap_service_tomorrow.wait_for_idle(timeout=5)

    # Subtest 3: throttled provider (429 inside history) ends the load with a German reason.
    thr_store = AdhocStore(tmp_path / "inputs3", clock=lambda: NOW)
    thr_service = FreshLoadService(
        thr_store,
        ticker_factory=_FakeYahoo(throttle_on="history").ticker,
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    thr = thr_service.start("THR1")
    assert thr_service.wait_for_idle(timeout=5)
    thr_state = thr_service.status_and_facts(thr["load_id"])
    assert thr_state["available"] is False
    assert thr_state["status"] == "fehlgeschlagen"
    assert thr_state["code"] == "yahoo_rate_limited"
    assert "gedrosselt" in thr_state["reason"]
    assert "PRIVATE" not in json.dumps(thr_state)


@pytest.mark.parametrize(
    "info_overrides, expected_code",
    [
        ({"quoteType": "ETF"}, "adhoc_not_equity"),
        ({"quoteType": "OPTION"}, "adhoc_not_equity"),
        ({"quoteType": "WARRANT"}, "adhoc_not_equity"),
        ({"symbol": None}, "adhoc_data_unavailable"),
    ],
)
def test_ac5_etf_derivative_and_unknown_symbol_refused(
    tmp_path: Path, info_overrides: dict, expected_code: str
):
    """AC5: ETF, derivative and unknown symbol are refused with a German reason."""
    adhoc_store = AdhocStore(tmp_path / "inputs", clock=lambda: NOW)
    service = FreshLoadService(
        adhoc_store,
        ticker_factory=_FakeYahoo(info_overrides=info_overrides).ticker,
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    started = service.start("BAD1")
    assert service.wait_for_idle(timeout=5)
    state = service.status_and_facts(started["load_id"])
    assert state["available"] is False
    assert state["status"] == "fehlgeschlagen"
    assert state["code"] == expected_code
    assert state["reason"] == adhoc_facts.FAILURES[expected_code][1]


def test_ac7_gaps_for_missing_capex_stale_statement_and_bank_block():
    """AC7: missing capex FY2025 is supplementable; stale balance flagged; bank is hard-blocked."""
    # Missing capex FY2025 + stale balance sheet.
    bundle = _complete_synthetic_bundle("SYN1", missing_capex_fy2025=True, stale_balance=True)
    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")
    capex_gaps = [
        g for g in facts["gaps"] if g["field"] == "capex" and g["period"] == "FY2025"
    ]
    assert len(capex_gaps) == 1
    assert capex_gaps[0]["currency"] == "USD"
    assert capex_gaps[0]["unit"] == "USD"
    assert capex_gaps[0]["can_supplement"] is True
    assert "Capex" in capex_gaps[0]["reason"]
    stale_gaps = [g for g in facts["gaps"] if g["field"] == "balance_sheet" and g["code"] == "stale"]
    assert len(stale_gaps) == 1
    assert stale_gaps[0]["can_supplement"] is True

    # Bank issuer gets hard block with can_supplement: False everywhere.
    bank_bundle = _complete_synthetic_bundle(
        "BANK1",
        missing_capex_fy2025=True,
        info_overrides={"industryKey": "banks-diversified", "sectorKey": "financial-services"},
    )
    bank_facts = build_value_facts(bank_bundle, as_of=NOW, source_kind="stored")
    assert bank_facts["valuation_block"]["blocked"] is True
    assert bank_facts["valuation_block"]["code"] == "issuer_bank"
    bank_gap = next(g for g in bank_facts["gaps"] if g["code"] == "issuer_bank")
    assert bank_gap["can_supplement"] is False
    assert bank_gap["reason"] == DCF_BLOCKS["issuer_bank"]
    assert all(g["can_supplement"] is False for g in bank_facts["gaps"])


def test_read_master_bundle_rejects_corrupt_db_without_leaking_path(tmp_path: Path):
    """Corrupt SQLite file returns a sanitized German error without leaking path details."""
    bad = tmp_path / "secret_master.sqlite"
    bad.write_bytes(b"not a sqlite database")
    bundle, reason = read_master_bundle(bad, "SYN1")
    assert bundle is None
    assert reason
    assert str(bad) not in reason
    assert not isinstance(sqlite3.OperationalError, type(reason))


def test_missing_market_cap_same_currency_does_not_report_currency_mismatch():
    """Same-currency shares report missing market cap cleanly without blaming currency mismatch."""
    bundle = _complete_synthetic_bundle("SYN1", info_overrides={"marketCap": None})
    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")
    for name in ("pe_trailing", "pb", "ps"):
        fig = facts["multiples"]["current"][name]
        assert fig["value"] is None
        assert "Marktkapitalisierung" in fig["reason"]
        assert "weichen ab" not in fig["reason"]
    # Forward P/E depends on price and EPS estimate, not market cap.
    assert facts["multiples"]["current"]["pe_forward"]["value"] is not None


def test_all_nan_statement_column_is_flagged_as_stale():
    """A balance-sheet column holding only NaN values does not suppress the stale gap."""
    bundle = _complete_synthetic_bundle("SYN1")
    balance = bundle["balance"].copy()
    balance.iloc[:, -1] = np.nan
    bundle["balance"] = balance
    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")
    stale_gaps = [g for g in facts["gaps"] if g["field"] == "balance_sheet" and g["code"] == "stale"]
    assert len(stale_gaps) == 1


def test_stale_fx_rate_is_rejected_for_cross_currency_multiples():
    """FX closes older than 7 calendar days are rejected instead of silently mixing currencies."""
    bundle = _complete_synthetic_bundle(
        "EUR1.DE", exchange="GER", trading_currency="EUR", reporting_currency="USD"
    )
    fx = bundle["prices"]["EURUSD=X"]
    bundle["prices"]["EURUSD=X"] = fx.loc[fx.index <= pd.Timestamp(NOW.date() - timedelta(days=10))]
    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")
    assert facts["currencies"]["fx_conversion"] is None
    for name in ("pe_trailing", "pe_forward", "pb", "ps"):
        fig = facts["multiples"]["current"][name]
        assert fig["value"] is None
        assert "EUR" in fig["reason"] and "USD" in fig["reason"]


def test_throttling_inside_get_shares_full_fails_with_yahoo_rate_limited(tmp_path: Path):
    """HTTP 429 inside get_shares_full() ends the load with yahoo_rate_limited."""
    thr_store = AdhocStore(tmp_path / "inputs_shares", clock=lambda: NOW)
    thr_service = FreshLoadService(
        thr_store,
        ticker_factory=_FakeYahoo(throttle_on="shares").ticker,
        sleep=lambda _: None,
        clock=lambda: NOW,
    )
    thr = thr_service.start("THR2")
    assert thr_service.wait_for_idle(timeout=5)
    thr_state = thr_service.status_and_facts(thr["load_id"])
    assert thr_state["available"] is False
    assert thr_state["status"] == "fehlgeschlagen"
    assert thr_state["code"] == "yahoo_rate_limited"
    assert "gedrosselt" in thr_state["reason"]


def test_daily_limit_holds_across_berlin_dst_fallback_day(tmp_path: Path):
    """A 25-hour Berlin DST fallback day still enforces the 20/day cap after 24h cleanup."""
    # 2026-10-25 is a 25-hour Berlin day (CEST -> CET).
    current = {"now": datetime(2026, 10, 24, 22, 30, tzinfo=UTC)}  # 2026-10-25 00:30+02:00
    dst_store = AdhocStore(tmp_path / "inputs_dst", clock=lambda: current["now"])
    service = FreshLoadService(
        dst_store,
        ticker_factory=_FakeYahoo().ticker,
        sleep=lambda _: None,
        clock=lambda: current["now"],
    )
    for i in range(FRESH_LOAD_DAILY_LIMIT):
        res = service.start(f"DST{i}")
        assert res["accepted"] is True
        assert service.wait_for_idle(timeout=5)

    # 24h15m later is still 2026-10-25 (23:45+01:00) in Berlin; store.cleanup() expires the earlier files.
    current["now"] = datetime(2026, 10, 25, 22, 45, tzinfo=UTC)
    refused = service.start("DST20")
    assert refused["accepted"] is False
    assert refused["code"] == "daily_limit_reached"

    # Once Berlin crosses midnight into 2026-10-26, the cap resets.
    current["now"] = datetime(2026, 10, 25, 23, 5, tzinfo=UTC)
    allowed = service.start("DST20")
    assert allowed["accepted"] is True
    assert service.wait_for_idle(timeout=5)


def test_revenue_is_derived_when_provider_omits_total_revenue():
    """Without ``Total Revenue`` the facts use gross profit plus cost, never operating revenue."""
    bundle = _complete_synthetic_bundle("SYN1")
    income = bundle["income"]
    expected = income.loc["Total Revenue"].astype(float)
    income.loc["Cost Of Revenue"] = expected - income.loc["Gross Profit"].astype(float)
    income.loc["Operating Revenue"] = expected * 2
    bundle["income"] = income.drop(index="Total Revenue")

    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")

    values = {item["period"]["end"]: float(item["value"]) for item in facts["financials"]["revenue"] if item["value"]}
    assert values
    for end, value in values.items():
        assert value == pytest.approx(expected[pd.Timestamp(end)])

    bundle["income"] = bundle["income"].drop(index="Cost Of Revenue")
    facts = build_value_facts(bundle, as_of=NOW, source_kind="stored")
    assert all(item["value"] is None for item in facts["financials"]["revenue"])
