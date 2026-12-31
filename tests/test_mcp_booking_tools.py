"""Offline tests for MCP booking preview and token-confirmed commit (#512).

Covers AC1-AC6, ASGI Streamable HTTP tool contracts and descriptions, disabled
switch handling, read-only preview invariants, exact write and Sheet read-back,
journal-change refusal ("Bitte neue Vorschau"), idempotent replay, expired and
unknown tokens, warning acknowledgment via ``accept_warnings=true``, errors
never receiving a token, parallel commit race safety, reserved ``txn_id``s,
input validation, secret non-leakage and ``__main__._build_booking_service``
boundaries. Synthetic fixtures only; IP sockets stay blocked.
"""

from __future__ import annotations

import copy
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.journal_writer import (
    TRANSACTIONS_TAB_POLICY,
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriterConfig,
    JournalWriteStatus,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    date_to_serial,
)
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.booking_tools import (
    BOOKING_DISABLED_MESSAGE,
    BOOKING_MISCONFIGURED_MESSAGE,
    COMMIT_TOOL_NAME,
    JOURNAL_CHANGED_MESSAGE,
    MAX_BATCH_ROWS,
    BookingService,
)
from portfolio_dashboard.mcp_server.server import create_mcp_app, load_settings
from portfolio_dashboard.models import InstrumentType, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
    Tables,
)
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    _FakeHttpResponse,
    cell_formula,
    cell_value,
)

TEST_TOKEN = "B" * 40
PUBLIC_HOST = "mcp.example.test"
BASE_URL = f"https://{PUBLIC_HOST}"
MCP_HEADERS = {
    "x-api-key": TEST_TOKEN,
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
SHEET_ID = "synthetic-booking-workbook-001"
OWNER_ISSUER = "https://issuer.example.invalid"
OWNER_SUBJECT = "owner-sub-synthetic"
OWNER_REF = compute_owner_ref(OWNER_ISSUER, OWNER_SUBJECT)
ISIN_A = "XX0000000001"
ISIN_B = "XX0000000002"
FIXED_NOW = datetime(2026, 6, 15, 10, 0, tzinfo=UTC)


def _settings():
    """Return valid synthetic MCP runtime settings."""
    return load_settings(
        {
            "MCP_ENABLED": "1",
            "MCP_TOKEN": TEST_TOKEN,
            "MCP_PUBLIC_HOST": PUBLIC_HOST,
        }
    )


def _tx_header_row() -> list[dict[str, object]]:
    """Return the header row for the synthetic ``Transaktionen`` tab."""
    return [cell_value(col) for col in TRANSACTION_COLUMNS]


def _tx_row(
    *,
    txn_id: str,
    day: date,
    isin: str,
    kind: str,
    units: int | float | str,
    price: int | float | str | None = None,
    fee: int | float | str | None = None,
    tax: int | float | str | None = None,
    amount: int | float | str | None = None,
    ref: str | None = None,
    broker_ref: str | None = None,
    note: str | None = None,
) -> list[dict[str, object]]:
    """Build one synthetic ``Transaktionen`` ``CellData`` row."""
    raw = [
        txn_id,
        date_to_serial(day),
        isin,
        kind,
        units,
        price,
        fee,
        tax,
        amount,
        ref,
        broker_ref,
        note,
    ]
    return [{} if item is None else cell_value(item) for item in raw]


def _default_tx_grid() -> list[list[dict[str, object]]]:
    """Return a synthetic journal with one existing 10-unit purchase of ``ISIN_A``."""
    return [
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
            broker_ref="REF-001",
            note="Erstkauf",
        ),
    ]


def _fake_journal_reader(
    isins: tuple[str, ...] = (ISIN_A,),
    *,
    status: SnapshotStatus = SnapshotStatus.COMPLETE,
):
    """Build an offline ``journal_reader`` returning known synthetic instruments."""

    def read(attempted_at: datetime) -> JournalReadResult:
        if status is SnapshotStatus.FAILED:
            return JournalReadResult(PortfolioSnapshot(attempted_at, SnapshotStatus.FAILED))
        instruments = tuple(
            InstrumentRecord(
                isin=isin,
                name=f"Synthetic {idx}",
                instrument_type=InstrumentType.STOCK,
                source_row=idx + 2,
            )
            for idx, isin in enumerate(isins)
        )
        tables = Tables(instruments=instruments, transactions=(), prices=())
        return JournalReadResult(PortfolioSnapshot(attempted_at, status), tables=tables)

    return read


def _make_service(
    tmp_path: Path,
    *,
    tx_grid: list[list[dict[str, object]]] | None = None,
    isins: tuple[str, ...] = (ISIN_A,),
    clock=None,
    enabled: bool = True,
    ttl: timedelta = timedelta(minutes=10),
    max_previews: int = 64,
    journal_reader=None,
) -> tuple[BookingService, FakeSheetsSession, SqliteJournalChangeLog, list[datetime]]:
    """Create a wired ``BookingService`` backed by ``FakeSheetsSession`` and temp SQLite."""
    now_holder = [FIXED_NOW]
    effective_clock = (lambda: now_holder[0]) if clock is None else clock
    log_dir = tmp_path / "journal_log"
    log_dir.mkdir(mode=0o700, exist_ok=True)
    change_log = SqliteJournalChangeLog(log_dir)
    grid = _default_tx_grid() if tx_grid is None else tx_grid
    session = FakeSheetsSession({SHEET_ID: {"Transaktionen": grid}})
    config = JournalWriterConfig(
        enabled=enabled,
        spreadsheet_id=SHEET_ID if enabled else None,
        expected_owner_ref=OWNER_REF,
        tab_policies={JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY},
    )
    writer = SheetsJournalWriter(
        config,
        session if enabled else None,
        change_log=change_log,
        clock=effective_clock,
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
        journal_reader=_fake_journal_reader(isins) if journal_reader is None else journal_reader,
        grant_factory=grant_factory,
        change_log=change_log,
        clock=effective_clock,
        ttl=ttl,
        max_previews=max_previews,
    )
    return service, session, change_log, now_holder


def _post_count(session: FakeSheetsSession) -> int:
    """Count mutating POST requests observed by ``FakeSheetsSession``."""
    return sum(1 for req in session.requests if req["method"] == "POST")


def _call_tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
) -> tuple[bool, Any]:
    """Invoke an MCP tool over Streamable HTTP and return ``(is_error, payload)``."""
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
    return False, result["structuredContent"]


def test_tool_schema_annotations_and_confirmation_texts(tmp_path: Path) -> None:
    """``commit_booking`` accepts only ``token``; descriptions require full preview and yes."""
    service, _, _, _ = _make_service(tmp_path)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        booking_service=service,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    assert res.status_code == 200
    tools = {tool["name"]: tool for tool in res.json()["result"]["tools"]}
    preview_tool = tools["preview_booking"]
    commit_tool = tools["commit_booking"]

    assert preview_tool["annotations"]["readOnlyHint"] is True
    assert preview_tool["annotations"]["destructiveHint"] is False
    assert commit_tool["annotations"]["readOnlyHint"] is False
    assert commit_tool["annotations"]["idempotentHint"] is True

    assert "vollständig" in preview_tool["description"]
    assert "ausdrücklichen Ja" in preview_tool["description"]
    assert "JOURNAL_WRITES_ENABLED" in preview_tool["description"]
    assert "vollständig" in commit_tool["description"]
    assert "ausdrücklichen Ja" in commit_tool["description"]
    assert "Bitte neue Vorschau" in commit_tool["description"]

    commit_props = set(commit_tool["inputSchema"]["properties"])
    assert commit_props == {"token"}
    assert commit_tool["inputSchema"]["required"] == ["token"]
    assert "accept_warnings" in preview_tool["inputSchema"]["properties"]


def test_ac1_switch_off_reports_disabled_for_both_tools(tmp_path: Path) -> None:
    """With the switch off (default or disabled writer), both tools report it clearly."""
    app_default = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
    )
    with TestClient(app_default, base_url=BASE_URL) as client:
        p_err, p_payload = _call_tool(
            client,
            "preview_booking",
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "5",
                "price_eur": "25",
            },
        )
        c_err, c_payload = _call_tool(client, "commit_booking", {"token": "a" * 43}, req_id=2)

    assert p_err is False
    assert p_payload["enabled"] is False
    assert p_payload["stored"] is False
    assert p_payload["token"] is None
    assert p_payload["reason"] == BOOKING_DISABLED_MESSAGE
    assert c_err is False
    assert c_payload["enabled"] is False
    assert c_payload["written"] is False
    assert c_payload["reason"] == BOOKING_DISABLED_MESSAGE

    service_off, session_off, log_off, _ = _make_service(tmp_path, enabled=False)
    assert service_off.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="5",
        price_eur="25",
    )["enabled"] is False
    assert service_off.commit_booking("a" * 43)["enabled"] is False
    assert not session_off.requests
    assert not log_off.db_path.exists()


def test_ac1_preview_writes_nothing_to_sheet_or_change_log(tmp_path: Path) -> None:
    """``preview_booking`` issues zero POSTs and does not create the SQLite log file."""
    service, session, change_log, _ = _make_service(tmp_path)
    before_grid = copy.deepcopy(session.workbooks[SHEET_ID]["Transaktionen"])

    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="5",
        price_eur="22",
        fee_eur="1",
        broker_ref="REF-002",
        note="Nachkauf",
    )

    assert preview["available"] is True
    assert preview["stored"] is False
    assert preview["can_commit"] is True
    assert preview["token"] is not None
    assert preview["txn_id"] == "T00002"
    assert preview["target_row"] == 3
    assert preview["units_before"] == "10"
    assert preview["units_delta"] == "5"
    assert preview["units_after"] == "15"
    assert preview["cost_before_eur"] == "201.00"
    assert preview["cost_delta_eur"] == "111.00"
    assert preview["cost_after_eur"] == "312.00"
    assert preview["realized"] is None
    assert preview["new_row"]["betrag_eur"] == "111"
    assert preview["new_row"]["steuern_eur"] is None
    assert preview["new_row"]["datum"] == "2026-06-10"
    assert _post_count(session) == 0
    assert session.workbooks[SHEET_ID]["Transaktionen"] == before_grid
    assert not change_log.db_path.exists()


def test_ac2_commit_writes_exact_values_and_reads_back_txn_and_units(tmp_path: Path) -> None:
    """Commit writes the previewed purchase via one POST and returns read-back units."""
    service, session, change_log, _ = _make_service(tmp_path)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        booking_service=service,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        p_err, preview = _call_tool(
            client,
            "preview_booking",
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "5.5",
                "price_eur": "20",
                "fee_eur": "1",
                "broker_ref": "REF-002",
                "note": "=literal-note",
            },
        )
        assert p_err is False
        assert preview["can_commit"] is True
        c_err, committed = _call_tool(
            client,
            "commit_booking",
            {"token": preview["token"]},
            req_id=2,
        )

    assert c_err is False
    assert committed["written"] is True
    assert committed["status"] == "written"
    assert committed["readback_verified"] is True
    assert committed["txn_id"] == "T00002"
    assert committed["units_before"] == "10"
    assert committed["units_after"] == "15.5"
    assert _post_count(session) == 1

    written_row = session.workbooks[SHEET_ID]["Transaktionen"][2]
    assert written_row[0]["userEnteredValue"] == {"stringValue": "T00002"}
    assert written_row[1]["userEnteredValue"] == {"numberValue": date_to_serial(date(2026, 6, 10))}
    assert written_row[2]["userEnteredValue"] == {"stringValue": ISIN_A}
    assert written_row[3]["userEnteredValue"] == {"stringValue": "Kauf"}
    assert written_row[4]["userEnteredValue"] == {"numberValue": 5.5}
    assert written_row[5]["userEnteredValue"] == {"numberValue": 20}
    assert written_row[6]["userEnteredValue"] == {"numberValue": 1}
    assert written_row[7] == {}
    assert written_row[8]["userEnteredValue"] == {"numberValue": 111}
    assert written_row[10]["userEnteredValue"] == {"stringValue": "REF-002"}
    assert written_row[11]["userEnteredValue"] == {"stringValue": "=literal-note"}

    records = change_log.list_changes()
    assert len(records) == 1
    assert records[0].state.value == "geschrieben"


def test_ac2_sale_preview_returns_realized_result_and_commit_reduces_units(tmp_path: Path) -> None:
    """Sale preview exposes FIFO cost and realised result; commit reads back lower units."""
    service, session, _, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Verkauf",
        units="4",
        price_eur="30",
        fee_eur="1",
        tax_eur="5",
    )

    assert preview["can_commit"] is True
    assert preview["units_before"] == "10"
    assert preview["units_after"] == "6"
    assert preview["realized"] == {
        "fifo_cost_eur": "80.40",
        "fifo_cost_source": "berechnet",
        "fifo_cost_is_calculated": True,
        "realized_before_tax_eur": "38.60",
        "tax_eur": "5.00",
        "realized_after_tax_eur": "33.60",
    }

    committed = service.commit_booking(preview["token"])
    assert committed["written"] is True
    assert committed["readback_verified"] is True
    assert committed["txn_id"] == "T00002"
    assert committed["units_before"] == "10"
    assert committed["units_after"] == "6"
    assert _post_count(session) == 1


@pytest.mark.parametrize("mutation", ["note", "new_row", "formula", "target_row_junk"])
def test_ac3_any_journal_change_refuses_commit(tmp_path: Path, mutation: str) -> None:
    """Any change in ``Transaktionen`` between preview and commit refuses with zero writes."""
    service, session, change_log, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="5",
        price_eur="20",
        fee_eur="1",
    )
    assert preview["can_commit"] is True

    grid = session.workbooks[SHEET_ID]["Transaktionen"]
    if mutation == "note":
        grid[1][11] = cell_value("Geänderte Notiz")
    elif mutation == "new_row":
        grid.append(
            _tx_row(
                txn_id="T00002",
                day=date(2026, 6, 9),
                isin=ISIN_A,
                kind="Kauf",
                units=1,
                price=20,
                fee=1,
                amount=21,
            )
        )
    elif mutation == "formula":
        grid[1][4] = cell_formula("=5+5", 10)
    else:
        grid.append([cell_value("x")])

    with pytest.raises(ToolError, match="Bitte neue Vorschau") as exc_info:
        service.commit_booking(preview["token"])
    assert str(exc_info.value) == JOURNAL_CHANGED_MESSAGE
    assert _post_count(session) == 0
    assert not change_log.db_path.exists()


def test_ac4_second_commit_replays_first_result_and_expired_or_unknown_refused(
    tmp_path: Path,
) -> None:
    """Re-committing a live token replays the first result; unknown/expired tokens fail."""
    service, session, _, now_holder = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    token = preview["token"]

    first = service.commit_booking(token)
    second = service.commit_booking(token)
    assert first == second
    assert _post_count(session) == 1

    # Unknown and malformed tokens are refused without writes.
    with pytest.raises(ToolError, match="unbekannt"):
        service.commit_booking("Z" * 43)
    with pytest.raises(ToolError, match="ungültig"):
        service.commit_booking("bad token!")
    assert _post_count(session) == 1

    # Expired token is refused after TTL (10 minutes).
    preview_exp = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-11",
        kind="Kauf",
        units="1",
        price_eur="20",
        fee_eur="1",
    )
    now_holder[0] = FIXED_NOW + timedelta(minutes=10)
    with pytest.raises(ToolError, match="abgelaufen"):
        service.commit_booking(preview_exp["token"])
    assert _post_count(session) == 1


def test_ac4_lost_response_cached_so_repeat_never_posts_twice(tmp_path: Path) -> None:
    """An ``UNKNOWN`` write outcome is cached on the token so a retry sends zero extra POSTs."""
    service, session, _, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    session.drop_post_response = True
    first = service.commit_booking(preview["token"])
    second = service.commit_booking(preview["token"])

    assert first["written"] is False
    assert first["status"] == "unknown"
    assert first == second
    assert _post_count(session) == 1


def test_ac5_warnings_require_accept_warnings_and_errors_never_get_token(tmp_path: Path) -> None:
    """Duplicate warning blocks token until ``accept_warnings=true``; errors never get tokens."""
    service, session, _, _ = _make_service(tmp_path)

    # Same day, ISIN, kind and units as T00001 -> warning "possible_duplicate".
    warn_preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-01",
        kind="Kauf",
        units="10",
        price_eur="20",
        fee_eur="1",
    )
    assert warn_preview["errors"] == []
    assert any(item["code"] == "possible_duplicate" for item in warn_preview["warnings"])
    assert warn_preview["requires_warning_confirmation"] is True
    assert warn_preview["can_commit"] is False
    assert warn_preview["token"] is None

    acked = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-01",
        kind="Kauf",
        units="10",
        price_eur="20",
        fee_eur="1",
        accept_warnings=True,
    )
    assert acked["can_commit"] is True
    assert acked["warnings_accepted"] is True
    assert acked["token"] is not None

    # Errors never get a token, even when accept_warnings=True.
    error_preview = service.preview_booking(
        isin=ISIN_B,
        booking_date="2026-06-10",
        kind="Kauf",
        units="1",
        price_eur="20",
        accept_warnings=True,
    )
    assert any(item["code"] == "unknown_isin" for item in error_preview["errors"])
    assert error_preview["can_commit"] is False
    assert error_preview["token"] is None

    oversell_preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Verkauf",
        units="99",
        price_eur="20",
        accept_warnings=True,
    )
    assert any(item["code"] == "insufficient_holding" for item in oversell_preview["errors"])
    assert oversell_preview["token"] is None
    assert _post_count(session) == 0


def test_ac6_parallel_commits_of_one_token_write_once(tmp_path: Path) -> None:
    """Two concurrent commits with one token produce exactly one Sheet write."""
    service, session, change_log, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="3",
        price_eur="20",
        fee_eur="1",
    )
    token = preview["token"]

    orig_post = session.post
    post_entered = threading.Event()

    def slow_post(*args, **kwargs):
        post_entered.set()
        threading.Event().wait(0.05)
        return orig_post(*args, **kwargs)

    session.post = slow_post  # type: ignore[method-assign]
    barrier = threading.Barrier(2)
    results: list[dict[str, object]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=2)
            results.append(service.commit_booking(token))
        except BaseException as exc:  # pragma: no cover - assertion reports any error
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not errors
    assert post_entered.is_set()
    assert len(results) == 2
    assert results[0] == results[1]
    assert results[0]["written"] is True
    assert results[0]["txn_id"] == "T00002"
    assert results[0]["units_after"] == "13"
    assert _post_count(session) == 1
    assert len(change_log.list_changes()) == 1


def test_reserved_txn_id_and_invalid_inputs_and_safe_repr(tmp_path: Path) -> None:
    """Pending/unknown log IDs are not reused, invalid inputs fail closed, repr leaks nothing."""
    service, session, _, _ = _make_service(tmp_path)
    first = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    assert "token" not in repr(service)
    assert first["token"] not in repr(service)

    session.drop_post_response = True
    outcome = service.commit_booking(first["token"])
    assert outcome["status"] == "unknown"
    session.drop_post_response = False

    # Even though the fake Sheet did not apply the dropped write, T00002 & row 3 stay reserved.
    session.workbooks[SHEET_ID]["Transaktionen"] = _default_tx_grid()
    second = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    assert second["txn_id"] == "T00003"
    assert second["target_row"] == 4

    with pytest.raises(ToolError, match="Buchungsdatum"):
        service.preview_booking(
            isin=ISIN_A,
            booking_date="10.06.2026",
            kind="Kauf",
            units="1",
            price_eur="20",
        )
    with pytest.raises(ToolError, match="accept_warnings"):
        service.preview_booking(
            isin=ISIN_A,
            booking_date="2026-06-10",
            kind="Kauf",
            units="1",
            price_eur="20",
            accept_warnings="yes",  # type: ignore[arg-type]
        )
    with pytest.raises(ToolError, match="units"):
        service.preview_booking(
            isin=ISIN_A,
            booking_date="2026-06-10",
            kind="Kauf",
            units=True,  # type: ignore[arg-type]
            price_eur="20",
        )


def test_malformed_existing_row_blocks_booking_for_affected_isin(tmp_path: Path) -> None:
    """An unparseable journal row for the ISIN blocks booking instead of ignoring it."""
    grid = _default_tx_grid()
    grid.append([cell_value("T00002"), cell_value("kaputt"), cell_value(ISIN_A), cell_value("Kauf")])
    service, _, _, _ = _make_service(tmp_path, tx_grid=grid)

    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="1",
        price_eur="20",
    )
    assert preview["can_commit"] is False
    assert preview["token"] is None
    assert preview["txn_id"] is None
    assert preview["target_row"] is None
    assert preview["new_row"] is None
    assert preview["row_changes"] == []
    assert preview["units_before"] is None
    assert preview["units_after"] is None
    assert preview["cost_before_eur"] is None
    assert preview["cost_after_eur"] is None
    assert any(err["code"] == "existing_journal_invalid" for err in preview["errors"])


def test_readback_marks_unverified_when_same_isin_has_malformed_row(
    tmp_path: Path,
) -> None:
    """A malformed row for the same ISIN appearing before read-back clears verification."""
    service, session, _, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    get_calls = 0

    def inject_malformed_row(count: int):
        nonlocal get_calls
        get_calls += 1
        # Commit pre-check (1), writer pre-read (2), writer readback (3),
        # BookingService post-write readback (4).
        if get_calls == 4:
            session.workbooks[SHEET_ID]["Transaktionen"].append(
                [cell_value("T00099"), cell_value("kaputt"), cell_value(ISIN_A), cell_value("Kauf")]
            )
        return None

    session.get_hook = inject_malformed_row
    committed = service.commit_booking(preview["token"])

    assert committed["written"] is True
    assert committed["readback_verified"] is False
    assert _post_count(session) == 1


def test_readback_failure_after_write_marks_unverified_and_prevents_repost(
    tmp_path: Path,
) -> None:
    """If the extra ledger read-back fails after ``WRITTEN``, replay still sends zero POSTs."""
    service, session, _, _ = _make_service(tmp_path)
    preview = service.preview_booking(
        isin=ISIN_A,
        booking_date="2026-06-10",
        kind="Kauf",
        units="2",
        price_eur="20",
        fee_eur="1",
    )
    get_calls = 0

    def fail_final_get(count: int):
        nonlocal get_calls
        get_calls += 1
        # Commit pre-check GET (1), writer pre-read (2), writer readback (3),
        # BookingService post-write readback (4).
        if get_calls == 4:
            return _FakeHttpResponse(503, {})
        return None

    session.get_hook = fail_final_get
    first = service.commit_booking(preview["token"])
    second = service.commit_booking(preview["token"])

    assert first["written"] is True
    assert first["readback_verified"] is False
    assert first["units_after"] is None
    assert first == second
    assert _post_count(session) == 1


def test_main_build_booking_service_boundaries(tmp_path: Path, monkeypatch) -> None:
    """``_build_booking_service`` fails closed for missing switch, owner binding or log dir."""
    reader = _fake_journal_reader()
    assert mcp_main._build_booking_service({}, reader) is None
    assert mcp_main._build_booking_service({"JOURNAL_WRITES_ENABLED": "0"}, reader) is None

    reader_creds = tmp_path / "reader.json"
    writer_creds = tmp_path / "writer.json"
    reader_creds.write_text("{}", encoding="utf-8")
    writer_creds.write_text("{}", encoding="utf-8")
    log_dir = tmp_path / "change_log"

    base_env = {
        "JOURNAL_WRITES_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_CREDENTIALS_FILE": str(writer_creds),
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_creds),
        "JOURNAL_CHANGE_LOG_DIR": str(log_dir),
        "REPORTS_OIDC_ISSUER": OWNER_ISSUER,
        "REPORTS_OIDC_OWNER_SUBJECT": OWNER_SUBJECT,
    }

    # Missing owner binding -> disabled with misconfigured message.
    no_owner = dict(base_env)
    no_owner.pop("REPORTS_OIDC_ISSUER")
    no_owner.pop("REPORTS_OIDC_OWNER_SUBJECT")
    svc_no_owner = mcp_main._build_booking_service(no_owner, reader)
    assert svc_no_owner is not None and svc_no_owner.enabled is False
    assert svc_no_owner.commit_booking("a" * 43)["reason"] == BOOKING_MISCONFIGURED_MESSAGE

    # Relative log dir -> disabled.
    rel_log = dict(base_env, JOURNAL_CHANGE_LOG_DIR="relative/dir")
    svc_rel = mcp_main._build_booking_service(rel_log, reader)
    assert svc_rel is not None and svc_rel.enabled is False

    # Same credentials file as reader -> disabled.
    same_creds = dict(base_env, JOURNAL_WRITER_CREDENTIALS_FILE=str(reader_creds))
    svc_same = mcp_main._build_booking_service(same_creds, reader)
    assert svc_same is not None and svc_same.enabled is False

    # Missing journal reader -> disabled.
    svc_no_reader = mcp_main._build_booking_service(base_env, None)
    assert svc_no_reader is not None and svc_no_reader.enabled is False

    # Valid env with stubbed writer session -> active!
    fake_session = FakeSheetsSession({SHEET_ID: {"Transaktionen": _default_tx_grid()}})
    monkeypatch.setattr(mcp_main, "build_writer_session", lambda *args, **kwargs: fake_session)
    svc_ok = mcp_main._build_booking_service(base_env, reader)
    assert svc_ok is not None and svc_ok.enabled is True
    assert not log_dir.exists()
    # Sanity check referencing repo column constants keeps schema aligned.
    assert len(INSTRUMENT_COLUMNS) == 12 and len(PRICE_COLUMNS) == 3


def test_batch_tool_schema_and_disabled_over_asgi(tmp_path: Path) -> None:
    """``preview_bookings`` is exposed read-only over ASGI and reports disabled when off."""
    disabled_app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        booking_service=None,
    )
    with TestClient(disabled_app, base_url=BASE_URL) as client:
        list_res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert list_res.status_code == 200
        tools = {tool["name"]: tool for tool in list_res.json()["result"]["tools"]}
        assert "preview_bookings" in tools
        batch_tool = tools["preview_bookings"]
        assert batch_tool["annotations"]["readOnlyHint"] is True
        assert set(batch_tool["inputSchema"]["properties"]) == {"rows", "accept_warnings"}
        assert "50" in batch_tool["description"]

        is_err, payload = _call_tool(
            client,
            "preview_bookings",
            {
                "rows": [
                    {
                        "isin": ISIN_A,
                        "date": "2026-06-10",
                        "kind": "Kauf",
                        "units": "1",
                        "price_eur": "10",
                    }
                ]
            },
            req_id=2,
        )
        assert is_err is False
        assert payload["enabled"] is False
        assert payload["token"] is None
        assert payload["reason"] == BOOKING_DISABLED_MESSAGE


def test_batch_ac1_purchase_then_sale_uses_new_lot(tmp_path: Path) -> None:
    """AC1: Purchase and later sale in one batch (even reversed input order) use the new lot."""
    service, session, change_log, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    # Intentionally pass the sale before the earlier purchase to verify (day, input_index) order.
    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-12",
                "kind": "Verkauf",
                "units": "4",
                "price_eur": "30",
                "tax_eur": "2",
                "broker_ref": "BATCH-SELL-1",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "10",
                "price_eur": "20",
                "fee_eur": "1",
                "broker_ref": "BATCH-BUY-1",
            },
        ]
    )
    assert preview["can_commit"] is True
    assert preview["errors"] == []
    assert preview["warnings"] == []
    assert preview["token"] is not None
    assert preview["planned_count"] == 2
    assert preview["skipped_count"] == 0
    assert preview["txn_ids"] == ["T00001", "T00002"]
    assert not change_log.db_path.exists()
    assert _post_count(session) == 0

    buy_row, sell_row = preview["planned_rows"]
    assert buy_row["row_index"] == 1
    assert buy_row["units_before"] == "0"
    assert buy_row["units_after"] == "10"
    assert sell_row["row_index"] == 0
    assert sell_row["units_before"] == "10"
    assert sell_row["units_after"] == "6"
    # 4 of 10 shares at total cost 201 EUR => FIFO cost 80.40 EUR, proceeds 120 EUR.
    assert sell_row["realized"]["fifo_cost_eur"] == "80.40"
    assert sell_row["realized"]["fifo_cost_source"] == "berechnet"
    assert sell_row["realized"]["realized_before_tax_eur"] == "39.60"
    assert sell_row["realized"]["realized_after_tax_eur"] == "37.60"

    committed = service.commit_booking(preview["token"])
    assert committed["written"] is True
    assert committed["readback_verified"] is True
    assert committed["txn_ids"] == ["T00001", "T00002"]
    assert committed["target_rows"] == [2, 3]
    assert [item["units_before"] for item in committed["bookings"]] == ["0", "10"]
    assert [item["units_after"] for item in committed["bookings"]] == ["10", "6"]
    assert _post_count(session) == 1


def test_batch_ac1_same_day_purchase_and_sale_respects_input_order(tmp_path: Path) -> None:
    """Same-day purchase followed by sale plans in input order so the sale sees the new lot."""
    service, session, _, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "5",
                "price_eur": "10",
                "fee_eur": "0",
                "broker_ref": "SD-BUY",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Verkauf",
                "units": "5",
                "price_eur": "12",
                "tax_eur": "0",
                "broker_ref": "SD-SELL",
            },
        ]
    )
    assert preview["can_commit"] is True
    assert preview["txn_ids"] == ["T00001", "T00002"]
    committed = service.commit_booking(preview["token"])
    assert committed["readback_verified"] is True
    assert [item["units_after"] for item in committed["bookings"]] == ["5", "0"]
    assert _post_count(session) == 1


def test_batch_ac2_invalid_rows_no_token_and_every_error_named(tmp_path: Path) -> None:
    """AC2: Any invalid row blocks token issuance and names row and reason for every bad row."""
    service, session, change_log, _ = _make_service(tmp_path)
    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "2",
                "price_eur": "10",
                "fee_eur": "1",
            },
            {
                "isin": ISIN_A,
                "date": "2026-13-45",
                "kind": "Kauf",
                "units": "1",
                "extra_col": "nope",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-11",
                "kind": "Kauf",
                "units": "1",
                "price_eur": "10",
                "fee_eur": "1",
                "amount_eur": "99",
            },
            {
                "isin": ISIN_B,
                "date": "2026-06-12",
                "kind": "Kauf",
                "units": "1",
                "price_eur": "10",
            },
        ]
    )
    assert preview["can_commit"] is False
    assert preview["token"] is None
    assert preview["planned_rows"] == []
    assert preview["row_changes"] == []
    assert not change_log.db_path.exists()
    assert _post_count(session) == 0

    err_rows = {err["row_index"]: [e for e in preview["errors"] if e["row_index"] == err["row_index"]] for err in preview["errors"]}
    assert set(err_rows) == {1, 2, 3}
    assert any("Zeile 2:" in e["message"] and e["code"] == "invalid_day" for e in err_rows[1])
    assert any("Zeile 2:" in e["message"] and e["code"] == "unknown_fields" for e in err_rows[1])
    assert any("Zeile 3:" in e["message"] and e["code"] == "amount_mismatch" for e in err_rows[2])
    assert any("Zeile 4:" in e["message"] and e["code"] == "unknown_isin" for e in err_rows[3])

    # Container validation guards: empty, non-list, non-bool accept_warnings, >50 rows.
    with pytest.raises(ToolError):
        service.preview_bookings([])
    with pytest.raises(ToolError):
        service.preview_bookings("not-a-list")  # type: ignore[arg-type]
    with pytest.raises(ToolError):
        service.preview_bookings([{"isin": ISIN_A}], accept_warnings="yes")  # type: ignore[arg-type]
    with pytest.raises(ToolError):
        service.preview_bookings(
            [
                {
                    "isin": ISIN_A,
                    "date": "2026-06-10",
                    "kind": "Kauf",
                    "units": "1",
                    "price_eur": "10",
                }
            ]
            * (MAX_BATCH_ROWS + 1)
        )

    # All rows syntactically invalid returns structured errors without reading Sheet.
    bad_only = service.preview_bookings(["bad-row"])
    assert bad_only["can_commit"] is False
    assert bad_only["token"] is None
    assert bad_only["errors"][0]["row_index"] == 0
    assert bad_only["errors"][0]["row_number"] == 1


def test_batch_ac3_repeat_skips_known_ref_and_warns_without_ref(tmp_path: Path) -> None:
    """AC3: Known ``broker_ref`` rows skip; matching rows without one warn instead of skip."""
    service, session, _, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    batch = [
        {
            "isin": ISIN_A,
            "date": "2026-06-10",
            "kind": "Kauf",
            "units": "2",
            "price_eur": "25",
            "fee_eur": "1",
            "broker_ref": "KNOWN-REF-1",
        },
        {
            "isin": ISIN_A,
            "date": "2026-06-11",
            "kind": "Sparplan",
            "units": "1",
            "price_eur": "50",
            "fee_eur": "0",
        },
    ]
    first_preview = service.preview_bookings(batch)
    assert first_preview["can_commit"] is True
    first_commit = service.commit_booking(first_preview["token"])
    assert first_commit["readback_verified"] is True
    assert _post_count(session) == 1

    # Repeating the committed batch skips the known ref and warns on the ref-less row.
    repeat = service.preview_bookings(batch)
    assert repeat["can_commit"] is False
    assert repeat["requires_warning_confirmation"] is True
    assert repeat["token"] is None
    assert repeat["skipped_count"] == 1
    assert repeat["skipped"][0]["row_index"] == 0
    assert repeat["skipped"][0]["existing_txn_id"] == "T00001"
    assert repeat["skipped"][0]["broker_ref"] == "KNOWN-REF-1"
    assert repeat["planned_count"] == 1
    assert repeat["planned_rows"][0]["row_index"] == 1
    assert repeat["txn_ids"] == ["T00003"]
    assert len(repeat["warnings"]) == 1
    assert repeat["warnings"][0]["row_index"] == 1
    assert repeat["warnings"][0]["code"] == "possible_duplicate"
    assert "T00002" in repeat["warnings"][0]["message"]

    # Repeating only the known-ref row skips everything and issues no token.
    all_skipped = service.preview_bookings([batch[0]])
    assert all_skipped["can_commit"] is False
    assert all_skipped["token"] is None
    assert all_skipped["planned_count"] == 0
    assert all_skipped["skipped_count"] == 1
    assert all_skipped["errors"] == []

    # Reusing a known broker_ref with different trade details is an error, not a skip.
    conflict = service.preview_bookings([dict(batch[0], units="9")])
    assert conflict["can_commit"] is False
    assert conflict["token"] is None
    assert conflict["skipped_count"] == 0
    assert conflict["errors"][0]["code"] == "duplicate_broker_ref"

    # Reusing a known broker_ref with a different derived amount (fee change) or invalid field
    # must report an error instead of silently skipping.
    fee_conflict = service.preview_bookings([dict(batch[0], fee_eur="5")])
    assert fee_conflict["can_commit"] is False
    assert fee_conflict["token"] is None
    assert fee_conflict["skipped_count"] == 0
    assert any(err["code"] == "duplicate_broker_ref" for err in fee_conflict["errors"])

    tax_invalid = service.preview_bookings([dict(batch[0], tax_eur="3")])
    assert tax_invalid["can_commit"] is False
    assert tax_invalid["token"] is None
    assert tax_invalid["skipped_count"] == 0
    assert any(err["code"] == "unexpected_tax" for err in tax_invalid["errors"])

    # With explicit accept_warnings=True, only the ref-less row is planned and tokenized.
    accepted = service.preview_bookings(batch, accept_warnings=True)
    assert accepted["can_commit"] is True
    assert accepted["warnings_accepted"] is True
    assert accepted["token"] is not None
    assert accepted["skipped_count"] == 1
    assert accepted["planned_count"] == 1
    assert accepted["txn_ids"] == ["T00003"]

    # A known sale broker_ref whose existing row carries tax must not skip when tax is omitted.
    sale_row = {
        "isin": ISIN_A,
        "date": "2026-06-12",
        "kind": "Verkauf",
        "units": "1",
        "price_eur": "30",
        "tax_eur": "2",
        "broker_ref": "KNOWN-SALE-1",
    }
    sale_preview = service.preview_bookings([sale_row])
    assert sale_preview["can_commit"] is True
    assert service.commit_booking(sale_preview["token"])["readback_verified"] is True

    sale_tax_conflict = service.preview_bookings(
        [{k: v for k, v in sale_row.items() if k != "tax_eur"}]
    )
    assert sale_tax_conflict["can_commit"] is False
    assert sale_tax_conflict["token"] is None
    assert sale_tax_conflict["skipped_count"] == 0
    assert any(err["code"] == "duplicate_broker_ref" for err in sale_tax_conflict["errors"])


def test_batch_ac4_two_partial_fills_different_refs_kept(tmp_path: Path) -> None:
    """AC4: Equal-valued partial fills with distinct broker references are both kept."""
    service, session, _, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "3",
                "price_eur": "40",
                "fee_eur": "1",
                "broker_ref": "FILL-001",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "3",
                "price_eur": "40",
                "fee_eur": "1",
                "broker_ref": "FILL-002",
            },
        ]
    )
    assert preview["can_commit"] is True
    assert preview["warnings"] == []
    assert preview["errors"] == []
    assert preview["skipped"] == []
    assert preview["planned_count"] == 2
    assert preview["txn_ids"] == ["T00001", "T00002"]

    committed = service.commit_booking(preview["token"])
    assert committed["written"] is True
    assert committed["readback_verified"] is True
    assert [item["units_after"] for item in committed["bookings"]] == ["3", "6"]
    assert _post_count(session) == 1


def test_batch_ac5_single_request_and_lost_response_reconciled(tmp_path: Path) -> None:
    """AC5: All rows leave in one POST; lost responses settle read-only via ``reconcile``."""
    service, session, change_log, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    writer = service._writer
    assert writer is not None

    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "4",
                "price_eur": "15",
                "fee_eur": "1",
                "broker_ref": "LOST-1",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-11",
                "kind": "Verkauf",
                "units": "1",
                "price_eur": "20",
                "tax_eur": "0",
                "broker_ref": "LOST-2",
            },
        ]
    )
    assert preview["can_commit"] is True

    # Simulate the server applying the full single batchUpdate while the HTTP response is lost.
    def apply_then_timeout(count: int):
        sheet_rows = session.workbooks[SHEET_ID]["Transaktionen"]
        for row_change in preview["row_changes"]:
            after = row_change["after"]
            target_idx = row_change["row"] - 1
            while len(sheet_rows) <= target_idx:
                sheet_rows.append([])
            row_cells = []
            for col in TRANSACTION_COLUMNS:
                val = after.get(col)
                if val is None:
                    row_cells.append({})
                elif col == "datum":
                    row_cells.append(cell_value(date_to_serial(date.fromisoformat(val))))
                elif col in {"stueck", "kurs_eur", "gebuehr_eur", "steuern_eur", "betrag_eur"}:
                    row_cells.append(cell_value(float(val)))
                else:
                    row_cells.append(cell_value(val))
            sheet_rows[target_idx] = row_cells
        raise TimeoutError("simulated lost response")

    session.post_hook = apply_then_timeout
    first = service.commit_booking(preview["token"])
    assert first["written"] is False
    assert first["status"] == JournalWriteStatus.UNKNOWN.value
    assert first["readback_verified"] is False
    assert first["txn_ids"] == ["T00001", "T00002"]
    assert _post_count(session) == 1

    # Repeated commit returns cached UNKNOWN outcome without a second POST.
    second = service.commit_booking(preview["token"])
    assert second == first
    assert _post_count(session) == 1

    change_id = first["change_id"]
    record = change_log.get(change_id)
    assert record is not None and record.state is JournalChangeState.UNKNOWN

    # Reconcile settles read-only with zero POSTs, matching #510.
    session.post_hook = None
    grant = JournalWriteGrant(
        owner_ref=OWNER_REF,
        spreadsheet_id=SHEET_ID,
        change_id=change_id,
        tool=COMMIT_TOOL_NAME,
        granted_at=FIXED_NOW,
    )
    reconciled = writer.reconcile(change_id, COMMIT_TOOL_NAME, grant=grant)
    assert reconciled.status is JournalWriteStatus.ALREADY_WRITTEN
    assert _post_count(session) == 1

    # And journal-change refusal works identically for batch previews.
    case2_dir = tmp_path / "case2"
    case2_dir.mkdir()
    service2, session2, _, _ = _make_service(case2_dir)
    p2 = service2.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "1",
                "price_eur": "10",
                "fee_eur": "1",
            }
        ]
    )
    session2.workbooks[SHEET_ID]["Transaktionen"].append([cell_value("T99999")])
    with pytest.raises(ToolError, match=JOURNAL_CHANGED_MESSAGE):
        service2.commit_booking(p2["token"])
    assert _post_count(session2) == 0


def test_batch_commit_parallel_replay_and_deepcopy(tmp_path: Path) -> None:
    """Concurrent batch commits execute once and return independent copies."""
    service, session, _, _ = _make_service(tmp_path, tx_grid=[_tx_header_row()])
    preview = service.preview_bookings(
        [
            {
                "isin": ISIN_A,
                "date": "2026-06-10",
                "kind": "Kauf",
                "units": "2",
                "price_eur": "10",
                "fee_eur": "1",
                "broker_ref": "PAR-1",
            },
            {
                "isin": ISIN_A,
                "date": "2026-06-11",
                "kind": "Kauf",
                "units": "3",
                "price_eur": "12",
                "fee_eur": "1",
                "broker_ref": "PAR-2",
            },
        ]
    )
    token = preview["token"]
    results: list[dict[str, Any]] = []
    barrier = threading.Barrier(2)

    def run_commit() -> None:
        barrier.wait()
        results.append(service.commit_booking(token))

    threads = [threading.Thread(target=run_commit), threading.Thread(target=run_commit)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 2
    assert results[0] == results[1]
    assert _post_count(session) == 1
    results[0]["bookings"][0]["units_after"] = "tampered"
    replay = service.commit_booking(token)
    assert replay["bookings"][0]["units_after"] == "2"
