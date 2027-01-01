"""Offline checks of the workflows whose test results the relay reads.

``relay-check.yml`` tests an integration branch on request, ``ci.yml`` every pull request.
Both are read as text because the project has no YAML parser among its dependencies.
"""

import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
WORKFLOW = (WORKFLOWS / "relay-check.yml").read_text(encoding="utf-8")
CI = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")


def top_level_block(name: str) -> list[str]:
    """Return the stripped lines below a top-level key of the workflow.

    :param name: Key without the colon.
    :return: Non-empty lines of its block.
    """
    match = re.search(rf"^{name}:\n((?:[ ]+.*\n|\n)+)", WORKFLOW, re.M)
    assert match, f"{name} block not found"
    return [line.strip() for line in match[1].splitlines() if line.strip()]


def test_workflow_only_runs_on_request_with_read_access():
    assert top_level_block("on") == ["workflow_dispatch:"]
    assert top_level_block("permissions") == ["contents: read"]
    assert WORKFLOW.count("permissions:") == 1
    assert "secrets." not in WORKFLOW


def test_runs_do_not_cancel_each_other():
    assert not re.search(r"^\s*(?:concurrency|cancel-in-progress):", WORKFLOW, re.M)


def test_actions_are_pinned_and_match_ci():
    actions = re.findall(r"uses:\s*(\S+)", WORKFLOW)
    assert len(actions) == 4
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action) for action in actions)
    assert re.findall(r"uses:\s*(\S+)", CI) == actions


@pytest.mark.parametrize("workflow", [WORKFLOW, CI], ids=["relay-check", "ci"])
def test_artifact_is_uploaded_after_failing_tests_too(workflow):
    upload = workflow[workflow.index("- name: Upload output") :]
    assert "if: ${{ !cancelled() }}" in upload
    assert "name: relay-check\n" in upload
    assert "path: ${{ runner.temp }}/relay-check/\n" in upload
    assert "retention-days: 3\n" in upload


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize(
    ("workflow", "lock_option", "files"),
    [
        (WORKFLOW, "--frozen", ["exit_code.txt", "output.txt"]),
        (CI, "--locked", ["commit.txt", "exit_code.txt", "output.txt"]),
    ],
    ids=["relay-check", "ci"],
)
def test_step_runs_the_exact_command_and_keeps_its_result(tmp_path, workflow, lock_option, files, code):
    """Run the step's own shell script with fake ``uv`` and ``git`` programs."""
    script = re.search(r"exit code\n        run: \|\n((?: {10}.*\n)+)", workflow)
    assert script
    programs = tmp_path / "bin"
    programs.mkdir()
    for name, body in {
        "uv": f'echo "uv $*"\necho "to stderr" >&2\nexit {code}',
        "git": '[ "$*" = "rev-parse HEAD" ] && echo abc123',
    }.items():
        (programs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    env = {"PATH": f"{programs}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    # GitHub runs a step without its own shell setting as `bash -e`.
    result = subprocess.run(["bash", "-e", "-c", textwrap.dedent(script[1])], env=env, capture_output=True, check=False)
    assert result.returncode == code
    kept = tmp_path / "relay-check"
    assert sorted(path.name for path in kept.iterdir()) == files
    command = f"uv run {lock_option} pytest -p no:cacheprovider -rs -n 4"
    assert (kept / "output.txt").read_text(encoding="utf-8") == f"{command}\nto stderr\n"
    assert (kept / "exit_code.txt").read_text(encoding="utf-8").strip() == str(code)
    if "commit.txt" in files:
        assert (kept / "commit.txt").read_text(encoding="utf-8") == "abc123\n"
