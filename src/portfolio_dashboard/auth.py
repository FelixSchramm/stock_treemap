"""Owner authorization using only Streamlit's validated OIDC session.

This module does not parse tokens, trust request parameters, or persist grants.
Streamlit/Authlib handle signatures, issuer/audience validation, nonce and state.
The app rechecks the allowlist and token lifetime before any protected work.
"""

import time
from collections.abc import Callable, Mapping

import streamlit as st

from portfolio_dashboard.config import LoginConfig
from portfolio_dashboard.owner_claims import owner_is_authorized as _owner_is_authorized


def owner_is_authorized(
    user: Mapping[str, object], login: LoginConfig, *, now: float | None = None
) -> bool:
    """Check SDK-supplied claims, or synthetic equivalents in offline tests.

    A dict supplied by a browser is never an authentication source. The app
    passes only st.user, whose claims come from Streamlit's signed identity
    cookie after Authlib's OIDC callback validation. No email-based fallback.
    """
    return _owner_is_authorized(user, login, now=time.time() if now is None else now)


def login_button() -> None:
    """Prominent login action; SDK errors can contain provider/config details."""
    if st.button("Login", key="auth.login", type="primary", icon=":material/login:", width="stretch"):
        try:
            st.login()
        except Exception:
            st.error("Anmeldung nicht verfügbar. Serverkonfiguration prüfen lassen.")


def require_owner(
    login: LoginConfig, landing: Callable[[Callable[[], None]], None] | None = None
) -> None:
    """Stop the current run before loaders, renderers, and exports unless allowed.

    Anonymous visitors see ``landing`` (given ``login_button`` to place) or only the
    button. The landing must not read secrets or start Sheet or depot loaders.
    """
    user = st.user
    logged_in = user.get("is_logged_in") is True
    allowed = owner_is_authorized(user, login)
    if logged_in:
        if st.button("Von dieser App abmelden", key="auth.logout"):
            try:
                st.logout()
            except Exception:
                st.error("App-Abmeldung nicht verfügbar. Sitzung schließen und Server prüfen lassen.")
            st.stop()  # Never fall through to data even before redirect completes.
        st.caption(
            "App-Abmeldung beendet diese Sitzung und entfernt das Browser-Cookie. "
            "Andere offene Tabs werden nicht automatisch abgemeldet; "
            "Freigabe und Tokenablauf werden bei jedem App-Lauf geprüft. "
            "Das Google-Konto bleibt angemeldet."
        )
    if allowed:
        return
    if not logged_in:
        if landing is None:
            login_button()
        else:
            landing(login_button)
        st.stop()
    st.error("Kein Besitzerzugriff. Anmeldung, Freigabe oder Sitzung fehlt bzw. ist ungültig.")
    st.stop()
