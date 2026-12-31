"""Offline security tests for report access control, OIDC sessions and archival grants (#540).

Uses a real Authlib client over ``httpx.MockTransport`` with an ephemeral RSA
signing key, fixed clocks far from wall time, synthetic identities and temporary
directories only. No sockets, live IdPs or real credentials are used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import copy_demo_snapshot
from fastapi import Depends
from fastapi.testclient import TestClient
from joserfc import jwk, jwt

# Authlib 1.9+ prefers httpx2 over httpx when installed (pulled in by mcp==2.3.0).
try:
    import httpx2 as _oidc_httpx
except ImportError:
    import httpx as _oidc_httpx

from portfolio_dashboard.backend.adhoc import (
    ADHOC_LIFETIME,
    ARCHIVAL_NOTICE_MISSING_TEXT,
    ARCHIVAL_NOTICE_VERSION,
    CONSENT_MISSING_TEXT,
    AdhocStore,
)
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.request_client import AdhocRequestClient
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import report_access as ra
from portfolio_dashboard.web.server import (
    ADHOC_HEADER,
    FORBIDDEN_MESSAGE,
    create_app,
)
from portfolio_dashboard.web.views.adhoc import _demo_facts

ISSUER = "https://idp.example.invalid"
ORIGIN = "https://depot.example.ts.net"
HOST = "depot.example.ts.net"
CLIENT_ID = "synthetic-client-id"
CLIENT_SECRET = "synthetic-client-secret"
OWNER_SUB = "synthetic-owner-sub"
OTHER_SUB = "synthetic-other-sub"
TAILNET = "100.101.1.2"
# Intentionally far from wall clock to confirm fixed-clock enforcement everywhere.
FIXED_NOW = datetime(2031, 6, 15, 10, 0, tzinfo=UTC)
TICKER = "RPTT"
COOKIE = ra.SESSION_COOKIE_NAME
CSRF = ra.CSRF_HEADER_NAME

# Generated once at module import for fast deterministic signing across tests.
_IDP_KEY = jwk.RSAKey.generate_key(
    2048, parameters={"kid": "synthetic-kid-1", "use": "sig", "alg": "RS256"},
)
_ATTACKER_KEY = jwk.RSAKey.generate_key(
    2048, parameters={"kid": "synthetic-kid-1", "use": "sig", "alg": "RS256"},
)


class FakeOidcProvider:
    """In-memory OIDC IdP backed by ``MockTransport`` and ephemeral RSA keys."""

    def __init__(self, clock_fn) -> None:
        """Keep mutable knobs for negative callback and metadata tests."""
        self._clock_fn = clock_fn
        self.metadata_overrides: dict[str, object] = {}
        self.signing_key = _IDP_KEY
        self.token_overrides: dict[str, object] | None = None
        self.omit_id_token = False
        self.claim_overrides: dict[str, object] = {}
        self.subject = OWNER_SUB
        self.last_auth_params: dict[str, str] = {}
        self.last_token_form: dict[str, str] = {}
        self.codes: dict[str, dict[str, str]] = {}
        self.transport = _oidc_httpx.MockTransport(self._handle)

    def metadata(self) -> dict[str, object]:
        """Return standard discovery metadata with optional test overrides."""
        base: dict[str, object] = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/authorize",
            "token_endpoint": f"{ISSUER}/token",
            "jwks_uri": f"{ISSUER}/jwks",
            "id_token_signing_alg_values_supported": ["RS256"],
        }
        base.update(self.metadata_overrides)
        return base

    def register_code(self, code: str, auth_location: str) -> None:
        """Record the nonce and PKCE challenge from ``/auth/login`` for ``code``."""
        parsed = urlsplit(auth_location)
        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.last_auth_params = params
        self.codes[code] = params

    def _pkce_ok(self, challenge: str | None, verifier: str | None) -> bool:
        """Verify S256 PKCE binding."""
        if not challenge or not verifier:
            return False
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return computed == challenge

    def _handle(self, request: _oidc_httpx.Request) -> _oidc_httpx.Response:
        """Serve discovery, JWKS and token endpoints offline."""
        if request.url.path == "/.well-known/openid-configuration":
            return _oidc_httpx.Response(200, json=self.metadata())
        if request.url.path == "/jwks":
            return _oidc_httpx.Response(200, json={"keys": [_IDP_KEY.as_dict(private=False)]})
        if request.url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            self.last_token_form = form
            params = self.codes.get(form.get("code", ""))
            if params is None or not self._pkce_ok(
                params.get("code_challenge"), form.get("code_verifier"),
            ):
                return _oidc_httpx.Response(400, json={"error": "invalid_grant"})
            if self.token_overrides is not None:
                return _oidc_httpx.Response(200, json=self.token_overrides)
            now_ts = int(self._clock_fn().timestamp())
            claims: dict[str, object] = {
                "iss": ISSUER,
                "sub": self.subject,
                "aud": CLIENT_ID,
                "iat": now_ts - 10,
                "exp": now_ts + 3600,
                "nonce": params["nonce"],
                "email": "ignored@example.invalid",
            }
            claims.update(self.claim_overrides)
            body: dict[str, object] = {
                "access_token": "synthetic-access-token-not-stored",
                "refresh_token": "synthetic-refresh-token-not-stored",
                "token_type": "Bearer",
                "expires_in": 3600,
            }
            if not self.omit_id_token:
                body["id_token"] = jwt.encode(
                    {"alg": "RS256", "kid": "synthetic-kid-1"},
                    claims,
                    self.signing_key,
                )
            return _oidc_httpx.Response(200, json=body)
        return _oidc_httpx.Response(404, json={"error": "not_found"})


class Harness:
    """Isolated FastAPI app with fake IdP, fixed clock and synthetic report routes."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        enabled: bool = True,
        writer_enabled: bool = True,
        with_oidc: bool = True,
        with_adhoc: bool = True,
        allowed_hosts: frozenset[str] = frozenset(),
        demo: bool = False,
    ) -> None:
        """Build the app and attach test-only routes proving guard ordering."""
        self.now = FIXED_NOW
        self.root = tmp_path
        self.lookups: list[str] = []
        self.mutations: list[str] = []
        self.idp = FakeOidcProvider(lambda: self.now)
        if demo:
            source = SnapshotSource.from_demo()
            self.store = None
            adhoc_client = None
        else:
            copy_demo_snapshot(tmp_path / "snapshot")
            source = SnapshotSource.from_dir(tmp_path / "snapshot", clock=lambda: self.now)
            self.store = AdhocStore(tmp_path / "inputs", clock=lambda: self.now)
            adhoc_client = AdhocRequestClient(self.store) if with_adhoc else None
        oidc = (
            ra.ReportOidcConfig(
                issuer=ISSUER,
                owner_subject=OWNER_SUB,
                client_id=CLIENT_ID,
                client_secret=CLIENT_SECRET,
                origin=ORIGIN,
            )
            if with_oidc
            else None
        )
        config = ra.ReportAccessConfig(
            enabled=enabled,
            writer_enabled=writer_enabled,
            allowed_hosts=allowed_hosts,
            oidc=oidc,
            http_transport=self.idp.transport,
        )
        self.app = create_app(
            source,
            adhoc=adhoc_client,
            report_access=config,
            clock=lambda: self.now,
        )
        self.access: ra.ReportAccess | None = self.app.state.report_access
        if self.access is not None:
            self._mount_probe_routes(self.access)

    def _mount_probe_routes(self, access: ra.ReportAccess) -> None:
        """Mount synthetic report routes using the real access dependencies."""
        # Remove production report routes installed by create_app so probe routes
        # verify the access boundary and middleware ordering directly.
        self.app.router.routes = [
            route
            for route in self.app.router.routes
            if getattr(route, "path", None)
            not in {"/api/reports", "/api/reports/{report_id}", "/api/reports/{report_id}/pdf"}
        ]
        reader = [Depends(access.private_reader)]
        preview_owner = [Depends(access.owner_dependency(require_writer=False))]
        writer_owner = [Depends(access.owner_dependency(require_writer=True))]

        @self.app.get("/api/reports", dependencies=reader)
        def list_reports() -> dict[str, object]:
            self.lookups.append("list")
            return {"items": []}

        # Register before ``{report_id}`` so FastAPI routes ``/boom`` here.
        @self.app.get("/api/reports/boom", dependencies=reader)
        def report_boom() -> dict[str, object]:
            raise RuntimeError("secret-internal-traceback-value")

        @self.app.get("/api/reports/{report_id}", dependencies=reader)
        def report_detail(report_id: str) -> dict[str, object]:
            self.lookups.append(f"detail:{report_id}")
            return {"id": report_id}

        @self.app.get("/api/reports/{report_id}/history", dependencies=reader)
        def report_history(report_id: str) -> dict[str, object]:
            self.lookups.append(f"history:{report_id}")
            return {"history": [report_id]}

        @self.app.get("/api/reports/{report_id}/pdf", dependencies=reader)
        def report_pdf(report_id: str) -> bytes:
            self.lookups.append(f"pdf:{report_id}")
            return b"%PDF-synthetic"

        @self.app.post("/api/reports/imports/preview", dependencies=preview_owner)
        def import_preview() -> dict[str, object]:
            self.mutations.append("import_preview")
            return {"preview": True}

        @self.app.post("/api/reports/imports", dependencies=writer_owner)
        def import_confirm() -> dict[str, object]:
            self.mutations.append("import_confirm")
            return {"imported": True}

        @self.app.post("/api/reports/sync", dependencies=writer_owner)
        def sync_reports() -> dict[str, object]:
            self.mutations.append("sync")
            return {"synced": True}

        @self.app.post("/api/reports", dependencies=writer_owner)
        def write_report() -> dict[str, object]:
            self.mutations.append("write")
            return {"saved": True}

        @self.app.post("/api/reports/decisions", dependencies=writer_owner)
        def owner_decision() -> dict[str, object]:
            self.mutations.append("decision")
            return {"decided": True}

    def client(self, address: str = TAILNET, base_url: str = ORIGIN) -> TestClient:
        """Create a ``TestClient`` anchored to ``address`` and ``base_url``."""
        return TestClient(
            self.app,
            base_url=base_url,
            client=(address, 50000),
            raise_server_exceptions=False,
        )

    def start_login(self, client: TestClient, code: str = "code-1") -> tuple[str, str]:
        """Call ``/auth/login`` and return ``(state, pending_cookie_value)``."""
        resp = client.get("/api/reports/auth/login", follow_redirects=False)
        assert resp.status_code == 302, resp.text
        location = resp.headers["location"]
        self.idp.register_code(code, location)
        set_cookie = resp.headers["set-cookie"]
        assert f"{COOKIE}=" in set_cookie
        for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/"):
            assert flag.lower() in set_cookie.lower()
        assert "domain=" not in set_cookie.lower()
        assert resp.headers["cache-control"] == "private, no-store"
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert resp.headers["x-content-type-options"] == "nosniff"
        # No client secrets or tokens in redirect URL.
        assert CLIENT_SECRET not in location
        assert "id_token" not in location
        assert "access_token" not in location
        params = parse_qs(urlsplit(location).query)
        assert params["scope"] == ["openid"]
        assert params["code_challenge_method"] == ["S256"]
        assert params["redirect_uri"] == [f"{ORIGIN}/api/reports/auth/callback"]
        assert "nonce" in params
        assert "state" in params
        return params["state"][0], client.cookies.get(COOKIE)

    def login_owner(self, client: TestClient, code: str = "code-1") -> str:
        """Complete a full owner OIDC login and return its CSRF token."""
        state, pending_cookie = self.start_login(client, code=code)
        resp = client.get(
            "/api/reports/auth/callback",
            params={"code": code, "state": state},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers["cache-control"] == "private, no-store"
        # Session ID must rotate away from the pre-auth pending cookie.
        new_cookie = client.cookies.get(COOKIE)
        assert new_cookie and new_cookie != pending_cookie
        body = resp.json()
        assert body["authenticated"] is True
        assert body["owner"] is True
        assert body["csrf_token"]
        return str(body["csrf_token"])

    def ready_facts(self, client: TestClient, ticker: str = TICKER) -> tuple[str, str]:
        """Submit and finish a synthetic facts request, returning ``(facts_id, capability)``."""
        assert self.store is not None
        resp = client.post("/api/adhoc/requests", json={"kind": "facts", "ticker": ticker})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        facts_id, capability = data["id"], data["capability"]
        assert self.store.finish(facts_id, _demo_facts(ticker))
        return facts_id, capability


def _assert_private_headers(response) -> None:
    """Assert strict non-cacheable security headers on a report response."""
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "etag" not in {k.lower() for k in response.headers}


def test_full_oidc_login_stores_minimal_server_side_session(tmp_path):
    """OIDC login uses PKCE S256, rotates session cookie and drops provider tokens."""
    harness = Harness(tmp_path)
    client = harness.client()
    csrf = harness.login_owner(client)

    assert harness.access is not None
    # Server-side session holds minimal claims only (no tokens, no email).
    cookie_val = client.cookies.get(COOKIE)
    assert cookie_val is not None
    record, should_clear = harness.access.sessions.get_session(cookie_val)
    assert record is not None and not should_clear
    assert set(record.claims) <= {"is_logged_in", "iss", "sub", "aud", "iat", "exp", "azp"}
    assert record.expires_at == FIXED_NOW + timedelta(seconds=3600)
    assert record.csrf_token == csrf
    # Raw cookie ID is never stored as a dictionary key.
    assert cookie_val not in harness.access.sessions._records

    status = client.get("/api/reports/auth/session")
    assert status.status_code == 200
    _assert_private_headers(status)
    assert status.json()["authenticated"] is True
    assert status.json()["owner"] is True
    assert status.json()["csrf_token"] == csrf


@pytest.mark.parametrize(
    ("case", "expected_status"),
    [
        ("replay", 401),
        ("missing_state", 401),
        ("duplicate_state", 401),
        ("missing_code", 401),
        ("duplicate_code", 401),
        ("wrong_state", 401),
        ("missing_cookie", 401),
        ("expired_state", 401),
        ("provider_error", 401),
        ("leaked_id_token", 401),
        ("leaked_access_token", 401),
        ("wrong_nonce", 401),
        ("wrong_issuer", 401),
        ("wrong_audience", 401),
        ("wrong_azp", 401),
        ("expired_exp", 401),
        ("future_iat", 401),
        ("missing_id_token", 401),
        ("bad_signature", 401),
        ("metadata_issuer_mismatch", 401),
        ("metadata_unsafe_alg", 401),
        ("metadata_http_endpoint", 401),
        ("non_owner_subject", 403),
    ],
)
def test_callback_rejects_invalid_or_replayed_exchanges(tmp_path, case, expected_status):
    """Every malformed, replayed, expired, unsigned or foreign callback creates no session."""
    harness = Harness(tmp_path)
    client = harness.client()
    state, pending_cookie = harness.start_login(client, code="cb-code")
    params: dict[str, object] = {"code": "cb-code", "state": state}

    if case == "replay":
        first = client.get("/api/reports/auth/callback", params=params)
        assert first.status_code == 200
        # Replay the exact pre-auth cookie and callback query.
        client.cookies.set(COOKIE, pending_cookie)
    elif case == "missing_state":
        params.pop("state")
    elif case == "duplicate_state":
        params["state"] = [state, state]
    elif case == "missing_code":
        params.pop("code")
    elif case == "duplicate_code":
        params["code"] = ["cb-code", "cb-code"]
    elif case == "wrong_state":
        params["state"] = "wrong-state"
    elif case == "missing_cookie":
        client.cookies.clear()
    elif case == "expired_state":
        harness.now += ra.OIDC_STATE_TTL
    elif case == "provider_error":
        params = {"error": "access_denied", "error_description": "secret-provider-leak"}
    elif case == "leaked_id_token":
        params["id_token"] = "should-not-be-here"
    elif case == "leaked_access_token":
        params["access_token"] = "should-not-be-here"
    elif case == "wrong_nonce":
        harness.idp.claim_overrides = {"nonce": "other-nonce"}
    elif case == "wrong_issuer":
        harness.idp.claim_overrides = {"iss": "https://other.example.invalid"}
    elif case == "wrong_audience":
        harness.idp.claim_overrides = {"aud": "other-client-id"}
    elif case == "wrong_azp":
        harness.idp.claim_overrides = {"aud": [CLIENT_ID, "other"], "azp": "other"}
    elif case == "expired_exp":
        harness.idp.claim_overrides = {"exp": int(FIXED_NOW.timestamp())}
    elif case == "future_iat":
        harness.idp.claim_overrides = {"iat": int(FIXED_NOW.timestamp()) + 1}
    elif case == "missing_id_token":
        harness.idp.omit_id_token = True
    elif case == "bad_signature":
        harness.idp.signing_key = _ATTACKER_KEY
    elif case == "metadata_issuer_mismatch":
        harness.idp.metadata_overrides = {"issuer": "https://evil.example.invalid"}
        assert harness.access is not None
        harness.access._oauth_client_obj = None
    elif case == "metadata_unsafe_alg":
        harness.idp.metadata_overrides = {"id_token_signing_alg_values_supported": ["none", "HS256"]}
        assert harness.access is not None
        harness.access._oauth_client_obj = None
    elif case == "metadata_http_endpoint":
        harness.idp.metadata_overrides = {"jwks_uri": "http://idp.example.invalid/jwks"}
        assert harness.access is not None
        harness.access._oauth_client_obj = None
    elif case == "non_owner_subject":
        harness.idp.subject = OTHER_SUB

    resp = client.get("/api/reports/auth/callback", params=params)
    assert resp.status_code == expected_status, resp.text
    _assert_private_headers(resp)
    assert "secret-provider-leak" not in resp.text
    assert "access_token" not in resp.text
    assert harness.access is not None
    if case == "missing_cookie":
        # A cookie-less caller must not mint an auth session or evict the victim's pending state.
        assert not any(
            isinstance(rec, ra._AuthSession)
            for rec in harness.access.sessions._records.values()
        )
    elif case != "replay":
        assert harness.access.sessions._records == {}


def test_login_refuses_unsafe_metadata_and_replaces_existing_session(tmp_path):
    """Login validates discovery metadata and rotates any previous session cookie."""
    harness = Harness(tmp_path)
    client = harness.client()
    old_csrf = harness.login_owner(client, code="first")
    old_cookie = client.cookies.get(COOKIE)
    assert old_cookie

    _state, pending_cookie = harness.start_login(client, code="second")
    assert pending_cookie != old_cookie
    # Old authenticated session was invalidated on login restart.
    assert harness.access is not None
    assert harness.access.sessions.get_session(old_cookie) == (None, False)
    assert client.post(
        "/api/reports/decisions",
        headers={"Origin": ORIGIN, CSRF: old_csrf, "Cookie": f"{COOKIE}={old_cookie}"},
    ).status_code == 401

    bad = Harness(tmp_path / "bad")
    bad.idp.metadata_overrides = {"issuer": "https://evil.example.invalid"}
    bad_client = bad.client()
    resp = bad_client.get("/api/reports/auth/login", follow_redirects=False)
    assert resp.status_code == 503
    _assert_private_headers(resp)
    # A transient bad discovery payload must not poison the cached metadata until restart.
    bad.idp.metadata_overrides = {}
    recovered = bad_client.get("/api/reports/auth/login", follow_redirects=False)
    assert recovered.status_code == 302
    _assert_private_headers(recovered)


@pytest.mark.parametrize("address", [TAILNET, "100.64.0.0", "100.127.255.255", "127.0.0.1"])
def test_private_device_reads_without_login_even_with_worker_and_oidc_off(tmp_path, address):
    """AC1: private reads need no login, OIDC config, writer switch or ad-hoc worker."""
    harness = Harness(
        tmp_path,
        with_oidc=False,
        writer_enabled=False,
        with_adhoc=False,
        allowed_hosts=frozenset({HOST}),
    )
    client = harness.client(address=address)

    for path in (
        "/api/reports",
        "/api/reports/rep-1",
        "/api/reports/rep-1/history",
        "/api/reports/rep-1/pdf",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, (path, resp.text)
        _assert_private_headers(resp)

    assert harness.lookups == ["list", "detail:rep-1", "history:rep-1", "pdf:rep-1"]
    # Missing owner config disables writes and import preview without weakening reads.
    for path in (
        "/api/reports/imports/preview",
        "/api/reports/imports",
        "/api/reports/sync",
        "/api/reports",
        "/api/reports/decisions",
    ):
        resp = client.post(path, headers={"Origin": ORIGIN})
        assert resp.status_code == 503
        _assert_private_headers(resp)
    assert harness.mutations == []


@pytest.mark.parametrize(
    ("address", "headers"),
    [
        ("203.0.113.5", {}),
        ("192.168.1.5", {}),
        ("100.63.255.255", {}),
        ("100.128.0.0", {}),
        ("127.0.0.2", {}),
        ("::1", {}),
        ("testclient", {}),
        (TAILNET, {"Forwarded": "for=100.101.1.2"}),
        (TAILNET, {"X-Forwarded-For": "100.101.1.2"}),
        (TAILNET, {"X-Real-IP": "100.101.1.2"}),
        (TAILNET, {"X-Forwarded-Host": HOST}),
        (TAILNET, {"X-Forwarded-Proto": "https"}),
        (TAILNET, {"X-Original-Forwarded-For": "100.101.1.2"}),
        (TAILNET, {"CF-Connecting-IP": "100.101.1.2"}),
        (TAILNET, {"True-Client-IP": "100.101.1.2"}),
        (TAILNET, {"Via": "1.1 proxy"}),
        (TAILNET, {"Host": "evil.example"}),
        (TAILNET, {"Host": f"{HOST}.evil.example"}),
        (TAILNET, {"Host": f"{HOST}:8443"}),
    ],
)
def test_public_forwarded_or_untrusted_host_fails_before_lookup(tmp_path, address, headers):
    """AC1: network and Host boundary block reads and writes even with a valid owner session."""
    harness = Harness(tmp_path)
    owner_client = harness.client()
    csrf = harness.login_owner(owner_client)
    cookie = owner_client.cookies.get(COOKIE)
    assert cookie

    # Send direct valid owner cookie + CSRF + Origin alongside the untrusted peer/header.
    bad_client = harness.client(address=address)
    merged = {"Origin": ORIGIN, CSRF: csrf, "Cookie": f"{COOKIE}={cookie}", **headers}
    for method, path in (
        ("GET", "/api/reports"),
        ("GET", "/api/reports/rep-1/pdf"),
        ("POST", "/api/reports/imports/preview"),
        ("POST", "/api/reports"),
    ):
        resp = bad_client.request(method, path, headers=merged)
        assert resp.status_code == 403, (method, path, address, headers, resp.status_code)
        _assert_private_headers(resp)

    assert harness.lookups == []
    assert harness.mutations == []


def test_duplicate_host_header_missing_client_and_unhandled_500(tmp_path):
    """Duplicate Host headers and missing client fail 403; 500s stay private no-store."""
    harness = Harness(tmp_path)
    client = harness.client()
    resp = client.get("/api/reports/boom")
    assert resp.status_code == 500
    _assert_private_headers(resp)
    assert "secret-internal-traceback-value" not in resp.text

    # Raw ASGI check for duplicate Host and client=None.
    import asyncio

    async def call_guard(headers, client_addr):
        messages = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(msg):
            messages.append(msg)

        guard = ra.ReportBoundaryGuard(
            harness.app, harness.access.config.effective_allowed_hosts,
        )
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/reports",
            "headers": headers,
            "client": client_addr,
        }
        await guard(scope, receive, send)
        return messages[0]["status"]

    assert asyncio.run(call_guard([(b"host", HOST.encode()), (b"host", HOST.encode())], (TAILNET, 5000))) == 403
    assert asyncio.run(call_guard([(b"host", HOST.encode())], None)) == 403
    assert harness.lookups == []


def test_spoofed_identity_headers_and_adhoc_capability_cannot_authorize_writes(tmp_path):
    """AC1: private IP, forged headers and ad-hoc capability alone are insufficient."""
    harness = Harness(tmp_path)
    client = harness.client()
    _facts_id, capability = harness.ready_facts(client)

    spoofed = {
        "Origin": ORIGIN,
        ADHOC_HEADER: capability,
        "X-User": OWNER_SUB,
        "X-Auth-User": OWNER_SUB,
        "X-Forwarded-User": OWNER_SUB,
        "X-Remote-User": OWNER_SUB,
        "X-Owner": OWNER_SUB,
        "X-Owner-Id": OWNER_SUB,
        "X-Email": "owner@example.invalid",
        "Authorization": f"Bearer {OWNER_SUB}",
    }
    for path in (
        "/api/reports/imports/preview",
        "/api/reports/imports",
        "/api/reports/sync",
        "/api/reports",
        "/api/reports/decisions",
    ):
        resp = client.post(path, headers=spoofed)
        assert resp.status_code == 401, (path, resp.status_code)
        _assert_private_headers(resp)
    assert harness.mutations == []


def test_guard_ordering_and_independent_writer_switch(tmp_path):
    """Preview needs owner only; mutations also need CSRF/Origin before writer switch."""
    harness = Harness(tmp_path, writer_enabled=False)
    client = harness.client()
    csrf = harness.login_owner(client)

    # Bad CSRF gets 403 even when writer_enabled is False (never leaks writer state).
    bad_csrf = client.post(
        "/api/reports/sync", headers={"Origin": ORIGIN, CSRF: "wrong-csrf"},
    )
    assert bad_csrf.status_code == 403
    _assert_private_headers(bad_csrf)

    # Import preview succeeds without writer_enabled.
    preview = client.post(
        "/api/reports/imports/preview", headers={"Origin": ORIGIN, CSRF: csrf},
    )
    assert preview.status_code == 200
    assert harness.mutations == ["import_preview"]

    # Mutations fail closed with 503 while writer switch is off.
    for path in ("/api/reports/imports", "/api/reports/sync", "/api/reports", "/api/reports/decisions"):
        denied = client.post(path, headers={"Origin": ORIGIN, CSRF: csrf})
        assert denied.status_code == 503
        _assert_private_headers(denied)
    assert harness.mutations == ["import_preview"]


def test_expired_non_owner_and_logged_out_sessions_retain_private_reads_only(tmp_path):
    """AC3: expired, non-owner and signed-out sessions lose writes but keep private reads."""
    harness = Harness(tmp_path)
    client = harness.client()
    csrf = harness.login_owner(client)

    # Cross-origin or missing-CSRF logout cannot kill the owner session.
    assert client.post("/api/reports/auth/logout", headers={"Origin": "https://evil.example", CSRF: csrf}).status_code == 403
    assert client.post("/api/reports/auth/logout", headers={"Origin": ORIGIN}).status_code == 403
    assert client.post("/api/reports/decisions", headers={"Origin": ORIGIN, CSRF: csrf}).status_code == 200

    # Logout invalidates server-side session immediately; cookie replay fails.
    old_cookie = client.cookies.get(COOKIE)
    assert old_cookie
    logout = client.post("/api/reports/auth/logout", headers={"Origin": ORIGIN, CSRF: csrf})
    assert logout.status_code == 200
    _assert_private_headers(logout)
    assert logout.json() == {"authenticated": False}
    assert client.post(
        "/api/reports/decisions",
        headers={"Origin": ORIGIN, CSRF: csrf, "Cookie": f"{COOKIE}={old_cookie}"},
    ).status_code == 401
    assert client.get("/api/reports").status_code == 200

    # Expiry drops writes while keeping private reads.
    csrf2 = harness.login_owner(client, code="code-2")
    harness.now += timedelta(seconds=3600)
    expired = client.post("/api/reports/decisions", headers={"Origin": ORIGIN, CSRF: csrf2})
    assert expired.status_code == 401
    _assert_private_headers(expired)
    assert client.get("/api/reports").status_code == 200
    assert client.get("/api/reports/auth/session").json()["authenticated"] is False

    # Seeded non-owner session loses writes (403) while keeping private reads (200).
    assert harness.access is not None
    now_ts = int(harness.now.timestamp())
    other_sid, other_rec = harness.access.sessions.create_session({
        "iss": ISSUER, "sub": OTHER_SUB, "aud": CLIENT_ID, "iat": now_ts - 5, "exp": now_ts + 300,
    })
    other_resp = client.post(
        "/api/reports/decisions",
        headers={"Origin": ORIGIN, CSRF: other_rec.csrf_token, "Cookie": f"{COOKIE}={other_sid}"},
    )
    assert other_resp.status_code == 403
    _assert_private_headers(other_resp)
    assert client.get("/api/reports").status_code == 200


def test_assessment_archival_requires_owner_csrf_origin_consent_and_notice(tmp_path):
    """AC2 & AC4: archival grant binds server-side to job, owner_ref and notice version."""
    harness = Harness(tmp_path)
    client = harness.client()
    facts_id, capability = harness.ready_facts(client)
    cap_header = {ADHOC_HEADER: capability}
    payload = {
        "kind": "assessment",
        "ticker": TICKER,
        "facts_id": facts_id,
        "consent": True,
        "archival_notice": True,
    }

    # Private IP + capability alone cannot create a durable assessment.
    assert client.post("/api/adhoc/requests", json=payload, headers={**cap_header, "Origin": ORIGIN}).status_code == 401

    csrf = harness.login_owner(client)
    good_headers = {**cap_header, "Origin": ORIGIN, CSRF: csrf}

    # Missing/bad Origin or CSRF fails 403 before job creation.
    for bad_headers in (
        cap_header,
        {**cap_header, "Origin": "https://evil.example", CSRF: csrf},
        {**cap_header, "Origin": ORIGIN.replace("https://", "http://"), CSRF: csrf},
        {**cap_header, "Origin": f"{ORIGIN}:8443", CSRF: csrf},
        {**cap_header, "Origin": ORIGIN},
        {**cap_header, "Origin": ORIGIN, CSRF: "wrong"},
    ):
        assert client.post("/api/adhoc/requests", json=payload, headers=bad_headers).status_code == 403

    # Client-supplied owner_id or isin cannot grant access or enter the job.
    for extra in ({"owner_id": OWNER_SUB}, {"isin": "US0378331005"}):
        assert client.post("/api/adhoc/requests", json={**payload, **extra}, headers=good_headers).status_code == 422

    # Missing archival notice or missing model consent refuses creation.
    no_notice = client.post(
        "/api/adhoc/requests",
        json={**payload, "archival_notice": False},
        headers=good_headers,
    )
    assert (no_notice.status_code, no_notice.json()["detail"]) == (422, ARCHIVAL_NOTICE_MISSING_TEXT)
    no_consent = client.post(
        "/api/adhoc/requests",
        json={**payload, "consent": False},
        headers=good_headers,
    )
    assert (no_consent.status_code, no_consent.json()["detail"]) == (422, CONSENT_MISSING_TEXT)

    # Archival fields are forbidden on facts requests.
    facts_arch = client.post(
        "/api/adhoc/requests",
        json={"kind": "facts", "ticker": TICKER, "archive": True, "archival_notice": True},
        headers=good_headers,
    )
    assert facts_arch.status_code == 422

    # Valid owner submission binds archival grant server-side (archive defaults to True when on).
    created = client.post("/api/adhoc/requests", json=payload, headers=good_headers)
    assert created.status_code == 200, created.text
    body = created.json()
    job_id = body["id"]
    assert body["archival_requested"] is True
    assert body["archival_notice_version"] == ARCHIVAL_NOTICE_VERSION

    assert harness.store is not None
    grant_path = harness.store.root / "archival" / f"{job_id}.json"
    req_path = harness.store.root / "requests" / f"{job_id}.json"
    assert stat.S_IMODE(grant_path.stat().st_mode) == 0o600
    assert OWNER_SUB not in grant_path.read_text(encoding="utf-8")
    assert set(json.loads(req_path.read_text(encoding="utf-8"))) == {
        "id", "kind", "ticker", "requested_at", "session", "facts_id", "consent",
    }
    expected_ref = compute_owner_ref(ISSUER, OWNER_SUB)
    grant = harness.store.archival_grant(job_id, expected_owner_ref=expected_ref)
    assert grant is not None
    assert (grant.id, grant.ticker, grant.facts_id, grant.notice_version) == (
        job_id, TICKER, facts_id, ARCHIVAL_NOTICE_VERSION,
    )
    assert harness.store.archival_grant(job_id, expected_owner_ref="0" * 64) is None

    # Explicit temporary run (archive=False) does not collide with the archived pending job.
    temp = client.post(
        "/api/adhoc/requests",
        json={
            "kind": "assessment",
            "ticker": TICKER,
            "facts_id": facts_id,
            "consent": True,
            "archive": False,
        },
        headers=good_headers,
    )
    assert temp.status_code == 200
    assert temp.json()["id"] != job_id
    assert harness.store.archival_grant(temp.json()["id"]) is None

    # Existing X-Adhoc-Capability status read still works for the job.
    assert client.get(f"/api/adhoc/requests/{job_id}", headers=cap_header).status_code == 200

    # Tampering fails closed.
    raw_grant = json.loads(grant_path.read_text(encoding="utf-8"))
    grant_path.write_text(json.dumps({**raw_grant, "ticker": "OTHR"}), encoding="utf-8")
    assert harness.store.archival_grant(job_id) is None
    grant_path.write_text(json.dumps(raw_grant), encoding="utf-8")

    # 24h expiry invalidates grant and cleanup removes archival/<id>.json.
    harness.now += ADHOC_LIFETIME
    assert harness.store.archival_grant(job_id) is None
    harness.store.cleanup()
    assert not grant_path.exists()
    assert not req_path.exists()


def test_archival_file_is_rolled_back_when_request_write_fails(tmp_path, monkeypatch):
    """If writing ``requests/<id>.json`` fails, the pre-written grant is removed."""
    store = AdhocStore(tmp_path / "inputs", clock=lambda: FIXED_NOW)
    real_write = store._write
    facts_job = store.add("facts", TICKER, "a" * 64)
    store.finish(facts_job.id, _demo_facts(TICKER))

    def fail_requests(folder: str, request_id: str, body: dict) -> None:
        if folder == "requests":
            raise OSError("disk full")
        real_write(folder, request_id, body)

    monkeypatch.setattr(store, "_write", fail_requests)
    with pytest.raises(OSError, match="disk full"):
        store.add(
            "assessment",
            TICKER,
            "a" * 64,
            facts_id=facts_job.id,
            consent=True,
            archival_owner_ref=compute_owner_ref(ISSUER, OWNER_SUB),
            archival_notice_version=ARCHIVAL_NOTICE_VERSION,
        )
    archival_dir = store.root / "archival"
    assert not archival_dir.exists() or list(archival_dir.iterdir()) == []


def test_feature_off_and_demo_stay_isolated(tmp_path):
    """AC4: feature off preserves temporary flow; demo ignores operator OIDC settings."""
    off = Harness(tmp_path / "off", enabled=False)
    assert off.access is None
    client = off.client()
    assert client.get("/api/reports/auth/session").status_code == 404
    facts_id, capability = off.ready_facts(client)
    temp = client.post(
        "/api/adhoc/requests",
        json={"kind": "assessment", "ticker": TICKER, "facts_id": facts_id, "consent": True},
        headers={ADHOC_HEADER: capability},
    )
    assert temp.status_code == 200
    assert set(temp.json()) == {"id", "ticker", "capability"}
    assert client.post(
        "/api/adhoc/requests",
        json={
            "kind": "assessment", "ticker": TICKER, "facts_id": facts_id,
            "consent": True, "archive": True, "archival_notice": True,
        },
        headers={ADHOC_HEADER: capability},
    ).status_code == 503

    demo = Harness(tmp_path / "demo", enabled=True, with_oidc=True, demo=True)
    assert demo.access is None
    dclient = demo.client()
    assert dclient.get("/api/reports/auth/session").status_code == 404
    # Existing _WriteGuard still applies to demo POSTs from non-private addresses.
    foreign = demo.client(address="192.168.1.5").post("/api/adhoc/requests", json={"kind": "facts", "ticker": TICKER})
    assert (foreign.status_code, foreign.json()) == (403, {"detail": FORBIDDEN_MESSAGE})


def test_config_loading_and_bounded_session_store():
    """Missing owner config leaves private reads intact; malformed hosts fail safely."""
    assert web_main.report_access_config({}) is None

    read_only = web_main.report_access_config({
        "REPORTS_ENABLED": "1",
        "REPORTS_ALLOWED_HOSTS": "Depot.Example.TS.Net, 127.0.0.1:8505",
    })
    assert read_only is not None
    assert read_only.enabled is True
    assert read_only.writer_enabled is False
    assert read_only.oidc is None
    assert read_only.auth_issue == "owner_config_missing"
    assert read_only.effective_allowed_hosts == frozenset({"depot.example.ts.net", "127.0.0.1:8505"})

    partial = web_main.report_access_config({
        "REPORTS_ENABLED": "1",
        "REPORTS_OIDC_ISSUER": ISSUER,
        "REPORTS_OIDC_CLIENT_SECRET": "do-not-leak",
    })
    assert partial is not None and partial.oidc is None and partial.auth_issue == "owner_config_invalid"

    bad_metadata = web_main.report_access_config({
        "REPORTS_ENABLED": "1",
        "REPORTS_OIDC_ISSUER": ISSUER,
        "REPORTS_OIDC_OWNER_SUBJECT": OWNER_SUB,
        "REPORTS_OIDC_CLIENT_ID": CLIENT_ID,
        "REPORTS_OIDC_CLIENT_SECRET": CLIENT_SECRET,
        "REPORTS_OIDC_ORIGIN": ORIGIN,
        "REPORTS_OIDC_METADATA_URL": "https://other.example.invalid/.well-known/openid-configuration",
    })
    assert bad_metadata is not None and bad_metadata.oidc is None and bad_metadata.auth_issue == "owner_config_invalid"

    for bad_host in ("*", "https://depot.example.ts.net", "depot.example.ts.net:99999", "a b"):
        with pytest.raises(ConfigurationError) as exc:
            web_main.report_access_config({
                "REPORTS_ENABLED": "1",
                "REPORTS_ALLOWED_HOSTS": bad_host,
            })
        assert bad_host not in str(exc.value)

    oidc = ra.ReportOidcConfig(
        issuer=ISSUER, owner_subject=OWNER_SUB, client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET, origin=ORIGIN,
    )
    assert CLIENT_SECRET not in repr(oidc)
    assert OWNER_SUB not in repr(oidc)

    # Bounded session store never exceeds max_sessions.
    now = FIXED_NOW
    store = ra.ReportSessionStore(clock=lambda: now, max_sessions=3)
    for idx in range(6):
        store.create_pending({"idx": idx})
    assert len(store._records) == 3

    # Far-future finite exp clamps to SESSION_MAX_AGE; non-finite or non-positive exp fails closed.
    base_claims = {"iss": ISSUER, "sub": OWNER_SUB, "aud": CLIENT_ID, "iat": int(now.timestamp()) - 1}
    _sid, capped = store.create_session({**base_claims, "exp": 1e20})
    assert capped.expires_at == now + ra.SESSION_MAX_AGE
    for bad_exp in (float("nan"), float("inf"), float("-inf"), 0, -100, True):
        with pytest.raises(ValueError):
            store.create_session({**base_claims, "exp": bad_exp})


def test_server_import_leaves_oidc_libraries_out():
    """Normal dashboard startup does not import Authlib or httpx."""
    code = (
        "import sys, portfolio_dashboard.web.server\n"
        "loaded = [m for m in ('authlib', 'httpx', 'streamlit', 'yfinance', 'google.oauth2') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
