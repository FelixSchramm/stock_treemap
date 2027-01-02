"""Frozen export and import checks using only synthetic rows and disposable SQLite."""

import json
import logging
import shutil
import sqlite3
from contextlib import closing
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

import pytest

from portfolio_dashboard.journal_db import __main__ as cli
from portfolio_dashboard.journal_db import database, open_journal, sheet_import
from portfolio_dashboard.journal_db.bookings import JournalRepository, WatchlistEntry
from portfolio_dashboard.journal_db.frozen import load_export
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    LEVERAGE_RANGE,
    PRICE_COLUMNS,
    TABLE_RANGES,
    TRANSACTION_COLUMNS,
)
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS

ISIN = "XX0000000001"
OTHER = "XX0000000002"
NAME = "Synthetic private instrument"
NOTE = "  Synthetic private note  "
SHEET_ID = "synthetic_private_sheet_id"
WATCHLIST = "'Synthetic Watchlist'!A4:F12"


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """Provide an isolated journal path through the CLI environment."""
    for setting in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.delenv("JOURNAL_BACKUP_KEY_FILE", raising=False)
    path = tmp_path / "journal" / "journal.db"
    monkeypatch.setenv("JOURNAL_DB_FILE", str(path))
    return path


@pytest.fixture
def empty_journal(journal):
    """Initialize an empty journal with the shipped schema."""
    with closing(open_journal(journal, create=True)):
        pass
    return journal


@pytest.fixture
def frozen():
    """Build raw rows with gaps, a reordered booking header and synthetic side tables."""
    booking_header = ["notiz", *TRANSACTION_COLUMNS[:-1]]
    first = [NOTE, "T00002", "2026-01-02", ISIN, "Kauf", 3, 10, "0,125", "", "30,125", "", "ref-a"]
    second = ["", "T00009", "2026-01-03", ISIN, "Kauf", 1, 23, "", "", 23, "", "ref-b"]
    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                [ISIN, NAME, "Aktie", "share"],
                [OTHER, "Synthetic derivative", "Derivat"],
            ],
            "transaktionen": [booking_header, first, [], [], [], [], second],
            "kurse_manuell": [list(PRICE_COLUMNS), [ISIN, 46025, "17,5"], [ISIN, 46025, "17,25"]],
            "derivate": [list(LEVERAGE_COLUMNS), [OTHER, "Short", "3,5", 110, "0,9", 5, 95, "1,1"]],
            "watchlist": [[*BASIC_HEADERS, "ISIN", "notiz"], [NAME, 10, "", "", ISIN, NOTE]],
        },
    }


def _run(tmp_path, capsys, frozen, *flags, expected=0):
    """Write a synthetic input and invoke the normal CLI command."""
    source = tmp_path / "input.json"
    source.write_text(json.dumps(frozen), encoding="utf-8")
    assert cli.main(["import", str(source), *flags]) == expected
    output = capsys.readouterr()
    assert output.err == ""
    return json.loads(output.out)


def test_dry_run_apply_and_replay(empty_journal, tmp_path, capsys, frozen):
    """AC1/AC2: preview preserves database bytes, apply preserves all IDs, and replay is a no-op."""
    before = empty_journal.read_bytes()
    preview = _run(tmp_path, capsys, frozen)
    assert preview["new"] == 7
    assert empty_journal.read_bytes() == before
    assert _run(tmp_path, capsys, frozen, "--apply") == {**preview, "backup": "backup_key_missing"}
    with closing(open_journal(empty_journal)) as db:
        repo = JournalRepository(db)
        assert [version.txn_id for version in repo.valid_bookings()] == ["T00002", "T00009"]
        first = repo.history("T00002")[0].booking
        assert first.note == NOTE and first.fee_eur == Decimal("0.125")
        assert repo.watchlist_entries()[0].note == NOTE
        assert repo.watchlist_entries()[0].provisional
        assert repo.derivative(OTHER).fx_at_purchase == Decimal("0.9")
        assert repo.manual_prices(ISIN)[0].price_eur == Decimal("17.25")
        assert repo.manual_prices(ISIN)[0].source == "import"
    applied = empty_journal.read_bytes()
    replay = _run(tmp_path, capsys, frozen, "--apply")
    assert (replay["new"], replay["changed"], replay["unchanged"]) == (0, 0, 7)
    assert empty_journal.read_bytes() == applied


def test_active_journal_refuses_apply_but_allows_dry_run(empty_journal, tmp_path, capsys, frozen):
    """AC7: activating the database fences all import rows inside the writer transaction."""
    _run(tmp_path, capsys, frozen, "--apply")
    with closing(open_journal(empty_journal)) as db, db:
        db.execute("INSERT INTO journal_aktiv VALUES (1, '2026-01-05T00:00:00Z')")
    frozen["tables"]["transaktionen"][1][5] = 4
    before = empty_journal.read_bytes()
    assert _run(tmp_path, capsys, frozen)["changed"] == 1
    result = _run(tmp_path, capsys, frozen, "--apply", "--allow-removals", expected=1)
    assert result["rejections"] == [{"table": "journal", "row": None, "code": "journal_already_active"}]
    assert empty_journal.read_bytes() == before


def test_changed_rows_are_reconciled(empty_journal, tmp_path, capsys, frozen):
    """AC3: amend the booking and keep its prior version as side tables are refreshed."""
    _run(tmp_path, capsys, frozen, "--apply")
    tables = frozen["tables"]
    tables["transaktionen"][1][5] = 4
    tables["instrumente"][1][1] = "Synthetic updated name"
    tables["watchlist"][1][-1] = "Updated synthetic note"
    tables["derivate"][1][-1] = "1,25"
    tables["kurse_manuell"][-1][-1] = "18,25"
    assert _run(tmp_path, capsys, frozen, "--apply")["changed"] == 5
    with closing(open_journal(empty_journal)) as db:
        repo = JournalRepository(db)
        history = repo.history("T00002")
        assert [(v.version, v.booking.quantity, v.reason) for v in history] == [(1, 3, None), (2, 4, "import")]
        assert repo.instruments()[0].name == "Synthetic updated name"
        assert repo.watchlist_entries()[0].note == "Updated synthetic note"
        assert repo.derivative(OTHER).fx_now == Decimal("1.25")
        assert repo.manual_prices(ISIN)[0].price_eur == Decimal("18.25")
        assert db.execute("SELECT COUNT(*) FROM kurs_manuell").fetchone() == (2,)


def test_missing_requires_removal_flag(empty_journal, tmp_path, capsys, frozen):
    """AC4: treat absence as information until removal is explicitly applied."""
    _run(tmp_path, capsys, frozen, "--apply")
    rows = frozen["tables"]["transaktionen"]
    second = rows.pop()
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply")
    assert report["missing"] == 1
    assert empty_journal.read_bytes() == before
    assert _run(tmp_path, capsys, frozen, "--allow-removals") == report
    assert empty_journal.read_bytes() == before
    assert _run(tmp_path, capsys, frozen, "--allow-removals", "--apply") == {**report, "backup": "backup_key_missing"}
    with closing(open_journal(empty_journal)) as db:
        repo = JournalRepository(db)
        assert [v.txn_id for v in repo.valid_bookings()] == ["T00002"]
        assert [(v.version, v.removed, v.reason) for v in repo.history("T00009")] == [
            (1, False, None), (2, True, "import"),
        ]
    assert _run(tmp_path, capsys, frozen, "--allow-removals", "--apply")["missing"] == 0
    rows.append(second)
    assert _run(tmp_path, capsys, frozen, "--apply")["changed"] == 1
    with closing(open_journal(empty_journal)) as db:
        assert JournalRepository(db).history("T00009")[-1].version == 3


def test_invalid_art_is_private_and_blocks_whole_batch(empty_journal, tmp_path, capsys, caplog, frozen):
    """AC5/AC6: row 7 is rejected and no source detail reaches stdout, stderr or logs."""
    frozen["tables"]["transaktionen"][6][4] = "Synthetic private art"
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply", expected=1)
    assert report["rejections"] == [{"table": "transaktionen", "row": 7, "code": "invalid_transaction"}]
    assert report["rejected"] == 1
    public = json.dumps(report) + caplog.text
    for secret in (NAME, ISIN, OTHER, NOTE, "30,125", SHEET_ID, "Synthetic private art", "T00002"):
        assert secret not in public
    assert empty_journal.read_bytes() == before


@pytest.mark.parametrize(("table", "row", "column", "value", "code"), [
    ("transaktionen", 2, 1, "bad ID", "invalid_txn_id"),
    ("transaktionen", 2, 7, "bad fee", "invalid_fee"),
    ("transaktionen", 2, 0, 123, "invalid_note"),
    ("transaktionen", 2, 3, "XX0000000003", "unknown_instrument"),
    ("transaktionen", 2, 10, "T00009", "invalid_reference"),
    ("transaktionen", 7, 1, "T00002", "duplicate_txn_id"),
    ("transaktionen", 7, 11, "ref-a", "duplicate_broker_ref"),
    ("transaktionen", 2, 4, "Verkauf", "negative_holding"),
    ("instrumente", 1, 0, "missing header", "invalid_schema"),
    ("instrumente", 2, 2, "bad kind", "invalid_instrument"),
    ("kurse_manuell", 2, 2, -1, "invalid_manual_price"),
    ("kurse_manuell", 2, 0, "XX0000000003", "unknown_instrument"),
    ("derivate", 2, 1, "bad direction", "invalid_leverage"),
    ("derivate", 2, 0, "XX0000000003", "unknown_instrument"),
    ("watchlist", 4, 0, "missing header", "missing_column"),
    ("watchlist", 5, 0, "", "invalid_name"),
    ("watchlist", 5, 4, "", "unknown_instrument"),
    ("watchlist", 5, 5, 123, "invalid_note"),
])
def test_bad_row_and_schema_codes(empty_journal, tmp_path, capsys, frozen, table, row, column, value, code):
    """Validate all imported tables and report the original header-relative row."""
    offset = 4 if table == "watchlist" else 1
    frozen["tables"][table][row - offset][column] = value
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply", expected=1)
    assert {"table": table, "row": row, "code": code} in report["rejections"]
    assert empty_journal.read_bytes() == before


@pytest.mark.parametrize("row", [["", "", "", "", "", NOTE], ["", "", "", "", "invalid-isin"]])
def test_watchlist_rejects_nonempty_identity_or_note_without_name(empty_journal, tmp_path, capsys, frozen, row):
    """Raw identity and note cells must not vanish when the display parser skips a row."""
    frozen["tables"]["watchlist"].extend([[], row])
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply", expected=1)
    assert report["rejections"] == [{"table": "watchlist", "row": 7, "code": "invalid_name"}]
    assert empty_journal.read_bytes() == before


def test_warnings_do_not_block_the_import(empty_journal, tmp_path, capsys, frozen):
    """Keep accepted rows with parser warnings and report content duplicates by code."""
    rows = frozen["tables"]["transaktionen"]
    rows[1][8] = "bad tax"
    rows[1][11] = ""
    rows[6] = rows[1].copy()
    rows[6][1] = "T00009"
    report = _run(tmp_path, capsys, frozen, "--apply")
    assert {issue["code"] for issue in report["warning_details"]} == {"invalid_tax", "moegliche_dublette"}
    assert report["rejected"] == 0


def test_removing_a_buy_must_not_invalidate_retained_bookings(empty_journal, tmp_path, capsys, frozen):
    """Apply validates the final journal, including retained rows absent from the source."""
    rows = frozen["tables"]["transaktionen"]
    rows[6][4] = "Verkauf"
    _run(tmp_path, capsys, frozen, "--apply")
    rows[1] = []
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply", "--allow-removals", expected=1)
    assert report["rejections"] == [{"table": "transaktionen", "row": 7, "code": "negative_holding"}]
    assert empty_journal.read_bytes() == before


def test_reassign_broker_reference_in_one_transaction(empty_journal, tmp_path, capsys, frozen):
    """Release a reference before taking it over, and report cyclic reassignment."""
    _run(tmp_path, capsys, frozen, "--apply")
    rows = frozen["tables"]["transaktionen"]
    rows[1][-1] = "ref-b"
    rows[6][-1] = "ref-a"
    before = empty_journal.read_bytes()
    report = _run(tmp_path, capsys, frozen, "--apply", expected=1)
    assert {issue["code"] for issue in report["rejections"]} == {"broker_ref_cycle"}
    assert empty_journal.read_bytes() == before
    rows[6][-1] = "ref-c"
    assert _run(tmp_path, capsys, frozen, "--apply")["changed"] == 2


def test_write_constraint_error_rolls_back_other_tables(empty_journal, tmp_path, capsys, frozen):
    """A failure after metadata writes rolls back the entire apply transaction."""
    with closing(open_journal(empty_journal)) as db, db:
        db.execute(
            "CREATE TRIGGER reject_for_test BEFORE INSERT ON buchung "
            "BEGIN SELECT RAISE(ABORT, 'sensitive synthetic detail'); END"
        )
    before = empty_journal.read_bytes()
    assert _run(tmp_path, capsys, frozen, "--apply", expected=1) == {"code": "journal_unavailable"}
    assert empty_journal.read_bytes() == before


def test_upgrade_before_import_preserves_rows_and_constraints(journal, tmp_path, monkeypatch, capsys, frozen):
    """Schema 4 needs an explicit upgrade; retained history and constraints survive it."""
    shipped = database._MIGRATIONS_DIR
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    for migration in sorted(shipped.glob("*.sql"))[:4]:
        shutil.copy(migration, scripts)
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", scripts)
    with closing(open_journal(journal, create=True)):
        pass
    def legacy_entries(repo):
        """Read historical membership as the version-4 importer did."""
        return tuple(WatchlistEntry(*row) for row in repo._db.execute(
            "SELECT isin, notiz, provisional FROM watchlist ORDER BY isin",
        ))

    def legacy_add_entry(repo, entry, *, update_existing=False):
        """Upsert membership before the activation and version columns existed."""
        repo._db.execute(
            "INSERT INTO watchlist (konto_id, isin, notiz, provisional) VALUES (1, ?, ?, ?) "
            "ON CONFLICT (konto_id, isin) DO UPDATE SET notiz = excluded.notiz, provisional = excluded.provisional",
            (entry.isin, entry.note, entry.provisional),
        )

    with monkeypatch.context() as legacy:
        # A schema-4 writer had no activation check.
        legacy.setattr(sheet_import, "active_journal_since", lambda db: None)
        legacy.setattr(JournalRepository, "watchlist_entries", legacy_entries)
        legacy.setattr(JournalRepository, "add_watchlist_entry", legacy_add_entry)
        _run(tmp_path, capsys, frozen, "--apply")
    with closing(open_journal(journal)) as db:
        original = db.execute("SELECT * FROM buchung ORDER BY txn_id").fetchall()
        assert db.execute("PRAGMA user_version").fetchone() == (4,)

    monkeypatch.setattr(database, "_MIGRATIONS_DIR", shipped)
    before = journal.read_bytes()
    for flags in ([], ["--apply"]):
        assert _run(tmp_path, capsys, frozen, *flags, expected=1) == {"code": "journal_unavailable"}
        assert journal.read_bytes() == before
    with closing(open_journal(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (len(list(shipped.glob("*.sql"))),)
    frozen["tables"]["transaktionen"][1][5] = 4
    assert _run(tmp_path, capsys, frozen, "--apply")["changed"] == 1
    with closing(open_journal(journal)) as db:
        assert db.execute("SELECT * FROM buchung WHERE fassung = 1 ORDER BY txn_id").fetchall() == original
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="buchung_update"), db:
            db.execute("UPDATE buchung SET stueck = '1'")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            db.execute("DELETE FROM instrument")


@pytest.mark.parametrize("data", [
    "{}", '{"version": 1, "version": 2}', '{"version": NaN}',
    '{"version": 1, "watchlist_header_row": 1, "tables": '
    '{"instrumente": [[{}]], "transaktionen": [], "kurse_manuell": []}}',
    '{"version": 1, "watchlist_header_row": 1, "tables": '
    '{"instrumente": [[1e1000]], "transaktionen": [], "kurse_manuell": []}}',
])
def test_invalid_envelope(empty_journal, tmp_path, capsys, data):
    """Reject corrupt or unsafe frozen input before opening the database."""
    source = tmp_path / "input.json"
    source.write_text(data, encoding="utf-8")
    assert cli.main(["import", str(source), "--apply"]) == 1
    assert json.loads(capsys.readouterr().out) == {"code": "invalid_export"}


class _Response:
    """Synthetic parsed HTTP response from the Sheets API."""

    def __init__(self, status, rows):
        """Keep the supplied status and raw JSON numeric spelling."""
        self.status_code = status
        self.payload = json.dumps({"valueRanges": [{"values": table} for table in rows]}).replace(
            '"exact-number"', "9007199254740993.125",
        ).replace('"tiny-number"', "1.25e-323")

    def json(self, **kwargs):
        """Use the same JSON hooks as the authorized transport."""
        return json.loads(self.payload, **kwargs)

    def close(self):
        """Mirror the transport response interface."""


class _FakeSession:
    """Supply private fake replies and capture requests without opening sockets."""

    def __init__(self, *responses):
        """Set up replies in request order."""
        self.responses = iter(responses)
        self.ranges = []
        self.closed = False

    def get(self, url, *, params, timeout, allow_redirects, verify):
        """Capture query ranges and mimic private transport debug records."""
        for name in ("google.auth.transport.requests", "urllib3.connectionpool"):
            logging.getLogger(name).debug("%s / %s", url, NAME)
        assert params["valueRenderOption"] == "UNFORMATTED_VALUE"
        assert timeout == 10 and not allow_redirects and verify
        self.ranges.append(parse_qs(urlsplit(url).query)["ranges"])
        return next(self.responses)

    def close(self):
        """Record CLI cleanup of the authorized session."""
        self.closed = True


@pytest.fixture
def sheet_settings(monkeypatch):
    """Supply only synthetic source settings to the CLI."""
    for key in ("PORTFOLIO_SOURCE", "PORTFOLIO_PROVIDER", "JOURNAL_DB_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PORTFOLIO_SHEET_ID", SHEET_ID)
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", WATCHLIST)
    monkeypatch.setenv("PORTFOLIO_SHEETS_CREDENTIALS_FILE", "unused-synthetic-key.json")


def test_export_reads_ranges_once_preserves_decimals_and_is_private(
    sheet_settings, tmp_path, monkeypatch, capsys, caplog, frozen,
):
    """AC6: the frozen output is private and source values never reach diagnostics."""
    raw = frozen["tables"]
    raw["kurse_manuell"][1][-1] = "exact-number"
    raw["kurse_manuell"][2][-1] = "tiny-number"
    main = [raw[name] for name in ("instrumente", "transaktionen", "kurse_manuell", "watchlist")]
    session = _FakeSession(_Response(200, main), _Response(200, [raw["derivate"]]))
    monkeypatch.setattr(cli, "build_readonly_session", lambda _: session)
    target = tmp_path / "frozen.json"
    caplog.set_level(logging.DEBUG)
    assert cli.main(["export", str(target)]) == 0
    assert target.stat().st_mode & 0o777 == 0o600
    saved = load_export(target)
    assert saved["tables"]["kurse_manuell"][1][-1] == Decimal("9007199254740993.125")
    assert saved["tables"]["kurse_manuell"][2][-1] == Decimal("1.25e-323")
    assert saved["watchlist_header_row"] == 4
    assert session.ranges == [[*TABLE_RANGES, WATCHLIST], [LEVERAGE_RANGE]]
    assert session.closed
    assert cli.main(["export", str(target)]) == 1
    assert len(session.ranges) == 2
    output = capsys.readouterr()
    for secret in (NAME, ISIN, "9007199254740993.125", SHEET_ID, NOTE):
        assert secret not in output.out + output.err + caplog.text


@pytest.mark.parametrize(("status", "code"), [(400, "exported"), (403, "sheet_permission_denied")])
def test_optional_derivative_tab(sheet_settings, tmp_path, monkeypatch, capsys, frozen, status, code):
    """A missing optional tab is allowed, but a failed read leaves no partial file."""
    monkeypatch.delenv("PORTFOLIO_WATCHLIST_RANGE")
    raw = frozen["tables"]
    main = [raw[name] for name in ("instrumente", "transaktionen", "kurse_manuell")]
    session = _FakeSession(_Response(200, main), _Response(status, []))
    monkeypatch.setattr(cli, "build_readonly_session", lambda _: session)
    target = tmp_path / "frozen.json"
    assert cli.main(["export", str(target)]) == int(status != 400)
    assert json.loads(capsys.readouterr().out) == {"code": code}
    if status == 400:
        assert set(load_export(target)["tables"]) == {"instrumente", "transaktionen", "kurse_manuell"}
    else:
        assert not target.exists()


def test_export_reads_the_sheet_while_the_database_is_selected(
    sheet_settings, tmp_path, monkeypatch, capsys, frozen,
):
    """The operator can still freeze the Sheet after switching the source."""
    monkeypatch.setenv("PORTFOLIO_SOURCE", "journal_db")
    monkeypatch.setenv("JOURNAL_DB_FILE", str(tmp_path / "journal.sqlite"))
    raw = frozen["tables"]
    main = [raw[name] for name in ("instrumente", "transaktionen", "kurse_manuell", "watchlist")]
    session = _FakeSession(_Response(200, main), _Response(200, [raw["derivate"]]))
    monkeypatch.setattr(cli, "build_readonly_session", lambda _: session)
    target = tmp_path / "frozen.json"
    assert cli.main(["export", str(target)]) == 0
    assert json.loads(capsys.readouterr().out) == {"code": "exported"}
    assert set(load_export(target)["tables"]) == set(raw)


@pytest.mark.parametrize("selection", ["synthetic-private-value", "journal_db"])
def test_export_refuses_invalid_source_selection_before_read(
    sheet_settings, tmp_path, monkeypatch, capsys, selection,
):
    """An unknown source or a missing JOURNAL_DB_FILE stops the export without a session."""
    monkeypatch.setenv("PORTFOLIO_SOURCE", selection)
    monkeypatch.setattr(cli, "build_readonly_session", lambda _: pytest.fail("session opened"))
    target = tmp_path / "frozen.json"
    assert cli.main(["export", str(target)]) == 1
    assert json.loads(capsys.readouterr().out) == {"code": "sheet_configuration"}
    assert not target.exists()


def test_refuse_archive_range_before_read(sheet_settings, tmp_path, monkeypatch, capsys):
    """The configured watchlist cannot route export to an old transactions tab."""
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", "'Käufe'!A1:F12")
    session = _FakeSession()
    monkeypatch.setattr(cli, "build_readonly_session", lambda _: session)
    assert cli.main(["export", str(tmp_path / "frozen.json")]) == 1
    assert json.loads(capsys.readouterr().out) == {"code": "invalid_watchlist_range"}
    assert not session.ranges
