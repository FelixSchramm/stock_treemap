"""Typed valuation results shared by the snapshot reader and writer, and the texts both apps derive."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.fundamentals_loader import (
    NOTE_DEFERRED,
    FundamentalsEntry,
    FundamentalsStatus,
)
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

    @property
    def shown_target_price(self) -> Decimal | None:
        """Return the target price; schema 1 stored it inside the price comparison only."""
        if self.target_price is None and self.value_per_share is not None and self.comparison is not None:
            return self.comparison.calculation.result.target_price
        return self.target_price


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


def editable_document(detail: ValuationDetail, now: datetime) -> ScenarioDocument | None:
    """Return the scenario state an editor may change.

    :param detail: Stored detail of the security.
    :param now: Reference time of a first, still unsaved state.
    :return: Stored state of the selected report, a new state if none was ever stored, else ``None``.
    """
    report = detail.fundamentals.report_set
    if report is None:
        return None
    document = detail.document
    if document is not None and document.originals.input_version == report.input_version:
        return document
    return vd.new_document(report, now) if detail.revision is None else None


def source_check_lines(entry: FundamentalsEntry | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Describe the current reconciliation of the report source.

    :param entry: Stored fundamentals of the security.
    :return: Status lines and one line per deviation above 1 %.
    """
    if entry is None:
        return (), ()
    notes = []
    if entry.edgar_status is not None:
        if entry.edgar_status == NOTE_DEFERRED:
            notes.append("SEC EDGAR wird beim nächsten Laden erneut berücksichtigt.")
        else:
            basis = "yfinance" if entry.report_set is not None else "n. v."
            notes.append(f"SEC EDGAR nicht verfügbar ({entry.edgar_status}). Datenbasis {basis}.")
    if entry.report_set is None or entry.report_set.report_source is None:
        return tuple(notes), ()
    control = {
        FundamentalsStatus.CURRENT: "Vergleichswerte von yfinance.",
        FundamentalsStatus.CACHED: "Vergleichswerte aus einem früheren yfinance-Abruf.",
    }.get(entry.control_status, "yfinance-Vergleichsdaten fehlen.")
    notes.append(f"Datenbasis SEC EDGAR. {control}")
    mismatches = []
    for mismatch in entry.source_mismatches:
        unit = vd.unit_hint(mismatch.field, entry.report_set.currency)
        mismatches.append(
            f"{vd.FIELD_NAMES[mismatch.field]} · {vd.period_label(mismatch.period)} · "
            f"EDGAR {vd.format_money(mismatch.edgar_value)} {unit} · "
            f"yfinance {vd.format_money(mismatch.yfinance_value)} {unit} · "
            f"{vd.format_percent(mismatch.deviation)} ({mismatch.code})"
        )
    return tuple(notes), tuple(mismatches)
