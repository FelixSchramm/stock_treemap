"""Rehearse the auth skill and guide offline (#563).

The host entry point and the backup command are taken from ``docs/APP_AUTH_SETUP.md`` and run unchanged
with the synthetic SDK and the two products of ``test_web_isolation``.
"""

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
    _Provider,
    _sign_in,
)

from portfolio_dashboard.identity import config as identity_config
from portfolio_dashboard.identity.firebase import FirebaseSessions

_ROOT = Path(__file__).resolve().parents[1]
_SKILL = _ROOT / "skills" / "implement-app-auth" / "SKILL.md"
_GUIDE = _ROOT / "docs" / "APP_AUTH_SETUP.md"
_PAGES = (_GUIDE, _ROOT / "docs" / "APP_AUTH.md", _ROOT / "docs" / "WEB_APP.md")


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


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Build apps with the documented entry point, configured through environment variables only."""
    provider = _Provider(lambda: _NOW)
    monkeypatch.setitem(sys.modules, "firebase_admin", SimpleNamespace(
        get_app=provider.admin.get_app, initialize_app=provider.admin.initialize_app, auth=provider.sdk,
    ))
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    namespace = {}
    exec(compile(_block("python", "def build_app"), str(_GUIDE), "exec"), namespace)
    # The synthetic tokens carry a fixed sign-in time.
    namespace["FirebaseSessions"] = partial(FirebaseSessions, clock=_NOW.timestamp)
    optional = (
        "PORTFOLIO_SNAPSHOT_DIR", "HOST_OWNER_SUBJECT", "HOST_IDENTITY_DIR",
        "APP_AUTH_FIREBASE_API_KEY", "APP_AUTH_INTRO", "APP_AUTH_SIGN_IN_LABEL",
        "APP_AUTH_EMPTY_AREA_TEXT",
    )

    def build(settings):
        """Start a fresh app like a new process with exactly these settings."""
        for name in (*optional, *_TREE):
            monkeypatch.delenv(name, raising=False)
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
        return namespace["build_app"]()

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
    library = _client(host(_LIBRARY | {"HOST_IDENTITY_DIR": str(library_dir)}), _LIBRARY)
    _sign_in(tree, _TREE, _OWNER)
    _sign_in(library, _LIBRARY, _OWNER)

    assert _HOLDING in tree.get("/api/depot").text
    assert library.get(_STATUS).json()["owner"] is False
    assert library.get("/api/depot").status_code == 403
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
    settings = {"PORTFOLIO_SNAPSHOT_DIR": str(tmp_path), "HOST_IDENTITY_DIR": str(tmp_path / "identity")}
    if mode:
        settings["APP_AUTH_MODE"] = mode
    with pytest.raises(SystemExit, match="hosted"):
        host(settings)


def test_disabling_sign_in_keeps_the_mappings_and_never_opens_the_private_app(host, tmp_path):
    """AC4: the documented safe landing page, then a restore of the mapping and the same account IDs."""
    directory, backup = tmp_path / "tree-identity", tmp_path / "identity-backup.sqlite3"
    running = _TREE | {
        "HOST_IDENTITY_DIR": str(directory), "HOST_OWNER_SUBJECT": _OWNER,
        "PORTFOLIO_SNAPSHOT_DIR": str(copy_demo_snapshot(tmp_path / "snapshot")),
    }
    app = host(running)
    owner, member = _client(app, _TREE), _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    _sign_in(member, _TREE, _MEMBER)
    mappings = _rows(directory)
    command = _block("sh", "source.backup").replace(
        "<Identitätsverzeichnis>", shlex.quote(str(directory)),
    ).replace("<Sicherungsdatei>", shlex.quote(str(backup)))
    subprocess.run(["sh", "-c", command], check=True)
    assert backup.stat().st_mode & 0o077 == 0

    disabled = {key: value for key, value in running.items() if key not in (
        "PORTFOLIO_SNAPSHOT_DIR", "HOST_OWNER_SUBJECT", "APP_AUTH_FIREBASE_API_KEY",
    )}
    closed = host(disabled)
    visitor = _client(closed, _TREE)
    landing = visitor.get("/")
    assert landing.status_code == 200 and 'data-api-key=""' in landing.text
    assert 'data-dashboard="false"' in landing.text and _HOLDING not in landing.text
    old = {"Cookie": f"{_TREE_SESSION}={owner.cookies[_TREE_SESSION]}"}
    for path in ("/api/depot", "/dashboard", "/static/index.html"):
        assert _client(closed, _TREE).get(path, headers=old).status_code == 401
        assert _client(closed, _TREE, peer="100.64.0.7").get(path).status_code == 401
    # The session API stays; even the former owner only gets an empty area.
    former = _client(closed, _TREE)
    _sign_in(former, _TREE, _OWNER)
    assert former.get(_STATUS).json()["owner"] is False
    assert former.get("/api/depot").status_code == 403
    assert _rows(directory) == mappings

    (directory / "identity.sqlite3").unlink()
    restored = directory / "identity.sqlite3"
    restored.write_bytes(backup.read_bytes())
    restored.chmod(0o600)
    again = _client(host(running), _TREE)
    _sign_in(again, _TREE, _OWNER)
    assert again.get(_STATUS).json()["owner"] is True
    assert _rows(directory) == mappings


def test_the_guide_names_exactly_the_settings_the_parser_reads():
    """AC2: the settings table follows the code."""
    read = set(re.findall(r'"(APP_AUTH_[A-Z_]+)"', Path(identity_config.__file__).read_text(encoding="utf-8")))
    documented = set(re.findall(r"^\| `(APP_AUTH_[A-Z_]+)` \|", _GUIDE.read_text(encoding="utf-8"), re.M))
    assert documented == read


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
