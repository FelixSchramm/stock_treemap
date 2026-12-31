"""Pure stdlib OIDC owner-claim checks shared by Streamlit and FastAPI.

This module never reads cookies, request headers, environment variables or
tokens; callers pass claims obtained from a validated OIDC library exchange.
No email-based fallback is allowed.
"""

import hashlib
import math
from collections.abc import Mapping

from portfolio_dashboard.config import LoginConfig

_OWNER_REF_DOMAIN = "report-owner-v1"


def _numeric_date(value: object) -> bool:
    """Return True when ``value`` is a finite non-boolean numeric timestamp."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def owner_is_authorized(
    user: Mapping[str, object], login: LoginConfig, *, now: float
) -> bool:
    """Check SDK-validated OIDC claims against explicit owner configuration.

    :param user: Claims produced by a validated OIDC exchange (never browser input).
    :param login: Explicit owner issuer, subject and client configuration.
    :param now: Current Unix timestamp in seconds from the caller's clock.
    :return: True only for an unexpired owner token matching issuer, subject and audience.
    """
    if (
        not login.enabled or not login.owner_issuer or not login.owner_subject
        or not login.client_id or not _numeric_date(now)
        or user.get("is_logged_in") is not True
        or user.get("iss") != login.owner_issuer
        or user.get("sub") != login.owner_subject
    ):
        return False
    issued, expires = user.get("iat"), user.get("exp")
    if (
        not _numeric_date(issued) or not _numeric_date(expires)
        or not 0 <= issued <= now < expires
    ):
        return False
    audience = user.get("aud")
    if "azp" in user and user["azp"] != login.client_id:
        return False
    if isinstance(audience, str):
        return audience == login.client_id
    return (
        isinstance(audience, list) and bool(audience)
        and all(isinstance(item, str) for item in audience)
        and login.client_id in audience
        and (len(audience) == 1 or user.get("azp") == login.client_id)
    )


def compute_owner_ref(issuer: str, subject: str) -> str:
    """Return a domain-separated SHA-256 digest binding ``(issuer, subject)``.

    Used for server-side archival grants so local inbox files never persist raw
    provider subject identifiers.

    :param issuer: Validated OIDC issuer URL.
    :param subject: Validated OIDC subject identifier.
    :return: Lower-case 64-character hex SHA-256 digest.
    :raises ValueError: If issuer or subject is empty.
    """
    if not issuer or not subject:
        raise ValueError("Owner issuer and subject must be non-empty.")
    payload = f"{_OWNER_REF_DOMAIN}\0{issuer}\0{subject}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
