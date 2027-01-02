"""Offline regression checks for the hosted container image inspection."""

import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "containers.yml"
DEMO_IN_IMAGE = "/app/.venv/lib/python3.12/site-packages/portfolio_dashboard/demo_snapshot"


@pytest.mark.parametrize("extra", ["", "core-badbeef.sqlite.gz"])
def test_image_audit_rejects_snapshot_files_outside_the_demo_manifest(tmp_path, extra):
    """Run the actual audit on a file list with and without an unreferenced snapshot."""
    script = re.search(
        r"Inspect the web image file list\n        run: \|\n((?: {10}.*\n|\n)+)",
        WORKFLOW.read_text(encoding="utf-8"),
    )
    assert script
    demo = tmp_path / "src/portfolio_dashboard/demo_snapshot"
    demo.mkdir(parents=True)
    files = {
        "core": {"object": "core-c0ffee.sqlite.gz"},
        "analysis/EXAMPLE": {"object": "analysis/EXAMPLE-cafe.sqlite.gz"},
    }
    (demo / "manifest.json").write_text(json.dumps({"files": files}), encoding="utf-8")
    image_files = [f"{DEMO_IN_IMAGE}/{name}" for name in ("manifest.json", "analysis")]
    image_files += [f"{DEMO_IN_IMAGE}/{item['object']}" for item in files.values()]
    if extra:
        image_files.append(f"{DEMO_IN_IMAGE}/{extra}")
    fake_docker = tmp_path / "docker"
    fake_docker.write_text("#!/bin/sh\nprintf '%s\\n' \"$IMAGE_FILES\"\n", encoding="utf-8")
    fake_docker.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "IMAGE_FILES": "\n".join(image_files),
    }
    result = subprocess.run(
        ["bash", "-e", "-c", textwrap.dedent(script[1])],
        cwd=tmp_path, env=env, capture_output=True, text=True, check=False,
    )
    if extra:
        assert result.returncode == 1
        assert "Unexpected snapshot path" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
