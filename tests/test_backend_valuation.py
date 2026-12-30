"""Exercise Innerer Wert through the daily backend with synthetic inputs."""

import json
import os
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pandas as pd
import pytest
from test_dcf import AT, flat_case
from test_fundamentals_config import entry as config_entry

from portfolio_dashboard.backend import daily, store, valuation
from portfolio_dashboard.backend.analysis_store import save_dataset
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.dcf import calculate_scenario
from portfolio_dashboard.fundamentals_config import load_fundamental_subjects
from portfolio_dashboard.fundamentals_loader import (
    FundamentalsBundle,
    FundamentalsEntry,
    FundamentalsStatus,
)
from portfolio_dashboard.intrinsic_models import InputReference
from portfolio_dashboard.models import (
    PortfolioSnapshot,
    Position,
    Provenance,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.private_store import PrivateDatabase, PrivateStorageError
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.scenarios import ScenarioRepository
from portfolio_dashboard.valuation_detail import new_document, save_scenario
from portfolio_dashboard.valuation_overview import Status
from portfolio_dashboard.valuations import value_portfolio

SUNDAY = AT + timedelta(days=3, hours=12)
WEDNESDAY = SUNDAY + timedelta(days=3)


@pytest.fixture
def backend(tmp_path, monkeypatch):
    """Write a synthetic private mapping, one verified scenario, and two quotes."""
    config = tmp_path / "fundamentals.toml"
    proof_dates = {"verified_at": AT, "class_count_verified_at": AT}
    values = (
        config_entry(**proof_dates),
        config_entry(isin="XX0000000002", symbol="SYN.B", share_class_id="synthetic-class-b", **proof_dates),
    )
    config.write_text("".join(
        "[[fundamental]]\n" + "".join(
            f"{key} = {json.dumps(value.isoformat() if isinstance(value, datetime) else value)}\n"
            for key, value in item.items()
        ) for item in values
    ), encoding="utf-8")
    env = {
        "DEPOT_DB_PATH": str(tmp_path / "master.sqlite"),
        "PORTFOLIO_SHEET_ID": "synthetic-source",
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json",
        "PORTFOLIO_PRIVATE_DATA_DIR": str(tmp_path / "private"),
        "PORTFOLIO_FUNDAMENTALS_FILE": str(config),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PORTFOLIO_WATCHLIST_RANGE", raising=False)
    settings = load_settings(env)
    owners = load_fundamental_subjects(str(config)).subjects
    listings = tuple(owner.identity.listing for owner in owners)
    source, assumptions = flat_case()
    entries = {}
    for owner in owners:
        identity = owner.identity
        report_identity = replace(source.report, issuer_id=identity.issuer_id)
        report = replace(
            source, identity=identity, report=report_identity,
            input_version=f"{source.input_version}/{owner.owner_digest()}",
            capital_structure=owner.capital_structure(source.shares_period.as_of),
            observations=tuple(
                replace(o, report=report_identity, provenance=replace(o.provenance, source=identity.source))
                for o in source.observations
            ),
        )
        entries[identity.listing.instrument] = FundamentalsEntry(
            FundamentalsStatus.CURRENT, identity, report_set=report,
            retrieved_at=AT, last_checked_at=SUNDAY,
        )
    first, second = (listing.instrument for listing in listings)
    report = entries[first].report_set
    assumptions = replace(
        assumptions, inputs=InputReference.from_report_set(report), safety_margin=Decimal("0.2"),
    )
    document = save_scenario(new_document(report, AT), assumptions, AT)
    repository = ScenarioRepository(PrivateDatabase.for_backend(env["PORTFOLIO_PRIVATE_DATA_DIR"]))
    saved = repository.save(document)
    snapshot = PortfolioSnapshot(
        SUNDAY, SnapshotStatus.COMPLETE,
        tuple(Position(
            f"Synthetic stock {n}", Decimal(1), instrument, None, n, SUNDAY,
            valuation=Valuation(
                Decimal(80), ValueStatus.AVAILABLE,
                Provenance(ValuationSource.PROVIDER, SUNDAY, AT, "yfinance"), instrument.quote_unit,
            ),
        ) for n, instrument in enumerate((first, second), 1)),
    )
    portfolio = value_portfolio(snapshot, listings)
    bundle = DashboardBundle(True, snapshot, portfolio, portfolio_returns(portfolio), {}, {}, SUNDAY)
    monkeypatch.setattr(daily, "_load_bundles", Mock(return_value=(bundle, None, listings, {}, None)))
    assert daily.run_daily(settings, step="depot-watchlist", clock=lambda: SUNDAY).status == "ok"

    def fake_load(instruments, *, refresh):
        """Return the requested synthetic fundamentals without network access."""
        assert refresh
        return FundamentalsBundle({instrument: entries[instrument] for instrument in instruments}, SUNDAY)

    loader = Mock()
    loader.load.side_effect = fake_load
    factory = Mock(return_value=loader)
    monkeypatch.setattr(valuation, "_build_loader", factory)
    return settings, saved, repository, entries, loader, factory


def _read(db, instrument):
    """Decode overview and detail from actual SQLite JSON payloads."""
    overview = store.get_result(db, "valuation", "", "overview", valuation.ValuationOverview).payload
    details = store.get_result(db, "valuation", instrument.instrument_id, "detail", valuation.ValuationDetail)
    return overview, details.payload


def test_stores_exact_dcf_comparison_and_detail(backend):
    """AC1–AC3: exercise the exact DCF result, both comparison bases and absent assumptions."""
    settings, saved, _, entries, loader, _ = backend
    first, second = entries
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    loader.load.assert_called_once_with([first, second], refresh=True)
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
        assert store.get_snapshot(db, SUNDAY.date(), "valuation", valuation.ValuationOverview).payload == overview
    base, = detail.scenarios
    expected = calculate_scenario(saved.effective_report_set(), saved.scenarios[0].assumptions).result
    assert overview.rows[0].base.value == base.value_per_share == expected.value_per_share
    assert base.saved == saved.scenarios[0]
    assert detail.revision == saved.revision
    assert detail.history and detail.bridge and detail.sources and base.calculation_path.available
    assert len(base.sensitivity) == 9
    assert all(variant.view.table is not None for variant in base.sensitivity)
    assert base.comparison.snapshot.price_age == SUNDAY - AT
    assert base.comparison.discount_to_model_percent == Decimal(20)
    assert base.comparison.distance_to_model_percent == Decimal(25)
    assert base.comparison_labels == ("20 % Abschlag", "25 % Modellwert über Kurs")
    missing = overview.rows[1]
    assert missing.key == second.instrument_id
    assert missing.status_text == "Annahmen fehlen"
    assert not missing.has_model_value
    assert (overview.kpis.considered, overview.kpis.valued, overview.matrix.considered_count) == (2, 1, 2)


def test_wednesday_does_not_load_fundamentals(backend):
    """AC4: the stored report is reused while the latest scenario revision is read."""
    settings, saved, repository, entries, loader, factory = backend
    first = next(iter(entries))
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    loader.reset_mock()
    factory.reset_mock()
    updated = saved.scenarios[0].assumptions
    updated = replace(updated, version="synthetic-assumptions-v2", safety_margin=Decimal("0.1"))
    repository.save(save_scenario(saved, updated, WEDNESDAY))
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "ok"
    factory.assert_not_called()
    loader.load.assert_not_called()
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
        assert detail.revision == 2
        assert detail.scenarios[0].saved.assumptions == updated
        assert detail.fundamentals.last_checked_at == SUNDAY
        assert "04.01.2026" in " ".join(overview.rows[0].stand_lines)


def test_post_earnings_failure_keeps_last_good_report(backend):
    """Only yesterday's reporting stock is due, and its failed refresh keeps its report."""
    settings, _, _, entries, loader, _ = backend
    first, second = entries
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    with closing(store.open_store(settings.db_path)) as db, db:
        frame = pd.DataFrame(index=pd.DatetimeIndex(["2026-01-06 22:30"], tz="America/New_York"))
        save_dataset(db, first.provider_mapping.symbol, "earnings", frame, SUNDAY.date(), SUNDAY)
    loader.reset_mock()
    entries[first] = FundamentalsEntry(
        FundamentalsStatus.UNAVAILABLE, entries[first].identity, failures=("annual_income_timeout",),
        last_attempt_at=WEDNESDAY,
    )
    result = daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY)
    assert result.status == "partial"
    loader.load.assert_called_once_with([first], refresh=True)
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
        assert detail.fundamentals.status is FundamentalsStatus.CACHED
        assert detail.fundamentals.last_checked_at == SUNDAY
        assert detail.fundamentals.failures == ("annual_income_timeout",)
        assert overview.rows[0].has_model_value
        assert "04.01.2026" in " ".join(overview.rows[0].stand_lines)
        assert _read(db, second)[1].fundamentals.last_checked_at == SUNDAY


def test_failed_refresh_does_not_restore_an_older_cached_report(backend):
    """A failed refresh can carry an older provider-cache success."""
    settings, _, _, entries, _, _ = backend
    first = next(iter(entries))
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    next_sunday = SUNDAY + timedelta(days=7)
    entry = entries[first]
    entries[first] = replace(
        entry,
        status=FundamentalsStatus.CACHED,
        report_set=replace(entry.report_set, input_version="synthetic-older-report"),
        retrieved_at=AT - timedelta(days=1),
        last_checked_at=SUNDAY - timedelta(days=1),
        last_attempt_at=next_sunday,
        failures=("annual_income_timeout",),
    )
    assert daily.run_daily(settings, step="valuation", clock=lambda: next_sunday).status == "partial"
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
    assert overview.rows[0].has_model_value
    assert detail.fundamentals.report_set == entry.report_set
    assert detail.fundamentals.retrieved_at == AT
    assert detail.fundamentals.last_checked_at == SUNDAY
    assert detail.fundamentals.last_attempt_at == next_sunday
    assert detail.fundamentals.failures == ("annual_income_timeout",)


def test_saved_scenario_supplies_report_after_an_unavailable_run(backend):
    """An empty previous entry cannot hide a report from a newly saved scenario."""
    settings, saved, repository, entries, _, factory = backend
    _, second = entries
    report = entries[second].report_set
    entries[second] = FundamentalsEntry(FundamentalsStatus.UNAVAILABLE, report.identity)
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "partial"
    assumptions = replace(saved.scenarios[0].assumptions, inputs=InputReference.from_report_set(report))
    repository.save(save_scenario(new_document(report, AT), assumptions, AT))
    factory.reset_mock()
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "ok"
    factory.assert_not_called()
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, second)
    assert overview.rows[1].has_model_value
    assert detail.fundamentals.report_set == report


def test_newly_mapped_share_is_loaded_on_wednesday(backend):
    """AC1/AC2: a share added midweek is loaded while stored shares are skipped."""
    settings, _, _, entries, loader, _ = backend
    first, second = entries
    configuration = Path(settings.app_config.source.fundamentals_file)
    full_config = configuration.read_text(encoding="utf-8")
    first_only, _ = full_config.split("\n[[fundamental]]\n", 1)
    configuration.write_text(first_only, encoding="utf-8")
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    configuration.write_text(full_config, encoding="utf-8")
    loader.reset_mock()
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "ok"
    loader.load.assert_called_once_with([second], refresh=True)
    with closing(store.open_store(settings.db_path)) as db:
        _, first_detail = _read(db, first)
        overview, second_detail = _read(db, second)
    assert first_detail.fundamentals.last_checked_at == SUNDAY
    assert second_detail.fundamentals.report_set == entries[second].report_set
    assert overview.rows[1].status is Status.ASSUMPTIONS_MISSING


def test_changed_owner_inputs_reload_on_wednesday(backend):
    """AC3: changing ordinary_share_classes invalidates stored reports and reloads."""
    settings, _, _, entries, loader, _ = backend
    first, second = entries
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    configuration = Path(settings.app_config.source.fundamentals_file)
    original = configuration.read_text(encoding="utf-8")
    configuration.write_text(original.replace("ordinary_share_classes = 1", "ordinary_share_classes = 2", 1),
                             encoding="utf-8")
    new_owner = load_fundamental_subjects(str(configuration)).resolve(first)
    old_entry = entries[first]
    old_report = old_entry.report_set
    base_version = old_report.input_version.rsplit("/", 1)[0]
    entries[first] = replace(
        old_entry,
        report_set=replace(
            old_report,
            input_version=f"{base_version}/{new_owner.owner_digest()}",
            capital_structure=new_owner.capital_structure(old_report.shares_period.as_of),
        ),
        last_checked_at=WEDNESDAY,
    )
    loader.reset_mock()
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "ok"
    loader.load.assert_called_once_with([first], refresh=True)
    with closing(store.open_store(settings.db_path)) as db:
        _, first_detail = _read(db, first)
        _, second_detail = _read(db, second)
    assert first_detail.owner_digest == new_owner.owner_digest()
    assert first_detail.fundamentals.last_checked_at == WEDNESDAY
    assert second_detail.fundamentals.last_checked_at == SUNDAY


def test_blocked_identity_is_not_requested_on_wednesday(backend):
    """AC4: a bank without a stored entry stays UNSUPPORTED without calling the loader."""
    settings, _, _, entries, loader, factory = backend
    first, second = entries
    configuration = Path(settings.app_config.source.fundamentals_file)
    full_config = configuration.read_text(encoding="utf-8")
    first_block, second_block = full_config.split("\n[[fundamental]]\n", 1)
    configuration.write_text(first_block, encoding="utf-8")
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    bank_block = (
        second_block
        .replace('issuer_id = "synthetic-issuer-a"', 'issuer_id = "synthetic-issuer-b"', 1)
        .replace('issuer_kind = "nonfinancial"', 'issuer_kind = "bank"', 1)
    )
    configuration.write_text(f"{first_block}\n[[fundamental]]\n{bank_block}", encoding="utf-8")
    factory.reset_mock()
    loader.reset_mock()
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "ok"
    factory.assert_not_called()
    loader.load.assert_not_called()
    with closing(store.open_store(settings.db_path)) as db:
        overview, second_detail = _read(db, second)
    assert overview.rows[1].status is Status.UNSUPPORTED
    assert second_detail.fundamentals.report_set is None


def test_stored_report_must_match_current_fiscal_year_end(backend):
    """Neither stored copy is eligible after the owner changes the fiscal year end."""
    settings, _, _, entries, loader, _ = backend
    first, second = entries
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    configuration = Path(settings.app_config.source.fundamentals_file)
    original = configuration.read_text(encoding="utf-8")
    configuration.write_text(original.replace('fiscal_year_end = "12-31"', 'fiscal_year_end = "06-30"'),
                             encoding="utf-8")
    for instrument in (first, second):
        entries[instrument] = FundamentalsEntry(FundamentalsStatus.UNAVAILABLE, entries[instrument].identity)
    loader.reset_mock()
    for now in (WEDNESDAY, WEDNESDAY + timedelta(days=1)):
        assert daily.run_daily(settings, step="valuation", clock=lambda: now).status == "partial"
        with closing(store.open_store(settings.db_path)) as db:
            overview, detail = _read(db, first)
        assert overview.rows[0].status is Status.NO_DATA
        assert detail.fundamentals.report_set is None
    assert loader.load.call_count == 2
    loader.load.assert_called_with([first, second], refresh=True)


def test_scenario_identity_conflict_only_blocks_the_affected_stock(backend):
    """A changed issuer assignment must not publish the former issuer's assumptions."""
    settings, _, _, entries, _, factory = backend
    first, second = entries
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    configuration = Path(settings.app_config.source.fundamentals_file)
    original = configuration.read_text(encoding="utf-8")
    configuration.write_text(original.replace('"synthetic-issuer-a"', '"synthetic-new-issuer"', 1),
                             encoding="utf-8")
    factory.reset_mock()
    result = daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY)
    assert result.status == "partial"
    factory.assert_not_called()
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
        _, second_detail = _read(db, second)
    assert overview.rows[0].status is Status.UNSUPPORTED
    assert "widerspricht der geprüften Identität" in overview.rows[0].reasons[0]
    assert detail.scenarios == ()
    assert overview.rows[1].status is Status.ASSUMPTIONS_MISSING
    assert second_detail.fundamentals.report_set == entries[second].report_set


def test_changed_report_keeps_revision_and_blocks_old_value(backend):
    """A new report set is displayed while saved assumptions still refer to the old one."""
    settings, saved, _, entries, _, _ = backend
    first = next(iter(entries))
    entry = entries[first]
    entries[first] = replace(entry, report_set=replace(entry.report_set, input_version="synthetic-new-report"))
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
    assert overview.rows[0].status is Status.DATA_CHANGED
    assert not overview.rows[0].has_model_value
    assert detail.history and detail.revision == saved.revision
    assert detail.scenarios[0].saved == saved.scenarios[0]
    assert detail.scenarios[0].calculation_path is None


def test_unconfirmed_scenario_stores_blocked_sensitivity(backend):
    """A saved, unconfirmed scenario keeps the assumptions with a blocked grid."""
    settings, saved, repository, entries, _, _ = backend
    first = next(iter(entries))
    assumptions = replace(saved.scenarios[0].assumptions, version="synthetic-unconfirmed",
                          confirmed_at=None, confirmation_reference=None)
    repository.save(save_scenario(saved, assumptions, SUNDAY))
    assert daily.run_daily(settings, step="valuation", clock=lambda: SUNDAY).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
    assert overview.rows[0].status is Status.UNCONFIRMED
    scenario, = detail.scenarios
    assert scenario.value_per_share is None
    assert scenario.comparison_labels == ()
    assert all(variant.view.blocked and variant.view.table is None for variant in scenario.sensitivity)


@pytest.mark.parametrize("now", [WEDNESDAY, SUNDAY])
def test_valuation_cli_runs_without_streamlit(backend, now):
    """AC5: run the real step and private scenario read in a fresh process."""
    settings, _, _, entries, _, _ = backend
    script = """
import sys
from datetime import datetime
from functools import partial
from portfolio_dashboard.backend import __main__ as cli
from portfolio_dashboard.backend import valuation
from portfolio_dashboard.fundamentals_normalization import FetchFailure, ProviderStatements
now = datetime.fromisoformat(sys.argv[1])
class OfflineProvider:
    def __init__(self, *, clock):
        self.clock = clock
    def fetch(self, identity):
        return ProviderStatements(self.clock(), failures=(FetchFailure("info", "timeout"),))
valuation.YFinanceFundamentalsProvider = OfflineProvider
cli.run_daily = partial(cli.run_daily, clock=lambda: now)
assert cli.main(["daily", "valuation"]) == 0
assert "streamlit" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", script, now.isoformat()],
                   env=os.environ.copy(), check=True, timeout=120)
    first, second = entries
    with closing(store.open_store(settings.db_path)) as db:
        overview, detail = _read(db, first)
        assert detail.revision == 1
        assert overview.rows[0].has_model_value
        assert overview.rows[1].key == second.instrument_id
        assert overview.rows[1].status is Status.ASSUMPTIONS_MISSING


def test_standalone_valuation_requires_saved_depot(backend, tmp_path):
    """A fresh master database needs the depot-watchlist step first."""
    settings = replace(backend[0], db_path=tmp_path / "empty-master.sqlite")
    assert daily.run_daily(settings, step="valuation", clock=lambda: WEDNESDAY).status == "failed"


def test_backend_private_store_still_requires_safe_path():
    """The owner-process constructor preserves ordinary filesystem checks."""
    with pytest.raises(PrivateStorageError, match="PORTFOLIO_PRIVATE_DATA_DIR"):
        PrivateDatabase.for_backend("")
    with pytest.raises(PrivateStorageError, match="PORTFOLIO_PRIVATE_DATA_DIR"), (
        PrivateDatabase.for_backend("synthetic-relative-path").transaction()
    ):
        pytest.fail("relative paths must fail before opening the database")
