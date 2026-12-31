"""Pure offline unit tests for new-position planning and formula adaptation (#514)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from portfolio_dashboard.depot_row_plan import (
    adapt_formula_for_row,
    find_depot_position_block,
    plan_new_position_rows,
    shift_formula_for_row_insert,
    validate_new_instrument_fields,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_writer import CellKind, JournalTabRole
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_parser import SHEET_HEADERS, _normal_header
from portfolio_dashboard.watchlist_writer import (
    _GridCell,
    _parse_grid_cell,
    cell_empty,
    cell_formula,
    cell_value,
)


def _grid(rows: list[list[dict[str, object]]]) -> list[list[_GridCell]]:
    """Decode raw synthetic ``CellData`` rows into ``_GridCell`` rows."""
    return [[_parse_grid_cell(cell) for cell in row] for row in rows]


def _header_maps() -> tuple[dict[str, str], dict[str, int]]:
    """Return normalized header maps for ``SHEET_HEADERS``."""
    headers = {_normal_header(h): h for h in SHEET_HEADERS}
    col_map = {_normal_header(h): idx for idx, h in enumerate(SHEET_HEADERS)}
    return headers, col_map


def _pos_row(name: str, row: int, invested: int | Decimal, sum_row: int) -> list[dict[str, object]]:
    """Build one synthetic Depot position row with formulas."""
    return [
        cell_value(name),
        cell_value("TKR"),
        cell_value("Aktie"),
        cell_formula(f'=SUMIF(Transaktionen!$C$2:$C$10000, A{row}, Transaktionen!$E$2:$E$10000)', 1),
        cell_value("ETR:TKR"),
        cell_value("EUR"),
        cell_formula(f'=INDEX(Kurse_manuell!$C$2:$C$2000, MATCH(A{row}, Kurse_manuell!$A$2:$A$2000, 0))', 100),
        cell_formula(f"=D{row}*G{row}", 100),
        cell_value(invested),
        cell_formula(f"=IF(I{row}>0, K{row}/I{row}, 0)", 0),
        cell_formula(f"=H{row}-I{row}", 0),
        cell_value("Tech"),
        cell_formula(f"=H{row}/$H${sum_row}", 0),
    ]


def _depot_grid_with_positions(positions: list[tuple[str, int]], *, include_empty: bool = True):
    """Build a Depot grid with header row 1, summary/notes in rows 2..9 and positions from 10."""
    rows: list[list[dict[str, object]]] = [[cell_value(h) for h in SHEET_HEADERS]]
    for idx in range(2, 10):
        rows.append([cell_value(f"Kopfzeile {idx}"), cell_empty()])
    first_pos = 10
    last_pos = first_pos + len(positions) - 1
    sum_row = last_pos + (2 if include_empty else 1)
    for offset, (name, inv) in enumerate(positions):
        rows.append(_pos_row(name, first_pos + offset, inv, sum_row))
    if include_empty:
        rows.append([cell_empty() for _ in SHEET_HEADERS])
    rows.append([
        cell_value("Summe"),
        *[cell_empty() for _ in range(6)],
        cell_formula(f"=SUM(H{first_pos}:H{last_pos})", 0),
        cell_formula(f"=SUM(I{first_pos}:I{last_pos})", 0),
        cell_empty(),
        cell_formula(f"=SUM(K{first_pos}:K{last_pos})", 0),
        cell_empty(),
        cell_formula(f"=SUM(M{first_pos}:M{last_pos})", 0),
    ])
    return rows


def test_shift_formula_for_row_insert_expands_and_preserves_other_sheets() -> None:
    """``insertDimension`` expands spanning ranges, shifts >= insert_row, skips other tabs."""
    assert shift_formula_for_row_insert("=SUM(H10:H12)", insert_row=12) == "=SUM(H10:H13)"
    assert shift_formula_for_row_insert("=SUM(H10:H13)", insert_row=12) == "=SUM(H10:H14)"
    assert shift_formula_for_row_insert("=SUM(H10:H12)", insert_row=10) == "=SUM(H11:H13)"
    assert shift_formula_for_row_insert("=SUM(H10:H12)", insert_row=13) == "=SUM(H10:H12)"
    assert shift_formula_for_row_insert("=H11/$H$14", insert_row=12) == "=H11/$H$15"
    assert shift_formula_for_row_insert("=Depot!H12+'Depot'!$H$14", insert_row=12) == (
        "=Depot!H13+'Depot'!$H$15"
    )
    assert shift_formula_for_row_insert(
        '=INDEX(Kurse_manuell!$C$2:$C$2000, MATCH(A11, \'Kurse manuell\'!$A$2:$A$2000, 0))',
        insert_row=12,
    ) == '=INDEX(Kurse_manuell!$C$2:$C$2000, MATCH(A11, \'Kurse manuell\'!$A$2:$A$2000, 0))'
    assert shift_formula_for_row_insert('=IF(A12="H12", LOG10(H12), H11)', insert_row=12) == (
        '=IF(A13="H12", LOG10(H13), H11)'
    )


def test_adapt_formula_for_row_shifts_only_relative_rows() -> None:
    """Relative rows move by delta while ``$``-anchored rows and strings stay intact."""
    assert adapt_formula_for_row("=H11/$H$15", from_row=11, to_row=12) == "=H12/$H$15"
    assert adapt_formula_for_row(
        '=INDEX(Instrumente!$B$2:$B$2000, MATCH(E11, Instrumente!$A$2:$A$2000, 0))',
        from_row=11,
        to_row=12,
    ) == '=INDEX(Instrumente!$B$2:$B$2000, MATCH(E12, Instrumente!$A$2:$A$2000, 0))'
    assert adapt_formula_for_row('=IF(A11="A11", D11*G11, 0)', from_row=11, to_row=12) == (
        '=IF(A12="A11", D12*G12, 0)'
    )
    with pytest.raises(ValueError):
        adapt_formula_for_row("=H2", from_row=5, to_row=1)


def test_find_depot_position_block_bounds_and_refusals() -> None:
    """Block detection ignores rows 2..9 and rejects empty or single-row blocks."""
    _, col_map = _header_maps()
    block, err = find_depot_position_block(
        _grid(_depot_grid_with_positions([("A", 100), ("B", 200), ("C", 300)])),
        col_map,
    )
    assert err is None and block is not None
    assert (block.first_row, block.last_row) == (10, 12)
    assert len(block.sum_rows) == 1 and block.sum_rows[0][0] == 14

    single, single_err = find_depot_position_block(
        _grid(_depot_grid_with_positions([("Only", 100)])), col_map
    )
    assert single is None and single_err is not None
    assert single_err.code == "depot_position_block_single_row"

    # Only rows 2..9 populated -> refused, never insert in rows 2..9.
    top_only = [[cell_value(h) for h in SHEET_HEADERS]] + [
        [cell_value(f"Top {i}")] for i in range(2, 10)
    ]
    missing, missing_err = find_depot_position_block(_grid(top_only), col_map)
    assert missing is None and missing_err is not None
    assert missing_err.code == "depot_position_block_not_found"


def test_validate_new_instrument_fields_checks_required_and_derivatives() -> None:
    """Missing required fields are all named; derivatives and mismatches are refused."""
    inst, issues, missing = validate_new_instrument_fields(
        isin="XX0000000099", name=None, instrument_type=" ", category=None
    )
    assert inst is None
    assert missing == ["name", "instrument_type", "category"]
    assert all(field in issues[0].message for field in ("name", "instrument_type", "category"))

    deriv, d_issues, _ = validate_new_instrument_fields(
        isin="XX0000000099", name="KO", instrument_type="Derivat", category="Hebel"
    )
    assert deriv is None and d_issues[0].code == "unsupported_security_type"

    bad_etf, e_issues, _ = validate_new_instrument_fields(
        isin="XX0000000099",
        name="ETF",
        instrument_type="ETF",
        category="Welt",
        equity_form="share",
    )
    assert bad_etf is None and e_issues[0].code == "incompatible_share_metadata"

    ok, ok_issues, ok_missing = validate_new_instrument_fields(
        isin="XX0000000099",
        name="=Literal AG",
        instrument_type="Aktie",
        category="Industrie",
        equity_form="share",
        google_symbol="ETR:LIT",
        currency="eur",
    )
    assert ok is not None and not ok_issues and not ok_missing
    assert ok.equity_form is EquityForm.SHARE
    assert ok.currency == "EUR"
    assert ok.display_ticker == "LIT"


def test_plan_new_position_rows_skips_geprueft_and_existing_price() -> None:
    """Plans Instrumente without geprueft, adapts Depot formulas and skips existing prices."""
    inst = validate_new_instrument_fields(
        isin="XX0000000099",
        name="Neue AG",
        instrument_type="Aktie",
        category="Energie",
        google_symbol="ETR:NEU",
        currency="EUR",
    )[0]
    assert inst is not None
    headers, col_map = _header_maps()
    depot_rows = _grid(_depot_grid_with_positions([("A", 100), ("B", 200), ("C", 300)]))
    plan, issues = plan_new_position_rows(
        instrument=inst,
        trade_day=date(2026, 6, 10),
        units=Decimal("4"),
        price_eur=None,
        resolved_amount_eur=Decimal("101"),
        fee_eur=Decimal("1"),
        instrument_row=5,
        price_row=4,
        price_already_exists=True,
        depot_rows=depot_rows,
        depot_headers=headers,
        depot_header_map=col_map,
    )
    assert not issues and plan is not None
    assert plan.price_skipped_existing is True
    assert [rc.tab for rc in plan.row_changes] == [JournalTabRole.INSTRUMENTS]
    assert "geprueft" not in plan.row_changes[0].after
    assert "basiswert_isin" not in plan.row_changes[0].after
    di = plan.depot_insert
    assert (di.insert_row, di.neighbour_row) == (12, 11)
    assert di.after["Anzahl"].kind is CellKind.FORMULA
    assert "A12" in (di.after["Anzahl"].formula or "")
    assert di.after["Gewicht (%)"].formula == "=H12/$H$15"
    assert di.after["Investiert (EUR)"].number == Decimal("101")
    assert inst.instrument_type is InstrumentType.STOCK
