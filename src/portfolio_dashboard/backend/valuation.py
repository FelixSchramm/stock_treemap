"""Precompute the overview and saved-scenario details for Innerer Wert."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from portfolio_dashboard import valuation_detail as detail
from portfolio_dashboard.dcf import calculate_scenario
from portfolio_dashboard.edgar import EdgarClient
from portfolio_dashboard.fundamentals import (
    FlowPeriod,
    FundamentalReportSet,
    PeriodKind,
)
from portfolio_dashboard.fundamentals_cache import PrivateFundamentalsStore
from portfolio_dashboard.fundamentals_config import (
    FundamentalSubject,
    FundamentalSubjects,
    load_fundamental_subjects,
)
from portfolio_dashboard.fundamentals_loader import (
    NOTE_DEFERRED,
    NOTE_REFRESH_FAILED,
    FetchPolicy,
    FundamentalsBundle,
    FundamentalsEntry,
    FundamentalsLoader,
    FundamentalsStatus,
)
from portfolio_dashboard.fundamentals_normalization import _fiscal_year_end_matches
from portfolio_dashboard.fundamentals_provider import YFinanceFundamentalsProvider
from portfolio_dashboard.instruments import VerifiedListing
from portfolio_dashboard.price_comparison import PriceComparison
from portfolio_dashboard.private_store import PrivateDatabase, PrivateStorageError
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.scenarios import (
    SavedScenario,
    ScenarioConflict,
    ScenarioDocument,
    ScenarioRepository,
)
from portfolio_dashboard.treemap import _german
from portfolio_dashboard.valuation_overview import (
    Coverage,
    EvaluationContext,
    FundamentalsState,
    OverviewRow,
    Status,
    Subject,
    ValuationTrendMatrix,
    build_rows,
    build_valuation_trend_matrix,
    collect_subjects,
    coverage,
)
from portfolio_dashboard.watchlist_quotes import WatchlistBundle

from . import store
from .analysis_store import company_key, weekly_refresh_due
from .settings import BackendSettings

_SCOPE = "valuation"
_MISSING_CONFIG = "Es ist keine private Fundamentaldaten-Zuordnung eingerichtet."
PARTIAL_MESSAGE = "Bewertungsdaten sind unvollständig oder konnten nicht aktualisiert werden."


@dataclass(frozen=True)
class ValuationOverview:
    """Unfiltered rows, KPIs (including excluded kinds), matrix and global notes."""

    rows: tuple[OverviewRow, ...]
    kpis: Coverage
    matrix: ValuationTrendMatrix
    notes: tuple[str, ...]


@dataclass(frozen=True)
class SensitivityVariant:
    """Precomputed grid for one pair of step widths from the detail view."""

    wacc_step: Decimal
    growth_step: Decimal
    view: detail.SensitivityView


@dataclass(frozen=True)
class ScenarioDetail:
    """Saved assumptions and their result at the overview's comparison time."""

    saved: SavedScenario
    value_per_share: Decimal | None
    comparison: PriceComparison | None
    comparison_labels: tuple[str, ...]
    calculation_path: detail.CalculationPath | None
    sensitivity: tuple[SensitivityVariant, ...]
    limitations: tuple[str, ...]
    target_price: Decimal | None = None


@dataclass(frozen=True)
class ValuationDetail:
    """Presentation data and the selected report retained between refresh days."""

    fundamentals: FundamentalsEntry
    owner_digest: str
    revision: int | None
    history: detail.TableData | None
    bridge: detail.TableData | None
    sources: tuple[str, ...]
    data_notes: tuple[str, ...]
    scenarios: tuple[ScenarioDetail, ...]
    document: ScenarioDocument | None = None


def _build_loader(
    subjects: FundamentalSubjects, settings: BackendSettings, directory: str,
    clock: Callable[[], datetime], batch_size: int,
) -> FundamentalsLoader:
    """Use the same read-only sources and cache as the app from an owner process."""
    cache = PrivateFundamentalsStore.for_backend(directory)
    policy = replace(FetchPolicy.from_ttls(settings.app_config.ttls), max_fetches_per_load=batch_size)
    return FundamentalsLoader(
        subjects, YFinanceFundamentalsProvider(clock=clock), cache, policy, clock=clock,
        edgar=EdgarClient(settings.app_config.sec_user_agent, clock=clock,
                          require_access=cache.require_access),
    )


def _prior_entry(db, key: str, owner: FundamentalSubject) -> FundamentalsEntry | None:
    """Reuse a persisted report only for the same verified identity and owner inputs."""
    result = store.get_result(db, _SCOPE, key, "detail", ValuationDetail)
    if result is None:
        return None
    prior = result.payload
    entry = prior.fundamentals
    if (
        entry.identity == owner.identity
        and prior.owner_digest == owner.owner_digest()
        and (entry.report_set is None or _matches_owner(entry.report_set, owner))
    ):
        return entry
    return None


def _matches_owner(report: FundamentalReportSet, owner: FundamentalSubject) -> bool:
    """Revalidate a stored report against the current identity and fiscal expectations."""
    return (
        report.identity == owner.identity
        and report.currency == owner.expectation.reporting_currency
        and all(
            _fiscal_year_end_matches(period.end, owner.expectation)
            for observation in report.observations
            if isinstance(period := observation.period, FlowPeriod) and period.kind is PeriodKind.FISCAL_YEAR
        )
    )


def _select_entry(
    fresh: FundamentalsEntry | None, prior: FundamentalsEntry | None, document: ScenarioDocument | None,
    owner: FundamentalSubject,
) -> FundamentalsEntry:
    """Keep the previous selected report if a scheduled refresh cannot replace it."""
    if owner.identity.issues:
        return FundamentalsEntry(FundamentalsStatus.UNSUPPORTED, owner.identity,
                                 notes=tuple(i.code for i in owner.identity.issues))
    if (prior is None or prior.report_set is None) and document is not None:
        report = document.originals
        if (
            _matches_owner(report, owner)
            and report.input_version.endswith(f"/{owner.owner_digest()}")
        ):
            retrieved = max(
                (o.provenance.retrieved_at for o in report.observations if o.provenance.retrieved_at),
                default=None,
            )
            prior = FundamentalsEntry(FundamentalsStatus.CACHED, owner.identity, report_set=report,
                                      retrieved_at=retrieved, last_checked_at=retrieved)
    if fresh is None:
        return prior or FundamentalsEntry(FundamentalsStatus.UNAVAILABLE, owner.identity)
    if prior is not None and prior.report_set is not None and (
        fresh.report_set is None
        or (fresh.edgar_status is not None and prior.report_set.report_source is not None)
        or (
            fresh.failures and prior.last_checked_at is not None
            and (fresh.last_checked_at is None or fresh.last_checked_at < prior.last_checked_at)
        )
    ):
        return replace(
            prior, status=FundamentalsStatus.CACHED, last_attempt_at=fresh.last_attempt_at,
            failures=fresh.failures, edgar_status=fresh.edgar_status, retry_after=fresh.retry_after,
            notes=tuple(dict.fromkeys((*prior.notes, *fresh.notes, NOTE_REFRESH_FAILED))),
        )
    return fresh


def _comparison_labels(comparison: PriceComparison | None) -> tuple[str, ...]:
    """Label both bases of the percent comparison for direct rendering."""
    if comparison is None or not comparison.comparable:
        return ()
    discount = comparison.discount_to_model_percent
    distance = comparison.distance_to_model_percent
    if discount == 0:
        return "0 % Abschlag", "Modellwert entspricht Kurs"
    discount_text = _german(abs(discount), 2).rstrip("0").rstrip(",")
    distance_text = _german(abs(distance), 2).rstrip("0").rstrip(",")
    return (
        f"{discount_text} % {'Aufschlag' if discount < 0 else 'Abschlag'}",
        f"{distance_text} % Modellwert {'unter' if distance < 0 else 'über'} Kurs",
    )


def _scenario_detail(saved, row, document, effective) -> ScenarioDetail:
    """Reuse the overview calculation and store every supported sensitivity choice."""
    assumptions = saved.assumptions
    view = next(v for v in row.scenarios if v.scenario is assumptions.scenario)
    if effective is None or saved.model_version != document.model_version:
        return ScenarioDetail(saved, None, None, (), None, (), ())
    comparison = view.comparison
    calculation = comparison.calculation if comparison else calculate_scenario(effective, assumptions)
    path = detail.calculation_path(assumptions, calculation.result, calculation.limitations)
    blocking = detail.blocking_texts(document.issues_for(assumptions.scenario))
    variants = tuple(
        SensitivityVariant(wacc, growth, (
            detail.SensitivityView(None, (), blocking) if blocking
            else detail.sensitivity_view(effective, assumptions, wacc, growth)
        ))
        for wacc in detail.WACC_STEPS for growth in detail.GROWTH_STEPS
    )
    return ScenarioDetail(
        saved, view.value, comparison, _comparison_labels(comparison), path, variants,
        calculation.limitations, calculation.result.target_price if view.value is not None else None,
    )


def _stock_detail(entry, owner, document, row, as_of) -> ValuationDetail:
    """Build the same history and bridge shown for the currently selected report."""
    report = entry.report_set
    revision = None if document is None else document.revision
    scenarios = ()
    history = bridge = None
    sources = data_notes = ()
    effective = None
    compatible = False
    if report is not None:
        compatible = document is not None and document.originals.input_version == report.input_version
        history_document = document if compatible else detail.new_document(report, as_of)
        effective = history_document.effective_report_set()
        issues = effective.issues_at(as_of)
        history, bridge = detail.history_table(effective), detail.bridge_table(effective)
        sources = detail.source_lines(history_document, effective)
        data_notes = detail.blocking_texts(issues) + detail.advisory_texts(issues)
    if document is not None:
        scenarios = tuple(
            _scenario_detail(saved, row, document, effective if compatible else None)
            for saved in document.scenarios
        )
    return ValuationDetail(entry, owner.owner_digest(), revision, history, bridge,
                           sources, data_notes, scenarios, document)


def _request_due(db, subject: Subject, day: date) -> bool:
    """Check all verified Yahoo listings of the stock for a stored earnings date."""
    return day.weekday() == 6 or any(
        weekly_refresh_due(db, company_key(mapping.symbol), day)
        for instrument in subject.listing_instruments
        if (mapping := instrument.provider_mapping) is not None and mapping.provider == "yfinance"
    )


def refresh_valuation(
    db: sqlite3.Connection, settings: BackendSettings, day: date, clock: Callable[[], datetime],
) -> bool:
    """Load the daily inputs and replace the overview and details together."""
    depot = store.get_result(db, "depot", "", "bundle", DashboardBundle)
    registry = store.get_result(db, "depot", "", "listings", tuple[VerifiedListing, ...])
    if depot is None or registry is None:
        raise ValueError("Depot bundle and verified listings are required")
    watchlist = store.get_result(db, "watchlist", "", "bundle", WatchlistBundle)
    portfolio = depot.payload.valuation
    subjects = collect_subjects(
        portfolio, () if watchlist is None else watchlist.payload.entries,
        registry.payload, portfolio_signals=depot.payload.technical_signals,
    )
    path = settings.app_config.source.fundamentals_file
    owners = load_fundamental_subjects(path) if path else FundamentalSubjects()
    entries = {}
    resolved = {}
    due = {}
    for subject in subjects:
        for instrument in subject.listing_instruments:
            owner = owners.resolve(instrument)
            if owner is None:
                entries[instrument] = FundamentalsEntry(FundamentalsStatus.UNMAPPED)
                continue
            resolved[subject.key] = (instrument, owner)
            if not owner.identity.issues and _request_due(db, subject, day):
                due[instrument] = None
            break
    documents = {}
    details = {}
    complete = True
    if resolved:
        directory = settings.app_config.private_data_dir
        if directory is None:
            raise PrivateStorageError("path")
        repository = ScenarioRepository(PrivateDatabase.for_backend(directory))
        fresh = (
            _build_loader(owners, settings, directory, clock, len(due)).load(list(due), refresh=True).entries
            if due else {}
        )
        for key, (instrument, owner) in resolved.items():
            try:
                document = repository.get(owner.identity)
            except ScenarioConflict as exc:
                documents[key] = None
                entries[instrument] = FundamentalsEntry(
                    FundamentalsStatus.UNSUPPORTED, owner.identity, notes=(str(exc),),
                )
                complete = False
                continue
            documents[key] = document
            entry = _select_entry(fresh.get(instrument), _prior_entry(db, key, owner), document, owner)
            entries[instrument] = entry
            if instrument in due:
                complete = complete and (
                    entry.report_set is not None and not entry.failures
                    and NOTE_DEFERRED not in entry.notes and NOTE_REFRESH_FAILED not in entry.notes
                )
    as_of = clock()
    fx_rates = {
        member.fx_rate.base_currency: member.fx_rate
        for group in portfolio.groups for member in group.members
        if member.fx_rate is not None
    }
    state = FundamentalsState(FundamentalsBundle(entries, as_of), configured=bool(path))
    rows = build_rows(subjects, EvaluationContext(registry.payload, as_of, state, documents, fx_rates))
    rows = tuple(
        replace(row, status=Status.ASSUMPTIONS_MISSING, status_text=Status.ASSUMPTIONS_MISSING.value)
        if row.status is Status.NO_DATA and row.key in documents
        and (documents[row.key] is None or not documents[row.key].scenarios)
        else row
        for row in rows
    )
    for row in rows:
        if row.key in resolved:
            instrument, owner = resolved[row.key]
            details[row.key] = _stock_detail(entries[instrument], owner, documents[row.key], row, as_of)
    notes = (() if path else (_MISSING_CONFIG,)) + (() if complete else (PARTIAL_MESSAGE,))
    overview = ValuationOverview(rows, coverage(rows), build_valuation_trend_matrix(rows), notes)
    with db:
        db.execute("DELETE FROM results WHERE scope = ?", (_SCOPE,))
        store.upsert_result(db, store.Result(_SCOPE, "", "overview", day, overview))
        for key, payload in details.items():
            store.upsert_result(db, store.Result(_SCOPE, key, "detail", day, payload))
        store.upsert_snapshot(db, store.Snapshot(day, _SCOPE, overview, as_of))
    return complete
