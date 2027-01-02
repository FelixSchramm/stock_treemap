"""Tests for the app shell: routes, theme, status bar, reload on deploy, sheet and tokens."""

import json
import re
import shutil
import struct
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin

import pytest
from fastapi.testclient import TestClient
from js_runtime import run_js
from playwright.sync_api import expect, sync_playwright
from test_web_auth import _NOW, _ORIGIN
from test_web_auth import hosted as hosted

from portfolio_dashboard.exploration.charts import TAB_GROUPS
from portfolio_dashboard.identity.config import (
    BrowserProductSettings,
    HostedProductSettings,
)
from portfolio_dashboard.identity.store import AccountState
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.app_auth import AppAuth
from portfolio_dashboard.web.server import STATIC_DIR, create_app
from portfolio_dashboard.web.tokens import CI

FAKE_DOM = Path(__file__).resolve().parent / "fake_dom.mjs"


def _run(body: str) -> object:
    """Run ``body`` with the fake DOM and ``load("<module>")`` for files in ``static/js``."""
    static_js = json.dumps((STATIC_DIR / "js").as_uri())
    return run_js(
        f"await import({json.dumps(FAKE_DOM.as_uri())});\n"
        f"const load = (name) => import({static_js} + '/' + name);\n"
        f"{body}"
    )


def _client() -> TestClient:
    """Create a test client of the demo snapshot."""
    now = datetime(2026, 10, 23, 13, 0, tzinfo=UTC)
    return TestClient(create_app(SnapshotSource.from_demo(), clock=lambda: now))


def _landing_client(product: BrowserProductSettings) -> TestClient:
    """Build the public entry without any provider, account repository or snapshot calls."""
    origin = "https://landing.example.test"
    auth = AppAuth(HostedProductSettings(product, origin), None, None)
    return TestClient(create_app(None, app_auth=auth), base_url=origin)


def test_public_shell_uses_second_products_configured_logo_labels_and_theme():
    """#559 AC1/AC4: host metadata changes branding and escapes text and attributes."""
    client = _landing_client(BrowserProductSettings(
        "fake-library", "fake-project", "Buch & <Regal>", "icon-192.png", "light",
        provider_api_key='public"key', intro="Deine <Sammlung> im Blick.",
        sign_in_label="Bibliothek öffnen", empty_area_text="<b>x</b>",
    ))
    page = client.get("/")
    assert page.status_code == 200 and page.headers["cache-control"] == "private, no-store"
    assert '<html lang="de" data-theme="light">' in page.text
    assert "<h1>Buch &amp; &lt;Regal&gt;</h1>" in page.text
    assert "Deine &lt;Sammlung&gt; im Blick." in page.text
    assert "Bibliothek öffnen</button>" in page.text
    assert '<p id="auth-approved-text">&lt;b&gt;x&lt;/b&gt;</p>' in page.text
    assert "<b>x</b>" not in page.text
    assert 'data-api-key="public&quot;key"' in page.text
    assert 'data-dashboard="false"' in page.text
    assert 'data-return-url="https://landing.example.test/"' in page.text
    assert 'src="/static/icons/icon-192.png"' in page.text
    assert client.get("/static/icons/icon-192.png").status_code == 200
    assert client.get("/static/icons/icon-512.png").status_code == 401
    assert client.get("/dashboard").status_code == 401  # no dataset, so no dashboard page to enter


@contextmanager
def _public_page(width: int, firebase_auth: str):
    """Open the hosted public entry in one offline Chromium page with a fake provider SDK.

    :param width: Viewport width in CSS pixels, 390 for a phone or 1280 for a desktop.
    :param firebase_auth: Module source that stands in for ``firebase-auth.js``.
    :return: The page, the list of requested URLs and the entry origin.
    """
    chromium = shutil.which("chromium")
    if chromium is None:
        pytest.skip("chromium not found on PATH")
    client = _landing_client(BrowserProductSettings(
        "fake-tree", "fake-project", "Stock Tree", "icon.svg", "dark", provider_api_key="fake-key",
    ))
    requests = []
    sdk = {"firebase-app.js": "export const initializeApp = () => ({});", "firebase-auth.js": firebase_auth}

    def respond(route):
        """Reply to every browser request from the in-process host or the injected SDK."""
        url = route.request.url
        requests.append(url)
        if url.startswith(str(client.base_url)):
            response = client.get(url)
            route.fulfill(status=response.status_code, content_type=response.headers["content-type"], body=response.content)
        elif url.startswith("https://www.gstatic.com/firebasejs/13.5.1/"):
            route.fulfill(content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"},
                          body=sdk[url.rsplit("/", 1)[-1]])
        else:
            route.abort()

    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            page = browser.new_page(viewport={"width": width, "height": 844 if width == 390 else 800})
            page.route("**/*", respond)
            page.goto(str(client.base_url))
            yield page, requests, str(client.base_url)
        finally:
            browser.close()


def _check_layout(page, controls):
    """Assert each visible control fits the viewport without overflowing its box."""
    width, height = page.viewport_size["width"], page.viewport_size["height"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for control in controls:
        box = control.bounding_box()
        assert box and 0 <= box["x"] < box["x"] + box["width"] <= width
        assert 0 <= box["y"] < box["y"] + box["height"] <= height
        assert control.evaluate("(el) => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight")


def _check_scrolled(page, controls):
    """Check each control of a view that may be taller than the phone screen once it is scrolled to."""
    for control in controls:
        control.evaluate("(el) => el.scrollIntoView({ block: 'center' })")
        _check_layout(page, (control,))


def _tab_through(page, controls):
    """Reach each control in order by keyboard and see its focus outline."""
    for control in controls:
        page.keyboard.press("Tab")
        expect(control).to_be_focused()
        assert control.evaluate("(el) => getComputedStyle(el).outlineStyle === 'solid'")


@pytest.mark.parametrize("width", (390, 1280))
def test_public_login_in_chromium_at_supported_widths(width):
    """#559 AC1/AC2/AC4: verify public layout, keyboard focus and status states using offline routes."""
    sdk = """
        export const inMemoryPersistence = {};
        export const initializeAuth = () => ({});
        export class GoogleAuthProvider {}
        export const browserPopupRedirectResolver = {};
        export async function signInWithPopup() { throw { code: "auth/popup-closed-by-user" }; }
        export function signInWithEmailAndPassword() {
            return new Promise((resolve, reject) => {
                window.rejectSyntheticPassword = () => reject(new Error("synthetic-private-error"));
            });
        }
        export async function signOut() {}
    """
    with _public_page(width, sdk) as (page, requests, base):
        expect(page.get_by_role("heading", name="Stock Tree")).to_be_visible()
        expect(page.get_by_text("Melde dich an, um auf deinen Bereich zuzugreifen.")).to_be_visible()
        google = page.get_by_role("button", name="Mit Google anmelden")
        email = page.locator("#auth-actions").get_by_label("E-Mail-Adresse")
        password = page.locator("#auth-actions").get_by_label("Passwort")
        submit = page.get_by_role("button", name="Mit E-Mail anmelden")
        status = page.get_by_role("status")
        expect(google).to_be_enabled()
        _check_layout(page, (google, email, password, submit))
        assert not any("gstatic.com" in url for url in requests)
        expect(page.get_by_role("navigation")).to_have_count(0)
        _tab_through(page, (google, email, password, submit))
        assert email.get_attribute("autocomplete") == "username"
        assert password.get_attribute("autocomplete") == "current-password"
        google.click()
        expect(status).to_contain_text("Anmeldung abgebrochen")
        _check_layout(page, (status,))
        email.fill("test@example.test")
        password.fill("synthetic-password")
        submit.click()
        expect(status).to_have_text("Anmeldung läuft …")
        expect(submit).to_be_disabled()
        _check_layout(page, (status,))
        page.wait_for_function("() => typeof window.rejectSyntheticPassword === 'function'")
        page.evaluate("window.rejectSyntheticPassword()")
        expect(status).to_have_text("Anmeldung fehlgeschlagen. Bitte versuche es erneut.")
        expect(password).to_have_value("")
        _check_layout(page, (status,))
        assert [url for url in requests if "/api/" in url] == [base + "/api/auth/session"]
        assert not any("/dashboard" in url or "/assets/" in url for url in requests)


@pytest.mark.parametrize("width", (390, 1280))
def test_account_views_in_chromium_at_supported_widths(width):
    """#560 AC1–AC4: register, verify, resend and recover by keyboard with an offline provider."""
    sdk = """
        window.sdkCalls = [];
        export const inMemoryPersistence = {};
        export const initializeAuth = () => ({});
        export class GoogleAuthProvider {}
        export const browserPopupRedirectResolver = {};
        export async function createUserWithEmailAndPassword(auth) {
            window.sdkCalls.push("register");
            auth.currentUser = {};
        }
        export async function sendEmailVerification(user, action) { window.sdkCalls.push("verify " + action.url); }
        export async function sendPasswordResetEmail(auth, email, action) {
            window.sdkCalls.push("reset " + action.url);
            if (email.startsWith("unknown")) throw { code: "auth/user-not-found" };
        }
        export async function signInWithEmailAndPassword() { return { user: { emailVerified: false } }; }
        export async function signOut() { window.sdkCalls.push("signOut"); }
    """
    with _public_page(width, sdk) as (page, requests, base):
        heading = page.locator("#auth-heading")
        status = page.get_by_role("status")
        create = page.get_by_role("button", name="Konto erstellen")
        forgot = page.get_by_role("button", name="Passwort vergessen?")
        expect(create).to_be_enabled()
        page.locator("#auth-submit").focus()
        _tab_through(page, (forgot, create))
        page.keyboard.press("Enter")

        expect(heading).to_have_text("Konto erstellen")
        expect(heading).to_be_focused()
        expect(page.locator("#auth-actions")).to_be_hidden()
        view = page.locator("#auth-register-form")
        address = view.get_by_label("E-Mail-Adresse")
        secret = view.get_by_label("Neues Passwort")
        repeat = view.get_by_label("Passwort wiederholen")
        cancel = view.get_by_role("button", name="Abbrechen")
        controls = (address, secret, repeat, create, cancel)
        _tab_through(page, controls)
        create.press("Enter")
        expect(address).to_be_focused()
        expect(address).to_have_attribute("aria-invalid", "true")
        expect(page.locator("#auth-new-email-error")).to_contain_text("name@example.de")
        expect(status).to_have_text("Bitte korrigiere die markierten Felder.")
        _check_scrolled(page, (*controls, page.locator("#auth-new-repeat-error")))
        address.fill("test@example.test")
        secret.fill("synthetic-password")
        repeat.fill("synthetic-password")
        repeat.press("Enter")

        expect(heading).to_have_text("E-Mail bestätigen")
        expect(status).to_have_text("E-Mail gesendet. Prüfe auch den Spam-Ordner.")
        expect(page.get_by_text("test@example.test")).to_be_visible()
        expect(view).to_be_hidden()
        resend = page.get_by_role("button", name="E-Mail erneut senden")
        back = page.get_by_role("button", name="Zur Anmeldung")
        _tab_through(page, (resend, back))
        _check_scrolled(page, (resend, back, status))
        resend.press("Enter")
        expect(status).to_contain_text("noch 2-mal")
        back.click()
        expect(heading).to_have_text("Anmelden")
        expect(page.locator("#auth-pending")).to_be_hidden()

        forgot.click()
        expect(heading).to_have_text("Passwort zurücksetzen")
        view = page.locator("#auth-recovery-form")
        address = view.get_by_label("E-Mail-Adresse")
        request = view.get_by_role("button", name="Link anfordern")
        cancel = view.get_by_role("button", name="Abbrechen")
        expect(address).to_have_value("")
        _tab_through(page, (address, request, cancel))
        answers = []
        for mail in ("test@example.test", "unknown@example.test"):
            address.fill(mail)
            address.press("Enter")
            expect(request).to_be_focused()
            expect(status).to_contain_text("Falls zu dieser Adresse ein Konto besteht")
            answers.append(view.inner_text() + status.inner_text())
        assert answers[0] == answers[1]
        _check_scrolled(page, (address, request, cancel, status))
        cancel.click()
        expect(heading).to_have_text("Anmelden")
        expect(page.locator("#auth-email")).to_have_value("")

        page.locator("#auth-email").fill("test@example.test")
        page.locator("#auth-password").fill("synthetic-password")
        page.locator("#auth-password").press("Enter")
        expect(status).to_have_text("Deine E-Mail-Adresse ist noch nicht bestätigt.")
        back.click()
        expect(heading).to_have_text("Anmelden")

        action = f"{base}/"
        assert page.evaluate("window.sdkCalls") == [
            "register", f"verify {action}", f"verify {action}", "signOut",
            f"reset {action}", f"reset {action}", "signOut",
        ]
        assert page.url == action and "synthetic-password" not in page.content()
        assert page.locator("input").evaluate_all("(all) => all.every((input) => input.value === '')")
        assert [url for url in requests if "/api/" in url] == [f"{base}/api/auth/session"]
        assert not any("/dashboard" in url or "/assets/" in url for url in requests)


@pytest.mark.parametrize("width", (390, 1280))
def test_member_owner_and_signed_out_states_in_chromium(width, hosted):
    """#561 AC1–AC4: one browser, two synthetic identities and the real hosted server, all offline."""
    chromium = shutil.which("chromium")
    if chromium is None:
        pytest.skip("chromium not found on PATH")
    # The bundled demo data, served like an operator's snapshot: the demo itself never has a sign-in.
    demo = SnapshotSource.from_demo()
    application = hosted.app(snapshot=SnapshotSource("dir", demo._read_daily, demo._read_live), api_key="fake-key")
    client = hosted.client(application)
    hosted.decide(AccountState.APPROVED)
    sdk = {"firebase-app.js": "export const initializeApp = () => ({});", "firebase-auth.js": """
        export const inMemoryPersistence = {};
        export const initializeAuth = () => ({});
        export class GoogleAuthProvider {}
        export const browserPopupRedirectResolver = {};
        export async function signInWithEmailAndPassword(auth, email) {
            const subject = "synthetic-" + email.split("@")[0];
            return { user: { emailVerified: true, getIdToken: async () => "test.id." + subject } };
        }
        export async function signOut() {}
    """}
    requests, errors = [], []
    logout_fails = False

    def respond(route):
        """Replay every request in the in-process host, whose client keeps this browser's cookies."""
        request = route.request
        url = request.url
        requests.append(url)
        if url.startswith("https://www.gstatic.com/firebasejs/13.5.1/"):
            route.fulfill(content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"},
                          body=sdk[url.rsplit("/", 1)[-1]])
        elif not url.startswith(_ORIGIN):
            route.abort()
        elif logout_fails and url.endswith("/api/auth/logout"):
            route.fulfill(status=500, content_type="application/json", body="{}")
        else:
            headers = {name: value for name, value in request.headers.items()
                       if name in ("content-type", "x-csrf-token")}
            if request.method == "POST":
                headers["origin"] = _ORIGIN
            response = client.request(request.method, url, headers=headers, content=request.post_data_buffer,
                                      follow_redirects=False)
            route.fulfill(status=response.status_code, body=response.content,
                          headers={"content-type": response.headers.get("content-type", "text/plain")})

    def private_requests():
        """List every request beyond the public page and its session routes."""
        return [url for url in requests
                if "/dashboard" in url or "/assets/" in url or ("/api/" in url and "/api/auth/" not in url)]

    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            page = browser.new_page(viewport={"width": width, "height": 844 if width == 390 else 800})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", respond)
            heading = page.locator("#auth-heading")
            status = page.locator("#auth-message")
            logout = page.locator("#auth-logout")
            view_heading = page.locator("#view h1")
            sign_out = page.locator("#sign-out")

            def sign_in(account):
                """Sign one synthetic account in through the e-mail form."""
                expect(page.locator("#auth-submit")).to_be_enabled()
                page.locator("#auth-email").fill(f"{account}@example.test")
                page.locator("#auth-password").fill("synthetic-password")
                page.locator("#auth-password").press("Enter")

            def tab(visibility):
                """Report a tab change, which headless Chromium does not do by itself."""
                page.evaluate("""(value) => {
                    Object.defineProperty(document, "visibilityState", { get: () => value, configurable: true });
                    document.dispatchEvent(new Event("visibilitychange"));
                }""", visibility)

            # An approved member with a pasted private address gets the own, empty area and nothing of the owner.
            page.goto(f"{_ORIGIN}/#/depot/risiko")
            sign_in("member")
            expect(heading).to_have_text("Mein Bereich")
            expect(heading).to_be_focused()
            expect(page.get_by_text("Dein Bereich ist noch leer.")).to_be_visible()
            assert page.url == f"{_ORIGIN}/"
            expect(page.get_by_role("button")).to_have_count(1)
            _check_layout(page, (heading, logout))
            assert private_requests() == []
            page.keyboard.press("Tab")
            expect(logout).to_be_focused()
            tab("hidden")
            expect(logout).to_be_hidden()
            expect(logout).not_to_be_focused()
            tab("visible")
            expect(logout).to_be_visible()
            expect(heading).to_be_focused()
            page.keyboard.press("Tab")
            page.keyboard.press("Enter")
            expect(heading).to_have_text("Anmelden")
            expect(heading).to_be_focused()
            expect(status).to_have_text("Du bist abgemeldet.")
            expect(page.locator("#auth-account")).to_be_hidden()

            # The owner opens the dashboard, loses it while away and keeps the place on return.
            page.goto(f"{_ORIGIN}/#/depot")
            sign_in("owner")
            page.wait_for_url(f"{_ORIGIN}/dashboard#/depot")
            expect(view_heading).to_have_text("Depot")
            expect(view_heading).to_be_focused()
            expect(page.locator("#status")).not_to_have_text("Datenstand wird geladen …")
            expect(page.locator(".treemap, #view svg").first).to_be_visible()
            expect(page.locator("#refresh")).to_be_hidden()
            expect(page.locator("#refresh-status")).to_be_hidden()
            expect(page.locator("#refresh-note")).to_have_text(
                "Online nur zum Lesen. Aktualisiert wird jede Nacht."
            )
            _check_layout(page, (sign_out, page.locator("#theme-toggle")))
            page.evaluate("scrollTo(0, 200)")
            scrolled = page.evaluate("scrollY")
            assert scrolled > 0
            page.evaluate("document.getElementById('sheet').showModal()")
            tab("hidden")
            expect(view_heading).to_be_hidden()
            expect(page.locator("#sheet")).to_be_hidden()
            expect(page.locator("#sheet button")).not_to_be_focused()
            tab("visible")
            expect(page.locator("#sheet")).to_be_visible()
            expect(page.locator("#sheet button")).to_be_focused()
            page.keyboard.press("Escape")
            expect(view_heading).to_be_visible()
            assert page.evaluate("scrollY") == scrolled

            # A refused logout is reported as unconfirmed, with the private page already gone.
            logout_fails = True
            sign_out.click()
            gone = page.get_by_role("heading", name="Abmeldung nicht bestätigt")
            retry = page.get_by_role("button", name="Erneut abmelden")
            expect(gone).to_be_focused()
            expect(page.get_by_role("alert")).to_contain_text("nicht bestätigt")
            expect(page.locator("#view, #tabbar, #sheet")).to_have_count(0)
            _check_layout(page, (gone, retry))
            logout_fails = False
            page.keyboard.press("Tab")
            expect(retry).to_be_focused()
            page.keyboard.press("Enter")
            page.wait_for_url(f"{_ORIGIN}/")
            expect(page.locator("#auth-submit")).to_be_enabled()
            expect(heading).to_have_text("Anmelden")

            # Signed out, then a member: nothing of the owner returns and nothing keeps asking.
            requests.clear()
            sign_in("member")
            expect(heading).to_have_text("Mein Bereich")
            assert private_requests() == []
            logout.click()
            expect(heading).to_have_text("Anmelden")

            # An expired session leaves the dashboard for the sign-in page.
            sign_in("owner")
            page.wait_for_url(f"{_ORIGIN}/dashboard#/start")
            expect(view_heading).to_be_focused()
            hosted.clock.return_value = _NOW + timedelta(hours=9)
            tab("hidden")
            tab("visible")
            page.wait_for_url(f"{_ORIGIN}/#/start")
            expect(heading).to_have_text("Anmelden")
            expect(page.locator("#auth-submit")).to_be_enabled()
            expect(page.locator("#view")).to_have_count(0)
            assert errors == []
        finally:
            browser.close()


@pytest.mark.parametrize("width", (390, 1280))
def test_waiting_page_and_owner_decisions_in_chromium(width, hosted):
    """#601 AC1–AC4: two browsers with their own cookies against the real hosted app, all offline."""
    chromium = shutil.which("chromium")
    if chromium is None:
        pytest.skip("chromium not found on PATH")
    demo = SnapshotSource.from_demo()
    application = hosted.app(snapshot=SnapshotSource("dir", demo._read_daily, demo._read_live), api_key="fake-key")
    client = hosted.client(application)
    long_name = "Synthetische-Person-mit-sehr-langem-Namen " * 3 + "<img src=x>"
    hosted.profiles["synthetic-member"] = {"name": long_name}
    sdk = {"firebase-app.js": "export const initializeApp = () => ({});", "firebase-auth.js": """
        export const inMemoryPersistence = {};
        export const initializeAuth = () => ({});
        export class GoogleAuthProvider {}
        export const browserPopupRedirectResolver = {};
        export async function signInWithEmailAndPassword(auth, email) {
            const subject = "synthetic-" + email.split("@")[0];
            return { user: { emailVerified: true, getIdToken: async () => "test.id." + subject } };
        }
        export async function signOut() {}
    """}
    requests, errors = [], []

    def respond(route):
        """Replay a request with exactly the cookies the asking browser chose to send."""
        request = route.request
        url = request.url
        requests.append((request.frame.page, url))
        if url.startswith("https://www.gstatic.com/firebasejs/13.5.1/"):
            route.fulfill(content_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"},
                          body=sdk[url.rsplit("/", 1)[-1]])
            return
        if not url.startswith(_ORIGIN):
            route.abort()
            return
        client.cookies.clear()
        headers = {name: value for name, value in request.headers.items()
                   if name in ("content-type", "x-csrf-token", "cookie")}
        if request.method == "POST":
            headers["origin"] = _ORIGIN
        response = client.request(request.method, url, headers=headers, content=request.post_data_buffer,
                                  follow_redirects=False)
        answer = {"content-type": response.headers.get("content-type", "text/plain")}
        if cookies := response.headers.get_list("set-cookie"):
            answer["set-cookie"] = "\n".join(cookies)
        route.fulfill(status=response.status_code, body=response.content, headers=answer)

    def open_page(driver_browser):
        """Open the public entry in a browser profile of its own."""
        context = driver_browser.new_context(viewport={"width": width, "height": 844 if width == 390 else 800})
        context.route("**/*", respond)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{_ORIGIN}/")
        return page

    def sign_in(page, account):
        """Sign one synthetic account in through the e-mail form."""
        expect(page.locator("#auth-submit")).to_be_enabled()
        page.locator("#auth-email").fill(f"{account}@example.test")
        page.locator("#auth-password").fill("synthetic-password")
        page.locator("#auth-password").press("Enter")

    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            member, owner = open_page(browser), open_page(browser)
            heading = member.locator("#auth-heading")
            check = member.get_by_role("button", name="Status prüfen")
            sign_in(member, "member")
            expect(heading).to_have_text("Wartet auf Freigabe")
            expect(heading).to_be_focused()
            expect(member.locator("#auth-waiting-text")).to_be_visible()
            expect(member.locator("#auth-approved-text, #auth-accounts")).to_have_count(2)
            expect(member.locator("#auth-approved-text")).to_be_hidden()
            expect(member.locator("#auth-accounts")).to_be_hidden()
            _check_layout(member, (heading, check, member.locator("#auth-logout")))
            check.click()
            expect(member.locator("#auth-message")).to_have_text("Noch nicht freigegeben.")

            sign_in(owner, "owner")
            owner.wait_for_url(f"{_ORIGIN}/dashboard#/start")
            link = owner.get_by_role("link", name="Konten")
            _check_layout(owner, (link, owner.locator("#sign-out")))
            link.click()
            row = owner.locator("#accounts-list li")
            message = owner.locator("#accounts-message")
            expect(message).to_have_text("Wartet auf Freigabe: 1")
            expect(row).to_have_count(1)
            expect(row).to_contain_text("synthetic-member@example.test")
            expect(row).to_contain_text("Registriert am 01.01.2027 · wartet auf Freigabe")
            expect(row.locator("h2")).to_have_text(long_name)
            expect(row.locator("img")).to_have_count(0)
            buttons = row.get_by_role("button")
            expect(buttons).to_have_count(3)
            _check_scrolled(owner, (owner.get_by_role("link", name="Zurück"), *buttons.all()))
            # One line each: a label that breaks within its word makes the button about 60 px high.
            assert all(44 <= button.bounding_box()["height"] < 50 for button in buttons.all())

            row.get_by_role("button", name="Freigeben: synthetic-member@example.test").click()
            expect(message).to_have_text("Gespeichert: synthetic-member@example.test ist freigegeben.")
            expect(row).to_be_focused()
            check.click()
            expect(heading).to_have_text("Mein Bereich")
            expect(member.locator("#auth-approved-text")).to_be_visible()
            expect(check).to_be_hidden()

            row.get_by_role("button", name="Ablehnen: synthetic-member@example.test").click()
            expect(row).to_contain_text("abgelehnt")
            member.reload()
            expect(heading).to_have_text("Nicht freigegeben")
            _check_layout(member, (heading, check, member.locator("#auth-logout")))

            row.get_by_role("button", name="Sperren: synthetic-member@example.test").click()
            expect(row).to_contain_text("gesperrt")
            check.click()
            expect(heading).to_have_text("Anmelden")
            expect(member.locator("#auth-message")).to_have_text("Du bist abgemeldet.")
            sign_in(member, "member")
            expect(member.locator("#auth-message")).to_have_text("Dieses Konto ist gesperrt.")

            assert not [url for page, url in requests if page is member and (
                "/dashboard" in url or "/assets/" in url or ("/api/" in url and "/api/auth/" not in url))]
            assert errors == []
        finally:
            browser.close()


def test_hosted_dashboard_checks_authorization_before_startup_and_hides_on_pagehide():
    """#559 AC1/AC3: rejected startup and history restore return to a safe public path."""
    result = _run(
        """
        document.documentElement = { dataset: { hosted: "true" } };
        const listeners = {};
        const destinations = [];
        const paths = [];
        globalThis.addEventListener = (name, handler) => { listeners[name] = handler; };
        globalThis.location = {hash: "#/depot/risiko?return=https://remote.example.test", replace: (url) => destinations.push(url)};
        globalThis.fetch = async (path) => {
          paths.push(path);
          return Response.json({ authenticated: true, owner: false, csrf_token: "synthetic-proof" });
        };
        await load("app.js");
        listeners.pagehide();
        listeners.pageshow({persisted: false});
        listeners.pageshow({persisted: true});
        console.log(JSON.stringify({paths, destinations, hidden: document.body.hidden}));
        """
    )
    assert result == {
        "paths": ["/api/auth/session"], "destinations": ["/#/depot/risiko", "/#/depot/risiko"], "hidden": True,
    }


def test_hosted_dashboard_discards_startup_authorization_after_pagehide():
    """#559 AC1: a delayed owner response cannot start a hidden or restored document."""
    result = _run(
        """
        document.documentElement = { dataset: { hosted: "true" } };
        document.body.hidden = true;
        let resolveSession;
        let requestStarted;
        const requested = new Promise((resolve) => { requestStarted = resolve; });
        const listeners = {};
        const destinations = [];
        const paths = [];
        globalThis.addEventListener = (name, handler) => { listeners[name] = handler; };
        globalThis.location = {hash: "#/depot", replace: (url) => destinations.push(url)};
        globalThis.fetch = (path) => {
          paths.push(path);
          requestStarted();
          return new Promise((resolve) => { resolveSession = resolve; });
        };
        const startup = load("app.js");
        await requested;
        listeners.pagehide();
        listeners.pageshow({persisted: true});
        resolveSession(Response.json({ authenticated: true, owner: true, csrf_token: "synthetic-proof" }));
        await startup;
        console.log(JSON.stringify({paths, destinations, hidden: document.body.hidden}));
        """
    )
    assert result == {"paths": ["/api/auth/session"], "destinations": ["/#/depot"], "hidden": True}


def test_owner_account_page_keeps_names_as_text_and_leaves_with_the_session():
    """#601 AC2/AC4: decide with the browser proof, cover on a tab change and leave once refused."""
    result = _run(
        """
        const elements = {};
        document.getElementById = (id) => elements[id] ??= document.createElement("test");
        document.documentElement = { dataset: { hosted: "true" } };
        document.visibilityState = "visible";
        const requests = [], destinations = [], proofs = [];
        globalThis.location = { replace: (url) => destinations.push(url) };
        const account = { id: "a1", name: "<img src=x>", email: "a@example.test",
          created_at: "2027-01-01T12:00:00+00:00", state: "waiting" };
        let refusal = null;
        let failing = false;
        globalThis.fetch = async (path, options = {}) => {
          requests.push(`${options.method ?? "GET"} ${path}`);
          if (path === "/api/auth/session") {
            return Response.json({ authenticated: true, owner: true, csrf_token: "synthetic-proof" });
          }
          if (refusal) return Response.json({ detail: "Kein Besitzerzugriff." }, { status: refusal });
          if (options.method !== "POST") return Response.json({ accounts: [account] });
          proofs.push(options.headers["X-CSRF-Token"]);
          if (failing) return Response.json({ detail: "Nicht gespeichert." }, { status: 503 });
          account.state = "approved";
          return new Response(null, { status: 204 });
        };
        await load("auth/accounts.js");
        const list = elements["accounts-list"], message = elements["accounts-message"];
        const find = (node, tag) => (node.tag === tag ? [node] : (node.children ?? []).flatMap((c) => find(c, tag)));
        const labels = () => find(list, "button").map((button) => button.children[0].data);
        const first = { name: find(list, "h2")[0].children.map((child) => child.data), images: find(list, "img").length,
          labels: labels(), message: message.textContent };
        await find(list, "button")[0].listeners.click();
        const saved = { labels: labels(), message: message.textContent,
          focused: document.activeElement === elements["account-a1"] };
        failing = true;
        await find(list, "button")[0].listeners.click();
        const failed = message.textContent;
        const row = list.children[0];
        const tab = (visibility) => {
          document.visibilityState = visibility;
          return document.listeners.visibilitychange();
        };
        tab("hidden");
        const covered = "data-covered" in document.body.attributes;
        await tab("visible");
        const back = ["data-covered" in document.body.attributes, list.children[0] === row];
        const saving = find(list, "button")[0].listeners.click();
        tab("hidden");
        await saving;
        const away = "data-covered" in document.body.attributes;
        await tab("visible");
        refusal = 403;
        await tab("visible");
        console.log(JSON.stringify({ first, saved, failed, covered, back, away, destinations, proofs,
          left: list.children.length, posts: requests.filter((entry) => entry.startsWith("POST")) }));
        """
    )
    assert result["first"] == {
        "name": ["<img src=x>"], "images": 0, "labels": ["Freigeben", "Ablehnen", "Sperren"],
        "message": "Wartet auf Freigabe: 1",
    }
    assert result["saved"] == {
        "labels": ["Ablehnen", "Sperren"], "message": "Gespeichert: a@example.test ist freigegeben.", "focused": True,
    }
    assert result["failed"] == "Nicht gespeichert."
    assert result["covered"] is True and result["back"] == [False, True]
    assert result["away"] is True  # A decision that ends in a hidden tab keeps the names unseen.
    assert result["destinations"] == ["/"] and result["left"] == 0
    assert result["posts"] == ["POST /api/accounts/a1/approve", *["POST /api/accounts/a1/reject"] * 2]
    assert result["proofs"] == ["synthetic-proof"] * 3


@pytest.mark.parametrize(("owner", "dashboard"), [(True, True), (False, True), (True, False)])
def test_landing_resumes_only_allowed_dashboard_routes_for_the_owner(owner, dashboard):
    """#559 AC3: a remote return URL or free-form sub-area cannot control navigation."""
    result = _run(
        f"const owner = {json.dumps(owner)}, dashboard = {json.dumps(str(dashboard).lower())};\n" + """
        const { resumeView } = await load("router.js");
        const elements = {};
        document.getElementById = (id) => elements[id] ??= document.createElement("test");
        document.getElementById("auth-login").dataset = { dashboard };
        const destinations = [];
        globalThis.location = {
          hash: "#/fundamental/innerer-wert?return=https://remote.example.test",
          search: "?return=https://remote.example.test",
          pathname: "/",
          replace: (path) => destinations.push(path),
        };
        const addresses = [];
        globalThis.history = { replaceState: (state, title, url) => addresses.push(url) };
        globalThis.fetch = async () => Response.json(
          { authenticated: true, owner, account_state: "approved", csrf_token: "synthetic-proof" });
        await load("landing.js");
        const checked = ["https://remote.example.test", "#//remote.example.test", "#/depot/%2F%2Fremote.example.test",
          "#/technik/constructor", "#/berichte/random-id?secret=synthetic-value", "#/import"].map(resumeView);
        console.log(JSON.stringify({destinations, addresses, checked,
          message: document.getElementById("auth-message").textContent,
          heading: document.getElementById("auth-heading").textContent}));
        """
    )
    assert result == {
        "destinations": ["/dashboard#/fundamental/innerer-wert"] if owner and dashboard else [],
        "checked": ["#/start", "#/start", "#/depot", "#/start", "#/berichte", "#/import"],
        # Everyone else loses the private address and stays in the own, empty area.
        "addresses": [] if owner and dashboard else ["/"],
        "message": "Depot wird geöffnet …" if owner and dashboard else "",
        "heading": "Angemeldet" if owner and dashboard else "Mein Bereich",
    }


def test_router_reads_tabs_and_sub_areas_and_opens_start_for_anything_else():
    """AC1: known routes select tab and sub-area; unknown ones open Start."""
    expected = {
        "#/fundamental/innerer-wert": ["fundamental", "innerer-wert"],
        "#/technik": ["technik", None],
        "#/maerkte/DAX": ["maerkte", "DAX"],
        "#/handbuch/kursvergleich": ["handbuch", "kursvergleich"],
        "#/xyz": ["start", None],
        "": ["start", None],
        "#/": ["start", None],
        # An open tab: its view reads the second part itself.
        "#/depot/rendite": ["depot", "rendite"],
        "#/depot/risiko": ["depot", "risiko"],
        "#/depot/xyz": ["depot", "xyz"],
        "#/fundamental/xyz": ["start", None],
        # An inherited object property is not a sub-area.
        "#/technik/constructor": ["start", None],
        "#/fundamental/innerer-wert/extra": ["start", None],
    }

    result = _run(
        f"""
        const {{ parseRoute }} = await load("router.js");
        const hashes = {json.dumps(list(expected))};
        console.log(JSON.stringify(hashes.map((hash) => {{
          const {{ tab, sub }} = parseRoute(hash);
          return [tab.id, sub];
        }})));
        """
    )

    assert dict(zip(expected, result, strict=True)) == expected


def test_router_lists_the_tabs_of_the_app_with_the_streamlit_sub_areas():
    """Every tab has its route, and the sub-areas carry the names the Streamlit tabs use."""
    tabs = _run(
        """
        const { TABS, parseRoute } = await load("router.js");
        console.log(JSON.stringify(TABS.map((tab) => ({
          id: tab.id,
          subs: Object.values(tab.subs ?? {}),
          routed: parseRoute(`#/${tab.id}`).tab === tab,
        }))));
        """
    )

    assert [tab["id"] for tab in tabs] == [
        "start", "depot", "watchlist", "maerkte", "technik", "fundamental", "sentiment", "handbuch",
    ]
    assert all(tab["routed"] for tab in tabs)
    assert {tab["id"].capitalize(): tab["subs"] for tab in tabs if tab["subs"]} == {
        area: list(groups) for area, groups in TAB_GROUPS.items()
    }


def test_shell_marks_the_current_tab_and_names_the_sub_area():
    """AC1: the route selects the tab in the bar and shows the sub-area in the view."""
    navigation = _client().get("/api/analysis/navigation").json()
    result = _run(
        f"""
        const {{ showRoute }} = await load("shell.js");
        const navigation = {json.dumps(navigation)};
        globalThis.fetch = async (path) => new Response(JSON.stringify(
          path === "/api/analysis/navigation" ? navigation : {{ available: false, message: "Keine Daten" }},
        ));
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        let first;
        const show = async (hash) => {{
          showRoute(hash, tabbar, view);
          await new Promise(setImmediate);
          first ??= tabbar.children[0];
          return {{
            sameLinks: first === tabbar.children[0],
            current: tabbar.children.filter((link) => link.attributes["aria-current"] === "page")
              .map((link) => [link.attributes.href, link.children[0].data]),
            links: tabbar.children.length,
            view: JSON.stringify(view),
          }};
        }};
        console.log(JSON.stringify([
          await show("#/fundamental/innerer-wert"), await show("#/xyz"), await show("#/maerkte/DAX"),
        ]));
        """
    )
    valuation, unknown, index = result

    assert valuation["current"] == [["#/fundamental/innerer-wert", "Fundamental"]]
    assert valuation["links"] == 8
    # The bar is built once, so keyboard focus survives a route change.
    assert all(step["sameLinks"] for step in result)
    assert "Innerer Wert" in valuation["view"]
    assert "Keine Daten" in valuation["view"]
    assert unknown["current"] == [["#/start", "Start"]]
    assert "sub-area" not in unknown["view"]
    # The part after an open tab is data of its view, not a sub-area name.
    assert index["current"] == [["#/maerkte", "Märkte"]]
    assert "sub-area" not in index["view"]


def test_depot_sub_areas_link_each_other_and_an_unknown_part_opens_bestand():
    """#362, #365: every Depot area carries the three links; "Aktualisieren" files a full run."""
    result = _run(
        """
        const { showRoute } = await load("shell.js");
        const { refreshRequest } = await load("refresh.js");
        const paths = [];
        globalThis.fetch = async (path) => {
          paths.push(path);
          return new Response(JSON.stringify({ available: false, message: "Keine Daten" }));
        };
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const links = (node) => (node.tag === "a" ? [node] : (node.children ?? []).flatMap(links));
        const show = async (hash) => {
          paths.length = 0;
          showRoute(hash, tabbar, view);
          await new Promise(setImmediate);
          return {
            paths: [...paths],
            links: links(view).map((a) => [a.attributes.href, a.attributes["aria-current"] ?? null]),
            tab: tabbar.children.filter((a) => a.attributes["aria-current"]).map((a) => a.attributes.href),
            refresh: refreshRequest(hash).kind,
          };
        };
        console.log(JSON.stringify([
          await show("#/depot"), await show("#/depot/rendite"), await show("#/depot/xyz"),
          await show("#/depot/risiko"),
        ]));
        """
    )
    bestand, rendite, unknown, risiko = result

    assert bestand == unknown == {
        "paths": ["/api/depot?period=heute"],
        "links": [["#/depot", "page"], ["#/depot/rendite", None], ["#/depot/risiko", None]],
        "tab": ["#/depot"],
        "refresh": "full",
    }
    assert rendite == {
        "paths": ["/api/depot/performance"],
        "links": [["#/depot", None], ["#/depot/rendite", "page"], ["#/depot/risiko", None]],
        "tab": ["#/depot"],
        "refresh": "full",
    }
    assert risiko == {
        "paths": ["/api/depot/risk"],
        "links": [["#/depot", None], ["#/depot/rendite", None], ["#/depot/risiko", "page"]],
        "tab": ["#/depot"],
        "refresh": "full",
    }


def test_hosted_shell_redirects_report_and_import_routes_to_start():
    """#503 AC2: links to ``#/import`` and ``#/berichte`` open Start in hosted mode."""
    result = _run(
        """
        const { showRoute } = await load("shell.js");
        const replaced = [];
        globalThis.history = { replaceState: (_s, _t, url) => replaced.push(url) };
        globalThis.fetch = async () => new Response(JSON.stringify({ available: false, message: "Keine Daten" }));
        document.documentElement = { dataset: { hosted: "true" } };
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const headings = [];
        for (const hash of ["#/import", "#/berichte", "#/berichte/abc-123"]) {
          showRoute(hash, tabbar, view);
          headings.push(view.children[0].children[0].data);
        }
        const active = tabbar.children.filter((a) => a.attributes["aria-current"]).map((a) => a.attributes.href);
        console.log(JSON.stringify({ headings, replaced, active }));
        """
    )
    assert result == {
        "headings": ["Start", "Start", "Start"],
        "replaced": ["#/start", "#/start", "#/start"],
        "active": ["#/start"],
    }


def test_hosted_app_hides_refresh_skips_reports_and_keeps_read_only_note():
    """#503 AC2: hosted app hides refresh controls, never polls reports and keeps the read-only note."""
    result = _run(
        """
        const listeners = {};
        const on = (owner) => (type, listener) => { listeners[`${owner} ${type}`] = listener; };
        const element = (tag, id) => {
          const node = document.createElement(tag);
          node.addEventListener = on(id);
          return node;
        };
        const parts = Object.fromEntries(
          [
            ["nav", "tabbar"], ["main", "view"], ["p", "status"], ["button", "refresh"],
            ["p", "refresh-status"], ["p", "refresh-note"], ["button", "theme-toggle"],
            ["button", "sign-out"], ["dialog", "sheet"], ["div", "report-bar"],
            ["div", "report-removal-banner"],
          ].map(([tag, id]) => [id, element(tag, id)]),
        );
        parts.refresh.disabled = true;
        parts["refresh-status"].textContent = "stale";
        parts.sheet.close = () => {};
        document.getElementById = (id) => parts[id];
        document.querySelector = () => ({ focus: () => {} });
        document.addEventListener = on("document");
        document.documentElement = { dataset: { hosted: "true", ownerOnly: "true" } };
        globalThis.addEventListener = on("window");
        globalThis.getComputedStyle = () => ({ getPropertyValue: () => "#000" });
        globalThis.location = { hash: "#/depot", replace: () => {} };
        globalThis.history = { pushState: (_s, _t, url) => { location.hash = url; }, replaceState: () => {} };
        globalThis.scrollTo = () => {};
        globalThis.setInterval = () => 1;
        const paths = [];
        globalThis.fetch = async (path) => {
          paths.push(path);
          if (path === "/api/auth/session") {
            return Response.json({ authenticated: true, owner: true, csrf_token: "synthetic-proof" });
          }
          if (path === "/api/requests") {
            return Response.json({
              available: false,
              message: "Online nur zum Lesen. Aktualisiert wird jede Nacht.",
              notes: null,
            });
          }
          return Response.json({ available: false, message: "Keine Daten" });
        };
        await load("app.js");
        await new Promise(setImmediate);
        await new Promise(setImmediate);
        const beforeSwitch = parts["refresh-note"].textContent;
        location.hash = "#/handbuch";
        listeners["window popstate"]();
        console.log(JSON.stringify({
          refreshHidden: parts.refresh.hidden,
          refreshStatusHidden: parts["refresh-status"].hidden,
          refreshStatusText: parts["refresh-status"].textContent,
          beforeSwitch,
          afterSwitch: parts["refresh-note"].textContent,
          reportCalls: paths.filter((p) => p.includes("/reports/")),
        }));
        """
    )
    assert result == {
        "refreshHidden": True,
        "refreshStatusHidden": True,
        "refreshStatusText": "",
        "beforeSwitch": "Online nur zum Lesen. Aktualisiert wird jede Nacht.",
        "afterSwitch": "Online nur zum Lesen. Aktualisiert wird jede Nacht.",
        "reportCalls": [],
    }


def test_theme_override_beats_the_stored_choice_and_dark_is_the_default():
    """``?theme=`` wins over ``localStorage``; unknown values and blocked storage fall back."""
    cases = [
        ["", None],
        ["", "light"],
        ["?theme=dark", "light"],
        ["?theme=light", None],
        ["?theme=blau", "light"],
        ["", "blau"],
        ["", "blocked"],
        ["?theme=light", "blocked"],
    ]

    themes = _run(
        f"""
        globalThis.addEventListener = () => {{}};
        const themes = [];
        for (const [index, [search, stored]] of {json.dumps(cases)}.entries()) {{
          document.documentElement = {{ dataset: {{}} }};
          globalThis.location = {{ search }};
          const getItem = () => {{
            if (stored === "blocked") throw new Error("SecurityError");
            return stored;
          }};
          Object.defineProperty(globalThis, "localStorage", {{ value: {{ getItem }}, configurable: true }});
          await load(`boot.js?case=${{index}}`);
          themes.push(document.documentElement.dataset.theme);
        }}
        console.log(JSON.stringify(themes));
        """
    )

    assert themes == ["dark", "light", "dark", "light", "light", "dark", "dark", "light"]


def test_a_page_whose_scripts_are_gone_loads_itself_again_only_once():
    """A deploy between page and scripts must not leave a blank page, nor reload it for ever."""
    result = _run(
        """
        document.documentElement = { dataset: {} };
        const listeners = {};
        globalThis.addEventListener = (type, run, capture) => { listeners[type] = [run, capture]; };
        let type, reloads = 0;
        globalThis.location = { search: "", reload: () => { reloads += 1; } };
        Object.defineProperty(globalThis, "performance", { value: { getEntriesByType: () => [{ type }] } });
        await load("boot.js");
        const [failed, capture] = listeners.error;
        const counts = [];
        for (const [tagName, navigation] of [["IMG", "navigate"], ["SCRIPT", "navigate"], ["SCRIPT", "reload"]]) {
          type = navigation;
          failed({ target: { tagName } });
          counts.push(reloads);
        }
        // An uncaught exception reports the window, which has no tag name.
        type = "navigate";
        failed({ target: globalThis });
        counts.push(reloads);
        console.log(JSON.stringify([capture, counts]));
        """
    )

    assert result == [True, [0, 1, 1, 1]]


def test_theme_toggle_switches_and_remembers_even_with_blocked_storage():
    """The toggle flips the theme and stores it; blocked storage does not break it."""
    result = _run(
        """
        const { toggleTheme } = await load("shell.js");
        document.documentElement = { dataset: { theme: "dark" } };
        const stored = [];
        let blocked = false;
        const setItem = (key, value) => {
          if (blocked) throw new Error("QuotaExceededError");
          stored.push([key, value]);
        };
        Object.defineProperty(globalThis, "localStorage", { value: { setItem }, configurable: true });
        const themes = [];
        for (blocked of [false, false, true]) {
          toggleTheme();
          themes.push(document.documentElement.dataset.theme);
        }
        console.log(JSON.stringify({ themes, stored }));
        """
    )

    assert result == {
        "themes": ["light", "dark", "light"],
        "stored": [["theme", "light"], ["theme", "dark"]],
    }


def test_status_bar_shows_the_server_text_and_refreshes_every_minute():
    """The bar shows stand, stale reason or fetch error, and rewrites only on a change."""
    result = _run(
        """
        const { watchStatus } = await load("status.js");
        const answers = [
          { message: "Datenstand: A", stale: false },
          { message: "Datenstand: A", stale: false },
          { message: "Datenstand: A · Alter: 2 Tage · Grund: alt", stale: true },
          null,
          { message: "Datenstand: B", stale: false },
        ];
        globalThis.fetch = async () => {
          const body = answers.shift();
          if (!body) throw new TypeError("offline");
          return { ok: true, status: 200, headers: new Map(), text: async () => JSON.stringify(body) };
        };
        let tick;
        let every;
        globalThis.setInterval = (callback, interval) => { tick = callback; every = interval; };
        let text = "";
        let writes = 0;
        const node = {
          className: "",
          get textContent() { return text; },
          set textContent(value) { text = value; writes += 1; },
        };
        const seen = [];
        const note = () => seen.push([text, node.className, writes]);
        await watchStatus(node);
        note();
        while (answers.length) {
          await tick();
          note();
        }
        console.log(JSON.stringify({ seen, every }));
        """
    )

    assert result == {
        "every": 60_000,
        "seen": [
            ["Datenstand: A", "", 1],
            ["Datenstand: A", "", 1],
            ["Datenstand: A · Alter: 2 Tage · Grund: alt", "stale", 2],
            ["Der Server ist nicht erreichbar.", "stale", 3],
            ["Datenstand: B", "", 4],
        ],
    }


def test_status_bar_toggles_area_details_lines():
    """#467: area-age details stay hidden without lines and update only when changed."""
    result = _run(
        """
        const { showStatus } = await load("status.js");
        const answers = [
          { message: "Datenstand: A", stale: true, area_lines: ["Depot: 23.10.2026, 12:00 UTC", "Analyse: 28.10.2026, 11:59 UTC"] },
          { message: "Datenstand: A", stale: true, area_lines: ["Depot: 23.10.2026, 12:00 UTC", "Analyse: 28.10.2026, 11:59 UTC"] },
          { message: "Datenstand: B", stale: false, area_lines: [] },
        ];
        globalThis.fetch = async () => ({
          ok: true, status: 200, headers: new Map(), text: async () => JSON.stringify(answers.shift()),
        });
        const node = document.createElement("p");
        const details = document.createElement("details");
        details.hidden = true;
        details.open = true;
        const list = document.createElement("ul");
        list.dataset = {};
        let writes = 0;
        const origReplace = list.replaceChildren.bind(list);
        list.replaceChildren = (...items) => { writes += 1; return origReplace(...items); };
        details.querySelector = () => list;
        const seen = [];
        for (let i = 0; i < 3; i += 1) {
          await showStatus(node, details);
          seen.push([details.hidden, details.open, list.children.map((li) => li.children.map((c) => c.data).join("")), writes]);
        }
        console.log(JSON.stringify(seen));
        """
    )

    assert result == [
        [False, True, ["Depot: 23.10.2026, 12:00 UTC", "Analyse: 28.10.2026, 11:59 UTC"], 1],
        [False, True, ["Depot: 23.10.2026, 12:00 UTC", "Analyse: 28.10.2026, 11:59 UTC"], 1],
        [True, False, [], 2],
    ]


# Fake timers and a fake /api/version for ``watchVersion``: ``tick`` fires the interval once.
VERSION_HARNESS = """
const { watchVersion } = await load("version.js");
let callback = null;
let every;
globalThis.setInterval = (run, interval) => { callback = run; every = interval; return 7; };
const cleared = [];
globalThis.clearInterval = (timer) => { cleared.push(timer); callback = null; };
const flush = () => new Promise((resolve) => setImmediate(resolve));
const tick = async () => { await callback?.(); await flush(); };
const response = (version) => (
  { ok: true, status: 200, headers: new Map(), text: async () => JSON.stringify({ code_version: version }) }
);
let reloads = 0;
"""


def test_changed_version_reloads_exactly_once():
    """AC3: an unchanged version keeps the page, a changed one reloads it once."""
    result = _run(
        VERSION_HARNESS
        + """
        // The server is down for the first and third request.
        const answers = [null, "1", null, "1", "2", "3"];
        globalThis.fetch = async () => {
          const version = answers.shift();
          if (version === null) throw new TypeError("offline");
          return response(version);
        };
        watchVersion(() => { reloads += 1; });
        await flush();
        const counts = [reloads];
        for (let i = 0; i < 6; i += 1) {
          await tick();
          counts.push(reloads);
        }
        console.log(JSON.stringify({ counts, every, cleared, unused: answers }));
        """
    )

    assert result == {
        "counts": [0, 0, 0, 0, 1, 1, 1],
        "every": 60_000,
        "cleared": [7],
        "unused": ["3"],
    }


def test_a_page_restored_with_old_files_reloads_at_its_first_answer():
    """A page of an earlier deploy has no earlier answer to compare with, only its own files."""
    result = _run(
        VERSION_HARNESS
        + """
        const answer = (assets) => async () => (
          { ok: true, status: 200, headers: new Map(), text: async () => JSON.stringify({ assets }) }
        );
        const counts = [];
        for (const [server, page] of [["b", "a"], ["b", "b"], ["b", undefined]]) {
          reloads = 0;
          globalThis.fetch = answer(server);
          watchVersion(() => { reloads += 1; }, 1000, page);
          await flush();
          await tick();
          counts.push(reloads);
        }
        console.log(JSON.stringify(counts));
        """
    )

    assert result == [1, 0, 0]


def test_two_slow_version_answers_reload_only_once():
    """Requests that overlap and both see the new version still reload once."""
    result = _run(
        VERSION_HARNESS
        + """
        const open = [];
        globalThis.fetch = () => new Promise((resolve) => open.push((v) => resolve(response(v))));
        watchVersion(() => { reloads += 1; });
        open.shift()("1");
        await flush();
        const run = callback;
        const pending = [run(), run()];
        for (const answer of open) answer("2");
        await Promise.all(pending);
        console.log(JSON.stringify(reloads));
        """
    )

    assert result == 1


def test_sheet_opens_once_replaces_its_content_and_closes():
    """The sheet shows title and nodes from the top; opening an open sheet only replaces them."""
    result = _run(
        """
        const { openSheet, closeSheet } = await load("sheet.js");
        const calls = [];
        const sheet = {
          open: false,
          scrolled: 0,
          showModal() { calls.push("show"); this.open = true; },
          close() { calls.push("close"); this.open = false; },
          // Like the browser: the position survives closing and cannot be set while closed.
          get scrollTop() { return this.scrolled; },
          set scrollTop(value) { if (this.open) this.scrolled = value; },
        };
        const title = { textContent: "" };
        const body = document.createElement("div");
        document.getElementById = (id) => ({ sheet, "sheet-title": title, "sheet-body": body })[id];
        openSheet("Erste", "alt");
        sheet.scrollTop = 900;
        openSheet("Zweite", "neu", "noch eins");
        const shown = [title.textContent, body.children.map((node) => node.data)];
        const scrolled = [sheet.scrollTop];
        sheet.scrollTop = 900;
        closeSheet();
        openSheet("Dritte");
        scrolled.push(sheet.scrollTop);
        console.log(JSON.stringify({ shown, scrolled, calls }));
        """
    )

    assert result == {
        "shown": ["Zweite", ["neu", "noch eins"]],
        "scrolled": [0, 0],
        "calls": ["show", "close", "show"],
    }


def test_app_routes_link_taps_without_reload_and_wires_sheet_theme_and_refresh():
    """Internal links use ``pushState`` (iOS home screen), back re-renders, the backdrop closes, a done run reloads."""
    result = _run(
        """
        const listeners = {};
        const on = (owner) => (type, listener) => { listeners[`${owner} ${type}`] = listener; };
        const element = (tag, id) => {
          const node = document.createElement(tag);
          node.addEventListener = on(id);
          return node;
        };
        const parts = Object.fromEntries(
          [
            ["nav", "tabbar"], ["main", "view"], ["p", "status"], ["button", "refresh"], ["p", "refresh-status"], ["p", "refresh-note"],
            ["button", "theme-toggle"], ["dialog", "sheet"],
          ]
            .map(([tag, id]) => [id, element(tag, id)]),
        );
        let closed = 0;
        parts.sheet.close = () => { closed += 1; };
        const meta = {};
        document.getElementById = (id) => parts[id];
        document.querySelector = () => meta;
        document.addEventListener = on("document");
        document.documentElement = { dataset: { theme: "dark" } };
        globalThis.addEventListener = on("window");
        globalThis.getComputedStyle = () => ({
          getPropertyValue: () => (document.documentElement.dataset.theme === "dark" ? " #000" : " #fff"),
        });
        globalThis.location = { hash: "#/depot" };
        const pushed = [];
        globalThis.history = { pushState: (state, title, url) => { pushed.push(url); location.hash = url; } };
        globalThis.scrollTo = () => {};
        Object.defineProperty(globalThis, "localStorage", { value: { setItem() {} }, configurable: true });
        globalThis.fetch = () => new Promise(() => {});
        globalThis.setInterval = () => 1;
        await load("app.js");

        const current = () => parts.tabbar.children.find((link) => link.attributes["aria-current"]).attributes.href;
        const tap = (href, keys = {}) => {
          let prevented = false;
          const link = href && { getAttribute: () => href };
          listeners["document click"]({
            target: { closest: () => link }, preventDefault: () => { prevented = true; }, ...keys,
          });
          return prevented;
        };
        const steps = [["start", current(), meta.content]];
        steps.push(["outside a link", tap(null)]);
        steps.push(["with a modifier key", tap("#/technik", { metaKey: true }), current()]);
        steps.push(["tap", tap("#/technik"), current()]);
        steps.push(["same tab again", tap("#/technik"), current()]);
        location.hash = "#/sentiment";
        listeners["window popstate"]();
        steps.push(["back", current()]);
        closed = 0;
        listeners["sheet click"]({ target: {} });
        listeners["sheet click"]({ target: parts.sheet });
        steps.push(["backdrop", closed]);
        listeners["theme-toggle click"]();
        steps.push(["toggle", document.documentElement.dataset.theme, meta.content]);

        // A finished run renews data stand and view, but leaves an open sheet alone.
        const paths = [];
        globalThis.fetch = async (path) => {
          paths.push(path);
          return new Response(JSON.stringify({ id: "a", label: "fertig", final: true, reload: true }));
        };
        globalThis.setTimeout = (run) => setImmediate(run);
        closed = 0;
        const heading = parts.view.children[0];
        await listeners["refresh click"]();
        steps.push(["run done", paths.includes("/api/status"), parts.view.children[0] !== heading, closed]);

        // The handbook does not depend on the run: the reader keeps the place.
        tap("#/handbuch/macd");
        paths.length = 0;
        const page = parts.view.children[0];
        await listeners["refresh click"]();
        steps.push(["run done in the handbook", paths.includes("/api/status"), parts.view.children[0] === page]);
        console.log(JSON.stringify({ steps, pushed }));
        """
    )

    assert result == {
        "steps": [
            ["start", "#/depot", "#000"],
            ["outside a link", False],
            ["with a modifier key", False, "#/depot"],
            ["tap", True, "#/technik"],
            ["same tab again", True, "#/technik"],
            ["back", "#/sentiment"],
            ["backdrop", 1],
            ["toggle", "light", "#fff"],
            ["run done", True, True, 0],
            ["run done in the handbook", True, True],
        ],
        "pushed": ["#/technik", "#/handbuch/macd"],
    }


def _ci_colours(node: object, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str]]:
    """List every colour string of ``ci.json`` with the keys leading to it."""
    if isinstance(node, str):
        return [(path, node)] if node.startswith(("#", "rgb")) else []
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else []
    return [found for key, child in items for found in _ci_colours(child, (*path, str(key)))]


def _token_blocks(css: str) -> tuple[dict[str, str], dict[str, str]]:
    """Split ``tokens.css`` into the variables of the dark and the light block."""
    blocks = dict(re.findall(r"^(:root[^ ]*) \{\n(.*?)\n\}", css, re.MULTILINE | re.DOTALL))
    assert list(blocks) == [":root", ':root[data-theme="light"]']
    dark, light = (dict(re.findall(r"--([\w-]+): (.+);", body)) for body in blocks.values())
    return dark, light


def test_tokens_css_has_every_ci_colour_in_a_dark_and_a_light_block():
    """AC2: each colour of ``ci.json`` is a variable in the block(s) of its mode."""
    response = _client().get("/static/tokens.css")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    dark, light = _token_blocks(response.text)

    colours = _ci_colours(CI["color"])
    for mode, block, other in (("dark", dark, "light"), ("light", light, "dark")):
        wanted = [value for path, value in colours if not {other, f"returns_{other}"} & set(path)]
        counts = [value for name, value in block.items() if value.startswith(("#", "rgb"))]
        assert sorted(counts) == sorted(wanted), mode
    # Both blocks offer the same names; only the accent for dark surfaces has no light twin.
    colour_names = [
        {name for name, value in block.items() if value.startswith(("#", "rgb"))}
        for block in (dark, light)
    ]
    assert colour_names[0] - colour_names[1] == {"neutral-forest-on-dark"}
    assert colour_names[1] <= colour_names[0]

    neutral = CI["color"]["neutral"]
    assert dark["neutral-page"] == neutral["dark"]["page"]
    assert light["neutral-page"] == neutral["light"]["page"]
    assert dark["categorical-1"] == CI["color"]["categorical"]["dark"][0]["hex"]
    assert light["diverging-returns-1"] == CI["color"]["diverging"]["returns_light"][0]
    # ``forest_dark`` is a darker green of the brand, not the dark-mode value of ``forest``.
    assert light["brand-forest-dark"] == CI["color"]["brand"]["forest_dark"]["hex"]


def test_stylesheet_uses_only_defined_variables():
    """A misspelled ``var(--…)`` would silently drop the colour in the browser."""
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    dark, _ = _token_blocks(_client().get("/static/tokens.css").text)
    defined = set(dark) | set(re.findall(r"--([\w-]+):", css))

    assert set(re.findall(r"var\(--([\w-]+)", css)) - defined == set()


def test_manifest_names_depot_standalone_with_existing_icons():
    """AC4: name "Depot", standalone, theme colours from ``ci.json`` and 192/512 icons."""
    client = _client()
    response = client.get("/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()

    assert manifest["name"] == manifest["short_name"] == "Depot"
    assert manifest["display"] == "standalone"
    page = CI["color"]["neutral"]["dark"]["page"]
    assert manifest["theme_color"] == manifest["background_color"] == page
    icons = {icon["sizes"]: icon["src"] for icon in manifest["icons"]}
    assert set(icons) == {"any", "192x192", "512x512"}
    assert client.get(icons["any"]).headers["content-type"].startswith("image/svg+xml")
    for size, source in [(192, icons["192x192"]), (512, icons["512x512"]),
                         (180, "/static/icons/apple-touch-icon.png")]:
        png = client.get(source)
        assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", png.content[16:24]) == (size, size)


def test_index_links_resolve_and_repeat_the_dark_page_colour():
    """Every file the page loads exists; the static ``theme-color`` follows ``ci.json``."""
    client = _client()
    html = client.get("/").text

    links = re.findall(r'(?:href|src)="(/[^"]+)"', html)
    assert {link.rpartition("/")[2] for link in links} >= {"tokens.css", "app.css", "app.js", "manifest.webmanifest"}
    assert {link: client.get(link).status_code for link in links} == dict.fromkeys(links, 200)
    assert f'<meta name="theme-color" content="{CI["color"]["neutral"]["dark"]["page"]}">' in html


def test_ci_font_is_served_by_the_app_itself():
    """The free font of the ``ci.json`` stack is preloaded and declared from one local WOFF2 file."""
    client = _client()
    page = client.get("/").text
    [stylesheet] = re.findall(r'"(/assets/[^"]+/app\.css)"', page)
    css = client.get(stylesheet).text
    name = CI["typography"]["font_family"]["web_fallback"]
    [source] = (urljoin(stylesheet, url) for url in re.findall(r'url\("([^"]+)"\)', css))

    assert f'font-family: "{name}"' in css
    assert f'rel="preload" href="{source}"' in page
    font = client.get(source)
    assert font.status_code == 200 and font.content[:4] == b"wOF2"
    assert client.get("/static/fonts/OFL-Questrial.txt").status_code == 200


def test_generated_documents_revalidate_like_static_files():
    """``tokens.css`` and the manifest answer 304 to their ``ETag`` and are never reused blindly."""
    client = _client()
    for path in ("/static/tokens.css", "/manifest.webmanifest"):
        first = client.get(path)
        etag = first.headers["etag"]
        second = client.get(path, headers={"If-None-Match": etag})

        assert first.headers["cache-control"] == second.headers["cache-control"] == "no-cache"
        assert (second.status_code, second.content) == (304, b"")
        assert client.get(path, headers={"If-None-Match": '"old"'}).status_code == 200
