"""Tests of ``scripts/web_screenshots.py``: one smoke run, its route list and its failures."""

import importlib.util
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from js_runtime import run_js

from portfolio_dashboard import index_members
from portfolio_dashboard.web.server import STATIC_DIR

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "web_screenshots.py"
_spec = importlib.util.spec_from_file_location("web_screenshots", SCRIPT)
web_screenshots = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web_screenshots)


def test_script_screenshots_one_route(tmp_path):
    """AC1: one route gives a picture of the exact size per width and theme."""
    if shutil.which("chromium") is None:
        pytest.skip("chromium not found on PATH")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(tmp_path), "--route", "depot", "--height", "900"],
        capture_output=True,
        text=True,
        timeout=600,
    )

    # Ubuntu 23.10+ (the CI runner) can forbid the sandbox of an unpackaged Chromium.
    if "No usable sandbox" in result.stderr:
        pytest.skip("chromium cannot start its sandbox here")
    assert result.returncode == 0, result.stderr
    pictures = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    # Width and height stand in the IHDR chunk, right after the PNG signature.
    assert {name: struct.unpack(">II", data[16:24]) for name, data in pictures.items()} == {
        "depot-390-dark.png": (390, 900),
        "depot-390-light.png": (390, 900),
        "depot-1280-dark.png": (1280, 900),
        "depot-1280-light.png": (1280, 900),
    }
    assert pictures["depot-390-dark.png"] != pictures["depot-390-light.png"]


def test_script_stops_without_chromium(tmp_path, monkeypatch):
    """Without Chromium the script says so and starts nothing."""
    monkeypatch.setattr(web_screenshots.shutil, "which", lambda name: None)

    with pytest.raises(SystemExit, match="chromium not found on PATH"):
        web_screenshots.main([str(tmp_path / "shots")])

    assert not (tmp_path / "shots").exists()


def test_script_rejects_non_positive_height(tmp_path, capsys):
    """Chromium must receive a valid screenshot height."""
    with pytest.raises(SystemExit) as exc:
        web_screenshots.main([str(tmp_path / "shots"), "--height", "0"])

    assert exc.value.code == 2
    assert "--height muss mindestens 1 sein" in capsys.readouterr().err
    assert not (tmp_path / "shots").exists()


def test_a_browser_that_writes_no_picture_is_an_error(tmp_path):
    """Chromium may exit with 0 without a picture, leaving the previous capture intact."""
    target = tmp_path / "depot-390-dark.png"
    target.write_bytes(b"old")

    with pytest.raises(SystemExit, match="Kein Screenshot für depot-390-dark.png"):
        web_screenshots._shoot(shutil.which("true"), "about:blank", (390, 900), target, tmp_path)

    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_a_server_that_exits_is_an_error(tmp_path):
    """The script does not wait for a web app that has already stopped."""
    log = tmp_path / "server.log"
    with log.open("wb") as error_log:
        server = subprocess.Popen(
            [sys.executable, "-c", "raise SystemExit('startup failed')"], stderr=error_log
        )
        server.wait(timeout=60)

    with pytest.raises(SystemExit, match=r"Web-Server ist nicht gestartet\.\nstartup failed"):
        web_screenshots._wait_for_server(server, log)


def test_script_covers_every_route_of_the_router():
    """A new tab or sub-area in ``router.js`` must also be listed in the script."""
    router = json.dumps((STATIC_DIR / "js" / "router.js").as_uri())
    routes = run_js(
        f"const {{ TABS }} = await import({router});\n"
        "console.log(JSON.stringify(TABS.flatMap((tab) => tab.subs\n"
        "  ? Object.keys(tab.subs).map((sub) => `${tab.id}/${sub}`) : [tab.id])));"
    )
    details = [route for route in web_screenshots.ROUTES if route.startswith("maerkte/")]
    # Depot is an open tab, so ``router.js`` does not list its sub-areas.
    depot = {"depot/rendite", "depot/risiko"}
    listed = [r for r in web_screenshots.ROUTES if r not in details and r not in depot]

    assert depot <= set(web_screenshots.ROUTES)
    assert listed == routes
    assert details == [f"maerkte/{name}" for name in index_members.members()]
