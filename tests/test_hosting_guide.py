"""Verify the hosting guide, ADR 0020, settings parity and synthetic examples (#502)."""

import ast
import re
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from test_web_isolation import _NOW, _OWNER, _TREE, _Provider

from portfolio_dashboard.backend import alerts as backend_alerts
from portfolio_dashboard.backend import settings as backend_settings
from portfolio_dashboard.identity import config as identity_config
from portfolio_dashboard.identity.firebase import FirebaseSessions
from portfolio_dashboard.web import hosted, hosted_check

_ROOT = Path(__file__).resolve().parents[1]
_GUIDE = _ROOT / "docs" / "HOSTING.md"
_ADR = _ROOT / "docs" / "adr" / "0020-plattformneutraler-container.md"
_ADR_INDEX = _ROOT / "docs" / "adr" / "README.md"
_CHECK_UNIT = _ROOT / "deploy" / "depot-hosted-check.service.template"
_CHECK_COMMAND = 'uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"'
_PAGES = (_GUIDE, _ADR)
_ALLOWED_LINK_HOSTS = {
    "cloud.google.com",
    "fly.io",
    "developers.cloudflare.com",
}


def _section(text: str, heading: str) -> str:
    """Return the Markdown body under ``heading`` up to the next heading of the same or higher level."""
    level = heading.split(" ", 1)[0]
    pattern = re.compile(
        rf"^{re.escape(heading)}\n(.*?)(?=^#{{1,{len(level)}}} |\Z)",
        re.M | re.S,
    )
    match = pattern.search(text)
    assert match is not None, f"Missing section: {heading}"
    return match.group(1)


def _table_keys(section_text: str) -> set[str]:
    """Extract backtick-quoted environment variable names from the first column of a table."""
    return set(re.findall(r"^\| `([A-Z][A-Z0-9_]*)` \|", section_text, re.M))


def _anchors(page: Path) -> set[str]:
    """Return the heading anchors of one page, spelled like GitHub does."""
    text = re.sub(r"^```.*?^```$", "", page.read_text(encoding="utf-8"), flags=re.M | re.S)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#+ (.+)$", text, re.M)
    }


def _code_hosted_settings() -> set[str]:
    """Collect every environment variable read or forbidden by ``identity/config.py`` and ``web/hosted.py``."""
    identity_text = Path(identity_config.__file__).read_text(encoding="utf-8")
    keys = {
        key for key in re.findall(r'"(APP_AUTH_[A-Z_]+)"', identity_text)
        if not key.endswith("_")
    }
    tree = ast.parse(Path(hosted.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"_OWNER_SUBJECT_KEY", "_IDENTITY_DIR_KEY", "_SNAPSHOT_DIR_KEY", "_EMULATOR_KEY"}:
                assert isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
                keys.add(node.value.value)
            elif name == "_R2_ENV_MAP":
                for pair in node.value.elts:
                    keys.add(pair.elts[1].value)
            elif (
                name == "port_source"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and not node.value.value.startswith("--")
            ):
                keys.add(node.value.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                value = node.args[0].value
                if value.startswith("DEPOT_WEB_") or value == "PORT":
                    keys.add(value)
    return keys


def _code_check_settings() -> set[str]:
    """Collect worker settings used by the hosted check template and alert store."""
    unit_text = _CHECK_UNIT.read_text(encoding="utf-8")
    keys = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)\}", unit_text))
    alerts_text = Path(backend_alerts.__file__).read_text(encoding="utf-8")
    keys.update(re.findall(r'"(TELEGRAM_[A-Z_]+)"', alerts_text))
    settings_text = Path(backend_settings.__file__).read_text(encoding="utf-8")
    keys.update(re.findall(r'"(DEPOT_DB_PATH)"', settings_text))
    return keys


def test_hosting_settings_table_matches_code_bidirectionally():
    """AC1: every setting in ``docs/HOSTING.md`` exists in code and every code setting is documented."""
    text = _GUIDE.read_text(encoding="utf-8")
    check_section = _section(text, "### Einstellungen der Betriebsprüfung")
    documented_check = _table_keys(check_section)
    documented = _table_keys(_section(text, "## Einstellungen")) - documented_check
    assert documented == _code_hosted_settings()
    assert documented_check == _code_check_settings()


def test_every_setup_step_has_place_action_expected_result_and_check_command():
    """AC2: each setup step names place, action, expected result and the #509 proof command."""
    section = _section(_GUIDE.read_text(encoding="utf-8"), "## Schritt-für-Schritt-Einrichtung")
    steps = re.findall(r"^### (\d+\. [^\n]+)\n(.*?)(?=^### |\Z)", section, re.M | re.S)
    titles = [title for title, _ in steps]
    assert len(steps) == 7
    for expected in (
        "Speicherschlüssel",
        "Anmeldeprojekt",
        "Start",
        "Prüfung",
        "Domain",
        "Rückweg",
        "Abschalten",
    ):
        assert any(expected in title for title in titles), expected
    for title, body in steps:
        for label in ("**Ort:**", "**Aktion:**", "**Erwartetes Ergebnis:**", "**Nachweis (#509):**"):
            assert label in body, f"{title} missing {label}"
        assert _CHECK_COMMAND in body, f"{title} missing #509 command"


def test_guide_starts_with_owner_only_tasks_and_expected_monthly_cost():
    """AC3: the first section lists owner-only tasks and the expected monthly cost."""
    text = _GUIDE.read_text(encoding="utf-8")
    first_heading = re.search(r"^## .+$", text, re.M)
    assert first_heading is not None
    assert "nur der Besitzer" in first_heading.group(0)
    opening = _section(text, first_heading.group(0))
    assert "monatliche Kosten" in opening
    assert "USD/Monat" in opening


def test_way_back_and_switching_off_require_no_provider_support():
    """AC4: rollback and shutdown work in self-service and never fall back to no-login mode."""
    section = _section(_GUIDE.read_text(encoding="utf-8"), "## Schritt-für-Schritt-Einrichtung")
    way_back = _section(section, "### 6. Rückweg (Rollback ohne Anbieter-Support)")
    shutdown = _section(section, "### 7. Abschalten (Vollständiger Rückbau ohne Anbieter-Support)")
    assert "kein Support-Ticket erforderlich" in way_back
    assert "kein Support-Ticket erforderlich" in shutdown
    assert "python -m portfolio_dashboard.web" in shutdown
    assert "ohne Login" in shutdown


def test_guide_and_adr_contain_no_real_identifiers():
    """AC5: no real project, domain, bucket, host or account name appears in the docs."""
    for page in _PAGES:
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"\bhal\b", text, re.I), page.name
        assert "felixschramm" not in text.lower(), page.name
        assert "r2.cloudflarestorage.com" not in text or "<konto-id>.r2.cloudflarestorage.com" in text
        assert not re.search(r"https://[a-z0-9]{16,}\.r2\.cloudflarestorage\.com", text)
        for url in re.findall(r"https://([^\s/)\"`']+)", text):
            host = url.split(":", 1)[0]
            if host in {"depot.example.invalid", "<konto-id>.r2.cloudflarestorage.com"}:
                continue
            assert host in _ALLOWED_LINK_HOSTS, f"Unexpected host in {page.name}: {host}"


def test_adr_0020_records_platform_neutral_container_and_open_provider():
    """AC6: ADR 0020 exists, is indexed and lists the provider choice as open."""
    adr_text = _ADR.read_text(encoding="utf-8")
    assert "Anbieterwahl offen" in adr_text
    assert "[HOSTING.md](../HOSTING.md)" in adr_text
    assert "(0020-plattformneutraler-container.md)" in _ADR_INDEX.read_text(encoding="utf-8")


@pytest.mark.parametrize("page", _PAGES, ids=lambda page: page.name)
def test_local_links_of_hosting_docs_resolve(page):
    """Verify all local file links and heading anchors resolve."""
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
        if link.startswith("http"):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        assert target.is_file(), f"{page.name}: missing target {link}"
        assert not anchor or anchor in _anchors(target), f"{page.name}: missing anchor {link}"


def test_documented_check_command_and_runtime_settings_work_synthetically(tmp_path, monkeypatch, capsys):
    """AC7: exercise the documented check command and hosted entry with synthetic settings offline."""
    assert _CHECK_COMMAND in _GUIDE.read_text(encoding="utf-8")
    assert hosted_check.main(["http://depot.example.invalid"]) == 2
    assert "INVALID_URL" in capsys.readouterr().out

    monkeypatch.setattr(hosted_check, "_check", lambda authority: [])
    assert hosted_check.main(["https://depot.example.invalid"]) == 0
    assert "OK Die Hosted-Prüfung war erfolgreich." in capsys.readouterr().out

    monkeypatch.setattr(hosted_check, "_check", lambda authority: ["UNREACHABLE"])
    monkeypatch.setattr(hosted_check, "_notify", lambda codes: None)
    assert hosted_check.main(["https://depot.example.invalid"]) == 1
    assert "UNREACHABLE" in capsys.readouterr().out

    provider = _Provider(lambda: _NOW)
    monkeypatch.setitem(
        sys.modules,
        "firebase_admin",
        SimpleNamespace(
            get_app=provider.admin.get_app,
            initialize_app=provider.admin.initialize_app,
            auth=provider.sdk,
        ),
    )
    monkeypatch.setattr(hosted, "FirebaseSessions", partial(FirebaseSessions, clock=_NOW.timestamp))
    snapshot = copy_demo_snapshot(tmp_path / "snapshot")
    env = _TREE | {
        "HOST_OWNER_SUBJECT": _OWNER,
        "HOST_IDENTITY_DIR": str(tmp_path / "identity"),
        "PORTFOLIO_SNAPSHOT_DIR": str(snapshot),
        "APP_AUTH_TLS_PROXY": "1",
    }
    with pytest.raises(SystemExit, match="FIREBASE_AUTH_EMULATOR_HOST"):
        hosted.build_app(env | {"FIREBASE_AUTH_EMULATOR_HOST": "127.0.0.1:9099"})

    client = TestClient(
        hosted.build_app(env),
        base_url=_TREE["APP_AUTH_ORIGIN"],
        headers={"X-Forwarded-Proto": "https"},
    )
    health = client.get("/health")
    assert health.status_code == 200 and health.text == "ok"
    assert client.get("/").status_code == 200
    assert 'id="auth-form"' in client.get("/").text
    dashboard = client.get("/dashboard", follow_redirects=False)
    assert dashboard.status_code == 303 and dashboard.headers["location"] == "/"
    assert client.get("/api/depot").status_code == 401
