"""Rehearse the auth skill and guide offline (#563, #505).

The start command and the backup command are taken from ``docs/APP_AUTH_SETUP.md`` and run unchanged
with the synthetic SDK and the two products of ``test_web_isolation``.
"""

import importlib
import re
import shlex
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import copy_demo_snapshot
from test_web_isolation import (
    _HOLDING,
    _LIBRARY,
    _LIBRARY_SESSION,
    _MEMBER,
    _NOW,
    _OWNER,
    _STATUS,
    _TREE,
    _TREE_SESSION,
    _client,
    _exchange,
    _Provider,
    _sign_in,
)

from portfolio_dashboard.identity import config as identity_config
from portfolio_dashboard.identity.firebase import FirebaseSessions

_ROOT = Path(__file__).resolve().parents[1]
_SKILL = _ROOT / "skills" / "implement-app-auth" / "SKILL.md"
_GUIDE = _ROOT / "docs" / "APP_AUTH_SETUP.md"
_PAGES = (_GUIDE, _ROOT / "docs" / "APP_AUTH.md", _ROOT / "docs" / "WEB_APP.md")
_HOSTED_SETTINGS = (
    "HOST_OWNER_SUBJECT",
    "HOST_IDENTITY_DIR",
    "PORTFOLIO_SNAPSHOT_DIR",
    "R2_ENDPOINT",
    "R2_BUCKET",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
)


def _block(language, marker):
    """Return the one fenced block of the guide that contains ``marker``."""
    blocks = re.findall(rf"^```{language}\n(.*?)^```$", _GUIDE.read_text(encoding="utf-8"), re.M | re.S)
    [block] = [block for block in blocks if marker in block]
    return block


def _anchors(page):
    """Return the heading anchors of one page, spelled like GitHub does."""
    text = re.sub(r"^```.*?^```$", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", text, re.M)
    }


def _documented_entry_module():
    """Extract and verify the ``python -m ...`` hosted entry from the guide."""
    command = _block("sh", "python -m portfolio_dashboard.web.hosted")
    assert "hosted_host" not in _GUIDE.read_text(encoding="utf-8")
    assert "--proxy-headers" not in command
    for flag in ("--host", "--port", "--ssl-certfile", "--ssl-keyfile"):
        assert flag in command
    match = re.search(r"python -m (\S+)", command)
    assert match is not None
    return match.group(1)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Build apps with the documented module entry, configured through environment variables only."""
    provider = _Provider(lambda: _NOW)
    monkeypatch.setitem(sys.modules, "firebase_admin", SimpleNamespace(
        get_app=provider.admin.get_app, initialize_app=provider.admin.initialize_app, auth=provider.sdk,
    ))
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    module = importlib.import_module(_documented_entry_module())
    # The synthetic tokens carry a fixed sign-in time.
    monkeypatch.setattr(module, "FirebaseSessions", partial(FirebaseSessions, clock=_NOW.timestamp))
    optional = (
        *_HOSTED_SETTINGS,
        "APP_AUTH_FIREBASE_API_KEY", "APP_AUTH_INTRO", "APP_AUTH_SIGN_IN_LABEL",
        "APP_AUTH_EMPTY_AREA_TEXT", "APP_AUTH_TLS_PROXY",
    )

    def build(settings):
        """Start a fresh app like a new process with exactly these settings."""
        for name in (*optional, *_TREE):
            monkeypatch.delenv(name, raising=False)
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        return module.build_app()

    return build


def _rows(directory):
    """Read one product's account mappings."""
    with closing(sqlite3.connect(directory / "identity.sqlite3")) as db:
        return sorted(db.execute("SELECT product_key, issuer, subject, account_id FROM account_mapping"))


def test_the_documented_host_reproduces_the_second_product(host, tmp_path):
    """AC1: one entry point, two configurations, no shared project, session or account."""
    tree_dir, library_dir = tmp_path / "tree-identity", tmp_path / "library-identity"
    snapshot = copy_demo_snapshot(tmp_path / "snapshot")
    tree = _client(host(_TREE | {
        "HOST_IDENTITY_DIR": str(tree_dir), "HOST_OWNER_SUBJECT": _OWNER, "PORTFOLIO_SNAPSHOT_DIR": str(snapshot),
    }), _TREE)
    library = _client(host(_LIBRARY | {
        "HOST_IDENTITY_DIR": str(library_dir), "HOST_OWNER_SUBJECT": _OWNER, "PORTFOLIO_SNAPSHOT_DIR": str(snapshot),
    }), _LIBRARY)
    assert _exchange(tree, _TREE, _MEMBER).status_code == 403
    _sign_in(tree, _TREE, _OWNER)
    _sign_in(library, _LIBRARY, _OWNER)

    assert _HOLDING in tree.get("/api/depot").text
    assert library.get(_STATUS).json()["owner"] is True
    assert "Synthetic Library" in library.get("/").text
    assert set(tree.cookies) == {_TREE_SESSION} and set(library.cookies) == {_LIBRARY_SESSION}
    [tree_row], [library_row] = _rows(tree_dir), _rows(library_dir)
    assert {tree_row[1], library_row[1]} == {
        "https://securetoken.google.com/tree-project", "https://securetoken.google.com/library-project",
    }
    assert tree_row[3] != library_row[3]


@pytest.mark.parametrize("mode", [None, "private", "demo"])
def test_the_documented_host_never_starts_without_sign_in(host, mode, tmp_path):
    """AC3: a missing or other mode ends the start, even with a dataset at hand."""
    settings = {
        "PORTFOLIO_SNAPSHOT_DIR": str(tmp_path),
        "HOST_IDENTITY_DIR": str(tmp_path / "identity"),
        "HOST_OWNER_SUBJECT": _OWNER,
    }
    if mode:
        settings["APP_AUTH_MODE"] = mode
    with pytest.raises(SystemExit, match="APP_AUTH_MODE"):
        host(settings)


def test_disabling_sign_in_keeps_the_mappings_and_never_opens_the_private_app(host, tmp_path):
    """AC4/#505 AC6: incomplete settings exit; backup/restore keeps IDs and an empty dir still admits owner."""
    directory, backup = tmp_path / "tree-identity", tmp_path / "identity-backup.sqlite3"
    running = _TREE | {
        "HOST_IDENTITY_DIR": str(directory), "HOST_OWNER_SUBJECT": _OWNER,
        "PORTFOLIO_SNAPSHOT_DIR": str(copy_demo_snapshot(tmp_path / "snapshot")),
    }
    app = host(running)
    owner = _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    assert _exchange(_client(app, _TREE), _TREE, _MEMBER).status_code == 403
    mappings = _rows(directory)
    command = _block("sh", "source.backup").replace(
        "<Identitätsverzeichnis>", shlex.quote(str(directory)),
    ).replace("<Sicherungsdatei>", shlex.quote(str(backup)))
    subprocess.run(["sh", "-c", command], check=True)
    assert backup.stat().st_mode & 0o077 == 0

    for omitted in ("PORTFOLIO_SNAPSHOT_DIR", "HOST_OWNER_SUBJECT", "HOST_IDENTITY_DIR"):
        disabled = {key: value for key, value in running.items() if key != omitted}
        with pytest.raises(SystemExit, match=omitted):
            host(disabled)

    (directory / "identity.sqlite3").unlink()
    fresh = _client(host(running), _TREE)
    _sign_in(fresh, _TREE, _OWNER)
    assert fresh.get(_STATUS).json()["owner"] is True
    assert _rows(directory) != mappings

    (directory / "identity.sqlite3").unlink()
    restored = directory / "identity.sqlite3"
    restored.write_bytes(backup.read_bytes())
    restored.chmod(0o600)
    again = _client(host(running), _TREE)
    _sign_in(again, _TREE, _OWNER)
    assert again.get(_STATUS).json()["owner"] is True
    assert _rows(directory) == mappings


def test_the_guide_names_exactly_the_settings_the_parser_reads():
    """AC2/#505: the settings table covers every ``APP_AUTH_*`` key and hosted setting."""
    guide_text = _GUIDE.read_text(encoding="utf-8")
    read = set(re.findall(r'"(APP_AUTH_[A-Z_]+)"', Path(identity_config.__file__).read_text(encoding="utf-8")))
    documented = set(re.findall(r"^\| `(APP_AUTH_[A-Z_]+)` \|", guide_text, re.M))
    assert documented == read
    for key in _HOSTED_SETTINGS:
        assert f"| `{key}` |" in guide_text


@pytest.mark.parametrize("page", _PAGES, ids=lambda page: page.name)
def test_local_links_of_the_auth_pages_resolve(page):
    """Check that linked files and headings exist."""
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
        if link.startswith("http"):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        assert target.is_file(), link
        assert not anchor or anchor in _anchors(target), link


def test_the_skill_is_self_contained_and_named_like_its_folder():
    """AC1: valid frontmatter and no link that needs another file of this repository."""
    _, frontmatter, body = _SKILL.read_text(encoding="utf-8").split("---\n", 2)
    fields = dict(line.split(": ", 1) for line in frontmatter.strip().splitlines())
    assert set(fields) == {"name", "description"}
    assert fields["name"] == _SKILL.parent.name and fields["description"].strip()
    assert all(link.startswith("https://") for link in re.findall(r"\]\(([^)\s]+)\)", body))
