"""Streamlit entry point; real data stays closed until owner authorization.

Local mode has no login and therefore serves the owner's snapshot on loopback only.
"""

import os
from datetime import UTC, datetime

import streamlit as st

from portfolio_dashboard import start_view
from portfolio_dashboard.auth import require_owner
from portfolio_dashboard.config import (
    LOOPBACK_ADDRESSES,
    ConfigurationError,
    Mode,
    load_config,
)
from portfolio_dashboard.models import PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.request_client import build_r2_request_client
from portfolio_dashboard.snapshot_source import (
    SnapshotCoordinator,
    SnapshotError,
    build_r2_source,
    shared_demo_source,
    shared_dir_source,
)
from portfolio_dashboard.ui import render_dashboard
from portfolio_dashboard.valuations import PortfolioValuation

OWN_COORDINATOR_KEY = "own.coordinator"
OWN_REQUEST_CLIENT_KEY = "own.request_client"
DEMO_COORDINATOR_KEY = "demo.coordinator"

mode_setting = os.environ.get("PORTFOLIO_MODE", "demo").strip()
st.set_page_config(
    page_title=(
        "Depot-Dashboard"
        if mode_setting in (Mode.LOCAL, Mode.PRODUCTION)
        else "Depot-Dashboard – Demo"
    ),
    layout="wide",
)
try:
    # Demo never accesses server auth secrets. Production must use the same
    # [auth] section as Streamlit's OIDC login and callback handlers.
    auth_settings = None
    if mode_setting == Mode.PRODUCTION:
        try:
            auth_settings = st.secrets.get("auth", {})
        except Exception:
            raise ConfigurationError("Produktivkonfiguration fehlt oder ist ungültig: auth.") from None
    config = load_config(auth_settings=auth_settings, snapshot=True)
except ConfigurationError as exc:
    st.error(str(exc))
    st.stop()


def render_own_portfolio(build_coordinator, *, r2_settings=None) -> None:
    """Build the owner's snapshot coordinator once per session, then render and stop."""
    if OWN_COORDINATOR_KEY not in st.session_state:
        try:
            coordinator = build_coordinator()
            st.session_state[OWN_COORDINATOR_KEY] = coordinator
            st.session_state[OWN_REQUEST_CLIENT_KEY] = (
                build_r2_request_client(r2_settings)
                if r2_settings is not None and coordinator._source.name == "r2"
                else None
            )
        except (ConfigurationError, SnapshotError) as exc:
            st.error(str(exc))
            st.stop()
    coordinator = st.session_state[OWN_COORDINATOR_KEY]
    request_client = st.session_state.get(OWN_REQUEST_CLIENT_KEY)
    # The coordinator replaces these placeholders with its atomic bundle.
    empty = PortfolioSnapshot(datetime.now(UTC), SnapshotStatus.COMPLETE)
    render_dashboard(
        empty,
        None,
        PortfolioValuation(empty, (), (), None),
        lambda view, period: (),
        coordinator=coordinator,
        demo=False,
        watchlist=coordinator.watchlist_loader,
        markets=coordinator.markets_loader,
        request_client=request_client,
    )
    st.stop()


if config.mode is Mode.LOCAL:
    # Without login, the owner's data must never be reachable from the network.
    # Local mode never reads st.secrets, so hosted secrets cannot feed it.
    if st.get_option("server.address") not in LOOPBACK_ADDRESSES:
        st.error("Lokaler Modus nur mit --server.address 127.0.0.1.")
        st.stop()
    if not config.snapshot_dir:
        st.error("Lokale Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR.")
        st.stop()
    render_own_portfolio(lambda: SnapshotCoordinator(shared_dir_source(config.snapshot_dir)))

if config.mode is Mode.PRODUCTION:
    # Every run passes the owner gate before secrets, loaders and output.
    # Never cache an authorization decision. Anonymous visitors only get the
    # public start page: fixed market symbols, no secrets, no R2 access.
    require_owner(config.login, landing=start_view.render)
    r2_settings = st.secrets.get("r2")
    render_own_portfolio(
        lambda: SnapshotCoordinator(build_r2_source(r2_settings)),
        r2_settings=r2_settings,
    )

# Only demo reaches this point: synthetic snapshot data without secrets or login.
if DEMO_COORDINATOR_KEY not in st.session_state:
    st.session_state[DEMO_COORDINATOR_KEY] = SnapshotCoordinator(
        shared_demo_source(), demo=True
    )
demo_coordinator = st.session_state[DEMO_COORDINATOR_KEY]
empty_demo = PortfolioSnapshot(datetime.now(UTC), SnapshotStatus.COMPLETE)
render_dashboard(
    empty_demo,
    None,
    PortfolioValuation(empty_demo, (), (), None),
    lambda view, period: (),
    coordinator=demo_coordinator,
    demo=True,
    watchlist=demo_coordinator.watchlist_loader,
    markets=demo_coordinator.markets_loader,
)
