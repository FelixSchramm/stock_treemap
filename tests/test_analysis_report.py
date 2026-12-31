"""Tests for the versioned analysis report contract v1 (#537), synthetic data only."""

import copy
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from portfolio_dashboard.analysis_report import (
    MAX_REPORT_BYTES,
    SCHEMA_VERSION,
    AnalysisReport,
    AvailableScenarios,
    ReportOrigin,
    ReportValidationError,
    SourceKind,
    UnavailableScenarios,
    bind_report,
    decode_report,
    encode_report,
)
from portfolio_dashboard.instruments import EquityForm

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "docs" / "schemas" / "analysis_report_v1.schema.json"
EXAMPLE_PATH = ROOT / "docs" / "schemas" / "analysis_report_v1.example.json"


def _complete_payload() -> dict:
    """Load a fresh copy of the published synthetic export example."""
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def _sparse_payload() -> dict:
    """Build a minimal valid report with explicit gaps and no optional fields."""
    return {
        "schema_version": 1,
        "run_id": "sparse-run-001",
        "completed_at": "2026-10-31T08:15:30Z",
        "as_of": "2026-10-30",
        "listing": {
            "name": "Nordbrücke Holding AG",
            "symbol": "NBH.DE",
            "venue": "GER",
            "currency": "EUR",
        },
        "summary": [
            {
                "text": "Für die synthetische Gesellschaft fehlen belastbare Finanzkennzahlen; kein automatisches Urteil.",
                "source_ids": ["src-note"],
            }
        ],
        "opportunities": [],
        "risks": [],
        "metrics": {
            "last_close": {
                "value": None,
                "unit": None,
                "period": None,
                "provenance": "yfinance",
                "as_of": "2026-10-30",
                "reason": "missing_quote",
            },
            "market_cap": {
                "value": None,
                "provenance": "yfinance",
                "as_of": "2026-10-30",
                "source_ids": [],
                "reason": "shares_outstanding_missing",
            },
            "latest_annual_revenue": {
                "value": None,
                "provenance": "sec-edgar",
                "as_of": "2026-10-30",
                "reason": "no_annual_filing",
            },
            "revenue_yoy_growth": {
                "value": None,
                "provenance": "sec-edgar",
                "as_of": "2026-10-30",
                "reason": "prior_year_missing",
            },
            "eligible_fcf": {
                "value": None,
                "provenance": "app",
                "as_of": "2026-10-30",
                "reason": "capex_mismatch",
            },
        },
        "sources": [
            {
                "id": "src-note",
                "kind": "fundamentals",
                "label": "Synthetische Datenqualitätsnotiz",
            }
        ],
        "scenarios": {
            "status": "unavailable",
            "origin": "app-dcf-v1",
            "reason": "missing_fundamentals",
        },
    }


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _expect_error(raw: str | bytes, code: str) -> ReportValidationError:
    with pytest.raises(ReportValidationError) as exc_info:
        decode_report(raw)
    assert exc_info.value.code == code
    return exc_info.value


def test_example_fixture_round_trips_and_matches_schema():
    """AC1/AC2/AC3: published export example decodes and round-trips losslessly."""
    raw = EXAMPLE_PATH.read_text(encoding="utf-8")
    report = decode_report(raw)

    assert isinstance(report, AnalysisReport)
    assert report.schema_version == SCHEMA_VERSION == 1
    assert report.run_id == "demo-run-2026-10-31-example"
    assert report.completed_at == datetime(2026, 10, 31, 14, 25, tzinfo=timezone.utc)
    assert report.as_of == datetime(2026, 10, 30, 21, 0, tzinfo=timezone.utc)
    assert report.listing.name == "Beispiel Software AG (Synthetisch)"
    assert report.listing.symbol == "BSAG.DE"
    assert report.listing.venue == "GER"
    assert report.listing.currency == "EUR"
    assert report.listing.isin == "DE0000000017"
    assert report.listing.share_form is EquityForm.SHARE

    # Listing vs reporting currency preserved explicitly on each metric.
    assert report.metrics.last_close.unit == "EUR/share"
    assert report.metrics.last_close.value == Decimal("124.5")
    assert report.metrics.market_cap.unit == "EUR"
    assert report.metrics.latest_annual_revenue.unit == "USD"
    assert report.metrics.revenue_yoy_growth.unit == "fraction"
    assert report.metrics.revenue_yoy_growth.value == Decimal("0.084")
    assert report.metrics.eligible_fcf.unit == "USD"
    assert report.metrics.eligible_fcf.value == Decimal("710000000")

    assert isinstance(report.scenarios, AvailableScenarios)
    assert report.scenarios.origin == "claude-value-analysis"
    assert report.scenarios.cautious.value_per_share == Decimal("102.5")
    assert report.scenarios.base.value_per_share == Decimal("131.75")
    assert report.scenarios.optimistic.value_per_share == Decimal("162.2")
    assert report.scenarios.base.unit == "EUR/share"
    assert report.sources[0].kind is SourceKind.FILING

    # Exact canonical round-trip (str and UTF-8 bytes).
    encoded = encode_report(report)
    assert decode_report(encoded) == report
    assert decode_report(encoded.encode("utf-8")) == report
    assert encode_report(decode_report(encoded)) == encoded


def test_schema_document_is_valid_json_and_aligned_with_contract():
    """The machine-readable schema stays aligned with top-level, metric and scenario keys."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "schema_version",
        "run_id",
        "completed_at",
        "as_of",
        "listing",
        "summary",
        "opportunities",
        "risks",
        "metrics",
        "sources",
        "scenarios",
    }
    assert schema["properties"]["schema_version"] == {"type": "integer", "const": 1}
    assert set(schema["properties"]["metrics"]["required"]) == {
        "last_close",
        "market_cap",
        "latest_annual_revenue",
        "revenue_yoy_growth",
        "eligible_fcf",
    }
    metric_props = schema["properties"]["metrics"]["properties"]
    assert metric_props["last_close"]["allOf"][1]["properties"]["value"] == {"exclusiveMinimum": 0}
    assert metric_props["market_cap"]["allOf"][1]["properties"]["value"] == {"exclusiveMinimum": 0}
    assert metric_props["latest_annual_revenue"]["allOf"][1]["properties"]["value"] == {"minimum": 0}
    assert metric_props["revenue_yoy_growth"]["allOf"][1]["properties"]["value"] == {"exclusiveMinimum": -1}
    assert set(
        schema["$defs"]["availableScenarios"]["properties"]["results"]["required"]
    ) == {"cautious", "base", "optimistic"}

    https_pattern = re.compile(schema["$defs"]["httpsUrl"]["pattern"])
    assert https_pattern.fullmatch("https://example.com/report?a=1#s")
    assert https_pattern.fullmatch("https://example.com/user@section")
    assert not https_pattern.fullmatch("https://user:pass@example.com/report")
    assert not https_pattern.fullmatch("https://:pass@example.com/report")
    assert not https_pattern.fullmatch("http://example.com/report")
    assert not https_pattern.fullmatch("https://example.com\\@evil.com")


def test_sparse_fixture_and_blocked_dcf_round_trip():
    """AC2/AC3: explicit gaps without inferred zeros and blocked DCF round-trip cleanly."""
    payload = _sparse_payload()
    report = decode_report(_dumps(payload))

    assert report.as_of == date(2026, 10, 30)
    assert report.listing.isin is None
    assert report.listing.share_form is None
    assert report.opportunities == ()
    assert report.risks == ()
    for metric in report.metrics.by_name().values():
        assert metric.value is None
        assert metric.reason
    assert isinstance(report.scenarios, UnavailableScenarios)
    assert report.scenarios.reason == "missing_fundamentals"
    assert report.scenarios.source_ids == ()
    assert report.scenarios.as_of is None
    assert decode_report(encode_report(report)) == report


def test_negative_fcf_and_zero_revenue_and_adr_and_unicode():
    """Negative FCF, zero reported revenue, ADR share form and Unicode round-trip exactly."""
    payload = _complete_payload()
    payload["listing"]["name"] = "Café Zürcher Brücke 株式会社 — Ω"
    payload["listing"]["share_form"] = "adr"
    payload["summary"][0]["text"] = "Umsatz 0,00 USD; FCF −12,5 Mio. USD. テスト € ß."
    payload["metrics"]["latest_annual_revenue"]["value"] = 0
    payload["metrics"]["revenue_yoy_growth"]["value"] = -0.25
    payload["metrics"]["eligible_fcf"]["value"] = -12500000.375

    report = decode_report(_dumps(payload))
    assert report.listing.name == "Café Zürcher Brücke 株式会社 — Ω"
    assert report.listing.share_form is EquityForm.ADR
    assert report.metrics.latest_annual_revenue.value == Decimal(0)
    assert report.metrics.revenue_yoy_growth.value == Decimal("-0.25")
    assert report.metrics.eligible_fcf.value == Decimal("-12500000.375")
    assert decode_report(encode_report(report)) == report


def test_bind_report_separates_untrusted_payload_from_ingestion_metadata():
    """Origin and archival timestamp are bound outside the untrusted JSON envelope."""
    report = decode_report(EXAMPLE_PATH.read_text(encoding="utf-8"))
    archived_at = datetime(2026, 10, 31, 15, 0, tzinfo=timezone.utc)
    ingested = bind_report(
        report, origin=ReportOrigin.CLAUDE_IMPORT, archived_at=archived_at
    )
    assert ingested.report == report
    assert ingested.origin is ReportOrigin.CLAUDE_IMPORT
    assert ingested.archived_at == archived_at

    with pytest.raises(ReportValidationError) as exc_info:
        bind_report(
            report,
            origin=ReportOrigin.WEB_ASSESSMENT,
            archived_at=datetime(2026, 10, 31, 15, 0),  # naive
        )
    assert exc_info.value.code == "invalid_date"

    with pytest.raises(ReportValidationError) as exc_info_tz:
        bind_report(
            report,
            origin=ReportOrigin.WEB_ASSESSMENT,
            archived_at=datetime(2026, 10, 31, 15, 0, tzinfo=timezone(timedelta(hours=2))),
        )
    assert exc_info_tz.value.code == "invalid_date"


@pytest.mark.parametrize(
    "forbidden_field",
    ["report_id", "origin", "archived_at", "owner", "authorized", "status", "__proto__"],
)
def test_rejects_unapproved_server_and_extra_fields(forbidden_field):
    """AC4: closed envelope rejects server metadata and unapproved fields."""
    payload = _complete_payload()
    payload[forbidden_field] = "injected"
    _expect_error(_dumps(payload), "unexpected_field")


@pytest.mark.parametrize("bad_version", [0, 2, "1", True, None, 1.0])
def test_rejects_unknown_schema_version(bad_version):
    """AC4: only integer schema_version 1 is accepted."""
    payload = _complete_payload()
    payload["schema_version"] = bad_version
    _expect_error(_dumps(payload), "unsupported_schema_version")


def test_rejects_duplicate_json_keys_at_root_and_nested():
    """AC4: duplicate JSON keys are rejected at any nesting level."""
    _expect_error('{"schema_version": 1, "schema_version": 1}', "duplicate_key")
    raw = EXAMPLE_PATH.read_text(encoding="utf-8")
    duplicated = raw.replace(
        '"currency": "EUR",',
        '"currency": "EUR", "currency": "USD",',
        1,
    )
    _expect_error(duplicated, "duplicate_key")


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_rejects_non_finite_json_constants(token):
    """AC4: non-finite JSON constants are rejected."""
    raw = EXAMPLE_PATH.read_text(encoding="utf-8").replace("124.5", token, 1)
    _expect_error(raw, "non_finite_value")


def test_rejects_extreme_exponent_numbers():
    """AC4: absurdly large or tiny exponents and context-rounded overflows are rejected."""
    base = EXAMPLE_PATH.read_text(encoding="utf-8")
    _expect_error(base.replace("124.5", "1e500", 1), "invalid_value")
    _expect_error(base.replace("124.5", "1e-500", 1), "invalid_value")
    # Values slightly above 1e100 would round to 1e100 under abs() at default prec=28.
    _expect_error(
        base.replace("124.5", "1.000000000000000000000000000000001e100", 1),
        "invalid_value",
    )
    _expect_error(
        base.replace("710000000", "-1.000000000000000000000000000000001e100", 1),
        "invalid_value",
    )
    with localcontext() as ctx:
        ctx.prec = 3
        _expect_error(base.replace("124.5", "1.0001e100", 1), "invalid_value")
    at_bound = decode_report(base.replace("710000000", "-1e100", 1))
    assert at_bound.metrics.eligible_fcf.value == Decimal("-1e100")
    assert decode_report(encode_report(at_bound)) == at_bound


@pytest.mark.parametrize(
    "bad_completed_at",
    [
        "2026-10-31",  # date only, not UTC timestamp
        "2026-10-31T14:25:00",  # missing timezone
        "2026-10-31T14:25:00+02:00",  # non-UTC offset
        "2026-10-31 14:25:00Z",  # space separator
        "2026-02-30T14:25:00Z",  # invalid calendar date
        "2026-10-31T25:00:00Z",  # invalid hour
        "2026-10-31T14:25:00Z\n",  # trailing newline
        "2026-10-31T14:25:00.1234567Z",  # > 6 fractional digits
    ],
)
def test_rejects_malformed_completed_at(bad_completed_at):
    """AC4: malformed or non-UTC completed_at timestamps are rejected."""
    payload = _complete_payload()
    payload["completed_at"] = bad_completed_at
    _expect_error(_dumps(payload), "invalid_date")


def test_rejects_inverted_period_bounds():
    """AC4: metric period start after end is rejected."""
    payload = _complete_payload()
    payload["metrics"]["latest_annual_revenue"]["period"] = {
        "label": "FY2025",
        "start": "2026-01-01",
        "end": "2025-12-31",
    }
    _expect_error(_dumps(payload), "invalid_date")


def test_rejects_empty_summary_and_dangling_or_duplicate_sources():
    """AC1/AC4: summary must be non-empty; source IDs must exist and be unique."""
    empty = _complete_payload()
    empty["summary"] = []
    _expect_error(_dumps(empty), "empty_summary")

    dangling_stmt = _complete_payload()
    dangling_stmt["summary"][0]["source_ids"] = ["does-not-exist"]
    _expect_error(_dumps(dangling_stmt), "dangling_source")

    dangling_metric = _complete_payload()
    dangling_metric["metrics"]["last_close"]["source_ids"] = ["missing-src"]
    _expect_error(_dumps(dangling_metric), "dangling_source")

    dangling_scenario = _complete_payload()
    dangling_scenario["scenarios"]["results"]["base"]["source_ids"] = ["missing-src"]
    _expect_error(_dumps(dangling_scenario), "dangling_source")

    dup_ref = _complete_payload()
    dup_ref["summary"][0]["source_ids"] = ["src-annual-report", "src-annual-report"]
    _expect_error(_dumps(dup_ref), "duplicate_source")

    dup_src = _complete_payload()
    dup_src["sources"].append(copy.deepcopy(dup_src["sources"][0]))
    _expect_error(_dumps(dup_src), "duplicate_source")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/filing",
        "ftp://example.com/filing",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://user:pass@example.com/filing",
        "https://user@example.com/filing",
        "https://:pass@example.com/filing",
        "https://@example.com/filing",
        "https://example.com\\@evil.com/filing",
        "https://example.com/has space",
        "https://example.com/\nline",
        "https://[unclosed",
        "https://example.com:99999/filing",
        "https://example.com:/filing",
        "HTTPS://example.com/upper",
        "https://",
        "",
    ],
)
def test_rejects_unsafe_or_credentialed_urls(bad_url):
    """AC4: only absolute lowercase HTTPS URLs without credentials are allowed."""
    payload = _complete_payload()
    payload["sources"][0]["url"] = bad_url
    _expect_error(_dumps(payload), "invalid_url")


def test_web_source_requires_https_url():
    """Web sources must carry an HTTPS URL."""
    payload = _complete_payload()
    for source in payload["sources"]:
        if source["kind"] == "web":
            source["url"] = None
    _expect_error(_dumps(payload), "invalid_url")


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        (lambda m: m["last_close"].update({"value": None, "reason": None}), "missing_reason"),
        (lambda m: m["last_close"].update({"reason": "should_not_be_here"}), "unexpected_reason"),
        (lambda m: m["last_close"].update({"unit": "USD/share"}), "invalid_currency"),
        (lambda m: m["last_close"].update({"unit": "EUR"}), "invalid_unit"),
        (lambda m: m["last_close"].update({"value": 0}), "invalid_value"),
        (lambda m: m["last_close"].update({"value": -5}), "invalid_value"),
        (lambda m: m["last_close"].update({"value": True}), "invalid_type"),
        (lambda m: m["last_close"].update({"value": "124.5"}), "invalid_type"),
        (lambda m: m["last_close"].update({"source_ids": None}), "invalid_type"),
        (lambda m: m["market_cap"].update({"value": -100}), "invalid_value"),
        (lambda m: m["market_cap"].update({"unit": "eur"}), "invalid_currency"),
        (lambda m: m["latest_annual_revenue"].update({"value": -1}), "invalid_value"),
        (lambda m: m["latest_annual_revenue"].update({"period": None}), "missing_field"),
        (lambda m: m["revenue_yoy_growth"].update({"unit": "USD"}), "invalid_unit"),
        (lambda m: m["revenue_yoy_growth"].update({"value": -1}), "invalid_value"),
        (lambda m: m["revenue_yoy_growth"].update({"value": -1.5}), "invalid_value"),
        (lambda m: m["eligible_fcf"].update({"unit": "EUR/share"}), "invalid_currency"),
    ],
)
def test_rejects_invalid_metrics(mutator, expected_code):
    """AC2/AC4: malformed metric values, units, reasons and types are rejected."""
    payload = _complete_payload()
    mutator(payload["metrics"])
    _expect_error(_dumps(payload), expected_code)


def test_rejects_lone_base_scenario_and_mixed_units_and_invalid_unavailable():
    """AC3/AC4: a lone base case cannot masquerade as three scenario results."""
    lone_base = _complete_payload()
    lone_base["scenarios"]["results"] = {
        "base": lone_base["scenarios"]["results"]["base"]
    }
    _expect_error(_dumps(lone_base), "missing_field")

    mixed_units = _complete_payload()
    mixed_units["scenarios"]["results"]["optimistic"]["unit"] = "USD/share"
    _expect_error(_dumps(mixed_units), "invalid_unit")

    negative_scenario = _complete_payload()
    negative_scenario["scenarios"]["results"]["cautious"]["value_per_share"] = -1
    _expect_error(_dumps(negative_scenario), "invalid_value")

    unavailable_with_results = _sparse_payload()
    unavailable_with_results["scenarios"]["results"] = {}
    _expect_error(_dumps(unavailable_with_results), "unexpected_field")

    unavailable_blank_reason = _sparse_payload()
    unavailable_blank_reason["scenarios"]["reason"] = "   "
    _expect_error(_dumps(unavailable_blank_reason), "invalid_value")

    unavailable_null_sources = _sparse_payload()
    unavailable_null_sources["scenarios"]["source_ids"] = None
    _expect_error(_dumps(unavailable_null_sources), "invalid_type")


def test_rejects_invalid_isin_and_share_form():
    """Listing validates optional ISIN format and share form strictly."""
    bad_isin = _complete_payload()
    bad_isin["listing"]["isin"] = "de0000000017"  # lowercase
    _expect_error(_dumps(bad_isin), "invalid_isin")

    bad_isin_fmt = _complete_payload()
    bad_isin_fmt["listing"]["isin"] = "INVALID"
    _expect_error(_dumps(bad_isin_fmt), "invalid_isin")

    bad_form = _complete_payload()
    bad_form["listing"]["share_form"] = "warrant"
    _expect_error(_dumps(bad_form), "invalid_value")


@pytest.mark.parametrize(
    "hostile_text",
    [
        "contains\x00nul",
        "ansi\x1b[31mred",
        "bidi\u202eoverride",
        "carriage\rreturn",
        "   \u00a0\u2003  ",
    ],
)
def test_rejects_hostile_control_and_blank_strings(hostile_text):
    """AC4: control chars, BiDi overrides and whitespace-only strings are rejected."""
    payload = _complete_payload()
    payload["summary"][0]["text"] = hostile_text
    _expect_error(_dumps(payload), "invalid_value")


def test_preserves_html_and_sql_like_strings_as_plain_data():
    """Hostile markup/SQL literals are kept strictly as escaped plain JSON strings."""
    payload = _complete_payload()
    hostile = "<script>alert('x')</script> '; DROP TABLE reports;--"
    payload["summary"][0]["text"] = hostile
    report = decode_report(_dumps(payload))
    assert report.summary[0].text == hostile
    assert decode_report(encode_report(report)).summary[0].text == hostile


def test_rejects_lone_surrogates_malformed_json_non_object_and_oversized():
    """AC4: lone surrogates, invalid UTF-8, non-object JSON and huge payloads fail."""
    payload = _complete_payload()
    payload["summary"][0]["text"] = "bad\ud800text"
    _expect_error(json.dumps(payload, ensure_ascii=True), "invalid_value")

    _expect_error(b"\xff\xfe", "invalid_json")
    _expect_error("[1, 2, 3]", "invalid_type")
    _expect_error("{not json", "invalid_json")
    _expect_error(" " * (MAX_REPORT_BYTES + 1), "payload_too_large")
    _expect_error(b"{" + b" " * MAX_REPORT_BYTES, "payload_too_large")
