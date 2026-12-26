"""FRED CSV, ECB CSV and manual JSON parsers of the market sentiment indicators.

All inputs are synthetic.
"""

import ast
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio_dashboard import market_sentiment_parsers
from portfolio_dashboard.market_sentiment import (
    BERLIN,
    CATALOG,
    REASON_TEXTS,
    ReadingStatus,
    RetrievalKind,
    evaluate_status,
)
from portfolio_dashboard.market_sentiment_parsers import (
    ECB_SERIES,
    parse_ecb_csv,
    parse_fred_csv,
    parse_manual_sentiment,
)

NOW = datetime(2026, 12, 24, 12, tzinfo=BERLIN)
EURO, USA = ECB_SERIES["ciss_euro"], ECB_SERIES["ciss_us"]


def _ecb(*rows: tuple, header: str = "KEY,FREQ,TIME_PERIOD,OBS_VALUE") -> bytes:
    """Build a synthetic ECB answer from ``(series key, day, value)`` rows."""
    lines = [header, *(f"{key},D,{day},{value}" for key, day, value in rows)]
    return "\r\n".join(lines).encode()


def _entry(**changes) -> dict:
    """Build a synthetic manual entry; ``None`` removes a field."""
    entry = {
        "indicator_id": "fear_and_greed", "value": 22, "as_of": "2026-12-23",
        "source_url": "https://example.invalid/index", "recorded_at": "2026-12-23T18:00:00+01:00",
    } | changes
    return {key: value for key, value in entry.items() if value is not None}


def _manual(*entries) -> tuple:
    """Parse entries given as a JSON array."""
    return parse_manual_sentiment(json.dumps(list(entries)).encode(), NOW)


def test_fred_takes_latest_value_and_skips_missing_rows():
    """AC1: a ``.`` row never replaces the last real observation."""
    reading = parse_fred_csv("vix", b"DATE,VIXCLS\n2026-12-21,18.45\n2026-12-22,.\n", NOW)
    assert (reading.value, reading.as_of) == (Decimal("18.45"), date(2026, 12, 21))
    assert reading.retrieval is RetrievalKind.OFFICIAL_CSV
    assert (reading.indicator_id, reading.fetched_at, reading.reason) == ("vix", NOW, None)
    assert evaluate_status(reading, NOW) is ReadingStatus.FRESH


def test_fred_without_any_value_is_unavailable():
    """AC1: only missing rows yield no value, not zero."""
    reading = parse_fred_csv("vix", b"DATE,VIXCLS\n2026-12-21,.\n2026-12-22,.\n", NOW)
    assert (reading.value, reading.as_of, reading.reason) == (None, None, "fred_no_valid_value")
    assert reading.retrieval is RetrievalKind.OFFICIAL_CSV


def test_fred_high_yield_spread_in_percent():
    """AC2: the second series is read with the catalog unit."""
    reading = parse_fred_csv("high_yield_spread", b"DATE,BAMLH0A0HYM2\n2026-12-22,3.12\n", NOW)
    assert reading.value == Decimal("3.12")
    assert CATALOG[reading.indicator_id].unit == "%"


def test_fred_selects_by_date_and_keeps_the_exact_decimal():
    """The newer header, a BOM, CRLF and unordered rows are accepted."""
    raw = "\ufeffobservation_date,VIXCLS\r\n2026-12-22,18.10\r\n2026-12-18,20\r\n".encode()
    reading = parse_fred_csv("vix", raw, NOW)
    assert (str(reading.value), reading.as_of) == ("18.10", date(2026, 12, 22))


@pytest.mark.parametrize("row", [
    "2026-12-23,abc", "2026-12-23,NaN", "2026-12-23,Infinity", "2026-12-23,",
    "2026-12-23,19,5", "2026-12-23", "23.12.2026,19", "2026-12-25,19", "",
])
def test_fred_skips_invalid_and_future_rows(row):
    """A bad newer row neither becomes the value nor hides the valid one."""
    reading = parse_fred_csv("vix", f"DATE,VIXCLS\n2026-12-22,18\n{row}\n".encode(), NOW)
    assert (reading.value, reading.as_of) == (Decimal("18"), date(2026, 12, 22))


def test_future_is_judged_by_the_berlin_day():
    """23:30 UTC on the 24th is already the 25th in Berlin."""
    late = datetime(2026, 12, 24, 23, 30, tzinfo=UTC)
    reading = parse_fred_csv("vix", b"DATE,VIXCLS\n2026-12-25,18\n", late)
    assert reading.as_of == date(2026, 12, 25)


@pytest.mark.parametrize(("raw", "reason"), [
    (b"", "fred_unreadable"),
    (b"<html><body>Error</body></html>", "fred_unreadable"),
    (b"DATE,BAMLH0A0HYM2\n2026-12-22,3.12\n", "fred_unreadable"),
    (b"DATE,VIXCLS,OTHER\n2026-12-22,18,1\n", "fred_unreadable"),
    (b"\xff\xfe\x00", "fred_unreadable"),
    (b'DATE,VIXCLS\n2026-12-22,"18\n', "fred_unreadable"),
    (b"DATE,VIXCLS\n", "fred_no_valid_value"),
])
def test_fred_empty_or_malformed_file(raw, reason):
    """Every unusable file yields a gap with a German reason."""
    reading = parse_fred_csv("vix", raw, NOW)
    assert (reading.value, reading.reason) == (None, reason)
    assert REASON_TEXTS[reason]


@pytest.mark.parametrize("indicator_id", ["fear_and_greed", "vdax_new"])
def test_indicator_without_feed_never_takes_csv_values(indicator_id):
    """Fear & Greed and VDAX-NEW have no adapter, whatever the bytes say."""
    reading = parse_fred_csv(indicator_id, b"DATE,VIXCLS\n2026-12-22,18\n", NOW)
    assert reading.retrieval is RetrievalKind.UNAPPROVED_DISABLED
    assert (reading.value, reading.reason) == (None, "feed_unapproved_no_manual")


def test_fred_rejects_an_unknown_indicator():
    """A typo in the caller must not create a new indicator."""
    with pytest.raises(KeyError):
        parse_fred_csv("vixx", b"", NOW)


@pytest.mark.parametrize("parse", [
    lambda now: parse_fred_csv("vix", b"", now), lambda now: parse_manual_sentiment(b"[]", now),
    lambda now: parse_ecb_csv(b"", now),
], ids=["fred", "manual", "ecb"])
def test_naive_retrieval_time_is_rejected(parse):
    """The future check needs an unambiguous Berlin day."""
    with pytest.raises(ValueError, match="timezone-aware"):
        parse(datetime(2026, 12, 24, 12))


def test_manual_valid_entry_survives_bad_rows():
    """AC3: an unknown indicator and a non-numeric value are isolated."""
    readings, rejected = _manual(
        _entry(label="Extreme Fear"),
        _entry(indicator_id="put_call_ratio"),
        _entry(indicator_id="vix", value="n/a"),
    )
    reading = readings["fear_and_greed"]
    assert (reading.value, reading.label) == (Decimal("22"), "Extreme Fear")
    assert reading.retrieval is RetrievalKind.MANUAL
    assert evaluate_status(reading, NOW) is ReadingStatus.MANUAL_FALLBACK
    assert (reading.as_of, reading.fetched_at) == (date(2026, 12, 23), NOW)
    assert reading.source_url == "https://example.invalid/index"
    assert reading.recorded_at == datetime(2026, 12, 23, 18, tzinfo=BERLIN)
    assert rejected == ((1, "manual_unknown_indicator"), (2, "manual_invalid_value"))
    assert (readings["vix"].value, readings["vix"].reason) == (None, "manual_invalid_value")
    assert "put_call_ratio" not in readings


def test_manual_missing_entry_of_indicator_without_feed():
    """AC4: a missing VDAX-NEW entry is named; feed indicators stay absent."""
    readings, rejected = _manual()
    assert (readings["vdax_new"].value, readings["vdax_new"].reason) == (
        None, "feed_unapproved_no_manual")
    assert readings["vdax_new"].retrieval is RetrievalKind.UNAPPROVED_DISABLED
    assert set(readings) == {"fear_and_greed", "vdax_new"}
    assert rejected == ()


def test_manual_keeps_exact_numbers_and_infers_no_label():
    """JSON numbers and decimal text stay exact; no band is derived from the value."""
    readings, rejected = parse_manual_sentiment(
        json.dumps([_entry(value="17.50"), _entry(indicator_id="vdax_new", value=0)])
        .replace('"value": 0', '"value": 14.10').encode(), NOW)
    assert str(readings["fear_and_greed"].value) == "17.50"
    assert str(readings["vdax_new"].value) == "14.10"
    assert readings["fear_and_greed"].label is None
    assert rejected == ()


@pytest.mark.parametrize("value", [0, 100])
def test_manual_fear_and_greed_bounds_are_valid(value):
    """Both ends of the scale are real values."""
    assert _manual(_entry(value=value))[0]["fear_and_greed"].value == Decimal(value)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"value": None}, "manual_invalid_value"),
    ({"value": "."}, "manual_invalid_value"),
    ({"value": True}, "manual_invalid_value"),
    ({"value": "NaN"}, "manual_invalid_value"),
    ({"value": float("nan")}, "manual_invalid_value"),
    ({"value": float("inf")}, "manual_invalid_value"),
    ({"value": "1e1000000000000000000"}, "manual_invalid_value"),
    ({"value": -1}, "manual_invalid_value"),
    ({"value": "100.1"}, "manual_invalid_value"),
    ({"as_of": None}, "manual_invalid_date"),
    ({"as_of": 20261223}, "manual_invalid_date"),
    ({"as_of": "23.12.2026"}, "manual_invalid_date"),
    ({"as_of": "2026-12-25"}, "manual_invalid_date"),
    ({"recorded_at": None}, "manual_invalid_date"),
    ({"recorded_at": "2026-12-23T18:00:00"}, "manual_invalid_date"),
    ({"recorded_at": "2026-12-25T08:00:00+01:00"}, "manual_invalid_date"),
    ({"recorded_at": "0001-01-01T00:00:00+05:00"}, "manual_invalid_date"),
    ({"source_url": None}, "manual_unsafe_source"),
    ({"source_url": "http://example.invalid/"}, "manual_unsafe_source"),
    ({"source_url": "javascript:alert(1)"}, "manual_unsafe_source"),
    ({"source_url": "https:example.invalid"}, "manual_unsafe_source"),
    ({"source_url": "https://user:pw@example.invalid/"}, "manual_unsafe_source"),
    ({"source_url": "https://example.invalid/\nx"}, "manual_unsafe_source"),
    ({"source_url": "https://[broken"}, "manual_unsafe_source"),
    ({"label": 5}, "manual_invalid_entry"),
    ({"lable": "Fear"}, "manual_invalid_entry"),
])
def test_manual_rejects_a_defective_entry(changes, reason):
    """The defective row becomes a gap with its reason; its neighbour stays usable."""
    readings, rejected = _manual(_entry(**changes), _entry(indicator_id="vdax_new"))
    reading = readings["fear_and_greed"]
    assert (reading.value, reading.reason) == (None, reason)
    assert reading.retrieval is RetrievalKind.MANUAL
    assert rejected == ((0, reason),)
    assert readings["vdax_new"].value == Decimal("22")
    assert REASON_TEXTS[reason]


@pytest.mark.parametrize("literal", ["1e1000000000000000000", "9" * 5000],
                         ids=["exponent", "digits"])
def test_manual_absurd_number_only_rejects_its_own_entry(literal):
    """A number beyond Python's limits must not make the whole file unreadable."""
    raw = json.dumps([_entry(), _entry(indicator_id="vdax_new", value=14)])
    readings, rejected = parse_manual_sentiment(
        raw.replace('"value": 22', f'"value": {literal}').encode(), NOW)
    assert readings["fear_and_greed"].reason == "manual_invalid_value"
    assert readings["vdax_new"].value == Decimal("14")
    assert rejected == ((0, "manual_invalid_value"),)


def test_manual_rejects_a_repeated_key():
    """Two values in one object are ambiguous, so neither is taken."""
    raw = json.dumps([_entry()]).replace('"value": 22', '"value": 22, "value": 80').encode()
    readings, rejected = parse_manual_sentiment(raw, NOW)
    assert readings["fear_and_greed"].value is None
    assert rejected == ((0, "manual_invalid_entry"),)


@pytest.mark.parametrize("entry", [5, [], {"value": 22}, {"indicator_id": ["vix"]}])
def test_manual_entry_without_known_indicator(entry):
    """A row that cannot be attributed is only reported."""
    readings, rejected = _manual(entry)
    assert rejected == ((0, "manual_unknown_indicator"),)
    assert all(reading.value is None for reading in readings.values())


@pytest.mark.parametrize("reverse", [False, True], ids=["file order", "reversed"])
def test_manual_newest_valid_entry_wins(reverse):
    """Neither an older entry nor a newer defective one replaces the latest valid value."""
    entries = [
        _entry(value=10, as_of="2026-12-20"),
        _entry(value=20, as_of="2026-12-22"),
        _entry(value=21, as_of="2026-12-22", recorded_at="2026-12-23T19:00:00+01:00"),
        _entry(value="typo", as_of="2026-12-23"),
    ]
    readings, rejected = _manual(*(reversed(entries) if reverse else entries))
    assert readings["fear_and_greed"].value == Decimal("21")
    assert len(rejected) == 1


@pytest.mark.parametrize("raw", [
    b"", b"not json", b"{}", b"\xff", b"[" * 100_000 + b"]" * 100_000,
], ids=["empty", "text", "object", "not utf-8", "nesting"])
def test_manual_unreadable_file(raw):
    """A broken file is reported on every indicator without raising."""
    readings, rejected = parse_manual_sentiment(raw, NOW)
    assert set(readings) == set(CATALOG)
    for reading in readings.values():
        assert (reading.value, reading.reason) == (None, "manual_file_unreadable")
    assert rejected == ()


def test_ecb_takes_the_latest_date_of_each_series_exactly():
    """#412 AC1: both series, the latest day each, whatever the order of the rows."""
    readings = parse_ecb_csv(_ecb(
        (EURO, "2026-12-18", "0.0147"), (EURO, "2026-12-17", "0.0153"),
        (USA, "2026-12-17", "0.0210"), (USA, "2026-12-18", "0.02050"),
    ), NOW)
    assert list(readings) == ["ciss_euro", "ciss_us"]
    assert {key: (str(r.value), r.as_of, r.reason) for key, r in readings.items()} == {
        "ciss_euro": ("0.0147", date(2026, 12, 18), None),
        "ciss_us": ("0.02050", date(2026, 12, 18), None),
    }
    assert all(r.retrieval is RetrievalKind.OFFICIAL_CSV and r.fetched_at == NOW
               and r.indicator_id == key for key, r in readings.items())


def test_ecb_finds_the_columns_by_name():
    """The answer may order its columns differently and add others."""
    raw = f"OBS_VALUE,EXTRA,TIME_PERIOD,KEY\n0.5,x,2026-12-18,{EURO}\n".encode("utf-8-sig")
    assert parse_ecb_csv(raw, NOW)["ciss_euro"].value == Decimal("0.5")


@pytest.mark.parametrize(("day", "value"), [
    ("2026-12-19", ""), ("2026-12-19", "n/a"), ("2026-12-19", "NaN"), ("2026-12-19", "Infinity"),
    ("2026-12-19", "-0.0001"), ("2026-12-19", "1.0001"), ("2026-12-25", "0.5"), ("", "0.5"),
    ("19.12.2026", "0.5"),
])
def test_ecb_skips_unusable_rows(day, value):
    """#412 AC4: a newer unusable row never replaces the last value and is never zero."""
    good = (EURO, "2026-12-18", "0.0147")
    reading = parse_ecb_csv(_ecb(good, (EURO, day, value)), NOW)["ciss_euro"]
    assert (reading.value, reading.as_of) == (Decimal("0.0147"), date(2026, 12, 18))
    alone = parse_ecb_csv(_ecb((EURO, day, value)), NOW)["ciss_euro"]
    assert (alone.value, alone.as_of, alone.reason) == (None, None, "ecb_no_valid_value")


@pytest.mark.parametrize("value", ["0", "1"])
def test_ecb_keeps_the_ends_of_the_scale(value):
    """Calm and full stress are values."""
    reading = parse_ecb_csv(_ecb((EURO, "2026-12-18", value)), NOW)["ciss_euro"]
    assert reading.value == Decimal(value)


def test_ecb_missing_series_does_not_affect_the_other():
    """#412 AC3: one series may be absent; rows of other series and short rows are ignored."""
    raw = _ecb((USA, "2026-12-18", "0.02"), ("CISS.D.GB.OTHER", "2026-12-18", "0.3")) + b"\nshort"
    readings = parse_ecb_csv(raw, NOW)
    assert readings["ciss_us"].value == Decimal("0.02")
    assert (readings["ciss_euro"].value, readings["ciss_euro"].reason) == (None, "ecb_no_valid_value")


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b"<html>\n<body>maintenance</body>\n</html>", b'KEY,TIME_PERIOD,OBS_VALUE\n"a"b,1,2\n',
    _ecb((EURO, "2026-12-18", "0.5"), header="KEY,FREQ,TIME_PERIOD,VALUE"),
    _ecb((EURO, "2026-12-18", "0.5"), header="SERIES,FREQ,TIME_PERIOD,OBS_VALUE"),
], ids=["empty", "not utf-8", "html", "broken csv", "no value column", "no key column"])
def test_ecb_unreadable_answer(raw):
    """#412 AC3: anything but the expected table is named on both series."""
    readings = parse_ecb_csv(raw, NOW)
    assert {key: (r.value, r.reason) for key, r in readings.items()} == dict.fromkeys(
        ECB_SERIES, (None, "ecb_unreadable"))
    assert REASON_TEXTS["ecb_unreadable"]


@pytest.mark.parametrize(("value", "reason"), [
    ("0", None), ("1", None), ("-0.1", "manual_invalid_value"), ("1.1", "manual_invalid_value"),
])
def test_manual_stress_index_stays_on_its_scale(value, reason):
    """A typed-in CISS value obeys the same 0 to 1 scale as a retrieved one."""
    readings, _ = _manual(_entry(indicator_id="ciss_us", value=value))
    assert readings["ciss_us"].reason == reason
    assert (readings["ciss_us"].value is None) is (reason is not None)


def test_module_imports_no_network_or_third_party_code():
    """The parsers stay pure: standard library and the domain model only."""
    tree = ast.parse(Path(market_sentiment_parsers.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported <= {"csv", "io", "json", "datetime", "decimal", "urllib.parse",
                        "portfolio_dashboard.market_sentiment"}
