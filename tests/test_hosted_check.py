"""Verify the hosted check against a credential-free synthetic HTTPS transport."""

import ssl
from contextlib import closing
from datetime import datetime
from email.message import Message
from unittest.mock import MagicMock, Mock

import pytest

from portfolio_dashboard.backend import alerts, store
from portfolio_dashboard.web import hosted_check

_ORIGIN = "https://synthetic-host.example.test"


def _reply(status=401, body=b"", **headers):
    """Build a fake HTTP reply with case-insensitive headers."""
    response = MagicMock(status=status, headers=Message())
    for name, value in ({"Cache-Control": "private, no-store"} | headers).items():
        response.headers[name] = value
    response.read.return_value = body
    response.__enter__.return_value = response
    return response


@pytest.fixture
def transport(monkeypatch):
    """Provide valid anonymous responses and allow individual paths or TLS to fail."""
    replies = {
        "/health": _reply(200, b"ok"),
        "/": _reply(200, b'<form id="auth-form">', **{"Content-Type": "text/html; charset=utf-8"}),
        "/dashboard": _reply(303, Location="/"),
    }
    requests = []

    def connect(authority, *, timeout, context):
        """Record each outbound request, enforce TLS, and return the configured response."""
        assert authority == "synthetic-host.example.test"
        assert timeout == 5
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        connection = Mock()
        connection.connect.side_effect = replies.get("connect")

        def request(method, path, **kwargs):
            """Accept only unauthenticated GETs and expose service failures at connection time."""
            assert method == "GET" and kwargs == {}
            requests.append(path)
            reply = replies.get(path, _reply())
            connection.getresponse.side_effect = [reply]

        connection.request.side_effect = request
        return connection

    monkeypatch.setattr(hosted_check, "HTTPSConnection", connect)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    return replies, requests


def _codes(capsys):
    """Collect only the stable codes and check that diagnostics omit the target."""
    output = capsys.readouterr()
    assert _ORIGIN not in output.out + output.err
    return [line.split()[0] for line in (output.out + output.err).splitlines()]


def test_healthy_host(transport, capsys):
    """AC1: healthy TLS, login, health, anonymous denials and cache headers return zero."""
    _, requests = transport
    assert hosted_check.main([_ORIGIN + "/"]) == 0
    assert _codes(capsys) == ["OK"]
    assert {"/health", "/", "/dashboard", "/api/depot", "/api/watchlist", "/api/handbook"} <= set(requests)


@pytest.mark.parametrize(("path", "failure", "code"), [
    ("/health", ConnectionRefusedError(_ORIGIN), "UNREACHABLE"),
    ("connect", TimeoutError(_ORIGIN), "UNREACHABLE"),
    ("/health", _reply(503, **{"Cache-Control": "public"}), "UNREACHABLE"),
    ("/health", ssl.SSLCertVerificationError(1, f"certificate has expired: {_ORIGIN}"), "TLS_INVALID"),
    ("/api/depot", TimeoutError(_ORIGIN), "SLOW_RESPONSE"),
    ("/api/depot", _reply(200, b"synthetic-private-data"), "PRIVATE_OPEN"),
    ("/api/depot", _reply(**{"Cache-Control": "public, max-age=3600"}), "CACHE_POLICY"),
    ("/api/depot", _reply(ETag='"synthetic"'), "CACHE_POLICY"),
    ("/api/depot", _reply(403), "PRIVATE_STATUS"),
    ("/dashboard", _reply(303, Location="/elsewhere"), "PRIVATE_STATUS"),
    ("/health", _reply(200, b"ok!"), "HEALTH_INVALID"),
    ("/", _reply(200, b"<html></html>", **{"Content-Type": "text/html"}), "SIGN_IN_INVALID"),
])
def test_findings_have_distinct_codes(transport, capsys, path, failure, code):
    """AC1/AC6: classify synthetic failures without printing transport or response values."""
    replies, _ = transport
    replies[path] = failure
    assert hosted_check.main([_ORIGIN]) == 1
    assert _codes(capsys) == [code]
    if code == "PRIVATE_OPEN":
        failure.read.assert_not_called()


def test_private_success_outranks_other_findings(transport, capsys, monkeypatch):
    """AC1/AC2: slow completed replies are findings, with private access always reported first."""
    replies, _ = transport
    replies["/api/depot"] = replies["/api/watchlist"] = _reply(200, **{"Cache-Control": "public"})
    ticks = iter(range(0, 1000, 3))
    monkeypatch.setattr(hosted_check, "monotonic", lambda: next(ticks))
    assert hosted_check.main([_ORIGIN]) == 1
    assert _codes(capsys) == ["PRIVATE_OPEN", "CACHE_POLICY", "SLOW_RESPONSE"]


def test_private_success_is_found_after_a_tls_failure(transport, capsys):
    """AC2: one bad TLS endpoint must not hide an open private route behind another one."""
    replies, _ = transport
    replies["/health"] = ssl.SSLCertVerificationError(1, _ORIGIN)
    replies["/api/depot"] = _reply(200)
    assert hosted_check.main([_ORIGIN]) == 1
    assert _codes(capsys) == ["PRIVATE_OPEN", "TLS_INVALID"]


def test_no_redirects_or_credentials(transport, capsys, monkeypatch):
    """AC3: redirects, Set-Cookie and environment credentials do not affect outgoing requests."""
    replies, requests = transport
    replies["/health"] = _reply(200, b"ok", **{"Set-Cookie": "synthetic=cookie; Secure"})
    replies["/"] = _reply(302, Location="https://other.example.test/elsewhere")
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic:password@proxy.example.test:8080")
    assert hosted_check.main([_ORIGIN]) == 1
    assert _codes(capsys) == ["SIGN_IN_INVALID"]
    assert "/api/depot" in requests and "/elsewhere" not in requests


@pytest.mark.parametrize("args", [
    ["https://synthetic-user:synthetic-secret@synthetic-host.example.test"],
    [f"{_ORIGIN}/synthetic-secret"], [f"{_ORIGIN}?synthetic-secret"],
    ["http://synthetic-host.example.test"],
])
def test_invalid_arguments_are_sanitized(transport, capsys, args):
    """AC3/AC6: refuse invalid inputs before connecting and keep their values out of errors."""
    _, requests = transport
    assert hosted_check.main(args) == 2
    output = capsys.readouterr()
    assert output.out.startswith("INVALID_URL ")
    assert "synthetic" not in output.out + output.err
    assert requests == []


def test_extra_argument_is_sanitized(transport, capsys):
    """AC6: argparse reports a fixed diagnostic instead of printing unexpected arguments."""
    _, requests = transport
    with pytest.raises(SystemExit) as exc:
        hosted_check.main([_ORIGIN, "synthetic-secret"])
    assert exc.value.code == 2
    assert _codes(capsys) == ["INVALID_ARGUMENTS"]
    assert requests == []


def test_alerts_are_deduplicated_by_problem_and_day(transport, tmp_path, capsys, monkeypatch):
    """AC4/AC6: record successful alerts across runs and send only fixed codes to Telegram."""
    replies, _ = transport
    db_path = tmp_path / "backend.db"
    with closing(store.open_store(db_path)):
        pass
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "synthetic-chat")
    deliver = Mock(return_value=True)
    monkeypatch.setattr(alerts, "send_telegram", deliver)
    clock = Mock(now=Mock(return_value=datetime(2027, 1, 2, 23, 59)))
    monkeypatch.setattr(hosted_check, "datetime", clock)
    replies["/health"] = ConnectionRefusedError(_ORIGIN)
    assert hosted_check.main([_ORIGIN]) == hosted_check.main([_ORIGIN]) == 1
    deliver.assert_called_once_with("synthetic-token", "synthetic-chat", "Hosted-Prüfung: UNREACHABLE")
    replies["/api/depot"] = _reply(200)
    assert hosted_check.main([_ORIGIN]) == 1
    assert [call.args[2] for call in deliver.call_args_list] == [
        "Hosted-Prüfung: UNREACHABLE", "Hosted-Prüfung: PRIVATE_OPEN",
    ]
    assert _codes(capsys) == ["UNREACHABLE", "UNREACHABLE", "PRIVATE_OPEN", "UNREACHABLE"]
    clock.now.return_value = datetime(2027, 1, 3)
    assert hosted_check.main([_ORIGIN]) == 1
    assert deliver.call_count == 4
    assert clock.now.call_args.args[0].key == "Europe/Berlin"


def test_alert_store_failure_is_sanitized(transport, capsys, tmp_path, monkeypatch):
    """A missing worker DB reports a fixed warning and preserves the probe failure."""
    replies, _ = transport
    replies["/health"] = ConnectionRefusedError(_ORIGIN)
    db_path = tmp_path / "synthetic-secret.db"
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "synthetic-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "synthetic-chat")
    assert hosted_check.main([_ORIGIN]) == 1
    assert _codes(capsys) == ["UNREACHABLE", "ALERT_UNAVAILABLE"]
    assert not db_path.exists()
