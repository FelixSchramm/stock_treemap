"""Run the owner-only hosted web app: ``python -m portfolio_dashboard.web.hosted``.

Composes ``FirebaseSessions``, ``SqliteAccountRepository``, ``AppAuth`` (with
``owner_only=True``) and ``create_app``. Requires ``APP_AUTH_MODE=hosted`` with the
``APP_AUTH_*`` product settings, ``HOST_OWNER_SUBJECT``, ``HOST_IDENTITY_DIR`` and
exactly one snapshot source: either ``PORTFOLIO_SNAPSHOT_DIR`` or all four read-only
R2 settings (``R2_ENDPOINT``, ``R2_BUCKET``, ``R2_ACCESS_KEY_ID``,
``R2_SECRET_ACCESS_KEY``). Missing or contradictory settings end the start with a
German message naming the setting without its value.

``DEPOT_WEB_HOST`` (default ``127.0.0.1``) and ``DEPOT_WEB_PORT`` (falls back to
``PORT``, then 8505) or ``--host`` and ``--port`` choose the listen address. Optional ``--ssl-certfile`` and
``--ssl-keyfile`` must be passed together. Uvicorn keeps ``proxy_headers=False``,
``access_log=False`` and ``ws="none"``; with ``APP_AUTH_TLS_PROXY=1`` the app itself reads
``X-Forwarded-Proto`` and ``X-Forwarded-For`` (for the sign-in limit only).
"""

import argparse
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import uvicorn
from botocore.exceptions import BotoCoreError
from fastapi import FastAPI

from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.identity.config import (
    HostedProductSettings,
    IdentityConfigError,
    ProductMode,
    parse_identity_config,
)
from portfolio_dashboard.identity.firebase import (
    FirebaseSessions,
    firebase_id_token_issuer,
)
from portfolio_dashboard.identity.store import SqliteAccountRepository
from portfolio_dashboard.snapshot_source import (
    SnapshotSource,
    _build_s3_client,
    validate_r2_settings,
)
from portfolio_dashboard.web.__main__ import DEFAULT_HOST, DEFAULT_PORT
from portfolio_dashboard.web.app_auth import AppAuth
from portfolio_dashboard.web.server import STATIC_DIR, create_app

_OWNER_SUBJECT_KEY = "HOST_OWNER_SUBJECT"
_IDENTITY_DIR_KEY = "HOST_IDENTITY_DIR"
_SNAPSHOT_DIR_KEY = "PORTFOLIO_SNAPSHOT_DIR"
_EMULATOR_KEY = "FIREBASE_AUTH_EMULATOR_HOST"
_R2_ENV_MAP = (
    ("endpoint", "R2_ENDPOINT"),
    ("bucket", "R2_BUCKET"),
    ("access_key_id", "R2_ACCESS_KEY_ID"),
    ("secret_access_key", "R2_SECRET_ACCESS_KEY"),
)
_R2_ENV_NAMES = tuple(env_name for _, env_name in _R2_ENV_MAP)


class _HostedConfigError(ValueError):
    """Hosted startup setting is missing, invalid or contradictory without echoing its value."""


def _required_env(environ: Mapping[str, str], name: str) -> str:
    """Read a nonempty printable setting without echoing its value.

    :param environ: Environment variables.
    :param name: Variable name to read and cite on failure.
    :return: Stripped setting value.
    :raises _HostedConfigError: Missing, blank or non-printable value.
    """
    raw = environ.get(name, "")
    if not isinstance(raw, str) or not raw.strip() or not raw.isprintable():
        raise _HostedConfigError(f"Hosted-Konfiguration fehlt oder ist ungültig: {name}.")
    return raw.strip()


def _optional_env(environ: Mapping[str, str], name: str) -> str:
    """Read an optional printable setting, treating unset or blank as absent.

    :param environ: Environment variables.
    :param name: Variable name to read and cite on failure.
    :return: Stripped value, or empty string when unset or blank.
    :raises _HostedConfigError: Non-string or non-printable value.
    """
    raw = environ.get(name, "")
    if not isinstance(raw, str) or (raw and not raw.isprintable()):
        raise _HostedConfigError(f"Hosted-Konfiguration ungültig: {name}.")
    return raw.strip()


def _translate_r2_error(message: str) -> str:
    """Replace ``validate_r2_settings`` field names with the hosted environment variable names.

    :param message: Safe error text produced by ``validate_r2_settings``.
    :return: German error text citing the corresponding ``R2_*`` variable.
    """
    translated = message.replace("Produktivkonfiguration", "Hosted-Konfiguration")
    for field_name, env_name in _R2_ENV_MAP:
        translated = translated.replace(f"r2.{field_name}", env_name)
    return translated


def _load_snapshot_source(environ: Mapping[str, str]) -> tuple[SnapshotSource, tuple[Path, ...]]:
    """Select either ``PORTFOLIO_SNAPSHOT_DIR`` or all four read-only R2 settings.

    :param environ: Environment variables.
    :return: Configured read-only snapshot source and additional forbidden roots for the account store.
    :raises _HostedConfigError: Neither, both, partial or invalid source settings.
    """
    snapshot_dir = _optional_env(environ, _SNAPSHOT_DIR_KEY)
    r2_values = {field_name: _optional_env(environ, env_name) for field_name, env_name in _R2_ENV_MAP}
    r2_present = [env_name for field_name, env_name in _R2_ENV_MAP if r2_values[field_name]]

    if snapshot_dir and r2_present:
        raise _HostedConfigError(
            f"Hosted-Konfiguration widersprüchlich: entweder {_SNAPSHOT_DIR_KEY} oder "
            f"{', '.join(_R2_ENV_NAMES)} setzen, nicht beides."
        )
    if not snapshot_dir and not r2_present:
        raise _HostedConfigError(
            f"Hosted-Konfiguration fehlt: entweder {_SNAPSHOT_DIR_KEY} oder "
            f"{', '.join(_R2_ENV_NAMES)} setzen."
        )
    if snapshot_dir:
        try:
            root = Path(snapshot_dir).expanduser().resolve()
        except RuntimeError:  # "~" without a known home directory
            raise _HostedConfigError(f"Hosted-Konfiguration ungültig: {_SNAPSHOT_DIR_KEY}.") from None
        return SnapshotSource.from_dir(root), (root,)

    if len(r2_present) != len(_R2_ENV_MAP):
        missing = [env_name for env_name in _R2_ENV_NAMES if env_name not in r2_present]
        raise _HostedConfigError(f"Hosted-Konfiguration fehlt: {', '.join(missing)}.")
    try:
        r2_config = validate_r2_settings(r2_values)
    except ConfigurationError as exc:
        raise _HostedConfigError(_translate_r2_error(str(exc))) from None
    try:
        client = _build_s3_client(r2_config, bounded=True)
    except (BotoCoreError, ValueError):
        raise _HostedConfigError(
            f"Hosted-Konfiguration ungültig: {', '.join(_R2_ENV_NAMES)}."
        ) from None
    return SnapshotSource.from_r2(client, r2_config.bucket), ()


def _parse_settings(
    environ: Mapping[str, str],
) -> tuple[HostedProductSettings, str, Path, SnapshotSource, tuple[Path, ...]]:
    """Validate all hosted app settings without exposing any value in errors.

    :param environ: Environment variables.
    :return: Hosted product settings, owner subject, identity directory, snapshot source and forbidden roots.
    :raises _HostedConfigError: Missing, invalid or contradictory settings.
    """
    try:
        identity = parse_identity_config(environ)
    except IdentityConfigError as exc:
        raise _HostedConfigError(str(exc)) from None
    if identity is None or identity.mode is not ProductMode.HOSTED or identity.product is None:
        raise _HostedConfigError("Hosted-Konfiguration erfordert APP_AUTH_MODE=hosted.")
    if environ.get(_EMULATOR_KEY):
        raise _HostedConfigError(f"Hosted-Konfiguration ungültig: {_EMULATOR_KEY} darf nicht gesetzt sein.")
    owner_subject = _required_env(environ, _OWNER_SUBJECT_KEY)
    identity_dir = Path(_required_env(environ, _IDENTITY_DIR_KEY))
    if not identity_dir.is_absolute():
        raise _HostedConfigError(
            f"Hosted-Konfiguration ungültig: {_IDENTITY_DIR_KEY} (absoluter Pfad erforderlich)."
        )
    source, extra_roots = _load_snapshot_source(environ)
    return identity.product, owner_subject, identity_dir, source, (STATIC_DIR, *extra_roots)


def build_app(environ: Mapping[str, str] | None = None) -> FastAPI:
    """Compose the owner-only hosted web app and refuse to start on bad settings.

    :param environ: Environment mapping; ``None`` reads ``os.environ``.
    :return: FastAPI application guarded by ``AppAuth(owner_only=True)``.
    :raises SystemExit: A required setting is missing, invalid or contradictory.
    """
    values = os.environ if environ is None else environ
    try:
        product, owner_subject, identity_dir, source, forbidden_roots = _parse_settings(values)
    except _HostedConfigError as exc:
        raise SystemExit(str(exc)) from None
    accounts = SqliteAccountRepository(
        identity_dir,
        product_key=product.browser.product_key,
        issuer=firebase_id_token_issuer(product.browser.provider_project),
        forbidden_roots=forbidden_roots,
    )
    auth = AppAuth(
        product,
        FirebaseSessions(product),
        accounts,
        owner_subject=owner_subject,
        owner_only=True,
        tls_proxy=product.tls_proxy,
    )
    return create_app(source, app_auth=auth)


def parse_cli(
    argv: Sequence[str] | None, environ: Mapping[str, str],
) -> tuple[str, int, dict[str, str]]:
    """Parse listen address and optional TLS files without echoing invalid values.

    :param argv: Command line arguments without the program name.
    :param environ: Environment variables providing ``DEPOT_WEB_HOST``, ``DEPOT_WEB_PORT`` and ``PORT`` defaults.
    :return: Host, port and optional uvicorn TLS keyword arguments.
    """
    parser = argparse.ArgumentParser(
        prog="python -m portfolio_dashboard.web.hosted",
        description="Hosted-Web-App mit Anmeldung und Nur-Besitzer-Zugang ausliefern.",
    )
    parser.add_argument("--host", help="Bind-Adresse (Vorgabe: DEPOT_WEB_HOST oder 127.0.0.1).")
    parser.add_argument("--port", help="Port (Vorgabe: DEPOT_WEB_PORT, PORT oder 8505).")
    parser.add_argument("--ssl-certfile", help="TLS-Zertifikatsdatei (zusammen mit --ssl-keyfile).")
    parser.add_argument("--ssl-keyfile", help="TLS-Schlüsseldatei (zusammen mit --ssl-certfile).")
    args = parser.parse_args(argv)

    raw_host = (args.host or "").strip() or environ.get("DEPOT_WEB_HOST", "").strip()
    host = raw_host or DEFAULT_HOST
    if not host.isprintable():
        parser.error("Hosted-Konfiguration ungültig: DEPOT_WEB_HOST.")

    if args.port is not None:
        port_source, raw_port = "--port", args.port.strip()
    else:
        port_source = "DEPOT_WEB_PORT"
        raw_port = environ.get(port_source, "").strip()
        if not raw_port:
            port_source = "PORT"
            raw_port = environ.get(port_source, "").strip()
    try:
        port = int(raw_port) if raw_port else DEFAULT_PORT
    except ValueError:
        parser.error(f"Hosted-Konfiguration ungültig: {port_source}.")
    if not 1 <= port <= 65535:
        parser.error(f"Hosted-Konfiguration ungültig: {port_source}.")

    certfile = (args.ssl_certfile or "").strip()
    keyfile = (args.ssl_keyfile or "").strip()
    if bool(certfile) != bool(keyfile):
        parser.error("Hosted-Konfiguration unvollständig: --ssl-certfile und --ssl-keyfile gemeinsam angeben.")
    tls_kwargs = {"ssl_certfile": certfile, "ssl_keyfile": keyfile} if certfile else {}
    return host, port, tls_kwargs


def main(argv: Sequence[str] | None = None) -> None:
    """Validate settings and run the owner-only hosted web app with uvicorn.

    :param argv: Command line arguments without the program name; ``None`` uses ``sys.argv``.
    """
    host, port, tls_kwargs = parse_cli(argv, os.environ)
    app = build_app(os.environ)
    # Uvicorn keeps proxy_headers and access logging off; the app reads the two proxy headers itself (#506).
    # Its WebSocket handshake would log client address and query string despite access_log=False.
    uvicorn.run(app, host=host, port=port, proxy_headers=False, access_log=False, ws="none", **tls_kwargs)


if __name__ == "__main__":
    main()
