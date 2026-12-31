"""Offline tests for the opt-in journal Sheets writer (#510).

Uses synthetic workbooks, credentials and temporary local SQLite directories
only; IP sockets are blocked throughout. Covers AC1-AC6, security boundaries,
formula blocking, single batchUpdate semantics, lost-response reconciliation,
literal ``=`` text, private SQLite permissions and schema integrity checks.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from requests.exceptions import Timeout

from portfolio_dashboard import journal_writer
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.journal_writer import (
    DEPOT_TAB_POLICY,
    JOURNAL_CHANGE_LOG_APP_ID,
    JOURNAL_CHANGE_LOG_FILENAME,
    JOURNAL_CHANGE_LOG_SCHEMA_VERSION,
    TRANSACTIONS_TAB_POLICY,
    CellKind,
    JournalCellValue,
    JournalChangeLogError,
    JournalChangeState,
    JournalTabRole,
    JournalWriteGrant,
    JournalWriterConfig,
    JournalWriteRequest,
    JournalWriteStatus,
    RowChange,
    RowWriteMode,
    SheetsJournalWriter,
    SqliteJournalChangeLog,
    TabPolicy,
    date_to_serial,
    load_journal_writer_config,
)
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_parser import SHEET_HEADERS
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    TRANSACTION_COLUMNS,
    parse_day,
    parse_tables,
)
from portfolio_dashboard.sheets_adapter import SHEETS_READONLY_SCOPE
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    _FakeHttpResponse,
    cell_empty,
    cell_formula,
    cell_value,
)

NOW = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 31, 9, 5, tzinfo=UTC)
SHEET_ID = "synthetic-journal-workbook-001"
OTHER_SHEET_ID = "synthetic-journal-workbook-999"
OWNER_REF = compute_owner_ref("https://issuer.example.invalid", "owner-sub-1")
OTHER_OWNER_REF = compute_owner_ref("https://issuer.example.invalid", "other-sub-2")
CHANGE_1 = "1" * 32
CHANGE_2 = "2" * 32
TRADE_DATE = date(2026, 12, 30)
TRADE_SERIAL = date_to_serial(TRADE_DATE)
ISIN_1 = "DE0000000017"

# Synthetic side-tab schemas for offline tests (owner headers are not inferred in code).
PURCHASES_HEADERS = ("datum", "isin", "stueck", "betrag_eur", "notiz")
SALES_HEADERS = ("datum", "name", "google_symbol", "stueck", "betrag_eur", "notiz")
PURCHASES_POLICY = TabPolicy(
    role=JournalTabRole.PURCHASES,
    expected_headers=PURCHASES_HEADERS,
    writable_columns=frozenset(PURCHASES_HEADERS),
    max_rows=500,
    column_count=len(PURCHASES_HEADERS),
    allow_row_append=True,
)
SALES_POLICY = TabPolicy(
    role=JournalTabRole.SALES,
    expected_headers=SALES_HEADERS,
    writable_columns=frozenset(SALES_HEADERS),
    max_rows=500,
    column_count=len(SALES_HEADERS),
    allow_row_append=True,
)
ALL_POLICIES = {
    JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
    JournalTabRole.PURCHASES: PURCHASES_POLICY,
    JournalTabRole.SALES: SALES_POLICY,
    JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
}


def _private_dir(tmp_path: Path, name: str = "private_journal") -> Path:
    store_dir = tmp_path / name
    store_dir.mkdir(mode=0o700, exist_ok=True)
    return store_dir


def _config(
    *,
    enabled: bool = True,
    spreadsheet_id: str = SHEET_ID,
    expected_owner_ref: str | None = OWNER_REF,
    tab_policies=None,
) -> JournalWriterConfig:
    return JournalWriterConfig(
        enabled=enabled,
        spreadsheet_id=spreadsheet_id,
        expected_owner_ref=expected_owner_ref,
        tab_policies=ALL_POLICIES if tab_policies is None else tab_policies,
    )


def _grant(
    *,
    owner_ref: str = OWNER_REF,
    spreadsheet_id: str = SHEET_ID,
    change_id: str = CHANGE_1,
    tool: str = "book_purchase",
) -> JournalWriteGrant:
    return JournalWriteGrant(
        owner_ref=owner_ref,
        spreadsheet_id=spreadsheet_id,
        change_id=change_id,
        tool=tool,
        granted_at=NOW,
    )


def _workbook(
    *,
    tx_rows=None,
    buy_rows=None,
    sell_rows=None,
    depot_rows=None,
    tx_headers=TRANSACTION_COLUMNS,
    buy_headers=PURCHASES_HEADERS,
    sell_headers=SALES_HEADERS,
    depot_headers=SHEET_HEADERS,
) -> dict[str, dict[str, list[list[dict[str, object]]]]]:
    default_depot_row = [
        cell_value("Synthetik AG"),
        cell_value("SYN"),
        cell_value("Aktie"),
        cell_formula('=SUMIF(Transaktionen!C:C,A2,Transaktionen!E:E)', Decimal("10")),
        cell_value("ETR:SYN"),
        cell_value("EUR"),
        cell_formula('=GOOGLEFINANCE(E2)', Decimal("50")),
        cell_formula('=D2*G2', Decimal("500")),
        cell_value(Decimal("400.00")),
        cell_formula('=(H2-I2)/I2', Decimal("0.25")),
        cell_formula('=H2-I2', Decimal("100")),
        cell_value("Demo"),
        cell_formula('=H2/SUM(H:H)', Decimal("1")),
    ]
    return {
        SHEET_ID: {
            "Transaktionen": [
                [cell_value(h) for h in tx_headers],
                *(tx_rows if tx_rows is not None else []),
            ],
            "Käufe": [
                [cell_value(h) for h in buy_headers],
                *(buy_rows if buy_rows is not None else []),
            ],
            "Verkäufe": [
                [cell_value(h) for h in sell_headers],
                *(sell_rows if sell_rows is not None else []),
            ],
            "Depot": [
                [cell_value(h) for h in depot_headers],
                *(depot_rows if depot_rows is not None else [default_depot_row]),
            ],
        }
    }


def _purchase_request(
    *,
    change_id: str = CHANGE_1,
    tool: str = "book_purchase",
    notiz: str = "Kauf Beleg 1",
    invested_before: JournalCellValue | None = None,
    invested_after: Decimal = Decimal("1405.25"),
) -> JournalWriteRequest:
    old_inv = (
        JournalCellValue.from_number(Decimal("400.00"))
        if invested_before is None
        else invested_before
    )
    return JournalWriteRequest(
        change_id=change_id,
        tool=tool,
        rows=(
            RowChange(
                tab=JournalTabRole.TRANSACTIONS,
                row=2,
                mode=RowWriteMode.APPEND_EMPTY,
                after={
                    "txn_id": JournalCellValue.from_text("T00001"),
                    "datum": JournalCellValue.from_date(TRADE_DATE),
                    "isin": JournalCellValue.from_text(ISIN_1),
                    "art": JournalCellValue.from_text("Kauf"),
                    "stueck": JournalCellValue.from_number(Decimal("10")),
                    "kurs_eur": JournalCellValue.from_number(Decimal("100.25")),
                    "gebuehr_eur": JournalCellValue.from_number(Decimal("2.75")),
                    "betrag_eur": JournalCellValue.from_number(Decimal("1005.25")),
                    "notiz": JournalCellValue.from_text(notiz),
                },
            ),
            RowChange(
                tab=JournalTabRole.PURCHASES,
                row=2,
                mode=RowWriteMode.APPEND_EMPTY,
                after={
                    "datum": JournalCellValue.from_date(TRADE_DATE),
                    "isin": JournalCellValue.from_text(ISIN_1),
                    "stueck": JournalCellValue.from_number(Decimal("10")),
                    "betrag_eur": JournalCellValue.from_number(Decimal("1005.25")),
                    "notiz": JournalCellValue.from_text(notiz),
                },
            ),
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=2,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"Investiert (EUR)": old_inv},
                after={"Investiert (EUR)": JournalCellValue.from_number(invested_after)},
            ),
        ),
    )


def _post_requests(session: FakeSheetsSession) -> list[dict[str, object]]:
    return [req for req in session.requests if req["method"] == "POST"]


def _get_requests(session: FakeSheetsSession) -> list[dict[str, object]]:
    return [req for req in session.requests if req["method"] == "GET"]


def test_config_disabled_by_default_and_credential_separation(tmp_path):
    assert SHEETS_READONLY_SCOPE == "https://www.googleapis.com/auth/spreadsheets.readonly"
    assert load_journal_writer_config({}).enabled is False
    assert load_journal_writer_config({"JOURNAL_WRITES_ENABLED": "0"}).enabled is False

    reader_key = tmp_path / "reader.json"
    writer_key = tmp_path / "writer.json"
    reader_key.write_text(json.dumps({"type": "service_account"}), encoding="utf-8")
    writer_key.write_text(json.dumps({"type": "service_account"}), encoding="utf-8")

    # Shares Watchlist writer credentials/sheet confirmation when JOURNAL_WRITER_* unset.
    shared_env = {
        "JOURNAL_WRITES_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "WATCHLIST_WRITER_SHEET_ID": SHEET_ID,
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_key),
        "WATCHLIST_WRITER_CREDENTIALS_FILE": str(writer_key),
        "REPORTS_OIDC_ISSUER": "https://issuer.example.invalid",
        "REPORTS_OIDC_OWNER_SUBJECT": "owner-sub-1",
    }
    cfg = load_journal_writer_config(shared_env)
    assert cfg.enabled is True
    assert cfg.expected_owner_ref == OWNER_REF
    assert SHEET_ID not in repr(cfg)
    assert OWNER_REF not in repr(cfg)

    # Rejects missing/mismatched workbook confirmation (including non-ASCII).
    for bad_sheet in ("", OTHER_SHEET_ID, "ü" * 10):
        env = dict(shared_env, JOURNAL_WRITER_SHEET_ID=bad_sheet)
        if bad_sheet == "":
            env.pop("WATCHLIST_WRITER_SHEET_ID")
        with pytest.raises(ConfigurationError):
            load_journal_writer_config(env)

    # Rejects same path and hardlink to reader credential file.
    with pytest.raises(ConfigurationError):
        load_journal_writer_config(dict(shared_env, JOURNAL_WRITER_CREDENTIALS_FILE=str(reader_key)))
    hardlink = tmp_path / "writer_link.json"
    os.link(reader_key, hardlink)
    with pytest.raises(ConfigurationError):
        load_journal_writer_config(dict(shared_env, JOURNAL_WRITER_CREDENTIALS_FILE=str(hardlink)))

    # Rejects partial OIDC owner settings.
    partial_oidc = dict(shared_env)
    partial_oidc.pop("REPORTS_OIDC_OWNER_SUBJECT")
    with pytest.raises(ConfigurationError):
        load_journal_writer_config(partial_oidc)


def test_ac1_refused_when_disabled_wrong_workbook_changed_header_or_missing_grant(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))
    req = _purchase_request()
    session = FakeSheetsSession(_workbook())

    # 1. Switched off -> refused before any network call.
    disabled_writer = SheetsJournalWriter(_config(enabled=False), session, change_log=log)
    res = disabled_writer.apply(req, grant=_grant())
    assert res.status is JournalWriteStatus.REFUSED
    assert res.reason == "writer_disabled"
    assert session.requests == []

    # 2. Missing change log -> refused before any network call.
    no_log_writer = SheetsJournalWriter(_config(), session, change_log=None)
    assert no_log_writer.apply(req, grant=_grant()).reason == "change_log_required"
    assert session.requests == []

    # 3. Missing grant, wrong owner, wrong workbook, grant mismatch -> refused before any call.
    writer = SheetsJournalWriter(_config(), session, change_log=log)
    assert writer.apply(req, grant=None).reason == "missing_grant"
    assert writer.apply(req, grant=_grant(owner_ref=OTHER_OWNER_REF)).reason == "owner_mismatch"
    assert writer.apply(req, grant=_grant(spreadsheet_id=OTHER_SHEET_ID)).reason == "wrong_workbook"
    assert writer.apply(req, grant=_grant(change_id=CHANGE_2)).reason == "grant_mismatch"
    assert writer.apply(req, grant=_grant(tool="other_tool")).reason == "grant_mismatch"
    assert session.requests == []

    # 4. Unconfigured side tabs refused before any read/write.
    default_writer = SheetsJournalWriter(
        _config(tab_policies={JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY, JournalTabRole.DEPOT: DEPOT_TAB_POLICY}),
        session,
        change_log=log,
    )
    assert default_writer.apply(req, grant=_grant()).reason == "tab_not_configured"
    assert session.requests == []

    # 5. Changed header on Transaktionen, Käufe or Depot -> refused before any write.
    for kwargs in (
        {"tx_headers": ("txn_id", "datum_neu", *TRANSACTION_COLUMNS[2:])},
        {"buy_headers": ("datum", "isin", "stueck", "betrag_eur", "notiz_neu")},
        {"depot_headers": (*SHEET_HEADERS[:8], "Investiert_neu", *SHEET_HEADERS[9:])},
        {"tx_headers": (TRANSACTION_COLUMNS[0], TRANSACTION_COLUMNS[0], *TRANSACTION_COLUMNS[2:])},
    ):
        bad_session = FakeSheetsSession(_workbook(**kwargs))
        bad_writer = SheetsJournalWriter(_config(), bad_session, change_log=log)
        res_hdr = bad_writer.apply(req, grant=_grant())
        assert res_hdr.status is JournalWriteStatus.REFUSED
        assert res_hdr.reason == "changed_headers"
        assert _post_requests(bad_session) == []

    # Formula in header row -> refused before any write.
    hdr_formula_wb = _workbook()
    hdr_formula_wb[SHEET_ID]["Transaktionen"][0][0] = cell_formula('="txn_id"', "txn_id")
    hf_session = FakeSheetsSession(hdr_formula_wb)
    assert SheetsJournalWriter(_config(), hf_session, change_log=log).apply(req, grant=_grant()).reason == "changed_headers"
    assert _post_requests(hf_session) == []

    # Unexpected tab title -> refused before any write.
    tab_session = FakeSheetsSession(_workbook())
    tab_session.unexpected_tab_title = "FremdesBlatt"
    assert SheetsJournalWriter(_config(), tab_session, change_log=log).apply(req, grant=_grant()).reason == "unexpected_tab"
    assert _post_requests(tab_session) == []
    assert log.get(CHANGE_1) is None


def test_ac2_formula_in_target_stops_change_set_and_depot_quantity_is_forbidden(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))

    # 1. TabPolicy itself blocks Depot Anzahl and row append.
    with pytest.raises(ConfigurationError):
        TabPolicy(
            role=JournalTabRole.DEPOT,
            expected_headers=SHEET_HEADERS,
            writable_columns=frozenset({"Anzahl"}),
            max_rows=100,
            column_count=len(SHEET_HEADERS),
            allow_row_append=False,
        )
    with pytest.raises(ConfigurationError):
        TabPolicy(
            role=JournalTabRole.DEPOT,
            expected_headers=SHEET_HEADERS,
            writable_columns=frozenset({"Investiert (EUR)"}),
            max_rows=100,
            column_count=len(SHEET_HEADERS),
            allow_row_append=True,
        )
    with pytest.raises(ConfigurationError):
        TabPolicy(
            role=JournalTabRole.DEPOT,
            expected_headers=SHEET_HEADERS,
            writable_columns=frozenset({"Position"}),
            max_rows=100,
            column_count=len(SHEET_HEADERS),
            allow_row_append=False,
        )

    # 2. Request targeting Depot Anzahl or inserting a new Depot row is refused (0 calls).
    session = FakeSheetsSession(_workbook())
    writer = SheetsJournalWriter(_config(), session, change_log=log)
    for bad_col in ("Anzahl", " anzahl ", "ANZAHL", "Kurs (EUR)"):
        qty_req = JournalWriteRequest(
            change_id=CHANGE_1,
            tool="bad_depot",
            rows=(
                RowChange(
                    tab=JournalTabRole.DEPOT,
                    row=2,
                    mode=RowWriteMode.UPDATE_EXISTING,
                    before={bad_col: JournalCellValue.from_number(Decimal("10"))},
                    after={bad_col: JournalCellValue.from_number(Decimal("20"))},
                ),
            ),
        )
        res_qty = writer.apply(qty_req, grant=_grant(tool="bad_depot"))
        assert res_qty.status is JournalWriteStatus.REFUSED
        assert res_qty.reason == "forbidden_column"
    assert session.requests == []

    depot_append_req = JournalWriteRequest(
        change_id=CHANGE_1,
        tool="insert_depot",
        rows=(
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=3,
                mode=RowWriteMode.APPEND_EMPTY,
                after={"Investiert (EUR)": JournalCellValue.from_number(Decimal("100"))},
            ),
        ),
    )
    assert writer.apply(depot_append_req, grant=_grant(tool="insert_depot")).reason == "depot_insert_forbidden"

    # Updating Investiert (EUR) on a non-existent empty Depot row is also refused.
    depot_blank_row_req = JournalWriteRequest(
        change_id=CHANGE_1,
        tool="insert_depot",
        rows=(
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=3,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"Investiert (EUR)": JournalCellValue.empty()},
                after={"Investiert (EUR)": JournalCellValue.from_number(Decimal("100"))},
            ),
        ),
    )
    assert writer.apply(depot_blank_row_req, grant=_grant(tool="insert_depot")).reason == "depot_insert_forbidden"
    assert _post_requests(session) == []

    # 3. Formula in ANY cell of target append row (even untouched col) stops whole change set.
    tx_formula_row = [cell_empty() for _ in TRANSACTION_COLUMNS]
    tx_formula_row[11] = cell_formula('="auto"', "auto")
    f1_session = FakeSheetsSession(_workbook(tx_rows=[tx_formula_row]))
    res_f1 = SheetsJournalWriter(_config(), f1_session, change_log=log).apply(
        _purchase_request(), grant=_grant()
    )
    assert res_f1.status is JournalWriteStatus.REFUSED
    assert res_f1.reason == "formula_in_target"
    assert _post_requests(f1_session) == []
    assert f1_session.workbooks[SHEET_ID]["Käufe"] == [[cell_value(h) for h in PURCHASES_HEADERS]]

    # 4. Formula in Depot Investiert (EUR) cell stops whole change set.
    wb_depot_formula = _workbook()
    wb_depot_formula[SHEET_ID]["Depot"][1][8] = cell_formula('=SUMIF(Käufe!B:B,A2,Käufe!D:D)', Decimal("400"))
    f2_session = FakeSheetsSession(wb_depot_formula)
    res_f2 = SheetsJournalWriter(_config(), f2_session, change_log=log).apply(
        _purchase_request(), grant=_grant()
    )
    assert res_f2.status is JournalWriteStatus.REFUSED
    assert res_f2.reason == "formula_in_target"
    assert _post_requests(f2_session) == []
    assert len(f2_session.workbooks[SHEET_ID]["Transaktionen"]) == 1

    # 5. Tampering an untouched formula in Depot during POST marks the log unklar,
    # and subsequent reconcile()/apply() must not auto-clear it to written.
    tamper_session = FakeSheetsSession(_workbook())
    tamper_session.tamper_formula_on_post = ("Depot", 2, 3, "=999")
    tamper_writer = SheetsJournalWriter(_config(), tamper_session, change_log=log)
    res_tamper = tamper_writer.apply(_purchase_request(), grant=_grant())
    assert res_tamper.status is JournalWriteStatus.UNKNOWN
    assert res_tamper.reason == "formula_not_preserved"
    assert log.get(CHANGE_1).state is JournalChangeState.UNKNOWN
    tamper_session.tamper_formula_on_post = None
    posts_before_rec = len(_post_requests(tamper_session))
    rec_tamper = tamper_writer.reconcile(CHANGE_1, "book_purchase", grant=_grant())
    assert rec_tamper.status is JournalWriteStatus.UNKNOWN
    assert rec_tamper.reason == "formula_not_preserved"
    assert log.get(CHANGE_1).state is JournalChangeState.UNKNOWN
    assert tamper_writer.apply(_purchase_request(), grant=_grant()).reason == "formula_not_preserved"
    assert len(_post_requests(tamper_session)) == posts_before_rec


def test_ac3_synthetic_purchase_writes_three_tabs_in_one_batch_with_numbers_and_dates(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))
    wb = _workbook(
        tx_rows=[[cell_empty(), {"effectiveFormat": {"numberFormat": {"type": "DATE"}}}]],
    )
    session = FakeSheetsSession(wb)
    writer = SheetsJournalWriter(_config(), session, change_log=log, clock=lambda: NOW)

    res = writer.apply(_purchase_request(), grant=_grant())
    assert res.status is JournalWriteStatus.WRITTEN
    assert res.state is JournalChangeState.WRITTEN
    assert res.reason == "written"
    assert res.retryable is False
    assert "written" in repr(res)

    # Exactly 1 POST (values:batchUpdate, RAW, JSON-serializable, no append) + 2 GETs.
    posts = _post_requests(session)
    assert len(posts) == 1
    assert len(_get_requests(session)) == 2
    assert "/values:batchUpdate" in posts[0]["url"]
    assert ":append" not in posts[0]["url"]
    body = posts[0]["json"]
    assert body["valueInputOption"] == "RAW"
    json.dumps(body)  # must contain only native JSON types (no raw Decimal/date)

    # Check exact stored cells: numbers as numbers, dates as Sheet serial numbers, DATE format kept.
    tx_row = session.workbooks[SHEET_ID]["Transaktionen"][1]
    assert tx_row[0]["userEnteredValue"] == {"stringValue": "T00001"}
    assert tx_row[1]["userEnteredValue"] == {"numberValue": TRADE_SERIAL}
    assert tx_row[1]["effectiveFormat"] == {"numberFormat": {"type": "DATE"}}
    assert parse_day(tx_row[1]["effectiveValue"]["numberValue"]) == TRADE_DATE
    assert tx_row[4]["userEnteredValue"] == {"numberValue": 10}
    assert tx_row[5]["userEnteredValue"] == {"numberValue": Decimal("100.25")}
    assert tx_row[6]["userEnteredValue"] == {"numberValue": Decimal("2.75")}
    assert tx_row[8]["userEnteredValue"] == {"numberValue": Decimal("1005.25")}

    buy_row = session.workbooks[SHEET_ID]["Käufe"][1]
    assert buy_row[0]["userEnteredValue"] == {"numberValue": TRADE_SERIAL}
    assert buy_row[3]["userEnteredValue"] == {"numberValue": Decimal("1005.25")}

    depot_row = session.workbooks[SHEET_ID]["Depot"][1]
    assert depot_row[8]["userEnteredValue"] == {"numberValue": Decimal("1405.25")}
    assert depot_row[3]["userEnteredValue"]["formulaValue"].startswith("=SUMIF(")

    # Written Transaktionen row parses cleanly via sheet_tables.parse_tables.
    raw_tx_grid = [
        [c.get("effectiveValue", {}).get("stringValue", c.get("effectiveValue", {}).get("numberValue")) for c in row]
        for row in session.workbooks[SHEET_ID]["Transaktionen"]
    ]
    tables = parse_tables([list(INSTRUMENT_COLUMNS)], raw_tx_grid, [["isin", "datum", "kurs_eur"]])
    assert len(tables.transactions) == 1
    assert tables.transactions[0].day == TRADE_DATE
    assert tables.transactions[0].quantity == Decimal("10")
    assert tables.transactions[0].amount_eur == Decimal("1005.25")

    # Repeating the same change_id after WRITTEN makes zero POST requests; a different plan conflicts.
    repeat = writer.apply(_purchase_request(), grant=_grant())
    assert repeat.status is JournalWriteStatus.ALREADY_WRITTEN
    assert repeat.state is JournalChangeState.WRITTEN
    assert len(_post_requests(session)) == 1
    gets_before_conflict = len(_get_requests(session))
    conflict = writer.apply(_purchase_request(notiz="Abweichend"), grant=_grant())
    assert conflict.status is JournalWriteStatus.REFUSED
    assert conflict.reason == "change_id_conflict"
    assert len(_get_requests(session)) == gets_before_conflict
    assert len(_post_requests(session)) == 1


def test_update_existing_reordered_headers_sales_tab_and_value_validation(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))
    reordered_tx = tuple(reversed(TRANSACTION_COLUMNS))
    reordered_depot = ("Investiert (EUR)", *(h for h in SHEET_HEADERS if h != "Investiert (EUR)"))
    depot_row = [
        cell_value(Decimal("100.00")),
        cell_value("Synthetik AG"),
        cell_value("SYN"),
        cell_value("Aktie"),
        cell_formula("=10", Decimal("10")),
        cell_value("ETR:SYN"),
        cell_value("EUR"),
        cell_value(Decimal("50")),
        cell_value(Decimal("500")),
        cell_empty(),
        cell_empty(),
        cell_value("Demo"),
        cell_empty(),
    ]
    session = FakeSheetsSession(_workbook(
        tx_headers=reordered_tx,
        depot_headers=reordered_depot,
        depot_rows=[depot_row],
    ))
    writer = SheetsJournalWriter(_config(), session, change_log=log)

    # Append sale + update Investiert (EUR) at column A (reordered!) while Anzahl is untouched.
    sale_req = JournalWriteRequest(
        change_id=CHANGE_1,
        tool="book_sale",
        rows=(
            RowChange(
                tab=JournalTabRole.SALES,
                row=2,
                mode=RowWriteMode.APPEND_EMPTY,
                after={
                    "datum": JournalCellValue.from_date(TRADE_DATE),
                    "name": JournalCellValue.from_text("Synthetik AG"),
                    "google_symbol": JournalCellValue.from_text("ETR:SYN"),
                    "stueck": JournalCellValue.from_number(Decimal("2")),
                    "betrag_eur": JournalCellValue.from_number(Decimal("120.50")),
                    "notiz": JournalCellValue.from_text("Teilverkauf"),
                },
            ),
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=2,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"Investiert (EUR)": JournalCellValue.from_number(Decimal("100.00"))},
                after={"Investiert (EUR)": JournalCellValue.from_number(Decimal("80.00"))},
            ),
        ),
    )
    assert writer.apply(sale_req, grant=_grant(tool="book_sale")).status is JournalWriteStatus.WRITTEN
    assert session.workbooks[SHEET_ID]["Depot"][1][0]["effectiveValue"] == {"numberValue": Decimal("80")}
    assert session.workbooks[SHEET_ID]["Depot"][1][4]["userEnteredValue"] == {"formulaValue": "=10"}

    # Update existing cell on Verkäufe including clearing notiz to empty.
    clear_req = JournalWriteRequest(
        change_id=CHANGE_2,
        tool="clear_note",
        rows=(
            RowChange(
                tab=JournalTabRole.SALES,
                row=2,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"notiz": JournalCellValue.from_text("Teilverkauf")},
                after={"notiz": JournalCellValue.empty()},
            ),
        ),
    )
    assert writer.apply(clear_req, grant=_grant(change_id=CHANGE_2, tool="clear_note")).status is JournalWriteStatus.WRITTEN
    assert session.workbooks[SHEET_ID]["Verkäufe"][1][5]["effectiveValue"] == {"stringValue": ""}

    # Before mismatch -> conflict, no POST.
    mismatch_req = JournalWriteRequest(
        change_id="3" * 32,
        tool="bad_before",
        rows=(
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=2,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"Investiert (EUR)": JournalCellValue.from_number(Decimal("999.00"))},
                after={"Investiert (EUR)": JournalCellValue.from_number(Decimal("1.00"))},
            ),
        ),
    )
    assert writer.apply(mismatch_req, grant=_grant(change_id="3" * 32, tool="bad_before")).reason == "before_mismatch"

    # Typed value guards reject bool, float, datetime, non-finite Decimal and precision loss.
    for bad in (
        lambda: JournalCellValue.from_number(True),  # type: ignore[arg-type]
        lambda: JournalCellValue.from_number(1.25),  # type: ignore[arg-type]
        lambda: JournalCellValue.from_number(Decimal("NaN")),
        lambda: JournalCellValue.from_number(Decimal("0.123456789012345678901")),
        lambda: JournalCellValue.from_date(NOW),  # type: ignore[arg-type]
        lambda: JournalCellValue.from_date(date(1899, 12, 30)),
        lambda: JournalCellValue.from_text("bad\nline"),
        lambda: JournalCellValue.from_text(" padded "),
        lambda: JournalCellValue.from_text(""),
    ):
        with pytest.raises(ValueError):
            bad()

    # No-op update (before == after) and EMPTY in APPEND_EMPTY refused before any call.
    before_count = len(session.requests)
    noop_req = JournalWriteRequest(
        change_id="4" * 32,
        tool="noop",
        rows=(
            RowChange(
                tab=JournalTabRole.DEPOT,
                row=2,
                mode=RowWriteMode.UPDATE_EXISTING,
                before={"Investiert (EUR)": JournalCellValue.from_number(Decimal("80.00"))},
                after={"Investiert (EUR)": JournalCellValue.from_number(Decimal("80.00"))},
            ),
        ),
    )
    assert writer.apply(noop_req, grant=_grant(change_id="4" * 32, tool="noop")).reason == "invalid_request"
    empty_append = JournalWriteRequest(
        change_id="5" * 32,
        tool="empty_append",
        rows=(
            RowChange(
                tab=JournalTabRole.TRANSACTIONS,
                row=2,
                mode=RowWriteMode.APPEND_EMPTY,
                after={"notiz": JournalCellValue.empty()},
            ),
        ),
    )
    assert writer.apply(empty_append, grant=_grant(change_id="5" * 32, tool="empty_append")).reason == "invalid_request"
    assert len(session.requests) == before_count


def test_ac4_lost_response_reconciliation_all_none_and_some(tmp_path):
    # Case 1: All cells committed before response loss -> next read marks geschrieben.
    log1 = SqliteJournalChangeLog(_private_dir(tmp_path, "log1"))
    s1 = FakeSheetsSession(_workbook())
    s1.drop_post_response = True
    w1 = SheetsJournalWriter(_config(), s1, change_log=log1, clock=lambda: NOW)
    res1 = w1.apply(_purchase_request(), grant=_grant())
    assert res1.status is JournalWriteStatus.UNKNOWN
    assert res1.state is JournalChangeState.UNKNOWN
    assert res1.retryable is False
    assert log1.get(CHANGE_1).state is JournalChangeState.UNKNOWN

    s1.drop_post_response = False
    posts_before = len(_post_requests(s1))
    rec1 = w1.reconcile(CHANGE_1, "book_purchase", grant=_grant())
    assert rec1.status is JournalWriteStatus.ALREADY_WRITTEN
    assert rec1.state is JournalChangeState.WRITTEN
    assert log1.get(CHANGE_1).state is JournalChangeState.WRITTEN
    assert len(_post_requests(s1)) == posts_before
    assert w1.apply(_purchase_request(), grant=_grant()).status is JournalWriteStatus.ALREADY_WRITTEN
    assert len(_post_requests(s1)) == posts_before

    # Case 2: No cells written before timeout -> next read marks geplant (safe to repeat), retry writes once.
    log2 = SqliteJournalChangeLog(_private_dir(tmp_path, "log2"))
    s2 = FakeSheetsSession(_workbook())

    def fail_before_apply(_count):
        raise Timeout("lost before write")

    s2.post_hook = fail_before_apply
    w2 = SheetsJournalWriter(_config(), s2, change_log=log2, clock=lambda: NOW)
    res2 = w2.apply(_purchase_request(), grant=_grant())
    assert res2.status is JournalWriteStatus.UNKNOWN
    assert log2.get(CHANGE_1).state is JournalChangeState.UNKNOWN

    s2.post_hook = None
    rec2 = w2.reconcile(CHANGE_1, "book_purchase", grant=_grant())
    assert rec2.status is JournalWriteStatus.SAFE_TO_REPEAT
    assert rec2.state is JournalChangeState.PLANNED
    assert rec2.safe_to_repeat is True
    assert rec2.retryable is True
    assert log2.get(CHANGE_1).state is JournalChangeState.PLANNED

    retry2 = w2.apply(_purchase_request(), grant=_grant())
    assert retry2.status is JournalWriteStatus.WRITTEN
    assert log2.get(CHANGE_1).state is JournalChangeState.WRITTEN
    assert len(_post_requests(s2)) == 2

    # Case 3: Partial write (only first entry applied) + lost response -> unklar, German hint, no auto-repair.
    log3 = SqliteJournalChangeLog(_private_dir(tmp_path, "log3"))
    s3 = FakeSheetsSession(_workbook())
    s3.apply_only_first_entries = 1
    s3.drop_post_response = True
    w3 = SheetsJournalWriter(_config(), s3, change_log=log3, clock=lambda: NOW)
    res3 = w3.apply(_purchase_request(), grant=_grant())
    assert res3.status is JournalWriteStatus.UNKNOWN

    s3.apply_only_first_entries = None
    s3.drop_post_response = False
    posts_before_3 = len(_post_requests(s3))
    rec3 = w3.reconcile(CHANGE_1, "book_purchase", grant=_grant())
    assert rec3.status is JournalWriteStatus.UNKNOWN
    assert rec3.state is JournalChangeState.UNKNOWN
    assert rec3.safe_to_repeat is False
    assert rec3.retryable is False
    assert "Teil" in rec3.message and "keine automatische reparatur" in rec3.message.lower()
    assert len(_post_requests(s3)) == posts_before_3
    saved3 = log3.get(CHANGE_1)
    assert saved3.state is JournalChangeState.UNKNOWN
    assert saved3.hint == rec3.message
    # Calling apply() again also reconciles read-only and never repairs automatically.
    assert w3.apply(_purchase_request(), grant=_grant()).status is JournalWriteStatus.UNKNOWN
    assert w3.apply(_purchase_request(notiz="Fremd"), grant=_grant()).reason == "change_id_conflict"
    assert len(_post_requests(s3)) == posts_before_3
    # Käufe row 2 stayed untouched (empty).
    assert len(s3.workbooks[SHEET_ID]["Käufe"]) == 1


def test_http_errors_response_mismatch_and_planned_crash_recovery(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))
    s = FakeSheetsSession(_workbook())
    w = SheetsJournalWriter(_config(), s, change_log=log, clock=lambda: NOW)

    # HTTP 403 pre-commit rejection keeps geplant and safe_to_repeat=True.
    s.post_hook = lambda _n: _FakeHttpResponse(403, {})
    res_403 = w.apply(_purchase_request(), grant=_grant())
    assert res_403.status is JournalWriteStatus.REFUSED
    assert res_403.state is JournalChangeState.PLANNED
    assert res_403.safe_to_repeat is True

    # Different plan with same change_id is refused.
    diff_req = _purchase_request(notiz="Andere Notiz")
    assert w.apply(diff_req, grant=_grant()).reason == "change_id_conflict"

    # HTTP 503 marks unklar.
    s.post_hook = lambda _n: _FakeHttpResponse(503, {})
    res_503 = w.apply(_purchase_request(change_id=CHANGE_2), grant=_grant(change_id=CHANGE_2))
    assert res_503.status is JournalWriteStatus.UNKNOWN
    assert log.get(CHANGE_2).state is JournalChangeState.UNKNOWN

    # Corrupted updatedRange marks unklar.
    s_bad = FakeSheetsSession(_workbook())
    s_bad.corrupt_updated_range = "'Transaktionen'!Z99"
    log_bad = SqliteJournalChangeLog(_private_dir(tmp_path, "log_bad"))
    res_bad = SheetsJournalWriter(_config(), s_bad, change_log=log_bad).apply(
        _purchase_request(), grant=_grant()
    )
    assert res_bad.status is JournalWriteStatus.UNKNOWN
    assert res_bad.reason == "write_response_mismatch"

    # Readback failure marks unklar.
    s_rb = FakeSheetsSession(_workbook())
    s_rb.get_hook = lambda n: _FakeHttpResponse(500, {}) if n >= 3 else None
    log_rb = SqliteJournalChangeLog(_private_dir(tmp_path, "log_rb"))
    res_rb = SheetsJournalWriter(_config(), s_rb, change_log=log_rb).apply(
        _purchase_request(), grant=_grant()
    )
    assert res_rb.status is JournalWriteStatus.UNKNOWN
    assert res_rb.reason == "readback_failed"

    # Simulated crash: SQLite stayed geplant while all Sheet cells already reflect after.
    s_crash = FakeSheetsSession(_workbook())
    log_crash = SqliteJournalChangeLog(_private_dir(tmp_path, "log_crash"))
    s_crash.post_hook = lambda _n: _FakeHttpResponse(403, {})
    w_crash = SheetsJournalWriter(_config(), s_crash, change_log=log_crash)
    assert w_crash.apply(_purchase_request(), grant=_grant()).state is JournalChangeState.PLANNED
    # Now mutate the sheet as if the crashed write had succeeded.
    s_crash.post_hook = None
    s_crash.workbooks[SHEET_ID]["Transaktionen"].append([
        cell_value("T00001"), cell_value(TRADE_SERIAL), cell_value(ISIN_1), cell_value("Kauf"),
        cell_value(Decimal("10")), cell_value(Decimal("100.25")), cell_value(Decimal("2.75")),
        cell_empty(), cell_value(Decimal("1005.25")), cell_empty(), cell_empty(),
        cell_value("Kauf Beleg 1"),
    ])
    s_crash.workbooks[SHEET_ID]["Käufe"].append([
        cell_value(TRADE_SERIAL), cell_value(ISIN_1), cell_value(Decimal("10")),
        cell_value(Decimal("1005.25")), cell_value("Kauf Beleg 1"),
    ])
    s_crash.workbooks[SHEET_ID]["Depot"][1][8] = cell_value(Decimal("1405.25"))
    posts_before = len(_post_requests(s_crash))
    crash_res = w_crash.apply(_purchase_request(), grant=_grant())
    assert crash_res.status is JournalWriteStatus.ALREADY_WRITTEN
    assert log_crash.get(CHANGE_1).state is JournalChangeState.WRITTEN
    assert len(_post_requests(s_crash)) == posts_before

    # PLANNED retry blocked by an unrelated non-empty cell must not overwrite hint with safe_to_repeat.
    s_blocked = FakeSheetsSession(_workbook())
    log_blocked = SqliteJournalChangeLog(_private_dir(tmp_path, "log_blocked"))
    s_blocked.post_hook = lambda _n: _FakeHttpResponse(403, {})
    w_blocked = SheetsJournalWriter(_config(), s_blocked, change_log=log_blocked)
    assert w_blocked.apply(_purchase_request(), grant=_grant()).state is JournalChangeState.PLANNED
    hint_before = log_blocked.get(CHANGE_1).hint
    s_blocked.post_hook = None
    unrelated_row = [cell_empty() for _ in TRANSACTION_COLUMNS]
    unrelated_row[9] = cell_value("Fremdeinwurf")
    s_blocked.workbooks[SHEET_ID]["Transaktionen"].append(unrelated_row)
    blocked_res = w_blocked.apply(_purchase_request(), grant=_grant())
    assert blocked_res.status is JournalWriteStatus.CONFLICT
    assert blocked_res.reason == "row_not_empty"
    assert log_blocked.get(CHANGE_1).state is JournalChangeState.PLANNED
    assert log_blocked.get(CHANGE_1).hint == hint_before


def test_ac5_text_starting_with_equals_stays_literal_and_eval_bug_is_caught(tmp_path):
    log = SqliteJournalChangeLog(_private_dir(tmp_path))
    session = FakeSheetsSession(_workbook())
    writer = SheetsJournalWriter(_config(), session, change_log=log)
    formula_like = "=SUM(A1:A99)"
    req = _purchase_request(notiz=formula_like)

    res = writer.apply(req, grant=_grant())
    assert res.status is JournalWriteStatus.WRITTEN
    note_cell = session.workbooks[SHEET_ID]["Transaktionen"][1][11]
    assert note_cell["userEnteredValue"] == {"stringValue": formula_like}
    assert note_cell["effectiveValue"] == {"stringValue": formula_like}
    assert "formulaValue" not in note_cell["userEnteredValue"]

    # Broken transport evaluating '=' as a formula triggers unklar.
    bug_log = SqliteJournalChangeLog(_private_dir(tmp_path, "log_bug"))
    bug_session = FakeSheetsSession(_workbook())
    bug_session.evaluate_formula_bug = True
    bug_res = SheetsJournalWriter(_config(), bug_session, change_log=bug_log).apply(
        _purchase_request(notiz=formula_like), grant=_grant()
    )
    assert bug_res.status is JournalWriteStatus.UNKNOWN
    assert bug_res.reason == "partial_write_unknown"
    assert bug_log.get(CHANGE_1).state is JournalChangeState.UNKNOWN


def test_ac6_private_log_survives_restart_permissions_locations_and_constraints(tmp_path):
    # 1. Survives restart with exact typed Decimal, date and '=...' text; mode 0600 / dir 0700.
    log_dir = _private_dir(tmp_path, "persist_log")
    log = SqliteJournalChangeLog(log_dir)
    session = FakeSheetsSession(_workbook())
    req = _purchase_request(notiz="=1+1")
    res = SheetsJournalWriter(_config(), session, change_log=log, clock=lambda: NOW).apply(
        req, grant=_grant()
    )
    assert res.status is JournalWriteStatus.WRITTEN
    db_file = log_dir / JOURNAL_CHANGE_LOG_FILENAME
    assert stat.S_IMODE(log_dir.lstat().st_mode) == 0o700
    assert stat.S_IMODE(db_file.lstat().st_mode) == 0o600

    restarted = SqliteJournalChangeLog(log_dir)
    records = restarted.list_changes(limit=10)
    assert len(records) == 1
    rec = records[0]
    assert rec.change_id == CHANGE_1
    assert rec.created_at == NOW
    assert rec.updated_at == NOW
    assert rec.tool == "book_purchase"
    assert rec.state is JournalChangeState.WRITTEN
    assert SHEET_ID not in rec.spreadsheet_id_hash
    assert len(rec.spreadsheet_id_hash) == 64
    after_by_key = {(c.tab, c.column): c.value for c in rec.cells_after}
    assert after_by_key[(JournalTabRole.TRANSACTIONS, "datum")].kind is CellKind.DATE
    assert after_by_key[(JournalTabRole.TRANSACTIONS, "datum")].day == TRADE_DATE
    assert after_by_key[(JournalTabRole.TRANSACTIONS, "betrag_eur")].number == Decimal("1005.25")
    assert after_by_key[(JournalTabRole.TRANSACTIONS, "notiz")].text == "=1+1"
    before_by_key = {(c.tab, c.column): c.value for c in rec.cells_before}
    assert before_by_key[(JournalTabRole.DEPOT, "Investiert (EUR)")].number == Decimal("400.00")
    assert before_by_key[(JournalTabRole.TRANSACTIONS, "txn_id")].kind is CellKind.EMPTY
    assert "SqliteJournalChangeLog()" == repr(restarted)

    # 2. Forbidden locations: relative path, snapshot, public, static, manifest.json, forbidden_roots.
    with pytest.raises(JournalChangeLogError) as rel_err:
        SqliteJournalChangeLog("relative/path")
    assert rel_err.value.code == "path"

    snapshot_dir = _private_dir(tmp_path, "demo.snapshot")
    public_dir = _private_dir(tmp_path, "public")
    static_dir = _private_dir(tmp_path, "static")
    manifest_dir = _private_dir(tmp_path, "manifest_holder")
    (manifest_dir / "manifest.json").write_text("{}", encoding="utf-8")
    custom_forbidden = _private_dir(tmp_path, "custom_forbidden")
    checkout_dir = Path(__file__).resolve().parents[1] / "journal_log_tmp"
    for forbidden, extra in (
        (snapshot_dir, ()),
        (public_dir, ()),
        (static_dir, ()),
        (manifest_dir, ()),
        (custom_forbidden, (custom_forbidden,)),
        (checkout_dir, ()),
    ):
        with pytest.raises(JournalChangeLogError) as exc:
            SqliteJournalChangeLog(forbidden, forbidden_roots=extra).get(CHANGE_1)
        assert exc.value.code == "path"

    # 3. Loose permissions, symlinks and hardlinks are rejected.
    wide_dir = tmp_path / "wide_dir"
    wide_dir.mkdir()
    wide_dir.chmod(0o755)  # The umask (0077 in the nightly update) would narrow a mkdir mode.
    with pytest.raises(JournalChangeLogError) as perm_err:
        SqliteJournalChangeLog(wide_dir).get(CHANGE_1)
    assert perm_err.value.code == "permissions"

    wide_file_dir = _private_dir(tmp_path, "wide_file_dir")
    wide_db = wide_file_dir / JOURNAL_CHANGE_LOG_FILENAME
    wide_db.write_bytes(b"")
    os.chmod(wide_db, 0o644)
    with pytest.raises(JournalChangeLogError) as file_perm_err:
        SqliteJournalChangeLog(wide_file_dir).get(CHANGE_1)
    assert file_perm_err.value.code == "permissions"

    sym_dir = tmp_path / "symlink_dir"
    os.symlink(log_dir, sym_dir)
    with pytest.raises(JournalChangeLogError) as sym_err:
        SqliteJournalChangeLog(sym_dir).get(CHANGE_1)
    assert sym_err.value.code == "permissions"

    # 4. Schema metadata, CHECK integrity constraints and incompatible DB refusal.
    conn = sqlite3.connect(db_file)
    assert conn.execute("PRAGMA application_id").fetchone()[0] == JOURNAL_CHANGE_LOG_APP_ID
    assert conn.execute("PRAGMA user_version").fetchone()[0] == JOURNAL_CHANGE_LOG_SCHEMA_VERSION
    assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    for bad_sql in (
        "INSERT INTO journal_changes VALUES ('BAD', 't', 't', 'tool', '" + "a" * 64 + "', '[]', '[]', 'geplant', '')",
        "INSERT INTO journal_changes VALUES ('" + "f" * 32 + "', 't', 't', 'tool', '" + "a" * 64 + "', '[]', '[]', 'falsch', '')",
        "INSERT INTO journal_changes VALUES ('" + "e" * 32 + "', 't', 't', 'tool', '" + "a" * 64 + "', '{bad', '[]', 'geplant', '')",
        "INSERT INTO journal_changes VALUES ('" + "d" * 32 + "', 't', 't', 'tool', 'short', '[]', '[]', 'geplant', '')",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(bad_sql)
    # Corrupt JSON row detected strictly on read.
    conn.execute(
        "UPDATE journal_changes SET cells_after_json = '{}' WHERE change_id = ?",
        (CHANGE_1,),
    )
    conn.commit()
    conn.close()
    with pytest.raises(JournalChangeLogError) as corrupt_err:
        restarted.get(CHANGE_1)
    assert corrupt_err.value.code == "corrupt"

    # Uninitialized DB with foreign view or wrong schema version is rejected unchanged.
    foreign_dir = _private_dir(tmp_path, "foreign_db")
    foreign_db = foreign_dir / JOURNAL_CHANGE_LOG_FILENAME
    fconn = sqlite3.connect(foreign_db)
    fconn.execute("CREATE VIEW foreign_view AS SELECT 1 AS ok")
    fconn.commit()
    fconn.close()
    os.chmod(foreign_db, 0o600)
    with pytest.raises(JournalChangeLogError) as incompat_err:
        SqliteJournalChangeLog(foreign_dir).get(CHANGE_1)
    assert incompat_err.value.code == "incompatible"
    fconn = sqlite3.connect(foreign_db)
    assert fconn.execute("PRAGMA application_id").fetchone()[0] == 0
    assert fconn.execute("PRAGMA user_version").fetchone()[0] == 0
    fconn.close()

    wrong_ver_dir = _private_dir(tmp_path, "wrong_ver_db")
    wrong_ver_db = wrong_ver_dir / JOURNAL_CHANGE_LOG_FILENAME
    vconn = sqlite3.connect(wrong_ver_db)
    vconn.execute(f"PRAGMA application_id = {JOURNAL_CHANGE_LOG_APP_ID}")
    vconn.execute("PRAGMA user_version = 99")
    vconn.commit()
    vconn.close()
    os.chmod(wrong_ver_db, 0o600)
    with pytest.raises(JournalChangeLogError) as ver_err:
        SqliteJournalChangeLog(wrong_ver_dir).get(CHANGE_1)
    assert ver_err.value.code == "incompatible"
    assert journal_writer.JOURNAL_CHANGE_LOG_SCHEMA_VERSION == 1
