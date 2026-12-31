"""Offline ASGI and service tests for correction, change log and undo MCP tools (#515).

Covers AC1 through AC5, single batchUpdate execution, empty-row removal with
retired ``txn_id``, read-only preview invariants, change-detection refusals,
input validation and disabled-switch responses. Synthetic fixtures only.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from test_mcp_booking_tools import (
    BASE_URL,
    FIXED_NOW,
    ISIN_A,
    MCP_HEADERS,
    OWNER_REF,
    SHEET_ID,
    _call_tool,
    _settings,
    _tx_header_row,
    _tx_row,
)

from portfolio_dashboard.journal_writer import (
    DEPOT_TAB_POLICY,
    JOURNAL_CHANGE_LOG_FILENAME,
    TRANSACTIONS_TAB_POLICY,
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriterConfig,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    TabPolicy,
    date_to_serial,
)
from portfolio_dashboard.mcp_server.booking_tools import (
    BOOKING_DISABLED_MESSAGE,
    COMMIT_CORRECTION_TOOL_NAME,
    COMMIT_UNDO_TOOL_NAME,
    JOURNAL_CHANGED_MESSAGE,
    BookingService,
)
from portfolio_dashboard.mcp_server.server import create_mcp_app
from portfolio_dashboard.models import InstrumentType, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.sheet_parser import SHEET_HEADERS
from portfolio_dashboard.sheet_tables import InstrumentRecord, Tables
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    _FakeHttpResponse,
    cell_formula,
    cell_value,
)

PURCHASES_HEADERS = ("datum", "isin", "stueck", "betrag_eur", "notiz")
SALES_HEADERS = (
    "datum",
    "isin",
    "stueck",
    "betrag_eur",
    "fifo_cost_eur",
    "fifo_cost_source",
    "realized_before_tax_eur",
    "realized_after_tax_eur",
    "notiz",
)
PURCHASES_POLICY = TabPolicy(
    role=JournalTabRole.PURCHASES,
    expected_headers=PURCHASES_HEADERS,
    writable_columns=frozenset(PURCHASES_HEADERS),
    max_rows=200,
    column_count=len(PURCHASES_HEADERS),
    allow_row_append=True,
)
SALES_POLICY = TabPolicy(
    role=JournalTabRole.SALES,
    expected_headers=SALES_HEADERS,
    writable_columns=frozenset(SALES_HEADERS),
    max_rows=200,
    column_count=len(SALES_HEADERS),
    allow_row_append=True,
)


def _list_tools(client: TestClient) -> dict[str, dict[str, Any]]:
    """Fetch ``tools/list`` over ASGI and index tool definitions by name."""
    response = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert response.status_code == 200
    return {tool["name"]: tool for tool in response.json()["result"]["tools"]}


def _instrument_reader():
    """Return a synthetic uncached reader exposing ``ISIN_A`` with Google symbol."""

    def read(attempted_at: datetime) -> JournalReadResult:
        tables = Tables(
            instruments=(
                InstrumentRecord(
                    isin=ISIN_A,
                    name="Alpha AG",
                    instrument_type=InstrumentType.STOCK,
                    source_row=2,
                    google_symbol="XETR:ALP",
                ),
            ),
            transactions=(),
            prices=(),
        )
        return JournalReadResult(
            PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE),
            tables=tables,
        )

    return read


def _full_workbook() -> dict[str, list[list[dict[str, object]]]]:
    """Build a synthetic workbook with two buys (100 and 10) and one sale (15)."""
    return {
        "Transaktionen": [
            _tx_header_row(),
            _tx_row(
                txn_id="T00001",
                day=date(2026, 6, 1),
                isin=ISIN_A,
                kind="Kauf",
                units=100,
                price=10,
                fee=1,
                amount=1001,
                broker_ref="BR-1",
                note="First",
            ),
            _tx_row(
                txn_id="T00002",
                day=date(2026, 6, 5),
                isin=ISIN_A,
                kind="Kauf",
                units=10,
                price=20,
                fee=1,
                amount=201,
                broker_ref="BR-2",
                note="Second",
            ),
            _tx_row(
                txn_id="T00003",
                day=date(2026, 6, 10),
                isin=ISIN_A,
                kind="Verkauf",
                units=15,
                price=30,
                tax=0,
                amount=450,
                broker_ref="SR-1",
                note="Sale",
            ),
        ],
        "Käufe": [
            [cell_value(col) for col in PURCHASES_HEADERS],
            [
                cell_value(date_to_serial(date(2026, 6, 1))),
                cell_value(ISIN_A),
                cell_value(100),
                cell_value(1001),
                cell_value("First"),
            ],
            [
                cell_value(date_to_serial(date(2026, 6, 5))),
                cell_value(ISIN_A),
                cell_value(10),
                cell_value(201),
                cell_value("Second"),
            ],
        ],
        "Verkäufe": [
            [cell_value(col) for col in SALES_HEADERS],
            [
                cell_value(date_to_serial(date(2026, 6, 10))),
                cell_value(ISIN_A),
                cell_value(15),
                cell_value(450),
                cell_value(Decimal("150.15")),
                cell_value("berechnet"),
                cell_value(Decimal("299.85")),
                cell_value(Decimal("299.85")),
                cell_value("Sale"),
            ],
        ],
        "Depot": [
            [cell_value(col) for col in SHEET_HEADERS],
            [
                cell_value("Alpha AG"),
                cell_value("ALP"),
                cell_value("Aktie"),
                cell_formula("=SUMIF(Transaktionen!C:C,E2,Transaktionen!E:E)", 95),
                cell_value("XETR:ALP"),
                cell_value("EUR"),
                cell_value(30),
                cell_value(2850),
                cell_value(Decimal("1051.85")),
                cell_value(0),
                cell_value(0),
                cell_value("Tech"),
                cell_value(100),
            ],
        ],
    }


def _make_full_service(
    tmp_path: Path,
    *,
    workbook: dict[str, list[list[dict[str, object]]]] | None = None,
    with_side_tabs: bool = True,
) -> tuple[BookingService, FakeSheetsSession, SqliteJournalChangeLog, list[datetime]]:
    """Wire a ``BookingService`` with optional side tabs and fixed UTC clock."""
    now_holder = [FIXED_NOW]
    log_dir = tmp_path / "journal_log"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    change_log = SqliteJournalChangeLog(log_dir)
    wb = _full_workbook() if workbook is None else workbook
    tabs = wb if with_side_tabs else {"Transaktionen": wb["Transaktionen"]}
    session = FakeSheetsSession({SHEET_ID: tabs})
    policies = (
        {
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.PURCHASES: PURCHASES_POLICY,
            JournalTabRole.SALES: SALES_POLICY,
            JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
        }
        if with_side_tabs
        else {JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY}
    )
    config = JournalWriterConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        expected_owner_ref=OWNER_REF,
        tab_policies=policies,
    )
    writer = SheetsJournalWriter(
        config,
        session,
        change_log=change_log,
        clock=lambda: now_holder[0],
    )

    def grant_factory(change_id: str, tool: str, granted_at: datetime) -> JournalWriteGrant:
        return JournalWriteGrant(
            owner_ref=OWNER_REF,
            spreadsheet_id=SHEET_ID,
            change_id=change_id,
            tool=tool,
            granted_at=granted_at,
        )

    service = BookingService(
        writer=writer,
        journal_reader=_instrument_reader(),
        grant_factory=grant_factory,
        change_log=change_log,
        clock=lambda: now_holder[0],
    )
    return service, session, change_log, now_holder


def test_tools_list_and_disabled_responses(tmp_path: Path) -> None:
    """All three new tools are read-only and report disabled when writes are off."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        tools = _list_tools(client)
        for name in ("preview_correction", "list_changes", "preview_undo"):
            assert name in tools
            assert tools[name]["annotations"]["readOnlyHint"] is True

        _, p_corr = _call_tool(
            client,
            "preview_correction",
            {"txn_id": "T00001", "changes": {"units": "10"}},
            req_id=10,
        )
        assert p_corr["enabled"] is False
        assert p_corr["reason"] == BOOKING_DISABLED_MESSAGE

        _, p_list = _call_tool(client, "list_changes", {}, req_id=11)
        assert p_list["enabled"] is False
        assert p_list["changes"] == []

        _, p_undo = _call_tool(client, "preview_undo", {"change_id": "0" * 32}, req_id=12)
        assert p_undo["enabled"] is False
        assert p_undo["reason"] == BOOKING_DISABLED_MESSAGE


def test_ac1_ac3_ac5_correction_undo_and_log_newest_first_over_asgi(tmp_path: Path) -> None:
    """AC1/AC3/AC5: End-to-end 100->10 correction, single POST, exact undo and newest-first log."""
    service, session, change_log, _ = _make_full_service(tmp_path)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        booking_service=service,
    )
    db_file = change_log.db_path.parent / JOURNAL_CHANGE_LOG_FILENAME

    with TestClient(app, base_url=BASE_URL) as client:
        # Read-only invariant before any commit: zero POSTs, no SQLite DB created.
        is_err, empty_log = _call_tool(client, "list_changes", {}, req_id=1)
        assert not is_err
        assert empty_log["changes"] == []
        assert not db_file.exists()

        is_err, preview = _call_tool(
            client,
            "preview_correction",
            {"txn_id": "T00001", "changes": {"units": "10"}},
            req_id=2,
        )
        assert not is_err
        assert preview["can_commit"] is True
        assert preview["stored"] is False
        assert preview["before_row"]["stueck"] == "100"
        assert preview["after_row"]["stueck"] == "10"
        assert preview["tx_units_before"] == "100"
        assert preview["tx_units_after"] == "10"
        assert preview["units_before"] == "95"
        assert preview["units_after"] == "5"
        assert preview["cost_before_eur"] == "1051.85"
        assert preview["cost_after_eur"] == "100.50"
        assert preview["affected_sales"][0]["txn_id"] == "T00003"
        assert preview["affected_sales"][0]["fifo_cost_before_eur"] == "150.15"
        assert preview["affected_sales"][0]["fifo_cost_after_eur"] == "201.50"
        assert preview["affected_sales"][0]["realized_before_tax_after_eur"] == "248.50"
        assert not db_file.exists()
        assert not any(req["method"] == "POST" for req in session.requests)

        is_err, committed = _call_tool(
            client,
            "commit_booking",
            {"token": preview["token"]},
            req_id=3,
        )
        assert not is_err
        assert committed["written"] is True
        assert committed["readback_verified"] is True
        assert committed["tool"] == COMMIT_CORRECTION_TOOL_NAME
        corr_id = committed["change_id"]
        assert sum(1 for req in session.requests if req["method"] == "POST") == 1

        # Replay of same token returns cached result with no second POST.
        is_err, replay = _call_tool(
            client,
            "commit_booking",
            {"token": preview["token"]},
            req_id=4,
        )
        assert not is_err
        assert replay == committed
        assert sum(1 for req in session.requests if req["method"] == "POST") == 1

        # AC3: preview_undo restores exact logged cells across all four tabs.
        is_err, undo_preview = _call_tool(
            client,
            "preview_undo",
            {"change_id": corr_id},
            req_id=5,
        )
        assert not is_err
        assert undo_preview["can_commit"] is True
        assert undo_preview["undo_of"] == corr_id
        assert {item["tab"] for item in undo_preview["cells_to_restore"]} == {
            "Transaktionen",
            "Käufe",
            "Verkäufe",
            "Depot",
        }
        assert undo_preview["affected_sales"][0]["fifo_cost_after_eur"] == "150.15"

        is_err, undone = _call_tool(
            client,
            "commit_booking",
            {"token": undo_preview["token"]},
            req_id=6,
        )
        assert not is_err
        assert undone["written"] is True
        assert undone["readback_verified"] is True
        assert undone["tool"] == COMMIT_UNDO_TOOL_NAME
        undo_id = undone["change_id"]
        assert sum(1 for req in session.requests if req["method"] == "POST") == 2

        # Verify restored workbook values and untouched Depot formula.
        wb = session.workbooks[SHEET_ID]
        assert wb["Transaktionen"][1][4]["effectiveValue"]["numberValue"] == 100
        assert wb["Transaktionen"][1][8]["effectiveValue"]["numberValue"] == 1001
        assert wb["Käufe"][1][2]["effectiveValue"]["numberValue"] == 100
        assert wb["Verkäufe"][1][4]["effectiveValue"]["numberValue"] == Decimal("150.15")
        assert wb["Depot"][1][8]["effectiveValue"]["numberValue"] == Decimal("1051.85")
        assert wb["Depot"][1][3]["userEnteredValue"]["formulaValue"].startswith("=SUMIF")

        # AC5: list_changes returns undo first, correction second, even with fixed clock.
        is_err, log_res = _call_tool(client, "list_changes", {}, req_id=7)
        assert not is_err
        assert log_res["total_returned"] == 2
        assert [item["change_id"] for item in log_res["changes"]] == [undo_id, corr_id]
        assert [item["tool"] for item in log_res["changes"]] == [
            COMMIT_UNDO_TOOL_NAME,
            COMMIT_CORRECTION_TOOL_NAME,
        ]
        assert any(
            cell["tab"] == "Transaktionen"
            and cell["row"] == 2
            and cell["column"] == "stueck"
            and cell["value"] == "100"
            for cell in log_res["changes"][0]["cells_after"]
        )
        assert any(
            cell["tab"] == "Transaktionen"
            and cell["row"] == 2
            and cell["column"] == "stueck"
            and cell["value"] == "10"
            for cell in log_res["changes"][1]["cells_after"]
        )

        # Running preview_undo on the already-undone correction is refused (cells changed back).
        is_err, second_undo = _call_tool(
            client,
            "preview_undo",
            {"change_id": corr_id},
            req_id=8,
        )
        assert not is_err
        assert second_undo["can_commit"] is False
        assert second_undo["errors"][0]["code"] == "cell_changed_since"


def test_ac2_and_ac4_refusals_via_service(tmp_path: Path) -> None:
    """AC2 and AC4 refuse with no token and zero POSTs, naming the sale or rows."""
    wb = _full_workbook()
    wb["Transaktionen"][3][4] = cell_value(50)  # Sell 50 units on T00003
    wb["Verkäufe"][1][2] = cell_value(50)
    wb["Käufe"].append(
        [
            cell_value(date_to_serial(date(2026, 6, 1))),
            cell_value(ISIN_A),
            cell_value(100),
            cell_value(1001),
            cell_value("Duplicate"),
        ]
    )
    service, session, _, _ = _make_full_service(tmp_path, workbook=wb)
    preview = service.preview_correction(txn_id="T00001", changes={"units": "10"})
    assert preview["can_commit"] is False
    assert preview["token"] is None
    assert not any(req["method"] == "POST" for req in session.requests)
    assert any(err["code"] == "later_oversell" and "T00003" in err["message"] for err in preview["errors"])

    # Shrink T00003 back to 15 in the fake workbook so only AC4 ambiguity remains.
    live_wb = session.workbooks[SHEET_ID]
    live_wb["Transaktionen"][3][4] = cell_value(15)
    live_wb["Verkäufe"][1][2] = cell_value(15)
    amb_preview = service.preview_correction(txn_id="T00001", changes={"units": "10"})
    assert amb_preview["can_commit"] is False
    assert any(
        err["code"] == "ambiguous_side_tab_row"
        and "Käufe" in err["message"]
        and "2, 4" in err["message"]
        for err in amb_preview["errors"]
    )


def test_ac3_undo_refused_on_changed_cell_or_non_written_state(tmp_path: Path) -> None:
    """AC3: Changed logged cell, planned/unknown records and missing IDs refuse undo."""
    service, session, change_log, _ = _make_full_service(tmp_path, with_side_tabs=False)
    preview = service.preview_correction(txn_id="T00001", changes={"note": "Edited"})
    committed = service.commit_booking(preview["token"])
    corr_id = committed["change_id"]

    # Tamper with the logged note cell directly in the Sheet.
    session.workbooks[SHEET_ID]["Transaktionen"][1][11] = cell_value("Manual tamper")
    refused = service.preview_undo(corr_id)
    assert refused["can_commit"] is False
    assert refused["token"] is None
    assert refused["errors"][0]["code"] == "cell_changed_since"
    assert "L2" in refused["errors"][0]["message"]

    # Planned and unknown records cannot be undone.
    planned_id = "a" * 32
    unknown_id = "b" * 32
    rec = change_log.get(corr_id)
    assert rec is not None
    change_log.record_planned(
        change_id=planned_id,
        tool=COMMIT_CORRECTION_TOOL_NAME,
        spreadsheet_id_hash=rec.spreadsheet_id_hash,
        cells_before=rec.cells_before,
        cells_after=rec.cells_after,
        recorded_at=FIXED_NOW,
    )
    change_log.record_planned(
        change_id=unknown_id,
        tool=COMMIT_CORRECTION_TOOL_NAME,
        spreadsheet_id_hash=rec.spreadsheet_id_hash,
        cells_before=rec.cells_before,
        cells_after=rec.cells_after,
        recorded_at=FIXED_NOW,
    )
    change_log.set_state(unknown_id, JournalChangeState.UNKNOWN, updated_at=FIXED_NOW, hint="unklar")

    assert service.preview_undo(planned_id)["errors"][0]["code"] == "change_not_written"
    assert service.preview_undo(unknown_id)["errors"][0]["code"] == "change_state_unknown"
    assert service.preview_undo("c" * 32)["errors"][0]["code"] == "change_not_found"


def test_remove_leaves_empty_row_and_retires_txn_id(tmp_path: Path) -> None:
    """Removing a booking leaves an empty row and its txn_id is never reused."""
    wb = {
        "Transaktionen": [
            _tx_header_row(),
            _tx_row(
                txn_id="T00001",
                day=date(2026, 6, 1),
                isin=ISIN_A,
                kind="Kauf",
                units=10,
                price=20,
                fee=1,
                amount=201,
                note="Manual original",
            ),
        ]
    }
    service, session, _, _ = _make_full_service(tmp_path, workbook=wb, with_side_tabs=False)
    preview = service.preview_correction(txn_id="T00001", remove=True)
    assert preview["can_commit"] is True
    committed = service.commit_booking(preview["token"])
    assert committed["written"] is True
    assert committed["readback_verified"] is True

    # Target row in Sheet is completely cleared to empty strings.
    row2 = session.workbooks[SHEET_ID]["Transaktionen"][1]
    assert all(cell.get("effectiveValue", {}).get("stringValue", "") == "" for cell in row2)

    # Next new booking must allocate T00002, never reusing removed T00001.
    assert "T00001" in service.list_changes()["changes"][0]["txn_ids"]
    next_booking = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-12",
        kind="Kauf",
        units="5",
        price_eur="25",
    )
    assert next_booking["can_commit"] is True
    assert next_booking["txn_id"] == "T00002"

    # Undoing the removal restores T00001 into row 2 cleanly.
    undo_preview = service.preview_undo(committed["change_id"])
    assert undo_preview["can_commit"] is True
    undone = service.commit_booking(undo_preview["token"])
    assert undone["readback_verified"] is True
    assert session.workbooks[SHEET_ID]["Transaktionen"][1][0]["effectiveValue"]["stringValue"] == "T00001"


def test_stale_correction_commit_unknown_cache_and_input_validation(tmp_path: Path) -> None:
    """Stale commits are refused, unknown outcomes are cached and bad inputs raise ToolError."""
    service, session, _, _ = _make_full_service(tmp_path, with_side_tabs=False)

    with pytest.raises(ToolError):
        service.preview_undo("not-a-hex-id")
    with pytest.raises(ToolError):
        service.list_changes(limit=0)
    with pytest.raises(ToolError):
        service.preview_correction(txn_id="T00001", changes=["bad"])  # type: ignore[arg-type]

    preview = service.preview_correction(txn_id="T00001", changes={"note": "One"})
    session.workbooks[SHEET_ID]["Transaktionen"][1][11] = cell_value("Concurrent edit")
    with pytest.raises(ToolError, match=JOURNAL_CHANGED_MESSAGE):
        service.commit_booking(preview["token"])

    # Lost POST response yields cached UNKNOWN result so retries do not re-POST.
    fresh_preview = service.preview_correction(txn_id="T00001", changes={"note": "Two"})
    session.post_hook = lambda _count: _FakeHttpResponse(503, {})
    first: dict[str, Any] = service.commit_booking(fresh_preview["token"])
    second: dict[str, Any] = service.commit_booking(fresh_preview["token"])
    assert first["status"] == "unknown"
    assert first["written"] is False
    assert second == first
    assert sum(1 for req in session.requests if req["method"] == "POST") == 1


def test_commit_matches_preview_fingerprint_when_side_tabs_are_unchanged(tmp_path: Path) -> None:
    """Commit succeeds when configured side tabs were inspected but had no cell changes."""
    wb = _full_workbook()
    wb["Depot"][1][8] = cell_formula("=SUMIF(A:A,A2,I:I)", Decimal("1051.85"))
    service, session, change_log, _ = _make_full_service(tmp_path, workbook=wb, with_side_tabs=True)

    # Note-only edit touches Transaktionen + Käufe; Verkäufe and Depot have no RowChange.
    preview = service.preview_correction(txn_id="T00001", changes={"note": "Only note"})
    assert preview["can_commit"] is True
    assert {item["tab"] for item in preview["row_changes"]} == {"Transaktionen", "Käufe"}
    committed = service.commit_booking(preview["token"])
    assert committed["written"] is True
    assert committed["readback_verified"] is True

    # Also cover preview_undo when a log record contains an unchanged cell on another tab.
    corr_rec = change_log.get(committed["change_id"])
    assert corr_rec is not None
    unchanged_depot_cell = corr_rec.cells_before[0].__class__(
        tab=JournalTabRole.DEPOT,
        row=2,
        column="Investiert (EUR)",
        col_index=8,
        range_a1="Depot!I2",
        value=corr_rec.cells_before[0].value,
    )
    mixed_id = "d" * 32
    change_log.record_planned(
        change_id=mixed_id,
        tool=COMMIT_CORRECTION_TOOL_NAME,
        spreadsheet_id_hash=corr_rec.spreadsheet_id_hash,
        cells_before=(*corr_rec.cells_before, unchanged_depot_cell),
        cells_after=(*corr_rec.cells_after, unchanged_depot_cell),
        recorded_at=FIXED_NOW,
    )
    change_log.set_state(mixed_id, JournalChangeState.WRITTEN, updated_at=FIXED_NOW)
    undo_preview = service.preview_undo(mixed_id)
    assert undo_preview["can_commit"] is True
    undone = service.commit_booking(undo_preview["token"])
    assert undone["written"] is True
    assert undone["readback_verified"] is True

    # Editing a column header order after logging must refuse preview_undo instead of mis-indexing.
    tx_rows = session.workbooks[SHEET_ID]["Transaktionen"]
    for row in tx_rows:
        row[10], row[11] = row[11], row[10]
    reordered = service.preview_undo(undone["change_id"])
    assert reordered["can_commit"] is False
    assert reordered["errors"][0]["code"] == "changed_headers"
