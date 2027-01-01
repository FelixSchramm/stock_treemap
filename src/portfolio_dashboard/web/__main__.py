"""Run the Depot web app with uvicorn: ``python -m portfolio_dashboard.web [--demo]``.

``DEPOT_WEB_HOST`` (default ``127.0.0.1``) and ``DEPOT_WEB_PORT`` (default 8505)
choose the address. ``--demo`` serves the bundled synthetic snapshot and accepts port 0
to let the OS choose a free port. Normal operation reads ``PORTFOLIO_SNAPSHOT_DIR``.
"Aktualisieren" needs
``DEPOT_INPUTS_DIR``, the local inbox of the backend. The ad-hoc endpoints (#153) are off
unless ``ADHOC_ENABLED=1`` is set in addition to the inbox; ``--demo`` always answers them
with invented data from memory (#156).
"""

import argparse
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import uvicorn

from portfolio_dashboard.analysis_report_capture import load_report_store
from portfolio_dashboard.analysis_report_store import ReportStoreError
from portfolio_dashboard.backend.adhoc import AdhocStore
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.identity.config import (
    IdentityConfigError,
    ProductMode,
    parse_identity_config,
)
from portfolio_dashboard.request_client import AdhocRequestClient, LocalRequestClient
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.report_access import (
    ReportAccessConfig,
    load_report_access_config,
)
from portfolio_dashboard.web.server import create_app

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8505


def parse_settings(
    argv: Sequence[str] | None, environ: Mapping[str, str]
) -> tuple[SnapshotSource, LocalRequestClient | None, str, int]:
    """Read the snapshot source, request inbox and listen address from arguments and environment.

    :param argv: Command line arguments without the program name.
    :param environ: Environment variables.
    :return: Snapshot source, request writer (``None`` when not configured), host and port;
        exits with a German message when invalid.
    """
    parser = argparse.ArgumentParser(
        prog="python -m portfolio_dashboard.web",
        description="Depot-Web-App aus dem Snapshot ausliefern.",
    )
    parser.add_argument(
        "--demo", action="store_true", help="mitgelieferten synthetischen Snapshot ausliefern"
    )
    args = parser.parse_args(argv)

    demo = args.demo
    if not demo:
        try:
            identity = parse_identity_config(environ)
        except IdentityConfigError as exc:
            parser.error(str(exc))
        if identity is not None:
            if identity.mode is ProductMode.HOSTED:
                parser.error("Hosted-Anmeldung erfordert eine konfigurierte HTTPS-ASGI-App.")
            demo = identity.mode is ProductMode.DEMO

    host = environ.get("DEPOT_WEB_HOST", "").strip() or DEFAULT_HOST
    raw_port = environ.get("DEPOT_WEB_PORT", "").strip()
    try:
        port = int(raw_port) if raw_port else DEFAULT_PORT
    except ValueError:
        parser.error("Web-Konfiguration ungültig: DEPOT_WEB_PORT.")
    min_port = 0 if demo else 1
    if not min_port <= port <= 65535:
        parser.error("Web-Konfiguration ungültig: DEPOT_WEB_PORT.")

    if demo:
        return SnapshotSource.from_demo(), None, host, port
    snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if not snapshot_dir:
        parser.error("Web-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR (oder --demo).")
    inputs_dir = environ.get("DEPOT_INPUTS_DIR", "").strip()
    requests = LocalRequestClient(Path(inputs_dir), Path(snapshot_dir)) if inputs_dir else None
    return SnapshotSource.from_dir(snapshot_dir), requests, host, port


def adhoc_client(environ: Mapping[str, str]) -> AdhocRequestClient | None:
    """Return the ad-hoc client only if the operator enabled it and an inbox is configured.

    :param environ: Environment variables.
    :return: Client of the ad-hoc requests, or ``None`` while the feature is off.
    """
    inputs_dir = environ.get("DEPOT_INPUTS_DIR", "").strip()
    if environ.get("ADHOC_ENABLED", "").strip() != "1" or not inputs_dir:
        return None
    return AdhocRequestClient(AdhocStore(Path(inputs_dir)))


def report_access_config(environ: Mapping[str, str]) -> ReportAccessConfig | None:
    """Return opt-in report access settings only when ``REPORTS_ENABLED=1``."""
    return load_report_access_config(environ)


def main(argv: Sequence[str] | None = None) -> None:
    """Start uvicorn with the web app until the process is stopped.

    :param argv: Command line arguments without the program name; ``None`` uses ``sys.argv``.
    """
    source, requests, host, port = parse_settings(argv, os.environ)
    try:
        report_access = None if source.name == "demo" else report_access_config(os.environ)
        inputs_dir = os.environ.get("DEPOT_INPUTS_DIR", "").strip()
        forbidden = (Path(inputs_dir).expanduser().resolve(),) if inputs_dir else ()
        report_store = None if source.name == "demo" else load_report_store(os.environ, forbidden_roots=forbidden)
    except (ConfigurationError, ReportStoreError) as exc:
        raise SystemExit(str(exc)) from None
    app = create_app(
        source,
        requests=requests,
        adhoc=adhoc_client(os.environ),
        report_access=report_access,
        report_store=report_store,
    )
    # Keep the peer address authentic: the write endpoints check it against the Tailnet.
    uvicorn.run(app, host=host, port=port, proxy_headers=False)


if __name__ == "__main__":
    main()
