"""Offline tests of the reusable product and session boundary."""

import subprocess
import sys
from dataclasses import asdict, fields
from pathlib import Path

import pytest

from portfolio_dashboard.identity.config import (
    HostedProductSettings,
    IdentityConfig,
    IdentityConfigError,
    ProductMode,
    parse_identity_config,
)
from portfolio_dashboard.identity.session import SessionOperations, VerifiedIdentity

_TREE_SETTINGS = {
    "APP_AUTH_MODE": "hosted",
    "APP_AUTH_PRODUCT_KEY": "test-tree",
    "APP_AUTH_PROVIDER_PROJECT": "test-tree-project",
    "APP_AUTH_ORIGIN": "https://tree.example.test",
    "APP_AUTH_DISPLAY_NAME": "Test Tree",
    "APP_AUTH_LOGO": "tree-mark",
    "APP_AUTH_THEME": "spruce",
}
_BOOK_SETTINGS = {
    "APP_AUTH_MODE": "hosted",
    "APP_AUTH_PRODUCT_KEY": "test-book",
    "APP_AUTH_PROVIDER_PROJECT": "test-book-project",
    "APP_AUTH_ORIGIN": "https://book.example.test:8443",
    "APP_AUTH_DISPLAY_NAME": "Test Book",
    "APP_AUTH_LOGO": "book-mark",
    "APP_AUTH_THEME": "indigo",
}


def _hosted(values: dict[str, str]) -> HostedProductSettings:
    """Parse a hosted fixture and return its product."""
    config = parse_identity_config(values)
    assert config is not None
    assert config.mode is ProductMode.HOSTED
    assert config.product is not None
    return config.product


class _FakeSessions:
    """Recognize only synthetic credentials for one product and project."""

    def __init__(self, product: HostedProductSettings) -> None:
        """Bind the double to the configured product and project."""
        self.product_key = product.browser.product_key
        self.project = product.browser.provider_project
        self.email_verified = True
        self.session = f"synthetic-session:{self.product_key}:{self.project}"

    def create_session(self, id_token: str, /) -> str | None:
        """Accept only the fixture token and verified test email."""
        if self.email_verified and id_token == f"synthetic-token:{self.project}":
            return self.session
        return None

    def verify_session(self, session_value: str, /) -> VerifiedIdentity | None:
        """Return the synthetic identity for this product's session."""
        if session_value != self.session:
            return None
        return VerifiedIdentity(
            issuer=f"https://issuer.example.test/{self.project}",
            subject="synthetic-subject",
            product_key=self.product_key,
            email_verified=self.email_verified,
        )


def test_hosted_products_have_an_explicit_browser_allowlist():
    """Two configurations expose distinct branding with only the allowed fields."""
    server_only = {
        "HOST_PROVIDER_CREDENTIAL": "synthetic-credential",
        "HOST_OWNER_ISSUER": "https://issuer.example.test",
        "HOST_OWNER_SUBJECT": "synthetic-owner",
    }
    tree = _hosted(_TREE_SETTINGS | server_only)
    book = _hosted(_BOOK_SETTINGS | {
        "APP_AUTH_FIREBASE_API_KEY": "synthetic-public-key",
        "APP_AUTH_INTRO": "Synthetische Bibliothek",
        "APP_AUTH_SIGN_IN_LABEL": "Bibliothek öffnen",
        "APP_AUTH_EMPTY_AREA_TEXT": "Noch keine Bücher zugeordnet.",
    })
    assert asdict(tree.browser) == {
        "product_key": "test-tree",
        "provider_project": "test-tree-project",
        "display_name": "Test Tree",
        "logo": "tree-mark",
        "theme": "spruce",
        "provider_api_key": "",
        "intro": "",
        "sign_in_label": "",
        "empty_area_text": "",
    }
    assert asdict(book.browser) == {
        "product_key": "test-book",
        "provider_project": "test-book-project",
        "display_name": "Test Book",
        "logo": "book-mark",
        "theme": "indigo",
        "provider_api_key": "synthetic-public-key",
        "intro": "Synthetische Bibliothek",
        "sign_in_label": "Bibliothek öffnen",
        "empty_area_text": "Noch keine Bücher zugeordnet.",
    }
    assert tree.origin == "https://tree.example.test"
    assert book.origin == "https://book.example.test:8443"
    assert tree.session_cookie_name == "__Host-test-tree-session"
    assert book.session_cookie_name == "__Host-test-book-session"


def test_opt_out_and_explicit_private():
    """An unconfigured feature and an explicit private mode stay distinguishable."""
    assert parse_identity_config({}) is None
    assert parse_identity_config({"APP_AUTH_MODE": "private"}) == IdentityConfig(ProductMode.PRIVATE)


@pytest.mark.parametrize("values", ({}, {"APP_AUTH_PROVIDER_PROJECT": "synthetic-project"}))
def test_demo_discards_hosted_settings(values):
    """Demo works offline even when unrelated hosted settings are present."""
    config = parse_identity_config(values | {"APP_AUTH_MODE": "demo"})
    assert config == IdentityConfig(ProductMode.DEMO)


@pytest.mark.parametrize("mode", ("preview", ""))
def test_unknown_mode_is_rejected_without_echoing_its_value(mode):
    """A typo or an explicit blank cannot enable private mode."""
    with pytest.raises(IdentityConfigError, match=r"ungültig \(APP_AUTH_MODE\)\.$"):
        parse_identity_config(_TREE_SETTINGS | {"APP_AUTH_MODE": mode})


@pytest.mark.parametrize("mode", (None, "private"))
def test_hosted_settings_conflict_with_opt_out_or_private_mode(mode):
    """A supplied product requires an explicit hosted mode."""
    values = dict(_TREE_SETTINGS)
    del values["APP_AUTH_MODE"]
    if mode is not None:
        values["APP_AUTH_MODE"] = mode
    with pytest.raises(IdentityConfigError, match="erfordern hosted"):
        parse_identity_config(values)


@pytest.mark.parametrize("key", tuple(key for key in _TREE_SETTINGS if key != "APP_AUTH_MODE"))
def test_hosted_requires_all_product_settings(key):
    """Incomplete hosted configuration cannot select another mode."""
    values = dict(_TREE_SETTINGS)
    del values[key]
    with pytest.raises(IdentityConfigError, match=key):
        parse_identity_config(values)


@pytest.mark.parametrize("key", (" ", "tree/session", "Tree", "tree\n"))
def test_invalid_product_key_is_rejected(key):
    """The public key can safely form part of a cookie name."""
    with pytest.raises(IdentityConfigError, match="APP_AUTH_PRODUCT_KEY"):
        parse_identity_config(_TREE_SETTINGS | {"APP_AUTH_PRODUCT_KEY": key})


@pytest.mark.parametrize("origin", (
    "http://tree.example.test",
    "https://tree.example.test/sign-in",
    "https://tree.example.test?",
    "https://tree.example.test#",
    "https://synthetic-user:synthetic-secret@tree.example.test",
    "https://tree.example.test\\@other.example.test",
    "https://tree.example.test:443",
    "https://tree.example.test:0",
    "https://tree.example.test:65536",
    "https://*.example.test",
    "https://192.0.2.1",
    "https://0x7f000001",
    "https://[2001:db8::1]",
    "https://[::ffff:192.0.2.1]",
    f"https://{'a.' * 126}ab",
))
def test_invalid_origins_are_rejected_without_echoing_values(origin):
    """The setting must exactly match a browser HTTPS origin."""
    with pytest.raises(IdentityConfigError, match=r"ungültig \(APP_AUTH_ORIGIN\)\.$") as exc:
        parse_identity_config(_TREE_SETTINGS | {"APP_AUTH_ORIGIN": origin})
    assert origin not in str(exc.value)


def test_session_contract_scopes_verified_identity_to_product():
    """Verify issuer, subject, product and email state using only the shared interface."""
    tree_adapter = _FakeSessions(_hosted(_TREE_SETTINGS))
    tree: SessionOperations = tree_adapter
    book: SessionOperations = _FakeSessions(_hosted(_BOOK_SETTINGS))
    assert book.create_session("synthetic-token:test-tree-project") is None
    tree_session = tree.create_session("synthetic-token:test-tree-project")
    book_session = book.create_session("synthetic-token:test-book-project")
    assert tree_session is not None and book_session is not None
    assert tree.verify_session(book_session) is None
    assert book.verify_session(tree_session) is None
    assert tree.verify_session(tree_session) == VerifiedIdentity(
        "https://issuer.example.test/test-tree-project", "synthetic-subject", "test-tree", True,
    )
    assert book.verify_session(book_session) == VerifiedIdentity(
        "https://issuer.example.test/test-book-project", "synthetic-subject", "test-book", True,
    )
    tree_adapter.email_verified = False
    assert tree.create_session("synthetic-token:test-tree-project") is None
    assert tree.verify_session(tree_session) == VerifiedIdentity(
        "https://issuer.example.test/test-tree-project", "synthetic-subject", "test-tree", False,
    )
    assert {field.name for field in fields(VerifiedIdentity) if field.compare} == {
        "issuer", "subject", "product_key", "email_verified",
    }
    # Display text for the owner's decision; it never takes part in recognizing a principal (#601).
    assert {field.name for field in fields(VerifiedIdentity) if not field.compare} == {"email", "name"}


def test_identity_import_needs_only_stdlib_and_identity_package():
    """A fresh interpreter can load the contracts without the Stock Tree host."""
    src = Path(__file__).resolve().parents[1] / "src"
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from portfolio_dashboard.identity.config import parse_identity_config
from portfolio_dashboard.identity.session import SessionOperations, VerifiedIdentity
assert parse_identity_config({"APP_AUTH_MODE": "demo"}).mode == "demo"
assert all(
    name == "portfolio_dashboard" or name.startswith("portfolio_dashboard.identity")
    for name in sys.modules if name.startswith("portfolio_dashboard")
)
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", script, str(src)], check=True)
