"""Synthetic inputs of the valuation overview for the demo mode (#79).

Offline and invented: the demo depot is re-read with the demo registry so one of
its positions resolves to a verified listing (the shared security of the demo
Watchlist), and the demo scenario reader serves an invented, clearly synthetic
document. Nothing here touches the protected store, a provider or a real identity.
"""

from dataclasses import replace
from decimal import Decimal
from functools import lru_cache

import streamlit as st

from portfolio_dashboard.dcf import calculate_scenarios
from portfolio_dashboard.demo import (
    DEMO_TIMESTAMP,
    demo_snapshot,
    demo_technical_signals,
)
from portfolio_dashboard.fundamentals_demo import (
    DEMO_MATRIX_EQUAL_ID,
    DEMO_MATRIX_NOT_REACHED_BELOW_ID,
    DEMO_MATRIX_REACHED_ABOVE_ID,
    DEMO_VALUED_ID,
    DemoScenarioSource,
    demo_fundamentals_loader,
    demo_registry,
    demo_scenario_document,
)
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.models import (
    Position,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.private_store import PrivateDatabase
from portfolio_dashboard.scenarios import ScenarioRepository
from portfolio_dashboard.technicals import Sma200Result, Sma200Status, TechnicalSignals
from portfolio_dashboard.valuation_overview import OverviewSource
from portfolio_dashboard.valuations import PortfolioValuation, value_portfolio

DEMO_PORTFOLIO_STOCK = "Demo-Aktie A"


@lru_cache(maxsize=1)
def _demo_base_target_price() -> Decimal:
    """Return the exact base-scenario target price of the synthetic demo plan.

    :return: Unrounded per-share target price in EUR.
    """
    loader = demo_fundamentals_loader()
    listing = next(
        item
        for item in demo_registry()
        if item.instrument.instrument_id == DEMO_MATRIX_EQUAL_ID
    )
    entry = loader.load([listing.instrument]).entry(listing.instrument)
    assert entry.report_set is not None
    document = demo_scenario_document(entry.report_set)
    assumptions = tuple(s.assumptions for s in document.scenarios)
    base = calculate_scenarios(document.effective_report_set(), assumptions).get(
        Scenario.BASE
    )
    assert base is not None and base.result.target_price is not None
    return base.result.target_price


def _matrix_demo_specs() -> tuple[tuple[str, str, str, Decimal, Sma200Status], ...]:
    """Synthetic extra stocks so the overview demo covers all four matrix cells.

    :return: Tuple of ``(instrument_id, name, ticker, price_eur, sma200_status)``.
    """
    return (
        (
            DEMO_MATRIX_REACHED_ABOVE_ID,
            "Demo-Aktie Wert",
            "DEMO-W",
            Decimal("95"),
            Sma200Status.ABOVE,
        ),
        (
            DEMO_MATRIX_EQUAL_ID,
            "Demo-Aktie Ziel",
            "DEMO-Z",
            _demo_base_target_price(),
            Sma200Status.AT,
        ),
        (
            DEMO_MATRIX_NOT_REACHED_BELOW_ID,
            "Demo-Aktie Trend",
            "DEMO-T",
            Decimal("125"),
            Sma200Status.BELOW,
        ),
    )


def demo_overview_valuation() -> PortfolioValuation:
    """The demo depot tied to verified demo listings for the Innerer-Wert overview.

    Only this overview reads it; the Depot view keeps the unchanged demo snapshot.

    :return: Valued synthetic portfolio covering all four matrix quadrants.
    """
    registry = demo_registry()
    by_id = {
        (item.instrument.instrument_id, item.instrument.trading_venue): item
        for item in registry
    }
    listing = by_id[(DEMO_VALUED_ID, "FRA")]
    snapshot = demo_snapshot()
    base_positions = tuple(
        replace(
            position,
            instrument=replace(
                listing.instrument, display_ticker=position.instrument.display_ticker
            ),
        )
        if position.name == DEMO_PORTFOLIO_STOCK
        else position
        for position in snapshot.positions
    )
    extra_positions = tuple(
        Position(
            name=name,
            quantity=Decimal("10"),
            instrument=replace(
                by_id[(instrument_id, "FRA")].instrument, display_ticker=ticker
            ),
            category="Demo",
            source_row=len(base_positions) + offset,
            imported_at=DEMO_TIMESTAMP,
            valuation=Valuation(
                price,
                ValueStatus.AVAILABLE,
                Provenance(ValuationSource.SHEET, DEMO_TIMESTAMP, DEMO_TIMESTAMP),
                QuoteUnit("EUR", Decimal("1")),
            ),
        )
        for offset, (instrument_id, name, ticker, price, _) in enumerate(
            _matrix_demo_specs(), start=1
        )
    )
    return value_portfolio(
        replace(snapshot, positions=base_positions + extra_positions), registry
    )


def demo_overview_signals() -> tuple[TechnicalSignals, ...]:
    """Synthetic SMA200 signals aligned with ``demo_overview_valuation().groups``.

    :return: Tuple of ``TechnicalSignals`` matching the demo overview groups.
    """
    extra = tuple(
        TechnicalSignals(
            current_price=price,
            currency="EUR",
            daily_sma200=Sma200Result(status),
        )
        for _, _, _, price, status in _matrix_demo_specs()
    )
    return demo_technical_signals() + extra


DEMO_REPOSITORY_KEY = "valuation.demo_repository"


class _LazyRepository:
    """Demo scenario store of this session, created on first use.

    ``PrivateDatabase`` in demo mode owns an empty temporary database per handle, so
    the handle lives in the session: edits survive reruns, never the session, and never
    touch the protected store. Construction does no IO.
    """

    def _repository(self) -> ScenarioRepository:
        held = st.session_state.get(DEMO_REPOSITORY_KEY)
        if held is None:
            held = ScenarioRepository(PrivateDatabase())
            st.session_state[DEMO_REPOSITORY_KEY] = held
        return held

    def get(self, identity, **kwargs):
        return self._repository().get(identity, **kwargs)

    def save(self, document):
        return self._repository().save(document)


def demo_valuation_source() -> OverviewSource:
    """Synthetic overview source for demo mode with aligned SMA200 signals.

    :return: Configured ``OverviewSource`` for the demo Innerer-Wert view.
    """
    source = DemoScenarioSource(demo_fundamentals_loader(), _LazyRepository())
    return OverviewSource(
        demo_registry(),
        source.get,
        lambda: DEMO_TIMESTAMP,
        demo_overview_valuation(),
        True,
        source.save,
        demo_overview_signals(),
    )
