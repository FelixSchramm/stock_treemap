"""Nightly Sheet-vs-DB comparison, clean-day counter, alerts, CLI, MCP and migration 0008 (#495).

Every database, export and clock is synthetic and local; no network or sleeping.
"""

import json
import logging
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from portfolio_dashboard.backend import alerts, daily, store
from portfolio_dashboard.config import Mode, SourceConfig, SourceKind, load_config
from portfolio_dashboard.journal_db import __main__ as cli
from portfolio_dashboard.journal_db import compare, database, open_journal
from portfolio_dashboard.journal_db.bookings import Booking, JournalRepository
from portfolio_dashboard.journal_db.frozen import FrozenExportError
from portfolio_dashboard.ledger import TransactionKind
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.server import create_mcp_app, load_settings
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS, OPTIONAL_HEADERS

SHARE_A = "XX0000000001"
SHARE_B = "XX0000000002"
DERIV = "XX0000000003"
NAME_A = "Synthetic Alpha Secret"
NAME_B = "Synthetic Beta Secret"
NAME_DERIV = "Synthetic KnockOut Secret"
SHEET_ID = "synthetic-private-sheet-id-99"
AMOUNT_SECRET = "12345.67"
START_DAY = date(2026, 3, 1)


def _clock_at(day: date, hour: int = 23, minute: int = 0):
    """Return a deterministic UTC clock callable for the given day."""
    stamp = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)
    return lambda: stamp


def _source() -> SourceConfig:
    """Return a synthetic Google Sheets source config."""
    return SourceConfig(
        SourceKind.GOOGLE_SHEETS,
        spreadsheet_id=SHEET_ID,
        credentials_file="/nonexistent/synthetic-creds.json",
        watchlist_range="'Watchlist'!A4:L20",
    )


def _export(*, extra_txn: list | None = None, drop_txn_id: str | None = None) -> dict:
    """Build a synthetic frozen export whose watchlist includes full optional headers."""
    txns = [
        ["T00001", "2026-01-02", SHARE_A, "Kauf", 10, "", "1,00", "", "12345,67"],
        ["T00002", "2026-01-03", SHARE_B, "Kauf", 5, "", "0,50", "", "500,00"],
        ["T00003", "2026-01-04", DERIV, "Kauf", 1, "", "", "", "11,00"],
    ]
    if drop_txn_id is not None:
        txns = [row for row in txns if row[0] != drop_txn_id]
    if extra_txn is not None:
        txns.append(extra_txn)
    wl_headers = [*BASIC_HEADERS, *OPTIONAL_HEADERS, "notiz"]
    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                [SHARE_A, NAME_A, "Aktie", "share", "", "", "Core", "ETR:ALF", "ALF.DE", "GER", "EUR", "2026-01-01"],
                [SHARE_B, NAME_B, "Aktie", "share", "", "", "Growth", "NYSE:BETA", "BETA", "NYQ", "USD", "2026-01-01"],
                [DERIV, NAME_DERIV, "Derivat", "", "", SHARE_A, "Hebel"],
            ],
            "transaktionen": [list(TRANSACTION_COLUMNS), *txns],
            "kurse_manuell": [
                list(PRICE_COLUMNS),
                [SHARE_A, "2026-01-05", "17,25"],
            ],
            "derivate": [
                list(LEVERAGE_COLUMNS),
                [DERIV, "Long", 3, 110, "0,9", 5, 95, "1,1"],
            ],
            "watchlist": [
                wl_headers,
                [NAME_A, "17,25", "1,0", "0,15", "ALF", "Aktie", "ALF.DE", "GER", "EUR", "Core", SHARE_A, "note"],
            ],
        },
    }


def _secrets(journal_path: Path) -> tuple[str, ...]:
    """Values that must never appear in alerts, logs, status or stored compare rows."""
    return (
        NAME_A,
        NAME_B,
        NAME_DERIV,
        SHARE_A,
        SHARE_B,
        DERIV,
        SHEET_ID,
        AMOUNT_SECRET,
        "12345,67",
        str(journal_path),
        journal_path.name,
        "synthetic-creds",
    )


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a fresh private journal database outside the checkout."""
    for name in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR", "JOURNAL_BACKUP_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "private" / "journal.db"
    monkeypatch.setenv("JOURNAL_DB_FILE", str(path))
    with closing(open_journal(path, create=True)):
        pass
    return path


def _fake_session(frozen: dict):
    """Return a closable dummy session object for patched ``read_sheet`` calls."""

    class _Session:
        def close(self) -> None:
            pass

    return lambda _creds: _Session()


def test_28_clean_days_and_reset_on_day_20(journal: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: 28 consecutive clean days reach '28 von 28'; a difference on day 20 resets to 0."""
    frozen = _export()
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: frozen)
    for offset in range(28):
        day = START_DAY + timedelta(days=offset)
        outcome = compare.run_nightly_compare(
            journal, _source(), DEPOT_VENUES, day=day, clock=_clock_at(day),
            session_factory=_fake_session(frozen),
        )
        assert outcome.status == "ok"

    with closing(open_journal(journal)) as db:
        status = compare.read_compare_status(db)
        assert status.as_dict()["label"] == "28 von 28"
        assert status.as_dict()["ready"] is True
        assert status.clean_days == 28

    # Separate journal verifying a difference on day 20 resets the counter to 0.
    reset_db = journal.with_name("reset.db")
    with closing(open_journal(reset_db, create=True)) as db:
        for offset in range(19):
            day = START_DAY + timedelta(days=offset)
            compare.record_compare_result(db, day, compare.CompareOutcome("ok"), _clock_at(day)())
        day20 = START_DAY + timedelta(days=19)
        compare.record_compare_result(
            db, day20, compare.CompareOutcome("abweichung", differences=1, codes={"bestand": 1}), _clock_at(day20)(),
        )
        status = compare.read_compare_status(db)
        assert status.clean_days == 0
        assert status.as_dict()["label"] == "0 von 28"
        assert status.as_dict()["ready"] is False
        assert status.last_codes == {"bestand": 1}
        day21 = START_DAY + timedelta(days=20)
        compare.record_compare_result(db, day21, compare.CompareOutcome("ok"), _clock_at(day21)())
        assert compare.read_compare_status(db).clean_days == 1


def test_skipped_day_neither_counts_nor_resets_and_difference_wins(journal: Path) -> None:
    """AC2: gaps keep the streak; two runs on one day count once and any difference wins."""
    with closing(open_journal(journal)) as db:
        compare.record_compare_result(db, date(2026, 3, 1), compare.CompareOutcome("ok"), _clock_at(date(2026, 3, 1))())
        # Day 2 has no row (skipped) -> streak stays 1, not reset.
        compare.record_compare_result(db, date(2026, 3, 3), compare.CompareOutcome("ok"), _clock_at(date(2026, 3, 3))())
        # Two ok runs on day 3 count once.
        compare.record_compare_result(db, date(2026, 3, 3), compare.CompareOutcome("ok"), _clock_at(date(2026, 3, 3), 23, 30)())
        status = compare.read_compare_status(db)
        assert status.clean_days == 2
        assert status.last_runs == 2

        # Day 4: ok first, then difference -> difference wins.
        day4 = date(2026, 3, 4)
        compare.record_compare_result(db, day4, compare.CompareOutcome("ok"), _clock_at(day4)())
        compare.record_compare_result(
            db, day4, compare.CompareOutcome("abweichung", differences=1, codes={"missing_booking": 1}),
            _clock_at(day4, 23, 30)(),
        )
        status = compare.read_compare_status(db)
        assert status.clean_days == 0
        assert status.last_result == "abweichung"
        assert status.last_codes == {"missing_booking": 1}
        assert status.last_runs == 2

        # Day 4: third run is ok -> earlier difference STILL wins.
        compare.record_compare_result(db, day4, compare.CompareOutcome("ok"), _clock_at(day4, 23, 45)())
        status = compare.read_compare_status(db)
        assert status.clean_days == 0
        assert status.last_result == "abweichung"
        assert status.last_codes == {"missing_booking": 1}
        assert status.last_runs == 3

        # Day 5: second difference merges codes with max per code.
        day5 = date(2026, 3, 5)
        compare.record_compare_result(
            db, day5, compare.CompareOutcome("abweichung", differences=1, codes={"bestand": 1}), _clock_at(day5)(),
        )
        compare.record_compare_result(
            db, day5, compare.CompareOutcome("abweichung", differences=2, codes={"bestand": 2, "einstand": 1}),
            _clock_at(day5, 23, 30)(),
        )
        status = compare.read_compare_status(db)
        assert status.last_differences == 3
        assert status.last_codes == {"bestand": 2, "einstand": 1}


def test_unreadable_sheet_skips_without_counting_or_resetting(
    journal: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: Sheet read failure neither increments nor resets the clean-day counter."""
    with closing(open_journal(journal)) as db:
        compare.record_compare_result(db, START_DAY, compare.CompareOutcome("ok"), _clock_at(START_DAY)())

    def fail_read(_src, _sess):
        raise FrozenExportError("sheet_timeout")

    monkeypatch.setattr(compare, "read_sheet", fail_read)
    outcome = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY + timedelta(days=1),
        clock=_clock_at(START_DAY + timedelta(days=1)), session_factory=_fake_session({}),
    )
    assert outcome.status == "skipped"
    assert outcome.code == "sheet_timeout"
    with closing(open_journal(journal)) as db:
        status = compare.read_compare_status(db)
        assert status.clean_days == 1
        assert status.last_day == START_DAY.isoformat()


def test_new_booking_is_imported_and_missing_booking_is_difference(
    journal: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3: new booking imports cleanly; missing booking reports missing_booking without removal."""
    initial = _export()
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: initial)
    first = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY, clock=_clock_at(START_DAY),
        session_factory=_fake_session(initial),
    )
    assert first.status == "ok"
    assert first.imported_new > 0

    new_txn = ["T00004", "2026-01-06", SHARE_A, "Kauf", 2, "", "", "", "30,00"]
    with_new = _export(extra_txn=new_txn)
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: with_new)
    second = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY + timedelta(days=1),
        clock=_clock_at(START_DAY + timedelta(days=1)), session_factory=_fake_session(with_new),
    )
    assert second.status == "ok"
    assert second.imported_new == 1
    assert second.codes == {}

    missing = _export(extra_txn=new_txn, drop_txn_id="T00002")
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: missing)
    third = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY + timedelta(days=2),
        clock=_clock_at(START_DAY + timedelta(days=2)), session_factory=_fake_session(missing),
    )
    assert third.status == "abweichung"
    assert third.codes["missing_booking"] == 1
    assert third.imported_missing == 1
    with closing(open_journal(journal)) as db:
        ids = [v.txn_id for v in JournalRepository(db).valid_bookings()]
        assert "T00002" in ids


def test_rejected_import_row_blocks_all_writes(journal: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC4: one rejected row prevents every write that night and counts as a difference."""
    initial = _export()
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: initial)
    assert compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY, clock=_clock_at(START_DAY),
        session_factory=_fake_session(initial),
    ).status == "ok"

    bad = _export(extra_txn=["T00004", "2026-01-06", SHARE_A, "Kauf", 2, "", "", "", "30,00"])
    # Append a rejected booking row (invalid fee) alongside the valid new booking T00004.
    bad["tables"]["transaktionen"].append(
        ["T00005", "2026-01-07", SHARE_A, "Kauf", 1, "", "not-a-number", "", "15,00"]
    )
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: bad)
    outcome = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY + timedelta(days=1),
        clock=_clock_at(START_DAY + timedelta(days=1)), session_factory=_fake_session(bad),
    )
    assert outcome.status == "abweichung"
    assert outcome.differences >= 1
    assert outcome.imported_new == 0
    assert outcome.imported_changed == 0
    assert outcome.imported_rejected == 1
    assert "invalid_fee" in outcome.codes
    with closing(open_journal(journal)) as db:
        ids = [v.txn_id for v in JournalRepository(db).valid_bookings()]
        assert "T00004" not in ids and "T00005" not in ids


def test_active_marker_skips_compare_without_reading_sheet(
    journal: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Active journal marker stops comparisons before opening the Sheet."""
    with closing(open_journal(journal)) as db, db:
        db.execute("INSERT INTO journal_aktiv VALUES (1, '2026-02-01T12:00:00Z')")

    def must_not_read(_src, _sess):
        raise AssertionError("Sheet must not be read while journal_aktiv is set")

    monkeypatch.setattr(compare, "read_sheet", must_not_read)
    outcome = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY, clock=_clock_at(START_DAY),
        session_factory=_fake_session({}),
    )
    assert outcome.status == "skipped"
    assert outcome.code == "journal_already_active"


def test_reader_mismatch_is_detected(journal: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Watchlist missing optional listing columns is caught by reader comparison."""
    export = _export()
    # Strip optional listing columns so Sheet watchlist returns SHEET_ONLY while DB maps.
    export["tables"]["watchlist"] = [
        [*BASIC_HEADERS, "ISIN", "notiz"],
        [NAME_A, "17,25", "1,0", "0,15", SHARE_A, "note"],
    ]
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: export)
    outcome = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY, clock=_clock_at(START_DAY),
        session_factory=_fake_session(export),
    )
    assert outcome.status == "abweichung"
    assert outcome.codes["reader_watchlist"] >= 1


@pytest.mark.parametrize(("table", "column", "cell"), [
    ("watchlist", 1, "#N/A"),
    ("watchlist", 2, "#DIV/0!"),
    ("watchlist", 3, "#N/A"),
    ("transaktionen", TRANSACTION_COLUMNS.index("kurs_eur"), "#N/A"),
])
def test_unreadable_display_cells_are_no_difference(
    journal: Path, monkeypatch: pytest.MonkeyPatch, table: str, column: int, cell: str,
) -> None:
    """A broken live price or trade price changes neither depot, so the day stays clean."""
    frozen = _export()
    frozen["tables"][table][1][column] = cell
    monkeypatch.setattr(compare, "read_sheet", lambda _src, _sess: frozen)
    outcome = compare.run_nightly_compare(
        journal, _source(), DEPOT_VENUES, day=START_DAY, clock=_clock_at(START_DAY),
        session_factory=_fake_session(frozen),
    )
    assert (outcome.status, outcome.codes) == ("ok", {})


@pytest.mark.parametrize(("statement", "code"), [
    ("UPDATE instrument SET kategorie = 'Other' WHERE isin = ?", "reader_positions"),
    ("UPDATE instrument SET geprueft = NULL WHERE isin = ?", "reader_listings"),
    ("UPDATE derivat SET kurs_kauf_eur = '6' WHERE isin = ?", "reader_leverage"),
])
def test_each_reader_result_is_compared(journal: Path, statement: str, code: str) -> None:
    """A value stored differently is found in the reader result it belongs to."""
    frozen = _export()
    isin = DERIV if code == "reader_leverage" else SHARE_A
    with closing(open_journal(journal)) as db:
        compare.import_frozen(db, frozen, apply=True)
        with db:
            assert db.execute(statement, (isin,)).rowcount == 1
    codes = compare._compare_readers(journal, frozen, DEPOT_VENUES, _clock_at(START_DAY)())
    assert codes[code] >= 1


@pytest.mark.parametrize("first_codes", [{}, {"bestand": 1}])
@pytest.mark.parametrize("second_codes", [{}, {"bestand": 1}])
def test_second_run_keeps_the_imports_of_the_first(
    journal: Path, first_codes: dict, second_codes: dict,
) -> None:
    """Two runs on one day add up their imports whichever of them found a difference."""
    with closing(open_journal(journal)) as db:
        for codes, new in ((first_codes, 2), (second_codes, 3)):
            outcome = compare.CompareOutcome(
                "abweichung" if codes else "ok", differences=len(codes), codes=codes, imported_new=new,
            )
            compare.record_compare_result(db, START_DAY, outcome, _clock_at(START_DAY)())
        assert db.execute("SELECT import_neu, laeufe, abweichungen FROM journal_vergleich").fetchall() == [
            (5, 2, 1 if first_codes or second_codes else 0),
        ]


def _app_config(source: SourceConfig):
    """Build a local ``AppConfig`` carrying the given synthetic source."""
    return replace(load_config({}), mode=Mode.LOCAL, source=source)


@pytest.mark.parametrize("problem", ["compare", "difference", "alert"])
def test_daily_run_publishes_first_and_never_fails_on_compare_error(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    problem: str,
) -> None:
    """AC5/AC6: compare runs after publish, never changes run status, and leaks no secrets."""
    master_db = tmp_path / "master.sqlite"
    order: list[str] = []
    settings = SimpleNamespace(app_config=_app_config(_source()))
    monkeypatch.setenv("JOURNAL_COMPARE_ENABLED", "1")
    monkeypatch.setenv("JOURNAL_DB_FILE", str(journal))

    def fake_publish(_db, _path, _day):
        order.append("publish")

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"boom {NAME_A} {SHARE_A} {SHEET_ID} {journal}")

    def fake_compare(*_args, **_kwargs):
        order.append("compare")
        if problem == "compare":
            boom()
        return compare.CompareOutcome("abweichung", differences=1, codes={"bestand": 1})

    monkeypatch.setattr(daily, "run_nightly_compare", fake_compare)
    monkeypatch.setattr(
        alerts, "notify_journal_compare_diff", boom if problem == "alert" else lambda *_args: True,
    )
    with closing(store.open_store(master_db)) as db, caplog.at_level(logging.WARNING):
        run = daily.new_run("daily", _clock_at(START_DAY)())
        result = daily.run_steps(
            db, master_db, run, (), settings_loader=lambda: settings,
            clock=_clock_at(START_DAY), publish=fake_publish,
        )
        stored = [tuple(row) for row in db.execute("SELECT status, error FROM runs")]
    assert result.status == "ok"
    assert result.error is None
    assert stored == [("ok", None)]
    assert order == ["publish", "compare"]
    for secret in _secrets(journal):
        assert secret not in caplog.text


def test_failed_run_is_not_compared(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: a run that fails leaves no comparison, so the day neither counts nor resets."""
    master_db = tmp_path / "master.sqlite"
    monkeypatch.setenv("JOURNAL_COMPARE_ENABLED", "1")
    compared = []
    monkeypatch.setattr(daily, "run_nightly_compare", lambda *_args, **_kwargs: compared.append(1))

    def fail_publish(_db, _path, _day):
        raise RuntimeError("synthetic")

    with closing(store.open_store(master_db)) as db:
        result = daily.run_steps(
            db, master_db, daily.new_run("daily", _clock_at(START_DAY)()), (),
            settings_loader=lambda: SimpleNamespace(app_config=_app_config(_source())),
            clock=_clock_at(START_DAY), publish=fail_publish,
        )
    assert result.status == "failed"
    assert compared == []


def test_alert_log_status_and_cli_contain_no_private_data(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC6: alerts, logs, stored rows, CLI compare-status and MCP get_status carry codes only."""
    master_db = tmp_path / "master.sqlite"
    sent: list[str] = []
    monkeypatch.setenv("JOURNAL_COMPARE_ENABLED", "1")
    monkeypatch.setenv("JOURNAL_DB_FILE", str(journal))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")

    bad_outcome = compare.CompareOutcome(
        status="abweichung", differences=2,
        codes={"missing_booking": 1, f"{SHARE_A}_bad": 1},
    )
    monkeypatch.setattr(daily, "run_nightly_compare", lambda *_a, **_kw: bad_outcome)
    monkeypatch.setattr(alerts, "send_telegram", lambda _t, _c, text: sent.append(text) or True)

    settings = SimpleNamespace(app_config=_app_config(_source()))
    with closing(store.open_store(master_db)) as db, caplog.at_level(logging.WARNING):
        daily._run_journal_compare(db, settings, START_DAY, _clock_at(START_DAY))
        # Deduplicated per day: second call sends no second Telegram message.
        daily._run_journal_compare(db, settings, START_DAY, _clock_at(START_DAY, 23, 30))

    assert len(sent) == 1
    assert "missing_booking=1" in sent[0]
    assert "unknown=1" in sent[0]
    for secret in _secrets(journal):
        assert secret not in sent[0]
        assert secret not in caplog.text

    # Record the sanitized outcome and check CLI + MCP output.
    with closing(open_journal(journal)) as db:
        compare.record_compare_result(db, START_DAY, bad_outcome, _clock_at(START_DAY)())
        stored = db.execute("SELECT codes FROM journal_vergleich").fetchone()[0]
    assert stored == '{"missing_booking": 1, "unknown": 1}'

    assert cli.main(["compare-status"]) == 0
    cli_text = capsys.readouterr().out
    cli_data = json.loads(cli_text)
    assert cli_data["label"] == "0 von 28"
    assert cli_data["last_codes"] == {"missing_booking": 1, "unknown": 1}
    for secret in _secrets(journal):
        assert secret not in cli_text

    # MCP get_status includes journal_compare only when JOURNAL_COMPARE_ENABLED=1.
    provider = mcp_main._build_journal_compare_status_provider(
        {"JOURNAL_DB_FILE": str(journal), "JOURNAL_COMPARE_ENABLED": "1"}
    )
    assert provider is not None
    mcp_settings = load_settings({
        "MCP_ENABLED": "1",
        "MCP_TOKEN": "a" * 32,
        "MCP_PUBLIC_HOST": "127.0.0.1:8012",
    })
    app = create_mcp_app(
        SnapshotSource.from_demo(), mcp_settings, clock=_clock_at(START_DAY),
        journal_compare_status_provider=provider,
    )
    with TestClient(app, base_url="http://127.0.0.1:8012") as client:
        res = client.post(
            "/mcp",
            headers={
                "Host": "127.0.0.1:8012",
                "X-API-Key": "a" * 32,
                "Accept": "application/json",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_status", "arguments": {}}},
        )
    assert res.status_code == 200
    payload = res.json()["result"]["structuredContent"]
    assert payload["journal_compare"] == cli_data
    for secret in _secrets(journal):
        assert secret not in json.dumps(payload)

    assert mcp_main._build_journal_compare_status_provider({"JOURNAL_DB_FILE": str(journal)}) is None


def test_upgrade_from_schema_seven_preserves_rows_and_constrains_compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Migration 0008 preserves schema-7 rows and enforces journal_vergleich constraints."""
    path = tmp_path / "private" / "journal.db"
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    for migration in sorted(database._MIGRATIONS_DIR.glob("*.sql"))[:7]:
        shutil.copy(migration, scripts)
    with monkeypatch.context() as ctx:
        ctx.setattr(database, "_MIGRATIONS_DIR", scripts)
        with closing(open_journal(path, create=True)) as db, db:
            repo = JournalRepository(db)
            repo.add_instrument(InstrumentRecord(SHARE_A, NAME_A, InstrumentType.STOCK, 0))
            repo.add_booking(Booking(date(2026, 1, 2), SHARE_A, TransactionKind.BUY, Decimal(2), Decimal(20)))
            assert db.execute("PRAGMA user_version").fetchone() == (7,)
            before_bookings = db.execute("SELECT * FROM buchung").fetchall()
            before_instruments = db.execute("SELECT * FROM instrument").fetchall()

    with closing(open_journal(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (len(database._load_migrations()),)
        assert db.execute("SELECT * FROM buchung").fetchall() == before_bookings
        assert db.execute("SELECT * FROM instrument").fetchall() == before_instruments
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

        bad_rows = [
            (99, "2026-03-01", "ok", 0, "{}", 0, 0, 0, 0, 0, 1, "2026-03-01T23:00:00Z"),
            (1, "2026-02-30", "ok", 0, "{}", 0, 0, 0, 0, 0, 1, "2026-03-01T23:00:00Z"),
            (1, "2026-03-01", "ok", 1, "{}", 0, 0, 0, 0, 0, 1, "2026-03-01T23:00:00Z"),
            (1, "2026-03-01", "abweichung", 0, "{}", 0, 0, 0, 0, 0, 1, "2026-03-01T23:00:00Z"),
            (1, "2026-03-01", "ok", 0, "[]", 0, 0, 0, 0, 0, 1, "2026-03-01T23:00:00Z"),
            (1, "2026-03-01", "ok", 0, "{}", 0, 0, 0, 0, 0, 0, "2026-03-01T23:00:00Z"),
            (1, "2026-03-01", "ok", 0, "{}", 0, 0, 0, 0, 0, 1, "bad-stamp"),
        ]
        for row in bad_rows:
            with pytest.raises(sqlite3.IntegrityError), db:
                db.execute("INSERT INTO journal_vergleich VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)


def test_daily_compare_skips_when_off_or_source_is_journal_db(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare stays off by default and never runs when PORTFOLIO_SOURCE=journal_db."""
    master_db = tmp_path / "master.sqlite"
    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("Should not run")

    monkeypatch.setattr(daily, "run_nightly_compare", fail_if_called)
    monkeypatch.delenv("JOURNAL_COMPARE_ENABLED", raising=False)
    monkeypatch.setenv("JOURNAL_DB_FILE", str(journal))
    sheet_settings = SimpleNamespace(app_config=_app_config(_source()))
    db_settings = SimpleNamespace(
        app_config=_app_config(SourceConfig(SourceKind.JOURNAL_DB, journal_db_file=str(journal)))
    )
    with closing(store.open_store(master_db)) as db:
        assert daily._run_journal_compare(db, sheet_settings, START_DAY, _clock_at(START_DAY)) is None
        monkeypatch.setenv("JOURNAL_COMPARE_ENABLED", "1")
        assert daily._run_journal_compare(db, db_settings, START_DAY, _clock_at(START_DAY)) is None
    assert called is False


def test_mcp_compare_status_provider_handles_unavailable_db(tmp_path: Path) -> None:
    """Missing journal database returns a safe unavailable object instead of crashing get_status."""
    missing = tmp_path / "private" / "missing.db"
    provider = mcp_main._build_journal_compare_status_provider(
        {"JOURNAL_DB_FILE": str(missing), "JOURNAL_COMPARE_ENABLED": "1"}
    )
    assert provider is not None
    result = provider()
    assert result == {"available": False, "code": "journal_unavailable"}
    assert str(missing) not in json.dumps(result)
