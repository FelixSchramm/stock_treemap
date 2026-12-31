"""Offline end-to-end rehearsal of web and Claude analysis report workflows (#551).

Exercises the real production seams together using temporary stores, a fake UTC
clock, fake OIDC authentication, a recording fake ``claude`` CLI, a fake Google
Sheets session, a fake R2 bucket and ``pypdf`` PDF checks. Zero network calls,
live data, credentials or product code changes.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import re
import sys
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ClientError
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_analysis_bundle import demo_fact_bundle
from test_backend_r2 import FakeS3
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
from test_watchlist_sync import (
    _inst_headers,
    _inst_row,
    _wl_header_row,
    _wl_item,
    _wl_row,
)

from portfolio_dashboard.analysis_report import (
    AvailableScenarios,
    ReportOrigin,
    ScenarioResult,
)
from portfolio_dashboard.analysis_report_store import (
    IdentityStatus,
    RemovalQuestionStatus,
    ReplicaOpStatus,
    ReplicaOpType,
    SqliteAnalysisReportStore,
    WatchlistIntentStatus,
)
from portfolio_dashboard.backend.adhoc import (
    ADHOC_LIFETIME,
    ARCHIVAL_NOTICE_VERSION,
    ASSESSMENT_KIND,
    AdhocStore,
)
from portfolio_dashboard.backend.adhoc_llm import SKILL_PATH, run_assessment
from portfolio_dashboard.backend.report_r2 import (
    REPORT_PREFIX,
    ReportR2Adapter,
    report_object_key,
)
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.models import DataWarning, InstrumentType, SnapshotStatus
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.request_client import AdhocRequestClient
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.watchlist_sheet import (
    WatchlistItem,
    WatchlistRowStatus,
    WatchlistSnapshot,
)
from portfolio_dashboard.watchlist_sync import (
    drain_watchlist_intents,
    observe_watchlist_membership,
    retry_watchlist_intent,
)
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    SheetsWatchlistMembershipWriter,
    SqliteTupleAssociationStore,
    WatchlistWriterConfig,
)
from portfolio_dashboard.web import report_access as ra
from portfolio_dashboard.web import report_import as ri
from portfolio_dashboard.web.report_routes import (
    REPORTS_LIST_PATH,
    REPORTS_REMOVAL_DECISIONS_PATH,
    MembershipRecheckResult,
)
from portfolio_dashboard.web.server import ADHOC_HEADER, STATIC_DIR, create_app

EXAMPLE_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "analysis_report_v1.example.json"
)
SHEET_ID = "synthetic-rehearsal-workbook"
WL_RANGE = "'Watchlist'!A1:K20"
R2_BUCKET = "synthetic-rehearsal-bucket"
OWNER_REF = compute_owner_ref(ISSUER, OWNER_SUB)
PRIVATE_NO_STORE = "private, no-store"
REPORT_KEY_RE = re.compile(rf"^{re.escape(REPORT_PREFIX)}[0-9a-f]{{32}}\.json$")

WEB_SENTINEL = "SYNTH-REHEARSAL-WEB-SECRET-TEXT-741"
CLAUDE_SENTINEL = "SYNTH-REHEARSAL-CLAUDE-SECRET-TEXT-852"
OUTSIDE_PEER = "203.0.113.10"

_RECORDING_CLI = """#!{python} -I
import json, pathlib, sys
log = pathlib.Path({log!r})
call = {{"argv": sys.argv[1:], "stdin_len": len(sys.stdin.read())}}
with (log / "calls").open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(call) + "\\n")
sys.stdout.write((log / "answer").read_text(encoding="utf-8"))
sys.exit(int((log / "exit").read_text(encoding="utf-8")))
"""


class _FakeClock:
    """Deterministic aware UTC clock shared across stores, auth, sync and web."""

    def __init__(self, start: datetime = FIXED_NOW) -> None:
        self._now = start

    def __call__(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now += delta
        return self._now


class _SeqIds:
    """Thread-safe deterministic 32-char lowercase hex ID generator."""

    def __init__(self, start: int = 1) -> None:
        self._next = start
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            value = self._next
            self._next += 1
        return f"{value:032x}"


class _OutageFakeS3(FakeS3):
    """Fake S3 bucket supporting temporary outage injection."""

    def __init__(self) -> None:
        super().__init__()
        self.outage = False

    def _maybe_fail(self, operation: str) -> None:
        if self.outage:
            raise ClientError(
                {"Error": {"Code": "ServiceUnavailable", "Message": "synthetic outage"}},
                operation,
            )

    def put_object(self, *, Bucket, Key, Body, **kwargs):
        self._maybe_fail("PutObject")
        return super().put_object(Bucket=Bucket, Key=Key, Body=Body, **kwargs)

    def head_object(self, *, Bucket, Key):
        self._maybe_fail("HeadObject")
        return super().head_object(Bucket=Bucket, Key=Key)

    def get_object(self, *, Bucket, Key):
        self._maybe_fail("GetObject")
        return super().get_object(Bucket=Bucket, Key=Key)

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=""):
        self._maybe_fail("ListObjectsV2")
        return super().list_objects_v2(
            Bucket=Bucket, Prefix=Prefix, ContinuationToken=ContinuationToken
        )


def _valid_skill_answer(*, summary_sentinel: str = WEB_SENTINEL) -> dict[str, object]:
    """Load the valid v2 example assessment from ``SKILL.md`` with a unique sentinel."""
    text = SKILL_PATH.read_text(encoding="utf-8")
    example = json.loads(re.search(r"```json\n(.*?)```", text, re.DOTALL).group(1))
    withheld = ("dcf.", "quality.manually_supplemented.")
    for section in ("risks", "plausibility"):
        example[section] = [
            item
            for item in example[section]
            if not any(fid.startswith(withheld) for fid in item["fact_ids"])
        ]
    example["summary"][0]["text"] = f"{summary_sentinel} — Einschätzung für Prüfungszwecke."
    return example


def _claude_export(
    *,
    run_id: str,
    completed_at: str,
    symbol: str = "MSFT",
    venue: str = "NMS",
    currency: str = "USD",
    isin: str | None = None,
    name: str = "MSFT",
    summary_text: str = f"{CLAUDE_SENTINEL} — Kurzfazit mit Umlauten äöü ß und €.",
    share_form: str | None = "share",
) -> dict[str, object]:
    """Build a synthetic Claude v1 JSON export from the repository example."""
    payload = copy.deepcopy(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
    payload["run_id"] = run_id
    payload["completed_at"] = completed_at
    payload["as_of"] = completed_at[:10]
    payload["summary"][0]["text"] = summary_text
    listing = payload["listing"]
    listing["name"] = name
    listing["symbol"] = symbol
    listing["venue"] = venue
    listing["currency"] = currency
    listing["share_form"] = share_form
    if isin is None:
        listing.pop("isin", None)
    else:
        listing["isin"] = isin
    payload["metrics"]["last_close"]["unit"] = f"{currency}/share"
    return payload


def _available_scenarios(
    base_value: str,
    *,
    as_of: datetime,
    source_id: str,
    currency: str = "EUR",
    origin: str = "web_assessment",
) -> AvailableScenarios:
    """Create a deterministic three-case DCF scenario set."""
    unit = f"{currency}/share"
    base = Decimal(base_value)
    return AvailableScenarios(
        origin=origin,
        as_of=as_of,
        cautious=ScenarioResult(base - Decimal("10"), unit, (source_id,)),
        base=ScenarioResult(base, unit, (source_id,)),
        optimistic=ScenarioResult(base + Decimal("15"), unit, (source_id,)),
        note="Synthetic DCF revision.",
    )


def _extract_pdf_text(pdf_bytes: bytes) -> tuple[PdfReader, str]:
    """Parse PDF bytes strictly in memory with ``pypdf`` and return concatenated text."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return reader, text


def _assert_private_no_store(response) -> None:
    """Assert strict no-store, no-referrer, nosniff and no-ETag headers."""
    assert response.headers.get("cache-control") == PRIVATE_NO_STORE
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert "etag" not in {key.lower() for key in response.headers}


def _make_workbook(
    *,
    instruments: list[list[dict[str, object]]] | None = None,
    watchlist: list[list[dict[str, object]]] | None = None,
) -> dict[str, dict[str, list[list[dict[str, object]]]]]:
    """Build a synthetic two-tab workbook dict matching ``SheetsWatchlistMembershipWriter``."""
    return {
        SHEET_ID: {
            "Instrumente": [_inst_headers(), *(instruments or [])],
            "Watchlist": [_wl_header_row(), *(watchlist or [])],
        }
    }


def _watchlist_rows(session: FakeSheetsSession) -> list[list[dict[str, object]]]:
    """Return non-header rows currently stored in the fake Watchlist tab."""
    return session.workbooks[SHEET_ID]["Watchlist"][1:]


def _non_empty_watchlist_symbols(session: FakeSheetsSession) -> list[str]:
    """Return literal symbol values of populated Watchlist rows in sheet order."""
    symbols: list[str] = []
    for row in _watchlist_rows(session):
        if len(row) > 6 and row[6].get("userEnteredValue"):
            value = row[6]["userEnteredValue"].get("stringValue")
            if value:
                symbols.append(str(value))
    return symbols


def _snapshot_from_sheet(
    session: FakeSheetsSession,
    *,
    now: datetime,
    status: SnapshotStatus = SnapshotStatus.COMPLETE,
) -> WatchlistSnapshot:
    """Project the fake Sheet's Watchlist tab into a read-only ``WatchlistSnapshot``."""
    if status is SnapshotStatus.FAILED:
        return WatchlistSnapshot(
            status=SnapshotStatus.FAILED,
            attempted_at=now,
            items=(),
            warnings=(DataWarning("sheet_timeout", "Synthetic refresh timeout"),),
        )
    items: list[WatchlistItem] = []
    for idx, row in enumerate(_watchlist_rows(session), start=2):
        def _str(col: int) -> str | None:
            if col >= len(row):
                return None
            val = row[col].get("userEnteredValue")
            if not isinstance(val, dict):
                return None
            raw = val.get("stringValue")
            return str(raw) if raw is not None else None

        name = _str(0)
        symbol = _str(6)
        exchange = _str(7)
        currency = _str(8)
        isin = _str(10)
        if not name and not symbol:
            continue
        items.append(
            _wl_item(
                name or symbol or "",
                idx,
                symbol=symbol,
                exchange=exchange,
                currency=currency,
                isin=isin,
                status=(
                    WatchlistRowStatus.MAPPED
                    if symbol and exchange and currency
                    else WatchlistRowStatus.SHEET_ONLY
                ),
            )
        )
    return WatchlistSnapshot(
        status=status,
        attempted_at=now,
        items=tuple(items),
        warnings=(),
    )


def _delete_watchlist_row_by_symbol(session: FakeSheetsSession, symbol: str) -> None:
    """Simulate direct manual deletion of one Watchlist row in Google Sheets."""
    tab = session.workbooks[SHEET_ID]["Watchlist"]
    header = tab[0]
    kept = [
        row
        for row in tab[1:]
        if not (
            len(row) > 6
            and row[6].get("userEnteredValue", {}).get("stringValue") == symbol
        )
    ]
    session.workbooks[SHEET_ID]["Watchlist"] = [header, *kept]


class _RehearsalHarness:
    """Full offline stack: web app, ad-hoc store, fake CLI, SQLite, Sheets and R2."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        instruments: list[list[dict[str, object]]] | None = None,
        watchlist: list[list[dict[str, object]]] | None = None,
        instrument_records: tuple[InstrumentRecord, ...] = (),
        start: datetime = FIXED_NOW,
    ) -> None:
        self.tmp_path = tmp_path
        self.clock = _FakeClock(start)
        self.ids = _SeqIds()
        self.idp = FakeOidcProvider(self.clock)
        self.snap_dir = tmp_path / "snapshot"
        copy_demo_snapshot(self.snap_dir)
        self.adhoc_dir = tmp_path / "adhoc"
        self.reports_dir = tmp_path / "reports"
        self.reports_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock_dir = tmp_path / "locks"
        self.lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        # Fake recording ``claude`` executable on an isolated PATH.
        self.cli_log = tmp_path / "cli_log"
        self.cli_log.mkdir()
        self.cli_bin = tmp_path / "cli_bin"
        self.cli_bin.mkdir()
        cli_path = self.cli_bin / "claude"
        cli_path.write_text(_RECORDING_CLI.format(python=sys.executable, log=str(self.cli_log)))
        cli_path.chmod(0o700)
        self.llm_environ = {
            "ADHOC_LLM_ENABLED": "1",
            "CLAUDE_CODE_OAUTH_TOKEN": "synthetic-oauth-token",
            "PATH": str(self.cli_bin),
        }
        self.set_cli_answer(_valid_skill_answer(), exit_code=0)

        # Offline Google Sheets and R2 doubles.
        self.sheets_session = FakeSheetsSession(
            _make_workbook(instruments=instruments, watchlist=watchlist)
        )
        self.instrument_records = instrument_records
        self.s3 = _OutageFakeS3()
        self.r2 = ReportR2Adapter(client=self.s3, bucket=R2_BUCKET)
        self.membership_check_result = MembershipRecheckResult(
            state="absent", observed_at=self.clock()
        )

        # Built by ``restart()`` to exercise real persistence across process restarts.
        self.adhoc_store: AdhocStore | None = None
        self.adhoc_client: AdhocRequestClient | None = None
        self.store: SqliteAnalysisReportStore | None = None
        self.assoc: SqliteTupleAssociationStore | None = None
        self.writer: SheetsWatchlistMembershipWriter | None = None
        self.app = None
        self.restart()

    def set_cli_answer(self, answer: object, *, exit_code: int = 0) -> None:
        """Configure the fake ``claude`` CLI stdout and exit code."""
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        (self.cli_log / "answer").write_text(text, encoding="utf-8")
        (self.cli_log / "exit").write_text(str(exit_code), encoding="utf-8")

    def cli_calls(self) -> list[dict[str, object]]:
        """Return every recorded invocation of the fake ``claude`` CLI."""
        path = self.cli_log / "calls"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def post_count(self) -> int:
        """Return total HTTP POST calls issued against the fake Sheets API."""
        return sum(1 for req in self.sheets_session.requests if req["method"] == "POST")

    def restart(self) -> None:
        """Re-open every disk-backed store and rebuild the FastAPI app on the same paths."""
        self.adhoc_store = AdhocStore(self.adhoc_dir, clock=self.clock)
        self.adhoc_client = AdhocRequestClient(self.adhoc_store)
        self.store = SqliteAnalysisReportStore(
            self.reports_dir, clock=self.clock, id_factory=self.ids
        )
        self.assoc = SqliteTupleAssociationStore(self.reports_dir)
        writer_cfg = WatchlistWriterConfig(
            enabled=True,
            spreadsheet_id=SHEET_ID,
            watchlist_range=WL_RANGE,
            allow_new_instruments=False,
            expected_owner_ref=OWNER_REF,
        )
        self.writer = SheetsWatchlistMembershipWriter(
            writer_cfg, self.sheets_session, association_store=self.assoc, clock=self.clock
        )
        access_cfg = ra.ReportAccessConfig(
            enabled=True,
            writer_enabled=True,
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
            SnapshotSource.from_dir(self.snap_dir),
            adhoc=self.adhoc_client,
            report_access=access_cfg,
            report_store=self.store,
            report_membership_checker=lambda _identity_key: self.membership_check_result,
            report_instrument_provider=lambda: self.instrument_records,
            clock=self.clock,
        )

    def client(self, *, peer: str = TAILNET, host: str = HOST) -> TestClient:
        """Return a TestClient bound to ``peer`` IP and ``host`` header."""
        return TestClient(
            self.app,
            base_url=f"https://{host}",
            client=(peer, 50000),
            raise_server_exceptions=False,
        )

    def login_owner(self) -> tuple[TestClient, dict[str, str]]:
        """Authenticate the owner via the real OIDC login and callback flow."""
        client = self.client()
        self.idp.subject = OWNER_SUB
        start = client.get(f"{ra.REPORTS_AUTH_PREFIX}/login", follow_redirects=False)
        assert start.status_code == 302
        code = f"rehearsal-code-{len(self.idp.codes) + 1}"
        self.idp.register_code(code, start.headers["location"])
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = client.get(
            ra.DEFAULT_CALLBACK_PATH,
            params={"code": code, "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 200, callback.text
        csrf = callback.json()["csrf_token"]
        return client, {"Origin": ORIGIN, "Host": HOST, CSRF: csrf}

    def login_reader(self, *, sub: str = OTHER_SUB) -> tuple[TestClient, dict[str, str]]:
        """Create a private non-owner reader session with valid CSRF token."""
        client = self.client()
        now_ts = int(self.clock().timestamp())
        sid, record = self.app.state.report_access.sessions.create_session({
            "iss": ISSUER,
            "sub": sub,
            "exp": now_ts + 3600,
            "iat": now_ts - 10,
        })
        client.cookies.set(ra.SESSION_COOKIE_NAME, sid)
        return client, {"Origin": ORIGIN, "Host": HOST, CSRF: record.csrf_token}

    def import_claude(
        self,
        client: TestClient,
        headers: dict[str, str],
        export_payload: dict[str, object],
        *,
        confirm: bool = True,
    ):
        """Run ``preview`` and optionally ``confirm`` for one synthetic Claude export."""
        preview_resp = client.post(
            ri.IMPORT_PREVIEW_PATH, json=export_payload, headers=headers
        )
        if not confirm:
            return preview_resp, None
        assert preview_resp.status_code == 200, preview_resp.text
        token = preview_resp.json()["preview_token"]
        confirm_resp = client.post(
            ri.IMPORT_CONFIRM_PATH,
            json={"preview_token": token, "confirmed": True, "report": export_payload},
            headers=headers,
        )
        return preview_resp, confirm_resp

    def drain_watchlist(self):
        """Drain pending watchlist intents under the isolated sync lock."""
        return drain_watchlist_intents(
            self.store,
            self.writer,
            lock_dir=self.lock_dir,
            spreadsheet_id=SHEET_ID,
            owner_ref=OWNER_REF,
            clock=self.clock,
        )

    def drain_r2(self):
        """Drain pending R2 replica operations under the isolated replica lock."""
        return self.r2.drain(self.store)

    def observe_sheet(
        self,
        *,
        status: SnapshotStatus = SnapshotStatus.COMPLETE,
        authoritative: bool = True,
        using_cached_stand: bool = False,
    ):
        """Observe the fake Sheet Watchlist snapshot through the production observer."""
        snapshot = _snapshot_from_sheet(self.sheets_session, now=self.clock(), status=status)
        return observe_watchlist_membership(
            self.store,
            snapshot,
            authoritative=authoritative,
            using_cached_stand=using_cached_stand,
            now=self.clock(),
        )


def _run_web_assessment_flow(harness: _RehearsalHarness) -> tuple[str, str, str]:
    """Run facts-only, rejected, and accepted web assessments through production seams.

    Returns ``(facts_id, rejected_id, accepted_id)``.
    """
    owner, headers = harness.login_owner()
    bundle = demo_fact_bundle()

    # 1. Facts-only request: leaves zero durable changes and zero model starts.
    facts_resp = owner.post(
        "/api/adhoc/requests",
        json={"kind": "facts", "ticker": "MSFT"},
        headers=headers,
    )
    assert facts_resp.status_code == 200, facts_resp.text
    facts_id = facts_resp.json()["id"]
    capability = facts_resp.json()["capability"]
    assert harness.adhoc_store.finish(facts_id, {"bundle": bundle})
    assert len(harness.store.list_history().items) == 0
    assert len(harness.store.list_intents()) == 0
    assert len(harness.store.list_replica_ops()) == 0
    assert harness.cli_calls() == []
    assert harness.post_count() == 0

    # 2. Rejected model run: model runs once, zero durable report/intent/replica changes.
    harness.set_cli_answer("{invalid-json", exit_code=0)
    rej_resp = owner.post(
        "/api/adhoc/requests",
        json={
            "kind": ASSESSMENT_KIND,
            "ticker": "MSFT",
            "facts_id": facts_id,
            "consent": True,
            "archive": True,
            "archival_notice": True,
        },
        headers={**headers, ADHOC_HEADER: capability},
    )
    assert rej_resp.status_code == 200, rej_resp.text
    rejected_id = rej_resp.json()["id"]
    rej_outcome = run_assessment(
        harness.adhoc_store, rejected_id, harness.llm_environ, report_store=harness.store
    )
    assert rej_outcome != "done"
    assert harness.adhoc_store.status(rejected_id)["status"] in ("rejected", "failed")
    assert len(harness.cli_calls()) == 1
    assert len(harness.store.list_history().items) == 0
    assert len(harness.store.list_intents()) == 0
    assert len(harness.store.list_replica_ops()) == 0
    assert harness.post_count() == 0

    # 3. Accepted assessment where browser tab closes without polling status.
    harness.clock.advance(timedelta(minutes=5))
    harness.set_cli_answer(_valid_skill_answer(summary_sentinel=WEB_SENTINEL), exit_code=0)
    ok_resp = owner.post(
        "/api/adhoc/requests",
        json={
            "kind": ASSESSMENT_KIND,
            "ticker": "MSFT",
            "facts_id": facts_id,
            "consent": True,
            "archive": True,
            "archival_notice": True,
        },
        headers={**headers, ADHOC_HEADER: capability},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json()["archival_requested"] is True
    assert ok_resp.json()["archival_notice_version"] == ARCHIVAL_NOTICE_VERSION
    accepted_id = ok_resp.json()["id"]
    owner.close()  # Simulate closed browser tab before worker runs.

    ok_outcome = run_assessment(
        harness.adhoc_store, accepted_id, harness.llm_environ, report_store=harness.store
    )
    assert ok_outcome == "done"
    assert len(harness.cli_calls()) == 2
    return facts_id, rejected_id, accepted_id


def test_ac1_facts_only_rejected_and_two_entry_paths_yield_two_reports_one_membership(
    tmp_path: Path,
) -> None:
    """AC1: Facts-only and rejected runs stay ephemeral; web + Claude yield 2 reports, 1 row."""
    harness = _RehearsalHarness(tmp_path)
    _run_web_assessment_flow(harness)

    # First report is durable even with the tab closed; drain Sheet and R2.
    history_after_web = harness.store.list_history().items
    assert len(history_after_web) == 1
    assert history_after_web[0].origin is ReportOrigin.WEB_ASSESSMENT
    web_report_id = history_after_web[0].report_id

    wl_result_1 = harness.drain_watchlist()
    assert wl_result_1.completed == 1
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["MSFT"]
    assert harness.post_count() == 1

    r2_result_1 = harness.drain_r2()
    assert r2_result_1.acked == 1
    assert report_object_key(web_report_id) in harness.s3.objects

    # Separate confirmed Claude import for the exact same share (later timestamp).
    harness.clock.advance(timedelta(minutes=20))
    owner, headers = harness.login_owner()
    claude_payload = _claude_export(
        run_id="claude-msft-rehearsal-1",
        completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
        symbol="MSFT",
        venue="NMS",
        currency="USD",
        name="MSFT",
    )
    # Preview alone leaves no durable changes.
    prev_only, _ = harness.import_claude(owner, headers, claude_payload, confirm=False)
    assert prev_only.status_code == 200
    assert len(harness.store.list_history().items) == 1

    _, confirm_resp = harness.import_claude(owner, headers, claude_payload, confirm=True)
    assert confirm_resp.status_code == 200, confirm_resp.text
    claude_report_id = confirm_resp.json()["report_id"]
    assert claude_report_id != web_report_id

    # Drain both stores again: still 1 Watchlist row, 2 dated reports, 0 extra model starts.
    harness.drain_watchlist()
    harness.drain_r2()

    history = harness.store.list_history().items
    assert len(history) == 2
    assert history[0].report_id == claude_report_id
    assert history[0].origin is ReportOrigin.CLAUDE_IMPORT
    assert history[1].report_id == web_report_id
    assert history[1].origin is ReportOrigin.WEB_ASSESSMENT
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["MSFT"]
    assert harness.post_count() == 1
    assert len(harness.cli_calls()) == 2
    assert set(harness.s3.objects) == {
        report_object_key(web_report_id),
        report_object_key(claude_report_id),
    }

    # Attaching a later DCF revision replicates cleanly without writing to Sheets.
    harness.clock.advance(timedelta(minutes=10))
    web_source_id = harness.store.get_report(web_report_id).ingested.report.sources[0].id
    rev, created = harness.store.attach_dcf_revision(
        web_report_id,
        _available_scenarios(
            "420.00",
            as_of=harness.clock(),
            source_id=web_source_id,
            currency="USD",
        ),
        calculated_at=harness.clock(),
        idempotency_key="dcf-rev-1",
    )
    assert created is True
    assert rev.revision_number == 1
    assert harness.drain_r2().acked == 1
    assert harness.post_count() == 1


def test_ac2_cleanup_restart_access_control_pdf_and_no_leaks(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC2: After 25h cleanup + restart, raw jobs vanish, ACLs hold, PDFs work, no leaks."""
    harness = _RehearsalHarness(tmp_path)
    with caplog.at_level(logging.DEBUG):
        facts_id, rejected_id, accepted_id = _run_web_assessment_flow(harness)
        harness.drain_watchlist()
        harness.drain_r2()

        owner, owner_headers = harness.login_owner()
        harness.clock.advance(timedelta(minutes=15))
        claude_payload = _claude_export(
            run_id="claude-msft-ac2",
            completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
            symbol="MSFT",
            venue="NMS",
            currency="USD",
            name="MSFT",
        )
        _, confirm_resp = harness.import_claude(owner, owner_headers, claude_payload)
        assert confirm_resp.status_code == 200
        claude_id = confirm_resp.json()["report_id"]
        harness.drain_r2()

        # Advance 25 hours, clean up raw ad-hoc jobs and restart the whole stack.
        adhoc_folders = ("requests", "status", "results", "archival", "archive_status")
        for folder in adhoc_folders:
            directory = harness.adhoc_store.root / folder
            assert directory.is_dir(), f"expected ad-hoc folder {directory}"
            assert list(directory.iterdir()), f"expected files in {directory} before cleanup"

        harness.clock.advance(ADHOC_LIFETIME + timedelta(hours=1))
        harness.adhoc_store.cleanup()
        harness.restart()

        # Raw job files are completely gone.
        for jid in (facts_id, rejected_id, accepted_id):
            assert harness.adhoc_store.job(jid) is None
            assert harness.adhoc_store.status(jid) is None
            assert harness.adhoc_store.archival_grant(jid) is None
            assert harness.adhoc_store.archive_status(jid) is None
        for folder in adhoc_folders:
            directory = harness.adhoc_store.root / folder
            assert directory.is_dir(), f"expected ad-hoc folder {directory}"
            assert list(directory.iterdir()) == []

        # Every R2 object stays strictly inside reports/v1/<32-hex>.json (no raw jobs).
        assert all(REPORT_KEY_RE.fullmatch(key) for key in harness.s3.objects)

        # Private reader device can read archive, detail, sources and PDFs.
        reader, reader_headers = harness.login_reader()
        list_resp = reader.get(REPORTS_LIST_PATH)
        assert list_resp.status_code == 200
        _assert_private_no_store(list_resp)
        items = list_resp.json()["items"]
        assert len(items) == 2

        detail_resp = reader.get(f"/api/reports/{claude_id}")
        assert detail_resp.status_code == 200
        _assert_private_no_store(detail_resp)
        detail = detail_resp.json()
        assert detail["sources"]
        assert CLAUDE_SENTINEL in json.dumps(detail, ensure_ascii=False)

        pdf_resp = reader.get(f"/api/reports/{claude_id}/pdf")
        assert pdf_resp.status_code == 200
        _assert_private_no_store(pdf_resp)
        assert pdf_resp.headers["content-type"] == "application/pdf"
        assert "attachment;" in pdf_resp.headers["content-disposition"]
        _, pdf_text = _extract_pdf_text(pdf_resp.content)
        assert CLAUDE_SENTINEL in pdf_text
        assert "äöü" in pdf_text and "ß" in pdf_text and "€" in pdf_text

        # Non-owner reader cannot initiate any write or owner-only read.
        assert reader.post(
            ri.IMPORT_PREVIEW_PATH, json=claude_payload, headers=reader_headers
        ).status_code == 403
        assert reader.post(
            ri.IMPORT_CONFIRM_PATH,
            json={"preview_token": "0" * 32, "report": claude_payload},
            headers=reader_headers,
        ).status_code == 403
        assert reader.post(
            f"/api/reports/{claude_id}/delete",
            json={"expected_version": 1, "confirmed": True},
            headers=reader_headers,
        ).status_code == 403
        assert reader.post(
            f"/api/reports/{claude_id}/retry",
            json={"expected_version": 1},
            headers=reader_headers,
        ).status_code == 403
        assert reader.post(
            f"/api/reports/{claude_id}/resolve",
            json={"action": "dismiss", "expected_version": 1, "confirmed": True},
            headers=reader_headers,
        ).status_code == 403
        assert reader.get(REPORTS_REMOVAL_DECISIONS_PATH).status_code == 403
        assert reader.post(
            "/api/adhoc/requests",
            json={
                "kind": ASSESSMENT_KIND,
                "ticker": "MSFT",
                "facts_id": "00000000-0000-4000-8000-000000000001",
                "consent": True,
                "archive": True,
                "archival_notice": True,
            },
            headers=reader_headers,
        ).status_code == 403

        # Unauthenticated tailnet peer may read archive/PDF (private_reader),
        # but is rejected (401) on owner-only endpoints and mutations.
        anon = harness.client()
        assert anon.get(REPORTS_LIST_PATH).status_code == 200
        assert anon.get(f"/api/reports/{claude_id}").status_code == 200
        assert anon.get(f"/api/reports/{claude_id}/pdf").status_code == 200
        assert anon.get(REPORTS_REMOVAL_DECISIONS_PATH).status_code == 401
        assert anon.post(
            ri.IMPORT_PREVIEW_PATH,
            json=claude_payload,
            headers={"Origin": ORIGIN, "Host": HOST},
        ).status_code == 401
        assert anon.post(
            f"/api/reports/{claude_id}/delete",
            json={"expected_version": 1, "confirmed": True},
            headers={"Origin": ORIGIN, "Host": HOST},
        ).status_code == 401

        # Outside (non-tailnet) peer is rejected even with a valid owner cookie.
        outside = harness.client(peer=OUTSIDE_PEER)
        owner, owner_headers = harness.login_owner()
        for name, value in owner.cookies.items():
            outside.cookies.set(name, value)
        assert outside.get(REPORTS_LIST_PATH).status_code == 403
        assert outside.get(f"/api/reports/{claude_id}").status_code == 403
        assert outside.get(f"/api/reports/{claude_id}/pdf").status_code == 403

        bad_host = harness.client(host="evil.example.invalid")
        assert bad_host.get(REPORTS_LIST_PATH).status_code == 403

        assert owner.post(
            f"/api/reports/{claude_id}/delete",
            json={"expected_version": 1, "confirmed": True},
            headers={"Origin": ORIGIN, "Host": HOST},
        ).status_code == 403

        # Authenticated owner retains access to owner-only management endpoints.
        assert owner.get(REPORTS_REMOVAL_DECISIONS_PATH).status_code == 200

        # No report history leaks into snapshots, API summaries, static files or logs.
        all_sentinels = [
            WEB_SENTINEL,
            CLAUDE_SENTINEL,
            *(item["report_id"] for item in items),
        ]
        for snap_file in harness.snap_dir.rglob("*"):
            if snap_file.is_file():
                body = snap_file.read_text(encoding="utf-8", errors="ignore")
                for marker in all_sentinels:
                    assert marker not in body
        for endpoint in ("/api/status", "/api/depot", "/api/watchlist"):
            resp = owner.get(endpoint)
            assert resp.status_code == 200, f"{endpoint} returned {resp.status_code}"
            for marker in all_sentinels:
                assert marker not in resp.text
        for static_file in STATIC_DIR.rglob("*"):
            if static_file.is_file():
                body = static_file.read_text(encoding="utf-8", errors="ignore")
                for marker in all_sentinels:
                    assert marker not in body

    for marker in (WEB_SENTINEL, CLAUDE_SENTINEL):
        assert marker not in caplog.text


def test_ac3_lost_sheet_ack_duplicate_import_and_conflicting_identity(
    tmp_path: Path,
) -> None:
    """AC3: Lost Sheet ack reconciles without duplicate; duplicate import replays; conflicts stay visible."""
    confl_isin_sheet = "DE0000000017"
    confl_isin_report = "DE0000000025"
    harness = _RehearsalHarness(
        tmp_path,
        instruments=[
            _inst_row(
                isin="DE0000000033",
                name="Ack Test AG",
                yahoo_symbol="ACKT.DE",
                yahoo_venue="GER",
                waehrung="EUR",
            ),
            _inst_row(
                isin=confl_isin_sheet,
                name="Conflict Test AG",
                yahoo_symbol="CNFL.DE",
                yahoo_venue="GER",
                waehrung="EUR",
                geprueft="2026-10-01",
            ),
        ],
        instrument_records=(
            InstrumentRecord(
                isin=confl_isin_sheet,
                name="Conflict Test AG",
                instrument_type=InstrumentType.STOCK,
                source_row=3,
                equity_form=EquityForm.SHARE,
                yahoo_symbol="CNFL.DE",
                yahoo_venue="GER",
                currency="EUR",
                verified_on=date(2026, 10, 1),
            ),
        ),
    )
    owner, headers = harness.login_owner()

    # 1. Lost acknowledgement after Sheet commit.
    ack_payload = _claude_export(
        run_id="claude-ack-1",
        completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
        symbol="ACKT.DE",
        venue="GER",
        currency="EUR",
        isin="DE0000000033",
        name="Ack Test AG",
    )
    _, ack_confirm = harness.import_claude(owner, headers, ack_payload)
    assert ack_confirm.status_code == 200
    ack_report_id = ack_confirm.json()["report_id"]

    harness.sheets_session.drop_post_response = True
    first_drain = harness.drain_watchlist()
    assert first_drain.paused == 1
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["ACKT.DE"]
    posts_after_drop = harness.post_count()
    assert posts_after_drop == 1

    # Restart, restore connection, explicitly retry, and reconcile without appending.
    harness.sheets_session.drop_post_response = False
    harness.clock.advance(timedelta(minutes=5))
    harness.restart()
    ack_intent = harness.store.list_intents(ack_report_id)[0]
    retry_watchlist_intent(harness.store, ack_intent.intent_id)
    recovery_drain = harness.drain_watchlist()
    assert recovery_drain.completed == 1
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["ACKT.DE"]
    assert harness.post_count() == posts_after_drop  # Reconciled by read, zero extra POST.
    assert len(harness.cli_calls()) == 0

    # 2. Duplicate import replay adds no report, intent, Watchlist row or model start.
    owner, headers = harness.login_owner()
    _, replay_confirm = harness.import_claude(owner, headers, ack_payload)
    assert replay_confirm.status_code == 200
    assert replay_confirm.json()["report_id"] == ack_report_id
    assert replay_confirm.json()["created"] is False
    assert len(harness.store.list_history().items) == 1
    assert len(harness.store.list_intents()) == 1
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["ACKT.DE"]
    assert harness.post_count() == posts_after_drop
    assert len(harness.cli_calls()) == 0

    # 3. Conflicting identity is never auto-written and remains visible for owner review.
    harness.clock.advance(timedelta(minutes=5))
    conflict_payload = _claude_export(
        run_id="claude-conflict-1",
        completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
        symbol="CNFL.DE",
        venue="GER",
        currency="EUR",
        isin=confl_isin_report,
        name="Conflict Test AG",
    )
    _, conflict_confirm = harness.import_claude(owner, headers, conflict_payload)
    assert conflict_confirm.status_code == 200
    conflict_report_id = conflict_confirm.json()["report_id"]

    harness.drain_watchlist()
    assert _non_empty_watchlist_symbols(harness.sheets_session) == ["ACKT.DE"]
    assert harness.post_count() == posts_after_drop

    detail_resp = owner.get(f"/api/reports/{conflict_report_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["identity"]["status"] == IdentityStatus.PROVISIONAL.value
    wl_status = detail["statuses"]["watchlist"]
    assert wl_status["status"] == WatchlistIntentStatus.FAILED.value
    assert wl_status["last_outcome"] == "conflict"
    assert wl_status["recovery_action"] == "manual_review"


def test_ac4_direct_sheet_removal_decisions_reappearance_failed_refresh_and_readd(
    tmp_path: Path,
) -> None:
    """AC4: Direct removal preserves history; keep/defer/delete/reappear/failed refresh/re-add."""
    def _seed_share(harness: _RehearsalHarness, client, headers, *, run_id: str, sym: str, isin: str, name: str) -> str:
        harness.clock.advance(timedelta(minutes=2))
        payload = _claude_export(
            run_id=run_id,
            completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
            symbol=sym,
            venue="GER",
            currency="EUR",
            isin=isin,
            name=name,
        )
        _, resp = harness.import_claude(client, headers, payload)
        assert resp.status_code == 200, resp.text
        return resp.json()["report_id"]

    harness = _RehearsalHarness(
        tmp_path,
        instruments=[
            _inst_row(isin="DE0000000041", name="Defer AG", yahoo_symbol="DEFR.DE", yahoo_venue="GER", waehrung="EUR"),
            _inst_row(isin="DE0000000058", name="Keep AG", yahoo_symbol="KEEP.DE", yahoo_venue="GER", waehrung="EUR"),
            _inst_row(isin="DE0000000066", name="Reappear AG", yahoo_symbol="REAP.DE", yahoo_venue="GER", waehrung="EUR"),
            _inst_row(isin="DE0000000074", name="Delete AG", yahoo_symbol="DELM.DE", yahoo_venue="GER", waehrung="EUR"),
        ],
    )
    owner, headers = harness.login_owner()
    defer_id = _seed_share(harness, owner, headers, run_id="r-defer", sym="DEFR.DE", isin="DE0000000041", name="Defer AG")
    keep_id = _seed_share(harness, owner, headers, run_id="r-keep", sym="KEEP.DE", isin="DE0000000058", name="Keep AG")
    reap_id = _seed_share(harness, owner, headers, run_id="r-reap", sym="REAP.DE", isin="DE0000000066", name="Reappear AG")
    del_id = _seed_share(harness, owner, headers, run_id="r-del", sym="DELM.DE", isin="DE0000000074", name="Delete AG")
    assert harness.drain_watchlist().completed == 4
    assert sorted(_non_empty_watchlist_symbols(harness.sheets_session)) == [
        "DEFR.DE", "DELM.DE", "KEEP.DE", "REAP.DE",
    ]
    posts_before = harness.post_count()

    # Remove all four directly in Sheets.
    for sym in ("DEFR.DE", "KEEP.DE", "REAP.DE", "DELM.DE"):
        _delete_watchlist_row_by_symbol(harness.sheets_session, sym)

    # Failed or cached refresh creates zero removal questions.
    harness.clock.advance(timedelta(minutes=5))
    failed_obs = harness.observe_sheet(status=SnapshotStatus.FAILED)
    assert failed_obs.observed is False
    cached_obs = harness.observe_sheet(using_cached_stand=True)
    assert cached_obs.observed is False
    assert harness.store.list_removal_questions() == ()

    # Authoritative complete refresh opens one pending question per removed share.
    harness.clock.advance(timedelta(minutes=5))
    obs = harness.observe_sheet(status=SnapshotStatus.COMPLETE)
    assert obs.observed is True
    questions = {
        q.affected_report_ids[0]: q
        for q in harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING)
    }
    assert set(questions) == {defer_id, keep_id, reap_id, del_id}

    # History reads never re-add shares to the Watchlist.
    assert owner.get(REPORTS_LIST_PATH).status_code == 200
    for rid in (defer_id, keep_id, reap_id, del_id):
        assert owner.get(f"/api/reports/{rid}").status_code == 200
        assert owner.get(f"/api/reports/{rid}/pdf").status_code == 200
    harness.drain_watchlist()
    assert _non_empty_watchlist_symbols(harness.sheets_session) == []
    assert harness.post_count() == posts_before

    # 1. Defer (dismiss): question persists as deferred across restart; report preserved.
    q_defer = questions[defer_id]
    defer_resp = owner.post(
        f"{REPORTS_REMOVAL_DECISIONS_PATH}/{q_defer.question_id}",
        json={
            "action": "dismiss",
            "membership_loss_key": q_defer.membership_loss_key,
            "report_ids": list(q_defer.affected_report_ids),
            "confirmed": True,
        },
        headers=headers,
    )
    assert defer_resp.status_code == 200, defer_resp.text
    assert defer_resp.json()["deferred"] is True
    assert owner.get(f"/api/reports/{defer_id}").status_code == 200

    # 2. Keep: records decision, report preserved, subsequent refresh does not re-ask.
    q_keep = questions[keep_id]
    keep_resp = owner.post(
        f"{REPORTS_REMOVAL_DECISIONS_PATH}/{q_keep.question_id}",
        json={
            "action": "keep",
            "membership_loss_key": q_keep.membership_loss_key,
            "report_ids": list(q_keep.affected_report_ids),
            "confirmed": True,
        },
        headers=headers,
    )
    assert keep_resp.status_code == 200, keep_resp.text
    assert owner.get(f"/api/reports/{keep_id}").status_code == 200

    # 3. Reappearance: re-adding REAP.DE invalidates its pending removal question.
    harness.sheets_session.workbooks[SHEET_ID]["Watchlist"].append(
        _wl_row(name="Reappear AG", symbol="REAP.DE", exchange="GER", currency="EUR", isin="DE0000000066")
    )
    harness.clock.advance(timedelta(minutes=5))
    harness.observe_sheet(status=SnapshotStatus.COMPLETE)
    reap_q_after = next(
        q for q in harness.store.list_removal_questions() if q.question_id == questions[reap_id].question_id
    )
    assert reap_q_after.status is RemovalQuestionStatus.INVALIDATED
    assert owner.get(f"/api/reports/{reap_id}").status_code == 200

    # 4. Confirmed deletion: deletes report locally after authoritative absence recheck.
    q_del = questions[del_id]
    del_version = harness.store.get_report(del_id).generation
    del_resp = owner.post(
        f"{REPORTS_REMOVAL_DECISIONS_PATH}/{q_del.question_id}",
        json={
            "action": "delete",
            "membership_loss_key": q_del.membership_loss_key,
            "report_ids": list(q_del.affected_report_ids),
            "versions": {del_id: del_version},
            "confirmed": True,
        },
        headers=headers,
    )
    assert del_resp.status_code == 200, del_resp.text
    assert owner.get(f"/api/reports/{del_id}").status_code == 404
    assert owner.get(f"/api/reports/{del_id}/pdf").status_code == 404

    # Restart confirms keep/defer/reappear/delete state survives disk reload.
    harness.restart()
    owner, headers = harness.login_owner()
    decisions_resp = owner.get(REPORTS_REMOVAL_DECISIONS_PATH)
    assert decisions_resp.status_code == 200
    assert decisions_resp.json()["items"] == []
    deferred_resp = owner.get(
        REPORTS_REMOVAL_DECISIONS_PATH, params={"include_deferred": "true"}
    )
    assert deferred_resp.status_code == 200
    assert [item["question_id"] for item in deferred_resp.json()["items"]] == [
        q_defer.question_id
    ]
    # Deferred question stays pending with dismissed_at across restart.
    deferred_after = next(
        q for q in harness.store.list_removal_questions() if q.question_id == q_defer.question_id
    )
    assert deferred_after.status is RemovalQuestionStatus.PENDING
    assert deferred_after.dismissed_at is not None
    # Subsequent authoritative refresh does not reopen a question for the kept share.
    harness.clock.advance(timedelta(minutes=5))
    harness.observe_sheet(status=SnapshotStatus.COMPLETE)
    keep_questions_after = [
        q for q in harness.store.list_removal_questions(status=RemovalQuestionStatus.PENDING)
        if keep_id in q.affected_report_ids
    ]
    assert keep_questions_after == []
    assert harness.store.get_report(defer_id) is not None
    assert harness.store.get_report(keep_id) is not None
    assert harness.store.get_report(reap_id) is not None
    assert harness.store.get_report(del_id) is None

    # A brand-new approved analysis for a previously removed share may add it once.
    new_id = _seed_share(
        harness, owner, headers, run_id="r-del-readd", sym="DELM.DE", isin="DE0000000074", name="Delete AG"
    )
    assert new_id != del_id
    assert harness.drain_watchlist().completed == 1
    assert sorted(_non_empty_watchlist_symbols(harness.sheets_session)) == ["DELM.DE", "REAP.DE"]
    posts_after_readd = harness.post_count()
    assert harness.drain_watchlist().processed == 0
    assert harness.post_count() == posts_after_readd


def test_ac5_delete_during_r2_outage_retry_and_restore_into_empty_store(
    tmp_path: Path,
) -> None:
    """AC5: Delete during R2 outage gives immediate 404; retry + restore keeps only survivors."""
    harness = _RehearsalHarness(
        tmp_path,
        instruments=[
            _inst_row(isin="DE0000000082", name="Keep Replica AG", yahoo_symbol="KREP.DE", yahoo_venue="GER", waehrung="EUR"),
            _inst_row(isin="DE0000000090", name="Drop Replica AG", yahoo_symbol="DREP.DE", yahoo_venue="GER", waehrung="EUR"),
        ],
    )
    owner, headers = harness.login_owner()

    keep_payload = _claude_export(
        run_id="r2-keep-1",
        completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
        symbol="KREP.DE",
        venue="GER",
        currency="EUR",
        isin="DE0000000082",
        name="Keep Replica AG",
    )
    _, keep_confirm = harness.import_claude(owner, headers, keep_payload)
    assert keep_confirm.status_code == 200
    keep_id = keep_confirm.json()["report_id"]

    harness.clock.advance(timedelta(minutes=5))
    drop_payload = _claude_export(
        run_id="r2-drop-1",
        completed_at=harness.clock().isoformat().replace("+00:00", "Z"),
        symbol="DREP.DE",
        venue="GER",
        currency="EUR",
        isin="DE0000000090",
        name="Drop Replica AG",
    )
    _, drop_confirm = harness.import_claude(owner, headers, drop_payload)
    assert drop_confirm.status_code == 200
    drop_id = drop_confirm.json()["report_id"]

    # Attach two DCF revisions to the surviving report and one to the deleted report.
    keep_source_id = harness.store.get_report(keep_id).ingested.report.sources[0].id
    drop_source_id = harness.store.get_report(drop_id).ingested.report.sources[0].id
    harness.clock.advance(timedelta(minutes=2))
    harness.store.attach_dcf_revision(
        keep_id,
        _available_scenarios("100.00", as_of=harness.clock(), source_id=keep_source_id, origin="claude_import"),
        calculated_at=harness.clock(),
        idempotency_key="keep-rev-1",
    )
    harness.clock.advance(timedelta(minutes=2))
    harness.store.attach_dcf_revision(
        keep_id,
        _available_scenarios("115.00", as_of=harness.clock(), source_id=keep_source_id, origin="claude_import"),
        calculated_at=harness.clock(),
        idempotency_key="keep-rev-2",
    )
    harness.store.attach_dcf_revision(
        drop_id,
        _available_scenarios("80.00", as_of=harness.clock(), source_id=drop_source_id, origin="claude_import"),
        calculated_at=harness.clock(),
        idempotency_key="drop-rev-1",
    )

    assert harness.drain_watchlist().completed == 2
    assert harness.drain_r2().acked == 2
    posts_before_delete = harness.post_count()
    drop_version = harness.store.get_report(drop_id).generation

    # Confirm deletion while R2 is unreachable.
    harness.s3.outage = True
    del_resp = owner.post(
        f"/api/reports/{drop_id}/delete",
        json={"expected_version": drop_version, "confirmed": True},
        headers=headers,
    )
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json()["deleted"] is True

    # Local reads return 404 immediately; Watchlist membership is untouched.
    assert owner.get(f"/api/reports/{drop_id}").status_code == 404
    assert owner.get(f"/api/reports/{drop_id}/pdf").status_code == 404
    assert [item["report_id"] for item in owner.get(REPORTS_LIST_PATH).json()["items"]] == [keep_id]
    assert sorted(_non_empty_watchlist_symbols(harness.sheets_session)) == ["DREP.DE", "KREP.DE"]

    # Replica drain during outage defers the deletion op cleanly.
    outage_drain = harness.drain_r2()
    assert outage_drain.retried == 1
    assert outage_drain.acked == 0
    pending_ops = [op for op in harness.store.list_replica_ops(drop_id) if op.op_type is ReplicaOpType.DELETE]
    assert len(pending_ops) == 1
    assert pending_ops[0].status is ReplicaOpStatus.RETRYABLE

    # Recover from outage across restart and retry drain.
    harness.s3.outage = False
    harness.clock.advance(timedelta(minutes=5))
    harness.restart()
    retry_drain = harness.drain_r2()
    assert retry_drain.acked == 1
    assert harness.post_count() == posts_before_delete

    # Restore R2 replica into a completely empty test store.
    empty_dir = tmp_path / "restored_reports"
    empty_store = SqliteAnalysisReportStore(empty_dir, clock=harness.clock)
    rehearsal = harness.r2.rehearse_restore(empty_store)
    assert rehearsal.restored_report_ids == (keep_id,)
    assert rehearsal.excluded_deleted_ids == (drop_id,)
    assert rehearsal.watchlist_intents_created == 0
    assert rehearsal.replica_ops_created == 0

    assert empty_store.get_report(drop_id) is None
    assert empty_store.get_report(keep_id) is not None
    restored_revs = empty_store.list_dcf_revisions(keep_id)
    assert [rev.revision_number for rev in restored_revs] == [1, 2]
    assert restored_revs[0].scenarios.base.value_per_share == Decimal("100.00")
    assert restored_revs[1].scenarios.base.value_per_share == Decimal("115.00")

    # Draining the restored store replays zero Watchlist writes.
    restored_drain = drain_watchlist_intents(
        empty_store,
        harness.writer,
        lock_dir=harness.lock_dir,
        spreadsheet_id=SHEET_ID,
        owner_ref=OWNER_REF,
        clock=harness.clock,
    )
    assert restored_drain.processed == 0
    assert harness.post_count() == posts_before_delete


def test_disabled_feature_and_demo_mode_compatibility(tmp_path: Path) -> None:
    """Default disabled configuration and demo mode isolate report routes without breaking dashboard."""
    snap_dir = tmp_path / "snapshot"
    copy_demo_snapshot(snap_dir)

    # 1. Feature off by default.
    off_app = create_app(SnapshotSource.from_dir(snap_dir))
    off_client = TestClient(off_app, base_url=ORIGIN, client=(TAILNET, 50000))
    for path in (
        REPORTS_LIST_PATH,
        f"/api/reports/{'0' * 32}",
        f"/api/reports/{'0' * 32}/pdf",
        REPORTS_REMOVAL_DECISIONS_PATH,
    ):
        assert off_client.get(path).status_code in (404, 503)
    assert off_client.post(ri.IMPORT_PREVIEW_PATH, json={}).status_code in (404, 503)
    assert off_client.get("/api/status").status_code == 200
    assert off_client.get("/api/watchlist").status_code == 200

    # 2. Demo mode ignores injected report access/store and keeps dashboard working.
    store = SqliteAnalysisReportStore(tmp_path / "demo_ignored_reports", clock=lambda: FIXED_NOW)
    access_cfg = ra.ReportAccessConfig(
        enabled=True,
        writer_enabled=True,
        oidc=ra.ReportOidcConfig(
            issuer=ISSUER,
            owner_subject=OWNER_SUB,
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            origin=ORIGIN,
        ),
        http_transport=FakeOidcProvider(lambda: FIXED_NOW).transport,
    )
    demo_app = create_app(
        SnapshotSource.from_demo(),
        report_access=access_cfg,
        report_store=store,
        clock=lambda: FIXED_NOW,
    )
    demo_client = TestClient(demo_app, base_url=ORIGIN, client=(TAILNET, 50000))
    assert demo_client.get(REPORTS_LIST_PATH).status_code == 404
    assert demo_client.get("/api/status").status_code == 200
    assert demo_client.get("/api/watchlist").status_code == 200
