"""SEC EDGAR client, normalization and source reconciliation (#149, #150), synthetic JSON only."""

import json
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest
import requests
import test_fundamentals_normalization as yf

from portfolio_dashboard import edgar
from portfolio_dashboard.edgar import (
    COMPANYFACTS_URL,
    DA_CONCEPTS,
    PRETAX_CONCEPT,
    SOURCE_TOLERANCE,
    TAX_CONCEPT,
    TICKERS_URL,
    EdgarClient,
    EdgarFetch,
    RequestThrottle,
    SourceMismatch,
    find_cik,
    normalize_company_facts,
    reconcile_sources,
)
from portfolio_dashboard.exploration import data
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.fundamentals import (
    CurrentSharesPeriod,
    FlowPeriod,
    FundamentalField,
    FundamentalSource,
    InstantPeriod,
    PeriodKind,
)
from portfolio_dashboard.fundamentals_normalization import (
    SPLIT_BASIS_UNVERIFIED,
    ProviderExpectation,
    normalize_statements,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.models import ValueStatus

AGENT = "Synthetic Test Agent synthetic@example.invalid"
CIK = "0001234567"  # Invented issuer for all company-facts fixtures.
RETRIEVED = datetime(2026, 12, 1, 12, tzinfo=UTC)
TICKERS = {
    "0": {"cik_str": 1045810, "ticker": "NVDA", "title": "Synthetic Entry A"},
    "1": {"cik_str": 1234567, "ticker": "SYNT", "title": "Synthetic Entry B"},
}
OLD_ACCN = "0001234567-25-000010"
NEW_ACCN = "0001234567-26-000012"


def fact(val, end, *, start=None, filed="2026-02-25", accn=NEW_ACCN, fy=2026,
         fp="FY", form="10-K"):
    """One companyfacts entry; annual (52 weeks before ``end``) by default."""
    end_day = date.fromisoformat(end)
    if start is None:
        start = date.fromordinal(end_day.toordinal() - 363).isoformat()
    return {"start": start, "end": end, "val": val, "accn": accn, "fy": fy,
            "fp": fp, "form": form, "filed": filed}


def instant(val, end, *, filed="2026-02-25", accn=NEW_ACCN, fy=2026, fp="FY",
            form="10-K"):
    """One instant companyfacts entry (balance sheet or cover page): no ``start``."""
    return {"end": end, "val": val, "accn": accn, "fy": fy, "fp": fp,
            "form": form, "filed": filed}


def companyfacts(cik=CIK, *, dei=None, **concepts):
    facts = {"us-gaap": {
        name: {"label": name, "units": {"USD": entries}}
        for name, entries in concepts.items()
    }}
    if dei is not None:
        facts["dei"] = {"EntityCommonStockSharesOutstanding": {
            "label": "shares", "units": {"shares": dei}}}
    return {"cik": int(cik), "entityName": "Synthetic Issuer", "facts": facts}


def normalized(*, dei=None, **concepts):
    fetch = EdgarFetch(RETRIEVED, cik=CIK, facts=companyfacts(dei=dei, **concepts))
    return normalize_company_facts(
        fetch, issuer_id="synthetic-issuer", consolidation_scope="consolidated"
    )


def observed(result, field, end):
    return next(
        o for o in result.observations
        if o.field is field and o.period.end == date.fromisoformat(end)
    )


class FakeClock:
    """Monotonic seconds that only advance through ``sleep``."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeFetcher:
    """Answers by URL; records URL, headers and the fake time of each call."""

    def __init__(self, answers, clock=None):
        self.answers = answers
        self.clock = clock
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers), self.clock.now if self.clock else None))
        answer = self.answers[url]
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()


def client(answers, user_agent=AGENT):
    clock = FakeClock()
    fetcher = FakeFetcher(answers, clock)
    throttle = RequestThrottle(monotonic=clock.monotonic, sleep=clock.sleep)
    return EdgarClient(
        user_agent, fetcher=fetcher, clock=lambda: RETRIEVED, throttle=throttle
    ), fetcher


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


# --- AC1: CIK lookup -----------------------------------------------------------


def test_cik_lookup_is_case_insensitive_and_zero_padded():
    assert find_cik(TICKERS, "nvda") == ("0001045810", None)
    assert find_cik(TICKERS, " SYNT ") == ("0001234567", None)


def test_unknown_ticker_stops_before_any_companyfacts_request():
    edgar_client, fetcher = client({TICKERS_URL: TICKERS})
    result = edgar_client.fetch("ZZZZ")
    assert result.status == "edgar_cik_not_found"
    assert result.cik is None and result.facts is None
    assert [url for url, _, _ in fetcher.calls] == [TICKERS_URL]


@pytest.mark.parametrize("payload, status", [
    ([], "unexpected_schema"),
    ({"0": {"cik_str": "1045810", "ticker": "NVDA"}}, "unexpected_schema"),
    ({"0": {"cik_str": True, "ticker": "NVDA"}}, "unexpected_schema"),
    ({"0": {"cik_str": 1, "ticker": "NVDA"}, "1": {"cik_str": 2, "ticker": "nvda"}},
     "edgar_cik_ambiguous"),
])
def test_malformed_or_ambiguous_ticker_list_is_never_guessed(payload, status):
    assert find_cik(payload, "NVDA") == (None, status)


def test_unrelated_malformed_ticker_entries_are_skipped():
    payload = {"0": "junk", "1": {"ticker": None}, "2": {"cik_str": 7, "ticker": "NVDA"}}
    assert find_cik(payload, "NVDA") == ("0000000007", None)


# --- AC2: User-Agent and throttle ---------------------------------------------


@pytest.mark.parametrize("user_agent", [None, "", "   "])
def test_without_user_agent_no_request_is_made(user_agent):
    edgar_client, fetcher = client({}, user_agent)
    result = edgar_client.fetch("NVDA")
    assert result.status == "edgar_user_agent_missing"
    assert fetcher.calls == []


def test_every_request_carries_exactly_the_user_agent_and_is_spaced():
    facts_url = COMPANYFACTS_URL.format(cik="0001045810")
    answers = {TICKERS_URL: TICKERS, facts_url: companyfacts("0001045810")}
    edgar_client, fetcher = client(answers)
    result = edgar_client.fetch("nvda")
    assert result.status is None and result.cik == "0001045810"
    assert result.facts == answers[facts_url]
    assert [url for url, _, _ in fetcher.calls] == [TICKERS_URL, facts_url]
    assert all(headers == {"User-Agent": AGENT} for _, headers, _ in fetcher.calls)
    second = edgar_client.fetch("NVDA")
    assert second.status is None
    times = [moment for _, _, moment in fetcher.calls]
    assert all(b - a >= 0.1 - 1e-9 for a, b in zip(times, times[1:]))


def test_throttle_waits_only_for_the_rest_of_the_interval():
    clock = FakeClock()
    throttle = RequestThrottle(monotonic=clock.monotonic, sleep=clock.sleep)
    throttle.wait()
    throttle.wait()
    clock.now += 0.04
    throttle.wait()
    clock.now += 5
    throttle.wait()
    assert clock.sleeps == pytest.approx([0.1, 0.06])
    with pytest.raises(ValueError):
        RequestThrottle(-1)


@pytest.mark.parametrize("error, status", [
    (http_error(429), "access_restricted"),
    (http_error(403), "access_restricted"),
    (http_error(500), "provider_error"),
    (requests.ReadTimeout(), "timeout"),
    (requests.ConnectionError(), "provider_error"),
])
def test_transport_errors_become_sanitized_classes(error, status):
    edgar_client, fetcher = client({TICKERS_URL: error})
    result = edgar_client.fetch("NVDA")
    assert result.status == status
    assert len(fetcher.calls) == 1  # Nothing more after a failed lookup.


def test_companyfacts_404_is_empty_and_junk_is_unexpected_schema():
    facts_url = COMPANYFACTS_URL.format(cik="0001045810")
    edgar_client, _ = client({TICKERS_URL: TICKERS, facts_url: http_error(404)})
    assert edgar_client.fetch("NVDA").status == "empty"
    edgar_client, _ = client({TICKERS_URL: TICKERS, facts_url: b"<html>"})
    failed = edgar_client.fetch("NVDA")
    assert (failed.status, failed.cik, failed.facts) == ("unexpected_schema", "0001045810", None)


def test_default_fetcher_sends_headers_with_timeout_and_raises(monkeypatch):
    seen = {}

    class Answer:
        content = b"{}"

        def raise_for_status(self):
            seen["checked"] = True

    def fake_get(url, headers, timeout):
        seen.update(url=url, headers=headers, timeout=timeout)
        return Answer()

    monkeypatch.setattr(edgar.requests, "get", fake_get)
    assert edgar._http_get(TICKERS_URL, {"User-Agent": AGENT}) == b"{}"
    assert seen == {"url": TICKERS_URL, "headers": {"User-Agent": AGENT},
                    "timeout": edgar.REQUEST_TIMEOUT_SECONDS, "checked": True}


def test_fetch_record_rejects_unknown_status_and_bad_cik():
    with pytest.raises(ValueError):
        EdgarFetch(RETRIEVED, status="raw message")
    with pytest.raises(ValueError):
        EdgarFetch(RETRIEVED, cik="1045810")
    with pytest.raises(ValueError):
        EdgarFetch(datetime(2026, 1, 1), status="empty")


# --- AC3: filing selection and restatements -------------------------------------


def test_newest_filing_wins_and_a_restatement_is_hinted():
    result = normalized(OperatingIncomeLoss=[
        fact(100, "2025-01-26", filed="2025-02-26", accn=OLD_ACCN, fy=2025),
        fact(102, "2025-01-26", filed="2026-02-25", accn=NEW_ACCN, fy=2026),
        fact(130, "2026-01-25", filed="2026-02-25", accn=NEW_ACCN, fy=2026),
    ])
    assert result.status is None
    ebit = observed(result, FundamentalField.EBIT, "2025-01-26")
    assert ebit.value == Decimal(102) and ebit.status is ValueStatus.AVAILABLE
    assert ebit.provenance.published_at == datetime(2026, 2, 25, tzinfo=UTC)
    assert ebit.provenance.field_reference == f"us-gaap:OperatingIncomeLoss@{NEW_ACCN}"
    assert ebit.provenance.source == FundamentalSource("sec-edgar", CIK)
    assert ebit.period.kind is PeriodKind.FISCAL_YEAR and ebit.period.complete
    [hint] = result.restatements
    assert hint.code == "restated_ebit_FY2025"
    assert (hint.old_value, hint.new_value) == (Decimal(100), Decimal(102))
    assert (hint.old_accession, hint.new_accession) == (OLD_ACCN, NEW_ACCN)
    assert result.report.report_set_id == f"sec-edgar-{NEW_ACCN}"
    assert result.report.revision == NEW_ACCN
    assert result.report.issuer_id == "synthetic-issuer"
    assert {o.report for o in result.observations} == {result.report}


def test_fiscal_label_counts_back_from_the_filing_year():
    # A retailer-style year ending in February belongs to the prior fiscal year.
    result = normalized(OperatingIncomeLoss=[
        fact(1, "2025-02-01", accn=NEW_ACCN, fy=2025, filed="2026-03-20"),
        fact(2, "2026-01-31", accn=NEW_ACCN, fy=2025, filed="2026-03-20"),
    ])
    labels = [o.period.fiscal_label for o in result.observations
              if o.field is FundamentalField.EBIT]
    assert labels == ["FY2025", "FY2024"]  # Newest period first.


def test_same_value_in_a_later_filing_is_no_restatement():
    result = normalized(OperatingIncomeLoss=[
        fact(100, "2025-01-26", filed="2025-02-26", accn=OLD_ACCN, fy=2025),
        fact(100.0, "2025-01-26", filed="2026-02-25", accn=NEW_ACCN, fy=2026),
    ])
    assert result.restatements == ()


def test_conflicting_values_in_one_filing_are_invalid():
    result = normalized(OperatingIncomeLoss=[
        fact(99, "2025-01-26", filed="2025-02-26", accn=OLD_ACCN, fy=2025),
        fact(100, "2025-01-26"), fact(101, "2025-01-26"), fact(130, "2026-01-25"),
    ])
    ebit = observed(result, FundamentalField.EBIT, "2025-01-26")
    assert ebit.status is ValueStatus.INVALID and ebit.value is None
    assert "edgar_conflicting_values" in result.notes
    assert result.restatements == ()  # No single new value to compare with.


def test_fact_filed_after_retrieval_is_left_out():
    result = normalized(OperatingIncomeLoss=[
        fact(100, "2025-01-26", filed="2025-02-26", accn=OLD_ACCN, fy=2025),
        fact(102, "2025-01-26", filed="2026-12-02", accn=NEW_ACCN, fy=2026),
    ])
    assert observed(result, FundamentalField.EBIT, "2025-01-26").value == Decimal(100)
    assert "edgar_filed_after_retrieval" in result.notes


# --- AC4: capex sign ------------------------------------------------------------


def test_capex_is_a_positive_deduction_and_a_negative_fact_is_invalid():
    result = normalized(PaymentsToAcquirePropertyPlantAndEquipment=[
        fact(5000, "2026-01-25"),
        fact(-40, "2025-01-26"),
    ])
    capex = observed(result, FundamentalField.CAPEX, "2026-01-25")
    assert capex.value == Decimal(5000) and capex.status is ValueStatus.AVAILABLE
    assert "positive deduction" in capex.provenance.normalization
    negative = observed(result, FundamentalField.CAPEX, "2025-01-26")
    assert negative.status is ValueStatus.INVALID and negative.value is None
    assert "capex_sign_unexpected" in result.notes


# --- AC5: only annual facts; missing stays missing ------------------------------


def test_quarterly_and_10q_facts_never_become_annual_observations():
    result = normalized(OperatingIncomeLoss=[
        fact(10, "2025-04-27", start="2025-01-27", fp="Q1", form="10-Q"),
        fact(20, "2025-07-27", start="2025-04-28", fp="Q2", form="10-Q"),
        fact(30, "2025-10-26", start="2025-07-28", fp="Q3", form="10-Q"),
        fact(35, "2026-01-25", start="2025-10-27"),  # 10-K quarter note, 91 days.
        fact(99, "2026-01-25", fp="Q3", form="10-Q"),  # Annual length, wrong form.
        fact(98, "2026-01-25", fp="Q3"),
        fact(97, "2026-01-25", form="8-K"),
        fact(90, "2025-01-26", filed="2025-02-26", accn=OLD_ACCN, fy=2025),
    ])
    flows = {o.period.end for o in result.observations if isinstance(o.period, FlowPeriod)}
    assert flows == {date(2025, 1, 26)}
    assert observed(result, FundamentalField.EBIT, "2025-01-26").value == Decimal(90)
    only_quarters = normalized(OperatingIncomeLoss=[
        fact(10, "2025-04-27", start="2025-01-27", fp="Q1", form="10-Q"),
    ])
    assert (only_quarters.status, only_quarters.observations) == ("empty", ())


def test_missing_concept_is_a_missing_observation_never_zero():
    result = normalized(OperatingIncomeLoss=[fact(130, "2026-01-25")])
    for field in (FundamentalField.DEPRECIATION_AMORTIZATION, FundamentalField.CAPEX):
        gap = observed(result, field, "2026-01-25")
        assert gap.status is ValueStatus.MISSING and gap.value is None
        assert gap.provenance.published_at is None
    assert observed(result, FundamentalField.EBIT, "2026-01-25").value == Decimal(130)


# --- D&A fallback and tax-rate suggestion ---------------------------------------


def test_da_fallback_concept_is_used_per_year_and_marked():
    result = normalized(**{
        DA_CONCEPTS[0]: [fact(70, "2026-01-25")],
        DA_CONCEPTS[1]: [fact(60, "2025-01-26"), fact(71, "2026-01-25")],
    })
    preferred = observed(result, FundamentalField.DEPRECIATION_AMORTIZATION, "2026-01-25")
    assert preferred.value == Decimal(70)
    assert "fallback" not in preferred.provenance.normalization
    fallback = observed(result, FundamentalField.DEPRECIATION_AMORTIZATION, "2025-01-26")
    assert fallback.value == Decimal(60)
    assert fallback.provenance.field_reference.startswith(f"us-gaap:{DA_CONCEPTS[1]}@")
    assert "fallback concept" in fallback.provenance.normalization
    assert "fallback_concept_depreciation_amortization" in result.notes


def test_effective_tax_rate_is_only_a_suggestion():
    result = normalized(**{
        "OperatingIncomeLoss": [fact(130, "2026-01-25"), fact(90, "2025-01-26")],
        TAX_CONCEPT: [fact(21, "2026-01-25"), fact(5, "2025-01-26")],
        PRETAX_CONCEPT: [fact(100, "2026-01-25"), fact(-10, "2025-01-26")],
    })
    [suggestion] = result.suggestions
    assert suggestion.field is FundamentalField.OPERATING_TAX_RATE
    assert suggestion.value == Decimal("0.21")
    assert suggestion.period.end == date(2026, 1, 25)
    for end in ("2026-01-25", "2025-01-26"):
        rate = observed(result, FundamentalField.OPERATING_TAX_RATE, end)
        assert rate.status is ValueStatus.MISSING and rate.value is None


# --- schema, identity and failure pass-through ----------------------------------


def test_failed_fetch_passes_its_status_without_numbers():
    fetch = EdgarFetch(RETRIEVED, status="access_restricted")
    result = normalize_company_facts(fetch, issuer_id="i", consolidation_scope="c")
    assert (result.status, result.observations, result.report) == (
        "access_restricted", (), None
    )


@pytest.mark.parametrize("facts, status", [
    (companyfacts("0000000099"), "identity_mismatch"),
    ({"cik": 1234567, "facts": {"dei": {}}}, "empty"),
    ({"cik": 1234567}, "unexpected_schema"),
    ([], "unexpected_schema"),
    ({"cik": 1234567, "facts": {"us-gaap": []}}, "unexpected_schema"),
    ({"cik": 1234567, "facts": {"us-gaap": {"OperatingIncomeLoss": {"units": []}}}},
     "unexpected_schema"),
    ({"cik": 1234567, "facts": {"us-gaap": {}, "dei": []}}, "unexpected_schema"),
    ({"cik": 1234567, "facts": {"us-gaap": {"AssetsCurrent": {"units": {"USD": 1}}}}},
     "unexpected_schema"),
    ({"cik": 1234567, "facts": {"us-gaap": {}, "dei": {
        "EntityCommonStockSharesOutstanding": {"units": {"shares": 1}}}}},
     "unexpected_schema"),
    (companyfacts(OperatingIncomeLoss=[]), "empty"),
])
def test_unusable_company_facts_withhold_every_number(facts, status):
    fetch = EdgarFetch(RETRIEVED, cik=CIK, facts=facts)
    result = normalize_company_facts(fetch, issuer_id="i", consolidation_scope="c")
    assert result.status == status
    assert result.observations == () and result.suggestions == ()


def test_malformed_facts_are_skipped_with_a_note():
    broken = fact(1, "2026-01-25")
    broken["val"] = "1"
    result = normalized(OperatingIncomeLoss=[
        broken, "junk", {**fact(2, "2026-01-25"), "fy": None}, fact(130, "2025-01-26"),
    ])
    assert "edgar_fact_malformed" in result.notes
    assert [o.period.end for o in result.observations
            if o.field is FundamentalField.EBIT] == [date(2025, 1, 26)]


def test_negative_da_is_invalid_not_a_number():
    result = normalized(**{DA_CONCEPTS[0]: [fact(-5, "2026-01-25")]})
    da = observed(result, FundamentalField.DEPRECIATION_AMORTIZATION, "2026-01-25")
    assert da.status is ValueStatus.INVALID and da.value is None


# --- #150: balance sheet at the bridge date, share count ------------------------

BRIDGE = date(2026, 9, 26)
FILED = "2026-11-20"
COVER_DATE = "2026-11-13"


def bridge_facts(dei=None, **values):
    """A 10-K for the year ending ``BRIDGE`` with instant facts at that date."""
    concepts = {name: [instant(v, BRIDGE.isoformat(), filed=FILED)]
                for name, v in values.items()}
    return normalized(
        dei=dei,
        OperatingIncomeLoss=[fact(130, BRIDGE.isoformat(), filed=FILED)],
        **concepts,
    )


def bridge_obs(result, field):
    (obs,) = [o for o in result.observations if o.field is field]
    return obs


NWC_INPUTS = {"AssetsCurrent": 500, "CashAndCashEquivalentsAtCarryingValue": 120,
              "LiabilitiesCurrent": 300, "DebtCurrent": 50}


def test_operating_nwc_uses_the_same_definition_as_the_yfinance_path():
    obs = bridge_obs(bridge_facts(**NWC_INPUTS), FundamentalField.OPERATING_NWC)
    assert obs.value == Decimal(130)  # (500 - 120) - (300 - 50)
    assert obs.status is ValueStatus.AVAILABLE
    assert obs.period == InstantPeriod(BRIDGE)
    assert obs.unit.currency == "USD"
    assert set(obs.provenance.field_reference.split("+")) == {
        f"us-gaap:{c}@{NEW_ACCN}" for c in NWC_INPUTS}
    assert obs.provenance.published_at == datetime(2026, 11, 20, tzinfo=UTC)
    assert "current liabilities - current debt" in obs.provenance.normalization


def test_short_term_investments_count_as_liquidity_and_the_first_concept_wins():
    with_sti = bridge_facts(**NWC_INPUTS, ShortTermInvestments=30)
    assert bridge_obs(with_sti, FundamentalField.OPERATING_NWC).value == Decimal(100)
    marketable = bridge_facts(**NWC_INPUTS, MarketableSecuritiesCurrent=30)
    assert bridge_obs(marketable, FundamentalField.OPERATING_NWC).value == Decimal(100)
    both = bridge_facts(**NWC_INPUTS, ShortTermInvestments=30,
                        MarketableSecuritiesCurrent=999)
    assert bridge_obs(both, FundamentalField.OPERATING_NWC).value == Decimal(100)


def test_current_debt_prefers_debt_current_over_its_long_term_part():
    inputs = {**NWC_INPUTS, "DebtCurrent": 50, "LongTermDebtCurrent": 20}
    assert bridge_obs(bridge_facts(**inputs), FundamentalField.OPERATING_NWC
                      ).value == Decimal(130)
    fallback = {**inputs}
    del fallback["DebtCurrent"]
    assert bridge_obs(bridge_facts(**fallback), FundamentalField.OPERATING_NWC
                      ).value == Decimal(100)  # (500 - 120) - (300 - 20) = 100


def test_operating_nwc_may_be_negative():
    inputs = {**NWC_INPUTS, "AssetsCurrent": 200}
    obs = bridge_obs(bridge_facts(**inputs), FundamentalField.OPERATING_NWC)
    assert obs.value == Decimal(-170) and obs.status is ValueStatus.AVAILABLE


@pytest.mark.parametrize("dropped", list(NWC_INPUTS))
def test_one_missing_nwc_component_makes_the_nwc_missing(dropped):
    inputs = {k: v for k, v in NWC_INPUTS.items() if k != dropped}
    obs = bridge_obs(bridge_facts(**inputs), FundamentalField.OPERATING_NWC)
    assert obs.status is ValueStatus.MISSING and obs.value is None
    assert dropped in obs.provenance.raw_definition


DEBT_INPUTS = {"LongTermDebtNoncurrent": 1000, "LongTermDebtCurrent": 100,
               "FinanceLeaseLiability": 20}


def test_financial_debt_adds_finance_leases_but_never_operating_leases():
    result = bridge_facts(**DEBT_INPUTS, OperatingLeaseLiability=300)
    debt = bridge_obs(result, FundamentalField.FINANCIAL_DEBT)
    assert debt.value == Decimal(1120) and debt.period == InstantPeriod(BRIDGE)
    assert "OperatingLease" not in debt.provenance.field_reference
    assert "operating_lease_not_in_debt" in result.notes


def test_financial_debt_without_a_finance_lease_names_only_the_reported_parts():
    inputs = {k: v for k, v in DEBT_INPUTS.items() if k != "FinanceLeaseLiability"}
    result = bridge_facts(**inputs)
    debt = bridge_obs(result, FundamentalField.FINANCIAL_DEBT)
    assert debt.value == Decimal(1100)
    assert "FinanceLeaseLiability" not in debt.provenance.field_reference
    assert "operating_lease_not_in_debt" not in result.notes


@pytest.mark.parametrize("concept", [
    "OperatingLeaseLiabilityNoncurrent", "OperatingLeaseLiabilityCurrent"])
def test_operating_lease_parts_also_raise_the_hint(concept):
    result = bridge_facts(**DEBT_INPUTS, **{concept: 5})
    assert "operating_lease_not_in_debt" in result.notes
    assert bridge_obs(result, FundamentalField.FINANCIAL_DEBT).value == Decimal(1120)


@pytest.mark.parametrize("dropped", ["LongTermDebtNoncurrent", "LongTermDebtCurrent"])
def test_financial_debt_needs_long_term_and_current_debt(dropped):
    inputs = {k: v for k, v in DEBT_INPUTS.items() if k != dropped}
    obs = bridge_obs(bridge_facts(**inputs), FundamentalField.FINANCIAL_DEBT)
    assert obs.status is ValueStatus.MISSING and obs.value is None


def test_negative_debt_or_claims_are_invalid_not_numbers():
    debt = bridge_obs(
        bridge_facts(LongTermDebtNoncurrent=-500, LongTermDebtCurrent=100),
        FundamentalField.FINANCIAL_DEBT)
    claim = bridge_obs(bridge_facts(MinorityInterest=-7), FundamentalField.MINORITY_CLAIMS)
    for obs in (debt, claim):
        assert obs.status is ValueStatus.INVALID and obs.value is None


def test_minority_and_preferred_claims_are_reported_or_missing_never_zero():
    result = bridge_facts(MinorityInterest=40)
    minority = bridge_obs(result, FundamentalField.MINORITY_CLAIMS)
    assert minority.value == Decimal(40) and minority.period == InstantPeriod(BRIDGE)
    preferred = bridge_obs(result, FundamentalField.PREFERRED_CLAIMS)
    assert preferred.status is ValueStatus.MISSING and preferred.value is None
    assert preferred.provenance.field_reference == "us-gaap:PreferredStockValue"
    reported = bridge_facts(PreferredStockValue=8)
    assert bridge_obs(reported, FundamentalField.PREFERRED_CLAIMS).value == Decimal(8)
    assert bridge_obs(reported, FundamentalField.MINORITY_CLAIMS
                      ).status is ValueStatus.MISSING


def test_only_annual_facts_at_the_bridge_date_are_used():
    concept = "MinorityInterest"
    result = normalized(
        OperatingIncomeLoss=[fact(130, BRIDGE.isoformat(), filed=FILED)],
        **{concept: [
            instant(1, "2025-09-27", filed=FILED),  # Prior year-end comparative.
            instant(2, BRIDGE.isoformat(), filed="2026-08-01", fp="Q3", form="10-Q"),
            instant(3, BRIDGE.isoformat(), filed="2027-01-05", accn="late"),  # Future.
            instant(4, BRIDGE.isoformat(), filed=FILED, accn="newest"),
            instant(5, BRIDGE.isoformat(), filed="2026-11-01", accn="older"),
        ]},
    )
    assert bridge_obs(result, FundamentalField.MINORITY_CLAIMS).value == Decimal(4)
    assert "edgar_filed_after_retrieval" in result.notes


def test_conflicting_balance_values_in_one_filing_are_invalid():
    result = normalized(
        OperatingIncomeLoss=[fact(130, BRIDGE.isoformat(), filed=FILED)],
        MinorityInterest=[instant(1, BRIDGE.isoformat(), filed=FILED),
                          instant(2, BRIDGE.isoformat(), filed=FILED)],
    )
    obs = bridge_obs(result, FundamentalField.MINORITY_CLAIMS)
    assert obs.status is ValueStatus.INVALID and obs.value is None
    assert "edgar_conflicting_values" in result.notes


def test_share_count_keeps_its_own_cover_date():
    result = bridge_facts(dei=[instant(24_100_000_000, COVER_DATE, filed=FILED)])
    shares = bridge_obs(result, FundamentalField.OUTSTANDING_SHARES)
    assert shares.value == Decimal(24_100_000_000)
    assert shares.period == CurrentSharesPeriod(date(2026, 11, 13), SPLIT_BASIS_UNVERIFIED)
    assert shares.unit.kind.value == "shares"
    assert shares.provenance.field_reference == (
        f"dei:EntityCommonStockSharesOutstanding@{NEW_ACCN}")
    assert shares.provenance.published_at == datetime(2026, 11, 20, tzinfo=UTC)


def test_missing_dei_share_count_is_missing_never_zero():
    shares = bridge_obs(bridge_facts(), FundamentalField.OUTSTANDING_SHARES)
    assert shares.status is ValueStatus.MISSING and shares.value is None
    assert shares.provenance.field_reference == "dei:EntityCommonStockSharesOutstanding"


def test_latest_annual_cover_count_wins_and_quarter_covers_are_ignored():
    result = bridge_facts(dei=[
        instant(900, "2025-11-14", filed="2025-11-20", accn=OLD_ACCN, fy=2025),
        instant(1_000, COVER_DATE, filed=FILED),
        instant(2_000, "2027-01-20", filed="2026-11-25", fp="Q1", form="10-Q"),
    ])
    shares = bridge_obs(result, FundamentalField.OUTSTANDING_SHARES)
    assert shares.value == Decimal(1_000)
    assert shares.period.as_of == date(2026, 11, 13)


@pytest.mark.parametrize("entries", [
    [instant(10, COVER_DATE, filed=FILED), instant(20, COVER_DATE, filed=FILED)],
    [instant(0, COVER_DATE, filed=FILED)],
])
def test_ambiguous_or_nonpositive_share_count_is_invalid(entries):
    shares = bridge_obs(bridge_facts(dei=entries), FundamentalField.OUTSTANDING_SHARES)
    assert shares.status is ValueStatus.INVALID and shares.value is None


# --- #150: reconciliation with yfinance ---------------------------------------


def yfinance_result(ebit=100, **balance_rows):
    """yfinance normalization with USD statements; EBIT of the newest year given."""
    info = {**yf.INFO, "currency": "USD", "financialCurrency": "USD"}
    return normalize_statements(
        yf.make_identity("USD"),
        yf.statements(
            info=info,
            annual_income=yf.income(**{"Operating Income": [ebit, 140, 130, 120]}),
            annual_balance=yf.balance(**balance_rows),
            annual_cashflow=yf.cashflow(),
        ),
        ProviderExpectation("USD", 12, 31),
    )


def edgar_result(ebit):
    return normalized(
        OperatingIncomeLoss=[fact(ebit, "2024-12-31", filed="2025-02-25", fy=2024)])


@pytest.mark.parametrize("edgar_ebit, expected", [
    (102, True),     # 2 / 102 = 1.96 %
    (100.5, False),  # 0.5 / 100.5 = 0.50 %
    (-100, True),    # A sign flip is a full deviation.
    (100, False),
])
def test_ebit_deviation_above_one_percent_is_a_source_mismatch(edgar_ebit, expected):
    mismatches = reconcile_sources(edgar_result(edgar_ebit), yfinance_result(ebit=100))
    assert bool(mismatches) is expected
    if expected:
        [mismatch] = mismatches
        assert mismatch.code == "source_mismatch_ebit"
        assert (mismatch.edgar_value, mismatch.yfinance_value) == (
            Decimal(str(edgar_ebit)), Decimal(100))
        assert mismatch.period.end == date(2024, 12, 31)
        assert mismatch.deviation > SOURCE_TOLERANCE


def test_deviation_is_measured_against_the_larger_absolute_value():
    [mismatch] = reconcile_sources(edgar_result(102), yfinance_result(ebit=100))
    assert mismatch.deviation == Decimal(2) / Decimal(102)
    # Exactly 1 % of the larger value is still within the tolerance.
    assert reconcile_sources(edgar_result(100), yfinance_result(ebit=99)) == ()


def test_balance_fields_are_compared_at_the_same_date():
    edgar = normalized(
        OperatingIncomeLoss=[fact(150e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        AssetsCurrent=[instant(300e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        CashAndCashEquivalentsAtCarryingValue=[
            instant(100e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        LiabilitiesCurrent=[instant(200e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        DebtCurrent=[instant(50e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        LongTermDebtNoncurrent=[
            instant(90e6, "2024-12-31", filed="2025-02-25", fy=2024)],
        LongTermDebtCurrent=[instant(50e6, "2024-12-31", filed="2025-02-25", fy=2024)],
    )
    # yfinance: NWC (300 - 100) - (200 - 50) = 50 million, total debt 120 million.
    mismatches = reconcile_sources(edgar, yfinance_result(ebit=150e6))
    assert [m.code for m in mismatches] == ["source_mismatch_financial_debt"]
    assert mismatches[0].edgar_value == Decimal(140_000_000)  # 90 + 50
    assert mismatches[0].yfinance_value == Decimal(120_000_000)
    assert mismatches[0].period == InstantPeriod(date(2024, 12, 31))


@pytest.mark.parametrize("edgar_end, expected", [
    ("2024-12-28", ["source_mismatch_ebit"]),  # 52/53-week year, dated 31 Dec at yfinance.
    ("2024-12-20", []),  # 11 days off: another period, as in the yfinance path.
])
def test_period_ends_match_within_the_yfinance_tolerance(edgar_end, expected):
    edgar = normalized(
        OperatingIncomeLoss=[fact(102, edgar_end, filed="2025-02-25", fy=2024)])
    mismatches = reconcile_sources(edgar, yfinance_result(ebit=100))
    assert [m.code for m in mismatches] == expected
    assert all(m.period.end == date.fromisoformat(edgar_end) for m in mismatches)


def test_pairs_without_a_counterpart_or_a_common_unit_stay_silent():
    other_year = normalized(
        OperatingIncomeLoss=[fact(200, "2023-06-30", filed="2024-02-25", fy=2023)])
    assert reconcile_sources(other_year, yfinance_result(ebit=100)) == ()
    eur = normalize_statements(yf.make_identity(), yf.statements(),
                               ProviderExpectation("EUR", 12, 31))
    assert reconcile_sources(edgar_result(102), eur) == ()
    failed = normalize_company_facts(
        EdgarFetch(RETRIEVED, status="empty"), issuer_id="i", consolidation_scope="c")
    assert reconcile_sources(failed, yfinance_result()) == ()


def test_reconcile_sources_rejects_foreign_types():
    with pytest.raises(TypeError):
        reconcile_sources(None, yfinance_result())
    with pytest.raises(TypeError):
        reconcile_sources(edgar_result(100), None)
    assert isinstance(
        reconcile_sources(edgar_result(102), yfinance_result(ebit=100))[0], SourceMismatch)


SUBMISSIONS = "https://data.sec.gov/submissions/CIK0001234567.json"


def filing(form="8-K", filed="2026-11-12", items="", *, sequence=12, **fields):
    """Make one synthetic row in the SEC's recent-filings columns."""
    return {
        "form": form,
        "filingDate": filed,
        "items": items,
        "accessionNumber": f"0001234567-26-{sequence:06}",
        "primaryDocument": "synthetic-filing.htm",
        **fields,
    }


def submissions(*rows):
    """Transpose rows into the synthetic Submissions response."""
    return {"filings": {"recent": {key: [row[key] for row in rows] for key in filing()}}}


def test_filing_events_classify_one_8k_and_build_the_exact_archive_link():
    """AC1 checks critical item precedence, the original items and request headers."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions(
        filing(items="5.02,9.01"),
    )})
    events, status = edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED)
    assert status is None
    assert events == (edgar.FilingEvent(
        date(2026, 11, 12), "8-K", ("5.02", "9.01"),
        "Wechsel in Führung oder Aufsichtsgremium (Item 5.02)", True,
        "https://www.sec.gov/Archives/edgar/data/1234567/000123456726000012/synthetic-filing.htm",
    ),)
    assert [(url, headers) for url, headers, _ in fetcher.calls] == [
        (TICKERS_URL, {"User-Agent": AGENT}), (SUBMISSIONS, {"User-Agent": AGENT}),
    ]


@pytest.mark.parametrize(
    "form,items,label,critical",
    [
        ("NT 10-Q", "", "Quartalsbericht verspätet", True),
        ("NT 10-K", "", "Jahresbericht verspätet", True),
        ("10-K/A", "", "Jahresbericht geändert", True),
        ("10-Q/A", "", "Quartalsbericht geändert", True),
        ("10-K", "", "Jahresbericht", False),
        ("10-Q", "", "Quartalsbericht", False),
        ("8-K", "1.03", "Insolvenz oder Zwangsverwaltung (Item 1.03)", True),
        ("8-K", "2.06", "Wesentliche Wertminderungen (Item 2.06)", True),
        ("8-K", "4.01", "Wechsel des Abschlussprüfers (Item 4.01)", True),
        ("8-K", "4.02, 5.02, 9.01", "Frühere Abschlüsse oder Prüfberichte nicht verlässlich "
         "(Item 4.02) / Wechsel in Führung oder Aufsichtsgremium (Item 5.02)", True),
        ("8-K", "2.02, 9.01", "Ergebnisse und Finanzlage (Item 2.02) / Abschlüsse und Anlagen (Item 9.01)", False),
        ("8-K", "9.99", "9.99", False),
        ("8-K", "", "Ad-hoc-Meldung", False),
    ],
)
def test_filing_events_classify_forms_and_items(form, items, label, critical):
    """AC2 checks amended and late forms plus normal and critical item labels."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions(filing(form, items=items))})
    (event,), status = edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED)
    assert status is None
    assert (event.label, event.critical) == (label, critical)


def test_filing_events_include_window_boundaries_and_exclude_future_and_other_forms():
    """AC3 checks inclusive dates in UTC and ignores filings outside the scope."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions(
        filing(filed="2025-12-01", sequence=1),
        filing(filed="2026-12-02", sequence=2),
        filing("20-F", filed="2026-12-01", sequence=3),
        filing(filed="2025-11-30", sequence=4),
        filing(filed="2026-12-01", sequence=5),
    )})
    # Dec 2 in the caller's timezone is still Dec 1 UTC.
    now = datetime(2026, 12, 2, 1, tzinfo=timezone(timedelta(hours=2)))
    events, status = edgar.filing_events("SYNT", AGENT, fetcher, now)
    assert status is None
    assert [event.filing_date for event in events] == [date(2026, 12, 1), date(2025, 12, 1)]


def test_filing_events_limit_is_applied_after_sorting_newest_first():
    """AC3 checks the row cap with input ordered from oldest to newest."""
    start = date(2026, 9, 1)
    days = [(start + timedelta(days=i)) for i in range(55)]
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions(
        *(filing(filed=day.isoformat(), sequence=i) for i, day in enumerate(days))
    )})
    events, status = edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED)
    assert status is None
    assert [event.filing_date for event in events] == days[-1:-51:-1]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"filings": {"recent": {"form": ["8-K"]}}},
        {"filings": {"recent": dict(filing(), form="8-K")}},
        {"filings": {"recent": submissions(filing())["filings"]["recent"] | {"items": []}}},
        submissions(filing(form=None)),
        submissions(filing(filed="2026-13-01")),
        submissions(filing(items=None)),
        submissions(filing(items="5.02<script>")),
        submissions(filing(accessionNumber="000123456726000012")),
        submissions(filing(primaryDocument="../untrusted.htm")),
    ],
)
def test_invalid_submissions_are_reported_without_events(payload):
    """Broken columns and unsafe link components cannot be displayed."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: payload})
    assert edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED) == (
        (), "unexpected_schema",
    )


def test_filing_events_empty_result_is_distinct_from_coverage_and_transport_failures():
    """A missing configuration, CIK or response yields a sanitized reason."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions()})
    assert edgar.filing_events("SYNT", None, fetcher, RETRIEVED) == ((), "edgar_user_agent_missing")
    assert fetcher.calls == []
    assert edgar.filing_events("UNKNOWN", AGENT, fetcher, RETRIEVED) == ((), "edgar_cik_not_found")
    assert [url for url, _, _ in fetcher.calls] == [TICKERS_URL]
    assert edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED) == ((), None)
    fetcher.answers[SUBMISSIONS] = TimeoutError("synthetic transport details")
    assert edgar.filing_events("SYNT", AGENT, fetcher, RETRIEVED) == ((), "timeout")


@pytest.mark.parametrize("exchange,equity_form,status,sec_requests", [
    ("NYQ", None, "edgar_equity_form_unknown", 0),
    ("NYQ", EquityForm.ADR, "edgar_adr_unsupported", 0),
    ("NYQ", EquityForm.SHARE, None, 2),
    ("GER", None, "edgar_us_only", 0),
])
def test_live_fetch_requests_filings_only_for_a_verified_us_share(
    monkeypatch, exchange, equity_form, status, sec_requests,
):
    """Ticker list and submissions are requested only for a verified US common share."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions()})
    monkeypatch.setattr(edgar, "_http_get", fetcher)
    edgar._daily_filing_events.cache_clear()

    def ticker(symbol):
        """Offer matching listing metadata and one bar; every other resource fails."""
        bars = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-11-30"]))
        info = {"symbol": symbol, "exchange": exchange, "currency": "USD", "quoteType": "EQUITY"}
        return SimpleNamespace(info=info, history=lambda **kwargs: bars)

    company = Company("Synthetic", "SYNT", exchange, "USD", ("Watchlist",), "watchlist:2",
                      Decimal(1), equity_form)
    bundle = data.fetch(company, sec_user_agent=AGENT, ticker_factory=ticker, clock=lambda: RETRIEVED)
    edgar._daily_filing_events.cache_clear()
    assert len(fetcher.calls) == sec_requests
    assert bundle["errors"].get("sec_events") == status


def test_default_filing_events_cache_expires_on_the_next_utc_day(monkeypatch):
    """The live path caches both requests by symbol and UTC date."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions(
        filing(filed="2026-12-02"),
    )})
    monkeypatch.setattr(edgar, "_http_get", fetcher)
    assert edgar.filing_events("SYNT", AGENT, now=RETRIEVED) == ((), None)
    assert edgar.filing_events("SYNT", AGENT, now=RETRIEVED + timedelta(hours=1)) == ((), None)
    assert len(fetcher.calls) == 2
    (event,), status = edgar.filing_events("SYNT", AGENT, now=RETRIEVED + timedelta(days=1))
    assert status is None and event.filing_date == date(2026, 12, 2)
    assert len(fetcher.calls) == 4
    edgar._daily_filing_events.cache_clear()


def test_filing_events_allows_independent_retrieval_without_a_snapshot_time():
    """Standalone callers can let the SEC client use the current UTC day."""
    fetcher = FakeFetcher({TICKERS_URL: TICKERS, SUBMISSIONS: submissions()})
    assert edgar.filing_events("SYNT", AGENT, fetcher) == ((), None)
