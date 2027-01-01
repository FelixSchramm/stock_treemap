"""Pure planning for booking corrections, removals and undo checks (#515).

Computes exact before/after diffs across ``Transaktionen``, configured side tabs
(``Käufe``, ``Verkäufe``, ``Depot``) and every affected FIFO sale result via
:mod:`portfolio_dashboard.ledger` and :mod:`portfolio_dashboard.sheet_tables`.
No I/O, network or write side effects.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from portfolio_dashboard.booking_plan import (
    DEFAULT_BUY_FEE_EUR,
    DEFAULT_SAVINGS_PLAN_FEE_EUR,
    PlanIssue,
    PlanIssueSeverity,
    _clean_optional_text,
    _error,
    _fmt_dec,
    _is_finite_decimal,
    _parse_kind,
    _resolve_amount,
    _round_eur,
    _to_number_cell,
    _to_text_cell,
    _warning,
)
from portfolio_dashboard.journal_writer import (
    DEPOT_ALLOWED_INVESTED_COLUMNS,
    JournalCellValue,
    JournalTabRole,
    RowChange,
    RowWriteMode,
    TabPolicy,
    _validate_tab_headers,
    date_to_serial,
)
from portfolio_dashboard.ledger import (
    INFLOWS,
    Ledger,
    Transaction,
    TransactionKind,
    build_ledger,
)
from portfolio_dashboard.sheet_parser import (
    _SUMMARY_LABELS,
    NumberLocale,
    _is_summary,
    _normal_header,
    _number,
)
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
    TableSchemaError,
    _isin,
    parse_day,
    parse_tables,
)
from portfolio_dashboard.watchlist_writer import _cell_at, _GridCell

_ZERO = Decimal("0")
_LOCALE = NumberLocale.GERMAN
_ERROR_SENTINEL = "#ERROR"
_ALLOWED_CHANGE_FIELDS = frozenset(
    {
        "isin",
        "date",
        "kind",
        "units",
        "price_eur",
        "amount_eur",
        "fee_eur",
        "tax_eur",
        "broker_ref",
        "note",
    }
)
_FIFO_SIDE_TAB_FIELDS = frozenset(
    {
        "fifo_cost_eur",
        "fifo_cost_source",
        "realized_before_tax_eur",
        "realized_after_tax_eur",
    }
)


@dataclass(frozen=True, slots=True)
class AffectedSale:
    """Before/after FIFO cost and realised result for one sale affected by a change."""

    txn_id: str
    source_row: int
    day: date
    isin: str
    proceeds_eur: Decimal
    tax_before_eur: Decimal
    tax_after_eur: Decimal
    fifo_cost_before_eur: Decimal
    fifo_cost_after_eur: Decimal
    realized_before_tax_before_eur: Decimal
    realized_before_tax_after_eur: Decimal
    realized_after_tax_before_eur: Decimal
    realized_after_tax_after_eur: Decimal


@dataclass(frozen=True, slots=True)
class SideTabNote:
    """Status summary for a side tab inspected during correction planning."""

    tab: str
    status: str
    row: int | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class CorrectionPlan:
    """Complete checked plan returned by :func:`plan_correction`."""

    txn_id: str
    isin: str | None
    new_isin: str | None
    target_row: int | None
    remove: bool
    row_changes: tuple[RowChange, ...]
    before_row: Mapping[str, JournalCellValue]
    after_row: Mapping[str, JournalCellValue]
    units_before: Decimal | None
    units_after: Decimal | None
    tx_units_before: Decimal | None
    tx_units_after: Decimal | None
    cost_before_eur: Decimal | None
    cost_after_eur: Decimal | None
    tx_amount_before_eur: Decimal | None
    tx_amount_after_eur: Decimal | None
    affected_sales: tuple[AffectedSale, ...]
    side_tab_notes: tuple[SideTabNote, ...]
    issues: tuple[PlanIssue, ...]

    @property
    def errors(self) -> tuple[PlanIssue, ...]:
        """Return all error-level issues preventing a write."""
        return tuple(issue for issue in self.issues if issue.severity is PlanIssueSeverity.ERROR)

    @property
    def warnings(self) -> tuple[PlanIssue, ...]:
        """Return all warning-level issues to surface in a preview."""
        return tuple(issue for issue in self.issues if issue.severity is PlanIssueSeverity.WARNING)

    @property
    def ok(self) -> bool:
        """Return True when the correction plan has no errors."""
        return not self.errors


def is_blank_cell(cell: _GridCell) -> bool:
    """Return True when ``cell`` is empty or holds a cleared empty literal string."""
    return cell.is_completely_empty or (
        cell.formula is None
        and not cell.is_error
        and cell.entered_string == ""
        and cell.effective in (None, "")
    )


def grid_cell_to_journal_value(
    cell: _GridCell,
    *,
    is_date_col: bool = False,
) -> JournalCellValue | None:
    """Decode one live ``_GridCell`` into an exact ``JournalCellValue``.

    Returns ``None`` when the cell contains a formula, error or value that cannot
    be represented losslessly in ``JournalCellValue``.
    """
    if cell.formula is not None or cell.is_error:
        return None
    if is_blank_cell(cell):
        return JournalCellValue.empty()
    if cell.entered_string is not None:
        try:
            return JournalCellValue.from_text(cell.entered_string)
        except ValueError:
            return None
    if cell.entered_present and type(cell.effective) in (int, Decimal):
        if is_date_col:
            day = parse_day(cell.effective)
            if day is None:
                return None
            try:
                if date_to_serial(day) != cell.effective:
                    return None
                return JournalCellValue.from_date(day)
            except ValueError:
                return None
        try:
            return JournalCellValue.from_number(cell.effective)
        except ValueError:
            return None
    return None


def _grid_to_raw_rows(grid: Sequence[Sequence[_GridCell]]) -> list[list[object]]:
    """Convert a decoded ``_GridCell`` grid into plain rows for ``parse_tables``."""
    raw_rows: list[list[object]] = []
    for row in grid:
        raw_row: list[object] = []
        for cell in row:
            if cell.is_error:
                raw_row.append(_ERROR_SENTINEL)
            elif is_blank_cell(cell):
                raw_row.append(None)
            else:
                raw_row.append(cell.effective)
        raw_rows.append(raw_row)
    return raw_rows


def _header_map(
    grid: Sequence[Sequence[_GridCell]],
    expected_headers: Sequence[str],
    table_label: str,
) -> tuple[dict[str, int] | None, dict[str, str] | None, PlanIssue | None]:
    """Validate row 1 headers against ``expected_headers`` without formulas or duplicates."""
    if not grid:
        return None, None, _error("changed_headers", f"Überschriften in '{table_label}' fehlen.")
    col_map: dict[str, int] = {}
    headers: dict[str, str] = {}
    for col_idx, cell in enumerate(grid[0]):
        if cell.formula is not None:
            return (
                None,
                None,
                _error(
                    "changed_headers",
                    f"Überschriften in '{table_label}' enthalten eine Formel.",
                ),
            )
        if type(cell.effective) is str:
            text = cell.effective.strip()
            norm = _normal_header(text)
            if norm:
                if norm in col_map:
                    return (
                        None,
                        None,
                        _error(
                            "changed_headers",
                            f"Überschrift '{text}' in '{table_label}' ist mehrfach vorhanden.",
                        ),
                    )
                col_map[norm] = col_idx
                headers[norm] = text
    for expected in expected_headers:
        if _normal_header(expected) not in col_map:
            return (
                None,
                None,
                _error(
                    "changed_headers",
                    f"Pflichtspalte '{expected}' fehlt in '{table_label}'.",
                ),
            )
    return col_map, headers, None


def _planner_columns(
    policy: TabPolicy,
    col_map: dict[str, int],
    headers: dict[str, str],
) -> tuple[dict[str, int], dict[str, str], frozenset[str]]:
    """Key columns, sheet headers and writable columns of a side tab by planner field.

    Without a private layout the sheet headers themselves are the planner fields.
    """
    if not policy.field_headers:
        return col_map, headers, policy.normalized_writable_columns()
    by_field = {name: _normal_header(header) for name, header in policy.field_headers.items()}
    return (
        {name: col_map[norm] for name, norm in by_field.items()},
        {name: headers[norm] for name, norm in by_field.items()},
        frozenset(by_field),
    )


def _cell_text(cell: _GridCell) -> str | None:
    """Return stripped non-empty text from ``cell.effective``, or ``None``."""
    if cell.is_error or is_blank_cell(cell):
        return None
    if type(cell.effective) is str:
        stripped = cell.effective.strip()
        return stripped or None
    return None


def _cell_decimal(cell: _GridCell, *, euro: bool = False) -> Decimal | None:
    """Parse a finite numeric ``Decimal`` from ``cell.effective``, or ``None``."""
    if cell.is_error or is_blank_cell(cell):
        return None
    value, _ = _number(cell.effective, _LOCALE, euro=euro)
    return value


def _empty_correction_plan(
    txn_id: str,
    issues: list[PlanIssue],
    *,
    remove: bool = False,
    isin: str | None = None,
    new_isin: str | None = None,
    target_row: int | None = None,
    before_row: Mapping[str, JournalCellValue] | None = None,
    after_row: Mapping[str, JournalCellValue] | None = None,
    side_tab_notes: Sequence[SideTabNote] = (),
) -> CorrectionPlan:
    """Build a failed :class:`CorrectionPlan` with no planned Sheet changes."""
    return CorrectionPlan(
        txn_id=txn_id,
        isin=isin,
        new_isin=new_isin,
        target_row=target_row,
        remove=remove,
        row_changes=(),
        before_row=MappingProxyType(dict(before_row or {})),
        after_row=MappingProxyType(dict(after_row or {})),
        units_before=None,
        units_after=None,
        tx_units_before=None,
        tx_units_after=None,
        cost_before_eur=None,
        cost_after_eur=None,
        tx_amount_before_eur=None,
        tx_amount_after_eur=None,
        affected_sales=(),
        side_tab_notes=tuple(side_tab_notes),
        issues=tuple(issues),
    )


def later_oversell_issue(
    transactions: Sequence[Transaction],
    ledger: Ledger,
    affected_isins: Collection[str],
    *,
    action_label: str = "Änderung",
) -> PlanIssue | None:
    """Build a German error naming the first sale that exceeds available holdings."""
    by_row = {txn.source_row: txn for txn in transactions}
    for warn in ledger.warnings:
        if warn.code != "negative_holding" or warn.source_row is None:
            continue
        offending = by_row.get(warn.source_row)
        if offending is None or offending.isin not in affected_isins:
            continue
        prefix = [
            txn
            for txn in transactions
            if (txn.day, txn.txn_id) < (offending.day, offending.txn_id)
        ]
        pre_ledger = build_ledger(prefix)
        holding = pre_ledger.holdings.get(offending.isin)
        available = _ZERO if holding is None else holding.quantity
        return _error(
            "later_oversell",
            f"Die {action_label} führt zu einem Fehlbestand: Transaktion "
            f"{offending.txn_id} (Zeile {offending.source_row}, "
            f"{offending.day.isoformat()}, {offending.kind.value} von "
            f"{_fmt_dec(offending.quantity)} Stück) übersteigt den dann verfügbaren "
            f"Bestand von {_fmt_dec(available)} Stück.",
        )
    return None


def compute_affected_sales(
    *,
    before_transactions: Sequence[Transaction],
    after_transactions: Sequence[Transaction],
    before_ledger: Ledger,
    after_ledger: Ledger,
    affected_isins: Collection[str],
) -> tuple[AffectedSale, ...]:
    """Return every sale present before and after whose FIFO cost or result changes."""
    before_sales = {
        sale.txn_id: sale
        for sale in before_ledger.sales
        if sale.isin in affected_isins and sale.txn_id
    }
    after_sales = {
        sale.txn_id: sale
        for sale in after_ledger.sales
        if sale.isin in affected_isins and sale.txn_id
    }
    before_tx = {txn.txn_id: txn for txn in before_transactions}
    after_tx = {txn.txn_id: txn for txn in after_transactions}

    common_ids = sorted(
        set(before_sales) & set(after_sales),
        key=lambda tid: (after_sales[tid].day, tid),
    )
    affected: list[AffectedSale] = []
    for sale_id in common_ids:
        bs = before_sales[sale_id]
        as_ = after_sales[sale_id]
        bt = before_tx.get(sale_id)
        at = after_tx.get(sale_id)
        if bt is None or at is None:
            continue
        cost_before = _round_eur(bs.cost_eur)
        cost_after = _round_eur(as_.cost_eur)
        proceeds_before = _round_eur(bs.proceeds_eur)
        proceeds_after = _round_eur(as_.proceeds_eur)
        realized_before = _round_eur(bs.realized_eur)
        realized_after = _round_eur(as_.realized_eur)
        tax_before = _round_eur(bt.tax_eur if bt.tax_eur is not None else _ZERO)
        tax_after = _round_eur(at.tax_eur if at.tax_eur is not None else _ZERO)
        after_tax_before = _round_eur(realized_before - tax_before)
        after_tax_after = _round_eur(realized_after - tax_after)
        if (
            cost_before == cost_after
            and proceeds_before == proceeds_after
            and realized_before == realized_after
            and tax_before == tax_after
            and after_tax_before == after_tax_after
        ):
            continue
        affected.append(
            AffectedSale(
                txn_id=sale_id,
                source_row=at.source_row,
                day=as_.day,
                isin=as_.isin,
                proceeds_eur=proceeds_after,
                tax_before_eur=tax_before,
                tax_after_eur=tax_after,
                fifo_cost_before_eur=cost_before,
                fifo_cost_after_eur=cost_after,
                realized_before_tax_before_eur=realized_before,
                realized_before_tax_after_eur=realized_after,
                realized_after_tax_before_eur=after_tax_before,
                realized_after_tax_after_eur=after_tax_after,
            )
        )
    return tuple(affected)


def _find_tx_rows(
    tx_grid: Sequence[Sequence[_GridCell]],
    tx_col_map: Mapping[str, int],
    txn_id: str,
) -> list[int]:
    """Return all 1-based rows in ``Transaktionen`` whose ``txn_id`` matches exactly."""
    id_col = tx_col_map["txn_id"]
    matches: list[int] = []
    for row_num in range(2, len(tx_grid) + 1):
        cell = _cell_at(tx_grid, row_num - 1, id_col)
        if _cell_text(cell) == txn_id:
            matches.append(row_num)
    return matches


def _match_side_tab_rows(
    *,
    grid: Sequence[Sequence[_GridCell]],
    policy: TabPolicy,
    col_map: Mapping[str, int],
    target: Transaction,
    instrument: InstrumentRecord | None,
) -> tuple[list[int], PlanIssue | None]:
    """Find matching rows in ``Käufe`` or ``Verkäufe`` without guessing on ambiguity."""
    tab_label = policy.role.value
    if "txn_id" in col_map:
        id_col = col_map["txn_id"]
        matches = [
            row_num
            for row_num in range(2, len(grid) + 1)
            if _cell_text(_cell_at(grid, row_num - 1, id_col)) == target.txn_id
        ]
        return matches, None

    has_day = "datum" in col_map
    has_units = "stueck" in col_map
    has_isin = "isin" in col_map
    has_sym = "google_symbol" in col_map
    has_name = "name" in col_map
    has_ref = "broker_ref" in col_map
    if not (has_day and has_units and (has_isin or has_sym or has_name)):
        return (
            [],
            _error(
                "side_tab_unmatchable",
                f"Zeilen in '{tab_label}' können ohne txn_id/datum/stueck/Kennung nicht "
                f"eindeutig zu Transaktion {target.txn_id} zugeordnet werden; bitte manuell korrigieren.",
            ),
        )
    if not has_isin:
        if has_sym and (instrument is None or not instrument.google_symbol):
            return (
                [],
                _error(
                    "side_tab_unmatchable",
                    f"google_symbol für {target.isin} fehlt; Zeile in '{tab_label}' kann "
                    f"für {target.txn_id} nicht sicher zugeordnet werden. Bitte manuell korrigieren.",
                ),
            )
        if not has_sym and has_name and (instrument is None or not instrument.name):
            return (
                [],
                _error(
                    "side_tab_unmatchable",
                    f"Name für {target.isin} fehlt; Zeile in '{tab_label}' kann "
                    f"für {target.txn_id} nicht sicher zugeordnet werden. Bitte manuell korrigieren.",
                ),
            )

    matches: list[int] = []
    for row_num in range(2, len(grid) + 1):
        row_offset = row_num - 1
        row_cells = [_cell_at(grid, row_offset, idx) for idx in range(policy.column_count)]
        if all(is_blank_cell(cell) for cell in row_cells):
            continue
        day_val = parse_day(_cell_at(grid, row_offset, col_map["datum"]).effective)
        if day_val != target.day:
            continue
        units_val = _cell_decimal(_cell_at(grid, row_offset, col_map["stueck"]))
        if units_val is None or units_val != target.quantity:
            continue
        if has_isin:
            row_isin = _isin(_cell_text(_cell_at(grid, row_offset, col_map["isin"])))
            if row_isin != target.isin:
                continue
        if has_sym and instrument is not None and instrument.google_symbol is not None:
            row_sym = _cell_text(_cell_at(grid, row_offset, col_map["google_symbol"]))
            if row_sym is None or row_sym.casefold() != instrument.google_symbol.casefold():
                continue
        if has_name and instrument is not None and instrument.name:
            row_name = _cell_text(_cell_at(grid, row_offset, col_map["name"]))
            if row_name is None or row_name.casefold() != instrument.name.casefold():
                continue
        if has_ref and target.broker_ref is not None:
            row_ref = _cell_text(_cell_at(grid, row_offset, col_map["broker_ref"]))
            if row_ref is not None and row_ref != target.broker_ref:
                continue
        matches.append(row_num)
    return matches, None


def _match_depot_rows(
    *,
    grid: Sequence[Sequence[_GridCell]],
    policy: TabPolicy,
    col_map: Mapping[str, int],
    isin: str,
    instrument: InstrumentRecord | None,
) -> tuple[list[int], PlanIssue | None]:
    """Find matching rows in ``Depot`` without guessing when multiple rows match."""
    has_isin = "isin" in col_map
    sym_col = col_map.get("symbol (google finance)")
    pos_col = col_map.get("position")
    if not has_isin:
        if instrument is None:
            return (
                [],
                _error(
                    "side_tab_unmatchable",
                    f"Stammdaten für {isin} fehlen; Zeile in 'Depot' kann nicht sicher "
                    "zugeordnet werden. Bitte manuell korrigieren.",
                ),
            )
        use_sym = sym_col is not None and instrument.google_symbol is not None
        use_name = not use_sym and pos_col is not None and bool(instrument.name)
        if not use_sym and not use_name:
            return (
                [],
                _error(
                    "side_tab_unmatchable",
                    f"Keine eindeutige Kennung für {isin} in 'Depot' verfügbar; "
                    "bitte manuell korrigieren.",
                ),
            )
    else:
        use_sym = False
        use_name = False

    matches: list[int] = []
    for row_num in range(2, len(grid) + 1):
        row_offset = row_num - 1
        row_cells = [_cell_at(grid, row_offset, idx) for idx in range(policy.column_count)]
        if all(is_blank_cell(cell) for cell in row_cells):
            continue
        pos_text = None if pos_col is None else _cell_text(_cell_at(grid, row_offset, pos_col))
        if has_isin:
            # Same rule as the sheet import: "Vergleich MSCI World" is no position, a
            # holding named "Total" with a type is one.
            type_col = col_map.get("typ")
            type_cell = None if type_col is None else _cell_at(grid, row_offset, type_col)
            if _is_summary(
                {
                    "name": pos_text,
                    "instrument_type": None if type_cell is None else _cell_text(type_cell),
                }
            ):
                continue
            row_isin = _isin(_cell_text(_cell_at(grid, row_offset, col_map["isin"])))
            if row_isin == isin:
                matches.append(row_num)
        elif pos_text is not None and _normal_header(pos_text) in _SUMMARY_LABELS:
            continue
        elif use_sym and sym_col is not None and instrument is not None:
            row_sym = _cell_text(_cell_at(grid, row_offset, sym_col))
            if (
                row_sym is not None
                and instrument.google_symbol is not None
                and row_sym.casefold() == instrument.google_symbol.casefold()
            ):
                matches.append(row_num)
        elif use_name and pos_col is not None and instrument is not None:
            row_name = _cell_text(_cell_at(grid, row_offset, pos_col))
            if row_name is not None and row_name.casefold() == instrument.name.casefold():
                matches.append(row_num)
    return matches, None


def _side_tab_ambiguity_or_missing(
    tab_label: str,
    target_label: str,
    matches: Sequence[int],
) -> PlanIssue | None:
    """Build a German error when a side tab has 0 or >1 matching rows."""
    if not matches:
        return _error(
            "missing_side_tab_row",
            f"Keine passende Zeile für {target_label} in '{tab_label}' gefunden; "
            "bitte manuell korrigieren.",
        )
    if len(matches) > 1:
        rows_text = ", ".join(str(row) for row in matches)
        return _error(
            "ambiguous_side_tab_row",
            f"Mehrere passende Zeilen für {target_label} in '{tab_label}' gefunden "
            f"(Zeilen {rows_text}); keine automatische Auswahl.",
        )
    return None


def _build_side_tab_row_update(
    *,
    grid: Sequence[Sequence[_GridCell]],
    policy: TabPolicy,
    col_map: Mapping[str, int],
    headers: Mapping[str, str],
    writable: frozenset[str],
    row_num: int,
    new_values: Mapping[str, JournalCellValue],
    clear_all_writable: bool,
    issues: list[PlanIssue],
    notes: list[SideTabNote],
    allow_formula_skip: bool = False,
) -> RowChange | None:
    """Build one ``RowChange(UPDATE_EXISTING)`` for a uniquely matched side-tab row."""
    row_offset = row_num - 1
    before: dict[str, JournalCellValue] = {}
    after: dict[str, JournalCellValue] = {}
    skipped_formula = False

    if clear_all_writable:
        for norm in sorted(writable, key=lambda name: col_map[name]):
            col_idx = col_map[norm]
            header_name = headers[norm]
            live_cell = _cell_at(grid, row_offset, col_idx)
            if live_cell.formula is not None:
                skipped_formula = True
                continue
            if live_cell.is_error:
                issues.append(
                    _error(
                        "cell_error_in_target",
                        f"Zelle in '{policy.role.value}' (Zeile {row_num}, Spalte '{header_name}') "
                        "enthält einen Sheet-Fehler; nichts wird geändert.",
                    )
                )
                return None
            if is_blank_cell(live_cell):
                continue
            old_val = grid_cell_to_journal_value(live_cell, is_date_col=norm == "datum")
            if old_val is None:
                issues.append(
                    _error(
                        "unsupported_cell_value",
                        f"Zellwert in '{policy.role.value}' (Zeile {row_num}, Spalte '{header_name}') "
                        "kann nicht verlustfrei protokolliert werden; bitte manuell korrigieren.",
                    )
                )
                return None
            before[header_name] = old_val
            after[header_name] = JournalCellValue.empty()
    else:
        for norm, new_val in new_values.items():
            if norm not in col_map or norm not in writable:
                continue
            col_idx = col_map[norm]
            header_name = headers[norm]
            live_cell = _cell_at(grid, row_offset, col_idx)
            if live_cell.formula is not None:
                if allow_formula_skip or norm in _FIFO_SIDE_TAB_FIELDS:
                    skipped_formula = True
                    continue
                issues.append(
                    _error(
                        "formula_in_target",
                        f"Zielzelle in '{policy.role.value}' (Zeile {row_num}, Spalte '{header_name}') "
                        "enthält eine Formel; nichts wird geändert.",
                    )
                )
                return None
            if live_cell.is_error:
                issues.append(
                    _error(
                        "cell_error_in_target",
                        f"Zelle in '{policy.role.value}' (Zeile {row_num}, Spalte '{header_name}') "
                        "enthält einen Sheet-Fehler; nichts wird geändert.",
                    )
                )
                return None
            old_val = grid_cell_to_journal_value(live_cell, is_date_col=norm == "datum")
            if old_val is None:
                issues.append(
                    _error(
                        "unsupported_cell_value",
                        f"Zellwert in '{policy.role.value}' (Zeile {row_num}, Spalte '{header_name}') "
                        "kann nicht verlustfrei protokolliert werden; bitte manuell korrigieren.",
                    )
                )
                return None
            if old_val.same_value(new_val) or new_val.matches_cell(live_cell):
                continue
            before[header_name] = old_val
            after[header_name] = new_val

    if skipped_formula:
        notes.append(
            SideTabNote(
                tab=policy.role.value,
                row=row_num,
                status="formula_preserved",
                message=f"Formelzellen in '{policy.role.value}' (Zeile {row_num}) bleiben unverändert.",
            )
        )
    if not after:
        if not skipped_formula:
            notes.append(SideTabNote(tab=policy.role.value, row=row_num, status="unchanged"))
        return None
    notes.append(
        SideTabNote(
            tab=policy.role.value,
            row=row_num,
            status="cleared" if clear_all_writable else "updated",
        )
    )
    return RowChange(
        tab=policy.role,
        row=row_num,
        mode=RowWriteMode.UPDATE_EXISTING,
        before=MappingProxyType(before),
        after=MappingProxyType(after),
    )


def _merge_row_changes(changes: Sequence[RowChange]) -> tuple[RowChange, ...]:
    """Merge multiple updates aimed at the same ``(tab, row)`` into one ``RowChange``."""
    merged: dict[tuple[JournalTabRole, int], tuple[dict[str, JournalCellValue], dict[str, JournalCellValue]]] = {}
    order: list[tuple[JournalTabRole, int]] = []
    for change in changes:
        key = (change.tab, change.row)
        if key not in merged:
            merged[key] = ({}, {})
            order.append(key)
        merged[key][0].update(change.before)
        merged[key][1].update(change.after)
    return tuple(
        RowChange(
            tab=tab,
            row=row,
            mode=RowWriteMode.UPDATE_EXISTING,
            before=MappingProxyType(merged[(tab, row)][0]),
            after=MappingProxyType(merged[(tab, row)][1]),
        )
        for tab, row in order
    )


def plan_correction(
    *,
    txn_id: str,
    changes: Mapping[str, object] | None,
    remove: bool,
    grids: Mapping[JournalTabRole, Sequence[Sequence[_GridCell]]],
    tab_policies: Mapping[JournalTabRole, TabPolicy],
    instruments_by_isin: Mapping[str, InstrumentRecord],
    known_isins: Collection[str],
    today: date,
) -> CorrectionPlan:
    """Build a pure before/after correction or removal plan across journal and side tabs.

    :param txn_id: Existing booking identifier in ``Transaktionen`` (kept unchanged).
    :param changes: Field updates (English booking names), or ``None`` when removing.
    :param remove: When ``True``, clear the row while keeping ``txn_id`` retired.
    :param grids: Live value+formula grids for ``Transaktionen`` and configured side tabs.
    :param tab_policies: Active writer tab policies determining which side tabs are checked.
    :param instruments_by_isin: Known instrument metadata for side-tab identity matching.
    :param known_isins: Valid ISINs present in ``Instrumente``.
    :param today: Reference calendar date supplied by the caller.
    :return: Immutable :class:`CorrectionPlan`.
    """
    issues: list[PlanIssue] = []
    notes: list[SideTabNote] = []

    clean_id = txn_id.strip() if type(txn_id) is str else ""
    if not clean_id:
        issues.append(_error("invalid_txn_id", "txn_id fehlt oder ist ungültig."))
        return _empty_correction_plan("", issues, remove=remove)
    if type(remove) is not bool:
        issues.append(_error("invalid_remove", "remove muss ein Wahrheitswert (true/false) sein."))
        return _empty_correction_plan(clean_id, issues)
    if remove and changes is not None:
        issues.append(
            _error(
                "conflicting_args",
                "Bei remove=true dürfen keine changes übergeben werden.",
            )
        )
        return _empty_correction_plan(clean_id, issues, remove=True)
    if not remove:
        if not isinstance(changes, Mapping) or not changes:
            issues.append(
                _error("missing_changes", "Es müssen Änderungen in changes angegeben werden.")
            )
            return _empty_correction_plan(clean_id, issues)
        if "txn_id" in changes:
            issues.append(
                _error(
                    "immutable_txn_id",
                    "Die txn_id darf bei einer Korrektur nicht verändert werden.",
                )
            )
        if "bezug_txn_id" in changes:
            issues.append(
                _error(
                    "linked_transfer_manual",
                    "Verknüpfte Umbuchungen (bezug_txn_id) sind nicht automatisch änderbar; "
                    "bitte manuell im Sheet bearbeiten.",
                )
            )
        unknown_fields = sorted(
            str(key)
            for key in changes
            if type(key) is not str or key not in _ALLOWED_CHANGE_FIELDS | {"txn_id", "bezug_txn_id"}
        )
        if unknown_fields:
            issues.append(
                _error(
                    "unknown_fields",
                    f"Unbekannte Felder in changes: {', '.join(unknown_fields)}.",
                )
            )
        if issues:
            return _empty_correction_plan(clean_id, issues)

    tx_grid = grids.get(JournalTabRole.TRANSACTIONS)
    if tx_grid is None:
        issues.append(_error("tab_not_configured", "Tab 'Transaktionen' ist nicht verfügbar."))
        return _empty_correction_plan(clean_id, issues, remove=remove)
    tx_col_map, _, hdr_issue = _header_map(tx_grid, TRANSACTION_COLUMNS, "Transaktionen")
    if hdr_issue is not None or tx_col_map is None:
        issues.append(hdr_issue or _error("changed_headers", "Überschriften ungültig."))
        return _empty_correction_plan(clean_id, issues, remove=remove)

    raw_tx_rows = _grid_to_raw_rows(tx_grid)
    try:
        before_tables = parse_tables([INSTRUMENT_COLUMNS], raw_tx_rows, [PRICE_COLUMNS])
    except TableSchemaError:
        issues.append(
            _error("changed_headers", "Überschriften in 'Transaktionen' sind ungültig.")
        )
        return _empty_correction_plan(clean_id, issues, remove=remove)

    row_matches = _find_tx_rows(tx_grid, tx_col_map, clean_id)
    if not row_matches:
        issues.append(
            _error(
                "txn_not_found",
                f"Transaktion {clean_id} wurde in 'Transaktionen' nicht gefunden.",
            )
        )
        return _empty_correction_plan(clean_id, issues, remove=remove)
    if len(row_matches) > 1:
        rows_text = ", ".join(str(r) for r in row_matches)
        issues.append(
            _error(
                "duplicate_txn_id",
                f"Transaktion {clean_id} ist mehrfach vorhanden (Zeilen {rows_text}); "
                "bitte manuell prüfen.",
            )
        )
        return _empty_correction_plan(clean_id, issues, remove=remove)

    target_row = row_matches[0]
    row_offset = target_row - 1
    before_row: dict[str, JournalCellValue] = {}
    for col_name in TRANSACTION_COLUMNS:
        live_cell = _cell_at(tx_grid, row_offset, tx_col_map[col_name])
        if live_cell.formula is not None:
            issues.append(
                _error(
                    "formula_in_target",
                    f"Zeile {target_row} in 'Transaktionen' (Spalte '{col_name}') enthält "
                    "eine Formel; nichts wird geändert.",
                )
            )
            return _empty_correction_plan(clean_id, issues, remove=remove, target_row=target_row)
        if live_cell.is_error:
            issues.append(
                _error(
                    "cell_error_in_target",
                    f"Zeile {target_row} in 'Transaktionen' (Spalte '{col_name}') enthält "
                    "einen Sheet-Fehler; nichts wird geändert.",
                )
            )
            return _empty_correction_plan(clean_id, issues, remove=remove, target_row=target_row)
        decoded = grid_cell_to_journal_value(live_cell, is_date_col=col_name == "datum")
        if decoded is None:
            issues.append(
                _error(
                    "unsupported_cell_value",
                    f"Zellwert in 'Transaktionen' (Zeile {target_row}, Spalte '{col_name}') "
                    "kann nicht verlustfrei protokolliert werden; bitte manuell korrigieren.",
                )
            )
            return _empty_correction_plan(clean_id, issues, remove=remove, target_row=target_row)
        before_row[col_name] = decoded

    target_txn = next(
        (txn for txn in before_tables.transactions if txn.source_row == target_row),
        None,
    )
    if target_txn is None:
        issues.append(
            _error(
                "invalid_existing_row",
                f"Zeile {target_row} ({clean_id}) in 'Transaktionen' ist unvollständig oder "
                "ungültig; bitte manuell korrigieren.",
            )
        )
        return _empty_correction_plan(
            clean_id, issues, remove=remove, target_row=target_row, before_row=before_row
        )

    # Linked transfers are explicitly out of scope and must be handled manually.
    referencing = [
        txn.txn_id for txn in before_tables.transactions if txn.reference == target_txn.txn_id
    ]
    if target_txn.reference is not None:
        issues.append(
            _error(
                "linked_transfer_manual",
                f"Transaktion {clean_id} ist eine verknüpfte Umbuchung (Bezug auf "
                f"{target_txn.reference}) und kann nicht automatisch geändert werden; "
                "bitte manuell korrigieren.",
            )
        )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            target_row=target_row,
            before_row=before_row,
        )
    if referencing:
        ref_list = ", ".join(referencing)
        issues.append(
            _error(
                "linked_transfer_manual",
                f"Transaktion {clean_id} ist mit einer späteren Einbuchung ({ref_list}) "
                "verknüpft und kann nicht automatisch geändert werden; bitte manuell korrigieren.",
            )
        )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            target_row=target_row,
            before_row=before_row,
        )

    before_ledger = build_ledger(before_tables.transactions)
    if target_txn.isin in before_tables.incomplete or target_txn.isin in before_ledger.invalid:
        issues.append(
            _error(
                "existing_journal_invalid",
                f"Bestehendes Journal für ISIN '{target_txn.isin}' ist fehlerhaft; "
                "Korrektur kann nicht sicher geprüft werden.",
            )
        )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            target_row=target_row,
            before_row=before_row,
        )

    normalized_known = {norm for raw in known_isins if (norm := _isin(raw)) is not None}
    existing_fee_dec = _cell_decimal(
        _cell_at(tx_grid, row_offset, tx_col_map["gebuehr_eur"]), euro=True
    )

    if remove:
        after_row: dict[str, JournalCellValue] = {
            col_name: JournalCellValue.empty() for col_name in TRANSACTION_COLUMNS
        }
        new_isin = target_txn.isin
        new_kind = target_txn.kind
        new_units: Decimal | None = _ZERO
        new_amount: Decimal | None = None
    else:
        assert changes is not None
        if target_txn.kind not in (
            TransactionKind.BUY,
            TransactionKind.SAVINGS_PLAN,
            TransactionKind.SALE,
        ):
            issues.append(
                _error(
                    "unsupported_kind",
                    f"Buchungsart '{target_txn.kind.value}' ({clean_id}) kann nicht "
                    "automatisch korrigiert werden; bitte manuell bearbeiten.",
                )
            )
            return _empty_correction_plan(
                clean_id,
                issues,
                isin=target_txn.isin,
                target_row=target_row,
                before_row=before_row,
            )

        raw_new_isin = changes["isin"] if "isin" in changes else target_txn.isin
        new_isin = _isin(raw_new_isin)
        if new_isin is None:
            issues.append(_error("invalid_isin", "ISIN fehlt oder hat kein gültiges Format."))
        elif new_isin not in normalized_known:
            issues.append(
                _error(
                    "unknown_isin",
                    f"Unbekannte ISIN '{new_isin}': Instrument ist in 'Instrumente' nicht vorhanden.",
                )
            )

        if "date" in changes:
            new_day = changes["date"]
            if type(new_day) is not date:
                issues.append(_error("invalid_day", "Buchungsdatum muss ein gültiges Datum sein."))
                new_day = target_txn.day
            elif new_day > today:
                issues.append(
                    _error(
                        "future_day",
                        f"Buchungsdatum {new_day.isoformat()} liegt in der Zukunft "
                        f"(heute: {today.isoformat()}).",
                    )
                )
            else:
                try:
                    date_to_serial(new_day)
                except ValueError:
                    issues.append(
                        _error(
                            "invalid_day",
                            f"Buchungsdatum {new_day.isoformat()} liegt außerhalb des "
                            "unterstützten Sheet-Datumsbereichs.",
                        )
                    )
        else:
            new_day = target_txn.day

        if "kind" in changes:
            parsed_kind = _parse_kind(changes["kind"])
            if parsed_kind is None:
                issues.append(
                    _error(
                        "unsupported_kind",
                        "Nicht unterstützte Buchungsart; erlaubt sind nur Kauf, Sparplan und Verkauf.",
                    )
                )
                new_kind = target_txn.kind
            else:
                new_kind = parsed_kind
        else:
            new_kind = target_txn.kind

        if (target_txn.kind in INFLOWS) != (new_kind in INFLOWS) and (
            JournalTabRole.PURCHASES in tab_policies or JournalTabRole.SALES in tab_policies
        ):
            issues.append(
                _error(
                    "side_tab_kind_change_manual",
                    "Ein Wechsel zwischen Kauf/Sparplan und Verkauf bei aktiven Nebenblättern "
                    "('Käufe'/'Verkäufe') erfordert manuelle Nachbearbeitung.",
                )
            )

        if "units" in changes:
            raw_units = changes["units"]
            if not _is_finite_decimal(raw_units) or raw_units <= _ZERO:  # type: ignore[operator]
                issues.append(_error("invalid_units", "Stückzahl muss eine positive Zahl sein."))
                new_units = target_txn.quantity
            else:
                new_units = raw_units  # type: ignore[assignment]
        else:
            new_units = target_txn.quantity

        def _opt_dec(field_name: str, default: Decimal | None, *, allow_neg: bool = False) -> Decimal | None:
            if field_name not in changes:
                return default
            val = changes[field_name]
            if val is None:
                return None
            if not _is_finite_decimal(val):
                issues.append(_error(f"invalid_{field_name}", f"{field_name} muss eine gültige Zahl sein."))
                return default
            if not allow_neg and val < _ZERO:  # type: ignore[operator]
                issues.append(_error(f"negative_{field_name}", f"{field_name} darf nicht negativ sein."))
                return default
            return val  # type: ignore[return-value]

        new_price = _opt_dec("price_eur", target_txn.price_eur)
        explicit_amount = _opt_dec("amount_eur", None) if "amount_eur" in changes else None
        new_fee = _opt_dec("fee_eur", existing_fee_dec)
        new_tax = _opt_dec("tax_eur", target_txn.tax_eur, allow_neg=True)

        if new_kind in INFLOWS:
            if "tax_eur" in changes and new_tax is not None and new_tax != _ZERO:
                issues.append(
                    _error("unexpected_tax", "Bei Kauf oder Sparplan muss steuern_eur leer bleiben.")
                )
            elif target_txn.kind not in INFLOWS:
                new_tax = None
        elif new_tax is None:
            new_tax = _ZERO

        if "broker_ref" in changes:
            new_ref = _clean_optional_text(changes["broker_ref"], "broker_ref", issues)
        else:
            new_ref = target_txn.broker_ref
        if "note" in changes:
            new_note = _clean_optional_text(changes["note"], "notiz", issues)
        else:
            existing_note = _cell_text(_cell_at(tx_grid, row_offset, tx_col_map["notiz"]))
            new_note = existing_note

        if issues:
            return _empty_correction_plan(
                clean_id,
                issues,
                isin=target_txn.isin,
                new_isin=new_isin,
                target_row=target_row,
                before_row=before_row,
            )

        if new_ref is not None:
            for other in before_tables.transactions:
                if other.txn_id != clean_id and other.broker_ref == new_ref:
                    issues.append(
                        _error(
                            "duplicate_broker_ref",
                            f"Doppelte broker_ref: bereits vergeben in Transaktion {other.txn_id}.",
                        )
                    )

        pricing_changed = bool(
            {"units", "price_eur", "amount_eur", "fee_eur", "kind"} & set(changes)
        )
        resolved_tx_fee: Decimal | None
        if pricing_changed:
            if "amount_eur" in changes:
                amt_input = explicit_amount
            elif new_price is not None:
                # Re-derive total amount from updated units/price/fee unless explicitly overridden.
                amt_input = None
            else:
                amt_input = target_txn.amount_eur
                if "units" in changes:
                    issues.append(
                        _warning(
                            "amount_kept",
                            "betrag_eur wurde mangels kurs_eur unverändert übernommen; bitte prüfen.",
                        )
                    )
            fee_for_resolve = new_fee
            keep_blank_fee = False
            if fee_for_resolve is None and new_kind in INFLOWS and "fee_eur" not in changes:
                if target_txn.kind not in INFLOWS:
                    fee_for_resolve = (
                        DEFAULT_BUY_FEE_EUR
                        if new_kind is TransactionKind.BUY
                        else DEFAULT_SAVINGS_PLAN_FEE_EUR
                    )
                elif (
                    new_kind is target_txn.kind
                    and target_txn.price_eur is not None
                    and target_txn.amount_eur is not None
                ):
                    # Preserve the existing row's implicit fee (e.g. 0 EUR) when gebuehr_eur is blank.
                    implied_fee = (
                        target_txn.amount_eur - target_txn.quantity * target_txn.price_eur
                    )
                    if implied_fee >= _ZERO:
                        fee_for_resolve = implied_fee
                        keep_blank_fee = True
                elif new_kind is target_txn.kind and new_price is None:
                    keep_blank_fee = True
            resolved_amount, resolved_tx_fee = _resolve_amount(
                kind=new_kind,
                units=new_units,
                price_eur=new_price,
                amount_eur=amt_input,
                fee_eur=fee_for_resolve,
                issues=issues,
            )
            if keep_blank_fee:
                resolved_tx_fee = None
        else:
            resolved_amount = target_txn.amount_eur
            resolved_tx_fee = existing_fee_dec if new_kind in INFLOWS else None

        if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues) or resolved_amount is None:
            return _empty_correction_plan(
                clean_id,
                issues,
                isin=target_txn.isin,
                new_isin=new_isin,
                target_row=target_row,
                before_row=before_row,
            )

        new_amount = resolved_amount
        assert new_isin is not None
        date_cell = (
            JournalCellValue.from_date(new_day)
            if "date" in changes
            else before_row["datum"]
        )
        after_row = {
            "txn_id": before_row["txn_id"],
            "datum": date_cell,
            "isin": (
                before_row["isin"]
                if "isin" not in changes
                else JournalCellValue.from_text(new_isin)
            ),
            "art": (
                before_row["art"]
                if "kind" not in changes
                else JournalCellValue.from_text(new_kind.value)
            ),
            "stueck": (
                before_row["stueck"]
                if "units" not in changes
                else _to_number_cell(new_units, "stueck", issues)
            ),
            "kurs_eur": (
                before_row["kurs_eur"]
                if "price_eur" not in changes
                else _to_number_cell(new_price, "kurs_eur", issues)
            ),
            "gebuehr_eur": (
                before_row["gebuehr_eur"]
                if (
                    "fee_eur" not in changes
                    and "kind" not in changes
                    and resolved_tx_fee == existing_fee_dec
                )
                else _to_number_cell(resolved_tx_fee, "gebuehr_eur", issues)
            ),
            "steuern_eur": (
                before_row["steuern_eur"]
                if "tax_eur" not in changes and "kind" not in changes
                else _to_number_cell(new_tax, "steuern_eur", issues)
            ),
            "betrag_eur": (
                before_row["betrag_eur"]
                if not pricing_changed
                else _to_number_cell(resolved_amount, "betrag_eur", issues)
            ),
            "bezug_txn_id": before_row["bezug_txn_id"],
            "broker_ref": (
                before_row["broker_ref"]
                if "broker_ref" not in changes
                else (
                    JournalCellValue.empty()
                    if new_ref is None
                    else JournalCellValue.from_text(new_ref)
                )
            ),
            "notiz": (
                before_row["notiz"]
                if "note" not in changes
                else (
                    JournalCellValue.empty()
                    if new_note is None
                    else JournalCellValue.from_text(new_note)
                )
            ),
        }

    # Verify at least one journal cell actually changes.
    tx_before_diff: dict[str, JournalCellValue] = {}
    tx_after_diff: dict[str, JournalCellValue] = {}
    for col_name in TRANSACTION_COLUMNS:
        if not before_row[col_name].same_value(after_row[col_name]):
            tx_before_diff[col_name] = before_row[col_name]
            tx_after_diff[col_name] = after_row[col_name]
    if not tx_after_diff:
        issues.append(
            _error("no_change", "Die angegebenen Änderungen entsprechen bereits dem aktuellen Stand.")
        )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            new_isin=new_isin,
            target_row=target_row,
            before_row=before_row,
            after_row=after_row,
        )

    assert new_isin is not None
    affected_isins = {target_txn.isin, new_isin}
    if not remove and new_isin != target_txn.isin and (
        new_isin in before_tables.incomplete or new_isin in before_ledger.invalid
    ):
        issues.append(
            _error(
                "existing_journal_invalid",
                f"Bestehendes Journal für ISIN '{new_isin}' ist fehlerhaft; "
                "Korrektur kann nicht sicher geprüft werden.",
            )
        )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            new_isin=new_isin,
            target_row=target_row,
            before_row=before_row,
            after_row=after_row,
        )

    # Round-trip the edited table through parse_tables and build_ledger.
    after_raw_rows = [list(row) for row in raw_tx_rows]
    replacement = [after_row[col].to_sheets_value() for col in TRANSACTION_COLUMNS]
    # Preserve column positions if the sheet has reordered headers.
    new_row_values: list[object] = [None] * len(tx_grid[0])
    for col_name, encoded in zip(TRANSACTION_COLUMNS, replacement):
        new_row_values[tx_col_map[col_name]] = encoded
    after_raw_rows[row_offset] = new_row_values
    after_tables = parse_tables([INSTRUMENT_COLUMNS], after_raw_rows, [PRICE_COLUMNS])
    for warn in after_tables.warnings:
        if warn.table == "transaktionen" and warn.source_row == target_row:
            issues.append(
                _error(
                    f"parser_{warn.code}",
                    f"Korrigierte Journalzeile ({target_row}) ist ungültig: {warn.message}",
                )
            )
    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            new_isin=new_isin,
            target_row=target_row,
            before_row=before_row,
            after_row=after_row,
        )

    after_ledger = build_ledger(after_tables.transactions)
    if affected_isins & after_ledger.invalid:
        oversell = later_oversell_issue(
            after_tables.transactions,
            after_ledger,
            affected_isins,
            action_label="Entfernung" if remove else "Änderung",
        )
        if oversell is not None:
            issues.append(oversell)
        else:
            issues.append(
                _error(
                    "journal_validation_failed",
                    f"Das resultierende Journal für '{', '.join(sorted(affected_isins))}' ist nicht konsistent.",
                )
            )
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            new_isin=new_isin,
            target_row=target_row,
            before_row=before_row,
            after_row=after_row,
        )

    affected_sales = compute_affected_sales(
        before_transactions=before_tables.transactions,
        after_transactions=after_tables.transactions,
        before_ledger=before_ledger,
        after_ledger=after_ledger,
        affected_isins=affected_isins,
    )

    row_changes: list[RowChange] = [
        RowChange(
            tab=JournalTabRole.TRANSACTIONS,
            row=target_row,
            mode=RowWriteMode.UPDATE_EXISTING,
            before=MappingProxyType(tx_before_diff),
            after=MappingProxyType(tx_after_diff),
        )
    ]

    # Side-tab checks for Käufe / Verkäufe when explicitly configured.
    target_after_txn = next(
        (txn for txn in after_tables.transactions if txn.source_row == target_row),
        None,
    )
    target_side_role = (
        JournalTabRole.PURCHASES
        if target_txn.kind in INFLOWS
        else JournalTabRole.SALES
        if target_txn.kind is TransactionKind.SALE
        else None
    )
    after_sale_by_id = {sale.txn_id: sale for sale in after_ledger.sales if sale.txn_id}
    affected_by_id = {sale.txn_id: sale for sale in affected_sales}
    before_tx_by_id = {txn.txn_id: txn for txn in before_tables.transactions}
    after_tx_by_id = {txn.txn_id: txn for txn in after_tables.transactions}

    for side_role in (JournalTabRole.PURCHASES, JournalTabRole.SALES):
        policy = tab_policies.get(side_role)
        if policy is None:
            if side_role is target_side_role:
                notes.append(
                    SideTabNote(
                        tab=side_role.value,
                        status="unconfigured",
                        message=f"Nebenblatt '{side_role.value}' ist nicht konfiguriert und wird nicht automatisch geändert.",
                    )
                )
            continue
        side_grid = grids.get(side_role)
        if side_grid is None:
            issues.append(
                _error("tab_not_configured", f"Nebenblatt '{side_role.value}' konnte nicht gelesen werden.")
            )
            continue
        side_col_map, side_headers, side_hdr_issue = _header_map(
            side_grid, policy.expected_headers, side_role.value
        )
        if side_hdr_issue is not None or side_col_map is None or side_headers is None:
            issues.append(side_hdr_issue or _error("changed_headers", "Überschriften ungültig."))
            continue
        if policy.header_row and _validate_tab_headers(side_grid, policy)[1] is not None:
            issues.append(
                _error("changed_headers", f"Überschriften in '{side_role.value}' wurden geändert.")
            )
            continue
        side_col_map, side_headers, side_writable = _planner_columns(
            policy, side_col_map, side_headers
        )

        if side_role is target_side_role:
            inst = instruments_by_isin.get(target_txn.isin)
            matches, match_err = _match_side_tab_rows(
                grid=side_grid,
                policy=policy,
                col_map=side_col_map,
                target=target_txn,
                instrument=inst,
            )
            if match_err is not None:
                issues.append(match_err)
                continue
            row_err = _side_tab_ambiguity_or_missing(side_role.value, clean_id, matches)
            if row_err is not None:
                issues.append(row_err)
                continue
            if not remove and new_isin != target_txn.isin and "isin" not in side_col_map and (
                "google_symbol" in side_col_map or "name" in side_col_map
            ):
                issues.append(
                    _error(
                        "side_tab_isin_change_manual",
                        f"ISIN-Änderung bei '{side_role.value}' ohne ISIN-Spalte "
                        "erfordert manuelle Nachbearbeitung.",
                    )
                )
                continue
            new_vals = dict(tx_after_diff)
            if policy.field_headers and not remove and new_isin != target_txn.isin:
                new_inst = instruments_by_isin.get(new_isin)
                for identity in ("name", "google_symbol"):
                    if identity in side_col_map:
                        new_vals[identity] = _to_text_cell(
                            getattr(new_inst, identity, None), identity, issues
                        )
            if (
                side_role is JournalTabRole.SALES
                and not remove
                and target_txn.txn_id in after_sale_by_id
                and target_txn.txn_id in affected_by_id
            ):
                sale_res = after_sale_by_id[target_txn.txn_id]
                affected_target = affected_by_id[target_txn.txn_id]
                fifo_cost = _round_eur(sale_res.cost_eur)
                realized_bt = _round_eur(sale_res.realized_eur)
                tax_val = _round_eur(
                    (target_after_txn.tax_eur if target_after_txn and target_after_txn.tax_eur is not None else _ZERO)
                )
                realized_at = _round_eur(realized_bt - tax_val)
                new_vals["fifo_cost_eur"] = _to_number_cell(fifo_cost, "FIFO-Einstand", issues)
                if affected_target.fifo_cost_before_eur != affected_target.fifo_cost_after_eur:
                    new_vals["fifo_cost_source"] = JournalCellValue.from_text("berechnet")
                new_vals["realized_before_tax_eur"] = _to_number_cell(
                    realized_bt, "Ergebnis vor Steuer", issues
                )
                new_vals["realized_after_tax_eur"] = _to_number_cell(
                    realized_at, "Ergebnis nach Steuer", issues
                )
            side_change = _build_side_tab_row_update(
                grid=side_grid,
                policy=policy,
                col_map=side_col_map,
                headers=side_headers,
                writable=side_writable,
                row_num=matches[0],
                new_values=new_vals,
                clear_all_writable=remove,
                issues=issues,
                notes=notes,
            )
            if side_change is not None:
                row_changes.append(side_change)

        # Propagate recalculated FIFO figures into Verkäufe for affected later sales.
        if side_role is JournalTabRole.SALES and (
            set(side_col_map) & side_writable & _FIFO_SIDE_TAB_FIELDS
        ):
            for sale in affected_sales:
                if sale.txn_id == clean_id:
                    continue
                before_sale_tx = before_tx_by_id.get(sale.txn_id)
                after_sale_tx = after_tx_by_id.get(sale.txn_id)
                if before_sale_tx is None or after_sale_tx is None:
                    continue
                if before_sale_tx.kind is not TransactionKind.SALE:
                    notes.append(
                        SideTabNote(
                            tab=side_role.value,
                            status="skipped_non_sale",
                            message=(
                                f"Abgang {sale.txn_id} ({before_sale_tx.kind.value}) ist kein "
                                f"Verkauf und wird in '{side_role.value}' nicht automatisch geändert."
                            ),
                        )
                    )
                    continue
                inst = instruments_by_isin.get(before_sale_tx.isin)
                matches, match_err = _match_side_tab_rows(
                    grid=side_grid,
                    policy=policy,
                    col_map=side_col_map,
                    target=before_sale_tx,
                    instrument=inst,
                )
                if match_err is not None:
                    issues.append(match_err)
                    continue
                row_err = _side_tab_ambiguity_or_missing(side_role.value, sale.txn_id, matches)
                if row_err is not None:
                    issues.append(row_err)
                    continue
                sale_updates = {
                    "fifo_cost_eur": _to_number_cell(
                        sale.fifo_cost_after_eur, "FIFO-Einstand", issues
                    ),
                    "realized_before_tax_eur": _to_number_cell(
                        sale.realized_before_tax_after_eur, "Ergebnis vor Steuer", issues
                    ),
                    "realized_after_tax_eur": _to_number_cell(
                        sale.realized_after_tax_after_eur, "Ergebnis nach Steuer", issues
                    ),
                }
                if sale.fifo_cost_before_eur != sale.fifo_cost_after_eur:
                    sale_updates["fifo_cost_source"] = JournalCellValue.from_text("berechnet")
                side_change = _build_side_tab_row_update(
                    grid=side_grid,
                    policy=policy,
                    col_map=side_col_map,
                    headers=side_headers,
                    writable=side_writable,
                    row_num=matches[0],
                    new_values=sale_updates,
                    clear_all_writable=False,
                    issues=issues,
                    notes=notes,
                    allow_formula_skip=True,
                )
                if side_change is not None:
                    row_changes.append(side_change)

    # Check Depot Investiert updates when Depot is configured.
    depot_policy = tab_policies.get(JournalTabRole.DEPOT)
    if depot_policy is None:
        notes.append(
            SideTabNote(
                tab=JournalTabRole.DEPOT.value,
                status="unconfigured",
                message="Nebenblatt 'Depot' ist nicht konfiguriert und wird nicht automatisch geändert.",
            )
        )
    else:
        depot_grid = grids.get(JournalTabRole.DEPOT)
        if depot_grid is None:
            issues.append(
                _error("tab_not_configured", "Nebenblatt 'Depot' konnte nicht gelesen werden.")
            )
        else:
            depot_col_map, depot_headers, depot_hdr_issue = _header_map(
                depot_grid, depot_policy.expected_headers, JournalTabRole.DEPOT.value
            )
            if depot_hdr_issue is not None or depot_col_map is None or depot_headers is None:
                issues.append(depot_hdr_issue or _error("changed_headers", "Überschriften ungültig."))
            else:
                if depot_policy.field_headers:
                    depot_col_map["isin"] = depot_col_map[
                        _normal_header(depot_policy.field_headers["isin"])
                    ]
                inv_norm = next(iter(depot_policy.normalized_writable_columns()))
                if inv_norm not in DEPOT_ALLOWED_INVESTED_COLUMNS:
                    issues.append(
                        _error("forbidden_column", "Im Depot-Blatt ist nur Investiert erlaubt.")
                    )
                else:
                    for isin in sorted(affected_isins):
                        bh = before_ledger.holdings.get(isin)
                        ah = after_ledger.holdings.get(isin)
                        qty_b = bh.quantity if bh is not None else _ZERO
                        qty_a = ah.quantity if ah is not None else _ZERO
                        rem_b = bh.remaining_cost_eur if bh is not None else _ZERO
                        rem_a = ah.remaining_cost_eur if ah is not None else _ZERO
                        if qty_b == _ZERO and qty_a == _ZERO:
                            continue
                        inst = instruments_by_isin.get(isin)
                        matches, match_err = _match_depot_rows(
                            grid=depot_grid,
                            policy=depot_policy,
                            col_map=depot_col_map,
                            isin=isin,
                            instrument=inst,
                        )
                        if match_err is not None:
                            issues.append(match_err)
                            continue
                        row_err = _side_tab_ambiguity_or_missing(
                            JournalTabRole.DEPOT.value, isin, matches
                        )
                        if row_err is not None:
                            issues.append(row_err)
                            continue
                        depot_row = matches[0]
                        inv_cell = _cell_at(depot_grid, depot_row - 1, depot_col_map[inv_norm])
                        if inv_cell.formula is not None:
                            notes.append(
                                SideTabNote(
                                    tab=JournalTabRole.DEPOT.value,
                                    row=depot_row,
                                    status="formula_preserved",
                                    message=(
                                        f"Formel in 'Depot' (Zeile {depot_row}, "
                                        f"'{depot_headers[inv_norm]}') bleibt unverändert."
                                    ),
                                )
                            )
                            continue
                        if inv_cell.is_error:
                            issues.append(
                                _error(
                                    "cell_error_in_target",
                                    f"Zelle in 'Depot' (Zeile {depot_row}, '{depot_headers[inv_norm]}') "
                                    "enthält einen Sheet-Fehler; nichts wird geändert.",
                                )
                            )
                            continue
                        current_val = grid_cell_to_journal_value(inv_cell)
                        if current_val is None:
                            issues.append(
                                _error(
                                    "unsupported_cell_value",
                                    f"Zellwert in 'Depot' (Zeile {depot_row}, '{depot_headers[inv_norm]}') "
                                    "kann nicht verlustfrei protokolliert werden; bitte manuell korrigieren.",
                                )
                            )
                            continue
                        current_num = _cell_decimal(inv_cell, euro=True)
                        if qty_b > _ZERO and qty_a == _ZERO and not remove and target_txn.kind is TransactionKind.SALE:
                            # Turning a partial sale into a complete sale leaves Investiert unchanged.
                            notes.append(
                                SideTabNote(
                                    tab=JournalTabRole.DEPOT.value,
                                    row=depot_row,
                                    status="unchanged",
                                )
                            )
                            continue
                        if current_num is None or (qty_b == _ZERO and qty_a > _ZERO):
                            new_inv = _round_eur(rem_a)
                        else:
                            new_inv = _round_eur(current_num + (rem_a - rem_b))
                        if new_inv < _ZERO:
                            issues.append(
                                _warning(
                                    "negative_invested",
                                    f"Neuer Wert in 'Depot' (Zeile {depot_row}) für Investiert "
                                    f"wäre negativ ({new_inv} €).",
                                )
                            )
                        target_val = _to_number_cell(new_inv, "Investiert", issues)
                        if current_val.same_value(target_val) or target_val.matches_cell(inv_cell):
                            notes.append(
                                SideTabNote(
                                    tab=JournalTabRole.DEPOT.value,
                                    row=depot_row,
                                    status="unchanged",
                                )
                            )
                            continue
                        notes.append(
                            SideTabNote(
                                tab=JournalTabRole.DEPOT.value,
                                row=depot_row,
                                status="updated",
                            )
                        )
                        row_changes.append(
                            RowChange(
                                tab=JournalTabRole.DEPOT,
                                row=depot_row,
                                mode=RowWriteMode.UPDATE_EXISTING,
                                before=MappingProxyType({depot_headers[inv_norm]: current_val}),
                                after=MappingProxyType({depot_headers[inv_norm]: target_val}),
                            )
                        )

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return _empty_correction_plan(
            clean_id,
            issues,
            remove=remove,
            isin=target_txn.isin,
            new_isin=new_isin,
            target_row=target_row,
            before_row=before_row,
            after_row=after_row,
            side_tab_notes=notes,
        )

    before_holding = before_ledger.holdings.get(target_txn.isin)
    after_holding = after_ledger.holdings.get(target_txn.isin)
    units_before = before_holding.quantity if before_holding is not None else _ZERO
    units_after = after_holding.quantity if after_holding is not None else _ZERO
    cost_before = _round_eur(
        before_holding.remaining_cost_eur if before_holding is not None else _ZERO
    )
    cost_after = _round_eur(
        after_holding.remaining_cost_eur if after_holding is not None else _ZERO
    )

    return CorrectionPlan(
        txn_id=clean_id,
        isin=target_txn.isin,
        new_isin=new_isin,
        target_row=target_row,
        remove=remove,
        row_changes=_merge_row_changes(row_changes),
        before_row=MappingProxyType(before_row),
        after_row=MappingProxyType(after_row),
        units_before=units_before,
        units_after=units_after,
        tx_units_before=target_txn.quantity,
        tx_units_after=new_units,
        cost_before_eur=cost_before,
        cost_after_eur=cost_after,
        tx_amount_before_eur=(
            None if target_txn.amount_eur is None else _round_eur(target_txn.amount_eur)
        ),
        tx_amount_after_eur=None if new_amount is None else _round_eur(new_amount),
        affected_sales=affected_sales,
        side_tab_notes=tuple(notes),
        issues=tuple(issues),
    )
