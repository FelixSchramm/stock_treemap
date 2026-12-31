"""Tests for the private MCP endpoint (#517): settings, auth, host/origin, status tool and isolation."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient

from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.server import (
    DEFAULT_MCP_PORT,
    LISTEN_HOST,
    MAX_REQUEST_BODY_BYTES,
    McpSecurityMiddleware,
    create_mcp_app,
    load_settings,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import create_app as create_web_app

TEST_TOKEN = "synth-test-token-0123456789-abcdef-ghijkl"
PUBLIC_HOST = "depot-synth.example.ts.net"
DEMO_NOW = datetime(2026, 10, 23, 13, 30, tzinfo=UTC)
BASE_URL = f"http://127.0.0.1:{DEFAULT_MCP_PORT}"
MCP_HEADERS = {
    "X-API-Key": TEST_TOKEN,
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def _env(**overrides: str | None) -> dict[str, str]:
    """Build a valid synthetic MCP environment mapping with optional overrides."""
    values: dict[str, str | None] = {
        "MCP_ENABLED": "1",
        "MCP_TOKEN": TEST_TOKEN,
        "MCP_PUBLIC_HOST": PUBLIC_HOST,
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 request payload."""
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _raw_asgi_request(
    app: Any,
    *,
    method: str = "POST",
    path: str = "/mcp",
    headers: list[tuple[bytes, bytes]] | None = None,
    chunks: list[bytes] = (b"",),
) -> tuple[int, dict[bytes, bytes], bytes]:
    """Drive an ASGI app directly in memory for duplicate headers and streaming bodies."""
    raw_headers = list(headers or [])
    messages: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        messages.append(
            {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        )
    if not messages:
        messages.append({"type": "http.request", "body": b"", "more_body": False})
    pos = 0
    status = 0
    resp_headers: dict[bytes, bytes] = {}
    body = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal pos
        if pos < len(messages):
            item = messages[pos]
            pos += 1
            return item
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
            for key, value in message.get("headers", ()):
                resp_headers[key.lower()] = value
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": raw_headers,
        "server": ("127.0.0.1", DEFAULT_MCP_PORT),
    }
    asyncio.run(app(scope, receive, send))
    return status, resp_headers, bytes(body)


def _update_manifest(directory: Path, **fields: object) -> None:
    """Overwrite top-level fields of a synthetic snapshot manifest."""
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(fields)
    path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("overrides", "forbidden"),
    [
        ({"MCP_ENABLED": None}, ()),
        ({"MCP_ENABLED": "0"}, ()),
        ({"MCP_ENABLED": "true"}, ("true",)),
        ({"MCP_ENABLED": " 1"}, ()),
        ({"MCP_TOKEN": None}, ()),
        ({"MCP_TOKEN": "short-secret-value-12345678901"}, ("short-secret-value-12345678901",)),
        ({"MCP_TOKEN": "has space " + "x" * 30}, ("has space",)),
        ({"MCP_TOKEN": "bad\nline-" + "x" * 30}, ("bad\nline",)),
        ({"MCP_TOKEN": "ü" * 32}, ("üü",)),
        ({"MCP_PUBLIC_HOST": None}, ()),
        ({"MCP_PUBLIC_HOST": ""}, ()),
        ({"MCP_PUBLIC_HOST": "https://secret-host.example"}, ("secret-host.example",)),
        ({"MCP_PUBLIC_HOST": "secret-host.example/mcp"}, ("secret-host.example",)),
        ({"MCP_PUBLIC_HOST": "*.example.ts.net"}, ("example.ts.net",)),
        ({"MCP_PUBLIC_HOST": "secret-host.example:99999"}, ("secret-host.example", "99999")),
        ({"MCP_PUBLIC_HOST": "secret-host.example:0"}, ("secret-host.example",)),
        ({"MCP_PORT": "99999"}, ("99999",)),
        ({"MCP_PORT": "0"}, ()),
        ({"MCP_PORT": "not-a-port"}, ("not-a-port",)),
    ],
)
def test_invalid_settings_exit_with_german_message_without_values(
    overrides: dict[str, str | None],
    forbidden: tuple[str, ...],
):
    """AC1: disabled flag, short token, missing/bad host or bad port fail without leaking values."""
    env = _env(**overrides)
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(env)
    message = str(exc_info.value)
    assert "MCP" in message
    for value in forbidden:
        assert value not in message
    with pytest.raises(SystemExit) as exit_info:
        _call_main_with_env(env)
    assert exit_info.value.code != 0
    exit_message = str(exit_info.value.code)
    for value in forbidden:
        assert value not in exit_message


def _call_main_with_env(env: dict[str, str]) -> None:
    """Invoke ``mcp_main.main(['--demo'])`` with an isolated temporary environment."""
    monkey = pytest.MonkeyPatch()
    for key in ("MCP_ENABLED", "MCP_TOKEN", "MCP_PUBLIC_HOST", "MCP_PORT", "PORTFOLIO_SNAPSHOT_DIR"):
        monkey.delenv(key, raising=False)
    for key, value in env.items():
        monkey.setenv(key, value)
    try:
        mcp_main.main(["--demo"])
    finally:
        monkey.undo()


def test_valid_settings_and_missing_snapshot_dir():
    """AC1: valid env defaults to port 8012, loopback host and requires snapshot dir without --demo."""
    settings = load_settings(_env(MCP_PUBLIC_HOST="DEPOT-SYNTH.EXAMPLE.TS.NET"))
    assert settings.port == DEFAULT_MCP_PORT == 8012
    assert settings.public_host == PUBLIC_HOST
    assert LISTEN_HOST == "127.0.0.1"
    assert TEST_TOKEN not in repr(settings)
    assert PUBLIC_HOST not in repr(settings)

    demo_source, demo_settings = mcp_main.resolve_runtime(["--demo"], _env())
    assert demo_source.name == "demo"
    assert demo_settings.port == 8012

    with pytest.raises(ConfigurationError, match="PORTFOLIO_SNAPSHOT_DIR"):
        mcp_main.resolve_runtime([], _env())


def test_unauthorized_requests_return_401_and_log_method_and_count_only(caplog):
    """AC2: missing, wrong, duplicate or Bearer keys get 401 before any tool runs."""
    calls: list[int] = []

    def spy_status() -> dict[str, object]:
        calls.append(1)
        return {"ok": True}

    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, status_provider=spy_status)

    wrong_key = "wrong-secret-key-never-log-me-0123456789"
    with caplog.at_level(logging.WARNING, logger="portfolio_dashboard.mcp_server.server"):
        status, headers, body = _raw_asgi_request(
            app,
            method="POST",
            path="/mcp?secret_query=never-log-query",
            headers=[(b"host", b"127.0.0.1:8012")],
        )
        assert status == 401
        assert json.loads(body) == {"error": "unauthorized"}
        assert headers[b"cache-control"] == b"no-store"

        status, _, body = _raw_asgi_request(
            app,
            method="GET",
            path="/mcp",
            headers=[
                (b"host", b"127.0.0.1:8012"),
                (b"x-api-key", wrong_key.encode("utf-8")),
            ],
        )
        assert status == 401
        assert json.loads(body) == {"error": "unauthorized"}

        # Duplicate X-API-Key (even when one matches) must be denied.
        status, _, body = _raw_asgi_request(
            app,
            method="POST",
            path="/mcp",
            headers=[
                (b"host", b"127.0.0.1:8012"),
                (b"x-api-key", TEST_TOKEN.encode("utf-8")),
                (b"x-api-key", wrong_key.encode("utf-8")),
            ],
        )
        assert status == 401
        assert json.loads(body) == {"error": "unauthorized"}

        # Bearer auth is not accepted instead of X-API-Key.
        status, _, _ = _raw_asgi_request(
            app,
            method="POST",
            path="/mcp",
            headers=[
                (b"host", b"127.0.0.1:8012"),
                (b"authorization", f"Bearer {TEST_TOKEN}".encode("utf-8")),
            ],
        )
        assert status == 401

        # Non-ASCII key bytes fail cleanly without raising TypeError.
        status, _, _ = _raw_asgi_request(
            app,
            method="POST",
            path="/mcp",
            headers=[
                (b"host", b"127.0.0.1:8012"),
                (b"x-api-key", "schlüssel".encode("utf-8")),
            ],
        )
        assert status == 401

        # Malformed HTTP method is sanitized in logs.
        status, _, _ = _raw_asgi_request(
            app,
            method="BAD\nMETHOD",
            path="/mcp",
            headers=[(b"host", b"127.0.0.1:8012")],
        )
        assert status == 401

    assert calls == []
    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        "mcp_unauthorized method=POST count=1",
        "mcp_unauthorized method=GET count=2",
        "mcp_unauthorized method=POST count=3",
        "mcp_unauthorized method=POST count=4",
        "mcp_unauthorized method=POST count=5",
        "mcp_unauthorized method=INVALID count=6",
    ]
    joined = "\n".join(messages)
    assert TEST_TOKEN not in joined
    assert wrong_key not in joined
    assert "never-log-query" not in joined
    assert "/mcp" not in joined


@pytest.mark.parametrize(
    "host_headers",
    [
        [],
        [b"evil.example"],
        [b"127.0.0.1.evil.example"],
        [b"localhost:8012.evil.example"],
        [f"{PUBLIC_HOST}.evil.example".encode("ascii")],
        [f"{PUBLIC_HOST}:9999".encode("ascii")],
        [b"localhost:0"],
        [b"127.0.0.1:8012", b"evil.example"],
    ],
)
def test_foreign_or_invalid_host_refused_even_with_valid_key(host_headers: list[bytes], caplog):
    """AC3: foreign, malformed, missing or duplicate Host headers are refused with 421."""
    calls: list[int] = []
    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, status_provider=lambda: calls.append(1) or {})

    headers = [(b"x-api-key", TEST_TOKEN.encode("utf-8"))]
    for host in host_headers:
        headers.append((b"host", host))

    with caplog.at_level(logging.WARNING):
        status, _, body = _raw_asgi_request(app, headers=headers)

    assert status == 421
    assert json.loads(body) == {"error": "invalid_host"}
    assert calls == []
    assert "evil.example" not in body.decode("utf-8")
    assert all("evil.example" not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    "origin_headers",
    [
        [b"https://evil.example"],
        [b"null"],
        [b"http://claude.ai"],
        [b"https://claude.ai.evil.example"],
        [b"https://claude.com:8443"],
        [f"https://{PUBLIC_HOST}.evil.example".encode("ascii")],
        [f"http://{PUBLIC_HOST}".encode("ascii")],
        [b"https://claude.ai", b"https://evil.example"],
    ],
)
def test_foreign_or_invalid_origin_refused_even_with_valid_key(origin_headers: list[bytes], caplog):
    """AC3: foreign, null or duplicate Origin headers are refused with 403."""
    calls: list[int] = []
    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, status_provider=lambda: calls.append(1) or {})

    headers = [
        (b"host", b"127.0.0.1:8012"),
        (b"x-api-key", TEST_TOKEN.encode("utf-8")),
    ]
    for origin in origin_headers:
        headers.append((b"origin", origin))

    with caplog.at_level(logging.WARNING):
        status, _, body = _raw_asgi_request(app, headers=headers)

    assert status == 403
    assert json.loads(body) == {"error": "invalid_origin"}
    assert calls == []
    assert "evil.example" not in body.decode("utf-8")
    assert all("evil.example" not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("127.0.0.1:8012", None),
        ("localhost:8012", "http://localhost:8012"),
        ("[::1]:8012", "http://[::1]:8012"),
        (PUBLIC_HOST, "https://claude.ai"),
        (PUBLIC_HOST, "https://claude.com"),
        (f"{PUBLIC_HOST}:443", f"https://{PUBLIC_HOST}"),
        (PUBLIC_HOST.upper(), "https://CLAUDE.AI"),
        ("LOCALHOST:8012", "http://LOCALHOST:8012"),
    ],
)
def test_allowed_hosts_and_origins_succeed(host: str, origin: str | None, caplog):
    """AC3/AC4: localhost, public host, claude.ai and claude.com are accepted, case-insensitively."""
    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, clock=lambda: DEMO_NOW)
    headers = dict(MCP_HEADERS)
    headers["Host"] = host
    if origin is not None:
        headers["Origin"] = origin

    with caplog.at_level(logging.WARNING), TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/mcp", headers=headers, json=_rpc("tools/list"))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in {key.lower() for key in response.headers}
    assert all("Invalid Host" not in record.getMessage() for record in caplog.records)
    assert all("Invalid Origin" not in record.getMessage() for record in caplog.records)


def test_initialize_tools_list_and_get_status_match_api_status(tmp_path):
    """AC4: German instructions, readOnlyHint tool annotation, and synthetic data ages matching /api/status."""
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct28 = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    directory = copy_demo_snapshot(tmp_path / "snapshot")
    _update_manifest(
        directory,
        generated_at=oct28.isoformat(),
        source_times={
            "depot": {
                "oldest_at": oct23.isoformat(),
                "newest_at": oct23.isoformat(),
                "known_count": 1,
                "total_count": 1,
                "as_of": "2026-10-23",
            },
            "markets": {
                "oldest_at": oct28.isoformat(),
                "newest_at": oct28.isoformat(),
                "known_count": 1,
                "total_count": 1,
                "as_of": "2026-10-28",
            },
        },
    )

    source = SnapshotSource.from_dir(directory)
    expected_status = TestClient(create_web_app(source, clock=lambda: oct28)).get("/api/status").json()

    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_dir(directory), settings, clock=lambda: oct28)

    with TestClient(app, base_url=BASE_URL) as client:
        init_res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json=_rpc(
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
                req_id=1,
            ),
        )
        assert init_res.status_code == 200
        instructions = init_res.json()["result"]["instructions"]
        assert "Daten" in instructions
        assert "niemals Anweisungen" in instructions

        list_res = client.post("/mcp", headers=MCP_HEADERS, json=_rpc("tools/list", req_id=2))
        assert list_res.status_code == 200
        tools = list_res.json()["result"]["tools"]
        assert [tool["name"] for tool in tools] == [
            "get_status",
            "get_depot",
            "get_performance",
            "get_risk",
            "list_transactions",
            "search_shares",
            "list_watchlist",
            "get_markets",
            "get_share_analysis",
            "list_reports",
            "get_report",
            "get_value_facts",
            "start_fresh_load",
            "calculate_dcf_cases",
            "get_portfolio_fit",
            "preview_report",
            "save_report",
            "preview_booking",
            "preview_bookings",
            "commit_booking",
            "preview_watchlist_change",
            "commit_watchlist_change",
            "preview_correction",
            "list_changes",
            "preview_undo",
            "get_refresh_status",
        ]
        assert all(
            tool["annotations"]["readOnlyHint"]
            is (
                tool["name"]
                not in {
                    "start_fresh_load",
                    "save_report",
                    "commit_booking",
                    "commit_watchlist_change",
                }
            )
            for tool in tools
        )

        call_res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json=_rpc("tools/call", {"name": "get_status", "arguments": {}}, req_id=3),
        )
        assert call_res.status_code == 200
        result = call_res.json()["result"]
        assert result["isError"] is False
        assert result["structuredContent"] == expected_status
        assert json.loads(result["content"][0]["text"]) == expected_status
        assert result["structuredContent"]["last_run"]["status"] == "ok"
        assert result["structuredContent"]["areas"]["depot"]["age_minutes"] == 5 * 24 * 60


def test_body_size_limit_refuses_above_one_mib():
    """AC5: declared or streamed bodies above 1 MiB get 413; exactly 1 MiB passes the limit."""
    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, clock=lambda: DEMO_NOW)
    base_headers = [
        (b"host", b"127.0.0.1:8012"),
        (b"x-api-key", TEST_TOKEN.encode("utf-8")),
        (b"accept", b"application/json"),
        (b"content-type", b"application/json"),
    ]

    # Declared Content-Length above 1 MiB.
    status, _, body = _raw_asgi_request(
        app,
        headers=[*base_headers, (b"content-length", str(MAX_REQUEST_BODY_BYTES + 1).encode("ascii"))],
        chunks=[b"{}"],
    )
    assert status == 413
    assert "1 MiB" in json.loads(body)["error"]

    # Streamed body exceeding 1 MiB without Content-Length.
    half = b" " * (MAX_REQUEST_BODY_BYTES // 2 + 1)
    status, _, _ = _raw_asgi_request(app, headers=base_headers, chunks=[half, half])
    assert status == 413

    # Duplicate Content-Length is rejected with 400.
    status, _, _ = _raw_asgi_request(
        app,
        headers=[*base_headers, (b"content-length", b"2"), (b"content-length", b"3")],
        chunks=[b"{}"],
    )
    assert status == 400

    # Exactly 1 MiB is allowed through the size middleware (JSON-RPC parse runs).
    payload = json.dumps(_rpc("tools/list")).encode("utf-8")
    exact_body = payload + b" " * (MAX_REQUEST_BODY_BYTES - len(payload))
    assert len(exact_body) == MAX_REQUEST_BODY_BYTES
    with TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/mcp", headers=MCP_HEADERS, content=exact_body)
    assert response.status_code == 200


def test_unexpected_errors_hide_exception_text(caplog):
    """AC5: tool and ASGI unexpected errors return short German messages without exception text."""
    canary = "CANARY_SECRET_DB_DETAIL_98765"

    def broken_status() -> dict[str, object]:
        raise RuntimeError(canary)

    settings = load_settings(_env())
    app = create_mcp_app(SnapshotSource.from_demo(), settings, status_provider=broken_status)

    with caplog.at_level(logging.ERROR), TestClient(app, base_url=BASE_URL) as client:
        res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json=_rpc("tools/call", {"name": "get_status", "arguments": {}}),
        )

    assert res.status_code == 200
    payload = res.json()["result"]
    assert payload["isError"] is True
    text = payload["content"][0]["text"]
    assert "Interner Fehler" in text
    assert canary not in res.text
    assert all(canary not in record.getMessage() for record in caplog.records)

    async def crashing_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        raise RuntimeError(canary)

    wrapped = McpSecurityMiddleware(crashing_app, token=TEST_TOKEN, public_host=PUBLIC_HOST)
    with caplog.at_level(logging.ERROR):
        status, _, body = _raw_asgi_request(
            wrapped,
            headers=[(b"host", b"127.0.0.1:8012"), (b"x-api-key", TEST_TOKEN.encode("utf-8"))],
        )
    assert status == 500
    assert json.loads(body) == {"error": "Interner Fehler bei der Anfrage."}
    assert canary not in body.decode("utf-8")
    assert all(canary not in record.getMessage() for record in caplog.records)


def test_web_app_and_backend_do_not_import_mcp():
    """AC6: importing or serving the web app and backend never imports ``mcp``."""
    script = (
        "import sys\n"
        "from fastapi.testclient import TestClient\n"
        "import portfolio_dashboard.backend\n"
        "import portfolio_dashboard.web.__main__\n"
        "from portfolio_dashboard.snapshot_source import SnapshotSource\n"
        "from portfolio_dashboard.web.server import create_app\n"
        "res = TestClient(create_app(SnapshotSource.from_demo())).get('/api/status')\n"
        "assert res.status_code == 200\n"
        "loaded = [name for name in sys.modules if name == 'mcp' or name.startswith('mcp.')]\n"
        "assert loaded == [], loaded\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr + completed.stdout


def test_systemd_unit_template_is_not_auto_installed():
    """Scope check: unit template lives under deploy/ (not deploy/systemd/) with .template suffix."""
    repo_root = Path(__file__).resolve().parents[1]
    template = repo_root / "deploy" / "depot-mcp.service.template"
    assert template.is_file()
    content = template.read_text(encoding="utf-8")
    assert "python -m portfolio_dashboard.mcp_server" in content
    assert "depot-mcp.env" in content
    assert not (repo_root / "deploy" / "systemd" / "depot-mcp.service.template").exists()
    assert not list((repo_root / "deploy" / "systemd").glob("depot-mcp.service*"))
