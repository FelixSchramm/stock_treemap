"""Offline tests for report history, detail, deletion and recovery routes (#547).

Covers AC1-AC5 using synthetic v1 reports, fake OIDC sessions, temporary SQLite
storage and offline membership/catalog fakes. Zero network calls, real sheets,
credentials or AI runs.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from test_report_access import (
    CLIENT_ID,
    CLIENT_SECRET,
    CSRF,
    FIXED_NOW,
    HOST,
    ISSUER,
    ORIGIN,
    OTHER_SUB,
    OWNER_SUB,
    TAILNET,
    FakeOidcProvider,
)

from portfolio_dashboard.analysis_report import (
    AvailableScenarios,
    ReportOrigin,
    ScenarioResult,
    bind_report,
    decode_report,
)
from portfolio_dashboard.analysis_report_store import (
    RemovalQuestionStatus,
    ReplicaOpStatus,
    ReplicaOpType,
    SqliteAnalysisReportStore,
    VerifiedIdentity,
    WatchlistIntentStatus,
    WatchlistRecoveryAction,
    WatchlistSyncPhase,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.sheet_tables import InstrumentRecord, InstrumentType
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web import report_access as ra
from portfolio_dashboard.web.report_routes import MembershipRecheckResult
from portfolio_dashboard.web.server import create_app

EXAMPLE_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "analysis_report_v1.example.json"
)
PRIVATE_NO_STORE = "private, no-store"


def _sample_payload(
    *,
    run_id: str,
    completed_at: str = "2026-10-31T14:00:00Z",
    symbol: str = "EXMP.DE",
    venue: str = "GER",
    currency: str = "EUR",
    isin: str | None = None,
    name: str = "Example Synthetic AG",
    share_form: str | None = "share",
) -> dict[str, object]:
    """Build a synthetic v1 report JSON dictionary with controllable identity and time."""
    payload = copy.deepcopy(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
    payload["run_id"] = run_id
    payload["completed_at"] = completed_at
    payload["as_of"] = completed_at[:10]
    listing = payload["listing"]
    listing["name"] = name
    listing["symbol"] = symbol
    listing["venue"] = venue
    listing["currency"] = currency
    listing["isin"] = isin
    listing["share_form"] = share_form
    payload["metrics"]["last_close"]["unit"] = f"{currency}/share"
    return payload


def _save_report(
    store: SqliteAnalysisReportStore,
    *,
    origin: ReportOrigin,
    archived_at: datetime,
    verified_identity: VerifiedIdentity | None = None,
    **kwargs: object,
):
    """Validate, bind and persist one synthetic report into ``store``."""
    raw = json.dumps(_sample_payload(**kwargs), separators=(",", ":"))
    report = decode_report(raw)
    ingested = bind_report(report, origin=origin, archived_at=archived_at)
    return store.save_report(
        ingested,
        original_source=origin.value,
        verified_identity=verified_identity,
    )


def _assert_private_no_store(response) -> None:
    """Verify strict privacy/non-cache headers and absence of ETag on any response."""
    assert response.headers.get("cache-control") == PRIVATE_NO_STORE
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert "etag" not in {k.lower() for k in response.headers}


class RoutesHarness:
    """Isolated FastAPI app with fake OIDC login, real SQLite store and restart helper."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        writer_enabled: bool = True,
        with_store: bool = True,
        demo: bool = False,
        membership_checker=None,
        instrument_provider=None,
    ) -> None:
        self.tmp_path = tmp_path
        self.now = FIXED_NOW
        self.writer_enabled = writer_enabled
        self.with_store = with_store
        self.demo = demo
        self.membership_checker = membership_checker
        self.instrument_provider = instrument_provider
        self.idp = FakeOidcProvider(lambda: self.now)
        self.store_dir = tmp_path / "reports"
        self.store_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.snap_dir = tmp_path / "snapshot"
        if not self.snap_dir.exists():
            copy_demo_snapshot(self.snap_dir)
        self.store: SqliteAnalysisReportStore | None = None
        self.app = None
        self.build_app()

    def build_app(self) -> None:
        """Create (or restart) the SQLite store and FastAPI app on the same disk path."""
        self.store = (
            SqliteAnalysisReportStore(
                self.store_dir,
                clock=lambda: self.now,
            )
            if self.with_store and not self.demo
            else None
        )
        source = SnapshotSource.from_demo() if self.demo else SnapshotSource.from_dir(self.snap_dir)
        access_cfg = (
            None
            if self.demo
            else ra.ReportAccessConfig(
                enabled=True,
                writer_enabled=self.writer_enabled,
                oidc=ra.ReportOidcConfig(
                    issuer=ISSUER,
                    owner_subject=OWNER_SUB,
                    client_id=CLIENT_ID,
                    client_secret=CLIENT_SECRET,
                    origin=ORIGIN,
                ),
                http_transport=self.idp.transport,
            )
        )
        self.app = create_app(
            source,
            adhoc=None,  # AI explicitly disabled (AC4).
            report_access=access_cfg,
            report_store=self.store,
            report_membership_checker=self.membership_checker,
            report_instrument_provider=self.instrument_provider,
            clock=lambda: self.now,
        )

    def client(self, *, peer: str = TAILNET, host: str = HOST) -> TestClient:
        """Return a TestClient bound to the chosen peer IP and default Host header."""
        return TestClient(
            self.app,
            base_url=f"https://{host}",
            client=(peer, 50000),
            raise_server_exceptions=False,
        )

    def owner_client(self, *, sub: str = OWNER_SUB) -> tuple[TestClient, dict[str, str]]:
        """Authenticate a fresh client via fake OIDC (or direct session for non-owner)."""
        client = self.client()
        if sub != OWNER_SUB:
            now_ts = int(self.now.timestamp())
            sid, record = self.app.state.report_access.sessions.create_session({
                "iss": ISSUER,
                "sub": sub,
                "exp": now_ts + 3600,
                "iat": now_ts - 10,
            })
            client.cookies.set(ra.SESSION_COOKIE_NAME, sid)
            return client, {"Origin": ORIGIN, CSRF: record.csrf_token}
        start = client.get("/api/reports/auth/login", follow_redirects=False)
        assert start.status_code == 302
        code = f"synthetic-code-{sub}"
        self.idp.register_code(code, start.headers["location"])
        from urllib.parse import parse_qs, urlsplit

        params = parse_qs(urlsplit(start.headers["location"]).query)
        callback = client.get(
            "/api/reports/auth/callback",
            params={"code": code, "state": params["state"][0]},
            follow_redirects=False,
        )
        assert callback.status_code == 200, callback.text
        csrf = callback.json()["csrf_token"]
        return client, {"Origin": ORIGIN, CSRF: csrf or ""}


def _verified_instrument(
    *,
    isin: str = "DE0000000017",
    symbol: str = "EXMP.DE",
    venue: str = "GER",
    currency: str = "EUR",
    name: str = "Example Synthetic AG",
    equity_form: EquityForm | None = EquityForm.SHARE,
    verified_on: date | None = date(2026, 10, 1),
    row: int = 2,
) -> InstrumentRecord:
    """Create a synthetic ``InstrumentRecord`` fixture."""
    return InstrumentRecord(
        isin=isin,
        name=name,
        instrument_type=InstrumentType.STOCK,
        source_row=row,
        equity_form=equity_form,
        yahoo_symbol=symbol,
        yahoo_venue=venue,
        currency=currency,
        verified_on=verified_on,
    )


def _mark_intent_failed(
    store: SqliteAnalysisReportStore,
    intent_id: str,
    *,
    error_code: str = "partial_existing_instrument",
    dispatched: bool = False,
    retryable: bool = False,
) -> None:
    """Transition an intent into a paused/failed or retryable state for recovery tests."""
    claimed = store.claim_intent(intent_id)
    assert claimed is not None and claimed.claim_token is not None
    if dispatched:
        store.mark_intent_dispatched(
            intent_id,
            claim_token=claimed.claim_token,
            identity_digest="a" * 64,
        )
    if retryable:
        store.record_intent_sync_outcome(
            intent_id,
            claim_token=claimed.claim_token,
            phase=WatchlistSyncPhase.QUEUED,
            retry_step=1,
            outcome="transient_retry",
            error_code="sheet_timeout",
            recovery_action=WatchlistRecoveryAction.WAIT_RETRY,
            permanent=False,
        )
    else:
        store.record_intent_sync_outcome(
            intent_id,
            claim_token=claimed.claim_token,
            phase=WatchlistSyncPhase.PAUSED,
            retry_step=0,
            outcome="conflict",
            error_code=error_code,
            recovery_action=WatchlistRecoveryAction.MANUAL_REVIEW,
            permanent=True,
            clear_dispatched=not dispatched,
        )


def test_history_restart_newest_first_detail_pagination_and_filters(tmp_path: Path) -> None:
    """AC1 & AC4: newest first after restart, independent outcomes, filters, pagination, no-store."""
    harness = RoutesHarness(tmp_path)
    assert harness.store is not None

    verified_meta = VerifiedIdentity(
        instrument_id="DE0000000017",
        source="instrumente",
        verified_at=FIXED_NOW - timedelta(days=2),
    )
    older = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=3),
        run_id="run-older",
        completed_at="2026-10-30T10:00:00Z",
        symbol="EXMP.DE",
        venue="GER",
        currency="EUR",
        isin=None,
        name="Example <Synthetic> & Co",
    )
    newer = _save_report(
        harness.store,
        origin=ReportOrigin.WEB_ASSESSMENT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="run-newer",
        completed_at="2026-10-31T10:00:00Z",
        symbol="EXMP",
        venue="NMS",
        currency="USD",
        isin="DE0000000017",
        verified_identity=verified_meta,
    )
    # Attach one DCF revision to the newer report and ack its R2 op while intent stays pending.
    scenarios = AvailableScenarios(
        origin="web_assessment",
        as_of=FIXED_NOW - timedelta(minutes=30),
        cautious=ScenarioResult(Decimal("80"), "USD/share", ("s1",)),
        base=ScenarioResult(Decimal("100"), "USD/share", ("s1",)),
        optimistic=ScenarioResult(Decimal("120"), "USD/share", ("s1",)),
        note="Synthetic DCF revision.",
    )
    harness.store.attach_dcf_revision(
        newer.report.report_id,
        scenarios,
        calculated_at=FIXED_NOW - timedelta(minutes=20),
        idempotency_key="rev-1",
    )
    latest_op = harness.store.list_replica_ops(newer.report.report_id)[-1]
    op = harness.store.claim_replica_op(latest_op.op_id)
    assert op is not None and op.claim_token is not None
    harness.store.finish_replica_op(op.op_id, claim_token=op.claim_token)

    # Confirm membership and then remove it externally: report must remain visible and unlinked.
    harness.store.apply_membership_observation(
        present=(("tuple:EXMP.DE:GER:EUR", "tuple", None, "EXMP.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=15),
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:EXMP.DE:GER:EUR",),
        observed_at=FIXED_NOW - timedelta(minutes=5),
    )

    # Simulate restart by building a brand-new store and FastAPI app on disk.
    harness.build_app()
    reader = harness.client()

    # Pagination: limit=1 returns newest first, then older via opaque cursor.
    page1 = reader.get("/api/reports", params={"limit": "1"})
    _assert_private_no_store(page1)
    assert page1.status_code == 200
    body1 = page1.json()
    assert [item["report_id"] for item in body1["items"]] == [newer.report.report_id]
    assert body1["items"][0]["name"] == "Example Synthetic AG"
    assert body1["next_cursor"] is not None

    page2 = reader.get("/api/reports", params={"limit": "1", "cursor": body1["next_cursor"]})
    _assert_private_no_store(page2)
    assert page2.status_code == 200
    body2 = page2.json()
    assert [item["report_id"] for item in body2["items"]] == [older.report.report_id]
    assert body2["items"][0]["name"] == "Example <Synthetic> & Co"
    assert body2["items"][0]["watchlist_linked"] is False
    assert body2["next_cursor"] is None
    # Readers never receive removal decision metadata on list or detail.
    for blob in (page1.text, page2.text):
        assert "membership_loss_key" not in blob
        assert "question_id" not in blob

    # Stable instrument filter matches only the verified report.
    by_instr = reader.get("/api/reports", params={"instrument_id": "DE0000000017"})
    assert by_instr.status_code == 200
    assert [i["report_id"] for i in by_instr.json()["items"]] == [newer.report.report_id]

    # Provisional listing filter matches only the provisional GER/EUR report (same-symbol safe).
    by_listing = reader.get(
        "/api/reports",
        params={"symbol": "EXMP.DE", "venue": "GER", "currency": "EUR", "identity_status": "provisional"},
    )
    assert by_listing.status_code == 200
    assert [i["report_id"] for i in by_listing.json()["items"]] == [older.report.report_id]

    # Detail shows independent local, replica and watchlist outcomes plus DCF revisions.
    detail = reader.get(f"/api/reports/{newer.report.report_id}")
    _assert_private_no_store(detail)
    assert detail.status_code == 200
    d = detail.json()
    assert d["origin"] == "web_assessment"
    assert d["timestamps"]["completed_at"] == "2026-10-31T10:00:00+00:00"
    assert d["summary"] and d["opportunities"] and d["risks"] and d["metrics"] and d["sources"]
    assert d["latest_dcf_revision"] == 1
    assert len(d["dcf_revisions"]) == 1
    assert d["statuses"]["local"]["status"] == "saved"
    assert d["statuses"]["replica"]["status"] == "acked"
    assert d["statuses"]["watchlist"]["status"] == "pending"
    assert "membership_loss_key" not in detail.text

    # Wire escaping for HTML/JS characters on untrusted report text.
    older_detail = reader.get(f"/api/reports/{older.report.report_id}")
    assert older_detail.status_code == 200
    assert "<Synthetic>" not in older_detail.text
    assert "\\u003cSynthetic\\u003e" in older_detail.text

    # Bad cursor / invalid limit / unknown params fail cleanly with 422 and no-store.
    for params in ({"limit": "0"}, {"limit": "201"}, {"cursor": "not-valid"}, {"extra": "1"}):
        bad = reader.get("/api/reports", params=params)
        _assert_private_no_store(bad)
        assert bad.status_code == 422

    # Demo mode never exposes report routes.
    demo = RoutesHarness(tmp_path / "demo", demo=True)
    assert demo.client().get("/api/reports").status_code == 404


def test_authorization_boundaries_and_reader_isolation(tmp_path: Path) -> None:
    """AC4 & AC5: reject unauthorized requests before lookup; readers cannot mutate or see decisions."""
    harness = RoutesHarness(tmp_path)
    assert harness.store is not None
    saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="auth-run",
    )
    rid = saved.report.report_id
    harness.store.apply_membership_observation(
        present=(("tuple:EXMP.DE:GER:EUR", "tuple", None, "EXMP.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=30),
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:EXMP.DE:GER:EUR",),
        observed_at=FIXED_NOW - timedelta(minutes=10),
    )
    q = harness.store.list_removal_questions()[0]

    # Public peer, proxy header, untrusted Host rejected before lookup.
    for client, headers in (
        (harness.client(peer="203.0.113.9"), {}),
        (harness.client(peer=TAILNET), {"X-Forwarded-For": "1.2.3.4"}),
        (harness.client(peer=TAILNET, host="evil.example"), {}),
    ):
        resp = client.get("/api/reports", headers=headers)
        _assert_private_no_store(resp)
        assert resp.status_code == 403

    # Private reader can read history/detail, CANNOT see removal decisions or call POST actions.
    reader = harness.client()
    assert reader.get("/api/reports").status_code == 200
    assert reader.get(f"/api/reports/{rid}").status_code == 200
    rem = reader.get("/api/reports/removal-decisions")
    _assert_private_no_store(rem)
    assert rem.status_code == 401
    for path, body in (
        (f"/api/reports/{rid}/delete", {"expected_version": 1, "confirmed": True}),
        (f"/api/reports/{rid}/retry", {"expected_version": 1}),
        (f"/api/reports/{rid}/resolve", {"action": "dismiss", "expected_version": 1, "confirmed": True}),
        (
            f"/api/reports/removal-decisions/{q.question_id}",
            {
                "action": "keep",
                "membership_loss_key": q.membership_loss_key,
                "report_ids": [rid],
                "confirmed": True,
            },
        ),
    ):
        resp = reader.post(path, json=body)
        _assert_private_no_store(resp)
        assert resp.status_code == 401

    # Authenticated non-owner gets 403 on removal decisions and POST actions.
    other_client, other_headers = harness.owner_client(sub=OTHER_SUB)
    assert other_client.get("/api/reports/removal-decisions").status_code == 403
    assert other_client.post(
        f"/api/reports/{rid}/delete",
        headers=other_headers,
        json={"expected_version": 1, "confirmed": True},
    ).status_code == 403

    # Owner without CSRF / wrong Origin gets 403.
    owner_client, owner_headers = harness.owner_client()
    assert owner_client.post(
        f"/api/reports/{rid}/delete",
        headers={"Origin": ORIGIN, CSRF: "wrong"},
        json={"expected_version": 1, "confirmed": True},
    ).status_code == 403
    assert owner_client.post(
        f"/api/reports/{rid}/delete",
        headers={"Origin": "https://evil.example", CSRF: owner_headers[CSRF]},
        json={"expected_version": 1, "confirmed": True},
    ).status_code == 403

    # Missing writer switch blocks mutations (503) while reads and owner decision list stay readable.
    ro = RoutesHarness(tmp_path / "ro", writer_enabled=False)
    ro_owner, ro_headers = ro.owner_client()
    assert ro_owner.get("/api/reports").status_code == 200
    assert ro_owner.get("/api/reports/removal-decisions").status_code == 200
    assert ro_owner.post(
        f"/api/reports/{'a' * 32}/delete",
        headers=ro_headers,
        json={"expected_version": 1, "confirmed": True},
    ).status_code == 503


def test_conflict_reason_resolution_retry_and_dismiss(tmp_path: Path) -> None:
    """AC2: validated options, safe instrument association, dismiss without delete, retry without AI."""
    catalog: list[InstrumentRecord] = [
        _verified_instrument(isin="DE0000000017", symbol="EXMP.DE", venue="GER", currency="EUR", row=2),
        # Excluded candidates: unverified, wrong venue, wrong equity form.
        _verified_instrument(
            isin="DE0000000025", symbol="EXMP.DE", venue="GER", currency="EUR", verified_on=None, row=3,
        ),
        _verified_instrument(isin="US0000000011", symbol="EXMP", venue="NMS", currency="USD", row=4),
        _verified_instrument(
            isin="DE0000000033", symbol="EXMP.ADR", venue="GER", currency="EUR",
            equity_form=EquityForm.ADR, row=5,
        ),
    ]
    harness = RoutesHarness(tmp_path, instrument_provider=lambda: catalog)
    assert harness.store is not None
    saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="conflict-run",
    )
    rid = saved.report.report_id
    _mark_intent_failed(harness.store, saved.intent.intent_id, error_code="partial_existing_instrument")

    owner, headers = harness.owner_client()
    detail = owner.get(f"/api/reports/{rid}").json()
    wl = detail["statuses"]["watchlist"]
    assert "Unvollständige" in wl["reason"]
    actions = {opt["action"]: opt for opt in wl["resolution_options"]}
    assert {"retry", "dismiss", "associate_instrument"}.issubset(actions)
    assert [c["instrument_id"] for c in actions["associate_instrument"]["candidates"]] == [
        "DE0000000017"
    ]

    # Unexpected Sheet-write fields like geprueft/cell are strictly rejected (422).
    bad = owner.post(
        f"/api/reports/{rid}/resolve",
        headers=headers,
        json={
            "action": "associate_instrument",
            "expected_version": 1,
            "instrument_id": "DE0000000017",
            "confirmed": True,
            "geprueft": "2026-10-31",
        },
    )
    assert bad.status_code == 422

    # Unverified or incompatible instruments are blocked (409).
    for rejected_id in ("DE0000000025", "US0000000011", "DE0000000033"):
        resp = owner.post(
            f"/api/reports/{rid}/resolve",
            headers=headers,
            json={
                "action": "associate_instrument",
                "expected_version": 1,
                "instrument_id": rejected_id,
                "confirmed": True,
            },
        )
        assert resp.status_code == 409

    # Duplicate verified listing tuple blocks both suggestion and explicit association (409).
    dup = _verified_instrument(
        isin="DE0000000041", symbol="EXMP.DE", venue="GER", currency="EUR",
        equity_form=EquityForm.ADR, row=6,
    )
    catalog.append(dup)
    try:
        dup_detail = owner.get(f"/api/reports/{rid}").json()["statuses"]["watchlist"]
        assert "associate_instrument" not in {opt["action"] for opt in dup_detail["resolution_options"]}
        assert owner.post(
            f"/api/reports/{rid}/resolve",
            headers=headers,
            json={
                "action": "associate_instrument",
                "expected_version": 1,
                "instrument_id": "DE0000000017",
                "confirmed": True,
            },
        ).status_code == 409
    finally:
        catalog.pop()

    # Valid explicit association links verified ID, preserves original_source, bumps version & queues R2.
    resolved = owner.post(
        f"/api/reports/{rid}/resolve",
        headers=headers,
        json={
            "action": "associate_instrument",
            "expected_version": 1,
            "instrument_id": "DE0000000017",
            "confirmed": True,
        },
    )
    assert resolved.status_code == 200
    body = resolved.json()
    assert body["version"] == 2
    assert body["identity"]["status"] == "verified"
    assert body["identity"]["verified_instrument_id"] == "DE0000000017"
    assert body["identity"]["original_source"] == "claude_import"
    assert body["watchlist"]["status"] == "pending"
    assert body["replica_op"]["op_type"] == "upsert"
    assert body["replica_op"]["status"] == "pending"

    # Retry on a retryable intent works without calling Claude; stale version conflicts (409).
    retry_saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(minutes=30),
        run_id="retry-run",
    )
    _mark_intent_failed(harness.store, retry_saved.intent.intent_id, retryable=True)
    stale = owner.post(
        f"/api/reports/{retry_saved.report.report_id}/retry",
        headers=headers,
        json={"expected_version": 9},
    )
    assert stale.status_code == 409
    retried = owner.post(
        f"/api/reports/{retry_saved.report.report_id}/retry",
        headers=headers,
        json={"expected_version": 1, "expected_intent_status": "retryable"},
    )
    assert retried.status_code == 200
    assert retried.json()["watchlist"]["status"] == "pending"
    assert len(harness.store.list_history().items) == 2

    # Dismiss cancels undispatched action while keeping report intact; dispatched refuses (409).
    dismissed = owner.post(
        f"/api/reports/{retry_saved.report.report_id}/resolve",
        headers=headers,
        json={"action": "dismiss", "expected_version": 1, "confirmed": True},
    )
    assert dismissed.status_code == 200
    assert dismissed.json()["watchlist"]["status"] == "cancelled"
    assert harness.store.get_report(retry_saved.report.report_id) is not None

    disp = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(minutes=10),
        run_id="disp-run",
    )
    _mark_intent_failed(harness.store, disp.intent.intent_id, dispatched=True)
    assert owner.post(
        f"/api/reports/{disp.report.report_id}/resolve",
        headers=headers,
        json={"action": "dismiss", "expected_version": 1, "confirmed": True},
    ).status_code == 409


def test_single_delete_missing_deleted_and_stale_version(tmp_path: Path) -> None:
    """AC3: single delete isolates sibling reports, queues pending R2 delete, returns 404/409."""
    harness = RoutesHarness(tmp_path)
    assert harness.store is not None
    first = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=2),
        run_id="del-1",
    )
    second = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="del-2",
    )
    owner, headers = harness.owner_client()

    # Confirmation required.
    assert owner.post(
        f"/api/reports/{first.report.report_id}/delete",
        headers=headers,
        json={"expected_version": 1, "confirmed": False},
    ).status_code == 422

    # Stale version -> 409.
    assert owner.post(
        f"/api/reports/{first.report.report_id}/delete",
        headers=headers,
        json={"expected_version": 99, "confirmed": True},
    ).status_code == 409

    # Valid delete removes only first report and queues content-free pending R2 delete.
    deleted = owner.post(
        f"/api/reports/{first.report.report_id}/delete",
        headers=headers,
        json={"expected_version": 1, "confirmed": True},
    )
    _assert_private_no_store(deleted)
    assert deleted.status_code == 200
    body = deleted.json()
    assert body["deleted"] is True
    assert body["replica_op"]["op_type"] == ReplicaOpType.DELETE.value
    assert body["replica_op"]["status"] == ReplicaOpStatus.PENDING.value
    assert body["cancelled_intent"]["status"] == WatchlistIntentStatus.CANCELLED.value
    assert harness.store.get_report(second.report.report_id) is not None

    # Missing, malformed and already-deleted IDs return 404.
    for target in (first.report.report_id, "f" * 32, "not-an-id"):
        assert owner.get(f"/api/reports/{target}").status_code == 404
        assert owner.post(
            f"/api/reports/{target}/delete",
            headers=headers,
            json={"expected_version": 1, "confirmed": True},
        ).status_code == 404


def test_removal_decision_keep_dismiss_delete_and_guards(tmp_path: Path) -> None:
    """AC3 & AC5: owner-only keep/dismiss/delete bound to exact set, versions and second check."""
    check_state = {"value": "absent"}

    def checker(_identity_key: str) -> MembershipRecheckResult:
        return MembershipRecheckResult(state=check_state["value"])

    harness = RoutesHarness(tmp_path, membership_checker=checker)
    assert harness.store is not None
    r1 = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=3),
        run_id="rem-1",
    )
    r2 = _save_report(
        harness.store,
        origin=ReportOrigin.WEB_ASSESSMENT,
        archived_at=FIXED_NOW - timedelta(hours=2),
        run_id="rem-2",
    )
    harness.store.apply_membership_observation(
        present=(("tuple:EXMP.DE:GER:EUR", "tuple", None, "EXMP.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=40),
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:EXMP.DE:GER:EUR",),
        observed_at=FIXED_NOW - timedelta(minutes=20),
    )
    # Save a third report AFTER the removal question was created: must never be included!
    r3_later = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(minutes=5),
        run_id="rem-3-later",
    )
    owner, headers = harness.owner_client()

    listed = owner.get("/api/reports/removal-decisions")
    _assert_private_no_store(listed)
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == 1
    q = items[0]
    expected_ids = sorted([r1.report.report_id, r2.report.report_id])
    assert q["affected_report_ids"] == expected_ids
    assert all(isinstance(item.get("name"), str) and item["name"] for item in q["affected_reports"])
    assert r3_later.report.report_id not in q["affected_report_ids"]
    assert q["can_delete"] is True

    # Dismiss defers across restart without deleting reports.
    dismiss = owner.post(
        f"/api/reports/removal-decisions/{q['question_id']}",
        headers=headers,
        json={
            "action": "dismiss",
            "membership_loss_key": q["membership_loss_key"],
            "report_ids": expected_ids,
            "confirmed": True,
        },
    )
    assert dismiss.status_code == 200
    assert dismiss.json()["deferred"] is True
    harness.build_app()
    owner, headers = harness.owner_client()
    assert owner.get("/api/reports/removal-decisions").json()["items"] == []
    deferred_list = owner.get(
        "/api/reports/removal-decisions", params={"include_deferred": "true"},
    ).json()["items"]
    assert len(deferred_list) == 1 and deferred_list[0]["deferred"] is True

    # Re-added, ambiguous or stale second check blocks destructive delete (409).
    versions = {r1.report.report_id: 1, r2.report.report_id: 1}
    for bad_state in ("present", "ambiguous", "stale", "unavailable"):
        check_state["value"] = bad_state
        blocked = owner.post(
            f"/api/reports/removal-decisions/{q['question_id']}",
            headers=headers,
            json={
                "action": "delete",
                "membership_loss_key": q["membership_loss_key"],
                "report_ids": expected_ids,
                "versions": versions,
                "confirmed": True,
            },
        )
        assert blocked.status_code == 409

    # Including the later report absent at confirmation is rejected (409).
    check_state["value"] = "absent"
    extra = owner.post(
        f"/api/reports/removal-decisions/{q['question_id']}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q["membership_loss_key"],
            "report_ids": sorted([*expected_ids, r3_later.report.report_id]),
            "versions": {**versions, r3_later.report.report_id: 1},
            "confirmed": True,
        },
    )
    assert extra.status_code == 409

    # Stale version blocks delete (409).
    assert owner.post(
        f"/api/reports/removal-decisions/{q['question_id']}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q["membership_loss_key"],
            "report_ids": expected_ids,
            "versions": {r1.report.report_id: 2, r2.report.report_id: 1},
            "confirmed": True,
        },
    ).status_code == 409

    # Exact confirmed delete removes only r1 & r2, queues pending R2 deletes, leaves r3 intact!
    deleted = owner.post(
        f"/api/reports/removal-decisions/{q['question_id']}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q["membership_loss_key"],
            "report_ids": expected_ids,
            "versions": versions,
            "confirmed": True,
        },
    )
    assert deleted.status_code == 200
    body = deleted.json()
    assert sorted(body["deleted_report_ids"]) == expected_ids
    assert len(body["replica_ops"]) == 2
    assert all(op["op_type"] == "delete" and op["status"] == "pending" for op in body["replica_ops"])
    assert harness.store.get_report(r1.report.report_id) is None
    assert harness.store.get_report(r2.report.report_id) is None
    assert harness.store.get_report(r3_later.report.report_id) is not None
    assert harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING) == ()

    # Keep flow on a second loss event clears question without data loss and replays idempotently.
    keep_rep = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(minutes=2),
        run_id="keep-run",
        symbol="KEEP.DE",
        venue="GER",
        currency="EUR",
    )
    harness.store.apply_membership_observation(
        present=(("tuple:KEEP.DE:GER:EUR", "tuple", None, "KEEP.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW,
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:KEEP.DE:GER:EUR",),
        observed_at=FIXED_NOW + timedelta(minutes=5),
    )
    keep_q = harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING)[0]
    keep_resp = owner.post(
        f"/api/reports/removal-decisions/{keep_q.question_id}",
        headers=headers,
        json={
            "action": "keep",
            "membership_loss_key": keep_q.membership_loss_key,
            "report_ids": [keep_rep.report.report_id],
            "confirmed": True,
        },
    )
    assert keep_resp.status_code == 200
    assert keep_resp.json()["created"] is True
    assert harness.store.get_report(keep_rep.report.report_id) is not None
    replay = owner.post(
        f"/api/reports/removal-decisions/{keep_q.question_id}",
        headers=headers,
        json={
            "action": "keep",
            "membership_loss_key": keep_q.membership_loss_key,
            "report_ids": [keep_rep.report.report_id],
            "confirmed": True,
        },
    )
    assert replay.status_code == 200 and replay.json()["created"] is False


def test_local_ambiguity_blocks_removal_delete_and_gets_do_not_write(tmp_path: Path) -> None:
    """AC3 & AC5: ambiguous local PRESENT sibling blocks delete; GETs cause zero DB writes."""
    harness = RoutesHarness(tmp_path)
    assert harness.store is not None
    saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="amb-run",
        symbol="DUPL.DE",
        venue="GER",
        currency="EUR",
    )
    harness.store.apply_membership_observation(
        present=(("tuple:DUPL.DE:GER:EUR", "tuple", None, "DUPL.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=30),
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:DUPL.DE:GER:EUR",),
        observed_at=FIXED_NOW - timedelta(minutes=10),
    )
    # Add an ambiguous PRESENT sibling sharing the exact symbol under an ISIN key.
    harness.store.apply_membership_observation(
        present=(("isin:DE0000000099", "isin", "DE0000000099", "DUPL.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=5),
    )
    q = harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING)[0]
    owner, headers = harness.owner_client()

    db_path = harness.store_dir / "analysis_reports.sqlite3"
    before_bytes = db_path.read_bytes()
    assert owner.get("/api/reports").status_code == 200
    assert owner.get(f"/api/reports/{saved.report.report_id}").status_code == 200
    items = owner.get("/api/reports/removal-decisions").json()["items"]
    assert items[0]["membership_ambiguous"] is True
    assert items[0]["can_delete"] is False
    assert db_path.read_bytes() == before_bytes

    blocked = owner.post(
        f"/api/reports/removal-decisions/{q.question_id}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q.membership_loss_key,
            "report_ids": [saved.report.report_id],
            "versions": {saved.report.report_id: 1},
            "confirmed": True,
        },
    )
    assert blocked.status_code == 409
    assert harness.store.get_report(saved.report.report_id) is not None


def test_provider_failures_resolved_question_and_verified_overwrite_guard(tmp_path: Path) -> None:
    """Checker/catalog OSError fail closed safely; non-pending delete and verified overwrite conflict."""
    checker_calls = 0

    def failing_checker(_identity_key: str) -> MembershipRecheckResult:
        nonlocal checker_calls
        checker_calls += 1
        raise OSError("sheet timeout")

    def failing_catalog() -> list[InstrumentRecord]:
        raise OSError("catalog timeout")

    harness = RoutesHarness(
        tmp_path,
        membership_checker=failing_checker,
        instrument_provider=failing_catalog,
    )
    assert harness.store is not None
    saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(hours=1),
        run_id="err-guard-run",
        symbol="ERRG.DE",
        venue="GER",
        currency="EUR",
    )
    rid = saved.report.report_id
    owner, headers = harness.owner_client()

    # Catalog OSError must not hide report detail; associate_instrument returns 503 catalog error.
    detail = owner.get(f"/api/reports/{rid}")
    assert detail.status_code == 200
    assert detail.json()["statuses"]["local"]["status"] == "saved"
    resolve_err = owner.post(
        f"/api/reports/{rid}/resolve",
        headers=headers,
        json={
            "action": "associate_instrument",
            "expected_version": 1,
            "instrument_id": "DE0000000017",
            "confirmed": True,
        },
    )
    assert resolve_err.status_code == 503
    assert "Instrumentenkatalog" in resolve_err.json()["detail"]

    # Membership checker OSError keeps GET readable (can_delete=False) and blocks POST delete with 409.
    harness.store.apply_membership_observation(
        present=(("tuple:ERRG.DE:GER:EUR", "tuple", None, "ERRG.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=FIXED_NOW - timedelta(minutes=30),
    )
    harness.store.apply_membership_observation(
        present=(),
        absent_keys=("tuple:ERRG.DE:GER:EUR",),
        observed_at=FIXED_NOW - timedelta(minutes=10),
    )
    q = harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING)[0]
    decisions = owner.get("/api/reports/removal-decisions")
    assert decisions.status_code == 200
    item = decisions.json()["items"][0]
    assert item["can_delete"] is False
    assert item["membership_state"] == "unavailable"
    blocked = owner.post(
        f"/api/reports/removal-decisions/{q.question_id}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q.membership_loss_key,
            "report_ids": [rid],
            "versions": {rid: 1},
            "confirmed": True,
        },
    )
    assert blocked.status_code == 409
    assert "Watchlist-Zugehörigkeit" in blocked.json()["detail"]

    # After resolving with keep, DELETE returns 409 "nicht mehr offen" without invoking checker.
    assert owner.post(
        f"/api/reports/removal-decisions/{q.question_id}",
        headers=headers,
        json={
            "action": "keep",
            "membership_loss_key": q.membership_loss_key,
            "report_ids": [rid],
            "confirmed": True,
        },
    ).status_code == 200
    calls_before = checker_calls
    resolved_delete = owner.post(
        f"/api/reports/removal-decisions/{q.question_id}",
        headers=headers,
        json={
            "action": "delete",
            "membership_loss_key": q.membership_loss_key,
            "report_ids": [rid],
            "versions": {rid: 1},
            "confirmed": True,
        },
    )
    assert resolved_delete.status_code == 409
    assert "nicht mehr offen" in resolved_delete.json()["detail"]
    assert checker_calls == calls_before

    # Dispatched/cancelled intent refuses associate_instrument with 409 even when catalog is unavailable.
    assert owner.post(
        f"/api/reports/{rid}/resolve",
        headers=headers,
        json={"action": "dismiss", "expected_version": 1, "confirmed": True},
    ).status_code == 200
    assert owner.post(
        f"/api/reports/{rid}/resolve",
        headers=headers,
        json={
            "action": "associate_instrument",
            "expected_version": 1,
            "instrument_id": "DE0000000017",
            "confirmed": True,
        },
    ).status_code == 409

    # Overwriting an already-verified report with a different instrument is rejected (409).
    catalog = [
        _verified_instrument(isin="DE0000000017", symbol="OVWR.DE", venue="GER", currency="EUR", row=2),
        _verified_instrument(isin="DE0000000099", symbol="OVWR.DE", venue="GER", currency="EUR", row=3),
    ]
    h2 = RoutesHarness(tmp_path / "ovwr", instrument_provider=lambda: catalog[:1])
    assert h2.store is not None
    ov = _save_report(
        h2.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW - timedelta(minutes=5),
        run_id="ovwr-run",
        symbol="OVWR.DE",
        venue="GER",
        currency="EUR",
    )
    owner2, headers2 = h2.owner_client()
    assert owner2.post(
        f"/api/reports/{ov.report.report_id}/resolve",
        headers=headers2,
        json={
            "action": "associate_instrument",
            "expected_version": 1,
            "instrument_id": "DE0000000017",
            "confirmed": True,
        },
    ).status_code == 200
    h2.instrument_provider = lambda: catalog[1:]
    h2.build_app()
    owner2, headers2 = h2.owner_client()
    overwrite = owner2.post(
        f"/api/reports/{ov.report.report_id}/resolve",
        headers=headers2,
        json={
            "action": "associate_instrument",
            "expected_version": 2,
            "instrument_id": "DE0000000099",
            "confirmed": True,
        },
    )
    assert overwrite.status_code == 409
    assert "bereits mit einem anderen geprüften Instrument" in overwrite.json()["detail"]
