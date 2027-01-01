"""Offline hosted authentication tests through the FastAPI entry point."""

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
from portfolio_dashboard.identity.store import SqliteAccountRepository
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
        path, product_key=_PRODUCT, issuer=_ISSUER, forbidden_roots=(tmp_path / "snapshot",),
    )
    reader = Mock(side_effect=AssertionError("Hosted auth must not load a snapshot"))
    source = SnapshotSource("dir", reader, reader)

    def app(owner_subject=_OWNER, *, provider_project=_PROJECT, with_snapshot=True,
            snapshot=source, member_dependency=False, api_key="", **kwargs):
        """Build the production boundary or a separate host to exercise the member dependency."""
        browser = replace(product.browser, provider_project=provider_project, provider_api_key=api_key)
        settings = replace(product, browser=browser)
        auth = AppAuth(settings, provider, accounts, owner_subject=owner_subject)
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

    return SimpleNamespace(
        app=app, client=client, clock=clock, sdk=sdk, provider=provider, load_sdk=load_sdk,
        db=path / "identity.sqlite3", source=source, reader=reader,
    )


def _private(response, status):
    """Check that auth answers cannot be cached or revalidated."""
    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    assert "etag" not in response.headers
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
    assert anonymous.json() == {"authenticated": False, "owner": False, "csrf_token": csrf}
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
    assert exchange.json() == {"authenticated": True, "owner": False, "csrf_token": refreshed}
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
    member_csrf = _sign_in(member)
    owner_csrf = _sign_in(owner, _OWNER)

    assert _private(member.get(_STATUS), 200).json() == {
        "authenticated": True, "owner": False, "csrf_token": member_csrf,
    }
    assert _private(owner.get(_STATUS), 200).json() == {
        "authenticated": True, "owner": True, "csrf_token": owner_csrf,
    }
    _private(member.get("/owner", headers={"X-Owner": "true", "X-Subject": _OWNER}), 403)
    _private(owner.get("/owner"), 200)
    _private(member.patch("/verified", headers={"Origin": _ORIGIN}), 403)
    _private(member.patch("/verified", headers=_headers(owner_csrf)), 403)
    _private(member.patch("/verified", headers={**_headers(member_csrf), "Origin": "https://other.example.test"}), 403)
    member_account = _private(member.patch("/verified", headers=_headers(member_csrf)), 200).json()
    assert member_account != owner.get("/verified").json()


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
    _private(client.post(_LOGOUT, headers={"Origin": _ORIGIN}), 403)
    _private(client.post(_LOGOUT, headers={**_headers(csrf), "Origin": "https://other.example.test"}), 403)
    assert client.cookies[_SESSION] == handle
    hosted.sdk.verify_session_cookie.reset_mock()
    logout = _private(client.post(_LOGOUT, headers=_headers(csrf)), 204)
    hosted.sdk.verify_session_cookie.assert_not_called()
    assert all("Max-Age=0" in value for value in logout.headers.get_list("set-cookie"))
    assert not client.cookies
    later = _private(client.get(_STATUS), 200).json()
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
    handle = client.cookies[_SESSION]
    verify = hosted.sdk.verify_session_cookie.side_effect
    hosted.sdk.verify_session_cookie.side_effect = ValueError("synthetic provider revocation")
    _private(client.get("/owner"), 401)
    anonymous = _private(client.get(_STATUS), 200)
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
