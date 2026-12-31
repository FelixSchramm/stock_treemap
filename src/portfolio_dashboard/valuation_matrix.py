"""2x2 matrix combining DCF base safety margin and daily SMA200 status (#161).

Pure classification, filtering and German display-text helpers operating on the
shared ``OverviewRow`` contract from ``valuation_rows``. Imports neither
Streamlit, web views nor data providers; ``valuation_overview`` re-exports these
symbols so existing callers and the snapshot codec remain unchanged.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum

from portfolio_dashboard.price_comparison import ComparisonNote, PriceComparison
from portfolio_dashboard.technicals import Sma200Result, Sma200Status
from portfolio_dashboard.treemap import format_sma200
from portfolio_dashboard.valuation_rows import (
    _COVERED,
    OverviewRow,
    Status,
    comparison_reason_text,
    format_amount,
)


class MarginStatus(Enum):
    """Whether the validated base-scenario comparison reaches the safety margin."""

    REACHED = "Sicherheitsabschlag erreicht"
    NOT_REACHED = "Sicherheitsabschlag nicht erreicht"


class TrendBand(Enum):
    """Two-column SMA200 trend classification from the shared #158 daily status."""

    ABOVE_SMA200 = "über SMA200"
    AT_OR_BELOW_SMA200 = "auf/unter SMA200"


MATRIX_ROW_ORDER = (MarginStatus.REACHED, MarginStatus.NOT_REACHED)
MATRIX_COLUMN_ORDER = (TrendBand.ABOVE_SMA200, TrendBand.AT_OR_BELOW_SMA200)

MATRIX_TITLE = "DCF-Sicherheitsabschlag und SMA200-Status"
MATRIX_CAPTION = (
    "Zeilen: persönlicher Sicherheitsabschlag im DCF-Basisszenario "
    "(erreicht bei Kurs ≤ Zielpreis bzw. Kurs-Abschlag ≥ Vorgabe) · "
    "Spalten: letzter abgeschlossener Schlusskurs gegenüber SMA200 "
    "(„über SMA200“ vs. „auf/unter SMA200“)."
)
MATRIX_EMPTY_NOTE = "Keine betrachteten Aktien für die aktuelle Filterauswahl."
MATRIX_CELL_EMPTY_NOTE = "Keine zugeordneten Titel."
ALL_ASSIGNED_NOTE = "Alle betrachteten Aktien konnten einem Feld zugeordnet werden."


@dataclass(frozen=True, slots=True)
class MatrixEntry:
    """One security placed into a single cell of the 2x2 valuation-trend matrix."""

    row: OverviewRow
    margin_status: MarginStatus
    trend_band: TrendBand
    sma200_label: str
    compared_price_label: str
    compared_target_label: str
    compared_via_eur: bool
    discount_label: str
    margin_label: str
    listing_label: str
    price_stand_label: str
    valuation_stand_label: str


@dataclass(frozen=True, slots=True)
class MatrixCell:
    """One quadrant of the 2x2 matrix."""

    margin_status: MarginStatus
    trend_band: TrendBand
    entries: tuple[MatrixEntry, ...]

    @property
    def title(self) -> str:
        """Descriptive German quadrant title naming both properties.

        :return: Combined German label of valuation and trend axis.
        """
        return f"{self.margin_status.value} · {self.trend_band.value}"


@dataclass(frozen=True, slots=True)
class UnassignedMatrixEntry:
    """One considered security kept outside the four matrix cells with its reasons."""

    row: OverviewRow
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ValuationTrendMatrix:
    """2x2 matrix combining base DCF safety margin and daily SMA200 status."""

    cells: tuple[MatrixCell, ...]
    unassigned: tuple[UnassignedMatrixEntry, ...]

    def cell(self, margin_status: MarginStatus, trend_band: TrendBand) -> MatrixCell:
        """Return the quadrant for the given row and column.

        :param margin_status: Row classification (reached or not reached).
        :param trend_band: Column classification (above or at/below SMA200).
        :return: Matching ``MatrixCell``.
        """
        return next(
            item
            for item in self.cells
            if item.margin_status is margin_status and item.trend_band is trend_band
        )

    @property
    def assigned_count(self) -> int:
        """Number of securities placed in the four matrix cells.

        :return: Total entries across all four quadrants.
        """
        return sum(len(item.entries) for item in self.cells)

    @property
    def considered_count(self) -> int:
        """Total considered securities (assigned plus unassigned).

        :return: Count of deduplicated considered entries.
        """
        return self.assigned_count + len(self.unassigned)


def _compared_target_price(comparison: PriceComparison) -> Decimal | None:
    """Target price in the comparison currency of a validated comparison.

    :param comparison: Base-scenario ``PriceComparison``.
    :return: Target price in ``comparison.comparison_currency``, or ``None``.
    """
    if ComparisonNote.COMPARED_VIA_EUR in comparison.notes:
        return comparison.eur.target_price
    return comparison.target_price


def safety_margin_status(
    comparison: PriceComparison | None,
    safety_margin: Decimal | None,
) -> tuple[MarginStatus | None, str | None]:
    """Classify whether the validated base comparison reaches the safety margin.

    Reached means ``price <= target_price`` in comparable units, equivalently
    ``discount_to_model_percent >= safety_margin * 100`` on the same scale.

    :param comparison: Validated ``PriceComparison`` of the base scenario.
    :param safety_margin: Personal safety margin fraction in ``[0, 1)``, or ``None``.
    :return: Pair of ``(MarginStatus, None)`` when classifiable, or ``(None, reason)``.
    """
    if comparison is None:
        return None, "Basisszenario fehlt"
    if not comparison.comparable:
        return None, f"Kein gültiger Kursvergleich: {comparison_reason_text(comparison)}"
    if safety_margin is None:
        return None, "Sicherheitsabschlag im Basisszenario fehlt"
    compared_target = _compared_target_price(comparison)
    if compared_target is None or comparison.compared_price is None:
        return None, "Zielpreis im Basisszenario fehlt"
    if comparison.compared_price <= compared_target:
        return MarginStatus.REACHED, None
    return MarginStatus.NOT_REACHED, None


def trend_band_for(result: Sma200Result) -> tuple[TrendBand | None, str | None]:
    """Map the shared #158 daily SMA200 result onto the two matrix columns.

    :param result: Daily SMA200 comparison from ``technicals.daily_sma200``.
    :return: Pair of ``(TrendBand, None)`` or ``(None, German reason)``.
    """
    if result.status is Sma200Status.ABOVE:
        return TrendBand.ABOVE_SMA200, None
    if result.status in (Sma200Status.AT, Sma200Status.BELOW):
        return TrendBand.AT_OR_BELOW_SMA200, None
    return None, f"Trend (SMA200): {format_sma200(result)}"


def _valuation_axis_status(
    row: OverviewRow,
) -> tuple[MarginStatus | None, tuple[str, ...]]:
    """Classify the valuation axis of one considered row or return blocking reasons.

    :param row: Overview row of a considered security.
    :return: Pair of ``(MarginStatus | None, reasons)``.
    """
    if row.status is Status.IDENTITY_MISSING:
        return None, ("Zuordnung fehlt (kein verifiziertes Listing)",)
    if row.status not in _COVERED:
        if row.status is Status.ASSUMPTIONS_MISSING:
            return None, ("Basisszenario fehlt (Annahmen fehlen)",)
        return None, (row.status_text,)
    if row.base.value is None or row.base.comparison is None:
        detail = f" ({row.base.reason})" if row.base.reason else ""
        return None, (f"Basisszenario fehlt{detail}",)
    status, reason = safety_margin_status(row.base.comparison, row.base_safety_margin)
    if status is not None:
        return status, ()
    reasons = [reason] if reason else []
    if not row.base.comparison.comparable and row.base_safety_margin is None:
        reasons.append("Sicherheitsabschlag im Basisszenario fehlt")
    return None, tuple(dict.fromkeys(reasons))


def _price_stand_label(row: OverviewRow, comparison: PriceComparison) -> str:
    """Build a traceable German description of the price stand behind a comparison.

    :param row: Overview row providing source label and optional session date.
    :param comparison: Validated base-scenario price comparison.
    :return: Traceable price-stand text.
    """
    snapshot = comparison.snapshot
    source = row.price_source.replace(", Kursstand unbekannt", "").strip(", ")
    if snapshot.price_observed_at is not None:
        stand = f"Kursstand {snapshot.price_observed_at:%d.%m.%Y, %H:%M %Z}"
        return f"{stand} ({source})" if source else stand
    if row.price_session_date is not None:
        stand = f"Kursstand {row.price_session_date:%d.%m.%Y}"
        return f"{stand} ({source})" if source else stand
    if snapshot.price_retrieved_at is not None:
        retrieved = f"Abruf {snapshot.price_retrieved_at:%d.%m.%Y, %H:%M %Z}"
        detail = f"{source}, {retrieved}" if source else retrieved
        return f"Kursstand unbekannt ({detail})"
    return f"Kursstand unbekannt ({source})" if source else "Kursstand unbekannt"


def build_valuation_trend_matrix(rows: Sequence[OverviewRow]) -> ValuationTrendMatrix:
    """Group considered securities into the 2x2 safety-margin and SMA200 matrix.

    Each verified security appears at most once. Excluded product types (ETFs,
    derivatives) are ignored; considered entries missing either axis are listed
    in ``unassigned`` with all applicable reasons.

    :param rows: Overview rows (already filtered/sorted by the view).
    :return: Complete ``ValuationTrendMatrix`` with four cells and unassigned entries.
    """
    buckets: dict[tuple[MarginStatus, TrendBand], list[MatrixEntry]] = {
        (margin_status, trend_band): []
        for margin_status in MATRIX_ROW_ORDER
        for trend_band in MATRIX_COLUMN_ORDER
    }
    unassigned: list[UnassignedMatrixEntry] = []
    seen_keys: set[str] = set()

    for row in rows:
        if not row.considered:
            continue
        if row.key is not None:
            if row.key in seen_keys:
                continue
            seen_keys.add(row.key)
        margin_status, valuation_reasons = _valuation_axis_status(row)
        trend_band, trend_reason = (
            (None, None)
            if row.status is Status.IDENTITY_MISSING
            else trend_band_for(row.daily_sma200)
        )
        if margin_status is not None and trend_band is not None:
            comparison = row.base.comparison
            assert comparison is not None
            compared_target = _compared_target_price(comparison)
            buckets[(margin_status, trend_band)].append(
                MatrixEntry(
                    row=row,
                    margin_status=margin_status,
                    trend_band=trend_band,
                    sma200_label=format_sma200(row.daily_sma200),
                    compared_price_label=format_amount(
                        comparison.compared_price, comparison.comparison_currency
                    ),
                    compared_target_label=format_amount(
                        compared_target, comparison.comparison_currency
                    ),
                    compared_via_eur=ComparisonNote.COMPARED_VIA_EUR in comparison.notes,
                    discount_label=row.base.discount_label,
                    margin_label=row.margin_label,
                    listing_label=row.listing_label,
                    price_stand_label=_price_stand_label(row, comparison),
                    valuation_stand_label=f"Bewertung: {row.stand_short}",
                )
            )
        else:
            combined = tuple(
                dict.fromkeys(
                    (
                        *valuation_reasons,
                        *((trend_reason,) if trend_reason else ()),
                    )
                )
            )
            unassigned.append(UnassignedMatrixEntry(row=row, reasons=combined))

    cells = tuple(
        MatrixCell(
            margin_status,
            trend_band,
            tuple(buckets[(margin_status, trend_band)]),
        )
        for margin_status in MATRIX_ROW_ORDER
        for trend_band in MATRIX_COLUMN_ORDER
    )
    return ValuationTrendMatrix(cells=cells, unassigned=tuple(unassigned))


def filter_matrix(
    matrix: ValuationTrendMatrix, rows: Sequence[OverviewRow]
) -> ValuationTrendMatrix:
    """Select and order already classified entries using the visible row indices.

    :param matrix: Stored matrix of all rows.
    :param rows: Visible considered rows in table order.
    :return: Matrix of the visible entries in the same order.
    """
    order = {row.index: i for i, row in enumerate(rows)}

    def visible(entries):
        """Return the visible matrix entries in the chosen table order."""
        return tuple(
            sorted(
                (entry for entry in entries if entry.row.index in order),
                key=lambda entry: order[entry.row.index],
            )
        )

    return ValuationTrendMatrix(
        tuple(replace(cell, entries=visible(cell.entries)) for cell in matrix.cells),
        visible(matrix.unassigned),
    )


def matrix_entry_texts(item: MatrixEntry) -> tuple[str, str, str, str]:
    """Texts of one security in a matrix field.

    :param item: Entry of a matrix cell.
    :return: Name with ticker, listing suffix (may be empty), price comparison and data stand.
    """
    operator = "≤" if item.margin_status is MarginStatus.REACHED else ">"
    eur_hint = " (über EUR)" if item.compared_via_eur else ""
    ticker = f" ({item.row.ticker})" if item.row.ticker else ""
    return (
        f"{item.row.name}{ticker}",
        f" · Listing: {item.listing_label}" if item.listing_label else "",
        f"Kurs {item.compared_price_label} {operator} Zielpreis {item.compared_target_label}{eur_hint} "
        f"(Abschlag {item.discount_label} / Vorgabe {item.margin_label}) · {item.sma200_label}",
        f"{item.price_stand_label} · {item.valuation_stand_label}",
    )


def matrix_summary(matrix: ValuationTrendMatrix) -> str:
    """Count the assigned and unassigned securities of a matrix.

    :param matrix: Matrix to summarize.
    :return: German summary sentence with assigned and unassigned counts.
    """
    return (
        f"Zugeordnet: {matrix.assigned_count} von {matrix.considered_count} "
        f"betrachteten Aktien · Nicht zugeordnet: {len(matrix.unassigned)}."
    )


def unassigned_texts(item: UnassignedMatrixEntry) -> tuple[str, str]:
    """Return the name of an unassigned security and the listing and reasons after it.

    :param item: Entry kept outside the four matrix cells.
    :return: Pair of display name and suffix starting with optional listing and reasons.
    """
    listing = f" ({item.row.listing_label})" if item.row.listing_label else ""
    return item.row.name, f"{listing}: {'; '.join(item.reasons)}"
