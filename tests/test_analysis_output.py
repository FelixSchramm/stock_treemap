"""Output contract and validator of the LLM analysis (#154), synthetic bundle only."""

import ast
import copy
import json
import re
import sys
import time
import timeit
from pathlib import Path

import pytest
from test_analysis_bundle import demo_fact_bundle

from portfolio_dashboard import analysis_output
from portfolio_dashboard.analysis_output import (
    Finding,
    extract_numbers,
    validate_output,
)

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "stock-analysis" / "SKILL.md"
EBIT = {
    "id": "fund.ebit.FY2026", "value": 21950000000, "unit": "USD", "period": None,
    "source": "sec-edgar", "as_of": "2026-10-31T12:00:00+00:00",
}


@pytest.fixture(scope="module")
def bundle() -> dict:
    bundle = demo_fact_bundle()
    bundle["sections"]["fundamentals"].append(EBIT)
    return bundle


@pytest.fixture
def example() -> dict:
    """:return: a fresh copy of the JSON example in SKILL.md."""
    text = SKILL.read_text(encoding="utf-8")
    return json.loads(re.search(r"```json\n(.*?)```", text, re.DOTALL).group(1))


def codes(findings) -> list[str]:
    return [finding.code for finding in findings]


def test_validator_accepts_the_skill_example(example, bundle):
    """AC3: the full example from SKILL.md is valid against the synthetic bundle."""
    assert validate_output(example, bundle) == ()


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ({"text": "Ohne Zahl.", "fact_ids": ["fund.ebit.FY1999"], "urls": []},
         Finding("unknown_fact_id", "summary[0]", "fund.ebit.FY1999")),
        ({"text": "Ohne Beleg.", "fact_ids": [], "urls": []},
         Finding("uncited_statement", "summary[0]")),
        ({"text": "Ohne Beleg."}, Finding("uncited_statement", "summary[0]")),
        ({"text": "Quelle.", "urls": ["http://example.com/a"]},
         Finding("insecure_url", "summary[0]", "http://example.com/a")),
        ({"text": "Quelle.", "urls": ["ftp://example.com/a"]},
         Finding("invalid_url", "summary[0]", "ftp://example.com/a")),
        ({"text": "Quelle.", "urls": ["https://[broken"]},
         Finding("invalid_url", "summary[0]", "https://[broken")),
        ({"text": "  ", "urls": ["https://example.com"]},
         Finding("invalid_statement", "summary[0]", "text is required")),
        ({"text": "Text", "fact_ids": "fund.ebit.FY2026"},
         Finding("invalid_statement", "summary[0]", "fact_ids/urls: lists of text")),
    ],
)
def test_validator_rejects_bad_citations(example, bundle, statement, expected):
    """AC3: unknown fact id, missing citation and insecure URL are rejected."""
    example["summary"] = [statement]
    findings = validate_output(example, bundle)
    assert findings == (expected,)
    assert expected.blocking


def test_number_matching_a_cited_fact_within_half_a_percent(example, bundle):
    """AC4: 22,0 Mrd. matches 21 950 000 000 (0.23 %), 25 Mrd. does not."""
    cite = {"fact_ids": ["fund.ebit.FY2026"], "urls": []}
    example["summary"] = [{"text": "EBIT von 22,0 Mrd. USD", **cite}]
    assert validate_output(example, bundle) == ()
    example["summary"] = [{"text": "EBIT von 25 Mrd. USD", **cite}]
    assert validate_output(example, bundle) == (
        Finding("unverified_number", "summary[0]", "25"),
    )


def test_number_backed_only_by_a_url_is_marked_not_rejected(example, bundle):
    example["events"] = [
        {"text": "Der Auftrag umfasst 4,2 Mrd. USD.", "fact_ids": [],
         "urls": ["https://example.com/news"]}
    ]
    findings = validate_output(example, bundle)
    assert findings == (Finding("web_sourced_number", "events[0]", "4,2"),)
    assert not findings[0].blocking


def test_number_without_any_fact_value_is_unverified(example, bundle):
    # A cited text fact offers no number to match.
    example["summary"] = [{"text": "Drei Meldungen, 2 davon kritisch.",
                           "fact_ids": ["sec.event.1"]}]
    assert codes(validate_output(example, bundle)) == ["unverified_number"]


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("EBIT von 22,0 Mrd. USD", [{22e9}]),
        ("1.234,5 und 1,234.5", [{1234.5}, {1234.5}]),
        ("1.234.567 Aktien", [{1234567.0}]),
        ("1.234 Mio.", [{1.234e6, 1234e6}]),
        ("0,123", [{0.123}]),
        ("12,3 %", [{12.3, 0.123}]),
        ("12,3%", [{12.3, 0.123}]),
        ("12 Prozent", [{12.0, 0.12}]),
        ("22bn und 5m und 3k und 2tn", [{22e9}, {5e6}, {3e3}, {2e12}]),
        ("4 Bio. EUR und 7 Tsd.", [{4e12}, {7e3}]),
        ("KGV 31x", [{31.0}]),
        ("8–12 % und 5 bis 7 Mio.", [{8.0, 0.08}, {12.0, 0.12}, {5e6}, {7e6}]),
        ("−2,0 Mrd. Verlust", [{2e9}]),
        # A hyphenated scale or percent word is an amount, not a name like 10-K.
        ("ein 40-Milliarden-Programm, ein 30-Prozent-Anteil, ein 3-Mrd.-Deal",
         [{40e9}, {30.0, 0.3}, {3e9}]),
    ],
)
def test_extract_numbers_reads_german_and_english_formats(text, values):
    found = [sorted(candidates) for _, candidates in extract_numbers(text)]
    assert found == [pytest.approx(sorted(expected)) for expected in values]


@pytest.mark.parametrize(
    "text",
    [
        "Im Jahr 2025 und 1999",
        "Am 31.12.2025, 2025-12-31, 12/31/2025, 31. Dezember und December 31, 2025",
        "10-K, 8-K, 10-Q, 20-F, Q3, FY2025, H1, COVID-19, S-1, 1st, 5G, 2026e",
        "52-Wochen-Hoch und 10-Jahres-Plan",
        "Item 5.02 und Items 2.02",
    ],
)
def test_years_dates_and_glued_tokens_are_not_numbers(text):
    assert list(extract_numbers(text)) == []


def test_malformed_number_cannot_match():
    assert list(extract_numbers("Version 1.2.3")) == [("1.2.3", set())]


def test_number_beyond_the_integer_digit_limit_is_a_finding(example, bundle):
    digits = "9" * 5000  # int() raises above 4300 digits.
    example["summary"] = [{"text": digits, "fact_ids": ["fund.ebit.FY2026"]}]
    assert validate_output(example, bundle) == (
        Finding("unverified_number", "summary[0]", digits),
    )


def test_long_statement_of_numbers_is_validated_in_linear_time(example, bundle):
    """#350: with 8 times the length, linear run time grows about 8-fold, quadratic about 64-fold."""

    def best_time(size: int) -> float:
        example["summary"] = [{"text": "1 " * (size // 2), "fact_ids": ["fund.ebit.FY2026"]}]
        assert len(validate_output(example, bundle)) == size // 2  # Every number is checked.
        # CPU time: other test processes must not count.
        return min(timeit.repeat(
            lambda: validate_output(example, bundle), timer=time.process_time, number=1, repeat=3
        ))

    # The wide gap keeps slow or noisy CI machines from failing the test.
    assert best_time(128 * 1024) < 24 * best_time(16 * 1024)


def test_repeated_citations_are_compared_once_per_value(example, bundle, monkeypatch):
    """#407: numbers x repeated citations would take quadratic time."""
    compared = []
    matches = analysis_output._matches
    monkeypatch.setattr(
        analysis_output,
        "_matches",
        lambda values, facts: compared.append(len(facts)) or matches(values, facts),
    )
    example["summary"] = [{
        "text": "EBIT 22,0 Mrd., Umsatz 220 Mrd. und 7 Werke.",
        "fact_ids": ["fund.ebit.FY2026", "revenue.FY2026", "sec.unknown"] * 1000,
    }]
    assert validate_output(example, bundle) == (
        *[Finding("unknown_fact_id", "summary[0]", "sec.unknown")] * 1000,
        Finding("unverified_number", "summary[0]", "7"),
    )
    assert compared[:3] == [2, 2, 2]  # The summary is checked first.


def drivers(example: dict) -> dict:
    """:return: the base driver set with a rationale that repeats no driver value."""
    base = example["scenario_drivers"]["base"]
    base["rationale"]["text"] = "Wachstum nahe dem letzten Umsatzplus."
    return base


def test_driver_bounds_reject_wacc_and_growth(example, bundle):
    """AC5: WACC 0.25 is out of bounds; g 0.05 with WACC 0.04 is not below WACC."""
    drivers(example)["wacc"] = 0.25
    assert codes(validate_output(example, bundle)) == ["driver_out_of_bounds_wacc"]
    drivers(example).update(wacc=0.04, terminal_growth=0.05)
    assert codes(validate_output(example, bundle)) == ["growth_not_below_wacc"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"terminal_growth": -0.01}, ["driver_out_of_bounds_terminal_growth"]),
        ({"sustainable_roic": 0.025}, ["roic_not_above_growth"]),
        ({"ebit_margin": [0.3, 0.3, 1.2, 0.3, 0.3]}, ["driver_out_of_bounds_ebit_margin"]),
        ({"tax_rate": 1.0}, ["driver_out_of_bounds_tax_rate"]),
        ({"capex_pct_revenue": -0.1}, ["driver_out_of_bounds_capex_pct_revenue"]),
        ({"revenue_growth": [-1.0, 0, 0, 0, 0]}, ["driver_out_of_bounds_revenue_growth"]),
        ({"revenue_growth": [0.08, 0.08]}, ["invalid_driver"]),
        ({"wacc": "0.09"}, ["invalid_driver"]),
        ({"wacc": True}, ["invalid_driver"]),
        ({"wacc": 10**400}, ["invalid_driver"]),
        ({"revenue_growth": [-(10**400), 0, 0, 0, 0]}, ["invalid_driver"]),
        ({"investment_phase_reason": ""}, ["invalid_driver"]),
        ({"rationale": None}, ["invalid_statement"]),
    ],
)
def test_driver_rules(example, bundle, change, expected):
    drivers(example).update(change)
    assert codes(validate_output(example, bundle)) == expected


def test_missing_driver_and_scenario(example, bundle):
    del drivers(example)["nwc_pct_revenue_change"]
    del drivers(example)["investment_phase_reason"]
    del example["scenario_drivers"]["optimistic"]
    assert validate_output(example, bundle) == (
        Finding("missing_driver", "scenario_drivers.base.nwc_pct_revenue_change"),
        Finding("missing_driver", "scenario_drivers.base.investment_phase_reason"),
        Finding("missing_scenario", "scenario_drivers.optimistic"),
    )


def test_rationale_may_repeat_own_drivers_but_no_other_number(example, bundle):
    base = example["scenario_drivers"]["base"]
    base["rationale"]["text"] = "WACC 9 %, Marge 32 %, Endwachstum 2,5 %."
    assert validate_output(example, bundle) == ()
    base["investment_phase_reason"] = "Rechenzentren für 40 Mrd. USD"
    assert validate_output(example, bundle) == (
        Finding("unverified_number", "scenario_drivers.base.investment_phase_reason", "40"),
    )


def test_output_structure(example, bundle):
    assert codes(validate_output([], bundle)) == ["invalid_output"]
    broken = copy.deepcopy(example)
    del broken["risks"]
    broken["events"] = {"text": "x"}
    broken["schema_version"] = 3
    assert codes(validate_output(broken, bundle)) == [
        "unsupported_schema_version", "missing_section", "invalid_section",
    ]
    del example["scenario_drivers"]
    assert codes(validate_output(example, bundle)) == ["missing_section"]
    example["scenario_drivers"] = []
    assert codes(validate_output(example, bundle)) == ["invalid_section"]


def test_v2_requires_opportunities_and_applies_risk_citation_rules(example, bundle):
    """AC1 (#538): schema v2 requires opportunities with the same citation rules as risks."""
    assert example["schema_version"] == 2
    assert validate_output(example, bundle) == ()

    missing = copy.deepcopy(example)
    del missing["opportunities"]
    assert validate_output(missing, bundle) == (Finding("missing_section", "opportunities"),)

    unknown = copy.deepcopy(example)
    unknown["opportunities"] = [
        {"text": "Wachstumschance ohne Beleg.", "fact_ids": ["fund.ebit.FY1999"], "urls": []}
    ]
    assert validate_output(unknown, bundle) == (
        Finding("unknown_fact_id", "opportunities[0]", "fund.ebit.FY1999"),
    )

    web_only = copy.deepcopy(example)
    web_only["opportunities"] = [
        {"text": "Neuer Markt bringt 3,5 Mrd. USD.", "fact_ids": [], "urls": ["https://example.com/opp"]}
    ]
    findings = validate_output(web_only, bundle)
    assert findings == (Finding("web_sourced_number", "opportunities[0]", "3,5"),)
    assert not findings[0].blocking


def test_legacy_v1_remains_valid_without_opportunities_and_validates_if_present(example, bundle):
    """AC2 (#538): legacy v1 without opportunities is accepted; invalid opportunities or bool version fail."""
    legacy = copy.deepcopy(example)
    legacy["schema_version"] = 1
    del legacy["opportunities"]
    assert validate_output(legacy, bundle) == ()

    legacy_bad = copy.deepcopy(legacy)
    legacy_bad["opportunities"] = [
        {"text": "Falsche Chance.", "fact_ids": ["does.not.exist"], "urls": []}
    ]
    assert validate_output(legacy_bad, bundle) == (
        Finding("unknown_fact_id", "opportunities[0]", "does.not.exist"),
    )

    bool_version = copy.deepcopy(example)
    bool_version["schema_version"] = True
    assert codes(validate_output(bool_version, bundle)) == ["unsupported_schema_version"]

    bool_v1 = copy.deepcopy(legacy)
    bool_v1["schema_version"] = True
    assert codes(validate_output(bool_v1, bundle)) == ["unsupported_schema_version", "missing_section"]


def test_validator_uses_only_the_standard_library():
    tree = ast.parse(Path(analysis_output.__file__).read_text(encoding="utf-8"))
    modules = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert modules <= sys.stdlib_module_names
