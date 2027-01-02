"""Offline hosted authentication tests through the FastAPI entry point."""

import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from portfolio_dashboard.identity.config import (
    BrowserProductSettings,
    HostedProductSettings,
)
from portfolio_dashboard.identity.firebase import FirebaseSessions
from portfolio_dashboard.identity.session import VerifiedIdentity
from portfolio_dashboard.identity.store import (
    AccountState,
    IdentityStoreError,
    SqliteAccountRepository,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import app_auth
from portfolio_dashboard.web.app_auth import AppAuth, require_owner, require_user
from portfolio_dashboard.web.report_access import is_private_peer
from portfolio_dashboard.web.server import create_app

_ORIGIN = "https://tree.example.test"
_PRODUCT = "test-tree"
_PROJECT = "test-project"
_ISSUER = f"https://securetoken.google.com/{_PROJECT}"
_BOOTSTRAP = f"__Host-{_PRODUCT}-csrf"
_SESSION = f"__Host-{_PRODUCT}-session"
_STATUS = "/api/auth/session"
_LOGOUT = "/api/auth/logout"
_MEMBER = "synthetic-member"
_OWNER = "synthetic-owner"
_NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _token(subject=_MEMBER):
    """Produce a synthetic three-part token for one test identity."""
    return f"test.id.{subject}"


@pytest.fixture
def hosted(tmp_path, monkeypatch):
    """Use a fixed clock, controlled direct peer, fake SDK and private temporary SQLite."""
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    clock = Mock(return_value=_NOW)
    product = HostedProductSettings(
        BrowserProductSettings(_PRODUCT, _PROJECT, "Test", "test-logo", "test-theme"), _ORIGIN,
    )
    admin = SimpleNamespace(get_app=Mock(return_value=SimpleNamespace(project_id=_PROJECT)))
    profiles = {}

    def claims(value, *, app, check_revoked):
        """Return synthetic claims only for known users and the expected token kind."""
        assert check_revoked and app.project_id == _PROJECT
        _, kind, subject = value.split(".")
        if subject not in {_MEMBER, _OWNER}:
            raise ValueError(f"Synthetic rejected token {value}")
        issuer = _ISSUER if kind == "id" else f"https://session.firebase.google.com/{_PROJECT}"
        return {
            "iss": issuer, "aud": _PROJECT, "sub": subject,
            "auth_time": int(_NOW.timestamp()), "exp": int((_NOW + timedelta(hours=8)).timestamp()),
            "email_verified": True, "firebase": {"sign_in_provider": "password"},
            "email": f"{subject}@example.test", **profiles.get(subject, {}),
        }

    sdk = SimpleNamespace(
        verify_id_token=Mock(side_effect=claims),
        verify_session_cookie=Mock(side_effect=claims),
        create_session_cookie=Mock(side_effect=lambda token, **_: token.replace(".id.", ".session.")),
    )
    load_sdk = Mock(return_value=(admin, sdk))
    provider = FirebaseSessions(product, clock=lambda: clock().timestamp(), load_sdk=load_sdk)
    path = tmp_path / "identity"
    accounts = SqliteAccountRepository(
        path, product_key=_PRODUCT, issuer=_ISSUER, forbidden_roots=(tmp_path / "snapshot",), clock=clock,
    )
    reader = Mock(side_effect=AssertionError("Hosted auth must not load a snapshot"))
    source = SnapshotSource("dir", reader, reader)

    def app(owner_subject=_OWNER, *, provider_project=_PROJECT, with_snapshot=True,
            snapshot=source, member_dependency=False, api_key="", owner_only=False,
            tls_proxy=False, **kwargs):
        """Build the production boundary or a separate host to exercise the member dependency."""
        browser = replace(product.browser, provider_project=provider_project, provider_api_key=api_key)
        settings = replace(product, browser=browser, tls_proxy=tls_proxy)
        auth = AppAuth(
            settings, provider, accounts, owner_subject=owner_subject, owner_only=owner_only,
            tls_proxy=tls_proxy,
        )
        if member_dependency:
            application = FastAPI()
            application.add_api_route(
                "/verified", verified, methods=["GET", "PATCH"],
            )
            auth.install(
                application, clock=clock, may_write=is_private_peer,
                public_routes=frozenset({("GET", "/verified"), ("PATCH", "/verified")}),
            )
        else:
            application = create_app(snapshot if with_snapshot else None, app_auth=auth, clock=clock, **kwargs)

        @application.get("/owner", dependencies=[Depends(require_owner)])
        def owner():
            """Serve only the explicitly bound owner."""
            return {"allowed": True}

        return application

    def verified(user=Depends(require_user)):
        """Allow authenticated users, with CSRF on the mutation."""
        return {"account_id": user.account_id}

    def client(application=None, *, peer="127.0.0.1", origin=_ORIGIN):
        """Create an offline HTTPS client with a controlled connected peer."""
        return TestClient(application or app(), base_url=origin, client=(peer, 42000))

    def decide(state, subject=_MEMBER):
        """Put one synthetic account into ``state``, as the owner would have done."""
        account_id = accounts.get_or_create(VerifiedIdentity(_ISSUER, subject, _PRODUCT, True))
        assert accounts.set_state(account_id, state)
        return account_id

    return SimpleNamespace(
        app=app, client=client, clock=clock, sdk=sdk, provider=provider, load_sdk=load_sdk,
        db=path / "identity.sqlite3", source=source, reader=reader, accounts=accounts, decide=decide,
        profiles=profiles,
    )


def _private(response, status):
    """Check that auth answers cannot be cached or revalidated."""
    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    assert "etag" not in response.headers and "last-modified" not in response.headers
    return response


def _headers(csrf):
    """Return the same-origin mutation headers."""
    return {"Origin": _ORIGIN, "X-CSRF-Token": csrf}


def _exchange(client, csrf, subject=_MEMBER):
    """Submit a synthetic token using the current browser proof."""
    return client.post(_STATUS, headers=_headers(csrf), json={"id_token": _token(subject)})


def _sign_in(client, subject=_MEMBER):
    """Bootstrap CSRF and sign in, returning the rotated proof."""
    csrf = _private(client.get(_STATUS), 200).json()["csrf_token"]
    return _private(_exchange(client, csrf, subject), 200).json()["csrf_token"]


@pytest.mark.parametrize("with_snapshot", [True, False])
def test_anonymous_bootstrap_and_exchange(hosted, with_snapshot):
    """AC1. Bootstrap is anonymous and a successful exchange rotates the browser state."""
    client = hosted.client(hosted.app(with_snapshot=with_snapshot))
    anonymous = _private(client.get(_STATUS, headers={"If-None-Match": "*"}), 200)
    csrf = anonymous.json()["csrf_token"]
    assert anonymous.json() == {"authenticated": False, "owner": False, "account_state": None, "csrf_token": csrf}
    assert _SESSION not in client.cookies
    assert _BOOTSTRAP in client.cookies
    assert client.get(_STATUS).json() == anonymous.json()
    assert not hosted.db.exists()
    hosted.load_sdk.assert_not_called()
    hosted.reader.assert_not_called()
    _private(client.get("/api/depot"), 401)

    exchange = _private(_exchange(client, csrf), 200)
    refreshed = exchange.json()["csrf_token"]
    assert refreshed != csrf
    assert exchange.json() == {
        "authenticated": True, "owner": False, "account_state": "waiting", "csrf_token": refreshed,
    }
    cookies = SimpleCookie()
    cookies.load("; ".join(exchange.headers.get_list("set-cookie")))
    session = cookies[_SESSION]
    assert session["secure"] and session["httponly"]
    assert session["samesite"] == "lax"
    assert session["path"] == "/" and not session["domain"]
    assert session["max-age"] == "28800"
    assert "test.session" not in session.value
    assert _BOOTSTRAP not in client.cookies
    assert client.get(_STATUS).json() == exchange.json()
    with sqlite3.connect(hosted.db) as db:
        assert db.execute("SELECT subject FROM account_mapping").fetchall() == [(_MEMBER,)]
    hosted.reader.assert_not_called()


@pytest.mark.parametrize(("headers", "peer", "base_url"), [
    ({"Origin": "https://other.example.test"}, "127.0.0.1", _ORIGIN),
    ({"Origin": "null"}, "127.0.0.1", _ORIGIN),
    ({"Origin": ""}, "127.0.0.1", _ORIGIN),
    ({"Origin": _ORIGIN + "/", "Host": "tree.example.test"}, "127.0.0.1", _ORIGIN),
    ({"Host": "tree.example.test.attacker.test"}, "127.0.0.1", _ORIGIN),
    ({"Forwarded": "for=127.0.0.1;proto=https"}, "127.0.0.1", _ORIGIN),
    ({"X-Forwarded-For": "127.0.0.1"}, "127.0.0.1", _ORIGIN),
    ({"X-Forwarded-Proto": "https"}, "127.0.0.1", _ORIGIN),
    ({}, "203.0.113.1", _ORIGIN),
    ({}, "127.0.0.1", "http://tree.example.test"),
])
def test_exchange_rejects_bad_boundary(hosted, headers, peer, base_url):
    """AC2. Untrusted origin, authority, scheme, or peer cannot reach the exchange."""
    application = hosted.app()
    browser = hosted.client(application)
    csrf = browser.get(_STATUS).json()["csrf_token"]
    client = hosted.client(application, peer=peer, origin=base_url)
    response = client.post(
        _STATUS, headers={
            **_headers(csrf), "Cookie": f"{_BOOTSTRAP}={browser.cookies[_BOOTSTRAP]}", **headers,
        }, json={"id_token": _token()},
    )
    _private(response, 403)
    assert "set-cookie" not in response.headers
    assert not hosted.db.exists()
    hosted.load_sdk.assert_not_called()


@pytest.mark.parametrize("kind", ["origin", "host", "x-csrf-token"])
def test_exchange_rejects_duplicate_boundary_headers(hosted, kind):
    """AC2. A second security header cannot alter how the request is interpreted."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    headers = {"origin": _ORIGIN, "x-csrf-token": csrf, "host": "tree.example.test"}
    response = client.post(
        _STATUS, headers=[*headers.items(), (kind, headers[kind])], json={"id_token": _token()},
    )
    _private(response, 403)
    hosted.load_sdk.assert_not_called()


@pytest.mark.parametrize(("body", "status"), [
    ('{"id_token":', 400),
    ('[["id_token","synthetic"]] ', 400),
    ('{"id_token":"synthetic","id_token":"other"}', 400),
    ('{"id_token":"synthetic","owner":true}', 400),
    ('{"id_token":null}', 401),
    ('{"id_token":""}', 401),
    ('{"id_token":"' + "x" * (16 * 1024) + '"}', 413),
])
def test_exchange_sanitizes_invalid_bodies(hosted, body, status):
    """AC2. Malformed input and forged roles are rejected without reflecting request data."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    response = _private(client.post(
        _STATUS, content=body, headers={**_headers(csrf), "Content-Type": "application/json"},
    ), status)
    assert "synthetic" not in response.text
    assert "set-cookie" not in response.headers
    assert not hosted.db.exists()
    hosted.load_sdk.assert_not_called()


def test_exchange_rejects_missing_csrf_and_non_json(hosted):
    """AC2. The browser proof is required before body parsing."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    _private(client.post(_STATUS, headers={"Origin": _ORIGIN}, json={"id_token": _token()}), 403)
    _private(client.post(_STATUS, headers=_headers(csrf), content=_token()), 415)
    hosted.load_sdk.assert_not_called()


@pytest.mark.parametrize(("failure", "status"), [
    ("invalid", 401), ("provider", 401), ("store", 503),
])
def test_exchange_fails_closed(hosted, failure, status):
    """AC2. Rejection or unavailable dependencies leave no browser session or sensitive output."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    if failure == "provider":
        hosted.load_sdk.side_effect = RuntimeError("synthetic private provider detail")
    if failure == "store":
        hosted.db.parent.write_text("synthetic obstruction")
    subject = "unknown" if failure == "invalid" else _MEMBER
    response = _private(_exchange(client, csrf, subject), status)
    assert _token(subject) not in response.text
    assert "synthetic" not in response.text
    assert "set-cookie" not in response.headers
    assert _SESSION not in client.cookies
    assert client.get(_STATUS).json()["csrf_token"] == csrf
    assert not hosted.db.exists()


def test_replay_of_old_csrf_and_bootstrap_cookie_is_rejected(hosted):
    """AC1/AC2. Rotation consumes the previous server-side exchange capability."""
    application = hosted.app()
    client = hosted.client(application)
    csrf = client.get(_STATUS).json()["csrf_token"]
    bootstrap = client.cookies[_BOOTSTRAP]
    _private(_exchange(client, csrf), 200)

    _private(_exchange(client, csrf, _OWNER), 403)
    replay = hosted.client(application)
    replay.cookies.set(_BOOTSTRAP, bootstrap, domain="tree.example.test", path="/")
    _private(_exchange(replay, csrf, _OWNER), 403)
    hosted.sdk.verify_id_token.assert_called_once()


def test_expired_or_ambiguous_bootstrap_cannot_exchange(hosted):
    """AC2. Expired state and ambiguous cookies are rejected before provider work."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    cookie = f"{_BOOTSTRAP}={client.cookies[_BOOTSTRAP]}"
    _private(client.post(
        _STATUS, headers={**_headers(csrf), "Cookie": f"{cookie}; {cookie}"}, json={"id_token": _token()},
    ), 403)
    hosted.clock.return_value += timedelta(minutes=10)
    _private(_exchange(client, csrf), 403)
    assert client.get(_STATUS).json()["csrf_token"] != csrf
    hosted.load_sdk.assert_not_called()


def test_parallel_exchange_commits_only_one_session(hosted):
    """AC1/AC2. Simultaneous submissions of one bootstrap produce one browser session."""
    application = hosted.app()
    client = hosted.client(application)
    csrf = client.get(_STATUS).json()["csrf_token"]
    cookie = f"{_BOOTSTRAP}={client.cookies[_BOOTSTRAP]}"
    barrier = Barrier(2)
    mint = hosted.sdk.create_session_cookie.side_effect

    def rendezvous(token, **kwargs):
        """Wait until both verified tokens have reached the mint boundary."""
        barrier.wait(timeout=5)
        return mint(token, **kwargs)

    def submit(subject):
        """Submit independently using an exact copy of the pre-exchange browser state."""
        return hosted.client(application).post(
            _STATUS, headers={**_headers(csrf), "Cookie": cookie}, json={"id_token": _token(subject)},
        ).status_code

    hosted.sdk.create_session_cookie.side_effect = rendezvous
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(submit, [_MEMBER, _OWNER])) == [200, 403]
    with sqlite3.connect(hosted.db) as db:
        assert db.execute("SELECT count(*) FROM account_mapping").fetchone() == (1,)


def test_status_does_not_clear_a_session_rotated_in_parallel(hosted):
    """AC1/AC3. An older status response must leave the replacement session cookie alone."""
    application = hosted.app()
    client = hosted.client(application)
    csrf = _sign_in(client)
    old_handle = client.cookies[_SESSION]
    started, rotated = Event(), Event()
    verify = hosted.sdk.verify_session_cookie.side_effect

    def wait_for_exchange(value, **kwargs):
        """Pause the member lookup while the browser exchanges the session."""
        if value.endswith(_MEMBER):
            started.set()
            assert rotated.wait(timeout=5)
        return verify(value, **kwargs)

    hosted.sdk.verify_session_cookie.side_effect = wait_for_exchange
    with ThreadPoolExecutor(max_workers=1) as workers:
        status = workers.submit(
            hosted.client(application).get, _STATUS, headers={"Cookie": f"{_SESSION}={old_handle}"},
        )
        try:
            assert started.wait(timeout=5)
            _private(_exchange(client, csrf, _OWNER), 200)
        finally:
            rotated.set()
        stale = _private(status.result(timeout=5), 200)
    assert all(not value.startswith(f"{_SESSION}=") for value in stale.headers.get_list("set-cookie"))
    _private(client.get("/owner"), 200)


def test_logout_with_rotated_proof_leaves_current_session_untouched(hosted):
    """AC4. A stale logout proof cannot clear the browser's replacement cookie."""
    application = hosted.app()
    client = hosted.client(application)
    old_csrf = _sign_in(client)
    old_handle = client.cookies[_SESSION]
    _private(_exchange(client, old_csrf, _OWNER), 200)

    stale = hosted.client(application).post(
        _LOGOUT, headers={**_headers(old_csrf), "Cookie": f"{_SESSION}={old_handle}"},
    )
    _private(stale, 403)
    assert "set-cookie" not in stale.headers
    _private(client.get("/owner"), 200)


def test_status_is_current_and_only_verified_owner_is_allowed(hosted):
    """AC3. Each browser only sees its own state and forged role headers grant nothing."""
    application = hosted.app(member_dependency=True)
    member = hosted.client(application)
    owner = hosted.client(application)
    _private(member.get("/verified"), 401)
    hosted.decide(AccountState.APPROVED)
    member_csrf = _sign_in(member)
    owner_csrf = _sign_in(owner, _OWNER)

    assert _private(member.get(_STATUS), 200).json() == {
        "authenticated": True, "owner": False, "account_state": "approved", "csrf_token": member_csrf,
    }
    assert _private(owner.get(_STATUS), 200).json() == {
        "authenticated": True, "owner": True, "account_state": "approved", "csrf_token": owner_csrf,
    }
    _private(member.get("/owner", headers={"X-Owner": "true", "X-Subject": _OWNER}), 403)
    _private(owner.get("/owner"), 200)
    _private(member.patch("/verified", headers={"Origin": _ORIGIN}), 403)
    _private(member.patch("/verified", headers=_headers(owner_csrf)), 403)
    _private(member.patch("/verified", headers={**_headers(member_csrf), "Origin": "https://other.example.test"}), 403)
    member_account = _private(member.patch("/verified", headers=_headers(member_csrf)), 200).json()
    assert member_account != owner.get("/verified").json()


_ACCOUNTS = "/api/accounts"


def _boundary(hosted, **kwargs):
    """One host with an owner, a member route and a browser for each of two identities."""
    application = hosted.app(member_dependency=True, **kwargs)
    return application, hosted.client(application), hosted.client(application)


def _decide(owner, proof, account_id, action):
    """Send one decision like the owner page does."""
    return owner.post(f"{_ACCOUNTS}/{account_id}/{action}", headers=_headers(proof))


def test_a_verified_new_account_waits_and_reaches_no_private_data(hosted):
    """#601 AC1: 403 on every private route before any data access."""
    client = hosted.client()
    proof = _sign_in(client)
    assert _private(client.get(_STATUS), 200).json()["account_state"] == "waiting"
    for path in ("/api/depot", "/api/markets", "/static/index.html", "/owner", _ACCOUNTS):
        _private(client.get(path), 403)
    _private(client.post("/api/requests", headers=_headers(proof), json={"kind": "full"}), 403)
    _private(client.get("/dashboard", follow_redirects=False), 303)
    hosted.reader.assert_not_called()
    member = hosted.client(hosted.app(member_dependency=True))
    _sign_in(member)
    _private(member.get("/verified"), 403)


def test_approval_takes_effect_on_the_next_request_of_the_same_session(hosted):
    """#601 AC2: no new sign-in; a rejection refuses that session again."""
    application, member, owner = _boundary(hosted)
    _sign_in(member)
    proof = _sign_in(owner, _OWNER)
    _private(member.get("/verified"), 403)

    [account] = _private(owner.get(_ACCOUNTS), 200).json()["accounts"]
    assert account | {"id": "", "created_at": ""} == {
        "id": "", "created_at": "", "name": "", "email": f"{_MEMBER}@example.test", "state": "waiting",
    }
    assert datetime.fromisoformat(account["created_at"]).utcoffset() == timedelta(0)
    _private(_decide(owner, proof, account["id"], "approve"), 204)
    assert _private(member.get("/verified"), 200).json() == {"account_id": account["id"]}
    assert member.get(_STATUS).json()["account_state"] == "approved"

    _private(_decide(owner, proof, account["id"], "reject"), 204)
    _private(member.get("/verified"), 403)
    assert member.get(_STATUS).json()["account_state"] == "rejected"


@pytest.mark.parametrize("reapproved", [False, True])
def test_blocking_ends_open_sessions(hosted, reapproved):
    """#601 AC3: the next request is signed out, also if the owner has approved again meanwhile."""
    application, member, owner = _boundary(hosted)
    hosted.decide(AccountState.APPROVED)
    _sign_in(member)
    second = hosted.client(application)
    _sign_in(second)
    proof = _sign_in(owner, _OWNER)
    [account] = owner.get(_ACCOUNTS).json()["accounts"]
    _private(_decide(owner, proof, account["id"], "block"), 204)
    if reapproved:
        _private(_decide(owner, proof, account["id"], "approve"), 204)

    for browser in (member, second):
        _private(browser.get("/verified"), 401)
        assert browser.get(_STATUS).json()["authenticated"] is False
    again = hosted.client(application)
    response = _exchange(again, again.get(_STATUS).json()["csrf_token"])
    assert response.status_code == (200 if reapproved else 423)
    assert (_SESSION in again.cookies) is reapproved
    assert owner.get(_STATUS).json()["owner"] is True


def test_a_block_recorded_elsewhere_ends_the_session_with_the_next_request(hosted):
    """#601 AC3: the state is read again for every request, not taken from the sign-in."""
    application, member, _ = _boundary(hosted)
    hosted.decide(AccountState.APPROVED)
    _sign_in(member)
    _private(member.get("/verified"), 200)
    hosted.decide(AccountState.BLOCKED)
    _private(member.get("/verified"), 401)
    hosted.decide(AccountState.APPROVED)
    _private(member.get("/verified"), 401)


@pytest.mark.parametrize("subject", [None, _MEMBER])
@pytest.mark.parametrize("approved", [False, True])
def test_only_the_owner_opens_the_account_view_or_decides(hosted, subject, approved):
    """#601 AC4: neither anonymous visitors nor members, approved or not."""
    target = hosted.decide(AccountState.WAITING, "synthetic-owner")  # Any existing account ID.
    if approved:
        hosted.decide(AccountState.APPROVED)
    client = hosted.client()
    proof = _sign_in(client, subject) if subject else client.get(_STATUS).json()["csrf_token"]
    denied = 403 if subject else 401
    page = _private(client.get("/accounts", follow_redirects=False), 303)
    assert page.headers["location"] == "/" and not page.content
    for path in (_ACCOUNTS, "/static/js/auth/accounts.js"):
        _private(client.get(path), denied)
    for action in ("approve", "reject", "block"):
        _private(_decide(client, proof, target, action), denied)
    assert hosted.accounts.state(target) is AccountState.WAITING


def test_a_decision_needs_the_browser_proof_and_a_known_other_account(hosted):
    """#601 AC4: no forged, cross-site or self-directed decision."""
    application, member, owner = _boundary(hosted)
    _sign_in(member)
    proof = _sign_in(owner, _OWNER)
    [account] = owner.get(_ACCOUNTS).json()["accounts"]  # The owner's own account is not listed.
    own = hosted.decide(AccountState.WAITING, _OWNER)
    path = f"{_ACCOUNTS}/{account['id']}/approve"
    _private(owner.post(path, headers={"Origin": _ORIGIN}), 403)
    _private(owner.post(path, headers={**_headers(proof), "Origin": "https://other.example.test"}), 403)
    _private(owner.post(path, headers={"X-CSRF-Token": proof}), 403)
    _private(owner.get(path), 405)
    _private(_decide(owner, proof, own, "block"), 404)
    _private(_decide(owner, proof, "f" * 32, "approve"), 404)
    _private(_decide(owner, proof, account["id"], "promote"), 404)
    assert hosted.accounts.state(account["id"]) is AccountState.WAITING
    assert owner.get(_STATUS).json()["owner"] is True


def test_the_owner_needs_no_approval(hosted):
    """#601 AC5: even a stored block of the owner's own mapping changes nothing."""
    hosted.decide(AccountState.BLOCKED, _OWNER)
    client = hosted.client()
    _sign_in(client, _OWNER)
    _private(client.get("/owner"), 200)
    assert client.get(_STATUS).json()["account_state"] == "approved"
    page = _private(client.get("/accounts"), 200).text
    assert 'data-hosted="true"' in page and "Konten freigeben" in page
    _private(client.get("/static/js/auth/accounts.js"), 200)


@pytest.mark.parametrize("with_snapshot", [True, False])
def test_the_account_page_escapes_branding_and_loads_its_modules(hosted, with_snapshot):
    """#601: a host without a dataset serves the page's modules too."""
    client = hosted.client(hosted.app(with_snapshot=with_snapshot))
    _sign_in(client, _OWNER)
    for path in ("/accounts", "/static/js/auth/accounts.js", "/static/js/dom.js", "/static/js/api.js",
                 "/static/js/auth/session.js", "/static/app.css", "/static/auth.css"):
        _private(client.get(path), 200)


@pytest.mark.parametrize("failing", ["state", "accounts", "set_state"])
def test_an_unavailable_account_store_fails_closed(hosted, failing, monkeypatch):
    """#601: without a readable decision there is no access and no half decision."""
    application, member, owner = _boundary(hosted)
    account_id = hosted.decide(AccountState.APPROVED)
    member_proof = _sign_in(member)
    proof = _sign_in(owner, _OWNER)
    monkeypatch.setattr(hosted.accounts, failing, Mock(side_effect=IdentityStoreError("synthetic-detail")))
    if failing == "state":
        response = _private(member.get("/verified"), 503)
        assert "synthetic-detail" not in response.text
        _private(member.get(_STATUS), 503)
        again = hosted.client(application)
        _private(_exchange(again, again.get(_STATUS).json()["csrf_token"]), 503)
        assert _SESSION not in again.cookies
        _private(owner.get("/owner"), 200)
    elif failing == "accounts":
        _private(owner.get(_ACCOUNTS), 503)
    else:
        _private(_decide(owner, proof, account_id, "block"), 503)
        _private(member.get("/verified", headers={"X-CSRF-Token": member_proof}), 200)


def test_private_mode_without_sign_in_has_no_account_view(hosted):
    """#601 AC5: the direct private app gains no route and no link."""
    client = TestClient(create_app(SnapshotSource.from_demo()), client=("127.0.0.1", 42000))
    assert client.get("/accounts").status_code == 404
    assert client.get(_ACCOUNTS).status_code == 404
    assert client.post(f"{_ACCOUNTS}/{'f' * 32}/approve").status_code in {404, 405}
    assert "accounts" not in client.get("/").text


@pytest.mark.parametrize("subject", [None, _MEMBER])
def test_a_pasted_dashboard_address_leads_everyone_else_to_the_public_entry(hosted, subject):
    """#561 AC4: no raw error page and no dashboard content; only the page itself redirects."""
    client = hosted.client()
    if subject:
        _sign_in(client, subject)
    refused = _private(client.get("/dashboard", follow_redirects=False), 303)
    assert refused.headers["location"] == "/" and not refused.content
    _private(client.get("/api/depot", follow_redirects=False), 403 if subject else 401)
    _private(client.head("/dashboard", follow_redirects=False), 403 if subject else 401)
    owner = hosted.client()
    _sign_in(owner, _OWNER)
    page = _private(owner.get("/dashboard", follow_redirects=False), 200)
    assert 'data-hosted="true"' in page.text and 'id="sign-out" hidden' in page.text


def test_missing_owner_binding_grants_no_owner_access(hosted):
    """AC3. A verified account stays a member when the host sets no owner subject."""
    client = hosted.client(hosted.app(owner_subject=None))
    _sign_in(client, _OWNER)
    assert _private(client.get(_STATUS), 200).json()["owner"] is False
    _private(client.get("/owner"), 403)


@pytest.mark.parametrize("owner_subject", [None, "", "   "])
def test_owner_only_requires_an_explicit_owner_subject(hosted, owner_subject):
    """#505: ``owner_only=True`` fails immediately when no owner subject is configured."""
    with pytest.raises(ValueError, match="Besitzerkennung"):
        hosted.app(owner_subject=owner_subject, owner_only=True)


def test_owner_only_refuses_other_account_before_store_or_session_and_hides_accounts(hosted, monkeypatch):
    """#505 AC4: other verified accounts get 403 before ``get_or_create``; ``/accounts`` is absent."""
    get_or_create = Mock(wraps=hosted.accounts.get_or_create)
    monkeypatch.setattr(hosted.accounts, "get_or_create", get_or_create)
    application = hosted.app(owner_subject=_OWNER, owner_only=True)

    visitor = hosted.client(application)
    landing = visitor.get("/")
    assert landing.status_code == 200
    assert 'data-owner-only="true"' in landing.text
    assert 'id="auth-register" type="button" disabled hidden' in landing.text
    csrf = visitor.get(_STATUS).json()["csrf_token"]
    refused = _private(_exchange(visitor, csrf, _MEMBER), 403)
    assert refused.json()["detail"] == "Kein Besitzerzugriff für dieses Konto."
    assert _SESSION not in visitor.cookies
    get_or_create.assert_not_called()
    assert not hosted.db.exists()
    # The bootstrap proof stayed intact, so the owner can still exchange with the same browser.
    ok = _private(_exchange(visitor, csrf, _OWNER), 200)
    assert ok.json()["owner"] is True
    assert get_or_create.call_count == 1
    assert 'data-owner-only="true"' in visitor.get("/dashboard").text
    for path in ("/accounts", _ACCOUNTS):
        _private(visitor.get(path), 404)
    _private(_decide(visitor, ok.json()["csrf_token"], "f" * 32, "approve"), 404)
    other = hosted.client(application)
    _private(other.get("/accounts", follow_redirects=False), 401)
    _private(other.get(_ACCOUNTS), 401)
    hosted.reader.assert_not_called()


@pytest.mark.parametrize("change", [
    {"iss": "https://session.firebase.google.com/other-project"},
    {"aud": "other-project"},
    {"email_verified": False},
])
def test_exchange_rechecks_the_minted_cookie_identity(hosted, change):
    """AC2/AC3. An unverified or wrong-project cookie cannot create a mapped account."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    claims = hosted.sdk.verify_session_cookie.side_effect
    hosted.sdk.verify_session_cookie.side_effect = lambda value, **kw: {**claims(value, **kw), **change}
    _private(_exchange(client, csrf, _OWNER), 401)
    assert not hosted.db.exists()
    assert _SESSION not in client.cookies


def test_owner_binding_uses_the_host_configured_provider_project(hosted):
    """AC2/AC3. An adapter for a different product project cannot establish owner access."""
    client = hosted.client(hosted.app(provider_project="other-project"))
    csrf = client.get(_STATUS).json()["csrf_token"]
    _private(_exchange(client, csrf, _OWNER), 401)
    _private(client.get("/owner"), 401)
    assert not hosted.db.exists()
    assert _SESSION not in client.cookies


@pytest.mark.parametrize("expired", [False, True])
def test_logout_clears_cookies_and_invalidates_the_local_session(hosted, expired):
    """AC4. Logout still works after expiry and a copied local cookie cannot authorize."""
    application = hosted.app()
    client = hosted.client(application)
    csrf = _sign_in(client)
    handle = client.cookies[_SESSION]
    if expired:
        hosted.clock.return_value += timedelta(hours=9)
    for headers in ({"Origin": _ORIGIN}, {**_headers(csrf), "Origin": "https://other.example.test"}):
        denied = _private(client.post(_LOGOUT, headers=headers), 403)
        assert "clear-site-data" not in denied.headers
    assert client.cookies[_SESSION] == handle
    hosted.sdk.verify_session_cookie.reset_mock()
    logout = _private(client.post(_LOGOUT, headers=_headers(csrf)), 204)
    hosted.sdk.verify_session_cookie.assert_not_called()
    assert logout.headers["clear-site-data"] == '"cache"'
    assert all("Max-Age=0" in value for value in logout.headers.get_list("set-cookie"))
    assert not client.cookies
    status = _private(client.get(_STATUS), 200)
    assert status.headers["clear-site-data"] == '"cache"'
    later = status.json()
    assert later["authenticated"] is False and later["csrf_token"] != csrf

    replay = hosted.client(application)
    replay.cookies.set(_SESSION, handle, domain="tree.example.test", path="/")
    _private(replay.get("/owner"), 401)
    _private(_exchange(replay, csrf), 403)
    _private(replay.post(_LOGOUT, headers=_headers(csrf)), 403)


def test_revoked_provider_cookie_never_authorizes(hosted):
    """AC4. Provider revocation is checked again on every authenticated request."""
    application = hosted.app()
    client = hosted.client(application)
    _sign_in(client, _OWNER)
    assert "clear-site-data" not in _private(client.get(_STATUS), 200).headers
    handle = client.cookies[_SESSION]
    verify = hosted.sdk.verify_session_cookie.side_effect
    hosted.sdk.verify_session_cookie.side_effect = ValueError("synthetic provider revocation")
    denied = _private(client.get("/owner"), 401)
    assert denied.headers["clear-site-data"] == '"cache"'
    redirect = _private(client.get("/dashboard", follow_redirects=False), 303)
    assert redirect.headers["clear-site-data"] == '"cache"'
    anonymous = _private(client.get(_STATUS), 200)
    assert anonymous.headers["clear-site-data"] == '"cache"'
    assert anonymous.json()["authenticated"] is False
    hosted.sdk.verify_session_cookie.side_effect = verify
    replay = hosted.client(application)
    replay.cookies.set(_SESSION, handle, domain="tree.example.test", path="/")
    _private(replay.get("/owner"), 401)
    _private(_exchange(client, anonymous.json()["csrf_token"]), 200)


def test_logout_consumes_anonymous_bootstrap(hosted):
    """AC4. An anonymous browser can clear its pending exchange capability."""
    client = hosted.client()
    csrf = client.get(_STATUS).json()["csrf_token"]
    bootstrap = client.cookies[_BOOTSTRAP]
    _private(client.post(_LOGOUT, headers=_headers(csrf)), 204)
    assert not client.cookies
    client.cookies.set(_BOOTSTRAP, bootstrap, domain="tree.example.test", path="/")
    _private(_exchange(client, csrf), 403)
    hosted.load_sdk.assert_not_called()


def test_bootstrap_capacity_does_not_evict_authenticated_sessions(hosted, monkeypatch):
    """Keep replay state bounded without letting anonymous bootstraps evict members."""
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 1)
    application = hosted.app()
    member = hosted.client(application)
    _sign_in(member)
    first, second = hosted.client(application), hosted.client(application)
    csrf = first.get(_STATUS).json()["csrf_token"]
    second.get(_STATUS)
    _private(_exchange(first, csrf), 403)
    assert _private(member.get(_STATUS), 200).json()["authenticated"]


def _use_live_clock_claims(hosted, extra_subjects=()):
    """Issue synthetic tokens relative to the injected clock with per-cookie expiry."""
    allowed = set(extra_subjects) | {_MEMBER, _OWNER}
    minted = {}
    original_mint = hosted.sdk.create_session_cookie.side_effect

    def mint(token, **kwargs):
        """Return a unique synthetic session cookie tied to the mint time."""
        cookie = f"{original_mint(token, **kwargs)}-{len(minted)}"
        minted[cookie] = (token.split(".")[2], hosted.clock())
        return cookie

    def claims(value, *, app, check_revoked):
        """Return synthetic claims with mint-time auth_time and eight-hour expiry."""
        assert check_revoked and app.project_id == _PROJECT
        if value in minted:
            subject, issued = minted[value]
            issuer = f"https://session.firebase.google.com/{_PROJECT}"
        else:
            _, kind, subject = value.split(".")
            assert kind == "id"
            issued = hosted.clock()
            issuer = _ISSUER
        if subject not in allowed:
            raise ValueError(f"Synthetic rejected token {value}")
        return {
            "iss": issuer, "aud": _PROJECT, "sub": subject,
            "auth_time": int(issued.timestamp()), "exp": int((issued + timedelta(hours=8)).timestamp()),
            "email_verified": True, "firebase": {"sign_in_provider": "password"},
            "email": f"{subject}@example.test",
        }

    hosted.sdk.create_session_cookie.side_effect = mint
    hosted.sdk.verify_id_token.side_effect = claims
    hosted.sdk.verify_session_cookie.side_effect = claims


def _session_pool(application):
    """Return the active runtime's session pool dictionary for capacity assertions."""
    runtime = application.state.app_auth
    return runtime._records[runtime._session_cookie]


def test_other_account_sign_ins_cannot_evict_the_owner(hosted, monkeypatch):
    """#680 AC1: repeated sign-ins by one account never evict the owner's session."""
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 4)
    application = hosted.app()
    owner = hosted.client(application)
    _sign_in(owner, _OWNER)
    for _ in range(10):
        _sign_in(hosted.client(application), _MEMBER)
    assert _private(owner.get(_STATUS), 200).json()["authenticated"] is True
    assert len(_session_pool(application)) == 4


def test_fourth_sign_in_replaces_only_that_accounts_oldest_session(hosted, monkeypatch):
    """#680 AC2: the fourth sign-in ends only the oldest session of the same account."""
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    application = hosted.app()
    owner = hosted.client(application)
    _sign_in(owner, _OWNER)
    browsers = [hosted.client(application) for _ in range(4)]
    for browser in browsers[:3]:
        _sign_in(browser, _MEMBER)
    _sign_in(browsers[3], _MEMBER)
    assert _private(browsers[0].get(_STATUS), 200).json()["authenticated"] is False
    for browser in browsers[1:]:
        assert _private(browser.get(_STATUS), 200).json()["authenticated"] is True
    assert _private(owner.get(_STATUS), 200).json()["authenticated"] is True


def test_expired_sessions_are_removed_before_active_ones_when_pool_is_full(hosted, monkeypatch):
    """#680 AC3: expired entries are evicted before any active session across accounts."""
    subjects = [f"synthetic-u{i}" for i in range(4)]
    _use_live_clock_claims(hosted, subjects)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 3)
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    application = hosted.app()
    clients = [hosted.client(application) for _ in subjects]
    _sign_in(clients[0], subjects[0])
    hosted.clock.return_value = _NOW + timedelta(hours=4)
    _sign_in(clients[1], subjects[1])
    _sign_in(clients[2], subjects[2])
    hosted.clock.return_value = _NOW + timedelta(hours=8, minutes=1)
    _sign_in(clients[3], subjects[3])
    assert _private(clients[0].get(_STATUS), 200).json()["authenticated"] is False
    for client in clients[1:]:
        assert _private(client.get(_STATUS), 200).json()["authenticated"] is True
    assert len(_session_pool(application)) == 3


def test_expired_session_of_same_account_is_dropped_before_active_one(hosted, monkeypatch):
    """#680 AC3: an account's expired session is purged before its oldest active session."""
    _use_live_clock_claims(hosted)
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 10)
    application = hosted.app()
    browsers = [hosted.client(application) for _ in range(4)]
    _sign_in(browsers[0], _MEMBER)
    hosted.clock.return_value = _NOW + timedelta(hours=4)
    _sign_in(browsers[1], _MEMBER)
    _sign_in(browsers[2], _MEMBER)
    hosted.clock.return_value = _NOW + timedelta(hours=8, minutes=1)
    _sign_in(browsers[3], _MEMBER)
    assert _private(browsers[0].get(_STATUS), 200).json()["authenticated"] is False
    for browser in browsers[1:]:
        assert _private(browser.get(_STATUS), 200).json()["authenticated"] is True
    assert len(_session_pool(application)) == 3


def test_many_accounts_cannot_grow_the_session_pool_past_limit(hosted, monkeypatch):
    """#680 AC3/AC4: once active accounts fill the pool, further non-owner sign-ins get 503."""
    subjects = [f"synthetic-m{i}" for i in range(6)]
    _use_live_clock_claims(hosted, subjects)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 3)
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    application = hosted.app()
    active = []
    for subject in subjects[:3]:
        browser = hosted.client(application)
        _sign_in(browser, subject)
        active.append(browser)
    for subject in subjects[3:]:
        browser = hosted.client(application)
        csrf = _private(browser.get(_STATUS), 200).json()["csrf_token"]
        refused = _private(_exchange(browser, csrf, subject), 503)
        assert refused.json() == {"detail": app_auth._UNAVAILABLE}
        assert _SESSION not in browser.cookies
        assert _private(browser.get(_STATUS), 200).json()["csrf_token"] == csrf
    assert len(_session_pool(application)) == 3
    for browser in active:
        assert _private(browser.get(_STATUS), 200).json()["authenticated"] is True


def test_full_pool_refuses_other_accounts_but_allows_owner_and_own_rotation(hosted, monkeypatch):
    """#680 AC4: a full pool refuses extra non-owner sessions while letting the owner sign in."""
    subjects = [f"synthetic-o{i}" for i in range(4)]
    _use_live_clock_claims(hosted, subjects)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 3)
    monkeypatch.setattr(app_auth, "_MAX_SESSIONS_PER_ACCOUNT", 3)
    application = hosted.app()
    clients = [hosted.client(application) for _ in subjects[:3]]
    for client, subject in zip(clients, subjects[:3], strict=True):
        _sign_in(client, subject)

    # An existing non-owner cannot open an extra session when the pool is full.
    second = hosted.client(application)
    csrf = _private(second.get(_STATUS), 200).json()["csrf_token"]
    _private(_exchange(second, csrf, subjects[0]), 503)
    assert _SESSION not in second.cookies

    # A different account submitting over an existing session does not drop that session on 503.
    c0_csrf = _private(clients[0].get(_STATUS), 200).json()["csrf_token"]
    _private(_exchange(clients[0], c0_csrf, subjects[3]), 503)
    assert _private(clients[0].get(_STATUS), 200).json()["authenticated"] is True

    # Rotating the same account's own session succeeds in place without evicting anyone.
    _private(_exchange(clients[0], c0_csrf, subjects[0]), 200)
    assert len(_session_pool(application)) == 3
    for client in clients:
        assert _private(client.get(_STATUS), 200).json()["authenticated"] is True

    # The owner can still sign in and evicts only the oldest non-owner session (clients[1]).
    owner = hosted.client(application)
    _sign_in(owner, _OWNER)
    assert _private(owner.get(_STATUS), 200).json()["authenticated"] is True
    assert _private(owner.get(_STATUS), 200).json()["owner"] is True
    assert len(_session_pool(application)) == 3
    assert _private(clients[1].get(_STATUS), 200).json()["authenticated"] is False
    assert _private(clients[0].get(_STATUS), 200).json()["authenticated"] is True
    assert _private(clients[2].get(_STATUS), 200).json()["authenticated"] is True

    # A second owner sign-in keeps the first owner session and evicts the next oldest non-owner.
    owner_two = hosted.client(application)
    _sign_in(owner_two, _OWNER)
    assert _private(owner.get(_STATUS), 200).json()["authenticated"] is True
    assert _private(owner_two.get(_STATUS), 200).json()["authenticated"] is True
    assert _private(clients[2].get(_STATUS), 200).json()["authenticated"] is False
    assert _private(clients[0].get(_STATUS), 200).json()["authenticated"] is True
    assert len(_session_pool(application)) == 3


def test_owner_sign_in_over_another_session_ends_only_that_session(hosted, monkeypatch):
    """#680: in a full pool the owner takes the place of this browser's session, not of a further one."""
    subjects = [f"synthetic-s{i}" for i in range(3)]
    _use_live_clock_claims(hosted, subjects)
    monkeypatch.setattr(app_auth, "_MAX_RECORDS", 3)
    application = hosted.app()
    clients = [hosted.client(application) for _ in subjects]
    for client, subject in zip(clients, subjects, strict=True):
        _sign_in(client, subject)
    _sign_in(clients[2], _OWNER)
    assert _private(clients[2].get(_STATUS), 200).json()["owner"] is True
    for client in clients[:2]:
        assert _private(client.get(_STATUS), 200).json()["authenticated"] is True
    assert len(_session_pool(application)) == 3


def test_auth_errors_are_private_even_before_routing_and_on_unexpected_failure(hosted, monkeypatch):
    """AC3. Cache protection also covers method errors and unexpected server errors."""
    client = hosted.client()
    _private(client.put(_STATUS), 403)
    _private(client.get(_STATUS + "/"), 401)
    _private(client.get(_STATUS, headers={"Host": "wrong.example.test"}), 403)

    csrf = client.get(_STATUS).json()["csrf_token"]
    monkeypatch.setattr(hosted.provider, "create_session", Mock(side_effect=RuntimeError(_token())))
    error = _private(_exchange(client, csrf), 500)
    assert _token() not in error.text
    assert _SESSION not in client.cookies


def test_feature_off_and_demo_keep_existing_entry_points(hosted):
    """Without hosted opt-in, neither the private app nor the bundled demo registers auth."""
    legacy = create_app(hosted.source)

    @legacy.get("/verified", dependencies=[Depends(require_user)])
    def verified():
        """Only an enabled hosted authenticator may allow this test route."""
        return {"allowed": True}

    private = hosted.client(legacy)
    assert private.get(_STATUS).status_code == 404
    assert private.get("/").status_code == 200
    _private(private.get("/verified"), 401)
    demo = hosted.client(create_app(
        SnapshotSource.from_demo(), app_auth=AppAuth(
            HostedProductSettings(BrowserProductSettings(_PRODUCT, _PROJECT, "Test", "logo", "theme"), _ORIGIN),
            hosted.provider, Mock(),
        ),
    ))
    assert demo.get(_STATUS).status_code == 404
    assert demo.get("/api/status").status_code == 200
    hosted.load_sdk.assert_not_called()


@pytest.mark.parametrize(("mode", "project", "message"), [
    ("hosted", _PROJECT, "HTTPS-ASGI-App"),
    ("hosted", "", "APP_AUTH_PROVIDER_PROJECT"),
    ("broken", _PROJECT, "APP_AUTH_MODE"),
])
def test_private_cli_rejects_hosted_or_incomplete_settings(mode, project, message, tmp_path, capsys):
    """Hosted environment settings cannot fall back to the legacy private application."""
    with pytest.raises(SystemExit) as exc:
        web_main.parse_settings([], {
            "APP_AUTH_MODE": mode, "APP_AUTH_PRODUCT_KEY": _PRODUCT, "APP_AUTH_PROVIDER_PROJECT": project,
            "APP_AUTH_ORIGIN": _ORIGIN, "APP_AUTH_DISPLAY_NAME": "Test", "APP_AUTH_LOGO": "logo",
            "APP_AUTH_THEME": "theme", "PORTFOLIO_SNAPSHOT_DIR": str(tmp_path),
        })
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_demo_mode_needs_no_snapshot_settings():
    """The explicit demo mode keeps the packaged synthetic source available."""
    source, requests, _, port = web_main.parse_settings([], {"APP_AUTH_MODE": "demo", "DEPOT_WEB_PORT": "0"})
    assert source.name == "demo" and requests is None and port == 0


def _proxy_headers(client_ip="203.0.113.10", **extra):
    """Return TLS-proxy headers with a single ``https`` proto and one forwarded client IP."""
    return {"X-Forwarded-Proto": "https", "X-Forwarded-For": client_ip, **extra}


def _extract_cookies(response):
    """Parse ``Set-Cookie`` headers into a ``name -> value`` mapping for plain-HTTP proxy tests."""
    jar = SimpleCookie()
    for header in response.headers.get_list("set-cookie"):
        jar.load(header)
    return {name: morsel.value for name, morsel in jar.items()}


def _cookie_header(cookies):
    """Serialize a ``name -> value`` mapping as a ``Cookie`` request header."""
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


def _proxy_bootstrap(client, client_ip="203.0.113.10"):
    """Fetch a signed bootstrap cookie and CSRF proof over plain HTTP behind the TLS proxy."""
    response = _private(client.get(_STATUS, headers=_proxy_headers(client_ip)), 200)
    cookies = _extract_cookies(response)
    assert _BOOTSTRAP in cookies
    return cookies[_BOOTSTRAP], response.json()["csrf_token"]


def test_without_tls_proxy_forwarded_proto_over_http_is_refused(hosted):
    """#506 AC1: plain HTTP with ``X-Forwarded-Proto: https`` is rejected when ``tls_proxy`` is off."""
    application = hosted.app(tls_proxy=False)
    http_client = hosted.client(application, origin="http://tree.example.test")
    _private(http_client.get(_STATUS, headers={"X-Forwarded-Proto": "https"}), 403)
    _private(http_client.get("/api/depot", headers={"X-Forwarded-Proto": "https"}), 403)
    _private(
        http_client.post(
            _STATUS,
            headers={"X-Forwarded-Proto": "https", "Origin": _ORIGIN},
            json={"id_token": _token()},
        ),
        403,
    )
    hosted.load_sdk.assert_not_called()
    hosted.reader.assert_not_called()


def test_tls_proxy_allows_only_one_exact_https_forwarded_proto(hosted):
    """#506 AC2: one ``X-Forwarded-Proto: https`` lets sign-in succeed; all other forms return 403."""
    application = hosted.app(tls_proxy=True)
    http_client = hosted.client(application, peer="203.0.113.5", origin="http://tree.example.test")

    for bad_headers in (
        [],
        [("X-Forwarded-Proto", "http")],
        [("X-Forwarded-Proto", "HTTPS")],
        [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "https")],
        [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "http")],
        [("X-Forwarded-Proto", "https,http")],
        [("X-Forwarded-Proto", "https, https")],
    ):
        _private(http_client.get(_STATUS, headers=bad_headers), 403)
        _private(
            http_client.post(
                _STATUS, headers=[*bad_headers, ("Origin", _ORIGIN)], json={"id_token": _token()},
            ),
            403,
        )
    # Even over direct HTTPS, missing X-Forwarded-Proto fails closed when tls_proxy is enabled.
    https_client = hosted.client(application, peer="203.0.113.5", origin=_ORIGIN)
    _private(https_client.get(_STATUS), 403)
    hosted.load_sdk.assert_not_called()

    bootstrap, csrf = _proxy_bootstrap(http_client, "203.0.113.5")
    exchange = _private(
        http_client.post(
            _STATUS,
            headers=_proxy_headers("203.0.113.5", **_headers(csrf), Cookie=f"{_BOOTSTRAP}={bootstrap}"),
            json={"id_token": _token(_OWNER)},
        ),
        200,
    )
    jar = SimpleCookie()
    jar.load("; ".join(exchange.headers.get_list("set-cookie")))
    assert jar[_SESSION]["secure"] and jar[_SESSION]["httponly"]
    assert jar[_SESSION]["samesite"] == "lax"
    session_cookie = f"{_SESSION}={jar[_SESSION].value}"
    assert _private(
        http_client.get(_STATUS, headers=_proxy_headers("203.0.113.5", Cookie=session_cookie)), 200,
    ).json()["owner"] is True
    _private(
        http_client.post(
            _LOGOUT,
            headers=_proxy_headers(
                "203.0.113.5", **_headers(exchange.json()["csrf_token"]), Cookie=session_cookie,
            ),
        ),
        204,
    )


@pytest.mark.parametrize("forwarded", [
    {"X-Forwarded-For": "127.0.0.1"},
    {"X-Forwarded-For": "100.64.0.1"},
    {"X-Real-IP": "127.0.0.1"},
    {"Forwarded": "for=127.0.0.1;proto=https"},
])
def test_tls_proxy_forged_headers_grant_no_access(hosted, forwarded):
    """#506 AC4: forged private-network headers without a session return 401 and never load data."""
    application = hosted.app(tls_proxy=True)
    client = hosted.client(application, peer="203.0.113.5", origin="http://tree.example.test")
    headers = {"X-Forwarded-Proto": "https", **forwarded}
    _private(client.get("/api/depot", headers=headers), 401)
    _private(client.post("/api/dcf/preview", headers={**headers, "Origin": _ORIGIN}, json={}), 401)
    hosted.reader.assert_not_called()
    hosted.load_sdk.assert_not_called()


def test_tls_proxy_refuses_every_unlisted_write_even_from_loopback(hosted):
    """#506: only exchange, logout and ``POST /api/dcf/preview`` pass the TLS-proxy write guard."""
    application = hosted.app(tls_proxy=True, owner_only=False)
    client = hosted.client(application, peer="127.0.0.1", origin="http://tree.example.test")
    bootstrap, csrf = _proxy_bootstrap(client, "127.0.0.1")
    exchange = _private(
        client.post(
            _STATUS,
            headers=_proxy_headers("127.0.0.1", **_headers(csrf), Cookie=f"{_BOOTSTRAP}={bootstrap}"),
            json={"id_token": _token(_OWNER)},
        ),
        200,
    )
    session_cookie = f"{_SESSION}={_extract_cookies(exchange)[_SESSION]}"
    owner_headers = _proxy_headers(
        "127.0.0.1", **_headers(exchange.json()["csrf_token"]), Cookie=session_cookie,
    )
    # Allowed write reaches validation (422), not the write guard (403).
    _private(client.post("/api/dcf/preview", headers=owner_headers, json={}), 422)
    for path in (
        "/api/requests",
        "/api/assumptions/demo-key",
        "/api/adhoc/requests",
        "/api/adhoc/requests/1/valuation",
        "/api/adhoc/requests/1/scenarios",
        f"/api/accounts/{'a' * 32}/approve",
    ):
        _private(client.post(path, headers=owner_headers, json={}), 403)
    _private(client.put(_STATUS, headers=owner_headers), 403)
    _private(client.delete("/api/depot", headers=owner_headers), 403)


def test_tls_proxy_sign_in_rate_limit_per_client_and_total(hosted, monkeypatch, caplog):
    """#506 AC5/AC7: limits return 429 with Retry-After, keep owner session and never log secrets."""
    monkeypatch.setattr(app_auth, "_MAX_SIGN_INS_PER_CLIENT", 2)
    monkeypatch.setattr(app_auth, "_MAX_SIGN_INS_TOTAL", 3)
    monkeypatch.setattr(app_auth, "_SIGN_IN_WINDOW", timedelta(seconds=60))
    application = hosted.app(tls_proxy=True)
    client = hosted.client(application, peer="198.51.100.1", origin="http://tree.example.test")

    with caplog.at_level(logging.DEBUG):
        owner_bootstrap, owner_csrf = _proxy_bootstrap(client, "203.0.113.10")
        owner_login = _private(
            client.post(
                _STATUS,
                headers=_proxy_headers(
                    "203.0.113.10", **_headers(owner_csrf), Cookie=f"{_BOOTSTRAP}={owner_bootstrap}",
                ),
                json={"id_token": _token(_OWNER)},
            ),
            200,
        )
        owner_cookie = f"{_SESSION}={_extract_cookies(owner_login)[_SESSION]}"

        attacker_bootstrap, attacker_csrf = _proxy_bootstrap(client, "203.0.113.10")
        # Spoofed earlier entry and IPv4-mapped IPv6 still map to the same last IP.
        _private(
            client.post(
                _STATUS,
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-For": "192.0.2.9, ::ffff:203.0.113.10",
                    **_headers(attacker_csrf),
                    "Cookie": f"{_BOOTSTRAP}={attacker_bootstrap}",
                },
                json={"id_token": _token("unknown")},
            ),
            401,
        )
        hosted.sdk.verify_id_token.reset_mock()
        blocked = _private(
            client.post(
                _STATUS,
                headers=[
                    ("X-Forwarded-Proto", "https"),
                    ("X-Forwarded-For", "192.0.2.8"),
                    ("X-Forwarded-For", "203.0.113.10"),
                    *_headers(attacker_csrf).items(),
                    ("Cookie", f"{_BOOTSTRAP}={attacker_bootstrap}"),
                ],
                json={"id_token": _token("unknown")},
            ),
            429,
        )
        assert int(blocked.headers["retry-after"]) == 60
        assert "Zu viele Anmeldeversuche" in blocked.json()["detail"]
        hosted.sdk.verify_id_token.assert_not_called()

        # Existing owner session keeps working even from the rate-limited client IP.
        assert _private(
            client.get(_STATUS, headers=_proxy_headers("203.0.113.10", Cookie=owner_cookie)), 200,
        ).json()["owner"] is True

        # A different client is not blocked by the first client's per-client limit.
        other_bootstrap, other_csrf = _proxy_bootstrap(client, "203.0.113.20")
        _private(
            client.post(
                _STATUS,
                headers=_proxy_headers(
                    "203.0.113.20", **_headers(other_csrf), Cookie=f"{_BOOTSTRAP}={other_bootstrap}",
                ),
                json={"id_token": _token("unknown")},
            ),
            401,
        )

        # Now the global total (3) is reached; a third distinct IP receives 429 without provider call.
        third_bootstrap, third_csrf = _proxy_bootstrap(client, "203.0.113.30")
        hosted.sdk.verify_id_token.reset_mock()
        total_blocked = _private(
            client.post(
                _STATUS,
                headers=_proxy_headers(
                    "203.0.113.30", **_headers(third_csrf), Cookie=f"{_BOOTSTRAP}={third_bootstrap}",
                ),
                json={"id_token": _token("unknown")},
            ),
            429,
        )
        assert int(total_blocked.headers["retry-after"]) == 60
        hosted.sdk.verify_id_token.assert_not_called()

        # After the window elapses the owner can sign in again.
        hosted.clock.return_value = _NOW + timedelta(seconds=61)
        _private(
            client.post(
                _STATUS,
                headers=_proxy_headers(
                    "203.0.113.30", **_headers(third_csrf), Cookie=f"{_BOOTSTRAP}={third_bootstrap}",
                ),
                json={"id_token": _token(_OWNER)},
            ),
            200,
        )

    logs = caplog.text
    for forbidden in (
        _token(_OWNER), _token("unknown"), owner_cookie, attacker_bootstrap,
        f"{_OWNER}@example.test", "203.0.113.10", "203.0.113.20", "203.0.113.30",
    ):
        assert forbidden not in logs


def test_tls_proxy_client_key_normalizes_ipv6_and_invalid_entries():
    """Invalid or missing ``X-Forwarded-For`` values share one bucket; IPv6 forms normalize."""
    from starlette.requests import Request

    def make_request(headers):
        """Construct a minimal ASGI request with raw ``X-Forwarded-For`` headers."""
        return Request({"type": "http", "headers": [(b"x-forwarded-for", h.encode()) for h in headers]})

    assert app_auth._client_key(make_request([])) == "unknown"
    assert app_auth._client_key(make_request(["not-an-ip"])) == "unknown"
    assert app_auth._client_key(make_request(["203.0.113.1, "])) == "unknown"
    # One client can use every address of its /64, so they all count as one.
    for address in ("2001:0db8::1", "2001:db8::1", "2001:db8::ffff:0:0:9"):
        assert app_auth._client_key(make_request([address])) == "2001:db8::/64"
    assert app_auth._client_key(make_request(["2001:db8:0:1::1"])) == "2001:db8:0:1::/64"
    assert app_auth._client_key(make_request(["::ffff:203.0.113.5"])) == "203.0.113.5"


def test_tls_proxy_5000_anonymous_bootstraps_do_not_block_owner(hosted):
    """#506 AC6: 5,000 anonymous status calls allocate no bootstrap state and keep owner bootstrap valid."""
    application = hosted.app(tls_proxy=True)
    client = hosted.client(application, peer="203.0.113.5", origin="http://tree.example.test")
    owner_bootstrap, owner_csrf = _proxy_bootstrap(client, "203.0.113.10")
    for _ in range(5000):
        response = client.get(_STATUS, headers=_proxy_headers("203.0.113.11"))
        assert response.status_code == 200
    runtime = application.state.app_auth
    assert len(runtime._records[runtime._bootstrap_cookie]) == 0
    _private(
        client.post(
            _STATUS,
            headers=_proxy_headers(
                "203.0.113.10", **_headers(owner_csrf), Cookie=f"{_BOOTSTRAP}={owner_bootstrap}",
            ),
            json={"id_token": _token(_OWNER)},
        ),
        200,
    )


def test_tls_proxy_signed_bootstrap_rejects_tamper_expiry_replay_and_parallel(hosted):
    """#506 AC6: signed stateless bootstraps enforce expiry, integrity, logout and single exchange."""
    application = hosted.app(tls_proxy=True)
    client = hosted.client(application, peer="203.0.113.5", origin="http://tree.example.test")
    bootstrap, csrf = _proxy_bootstrap(client)

    # Tampered token (last char altered) cannot exchange.
    tampered = bootstrap[:-1] + ("A" if bootstrap[-1] != "A" else "B")
    _private(
        client.post(
            _STATUS,
            headers=_proxy_headers("203.0.113.5", **_headers(csrf), Cookie=f"{_BOOTSTRAP}={tampered}"),
            json={"id_token": _token(_OWNER)},
        ),
        403,
    )

    # Logout consumes the bootstrap so later exchange fails.
    _private(
        client.post(
            _LOGOUT,
            headers=_proxy_headers("203.0.113.5", **_headers(csrf), Cookie=f"{_BOOTSTRAP}={bootstrap}"),
        ),
        204,
    )
    _private(
        client.post(
            _STATUS,
            headers=_proxy_headers("203.0.113.5", **_headers(csrf), Cookie=f"{_BOOTSTRAP}={bootstrap}"),
            json={"id_token": _token(_OWNER)},
        ),
        403,
    )

    # Parallel exchanges of one signed bootstrap commit one session; a hanging one does not block the retry.
    fresh, fresh_csrf = _proxy_bootstrap(client)
    entered, release = Event(), Event()
    mint = hosted.sdk.create_session_cookie.side_effect
    calls = []

    def pause_first(token, **kwargs):
        """Hold only the first exchange inside session creation, like a hanging provider call."""
        calls.append(token)
        if len(calls) == 1:
            entered.set()
            assert release.wait(timeout=5)
        return mint(token, **kwargs)

    def submit():
        """Send one exchange attempt using the same bootstrap cookie."""
        return hosted.client(application, peer="203.0.113.5", origin="http://tree.example.test").post(
            _STATUS,
            headers=_proxy_headers("203.0.113.5", **_headers(fresh_csrf), Cookie=f"{_BOOTSTRAP}={fresh}"),
            json={"id_token": _token(_OWNER)},
        ).status_code

    hosted.sdk.create_session_cookie.side_effect = pause_first
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            first = workers.submit(submit)
            try:
                assert entered.wait(timeout=5)
                second_status = submit()
            finally:
                release.set()
            first_status = first.result(timeout=5)
    finally:
        hosted.sdk.create_session_cookie.side_effect = mint
    assert (first_status, second_status) == (403, 200)
    assert len(_session_pool(application)) == 1

    # Expired signed bootstrap is rejected before provider calls.
    expiring, exp_csrf = _proxy_bootstrap(client)
    hosted.clock.return_value = _NOW + timedelta(minutes=10)
    hosted.sdk.verify_id_token.reset_mock()
    _private(
        client.post(
            _STATUS,
            headers=_proxy_headers("203.0.113.5", **_headers(exp_csrf), Cookie=f"{_BOOTSTRAP}={expiring}"),
            json={"id_token": _token(_OWNER)},
        ),
        403,
    )
    hosted.sdk.verify_id_token.assert_not_called()
