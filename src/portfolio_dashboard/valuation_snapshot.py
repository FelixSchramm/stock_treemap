"""Typed valuation results shared by the snapshot reader and writer."""

from dataclasses import dataclass
from decimal import Decimal

from portfolio_dashboard.fundamentals_loader import FundamentalsEntry
from portfolio_dashboard.price_comparison import PriceComparison
from portfolio_dashboard.scenarios import SavedScenario, ScenarioDocument
from portfolio_dashboard.valuation_detail import (
    CalculationPath,
    SensitivityView,
    TableData,
)
from portfolio_dashboard.valuation_overview import (
    Coverage,
    OverviewRow,
    ValuationTrendMatrix,
)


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
    view: SensitivityView


@dataclass(frozen=True)
class ScenarioDetail:
    """Saved assumptions and their result at the overview's comparison time."""

    saved: SavedScenario
    value_per_share: Decimal | None
    comparison: PriceComparison | None
    comparison_labels: tuple[str, ...]
    calculation_path: CalculationPath | None
    sensitivity: tuple[SensitivityVariant, ...]
    limitations: tuple[str, ...]
    target_price: Decimal | None = None


@dataclass(frozen=True)
class ValuationDetail:
    """Presentation data and the selected report retained between refresh days."""

    fundamentals: FundamentalsEntry
    owner_digest: str
    revision: int | None
    history: TableData | None
    bridge: TableData | None
    sources: tuple[str, ...]
    data_notes: tuple[str, ...]
    scenarios: tuple[ScenarioDetail, ...]
    document: ScenarioDocument | None = None
