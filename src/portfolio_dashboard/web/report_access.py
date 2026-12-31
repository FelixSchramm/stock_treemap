"""Opt-in access control and server-side OIDC sessions for analysis reports (#540).

Splits private-network reads (``private_reader``) from verified-owner writes
(``require_owner``) while keeping the existing Tailnet/loopback allowlist and
``_WriteGuard`` unchanged. Sessions are stored exclusively on the server and
referenced by an opaque ``__Host-`` cookie (``Secure``, ``HttpOnly``,
``SameSite=Lax``). Authlib handles OIDC discovery, state, nonce, PKCE S256,
token exchange and JWKS signature validation; it is imported lazily so normal
dashboard startup stays free of OIDC code when the feature is off.

Configuration and operator requirements live in ``docs/ANALYSIS_REPORT_ACCESS.md``.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import math
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from portfolio_dashboard.backend.adhoc import ARCHIVAL_NOTICE_VERSION
from portfolio_dashboard.config import ConfigurationError, LoginConfig
from portfolio_dashboard.owner_claims import compute_owner_ref, owner_is_authorized

REPORTS_ROOT = "/api/reports"
REPORTS_PATH = "/api/reports/"
REPORTS_AUTH_PREFIX = "/api/reports/auth"
DEFAULT_CALLBACK_PATH = "/api/reports/auth/callback"
SESSION_COOKIE_NAME = "__Host-depot_reports_session"
CSRF_HEADER_NAME = "X-Report-CSRF"
PRIVATE_NO_STORE = "private, no-store"

# Match the existing private app boundary in ``web.server`` without widening it.
PRIVATE_NETWORKS = (ip_network("100.64.0.0/10"), ip_network("127.0.0.1/32"))
REPORT_PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-real-ip",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-original-forwarded-for",
    "cf-connecting-ip",
    "true-client-ip",
    "via",
)

SESSION_MAX_AGE = timedelta(hours=8)
OIDC_STATE_TTL = timedelta(minutes=10)
MAX_SESSIONS = 128
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
_HOST_CHARS = re.compile(r"[a-z0-9.-]+")
_CALLBACK_PATH_CHARS = re.compile(r"/api/reports/[A-Za-z0-9/_-]+")
_ALLOWED_ID_TOKEN_ALGS = frozenset({
    "RS256", "RS384", "RS512",
    "ES256", "ES384", "ES512",
    "PS256", "PS384", "PS512",
})
_FORBIDDEN_CALLBACK_PARAMS = frozenset({
    "id_token", "access_token", "refresh_token", "token", "client_secret",
})
_OIDC_TIMEOUT_SECONDS = 10.0

ARCHIVAL_NOTICE_TEXT = (
    "Diese Einschätzung wird dauerhaft im privaten Berichtsarchiv gespeichert "
    "(abrufbar für Geräte im privaten Netz; Löschen nur nach ausdrücklicher Bestätigung)."
)
REPORTS_DISABLED_MESSAGE = "Das Berichtsarchiv ist nicht aktiviert."
REPORTS_FORBIDDEN_MESSAGE = "Berichte sind nur direkt über das private Netz und einen erlaubten Host erreichbar."
REPORTS_AUTH_UNCONFIGURED_MESSAGE = "Schreibzugriffe sind gesperrt: Besitzeranmeldung ist nicht eingerichtet."
REPORTS_WRITER_DISABLED_MESSAGE = "Schreibzugriffe auf Berichte sind derzeit deaktiviert."
OWNER_SESSION_REQUIRED_MESSAGE = "Für diesen Schreibvorgang ist eine gültige Besitzeranmeldung erforderlich."
OWNER_FORBIDDEN_MESSAGE = "Kein Besitzerzugriff für dieses Konto."
CSRF_FAILED_MESSAGE = "Herkunfts- oder CSRF-Prüfung fehlgeschlagen."
CALLBACK_FAILED_MESSAGE = "Anmeldung konnte nicht bestätigt werden."
LOGIN_UNAVAILABLE_MESSAGE = "Anmeldung ist derzeit nicht verfügbar."
INTERNAL_ERROR_MESSAGE = "Interner Fehler bei der Verarbeitung der Berichtsanfrage."

_SECURITY_HEADERS = {
    "Cache-Control": PRIVATE_NO_STORE,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class ReportAccessError(Exception):
    """Controlled HTTP denial raised before any private lookup or mutation."""

    def __init__(self, status_code: int, detail: str, *, clear_cookie: bool = False) -> None:
        """Store status code, safe German message and optional cookie-clear flag."""
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.clear_cookie = clear_cookie


def _utc_now() -> datetime:
    """Return the current aware UTC timestamp."""
    return datetime.now(UTC)


def _is_placeholder(value: str) -> bool:
    """Return True when a configured value is empty or an example placeholder."""
    return not value or value.startswith("<") or value == "CHANGE_ME"


def _has_control_or_space(value: str) -> bool:
    """Return True when text contains whitespace or ASCII control characters."""
    return any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value)


def _normalize_host_entry(raw: str, *, field_name: str = "REPORTS_ALLOWED_HOSTS") -> str:
    """Normalize one exact ``host[:port]`` allowlist entry without wildcards."""
    candidate = raw.strip().lower()
    if (
        not candidate
        or not candidate.isascii()
        or _has_control_or_space(candidate)
        or any(ch in candidate for ch in "*/?#@\\")
    ):
        raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
    if candidate.startswith("["):
        end = candidate.find("]")
        if end <= 1:
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
        literal = candidate[1:end]
        rest = candidate[end + 1:]
        try:
            ip_address(literal)
        except ValueError:
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.") from None
        host = f"[{literal}]"
    else:
        if candidate.count(":") > 1:
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
        if ":" in candidate:
            host, rest = candidate.split(":", 1)
            rest = f":{rest}"
        else:
            host, rest = candidate, ""
        if (
            not _HOST_CHARS.fullmatch(host)
            or host.startswith(".") or host.endswith(".") or ".." in host
        ):
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
    if rest:
        if not rest.startswith(":") or not rest[1:].isdigit():
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
        port = int(rest[1:])
        if not 1 <= port <= 65535:
            raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
        return f"{host}:{port}"
    return host


def _validate_https_url(
    value: str, field_name: str, *, require_root: bool = False,
) -> tuple[str, str, int | None]:
    """Validate an HTTPS URL without userinfo, query or fragment."""
    if not value or not value.isascii() or _has_control_or_space(value) or "*" in value:
        raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ConfigurationError(f"Konfiguration ungültig: {field_name}.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
    if require_root and parsed.path not in ("", "/"):
        raise ConfigurationError(f"Konfiguration ungültig: {field_name}.")
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{netloc}", host, port


@dataclass(frozen=True, slots=True)
class ReportOidcConfig:
    """Explicit OIDC configuration for the analysis-reports owner login."""

    issuer: str = field(repr=False)
    owner_subject: str = field(repr=False)
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    origin: str = field(repr=False)
    callback_path: str = DEFAULT_CALLBACK_PATH
    server_metadata_url: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """Validate and canonicalize all OIDC settings without leaking values."""
        for name in ("issuer", "owner_subject", "client_id", "client_secret", "origin"):
            raw = getattr(self, name)
            if not isinstance(raw, str) or _is_placeholder(raw.strip()):
                raise ConfigurationError(f"Konfiguration ungültig: {name}.")
        if (
            self.owner_subject.strip() != self.owner_subject
            or self.client_id.strip() != self.client_id
            or self.client_secret.strip() != self.client_secret
        ):
            raise ConfigurationError("Konfiguration ungültig: OIDC-Angaben.")
        issuer_origin, _, _ = _validate_https_url(self.issuer, "REPORTS_OIDC_ISSUER")
        origin, host, port = _validate_https_url(
            self.origin, "REPORTS_OIDC_ORIGIN", require_root=True,
        )
        if not isinstance(self.callback_path, str) or (
            not _CALLBACK_PATH_CHARS.fullmatch(self.callback_path)
            or ".." in self.callback_path
            or "//" in self.callback_path
        ):
            raise ConfigurationError("Konfiguration ungültig: REPORTS_OIDC_CALLBACK_PATH.")
        if self.server_metadata_url is None:
            metadata_url = f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
        else:
            metadata_url = self.server_metadata_url
        metadata_origin, _, _ = _validate_https_url(
            metadata_url, "REPORTS_OIDC_METADATA_URL",
        )
        if metadata_origin != issuer_origin:
            raise ConfigurationError("Konfiguration ungültig: REPORTS_OIDC_METADATA_URL.")
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "server_metadata_url", metadata_url)
        # Ensure hostname/port match our host normalization rules.
        _normalize_host_entry(
            host if port in (None, 443) else f"{host}:{port}",
            field_name="REPORTS_OIDC_ORIGIN",
        )

    @property
    def redirect_uri(self) -> str:
        """Return the fixed HTTPS callback URL derived solely from server config."""
        return f"{self.origin}{self.callback_path}"

    @property
    def allowed_hosts(self) -> frozenset[str]:
        """Return exact ``Host`` header values matching the configured HTTPS origin."""
        _, host, port = _validate_https_url(
            self.origin, "REPORTS_OIDC_ORIGIN", require_root=True,
        )
        if port in (None, 443):
            return frozenset({host, f"{host}:443"})
        return frozenset({f"{host}:{port}"})

    def to_login_config(self) -> LoginConfig:
        """Adapt this configuration to ``owner_claims.owner_is_authorized``."""
        return LoginConfig(
            enabled=True,
            owner_issuer=self.issuer,
            owner_subject=self.owner_subject,
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=self.redirect_uri,
        )


@dataclass(frozen=True, slots=True)
class ReportAccessConfig:
    """Feature switches and boundary settings for analysis-reports access control."""

    enabled: bool = False
    writer_enabled: bool = False
    allowed_hosts: frozenset[str] = frozenset()
    oidc: ReportOidcConfig | None = None
    auth_issue: str | None = None
    # Offline test hook only (for example ``httpx.MockTransport``); never read from env.
    http_transport: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """Normalize explicit host allowlist entries."""
        normalized = frozenset(_normalize_host_entry(item) for item in self.allowed_hosts)
        object.__setattr__(self, "allowed_hosts", normalized)

    @property
    def effective_allowed_hosts(self) -> frozenset[str]:
        """Return the exact union of configured hosts and the OIDC origin hosts."""
        if self.oidc is None:
            return self.allowed_hosts
        return self.allowed_hosts | self.oidc.allowed_hosts


def load_report_access_config(environ: Mapping[str, str]) -> ReportAccessConfig | None:
    """Load opt-in report access settings from environment variables.

    Returns ``None`` when ``REPORTS_ENABLED`` is not ``"1"`` so normal dashboard
    startup never parses or validates report settings. Missing or incomplete
    OIDC variables disable writes without weakening private reads.

    :param environ: Environment mapping to read.
    :return: Validated ``ReportAccessConfig``, or ``None`` while the feature is off.
    :raises ConfigurationError: If ``REPORTS_ALLOWED_HOSTS`` contains malformed entries.
    """
    if environ.get("REPORTS_ENABLED", "").strip() != "1":
        return None
    writer_enabled = environ.get("REPORTS_WRITER_ENABLED", "").strip() == "1"
    raw_hosts = environ.get("REPORTS_ALLOWED_HOSTS", "").strip()
    allowed_hosts = (
        frozenset(_normalize_host_entry(part) for part in raw_hosts.split(","))
        if raw_hosts
        else frozenset()
    )
    issuer = environ.get("REPORTS_OIDC_ISSUER", "").strip()
    subject = environ.get("REPORTS_OIDC_OWNER_SUBJECT", "").strip()
    client_id = environ.get("REPORTS_OIDC_CLIENT_ID", "").strip()
    client_secret = environ.get("REPORTS_OIDC_CLIENT_SECRET", "").strip()
    origin = environ.get("REPORTS_OIDC_ORIGIN", "").strip()
    metadata_url = environ.get("REPORTS_OIDC_METADATA_URL", "").strip() or None
    callback_path = environ.get("REPORTS_OIDC_CALLBACK_PATH", "").strip() or DEFAULT_CALLBACK_PATH

    required = (issuer, subject, client_id, client_secret, origin)
    if not any(required):
        return ReportAccessConfig(
            enabled=True,
            writer_enabled=writer_enabled,
            allowed_hosts=allowed_hosts,
            oidc=None,
            auth_issue="owner_config_missing",
        )
    if not all(required):
        return ReportAccessConfig(
            enabled=True,
            writer_enabled=writer_enabled,
            allowed_hosts=allowed_hosts,
            oidc=None,
            auth_issue="owner_config_invalid",
        )
    try:
        oidc = ReportOidcConfig(
            issuer=issuer,
            owner_subject=subject,
            client_id=client_id,
            client_secret=client_secret,
            origin=origin,
            callback_path=callback_path,
            server_metadata_url=metadata_url,
        )
    except ConfigurationError:
        return ReportAccessConfig(
            enabled=True,
            writer_enabled=writer_enabled,
            allowed_hosts=allowed_hosts,
            oidc=None,
            auth_issue="owner_config_invalid",
        )
    return ReportAccessConfig(
        enabled=True,
        writer_enabled=writer_enabled,
        allowed_hosts=allowed_hosts,
        oidc=oidc,
    )


def is_reports_path(path: str) -> bool:
    """Return True for ``/api/reports`` and every path below ``/api/reports/``."""
    return path == REPORTS_ROOT or path.startswith(REPORTS_PATH)


def _raw_headers(request: Request, name: str) -> list[bytes]:
    """Return every raw header value matching lower-case ``name``."""
    target = name.encode("latin-1")
    return [value for key, value in request.scope.get("headers", ()) if key.lower() == target]


def _single_ascii_header(request: Request, name: str) -> str | None:
    """Return one exact ASCII header value, or ``None`` if absent, repeated or invalid."""
    values = _raw_headers(request, name)
    if len(values) != 1:
        return None
    try:
        text = values[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    return text if text and not _has_control_or_space(text) else None


def is_private_peer(request: Request) -> bool:
    """Return True only for direct loopback/Tailnet peers without forwarding headers.

    :param request: Incoming request with raw ASGI scope and headers.
    :return: False for public, unknown, IPv6-non-allowlisted or proxied requests.
    """
    client = request.scope.get("client")
    if client is None:
        return False
    header_names = {key.lower() for key, _ in request.scope.get("headers", ())}
    if any(name.encode("latin-1") in header_names for name in REPORT_PROXY_HEADERS):
        return False
    try:
        address = ip_address(client[0])
    except (TypeError, ValueError):
        return False
    return any(address in network for network in PRIVATE_NETWORKS)


def is_trusted_host(request: Request, allowed_hosts: frozenset[str]) -> bool:
    """Return True when the request carries exactly one allowlisted ``Host`` header."""
    if not allowed_hosts:
        return False
    raw = _single_ascii_header(request, "host")
    return raw is not None and raw.lower() in allowed_hosts


def is_same_origin(request: Request, expected_origin: str) -> bool:
    """Return True when the request carries exactly one ``Origin`` matching config."""
    raw = _single_ascii_header(request, "origin")
    return raw is not None and raw == expected_origin


def _extract_session_cookie(request: Request) -> str | None:
    """Extract the single opaque session ID cookie, rejecting ambiguous duplicates."""
    found: list[str] = []
    prefix = f"{SESSION_COOKIE_NAME}="
    for raw in _raw_headers(request, "cookie"):
        try:
            text = raw.decode("latin-1")
        except UnicodeDecodeError:
            return None
        for part in text.split(";"):
            item = part.strip()
            if item.startswith(prefix):
                found.append(item[len(prefix):])
    if len(found) != 1 or not _SESSION_ID_PATTERN.fullmatch(found[0]):
        return None
    return found[0]


def _hash_session_id(session_id: str) -> str:
    """Return the SHA-256 hex key used to index server-side sessions."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def _set_session_cookie(response: Response, session_id: str, max_age: int) -> None:
    """Attach the ``__Host-`` session cookie with strict browser flags."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        max_age=max(1, max_age),
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def _clear_session_cookie(response: Response) -> None:
    """Expire the session cookie using the same attributes as when it was set."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def _http_error_types() -> tuple[type[BaseException], ...]:
    """Return installed ``httpx`` and ``httpx2`` base error classes for Authlib calls.

    Authlib 1.9+ prefers ``httpx2`` over ``httpx`` when installed (for example via ``mcp``).
    """
    import httpx

    try:
        import httpx2
    except ImportError:
        return (httpx.HTTPError,)
    return (httpx.HTTPError, httpx2.HTTPError)


def _apply_security_headers(response: Response) -> Response:
    """Mark a report or auth response non-cacheable and referrer-safe."""
    for name, value in _SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


def _minimal_claims(claims: Mapping[str, object]) -> dict[str, object]:
    """Keep only identity claims required for repeated owner re-validation."""
    kept: dict[str, object] = {"is_logged_in": True}
    for key in ("iss", "sub", "aud", "iat", "exp", "azp"):
        if key in claims:
            kept[key] = copy.deepcopy(claims[key])
    return kept


@dataclass(frozen=True, slots=True)
class _PendingAuth:
    """Short-lived server-side OIDC authorization transaction state."""

    created_at: datetime
    data: dict[str, object]


@dataclass(frozen=True, slots=True)
class _AuthSession:
    """Authenticated server-side session record without provider tokens."""

    claims: dict[str, object]
    csrf_token: str = field(repr=False)
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class OwnerContext:
    """Verified owner identity derived exclusively from a server-side session."""

    issuer: str = field(repr=False)
    subject: str = field(repr=False)
    owner_ref: str = field(repr=False)
    session_id_hash: str = field(repr=False)
    csrf_token: str = field(repr=False)
    expires_at: datetime


class ReportSessionStore:
    """Thread-safe, bounded, clock-driven server-side session store."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = _utc_now,
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        """Create an empty session store bounded to ``max_sessions`` entries."""
        self._clock = clock
        self._max_sessions = max_sessions
        self._lock = threading.Lock()
        self._records: dict[str, _PendingAuth | _AuthSession] = {}

    def _now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _is_expired(self, record: _PendingAuth | _AuthSession, now: datetime) -> bool:
        """Return True when a pending transaction or auth session is outside its window."""
        if isinstance(record, _PendingAuth):
            elapsed = (now - record.created_at).total_seconds()
            return elapsed < 0 or elapsed >= OIDC_STATE_TTL.total_seconds()
        return not (record.created_at <= now < record.expires_at)

    def _evict_if_full(self, now: datetime) -> None:
        """Keep memory strictly bounded by dropping expired, then oldest records."""
        for key, record in list(self._records.items()):
            if self._is_expired(record, now):
                self._records.pop(key, None)
        while len(self._records) >= self._max_sessions:
            pending_key = next(
                (key for key, rec in self._records.items() if isinstance(rec, _PendingAuth)),
                None,
            )
            victim = pending_key if pending_key is not None else next(iter(self._records))
            self._records.pop(victim, None)

    def create_pending(
        self, data: Mapping[str, object], *, replace_session_id: str | None = None,
    ) -> str:
        """Store a new OIDC authorization transaction and return its opaque cookie ID."""
        now = self._now()
        session_id = secrets.token_urlsafe(32)
        with self._lock:
            if replace_session_id is not None:
                self._records.pop(_hash_session_id(replace_session_id), None)
            self._evict_if_full(now)
            self._records[_hash_session_id(session_id)] = _PendingAuth(
                created_at=now, data=copy.deepcopy(dict(data)),
            )
        return session_id

    def pop_pending(self, session_id: str) -> dict[str, object] | None:
        """Consume a pending OIDC transaction atomically so state cannot be replayed."""
        now = self._now()
        key = _hash_session_id(session_id)
        with self._lock:
            record = self._records.pop(key, None)
        if not isinstance(record, _PendingAuth) or self._is_expired(record, now):
            return None
        return copy.deepcopy(record.data)

    def create_session(self, claims: Mapping[str, object]) -> tuple[str, _AuthSession]:
        """Create a rotated server-side session holding minimal verified claims."""
        now = self._now()
        minimal = _minimal_claims(claims)
        exp = minimal.get("exp")
        if (
            not isinstance(exp, (int, float))
            or isinstance(exp, bool)
            or not math.isfinite(exp)
            or exp <= 0
        ):
            raise ValueError("Missing numeric token expiry.")
        max_expiry = now + SESSION_MAX_AGE
        expires_at = (
            max_expiry
            if exp >= max_expiry.timestamp()
            else datetime.fromtimestamp(exp, UTC)
        )
        session_id = secrets.token_urlsafe(32)
        record = _AuthSession(
            claims=minimal,
            csrf_token=secrets.token_urlsafe(32),
            created_at=now,
            expires_at=expires_at,
        )
        with self._lock:
            self._evict_if_full(now)
            self._records[_hash_session_id(session_id)] = record
        return session_id, record

    def get_session(self, session_id: str) -> tuple[_AuthSession | None, bool]:
        """Return ``(session, should_clear_cookie)`` for an opaque session ID."""
        now = self._now()
        key = _hash_session_id(session_id)
        with self._lock:
            record = self._records.get(key)
            if not isinstance(record, _AuthSession):
                return None, False
            if self._is_expired(record, now):
                self._records.pop(key, None)
                return None, True
            return record, False

    def delete(self, session_id: str) -> None:
        """Delete a server-side session or pending transaction immediately."""
        with self._lock:
            self._records.pop(_hash_session_id(session_id), None)


def _validate_metadata(metadata: object, issuer: str) -> list[str]:
    """Validate OIDC discovery metadata and restrict signing algorithms to asymmetric ones."""
    if not isinstance(metadata, Mapping) or metadata.get("issuer") != issuer:
        raise ValueError("OIDC issuer mismatch.")
    for field_name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        endpoint = metadata.get(field_name)
        if not isinstance(endpoint, str):
            raise ValueError(f"Missing {field_name}.")
        _validate_https_url(endpoint, field_name)
    raw_algs = metadata.get("id_token_signing_alg_values_supported")
    if raw_algs is None:
        return ["RS256"]
    if not isinstance(raw_algs, list) or not all(isinstance(item, str) for item in raw_algs):
        raise ValueError("Malformed id_token_signing_alg_values_supported.")
    allowed = [alg for alg in raw_algs if alg in _ALLOWED_ID_TOKEN_ALGS]
    if not allowed:
        raise ValueError("No allowed asymmetric signing algorithm.")
    if isinstance(metadata, dict):
        metadata["id_token_signing_alg_values_supported"] = allowed
    return allowed


class ReportBoundaryGuard:
    """ASGI middleware enforcing private peer and trusted Host before report routing."""

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str]) -> None:
        """Wrap ``app`` and keep the exact allowed ``Host`` set."""
        self._app = app
        self._allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse public, forwarded or untrusted-host requests before lookup or body read."""
        if scope["type"] == "http" and is_reports_path(scope.get("path", "")):
            request = Request(scope)
            if not is_private_peer(request) or not is_trusted_host(request, self._allowed_hosts):
                response = JSONResponse(
                    {"detail": REPORTS_FORBIDDEN_MESSAGE},
                    status_code=403,
                    headers=_SECURITY_HEADERS,
                )
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)


async def _handle_access_error(_request: Request, exc: ReportAccessError) -> JSONResponse:
    """Render controlled access denials with private no-store headers."""
    response = JSONResponse(
        {"detail": exc.detail},
        status_code=exc.status_code,
        headers=_SECURITY_HEADERS,
    )
    if exc.clear_cookie:
        _clear_session_cookie(response)
    return response


class ReportAccess:
    """Runtime authorization coordinator for report reads, writes and OIDC sessions."""

    def __init__(
        self,
        config: ReportAccessConfig,
        *,
        clock: Callable[[], datetime] = _utc_now,
        sessions: ReportSessionStore | None = None,
    ) -> None:
        """Store access config, reference clock and server-side session store."""
        self.config = config
        self._clock = clock
        self.sessions = sessions if sessions is not None else ReportSessionStore(clock=clock)
        self._oauth_client_obj: Any = None
        self._oauth_lock = threading.Lock()

    def _now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _oauth_client(self) -> Any:
        """Lazily initialize the Authlib OAuth client so disabled startup skips OIDC imports."""
        oidc = self.config.oidc
        if oidc is None:
            raise ReportAccessError(503, REPORTS_AUTH_UNCONFIGURED_MESSAGE)
        with self._oauth_lock:
            if self._oauth_client_obj is None:
                from authlib.integrations.starlette_client import OAuth

                client_kwargs: dict[str, Any] = {
                    "scope": "openid",
                    "code_challenge_method": "S256",
                    "trust_env": False,
                    "timeout": _OIDC_TIMEOUT_SECONDS,
                }
                if self.config.http_transport is not None:
                    client_kwargs["transport"] = self.config.http_transport
                oauth = OAuth()
                oauth.register(
                    name="reports",
                    client_id=oidc.client_id,
                    client_secret=oidc.client_secret,
                    server_metadata_url=oidc.server_metadata_url,
                    client_kwargs=client_kwargs,
                )
                self._oauth_client_obj = oauth.reports
            return self._oauth_client_obj

    def _clocked_id_token_cls(self, now_ts: float) -> type[Any]:
        """Return a ``CodeIDToken`` subclass anchored to the injected clock."""
        from authlib.oidc.core import CodeIDToken

        class _ClockedCodeIDToken(CodeIDToken):
            """OIDC ID token validator using the server's injected clock."""

            def validate(self, now: float | None = None, leeway: int = 0) -> None:
                """Validate standard and OIDC claims at ``now_ts`` when omitted."""
                super().validate(now_ts if now is None else now, leeway)

        return _ClockedCodeIDToken

    def private_reader(self, request: Request) -> None:
        """FastAPI dependency permitting reads only from direct private peers and trusted hosts.

        Independent of OIDC configuration, session state, writer switch and the ad-hoc worker.

        :param request: Incoming FastAPI request.
        :raises ReportAccessError: ``403`` for public, unknown, forwarded or untrusted-host callers.
        """
        if not is_private_peer(request) or not is_trusted_host(
            request, self.config.effective_allowed_hosts,
        ):
            raise ReportAccessError(403, REPORTS_FORBIDDEN_MESSAGE)

    def _active_owner_session(self, request: Request) -> tuple[str, _AuthSession]:
        """Load and re-validate the caller's server-side owner session at current clock time."""
        oidc = self.config.oidc
        if oidc is None:
            raise ReportAccessError(503, REPORTS_AUTH_UNCONFIGURED_MESSAGE)
        session_id = _extract_session_cookie(request)
        if session_id is None:
            raise ReportAccessError(401, OWNER_SESSION_REQUIRED_MESSAGE)
        record, should_clear = self.sessions.get_session(session_id)
        if record is None:
            raise ReportAccessError(401, OWNER_SESSION_REQUIRED_MESSAGE, clear_cookie=should_clear)
        if not owner_is_authorized(
            record.claims, oidc.to_login_config(), now=self._now().timestamp(),
        ):
            # Distinguish expired tokens (401) from non-owner/revoked identities (403).
            exp = record.claims.get("exp")
            now_ts = self._now().timestamp()
            expired = isinstance(exp, (int, float)) and not isinstance(exp, bool) and now_ts >= exp
            if expired:
                self.sessions.delete(session_id)
                raise ReportAccessError(401, OWNER_SESSION_REQUIRED_MESSAGE, clear_cookie=True)
            raise ReportAccessError(403, OWNER_FORBIDDEN_MESSAGE, clear_cookie=True)
        return session_id, record

    def require_owner(self, request: Request, *, require_writer: bool = True) -> OwnerContext:
        """Enforce full owner authorization before mutations, previews or archival grants.

        Guard order:
        1. Direct private peer, no proxy headers, trusted ``Host`` (403).
        2. Configured OIDC owner settings (503).
        3. Valid unexpired server-side owner session (401 / 403).
        4. For unsafe methods: exact ``Origin`` and ``X-Report-CSRF`` match (403).
        5. Independent writer switch when ``require_writer`` is True (503).

        :param request: Incoming FastAPI request.
        :param require_writer: Whether ``writer_enabled`` must also be True.
        :return: Verified ``OwnerContext`` derived solely from server-side session state.
        """
        self.private_reader(request)
        session_id, record = self._active_owner_session(request)
        oidc = self.config.oidc
        assert oidc is not None
        if request.method.upper() in _UNSAFE_METHODS:
            if not is_same_origin(request, oidc.origin):
                raise ReportAccessError(403, CSRF_FAILED_MESSAGE)
            csrf = _single_ascii_header(request, CSRF_HEADER_NAME.lower())
            if csrf is None or not hmac.compare_digest(csrf, record.csrf_token):
                raise ReportAccessError(403, CSRF_FAILED_MESSAGE)
        if require_writer and not self.config.writer_enabled:
            raise ReportAccessError(503, REPORTS_WRITER_DISABLED_MESSAGE)
        issuer = str(record.claims["iss"])
        subject = str(record.claims["sub"])
        return OwnerContext(
            issuer=issuer,
            subject=subject,
            owner_ref=compute_owner_ref(issuer, subject),
            session_id_hash=_hash_session_id(session_id),
            csrf_token=record.csrf_token,
            expires_at=record.expires_at,
        )

    def owner_dependency(self, *, require_writer: bool = True) -> Callable[[Request], OwnerContext]:
        """Build a FastAPI dependency calling ``require_owner`` with the chosen writer policy."""

        def _dependency(request: Request) -> OwnerContext:
            """Authorize the incoming request as the verified owner."""
            return self.require_owner(request, require_writer=require_writer)

        return _dependency

    def session_status(self, request: Request, response: Response) -> dict[str, object]:
        """Return non-sensitive session state for the calling private device."""
        base: dict[str, object] = {
            "authenticated": False,
            "owner": False,
            "auth_configured": self.config.oidc is not None,
            "writer_enabled": self.config.writer_enabled,
            "expires_at": None,
            "csrf_token": None,
            "archival_notice": {
                "version": ARCHIVAL_NOTICE_VERSION,
                "text": ARCHIVAL_NOTICE_TEXT,
            },
        }
        oidc = self.config.oidc
        if oidc is None:
            return base
        session_id = _extract_session_cookie(request)
        if session_id is None:
            return base
        record, should_clear = self.sessions.get_session(session_id)
        if record is None:
            if should_clear:
                _clear_session_cookie(response)
            return base
        if not owner_is_authorized(
            record.claims, oidc.to_login_config(), now=self._now().timestamp(),
        ):
            self.sessions.delete(session_id)
            _clear_session_cookie(response)
            return base
        return {
            **base,
            "authenticated": True,
            "owner": True,
            "expires_at": record.expires_at.isoformat(),
            "csrf_token": record.csrf_token,
        }

    def install(self, app: FastAPI) -> None:
        """Install exception handling and auth routes for an enabled report feature."""
        app.add_exception_handler(ReportAccessError, _handle_access_error)
        callback_path = (
            self.config.oidc.callback_path
            if self.config.oidc is not None
            else DEFAULT_CALLBACK_PATH
        )

        @app.get(f"{REPORTS_AUTH_PREFIX}/session", dependencies=[Depends(self.private_reader)])
        def auth_session(request: Request, response: Response) -> dict[str, object]:
            """Report current session state without exposing secrets to unauthenticated callers."""
            _apply_security_headers(response)
            return self.session_status(request, response)

        @app.get(f"{REPORTS_AUTH_PREFIX}/login", dependencies=[Depends(self.private_reader)])
        async def auth_login(request: Request) -> Response:
            """Start an OIDC authorization-code + PKCE S256 login flow with rotated state."""
            oidc = self.config.oidc
            if oidc is None:
                raise ReportAccessError(503, REPORTS_AUTH_UNCONFIGURED_MESSAGE)
            client = self._oauth_client()
            http_errors = _http_error_types()
            try:
                from authlib.common.errors import AuthlibBaseError

                metadata = await client.load_server_metadata()
                try:
                    _validate_metadata(metadata, oidc.issuer)
                except (ValueError, ConfigurationError):
                    client.server_metadata.clear()
                    raise
                login_session: dict[str, object] = {}
                auth_request = Request(dict(request.scope, session=login_session))
                redirect = await client.authorize_redirect(auth_request, oidc.redirect_uri)
            except (AuthlibBaseError, *http_errors, ValueError, KeyError, ConfigurationError):
                raise ReportAccessError(503, LOGIN_UNAVAILABLE_MESSAGE) from None
            if not login_session:
                raise ReportAccessError(503, LOGIN_UNAVAILABLE_MESSAGE)
            old_session_id = _extract_session_cookie(request)
            pending_id = self.sessions.create_pending(
                login_session, replace_session_id=old_session_id,
            )
            _apply_security_headers(redirect)
            _set_session_cookie(redirect, pending_id, int(OIDC_STATE_TTL.total_seconds()))
            return redirect

        @app.get(callback_path, dependencies=[Depends(self.private_reader)])
        async def auth_callback(request: Request) -> Response:
            """Validate OIDC callback state, nonce, PKCE, signature and owner claims."""
            oidc = self.config.oidc
            if oidc is None:
                raise ReportAccessError(503, REPORTS_AUTH_UNCONFIGURED_MESSAGE)
            query = request.query_params
            if (
                "error" in query
                or any(name in query for name in _FORBIDDEN_CALLBACK_PARAMS)
            ):
                old_id = _extract_session_cookie(request)
                if old_id is not None:
                    self.sessions.delete(old_id)
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True)
            states = query.getlist("state")
            codes = query.getlist("code")
            if len(states) != 1 or not states[0] or len(codes) != 1 or not codes[0]:
                old_id = _extract_session_cookie(request)
                if old_id is not None:
                    self.sessions.delete(old_id)
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True)
            pending_id = _extract_session_cookie(request)
            if pending_id is None:
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True)
            pending_data = self.sessions.pop_pending(pending_id)
            if pending_data is None:
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True)
            now = self._now()
            now_ts = now.timestamp()
            http_errors = _http_error_types()
            try:
                from authlib.common.errors import AuthlibBaseError
                from joserfc.errors import JoseError

                client = self._oauth_client()
                metadata = await client.load_server_metadata()
                try:
                    _validate_metadata(metadata, oidc.issuer)
                except (ValueError, ConfigurationError):
                    client.server_metadata.clear()
                    raise
                auth_request = Request(dict(request.scope, session=pending_data))
                token_info = await client.authorize_access_token(
                    auth_request,
                    leeway=0,
                    claims_cls=self._clocked_id_token_cls(now_ts),
                    claims_options={"iss": {"values": [oidc.issuer]}},
                )
            except (
                AuthlibBaseError, JoseError, *http_errors, ValueError, KeyError, ConfigurationError,
            ):
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True) from None
            if (
                not isinstance(token_info, Mapping)
                or "id_token" not in token_info
                or not isinstance(token_info.get("userinfo"), Mapping)
            ):
                raise ReportAccessError(401, CALLBACK_FAILED_MESSAGE, clear_cookie=True)
            claims = {"is_logged_in": True, **dict(token_info["userinfo"])}
            if not owner_is_authorized(claims, oidc.to_login_config(), now=now_ts):
                # Distinguish valid non-owner accounts (403) from invalid/expired tokens (401).
                probe_login = LoginConfig(
                    enabled=True,
                    owner_issuer=oidc.issuer,
                    owner_subject=str(claims.get("sub") or ""),
                    client_id=oidc.client_id,
                )
                is_valid_other_user = (
                    isinstance(claims.get("sub"), str)
                    and bool(claims.get("sub"))
                    and claims.get("sub") != oidc.owner_subject
                    and owner_is_authorized(claims, probe_login, now=now_ts)
                )
                status_code = 403 if is_valid_other_user else 401
                detail = OWNER_FORBIDDEN_MESSAGE if is_valid_other_user else CALLBACK_FAILED_MESSAGE
                raise ReportAccessError(status_code, detail, clear_cookie=True)
            new_session_id, session_record = self.sessions.create_session(claims)
            max_age = int((session_record.expires_at - now).total_seconds())
            response = JSONResponse(
                {
                    "authenticated": True,
                    "owner": True,
                    "writer_enabled": self.config.writer_enabled,
                    "expires_at": session_record.expires_at.isoformat(),
                    "csrf_token": session_record.csrf_token,
                    "archival_notice": {
                        "version": ARCHIVAL_NOTICE_VERSION,
                        "text": ARCHIVAL_NOTICE_TEXT,
                    },
                },
                status_code=200,
                headers=_SECURITY_HEADERS,
            )
            _set_session_cookie(response, new_session_id, max_age)
            return response

        @app.post(f"{REPORTS_AUTH_PREFIX}/logout", dependencies=[Depends(self.private_reader)])
        def auth_logout(request: Request) -> JSONResponse:
            """Invalidate the server-side session and clear its cookie after CSRF checks."""
            oidc = self.config.oidc
            if oidc is not None and not is_same_origin(request, oidc.origin):
                raise ReportAccessError(403, CSRF_FAILED_MESSAGE)
            session_id = _extract_session_cookie(request)
            if session_id is not None:
                record, _ = self.sessions.get_session(session_id)
                if record is not None:
                    csrf = _single_ascii_header(request, CSRF_HEADER_NAME.lower())
                    if csrf is None or not hmac.compare_digest(csrf, record.csrf_token):
                        raise ReportAccessError(403, CSRF_FAILED_MESSAGE)
                self.sessions.delete(session_id)
            response = JSONResponse({"authenticated": False}, status_code=200, headers=_SECURITY_HEADERS)
            _clear_session_cookie(response)
            return response
