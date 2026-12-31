"""Synthetic ad-hoc analysis for the offline demo (#341): every number is invented.

``demo_analysis`` pairs the confirmed demo report set of ``fundamentals_demo`` with a
matching fact bundle and an invented model answer, then runs the real validator and
calculators on them. Nothing is fetched, stored or sent to a model.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import pandas as pd

from portfolio_dashboard.analysis_bundle import build_bundle
from portfolio_dashboard.analysis_scenarios import AnalysisScenarios, analysis_scenarios
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.fundamentals_demo import (
    DEMO_VALUED_ID,
    demo_fundamentals_loader,
    demo_registry,
    demo_scenario_document,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.models import (
    Provenance,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_comparison import ComparisonPolicy

_SYMBOL = "DEMOA.F"
_SHARES = 10_000_000
# Matches the demo report set: fiscal years end on 31 December, amounts in EUR.
_REVENUE = {2022: 850e6, 2023: 900e6, 2024: 950e6, 2025: 1000e6}


@dataclass(frozen=True, slots=True)
class DemoAnalysis:
    """The invented inputs and what the real calculation makes of them."""

    bundle: dict
    output: dict
    scenarios: AnalysisScenarios


def _statement(text: str, *fact_ids: str) -> dict[str, object]:
    """Statement of the output contract that cites only facts, no URLs."""
    return {"text": text, "fact_ids": list(fact_ids), "urls": []}


def _drivers(growth: float, margin: float, wacc: float, terminal: float, roic: float, text: str) -> dict:
    """Driver set with the same yearly growth and margin in all five forecast years."""
    return {
        # FY2025 is reported, year 1 is FY2027: the first value spans two years.
        "revenue_growth": [round((1 + growth) ** 2 - 1, 6), *[growth] * 4],
        "ebit_margin": [margin] * 5,
        "tax_rate": 0.2,
        "da_pct_revenue": 0.02,
        "capex_pct_revenue": 0.044,
        "nwc_pct_revenue_change": 0.1,
        "wacc": wacc,
        "terminal_growth": terminal,
        "sustainable_roic": roic,
        "investment_phase_reason": None,
        "rationale": _statement(text, "revenue.growth.FY2025"),
    }


def _output() -> dict:
    """Invented model answer that ``validate_output`` accepts for the demo bundle."""
    return {
        "schema_version": 2,
        "summary": [_statement("Erfundenes Beispiel: Der Umsatz ist zuletzt gewachsen.", "revenue.growth.FY2025")],
        "business_model": [_statement("Erfundenes Beispiel: ein Hersteller ohne Finanzgeschäft.", "identity.name")],
        "opportunities": [],
        "risks": [],
        "plausibility": [],
        "events": [],
        "scenario_drivers": {
            "cautious": _drivers(0.03, 0.14, 0.11, 0.015, 0.12, "Das Wachstum verlangsamt sich."),
            "base": _drivers(0.05, 0.15, 0.1, 0.02, 0.15, "Das Wachstum hält ungefähr an."),
            "optimistic": _drivers(0.07, 0.16, 0.09, 0.025, 0.18, "Das Wachstum nimmt zu."),
        },
    }


def demo_analysis() -> DemoAnalysis:
    """Build the demo anew; the result is the same on every call.

    :return: Fact bundle, model answer and the three calculated scenarios.
    """
    analysis = demo_bundle(Company(
        "Demo-Aktie A", _SYMBOL, "FRA", "EUR", ("ad hoc",), _SYMBOL, equity_form=EquityForm.SHARE,
    ))
    # The generic statements are far too large for the report set; keep only matching revenue.
    for key in ("cash", "balance", "valuation", "targets", "estimates", "revenue_estimates"):
        analysis.pop(key)
    analysis["income"] = pd.DataFrame(
        {pd.Timestamp(year, 12, 31): {"Total Revenue": value} for year, value in _REVENUE.items()}
    )
    close = analysis["prices"][_SYMBOL]["Close"]
    analysis["info"].update(
        longName="Demo-Aktie A", sharesOutstanding=_SHARES, marketCap=float(close.iloc[-1]) * _SHARES
    )
    as_of = datetime.fromisoformat(analysis["retrieved_at"])
    listing = next(
        item for item in demo_registry()
        if (item.instrument.instrument_id, item.instrument.trading_venue) == (DEMO_VALUED_ID, "FRA")
    )
    entry = demo_fundamentals_loader().load([listing.instrument]).entry(listing.instrument)
    report_set = demo_scenario_document(entry.report_set).effective_report_set()
    bundle = build_bundle(analysis, report_set, (), None, analysis.get("sec_events"), as_of=as_of)
    last_close = next(f for f in bundle["sections"]["price"] if f["id"] == "price.last_close")
    price = Valuation(
        Decimal(str(last_close["value"])),
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, as_of, provider="yfinance"),
        listing.instrument.quote_unit,
    )
    output = _output()
    scenarios = analysis_scenarios(
        output,
        bundle,
        report_set,
        price=price,
        policy=ComparisonPolicy(as_of, timedelta(days=1), timedelta(days=4)),
        confirmed_at=as_of,
        confirmation_reference="demo-confirmation",
    )
    return DemoAnalysis(bundle, output, scenarios)
