"""Tests for the opt-in read-only journal copy into three Sheet tabs (#695)."""

from __future__ import annotations

import json
import logging
import os
import re
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from portfolio_dashboard.backend import daily, store
from portfolio_dashboard.config import SourceConfig, SourceKind
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_db import sheet_copy
from portfolio_dashboard.journal_db.bookings import (
    Booking,
    JournalRepository,
    WatchlistEntry,
)
from portfolio_dashboard.journal_db.database import open_current_journal, open_journal
from portfolio_dashboard.journal_db.sheet_copy import (
    COPY_INSTRUMENTS_TAB,
    COPY_MARKER_PREFIX,
    COPY_NOT_UPDATED_MESSAGE,
    COPY_NOTICE_SUFFIX,
    COPY_TABS,
    COPY_TRANSACTIONS_TAB,
    COPY_WATCHLIST_TAB,
    SheetCopyConfig,
    SheetCopyError,
    SheetCopyWriter,
    run_sheet_copy,
    validate_copy_range,
)
from portfolio_dashboard.ledger import TransactionKind
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
)

SHEET_ID = "synthSheetCopyId1234567890"
ISIN_A = "DE0000000001"
ISIN_B = "US0000000002"
NAME_A = "Synthetik Alpha AG"
NAME_B = "Synthetik Beta Inc"
COPY_TIME = datetime(2027, 1, 2, 10, 15, 30, tzinfo=UTC)
_RANGE_RE = re.compile(r"^'([^']+)'!([A-Z]+)([1-9][0-9]*):([A-Z]+)([1-9][0-9]*)$")


def _col_index(letters: str) -> int:
    """Convert uppercase A1 column letters to a 1-based index."""
    result = 0
    for char in letters:
        result = result * 26 + (ord(char) - 64)
    return result


class _FakeResponse:
    """Minimal HTTP response matching the requests interface used by SheetCopyWriter."""

    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.closed = False

    def json(self, parse_float=None, parse_constant=None) -> dict[str, Any]:
        del parse_float, parse_constant
        return json.loads(json.dumps(self._payload))

    def close(self) -> None:
        self.closed = True


class FakeSheetsSession:
    """In-memory Google Sheets API fake that records every request and enforces RAW strings."""

    def __init__(
        self,
        tabs: dict[str, dict[tuple[int, int], dict[str, Any]]] | None = None,
        *,
        grid_rows: int = 50,
        grid_cols: int = 20,
        fail_on: str | None = None,
        fail_status: int = 503,
        extra_get_tab: str | None = None,
        corrupt_updated_range: str | None = None,
    ) -> None:
        self.tabs: dict[str, dict[tuple[int, int], dict[str, Any]]] = (
            {name: {} for name in COPY_TABS} if tabs is None else tabs
        )
        self.grid_rows = grid_rows
        self.grid_cols = grid_cols
        self.fail_on = fail_on
        self.fail_status = fail_status
        self.extra_get_tab = extra_get_tab
        self.corrupt_updated_range = corrupt_updated_range
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.closed = False

    def get(self, url: str, params=None, timeout=None, allow_redirects=None, verify=None) -> _FakeResponse:
        del params, timeout, allow_redirects, verify
        self.requests.append(("GET", url, None))
        if self.fail_on == "get":
            return _FakeResponse(self.fail_status, {"error": {"message": "synthetic"}})
        parsed = urlsplit(url)
        requested_ranges = [unquote(r) for r in parse_qs(parsed.query).get("ranges", [])]
        sheets = []
        for cell_range in requested_ranges:
            title = cell_range.strip("'")
            if title not in self.tabs:
                continue
            cells = self.tabs[title]
            row_data: list[dict[str, Any]] = []
            if cells:
                max_r = max(r for r, _ in cells)
                for r in range(1, max_r + 1):
                    row_cells = [c for rr, c in cells if rr == r]
                    if not row_cells:
                        row_data.append({"values": []})
                        continue
                    max_c = max(row_cells)
                    values = [
                        {"userEnteredValue": cells[(r, c)]} if (r, c) in cells else {}
                        for c in range(1, max_c + 1)
                    ]
                    row_data.append({"values": values})
            sheets.append({
                "properties": {
                    "title": title,
                    "gridProperties": {"rowCount": self.grid_rows, "columnCount": self.grid_cols},
                },
                "data": [{"startRow": 0, "startColumn": 0, "rowData": row_data}],
            })
        if self.extra_get_tab is not None:
            sheets.append({
                "properties": {
                    "title": self.extra_get_tab,
                    "gridProperties": {"rowCount": self.grid_rows, "columnCount": self.grid_cols},
                },
                "data": [{"startRow": 0, "startColumn": 0, "rowData": []}],
            })
        return _FakeResponse(200, {"sheets": sheets})

    def post(self, url: str, json=None, timeout=None, allow_redirects=None, verify=None) -> _FakeResponse:
        del timeout, allow_redirects, verify
        body = json or {}
        if url.endswith("/values:batchUpdate"):
            self.requests.append(("POST:batchUpdate", url, body))
            if self.fail_on == "update":
                return _FakeResponse(self.fail_status, {"error": {"message": "synthetic"}})
            if self.fail_on == "update_raise":
                raise RuntimeError(f"boom {SHEET_ID} {NAME_A}")
            value_mode = body.get("valueInputOption")
            responses = []
            for entry in body.get("data", []):
                cell_range = entry["range"]
                match = _RANGE_RE.fullmatch(cell_range)
                assert match is not None, f"unexpected update range: {cell_range}"
                title, c1, r1, _, _ = match.groups()
                start_col, start_row = _col_index(c1), int(r1)
                for r_off, row in enumerate(entry["values"]):
                    for c_off, value in enumerate(row):
                        if value == "":
                            # The API empties a cell that receives an empty string.
                            self.tabs[title].pop((start_row + r_off, start_col + c_off), None)
                            continue
                        if value_mode == "RAW":
                            uev = {"stringValue": value} if isinstance(value, str) else {"numberValue": value}
                        elif isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                            uev = {"formulaValue": value}
                        else:
                            uev = {"stringValue": str(value)}
                        self.tabs[title][(start_row + r_off, start_col + c_off)] = uev
                responses.append({"updatedRange": self.corrupt_updated_range or cell_range})
            return _FakeResponse(200, {"responses": responses})

        raise AssertionError(f"Unexpected POST url: {url}")

    def close(self) -> None:
        self.closed = True

    def row_texts(self, title: str, row_num: int) -> list[str]:
        """Return cell texts for one 1-based row, trimmed of trailing empty cells."""
        cells = self.tabs[title]
        cols = [c for r, c in cells if r == row_num]
        if not cols:
            return []
        result = [cells.get((row_num, c), {}).get("stringValue", "") for c in range(1, max(cols) + 1)]
        while result and result[-1] == "":
            result.pop()
        return result

    def assert_only_copy_tabs_touched(self) -> None:
        """Assert every recorded HTTP request addressed exclusively the three copy tabs."""
        assert self.requests, "expected at least one HTTP request"
        for method, url, body in self.requests:
            if method == "GET":
                ranges = [unquote(r) for r in parse_qs(urlsplit(url).query).get("ranges", [])]
                assert ranges
                for cell_range in ranges:
                    assert validate_copy_range(cell_range) in COPY_TABS
            elif method == "POST:batchUpdate":
                assert body is not None
                assert body["valueInputOption"] == "RAW"
                for entry in body["data"]:
                    assert validate_copy_range(entry["range"]) in COPY_TABS
            else:
                raise AssertionError(f"Unexpected request method: {method}")


def _make_journal(tmp_path: Path, *, active: bool = True) -> tuple[Path, Path, Path]:
    """Create a private journal database and separate fake credential file paths."""
    private_dir = tmp_path / "private"
    private_dir.mkdir(mode=0o700)
    db_path = private_dir / "journal.sqlite"
    writer_key = private_dir / "writer.json"
    reader_key = private_dir / "reader.json"
    writer_key.write_text('{"type":"service_account"}', encoding="utf-8")
    reader_key.write_text('{"type":"service_account"}', encoding="utf-8")
    os.chmod(writer_key, 0o600)
    os.chmod(reader_key, 0o600)

    with closing(open_journal(db_path, create=True)) as db, db:
        repo = JournalRepository(db)
        repo.add_instrument(InstrumentRecord(
            ISIN_A, NAME_A, InstrumentType.STOCK, 0,
            equity_form=EquityForm.SHARE, category="Tech",
            yahoo_symbol="SYA.DE", yahoo_venue="XETRA", currency="EUR",
            verified_on=date(2026, 1, 10),
        ))
        repo.add_instrument(InstrumentRecord(
            ISIN_B, NAME_B, InstrumentType.ETF, 0,
            share_class="Acc", category="Global",
            yahoo_symbol="SYB.DE", yahoo_venue="XETRA", currency="EUR",
        ))
        repo.add_watchlist_entry(WatchlistEntry(ISIN_B, note="Beobachten", provisional=True))
        repo.add_watchlist_entry(WatchlistEntry(ISIN_A, note="Alt", provisional=False))
        repo.set_watchlist_membership(WatchlistEntry(ISIN_A), enabled=False)
        if active:
            db.execute("INSERT INTO journal_aktiv (singleton, aktiv_seit) VALUES (1, '2026-12-01T00:00:00Z')")
    return db_path, writer_key, reader_key


def _env(writer_key: Path, reader_key: Path | None = None, **extra: str) -> dict[str, str]:
    """Build synthetic copy environment variables."""
    env = {
        "JOURNAL_SHEET_COPY_ENABLED": "1",
        "PORTFOLIO_SOURCE": "journal_db",
        "JOURNAL_WRITER_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_CREDENTIALS_FILE": str(writer_key),
    }
    if reader_key is not None:
        env["PORTFOLIO_SHEETS_CREDENTIALS_FILE"] = str(reader_key)
    env.update(extra)
    return env


def test_copy_contains_only_valid_bookings_and_replaces_old_rows(tmp_path: Path) -> None:
    """AC1: corrected booking T00011 (5 -> 6) yields one row with 6; fewer rows clear stale data."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    with closing(open_journal(db_path)) as db, db:
        repo = JournalRepository(db)
        # Seed T00001..T00010 so the next added booking is T00011.
        for idx in range(1, 11):
            repo.add_booking(Booking(
                date(2026, 11, idx), ISIN_A, TransactionKind.BUY, Decimal("1"),
                amount_eur=Decimal("10"),
            ))
        t11 = repo.add_booking(Booking(
            date(2026, 11, 11), ISIN_A, TransactionKind.BUY, Decimal("5"),
            amount_eur=Decimal("50"), note="initial",
        ))
        assert t11.txn_id == "T00011"
        repo.correct_booking(
            "T00011",
            Booking(
                date(2026, 11, 11), ISIN_A, TransactionKind.BUY, Decimal("6"),
                amount_eur=Decimal("60"), note="korrigiert",
            ),
            reason="Abrechnung",
        )
        # Removed booking must not appear in the copy.
        removed = repo.add_booking(Booking(
            date(2026, 11, 12), ISIN_A, TransactionKind.BUY, Decimal("2"),
            amount_eur=Decimal("20"),
        ))
        repo.remove_booking(removed.txn_id, reason="Doppelt")

    # Pre-populate a stale row far below the new copy (with our own marker in A1).
    stale_tabs = {
        COPY_TRANSACTIONS_TAB: {
            (1, 1): {"stringValue": f"{COPY_MARKER_PREFIX} – Stand: alt – {COPY_NOTICE_SUFFIX}"},
            (30, 1): {"stringValue": "T99999"},
            (4, 18): {"stringValue": "alte Spalte"},
        },
        COPY_INSTRUMENTS_TAB: {},
        COPY_WATCHLIST_TAB: {},
    }
    session = FakeSheetsSession(tabs=stale_tabs)
    outcome = run_sheet_copy(
        db_path,
        _env(writer_key, reader_key),
        clock=lambda: COPY_TIME,
        session_factory=lambda *a, **kw: session,
    )

    assert outcome.status == "updated"
    assert outcome.row_counts == {
        COPY_TRANSACTIONS_TAB: 11,
        COPY_INSTRUMENTS_TAB: 2,
        COPY_WATCHLIST_TAB: 1,
    }
    assert session.closed is True
    session.assert_only_copy_tabs_touched()

    # Row 1 carries timestamp and read-only warning on all three tabs.
    for tab in COPY_TABS:
        marker = session.row_texts(tab, 1)[0]
        assert marker.startswith(COPY_MARKER_PREFIX)
        assert "02.01.2027 11:15:30" in marker
        assert COPY_NOTICE_SUFFIX in marker

    # Headers match existing canonical definitions.
    assert session.row_texts(COPY_TRANSACTIONS_TAB, 2) == list(TRANSACTION_COLUMNS)
    assert session.row_texts(COPY_INSTRUMENTS_TAB, 2) == list(INSTRUMENT_COLUMNS)
    assert session.row_texts(COPY_WATCHLIST_TAB, 2) == ["isin", "name", "notiz", "vorlaeufig"]

    # T00011 appears exactly once with 6 shares; removed T00012 and stale T99999 are absent.
    txn_rows = [session.row_texts(COPY_TRANSACTIONS_TAB, r) for r in range(3, 40)]
    non_empty_txns = [row for row in txn_rows if row]
    assert len(non_empty_txns) == 11
    t11_rows = [row for row in non_empty_txns if row[0] == "T00011"]
    assert len(t11_rows) == 1
    assert t11_rows[0][4] == "6"
    assert t11_rows[0][8] == "60"
    assert t11_rows[0][11] == "korrigiert"
    assert not any(row[0] in ("T00012", "T99999") for row in non_empty_txns)
    assert max(row for row, _ in session.tabs[COPY_TRANSACTIONS_TAB]) == 13
    assert max(col for _, col in session.tabs[COPY_TRANSACTIONS_TAB]) == 12

    # Active watchlist excludes removed ISIN_A.
    wl_rows = [r for r in (session.row_texts(COPY_WATCHLIST_TAB, i) for i in range(3, 10)) if r]
    assert wl_rows == [[ISIN_B, NAME_B, "Beobachten", "Ja"]]


@pytest.mark.parametrize(
    "bad_range",
    [
        "'Transaktionen'",
        "'Transaktionen'!A1:L10",
        "'Instrumente'!A1:L10",
        "'Watchlist'!A1:K10",
        "'kopie transaktionen'!A1:L10",
        "'Kopie Transaktionen '!A1:L10",
        "'Kopie Transaktionen'!A1:L10,'Transaktionen'!A1:L10",
        "'Kopie Transaktionen'!L1:A10",
        "'Kopie Transaktionen'!A10:A1",
        "Kopie Watchlist\n!A1:D2",
        "",
        None,
    ],
)
def test_validate_copy_range_refuses_anything_outside_copy_tabs(bad_range: object) -> None:
    """AC2: any range outside the three copy tabs is rejected."""
    with pytest.raises(SheetCopyError, match="range_not_allowed"):
        validate_copy_range(bad_range)


def test_writer_refuses_tampered_config_and_unexpected_response_tabs() -> None:
    """AC2: changed config or unexpected tabs in API responses fail without writing."""
    valid_tables = {
        COPY_TRANSACTIONS_TAB: [["m", ""], ["txn_id", "datum"]],
        COPY_INSTRUMENTS_TAB: [["m", ""], ["isin", "name"]],
        COPY_WATCHLIST_TAB: [["m", ""], ["isin", "name"]],
    }
    session = FakeSheetsSession()
    bad_config = SheetCopyConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        tabs=("Transaktionen", COPY_INSTRUMENTS_TAB, COPY_WATCHLIST_TAB),
    )
    outcome = SheetCopyWriter(bad_config, session).write(valid_tables, copied_at=COPY_TIME)
    assert outcome.status == "not_updated"
    assert outcome.code == "range_not_allowed"
    assert outcome.message == COPY_NOT_UPDATED_MESSAGE
    assert session.requests == []

    # Extra key in tables mapping is also rejected before any HTTP request.
    tampered_tables = {**valid_tables, "Transaktionen": [["x"]]}
    outcome = SheetCopyWriter(
        SheetCopyConfig(enabled=True, spreadsheet_id=SHEET_ID), session
    ).write(tampered_tables, copied_at=COPY_TIME)
    assert outcome.status == "not_updated"
    assert outcome.code == "range_not_allowed"
    assert session.requests == []

    # Unexpected tab returned by Google Sheets GET aborts before batchUpdate.
    extra_tab_session = FakeSheetsSession(extra_get_tab="Transaktionen")
    outcome = SheetCopyWriter(
        SheetCopyConfig(enabled=True, spreadsheet_id=SHEET_ID), extra_tab_session
    ).write(valid_tables, copied_at=COPY_TIME)
    assert outcome.status == "not_updated"
    assert outcome.code == "range_not_allowed"
    assert [m for m, _, _ in extra_tab_session.requests] == ["GET"]

    # Missing tab aborts before any write.
    missing_tab_session = FakeSheetsSession(tabs={COPY_TRANSACTIONS_TAB: {}, COPY_INSTRUMENTS_TAB: {}})
    outcome = SheetCopyWriter(
        SheetCopyConfig(enabled=True, spreadsheet_id=SHEET_ID), missing_tab_session
    ).write(valid_tables, copied_at=COPY_TIME)
    assert outcome.status == "not_updated"
    assert outcome.code == "missing_tab"
    assert [m for m, _, _ in missing_tab_session.requests] == ["GET"]


@pytest.mark.parametrize(
    ("tab_name", "foreign_cells"),
    [
        (COPY_TRANSACTIONS_TAB, {(1, 1): {"stringValue": "Eigene Notiz"}}),
        (COPY_TRANSACTIONS_TAB, {(1, 1): {"formulaValue": f'="{COPY_MARKER_PREFIX}"'}}),
        (COPY_INSTRUMENTS_TAB, {(2, 1): {"stringValue": "Fremde Daten"}}),
        (COPY_WATCHLIST_TAB, {(1, 2): {"stringValue": "Neben A1"}}),
        (COPY_WATCHLIST_TAB, {(1, 1): {"numberValue": 0}}),
        (COPY_WATCHLIST_TAB, {(1, 1): {"boolValue": False}}),
    ],
)
def test_foreign_content_is_never_touched(
    tmp_path: Path, tab_name: str, foreign_cells: dict[tuple[int, int], dict[str, Any]],
) -> None:
    """AC3: tabs with foreign content are untouched and status says 'Kopie nicht aktualisiert'."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    tabs = {name: {} for name in COPY_TABS}
    tabs[tab_name] = dict(foreign_cells)
    session = FakeSheetsSession(tabs=tabs)

    outcome = run_sheet_copy(
        db_path,
        _env(writer_key, reader_key),
        clock=lambda: COPY_TIME,
        session_factory=lambda *a, **kw: session,
    )

    assert outcome.status == "not_updated"
    assert outcome.code == "foreign_content"
    assert outcome.message == COPY_NOT_UPDATED_MESSAGE
    assert [method for method, _, _ in session.requests] == ["GET"]
    assert session.tabs[tab_name] == foreign_cells


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@"])
def test_formula_prefixes_arrive_as_literal_text(tmp_path: Path, prefix: str) -> None:
    """AC4: texts starting with =, +, - or @ are stored as stringValue, never formulaValue."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    payload_text = f"{prefix}SUM(A1:A2)"
    with closing(open_journal(db_path)) as db, db:
        repo = JournalRepository(db)
        repo.add_booking(Booking(
            date(2026, 11, 20), ISIN_A, TransactionKind.BUY, Decimal("1"),
            amount_eur=Decimal("10"), note=payload_text,
        ))
        repo.add_instrument(InstrumentRecord(
            "FR0000000003", f"{prefix}Name", InstrumentType.STOCK, 0,
            equity_form=EquityForm.SHARE,
        ))
        repo.add_watchlist_entry(WatchlistEntry("FR0000000003", note=payload_text, provisional=True))

    session = FakeSheetsSession()
    outcome = run_sheet_copy(
        db_path,
        _env(writer_key, reader_key),
        clock=lambda: COPY_TIME,
        session_factory=lambda *a, **kw: session,
    )

    assert outcome.status == "updated"
    session.assert_only_copy_tabs_touched()
    for tab in COPY_TABS:
        for cell in session.tabs[tab].values():
            assert "formulaValue" not in cell
    assert session.tabs[COPY_TRANSACTIONS_TAB][(3, 12)] == {"stringValue": payload_text}
    assert session.tabs[COPY_INSTRUMENTS_TAB][(4, 2)] == {"stringValue": f"{prefix}Name"}
    assert session.tabs[COPY_WATCHLIST_TAB][(3, 3)] == {"stringValue": payload_text}


def test_failed_copy_keeps_booking_and_next_run_repairs_it(tmp_path: Path) -> None:
    """AC5: failed copy keeps the booking stored, MCP reports pending, next run repairs copy."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    # Both sessions see the same Sheet, which still holds an earlier copy.
    tabs = {name: {} for name in COPY_TABS}
    assert run_sheet_copy(
        db_path, _env(writer_key, reader_key), clock=lambda: COPY_TIME,
        session_factory=lambda *a, **kw: FakeSheetsSession(tabs=tabs),
    ).status == "updated"
    earlier = {name: dict(cells) for name, cells in tabs.items()}
    failing_session = FakeSheetsSession(tabs=tabs, fail_on="update", fail_status=503)
    working_session = FakeSheetsSession(tabs=tabs)
    sessions = iter([failing_session, working_session])

    def copy_runner():
        return run_sheet_copy(
            db_path,
            _env(writer_key, reader_key),
            clock=lambda: COPY_TIME,
            session_factory=lambda *a, **kw: next(sessions),
        )

    service = DatabaseBookingService(
        db_path,
        source=SourceKind.JOURNAL_DB,
        writes_enabled=True,
        sheet_copy_runner=copy_runner,
        clock=lambda: COPY_TIME,
    )

    preview = service.preview_booking(
        booking_date="2026-11-25",
        isin=ISIN_A,
        kind="Kauf",
        units="3",
        amount_eur="300",
    )
    assert preview["can_commit"] is True
    first = service.commit_booking(preview["token"])
    assert first["written"] is True
    assert first["readback_verified"] is True
    assert first["sheet_copy"]["status"] == "pending"
    assert COPY_NOT_UPDATED_MESSAGE in first["sheet_copy"]["message"]
    # The failed write leaves the earlier copy readable instead of blank tabs.
    assert tabs == earlier

    # Booking is permanently stored in SQLite despite the failed copy.
    with closing(open_current_journal(db_path, read_only=True)) as db:
        assert [v.txn_id for v in JournalRepository(db).valid_bookings()] == ["T00001"]

    # Next booking run repairs the copy with both bookings present.
    preview2 = service.preview_booking(
        booking_date="2026-11-26",
        isin=ISIN_A,
        kind="Kauf",
        units="2",
        amount_eur="200",
    )
    second = service.commit_booking(preview2["token"])
    assert second["written"] is True
    assert second["sheet_copy"]["status"] == "updated"
    working_session.assert_only_copy_tabs_touched()
    assert [
        working_session.row_texts(COPY_TRANSACTIONS_TAB, r)[0]
        for r in (3, 4)
    ] == ["T00001", "T00002"]


def test_booking_service_handles_copy_exception_and_skips_manual_price(tmp_path: Path) -> None:
    """AC5: raised exception marks copy pending; manual prices do not trigger a copy."""
    db_path, _, _ = _make_journal(tmp_path)
    calls: list[int] = []

    def boom():
        calls.append(1)
        raise RuntimeError(f"boom {SHEET_ID} {NAME_A}")

    service = DatabaseBookingService(
        db_path,
        source=SourceKind.JOURNAL_DB,
        writes_enabled=True,
        sheet_copy_runner=boom,
        clock=lambda: COPY_TIME,
    )
    preview = service.preview_booking(
        booking_date="2026-11-25", isin=ISIN_A, kind="Kauf", units="1", amount_eur="10",
    )
    result = service.commit_booking(preview["token"])
    assert result["written"] is True
    assert result["sheet_copy"]["status"] == "pending"
    assert COPY_NOT_UPDATED_MESSAGE in result["sheet_copy"]["message"]
    assert len(calls) == 1

    price_preview = service.preview_manual_price(isin=ISIN_A, day="2026-11-25", price_eur="12.50")
    price_result = service.commit_booking(price_preview["token"])
    assert price_result["written"] is True
    assert "sheet_copy" not in price_result
    assert len(calls) == 1

    # A receipt replayed after a restart marks the copy unknown, but only where one was due.
    restarted = DatabaseBookingService(
        db_path, source=SourceKind.JOURNAL_DB, writes_enabled=True,
        sheet_copy_runner=boom, clock=lambda: COPY_TIME,
    )
    assert restarted.commit_booking(preview["token"])["sheet_copy"]["status"] == "unknown"
    assert "sheet_copy" not in restarted.commit_booking(price_preview["token"])
    assert len(calls) == 1


def test_concurrent_copy_cannot_overwrite_a_newer_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second copy waits for the running one, so an older snapshot never lands last."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    monkeypatch.setattr(sheet_copy, "_LOCK_WAIT_SECONDS", 0)
    inner_session = FakeSheetsSession()
    inner: list[sheet_copy.CopyOutcome] = []

    def copy(session: FakeSheetsSession) -> sheet_copy.CopyOutcome:
        return run_sheet_copy(
            db_path, _env(writer_key, reader_key), clock=lambda: COPY_TIME,
            session_factory=lambda *a, **kw: session,
        )

    class OverlappingSession(FakeSheetsSession):
        """Starts another copy while this one has read the journal but not written yet."""

        def get(self, url: str, **kwargs: Any) -> _FakeResponse:
            inner.append(copy(inner_session))
            return super().get(url, **kwargs)

    assert copy(OverlappingSession()).status == "updated"
    assert [(o.status, o.code) for o in inner] == [("pending", "copy_busy")]
    assert inner_session.requests == []
    # The lock is free again afterwards.
    assert copy(inner_session).status == "updated"


def test_activation_and_credential_boundaries(tmp_path: Path) -> None:
    """Copy refuses inactive DB, wrong source, reused reader key, mismatched ID or missing key."""
    db_path, writer_key, reader_key = _make_journal(tmp_path, active=True)
    inactive_dir = tmp_path / "inactive"
    inactive_dir.mkdir(mode=0o700)
    inactive_db = inactive_dir / "journal.sqlite"
    with closing(open_journal(inactive_db, create=True)) as db, db:
        JournalRepository(db).add_instrument(InstrumentRecord(ISIN_A, NAME_A, InstrumentType.STOCK, 0))

    called = False

    def factory(*a, **kw):
        nonlocal called
        called = True
        return FakeSheetsSession()

    # Disabled by default.
    assert run_sheet_copy(db_path, {}, session_factory=factory).status == "skipped"
    # Refused when source is google_sheets.
    assert run_sheet_copy(
        db_path, _env(writer_key, reader_key, PORTFOLIO_SOURCE="google_sheets"), session_factory=factory
    ).code == "source_not_journal_db"
    # Refused when journal_aktiv marker is absent.
    assert run_sheet_copy(
        inactive_db, _env(writer_key, reader_key), session_factory=factory
    ).code == "journal_not_active"
    # Refused when writer key reuses reader key.
    assert run_sheet_copy(
        db_path, _env(reader_key, reader_key), session_factory=factory
    ).code == "copy_misconfigured"
    # Refused when writer sheet ID conflicts with PORTFOLIO_SHEET_ID.
    assert run_sheet_copy(
        db_path, _env(writer_key, reader_key, PORTFOLIO_SHEET_ID="otherSheetId123"), session_factory=factory
    ).code == "copy_misconfigured"
    # Refused when writer key is missing.
    assert run_sheet_copy(
        db_path, _env(writer_key, reader_key, JOURNAL_WRITER_CREDENTIALS_FILE=""), session_factory=factory
    ).code == "copy_misconfigured"
    assert called is False

    # snapshot_copy_environ drops unrelated secrets.
    snap = sheet_copy.snapshot_copy_environ({
        **_env(writer_key, reader_key),
        "MCP_TOKEN": "secret-token",
        "TELEGRAM_BOT_TOKEN": "secret-telegram",
    })
    assert "MCP_TOKEN" not in snap
    assert "TELEGRAM_BOT_TOKEN" not in snap
    assert mcp_main._build_sheet_copy_runner({}, db_path) is None
    assert mcp_main._build_sheet_copy_runner(
        _env(writer_key, reader_key, JOURNAL_DB_FILE=str(db_path)), db_path
    ) is not None


def test_response_range_checks_and_tab_size_guard(tmp_path: Path) -> None:
    """Corrupt updatedRange and undersized tabs fail safely without leaks."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)

    bad_update = FakeSheetsSession(corrupt_updated_range="'Transaktionen'!A1:L10")
    res = run_sheet_copy(
        db_path, _env(writer_key, reader_key), clock=lambda: COPY_TIME, session_factory=lambda *a, **kw: bad_update
    )
    assert res.status == "pending"
    assert res.code == "sheet_invalid_response"

    too_small = FakeSheetsSession(grid_rows=2, grid_cols=2)
    res = run_sheet_copy(
        db_path, _env(writer_key, reader_key), clock=lambda: COPY_TIME, session_factory=lambda *a, **kw: too_small
    )
    assert res.status == "not_updated"
    assert res.code == "tab_too_small"
    assert [m for m, _, _ in too_small.requests] == ["GET"]


def test_daily_run_calls_sheet_copy_without_failing_or_leaking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Nightly hook runs after publish, never changes run status, and logs only safe codes."""
    db_path, writer_key, reader_key = _make_journal(tmp_path)
    master_db = tmp_path / "master.sqlite"
    order: list[str] = []
    settings = SimpleNamespace(
        app_config=SimpleNamespace(
            source=SourceConfig(SourceKind.JOURNAL_DB, journal_db_file=str(db_path)),
        )
    )
    for key, value in _env(writer_key, reader_key, JOURNAL_DB_FILE=str(db_path)).items():
        monkeypatch.setenv(key, value)

    def fake_publish(_db, _path, _day):
        order.append("publish")

    def failing_copy(*_args, **_kwargs):
        order.append("copy")
        raise RuntimeError(f"boom {SHEET_ID} {NAME_A} {ISIN_A} {db_path}")

    monkeypatch.setattr(daily, "run_sheet_copy", failing_copy)
    with closing(store.open_store(master_db)) as db, caplog.at_level(logging.WARNING):
        result = daily.run_steps(
            db, master_db, daily.new_run("daily", COPY_TIME), (),
            settings_loader=lambda: settings, clock=lambda: COPY_TIME, publish=fake_publish,
        )
        stored = [tuple(row) for row in db.execute("SELECT status, error FROM runs")]

    assert result.status == "ok"
    assert stored == [("ok", None)]
    assert order == ["publish", "copy"]
    for secret in (SHEET_ID, NAME_A, ISIN_A, str(db_path)):
        assert secret not in caplog.text
