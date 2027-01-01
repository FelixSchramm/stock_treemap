"""Tests for "Aktualisieren" in the web app: Tailnet guard, request files, status and the header button."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from js_runtime import run_js
from test_backend_daily import settings as settings
from test_backend_daily import sources as sources
from test_backend_requests import _dispatch_mocks, _submit
from test_backend_requests import assumptions_queue as assumptions_queue
from test_backend_requests import queue as queue
from test_web_auth import _OWNER, _headers, _sign_in
from test_web_auth import _private as _hosted_private
from test_web_auth import hosted as hosted

from portfolio_dashboard import request_client
from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend.adhoc import ADHOC_LIFETIME, AdhocStore
from portfolio_dashboard.fundamentals_cache import store_key
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.request_client import (
    CONFLICT_TEXT,
    DEMO_DISABLED_NOTE,
    DEMO_SAVE_DISABLED_NOTE,
    FULL_REFRESH_NOTE,
    NIGHTLY_NOTE,
    PARTIAL_SAVE_ERROR_TEXT,
    REQUEST_ERROR_TEXT,
    TIMEOUT_TEXT,
    AdhocRequestClient,
    LocalRequestClient,
)
from portfolio_dashboard.scenario_codec import decode_document
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.valuation_detail import NOT_SAVED_TEXT, NUMBER_HELP
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import server
from portfolio_dashboard.web.server import (
    ADHOC_DISABLED_MESSAGE,
    ADHOC_HEADER,
    FORBIDDEN_MESSAGE,
    NO_INPUTS_MESSAGE,
    NO_SAVE_INPUTS_MESSAGE,
    STATIC_DIR,
    UNKNOWN_ADHOC_MESSAGE,
    create_app,
)
from portfolio_dashboard.web.views.adhoc import _demo_facts

NOW = datetime(2026, 10, 23, 13, 0, tzinfo=UTC)
FULL = {"kind": "full", "key": None}
TAILNET = "100.101.1.2"
FAKE_DOM = Path(__file__).resolve().parent / "fake_dom.mjs"


@pytest.fixture
def folders(tmp_path):
    """Return a private inbox that does not exist yet and a copy of the demo snapshot as real data."""
    snapshot = tmp_path / "snapshot"
    copy_demo_snapshot(snapshot)
    return tmp_path / "web-inputs", snapshot


def _client(folders, address: str = TAILNET) -> TestClient:
    """Create a client at ``address`` of a server with request inbox."""
    inputs, snapshot = folders
    writer = LocalRequestClient(inputs, snapshot, clock=lambda: NOW)
    # The manifest cache must not depend on how fast the test runs.
    source = SnapshotSource.from_dir(snapshot, clock=lambda: NOW)
    return TestClient(create_app(source, requests=writer, clock=lambda: NOW), client=(address, 50000))


def _files(folders) -> list[Path]:
    """List everything below the inbox, including temporary files."""
    return [path for path in folders[0].rglob("*") if path.is_file()]


def _report(folders, request_id: str, status: str, **fields: object) -> None:
    """Write the status file ``poll`` mirrors into the snapshot directory."""
    directory = folders[1] / "status"
    directory.mkdir(exist_ok=True)
    (directory / f"{request_id}.json").write_text(json.dumps({"id": request_id, "status": status, **fields}))


@pytest.mark.parametrize("address", [TAILNET, "100.64.0.0", "100.127.255.255", "127.0.0.1"])
def test_post_from_the_tailnet_writes_one_request_file(folders, address):
    """AC1: one file named after a UUID4 with exactly the fields ``poll`` expects."""
    response = _client(folders, address).post("/api/requests", json=FULL)

    assert response.status_code == 200
    request_id = response.json()["id"]
    assert UUID(request_id).version == 4
    assert response.json() == {
        "id": request_id, "status": "queued", "label": "wartet", "final": False, "reload": False,
    }
    [path] = _files(folders)
    assert path == folders[0].resolve() / "requests" / f"{request_id}.json"
    assert json.loads(path.read_bytes()) == {"id": request_id, **FULL, "requested_at": NOW.isoformat()}


def test_hosted_refresh_requires_owner_origin_csrf_and_direct_peer(hosted, folders, monkeypatch):
    """AC3: rejected requests never reach the submission or parse the body."""
    writer = LocalRequestClient(*folders, clock=hosted.clock)
    submit = Mock(wraps=writer.submit_refresh)
    monkeypatch.setattr(writer, "submit_refresh", submit)
    app = hosted.app(requests=writer)
    owner, member, anonymous = (hosted.client(app) for _ in range(3))
    owner_headers = _headers(_sign_in(owner, _OWNER))
    member_headers = _headers(_sign_in(member))
    foreign_peer = hosted.client(app, peer="198.51.100.2")
    foreign_peer.cookies.update(owner.cookies)
    path = "/api/requests"
    for browser, headers, status in (
        (anonymous, owner_headers, 401),
        (member, member_headers, 403),
        (owner, {"Origin": owner_headers["Origin"]}, 403),
        (owner, member_headers, 403),
        (owner, {**owner_headers, "Origin": "https://other.example.test"}, 403),
        (owner, {**owner_headers, "X-Forwarded-For": TAILNET}, 403),
        (owner, {**owner_headers, "X-Forwarded-Proto": "https"}, 403),
        (foreign_peer, owner_headers, 403),
    ):
        _hosted_private(browser.post(path, headers=headers, content=b"synthetic invalid JSON"), status)
    submit.assert_not_called()
    assert _files(folders) == []

    tailnet = hosted.client(app, peer=TAILNET)
    tailnet.cookies.update(owner.cookies)
    response = _hosted_private(tailnet.post(path, headers=owner_headers, json=FULL), 200)
    assert response.json()["status"] == "queued"
    submit.assert_called_once_with("full", None)
    assert len(_files(folders)) == 1


@pytest.mark.parametrize(
    ("address", "headers"),
    [
        ("192.168.1.5", {}),
        ("100.63.255.255", {}),
        ("100.128.0.0", {}),
        ("127.0.0.2", {}),
        ("::1", {}),
        ("testclient", {}),
        (TAILNET, {"X-Forwarded-For": "100.101.1.2"}),
        (TAILNET, {"x-real-ip": "100.101.1.2"}),
        ("127.0.0.1", {"Forwarded": "for=100.101.1.2"}),
        ("127.0.0.1", {"X-Forwarded-For": ""}),
    ],
)
def test_post_from_elsewhere_or_through_a_proxy_is_forbidden(folders, address, headers):
    """AC1: other addresses and every proxy header get 403 and write nothing."""
    response = _client(folders, address).post("/api/requests", json=FULL, headers=headers)

    assert (response.status_code, response.json()) == (403, {"detail": FORBIDDEN_MESSAGE})
    assert _files(folders) == []


def test_guard_covers_every_post_before_the_body_is_read(folders):
    """The guard sits before routing and validation, so later write endpoints are covered as well."""
    client = _client(folders, "192.168.1.5")

    assert client.post("/api/later", json={}).status_code == 403
    assert client.post("/api/requests", content=b"{").status_code == 403
    assert client.get("/api/status").status_code == 200


def test_pending_request_of_the_same_kind_and_key_is_reused(folders):
    """AC2: a second identical request returns the first id, another kind or key gets its own."""
    client = _client(folders)

    def submit(kind: str, key: str | None = None) -> str:
        """File one request and return its id."""
        return client.post("/api/requests", json={"kind": kind, "key": key}).json()["id"]

    full = submit("full")
    assert submit("full") == full
    msft = submit("company", "MSFT")
    assert submit("company", "MSFT") == msft
    sap = submit("company", "SAP.DE")
    assert len({full, msft, sap}) == len(_files(folders)) == 3

    # Running still counts as pending; ``poll`` removes the file once the run is over.
    _report(folders, full, "running")
    assert client.post("/api/requests", json=FULL).json()["label"] == "läuft"
    (folders[0] / "requests" / f"{full}.json").unlink()
    assert submit("full") != full


def test_simultaneous_requests_share_one_file(folders):
    """AC2: phone and desktop asking at the same moment get one run, not two."""
    writer = LocalRequestClient(*folders, clock=lambda: NOW)

    with ThreadPoolExecutor(8) as pool:
        ids = {pending.id for pending in pool.map(lambda _: writer.submit_refresh("full"), range(8))}

    assert len(ids) == len(_files(folders)) == 1


def test_unusable_files_in_the_inbox_are_not_reused(folders):
    """Files ``poll`` would reject neither stop nor answer a new request."""
    directory = folders[0] / "requests"
    directory.mkdir(parents=True)
    valid = {**FULL, "requested_at": NOW.isoformat()}
    (directory / "not-a-uuid.json").write_text(json.dumps(valid))
    for content in ("{", "[]", "{}", json.dumps({**FULL, "requested_at": "gestern"})):
        (directory / f"{uuid4()}.json").write_text(content)
    known = {path.stem for path in directory.iterdir()}

    response = _client(folders).post("/api/requests", json=FULL)

    assert response.status_code == 200
    assert response.json()["id"] not in known


def test_request_paired_with_assumptions_keeps_its_own_id(folders):
    """The backend matches both files by id, so a pending run must not replace a paired request."""
    writer = LocalRequestClient(*folders, clock=lambda: NOW)
    pending = writer.submit_refresh("valuation")
    paired = str(uuid4())

    assert writer.submit_refresh("valuation", request_id=paired).id == paired
    assert writer.submit_refresh("valuation").id in {pending.id, paired}
    assert len(_files(folders)) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "shell", "key": None},
        {"key": None},
        {"kind": "company", "key": None},
        {"kind": "company", "key": ""},
        {"kind": "company", "key": "../MSFT"},
        {"kind": "full", "key": "MSFT"},
    ],
)
def test_invalid_kind_or_key_is_rejected(folders, body):
    """AC3: an unknown kind and a key that does not fit the kind return 422 and write nothing."""
    assert _client(folders).post("/api/requests", json=body).status_code == 422
    assert _files(folders) == []


def test_body_without_json_content_type_is_rejected(folders):
    """Another website can send such a body from the owner's browser without a preflight."""
    client = _client(folders)

    for headers in ({"Content-Type": "text/plain"}, {}):
        response = client.post("/api/requests", content=json.dumps(FULL), headers=headers)
        assert response.status_code == 422
    assert _files(folders) == []


def test_demo_and_missing_inbox_disable_requests(folders):
    """Both explain themselves, and the server refuses even a request the browser would not send."""
    writer = LocalRequestClient(*folders)
    demo = create_app(SnapshotSource.from_demo(), requests=writer)
    unconfigured = create_app(SnapshotSource.from_dir(folders[1]))
    assert _client(folders).get("/api/requests").json() == {
        "available": True, "message": None,
        "notes": {"full": f"{FULL_REFRESH_NOTE} {NIGHTLY_NOTE}", "company": NIGHTLY_NOTE},
    }

    for app, note in ((demo, DEMO_DISABLED_NOTE), (unconfigured, NO_INPUTS_MESSAGE)):
        client = TestClient(app, client=(TAILNET, 50000))
        assert client.get("/api/requests").json() == {"available": False, "message": note, "notes": None}
        for response in (client.post("/api/requests", json=FULL), client.get(f"/api/requests/{uuid4()}")):
            assert (response.status_code, response.json()) == (503, {"detail": note})
    assert _files(folders) == []


def test_failed_write_is_reported_without_the_path(folders, monkeypatch):
    """A full or read-only disk answers with the known German text and leaves no path in it."""
    def fail(path, data):
        """Stand in for a write error of the disk."""
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(request_client, "_write_atomic", fail)

    response = _client(folders).post("/api/requests", json=FULL)

    assert (response.status_code, response.json()) == (503, {"detail": REQUEST_ERROR_TEXT})


@pytest.mark.parametrize(
    ("status", "fields", "expected"),
    [
        ("queued", {}, ("queued", "wartet", False, False)),
        ("running", {}, ("running", "läuft", False, False)),
        ("done", {}, ("done", "fertig", True, True)),
        ("failed", {"reason": "Testfehler"}, ("failed", "fehlgeschlagen: Testfehler", True, False)),
        ("rate_limited", {"reason": "Tageslimit"}, ("failed", "fehlgeschlagen: Tageslimit", True, False)),
    ],
)
def test_status_file_becomes_the_state_of_the_request(folders, status, fields, expected):
    """The words are the ones Streamlit uses for the same status file."""
    request_id = str(uuid4())
    _report(folders, request_id, status, **fields)

    body = _client(folders).get(f"/api/requests/{request_id}").json()

    assert (body["status"], body["label"], body["final"], body["reload"]) == expected
    assert body["id"] == request_id


def test_status_without_usable_file_waits_and_invalid_id_is_rejected(folders):
    """``poll`` reports within a minute; an id is never used as a path."""
    client = _client(folders)
    broken = str(uuid4())
    _report(folders, broken, "done")
    (folders[1] / "status" / f"{broken}.json").write_text("{")

    assert client.get(f"/api/requests/{uuid4()}").json()["label"] == "wartet"
    assert client.get(f"/api/requests/{broken}").json()["label"] == "wartet"
    assert client.get("/api/requests/manifest").status_code == 422


def test_done_request_makes_the_new_snapshot_visible_at_once(folders):
    """The manifest is cached for a minute; "fertig" must not reload the old stand."""
    client = _client(folders)
    request_id = client.post("/api/requests", json=FULL).json()["id"]
    before = client.get("/api/status").json()["generated_at"]
    path = folders[1] / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, "generated_at": NOW.isoformat()}), encoding="utf-8")

    _report(folders, request_id, "running")
    client.get(f"/api/requests/{request_id}")
    assert client.get("/api/status").json()["generated_at"] == before != NOW.isoformat()
    _report(folders, request_id, "done")
    client.get(f"/api/requests/{request_id}")
    assert client.get("/api/status").json()["generated_at"] == NOW.isoformat()


def test_poll_processes_the_filed_request(queue, settings, sources, monkeypatch):
    """The real ``poll`` accepts the file, and its mirrored status ends the request in the web app."""
    _, publisher, inputs = queue
    _dispatch_mocks(monkeypatch, publisher)
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    client = _client((inputs, publisher.mirror))
    request_id = client.post("/api/requests", json={"kind": "company", "key": "MSFT"}).json()["id"]

    assert cli.main(["poll"]) == 0

    assert client.get(f"/api/requests/{request_id}").json()["label"] == "fertig"
    assert list((inputs / "requests").iterdir()) == []


def test_settings_connect_the_inbox_with_the_snapshot_directory(folders):
    """``DEPOT_INPUTS_DIR`` turns requests on; the status comes from ``PORTFOLIO_SNAPSHOT_DIR``."""
    environ = {"PORTFOLIO_SNAPSHOT_DIR": str(folders[1]), "DEPOT_INPUTS_DIR": f" {folders[0]} "}
    _, requests, _, _ = web_main.parse_settings([], environ)

    request_id = requests.submit_refresh("full").id
    _report(folders, request_id, "done")

    assert [path.stem for path in _files(folders)] == [request_id]
    assert requests.read_status(request_id)["status"] == "done"


def _run(body: str) -> object:
    """Run ``body`` with the fake DOM and ``load("<module>")`` for files in ``static/js``."""
    static_js = json.dumps((STATIC_DIR / "js").as_uri())
    return run_js(
        f"await import({json.dumps(FAKE_DOM.as_uri())});\n"
        f"const load = (name) => import({static_js} + '/' + name);\n"
        f"{body}"
    )


# Header button with fake fetch, clock and timers. ``answers`` are the server's in order, null means offline;
# ``tick`` lets the given milliseconds pass until the next question.
BUTTON_HARNESS = """
const { watchRefresh } = await load("refresh.js");
const flush = () => new Promise((resolve) => setImmediate(resolve));
globalThis.location = { hash: "#/depot" };
const sent = [];
let answers = [];
globalThis.fetch = async (path, { method = "GET", body } = {}) => {
  sent.push([method, path, body && JSON.parse(body)]);
  const answer = answers.shift();
  if (!answer) throw new TypeError("offline");
  const [status, content] = answer;
  return new Response(typeof content === "string" ? content : JSON.stringify(content), { status });
};
let now = 0;
Date.now = () => now;
let timer = null;
const waits = [];
globalThis.setTimeout = (run, ms) => { timer = run; waits.push(ms); };
const tick = async (ms = 10_000) => { now += ms; const run = timer; timer = null; run(); await flush(); };
const button = { addEventListener(type, listener) { this[type] = listener; } };
const click = async () => { button.click(); await flush(); };
const node = { textContent: "" };
const scope = { textContent: "" };
let reloads = 0;
const seen = [];
const note = () => seen.push([node.textContent, button.disabled, reloads]);
const start = async () => { await watchRefresh(button, node, scope, () => { reloads += 1; }); note(); };
"""


def test_button_shows_running_then_done_and_reloads_once(folders):
    """AC4: the answers of the real endpoints lead from "wartet" over "läuft" to "fertig"."""
    client = _client(folders)
    answers = [client.get("/api/requests").json(), client.post("/api/requests", json=FULL).json()]
    request_id = answers[1]["id"]
    for status in ("running", "running", "done"):
        _report(folders, request_id, status)
        answers.append(client.get(f"/api/requests/{request_id}").json())

    result = _run(
        BUTTON_HARNESS
        + f"""
        answers = {json.dumps([[200, answer] for answer in answers])};
        await start();
        await click(); note();
        while (timer) {{ await tick(); note(); }}
        console.log(JSON.stringify({{ seen, sent, waits }}));
        """
    )

    assert result["seen"] == [
        ["", False, 0],
        ["Aktualisierung wartet", True, 0],
        ["Aktualisierung läuft", True, 0],
        ["Aktualisierung läuft", True, 0],
        ["Aktualisierung fertig", False, 1],
    ]
    assert result["sent"] == [
        ["GET", "/api/requests", None], ["POST", "/api/requests", FULL],
        *[["GET", f"/api/requests/{request_id}", None]] * 3,
    ]
    assert result["waits"] == [10_000] * 3


def test_button_reports_failure_and_can_be_used_again():
    """A failed run keeps the view and names the reason; the next tap files a new request."""
    result = _run(
        BUTTON_HARNESS
        + """
        const failed = { label: "fehlgeschlagen: Tageslimit", final: true, reload: false };
        answers = [
          [200, { available: true }],
          [200, { id: "a", label: "wartet" }], [200, failed],
          [403, { detail: "Nicht erlaubt" }], [422, { detail: [{ msg: "x" }] }], [500, "kaputt"], [200, "kaputt"],
        ];
        await start();
        await click(); await tick(); note();
        while (answers.length) { await click(); note(); }
        await click(); note();
        console.log(JSON.stringify(seen));
        """
    )

    assert result == [
        ["", False, 0],
        ["Aktualisierung fehlgeschlagen: Tageslimit", False, 0],
        ["Nicht erlaubt", False, 0],
        ["Der Server meldet einen Fehler (HTTP 422).", False, 0],
        ["Der Server meldet einen Fehler (HTTP 500).", False, 0],
        ["Die Antwort des Servers ist nicht lesbar.", False, 0],
        ["Der Server ist nicht erreichbar.", False, 0],
    ]


def test_button_gives_up_after_thirty_minutes():
    """Polling survives an offline phase and stops with the Streamlit text at the limit."""
    limit = int(timedelta(minutes=30) / timedelta(milliseconds=1))
    result = _run(
        BUTTON_HARNESS
        + f"""
        const running = [200, {{ label: "läuft", final: false, reload: false }}];
        answers = [[200, {{ available: true }}], [200, {{ id: "a", label: "wartet" }}], null, running, running];
        await start();
        await click();
        await tick(); note();
        await tick({limit} - 10_001); note();
        await tick(1); note();
        console.log(JSON.stringify({{ seen, polling: timer !== null }}));
        """
    )

    assert result["seen"][1:] == [
        ["Der Server ist nicht erreichbar.", True, 0],
        ["Aktualisierung läuft", True, 0],
        [TIMEOUT_TEXT, False, 0],
    ]
    assert result["polling"] is False


def test_phone_waking_up_late_still_sees_the_finished_run():
    """A sleeping phone stops the timers; the answer after the limit counts before the timeout."""
    result = _run(
        BUTTON_HARNESS
        + """
        answers = [
          [200, { available: true }], [200, { id: "a", label: "wartet" }],
          [200, { label: "fertig", final: true, reload: true }],
        ];
        await start();
        await click(); await tick(8 * 3_600_000); note();
        console.log(JSON.stringify(seen.at(-1)));
        """
    )

    assert result == ["Aktualisierung fertig", False, 1]


def test_button_is_disabled_with_the_demo_note_and_usable_while_the_server_restarts():
    """The demo names its reason; an unanswered first question must not lock the button."""
    note = json.dumps({"available": False, "message": DEMO_DISABLED_NOTE})
    script = "answers = [%s]; await start(); console.log(JSON.stringify(seen));"

    assert _run(BUTTON_HARNESS + script % f"[200, {note}]") == [[DEMO_DISABLED_NOTE, True, 0]]
    assert _run(BUTTON_HARNESS + script % "null") == [["", False, 0]]


def test_refresh_note_follows_the_open_view(folders):
    """#336: the note names what the button renews here; the handbook and the demo have none."""
    routes = ["#/depot", "#/technik/momentum?c=A", "#/fundamental/innerer-wert", "#/handbuch"]
    script = BUTTON_HARNESS + """
        const { showRefreshNote } = await load("refresh.js");
        answers = [[200, %s]];
        await start();
        const texts = [scope.textContent];
        for (const hash of %s) { location.hash = hash; showRefreshNote(scope); texts.push(scope.textContent); }
        console.log(JSON.stringify(texts));
    """
    full = f"{FULL_REFRESH_NOTE} {NIGHTLY_NOTE}"

    live = _client(folders).get("/api/requests").text
    assert _run(script % (live, json.dumps(routes))) == [full, full, NIGHTLY_NOTE, full, ""]
    demo = TestClient(create_app(SnapshotSource.from_demo())).get("/api/requests").text
    assert _run(script % (demo, json.dumps(routes))) == [""] * 5


def test_request_kind_follows_the_open_view():
    """Analysis tabs renew their company, everything else the shared data."""
    expected = {
        "#/depot": FULL,
        "#/watchlist": FULL,
        "#/maerkte": FULL,
        "#/maerkte/DAX": FULL,
        "": FULL,
        "#/technik/momentum?c=SAP.DE&cur=USD&compare=MSFT": {"kind": "company", "key": "SAP.DE"},
        "#/sentiment?c=MSFT": {"kind": "company", "key": "MSFT"},
        "#/fundamental/bewertung?c=MSFT": {"kind": "company", "key": "MSFT"},
        # The overview lists all stocks, and only the full run renews it.
        "#/fundamental/innerer-wert?c=MSFT": FULL,
    }

    result = _run(
        f"""
        const {{ refreshRequest }} = await load("refresh.js");
        console.log(JSON.stringify({json.dumps(list(expected))}.map(refreshRequest)));
        """
    )

    assert dict(zip(expected, result, strict=True)) == expected


# --- saving DCF assumptions (#239) ---------------------------------------------------

STOCK = "DEMO-FUNDAMENTALS-E"
SAVE_PATH = f"/api/assumptions/{STOCK}"


def _draft(editor: dict, **fields: str) -> dict:
    """Return the body the browser posts for the base scenario of ``editor`` with changed ``fields``."""
    base = editor["scenarios"][1]
    return {
        "scenario": base["key"],
        "values": {**base["values"], **fields},
        "first_year_end": base["first_year_end"],
        "confirmed": base["confirmed"],
        "investment_phase": base["investment_phase"],
        "base_revision": editor["base_revision"],
        "data_version": editor["data_version"],
    }


def _editor(client: TestClient, identity: str = STOCK) -> dict:
    """Return the editor of one stock as the server sends it."""
    return client.get(f"/api/valuation/{identity}").json()["editor"]


def test_save_writes_one_assumption_file_and_one_valuation_request(folders):
    """AC2: the document with its base revision and the paired request, nothing else."""
    client = _client(folders)
    editor = _editor(client)

    response = client.post(SAVE_PATH, json=_draft(editor, margin="30"))

    assert response.status_code == 200, response.text
    request_id = response.json()["id"]
    assert response.json()["label"] == "wartet"
    stored = SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).valuation_detail(STOCK)
    key = store_key(stored.document.originals.identity.data_key)
    [assumptions, request] = sorted(_files(folders))
    assert assumptions == folders[0].resolve() / "assumptions" / key / f"{NOW.isoformat()}.json"
    assert request == folders[0].resolve() / "requests" / f"{request_id}.json"
    assert json.loads(request.read_bytes()) == {
        "id": request_id, "kind": "valuation", "key": None, "requested_at": NOW.isoformat(),
    }
    body = json.loads(assumptions.read_bytes())
    assert (body.pop("id"), body.pop("base_revision")) == (request_id, stored.revision)
    document = decode_document(json.dumps(body))
    base = document.scenario(Scenario.BASE).assumptions
    assert document.revision == stored.revision
    assert (base.safety_margin, base.version, base.valuation_at, base.confirmed_at) == (
        Decimal("0.3"), "a2", NOW, NOW,
    )
    # The other scenarios stay as they were stored.
    for label in (Scenario.CAUTIOUS, Scenario.OPTIMISTIC):
        assert document.scenario(label) == stored.document.scenario(label)


def test_saving_an_invalid_draft_names_its_fields_and_writes_nothing(folders):
    """No partial values: one bad field keeps the whole scenario unsaved."""
    client = _client(folders)

    response = client.post(SAVE_PATH, json=_draft(_editor(client), wacc="x"))

    assert response.status_code == 422
    assert response.json() == {"detail": NOT_SAVED_TEXT, "errors": {"wacc": NUMBER_HELP}}
    assert _files(folders) == []


@pytest.mark.parametrize("changes", [{"base_revision": 0}, {"data_version": "andere"}])
def test_saving_on_another_stored_state_is_a_conflict(folders, changes):
    """The editor was opened before the snapshot changed: saving would drop what came in between."""
    client = _client(folders)

    response = client.post(SAVE_PATH, json={**_draft(_editor(client)), **changes})

    assert (response.status_code, response.json()) == (409, {"detail": CONFLICT_TEXT})
    assert _files(folders) == []


def test_save_is_refused_outside_the_tailnet_without_inbox_in_the_demo_and_without_json(folders):
    """The write endpoint follows the rules of ``POST /api/requests``."""
    client = _client(folders)
    draft = _draft(_editor(client))
    demo = TestClient(create_app(SnapshotSource.from_demo()), client=(TAILNET, 50000))
    read_only = TestClient(create_app(SnapshotSource.from_dir(folders[1])), client=(TAILNET, 50000))

    assert _client(folders, "192.168.1.5").post(SAVE_PATH, json=draft).json() == {"detail": FORBIDDEN_MESSAGE}
    for refusing, note in ((demo, DEMO_SAVE_DISABLED_NOTE), (read_only, NO_SAVE_INPUTS_MESSAGE)):
        assert _editor(refusing)["save_disabled"] == note
        response = refusing.post(SAVE_PATH, json=draft)
        assert (response.status_code, response.json()) == (503, {"detail": note})
    assert client.post(SAVE_PATH, content=json.dumps(draft)).status_code == 422
    assert client.post("/api/assumptions/unbekannt", json=draft).status_code == 404
    assert _files(folders) == []


@pytest.mark.parametrize(("failing", "message", "files"), [
    ("assumptions", f"Nicht gespeichert: {REQUEST_ERROR_TEXT}", 0),
    ("requests", PARTIAL_SAVE_ERROR_TEXT, 1),
])
def test_failed_save_says_what_was_written(folders, monkeypatch, failing, message, files):
    """A full disk at the request leaves the assumptions, which the message says."""
    client = _client(folders)
    draft = _draft(_editor(client))
    write = request_client._write_atomic

    def fail(path, data):
        if failing in path.parts:
            raise OSError("synthetic")
        write(path, data)

    monkeypatch.setattr(request_client, "_write_atomic", fail)

    response = client.post(SAVE_PATH, json=draft)

    assert (response.status_code, response.json()) == (503, {"detail": message})
    assert len(_files(folders)) == files


# The base editor of one stock with fake fetch and timers; ``answers`` are the server's in order.
EDITOR_HARNESS = """
const { draftEditor } = await load("valuation-editor.js");
const flush = () => new Promise((resolve) => setImmediate(resolve));
const sent = [];
let answers = [];
globalThis.fetch = async (path, { method = "GET", body } = {}) => {
  sent.push([method, path, body && JSON.parse(body)]);
  const [status, content] = answers.shift();
  return new Response(JSON.stringify(content), { status });
};
const timers = [];
globalThis.setTimeout = (run) => timers.push(run);
globalThis.clearTimeout = () => {};
const elapse = async () => { for (const run of timers.splice(0)) run(); await flush(); };
const find = (node, test) => node.tag
  ? [...(test(node) ? [node] : []), ...node.children.flatMap((child) => find(child, test))]
  : [];
const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
let reloads = 0;
const open = () => draftEditor("stock", editor, "Basis", () => {}, () => { reloads += 1; });
const buttons = (node) => find(node, (one) => one.tag === "button");
const save = (node) => buttons(node).find((button) => text(button).startsWith("Szenario"));
const message = (node) => text(find(node, (one) => one.attributes.class === "notice" && one.attributes.role)[0]);
"""


def test_a_conflict_status_of_the_saved_assumptions_shows_the_german_text(folders):
    """AC3: ``poll`` rejects with ``conflict``; the editor shows exactly that sentence and offers a reload."""
    client = _client(folders)
    editor = _editor(client)
    editor["save_disabled"] = None
    saved = client.post(SAVE_PATH, json=_draft(editor)).json()
    _report(folders, saved["id"], "rejected", code="conflict", reason="Konflikt: Revision.")
    status = client.get(f"/api/requests/{saved['id']}").json()
    assert (status["status"], status["label"], status["final"]) == ("conflict", CONFLICT_TEXT, True)

    result = _run(
        EDITOR_HARNESS
        + f"""
        const editor = {json.dumps(editor)};
        answers = {json.dumps([[200, saved], [200, status]])};
        const node = open();
        save(node).listeners.click();
        await flush();
        const waiting = [message(node), save(node).disabled];
        await elapse();
        const conflict = [message(node), save(node).disabled, timers.length];
        buttons(node).find((button) => text(button) === "Gespeicherten Stand neu laden").listeners.click();
        console.log(JSON.stringify({{ waiting, conflict, reloads, sent }}));
        """
    )

    assert result["waiting"] == ["Bewertung wartet", True]
    assert result["conflict"] == [CONFLICT_TEXT, False, 0]
    assert result["reloads"] == 1
    assert result["sent"] == [
        ["POST", "/api/assumptions/stock", _draft(editor)], ["GET", f"/api/requests/{saved['id']}", None],
    ]


def test_save_in_the_editor_reloads_after_done_and_shows_refusals(folders):
    """A finished run loads the new state; a refused save marks the fields, empty ones too."""
    editor = _editor(_client(folders))
    refusal = {"detail": NOT_SAVED_TEXT, "errors": {"margin": "Fehlt"}}

    result = _run(
        EDITOR_HARNESS
        + f"""
        const editor = {json.dumps(editor)};
        editor.scenarios[1].values.margin = "";
        answers = [
          [422, {json.dumps(refusal)}],
          [200, {{ id: "a", label: "wartet" }}], [200, {{ status: "done", label: "fertig", final: true, reload: true }}],
          [409, {{ detail: {json.dumps(CONFLICT_TEXT)} }}],
        ];
        const node = open();
        save(node).listeners.click();
        await flush();
        const refused = [message(node), text(find(node, (one) => one.attributes.id === "draft-margin-error")[0])];
        save(node).listeners.click();
        await flush();
        await elapse();
        const done = [message(node), reloads];
        // The reloaded sheet builds a new editor, which still names the last run.
        const again = message(open());
        const later = open();
        save(later).listeners.click();
        await flush();
        console.log(JSON.stringify({{ refused, done, again, conflict: message(later) }}));
        """
    )

    assert result == {
        "refused": [NOT_SAVED_TEXT, "Fehler: Fehlt"],
        "done": ["Bewertung fertig", 1],
        "again": "Bewertung fertig",
        "conflict": CONFLICT_TEXT,
    }


def test_poll_accepts_what_the_web_app_saves(assumptions_queue, tmp_path, monkeypatch):
    """The file of the web app becomes the next revision; the old editor state is then a conflict."""
    bucket, _, inputs, _, repository, owners, *_ = assumptions_queue
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    _submit(bucket, kind="valuation", at=bucket.now)
    assert cli.main(["poll"]) == 0  # Publishes the snapshot with revision 3 into the mirror.
    mirror = tmp_path / "mirror"
    now = bucket.now
    client = TestClient(
        create_app(
            SnapshotSource.from_dir(mirror, clock=lambda: now),
            requests=LocalRequestClient(inputs, mirror, clock=lambda: now),
            clock=lambda: now,
        ),
        client=(TAILNET, 50000),
    )
    owner = owners[0]
    identity = owner.identity.listing.instrument.instrument_id
    editor = _editor(client, identity)
    assert editor["base_revision"] == 3

    saved = client.post(f"/api/assumptions/{identity}", json=_draft(editor, margin="35"))
    assert saved.status_code == 200, saved.text
    assert cli.main(["poll"]) == 0

    assert repository.get(owner.identity).revision == 4
    assert repository.get(owner.identity).scenario(Scenario.BASE).assumptions.safety_margin == Decimal("0.35")
    assert client.get(f"/api/requests/{saved.json()['id']}").json()["status"] == "done"
    assert _editor(client, identity)["base_revision"] == 4
    outdated = client.post(f"/api/assumptions/{identity}", json=_draft(editor, margin="40"))
    assert (outdated.status_code, outdated.json()) == (409, {"detail": CONFLICT_TEXT})


# Ad-hoc requests (#153)

ADHOC = "/api/adhoc/requests"


def _adhoc_app(folders, *, now: list[datetime] | None = None, source: SnapshotSource | None = None):
    """Build an app with ad-hoc requests switched on, and the store a fake consumer uses."""
    moment = now or [NOW]
    store = AdhocStore(folders[0], clock=lambda: moment[0])
    app = create_app(
        source or SnapshotSource.from_dir(folders[1], clock=lambda: NOW),
        requests=LocalRequestClient(*folders, clock=lambda: NOW),
        adhoc=AdhocRequestClient(store),
        clock=lambda: NOW,
    )
    return app, store


def _session(app, ticker: str = "ORCL") -> tuple[TestClient, str, dict[str, str]]:
    """File one request from a new browser session; return client, request id and its header."""
    client = TestClient(app, client=(TAILNET, 50000))
    response = client.post(ADHOC, json={"kind": "facts", "ticker": ticker})
    assert response.status_code == 200
    return client, response.json()["id"], {ADHOC_HEADER: response.json()["capability"]}


def _private(response) -> tuple[int, object]:
    """Check that nothing may keep the answer and return status and body."""
    assert response.headers["Cache-Control"] == "no-store"
    assert "ETag" not in response.headers
    return response.status_code, response.json()


def test_adhoc_is_off_by_default(folders):
    """Without the operator's opt-in every ad-hoc endpoint refuses and writes nothing."""
    off = create_app(SnapshotSource.from_dir(folders[1]), requests=LocalRequestClient(*folders))

    client = TestClient(off, client=(TAILNET, 50000))
    for response in (
        client.post(ADHOC, json={"kind": "facts", "ticker": "ORCL"}),
        client.get(f"{ADHOC}/{uuid4()}"),
        client.get(f"{ADHOC}/{uuid4()}/result"),
    ):
        assert _private(response) == (503, {"detail": ADHOC_DISABLED_MESSAGE})
    assert _files(folders) == []


def test_adhoc_demo_never_touches_the_configured_inbox(folders):
    """The demo answers from memory even if the operator's client is passed in (#156)."""
    demo, _ = _adhoc_app(folders, source=SnapshotSource.from_demo())

    with TestClient(demo, client=(TAILNET, 50000)) as client:
        response = client.post(ADHOC, json={"kind": "facts", "ticker": "ORCL"})
        headers = {ADHOC_HEADER: response.json()["capability"]}
        states = [client.get(f"{ADHOC}/{response.json()['id']}", headers=headers).json()["status"] for _ in range(3)]

    assert states == ["queued", "running", "done"]
    assert not folders[0].exists()


@pytest.mark.parametrize(
    ("changes", "enabled"),
    [
        ({"ADHOC_ENABLED": "1"}, True),
        ({"ADHOC_ENABLED": " 1 "}, True),
        ({}, False),
        ({"ADHOC_ENABLED": "0"}, False),
        ({"ADHOC_ENABLED": "true"}, False),
        ({"ADHOC_ENABLED": "1", "DEPOT_INPUTS_DIR": " "}, False),
    ],
)
def test_adhoc_needs_the_flag_and_an_inbox(folders, changes, enabled):
    """Only ``ADHOC_ENABLED=1`` together with ``DEPOT_INPUTS_DIR`` switches the feature on."""
    environ = {"DEPOT_INPUTS_DIR": str(folders[0]), **changes}

    assert (web_main.adhoc_client(environ) is not None) is enabled


def test_adhoc_main_passes_the_enabled_client_to_the_app(folders, monkeypatch):
    """The started server answers ad-hoc requests once the operator switched them on."""
    apps = []
    monkeypatch.setattr(web_main.uvicorn, "run", lambda app, **kwargs: apps.append(app))
    monkeypatch.setenv("PORTFOLIO_SNAPSHOT_DIR", str(folders[1]))
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(folders[0]))
    monkeypatch.setenv("ADHOC_ENABLED", "1")

    web_main.main([])

    _session(apps[0])
    assert len(_files(folders)) == 1


def test_adhoc_post_from_the_tailnet_returns_a_uuid_and_stores_the_normalized_ticker(folders):
    """AC1 and AC2: ``" orcl "`` is filed as ORCL; the capability is only in the answer."""
    app, _ = _adhoc_app(folders)

    client = TestClient(app, client=(TAILNET, 50000))
    status, body = _private(client.post(ADHOC, json={"kind": "facts", "ticker": " orcl "}))

    assert status == 200
    assert body.keys() == {"id", "ticker", "capability"}
    assert (UUID(body["id"]).version, body["ticker"]) == (4, "ORCL")
    [path] = _files(folders)
    assert path == folders[0].resolve() / "adhoc" / "requests" / f"{body['id']}.json"
    assert json.loads(path.read_bytes())["ticker"] == "ORCL"
    assert body["capability"].encode() not in path.read_bytes()


def test_adhoc_forwarded_or_foreign_post_is_forbidden(folders):
    """AC2: the existing write guard covers the ad-hoc endpoint."""
    app, _ = _adhoc_app(folders)
    body = {"kind": "facts", "ticker": "ORCL"}

    for address, headers in ((TAILNET, {"X-Forwarded-For": TAILNET}), ("192.168.1.5", {})):
        response = TestClient(app, client=(address, 50000)).post(ADHOC, json=body, headers=headers)
        assert _private(response) == (403, {"detail": FORBIDDEN_MESSAGE})
    assert _files(folders) == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"json": {"kind": "facts", "ticker": "../BAD"}},
        {"json": {"kind": "full", "ticker": "ORCL"}},
        {"json": {"kind": "facts", "ticker": "ORCL", "extra": 1}},
        # Its facts are unknown.
        {"json": {"kind": "assessment", "ticker": "ORCL", "facts_id": str(uuid4()), "consent": True}},
        {"json": {"kind": "facts", "ticker": "ORCL", "consent": False}},
        {"json": {"kind": "facts", "ticker": "ORCL", "facts_id": str(uuid4())}},
        {"json": {"kind": "facts", "ticker": "ORCL", "session": "0" * 64}},
        {"json": {"kind": "facts"}},
        {"json": {"ticker": "ORCL"}},
        {"json": {"kind": "facts", "ticker": 5}},
        {"json": [{"kind": "facts", "ticker": "ORCL"}]},
        {"content": '{"kind": "facts", "ticker": "ORCL"}', "headers": {"Content-Type": "text/plain"}},
        {"json": {"kind": "facts", "ticker": "ORCL"}, "headers": {ADHOC_HEADER: "guessable"}},
    ],
)
def test_adhoc_invalid_submission_is_refused_before_writing(folders, arguments):
    """AC1: bad tickers, unknown kinds, extra fields and foreign bodies write nothing."""
    app, _ = _adhoc_app(folders)

    response = TestClient(app, client=(TAILNET, 50000)).post(ADHOC, **arguments)

    assert _private(response)[0] == 422
    assert _files(folders) == []


def test_adhoc_fake_consumer_serves_state_and_result_to_its_session_only(folders):
    """AC2 and AC3: two browser sessions never see each other's job."""
    app, store = _adhoc_app(folders)
    client, request_id, mine = _session(app)
    other, other_id, theirs = _session(app)
    url = f"{ADHOC}/{request_id}"
    refused = (404, {"detail": UNKNOWN_ADHOC_MESSAGE})
    assert other_id != request_id

    assert _private(client.get(url, headers=mine)) == (200, {
        "id": request_id, "status": "queued", "label": "wartet",
        "reason": None, "code": None, "final": False,
    })
    assert _private(client.get(f"{url}/result", headers=mine)) == refused
    store.report(request_id, "running")
    assert client.get(url, headers=mine).json()["label"] == "läuft"
    store.finish(request_id, _demo_facts("ORCL"))

    assert _private(client.get(url, headers=mine))[1]["status"] == "done"
    status, body = _private(client.get(f"{url}/result", headers=mine))
    assert (status, body["id"], body["result"]["ticker"]) == (200, request_id, "ORCL")
    for headers in (theirs, {}, {ADHOC_HEADER: "x" * 43}):
        assert _private(other.get(url, headers=headers)) == refused
        assert _private(other.get(f"{url}/result", headers=headers)) == refused
    for unknown in (str(uuid4()), "not-an-id"):
        assert _private(client.get(f"{ADHOC}/{unknown}", headers=mine)) == refused
    # Query strings end up in logs, so the capability is not read from there.
    assert client.get(url, params={ADHOC_HEADER: mine[ADHOC_HEADER]}).status_code == 404

    store.report(other_id, "failed", reason="Aktie nicht unterstützt.", code="synthetic_failure")
    failed = other.get(f"{ADHOC}/{other_id}", headers=theirs).json()
    assert (failed["label"], failed["reason"], failed["code"], failed["final"]) == (
        "fehlgeschlagen: Aktie nicht unterstützt.", "Aktie nicht unterstützt.", "synthetic_failure", True,
    )


def test_adhoc_result_is_gone_after_24_hours_and_deleted_at_the_next_start(folders):
    """AC4: expired reads are refused at once; a restart removes the files."""
    moment = [NOW]
    app, store = _adhoc_app(folders, now=moment)
    client, request_id, mine = _session(app)
    store.finish(request_id, {"note": "synthetic"})

    moment[0] = NOW + ADHOC_LIFETIME
    for url in (f"{ADHOC}/{request_id}", f"{ADHOC}/{request_id}/result"):
        assert _private(client.get(url, headers=mine)) == (404, {"detail": UNKNOWN_ADHOC_MESSAGE})
    assert len(_files(folders)) == 3

    with TestClient(app):
        assert _files(folders) == []


def test_adhoc_expired_files_are_deleted_while_the_app_runs_without_requests(folders, monkeypatch):
    """The regular sweep needs no traffic."""
    monkeypatch.setattr(server, "ADHOC_SWEEP_SECONDS", 0.01)
    moment = [NOW]
    app, _ = _adhoc_app(folders, now=moment)

    with TestClient(app, client=(TAILNET, 50000)) as client:
        assert client.post(ADHOC, json={"kind": "facts", "ticker": "ORCL"}).status_code == 200
        assert len(_files(folders)) == 1
        moment[0] = NOW + ADHOC_LIFETIME
        deadline = time.monotonic() + 5
        while _files(folders) and time.monotonic() < deadline:
            time.sleep(0.01)

        assert _files(folders) == []


def test_adhoc_failed_cleanup_is_logged_and_does_not_stop_the_app(folders, monkeypatch, caplog):
    """A file that cannot be deleted leaves the app usable and the log without a path."""
    app, store = _adhoc_app(folders)

    def fail():
        """Stand in for a permission problem."""
        raise PermissionError(13, "Permission denied", str(folders[0]))

    monkeypatch.setattr(store, "cleanup", fail)

    with TestClient(app, client=(TAILNET, 50000)) as client:
        assert client.post(ADHOC, json={"kind": "facts", "ticker": "ORCL"}).status_code == 200

    assert "Ad-hoc-Dateien" in caplog.text
    assert str(folders[0]) not in caplog.text


def test_adhoc_failed_write_answers_503_without_the_path(folders):
    """A disk error becomes the known German text."""
    folders[0].write_text("a file where the folder belongs")
    app, _ = _adhoc_app(folders)

    response = TestClient(app, client=(TAILNET, 50000)).post(ADHOC, json={"kind": "facts", "ticker": "ORCL"})

    assert _private(response) == (503, {"detail": REQUEST_ERROR_TEXT})


def test_adhoc_stays_out_of_the_poller_r2_and_the_database(queue, settings, sources, monkeypatch):
    """AC3 and AC4: ``poll`` handles the ordinary request and leaves the ad-hoc job alone."""
    bucket, publisher, inputs = queue
    _dispatch_mocks(monkeypatch, publisher)
    database = settings.db_path.read_bytes()
    app, store = _adhoc_app((inputs, publisher.mirror))
    client, request_id, mine = _session(app, "MSFT")
    store.finish(request_id, _demo_facts("MSFT"))
    assert client.get(f"{ADHOC}/{request_id}/result", headers=mine).status_code == 200
    assert settings.db_path.read_bytes() == database
    assert bucket.objects == {} and not publisher.mirror.exists()
    before = {path: path.read_bytes() for path in (inputs / "adhoc").rglob("*.json")}

    ordinary = client.post("/api/requests", json={"kind": "company", "key": "MSFT"}).json()["id"]
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs))
    assert cli.main(["poll"]) == 0

    assert [entry["status"] for entry in bucket.statuses] == ["queued", "running", "done"]
    assert {entry["id"] for entry in bucket.statuses} == {ordinary}
    assert {path: path.read_bytes() for path in (inputs / "adhoc").rglob("*.json")} == before
    assert not any(request_id in key or "adhoc" in key for key in bucket.objects)
    assert not list(publisher.mirror.rglob(f"*{request_id}*"))
