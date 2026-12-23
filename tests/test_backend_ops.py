"""Tests for Pi systemd unit files, update script and runbook env template."""

import configparser
import os
import re
import subprocess
from collections import OrderedDict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UNITS_DIR = ROOT / "deploy" / "systemd"
UPDATE_SCRIPT = ROOT / "scripts" / "backend_update.sh"
RUNBOOK = ROOT / "docs" / "PI_BACKEND.md"


class _MultiDict(OrderedDict):
    """Preserve duplicate systemd keys when parsing with configparser."""

    def __setitem__(self, key, value):
        """Append repeated key lines so configparser joins them without losing earlier entries."""
        if key in self and isinstance(self[key], list) and isinstance(value, list):
            self[key].extend(value)
        else:
            super().__setitem__(key, value)


def _parse_unit(path: Path) -> configparser.ConfigParser:
    """Parse a systemd unit file with duplicate keys and % specifiers allowed."""
    parser = configparser.ConfigParser(interpolation=None, strict=False, dict_type=_MultiDict)
    parser.optionxform = str
    with path.open(encoding="utf-8") as handle:
        parser.read_file(handle)
    return parser


def _values(parser: configparser.ConfigParser, section: str, key: str) -> list[str]:
    """Return one or more values for a key in insertion order."""
    return [line for line in parser[section][key].splitlines() if line]


def test_systemd_units_contain_required_keys_and_schedules():
    """AC1: Every unit parses cleanly and carries the required service and timer settings."""
    unit_files = sorted(UNITS_DIR.iterdir())
    names = {path.name for path in unit_files}
    assert names == {
        "depot-daily.service",
        "depot-daily.timer",
        "depot-live.service",
        "depot-live.timer",
        "depot-poll.service",
        "depot-poll.timer",
        "depot-update.service",
    }

    parsed = {path.name: _parse_unit(path) for path in unit_files}

    for name, unit in parsed.items():
        if name.endswith(".service"):
            service = unit["Service"]
            assert service["EnvironmentFile"] == "%h/.config/depot-backend.env", name
            assert service["UMask"] == "0077", name
            assert service["WorkingDirectory"] == "%h/.local/share/depot-backend/current", name

    assert "depot-update.service" in parsed["depot-daily.service"]["Service"]["ExecStartPre"]
    assert parsed["depot-update.service"]["Service"]["ExecStart"].endswith("scripts/backend_update.sh")

    daily_timer = parsed["depot-daily.timer"]
    assert _values(daily_timer, "Timer", "OnCalendar") == ["*-*-* 23:15 Europe/Berlin"]
    assert daily_timer["Timer"]["Persistent"] == "true"

    live_timer = parsed["depot-live.timer"]
    assert _values(live_timer, "Timer", "OnCalendar") == [
        "Mon..Fri *-*-* 08..21:00/15 Europe/Berlin",
        "Mon..Fri *-*-* 22:00,15 Europe/Berlin",
    ]

    poll_timer = parsed["depot-poll.timer"]
    assert _values(poll_timer, "Timer", "OnCalendar") == ["*:*:00"]


def _git(repo: Path, *args: str) -> str:
    """Run git in a temporary repository with deterministic author metadata."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    """Create a bare-like upstream layout with a clone at the expected repo path."""
    home = tmp_path / "home"
    base = home / ".local" / "share" / "depot-backend"
    upstream = tmp_path / "upstream"
    upstream.mkdir(parents=True)
    _git(upstream, "init", "-b", "main")
    (upstream / "version.txt").write_text("v1\n", encoding="utf-8")
    _git(upstream, "add", "version.txt")
    _git(upstream, "commit", "-m", "v1")
    sha = _git(upstream, "rev-parse", "HEAD")

    base.mkdir(parents=True)
    repo = base / "repo"
    subprocess.run(["git", "clone", str(upstream), str(repo)], check=True, capture_output=True)
    return home, upstream, sha


def _commit(repo: Path, label: str) -> str:
    """Add a new commit on main and return its full SHA."""
    (repo / "version.txt").write_text(f"{label}\n", encoding="utf-8")
    _git(repo, "add", "version.txt")
    _git(repo, "commit", "-m", label)
    return _git(repo, "rev-parse", "HEAD")


def _write_fake_uv(bin_dir: Path, log_file: Path, *, fail_pytest: bool) -> None:
    """Create a fake uv executable that logs invocations and simulates test outcomes."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    uv = bin_dir / "uv"
    pytest_exit = 1 if fail_pytest else 0
    uv.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
case "$*" in
    *"pytest"*) exit {pytest_exit} ;;
    *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    uv.chmod(0o755)


def test_backend_update_keeps_current_on_failing_pytest(tmp_path: Path):
    """AC2: A failing pytest run leaves current unchanged, cleans up and alerts."""
    home, upstream, sha1 = _init_repo(tmp_path)
    base = home / ".local" / "share" / "depot-backend"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    _write_fake_uv(bin_dir, log_file, fail_pytest=False)
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    first = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr
    current = base / "current"
    assert current.resolve() == (base / "releases" / sha1).resolve()

    sha2 = _commit(upstream, "v2")
    _write_fake_uv(bin_dir, log_file, fail_pytest=True)
    log_file.write_text("", encoding="utf-8")
    failed = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert failed.returncode != 0
    assert current.resolve() == (base / "releases" / sha1).resolve()
    assert not (base / "releases" / sha2).exists()
    calls = log_file.read_text(encoding="utf-8")
    assert "sync --frozen" in calls
    assert "run --frozen pytest -q" in calls
    assert "alert update-failed" in calls


def test_backend_update_switches_publishes_and_keeps_three_releases(tmp_path: Path):
    """AC2: Passing updates switch current, publish when a DB exists and retain at most 3 releases."""
    home, upstream, sha1 = _init_repo(tmp_path)
    base = home / ".local" / "share" / "depot-backend"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    db_file = tmp_path / "master.sqlite"
    db_file.write_bytes(b"")
    _write_fake_uv(bin_dir, log_file, fail_pytest=False)
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": str(db_file),
    }

    shas = [sha1]
    for label in ("v2", "v3", "v4"):
        if label != "v2":
            shas.append(_commit(upstream, label))
        else:
            result = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            shas.append(_commit(upstream, label))
        result = subprocess.run(
            ["bash", str(UPDATE_SCRIPT), "--ref", "origin/main"],
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    current = base / "current"
    assert current.resolve() == (base / "releases" / shas[-1]).resolve()
    retained = sorted(p.name for p in (base / "releases").iterdir())
    assert len(retained) == 3
    assert set(retained) == set(shas[-3:])
    assert "run --frozen python -m portfolio_dashboard.backend publish" in log_file.read_text(encoding="utf-8")

    # Re-running on the same SHA exits cleanly without calling pytest again.
    log_file.write_text("", encoding="utf-8")
    same = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert same.returncode == 0
    assert log_file.read_text(encoding="utf-8") == ""


def test_backend_update_alerts_from_new_release_when_publish_fails(tmp_path: Path):
    """A post-switch publish failure keeps current on the new release and alerts from it."""
    home, upstream, _sha1 = _init_repo(tmp_path)
    base = home / ".local" / "share" / "depot-backend"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    db_file = tmp_path / "master.sqlite"
    db_file.write_bytes(b"")
    _write_fake_uv(bin_dir, log_file, fail_pytest=False)
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": str(db_file),
    }

    first = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr

    sha2 = _commit(upstream, "v2")
    uv = bin_dir / "uv"
    uv.write_text(
        f"""#!/usr/bin/env bash
echo "$(pwd -P) :: $*" >> "{log_file}"
case "$*" in
    *"publish"*) exit 1 ;;
    *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    uv.chmod(0o755)
    log_file.write_text("", encoding="utf-8")

    failed = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert failed.returncode != 0
    assert (base / "current").resolve() == (base / "releases" / sha2).resolve()
    alert_lines = [line for line in log_file.read_text(encoding="utf-8").splitlines() if "alert update-failed" in line]
    assert alert_lines == [f"{(base / 'releases' / sha2).resolve()} :: run --frozen python -m portfolio_dashboard.backend alert update-failed"]


@pytest.mark.parametrize("args", [["--unknown"], ["--ref"], ["--ref="]])
def test_backend_update_rejects_invalid_arguments(tmp_path: Path, args: list[str]):
    """Invalid CLI flags fail fast before touching any directory."""
    env = {**os.environ, "HOME": str(tmp_path)}
    result = subprocess.run(["bash", str(UPDATE_SCRIPT), *args], env=env, capture_output=True, text=True)
    assert result.returncode == 2


def test_env_template_contains_only_placeholders():
    """AC5: The documented env template contains placeholders only and no secrets or real IDs."""
    text = RUNBOOK.read_text(encoding="utf-8")
    match = re.search(r"```dotenv\n(.*?)\n```", text, re.DOTALL)
    assert match is not None
    lines = [line.strip() for line in match.group(1).splitlines() if line.strip() and not line.strip().startswith("#")]
    assert lines
    seen_keys = set()
    for line in lines:
        key, sep, value = line.partition("=")
        assert sep == "=", line
        assert re.fullmatch(r"[A-Z0-9_]+", key), key
        assert re.fullmatch(r"<[^>]+>", value), f"{key} must use a <...> placeholder, got {value!r}"
        seen_keys.add(key)
    assert {"DEPOT_DB_PATH", "R2_ACCOUNT_ID", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"} <= seen_keys
