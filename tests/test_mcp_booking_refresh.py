"""Tests for post-booking Depot refresh queueing and ``get_refresh_status`` (#516).

Covers AC1 through AC4 offline with synthetic data only:
- AC1: Commit returns immediately with ``refresh.label == "wartet"``; after the
  synthetic run completes, ``get_refresh_status`` returns ``"fertig"`` and
  ``get_depot`` immediately returns the updated units despite the 60s manifest TTL.
- AC2: When queuing fails (or is unconfigured), the booking stays ``written: True``
  and the response names the next nightly run.
- AC3: Repeating a commit (or ``ALREADY_WRITTEN`` / commits within 60 seconds)
  queues no second refresh; ``UNKNOWN`` queues no refresh.
- AC4: A failed or rate-limited run is reported as failed and never as a failed
  booking; unrelated request IDs never fabricate ``booking_written: True``.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from test_journal_layout import (
    DEPOT,
    PURCHASES,
    SALES,
    layout_policies,
    layout_workbook,
)
from test_mcp_booking_tools import (
    BASE_URL,
    ISIN_A,
    ISIN_B,
    OWNER_REF,
    SHEET_ID,
    _call_tool,
    _new_position_workbook,
    _post_count,
    _settings,
    _tx_header_row,
    _tx_row,
)

from portfolio_dashboard.journal_writer import (
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriterConfig,
    JournalWriteResult,
    JournalWriteStatus,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    TabPolicy,
)
from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.booking_tools import (
    COMMIT_TOOL_NAME,
    JOURNAL_CHANGED_MESSAGE,
    REFRESH_DISABLED_MESSAGE,
    BookingService,
    _parse_transactions_grid,
    read_refresh_status,
)
from portfolio_dashboard.mcp_server.server import create_mcp_app
from portfolio_dashboard.models import InstrumentType, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.request_client import (
    BOOKING_REFRESH_WINDOW,
    LocalRequestClient,
    PendingRequest,
    RequestClient,
    RequestError,
)
from portfolio_dashboard.sheet_tables import InstrumentRecord, Tables
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    _FakeHttpResponse,
    cell_value,
)

DEMO_POSITION_NAME = "Demo-Aktie A"
DEMO_ISIN = "DE000DEMO001"
DEMO_GOOGLE_SYMBOL = "XETR:DEM"
DEMO_NOW = datetime(2026, 10, 23, 13, 30, tzinfo=UTC)


class _MutableClock:
    """Deterministic UTC clock advanced explicitly by tests."""

    def __init__(self, current: datetime) -> None:
        """Store the starting time on the same clock used by the queue and the MCP app."""
        self.current = current

    def __call__(self) -> datetime:
        """Return the current synthetic time."""
        return self.current

    def advance(self, delta: timedelta) -> None:
        """Advance the clock without waiting."""
        self.current += delta


def _make_reader(isin: str = DEMO_ISIN, name: str = "Demo-Aktie A"):
    """Return a synthetic uncached reader exposing ``isin`` in ``Instrumente``."""

    def read(attempted_at: datetime) -> JournalReadResult:
        """Return the same instrument for each read."""
        tables = Tables(
            instruments=(
                InstrumentRecord(
                    isin=isin,
                    name=name,
                    instrument_type=InstrumentType.STOCK,
                    source_row=2,
                    google_symbol=DEMO_GOOGLE_SYMBOL,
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


def _make_service(
    tmp_path: Path,
    *,
    refresh_client: LocalRequestClient | None,
    clock: _MutableClock,
    isin: str = DEMO_ISIN,
    session: FakeSheetsSession | None = None,
    tab_policies: dict[JournalTabRole, TabPolicy] | None = None,
) -> tuple[BookingService, FakeSheetsSession, SqliteJournalChangeLog]:
    """Build a synthetic ``BookingService`` with one initial buy of ``isin``."""
    tx_rows = [
        _tx_header_row(),
        _tx_row(
            txn_id="T00001",
            day=date(2026, 10, 1),
            isin=isin,
            kind="Kauf",
            units=10,
            price=50,
            amount=500,
        ),
    ]
    fake_session = session or FakeSheetsSession(
        {SHEET_ID: {JournalTabRole.TRANSACTIONS.value: tx_rows}}
    )
    config = JournalWriterConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        expected_owner_ref=OWNER_REF,
        **({"tab_policies": tab_policies} if tab_policies else {}),
    )
    tmp_path.mkdir(parents=True, exist_ok=True)
    log_dir = tmp_path / "change-log"
    change_log = SqliteJournalChangeLog(log_dir)
    writer = SheetsJournalWriter(config, fake_session, change_log=change_log, clock=clock)

    def grant_factory(change_id: str, tool: str, granted_at: datetime) -> JournalWriteGrant:
        """Bind the simulated approval to the expected owner and change."""
        return JournalWriteGrant(
            owner_ref=OWNER_REF,
            spreadsheet_id=SHEET_ID,
            change_id=change_id,
            tool=tool,
            granted_at=granted_at,
        )

    service = BookingService(
        writer=writer,
        journal_reader=_make_reader(isin=isin),
        grant_factory=grant_factory,
        change_log=change_log,
        refresh_client=refresh_client,
        clock=clock,
    )
    return service, fake_session, change_log


def _write_status(snapshot_dir: Path, request_id: str, status: str, **fields: object) -> None:
    """Mirror a synthetic backend status file into ``snapshot/status/``."""
    status_dir = snapshot_dir / "status"
    status_dir.mkdir(parents=True, exist_ok=True)
    payload = {"id": request_id, "status": status, **fields}
    (status_dir / f"{request_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def _publish_updated_units(snapshot_dir: Path, name: str, new_units: Decimal, at: datetime) -> None:
    """Update one position's quantity inside the synthetic snapshot copy and manifest."""
    def _update_pos(obj: object) -> int:
        """Update matching positions in the serialized export."""
        count = 0
        if isinstance(obj, dict):
            if obj.get("name") == name and "quantity" in obj:
                obj["quantity"] = str(new_units)
                count += 1
            for val in obj.values():
                count += _update_pos(val)
        elif isinstance(obj, list):
            for item in obj:
                count += _update_pos(item)
        return count

    manifest_path = snapshot_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    old_core_rel = manifest["files"]["core"]["object"]
    old_core_path = snapshot_dir / old_core_rel
    db_path = snapshot_dir / "_tmp_core.sqlite"
    db_path.write_bytes(gzip.decompress(old_core_path.read_bytes()))
    try:
        with sqlite3.connect(db_path) as conn:
            row = conn.execute(
                "SELECT payload FROM results WHERE scope='depot' AND name='bundle'"
            ).fetchone()
            assert row is not None
            bundle = json.loads(row[0])
            updated = _update_pos(bundle)
            assert updated >= 2, f"Position {name} not updated in snapshot bundle ({updated})"
            conn.execute(
                "UPDATE results SET payload=? WHERE scope='depot' AND name='bundle'",
                (json.dumps(bundle),),
            )
            conn.commit()
        compressed = gzip.compress(db_path.read_bytes(), mtime=0)
    finally:
        db_path.unlink(missing_ok=True)
    digest = hashlib.sha256(compressed).hexdigest()
    new_core_rel = f"core-{digest[:12]}.sqlite.gz"
    (snapshot_dir / new_core_rel).write_bytes(compressed)
    manifest["files"]["core"]["object"] = new_core_rel
    manifest["files"]["core"]["sha256"] = digest
    manifest["files"]["core"]["size"] = len(compressed)
    manifest["generated_at"] = at.isoformat()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def _position_units(depot_payload: dict[str, Any], name: str) -> str:
    """Extract the serialized quantity string for ``name`` from ``get_depot``."""
    for pos in depot_payload["positions"]:
        if pos["name"] == name:
            return str(pos["quantity"]["value"])
    raise AssertionError(f"{name} missing from get_depot payload")


@pytest.mark.parametrize("layout", [False, True], ids=["journal-only", "tab-layout"])
def test_receipt_to_updated_depot_offline(tmp_path: Path, layout: bool) -> None:
    """Rehearse the booking skill against one ASGI session and synthetic workbook (#600).

    :param tmp_path: Isolated workbook log, refresh queue and snapshot files.
    :param layout: Use a private tab layout with a renamed Depot tab, extra columns,
        total rows and formula columns in the sale tab (#659).
    """
    clock = _MutableClock(DEMO_NOW)
    snapshot_dir = tmp_path / "snapshot"
    copy_demo_snapshot(snapshot_dir)
    refresh_client = LocalRequestClient(tmp_path / "inputs", snapshot_dir, clock=clock)
    positions = [
        (DEMO_POSITION_NAME, DEMO_GOOGLE_SYMBOL, 10, 201),
        ("Beispiel Beta", "ETR:BET", 5, 101),
    ]
    depot_title = DEPOT if layout else "Depot"
    if layout:
        workbook = layout_workbook(positions, isins=(DEMO_ISIN, "XX0000000003"))
        workbook[PURCHASES][1][1:3] = [cell_value(DEMO_ISIN), cell_value(DEMO_POSITION_NAME)]
    else:
        workbook = _new_position_workbook(depot_positions=positions)
    workbook["Transaktionen"][1][2] = cell_value(DEMO_ISIN)
    workbook["Instrumente"][1][:2] = [cell_value(DEMO_ISIN), cell_value(DEMO_POSITION_NAME)]
    workbook["Instrumente"][1][7] = cell_value(DEMO_GOOGLE_SYMBOL)
    workbook["Kurse_manuell"][1][0] = cell_value(DEMO_ISIN)
    session = FakeSheetsSession({SHEET_ID: workbook})
    service, _, change_log = _make_service(
        tmp_path, refresh_client=refresh_client, clock=clock, session=session,
        tab_policies=layout_policies(tmp_path) if layout else None,
    )
    writer = service._writer
    assert writer is not None
    workbook = session.workbooks[SHEET_ID]
    app = create_mcp_app(
        SnapshotSource.from_dir(snapshot_dir, clock=clock),
        _settings(),
        clock=clock,
        booking_service=service,
        refresh_client=refresh_client,
    )
    buy = {
        "isin": DEMO_ISIN, "date": "2026-10-19", "kind": "Kauf",
        "units": "5", "price_eur": "20", "fee_eur": "1", "broker_ref": "RECEIPT-1",
    }
    sale = {
        "isin": DEMO_ISIN, "date": "2026-10-20", "kind": "Verkauf",
        "units": "3", "price_eur": "40", "amount_eur": "119", "fee_eur": "1",
        "tax_eur": "2", "broker_ref": "RECEIPT-2",
    }
    batch = {"rows": [
        {**buy, "date": "2026-10-21", "units": "2", "broker_ref": "CSV-1"},
        {**sale, "date": "2026-10-21", "units": "1", "amount_eur": "39", "broker_ref": "CSV-2"},
    ]}

    with TestClient(app, base_url=BASE_URL) as client:
        def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            """Call a tool and require a successful MCP result."""
            is_error, payload = _call_tool(client, name, arguments)
            assert not is_error, payload
            return payload

        def preview(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            """Require a committable preview that performs no Sheet write."""
            before = _post_count(session)
            result = call(name, arguments)
            assert result["can_commit"] and result["token"], (result["errors"], result["warnings"])
            assert not result["stored"]
            assert _post_count(session) == before
            return result

        def confirm(preview_result: dict[str, Any]) -> dict[str, Any]:
            """Simulate the owner's yes and verify exactly one write and its readback."""
            before = _post_count(session)
            result = call("commit_booking", {"token": preview_result["token"]})
            assert result["written"] and result["readback_verified"]
            assert _post_count(session) == before + 1
            return result

        depot_args = {"name": DEMO_POSITION_NAME}
        assert _position_units(call("get_depot", depot_args), DEMO_POSITION_NAME) == "10"

        purchase = preview("preview_booking", buy)
        assert (purchase["units_before"], purchase["units_after"]) == ("10", "15")
        assert not change_log.db_path.exists()
        purchase_commit = confirm(purchase)
        assert purchase_commit["units_after"] == "15"
        request_id = purchase_commit["refresh"]["id"]
        refresh_args = {"request_id": request_id}
        assert call("get_refresh_status", refresh_args)["label"] == "wartet"

        partial_sale = preview("preview_booking", sale)
        assert (partial_sale["units_before"], partial_sale["units_after"]) == ("15", "12")
        assert partial_sale["realized"]["realized_before_tax_eur"] == "58.70"
        assert partial_sale["realized"]["realized_after_tax_eur"] == "56.70"
        assert confirm(partial_sale)["units_after"] == "12"

        collection = preview("preview_bookings", batch)
        assert collection["planned_count"] == 2
        batch_commit = confirm(collection)
        assert [booking["units_after"] for booking in batch_commit["bookings"]] == ["14", "13"]
        repeated = call("preview_bookings", batch)
        assert repeated["skipped_count"] == 2 and repeated["planned_count"] == 0
        assert repeated["token"] is None and _post_count(session) == 3

        first_purchase = preview("preview_booking", {
            **buy, "isin": ISIN_B, "name": "Beispiel Neu", "instrument_type": "Aktie",
            "category": "Industrie", "units": "4", "broker_ref": "NEW-1",
        })
        assert first_purchase["new_position"]
        new_position = confirm(first_purchase)
        assert new_position["units_after"] == "4"
        row = workbook[depot_title][new_position["depot_insert_row"] - 1]
        assert row[0]["userEnteredValue"] == {"stringValue": "Beispiel Neu"}
        assert "formulaValue" in row[3]["userEnteredValue"]
        assert workbook["Instrumente"][-1][0] == cell_value(ISIN_B)

        before_correction = deepcopy(workbook)
        correction = preview("preview_correction", {
            "txn_id": purchase_commit["txn_id"], "changes": {"units": "6"},
        })
        assert (correction["units_before"], correction["units_after"]) == ("13", "14")
        correction_commit = confirm(correction)
        assert workbook["Transaktionen"][purchase_commit["target_row"] - 1][4] == cell_value(6)
        # With a layout the earlier bookings already moved Investiert:
        # 201 + 101 - 60.30 + 41 - 20.10, and the correction adds another 20.
        expected = Decimal("282.6") if layout else 221
        assert workbook[depot_title][9][8] == cell_value(expected)
        if layout:
            assert workbook[PURCHASES][2][3] == cell_value(6)
            assert [
                [cell["userEnteredValue"]["formulaValue"] for cell in sale_row[8:10]]
                for sale_row in workbook[SALES][1:4]
            ] == [[f"=E{n}-F{n}-H{n}", f"=I{n}/$F{n}"] for n in (2, 3, 4)]
            assert workbook[SALES][14][1] == cell_value("Gesamt")
        undo = preview("preview_undo", {"change_id": correction_commit["change_id"]})
        undo_commit = confirm(undo)
        assert workbook == before_correction
        assert undo_commit["refresh"]["id"] == request_id

        # Simulate the publisher's new snapshot while the old manifest is still cached.
        clock.advance(BOOKING_REFRESH_WINDOW + timedelta(seconds=1))
        assert _position_units(call("get_depot", depot_args), DEMO_POSITION_NAME) == "10"
        grids, error = writer.read_tabs((JournalTabRole.TRANSACTIONS,))
        assert error is None and grids is not None
        tables = _parse_transactions_grid(grids[JournalTabRole.TRANSACTIONS])
        restored_units = build_ledger(tables.transactions).holdings[DEMO_ISIN].quantity
        _publish_updated_units(snapshot_dir, DEMO_POSITION_NAME, restored_units, clock())
        _write_status(snapshot_dir, request_id, "done")
        assert call("get_refresh_status", refresh_args)["label"] == "fertig"
        assert _position_units(call("get_depot", depot_args), DEMO_POSITION_NAME) == "13"

        lost = preview("preview_booking", {
            **buy, "date": "2026-10-22", "units": "1", "broker_ref": "LOST-1",
        })
        session.drop_post_response = True
        lost_args = {"token": lost["token"]}
        posts_before_loss = _post_count(session)
        unknown = call("commit_booking", lost_args)
        session.drop_post_response = False
        assert unknown["status"] == "unknown" and not unknown["readback_verified"]
        assert workbook["Transaktionen"][-1][10] == cell_value("LOST-1")
        assert call("commit_booking", lost_args) == unknown
        assert _post_count(session) == posts_before_loss + 1

        change_id = unknown["change_id"]
        log_entry = call("list_changes", {"limit": 1})["changes"][0]
        assert (log_entry["change_id"], log_entry["state"]) == (change_id, "unklar")
        # Operator-side reconciliation reads the Sheet and updates the private log.
        grant = JournalWriteGrant(OWNER_REF, SHEET_ID, change_id, COMMIT_TOOL_NAME, clock())
        reconciled = writer.reconcile(change_id, COMMIT_TOOL_NAME, grant=grant)
        assert reconciled.status is JournalWriteStatus.ALREADY_WRITTEN
        assert call("list_changes", {"limit": 1})["changes"][0]["state"] == "geschrieben"
        assert _post_count(session) == posts_before_loss + 1

        stale = preview("preview_booking", {
            **buy, "date": "2026-10-23", "broker_ref": "STALE-1",
        })
        workbook["Transaktionen"][1][11] = cell_value("Manuell bearbeitet")
        manually_edited = deepcopy(workbook)
        is_error, error = _call_tool(client, "commit_booking", {"token": stale["token"]})
        assert is_error and JOURNAL_CHANGED_MESSAGE in error
        assert workbook == manually_edited
        assert _post_count(session) == posts_before_loss + 1


def test_ac1_commit_queues_refresh_and_done_reloads_get_depot(tmp_path: Path) -> None:
    """AC1: commit returns ``wartet``, done reports ``fertig`` and refreshes ``get_depot``."""
    clock = _MutableClock(DEMO_NOW)
    inputs_dir = tmp_path / "inputs"
    snapshot_dir = tmp_path / "snapshot"
    copy_demo_snapshot(snapshot_dir)
    refresh_client = LocalRequestClient(inputs_dir, snapshot_dir, clock=clock)
    service, _, _ = _make_service(tmp_path, refresh_client=refresh_client, clock=clock)
    source = SnapshotSource.from_dir(snapshot_dir, clock=clock)
    app = create_mcp_app(
        source,
        _settings(),
        clock=clock,
        booking_service=service,
        refresh_client=refresh_client,
    )

    with TestClient(app, base_url=BASE_URL) as client:
        # Warm the 60s manifest cache with the old quantity (10).
        is_err, before_depot = _call_tool(
            client, "get_depot", {"name": DEMO_POSITION_NAME}, req_id=1
        )
        assert not is_err
        assert _position_units(before_depot, DEMO_POSITION_NAME) == "10"

        is_err, preview = _call_tool(
            client,
            "preview_booking",
            {
                "isin": DEMO_ISIN,
                "date": "2026-10-23",
                "kind": "Kauf",
                "units": "5",
                "price_eur": "50",
                "fee_eur": "0",
            },
            req_id=2,
        )
        assert not is_err and preview["token"] is not None

        is_err, committed = _call_tool(
            client, "commit_booking", {"token": preview["token"]}, req_id=3
        )
        assert not is_err
        assert committed["written"] is True
        assert committed["readback_verified"] is True
        refresh = committed["refresh"]
        assert refresh["queued"] is True
        assert refresh["reused"] is False
        assert refresh["status"] == "queued"
        assert refresh["label"] == "wartet"
        assert refresh["kind"] == "full"
        assert refresh["booking_written"] is True
        request_id = refresh["id"]

        request_files = list((inputs_dir / "requests").glob("*.json"))
        assert len(request_files) == 1
        request = json.loads(request_files[0].read_text(encoding="utf-8"))
        assert request["kind"] == "full" and request["after_booking"] is True

        # Before poll runs, both explicit and default get_refresh_status report "wartet".
        is_err, status_waiting = _call_tool(
            client, "get_refresh_status", {"request_id": request_id}, req_id=4
        )
        assert not is_err
        assert status_waiting["status"] == "queued"
        assert status_waiting["label"] == "wartet"
        assert status_waiting["booking_written"] is True

        is_err, status_latest = _call_tool(client, "get_refresh_status", {}, req_id=5)
        assert not is_err
        assert status_latest["id"] == request_id
        assert status_latest["label"] == "wartet"

        # Running state.
        clock.advance(BOOKING_REFRESH_WINDOW + timedelta(seconds=5))
        _write_status(snapshot_dir, request_id, "running")
        is_err, status_running = _call_tool(client, "get_refresh_status", {}, req_id=6)
        assert not is_err
        assert status_running["status"] == "running"
        assert status_running["label"] == "läuft"

        # Renew the old manifest after the collection window, then finish within the cache TTL.
        is_err, running_depot = _call_tool(
            client, "get_depot", {"name": DEMO_POSITION_NAME}, req_id=9
        )
        assert not is_err
        assert _position_units(running_depot, DEMO_POSITION_NAME) == "10"
        clock.advance(timedelta(seconds=10))
        _publish_updated_units(snapshot_dir, DEMO_POSITION_NAME, Decimal("15"), clock())
        _write_status(snapshot_dir, request_id, "done")
        request_files[0].unlink()

        is_err, status_done = _call_tool(
            client, "get_refresh_status", {"request_id": request_id}, req_id=7
        )
        assert not is_err
        assert status_done["status"] == "done"
        assert status_done["label"] == "fertig"
        assert status_done["final"] is True
        assert status_done["reload"] is True
        assert status_done["booking_written"] is True

        is_err, after_depot = _call_tool(
            client, "get_depot", {"name": DEMO_POSITION_NAME}, req_id=8
        )
        assert not is_err
        assert _position_units(after_depot, DEMO_POSITION_NAME) == "15"


def test_ac2_unconfigured_or_failing_queue_keeps_booking_written(tmp_path: Path) -> None:
    """AC2: queue failure or missing queue keeps the booking written and names nightly run."""
    clock = _MutableClock(DEMO_NOW)

    # Case (a): unconfigured refresh client.
    svc_none, _, _ = _make_service(tmp_path / "none", refresh_client=None, clock=clock, isin=ISIN_A)
    preview_a = svc_none.preview_booking(
        isin=ISIN_A,
        booking_date="2026-10-23",
        kind="Kauf",
        units="2",
        price_eur="10",
        fee_eur="0",
    )
    committed_a = svc_none.commit_booking(str(preview_a["token"]))
    assert committed_a["written"] is True
    assert committed_a["readback_verified"] is True
    assert committed_a["refresh"]["queued"] is False
    assert committed_a["refresh"]["booking_written"] is True
    assert "nächtlich" in committed_a["refresh"]["message"]

    # Case (b): the configured inbox is unwritable because the requests path is a file.
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    (inputs_dir / "requests").touch()
    svc_fail, _, _ = _make_service(
        tmp_path / "fail",
        refresh_client=LocalRequestClient(inputs_dir, tmp_path / "snapshot", clock=clock),
        clock=clock,
        isin=ISIN_A,
    )
    preview_b = svc_fail.preview_booking(
        isin=ISIN_A,
        booking_date="2026-10-23",
        kind="Kauf",
        units="3",
        price_eur="10",
        fee_eur="0",
    )
    committed_b = svc_fail.commit_booking(str(preview_b["token"]))
    assert committed_b["written"] is True
    assert committed_b["readback_verified"] is True
    assert committed_b["refresh"]["queued"] is False
    assert committed_b["refresh"]["status"] == "not_queued"
    assert committed_b["refresh"]["booking_written"] is True
    assert "nächtlich" in committed_b["refresh"]["message"]


def test_ac3_repeat_and_minute_coalescing_queue_once(tmp_path: Path) -> None:
    """AC3: repeating a commit or booking twice within a minute shares one request."""
    clock = _MutableClock(DEMO_NOW)
    inputs_dir = tmp_path / "inputs"
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    submitted_ids: list[str] = []

    class _CountingLocalClient(LocalRequestClient):
        def submit_booking_refresh(self) -> tuple[PendingRequest, bool]:
            """Record each attempt to submit or reuse a booking request."""
            pending, reused = super().submit_booking_refresh()
            submitted_ids.append(pending.id)
            return pending, reused

    refresh_client = _CountingLocalClient(inputs_dir, snapshot_dir, clock=clock)
    service, _, _ = _make_service(tmp_path, refresh_client=refresh_client, clock=clock, isin=ISIN_A)

    p1 = service.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="1", price_eur="10", fee_eur="0"
    )
    c1 = service.commit_booking(str(p1["token"]))
    first_id = c1["refresh"]["id"]
    assert len(submitted_ids) == 1
    assert c1["refresh"]["reused"] is False

    # Repeating the same commit token returns the cached result with no second refresh.
    c1_repeat = service.commit_booking(str(p1["token"]))
    assert c1_repeat == c1
    assert len(submitted_ids) == 1

    # The backend holds the request for the entire collection window.
    clock.advance(timedelta(seconds=30))
    restarted_client = LocalRequestClient(inputs_dir, snapshot_dir, clock=clock)
    pending, reused = restarted_client.submit_booking_refresh()
    assert reused and pending.id == first_id

    p2 = service.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="2", price_eur="10", fee_eur="0"
    )
    c2 = service.commit_booking(str(p2["token"]))
    assert c2["written"] is True
    assert c2["refresh"]["id"] == first_id
    assert c2["refresh"]["reused"] is True
    assert submitted_ids == [first_id, first_id]
    assert len(list((inputs_dir / "requests").glob("*.json"))) == 1

    # At exactly 60 seconds a new booking needs a new request even if the old file remains.
    clock.advance(timedelta(seconds=30))
    p3 = service.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="3", price_eur="10", fee_eur="0"
    )
    c3 = service.commit_booking(str(p3["token"]))
    assert c3["written"] is True
    assert c3["refresh"]["id"] != first_id
    assert c3["refresh"]["reused"] is False
    assert submitted_ids == [first_id, first_id, c3["refresh"]["id"]]


def test_ac3_unknown_and_already_written_do_not_queue_refresh(tmp_path: Path) -> None:
    """AC3: ``UNKNOWN`` queues nothing and ``ALREADY_WRITTEN`` queues no second refresh."""
    clock = _MutableClock(DEMO_NOW)
    calls = 0

    class _SpyClient(LocalRequestClient):
        def submit_booking_refresh(self) -> tuple[PendingRequest, bool]:
            """Count queue attempts without filing them."""
            nonlocal calls
            calls += 1
            return PendingRequest(str(uuid4()), "full", None, clock()), False

    spy = _SpyClient(tmp_path / "inputs", tmp_path / "snapshot", clock=clock)

    # UNKNOWN write must not queue a refresh.
    tx_rows = [
        _tx_header_row(),
        _tx_row(
            txn_id="T00001",
            day=date(2026, 10, 1),
            isin=ISIN_A,
            kind="Kauf",
            units=10,
            price=50,
            amount=500,
        ),
    ]
    lost_session = FakeSheetsSession(
        {SHEET_ID: {JournalTabRole.TRANSACTIONS.value: tx_rows}}
    )
    lost_session.post_hook = lambda *_args, **_kwargs: _FakeHttpResponse(
        503, {"error": {"message": "unavailable"}}
    )
    svc_unknown, _, _ = _make_service(
        tmp_path / "unknown",
        refresh_client=spy,
        clock=clock,
        isin=ISIN_A,
        session=lost_session,
    )
    p_unknown = svc_unknown.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="1", price_eur="10", fee_eur="0"
    )
    c_unknown = svc_unknown.commit_booking(str(p_unknown["token"]))
    assert c_unknown["written"] is False
    assert c_unknown["status"] == "unknown"
    assert "refresh" not in c_unknown
    assert calls == 0

    # ALREADY_WRITTEN must not queue a second refresh.
    svc_already, _, _ = _make_service(
        tmp_path / "already", refresh_client=spy, clock=clock, isin=ISIN_A
    )
    earlier = svc_already.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="2", price_eur="10", fee_eur="0"
    )
    assert svc_already.commit_booking(str(earlier["token"]))["refresh"]["id"] is not None
    assert calls == 1
    p_already = svc_already.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="1", price_eur="10", fee_eur="0"
    )
    assert svc_already._writer is not None
    svc_already._writer.apply = lambda *_args, **_kwargs: JournalWriteResult(  # type: ignore[method-assign]
        status=JournalWriteStatus.ALREADY_WRITTEN,
        reason="already_written",
        message="Bereits geschrieben.",
        change_id="0" * 32,
        state=JournalChangeState.WRITTEN,
        written_ranges=(),
        safe_to_repeat=True,
        retryable=False,
    )
    c_already = svc_already.commit_booking(str(p_already["token"]))
    assert c_already["written"] is True
    assert c_already["status"] == "already_written"
    assert c_already["refresh"]["queued"] is False
    assert c_already["refresh"]["id"] is None
    assert "nächtlich" in c_already["refresh"]["message"]
    assert calls == 1


def test_ac4_failed_and_rate_limited_runs_never_fail_booking(tmp_path: Path) -> None:
    """AC4: failed and rate-limited runs report failure while keeping ``booking_written: True``."""
    clock = _MutableClock(DEMO_NOW)
    inputs_dir = tmp_path / "inputs"
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    refresh_client = LocalRequestClient(inputs_dir, snapshot_dir, clock=clock)
    service, _, _ = _make_service(tmp_path, refresh_client=refresh_client, clock=clock, isin=ISIN_A)

    p1 = service.preview_booking(
        isin=ISIN_A, booking_date="2026-10-23", kind="Kauf", units="1", price_eur="10", fee_eur="0"
    )
    c1 = service.commit_booking(str(p1["token"]))
    req_id = str(c1["refresh"]["id"])
    assert c1["written"] is True

    _write_status(snapshot_dir, req_id, "failed", reason="Anbieter nicht erreichbar")
    failed = service.get_refresh_status(req_id)
    assert failed["status"] == "failed"
    assert failed["label"] == "fehlgeschlagen: Anbieter nicht erreichbar"
    assert failed["final"] is True
    assert failed["reload"] is False
    assert failed["booking_written"] is True
    assert "Buchung bleibt gespeichert" in str(failed["message"])

    _write_status(
        snapshot_dir,
        req_id,
        "rate_limited",
        reason="Tageslimit für vollständige Aktualisierungen erreicht.",
    )
    limited = service.get_refresh_status(req_id)
    assert limited["status"] == "failed"
    assert "Tageslimit" in str(limited["label"])
    assert limited["booking_written"] is True
    assert "Buchung bleibt gespeichert" in str(limited["message"])

    # Unrelated external request ID must not claim a booking was written.
    other_id = str(uuid4())
    _write_status(snapshot_dir, other_id, "done")
    external = service.get_refresh_status(other_id)
    assert external["status"] == "done"
    assert external["booking_written"] is None


def test_refresh_status_edge_cases_and_runtime_builder(tmp_path: Path) -> None:
    """Validate disabled mode, no-request state, bad UUID4, read errors and env builder."""
    clock = _MutableClock(DEMO_NOW)
    inputs_dir = tmp_path / "inputs"
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()

    # Demo / unconfigured helper returns unavailable.
    disabled = read_refresh_status(None, None, clock=clock)
    assert disabled["available"] is False
    assert disabled["reason"] == REFRESH_DISABLED_MESSAGE

    client = LocalRequestClient(inputs_dir, snapshot_dir, clock=clock)
    none_yet = read_refresh_status(client, None, clock=clock)
    assert none_yet["available"] is True
    assert none_yet["status"] == "none"

    with pytest.raises(ToolError, match="UUID4"):
        read_refresh_status(client, "not-a-uuid", clock=clock)

    unknown = read_refresh_status(client, str(uuid4()), clock=clock)
    assert unknown["status"] == "unknown"
    assert unknown["booking_written"] is None

    class _ErrorReadClient(RequestClient):
        def __init__(self) -> None:
            super().__init__(None, "", clock=clock)

        def read_status(self, request_id: str) -> dict[str, object] | None:
            raise RequestError("Lesefehler")

    err_status = read_refresh_status(
        _ErrorReadClient(), str(uuid4()), clock=clock, booking_written=True
    )
    assert err_status["status"] == "unknown"
    assert err_status["booking_written"] is True

    # _build_refresh_client rejects missing/placeholder values.
    assert mcp_main._build_refresh_client({}) is None
    assert (
        mcp_main._build_refresh_client(
            {"DEPOT_INPUTS_DIR": "<inputs>", "PORTFOLIO_SNAPSHOT_DIR": str(snapshot_dir)}
        )
        is None
    )
    assert (
        mcp_main._build_refresh_client(
            {"DEPOT_INPUTS_DIR": str(inputs_dir), "PORTFOLIO_SNAPSHOT_DIR": "CHANGE_ME"}
        )
        is None
    )
    built = mcp_main._build_refresh_client(
        {"DEPOT_INPUTS_DIR": str(inputs_dir), "PORTFOLIO_SNAPSHOT_DIR": str(snapshot_dir)}
    )
    assert isinstance(built, LocalRequestClient)
