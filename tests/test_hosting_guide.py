"""Verify the hosting guide, ADR 0020, settings parity and synthetic examples (#502)."""

import re
import socket
import sys
from email.message import Message
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from conftest import copy_demo_snapshot
from fastapi import FastAPI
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
    "www.cloudflare.com",
    "firebase.google.com",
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
    """Collect every environment variable name quoted in ``identity/config.py`` and ``web/hosted.py``.

    All upper-case names count, so a new setting fails the comparison without a change here. The
    prefix ``APP_AUTH_`` is no setting of its own.
    """
    return {
        name
        for module in (identity_config, hosted)
        for name in re.findall(r'"([A-Z][A-Z0-9_]*[A-Z0-9])"', Path(module.__file__).read_text(encoding="utf-8"))
    }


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


@pytest.fixture
def hosted_env(tmp_path, monkeypatch):
    """Provide the documented settings with a synthetic provider and snapshot."""
    provider = _Provider(lambda: _NOW)
    monkeypatch.setitem(sys.modules, "firebase_admin", SimpleNamespace(
        get_app=provider.admin.get_app, initialize_app=provider.admin.initialize_app, auth=provider.sdk,
    ))
    monkeypatch.setattr(hosted, "FirebaseSessions", partial(FirebaseSessions, clock=_NOW.timestamp))
    return _TREE | {
        "HOST_OWNER_SUBJECT": _OWNER,
        "HOST_IDENTITY_DIR": str(tmp_path / "identity"),
        "PORTFOLIO_SNAPSHOT_DIR": str(copy_demo_snapshot(tmp_path / "snapshot")),
        "APP_AUTH_TLS_PROXY": "1",
    }


@pytest.fixture
def check(monkeypatch, capsys):
    """Run the #509 check against ``answer(path)`` and return its exit code and printed codes."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    def run(answer, url=_TREE["APP_AUTH_ORIGIN"]):
        """Replay each probe through the ``http.client`` interface."""
        def connect(_authority, **_options):
            """Return one synthetic connection."""
            connection = Mock()

            def request(_method, path):
                """Translate the answer into an ``http.client`` response."""
                reply = answer(path)
                response = MagicMock(status=reply.status_code, headers=Message())
                for name, value in reply.headers.multi_items():
                    response.headers[name] = value
                response.read.side_effect = lambda limit: reply.content[:limit]
                response.__enter__.return_value = response
                connection.getresponse.return_value = response

            connection.request.side_effect = request
            return connection

        monkeypatch.setattr(hosted_check, "HTTPSConnection", connect)
        status = hosted_check.main([url])
        return status, [line.split()[0] for line in capsys.readouterr().out.splitlines()]

    return run


def _visitor(env, origin=_TREE["APP_AUTH_ORIGIN"]):
    """Return an anonymous visitor of the hosted app behind a TLS proxy at ``origin``."""
    client = TestClient(hosted.build_app(env), base_url=origin, headers={"X-Forwarded-Proto": "https"})
    return partial(client.get, follow_redirects=False)


def test_visitor_without_account_sees_what_the_guide_says(hosted_env):
    """AC7: the anonymous answers match the section on visitors, and the emulator is refused."""
    get = _visitor(hosted_env)
    assert (get("/health").status_code, get("/health").text) == (200, "ok")
    assert get("/").status_code == 200 and 'id="auth-form"' in get("/").text
    assert (get("/dashboard").status_code, get("/dashboard").headers["location"]) == (303, "/")
    for path in ("/api/depot", "/api/watchlist", "/api/markets", "/api/valuation", "/api/companies"):
        assert get(path).status_code == 401, path
    with pytest.raises(SystemExit, match="FIREBASE_AUTH_EMULATOR_HOST"):
        hosted.build_app(hosted_env | {"FIREBASE_AUTH_EMULATOR_HOST": "127.0.0.1:9099"})


def test_check_gives_the_result_each_step_names(hosted_env, check):
    """AC2/AC7: start, domain change and switching off end with the documented codes."""
    steps = _section(_GUIDE.read_text(encoding="utf-8"), "## Schritt-für-Schritt-Einrichtung")
    start = _section(steps, "### 3. Start (Container bereitstellen und starten)")
    domain = _section(steps, "### 5. Domain (Eigene Domain und TLS)")
    shutdown = _section(steps, "### 7. Abschalten (Vollständiger Rückbau ohne Anbieter-Support)")

    assert check(_visitor(hosted_env)) == (0, ["OK"])
    # The check cannot see that sign-in is off, so the step has to name the key itself.
    without_key = {name: value for name, value in hosted_env.items() if name != "APP_AUTH_FIREBASE_API_KEY"}
    assert check(_visitor(without_key)) == (0, ["OK"])
    assert "`APP_AUTH_FIREBASE_API_KEY`" in start

    old_origin = "https://old.example.test"
    assert check(_visitor(hosted_env, old_origin), old_origin) == (1, ["PRIVATE_STATUS"])
    assert "`PRIVATE_STATUS`" in domain

    def no_dns(_path):
        """Fail like a name without a DNS entry."""
        raise socket.gaierror

    assert check(no_dns) == (1, ["UNREACHABLE"])
    status, codes = check(TestClient(FastAPI()).get)  # A platform without the service answers 404.
    assert status == 1
    assert {"HEALTH_INVALID", "SIGN_IN_INVALID"} <= set(codes)
    assert not {"OK", "PRIVATE_OPEN", "UNREACHABLE"} & set(codes)
    for code in ("UNREACHABLE", "HEALTH_INVALID", "SIGN_IN_INVALID"):
        assert f"`{code}`" in shutdown


def test_documented_build_matches_the_dockerfile():
    """The build command names an existing target and the platform Cloud Run requires."""
    match = re.search(r"`docker build --platform linux/amd64 --target (\w+) \.`", _GUIDE.read_text(encoding="utf-8"))
    assert match is not None
    assert re.search(rf"^FROM \S+ AS {match.group(1)}$", (_ROOT / "Dockerfile").read_text(encoding="utf-8"), re.M)
