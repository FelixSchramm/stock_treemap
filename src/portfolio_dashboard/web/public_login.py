"""Host branding and exact public routes for the hosted sign-in page."""

import re
from html import escape

from fastapi import FastAPI, Request
from starlette._utils import get_route_path
from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles

from portfolio_dashboard.identity.config import HostedProductSettings
from portfolio_dashboard.web.tokens import MODES

_ICON = "icons/icon.svg"
_FILES = {
    _ICON, "icons/google-g.png", "fonts/GoogleSans-Medium.woff2",
    "fonts/Questrial-Regular.woff2", "app.css", "auth.css", "js/api.js",
    "js/router.js", "js/landing.js", "js/auth/firebase.js", "js/auth/session.js", "js/auth/login.js",
}


def install_public_login(
    app: FastAPI, static: StaticFiles, settings: HostedProductSettings, *, dashboard: bool,
    owner_only: bool = False,
) -> frozenset[tuple[str, str]]:
    """Register the landing page and only the static files its browser modules need."""
    product = settings.browser
    logo = _ICON
    if re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:svg|png|webp)", product.logo):
        candidate = "icons/" + product.logo
        if static.lookup_path(candidate)[1] is not None:
            logo = candidate
    theme = product.theme if product.theme in MODES else "dark"
    name = escape(product.display_name)
    intro = escape(product.intro or "Melde dich an, um auf deinen Bereich zuzugreifen.")
    sign_in = escape(product.sign_in_label or "Mit E-Mail anmelden")
    empty_area = escape(product.empty_area_text or "Dein Bereich ist noch leer.")
    project = escape(product.provider_project)
    api_key = escape(product.provider_api_key)
    # Provider action pages link back here. Only the configured public origin may be that target.
    return_url = escape(f"{settings.origin}/")
    dashboard_flag = "true" if dashboard else "false"
    owner_only_attr = ' data-owner-only="true"' if owner_only else ""
    register_hidden = " hidden" if owner_only else ""

    @app.get("/")
    def public_shell() -> HTMLResponse:
        """Serve the branded public entry with a browser-only provider configuration."""
        return HTMLResponse(f"""<!doctype html>
<html lang="de" data-theme="{theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="color-scheme" content="{theme}">
  <meta name="referrer" content="no-referrer">
  <link rel="icon" href="/static/{logo}">
  <link rel="stylesheet" href="/static/tokens.css">
  <link rel="stylesheet" href="/static/app.css">
  <link rel="stylesheet" href="/static/auth.css">
  <script type="module" src="/static/js/landing.js"></script>
  <title>{name}</title>
</head>
<body>
  <main class="auth-page">
    <header class="auth-brand">
      <img src="/static/{logo}" width="72" height="72" alt="">
      <h1>{name}</h1>
      <p>{intro}</p>
    </header>
    <section class="auth-panel" aria-labelledby="auth-heading" id="auth-login"
      data-project="{project}" data-api-key="{api_key}" data-return-url="{return_url}"
      data-dashboard="{dashboard_flag}"{owner_only_attr}>
      <h2 id="auth-heading" tabindex="-1">Anmelden</h2>
      <div id="auth-actions">
        <button class="auth-button auth-google" id="auth-google" type="button" disabled>
          <img src="/static/icons/google-g.png" width="18" height="18" alt="">Mit Google anmelden
        </button>
        <p class="auth-divider">oder</p>
        <form id="auth-form" method="post">
          <label for="auth-email">E-Mail-Adresse</label>
          <input id="auth-email" name="username" type="email" autocomplete="username"
            autocapitalize="none" spellcheck="false" required>
          <label for="auth-password">Passwort</label>
          <input id="auth-password" name="password" type="password" autocomplete="current-password" required>
          <button class="auth-button auth-submit" id="auth-submit" type="submit" disabled>{sign_in}</button>
        </form>
        <div class="auth-links">
          <button class="auth-link" id="auth-forgot" type="button" disabled>Passwort vergessen?</button>
          <button class="auth-link" id="auth-register" type="button" disabled{register_hidden}>Konto erstellen</button>
        </div>
      </div>
      <form class="auth-view" id="auth-register-form" method="post" novalidate hidden>
        <label for="auth-new-email">E-Mail-Adresse</label>
        <input id="auth-new-email" name="username" type="email" autocomplete="username"
          autocapitalize="none" spellcheck="false" required aria-describedby="auth-new-email-error">
        <p class="auth-error" id="auth-new-email-error"></p>
        <label for="auth-new-password">Neues Passwort</label>
        <input id="auth-new-password" name="password" type="password" autocomplete="new-password" required
          aria-describedby="auth-new-password-rule auth-new-password-error">
        <p class="auth-hint" id="auth-new-password-rule">Mindestens 6 Zeichen.</p>
        <p class="auth-error" id="auth-new-password-error"></p>
        <label for="auth-new-repeat">Passwort wiederholen</label>
        <input id="auth-new-repeat" type="password" autocomplete="new-password" required
          aria-describedby="auth-new-repeat-error">
        <p class="auth-error" id="auth-new-repeat-error"></p>
        <button class="auth-button auth-submit" id="auth-register-submit" type="submit">Konto erstellen</button>
        <button class="auth-button auth-secondary" id="auth-register-cancel" type="button">Abbrechen</button>
      </form>
      <div class="auth-view" id="auth-pending" hidden>
        <p>Öffne den Bestätigungslink aus der E-Mail und melde dich danach erneut an. Keine E-Mail da
          oder der Link abgelaufen? Sende sie erneut.</p>
        <p class="auth-address" id="auth-pending-email"></p>
        <button class="auth-button auth-submit" id="auth-resend" type="button">E-Mail erneut senden</button>
        <button class="auth-button auth-secondary" id="auth-back" type="button">Zur Anmeldung</button>
      </div>
      <form class="auth-view" id="auth-recovery-form" method="post" novalidate hidden>
        <p>Du erhältst per E-Mail einen Link für ein neues Passwort. Ist ein Link abgelaufen,
          fordere hier einen neuen an.</p>
        <label for="auth-recovery-email">E-Mail-Adresse</label>
        <input id="auth-recovery-email" name="username" type="email" autocomplete="username"
          autocapitalize="none" spellcheck="false" required aria-describedby="auth-recovery-email-error">
        <p class="auth-error" id="auth-recovery-email-error"></p>
        <button class="auth-button auth-submit" id="auth-recovery-submit" type="submit">Link anfordern</button>
        <button class="auth-button auth-secondary" id="auth-recovery-cancel" type="button">Abbrechen</button>
      </form>
      <div class="auth-view" id="auth-account" hidden>
        <p id="auth-approved-text">{empty_area}</p>
        <p id="auth-waiting-text" hidden>Dein Konto wartet auf die Freigabe durch den Betreiber. Bis dahin
          siehst du keine Daten.</p>
        <p id="auth-rejected-text" hidden>Deine Anfrage wurde nicht freigegeben. Hältst du das für ein
          Versehen, wende dich an den Betreiber.</p>
        <button class="auth-button auth-submit" id="auth-check" type="button" hidden>Status prüfen</button>
        <a class="auth-button auth-secondary" id="auth-accounts" href="/accounts" hidden>Konten freigeben</a>
        <button class="auth-button auth-secondary" id="auth-logout" type="button">Abmelden</button>
      </div>
      <p id="auth-message" class="auth-message" role="status">Anmeldung wird geladen …</p>
      <button class="auth-button auth-secondary" id="auth-logout-retry" type="button" hidden>Erneut abmelden</button>
      <noscript>Für die Anmeldung ist JavaScript erforderlich.</noscript>
    </section>
  </main>
</body>
</html>""")

    async def public_file(request: Request) -> Response:
        """Keep Starlette's containment checks for the exact public bundle paths."""
        return await static.get_response(get_route_path(request.scope).removeprefix("/static/"), request.scope)

    paths = {f"/static/{name}" for name in _FILES | {logo}}
    for path in sorted(paths):
        app.add_api_route(path, public_file, methods=["GET"])
    return frozenset(("GET", path) for path in paths | {"/", "/static/tokens.css"})
