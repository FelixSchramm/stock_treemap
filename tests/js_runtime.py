"""Shared runner for JS tests: node if installed, else bun (pattern of swiss-jobs-monitor)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_RUNTIME = shutil.which("node") or shutil.which("bun")


def run_js(script: str) -> object:
    """Run an ES-module snippet and return the JSON it prints; skip without a runtime.

    :param script: Module source that writes one JSON document to stdout.
    :return: Parsed stdout.
    """
    if JS_RUNTIME is None:
        pytest.skip("node or bun not found on PATH")
    # node needs to be told that an ``-e`` snippet is a module, bun does not know the flag.
    flags = ["--input-type=module"] if Path(JS_RUNTIME).stem == "node" else []
    proc = subprocess.run(
        [JS_RUNTIME, *flags, "-e", script], capture_output=True, encoding="utf-8", timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)
