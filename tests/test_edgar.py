"""SEC EDGAR client and annual flow normalization (#149), synthetic JSON only."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
import requests

from portfolio_dashboard import edgar
from portfolio_dashboard.edgar import (
    COMPANYFACTS_URL,
    DA_CONCEPTS,
    PRETAX_CONCEPT,
    TAX_CONCEPT,
    TICKERS_URL,
    EdgarClient,
    EdgarFetch,
    RequestThrottle,
    find_cik,
    normalize_company_facts,
)
from portfolio_dashboard.fundamentals import (
    FundamentalField,
    FundamentalSource,
    PeriodKind,
)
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


def companyfacts(cik=CIK, **concepts):
    return {
        "cik": int(cik),
        "entityName": "Synthetic Issuer",
        "facts": {"us-gaap": {
            name: {"label": name, "units": {"USD": entries}}
            for name, entries in concepts.items()
        }},
    }


def normalized(**concepts):
    fetch = EdgarFetch(RETRIEVED, cik=CIK, facts=companyfacts(**concepts))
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
    assert {o.period.end for o in result.observations} == {date(2025, 1, 26)}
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
