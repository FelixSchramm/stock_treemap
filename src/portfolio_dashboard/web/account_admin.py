"""The owner's page for approving accounts.

``AppAuth.install`` guards the page, its script and its API like every route that is not listed as public.
The hosted app alone registers it; without sign-in there is nothing to approve.
"""

from html import escape

from fastapi import FastAPI, Request
from starlette._utils import get_route_path
from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles

from portfolio_dashboard.identity.config import HostedProductSettings
from portfolio_dashboard.web.tokens import MODES

# The public sign-in bundle lacks these two; a host without a dataset serves no other static files.
_FILES = ("js/auth/accounts.js", "js/dom.js")


def install_account_page(app: FastAPI, static: StaticFiles, settings: HostedProductSettings) -> None:
    """Register the owner page and the modules only this page needs.

    :param app: Hosted application whose session layer requires the owner for these routes.
    :param static: Static file server with its containment checks.
    :param settings: Branding of the hosted product.
    """
    theme = settings.browser.theme if settings.browser.theme in MODES else "dark"
    name = escape(settings.browser.display_name)

    @app.get("/accounts")
    def account_page() -> HTMLResponse:
        """Serve the empty frame; the script loads the accounts from the owner API."""
        return HTMLResponse(f"""<!doctype html>
<html lang="de" data-theme="{theme}" data-hosted="true">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="color-scheme" content="{theme}">
  <meta name="robots" content="noindex, nofollow">
  <meta name="referrer" content="no-referrer">
  <link rel="stylesheet" href="/static/tokens.css">
  <link rel="stylesheet" href="/static/app.css">
  <link rel="stylesheet" href="/static/auth.css">
  <script type="module" src="/static/js/auth/accounts.js"></script>
  <title>Konten freigeben · {name}</title>
</head>
<body>
  <main class="accounts-page">
    <a class="auth-link" href="/">Zurück</a>
    <h1>Konten freigeben</h1>
    <p id="accounts-message" role="status">Konten werden geladen …</p>
    <ul class="accounts" id="accounts-list"></ul>
    <noscript>Für diese Seite ist JavaScript erforderlich.</noscript>
  </main>
</body>
</html>""")

    async def owner_file(request: Request) -> Response:
        """Serve one exact module through Starlette's containment checks."""
        return await static.get_response(get_route_path(request.scope).removeprefix("/static/"), request.scope)

    for path in _FILES:
        app.add_api_route(f"/static/{path}", owner_file, methods=["GET"])
