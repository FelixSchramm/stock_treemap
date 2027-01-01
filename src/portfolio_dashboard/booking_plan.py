"""Pure planner turning a completed trade into checked Sheet changes (#511).

Computes exact ``Decimal`` amounts, the next never-reused ``txn_id``, FIFO cost
and realised result for sales via :mod:`portfolio_dashboard.ledger`, the
``Investiert`` effect, duplicate/consistency/chronology checks, and validates
the resulting journal through :func:`portfolio_dashboard.sheet_tables.parse_tables`
and :func:`portfolio_dashboard.ledger.build_ledger`. No I/O, network or writes.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from portfolio_dashboard.analysis_report_store import _FORBIDDEN_CONTROL_RE
from portfolio_dashboard.journal_writer import (
    _MAX_TEXT_LEN,
    DEPOT_ALLOWED_INVESTED_COLUMNS,
    JournalCellValue,
    JournalTabRole,
    RowChange,
    RowWriteMode,
    date_to_serial,
)
from portfolio_dashboard.ledger import (
    INFLOWS,
    Ledger,
    Transaction,
    TransactionKind,
    build_ledger,
)
from portfolio_dashboard.sheet_parser import _normal_header
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
    _isin,
    parse_tables,
)

TOLERANCE_EUR = Decimal("0.02")
DEFAULT_BUY_FEE_EUR = Decimal("1")
DEFAULT_SAVINGS_PLAN_FEE_EUR = Decimal("0")
_CENT = Decimal("0.01")
_ZERO = Decimal("0")
_TXN_ID_RE = re.compile(r"^T([0-9]+)$")
_SUPPORTED_KINDS = frozenset(
    {TransactionKind.BUY, TransactionKind.SAVINGS_PLAN, TransactionKind.SALE}
)
_KINDS_BY_NAME = {kind.value.casefold(): kind for kind in _SUPPORTED_KINDS}
SIDE_TAB_FIELDS = frozenset(
    {
        "txn_id",
        "datum",
        "isin",
        "name",
        "google_symbol",
        "art",
        "stueck",
        "kurs_eur",
        "gebuehr_eur",
        "steuern_eur",
        "betrag_eur",
        "broker_ref",
        "notiz",
        "fifo_cost_eur",
        "fifo_cost_source",
        "realized_before_tax_eur",
        "realized_after_tax_eur",
    }
)


class PlanIssueSeverity(StrEnum):
    """Severity of a validation finding on a planned booking."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class PlanIssue:
    """One German user-facing warning or error produced during planning."""

    severity: PlanIssueSeverity
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class BookingInput:
    """Caller-supplied trade details before Sheet mapping and validation."""

    isin: str
    day: date
    kind: str | TransactionKind
    units: Decimal
    price_eur: Decimal | None = None
    amount_eur: Decimal | None = None
    fee_eur: Decimal | None = None
    tax_eur: Decimal | None = None
    broker_ref: str | None = None
    note: str | None = None
    fifo_cost_eur: Decimal | None = None


@dataclass(frozen=True, slots=True)
class SideTabTarget:
    """Explicit target row and header mapping for ``Käufe`` or ``Verkäufe``.

    Live headers for those tabs are not stored in the repository, so callers
    must supply them explicitly instead of letting the planner guess.
    ``formulas`` maps further headers to formulas copied from the row above.
    """

    row: int
    columns: Mapping[str, str]
    mode: RowWriteMode = RowWriteMode.APPEND_EMPTY
    before: Mapping[str, JournalCellValue] = field(default_factory=dict)
    name: str | None = None
    google_symbol: str | None = None
    formulas: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SaleCostSummary:
    """FIFO cost and realised result details for a planned sale."""

    fifo_cost_eur: Decimal
    fifo_cost_source: Literal["beleg", "berechnet"]
    fifo_cost_is_calculated: bool
    realized_before_tax_eur: Decimal
    tax_eur: Decimal
    realized_after_tax_eur: Decimal


@dataclass(frozen=True, slots=True)
class BookingEffect:
    """Projected effect of the planned trade on quantity and ``Investiert``."""

    quantity_before: Decimal
    quantity_delta: Decimal
    quantity_after: Decimal
    invested_before_eur: Decimal | None
    invested_delta_eur: Decimal | None
    invested_after_eur: Decimal | None
    invested_reset: bool
    complete_sale: bool
    sale: SaleCostSummary | None = None


@dataclass(frozen=True, slots=True)
class BookingPlan:
    """Complete checked plan returned by :func:`plan_booking`."""

    txn_id: str
    row_changes: tuple[RowChange, ...]
    planned_cells: Mapping[str, JournalCellValue]
    effect: BookingEffect | None
    issues: tuple[PlanIssue, ...]
    validated_ledger: Ledger | None = None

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
        """Return True when the plan has no errors."""
        return not self.errors


def _error(code: str, message: str) -> PlanIssue:
    """Build an error-level ``PlanIssue``."""
    return PlanIssue(PlanIssueSeverity.ERROR, code, message)


def _warning(code: str, message: str) -> PlanIssue:
    """Build a warning-level ``PlanIssue``."""
    return PlanIssue(PlanIssueSeverity.WARNING, code, message)


def _round_eur(value: Decimal) -> Decimal:
    """Round an EUR amount to cents using half-up rounding."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _fmt_dec(value: Decimal) -> str:
    """Format a decimal using a German comma without stripping meaningful digits."""
    normalized = format(value, "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized.replace(".", ",")


def _fmt_eur(value: Decimal) -> str:
    """Format an EUR amount for German messages, keeping extra precision when present."""
    normalized = format(value, "f")
    if "." in normalized:
        integer, frac = normalized.split(".", 1)
        frac = frac.rstrip("0")
        if len(frac) < 2:
            frac = frac.ljust(2, "0")
        return f"{integer},{frac} €"
    return f"{normalized},00 €"


def _clean_optional_text(
    value: object,
    field_name: str,
    issues: list[PlanIssue],
) -> str | None:
    """Normalize an optional text field and enforce literal-cell constraints."""
    if value is None:
        return None
    if type(value) is not str:
        issues.append(_error("invalid_text", f"{field_name} muss ein Text sein."))
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > _MAX_TEXT_LEN:
        issues.append(
            _error("text_too_long", f"{field_name} darf höchstens {_MAX_TEXT_LEN} Zeichen haben.")
        )
        return None
    if _FORBIDDEN_CONTROL_RE.search(stripped):
        issues.append(
            _error("invalid_text", f"{field_name} enthält unzulässige Steuerzeichen.")
        )
        return None
    return stripped


def _is_finite_decimal(value: object) -> bool:
    """Return True strictly for finite ``Decimal`` instances."""
    return type(value) is Decimal and value.is_finite()


def _parse_kind(raw_kind: object) -> TransactionKind | None:
    """Resolve only supported trade kinds (Kauf, Sparplan, Verkauf)."""
    if isinstance(raw_kind, TransactionKind):
        return raw_kind if raw_kind in _SUPPORTED_KINDS else None
    if type(raw_kind) is str:
        return _KINDS_BY_NAME.get(raw_kind.strip().casefold())
    return None


def _next_txn_id(existing_ids: Collection[str]) -> str:
    """Allocate the next free sequential ``T00001``-style ID without reusing gaps."""
    taken = set(existing_ids)
    max_num = 0
    width = 5
    for txn_id in taken:
        match = _TXN_ID_RE.fullmatch(txn_id)
        if match:
            digits = match.group(1)
            max_num = max(max_num, int(digits))
            width = max(width, len(digits))
    candidate_num = max_num + 1
    while True:
        candidate = f"T{candidate_num:0{width}d}"
        if candidate not in taken:
            return candidate
        candidate_num += 1


def _to_number_cell(
    value: Decimal | None,
    field_name: str,
    issues: list[PlanIssue],
) -> JournalCellValue:
    """Convert an optional ``Decimal`` to a ``JournalCellValue`` or record an error."""
    if value is None:
        return JournalCellValue.empty()
    try:
        return JournalCellValue.from_number(value)
    except ValueError:
        issues.append(
            _error(
                "invalid_number_encoding",
                f"{field_name} ({_fmt_dec(value)}) kann nicht exakt als Sheet-Zahl gespeichert werden.",
            )
        )
        return JournalCellValue.empty()


def _to_text_cell(
    value: str | None,
    field_name: str,
    issues: list[PlanIssue],
) -> JournalCellValue:
    """Convert optional master data text to a ``JournalCellValue`` or record an error."""
    if not value:
        return JournalCellValue.empty()
    try:
        return JournalCellValue.from_text(value)
    except ValueError:
        issues.append(
            _error(
                "invalid_text",
                f"{field_name} in 'Instrumente' enthält Zeilenumbrüche oder Steuerzeichen "
                "oder ist zu lang; bitte dort korrigieren.",
            )
        )
        return JournalCellValue.empty()


def _serialize_day(day: date) -> int | str:
    """Encode a date as a Sheets serial day number, falling back to ISO text."""
    try:
        return date_to_serial(day)
    except ValueError:
        return day.isoformat()


def _transaction_to_raw_row(txn: Transaction) -> list[object]:
    """Encode an existing ``Transaction`` as a raw ``Transaktionen`` row."""
    return [
        txn.txn_id,
        _serialize_day(txn.day),
        txn.isin,
        txn.kind.value,
        txn.quantity,
        "" if txn.price_eur is None else txn.price_eur,
        "",
        "" if txn.tax_eur is None else txn.tax_eur,
        "" if txn.amount_eur is None else txn.amount_eur,
        "" if txn.reference is None else txn.reference,
        "" if txn.broker_ref is None else txn.broker_ref,
        "",
    ]


def _validate_with_parser_and_ledger(
    *,
    known_isins: Collection[str],
    existing_transactions: Sequence[Transaction],
    planned_cells: Mapping[str, JournalCellValue],
    target_row: int,
    isin: str,
) -> tuple[Ledger | None, list[PlanIssue]]:
    """Round-trip existing and planned rows through ``parse_tables`` and ``build_ledger``."""
    instrument_rows: list[list[object]] = [list(INSTRUMENT_COLUMNS)]
    for known in sorted(set(known_isins)):
        instrument_rows.append([known, "Instrument", "Aktie", "", "", "", "", "", "", "", "", ""])

    tx_rows: list[list[object]] = [list(TRANSACTION_COLUMNS)]
    for txn in existing_transactions:
        tx_rows.append(_transaction_to_raw_row(txn))
    planned_raw_row = [planned_cells[col].to_sheets_value() for col in TRANSACTION_COLUMNS]
    planned_parser_row = len(tx_rows) + 1
    tx_rows.append(planned_raw_row)

    tables = parse_tables(instrument_rows, tx_rows, [list(PRICE_COLUMNS)])
    issues: list[PlanIssue] = []
    for warn in tables.warnings:
        if warn.table == "transaktionen" and warn.source_row == planned_parser_row:
            issues.append(
                _error(
                    f"parser_{warn.code}",
                    f"Geplante Journalzeile ({target_row}) ist ungültig: {warn.message}",
                )
            )
    ledger = build_ledger(tables.transactions)
    return ledger, issues


def _build_side_tab_change(
    *,
    role: JournalTabRole,
    target: SideTabTarget,
    field_values: Mapping[str, JournalCellValue],
    issues: list[PlanIssue],
) -> RowChange | None:
    """Build a ``RowChange`` for ``Käufe`` or ``Verkäufe`` from an explicit header map."""
    if type(target.row) is not int or target.row < 2:
        issues.append(
            _error("invalid_side_tab_row", f"Zielzeile für {role.value} ist ungültig.")
        )
        return None
    if not target.columns:
        issues.append(
            _error("empty_side_tab_mapping", f"Spaltenzuordnung für {role.value} ist leer.")
        )
        return None
    after: dict[str, JournalCellValue] = {}
    for canonical_key, header in target.columns.items():
        if canonical_key not in SIDE_TAB_FIELDS:
            issues.append(
                _error(
                    "unknown_side_tab_field",
                    f"Unbekanntes Feld '{canonical_key}' in Zuordnung für {role.value}.",
                )
            )
            return None
        if type(header) is not str or not header.strip():
            issues.append(
                _error(
                    "invalid_side_tab_header",
                    f"Ungültige Zielüberschrift für '{canonical_key}' in {role.value}.",
                )
            )
            return None
        after[header] = field_values.get(canonical_key, JournalCellValue.empty())
    for header, formula in target.formulas.items():
        after[header] = JournalCellValue.from_formula(formula)
    return RowChange(
        tab=role,
        row=target.row,
        mode=target.mode,
        after=MappingProxyType(after),
        before=MappingProxyType(dict(target.before)),
    )


def _sale_from_ledger(
    pre_txns: Sequence[Transaction],
    planned_txn: Transaction,
    pre_ledger: Ledger,
) -> tuple[Ledger, Decimal | None]:
    """Derive the planned sale's exact FIFO cost via :func:`build_ledger`."""
    with_planned = build_ledger([*pre_txns, planned_txn])
    if planned_txn.isin in with_planned.invalid:
        return with_planned, None
    before_counts = Counter(
        (sale.day, sale.isin, sale.proceeds_eur, sale.cost_eur) for sale in pre_ledger.sales
    )
    after_counts = Counter(
        (sale.day, sale.isin, sale.proceeds_eur, sale.cost_eur) for sale in with_planned.sales
    )
    added = list((after_counts - before_counts).elements())
    if len(added) != 1:
        return with_planned, None
    return with_planned, added[0][3]


def _resolve_amount(
    *,
    kind: TransactionKind,
    units: Decimal,
    price_eur: Decimal | None,
    amount_eur: Decimal | None,
    fee_eur: Decimal | None,
    issues: list[PlanIssue],
) -> tuple[Decimal | None, Decimal | None]:
    """Validate and derive ``(resolved_amount, resolved_tx_fee)`` for the trade."""
    if kind in INFLOWS:
        resolved_fee = fee_eur
        if resolved_fee is None:
            resolved_fee = (
                DEFAULT_BUY_FEE_EUR
                if kind is TransactionKind.BUY
                else DEFAULT_SAVINGS_PLAN_FEE_EUR
            )
        if price_eur is not None and amount_eur is None:
            return _round_eur(units * price_eur + resolved_fee), resolved_fee
        if price_eur is not None and amount_eur is not None:
            expected = units * price_eur + resolved_fee
            diff = abs(amount_eur - expected)
            if diff > TOLERANCE_EUR:
                issues.append(
                    _error(
                        "amount_mismatch",
                        f"Betragsabweichung: {_fmt_dec(units)} × {_fmt_eur(price_eur)} "
                        f"+ {_fmt_eur(resolved_fee)} = {_fmt_eur(expected)}, "
                        f"angegeben sind {_fmt_eur(amount_eur)} "
                        f"(Differenz {_fmt_eur(diff)} > {_fmt_eur(TOLERANCE_EUR)}).",
                    )
                )
            return amount_eur, resolved_fee
        if amount_eur is not None:
            return amount_eur, resolved_fee
        issues.append(
            _error("missing_amount", "Entweder betrag_eur oder kurs_eur muss angegeben werden.")
        )
        return None, resolved_fee

    # Sale: fee stays empty in Transaktionen; optional fee_eur only checks net proceeds.
    check_fee = fee_eur if fee_eur is not None else _ZERO
    if price_eur is not None and amount_eur is None:
        derived = _round_eur(units * price_eur - check_fee)
        if derived < _ZERO:
            issues.append(
                _error(
                    "negative_proceeds",
                    f"Berechneter Verkaufserlös ist negativ: {_fmt_dec(units)} × "
                    f"{_fmt_eur(price_eur)} - {_fmt_eur(check_fee)} = {_fmt_eur(derived)}.",
                )
            )
            return None, None
        return derived, None
    if price_eur is not None and amount_eur is not None:
        expected = units * price_eur - check_fee
        diff = abs(amount_eur - expected)
        if diff > TOLERANCE_EUR:
            if fee_eur is not None:
                calc = (
                    f"{_fmt_dec(units)} × {_fmt_eur(price_eur)} "
                    f"- {_fmt_eur(check_fee)} = {_fmt_eur(expected)}"
                )
            else:
                calc = f"{_fmt_dec(units)} × {_fmt_eur(price_eur)} = {_fmt_eur(expected)}"
            issues.append(
                _error(
                    "amount_mismatch",
                    f"Betragsabweichung: {calc}, angegeben sind {_fmt_eur(amount_eur)} "
                    f"(Differenz {_fmt_eur(diff)} > {_fmt_eur(TOLERANCE_EUR)}).",
                )
            )
        return amount_eur, None
    if amount_eur is not None:
        return amount_eur, None
    issues.append(
        _error("missing_amount", "Entweder betrag_eur oder kurs_eur muss angegeben werden.")
    )
    return None, None


def _empty_plan(txn_id: str, issues: list[PlanIssue]) -> BookingPlan:
    """Return an error plan without planned Sheet changes."""
    return BookingPlan(
        txn_id=txn_id,
        row_changes=(),
        planned_cells=MappingProxyType({}),
        effect=None,
        issues=tuple(issues),
        validated_ledger=None,
    )


def plan_booking(
    trade: BookingInput,
    *,
    existing_transactions: Sequence[Transaction],
    known_isins: Collection[str],
    today: date,
    next_transaction_row: int | None = None,
    reserved_txn_ids: Collection[str] = (),
    depot_row: int | None = None,
    current_invested_eur: Decimal | None = None,
    depot_invested_column: str = "Investiert (EUR)",
    side_tab_target: SideTabTarget | None = None,
) -> BookingPlan:
    """Build a checked, pure plan of Sheet changes for one completed trade.

    :param trade: Trade details (purchase, savings plan or sale; knock-out as sale).
    :param existing_transactions: Current journal rows parsed from ``Transaktionen``.
    :param known_isins: Valid ISINs present in ``Instrumente``.
    :param today: Reference calendar date supplied by the caller (no system clock).
    :param next_transaction_row: Optional 1-based target row in ``Transaktionen``.
    :param reserved_txn_ids: Extra historical IDs that must never be reused.
    :param depot_row: Optional existing 1-based row in ``Depot`` for ``Investiert``. A trade
        dated before later bookings of the same ISIN then changes it by the cost effect
        on today's holding instead of the one at the booking date.
    :param current_invested_eur: Optional current ``Investiert`` value in ``Depot``.
    :param depot_invested_column: Allowed ``Depot`` column header for ``Investiert``.
    :param side_tab_target: Optional explicit header mapping for ``Käufe``/``Verkäufe``.
    :return: Immutable :class:`BookingPlan` containing cells, effect, issues and ledger.
    """
    issues: list[PlanIssue] = []
    all_known_ids = {txn.txn_id for txn in existing_transactions} | set(reserved_txn_ids)
    txn_id = _next_txn_id(all_known_ids)

    normalized_known_isins = {
        norm for raw in known_isins if (norm := _isin(raw)) is not None
    }
    isin = _isin(trade.isin)
    if isin is None:
        issues.append(_error("invalid_isin", "ISIN fehlt oder hat kein gültiges Format."))
    elif isin not in normalized_known_isins:
        issues.append(
            _error(
                "unknown_isin",
                f"Unbekannte ISIN '{isin}': Instrument ist in 'Instrumente' nicht vorhanden.",
            )
        )

    if type(today) is not date:
        issues.append(_error("invalid_today", "Referenzdatum 'today' muss ein Datum sein."))
    if type(trade.day) is not date:
        issues.append(_error("invalid_day", "Buchungsdatum muss ein gültiges Datum sein."))
    elif type(today) is date and trade.day > today:
        issues.append(
            _error(
                "future_day",
                f"Buchungsdatum {trade.day.isoformat()} liegt in der Zukunft "
                f"(heute: {today.isoformat()}).",
            )
        )
    else:
        try:
            date_to_serial(trade.day)
        except ValueError:
            issues.append(
                _error(
                    "invalid_day",
                    f"Buchungsdatum {trade.day.isoformat()} liegt außerhalb des "
                    "unterstützten Sheet-Datumsbereichs.",
                )
            )

    kind = _parse_kind(trade.kind)
    if kind is None:
        issues.append(
            _error(
                "unsupported_kind",
                "Nicht unterstützte Buchungsart; erlaubt sind nur Kauf, Sparplan und Verkauf.",
            )
        )

    if not _is_finite_decimal(trade.units) or trade.units <= _ZERO:
        issues.append(_error("invalid_units", "Stückzahl muss eine positive Zahl sein."))

    for field_name, value, allow_negative in (
        ("kurs_eur", trade.price_eur, False),
        ("betrag_eur", trade.amount_eur, False),
        ("gebuehr_eur", trade.fee_eur, False),
        ("steuern_eur", trade.tax_eur, True),
        ("FIFO-Einstand", trade.fifo_cost_eur, False),
        ("Investiert", current_invested_eur, False),
    ):
        if value is None:
            continue
        if not _is_finite_decimal(value):
            issues.append(
                _error(f"invalid_{field_name}", f"{field_name} muss eine gültige Zahl sein.")
            )
        elif not allow_negative and value < _ZERO:
            issues.append(
                _error(f"negative_{field_name}", f"{field_name} darf nicht negativ sein.")
            )

    if kind in INFLOWS and trade.tax_eur is not None and trade.tax_eur != _ZERO:
        issues.append(
            _error(
                "unexpected_tax",
                "Bei Kauf oder Sparplan muss steuern_eur leer bleiben.",
            )
        )
    if kind in INFLOWS and trade.fifo_cost_eur is not None:
        issues.append(
            _error(
                "unexpected_fifo_cost",
                "Ein FIFO-Einstand vom Beleg ist nur bei einem Verkauf zulässig.",
            )
        )

    target_row = (
        next_transaction_row
        if next_transaction_row is not None
        else max((txn.source_row for txn in existing_transactions), default=1) + 1
    )
    if type(target_row) is not int or target_row < 2:
        issues.append(
            _error("invalid_row", "Zielzeile für 'Transaktionen' muss mindestens 2 sein.")
        )
    if depot_row is not None and (type(depot_row) is not int or depot_row < 2):
        issues.append(
            _error("invalid_depot_row", "Zielzeile für 'Depot' muss mindestens 2 sein.")
        )
    if (
        depot_row is not None
        and _normal_header(depot_invested_column) not in DEPOT_ALLOWED_INVESTED_COLUMNS
    ):
        issues.append(
            _error(
                "forbidden_depot_column",
                "Im Depot-Blatt darf nur die Spalte 'Investiert' bzw. 'Investiert (EUR)' "
                "geplant werden.",
            )
        )

    broker_ref = _clean_optional_text(trade.broker_ref, "broker_ref", issues)
    note = _clean_optional_text(trade.note, "notiz", issues)

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return _empty_plan(txn_id, issues)

    assert isin is not None and kind is not None

    if broker_ref is not None:
        for existing in existing_transactions:
            if existing.broker_ref == broker_ref:
                issues.append(
                    _error(
                        "duplicate_broker_ref",
                        f"Doppelte broker_ref: bereits vergeben in Transaktion {existing.txn_id}.",
                    )
                )

    duplicate_ids = [
        existing.txn_id
        for existing in existing_transactions
        if (existing.day, existing.isin, existing.kind, existing.quantity)
        == (trade.day, isin, kind, trade.units)
    ]
    if duplicate_ids:
        id_list = ", ".join(duplicate_ids)
        issues.append(
            _warning(
                "possible_duplicate",
                f"Buchung ist möglicherweise doppelt: stimmt in Datum, ISIN, Art "
                f"und Stückzahl mit {id_list} überein.",
            )
        )

    resolved_amount, resolved_tx_fee = _resolve_amount(
        kind=kind,
        units=trade.units,
        price_eur=trade.price_eur,
        amount_eur=trade.amount_eur,
        fee_eur=trade.fee_eur,
        issues=issues,
    )
    resolved_tax = (
        None
        if kind in INFLOWS
        else (trade.tax_eur if trade.tax_eur is not None else _ZERO)
    )

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues) or resolved_amount is None:
        return _empty_plan(txn_id, issues)

    planned_txn = Transaction(
        txn_id=txn_id,
        day=trade.day,
        isin=isin,
        kind=kind,
        quantity=trade.units,
        source_row=target_row,
        amount_eur=resolved_amount,
        broker_ref=broker_ref,
        tax_eur=resolved_tax,
        price_eur=trade.price_eur,
    )

    pre_txns = [
        txn
        for txn in existing_transactions
        if (txn.day, txn.txn_id) < (planned_txn.day, planned_txn.txn_id)
    ]
    pre_ledger = build_ledger(pre_txns)
    if isin in pre_ledger.invalid:
        issues.append(
            _error(
                "existing_journal_invalid",
                f"Bestehendes Journal für ISIN '{isin}' ist fehlerhaft; "
                "Bestand und FIFO-Einstand können nicht geprüft werden.",
            )
        )
        return _empty_plan(txn_id, issues)

    pre_holding = pre_ledger.holdings.get(isin)
    qty_before = pre_holding.quantity if pre_holding is not None else _ZERO
    remaining_cost_before = (
        pre_holding.remaining_cost_eur if pre_holding is not None else _ZERO
    )

    sale_summary: SaleCostSummary | None = None
    if kind is TransactionKind.SALE:
        if trade.units > qty_before:
            issues.append(
                _error(
                    "insufficient_holding",
                    f"Verkauf übersteigt den Bestand am {trade.day.isoformat()}: "
                    f"verfügbar {_fmt_dec(qty_before)} Stück, "
                    f"Verkauf {_fmt_dec(trade.units)} Stück.",
                )
            )
            return _empty_plan(txn_id, issues)
        _, ledger_fifo_raw = _sale_from_ledger(pre_txns, planned_txn, pre_ledger)
        if ledger_fifo_raw is None:
            issues.append(
                _error(
                    "fifo_unavailable",
                    f"FIFO-Einstand für ISIN '{isin}' konnte nicht berechnet werden.",
                )
            )
            return _empty_plan(txn_id, issues)
        ledger_fifo = _round_eur(ledger_fifo_raw)
        if trade.fifo_cost_eur is not None:
            fifo_cost = _round_eur(trade.fifo_cost_eur)
            fifo_source: Literal["beleg", "berechnet"] = "beleg"
            fifo_is_calculated = False
            diff = abs(fifo_cost - ledger_fifo)
            if diff > TOLERANCE_EUR:
                issues.append(
                    _warning(
                        "fifo_cost_difference",
                        f"FIFO-Einstand laut Beleg ({_fmt_eur(fifo_cost)}) weicht vom "
                        f"berechneten Wert ({_fmt_eur(ledger_fifo)}) ab "
                        f"(Differenz {_fmt_eur(diff)}).",
                    )
                )
        else:
            fifo_cost = ledger_fifo
            fifo_source = "berechnet"
            fifo_is_calculated = True
        assert resolved_tax is not None
        realized_before_tax = _round_eur(resolved_amount - fifo_cost)
        realized_after_tax = _round_eur(realized_before_tax - resolved_tax)
        sale_summary = SaleCostSummary(
            fifo_cost_eur=fifo_cost,
            fifo_cost_source=fifo_source,
            fifo_cost_is_calculated=fifo_is_calculated,
            realized_before_tax_eur=realized_before_tax,
            tax_eur=resolved_tax,
            realized_after_tax_eur=realized_after_tax,
        )

    planned_cells: dict[str, JournalCellValue] = {
        "txn_id": JournalCellValue.from_text(txn_id),
        "datum": JournalCellValue.from_date(trade.day),
        "isin": JournalCellValue.from_text(isin),
        "art": JournalCellValue.from_text(kind.value),
        "stueck": _to_number_cell(trade.units, "stueck", issues),
        "kurs_eur": _to_number_cell(trade.price_eur, "kurs_eur", issues),
        "gebuehr_eur": _to_number_cell(resolved_tx_fee, "gebuehr_eur", issues),
        "steuern_eur": _to_number_cell(resolved_tax, "steuern_eur", issues),
        "betrag_eur": _to_number_cell(resolved_amount, "betrag_eur", issues),
        "bezug_txn_id": JournalCellValue.empty(),
        "broker_ref": (
            JournalCellValue.empty() if broker_ref is None else JournalCellValue.from_text(broker_ref)
        ),
        "notiz": JournalCellValue.empty() if note is None else JournalCellValue.from_text(note),
    }

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return _empty_plan(txn_id, issues)

    full_ledger, parser_issues = _validate_with_parser_and_ledger(
        known_isins=normalized_known_isins,
        existing_transactions=existing_transactions,
        planned_cells=planned_cells,
        target_row=target_row,
        isin=isin,
    )
    issues.extend(parser_issues)
    if full_ledger is not None and isin in full_ledger.invalid:
        existing_ledger = build_ledger(existing_transactions)
        if isin in existing_ledger.invalid:
            issues.append(
                _error(
                    "existing_journal_invalid",
                    f"Bestehendes Journal für ISIN '{isin}' ist fehlerhaft; "
                    "Buchung kann nicht geprüft werden.",
                )
            )
        elif kind is TransactionKind.SALE:
            issues.append(
                _error(
                    "later_oversell",
                    f"Verkauf am {trade.day.isoformat()} führt bei späteren Buchungen "
                    f"von ISIN '{isin}' zu einem negativen Bestand.",
                )
            )
        else:
            issues.append(
                _error(
                    "journal_validation_failed",
                    f"Das resultierende Journal für ISIN '{isin}' ist nicht konsistent.",
                )
            )

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return BookingPlan(
            txn_id=txn_id,
            row_changes=(),
            planned_cells=MappingProxyType(planned_cells),
            effect=None,
            issues=tuple(issues),
            validated_ledger=full_ledger,
        )

    # Projected effect on quantity and Investiert.
    invested_base = (
        current_invested_eur
        if current_invested_eur is not None
        else _round_eur(remaining_cost_before)
    )
    complete_sale = False
    invested_reset = False
    updates_invested = True
    if depot_row is not None and any(
        txn.isin == isin and (txn.day, txn.txn_id) > (planned_txn.day, planned_txn.txn_id)
        for txn in existing_transactions
    ):
        assert full_ledger is not None
        held_before = build_ledger(existing_transactions).holdings.get(isin)
        held_after = full_ledger.holdings.get(isin)
        qty_delta = trade.units if kind in INFLOWS else -trade.units
        qty_after = qty_before + qty_delta
        complete_sale = kind is TransactionKind.SALE and qty_after == _ZERO
        cost_before = _ZERO if held_before is None else held_before.remaining_cost_eur
        cost_after = _ZERO if held_after is None else held_after.remaining_cost_eur
        invested_before = (
            current_invested_eur if current_invested_eur is not None else _round_eur(cost_before)
        )
        updates_invested = held_after is not None and held_after.quantity > _ZERO
        if not updates_invested:
            invested_after = invested_before
        elif held_before is None or held_before.quantity == _ZERO:
            invested_reset = True
            invested_after = _round_eur(cost_after)
            issues.append(
                _warning(
                    "invested_reset",
                    f"Position war geschlossen: Investiert startet neu "
                    f"mit {_fmt_eur(invested_after)}.",
                )
            )
        else:
            invested_after = _round_eur(invested_before + cost_after - cost_before)
            if invested_after < _ZERO:
                issues.append(
                    _warning(
                        "negative_invested",
                        f"Investiert ({_fmt_eur(invested_before)}) würde negativ.",
                    )
                )
        invested_delta = _round_eur(invested_after - invested_before)
    elif kind in INFLOWS:
        qty_delta = trade.units
        qty_after = qty_before + trade.units
        if qty_before == _ZERO:
            invested_reset = pre_holding is not None or (
                current_invested_eur is not None and current_invested_eur > _ZERO
            )
            invested_after = _round_eur(resolved_amount)
            invested_before = current_invested_eur if invested_reset else invested_base
            if invested_reset:
                issues.append(
                    _warning(
                        "invested_reset",
                        f"Wiedereinstieg nach Komplettverkauf: Investiert startet neu "
                        f"mit {_fmt_eur(invested_after)}.",
                    )
                )
        else:
            invested_before = invested_base
            invested_after = _round_eur(invested_base + resolved_amount)
        invested_delta = (
            _round_eur(invested_after - invested_before)
            if invested_before is not None
            else _round_eur(resolved_amount)
        )
    else:
        assert sale_summary is not None
        qty_delta = -trade.units
        qty_after = qty_before - trade.units
        invested_before = invested_base
        if qty_after == _ZERO:
            complete_sale = True
            updates_invested = False
            invested_after = invested_base
            invested_delta = _ZERO.quantize(_CENT)
        else:
            invested_delta = _round_eur(-sale_summary.fifo_cost_eur)
            invested_after = _round_eur(invested_base - sale_summary.fifo_cost_eur)
            if invested_after < _ZERO:
                issues.append(
                    _warning(
                        "negative_invested",
                        f"Abzuziehender FIFO-Einstand übersteigt den aktuellen Wert "
                        f"in Investiert ({_fmt_eur(invested_base)}).",
                    )
                )

    effect = BookingEffect(
        quantity_before=qty_before,
        quantity_delta=qty_delta,
        quantity_after=qty_after,
        invested_before_eur=invested_before,
        invested_delta_eur=invested_delta,
        invested_after_eur=invested_after,
        invested_reset=invested_reset,
        complete_sale=complete_sale,
        sale=sale_summary,
    )

    row_changes: list[RowChange] = [
        RowChange(
            tab=JournalTabRole.TRANSACTIONS,
            row=target_row,
            mode=RowWriteMode.APPEND_EMPTY,
            after=MappingProxyType(dict(planned_cells)),
        )
    ]

    if side_tab_target is not None:
        side_role = (
            JournalTabRole.PURCHASES if kind in INFLOWS else JournalTabRole.SALES
        )
        side_fields: dict[str, JournalCellValue] = dict(planned_cells)
        for field_name, text in (
            ("name", side_tab_target.name),
            ("google_symbol", side_tab_target.google_symbol),
        ):
            if field_name in side_tab_target.columns:
                side_fields[field_name] = _to_text_cell(text, field_name, issues)
        if sale_summary is not None:
            side_fields["fifo_cost_eur"] = _to_number_cell(
                sale_summary.fifo_cost_eur, "FIFO-Einstand", issues
            )
            side_fields["fifo_cost_source"] = JournalCellValue.from_text(
                sale_summary.fifo_cost_source
            )
            side_fields["realized_before_tax_eur"] = _to_number_cell(
                sale_summary.realized_before_tax_eur, "Ergebnis vor Steuer", issues
            )
            side_fields["realized_after_tax_eur"] = _to_number_cell(
                sale_summary.realized_after_tax_eur, "Ergebnis nach Steuer", issues
            )
        side_change = _build_side_tab_change(
            role=side_role,
            target=side_tab_target,
            field_values=side_fields,
            issues=issues,
        )
        if side_change is not None:
            row_changes.append(side_change)

    if depot_row is not None and updates_invested:
        before_val = (
            JournalCellValue.empty()
            if current_invested_eur is None
            else _to_number_cell(current_invested_eur, "Investiert", issues)
        )
        after_val = _to_number_cell(invested_after, "Investiert", issues)
        if current_invested_eur is None or invested_after != current_invested_eur:
            row_changes.append(
                RowChange(
                    tab=JournalTabRole.DEPOT,
                    row=depot_row,
                    mode=RowWriteMode.UPDATE_EXISTING,
                    before=MappingProxyType({depot_invested_column: before_val}),
                    after=MappingProxyType({depot_invested_column: after_val}),
                )
            )

    if any(issue.severity is PlanIssueSeverity.ERROR for issue in issues):
        return _empty_plan(txn_id, issues)

    return BookingPlan(
        txn_id=txn_id,
        row_changes=tuple(row_changes),
        planned_cells=MappingProxyType(planned_cells),
        effect=effect,
        issues=tuple(issues),
        validated_ledger=full_ledger,
    )
