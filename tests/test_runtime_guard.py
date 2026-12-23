"""Runtime import guard and offline tab rendering checks (#214)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
APP_PATH = ROOT / "app.py"
FORBIDDEN_MODULES = (
    "yfinance",
    "google.oauth2",
    "sheets_adapter",
    "sheets_session",
    "fundamentals_provider",
    "edgar",
)


def _is_forbidden(module_name: str, forbidden: tuple[str, ...] = FORBIDDEN_MODULES) -> bool:
    """Return whether ``module_name`` matches or lives under any forbidden module."""
    return any(
        module_name == target
        or module_name.startswith(target + ".")
        or module_name.endswith("." + target)
        or ("." + target + ".") in module_name
        for target in forbidden
    )


def test_forbidden_matcher_catches_submodules_and_avoids_partial_names():
    assert _is_forbidden("yfinance")
    assert _is_forbidden("yfinance.ticker")
    assert _is_forbidden("google.oauth2.service_account")
    assert _is_forbidden("portfolio_dashboard.sheets_adapter")
    assert _is_forbidden("portfolio_dashboard.sheets_session")
    assert _is_forbidden("portfolio_dashboard.fundamentals_provider")
    assert _is_forbidden("portfolio_dashboard.edgar")
    assert not _is_forbidden("portfolio_dashboard.edgar_notes")
    assert not _is_forbidden("portfolio_dashboard.config")


def test_app_import_and_all_tabs_leave_forbidden_modules_unloaded():
    """Subprocess guard: demo app rendering leaves network/Sheet/EDGAR modules unloaded."""
    script = f"""
import json
import logging
import sys

logging.disable(logging.CRITICAL)
from streamlit.testing.v1 import AppTest

import app  # noqa: F401

at = AppTest.from_file({str(APP_PATH)!r}, default_timeout=30).run()
assert not at.exception, list(at.exception)
assert not at.error, [e.value for e in at.error]

areas = list(at.radio(key="_dashboard.area").options)
for area in areas:
    at.radio(key="_dashboard.area").set_value(area).run()
    assert not at.exception, (area, list(at.exception))
    assert not at.error, (area, [e.value for e in at.error])
    if area == "Fundamental":
        for opt in list(at.segmented_control(key="exploration.group.fundamental").options):
            at.segmented_control(key="exploration.group.fundamental").set_value(opt).run()
            assert not at.exception, (area, opt, list(at.exception))
            assert not at.error, (area, opt, [e.value for e in at.error])

print(json.dumps({{"areas": areas, "modules": sorted(sys.modules)}}))
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PORTFOLIO_")}
    env["PORTFOLIO_MODE"] = "demo"
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stderr:\n{result.stderr}\nstdout:\n{result.stdout}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert {"Depot", "Watchlist", "Technik", "Fundamental", "Sentiment", "Handbuch"} <= set(
        payload["areas"]
    )
    loaded = [name for name in payload["modules"] if _is_forbidden(name)]
    assert loaded == [], f"Forbidden modules loaded in app runtime: {loaded}"


@pytest.mark.disable_socket
def test_all_tabs_render_with_pytest_socket_blocking_every_host(monkeypatch):
    """Render every top-level tab and Fundamental group with all network hosts blocked."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    at = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not at.exception
    assert not at.error

    areas = list(at.radio(key="_dashboard.area").options)
    assert {"Depot", "Watchlist", "Technik", "Fundamental", "Sentiment", "Handbuch"} <= set(areas)
    for area in areas:
        at.radio(key="_dashboard.area").set_value(area).run()
        assert not at.exception, (area, list(at.exception))
        assert not at.error, (area, [e.value for e in at.error])
        if area == "Fundamental":
            for opt in list(at.segmented_control(key="exploration.group.fundamental").options):
                at.segmented_control(key="exploration.group.fundamental").set_value(opt).run()
                assert not at.exception, (area, opt, list(at.exception))
                assert not at.error, (area, opt, [e.value for e in at.error])
