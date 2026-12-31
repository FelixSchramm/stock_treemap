"""Pure unit tests for booking correction, removal and FIFO impact planning (#515).

Synthetic fixtures only; offline and deterministic. Covers AC1, AC2, AC4,
out-of-scope manual-work reporting, formula preservation and edge cases.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from portfolio_dashboard.correction_plan import plan_correction
from portfolio_dashboard.journal_writer import (
    DEPOT_TAB_POLICY,
    TRANSACTIONS_TAB_POLICY,
    JournalTabRole,
    TabPolicy,
    date_to_serial,
)
from portfolio_dashboard.ledger import Sale, Transaction, TransactionKind, build_ledger
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_parser import SHEET_HEADERS
from portfolio_dashboard.sheet_tables import TRANSACTION_COLUMNS, InstrumentRecord
from portfolio_dashboard.watchlist_writer import (
    _parse_grid_cell,
    cell_formula,
    cell_value,
)

ISIN_A = "XX0000000001"
ISIN_B = "XX0000000002"
TODAY = date(2026, 6, 20)

PURCHASES_HEADERS = ("datum", "isin", "stueck", "betrag_eur", "notiz")
SALES_HEADERS = (
    "datum",
    "isin",
    "stueck",
    "betrag_eur",
    "fifo_cost_eur",
    "fifo_cost_source",
    "realized_before_tax_eur",
    "realized_after_tax_eur",
    "notiz",
)
PURCHASES_POLICY = TabPolicy(
    role=JournalTabRole.PURCHASES,
    expected_headers=PURCHASES_HEADERS,
    writable_columns=frozenset(PURCHASES_HEADERS),
    max_rows=200,
    column_count=len(PURCHASES_HEADERS),
    allow_row_append=True,
)
SALES_POLICY = TabPolicy(
    role=JournalTabRole.SALES,
    expected_headers=SALES_HEADERS,
    writable_columns=frozenset(SALES_HEADERS),
    max_rows=200,
    column_count=len(SALES_HEADERS),
    allow_row_append=True,
)
INSTRUMENTS = {
    ISIN_A: InstrumentRecord(
        isin=ISIN_A,
        name="Alpha AG",
        instrument_type=InstrumentType.STOCK,
        source_row=2,
        google_symbol="XETR:ALP",
    ),
    ISIN_B: InstrumentRecord(
        isin=ISIN_B,
        name="Beta AG",
        instrument_type=InstrumentType.STOCK,
        source_row=3,
        google_symbol="XETR:BET",
    ),
}


def _to_grid(rows: list[list[dict[str, object]]]):
    """Decode raw synthetic ``CellData`` rows into ``_GridCell`` matrices."""
    return [[_parse_grid_cell(cell) for cell in row] for row in rows]


def _tx_row(
    txn_id: str,
    day: date,
    isin: str,
    kind: str,
    units: int | Decimal,
    price: int | Decimal | None = None,
    fee: int | Decimal | None = None,
    tax: int | Decimal | None = None,
    amount: int | Decimal | None = None,
    ref: str | None = None,
    broker_ref: str | None = None,
    note: str | None = None,
) -> list[dict[str, object]]:
    """Build one synthetic ``Transaktionen`` row."""
    raw = [
        txn_id,
        date_to_serial(day),
        isin,
        kind,
        units,
        price,
        fee,
        tax,
        amount,
        ref,
        broker_ref,
        note,
    ]
    return [{} if item is None else cell_value(item) for item in raw]


def _depot_row(
    name: str,
    symbol: str,
    invested: int | Decimal | dict[str, object],
    qty_formula: str = "=SUMIF(Transaktionen!C:C,E10,Transaktionen!E:E)",
) -> list[dict[str, object]]:
    """Build one synthetic ``Depot`` A:M row matching ``SHEET_HEADERS``."""
    inv_cell = invested if isinstance(invested, dict) else cell_value(invested)
    return [
        cell_value(name),
        cell_value(symbol.rsplit(":", 1)[-1]),
        cell_value("Aktie"),
        cell_formula(qty_formula, 0),
        cell_value(symbol),
        cell_value("EUR"),
        cell_value(20),
        cell_value(1000),
        inv_cell,
        cell_value(0),
        cell_value(0),
        cell_value("Tech"),
        cell_value(100),
    ]


def _base_tx_grid() -> list[list[dict[str, object]]]:
    """Two buys (100 and 10) plus a later sale of 15 units."""
    return [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 100, 10, 1, None, 1001, None, "B-1", "First"),
        _tx_row("T00002", date(2026, 6, 5), ISIN_A, "Kauf", 10, 20, 1, None, 201, None, "B-2", "Second"),
        _tx_row("T00003", date(2026, 6, 10), ISIN_A, "Verkauf", 15, 30, None, 10, 450, None, "S-1", "Sale"),
    ]


def test_ac1_units_100_to_10_recalculates_later_sales_and_side_tabs() -> None:
    """AC1: Correcting 100 -> 10 reports both rows, units, cost and later sale FIFO shift."""
    tx_grid = _base_tx_grid()
    purchases_grid = [
        [cell_value(col) for col in PURCHASES_HEADERS],
        [cell_value(date_to_serial(date(2026, 6, 1))), cell_value(ISIN_A), cell_value(100), cell_value(1001), cell_value("First")],
        [cell_value(date_to_serial(date(2026, 6, 5))), cell_value(ISIN_A), cell_value(10), cell_value(201), cell_value("Second")],
    ]
    sales_grid = [
        [cell_value(col) for col in SALES_HEADERS],
        [
            cell_value(date_to_serial(date(2026, 6, 10))),
            cell_value(ISIN_A),
            cell_value(15),
            cell_value(450),
            cell_value(Decimal("150.15")),
            cell_value("beleg"),
            cell_value(Decimal("299.85")),
            cell_value(Decimal("289.85")),
            cell_value("Sale"),
        ],
    ]
    # Remaining cost before: 85 * 10.01 + 201 = 1051.85; after: 5 * 20.10 = 100.50.
    depot_grid = [
        [cell_value(col) for col in SHEET_HEADERS],
        _depot_row("Alpha AG", "XETR:ALP", Decimal("1051.85")),
    ]
    policies = {
        JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
        JournalTabRole.PURCHASES: PURCHASES_POLICY,
        JournalTabRole.SALES: SALES_POLICY,
        JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
    }
    plan = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("10")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.PURCHASES: _to_grid(purchases_grid),
            JournalTabRole.SALES: _to_grid(sales_grid),
            JournalTabRole.DEPOT: _to_grid(depot_grid),
        },
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan.ok, plan.errors
    assert plan.before_row["txn_id"].text == "T00001"
    assert plan.after_row["txn_id"].text == "T00001"
    assert plan.before_row["stueck"].number == Decimal("100")
    assert plan.after_row["stueck"].number == Decimal("10")
    assert plan.before_row["betrag_eur"].number == Decimal("1001")
    assert plan.after_row["betrag_eur"].number == Decimal("101")
    assert (plan.tx_units_before, plan.tx_units_after) == (Decimal("100"), Decimal("10"))
    assert (plan.units_before, plan.units_after) == (Decimal("95"), Decimal("5"))
    assert (plan.cost_before_eur, plan.cost_after_eur) == (Decimal("1051.85"), Decimal("100.50"))
    assert (plan.tx_amount_before_eur, plan.tx_amount_after_eur) == (
        Decimal("1001.00"),
        Decimal("101.00"),
    )

    assert len(plan.affected_sales) == 1
    sale = plan.affected_sales[0]
    assert sale.txn_id == "T00003"
    assert sale.source_row == 4
    assert sale.fifo_cost_before_eur == Decimal("150.15")
    assert sale.fifo_cost_after_eur == Decimal("201.50")
    assert sale.realized_before_tax_before_eur == Decimal("299.85")
    assert sale.realized_before_tax_after_eur == Decimal("248.50")
    assert sale.realized_after_tax_before_eur == Decimal("289.85")
    assert sale.realized_after_tax_after_eur == Decimal("238.50")

    by_tab = {change.tab: change for change in plan.row_changes}
    assert set(by_tab) == {
        JournalTabRole.TRANSACTIONS,
        JournalTabRole.PURCHASES,
        JournalTabRole.SALES,
        JournalTabRole.DEPOT,
    }
    assert by_tab[JournalTabRole.PURCHASES].after["stueck"].number == Decimal("10")
    assert by_tab[JournalTabRole.PURCHASES].after["betrag_eur"].number == Decimal("101")
    assert by_tab[JournalTabRole.SALES].after["fifo_cost_eur"].number == Decimal("201.50")
    assert by_tab[JournalTabRole.SALES].after["fifo_cost_source"].text == "berechnet"
    assert by_tab[JournalTabRole.SALES].after["realized_after_tax_eur"].number == Decimal("238.50")
    assert by_tab[JournalTabRole.DEPOT].after["Investiert (EUR)"].number == Decimal("100.50")


def test_ac2_oversell_from_correction_removal_or_date_shift_names_sale() -> None:
    """AC2: Making a later sale exceed holdings is refused and names that sale."""
    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 100, 10, 1, None, 1001),
        _tx_row("T00002", date(2026, 6, 10), ISIN_A, "Verkauf", 50, 15, None, 0, 750),
    ]
    policies = {JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY}

    for label, changes, remove in (
        ("shrink", {"units": Decimal("10")}, False),
        ("remove", None, True),
        ("date_after_sale", {"date": date(2026, 6, 12)}, False),
    ):
        plan = plan_correction(
            txn_id="T00001",
            changes=changes,
            remove=remove,
            grids={JournalTabRole.TRANSACTIONS: _to_grid(tx_grid)},
            tab_policies=policies,
            instruments_by_isin=INSTRUMENTS,
            known_isins=frozenset(INSTRUMENTS),
            today=TODAY,
        )
        assert not plan.ok, label
        assert any(err.code == "later_oversell" and "T00002" in err.message for err in plan.errors), label
        assert any("Zeile 3" in err.message and "2026-06-10" in err.message for err in plan.errors), label


def test_ac4_ambiguous_side_tab_rows_refuse_and_name_rows() -> None:
    """AC4: Multiple matching rows in Käufe or Depot refuse without guessing and name them."""
    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 100, 10, 1, None, 1001),
    ]
    dup_purchases = [
        [cell_value(col) for col in PURCHASES_HEADERS],
        [cell_value(date_to_serial(date(2026, 6, 1))), cell_value(ISIN_A), cell_value(100), cell_value(1001), cell_value("A")],
        [cell_value(date_to_serial(date(2026, 6, 1))), cell_value(ISIN_A), cell_value(100), cell_value(1005), cell_value("B")],
    ]
    dup_depot = [
        [cell_value(col) for col in SHEET_HEADERS],
        _depot_row("Alpha AG", "XETR:ALP", Decimal("1001")),
        _depot_row("Alpha AG", "XETR:ALP", Decimal("1001")),
    ]
    plan = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("10")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.PURCHASES: _to_grid(dup_purchases),
            JournalTabRole.DEPOT: _to_grid(dup_depot),
        },
        tab_policies={
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.PURCHASES: PURCHASES_POLICY,
            JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
        },
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert not plan.ok
    ambiguous = [err for err in plan.errors if err.code == "ambiguous_side_tab_row"]
    assert len(ambiguous) == 2
    assert any("Käufe" in err.message and "2, 3" in err.message for err in ambiguous)
    assert any("Depot" in err.message and "2, 3" in err.message for err in ambiguous)


def test_linked_transfers_and_missing_side_tab_rows_reported_for_manual_work() -> None:
    """Out-of-scope linked transfers and missing side-tab rows are refused cleanly."""
    linked_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 10, 10, 0, None, 100),
        _tx_row("T00002", date(2026, 6, 2), ISIN_A, "Ausbuchung", 10),
        _tx_row("T00003", date(2026, 6, 3), ISIN_A, "Einbuchung", 10, ref="T00002"),
    ]
    for tid in ("T00002", "T00003"):
        plan = plan_correction(
            txn_id=tid,
            changes=None,
            remove=True,
            grids={JournalTabRole.TRANSACTIONS: _to_grid(linked_grid)},
            tab_policies={JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY},
            instruments_by_isin=INSTRUMENTS,
            known_isins=frozenset(INSTRUMENTS),
            today=TODAY,
        )
        assert not plan.ok
        assert any(err.code == "linked_transfer_manual" for err in plan.errors)

    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 10, 10, 0, None, 100),
    ]
    empty_purchases = [[cell_value(col) for col in PURCHASES_HEADERS]]
    missing_plan = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("5")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.PURCHASES: _to_grid(empty_purchases),
        },
        tab_policies={
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.PURCHASES: PURCHASES_POLICY,
        },
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert not missing_plan.ok
    assert any(err.code == "missing_side_tab_row" and "Käufe" in err.message for err in missing_plan.errors)


def test_formula_handling_and_complete_sale_depot_rule() -> None:
    """Formulas in Transaktionen/Käufe refuse; formulas in Depot/Verkäufe stay untouched."""
    formula_tx = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        [
            cell_value("T00001"),
            cell_value(date_to_serial(date(2026, 6, 1))),
            cell_value(ISIN_A),
            cell_value("Kauf"),
            cell_formula("=5*2", 10),
            cell_value(10),
            cell_value(0),
            {},
            cell_value(100),
            {},
            {},
            {},
        ],
    ]
    refused = plan_correction(
        txn_id="T00001",
        changes={"note": "Check"},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(formula_tx)},
        tab_policies={JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY},
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert not refused.ok
    assert any(err.code == "formula_in_target" for err in refused.errors)

    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 10, 10, 0, None, 100),
        _tx_row("T00002", date(2026, 6, 5), ISIN_A, "Verkauf", 5, 20, None, 0, 100),
    ]
    depot_formula = [
        [cell_value(col) for col in SHEET_HEADERS],
        _depot_row("Alpha AG", "XETR:ALP", cell_formula("=SUMIF(A:A,A2,I:I)", 50)),
    ]
    preserved = plan_correction(
        txn_id="T00002",
        changes={"units": Decimal("10")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.DEPOT: _to_grid(depot_formula),
        },
        tab_policies={
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
        },
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert preserved.ok, preserved.errors
    assert all(change.tab is not JournalTabRole.DEPOT for change in preserved.row_changes)
    assert any(note.tab == "Depot" and note.status == "formula_preserved" for note in preserved.side_tab_notes)

    # Turning a partial sale into a complete sale leaves literal Depot Investiert unchanged.
    depot_literal = [
        [cell_value(col) for col in SHEET_HEADERS],
        _depot_row("Alpha AG", "XETR:ALP", Decimal("50")),
    ]
    complete = plan_correction(
        txn_id="T00002",
        changes={"units": Decimal("10")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.DEPOT: _to_grid(depot_literal),
        },
        tab_policies={
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.DEPOT: DEPOT_TAB_POLICY,
        },
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert complete.ok
    assert all(change.tab is not JournalTabRole.DEPOT for change in complete.row_changes)


def test_validation_edges_and_sale_note_edit() -> None:
    """Covers immutable txn_id, bezug_txn_id, note-only sale edit, amount_kept and ledger equality."""
    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 10, None, None, None, 100),
        _tx_row("T00002", date(2026, 6, 5), ISIN_A, "Verkauf", 5, 20, None, 0, 99),
    ]
    policies = {JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY}

    # Note-only edit on sale with implicit 1 EUR broker fee must succeed without amount_mismatch.
    note_edit = plan_correction(
        txn_id="T00002",
        changes={"note": "Updated note"},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(tx_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert note_edit.ok, note_edit.errors
    assert list(note_edit.row_changes[0].after) == ["notiz"]

    # Units change without kurs_eur keeps betrag_eur and raises amount_kept warning.
    kept = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("8")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(tx_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert kept.ok
    assert any(warn.code == "amount_kept" for warn in kept.warnings)

    for bad_changes, expected_code in (
        ({"txn_id": "T99999"}, "immutable_txn_id"),
        ({"bezug_txn_id": "T00001"}, "linked_transfer_manual"),
        ({"bogus": "x"}, "unknown_fields"),
        ({}, "missing_changes"),
        ({"note": None}, "no_change"),
        ({"date": date(2026, 7, 1)}, "future_day"),
        ({"isin": "ZZ0000000099"}, "unknown_isin"),
    ):
        plan = plan_correction(
            txn_id="T00001",
            changes=bad_changes,
            remove=False,
            grids={JournalTabRole.TRANSACTIONS: _to_grid(tx_grid)},
            tab_policies=policies,
            instruments_by_isin=INSTRUMENTS,
            known_isins=frozenset(INSTRUMENTS),
            today=TODAY,
        )
        assert not plan.ok
        assert any(err.code == expected_code for err in plan.errors), (bad_changes, plan.errors)

    # Ledger Sale keeps txn_id without breaking equality with Sale without txn_id.
    ledger = build_ledger([
        Transaction("T1", date(2026, 6, 1), ISIN_A, TransactionKind.BUY, Decimal(10), 2, amount_eur=Decimal(100)),
        Transaction("T2", date(2026, 6, 2), ISIN_A, TransactionKind.SALE, Decimal(5), 3, amount_eur=Decimal(80)),
    ])
    assert ledger.sales[0].txn_id == "T2"
    assert ledger.sales == (Sale(date(2026, 6, 2), ISIN_A, Decimal(80), Decimal(50), Decimal(30)),)


def test_blank_fee_buy_preserves_implicit_fee_and_consistency() -> None:
    """Editing a buy with blank gebuehr_eur must not invent a phantom 1 EUR fee."""
    zero_fee_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 100, 10, None, None, 1000),
        _tx_row("T00002", date(2026, 6, 2), ISIN_A, "Kauf", 10, None, None, None, 100),
        _tx_row("T00003", date(2026, 6, 3), ISIN_A, "Kauf", 100, 10, None, None, 1001),
    ]
    policies = {JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY}

    # Zero implicit fee stays 0 EUR (no phantom 1 EUR fee) and gebuehr_eur stays blank.
    plan_zero = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("10")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(zero_fee_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan_zero.ok, plan_zero.errors
    assert plan_zero.after_row["betrag_eur"].number == Decimal("100")
    assert plan_zero.after_row["gebuehr_eur"].kind.value == "empty"

    # Explicit matching zero-fee amount is also accepted without amount_mismatch.
    plan_zero_explicit = plan_correction(
        txn_id="T00001",
        changes={"units": Decimal("10"), "amount_eur": Decimal("100")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(zero_fee_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan_zero_explicit.ok, plan_zero_explicit.errors
    assert plan_zero_explicit.after_row["betrag_eur"].number == Decimal("100")

    # Implicit 1 EUR fee is preserved and gebuehr_eur stays blank.
    plan_one = plan_correction(
        txn_id="T00003",
        changes={"units": Decimal("10")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(zero_fee_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan_one.ok, plan_one.errors
    assert plan_one.after_row["betrag_eur"].number == Decimal("101")
    assert plan_one.after_row["gebuehr_eur"].kind.value == "empty"

    # When price_eur was absent and is added without fee_eur, default fee is recorded consistently.
    plan_default_fee = plan_correction(
        txn_id="T00002",
        changes={"price_eur": Decimal("10")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(zero_fee_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan_default_fee.ok, plan_default_fee.errors
    assert plan_default_fee.after_row["betrag_eur"].number == Decimal("101")
    assert plan_default_fee.after_row["gebuehr_eur"].number == Decimal("1")

    # Changing units without price_eur keeps gebuehr_eur blank and warns amount_kept.
    plan_kept = plan_correction(
        txn_id="T00002",
        changes={"units": Decimal("8")},
        remove=False,
        grids={JournalTabRole.TRANSACTIONS: _to_grid(zero_fee_grid)},
        tab_policies=policies,
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan_kept.ok, plan_kept.errors
    assert plan_kept.after_row["gebuehr_eur"].kind.value == "empty"
    assert any(w.code == "amount_kept" for w in plan_kept.warnings)


def test_unlinked_transfer_out_skipped_in_sales_side_tab() -> None:
    """An unlinked Ausbuchung still appears in affected_sales without failing Verkäufe lookup."""
    tx_grid = [
        [cell_value(col) for col in TRANSACTION_COLUMNS],
        _tx_row("T00001", date(2026, 6, 1), ISIN_A, "Kauf", 10, 10, 0, None, 100),
        _tx_row("T00002", date(2026, 6, 5), ISIN_A, "Ausbuchung", 10),
    ]
    sales_grid = [[cell_value(col) for col in SALES_HEADERS]]
    plan = plan_correction(
        txn_id="T00001",
        changes={"price_eur": Decimal("12")},
        remove=False,
        grids={
            JournalTabRole.TRANSACTIONS: _to_grid(tx_grid),
            JournalTabRole.SALES: _to_grid(sales_grid),
        },
        tab_policies={
            JournalTabRole.TRANSACTIONS: TRANSACTIONS_TAB_POLICY,
            JournalTabRole.SALES: SALES_POLICY,
        },
        instruments_by_isin=INSTRUMENTS,
        known_isins=frozenset(INSTRUMENTS),
        today=TODAY,
    )
    assert plan.ok, plan.errors
    assert [s.txn_id for s in plan.affected_sales] == ["T00002"]
    assert plan.affected_sales[0].fifo_cost_before_eur == Decimal("100.00")
    assert plan.affected_sales[0].fifo_cost_after_eur == Decimal("120.00")
    assert any(
        note.tab == "Verkäufe" and note.status == "skipped_non_sale"
        for note in plan.side_tab_notes
    )
