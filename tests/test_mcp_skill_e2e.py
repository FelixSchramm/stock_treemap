"""Checks for the value-analysis skill, MCP guide and offline end-to-end ASGI flow (#599).

All fixtures are synthetic and strictly offline. Covers AC1 through AC4.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from test_mcp_booking_tools import _make_service as _make_booking_service
from test_mcp_dcf_tools import (
    NOW,
    PUBLIC_HOST,
    TEST_TOKEN,
    _document_with_missing_capex,
    _synthetic_bundle,
    _three_cases,
    _write_dcf_snapshot,
)
from test_mcp_value_facts import _FakeYahoo
from test_mcp_watchlist_tools import _make_service as _make_watchlist_service

import portfolio_dashboard.backend.adhoc_llm as adhoc_llm
from portfolio_dashboard.analysis_report_store import (
    DATABASE_FILENAME,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.backend.adhoc import AdhocStore
from portfolio_dashboard.config import SourceKind
from portfolio_dashboard.fundamentals import QualityStatus
from portfolio_dashboard.mcp_server.dcf_tools import MANUAL_SUPPLEMENT_LABEL
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.mcp_server.journal_db_watchlist import (
    DatabaseWatchlistChangeService,
)
from portfolio_dashboard.mcp_server.server import McpSettings, create_mcp_app
from portfolio_dashboard.mcp_server.value_facts import FreshLoadService
from portfolio_dashboard.snapshot_source import SnapshotSource

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = REPO_ROOT / "skills" / "value-analysis" / "SKILL.md"
BOOKING_SKILL_PATH = REPO_ROOT / "skills" / "portfolio-booking" / "SKILL.md"
GUIDE_PATH = REPO_ROOT / "docs" / "MCP_SERVER.md"
PI_BACKEND_PATH = REPO_ROOT / "docs" / "PI_BACKEND.md"
EXAMPLE_REPORT_PATH = REPO_ROOT / "docs" / "schemas" / "analysis_report_v1.example.json"
BASE_URL = f"https://{PUBLIC_HOST}"
MCP_HEADERS = {
    "X-API-Key": TEST_TOKEN,
    "Host": PUBLIC_HOST,
    "Origin": "https://claude.ai",
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
_TOOL_NAME_RE = re.compile(
    r"`((?:get|list|search|start|calculate|preview|save)_[a-z0-9_]+)`"
)


def _rpc(method: str, params: dict[str, Any] | None = None, req_id: int = 1) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 request envelope."""
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def _list_tools(client: TestClient) -> dict[str, dict[str, Any]]:
    """Fetch ``tools/list`` over ASGI and index definitions by tool name."""
    response = client.post("/mcp", headers=MCP_HEADERS, json=_rpc("tools/list"))
    assert response.status_code == 200
    return {tool["name"]: tool for tool in response.json()["result"]["tools"]}


def _call_tool(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
) -> tuple[bool, Any]:
    """Call an MCP tool over ``/mcp`` and return ``(is_error, payload)``."""
    response = client.post(
        "/mcp",
        headers=MCP_HEADERS,
        json=_rpc("tools/call", {"name": name, "arguments": arguments or {}}, req_id=req_id),
    )
    assert response.status_code == 200
    result = response.json()["result"]
    if result["isError"]:
        return True, result["content"][0]["text"]
    return False, result.get("structuredContent") or json.loads(result["content"][0]["text"])


def _parse_skill_tool_table(text: str) -> dict[str, list[str]]:
    """Extract ``{tool_name: [field, ...]}`` rows from the skill's tool reference table."""
    rows: dict[str, list[str]] = {}
    in_table = False
    for line in text.splitlines():
        if line.strip() == "## Werkzeuge und Felder":
            in_table = True
            continue
        if in_table and line.startswith("## "):
            break
        if not in_table or not line.startswith("| `"):
            continue
        parts = [part.strip() for part in line.strip("|").split("|")]
        assert len(parts) == 3, f"Unexpected table row: {line}"
        tool_match = re.fullmatch(r"`([a-z0-9_]+)`", parts[0])
        assert tool_match, f"Invalid tool cell: {parts[0]}"
        fields = re.findall(r"`([a-z0-9_]+)`", parts[1])
        rows[tool_match.group(1)] = fields
    return rows


def test_ac1_skill_tools_and_fields_match_tools_list(tmp_path: Path) -> None:
    """AC1: Compare the tool table against the enabled Sheet tool set."""
    booking, _, _, _ = _make_booking_service(tmp_path)
    watchlist, _, _ = _make_watchlist_service(tmp_path)
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        booking_service=booking,
        watchlist_change_service=watchlist,
    )
    with TestClient(app, base_url=BASE_URL) as client:
        tools = _list_tools(client)

    text = SKILL_PATH.read_text(encoding="utf-8")

    # Every tool-like backticked reference in the whole skill must exist in tools/list.
    mentioned_tools = set(_TOOL_NAME_RE.findall(text))
    assert mentioned_tools, "Expected tool references in skills/value-analysis/SKILL.md"
    assert mentioned_tools <= set(tools), f"Unknown tools: {sorted(mentioned_tools - set(tools))}"

    # The reference table must list every tool and only exact inputSchema.properties fields.
    table = _parse_skill_tool_table(text)
    assert set(table) == set(tools), (
        f"Tool table mismatch; missing={sorted(set(tools) - set(table))}, "
        f"extra={sorted(set(table) - set(tools))}"
    )
    for tool_name, fields in table.items():
        schema_props = set(tools[tool_name]["inputSchema"].get("properties", {}))
        assert set(fields) == schema_props, (
            f"Field mismatch for {tool_name}: skill={fields}, schema={sorted(schema_props)}"
        )

    # Nested supplement fields and DCF case keys must match calculate_dcf_cases's description.
    dcf_desc = tools["calculate_dcf_cases"]["description"]
    sup_match = re.search(
        r"Unterfelder in `supplements` bei `calculate_dcf_cases`:\s*(.+?)\n\n",
        text,
        re.DOTALL,
    )
    assert sup_match
    for field in re.findall(r"`([a-z0-9_]+)`", sup_match.group(1)):
        assert field in dcf_desc, f"Supplement field '{field}' missing from calculate_dcf_cases"

    cases_match = re.search(
        r"Fälle in `cases` bei `calculate_dcf_cases`:\s*(.+?)\n\n",
        text,
        re.DOTALL,
    )
    assert cases_match
    for case_name in re.findall(r"`([a-z0-9_]+)`", cases_match.group(1)):
        assert case_name in dcf_desc, f"Case '{case_name}' missing from calculate_dcf_cases"

    # Embedded calculate_dcf_cases JSON example must match the tool's schema contract.
    json_match = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
    assert json_match
    example_args = json.loads(json_match.group(1))
    assert set(example_args) == set(tools["calculate_dcf_cases"]["inputSchema"]["properties"])
    assert set(example_args["cases"]) == {"cautious", "base", "optimistic"}
    assert example_args["supplements"][0]["confirmed_by_owner"] is True


def test_ac2_skill_contains_synthetic_example_deviation_and_supplement() -> None:
    """AC2: Skill covers rules plus a synthetic example with >5% deviation and confirmed gap."""
    text = SKILL_PATH.read_text(encoding="utf-8")
    assert "synthetisch" in text.lower()
    assert "example.invalid" in text
    assert "+7,00 %" in text
    assert "449,40" in text
    assert "420,00" in text
    assert "can_supplement" in text
    assert "von Hand ergänzt" in text
    assert "confirmed_by_owner" in text
    assert "keine Kauf- oder Verkaufsempfehlung" in text
    assert "preview_report" in text
    assert "save_report" in text
    assert "Sicherheitsmarge" in text


def test_booking_skill_matches_mcp_tools_list(tmp_path: Path) -> None:
    """Check the booking skill tool table against enabled database MCP schemas."""
    app = create_mcp_app(
        SnapshotSource.from_demo(),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        booking_service=DatabaseBookingService(
            tmp_path / "journal.db", source=SourceKind.JOURNAL_DB, writes_enabled=True,
        ),
        watchlist_change_service=DatabaseWatchlistChangeService(tmp_path / "journal.db", allow_new=False),
    )
    with TestClient(app, base_url=BASE_URL) as client:
        tools = _list_tools(client)

    text = BOOKING_SKILL_PATH.read_text(encoding="utf-8")
    table = _parse_skill_tool_table(text)
    references = set(re.findall(r"`([a-z][a-z0-9_]*)`", text))
    tool_names = {
        name for name in references if re.match(r"(?:preview|commit|list|get)_", name)
    }
    assert tool_names == set(table)
    assert {"preview_booking", "preview_bookings", "commit_booking"} <= tool_names
    fields = set()
    for name in tool_names:
        documented = set(table[name])
        assert name in tools, f"Unknown tool: {name}"
        properties = tools[name]["inputSchema"]["properties"]
        assert documented == set(properties), name
        fields.update(documented)
    assert references == tool_names | fields


def test_booking_skill_exclusions_and_operating_guide() -> None:
    """Guard the corporate-action exclusions and the documented write configuration."""
    skill = " ".join(BOOKING_SKILL_PATH.read_text(encoding="utf-8").split())
    assert "**Einlieferung ohne Zahlung**" in skill
    assert "**Tausch von ISINs**" in skill
    assert "**anderen Kapitalmaßnahmen**" in skill
    assert "frage nach der gewünschten Behandlung" in skill
    assert "beim Verkauf den Erlös nach Gebühren und vor Steuern" in skill

    guide = GUIDE_PATH.read_text(encoding="utf-8")
    assert "../skills/portfolio-booking/SKILL.md" in guide
    assert "### Änderungsprotokoll und Status „unklar“" in guide
    assert "SheetsJournalWriter.reconcile" in guide
    assert "JOURNAL_WRITES_ENABLED=0" in guide
    for name in (
        "PORTFOLIO_SHEET_ID",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE",
        "JOURNAL_WRITER_SHEET_ID",
        "JOURNAL_WRITER_CREDENTIALS_FILE",
        "JOURNAL_CHANGE_LOG_DIR",
        "REPORTS_OIDC_ISSUER",
        "REPORTS_OIDC_OWNER_SUBJECT",
    ):
        values = re.findall(rf"^#?\s*{name}=([^\n]+)$", guide, re.MULTILINE)
        assert values and all(re.fullmatch(r"(?:https://)?<[^>\n]+>", value) for value in values), name


def test_ac3_mcp_server_guide_linked_and_placeholders_only() -> None:
    """AC3: Guide is self-contained, linked from PI_BACKEND.md and contains placeholders only."""
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    pi_doc = PI_BACKEND_PATH.read_text(encoding="utf-8")

    assert "(MCP_SERVER.md)" in pi_doc
    for required in (
        "MCP_ENABLED",
        "MCP_TOKEN",
        "MCP_PUBLIC_HOST",
        "MCP_PORT",
        "PORTFOLIO_SNAPSHOT_DIR",
        "secrets.token_urlsafe(32)",
        "depot-mcp.service",
        "tailscale funnel --bg --set-path=/mcp http://127.0.0.1:8012/mcp",
        "tailscale funnel --set-path=/mcp off",
        "systemctl --user disable --now depot-mcp.service",
        "skills/value-analysis/SKILL.md",
        "401",
        "421",
        "403",
    ):
        assert required in guide, f"Missing '{required}' in docs/MCP_SERVER.md"

    # Guard against accidentally committing real hostnames or concrete secret tokens.
    assert not re.search(r"MCP_TOKEN=[A-Za-z0-9_-]{32,}", guide)
    assert not re.search(r"https://(?!<)[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", guide)


def test_ac4_end_to_end_value_analysis_flow_offline(tmp_path: Path, monkeypatch) -> None:
    """AC4: Full offline ASGI flow (stored, fresh load, DCF, fit, preview, confirmed save)."""
    # Ensure fresh loads never call the model assessment worker.
    monkeypatch.setattr(
        adhoc_llm,
        "run_assessments",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("LLM must not run")),
    )

    entry, patched_doc = _document_with_missing_capex()
    bundle = _synthetic_bundle(
        symbol="DEMO-A.SYN",
        name="Demo Alpha",
        exchange="FRA",
        missing_capex_fy2025=True,
    )
    db_path, snap_dir = _write_dcf_snapshot(
        tmp_path, document=patched_doc, entry=entry, bundle=bundle
    )
    reports_dir = tmp_path / "reports"
    report_store = SqliteAnalysisReportStore(reports_dir, forbidden_roots=(snap_dir,))
    inputs_dir = tmp_path / "inputs"
    fake_yahoo = _FakeYahoo()
    fresh_loads = FreshLoadService(
        AdhocStore(inputs_dir),
        ticker_factory=fake_yahoo.ticker,
        sleep=lambda _seconds: None,
        clock=lambda: NOW,
    )
    app = create_mcp_app(
        SnapshotSource.from_dir(snap_dir),
        McpSettings(token=TEST_TOKEN, public_host=PUBLIC_HOST),
        clock=lambda: NOW,
        report_store=report_store,
        master_db_path=db_path,
        fresh_load_service=fresh_loads,
    )

    with TestClient(app, base_url=BASE_URL) as client:
        # 1. Stored share: get_value_facts returns FY2025 capex gap with can_supplement=True.
        is_error, stored = _call_tool(client, "get_value_facts", {"share": "DEMO-A.SYN"}, req_id=1)
        assert not is_error
        assert stored["available"] is True
        assert stored["status"] == "fertig"
        assert any(
            gap["field"] == "capex" and gap["can_supplement"] is True for gap in stored["gaps"]
        )

        # 2. New share: start_fresh_load then get_value_facts returns the same shape.
        is_error, started = _call_tool(client, "start_fresh_load", {"symbol": "NEW1"}, req_id=2)
        assert not is_error
        assert started["accepted"] is True
        load_id = started["load_id"]
        assert fresh_loads.wait_for_idle(timeout=5.0)
        is_error, fresh = _call_tool(client, "get_value_facts", {"share": load_id}, req_id=3)
        assert not is_error
        assert fresh["status"] == "fertig"
        assert fresh["available"] is True
        assert set(fresh) == set(stored)

        # 3. DCF with confirmed capex supplement marked as manually supplemented.
        supplement = {
            "field": "capex",
            "period": "FY2025",
            "value": 40_000_000,
            "currency": "EUR",
            "source_title": "Synthetic Annual Report 2025",
            "source_link": "https://example.invalid/filings/demo-a-fy2025",
            "source_date": "2026-03-01",
            "confirmed_by_owner": True,
        }
        is_error, dcf = _call_tool(
            client,
            "calculate_dcf_cases",
            {"share": "DEMO-A.SYN", "cases": _three_cases(), "supplements": [supplement]},
            req_id=4,
        )
        assert not is_error
        assert dcf["available"] is True
        assert all(
            dcf["cases"][case]["value_per_share"]["value"] is not None
            and dcf["cases"][case]["safety_margin_percent"]["value"] is not None
            for case in ("cautious", "base", "optimistic")
        )
        assert dcf["supplements"][0]["label"] == MANUAL_SUPPLEMENT_LABEL
        assert QualityStatus.MANUALLY_SUPPLEMENTED.value in dcf["quality_status"]

        # 4. Portfolio fit with optional amount_eur.
        is_error, fit = _call_tool(
            client,
            "get_portfolio_fit",
            {"share": "DEMO-A.SYN", "amount_eur": "2500"},
            req_id=5,
        )
        assert not is_error
        assert fit["available"] is True

        # 5. Preview report: MUST NOT create the archive or store any report before confirmation.
        report_payload = json.loads(EXAMPLE_REPORT_PATH.read_text(encoding="utf-8"))
        report_payload["run_id"] = "e2e-mcp-skill-2026-10-30"
        report_payload["sources"].append(
            {
                "id": "src-capex-supplement",
                "kind": "filing",
                "label": "Synthetic Annual Report 2025 (von Hand ergänzt)",
                "url": "https://example.invalid/filings/demo-a-fy2025",
                "published_at": "2026-03-01",
                "reference": "capex:FY2025",
            }
        )
        is_error, preview = _call_tool(
            client, "preview_report", {"report": report_payload}, req_id=6
        )
        assert not is_error
        assert preview["available"] is True
        assert preview["stored"] is False
        assert not (reports_dir / DATABASE_FILENAME).exists()
        is_error, before_list = _call_tool(client, "list_reports", {}, req_id=7)
        assert not is_error
        assert before_list["available"] is False
        assert not (reports_dir / DATABASE_FILENAME).exists()

        # 6. Confirmed save: creates exactly one report and reads it back with external marker.
        is_error, saved = _call_tool(
            client, "save_report", {"token": preview["preview_token"]}, req_id=8
        )
        assert not is_error
        assert saved["saved"] is True
        assert saved["created"] is True
        assert saved["origin"] == "claude_import"
        assert saved["original_source"] == "Claude (MCP)"

        is_error, after_list = _call_tool(client, "list_reports", {}, req_id=9)
        assert not is_error
        assert after_list["available"] is True
        assert len(after_list["reports"]) == 1
        report_id = after_list["reports"][0]["report_id"]
        is_error, loaded_report = _call_tool(
            client, "get_report", {"report_id": report_id}, req_id=10
        )
        assert not is_error
        assert loaded_report["available"] is True
        report = loaded_report["report"]
        assert report["identity"]["original_source"] == "Claude (MCP)"
        assert report["summary"][0]["text"]["external_content"] is True
        assert any(src["id"] == "src-capex-supplement" for src in report["sources"])
