"""Tests for the shared snapshot copies and the disabled disk syncs of ``conftest.py``."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from conftest import copy_demo_snapshot, real_copy

from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR


def _analysis_object(directory: Path) -> str:
    """Return the relative name of one analysis file of a synthetic snapshot."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    return manifest["files"]["analysis/MSFT"]["object"]


def test_writing_a_copied_analysis_file_never_reaches_the_shared_master(tmp_path):
    """#393 AC1: copies share read-only analysis files; a test that writes one gets a real copy first."""
    first = copy_demo_snapshot(tmp_path / "first")
    second = copy_demo_snapshot(tmp_path / "second")
    name = _analysis_object(first)
    original = (DEMO_SNAPSHOT_DIR / name).read_bytes()
    # Both names are the master file; read-only, so a write without real_copy() fails instead of spreading.
    assert os.path.samefile(first / name, second / name)
    assert not (first / name).stat().st_mode & 0o222

    real_copy(first / name).write_bytes(b"overwritten")

    assert (first / name).read_bytes() == b"overwritten"
    assert (second / name).read_bytes() == original
    assert (DEMO_SNAPSHOT_DIR / name).read_bytes() == original


def test_core_and_manifest_of_a_copy_are_writable_own_files(tmp_path):
    """Only the analysis files are shared."""
    first = copy_demo_snapshot(tmp_path / "first")
    second = copy_demo_snapshot(tmp_path / "second")

    for path in (first / "manifest.json", *first.glob("core-*.sqlite.gz")):
        assert not os.path.samefile(path, second / path.name)
        assert path.stat().st_mode & 0o200


def test_snapshot_copy_falls_back_to_real_files_when_linking_fails(tmp_path, monkeypatch):
    """A file system without hard links still gets a complete, writable copy."""

    def refuse(source, target):
        raise OSError("no hard links here")

    monkeypatch.setattr(os, "link", refuse)
    first = copy_demo_snapshot(tmp_path / "first")
    second = copy_demo_snapshot(tmp_path / "second")
    name = _analysis_object(first)

    assert not os.path.samefile(first / name, second / name)
    assert (first / name).read_bytes() == (DEMO_SNAPSHOT_DIR / name).read_bytes()
    assert (first / name).stat().st_mode & 0o200


def test_sqlite_connections_stay_without_disk_sync(tmp_path):
    """Code that asks for ``synchronous = FULL``, as the private store does, does not wait for the disk either."""
    with closing(sqlite3.connect(tmp_path / "db.sqlite3")) as db:
        assert db.execute("PRAGMA synchronous").fetchone() == (0,)
        db.execute("PRAGMA synchronous = FULL")
        assert db.execute("PRAGMA synchronous").fetchone() == (0,)


def test_damaged_database_fails_at_first_use_and_not_while_connecting(tmp_path):
    """Error handling after ``connect`` stays under test, as with a plain connection."""
    path = tmp_path / "db.sqlite3"
    path.write_bytes(b"synthetic-damaged-database")
    with closing(sqlite3.connect(path)) as db, pytest.raises(sqlite3.DatabaseError, match="not a database"):
        db.execute("PRAGMA user_version")
