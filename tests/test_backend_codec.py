"""Lossless JSON round trips on synthetic models used by the dashboard."""

import json
import subprocess
import sys
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional, Union

import pytest
from test_start_view import demo_bundle, quotes_for
from test_valuation_overview import evaluate

from portfolio_dashboard.backend.codec import decode, encode
from portfolio_dashboard.demo import (
    DEMO_TIMESTAMP,
    demo_course_performances,
    demo_snapshot,
    demo_technical_signals,
    demo_valuation,
    demo_watchlist_bundle,
)
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.market_overview import ASSETS
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.technicals import TechnicalSignals


def dashboard():
    """Assemble the dashboard bundle from the existing offline demo."""
    snapshot = demo_snapshot()
    valuation = demo_valuation(snapshot)
    return DashboardBundle(
        True, snapshot, valuation, portfolio_returns(valuation),
        {"Heute": demo_course_performances("Heute")}, {"Heute": (None, None)},
        DEMO_TIMESTAMP, technical_signals=demo_technical_signals(),
    )


@pytest.mark.parametrize("value", [
    dashboard(), demo_watchlist_bundle(), demo_technical_signals()[0], evaluate()[0],
    quotes_for(ASSETS)[0], demo_bundle(), EconomicEvent("us_jobs", DEMO_TIMESTAMP, Decimal("1.2")),
], ids=lambda obj: type(obj).__name__)
def test_demo_round_trip(value):
    """Exercise JSON's actual on-disk types for every payload in AC2."""
    assert decode(type(value), json.loads(json.dumps(encode(value)))) == value


def test_exact_decimal_and_offset():
    """Preserve both the exact decimal string and the timestamp's original offset."""
    value = Decimal("0.1") + Decimal("0.2")
    assert encode(value) == "0.3"
    assert decode(Decimal, encode(value)) == Decimal("0.3")
    stamp = datetime(2026, 12, 17, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    restored = decode(datetime, encode(stamp))
    assert restored == stamp and restored.utcoffset() == stamp.utcoffset()


def test_duration_preserves_signed_microseconds():
    """Keep the original age exactly, including values beyond float precision."""
    duration = timedelta(days=-365_000, microseconds=19)
    assert decode(timedelta, encode(duration)) == duration
    with pytest.raises(TypeError):
        decode(timedelta, True)


def test_dataclass_unions_and_typed_keys():
    """Select union members by tag even inside collections and optionals."""
    hint = Mapping[tuple[date, int], list[Optional[Union[EconomicEvent, TechnicalSignals]]]]
    value = {(DEMO_TIMESTAMP.date(), 1): [
        EconomicEvent("us_jobs", DEMO_TIMESTAMP), None, demo_technical_signals()[0],
    ]}
    assert decode(hint, json.loads(json.dumps(encode(value)))) == value


@pytest.mark.parametrize(("hint", "data", "error"), [
    (bytes, "x", TypeError), (int, True, TypeError), (dict[str, int], 1, TypeError),
    (tuple[str, int], ["missing"], ValueError), (float, float("inf"), TypeError),
    (TechnicalSignals | EconomicEvent, {"$type": "Other"}, TypeError),
    (TechnicalSignals, {"$type": "Other"}, TypeError),
    (TechnicalSignals, {"$type": "TechnicalSignals", "other": 1}, TypeError),
    (dict[int, str], [[1, "a"], [1, "b"]], ValueError),
    (dict[str, str], ["ab"], TypeError),
    (datetime, "2026-12-17T12:00", ValueError),
])
def test_bad_input(hint, data, error):
    """Reject unsupported types, malformed containers and missing offsets."""
    with pytest.raises(error):
        decode(hint, data)


@pytest.mark.parametrize(("hint", "data", "message"), [
    (list[int], [1, True], "Unsupported type or incompatible value for <class 'int'>"),
    (tuple[int, str], [1, "a", 2], "zip() argument 2 is longer than argument 1"),
    (tuple[int, ...], {}, "Unsupported type or incompatible value for tuple[int, ...]"),
    (dict[str, float], {"a": float("nan")}, "Unsupported JSON value of type float"),
    (TechnicalSignals | EconomicEvent, "x", "Expected a declared dataclass union member"),
    (list[EconomicEvent], [{"$type": "Other"}], "Expected dataclass tag EconomicEvent"),
    (EconomicEvent, None, f"Unsupported type or incompatible value for {EconomicEvent!r}"),
])
def test_error_names_the_offending_type(hint, data, message):
    """A nested fault is reported for its own type, also when the decoder was used before."""
    for _ in range(2):
        with pytest.raises((TypeError, ValueError)) as error:
            decode(hint, data)
        assert str(error.value) == message


def test_encoder_rejects_unsupported_values():
    """Fail before writing an unknown value or ambiguous local time."""
    with pytest.raises(TypeError):
        encode(b"x")
    with pytest.raises(ValueError):
        encode(datetime(2026, 12, 17))
    assert decode(float, encode(0.5)) == 0.5


def test_backend_imports_without_streamlit():
    """Check imports in a clean interpreter, independent of other tests."""
    subprocess.run([sys.executable, "-c", (
        "import sys\nfrom portfolio_dashboard.backend import codec, store\n"
        "assert 'streamlit' not in sys.modules"
    )], check=True)


def test_depot_performance_round_trip_and_missing_start():
    """AC4: older DepotPerformance payloads without start decode with start=None."""
    from portfolio_dashboard.ledger import Transaction, TransactionKind
    from portfolio_dashboard.performance import DepotPerformance, build_performance

    txns = (Transaction(
        "T1", date(2024, 1, 2), "XX0000000011", TransactionKind.BUY, Decimal(1), 1,
        amount_eur=Decimal(100),
    ),)
    perf = build_performance(
        txns, as_of=date(2025, 1, 2), values={"XX0000000011": Decimal(110)},
        closes={"XX0000000011": {date(2024, 1, 2): Decimal(100)}}, etf_closes={},
    )
    stored = DepotPerformance(
        perf, {"XX0000000011": "Synth"}, (), Decimal(0), {}, start=date(2024, 6, 3))
    encoded = json.loads(json.dumps(encode(stored)))
    assert decode(DepotPerformance, encoded) == stored

    encoded.pop("start")
    restored = decode(DepotPerformance, encoded)
    assert restored.start is None
    assert restored.performance == perf
