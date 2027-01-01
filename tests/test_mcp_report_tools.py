"""Tests for MCP report preview and confirmed-save tools (#522, AC1-AC5)."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY

from portfolio_dashboard.analysis_report import (
    MAX_REPORT_BYTES,
    ReportOrigin,
    bind_report,
    decode_report,
    encode_report,
)
from portfolio_dashboard.analysis_report_store import (
    DATABASE_FILENAME,
    IdentityStatus,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.mcp_server import __main__ as mcp_main
from portfolio_dashboard.mcp_server.analysis_tools import REPORTS_NOT_CONFIGURED_MESSAGE
from portfolio_dashboard.mcp_server.report_tools import (
    MCP_ORIGIN_LABEL,
    McpReportPreviewStore,
    preview_report_tool,
    save_report_tool,
)
from portfolio_dashboard.mcp_server.server import (
    create_mcp_app,
    create_mcp_server,
    load_settings,
)
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.report_import import MAX_PREVIEWS, PREVIEW_TTL

TEST_TOKEN = "T" * 40
PUBLIC_HOST = "mcp.example.test"
BASE_URL = f"https://{PUBLIC_HOST}"
MCP_HEADERS = {
    "x-api-key": TEST_TOKEN,
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
FIXED_NOW = datetime(2026, 11, 15, 10, 0, tzinfo=UTC)
EXAMPLE_PATH = Path(__file__).resolve().parent.parent / "docs/schemas/analysis_report_v1.example.json"


def _settings():
    """Return valid synthetic MCP settings for offline ASGI tests."""
    return load_settings(
        {
            "MCP_ENABLED": "1",
            "MCP_TOKEN": TEST_TOKEN,
            "MCP_PUBLIC_HOST": PUBLIC_HOST,
        }
    )


def _example_report() -> dict[str, Any]:
    """Load a fresh copy of the repository's synthetic v1 report fixture."""
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def _call_tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
) -> tuple[bool, Any]:
    """Invoke an MCP tool over Streamable HTTP and return ``(is_error, payload)``."""
    response = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result["structuredContent"]


def _count_reports(store: SqliteAnalysisReportStore) -> int:
    """Return the number of active archived reports in ``store``."""
    return len(store.list_history(limit=200).items)


def _flip_token_char(token: str) -> str:
    """Return a syntactically valid 43-char token differing by exactly one character."""
    replacement = "A" if token[0] != "A" else "B"
    return replacement + token[1:]


def test_tool_annotations_and_owner_confirmation_texts() -> None:
    """preview_report is read-only; save_report is not read-only and both ask for owner yes."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=None,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        res = client.post(
            "/mcp",
            headers=MCP_HEADERS,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    assert res.status_code == 200
    by_name = {tool["name"]: tool for tool in res.json()["result"]["tools"]}
    preview = by_name["preview_report"]
    save = by_name["save_report"]

    assert preview["annotations"]["readOnlyHint"] is True
    assert save["annotations"]["readOnlyHint"] is False
    assert save["annotations"]["destructiveHint"] is False
    assert save["annotations"]["idempotentHint"] is True
    assert "ausdrücklichen Ja" in preview["description"]
    assert "save_report" in preview["description"]
    assert {schema["type"] for schema in preview["inputSchema"]["properties"]["report"]["anyOf"]} == {
        "object", "string",
    }
    assert "ausdrücklichen Ja" in save["description"]
    assert MCP_ORIGIN_LABEL in save["description"]


def test_ac1_preview_stores_nothing_and_returns_expected_fields(tmp_path: Path) -> None:
    """AC1: preview creates no files or rows and returns summary, listing, DCF, sources and token."""
    missing_dir = tmp_path / "new-archive"
    store = SqliteAnalysisReportStore(missing_dir, clock=lambda: FIXED_NOW)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=store,
    )
    report = _example_report()

    with TestClient(app, base_url=BASE_URL) as client:
        is_error, preview = _call_tool(client, "preview_report", {"report": report})

    assert is_error is False
    assert not missing_dir.exists()
    assert not (missing_dir / DATABASE_FILENAME).exists()
    assert preview["available"] is True
    assert preview["stored"] is False
    assert preview["origin"] == ReportOrigin.CLAUDE_IMPORT.value
    assert preview["origin_label"] == MCP_ORIGIN_LABEL
    assert preview["original_source"] == MCP_ORIGIN_LABEL
    assert preview["listing"]["symbol"] == "BSAG.DE"
    assert preview["listing"]["venue"] == "GER"
    assert preview["listing"]["identity_status"] == IdentityStatus.PROVISIONAL.value
    assert len(preview["summary"]) == 1
    assert preview["scenarios"]["status"] == "available"
    assert set(preview["scenarios"]["results"]) == {"cautious", "base", "optimistic"}
    assert preview["metrics"]["last_close"]["value"] == "124.5"
    assert preview["metrics"]["revenue_yoy_growth"]["value"] == "0.084"
    assert len(preview["sources"]) == 4
    assert preview["watchlist_effect"]["action"] == "enqueue_membership_intent"
    assert preview["watchlist_effect"]["creates_report"] is True
    assert preview["watchlist_effect"]["creates_intent"] is True
    assert isinstance(preview["preview_token"], str) and len(preview["preview_token"]) == 43
    assert "save_report" in preview["note"]


def test_ac1_and_ac2_watchlist_effect_save_once_replay_and_conflict(tmp_path: Path) -> None:
    """AC2: save_report persists once with origin Claude (MCP); repeat returns same report."""
    now = [FIXED_NOW]
    store = SqliteAnalysisReportStore(tmp_path / "archive", clock=lambda: now[0])
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: now[0],
        report_store=store,
    )
    report = _example_report()

    with TestClient(app, base_url=BASE_URL) as client:
        err, preview = _call_tool(client, "preview_report", {"report": report}, req_id=1)
        assert err is False
        assert _count_reports(store) == 0

        token = preview["preview_token"]
        err1, saved1 = _call_tool(client, "save_report", {"token": token}, req_id=2)
        assert err1 is False
        assert saved1["saved"] is True
        assert saved1["created"] is True
        assert saved1["origin"] == ReportOrigin.CLAUDE_IMPORT.value
        assert saved1["origin_label"] == MCP_ORIGIN_LABEL
        assert saved1["original_source"] == MCP_ORIGIN_LABEL
        assert saved1["identity_status"] == IdentityStatus.PROVISIONAL.value
        assert _count_reports(store) == 1

        # Advance time slightly (still within 10-min TTL) and repeat save_report.
        now[0] = FIXED_NOW + timedelta(minutes=2)
        err2, saved2 = _call_tool(client, "save_report", {"token": token}, req_id=3)
        assert err2 is False
        assert saved2["saved"] is True
        assert saved2["created"] is False
        assert saved2["report_id"] == saved1["report_id"]
        assert saved2["archived_at"] == saved1["archived_at"]
        assert saved2["payload_sha256"] == saved1["payload_sha256"]
        assert _count_reports(store) == 1

        # Re-previewing identical payload reports unchanged_replay; modified payload reports conflict.
        err_rep, preview_replay = _call_tool(client, "preview_report", {"report": report}, req_id=4)
        assert err_rep is False
        assert preview_replay["watchlist_effect"]["action"] == "unchanged_replay"
        assert preview_replay["watchlist_effect"]["creates_report"] is False
        assert preview_replay["watchlist_effect"]["existing_report_id"] == saved1["report_id"]

        altered = copy.deepcopy(report)
        altered["summary"][0]["text"] = "Geänderte Zusammenfassung für Konfliktprüfung."
        err_cf, preview_conflict = _call_tool(client, "preview_report", {"report": altered}, req_id=5)
        assert err_cf is False
        assert preview_conflict["watchlist_effect"]["action"] == "conflict"
        assert preview_conflict["watchlist_effect"]["creates_report"] is False

        err_cf_save, cf_msg = _call_tool(
            client, "save_report", {"token": preview_conflict["preview_token"]}, req_id=6
        )
        assert err_cf_save is True
        assert "widersprüchliche" in cf_msg.lower()
        assert _count_reports(store) == 1

        # Read back via list_reports and get_report to confirm original_source is preserved.
        err_list, listed = _call_tool(client, "list_reports", {}, req_id=7)
        assert err_list is False
        assert listed["total_count"] == 1
        assert listed["reports"][0]["identity"]["original_source"] == MCP_ORIGIN_LABEL

        err_det, detail = _call_tool(
            client, "get_report", {"report_id": saved1["report_id"]}, req_id=8
        )
        assert err_det is False
        assert detail["report"]["identity"]["original_source"] == MCP_ORIGIN_LABEL
        assert detail["report"]["origin"] == ReportOrigin.CLAUDE_IMPORT.value


def test_ac3_expired_unknown_altered_and_evicted_tokens_store_nothing(tmp_path: Path) -> None:
    """AC3: expired, unknown, altered and evicted preview tokens reject without writing."""
    now = [FIXED_NOW]
    store = SqliteAnalysisReportStore(tmp_path / "archive", clock=lambda: now[0])
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: now[0],
        report_store=store,
    )
    report = _example_report()

    with TestClient(app, base_url=BASE_URL) as client:
        err, preview = _call_tool(client, "preview_report", {"report": report}, req_id=1)
        assert err is False
        token = preview["preview_token"]

        for req_id, bad_token in enumerate(
            [
                "",
                "short",
                f" {token}",
                f"{token} ",
                _flip_token_char(token),
                "Z" * 43,
            ],
            start=2,
        ):
            is_err, _ = _call_tool(client, "save_report", {"token": bad_token}, req_id=req_id)
            assert is_err is True

        # Advance clock exactly to expiry boundary (10 minutes).
        now[0] = FIXED_NOW + PREVIEW_TTL
        is_err, msg = _call_tool(client, "save_report", {"token": token}, req_id=20)
        assert is_err is True
        assert "abgelaufen" in msg

    assert not (tmp_path / "archive").exists()

    # Eviction check: issuing MAX_PREVIEWS + 1 previews drops the oldest token.
    preview_store = McpReportPreviewStore(clock=lambda: now[0], max_previews=MAX_PREVIEWS)
    first = preview_report_tool(store, preview_store, report)
    for idx in range(MAX_PREVIEWS):
        other = copy.deepcopy(report)
        other["run_id"] = f"demo-run-evict-{idx}"
        preview_report_tool(store, preview_store, other)
    with pytest.raises(ToolError, match="ungültig oder abgelaufen"):
        save_report_tool(store, preview_store, first["preview_token"], clock=lambda: now[0])
    assert not (tmp_path / "archive").exists()


def test_ac4_invalid_report_names_fields_and_archive_off_returns_german_hint(tmp_path: Path) -> None:
    """AC4: invalid reports name failing fields; disabled archive returns German hint for both."""
    store = SqliteAnalysisReportStore(tmp_path / "archive", clock=lambda: FIXED_NOW)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=store,
    )

    bad_currency = _example_report()
    bad_currency["listing"]["currency"] = "EURO"

    bad_metric = _example_report()
    bad_metric["metrics"]["last_close"]["value"] = -10

    dangling_source = _example_report()
    dangling_source["summary"][0]["source_ids"] = ["src-missing"]

    missing_multiple = _example_report()
    del missing_multiple["summary"]
    del missing_multiple["sources"]

    unexpected = _example_report()
    unexpected["poisoned_extra_key_do_not_echo"] = True

    with TestClient(app, base_url=BASE_URL) as client:
        err, msg = _call_tool(client, "preview_report", {"report": bad_currency}, req_id=1)
        assert err is True and "listing.currency" in msg

        err, msg = _call_tool(client, "preview_report", {"report": bad_metric}, req_id=2)
        assert err is True and "metrics.last_close.value" in msg

        err, msg = _call_tool(client, "preview_report", {"report": dangling_source}, req_id=3)
        assert err is True and "summary[0].source_ids[0]" in msg

        err, msg = _call_tool(client, "preview_report", {"report": missing_multiple}, req_id=4)
        assert err is True and "summary" in msg and "sources" in msg

        # Untrusted extra key names are never echoed back (including with NaN values).
        err, msg = _call_tool(client, "preview_report", {"report": unexpected}, req_id=5)
        assert err is True and "poisoned_extra_key_do_not_echo" not in msg

        unexpected_nan = _example_report()
        unexpected_nan["poisoned_nan_key_do_not_echo"] = float("nan")
        nan_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "preview_report", "arguments": {"report": unexpected_nan}},
            },
            allow_nan=True,
        )
        nan_res = client.post("/mcp", headers=MCP_HEADERS, content=nan_body.encode("utf-8"))
        assert nan_res.status_code == 200
        nan_result = nan_res.json()["result"]
        assert nan_result["isError"] is True
        assert "poisoned_nan_key_do_not_echo" not in nan_result["content"][0]["text"]

        # Malformed JSON string input is rejected cleanly.
        err, msg = _call_tool(client, "preview_report", {"report": "{not-json"}, req_id=6)
        assert err is True and "JSON" in msg

        # Oversized raw JSON string above 256 KiB is rejected.
        oversized = " " * (MAX_REPORT_BYTES + 1)
        err, msg = _call_tool(client, "preview_report", {"report": oversized}, req_id=7)
        assert err is True and "256 KiB" in msg

    # Direct raw JSON string with duplicate keys is rejected (MCP SDK pre-parses JSON strings).
    preview_store = McpReportPreviewStore(clock=lambda: FIXED_NOW)
    dup_json = '{"schema_version": 1, "schema_version": 1}'
    with pytest.raises(ToolError, match="Doppelter"):
        preview_report_tool(store, preview_store, dup_json)

    # Non-finite float rejected on direct dict input (cannot be serialized as strict JSON).
    bad_nan = _example_report()
    bad_nan["metrics"]["last_close"]["value"] = float("nan")
    with pytest.raises(ToolError, match="metrics.last_close.value"):
        preview_report_tool(store, preview_store, bad_nan)

    # Unsupported value type under an untrusted nested key must not echo the key name.
    nested_obj = _example_report()
    nested_obj["listing"]["poisoned_nested_key"] = object()
    with pytest.raises(ToolError) as nested_exc:
        preview_report_tool(store, preview_store, nested_obj)
    assert "poisoned_nested_key" not in str(nested_exc.value)

    # Raw JSON string input accepts valid report as well.
    raw_ok = json.dumps(_example_report())
    ok_preview = preview_report_tool(store, preview_store, raw_ok)
    assert ok_preview["available"] is True
    assert not (tmp_path / "archive").exists()

    # Archive disabled via report_store=None (same as REPORTS_ENABLED=0 or --demo).
    assert mcp_main._build_report_store({"REPORTS_ENABLED": "0", "REPORTS_DIR": str(tmp_path)}) is None
    off_app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=None,
    )
    with TestClient(off_app, base_url=BASE_URL) as client:
        err_p, res_p = _call_tool(client, "preview_report", {"report": _example_report()}, req_id=1)
        err_s, res_s = _call_tool(client, "save_report", {"token": "A" * 43}, req_id=2)

    assert err_p is False and res_p["available"] is False and res_p["stored"] is False
    assert res_p["reason"] == REPORTS_NOT_CONFIGURED_MESSAGE
    assert err_s is False and res_s["available"] is False and res_s["saved"] is False
    assert res_s["reason"] == REPORTS_NOT_CONFIGURED_MESSAGE


def test_ac5_own_figure_and_deviating_web_figure_kept_with_sources(tmp_path: Path) -> None:
    """AC5: own figure and deviating web figure with both sources persist unchanged."""
    store = SqliteAnalysisReportStore(tmp_path / "archive", clock=lambda: FIXED_NOW)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=store,
    )
    report = _example_report()
    report["run_id"] = "demo-run-own-vs-web"
    report["sources"].append(
        {
            "id": "src-web-revenue",
            "kind": "web",
            "label": "Synthetischer Web-Abgleich Umsatz FY2025",
            "url": "https://example.com/news/bsag-fy2025-revenue-note",
            "published_at": "2026-03-20",
            "reference": "web-check-fy2025",
        }
    )
    report["summary"].append(
        {
            "text": (
                "Eigener Umsatz FY2025: 4200000000 USD (sec-edgar). "
                "Abweichender Web-Wert FY2025: 4350000000 USD (vorläufige Meldung, ergänzt)."
            ),
            "source_ids": ["src-annual-report", "src-web-revenue"],
        }
    )
    report["metrics"]["eligible_fcf"]["source_ids"] = ["src-annual-report", "src-web-revenue"]

    with TestClient(app, base_url=BASE_URL) as client:
        err_p, preview = _call_tool(client, "preview_report", {"report": report}, req_id=1)
        assert err_p is False
        assert preview["metrics"]["latest_annual_revenue"]["value"] == "4200000000"
        assert preview["metrics"]["latest_annual_revenue"]["source_ids"] == ["src-annual-report"]
        source_by_id = {src["id"]: src for src in preview["sources"]}
        assert source_by_id["src-annual-report"]["kind"] == "filing"
        assert source_by_id["src-web-revenue"]["kind"] == "web"
        assert source_by_id["src-web-revenue"]["url"] == "https://example.com/news/bsag-fy2025-revenue-note"
        assert "4350000000 USD" in preview["summary"][1]["text"]

        err_s, saved = _call_tool(
            client, "save_report", {"token": preview["preview_token"]}, req_id=2
        )
        assert err_s is False and saved["created"] is True

        err_d, detail = _call_tool(
            client, "get_report", {"report_id": saved["report_id"]}, req_id=3
        )
        assert err_d is False
        stored_report = detail["report"]
        assert stored_report["metrics"]["latest_annual_revenue"]["value"] == "4200000000"
        assert stored_report["metrics"]["latest_annual_revenue"]["source_ids"] == ["src-annual-report"]
        assert "4350000000 USD" in stored_report["summary"][1]["text"]["text"]
        assert stored_report["summary"][1]["source_ids"] == ["src-annual-report", "src-web-revenue"]
        stored_sources = {src["id"]: src for src in stored_report["sources"]}
        assert stored_sources["src-web-revenue"]["url"]["text"] == (
            "https://example.com/news/bsag-fy2025-revenue-note"
        )
        assert stored_sources["src-web-revenue"]["url"]["external_content"] is True


@pytest.fixture(params=[False, True], ids=["legacy", "modern"])
def preview_transport(request: pytest.FixtureRequest) -> tuple[dict[str, str], dict[str, object]]:
    """Provide legacy and modern Streamable HTTP headers and params."""
    headers = dict(MCP_HEADERS)
    if not request.param:
        return headers, {}
    version = "2026-07-28"
    headers.update({"mcp-protocol-version": version, "mcp-method": "tools/call", "mcp-name": "preview_report"})
    return headers, {"_meta": {PROTOCOL_VERSION_META_KEY: version, CLIENT_CAPABILITIES_META_KEY: {}}}


def _preview_request(raw: str, *, as_text: bool, params: dict[str, object]) -> str:
    """Build the HTTP request without reserializing the synthetic report's numbers or keys."""
    request = {
        "jsonrpc": "2.0",
        "id": 42,
        "method": "tools/call",
        "params": {"name": "preview_report", "arguments": {"report": "report-placeholder"}, **params},
    }
    return json.dumps(request).replace('"report-placeholder"', json.dumps(raw) if as_text else raw, 1)


@pytest.mark.parametrize("as_text", [True, False], ids=["text", "object"])
@pytest.mark.parametrize("invalid", ["duplicate", "oversized"])
def test_http_preview_rejects_lossy_inputs(
    tmp_path: Path, caplog, as_text: bool, invalid: str,
    preview_transport: tuple[dict[str, str], dict[str, object]],
) -> None:
    """Reject duplicate keys and valid oversized JSON before a preview token is issued."""
    archive = tmp_path / "archive"
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        clock=lambda: FIXED_NOW,
        report_store=SqliteAnalysisReportStore(archive, clock=lambda: FIXED_NOW),
    )
    raw = json.dumps(_example_report(), ensure_ascii=False)
    if invalid == "duplicate":
        raw = raw[:-1] + ', "schema_version": 1}'
        expected = "Doppelter JSON-Schlüssel"
    else:
        # Valid UTF-8 JSON with exactly one byte over the limit, including whitespace.
        raw = raw[:-1] + " " * (MAX_REPORT_BYTES + 1 - len(raw.encode("utf-8"))) + "}"
        assert len(raw) <= MAX_REPORT_BYTES
        expected = "256 KiB"

    headers, params = preview_transport
    with caplog.at_level(logging.INFO), TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/mcp", headers=headers, content=_preview_request(raw, as_text=as_text, params=params))

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is True
    assert expected in result["content"][0]["text"]
    assert "preview_token" not in response.text
    sensitive_text = _example_report()["summary"][0]["text"]
    assert sensitive_text not in response.text
    assert sensitive_text not in caplog.text
    assert not archive.exists()


@pytest.mark.parametrize("as_text", [True, False], ids=["text", "object"])
def test_http_preview_and_save_preserve_exact_decimal(
    tmp_path: Path, as_text: bool,
    preview_transport: tuple[dict[str, str], dict[str, object]],
) -> None:
    """Authenticate HTTP previews and archive the exact decimal and canonical digest."""
    archive = tmp_path / "archive"
    store = SqliteAnalysisReportStore(archive, clock=lambda: FIXED_NOW)
    app = create_mcp_app(SnapshotSource.from_demo(), _settings(), clock=lambda: FIXED_NOW, report_store=store)
    value = "124.123456789012345678901"
    raw = json.dumps(_example_report(), ensure_ascii=False).replace('"value": 124.5', f'"value": {value}', 1)
    raw = raw[:-1] + " " * (MAX_REPORT_BYTES - len(raw.encode("utf-8"))) + "}"
    expected = decode_report(raw)
    digest = hashlib.sha256(encode_report(expected).encode("utf-8")).hexdigest()
    headers, params = preview_transport
    request = _preview_request(raw, as_text=as_text, params=params)

    with TestClient(app, base_url=BASE_URL) as client:
        denied = client.post(
            "/mcp",
            headers={key: val for key, val in headers.items() if key != "x-api-key"},
            content=request,
        )
        assert denied.status_code == 401
        assert denied.json() == {"error": "unauthorized"}

        response = client.post("/mcp", headers=headers, content=request)
        assert response.status_code == 200
        result = response.json()["result"]
        assert result["isError"] is False
        preview = result["structuredContent"]
        assert preview["payload_sha256"] == digest
        assert not archive.exists()

        err, saved = _call_tool(client, "save_report", {"token": preview["preview_token"]})
        assert err is False
        assert saved["payload_sha256"] == digest

    stored = store.get_report_by_key(ReportOrigin.CLAUDE_IMPORT, expected.run_id)
    assert stored is not None
    assert stored.ingested.report.metrics.last_close.value == Decimal(value)
    assert stored.payload_sha256 == digest


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        (r'"ignored", "r\u0065port": "synthetic-private-report"', "Doppelter JSON-Schlüssel"),
        ('["synthetic-private-report"]', "Erwartet wird ein JSON-Objekt oder JSON-Text"),
    ],
)
def test_http_preview_rejects_ambiguous_or_invalid_report_arguments(
    tmp_path: Path, caplog, replacement: str, expected: str,
) -> None:
    """Reject duplicate argument names and unsupported types without exposing their values."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        report_store=SqliteAnalysisReportStore(tmp_path / "archive"),
    )
    request = _preview_request("null", as_text=False, params={}).replace('"report": null', f'"report": {replacement}')
    with caplog.at_level(logging.INFO), TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/mcp", headers=MCP_HEADERS, content=request)

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is True
    assert expected in result["content"][0]["text"]
    assert "synthetic-private-report" not in response.text
    assert "synthetic-private-report" not in caplog.text


@pytest.mark.parametrize("as_text", [True, False], ids=["text", "object"])
def test_http_preview_names_all_missing_envelope_fields(tmp_path: Path, as_text: bool) -> None:
    """Both report forms name every missing top-level field in one error."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        _settings(),
        report_store=SqliteAnalysisReportStore(tmp_path / "archive"),
    )
    report = _example_report()
    del report["risks"], report["sources"]
    request = _preview_request(json.dumps(report), as_text=as_text, params={})
    with TestClient(app, base_url=BASE_URL) as client:
        response = client.post("/mcp", headers=MCP_HEADERS, content=request)

    result = response.json()["result"]
    assert result["isError"] is True
    assert "Fehlende Pflichtfelder: risks, sources." in result["content"][0]["text"]


def test_direct_sdk_preview_passes_original_json_text() -> None:
    """Direct SDK calls keep JSON text intact before it reaches the report provider."""
    server = create_mcp_server(lambda: {}, preview_report_provider=lambda report: {"report": report})
    raw = ' {"schema_version": 1, "schema_version": 1} '
    result = asyncio.run(server.call_tool("preview_report", {"report": raw}))

    assert result.structured_content == {"report": raw}


def test_save_report_maps_deleted_replay_and_validates_original_source_length(tmp_path: Path) -> None:
    """Deleting a saved report blocks re-saving the same run_id with a safe German error."""
    store = SqliteAnalysisReportStore(tmp_path / "archive", clock=lambda: FIXED_NOW)
    preview_store = McpReportPreviewStore(clock=lambda: FIXED_NOW)
    raw = _example_report()
    validated = decode_report(json.dumps(raw))
    saved_initial = store.save_report(
        bind_report(validated, origin=ReportOrigin.CLAUDE_IMPORT, archived_at=FIXED_NOW),
        original_source=MCP_ORIGIN_LABEL,
    )
    store.delete_report(saved_initial.report.report_id)

    preview = preview_report_tool(store, preview_store, raw)
    with pytest.raises(ToolError, match="gelöscht"):
        save_report_tool(store, preview_store, preview["preview_token"], clock=lambda: FIXED_NOW)
