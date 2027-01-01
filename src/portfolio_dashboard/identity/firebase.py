"""Firebase Admin SDK adapter for one hosted product's sessions."""

import os
import re
from collections.abc import Callable
from datetime import timedelta
from threading import Lock
from time import time
from types import ModuleType

from .config import HostedProductSettings
from .session import VerifiedIdentity

_ID_ISSUER = "https://securetoken.google.com"
_SESSION_ISSUER = "https://session.firebase.google.com"
_SIGN_IN_PROVIDERS = ("google.com", "password")
_TOKEN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}")
_APP_LOCK = Lock()


def firebase_id_token_issuer(project: str) -> str:
    """Return the canonical account issuer for the configured Firebase project."""
    return f"{_ID_ISSUER}/{project}"


def _profile_text(claim: object) -> str:
    """Keep a bounded printable form of a profile claim, which the account holder controls."""
    return "".join(filter(str.isprintable, claim)).strip()[:320] if isinstance(claim, str) else ""


def _load_sdk() -> tuple[ModuleType, ModuleType]:
    """Import the optional Admin SDK when a session operation needs it."""
    import firebase_admin
    from firebase_admin import auth

    return firebase_admin, auth


class FirebaseSessions:
    """Implement SessionOperations for a product with its own Firebase project."""

    def __init__(
        self,
        product: HostedProductSettings,
        *,
        session_lifetime: timedelta = timedelta(hours=8),
        exchange_window: timedelta = timedelta(minutes=5),
        clock: Callable[[], float] = time,
        load_sdk: Callable[[], tuple[ModuleType, ModuleType]] = _load_sdk,
    ) -> None:
        """Store the session policy for a hosted product.

        :param product: Hosted configuration with a dedicated Firebase project.
        :param session_lifetime: Lifetime between Firebase's five-minute and two-week limits.
        :param exchange_window: Maximum age of the sign-in at token exchange.
        :param clock: Current Unix time in seconds.
        :param load_sdk: Lazy loader for the firebase_admin and auth modules.
        """
        if not timedelta(minutes=5) <= session_lifetime <= timedelta(weeks=2):
            raise ValueError("Sitzungsdauer außerhalb der Firebase-Grenzen.")
        if exchange_window <= timedelta(0):
            raise ValueError("Das Zeitfenster für den Sitzungstausch muss positiv sein.")
        self._project = product.browser.provider_project
        self._product_key = product.browser.product_key
        self._id_issuer = firebase_id_token_issuer(self._project)
        self._session_issuer = f"{_SESSION_ISSUER}/{self._project}"
        self._session_lifetime = session_lifetime
        self._exchange_seconds = exchange_window.total_seconds()
        self._clock = clock
        self._load_sdk = load_sdk

    def _sdk_app(self) -> tuple[ModuleType, object]:
        """Get or initialize only this project's named Admin app using ADC."""
        if os.environ.get("FIREBASE_AUTH_EMULATOR_HOST"):
            raise ValueError("Der Firebase-Emulator ist im Hosted-Betrieb unzulässig.")
        admin, auth = self._load_sdk()
        name = f"app-auth:{self._project}"
        with _APP_LOCK:
            try:
                app = admin.get_app(name)
            except ValueError:
                app = admin.initialize_app(options={"projectId": self._project}, name=name)
        if app.project_id != self._project:
            raise ValueError("Die Firebase-App gehört zu einem anderen Projekt.")
        return auth, app

    def create_session(self, id_token: str, /) -> str | None:
        """Exchange a recently authenticated, verified ID token for a session cookie."""
        if not isinstance(id_token, str) or not _TOKEN.fullmatch(id_token):
            return None
        try:
            auth, app = self._sdk_app()
            claims = auth.verify_id_token(id_token, app=app, check_revoked=True)
        except Exception:
            # Provider/transport errors can contain credentials or identifiers.
            return None
        if self._identity(claims, exchange=True) is None:
            return None
        try:
            cookie = auth.create_session_cookie(id_token, expires_in=self._session_lifetime, app=app)
            if isinstance(cookie, bytes):
                cookie = cookie.decode("ascii")
        except Exception:
            return None
        return cookie if isinstance(cookie, str) and _TOKEN.fullmatch(cookie) else None

    def verify_session(self, session_value: str, /) -> VerifiedIdentity | None:
        """Verify a session cookie and return its product-scoped principal."""
        if not isinstance(session_value, str) or not _TOKEN.fullmatch(session_value):
            return None
        try:
            auth, app = self._sdk_app()
            claims = auth.verify_session_cookie(session_value, app=app, check_revoked=True)
        except Exception:
            return None
        return self._identity(claims, exchange=False)

    def _identity(self, claims: object, *, exchange: bool) -> VerifiedIdentity | None:
        """Enforce claim shape and product policy after SDK verification."""
        issuer = self._id_issuer if exchange else self._session_issuer
        if not isinstance(claims, dict) or claims.get("iss") != issuer or claims.get("aud") != self._project:
            return None
        subject = claims.get("sub")
        email_verified = claims.get("email_verified")
        firebase = claims.get("firebase")
        if (
            not isinstance(subject, str)
            or not 1 <= len(subject) <= 128
            or type(email_verified) is not bool
            or not isinstance(firebase, dict)
            or firebase.get("sign_in_provider") not in _SIGN_IN_PROVIDERS
        ):
            return None
        signed_in = claims.get("auth_time")
        expires = claims.get("exp")
        now = self._clock()
        if type(signed_in) is not int or type(expires) is not int or not 0 < signed_in <= now < expires:
            return None
        if exchange and (not email_verified or now - signed_in > self._exchange_seconds):
            return None
        # A cookie has its own token issuer, but represents the same Firebase account.
        return VerifiedIdentity(
            self._id_issuer, subject, self._product_key, email_verified,
            email=_profile_text(claims.get("email")), name=_profile_text(claims.get("name")),
        )
