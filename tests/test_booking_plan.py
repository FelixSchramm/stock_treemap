"""Tests for pure booking plan generation and validation (#511)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from portfolio_dashboard.booking_plan import (
    BookingInput,
    PlanIssueSeverity,
    SideTabTarget,
    plan_booking,
)
from portfolio_dashboard.journal_writer import (
    CellKind,
    JournalTabRole,
    RowWriteMode,
)
from portfolio_dashboard.ledger import Transaction, TransactionKind

ISIN_A = "XX0000000001"
ISIN_B = "XX0000000002"
TODAY = date(2026, 6, 15)


def _txn(
    txn_id: str,
    day: date,
    kind: TransactionKind,
    qty: str,
    amount: str,
    *,
    isin: str = ISIN_A,
    row: int = 2,
    broker_ref: str | None = None,
    tax: str | None = None,
    price: str | None = None,
) -> Transaction:
    return Transaction(
        txn_id=txn_id,
        day=day,
        isin=isin,
        kind=kind,
        quantity=Decimal(qty),
        source_row=row,
        amount_eur=Decimal(amount),
        broker_ref=broker_ref,
        tax_eur=None if tax is None else Decimal(tax),
        price_eur=None if price is None else Decimal(price),
    )


def test_ac1_purchase_10_units_at_20_fee_1():
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("10"),
            price_eur=Decimal("20"),
            fee_eur=Decimal("1"),
            broker_ref="REF-001",
            note="Erstkauf",
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
        depot_row=2,
        current_invested_eur=Decimal("0"),
    )

    assert plan.ok
    assert not plan.warnings
    assert plan.txn_id == "T00001"
    assert plan.planned_cells["betrag_eur"].number == Decimal("201.00")
    assert plan.planned_cells["gebuehr_eur"].number == Decimal("1")
    assert plan.planned_cells["steuern_eur"].kind is CellKind.EMPTY
    assert plan.effect is not None
    assert plan.effect.quantity_delta == Decimal("10")
    assert plan.effect.quantity_after == Decimal("10")
    assert plan.effect.invested_delta_eur == Decimal("201.00")
    assert plan.effect.invested_after_eur == Decimal("201.00")
    assert len(plan.row_changes) == 2
    tx_change, depot_change = plan.row_changes
    assert tx_change.tab is JournalTabRole.TRANSACTIONS
    assert tx_change.row == 2
    assert tx_change.mode is RowWriteMode.APPEND_EMPTY
    assert depot_change.tab is JournalTabRole.DEPOT
    assert depot_change.row == 2
    assert depot_change.mode is RowWriteMode.UPDATE_EXISTING
    assert depot_change.before["Investiert (EUR)"].number == Decimal("0")
    assert depot_change.after["Investiert (EUR)"].number == Decimal("201.00")


def test_purchase_and_savings_plan_default_fees():
    buy_plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("5"),
            price_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert buy_plan.ok
    assert buy_plan.planned_cells["gebuehr_eur"].number == Decimal("1")
    assert buy_plan.planned_cells["betrag_eur"].number == Decimal("51.00")

    sp_plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Sparplan",
            units=Decimal("2.5"),
            price_eur=Decimal("40"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert sp_plan.ok
    assert sp_plan.planned_cells["gebuehr_eur"].number == Decimal("0")
    assert sp_plan.planned_cells["betrag_eur"].number == Decimal("100.00")
    assert sp_plan.planned_cells["steuern_eur"].kind is CellKind.EMPTY


def test_ac2_partial_sale_fifo_realized_and_invested():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "201", row=2),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            amount_eur=Decimal("119"),
            tax_eur=Decimal("5"),
            broker_ref="SALE-001",
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
        depot_row=2,
        current_invested_eur=Decimal("201"),
        side_tab_target=SideTabTarget(
            row=3,
            columns={
                "txn_id": "ID",
                "fifo_cost_eur": "Einstand",
                "fifo_cost_source": "Quelle",
                "realized_before_tax_eur": "Gewinn",
            },
        ),
    )

    assert plan.ok
    assert plan.txn_id == "T00002"
    assert plan.planned_cells["gebuehr_eur"].kind is CellKind.EMPTY
    assert plan.planned_cells["steuern_eur"].number == Decimal("5")
    assert plan.planned_cells["betrag_eur"].number == Decimal("119")
    assert plan.effect is not None
    assert plan.effect.quantity_delta == Decimal("-4")
    assert plan.effect.quantity_after == Decimal("6")
    assert plan.effect.invested_delta_eur == Decimal("-80.40")
    assert plan.effect.invested_after_eur == Decimal("120.60")
    assert not plan.effect.complete_sale
    assert plan.effect.sale is not None
    assert plan.effect.sale.fifo_cost_eur == Decimal("80.40")
    assert plan.effect.sale.fifo_cost_source == "berechnet"
    assert plan.effect.sale.fifo_cost_is_calculated is True
    assert plan.effect.sale.realized_before_tax_eur == Decimal("38.60")
    assert plan.effect.sale.realized_after_tax_eur == Decimal("33.60")

    tabs = [rc.tab for rc in plan.row_changes]
    assert tabs == [JournalTabRole.TRANSACTIONS, JournalTabRole.SALES, JournalTabRole.DEPOT]
    sales_change = plan.row_changes[1]
    assert sales_change.after["Einstand"].number == Decimal("80.40")
    assert sales_change.after["Quelle"].text == "berechnet"
    assert sales_change.after["Gewinn"].number == Decimal("38.60")
    depot_change = plan.row_changes[2]
    assert depot_change.after["Investiert (EUR)"].number == Decimal("120.60")


def test_sale_defaults_tax_to_zero_and_uses_receipt_fifo_cost():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "201", row=2),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            amount_eur=Decimal("119"),
            fifo_cost_eur=Decimal("80.41"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert plan.planned_cells["steuern_eur"].number == Decimal("0")
    assert plan.effect is not None and plan.effect.sale is not None
    assert plan.effect.sale.fifo_cost_eur == Decimal("80.41")
    assert plan.effect.sale.fifo_cost_source == "beleg"
    assert plan.effect.sale.fifo_cost_is_calculated is False
    assert not plan.warnings


def test_sale_warns_when_receipt_fifo_differs_from_ledger():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "201", row=2),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            amount_eur=Decimal("119"),
            fifo_cost_eur=Decimal("82.00"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert any(w.code == "fifo_cost_difference" for w in plan.warnings)


def test_complete_sale_keeps_invested_and_rebuy_starts_again():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "201", row=2),
    ]
    sell_all = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 5, 20),
            kind="Verkauf",
            units=Decimal("10"),
            amount_eur=Decimal("250"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
        depot_row=2,
        current_invested_eur=Decimal("201"),
    )
    assert sell_all.ok
    assert sell_all.effect is not None
    assert sell_all.effect.complete_sale is True
    assert sell_all.effect.invested_after_eur == Decimal("201")
    assert sell_all.effect.invested_delta_eur == Decimal("0.00")
    assert [rc.tab for rc in sell_all.row_changes] == [JournalTabRole.TRANSACTIONS]

    after_close = [
        *existing,
        _txn("T00002", date(2026, 5, 20), TransactionKind.SALE, "10", "250", row=3),
    ]
    rebuy = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 1),
            kind="Kauf",
            units=Decimal("5"),
            price_eur=Decimal("30"),
            fee_eur=Decimal("1"),
        ),
        existing_transactions=after_close,
        known_isins=(ISIN_A,),
        today=TODAY,
        depot_row=2,
        current_invested_eur=Decimal("201"),
    )
    assert rebuy.ok
    assert rebuy.effect is not None
    assert rebuy.effect.invested_reset is True
    assert rebuy.effect.invested_after_eur == Decimal("151.00")
    assert rebuy.effect.invested_delta_eur == Decimal("-50.00")
    assert any(w.code == "invested_reset" for w in rebuy.warnings)
    depot_change = rebuy.row_changes[1]
    assert depot_change.before["Investiert (EUR)"].number == Decimal("201")
    assert depot_change.after["Investiert (EUR)"].number == Decimal("151.00")


def test_knock_out_as_sale_with_zero_residual_value():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "100", "500", row=2),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 1),
            kind="Verkauf",
            units=Decimal("100"),
            amount_eur=Decimal("0"),
            note="Knock-out",
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert plan.effect is not None and plan.effect.sale is not None
    assert plan.effect.complete_sale is True
    assert plan.effect.sale.fifo_cost_eur == Decimal("500.00")
    assert plan.effect.sale.realized_before_tax_eur == Decimal("-500.00")
    assert plan.planned_cells["betrag_eur"].number == Decimal("0")


def test_ac3_overselling_on_day_rejected_even_if_later_buy_covers_it():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "5", "100", row=2),
        _txn("T00002", date(2026, 6, 10), TransactionKind.BUY, "10", "200", row=3),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 5, 15),
            kind="Verkauf",
            units=Decimal("8"),
            amount_eur=Decimal("160"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    assert not plan.row_changes
    assert any(err.code == "insufficient_holding" for err in plan.errors)
    assert "5" in plan.errors[0].message and "8" in plan.errors[0].message


def test_backdated_sale_causing_later_oversell_is_rejected():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "200", row=2),
        _txn("T00002", date(2026, 6, 10), TransactionKind.SALE, "8", "200", row=3),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 5, 15),
            kind="Verkauf",
            units=Decimal("5"),
            amount_eur=Decimal("120"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    assert any(err.code == "later_oversell" for err in plan.errors)


def test_ac4_possible_duplicate_warning_and_duplicate_broker_ref_error():
    existing = [
        _txn(
            "T00001",
            date(2026, 6, 10),
            TransactionKind.BUY,
            "10",
            "201",
            row=2,
            broker_ref="BR-42",
        ),
    ]
    dup_warn = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("10"),
            price_eur=Decimal("20"),
            fee_eur=Decimal("1"),
            broker_ref="BR-43",
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert dup_warn.ok
    assert any(
        "möglicherweise doppelt" in w.message and "T00001" in w.message
        for w in dup_warn.warnings
    )

    dup_ref = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 11),
            kind="Kauf",
            units=Decimal("1"),
            price_eur=Decimal("20"),
            fee_eur=Decimal("1"),
            broker_ref="BR-42",
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not dup_ref.ok
    assert any(
        err.code == "duplicate_broker_ref" and "T00001" in err.message
        for err in dup_ref.errors
    )


def test_ac5_amount_tolerance_and_calculation_error():
    within = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("10"),
            price_eur=Decimal("20"),
            fee_eur=Decimal("1"),
            amount_eur=Decimal("201.02"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert within.ok

    buy_mismatch = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("10"),
            price_eur=Decimal("20"),
            fee_eur=Decimal("1"),
            amount_eur=Decimal("201.03"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not buy_mismatch.ok
    (err,) = buy_mismatch.errors
    assert err.code == "amount_mismatch"
    assert "10 × 20,00 € + 1,00 € = 201,00 €" in err.message
    assert "201,03 €" in err.message

    existing = [_txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "200", row=2)]
    sale_mismatch = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            price_eur=Decimal("30"),
            fee_eur=Decimal("1"),
            amount_eur=Decimal("118.90"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not sale_mismatch.ok
    assert "4 × 30,00 € - 1,00 € = 119,00 €" in sale_mismatch.errors[0].message


def test_ac6_future_day_unknown_isin_and_unsupported_kind():
    future = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 16),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not future.ok
    assert any(err.code == "future_day" and "Zukunft" in err.message for err in future.errors)

    unknown = plan_booking(
        BookingInput(
            isin=ISIN_B,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not unknown.ok
    assert any(
        err.code == "unknown_isin" and "Unbekannte ISIN" in err.message
        for err in unknown.errors
    )

    for bad_kind in ("Einbuchung", "Ausbuchung", "Split", TransactionKind.TRANSFER_IN):
        unsupported = plan_booking(
            BookingInput(
                isin=ISIN_A,
                day=date(2026, 6, 10),
                kind=bad_kind,
                units=Decimal("1"),
                amount_eur=Decimal("10"),
            ),
            existing_transactions=(),
            known_isins=(ISIN_A,),
            today=TODAY,
        )
        assert not unsupported.ok
        assert all(i.severity is PlanIssueSeverity.ERROR for i in unsupported.errors)
        assert any(err.code == "unsupported_kind" for err in unsupported.errors)


def test_txn_id_never_reuses_gaps_or_reserved_ids():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "1", "10", row=2),
        _txn("T00004", date(2026, 5, 2), TransactionKind.BUY, "1", "10", row=3),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
        reserved_txn_ids=("T00009",),
    )
    assert plan.ok
    assert plan.txn_id == "T00010"


def test_invalid_inputs_and_tax_on_purchase_rejected():
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("0"),
            amount_eur=Decimal("10"),
            tax_eur=Decimal("1"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    codes = {err.code for err in plan.errors}
    assert {"invalid_units", "unexpected_tax"} <= codes


def test_negative_tax_refund_on_sale_is_allowed():
    existing = [_txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "200", row=2)]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("5"),
            amount_eur=Decimal("80"),
            tax_eur=Decimal("-5"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert plan.effect is not None and plan.effect.sale is not None
    assert plan.effect.sale.realized_before_tax_eur == Decimal("-20.00")
    assert plan.effect.sale.realized_after_tax_eur == Decimal("-15.00")


def test_negative_side_tab_mapping_errors_surface():
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
        side_tab_target=SideTabTarget(row=2, columns={"does_not_exist": "Col"}),
    )
    assert not plan.ok
    assert any(err.code == "unknown_side_tab_field" for err in plan.errors)


def test_depot_forbidden_column_rejected():
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
        depot_row=2,
        current_invested_eur=Decimal("0"),
        depot_invested_column="Anzahl",
    )
    assert not plan.ok
    assert any(err.code == "forbidden_depot_column" for err in plan.errors)


def test_sale_with_receipt_fee_empty_in_journal_and_no_fee_mismatch():
    existing = [_txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "200", row=2)]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            price_eur=Decimal("30"),
            fee_eur=Decimal("1"),
            amount_eur=Decimal("119"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert plan.planned_cells["gebuehr_eur"].kind is CellKind.EMPTY
    assert plan.planned_cells["betrag_eur"].number == Decimal("119")
    assert plan.planned_cells["steuern_eur"].number == Decimal("0")


def test_same_day_buy_and_sell_without_price():
    existing = [_txn("T00001", date(2026, 6, 10), TransactionKind.BUY, "5", "100", row=2)]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("5"),
            amount_eur=Decimal("120"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert plan.ok
    assert plan.txn_id == "T00002"
    assert plan.effect is not None and plan.effect.complete_sale is True
    assert plan.effect.sale is not None
    assert plan.effect.sale.fifo_cost_eur == Decimal("100.00")
    assert plan.effect.sale.realized_before_tax_eur == Decimal("20.00")


def test_sale_amount_mismatch_without_fee_shows_calculation():
    existing = [_txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "10", "200", row=2)]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("4"),
            price_eur=Decimal("30"),
            amount_eur=Decimal("119"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    assert "4 × 30,00 € = 120,00 €" in plan.errors[0].message


def test_existing_invalid_journal_for_isin_blocks_sale():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "1", "10", row=2),
        _txn("T00002", date(2026, 5, 2), TransactionKind.SALE, "5", "50", row=3),
    ]
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 6, 10),
            kind="Verkauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    assert any(err.code == "existing_journal_invalid" for err in plan.errors)


def test_day_outside_sheets_serial_range_returns_error():
    plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(1899, 12, 30),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=(),
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not plan.ok
    assert not plan.row_changes
    assert any(err.code == "invalid_day" for err in plan.errors)


def test_backdated_trade_on_later_invalid_journal_reports_existing_invalid():
    existing = [
        _txn("T00001", date(2026, 5, 1), TransactionKind.BUY, "2", "20", row=2),
        _txn("T00002", date(2026, 6, 1), TransactionKind.SALE, "5", "50", row=3),
    ]
    sale_plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 5, 15),
            kind="Verkauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not sale_plan.ok
    assert any(err.code == "existing_journal_invalid" for err in sale_plan.errors)
    assert not any(err.code == "later_oversell" for err in sale_plan.errors)

    buy_plan = plan_booking(
        BookingInput(
            isin=ISIN_A,
            day=date(2026, 5, 15),
            kind="Kauf",
            units=Decimal("1"),
            amount_eur=Decimal("10"),
        ),
        existing_transactions=existing,
        known_isins=(ISIN_A,),
        today=TODAY,
    )
    assert not buy_plan.ok
    assert any(err.code == "existing_journal_invalid" for err in buy_plan.errors)
