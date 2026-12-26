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
    # Through stdin, because Linux limits one argument to 32 memory pages (128 KiB with 4 KiB pages).
    # node needs to be told that the snippet is a module, bun does not know the flag.
    command = ["--input-type=module", "-"] if Path(JS_RUNTIME).stem == "node" else ["run", "-"]
    # Far above the usual runtime: a fully loaded Pi needed more than a minute.
    proc = subprocess.run(
        [JS_RUNTIME, *command], input=script, capture_output=True, encoding="utf-8", timeout=180
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)
