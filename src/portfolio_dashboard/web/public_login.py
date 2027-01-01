"""Host branding and exact public routes for the hosted sign-in page."""

import re
from html import escape

from fastapi import FastAPI, Request
from starlette._utils import get_route_path
from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles

from portfolio_dashboard.identity.config import BrowserProductSettings
from portfolio_dashboard.web.tokens import MODES

_ICON = "icons/icon.svg"
_FILES = {
    _ICON, "icons/google-g.png", "fonts/GoogleSans-Medium.woff2",
    "fonts/Questrial-Regular.woff2", "app.css", "auth.css", "js/api.js",
    "js/router.js", "js/landing.js", "js/auth/firebase.js", "js/auth/session.js", "js/auth/login.js",
}


def install_public_login(
    app: FastAPI, static: StaticFiles, product: BrowserProductSettings, *, dashboard: bool,
) -> frozenset[tuple[str, str]]:
    """Register the landing page and only the static files its browser modules need."""
    logo = _ICON
    if re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:svg|png|webp)", product.logo):
        candidate = "icons/" + product.logo
        if static.lookup_path(candidate)[1] is not None:
            logo = candidate
    theme = product.theme if product.theme in MODES else "dark"
    name = escape(product.display_name)
    intro = escape(product.intro or "Behalte dein Depot, seine Entwicklung und die Märkte im Blick.")
    sign_in = escape(product.sign_in_label or "Mit E-Mail anmelden")
    project = escape(product.provider_project)
    api_key = escape(product.provider_api_key)
    dashboard_flag = "true" if dashboard else "false"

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
      data-project="{project}" data-api-key="{api_key}" data-dashboard="{dashboard_flag}">
      <h2 id="auth-heading">Anmelden</h2>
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
      </div>
      <p id="auth-message" class="auth-message" role="status">Anmeldung wird geladen …</p>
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
