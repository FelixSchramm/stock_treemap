"""Local mode: loopback-only entry point and journal coordinator, synthetic only."""

import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import portfolio_dashboard.local_source as local_source
import portfolio_dashboard.snapshot_source as snapshot_source
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import (
    ConfigurationError,
    LoginConfig,
    Mode,
)
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
)
from portfolio_dashboard.snapshot_source import SNAPSHOT_UNAVAILABLE_MESSAGE

APP_PATH = Path(__file__).parents[1] / "app.py"
LOCAL = {
    "PORTFOLIO_MODE": "local",
    "PORTFOLIO_SHEET_ID": "synthetic-source-id",
    "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/nonexistent/synthetic-credential.json",
}
# Two shares bought for 80 EUR, Sheet price 50 EUR: 100 EUR value, +25 %.
ISIN = "XX0000000001"
TABLES = [
    [list(INSTRUMENT_COLUMNS),
     [ISIN, "Synthetische Aktie", "Aktie", "share", "", "", "Synthetisch", "SYNX:SYN",
      "", "", "", ""]],
    [list(TRANSACTION_COLUMNS), ["T00001", 46000, ISIN, "Kauf", 2, 40, 0, "", 80, "", "", ""]],
    [list(PRICE_COLUMNS), [ISIN, "", "50,00"]],
]


class ForbiddenProvider:
    """Sheet-only mode must not request any quote, history or FX."""

    def __init__(self, listings, *, listing_resolver=None):
        assert listings == ()

    def quote(self, *args, **kwargs):
        raise AssertionError("Sheet-only mode requested a provider quote")

    history = fx = quote


class SyntheticResponse:
    status_code = 200

    def __init__(self, tables):
        self.body = json.dumps(
            {"valueRanges": [{"majorDimension": "ROWS", "values": t} for t in tables]}
        )

    def json(self, **kwargs):
        return json.loads(self.body, **kwargs)

    def close(self):
        pass


class SyntheticSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        return SyntheticResponse(TABLES)


def backend_local(extra: dict[str, str] | None = None):
    values = LOCAL | {"DEPOT_DB_PATH": "/synthetic/depot.sqlite3"}
    if extra:
        values = values | extra
    return load_settings(values).app_config


def test_local_config_reads_source_without_login_or_auth_secrets():
    config = backend_local()
    assert config.mode is Mode.LOCAL
    assert config.source.spreadsheet_id == "synthetic-source-id"
    assert config.source.credentials_file == LOCAL["PORTFOLIO_SHEETS_CREDENTIALS_FILE"]
    assert config.login == LoginConfig()


@pytest.mark.parametrize(
    "field",
    [
        "PORTFOLIO_SHEET_ID",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE",
    ],
)
def test_local_config_requires_every_source_setting(field):
    with pytest.raises(ConfigurationError, match=field) as error:
        backend_local({field: "<PLACEHOLDER>"})
    assert "PLACEHOLDER" not in str(error.value)


def test_local_coordinator_values_the_sheet_with_verified_remaining_cost(monkeypatch):
    from portfolio_dashboard import sheets_session

    session = SyntheticSession()

    def readonly_session(path):
        assert path == LOCAL["PORTFOLIO_SHEETS_CREDENTIALS_FILE"]
        return session

    monkeypatch.setattr(sheets_session, "build_readonly_session", readonly_session)
    monkeypatch.setattr(local_source, "YFinanceProvider", ForbiddenProvider)
    bundle = local_source.build_local_coordinator(backend_local()).load()

    assert bundle.available
    assert len(session.calls) == 1
    assert bundle.valuation.total_eur == Decimal("100")
    assert bundle.returns.total.eligible_cost_basis_eur == Decimal("80")
    assert bundle.returns.total.return_percent == Decimal("25")


@pytest.fixture
def local_app(monkeypatch, tmp_path):
    """Provide an AppTest configured with a synthetic local snapshot."""
    snap = tmp_path / "snapshot"
    import shutil

    shutil.copytree(DEMO_SNAPSHOT_DIR, snap)
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PORTFOLIO_MODE", "local")
    monkeypatch.setenv("PORTFOLIO_SNAPSHOT_DIR", str(snap))
    calls = []
    real_shared = snapshot_source.shared_dir_source

    def track_source(directory):
        """Track the local source created through the app entry point."""
        calls.append(str(Path(directory).resolve()))
        return real_shared(directory)

    monkeypatch.setattr(snapshot_source, "shared_dir_source", track_source)
    original_get_option = st.get_option

    def make_app(address):
        monkeypatch.setattr(
            st,
            "get_option",
            lambda key: (
                address if key == "server.address" else original_get_option(key)
            ),
        )
        return AppTest.from_file(str(APP_PATH), default_timeout=30)

    return make_app, calls, snap


@pytest.mark.parametrize("address", [None, "", "0.0.0.0", "192.0.2.10"])
def test_local_mode_refuses_non_loopback_address_before_reading_the_sheet(
    local_app, address
):
    make_app, calls, _ = local_app
    app = make_app(address).run()
    assert not app.exception
    assert "127.0.0.1" in app.error[0].value
    assert calls == []
    assert not app.title and not app.dataframe


@pytest.mark.parametrize("address", ["127.0.0.1", "localhost", "::1"])
def test_local_mode_renders_own_data_without_demo_notices(local_app, address):
    make_app, calls, snap = local_app
    app = make_app(address).run()
    assert not app.exception
    assert calls == [str(snap.resolve())]
    assert app.title[0].value == "Depot-Dashboard"
    assert not any("synthetische" in info.value for info in app.info)
    assert any(caption.value.startswith("Eigenes Depot") for caption in app.caption)
    assert app.dataframe


def test_local_mode_never_reads_hosted_secrets(local_app, monkeypatch):
    make_app, calls, snap = local_app

    class Forbidden:
        def __getattr__(self, name):
            raise AssertionError("Local mode consulted st.secrets")

        def __getitem__(self, key):
            raise AssertionError("Local mode consulted st.secrets")

    monkeypatch.setattr(st, "secrets", Forbidden())
    app = make_app("127.0.0.1").run()
    assert not app.exception
    assert calls == [str(snap.resolve())]
    assert app.dataframe


def test_local_mode_requests_no_index_tab_of_the_sheet(local_app, monkeypatch):
    from portfolio_dashboard import economic_calendar, market_overview, ui
    from portfolio_dashboard.refresh import PortfolioRefreshCoordinator
    from portfolio_dashboard.watchlist_refresh import WatchlistRefreshCoordinator

    make_app, _, _ = local_app

    def forbidden(*args, **kwargs):
        """Fail if app startup accesses a prohibited source."""
        raise AssertionError("Snapshot mode must not fetch Yahoo or Sheets")

    monkeypatch.setattr(local_source, "build_local_coordinator", forbidden)
    monkeypatch.setattr(PortfolioRefreshCoordinator, "load", forbidden)
    monkeypatch.setattr(WatchlistRefreshCoordinator, "load", forbidden)
    monkeypatch.setattr(market_overview, "load_quotes", forbidden)
    monkeypatch.setattr(economic_calendar, "load_events", forbidden)
    app = make_app("127.0.0.1").run()
    assert not app.exception and app.dataframe
    # A remembered Indizes area lands on Märkte served purely from the snapshot.
    app.session_state[ui.AREA_KEY] = "Indizes"
    app.run()
    assert not app.exception and not app.error
    assert app.radio(key=ui.AREA_RADIO_KEY).value == "Märkte"
    assert any(m.label == "Im Plus" for m in app.metric)


def test_local_mode_builds_the_coordinator_once_per_session(local_app):
    make_app, calls, snap = local_app
    app = make_app("127.0.0.1").run()
    app.run()
    assert not app.exception
    assert calls == [str(snap.resolve())]


def test_local_mode_shows_only_the_safe_credential_message(local_app, monkeypatch):
    make_app, _, _ = local_app

    def failing(directory):
        """Simulate an unavailable snapshot source."""
        raise snapshot_source.SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)

    monkeypatch.setattr(snapshot_source, "shared_dir_source", failing)
    app = make_app("127.0.0.1").run()
    assert not app.exception
    assert app.error[0].value == SNAPSHOT_UNAVAILABLE_MESSAGE
    assert not app.title
