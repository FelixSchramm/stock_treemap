"""Tests for Pi systemd unit files, update script and runbook env template."""

import configparser
import os
import re
import select
import shutil
import signal
import subprocess
from collections import OrderedDict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UNITS_DIR = ROOT / "deploy" / "systemd"
UPDATE_SCRIPT = ROOT / "scripts" / "backend_update.sh"
INSTALL_SCRIPT = ROOT / "scripts" / "install_backend.sh"
WAKE_DIR = "%h/.local/share/depot-backend/wake"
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
        "depot-adhoc.path",
        "depot-adhoc.service",
        "depot-adhoc.timer",
        "depot-daily.service",
        "depot-daily.timer",
        "depot-live.service",
        "depot-live.timer",
        "depot-poll.path",
        "depot-poll.service",
        "depot-poll.timer",
        "depot-update.service",
        "depot-web.service",
    }

    parsed = {path.name: _parse_unit(path) for path in unit_files}

    for name, unit in parsed.items():
        if name.endswith(".service"):
            service = unit["Service"]
            env_files = _values(unit, "Service", "EnvironmentFile")
            if name == "depot-adhoc.service":
                assert env_files == ["%h/.config/depot-backend.env", "-%h/.config/claude-token.env"], name
            else:
                assert env_files == ["%h/.config/depot-backend.env"], name
            assert service["UMask"] == "0077", name
            assert service["WorkingDirectory"] == "%h/.local/share/depot-backend/current", name

    assert "depot-update.service" in parsed["depot-daily.service"]["Service"]["ExecStartPre"]
    assert parsed["depot-update.service"]["Service"]["ExecStart"].endswith("scripts/backend_update.sh")

    # The whole test suite must not slow down the apps on the Pi.
    assert parsed["depot-update.service"]["Service"]["Nice"] == "19"
    assert parsed["depot-update.service"]["Service"]["IOSchedulingClass"] == "idle"

    daily_timer = parsed["depot-daily.timer"]
    assert _values(daily_timer, "Timer", "OnCalendar") == ["*-*-* 23:15 Europe/Berlin"]
    assert daily_timer["Timer"]["Persistent"] == "true"

    live_timer = parsed["depot-live.timer"]
    assert _values(live_timer, "Timer", "OnCalendar") == [
        "Mon..Fri *-*-* 08..21:00/15 Europe/Berlin",
        "Mon..Fri *-*-* 22:00,15 Europe/Berlin",
    ]

    poll_timer = parsed["depot-poll.timer"]
    assert _values(poll_timer, "Timer", "OnCalendar") == ["*:0/5"]

    adhoc_service = parsed["depot-adhoc.service"]["Service"]
    assert adhoc_service["Type"] == "oneshot"
    assert int(adhoc_service["TimeoutStartSec"]) > 5 * 900
    assert adhoc_service["ExecStart"].endswith("python -m portfolio_dashboard.backend adhoc")
    adhoc_timer = parsed["depot-adhoc.timer"]
    assert _values(adhoc_timer, "Timer", "OnCalendar") == ["*:0/5"]
    assert adhoc_timer["Install"]["WantedBy"] == "timers.target"


@pytest.mark.parametrize("name", ["poll", "adhoc"])
def test_path_unit_starts_its_service_while_the_marker_exists(name: str):
    """The marker the app writes, the one systemd watches and the one the service deletes are the same."""
    path, service = _parse_unit(UNITS_DIR / f"depot-{name}.path"), _parse_unit(UNITS_DIR / f"depot-{name}.service")
    # PathChanged would miss a request filed during a run and one waiting at boot.
    assert dict(path["Path"]) == {"PathExists": f"{WAKE_DIR}/{name}"}
    assert path["Install"]["WantedBy"] == "paths.target"
    # Before the search, also when the search fails: otherwise the unit would start again and again.
    assert _values(service, "Service", "ExecStartPre") == [f"-/usr/bin/rm -f {WAKE_DIR}/{name}"]


def test_units_that_leave_a_marker_know_the_directory():
    """The web app files requests; ``poll`` asks for another run when requests of another kind wait."""
    users = {
        path.name for path in UNITS_DIR.glob("*.service")
        if f"DEPOT_WAKE_DIR={WAKE_DIR}" in path.read_text(encoding="utf-8").replace("Environment=", "").splitlines()
    }
    assert users == {"depot-web.service", "depot-poll.service"}


def test_only_adhoc_service_references_claude_token_env():
    """AC3 (#437): only depot-adhoc.service may reference claude-token.env."""
    referencing = [
        path.name
        for path in sorted(UNITS_DIR.iterdir())
        if "claude-token.env" in path.read_text(encoding="utf-8")
    ]
    assert referencing == ["depot-adhoc.service"]


def test_systemd_units_pass_systemd_analyze_verify(tmp_path: Path):
    """AC6 (#437): systemd-analyze --user verify accepts all shipped units when available."""
    analyzer = shutil.which("systemd-analyze")
    if analyzer is None:
        pytest.skip("systemd-analyze is not installed")
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    # The verifier looks up the update script below %h, so the test must not depend on an installed backend.
    home = tmp_path / "home"
    current = home / ".local" / "share" / "depot-backend" / "current"
    current.parent.mkdir(parents=True)
    current.symlink_to(ROOT)
    # It also needs a runtime directory even without a logged-in user session.
    env = {**os.environ, "HOME": str(home), "XDG_RUNTIME_DIR": str(runtime)}
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    result = subprocess.run(
        [analyzer, "--user", "verify", *sorted(UNITS_DIR.iterdir())],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_web_unit_limits_memory_and_serves_port_8505_from_the_env_file():
    """AC1 (#241): the web unit is bounded, uses the shared env file and comes back after a failure."""
    unit = _parse_unit(UNITS_DIR / "depot-web.service")
    service = unit["Service"]
    assert service["MemoryMax"] == "300M"
    assert "DEPOT_WEB_PORT=8505" in _values(unit, "Service", "Environment")
    assert service["EnvironmentFile"] == "%h/.config/depot-backend.env"
    assert service["ExecStart"].endswith("python -m portfolio_dashboard.web")
    assert service["Restart"] == "on-failure"
    # Without a pause five quick bind failures at boot would hit the start limit for good.
    assert int(service["RestartSec"]) > 2
    assert service["SuccessExitStatus"] == "143"
    assert unit["Install"]["WantedBy"] == "default.target"


def _write_fake_systemctl(
    bin_dir: Path, log_file: Path, *, load_state: str = "not-found", web_restart_status: int = 0,
    mcp_active_status: int = 4, mcp_restart_status: int = 0,
) -> None:
    """Log calls and simulate the web load state and the MCP activation and restart results."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
case "$*" in
    *" show "*) echo "{load_state}" ;;
    "--user restart depot-web.service") exit {web_restart_status} ;;
    "--user is-active --quiet depot-mcp.service") exit {mcp_active_status} ;;
    "--user try-restart depot-mcp.service")
        readlink -f "$XDG_DATA_HOME/depot-backend/current" >> "{log_file}"
        exit {mcp_restart_status}
        ;;
esac
""",
        encoding="utf-8",
    )
    systemctl.chmod(0o755)


def _run_install(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess, Path, list[str]]:
    """Run the install script in a temporary HOME with a fake systemctl.

    :return: Finished process, user unit directory and the logged systemctl calls.
    """
    home = tmp_path / "home"
    env_file = home / ".config" / "depot-backend.env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("", encoding="utf-8")
    env_file.chmod(0o600)
    log_file = tmp_path / "systemctl.log"
    _write_fake_systemctl(tmp_path / "bin", log_file)
    env = {**os.environ, "HOME": str(home), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    env.pop("XDG_CONFIG_HOME", None)  # The host's own unit directory must stay untouched.
    result = subprocess.run(["bash", str(INSTALL_SCRIPT), *args], env=env, capture_output=True, text=True)
    calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    return result, home / ".config" / "systemd" / "user", calls


def test_install_with_web_copies_and_enables_the_web_unit(tmp_path: Path):
    """AC2 (#241): ``--web`` installs the web unit and enables it after the reload."""
    result, unit_dir, calls = _run_install(tmp_path, "--web")
    assert result.returncode == 0, result.stderr
    installed = unit_dir / "depot-web.service"
    assert installed.read_bytes() == (UNITS_DIR / "depot-web.service").read_bytes()
    assert calls.index("--user daemon-reload") < calls.index("--user enable --now depot-web.service")


def test_install_with_adhoc_copies_and_enables_the_adhoc_units(tmp_path: Path):
    """AC2 (#437): ``--adhoc`` installs the ad-hoc units and enables its timer and path."""
    result, unit_dir, calls = _run_install(tmp_path, "--adhoc")
    assert result.returncode == 0, result.stderr
    for name in ("depot-adhoc.path", "depot-adhoc.service", "depot-adhoc.timer"):
        assert (unit_dir / name).read_bytes() == (UNITS_DIR / name).read_bytes()
    assert not (unit_dir / "depot-web.service").exists()
    assert calls.index("--user daemon-reload") < calls.index("--user enable --now depot-adhoc.timer depot-adhoc.path")
    assert not any("depot-web" in call for call in calls)


def test_install_with_web_and_adhoc_installs_and_enables_both(tmp_path: Path):
    """AC2 (#437): ``--web --adhoc`` installs and enables both optional features."""
    result, unit_dir, calls = _run_install(tmp_path, "--web", "--adhoc")
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in unit_dir.iterdir()) == sorted(path.name for path in UNITS_DIR.iterdir())
    reload_idx = calls.index("--user daemon-reload")
    assert reload_idx < calls.index("--user enable --now depot-web.service")
    assert reload_idx < calls.index("--user enable --now depot-adhoc.timer depot-adhoc.path")


def test_install_without_web_leaves_the_web_unit_out(tmp_path: Path):
    """AC1 (#437): without options neither the web unit nor the ad-hoc units are installed or enabled."""
    optional = {"depot-web.service", "depot-adhoc.path", "depot-adhoc.service", "depot-adhoc.timer"}
    result, unit_dir, calls = _run_install(tmp_path)
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in unit_dir.iterdir()) == sorted(
        path.name for path in UNITS_DIR.iterdir() if path.name not in optional
    )
    assert "--user enable --now depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path" in calls
    assert not any("depot-web" in call for call in calls)
    assert not any("depot-adhoc" in call for call in calls)


def test_install_again_updates_older_units(tmp_path: Path):
    """An installation from before the path unit gets it, and its changed timer and service."""
    old = tmp_path / "home" / ".config" / "systemd" / "user" / "depot-poll.timer"
    old.parent.mkdir(parents=True)
    old.write_text("[Timer]\nOnCalendar=*:*:00\n", encoding="utf-8")
    result, unit_dir, _ = _run_install(tmp_path)
    assert result.returncode == 0, result.stderr
    for name in ("depot-poll.path", "depot-poll.service", "depot-poll.timer"):
        assert (unit_dir / name).read_bytes() == (UNITS_DIR / name).read_bytes()


def test_install_rejects_unknown_arguments(tmp_path: Path):
    """A mistyped flag installs nothing instead of silently skipping the web app."""
    result, unit_dir, calls = _run_install(tmp_path, "--wbe")
    assert result.returncode == 2
    assert not unit_dir.exists()
    assert calls == []


@pytest.mark.parametrize(("load_state", "restarts"), [("loaded", True), ("not-found", False)])
def test_backend_update_restarts_an_installed_web_unit(tmp_path: Path, load_state: str, restarts: bool):
    """The update restarts the web app under the name of the shipped unit, only when installed."""
    home, _upstream, _sha1 = _init_repo(tmp_path)
    bin_dir = tmp_path / "bin"
    systemctl_log = tmp_path / "systemctl.log"
    _write_fake_uv(bin_dir, tmp_path / "uv.log", fail_pytest=False)
    _write_fake_systemctl(bin_dir, systemctl_log, load_state=load_state)
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    env.pop("XDG_DATA_HOME", None)

    result = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    unit = (UNITS_DIR / "depot-web.service").name
    calls = systemctl_log.read_text(encoding="utf-8").splitlines()
    assert (f"--user restart {unit}" in calls) is restarts


@pytest.mark.parametrize(("active_status", "mcp_restart_status", "web_restart_status"), [
    (0, 0, 0), (3, 0, 0), (4, 0, 0), (0, 5, 0), (0, 0, 5),
], ids=["active", "inactive", "missing", "mcp-restart-failed", "web-restart-failed"])
def test_backend_update_restarts_only_active_mcp(
    tmp_path: Path, active_status: int, mcp_restart_status: int, web_restart_status: int,
):
    """Switch first, restart only active MCP, and keep the new release on restart failure."""
    home, upstream, _sha1 = _init_repo(tmp_path)
    data_dir = home / ".local" / "share"
    base = data_dir / "depot-backend"
    bin_dir = tmp_path / "bin"
    uv_log = tmp_path / "uv.log"
    systemctl_log = tmp_path / "systemctl.log"
    _write_fake_uv(bin_dir, uv_log, fail_pytest=False)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_DATA_HOME": str(data_dir),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": "",
    }
    first = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr

    sha2 = _commit(upstream, "v2")
    release = base / "releases" / sha2
    _write_fake_systemctl(
        bin_dir, systemctl_log, load_state="loaded", web_restart_status=web_restart_status,
        mcp_active_status=active_status, mcp_restart_status=mcp_restart_status,
    )
    result = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == (mcp_restart_status or web_restart_status), result.stderr
    assert (base / "current").resolve() == release and release.is_dir()
    calls = systemctl_log.read_text(encoding="utf-8").splitlines()
    mcp_calls = [line for line in calls if "depot-mcp.service" in line]
    expected = ["--user is-active --quiet depot-mcp.service"]
    if active_status == 0:
        expected.append("--user try-restart depot-mcp.service")
        assert calls[calls.index(expected[-1]) + 1] == str(release)
    assert mcp_calls == expected
    if mcp_restart_status:
        assert "Failed to restart depot-mcp.service" in result.stderr
    if result.returncode:
        assert "alert update-failed" in uv_log.read_text(encoding="utf-8")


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


def _write_fake_uv(bin_dir: Path, log_file: Path, *, fail_pytest: bool, wait_for_signal: bool = False) -> None:
    """Create a fake uv executable that logs invocations and simulates test outcomes.

    A fake systemctl comes with it: on the Pi the real one would restart the running web app.
    """
    _write_fake_systemctl(bin_dir, bin_dir / "systemctl.log")
    uv = bin_dir / "uv"
    pytest_outcome = 'echo "pytest-ready"; exec sleep 60' if wait_for_signal else f"exit {int(fail_pytest)}"
    uv.write_text(
        f"""#!/usr/bin/env bash
set -eu
echo "$*" >> "{log_file}"
case "$*" in
    *" pytest "*)
        [ "${{@: -2:1}}" = --basetemp ]
        basetemp="${{@: -1}}"
        [ "$(dirname -- "$basetemp")" = "$TMPDIR" ]
        mkdir -- "$basetemp"
        touch -- "$basetemp/test-artifact"
        printf 'pytest-temp %s %s\\n' "$(stat -c '%a' -- "$TMPDIR")" "$TMPDIR" >> "{log_file}"
        {pytest_outcome}
        ;;
    *) exit 0 ;;
esac
""",
        encoding="utf-8",
    )
    uv.chmod(0o755)


@pytest.mark.parametrize(("exit_status", "abort_signal"), [
    (0, None), (1, None), (129, signal.SIGHUP), (130, signal.SIGINT), (143, signal.SIGTERM),
], ids=["passed", "failed", "hangup", "interrupt", "terminated"])
def test_backend_update_cleans_only_its_private_pytest_directory(
    tmp_path: Path, exit_status: int, abort_signal: signal.Signals | None,
):
    """Use a private base next to releases and remove it when tests complete or are interrupted."""
    home, _upstream, sha = _init_repo(tmp_path)
    data_dir = home / ".local" / "share"
    base = data_dir / "depot-backend"
    other_run = base / ".pytest.sibling"
    other_run.mkdir()
    marker = other_run / "keep"
    marker.touch()
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    _write_fake_uv(bin_dir, log_file, fail_pytest=exit_status == 1, wait_for_signal=abort_signal is not None)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_DATA_HOME": str(data_dir),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": "",
    }

    with subprocess.Popen(
        ["bash", str(UPDATE_SCRIPT)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True, umask=0o022,
    ) as process:
        try:
            if abort_signal is not None:
                assert select.select([process.stdout], [], [], 10)[0], "pytest never became ready"
                assert process.stdout.readline() == "pytest-ready\n"
                process.send_signal(abort_signal)
            _stdout, stderr = process.communicate(timeout=10)
        finally:
            if process.returncode is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=10)

    assert process.returncode == exit_status, stderr
    [temp_entry] = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.startswith("pytest-temp ")]
    _, mode, directory = temp_entry.split(" ", 2)
    test_dir = Path(directory)
    assert mode == "700"
    assert test_dir.parent == base
    assert test_dir != other_run
    assert not test_dir.exists()
    assert marker.is_file()
    assert (base / "releases" / sha).is_dir() is (exit_status == 0)


def test_backend_update_stops_pytest_on_a_signal_right_after_its_start(tmp_path: Path):
    """A signal before the script reaches ``wait`` must not leave pytest running without its directory."""
    home, _upstream, sha = _init_repo(tmp_path)
    data_dir = home / ".local" / "share"
    base = data_dir / "depot-backend"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    _write_fake_uv(bin_dir, log_file, fail_pytest=False, wait_for_signal=True)
    # Runs before the first command after the start: wait for the stub, then send the signal.
    # The no-op makes bash handle it before that command.
    hook = tmp_path / "hook.sh"
    hook.write_text(
        f"""trap 'if [ -n "$(jobs -pr)" ]; then
    trap - DEBUG
    until grep -q pytest-temp "{log_file}"; do sleep 0.05; done
    kill -TERM "$$"
    :
fi' DEBUG
""",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_DATA_HOME": str(data_dir),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": "",
        "BASH_ENV": str(hook),
    }
    # A pytest stub that survives keeps the output pipe open, so the run would time out.
    result = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True, timeout=10)

    assert result.returncode == 143, result.stderr
    assert not list(base.glob(".pytest.*"))
    assert not (base / "releases" / sha).exists()


def test_backend_update_finishes_the_failure_cleanup_when_a_signal_arrives(tmp_path: Path):
    """A signal while the test files are removed must not skip the release cleanup and the alert."""
    home, upstream, sha1 = _init_repo(tmp_path)
    data_dir = home / ".local" / "share"
    base = data_dir / "depot-backend"
    bin_dir = tmp_path / "bin"
    log_file = tmp_path / "uv.log"
    _write_fake_uv(bin_dir, log_file, fail_pytest=False)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_DATA_HOME": str(data_dir),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEPOT_DB_PATH": "",
    }
    first = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)
    assert first.returncode == 0, first.stderr

    sha2 = _commit(upstream, "v2")
    _write_fake_uv(bin_dir, log_file, fail_pytest=True)
    fake_rm = bin_dir / "rm"
    fake_rm.write_text(
        f"""#!/usr/bin/env bash
case "$*" in *"/.pytest."*) kill -TERM "$PPID" ;; esac
exec "{shutil.which("rm")}" "$@"
""",
        encoding="utf-8",
    )
    fake_rm.chmod(0o755)
    result = subprocess.run(["bash", str(UPDATE_SCRIPT)], env=env, capture_output=True, text=True)

    assert result.returncode == 1, result.stderr
    assert not list(base.glob(".pytest.*"))
    assert not (base / "releases" / sha2).exists()
    assert (base / "current").resolve().name == sha1
    assert "alert update-failed" in log_file.read_text(encoding="utf-8")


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
    """A post-switch publish failure keeps current on the new release, alerts and restarts the web app."""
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

    systemctl_log = tmp_path / "systemctl.log"
    _write_fake_systemctl(bin_dir, systemctl_log, load_state="loaded")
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
    # The next run exits early on this commit, so the web app has to move to the new release now (#332).
    assert "--user restart depot-web.service" in systemctl_log.read_text(encoding="utf-8").splitlines()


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
