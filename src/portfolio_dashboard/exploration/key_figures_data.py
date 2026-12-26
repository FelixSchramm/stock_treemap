"""Stored analysis header data without calculation or UI imports."""

from dataclasses import dataclass

NA = "n. v."


@dataclass
class KeyFigure:
    """One KPI tile with preformatted texts and an optional sparkline.

    ``help`` is Streamlit's tooltip and may end in the cause of an "n. v."; ``reason`` is that cause
    alone. It is ``None`` with a value and in snapshots stored before the field existed.
    """

    label: str
    value: str = NA
    delta: str | None = None
    chart: list[float] | None = None
    chart_type: str = "line"
    help: str = ""
    reason: str | None = None


@dataclass(frozen=True)
class KeyFiguresData:
    """The analysis header's ordered tiles or its unavailable caption."""

    figures: tuple[KeyFigure, ...]
    reason: str | None = None
