"""Opt-in CLI runner of the model assessment (#155): synthetic facts, fake CLI, fake clock.

The fake CLI is a real script named ``claude`` on a ``PATH`` that holds nothing else, so the
process handling is tested as it runs and the installed CLI cannot be reached.
"""

import copy
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep

import pytest
from test_analysis_bundle import demo_fact_bundle

from portfolio_dashboard.analysis_demo import demo_analysis
from portfolio_dashboard.backend import adhoc_llm
from portfolio_dashboard.backend.adhoc import (
    ADHOC_LIFETIME,
    ASSESSMENT_KIND,
    AdhocStore,
)
from portfolio_dashboard.backend.adhoc_llm import (
    FAILURES,
    MODEL,
    SKILL_PATH,
    run_assessment,
)
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.request_client import AdhocRequestClient

# 21:30 in Berlin: the Berlin day ends an hour before the UTC day.
NOW = datetime(2026, 12, 20, 20, 30, tzinfo=UTC)
MINE, THEIRS = "a" * 64, "b" * 64
TICKER = "MSFT"  # Listing of the synthetic demo bundle.

RECORDING_CLI = """#!{python} -I
import json, os, pathlib, sys, time
log = pathlib.Path({log!r})
call = {{"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "files": os.listdir(),
        "stdin": sys.stdin.read()}}
pathlib.Path("left-behind").write_text("synthetic")
with (log / "calls").open("a") as calls:
    calls.write(json.dumps(call) + "\\n")
while (log / "wait").exists():
    time.sleep(0.01)
sys.stdout.write((log / "answer").read_text())
sys.exit(int((log / "exit").read_text()))
"""
# Leaves a helper process in its group that keeps standard output open.
FORKING_CLI = """#!/bin/sh
sleep 60 &
echo $$ $! > '{log}/pids'
{then}
"""
# Its helper processes keep creating files in the working folder until they are killed.
WRITING_CLI = """#!/bin/sh
for n in 1 2 3 4 5 6 7 8; do
  (i=0; while :; do i=$((i+1)); : > "$n-$i"; done) &
done
wait
"""


class Harness:
    """Store, fake clock and fake CLI of one test."""

    def __init__(self, tmp_path: Path, bundle: dict, answer: dict) -> None:
        """Install the recording CLI, which prints ``answer``."""
        self.now = NOW
        self.bundle = bundle
        self.log = tmp_path / "log"
        self.log.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.store = AdhocStore(tmp_path / "PRIVATE-PATH", clock=lambda: self.now)
        self.environ = {"ADHOC_LLM_ENABLED": "1", "CLAUDE_CODE_OAUTH_TOKEN": "test-token", "PATH": str(self.bin)}
        self.answer(answer)
        self.exit_code(0)
        self.install(RECORDING_CLI.format(python=sys.executable, log=str(self.log)))

    def install(self, script: str) -> None:
        """Replace the fake CLI."""
        (self.bin / "claude").write_text(script)
        (self.bin / "claude").chmod(0o700)

    def answer(self, answer: object) -> None:
        """Set what the CLI prints: text, or an object as JSON."""
        (self.log / "answer").write_text(answer if isinstance(answer, str) else json.dumps(answer))

    def exit_code(self, code: int) -> None:
        """Set the exit code of the CLI."""
        (self.log / "exit").write_text(str(code))

    def calls(self) -> list[dict]:
        """Return what each started CLI process saw."""
        path = self.log / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def facts(self, *, session: str = MINE, ticker: str = TICKER, result: object = None) -> str:
        """File a finished facts request and return its id."""
        job = self.store.add("facts", ticker, session)
        self.store.finish(job.id, {"bundle": self.bundle} if result is None else result)
        return job.id

    def request(self, facts_id: str | None = None, **changes: object) -> str:
        """File an assessment with consent and return its id."""
        values = {"ticker": TICKER, "session": MINE, "consent": True} | changes
        facts_id = facts_id or self.facts()
        return self.store.add(
            ASSESSMENT_KIND, values["ticker"], values["session"], facts_id=facts_id, consent=values["consent"],
        ).id

    def run(self, request_id: str, **options: object) -> str:
        """Run the assessment with this environment."""
        return run_assessment(self.store, request_id, self.environ, **options)


@pytest.fixture(scope="module")
def bundle() -> dict:
    """:return: the synthetic demo fact bundle."""
    return demo_fact_bundle()


@pytest.fixture(scope="module")
def answer() -> dict:
    """:return: the example of SKILL.md without the statements on withheld facts."""
    text = SKILL_PATH.read_text(encoding="utf-8")
    example = json.loads(re.search(r"```json\n(.*?)```", text, re.DOTALL).group(1))
    withheld = ("dcf.", "quality.manually_supplemented.")
    for section in ("risks", "plausibility"):
        example[section] = [
            item for item in example[section] if not any(i.startswith(withheld) for i in item["fact_ids"])
        ]
        assert example[section]
    return example


@pytest.fixture
def harness(tmp_path, bundle, answer) -> Harness:
    """:return: a store with a clock and a fake CLI that answers correctly."""
    return Harness(tmp_path, copy.deepcopy(bundle), copy.deepcopy(answer))


def _refused(harness: Harness, request_id: str, code: str) -> None:
    """Assert that a job ends with a code and its German reason, without a process or a counted start."""
    assert harness.run(request_id) == code
    assert harness.store.status(request_id) == {
        "id": request_id, "status": "rejected", "reason": FAILURES[code][1], "code": code,
    }
    assert harness.store.result(request_id) is None
    assert harness.calls() == []
    assert not (harness.store.root / "llm_starts.txt").exists()


def _alive(pid: int) -> bool:
    """Tell whether a process still runs; a zombie waiting for init does not."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except (FileNotFoundError, ProcessLookupError):
        return False


def _assert_group_ended(harness: Harness) -> None:
    """Assert that the forking CLI and its helper process are gone."""
    pids = [int(pid) for pid in (harness.log / "pids").read_text().split()]
    assert len(pids) == 2
    deadline = monotonic() + 5
    while any(map(_alive, pids)) and monotonic() < deadline:
        sleep(0.01)
    assert not any(map(_alive, pids))


# AC1: no subprocess without flag, consent, the same session and unexpired input


@pytest.mark.parametrize("flag", [None, "", "0", "true", "11"])
def test_without_the_server_flag_nothing_starts(harness, flag):
    """AC1: only ``ADHOC_LLM_ENABLED=1`` enables the runner."""
    harness.environ.pop("ADHOC_LLM_ENABLED")
    if flag is not None:
        harness.environ["ADHOC_LLM_ENABLED"] = flag
    _refused(harness, harness.request(), "llm_disabled")


def test_without_consent_nothing_starts(harness):
    """AC1: consent belongs to each request and is off unless given."""
    _refused(harness, harness.request(consent=False), "consent_missing")
    job = harness.store.add(ASSESSMENT_KIND, TICKER, MINE, facts_id=harness.facts())
    _refused(harness, job.id, "consent_missing")


@pytest.mark.parametrize("token", [None, "", "   "], ids=["missing", "empty", "spaces"])
def test_without_a_token_nothing_starts(harness, token):
    """AC2 (#436): a missing or blank subscription token rejects without counting a start."""
    harness.environ.pop("CLAUDE_CODE_OAUTH_TOKEN")
    if token is not None:
        harness.environ["CLAUDE_CODE_OAUTH_TOKEN"] = token
    _refused(harness, harness.request(), "login_missing")
    counter = harness.store.root / "llm_starts.txt"
    counter.write_text("2026-12-20")
    request_id = harness.request()
    assert harness.run(request_id) == "login_missing"
    assert harness.store.status(request_id) == {
        "id": request_id, "status": "rejected", "reason": FAILURES["login_missing"][1], "code": "login_missing",
    }
    assert counter.read_text() == "2026-12-20"
    assert harness.calls() == []


def test_disabled_or_unconsented_runs_keep_their_codes_without_a_token(harness):
    """AC3 (#436): server flag and consent are still reported first without a token."""
    harness.environ.pop("CLAUDE_CODE_OAUTH_TOKEN")
    harness.environ.pop("ADHOC_LLM_ENABLED")
    _refused(harness, harness.request(), "llm_disabled")
    harness.environ["ADHOC_LLM_ENABLED"] = "1"
    _refused(harness, harness.request(consent=False), "consent_missing")


def test_facts_of_another_session_start_nothing(harness):
    """AC1: a session cannot have the facts of another one assessed."""
    _refused(harness, harness.request(harness.facts(session=THEIRS)), "facts_unavailable")


def test_expired_input_starts_nothing(harness):
    """AC1: neither expired facts nor an expired or unknown assessment reach the model."""
    facts_id = harness.facts()
    harness.now += timedelta(hours=1)
    request_id = harness.request(facts_id)
    harness.now = NOW + ADHOC_LIFETIME
    _refused(harness, request_id, "facts_unavailable")

    late = harness.request()
    harness.now += ADHOC_LIFETIME
    for request_id in (late, "00000000-0000-4000-8000-000000000000", "../escape"):
        assert harness.run(request_id) == "expired_input"
    assert harness.store.status(late) is None
    assert harness.calls() == []


def test_unfinished_or_missing_facts_start_nothing(harness):
    """The job must refer to a finished facts request, not to any other id."""
    running = harness.store.add("facts", TICKER, MINE)
    harness.store.report(running.id, "running")
    _refused(harness, harness.request(running.id), "facts_unavailable")
    _refused(harness, harness.request("00000000-0000-4000-8000-000000000000"), "facts_unavailable")
    _refused(harness, harness.request(harness.request()), "facts_unavailable")


def test_facts_of_another_listing_or_form_start_nothing(harness, bundle):
    """The job, its facts request and the bundle must name the same listing."""
    _refused(harness, harness.request(ticker="ORCL"), "facts_invalid")
    _refused(harness, harness.request(harness.facts(ticker="ORCL"), ticker="ORCL"), "facts_invalid")
    without_price = {name: facts for name, facts in bundle["sections"].items() if name != "price"}
    for broken in (
        {}, {"bundle": None}, {"bundle": []}, {"bundle": bundle | {"schema_version": 2}},
        {"bundle": bundle | {"sections": without_price}},
        {"bundle": bundle | {"sections": bundle["sections"] | {"price": ["text"]}}},
    ):
        _refused(harness, harness.request(harness.facts(result=broken)), "facts_invalid")


def test_a_missing_cli_or_skill_is_reported_without_a_start(harness, monkeypatch, tmp_path):
    """An incomplete installation is no used-up start."""
    with monkeypatch.context() as patch:
        patch.setattr(adhoc_llm, "SKILL_PATH", tmp_path / "missing.md")
        _refused(harness, harness.request(), "runner_unavailable")
    (harness.bin / "claude").unlink()
    _refused(harness, harness.request(), "runner_unavailable")


def test_a_facts_request_is_never_run_or_overwritten(harness):
    """Passing the wrong kind of job is a programming error and leaves the facts alone."""
    facts_id = harness.facts()
    with pytest.raises(ValueError):
        harness.run(facts_id)
    assert harness.store.result(facts_id) == {"bundle": harness.bundle}
    assert harness.calls() == []


def test_the_web_client_still_files_facts_only(harness):
    """No activation: the public request path does not know assessments."""
    with pytest.raises(ValueError):
        AdhocRequestClient(harness.store).submit(ASSESSMENT_KIND, TICKER)
    assert not harness.store.root.exists()


@pytest.mark.parametrize(
    "change",
    [{"consent": 1}, {"consent": "true"}, {"consent": None}, {"facts_id": None}, {"facts_id": "../escape"},
     {"extra": 1}, {"kind": "facts"}],
)
def test_a_malformed_assessment_record_counts_as_absent(harness, change):
    """Consent is a JSON ``true``, and the facts are named by a UUID4."""
    request_id = harness.request()
    path = harness.store.root / "requests" / f"{request_id}.json"
    path.write_text(json.dumps(json.loads(path.read_bytes()) | change))
    assert harness.run(request_id) == "expired_input"
    assert harness.calls() == []


# AC2: only public facts and the skill text, isolated and cleaned up


def test_the_cli_sees_only_public_facts_and_the_skill(harness, monkeypatch):
    """AC2: markers for everything private reach neither arguments, input, environment nor folder."""
    monkeypatch.setenv("GITHUB_TOKEN", "PRIVATE-TOKEN")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "PRIVATE-TOKEN")
    harness.environ |= {"ANTHROPIC_API_KEY": "PRIVATE-TOKEN", "HOME": "/PRIVATE-PATH"}
    sections = harness.bundle["sections"]
    harness.bundle["positions"] = ["PRIVATE-HOLDING"]
    sections["holdings"] = [sections["price"][0] | {"id": "holdings.PRIVATE-HOLDING"}]
    sections["price"][0]["cost_basis"] = "PRIVATE-HOLDING"
    sections["dcf"][0]["value"] = "PRIVATE-MANUAL"
    for status in ("manually_supplemented", "unconfirmed_assumptions"):
        sections["data_quality"].append(
            sections["price"][0] | {"id": f"quality.{status}.x", "value": "PRIVATE-MANUAL"}
        )
    facts_id = harness.facts(result={"bundle": harness.bundle, "note": "PRIVATE-HOLDING"})
    request_id = harness.request(facts_id)

    assert harness.run(request_id) == "done"

    (call,) = harness.calls()
    for private in ("PRIVATE", MINE, request_id, facts_id, str(harness.bin), str(Path.cwd())):
        assert private not in json.dumps(call)
    received = json.loads(call["stdin"])
    assert set(received) == {"schema_version", "as_of", "ticker", "synthetic", "sections"}
    assert set(received["sections"]) == set(sections) - {"holdings", "dcf"}
    # The rest arrives unchanged.
    for section in ("identity", "fundamentals", "revenue", "reverse_dcf", "sec_events"):
        assert received["sections"][section] == sections[section]


def test_the_cli_runs_with_fixed_arguments_in_an_empty_folder(harness):
    """AC2: no tools, no project context, a minimal environment and a new folder per run."""
    for _ in range(2):
        assert harness.run(harness.request()) == "done"

    first, second = harness.calls()
    argv = first["argv"]
    assert argv == second["argv"]
    options = dict(zip(argv, argv[1:]))
    assert options["--tools"] == options["--setting-sources"] == ""
    assert options["--model"] == MODEL
    assert options["--system-prompt"].startswith(SKILL_PATH.read_text(encoding="utf-8"))
    assert {"--print", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(argv)
    for call in (first, second):
        assert call["files"] == []
        assert call["env"].pop("PATH") == "/bin:/usr/bin"
        assert call["env"].pop("HOME") == call["env"].pop("TMPDIR") == call["cwd"]
        assert call["env"] == {
            "LANG": "C.UTF-8",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_OAUTH_TOKEN": "test-token",
        }
        assert not Path(call["cwd"]).exists()
    assert first["cwd"] != second["cwd"]


def test_only_the_subscription_token_reaches_the_cli(harness):
    """AC1 (#436): neither a marker variable nor ``ANTHROPIC_API_KEY`` passes into the process."""
    harness.environ |= {"MARKER_VAR": "PRIVATE-MARKER", "ANTHROPIC_API_KEY": "PRIVATE-API-KEY"}

    assert harness.run(harness.request()) == "done"

    (call,) = harness.calls()
    env = call["env"]
    assert env.pop("PATH") == "/bin:/usr/bin"
    assert env.pop("HOME") == env.pop("TMPDIR") == call["cwd"]
    assert env == {
        "LANG": "C.UTF-8",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": "test-token",
    }


@pytest.mark.parametrize("outcome", ["done", "cli_failed", "cli_timeout"])
def test_the_token_never_leaves_the_process_environment(harness, capsys, caplog, outcome):
    """AC4 (#436): the token stays out of argv, prompt, stdin, store files, output and logs."""
    token = "secret-oauth-marker-436"
    harness.environ["CLAUDE_CODE_OAUTH_TOKEN"] = token
    timeout = 900
    if outcome == "cli_failed":
        harness.exit_code(1)
    elif outcome == "cli_timeout":
        (harness.log / "wait").touch()
        timeout = 1
    request_id = harness.request()

    try:
        assert harness.run(request_id, timeout_seconds=timeout) == outcome
    finally:
        (harness.log / "wait").unlink(missing_ok=True)

    (call,) = harness.calls()
    assert token not in json.dumps({key: value for key, value in call.items() if key != "env"})
    assert harness.store.status(request_id)["status"] == ("done" if outcome == "done" else "failed")
    if outcome == "done":
        assert harness.store.result(request_id) is not None
    files = [path for path in harness.store.root.rglob("*") if path.is_file()]
    assert files
    for path in files:
        assert token.encode() not in path.read_bytes()
    captured = capsys.readouterr()
    assert token not in captured.out
    assert token not in captured.err
    assert token not in caplog.text


def test_a_failing_cli_yields_no_result_and_leaves_no_folder(harness):
    """AC2: the folder goes after a failure as well; the answer of a failed run is ignored."""
    harness.exit_code(3)
    request_id = harness.request()

    assert harness.run(request_id) == "cli_failed"

    status = harness.store.status(request_id)
    assert (status["status"], status["reason"]) == ("failed", "Das Modellprogramm ist fehlgeschlagen. (Exitcode 3)")
    assert harness.store.result(request_id) is None
    (call,) = harness.calls()
    assert not Path(call["cwd"]).exists()


def test_a_cli_that_cannot_be_executed_is_reported(harness):
    """A broken program file ends the job instead of the worker."""
    harness.install("#!/nonexistent/interpreter\n")
    assert harness.run(harness.request()) == "cli_failed"


# AC3: one at a time, at most five starts per Berlin day, no second start of a duplicate


def test_one_job_at_a_time_under_a_lock_of_its_own(harness, tmp_path):
    """AC3: while the CLI runs, further jobs stay pending and the backend lock is free."""
    first, second = harness.request(), harness.request()
    (harness.log / "wait").touch()
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(harness.run, first)
        try:
            deadline = monotonic() + 30
            while not harness.calls() and monotonic() < deadline:
                sleep(0.01)
            assert harness.store.status(first)["status"] == "running"
            assert harness.run(second) == harness.run(first) == "busy"
            assert harness.store.status(second) is None
            with backend_lock(tmp_path / "depot.db"):
                pass
        finally:
            (harness.log / "wait").unlink()
        assert running.result() == "done"
    assert len(harness.calls()) == 1
    assert harness.run(second) == "done"
    assert len(harness.calls()) == 2


def test_second_adhoc_command_while_assessment_runs_exits_without_second_process(harness, tmp_path, monkeypatch):
    """AC5 (#437): while an assessment holds llm.lock, poll's lock is free and a second adhoc exits cleanly."""
    from portfolio_dashboard.backend import __main__ as cli

    first, second = harness.request(), harness.request()
    for name in ("ADHOC_LLM_ENABLED", "CLAUDE_CODE_OAUTH_TOKEN", "PATH"):
        monkeypatch.setenv(name, harness.environ[name])
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(harness.store.root.parent))
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(cli, "AdhocStore", lambda _inputs: harness.store)
    (harness.log / "wait").touch()
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(harness.run, first)
        try:
            deadline = monotonic() + 30
            while not harness.calls() and monotonic() < deadline:
                sleep(0.01)
            assert harness.store.status(first)["status"] == "running"
            with backend_lock(tmp_path / "depot.db"):
                pass
            assert cli.main(["adhoc"]) == 0
            assert harness.store.status(second) is None
            assert len(harness.calls()) == 1
        finally:
            (harness.log / "wait").unlink()
        assert running.result() == "done"


def test_a_duplicate_does_not_start_the_model_again(harness):
    """AC3: neither the same job nor a second request for the same facts starts a run."""
    facts_id = harness.facts()
    first, second = harness.request(facts_id), harness.request(facts_id)

    assert harness.run(first) == harness.run(first) == "done"
    assert harness.run(second) == harness.run(second) == "duplicate_request"
    assert harness.store.status(first)["status"] == "done"
    assert harness.store.status(second)["reason"] == FAILURES["duplicate_request"][1]
    assert len(harness.calls()) == 1


@pytest.mark.parametrize("backlog", [20, 80])
@pytest.mark.parametrize("with_report_store", [False, True])
def test_a_batch_reads_request_records_in_proportion_to_the_backlog(
    harness, answer, monkeypatch, tmp_path, backlog, with_report_store,
):
    """Count synthetic inbox reads, including jobs above the daily start limit."""
    requests = [harness.request() for _ in range(backlog)]
    reads = 0
    starts = 0
    read = harness.store._read

    def count_read(folder, request_id):
        """Count reads of request records, including repeated reads of the same file."""
        nonlocal reads
        reads += folder == "requests"
        return read(folder, request_id)

    def model(*_args):
        """Return the synthetic answer without starting a subprocess."""
        nonlocal starts
        starts += 1
        return json.dumps(answer).encode()

    monkeypatch.setattr(harness.store, "_read", count_read)
    monkeypatch.setattr(adhoc_llm, "_run_cli", model)

    report_store = _report_store(tmp_path) if with_report_store else None
    assert adhoc_llm.run_assessments(harness.store, harness.environ, report_store=report_store) == backlog
    # The report store adds a recovery scan and a refresh after each of five completions.
    assert reads <= (32 if with_report_store else 16) * backlog
    assert starts == 5
    outcomes = [harness.store.status(request_id) for request_id in requests]
    assert Counter(status.get("code", status["status"]) for status in outcomes) == {
        "done": 5, "daily_limit_reached": backlog - 5,
    }


def test_a_batch_continues_after_one_job_times_out_writing_its_start(harness, monkeypatch):
    """Leave a job with a transient filesystem timeout pending and continue the batch."""
    first = harness.request()
    harness.now += timedelta(seconds=1)
    second = harness.request()
    write_atomic = adhoc_llm._write_atomic

    def time_out_once(path, data):
        """Fail the first update of the daily start counter."""
        monkeypatch.setattr(adhoc_llm, "_write_atomic", write_atomic)
        raise TimeoutError("synthetic filesystem timeout")

    monkeypatch.setattr(adhoc_llm, "_write_atomic", time_out_once)

    assert adhoc_llm.run_assessments(harness.store, harness.environ) == 2
    assert harness.store.status(first) is None
    assert harness.store.status(second)["status"] == "done"
    assert len(harness.calls()) == 1


def test_a_batch_rejects_a_duplicate_completed_earlier_in_the_batch(harness):
    """A completion under the batch lock suppresses the next job for the same facts."""
    facts_id = harness.facts()
    first = harness.request(facts_id)
    harness.now += timedelta(seconds=1)
    duplicate = harness.request(facts_id)

    assert adhoc_llm.run_assessments(harness.store, harness.environ) == 2
    assert harness.store.status(first)["status"] == "done"
    assert harness.store.status(duplicate)["code"] == "duplicate_request"
    assert len(harness.calls()) == 1


def test_a_batch_sees_another_runners_completion_during_archival(harness, tmp_path, monkeypatch):
    """Reacquiring the lock also sees completed jobs filed after the batch started."""
    first = harness.request()
    harness.now += timedelta(seconds=1)
    facts_id = harness.facts()
    duplicate = harness.request(facts_id)
    other_store = AdhocStore(harness.store.root.parent, clock=lambda: harness.now)

    def archive(_store, request_id, _report_store):
        """Run a second worker while the first has released its assessment lock."""
        assert request_id == first
        newcomer = harness.request(facts_id)
        assert run_assessment(other_store, newcomer, harness.environ) == "done"

    monkeypatch.setattr(adhoc_llm, "archive_assessment", archive)

    assert adhoc_llm.run_assessments(
        harness.store, harness.environ, report_store=_report_store(tmp_path), recover=False,
    ) == 2
    assert harness.store.status(duplicate)["code"] == "duplicate_request"
    assert len(harness.calls()) == 2


def test_a_failed_run_is_final_but_a_new_request_may_retry(harness):
    """A failure is kept for its job; only a new, again confirmed request starts another run."""
    facts_id = harness.facts()
    harness.exit_code(1)
    failed = harness.request(facts_id)
    assert harness.run(failed) == "cli_failed"
    harness.exit_code(0)
    assert harness.run(failed) == "cli_failed"
    assert len(harness.calls()) == 1
    assert harness.run(harness.request(facts_id)) == "done"


def test_a_job_left_running_by_a_crash_is_not_started_again(harness):
    """The lock is free, so the reported run is dead; the model may have been paid for already."""
    request_id = harness.request()
    harness.store.report(request_id, "running")
    assert harness.run(request_id) == "interrupted"
    assert harness.store.status(request_id)["status"] == "failed"
    assert harness.calls() == []


def test_the_sixth_start_of_a_berlin_day_is_refused(harness):
    """AC3: failed runs count too, and the count restarts at midnight in Berlin, not in UTC."""
    harness.exit_code(1)
    assert harness.run(harness.request()) == "cli_failed"
    harness.exit_code(0)
    for _ in range(4):
        assert harness.run(harness.request()) == "done"

    harness.now = datetime(2026, 12, 20, 22, 59, 59, tzinfo=UTC)
    sixth = harness.request()
    assert harness.run(sixth) == "daily_limit_reached"
    assert harness.store.status(sixth) == {
        "id": sixth, "status": "rejected", "code": "daily_limit_reached",
        "reason": "Die fünf Einschätzungen für heute sind aufgebraucht. Ab morgen geht es wieder.",
    }
    assert len(harness.calls()) == 5

    harness.now += timedelta(seconds=1)
    assert harness.run(harness.request()) == "done"
    assert len(harness.calls()) == 6
    # Earlier days are dropped, so the file cannot grow.
    assert (harness.store.root / "llm_starts.txt").read_text() == "2026-12-21"


# AC4: the time limit ends the whole process group


def test_the_time_limit_kills_the_whole_process_group(harness):
    """AC4: a CLI above the one-second limit ends as ``cli_timeout`` without an orphan."""
    harness.install(FORKING_CLI.format(log=harness.log, then="wait"))
    request_id = harness.request()
    started = monotonic()

    assert harness.run(request_id, timeout_seconds=1) == "cli_timeout"

    assert 1 <= monotonic() - started < 30
    _assert_group_ended(harness)
    assert harness.store.status(request_id)["reason"] == FAILURES["cli_timeout"][1]
    assert harness.store.result(request_id) is None


def test_a_helper_process_does_not_survive_or_delay_a_finished_run(harness):
    """A helper that keeps standard output open is ended with the run."""
    harness.install(FORKING_CLI.format(log=harness.log, then=f"cat '{harness.log}/answer'"))
    assert harness.run(harness.request(), timeout_seconds=30) == "done"
    _assert_group_ended(harness)


def test_helpers_writing_until_they_are_killed_leave_no_folder(harness, monkeypatch, tmp_path):
    """AC2 and AC4: cleanup waits for the killed group and keeps the code ``cli_timeout``."""
    folders = tmp_path / "temporary"
    folders.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folders))
    harness.install(WRITING_CLI)
    for _ in range(5):
        assert harness.run(harness.request(), timeout_seconds=0.2) == "cli_timeout"
    assert list(folders.iterdir()) == []


@pytest.mark.parametrize(("timed_out", "expected"), [(True, "cli_timeout"), (False, "cli_failed")])
def test_folder_cleanup_failure_preserves_a_cli_timeout(harness, monkeypatch, timed_out, expected):
    """#449: a cleanup error only decides the outcome if the CLI has not timed out."""
    wait = subprocess.Popen.wait
    cleanup = tempfile.TemporaryDirectory.cleanup

    def wait_for_cli(process, timeout=None):
        """Simulate a time limit during the timed wait and still reap the child."""
        if timed_out and timeout is not None:
            raise subprocess.TimeoutExpired(process.args, timeout)
        return wait(process, timeout=timeout)

    def fail_cleanup(directory):
        """Inject a cleanup error without retaining test files."""
        cleanup(directory)
        raise OSError("synthetic cleanup failure")

    monkeypatch.setattr(subprocess.Popen, "wait", wait_for_cli)
    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", fail_cleanup)
    request_id = harness.request()

    assert harness.run(request_id) == expected
    assert harness.store.status(request_id) == {
        "id": request_id, "status": "failed", "reason": FAILURES[expected][1], "code": expected,
    }
    assert harness.store.result(request_id) is None


def test_the_defaults_are_fifteen_minutes_and_five_starts():
    """AC3 and AC4: the limits that hold unless the caller sets others."""
    assert run_assessment.__kwdefaults__ == {
        "timeout_seconds": 900,
        "daily_limit": 5,
        "report_store": None,
    }
    # The validator has no time limit; a runaway answer must not reach it.
    assert adhoc_llm.MAX_OUTPUT_BYTES == 64 * 1024


# AC5: only a validated answer becomes a result


@pytest.mark.parametrize(
    "text",
    ["", "Es tut mir leid.", "[]", "{", '{"schema_version": 1}', "[" * 100_000],
    ids=["empty", "prose", "list", "cut off", "incomplete", "nested too deeply"],
)
def test_malformed_output_yields_no_result(harness, text):
    """AC5: anything but one complete JSON object is discarded."""
    harness.answer(text)
    request_id = harness.request()
    assert harness.run(request_id) == "invalid_output"
    assert harness.store.status(request_id)["status"] == "failed"
    assert harness.store.result(request_id) is None


@pytest.mark.parametrize(
    ("extra", "codes"),
    [
        ('"x": NaN', ""),
        ('"x": 1e999', ""),
        (r'"x": "\ud83d"', ""),
        (
            f'"scenario_drivers": {{"base": {{"wacc": 1{"0" * 400}}}}}',
            " (invalid_driver, invalid_statement, missing_driver, missing_scenario)",
        ),
        ('"summary": [{"text": "Quelle.", "urls": ["https://[broken"]}]', " (invalid_url)"),
        (f'"x": "{"a" * adhoc_llm.MAX_OUTPUT_BYTES}"', ""),
    ],
    ids=["nan", "infinity", "lone surrogate", "integer beyond float", "broken url", "oversized"],
)
def test_malformed_values_yield_no_result(harness, answer, extra, codes):
    """AC5: an otherwise valid answer with such a value ends the job, not the worker."""
    harness.answer(json.dumps(answer)[:-1] + f", {extra}}}")
    request_id = harness.request()
    assert harness.run(request_id) == "invalid_output"
    # Finding codes only if the answer got as far as the validator.
    assert harness.store.status(request_id)["reason"] == FAILURES["invalid_output"][1] + codes
    assert harness.store.result(request_id) is None


def test_a_blocking_finding_yields_no_result_and_names_only_its_code(harness, answer):
    """AC5: an unverified number discards the answer; no model text gets into the status."""
    answer = copy.deepcopy(answer)
    answer["summary"].append({"text": "Der Kurs verdoppelt sich auf 987 USD.", "fact_ids": ["price.last_close"]})
    harness.answer(answer)
    request_id = harness.request()

    assert harness.run(request_id) == "invalid_output"

    reason = harness.store.status(request_id)["reason"]
    assert reason == f"{FAILURES['invalid_output'][1]} (unverified_number)"
    assert harness.store.result(request_id) is None
    assert not (harness.store.root / "results" / f"{request_id}.json").exists()


def test_a_citation_of_withheld_facts_is_refused(harness, answer):
    """The answer is checked against what the model received, not against the whole bundle."""
    answer = copy.deepcopy(answer)
    answer["risks"].append({"text": "Der Terminalwert dominiert.", "fact_ids": ["dcf.base.terminal_value_share"]})
    harness.answer(answer)
    request_id = harness.request()
    assert harness.run(request_id) == "invalid_output"
    assert "unknown_fact_id" in harness.store.status(request_id)["reason"]


def test_a_valid_result_keeps_citations_origin_and_warnings(harness, answer, bundle):
    """AC5: the stored result names its sources, facts id, model, skill version, timestamps and warnings."""
    answer = copy.deepcopy(answer)
    answer["events"].append(
        {"text": "Der Auftrag umfasst 4,2 Mrd. USD.", "fact_ids": [], "urls": ["https://example.com/order"]}
    )
    harness.answer(answer)
    facts_id = harness.facts()
    request_id = harness.request(facts_id)

    assert harness.run(request_id) == "done"

    assert harness.store.status(request_id) == {"id": request_id, "status": "done"}
    assert harness.store.result(request_id) == {
        "output": answer,
        "facts_id": facts_id,
        "model": "claude-opus-5-6",
        "skill_version": 3,
        "as_of": bundle["as_of"],
        "completed_at": harness.now.isoformat(),
        "warnings": [
            {"code": "web_sourced_number", "path": f"events[{len(answer['events']) - 1}]", "detail": "4,2"},
        ],
    }


def test_runner_rejects_legacy_v1_and_bad_opportunities_before_storage(harness, answer):
    """AC1 (#538): new runner assessments require schema v2 and valid opportunities citations."""
    legacy = copy.deepcopy(answer)
    legacy["schema_version"] = 1
    del legacy["opportunities"]
    harness.answer(legacy)
    legacy_id = harness.request()
    assert harness.run(legacy_id) == "invalid_output"
    assert "unsupported_schema_version" in harness.store.status(legacy_id)["reason"]
    assert harness.store.result(legacy_id) is None

    bad_opp = copy.deepcopy(answer)
    bad_opp["opportunities"] = [
        {"text": "Unbelegte Chance.", "fact_ids": ["nonexistent.fact"], "urls": []}
    ]
    harness.answer(bad_opp)
    bad_id = harness.request()
    assert harness.run(bad_id) == "invalid_output"
    assert "unknown_fact_id" in harness.store.status(bad_id)["reason"]
    assert harness.store.result(bad_id) is None


def revenue_facts(*ends: str) -> dict:
    """:return: the part of a bundle the named fiscal years are derived from."""
    facts = [{"id": f"revenue.FY{end[:4]}", "period": {"end": end}} for end in ends]
    growth = [{"id": "revenue.growth.FY2099", "period": {"end": "2099-12-31"}}]
    return {"sections": {"revenue": facts + growth}}


def test_the_model_is_told_the_fiscal_years_of_the_calculation(harness):
    """AC1 (#356): valuation date 2026-10-31 and reported FY2025 make FY2027 year 1."""
    demo = demo_analysis()
    # Already 1 November in Berlin: the calculation takes the UTC day, so the note must too.
    harness.now = datetime(2026, 10, 31, 23, 30, tzinfo=UTC)
    harness.bundle = demo.bundle
    harness.answer(demo.output)
    ticker = demo.bundle["ticker"]

    assert harness.run(harness.request(harness.facts(ticker=ticker), ticker=ticker)) == "done"

    argv = harness.calls()[0]["argv"]
    prompt = argv[argv.index("--system-prompt") + 1]
    assert "The valuation date is 2026-10-31. The base is FY2025" in prompt
    assert "(ends 2025-12-31)" in prompt
    assert "- year 1: FY2027, ends 2027-12-31" in prompt
    assert "total growth from FY2025 to FY2027, also covering what is not reported yet in between: FY2026." in prompt
    for year in demo.scenarios.assumptions[0].years:
        assert f"- year {year.year}: FY{year.period.end.year}, ends {year.period.end}\n" in prompt


@pytest.mark.parametrize(
    ("today", "ends", "first", "sentence"),
    [
        (date(2026, 1, 1), ("2024-12-31", "2025-12-31"), "FY2026, ends 2026-12-31", "from FY2025 to FY2026."),
        (date(2026, 7, 1), ("2026-06-30", "2025-06-30"), "FY2027, ends 2027-06-30", "from FY2026 to FY2027."),
        (
            date(2026, 10, 31), ("2023-12-31",), "FY2027, ends 2027-12-31",
            "from FY2023 to FY2027, also covering what is not reported yet in between: FY2024, FY2025, FY2026.",
        ),
    ],
    ids=["following-year", "june-year-end-unordered", "several-unreported"],
)
def test_year_one_follows_the_newest_revenue_year(today, ends, first, sentence):
    """AC2 (#356): without an unreported year in between, year 1 is the directly following year."""
    note = adhoc_llm._forecast_years(revenue_facts(*ends), today)

    assert f"- year 1: {first}\n" in note
    assert f"total growth {sentence}\n" in note


def test_an_unknown_fiscal_year_end_is_said_and_no_year_is_invented():
    """AC3 (#356): without an annual revenue fact the note names no year at all."""
    bundle = {"sections": {"revenue": [{"id": "revenue", "value": None, "reason": "revenue_unavailable"}]}}

    note = adhoc_llm._forecast_years(bundle, date(2026, 10, 31))

    assert "The end of the last reported fiscal year is unknown" in note
    assert not re.search(r"FY|\d{4}", note)


@pytest.mark.parametrize("period", [None, {}, {"end": "soon"}], ids=["none", "no-end", "no-date"])
def test_a_revenue_fact_without_a_usable_year_end_starts_no_model(harness, bundle, period):
    """A damaged facts file ends the job; it neither guesses a year nor counts a start."""
    harness.bundle = copy.deepcopy(bundle)
    for fact in harness.bundle["sections"]["revenue"]:
        fact["period"] = period
    request_id = harness.request()

    assert harness.run(request_id) == "facts_invalid"
    assert harness.calls() == []
    assert not (harness.store.root / "llm_starts.txt").exists()


# --- #541: automatic report capture, bounded recovery and privacy ---------------


def _grant_archival(harness: Harness, request_id: str, owner_ref: str = "f" * 64) -> None:
    """Attach a server-side archival grant directly to an assessment filed in ``harness``."""
    job = harness.store.job(request_id)
    assert job is not None and job.facts_id is not None
    harness.store._write("archival", job.id, {
        "id": job.id,
        "session": job.session,
        "ticker": job.ticker,
        "facts_id": job.facts_id,
        "owner_ref": owner_ref,
        "archival_notice": True,
        "notice_version": 1,
        "granted_at": job.requested_at.isoformat(),
    })


def _report_store(tmp_path: Path):
    """Create an isolated private SQLite report store outside the ad-hoc inbox."""
    from portfolio_dashboard.analysis_report_store import SqliteAnalysisReportStore

    return SqliteAnalysisReportStore(
        tmp_path / "reports",
        clock=lambda: NOW,
        forbidden_roots=(tmp_path / "PRIVATE-PATH",),
    )


def test_authorized_assessment_archives_once_without_polling(harness, tmp_path):
    """AC1/AC4 (#541): one sanitized report plus independent Watchlist/R2 ops; repeat is harmless."""
    from portfolio_dashboard.analysis_report import ReportOrigin
    from portfolio_dashboard.analysis_report_store import (
        ReplicaOpStatus,
        WatchlistIntentStatus,
    )

    repo = _report_store(tmp_path)
    facts_id = harness.facts(result={"bundle": harness.bundle, "statements": {"secret": "raw-statement"}})
    request_id = harness.request(facts_id)
    _grant_archival(harness, request_id)

    assert harness.run(request_id, report_store=repo) == "done"
    assert len(harness.calls()) == 1

    # Repeated worker pass neither re-runs the model nor duplicates report/intent/replica op.
    assert adhoc_llm.run_assessments(harness.store, harness.environ, report_store=repo) == 0
    assert harness.run(request_id, report_store=repo) == "done"
    assert len(harness.calls()) == 1

    stored = repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, request_id)
    assert stored is not None
    page = repo.list_history()
    assert len(page.items) == 1
    assert page.items[0].watchlist_status is WatchlistIntentStatus.PENDING
    assert page.items[0].replica_status is ReplicaOpStatus.PENDING
    assert repo.claim_intent() is not None
    assert repo.claim_replica_op() is not None

    # Raw secrets, prompts, tokens, statements, session hashes and owner_ref never enter history.
    payload_text = json.dumps(stored.ingested.report.listing.symbol) + (
        tmp_path / "reports" / "analysis_reports.sqlite3"
    ).read_bytes().decode("latin-1")
    for forbidden in ("test-token", "raw-statement", "Forecast years", MINE, "f" * 64, "llm_starts"):
        assert forbidden not in payload_text

    status = harness.store.archive_status(request_id)
    assert status is not None and status.state == "saved" and status.report_id == stored.report_id

    # After 24h raw files expire while the archived report remains.
    harness.now += ADHOC_LIFETIME
    harness.store.cleanup()
    assert harness.store.job(request_id) is None
    assert harness.store.result(request_id) is None
    assert harness.store.archive_status(request_id) is None
    assert repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, request_id) is not None


def test_negative_and_two_assessments_for_same_symbol_archive_distinctly(harness, tmp_path):
    """AC1/AC2 (#541): accepted negative assessments save, and two runs for one symbol stay separate."""
    from portfolio_dashboard.analysis_report import ReportOrigin

    repo = _report_store(tmp_path)
    first_facts = harness.facts()
    first = harness.request(first_facts)
    _grant_archival(harness, first)
    assert harness.run(first, report_store=repo) == "done"

    second_facts = harness.facts()
    second = harness.request(second_facts)
    _grant_archival(harness, second)
    assert harness.run(second, report_store=repo) == "done"

    assert len(harness.calls()) == 2
    r1 = repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, first)
    r2 = repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, second)
    assert r1 is not None and r2 is not None and r1.report_id != r2.report_id
    assert len(repo.list_history().items) == 2


def test_non_archivable_outcomes_and_temporary_jobs_produce_nothing(harness, tmp_path):
    """AC2/AC4 (#541): temporary, failed, rejected, invalid or mismatched jobs write nothing to history."""
    from portfolio_dashboard.analysis_report_capture import archive_assessment

    repo = _report_store(tmp_path)
    good_answer = json.loads((harness.log / "answer").read_text())

    # Temporary (no archival grant)
    temp_req = harness.request()
    assert harness.run(temp_req, report_store=repo) == "done"
    assert harness.store.archive_status(temp_req) is None

    # Failed invalid output
    bad_req = harness.request()
    _grant_archival(harness, bad_req)
    harness.answer("not json")
    assert harness.run(bad_req, report_store=repo) == "invalid_output"

    # Rejected disabled
    off_req = harness.request()
    _grant_archival(harness, off_req)
    assert run_assessment(harness.store, off_req, harness.environ | {"ADHOC_LLM_ENABLED": "0"}, report_store=repo) == "llm_disabled"

    # Facts-only job
    facts_only = harness.facts()
    assert archive_assessment(harness.store, facts_only, repo).state == "temporary"

    # Mismatched facts_id in stored result
    mismatch_facts = harness.facts()
    mismatch_req = harness.request(mismatch_facts)
    _grant_archival(harness, mismatch_req)
    harness.store.finish(mismatch_req, {
        "output": good_answer,
        "facts_id": "00000000-0000-4000-8000-000000000099",
        "model": MODEL,
        "skill_version": 3,
        "as_of": harness.bundle["as_of"],
        "completed_at": harness.now.isoformat(),
        "warnings": [],
    })
    assert archive_assessment(harness.store, mismatch_req, repo).state == "unsaved"
    assert harness.store.archive_status(mismatch_req).code == "facts_invalid"

    assert repo.list_history().items == ()
    assert repo.claim_intent() is None
    assert repo.claim_replica_op() is None


def test_crash_recovery_and_bounded_storage_failure_without_llm_rerun(harness, tmp_path):
    """AC3 (#541): crash after done recovers once; storage failure stays unsaved and never queues writes."""
    from portfolio_dashboard.analysis_report import ReportOrigin
    from portfolio_dashboard.analysis_report_capture import (
        MAX_ARCHIVE_ATTEMPTS,
        archive_assessment,
        recover_unarchived_assessments,
    )
    from portfolio_dashboard.analysis_report_store import ReportStoreError

    repo = _report_store(tmp_path)
    facts_id = harness.facts()
    request_id = harness.request(facts_id)
    _grant_archival(harness, request_id)

    # Simulate crash after done before archive commit.
    assert harness.run(request_id, report_store=None) == "done"
    assert len(harness.calls()) == 1
    assert repo.list_history().items == ()

    class BusyRepo:
        def save_report(self, *_args, **_kwargs):
            raise ReportStoreError("busy")

    for expected in range(1, MAX_ARCHIVE_ATTEMPTS + 1):
        recover_unarchived_assessments(harness.store, BusyRepo())
        status = harness.store.archive_status(request_id)
        assert status.state == "unsaved"
        assert status.code == "storage_busy"
        assert status.attempts == expected
        assert harness.store.result(request_id) is not None  # Temporary result retained.

    # Once attempts are exhausted, recovery stops retrying even with a healthy repo.
    assert recover_unarchived_assessments(harness.store, repo) == []
    assert repo.list_history().items == ()
    assert len(harness.calls()) == 1

    # Fresh crash-recovery job succeeds on next pass without re-running the model.
    second_facts = harness.facts()
    second_req = harness.request(second_facts)
    _grant_archival(harness, second_req)
    assert harness.run(second_req, report_store=None) == "done"
    assert len(harness.calls()) == 2
    outcomes = recover_unarchived_assessments(harness.store, repo)
    assert [item.state for item in outcomes] == ["saved"]
    assert len(harness.calls()) == 2
    assert (harness.store.root / "llm_starts.txt").read_bytes().splitlines().__len__() == 2

    # Explicit owner deletion prevents resurrection during later recovery.
    saved = repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, second_req)
    assert saved is not None
    repo.delete_report(saved.report_id)
    (harness.store.root / "archive_status" / f"{second_req}.json").unlink()
    deleted_outcome = archive_assessment(harness.store, second_req, repo)
    assert deleted_outcome.state == "deleted"
    assert repo.get_report_by_key(ReportOrigin.WEB_ASSESSMENT, second_req) is None


def test_capture_module_stays_free_of_web_stack():
    """Scope (#541): report capture does not import FastAPI, Starlette, Streamlit or web views."""
    import subprocess

    code = (
        "import sys; import portfolio_dashboard.analysis_report_capture; "
        "bad = [m for m in sys.modules if m.startswith(('fastapi','starlette','streamlit','uvicorn','portfolio_dashboard.web'))]; "
        "assert not bad, bad"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_cli_recovers_before_cleanup_without_rerunning_model(harness, tmp_path, monkeypatch):
    """AC3 (#541): ``backend adhoc`` runs bounded recovery once before ``run_facts`` calls ``cleanup()``."""
    from portfolio_dashboard.backend import __main__ as cli

    facts_id = harness.facts()
    request_id = harness.request(facts_id)
    _grant_archival(harness, request_id)
    assert harness.run(request_id, report_store=None) == "done"

    events: list[str] = []
    recover_flags: list[bool] = []
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("ADHOC_LLM_ENABLED", "0")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEPOT_INPUTS_DIR", "PRIVATE-PATH")
    monkeypatch.setenv("REPORTS_ENABLED", "1")
    monkeypatch.setenv("REPORTS_WRITER_ENABLED", "1")
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(cli, "recover_unarchived_assessments", lambda *_a, **_k: events.append("recover"))
    monkeypatch.setattr(cli, "run_facts", lambda *_a, **_k: events.append("facts"))

    def fake_run_assessments(*_a, **kwargs):
        events.append("assessments")
        recover_flags.append(kwargs.get("recover", True))

    monkeypatch.setattr(cli, "run_assessments", fake_run_assessments)

    assert cli._adhoc_command() == 0
    assert events == ["recover", "facts", "assessments"]
    assert recover_flags == [False]


def test_archive_assessment_skips_when_archive_lock_busy_and_run_assessments_respects_recover_flag(
    harness, tmp_path,
):
    """AC3 (#541): concurrent archive lock contention skips cleanly; ``recover=False`` avoids double retries."""
    from portfolio_dashboard.analysis_report_capture import archive_assessment
    from portfolio_dashboard.analysis_report_store import ReportStoreError
    from portfolio_dashboard.backend.lock import backend_lock

    facts_id = harness.facts()
    request_id = harness.request(facts_id)
    _grant_archival(harness, request_id)
    assert harness.run(request_id, report_store=None) == "done"

    class BusyRepo:
        def save_report(self, *_args, **_kwargs):
            raise ReportStoreError("busy")

    # Seed an unsaved status with 1 attempt, then hold archive.lock to simulate another worker.
    assert archive_assessment(harness.store, request_id, BusyRepo()).attempts == 1
    with backend_lock(harness.store.root / "archive"):
        skipped = archive_assessment(harness.store, request_id, BusyRepo())
    assert skipped.state == "skipped"
    status = harness.store.archive_status(request_id)
    assert status is not None and (status.state, status.attempts) == ("unsaved", 1)

    # Calling run_assessments with recover=False must not burn another attempt.
    assert adhoc_llm.run_assessments(
        harness.store, harness.environ | {"ADHOC_LLM_ENABLED": "0"}, report_store=BusyRepo(), recover=False,
    ) == 0
    assert harness.store.archive_status(request_id).attempts == 1


