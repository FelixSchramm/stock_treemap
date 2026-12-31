"""Tests for calculate_dcf_cases and get_portfolio_fit MCP tools (#521).

All fixtures are synthetic and strictly offline. Covers AC1 through AC7 plus
fresh-load UUID4 handling, tool descriptions and validation edge cases.
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from starlette.testclient import TestClient

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.analysis_scenarios import scenario_assumptions
from portfolio_dashboard.analysis_session import encode_statements
from portfolio_dashboard.backend import analysis_store, store
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS, AdhocStore
from portfolio_dashboard.backend.export import _populate_demo_store, export_snapshot
from portfolio_dashboard.dcf import calculate_scenarios
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import Company as ExplorationCompany
from portfolio_dashboard.fundamentals import FundamentalField, QualityStatus
from portfolio_dashboard.fundamentals_demo import (
    DEMO_FUNDAMENTALS_TIMESTAMP,
    DEMO_VALUED_ID,
    demo_fundamentals_loader,
    demo_registry,
    demo_scenario_document,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.mcp_server.dcf_tools import (
    MANUAL_SUPPLEMENT_LABEL,
    _safety_margin_percent,
)
from portfolio_dashboard.mcp_server.server import McpSettings, create_mcp_app
from portfolio_dashboard.mcp_server.value_facts import FreshLoadService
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
from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import (
    Concentration,
    Contribution,
    DepotRisk,
    Risk,
    StressCase,
    StressRule,
    Volatility,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.valuation_overview import (
    Coverage,
    Status,
    build_valuation_trend_matrix,
)
from portfolio_dashboard.valuation_rows import OverviewRow
from portfolio_dashboard.valuation_snapshot import ValuationDetail, ValuationOverview
from portfolio_dashboard.valuations import value_portfolio
from portfolio_dashboard.value_facts import build_value_facts
from portfolio_dashboard.watchlist_quotes import (
    WatchlistBundle,
    sheet_entry,
)
from portfolio_dashboard.watchlist_sheet import (
    WatchlistItem,
    WatchlistMapping,
    WatchlistRowStatus,
    WatchlistSnapshot,
)

NOW = DEMO_FUNDAMENTALS_TIMESTAMP
TEST_TOKEN = "T" * 40
PUBLIC_HOST = "mcp.example.test"
MCP_HEADERS = {
    "X-API-Key": TEST_TOKEN,
    "Host": PUBLIC_HOST,
    "Origin": "https://claude.ai",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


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


def _case_inputs(
    *,
    wacc: float | str = "0.10",
    terminal_growth: float | str = "0.025",
    roic: float | str = "0.15",
    margin: float | str = "0.20",
    growth: float | str = "0.10",
    rationale: str = "Synthetische Annahme",
) -> dict[str, object]:
    """Build one valid driver dict matching the scenario model."""
    return {
        "revenue_growth": [growth] * 5,
        "ebit_margin": [margin] * 5,
        "tax_rate": "0.20",
        "da_pct_revenue": "0.05",
        "capex_pct_revenue": "0.07",
        "nwc_pct_revenue_change": "0.10",
        "wacc": wacc,
        "terminal_growth": terminal_growth,
        "sustainable_roic": roic,
        "rationale": rationale,
    }


def _three_cases(**overrides) -> dict[str, dict[str, object]]:
    """Build three distinct valid DCF cases (cautious, base, optimistic)."""
    return {
        "cautious": _case_inputs(growth="0.05", margin="0.16", wacc="0.11", terminal_growth="0.02", roic="0.12"),
        "base": _case_inputs(growth="0.08", margin="0.20", wacc="0.10", terminal_growth="0.025", roic="0.15"),
        "optimistic": _case_inputs(growth="0.12", margin="0.24", wacc="0.09", terminal_growth="0.03", roic="0.18"),
        **overrides,
    }


def _integer_volume(frame: pd.DataFrame) -> pd.DataFrame:
    """Round synthetic volumes to integers for ``analysis_store.save_history``."""
    copy = frame.copy()
    copy["Volume"] = copy["Volume"].round().astype("int64")
    return copy


def _synthetic_bundle(
    symbol: str = "SYN1",
    *,
    name: str = "Synthetic Alpha Corp",
    exchange: str = "FRA",
    trading_currency: str = "EUR",
    reporting_currency: str = "EUR",
    equity_form: EquityForm | None = EquityForm.SHARE,
    info_overrides: dict | None = None,
    missing_capex_fy2025: bool = False,
    negative_fcff: bool = False,
    close_price: float = 100.0,
) -> dict:
    """Build a deterministic synthetic exploration bundle with matching annual dates."""
    company = ExplorationCompany(
        name=name,
        symbol=symbol,
        exchange=exchange,
        currency=trading_currency,
        origins=("depot",),
        row_key=symbol,
        scale=Decimal(1),
        equity_form=equity_form,
    )
    bundle = demo_bundle(company)
    bundle["retrieved_at"] = NOW.isoformat()
    bundle["info"]["financialCurrency"] = reporting_currency
    bundle["info"]["currency"] = trading_currency
    bundle["info"]["quoteType"] = "EQUITY"
    bundle["info"]["longName"] = name
    bundle["info"]["industryKey"] = "software-infrastructure"
    bundle["info"]["sectorKey"] = "technology"
    bundle["info"]["country"] = "United States"
    bundle["info"]["sharesOutstanding"] = 10_000_000.0

    # Align statement dates to 2022..2025 year ends so they stay fresh at NOW (2026-10-23).
    ends = [pd.Timestamp(f"{yr}-12-31") for yr in (2025, 2024, 2023, 2022)]
    balance_ends = [*ends, pd.Timestamp("2021-12-31")]
    million = 1_000_000.0
    revs = [1000 * million, 920 * million, 850 * million, 780 * million]
    ebits = [150 * million, 140 * million, 130 * million, 120 * million]
    das = [50 * million, 45 * million, 40 * million, 35 * million]
    capex_vals = [-500 * million, -40 * million, -35 * million, -30 * million] if negative_fcff else [
        -40 * million, -38 * million, -35 * million, -30 * million
    ]
    if missing_capex_fy2025:
        capex_vals[0] = np.nan

    bundle["income"] = pd.DataFrame(
        {
            end: [rev, ebit, ebit * 0.8, 10_000_000.0]
            for end, rev, ebit in zip(ends, revs, ebits, strict=True)
        },
        index=["Total Revenue", "Operating Income", "Net Income", "Diluted Average Shares"],
    )
    bundle["balance"] = pd.DataFrame(
        {
            end: [
                200 * million,
                100 * million,
                50 * million,
                100 * million,
                100 * million,
                0.0,
                10_000_000.0,
            ]
            for end in balance_ends
        },
        index=[
            "Current Assets",
            "Current Liabilities",
            "Cash And Cash Equivalents",
            "Total Debt",
            "Long Term Debt And Capital Lease Obligation",
            "Current Debt",
            "Ordinary Shares Number",
        ],
    )
    bundle["cash"] = pd.DataFrame(
        {
            end: [da, capex, ebit + da]
            for end, da, capex, ebit in zip(ends, das, capex_vals, ebits, strict=True)
        },
        index=["Depreciation And Amortization", "Capital Expenditure", "Operating Cash Flow"],
    )
    prices = bundle["prices"][symbol].copy()
    prices["Close"] = close_price
    prices["Adj Close"] = close_price
    bundle["prices"][symbol] = prices
    if info_overrides:
        bundle["info"].update(info_overrides)
    return bundle


def _build_demo_report_set():
    """Return the verified demo listing, loader entry and ScenarioDocument."""
    listing = next(
        item for item in demo_registry()
        if (item.instrument.instrument_id, item.instrument.trading_venue) == (DEMO_VALUED_ID, "FRA")
    )
    entry = demo_fundamentals_loader().load([listing.instrument]).entry(listing.instrument)
    document = demo_scenario_document(entry.report_set)
    return listing, entry, document


def _overview_row(key: str, name: str, ticker: str) -> OverviewRow:
    """Build a minimal synthetic ``OverviewRow`` pointing at ``detail_key=key``."""
    return OverviewRow(
        index=0,
        key=key,
        detail_key=key,
        name=name,
        ticker=ticker,
        category="Tech",
        in_portfolio=True,
        on_watchlist=False,
        product="Aktie",
        considered=True,
        status=Status.VALUED,
        status_text="Verfügbar",
        reasons=(),
        notes=(),
        price_label="100,00 EUR",
        price_source="Anbieter",
        scenarios=(),
        target_label="n. v.",
        margin_label="n. v.",
        comparison_text="n. v.",
        position_text="n. v.",
        stand_short="23.10.2026",
        stand_lines=(),
    )


def _write_dcf_snapshot(
    tmp_path: Path,
    *,
    document=None,
    entry=None,
    bundle: dict | None = None,
    company_key: str = "DEMO-A.SYN",
    isin: str = DEMO_VALUED_ID,
    symbol: str = "DEMO-A.SYN",
    depot_positions: tuple[Position, ...] | None = None,
    depot_risk: DepotRisk | None = None,
    watchlist_items: tuple[WatchlistItem, ...] | None = None,
    correlations: dict[str, tuple[Figure, ...]] | None = None,
    with_detail: bool = True,
) -> tuple[Path, Path]:
    """Write a synthetic master DB and exported snapshot directory."""
    db_path = tmp_path / "master.sqlite"
    snap_dir = tmp_path / "snapshot"
    day = NOW.date()
    with closing(store.open_store(db_path)) as db:
        _populate_demo_store(db)
        with db:
            if bundle is not None:
                comp = store.Company(
                    key=company_key,
                    yahoo_symbol=bundle["symbol"],
                    isin=isin,
                    name=bundle["name"],
                    kind="stock",
                    currency=bundle["currencies"][bundle["symbol"]],
                    exchange=bundle["exchange"],
                    sources=("depot",),
                    scale=Decimal(1),
                    equity_form=bundle.get("equity_form"),
                )
                store.upsert_company(db, comp)
                meta = analysis_store.bundle_metadata(comp, NOW)
                meta["currencies"][bundle["symbol"]] = bundle["currencies"][bundle["symbol"]]
                meta["price_keys"] = {s: s for s in bundle["prices"] if s != bundle["symbol"]}
                meta["price_keys"][bundle["symbol"]] = company_key
                analysis_store.save_history(
                    db, company_key, _integer_volume(bundle["prices"][bundle["symbol"]]), NOW
                )
                analysis_store.save_dataset(db, company_key, "bundle", meta, day, NOW)
                for s, frame in bundle["prices"].items():
                    if s != bundle["symbol"]:
                        analysis_store.save_history(db, s, _integer_volume(frame), NOW)
                for ds_name in ("info", "income", "balance", "cash"):
                    if ds_name in bundle:
                        analysis_store.save_dataset(db, company_key, ds_name, bundle[ds_name], day, NOW)
            if with_detail and document is not None and entry is not None:
                eff = document.effective_report_set()
                detail = ValuationDetail(
                    entry,
                    "demo",
                    document.revision,
                    vd.history_table(eff),
                    vd.bridge_table(eff),
                    vd.source_lines(document, eff),
                    (),
                    (),
                    document,
                )
                row = _overview_row(
                    company_key,
                    bundle["name"] if bundle is not None else "Demo Alpha",
                    symbol,
                )
                overview = ValuationOverview(
                    (row,), Coverage(1, 1, 1, 0, 0, 0, ()), build_valuation_trend_matrix(()), ()
                )
                store.upsert_result(db, store.Result("valuation", "", "overview", day, overview))
                store.upsert_result(db, store.Result("valuation", company_key, "detail", day, detail))
            if depot_positions is not None:
                snap = PortfolioSnapshot(NOW, SnapshotStatus.COMPLETE, depot_positions, ())
                listings = tuple(
                    VerifiedListing(pos.instrument, equity_form=EquityForm.SHARE)
                    for pos in depot_positions
                )
                val = value_portfolio(snap, listings)
                bundle_obj = DashboardBundle(
                    available=True,
                    snapshot=snap,
                    valuation=val,
                    returns=portfolio_returns(val),
                    course_performances={},
                    period_reasons={},
                    last_attempt_at=NOW,
                )
                store.upsert_result(db, store.Result("depot", "", "bundle", day, bundle_obj))
                store.upsert_result(db, store.Result("depot", "", "listings", day, listings))
                store.upsert_snapshot(db, store.Snapshot(day, "depot", bundle_obj, NOW))
            if depot_risk is not None:
                store.upsert_result(db, store.Result("depot", "", "risk", day, depot_risk))
            elif depot_positions is not None:
                db.execute("DELETE FROM results WHERE scope = 'depot' AND name = 'risk'")
            if watchlist_items is not None:
                wl_snap = WatchlistSnapshot(NOW, SnapshotStatus.COMPLETE, watchlist_items, ())
                entries = tuple(sheet_entry(item) for item in watchlist_items)
                wl = WatchlistBundle(True, wl_snap, entries, NOW)
                store.upsert_result(db, store.Result("watchlist", "", "bundle", day, wl))
                store.upsert_snapshot(db, store.Snapshot(day, "watchlist", wl, NOW))
            if correlations is not None:
                store.upsert_result(db, store.Result("watchlist", "", "correlation", day, correlations))
        export_snapshot(db, snap_dir)
    return db_path, snap_dir


def _make_client(
    snap_dir: Path,
    db_path: Path | None = None,
    fresh_loads: FreshLoadService | None = None,
) -> TestClient:
    """Create a TestClient around the authenticated MCP ASGI app."""
    app = create_mcp_app(
        SnapshotSource.from_dir(snap_dir),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        master_db_path=db_path,
        fresh_load_service=fresh_loads,
    )
    return TestClient(app)


def test_tool_description_requires_chat_confirmation(tmp_path: Path) -> None:
    """The tool description instructs Claude to confirm value and source before setting confirmed_by_owner."""
    _, snap_dir = _write_dcf_snapshot(tmp_path)
    with _make_client(snap_dir) as client:
        res = client.post("/mcp", headers=MCP_HEADERS, json=_rpc("tools/list"))
        assert res.status_code == 200
        tools = {t["name"]: t for t in res.json()["result"]["tools"]}
        desc = tools["calculate_dcf_cases"]["description"]
        assert "confirmed_by_owner" in desc
        assert "Chat" in desc
        assert "niemals abgerufen" in desc
        assert tools["calculate_dcf_cases"]["annotations"]["readOnlyHint"] is True
        assert tools["get_portfolio_fit"]["annotations"]["readOnlyHint"] is True


def test_ac1_three_cases_match_direct_core_and_safety_margin(tmp_path: Path) -> None:
    """AC1: Three MCP DCF results equal direct dcf.calculate_scenarios; 125 vs 100 -> 20.00 %."""
    assert _safety_margin_percent(Decimal("125"), Decimal("100")) == Decimal("20.00")

    _, entry, document = _build_demo_report_set()
    bundle = _synthetic_bundle(
        symbol="DEMO-A.SYN",
        name="Demo Alpha",
        exchange="FRA",
        trading_currency="EUR",
        reporting_currency="EUR",
        close_price=100.0,
    )
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path,
        document=document,
        entry=entry,
        bundle=bundle,
    )
    cases = _three_cases()
    eff = document.effective_report_set()
    expected_assumptions = tuple(
        scenario_assumptions(
            {
                **cases[s.value],
                "rationale": {"text": cases[s.value]["rationale"]},
                "investment_phase_reason": None,
            },
            eff,
            s,
            base_revenue=Decimal("1000000000"),
            valuation_at=NOW,
            confirmed_at=NOW,
            confirmation_reference="mcp-calculation",
        )
        for s in Scenario
    )
    expected = calculate_scenarios(eff, expected_assumptions)

    with _make_client(snap_dir, db_path) as client:
        is_error, data = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": cases}
        )
        assert not is_error
        assert data["available"] is True
        assert data["stored"] is False
        assert data["supplements"] == []
        for calc in expected.calculations:
            key = calc.result.scenario.value
            got = data["cases"][key]
            assert Decimal(got["value_per_share"]["value"]) == calc.result.value_per_share
            assert Decimal(got["terminal_value_share_percent"]["value"]) == (
                calc.result.terminal_value_share * Decimal(100)
            )
            assert got["inputs_used"]["wacc"] == cases[key]["wacc"]
            assert got["inputs_used"]["terminal_growth"] == cases[key]["terminal_growth"]
            assert len(got["inputs_used"]["forecast_years"]) == 5
            assert got["inputs_used"]["terminal_plan"]["nopat"] is not None
            expected_margin = (
                (calc.result.value_per_share - Decimal("100"))
                / calc.result.value_per_share
                * Decimal(100)
            ).quantize(Decimal("0.01"))
            assert Decimal(got["safety_margin_percent"]["value"]) == expected_margin


def test_ac2_rejects_two_cases_missing_input_and_invalid_growth(tmp_path: Path) -> None:
    """AC2: Two cases, missing driver or terminal_growth >= wacc is refused naming the field."""
    _, entry, document = _build_demo_report_set()
    bundle = _synthetic_bundle(symbol="DEMO-A.SYN", name="Demo Alpha", exchange="FRA")
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=document, entry=entry, bundle=bundle
    )
    with _make_client(snap_dir, db_path) as client:
        two_cases = _three_cases()
        del two_cases["optimistic"]
        is_error, msg = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": two_cases}, req_id=1
        )
        assert is_error
        assert "optimistic" in msg

        missing_wacc = _three_cases()
        del missing_wacc["base"]["wacc"]
        is_error, msg = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": missing_wacc}, req_id=2
        )
        assert is_error
        assert "wacc" in msg

        bad_growth = _three_cases()
        bad_growth["base"]["terminal_growth"] = "0.10"
        bad_growth["base"]["wacc"] = "0.10"
        is_error, msg = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": bad_growth}, req_id=3
        )
        assert is_error
        assert "terminal_growth" in msg
        assert "wacc" in msg


@pytest.mark.parametrize(
    ("industry", "expected_code"),
    [
        ("banks-diversified", "issuer_bank"),
        ("insurance-property-casualty", "issuer_insurer"),
        ("reit-industrial", "issuer_reit"),
    ],
)
def test_ac3_and_ac7_hard_blocks_cannot_be_lifted(
    tmp_path: Path, industry: str, expected_code: str
) -> None:
    """AC3 & AC7: Banks, insurers and REITs return the existing block reason even with supplements."""
    bundle = _synthetic_bundle(
        symbol="BLK1",
        name="Blocked Corp",
        exchange="NMS",
        trading_currency="USD",
        reporting_currency="USD",
        info_overrides={"industryKey": industry, "sectorKey": "financial-services"},
    )
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path,
        bundle=bundle,
        company_key="BLK1",
        isin="US0000000001",
        symbol="BLK1",
        with_detail=False,
    )
    supplements = [
        {
            "field": "capex",
            "period": "FY2025",
            "value": 1000000,
            "currency": "USD",
            "source_title": "Annual Report",
            "source_link": "https://example.test/10k",
            "source_date": "2026-02-01",
            "confirmed_by_owner": True,
        }
    ]
    with _make_client(snap_dir, db_path) as client:
        is_error, data = _call_tool(
            client,
            "calculate_dcf_cases",
            {"share": "BLK1", "cases": _three_cases(), "supplements": supplements},
        )
        assert not is_error
        assert data["available"] is False
        assert data["blocked"] is True
        assert data["code"] == expected_code
        assert data["reason"] == DCF_BLOCKS[expected_code]
        assert data["cases"] is None


def test_ac3_unusable_cash_flow_returns_block_reason_and_no_value(tmp_path: Path) -> None:
    """AC3: Negative historical FCFF without investment_phase_reason returns block and no value."""
    _, entry, document = _build_demo_report_set()
    orig = next(
        o for o in document.originals.observations
        if o.field is FundamentalField.CAPEX
        and hasattr(o.period, "end")
        and o.period.end.year == 2025
    )
    huge_capex_doc = vd.add_manual(
        document,
        vd.build_manual(
            document,
            vd.ManualItem(vd.item_key(orig), orig, "Capex", vd.ManualPurpose.NORMALIZATION, None),
            vd.ManualForm("900", "test", "test", True),
            now=NOW,
        )[0],
        NOW,
    )
    bundle = _synthetic_bundle(symbol="DEMO-A.SYN", name="Demo Alpha", exchange="FRA")
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=huge_capex_doc, entry=entry, bundle=bundle
    )
    with _make_client(snap_dir, db_path) as client:
        is_error, data = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": _three_cases()}
        )
        assert not is_error
        assert data["available"] is False
        assert data["blocked"] is True
        assert data["code"] == "historical_fcff_not_positive"
        assert data["cases"] is None


def test_ac4_nothing_stored_and_deterministic(tmp_path: Path) -> None:
    """AC4: Two equal calls return identical results and write no files."""
    _, entry, document = _build_demo_report_set()
    bundle = _synthetic_bundle(symbol="DEMO-A.SYN", name="Demo Alpha", exchange="FRA")
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=document, entry=entry, bundle=bundle
    )
    with _make_client(snap_dir, db_path) as client:
        _, first = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": _three_cases()}, req_id=1
        )
        # Snapshot after the first call so read-only cache hydration and WAL shm setup are excluded.
        mid_files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
        db_bytes_before = db_path.read_bytes()
        _, second = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": _three_cases()}, req_id=2
        )
        after_files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
        db_bytes_after = db_path.read_bytes()
    assert first == second
    assert mid_files == after_files
    assert db_bytes_before == db_bytes_after
    assert first["stored"] is False


def test_ac5_portfolio_fit_weights_cluster_and_correlation(tmp_path: Path) -> None:
    """AC5: Depot 10,000 EUR, category 2,000 EUR, amount 1,000 EUR -> 20.00 % before, 27.27 % after."""
    prov = Provenance(ValuationSource.PROVIDER, NOW, provider="yfinance")
    pos_tech = Position(
        name="Tech One",
        quantity=Decimal("20"),
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id="US1111111111",
            trading_venue="NMS",
            quote_unit=QuoteUnit("EUR", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "TECH1"),
        ),
        category="Tech",
        source_row=2,
        imported_at=NOW,
        valuation=Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
    )
    pos_other = Position(
        name="Health One",
        quantity=Decimal("80"),
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id="US2222222222",
            trading_venue="NMS",
            quote_unit=QuoteUnit("EUR", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "HLTH1"),
        ),
        category="Health",
        source_row=3,
        imported_at=NOW,
        valuation=Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
    )
    risk = DepotRisk(
        risk=Risk(
            as_of=NOW.date(),
            value_eur=Figure(Decimal("10000")),
            top_three_percent=Figure(Decimal("100.00")),
            underlyings=(
                Concentration("US2222222222", Decimal("8000"), Decimal("80.00")),
                Concentration("US1111111111", Decimal("2000"), Decimal("20.00")),
            ),
            categories=(
                Concentration("Health", Decimal("8000"), Decimal("80.00")),
                Concentration("Tech", Decimal("2000"), Decimal("20.00")),
            ),
            leverage_eur=Figure(Decimal("0")),
            products=(),
            leverage_underlyings=(),
            stress=(StressCase(StressRule.LARGEST_UNDERLYINGS, (), Figure(None, "n/a"), Figure(None, "n/a")),),
            volatility=Volatility(
                Figure(Decimal("15.00")),
                Figure(Decimal("14.00")),
                Figure(Decimal("15.00")),
                Figure(Decimal("-3.00")),
                NOW.date(),
                (
                    Contribution("US2222222222", Figure(Decimal("75.00"))),
                    Contribution("US1111111111", Figure(Decimal("25.00"))),
                ),
            ),
            lots=(),
        ),
        names={"US1111111111": "Tech One", "US2222222222": "Health One"},
        report_dates=(),
    )
    correlations = {"TECH1": (Figure(Decimal("0.64")), Figure(Decimal("0.58")))}
    _, snap_dir = _write_dcf_snapshot(
        tmp_path,
        depot_positions=(pos_tech, pos_other),
        depot_risk=risk,
        correlations=correlations,
        with_detail=False,
    )
    with _make_client(snap_dir) as client:
        is_error, data = _call_tool(
            client, "get_portfolio_fit", {"share": "TECH1", "amount_eur": 1000}
        )
        assert not is_error
        assert data["available"] is True
        assert data["held"]["in_depot"] is True
        assert data["held"]["units"]["value"] == "20"
        assert data["held"]["weight_percent"]["value"] == "20.00"
        assert data["category_weight"]["category"] == "Tech"
        assert data["category_weight"]["before_percent"]["value"] == "20.00"
        assert data["category_weight"]["after_percent"]["value"] == "27.27"
        assert data["underlying_weight"]["before_percent"]["value"] == "20.00"
        assert data["underlying_weight"]["after_percent"]["value"] == "27.27"
        assert data["cluster"]["top_three_percent"]["value"] == "100.00"
        assert data["cluster"]["contribution_percent"]["value"] == "25.00"
        assert data["correlation_49w"]["value"] == "0.64"

        # Without amount_eur, after_percent is None with German reason.
        _, no_amt = _call_tool(client, "get_portfolio_fit", {"share": "TECH1"}, req_id=2)
        assert no_amt["category_weight"]["before_percent"]["value"] == "20.00"
        assert no_amt["category_weight"]["after_percent"]["value"] is None
        assert no_amt["category_weight"]["after_percent"]["reason"] is not None

        # Negative amount_eur is refused naming amount_eur.
        is_err, err_msg = _call_tool(
            client, "get_portfolio_fit", {"share": "TECH1", "amount_eur": -50}, req_id=3
        )
        assert is_err
        assert "amount_eur" in err_msg


def test_ac5_watchlist_only_share_missing_correlation_reason(tmp_path: Path) -> None:
    """Watchlist-only share reports 0 held units and explicit missing correlation reason."""
    prov = Provenance(ValuationSource.PROVIDER, NOW, provider="yfinance")
    pos_tech = Position(
        name="Tech One",
        quantity=Decimal("20"),
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id="US1111111111",
            trading_venue="NMS",
            quote_unit=QuoteUnit("EUR", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "TECH1"),
        ),
        category="Tech",
        source_row=2,
        imported_at=NOW,
        valuation=Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
    )
    pos_other = Position(
        name="Health One",
        quantity=Decimal("80"),
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id="US2222222222",
            trading_venue="NMS",
            quote_unit=QuoteUnit("EUR", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "HLTH1"),
        ),
        category="Health",
        source_row=3,
        imported_at=NOW,
        valuation=Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
    )
    wl_item = WatchlistItem(
        name="Watch Tech",
        source_row=2,
        sheet_price=Valuation(Decimal("50"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
        status=WatchlistRowStatus.MAPPED,
        mapping=WatchlistMapping("WTCH", "NMS", "USD", InstrumentType.STOCK),
        ticker="WTCH",
        instrument_type=InstrumentType.STOCK,
        category="Tech",
        isin="US3333333333",
    )
    _, snap_dir = _write_dcf_snapshot(
        tmp_path,
        depot_positions=(pos_tech, pos_other),
        watchlist_items=(wl_item,),
        correlations={},
        with_detail=False,
    )
    with _make_client(snap_dir) as client:
        is_error, data = _call_tool(
            client, "get_portfolio_fit", {"share": "WTCH", "amount_eur": "1000"}
        )
        assert not is_error
        assert data["held"]["in_depot"] is False
        assert data["held"]["units"]["value"] == "0"
        assert data["held"]["weight_percent"]["value"] == "0.00"
        assert data["category_weight"]["before_percent"]["value"] == "20.00"
        assert data["category_weight"]["after_percent"]["value"] == "27.27"
        assert data["underlying_weight"]["before_percent"]["value"] == "0.00"
        assert data["correlation_49w"]["value"] is None
        assert data["correlation_49w"]["reason"] is not None


def _document_with_missing_capex():
    """Return a demo ScenarioDocument where FY2025 CAPEX is missing in own data."""
    _, entry, document = _build_demo_report_set()
    orig_report = document.originals
    new_obs = tuple(
        replace(o, value=None, status=ValueStatus.MISSING)
        if o.field is FundamentalField.CAPEX
        and hasattr(o.period, "end")
        and o.period.end.year == 2025
        else o
        for o in orig_report.observations
    )
    patched_report = replace(orig_report, observations=new_obs)
    patched_doc = vd.new_document(patched_report, NOW)
    for manual in document.manual_values:
        if manual.adjustment.original.field is not FundamentalField.CAPEX:
            patched_doc = vd.add_manual(
                patched_doc,
                replace(manual, inputs=vd.InputReference.from_report_set(patched_report)),
                NOW,
            )
    return entry, patched_doc


def test_ac6_missing_capex_refused_then_accepted_with_supplement(tmp_path: Path) -> None:
    """AC6: Missing capex refuses without supplement, succeeds with confirmed supplement and marks it."""
    entry, patched_doc = _document_with_missing_capex()
    bundle = _synthetic_bundle(
        symbol="DEMO-A.SYN",
        name="Demo Alpha",
        exchange="FRA",
        missing_capex_fy2025=True,
    )
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=patched_doc, entry=entry, bundle=bundle
    )
    supplement = {
        "field": "capex",
        "period": "FY2025",
        "value": 40_000_000,
        "currency": "EUR",
        "source_title": "Synthetic Annual Report 2025",
        "source_link": "https://example.test/annual-report-2025",
        "source_date": "2026-03-01",
        "confirmed_by_owner": True,
    }
    with _make_client(snap_dir, db_path) as client:
        is_error, msg = _call_tool(
            client, "calculate_dcf_cases", {"share": "DEMO-A.SYN", "cases": _three_cases()}, req_id=1
        )
        assert is_error
        assert "capex" in msg

        is_error, data = _call_tool(
            client,
            "calculate_dcf_cases",
            {"share": "DEMO-A.SYN", "cases": _three_cases(), "supplements": [supplement]},
            req_id=2,
        )
        assert not is_error
        assert data["available"] is True
        assert all(
            data["cases"][k]["value_per_share"]["value"] is not None
            for k in ("cautious", "base", "optimistic")
        )
        assert len(data["supplements"]) == 1
        sup_out = data["supplements"][0]
        assert sup_out["field"] == "capex"
        assert sup_out["period"] == "FY2025"
        assert sup_out["label"] == MANUAL_SUPPLEMENT_LABEL
        assert sup_out["quality_status"] == QualityStatus.MANUALLY_SUPPLEMENTED.value
        assert sup_out["source_title"] == "Synthetic Annual Report 2025"
        assert sup_out["source_link"] == "https://example.test/annual-report-2025"
        assert sup_out["source_date"] == "2026-03-01"
        assert QualityStatus.MANUALLY_SUPPLEMENTED.value in data["quality_status"]


def test_ac7_rejects_invalid_supplements_and_own_value_override(tmp_path: Path) -> None:
    """AC7: Reject missing confirmation, source, period, wrong currency, or replacing own value."""
    entry, patched_doc = _document_with_missing_capex()
    bundle = _synthetic_bundle(
        symbol="DEMO-A.SYN",
        name="Demo Alpha",
        exchange="FRA",
        missing_capex_fy2025=True,
    )
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=patched_doc, entry=entry, bundle=bundle
    )
    base_sup = {
        "field": "capex",
        "period": "FY2025",
        "value": 40_000_000,
        "currency": "EUR",
        "source_title": "Annual Report 2025",
        "source_link": "https://example.test/report",
        "source_date": "2026-03-01",
        "confirmed_by_owner": True,
    }
    bad_cases = [
        ({**base_sup, "confirmed_by_owner": False}, "confirmed_by_owner"),
        ({k: v for k, v in base_sup.items() if k != "source_title"}, "source_title"),
        ({**base_sup, "source_link": "http://example.test/insecure"}, "source_link"),
        ({k: v for k, v in base_sup.items() if k != "source_date"}, "source_date"),
        ({k: v for k, v in base_sup.items() if k != "period"}, "period"),
        ({**base_sup, "currency": "USD"}, "USD"),
        # FY2024 capex is already present in own data -> must never be replaced.
        ({**base_sup, "period": "FY2024"}, "capex"),
    ]
    with _make_client(snap_dir, db_path) as client:
        for idx, (sup, expected_token) in enumerate(bad_cases, start=1):
            is_error, msg = _call_tool(
                client,
                "calculate_dcf_cases",
                {"share": "DEMO-A.SYN", "cases": _three_cases(), "supplements": [sup]},
                req_id=idx,
            )
            assert is_error, f"Expected error for {sup}"
            assert "capex" in msg
            assert expected_token in msg


    # Non-latest revenue gap must never overwrite existing latest-year base revenue.
    bundle_missing_2022 = _synthetic_bundle(
        symbol="DEMO-A.SYN",
        name="Demo Alpha",
        exchange="FRA",
        missing_capex_fy2025=True,
    )
    bundle_missing_2022["income"].loc["Total Revenue", pd.Timestamp("2022-12-31")] = np.nan
    rev2022_dir = tmp_path / "rev2022"
    rev2022_dir.mkdir()
    db2, snap2 = _write_dcf_snapshot(
        rev2022_dir, document=patched_doc, entry=entry, bundle=bundle_missing_2022
    )
    with _make_client(snap2, db2) as client2:
        is_err, msg = _call_tool(
            client2,
            "calculate_dcf_cases",
            {
                "share": "DEMO-A.SYN",
                "cases": _three_cases(),
                "supplements": [
                    base_sup,
                    {
                        **base_sup,
                        "field": "revenue",
                        "period": "FY2022",
                        "value": 500_000_000,
                    },
                ],
            },
            req_id=99,
        )
        assert is_err
        assert "revenue" in msg


def test_revenue_supplement_requires_latest_year_and_works_without_bundle(tmp_path: Path) -> None:
    """Missing base revenue (detail without master bundle) accepts only latest-year supplement."""
    _, entry, document = _build_demo_report_set()
    bundle = _synthetic_bundle(symbol="DEMO-A.SYN", name="Demo Alpha", exchange="FRA")
    _, snap_dir = _write_dcf_snapshot(tmp_path, document=document, entry=entry, bundle=bundle)
    with _make_client(snap_dir, db_path=None) as client:
        # Older year revenue is refused.
        is_err, msg = _call_tool(
            client,
            "calculate_dcf_cases",
            {
                "share": "DEMO-A.SYN",
                "cases": _three_cases(),
                "supplements": [
                    {
                        "field": "revenue",
                        "period": "FY2022",
                        "value": 500_000_000,
                        "currency": "EUR",
                        "source_title": "Annual Report",
                        "source_link": "https://example.test/report",
                        "source_date": "2026-03-01",
                        "confirmed_by_owner": True,
                    }
                ],
            },
            req_id=1,
        )
        assert is_err
        assert "revenue" in msg

        # Latest fiscal year (FY2025) revenue succeeds and is marked as supplemented.
        is_err, data = _call_tool(
            client,
            "calculate_dcf_cases",
            {
                "share": "DEMO-A.SYN",
                "cases": _three_cases(),
                "supplements": [
                    {
                        "field": "revenue",
                        "period": "FY2025",
                        "value": 1_000_000_000,
                        "currency": "EUR",
                        "source_title": "Annual Report 2025",
                        "source_link": "https://example.test/report-2025",
                        "source_date": "2026-03-01",
                        "confirmed_by_owner": True,
                    }
                ],
            },
            req_id=2,
        )
        assert not is_err, data
        assert data["available"] is True
        assert data["base_revenue"]["value"] == "1000000000.00"
        assert data["base_revenue"]["as_of"] == "2025-12-31"
        assert data["supplements"][0]["field"] == "revenue"
        assert data["supplements"][0]["period"] == "FY2025"
        assert data["supplements"][0]["quality_status"] == QualityStatus.MANUALLY_SUPPLEMENTED.value


def test_portfolio_fit_correlation_lookup_is_case_insensitive(tmp_path: Path) -> None:
    """Mixed-case correlation keys still match uppercased resolved symbols."""
    prov = Provenance(ValuationSource.PROVIDER, NOW, provider="yfinance")
    pos = Position(
        name="Mixed One",
        quantity=Decimal("10"),
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id="US4444444444",
            trading_venue="NMS",
            quote_unit=QuoteUnit("EUR", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", "Mix1.DE"),
        ),
        category="Tech",
        source_row=2,
        imported_at=NOW,
        valuation=Valuation(Decimal("100"), ValueStatus.AVAILABLE, prov, QuoteUnit("EUR", Decimal(1))),
    )
    _, snap_dir = _write_dcf_snapshot(
        tmp_path,
        depot_positions=(pos,),
        correlations={"Mix1.DE": (Figure(Decimal("0.42")), Figure(Decimal("0.31")))},
        with_detail=False,
    )
    with _make_client(snap_dir) as client:
        is_error, data = _call_tool(client, "get_portfolio_fit", {"share": "Mix1.DE"})
        assert not is_error
        assert data["correlation_49w"]["value"] == "0.42"


def test_fresh_load_uuid_supported(tmp_path: Path) -> None:
    """calculate_dcf_cases works with a finished fresh-load UUID4 and its statements blob."""
    bundle = _synthetic_bundle(
        symbol="NEW1",
        name="Fresh Load Corp",
        exchange="NMS",
        trading_currency="USD",
        reporting_currency="USD",
        close_price=100.0,
    )
    facts = build_value_facts(bundle, as_of=NOW, source_kind="fresh_load")
    shares = pd.Series([10_000_000.0], index=[pd.Timestamp("2026-10-01")])
    statements = encode_statements(bundle, shares)
    assert statements is not None

    adhoc = AdhocStore(tmp_path / "inputs", clock=lambda: NOW)
    job = adhoc.add("facts", "NEW1", "a" * 64)
    adhoc.report(job.id, "running")
    adhoc.finish(
        job.id,
        {
            "bundle": {
                "ticker": "NEW1",
                "as_of": NOW.isoformat(),
                "sections": {
                    "identity": [{"id": "identity.exchange", "value": "NMS"}],
                    "price": [{"id": "price.last_close", "value": 100.0}],
                    "revenue": [
                        {
                            "id": "revenue.FY2025",
                            "value": 1_000_000_000.0,
                            "unit": "USD",
                            "period": {"end": "2025-12-31"},
                        }
                    ],
                },
            },
            "statements": statements,
            "valuation": {"code": "identity_unconfirmed", "reason": DCF_BLOCKS["identity_unconfirmed"]},
            "value_facts": facts,
        },
    )
    fresh_service = FreshLoadService(adhoc, clock=lambda: NOW)
    _, snap_dir = _write_dcf_snapshot(tmp_path, with_detail=False)

    supplements = (
        [
            {
                "field": "operating_tax_rate",
                "period": f"FY{yr}",
                "value": "0.20",
                "unit": "fraction",
                "source_title": "10-K",
                "source_link": "https://example.test/10k",
                "source_date": "2026-02-15",
                "confirmed_by_owner": True,
            }
            for yr in (2022, 2023, 2024, 2025)
        ]
        + [
            {
                "field": field_name,
                "period": "2025-12-31",
                "value": "0",
                "currency": "USD",
                "source_title": "10-K",
                "source_link": "https://example.test/10k",
                "source_date": "2026-02-15",
                "confirmed_by_owner": True,
            }
            for field_name in ("excess_cash", "nonoperating_assets", "preferred_claims", "minority_claims")
        ]
        + [
            {
                "field": "incremental_dilution",
                "period": "2026-10-01",
                "value": "0",
                "unit": "shares",
                "source_title": "10-K",
                "source_link": "https://example.test/10k",
                "source_date": "2026-02-15",
                "confirmed_by_owner": True,
            }
        ]
    )

    with _make_client(snap_dir, fresh_loads=fresh_service) as client:
        is_error, data = _call_tool(
            client,
            "calculate_dcf_cases",
            {"share": job.id, "cases": _three_cases(), "supplements": supplements},
        )
        assert not is_error, data
        assert data["available"] is True
        assert data["share"]["symbol"] == "NEW1"
        assert len(data["supplements"]) == 9
        assert all(s["label"] == MANUAL_SUPPLEMENT_LABEL for s in data["supplements"])
        assert QualityStatus.MANUALLY_SUPPLEMENTED.value in data["quality_status"]
