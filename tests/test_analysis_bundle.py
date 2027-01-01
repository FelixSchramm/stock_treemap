"""Fact bundle for the LLM analysis (#154), synthetic demo inputs only."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pandas as pd
import pytest

from portfolio_dashboard.analysis_bundle import (
    _year_tokens,
    annual_revenue,
    build_bundle,
    dumps,
)
from portfolio_dashboard.dcf import calculate_scenarios
from portfolio_dashboard.edgar import RestatementHint, SourceMismatch
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.fundamentals import (
    FlowPeriod,
    FundamentalField,
    InstantPeriod,
    PeriodKind,
)
from portfolio_dashboard.fundamentals_demo import (
    DEMO_VALUED_ID,
    demo_fundamentals_loader,
    demo_registry,
    demo_scenario_document,
)
from portfolio_dashboard.intrinsic_models import InputReference, Scenario

AS_OF = datetime(2026, 10, 31, 12, tzinfo=UTC)
FACT_KEYS = {"id", "value", "unit", "period", "source", "as_of"}


def demo_inputs():
    """:return: fresh synthetic snapshot, effective report set, results and documents."""
    loader = demo_fundamentals_loader()
    listing = next(
        item for item in demo_registry() if item.instrument.instrument_id == DEMO_VALUED_ID
    )
    entry = loader.load([listing.instrument]).entry(listing.instrument)
    document = demo_scenario_document(entry.report_set)
    report_set = document.effective_report_set()
    assumptions = tuple(s.assumptions for s in document.scenarios)
    results = calculate_scenarios(report_set, assumptions)
    return demo_bundle(), report_set, results, entry.report_set, assumptions


def demo_fact_bundle() -> dict:
    """:return: the bundle of the synthetic demo inputs (also used by output tests)."""
    analysis, report_set, results, _, _ = demo_inputs()
    return build_bundle(
        analysis, report_set, (), results, analysis["sec_events"], as_of=AS_OF
    )


def facts(bundle: dict) -> dict:
    return {f["id"]: f for section in bundle["sections"].values() for f in section}


def _year(year: int) -> FlowPeriod:
    return FlowPeriod(
        date(year, 1, 1), date(year, 12, 31), PeriodKind.FISCAL_YEAR, f"FY{year}", True
    )


def test_identical_inputs_give_byte_identical_json():
    """AC1: two builds from freshly created, equal inputs serialise identically."""
    first, second = demo_fact_bundle(), demo_fact_bundle()
    text = dumps(first)
    assert text == dumps(second)
    assert text == json.dumps(
        json.loads(text), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    assert list(first) == sorted(first)
    assert first["schema_version"] == 1
    assert first["as_of"] == AS_OF.isoformat()


def test_every_fact_has_id_source_and_as_of_and_missing_values_a_reason():
    """AC1: required keys on every fact; null values carry a reason, never zero."""
    bundle = demo_fact_bundle()
    all_facts = [f for section in bundle["sections"].values() for f in section]
    assert len({f["id"] for f in all_facts}) == len(all_facts)
    assert set(bundle["sections"]) == {
        "identity", "price", "fundamentals", "revenue", "reconciliation",
        "multiples", "estimates", "reverse_dcf", "dcf", "sec_events", "data_quality",
    }
    for fact in all_facts:
        assert FACT_KEYS <= set(fact), fact["id"]
        assert fact["source"] and fact["as_of"], fact["id"]
        if fact["value"] is None:
            assert fact["reason"], fact["id"]
        else:
            assert "reason" not in fact, fact["id"]
    index = facts(bundle)
    # The synthetic Yahoo metadata has no name and no multiples.
    assert index["identity.name"]["reason"] == "not_in_provider_metadata"
    assert index["multiple.trailing_pe"]["value"] is None
    tax = index["fund.operating_tax_rate.FY2025"]
    assert tax["value"] is None and tax["reason"].startswith("missing:")


def test_fundamentals_carry_source_period_and_publication():
    index = facts(demo_fact_bundle())
    ebit = index["fund.ebit.FY2025"]
    assert ebit["value"] == 150_000_000
    assert ebit["unit"] == "EUR"
    assert ebit["source"] == "yfinance"
    assert ebit["period"] == {
        "label": "FY ending 2025-12-31", "start": "2025-01-01", "end": "2025-12-31",
    }
    assert ebit["published_at"] is None
    assert ebit["reference"] == "Operating Income"
    assert index["fund.financial_debt.2025-12-31"]["period"] == {"date": "2025-12-31"}
    # Manual amendments are owner input, never facts.
    assert index["fund.excess_cash.2025-12-31"]["value"] is None


def test_snapshot_sections_hold_price_revenue_multiples_estimates_and_events():
    index = facts(demo_fact_bundle())
    assert index["identity.ticker"]["value"] == "MSFT"
    assert index["price.last_close"]["period"] == {"date": "2026-10-30"}
    assert index["price.high_52w"]["period"] == {"start": "2025-10-31", "end": "2026-10-30"}
    assert index["revenue.FY2026"]["value"] == pytest.approx(220e9)
    assert index["revenue.growth.FY2026"]["value"] == pytest.approx(220 / 202.5 - 1)
    assert index["pe_history.2026-06-30"]["value"] == 29
    assert index["estimate.eps.next_year.avg"]["value"] == 13
    assert index["estimate.revenue.current_year.numberOfAnalysts"]["unit"] == "count"
    assert index["sec.event_count"]["value"] == 2
    event = index["sec.event.1"]
    assert event["form"] == "8-K" and event["items"] == ["5.02", "9.01"]
    assert event["critical"] is True and event["period"] == {"date": "2026-10-23"}


def test_reverse_dcf_uses_theme_27_rules_for_a_positive_base():
    index = facts(demo_fact_bundle())
    assert index["rdcf.base_fcf"]["value"] == pytest.approx(66e9)
    assert index["rdcf.discount_rate.r10"]["value"] == 0.1
    assert 0 < index["rdcf.implied_growth.r10"]["value"] < 0.2
    assert "rdcf.ramp_years" not in index


def test_reverse_dcf_solves_the_year_3_cash_flow_for_a_negative_base():
    analysis, report_set, results, _, _ = demo_inputs()
    cash = analysis["cash"].copy()
    cash.loc["Operating Cash Flow"] = 10e9
    cash.loc["Capital Expenditure"] = -30e9
    cash.loc["Free Cash Flow"] = -20e9
    analysis["cash"] = cash
    index = facts(build_bundle(analysis, report_set, (), results, None, as_of=AS_OF))
    assert index["rdcf.base_fcf"]["value"] == pytest.approx(-20e9)
    assert index["rdcf.ramp_years"]["value"] == 3
    assert index["rdcf.implied_fcf_year3.r10"]["value"] > 0
    assert "rdcf.implied_growth.r10" not in index


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda a: a["cash"].loc.__setitem__("Free Cash Flow", 1e9),
         "provider_fcf_inconsistent"),
        (lambda a: a["info"].__setitem__("financialCurrency", "EUR"), "currency_mismatch"),
        (lambda a: a["info"].__setitem__("marketCap", a["info"]["marketCap"] * 2),
         "market_cap_inconsistent"),
        (lambda a: a.pop("cash"), "cash_flow_unavailable"),
    ],
)
def test_reverse_dcf_states_why_it_is_unavailable(change, reason):
    analysis = demo_bundle()
    change(analysis)
    index = facts(build_bundle(analysis, None, None, None, None, as_of=AS_OF))
    assert index["rdcf.base_fcf"]["value"] is None
    assert index["rdcf.base_fcf"]["reason"] == reason


def test_absent_inputs_become_placeholder_facts_with_reasons():
    analysis = demo_bundle()
    analysis["errors"]["sec_events"] = "edgar_us_only"
    analysis["prices"]["MSFT"] = analysis["prices"]["MSFT"].iloc[-100:]
    del analysis["valuation"]
    index = facts(build_bundle(analysis, None, None, None, None, as_of=AS_OF))
    assert index["fund.report_set"]["reason"] == "report_set_unavailable"
    assert index["quality.report_set"]["reason"] == "report_set_unavailable"
    assert index["recon.mismatch_count"]["reason"] == "reconciliation_unavailable"
    assert index["dcf.base.value_per_share"]["reason"] == "valuation_unavailable"
    assert index["sec.event_count"]["reason"] == "edgar_us_only"
    assert index["pe_history"]["reason"] == "resource_unavailable"
    assert index["price.last_close"]["value"] is not None
    assert index["price.high_52w"]["reason"] == "history_shorter_than_52_weeks"


PRICE_IDS = ("price.last_close", "price.high_52w", "price.low_52w")


def session_inputs(retrieved_at: str, last_bar: str, *, without: tuple[str, ...] = ()) -> dict:
    """NYSE-calendar snapshot with closes of 100 and a last bar of 105.

    :param retrieved_at: fixed observation time of the snapshot.
    :param last_bar: date of the newest bar, the only one at 105.
    :param without: dates without a bar.
    :return: analysis whose market cap fits a spot of 100 (4 % off), not 105 (8.6 %).
    """
    index = pd.bdate_range(end=last_bar, periods=300)
    close = pd.Series(100.0, index=index)
    close.iloc[-1] = 105.0
    analysis = demo_bundle()
    analysis["retrieved_at"] = retrieved_at
    analysis["prices"]["MSFT"] = pd.DataFrame({"Close": close.drop(pd.to_datetime(list(without)))})
    analysis["info"] |= {"marketCap": 96e9, "sharesOutstanding": 1e9}
    return analysis


def session_facts(analysis: dict) -> dict:
    """:return: facts built at ``AS_OF``, days after the fixed observation times."""
    return facts(build_bundle(analysis, None, None, None, None, as_of=AS_OF))


def test_open_session_bar_drives_no_price_or_reverse_dcf_fact():
    """AC1: at 15:00 New York today's bar of 105 is not a close."""
    index = session_facts(session_inputs("2026-10-27T19:00:00+00:00", "2026-10-27"))
    assert [index[i]["value"] for i in PRICE_IDS] == [100, 100, 100]
    assert index["price.last_close"]["period"] == {"date": "2026-10-26"}
    assert index["price.high_52w"]["period"] == {"start": "2025-10-27", "end": "2026-10-26"}
    assert index["rdcf.base_fcf"]["value"] is not None


def test_range_ignores_closes_outside_the_completed_window():
    """AC1: only completed sessions of the last 52 weeks set the high and the low."""
    analysis = session_inputs("2026-10-27T19:00:00+00:00", "2026-10-27")
    closes = {
        "2025-10-23": 200.0, "2025-10-24": 50.0,  # Before the window.
        "2025-12-25": 60.0,  # Holiday.
        "2026-06-01": 90.0,
        "2026-10-27": 40.0,  # Open session.
    }
    for day, close in closes.items():
        analysis["prices"]["MSFT"].loc[pd.Timestamp(day), "Close"] = close
    index = session_facts(analysis)
    assert [index[i]["value"] for i in PRICE_IDS] == [100, 100, 90]


def test_completed_bar_enters_the_range_and_the_market_cap_check_after_the_close():
    """AC2/AC3: from 16:00 New York the same bar is the close and the reverse-DCF spot."""
    index = session_facts(session_inputs("2026-10-27T20:00:00+00:00", "2026-10-27"))
    assert [index[i]["value"] for i in PRICE_IDS] == [105, 105, 100]
    assert index["price.last_close"]["period"] == {"date": "2026-10-27"}
    assert index["rdcf.base_fcf"]["reason"] == "market_cap_inconsistent"


@pytest.mark.parametrize(
    ("retrieved_at", "day", "close"),
    [
        # 12:30 and 14:00 New York around the early close at 13:00.
        ("2026-11-27T17:30:00+00:00", "2026-11-25", 100),
        ("2026-11-27T19:00:00+00:00", "2026-11-27", 105),
    ],
)
def test_shortened_session_counts_from_the_early_closing_time(retrieved_at, day, close):
    """AC2: the day after Thanksgiving, the holiday itself having no bar."""
    analysis = session_inputs(retrieved_at, "2026-11-27", without=("2026-11-26",))
    last = session_facts(analysis)["price.last_close"]
    assert (last["value"], last["period"]) == (close, {"date": day})


def test_missing_completed_close_is_a_reason_not_an_older_close_or_zero():
    """AC2: without the previous session's bar nothing stands in for it."""
    analysis = session_inputs(
        "2026-10-27T19:00:00+00:00", "2026-10-27", without=("2026-10-26",)
    )
    index = session_facts(analysis)
    for fact_id in PRICE_IDS:
        assert (index[fact_id]["value"], index[fact_id]["reason"]) == (
            None, "missing_current_close",
        )
    assert index["rdcf.base_fcf"]["reason"] == "market_values_unavailable"


def test_gap_inside_the_window_keeps_the_close_but_not_the_range():
    analysis = session_inputs(
        "2026-10-27T19:00:00+00:00", "2026-10-27", without=("2026-06-01",)
    )
    index = session_facts(analysis)
    assert index["price.last_close"]["value"] == 100
    assert index["price.high_52w"]["reason"] == "unexpected_gap"
    assert index["price.low_52w"]["reason"] == "unexpected_gap"


def test_unexpected_later_bar_never_moves_the_reference_date():
    """AC3: a later session is ignored, a bar on a closed day voids the price facts."""
    later = session_inputs("2026-10-27T19:00:00+00:00", "2026-10-28")
    assert session_facts(later)["price.last_close"]["period"] == {"date": "2026-10-26"}

    saturday = session_inputs("2026-10-27T19:00:00+00:00", "2026-10-27")
    frame = saturday["prices"]["MSFT"]
    saturday["prices"]["MSFT"] = pd.concat(
        [frame, pd.DataFrame({"Close": [105.0]}, index=pd.to_datetime(["2026-10-31"]))]
    )
    index = session_facts(saturday)
    for fact_id in PRICE_IDS:
        assert (index[fact_id]["value"], index[fact_id]["reason"]) == (None, "calendar_incomplete")
    assert index["rdcf.base_fcf"]["reason"] == "market_values_unavailable"
    first, second = (
        build_bundle(saturday, None, None, None, None, as_of=AS_OF) for _ in range(2)
    )
    assert dumps(first) == dumps(second)


def test_unsupported_exchange_has_no_close():
    analysis = session_inputs("2026-10-27T19:00:00+00:00", "2026-10-27")
    analysis["exchange"] = "XXX"
    last = session_facts(analysis)["price.last_close"]
    assert (last["value"], last["reason"]) == (None, "calendar_incomplete")


def test_blocked_scenario_names_its_blocking_codes():
    analysis, _, _, originals, assumptions = demo_inputs()
    # The originals lack the manual inputs and the confirmed input version.
    results = calculate_scenarios(originals, assumptions[:2])
    index = facts(build_bundle(analysis, originals, (), results, None, as_of=AS_OF))
    value = index["dcf.base.value_per_share"]
    assert value["value"] is None
    assert value["reason"].startswith("blocked: ")
    assert "assumptions_input_mismatch" in value["reason"]
    assert index["dcf.optimistic.value_per_share"]["reason"] == "scenario_missing"
    assert index["quality.missing.excess_cash"]["blocking"] is True


def test_reconciliation_lists_deviations_and_restatements():
    analysis, report_set, results, _, _ = demo_inputs()
    mismatch = SourceMismatch(
        FundamentalField.EBIT, _year(2025), Decimal(105), Decimal(100), Decimal("0.05")
    )
    debt = SourceMismatch(
        FundamentalField.FINANCIAL_DEBT, InstantPeriod(date(2025, 12, 31)),
        Decimal(50), Decimal(40), Decimal("0.2"),
    )
    hint = RestatementHint(
        FundamentalField.CAPEX, _year(2024), Decimal(30), Decimal(32),
        "0000000000-25-000001", "0000000000-26-000002",
    )
    index = facts(
        build_bundle(analysis, report_set, [mismatch, debt, hint], results, None, as_of=AS_OF)
    )
    assert index["recon.mismatch_count"]["value"] == 2
    assert index["recon.ebit.FY2025.deviation"]["value"] == 0.05
    assert index["recon.ebit.FY2025.edgar"]["value"] == 105
    assert index["recon.ebit.FY2025.yfinance"]["value"] == 100
    assert index["recon.ebit.FY2025.edgar"]["unit"] == "USD"
    assert index["recon.financial_debt.2025-12-31.deviation"]["period"] == {
        "date": "2025-12-31"
    }
    assert index["restatement.count"]["value"] == 1
    assert index["restatement.capex.FY2024.old"]["value"] == 30
    assert index["restatement.capex.FY2024.new"]["reference"] == "0000000000-26-000002"
    with pytest.raises(TypeError):
        build_bundle(analysis, report_set, ["x"], results, None, as_of=AS_OF)


def test_year_tokens_fall_back_to_dates_when_a_year_ends_twice():
    assert _year_tokens([date(2025, 12, 31), date(2024, 12, 31)]) == {
        date(2024, 12, 31): "FY2024", date(2025, 12, 31): "FY2025",
    }
    # 52/53-week years: one ends on 2022-01-01, the next on 2022-12-31.
    assert _year_tokens([date(2022, 1, 1), date(2022, 12, 31)]) == {
        date(2022, 1, 1): "FY2022-01-01", date(2022, 12, 31): "FY2022-12-31",
    }


def test_revenue_growth_needs_consecutive_years_and_a_positive_base():
    analysis = demo_bundle()
    analysis["income"] = pd.DataFrame(
        {
            pd.Timestamp(day): {"Total Revenue": value}
            for day, value in (
                ("2021-06-30", 100e9),
                ("2023-06-30", 110e9),
                ("2024-06-30", float("nan")),
                ("2025-06-30", 120e9),
            )
        }
    )
    index = facts(build_bundle(analysis, None, None, None, None, as_of=AS_OF))
    assert index["revenue.FY2021"]["value"] == 100e9
    assert index["revenue.growth.FY2023"]["reason"] == "periods_not_consecutive"
    assert index["revenue.FY2024"]["reason"] == "not_reported"
    for year in ("FY2024", "FY2025"):
        growth = index[f"revenue.growth.{year}"]
        assert growth["reason"] == "revenue_missing_or_base_not_positive"


def test_as_of_must_include_a_timezone():
    with pytest.raises(ValueError):
        build_bundle(demo_bundle(), None, None, None, None, as_of=datetime(2026, 10, 31))


MARKERS = {
    "holding": "MARKER-HOLDING-7Q2",
    "sheet_id": "MARKER-SHEET-1x9Ab",
    "account": "MARKER-ACCOUNT-DE00",
    "comparison": "MARKERCMP",
    "evidence": "MARKER-EVIDENCE-REF",
    "input_version": "MARKER-INPUT-VERSION",
    "assumptions": "MARKER-ASSUMPTIONS-V",
    "rationale": "MARKER-RATIONALE-TXT",
    "confirmation": "MARKER-CONFIRMATION-REF",
    "adjustment": "MARKER-ADJUSTMENT-REASON",
}
# Distinctive synthetic holdings: quantity, cost basis and value of the position.
DEPOT_NUMBERS = ("987654.321", "13579.2468", "24680.1357")


def test_bundle_contains_no_depot_or_owner_data():
    """AC2: markers planted in a synthetic depot and in owner input never reach the JSON."""
    analysis, _, _, originals, assumptions = demo_inputs()
    quantity, cost, value = DEPOT_NUMBERS
    depot = {
        "sheet_id": MARKERS["sheet_id"],
        "account": MARKERS["account"],
        "positions": [
            {"name": MARKERS["holding"], "symbol": "MSFT", "quantity": Decimal(quantity),
             "cost_eur": Decimal(cost), "value_eur": Decimal(value)},
        ],
    }
    # The session holds the depot next to the snapshot; Sheet labels reach the snapshot.
    analysis["depot"] = depot
    analysis["name"] = MARKERS["holding"]
    analysis["names"] = {"MSFT": MARKERS["holding"], MARKERS["comparison"]: "x"}
    analysis["comparison_symbols"] = ("MSFT", MARKERS["comparison"])
    analysis["prices"][MARKERS["comparison"]] = analysis["prices"]["SPY"] * float(value)
    analysis["errors"][MARKERS["comparison"]] = MARKERS["account"]
    identity = replace(originals.identity, evidence_reference=MARKERS["evidence"])
    report_set = replace(
        originals,
        identity=identity,
        input_version=MARKERS["input_version"],
        adjustments=tuple(
            replace(a, reason=MARKERS["adjustment"], confirmation_reference=MARKERS["sheet_id"])
            for a in demo_scenario_document(originals).effective_report_set().adjustments
        ),
    )
    marked = tuple(
        replace(
            a,
            inputs=InputReference.from_report_set(report_set),
            version=MARKERS["assumptions"],
            rationale=MARKERS["rationale"],
            confirmation_reference=MARKERS["confirmation"],
            investment_phase_reason=MARKERS["rationale"],
        )
        for a in assumptions
    )
    results = calculate_scenarios(report_set, marked)
    assert results.get(Scenario.BASE).result.value_per_share is not None
    text = dumps(
        build_bundle(analysis, report_set, (), results, analysis["sec_events"], as_of=AS_OF)
    )
    for marker in (*MARKERS.values(), *DEPOT_NUMBERS):
        assert marker not in text


def test_annual_revenue_fills_only_missing_periods():
    """A reported total wins per period; a missing one is gross profit plus cost of revenue."""
    income = pd.DataFrame(
        {
            pd.Timestamp("2025-12-31"): {"Total Revenue": None, "Gross Profit": 30.0, "Cost Of Revenue": 70.0},
            pd.Timestamp("2024-12-31"): {"Total Revenue": 90.0, "Gross Profit": 1.0, "Cost Of Revenue": 1.0},
        }
    )

    assert annual_revenue(income).tolist() == [100.0, 90.0]
    assert annual_revenue(income.drop(index=["Total Revenue", "Cost Of Revenue"])) is None
    assert annual_revenue(None) is None
