"""Facts worker of the ad-hoc analysis (#340): fake Yahoo, fake SEC, temporary inbox."""

import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pandas as pd
import pytest
import yfinance
from test_edgar import AGENT, CIK, FakeFetcher, companyfacts, fact

from portfolio_dashboard import edgar
from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import adhoc_facts, r2, store
from portfolio_dashboard.backend.adhoc import (
    ADHOC_LIFETIME,
    ASSESSMENT_KIND,
    DCF_BLOCKS,
    AdhocStore,
)
from portfolio_dashboard.backend.adhoc_facts import FAILURES, run_facts
from portfolio_dashboard.backend.adhoc_llm import public_bundle
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.request_client import AdhocRequestClient
from portfolio_dashboard.web.views.adhoc import facts_view

# Friday 11:00 in New York: the session of 30 October is open, the last close is of the 29th.
NOW = datetime(2026, 10, 30, 15, tzinfo=UTC)
TICKER = "ORCL"
MINE = "a" * 64
FACTS_URL = edgar.COMPANYFACTS_URL.format(cik=CIK)
SEC_ANSWERS = {
    edgar.TICKERS_URL: {"0": {"cik_str": int(CIK), "ticker": TICKER, "title": "Synthetic"}},
    FACTS_URL: companyfacts(OperatingIncomeLoss=[fact(130, "2025-12-31")]),
}
_ATTRIBUTES = {
    "income_stmt": "income", "cashflow": "cash", "balance_sheet": "balance",
    "analyst_price_targets": "targets", "earnings_estimate": "estimates", "revenue_estimate": "revenue_estimates",
}


class FakeYahoo:
    """Serve the synthetic demo snapshot under any ticker and record every request."""

    def __init__(self, info: dict | None = None, *, fail: str | None = None) -> None:
        """Change metadata fields with ``info``; the resource ``fail`` raises."""
        self.calls: list[tuple[str, str]] = []
        self.changes = info or {}
        self.fail = fail
        self.data = demo_bundle()

    def read(self, symbol: str, name: str, value: object) -> object:
        """Record one request and answer it."""
        self.calls.append((symbol, name))
        if name == self.fail:
            raise RuntimeError("synthetic PRIVATE provider text")
        return value

    def ticker(self, symbol: str) -> object:
        """Build the ticker object of one symbol."""
        yahoo = self
        prices = yahoo.data["prices"]["MSFT"].copy()
        # The bar of the open session differs from the last close.
        prices.loc[prices.index[-1], "Close"] *= 1.03

        class Ticker:
            """The provider attributes ``exploration.data`` reads."""

            _info = None

            @property
            def info(self) -> dict:
                """Request the metadata once, as yfinance does."""
                if self._info is None:
                    self._info = yahoo.read(symbol, "info", yahoo.data["info"] | {
                        "symbol": symbol, "quoteType": "EQUITY", "exchange": "NYQ", "longName": "Synthetic Corp",
                        "industryKey": "software-infrastructure", "sectorKey": "technology",
                        "country": "United States",
                    } | yahoo.changes)
                return self._info

            def history(self, **_) -> pd.DataFrame:
                """Return ten years of daily bars."""
                return yahoo.read(symbol, "history", prices)

            def get_shares_full(self) -> pd.Series:
                """Return one dated share count."""
                return yahoo.read(symbol, "shares", pd.Series([7e9], index=[pd.Timestamp("2026-10-29")]))

            def get_valuation_measures(self, **_) -> pd.DataFrame:
                """Return the valuation history."""
                return yahoo.read(symbol, "valuation", yahoo.data["valuation"])

            def __getattr__(self, name: str) -> object:
                """Return a dataset the bundle uses; every other resource is missing."""
                if name not in _ATTRIBUTES:
                    raise AttributeError(name)
                return yahoo.read(symbol, name, yahoo.data[_ATTRIBUTES[name]])

        return Ticker()


class Harness:
    """Inbox, fake clock and fake providers of one test."""

    def __init__(self, tmp_path: Path) -> None:
        """Start with an empty inbox."""
        self.now = NOW
        self.root = tmp_path / "inputs"
        self.store = AdhocStore(self.root, clock=lambda: self.now)
        self.yahoo = FakeYahoo()
        self.sec = FakeFetcher(dict(SEC_ANSWERS))

    def run(self, user_agent: str | None = AGENT) -> int:
        """Run the worker once."""
        client = edgar.EdgarClient(
            user_agent, fetcher=self.sec, clock=self.store.now, throttle=edgar.RequestThrottle(0),
        )
        return run_facts(
            self.store, sec_user_agent=user_agent, ticker_factory=self.yahoo.ticker, sec_client=client,
            sleep=lambda _: None,
        )

    def process(self, info: dict | None = None, *, ticker: str = TICKER, user_agent: str | None = AGENT) -> str:
        """File one request, run the worker and return the request id."""
        self.yahoo = FakeYahoo(info)
        job = self.store.add("facts", ticker, MINE)
        assert self.run(user_agent) == 1
        return job.id

    def facts(self, request_id: str) -> dict[str, dict]:
        """Return the stored facts by id."""
        sections = self.store.result(request_id)["bundle"]["sections"]
        return {item["id"]: item for section in sections.values() for item in section}

    def files(self) -> set[str]:
        """Return the relative paths of all files next to and below the inbox."""
        base = self.root.parent
        return {str(path.relative_to(base)) for path in base.rglob("*") if path.is_file()}


@pytest.fixture
def harness(tmp_path, monkeypatch) -> Harness:
    """Provide an isolated harness; the filing-events path may not reach the network either."""
    harness = Harness(tmp_path)
    monkeypatch.setattr(edgar, "_http_get", harness.sec)
    return harness


# --- #342: raw statements for the report of a session ---


@pytest.mark.parametrize(("info", "fail", "kept", "asked"), [
    ({}, None, True, True),
    ({"country": "Ireland"}, None, True, True),  # Only the session can say whether this is an ADR.
    ({}, "shares", False, True),
    ({"industryKey": "banks-regional", "sectorKey": "financial-services"}, None, False, False),
])
def test_statements_are_kept_unless_the_metadata_rule_the_model_out(harness, info, fail, kept, asked):
    """Without usable statements the facts stay; a known bank causes no further request."""
    harness.yahoo = FakeYahoo(info, fail=fail)
    job = harness.store.add("facts", TICKER, MINE)

    assert harness.run() == 1

    result = harness.store.result(job.id)
    assert harness.store.status(job.id)["status"] == "done"
    assert (result["statements"] is not None) is kept
    assert ((TICKER, "shares") in harness.yahoo.calls) is asked
    # The model reads the bundle only.
    assert "statements" not in public_bundle(result["bundle"])


def test_command_runs_the_facts_and_then_the_assessments(harness, monkeypatch):
    """One manual run serves both kinds in this order; without its own switch the model stays off."""
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(harness.root))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.delenv("ADHOC_LLM_ENABLED", raising=False)
    monkeypatch.setattr(cli, "AdhocStore", lambda path: AdhocStore(path, clock=lambda: NOW))
    # The real worker pauses between its requests; here only the order counts.
    monkeypatch.setattr(cli, "run_facts", lambda inbox, **_: inbox.report(facts.id, "failed", reason="x", code="x"))
    facts = harness.store.add("facts", TICKER, MINE)
    assessment = harness.store.add(ASSESSMENT_KIND, TICKER, MINE, facts_id=facts.id, consent=True)

    assert cli.main(["adhoc"]) == 0

    assert harness.store.status(facts.id)["status"] == "failed"
    assert harness.store.status(assessment.id)["code"] == "llm_disabled"


# --- AC1: listing, dated facts, reverse DCF ------------------------------------


def test_orcl_gives_dated_facts_and_a_reverse_dcf(harness):
    """AC1, AC2: the completed close, not the open bar, feeds the bundle the model may read."""
    request_id = harness.process()
    assert harness.store.status(request_id) == {"id": request_id, "status": "done"}
    facts = harness.facts(request_id)
    closes = harness.yahoo.data["prices"]["MSFT"]["Close"]
    assert facts["identity.exchange"]["value"] == "NYQ"
    assert facts["price.last_close"]["value"] == pytest.approx(closes.iloc[-2])
    assert facts["price.last_close"]["period"] == {"date": "2026-10-29"}
    assert facts["revenue.FY2026"]["value"] == pytest.approx(220e9)
    assert 0 < facts["rdcf.implied_growth.r10"]["value"] < 0.2
    assert all(item["as_of"] for item in facts.values())
    result = harness.store.result(request_id)
    assert result["valuation"] == {
        "code": "identity_unconfirmed", "reason": DCF_BLOCKS["identity_unconfirmed"],
    }
    assert facts["dcf.base.value_per_share"]["value"] is None
    public = public_bundle(result["bundle"])
    assert (public["ticker"], public["synthetic"]) == (TICKER, False)
    # The metadata of the checked ticker are requested once.
    assert harness.yahoo.calls.count((TICKER, "info")) == 1


@pytest.mark.parametrize("info, code", [
    ({"quoteType": "ETF"}, "adhoc_not_equity"),
    ({"quoteType": None}, "adhoc_not_equity"),
    ({"symbol": "OTHER"}, "adhoc_identity_mismatch"),
    ({"exchange": "PNK"}, "adhoc_unknown_venue"),
    ({"exchange": None}, "adhoc_unknown_venue"),
    ({"currency": None}, "adhoc_unknown_currency"),
    ({"currency": "GBp"}, "adhoc_unknown_currency"),
    ({"exchange": "GER", "currency": "XXX"}, "adhoc_unknown_currency"),
    ({"exchange": "NYQ", "currency": "EUR"}, "adhoc_unknown_currency"),
    ({"symbol": None}, "adhoc_data_unavailable"),
])
def test_unsuitable_listing_ends_after_the_metadata(harness, info, code):
    """AC1: a refused listing has a code and a German reason and triggers no further request."""
    request_id = harness.process(info)
    status, reason = FAILURES[code]
    assert harness.store.status(request_id) == {
        "id": request_id, "status": status, "reason": reason, "code": code,
    }
    assert harness.store.result(request_id) is None
    assert harness.yahoo.calls == [(TICKER, "info")]
    assert harness.sec.calls == []


def test_missing_cash_flow_leaves_a_documented_reason(harness):
    """AC1: without cash flows the other facts remain and the reverse DCF says why it is missing."""
    job = harness.store.add("facts", TICKER, MINE)
    harness.yahoo = FakeYahoo(fail="cashflow")
    harness.run()
    facts = harness.facts(job.id)
    assert facts["rdcf.base_fcf"]["reason"] == "cash_flow_unavailable"
    assert facts["price.last_close"]["value"] is not None


# --- AC2: SEC gate and unsupported issuers --------------------------------------


def test_sec_facts_are_dated_but_filing_events_need_a_verified_form(harness):
    """AC2: an unknown equity form allows company facts and no filing events (#261)."""
    facts = harness.facts(harness.process())
    ebit = facts["fund.ebit.FY2025"]
    assert (ebit["value"], ebit["unit"], ebit["source"]) == (130, "USD", "sec-edgar")
    assert ebit["published_at"] and ebit["reference"].startswith("us-gaap:OperatingIncomeLoss@")
    assert facts["quality.report_set"]["reason"] == "report_set_unavailable"
    assert facts["sec.event_count"]["reason"] == edgar.STATUS_EQUITY_FORM_UNKNOWN
    assert [url for url, _, _ in harness.sec.calls] == [edgar.TICKERS_URL, FACTS_URL]


def test_missing_user_agent_skips_the_sec_with_a_reason(harness):
    """AC2: without SEC_USER_AGENT there is no SEC request; the other facts remain."""
    facts = harness.facts(harness.process(user_agent=None))
    assert harness.sec.calls == []
    assert facts["fund.report_set"]["reason"] == edgar.STATUS_USER_AGENT_MISSING
    assert facts["price.last_close"]["value"] is not None


@pytest.mark.parametrize("answers, reason", [
    ({edgar.TICKERS_URL: {}}, edgar.STATUS_CIK_NOT_FOUND),
    ({FACTS_URL: TimeoutError()}, "timeout"),
    # Two periods with one end date: neither may silently replace the other.
    ({FACTS_URL: companyfacts(OperatingIncomeLoss=[
        fact(130, "2025-12-31", start="2025-01-01"), fact(131, "2025-12-31", start="2024-12-29"),
    ])}, edgar.STATUS_AMBIGUOUS_ANNUAL_PERIOD),
])
def test_unusable_sec_answer_costs_only_the_company_facts(harness, answers, reason):
    """AC2: the reason replaces the company facts, and the other facts remain."""
    harness.sec.answers |= answers
    facts = harness.facts(harness.process())
    assert [i for i in facts if i.startswith("fund.")] == ["fund.report_set"]
    assert facts["fund.report_set"]["reason"] == reason
    assert facts["price.last_close"]["value"] is not None


def test_ambiguous_older_sec_year_ends_the_company_facts(harness):
    """Every fact id is unique, as consumers look facts up by id; clear newer years remain."""
    harness.sec.answers[FACTS_URL] = companyfacts(OperatingIncomeLoss=[
        fact(130, "2025-12-31", start="2025-01-01"),
        fact(120, "2024-12-31", start="2024-01-01"), fact(121, "2024-12-31", start="2023-12-31"),
    ])
    sections = harness.store.result(harness.process())["bundle"]["sections"]
    ids = [item["id"] for section in sections.values() for item in section]
    assert len(ids) == len(set(ids))
    assert [i for i in ids if i.startswith("fund.ebit.")] == ["fund.ebit.FY2025"]


@pytest.mark.parametrize("info, code", [
    ({"industryKey": "banks-diversified", "sectorKey": "financial-services"}, "issuer_bank"),
    ({"industryKey": "insurance-life", "sectorKey": "financial-services"}, "issuer_insurer"),
    ({"industryKey": "reit-office", "sectorKey": "real-estate"}, "issuer_reit"),
    ({"industryKey": "capital-markets", "sectorKey": "financial-services"}, "issuer_kind_unknown"),
    ({"industryKey": None}, "issuer_kind_unknown"),
    ({"shortName": "Synthetic Corp ADR"}, "listing_adr"),
    ({"longName": "Synthetic Corp American Depositary Shares"}, "listing_adr"),
    ({"shortName": "SYNTHETIC CORP UNSP.ADRS/1"}, "listing_adr"),
    ({"shortName": "Synthetic Corp Adr"}, "listing_adr"),
    ({"country": "United Kingdom"}, "listing_adr_possible"),
    ({"country": None}, "listing_adr_possible"),
])
def test_unsupported_issuer_gets_facts_but_no_dcf(harness, info, code):
    """AC2: no value, no growth rate and a German reason, in the result and in the app's table."""
    request_id = harness.process(info)
    result = harness.store.result(request_id)
    assert result["valuation"] == {"code": code, "reason": DCF_BLOCKS[code]}
    (blocked,) = result["bundle"]["sections"]["reverse_dcf"]
    assert (blocked["id"], blocked["value"], blocked["reason"]) == ("rdcf.base_fcf", None, code)
    assert harness.facts(request_id)["price.last_close"]["value"] is not None
    assert DCF_BLOCKS[code] in str(facts_view(result))


def test_adr_gets_no_sec_request(harness):
    """AC2: a listing named as ADR skips company facts as well (#261)."""
    facts = harness.facts(harness.process({"shortName": "Synthetic Corp ADR"}))
    assert harness.sec.calls == []
    assert facts["fund.report_set"]["reason"] == edgar.STATUS_ADR_UNSUPPORTED
    assert facts["sec.event_count"]["reason"] == edgar.STATUS_ADR_UNSUPPORTED


def test_foreign_venue_gets_facts_without_the_sec(harness):
    """AC2: a listing outside the US has facts and the reason for the missing SEC data."""
    request_id = harness.process({"exchange": "GER", "currency": "EUR", "country": "Germany"}, ticker="SAP.DE")
    assert harness.store.status(request_id)["status"] == "done"
    assert harness.sec.calls == []
    assert harness.facts(request_id)["fund.report_set"]["reason"] == edgar.STATUS_US_ONLY


# --- AC3: session, German reasons, no duplicate fetch ---------------------------


def test_result_belongs_to_the_session_and_is_fetched_once(harness):
    """AC3: another session sees nothing; polling twice and a second run fetch nothing."""
    client = AdhocRequestClient(harness.store)
    job, capability = client.submit("facts", " orcl ")
    _, other = client.submit("facts", "MSFT")
    assert harness.run() == 2
    calls = len(harness.yahoo.calls)
    first = client.result(job.id, capability)
    assert first["bundle"]["ticker"] == TICKER
    assert client.result(job.id, capability) == first
    assert client.status(job.id, capability).state == "done"
    assert client.status(job.id, other) is None and client.result(job.id, other) is None
    assert harness.run() == 0
    assert len(harness.yahoo.calls) == calls


def test_every_missing_fact_has_a_german_reason(harness):
    """AC3: the app writes no bare code for a fact this worker leaves empty."""
    result = harness.store.result(harness.process(user_agent=None))
    cells = [row[1] for table in facts_view(result)["tables"] for row in table["rows"]]
    reasons = [cell["reason"] for cell in cells if cell["display"] == "n. v."]
    assert reasons and not any("Nicht verfügbar (" in reason for reason in reasons)


@pytest.mark.parametrize("fail", ["info", "history"])
def test_failed_provider_gives_a_reason_without_its_text(harness, caplog, fail):
    """AC3: status, files and log contain neither provider text nor, in the log, the ticker."""
    job = harness.store.add("facts", TICKER, MINE)
    harness.yahoo = FakeYahoo(fail=fail)
    harness.run()
    status = harness.store.status(job.id)
    assert (status["status"], status["code"]) == ("failed", "adhoc_data_unavailable")
    assert status["reason"] == FAILURES["adhoc_data_unavailable"][1]
    assert "PRIVATE" not in json.dumps(status) + caplog.text
    assert TICKER not in caplog.text


# --- AC4: stale and malformed jobs, no other writes, cleanup --------------------


def test_expired_job_is_deleted_without_a_provider_call(harness):
    """AC4: a stale job triggers no request, and its files go with the next run."""
    harness.process()
    harness.store.add("facts", TICKER, MINE)
    harness.now += ADHOC_LIFETIME
    harness.yahoo.calls.clear()
    harness.sec.calls.clear()
    assert harness.run() == 0
    assert harness.yahoo.calls == [] and harness.sec.calls == []
    assert harness.files() == {"inputs/adhoc/facts.lock"}


@pytest.mark.parametrize("change", [
    {"ticker": "../etc"}, {"ticker": None}, {"kind": "full"}, {"requested_at": "gestern"}, {"extra": 1},
])
def test_malformed_job_triggers_no_provider_call(harness, change):
    """AC4: a record of another form is not a job."""
    job = harness.store.add("facts", TICKER, MINE)
    path = harness.store.root / "requests" / f"{job.id}.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | change))
    assert harness.run() == 0
    assert harness.yahoo.calls == [] and harness.sec.calls == []


def test_job_expiring_during_the_run_leaves_no_result(harness, monkeypatch):
    """AC4: a job that turned stale meanwhile is neither fetched nor stored."""
    second = harness.store.add("facts", TICKER, MINE)

    def slow(*_, **__):
        """Let the first job outlast the lifetime of both."""
        harness.now += ADHOC_LIFETIME
        return {"bundle": {}}

    harness.store.add("facts", "MSFT", MINE)
    monkeypatch.setattr(adhoc_facts, "_facts", slow)
    harness.run()
    assert not (harness.store.root / "results").exists()
    assert harness.store.status(second.id) is None


def test_interrupted_job_is_not_fetched_again(harness):
    """A job another process left running ends as failed instead of looping."""
    job = harness.store.add("facts", TICKER, MINE)
    harness.store.report(job.id, "running")
    harness.run()
    assert harness.store.status(job.id)["code"] == "interrupted"
    assert harness.yahoo.calls == []


def test_second_worker_and_assessments_are_left_alone(harness):
    """A running worker keeps its jobs, and model requests stay open for their own runner."""
    facts = harness.store.add("facts", TICKER, MINE)
    with backend_lock(harness.store.root / "facts"):
        assert harness.run() == 0
    assert harness.store.status(facts.id) is None
    assessment = harness.store.add(ASSESSMENT_KIND, TICKER, MINE, facts_id=facts.id, consent=True)
    assert harness.run() == 1
    assert harness.store.status(assessment.id) is None


def test_archive_status_validates_and_expires_with_request(harness):
    """AC3/AC4 (#541): archive status records are content-free, validated and cleaned at 24h."""
    facts = harness.store.add("facts", TICKER, MINE)
    assessment = harness.store.add(ASSESSMENT_KIND, TICKER, MINE, facts_id=facts.id, consent=True)
    report_id = "0123456789abcdef" * 2

    with pytest.raises(ValueError):
        harness.store.record_archive_status(assessment.id, "bogus")
    with pytest.raises(ValueError):
        harness.store.record_archive_status(assessment.id, "saved", report_id="short")
    with pytest.raises(ValueError):
        harness.store.record_archive_status(assessment.id, "unsaved", attempts=0)
    assert harness.store.record_archive_status(facts.id, "saved", report_id=report_id) is False

    assert harness.store.record_archive_status(
        assessment.id, "unsaved", code="storage_busy", reason="Speicher belegt.", attempts=1, retryable=True,
    )
    unsaved = harness.store.archive_status(assessment.id)
    assert (unsaved.state, unsaved.code, unsaved.attempts, unsaved.retryable) == (
        "unsaved", "storage_busy", 1, True,
    )

    assert harness.store.record_archive_status(assessment.id, "saved", report_id=report_id, attempts=2)
    saved = harness.store.archive_status(assessment.id)
    assert (saved.state, saved.report_id, saved.attempts, saved.retryable) == ("saved", report_id, 2, False)

    harness.now += ADHOC_LIFETIME
    assert harness.store.archive_status(assessment.id) is None
    harness.store.cleanup()
    assert not (harness.store.root / "archive_status" / f"{assessment.id}.json").exists()



@pytest.fixture
def real_sleeps():
    """Record calls of the real ``time.sleep``, also through a reference bound at import.

    Patching ``time.sleep`` would miss such a reference, like the default of ``run_facts``.
    """
    calls = []
    sleep = time.sleep

    def watch(_frame, event, arg):
        """Note every call of the built-in."""
        if event == "c_call" and arg is sleep:
            calls.append(arg)

    previous = sys.getprofile()
    sys.setprofile(watch)
    yield calls
    sys.setprofile(previous)


def test_real_sleep_watch_sees_a_reference_bound_earlier(real_sleeps):
    """The guard of the command test cannot pass just because it sees nothing."""
    bound = time.sleep
    bound(0)
    assert real_sleeps == [bound]


@pytest.mark.parametrize("fail", [None, "info", "history"])
def test_command_writes_only_ad_hoc_files(harness, monkeypatch, real_sleeps, fail):
    """AC4: no database, Sheet or R2 access and no other file, also on failure."""
    def forbidden(*_, **__):
        """Fail on any access to shared data."""
        raise AssertionError("shared storage")

    for owner, name in (
        (store, "open_store"), (r2, "load_publisher"), (cli, "load_publisher"), (cli, "load_settings"),
        (cli, "load_db_path"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    for name in ("DEPOT_DB_PATH", "SEC_USER_AGENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(harness.root))
    monkeypatch.setattr(cli, "AdhocStore", lambda path: AdhocStore(path, clock=lambda: NOW))
    # The command has no pause option, so the worker it calls gets the fake.
    monkeypatch.setattr(cli, "run_facts", partial(run_facts, sleep=lambda _: None))
    harness.yahoo = FakeYahoo(fail=fail)
    locations = []
    monkeypatch.setattr(yfinance, "Ticker", harness.yahoo.ticker)
    monkeypatch.setattr(yfinance, "set_tz_cache_location", locations.append)
    monkeypatch.setattr(tempfile, "tempdir", str(harness.root.parent))
    job = harness.store.add("facts", TICKER, MINE)

    assert cli.main(["adhoc"]) == 0
    assert real_sleeps == []

    folders = ("requests", "status", "results") if fail is None else ("requests", "status")
    assert harness.files() == {
        "inputs/adhoc/facts.lock", *(f"inputs/adhoc/{folder}/{job.id}.json" for folder in folders),
    }
    # The symbol cache of yfinance lay in a scratch folder that is gone.
    (scratch,) = locations
    assert Path(scratch).parent == harness.root.parent and not Path(scratch).exists()


@pytest.mark.parametrize("environ", [
    {"ADHOC_ENABLED": "1"},
    {"DEPOT_INPUTS_DIR": "inputs"},
    {"ADHOC_ENABLED": "true", "DEPOT_INPUTS_DIR": "inputs"},
    {"ADHOC_ENABLED": "1", "DEPOT_INPUTS_DIR": "inputs", "SEC_USER_AGENT": "<kontakt>"},
])
def test_command_needs_the_flag_an_inbox_and_a_real_user_agent(monkeypatch, capsys, environ):
    """The command does nothing before the operator enabled and configured it."""
    monkeypatch.setattr(cli, "run_facts", lambda *_, **__: pytest.fail("worker started"))
    for name in ("ADHOC_ENABLED", "DEPOT_INPUTS_DIR", "SEC_USER_AGENT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert cli.main(["adhoc"]) == 1
    assert capsys.readouterr().err


def test_command_without_open_requests_exits_zero_without_provider_or_cli(tmp_path, monkeypatch):
    """AC4 (#437): an empty inbox exits 0 without touching Yahoo or starting a subprocess."""
    import subprocess

    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("ADHOC_LLM_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(tmp_path / "inputs"))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(yfinance, "Ticker", lambda *_, **__: pytest.fail("provider called"))
    monkeypatch.setattr(subprocess, "Popen", lambda *_, **__: pytest.fail("CLI started"))
    monkeypatch.setattr(subprocess, "run", lambda *_, **__: pytest.fail("CLI started"))
    assert cli.main(["adhoc"]) == 0


def test_unwritable_inbox_is_reported_without_its_path(monkeypatch, capsys):
    """A storage error ends the command with a German message only."""
    def broken(*_, **__):
        """Fail as a full disk does."""
        raise OSError("/PRIVATE-PATH")

    monkeypatch.setattr(cli, "run_facts", broken)
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", "inputs")
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    assert cli.main(["adhoc"]) == 1
    assert "PRIVATE" not in capsys.readouterr().err
