"""Unit and AppTest coverage for R2 refresh requests, polling and DCF saves (#205)."""

import io
import json
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import streamlit as st
from botocore.exceptions import ClientError
from streamlit.testing.v1 import AppTest
from test_dcf import AT, flat_case

from portfolio_dashboard import request_client, snapshot_source, ui
from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard import valuation_detail_view as dv
from portfolio_dashboard import valuation_view as vv
from portfolio_dashboard.backend import requests as backend_requests
from portfolio_dashboard.backend import store as backend_store
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR
from portfolio_dashboard.fundamentals_cache import store_key
from portfolio_dashboard.fundamentals_demo import DEMO_VALUED_ID
from portfolio_dashboard.request_client import (
    ASSUMPTION_MAX_BYTES,
    ASSUMPTIONS_PREFIX,
    CONFLICT_TEXT,
    NIGHTLY_NOTE,
    PARTIAL_SAVE_ERROR_TEXT,
    REQUEST_ERROR_TEXT,
    REQUESTS_PREFIX,
    STATUS_PREFIX,
    TIMEOUT_TEXT,
    PendingRequest,
    RequestClient,
    RequestError,
    interpret_status,
)
from portfolio_dashboard.scenario_codec import decode_document

APP_PATH = Path(__file__).parents[1] / "app.py"
BUCKET = "synthetic-depot-bucket"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)


class InMemoryR2:
    """In-memory fake R2 client supporting reads and recorded writes."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        """Initialize with optional preloaded objects."""
        self.objects: dict[str, bytes] = dict(objects or {})
        self.writes: list[tuple[str, bytes]] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        """Return object bytes or raise ``NoSuchKey``."""
        assert Bucket == BUCKET
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kwargs) -> dict:
        """Store uploaded bytes and record the write order."""
        assert Bucket == BUCKET
        data = bytes(Body)
        self.objects[Key] = data
        self.writes.append((Key, data))
        return {"ETag": '"synthetic"'}

    def set_status(self, request_id: str, payload: dict[str, object]) -> None:
        """Place a synthetic backend status JSON object."""
        self.objects[f"{STATUS_PREFIX}{request_id}.json"] = json.dumps(payload).encode("utf-8")

    def request_writes(self) -> list[tuple[str, dict[str, object]]]:
        """Return all recorded writes under ``inputs/requests/``."""
        return [
            (key, json.loads(data.decode("utf-8")))
            for key, data in self.writes
            if key.startswith(REQUESTS_PREFIX)
        ]

    def assumption_writes(self) -> list[tuple[str, dict[str, object]]]:
        """Return all recorded writes under ``inputs/assumptions/``."""
        return [
            (key, json.loads(data.decode("utf-8")))
            for key, data in self.writes
            if key.startswith(ASSUMPTIONS_PREFIX)
        ]


def _make_r2_objects() -> dict[str, bytes]:
    """Load the bundled synthetic snapshot under the ``data/`` R2 prefix."""
    return {
        f"data/{path.relative_to(DEMO_SNAPSHOT_DIR).as_posix()}": path.read_bytes()
        for path in DEMO_SNAPSHOT_DIR.rglob("*")
        if path.is_file()
    }


def _dashboard_script() -> None:
    """Run ``render_dashboard`` against the test-injected R2 client and snapshot."""
    from datetime import UTC, datetime

    import streamlit as st

    from portfolio_dashboard import ui
    from portfolio_dashboard.models import PortfolioSnapshot, SnapshotStatus
    from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
    from portfolio_dashboard.ui import render_dashboard
    from portfolio_dashboard.valuations import PortfolioValuation

    r2 = st.session_state["_test.r2"]
    client = st.session_state["_test.request_client"]
    if st.session_state.pop("_test.try_duplicate", False):
        st.session_state["_test.duplicate_result"] = ui._submit_refresh_request(
            client, "full", None
        )
    if "_test.coordinator" not in st.session_state:
        st.session_state["_test.coordinator"] = SnapshotCoordinator(
            SnapshotSource.from_r2(r2, "synthetic-depot-bucket")
        )
    coordinator = st.session_state["_test.coordinator"]
    empty = PortfolioSnapshot(datetime.now(UTC), SnapshotStatus.COMPLETE)
    render_dashboard(
        empty,
        None,
        PortfolioValuation(empty, (), (), None),
        lambda view, period: (),
        coordinator=coordinator,
        demo=False,
        watchlist=coordinator.watchlist_loader,
        markets=coordinator.markets_loader,
        request_client=client,
    )


def _all_text(app: AppTest) -> str:
    """Concatenate visible feedback and caption texts for assertions."""
    return " ".join(
        [e.value for e in app.info]
        + [e.value for e in app.success]
        + [e.value for e in app.warning]
        + [e.value for e in app.error]
        + [e.value for e in app.caption]
    )


def _open_r2_app(r2: InMemoryR2, clock: list[datetime]) -> AppTest:
    """Start an AppTest wired to an in-memory R2 client and mutable clock."""
    client = RequestClient(r2, BUCKET, clock=lambda: clock[0])
    app = AppTest.from_function(_dashboard_script, default_timeout=30)
    app.session_state["_test.r2"] = r2
    app.session_state["_test.request_client"] = client
    app.run()
    assert not app.exception
    return app


def _uuid4_str(value: str) -> UUID:
    """Assert that ``value`` is a canonical UUID4 string."""
    parsed = UUID(value)
    assert parsed.version == 4 and str(parsed) == value
    return parsed


# --- pure client and backend wire-format tests -----------------------------------------


def test_import_request_client_leaves_streamlit_and_yfinance_out_of_sys_modules():
    """Keep the request client free of UI and provider imports."""
    code = (
        "import sys; "
        "import portfolio_dashboard.request_client; "
        "assert 'streamlit' not in sys.modules, 'streamlit was imported'; "
        "assert 'yfinance' not in sys.modules, 'yfinance was imported'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_submit_refresh_matches_backend_parser():
    """Verify full and company requests pass ``backend.requests._parse``."""
    r2 = InMemoryR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    full = client.submit_refresh("full")
    company = client.submit_refresh("company", "MSFT")
    _uuid4_str(full.id)
    _uuid4_str(company.id)

    with closing(backend_store.open_store(":memory:")) as db, db:
        backend_store.upsert_company(
            db,
            backend_store.Company(
                "MSFT", "MSFT", None, "Microsoft", "stock", "USD", "NMS", ("default",)
            ),
        )
        parsed_full = backend_requests._parse(
            r2.objects[f"{REQUESTS_PREFIX}{full.id}.json"], full.id, db
        )
        parsed_company = backend_requests._parse(
            r2.objects[f"{REQUESTS_PREFIX}{company.id}.json"], company.id, db
        )
    assert (parsed_full.kind, parsed_full.key) == ("full", None)
    assert (parsed_company.kind, parsed_company.key) == ("company", "MSFT")


@pytest.mark.parametrize(
    ("kind", "key", "request_id"),
    [
        ("bogus", None, None),
        ("company", None, None),
        ("company", "../escape", None),
        ("company", "bad key", None),
        ("full", "MSFT", None),
        ("valuation", "MSFT", None),
        ("full", None, "not-a-uuid"),
        ("full", None, str(uuid4()).upper()),
    ],
)
def test_submit_refresh_rejects_invalid_inputs(kind, key, request_id):
    """Reject malformed kinds, keys and request IDs before touching R2."""
    r2 = InMemoryR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    with pytest.raises(ValueError):
        client.submit_refresh(kind, key, request_id=request_id)
    assert not r2.writes


def test_submit_assumptions_matches_backend_parser_and_writes_paired_request():
    """Write valid assumption bytes before the paired ``valuation`` request."""
    report_set, _ = flat_case()
    doc = vd.new_document(report_set, AT)
    r2 = InMemoryR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    pending = client.submit_assumptions(doc, base_revision=0)

    assert len(r2.writes) == 2
    assumption_path, assumption_raw = r2.writes[0]
    request_path, request_raw = r2.writes[1]
    assert assumption_path.startswith(ASSUMPTIONS_PREFIX)
    assert request_path == f"{REQUESTS_PREFIX}{pending.id}.json"

    rel = assumption_path.removeprefix(ASSUMPTIONS_PREFIX)
    identity_key, requested_at = backend_requests._assumption_path(rel)
    assert identity_key == store_key(doc.originals.identity.data_key)
    assert requested_at == NOW
    parsed = backend_requests._parse_assumption(assumption_raw, identity_key, requested_at)
    assert parsed.request_id == pending.id
    assert parsed.base_revision == 0
    assert parsed.document == doc

    with closing(backend_store.open_store(":memory:")) as db:
        req = backend_requests._parse(request_raw, pending.id, db)
    assert (req.kind, req.key) == ("valuation", None)


def test_submit_assumptions_rejects_revision_mismatch_and_oversize(monkeypatch):
    """Refuse inconsistent base revisions and payloads exceeding 64 KiB."""
    report_set, _ = flat_case()
    doc = vd.new_document(report_set, AT)
    r2 = InMemoryR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    with pytest.raises(ValueError, match="base_revision"):
        client.submit_assumptions(doc, base_revision=1)
    with pytest.raises(ValueError, match="base_revision"):
        client.submit_assumptions(doc, base_revision=-1)

    monkeypatch.setattr(request_client, "ASSUMPTION_MAX_BYTES", 10)
    assert request_client.ASSUMPTION_MAX_BYTES < ASSUMPTION_MAX_BYTES
    with pytest.raises(ValueError, match="64 KiB"):
        client.submit_assumptions(doc, base_revision=0)
    assert not r2.writes


@pytest.mark.parametrize(
    ("payload", "elapsed", "state", "label", "is_final", "should_reload"),
    [
        (None, timedelta(seconds=10), "queued", "wartet", False, False),
        ({"status": "queued"}, timedelta(seconds=10), "queued", "wartet", False, False),
        ({"status": "running"}, timedelta(minutes=2), "running", "läuft", False, False),
        ({"status": "done"}, timedelta(minutes=2), "done", "fertig", True, True),
        (
            {"status": "failed", "reason": "Yahoo timeout"},
            timedelta(minutes=2),
            "failed",
            "fehlgeschlagen: Yahoo timeout",
            True,
            False,
        ),
        (
            {"status": "rejected", "code": "conflict", "reason": "Revision mismatch"},
            timedelta(minutes=1),
            "conflict",
            CONFLICT_TEXT,
            True,
            False,
        ),
        (
            {"status": "rejected", "code": "invalid", "reason": "bad json"},
            timedelta(minutes=1),
            "failed",
            "fehlgeschlagen: bad json",
            True,
            False,
        ),
        (
            {"status": "rate_limited", "reason": "Tageslimit"},
            timedelta(minutes=1),
            "failed",
            "fehlgeschlagen: Tageslimit",
            True,
            False,
        ),
        (None, timedelta(minutes=30), "timeout", TIMEOUT_TEXT, True, False),
        ({"status": "running"}, timedelta(minutes=30), "timeout", TIMEOUT_TEXT, True, False),
    ],
)
def test_interpret_status_transitions(payload, elapsed, state, label, is_final, should_reload):
    """Map backend status values and elapsed polling time to German UI states."""
    pending = PendingRequest(str(uuid4()), "full", None, NOW)
    view = interpret_status(pending, payload, NOW + elapsed)
    assert view.state == state
    assert view.label == label
    assert view.is_final is is_final
    assert view.should_reload is should_reload


def test_read_status_and_put_error_handling():
    """Handle missing/corrupt status JSON and wrap transport errors safely."""
    r2 = InMemoryR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    rid = str(uuid4())
    assert client.read_status(rid) is None
    r2.objects[f"{STATUS_PREFIX}{rid}.json"] = b"{broken"
    assert client.read_status(rid) is None
    r2.objects[f"{STATUS_PREFIX}{rid}.json"] = b"[]"
    assert client.read_status(rid) is None

    class BrokenR2:
        """Fail all calls with an internal credential-like message."""

        def get_object(self, **kwargs):
            """Raise an access denied error."""
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "secret"}}, "GetObject")

        def put_object(self, **kwargs):
            """Raise an OS-level transport error."""
            raise OSError("synthetic secret host")

    broken = RequestClient(BrokenR2(), BUCKET, clock=lambda: NOW)
    with pytest.raises(RequestError) as read_exc:
        broken.read_status(rid)
    assert "secret" not in str(read_exc.value)
    with pytest.raises(RequestError) as write_exc:
        broken.submit_refresh("full")
    assert "secret" not in str(write_exc.value)


def test_submit_assumptions_reports_partial_write_when_request_upload_fails(monkeypatch):
    """Distinguish partial upload from total failure when the paired request fails."""
    report_set, _ = flat_case()
    doc = vd.new_document(report_set, AT)

    class FailSecondWriteR2(InMemoryR2):
        """Succeed for assumptions upload, fail for the paired request upload."""

        def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kwargs) -> dict:
            """Fail when writing under ``inputs/requests/``."""
            if Key.startswith(REQUESTS_PREFIX):
                raise OSError("network dropped")
            return super().put_object(Bucket=Bucket, Key=Key, Body=Body, **kwargs)

    r2 = FailSecondWriteR2()
    client = RequestClient(r2, BUCKET, clock=lambda: NOW)
    with pytest.raises(RequestError, match=PARTIAL_SAVE_ERROR_TEXT):
        client.submit_assumptions(doc, base_revision=0)
    assert len(r2.assumption_writes()) == 1
    assert not r2.request_writes()

    # The UI helper must not prepend "Nicht gespeichert:" to the partial-upload message.
    errors: list[str] = []
    app_r2 = FailSecondWriteR2(_make_r2_objects())
    app_client = RequestClient(app_r2, BUCKET, clock=lambda: NOW)
    monkeypatch.setattr(st, "error", errors.append)
    ui._submit_assumptions_request(app_client, doc, 0)
    assert errors == [PARTIAL_SAVE_ERROR_TEXT]


def test_refresh_write_error_displays_immediately(monkeypatch):
    """Show a refresh submission error on the click rerun itself."""
    r2 = InMemoryR2(_make_r2_objects())
    clock = [NOW]
    app = _open_r2_app(r2, clock)

    def fail_put(**kwargs):
        """Raise an OS-level write failure."""
        raise OSError("network down")

    monkeypatch.setattr(r2, "put_object", fail_put)
    app.button(key=ui.REFRESH_BUTTON_KEY).click().run()
    assert not app.exception
    assert REQUEST_ERROR_TEXT in [e.value for e in app.error]
    assert app.session_state.get(ui.PENDING_REQUEST_KEY) is None


# --- AppTest acceptance criteria -------------------------------------------------------


def test_ac1_depot_and_technik_requests_and_single_pending():
    """AC1: Depot writes ``full``, Technik writes ``company``, second click writes none."""
    r2 = InMemoryR2(_make_r2_objects())
    clock = [NOW]
    app = _open_r2_app(r2, clock)

    assert app.button(key=ui.REFRESH_BUTTON_KEY).disabled is False
    app.button(key=ui.REFRESH_BUTTON_KEY).click().run()
    assert not app.exception
    requests = r2.request_writes()
    assert len(requests) == 1
    path, body = requests[0]
    _uuid4_str(body["id"])
    assert path == f"{REQUESTS_PREFIX}{body['id']}.json"
    assert body["kind"] == "full"
    assert body["key"] is None
    assert "wartet" in _all_text(app)
    assert NIGHTLY_NOTE in _all_text(app)
    # Button is disabled while pending, and direct submission guard writes nothing.
    assert app.button(key=ui.REFRESH_BUTTON_KEY).disabled is True
    app.session_state["_test.try_duplicate"] = True
    app.run()
    assert app.session_state["_test.duplicate_result"] is False
    assert len(r2.request_writes()) == 1

    # Complete the full request, then trigger Technik refresh for the shown demo company.
    r2.set_status(body["id"], {"id": body["id"], "status": "done"})
    app.run()
    assert not app.exception
    assert "fertig" in _all_text(app)

    app.radio(key=ui.AREA_RADIO_KEY).set_value("Technik").run()
    assert NIGHTLY_NOTE in _all_text(app)
    app.button(key=ui.REFRESH_BUTTON_KEY).click().run()
    assert not app.exception
    requests = r2.request_writes()
    assert len(requests) == 2
    _, company_body = requests[1]
    _uuid4_str(company_body["id"])
    assert company_body["kind"] == "company"
    assert company_body["key"] == "MSFT"


def test_ac2_running_then_done_reloads_snapshot_once(monkeypatch):
    """AC2: ``running`` shows „läuft“, ``done`` shows „fertig“ and reloads once."""
    r2 = InMemoryR2(_make_r2_objects())
    clock = [NOW]
    reads: list[bool] = []
    original = snapshot_source.SnapshotSource.read_manifest

    def tracked(self, *, refresh=False):
        """Count explicit manifest reloads triggered by polling."""
        reads.append(refresh)
        return original(self, refresh=refresh)

    monkeypatch.setattr(snapshot_source.SnapshotSource, "read_manifest", tracked)
    app = _open_r2_app(r2, clock)
    app.button(key=ui.REFRESH_BUTTON_KEY).click().run()
    request_id = r2.request_writes()[0][1]["id"]
    reads.clear()

    r2.set_status(request_id, {"id": request_id, "status": "running"})
    app.run()
    assert not app.exception
    assert "läuft" in _all_text(app)
    assert True not in reads

    r2.set_status(request_id, {"id": request_id, "status": "done"})
    app.run()
    assert not app.exception
    assert "fertig" in _all_text(app)
    assert reads.count(True) == 1

    # Subsequent reruns must not reload the snapshot again.
    reads.clear()
    app.run()
    assert True not in reads


def test_ac3_dcf_save_writes_encoded_document_and_shows_conflict():
    """AC3: Save writes assumptions with base revision; conflict shows German text."""
    r2 = InMemoryR2(_make_r2_objects())
    clock = [NOW]
    app = _open_r2_app(r2, clock)

    app.radio(key=ui.AREA_RADIO_KEY).set_value("Fundamental").run()
    app.segmented_control(key="exploration.group.fundamental").set_value("Innerer Wert").run()
    app.button(key=vv.DETAIL_BUTTON_KEY).click().run()
    assert not app.exception
    assert app.session_state[vv.DETAIL_OPEN_KEY] == DEMO_VALUED_ID

    detail = app.session_state["_test.coordinator"].valuation_detail(DEMO_VALUED_ID)
    expected_revision = detail.document.revision
    app.text_input(key="valuation.edit.base.wacc").set_value("9").run()
    app.button(key=dv.SAVE_KEY).click().run()
    assert not app.exception

    assumptions = r2.assumption_writes()
    requests = r2.request_writes()
    assert len(assumptions) == 1
    assert len(requests) == 1
    assumption_path, assumption_body = assumptions[0]
    _, req_body = requests[0]
    assert req_body["kind"] == "valuation"
    assert req_body["key"] is None
    assert assumption_body["id"] == req_body["id"]
    assert assumption_body["base_revision"] == expected_revision
    assert assumption_path.startswith(
        f"{ASSUMPTIONS_PREFIX}{store_key(detail.document.originals.identity.data_key)}/"
    )
    decoded = decode_document(
        json.dumps({"version": assumption_body["version"], "document": assumption_body["document"]})
    )
    assert decoded.revision == expected_revision

    # Simulate a backend conflict rejection and verify the German message and reload action.
    r2.set_status(
        req_body["id"],
        {"id": req_body["id"], "status": "rejected", "code": "conflict", "reason": "Revision"},
    )
    app.run()
    assert not app.exception
    assert CONFLICT_TEXT in _all_text(app)
    assert len([e for e in app.error if e.value == CONFLICT_TEXT]) == 2
    assert app.button(key=dv.CONFLICT_RELOAD_KEY) is not None

    # A different security must not inherit the conflict banner/reload action.
    other_keys = [
        row.detail_key
        for row in app.session_state["_test.coordinator"].valuation_overview().rows
        if row.detail_key != DEMO_VALUED_ID
        and app.session_state["_test.coordinator"].valuation_detail(row.detail_key) is not None
    ]
    assert other_keys
    app.session_state[vv.DETAIL_OPEN_KEY] = other_keys[0]
    app.run()
    assert not app.exception
    assert len([e for e in app.error if e.value == CONFLICT_TEXT]) == 1
    assert dv.CONFLICT_RELOAD_KEY not in [b.key for b in app.button]
    app.session_state[vv.DETAIL_OPEN_KEY] = DEMO_VALUED_ID
    app.run()
    assert not app.exception
    assert len([e for e in app.error if e.value == CONFLICT_TEXT]) == 2

    app.button(key=dv.CONFLICT_RELOAD_KEY).click().run()
    assert not app.exception
    assert CONFLICT_TEXT not in _all_text(app)


def test_ac4_timeout_after_30_minutes():
    """AC4: After 30 minutes without final status, show unknown status and re-enable."""
    r2 = InMemoryR2(_make_r2_objects())
    clock = [NOW]
    app = _open_r2_app(r2, clock)

    app.button(key=ui.REFRESH_BUTTON_KEY).click().run()
    assert "wartet" in _all_text(app)
    clock[0] = NOW + timedelta(minutes=30)
    app.run()
    assert not app.exception
    assert TIMEOUT_TEXT in _all_text(app)
    assert app.button(key=ui.REFRESH_BUTTON_KEY).disabled is False


def test_ac5_demo_mode_disables_buttons_and_writes_nothing():
    """AC5: Demo mode disables both buttons with a note and performs no R2 writes."""
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert app.button(key=ui.REFRESH_BUTTON_KEY).disabled is True
    assert "Demo-Modus" in _all_text(app)

    app.radio(key=ui.AREA_RADIO_KEY).set_value("Fundamental").run()
    app.segmented_control(key="exploration.group.fundamental").set_value("Innerer Wert").run()
    app.button(key=vv.DETAIL_BUTTON_KEY).click().run()
    assert not app.exception
    assert app.button(key=dv.SAVE_KEY).disabled is True
    assert "Demo-Modus" in _all_text(app)


def test_production_owner_gate_skips_request_client_for_unauthorized_visitors(monkeypatch):
    """Ensure ``build_r2_request_client`` is never called before owner verification."""
    called = []
    monkeypatch.setattr(
        request_client,
        "build_r2_request_client",
        lambda settings: called.append(settings),
    )
    monkeypatch.setenv("PORTFOLIO_MODE", "production")
    monkeypatch.setenv("PORTFOLIO_OWNER_SUBJECT", "owner-sub")
    monkeypatch.setenv("PORTFOLIO_OWNER_ISSUER", "https://accounts.google.com")
    monkeypatch.setattr(
        st,
        "user",
        {"is_logged_in": True, "sub": "other-sub", "iss": "https://accounts.google.com"},
    )
    app = AppTest.from_file(str(APP_PATH), default_timeout=30)
    app.secrets["auth"] = {
        "client_id": "synthetic-client",
        "client_secret": "synthetic-secret",
        "cookie_secret": "synthetic-cookie",
        "redirect_uri": "https://dashboard.example.invalid/oauth2callback",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration",
    }
    app.secrets["r2"] = {
        "endpoint": "https://synthetic.r2.cloudflarestorage.com",
        "bucket": BUCKET,
        "access_key_id": "synthetic-key",
        "secret_access_key": "synthetic-secret",
    }
    app.run()
    assert not app.exception
    assert called == []
