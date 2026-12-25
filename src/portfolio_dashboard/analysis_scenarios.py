"""Temporary DCF scenarios from a validated LLM driver set (#341).

Pure: no clock, network, files or model calls. The model only proposes rates; every
amount is computed here in ``Decimal`` and valued by ``dcf`` and ``price_comparison``.
Rules and failure codes: ``docs/ADHOC_ANALYSIS.md``.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext

from portfolio_dashboard.backend.adhoc_llm import _checked_output, _Failure
from portfolio_dashboard.dcf import ScenarioValuationSet, _context, calculate_scenarios
from portfolio_dashboard.fundamentals import (
    FlowPeriod,
    FundamentalField,
    FundamentalReportSet,
    PeriodKind,
)
from portfolio_dashboard.intrinsic_models import (
    ForecastYear,
    InputReference,
    Scenario,
    ScenarioAssumptions,
    TerminalPlan,
)
from portfolio_dashboard.models import Valuation
from portfolio_dashboard.price_comparison import (
    ComparisonPolicy,
    ScenarioPriceComparisons,
    compare_scenarios_to_price,
)
from portfolio_dashboard.valuation_detail import default_first_year_end, year_period
from portfolio_dashboard.valuations import FxRate

INVALID_OUTPUT = "invalid_analysis_output"
INPUT_MISMATCH = "analysis_input_mismatch"
REVENUE_BASE_UNAVAILABLE = "revenue_base_unavailable"
VERSION = "llm-drivers-v1"
TERMINAL_RATIONALE = "NOPAT × (1 + g); Netto-Reinvestition NOPAT × g ÷ ROIC"
# Yahoo may date a 52/53-week year by its month end, the report by its last day.
_PERIOD_END_TOLERANCE = timedelta(days=10)


class AnalysisScenarioError(ValueError):
    """No scenarios were calculated; ``code`` says why."""

    def __init__(self, code: str, detail: str = "") -> None:
        """Keep the code and, for a rejected output, the codes of its findings."""
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class AnalysisScenarios:
    """Assumptions, model values and price comparison of the three scenarios.

    All three are in the order of ``Scenario``. The margin of safety of a scenario
    is ``comparisons.comparisons[i].discount_to_model_percent``.
    """

    assumptions: tuple[ScenarioAssumptions, ...]
    values: ScenarioValuationSet
    comparisons: ScenarioPriceComparisons


def forecast_revenue(base: Decimal, growth: tuple[Decimal, ...]) -> tuple[Decimal, ...]:
    """Compound the yearly growth rates on the last reported revenue.

    :param base: Revenue of the last fiscal year.
    :param growth: Growth of each forecast year as a fraction.
    :return: Revenue of each forecast year.
    """
    revenue = []
    with localcontext(_context()):
        for rate in growth:
            base = base * (1 + rate)
            revenue.append(base)
    return tuple(revenue)


def revenue_base(bundle: Mapping, report_set: FundamentalReportSet) -> Decimal:
    """Take the newest annual revenue fact if it belongs to the report set's last year.

    :param bundle: Fact bundle of ``analysis_bundle``.
    :param report_set: Fundamentals the scenarios are calculated against.
    :return: Positive revenue in the reporting currency.
    :raises AnalysisScenarioError: ``revenue_base_unavailable`` if the newest year has no
        positive revenue, another currency or another fiscal year end.
    """
    facts = [fact for fact in bundle["sections"]["revenue"] if fact["id"].startswith("revenue.FY")]
    ends = [
        o.period.end
        for o in report_set.effective_observations
        if o.field is FundamentalField.EBIT
        and isinstance(o.period, FlowPeriod)
        and o.period.kind is PeriodKind.FISCAL_YEAR
        and o.period.complete
    ]
    if facts and ends:
        newest = max(facts, key=lambda fact: fact["period"]["end"])
        value = newest["value"]
        if (
            isinstance(value, int | float)
            and value > 0
            and newest["unit"] == report_set.currency
            and abs(date.fromisoformat(newest["period"]["end"]) - max(ends)) <= _PERIOD_END_TOLERANCE
        ):
            return Decimal(str(value))
    raise AnalysisScenarioError(REVENUE_BASE_UNAVAILABLE)


def scenario_assumptions(
    drivers: Mapping,
    report_set: FundamentalReportSet,
    scenario: Scenario,
    *,
    base_revenue: Decimal,
    valuation_at: datetime,
    confirmed_at: datetime | None = None,
    confirmation_reference: str | None = None,
) -> ScenarioAssumptions:
    """Turn one validated driver set into the five-year plan and the terminal year.

    The terminal year carries the whole net reinvestment as capex above D&A; a
    negative one (only with a terminal loss) goes to the working capital, because
    capex cannot be negative.

    :param drivers: One entry of ``scenario_drivers`` that passed ``validate_output``.
    :param report_set: Fundamentals the plan belongs to.
    :param scenario: Label of the driver set.
    :param base_revenue: Revenue of the last fiscal year in major units.
    :param valuation_at: t = 0 of the valuation, timezone-aware.
    :param confirmed_at: When the owner confirmed these assumptions; without it the
        calculator blocks the value.
    :param confirmation_reference: Where that confirmation came from.
    :return: Assumptions without a safety margin, which the model does not propose.
    """

    def number(name: str) -> Decimal:
        """Read one rate exactly as the model wrote it, without binary float digits."""
        return Decimal(str(drivers[name]))

    def series(name: str) -> tuple[Decimal, ...]:
        """Read the five yearly rates in the same way."""
        return tuple(Decimal(str(value)) for value in drivers[name])

    revenue = forecast_revenue(base_revenue, series("revenue_growth"))
    tax, growth, roic = number("tax_rate"), number("terminal_growth"), number("sustainable_roic")
    da_ratio, capex_ratio = number("da_pct_revenue"), number("capex_pct_revenue")
    nwc_ratio = number("nwc_pct_revenue_change")
    first_year_end = default_first_year_end(report_set, valuation_at.astimezone(timezone.utc).date())
    with localcontext(_context()):
        years = tuple(
            ForecastYear(
                number_of_year,
                year_period(first_year_end, number_of_year),
                amount * margin,
                tax,
                amount * da_ratio,
                amount * capex_ratio,
                nwc_ratio * (amount - previous),
            )
            for number_of_year, (previous, amount, margin) in enumerate(
                zip((base_revenue, *revenue[:-1]), revenue, series("ebit_margin"), strict=True), 1
            )
        )
        nopat = years[-1].ebit * (1 - tax) * (1 + growth)
        reinvestment = nopat * growth / roic
        da = revenue[-1] * (1 + growth) * da_ratio
        terminal = TerminalPlan(
            nopat,
            da,
            da + max(reinvestment, Decimal(0)),
            min(reinvestment, Decimal(0)),
            TERMINAL_RATIONALE,
        )
    return ScenarioAssumptions(
        InputReference.from_report_set(report_set),
        VERSION,
        scenario,
        valuation_at,
        report_set.currency,
        years,
        terminal,
        number("wacc"),
        growth,
        roic,
        None,
        drivers["rationale"]["text"],
        confirmed_at,
        confirmation_reference,
        drivers["investment_phase_reason"],
    )


def _checked_drivers(output: object, bundle: Mapping) -> Mapping:
    """Return ``scenario_drivers`` of an output without blocking finding.

    The guard of the runner also covers what ``validate_output`` does not limit itself:
    size, non-finite numbers, lone surrogates and the values it raises on.
    """
    try:
        raw = json.dumps(output, ensure_ascii=False).encode("utf-8", "surrogatepass")
        checked, _ = _checked_output(raw, bundle)
    except _Failure as failure:
        raise AnalysisScenarioError(INVALID_OUTPUT, failure.detail) from None
    except (TypeError, ValueError, RecursionError):
        raise AnalysisScenarioError(INVALID_OUTPUT) from None
    return checked["scenario_drivers"]


def analysis_scenarios(
    output: object,
    bundle: Mapping,
    report_set: FundamentalReportSet,
    *,
    price: Valuation | None,
    policy: ComparisonPolicy,
    fx_rates: Mapping[str, FxRate] | None = None,
    confirmed_at: datetime | None = None,
    confirmation_reference: str | None = None,
) -> AnalysisScenarios:
    """Value the three driver sets of a model answer and compare them with one price.

    :param output: Parsed model answer.
    :param bundle: Fact bundle the model received.
    :param report_set: Fundamentals of the same listing.
    :param price: Price of that listing; ``None`` leaves the comparison unavailable.
    :param policy: Comparison time and age limits; ``as_of`` is also t = 0.
    :param fx_rates: Currency to its directed rate to EUR.
    :param confirmed_at: When the owner confirmed the proposed drivers, not after ``as_of``.
    :param confirmation_reference: Where that confirmation came from.
    :return: Assumptions, values and comparisons of the three scenarios.
    :raises AnalysisScenarioError: Before any calculation if the output is rejected,
        the bundle is about another symbol or there is no matching revenue base.
    """
    drivers = _checked_drivers(output, bundle)
    listing = report_set.identity.listing
    mapping = listing.instrument.provider_mapping
    if mapping is None or mapping.symbol != bundle["ticker"]:
        raise AnalysisScenarioError(INPUT_MISMATCH)
    base = revenue_base(bundle, report_set)
    assumptions = tuple(
        scenario_assumptions(
            drivers[scenario.value],
            report_set,
            scenario,
            base_revenue=base,
            valuation_at=policy.as_of,
            confirmed_at=confirmed_at,
            confirmation_reference=confirmation_reference,
        )
        for scenario in Scenario
    )
    values = calculate_scenarios(report_set, assumptions)
    comparisons = compare_scenarios_to_price(
        values, listing.instrument, price, (listing,), fx_rates, policy
    )
    return AnalysisScenarios(assumptions, values, comparisons)
