"""Shared row types and formatting helpers for the valuation overview and matrix.

Kept separate from ``valuation_overview`` and ``valuation_matrix`` so both modules
and the snapshot codec can share ``OverviewRow``, ``ScenarioView``, ``Status`` and
their small pure helpers without circular imports, UI code or data providers.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum

from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.price_comparison import ComparisonReason, PriceComparison
from portfolio_dashboard.technicals import Sma200Result
from portfolio_dashboard.treemap import (
    NOT_AVAILABLE,
    _german,
    format_percent,
    format_sma200,
)

MEMBERSHIP_PORTFOLIO = "Depot"
MEMBERSHIP_WATCHLIST = "Watchlist"
MEMBERSHIP_BOTH = "im Depot und auf Watchlist"

NO_VALUE = NOT_AVAILABLE
SCENARIO_LABELS = {
    Scenario.CAUTIOUS: "Vorsichtig",
    Scenario.BASE: "Basis",
    Scenario.OPTIMISTIC: "Optimistisch",
}
SCENARIO_ORDER = (Scenario.CAUTIOUS, Scenario.BASE, Scenario.OPTIMISTIC)


class Status(Enum):
    """Why a row has (or lacks) model values; the label is always shown as text."""

    VALUED = "Bewertet"
    PARTIAL = "Teilweise bewertet"
    ASSUMPTIONS_MISSING = "Annahmen fehlen"
    INCOMPLETE = "Daten/Annahmen unvollständig"
    UNCONFIRMED = "Annahmen unbestätigt"
    STALE = "Daten veraltet"
    INVALID = "Angaben ungültig"
    UNSUPPORTED = "Modell nicht unterstützt"
    DATA_CHANGED = "Fundamentaldaten geändert, Annahmen prüfen"
    NO_DATA = "Keine Fundamentaldaten"
    UNMAPPED = "Fundamentaldaten-Zuordnung fehlt"
    NOT_CONFIGURED = "Fundamentaldaten nicht eingerichtet"
    NOT_LOADED = "Fundamentaldaten noch nicht geladen"
    LOAD_FAILED = "Fundamentaldaten nicht verfügbar"
    IDENTITY_MISSING = "Zuordnung fehlt"
    EXCLUDED = "Kein Bewertungsmodell"


_COVERED = frozenset({Status.VALUED, Status.PARTIAL})

_REASON_TEXT = {
    ComparisonReason.MODEL_VALUE_UNAVAILABLE: "kein Modellwert",
    ComparisonReason.MODEL_VALUATION_AFTER_AS_OF: "Modellstichtag nach dem Vergleichszeitpunkt",
    ComparisonReason.INSTRUMENT_UNVERIFIED: "Kurs gehört zu keinem geprüften Listing",
    ComparisonReason.INSTRUMENT_MISMATCH: "Kurs gehört zu einer anderen Aktie",
    ComparisonReason.ADR_RATIO_UNSUPPORTED: "ADR: Verhältnis zur Aktie nicht bekannt",
    ComparisonReason.NOT_COMMON_SHARE: "keine Stammaktie",
    ComparisonReason.PRICE_MISSING: "Kurs fehlt",
    ComparisonReason.PRICE_INVALID: "Kurs ungültig",
    ComparisonReason.PRICE_UNIT_UNKNOWN: "Kurseinheit unbekannt",
    ComparisonReason.PRICE_PROVIDER_UNVERIFIED: "Kursanbieter nicht geprüft",
    ComparisonReason.PRICE_UNIT_MISMATCH: "Kurseinheit widerspricht dem geprüften Listing",
    ComparisonReason.PRICE_NOT_POSITIVE: "Kurs nicht positiv",
    ComparisonReason.PRICE_TIME_AFTER_AS_OF: "Kurs nach dem Vergleichszeitpunkt abgerufen",
    ComparisonReason.FX_MISSING: "Wechselkurs fehlt",
    ComparisonReason.FX_DIRECTION_MISMATCH: "Wechselkurs in falscher Richtung",
    ComparisonReason.FX_TIME_UNKNOWN: "Wechselkurszeit unbekannt",
    ComparisonReason.FX_STALE: "Wechselkurs zu alt",
    ComparisonReason.FX_TIME_AFTER_AS_OF: "Wechselkurs nach dem Vergleichszeitpunkt",
    ComparisonReason.ARITHMETIC_ERROR: "Rechenfehler im Vergleich",
}


def comparison_reason_text(comparison: PriceComparison) -> str:
    """Name why a price comparison has no percentages.

    :param comparison: Comparison that is not comparable.
    :return: German reasons, comma separated.
    """
    return ", ".join(_REASON_TEXT[r] for r in comparison.comparison_reasons)


def format_amount(value: Decimal | None, currency: str | None) -> str:
    """Per-share amount in German notation; a missing value is 'n. v.', never zero.

    :param value: Numeric amount or ``None``.
    :param currency: Currency code or ``None``.
    :return: Formatted German amount or ``n. v.``.
    """
    if value is None or currency is None:
        return NO_VALUE
    return f"{_german(value, 2)} {currency}"


@dataclass(frozen=True, slots=True)
class ScenarioView:
    """Display state of one DCF scenario within an overview row."""

    scenario: Scenario
    label: str
    value: Decimal | None
    currency: str | None
    value_label: str
    reason: str | None  # why there is no value
    comparison: PriceComparison | None = None

    @property
    def discount_label(self) -> str:
        """Formatted discount to the model value, or ``n. v.`` when unavailable.

        :return: German percentage label.
        """
        c = self.comparison
        return format_percent(None if c is None else c.discount_to_model_percent)

    @property
    def distance_label(self) -> str:
        """Formatted distance above price relative to the price, or ``n. v.``.

        :return: German percentage label.
        """
        c = self.comparison
        return format_percent(None if c is None else c.distance_to_model_percent)


@dataclass(frozen=True, slots=True, repr=False)
class OverviewRow:
    """Single deduplicated security row shown in the valuation overview and matrix."""

    index: int
    key: str | None
    detail_key: str | None  # set when the detail view (#80) can open this security
    name: str
    ticker: str | None
    category: str | None
    in_portfolio: bool
    on_watchlist: bool
    product: str
    considered: bool
    status: Status
    status_text: str
    reasons: tuple[str, ...]
    notes: tuple[str, ...]
    price_label: str
    price_source: str
    scenarios: tuple[ScenarioView, ...]
    target_label: str
    margin_label: str
    comparison_text: str
    position_text: str
    stand_short: str
    stand_lines: tuple[str, ...]
    daily_sma200: Sma200Result = Sma200Result(reason="history_unavailable")
    base_safety_margin: Decimal | None = None
    listing_label: str = ""
    price_session_date: date | None = None

    @property
    def membership(self) -> str:
        """Return whether the row belongs to Depot, Watchlist, or both.

        :return: German membership label.
        """
        if self.in_portfolio and self.on_watchlist:
            return MEMBERSHIP_BOTH
        return MEMBERSHIP_PORTFOLIO if self.in_portfolio else MEMBERSHIP_WATCHLIST

    @property
    def covered(self) -> bool:
        """Whether the row counts as covered in valuation KPIs.

        :return: ``True`` for considered rows with at least one scenario value.
        """
        return self.considered and self.status in _COVERED

    @property
    def base(self) -> ScenarioView:
        """Return the base-scenario view of this row.

        :return: ``ScenarioView`` for ``Scenario.BASE``.
        """
        return next(s for s in self.scenarios if s.scenario is Scenario.BASE)

    @property
    def has_model_value(self) -> bool:
        """Whether at least one scenario carries a numeric model value.

        :return: ``True`` if any scenario value is not ``None``.
        """
        return any(s.value is not None for s in self.scenarios)

    @property
    def discount(self) -> Decimal | None:
        """Base-scenario discount to model value in percent, if comparable.

        :return: Discount decimal or ``None``.
        """
        c = self.base.comparison
        return None if c is None else c.discount_to_model_percent

    @property
    def distance(self) -> Decimal | None:
        """Base-scenario model value above price in percent, if comparable.

        :return: Distance decimal or ``None``.
        """
        c = self.base.comparison
        return None if c is None else c.distance_to_model_percent

    def to_display_dict(self) -> dict[str, str]:
        """Table columns; every cell is plain text, scenario gaps are 'n. v.'.

        :return: Mapping of German column headings to cell strings.
        """
        return {
            "Name": self.name,
            "Ticker": self.ticker or NO_VALUE,
            "Bestand": self.membership,
            "Kurs": self.price_label
            + (f" ({self.price_source})" if self.price_source else ""),
            "Vorsichtig": self.scenarios[0].value_label,
            "Basis": self.scenarios[1].value_label,
            "Optimistisch": self.scenarios[2].value_label,
            "Kurs-Abschlag zum Basiswert (% des Basiswerts)": self.base.discount_label,
            "Basiswert über Kurs (% des Kurses)": self.base.distance_label,
            "Zielpreis (Basis)": self.target_label,
            "Status": self.status_text,
            "Datenstand": self.stand_short,
        }

    def detail_lines(self) -> tuple[str, ...]:
        """All fields as wrapping text; the first line is the heading.

        :return: Ordered German detail lines for compact display.
        """
        head = self.name + (f" ({self.ticker})" if self.ticker else "")
        lines = [
            head,
            f"Bestand: {self.membership}",
            f"Produktart: {self.product}",
            f"Kategorie: {self.category or 'Ohne Kategorie'}",
            f"Status: {self.status_text}",
            f"Kurs: {self.price_label}"
            + (f" ({self.price_source})" if self.price_source else ""),
        ]
        for view in self.scenarios:
            part = f"Modellwert {view.label}: {view.value_label}"
            if view.value is None and view.reason:
                part += f" ({view.reason})"
            elif view.comparison is not None and view.comparison.comparable:
                part += (
                    f" · Kurs-Abschlag zum Modellwert {view.discount_label}"
                    f" · Modellwert über Kurs {view.distance_label}"
                )
            lines.append(part)
        lines.append(f"Kursvergleich (Basis): {self.comparison_text}")
        if self.position_text:
            lines.append(self.position_text)
        lines.append(f"Persönlicher Zielpreis (Basis): {self.target_label}")
        lines.append(f"Sicherheitsabschlag (Basis): {self.margin_label}")
        lines.append(f"Trend (SMA200): {format_sma200(self.daily_sma200)}")
        lines.extend(self.stand_lines)
        lines.extend(f"Grund: {reason}" for reason in self.reasons)
        lines.extend(f"Hinweis: {note}" for note in self.notes)
        return tuple(lines)
