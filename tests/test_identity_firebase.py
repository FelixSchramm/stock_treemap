"""Offline Firebase SDK contract tests with synthetic tokens and claims."""

import logging
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from google.auth.exceptions import DefaultCredentialsError

from portfolio_dashboard.identity.config import (
    BrowserProductSettings,
    HostedProductSettings,
)
from portfolio_dashboard.identity.firebase import FirebaseSessions
from portfolio_dashboard.identity.session import SessionOperations, VerifiedIdentity

_NOW = 1_800_000_000
_ID_TOKEN = "synthetic.firebase.id-token"
_COOKIE = "synthetic.firebase.session-cookie"
_PROJECT = "test-tree-project"
_ID_ISSUER = f"https://securetoken.google.com/{_PROJECT}"
_SESSION_ISSUER = f"https://session.firebase.google.com/{_PROJECT}"


def _product(product_key="test-tree", project=_PROJECT):
    """Return settings for a synthetic hosted product."""
    return HostedProductSettings(
        BrowserProductSettings(product_key, project, "Test", "test-logo", "test-theme"),
        f"https://{product_key}.example.test",
    )


def _claims(issuer):
    """Return fresh synthetic claims of the requested token kind."""
    return {
        "iss": issuer,
        "aud": _PROJECT,
        "sub": "synthetic-subject",
        "email_verified": True,
        "firebase": {"sign_in_provider": "google.com"},
        "auth_time": _NOW - 60,
        "exp": _NOW + 3600,
    }


@pytest.fixture
def sdk(monkeypatch):
    """Inject faithful SDK entry points without importing Firebase or using ADC."""
    monkeypatch.delenv("FIREBASE_AUTH_EMULATOR_HOST", raising=False)
    apps = {}

    def get_app(name):
        """Match the SDK's missing named app behavior."""
        if name not in apps:
            raise ValueError("synthetic missing app")
        return apps[name]

    def initialize_app(*, options, name):
        """Register an app scoped to the requested project."""
        app = SimpleNamespace(project_id=options["projectId"])
        apps[name] = app
        return app

    admin = ModuleType("firebase_admin")
    auth = ModuleType("firebase_admin.auth")
    admin.get_app = Mock(side_effect=get_app)
    admin.initialize_app = Mock(side_effect=initialize_app)
    admin.auth = auth
    auth.verify_id_token = Mock(return_value=_claims(_ID_ISSUER))
    auth.create_session_cookie = Mock(return_value=_COOKIE)
    auth.verify_session_cookie = Mock(return_value=_claims(_SESSION_ISSUER))
    return SimpleNamespace(admin=admin, auth=auth, load=Mock(return_value=(admin, auth)))


@pytest.fixture
def sessions(sdk):
    """Use a frozen clock and make the adapter available through its protocol."""
    sessions: SessionOperations = FirebaseSessions(_product(), clock=lambda: _NOW, load_sdk=sdk.load)
    return sessions


@pytest.mark.parametrize(("method", "minted"), [("google.com", _COOKIE), ("password", _COOKIE.encode())])
def test_exchange_and_verify_session(sdk, sessions, method, minted):
    """Exchange either supported sign-in method and authenticate the same principal."""
    sdk.load.assert_not_called()
    sdk.auth.verify_id_token.return_value["firebase"]["sign_in_provider"] = method
    sdk.auth.verify_session_cookie.return_value["firebase"]["sign_in_provider"] = method
    sdk.auth.create_session_cookie.return_value = minted

    assert sessions.create_session(_ID_TOKEN) == _COOKIE
    name = f"app-auth:{_PROJECT}"
    sdk.admin.initialize_app.assert_called_once_with(options={"projectId": _PROJECT}, name=name)
    app = sdk.admin.get_app.side_effect(name)
    sdk.auth.verify_id_token.assert_called_once_with(_ID_TOKEN, check_revoked=True, app=app)
    sdk.auth.create_session_cookie.assert_called_once_with(
        _ID_TOKEN, expires_in=timedelta(hours=8), app=app,
    )
    sdk.auth.verify_session_cookie.assert_not_called()

    principal = sessions.verify_session(_COOKIE)
    assert principal == VerifiedIdentity(_ID_ISSUER, "synthetic-subject", "test-tree", True)
    assert "synthetic-subject" not in repr(principal)
    sdk.auth.verify_session_cookie.assert_called_once_with(_COOKIE, check_revoked=True, app=app)
    assert sdk.auth.verify_id_token.call_count == sdk.admin.initialize_app.call_count == 1


@pytest.mark.parametrize("age", [0, 300])
def test_exchange_includes_freshness_endpoints(sdk, sessions, age):
    """Accept current sign-in time and exactly five minutes of elapsed time."""
    sdk.auth.verify_id_token.return_value["auth_time"] = _NOW - age
    assert sessions.create_session(_ID_TOKEN) == _COOKIE


def test_custom_lifetime_and_exchange_window(sdk):
    """Apply both configurable durations and restrict freshness to the exchange."""
    lifetime = timedelta(hours=2)
    sessions = FirebaseSessions(
        _product(), session_lifetime=lifetime, exchange_window=timedelta(seconds=30),
        clock=lambda: _NOW, load_sdk=sdk.load,
    )
    assert sessions.create_session(_ID_TOKEN) is None
    sdk.auth.create_session_cookie.assert_not_called()
    assert sessions.verify_session(_COOKIE) is not None
    sdk.auth.verify_id_token.return_value["auth_time"] = _NOW - 30
    assert sessions.create_session(_ID_TOKEN) == _COOKIE
    assert sdk.auth.create_session_cookie.call_args.kwargs["expires_in"] == lifetime


@pytest.mark.parametrize("durations", [
    {"session_lifetime": timedelta(minutes=4)},
    {"session_lifetime": timedelta(weeks=2, seconds=1)},
    {"exchange_window": timedelta(0)},
])
def test_invalid_durations(sdk, durations):
    """Reject invalid timing policies before loading the SDK."""
    with pytest.raises(ValueError):
        FirebaseSessions(_product(), load_sdk=sdk.load, **durations)
    sdk.load.assert_not_called()


@pytest.mark.parametrize("patch", [
    {"iss": "https://wrong.example.test"},
    {"aud": "test-book-project"},
    {"sub": ""},
    {"sub": 123},
    {"sub": "x" * 129},
    {"email_verified": "true"},
    {"firebase": None},
    {"firebase": {}},
    {"firebase": {"sign_in_provider": "anonymous"}},
    {"auth_time": _NOW + 1},
    {"auth_time": True},
    {"auth_time": 0},
    {"exp": _NOW},
    {"exp": str(_NOW + 3600)},
])
def test_invalid_claims_fail_closed(sdk, sessions, patch):
    """Reject malformed or unacceptable verified claims for either token kind."""
    sdk.auth.verify_id_token.return_value.update(patch)
    sdk.auth.verify_session_cookie.return_value.update(patch)
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.auth.create_session_cookie.assert_not_called()


@pytest.mark.parametrize("patch", [{"auth_time": _NOW - 301}, {"email_verified": False}])
def test_exchange_requires_recent_sign_in_and_verified_email(sdk, sessions, patch):
    """Deny exchange when freshness or verified-email requirements fail."""
    sdk.auth.verify_id_token.return_value.update(patch)
    assert sessions.create_session(_ID_TOKEN) is None
    sdk.auth.create_session_cookie.assert_not_called()


def test_session_principal_preserves_email_verification_state(sdk, sessions):
    """Pass verification state to the host without granting permissions."""
    sdk.auth.verify_session_cookie.return_value["email_verified"] = False
    assert sessions.verify_session(_COOKIE) == VerifiedIdentity(
        _ID_ISSUER, "synthetic-subject", "test-tree", False,
    )


@pytest.mark.parametrize(("claim", "text"), [
    ("Synthetic Name", "Synthetic Name"), (" pad\u202e\x00ded\n ", "padded"), ("\ud800x", "x"),
    ("n" * 400, "n" * 320), (None, ""), (42, ""), (["a"], ""),
])
def test_profile_claims_are_bounded_text_and_never_identify(sdk, sessions, claim, text):
    """#601: name and address are display text the account holder controls."""
    sdk.auth.verify_session_cookie.return_value.update(name=claim, email=claim)
    principal = sessions.verify_session(_COOKIE)
    assert (principal.name, principal.email) == (text, text)
    assert principal == VerifiedIdentity(principal.issuer, principal.subject, principal.product_key, True)
    assert not text or text not in repr(principal)


def test_token_kinds_cannot_be_substituted(sdk, sessions):
    """Reject the other token kind even if a verifier returned its claims."""
    sdk.auth.verify_id_token.return_value = _claims(_SESSION_ISSUER)
    sdk.auth.verify_session_cookie.return_value = _claims(_ID_ISSUER)
    assert sessions.create_session(_COOKIE) is None
    assert sessions.verify_session(_ID_TOKEN) is None
    sdk.auth.create_session_cookie.assert_not_called()


def test_other_product_rejects_session_and_selects_own_app(sdk, sessions):
    """Use distinct Firebase projects for two products with the same account subject."""
    assert sessions.create_session(_ID_TOKEN) == _COOKIE
    assert sessions.verify_session(_COOKIE) is not None
    other_project = "test-book-project"
    other = FirebaseSessions(_product("test-book", other_project), clock=lambda: _NOW, load_sdk=sdk.load)
    assert other.verify_session(_COOKIE) is None
    sdk.admin.initialize_app.assert_called_with(
        options={"projectId": other_project}, name=f"app-auth:{other_project}",
    )
    assert sdk.auth.verify_session_cookie.call_args.kwargs["app"].project_id == other_project


def test_registered_app_with_wrong_project_is_rejected(sdk, sessions):
    """Refuse a mismatched app even if the SDK returns it under the expected name."""
    sdk.admin.get_app.side_effect = None
    sdk.admin.get_app.return_value = SimpleNamespace(project_id="test-book-project")
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.auth.verify_id_token.assert_not_called()
    sdk.auth.verify_session_cookie.assert_not_called()
    sdk.admin.initialize_app.assert_not_called()


@pytest.mark.parametrize("reason", ["disabled", "revoked", "expired", "SDK unavailable"])
def test_sdk_verification_failures_hide_payloads(sdk, sessions, reason, caplog, capsys):
    """Translate provider errors for both verifiers without leaking their contents."""
    caplog.set_level(logging.DEBUG)
    error = RuntimeError(f"{reason}: {_ID_TOKEN} {_COOKIE} synthetic-subject")
    sdk.auth.verify_id_token.side_effect = error
    sdk.auth.verify_session_cookie.side_effect = error
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.auth.create_session_cookie.assert_not_called()
    assert not caplog.records
    assert capsys.readouterr() == ("", "")


def test_missing_adc_fails_closed(sdk, sessions, caplog, capsys):
    """Reject SDK credential discovery failures without exposing provider details."""
    sdk.admin.initialize_app.side_effect = DefaultCredentialsError("synthetic-credential-details")
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.auth.verify_id_token.assert_not_called()
    sdk.auth.verify_session_cookie.assert_not_called()
    assert not caplog.records
    assert capsys.readouterr() == ("", "")


def test_mint_outage_fails_closed(sdk, sessions, caplog, capsys):
    """Return no session when the SDK fails after successful token verification."""
    sdk.auth.create_session_cookie.side_effect = RuntimeError(f"synthetic failure: {_ID_TOKEN}")
    assert sessions.create_session(_ID_TOKEN) is None
    assert not caplog.records
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("value", [None, "", "not-a-token", "one.two.three\r\n", b"one.two.three"])
def test_malformed_input_never_reaches_sdk(sdk, sessions, value):
    """Filter malformed token strings before an SDK lookup or provider call."""
    assert sessions.create_session(value) is None
    assert sessions.verify_session(value) is None
    sdk.load.assert_not_called()


def test_non_mapping_verifier_response(sdk, sessions):
    """Reject malformed SDK verification results before relying on any claims."""
    sdk.auth.verify_id_token.return_value = None
    sdk.auth.verify_session_cookie.return_value = None
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.auth.create_session_cookie.assert_not_called()


@pytest.mark.parametrize("value", [None, "", "not-a-cookie", "one.two.three\r\n", b"\xff"])
def test_invalid_mint_response(sdk, sessions, value):
    """A malformed response from the minting SDK cannot become a session cookie."""
    sdk.auth.create_session_cookie.return_value = value
    assert sessions.create_session(_ID_TOKEN) is None


def test_emulator_is_rejected(monkeypatch, sdk, sessions):
    """Hosted sessions never opt into emulator token verification."""
    monkeypatch.setenv("FIREBASE_AUTH_EMULATOR_HOST", "auth.example.test:9099")
    assert sessions.create_session(_ID_TOKEN) is None
    assert sessions.verify_session(_COOKIE) is None
    sdk.load.assert_not_called()


def test_import_and_construction_without_sdk():
    """Importing or constructing the adapter needs no dependencies or provider calls."""
    src = Path(__file__).resolve().parents[1] / "src"
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from portfolio_dashboard.identity.config import BrowserProductSettings, HostedProductSettings
from portfolio_dashboard.identity.firebase import FirebaseSessions
product = HostedProductSettings(
    BrowserProductSettings("test-tree", "test-tree-project", "Test", "logo", "theme"),
    "https://test-tree.example.test",
)
sessions = FirebaseSessions(product)
assert not any(name.startswith("firebase_admin") for name in sys.modules)
assert sessions.create_session("synthetic.firebase.id-token") is None
assert sessions.verify_session("synthetic.firebase.session-cookie") is None
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", script, str(src)], check=True)


def test_demo_and_public_landing_use_no_firebase(sdk, monkeypatch):
    """Exercise the existing FastAPI entry point with only synthetic data and a spy SDK."""
    monkeypatch.setitem(sys.modules, "firebase_admin", sdk.admin)
    monkeypatch.setitem(sys.modules, "firebase_admin.auth", sdk.auth)
    from fastapi.testclient import TestClient

    from portfolio_dashboard.snapshot_source import SnapshotSource
    from portfolio_dashboard.web.server import create_app

    with TestClient(create_app(SnapshotSource.from_demo())) as demo:
        assert demo.get("/").status_code == 200
        assert demo.get("/api/status").status_code == 200

    reader = Mock(side_effect=AssertionError("The public landing page does not load snapshots"))
    with TestClient(create_app(SnapshotSource("dir", reader, reader))) as public:
        assert public.get("/").status_code == 200
    reader.assert_not_called()
    sdk.admin.get_app.assert_not_called()
    sdk.admin.initialize_app.assert_not_called()
    sdk.auth.verify_id_token.assert_not_called()
    sdk.auth.create_session_cookie.assert_not_called()
    sdk.auth.verify_session_cookie.assert_not_called()
