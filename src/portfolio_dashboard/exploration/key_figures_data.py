"""Stored analysis header data without calculation or UI imports."""

from dataclasses import dataclass

NA = "n. v."


@dataclass
class KeyFigure:
    """One KPI tile with preformatted texts and an optional sparkline."""

    label: str
    value: str = NA
    delta: str | None = None
    chart: list[float] | None = None
    chart_type: str = "line"
    help: str = ""


@dataclass(frozen=True)
class KeyFiguresData:
    """The analysis header's ordered tiles or its unavailable caption."""

    figures: tuple[KeyFigure, ...]
    reason: str | None = None
