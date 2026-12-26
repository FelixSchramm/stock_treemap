"""Catalog, staleness and fallback rules of the market sentiment domain model."""

import ast
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_dashboard import market_sentiment
from portfolio_dashboard.backend import codec
from portfolio_dashboard.market_sentiment import (
    BERLIN,
    CATALOG,
    REASON_TEXTS,
    ReadingStatus,
    RetrievalKind,
    SentimentReading,
    age_days,
    choose_reading,
    evaluate_status,
)

NOW = datetime(2026, 12, 24, 12, tzinfo=BERLIN)


def _reading(age: int, retrieval: RetrievalKind = RetrievalKind.OFFICIAL_CSV,
             value: str = "18.45") -> SentimentReading:
    """Build a synthetic VIX reading observed ``age`` days before ``NOW``."""
    return SentimentReading("vix", retrieval, Decimal(value),
                            NOW.date() - timedelta(days=age))


def _gap(reason: str = "fred_no_valid_value",
         retrieval: RetrievalKind = RetrievalKind.OFFICIAL_CSV) -> SentimentReading:
    """Build a reading without a value."""
    return SentimentReading("vix", retrieval, reason=reason)


def test_catalog_defines_the_indicators():
    """Units, links, cadence and the citations are explicit."""
    assert {key: d.unit for key, d in CATALOG.items()} == {
        "fear_and_greed": "0–100", "vix": "Punkte", "vdax_new": "Punkte",
        "high_yield_spread": "%", "ciss_euro": "0–1", "ciss_us": "0–1",
    }
    assert list(CATALOG)[-2:] == ["ciss_euro", "ciss_us"]
    for key, definition in CATALOG.items():
        assert definition.id == key
        assert definition.name and definition.citation
        assert definition.source_url.startswith("https://")
        stress = key.startswith("ciss_")
        assert definition.cadence == ("Tageswerte, meist wöchentlich veröffentlicht" if stress else "täglich")
        assert (definition.stale_after_days, definition.decimals) == ((14, 3) if stress else (4, 2))
    for key, area in (("ciss_euro", "U2"), ("ciss_us", "US")):
        series = f"CISS.D.{area}.Z0Z.4F.EC.SS_CIN.IDX"
        assert CATALOG[key].citation == f"Quelle: EZB-Statistik (ECB statistics), New CISS [{series}]"
        assert CATALOG[key].source_url == f"https://data.ecb.europa.eu/data/datasets/CISS/{series}"
    assert "Cboe" in CATALOG["vix"].citation and "FRED" in CATALOG["vix"].citation
    assert "ICE BofA" in CATALOG["high_yield_spread"].citation
    assert "FRED" in CATALOG["high_yield_spread"].citation


@pytest.mark.parametrize(("age", "status"), [
    (0, ReadingStatus.FRESH), (3, ReadingStatus.FRESH), (4, ReadingStatus.FRESH),
    (5, ReadingStatus.STALE),
])
def test_stale_after_four_calendar_days(age, status):
    """Exactly four days are still fresh."""
    assert evaluate_status(_reading(age), NOW) is status
    assert age_days(_reading(age), NOW) == age


@pytest.mark.parametrize(("indicator_id", "age", "status"), [
    ("ciss_euro", 14, ReadingStatus.FRESH), ("ciss_euro", 15, ReadingStatus.STALE),
    ("ciss_us", 14, ReadingStatus.FRESH), ("ciss_us", 15, ReadingStatus.STALE),
    ("vix", 5, ReadingStatus.STALE),
])
def test_stale_limit_is_set_per_indicator(indicator_id, age, status):
    """#412 AC2: the weekly published stress index stays current for 14 days, the VIX for 4."""
    reading = SentimentReading(indicator_id, RetrievalKind.OFFICIAL_CSV, Decimal("0.0147"),
                               NOW.date() - timedelta(days=age))
    assert evaluate_status(reading, NOW) is status


def test_age_counts_berlin_days():
    """23:30 UTC already belongs to the next Berlin day."""
    now = datetime(2026, 12, 24, 23, 30, tzinfo=UTC)
    reading = SentimentReading("vix", RetrievalKind.OFFICIAL_CSV, Decimal("18"), date(2026, 12, 20))
    assert age_days(reading, now) == 5
    assert evaluate_status(reading, now) is ReadingStatus.STALE


def test_naive_now_is_rejected():
    """A naive time would be read in the host's zone and shift the day."""
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_status(_reading(4), datetime(2026, 12, 24, 23, 30))


def test_manual_status_keeps_age_and_provenance():
    """A fresh entry reads as fallback; a stale one stays recognisably manual."""
    fresh = _reading(1, RetrievalKind.MANUAL)
    stale = _reading(5, RetrievalKind.MANUAL)
    assert evaluate_status(fresh, NOW) is ReadingStatus.MANUAL_FALLBACK
    assert evaluate_status(stale, NOW) is ReadingStatus.STALE
    assert (age_days(stale, NOW), stale.retrieval) == (5, RetrievalKind.MANUAL)


def test_unavailable_has_no_age():
    """A gap is never dated or counted as zero."""
    assert evaluate_status(_gap(), NOW) is ReadingStatus.UNAVAILABLE
    assert age_days(_gap(), NOW) is None
    assert _gap().value is None


@pytest.mark.parametrize("primary", [_gap(), _reading(9)], ids=["unavailable", "stale"])
def test_fresh_manual_replaces_unusable_primary(primary):
    """A fresh entry beats a missing or stale feed value."""
    manual = _reading(1, RetrievalKind.MANUAL, "20")
    chosen = choose_reading(primary, manual, NOW)
    assert chosen is manual
    assert evaluate_status(chosen, NOW) is ReadingStatus.MANUAL_FALLBACK


def test_fresh_primary_wins_over_newer_manual():
    """The feed has priority as long as it is fresh."""
    primary = _reading(4)
    assert choose_reading(primary, _reading(0, RetrievalKind.MANUAL), NOW) is primary


@pytest.mark.parametrize(("primary_age", "manual_age", "winner"), [
    (6, 9, "primary"), (9, 6, "manual"), (6, 6, "primary"),
])
def test_newest_stale_value_is_retained(primary_age, manual_age, winner):
    """Without a fresh value the latest observation wins and keeps its date."""
    readings = {"primary": _reading(primary_age),
                "manual": _reading(manual_age, RetrievalKind.MANUAL)}
    chosen = choose_reading(readings["primary"], readings["manual"], NOW)
    assert chosen is readings[winner]
    assert evaluate_status(chosen, NOW) is ReadingStatus.STALE


def test_stale_value_beats_gap():
    """A retained value survives an empty manual row, and the other way round."""
    stale = _reading(9)
    assert choose_reading(stale, _gap(retrieval=RetrievalKind.MANUAL), NOW) is stale
    assert choose_reading(_gap(), stale, NOW) is stale


@pytest.mark.parametrize("manual", [
    None, _gap("feed_unapproved_no_manual", RetrievalKind.MANUAL),
], ids=["no entry", "rejected entry"])
def test_both_missing_is_unavailable_with_reason(manual):
    """No value at all yields ``None`` and a German reason, the manual one first."""
    primary = _gap()
    chosen = choose_reading(primary, manual, NOW)
    assert chosen is (manual or primary)
    assert chosen.value is None
    assert evaluate_status(chosen, NOW) is ReadingStatus.UNAVAILABLE
    assert REASON_TEXTS[chosen.reason]


@pytest.mark.parametrize("fields", [
    {}, {"reason": "unknown_code"}, {"value": Decimal("1")},
], ids=["gap without reason", "unknown reason", "value without date"])
def test_incomplete_reading_is_rejected(fields):
    """Neither a silent gap nor an undated value can be built."""
    with pytest.raises(ValueError):
        SentimentReading("vix", RetrievalKind.OFFICIAL_CSV, **fields)


def test_reading_round_trips_through_the_snapshot_codec():
    """The stored form keeps the exact decimal and both enums decode."""
    reading = SentimentReading(
        "fear_and_greed", RetrievalKind.MANUAL, Decimal("22.10"), date(2026, 12, 22),
        fetched_at=NOW, source_url="https://example.invalid/", label="Extreme Fear",
        recorded_at=NOW,
    )
    restored = codec.decode(SentimentReading, codec.encode(reading))
    assert restored == reading
    assert str(restored.value) == "22.10"


def test_module_imports_no_ui_or_network_code():
    """An allow list also excludes requests, urllib, fastapi and streamlit."""
    tree = ast.parse(Path(market_sentiment.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported <= {"dataclasses", "datetime", "decimal", "enum", "zoneinfo"}
