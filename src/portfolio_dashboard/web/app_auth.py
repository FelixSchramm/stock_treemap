"""Browser sessions and verified account checks for the hosted ASGI entry point."""

import base64
import json
import math
import re
import secrets
import threading
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hmac import compare_digest, digest
from ipaddress import IPv6Address, ip_address

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from starlette._utils import get_route_path
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, RedirectResponse, Response

from portfolio_dashboard.identity.config import HostedProductSettings
from portfolio_dashboard.identity.firebase import firebase_id_token_issuer
from portfolio_dashboard.identity.session import SessionOperations, VerifiedIdentity
from portfolio_dashboard.identity.store import (
    AccountRepository,
    AccountState,
    IdentityStoreError,
)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
TLS_PROXY_WRITES = frozenset({
    ("POST", "/api/auth/session"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/dcf/preview"),
})
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9_-]{43}")
_BOOTSTRAP_VALUE = re.compile(r"[A-Za-z0-9_-]{75}")  # 8-byte expiry + 16-byte nonce + 32-byte HMAC.
_COOKIE_OPTIONS = {"secure": True, "httponly": True, "samesite": "lax", "path": "/"}
_BOOTSTRAP_TTL = timedelta(minutes=10)
_SESSION_TTL = timedelta(hours=8)
_MAX_RECORDS = 1024  # Separate limits prevent anonymous bootstraps evicting signed-in users.
_MAX_SESSIONS_PER_ACCOUNT = 3  # One account can only replace its own oldest sessions.
_SIGN_IN_WINDOW = timedelta(minutes=1)
_MAX_SIGN_INS_PER_CLIENT = 10
_MAX_SIGN_INS_TOTAL = 60
_MAX_BODY_BYTES = 16 * 1024
_PRIVATE = {"Cache-Control": "private, no-store"}
_FORBIDDEN = "Herkunfts- oder CSRF-Prüfung fehlgeschlagen."
_UNAUTHENTICATED = "Eine gültige Anmeldung ist erforderlich."
_UNAVAILABLE = "Anmeldung ist derzeit nicht verfügbar."
_TOO_MANY_ATTEMPTS = "Zu viele Anmeldeversuche. Bitte später erneut versuchen."
_NOT_APPROVED = "Dieses Konto ist nicht freigegeben."
_BLOCKED = "Dieses Konto ist gesperrt."
_NO_ACCOUNT = "Dieses Konto oder diese Aktion gibt es nicht."
_OWNER_ONLY = "Kein Besitzerzugriff für dieses Konto."
_DECISIONS = {"approve": AccountState.APPROVED, "reject": AccountState.REJECTED, "block": AccountState.BLOCKED}


@dataclass(frozen=True, slots=True)
class VerifiedUser:
    """Host-side account context; the UI API exposes only the owner flag and the approval state."""

    account_id: str = field(repr=False)
    identity: VerifiedIdentity = field(repr=False)
    owner: bool
    state: AccountState = AccountState.WAITING


@dataclass(frozen=True, slots=True)
class _BrowserSession:
    """Short-lived server state attached to one opaque browser cookie."""

    expires_at: datetime
    provider_cookie: str = field(default="", repr=False)
    user: VerifiedUser | None = None


async def _read_token(request: Request) -> str:
    """Read only a bounded JSON object containing exactly one ID token field."""
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Für die Anmeldung ist JSON erforderlich.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "Die Anmeldeanfrage ist zu groß.")
        body.extend(chunk)
    try:
        # Keep object pairs to reject duplicate fields and distinguish arrays from objects.
        fields = json.loads(body, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Ungültige Anmeldeanfrage.") from None
    if not isinstance(fields, tuple) or len(fields) != 1 or fields[0][0] != "id_token":
        raise HTTPException(400, "Ungültige Anmeldeanfrage.")
    token = fields[0][1]
    if not isinstance(token, str) or not token:
        raise HTTPException(401, _UNAUTHENTICATED)
    return token


def _client_key(request: Request) -> str:
    """Read the last ``X-Forwarded-For`` entry for sign-in rate limiting only."""
    entries = [
        part.strip()
        for header in request.headers.getlist("x-forwarded-for")
        for part in header.split(",")
    ]
    if not entries or not entries[-1]:
        return "unknown"
    try:
        address = ip_address(entries[-1])
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.compressed


@dataclass(frozen=True, slots=True)
class AppAuth:
    """Bind the host to one product, provider project and canonical issuer.

    The provider and private account repository must be configured for that same
    project and issuer. An explicit subject in this namespace grants owner access.
    """

    product: HostedProductSettings
    sessions: SessionOperations = field(repr=False)
    accounts: AccountRepository = field(repr=False)
    owner_subject: str | None = field(default=None, repr=False, kw_only=True)
    owner_only: bool = field(default=False, kw_only=True)
    tls_proxy: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        """Refuse owner-only mode when no explicit owner subject is configured."""
        if self.owner_only and (not isinstance(self.owner_subject, str) or not self.owner_subject.strip()):
            raise ValueError("Nur-Besitzer-Betrieb erfordert eine ausdrückliche Besitzerkennung.")

    def install(
        self, app: FastAPI, *, clock: Callable[[], datetime], may_write: Callable[[Request], bool],
        public_routes: frozenset[tuple[str, str]] = frozenset(), sign_in_pages: frozenset[str] = frozenset(),
    ) -> None:
        """Register sessions and account decisions and require the owner before routing any unlisted request.

        A browser that opens one of ``sign_in_pages`` without owner access is sent to the public entry at
        ``/``, which keeps the fragment and shows what this account may see.
        """
        runtime = _AuthRuntime(self, clock=clock, may_write=may_write, tls_proxy=self.tls_proxy)
        app.state.app_auth = runtime

        router = APIRouter(prefix="/api/auth")
        router.add_api_route("/session", runtime.status, methods=["GET"])
        router.add_api_route("/session", runtime.exchange, methods=["POST"])
        router.add_api_route("/logout", runtime.logout, methods=["POST"], status_code=204)
        allowed = public_routes | {
            (method, route.path) for route in router.routes for method in route.methods
        }
        app.include_router(router)

        if not self.owner_only:
            # Not part of ``allowed``, so the owner check below covers these like any other private route.
            decisions = APIRouter(prefix="/api/accounts", dependencies=[Depends(require_owner)])
            decisions.add_api_route("", runtime.list_accounts, methods=["GET"])
            decisions.add_api_route("/{account_id}/{action}", runtime.decide, methods=["POST"], status_code=204)
            app.include_router(decisions)

        @app.middleware("http")
        async def private(request, call_next):
            """Authorize before handlers, body parsing, file delivery or revalidation."""
            try:
                if (request.method, get_route_path(request.scope)) not in allowed:
                    request.state.verified_user = await run_in_threadpool(require_owner, request)
                # Hosted clients must receive a fresh response even for conditional file requests.
                request.scope["headers"] = [
                    (name, value) for name, value in request.scope["headers"]
                    if name.lower() not in {b"if-none-match", b"if-modified-since"}
                ]
                response = await call_next(request)
            except HTTPException as exc:
                if (
                    request.method == "GET" and exc.status_code in {401, 403}
                    and get_route_path(request.scope) in sign_in_pages
                ):
                    response = RedirectResponse("/", status_code=303)
                else:
                    response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            except Exception:
                # Validation or provider details may include token material.
                response = JSONResponse({"detail": _UNAVAILABLE}, status_code=500)
            response.headers.update(_PRIVATE)
            for name in ("etag", "last-modified"):
                if name in response.headers:
                    del response.headers[name]
            return response


class _AuthRuntime:
    """Track bootstrap and authenticated sessions within one hosted app process."""

    def __init__(
        self, auth: AppAuth, *, clock: Callable[[], datetime], may_write: Callable[[Request], bool],
        tls_proxy: bool = False,
    ) -> None:
        """Keep session capabilities and the CSRF binding key in process memory."""
        self._auth = auth
        self._clock = clock
        self._may_write = may_write
        self._tls_proxy = tls_proxy
        self._origin = auth.product.origin
        self._host = self._origin.removeprefix("https://")
        self._issuer = firebase_id_token_issuer(auth.product.browser.provider_project)
        self._session_cookie = auth.product.session_cookie_name
        self._bootstrap_cookie = f"__Host-{auth.product.browser.product_key}-csrf"
        self._csrf_key = secrets.token_bytes(32)
        self._bootstrap_key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._records: dict[str, OrderedDict[str, _BrowserSession]] = {
            self._session_cookie: OrderedDict(),
            self._bootstrap_cookie: OrderedDict(),
        }
        self._consumed_bootstraps: OrderedDict[str, int] = OrderedDict()
        self._in_flight_bootstraps: set[str] = set()
        self._sign_in_clients: dict[str, deque[datetime]] = {}
        self._sign_in_total: deque[datetime] = deque()

    def _is_https(self, request: Request) -> bool:
        """Accept direct HTTPS, or behind a TLS proxy exactly one ``X-Forwarded-Proto: https``."""
        if not self._tls_proxy:
            return request.scope["scheme"] == "https"
        return request.headers.getlist("x-forwarded-proto") == ["https"]

    def _boundary(self, request: Request) -> None:
        """Check the actual HTTPS authority and exact browser origin."""
        origins = request.headers.getlist("origin")
        unsafe = request.method not in _SAFE_METHODS
        if (
            not self._is_https(request)
            or request.headers.getlist("host") != [self._host]
            or ((unsafe or origins) and origins != [self._origin])
            or (unsafe and not self._may_write(request))
        ):
            raise HTTPException(403, _FORBIDDEN)

    def _cookie(self, request: Request, name: str) -> str:
        """Read one unambiguous browser capability with the issued cookie format."""
        prefix = f"{name}="
        values = [
            item.removeprefix(prefix)
            for header in request.headers.getlist("cookie")
            for part in header.split(";")
            if (item := part.strip()).startswith(prefix)
        ]
        pattern = _BOOTSTRAP_VALUE if (self._tls_proxy and name == self._bootstrap_cookie) else _COOKIE_VALUE
        return values[0] if len(values) == 1 and pattern.fullmatch(values[0]) else ""

    def _issue_bootstrap(self) -> str:
        """Mint a signed short-lived bootstrap cookie without allocating server state."""
        expires = int((self._clock() + _BOOTSTRAP_TTL).timestamp())
        payload = expires.to_bytes(8, "big") + secrets.token_bytes(16)
        mac = digest(self._bootstrap_key, b"bootstrap:" + payload, "sha256")
        return base64.urlsafe_b64encode(payload + mac).rstrip(b"=").decode("ascii")

    def _decode_bootstrap(self, handle: str) -> int | None:
        """Return the expiry timestamp of a canonically encoded signed bootstrap, else ``None``."""
        if not _BOOTSTRAP_VALUE.fullmatch(handle):
            return None
        raw = base64.urlsafe_b64decode(handle + "=")
        if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != handle:
            return None
        payload, mac = raw[:24], raw[24:]
        expected = digest(self._bootstrap_key, b"bootstrap:" + payload, "sha256")
        if not compare_digest(mac, expected):
            return None
        return int.from_bytes(payload[:8], "big")

    def _valid_bootstrap(self, handle: str) -> bool:
        """Return whether a signed bootstrap is authentic, unexpired and unused."""
        expires = self._decode_bootstrap(handle)
        return (
            expires is not None
            and expires > int(self._clock().timestamp())
            and handle not in self._consumed_bootstraps
        )

    def _is_active(self, name: str, handle: str) -> bool:
        """Return whether a session or bootstrap handle is usable while the caller holds the lock."""
        if self._tls_proxy and name == self._bootstrap_cookie:
            return self._valid_bootstrap(handle)
        return self._active(name, handle) is not None

    def _consume(self, name: str, handle: str) -> None:
        """Invalidate a used handle while the caller holds the lock, bounding replay state."""
        if self._tls_proxy and name == self._bootstrap_cookie:
            now = int(self._clock().timestamp())
            for key in [key for key, exp in self._consumed_bootstraps.items() if exp <= now]:
                del self._consumed_bootstraps[key]
            expires = self._decode_bootstrap(handle)
            if expires is None or expires <= now:
                return
            while len(self._consumed_bootstraps) >= _MAX_RECORDS:
                self._consumed_bootstraps.popitem(last=False)
            self._consumed_bootstraps[handle] = expires
            return
        self._records[name].pop(handle, None)

    def _reserve_sign_in(self, request: Request) -> None:
        """Enforce per-client and total sign-in limits in memory while the caller holds the lock."""
        if not self._tls_proxy:
            return
        now = self._clock()
        cutoff = now - _SIGN_IN_WINDOW
        while self._sign_in_total and self._sign_in_total[0] <= cutoff:
            self._sign_in_total.popleft()
        client_key = _client_key(request)
        hits = self._sign_in_clients.get(client_key)
        if hits is not None:
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                del self._sign_in_clients[client_key]
                hits = None
        retry_until: datetime | None = None
        if hits is not None and len(hits) >= _MAX_SIGN_INS_PER_CLIENT:
            retry_until = hits[0] + _SIGN_IN_WINDOW
        if len(self._sign_in_total) >= _MAX_SIGN_INS_TOTAL:
            total_until = self._sign_in_total[0] + _SIGN_IN_WINDOW
            retry_until = total_until if retry_until is None else max(retry_until, total_until)
        if retry_until is not None:
            retry_after = max(1, math.ceil((retry_until - now).total_seconds()))
            raise HTTPException(429, _TOO_MANY_ATTEMPTS, headers={"Retry-After": str(retry_after)})
        if hits is None:
            if len(self._sign_in_clients) >= _MAX_SIGN_INS_TOTAL:
                for key in [
                    key for key, bucket in self._sign_in_clients.items()
                    if not bucket or bucket[-1] <= cutoff
                ]:
                    del self._sign_in_clients[key]
            hits = deque()
            self._sign_in_clients[client_key] = hits
        hits.append(now)
        self._sign_in_total.append(now)

    def _csrf(self, name: str, handle: str) -> str:
        """Bind a CSRF proof to this cookie, even after its session has expired."""
        return digest(self._csrf_key, f"{name}:{handle}".encode("ascii"), "sha256").hex()

    def _check_csrf(self, request: Request, name: str, handle: str) -> None:
        """Require one exact CSRF proof without trusting client identity fields."""
        supplied = request.headers.getlist("x-csrf-token")
        if (
            not handle or len(supplied) != 1 or not supplied[0].isascii()
            or not compare_digest(supplied[0], self._csrf(name, handle))
        ):
            raise HTTPException(403, _FORBIDDEN)

    def _active(self, name: str, handle: str) -> _BrowserSession | None:
        """Return the matching unexpired browser state while the caller holds the lock."""
        record = self._records[name].get(handle)
        return record if record is not None and record.expires_at > self._clock() else None

    def _remember_bootstrap(self, handle: str, record: _BrowserSession) -> None:
        """Bound the anonymous bootstraps while the caller holds the lock."""
        pool = self._records[self._bootstrap_cookie]
        if len(pool) >= _MAX_RECORDS:
            pool.popitem(last=False)
        pool[handle] = record

    def _remember_session(self, handle: str, record: _BrowserSession, replaced: str) -> None:
        """Store a sign-in while the caller holds the lock; only the owner may end another account's session.

        ``replaced`` is the handle this browser used so far; the caller removes it afterwards.
        """
        pool = self._records[self._session_cookie]
        now = self._clock()
        for key in [key for key, item in pool.items() if item.expires_at <= now]:
            del pool[key]
        own = [key for key, item in pool.items() if item.user.account_id == record.user.account_id]
        if replaced not in own:
            if len(own) >= _MAX_SESSIONS_PER_ACCOUNT:
                del pool[own[0]]
            elif len(pool) >= _MAX_RECORDS:
                if not record.user.owner:
                    raise HTTPException(503, _UNAVAILABLE)
                if replaced not in pool:
                    del pool[next(key for key, item in pool.items() if not item.user.owner)]
        pool[handle] = record

    def _principal(self, provider_cookie: str) -> VerifiedIdentity | None:
        """Use only the verified principal of the configured provider project and issuer."""
        identity = self._auth.sessions.verify_session(provider_cookie)
        if (
            identity is None or identity.email_verified is not True
            or identity.issuer != self._issuer
            or identity.product_key != self._auth.product.browser.product_key
        ):
            return None
        return identity

    def _account_state(self, account_id: str, *, owner: bool) -> AccountState:
        """Read the current decision; the configured owner needs none."""
        if owner:
            return AccountState.APPROVED
        try:
            return self._auth.accounts.state(account_id)
        except IdentityStoreError:
            raise HTTPException(503, _UNAVAILABLE) from None

    def _user(self, handle: str) -> VerifiedUser | None:
        """Verify provider cookie and approval again and reject concurrent local invalidation."""
        with self._lock:
            record = self._active(self._session_cookie, handle)
        if record is None or record.user is None or self._principal(record.provider_cookie) != record.user.identity:
            return None
        state = self._account_state(record.user.account_id, owner=record.user.owner)
        with self._lock:
            if self._active(self._session_cookie, handle) is not record:
                return None
            if state is AccountState.BLOCKED:
                del self._records[self._session_cookie][handle]
                return None
        return replace(record.user, state=state)

    def _state(self, name: str, handle: str, user: VerifiedUser | None = None) -> JSONResponse:
        """Expose only the minimal UI state and the proof for this browser."""
        return JSONResponse({
            "authenticated": user is not None,
            "owner": user is not None and user.owner,
            "account_state": user.state if user is not None else None,
            "csrf_token": self._csrf(name, handle),
        })

    def status(self, request: Request) -> Response:
        """Read this session or issue an anonymous CSRF bootstrap without account I/O."""
        self._boundary(request)
        session_handle = self._cookie(request, self._session_cookie)
        user = self._user(session_handle)
        if user is not None:
            return self._state(self._session_cookie, session_handle, user)

        bootstrap = self._cookie(request, self._bootstrap_cookie)
        with self._lock:
            if session_handle:
                self._records[self._session_cookie].pop(session_handle, None)
            new_bootstrap = not self._is_active(self._bootstrap_cookie, bootstrap)
            if new_bootstrap:
                if self._tls_proxy:
                    bootstrap = self._issue_bootstrap()
                else:
                    bootstrap = secrets.token_urlsafe(32)
                    self._remember_bootstrap(bootstrap, _BrowserSession(self._clock() + _BOOTSTRAP_TTL))
        response = self._state(self._bootstrap_cookie, bootstrap)
        if new_bootstrap:
            response.set_cookie(
                self._bootstrap_cookie, bootstrap, max_age=int(_BOOTSTRAP_TTL.total_seconds()), **_COOKIE_OPTIONS,
            )
        # A concurrent exchange may already have set a replacement session cookie.
        return response

    async def exchange(self, request: Request) -> Response:
        """Check the browser boundary before reading or exchanging a provider token."""
        self._boundary(request)
        session_handle = self._cookie(request, self._session_cookie)
        bootstrap = self._cookie(request, self._bootstrap_cookie)
        with self._lock:
            if self._active(self._session_cookie, session_handle) is not None:
                name, handle = self._session_cookie, session_handle
            else:
                name, handle = self._bootstrap_cookie, bootstrap
            self._check_csrf(request, name, handle)
            if not self._is_active(name, handle):
                raise HTTPException(403, _FORBIDDEN)
            self._reserve_sign_in(request)
        token = await _read_token(request)
        return await run_in_threadpool(self._exchange, name, handle, token)

    def _exchange(self, name: str, handle: str, token: str) -> Response:
        """Commit a verified exchange once and rotate both the cookie and its CSRF proof."""
        signed_bootstrap = self._tls_proxy and name == self._bootstrap_cookie
        if signed_bootstrap:
            with self._lock:
                if not self._valid_bootstrap(handle) or handle in self._in_flight_bootstraps:
                    raise HTTPException(403, _FORBIDDEN)
                self._in_flight_bootstraps.add(handle)
        try:
            provider_cookie = self._auth.sessions.create_session(token)
            identity = self._principal(provider_cookie) if provider_cookie else None
            if identity is None:
                raise HTTPException(401, _UNAUTHENTICATED)
            owner = self._auth.owner_subject is not None and identity.subject == self._auth.owner_subject
            new_handle = secrets.token_urlsafe(32)
            with self._lock:
                # Recheck after the provider call so a concurrent exchange or logout wins only once.
                if not self._is_active(name, handle):
                    raise HTTPException(403, _FORBIDDEN)
                if self._auth.owner_only and not owner:
                    raise HTTPException(403, _OWNER_ONLY)
                try:
                    account_id = self._auth.accounts.get_or_create(identity)
                except IdentityStoreError:
                    raise HTTPException(503, _UNAVAILABLE) from None
                except ValueError:
                    raise HTTPException(401, _UNAUTHENTICATED) from None
                state = self._account_state(account_id, owner=owner)
                if state is AccountState.BLOCKED:
                    raise HTTPException(423, _BLOCKED)
                user = VerifiedUser(account_id, identity, owner, state)
                self._remember_session(
                    new_handle, _BrowserSession(self._clock() + _SESSION_TTL, provider_cookie, user), handle,
                )
                self._consume(name, handle)
        finally:
            if signed_bootstrap:
                with self._lock:
                    self._in_flight_bootstraps.discard(handle)

        response = self._state(self._session_cookie, new_handle, user)
        response.set_cookie(
            self._session_cookie, new_handle, max_age=int(_SESSION_TTL.total_seconds()), **_COOKIE_OPTIONS,
        )
        response.delete_cookie(self._bootstrap_cookie, **_COOKIE_OPTIONS)
        return response

    def logout(self, request: Request) -> Response:
        """Invalidate local session and CSRF state without consulting the provider."""
        self._boundary(request)
        session_handle = self._cookie(request, self._session_cookie)
        bootstrap = self._cookie(request, self._bootstrap_cookie)
        with self._lock:
            if session_handle in self._records[self._session_cookie]:
                name, handle = self._session_cookie, session_handle
            else:
                name, handle = self._bootstrap_cookie, bootstrap
            self._check_csrf(request, name, handle)
            # A rotated proof must not clear a newer cookie in the same browser.
            if self._tls_proxy and name == self._bootstrap_cookie:
                if self._decode_bootstrap(handle) is None or handle in self._consumed_bootstraps:
                    raise HTTPException(403, _FORBIDDEN)
            elif handle not in self._records[name]:
                raise HTTPException(403, _FORBIDDEN)
            self._records[self._session_cookie].pop(session_handle, None)
            if bootstrap:
                self._consume(self._bootstrap_cookie, bootstrap)
        response = Response(status_code=204)
        response.delete_cookie(self._session_cookie, **_COOKIE_OPTIONS)
        response.delete_cookie(self._bootstrap_cookie, **_COOKIE_OPTIONS)
        return response

    def list_accounts(self) -> dict[str, list[dict[str, str]]]:
        """Show the owner who asks for access, without any account data beyond that."""
        try:
            accounts = self._auth.accounts.accounts()
        except IdentityStoreError:
            raise HTTPException(503, _UNAVAILABLE) from None
        return {"accounts": [
            {
                "id": account.account_id, "name": account.name, "email": account.email,
                "created_at": account.created_at, "state": account.state,
            }
            for account in accounts if account.subject != self._auth.owner_subject
        ]}

    def decide(self, account_id: str, action: str, request: Request) -> None:
        """Record one decision of the owner; blocking also ends the account's sessions at once."""
        state = _DECISIONS.get(action)
        # Blocking would not refuse the owner, but it would end the owner's own sessions.
        if state is None or account_id == require_owner(request).account_id:
            raise HTTPException(404, _NO_ACCOUNT)
        with self._lock:
            try:
                found = self._auth.accounts.set_state(account_id, state)
            except IdentityStoreError:
                raise HTTPException(503, _UNAVAILABLE) from None
            if not found:
                raise HTTPException(404, _NO_ACCOUNT)
            if state is AccountState.BLOCKED:
                sessions = self._records[self._session_cookie]
                for handle in [key for key, record in sessions.items() if record.user.account_id == account_id]:
                    del sessions[handle]

    def require_user(self, request: Request) -> VerifiedUser:
        """Authorize an approved account and protect any authenticated mutation."""
        self._boundary(request)
        handle = self._cookie(request, self._session_cookie)
        if (user := self._user(handle)) is None:
            raise HTTPException(401, _UNAUTHENTICATED)
        if request.method not in _SAFE_METHODS:
            self._check_csrf(request, self._session_cookie, handle)
        if user.state is not AccountState.APPROVED:
            raise HTTPException(403, _NOT_APPROVED)
        return user


def require_user(request: Request) -> VerifiedUser:
    """Resolve the current approved account without trusting request-selected roles."""
    user = getattr(request.state, "verified_user", None)
    if user is not None:
        return user
    auth = getattr(request.app.state, "app_auth", None)
    if auth is None:
        raise HTTPException(401, _UNAUTHENTICATED, headers=_PRIVATE)
    return auth.require_user(request)


def require_owner(request: Request) -> VerifiedUser:
    """Allow only the explicit server-side owner of the verified product and issuer."""
    user = require_user(request)
    if not user.owner:
        raise HTTPException(403, _OWNER_ONLY)
    return user
