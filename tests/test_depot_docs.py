"""The worked examples and the checklist of ``docs/DEPOT_PERFORMANCE.md`` (#367).

The examples are calculated by the core and formatted by the page views, so the documented
numbers are the ones the web app would show.
"""

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from portfolio_dashboard.ledger import Lot, Transaction, TransactionKind
from portfolio_dashboard.performance import DepotPerformance, build_performance
from portfolio_dashboard.portfolio_risk import (
    DepotRisk,
    Leverage,
    ReportDate,
    RiskPosition,
    build_risk,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import create_app
from portfolio_dashboard.web.views.depot_performance import performance_view
from portfolio_dashboard.web.views.depot_risk import risk_view

DOC = (Path(__file__).parents[1] / "docs" / "DEPOT_PERFORMANCE.md").read_text(encoding="utf-8")
AKTIE, MUSTER, WELT, HEBEL = "XXBEISPIEL01", "XXBEISPIEL02", "XXBEISPIEL03", "XXBEISPIEL04"


def _rendite_example():
    """Buy 10 units for 1.000 EUR, sell 5 for 700 EUR; prices of the stock and the MSCI World."""
    start, dividend, sale, today = (
        date(2024, 1, 2), date(2024, 7, 1), date(2025, 1, 2), date(2026, 1, 2))
    transactions = (
        Transaction("T1", start, AKTIE, TransactionKind.BUY, Decimal(10), 1, amount_eur=Decimal(1000)),
        Transaction("T2", sale, AKTIE, TransactionKind.SALE, Decimal(5), 2,
                    amount_eur=Decimal(700), tax_eur=Decimal(50)),
    )
    days = (start, dividend, sale, today)
    performance = build_performance(
        transactions, as_of=today, values={AKTIE: Decimal(650)},
        closes={AKTIE: dict(zip(days, map(Decimal, (100, 100, 140, 130))))},
        dividends={AKTIE: {dividend: Decimal(2)}},
        etf_closes={"EUNL.DE": dict(zip(days, map(Decimal, (100, 100, 140, 120))))},
    )
    return performance_view(
        DepotPerformance(performance, {AKTIE: "Beispiel AG"}, (), Decimal(0), {}))


def _risk_example():
    """Two shares, a fund and a leverage product on the first share; alternating weekly returns."""
    as_of = date(2026, 1, 2)
    weeks = [date(2025, 12, 27) - timedelta(weeks=n) for n in range(52)]

    def alternating(percent):
        return {week: Decimal(percent if n % 2 else -percent) / 100 for n, week in enumerate(weeks)}

    positions = (
        RiskPosition(AKTIE, Decimal(10), Decimal(1000), "Technik"),
        RiskPosition(MUSTER, Decimal(5), Decimal(600), "Industrie"),
        RiskPosition(WELT, Decimal(2), Decimal(200), "Welt"),
        RiskPosition(HEBEL, Decimal(50), Decimal(200), "Technik", True, AKTIE),
    )
    lots = (
        Lot(date(2023, 1, 10), AKTIE, Decimal(10), Decimal(800)),
        Lot(date(2025, 3, 3), MUSTER, Decimal(5), Decimal(500)),
        Lot(date(2025, 6, 2), WELT, Decimal(2), Decimal(180)),
        Lot(date(2025, 10, 1), HEBEL, Decimal(50), Decimal(150)),
    )
    risk = build_risk(
        positions, as_of=as_of, lots=lots,
        leverage={HEBEL: Leverage(False, Decimal(4), Decimal(3), Decimal(100), Decimal(110))},
        returns={AKTIE: alternating(2), MUSTER: alternating(1), WELT: alternating(1)},
        benchmark=alternating(1),
    )
    names = {AKTIE: "Beispiel AG", MUSTER: "Muster SE", WELT: "Welt-ETF", HEBEL: "Hebelprodukt H"}
    return risk_view(DepotRisk(risk, names, (ReportDate(AKTIE, date(2026, 2, 12)),), ()))


def _row(*cells):
    """One Markdown table row, as the documentation writes it."""
    return "| " + " | ".join(cells) + " |"


def _kpi_rows(body):
    return [_row(kpi["label"], kpi["display"]) for kpi in body["kpis"]]


def _documented(rows):
    """Rows the documentation does not hold."""
    return [row for row in rows if row not in DOC.splitlines()]


def test_the_rendite_example_of_the_documentation_matches_the_core():
    """AC2: key figures, the ETF comparison and the variants of the Rendite example."""
    body = _rendite_example()
    msci = body["comparison"]["rows"][1]
    variants = body["variants"]["table"]["rows"]
    assert _documented([
        *_kpi_rows(body),
        _row(*(cell["display"] for cell in msci)),
        *(_row(*(cell["display"] for cell in row)) for row in variants),
        *(_row(kpi["label"], kpi["display"]) for kpi in body["variants"]["kpis"]),
    ]) == []


def test_the_risiko_example_of_the_documentation_matches_the_core():
    """AC2: key figures, concentration, leverage, stress cases, contributions and holdings."""
    body = _risk_example()
    rows = [*_kpi_rows(body)]
    for bar_list in (*body["concentration"], body["contributions"]):
        rows += [_row(row["name"], *(cell["display"] for cell in row["cells"])) for row in bar_list["rows"]]
    rows += [
        _row(*(cell["display"] for cell in row)) for row in body["leverage"]["table"]["rows"]]
    rows += [
        _row(case["label"], *(figure["display"] for figure in case["figures"]))
        for case in body["stress"]]
    rows += [
        _row(row["name"], row["cells"][0]["display"], row["mark"] or "–")
        for row in body["holdings"]["rows"]]
    assert _documented(rows) == []


def _checklist():
    """The section of the owner's check."""
    return DOC.split("## Checkliste", 1)[1]


@pytest.mark.parametrize("path", ["/api/depot/performance", "/api/depot/risk"])
def test_the_checklist_names_every_key_figure_of_the_page(path):
    """AC4: no key figure of the demo answer is missing in the checklist."""
    body = TestClient(create_app(SnapshotSource.from_demo())).get(path).json()
    labels = [kpi["label"] for kpi in body["kpis"]]
    labels += [kpi["label"] for kpi in body.get("variants", {}).get("kpis", [])]
    assert [label for label in labels if f"„{label}“" not in _checklist()] == []


@pytest.mark.parametrize("reason", [
    "Schlusskurs", "Stichtag", "geschätzte Kursreihe", "wenig Kapital", "ohne echte Daten",
])
def test_the_checklist_names_the_expected_differences_and_how_to_report(reason):
    """AC4: the expected reasons for differences and the way to report without real data."""
    assert reason.lower() in _checklist().lower()
