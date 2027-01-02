"""Probe the hosted app anonymously from the calculation worker."""

import argparse
import sqlite3
import ssl
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from zoneinfo import ZoneInfo

from portfolio_dashboard.backend import alerts, store
from portfolio_dashboard.backend.lock import backend_lock
from portfolio_dashboard.backend.settings import load_db_path
from portfolio_dashboard.identity.config import IdentityConfigError, _https_origin

_SLOW_SECONDS = 2
_TIMEOUT_SECONDS = 5
_BODY_LIMITS = {"/health": 3, "/": 8192}
_PRIVATE_API = (
    "/api/status", "/api/start", "/api/depot", "/api/depot/performance", "/api/depot/risk",
    "/api/watchlist", "/api/markets", "/api/companies", "/api/analysis/navigation", "/api/valuation", "/api/handbook",
)
_MESSAGES = {
    "PRIVATE_OPEN": "Eine private Route ist ohne Anmeldung zugänglich.",
    "TLS_INVALID": "Die HTTPS-Verbindung konnte nicht verifiziert werden.",
    "CACHE_POLICY": "Eine Antwort verletzt die Cache-Regeln.",
    "PRIVATE_STATUS": "Eine private Route meldet einen unerwarteten Status.",
    "UNREACHABLE": "Die Hosted-App ist nicht erreichbar.",
    "HEALTH_INVALID": "Die Zustandsprüfung liefert keine gültige Antwort.",
    "SIGN_IN_INVALID": "Die Anmeldeseite liefert keine gültige Antwort.",
    "SLOW_RESPONSE": "Mindestens eine Anfrage überschreitet zwei Sekunden.",
}


class _Parser(argparse.ArgumentParser):
    """Keep parser errors independent of the supplied arguments."""

    def error(self, message: str) -> None:
        """Report a fixed error because argparse diagnostics can echo a URL."""
        self.exit(2, "INVALID_ARGUMENTS Die Prüfung erwartet eine HTTPS-Adresse.\n")


def _check(authority: str) -> list[str]:
    """Return distinct finding codes in severity order for a validated HTTPS authority."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    findings = set()
    for path in ("/health", "/", "/dashboard", *_PRIVATE_API):
        started = monotonic()
        connected = False
        try:
            with closing(HTTPSConnection(authority, timeout=_TIMEOUT_SECONDS, context=context)) as connection:
                connection.connect()
                connected = True
                # The low-level connection performs exactly one GET and has no cookie jar or redirect handling.
                connection.request("GET", path)
                with connection.getresponse() as response:
                    status = response.status
                    headers = response.headers
                    # In particular, never read the body of an unexpectedly accessible private route.
                    body = response.read(_BODY_LIMITS[path]) if status == 200 and path in _BODY_LIMITS else b""
        except ssl.SSLError:
            findings.add("TLS_INVALID")
            continue
        except TimeoutError:
            findings.add("SLOW_RESPONSE" if connected else "UNREACHABLE")
            continue
        except (OSError, HTTPException):
            findings.add("UNREACHABLE")
            continue

        if status in {502, 503, 504}:
            # The platform proxy answers for a stopped app, so its headers and speed say nothing about the app.
            findings.add("UNREACHABLE")
            continue
        if monotonic() - started > _SLOW_SECONDS:
            findings.add("SLOW_RESPONSE")
        cache = {item.strip().lower() for value in headers.get_all("Cache-Control", []) for item in value.split(",")}
        if cache != {"private", "no-store"} or "ETag" in headers or "Last-Modified" in headers:
            findings.add("CACHE_POLICY")
        if path == "/health":
            if status != 200 or body != b"ok":
                findings.add("HEALTH_INVALID")
        elif path == "/":
            if status != 200 or headers.get_content_type() != "text/html" or b'id="auth-form"' not in body:
                findings.add("SIGN_IN_INVALID")
        elif 200 <= status < 300:
            findings.add("PRIVATE_OPEN")
        elif path == "/dashboard":
            if status != 303 or headers.get_all("Location") != ["/"]:
                findings.add("PRIVATE_STATUS")
        elif status != 401:
            findings.add("PRIVATE_STATUS")
    return [code for code in _MESSAGES if code in findings]


def _notify(codes: list[str]) -> None:
    """Deliver one alert per finding and Berlin day via the worker's alert store."""
    if not codes or alerts.load_telegram_config() is None:
        return
    db_path = load_db_path()
    if not db_path.is_file():
        raise FileNotFoundError
    day = datetime.now(ZoneInfo("Europe/Berlin")).date()
    # Serialize monitor runs independently of worker jobs. The read before delivery must not pin a DB snapshot.
    with backend_lock(db_path.with_suffix(db_path.suffix + ".hosted-check"), wait_seconds=5), closing(
        store.open_store(db_path)
    ) as db:
        db.autocommit = True
        for code in codes:
            alerts.send_alert(db, f"hosted_check:{code}", f"Hosted-Prüfung: {code}", day)


def main(argv: Sequence[str] | None = None) -> int:
    """Print fixed diagnostics and return the check's process exit status."""
    parser = _Parser(prog="hosted_check", description="Hosted-App anonym über HTTPS prüfen.")
    parser.add_argument("url", metavar="URL", help="HTTPS-Adresse der Hosted-App")
    args = parser.parse_args(argv)
    try:
        origin = _https_origin(args.url.removesuffix("/"))
    except IdentityConfigError:
        print("INVALID_URL Die Prüfung erwartet eine gültige HTTPS-Adresse ohne Pfad oder Zugangsdaten.")
        return 2

    codes = _check(origin.removeprefix("https://"))
    if not codes:
        print("OK Die Hosted-Prüfung war erfolgreich.")
        return 0
    for code in codes:
        print(code, _MESSAGES[code])
    try:
        _notify(codes)
    except (OSError, ValueError, sqlite3.Error):
        print("ALERT_UNAVAILABLE Die Betriebswarnung konnte nicht verarbeitet werden.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
