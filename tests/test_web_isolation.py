"""Offline isolation matrix through the real hosted app factory: two products and three accounts (#562).

``_TREE`` is Stock Tree with a dataset and one explicit owner. ``_LIBRARY`` is a second product that reuses the
identity and sign-in modules with its own settings, account store and branding. Both share one synthetic Admin
SDK which accepts any project's token from any app. Real Firebase refuses a foreign token itself, so every
separation shown here is the app's own. ``docs/APP_AUTH.md`` names what stays unverified.
"""

import json
import logging
import shutil
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import copy_demo_snapshot
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from starlette.routing import Mount

from portfolio_dashboard.analysis_report_store import SqliteAnalysisReportStore
from portfolio_dashboard.backend.adhoc import AdhocStore
from portfolio_dashboard.identity import config as identity_config
from portfolio_dashboard.identity.config import (
    IdentityConfigError,
    parse_identity_config,
)
from portfolio_dashboard.identity.firebase import (
    FirebaseSessions,
    firebase_id_token_issuer,
)
from portfolio_dashboard.identity.store import AccountState, SqliteAccountRepository
from portfolio_dashboard.request_client import (
    AdhocRequestClient,
    LocalRequestClient,
    bind_adhoc_capability,
)
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import server as web_server
from portfolio_dashboard.web.app_auth import AppAuth
from portfolio_dashboard.web.report_access import ReportAccessConfig, ReportOidcConfig
from portfolio_dashboard.web.server import ADHOC_HEADER, STATIC_DIR, create_app
from portfolio_dashboard.web.views.adhoc import _demo_facts

_NOW = datetime(2027, 1, 1, tzinfo=UTC)
_OWNER = "synthetic-owner"
_MEMBER = "synthetic-member"
_OTHER = "synthetic-other"
_STATUS = "/api/auth/session"
_LOGOUT = "/api/auth/logout"
_ADHOC = "/api/adhoc/requests"
_TICKER = "ADHX"
_HOLDING = "Demo-Aktie A"  # A position of the bundled demo data, which stands for the owner's portfolio.
_LATER = "Fri, 01 Jan 2100 00:00:00 GMT"

_TREE = {
    "APP_AUTH_MODE": "hosted", "APP_AUTH_PRODUCT_KEY": "test-tree", "APP_AUTH_PROVIDER_PROJECT": "tree-project",
    "APP_AUTH_ORIGIN": "https://tree.example.test", "APP_AUTH_DISPLAY_NAME": "Test Tree",
    "APP_AUTH_LOGO": "icon.svg", "APP_AUTH_THEME": "dark", "APP_AUTH_FIREBASE_API_KEY": "tree-public-key",
}
_LIBRARY = {
    "APP_AUTH_MODE": "hosted", "APP_AUTH_PRODUCT_KEY": "library", "APP_AUTH_PROVIDER_PROJECT": "library-project",
    "APP_AUTH_ORIGIN": "https://library.example.test", "APP_AUTH_DISPLAY_NAME": "Synthetic Library",
    "APP_AUTH_LOGO": "icon-192.png", "APP_AUTH_THEME": "light", "APP_AUTH_FIREBASE_API_KEY": "library-public-key",
    "APP_AUTH_INTRO": "Deine Regale im Blick.", "APP_AUTH_SIGN_IN_LABEL": "Bibliothek öffnen",
}
_TREE_SESSION = "__Host-test-tree-session"
_LIBRARY_SESSION = "__Host-library-session"


class _Provider:
    """One synthetic Admin SDK and app registry for both products; tokens read ``project.kind.subject``."""

    def __init__(self, clock):
        """Start without apps, revoked accounts or unverified addresses."""
        self.clock = clock
        self.apps = {}
        self.unverified = set()
        self.revoked = set()
        self.admin = SimpleNamespace(get_app=self._get_app, initialize_app=self._initialize_app)
        self.sdk = SimpleNamespace(
            verify_id_token=Mock(side_effect=self._claims),
            verify_session_cookie=Mock(side_effect=self._claims),
            create_session_cookie=Mock(side_effect=lambda token, **_: token.replace(".id.", ".session.")),
        )

    def _get_app(self, name):
        """Answer like ``firebase_admin.get_app`` for an unknown name."""
        if name not in self.apps:
            raise ValueError("Unknown synthetic app")
        return self.apps[name]

    def _initialize_app(self, *, options, name):
        """Register one named app for one project."""
        self.apps[name] = SimpleNamespace(project_id=options["projectId"])
        return self.apps[name]

    def _claims(self, token, *, app, check_revoked):
        """Return the claims of the token's own project, whichever app asks."""
        assert check_revoked
        project, kind, subject = token.split(".")
        if subject in self.revoked:
            raise ValueError(f"Synthetic revocation of {token}")
        issuer = "https://securetoken.google.com" if kind == "id" else "https://session.firebase.google.com"
        return {
            "iss": f"{issuer}/{project}", "aud": project, "sub": subject, "email": f"{subject}@example.test",
            "email_verified": subject not in self.unverified,
            "auth_time": int(_NOW.timestamp()), "exp": int((_NOW + timedelta(hours=8)).timestamp()),
            "firebase": {"sign_in_provider": "password"},
        }


@pytest.fixture
def stack(tmp_path, monkeypatch):
    """Compose both products with a fixed clock, one fake SDK and isolated temporary stores."""
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    clock = Mock(return_value=_NOW)
    provider = _Provider(clock)
    snapshot = copy_demo_snapshot(tmp_path / "snapshot")

    def app(settings, **kwargs):
        """Use the real factory: Stock Tree with data and an owner, the library without either."""
        product = parse_identity_config(settings).product
        key = product.browser.product_key
        sessions = FirebaseSessions(
            product, clock=lambda: clock().timestamp(), load_sdk=lambda: (provider.admin, provider.sdk),
        )
        accounts = SqliteAccountRepository(
            tmp_path / f"{key}-identity", product_key=key,
            issuer=firebase_id_token_issuer(product.browser.provider_project),
            forbidden_roots=(snapshot, STATIC_DIR),
        )
        tree = settings is _TREE
        auth = AppAuth(product, sessions, accounts, owner_subject=_OWNER if tree else None)
        source = SnapshotSource.from_dir(snapshot, clock=clock) if tree else None
        return create_app(source, app_auth=auth, clock=clock, **kwargs)

    def mappings(settings):
        """Read one product's account store, which does not exist before its first account."""
        database = tmp_path / f'{settings["APP_AUTH_PRODUCT_KEY"]}-identity' / "identity.sqlite3"
        if not database.exists():
            return []
        with closing(sqlite3.connect(database)) as db:
            return db.execute("SELECT product_key, issuer, subject, account_id FROM account_mapping").fetchall()

    return SimpleNamespace(
        app=app, mappings=mappings, clock=clock, provider=provider, snapshot=snapshot, root=tmp_path,
    )


def _client(app, settings, *, peer="127.0.0.1"):
    """Open one offline browser on a product's own origin with a controlled connected peer."""
    return TestClient(app, base_url=settings["APP_AUTH_ORIGIN"], client=(peer, 42000))


def _headers(client, csrf):
    """Return the same-origin mutation headers."""
    return {"Origin": str(client.base_url).rstrip("/"), "X-CSRF-Token": csrf}


def _exchange(client, settings, subject):
    """Submit a synthetic token of ``settings``' provider project with the current browser proof."""
    csrf = client.get(_STATUS).json()["csrf_token"]
    token = f'{settings["APP_AUTH_PROVIDER_PROJECT"]}.id.{subject}'
    return client.post(_STATUS, headers=_headers(client, csrf), json={"id_token": token})


def _sign_in(client, settings, subject):
    """Sign one synthetic account in and return its rotated proof."""
    response = _exchange(client, settings, subject)
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def test_two_products_share_the_modules_but_no_account_or_session(stack):
    """AC1: the same synthetic address and subject stay two unrelated accounts with separate sessions."""
    tree_app, library_app = stack.app(_TREE), stack.app(_LIBRARY)
    tree, library = _client(tree_app, _TREE), _client(library_app, _LIBRARY)
    _sign_in(tree, _TREE, _OWNER)
    _sign_in(library, _LIBRARY, _OWNER)

    [tree_row], [library_row] = stack.mappings(_TREE), stack.mappings(_LIBRARY)
    assert tree_row[:3] == ("test-tree", "https://securetoken.google.com/tree-project", _OWNER)
    assert library_row[:3] == ("library", "https://securetoken.google.com/library-project", _OWNER)
    assert tree_row[3] != library_row[3]
    # The owner binding of one host grants nothing in the other.
    assert tree.get(_STATUS).json()["owner"] is True
    assert library.get(_STATUS).json() | {"csrf_token": ""} == {
        "authenticated": True, "owner": False, "account_state": "waiting", "csrf_token": "",
    }
    assert library.get("/api/depot").status_code == 403

    # A copied session handle opens nothing in the other product, under neither cookie name.
    for app, settings, handle in (
        (library_app, _LIBRARY, tree.cookies[_TREE_SESSION]),
        (tree_app, _TREE, library.cookies[_LIBRARY_SESSION]),
    ):
        thief = _client(app, settings)
        cookie = {"Cookie": f"{_TREE_SESSION}={handle}; {_LIBRARY_SESSION}={handle}"}
        assert thief.get("/api/depot", headers=cookie).status_code == 401
        assert thief.get(_STATUS, headers=cookie).json()["authenticated"] is False
    assert tree.get("/api/depot").status_code == 200


def test_the_second_product_shows_only_its_own_branding(stack):
    """AC1: settings alone brand the reused sign-in page, without any setting of the first product."""
    tree = _client(stack.app(_TREE), _TREE).get("/").text
    library = _client(stack.app(_LIBRARY), _LIBRARY).get("/").text
    library_no_intro = {key: value for key, value in _LIBRARY.items() if key != "APP_AUTH_INTRO"}
    library_default = _client(stack.app(library_no_intro), library_no_intro).get("/").text
    own_library = (
        "<h1>Synthetic Library</h1>", "/static/icons/icon-192.png", 'data-theme="light"', "Deine Regale im Blick.",
        "Bibliothek öffnen", 'data-project="library-project"', 'data-api-key="library-public-key"',
        'data-return-url="https://library.example.test/"', 'data-dashboard="false"',
    )
    own_tree = (
        "<h1>Test Tree</h1>", "/static/icons/icon.svg", 'data-theme="dark"', 'data-project="tree-project"',
        'data-api-key="tree-public-key"', 'data-return-url="https://tree.example.test/"', 'data-dashboard="true"',
    )
    assert all(text in library and text not in tree for text in own_library)
    assert all(text in tree and text not in library for text in own_tree)
    # #677 AC1: default and branded pages of a second product carry no portfolio wording.
    assert "Depot" not in library
    assert "Depot" not in library_default
    assert '<p id="auth-approved-text">Dein Bereich ist noch leer.</p>' in library_default
    # #677 AC2: Stock Tree keeps its own personal-area wording via APP_AUTH_EMPTY_AREA_TEXT.
    tree_area = "Dein Bereich ist noch leer. Zu diesem Konto gehört noch kein Depot."
    tree_custom_settings = _TREE | {"APP_AUTH_EMPTY_AREA_TEXT": tree_area}
    tree_custom = _client(stack.app(tree_custom_settings), tree_custom_settings).get("/").text
    assert f'<p id="auth-approved-text">{tree_area}</p>' in tree_custom
    # #677 AC3: setting texts are escaped as HTML text.
    escaped_settings = _LIBRARY | {
        "APP_AUTH_INTRO": "<b>intro</b>",
        "APP_AUTH_SIGN_IN_LABEL": "<b>label</b>",
        "APP_AUTH_EMPTY_AREA_TEXT": "<b>x</b>",
    }
    escaped = _client(stack.app(escaped_settings), escaped_settings).get("/").text
    assert "<p>&lt;b&gt;intro&lt;/b&gt;</p>" in escaped and "<b>intro</b>" not in escaped
    assert "&lt;b&gt;label&lt;/b&gt;</button>" in escaped and "<b>label</b>" not in escaped
    assert '<p id="auth-approved-text">&lt;b&gt;x&lt;/b&gt;</p>' in escaped and "<b>x</b>" not in escaped


@pytest.mark.parametrize("foreign", [True, False], ids=["library-token-at-tree", "tree-token-at-library"])
def test_a_token_of_the_other_product_is_rejected_before_any_account(stack, foreign):
    """AC1: the adapter refuses another project's claims before it mints a cookie or opens a store."""
    target, issuer = (_TREE, _LIBRARY) if foreign else (_LIBRARY, _TREE)
    client = _client(stack.app(target), target)
    response = _exchange(client, issuer, _OWNER)
    assert response.status_code == 401
    assert _TREE_SESSION not in client.cookies and _LIBRARY_SESSION not in client.cookies
    assert not (stack.root / f'{target["APP_AUTH_PRODUCT_KEY"]}-identity').exists()
    stack.provider.sdk.create_session_cookie.assert_not_called()


def test_the_reusable_modules_name_no_host():
    """AC1: a second product configures the identity and sign-in modules instead of editing them."""
    files = [
        *Path(identity_config.__file__).parent.glob("*.py"),
        *(STATIC_DIR / "js" / "auth").glob("*.js"),
    ]
    assert {"config.py", "firebase.py", "store.py", "login.js", "session.js"} <= {path.name for path in files}
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        assert not [name for name in ("portfolio-dashboard", "stock tree", "depot") if name in text], path.name


def _report_access():
    """Enable the report routes, whose reads keep their own network rule behind the owner check."""
    return ReportAccessConfig(enabled=True, oidc=ReportOidcConfig(
        issuer="https://idp.example.test", owner_subject="synthetic-report-owner", client_id="synthetic-client",
        client_secret="synthetic-secret", origin=_TREE["APP_AUTH_ORIGIN"],
    ))


# The state of the browser and the status of every private path; ``None`` is the configured owner.
_STATES = {
    "anonymous": 401, "unverified": 401, "unverified_later": 401, "waiting": 403, "approved": 403,
    "rejected": 403, "blocked": 401, "expired": 401, "revoked": 401, "owner": None,
}
_DECIDED = {"approved": AccountState.APPROVED, "rejected": AccountState.REJECTED, "blocked": AccountState.BLOCKED}


@pytest.mark.parametrize("state", _STATES)
def test_only_the_verified_owner_reaches_a_private_loader(stack, monkeypatch, state):
    """AC2: exact status and loader counts for protected GET, POST, cached and file paths."""
    writer = LocalRequestClient(stack.root / "inputs", stack.snapshot, clock=stack.clock)
    jobs = AdhocRequestClient(AdhocStore(stack.root / "jobs", clock=stack.clock))
    app = stack.app(
        _TREE, requests=writer, adhoc=jobs, report_access=_report_access(),
        report_store=SqliteAnalysisReportStore(stack.root / "reports", clock=stack.clock),
    )
    # The direct private app supplies the validators a browser would send to revalidate its cache.
    private = TestClient(
        create_app(SnapshotSource.from_dir(stack.snapshot, clock=stack.clock), clock=stack.clock),
        client=("127.0.0.1", 42000),
    )
    etags = {
        path: {"If-None-Match": private.get(legacy).headers["etag"], "If-Modified-Since": _LATER}
        for path, legacy in (
            ("/api/depot", "/api/depot"), ("/static/index.html", "/static/index.html"), ("/dashboard", "/"),
        )
    }
    version = private.get("/api/version").json()["assets"]
    report = f"/api/reports/{562:032x}"
    # (method, path, request arguments, the owner's status and loads)
    paths = [
        ("GET", "/api/depot", {}, 200, {"depot": 1}),
        ("GET", "/api/depot", {"headers": etags["/api/depot"]}, 200, {"depot": 1}),
        ("POST", "/api/requests", {"json": {"kind": "full"}}, 200, {"request": 1}),
        ("POST", _ADHOC, {"json": {"kind": "facts", "ticker": _TICKER}}, 200, {"adhoc": 1}),
        ("GET", f"/assets/{version}/js/app.js", {}, 200, {"asset": 1}),
        ("GET", "/static/index.html", {"headers": etags["/static/index.html"]}, 200, {"static": 1}),
        ("GET", "/api/handbook/images/handbook_dcf.svg", {}, 200, {"handbook": 1}),
        ("GET", "/dashboard", {"headers": etags["/dashboard"]}, 200, {"page": 1}),
        ("GET", "/api/reports", {}, 200, {"report_list": 1}),
        ("GET", f"{report}/pdf", {}, 404, {"report_file": 1}),  # The store holds no report.
        ("GET", "/accounts", {}, 200, {}),
        ("GET", "/static/js/auth/accounts.js", {}, 200, {"static": 1}),
        ("GET", "/api/accounts", {}, 200, {"accounts": 1}),
        ("POST", f"/api/accounts/{601:032x}/approve", {}, 404, {"decision": 1}),  # There is no such account.
    ]
    # Warm every server cache, so a hit could answer anyone who gets past the access check.
    warm = _client(app, _TREE)
    proof = _headers(warm, _sign_in(warm, _TREE, _OWNER))
    for method, path, kwargs, _, _ in paths:
        warm.request(method, path, **{**kwargs, "headers": proof | kwargs.get("headers", {})})

    client = _client(app, _TREE)
    if state == "anonymous":
        csrf = client.get(_STATUS).json()["csrf_token"]
    elif state == "unverified":
        stack.provider.unverified.add(_OTHER)
        assert _exchange(client, _TREE, _OTHER).status_code == 401
        assert _TREE_SESSION not in client.cookies
        assert [row[2] for row in stack.mappings(_TREE)] == [_OWNER]
        csrf = client.get(_STATUS).json()["csrf_token"]
    else:
        member = state == "waiting" or state in _DECIDED
        csrf = _sign_in(client, _TREE, _MEMBER if member else _OWNER)
    if state in _DECIDED:
        accounts = SqliteAccountRepository(
            stack.root / "test-tree-identity", product_key="test-tree",
            issuer=firebase_id_token_issuer("tree-project"), forbidden_roots=(),
        )
        [account_id] = [row[3] for row in stack.mappings(_TREE) if row[2] == _MEMBER]
        assert accounts.set_state(account_id, _DECIDED[state])
    if state == "unverified_later":
        stack.provider.unverified.add(_OWNER)
    elif state == "expired":
        stack.clock.return_value += timedelta(hours=8)
    elif state == "revoked":
        stack.provider.revoked.add(_OWNER)

    loads = Counter()

    def count(target, name, label):
        """Count each call that reaches one private loader, without changing what it does."""
        original = getattr(target, name)

        def counted(*args, **kwargs):
            """Record the call, then run the loader."""
            loads[label] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(target, name, counted)

    count(SnapshotSource, "read_manifest", "snapshot")
    count(SnapshotCoordinator, "load", "depot")
    count(web_server._Assets, "current", "page")
    count(web_server._Assets, "response", "asset")
    count(web_server._RevalidatedStaticFiles, "file_response", "static")
    count(web_server.handbook, "load", "handbook")
    count(writer, "submit_refresh", "request")
    count(jobs, "submit", "adhoc")
    count(SqliteAnalysisReportStore, "list_history", "report_list")
    count(SqliteAnalysisReportStore, "get_report", "report_file")
    count(SqliteAccountRepository, "accounts", "accounts")
    count(SqliteAccountRepository, "set_state", "decision")

    denied = _STATES[state]
    for method, path, kwargs, owner_status, owner_loads in paths:
        loads.clear()
        headers = _headers(client, csrf) | kwargs.get("headers", {})
        response = client.request(method, path, follow_redirects=False, **{**kwargs, "headers": headers})
        case = f"{method} {path}"
        assert response.headers["cache-control"].endswith("no-store"), case
        assert "etag" not in response.headers and "last-modified" not in response.headers, case
        if denied is None:
            loads.pop("snapshot", None)  # How often the manifest is read is the coordinator's business.
            assert (response.status_code, dict(loads)) == (owner_status, owner_loads), case
        elif (method, path) in {("GET", "/dashboard"), ("GET", "/accounts")}:
            assert (response.status_code, response.headers["location"], dict(loads)) == (303, "/", {}), case
        else:
            assert (response.status_code, dict(loads)) == (denied, {}), case


@pytest.mark.parametrize(("url", "headers"), [
    ("/api/depot", {"Host": "library.example.test"}),
    ("/api/depot", {"Host": "tree.example.test.attacker.test"}),
    ("/api/depot", {"Origin": "https://library.example.test"}),
    ("http://tree.example.test/api/depot", {}),
], ids=["other-product-host", "lookalike-host", "other-product-origin", "plain-http"])
def test_the_owner_session_is_bound_to_the_product_host(stack, url, headers):
    """AC2: a valid owner cookie works for the configured HTTPS host and origin only."""
    app = stack.app(_TREE)
    owner = _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    cookie = {"Cookie": f"{_TREE_SESSION}={owner.cookies[_TREE_SESSION]}"}
    assert _client(app, _TREE).get("/api/depot", headers=cookie).status_code == 200
    response = _client(app, _TREE).get(url, headers=cookie | headers)
    assert response.status_code == 403 and _HOLDING not in response.text
    # A private network address confers no identity of its own.
    assert _client(app, _TREE, peer="100.64.0.7").get("/api/depot").status_code == 401


def test_a_second_account_on_the_same_browser_inherits_nothing(stack, caplog, capsys):
    """AC3: sign-in, delayed fetch, logout, two further accounts and an old cookie; no secret escapes."""
    caplog.set_level(logging.DEBUG)
    store = AdhocStore(stack.root / "jobs", clock=stack.clock)
    writer = LocalRequestClient(stack.root / "inputs", stack.snapshot, clock=stack.clock)
    app = stack.app(_TREE, requests=writer, adhoc=AdhocRequestClient(store))
    snapshot = {path: path.read_bytes() for path in stack.snapshot.rglob("*") if path.is_file()}
    browser = _client(app, _TREE)
    assert stack.mappings(_TREE) == []

    # First sign-in of the owner, who reads data, files a refresh and an ad-hoc request.
    owner_csrf = _sign_in(browser, _TREE, _OWNER)
    owner_handle = browser.cookies[_TREE_SESSION]
    owner_headers = _headers(browser, owner_csrf)
    pages = [browser.get("/").text, browser.get("/dashboard").text]
    refresh_id = browser.post("/api/requests", headers=owner_headers, json={"kind": "full"}).json()["id"]
    facts = {"kind": "facts", "ticker": _TICKER}
    job = browser.post(_ADHOC, headers=owner_headers, json=facts).json()
    assert store.finish(job["id"], _demo_facts(_TICKER))
    capability = {ADHOC_HEADER: job["capability"]}
    owned = {
        "/api/depot": _HOLDING,
        f"/api/requests/{refresh_id}": refresh_id,
        f'{_ADHOC}/{job["id"]}': job["id"],
        f'{_ADHOC}/{job["id"]}/result': _TICKER,
    }
    for path, payload in owned.items():
        assert payload in browser.get(path, headers=capability).text, path

    # A fetch of the owner still waits for the provider while the browser changes the account.
    waiting, release = Event(), Event()
    verify = stack.provider.sdk.verify_session_cookie.side_effect

    def slow(value, **kwargs):
        """Hold the owner's verification until the next account has signed in."""
        if value.endswith(_OWNER):
            waiting.set()
            assert release.wait(timeout=10)
        return verify(value, **kwargs)

    stack.provider.sdk.verify_session_cookie.side_effect = slow
    with ThreadPoolExecutor(max_workers=1) as workers:
        delayed = workers.submit(
            _client(app, _TREE).get, "/api/depot", headers={"Cookie": f"{_TREE_SESSION}={owner_handle}"},
        )
        try:
            assert waiting.wait(timeout=10)
            assert browser.post(_LOGOUT, headers=owner_headers).status_code == 204
            member_csrf = _sign_in(browser, _TREE, _MEMBER)
        finally:
            release.set()
        late = delayed.result(timeout=10)
    assert late.status_code == 401 and _HOLDING not in late.text and "set-cookie" not in late.headers
    stack.provider.sdk.verify_session_cookie.side_effect = verify

    received, proofs, handles = [late.text], [owner_csrf], [owner_handle]
    revalidate = capability | {"If-None-Match": "*", "If-Modified-Since": _LATER}
    writes = (
        ("/api/requests", {"kind": "full"}), (_ADHOC, facts), (f'{_ADHOC}/{job["id"]}/valuation', {}),
        (f'{_ADHOC}/{job["id"]}/scenarios', {}), ("/api/dcf/preview", {}),
    )
    for account, csrf in ((_MEMBER, member_csrf), (_OTHER, None)):
        if csrf is None:
            assert browser.post(_LOGOUT, headers=_headers(browser, proofs[-1])).status_code == 204
            csrf = _sign_in(browser, _TREE, account)
        proofs.append(csrf)
        handles.append(browser.cookies[_TREE_SESSION])
        assert browser.get(_STATUS).json()["owner"] is False
        # Everything the owner's page knew, with its capability and conditional headers: never data, never 304.
        for path, payload in owned.items():
            response = browser.get(path, headers=revalidate)
            received.append(response.text)
            assert response.status_code == 403 and payload not in response.text, path
        for path, body in writes:
            response = browser.post(path, headers=_headers(browser, csrf) | capability, json=body)
            received.append(response.text)
            assert response.status_code == 403, path
        link = browser.get("/dashboard", follow_redirects=False)
        assert (link.status_code, link.headers["location"], link.content) == (303, "/", b"")
        pages.append(browser.get("/").text)
    accounts = {subject: account_id for _, _, subject, account_id in stack.mappings(_TREE)}
    assert set(accounts) == {_OWNER, _MEMBER, _OTHER} and len(set(accounts.values())) == 3

    # A page restored from history still holds the owner's cookie and proof.
    old = owner_headers | capability | {"Cookie": f"{_TREE_SESSION}={owner_handle}"}
    assert _client(app, _TREE).get("/api/depot", headers=old).status_code == 401
    assert _client(app, _TREE).post("/api/requests", headers=old, json={"kind": "full"}).status_code == 401

    for text in (*pages, *received):
        assert _HOLDING not in text and job["capability"] not in text and refresh_id not in text
    assert snapshot == {path: path.read_bytes() for path in stack.snapshot.rglob("*") if path.is_file()}

    hidden = [
        job["capability"], bind_adhoc_capability(job["capability"], accounts[_OWNER]), *handles, *proofs,
        *(f"tree-project.{kind}.{subject}" for kind in ("id", "session") for subject in accounts),
    ]
    output = capsys.readouterr()
    assert _STATUS in caplog.text  # Otherwise the search below would pass on an empty log.
    written = [path.read_bytes() for path in stack.root.rglob("*") if path.is_file()]
    for secret in hidden:
        assert not any(secret in text for text in (caplog.text, output.out, output.err, *pages))
        assert not any(secret.encode() in content for content in written)


# Stands in for the Firebase modules; the project of the initialized app ends up in the synthetic token.
_SDK_URL = "https://www.gstatic.com/firebasejs/13.5.1/"
_SDK = {
    "firebase-app.js": "export const initializeApp = (config) => config;",
    "firebase-auth.js": """
        export const inMemoryPersistence = {};
        export const initializeAuth = (app) => app;
        export class GoogleAuthProvider {}
        export const browserPopupRedirectResolver = {};
        export async function signInWithEmailAndPassword(auth, email) {
            const token = `${auth.projectId}.id.synthetic-${email.split("@")[0]}`;
            return { user: { emailVerified: true, getIdToken: async () => token } };
        }
        export async function signOut() {}
    """,
}
_VISIBILITY = """(value) => {
    Object.defineProperty(document, "visibilityState", { get: () => value, configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
}"""
_PERSISTED = """async () => ({
    cookie: document.cookie,
    local: Object.entries(localStorage),
    session: Object.entries(sessionStorage),
    databases: (await indexedDB.databases()).map((db) => db.name),
    caches: await caches.keys(),
    workers: (await navigator.serviceWorker.getRegistrations()).length,
})"""


def test_an_account_change_leaves_nothing_of_the_owner_in_a_real_browser(stack):
    """AC1/AC3: one offline Chromium with its own cookie handling, both products and the real hosted apps."""
    chromium = shutil.which("chromium")
    if chromium is None:
        pytest.skip("chromium not found on PATH")
    jobs = AdhocRequestClient(AdhocStore(stack.root / "jobs", clock=stack.clock))
    tree, library = _TREE["APP_AUTH_ORIGIN"], _LIBRARY["APP_AUTH_ORIGIN"]
    hosts = {tree: _client(stack.app(_TREE, adhoc=jobs), _TREE), library: _client(stack.app(_LIBRARY), _LIBRARY)}
    requests, answered, cookies_sent, proofs, capabilities, output, held, hold = [], [], [], [], [], [], [], []

    def respond(route):
        """Replay a request in the product's app, with exactly the cookies the browser chose to send."""
        request = route.request
        url = request.url
        requests.append(url)
        if url.startswith(_SDK_URL):
            route.fulfill(content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"},
                          body=_SDK[url.removeprefix(_SDK_URL)])
            return
        origin = next((origin for origin in hosts if url.startswith(f"{origin}/")), None)
        if origin is None:
            route.abort()
            return
        client = hosts[origin]
        client.cookies.clear()
        headers = {name: value for name, value in request.headers.items()
                   if name in ("content-type", "x-csrf-token", "x-adhoc-capability", "cookie")}
        if request.method == "POST":
            headers["origin"] = origin
        cookies_sent.append((origin, headers.get("cookie", "")))
        response = client.request(request.method, url, headers=headers, content=request.post_data_buffer,
                                  follow_redirects=False)
        answered.append((url, response.status_code))
        if url == f"{origin}{_STATUS}":
            proofs.append(response.json()["csrf_token"])
        if url == f"{origin}{_ADHOC}" and response.status_code == 200:
            capabilities.append(response.json()["capability"])
        answer = {"status": response.status_code, "body": response.content, "headers": {
            "content-type": response.headers.get("content-type", "text/plain")}}
        if cookies := response.headers.get_list("set-cookie"):
            answer["headers"]["set-cookie"] = "\n".join(cookies)
        if hold and url == hold[0]:
            held.append((route, answer))
            return
        route.fulfill(**answer)

    def sign_in(page, account):
        """Sign one synthetic account in through the e-mail form."""
        expect(page.locator("#auth-email")).to_be_visible()
        expect(page.locator("#auth-submit")).to_be_enabled()
        page.locator("#auth-email").fill(f"{account}@example.test")
        page.locator("#auth-password").fill("synthetic-password")
        page.locator("#auth-password").press("Enter")

    def private(url):
        """Tell whether a request asks for more than the public page and the session routes."""
        return "/dashboard" in url or "/assets/" in url or ("/api/" in url and "/api/auth/" not in url)

    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            context = browser.new_context(viewport={"width": 390, "height": 844})
            context.route("**/*", respond)
            context.on("console", lambda message: output.append(message.text))
            errors = []
            context.on("weberror", lambda error: errors.append(str(error.error)))

            # First sign-in: the owner opens the dashboard, and a second tab shows it too.
            owner, restored = context.new_page(), context.new_page()
            owner.goto(f"{tree}/#/depot")
            sign_in(owner, "owner")
            owner.wait_for_url(f"{tree}/dashboard#/depot")
            # The first tab also files an ad-hoc request and keeps its capability in memory.
            owner.goto(f"{tree}/dashboard#/fundamental")
            owner.locator("#adhoc-ticker").fill(_TICKER)
            owner.get_by_role("button", name="Ad hoc laden").click()
            expect(owner.locator("#view")).to_contain_text(_TICKER)
            owner.goto(f"{tree}/dashboard#/depot")
            restored.goto(f"{tree}/dashboard#/depot")
            for page in (owner, restored):
                expect(page.locator("#view")).to_contain_text(_HOLDING)
            # Its next answer is computed for the owner but reaches the tab only after the account change.
            hold.append(f"{tree}/api/depot?period=woche")
            owner.get_by_role("button", name="Woche", exact=True).click()
            for _ in range(500):
                if held:
                    break
                owner.wait_for_timeout(20)
            [(route, answer)] = held
            assert _HOLDING.encode() in answer["body"]
            for page in (owner, restored):
                page.evaluate(_VISIBILITY, "hidden")

            # Another tab signs the owner out and a second account in.
            switched = context.new_page()
            switched.goto(f"{tree}/")
            switched.wait_for_url(f"{tree}/dashboard#/start")
            switched.locator("#sign-out").click()
            sign_in(switched, "member")
            expect(switched.locator("#auth-heading")).to_have_text("Wartet auf Freigabe")
            changed = len(answered)

            route.fulfill(**answer)
            # Rendered into the covered page, where nobody sees it.
            expect(owner.locator("#view [aria-busy='true']")).to_have_count(0)
            expect(owner.locator("#view")).to_contain_text(_HOLDING)
            expect(owner.locator("#view")).to_be_hidden()
            owner.evaluate(_VISIBILITY, "visible")
            # The other stale tab comes back through the history cache instead.
            restored.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
            for page in (owner, restored, switched):
                page.wait_for_url(f"{tree}/")
                expect(page.locator("#auth-heading")).to_have_text("Wartet auf Freigabe")
                expect(page.locator("#view, #tabbar, #sheet")).to_have_count(0)
                assert _HOLDING not in page.content()
            assert all(status in (303, 401, 403) for url, status in answered[changed:] if private(url))

            # The same address registers separately with the second product of this browser.
            second = context.new_page()
            second.goto(f"{library}/")
            expect(second.get_by_role("heading", name="Synthetic Library")).to_be_visible()
            expect(second.locator("#auth-submit")).to_have_text("Bibliothek öffnen")
            sign_in(second, "member")
            expect(second.locator("#auth-heading")).to_have_text("Wartet auf Freigabe")
            assert all(
                _TREE_SESSION not in cookie and "__Host-test-tree" not in cookie
                for origin, cookie in cookies_sent if origin == library
            )

            cookies = context.cookies()
            assert {(cookie["domain"], cookie["name"]) for cookie in cookies} == {
                ("tree.example.test", _TREE_SESSION), ("library.example.test", _LIBRARY_SESSION),
            }
            assert all(
                cookie["httpOnly"] and cookie["secure"] and cookie["sameSite"] == "Lax" for cookie in cookies
            )
            assert len(capabilities) == 1
            secrets = [
                *(cookie["value"] for cookie in cookies), *proofs, *capabilities, "tree-project.id.synthetic",
                "library-project.id.synthetic", "synthetic-password",
            ]
            seen = [*requests, *output]
            # Session storage belongs to one tab, and only the first one held the capability.
            for page in (owner, restored, switched, second):
                stored = page.evaluate(_PERSISTED)
                local = stored.pop("local")
                assert {key for key, _ in local} <= {"theme", "term-seen"}
                assert stored == {"cookie": "", "session": [], "databases": [], "caches": [], "workers": 0}
                seen += [page.content(), json.dumps(local)]
            assert len(proofs) > 3 and not [secret for secret in secrets for text in seen if secret in text]
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("missing", [
    "APP_AUTH_MODE", "APP_AUTH_PRODUCT_KEY", "APP_AUTH_PROVIDER_PROJECT", "APP_AUTH_ORIGIN",
    "APP_AUTH_DISPLAY_NAME", "APP_AUTH_LOGO", "APP_AUTH_THEME",
])
def test_incomplete_hosted_settings_never_start_the_private_mode(missing, tmp_path):
    """AC4: a snapshot directory is no fallback while one hosted setting is missing."""
    environ = _TREE | {"PORTFOLIO_SNAPSHOT_DIR": str(tmp_path)}
    del environ[missing]
    with pytest.raises(IdentityConfigError, match=missing):
        parse_identity_config(environ)
    with pytest.raises(SystemExit):
        web_main.parse_settings([], environ)


@pytest.mark.parametrize("peer", ["127.0.0.1", "100.64.0.7"])
def test_missing_provider_credentials_never_open_the_private_mode(stack, monkeypatch, peer):
    """AC4: without the Admin SDK nobody signs in, and a private peer gets nothing it would get directly."""
    monkeypatch.setitem(sys.modules, "firebase_admin", None)  # The real loader fails to import it.
    product = parse_identity_config(_TREE).product
    auth = AppAuth(product, FirebaseSessions(product), Mock(), owner_subject=_OWNER)
    writer = Mock()
    client = _client(
        create_app(SnapshotSource.from_dir(stack.snapshot), app_auth=auth, requests=writer), _TREE, peer=peer,
    )
    assert _exchange(client, _TREE, _OWNER).status_code == 401
    csrf = client.get(_STATUS).json()["csrf_token"]
    for path in ("/api/depot", "/static/index.html"):
        assert client.get(path).status_code == 401
    assert client.post("/api/requests", headers=_headers(client, csrf), json={"kind": "full"}).status_code == 401
    assert 'id="tabbar"' not in client.get("/").text
    assert auth.accounts.mock_calls == [] and writer.mock_calls == []


@pytest.mark.parametrize("mode", ["demo", "private"])
def test_demo_and_direct_private_mode_need_no_provider(mode, monkeypatch, tmp_path):
    """AC4: both keep working through the CLI settings while the provider SDK cannot be imported."""
    monkeypatch.setitem(sys.modules, "firebase_admin", None)
    source, requests, _, _ = web_main.parse_settings([], {
        "APP_AUTH_MODE": mode, "PORTFOLIO_SNAPSHOT_DIR": str(copy_demo_snapshot(tmp_path / "snapshot")),
        "DEPOT_INPUTS_DIR": str(tmp_path / "inputs"),
    })
    client = TestClient(create_app(source, requests=requests), client=("127.0.0.1", 42000))
    assert source.name == ("demo" if mode == "demo" else "dir")
    assert _HOLDING in client.get("/api/depot").text
    assert client.get("/api/requests").json()["available"] is (mode == "private")
    assert 'id="tabbar"' in client.get("/").text
    assert client.get(_STATUS).status_code == 404


def test_owner_only_isolation_refuses_other_account_without_mapping_or_snapshot(stack, monkeypatch):
    """#505 AC4: in owner-only mode only the configured owner creates a mapping or loads data."""
    product = parse_identity_config(_TREE).product
    key = product.browser.product_key
    sessions = FirebaseSessions(
        product, clock=lambda: stack.clock().timestamp(),
        load_sdk=lambda: (stack.provider.admin, stack.provider.sdk),
    )
    accounts = SqliteAccountRepository(
        stack.root / f"{key}-identity", product_key=key,
        issuer=firebase_id_token_issuer(product.browser.provider_project),
        forbidden_roots=(stack.snapshot, STATIC_DIR),
    )
    auth = AppAuth(product, sessions, accounts, owner_subject=_OWNER, owner_only=True)
    app = create_app(SnapshotSource.from_dir(stack.snapshot, clock=stack.clock), app_auth=auth, clock=stack.clock)
    read_manifest = Mock(side_effect=AssertionError("Refused account must not load a snapshot"))
    monkeypatch.setattr(SnapshotSource, "read_manifest", read_manifest)

    other = _client(app, _TREE)
    response = _exchange(other, _TREE, _MEMBER)
    assert response.status_code == 403
    assert response.json()["detail"] == "Kein Besitzerzugriff für dieses Konto."
    assert _TREE_SESSION not in other.cookies
    assert stack.mappings(_TREE) == []
    assert other.get("/api/depot").status_code == 401
    read_manifest.assert_not_called()

    monkeypatch.undo()
    owner = _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    assert _HOLDING in owner.get("/api/depot").text
    assert [row[2] for row in stack.mappings(_TREE)] == [_OWNER]
    assert owner.get("/accounts").status_code == 404
    assert owner.get("/api/accounts").status_code == 404


def _proxy_path(template):
    """Fill route path placeholders with safe synthetic identifiers."""
    return (
        template.replace("{version}", "0" * 16)
        .replace("{name:path}", "app.js")
        .replace("{path:path}", "js/app.js")
        .replace("{identity:path}", "DEMO-STOCK")
        .replace("{name}", "missing")
        .replace("{key}", "missing")
        .replace("{request_id}", "missing")
        .replace("{account_id}", "a" * 32)
        .replace("{action}", "approve")
    )


def _proxy_app_routes(app):
    """Enumerate every registered ``(method, path)`` including routers and the static mount."""
    found = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            found.update((method, route.path) for method in route.methods)
        elif isinstance(route, Mount):
            found.add(("GET", f"{route.path}/{{path:path}}"))
        elif hasattr(route, "original_router"):
            for sub in route.original_router.routes:
                if isinstance(sub, APIRoute):
                    found.update((method, sub.path) for method in sub.methods)
    return found


def _proxy_cookie_header(response, name):
    """Extract one cookie ``name=value`` pair from ``Set-Cookie`` headers."""
    jar = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        jar.load(header)
    return f"{name}={jar[name].value}"


def test_every_route_blocks_untrusted_callers_behind_tls_proxy(stack, monkeypatch, caplog):
    """#506 AC3/AC7: every route denies anonymous, member, expired, wrong-host and wrong-origin callers."""
    settings = _TREE | {"APP_AUTH_TLS_PROXY": "1"}
    product = parse_identity_config(settings).product
    assert product.tls_proxy is True
    key = product.browser.product_key
    sessions = FirebaseSessions(
        product, clock=lambda: stack.clock().timestamp(),
        load_sdk=lambda: (stack.provider.admin, stack.provider.sdk),
    )
    accounts = SqliteAccountRepository(
        stack.root / f"{key}-proxy-identity", product_key=key,
        issuer=firebase_id_token_issuer(product.browser.provider_project),
        forbidden_roots=(stack.snapshot, STATIC_DIR),
    )
    # owner_only=False also exercises every account-admin route against a signed-in member.
    auth = AppAuth(product, sessions, accounts, owner_subject=_OWNER, owner_only=False, tls_proxy=True)
    app = create_app(
        SnapshotSource.from_dir(stack.snapshot, clock=stack.clock), app_auth=auth, clock=stack.clock,
    )
    read_manifest = Mock(side_effect=AssertionError("Unauthorized request must not read snapshots"))
    monkeypatch.setattr(SnapshotSource, "read_manifest", read_manifest)

    client = TestClient(app, base_url="http://tree.example.test", client=("203.0.113.5", 42000))
    base = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.42"}

    def login(subject):
        """Authenticate one synthetic subject behind the TLS proxy and return cookie and CSRF."""
        boot = client.get(_STATUS, headers=base)
        assert boot.status_code == 200
        boot_cookie = _proxy_cookie_header(boot, f"__Host-{key}-csrf")
        res = client.post(
            _STATUS,
            headers={
                **base, "Origin": _TREE["APP_AUTH_ORIGIN"],
                "X-CSRF-Token": boot.json()["csrf_token"], "Cookie": boot_cookie,
            },
            json={"id_token": f'{_TREE["APP_AUTH_PROVIDER_PROJECT"]}.id.{subject}'},
        )
        assert res.status_code == 200, res.text
        return _proxy_cookie_header(res, _TREE_SESSION), res.json()["csrf_token"]

    member_cookie, member_csrf = login(_MEMBER)
    expired_cookie, expired_csrf = login(_OWNER)
    stack.clock.return_value = _NOW + timedelta(hours=9)
    # Re-issue a fresh member token/cookie at the advanced clock, then test all routes.
    stack.provider.sdk.verify_id_token.side_effect = lambda token, *, app, check_revoked: {
        "iss": f"https://securetoken.google.com/{token.split('.')[0]}",
        "aud": token.split(".")[0], "sub": token.split(".")[2],
        "email": f"{token.split('.')[2]}@example.test", "email_verified": True,
        "auth_time": int(stack.clock().timestamp()),
        "exp": int((stack.clock() + timedelta(hours=8)).timestamp()),
        "firebase": {"sign_in_provider": "password"},
    }
    stack.provider.sdk.verify_session_cookie.side_effect = lambda token, *, app, check_revoked: {
        "iss": f"https://session.firebase.google.com/{token.split('.')[0]}",
        "aud": token.split(".")[0], "sub": token.split(".")[2],
        "email": f"{token.split('.')[2]}@example.test", "email_verified": True,
        "auth_time": int(stack.clock().timestamp()),
        "exp": int((stack.clock() + timedelta(hours=8)).timestamp()),
        "firebase": {"sign_in_provider": "password"},
    }
    member_cookie, member_csrf = login(_MEMBER)
    owner_cookie, owner_csrf = login(_OWNER)

    public_gets = {
        ("GET", "/"), ("GET", "/static/tokens.css"), ("GET", _STATUS),
        *(
            ("GET", route.path) for route in app.routes
            if isinstance(route, APIRoute) and route.path.startswith("/static/")
            and route.path not in {"/static/js/auth/accounts.js", "/static/js/dom.js"}
        ),
    }
    refused_posts = {
        ("POST", "/api/requests"),
        ("POST", "/api/assumptions/{identity:path}"),
        ("POST", "/api/adhoc/requests"),
        ("POST", "/api/adhoc/requests/{request_id}/valuation"),
        ("POST", "/api/adhoc/requests/{request_id}/scenarios"),
        ("POST", "/api/accounts/{account_id}/{action}"),
    }
    sign_in_pages = {"/dashboard", "/accounts"}

    with caplog.at_level(logging.DEBUG):
        for method, template in sorted(_proxy_app_routes(app)):
            path = _proxy_path(template)
            # Anonymous (no session cookie, no CSRF).
            anon = client.request(method, path, headers={**base, "Origin": _TREE["APP_AUTH_ORIGIN"]}, follow_redirects=False)
            if (method, template) in public_gets:
                assert anon.status_code == 200, (method, template, anon.status_code)
            elif (method, template) == ("GET", "/dashboard") or (method, template) == ("GET", "/accounts"):
                assert anon.status_code == 303, (method, template, anon.status_code)
            elif method == "POST":
                assert anon.status_code in {401, 403}, (method, template, anon.status_code)
            else:
                assert anon.status_code == 401, (method, template, anon.status_code)

            # Wrong account (signed-in waiting member).
            if (method, template) not in {("POST", _STATUS), ("POST", _LOGOUT)}:
                member = client.request(
                    method, path,
                    headers={
                        **base, "Origin": _TREE["APP_AUTH_ORIGIN"],
                        "X-CSRF-Token": member_csrf, "Cookie": member_cookie,
                    },
                    follow_redirects=False,
                )
                if (method, template) in public_gets:
                    assert member.status_code == 200
                elif template in sign_in_pages:
                    assert member.status_code == 303
                else:
                    assert member.status_code == 403, (method, template, member.status_code)

            # Expired session.
            if (method, template) != ("POST", _LOGOUT):
                expired = client.request(
                    method, path,
                    headers={
                        **base, "Origin": _TREE["APP_AUTH_ORIGIN"],
                        "X-CSRF-Token": expired_csrf, "Cookie": expired_cookie,
                    },
                    follow_redirects=False,
                )
                if (method, template) in public_gets:
                    assert expired.status_code == 200
                elif template in sign_in_pages:
                    assert expired.status_code == 303
                elif method == "POST":
                    assert expired.status_code in {401, 403}, (method, template, expired.status_code)
                else:
                    assert expired.status_code == 401, (method, template, expired.status_code)

            # Wrong host and wrong origin on every non-static-login route (and all /api/auth routes).
            if (method, template) not in public_gets or template == _STATUS:
                for bad in ({"Host": "evil.example.test"}, {"Origin": "https://evil.example.test"}):
                    res = client.request(
                        method, path,
                        headers={**base, "X-CSRF-Token": owner_csrf, "Cookie": owner_cookie, **bad},
                        follow_redirects=False,
                    )
                    expected = 303 if template in sign_in_pages else 403
                    assert res.status_code == expected, (method, template, bad, res.status_code)

            # Refused writes stay 403 even for the signed-in owner behind the TLS proxy.
            if (method, template) in refused_posts:
                owner_refused = client.request(
                    method, path,
                    headers={
                        **base, "Origin": _TREE["APP_AUTH_ORIGIN"],
                        "X-CSRF-Token": owner_csrf, "Cookie": owner_cookie,
                    },
                    json={},
                )
                assert owner_refused.status_code == 403, (method, template, owner_refused.status_code)

        read_manifest.assert_not_called()

        # With the real loader restored, owner can read the portfolio and use POST /api/dcf/preview.
        monkeypatch.undo()
        owner_headers = {
            **base, "Origin": _TREE["APP_AUTH_ORIGIN"],
            "X-CSRF-Token": owner_csrf, "Cookie": owner_cookie,
        }
        depot = client.get("/api/depot", headers=owner_headers)
        assert depot.status_code == 200 and _HOLDING in depot.text
        # Allowed write reaches body validation (422), not the write guard (403).
        assert client.post("/api/dcf/preview", headers=owner_headers, json={}).status_code == 422

    logs = caplog.text
    for forbidden in (
        owner_cookie, member_cookie, owner_csrf, member_csrf,
        f"{_OWNER}@example.test", f"{_MEMBER}@example.test", "203.0.113.42",
    ):
        assert forbidden not in logs


def test_private_mode_rejects_tls_proxy_setting():
    """#506: ``APP_AUTH_TLS_PROXY=1`` is refused outside hosted mode."""
    with pytest.raises(IdentityConfigError, match="APP_AUTH_MODE"):
        parse_identity_config({"APP_AUTH_MODE": "private", "APP_AUTH_TLS_PROXY": "1"})
