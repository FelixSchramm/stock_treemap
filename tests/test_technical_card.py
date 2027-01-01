"""Technik signal card: same numbers as ``technical_signals``, "n. v." with reasons (#184)."""

import json
from dataclasses import replace
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.signal_card_data import CardField, SignalCardData
from portfolio_dashboard.exploration.summary import bundle_history, high_52w_from_bundle
from portfolio_dashboard.exploration.technical_card import (
    TIMEZONE_MISMATCH_NOTE,
    bundle_signals,
    card_fields,
    compute_signal_card,
)
from portfolio_dashboard.technicals import (
    BottomCandidateResult,
    CrossSignal,
    TechnicalSignals,
    daily_sma200,
    experimental_bottom_candidate,
    momentum_12_1,
    technical_signals,
)
from portfolio_dashboard.treemap import (
    format_high_52w,
    format_momentum_12_1,
    format_percent,
    format_price,
    format_rsi,
    format_sma200,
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
    assert fields["RSI (14)"].value == "100,00 (überkauft)"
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
    signals = bundle_signals(bundle)
    assert signals.high_52w == high

    # Session-based fields match daily_sma200, momentum_12_1 and experimental_bottom_candidate.
    history, calendar, now, reason = bundle_history(bundle)
    assert reason is None and history is not None
    expected_daily = daily_sma200(history, calendar, now)
    expected_momentum = momentum_12_1(history, calendar, now)
    expected_bottom = experimental_bottom_candidate(history, calendar, now)
    assert not fields["SMA200-Status"].value.startswith("n. v.")
    assert fields["SMA200-Status"].value == format_sma200(expected_daily)
    assert not fields["Momentum 12–1"].value.startswith("n. v.")
    assert fields["Momentum 12–1"].value == format_momentum_12_1(expected_momentum)
    assert not fields["Boden-Kandidat"].value.startswith("n. v.")
    assert signals.daily_sma200 == expected_daily
    assert signals.momentum_12_1 == expected_momentum
    assert signals.bottom_candidate == expected_bottom


def test_demo_signal_card_round_trip_keeps_previous_fields():
    """AC1: values, details and handbook links match the original card after storage."""
    # Freeze the pre-storage output so a shared formatting change fails this test.
    expected = SignalCardData((
        CardField(
            "Trend", "Aufwärtstrend", "trend",
            "Regel: Kurs > SMA50 > SMA200 und SMA200 höher als vor 20 Handelstagen",
        ),
        CardField("Kurs", "181,58 USD", "trend", "letzter Schlusskurs"),
        CardField("RSI (14)", "100,00 (überkauft)", "rsi"),
        CardField("SMA20", "178,95 USD", "trend", "Abstand des Kurses: +1,47 %"),
        CardField("SMA50", "174,73 USD", "trend", "Abstand des Kurses: +3,92 %"),
        CardField("SMA200", "162,65 USD", "trend", "Abstand des Kurses: +11,63 %"),
        CardField("Nächste Unterstützung", "175,05 USD", "unterstuetzungen", "-3,59 % zum Kurs, Stärke 2"),
        CardField(
            "Nächster Widerstand", "n. v. – kein Widerstand über dem Kurs", "widerstaende",
            reason="no_resistance_above",
        ),
        CardField("Abstand zum 52-Wochen-Hoch", "0,00 %", "hoch-52w", "Hoch 181,58 USD am 30.10.2026"),
        CardField("Golden/Death Cross", "keines", "kreuzungen", "SMA50 gegen SMA200, letzte 20 Handelstage"),
        CardField("SMA200-Status", "Über SMA200", "sma200"),
        CardField("Momentum 12–1", "+2,85 %", "momentum", "Stichtag 30.10.2026, jüngster Monat ausgeklammert"),
        CardField(
            "Boden-Kandidat", "nicht erfüllt (1/3)", "boden-kandidat",
            "experimentell, keine Anlageempfehlung",
        ),
    ))
    stored = SignalCardData.from_json(compute_signal_card(demo_bundle(), "USD").to_json())
    assert stored == expected


def test_signal_card_preserves_field_reasons_for_short_history_without_calendar():
    """Store machine-readable reasons alongside the existing short-history texts."""
    bundle = synthetic_bundle(range(1, 11), exchange=None)
    stored = SignalCardData.from_json(compute_signal_card(bundle).to_json())
    fields = {field.label: field for field in stored.fields}
    for label in ("Trend", "RSI (14)", "SMA20", "SMA50", "SMA200", "Nächste Unterstützung",
                  "Nächster Widerstand", "Golden/Death Cross"):
        assert fields[label].reason == "insufficient_history"
        assert fields[label].value == f"n. v. ({SHORT})"
    for label in ("Abstand zum 52-Wochen-Hoch", "SMA200-Status", "Momentum 12–1", "Boden-Kandidat"):
        assert fields[label].reason == "calendar_incomplete"
        assert fields[label].value == NO_CALENDAR
    assert fields["Kurs"].reason is None


def test_signal_card_uses_explicit_trading_currency_for_session_signals():
    """The supplied currency recovers session signals when the bundle lacks a unit."""
    bundle = demo_bundle()
    expected = compute_signal_card(bundle)
    symbol = bundle["symbol"]
    currency = bundle["currencies"].pop(symbol)
    assert compute_signal_card(bundle, currency) == expected
    assert symbol not in bundle["currencies"]


def test_signal_card_without_close_column_stores_card_warning():
    """A missing close frame keeps the same warning after loading the card."""
    bundle = synthetic_bundle([])
    bundle["prices"]["TST"] = pd.DataFrame()
    stored = SignalCardData.from_json(compute_signal_card(bundle).to_json())
    assert stored.fields == ()
    assert stored.reason == "n. v. – Kursdaten reichen nicht für die Signalkarte."


def test_signal_card_json_rejects_malformed_field_values():
    """The stored card cannot load a non-text value as display text."""
    raw = json.loads(compute_signal_card(demo_bundle()).to_json())
    raw["fields"][0]["value"] = 123
    with pytest.raises(TypeError):
        SignalCardData.from_json(json.dumps(raw))


def test_price_at_its_high_shows_no_resistance_instead_of_a_number():
    """AC2: closes 1..250 end at their highest close, so nothing lies above the price."""
    field = card(synthetic_bundle(range(1, 251)))["Nächster Widerstand"]
    assert field.value == "n. v. – kein Widerstand über dem Kurs"
    assert field.detail is None
    assert field.anchor == "widerstaende"


def test_resistance_field_equals_technical_signals_for_a_falling_series():
    """The next ceiling is the value of ``technical_signals`` with its distance and strength."""
    closes = [*range(1, 201), *range(200, 160, -1)]
    expected = technical_signals([Decimal(c) for c in closes], "USD")
    resistance = expected.next_resistance
    assert resistance is not None
    field = card(synthetic_bundle(closes))["Nächster Widerstand"]
    assert field.value == format_price(resistance.price, "USD")
    assert field.detail == (
        f"{format_percent(expected.resistance_distance_percent)} zum Kurs, Stärke {resistance.strength}"
    )
    assert expected.resistance_distance_percent > 0


def test_resistance_without_enough_history_names_the_reason():
    field = card(synthetic_bundle(range(1, 11)))["Nächster Widerstand"]
    assert field.value == f"n. v. ({SHORT})"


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
    """AC2/AC3 (#414): session results stay unavailable; close-based fields carry the note."""
    clean = card(synthetic_bundle(range(1, 251)))
    assert all(
        TIMEZONE_MISMATCH_NOTE not in (field.detail or "")
        for field in clean.values()
    )

    bundle = synthetic_bundle(range(1, 251))
    bundle["info"] = {"exchangeTimezoneName": "Europe/Berlin"}
    fields = {field.label: field for field in SignalCardData.from_json(compute_signal_card(bundle).to_json()).fields}
    for label in ("Momentum 12–1", "SMA200-Status", "Abstand zum 52-Wochen-Hoch", "Boden-Kandidat"):
        assert fields[label].value == "n. v. (Börsenzeitzone passt nicht zum Handelsplatz)", label
        assert fields[label].reason == "exchange_timezone_mismatch", label
        assert TIMEZONE_MISMATCH_NOTE not in (fields[label].detail or ""), label
    assert fields["Trend"].value == "Aufwärtstrend"
    for label in ("Trend", "Kurs", "RSI (14)", "SMA20", "SMA50", "SMA200",
                  "Nächste Unterstützung", "Golden/Death Cross"):
        assert fields[label].reason is None, label
        assert TIMEZONE_MISMATCH_NOTE in (fields[label].detail or ""), label
    # Already-unavailable close-based fields keep their own reason without the mismatch note.
    assert fields["Nächster Widerstand"].value == "n. v. – kein Widerstand über dem Kurs"
    assert fields["Nächster Widerstand"].reason == "no_resistance_above"
    assert fields["Nächster Widerstand"].detail is None


def test_timezone_mismatch_with_short_history_and_resistance():
    """Only populated close-based fields receive the mismatch note; n. v. reasons stay intact."""
    falling = [*range(1, 201), *range(200, 160, -1)]
    bundle = synthetic_bundle(falling)
    bundle["info"] = {"exchangeTimezoneName": "Europe/Berlin"}
    fields = card(bundle)
    assert not fields["Nächster Widerstand"].value.startswith("n. v.")
    assert TIMEZONE_MISMATCH_NOTE in (fields["Nächster Widerstand"].detail or "")

    short = synthetic_bundle(range(1, 11))
    short["info"] = {"exchangeTimezoneName": "Europe/Berlin"}
    short_fields = card(short)
    assert short_fields["Kurs"].reason is None
    assert TIMEZONE_MISMATCH_NOTE in (short_fields["Kurs"].detail or "")
    for label in ("Trend", "RSI (14)", "SMA20", "SMA50", "SMA200", "Nächste Unterstützung",
                  "Nächster Widerstand", "Golden/Death Cross"):
        assert short_fields[label].reason == "insufficient_history", label
        assert TIMEZONE_MISMATCH_NOTE not in (short_fields[label].detail or ""), label


def test_non_finite_and_missing_closes_are_dropped_not_priced():
    clean = synthetic_bundle(range(1, 251))
    noisy = synthetic_bundle(range(1, 251))
    noisy["prices"]["TST"].iloc[3, 0] = np.nan
    noisy["prices"]["TST"].iloc[7, 0] = np.inf
    assert bundle_signals(noisy).sma200 == bundle_signals(clean).sma200 == Decimal("150.5")
    assert bundle_signals(noisy).current_price == Decimal(250)


def test_empty_history_shows_no_number():
    fields = card_fields(technical_signals([], "USD"))
    assert len(fields) == 13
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


def test_nonpositive_average_or_missing_price_does_not_crash():
    """Zero SMA or missing current price skips the percentage distance without raising."""
    zero_sma = {
        f.label: f
        for f in card_fields(TechnicalSignals(current_price=Decimal(10), currency="USD", sma20=Decimal(0)))
    }
    assert zero_sma["SMA20"].value == "0,00 USD"
    assert zero_sma["SMA20"].detail is None

    no_price = {
        f.label: f
        for f in card_fields(TechnicalSignals(current_price=None, currency="USD", sma20=Decimal(100)))
    }
    assert no_price["SMA20"].value == "100,00 USD"
    assert no_price["SMA20"].detail is None


def test_decimal_closes_keep_exact_precision_and_drop_non_finite():
    """Existing Decimal closes avoid float roundtrips while dropping NaN closes."""
    exact = Decimal("100.12345678901234567")
    closes = [Decimal(i) for i in range(1, 250)] + [Decimal("NaN"), exact]
    bundle = synthetic_bundle([])
    bundle["prices"]["TST"] = pd.DataFrame(
        {"Close": closes},
        index=pd.bdate_range(end="2026-10-30", periods=len(closes)),
    )
    assert bundle_signals(bundle).current_price == exact


def test_every_field_links_an_existing_handbook_section():
    from portfolio_dashboard import handbook

    book = handbook.load()
    fields = card_fields(bundle_signals(demo_bundle()))
    assert {field.anchor for field in fields} == {
        "trend", "rsi", "unterstuetzungen", "widerstaende", "hoch-52w", "kreuzungen", "sma200", "momentum",
        "boden-kandidat",
    }
    for field in fields:
        book.section(field.anchor)
