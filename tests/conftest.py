"""Shared pytest configuration: no host Telegram credentials, no disk syncs and cheap snapshot directories.

A test that needs its own snapshot directory uses :func:`copy_demo_snapshot` or :func:`copy_snapshot`. Their
``analysis/`` files are read-only hard links; a test that writes into one asks :func:`real_copy` first.
"""

import os
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import suppress
from functools import partial
from pathlib import Path

import pytest

from portfolio_dashboard.backend import export

# Read-only copy of the demo snapshot, one per session and therefore one per ``pytest-xdist`` worker.
_demo_master: Path


class _UnsyncedConnection(sqlite3.Connection):
    """SQLite connection that never waits for the disk, also when the code under test asks for it."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Open the connection and switch disk syncs off."""
        super().__init__(*args, **kwargs)
        # The pragma reads the file. A damaged one must fail at its first real use, as in production.
        with suppress(sqlite3.Error):
            super().execute("PRAGMA synchronous = OFF")

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        """Run ``sql``, replacing a later request for disk syncs.

        :param sql: Statement to run.
        :return: Cursor of the statement.
        """
        if sql.startswith("PRAGMA synchronous ="):
            sql = "PRAGMA synchronous = OFF"
        return super().execute(sql, *args)


@pytest.fixture(autouse=True, scope="session")
def _no_disk_sync() -> Iterator[None]:
    """Skip disk syncs: test files need not survive a power cut, and waiting for the SD card is slow."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", lambda fd: None)
        patch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=_UnsyncedConnection))
        yield


def _make_read_only(directory: Path) -> Path:
    """Remove the write permission of every file, so writing through a hard link fails.

    :param directory: Shared snapshot directory.
    :return: The same directory.
    """
    for path in directory.rglob("*"):
        if path.is_file():
            path.chmod(0o444)
    return directory


@pytest.fixture(autouse=True, scope="session")
def _build_demo_master(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Copy the committed demo snapshot once as the source of every test copy."""
    global _demo_master
    target = tmp_path_factory.mktemp("demo_master") / "snapshot"
    _demo_master = _make_read_only(shutil.copytree(export.DEMO_SNAPSHOT_DIR, target))


@pytest.fixture(scope="session")
def demo_export_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Export the synthetic demo snapshot once per session; read-only, copy it with :func:`copy_snapshot`."""
    target = tmp_path_factory.mktemp("demo_export") / "demo"
    export.export_demo(target)
    return _make_read_only(target)


def _link_analysis_or_copy(source: str, target: str) -> None:
    """Hard link an ``analysis/`` file; copy every other file and whatever cannot be linked.

    :param source: File of a shared snapshot directory.
    :param target: File to create.
    """
    if Path(source).parent.name == "analysis":
        with suppress(OSError):
            os.link(source, target)
            return
    shutil.copyfile(source, target)  # Unlike copy2, this leaves the read-only mode behind.


def copy_snapshot(source: Path, target: Path) -> Path:
    """Give a test its own snapshot directory from a read-only one.

    ``core-*.sqlite.gz`` and ``manifest.json`` are real copies, the ``analysis/`` files are hard links.
    Adding, replacing, renaming and deleting files only changes ``target``.

    :param source: Shared snapshot directory.
    :param target: Directory to create.
    :return: ``target``.
    """
    shutil.copytree(source, target, copy_function=_link_analysis_or_copy)
    return target


def copy_demo_snapshot(target: Path) -> Path:
    """Give a test its own copy of the synthetic demo snapshot, see :func:`copy_snapshot`.

    :param target: Directory to create.
    :return: ``target``.
    """
    return copy_snapshot(_demo_master, target)


def real_copy(path: Path) -> Path:
    """Replace a hard-linked snapshot file by an own writable copy, before a test writes into it.

    :param path: File inside a directory made by :func:`copy_snapshot`.
    :return: ``path``.
    """
    data = path.read_bytes()
    path.unlink()
    path.write_bytes(data)
    return path


@pytest.fixture(autouse=True)
def _clear_operator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests send Telegram alerts and write run status files only where they configure it."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("DEPOT_SNAPSHOT_DIR", raising=False)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Delete the temporary files of a passing run; a full run would leave about 2 GB on the Pi.

    ``tmp_path_retention_policy = "failed"`` is no alternative: it frees a path after each test, the next test with a
    similar name reuses it and then hits Streamlit caches keyed by that path.

    :param session: Finished session; only the controller of ``pytest-xdist`` cleans up, never its workers.
    :param exitstatus: Exit code of the run, 0 if all tests passed.
    """
    factory = getattr(session.config, "_tmp_path_factory", None)
    if exitstatus == 0 and factory is not None and not hasattr(session.config, "workerinput"):
        # Private attribute: getbasetemp() would create a directory if no test used one.
        basetemp = factory._basetemp
        if basetemp is not None:
            shutil.rmtree(basetemp, ignore_errors=True)
