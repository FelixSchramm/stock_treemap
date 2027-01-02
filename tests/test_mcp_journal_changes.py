"""Exercise both selected journal destinations using private synthetic fixtures."""

from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from test_journal_db_booking_service import ISIN, NOW
from test_journal_db_booking_service import fake_backup as fake_backup
from test_journal_db_booking_service import journal as journal
from test_mcp_correction_tools import (
    BASE_URL,
    ISIN_A,
    _call_tool,
    _list_tools,
    _make_full_service,
    _settings,
)
from test_mcp_watchlist_tools import ISIN_EXISTING_WL
from test_mcp_watchlist_tools import _make_service as _make_sheet_watchlist

from portfolio_dashboard import journal_db_watchlist, watchlist_sync
from portfolio_dashboard.journal_db import open_journal
from portfolio_dashboard.journal_db.bookings import JournalRepository, WatchlistEntry
from portfolio_dashboard.journal_writer import JournalWriteStatus
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server import journal_db_booking
from portfolio_dashboard.mcp_server.server import create_mcp_app
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_identity import WatchlistCandidate
from portfolio_dashboard.watchlist_writer import (
    MembershipWriteRequest,
    MembershipWriteStatus,
    WatchlistWriteGrant,
)

LISTING = {"isin": ISIN, "symbol": "SYN", "venue": "NYQ", "currency": "USD"}


def _call(client, name, **args):
    """Call the authenticated MCP endpoint and return its structured result."""
    error, payload = _call_tool(client, name, args)
    assert not error, payload
    return payload


@pytest.mark.parametrize("source", ["journal_db", "google_sheets"])
def test_selected_destination_for_each_tool(journal, fake_backup, tmp_path, monkeypatch, source):
    """AC1/AC3/AC5: confirmed changes go only to the backend selected for MCP."""
    env = {"PORTFOLIO_SOURCE": source, "JOURNAL_WRITES_ENABLED": "1"}
    unexpected = Mock(side_effect=AssertionError("Unselected backend accessed"))
    if source == "journal_db":
        monkeypatch.setattr(mcp_main, "build_writer_session", unexpected)
        env["JOURNAL_DB_FILE"] = str(journal)
        booking = mcp_main._build_booking_service(env, None)
        watchlist = mcp_main._build_watchlist_change_service(env)
        with closing(open_journal(journal)) as db, db:
            repo = JournalRepository(db)
            instrument = replace(
                repo.instruments()[0], yahoo_symbol="SYN", yahoo_venue="NYQ", currency="USD",
            )
            repo.add_instrument(instrument, update_existing=True)
            repo.add_watchlist_entry(WatchlistEntry(ISIN, note="Synthetic note", provisional=True))
        target = ISIN
    else:
        monkeypatch.setattr(journal_db_booking, "open_current_journal", unexpected)
        monkeypatch.setattr(journal_db_watchlist, "open_current_journal", unexpected)
        booking, booking_session, _, _ = _make_full_service(tmp_path)
        watchlist, watchlist_session, _ = _make_sheet_watchlist(tmp_path)
        target = ISIN_EXISTING_WL
        assert type(booking).__name__ == "BookingService"

    app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), booking_service=booking, watchlist_change_service=watchlist,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        tools = _list_tools(client)
        assert ("preview_manual_price" in tools) is (source == "journal_db")
        trade = {
            "isin": ISIN if source == "journal_db" else ISIN_A,
            "date": "2026-06-03", "kind": "Kauf", "units": "2", "amount_eur": "18", "broker_ref": "extra",
        }
        assert _call(client, "preview_booking", **trade)["can_commit"]
        assert _call(client, "preview_bookings", rows=[trade])["can_commit"]
        edited = _call(client, "preview_correction", txn_id="T00001", changes={"note": "Synthetic"})
        assert edited["can_commit"]
        committed = _call(client, "commit_booking", token=edited["token"])
        assert committed["written"]
        listed = _call(client, "list_changes")
        undo = _call(client, "preview_undo", change_id=listed["changes"][0]["change_id"])
        assert undo["can_commit"]
        assert _call(client, "commit_booking", token=undo["token"])["written"]
        remove = _call(client, "preview_watchlist_change", action="remove", isin=target)
        assert remove["can_commit"]
        if source == "journal_db":
            assert remove["in_portfolio"]
        assert _call(client, "commit_watchlist_change", token=remove["token"])["written"]
        if source == "journal_db":
            add = _call(client, "preview_watchlist_change", action="add", **LISTING)
            assert add["can_commit"] and add["in_portfolio"]
            assert _call(client, "commit_watchlist_change", token=add["token"])["written"]
            assert _call_tool(client, "preview_manual_price", {"isin": ISIN, "day": "2026-01-07", "price_eur": True})[0]
            price = _call(client, "preview_manual_price", isin=ISIN, day="2026-01-07", price_eur="17")
            assert _call(client, "commit_booking", token=price["token"])["written"]
    unexpected.assert_not_called()
    if source == "journal_db":
        with closing(open_journal(journal)) as db:
            repo = JournalRepository(db)
            assert repo.instruments() == (instrument,)
            assert repo.watchlist_entries() == (WatchlistEntry(ISIN, note="Synthetic note", provisional=True),)
            history = repo.history("T00001")
            assert [entry.version for entry in history] == [1, 2, 3]
            assert history[0].booking == replace(history[2].booking, anfrage_id=None)
    else:
        assert sum(req["method"] == "POST" for req in booking_session.requests) == 2
        assert sum(req["method"] == "POST" for req in watchlist_session.requests) == 1
        assert not fake_backup.called


@pytest.mark.parametrize("source", ["journal_db", "google_sheets"])
def test_writes_unset_hides_commits_and_disables_previews(journal, monkeypatch, source):
    """AC6: no journal commit can execute and no preview issues a token with writes off."""
    env = {"PORTFOLIO_SOURCE": source, "JOURNAL_DB_FILE": str(journal)}
    unexpected = Mock(side_effect=AssertionError("Writing setup must stay off"))
    monkeypatch.setattr(mcp_main, "build_writer_session", unexpected)
    monkeypatch.setattr(journal_db_booking, "open_current_journal", unexpected)
    monkeypatch.setattr(journal_db_watchlist, "open_current_journal", unexpected)
    app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(),
        booking_service=mcp_main._build_booking_service(env, None),
        watchlist_change_service=mcp_main._build_watchlist_change_service(env),
    )
    with TestClient(app, base_url=BASE_URL) as client:
        assert not {"commit_booking", "commit_watchlist_change", "preview_manual_price"} & _list_tools(client).keys()
        for name, args in (
            ("preview_correction", {"txn_id": "T00001", "remove": True}),
            ("preview_undo", {"change_id": "T00001:1"}),
            ("list_changes", {}),
            ("preview_watchlist_change", {"action": "remove", "isin": ISIN}),
        ):
            assert not _call(client, name, **args)["enabled"]
        for name in ("commit_booking", "commit_watchlist_change"):
            assert _call_tool(client, name, {"token": "x" * 43})[0]
    unexpected.assert_not_called()


def test_sheet_writers_check_marker_at_send_time(journal, tmp_path):
    """Both Sheet transports refuse writes while the configured journal is active."""
    booking, bs, _, _ = _make_full_service(tmp_path)
    watchlist, ws, _ = _make_sheet_watchlist(tmp_path)
    booking._writer._journal_db_path = journal
    watchlist._writer._journal_db_path = journal
    assert booking._writer._post_batch_update([]) == (False, JournalWriteStatus.REFUSED, "journal_db_write_guard")
    assert booking._writer._post_spreadsheet_batch_update([]) == (
        False, JournalWriteStatus.REFUSED, "journal_db_write_guard",
    )
    assert watchlist._writer.post_values_batch_update([]) == (
        False, MembershipWriteStatus.REFUSED, "journal_db_write_guard",
    )
    assert bs.requests == ws.requests == []
    with closing(open_journal(journal)) as db, db:
        db.execute("DELETE FROM journal_aktiv")
    correction = booking.preview_correction(txn_id="T00001", changes={"note": "Synthetic"})
    assert booking.commit_booking(correction["token"])["written"]
    remove = watchlist.preview_watchlist_change(action="remove", isin=ISIN_EXISTING_WL)
    assert watchlist.commit_watchlist_change(remove["token"])["written"]
    assert sum(req["method"] == "POST" for req in bs.requests) == 1
    assert sum(req["method"] == "POST" for req in ws.requests) == 1


def test_every_sheet_writer_gets_the_configured_journal(journal, tmp_path, monkeypatch):
    """AC5: MCP and the report sync hand JOURNAL_DB_FILE to their Sheet writers, so the marker stops them."""
    session = Mock()
    monkeypatch.setattr(mcp_main, "build_writer_session", lambda *args, **kwargs: session)
    monkeypatch.setattr(watchlist_sync, "build_writer_session", lambda *args, **kwargs: session)
    reader_key, writer_key = tmp_path / "reader.json", tmp_path / "writer.json"
    reader_key.write_text("{}", encoding="utf-8")
    writer_key.write_text("{}", encoding="utf-8")
    env = {
        "JOURNAL_DB_FILE": str(journal), "JOURNAL_WRITES_ENABLED": "1", "REPORTS_ENABLED": "1",
        "REPORTS_WRITER_ENABLED": "1", "WATCHLIST_WRITER_ENABLED": "1", "REPORTS_DIR": str(tmp_path / "reports"),
        "JOURNAL_CHANGE_LOG_DIR": str(tmp_path / "log"), "PORTFOLIO_SHEET_ID": "synthetic-workbook",
        "WATCHLIST_WRITER_SHEET_ID": "synthetic-workbook", "PORTFOLIO_WATCHLIST_RANGE": "'Watchlist'!A1:K50",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_key), "WATCHLIST_WRITER_CREDENTIALS_FILE": str(writer_key),
        "REPORTS_OIDC_ISSUER": "https://synthetic.example.invalid", "REPORTS_OIDC_OWNER_SUBJECT": "synthetic",
    }
    writers = (
        mcp_main._build_booking_service(env, Mock())._writer,
        mcp_main._build_watchlist_change_service(env)._writer,
        watchlist_sync.load_watchlist_sync_runtime(env)[1],
    )
    for writer in writers:
        assert writer._post_batch_update([])[2] == "journal_db_write_guard"
    session.post.assert_not_called()


def test_database_watchlist_sync_checks_owner_grant_before_opening_journal(journal, fake_backup, tmp_path, monkeypatch):
    """AC5: the report-driven runtime uses the configured DB and retains its grant boundary."""
    env = {
        "REPORTS_ENABLED": "1", "REPORTS_WRITER_ENABLED": "1", "WATCHLIST_WRITER_ENABLED": "1",
        "PORTFOLIO_SOURCE": "journal_db", "JOURNAL_WRITES_ENABLED": "1",
        "JOURNAL_DB_FILE": str(journal), "REPORTS_DIR": str(tmp_path / "reports"),
        "REPORTS_OIDC_ISSUER": "https://synthetic.example.invalid", "REPORTS_OIDC_OWNER_SUBJECT": "synthetic",
    }
    sheet_session = Mock(side_effect=AssertionError("Sheet credentials must not be used by journal_db"))
    monkeypatch.setattr(watchlist_sync, "build_writer_session", sheet_session)
    _, writer, config, _ = watchlist_sync.load_watchlist_sync_runtime(env)
    with closing(open_journal(journal)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(replace(
            repo.instruments()[0], yahoo_symbol="SYN", yahoo_venue="NYQ", currency="USD",
        ), update_existing=True)
    opened = Mock(wraps=journal_db_watchlist.open_current_journal)
    monkeypatch.setattr(journal_db_watchlist, "open_current_journal", opened)
    request = MembershipWriteRequest("a" * 32, "b" * 32, WatchlistCandidate(**LISTING))
    grant = WatchlistWriteGrant(config.expected_owner_ref, config.spreadsheet_id, request.intent_id, request.report_id, NOW)
    assert writer.ensure_membership(request, grant=replace(grant, owner_ref="f" * 64)).reason == "owner_mismatch"
    assert writer.ensure_membership(request).reason == "missing_grant"
    opened.assert_not_called()
    assert writer.inspect_membership(request, grant=grant).reason == "ready"
    assert writer.ensure_membership(request, grant=grant).status is MembershipWriteStatus.WRITTEN
    assert writer.ensure_membership(request, grant=grant).status is MembershipWriteStatus.ALREADY_PRESENT
    with closing(open_journal(journal)) as db, db:
        assert JournalRepository(db).watchlist_entries()[0].isin == ISIN
        db.execute("DELETE FROM journal_aktiv")
    assert writer.ensure_membership(request, grant=grant).reason == "journal_db_unavailable"
    env.pop("JOURNAL_WRITES_ENABLED")
    assert watchlist_sync.load_watchlist_sync_runtime(env) is None
    sheet_session.assert_not_called()


@pytest.mark.parametrize("with_isin", [False, True])
def test_watchlist_can_create_and_readd_unverified_instrument(journal, fake_backup, with_isin):
    """Reuse the original record and require the proper approval for new identified instruments."""
    env = {"PORTFOLIO_SOURCE": "journal_db", "JOURNAL_DB_FILE": str(journal), "JOURNAL_WRITES_ENABLED": "1"}
    service = mcp_main._build_watchlist_change_service(env)
    candidate = {
        "symbol": "OTHER", "venue": "NYQ", "currency": "USD",
        "name": "Synthetic different company", "category": "Synthetic", "equity_form": "share",
    }
    if with_isin:
        candidate["isin"] = "XX0000000002"
    assert not service.preview_watchlist_change(action="add", **candidate)["can_commit"]
    candidate["instrument_type"] = "Aktie"
    if with_isin:
        assert service.preview_watchlist_change(action="add", **candidate)["reason"] == "instrument_write_not_permitted"
        service = mcp_main._build_watchlist_change_service(dict(env, WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS="1"))
    add = service.preview_watchlist_change(action="add", **candidate)
    assert add["can_commit"]
    isin = service.commit_watchlist_change(add["token"])["isin"]
    assert isin == (candidate["isin"] if with_isin else "X-00001")
    assert service.preview_watchlist_change(action="add", **candidate)["status"] == "already_present"
    assert not service.preview_watchlist_change(action="remove", isin=isin, symbol="DIFFERENT")["can_commit"]
    removal = service.preview_watchlist_change(action="remove", isin=isin)
    stale = service.preview_watchlist_change(action="remove", isin=isin)
    assert service.commit_watchlist_change(removal["token"])["written"]
    readd = service.preview_watchlist_change(action="add", **candidate)
    assert service.commit_watchlist_change(readd["token"])["written"]
    with pytest.raises(ToolError, match="seit der Vorschau"):
        service.commit_watchlist_change(stale["token"])
    with closing(open_journal(journal)) as db:
        repo = JournalRepository(db)
        assert repo.watchlist_entries()[0].isin == isin
        match, = [item for item in repo.instruments() if item.isin == isin]
        assert match.verified_on is None
        if not with_isin:
            assert match.yahoo_symbol is None
            assert repo.watchlist_candidate_listings()[isin] == ("OTHER", "NYQ", "USD")
