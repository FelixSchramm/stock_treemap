"""Offline tests for Claude analysis report import preview and confirm (#542).

Reuses the fake OIDC provider from ``test_report_access`` with an isolated
``SqliteAnalysisReportStore`` under ``tmp_path``, fixed clocks far from wall time
and the synthetic v1 example document. No live network, model calls or real data.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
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

from portfolio_dashboard.analysis_report import MAX_REPORT_BYTES, ReportOrigin
from portfolio_dashboard.analysis_report_store import (
    ReportKeyLookup,
    ReportStoreError,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web import report_access as ra
from portfolio_dashboard.web import report_import as ri
from portfolio_dashboard.web.server import create_app

EXAMPLE_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "analysis_report_v1.example.json"
)
PREVIEW_URL = ri.IMPORT_PREVIEW_PATH
CONFIRM_URL = ri.IMPORT_CONFIRM_PATH


def _synthetic_export() -> dict[str, object]:
    """Load a fresh copy of the repository's synthetic v1 report example."""
    return copy.deepcopy(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        ("0", "EUR", "0,00 EUR"),
        ("1234.5", "CHF", "1.234,50 CHF"),
        ("1250000000000", "USD", "1,25 Bio. USD"),
        ("0.005", "EUR/share", "0,005 EUR je Aktie"),
        ("0.00004", "EUR/share", "0,00004 EUR je Aktie"),
        ("-0.00004", "fraction", "-0,004 %"),
        ("-0.004", "EUR", "-0,004 EUR"),
        ("1e100", "EUR/share", "10" + ".000" * 33 + ",00 EUR je Aktie"),
    ],
)
def test_report_value_label_edge_amounts(value: str, unit: str, expected: str) -> None:
    """Keep the original currency and support zero and the full valid magnitude range."""
    assert ri._report_value_label(Decimal(value), unit) == expected


def _store_counts(store: SqliteAnalysisReportStore) -> tuple[int, int, int]:
    """Return ``(active_reports, watchlist_intents, replica_ops)`` counts."""
    return (
        len(store.list_history().items),
        len(store.list_intents()),
        len(store.list_replica_ops()),
    )


def _chunked(data: bytes, chunk_size: int = 16 * 1024) -> Iterator[bytes]:
    """Yield ``data`` in chunks so httpx streams without a Content-Length header."""
    for start in range(0, len(data), chunk_size):
        yield data[start : start + chunk_size]


class ImportHarness:
    """Isolated FastAPI app with fake OIDC login, real SQLite store and fixed clock."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        writer_enabled: bool = True,
        with_store: bool = True,
        demo: bool = False,
        custom_store: object | None = None,
    ) -> None:
        self.now = FIXED_NOW
        self.idp = FakeOidcProvider(lambda: self.now)
        self.store: SqliteAnalysisReportStore | None = None
        if custom_store is not None:
            report_store = custom_store
        elif with_store:
            store_dir = tmp_path / "reports"
            store_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.store = SqliteAnalysisReportStore(
                store_dir / "analysis_reports.sqlite3",
                clock=lambda: self.now,
            )
            report_store = self.store
        else:
            report_store = None

        if demo:
            source = SnapshotSource.from_demo()
            access_cfg = None
        else:
            snap_dir = tmp_path / "snapshot"
            copy_demo_snapshot(snap_dir)
            source = SnapshotSource.from_dir(snap_dir)
            access_cfg = ra.ReportAccessConfig(
                enabled=True,
                writer_enabled=writer_enabled,
                oidc=ra.ReportOidcConfig(
                    issuer=ISSUER,
                    owner_subject=OWNER_SUB,
                    client_id=CLIENT_ID,
                    client_secret=CLIENT_SECRET,
                    origin=ORIGIN,
                ),
                http_transport=self.idp.transport,
            )
        self.app = create_app(
            source,
            adhoc=None,
            report_access=access_cfg,
            report_store=report_store,  # type: ignore[arg-type]
            clock=lambda: self.now,
        )
        self.client = TestClient(
            self.app,
            base_url=ORIGIN,
            client=(TAILNET, 50000),
        )
        self.csrf: str | None = None

    def login(self, *, subject: str = OWNER_SUB, code: str = "synthetic-code-1") -> str:
        """Run a full offline OIDC login flow and cache the resulting CSRF token."""
        self.idp.subject = subject
        login_resp = self.client.get(
            f"{ra.REPORTS_AUTH_PREFIX}/login",
            headers={"Host": HOST},
            follow_redirects=False,
        )
        assert login_resp.status_code == 302
        location = login_resp.headers["location"]
        self.idp.register_code(code, location)
        from urllib.parse import parse_qs, urlsplit

        state = parse_qs(urlsplit(location).query)["state"][0]
        callback = self.client.get(
            ra.DEFAULT_CALLBACK_PATH,
            params={"code": code, "state": state},
            headers={"Host": HOST},
        )
        assert callback.status_code == 200
        self.csrf = callback.json()["csrf_token"]
        return self.csrf

    def headers(self, *, csrf: str | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
        """Build standard trusted same-origin JSON headers."""
        base = {
            "Host": HOST,
            "Origin": ORIGIN,
            "Content-Type": "application/json",
        }
        token = self.csrf if csrf is None else csrf
        if token is not None:
            base[CSRF] = token
        if extra:
            base.update(extra)
        return base

    def preview(self, payload: dict[str, object] | bytes | str, **kwargs):
        """Send ``POST /api/reports/import/preview``."""
        headers = kwargs.pop("headers", self.headers())
        if isinstance(payload, dict):
            return self.client.post(PREVIEW_URL, json=payload, headers=headers, **kwargs)
        return self.client.post(PREVIEW_URL, content=payload, headers=headers, **kwargs)

    def confirm(self, payload: dict[str, object] | bytes | str, **kwargs):
        """Send ``POST /api/reports/import/confirm``."""
        headers = kwargs.pop("headers", self.headers())
        if isinstance(payload, dict):
            return self.client.post(CONFIRM_URL, json=payload, headers=headers, **kwargs)
        return self.client.post(CONFIRM_URL, content=payload, headers=headers, **kwargs)

    def advance(self, delta: timedelta) -> None:
        """Advance the injected UTC clock."""
        self.now = self.now + delta


def test_preview_shows_required_details_and_cancellation_has_no_effect(tmp_path: Path) -> None:
    """AC1: Preview exposes all review fields and creates no report, intent or replica op."""
    h = ImportHarness(tmp_path)
    h.login()
    export = _synthetic_export()
    assert h.store is not None
    assert _store_counts(h.store) == (0, 0, 0)

    resp = h.preview(export)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-type"] == "application/json"

    body = resp.json()
    assert body["origin"] == ReportOrigin.CLAUDE_IMPORT.value
    assert body["name"] == export["listing"]["name"]  # type: ignore[index]
    assert body["listing"]["symbol"] == "BSAG.DE"
    assert body["listing"]["venue"] == "GER"
    assert body["listing"]["currency"] == "EUR"
    assert body["listing"]["identity_status"] == "provisional"
    assert body["completed_at"] == export["completed_at"]
    assert body["as_of"] == export["as_of"]
    assert body["summary"] == export["summary"]
    assert body["opportunities"] == export["opportunities"]
    assert body["risks"] == export["risks"]
    assert len(body["sources"]) == len(export["sources"])  # type: ignore[arg-type]
    assert body["metrics"]["last_close"]["value"] == "124.5"
    assert body["metrics"]["last_close"]["unit"] == "EUR/share"
    assert body["dcf_origin"] == export["scenarios"]["origin"]  # type: ignore[index]
    assert body["scenarios"]["status"] == "available"
    assert body["watchlist_effect"]["action"] == "enqueue_membership_intent"
    assert body["watchlist_effect"]["creates_report"] is True
    assert body["watchlist_effect"]["creates_intent"] is True
    assert body["watchlist_effect"]["creates_replica_op"] is True
    assert body["watchlist_effect"]["identity_status"] == "provisional"
    assert datetime.fromisoformat(body["expires_at"]) == FIXED_NOW + timedelta(minutes=10)
    assert len(body["preview_token"]) == 43

    # Dropping (cancelling) the preview must not create any durable record or action.
    assert _store_counts(h.store) == (0, 0, 0)


def test_confirm_replay_conflict_and_deleted_replay(tmp_path: Path) -> None:
    """AC2: Exact confirm saves once; replay returns same IDs; changed data conflicts."""
    h = ImportHarness(tmp_path)
    h.login()
    export = _synthetic_export()
    assert h.store is not None

    prev = h.preview(export).json()
    assert _store_counts(h.store) == (0, 0, 0)

    # Confirm near the end of the 10-minute window.
    h.advance(timedelta(minutes=9, seconds=59))
    first = h.confirm(
        {"preview_token": prev["preview_token"], "confirmed": True, "report": export}
    )
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["created"] is True
    assert first_body["origin"] == "claude_import"
    assert first_body["identity_status"] == "provisional"
    assert first_body["archived_at"] == h.now.isoformat()
    assert first_body["watchlist_intent"]["status"] == "pending"
    assert first_body["replica_op"]["status"] == "pending"
    assert first_body["replica_op"]["op_type"] == "upsert"
    assert _store_counts(h.store) == (1, 1, 1)

    # Replay the exact confirmed import within the preview window.
    replay = h.confirm(
        {"preview_token": prev["preview_token"], "confirmed": True, "report": export}
    )
    assert replay.status_code == 200
    replay_body = replay.json()
    assert replay_body["created"] is False
    assert replay_body["report_id"] == first_body["report_id"]
    assert replay_body["archived_at"] == first_body["archived_at"]
    assert replay_body["watchlist_intent"] == first_body["watchlist_intent"]
    assert replay_body["replica_op"] == first_body["replica_op"]
    assert _store_counts(h.store) == (1, 1, 1)

    # Re-previewing identical data marks replay without mutating state.
    repreview = h.preview(export).json()
    assert repreview["watchlist_effect"]["action"] == "unchanged_replay"
    assert repreview["watchlist_effect"]["creates_report"] is False
    assert repreview["watchlist_effect"]["existing_report_id"] == first_body["report_id"]
    assert _store_counts(h.store) == (1, 1, 1)

    # Reusing the same run_id with changed data shows conflict and refuses commit (409).
    changed = copy.deepcopy(export)
    changed["summary"][0]["text"] = "Geänderte Zusammenfassung für denselben Lauf."  # type: ignore[index]
    conflict_prev = h.preview(changed).json()
    assert conflict_prev["watchlist_effect"]["action"] == "conflict"
    assert conflict_prev["watchlist_effect"]["creates_report"] is False
    conflict_resp = h.confirm(
        {
            "preview_token": conflict_prev["preview_token"],
            "confirmed": True,
            "report": changed,
        }
    )
    assert conflict_resp.status_code == 409
    assert _store_counts(h.store) == (1, 1, 1)

    # Neither the original nor a changed payload can recreate a deleted run.
    h.store.delete_report(first_body["report_id"])
    counts_after_delete = _store_counts(h.store)
    assert counts_after_delete == (0, 1, 2)
    for candidate in (export, changed):
        deleted_preview = h.preview(candidate)
        assert deleted_preview.status_code == 200
        deleted_body = deleted_preview.json()
        deleted_effect = deleted_body["watchlist_effect"]
        assert deleted_effect == {
            "action": "deleted_replay",
            "creates_report": False,
            "creates_intent": False,
            "creates_replica_op": False,
            "identity_status": None,
            "existing_report_id": None,
            "note": str(ReportStoreError("deleted_replay")),
        }
        assert deleted_body["summary"] == candidate["summary"]
        assert _store_counts(h.store) == counts_after_delete
        deleted_confirm = h.confirm(
            {"preview_token": deleted_body["preview_token"], "confirmed": True, "report": candidate}
        )
        assert deleted_confirm.status_code == 409
        assert deleted_confirm.json() == {"detail": deleted_effect["note"]}
        assert _store_counts(h.store) == counts_after_delete


def test_confirm_accepts_blocked_dcf_and_keeps_server_origin(tmp_path: Path) -> None:
    """Blocked DCF (unavailable) imports cleanly and server ignores scenarios.origin claim."""
    h = ImportHarness(tmp_path)
    h.login()
    export = _synthetic_export()
    export["scenarios"] = {
        "status": "unavailable",
        "origin": "web_assessment",
        "reason": "Freier Cashflow nicht belastbar; DCF blockiert.",
        "source_ids": ["src-annual-report"],
        "as_of": "2026-10-30",
    }
    assert h.store is not None

    prev_resp = h.preview(export)
    assert prev_resp.status_code == 200
    prev = prev_resp.json()
    assert prev["origin"] == "claude_import"
    assert prev["dcf_origin"] == "web_assessment"
    assert prev["scenarios"]["status"] == "unavailable"
    assert prev["scenarios"]["reason"] == "Freier Cashflow nicht belastbar; DCF blockiert."
    assert _store_counts(h.store) == (0, 0, 0)

    confirm = h.confirm(
        {"preview_token": prev["preview_token"], "confirmed": True, "report": export}
    )
    assert confirm.status_code == 200
    assert confirm.json()["origin"] == "claude_import"
    stored = h.store.get_report(confirm.json()["report_id"])
    assert stored is not None
    assert stored.ingested.origin is ReportOrigin.CLAUDE_IMPORT
    assert _store_counts(h.store) == (1, 1, 1)


def test_tampered_expired_missing_confirm_and_foreign_preview_refused(tmp_path: Path) -> None:
    """AC3: Missing confirmation, tampered payload, expired and cross-user previews cannot commit."""
    h = ImportHarness(tmp_path)
    h.login()
    export = _synthetic_export()
    assert h.store is not None
    prev = h.preview(export).json()
    token = prev["preview_token"]

    # Missing or non-True confirmation.
    for body in (
        {"preview_token": token, "report": export},
        {"preview_token": token, "confirmed": False, "report": export},
        {"preview_token": token, "confirmed": "true", "report": export},
        {"preview_token": token, "confirmed": 1, "report": export},
        {"preview_token": "not-a-valid-token", "confirmed": True, "report": export},
        {"preview_token": "A" * 43, "confirmed": True, "report": export},
    ):
        resp = h.confirm(body)
        assert resp.status_code in (403, 422)
        assert _store_counts(h.store) == (0, 0, 0)

    # Tampered payload after preview.
    tampered = copy.deepcopy(export)
    tampered["listing"]["name"] = "Manipulierte Gesellschaft"  # type: ignore[index]
    tampered_resp = h.confirm({"preview_token": token, "confirmed": True, "report": tampered})
    assert tampered_resp.status_code == 409
    assert _store_counts(h.store) == (0, 0, 0)

    # Cross-user replay check: foreign owner_ref is denied without deleting original preview.
    preview_store = ri.ImportPreviewStore(clock=lambda: h.now)
    owner_ref = compute_owner_ref(ISSUER, OWNER_SUB)
    other_ref = compute_owner_ref(ISSUER, OTHER_SUB)
    owned_token, _ = preview_store.create(owner_ref=owner_ref, payload_sha256="a" * 64)
    with pytest.raises(ri._ImportHttpError) as exc_info:
        preview_store.verify(owned_token, owner_ref=other_ref, payload_sha256="a" * 64)
    assert exc_info.value.status_code == 403
    # Original owner's preview remains intact.
    preview_store.verify(owned_token, owner_ref=owner_ref, payload_sha256="a" * 64)

    # Expired preview at exact +10 minutes cannot commit.
    h.advance(timedelta(minutes=10))
    expired_resp = h.confirm({"preview_token": token, "confirmed": True, "report": export})
    assert expired_resp.status_code == 403
    assert _store_counts(h.store) == (0, 0, 0)


def test_cross_user_route_replay_denied_on_owner_rotation(tmp_path: Path) -> None:
    """AC3: A preview issued to one owner cannot be confirmed after switching session owner."""
    h = ImportHarness(tmp_path)
    h.login(subject=OWNER_SUB)
    export = _synthetic_export()
    assert h.store is not None
    prev = h.preview(export).json()

    # Rotate configured owner identity to a different subject and log in as that user.
    assert h.app.state.report_access.config.oidc is not None
    old_oidc = h.app.state.report_access.config.oidc
    new_oidc = ra.ReportOidcConfig(
        issuer=old_oidc.issuer,
        owner_subject=OTHER_SUB,
        client_id=old_oidc.client_id,
        client_secret=old_oidc.client_secret,
        origin=old_oidc.origin,
    )
    h.app.state.report_access.config = ra.ReportAccessConfig(
        enabled=True,
        writer_enabled=True,
        oidc=new_oidc,
        http_transport=h.idp.transport,
    )
    h.login(subject=OTHER_SUB, code="synthetic-code-other")

    resp = h.confirm({"preview_token": prev["preview_token"], "confirmed": True, "report": export})
    assert resp.status_code == 403
    assert _store_counts(h.store) == (0, 0, 0)


def test_preview_store_evicts_oldest_when_full() -> None:
    """Preview store stays strictly bounded at max_previews."""
    now = FIXED_NOW
    store = ri.ImportPreviewStore(clock=lambda: now, max_previews=2)
    t1, _ = store.create(owner_ref="owner-1", payload_sha256="1" * 64)
    t2, _ = store.create(owner_ref="owner-1", payload_sha256="2" * 64)
    t3, _ = store.create(owner_ref="owner-1", payload_sha256="3" * 64)
    with pytest.raises(ri._ImportHttpError) as exc_info:
        store.verify(t1, owner_ref="owner-1", payload_sha256="1" * 64)
    assert exc_info.value.status_code == 403
    store.verify(t2, owner_ref="owner-1", payload_sha256="2" * 64)
    store.verify(t3, owner_ref="owner-1", payload_sha256="3" * 64)


def test_auth_boundaries_and_feature_gates(tmp_path: Path) -> None:
    """Protected routes enforce private peer, host, session, CSRF, writer switch and demo off."""
    h = ImportHarness(tmp_path)
    export = _synthetic_export()
    assert h.store is not None

    # No session cookie -> 401.
    assert h.preview(export, headers={"Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"}).status_code == 401

    # Public client IP -> 403.
    public_client = TestClient(h.app, base_url=ORIGIN, client=("203.0.113.10", 50000))
    assert public_client.post(PREVIEW_URL, json=export, headers={"Host": HOST, "Origin": ORIGIN}).status_code == 403

    # Proxy header -> 403.
    h.login()
    assert h.preview(export, headers=h.headers(extra={"X-Forwarded-For": "100.64.0.9"})).status_code == 403

    # Untrusted Host -> 403.
    assert h.preview(export, headers=h.headers(extra={"Host": "evil.example"})).status_code == 403

    # Wrong Origin -> 403.
    assert h.preview(export, headers=h.headers(extra={"Origin": "https://evil.example"})).status_code == 403

    # Missing / wrong CSRF header -> 403.
    assert h.preview(export, headers=h.headers(csrf="wrong")).status_code == 403
    no_csrf = h.headers()
    no_csrf.pop(CSRF)
    assert h.preview(export, headers=no_csrf).status_code == 403
    assert _store_counts(h.store) == (0, 0, 0)

    # Writer disabled -> 503.
    h_ro = ImportHarness(tmp_path / "ro", writer_enabled=False)
    h_ro.login()
    assert h_ro.preview(export).status_code == 503
    assert h_ro.confirm({"preview_token": "A" * 43, "confirmed": True, "report": export}).status_code == 503

    # Missing report store -> 503.
    h_nostore = ImportHarness(tmp_path / "ns", with_store=False)
    h_nostore.login()
    assert h_nostore.preview(export).status_code == 503
    assert h_nostore.confirm({"preview_token": "A" * 43, "confirmed": True, "report": export}).status_code == 503

    # Demo mode never mounts report import routes -> 404.
    h_demo = ImportHarness(tmp_path / "demo", demo=True)
    assert h_demo.client.post(PREVIEW_URL, json=export, headers={"Host": HOST}).status_code == 404
    assert h_demo.client.post(CONFIRM_URL, json=export, headers={"Host": HOST}).status_code == 404


def test_chunked_oversize_content_type_and_utf8_limits(tmp_path: Path) -> None:
    """AC3: 256 KiB streaming cap rejects chunked uploads without Content-Length with 413."""
    h = ImportHarness(tmp_path)
    h.login()
    assert h.store is not None

    oversized = b"{" + (b" " * MAX_REPORT_BYTES) + b"}"
    assert len(oversized) > MAX_REPORT_BYTES

    # Streamed chunked upload without Content-Length header to both endpoints.
    headers = h.headers()
    assert "content-length" not in {k.lower() for k in headers}
    r_prev = h.preview(_chunked(oversized), headers=headers)
    assert r_prev.status_code == 413
    r_conf = h.confirm(_chunked(oversized), headers=headers)
    assert r_conf.status_code == 413

    # Explicit oversized Content-Length header.
    r_len = h.preview(b"{}", headers=h.headers(extra={"Content-Length": str(MAX_REPORT_BYTES + 1)}))
    assert r_len.status_code == 413

    # Malformed Content-Length header.
    r_bad_len = h.preview(b"{}", headers=h.headers(extra={"Content-Length": "abc"}))
    assert r_bad_len.status_code == 400

    # Wrong Content-Type and non-UTF-8 charset.
    assert h.preview(b"{}", headers=h.headers(extra={"Content-Type": "text/plain"})).status_code == 415
    assert h.preview(b"{}", headers=h.headers(extra={"Content-Type": "application/json; charset=latin-1"})).status_code == 415

    # Invalid UTF-8 bytes.
    r_utf8 = h.preview(b"\xff\xfe\x00")
    assert r_utf8.status_code == 422
    assert _store_counts(h.store) == (0, 0, 0)


def test_fake_origin_forged_ids_duplicates_drafts_versions_links_and_citations(tmp_path: Path) -> None:
    """AC3/AC4: Fake origins, forged IDs, duplicates, drafts, bad versions/URLs/citations fail safely."""
    h = ImportHarness(tmp_path)
    h.login()
    assert h.store is not None
    base = _synthetic_export()

    # Fake web origin and forged server IDs at top level of /preview.
    for extra_key, extra_val in (
        ("origin", "web_assessment"),
        ("report_id", "a" * 32),
        ("archived_at", "2026-10-31T14:25:00+00:00"),
        ("owner_ref", "synthetic"),
        ("untrusted_probe_key", "value"),
    ):
        forged = copy.deepcopy(base)
        forged[extra_key] = extra_val
        resp = h.preview(forged)
        assert resp.status_code == 422
        assert resp.json()["errors"][0]["code"] == "unexpected_field"
        assert resp.json()["errors"][0]["field"] == ""
        assert extra_key not in resp.text

    # Unknown nested field name must not be echoed either.
    nested_unknown = copy.deepcopy(base)
    nested_unknown["listing"]["secret_nested_key"] = "value"  # type: ignore[index]
    nested_unknown_resp = h.preview(nested_unknown)
    assert nested_unknown_resp.status_code == 422
    assert nested_unknown_resp.json()["errors"][0]["code"] == "unexpected_field"
    assert nested_unknown_resp.json()["errors"][0]["field"] == ""
    assert "secret_nested_key" not in nested_unknown_resp.text

    # Forged field in /confirm envelope must not echo untrusted key name.
    prev = h.preview(base).json()
    forged_confirm = h.confirm(
        {
            "preview_token": prev["preview_token"],
            "confirmed": True,
            "origin": "web_assessment",
            "report": base,
        }
    )
    assert forged_confirm.status_code == 422
    assert forged_confirm.json()["errors"][0]["code"] == "unexpected_field"
    assert forged_confirm.json()["errors"][0]["field"] == ""
    assert "origin" not in forged_confirm.text

    # Duplicate JSON keys (including attacker-controlled key not echoed in response).
    raw_dup_preview = '{"<script>x</script>":1,"<script>x</script>":2}'
    dup_resp = h.preview(raw_dup_preview)
    assert dup_resp.status_code == 422
    assert dup_resp.json()["errors"][0]["code"] == "duplicate_key"
    assert "<script>" not in dup_resp.text
    assert dup_resp.json()["errors"][0]["field"] == ""

    raw_dup_confirm = (
        f'{{"preview_token":"{prev["preview_token"]}","confirmed":true,"confirmed":false,"report":{{}}}}'
    )
    dup_conf = h.confirm(raw_dup_confirm)
    assert dup_conf.status_code == 422
    assert dup_conf.json()["errors"][0]["code"] == "duplicate_key"

    # Nested duplicate key and forged origin inside confirm's report are revalidated on commit.
    nested_dup_confirm = (
        f'{{"preview_token":"{prev["preview_token"]}","confirmed":true,'
        f'"report":{{"schema_version":1,"schema_version":1}}}}'
    )
    nested_dup_resp = h.confirm(nested_dup_confirm)
    assert nested_dup_resp.status_code == 422
    assert nested_dup_resp.json()["errors"][0]["code"] == "duplicate_key"

    forged_nested = copy.deepcopy(base)
    forged_nested["origin"] = "web_assessment"
    forged_nested_resp = h.confirm(
        {"preview_token": prev["preview_token"], "confirmed": True, "report": forged_nested}
    )
    assert forged_nested_resp.status_code == 422
    assert forged_nested_resp.json()["errors"][0]["code"] == "unexpected_field"

    # Partial drafts.
    no_metrics = copy.deepcopy(base)
    del no_metrics["metrics"]
    assert h.preview(no_metrics).status_code == 422

    empty_summary = copy.deepcopy(base)
    empty_summary["summary"] = []
    assert h.preview(empty_summary).status_code == 422

    partial_dcf = copy.deepcopy(base)
    del partial_dcf["scenarios"]["results"]["optimistic"]  # type: ignore[index]
    assert h.preview(partial_dcf).status_code == 422

    # Unsupported schema versions.
    for bad_version in (0, 2, "1", True):
        bad = copy.deepcopy(base)
        bad["schema_version"] = bad_version
        resp = h.preview(bad)
        assert resp.status_code == 422
        assert resp.json()["errors"][0]["code"] == "unsupported_schema_version"

    # Script URLs and insecure/credentialed URLs rejected without echoing raw URL.
    for bad_url in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "http://example.com/report",
        "https://user:pass@example.com/report",
    ):
        bad = copy.deepcopy(base)
        bad["sources"][2]["url"] = bad_url  # type: ignore[index]
        resp = h.preview(bad)
        assert resp.status_code == 422
        assert resp.json()["errors"][0]["code"] == "invalid_url"
        assert bad_url not in resp.text

    # Malformed citations (dangling, duplicate, empty).
    dangling = copy.deepcopy(base)
    dangling["summary"][0]["source_ids"] = ["does-not-exist"]  # type: ignore[index]
    assert h.preview(dangling).json()["errors"][0]["code"] == "dangling_source"

    dup_cite = copy.deepcopy(base)
    dup_cite["summary"][0]["source_ids"] = ["src-annual-report", "src-annual-report"]  # type: ignore[index]
    assert h.preview(dup_cite).json()["errors"][0]["code"] == "duplicate_source"

    empty_cite = copy.deepcopy(base)
    empty_cite["summary"][0]["source_ids"] = []  # type: ignore[index]
    assert h.preview(empty_cite).status_code == 422

    assert _store_counts(h.store) == (0, 0, 0)


def test_plain_text_escaped_on_wire_and_decimal_precision_preserved(tmp_path: Path) -> None:
    """AC4: HTML/JS-significant chars are wire-escaped while JSON plain text & decimals stay exact."""
    h = ImportHarness(tmp_path)
    h.login()
    export = _synthetic_export()
    xss_text = '<script>alert("xss")</script> & Umsatz > 10'
    export["listing"]["name"] = xss_text  # type: ignore[index]
    export["summary"][0]["text"] = xss_text  # type: ignore[index]
    export["sources"][0]["label"] = xss_text  # type: ignore[index]
    export["scenarios"]["results"]["base"]["value_per_share"] = 123.456789012345  # type: ignore[index]

    raw_export = json.dumps(export, ensure_ascii=False)
    resp = h.preview(raw_export)
    assert resp.status_code == 200
    assert "<script>" not in resp.text
    assert "</script>" not in resp.text
    assert "<" not in resp.text
    assert ">" not in resp.text
    assert "&" not in resp.text
    assert "\\u003cscript\\u003e" in resp.text

    body = resp.json()
    assert body["name"] == xss_text
    assert body["summary"][0]["text"] == xss_text
    assert body["sources"][0]["label"] == xss_text
    assert body["scenarios"]["results"]["base"]["value_per_share"] == "123.456789012345"

    # Confirmation response stays wire-safe too and stores exact plain text.
    conf = h.confirm(
        {"preview_token": body["preview_token"], "confirmed": True, "report": export}
    )
    assert conf.status_code == 200
    assert "<" not in conf.text
    assert ">" not in conf.text
    assert "&" not in conf.text


def test_storage_errors_map_to_safe_status_codes(tmp_path: Path) -> None:
    """Busy store and OSError map to safe 503 messages without leaking internals."""

    class BusyStore:
        def lookup_report_key(self, origin, run_id):
            """Simulate a locked repository during preview."""
            raise ReportStoreError("busy")

        def save_report(self, ingested, *, original_source=None, verified_identity=None):
            raise OSError("disk full secret path")

    h = ImportHarness(tmp_path, custom_store=BusyStore())
    h.login()
    resp = h.preview(_synthetic_export())
    assert resp.status_code == 503
    assert "secret" not in resp.text
    assert "disk" not in resp.text

    class SaveFailingStore:
        def lookup_report_key(self, origin, run_id):
            """Simulate an available repository with an unused key."""
            return ReportKeyLookup()

        def save_report(self, ingested, *, original_source=None, verified_identity=None):
            raise OSError("disk full secret path")

    h2 = ImportHarness(tmp_path / "save_fail", custom_store=SaveFailingStore())
    h2.login()
    export = _synthetic_export()
    prev = h2.preview(export).json()
    conf = h2.confirm({"preview_token": prev["preview_token"], "confirmed": True, "report": export})
    assert conf.status_code == 503
    assert "secret" not in conf.text
    assert "disk" not in conf.text
