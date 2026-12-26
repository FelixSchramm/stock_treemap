"""Market-wide sentiment indicators: catalog, readings and staleness rules.

Pure domain module without UI, web or network code. The indicators describe the
market as a whole and are unrelated to the company ``Sentiment`` topics. Rules
and source policy: ``docs/MARKET_SENTIMENT.md`` and ADR 0016.

A missing value is ``None`` with a reason code, never zero. The status of a
reading is derived from ``now`` on every call and is never stored, so no
fallback can make an old observation look current.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum, auto
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
# A value whose observation date is more Berlin calendar days old is stale, unless its indicator sets
# its own limit.
STALE_AFTER_DAYS = 4
# Reason code -> German text. A new way to miss a value needs an entry here.
REASON_TEXTS = {
    "ecb_no_valid_value": "Die EZB-Datei enthält keinen gültigen Wert.",
    "ecb_unavailable": "Der EZB-Abruf ist fehlgeschlagen.",
    "ecb_unreadable": "Die EZB-Datei ist nicht lesbar oder enthält nicht die erwarteten Spalten.",
    "fred_no_valid_value": "Die FRED-Datei enthält keinen gültigen Wert.",
    "feed_unapproved_no_manual": "Kein freigegebener Abruf und kein manueller Wert.",
    "fred_unavailable": "Der FRED-Abruf ist fehlgeschlagen.",
    "fred_unreadable": "Die FRED-Datei ist nicht lesbar oder enthält nicht die erwartete Reihe.",
    "manual_file_missing": "Die Datei mit manuellen Werten fehlt oder ist nicht zugänglich.",
    "manual_file_unreadable": "Die Datei mit manuellen Werten ist keine lesbare JSON-Liste.",
    "manual_unknown_indicator": "Der manuelle Eintrag nennt keine bekannte Kennzahl.",
    "manual_invalid_entry": "Der manuelle Eintrag hat unbekannte, doppelte oder ungültige Felder.",
    "manual_invalid_value": "Der manuelle Eintrag hat keinen gültigen Zahlenwert.",
    "manual_invalid_date": "Der manuelle Eintrag hat ein fehlendes, ungültiges oder künftiges Datum.",
    "manual_unsafe_source": "Der manuelle Eintrag hat keine sichere HTTPS-Quelle.",
}


class RetrievalKind(StrEnum):
    """How a reading was obtained."""

    OFFICIAL_CSV = auto()
    MANUAL = auto()
    UNAPPROVED_DISABLED = auto()


class ReadingStatus(StrEnum):
    """Quality of a reading at a given time."""

    FRESH = auto()
    STALE = auto()
    MANUAL_FALLBACK = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True)
class IndicatorDefinition:
    """Fixed facts of one indicator; ``name`` and ``cadence`` are shown to the user."""

    id: str
    name: str
    unit: str
    source_url: str
    citation: str
    cadence: str = "täglich"
    stale_after_days: int = STALE_AFTER_DAYS
    decimals: int = 2  # shown decimal places


CATALOG = {definition.id: definition for definition in (
    IndicatorDefinition(
        "fear_and_greed", "Fear & Greed Index (USA)", "0–100",
        "https://edition.cnn.com/markets/fear-and-greed",
        "CNN Business, Fear & Greed Index",
    ),
    IndicatorDefinition(
        "vix", "VIX", "Punkte",
        "https://fred.stlouisfed.org/series/VIXCLS",
        "Cboe, CBOE Volatility Index: VIX [VIXCLS], abgerufen über FRED, "
        "Federal Reserve Bank of St. Louis",
    ),
    IndicatorDefinition(
        "vdax_new", "VDAX-NEW", "Punkte",
        "https://stoxx.com/index/DE000A0DMX99/",
        "STOXX, VDAX-NEW",
    ),
    IndicatorDefinition(
        "high_yield_spread", "High-Yield-Spread (USA)", "%",
        "https://fred.stlouisfed.org/series/BAMLH0A0HYM2",
        "ICE Data Indices, ICE BofA US High Yield Index Option-Adjusted Spread "
        "[BAMLH0A0HYM2], abgerufen über FRED, Federal Reserve Bank of St. Louis",
    ),
    # The ECB publishes the daily values of the New CISS about once a week, and typical values are
    # near 0.01, so it needs a longer limit and one decimal more.
    IndicatorDefinition(
        "ciss_euro", "Stressindex Euroraum (EZB)", "0–1",
        "https://data.ecb.europa.eu/data/datasets/CISS/CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX",
        "Quelle: EZB-Statistik (ECB statistics), New CISS [CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX]",
        "Tageswerte, meist wöchentlich veröffentlicht", stale_after_days=14, decimals=3,
    ),
    IndicatorDefinition(
        "ciss_us", "Stressindex USA (EZB)", "0–1",
        "https://data.ecb.europa.eu/data/datasets/CISS/CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX",
        "Quelle: EZB-Statistik (ECB statistics), New CISS [CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX]",
        "Tageswerte, meist wöchentlich veröffentlicht", stale_after_days=14, decimals=3,
    ),
)}


@dataclass(frozen=True)
class SentimentReading:
    """One observation of an indicator, or the reason why there is none.

    ``source_url``, ``label`` and ``recorded_at`` carry what a manual entry
    supplied; a label is never derived from the value. ``reason`` explains a
    missing value and may also name an outage on a retained value.
    """

    indicator_id: str
    retrieval: RetrievalKind
    value: Decimal | None = None
    as_of: date | None = None  # observation date
    fetched_at: datetime | None = None
    source_url: str | None = None
    label: str | None = None
    recorded_at: datetime | None = None
    reason: str | None = None  # key of REASON_TEXTS

    def __post_init__(self) -> None:
        """Reject a gap without a reason and a value without an observation date.

        :raises ValueError: for an unknown reason code or a missing counterpart
        """
        if self.reason is not None and self.reason not in REASON_TEXTS:
            raise ValueError(f"unknown reason code: {self.reason!r}")
        if self.value is None:
            if self.reason is None:
                raise ValueError("a missing value needs a reason")
        elif self.as_of is None:
            raise ValueError("a value needs its observation date")


def age_days(reading: SentimentReading, now: datetime) -> int | None:
    """Count the Berlin calendar days since the observation date.

    :param reading: reading to date
    :param now: timezone-aware current time
    :return: age in days, ``None`` without a value
    :raises ValueError: if ``now`` is naive, as its Berlin day would depend on the host
    """
    if now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if reading.value is None:
        return None
    return (now.astimezone(BERLIN).date() - reading.as_of).days


def evaluate_status(reading: SentimentReading, now: datetime) -> ReadingStatus:
    """Judge a reading at ``now``.

    Staleness wins over manual provenance; ``reading.retrieval`` keeps the latter.

    :param reading: reading to judge
    :param now: timezone-aware current time
    :return: status of the reading
    """
    age = age_days(reading, now)
    if age is None:
        return ReadingStatus.UNAVAILABLE
    if age > CATALOG[reading.indicator_id].stale_after_days:
        return ReadingStatus.STALE
    if reading.retrieval is RetrievalKind.MANUAL:
        return ReadingStatus.MANUAL_FALLBACK
    return ReadingStatus.FRESH


def choose_reading(
    primary: SentimentReading, manual: SentimentReading | None, now: datetime
) -> SentimentReading:
    """Pick the reading to show: fresh primary, fresh manual, then the newest value.

    The chosen reading is returned unchanged, so dates and provenance survive.

    :param primary: feed or retained reading, possibly without a value
    :param manual: operator entry for the same indicator, if there is one
    :param now: timezone-aware current time
    :return: chosen reading; without any value the manual one if present, because
        its reason tells the operator why the entry was not used
    """
    readings = [r for r in (primary, manual) if r is not None and r.value is not None]
    if not readings:
        return primary if manual is None else manual
    fresh = [r for r in readings if evaluate_status(r, now) is not ReadingStatus.STALE]
    # max() keeps the first of equal dates, so the primary wins a tie.
    return fresh[0] if fresh else max(readings, key=lambda r: r.as_of)
