"""Offline tests for the owner-only hosted entry point ``python -m portfolio_dashboard.web.hosted`` (#505)."""

import base64
import hashlib
import itertools
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import timedelta
from email.message import Message
from functools import partial
from http.cookies import SimpleCookie
from pathlib import Path
from threading import Thread
from unittest.mock import MagicMock, Mock

import pytest
import uvicorn
from botocore.exceptions import BotoCoreError
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from starlette.responses import Response
from test_snapshot_source import (
    FakeR2Client,
    _build_live_payloads,
    _load_manifest,
    _r2_objects_from_dir,
    _rewrite_core,
    _write_live_snapshot,
)
from test_web_isolation import (
    _HOLDING,
    _LOGOUT,
    _MEMBER,
    _NOW,
    _OWNER,
    _SDK,
    _SDK_URL,
    _STATUS,
    _TREE,
    _TREE_SESSION,
    _VISIBILITY,
    _client,
    _documented_routes,
    _exchange,
    _headers,
    _Provider,
    _proxy_app_routes,
    _proxy_path,
    _sign_in,
)

from portfolio_dashboard import index_members
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR, SNAPSHOT_SCHEMA
from portfolio_dashboard.identity.firebase import FirebaseSessions
from portfolio_dashboard.snapshot_source import (
    MANIFEST_TTL_SECONDS,
    REFRESH_FAILED_MESSAGE,
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import hosted as web_hosted
from portfolio_dashboard.web import hosted_check
from portfolio_dashboard.web.server import (
    ADHOC_DISABLED_MESSAGE,
    HOSTED_PREVIEW_NOTE,
    HOSTED_READ_ONLY_MESSAGE,
    NO_INPUTS_MESSAGE,
    NO_SAVE_INPUTS_MESSAGE,
    _Assets,
    create_app,
)

_R2_SETTINGS = {
    "R2_ENDPOINT": "https://synthetic-account.example.test",
    "R2_BUCKET": "synthetic-bucket",
    "R2_ACCESS_KEY_ID": "synthetic-read-key-id",
    "R2_SECRET_ACCESS_KEY": "synthetic-read-secret",
}
_SECRET_SENTINEL = "synthetic-secret-value-never-echo"
_ALL_ENV_KEYS = (
    *_TREE,
    "APP_AUTH_FIREBASE_API_KEY",
    "APP_AUTH_INTRO",
    "APP_AUTH_SIGN_IN_LABEL",
    "APP_AUTH_EMPTY_AREA_TEXT",
    "APP_AUTH_TLS_PROXY",
    "HOST_OWNER_SUBJECT",
    "HOST_IDENTITY_DIR",
    "PORTFOLIO_SNAPSHOT_DIR",
    *_R2_SETTINGS,
    "FIREBASE_AUTH_EMULATOR_HOST",
    "DEPOT_WEB_HOST",
    "DEPOT_WEB_PORT",
    "PORT",
)


@pytest.fixture
def hosted_env(tmp_path, monkeypatch):
    """Provide isolated settings, injected fake SDK (no ``firebase_admin`` import) and fake R2 client."""
    provider = _Provider(lambda: _NOW)
    r2_client = FakeR2Client(_r2_objects_from_dir(copy_demo_snapshot(tmp_path / "r2-source")))
    s3_factory = Mock(return_value=r2_client)
    monkeypatch.setattr(web_hosted, "_build_s3_client", s3_factory)
    monkeypatch.setattr(
        web_hosted,
        "FirebaseSessions",
        partial(
            FirebaseSessions,
            clock=_NOW.timestamp,
            load_sdk=lambda: (provider.admin, provider.sdk),
        ),
    )
    for key in _ALL_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    identity_dir = tmp_path / "identity"
    snapshot_dir = copy_demo_snapshot(tmp_path / "snapshot")
    base = _TREE | {
        "HOST_OWNER_SUBJECT": _OWNER,
        "HOST_IDENTITY_DIR": str(identity_dir),
    }
    return {
        "base": base,
        "dir": base | {"PORTFOLIO_SNAPSHOT_DIR": str(snapshot_dir)},
        "r2": base | _R2_SETTINGS,
        "identity_dir": identity_dir,
        "snapshot_dir": snapshot_dir,
        "provider": provider,
        "r2_client": r2_client,
        "s3_factory": s3_factory,
    }


def _account_rows(directory):
    """Read stored account mappings from ``directory/identity.sqlite3``."""
    database = directory / "identity.sqlite3"
    if not database.exists():
        return []
    with closing(sqlite3.connect(database)) as db:
        return db.execute(
            "SELECT product_key, issuer, subject, account_id FROM account_mapping"
        ).fetchall()


@pytest.mark.parametrize(("patch", "expected_name"), [
    ({"APP_AUTH_MODE": ""}, "APP_AUTH_MODE"),
    ({"APP_AUTH_MODE": "private"}, "APP_AUTH_MODE"),
    ({"APP_AUTH_MODE": "demo"}, "APP_AUTH_MODE"),
    ({"APP_AUTH_MODE": _SECRET_SENTINEL}, "APP_AUTH_MODE"),
    ({"APP_AUTH_ORIGIN": f"http://{_SECRET_SENTINEL}.example.test"}, "APP_AUTH_ORIGIN"),
    ({"APP_AUTH_PRODUCT_KEY": f"BAD-{_SECRET_SENTINEL}"}, "APP_AUTH_PRODUCT_KEY"),
    ({"HOST_OWNER_SUBJECT": ""}, "HOST_OWNER_SUBJECT"),
    ({"HOST_OWNER_SUBJECT": "   "}, "HOST_OWNER_SUBJECT"),
    ({"HOST_OWNER_SUBJECT": f"{_SECRET_SENTINEL}\n"}, "HOST_OWNER_SUBJECT"),
    ({"HOST_IDENTITY_DIR": ""}, "HOST_IDENTITY_DIR"),
    ({"HOST_IDENTITY_DIR": f"relative/{_SECRET_SENTINEL}"}, "HOST_IDENTITY_DIR"),
    ({"HOST_IDENTITY_DIR": f"/{_SECRET_SENTINEL}\n"}, "HOST_IDENTITY_DIR"),
    ({"FIREBASE_AUTH_EMULATOR_HOST": _SECRET_SENTINEL}, "FIREBASE_AUTH_EMULATOR_HOST"),
    ({"PORTFOLIO_SNAPSHOT_DIR": f"/tmp/{_SECRET_SENTINEL}\n"}, "PORTFOLIO_SNAPSHOT_DIR"),
])
def test_invalid_or_missing_settings_exit_naming_key_not_value(hosted_env, patch, expected_name):
    """AC1: every invalid setting exits with a German message naming the setting and never its value."""
    settings = hosted_env["r2"] | patch
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(settings)
    message = str(exc.value)
    assert expected_name in message
    assert _SECRET_SENTINEL not in message
    hosted_env["s3_factory"].assert_not_called()


def test_missing_app_auth_mode_with_only_non_auth_settings_exits(hosted_env):
    """AC1: omitting ``APP_AUTH_MODE`` entirely cannot start the hosted app."""
    settings = {
        "HOST_OWNER_SUBJECT": _OWNER,
        "HOST_IDENTITY_DIR": str(hosted_env["identity_dir"]),
        "PORTFOLIO_SNAPSHOT_DIR": str(hosted_env["snapshot_dir"]),
    }
    with pytest.raises(SystemExit, match="APP_AUTH_MODE"):
        web_hosted.build_app(settings)


@pytest.mark.parametrize("r2_subset", [
    ("R2_ENDPOINT",),
    ("R2_ENDPOINT", "R2_BUCKET"),
    ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID"),
    tuple(_R2_SETTINGS),
])
def test_contradictory_snapshot_dir_and_r2_settings_exit(hosted_env, r2_subset):
    """AC1: setting ``PORTFOLIO_SNAPSHOT_DIR`` alongside any R2 setting exits without values."""
    settings = hosted_env["dir"] | {key: f"{_SECRET_SENTINEL}-{key}" for key in r2_subset}
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(settings)
    message = str(exc.value)
    assert "PORTFOLIO_SNAPSHOT_DIR" in message
    assert "R2_ENDPOINT" in message
    assert _SECRET_SENTINEL not in message
    hosted_env["s3_factory"].assert_not_called()


def test_missing_both_data_sources_exits(hosted_env):
    """AC1: omitting both ``PORTFOLIO_SNAPSHOT_DIR`` and all R2 settings exits."""
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(hosted_env["base"])
    message = str(exc.value)
    assert "PORTFOLIO_SNAPSHOT_DIR" in message
    for key in _R2_SETTINGS:
        assert key in message


@pytest.mark.parametrize("missing", tuple(_R2_SETTINGS))
def test_three_of_four_r2_settings_exit_naming_missing_key(hosted_env, missing):
    """AC1: only three of four R2 settings exits naming the missing key and never values."""
    settings = hosted_env["base"] | {
        key: _SECRET_SENTINEL for key in _R2_SETTINGS if key != missing
    }
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(settings)
    message = str(exc.value)
    assert missing in message
    assert _SECRET_SENTINEL not in message
    hosted_env["s3_factory"].assert_not_called()


@pytest.mark.parametrize(("key", "bad_value"), [
    ("R2_ENDPOINT", f"http://{_SECRET_SENTINEL}.example.test"),
    ("R2_ENDPOINT", f"https://user:{_SECRET_SENTINEL}@example.test"),
    ("R2_ENDPOINT", f"https://example.test?token={_SECRET_SENTINEL}"),
    ("R2_ENDPOINT", "<HTTPS_R2_ENDPOINT>"),
    ("R2_BUCKET", "CHANGE_ME"),
    ("R2_ACCESS_KEY_ID", "<READ_ONLY_KEY_ID>"),
    ("R2_SECRET_ACCESS_KEY", f"{_SECRET_SENTINEL}\n"),
])
def test_invalid_r2_values_exit_naming_env_var_not_value(hosted_env, key, bad_value):
    """AC1: invalid or placeholder R2 settings cite the ``R2_*`` env var without echoing the value."""
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(hosted_env["r2"] | {key: bad_value})
    message = str(exc.value)
    assert key in message
    assert _SECRET_SENTINEL not in message
    hosted_env["s3_factory"].assert_not_called()


def test_r2_client_build_error_exits_without_leaking_details(hosted_env):
    """AC1: boto3 client creation failures exit without leaking provider error strings."""
    hosted_env["s3_factory"].side_effect = BotoCoreError()
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(hosted_env["r2"])
    message = str(exc.value)
    assert "R2_ENDPOINT" in message
    assert _R2_SETTINGS["R2_SECRET_ACCESS_KEY"] not in message


@pytest.mark.parametrize("source", ["dir", "r2"])
def test_every_missing_subset_of_settings_exits_or_denies_depot(hosted_env, source):
    """AC2: no combination of missing settings can return an app without sign-in."""
    complete = hosted_env[source]
    started = []
    for size in range(len(complete) + 1):
        for names in itertools.combinations(complete, size):
            try:
                app = web_hosted.build_app({name: complete[name] for name in names})
            except SystemExit as exc:
                assert str(exc)
                continue
            started.append(set(complete) - set(names))
            response = _client(app, _TREE).get("/api/depot")
            assert response.status_code == 401
            assert _HOLDING not in response.text
    # Only the web API key is optional; without it the sign-in actions stay disabled.
    assert started == [{"APP_AUTH_FIREBASE_API_KEY"}, set()]


def test_snapshot_dir_without_a_known_home_exits_naming_key_not_value(hosted_env):
    """AC1: an unresolvable ``~`` path ends the start with the setting's name instead of a traceback."""
    settings = hosted_env["base"] | {"PORTFOLIO_SNAPSHOT_DIR": f"~{_SECRET_SENTINEL}/snapshot"}
    with pytest.raises(SystemExit, match="PORTFOLIO_SNAPSHOT_DIR") as exc:
        web_hosted.build_app(settings)
    assert _SECRET_SENTINEL not in str(exc.value)


def test_snapshot_dir_pointing_at_demo_snapshot_still_requires_sign_in(hosted_env):
    """AC2: even pointing ``PORTFOLIO_SNAPSHOT_DIR`` at ``demo_snapshot`` never disables auth."""
    settings = hosted_env["base"] | {"PORTFOLIO_SNAPSHOT_DIR": str(DEMO_SNAPSHOT_DIR)}
    app = web_hosted.build_app(settings)
    client = _client(app, _TREE)
    assert client.get("/api/depot").status_code == 401
    _sign_in(client, _TREE, _OWNER)
    assert client.get("/api/depot").status_code == 200


@pytest.mark.parametrize("schema", [SNAPSHOT_SCHEMA, SNAPSHOT_SCHEMA - 1])
def test_hosted_reader_opens_current_and_previous_snapshot_schema(hosted_env, schema):
    """#508 AC6: owner can read a synthetic snapshot before and after the writer update."""
    if schema != SNAPSHOT_SCHEMA:
        _rewrite_core(hosted_env["snapshot_dir"], lambda conn: None, schema=schema)
    client = _client(web_hosted.build_app(hosted_env["dir"]), _TREE)
    _sign_in(client, _TREE, _OWNER)
    status = client.get("/api/status")
    assert status.status_code == 200 and status.json()["snapshot_schema"] == schema
    depot = client.get("/api/depot")
    assert depot.status_code == 200 and _HOLDING in depot.text


def test_hosted_health_is_public_when_storage_is_offline(hosted_env):
    """#508 AC5: an HTTP probe bypasses the provider and storage and gets a fixed body."""
    storage = hosted_env["r2_client"]
    storage.offline = True
    app = web_hosted.build_app(hosted_env["r2"] | {"APP_AUTH_TLS_PROXY": "1"})
    with TestClient(app, base_url="http://probe.example.test", client=("203.0.113.5", 42000)) as client:
        health = client.get("/health", headers={"Cookie": f"{_TREE_SESSION}=synthetic-cookie"})
    assert health.status_code == 200
    assert health.content == b"ok"
    assert health.headers["content-type"] == "text/plain; charset=utf-8"
    assert health.headers["cache-control"] == "private, no-store"
    assert "set-cookie" not in health.headers
    assert storage.calls == []
    hosted_env["provider"].sdk.verify_session_cookie.assert_not_called()
    assert not hosted_env["identity_dir"].exists()


def test_owner_signs_in_and_reads_depot_from_synthetic_r2(hosted_env):
    """AC3: owner authenticates via synthetic provider and reads ``/api/depot`` from synthetic R2."""
    app = web_hosted.build_app(hosted_env["r2"])
    client = _client(app, _TREE)
    landing = client.get("/")
    assert landing.status_code == 200
    assert 'data-owner-only="true"' in landing.text
    assert 'id="auth-register" type="button" disabled hidden' in landing.text
    assert client.get("/api/depot").status_code == 401
    assert client.get("/static/js/auth/accounts.js").status_code == 401

    csrf = _sign_in(client, _TREE, _OWNER)
    assert client.get(_STATUS).json()["owner"] is True
    depot = client.get("/api/depot")
    assert depot.status_code == 200 and _HOLDING in depot.text
    assert ("synthetic-bucket", "data/manifest.json") in hosted_env["r2_client"].calls
    assert 'data-owner-only="true"' in client.get("/dashboard").text
    for path in ("/accounts", "/api/accounts"):
        assert client.get(path).status_code == 404
    assert client.post(
        f"/api/accounts/{'a' * 32}/approve", headers=_headers(client, csrf)
    ).status_code == 404


@pytest.fixture
def hosted_storage_clock(hosted_env, monkeypatch):
    """Use one controllable clock for manifest caching, the hosted app and its status."""
    now = [_NOW]
    monkeypatch.setattr(web_hosted, "create_app", partial(create_app, clock=lambda: now[0]))
    monkeypatch.setattr(SnapshotSource, "from_r2", partial(SnapshotSource.from_r2, clock=lambda: now[0]))
    manifest = _load_manifest(hosted_env["snapshot_dir"])
    manifest["generated_at"] = (_NOW - timedelta(minutes=5)).isoformat()
    manifest.pop("source_times", None)
    hosted_env["r2_client"]._objects["data/manifest.json"] = json.dumps(manifest).encode()
    return now


def test_hosted_outage_keeps_views_and_recovers_on_next_refresh(hosted_env, hosted_storage_clock, caplog):
    """AC1/AC2/AC3/AC7: keep the data and its age during R2 failure, then serve a newer stand."""
    now = hosted_storage_clock
    pause = timedelta(seconds=MANIFEST_TTL_SECONDS)
    storage = hosted_env["r2_client"]
    client = _client(web_hosted.build_app(hosted_env["r2"]), _TREE)
    _sign_in(client, _TREE, _OWNER)
    initial = client.get("/api/status").json()
    assert initial["stale"] is False and initial["age_minutes"] == 5

    company = client.get("/api/companies").json()["companies"][0]["key"]
    index = next(iter(index_members.members()))
    detail = next(row["detail_key"] for row in client.get("/api/valuation").json()["rows"] if row.get("detail_key"))
    paths = (
        "/api/start", "/api/depot", "/api/depot/performance", "/api/depot/risk",
        "/api/watchlist", "/api/markets", f"/api/markets/index/{index}", "/api/companies",
        "/api/analysis/navigation", "/api/valuation", f"/api/valuation/{detail}",
    )
    views = {path: client.get(path).json() for path in paths}
    analysis_path = f"/api/analysis/{company}"
    private = TestClient(create_app(SnapshotSource.from_dir(hosted_env["snapshot_dir"]), clock=lambda: now[0]))
    analysis = private.get(analysis_path)
    assert analysis.status_code == 200 and analysis.json().get("available", True)

    storage.offline = True
    now[0] += pause
    calls = len(storage.calls)
    status = client.get("/api/status").json()
    assert status["stale"] is True and status["reason"] == REFRESH_FAILED_MESSAGE
    assert status["generated_at"] == initial["generated_at"]
    assert status["daily_at"] == initial["daily_at"] and status["age_minutes"] == 6
    assert "vor 6 Min." in status["message"]
    for path in paths:
        view = client.get(path).json()
        if path == "/api/markets":
            # The exchange clocks describe the request time, not the snapshot.
            assert view.pop("clock") != views[path].pop("clock")
        assert view == views[path], path
    assert client.get(analysis_path).json() == analysis.json()
    assert storage.calls[calls:] == [("synthetic-bucket", "data/manifest.json")]

    now[0] += pause
    calls = len(storage.calls)
    for _ in range(100):
        body = client.get("/api/status").json()
        assert body["reason"] == REFRESH_FAILED_MESSAGE and body["age_minutes"] == 7
    assert storage.calls[calls:] == [("synthetic-bucket", "data/manifest.json")]
    for private_value in (
        "synthetic-storage.example.test", "synthetic-bucket", "data/manifest.json", "synthetic-object-name",
    ):
        assert private_value not in status["message"] + status["reason"] + caplog.text

    storage.offline = False
    directory = hosted_env["snapshot_dir"]
    live = _build_live_payloads(SnapshotCoordinator(SnapshotSource.from_dir(directory)), now[0])
    _write_live_snapshot(directory, now[0], live)
    storage._objects.update(
        (key, value) for key, value in _r2_objects_from_dir(directory).items() if key.startswith("data/live/")
    )
    assert client.get("/api/status").json()["reason"] == REFRESH_FAILED_MESSAGE
    live_at = now[0]
    now[0] += pause
    recovered = client.get("/api/status").json()
    assert recovered["stale"] is False and recovered["reason"] is None
    assert recovered["live_at"] == live_at.isoformat()
    depot = client.get("/api/depot").json()
    assert depot["available"] and depot != views["/api/depot"]


def test_hosted_cold_start_without_storage_recovers(hosted_env, hosted_storage_clock, caplog):
    """AC4/AC7: the process starts before storage works and later serves the first snapshot."""
    storage = hosted_env["r2_client"]
    storage.offline = True
    client = _client(web_hosted.build_app(hosted_env["r2"]), _TREE)
    assert hosted_env["s3_factory"].call_args.kwargs == {"bounded": True}
    assert storage.calls == []
    _sign_in(client, _TREE, _OWNER)
    assert client.get("/dashboard").status_code == 200
    depot = client.get("/api/depot")
    assert depot.status_code == 200
    assert depot.json() == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}
    status = client.get("/api/status").json()
    assert status["stale"] is True and status["age_minutes"] is None
    assert status["reason"] == SNAPSHOT_UNAVAILABLE_MESSAGE
    for private_value in (
        "synthetic-storage.example.test", "synthetic-bucket", "data/manifest.json", "synthetic-object-name",
    ):
        assert private_value not in depot.text + caplog.text
    assert storage.calls == [("synthetic-bucket", "data/manifest.json")]

    storage.offline = False
    hosted_storage_clock[0] += timedelta(seconds=MANIFEST_TTL_SECONDS)
    assert client.get("/api/status").json()["stale"] is False
    assert _HOLDING in client.get("/api/depot").text


def test_other_verified_account_gets_403_without_row_cookie_or_snapshot_read(hosted_env):
    """AC4: non-owner receives 403 with fixed German text, no store row, no cookie and no R2 call."""
    app = web_hosted.build_app(hosted_env["r2"])
    client = _client(app, _TREE)
    response = _exchange(client, _TREE, _MEMBER)
    assert response.status_code == 403
    assert response.json()["detail"] == "Kein Besitzerzugriff für dieses Konto."
    assert _TREE_SESSION not in client.cookies
    assert not hosted_env["identity_dir"].exists()
    assert _account_rows(hosted_env["identity_dir"]) == []
    assert hosted_env["r2_client"].calls == []
    assert client.get("/api/depot").status_code == 401


def test_restart_with_empty_identity_dir_lets_owner_sign_in_again(hosted_env, tmp_path):
    """AC5: restarting with a fresh empty account directory yields a new ID and full owner access."""
    first_dir = tmp_path / "identity-first"
    second_dir = tmp_path / "identity-second"
    first_app = web_hosted.build_app(hosted_env["r2"] | {"HOST_IDENTITY_DIR": str(first_dir)})
    first_client = _client(first_app, _TREE)
    _sign_in(first_client, _TREE, _OWNER)
    old_cookie = {"Cookie": f"{_TREE_SESSION}={first_client.cookies[_TREE_SESSION]}"}
    [first_row] = _account_rows(first_dir)
    assert _HOLDING in first_client.get("/api/depot").text

    second_app = web_hosted.build_app(hosted_env["r2"] | {"HOST_IDENTITY_DIR": str(second_dir)})
    second_client = _client(second_app, _TREE)
    assert second_client.get("/api/depot", headers=old_cookie).status_code == 401
    _sign_in(second_client, _TREE, _OWNER)
    [second_row] = _account_rows(second_dir)
    assert second_row[3] != first_row[3]
    assert second_client.get("/api/depot").status_code == 200


def test_cli_flags_and_uvicorn_disable_proxy_headers(hosted_env, monkeypatch):
    """Keep ``proxy_headers=False`` and validate CLI port/TLS arguments without echoing values."""
    with pytest.raises(SystemExit):
        web_hosted.parse_cli(["--port", _SECRET_SENTINEL], {})
    with pytest.raises(SystemExit):
        web_hosted.parse_cli(["--ssl-certfile", "cert.pem"], {})
    with pytest.raises(SystemExit):
        web_hosted.parse_cli(["--ssl-keyfile", "key.pem"], {})

    host, port, tls = web_hosted.parse_cli(
        ["--host", "100.64.0.5", "--port", "8443", "--ssl-certfile", "c.pem", "--ssl-keyfile", "k.pem"],
        {},
    )
    assert (host, port, tls) == ("100.64.0.5", 8443, {"ssl_certfile": "c.pem", "ssl_keyfile": "k.pem"})

    for key, value in hosted_env["r2"].items():
        monkeypatch.setenv(key, value)
    run_mock = Mock()
    monkeypatch.setattr(web_hosted.uvicorn, "run", run_mock)
    web_hosted.main(["--host", "127.0.0.1", "--port", "8505"])
    run_mock.assert_called_once()
    _, kwargs = run_mock.call_args
    assert kwargs["proxy_headers"] is False
    assert kwargs["access_log"] is False and kwargs["ws"] == "none"
    assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8505


@pytest.mark.parametrize(("args", "environ", "expected"), [
    ([], {}, 8505),
    ([], {"PORT": "18085"}, 18085),
    ([], {"PORT": "18085", "DEPOT_WEB_PORT": "18086"}, 18086),
    (["--port", "18087"], {"PORT": "18085", "DEPOT_WEB_PORT": "18086"}, 18087),
])
def test_hosted_cli_supports_platform_port(args, environ, expected):
    """Prefer the existing CLI and deployment settings over the platform port."""
    assert web_hosted.parse_cli(args, environ)[1] == expected


@pytest.mark.parametrize("invalid", [_SECRET_SENTINEL, "0", "65536"])
def test_invalid_platform_port_names_setting_without_value(invalid, capsys):
    """Malformed or out-of-range platform port values fail closed."""
    with pytest.raises(SystemExit) as exc:
        web_hosted.parse_cli([], {"PORT": invalid})
    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "Hosted-Konfiguration ungültig: PORT." in stderr
    assert invalid not in stderr


def test_documented_route_table_matches_hosted_app(hosted_env):
    """#506 AC3: every registered route and method appears in ``docs/APP_AUTH.md`` without drift."""
    app = web_hosted.build_app(hosted_env["r2"] | {"APP_AUTH_TLS_PROXY": "1"})
    documented = _documented_routes()
    assert _proxy_app_routes(app) == set(documented)
    assert set(documented.values()) == {
        "öffentlich", "Besitzer lesen", "Besitzer schreiben", "abgewiesen",
    }


def test_hosted_cache_policy_covers_every_route(hosted_env):
    """#507 AC1–AC3: conditional requests still need authorization and only assets can be cached."""
    app = web_hosted.build_app(hosted_env["dir"] | {"APP_AUTH_TLS_PROXY": "1"})
    owner = _client(app, _TREE)
    anonymous = _client(app, _TREE)
    for client in (owner, anonymous):
        client.headers.update({
            "X-Forwarded-Proto": "https", "If-None-Match": "*",
            "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT",
        })
    csrf = _sign_in(owner, _TREE, _OWNER)
    version = owner.get("/api/version").json()["assets"]
    asset = f"/assets/{version}/js/app.js"
    asset_route = ("GET", "/assets/{version}/{name:path}")
    routes = _documented_routes()
    assert _proxy_app_routes(app) == set(routes)

    def assert_private(response):
        """Check that the response has neither a freshness lifetime nor validators."""
        assert response.headers["cache-control"] == "private, no-store", response.url.path
        assert "etag" not in response.headers and "last-modified" not in response.headers, response.url.path

    for method, template in sorted(routes, key=lambda route: (route == ("POST", _LOGOUT), route)):
        path = asset if (method, template) == asset_route else _proxy_path(template)
        if template == "/api/reports{path:path}":
            path = "/api/reports"
        response = owner.request(
            method, path, headers=_headers(owner, csrf), follow_redirects=False,
            json={"id_token": f'{_TREE["APP_AUTH_PROVIDER_PROJECT"]}.id.{_OWNER}'} if (method, path) == (
                "POST", _STATUS,
            ) else None,
        )
        if (method, path) == ("POST", _STATUS):
            assert response.status_code == 200
            csrf = response.json()["csrf_token"]
        if (method, template) == asset_route:
            assert response.status_code == 200 and response.content
            assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
        else:
            assert response.status_code != 304, path
            assert_private(response)

    denied = anonymous.get(asset)
    assert denied.status_code == 401
    assert_private(denied)
    redirect = anonymous.get("/dashboard", follow_redirects=False)
    assert redirect.status_code == 303
    assert_private(redirect)

    _sign_in(owner, _TREE, _OWNER)
    wrong_version = ("1" if version[0] == "0" else "0") + version[1:]
    for path in (f"/assets/{wrong_version}/js/app.js", f"/assets/{version}/missing.js"):
        missing = owner.get(path)
        assert missing.status_code == 404
        assert_private(missing)
    html = owner.get(f"/assets/{version}/index.html")
    assert html.status_code == 200
    assert_private(html)
    method_error = owner.head(asset)
    assert method_error.status_code == 405
    assert_private(method_error)


def test_hosted_asset_304_is_never_cacheable(hosted_env, monkeypatch):
    """#507 AC1: even an asset handler emitting a 304 cannot grant a cache lifetime."""
    app = web_hosted.build_app(hosted_env["dir"])
    owner = _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    version = owner.get("/api/version").json()["assets"]
    monkeypatch.setattr(_Assets, "response", Mock(return_value=Response(status_code=304, headers={
        "Cache-Control": "max-age=31536000, immutable", "ETag": '"synthetic"',
        "Last-Modified": "Fri, 01 Jan 2100 00:00:00 GMT",
    })))
    response = owner.get(f"/assets/{version}/js/app.js")
    assert response.status_code == 304
    assert response.headers["cache-control"] == "private, no-store"
    assert "etag" not in response.headers and "last-modified" not in response.headers


@pytest.mark.allow_hosts(["127.0.0.1"])
def test_hosted_browser_reuses_assets_and_forgets_private_history(hosted_env, tmp_path):
    """#507 AC4–AC5: exercise the real HTTP cache and back navigation on a synthetic HTTPS origin."""
    origin = _TREE["APP_AUTH_ORIGIN"]
    app = web_hosted.build_app(hosted_env["dir"])
    requests = []

    @app.middleware("http")
    async def record(request, call_next):
        """Record arrivals at the server without using browser routing, which disables its cache."""
        requests.append(request.url.path)
        return await call_next(request)

    owner = _client(app, _TREE)
    _sign_in(owner, _TREE, _OWNER)
    with sync_playwright() as driver:
        chromium = shutil.which("chromium") or shutil.which("google-chrome") or driver.chromium.executable_path
        if not Path(chromium).is_file():
            pytest.skip("Chromium is not installed")
        key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=tree.example.test", "-addext", "subjectAltName=DNS:tree.example.test",
             "-keyout", str(key), "-out", str(cert)],
            check=True, capture_output=True,
        )
        # Pin this fixture's certificate so Chromium uses the normal HTTPS cache.
        public_key = subprocess.check_output(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
        spki = base64.b64decode(b"".join(public_key.splitlines()[1:-1]))
        pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            config = uvicorn.Config(
                app, lifespan="off", ws="none", proxy_headers=False, access_log=False,
                ssl_certfile=str(cert), ssl_keyfile=str(key),
            )
            server = uvicorn.Server(config)
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                browser = driver.chromium.launch(
                    executable_path=chromium,
                    args=[
                        "--no-proxy-server", f"--ignore-certificate-errors-spki-list={pin}",
                        f"--host-resolver-rules=MAP tree.example.test 127.0.0.1:{port}, MAP * ~NOTFOUND",
                    ],
                    ignore_default_args=["--disable-back-forward-cache"],
                )
                try:
                    context = browser.new_context()
                    context.add_cookies([{
                        "name": _TREE_SESSION, "value": owner.cookies[_TREE_SESSION],
                        "url": origin, "secure": True, "httpOnly": True, "sameSite": "Lax",
                    }])
                    page = context.new_page()
                    page.goto(f"{origin}/dashboard#/depot", wait_until="networkidle")
                    expect(page.locator("#view")).to_contain_text(_HOLDING)
                    assert any(path.endswith("/js/app.js") and path.startswith("/assets/") for path in requests)

                    requests.clear()
                    page.goto(f"{origin}/dashboard?visit=2#/depot", wait_until="networkidle")
                    expect(page.locator("#view")).to_contain_text(_HOLDING)
                    assert {"/dashboard", "/api/depot"} <= set(requests)
                    assert not [path for path in requests if path.startswith("/assets/")]

                    with page.expect_response(f"{origin}{_LOGOUT}") as logout:
                        page.locator("#sign-out").click()
                    assert logout.value.status == 204
                    assert logout.value.header_value("clear-site-data") == '"cache"'
                    page.wait_for_url(f"{origin}/")
                    page.go_back()
                    expect(page.locator("#auth-heading")).to_be_visible()
                    expect(page.locator("#view")).to_have_count(0)
                    assert _HOLDING not in page.content()
                finally:
                    browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()


def test_hosted_check_accepts_the_real_app(hosted_env, monkeypatch, capsys):
    """#509 AC1: the check's expectations match what the hosted app really answers."""
    client = _client(web_hosted.build_app(hosted_env["r2"]), _TREE)

    def connect(_authority, **_options):
        """Replay each probe against the app through the ``http.client`` interface."""
        connection = Mock()

        def request(method, path):
            """Translate the app's answer into an ``http.client`` response."""
            answer = client.request(method, path, follow_redirects=False)
            response = MagicMock(status=answer.status_code, headers=Message())
            for name, value in answer.headers.multi_items():
                response.headers[name] = value
            response.read.side_effect = lambda limit: answer.content[:limit]
            response.__enter__.return_value = response
            connection.getresponse.return_value = response

        connection.request.side_effect = request
        return connection

    monkeypatch.setattr(hosted_check, "HTTPSConnection", connect)
    assert hosted_check.main([_TREE["APP_AUTH_ORIGIN"]]) == 0, capsys.readouterr().out


@pytest.mark.parametrize("width", [390, 1280])
def test_hosted_browser_release_check(hosted_env, hosted_storage_clock, width):
    """#509 AC5: walk the real hosted app without network, a live identity provider or real data."""
    origin = _TREE["APP_AUTH_ORIGIN"]
    client = _client(web_hosted.build_app(hosted_env["r2"]), _TREE)
    storage = hosted_env["r2_client"]
    errors = []

    def respond(route):
        """Serve the synthetic SDK and replay same-origin requests with the browser's own cookies."""
        request = route.request
        if request.url.startswith(_SDK_URL):
            route.fulfill(content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"},
                          body=_SDK[request.url.removeprefix(_SDK_URL)])
            return
        if not request.url.startswith(f"{origin}/"):
            route.abort()
            return
        client.cookies.clear()
        headers = {name: value for name, value in request.all_headers().items()
                   if name in {"content-type", "cookie", "origin", "x-csrf-token"}}
        response = client.request(request.method, request.url, headers=headers,
                                  content=request.post_data_buffer, follow_redirects=False)
        reply_headers = {"content-type": response.headers.get("content-type", "text/plain")}
        if cookies := response.headers.get_list("set-cookie"):
            reply_headers["set-cookie"] = "\n".join(cookies)
        route.fulfill(status=response.status_code, headers=reply_headers, body=response.content)

    with sync_playwright() as driver:
        chromium = shutil.which("chromium") or shutil.which("google-chrome") or driver.chromium.executable_path
        if not Path(chromium).is_file():
            pytest.skip("Chromium is not installed")
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            page = browser.new_page(viewport={"width": width, "height": 844 if width == 390 else 800})
            page.route("**/*", respond)
            page.on("pageerror", lambda error: errors.append(str(error)))
            view = page.locator("#view")
            status = page.locator("#status")
            heading = page.locator("#auth-heading")

            def sign_in(account, expected_status):
                """Submit the browser form and verify the hosted session exchange."""
                submit = page.locator("#auth-submit")
                expect(submit).to_be_enabled()
                page.locator("#auth-email").fill(f"{account}@example.test")
                page.locator("#auth-password").fill("synthetic-password")
                with page.expect_response(lambda response: response.url == f"{origin}{_STATUS}"
                                          and response.request.method == "POST") as exchange:
                    submit.click()
                assert exchange.value.status == expected_status

            page.goto(f"{origin}/")
            sign_in("member", 403)
            expect(page.locator("#auth-message")).to_contain_text("fehlgeschlagen")
            expect(heading).to_have_text("Anmelden")
            expect(view).to_have_count(0)
            assert storage.calls == []

            sign_in("owner", 200)
            page.wait_for_url(f"{origin}/dashboard#/start")
            expect(status).to_contain_text("Datenstand:")
            expect(status).not_to_have_class("stale")
            for name, fragment, api in (
                ("Depot", "depot", "/api/depot"),
                ("Depot", "depot/rendite", "/api/depot/performance"),
                ("Depot", "depot/risiko", "/api/depot/risk"),
                ("Watchlist", "watchlist", "/api/watchlist"),
                ("Märkte", "maerkte", "/api/markets"),
                ("Technik", "technik", "/api/analysis/navigation"),
                ("Fundamental", "fundamental/innerer-wert", "/api/valuation"),
                ("Sentiment", "sentiment", "/api/analysis/navigation"),
                ("Handbuch", "handbuch", "/api/handbook"),
                ("Start", "start", "/api/start"),
            ):
                with page.expect_response(lambda response: response.url.partition("?")[0] == f"{origin}{api}",
                                          timeout=10_000) as loaded:
                    page.goto(f"{origin}/dashboard#/{fragment}")
                assert loaded.value.ok
                assert loaded.value.json().get("available", True), fragment
                expect(view.locator("h1")).to_have_text(name)
                expect(view).not_to_contain_text("wird geladen")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), fragment

            hosted_storage_clock[0] += timedelta(days=7)
            page.evaluate(_VISIBILITY, "hidden")
            page.evaluate(_VISIBILITY, "visible")
            page.wait_for_url(f"{origin}/#/start")
            expect(heading).to_have_text("Anmelden")
            expect(view).to_have_count(0)

            sign_in("owner", 200)
            page.wait_for_url(f"{origin}/dashboard#/start")
            expect(status).to_have_class("stale")
            expect(status).to_contain_text("älter als ein Handelstag")
            storage.offline = True
            hosted_storage_clock[0] += timedelta(seconds=MANIFEST_TTL_SECONDS)
            page.goto(f"{origin}/dashboard#/depot")
            page.reload()
            expect(status).to_contain_text(REFRESH_FAILED_MESSAGE)
            expect(view).to_contain_text(_HOLDING)

            with page.expect_response(f"{origin}{_LOGOUT}") as logout:
                page.locator("#sign-out").click()
            assert logout.value.status == 204
            page.wait_for_url(f"{origin}/")
            expect(heading).to_have_text("Anmelden")
            expect(view).to_have_count(0)
            assert not any(cookie["name"] == _TREE_SESSION for cookie in page.context.cookies(origin))
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("bad_value", ["true", "yes", "2", f"{_SECRET_SENTINEL}\n"])
def test_invalid_tls_proxy_setting_exits_without_value(hosted_env, bad_value):
    """#506: invalid ``APP_AUTH_TLS_PROXY`` fails closed naming the setting and never its value."""
    with pytest.raises(SystemExit) as exc:
        web_hosted.build_app(hosted_env["r2"] | {"APP_AUTH_TLS_PROXY": bad_value})
    message = str(exc.value)
    assert "APP_AUTH_TLS_PROXY" in message
    assert _SECRET_SENTINEL not in message


def test_hosted_entry_with_tls_proxy_works_over_http_with_forwarded_proto(hosted_env):
    """#506 AC2: ``APP_AUTH_TLS_PROXY=1`` enables sign-in and depot reads behind a TLS proxy."""
    app = web_hosted.build_app(hosted_env["r2"] | {"APP_AUTH_TLS_PROXY": "1"})
    client = TestClient(app, base_url="http://tree.example.test", client=("203.0.113.5", 42000))
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"}
    assert client.get("/api/depot", headers=headers).status_code == 401
    assert client.get(_STATUS).status_code == 403
    boot = client.get(_STATUS, headers=headers)
    assert boot.status_code == 200
    jar = SimpleCookie()
    jar.load("; ".join(boot.headers.get_list("set-cookie")))
    bootstrap_name = next(iter(jar))
    exchange = client.post(
        _STATUS,
        headers={
            **headers,
            "Origin": _TREE["APP_AUTH_ORIGIN"],
            "X-CSRF-Token": boot.json()["csrf_token"],
            "Cookie": f"{bootstrap_name}={jar[bootstrap_name].value}",
        },
        json={"id_token": f'{_TREE["APP_AUTH_PROVIDER_PROJECT"]}.id.{_OWNER}'},
    )
    assert exchange.status_code == 200
    session_jar = SimpleCookie()
    session_jar.load("; ".join(exchange.headers.get_list("set-cookie")))
    session_cookie = f"{_TREE_SESSION}={session_jar[_TREE_SESSION].value}"
    depot = client.get("/api/depot", headers={**headers, "Cookie": session_cookie})
    assert depot.status_code == 200 and _HOLDING in depot.text


def test_private_cli_still_refuses_hosted_and_hosted_cli_exits_without_env(hosted_env, capsys):
    """AC6: ``python -m portfolio_dashboard.web`` keeps refusing ``hosted``; new CLI fails closed."""
    with pytest.raises(SystemExit) as exc:
        web_main.parse_settings([], hosted_env["dir"])
    assert exc.value.code == 2
    assert "HTTPS-ASGI-App" in capsys.readouterr().err

    result = subprocess.run(
        [sys.executable, "-m", "portfolio_dashboard.web.hosted"],
        env={},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "APP_AUTH_MODE" in result.stderr


def test_hosted_views_match_private_app_for_same_snapshot(hosted_env):
    """#503 AC1/AC2/AC4/AC5: every read view matches the private app; hosted hides write controls."""
    private_app = create_app(SnapshotSource.from_dir(hosted_env["snapshot_dir"], clock=lambda: _NOW))
    private_client = TestClient(private_app, client=("127.0.0.1", 42000))
    hosted_app = web_hosted.build_app(hosted_env["dir"])
    hosted_client = _client(hosted_app, _TREE)
    csrf = _sign_in(hosted_client, _TREE, _OWNER)
    owner_headers = _headers(hosted_client, csrf)

    dashboard = hosted_client.get("/dashboard").text
    assert 'id="refresh" hidden' in dashboard
    assert 'id="refresh-status" role="status" hidden' in dashboard
    assert 'id="refresh" disabled' not in dashboard

    for path in (
        "/api/start",
        "/api/depot",
        "/api/depot/performance",
        "/api/depot/risk",
        "/api/watchlist",
        "/api/markets",
        "/api/companies",
        "/api/analysis/navigation",
        "/api/analysis-help",
        "/api/valuation",
        "/api/handbook",
        "/api/handbook/terms",
    ):
        assert hosted_client.get(path).json() == private_client.get(path).json(), path

    first_company = private_client.get("/api/companies").json()["companies"][0]["key"]
    analysis_path = f"/api/analysis/{first_company}"
    assert hosted_client.get(analysis_path).json() == private_client.get(analysis_path).json()

    first_index = next(iter(index_members.members()))
    index_path = f"/api/markets/index/{first_index}"
    assert hosted_client.get(index_path).json() == private_client.get(index_path).json()

    rows = private_client.get("/api/valuation").json()["rows"]
    detail_key = next(row["detail_key"] for row in rows if row.get("detail_key"))
    val_path = f"/api/valuation/{detail_key}"
    private_val = private_client.get(val_path).json()
    hosted_val = hosted_client.get(val_path).json()
    assert {k: v for k, v in hosted_val.items() if k != "editor"} == {
        k: v for k, v in private_val.items() if k != "editor"
    }
    assert hosted_val["editor"]["save_disabled"] == HOSTED_READ_ONLY_MESSAGE
    assert HOSTED_PREVIEW_NOTE in hosted_val["editor"]["intro"]
    assert "DEPOT_INPUTS_DIR" not in str(hosted_val["editor"])

    # AC4: DCF preview works in hosted mode without saving.
    editor = hosted_val["editor"]
    scenario = editor["scenarios"][0]
    draft = {
        "scenario": scenario["key"],
        "values": scenario["values"],
        "first_year_end": scenario["first_year_end"],
        "base_revision": editor["base_revision"],
        "data_version": editor["data_version"],
        "confirmed": True,
        "investment_phase": scenario["investment_phase"],
    }
    preview = hosted_client.post("/api/dcf/preview", headers=owner_headers, json={"identity": detail_key, "draft": draft})
    assert preview.status_code == 200
    assert preview.json()["available"] is True

    # AC5: private web app keeps its original DEPOT_INPUTS_DIR messages.
    assert private_client.get("/api/requests").json()["message"] == NO_INPUTS_MESSAGE
    assert private_val["editor"]["save_disabled"] == NO_SAVE_INPUTS_MESSAGE
    assert hosted_client.get("/api/requests").json() == {
        "available": False, "message": HOSTED_READ_ONLY_MESSAGE, "notes": None,
    }


@pytest.mark.parametrize("tls_proxy", [False, True], ids=["direct", "tls-proxy"])
def test_hosted_refused_routes_return_fixed_german_message_without_writing(hosted_env, tls_proxy):
    """#503 AC3: refused routes return 4xx or 503 with fixed German text and write no file."""
    env = hosted_env["dir"] | ({"APP_AUTH_TLS_PROXY": "1"} if tls_proxy else {})
    app = web_hosted.build_app(env)
    before = sorted(p.relative_to(hosted_env["snapshot_dir"]) for p in hosted_env["snapshot_dir"].rglob("*"))
    if tls_proxy:
        client = TestClient(app, base_url="http://tree.example.test", client=("203.0.113.5", 42000))
        proxy = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"}
        boot = client.get(_STATUS, headers=proxy)
        jar = SimpleCookie()
        jar.load("; ".join(boot.headers.get_list("set-cookie")))
        csrf_name = next(iter(jar))
        exchange = client.post(
            _STATUS,
            headers={
                **proxy, "Origin": _TREE["APP_AUTH_ORIGIN"],
                "X-CSRF-Token": boot.json()["csrf_token"],
                "Cookie": f"{csrf_name}={jar[csrf_name].value}",
            },
            json={"id_token": f'{_TREE["APP_AUTH_PROVIDER_PROJECT"]}.id.{_OWNER}'},
        )
        session_jar = SimpleCookie()
        session_jar.load("; ".join(exchange.headers.get_list("set-cookie")))
        headers = {
            **proxy, "Origin": _TREE["APP_AUTH_ORIGIN"],
            "X-CSRF-Token": exchange.json()["csrf_token"],
            "Cookie": f"{_TREE_SESSION}={session_jar[_TREE_SESSION].value}",
        }
        post_expected = (403, "Herkunfts- oder CSRF-Prüfung fehlgeschlagen.")
    else:
        client = _client(app, _TREE)
        csrf = _sign_in(client, _TREE, _OWNER)
        headers = _headers(client, csrf)
        post_expected = None

    minimal_draft = {
        "scenario": "base",
        "values": {},
        "first_year_end": "2027-12-31",
        "base_revision": 1,
        "data_version": "v1",
        "confirmed": False,
        "investment_phase": False,
    }
    for path, body, direct_detail in (
        ("/api/requests", {"kind": "full"}, HOSTED_READ_ONLY_MESSAGE),
        ("/api/assumptions/synthetic", minimal_draft, HOSTED_READ_ONLY_MESSAGE),
        ("/api/adhoc/requests", {"kind": "facts", "ticker": "AAA"}, ADHOC_DISABLED_MESSAGE),
        ("/api/adhoc/requests/00000000-0000-4000-8000-000000000001/valuation", {}, ADHOC_DISABLED_MESSAGE),
        ("/api/adhoc/requests/00000000-0000-4000-8000-000000000001/scenarios", {}, ADHOC_DISABLED_MESSAGE),
    ):
        response = client.post(path, headers=headers, json=body)
        expected_status, expected_detail = post_expected or (503, direct_detail)
        assert response.status_code == expected_status, (path, response.text)
        assert response.json()["detail"] == expected_detail
        assert "DEPOT_INPUTS_DIR" not in response.text
        assert "Tailnet" not in response.text

    for path, expected_status, expected_detail in (
        ("/api/requests/00000000-0000-4000-8000-000000000001", 503, HOSTED_READ_ONLY_MESSAGE),
        ("/api/adhoc/requests/00000000-0000-4000-8000-000000000001", 503, ADHOC_DISABLED_MESSAGE),
        ("/api/adhoc/requests/00000000-0000-4000-8000-000000000001/result", 503, ADHOC_DISABLED_MESSAGE),
        ("/api/reports", 404, HOSTED_READ_ONLY_MESSAGE),
        ("/api/reports/auth/session", 404, HOSTED_READ_ONLY_MESSAGE),
    ):
        response = client.get(path, headers=headers)
        assert response.status_code == expected_status, (path, response.text)
        assert response.json()["detail"] == expected_detail

    for path in ("/api/reports/auth/logout", "/api/reports/import/preview"):
        response = client.post(path, headers=headers)
        expected = post_expected or (404, HOSTED_READ_ONLY_MESSAGE)
        assert (response.status_code, response.json()["detail"]) == expected, path
    after = sorted(p.relative_to(hosted_env["snapshot_dir"]) for p in hosted_env["snapshot_dir"].rglob("*"))
    assert after == before


def test_test_client_module_imports_no_firebase_admin():
    """Never import ``firebase_admin`` in offline tests."""
    assert "firebase_admin" not in sys.modules
