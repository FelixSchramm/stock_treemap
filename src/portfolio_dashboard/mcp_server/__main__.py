"""Run the private MCP service with uvicorn: ``python -m portfolio_dashboard.mcp_server [--demo]``.

Always binds ``127.0.0.1`` and serves only ``/mcp`` (stateless Streamable HTTP,
JSON responses). Requires ``MCP_ENABLED=1``, ``MCP_TOKEN`` (>= 32 printable
ASCII characters) and ``MCP_PUBLIC_HOST``; ``MCP_PORT`` defaults to ``8012``.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Mapping, Sequence

import uvicorn

from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.mcp_server.server import (
    LISTEN_HOST,
    McpSettings,
    create_mcp_app,
    load_settings,
)
from portfolio_dashboard.snapshot_source import SnapshotSource


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse command line arguments for the MCP service.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    :return: Parsed namespace with ``demo`` boolean.
    """
    parser = argparse.ArgumentParser(
        prog="python -m portfolio_dashboard.mcp_server",
        description="Privaten Lese-MCP-Dienst auf 127.0.0.1 starten.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="mitgelieferten synthetischen Snapshot ausliefern",
    )
    return parser.parse_args(argv)


def resolve_runtime(
    argv: Sequence[str] | None,
    environ: Mapping[str, str],
) -> tuple[SnapshotSource, McpSettings]:
    """Validate MCP settings and resolve the snapshot source without leaking values.

    :param argv: Command line arguments without program name.
    :param environ: Process environment mapping.
    :return: Snapshot source and validated ``McpSettings``.
    :raises ConfigurationError: With a German message containing no configuration value.
    """
    args = parse_args(argv)
    settings = load_settings(environ)
    if args.demo:
        return SnapshotSource.from_demo(), settings
    snapshot_dir = environ.get("PORTFOLIO_SNAPSHOT_DIR", "").strip()
    if not snapshot_dir:
        raise ConfigurationError("MCP-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR (oder --demo).")
    return SnapshotSource.from_dir(snapshot_dir), settings


def main(argv: Sequence[str] | None = None) -> None:
    """Start uvicorn on ``127.0.0.1`` until the process stops.

    :param argv: Command line arguments without program name; ``None`` reads ``sys.argv``.
    """
    try:
        source, settings = resolve_runtime(argv, os.environ)
    except ConfigurationError as exc:
        raise SystemExit(str(exc)) from None
    app = create_mcp_app(source, settings)
    # Keep proxy headers off and omit access logs so headers, paths and client IPs stay out of logs.
    uvicorn.run(app, host=LISTEN_HOST, port=settings.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
