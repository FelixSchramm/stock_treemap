"""Offline tests for the owner-only hosted entry point ``python -m portfolio_dashboard.web.hosted`` (#505)."""

import itertools
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import BotoCoreError
from conftest import copy_demo_snapshot
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount
from test_snapshot_source import FakeR2Client, _r2_objects_from_dir
from test_web_isolation import (
    _HOLDING,
    _MEMBER,
    _NOW,
    _OWNER,
    _STATUS,
    _TREE,
    _TREE_SESSION,
    _client,
    _exchange,
    _headers,
    _Provider,
    _sign_in,
)

from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR
from portfolio_dashboard.identity.firebase import FirebaseSessions
from portfolio_dashboard.web import __main__ as web_main
from portfolio_dashboard.web import hosted as web_hosted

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
    assert kwargs["access_log"] is False
    assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8505


def _collect_app_routes(app):
    """Flatten ``app.routes`` (including FastAPI ``_IncludedRouter`` and mounts) to ``(method, path)``."""
    found = set()
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                found.add((method, route.path))
        elif isinstance(route, Mount):
            found.add(("GET", f"{route.path}/{{path:path}}"))
        elif hasattr(route, "original_router"):
            for sub in route.original_router.routes:
                if isinstance(sub, APIRoute):
                    for method in sub.methods:
                        found.add((method, sub.path))
    return found


def _parse_documented_routes():
    """Read the hosted route table from ``docs/APP_AUTH.md``."""
    doc = Path(__file__).resolve().parents[1] / "docs" / "APP_AUTH.md"
    section = doc.read_text(encoding="utf-8").split("## Routentabelle (Hosted)", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in section.splitlines():
        match = re.match(r"^\| `([A-Z]+)` \| `([^`]+)` \| ([^|]+?) \|", line)
        if match:
            method, path, classification = match.groups()
            rows[(method, path)] = classification.strip()
    return rows


def test_documented_route_table_matches_hosted_app(hosted_env):
    """#506 AC3: every registered route and method appears in ``docs/APP_AUTH.md`` without drift."""
    app = web_hosted.build_app(hosted_env["r2"] | {"APP_AUTH_TLS_PROXY": "1"})
    actual = _collect_app_routes(app)
    documented = _parse_documented_routes()
    assert actual == set(documented)
    assert set(documented.values()) == {
        "öffentlich", "Besitzer lesen", "Besitzer schreiben", "abgewiesen",
    }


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


def test_test_client_module_imports_no_firebase_admin():
    """Never import ``firebase_admin`` in offline tests."""
    assert "firebase_admin" not in sys.modules
