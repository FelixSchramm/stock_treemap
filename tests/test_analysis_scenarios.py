"""Scenario conversion of model drivers (#341); every input is synthetic and offline."""

import copy
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from portfolio_dashboard import analysis_scenarios as subject
from portfolio_dashboard.analysis_demo import demo_analysis
from portfolio_dashboard.analysis_output import validate_output
from portfolio_dashboard.dcf import LIMIT_INVESTMENT_PHASE, calculate_scenario
from portfolio_dashboard.fundamentals import FundamentalField
from portfolio_dashboard.fundamentals_demo import (
    DEMO_VALUED_ID,
    demo_fundamentals_loader,
    demo_registry,
    demo_scenario_document,
)
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.price_comparison import ComparisonPolicy, ComparisonReason

D = Decimal


@pytest.fixture(scope="module")
def demo():
    return demo_analysis()


@pytest.fixture(scope="module")
def report_set():
    listing = next(
        item for item in demo_registry()
        if (item.instrument.instrument_id, item.instrument.trading_venue) == (DEMO_VALUED_ID, "FRA")
    )
    entry = demo_fundamentals_loader().load([listing.instrument]).entry(listing.instrument)
    return demo_scenario_document(entry.report_set).effective_report_set()


def analyze(demo, report_set, *, output=None, bundle=None, confirmed=True, price=...):
    """Run the conversion with the demo's price and times."""
    comparison = demo.scenarios.comparisons.comparisons[0]
    as_of = comparison.snapshot.as_of
    policy = ComparisonPolicy(as_of, timedelta(days=1), timedelta(days=4))
    return subject.analysis_scenarios(
        demo.output if output is None else output,
        demo.bundle if bundle is None else bundle,
        report_set,
        price=comparison.price if price is ... else price,
        policy=policy,
        confirmed_at=as_of if confirmed else None,
        confirmation_reference="test-confirmation" if confirmed else None,
    )


def drivers(**changes):
    """The driver set of the issue's example."""
    return {
        "revenue_growth": [0.1] * 5,
        "ebit_margin": [0.2] * 5,
        "tax_rate": 0.2,
        "da_pct_revenue": 0.05,
        "capex_pct_revenue": 0.07,
        "nwc_pct_revenue_change": 0.1,
        "wacc": 0.1,
        "terminal_growth": 0.025,
        "sustainable_roic": 0.15,
        "investment_phase_reason": None,
        "rationale": {"text": "Erfunden.", "fact_ids": [], "urls": []},
        **changes,
    }


def convert(report_set, demo, **changes):
    as_of = demo.scenarios.comparisons.comparisons[0].snapshot.as_of
    return subject.scenario_assumptions(
        drivers(**changes), report_set, Scenario.BASE, base_revenue=D("100"), valuation_at=as_of,
        confirmed_at=as_of, confirmation_reference="test-confirmation",
    )


def issue_codes(report_set, assumptions):
    return {issue.code for issue in calculate_scenario(report_set, assumptions).result.issues}


def test_drivers_become_exact_decimal_amounts(demo, report_set):
    assumptions = convert(report_set, demo)
    first, second = assumptions.years[:2]

    assert subject.forecast_revenue(D("100"), (D("0.1"), D("0.1"))) == (D("110"), D("121"))
    assert (first.ebit, first.depreciation_amortization, first.capex, first.change_operating_nwc) == (
        D("22.0"), D("5.5"), D("7.7"), D("1.0"),
    )
    assert second.change_operating_nwc == D("1.1")
    assert first.period.start == date(2027, 1, 1)  # The first year that starts after t = 0.
    nopat_6 = assumptions.years[-1].ebit * D("0.8") * D("1.025")
    assert assumptions.terminal.nopat == nopat_6
    assert not {"terminal_nopat_mismatch", "terminal_reinvestment_mismatch"} & issue_codes(report_set, assumptions)


def test_terminal_loss_keeps_capex_nonnegative_and_reconciled(demo, report_set):
    assumptions = convert(report_set, demo, ebit_margin=[-0.5] * 5)
    terminal = assumptions.terminal

    assert terminal.capex == terminal.depreciation_amortization
    assert terminal.change_operating_nwc < 0
    codes = issue_codes(report_set, assumptions)
    assert "nonpositive_sustainable_fcff" in codes
    assert not {"terminal_nopat_mismatch", "terminal_reinvestment_mismatch"} & codes


def test_missing_driver_is_not_defaulted(demo, report_set):
    incomplete = drivers()
    del incomplete["wacc"]
    as_of = demo.scenarios.comparisons.comparisons[0].snapshot.as_of

    with pytest.raises(KeyError):
        subject.scenario_assumptions(
            incomplete, report_set, Scenario.BASE, base_revenue=D("100"), valuation_at=as_of,
        )


def test_investment_phase_reason_reaches_assumptions_and_limitations(demo, report_set):
    heavy = replace(report_set, observations=tuple(
        replace(o, value=o.value * 10) if o.field is FundamentalField.CAPEX else o
        for o in report_set.observations
    ))
    output = copy.deepcopy(demo.output)
    for proposal in output["scenario_drivers"].values():
        proposal["investment_phase_reason"] = "Erfundener Ausbau neuer Werke."

    result = analyze(demo, heavy, output=output)

    for assumptions, calculation in zip(result.assumptions, result.values.calculations):
        assert assumptions.investment_phase_reason == "Erfundener Ausbau neuer Werke."
        assert LIMIT_INVESTMENT_PHASE in calculation.limitations
        assert calculation.result.value_per_share is not None


def change(path, value):
    """Return a mutation of one entry of an output."""

    def apply(output):
        target = output
        for key in path[:-1]:
            target = target[key]
        if value is ...:
            del target[path[-1]]
        else:
            target[path[-1]] = value
        return output

    return apply


@pytest.mark.parametrize(
    "mutate",
    [
        change(("scenario_drivers", "base", "wacc"), ...),
        change(("scenario_drivers", "optimistic"), ...),
        change(("scenario_drivers", "base", "wacc"), 0.5),
        change(("summary", 0, "text"), "Der Umsatz stieg um 99 %."),
        change(("scenario_drivers", "base", "tax_rate"), float("nan")),
        change(("scenario_drivers", "base", "nwc_pct_revenue_change"), 10**400),
        change(("summary", 0, "text"), "\ud800"),
        change(("summary", 0, "text"), "x" * 70_000),
        change(("summary", 0, "text"), {"not", "json"}),
        lambda output: [output],
    ],
    ids=["missing-driver", "missing-scenario", "bound", "number", "nan", "huge", "surrogate", "size", "type", "list"],
)
def test_invalid_output_is_rejected_before_any_calculation(demo, report_set, monkeypatch, mutate):
    monkeypatch.setattr(subject, "calculate_scenarios", lambda *args: pytest.fail("calculated"))

    with pytest.raises(subject.AnalysisScenarioError) as error:
        analyze(demo, report_set, output=mutate(copy.deepcopy(demo.output)))

    assert error.value.code == "invalid_analysis_output"


def test_web_sourced_number_is_a_note_and_does_not_reject(demo, report_set):
    output = copy.deepcopy(demo.output)
    output["risks"] = [{"text": "Ein Anteil von 40 %.", "fact_ids": [], "urls": ["https://example.com/demo"]}]

    assert len(analyze(demo, report_set, output=output).values.calculations) == 3


@pytest.mark.parametrize("ratio", [1e308, -1e308])
def test_accepted_huge_driver_does_not_break_the_calculation(demo, report_set, ratio):
    output = copy.deepcopy(demo.output)
    for proposal in output["scenario_drivers"].values():
        proposal["nwc_pct_revenue_change"] = ratio

    assert len(analyze(demo, report_set, output=output).comparisons.comparisons) == 3


def test_bundle_of_another_symbol_is_rejected(demo, report_set):
    with pytest.raises(subject.AnalysisScenarioError) as error:
        analyze(demo, report_set, bundle={**demo.bundle, "ticker": "OTHER"})

    assert error.value.code == "analysis_input_mismatch"


def revenue_bundle(demo, **changes):
    bundle = copy.deepcopy(demo.bundle)
    newest = next(f for f in bundle["sections"]["revenue"] if f["id"] == "revenue.FY2025")
    newest.update(changes)
    return bundle


@pytest.mark.parametrize(
    "changes",
    [{"value": None}, {"value": 0}, {"unit": "USD"}, {"period": {"end": "2026-06-30"}}],
    ids=["missing", "zero", "currency", "other-year"],
)
def test_revenue_base_needs_the_matching_year(demo, report_set, changes):
    with pytest.raises(subject.AnalysisScenarioError) as error:
        subject.revenue_base(revenue_bundle(demo, **changes), report_set)

    assert error.value.code == "revenue_base_unavailable"


def test_revenue_base_without_facts_and_with_a_near_year_end(demo, report_set):
    near = revenue_bundle(demo, period={"end": "2025-12-28"})
    empty = {"sections": {"revenue": [{"id": "revenue", "value": None}]}}

    assert subject.revenue_base(near, report_set) == D("1000000000")
    with pytest.raises(subject.AnalysisScenarioError):
        subject.revenue_base(empty, report_set)


def test_unconfirmed_drivers_give_no_value(demo, report_set):
    result = analyze(demo, report_set, confirmed=False)

    for calculation, comparison in zip(result.values.calculations, result.comparisons.comparisons):
        assert calculation.result.value_per_share is None
        assert "scenario_confirmation" in {issue.code for issue in calculation.result.issues}
        assert ComparisonReason.MODEL_VALUE_UNAVAILABLE in comparison.comparison_reasons


def test_missing_price_keeps_the_values(demo, report_set):
    result = analyze(demo, report_set, price=None)

    assert all(c.result.value_per_share is not None for c in result.values.calculations)
    assert all(ComparisonReason.PRICE_MISSING in c.comparison_reasons for c in result.comparisons.comparisons)


def hand_value(growth, margin, wacc, terminal, roic):
    """Independent derivation for the demo company (1000 m revenue, 10 m shares)."""
    previous, explicit = 1000e6, 0.0
    for year in range(1, 6):
        # Year 1 is FY2027: its rate spans the unreported FY2026 too.
        revenue = previous * (1 + growth) ** (2 if year == 1 else 1)
        flow = revenue * (margin * 0.8 + 0.02 - 0.044) - 0.1 * (revenue - previous)
        explicit += flow / (1 + wacc) ** year
        previous = revenue
    sustainable = previous * margin * 0.8 * (1 + terminal) * (1 - terminal / roic)
    operating = explicit + sustainable / (wacc - terminal) / (1 + wacc) ** 5
    return (operating + 100e6 - 120e6) / 10e6  # Excess cash and financial debt of the demo.


def test_demo_returns_the_same_three_scenarios_offline(demo):
    again = demo_analysis()

    assert (again.bundle, again.output, again.scenarios) == (demo.bundle, demo.output, demo.scenarios)
    assert not [finding for finding in validate_output(demo.output, demo.bundle) if finding.blocking]
    results = [c.result for c in demo.scenarios.values.calculations]
    assert [r.scenario for r in results] == list(Scenario)
    expected = [
        hand_value(0.03, 0.14, 0.11, 0.015, 0.12),
        hand_value(0.05, 0.15, 0.10, 0.02, 0.15),
        hand_value(0.07, 0.16, 0.09, 0.025, 0.18),
    ]
    assert [float(r.value_per_share) for r in results] == pytest.approx(expected, rel=1e-12)
    for result, comparison in zip(results, demo.scenarios.comparisons.comparisons):
        margin_of_safety = (1 - float(comparison.price_major / result.value_per_share)) * 100
        assert float(comparison.discount_to_model_percent) == pytest.approx(margin_of_safety)


def test_build_available_scenarios_preserves_attribution_and_blocks_incomplete(demo):
    """AC5 (#541): derived results keep origin/unit/margin; blocked or negative values attach nothing."""
    from portfolio_dashboard.analysis_report import AvailableScenarios
    from portfolio_dashboard.web.views.adhoc import build_available_scenarios

    scenarios, reason = build_available_scenarios(
        demo.scenarios, demo.bundle, origin="claude_import", source_ids=("src-1",),
    )
    assert reason is None
    assert isinstance(scenarios, AvailableScenarios)
    assert scenarios.origin == "claude_import"
    assert scenarios.note is not None and "Sicherheitsmarge" in scenarios.note
    assert {scenarios.cautious.unit, scenarios.base.unit, scenarios.optimistic.unit} == {
        f"{demo.scenarios.comparisons.comparisons[0].reporting_currency}/share",
    }

    # Missing source IDs or incomplete scenarios refuse attachment with an explicit reason.
    none_src, src_reason = build_available_scenarios(
        demo.scenarios, demo.bundle, origin="claude_import", source_ids=(),
    )
    assert none_src is None and src_reason
    # Empty comparison map simulates blocked/incomplete output.
    incomplete = replace(demo.scenarios, comparisons=replace(demo.scenarios.comparisons, comparisons=()))
    blocked, blocked_reason = build_available_scenarios(
        incomplete, demo.bundle, origin="web_assessment", source_ids=("src-1",),
    )
    assert blocked is None and blocked_reason

