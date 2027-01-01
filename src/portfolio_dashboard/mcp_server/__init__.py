"""Private read-only MCP service for the Depot dashboard.

Started separately via ``python -m portfolio_dashboard.mcp_server``. It exposes
a stateless JSON Streamable HTTP endpoint on ``127.0.0.1`` path ``/mcp``,
protected by a constant-time ``X-API-Key`` check and strict Host/Origin rules.
The web app and backend never import this package or ``mcp``.
"""
