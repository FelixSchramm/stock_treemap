"""Reconcile synthetic frozen cells and a disposable journal through the CLI."""

import json
import stat
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from portfolio_dashboard.journal_db import __main__ as cli
from portfolio_dashboard.journal_db import open_journal, reconcile
from portfolio_dashboard.journal_db.bookings import JournalRepository
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
)
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS

SHARE = "XX0000000001"
TRANSFER = "XX0000000002"
DERIVATIVE = "XX0000000003"
NAME = "Synthetic private share"
NOTE = "Synthetic private note"


@pytest.fixture
def frozen():
    """Include a sale before a same-day repurchase, a transfer pair and a knock-out."""
    return {
        "version": 1,
        "watchlist_header_row": 4,
        "tables": {
            "instrumente": [
                list(INSTRUMENT_COLUMNS),
                [SHARE, NAME, "Aktie", "share"],
                [TRANSFER, "Synthetic destination", "Aktie"],
                [DERIVATIVE, "Synthetic knock-out", "Derivat"],
            ],
            "transaktionen": [
                list(TRANSACTION_COLUMNS),
                ["T00001", "2026-01-02", SHARE, "Kauf", 10, "", "1,25", "", 100],
                ["T00003", "2026-01-03", SHARE, "Kauf", 2, "", "", "", 24],
                ["T00002", "2026-01-03", SHARE, "Verkauf", 4, "", "0,25", "3,75", 60],
                ["T00004", "2026-01-04", SHARE, "Ausbuchung", 2],
                ["T00005", "2026-01-04", TRANSFER, "Einbuchung", 2, "", "", "", "", "T00004"],
                ["T00006", "2026-01-02", DERIVATIVE, "Kauf", 1, "", "", "", 11],
                ["T00007", "2026-01-03", DERIVATIVE, "Ausbuchung", 1],
            ],
            "kurse_manuell": [
                list(PRICE_COLUMNS),
                [SHARE, "2026-01-04", "17,25"],
                [SHARE, "", "18,25"],
            ],
            "derivate": [list(LEVERAGE_COLUMNS), [DERIVATIVE, "Long", 3, 110, "0,9", 5, 95, "1,1"]],
            "watchlist": [[*BASIC_HEADERS, "ISIN", "notiz"], [NAME, 10, "", "", SHARE, NOTE]],
        },
    }


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """Use a fresh private journal and avoid all operator paths."""
    for setting in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.delenv("JOURNAL_BACKUP_KEY_FILE", raising=False)
    path = tmp_path / "private" / "journal.db"
    monkeypatch.setenv("JOURNAL_DB_FILE", str(path))
    with closing(open_journal(path, create=True)):
        pass
    return path


def _write_export(journal, frozen):
    """Write the synthetic input in the test's private directory."""
    source = journal.with_name("export.json")
    source.write_text(json.dumps(frozen), encoding="utf-8")
    return source


def _import(journal, frozen, capsys):
    """Create the database side through the normal import command."""
    assert cli.main(["import", str(_write_export(journal, frozen)), "--apply"]) == 0
    capsys.readouterr()


def _reconcile(journal, frozen, capsys, expected):
    """Run the normal comparison CLI and read both forms of the report."""
    before = journal.read_bytes()
    target = journal.with_name("comparison.json")
    assert cli.main(["reconcile", str(_write_export(journal, frozen)), "--report", str(target)]) == expected
    output = capsys.readouterr()
    assert output.err == ""
    assert journal.read_bytes() == before
    return json.loads(output.out), json.loads(target.read_text(encoding="utf-8"))


def test_import_matches_fifo_and_inputs(journal, frozen, capsys, monkeypatch):
    """AC1: compare a real import from a read-only connection and find equality."""
    _import(journal, frozen, capsys)
    opener = cli.open_current_journal

    def open_read_only(path, *, read_only):
        """Check the access mode at the CLI boundary."""
        assert read_only
        return opener(path, read_only=read_only)

    monkeypatch.setattr(cli, "open_current_journal", open_read_only)
    summary, detail = _reconcile(journal, frozen, capsys, 0)
    assert summary == {"differences": 0, "codes": {}, "equal_invalid": 0}
    assert detail == {"differences": [], "equal_invalid": {}}


@pytest.mark.parametrize(("amount", "changed"), [(100, "100,01"), ("1" + "0" * 34, "1" + "0" * 34 + ",01")])
def test_cost_comparison_has_no_tolerance(journal, frozen, capsys, amount, changed):
    """AC2: one cent is a difference, even beyond the default Decimal precision."""
    rows = frozen["tables"]["transaktionen"]
    del rows[2:]
    rows[1][8] = amount
    _import(journal, frozen, capsys)
    rows[1][8] = changed
    summary, detail = _reconcile(journal, frozen, capsys, 1)
    assert summary["codes"] == {"einstand": 1, "lose": 1}
    cost = next(item for item in detail["differences"] if item["code"] == "einstand")
    assert Decimal(cost["sheet"]) == Decimal(changed.replace(",", "."))
    assert Decimal(cost["database"]) == Decimal(amount)


@pytest.mark.parametrize("side", ["sheet", "database"])
def test_instrument_only_on_one_side(journal, frozen, capsys, side):
    """AC3: an instrument without activity still needs a row on both sides."""
    rows = frozen["tables"]["instrumente"]
    extra = ["XX0000000004", "Synthetic idle instrument", "ETF"]
    if side == "database":
        rows.append(extra)
    _import(journal, frozen, capsys)
    if side == "database":
        rows.pop()
    else:
        rows.append(extra)
    summary, detail = _reconcile(journal, frozen, capsys, 1)
    assert summary["codes"] == {"instrument": 1}
    assert detail["differences"][0][side]["isin"] == extra[0]


@pytest.mark.parametrize(("sheet", "database", "expected"), [
    ("negative_holding", None, 1),
    (None, "negative_holding", 1),
    ("negative_holding", "negative_holding", 0),
    ("negative_holding", "missing_amount", 1),
])
def test_invalid_ledger_state(journal, frozen, capsys, sheet, database, expected):
    """AC3: compare invalid reason codes per ISIN, independent of source row positions."""
    del frozen["tables"]["transaktionen"][4:6]
    _import(journal, frozen, capsys)
    if sheet:
        frozen["tables"]["transaktionen"][3][4] = 50
    if database:
        with closing(open_journal(journal)) as db, db:
            repo = JournalRepository(db)
            sale = repo.history("T00002")[-1]
            changes = {"quantity": Decimal(50)} if database == "negative_holding" else {"amount_eur": None}
            # Simulate a journal predating booking validation.
            repo._insert_version(replace(sale, version=2, reason="synthetic", booking=replace(sale.booking, **changes)))

    summary, detail = _reconcile(journal, frozen, capsys, expected)
    assert summary == {
        "differences": expected, "codes": {"ungueltig": 1} if expected else {}, "equal_invalid": 1 - expected,
    }
    if expected:
        assert detail["differences"] == [{
            "code": "ungueltig", "isin": SHARE,
            "sheet": [sheet] if sheet else None, "database": [database] if database else None,
        }]
    else:
        assert detail["equal_invalid"] == {SHARE: ["negative_holding"]}


def test_decimal_spellings_match(journal, frozen, capsys):
    """AC4: compare Decimal values across the JSON and SQLite boundaries."""
    _import(journal, frozen, capsys)
    row = frozen["tables"]["transaktionen"][1]
    row[4], row[6], row[8] = "10,00", "1,250", "100,00"
    frozen["tables"]["kurse_manuell"][1][2] = "17,2500"
    assert _reconcile(journal, frozen, capsys, 0)[0]["differences"] == 0


@pytest.mark.parametrize(("table", "row", "column", "value", "codes"), [
    ("transaktionen", 2, 4, 3, {"bestand", "lose"}),
    ("transaktionen", 2, 1, "2026-01-04", {"lose"}),
    ("transaktionen", 3, 8, 61, {"verkaeufe"}),
    ("transaktionen", 3, 6, "0,2500000000000000000000000000001", {"gebuehren"}),
    ("transaktionen", 3, 7, None, {"steuern"}),
    ("instrumente", 1, 1, "Another synthetic name", {"instrument"}),
    ("watchlist", 1, -1, "Another synthetic note", {"watchlist"}),
    ("kurse_manuell", 2, 2, "18,26", {"kurse_manuell"}),
    ("derivate", 1, 7, "1,101", {"derivate"}),
])
def test_compared_values(journal, frozen, capsys, table, row, column, value, codes):
    """Detect a change in each compared output or stored input."""
    _import(journal, frozen, capsys)
    frozen["tables"][table][row][column] = value
    summary, _ = _reconcile(journal, frozen, capsys, 1)
    assert summary["codes"] == dict.fromkeys(codes, 1)


def test_knockout_keeps_realized_loss(journal, frozen, capsys):
    """Compare the realized loss of an unpaired transfer-out after it closes the holding."""
    _import(journal, frozen, capsys)
    frozen["tables"]["transaktionen"][6][8] = 12
    summary, detail = _reconcile(journal, frozen, capsys, 1)
    assert summary["codes"] == {"verkaeufe": 1}
    difference = detail["differences"][0]
    assert difference["isin"] == DERIVATIVE
    assert difference["sheet"][0]["realized_eur"] == "-12"
    assert difference["database"][0]["realized_eur"] == "-11"


@pytest.mark.parametrize("only_in_database", [False, True])
def test_optional_tables_may_be_absent(journal, frozen, capsys, only_in_database):
    """Treat absent optional tables as empty and detect rows left over in the database."""
    tables = frozen["tables"]
    if only_in_database:
        _import(journal, frozen, capsys)
    del tables["watchlist"], tables["derivate"]
    if not only_in_database:
        _import(journal, frozen, capsys)
    summary, _ = _reconcile(journal, frozen, capsys, int(only_in_database))
    assert summary["codes"] == ({"watchlist": 1, "derivate": 1} if only_in_database else {})


@pytest.mark.parametrize(("table", "row", "column", "value", "code"), [
    ("transaktionen", 0, 0, "broken header", "invalid_schema"),
    ("transaktionen", 1, 6, "private malformed fee", "invalid_fee"),
    ("transaktionen", 3, 7, "private malformed tax", "invalid_tax"),
    ("kurse_manuell", 1, 2, "private malformed price", "invalid_manual_price"),
])
def test_unusable_source_rows_cannot_pass(journal, frozen, capsys, table, row, column, value, code):
    """Fail closed for unusable data even if the remaining values match."""
    _import(journal, frozen, capsys)
    frozen["tables"][table][row][column] = value
    summary, detail = _reconcile(journal, frozen, capsys, 1)
    assert code in summary["codes"]
    assert {"code": code, "table": table, "row": row + 1} in detail["differences"]


def test_private_report(journal, frozen, capsys, caplog):
    """AC5: detailed values stay in the 0600 file; stdout, stderr and logs stay clean."""
    _import(journal, frozen, capsys)
    frozen["tables"]["instrumente"][1][1] = "New synthetic name"
    frozen["tables"]["watchlist"][1][-1] = "New synthetic note"
    frozen["tables"]["kurse_manuell"][1][2] = "17,26"
    summary, detail = _reconcile(journal, frozen, capsys, 1)
    target = journal.with_name("comparison.json")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    private = json.dumps(detail)
    public = json.dumps(summary) + caplog.text
    for value in (SHARE, NAME, NOTE, "17.25", "17.26", str(target)):
        assert value not in public
    for value in (SHARE, NAME, NOTE, "17.25", "17.26"):
        assert value in private


def test_report_refused_in_checkout(journal, frozen, capsys):
    """AC5: even a private report directory inside the repository is forbidden."""
    source = _write_export(journal, frozen)
    checkout = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(dir=checkout) as directory:
        target = Path(directory) / "comparison.json"
        assert cli.main(["reconcile", str(source), "--report", str(target)]) == 1
        assert not target.exists()
    output = capsys.readouterr()
    assert json.loads(output.out) == {"code": "report_location"}
    assert output.err == ""


def test_report_refuses_parent_redirect_after_validation(journal, frozen, capsys, monkeypatch):
    """Keep the report out of the checkout if an ancestor is swapped after validation."""
    source = _write_export(journal, frozen)
    ancestor = journal.parent / "reports"
    parent = ancestor / "private"
    parent.mkdir(parents=True, mode=0o700)
    target = parent / "comparison.json"
    original = cli.save_report

    with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
        checkout_parent = Path(directory) / parent.name
        checkout_parent.mkdir(mode=0o700)

        def redirected_save(path, report):
            """Replace an ancestor between the CLI check and publication."""
            ancestor.rename(ancestor.with_name("old-reports"))
            ancestor.symlink_to(directory, target_is_directory=True)
            original(path, report)

        monkeypatch.setattr(cli, "save_report", redirected_save)
        assert cli.main(["reconcile", str(source), "--report", str(target)]) == 1
        assert list(checkout_parent.iterdir()) == []
    output = capsys.readouterr()
    assert json.loads(output.out) == {"code": "report_location"}
    assert output.err == ""


def test_existing_report_is_not_replaced(journal, frozen, capsys):
    """Refuse an occupied path with a fixed code and retain its contents."""
    source = _write_export(journal, frozen)
    target = journal.with_name("comparison.json")
    target.write_text("existing", encoding="utf-8")
    assert cli.main(["reconcile", str(source), "--report", str(target)]) == 1
    assert json.loads(capsys.readouterr().out) == {"code": "report_exists"}
    assert target.read_text(encoding="utf-8") == "existing"


def test_concurrent_report_is_not_replaced(journal, frozen, capsys, monkeypatch):
    """Leave a competing report intact when it appears just before publication."""
    source = _write_export(journal, frozen)
    target = journal.with_name("comparison.json")
    link = reconcile.os.link

    def competing_link(*args, **kwargs):
        """Create the destination after the last location check."""
        target.write_text("existing", encoding="utf-8")
        link(*args, **kwargs)

    monkeypatch.setattr(reconcile.os, "link", competing_link)
    assert cli.main(["reconcile", str(source), "--report", str(target)]) == 1
    assert json.loads(capsys.readouterr().out) == {"code": "report_exists"}
    assert target.read_text(encoding="utf-8") == "existing"
    assert list(target.parent.glob(".reconcile-*.tmp")) == []


def test_report_symlink_loop_is_private(journal, frozen, capsys):
    """Keep path-resolution errors out of the terminal output."""
    source = _write_export(journal, frozen)
    loop = journal.with_name("private-symlink-loop")
    loop.symlink_to(loop)
    assert cli.main(["reconcile", str(source), "--report", str(loop / "comparison.json")]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"code": "report_location"}
    assert output.err == ""


def test_report_argument_is_required(capsys):
    """Missing report path gets the private parser diagnostic without echoing the input."""
    with pytest.raises(SystemExit) as exc:
        cli.main(["reconcile", "synthetic-private-input"])
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err) == {"code": "invalid_arguments"}
