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
from portfolio_dashboard.fundamentals_config import FundamentalsConfigError
from portfolio_dashboard.fundamentals_demo import demo_fundamentals_loader
from portfolio_dashboard.fundamentals_loader import (
    LOADER_STATE_KEY as FUNDAMENTALS_LOADER_KEY,
)
from portfolio_dashboard.fundamentals_loader import (
    build_local_fundamentals_loader,
    build_production_fundamentals_loader,
)
from portfolio_dashboard.models import PortfolioSnapshot, SnapshotStatus
from portfolio_dashboard.snapshot_source import (
    SnapshotCoordinator,
    SnapshotError,
    build_r2_source,
    shared_demo_source,
    shared_dir_source,
)
from portfolio_dashboard.ui import render_dashboard
from portfolio_dashboard.valuation_demo import demo_valuation_source
from portfolio_dashboard.valuation_view import private_source
from portfolio_dashboard.valuations import PortfolioValuation

OWN_COORDINATOR_KEY = "own.coordinator"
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


def render_own_portfolio(build_coordinator, build_fundamentals) -> None:
    """Build the owner's snapshot coordinator once per session, then render and stop.

    The fundamentals loader (or ``None`` without a private mapping) is built once
    per session after the gate; building reads the mapping but performs no
    retrieval, and it only fetches when a view calls ``load`` (#74).
    """
    if OWN_COORDINATOR_KEY not in st.session_state:
        try:
            st.session_state[OWN_COORDINATOR_KEY] = build_coordinator()
        except (ConfigurationError, SnapshotError) as exc:
            st.error(str(exc))
            st.stop()
    if FUNDAMENTALS_LOADER_KEY not in st.session_state:
        try:
            st.session_state[FUNDAMENTALS_LOADER_KEY] = build_fundamentals()
        except FundamentalsConfigError as exc:
            st.error(str(exc))
            st.stop()
    coordinator = st.session_state[OWN_COORDINATOR_KEY]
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
        sec_user_agent=config.sec_user_agent,
        overview=private_source(lambda: coordinator.listings),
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
    render_own_portfolio(
        lambda: SnapshotCoordinator(shared_dir_source(config.snapshot_dir)),
        lambda: build_local_fundamentals_loader(config),
    )

if config.mode is Mode.PRODUCTION:
    # Every run passes the owner gate before secrets, loaders and output.
    # Never cache an authorization decision. Anonymous visitors only get the
    # public start page: fixed market symbols, no secrets, no R2 access.
    require_owner(config.login, landing=start_view.render)
    render_own_portfolio(
        lambda: SnapshotCoordinator(build_r2_source(st.secrets.get("r2"))),
        lambda: build_production_fundamentals_loader(
            config, st.secrets.get("fundamental", [])
        ),
    )

# Only demo reaches this point: synthetic snapshot data without secrets or login.
if FUNDAMENTALS_LOADER_KEY not in st.session_state:
    st.session_state[FUNDAMENTALS_LOADER_KEY] = demo_fundamentals_loader()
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
    overview=demo_valuation_source(),
)
