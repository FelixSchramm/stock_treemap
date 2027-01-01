"""Pure planning for new positions across Instrumente, Kurse_manuell and Depot (#514).

Handles:
- Formula shifting for Google Sheets ``insertDimension`` row insertions and
  relative-row adaptation when copying formulas from a neighbouring ``Depot`` row.
- Detection of the ``Depot`` position block strictly from row 10 onward (never
  rows 2 to 9) and insertion strictly above the last position (never below it).
- Strict validation of required master data (``name``, ``instrument_type``,
  ``category``) for unknown ISINs while rejecting derivatives and keeping
  ``geprueft`` permanently empty.

No I/O, network or write side effects.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from portfolio_dashboard.booking_plan import (
    PlanIssue,
    _clean_optional_text,
    _error,
    _round_eur,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_writer import (
    DEPOT_ALLOWED_INVESTED_COLUMNS,
    DEPOT_FORBIDDEN_COLUMNS,
    DEPOT_MIN_INSERT_ROW,
    DepotRowInsert,
    JournalCellValue,
    JournalTabRole,
    RowChange,
    RowWriteMode,
)
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_parser import (
    _SUMMARY_LABELS,
    SHEET_HEADERS,
    _normal_header,
)
from portfolio_dashboard.watchlist_writer import _cell_at, _GridCell

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_SUM_CALL_RE = re.compile(r"(?<![A-Za-z0-9_])(?:SUM|SUMME)\s*\(", re.IGNORECASE)
_FORMULA_TOKEN_RE = re.compile(
    r'"(?:""|[^"])*"'
    r"|(?:(?P<rsheet>'(?:[^']|'')+'|\w+)!)?"
    r"(?<![\w.$])(?P<rc1>\$?[A-Z]{1,3})(?P<rr1a>\$?)(?P<rr1>[1-9][0-9]*)"
    r":(?P<rc2>\$?[A-Z]{1,3})(?P<rr2a>\$?)(?P<rr2>[1-9][0-9]*)(?![\w(!])"
    r"|(?:(?P<csheet>'(?:[^']|'')+'|\w+)!)?"
    r"(?<![\w.$])(?P<cc>\$?[A-Z]{1,3})(?P<cra>\$?)(?P<cr>[1-9][0-9]*)(?![\w(!])"
)
_TYPE_LABELS: dict[str, InstrumentType] = {
    "aktie": InstrumentType.STOCK,
    "etf": InstrumentType.ETF,
}
_FIELD_LABELS_DE: dict[str, str] = {
    "name": "Name (name)",
    "instrument_type": "Typ (instrument_type: Aktie oder ETF)",
    "category": "Kategorie (category)",
}


@dataclass(frozen=True, slots=True)
class NewInstrumentInput:
    """Validated master data for a first purchase of an unknown ISIN."""

    isin: str
    name: str
    instrument_type: InstrumentType
    category: str
    equity_form: EquityForm | None = None
    share_class: str | None = None
    google_symbol: str | None = None
    yahoo_symbol: str | None = None
    yahoo_venue: str | None = None
    currency: str | None = None

    @property
    def type_label(self) -> str:
        """Return the German Sheet label (``Aktie`` or ``ETF``)."""
        return "Aktie" if self.instrument_type is InstrumentType.STOCK else "ETF"

    @property
    def display_ticker(self) -> str | None:
        """Extract the short ticker from ``google_symbol`` (``NASDAQ:ABCD`` -> ``ABCD``)."""
        if self.google_symbol is None:
            return None
        ticker = self.google_symbol.rsplit(":", 1)[-1].strip()
        return ticker or None


@dataclass(frozen=True, slots=True)
class DepotPositionBlock:
    """Contiguous ``Depot`` position block starting at or below row 10."""

    first_row: int
    last_row: int
    sum_rows: tuple[tuple[int, Mapping[str, str]], ...]


@dataclass(frozen=True, slots=True)
class NewPositionPlan:
    """Planned rows across ``Instrumente``, ``Kurse_manuell`` and ``Depot``."""

    row_changes: tuple[RowChange, ...]
    depot_insert: DepotRowInsert
    instrument_row: int
    price_row: int | None
    price_skipped_existing: bool


def _unquote_sheet_prefix(raw: str) -> str:
    """Strip surrounding single quotes and unescape doubled quotes in a sheet name."""
    if len(raw) >= 2 and raw[0] == "'" and raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw


def _is_target_sheet(raw_sheet: str | None, target_sheet: str) -> bool:
    """Return True when a reference prefix is unqualified or names ``target_sheet``."""
    if raw_sheet is None:
        return True
    return _unquote_sheet_prefix(raw_sheet).casefold() == target_sheet.casefold()


def shift_formula_for_row_insert(
    formula: str,
    *,
    insert_row: int,
    target_sheet: str = JournalTabRole.DEPOT.value,
) -> str:
    """Shift same-sheet A1 references to model Google Sheets ``insertDimension``.

    Ranges spanning ``insert_row`` (``lo < insert_row <= hi``) expand by one row;
    references at or below ``insert_row`` shift down by one row (including
    ``$``-locked rows, matching Google Sheets). Cross-sheet references and string
    literals stay untouched.

    :param formula: Source formula in A1 notation starting with ``=``.
    :param insert_row: 1-based row number where the blank row is inserted.
    :param target_sheet: Title of the sheet receiving the inserted row.
    :return: Updated formula string.
    """
    if type(formula) is not str or not formula.startswith("="):
        raise ValueError("formula must start with '='")
    if type(insert_row) is not int or insert_row < 1:
        raise ValueError("insert_row must be >= 1")

    def _replace(match: re.Match[str]) -> str:
        text = match.group(0)
        if text.startswith('"'):
            return text
        if match.group("rc1") is not None:
            raw_sheet = match.group("rsheet")
            if not _is_target_sheet(raw_sheet, target_sheet):
                return text
            r1 = int(match.group("rr1"))
            r2 = int(match.group("rr2"))
            lo, hi = min(r1, r2), max(r1, r2)
            if insert_row <= lo:
                new_r1, new_r2 = r1 + 1, r2 + 1
            elif lo < insert_row <= hi:
                new_r1 = r1 + 1 if r1 == hi else r1
                new_r2 = r2 + 1 if r2 == hi else r2
            else:
                return text
            prefix = f"{raw_sheet}!" if raw_sheet is not None else ""
            return (
                f"{prefix}{match.group('rc1')}{match.group('rr1a')}{new_r1}"
                f":{match.group('rc2')}{match.group('rr2a')}{new_r2}"
            )
        raw_sheet = match.group("csheet")
        if not _is_target_sheet(raw_sheet, target_sheet):
            return text
        row = int(match.group("cr"))
        if row < insert_row:
            return text
        prefix = f"{raw_sheet}!" if raw_sheet is not None else ""
        return f"{prefix}{match.group('cc')}{match.group('cra')}{row + 1}"

    return _FORMULA_TOKEN_RE.sub(_replace, formula)


def adapt_formula_for_row(formula: str, *, from_row: int, to_row: int) -> str:
    """Shift relative row references in ``formula`` from ``from_row`` to ``to_row``.

    Absolute row references (prefixed with ``$``) and string literals stay intact.

    :param formula: Source formula in A1 notation starting with ``=``.
    :param from_row: 1-based row number of the source formula.
    :param to_row: 1-based row number of the destination row.
    :return: Adapted formula pointing relative row references to ``to_row``.
    """
    if type(formula) is not str or not formula.startswith("="):
        raise ValueError("formula must start with '='")
    delta = to_row - from_row
    if delta == 0:
        return formula

    def _shift_row(row_num: int) -> int:
        shifted = row_num + delta
        if shifted < 1:
            raise ValueError("adapted formula row reference is below row 1")
        return shifted

    def _replace(match: re.Match[str]) -> str:
        text = match.group(0)
        if text.startswith('"'):
            return text
        if match.group("rc1") is not None:
            raw_sheet = match.group("rsheet")
            r1_abs = match.group("rr1a")
            r2_abs = match.group("rr2a")
            r1 = int(match.group("rr1")) if r1_abs else _shift_row(int(match.group("rr1")))
            r2 = int(match.group("rr2")) if r2_abs else _shift_row(int(match.group("rr2")))
            prefix = f"{raw_sheet}!" if raw_sheet is not None else ""
            return (
                f"{prefix}{match.group('rc1')}{r1_abs}{r1}"
                f":{match.group('rc2')}{r2_abs}{r2}"
            )
        raw_sheet = match.group("csheet")
        row_abs = match.group("cra")
        if row_abs:
            return text
        new_row = _shift_row(int(match.group("cr")))
        prefix = f"{raw_sheet}!" if raw_sheet is not None else ""
        return f"{prefix}{match.group('cc')}{new_row}"

    return _FORMULA_TOKEN_RE.sub(_replace, formula)


def _is_summary_row(
    rows: Sequence[Sequence[_GridCell]],
    row_offset: int,
    position_col: int,
    column_count: int,
) -> bool:
    """Return True when a ``Depot`` row is a summary row rather than a position."""
    pos_cell = _cell_at(rows, row_offset, position_col)
    if type(pos_cell.effective) is str and pos_cell.effective.strip().casefold() in _SUMMARY_LABELS:
        return True
    for col_idx in range(column_count):
        formula = _cell_at(rows, row_offset, col_idx).formula
        if formula is not None and _SUM_CALL_RE.search(formula):
            return True
    return False


def _row_is_empty(
    rows: Sequence[Sequence[_GridCell]],
    row_offset: int,
    column_count: int,
) -> bool:
    """Return True when every cell across ``0..column_count-1`` is empty."""
    return all(
        _cell_at(rows, row_offset, col_idx).is_completely_empty
        for col_idx in range(column_count)
    )


def find_depot_position_block(
    rows: Sequence[Sequence[_GridCell]],
    header_map: Mapping[str, int],
    *,
    column_count: int = len(SHEET_HEADERS),
) -> tuple[DepotPositionBlock | None, PlanIssue | None]:
    """Locate the contiguous ``Depot`` position block strictly at or below row 10.

    Returns an error when no block exists at row >= 10 or when only a single
    position row exists (where inserting above it would shift rather than expand
    a ``SUM(r:r)`` range).
    """
    position_col = header_map.get(_normal_header("Position"))
    if position_col is None:
        return None, _error("depot_headers_invalid", "Spalte 'Position' fehlt im Depot-Blatt.")

    first_row: int | None = None
    last_row: int | None = None
    for row_num in range(DEPOT_MIN_INSERT_ROW, len(rows) + 1):
        row_offset = row_num - 1
        if _row_is_empty(rows, row_offset, column_count):
            if first_row is not None:
                break
            continue
        if _is_summary_row(rows, row_offset, position_col, column_count):
            if first_row is not None:
                break
            continue
        if first_row is None:
            first_row = row_num
        last_row = row_num

    if first_row is None or last_row is None:
        return None, _error(
            "depot_position_block_not_found",
            "Im Depot-Blatt wurde ab Zeile 10 kein Positionsblock gefunden; "
            "Zeilen 2 bis 9 werden nie verändert.",
        )
    if last_row <= first_row:
        return None, _error(
            "depot_position_block_single_row",
            "Im Depot-Blatt liegt nur eine einzelne Positionszeile vor; "
            "bitte die neue Zeile manuell einfügen, damit Summenformeln sicher mitwachsen.",
        )

    # Collect summary rows immediately below the block (allowing blank separator rows).
    sum_rows: list[tuple[int, Mapping[str, str]]] = []
    headers_by_col = {col_idx: header for header, col_idx in header_map.items()}
    for row_num in range(last_row + 1, min(len(rows), last_row + 10) + 1):
        row_offset = row_num - 1
        if _row_is_empty(rows, row_offset, column_count):
            continue
        if not _is_summary_row(rows, row_offset, position_col, column_count):
            break
        formulas: dict[str, str] = {}
        for col_idx in range(column_count):
            formula = _cell_at(rows, row_offset, col_idx).formula
            if formula is not None and col_idx in headers_by_col:
                formulas[headers_by_col[col_idx]] = formula
        if formulas:
            sum_rows.append((row_num, MappingProxyType(formulas)))

    return DepotPositionBlock(first_row, last_row, tuple(sum_rows)), None


def validate_new_instrument_fields(
    *,
    isin: str,
    name: str | None,
    instrument_type: str | None,
    category: str | None,
    equity_form: str | None = None,
    share_class: str | None = None,
    google_symbol: str | None = None,
    yahoo_symbol: str | None = None,
    yahoo_venue: str | None = None,
    currency: str | None = None,
) -> tuple[NewInstrumentInput | None, list[PlanIssue], list[str]]:
    """Validate master data required to add an unknown ISIN without setting ``geprueft``.

    :return: ``(validated_input_or_None, error_issues, missing_field_names)``.
    """
    issues: list[PlanIssue] = []
    missing_fields: list[str] = []

    clean_name = _clean_optional_text(name, "name", issues)
    clean_category = _clean_optional_text(category, "category", issues)
    raw_type = _clean_optional_text(instrument_type, "instrument_type", issues)
    clean_equity_form = _clean_optional_text(equity_form, "equity_form", issues)
    clean_share_class = _clean_optional_text(share_class, "share_class", issues)
    clean_google = _clean_optional_text(google_symbol, "google_symbol", issues)
    clean_yahoo_sym = _clean_optional_text(yahoo_symbol, "yahoo_symbol", issues)
    clean_yahoo_venue = _clean_optional_text(yahoo_venue, "yahoo_venue", issues)
    clean_currency = _clean_optional_text(currency, "currency", issues)

    if clean_name is None:
        missing_fields.append("name")
    parsed_type: InstrumentType | None = None
    if raw_type is None:
        missing_fields.append("instrument_type")
    else:
        folded = raw_type.casefold()
        if folded == "derivat":
            issues.append(
                _error(
                    "unsupported_security_type",
                    "Derivate werden beim automatischen Anlegen nicht unterstützt.",
                )
            )
        elif folded not in _TYPE_LABELS:
            issues.append(
                _error(
                    "invalid_instrument_type",
                    "Ungültiger Typ; erlaubt sind nur 'Aktie' oder 'ETF'.",
                )
            )
        else:
            parsed_type = _TYPE_LABELS[folded]
    if clean_category is None:
        missing_fields.append("category")

    if missing_fields:
        labels = ", ".join(_FIELD_LABELS_DE[field] for field in missing_fields)
        issues.insert(
            0,
            _error(
                "unknown_isin",
                f"Unbekannte ISIN '{isin}': Für eine neue Position fehlen folgende "
                f"Pflichtangaben: {labels}.",
            ),
        )

    parsed_form: EquityForm | None = None
    if clean_equity_form is not None:
        if parsed_type is InstrumentType.ETF:
            issues.append(
                _error(
                    "incompatible_share_metadata",
                    "aktienform darf nur für Aktien angegeben werden, nicht für ETFs.",
                )
            )
        else:
            try:
                parsed_form = EquityForm(clean_equity_form.casefold())
            except ValueError:
                issues.append(
                    _error(
                        "invalid_equity_form",
                        "aktienform muss 'share' oder 'adr' sein.",
                    )
                )

    if clean_share_class is not None and parsed_type is InstrumentType.STOCK:
        issues.append(
            _error(
                "incompatible_share_metadata",
                "anteilsklasse darf nur für ETFs angegeben werden, nicht für Aktien.",
            )
        )

    normalized_currency: str | None = None
    if clean_currency is not None:
        upper_currency = clean_currency.upper()
        if not _CURRENCY_RE.fullmatch(upper_currency):
            issues.append(
                _error(
                    "invalid_currency",
                    "waehrung muss ein dreistelliger ISO-4217-Code sein (z. B. EUR oder USD).",
                )
            )
        else:
            normalized_currency = upper_currency

    if issues or clean_name is None or parsed_type is None or clean_category is None:
        return None, issues, missing_fields

    return (
        NewInstrumentInput(
            isin=isin,
            name=clean_name,
            instrument_type=parsed_type,
            category=clean_category,
            equity_form=parsed_form,
            share_class=clean_share_class,
            google_symbol=clean_google,
            yahoo_symbol=clean_yahoo_sym,
            yahoo_venue=clean_yahoo_venue.upper() if clean_yahoo_venue else None,
            currency=normalized_currency,
        ),
        [],
        [],
    )


def _derive_manual_price(
    *,
    price_eur: Decimal | None,
    resolved_amount_eur: Decimal,
    fee_eur: Decimal | None,
    units: Decimal,
) -> Decimal:
    """Return the exact trade price or a rounded EUR per-unit fallback."""
    if price_eur is not None:
        return price_eur
    net = resolved_amount_eur - (fee_eur if fee_eur is not None else Decimal("0"))
    base = net if net >= Decimal("0") else resolved_amount_eur
    return _round_eur(base / units)


def _build_depot_insert_cells(
    *,
    instrument: NewInstrumentInput,
    depot_rows: Sequence[Sequence[_GridCell]],
    depot_headers: Mapping[str, str],
    depot_header_map: Mapping[str, int],
    neighbour_row: int,
    insert_row: int,
    invested_eur: Decimal,
    sheet_title: str,
    isin_header: str | None,
) -> tuple[dict[str, JournalCellValue], dict[str, str], list[PlanIssue]]:
    """Populate new ``Depot`` row values by adapting neighbour formulas and filling inputs."""
    issues: list[PlanIssue] = []
    after: dict[str, JournalCellValue] = {}
    neighbour_formulas: dict[str, str] = {}

    literal_by_norm: dict[str, JournalCellValue | None] = {
        _normal_header("Position"): JournalCellValue.from_text(instrument.name),
        _normal_header("Ticker"): (
            JournalCellValue.from_text(instrument.display_ticker)
            if instrument.display_ticker is not None
            else None
        ),
        _normal_header("Typ"): JournalCellValue.from_text(instrument.type_label),
        _normal_header("Symbol (Google Finance)"): (
            JournalCellValue.from_text(instrument.google_symbol)
            if instrument.google_symbol is not None
            else None
        ),
        _normal_header("Währung"): (
            JournalCellValue.from_text(instrument.currency)
            if instrument.currency is not None
            else None
        ),
        _normal_header("Kategorie"): JournalCellValue.from_text(instrument.category),
    }
    invested_cell = JournalCellValue.from_number(invested_eur)
    for invested_col in DEPOT_ALLOWED_INVESTED_COLUMNS:
        literal_by_norm[invested_col] = invested_cell
    if isin_header is not None:
        literal_by_norm[_normal_header(isin_header)] = JournalCellValue.from_text(instrument.isin)

    for norm, col_idx in sorted(depot_header_map.items(), key=lambda item: item[1]):
        header = depot_headers[norm]
        neighbour_cell = _cell_at(depot_rows, neighbour_row - 1, col_idx)
        if neighbour_cell.formula is not None:
            neighbour_formulas[header] = neighbour_cell.formula
            try:
                post_insert = shift_formula_for_row_insert(
                    neighbour_cell.formula,
                    insert_row=insert_row,
                    target_sheet=sheet_title,
                )
                adapted = adapt_formula_for_row(
                    post_insert,
                    from_row=neighbour_row,
                    to_row=insert_row,
                )
                after[header] = JournalCellValue.from_formula(adapted)
            except ValueError:
                issues.append(
                    _error(
                        "formula_adapt_failed",
                        f"Formel in Depot-Spalte '{header}' (Zeile {neighbour_row}) "
                        "konnte nicht sicher angepasst werden.",
                    )
                )
            continue
        if norm in DEPOT_FORBIDDEN_COLUMNS:
            continue
        literal = literal_by_norm.get(norm)
        if literal is not None:
            after[header] = literal

    return after, neighbour_formulas, issues


def plan_new_position_rows(
    *,
    instrument: NewInstrumentInput,
    trade_day: date,
    units: Decimal,
    price_eur: Decimal | None,
    resolved_amount_eur: Decimal,
    fee_eur: Decimal | None,
    instrument_row: int,
    price_row: int,
    price_already_exists: bool,
    depot_rows: Sequence[Sequence[_GridCell]],
    depot_headers: Mapping[str, str],
    depot_header_map: Mapping[str, int],
    depot_title: str = JournalTabRole.DEPOT.value,
    depot_isin_header: str | None = None,
) -> tuple[NewPositionPlan | None, list[PlanIssue]]:
    """Build ``Instrumente``, optional ``Kurse_manuell`` and ``Depot`` insert plans.

    ``geprueft`` and ``basiswert_isin`` are never written. ``depot_title`` and
    ``depot_isin_header`` come from a private tab layout.
    """
    block, block_err = find_depot_position_block(
        depot_rows, depot_header_map, column_count=len(SHEET_HEADERS)
    )
    if block_err is not None or block is None:
        assert block_err is not None
        return None, [block_err]

    # Insert right before the last position so SUM(first:last) expands cleanly
    # and the new row is never in rows 2..9 and never below the last position.
    insert_row = block.last_row
    neighbour_row = insert_row - 1

    depot_after, neighbour_formulas, formula_issues = _build_depot_insert_cells(
        instrument=instrument,
        depot_rows=depot_rows,
        depot_headers=depot_headers,
        depot_header_map=depot_header_map,
        neighbour_row=neighbour_row,
        insert_row=insert_row,
        invested_eur=resolved_amount_eur,
        sheet_title=depot_title,
        isin_header=depot_isin_header,
    )
    if formula_issues:
        return None, formula_issues

    inst_after: dict[str, JournalCellValue] = {
        "isin": JournalCellValue.from_text(instrument.isin),
        "name": JournalCellValue.from_text(instrument.name),
        "typ": JournalCellValue.from_text(instrument.type_label),
        "kategorie": JournalCellValue.from_text(instrument.category),
    }
    if instrument.equity_form is not None:
        inst_after["aktienform"] = JournalCellValue.from_text(instrument.equity_form.value)
    if instrument.share_class is not None:
        inst_after["anteilsklasse"] = JournalCellValue.from_text(instrument.share_class)
    if instrument.google_symbol is not None:
        inst_after["google_symbol"] = JournalCellValue.from_text(instrument.google_symbol)
    if instrument.yahoo_symbol is not None:
        inst_after["yahoo_symbol"] = JournalCellValue.from_text(instrument.yahoo_symbol)
    if instrument.yahoo_venue is not None:
        inst_after["yahoo_handelsplatz"] = JournalCellValue.from_text(instrument.yahoo_venue)
    if instrument.currency is not None:
        inst_after["waehrung"] = JournalCellValue.from_text(instrument.currency)

    row_changes: list[RowChange] = [
        RowChange(
            tab=JournalTabRole.INSTRUMENTS,
            row=instrument_row,
            mode=RowWriteMode.APPEND_EMPTY,
            after=MappingProxyType(inst_after),
        )
    ]

    actual_price_row: int | None = None
    if not price_already_exists:
        derived_price = _derive_manual_price(
            price_eur=price_eur,
            resolved_amount_eur=resolved_amount_eur,
            fee_eur=fee_eur,
            units=units,
        )
        price_after = {
            "isin": JournalCellValue.from_text(instrument.isin),
            "datum": JournalCellValue.from_date(trade_day),
            "kurs_eur": JournalCellValue.from_number(derived_price),
        }
        row_changes.append(
            RowChange(
                tab=JournalTabRole.MANUAL_PRICES,
                row=price_row,
                mode=RowWriteMode.APPEND_EMPTY,
                after=MappingProxyType(price_after),
            )
        )
        actual_price_row = price_row

    sum_rows_named = tuple(
        (
            sum_row,
            MappingProxyType(
                {depot_headers[norm]: formula for norm, formula in formulas.items()}
            ),
        )
        for sum_row, formulas in block.sum_rows
    )
    depot_insert = DepotRowInsert(
        insert_row=insert_row,
        neighbour_row=neighbour_row,
        block_first_row=block.first_row,
        block_last_row=block.last_row,
        after=MappingProxyType(depot_after),
        expected_neighbour_formulas=MappingProxyType(neighbour_formulas),
        expected_sum_rows=sum_rows_named,
    )
    return (
        NewPositionPlan(
            row_changes=tuple(row_changes),
            depot_insert=depot_insert,
            instrument_row=instrument_row,
            price_row=actual_price_row,
            price_skipped_existing=price_already_exists,
        ),
        [],
    )
