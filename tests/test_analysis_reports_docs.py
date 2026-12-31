"""Offline checks for the issue #552 documentation and Claude export example."""

from __future__ import annotations

import json
import re
from pathlib import Path

from portfolio_dashboard.analysis_report import decode_report

ROOT = Path(__file__).parents[1]
UPDATED_DOCS = (
    ROOT / "docs" / "ADHOC_ANALYSIS.md",
    ROOT / "docs" / "PRIVATE_WATCHLIST.md",
    ROOT / "docs" / "DATA_SOURCE.md",
    ROOT / "docs" / "adr" / "0012-sheet-datenmodell.md",
    ROOT / "docs" / "adr" / "0014-pi-backend-und-r2.md",
)
EXAMPLE_PATH = ROOT / "docs" / "schemas" / "analysis_report_v1.example.json"
SCHEMA_PATH = ROOT / "docs" / "schemas" / "analysis_report_v1.schema.json"
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)\s]*)?\)")
ENV_NAME_RE = re.compile(r"\b(?:REPORTS|WATCHLIST_WRITER|R2)_[A-Z0-9_]+\b")


def test_updated_docs_have_valid_relative_links():
    """Every relative Markdown link in the updated docs resolves to an existing file."""
    broken: list[str] = []
    for doc in UPDATED_DOCS:
        text = doc.read_text(encoding="utf-8")
        for match in LINK_RE.finditer(text):
            target = match.group(1)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (doc.parent / target).resolve()
            if not resolved.exists():
                broken.append(f"{doc.relative_to(ROOT)} -> {target}")
    assert broken == []


def test_documented_env_names_exist_in_source():
    """All REPORTS_*, WATCHLIST_WRITER_* and R2_* names in the new docs appear in code."""
    source_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "src" / "portfolio_dashboard").rglob("*.py")
    )
    documented: set[str] = set()
    for doc in UPDATED_DOCS:
        text = doc.read_text(encoding="utf-8")
        for name in ENV_NAME_RE.findall(text):
            if name.endswith("_"):
                continue
            documented.add(name)
    missing = sorted(name for name in documented if name not in source_text)
    assert missing == []


def test_claude_export_instruction_matches_decoder_and_example():
    """The synthetic v1 example decodes cleanly and the copyable prompt lists all root keys."""
    raw = EXAMPLE_PATH.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    report = decode_report(raw)
    assert report.run_id == payload["run_id"]

    adhoc_doc = (ROOT / "docs" / "ADHOC_ANALYSIS.md").read_text(encoding="utf-8")
    assert "docs/schemas/analysis_report_v1.example.json" in adhoc_doc
    for key in payload:
        assert key in adhoc_doc

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    for kind in schema["$defs"]["source"]["properties"]["kind"]["enum"]:
        assert f'"{kind}"' in adhoc_doc
