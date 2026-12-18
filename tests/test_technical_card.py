"""Technik signal card: same numbers as ``technical_signals``, "n. v." with reasons (#184)."""

from dataclasses import replace
from decimal import Decimal

import numpy as np
import pandas as pd

from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.summary import high_52w_from_bundle
from portfolio_dashboard.exploration.technical_card import bundle_signals, card_fields
from portfolio_dashboard.technicals import (
    BottomCandidateResult,
    CrossSignal,
    technical_signals,
)
from portfolio_dashboard.treemap import (
    format_high_52w,
    format_percent,
    format_price,
    format_rsi,
)

SHORT = "zu kurze Kurshistorie"
NO_CALENDAR = "n. v. (Börsenkalender unvollständig)"


def synthetic_bundle(closes, *, exchange="NMS", currency="USD", retrieved_at="2026-10-31T12:00:00+00:00"):
    """A minimal bundle: business days ending on the Friday before ``retrieved_at``."""
    index = pd.bdate_range(end="2026-10-30", periods=len(closes))
    bundle = {
        "symbol": "TST",
        "exchange": exchange,
        "currencies": {"TST": currency},
        "info": {},
        "prices": {"TST": pd.DataFrame({"Close": [float(c) for c in closes]}, index=index)},
    }
    if retrieved_at is not None:
        bundle["retrieved_at"] = retrieved_at
    return bundle


def card(bundle, **kwargs):
    """The card fields of a bundle keyed by label."""
    return {field.label: field for field in card_fields(bundle_signals(bundle, **kwargs))}


def test_rising_series_shows_uptrend_and_the_averages():
    """AC1: closes 1..250 give the hand-computed SMA values."""
    fields = card(synthetic_bundle(range(1, 251)))
    assert fields["Trend"].value == "Aufwärtstrend"
    assert fields["Kurs"].value == "250,00 USD"
    assert fields["SMA20"].value == "240,50 USD"
    assert fields["SMA50"].value == "225,50 USD"
    assert fields["SMA200"].value == "150,50 USD"
    # Distance of the price: 250 / 240.5 - 1 = +3,95 %.
    assert fields["SMA20"].detail == "Abstand des Kurses: +3,95 %"
    assert fields["Golden/Death Cross"].value == "keines"


def test_values_equal_technical_signals_for_the_demo_bundle():
    """AC2: card values come from the same functions as the Depot columns."""
    bundle = demo_bundle()
    closes = tuple(Decimal(str(float(v))) for v in bundle["prices"]["MSFT"]["Close"])
    expected = technical_signals(closes, "USD")
    fields = card(bundle)
    assert fields["Trend"].value == expected.trend.value
    assert fields["Kurs"].value == format_price(expected.current_price, "USD")
    for label, average in (("SMA20", expected.sma20), ("SMA50", expected.sma50), ("SMA200", expected.sma200)):
        assert fields[label].value == format_price(average, "USD")
        distance = format_percent((expected.current_price / average - 1) * 100)
        assert fields[label].detail == f"Abstand des Kurses: {distance}"
    assert fields["RSI (14)"].value == format_rsi(expected.rsi)
    support = expected.next_support
    assert fields["Nächste Unterstützung"].value == format_price(support.price, "USD")
    assert fields["Nächste Unterstützung"].detail == (
        f"{format_percent(expected.support_distance_percent)} zum Kurs, Stärke {support.strength}"
    )
    # The 52-week distance is session based, evaluated at the bundle's retrieval time.
    high = high_52w_from_bundle(bundle)
    assert high.percent is not None
    assert fields["Abstand zum 52-Wochen-Hoch"].value == format_high_52w(high)
    assert bundle_signals(bundle).high_52w == high


def test_short_history_shows_reasons_instead_of_numbers():
    """AC3: 120 closes leave SMA200, trend, cross and 52-week high at "n. v."."""
    fields = card(synthetic_bundle(range(1, 121)))
    for label in ("SMA200", "Trend", "Abstand zum 52-Wochen-Hoch", "Golden/Death Cross"):
        assert fields[label].value.startswith("n. v.") and SHORT in fields[label].value, label
    assert fields["SMA20"].value == "110,50 USD"
    assert fields["SMA50"].value == "95,50 USD"
    assert fields["Kurs"].value == "120,00 USD"
    assert fields["SMA200-Status"].value.startswith("n. v.") and SHORT in fields["SMA200-Status"].value


def test_exchange_without_session_calendar_keeps_the_close_based_fields():
    """AC4: no calendar means "calendar_incomplete" for the session-based fields only."""
    fields = card(synthetic_bundle(range(1, 251), exchange="XXX"))
    for label in ("Momentum 12–1", "SMA200-Status", "Boden-Kandidat", "Abstand zum 52-Wochen-Hoch"):
        assert fields[label].value == NO_CALENDAR, label
    assert fields["Trend"].value == "Aufwärtstrend"
    assert fields["SMA200"].value == "150,50 USD"
    assert fields["RSI (14)"].value == format_rsi(technical_signals([Decimal(i) for i in range(1, 251)]).rsi)
    assert fields["Nächste Unterstützung"].value.endswith("USD")


def test_missing_retrieval_time_never_falls_back_to_the_wall_clock():
    """The card is deterministic: without ``retrieved_at`` the session results are "n. v."."""
    fields = card(synthetic_bundle(range(1, 251), retrieved_at=None))
    assert fields["SMA200-Status"].value == NO_CALENDAR
    assert fields["Trend"].value == "Aufwärtstrend"


def test_timezone_mismatch_marks_session_results_unavailable():
    """A provider time zone that differs from the exchange's never yields a value."""
    bundle = synthetic_bundle(range(1, 251))
    bundle["info"] = {"exchangeTimezoneName": "Europe/Berlin"}
    fields = card(bundle)
    for label in ("Momentum 12–1", "SMA200-Status", "Abstand zum 52-Wochen-Hoch"):
        assert fields[label].value == "n. v. (Börsenzeitzone passt nicht zum Handelsplatz)", label
    assert fields["Trend"].value == "Aufwärtstrend"


def test_non_finite_and_missing_closes_are_dropped_not_priced():
    clean = synthetic_bundle(range(1, 251))
    noisy = synthetic_bundle(range(1, 251))
    noisy["prices"]["TST"].iloc[3, 0] = np.nan
    noisy["prices"]["TST"].iloc[7, 0] = np.inf
    assert bundle_signals(noisy).sma200 == bundle_signals(clean).sma200 == Decimal("150.5")
    assert bundle_signals(noisy).current_price == Decimal(250)


def test_empty_history_shows_no_number():
    fields = card_fields(technical_signals([], "USD"))
    assert len(fields) == 12
    assert all(field.value.startswith("n. v.") for field in fields)
    assert all("Kurshistorie nicht verfügbar" in field.value for field in fields[:3])


def test_cross_and_bottom_candidate_texts():
    signals = technical_signals([Decimal(i) for i in range(1, 251)], "USD")
    golden = {f.label: f for f in card_fields(replace(signals, cross=CrossSignal.GOLDEN))}
    assert golden["Golden/Death Cross"].value == "Golden Cross"

    def bottom(result):
        fields = card_fields(replace(signals, bottom_candidate=result))
        return next(f for f in fields if f.label == "Boden-Kandidat").value

    assert bottom(BottomCandidateResult(available=True, is_candidate=True)) == "Kandidat"
    assert bottom(
        BottomCandidateResult(available=True, drawdown_met=True, above_sma50_met=False, higher_low_met=True)
    ) == "nicht erfüllt (2/3)"
    assert bottom(BottomCandidateResult(reason="unexpected_gap")) == "n. v. (Lücke in der Kurshistorie)"


def test_every_field_links_an_existing_handbook_section():
    from portfolio_dashboard import handbook

    book = handbook.load()
    fields = card_fields(bundle_signals(demo_bundle()))
    assert {field.anchor for field in fields} == {
        "trend", "rsi", "unterstuetzungen", "hoch-52w", "kreuzungen", "sma200", "momentum", "boden-kandidat",
    }
    for field in fields:
        book.section(field.anchor)
