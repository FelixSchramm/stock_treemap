"""Offline tests for bookings with a private tab layout (#659).

Covers the strict layout file, combined bookings across ``Transaktionen``, side
tab and ``Depot``, copied formulas, typed-in dates, refusals before any write,
corrections, undo and lost responses. The workbook follows the synthetic example
``deploy/journal-layout.example.json``: renamed tabs, extra columns, total rows
and formula columns in the sale tab.
"""

from __future__ import annotations

import json
from copy import deepcopy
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
    ISIN_B,
    OWNER_ISSUER,
    OWNER_REF,
    OWNER_SUBJECT,
    SHEET_ID,
    _call_tool,
    _fake_journal_reader,
    _new_position_workbook,
    _post_count,
    _settings,
    _tx_row,
)

from portfolio_dashboard.journal_layout import JournalLayoutError, load_journal_layout
from portfolio_dashboard.journal_writer import (
    JournalCellValue,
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
    date_to_serial,
)
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.booking_tools import (
    COMMIT_TOOL_NAME,
    JOURNAL_CHANGED_MESSAGE,
    BookingService,
)
from portfolio_dashboard.mcp_server.server import create_mcp_app
from portfolio_dashboard.models import InstrumentType, PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.sheet_tables import InstrumentRecord, Tables
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    _FakeHttpResponse,
    cell_formula,
    cell_value,
)

EXAMPLE = Path(__file__).parents[1] / "deploy" / "journal-layout.example.json"
PURCHASES, SALES, DEPOT = "Beispiel Zugänge", "Beispiel Abgänge", "Beispiel Bestand"
ISIN_C = "XX0000000003"
NAMES = {ISIN_A: ("Alpha AG", "ETR:ALP"), ISIN_B: ("Beta AG", "ETR:BET")}
DATE_FORMAT = {"effectiveFormat": {"numberFormat": {"type": "DATE"}}}


def write_layout(tmp_path: Path, data: object | None = None, *, text: str | None = None) -> Path:
    """Store a layout file with private rights, by default the repository example."""
    folder = tmp_path / "layout"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "journal-layout.json"
    if text is None:
        text = EXAMPLE.read_text("utf-8") if data is None else json.dumps(data)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def layout_policies(tmp_path: Path):
    """Return the writer policies of the synthetic example layout."""
    return load_journal_layout(str(write_layout(tmp_path)))


def sale_row(row: int, *, name: str, symbol: str, day: date) -> list[dict[str, object]]:
    """Build one existing sale with the formulas the owner filled in."""
    return [
        cell_value(date_to_serial(day)), cell_value(name), cell_value(symbol), cell_value(1),
        cell_value(50), cell_value(40), cell_value("beleg"), cell_value(0),
        cell_formula(f"=E{row}-F{row}-H{row}", 10), cell_formula(f"=I{row}/$F{row}", 0), {}, {},
    ]


def layout_workbook(
    positions: list[tuple[str, str, int, int]] | None = None,
    isins: tuple[str, ...] = (ISIN_A, ISIN_B),
) -> dict[str, list[list[dict[str, object]]]]:
    """Build the synthetic workbook of the example layout.

    ``Depot`` is renamed, has two extra columns and a total row. Its total row and the
    benchmark below carry an ISIN to prove they never count as positions.
    """
    workbook = _new_position_workbook(
        depot_positions=positions or [("Alpha AG", "ETR:ALP", 10, 201), ("Beta AG", "ETR:BET", 5, 101)]
    )
    depot = workbook.pop("Depot")
    depot[0] += [cell_value("Handelsplatz"), cell_value("Wertpapierkennung")]
    for row, isin in zip(depot[9:], isins):
        row += [cell_value("XETRA"), cell_value(isin)]
    depot[-1] += [{}, cell_value(isins[0])]
    depot.append([cell_value("Vergleich"), *[{} for _ in range(13)], cell_value(isins[0])])
    layout = json.loads(EXAMPLE.read_text("utf-8"))
    purchases = [
        [cell_value(header) for header in layout["purchases"]["headers"]],
        [
            cell_formula("=DATE(2026;6;1)", date_to_serial(date(2026, 6, 1))), cell_value(ISIN_A),
            cell_value("Alpha AG"), cell_value(10), cell_value(20), cell_value(1),
            cell_value(201), cell_value("REF-001"), {},
        ],
        *[[] for _ in range(12)],
        [cell_value("Summe"), {}, {}, {}, {}, {}, cell_formula("=SUM(G2:G14)", 201)],
    ]
    sales = [
        [cell_value(header or None) for header in layout["sales"]["headers"]],
        sale_row(2, name="Altbestand", symbol="ETR:ALT", day=date(2026, 1, 15)),
        *[[] for _ in range(12)],
        [{}, cell_value("Gesamt"), {}, {}, *[cell_formula(f"=SUM({c}2:{c}14)", 0) for c in "EFGHI"]],
    ]
    return {**workbook, DEPOT: depot, PURCHASES: purchases, SALES: sales}


def make_service(
    tmp_path: Path, workbook: dict[str, Any] | None = None
) -> tuple[BookingService, dict[str, Any], FakeSheetsSession, SheetsJournalWriter]:
    """Wire a booking service to the example layout and a synthetic workbook."""
    session = FakeSheetsSession({SHEET_ID: workbook or layout_workbook()})
    log_dir = tmp_path / "log"
    log_dir.mkdir(mode=0o700, parents=True)
    writer = SheetsJournalWriter(
        JournalWriterConfig(
            enabled=True,
            spreadsheet_id=SHEET_ID,
            expected_owner_ref=OWNER_REF,
            tab_policies=layout_policies(tmp_path),
        ),
        session,
        change_log=SqliteJournalChangeLog(log_dir),
        clock=lambda: FIXED_NOW,
    )

    def read(attempted_at: datetime) -> JournalReadResult:
        """Return the known synthetic instruments."""
        instruments = tuple(
            InstrumentRecord(isin, name, InstrumentType.STOCK, row, google_symbol=symbol)
            for row, (isin, (name, symbol)) in enumerate(NAMES.items(), start=2)
        )
        return JournalReadResult(
            PortfolioSnapshot(attempted_at, SnapshotStatus.COMPLETE),
            tables=Tables(instruments=instruments, transactions=(), prices=()),
        )

    service = BookingService(
        writer=writer,
        journal_reader=read,
        grant_factory=lambda change_id, tool, at: grant(change_id, tool),
        change_log=writer._change_log,
        clock=lambda: FIXED_NOW,
    )
    return service, session.workbooks[SHEET_ID], session, writer


def grant(change_id: str, tool: str = COMMIT_TOOL_NAME) -> JournalWriteGrant:
    """Return a synthetic write grant for one change."""
    return JournalWriteGrant(OWNER_REF, SHEET_ID, change_id, tool, FIXED_NOW)


def book(service: BookingService, **fields: Any) -> dict[str, Any]:
    """Preview and commit one trade."""
    preview = preview_trade(service, **fields)
    assert preview["token"], (preview["errors"], preview["warnings"])
    result = service.commit_booking(preview["token"])
    assert result["written"] and result["readback_verified"], result
    return result


def preview_trade(service: BookingService, **fields: Any) -> dict[str, Any]:
    """Preview a purchase of two Alpha shares unless ``fields`` say otherwise."""
    trade = {
        "isin": ISIN_A, "booking_date": "2026-06-10", "kind": "Kauf", "units": "2",
        "price_eur": "30", "fee_eur": "1", "broker_ref": "R-1",
    }
    return service.preview_booking(**{**trade, **fields})


def sell(service: BookingService, **fields: Any) -> dict[str, Any]:
    """Book the sale of two Alpha shares for 79 EUR."""
    return book(service, **{"kind": "Verkauf", "price_eur": "40", "tax_eur": "3", **fields})


def entered(row: list[dict[str, Any]]) -> list[object]:
    """Return what was typed into the cells of ``row``, without formats."""
    return [next(iter(cell.get("userEnteredValue", {}).values()), None) or None for cell in row]


def typed(workbook: dict[str, Any]) -> dict[str, list[list[object]]]:
    """Return the typed content of a workbook without trailing blanks."""
    result = {}
    for title, rows in workbook.items():
        contents = [entered(row) for row in rows]
        for row in contents:
            while row and row[-1] is None:
                row.pop()
        while contents and not contents[-1]:
            contents.pop()
        result[title] = contents
    return result


# --- layout file --------------------------------------------------------------


def test_example_layout_maps_titles_headers_and_formula_columns(tmp_path: Path) -> None:
    """The shipped example is valid and becomes the writer's tab policies."""
    policies = layout_policies(tmp_path)
    assert policies[JournalTabRole.DEPOT].range_a1 == f"'{DEPOT}'!A1:Z2000"
    assert policies[JournalTabRole.SALES].formula_columns == {"Gewinn EUR", "Gewinn %"}
    assert policies[JournalTabRole.PURCHASES].field_headers["stueck"] == "Menge"
    assert policies[JournalTabRole.TRANSACTIONS].sheet_title == "Transaktionen"
    config = JournalWriterConfig(tab_policies=policies)
    assert config.has_layout and not JournalWriterConfig().has_layout
    assert DEPOT not in repr(config) and "Gewinn" not in repr(config)


def _changed(path: str, value: object) -> dict[str, Any]:
    """Return the example layout with one value replaced, or removed for ``None``."""
    data = json.loads(EXAMPLE.read_text("utf-8"))
    *parents, last = path.split(".")
    target = data
    for key in parents:
        target = target[key]
    if value is None:
        del target[last]
    else:
        target[last] = value
    return data


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ("extra", 1, "Hauptebene"),
        ("depot", None, "Hauptebene"),
        ("version", 2, "Version"),
        ("version", True, "Version"),
        ("purchases", [], "'purchases'"),
        ("sales.note", "x", "'sales'"),
        ("sales.title", " ", "'sales.title'"),
        ("sales.title", "GEHEIM\n", "'sales.title'"),
        ("sales.title", DEPOT.upper(), "doppelt"),
        ("depot.title", "transaktionen", "doppelt"),
        ("depot.isin_column", "Ticker", "'depot.isin_column'"),
        ("purchases.headers", ["Kaufdatum", "kaufdatum"], "mehrfach"),
        ("purchases.headers", ["x"] * 27, "'purchases.headers'"),
        ("purchases.headers", [], "'purchases.headers'"),
        ("purchases.fields.fifo_cost_eur", "Kommentar", "'purchases.fields'"),
        ("sales.fields.geheim", "Kommentar", "'sales.fields'"),
        ("sales.fields.notiz", "GEHEIM", "'sales.fields'"),
        ("sales.fields.notiz", 5, "'sales.fields'"),
        ("sales.fields.notiz", "Gewinn EUR", "genau einmal"),
        ("sales.formula_columns", ["Gewinn EUR"], "genau einmal"),
        ("sales.formula_columns", "Gewinn EUR", "'sales.formula_columns'"),
        ("sales.never_written", ["GEHEIM"], "'sales.never_written'"),
        ("sales.fields", {"notiz": "Kommentar"}, "genau einmal"),
    ],
)
def test_invalid_layout_is_refused_without_quoting_it(
    tmp_path: Path, path: str, value: object, reason: str
) -> None:
    """Each schema violation names the key in German and never a title or header."""
    file = write_layout(tmp_path, _changed(path, value))
    with pytest.raises(JournalLayoutError) as caught:
        load_journal_layout(str(file))
    assert reason in str(caught.value)
    assert not any(word in str(caught.value) for word in ("GEHEIM", "geheim", "Gewinn", DEPOT))


def test_side_tab_without_identifying_fields_is_refused(tmp_path: Path) -> None:
    """Corrections must be able to find a row, so a day without units is not enough."""
    data = _changed("purchases.headers", ["Kaufdatum"])
    data["purchases"].update(fields={"datum": "Kaufdatum"}, never_written=[])
    with pytest.raises(JournalLayoutError, match="txn_id oder datum"):
        load_journal_layout(str(write_layout(tmp_path, data)))


def test_layout_file_location_rights_and_syntax(tmp_path: Path) -> None:
    """Wrong place, rights, links, duplicate keys and broken JSON are refused."""
    good = write_layout(tmp_path)
    assert load_journal_layout(str(good), forbidden_roots=[tmp_path / "other"])
    good.chmod(0o640)
    with pytest.raises(JournalLayoutError, match="0600"):
        load_journal_layout(str(good))
    good.chmod(0o600)
    with pytest.raises(JournalLayoutError, match="außerhalb"):
        load_journal_layout(str(good), forbidden_roots=[tmp_path])
    with pytest.raises(JournalLayoutError, match="außerhalb"):
        load_journal_layout(str(EXAMPLE))
    public = tmp_path / "public"
    public.mkdir()
    (public / "layout.json").write_text("{}")
    with pytest.raises(JournalLayoutError, match="außerhalb"):
        load_journal_layout(str(public / "layout.json"))
    with pytest.raises(JournalLayoutError, match="absolut"):
        load_journal_layout("journal-layout.json")
    with pytest.raises(JournalLayoutError, match="absolut"):
        load_journal_layout(f"{good.parent}/../layout/{good.name}")
    with pytest.raises(JournalLayoutError, match="nicht lesbar"):
        load_journal_layout(str(good.with_name("missing.json")))
    link = tmp_path / "link.json"
    link.symlink_to(good)
    with pytest.raises(JournalLayoutError, match="symbolisch"):
        load_journal_layout(str(link))
    text = EXAMPLE.read_text("utf-8")
    for broken, reason in (
        (text.replace('"version": 1,', '"version": 1, "version": 1,'), "doppelte"),
        (text.replace('"isin_column"', '"title": "x", "isin_column"'), "doppelte"),
        (text[:-5], "JSON"),
        (text.replace('"version": 1', '"version": NaN'), "JSON"),
        (" " * 70_000, "zu groß"),
    ):
        with pytest.raises(JournalLayoutError, match=reason):
            load_journal_layout(str(write_layout(tmp_path, text=broken)))


def test_startup_uses_layout_and_invalid_file_disables_only_bookings(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """Without the variable nothing changes; a bad file gives a German reason, not its content."""
    for name in ("reader.json", "writer.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    environ = {
        "JOURNAL_WRITES_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_SHEET_ID": SHEET_ID,
        "JOURNAL_WRITER_CREDENTIALS_FILE": str(tmp_path / "writer.json"),
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(tmp_path / "reader.json"),
        "JOURNAL_CHANGE_LOG_DIR": str(tmp_path / "log"),
        "REPORTS_OIDC_ISSUER": OWNER_ISSUER,
        "REPORTS_OIDC_OWNER_SUBJECT": OWNER_SUBJECT,
        "PORTFOLIO_WATCHLIST_RANGE": "'Watchlist'!A1:K50",
    }
    session = FakeSheetsSession({SHEET_ID: layout_workbook()})
    monkeypatch.setattr(mcp_main, "build_writer_session", lambda *args, **kwargs: session)
    reader = _fake_journal_reader()

    plain = mcp_main._build_booking_service(environ, reader)
    assert plain is not None and plain.enabled and not plain._writer.has_layout
    environ["JOURNAL_LAYOUT_FILE"] = str(write_layout(tmp_path))
    active = mcp_main._build_booking_service(environ, reader)
    assert active is not None and active.enabled and active._writer.has_layout

    write_layout(tmp_path, _changed("sales.geheim", "GEHEIM"))
    refused = mcp_main._build_booking_service(environ, reader)
    assert refused is not None and not refused.enabled
    reason = preview_trade(refused)["reason"]
    assert "Layoutdatei" in reason and "'sales'" in reason
    assert "GEHEIM" not in reason + caplog.text and str(tmp_path) not in reason + caplog.text
    app = create_mcp_app(
        SnapshotSource.from_demo(), _settings(), clock=lambda: FIXED_NOW, booking_service=refused
    )
    with TestClient(app, base_url=BASE_URL) as client:
        assert _call_tool(client, "get_depot")[0] is False
        _, blocked = _call_tool(client, "commit_booking", {"token": "a" * 43}, req_id=2)
    assert blocked["enabled"] is False and "Layoutdatei" in blocked["reason"]
    # The layout concerns bookings only, other write tools keep their own checks.
    assert mcp_main._build_watchlist_change_service(environ).enabled


# --- combined booking -----------------------------------------------------------


def test_purchase_savings_plan_and_sale_write_three_tabs_in_one_request(tmp_path: Path) -> None:
    """Journal, side tab and ``Investiert`` change together, dates and formulas stay typed."""
    service, workbook, session, _ = make_service(tmp_path)
    untouched = deepcopy(workbook)

    purchase = preview_trade(service)
    assert _post_count(session) == 0 and workbook == untouched
    assert [change["tab"] for change in purchase["row_changes"]] == [
        "Transaktionen", "Käufe", "Depot",
    ]
    assert (purchase["cost_before_eur"], purchase["cost_after_eur"]) == ("201.00", "262.00")
    assert service.commit_booking(purchase["token"])["readback_verified"]
    posts = [request for request in session.requests if request["method"] == "POST"]
    assert len(posts) == 1 and posts[0]["url"].endswith(":batchUpdate")
    assert "values:batchUpdate" not in posts[0]["url"]

    day = date_to_serial(date(2026, 6, 10))
    assert entered(workbook[PURCHASES][2]) == [
        day, ISIN_A, "Alpha AG", 2, 30, 1, 61, "R-1",
    ]
    assert workbook[PURCHASES][2][0] == {**cell_value(day), **DATE_FORMAT}
    assert workbook["Transaktionen"][2][1] == {**cell_value(day), **DATE_FORMAT}
    assert "effectiveFormat" not in workbook["Transaktionen"][2][2]
    assert workbook[DEPOT][9][8] == cell_value(262)

    book(service, kind="Sparplan", units="1", price_eur="25", fee_eur=None, broker_ref="R-2")
    assert entered(workbook[PURCHASES][3])[3:7] == [1, 25, None, 25]
    assert workbook[DEPOT][9][8] == cell_value(287)

    sold = sell(service, broker_ref="R-3")
    assert sold["units_after"] == "11"
    assert entered(workbook[SALES][2]) == [
        day, "Alpha AG", "ETR:ALP", 2, 79, Decimal("40.2"), "berechnet", 3,
        "=E3-F3-H3", "=I3/$F3",
    ]
    assert workbook[DEPOT][9][8] == cell_value(Decimal("246.8"))
    sell(service, units="1", broker_ref="R-4")
    assert entered(workbook[SALES][3])[8:] == ["=E4-F4-H4", "=I4/$F4"]

    # Nothing else moved: total rows, extra columns, other positions and old entries.
    for title in (PURCHASES, SALES):
        assert workbook[title][:2] == untouched[title][:2]
        assert workbook[title][14] == untouched[title][14]
    changed = {(r, c) for r, row in enumerate(workbook[DEPOT]) for c, cell in enumerate(row)
               if cell != untouched[DEPOT][r][c]}
    assert changed == {(9, 8)}


def test_complete_sale_keeps_invested_and_still_needs_its_depot_row(tmp_path: Path) -> None:
    """Selling everything leaves ``Investiert`` alone, as the planning rules say."""
    service, workbook, _, _ = make_service(tmp_path)
    sell(service, units="10", price_eur="40", fee_eur="0")
    assert workbook[DEPOT][9][8] == cell_value(201)
    assert entered(workbook[SALES][2])[5] == 201


def test_live_prices_may_move_between_preview_and_commit(tmp_path: Path) -> None:
    """A new formula result in ``Depot`` is no journal change, a new formula is one."""
    service, workbook, session, _ = make_service(tmp_path)
    preview = preview_trade(service)
    workbook[DEPOT][9][6]["effectiveValue"] = {"numberValue": 26}
    assert service.commit_booking(preview["token"])["written"]
    stale = preview_trade(service, broker_ref="R-2", units="3")
    workbook[DEPOT][9][6] = cell_formula("=1+1", 2)
    with pytest.raises(ToolError, match=JOURNAL_CHANGED_MESSAGE):
        service.commit_booking(stale["token"])
    assert _post_count(session) == 1


def _set(title: str, row: int, col: int, cell: dict[str, object]):
    """Return a workbook change that puts ``cell`` at a 1-based row and 0-based column."""

    def change(workbook: dict[str, Any]) -> None:
        """Extend the row when needed and replace the cell."""
        cells = workbook[title][row - 1]
        cells.extend({} for _ in range(col + 1 - len(cells)))
        cells[col] = cell

    return change


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_set(SALES, 3, 0, cell_value("Notiz")), "side_tab_row_in_use"),
        (_set(SALES, 3, 8, cell_formula("=1+1", 2)), "side_tab_row_in_use"),
        (_set(SALES, 3, 11, cell_value("Merker")), "side_tab_row_in_use"),
        (_set(SALES, 3, 11, cell_formula("=SUM(L1:L2)", 0)), "side_tab_row_in_use"),
        (_set(SALES, 3, 4, {"effectiveValue": {"numberValue": 1}}), "side_tab_row_in_use"),
        (lambda book: book[SALES].__delitem__(slice(2, 14)), "side_tab_row_in_use"),
        (_set(SALES, 2, 8, cell_value(10)), "formula_source_missing"),
        (_set(SALES, 1, 3, cell_value("Anzahl")), "changed_headers"),
        (_set(SALES, 1, 12, cell_value("Neu")), "changed_headers"),
        (_set(DEPOT, 1, 14, cell_value("WKN")), "changed_headers"),
        (_set(DEPOT, 10, 14, {}), "missing_side_tab_row"),
        (_set(DEPOT, 11, 14, cell_value(ISIN_A)), "ambiguous_side_tab_row"),
        (_set(DEPOT, 10, 8, cell_formula("=200+1", 201)), "formula_in_target"),
        (_set(DEPOT, 10, 8, cell_value("201 EUR")), "unsupported_cell_value"),
    ],
)
def test_unsafe_target_stops_the_whole_booking(tmp_path: Path, change, code: str) -> None:
    """Any doubt about a target cell yields a German error and no token."""
    workbook = layout_workbook()
    change(workbook)
    service, _, session, _ = make_service(tmp_path, workbook)
    preview = preview_trade(service, kind="Verkauf", price_eur="40")
    assert [error["code"] for error in preview["errors"]] == [code]
    assert preview["token"] is None and preview["row_changes"] == []
    assert _post_count(session) == 0 and not service._change_log.db_path.exists()


def test_total_and_benchmark_rows_are_told_apart_by_type_not_name(tmp_path: Path) -> None:
    """A labelled benchmark never takes ``Investiert``, a holding named Total does."""
    workbook = layout_workbook()
    _set(DEPOT, 14, 0, cell_value("Vergleich MSCI World"))(workbook)
    _set(DEPOT, 10, 0, cell_value("Total"))(workbook)
    service, live, _, _ = make_service(tmp_path, workbook)
    book(service)
    assert live[DEPOT][9][8] == cell_value(262) and live[DEPOT][13][8] == {}

    workbook = layout_workbook()
    _set(DEPOT, 14, 0, cell_value("Vergleich MSCI World"))(workbook)
    _set(DEPOT, 10, 14, {})(workbook)
    service, _, _, _ = make_service(tmp_path / "benchmark-only", workbook)
    errors = preview_trade(service)["errors"]
    assert [error["code"] for error in errors] == ["missing_side_tab_row"]


def test_next_side_tab_row_ignores_totals_but_not_a_security_named_total(tmp_path: Path) -> None:
    """A calculated day in the total row is no entry, the name ``Total`` hides none."""
    workbook = layout_workbook()
    _set(PURCHASES, 2, 2, cell_value("Total"))(workbook)
    last_day = cell_formula("=MAX(A2:A14)", date_to_serial(date(2026, 6, 1)))
    _set(PURCHASES, 15, 0, last_day)(workbook)
    _set(PURCHASES, 15, 1, cell_value("Summe Käufe"))(workbook)
    service, _, _, _ = make_service(tmp_path, workbook)
    rows = {change["tab"]: change["row"] for change in preview_trade(service)["row_changes"]}
    assert rows["Käufe"] == 3


def test_side_tab_without_day_column_finds_rows_by_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A labelled total in the ID column is no entry either."""
    data = _changed("purchases.headers", ["ID", "Menge"])
    data["purchases"].update(fields={"txn_id": "ID", "stueck": "Menge"}, never_written=[])
    path = str(write_layout(tmp_path, data))
    monkeypatch.setattr(f"{__name__}.layout_policies", lambda _: load_journal_layout(path))
    workbook = layout_workbook()
    workbook[PURCHASES] = [
        [cell_value("ID"), cell_value("Menge")],
        [cell_value("T00001"), cell_value(10)],
        [],
        [cell_value("Summe Käufe"), cell_formula("=SUM(B2:B3)", 10)],
    ]
    service, live, _, _ = make_service(tmp_path, workbook)
    book(service)
    assert entered(live[PURCHASES][2]) == ["T00002", 2]


def test_unsafe_instrument_name_is_reported_in_german(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A line break in ``Instrumente`` stops a booking that would copy the name."""
    monkeypatch.setitem(NAMES, ISIN_A, ("Alpha\nAG", "ETR:ALP"))
    service, _, _, _ = make_service(tmp_path)
    preview = preview_trade(service)
    assert [error["code"] for error in preview["errors"]] == ["invalid_text"]
    assert "Alpha" not in preview["errors"][0]["message"] and preview["token"] is None


def test_unknown_tab_title_stops_before_any_write(tmp_path: Path) -> None:
    """A renamed tab in the workbook is not found under the configured title."""
    workbook = layout_workbook()
    workbook["Umbenannt"] = workbook.pop(DEPOT)
    service, _, session, _ = make_service(tmp_path, workbook)
    with pytest.raises(ToolError, match="nicht verfügbar"):
        preview_trade(service)
    assert _post_count(session) == 0


def test_formulas_already_filled_down_are_kept(tmp_path: Path) -> None:
    """A row that only repeats the formulas above is free and keeps them."""
    workbook = layout_workbook()
    for row in (3, 4):
        _set(SALES, row, 8, cell_formula(f"=E{row}-F{row}-H{row}", 0))(workbook)
        _set(SALES, row, 11, cell_formula(f"=K{row}", 0))(workbook)
    _set(SALES, 2, 11, cell_formula("=K2", 0))(workbook)
    service, live, _, _ = make_service(tmp_path, workbook)
    sell(service)
    assert entered(live[SALES][2])[7:] == [3, "=E3-F3-H3", "=I3/$F3", None, "=K3"]


def test_writer_takes_formulas_only_from_the_row_above(tmp_path: Path) -> None:
    """The writer itself refuses a formula that is not the copied one."""
    _, workbook, session, writer = make_service(tmp_path)
    before = deepcopy(workbook)

    def write(header: str, value: JournalCellValue, row: int = 3) -> str:
        """Try to append one cell to the sale tab."""
        request = JournalWriteRequest("a" * 32, COMMIT_TOOL_NAME, (
            RowChange(JournalTabRole.SALES, row, RowWriteMode.APPEND_EMPTY, {header: value}),
        ))
        result = writer.apply(request, grant=grant("a" * 32))
        assert result.status in (JournalWriteStatus.REFUSED, JournalWriteStatus.CONFLICT)
        return result.reason

    formula = JournalCellValue.from_formula
    assert write("Gewinn EUR", formula('=IMPORTXML("https://x.invalid","/")')) == (
        "formula_source_mismatch"
    )
    assert write("Gewinn EUR", formula("=E2-F2-H2")) == "formula_source_mismatch"
    assert write("Gewinn EUR", formula("=E4-F4-H4"), row=4) == "formula_source_mismatch"
    assert write("Gewinn EUR", JournalCellValue.from_number(5)) == "forbidden_column"
    assert write("Menge", formula("=D2")) == "invalid_cell_value"
    assert write("Kommentar", JournalCellValue.from_text("x")) == "forbidden_column"
    assert workbook == before and _post_count(session) == 0


def test_batch_shares_rows_formulas_and_one_invested_cell(tmp_path: Path) -> None:
    """Several trades of one position take following rows and add up in one cell."""
    book_with_beta = layout_workbook()
    book_with_beta["Transaktionen"].append(
        _tx_row(
            txn_id="T00002", day=date(2026, 6, 2), isin=ISIN_B, kind="Kauf", units=5,
            price=20, fee=1, amount=101, broker_ref="REF-002",
        )
    )
    service, workbook, session, _ = make_service(tmp_path, book_with_beta)
    common = {"isin": ISIN_A, "price_eur": "40", "fee_eur": "0"}
    rows = [
        {**common, "date": "2026-06-10", "kind": "Kauf", "units": "1"},
        {**common, "date": "2026-06-11", "kind": "Verkauf", "units": "2"},
        {**common, "date": "2026-06-12", "kind": "Verkauf", "units": "3"},
        {**common, "isin": ISIN_B, "date": "2026-06-12", "kind": "Kauf", "units": "1"},
    ]
    preview = service.preview_bookings(rows)
    assert preview["token"], (preview["errors"], preview["warnings"])
    depot_rows = [change["row"] for change in preview["row_changes"] if change["tab"] == "Depot"]
    assert depot_rows == [10, 11]
    assert service.commit_booking(preview["token"])["readback_verified"]
    assert _post_count(session) == 1
    assert [entered(row)[8] for row in workbook[SALES][2:4]] == ["=E3-F3-H3", "=E4-F4-H4"]
    assert workbook[DEPOT][9][8] == cell_value(Decimal("140.5"))  # 201 + 40 - 5 * 20.1
    assert [entered(row)[1] for row in workbook[PURCHASES][2:4]] == [ISIN_A, ISIN_B]


def test_batch_reports_a_full_side_tab_and_mixed_new_position(tmp_path: Path) -> None:
    """The second sale hits the total row; a new position needs its own preview."""
    workbook = layout_workbook()
    del workbook[SALES][3:14]
    service, _, session, _ = make_service(tmp_path, workbook)
    sale = {"isin": ISIN_A, "date": "2026-06-11", "kind": "Verkauf", "units": "1", "price_eur": "9"}
    full = service.preview_bookings([sale, {**sale, "units": "2"}])
    assert [(e["row_index"], e["code"]) for e in full["errors"]] == [(1, "side_tab_row_in_use")]
    new = {
        "isin": ISIN_C, "date": "2026-06-12", "kind": "Kauf", "units": "1", "price_eur": "9",
        "name": "Neu AG", "instrument_type": "Aktie", "category": "Tech",
    }
    mixed = service.preview_bookings([sale, new])
    assert [(e["row_index"], e["code"]) for e in mixed["errors"]] == [(1, "mixed_new_position")]
    assert full["token"] is None and mixed["token"] is None and _post_count(session) == 0


def test_new_position_fills_side_tab_and_isin_column(tmp_path: Path) -> None:
    """A first purchase inserts the Depot row with its ISIN, so the next booking finds it."""
    service, workbook, session, _ = make_service(tmp_path)
    fields = {
        "isin": ISIN_C, "name": "Neu AG", "instrument_type": "Aktie", "category": "Tech",
        "google_symbol": "ETR:NEU",
    }
    result = book(service, **fields)
    assert _post_count(session) == 1
    row = workbook[DEPOT][result["depot_insert_row"] - 1]
    assert row[0] == cell_value("Neu AG") and row[8] == cell_value(61)
    assert row[13] == {} and row[14] == cell_value(ISIN_C)
    assert row[7]["userEnteredValue"] == {"formulaValue": "=D11*G11"}
    assert entered(workbook[PURCHASES][2])[:3] == [
        date_to_serial(date(2026, 6, 10)), ISIN_C, "Neu AG",
    ]
    assert workbook["Kurse_manuell"][2][1]["effectiveFormat"] == DATE_FORMAT["effectiveFormat"]
    assert entered(workbook[DEPOT][13])[8] == "=SUM(I10:I12)"


def test_new_position_batch_follow_up_and_depot_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A follow-up trade shares the inserted row; a formula on Depot rows is refused."""
    service, workbook, _, _ = make_service(tmp_path)
    new = {
        "isin": ISIN_C, "date": "2026-06-10", "kind": "Kauf", "units": "4", "price_eur": "10",
        "fee_eur": "0", "name": "Neu AG", "instrument_type": "Aktie", "category": "Tech",
    }
    sale = {
        "isin": ISIN_C, "date": "2026-06-11", "kind": "Verkauf", "units": "1", "price_eur": "12",
    }
    preview = service.preview_bookings([new, sale])
    assert preview["token"], preview["errors"]
    assert service.commit_booking(preview["token"])["readback_verified"]
    assert workbook[DEPOT][10][8] == cell_value(30)
    assert entered(workbook[SALES][2])[1] == "Neu AG"

    linked = layout_workbook()
    _set(SALES, 2, 8, cell_formula(f"=E2-'{DEPOT}'!I10", 0))(linked)
    other, _, _, _ = make_service(tmp_path / "linked", linked)
    refused = other.preview_bookings([new, sale])
    assert [error["code"] for error in refused["errors"]] == ["formula_refers_to_depot"]

    # Sheets doubles an apostrophe of the title inside references.
    title = "Felix' Bestand"
    path = str(write_layout(tmp_path, _changed("depot.title", title)))
    monkeypatch.setattr(f"{__name__}.layout_policies", lambda _: load_journal_layout(path))
    quoted = layout_workbook()
    quoted[title] = quoted.pop(DEPOT)
    _set(SALES, 2, 8, cell_formula("=E2-SUM('Felix'' Bestand'!I$10:I$11)", 0))(quoted)
    other, _, _, _ = make_service(tmp_path / "quoted", quoted)
    refused = other.preview_bookings([new, sale])
    assert [error["code"] for error in refused["errors"]] == ["formula_refers_to_depot"]


def test_backdated_trades_change_todays_cost_and_name_later_sales(tmp_path: Path) -> None:
    """Receipts entered late neither reset ``Investiert`` nor hide changed sale results."""
    service, workbook, _, _ = make_service(tmp_path)
    early = preview_trade(service, booking_date="2026-05-04", units="1")
    assert early["warnings"] == [] and early["cost_after_eur"] == "232.00"
    service.commit_booking(early["token"])
    assert workbook[DEPOT][9][8] == cell_value(232)

    sell(service, units="2", price_eur="40", fee_eur="0", broker_ref="R-2")
    invested = Decimal("232") - Decimal("31") - Decimal("20.1")
    assert workbook[DEPOT][9][8] == cell_value(invested)
    late = preview_trade(service, booking_date="2026-05-05", units="1", broker_ref="R-3")
    assert [warning["code"] for warning in late["warnings"]] == ["later_sales_changed"]
    assert "T00003" in late["warnings"][0]["message"] and late["token"] is None
    # The sale now uses the later 31 EUR share instead of one for 20.10 EUR.
    assert Decimal(late["cost_after_eur"]) == invested + Decimal("20.1")


def test_backdated_trade_names_a_position_that_took_over_shares(tmp_path: Path) -> None:
    """An older lot moves into the linked transfer, so the other ISIN costs less."""
    workbook = layout_workbook()
    day = date(2026, 6, 2)
    workbook["Transaktionen"] += [
        _tx_row(txn_id="T00002", day=day, isin=ISIN_A, kind="Ausbuchung", units=10),
        _tx_row(txn_id="T00003", day=day, isin=ISIN_B, kind="Einbuchung", units=10, ref="T00002"),
    ]
    service, _, _, _ = make_service(tmp_path, workbook)
    trade = {"booking_date": "2026-05-04", "units": "5", "price_eur": "1", "fee_eur": "0"}
    single = preview_trade(service, **trade)
    batch = service.preview_bookings(
        [{"isin": ISIN_A, "kind": "Kauf", "date": trade.pop("booking_date"), **trade}]
    )
    for preview in (single, batch):
        found = {warning["code"]: warning["message"] for warning in preview["warnings"]}
        assert set(found) == {"invested_reset", "other_position_cost_changed"}
        assert ISIN_B in found["other_position_cost_changed"] and preview["token"] is None


# --- dates, corrections, undo ------------------------------------------------------


@pytest.mark.parametrize("formula", ["=DATE(2026;6;1)", "=date( 2026, 06, 01 )", "=DATUM(2026;6;1)"])
def test_typed_date_formulas_count_as_dates(tmp_path: Path, formula: str) -> None:
    """A ``=DATE`` day is recognised as duplicate and can be corrected and undone."""
    workbook = layout_workbook()
    serial = date_to_serial(date(2026, 6, 1))
    _set("Transaktionen", 2, 1, cell_formula(formula, serial))(workbook)
    _set(PURCHASES, 2, 0, cell_formula(formula, serial))(workbook)
    service, live, _, _ = make_service(tmp_path, workbook)
    repeated = preview_trade(
        service, booking_date="2026-06-01", units="10", price_eur="20", broker_ref="X"
    )
    assert [warning["code"] for warning in repeated["warnings"]] == ["possible_duplicate"]

    units = service.preview_correction(txn_id="T00001", changes={"units": "11"})
    service.commit_booking(units["token"])
    assert live[PURCHASES][1][0] == cell_formula(formula, serial)  # an untouched date stays
    assert live[PURCHASES][1][3] == cell_value(11) and live[DEPOT][9][8] == cell_value(221)

    day = service.preview_correction(txn_id="T00001", changes={"date": "2026-06-02"})
    assert day["token"], day["errors"]
    corrected = service.commit_booking(day["token"])
    for title, col in (("Transaktionen", 1), (PURCHASES, 0)):
        assert live[title][1][col] == {**cell_value(serial + 1), **DATE_FORMAT}
    # The owner types the same day again by hand; it still is the day that was written.
    _set(PURCHASES, 2, 0, cell_formula("=DATE(2026;6;2)", serial + 1))(live)
    undo = service.preview_undo(corrected["change_id"])
    assert undo["token"], undo["errors"]
    service.commit_booking(undo["token"])
    for title, col in (("Transaktionen", 1), (PURCHASES, 0)):
        assert live[title][1][col] == {**cell_value(serial), **DATE_FORMAT}


@pytest.mark.parametrize("formula", ["=DATE(2026;6;1)+0", "=DATE(2025;18;1)", "=TODAY()"])
def test_other_date_formulas_stay_formulas(tmp_path: Path, formula: str) -> None:
    """Only a plain calendar date counts, calculated days are never overwritten."""
    workbook = layout_workbook()
    _set("Transaktionen", 2, 1, cell_formula(formula, date_to_serial(date(2026, 6, 1))))(workbook)
    service, _, _, _ = make_service(tmp_path, workbook)
    preview = service.preview_correction(txn_id="T00001", changes={"units": "11"})
    assert [error["code"] for error in preview["errors"]] == ["formula_in_target"]


def test_correction_removal_and_undo_cover_side_tab_and_keep_formulas(tmp_path: Path) -> None:
    """A sale is corrected, removed and restored in all tabs; its formulas stay."""
    service, workbook, session, _ = make_service(tmp_path)
    initial = typed(workbook)
    sold = sell(service)
    booked = typed(workbook)

    correction = service.preview_correction(txn_id=sold["txn_id"], changes={"units": "3"})
    assert {change["tab"] for change in correction["row_changes"]} == {
        "Transaktionen", "Verkäufe", "Depot",
    }
    corrected = service.commit_booking(correction["token"])
    assert corrected["readback_verified"]
    assert entered(workbook[SALES][2])[3:10] == [
        3, 120, Decimal("60.3"), "berechnet", 3, "=E3-F3-H3", "=I3/$F3",
    ]
    assert workbook[DEPOT][9][8] == cell_value(Decimal("140.7"))
    service.commit_booking(service.preview_undo(corrected["change_id"])["token"])
    assert typed(workbook) == booked

    removal = service.preview_correction(txn_id=sold["txn_id"], remove=True)
    removed = service.commit_booking(removal["token"])
    assert entered(workbook[SALES][2]) == [*[None] * 8, "=E3-F3-H3", "=I3/$F3"]
    assert workbook[DEPOT][9][8] == cell_value(201)
    service.commit_booking(service.preview_undo(removed["change_id"])["token"])
    assert typed(workbook) == booked

    # Undoing the booking itself also takes back the two formulas it copied.
    assert service.list_changes()["changes"][-1]["can_undo"]
    undone = service.commit_booking(service.preview_undo(sold["change_id"])["token"])
    assert undone["readback_verified"] and typed(workbook) == initial
    # Undoing that restores them from the log, checked against the row above.
    service.commit_booking(service.preview_undo(undone["change_id"])["token"])
    assert typed(workbook) == booked
    assert _post_count(session) == 7


def test_removed_last_sale_leaves_its_row_usable(tmp_path: Path) -> None:
    """The formulas kept by a removal do not block the next sale."""
    service, workbook, _, _ = make_service(tmp_path)
    sold = sell(service)
    service.commit_booking(service.preview_correction(txn_id=sold["txn_id"], remove=True)["token"])
    # Google Sheets reports a cleared cell as empty, the fake keeps the date format only.
    sell(service, units="1", broker_ref="R-2")
    assert entered(workbook[SALES][2])[3:] == [
        1, 39, Decimal("20.1"), "berechnet", 3, "=E3-F3-H3", "=I3/$F3",
    ]


def test_undo_refuses_when_a_copied_formula_was_changed(tmp_path: Path) -> None:
    """A formula edited since the booking belongs to the owner."""
    service, workbook, session, _ = make_service(tmp_path)
    sold = sell(service)
    workbook[SALES][2][8] = cell_formula("=E3-F3", 0)
    undo = service.preview_undo(sold["change_id"])
    assert [error["code"] for error in undo["errors"]] == ["formula_in_target"]
    assert undo["token"] is None and _post_count(session) == 1


def test_isin_correction_updates_identity_in_side_tab(tmp_path: Path) -> None:
    """A corrected ISIN also replaces the name and moves the amount to the other position."""
    service, workbook, _, _ = make_service(tmp_path)
    bought = book(service)
    preview = service.preview_correction(txn_id=bought["txn_id"], changes={"isin": ISIN_B})
    assert preview["token"], preview["errors"]
    service.commit_booking(preview["token"])
    assert entered(workbook[PURCHASES][2])[1:3] == [ISIN_B, "Beta AG"]
    assert workbook[DEPOT][9][8] == cell_value(201)


def test_correction_refuses_changed_side_tab_headers(tmp_path: Path) -> None:
    """An added column makes the layout outdated for corrections as well."""
    workbook = layout_workbook()
    _set(PURCHASES, 1, 9, cell_value("Neu"))(workbook)
    service, _, _, _ = make_service(tmp_path, workbook)
    preview = service.preview_correction(txn_id="T00001", changes={"units": "11"})
    assert [error["code"] for error in preview["errors"]] == ["changed_headers"]


# --- lost responses -----------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["written", "nothing", "partly"])
def test_lost_response_is_reconciled_without_second_write(tmp_path: Path, outcome: str) -> None:
    """The combined write ends as ``geschrieben``, ``geplant`` or ``unklar``."""
    service, workbook, session, writer = make_service(tmp_path)
    token = preview_trade(service, kind="Verkauf", price_eur="40")["token"]
    if outcome == "nothing":
        session.post_hook = lambda _count: _FakeHttpResponse(503, {})
    session.drop_post_response = True
    unknown = service.commit_booking(token)
    assert unknown["status"] == "unknown" and not unknown["written"]
    assert service.commit_booking(token) == unknown
    if outcome == "partly":
        workbook[SALES][2][8] = {}

    change_id = unknown["change_id"]
    result = writer.reconcile(change_id, COMMIT_TOOL_NAME, grant=grant(change_id))
    assert (result.status, writer._change_log.get(change_id).state) == {
        "written": (JournalWriteStatus.ALREADY_WRITTEN, JournalChangeState.WRITTEN),
        "nothing": (JournalWriteStatus.SAFE_TO_REPEAT, JournalChangeState.PLANNED),
        "partly": (JournalWriteStatus.UNKNOWN, JournalChangeState.UNKNOWN),
    }[outcome]
    assert _post_count(session) == 1


def test_rejected_request_leaves_every_tab_unchanged(tmp_path: Path) -> None:
    """A 400 answer means nothing was applied and the same preview can be committed again."""
    service, workbook, session, _ = make_service(tmp_path)
    before = deepcopy(workbook)
    token = preview_trade(service)["token"]
    session.post_hook = lambda _count: _FakeHttpResponse(400, {})
    with pytest.raises(ToolError):
        service.commit_booking(token)
    assert workbook == before
    session.post_hook = None
    assert service.commit_booking(token)["written"]


def test_unknown_change_reserves_its_side_tab_row(tmp_path: Path) -> None:
    """A later booking never takes the row of a write that may still arrive."""
    service, _, session, _ = make_service(tmp_path)
    token = preview_trade(service)["token"]
    session.post_hook = lambda _count: _FakeHttpResponse(503, {})
    service.commit_booking(token)
    following = preview_trade(service, broker_ref="R-2")
    rows = {change["tab"]: change["row"] for change in following["row_changes"]}
    assert rows == {"Transaktionen": 4, "Käufe": 4, "Depot": 10}
