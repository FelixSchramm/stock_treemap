"""Tests for the Depot, performance, risk and booking MCP tools (#518, AC1-AC6)."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from portfolio_dashboard.backend.depot_performance import demo_journal_result
from portfolio_dashboard.ledger import Transaction, TransactionKind, build_ledger
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.depot_tools import (
    DEFAULT_PAGE_SIZE,
    JOURNAL_CACHE_TTL_SECONDS,
    MAX_PAGE_SIZE,
    CachedJournalReader,
    _depot_payload,
    _format_decimal,
    _performance_payload,
    _risk_payload,
    transactions_payload,
)
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.mcp_server.journal_db_watchlist import (
    DatabaseWatchlistChangeService,
)
from portfolio_dashboard.mcp_server.server import (
    DEFAULT_MCP_PORT,
    create_mcp_app,
    load_settings,
)
from portfolio_dashboard.models import (
    CostBasis,
    CostBasisStatus,
    DataWarning,
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    Provenance,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.sheet_tables import InstrumentRecord, Tables
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.treemap import Performance
from portfolio_dashboard.valuations import value_portfolio

TEST_TOKEN = "synth-test-token-0123456789-abcdef-ghijkl"
PUBLIC_HOST = "depot-synth.example.ts.net"
DEMO_NOW = datetime(2026, 10, 23, 13, 30, tzinfo=UTC)
BASE_URL = f"http://127.0.0.1:{DEFAULT_MCP_PORT}"
MCP_HEADERS = {
    "X-API-Key": TEST_TOKEN,
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def _settings():
    """Build valid synthetic MCP settings."""
    return load_settings(
        {
            "MCP_ENABLED": "1",
            "MCP_TOKEN": TEST_TOKEN,
            "MCP_PUBLIC_HOST": PUBLIC_HOST,
        }
    )


def _call_tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    req_id: int = 1,
) -> tuple[bool, Any]:
    """Invoke one MCP tool over HTTP JSON-RPC and return ``(is_error, payload)``."""
    response = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return False, result["structuredContent"]


def _synthetic_bundle(positions: tuple[Position, ...], *, status: SnapshotStatus = SnapshotStatus.COMPLETE) -> DashboardBundle:
    """Wrap synthetic positions into a ``DashboardBundle`` without network or files."""
    warnings = (DataWarning("missing_quote", "Kurs fehlt."),) if status is SnapshotStatus.PARTIAL else ()
    snapshot = PortfolioSnapshot(DEMO_NOW, status, positions, warnings=warnings)
    valuation = value_portfolio(snapshot, ())
    returns = portfolio_returns(valuation)
    missing = {period: tuple(Performance(None) for _ in valuation.groups) for period in ("Heute", "Woche", "Monat", "Jahr")}
    return DashboardBundle(
        available=True,
        snapshot=snapshot,
        valuation=valuation,
        returns=returns,
        course_performances=missing,
        period_reasons={period: tuple("sheet_fallback" for _ in valuation.groups) for period in missing},
        last_attempt_at=DEMO_NOW,
        status_message="Synthetisch",
    )


def _position(
    name: str,
    isin: str,
    qty: str,
    price: str | None,
    cost: str | None,
    row: int,
    *,
    category: str = "Core",
    ticker: str | None = None,
    observed_at: datetime | None = DEMO_NOW,
) -> Position:
    """Build one synthetic EUR position with optional price and verified cost basis."""
    cost_basis = (
        CostBasis(Decimal(cost), CostBasisStatus.VERIFIED_REMAINING)
        if cost is not None
        else CostBasis()
    )
    valuation = (
        Valuation(
            Decimal(price),
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.SHEET, DEMO_NOW, observed_at=observed_at),
            QuoteUnit("EUR", Decimal("1")),
        )
        if price is not None
        else Valuation(
            None,
            ValueStatus.MISSING,
            Provenance(ValuationSource.SHEET, DEMO_NOW),
            QuoteUnit("EUR", Decimal("1")),
        )
    )
    return Position(
        name=name,
        quantity=Decimal(qty),
        instrument=Instrument(InstrumentType.STOCK, instrument_id=isin, display_ticker=ticker),
        category=category,
        source_row=row,
        imported_at=DEMO_NOW,
        cost_basis=cost_basis,
        valuation=valuation,
    )


def test_format_decimal_is_exact_and_normalizes_zero():
    """Shared numeric formatting keeps exact precision and avoids scientific notation or -0."""
    assert _format_decimal(Decimal("650"), min_decimals=2) == "650.00"
    assert _format_decimal(Decimal("650.5"), min_decimals=2) == "650.50"
    assert _format_decimal(Decimal("650.1234"), min_decimals=2) == "650.1234"
    assert _format_decimal(Decimal("-0.000"), min_decimals=2) == "0.00"
    assert _format_decimal(Decimal("1E-5"), min_decimals=0) == "0.00001"
    assert _format_decimal(Decimal("10.000"), min_decimals=0) == "10"


def test_ac1_ac2_depot_values_weights_gains_and_missing_position_reasons():
    """AC1/AC2: exact domain equality, null+reason for unvalued positions, existing total rules."""
    bundle = _synthetic_bundle(
        (
            _position("Alpha AG", "XXSYNTH00011", "10", "65", "500", 2, ticker="ALP"),
            _position("Beta AG", "XXSYNTH00029", "7", "50", "400", 3, ticker="BET"),
            _position("Gamma AG", "XXSYNTH00037", "5", None, "200", 4, ticker="GAM"),
        ),
        status=SnapshotStatus.PARTIAL,
    )
    payload = _depot_payload(bundle, daily_at=DEMO_NOW.isoformat(), live_at=None)
    assert payload["available"] is True
    assert payload["totals"]["status"] == "partial"
    assert payload["totals"]["is_partial"] is True
    assert payload["totals"]["active_count"] == 3
    assert payload["totals"]["valued_count"] == 2
    assert payload["totals"]["value"] == {
        "value": "1000.00",
        "unit": "EUR",
        "as_of": DEMO_NOW.isoformat(),
        "reason": None,
    }
    assert payload["totals"]["gain"]["value"] == "100.00"

    by_isin = {pos["isin"]: pos for pos in payload["positions"]}
    alpha = by_isin["XXSYNTH00011"]
    assert alpha["value"] == {
        "value": "650.00",
        "unit": "EUR",
        "as_of": DEMO_NOW.isoformat(),
        "reason": None,
    }
    assert alpha["weight_percent"]["value"] == "65.00"
    assert alpha["weight_percent"]["unit"] == "%"
    assert alpha["gain"]["value"] == "150.00"
    assert alpha["gain_percent"]["value"] == "30.00"
    assert alpha["categories"] == ["Core"]

    gamma = by_isin["XXSYNTH00037"]
    assert gamma["value"]["value"] is None
    assert gamma["value"]["unit"] == "EUR"
    assert gamma["value"]["reason"] == "Kurs fehlt"
    assert gamma["weight_percent"]["value"] is None
    assert gamma["weight_percent"]["reason"] == "Kurs fehlt"
    assert gamma["gain"]["value"] is None
    assert gamma["gain"]["reason"] == "Kurs fehlt"

    # All-unvalued snapshot returns null total with a German reason, never 0.
    empty_val = _synthetic_bundle(
        (_position("Gamma AG", "XXSYNTH00037", "5", None, None, 2),),
        status=SnapshotStatus.PARTIAL,
    )
    empty_payload = _depot_payload(empty_val, daily_at=DEMO_NOW.isoformat(), live_at=None)
    assert empty_payload["totals"]["value"]["value"] is None
    assert empty_payload["totals"]["value"]["reason"]


def test_ac1_demo_depot_matches_domain_coordinator():
    """AC1: get_depot over MCP matches the demo SnapshotCoordinator domain results exactly."""
    source = SnapshotSource.from_demo()
    coordinator = SnapshotCoordinator(source, clock=lambda: DEMO_NOW, demo=True)
    coordinator.status(pin=True)
    bundle = coordinator.load()

    app = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW)
    with TestClient(app, base_url=BASE_URL) as client:
        is_error, data = _call_tool(client, "get_depot")

    assert is_error is False
    assert Decimal(data["totals"]["value"]["value"]) == bundle.valuation.total_eur
    for pos, group, ret in zip(data["positions"], bundle.valuation.groups, bundle.returns.groups, strict=True):
        assert Decimal(pos["value"]["value"]) == group.amount_eur
        assert Decimal(pos["weight_percent"]["value"]) == group.weight_fraction * Decimal(100)
        assert pos["gain"]["value"] is None if ret.gain_eur is None else Decimal(pos["gain"]["value"]) == ret.gain_eur
        assert pos["value"]["unit"] == "EUR"
        assert pos["value"]["as_of"] is None  # Demo Sheet prices carry no observed_at timestamp.


def test_ac3_performance_names_start_day_and_returns_comparison_leads():
    """AC3: get_performance exposes start_day and every comparison lead in EUR without curves."""
    coordinator = SnapshotCoordinator(SnapshotSource.from_demo(), clock=lambda: DEMO_NOW, demo=True)
    coordinator.status(pin=True)
    domain_perf = coordinator.depot_performance()
    assert domain_perf is not None

    app = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW)
    with TestClient(app, base_url=BASE_URL) as client:
        is_error, data = _call_tool(client, "get_performance")

    assert is_error is False
    assert data["start_day"] is None
    assert data["as_of"] == domain_perf.performance.as_of.isoformat()
    assert Decimal(data["total"]["gain"]["value"]) == domain_perf.performance.gain_eur.value
    assert "curve" not in data
    assert len(data["comparisons"]) == len(domain_perf.performance.comparisons)
    for out_comp, dom_comp in zip(data["comparisons"], domain_perf.performance.comparisons, strict=True):
        assert out_comp["symbol"] == dom_comp.symbol
        assert out_comp["lead"]["unit"] == "EUR"
        assert Decimal(out_comp["lead"]["value"]) == dom_comp.lead_eur.value
        assert "curve" not in out_comp

    # Configured start day must be surfaced explicitly.
    started = replace(domain_perf, start=date(2024, 3, 8))
    started_payload = _performance_payload(started)
    assert started_payload["start_day"] == "2024-03-08"
    assert "08.03.2024" in started_payload["start_note"]

    # Missing largest_estimated_share_percent keeps the shared {value, unit, as_of, reason} shape.
    no_est_share = _performance_payload(replace(domain_perf, largest_estimated_share_percent=None))
    assert no_est_share["largest_estimated_share_percent"]["value"] is None
    assert no_est_share["largest_estimated_share_percent"]["unit"] == "%"
    assert no_est_share["largest_estimated_share_percent"]["as_of"] == domain_perf.performance.as_of.isoformat()
    assert no_est_share["largest_estimated_share_percent"]["reason"]


def test_risk_matches_demo_domain_without_weekly_series():
    """get_risk returns exact domain figures in the shared shape and omits weekly series."""
    coordinator = SnapshotCoordinator(SnapshotSource.from_demo(), clock=lambda: DEMO_NOW, demo=True)
    coordinator.status(pin=True)
    domain_risk = coordinator.depot_risk()
    assert domain_risk is not None

    app = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW)
    with TestClient(app, base_url=BASE_URL) as client:
        is_error, data = _call_tool(client, "get_risk")

    assert is_error is False
    assert data == _risk_payload(domain_risk)
    assert data["as_of"] == domain_risk.risk.as_of.isoformat()
    assert Decimal(data["value"]["value"]) == domain_risk.risk.value_eur.value
    assert Decimal(data["top_three_percent"]["value"]) == domain_risk.risk.top_three_percent.value
    assert "weekly" not in data["volatility"]


def test_ac4_list_transactions_filter_order_and_pagination():
    """AC4: exact ISIN+kind filter, newest-first order, default 50, max 100 and has_more."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: DEMO_NOW,
        journal_reader=demo_journal_result,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        is_error, data = _call_tool(
            client,
            "list_transactions",
            {"isin": "XXDEMO000011", "kind": "Verkauf"},
        )
        assert is_error is False
        assert data["available"] is True
        assert data["total_count"] == 1
        assert data["page_size"] == DEFAULT_PAGE_SIZE == 50
        assert data["has_more"] is False
        assert data["next_page"] is None
        row = data["transactions"][0]
        assert row["txn_id"] == "D09"
        assert row["isin"] == "XXDEMO000011"
        assert row["kind"] == "Verkauf"
        assert row["amount"] == {"value": "220.00", "unit": "EUR", "as_of": "2025-06-06", "reason": None}
        assert row["tax"] == {"value": "10.55", "unit": "EUR", "as_of": "2025-06-06", "reason": None}

        # Validation rejects page < 1, page_size > 100, unknown kind, and inverted date range.
        for bad_args in (
            {"page": 0},
            {"page_size": 0},
            {"page_size": MAX_PAGE_SIZE + 1},
            {"kind": "Unbekannt"},
            {"from_date": "2026-05-01", "to_date": "2026-04-01"},
            {"from_date": "23.10.2026"},
        ):
            bad_err, bad_msg = _call_tool(client, "list_transactions", bad_args)
            assert bad_err is True
            assert bad_msg

    # Pagination over 120 synthetic bookings verifies newest-first, default 50, max 100, has_more.
    start_day = date(2026, 1, 1)
    many = tuple(
        Transaction(
            f"T{idx:03d}",
            start_day + timedelta(days=idx),
            "XXDEMO000011",
            TransactionKind.BUY,
            Decimal("1"),
            idx + 2,
            amount_eur=Decimal("100"),
        )
        for idx in range(120)
    )
    inst = (InstrumentRecord("XXDEMO000011", "Demo-Aktie A", InstrumentType.STOCK, 2),)
    journal = JournalReadResult(
        PortfolioSnapshot(DEMO_NOW, SnapshotStatus.COMPLETE),
        (),
        Tables(inst, many, ()),
        build_ledger(many),
    )
    p1 = transactions_payload(journal)
    assert len(p1["transactions"]) == 50
    assert p1["transactions"][0]["txn_id"] == "T119"
    assert p1["total_count"] == 120
    assert p1["has_more"] is True
    assert p1["next_page"] == 2

    p3 = transactions_payload(journal, page=3)
    assert len(p3["transactions"]) == 20
    assert p3["transactions"][-1]["txn_id"] == "T000"
    assert p3["has_more"] is False
    assert p3["next_page"] is None

    p100 = transactions_payload(journal, page_size=100)
    assert len(p100["transactions"]) == 100
    assert p100["has_more"] is True

    ranged = transactions_payload(journal, from_date="2026-01-11", to_date="2026-01-13")
    assert [row["txn_id"] for row in ranged["transactions"]] == ["T012", "T011", "T010"]


def test_journal_cache_respects_60_second_ttl_and_skips_failures():
    """Journal cache serves repeated reads within 60s, expires at 60s and never caches failures."""
    now = [DEMO_NOW]
    calls = [0]
    fail = [False]

    def fake_read(attempted_at: datetime) -> JournalReadResult:
        calls[0] += 1
        if fail[0]:
            return JournalReadResult(
                PortfolioSnapshot(
                    attempted_at,
                    SnapshotStatus.FAILED,
                    warnings=(DataWarning("sheet_unavailable", "Sheet not reachable."),),
                )
            )
        return demo_journal_result(attempted_at)

    with pytest.raises(ValueError):
        CachedJournalReader(fake_read, ttl_seconds=JOURNAL_CACHE_TTL_SECONDS + 1)

    cache = CachedJournalReader(fake_read, clock=lambda: now[0])
    first = cache.read()
    now[0] = DEMO_NOW + timedelta(seconds=59)
    second = cache.read()
    assert calls[0] == 1
    assert first is second

    now[0] = DEMO_NOW + timedelta(seconds=60)
    fail[0] = True
    third = cache.read()
    assert calls[0] == 2
    assert third.snapshot.status is SnapshotStatus.FAILED

    # Failed read was not cached, so recovery succeeds on the very next call.
    fail[0] = False
    fourth = cache.read()
    assert calls[0] == 3
    assert fourth.snapshot.status is SnapshotStatus.COMPLETE


def test_journal_cache_does_not_overwrite_newer_entry_with_older_read():
    """A slower older read finishing after a newer read must not roll the cache backwards."""
    import threading

    older_started = threading.Event()
    allow_older_finish = threading.Event()
    older_time = DEMO_NOW + timedelta(seconds=60)
    newer_time = DEMO_NOW + timedelta(seconds=61)
    times = iter((older_time, newer_time))

    def fake_read(attempted_at: datetime) -> JournalReadResult:
        if attempted_at == older_time:
            older_started.set()
            allow_older_finish.wait(timeout=5)
        return demo_journal_result(attempted_at)

    cache = CachedJournalReader(fake_read, clock=lambda: next(times))
    thread = threading.Thread(target=cache.read)
    thread.start()
    assert older_started.wait(timeout=5)
    newer = cache.read()
    allow_older_finish.set()
    thread.join(timeout=5)

    assert newer.snapshot.attempted_at == newer_time
    assert cache._cached is not None
    assert cache._cached[0] == newer_time


def test_ac5_sheet_failure_affects_only_list_transactions(caplog):
    """AC5: Sheet errors (or missing config) affect only list_transactions; other tools work."""
    canary = "CANARY_SHEET_SECRET_42"

    def broken_sheet(_attempted_at: datetime) -> JournalReadResult:
        raise RuntimeError(canary)

    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: DEMO_NOW,
        journal_reader=broken_sheet,
    )
    with caplog.at_level(logging.ERROR), TestClient(app, base_url=BASE_URL) as client:
        err_status, status = _call_tool(client, "get_status", req_id=1)
        err_depot, depot = _call_tool(client, "get_depot", req_id=2)
        err_perf, perf = _call_tool(client, "get_performance", req_id=3)
        err_risk, risk = _call_tool(client, "get_risk", req_id=4)
        err_txn, txns = _call_tool(client, "list_transactions", req_id=5)

    assert err_status is False and status["last_run"]["status"] == "ok"
    assert err_depot is False and depot["available"] is True
    assert err_perf is False and perf["available"] is True
    assert err_risk is False and risk["available"] is True
    assert err_txn is False
    assert txns["available"] is False
    assert "Sheet" in txns["reason"]
    assert canary not in json.dumps(txns)
    assert all(canary not in record.getMessage() for record in caplog.records)

    # Unconfigured Sheet reader returns None and leaves snapshot tools untouched.
    assert mcp_main._build_sheet_journal_reader({}) is None
    unconfigured = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW)
    with TestClient(unconfigured, base_url=BASE_URL) as client:
        assert _call_tool(client, "get_depot")[1]["available"] is True
        txn_res = _call_tool(client, "list_transactions")[1]
        assert txn_res["available"] is False
        assert "konfiguriert" in txn_res["reason"]


def test_ac6_ambiguous_name_returns_candidates_instead_of_guessing():
    """AC6: ambiguous names return all matching candidates in both get_depot and list_transactions."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: DEMO_NOW,
        journal_reader=demo_journal_result,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        err_depot, depot = _call_tool(client, "get_depot", {"name": "Demo"})
        assert err_depot is False
        assert depot["ambiguous"] is True
        assert depot["positions"] == []
        assert [c["name"] for c in depot["candidates"]] == ["Demo-Aktie A", "Demo-Fonds B"]
        assert depot["reason"]

        err_txn, txns = _call_tool(client, "list_transactions", {"name": "Demo-Aktie"})
        assert err_txn is False
        assert txns["ambiguous"] is True
        assert txns["transactions"] == []
        assert [(c["isin"], c["name"]) for c in txns["candidates"]] == [
            ("XXDEMO000011", "Demo-Aktie A"),
            ("XXDEMO000037", "Demo-Aktie C"),
        ]

        # Unique name resolves cleanly without ambiguity.
        err_unique, unique = _call_tool(client, "list_transactions", {"name": "Demo-Fonds B"})
        assert err_unique is False
        assert unique["ambiguous"] is False
        assert unique["total_count"] == 2
        assert all(row["isin"] == "XXDEMO000029" for row in unique["transactions"])

    # Lowercase ISIN in journal still matches after unique name resolution.
    lower_inst = (InstrumentRecord("xxdemo000099", "Lowercase AG", InstrumentType.STOCK, 2),)
    lower_txns = (
        Transaction(
            "L01", date(2026, 2, 1), "xxdemo000099", TransactionKind.BUY, Decimal("1"), 2,
            amount_eur=Decimal("50"),
        ),
    )
    lower_journal = JournalReadResult(
        PortfolioSnapshot(DEMO_NOW, SnapshotStatus.COMPLETE),
        (),
        Tables(lower_inst, lower_txns, ()),
        build_ledger(lower_txns),
    )
    lower_res = transactions_payload(lower_journal, name="Lowercase")
    assert lower_res["ambiguous"] is False
    assert [row["txn_id"] for row in lower_res["transactions"]] == ["L01"]


@pytest.mark.disable_socket
def test_ac5_list_transactions_parity_and_paging_across_sources(tmp_path, monkeypatch):
    """AC5: Sheet and journal_db return the exact same bookings, order and pages without Google access."""
    from test_journal_source_db import _import_into, _sheet_payload
    from test_watchlist_refresh import Response, Session, local_values

    from portfolio_dashboard.backend.settings import load_settings
    from portfolio_dashboard.journal_source import SheetsJournalSource
    from portfolio_dashboard.local_source import DEPOT_VENUES
    from portfolio_dashboard.sheet_tables import (
        INSTRUMENT_COLUMNS,
        PRICE_COLUMNS,
        TRANSACTION_COLUMNS,
    )

    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    frozen = {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                ["XX0000000012", "Synthetic Beta", "Aktie", "share", "", "", "Growth", "NYSE:BET", "BET", "NYQ", "USD", "2026-01-01"],
                ["XX0000000011", "Synthetic Alpha", "Aktie", "share", "", "", "Core", "ETR:ALP", "ALP.DE", "GER", "EUR", "2026-01-01"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", "XX0000000011", "Kauf", 5, "", "1,00", "", 50],
                # Same-day booking ordering must match by txn_id desc regardless of input order.
                ["T00003", "2026-01-03", "XX0000000011", "Kauf", 2, "", "", "", 24],
                ["T00002", "2026-01-03", "XX0000000011", "Verkauf", 1, "", "0,50", "1,25", 15],
                ["T00004", "2026-01-04", "XX0000000011", "Ausbuchung", 1],
                ["T00005", "2026-01-04", "XX0000000012", "Einbuchung", 1, "", "", "", "", "T00004"],
            ],
            "kurse_manuell": [list(PRICE_COLUMNS)],
        },
    }
    private_dir = tmp_path / "private_mcp"
    private_dir.mkdir(mode=0o700)
    db_path = private_dir / "journal.db"
    _import_into(db_path, frozen)

    raw = frozen["tables"]
    sheet_session = Session(
        Response(_sheet_payload((raw["instrumente"], raw["transaktionen"], raw["kurse_manuell"]))),
    )
    sheet_source = SheetsJournalSource(load_settings(local_values()).app_config.source, sheet_session, DEPOT_VENUES)

    monkeypatch.setattr(
        mcp_main,
        "build_readonly_session",
        lambda *_: pytest.fail("Google session must not be built for journal_db"),
    )
    db_reader = mcp_main._build_journal_reader({
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(db_path),
    })
    assert db_reader is not None

    sheet_app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW,
        journal_reader=sheet_source.read_journal,
        journal_source_label="Sheet",
    )
    db_app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW,
        journal_reader=db_reader,
        journal_source_label="Journaldatenbank",
    )
    queries = (
        {"page": 1, "page_size": 2},
        {"page": 2, "page_size": 2},
        {"page": 3, "page_size": 2},
        {"isin": "XX0000000011", "kind": "Kauf"},
        {"from_date": "2026-01-03", "to_date": "2026-01-03"},
        {"name": "Synthetic Beta"},
    )
    with TestClient(sheet_app, base_url=BASE_URL) as s_client, TestClient(
        db_app, base_url=BASE_URL
    ) as d_client:
        for idx, query in enumerate(queries, start=1):
            s_err, s_data = _call_tool(s_client, "list_transactions", query, req_id=idx)
            d_err, d_data = _call_tool(d_client, "list_transactions", query, req_id=idx)
            assert s_err is False and d_err is False
            assert d_data == s_data


def test_mcp_journal_db_unavailable_hides_path_and_keeps_other_tools(tmp_path, monkeypatch):
    """Unavailable journal_db affects only list_transactions, names Journaldatenbank and leaks no path."""
    for key in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(key, raising=False)
    private_dir = tmp_path / "private_missing"
    private_dir.mkdir(mode=0o700)
    missing_db = private_dir / "missing_secret.sqlite"
    monkeypatch.setattr(
        mcp_main,
        "build_readonly_session",
        lambda *_: pytest.fail("Google session must not be built for journal_db"),
    )
    reader = mcp_main._build_journal_reader({
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_DB_FILE": str(missing_db),
    })
    assert reader is not None
    app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW,
        journal_reader=reader,
        journal_source_label="Journaldatenbank",
    )
    with TestClient(app, base_url=BASE_URL) as client:
        assert _call_tool(client, "get_status", req_id=1)[1]["last_run"]["status"] == "ok"
        assert _call_tool(client, "get_depot", req_id=2)[1]["available"] is True
        err, txns = _call_tool(client, "list_transactions", req_id=3)
    assert err is False
    assert txns["available"] is False
    assert txns["code"] == "journal_unavailable"
    assert "Journaldatenbank" in txns["reason"]
    assert str(missing_db) not in txns["reason"]
    assert missing_db.name not in txns["reason"]
    assert str(private_dir) not in txns["reason"]

    unconfigured = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), clock=lambda: DEMO_NOW,
        journal_source_label="Journaldatenbank",
    )
    with TestClient(unconfigured, base_url=BASE_URL) as client:
        res = _call_tool(client, "list_transactions")[1]
    assert res["available"] is False
    assert res["reason"] == "Buchungsjournal (Journaldatenbank) ist nicht konfiguriert."


@pytest.mark.parametrize(
    ("source", "label", "sheet_changes"),
    [("journal_db", "Journaldatenbank", False), ("google_sheets", "Sheet", True)],
)
def test_main_wires_selected_source_and_keeps_sheet_writers_off_for_journal_db(
    tmp_path, monkeypatch, source, label, sheet_changes
):
    """With journal_db the service start opens no Google session, not even for the change tools."""
    keys = {name: tmp_path / f"{name}.json" for name in ("reader", "writer")}
    for path in keys.values():
        path.write_text("{}", encoding="utf-8")
    environ = {
        "MCP_ENABLED": "1",
        "MCP_TOKEN": TEST_TOKEN,
        "MCP_PUBLIC_HOST": PUBLIC_HOST,
        "PORTFOLIO_SNAPSHOT_DIR": str(tmp_path / "snapshots"),
        "PORTFOLIO_SOURCE": source,
        "JOURNAL_DB_FILE": str(tmp_path / "journal.sqlite"),
        "JOURNAL_WRITES_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "JOURNAL_WRITER_SHEET_ID": "synthetic-source",
        "PORTFOLIO_WATCHLIST_RANGE": "Watchlist!A1:K300",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(keys["reader"]),
        "JOURNAL_WRITER_CREDENTIALS_FILE": str(keys["writer"]),
        "JOURNAL_CHANGE_LOG_DIR": str(tmp_path / "log"),
        "REPORTS_OIDC_ISSUER": "https://issuer.example.invalid",
        "REPORTS_OIDC_OWNER_SUBJECT": "synthetic-owner",
    }
    writer_session = Mock()
    create_app = Mock()
    monkeypatch.setattr(mcp_main.os, "environ", environ)
    monkeypatch.setattr(mcp_main, "build_writer_session", writer_session)
    monkeypatch.setattr(
        mcp_main, "build_readonly_session", lambda *_: pytest.fail("Google session opened"),
    )
    monkeypatch.setattr(mcp_main, "create_mcp_app", create_app)
    monkeypatch.setattr(mcp_main.uvicorn, "run", Mock())

    mcp_main.main([])

    options = create_app.call_args.kwargs
    assert options["journal_source_label"] == label
    assert options["journal_reader"] is not None
    assert writer_session.called is sheet_changes
    booking = options["booking_service"]
    assert booking.enabled
    assert isinstance(booking, DatabaseBookingService) is (not sheet_changes)
    watchlist = options["watchlist_change_service"]
    assert watchlist.enabled
    assert isinstance(watchlist, DatabaseWatchlistChangeService) is (not sheet_changes)
