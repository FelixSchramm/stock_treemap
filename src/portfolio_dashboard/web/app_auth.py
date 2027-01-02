"""Browser sessions and verified account checks for the hosted ASGI entry point."""

import json
import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hmac import compare_digest, digest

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
_COOKIE_VALUE = re.compile(r"[A-Za-z0-9_-]{43}")
_COOKIE_OPTIONS = {"secure": True, "httponly": True, "samesite": "lax", "path": "/"}
_BOOTSTRAP_TTL = timedelta(minutes=10)
_SESSION_TTL = timedelta(hours=8)
_MAX_RECORDS = 1024  # Separate limits prevent anonymous bootstraps evicting signed-in users.
_MAX_SESSIONS_PER_ACCOUNT = 3  # One account can only replace its own oldest sessions.
_MAX_BODY_BYTES = 16 * 1024
_PRIVATE = {"Cache-Control": "private, no-store"}
_FORBIDDEN = "Herkunfts- oder CSRF-Prüfung fehlgeschlagen."
_UNAUTHENTICATED = "Eine gültige Anmeldung ist erforderlich."
_UNAVAILABLE = "Anmeldung ist derzeit nicht verfügbar."
_NOT_APPROVED = "Dieses Konto ist nicht freigegeben."
_BLOCKED = "Dieses Konto ist gesperrt."
_NO_ACCOUNT = "Dieses Konto oder diese Aktion gibt es nicht."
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

    def install(
        self, app: FastAPI, *, clock: Callable[[], datetime], may_write: Callable[[Request], bool],
        public_routes: frozenset[tuple[str, str]] = frozenset(), sign_in_pages: frozenset[str] = frozenset(),
    ) -> None:
        """Register sessions and account decisions and require the owner before routing any unlisted request.

        A browser that opens one of ``sign_in_pages`` without owner access is sent to the public entry at
        ``/``, which keeps the fragment and shows what this account may see.
        """
        runtime = _AuthRuntime(self, clock=clock, may_write=may_write)
        app.state.app_auth = runtime

        router = APIRouter(prefix="/api/auth")
        router.add_api_route("/session", runtime.status, methods=["GET"])
        router.add_api_route("/session", runtime.exchange, methods=["POST"])
        router.add_api_route("/logout", runtime.logout, methods=["POST"], status_code=204)
        allowed = public_routes | {
            (method, route.path) for route in router.routes for method in route.methods
        }
        app.include_router(router)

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
    ) -> None:
        """Keep session capabilities and the CSRF binding key in process memory."""
        self._auth = auth
        self._clock = clock
        self._may_write = may_write
        self._origin = auth.product.origin
        self._host = self._origin.removeprefix("https://")
        self._issuer = firebase_id_token_issuer(auth.product.browser.provider_project)
        self._session_cookie = auth.product.session_cookie_name
        self._bootstrap_cookie = f"__Host-{auth.product.browser.product_key}-csrf"
        self._csrf_key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._records: dict[str, OrderedDict[str, _BrowserSession]] = {
            self._session_cookie: OrderedDict(),
            self._bootstrap_cookie: OrderedDict(),
        }

    def _boundary(self, request: Request) -> None:
        """Check the actual HTTPS authority and exact browser origin."""
        origins = request.headers.getlist("origin")
        unsafe = request.method not in _SAFE_METHODS
        if (
            request.scope["scheme"] != "https"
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
        return values[0] if len(values) == 1 and _COOKIE_VALUE.fullmatch(values[0]) else ""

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

    def _remember(
        self, name: str, handle: str, record: _BrowserSession, *, replacing: str = "",
    ) -> None:
        """Bound each pool while the caller holds the lock without evicting other accounts."""
        pool = self._records[name]
        if name != self._session_cookie or record.user is None:
            if len(pool) >= _MAX_RECORDS:
                pool.popitem(last=False)
            pool[handle] = record
            return
        now = self._clock()
        for key in [key for key, item in pool.items() if item.expires_at <= now]:
            del pool[key]
        account_id = record.user.account_id
        same_replacing = (
            replacing if replacing in pool and pool[replacing].user.account_id == account_id else ""
        )
        same_account = [
            key for key, item in pool.items()
            if key != same_replacing and item.user.account_id == account_id
        ]
        account_evict = same_account[:max(0, len(same_account) + 1 - _MAX_SESSIONS_PER_ACCOUNT)]
        projected = len(pool) - len(account_evict) - (1 if same_replacing else 0)
        owner_evict: list[str] = []
        if projected >= _MAX_RECORDS:
            if not record.user.owner:
                raise HTTPException(503, _UNAVAILABLE)
            dropped = set(account_evict)
            if same_replacing:
                dropped.add(same_replacing)
            # Evict oldest non-owner sessions first so the owner can still sign in when full.
            non_owners = [key for key, item in pool.items() if key not in dropped and not item.user.owner]
            owners = [key for key, item in pool.items() if key not in dropped and item.user.owner]
            candidates = non_owners + owners
            while projected >= _MAX_RECORDS and candidates:
                owner_evict.append(candidates.pop(0))
                projected -= 1
        for key in account_evict:
            del pool[key]
        for key in owner_evict:
            del pool[key]
        if same_replacing:
            del pool[same_replacing]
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
            new_bootstrap = self._active(self._bootstrap_cookie, bootstrap) is None
            if new_bootstrap:
                bootstrap = secrets.token_urlsafe(32)
                self._remember(self._bootstrap_cookie, bootstrap, _BrowserSession(self._clock() + _BOOTSTRAP_TTL))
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
            if self._active(name, handle) is None:
                raise HTTPException(403, _FORBIDDEN)
        token = await _read_token(request)
        return await run_in_threadpool(self._exchange, name, handle, token)

    def _exchange(self, name: str, handle: str, token: str) -> Response:
        """Commit a verified exchange once and rotate both the cookie and its CSRF proof."""
        provider_cookie = self._auth.sessions.create_session(token)
        identity = self._principal(provider_cookie) if provider_cookie else None
        if identity is None:
            raise HTTPException(401, _UNAUTHENTICATED)
        new_handle = secrets.token_urlsafe(32)
        with self._lock:
            # Recheck after the provider call so a concurrent exchange or logout wins only once.
            if self._active(name, handle) is None:
                raise HTTPException(403, _FORBIDDEN)
            try:
                account_id = self._auth.accounts.get_or_create(identity)
            except IdentityStoreError:
                raise HTTPException(503, _UNAVAILABLE) from None
            except ValueError:
                raise HTTPException(401, _UNAUTHENTICATED) from None
            owner = identity.subject == self._auth.owner_subject
            state = self._account_state(account_id, owner=owner)
            if state is AccountState.BLOCKED:
                raise HTTPException(423, _BLOCKED)
            user = VerifiedUser(account_id, identity, owner, state)
            self._remember(
                self._session_cookie, new_handle,
                _BrowserSession(self._clock() + _SESSION_TTL, provider_cookie, user),
                replacing=handle if name == self._session_cookie else "",
            )
            self._records[name].pop(handle, None)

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
            if handle not in self._records[name]:
                raise HTTPException(403, _FORBIDDEN)
            self._records[self._session_cookie].pop(session_handle, None)
            self._records[self._bootstrap_cookie].pop(bootstrap, None)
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
        raise HTTPException(403, "Kein Besitzerzugriff für dieses Konto.")
    return user
