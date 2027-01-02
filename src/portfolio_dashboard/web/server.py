"""FastAPI server of the Depot web app, reading only the published snapshot.

Data comes solely through ``snapshot_source`` (manifest, content-hashed objects,
``backend.codec``-decoded bundles); the server never opens the master database,
calls Yahoo or reads the Sheet. The only things it writes are refresh requests, DCF
assumptions and, when enabled, ad-hoc requests in ``DEPOT_INPUTS_DIR``, for clients of the
Tailnet; it also deletes expired ad-hoc files (#153). The demo answers ad-hoc requests from
memory with invented data (#156). The confirmations of an ad-hoc session arrive with every
calculation and are kept nowhere (#342).
``/`` names the files of ``web/static/`` below ``/assets/<version>/``, where the version is
a hash of their content and a browser keeps them for good (``_Assets``). ``/`` itself, the same
files below ``/static/``, ``/manifest.webmanifest`` and the JSON answers below ``/api/`` are
served with ETag revalidation and ``Cache-Control: no-cache``. ``tokens.css`` and the manifest
are generated from ``ci.json``.
See ADR 0015.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version as package_version
from ipaddress import ip_address, ip_network
from mimetypes import guess_type
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette._utils import get_route_path
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from portfolio_dashboard import handbook, index_members
from portfolio_dashboard.analysis_report import ReportOrigin
from portfolio_dashboard.analysis_report_capture import (
    attach_web_scenarios,
    format_archive_status,
    pick_scenario_source_ids,
)
from portfolio_dashboard.analysis_report_store import SqliteAnalysisReportStore
from portfolio_dashboard.analysis_session import (
    SessionInputError,
    SessionInputs,
    SessionUnavailable,
    session_detail,
)
from portfolio_dashboard.backend.adhoc import (
    ARCHIVAL_NOTICE_MISSING_TEXT,
    ARCHIVAL_NOTICE_VERSION,
    ASSESSMENT_KIND,
)
from portfolio_dashboard.backend.export import SOURCE_TIME_AREAS
from portfolio_dashboard.exploration.comparison import COMPARISON_WINDOWS
from portfolio_dashboard.exploration.selection import stored_companies
from portfolio_dashboard.refresh import _format_timestamp
from portfolio_dashboard.request_client import (
    CONFLICT_TEXT,
    DEMO_DISABLED_NOTE,
    DEMO_SAVE_DISABLED_NOTE,
    FULL_REFRESH_NOTE,
    NIGHTLY_NOTE,
    PARTIAL_SAVE_ERROR_TEXT,
    VALID_KINDS,
    AdhocRequestClient,
    LocalRequestClient,
    PendingRequest,
    RequestError,
    bind_adhoc_capability,
    interpret_status,
)
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.snapshot_source import (
    AREA_LABELS,
    SnapshotCoordinator,
    SnapshotError,
    SnapshotSource,
    format_source_time,
)
from portfolio_dashboard.valuation_detail import NOT_SAVED_TEXT
from portfolio_dashboard.valuation_overview import (
    MISSING_DETAIL_MESSAGE,
    MISSING_OVERVIEW_MESSAGE,
    SCOPE_ALL,
    SCOPE_OPTIONS,
    SHOW_ALL,
    SHOW_OPTIONS,
    SORT_ASC,
    SORT_BY_NAME,
    SORT_DESC,
    SORT_FIELDS,
    SORT_ORDER_OPTIONS,
    OverviewRow,
)
from portfolio_dashboard.valuation_snapshot import ValuationDetail
from portfolio_dashboard.web.account_admin import install_account_page
from portfolio_dashboard.web.app_auth import TLS_PROXY_WRITES, AppAuth, require_owner
from portfolio_dashboard.web.public_login import install_public_login
from portfolio_dashboard.web.report_access import (
    INTERNAL_ERROR_MESSAGE,
    OWNER_FORBIDDEN_MESSAGE,
    PRIVATE_NO_STORE,
    REPORTS_DISABLED_MESSAGE,
    ReportAccess,
    ReportAccessConfig,
    ReportAccessError,
    ReportBoundaryGuard,
    is_private_peer,
    is_reports_path,
)
from portfolio_dashboard.web.report_import import install_report_import_routes
from portfolio_dashboard.web.report_routes import (
    MembershipRecheckResult,
    install_report_routes,
)
from portfolio_dashboard.web.tokens import CI, tokens_css, web_manifest
from portfolio_dashboard.web.views.adhoc import (
    DEMO_NOTE,
    LIVE_NOTE,
    DemoAdhocClient,
    assessment_view,
    build_available_scenarios,
    compute_proposal,
    listing_view,
    proposal_view,
    session_preview,
    session_view,
)
from portfolio_dashboard.web.views.analysis import (
    AREAS,
    CURRENCIES,
    MAX_COMPARISONS,
    analysis_view,
    companies_view,
    help_view,
    navigation_view,
    needs_comparisons,
    sub_area_themes,
)
from portfolio_dashboard.web.views.depot import (
    DEFAULT_PERIOD,
    PERIODS,
    SINCE_PURCHASE_PERIOD,
    depot_view,
    unavailable,
)
from portfolio_dashboard.web.views.depot_performance import (
    NOT_CALCULATED_MESSAGE,
    performance_view,
    total_result,
)
from portfolio_dashboard.web.views.depot_risk import (
    NOT_CALCULATED_MESSAGE as RISK_NOT_CALCULATED_MESSAGE,
)
from portfolio_dashboard.web.views.depot_risk import risk_view
from portfolio_dashboard.web.views.handbook import (
    IMAGE_PATH,
    handbook_images,
    handbook_terms,
    handbook_view,
)
from portfolio_dashboard.web.views.markets import index_view, markets_view
from portfolio_dashboard.web.views.start import start_view
from portfolio_dashboard.web.views.valuation import valuation_view
from portfolio_dashboard.web.views.valuation_detail import detail_view
from portfolio_dashboard.web.views.valuation_editor import (
    Draft,
    DraftConflict,
    document_to_save,
    editor_view,
    preview_view,
)
from portfolio_dashboard.web.views.watchlist import PERIODS as COURSE_PERIODS
from portfolio_dashboard.web.views.watchlist import watchlist_view

STATIC_DIR = Path(__file__).resolve().parent / "static"
UNKNOWN_PERIOD_MESSAGE = f"Unbekannter Zeitraum. Erlaubt sind: {', '.join(PERIODS)}."
# Watchlist and Märkte have no purchase data, so they know the course periods only.
UNKNOWN_COURSE_PERIOD_MESSAGE = (
    f"Unbekannter Zeitraum. Erlaubt sind: {', '.join(COURSE_PERIODS)}."
)
UNKNOWN_INDEX_MESSAGE = "Für diesen Index sind keine Mitglieder hinterlegt."
UNKNOWN_IMAGE_MESSAGE = "Dieses Bild gehört nicht zum Handbuch."
UNKNOWN_AREA_MESSAGE = "Unbekannter Bereich. Die Bereiche nennt /api/analysis/navigation."
ANALYSIS_MONTHS = tuple(map(str, COMPARISON_WINDOWS))
ANALYSIS_RETURN_BASES = {"true": True, "false": False}
UNKNOWN_CONTROLS_MESSAGE = (
    f"Unbekannte Auswahl. Erlaubt sind die Währungen {', '.join(CURRENCIES)} "
    f"und die Zeiträume {', '.join(ANALYSIS_MONTHS)} Monate. "
    "Für die Renditebasis gilt total=true für Gesamtrendite und total=false für Kursrendite."
)
TOO_MANY_COMPARISONS_MESSAGE = "Es sind höchstens drei Vergleichsfirmen möglich."
UNKNOWN_FILTER_MESSAGE = "Unbekannter Filter oder unbekannte Sortierung. Die Werte nennt /api/valuation."
UNKNOWN_STOCK_MESSAGE = "Für diese Kennung gibt es keine Bewertungsdetails. Die Aktien nennt /api/valuation."
WRITERS = (ip_network("100.64.0.0/10"), ip_network("127.0.0.1/32"))  # Tailnet and the Pi itself
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")
FORBIDDEN_MESSAGE = "Aufträge sind nur direkt aus dem Tailnet möglich."
NO_INPUTS_MESSAGE = "Aktualisieren ist nicht eingerichtet: DEPOT_INPUTS_DIR fehlt."
NO_SAVE_INPUTS_MESSAGE = "Speichern ist nicht eingerichtet: DEPOT_INPUTS_DIR fehlt."
HOSTED_READ_ONLY_MESSAGE = "Online nur zum Lesen. Aktualisiert wird jede Nacht."
HOSTED_PREVIEW_NOTE = "Eingaben gelten nur für die Vorschau und werden nicht gespeichert."
ADHOC_PATH = "/api/adhoc/"
# A header, because query strings and paths end up in logs.
ADHOC_HEADER = "X-Adhoc-Capability"
ADHOC_SWEEP_SECONDS = 15 * 60
PREVIEW_BASIS_MESSAGE = "Die Vorschau braucht entweder eine gespeicherte Aktie oder die Fakten einer Sitzung."
ADHOC_DISABLED_MESSAGE = "Die Ad-hoc-Analyse ist nicht aktiviert."
# One answer for unknown, expired and foreign requests, so none of them can be told apart.
UNKNOWN_ADHOC_MESSAGE = "Auftrag oder Ergebnis ist für diese Sitzung nicht verfügbar."


def _may_write(request: Request) -> bool:
    """Tell whether a request comes straight from the Tailnet or the Pi itself.

    :param request: Incoming request with the peer address of its connection.
    :return: False for other or unknown addresses and for anything that passed a proxy,
        whose own address would hide the real client.
    """
    if request.client is None or any(name in request.headers for name in PROXY_HEADERS):
        return False
    try:
        address = ip_address(request.client.host)
    except ValueError:
        return False
    return any(address in network for network in WRITERS)


def _is_tls_proxy_write(request: Request) -> bool:
    """Allow only the fixed TLS-proxy write list, regardless of peer address."""
    return (request.method, get_route_path(request.scope)) in TLS_PROXY_WRITES


class _WriteGuard:
    """ASGI middleware refusing every ``POST`` that ``_may_write`` or ``proxy_writes`` does not allow."""

    def __init__(
        self, app: ASGIApp, *, proxy_writes: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        """Wrap the application."""
        self._app = app
        self._proxy_writes = proxy_writes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 403 before the body is read, or pass the request on."""
        app = self._app
        if scope["type"] == "http" and scope["method"] == "POST":
            if self._proxy_writes:
                allowed = (scope["method"], get_route_path(scope)) in self._proxy_writes
            else:
                allowed = _may_write(Request(scope))
            if not allowed:
                app = JSONResponse({"detail": FORBIDDEN_MESSAGE}, status_code=403)
        await app(scope, receive, send)


class _PrivateNoStore:
    """ASGI middleware forbidding caches on ``ADHOC_PATH`` and ``/api/reports``."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the application."""
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Mark private answers non-cacheable, including errors, refusals and 500s."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        path = scope.get("path", "")
        is_report = is_reports_path(path)
        if not is_report and not path.startswith(ADHOC_PATH):
            await self._app(scope, receive, send)
            return
        started = False

        async def private(message: Message) -> None:
            """Set privacy headers before the answer starts."""
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                if is_report:
                    headers["Cache-Control"] = PRIVATE_NO_STORE
                    headers["Referrer-Policy"] = "no-referrer"
                    headers["X-Content-Type-Options"] = "nosniff"
                else:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self._app(scope, receive, private)
        except Exception:
            if not is_report or started:
                raise
            response = JSONResponse(
                {"detail": INTERNAL_ERROR_MESSAGE},
                status_code=500,
                headers={
                    "Cache-Control": PRIVATE_NO_STORE,
                    "Referrer-Policy": "no-referrer",
                    "X-Content-Type-Options": "nosniff",
                },
            )
            await response(scope, receive, send)


class _AdhocSubmission(BaseModel):
    """Body of an ad-hoc request; further fields are refused."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    ticker: str
    # Of an assessment only.
    facts_id: str | None = None
    consent: StrictBool | None = None
    archive: StrictBool | None = None
    archival_notice: StrictBool | None = None


class _SessionReport(BaseModel):
    """The temporary report a draft belongs to: finished facts and what the session confirmed."""

    model_config = ConfigDict(extra="forbid")

    facts_id: str
    inputs: SessionInputs


class _ApiRevalidation:
    """ASGI middleware giving every JSON answer of ``GET /api/...`` an ``ETag`` and answering ``304`` to it."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the application."""
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Hold back a successful JSON answer until its ``ETag`` is known; pass everything else on."""
        path = scope.get("path", "")
        # Private answers get no ``ETag``: nothing may keep them.
        if (
            scope["type"] != "http" or scope["method"] != "GET"
            or not path.startswith("/api/")
            or path.startswith(ADHOC_PATH)
            or is_reports_path(path)
        ):
            await self._app(scope, receive, send)
            return
        held: Message | None = None
        body = b""

        async def revalidate(message: Message) -> None:
            """Send errors and pictures unchanged, a JSON answer as a whole."""
            nonlocal held, body
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                if message["status"] == 200 and headers.get("content-type") == "application/json":
                    held = message
                    return
            if held is None:
                await send(message)
                return
            body += message.get("body", b"")
            if not message.get("more_body", False):
                response = _revalidated(Request(scope), body, "application/json")
                await response(scope, receive, send)

        await self._app(scope, receive, revalidate)


class _RevalidatedStaticFiles(StaticFiles):
    """Static files a browser must revalidate by ETag before every reuse."""

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        """Return the file or ``304 Not Modified``, both marked ``Cache-Control: no-cache``.

        Below ``/static`` files keep their names across deploys, so the browser must ask
        every time; the ETag keeps that a body-less ``304``.

        :param full_path: Resolved file path inside the static directory.
        :param stat_result: ``os.stat`` result of that file.
        :param scope: ASGI request scope with the conditional request headers.
        :param status_code: HTTP status of a full response.
        :return: File response or ``304`` response.
        """
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _revalidated(request: Request, body: bytes, media_type: str) -> Response:
    """Answer with a generated document that revalidates like the static files.

    :param request: Incoming request with the conditional headers.
    :param body: Encoded document.
    :param media_type: Content type of the document.
    :return: Full response, or ``304`` when the browser's ``ETag`` still matches.
    """
    etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type=media_type, headers=headers)


@dataclass(frozen=True, slots=True)
class _Release:
    """The files of one state of ``web/static/`` and the page that names them."""

    modified_at: datetime
    version: str
    files: dict[str, bytes]
    index: bytes


class _Assets:
    """The files of ``web/static/`` in memory, below a path that names their content.

    A browser keeps such a file without asking again. That is safe because one version stands
    for one set of bytes: they are served as they were hashed, even if a file changes on disk
    meanwhile, and a path with another version is not found instead of answered with new content.
    ES modules import each other by relative paths, so all modules of a page share its version.
    """

    def __init__(self, directory: Path, stylesheet: bytes) -> None:
        """Remember the directory and the generated ``tokens.css``."""
        self._directory = directory
        self._stylesheet = stylesheet
        self._release: _Release | None = None

    def current(self) -> _Release:
        """Return the files as they are now, read again after a change on disk."""
        modified_at = static_modified_at(self._directory)
        release = self._release
        if release is None or release.modified_at != modified_at:
            files = {
                path.relative_to(self._directory).as_posix(): path.read_bytes()
                for path in sorted(self._directory.rglob("*")) if path.is_file()
            }
            files["tokens.css"] = self._stylesheet
            digest = hashlib.sha256()
            for name, content in files.items():
                digest.update(f"{name}\0{len(content)}\0".encode() + content)
            version = digest.hexdigest()[:16]
            index = files["index.html"].replace(b'"/static/', f'"/assets/{version}/'.encode())
            self._release = release = _Release(modified_at, version, files, index)
        return release

    def response(self, version: str, name: str) -> Response:
        """Answer with one file of the current version.

        :param version: Version in the requested path.
        :param name: Path of the file below ``web/static/``.
        :return: The file, to be kept for a year without asking again.
        """
        release = self._release or self.current()
        content = release.files.get(name) if version == release.version else None
        if content is None:
            # Never kept: after a rollback the same path is right again.
            raise HTTPException(status_code=404, headers={"Cache-Control": "no-store"})
        return Response(
            content, media_type=guess_type(name)[0] or "application/octet-stream",
            headers={"Cache-Control": "max-age=31536000, immutable"},
        )


def _utc_now() -> datetime:
    """Return the current aware UTC time."""
    return datetime.now(UTC)


def _iso(moment: datetime | None) -> str | None:
    """Format an aware timestamp as ISO 8601 in UTC, keeping ``None``."""
    return None if moment is None else moment.astimezone(UTC).isoformat()


def snapshot_status(coordinator: SnapshotCoordinator, now: datetime) -> dict[str, object]:
    """Describe data age and quality of the served snapshot for ``/api/status``.

    ``stale`` follows the Streamlit banner (#203, #467): it is true whenever the app must
    not show the data without a warning (Depot data older than one trading day or of
    unknown age in a manifest with ``source_times``, last run or refresh failed,
    unsupported ``snapshot_schema`` or no usable snapshot), and ``reason`` then names the cause in
    German. ``generated_at`` keeps the manifest generation timestamp separately from
    ``daily_at`` (the actual Depot data timestamp) and ``live_at`` (the active live
    overlay). ``age_minutes`` refers to the newest usable Depot/live stand, or ``None``
    when the Depot age is unknown and no live overlay is active.

    :param coordinator: Coordinator of the served snapshot; this call pins the
        version it reports until the next ``status`` call.
    :param now: Reference time for the data age.
    :return: JSON-ready status mapping.
    """
    # Pinned, so banner, schema and last run all describe one snapshot version.
    banner = coordinator.status(pin=True)
    if not banner.available:
        return {
            "generated_at": None,
            "daily_at": None,
            "live_at": None,
            "age_minutes": None,
            "snapshot_schema": None,
            "last_run": None,
            "stale": True,
            "depot_age_unknown": False,
            "source_time_fallback": False,
            "areas": {},
            "area_lines": [],
            "reason": banner.reason,
            "message": banner.message,
        }
    last_run = coordinator.last_run
    age_minutes = (
        None
        if banner.effective_at is None
        else max(0, int((now - banner.effective_at).total_seconds() // 60))
    )
    areas: dict[str, dict[str, object]] = {}
    if not banner.source_time_fallback:
        source_times = coordinator.source_times
        for area in SOURCE_TIME_AREAS:
            entry = source_times.get(area)
            area_age = (
                None
                if entry is None or entry.oldest_at is None
                else max(0, int((now - entry.oldest_at).total_seconds() // 60))
            )
            areas[area] = {
                "label": AREA_LABELS[area],
                "oldest_at": _iso(entry.oldest_at) if entry is not None else None,
                "newest_at": _iso(entry.newest_at) if entry is not None else None,
                "age_minutes": area_age,
                "known_count": entry.known_count if entry is not None else 0,
                "total_count": entry.total_count if entry is not None else 0,
                "as_of": entry.as_of.isoformat() if entry is not None and entry.as_of is not None else None,
                "text": format_source_time(area, entry, now),
            }
    return {
        "generated_at": _iso(banner.generated_at),
        "daily_at": _iso(banner.daily_at),
        "live_at": _iso(banner.live_at),
        "age_minutes": age_minutes,
        "snapshot_schema": coordinator.snapshot_schema,
        "last_run": None if last_run is None else {
            "kind": last_run.kind,
            "status": last_run.status,
            "started_at": _iso(last_run.started_at),
            "finished_at": _iso(last_run.finished_at),
        },
        "stale": banner.stale or banner.failed_run is not None,
        "depot_age_unknown": banner.depot_age_unknown,
        "source_time_fallback": banner.source_time_fallback,
        "areas": areas,
        "area_lines": list(banner.area_lines),
        "reason": banner.reason,
        "message": banner.message,
    }


def static_modified_at(directory: Path) -> datetime:
    """Return the newest modification time of ``directory`` and everything below it.

    Directory times count too, so deleting a file also registers as a change.

    :param directory: Static file directory.
    :return: Aware UTC timestamp of the newest change.
    """
    newest = max(path.stat().st_mtime for path in (directory, *directory.rglob("*")))
    return datetime.fromtimestamp(newest, UTC)


def _sweep_adhoc(adhoc: AdhocRequestClient) -> None:
    """Delete expired ad-hoc files; a failure is logged and tried again at the next sweep."""
    try:
        adhoc.cleanup()
    except OSError:
        logging.getLogger(__name__).warning("Abgelaufene Ad-hoc-Dateien konnten nicht gelöscht werden.")


def create_app(
    source: SnapshotSource | None,
    *,
    app_auth: AppAuth | None = None,
    requests: LocalRequestClient | None = None,
    adhoc: AdhocRequestClient | None = None,
    report_access: ReportAccessConfig | None = None,
    report_store: SqliteAnalysisReportStore | None = None,
    report_membership_checker: Callable[[str], MembershipRecheckResult] | None = None,
    report_instrument_provider: Callable[[], Sequence[InstrumentRecord]] | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> FastAPI:
    """Build the web app serving status, view models, design tokens and static files.

    Only the bundled demo source (``SnapshotSource.from_demo()``) is treated as
    synthetic data without staleness warnings; a flag could hide warnings on real data.

    :param source: Snapshot source, or ``None`` for a hosted app without a dataset.
    :param app_auth: Explicit hosted access configuration, ignored by the bundled demo.
    :param requests: Writer of refresh requests; ``None`` and the demo source disable them.
    :param adhoc: Client of the ad-hoc requests; ``None`` (default) disables them. The demo source
        ignores it and uses ``DemoAdhocClient``, which invents its answers.
    :param report_access: Optional opt-in report access settings (#540); ``None`` (default) and
        the demo source keep the feature off and ignore operator OIDC settings.
    :param report_store: Optional report repository (#541, #547) for report history, detail,
        deletion, recovery and attaching confirmed DCF revisions; ignored in demo mode.
    :param report_membership_checker: Optional read-only second membership check before
        destructive removal-decision deletion (#547); ignored in demo mode.
    :param report_instrument_provider: Optional read-only provider of current
        ``InstrumentRecord`` entries for owner conflict resolution (#547); ignored in demo mode.
    :param clock: Reference clock for data age and staleness.
    :return: Configured FastAPI application.
    """
    demo = source is not None and source.name == "demo"
    if demo:
        app_auth = None
    hosted = app_auth is not None
    if source is None and not hosted:
        raise ValueError("Für den Betrieb ohne Hosted-Anmeldung fehlt die Snapshot-Quelle.")

    static_files = _RevalidatedStaticFiles(directory=STATIC_DIR)

    if demo:
        # Never the operator's inbox, OIDC settings or report store: the demo stays isolated in memory.
        adhoc = DemoAdhocClient(clock)
        report_access = None
        report_store = None
        report_membership_checker = None
        report_instrument_provider = None

    active_report_access = (
        ReportAccess(report_access, clock=clock)
        if source is not None and report_access is not None and report_access.enabled
        else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Delete expired ad-hoc files at start and then regularly, with or without requests."""
        if source is None or adhoc is None:
            yield
            return

        async def sweep() -> None:
            """Repeat the cleanup until the app stops."""
            while True:
                await asyncio.sleep(ADHOC_SWEEP_SECONDS)
                _sweep_adhoc(adhoc)

        _sweep_adhoc(adhoc)
        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            task.cancel()

    # No interactive API docs: they load external scripts and widen the surface.
    app = FastAPI(
        title="Depot", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
        redirect_slashes=not hosted,
    )
    stylesheet = tokens_css(CI).encode()

    @app.get("/static/tokens.css")
    async def tokens(request: Request) -> Response:
        """Serve the CSS variables generated from ``ci.json``."""
        return _revalidated(request, stylesheet, "text/css")

    app.state.report_access = active_report_access
    # Inside the compression, so the ETag belongs to the content and not to its encoding.
    if not hosted:
        app.add_middleware(_ApiRevalidation)
    # Level 5 saves most of the time of the default 9 for about 5 % more bytes.
    app.add_middleware(GZipMiddleware, compresslevel=5)
    read_only_hosted = hosted and requests is None
    proxy_writes = TLS_PROXY_WRITES if (app_auth is not None and app_auth.tls_proxy) else frozenset()
    app.add_middleware(_WriteGuard, proxy_writes=proxy_writes)
    if active_report_access is not None:
        # Gate /api/reports before routing, session lookup or body reads.
        app.add_middleware(
            ReportBoundaryGuard,
            allowed_hosts=active_report_access.config.effective_allowed_hosts,
        )
        active_report_access.install(app)
        install_report_import_routes(
            app,
            report_access=active_report_access,
            report_store=report_store,
            clock=clock,
        )
        install_report_routes(
            app,
            report_access=active_report_access,
            report_store=report_store,
            clock=clock,
            membership_checker=report_membership_checker,
            instrument_provider=report_instrument_provider,
        )
    # Keep the existing private-mode headers for reports and ad-hoc routes.
    app.add_middleware(_PrivateNoStore)
    if app_auth is not None:
        owner_only = app_auth.owner_only
        public_routes = install_public_login(
            app, static_files, app_auth.product, dashboard=source is not None, owner_only=owner_only,
        )

        @app.get("/health")
        async def health() -> PlainTextResponse:
            """Answer platform probes independently of storage and authentication."""
            return PlainTextResponse("ok")

        public_routes |= {("GET", "/health")}
        sign_in_pages = {"/dashboard"} if source is not None else set()
        if not owner_only:
            install_account_page(app, static_files, app_auth.product)
            sign_in_pages.add("/accounts")
        app_auth.install(
            app, clock=clock, may_write=_is_tls_proxy_write if proxy_writes else is_private_peer,
            public_routes=public_routes, sign_in_pages=frozenset(sign_in_pages),
        )
    if source is None:
        return app

    coordinator = SnapshotCoordinator(source, clock=clock, demo=demo, retain_snapshot=read_only_hosted)
    # The coordinator holds mutable cached and pinned state, and FastAPI runs
    # sync routes in a thread pool.
    coordinator_lock = threading.Lock()
    code_version = package_version("portfolio-dashboard")
    assets = _Assets(STATIC_DIR, stylesheet)
    manifest = json.dumps(web_manifest(CI), ensure_ascii=False).encode()

    def store_capability(request: Request, capability: str | None) -> str | None:
        """Bind hosted jobs to the verified account as well as the browser capability."""
        if hosted:
            return bind_adhoc_capability(capability, require_owner(request).account_id)
        return capability

    # The reason why no request can be filed, or None.
    requests_blocked = (
        DEMO_DISABLED_NOTE if source.name == "demo"
        else HOSTED_READ_ONLY_MESSAGE if read_only_hosted
        else NO_INPUTS_MESSAGE if requests is None
        else None
    )
    save_blocked = (
        DEMO_SAVE_DISABLED_NOTE if source.name == "demo"
        else HOSTED_READ_ONLY_MESSAGE if read_only_hosted
        else NO_SAVE_INPUTS_MESSAGE if requests is None
        else None
    )

    def request_view(request_id: str) -> dict[str, object]:
        """Describe one request for the browser, which counts the 30 minutes until it gives up itself."""
        now = clock()
        view = interpret_status(PendingRequest(request_id, "", None, now), requests.read_status(request_id), now)
        return {
            "id": request_id,
            "status": view.state,
            "label": view.label,
            "final": view.is_final,
            "reload": view.should_reload,
        }

    @app.get("/api/status")
    def status() -> dict[str, object]:
        """Return data age, schema, last run and staleness of the served snapshot."""
        with coordinator_lock:
            return snapshot_status(coordinator, clock())

    @app.get("/api/version")
    def version() -> dict[str, str]:
        """Return the code version and the state of the static files, so open apps notice a deploy."""
        release = assets.current()
        return {
            "code_version": code_version,
            "static_modified_at": release.modified_at.isoformat(),
            "assets": release.version,
        }

    @app.get("/api/handbook")
    def handbook_sections() -> dict[str, object]:
        """Return title, introduction and sections of ``handbook.md``; it needs no snapshot."""
        return handbook_view(handbook.load())

    @app.get("/api/handbook/terms")
    def term_explanations() -> dict[str, dict[str, str]]:
        """Return the short explanation per term anchor; it needs no snapshot."""
        return handbook_terms(handbook.load())

    @app.get(IMAGE_PATH + "{name}")
    def handbook_image(name: str) -> FileResponse:
        """Return one picture the handbook shows; no other file."""
        path = handbook_images(handbook.load()).get(name)
        if path is None:
            raise HTTPException(status_code=404, detail=UNKNOWN_IMAGE_MESSAGE)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/start")
    def start() -> dict[str, object]:
        """Return the Start view model with all periods; "heute" includes a newer live file (#203)."""
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            bundle = coordinator.markets_bundle()
        return start_view(bundle, clock())

    @app.get("/api/depot")
    def depot(period: str = DEFAULT_PERIOD) -> dict[str, object]:
        """Return the Depot view model; "heute" includes a newer live file (#203)."""
        if period not in PERIODS:
            raise HTTPException(status_code=422, detail=UNKNOWN_PERIOD_MESSAGE)
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            bundle = coordinator.load(daily=period == SINCE_PURCHASE_PERIOD)
            try:
                performance = coordinator.depot_performance()
            except SnapshotError:
                # Bestand works without it; Rendite names the broken result.
                performance = None
        view = depot_view(bundle, period)
        if view["available"]:
            view["total_result"] = total_result(performance)
        return view

    @app.get("/api/depot/performance")
    def depot_performance() -> dict[str, object]:
        """Return the stored performance for Depot › Rendite; nothing is calculated here."""
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            try:
                performance = coordinator.depot_performance()
            except SnapshotError as exc:
                return unavailable(str(exc))
        if performance is None:
            return unavailable(NOT_CALCULATED_MESSAGE)
        return performance_view(performance)

    @app.get("/api/depot/risk")
    def depot_risk() -> dict[str, object]:
        """Return the stored risk for Depot › Risiko; nothing is calculated here."""
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            try:
                risk = coordinator.depot_risk()
            except SnapshotError as exc:
                return unavailable(str(exc))
        if risk is None:
            return unavailable(RISK_NOT_CALCULATED_MESSAGE)
        return risk_view(risk)

    @app.get("/api/watchlist")
    def watchlist(period: str = DEFAULT_PERIOD) -> dict[str, object]:
        """Return the Watchlist view model; every period includes a newer live file (#203)."""
        if period not in COURSE_PERIODS:
            raise HTTPException(status_code=422, detail=UNKNOWN_COURSE_PERIOD_MESSAGE)
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            bundle = coordinator.watchlist_bundle()
            try:
                held = coordinator.watchlist_held()
                correlations = coordinator.watchlist_correlations()
            except SnapshotError:
                # The Watchlist works without them.
                held = correlations = None
        return watchlist_view(bundle, period, held, correlations)

    @app.get("/api/markets")
    def markets(period: str = DEFAULT_PERIOD) -> dict[str, object]:
        """Return the Märkte view model; "heute" includes a newer live file (#203)."""
        if period not in COURSE_PERIODS:
            raise HTTPException(status_code=422, detail=UNKNOWN_COURSE_PERIOD_MESSAGE)
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            bundle = coordinator.markets_bundle()
        return markets_view(bundle, period, clock())

    @app.get("/api/markets/index/{name}")
    def market_index(name: str, period: str = DEFAULT_PERIOD) -> dict[str, object]:
        """Return the detail of one index; the level of "heute" includes a newer live file (#203)."""
        if name not in index_members.members():
            raise HTTPException(status_code=404, detail=UNKNOWN_INDEX_MESSAGE)
        if period not in COURSE_PERIODS:
            raise HTTPException(status_code=422, detail=UNKNOWN_COURSE_PERIOD_MESSAGE)
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            bundle = coordinator.markets_bundle()
        return index_view(bundle, name, period)

    @app.get("/api/valuation")
    def valuation(
        scope: str = SCOPE_ALL,
        q: str = "",
        show: str = SHOW_ALL,
        sort: str = SORT_BY_NAME,
        order: str = SORT_ASC,
    ) -> dict[str, object]:
        """Return the stored valuation overview, filtered and sorted like the Streamlit view."""
        if (
            scope not in SCOPE_OPTIONS or show not in SHOW_OPTIONS
            or sort not in SORT_FIELDS or order not in SORT_ORDER_OPTIONS
        ):
            raise HTTPException(status_code=422, detail=UNKNOWN_FILTER_MESSAGE)
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            try:
                overview = coordinator.valuation_overview()
            except SnapshotError as exc:
                return unavailable(str(exc))
            valuation_at = coordinator.valuation_at
        if overview is None:
            return unavailable(MISSING_OVERVIEW_MESSAGE)
        return valuation_view(
            overview, valuation_at=valuation_at, demo=source.name == "demo",
            scope=scope, query=q, show=show, sort_by=sort, descending=order == SORT_DESC,
        )

    def stored_stock(identity: str) -> tuple[OverviewRow, ValuationDetail] | str:
        """Return overview row and detail of one stock, or why the snapshot has none; unknown is 404."""
        with coordinator_lock:
            # Pinned, so row and detail describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return banner.message
            try:
                overview = coordinator.valuation_overview()
                if overview is None:
                    return MISSING_OVERVIEW_MESSAGE
                row = next((row for row in overview.rows if row.detail_key == identity), None)
                if row is None:
                    raise HTTPException(status_code=404, detail=UNKNOWN_STOCK_MESSAGE)
                detail = coordinator.valuation_detail(identity)
            except SnapshotError as exc:
                return str(exc)
        return MISSING_DETAIL_MESSAGE if detail is None else (row, detail)

    # ``:path``, because a verified instrument id may contain a slash.
    @app.get("/api/valuation/{identity:path}")
    def valuation_detail(identity: str) -> dict[str, object]:
        """Return the stored DCF detail of one stock of the overview, with its assumptions editor."""
        stock = stored_stock(identity)
        if isinstance(stock, str):
            return unavailable(stock)
        row, detail = stock
        editor = editor_view(detail, now=clock(), save_blocked=save_blocked)
        if read_only_hosted and editor is not None and editor.get("note") is None:
            editor["intro"] = [*editor["intro"][:-1], HOSTED_PREVIEW_NOTE]
        return {
            **detail_view(row, detail, demo=source.name == "demo"),
            "editor": editor,
        }

    @app.post("/api/dcf/preview")
    def dcf_preview(
        request: Request,
        draft: Annotated[Draft, Body()],
        identity: Annotated[str | None, Body()] = None,
        session: Annotated[_SessionReport | None, Body()] = None,
        capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object]:
        """Calculate an unsaved draft on a stored stock or on the report of a session; nothing is written."""
        if (identity is None) == (session is None):
            raise HTTPException(status_code=422, detail=PREVIEW_BASIS_MESSAGE)
        try:
            if session is not None:
                facts = adhoc_facts(session.facts_id, store_capability(request, capability))
                now = valuation_time(facts)
                return {
                    "available": True,
                    **session_preview(session_report(facts, session.inputs, now), draft, now),
                }
            stock = stored_stock(identity)
            if isinstance(stock, str):
                return unavailable(stock)
            return {"available": True, **preview_view(stock[1], draft, clock())}
        except SessionInputError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except DraftConflict:
            raise HTTPException(status_code=409, detail=CONFLICT_TEXT) from None

    @app.post("/api/assumptions/{identity:path}", response_model=None)
    def save_assumptions(identity: str, draft: Annotated[Draft, Body()]) -> dict[str, object] | Response:
        """Write the assumptions for ``poll`` (#211) and file their ``valuation`` request."""
        if save_blocked is not None:
            raise HTTPException(status_code=503, detail=save_blocked)
        stock = stored_stock(identity)
        if isinstance(stock, str):
            raise HTTPException(status_code=503, detail=stock)
        try:
            document, errors = document_to_save(stock[1], draft, clock())
            if document is None:
                return JSONResponse({"detail": NOT_SAVED_TEXT, "errors": errors}, status_code=422)
            return request_view(requests.submit_assumptions(document, base_revision=draft.base_revision).id)
        except DraftConflict:
            raise HTTPException(status_code=409, detail=CONFLICT_TEXT) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Nicht gespeichert: {exc}") from None
        except RequestError as exc:
            message = str(exc)
            if message != PARTIAL_SAVE_ERROR_TEXT:
                message = f"Nicht gespeichert: {message}"
            raise HTTPException(status_code=503, detail=message) from None

    @app.get("/api/companies")
    def companies() -> dict[str, object]:
        """Return the companies of the analysis tabs with their picker group."""
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            registry = coordinator.companies
        view = companies_view(stored_companies(registry).values())
        # Without the operator's opt-in the browser shows no ad-hoc controls.
        if adhoc is None:
            return view
        # ``live``: the Pi answers on a timer, so the browser explains its waiting states.
        demo = source.name == "demo"
        return {**view, "adhoc": {"note": DEMO_NOTE if demo else LIVE_NOTE, "live": not demo}}

    @app.get("/api/analysis-help")
    def analysis_help() -> dict[str, object]:
        """Return glossary and usage notes of the analysis tabs; they need no snapshot."""
        return help_view()

    # Registered before the company route, which would otherwise take it for a key.
    @app.get("/api/analysis/navigation")
    def analysis_navigation() -> dict[str, object]:
        """Return tabs, sub-areas and theme numbers, which do not depend on the snapshot."""
        return navigation_view()

    @app.get("/api/analysis/{key}")
    def analysis(
        key: str,
        tab: str = next(iter(AREAS)),
        sub: str | None = None,
        currency: str = CURRENCIES[0],
        total: str = "true",
        months: str = "12",
        compare: str = "",
    ) -> dict[str, object]:
        """Return one sub-area of a company; without ``sub`` it is the first one of the tab."""
        if tab not in AREAS or (sub is not None and sub not in AREAS[tab]):
            raise HTTPException(status_code=422, detail=UNKNOWN_AREA_MESSAGE)
        if currency not in CURRENCIES or months not in ANALYSIS_MONTHS or total not in ANALYSIS_RETURN_BASES:
            raise HTTPException(status_code=422, detail=UNKNOWN_CONTROLS_MESSAGE)
        compared = [peer for peer in compare.split(",") if peer]
        if len(compared) > MAX_COMPARISONS:
            raise HTTPException(status_code=422, detail=TOO_MANY_COMPARISONS_MESSAGE)
        sub = sub or next(iter(AREAS[tab]))
        with coordinator_lock:
            # Pinned, so availability and data describe one snapshot version.
            banner = coordinator.status(pin=True)
            if not banner.available:
                return unavailable(banner.message)
            registry = {
                company.row_key: company
                for company in stored_companies(coordinator.companies).values()
            }
            try:
                results = coordinator.analysis_results(key) if key in registry else {}
                if not results:
                    last_run = _format_timestamp(coordinator.last_run_at)
                    raise HTTPException(
                        status_code=404,
                        detail=f"Analysedaten noch nicht berechnet · Letzter Lauf: {last_run}",
                    )
                figures, signals = coordinator.analysis_header(key)
            except SnapshotError as exc:
                return unavailable(str(exc))
            peers = []
            if needs_comparisons(sub_area_themes(tab, sub)):
                # A link may still compare with the company it now shows.
                for peer in dict.fromkeys(name for name in compared if name != key):
                    try:
                        stored = coordinator.analysis_results(peer)
                    except SnapshotError:
                        stored = {}
                    known = registry.get(peer)
                    # An unknown key stays visible as the reason of the comparison themes.
                    symbol, name = (known.symbol, known.name) if known else (peer, peer)
                    peers.append((symbol, name, stored))
        return analysis_view(
            registry[key], results, figures, signals, peers, tab, sub,
            currency=currency, total=ANALYSIS_RETURN_BASES[total], months=int(months), demo=source.name == "demo",
        )

    @app.get("/api/requests")
    def requests_available() -> dict[str, object]:
        """Tell whether requests can be filed, else why not, and what each kind of run renews."""
        return {
            "available": requests_blocked is None,
            "message": requests_blocked,
            # As in Streamlit, which explains the runs only where they can be started.
            "notes": {
                "full": f"{FULL_REFRESH_NOTE} {NIGHTLY_NOTE}", "company": NIGHTLY_NOTE,
            } if requests_blocked is None else None,
        }

    @app.post("/api/requests")
    def create_request(
        kind: Annotated[Literal[*VALID_KINDS], Body()], key: Annotated[str | None, Body()] = None,
    ) -> dict[str, object]:
        """File a refresh request for ``poll`` (#201), or return the pending one of that kind and key."""
        if requests_blocked is not None:
            raise HTTPException(status_code=503, detail=requests_blocked)
        try:
            return request_view(requests.submit_refresh(kind, key).id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RequestError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None

    @app.get("/api/requests/{request_id}")
    def request_status(request_id: str) -> dict[str, object]:
        """Return the state of one request; it waits until ``poll`` has reported something."""
        if requests_blocked is not None:
            raise HTTPException(status_code=503, detail=requests_blocked)
        try:
            view = request_view(request_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if view["reload"] or view["status"] == "conflict":
            # The browser reloads its view now or offers to, but the manifest stays cached for a minute.
            with coordinator_lock:
                coordinator.status(refresh=True, pin=True)
        return view

    if read_only_hosted:
        # Otherwise the framework answers these paths with its English default.
        @app.api_route("/api/reports{path:path}", methods=["GET", "POST"])
        def reports_not_offered() -> None:
            """Refuse the report archive and import, which the hosted app does not offer."""
            raise HTTPException(status_code=404, detail=HOSTED_READ_ONLY_MESSAGE)

    def enabled_adhoc() -> AdhocRequestClient:
        """Return the ad-hoc client, or refuse while the feature is off."""
        if adhoc is None:
            raise HTTPException(status_code=503, detail=ADHOC_DISABLED_MESSAGE)
        return adhoc

    def adhoc_facts(request_id: str, capability: str | None) -> dict[str, object]:
        """Return the stored result of a finished ``facts`` request of this session; else 404."""
        client = enabled_adhoc()
        job, result = client.owned(request_id, capability), client.result(request_id, capability)
        if job is None or result is None or job.kind == ASSESSMENT_KIND:
            raise HTTPException(status_code=404, detail=UNKNOWN_ADHOC_MESSAGE)
        return result

    def valuation_time(facts: Mapping) -> datetime:
        """Value at the current time, invented facts at their own, so the demo never ages."""
        return datetime.fromisoformat(facts["bundle"]["as_of"]) if source.name == "demo" else clock()

    def session_report(facts: Mapping, inputs: SessionInputs, now: datetime) -> ValuationDetail:
        """Build the temporary report; a listing without a valuation is refused with its reason."""
        try:
            return session_detail(facts, inputs, now)
        except SessionUnavailable as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post(ADHOC_PATH + "requests")
    def create_adhoc_request(
        request: Request,
        submission: _AdhocSubmission,
        capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object]:
        """File an ad-hoc request and return its id and the capability that alone can read it."""
        archival_owner_ref: str | None = None
        archival_notice_version: int | None = None
        if submission.kind != ASSESSMENT_KIND:
            if submission.archive is not None or submission.archival_notice is not None:
                raise HTTPException(status_code=422, detail="Archivierung gilt nur für Einschätzungen.")
        elif active_report_access is not None:
            owner = active_report_access.require_owner(request, require_writer=True)
            want_archive = submission.archive is not False
            if want_archive and submission.archival_notice is not True:
                raise HTTPException(status_code=422, detail=ARCHIVAL_NOTICE_MISSING_TEXT)
            if want_archive:
                archival_owner_ref = owner.owner_ref
                archival_notice_version = ARCHIVAL_NOTICE_VERSION
        elif submission.archive is True or submission.archival_notice is True:
            raise HTTPException(status_code=503, detail=REPORTS_DISABLED_MESSAGE)
        client = enabled_adhoc()
        if hosted and capability is None and submission.kind != ASSESSMENT_KIND:
            capability = secrets.token_urlsafe(32)
        try:
            job, stored_capability = client.submit(
                submission.kind, submission.ticker, store_capability(request, capability),
                facts_id=submission.facts_id, consent=submission.consent,
                archival_owner_ref=archival_owner_ref,
                archival_notice_version=archival_notice_version,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RequestError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        answer: dict[str, object] = {
            "id": job.id, "ticker": job.ticker, "capability": capability if hosted else stored_capability,
        }
        if archival_owner_ref is not None:
            answer["archival_requested"] = True
            answer["archival_notice_version"] = archival_notice_version
        return answer

    @app.get(ADHOC_PATH + "requests/{request_id}")
    def adhoc_status(
        request: Request, request_id: str, capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object]:
        """Return the state of one ad-hoc request of this session."""
        capability = store_capability(request, capability)
        client = enabled_adhoc()
        view = client.status(request_id, capability)
        if view is None:
            raise HTTPException(status_code=404, detail=UNKNOWN_ADHOC_MESSAGE)
        answer: dict[str, object] = {
            "id": request_id,
            "status": view.state,
            "label": view.label,
            "reason": view.reason,
            "code": view.code,
            "final": view.is_final,
        }
        archive = format_archive_status(
            grant_present=client.archival_grant(request_id, capability) is not None,
            archive_status=client.archive_status(request_id, capability),
        )
        if archive is not None:
            answer["archive"] = archive
        return answer

    @app.get(ADHOC_PATH + "requests/{request_id}/result")
    def adhoc_result(
        request: Request, request_id: str, capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object]:
        """Return the view model of one finished ad-hoc request of this session."""
        capability = store_capability(request, capability)
        client = enabled_adhoc()
        job, stored = client.owned(request_id, capability), client.result(request_id, capability)
        if job is None or stored is None:
            raise HTTPException(status_code=404, detail=UNKNOWN_ADHOC_MESSAGE)
        if job.kind == ASSESSMENT_KIND:
            view = assessment_view(
                stored,
                adhoc_facts(job.facts_id, capability)["bundle"],
                facts_id=job.facts_id,
                bundle_facts_id=job.facts_id,
            )
        else:
            view = listing_view(stored, valuation_time(stored))
        return {"id": request_id, "result": view}

    @app.post(ADHOC_PATH + "requests/{request_id}/valuation", response_model=None)
    def adhoc_valuation(
        request: Request, request_id: str, inputs: Annotated[SessionInputs, Body()],
        capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object] | Response:
        """Return the temporary report of confirmed inputs with its preview editor; nothing is written."""
        facts = adhoc_facts(request_id, store_capability(request, capability))
        now = valuation_time(facts)
        try:
            return session_view(session_report(facts, inputs, now), now)
        except SessionInputError as exc:
            return JSONResponse({"detail": str(exc), "errors": exc.errors}, status_code=422)

    @app.post(ADHOC_PATH + "requests/{request_id}/scenarios")
    def adhoc_scenarios(
        request: Request,
        request_id: str, inputs: Annotated[SessionInputs, Body()],
        capability: Annotated[str | None, Header(alias=ADHOC_HEADER)] = None,
    ) -> dict[str, object]:
        """Value the drivers of a finished assessment on the temporary report.

        When the job has a server-side archival grant and report access is enabled,
        requires both owner authorization (matching ``owner_ref``) and the original
        capability before attaching derived DCF results to that exact report.
        """
        capability = store_capability(request, capability)
        client = enabled_adhoc()
        job, stored = client.owned(request_id, capability), client.result(request_id, capability)
        if job is None or stored is None or job.kind != ASSESSMENT_KIND:
            raise HTTPException(status_code=404, detail=UNKNOWN_ADHOC_MESSAGE)
        # Only the facts the model read: a later request for the same ticker has other ones.
        facts = adhoc_facts(job.facts_id, capability)
        grant = client.archival_grant(request_id, capability)
        if grant is not None and active_report_access is not None:
            owner = active_report_access.require_owner(request, require_writer=True)
            if not hmac.compare_digest(owner.owner_ref, grant.owner_ref):
                raise ReportAccessError(403, OWNER_FORBIDDEN_MESSAGE)
        now = valuation_time(facts)
        try:
            detail = session_report(facts, inputs, now)
            if grant is not None and active_report_access is not None and report_store is not None:
                view, proposed = compute_proposal(detail, stored, facts["bundle"], now)
                view["report_scenarios"] = attach_web_scenarios(
                    report_store,
                    run_id=job.id,
                    ticker=job.ticker,
                    bundle_as_of=datetime.fromisoformat(facts["bundle"]["as_of"]).astimezone(UTC),
                    build_scenarios=lambda report: build_available_scenarios(
                        proposed,
                        facts["bundle"],
                        origin=ReportOrigin.WEB_ASSESSMENT.value,
                        source_ids=pick_scenario_source_ids(report),
                    ),
                    calculated_at=now.astimezone(UTC),
                )
                return view
            return proposal_view(detail, stored, facts["bundle"], now)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.get("/manifest.webmanifest")
    async def web_app_manifest(request: Request) -> Response:
        """Serve the manifest at the root, so its scope covers the whole app."""
        return _revalidated(request, manifest, "application/manifest+json")

    @app.get("/assets/{version}/{name:path}")
    def asset(request: Request, version: str, name: str) -> Response:
        """Serve one versioned static file and allow hosted caching of non-HTML assets."""
        response = assets.response(version, name)
        if response.media_type != "text/html":
            request.state.cache_versioned_asset = True
        return response

    @app.get("/dashboard" if hosted else "/")
    def index(request: Request) -> Response:
        """Serve ``index.html`` with revalidation; it names the current version of every file."""
        page = assets.current().index
        if hosted:
            attributes = b' data-hosted="true"'
            if app_auth.owner_only:
                attributes += b' data-owner-only="true"'
            page = page.replace(b'<html lang="de">', b'<html lang="de"' + attributes + b">", 1)
            page = page.replace(b"<body>", b"<body hidden>", 1)
            if read_only_hosted:
                page = page.replace(
                    b'<button type="button" id="refresh" disabled>Aktualisieren</button>',
                    b'<button type="button" id="refresh" hidden>Aktualisieren</button>',
                    1,
                )
                page = page.replace(
                    b'<p id="refresh-status" role="status"></p>',
                    b'<p id="refresh-status" role="status" hidden></p>',
                    1,
                )
        return _revalidated(request, page, "text/html")

    app.mount("/static", static_files, name="static")
    return app
