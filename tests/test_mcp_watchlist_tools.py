"""Offline tests for MCP Watchlist preview/confirm tools (#514).

Covers AC4 (already present by ISIN, ambiguous share class/ADR/similar name),
AC5 (remove clears only literal input cells, formulas stay, refused if ISIN or
symbol changed at commit), AC6 (every change recorded in SQLite change log),
tool schemas, disabled switch, lost response caching, parallel commit replay
and ``__main__._build_watchlist_change_service`` boundaries. Synthetic only.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.journal_writer import (
    CellKind,
    JournalChangeState,
    JournalTabRole,
    SqliteJournalChangeLog,
)
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.server import create_mcp_app, load_settings
from portfolio_dashboard.mcp_server.watchlist_tools import (
    WATCHLIST_CHANGED_MESSAGE,
    WATCHLIST_DISABLED_MESSAGE,
    WATCHLIST_MISCONFIGURED_MESSAGE,
    WatchlistChangeService,
)
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_tables import INSTRUMENT_COLUMNS
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    InMemoryTupleAssociationStore,
    SheetsWatchlistMembershipWriter,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    cell_empty,
    cell_formula,
    cell_value,
)

TEST_TOKEN = "W" * 40
PUBLIC_HOST = "mcp.example.test"
BASE_URL = f"https://{PUBLIC_HOST}"
MCP_HEADERS = {
    "x-api-key": TEST_TOKEN,
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
SHEET_ID = "synthetic-watchlist-workbook-001"
WL_RANGE = "'Watchlist'!A1:K50"
OWNER_ISSUER = "https://issuer.example.invalid"
OWNER_SUBJECT = "owner-wl-synthetic"
OWNER_REF = compute_owner_ref(OWNER_ISSUER, OWNER_SUBJECT)
FIXED_NOW = datetime(2026, 6, 15, 10, 0, tzinfo=UTC)

ISIN_EXISTING_WL = "US0000000001"
ISIN_IN_INST_ONLY = "US0000000002"
ISIN_NEW = "US0000000099"
ISIN_ETF = "IE0000000003"

WL_HEADERS = [
    "Position",
    "Letzter Kurs (EUR)",
    "Veränd. (%)",
    "Nettoveränd. (EUR)",
    "Ticker",
    "Typ",
    "Yahoo-Symbol",
    "Handelsplatz",
    "Währung",
    "Kategorie",
    "ISIN",
]


def _settings():
    return load_settings(
        {"MCP_ENABLED": "1", "MCP_TOKEN": TEST_TOKEN, "MCP_PUBLIC_HOST": PUBLIC_HOST}
    )


def _inst_row(
    isin: str,
    name: str,
    typ: str,
    *,
    form: str = "",
    share_class: str = "",
    symbol: str = "",
    venue: str = "",
    currency: str = "",
    verified: str = "2026-05-01",
) -> list[dict[str, object]]:
    vals = [
        isin, name, typ, form, share_class, "", "Tech", "", symbol, venue, currency, verified
    ]
    return [cell_value(v) if v else cell_empty() for v in vals]


def _formula_wl_row(row: int, name: str, isin: str, symbol: str, venue: str, currency: str):
    """Build a formula-backed Watchlist row where mapping and price cells are formulas."""
    return [
        cell_value(name),
        cell_formula(f'=GOOGLEFINANCE(E{row},"price")', 100),
        cell_formula(f'=GOOGLEFINANCE(E{row},"changepct")', 1),
        cell_formula(f'=GOOGLEFINANCE(E{row},"change")', 1),
        cell_empty(),
        cell_empty(),
        cell_formula(f'=INDEX(Instrumente!$I$2:$I$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0))', symbol),
        cell_formula(f'=INDEX(Instrumente!$J$2:$J$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0))', venue),
        cell_formula(f'=INDEX(Instrumente!$K$2:$K$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0))', currency),
        cell_empty(),
        cell_value(isin),
    ]


def _blank_formula_wl_row(row: int):
    """Build an unused Watchlist row carrying pre-filled blank formulas."""
    return [
        cell_empty(),
        cell_formula(f'=IF(G{row}="","",GOOGLEFINANCE(E{row},"price"))', ""),
        cell_formula(f'=IF(G{row}="","",GOOGLEFINANCE(E{row},"changepct"))', ""),
        cell_formula(f'=IF(G{row}="","",GOOGLEFINANCE(E{row},"change"))', ""),
        cell_empty(),
        cell_empty(),
        cell_formula(f'=IF(K{row}="","",INDEX(Instrumente!$I$2:$I$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0)))', ""),
        cell_formula(f'=IF(K{row}="","",INDEX(Instrumente!$J$2:$J$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0)))', ""),
        cell_formula(f'=IF(K{row}="","",INDEX(Instrumente!$K$2:$K$2000,MATCH(K{row},Instrumente!$A$2:$A$2000,0)))', ""),
        cell_empty(),
        cell_empty(),
    ]


def _make_service(
    tmp_path: Path,
    *,
    wl_rows: list[list[dict[str, object]]] | None = None,
    inst_rows: list[list[dict[str, object]]] | None = None,
    allow_new_instruments: bool = False,
    ttl: timedelta = timedelta(minutes=10),
    clock=None,
) -> tuple[WatchlistChangeService, FakeSheetsSession, SqliteJournalChangeLog]:
    """Create a wired ``WatchlistChangeService`` using fake Sheets and temp SQLite."""
    now_holder = [FIXED_NOW]
    effective_clock = (lambda: now_holder[0]) if clock is None else clock
    log_dir = tmp_path / "wl_log"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    change_log = SqliteJournalChangeLog(log_dir)

    default_inst = [
        [cell_value(col) for col in INSTRUMENT_COLUMNS],
        _inst_row(ISIN_EXISTING_WL, "Alpha Corp", "Aktie", form="share", symbol="ALPH", venue="NMS", currency="USD"),
        _inst_row(ISIN_IN_INST_ONLY, "Beta Corp", "Aktie", form="share", symbol="BETA", venue="NMS", currency="USD"),
        _inst_row(ISIN_ETF, "Gamma ETF", "ETF", share_class="Acc", symbol="GAMM.DE", venue="GER", currency="EUR"),
    ]
    default_wl = [
        [cell_value(h) for h in WL_HEADERS],
        _formula_wl_row(2, "Alpha Corp", ISIN_EXISTING_WL, "ALPH", "NMS", "USD"),
        _blank_formula_wl_row(3),
        _blank_formula_wl_row(4),
    ]
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": default_wl if wl_rows is None else wl_rows,
            "Instrumente": default_inst if inst_rows is None else inst_rows,
        }
    })
    wl_config = WatchlistWriterConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        watchlist_range=WL_RANGE,
        expected_owner_ref=OWNER_REF,
        allow_new_instruments=allow_new_instruments,
    )
    writer = SheetsWatchlistMembershipWriter(
        wl_config,
        session,
        association_store=InMemoryTupleAssociationStore(),
        clock=effective_clock,
    )

    def grant_factory(change_id: str, granted_at: datetime, allow_new: bool) -> WatchlistWriteGrant:
        return WatchlistWriteGrant(
            owner_ref=OWNER_REF,
            spreadsheet_id=SHEET_ID,
            intent_id=change_id,
            report_id=change_id,
            granted_at=granted_at,
            allow_new_instrument=allow_new,
        )

    service = WatchlistChangeService(
        writer=writer,
        change_log=change_log,
        grant_factory=grant_factory,
        spreadsheet_id=SHEET_ID,
        clock=effective_clock,
        ttl=ttl,
    )
    return service, session, change_log


def _call_tool(client: TestClient, name: str, args: dict[str, object]):
    res = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
    )
    assert res.status_code == 200
    result = res.json()["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


def test_watchlist_tool_schema_and_disabled_over_asgi(tmp_path: Path) -> None:
    """``commit_watchlist_change`` takes only ``token``; disabled mode reports cleanly."""
    app_off = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: FIXED_NOW)
    with TestClient(app_off, base_url=BASE_URL) as client:
        tools_res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        tools = {t["name"]: t for t in tools_res.json()["result"]["tools"]}
        assert tools["preview_watchlist_change"]["annotations"]["readOnlyHint"] is True
        assert "commit_watchlist_change" not in tools
        err, payload = _call_tool(
            client, "preview_watchlist_change", {"action": "add", "isin": ISIN_EXISTING_WL}
        )
        assert not err and payload["enabled"] is False
        assert payload["reason"] == WATCHLIST_DISABLED_MESSAGE
        assert payload["token"] is None
        err2, payload2 = _call_tool(client, "commit_watchlist_change", {"token": "x" * 43})
        assert err2 and "commit_watchlist_change" in payload2

    service, _, _ = _make_service(tmp_path)
    app_on = create_mcp_app(SnapshotSource.from_demo(), _settings(), watchlist_change_service=service)
    with TestClient(app_on, base_url=BASE_URL) as client:
        tools_res = client.post(
            "/mcp", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        tools = {t["name"]: t for t in tools_res.json()["result"]["tools"]}
        assert set(tools["commit_watchlist_change"]["inputSchema"]["properties"]) == {"token"}
        assert tools["commit_watchlist_change"]["inputSchema"]["required"] == ["token"]


def test_ac4_already_present_and_ambiguous_adr_or_share_class(tmp_path: Path) -> None:
    """AC4: existing ISIN -> nothing to do; ADR/share class conflict -> question, no token."""
    service, session, log = _make_service(tmp_path, allow_new_instruments=True)

    present = service.preview_watchlist_change(
        action="add",
        isin=ISIN_EXISTING_WL,
        symbol="ALPH",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
        equity_form="share",
    )
    assert present["status"] == "already_present"
    assert present["can_commit"] is False
    assert present["token"] is None

    # ADR vs share conflict -> question, no token.
    adr_conflict = service.preview_watchlist_change(
        action="add",
        isin=ISIN_IN_INST_ONLY,
        symbol="BETA",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
        equity_form="adr",
    )
    assert adr_conflict["status"] == "needs_review"
    assert adr_conflict["reason"] == "equity_form_conflict"
    assert adr_conflict["token"] is None
    assert "ADR" in str(adr_conflict["question"])

    # New stock without equity_form -> question, no token.
    no_form = service.preview_watchlist_change(
        action="add",
        isin=ISIN_NEW,
        name="New Co",
        symbol="NEWC",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
    )
    assert no_form["status"] == "needs_review"
    assert no_form["reason"] == "missing_equity_form"
    assert no_form["token"] is None
    assert "equity_form" in str(no_form["question"])

    # Conflicting ETF share class -> question, no token.
    bad_class = service.preview_watchlist_change(
        action="add",
        isin=ISIN_ETF,
        symbol="GAMM.DE",
        venue="GER",
        currency="EUR",
        instrument_type="ETF",
        share_class="Dist",
    )
    assert bad_class["status"] == "needs_review"
    assert bad_class["reason"] == "share_class_conflict"
    assert bad_class["token"] is None
    assert not [r for r in session.requests if r["method"] == "POST"]
    assert not log.db_path.exists()


def test_ac4_ac6_add_existing_and_new_instrument_logged_without_geprueft(tmp_path: Path) -> None:
    """Adding reuses #536 writer, leaves geprueft blank and records every change in log."""
    service, session, log = _make_service(tmp_path, allow_new_instruments=True)

    # 1. Existing instrument reused unchanged.
    p1 = service.preview_watchlist_change(
        action="add",
        isin=ISIN_IN_INST_ONLY,
        symbol="BETA",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
        equity_form="share",
    )
    assert p1["can_commit"] is True and p1["target_instrument_row"] is None
    assert p1["target_watchlist_row"] == 3
    c1 = service.commit_watchlist_change(str(p1["token"]))
    assert c1["written"] is True and c1["readback_verified"] is True
    rec1 = log.get(str(c1["change_id"]))
    assert rec1 is not None and rec1.state is JournalChangeState.WRITTEN
    assert {c.tab for c in rec1.cells_after} == {JournalTabRole.WATCHLIST}

    # 2. New instrument proposed with geprueft empty (one RAW batchUpdate).
    p2 = service.preview_watchlist_change(
        action="add",
        isin=ISIN_NEW,
        name="New Corp",
        symbol="NEWC",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
        equity_form="share",
        category="Industrie",
    )
    assert p2["can_commit"] is True
    assert p2["target_instrument_row"] == 5
    assert p2["target_watchlist_row"] == 4
    assert p2["geprueft_remains_empty"] is True
    c2 = service.commit_watchlist_change(str(p2["token"]))
    assert c2["written"] is True and c2["readback_verified"] is True
    rec2 = log.get(str(c2["change_id"]))
    assert rec2 is not None and rec2.state is JournalChangeState.WRITTEN
    assert {c.tab for c in rec2.cells_after} == {
        JournalTabRole.WATCHLIST,
        JournalTabRole.INSTRUMENTS,
    }
    inst_row = session.workbooks[SHEET_ID]["Instrumente"][4]
    assert len(inst_row) <= 11 or inst_row[11] == {}  # geprueft stays completely empty
    wl_row = session.workbooks[SHEET_ID]["Watchlist"][3]
    assert wl_row[6]["userEnteredValue"]["formulaValue"].startswith("=IF(")


def test_ac5_ac6_remove_clears_input_cells_only_and_preserves_formulas(tmp_path: Path) -> None:
    """AC5/AC6: remove clears literal inputs only, keeps formulas and logs before/after."""
    service, session, log = _make_service(tmp_path)
    original_formulas = {
        col: session.workbooks[SHEET_ID]["Watchlist"][1][col]["userEnteredValue"]["formulaValue"]
        for col in (1, 2, 3, 6, 7, 8)
    }

    preview = service.preview_watchlist_change(
        action="remove", isin=ISIN_EXISTING_WL, symbol="ALPH"
    )
    assert preview["can_commit"] is True
    assert preview["target_watchlist_row"] == 2
    assert set(preview["cleared_cells"]) == {"Position", "ISIN"}
    assert "Yahoo-Symbol" in preview["preserved_formula_columns"]
    assert not [r for r in session.requests if r["method"] == "POST"]
    assert not log.db_path.exists()

    committed = service.commit_watchlist_change(str(preview["token"]))
    assert committed["written"] is True and committed["readback_verified"] is True
    assert committed["cleared_columns"] == ["Position", "ISIN"]
    row_after = session.workbooks[SHEET_ID]["Watchlist"][1]
    assert row_after[0]["userEnteredValue"]["stringValue"] == ""
    assert row_after[10]["userEnteredValue"]["stringValue"] == ""
    for col, formula in original_formulas.items():
        assert row_after[col]["userEnteredValue"]["formulaValue"] == formula

    rec = log.get(str(committed["change_id"]))
    assert rec is not None and rec.state is JournalChangeState.WRITTEN
    assert {c.column: c.value.text for c in rec.cells_before} == {
        "Position": "Alpha Corp",
        "ISIN": ISIN_EXISTING_WL,
    }
    assert all(c.value.kind is CellKind.EMPTY for c in rec.cells_after)

    # Repeating the same token replays cached result without another POST.
    posts_before = len([r for r in session.requests if r["method"] == "POST"])
    replay = service.commit_watchlist_change(str(preview["token"]))
    assert replay == committed
    assert len([r for r in session.requests if r["method"] == "POST"]) == posts_before


@pytest.mark.parametrize("mutation", ["isin_changed", "symbol_changed", "formula_changed"])
def test_ac5_remove_refuses_when_isin_symbol_or_formula_changed(
    tmp_path: Path, mutation: str
) -> None:
    """AC5: commit refuses (0 POSTs) when ISIN, symbol or formula changed after preview."""
    service, session, _ = _make_service(tmp_path)
    preview = service.preview_watchlist_change(
        action="remove", isin=ISIN_EXISTING_WL, symbol="ALPH"
    )
    assert preview["can_commit"] is True

    wl_row = session.workbooks[SHEET_ID]["Watchlist"][1]
    if mutation == "isin_changed":
        wl_row[10] = cell_value("US0000000088")
    elif mutation == "symbol_changed":
        wl_row[6] = cell_formula(
            "=INDEX(Instrumente!$I$2:$I$2000,MATCH(K2,Instrumente!$A$2:$A$2000,0))", "OTHER"
        )
    else:
        wl_row[1] = cell_formula('=GOOGLEFINANCE(E2,"close")', 100)

    with pytest.raises(ToolError, match="Bitte neue Vorschau"):
        service.commit_watchlist_change(str(preview["token"]))
    assert not [r for r in session.requests if r["method"] == "POST"]
    assert WATCHLIST_CHANGED_MESSAGE


def test_remove_validation_and_parallel_commit_and_lost_response(tmp_path: Path) -> None:
    """Missing ISIN, wrong symbol, lost response caching and parallel commits stay safe."""
    service, session, log = _make_service(tmp_path)
    assert service.preview_watchlist_change(action="remove")["token"] is None
    assert (
        service.preview_watchlist_change(action="remove", isin=ISIN_EXISTING_WL, symbol="WRONG")[
            "token"
        ]
        is None
    )
    assert (
        service.preview_watchlist_change(action="remove", isin="US0000000077")["status"]
        == "not_found"
    )

    preview = service.preview_watchlist_change(
        action="remove", isin=ISIN_EXISTING_WL, symbol="ALPH"
    )
    session.drop_post_response = True
    results: list[dict[str, object]] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        results.append(service.commit_watchlist_change(str(preview["token"])))

    t1, t2 = threading.Thread(target=worker), threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert len([r for r in session.requests if r["method"] == "POST"]) == 1
    assert results[0] == results[1]
    assert results[0]["status"] == "unknown"
    rec = log.get(str(results[0]["change_id"]))
    assert rec is not None and rec.state is JournalChangeState.UNKNOWN


def test_main_build_watchlist_change_service_boundaries(tmp_path: Path, monkeypatch) -> None:
    """Switch off returns None; missing range/creds fails closed without crashing."""
    assert mcp_main._build_watchlist_change_service({}) is None
    misconfigured = mcp_main._build_watchlist_change_service({"JOURNAL_WRITES_ENABLED": "1"})
    assert misconfigured is not None and not misconfigured.enabled
    assert (
        misconfigured.preview_watchlist_change(action="add", isin=ISIN_EXISTING_WL)["reason"]
        == WATCHLIST_MISCONFIGURED_MESSAGE
    )

    reader_key = tmp_path / "reader.json"
    writer_key = tmp_path / "writer.json"
    reader_key.write_text("{}", encoding="utf-8")
    writer_key.write_text("{}", encoding="utf-8")
    log_dir = tmp_path / "log"
    monkeypatch.setattr(mcp_main, "build_writer_session", lambda *a, **k: FakeSheetsSession({}))
    built = mcp_main._build_watchlist_change_service({
        "JOURNAL_WRITES_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_SHEET_ID": SHEET_ID,
        "PORTFOLIO_WATCHLIST_RANGE": WL_RANGE,
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_key),
        "JOURNAL_WRITER_CREDENTIALS_FILE": str(writer_key),
        "JOURNAL_CHANGE_LOG_DIR": str(log_dir),
        "REPORTS_OIDC_ISSUER": OWNER_ISSUER,
        "REPORTS_OIDC_OWNER_SUBJECT": OWNER_SUBJECT,
    })
    assert built is not None and built.enabled


def test_remove_retry_after_transient_refusal_reuses_planned_log_row(
    tmp_path: Path, monkeypatch
) -> None:
    """Retrying the same token after a retryable REFUSED POST does not fail with conflict."""
    from portfolio_dashboard.watchlist_writer import MembershipWriteStatus

    service, session, log = _make_service(tmp_path)
    preview = service.preview_watchlist_change(
        action="remove", isin=ISIN_EXISTING_WL, symbol="ALPH"
    )
    assert preview["can_commit"] is True

    real_post = service._writer.post_values_batch_update  # type: ignore[union-attr]
    calls = [0]

    def flaky_post(entries):
        calls[0] += 1
        if calls[0] == 1:
            return False, MembershipWriteStatus.REFUSED, "sheet_permission_denied"
        return real_post(entries)

    monkeypatch.setattr(service._writer, "post_values_batch_update", flaky_post)
    with pytest.raises(ToolError):
        service.commit_watchlist_change(str(preview["token"]))
    assert calls[0] == 1

    committed = service.commit_watchlist_change(str(preview["token"]))
    assert committed["written"] is True and committed["readback_verified"] is True
    assert calls[0] == 2
    rec = log.get(str(committed["change_id"]))
    assert rec is not None and rec.state is JournalChangeState.WRITTEN
    assert session.workbooks[SHEET_ID]["Watchlist"][1][10]["userEnteredValue"]["stringValue"] == ""


def test_add_already_present_at_commit_keeps_planned_state(tmp_path: Path, monkeypatch) -> None:
    """If a concurrent write made an add ALREADY_PRESENT, log does not falsely claim WRITTEN."""
    from portfolio_dashboard.watchlist_writer import (
        MembershipWriteResult,
        MembershipWriteStatus,
    )

    service, _, log = _make_service(tmp_path)
    preview = service.preview_watchlist_change(
        action="add",
        isin=ISIN_IN_INST_ONLY,
        symbol="BETA",
        venue="NMS",
        currency="USD",
        instrument_type="Aktie",
        equity_form="share",
    )
    assert preview["can_commit"] is True

    monkeypatch.setattr(
        service._writer,
        "ensure_membership",
        lambda req, grant=None: MembershipWriteResult(
            status=MembershipWriteStatus.ALREADY_PRESENT,
            reason="already_present",
            message="Bereits vorhanden.",
        ),
    )
    result = service.commit_watchlist_change(str(preview["token"]))
    assert result["written"] is False and result["status"] == "already_present"
    rec = log.get(str(result["change_id"]))
    assert rec is not None and rec.state is JournalChangeState.PLANNED
