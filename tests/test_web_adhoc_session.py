"""Ad-hoc session of a real server (#342): temporary inbox, invented facts and a fake ``claude`` program."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from test_backend_adhoc import AGENT, SEC_ANSWERS, FakeYahoo
from test_edgar import FakeFetcher
from test_web_auth import _MEMBER, _OWNER, _headers, _private, _sign_in
from test_web_auth import hosted as hosted
from test_web_js import session_inputs

from portfolio_dashboard import edgar
from portfolio_dashboard.backend.adhoc import ADHOC_LIFETIME, AdhocStore
from portfolio_dashboard.backend.adhoc_facts import run_facts
from portfolio_dashboard.backend.adhoc_llm import (
    DAILY_LIMIT,
    FAILURES,
    run_assessment,
    run_assessments,
)
from portfolio_dashboard.exploration.selection import Company
from portfolio_dashboard.request_client import CONFLICT_TEXT, AdhocRequestClient
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import (
    ADHOC_HEADER,
    PREVIEW_BASIS_MESSAGE,
    UNKNOWN_ADHOC_MESSAGE,
    create_app,
)
from portfolio_dashboard.web.views.adhoc import (
    _DEMO_OUTPUT,
    LIVE_NOTE,
    PROPOSAL_FAILURES,
    SESSION_NOTICE,
    WEB_SOURCED_NOTE,
    _demo_facts,
)
from portfolio_dashboard.web.views.analysis import companies_view

ADHOC = "/api/adhoc/requests"
# An hour after the invented facts were retrieved.
NOW = datetime(2026, 10, 31, 13, tzinfo=UTC)
TICKER = "ADHX"  # In no snapshot, Sheet or Watchlist.


class Session:
    """One browser session against a server with a temporary inbox."""

    def __init__(self, tmp_path: Path) -> None:
        """Copy the demo snapshot, so every file the server might write is seen."""
        self.now = NOW
        self.root = tmp_path
        copy_demo_snapshot(tmp_path / "snapshot")
        self.store = AdhocStore(tmp_path / "inputs", clock=lambda: self.now)
        self.app = create_app(
            SnapshotSource.from_dir(tmp_path / "snapshot", clock=lambda: self.now),
            adhoc=AdhocRequestClient(self.store),
            clock=lambda: self.now,
        )
        self.client = TestClient(self.app, client=("100.101.1.2", 50000))
        self.headers: dict[str, str] = {}

    def post(self, path: str, body: object, headers: dict | None = None):
        """Send one body with the capability of this session."""
        return self.client.post(path, json=body, headers=self.headers if headers is None else headers)

    def file(self, **body: object) -> str:
        """File one request and keep the capability."""
        response = self.post(ADHOC, body)
        assert response.status_code == 200, response.text
        self.headers = {ADHOC_HEADER: response.json()["capability"]}
        return response.json()["id"]

    def status(self, request_id: str) -> dict:
        """Ask for the state of one request."""
        return self.client.get(f"{ADHOC}/{request_id}", headers=self.headers).json()

    def result(self, request_id: str) -> dict:
        """Fetch the view model of one finished request."""
        response = self.client.get(f"{ADHOC}/{request_id}/result", headers=self.headers)
        assert response.status_code == 200, response.text
        return response.json()["result"]

    def facts(self, ticker: str = TICKER, **changes: object) -> tuple[str, dict]:
        """File a ticker, let the invented worker finish it and return id and confirmations."""
        request_id = self.file(kind="facts", ticker=ticker)
        assert self.store.finish(request_id, _demo_facts(ticker) | changes)
        form = self.result(request_id)["valuation"]["form"]
        return request_id, form and session_inputs(form)

    def assessment(self, facts_id: str, output: object = _DEMO_OUTPUT) -> str:
        """File an assessment and store an answer without starting a program."""
        request_id = self.file(kind="assessment", ticker=TICKER, facts_id=facts_id, consent=True)
        self.store.finish(request_id, {
            "output": output, "model": "synthetic", "skill_version": 1,
            "as_of": NOW.isoformat(), "warnings": [],
        })
        return request_id

    def draft(self, proposal: dict) -> dict:
        """Turn the base scenario of a proposal into what the browser posts."""
        base = next(item for item in proposal["scenarios"] if item["key"] == "base")
        return {
            "scenario": "base", "base_revision": proposal["base_revision"], "data_version": proposal["data_version"],
            **{key: base[key] for key in ("values", "first_year_end", "confirmed", "investment_phase")},
        }

    def files(self) -> dict[str, bytes]:
        """Return the content of every file below the temporary folder."""
        return {str(path.relative_to(self.root)): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}


@pytest.fixture
def session(tmp_path) -> Session:
    """Provide an isolated server."""
    return Session(tmp_path)


def fake_cli(folder: Path, script: str) -> dict[str, str]:
    """Install a ``claude`` program and return the environment of an enabled worker."""
    folder.mkdir()
    (folder / "claude").write_text(f"#!/bin/sh\n{script}\n")
    (folder / "claude").chmod(0o700)
    return {"ADHOC_LLM_ENABLED": "1", "CLAUDE_CODE_OAUTH_TOKEN": "test-token", "PATH": str(folder)}


def test_unknown_ticker_reaches_an_unsaved_preview_without_a_stored_position(session):
    """AC1: submission, state, dated facts, confirmations and preview; no stored stock has this ticker."""
    catalogue = session.client.get("/api/companies").json()
    assert catalogue["adhoc"] == {"note": LIVE_NOTE, "live": True}
    assert TICKER not in {company["ticker"] for company in catalogue["companies"]}
    request_id = session.file(kind="facts", ticker="adhx")
    assert session.status(request_id)["status"] == "queued"
    session.store.report(request_id, "running")
    assert session.status(request_id)["status"] == "running"
    session.store.finish(request_id, _demo_facts(TICKER))
    view = session.result(request_id)
    price = next(table for table in view["tables"] if table["title"] == "Kurs")["rows"]
    assert ["30.10.2026", "Synthetisch"] in [[cell["display"] for cell in row[2:]] for row in price]

    inputs = session_inputs(view["valuation"]["form"])
    report = session.post(f"{ADHOC}/{request_id}/valuation", inputs)

    assert report.status_code == 200
    assert report.headers["Cache-Control"] == "no-store"
    assert report.json()["notice"] == SESSION_NOTICE
    assert "session_confirmed_inputs" in SESSION_NOTICE
    # The base rate the pinned value was derived with: equal drivers still give equal numbers (#356).
    output = copy.deepcopy(_DEMO_OUTPUT)
    output["scenario_drivers"]["base"]["revenue_growth"][0] = 0.08
    proposal = session.post(f"{ADHOC}/{session.assessment(request_id, output)}/scenarios", inputs).json()
    preview = session.post("/api/dcf/preview", {
        "session": {"facts_id": request_id, "inputs": inputs}, "draft": session.draft(proposal),
    }).json()
    assert (preview["available"], preview["errors"]) == (True, {})
    assert preview["preview"]["calculation"]["kpis"][0]["value"] == pytest.approx(115.995, abs=0.001)
    assert SESSION_NOTICE in preview["preview"]["notices"]


@pytest.mark.parametrize(("field", "value"), [
    *((key, "") for key in ("issuer_kind", "equity_form", "class_count")),
    ("issuer_kind", "bank"), ("equity_form", "adr"), ("class_count", "several"), ("issuer_kind", "unknown"),
    *((key, False) for key in ("ebit_definition", "share_split_basis", "lease_treatment", "reviewed")),
])
def test_missing_or_unsuitable_confirmation_blocks_every_calculation(session, field, value):
    """AC1: each confirmation is required on its own, for the report, the preview and the scenarios."""
    request_id, inputs = session.facts()
    assessment_id = session.assessment(request_id)
    draft = session.draft(session.post(f"{ADHOC}/{assessment_id}/scenarios", inputs).json())
    inputs = inputs | {field: value}

    refused = session.post(f"{ADHOC}/{request_id}/valuation", inputs)

    assert refused.status_code == 422
    assert refused.json()["errors"].keys() == {field}
    body = {"session": {"facts_id": request_id, "inputs": inputs}, "draft": draft}
    assert session.post("/api/dcf/preview", body).status_code == 422
    assert session.post(f"{ADHOC}/{assessment_id}/scenarios", inputs).status_code == 422


@pytest.mark.parametrize("name", [
    "incremental_dilution", "operating_tax_rate", "excess_cash", "nonoperating_assets", "preferred_claims",
    "minority_claims",
])
@pytest.mark.parametrize("text", ["", "abc", "-1"])
def test_value_without_a_provider_source_is_never_assumed(session, name, text):
    """AC1: tax, cash, preferred, minority, other assets and dilution are typed, never defaulted to zero."""
    request_id, inputs = session.facts()
    keys = [key for key in inputs["values"] if key.startswith(name)]
    assert keys

    refused = session.post(f"{ADHOC}/{request_id}/valuation", inputs | {
        "values": inputs["values"] | dict.fromkeys(keys, text),
    })

    assert refused.status_code == 422
    assert refused.json()["errors"].keys() == set(keys)


@pytest.mark.parametrize("changes", [
    {"valuation": {"code": "issuer_bank", "reason": "x"}},
    {"valuation": {"code": "listing_adr", "reason": "x"}},
    {"statements": None},
    {"statements": "{}"},
])
def test_listing_without_a_usable_basis_names_its_limitation(session, changes):
    """AC1: a known bank or ADR and unusable statements give a reason instead of a form."""
    complete = session_inputs(session.result(session.facts()[0])["valuation"]["form"])
    request_id, inputs = session.facts(**changes)

    note = session.result(request_id)["valuation"]["note"]

    assert inputs is None and note.endswith(".")
    refused = session.post(f"{ADHOC}/{request_id}/valuation", complete)
    assert (refused.status_code, refused.json()) == (422, {"detail": note})


def test_consented_model_run_gives_sources_and_three_calculated_scenarios(session, tmp_path):
    """AC2: fake inbox to result through the real runner, for the facts of the chosen listing only."""
    facts_id, inputs = session.facts()
    other_id, _ = session.facts("OTHR")
    wanted = {"kind": "assessment", "ticker": TICKER, "facts_id": facts_id, "consent": True}
    for refused in ({"consent": False}, {"facts_id": other_id}, {"ticker": "OTHR"}):
        assert session.post(ADHOC, wanted | refused).status_code == 422
    request_id = session.file(**wanted)
    answer = tmp_path / "answer.json"
    answer.write_text(json.dumps(_DEMO_OUTPUT))

    # The program inherits no ``PATH`` to find ``cat``, only the default one of the system.
    assert run_assessments(session.store, fake_cli(tmp_path / "bin", f"exec cat '{answer}'")) == 1

    assert session.status(request_id)["status"] == "done"
    view = session.result(request_id)
    statements = [statement for section in view["sections"] for statement in section["statements"]]
    assert {"Risiken", "Plausibilität"} <= {section["title"] for section in view["sections"]}
    assert all(statement["sources"] for statement in statements)
    assert [statement["flag"] for statement in statements].count(WEB_SOURCED_NOTE) == 1
    proposal = session.post(f"{ADHOC}/{request_id}/scenarios", inputs).json()
    values, prices, margins = ([cell["value"] for cell in row[1:]] for row in proposal["table"]["rows"])
    assert values == sorted(values) and len(values) == 3
    assert margins == pytest.approx([(1 - price / value) * 100 for price, value in zip(prices, values)])
    assert SESSION_NOTICE in proposal["notes"]


def test_a_ticker_runs_to_scenarios_and_no_model_starts_before_the_consent(session, tmp_path):
    """#438: the whole flow offline, with the two steps of one run of the timer on the Pi."""
    output = copy.deepcopy(_DEMO_OUTPUT)
    output["events"] = []  # The invented provider knows no SEC event to cite.
    answer, started = tmp_path / "answer.json", tmp_path / "started"
    answer.write_text(json.dumps(output))
    environ = fake_cli(tmp_path / "bin", f"echo start >> '{started}'\nexec cat '{answer}'")
    yahoo = FakeYahoo()
    # Rows a valuation needs and the demo snapshot behind the fake provider does not have.
    for name, rows in (
        ("cash", {"Depreciation And Amortization": 9e9}),
        ("balance", {
            "Current Assets": 90e9, "Current Liabilities": 60e9, "Current Debt": 5e9, "Ordinary Shares Number": 7e9,
        }),
    ):
        frame = yahoo.data[name]
        yahoo.data[name] = pd.concat([frame, pd.DataFrame(rows, index=frame.columns).T])
    sec = edgar.EdgarClient(
        AGENT, fetcher=FakeFetcher(dict(SEC_ANSWERS)), clock=session.store.now, throttle=edgar.RequestThrottle(0),
    )

    def timer_run() -> None:
        """Do what ``python -m portfolio_dashboard.backend adhoc`` does."""
        run_facts(
            session.store, sec_user_agent=AGENT, ticker_factory=yahoo.ticker, sec_client=sec, sleep=lambda _: None,
        )
        run_assessments(session.store, environ)

    facts_id = session.file(kind="facts", ticker="orcl")
    assert session.status(facts_id)["status"] == "queued"
    timer_run()
    assert session.status(facts_id)["status"] == "done"
    assert yahoo.calls
    inputs = session_inputs(session.result(facts_id)["valuation"]["form"])

    wanted = {"kind": "assessment", "ticker": "ORCL", "facts_id": facts_id}
    assert session.post(ADHOC, wanted | {"consent": False}).status_code == 422
    timer_run()
    assert not started.exists()

    request_id = session.file(**wanted, consent=True)
    assert not started.exists()
    timer_run()
    timer_run()

    assert started.read_text() == "start\n"
    assert session.status(request_id)["status"] == "done"
    assert session.result(request_id)["sections"]
    response = session.post(f"{ADHOC}/{request_id}/scenarios", inputs)
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert [scenario["key"] for scenario in proposal["scenarios"]] == ["cautious", "base", "optimistic"]
    values = [cell["value"] for cell in proposal["table"]["rows"][0][1:]]
    assert len(values) == 3 and values == sorted(values)


@pytest.mark.parametrize(("code", "meaning"), [
    ("login_missing", "Auf dem Pi fehlt die Anmeldung"),
    ("daily_limit_reached", "Die fünf Einschätzungen für heute sind aufgebraucht. Ab morgen geht es wieder."),
])
def test_refused_assessment_says_what_it_means_and_shows_no_model_content(session, tmp_path, code, meaning):
    """#438: missing login and used-up day are explained; neither starts a program or has a result."""
    facts_id, inputs = session.facts()
    request_id = session.file(kind="assessment", ticker=TICKER, facts_id=facts_id, consent=True)
    started = tmp_path / "started"
    environ = fake_cli(tmp_path / "bin", f": > '{started}'")
    if code == "login_missing":
        del environ["CLAUDE_CODE_OAUTH_TOKEN"]
    else:
        assert DAILY_LIMIT == 5  # The texts say "fünf".
        (session.store.root / "llm_starts.txt").write_text("\n".join([NOW.date().isoformat()] * DAILY_LIMIT))

    run_assessments(session.store, environ)

    state = session.status(request_id)
    assert (state["status"], state["code"]) == ("failed", code)
    assert meaning in state["reason"]
    assert not started.exists()
    assert session.client.get(f"{ADHOC}/{request_id}/result", headers=session.headers).status_code == 404
    assert session.post(f"{ADHOC}/{request_id}/scenarios", inputs).status_code == 404


def test_stored_answer_with_a_blocking_finding_gives_no_scenarios(session):
    """AC2: the answer is checked again before anything is calculated."""
    facts_id, inputs = session.facts()
    output = copy.deepcopy(_DEMO_OUTPUT)
    output["risks"][0]["text"] = "Geheime Modellaussage mit 999 %."
    request_id = session.assessment(facts_id, output)

    refused = session.post(f"{ADHOC}/{request_id}/scenarios", inputs)

    assert (refused.status_code, refused.json()) == (422, {"detail": PROPOSAL_FAILURES["invalid_analysis_output"]})
    assert session.result(request_id).keys() == {"title", "rejected"}


def test_session_calculations_write_nothing(session):
    """AC3: confirmations, proposal and preview leave every file as it was."""
    facts_id, inputs = session.facts()
    assessment_id = session.assessment(facts_id)
    before = session.files()

    assert session.post(f"{ADHOC}/{facts_id}/valuation", inputs).status_code == 200
    proposal = session.post(f"{ADHOC}/{assessment_id}/scenarios", inputs).json()
    preview = session.post("/api/dcf/preview", {
        "session": {"facts_id": facts_id, "inputs": inputs}, "draft": session.draft(proposal),
    })

    assert preview.json()["preview"]
    assert session.files() == before


def test_expired_or_foreign_session_and_other_facts_cannot_reuse_a_proposal(session):
    """AC3: a proposal lives and dies with its session, its facts and its confirmations."""
    facts_id, inputs = session.facts()
    assessment_id = session.assessment(facts_id)
    draft = session.draft(session.post(f"{ADHOC}/{assessment_id}/scenarios", inputs).json())
    other_id, others = session.facts("OTHR")
    # Another listing, and other confirmations of the same one.
    changed = inputs | {"values": inputs["values"] | {next(iter(inputs["values"])): "7"}}
    for used, confirmed in ((other_id, others), (facts_id, changed)):
        answer = session.post("/api/dcf/preview", {"session": {"facts_id": used, "inputs": confirmed}, "draft": draft})
        assert (answer.status_code, answer.json()["detail"]) == (409, CONFLICT_TEXT)
    calls = (
        (f"{ADHOC}/{facts_id}/valuation", inputs),
        (f"{ADHOC}/{assessment_id}/scenarios", inputs),
        ("/api/dcf/preview", {"session": {"facts_id": facts_id, "inputs": inputs}, "draft": draft}),
    )
    assert all(session.post(path, body).status_code == 200 for path, body in calls)

    for headers in ({}, {ADHOC_HEADER: "x" * 43}):
        for path, body in calls:
            answer = session.post(path, body, headers)
            assert (answer.status_code, answer.json()) == (404, {"detail": UNKNOWN_ADHOC_MESSAGE})
    session.now += ADHOC_LIFETIME
    for path, body in calls:
        assert session.post(path, body).status_code == 404


def test_requests_of_one_kind_are_not_taken_for_the_other(session):
    """The facts have no scenarios and the assessment no report of its own."""
    facts_id, inputs = session.facts()
    assessment_id = session.assessment(facts_id)

    assert session.post(f"{ADHOC}/{facts_id}/scenarios", inputs).status_code == 404
    assert session.post(f"{ADHOC}/{assessment_id}/valuation", inputs).status_code == 404


def test_preview_needs_exactly_one_basis(session):
    """The saved route stays as it was; a body with both or none of them is refused."""
    facts_id, inputs = session.facts()
    draft = session.draft(session.post(f"{ADHOC}/{session.assessment(facts_id)}/scenarios", inputs).json())
    report = {"facts_id": facts_id, "inputs": inputs}

    for basis in ({}, {"identity": "DEMO-FUNDAMENTALS-E", "session": report}):
        answer = session.post("/api/dcf/preview", {**basis, "draft": draft})
        assert (answer.status_code, answer.json()["detail"]) == (422, PREVIEW_BASIS_MESSAGE)


def test_only_a_verified_public_ticker_of_a_company_is_offered():
    """AC4: a company without a checked listing, or with a symbol of another form, has no ticker."""
    def company(symbol: str | None, origin: str, reason: str | None = None) -> Company:
        """Build one invented company of the picker."""
        return Company("Synthetisch", symbol, "NYQ", "USD", (origin,), f"PRIVATE-{symbol}", reason=reason)

    view = companies_view([
        company("AAA.DE", "Depot"), company("BBB", "Watchlist"), company(None, "Depot"),
        company("CCC", "Watchlist", "Zuordnung ungeprüft"), company("^INDEX", "Watchlist"),
    ])

    assert [item["ticker"] for item in view["companies"]] == ["AAA.DE", "BBB", None, None, None]


def test_company_of_the_snapshot_is_requested_by_its_public_ticker_only(session):
    """AC4: neither the group nor the key of a company reaches the inbox."""
    companies = [
        company for company in session.client.get("/api/companies").json()["companies"] if company["ticker"]
    ]
    assert companies

    for company in companies:
        request_id = session.file(kind="facts", ticker=company["ticker"])
        stored = json.loads((session.store.root / "requests" / f"{request_id}.json").read_text())
        assert stored.keys() == {"id", "kind", "ticker", "requested_at", "session"}
        assert stored["ticker"] == company["ticker"]


def test_wrong_session_cannot_ask_for_or_read_an_assessment(session):
    """AC4: another session knows neither the facts nor the answer."""
    facts_id, _ = session.facts()
    request_id = session.assessment(facts_id)
    mine, session.headers = session.headers, {}
    session.file(kind="facts", ticker=TICKER)
    assert session.headers != mine

    refused = session.post(ADHOC, {"kind": "assessment", "ticker": TICKER, "facts_id": facts_id, "consent": True})

    assert (refused.status_code, refused.json()["detail"]) == (422, FAILURES["facts_unavailable"][1])
    assert session.client.get(f"{ADHOC}/{request_id}/result", headers=session.headers).status_code == 404


def test_hosted_adhoc_capability_is_bound_to_the_verified_account(hosted, tmp_path):
    """AC3: a member or a newly bound owner cannot reuse another account's capability."""
    store = AdhocStore(tmp_path / "hosted-jobs", clock=hosted.clock)
    jobs = AdhocRequestClient(store)
    app = hosted.app(adhoc=jobs)
    owner, member = hosted.client(app), hosted.client(app)
    headers = _headers(_sign_in(owner, _OWNER))
    _sign_in(member)
    body = {"kind": "facts", "ticker": TICKER}
    _private(owner.post(ADHOC, headers={**headers, ADHOC_HEADER: "short"}, json=body), 422)
    created = _private(owner.post(ADHOC, headers=headers, json=body), 200).json()
    capability = {ADHOC_HEADER: created["capability"]}
    headers |= capability
    status_path = f'{ADHOC}/{created["id"]}'
    result_path = status_path + "/result"
    assert _private(owner.post(ADHOC, headers=headers, json=body), 200).json() == created
    assert store.finish(created["id"], _demo_facts(TICKER))

    # Rebinding the host leaves both accounts and the inbox in place.
    new_owner = hosted.client(hosted.app(owner_subject=_MEMBER, adhoc=jobs))
    _sign_in(new_owner, _MEMBER)
    for path in (status_path, result_path):
        _private(owner.get(path), 404)
        _private(owner.get(path, headers=capability), 200)
        _private(member.get(path, headers=capability), 403)
        denied = _private(new_owner.get(path, headers=capability), 404)
        assert denied.json() == {"detail": UNKNOWN_ADHOC_MESSAGE}


def test_disabled_model_is_reported_without_a_start(session, tmp_path):
    """AC4: without the operator's opt-in the request ends with its reason."""
    facts_id, _ = session.facts()
    request_id = session.file(kind="assessment", ticker=TICKER, facts_id=facts_id, consent=True)
    started = tmp_path / "started"
    environ = fake_cli(tmp_path / "bin", f": > '{started}'") | {"ADHOC_LLM_ENABLED": "0"}

    assert run_assessments(session.store, environ) == 1

    state = session.status(request_id)
    assert (state["status"], state["code"], state["reason"]) == ("failed", "llm_disabled", FAILURES["llm_disabled"][1])
    assert not started.exists()
    # The refusal is final for this request; nothing is left to process.
    assert run_assessments(session.store, environ) == 0


def test_bad_output_is_discarded_without_showing_it(session, tmp_path):
    """AC4: an unusable answer ends the request; its text reaches nobody."""
    facts_id, inputs = session.facts()
    request_id = session.file(kind="assessment", ticker=TICKER, facts_id=facts_id, consent=True)

    run_assessments(session.store, fake_cli(tmp_path / "bin", "echo 'Geheime Modellaussage'"))

    state = session.status(request_id)
    assert (state["status"], state["code"]) == ("failed", "invalid_output")
    assert "Geheime" not in json.dumps(state)
    assert session.post(f"{ADHOC}/{request_id}/scenarios", inputs).status_code == 404


def test_model_timeout_is_reported_and_may_be_asked_again(session, tmp_path):
    """AC4: a run over its time limit fails, and a new consent files a new request."""
    facts_id, _ = session.facts()
    wanted = {"kind": "assessment", "ticker": TICKER, "facts_id": facts_id, "consent": True}
    request_id = session.file(**wanted)

    assert run_assessment(
        session.store, request_id, fake_cli(tmp_path / "bin", "exec sleep 60"), timeout_seconds=0.2,
    ) == "cli_timeout"

    assert session.status(request_id)["reason"] == FAILURES["cli_timeout"][1]
    assert session.file(**wanted) != request_id


def test_authorized_scenarios_bind_to_exact_report_and_enforce_owner_and_capability(tmp_path, monkeypatch):
    """AC1/AC4/AC5 (#541): owner+capability required; revisions enqueue R2 only; replay/delete/block add nothing."""
    from portfolio_dashboard.analysis_report import ReportOrigin, UnavailableScenarios
    from portfolio_dashboard.analysis_report_capture import archive_assessment
    from portfolio_dashboard.analysis_report_store import (
        ReplicaOpType,
        SqliteAnalysisReportStore,
        WatchlistIntentStatus,
    )
    from portfolio_dashboard.web import report_access as ra

    now = NOW
    copy_demo_snapshot(tmp_path / "snapshot")
    inputs_dir = tmp_path / "inputs"
    store = AdhocStore(inputs_dir, clock=lambda: now)
    repo = SqliteAnalysisReportStore(tmp_path / "reports", clock=lambda: now, forbidden_roots=(inputs_dir,))
    cfg = ra.ReportAccessConfig(
        enabled=True,
        writer_enabled=True,
        allowed_hosts=("depot.example.ts.net",),
        oidc=ra.ReportOidcConfig(
            issuer="https://idp.example.invalid",
            owner_subject="synthetic-owner",
            client_id="cid",
            client_secret="csecret",
            origin="https://depot.example.ts.net",
        ),
    )
    app = create_app(
        SnapshotSource.from_dir(tmp_path / "snapshot", clock=lambda: now),
        adhoc=AdhocRequestClient(store),
        report_access=cfg,
        report_store=repo,
        clock=lambda: now,
    )
    client = TestClient(app, client=("100.101.1.2", 50000), base_url="https://depot.example.ts.net")
    claims = {
        "is_logged_in": True,
        "iss": "https://idp.example.invalid",
        "sub": "synthetic-owner",
        "aud": "cid",
        "iat": int(now.timestamp()),
        "exp": int(now.timestamp()) + 3600,
    }
    sid, rec = app.state.report_access.sessions.create_session(claims)
    owner_headers = {
        "Origin": "https://depot.example.ts.net",
        ra.CSRF_HEADER_NAME: rec.csrf_token,
        "Cookie": f"{ra.SESSION_COOKIE_NAME}={sid}",
    }

    def file_assessment(ticker: str):
        r = client.post(ADHOC, json={"kind": "facts", "ticker": ticker})
        assert r.status_code == 200
        cap = r.json()["capability"]
        facts_id = r.json()["id"]
        facts_data = _demo_facts(ticker)
        assert store.finish(facts_id, facts_data)
        form = client.get(f"{ADHOC}/{facts_id}/result", headers={ADHOC_HEADER: cap}).json()["result"]["valuation"]["form"]
        inputs = session_inputs(form)
        r = client.post(
            ADHOC,
            json={"kind": "assessment", "ticker": ticker, "facts_id": facts_id, "consent": True, "archival_notice": True},
            headers={**owner_headers, ADHOC_HEADER: cap},
        )
        assert r.status_code == 200, r.text
        req_id = r.json()["id"]
        assert store.finish(req_id, {
            "output": _DEMO_OUTPUT,
            "facts_id": facts_id,
            "model": "synthetic",
            "skill_version": 3,
            "as_of": facts_data["bundle"]["as_of"],
            "completed_at": now.isoformat(),
            "warnings": [],
        })
        outcome = archive_assessment(store, req_id, repo)
        assert outcome.state == "saved", outcome
        return req_id, cap, inputs

    first_id, first_cap, first_inputs = file_assessment(TICKER)
    second_id, second_cap, _ = file_assessment(TICKER)

    # Result GET has no side effects.
    assert client.get(f"{ADHOC}/{first_id}/result", headers={ADHOC_HEADER: first_cap}).status_code == 200
    assert repo.list_dcf_revisions(repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, first_id).report_id) == ()
    first_report = repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, first_id)
    assert isinstance(first_report.ingested.report.scenarios, UnavailableScenarios)
    assert client.get(f"{ADHOC}/{first_id}", headers={ADHOC_HEADER: first_cap}).json()["archive"]["state"] == "saved"

    # Missing owner session -> 401; missing CSRF -> 403; foreign capability -> 404.
    assert client.post(f"{ADHOC}/{first_id}/scenarios", json=first_inputs, headers={ADHOC_HEADER: first_cap}).status_code == 401
    assert client.post(
        f"{ADHOC}/{first_id}/scenarios", json=first_inputs,
        headers={ADHOC_HEADER: first_cap, "Cookie": owner_headers["Cookie"], "Origin": owner_headers["Origin"]},
    ).status_code == 403
    assert client.post(
        f"{ADHOC}/{first_id}/scenarios", json=first_inputs,
        headers={**owner_headers, ADHOC_HEADER: second_cap},
    ).status_code == 404

    # Valid owner + capability attaches revision 1 to first run only.
    res = client.post(f"{ADHOC}/{first_id}/scenarios", json=first_inputs, headers={**owner_headers, ADHOC_HEADER: first_cap})
    assert res.status_code == 200, res.text
    meta = res.json()["report_scenarios"]
    assert (meta["state"], meta["revision_number"], meta["created"]) == ("attached", 1, True)
    assert repo.list_dcf_revisions(repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, second_id).report_id) == ()

    # Identical replay adds nothing.
    replay = client.post(f"{ADHOC}/{first_id}/scenarios", json=first_inputs, headers={**owner_headers, ADHOC_HEADER: first_cap})
    assert replay.status_code == 200
    assert (replay.json()["report_scenarios"]["state"], replay.json()["report_scenarios"]["created"]) == ("unchanged", False)
    assert len(repo.list_dcf_revisions(first_report.report_id)) == 1

    # Changed confirmed input adds revision 2 and enqueues R2 upsert only (watchlist intent stays untouched).
    changed = copy.deepcopy(first_inputs)
    key = next(iter(changed["values"]))
    changed["values"][key] = "999999999"
    res2 = client.post(f"{ADHOC}/{first_id}/scenarios", json=changed, headers={**owner_headers, ADHOC_HEADER: first_cap})
    assert res2.status_code == 200, res2.text
    assert (res2.json()["report_scenarios"]["state"], res2.json()["report_scenarios"]["revision_number"]) == ("attached", 2)
    revs = repo.list_dcf_revisions(first_report.report_id)
    assert len(revs) == 2
    assert revs[1].scenarios.origin == ReportOrigin.WEB_ASSESSMENT.value
    assert revs[1].scenarios.note is not None and "Sicherheitsmarge" in revs[1].scenarios.note
    assert repo.claim_replica_op().op_type is ReplicaOpType.UPSERT
    first_entry = next(item for item in repo.list_history().items if item.report_id == first_report.report_id)
    assert first_entry.watchlist_status is WatchlistIntentStatus.PENDING

    # Blocked valuation adds nothing.
    monkeypatch.setattr(
        "portfolio_dashboard.web.server.build_available_scenarios",
        lambda *_a, **_k: (None, "Bewertung blockiert."),
    )
    blocked = client.post(
        f"{ADHOC}/{first_id}/scenarios", json=changed, headers={**owner_headers, ADHOC_HEADER: first_cap},
    )
    assert blocked.status_code == 200
    assert (blocked.json()["report_scenarios"]["state"], blocked.json()["report_scenarios"]["created"]) == (
        "blocked", False,
    )
    assert len(repo.list_dcf_revisions(first_report.report_id)) == 2
    monkeypatch.undo()

    # Mismatched owner_ref with valid owner session + valid capability -> 403 and no revision.
    second_grant = store._read("archival", second_id)
    assert second_grant is not None
    second_grant["owner_ref"] = "e" * 64
    store._write("archival", second_id, second_grant)
    assert client.post(
        f"{ADHOC}/{second_id}/scenarios", json=first_inputs,
        headers={**owner_headers, ADHOC_HEADER: second_cap},
    ).status_code == 403
    assert repo.list_dcf_revisions(repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, second_id).report_id) == ()

    # Deleted report adds nothing.
    repo.delete_report(first_report.report_id)
    after_delete = client.post(f"{ADHOC}/{first_id}/scenarios", json=changed, headers={**owner_headers, ADHOC_HEADER: first_cap})
    assert after_delete.status_code == 200
    assert (after_delete.json()["report_scenarios"]["state"], after_delete.json()["report_scenarios"]["created"]) == ("absent", False)

