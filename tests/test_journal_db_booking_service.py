"""Exercise database MCP booking and activation with disposable synthetic journals."""

import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.config import SourceKind
from portfolio_dashboard.journal_db import database
from portfolio_dashboard.journal_db.bookings import Booking, JournalRepository
from portfolio_dashboard.journal_db.database import active_journal_since, open_journal
from portfolio_dashboard.ledger import TransactionKind
from portfolio_dashboard.mcp_server import journal_db_booking as db_service
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.mcp_server.server import create_mcp_app, load_settings
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.snapshot_source import SnapshotSource

NOW = datetime(2026, 6, 10, 12, tzinfo=UTC)
ACTIVE_SINCE = "2026-06-01T00:00:00Z"
ISIN = "XX0000000001"
NEW_ISIN = "XX0000000002"
BUY = Booking(date(2026, 6, 2), ISIN, TransactionKind.BUY, Decimal(1), amount_eur=Decimal(10))
ROW = {"isin": ISIN, "date": "2026-06-03", "kind": "Kauf", "units": "2", "amount_eur": "18"}


@pytest.fixture
def journal(tmp_path):
    """Populate 11 numbered purchases with one synthetic instrument."""
    path = tmp_path / "private" / "journal.db"
    with closing(open_journal(path, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(InstrumentRecord(ISIN, "Synthetic position", InstrumentType.STOCK, 0))
        for index in range(11):
            repo.add_booking(Booking(
                BUY.day, BUY.isin, BUY.kind, BUY.quantity, amount_eur=BUY.amount_eur, broker_ref=f"synthetic-{index}",
            ))
        db.execute("INSERT INTO journal_aktiv VALUES (1, ?)", (ACTIVE_SINCE,))
    return path


@pytest.fixture
def fake_backup(monkeypatch):
    """Observe backup requests without keys or external storage."""
    fake = Mock()
    monkeypatch.setattr(db_service.backup, "backup_after_write", fake)
    return fake


def _service(path, **options):
    """Start an opted-in database service with deterministic preview time."""
    return DatabaseBookingService(path, **{
        "source": SourceKind.JOURNAL_DB, "writes_enabled": True, "clock": lambda: NOW, **options,
    })


def _single(service, **changes):
    """Preview a synthetic single trade using the MCP keyword names."""
    row = {**ROW, **changes}
    return service.preview_booking(booking_date=row.pop("date"), **row)


def _rows(path):
    """Read the stored journal through a separate connection."""
    with closing(database.open_current_journal(path, read_only=True)) as db:
        return JournalRepository(db).valid_bookings()


def test_preview_is_read_only_and_commit_reads_back_quantities(journal, fake_backup):
    """AC1: preview preserves the entire file and commit returns fresh quantities."""
    service = _service(journal)
    before = journal.read_bytes()
    preview = _single(service)
    assert preview["txn_id"] == "T00012"
    assert (preview["units_before"], preview["units_after"]) == ("11", "13")
    assert preview["token"] and not preview["stored"]
    assert {"row_changes", "target_row", "side_tabs"}.isdisjoint(preview)
    assert journal.read_bytes() == before
    fake_backup.side_effect = lambda path: len(_rows(path)) == 12 or pytest.fail("Backup ran before commit")

    receipt = service.commit_booking(preview["token"])
    assert receipt["txn_id"] == "T00012"
    assert receipt["readback_verified"]
    assert (receipt["units_before"], receipt["units_after"]) == ("11", "13")
    assert _rows(journal)[-1].booking.quantity == Decimal(2)
    assert preview["token"] not in _rows(journal)[-1].booking.anfrage_id
    fake_backup.assert_called_once_with(journal)


@pytest.mark.parametrize("crash", [False, True])
def test_retry_and_restart_recover_the_durable_receipt(journal, fake_backup, monkeypatch, crash):
    """AC2: cached and post-restart retries never append a second booking."""
    service = _service(journal)
    token = _single(service)["token"]
    if crash:
        monkeypatch.setattr(service, "_readback", Mock(side_effect=KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            service.commit_booking(token)
    else:
        first = service.commit_booking(token)
        assert service.commit_booking(token) == first

    replay = _service(journal).commit_booking(token)
    assert replay["written"] and replay["status"] == "already_written"
    assert replay["txn_id"] == "T00012"
    assert replay["backup"]["status"] == "unknown" and not replay["refresh"]["queued"]
    assert len(_rows(journal)) == 12
    assert fake_backup.call_count == int(not crash)


def test_same_token_concurrent_commit_writes_once(journal, fake_backup):
    """AC2: parallel confirmations of one preview return the same completed receipt."""
    service = _service(journal)
    token = _single(service)["token"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(service.commit_booking, [token, token])
    assert first == second and first["written"]
    assert len(_rows(journal)) == 12
    fake_backup.assert_called_once()


@pytest.mark.parametrize("persisted", [False, True])
def test_token_expires_at_ten_minutes(journal, fake_backup, persisted):
    """An unused token and a durable receipt both honor the original expiry."""
    now = NOW
    service = _service(journal, clock=lambda: now)
    token = _single(service)["token"]
    if persisted:
        service.commit_booking(token)
        service = _service(journal, clock=lambda: now)
    now += timedelta(minutes=10)
    with pytest.raises(ToolError, match="abgelaufen"):
        service.commit_booking(token)
    assert len(_rows(journal)) == 11 + int(persisted)


@pytest.mark.parametrize("change", ["booking", "instrument", "marker"])
def test_any_booking_state_change_invalidates_the_preview(journal, fake_backup, change):
    """AC3: repeat validation uses the locked state including instrument and marker changes."""
    service = _service(journal)
    token = _single(service)["token"]
    with closing(open_journal(journal)) as db, db:
        if change == "booking":
            JournalRepository(db).add_booking(BUY, bestaetigt=True)
        elif change == "instrument":
            db.execute("UPDATE instrument SET name = 'Synthetic edited name'")
        else:
            db.execute("UPDATE journal_aktiv SET aktiv_seit = '2026-06-02T00:00:00Z'")
    before = journal.read_bytes()
    with pytest.raises(ToolError, match="Bitte neue Vorschau"):
        service.commit_booking(token)
    assert journal.read_bytes() == before
    fake_backup.assert_not_called()


def test_batch_oversell_refuses_all_rows_and_names_input_row(journal, fake_backup):
    """AC4: a chronological oversell reports the original input line without a token."""
    service = _service(journal)
    before = journal.read_bytes()
    oversell = {**ROW, "date": "2026-06-04", "kind": "Verkauf", "units": 20}
    result = service.preview_bookings([ROW, oversell, {**ROW, "date": "2026-06-05"}])
    assert result["token"] is None
    assert result["planned_count"] == 0
    assert "Zeile 2:" in result["errors"][0]["message"]
    assert result["errors"][0]["code"] == "negative_holding"
    assert journal.read_bytes() == before
    fake_backup.assert_not_called()


def test_duplicate_warnings_need_confirmation_of_each_row(journal, fake_backup):
    """AC5: neither a batch flag nor acknowledgment of another row confirms a duplicate."""
    service = _service(journal)
    duplicate = {**ROW, "date": BUY.day.isoformat(), "units": 1, "amount_eur": 10}
    result = service.preview_bookings([duplicate, ROW], accept_warnings=True)
    assert result["requires_warning_confirmation"]
    assert result["warnings"][0]["row_number"] == 1
    assert result["warnings"][0]["code"] == "moegliche_dublette"
    assert result["token"] is None
    assert service.preview_bookings([duplicate, {**ROW, "accept_warnings": True}])["token"] is None

    token = service.preview_bookings([{**duplicate, "accept_warnings": True}, ROW])["token"]
    result = service.commit_booking(token)
    assert result["txn_ids"] == ["T00012", "T00013"]
    assert result["readback_verified"]
    assert _service(journal).commit_booking(token)["txn_ids"] == result["txn_ids"]
    assert len(_rows(journal)) == 13
    fake_backup.assert_called_once()


def test_single_warning_requires_confirmation(journal, fake_backup):
    """AC5: the single-booking confirmation flag explicitly acknowledges its warning."""
    service = _service(journal)
    fields = {"date": BUY.day.isoformat(), "units": 1, "amount_eur": 10}
    assert _single(service, **fields)["token"] is None
    token = _single(service, **fields, accept_warnings=True)["token"]
    assert service.commit_booking(token)["written"]


@pytest.mark.parametrize("failed", ["backup", "refresh", "both"])
def test_post_commit_failures_keep_written_rows(journal, fake_backup, caplog, failed):
    """AC6: backup and refresh failures are independent and never leak exception details."""
    refresh = Mock()
    refresh.submit_booking_refresh.return_value = (Mock(id="synthetic-refresh"), False)
    if failed in {"backup", "both"}:
        fake_backup.side_effect = OSError("synthetic private backup detail")
    if failed in {"refresh", "both"}:
        refresh.submit_booking_refresh.side_effect = RuntimeError("synthetic private queue detail")
    service = _service(journal, refresh_client=refresh)
    receipt = service.commit_booking(_single(service)["token"])
    assert receipt["written"] and len(_rows(journal)) == 12
    assert receipt["backup"]["status"] == ("pending" if failed in {"backup", "both"} else "complete")
    assert receipt["refresh"]["queued"] is (failed == "backup")
    assert "private" not in repr(receipt) + caplog.text
    assert ("booking_backup_pending reason=OSError" in caplog.text) is (failed != "refresh")
    fake_backup.assert_called_once()
    refresh.submit_booking_refresh.assert_called_once()


def test_backup_failure_code_is_logged(journal, fake_backup, caplog):
    """AC6: the operator can tell a missing key from a pending upload."""
    fake_backup.side_effect = db_service.backup.BackupError("backup_key_missing")
    service = _service(journal)
    assert service.commit_booking(_single(service)["token"])["backup"]["status"] == "pending"
    assert "booking_backup_pending reason=backup_key_missing" in caplog.text


def test_source_and_marker_guard_every_write(journal, fake_backup):
    """AC7: wrong source and disabled writes close both endpoints, and the marker is rechecked."""
    enabled = _service(journal)
    token = _single(enabled)["token"]
    for service in (_service(journal, source=SourceKind.GOOGLE_SHEETS), _service(journal, writes_enabled=False)):
        assert not _single(service)["enabled"]
        assert not service.commit_booking(token)["written"]
    with closing(open_journal(journal)) as db, db:
        db.execute("DELETE FROM journal_aktiv")
    with pytest.raises(ToolError, match="aktives Journal"):
        _single(enabled)
    with pytest.raises(ToolError, match="aktives Journal"):
        enabled.commit_booking(token)
    assert len(_rows(journal)) == 11
    fake_backup.assert_not_called()


def test_backdated_purchase_shows_changed_fifo_sale(journal, fake_backup):
    """Use the shared ledger to show affected sales without storing a preview."""
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        sale = repo.add_booking(Booking(
            date(2026, 6, 4), ISIN, TransactionKind.SALE, Decimal(1), amount_eur=Decimal(20),
        ))
    preview = _single(_service(journal), date="2026-06-01")
    affected = preview["affected_sales"]
    assert len(affected) == 1 and affected[0]["txn_id"] == sale.txn_id
    assert "source_row" not in affected[0]
    assert (affected[0]["fifo_cost_before_eur"], affected[0]["fifo_cost_after_eur"]) == ("10.00", "9.00")
    fake_backup.assert_not_called()


def test_purchase_and_sale_of_new_position_are_atomic(journal, fake_backup):
    """New positions require master data, then buy and sell share one commit."""
    service = _service(journal)
    purchase = {**ROW, "isin": NEW_ISIN}
    sale = {**purchase, "date": "2026-06-04", "kind": "Verkauf", "units": 1, "fifo_cost_eur": "20"}
    assert service.preview_bookings([purchase, sale])["token"] is None
    purchase.update(name="Synthetic new position", instrument_type="Aktie", category="Synthetic")
    preview = service.preview_bookings([sale, purchase])
    assert preview["warnings"][0]["code"] == "fifo_cost_difference"
    assert preview["planned_rows"][0]["instrument"]["name"] == purchase["name"]
    assert preview["planned_rows"][1]["realized"]["fifo_cost_eur"] == "9.00"
    assert preview["token"] is None
    confirmed = service.preview_bookings([sale, purchase], accept_warnings=True)
    result = service.commit_booking(confirmed["token"])
    assert result["readback_verified"]
    assert [(item["units_before"], item["units_after"]) for item in result["bookings"]] == [
        ("0", "2"), ("2", "1"),
    ]
    with closing(open_journal(journal)) as db:
        assert len(JournalRepository(db).instruments()) == 2
        assert db.execute("SELECT COUNT(*) FROM kurs_manuell").fetchone() == (0,)


def test_write_error_on_second_row_rolls_back_first_row_and_instrument(journal, fake_backup):
    """A storage rejection mid-commit leaves neither a purchase nor its new instrument."""
    service = _service(journal)
    with closing(open_journal(journal)) as db, db:
        db.execute(
            "CREATE TRIGGER reject_for_test BEFORE INSERT ON buchung WHEN NEW.txn_id = 'T00013' "
            "BEGIN SELECT RAISE(ABORT, 'synthetic private detail'); END"
        )
    purchase = {**ROW, "isin": NEW_ISIN, "name": "Synthetic", "instrument_type": "ETF", "category": "Synthetic"}
    token = service.preview_bookings([purchase, {**ROW, "date": "2026-06-04"}])["token"]
    with pytest.raises(ToolError, match="konnte.*nicht gespeichert") as failure:
        service.commit_booking(token)
    assert "private" not in str(failure.value)
    with closing(open_journal(journal)) as db:
        assert len(JournalRepository(db).instruments()) == 1
    assert len(_rows(journal)) == 11
    fake_backup.assert_not_called()


def test_known_broker_ref_is_skipped_only_when_the_batch_row_matches(journal):
    """Distinguish already recorded trades from new trades reusing a broker reference."""
    service = _service(journal)
    row = {**ROW, "date": BUY.day.isoformat(), "units": 1, "amount_eur": 10, "broker_ref": "synthetic-0"}
    batch = service.preview_bookings([row])
    assert batch["skipped_count"] == 1 and batch["token"] is None
    assert service.preview_bookings([{**row, "units": 2}])["errors"][0]["code"] == "duplicate_broker_ref"
    assert _single(service, **row)["errors"][0]["code"] == "duplicate_broker_ref"


def test_broker_ref_repeated_within_a_batch_is_refused(journal):
    """A second fill under one reference is an error, never a row reported as already stored."""
    row = {**ROW, "broker_ref": "synthetic-new"}
    result = _service(journal).preview_bookings([row, row])
    assert result["token"] is None and result["skipped_count"] == 0
    assert [(issue["row_number"], issue["code"]) for issue in result["errors"]] == [(2, "duplicate_broker_ref")]


@pytest.mark.parametrize(("fields", "code"), [
    ({"units": "1e-100000000"}, "invalid_decimal"),
    ({"price_eur": "1e50", "amount_eur": None}, "invalid_decimal"),
    ({"date": "2026-06-11"}, "future_day"),
    ({"isin": "not-an-isin"}, "invalid_isin"),
    ({"units": 0}, "invalid_units"),
    ({"price_eur": -1}, "invalid_amount"),
    ({"tax_eur": 1}, "unexpected_tax"),
    ({"fifo_cost_eur": 1}, "unexpected_fifo_cost"),
])
def test_invalid_trade_input_is_refused(journal, fields, code):
    """Stop malformed or unrepresentable trades before issuing a token."""
    result = _single(_service(journal), **fields)
    assert result["token"] is None
    assert result["errors"][0]["code"] == code


def test_invalid_confirmation_and_token_input(journal):
    """Reject malformed row acknowledgment, token syntax and unknown tokens."""
    service = _service(journal)
    invalid = service.preview_bookings([{**ROW, "accept_warnings": "true"}])
    assert invalid["errors"][0]["code"] == "invalid_accept_warnings"
    with pytest.raises(ToolError, match="ungültig"):
        service.commit_booking("invalid")
    with pytest.raises(ToolError, match="unbekannt"):
        service.commit_booking("a" * 43)


def test_preview_validates_the_batch_envelope_and_keeps_field_names_private(journal):
    """Reject invalid batch sizes and types without returning arbitrary input keys."""
    service = _service(journal)
    for rows, message in ((None, "Liste"), ([], "Mindestens"), ([ROW] * 51, "Höchstens")):
        with pytest.raises(ToolError, match=message):
            service.preview_bookings(rows)
    with pytest.raises(ToolError, match="Wahrheitswert"):
        service.preview_bookings([ROW], accept_warnings="true")
    invalid = service.preview_bookings([{**ROW, "private-synthetic-key": True}])
    assert invalid["errors"][0]["code"] == "unknown_fields"
    assert "private-synthetic-key" not in repr(invalid)


def test_preview_capacity_evicts_the_oldest_uncommitted_request(journal, monkeypatch):
    """The preview cache is bounded regardless of which tokens the client keeps."""
    monkeypatch.setattr(db_service, "MAX_PREVIEWS", 1)
    service = _service(journal)
    first = _single(service)["token"]
    assert _single(service)["token"] != first
    with pytest.raises(ToolError, match="unbekannt"):
        service.commit_booking(first)


@pytest.mark.parametrize("outcome", ["failed", "changed"])
def test_readback_problems_still_report_a_committed_booking(journal, fake_backup, monkeypatch, outcome):
    """A failed or divergent fresh read never turns a committed write into a refusal."""
    service = _service(journal)
    token = _single(service)["token"]
    original = database.open_current_journal

    def open_journal_for_readback(path, *, read_only):
        """Fail or change the journal after the requested write and before readback."""
        if read_only:
            if outcome == "failed":
                raise database.JournalDbError("private synthetic detail")
            with closing(original(path, read_only=False)) as db, db:
                JournalRepository(db).add_booking(BUY, bestaetigt=True)
        return original(path, read_only=read_only)

    monkeypatch.setattr(db_service, "open_current_journal", open_journal_for_readback)
    receipt = service.commit_booking(token)
    assert receipt["written"] and not receipt["readback_verified"]
    assert receipt["message"] in (db_service.READBACK_FAILED_MESSAGE, db_service.READBACK_MISMATCH_MESSAGE)
    assert len(_rows(journal)) == (12 if outcome == "failed" else 13)
    fake_backup.assert_called_once()


def test_upgrade_from_schema_five_preserves_rows_and_constrains_marker(tmp_path, monkeypatch):
    """AC7/AC8: upgrade a prior private journal with existing rows and no activation."""
    path = tmp_path / "private" / "journal.db"
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    for migration in sorted(database._MIGRATIONS_DIR.glob("*.sql"))[:5]:
        shutil.copy(migration, scripts)
    with monkeypatch.context() as previous:
        previous.setattr(database, "_MIGRATIONS_DIR", scripts)
        with closing(open_journal(path, create=True)) as db, db:
            repo = JournalRepository(db)
            repo.add_instrument(InstrumentRecord(ISIN, "Synthetic", InstrumentType.STOCK, 0))
            repo.add_booking(BUY)
            assert db.execute("PRAGMA user_version").fetchone() == (5,)
            before = db.execute("SELECT * FROM buchung").fetchall()

    with closing(open_journal(path)) as db:
        expected_version = len(list(database._MIGRATIONS_DIR.glob("*.sql")))
        assert db.execute("PRAGMA user_version").fetchone() == (expected_version,)
        assert db.execute("SELECT * FROM buchung").fetchall() == before
        assert active_journal_since(db) is None
        for key, stamp in [(2, ACTIVE_SINCE), (1, "bad"), (1, None), (1, "2026-02-31T00:00:00Z")]:
            with pytest.raises(sqlite3.IntegrityError), db:
                db.execute("INSERT INTO journal_aktiv VALUES (?, ?)", (key, stamp))
        with db:
            db.execute("INSERT INTO journal_aktiv VALUES (1, ?)", (ACTIVE_SINCE,))
        with pytest.raises(sqlite3.IntegrityError), db:
            db.execute("INSERT INTO journal_aktiv VALUES (1, ?)", (ACTIVE_SINCE,))
        assert active_journal_since(db) == ACTIVE_SINCE
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_database_booking_mcp_requires_auth_before_db_access(journal, fake_backup, monkeypatch):
    """Exercise allowed and denied MCP requests without sockets or real credentials."""
    service = _service(journal)
    token = "synthetic-mcp-test-token-1234567890"
    settings = load_settings({"MCP_ENABLED": "1", "MCP_TOKEN": token, "MCP_PUBLIC_HOST": "synthetic.example.invalid"})
    app = create_mcp_app(SnapshotSource.from_demo(), settings, booking_service=service)
    opened = Mock(wraps=database.open_current_journal)
    monkeypatch.setattr(db_service, "open_current_journal", opened)
    headers = {"Accept": "application/json", "X-API-Key": token}
    request = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "preview_booking", "arguments": ROW},
    }
    with TestClient(app, base_url="http://127.0.0.1:8012") as client:
        assert client.post("/mcp", headers={"Accept": "application/json"}, json=request).status_code == 401
        opened.assert_not_called()
        preview = client.post("/mcp", headers=headers, json=request).json()["result"]["structuredContent"]
        request["params"] = {"name": "commit_booking", "arguments": {"token": preview["token"]}}
        assert client.post("/mcp", json=request).status_code == 401
        assert len(_rows(journal)) == 11
        receipt = client.post("/mcp", headers=headers, json=request).json()["result"]["structuredContent"]
        assert receipt["written"] and receipt["txn_id"] == "T00012"
        request["params"] = {"name": "preview_undo", "arguments": {"change_id": "T00012:1"}}
        undo = client.post("/mcp", headers=headers, json=request).json()["result"]["structuredContent"]
        assert undo["can_commit"] and undo["remove"]
    assert len(_rows(journal)) == 12


@pytest.mark.parametrize("remove", [False, True])
def test_revision_history_and_exact_undo(journal, fake_backup, remove):
    """AC1: append correction/removal and restore original fields by adding a third version."""
    service = _service(journal)
    args = {"remove": True} if remove else {"changes": {"note": "Synthetic correction"}}
    preview = service.preview_correction(txn_id="T00001", reason="Synthetic reason", **args)
    assert preview["can_commit"] and len(_rows(journal)) == 11
    receipt = service.commit_booking(preview["token"])
    assert receipt["change_id"] == "T00001:2"
    assert receipt["readback_verified"]
    assert _service(journal).commit_booking(preview["token"])["change_id"] == receipt["change_id"]
    assert not service.preview_undo("T00001:1")["can_commit"]
    undo = service.preview_undo(receipt["change_id"])
    assert undo["can_commit"] and undo["after_row"] == preview["before_row"]
    assert service.commit_booking(undo["token"])["change_id"] == "T00001:3"
    versions = {item["version"]: item for item in service.list_changes()["changes"] if item["txn_ids"] == ["T00001"]}
    assert set(versions) == {1, 2, 3}
    assert versions[2]["reason"] == "Synthetic reason"
    assert versions[2]["removed"] is remove
    assert versions[1]["booking"] == versions[3]["booking"]
    assert "anfrage_id" not in repr(versions)
    assert service.list_changes(limit=1)["changes"] == [versions[3]]


def test_undo_refuses_oversell_and_stale_preview(journal, fake_backup):
    """AC2: a later sale blocks an undo, including a token issued before the sale."""
    service = _service(journal)
    correction = service.preview_correction(
        txn_id="T00001", changes={"units": "8", "amount_eur": "80"},
    )
    receipt = service.commit_booking(correction["token"])
    assert service.preview_undo("T00001:1")["errors"][0]["code"] == "newer_version"
    undo = service.preview_undo(receipt["change_id"])
    assert undo["can_commit"]
    sale = _single(service, kind="Verkauf", units="12", amount_eur="120")
    assert service.commit_booking(sale["token"])["written"]
    assert not service.preview_undo(receipt["change_id"])["can_commit"]
    assert service.preview_undo(receipt["change_id"])["errors"][0]["code"] == "negative_holding"
    with pytest.raises(ToolError, match="seit der Vorschau"):
        service.commit_booking(undo["token"])


@pytest.mark.parametrize("fields", [
    {"changes": {"verified_on": "2026-01-02"}},
    {"changes": {"units": "0"}},
    {"changes": {"date": "2027-01-01"}},
    {"changes": {"kind": "synthetic"}},
    {"remove": True, "changes": {"note": "conflict"}},
    {"remove": "yes"},
    {"remove": True, "reason": " "},
])
def test_invalid_revision_inputs(journal, fields):
    """Reject malformed or forbidden edits without issuing a token."""
    with pytest.raises(ToolError):
        _service(journal).preview_correction(txn_id="T00001", **fields)


def test_invalid_revision_note_is_not_reflected(journal):
    """Report a fixed input error without echoing the submitted text."""
    result = _service(journal).preview_correction(txn_id="T00001", changes={"note": "private\x00value"})
    assert not result["can_commit"]
    assert result["errors"][0]["code"] == "invalid_text"
    assert "private" not in repr(result)


@pytest.mark.parametrize(("day", "value"), [
    ("2026-01-07", "0"), ("2026-01-07", "-1"), ("2026-01-07", True),
    ("2026-01-07", "1e9999"), ("2026-01-07", "NaN"), ("2026-01-07", None),
    ("2026-02-30", "1"), ("2026-06-11", "1"),
])
def test_invalid_manual_price_inputs(journal, day, value):
    """AC4: reject unusable amounts and invalid or future quote dates."""
    with pytest.raises(ToolError):
        _service(journal).preview_manual_price(isin=ISIN, day=day, price_eur=value)
    with closing(open_journal(journal)) as db:
        assert JournalRepository(db).manual_prices(ISIN) == ()


def test_manual_price_receipt_survives_restart_and_stale_preview_fails(journal, fake_backup):
    """An acknowledged or retried token appends exactly one price on the intended day."""
    service = _service(journal)
    args = dict(isin=ISIN, day="2026-01-07", price_eur="17.25")
    preview = service.preview_manual_price(**args)
    stale = service.preview_manual_price(**dict(args, price_eur="19"))
    with closing(open_journal(journal)) as db:
        assert JournalRepository(db).manual_prices(ISIN) == ()
    receipt = service.commit_booking(preview["token"])
    assert receipt["price_eur"] == "17.25" and receipt["readback_verified"]
    replay = _service(journal).commit_booking(preview["token"])
    assert replay["status"] == "already_written" and replay["price_eur"] == receipt["price_eur"]
    with pytest.raises(ToolError, match="seit der Vorschau"):
        service.commit_booking(stale["token"])
    with closing(open_journal(journal)) as db:
        prices = JournalRepository(db).manual_prices(ISIN)
        assert [(price.day, price.price_eur, price.source) for price in prices] == [
            (date(2026, 1, 7), Decimal("17.25"), "hand"),
        ]
        assert db.execute("SELECT COUNT(*) FROM kurs_manuell").fetchone() == (1,)


def test_undo_refuses_one_leg_of_a_linked_transfer(journal, fake_backup):
    """Undoing the recorded inflow would leave half a transfer, which a correction already refuses."""
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        leg = dict(day=date(2026, 6, 3), isin=ISIN, quantity=Decimal(1))
        out = repo.add_booking(Booking(kind=TransactionKind.TRANSFER_OUT, **leg))
        repo.add_booking(Booking(kind=TransactionKind.TRANSFER_IN, reference=out.txn_id, **leg))
    service = _service(journal)
    for preview in (service.preview_undo("T00013:1"), service.preview_correction(txn_id="T00013", remove=True)):
        assert not preview["can_commit"]
        assert preview["errors"][0]["code"] == "linked_transfer_manual"
    assert not service.preview_undo("T00012:1")["can_commit"]


def test_correction_without_an_effective_change_is_refused(journal):
    """Repeating the stored values must not add a version to the history."""
    preview = _service(journal).preview_correction(txn_id="T00001", changes={"units": "1.0"})
    assert not preview["can_commit"]
    assert preview["errors"][0]["code"] == "no_change"


def test_correction_shows_the_default_fee_contained_in_a_derived_amount(journal):
    """Adding a price to a booking without price and fee derives the amount with the default fee."""
    preview = _service(journal).preview_correction(txn_id="T00001", changes={"price_eur": "10"})
    assert (preview["after_row"]["amount_eur"], preview["after_row"]["fee_eur"]) == ("11", "1")
