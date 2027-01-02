"""Tests for the FastAPI web server: status, version, static files and start settings."""

import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from importlib.metadata import version as package_version
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from test_web_auth import _OWNER, _private, _sign_in
from test_web_auth import hosted as hosted

from portfolio_dashboard.backend.export import SNAPSHOT_SCHEMA
from portfolio_dashboard.snapshot_source import (
    SCHEMA_MISMATCH_MESSAGE,
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotSource,
)
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import server as web_server
from portfolio_dashboard.web.server import STATIC_DIR, create_app, static_modified_at

DEMO_GENERATED_AT = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


def _client(source: SnapshotSource, now: datetime) -> TestClient:
    """Create a test client for ``source`` with a fixed clock."""
    return TestClient(create_app(source, clock=lambda: now))


def _copy_demo_snapshot(tmp_path: Path) -> Path:
    """Copy the bundled synthetic demo snapshot into an isolated directory."""
    return copy_demo_snapshot(tmp_path / "snapshot")


def _update_manifest(directory: Path, **fields: object) -> dict:
    """Overwrite top-level fields of a synthetic manifest and return it."""
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(fields)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def _change_runs(directory: Path, statement: str) -> None:
    """Apply one SQL statement to the stored runs of the synthetic core file."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    core = manifest["files"]["core"]
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.deserialize(gzip.decompress((directory / core["object"]).read_bytes()))
        conn.execute(statement)
        conn.commit()
        compressed = gzip.compress(conn.serialize(), mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    name = f"core-{digest[:12]}.sqlite.gz"
    (directory / name).write_bytes(compressed)
    files = dict(manifest["files"], core=dict(core, object=name, sha256=digest, size=len(compressed)))
    _update_manifest(directory, files=files)


def _write_live(directory: Path, generated_at: datetime) -> None:
    """Publish a minimal valid live depot file newer than the daily manifest."""
    live = directory / "live"
    live.mkdir()
    data = gzip.compress(b'{"total_eur": null, "positions": [], "groups": []}', mtime=0)
    digest = hashlib.sha256(data).hexdigest()
    name = f"depot-{digest[:12]}.json.gz"
    (live / name).write_bytes(data)
    manifest = {
        "snapshot_schema": SNAPSHOT_SCHEMA,
        "generated_at": generated_at.isoformat(),
        "core_sha256": json.loads((directory / "manifest.json").read_text())["files"]["core"]["sha256"],
        "files": {"depot": {"object": name, "sha256": digest, "size": len(data)}},
    }
    (live / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_status_reports_demo_snapshot_as_fresh():
    """AC1: the demo snapshot reports its stand, schema and last run without a warning."""
    now = datetime(2026, 10, 23, 13, 30, tzinfo=UTC)
    body = _client(SnapshotSource.from_demo(), now).get("/api/status").json()

    assert body["generated_at"] == DEMO_GENERATED_AT.isoformat()
    assert body["snapshot_schema"] == SNAPSHOT_SCHEMA
    assert body["stale"] is False
    assert body["reason"] is None
    assert body["age_minutes"] == 90
    assert body["live_at"] is None
    assert body["last_run"]["kind"] == "daily"
    assert body["last_run"]["status"] == "ok"
    assert body["message"] == "Datenstand: 23.10.2026, 12:00 UTC (synthetisch)"


def test_status_reports_schema_two_versions_behind_as_stale(tmp_path):
    """AC2: a snapshot with ``snapshot_schema`` N-2 is stale with the update reason."""
    directory = _copy_demo_snapshot(tmp_path)
    _update_manifest(directory, snapshot_schema=SNAPSHOT_SCHEMA - 2)

    body = _client(SnapshotSource.from_dir(directory), DEMO_GENERATED_AT).get("/api/status").json()

    assert body["stale"] is True
    assert body["reason"] == SCHEMA_MISMATCH_MESSAGE
    assert body["reason"] == "App und Daten passen nicht zusammen – Pi-Update ausstehend"
    assert body["generated_at"] is None
    assert body["snapshot_schema"] is None


def test_status_without_snapshot_is_stale_with_reason(tmp_path):
    """A missing snapshot still answers, flagged stale with the German reason."""
    body = _client(SnapshotSource.from_dir(tmp_path), DEMO_GENERATED_AT).get("/api/status").json()

    assert body["stale"] is True
    assert body["reason"] == SNAPSHOT_UNAVAILABLE_MESSAGE
    assert body["age_minutes"] is None


def test_status_marks_real_data_older_than_a_trading_day_as_stale(tmp_path):
    """Real (non-demo) data follows the banner's trading-day rule."""
    source = SnapshotSource.from_dir(_copy_demo_snapshot(tmp_path))

    fresh = _client(source, datetime(2026, 10, 23, 18, 0, tzinfo=UTC)).get("/api/status").json()
    # Friday's stand on the following Tuesday evening spans more than one trading day.
    old = _client(source, datetime(2026, 10, 27, 18, 0, tzinfo=UTC)).get("/api/status").json()

    assert fresh["stale"] is False and fresh["reason"] is None
    assert old["stale"] is True
    assert old["reason"] == "Daten sind älter als ein Handelstag"
    assert old["age_minutes"] == 4 * 24 * 60 + 6 * 60


def test_status_marks_failed_last_run_as_stale(tmp_path):
    """A failed run warns even when the data is young, as the Streamlit banner does."""
    directory = _copy_demo_snapshot(tmp_path)
    _change_runs(directory, "UPDATE runs SET status = 'failed', error = 'Testfehler'")
    now = datetime(2026, 10, 23, 13, 0, tzinfo=UTC)

    body = _client(SnapshotSource.from_dir(directory), now).get("/api/status").json()

    assert body["stale"] is True
    assert body["reason"] == "Letzter Tageslauf fehlgeschlagen (Testfehler)"
    assert body["last_run"]["status"] == "failed"


def test_status_without_recorded_runs_reports_no_last_run(tmp_path):
    """A snapshot without stored runs is usable and reports ``last_run`` as ``null``."""
    directory = _copy_demo_snapshot(tmp_path)
    _change_runs(directory, "DELETE FROM runs")

    body = _client(SnapshotSource.from_dir(directory), DEMO_GENERATED_AT).get("/api/status").json()

    assert body["last_run"] is None
    assert body["generated_at"] == DEMO_GENERATED_AT.isoformat()
    assert body["stale"] is False


def test_status_age_is_never_negative():
    """A clock behind the snapshot stand reports age 0 instead of a negative age."""
    now = datetime(2026, 10, 23, 11, 0, tzinfo=UTC)
    body = _client(SnapshotSource.from_demo(), now).get("/api/status").json()

    assert body["age_minutes"] == 0


def test_status_reports_newer_live_file_and_its_age(tmp_path):
    """A newer live file sets ``live_at`` and the age; ``generated_at`` stays the daily stand."""
    directory = _copy_demo_snapshot(tmp_path)
    live_at = datetime(2026, 10, 23, 13, 30, tzinfo=UTC)
    _write_live(directory, live_at)
    now = datetime(2026, 10, 23, 14, 0, tzinfo=UTC)

    body = _client(SnapshotSource.from_dir(directory), now).get("/api/status").json()

    assert body["generated_at"] == DEMO_GENERATED_AT.isoformat()
    assert body["live_at"] == live_at.isoformat()
    assert body["age_minutes"] == 30
    assert body["stale"] is False


def test_markets_serve_the_sentiment_of_the_snapshot_and_none_of_the_previous_schema(tmp_path):
    """#346 AC1/AC3: the indicators for the demo, an empty section for schema N-1."""
    demo = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT).get("/api/markets")
    indicators = demo.json()["market_sentiment"]["indicators"]
    assert [card["id"] for card in indicators] == [
        "fear_and_greed", "vix", "vdax_new", "high_yield_spread", "ciss_euro", "ciss_us",
    ]
    for card in indicators:
        for key in ("display", "unit", "source_url", "attribution", "as_of", "fetched_at"):
            assert card[key], (card["id"], key)

    directory = _copy_demo_snapshot(tmp_path)
    _change_runs(
        directory,
        "UPDATE results SET payload = json_remove(payload, '$.sentiment') "
        "WHERE scope = 'markets' AND name = 'bundle'",
    )
    _change_runs(directory, f"PRAGMA user_version={SNAPSHOT_SCHEMA - 1}")
    _update_manifest(directory, snapshot_schema=SNAPSHOT_SCHEMA - 1)

    previous = _client(SnapshotSource.from_dir(directory), DEMO_GENERATED_AT).get("/api/markets")

    assert previous.status_code == 200, previous.text
    assert previous.json()["market_sentiment"]["indicators"] == []


def test_index_revalidates_by_etag_and_compresses():
    """AC3: ``/`` answers 304 to its ETag and sends gzip when accepted."""
    client = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)
    expected = (STATIC_DIR / "index.html").read_bytes().replace(
        b'"/static/', f'"/assets/{_page_version(client)}/'.encode())

    first = client.get("/")
    assert first.status_code == 200
    assert first.content == expected
    assert first.headers["cache-control"] == "no-cache"
    etag = first.headers["etag"]

    second = client.get("/", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == etag
    assert second.headers["cache-control"] == "no-cache"

    with client.stream("GET", "/", headers={"Accept-Encoding": "gzip"}) as response:
        raw = b"".join(response.iter_raw())
        assert response.headers["content-encoding"] == "gzip"
    assert raw[:2] == b"\x1f\x8b"
    assert gzip.decompress(raw) == expected

    identity = client.get("/", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in identity.headers
    assert identity.content == expected


def test_json_answers_revalidate_by_etag_and_compress(tmp_path):
    """#303: an unchanged answer is a 304 without body; new data brings a new ETag."""
    directory = _copy_demo_snapshot(tmp_path)
    client = _client(SnapshotSource.from_dir(directory), DEMO_GENERATED_AT)

    first = client.get("/api/version")
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "no-cache"
    again = client.get("/api/version", headers={"If-None-Match": etag})
    assert (again.status_code, again.content, again.headers["etag"]) == (304, b"", etag)
    # Large enough for gzip, which weakens nothing: the tag names the content.
    depot = client.get("/api/depot")
    assert depot.headers["content-encoding"] == "gzip"
    assert client.get("/api/depot", headers={"If-None-Match": depot.headers["etag"]}).status_code == 304

    status = client.get("/api/status")
    later = _client(SnapshotSource.from_dir(directory), DEMO_GENERATED_AT + timedelta(minutes=5))
    changed = later.get("/api/status", headers={"If-None-Match": status.headers["etag"]})
    assert changed.status_code == 200
    assert changed.json()["age_minutes"] == status.json()["age_minutes"] + 5
    assert changed.headers["etag"] != status.headers["etag"]


def test_hosted_public_shell_and_default_private_route_inventory(hosted, monkeypatch):
    """AC1/AC2: every registered nonpublic route is stopped before reaching data or files."""
    jobs = Mock()
    files = Mock(side_effect=AssertionError("Private handbook access"))
    monkeypatch.setattr(web_server.handbook, "load", files)
    app = hosted.app(requests=jobs, adhoc=jobs)
    anonymous, member = hosted.client(app), hosted.client(app)
    _sign_in(member)

    public = _private(anonymous.get("/"), 200)
    assert public.headers["content-type"].startswith("text/html")
    assert '<h1>Test</h1>' in public.text
    assert 'src="/static/js/landing.js"' in public.text
    assert 'id="tabbar"' not in public.text
    assert _private(anonymous.get("/static/icons/icon.svg"), 200).content == (
        STATIC_DIR / "icons/icon.svg"
    ).read_bytes()

    public_files = {
        "icons/icon.svg", "icons/google-g.png", "fonts/GoogleSans-Medium.woff2",
        "fonts/Questrial-Regular.woff2", "app.css", "auth.css", "tokens.css", "js/api.js",
        "js/router.js", "js/landing.js", "js/auth/firebase.js", "js/auth/session.js", "js/auth/login.js",
    }
    permitted = {("GET", f"/static/{name}") for name in public_files} | {
        ("GET", "/"), ("GET", "/api/auth/session"), ("POST", "/api/auth/session"), ("POST", "/api/auth/logout"),
        ("GET", "/health"),
    }
    for client in (anonymous, member):
        assert _private(client.get("/health"), 200).text == "ok"
    for path in public_files:
        _private(anonymous.get(f"/static/{path}"), 200)
    inventory = {
        (method, re.sub(r"\{[^}]+\}", "synthetic", route.path))
        for route in app.routes for method in getattr(route, "methods", ())
    }
    assert {("GET", "/api/depot"), ("POST", "/api/requests")} <= inventory
    extra_private = {
        ("GET", "/api/handbook/images/handbook_dcf.svg"), ("GET", "/static/index.html"),
        ("GET", "/api/unknown"), ("GET", "/api/auth/unknown"), ("GET", "/static/icons/missing.svg"),
        ("GET", "/static/js/app.js"), ("GET", "/static/js/auth/unknown.js"),
    }
    for method, path in sorted((inventory - permitted) | extra_private):
        # A known origin lets even an unsafe request reach the session check.
        headers = {"Origin": str(anonymous.base_url).rstrip("/"), "If-None-Match": "*"}
        if (method, path) in {("GET", "/dashboard"), ("GET", "/accounts")}:
            # The two pages that send a browser on, to sign in or to its own area (#561, #601).
            for client in (anonymous, member):
                refused = _private(client.get(path, headers=headers, follow_redirects=False), 303)
                assert refused.headers["location"] == "/" and not refused.content
            continue
        _private(anonymous.request(method, path, headers=headers), 401)
        _private(member.request(method, path, headers=headers), 403)
    hosted.reader.assert_not_called()
    assert jobs.mock_calls == []
    files.assert_not_called()


def test_hosted_public_icon_cannot_escape_the_static_directory(hosted, tmp_path, monkeypatch):
    """AC1: a symlink outside of the public bundle cannot serve a private file."""
    bundle = tmp_path / "static"
    (bundle / "icons").mkdir(parents=True)
    private = tmp_path / "private.svg"
    private.write_text("synthetic private file")
    (bundle / "icons/icon.svg").symlink_to(private)
    monkeypatch.setattr(web_server, "STATIC_DIR", bundle)

    denied = _private(hosted.client().get("/static/icons/icon.svg"), 404)
    assert "synthetic private file" not in denied.text


def test_hosted_owner_reads_data_and_downloads_without_revalidation(hosted, tmp_path, monkeypatch):
    """AC2/AC4: owner reads work and neither files nor JSON can produce a hosted 304."""
    now = hosted.clock()
    snapshot = SnapshotSource.from_dir(_copy_demo_snapshot(tmp_path), clock=hosted.clock)
    legacy = _client(snapshot, now)
    app = hosted.app(snapshot=snapshot)
    owner, member = hosted.client(app), hosted.client(app)
    _sign_in(owner, _OWNER)
    _sign_in(member)
    reads = Mock(wraps=snapshot.read_manifest)
    monkeypatch.setattr(snapshot, "read_manifest", reads)

    for path in ("/api/depot", "/static/index.html"):
        ordinary = legacy.get(path)
        reads.reset_mock()
        headers = {"If-None-Match": ordinary.headers["etag"], "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}
        assert legacy.get(path, headers=headers).status_code == 304
        reads.reset_mock()
        denied = _private(member.get(path, headers=headers), 403)
        assert denied.content != ordinary.content
        reads.assert_not_called()
        fresh = _private(owner.get(path, headers=headers), 200)
        assert fresh.content == ordinary.content
        assert "last-modified" not in fresh.headers

    dashboard = _private(owner.get("/dashboard"), 200)
    assert '<html lang="de" data-hosted="true">' in dashboard.text
    assert "data-hosted" not in legacy.get("/").text
    _private(owner.get("/api/handbook/images/handbook_dcf.svg"), 200)
    _private(owner.get("/api/unknown"), 404)


def test_hosted_new_route_reuses_only_verified_owner(hosted):
    """AC2: an unlisted route requires a bound owner and verifies the provider once per request."""
    app = hosted.app()
    owner, member, anonymous = (hosted.client(app) for _ in range(3))
    _sign_in(owner, _OWNER)
    _sign_in(member)
    forged = {"X-Owner": "true", "X-Subject": _OWNER, "Forwarded": "for=127.0.0.1"}
    _private(anonymous.get("/owner", headers=forged), 401)
    _private(member.get("/owner", params={"owner": _OWNER}, headers=forged), 403)
    hosted.sdk.verify_session_cookie.reset_mock()
    _private(owner.get("/owner"), 200)
    hosted.sdk.verify_session_cookie.assert_called_once()


def test_hosted_unavailable_provider_does_not_read_snapshot(hosted):
    """AC2: provider verification failure keeps private data inaccessible."""
    client = hosted.client()
    _sign_in(client, _OWNER)
    hosted.sdk.verify_session_cookie.side_effect = RuntimeError("synthetic private provider detail")
    denied = _private(client.get("/api/depot"), 401)
    assert "private provider detail" not in denied.text
    hosted.reader.assert_not_called()


@pytest.mark.parametrize(
    ("path", "status"), [("/api/depot?period=x", 422), ("/api/markets/index/x", 404), ("/api/requests/x", 503)]
)
def test_an_error_answer_never_becomes_a_304(path, status):
    """#303: errors carry no ETag, and even ``*`` does not turn them into a 304."""
    response = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT).get(path, headers={"If-None-Match": "*"})

    assert response.status_code == status
    assert "etag" not in response.headers
    assert response.json()["detail"]


def test_static_directory_is_served_under_static_but_never_outside_it():
    """Files below ``web/static/`` are reachable under ``/static``; other package files are not."""
    client = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)

    response = client.get("/static/index.html")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    assert client.get("/static/%2E%2E/server.py").status_code == 404
    assert client.get("/static/missing.js").status_code == 404
    assert client.get("/docs").status_code == 404


def test_version_reports_code_version_and_newest_static_time():
    """``/api/version`` combines the package version with the static directory time."""
    body = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT).get("/api/version").json()

    assert body == {
        "code_version": package_version("portfolio-dashboard"),
        "static_modified_at": static_modified_at(STATIC_DIR).isoformat(),
        "assets": _page_version(_client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)),
    }


def _page_version(client: TestClient) -> str:
    """Return the one version all files of the page carry."""
    [version] = set(re.findall(r'"/assets/([^/"]+)/', client.get("/").text))
    return version


def test_assets_are_kept_for_good_below_the_version_of_their_content():
    """Every static file and ``tokens.css`` is served unchanged below the version the page names."""
    client = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)
    page = client.get("/").text
    version = _page_version(client)
    assert '"/static/' not in page

    names = [path.relative_to(STATIC_DIR).as_posix() for path in STATIC_DIR.rglob("*") if path.is_file()]
    for name in (*names, "tokens.css"):
        asset, plain = client.get(f"/assets/{version}/{name}"), client.get(f"/static/{name}")
        assert asset.headers["cache-control"] == "max-age=31536000, immutable"
        assert plain.headers["cache-control"] == "no-cache"
        assert (asset.status_code, asset.content) == (200, plain.content), name
        assert asset.headers["content-type"] == plain.headers["content-type"], name
    for path in (f"{version}/missing.js", f"{version}/../server.py", "0" * 16 + "/js/app.js", "js/app.js"):
        missing = client.get(f"/assets/{path}")
        assert (missing.status_code, missing.headers["cache-control"]) == (404, "no-store"), path


def test_a_deploy_changes_the_version_and_never_mixes_two_states(tmp_path, monkeypatch):
    """New content gets a new path; the old path is gone instead of answering with new content."""
    static = tmp_path / "static"
    shutil.copytree(STATIC_DIR, static)
    monkeypatch.setattr(web_server, "STATIC_DIR", static)
    client = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)
    first, etag = _page_version(client), client.get("/").headers["etag"]
    module = static / "js" / "dom.js"
    before = module.read_bytes()

    module.write_bytes(before + b"// new\n")
    # A page that is still loading gets the state it started with.
    assert client.get(f"/assets/{first}/js/dom.js").content == before
    page = client.get("/", headers={"If-None-Match": etag})
    second = _page_version(client)
    assert page.status_code == 200 and second != first
    assert client.get(f"/assets/{second}/js/dom.js").content == before + b"// new\n"
    assert client.get(f"/assets/{first}/js/dom.js").status_code == 404
    assert client.get("/api/version").json()["assets"] == second

    # Only the content counts: a restart, another time stamp or a rollback lead to the same version.
    module.write_bytes(before)
    assert _page_version(client) == _page_version(_client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)) == first


def test_static_modified_at_follows_newest_file_and_deletions(tmp_path):
    """The newest file wins; deleting a file moves the time through its directory."""
    nested = tmp_path / "js"
    nested.mkdir()
    old_file = tmp_path / "index.html"
    new_file = nested / "app.js"
    old_file.write_text("a", encoding="utf-8")
    new_file.write_text("b", encoding="utf-8")
    for path, stamp in ((tmp_path, 1_000), (nested, 1_000), (old_file, 2_000), (new_file, 3_000)):
        os.utime(path, (stamp, stamp))
    assert static_modified_at(tmp_path) == datetime.fromtimestamp(3_000, UTC)

    new_file.unlink()
    os.utime(nested, (4_000, 4_000))
    assert static_modified_at(tmp_path) == datetime.fromtimestamp(4_000, UTC)


def test_server_import_leaves_ui_and_provider_libraries_out():
    """AC4: the server module stays free of Streamlit, yfinance and Google login code."""
    code = (
        "import sys, portfolio_dashboard.web.server\n"
        "loaded = [m for m in ('streamlit', 'yfinance', 'google.oauth2') if m in sys.modules]\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_settings_default_to_loopback_and_port_8505_with_snapshot_dir(tmp_path):
    """Without host and port variables the server listens on 127.0.0.1:8505."""
    source, requests, host, port = web_main.parse_settings([], {"PORTFOLIO_SNAPSHOT_DIR": str(tmp_path)})

    assert (source.name, requests, host, port) == ("dir", None, "127.0.0.1", 8505)


def test_settings_demo_flag_uses_bundled_snapshot_and_environment_address():
    """``--demo`` needs no snapshot directory; host and port come from the environment."""
    source, requests, host, port = web_main.parse_settings(
        ["--demo"],
        {"DEPOT_WEB_HOST": "100.64.0.7", "DEPOT_WEB_PORT": "9000", "DEPOT_INPUTS_DIR": "/x"},
    )

    assert (source.name, requests, host, port) == ("demo", None, "100.64.0.7", 9000)


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({}, "Web-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR (oder --demo)."),
        ({"PORTFOLIO_SNAPSHOT_DIR": "  "}, "Web-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR (oder --demo)."),
        ({"PORTFOLIO_SNAPSHOT_DIR": "/x", "DEPOT_WEB_PORT": "0"}, "Web-Konfiguration ungültig: DEPOT_WEB_PORT."),
        ({"PORTFOLIO_SNAPSHOT_DIR": "/x", "DEPOT_WEB_PORT": "abc"}, "Web-Konfiguration ungültig: DEPOT_WEB_PORT."),
        ({"PORTFOLIO_SNAPSHOT_DIR": "/x", "DEPOT_WEB_PORT": "70000"}, "Web-Konfiguration ungültig: DEPOT_WEB_PORT."),
    ],
)
def test_settings_reject_missing_snapshot_dir_and_invalid_port(environ, message, capsys):
    """Invalid start settings stop with exit code 2 and a German message."""
    with pytest.raises(SystemExit) as exit_info:
        web_main.parse_settings([], environ)

    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("port", [0, 8600])
def test_main_runs_uvicorn_without_trusting_proxy_headers(monkeypatch, port):
    """The server starts with the configured address and ignores forwarded client addresses."""
    calls = []
    monkeypatch.setattr(web_main.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setenv("DEPOT_WEB_PORT", str(port))
    monkeypatch.delenv("DEPOT_WEB_HOST", raising=False)

    web_main.main(["--demo"])

    assert calls == [{"host": "127.0.0.1", "port": port, "proxy_headers": False}]


@pytest.mark.parametrize("path", ["/api/depot/performance", "/api/depot/risk"])
def test_stored_depot_routes_revalidate_and_need_a_snapshot(tmp_path, path):
    """#362, #365: the stored Depot results revalidate and cache like the other API answers."""
    client = _client(SnapshotSource.from_demo(), DEMO_GENERATED_AT)
    first = client.get(path)
    again = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    empty = _client(SnapshotSource.from_dir(tmp_path), DEMO_GENERATED_AT).get(path)

    assert (first.status_code, again.status_code) == (200, 304)
    assert first.headers["cache-control"] == client.get("/api/depot").headers["cache-control"]
    assert empty.status_code == 200
    assert empty.json()["available"] is False


def test_status_uses_depot_source_time_across_company_refresh_live_and_recovery(tmp_path):
    """AC1/AC3/AC4 (#467): /api/status separates generated_at, daily_at, live_at and area ages."""
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct28_1159 = datetime(2026, 10, 28, 11, 59, tzinfo=UTC)
    oct28_1200 = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)

    directory = _copy_demo_snapshot(tmp_path)
    _update_manifest(
        directory,
        generated_at=oct28_1159.isoformat(),
        source_times={
            "depot": {
                "oldest_at": oct23.isoformat(),
                "newest_at": oct23.isoformat(),
                "known_count": 1,
                "total_count": 1,
                "as_of": "2026-10-23",
            },
            "markets": {
                "oldest_at": oct23.isoformat(),
                "newest_at": oct23.isoformat(),
                "known_count": 1,
                "total_count": 1,
                "as_of": "2026-10-23",
            },
            "fundamentals": {
                "oldest_at": oct23.isoformat(),
                "newest_at": oct28_1159.isoformat(),
                "known_count": 1,
                "total_count": 2,
                "as_of": "2026-10-28",
            },
            "analysis": {
                "oldest_at": oct23.isoformat(),
                "newest_at": oct28_1159.isoformat(),
                "known_count": 2,
                "total_count": 2,
                "as_of": "2026-10-28",
            },
        },
    )

    body = _client(SnapshotSource.from_dir(directory), oct28_1200).get("/api/status").json()
    assert body["stale"] is True
    assert body["generated_at"] == oct28_1159.isoformat()
    assert body["daily_at"] == oct23.isoformat()
    assert body["live_at"] is None
    assert body["age_minutes"] == 5 * 24 * 60
    assert body["depot_age_unknown"] is False
    assert body["source_time_fallback"] is False
    assert "23.10.2026, 12:00 UTC" in body["message"]
    assert "23.10.2026, 12:00 UTC" in body["reason"]
    assert set(body["areas"]) == {"depot", "watchlist", "markets", "fundamentals", "analysis"}
    assert body["areas"]["watchlist"]["oldest_at"] is None
    assert "nicht enthalten" in body["areas"]["watchlist"]["text"]
    assert body["areas"]["analysis"]["newest_at"] == oct28_1159.isoformat()
    assert any(line.startswith("Manifest erzeugt:") for line in body["area_lines"])

    # Weekend boundary: Friday Oct 23 12:00 UTC checked Monday Oct 26 07:00 UTC stays fresh in UI.
    monday = datetime(2026, 10, 26, 7, 0, tzinfo=UTC)
    assert _client(SnapshotSource.from_dir(directory), monday).get("/api/status").json()["stale"] is False

    # Newer live overlay keeps its own timestamp and cannot clear the stale Depot baseline.
    _write_live(directory, oct28_1200)
    with_live = _client(SnapshotSource.from_dir(directory), oct28_1200).get("/api/status").json()
    assert with_live["stale"] is True
    assert with_live["live_at"] == oct28_1200.isoformat()
    assert with_live["daily_at"] == oct23.isoformat()
    assert with_live["age_minutes"] == 0
    assert "23.10.2026, 12:00 UTC" in with_live["reason"]
    assert any(line.startswith("Live-Kurse:") for line in with_live["area_lines"])

    # Actual Depot update clears the age warning.
    _update_manifest(
        directory,
        source_times={
            "depot": {
                "oldest_at": oct28_1159.isoformat(),
                "newest_at": oct28_1159.isoformat(),
                "known_count": 1,
                "total_count": 1,
                "as_of": "2026-10-28",
            },
        },
    )
    recovered = _client(SnapshotSource.from_dir(directory), oct28_1200).get("/api/status").json()
    assert recovered["stale"] is False
    assert recovered["reason"] is None
    assert recovered["daily_at"] == oct28_1159.isoformat()

    # Unknown Depot age in a modern manifest is flagged stale with null age_minutes.
    (directory / "live" / "manifest.json").unlink()
    _update_manifest(
        directory,
        source_times={
            "depot": {"oldest_at": None, "newest_at": None, "known_count": 0, "total_count": 1, "as_of": "2026-10-23"},
        },
    )
    unknown = _client(SnapshotSource.from_dir(directory), oct28_1200).get("/api/status").json()
    assert unknown["stale"] is True
    assert unknown["depot_age_unknown"] is True
    assert unknown["daily_at"] is None
    assert unknown["age_minutes"] is None
    assert "unbekannt" in unknown["reason"]
