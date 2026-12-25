"""Fetching, retention and per-source gates of the market sentiment indicators.

All values are synthetic and every response comes from a fake transport.
"""

import json
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
import requests

from portfolio_dashboard.backend import store
from portfolio_dashboard.backend.market_sentiment_fetch import refresh_sentiment
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.market_sentiment import (
    BERLIN,
    CATALOG,
    REASON_TEXTS,
    ReadingStatus,
    RetrievalKind,
    evaluate_status,
)

NOW = datetime(2026, 12, 23, 23, 15, tzinfo=BERLIN)
BOTH = frozenset({"VIXCLS", "BAMLH0A0HYM2"})
CSV = {
    "VIXCLS": b"observation_date,VIXCLS\n2026-12-21,18.40\n2026-12-22,18.450\n2026-12-23,.\n",
    "BAMLH0A0HYM2": b"observation_date,BAMLH0A0HYM2\n2026-12-22,3.05\n",
}


def response(body: bytes, status: int = 200) -> requests.Response:
    """Build a real response object without a connection."""
    result = requests.Response()
    result.status_code, result._content = status, body
    return result


class FakeFred:
    """Transport with the signature of ``requests.get`` that records every call."""

    def __init__(self, answers: dict | None = None) -> None:
        """Take a response, bytes or an exception per series."""
        self.answers = CSV | (answers or {})
        self.calls = []

    def __call__(self, url: str, *, params: dict, timeout: float) -> requests.Response:
        """Answer a request for one series."""
        assert url.startswith("https://fred.stlouisfed.org/") and 0 < timeout <= 30
        self.calls.append(params["id"])
        answer = self.answers[params["id"]]
        if isinstance(answer, Exception):
            raise answer
        return response(answer) if isinstance(answer, bytes) else answer


def entry(indicator_id: str, value: str, as_of: str = "2026-12-23", **changes) -> dict:
    """Build a synthetic manual entry."""
    return {
        "indicator_id": indicator_id, "value": value, "as_of": as_of,
        "source_url": "https://example.invalid/index", "recorded_at": f"{as_of}T18:00:00+01:00",
    } | changes


@pytest.fixture
def db():
    """Open an empty master database in memory."""
    with closing(store.open_store(":memory:")) as connection:
        yield connection


@pytest.fixture
def manual(tmp_path):
    """Return the path of the manual file and a function that writes its entries."""
    path = tmp_path / "sentiment.json"

    def write(*entries):
        """Replace the file with the given entries."""
        path.write_text(json.dumps(entries), encoding="utf-8")
        return path

    return write


def resolve(db, now=NOW, **kwargs) -> dict:
    """Run one refresh and return the readings by indicator ID."""
    readings = refresh_sentiment(db, now, **kwargs)
    assert [reading.indicator_id for reading in readings] == list(CATALOG)
    return {reading.indicator_id: reading for reading in readings}


def test_feeds_and_manual_file_resolve_all_indicators(db, manual):
    """AC1: every indicator has its exact value, dates and provenance."""
    http = FakeFred()
    path = manual(entry("fear_and_greed", "22", label="Extreme Fear"), entry("vdax_new", "19.80"))
    result = resolve(db, fred_series=BOTH, manual_path=path, http_get=http)
    assert http.calls == ["VIXCLS", "BAMLH0A0HYM2"]
    assert {key: (str(r.value), r.as_of, r.retrieval) for key, r in result.items()} == {
        "fear_and_greed": ("22", date(2026, 12, 23), RetrievalKind.MANUAL),
        "vix": ("18.450", date(2026, 12, 22), RetrievalKind.OFFICIAL_CSV),
        "vdax_new": ("19.80", date(2026, 12, 23), RetrievalKind.MANUAL),
        "high_yield_spread": ("3.05", date(2026, 12, 22), RetrievalKind.OFFICIAL_CSV),
    }
    assert all(r.fetched_at == NOW and r.reason is None for r in result.values())
    assert result["fear_and_greed"].source_url == "https://example.invalid/index"
    assert result["fear_and_greed"].label == "Extreme Fear"


@pytest.mark.parametrize("answer,reason", [
    (response(b"unavailable", 503), "fred_unavailable"),
    (requests.Timeout("synthetic"), "fred_unavailable"),
    (requests.ConnectionError("synthetic"), "fred_unavailable"),
    (b"<html>maintenance</html>", "fred_unreadable"),
    (b"observation_date,VIXCLS\n2026-12-23,.\n", "fred_no_valid_value"),
])
def test_outage_keeps_the_last_value_until_it_is_stale(db, answer, reason):
    """AC2: a failure keeps value and dates; only the age makes the reading stale."""
    resolve(db, fred_series=BOTH, http_get=FakeFred())
    broken = FakeFred({"VIXCLS": answer})
    for days, status in ((1, ReadingStatus.FRESH), (3, ReadingStatus.FRESH), (4, ReadingStatus.STALE)):
        now = NOW + timedelta(days=days)
        reading = resolve(db, now, fred_series=BOTH, http_get=broken)["vix"]
        assert (reading.value, reading.as_of, reading.fetched_at) == (Decimal("18.450"), date(2026, 12, 22), NOW)
        assert reading.reason == reason and evaluate_status(reading, now) is status
    attempts = store.get_fetches(db, "sentiment:vix", "official_csv")
    assert [(attempt.status, attempt.reason) for attempt in attempts] == [("ok", None)] + [("failed", reason)] * 3

    later = NOW + timedelta(days=5)
    recovered = resolve(db, later, fred_series=BOTH,
                        http_get=FakeFred({"VIXCLS": b"DATE,VIXCLS\n2026-12-28,17.1\n"}))["vix"]
    assert (recovered.value, recovered.as_of, recovered.reason) == (Decimal("17.1"), date(2026, 12, 28), None)


def test_failing_series_does_not_affect_the_other(db):
    """A first failure has no value to keep and leaves the second feed alone."""
    result = resolve(db, fred_series=BOTH, http_get=FakeFred({"VIXCLS": requests.Timeout("synthetic")}))
    assert (result["vix"].value, result["vix"].reason) == (None, "fred_unavailable")
    assert result["high_yield_spread"].value == Decimal("3.05")


@pytest.mark.parametrize("series", [(), {"VIXCLS"}])
def test_only_approved_series_are_requested(db, series):
    """AC5: a disabled feed causes no request and names its reason."""
    http = FakeFred()
    result = resolve(db, fred_series=series, http_get=http)
    assert http.calls == list(series)
    for key, reading in result.items():
        if key != "vix" or not series:
            assert (reading.value, reading.reason) == (None, "feed_unapproved_no_manual")
            assert reading.retrieval is RetrievalKind.UNAPPROVED_DISABLED


def test_missing_manual_file_names_a_reason_on_a_fresh_database(db, tmp_path):
    """AC5: a configured but missing file is reported for every indicator without a value."""
    result = resolve(db, manual_path=tmp_path / "absent.json", http_get=FakeFred())
    assert {(r.value, r.reason) for r in result.values()} == {(None, "manual_file_missing")}
    assert "manual_file_missing" in REASON_TEXTS


def test_manual_outage_keeps_the_last_entry(db, manual):
    """A missing file, a broken file and an invalid entry fall back to the last valid entry."""
    path = manual(entry("vdax_new", "19.80"))
    first = resolve(db, manual_path=path)["vdax_new"]
    path.unlink()
    now = NOW + timedelta(days=1)
    kept = resolve(db, now, manual_path=path)["vdax_new"]
    assert (kept.value, kept.as_of, kept.recorded_at) == (first.value, first.as_of, first.recorded_at)
    assert kept.reason == "manual_file_missing" and evaluate_status(kept, now) is ReadingStatus.MANUAL_FALLBACK
    path.write_bytes(b"{")
    assert resolve(db, now, manual_path=path)["vdax_new"].reason == "manual_file_unreadable"
    invalid = resolve(db, now, manual_path=manual(entry("vdax_new", "viel")))["vdax_new"]
    assert (invalid.value, invalid.reason) == (Decimal("19.80"), "manual_invalid_value")


def test_corrected_manual_entry_replaces_a_newer_wrong_one(db, manual):
    """The operator can correct an observation date backwards."""
    resolve(db, manual_path=manual(entry("vdax_new", "91.80")))
    fixed = resolve(db, manual_path=manual(entry("vdax_new", "19.80", "2026-12-22")))["vdax_new"]
    assert (fixed.value, fixed.as_of) == (Decimal("19.80"), date(2026, 12, 22))


def test_withdrawn_sources_do_not_return_after_an_outage(db, manual):
    """A removed entry and a switched-off feed lose their retained value for good."""
    path = manual(entry("fear_and_greed", "22"), entry("vdax_new", "19.80"))
    resolve(db, fred_series=BOTH, manual_path=path, http_get=FakeFred())
    manual(entry("fear_and_greed", "22"))
    withdrawn = resolve(db, fred_series={"BAMLH0A0HYM2"}, manual_path=path, http_get=FakeFred())
    assert withdrawn["vdax_new"].value is None and withdrawn["vix"].value is None
    path.unlink()
    broken = FakeFred(dict.fromkeys(CSV, requests.Timeout("synthetic")))
    result = resolve(db, NOW + timedelta(days=1), fred_series=BOTH, manual_path=path, http_get=broken)
    assert result["vdax_new"].value is None and result["vix"].value is None
    assert result["fear_and_greed"].value == Decimal(22)
    assert result["high_yield_spread"].value == Decimal("3.05")


def test_feed_value_survives_while_a_manual_value_replaces_it(db, manual):
    """A fresh manual entry covers a stale feed value without erasing it."""
    resolve(db, fred_series=BOTH, http_get=FakeFred())
    broken = FakeFred({"VIXCLS": requests.Timeout("synthetic")})
    now = NOW + timedelta(days=6)
    covered = resolve(db, now, fred_series=BOTH, http_get=broken,
                      manual_path=manual(entry("vix", "21.5", "2026-12-28")))["vix"]
    assert (covered.value, covered.retrieval, covered.reason) == (Decimal("21.5"), RetrievalKind.MANUAL, None)
    back = resolve(db, now, fred_series=BOTH, http_get=broken, manual_path=manual())["vix"]
    assert (back.value, back.as_of, back.reason) == (Decimal("18.450"), date(2026, 12, 22), "fred_unavailable")
    assert evaluate_status(back, now) is ReadingStatus.STALE


def test_stale_value_names_the_outage_of_the_other_source(db, manual, tmp_path):
    """An outage stays visible when only a stale value of the other source is left."""
    path = manual(entry("vix", "21.5", "2026-12-10"))
    down = FakeFred({"VIXCLS": requests.Timeout("synthetic")})
    reading = resolve(db, fred_series={"VIXCLS"}, manual_path=path, http_get=down)["vix"]
    assert (reading.value, reading.as_of, reading.retrieval, reading.reason) == (
        Decimal("21.5"), date(2026, 12, 10), RetrievalKind.MANUAL, "fred_unavailable",
    )
    # A feed that is switched off is no outage.
    assert resolve(db, manual_path=path)["vix"].reason is None

    old = FakeFred({"VIXCLS": b"DATE,VIXCLS\n2026-12-14,17.1\n"})
    absent = {"manual_path": tmp_path / "absent.json", "http_get": old}
    reading = resolve(db, fred_series={"VIXCLS"}, **absent)["vix"]
    assert (reading.value, reading.retrieval, reading.reason) == (
        Decimal("17.1"), RetrievalKind.OFFICIAL_CSV, "manual_file_missing",
    )


def test_rejected_entries_are_logged_without_their_content(db, manual, caplog):
    """The operator finds a rejected entry by position; values stay out of the log."""
    path = manual(entry("vdax_new", "19.80"), entry("private_name", "77.123"))
    assert resolve(db, manual_path=path)["vdax_new"].value == Decimal("19.80")
    assert "Position=1 · Grund=manual_unknown_indicator" in caplog.text
    assert "private_name" not in caplog.text and "77.123" not in caplog.text


def test_settings_keep_every_source_off_by_default(tmp_path):
    """Read the approved series and the manual path; reject an unknown series."""
    values = {"DEPOT_DB_PATH": str(tmp_path / "master.sqlite"), "PORTFOLIO_SHEET_ID": "synthetic-source",
              "PORTFOLIO_SHEETS_CREDENTIALS_FILE": "/synthetic/key.json"}
    default = load_settings(values | {"DEPOT_FRED_SERIES": "", "DEPOT_MANUAL_SENTIMENT_PATH": " "})
    assert default == load_settings(values)
    assert default.fred_series == frozenset() and default.manual_sentiment_path is None
    path = tmp_path / "sentiment.json"
    configured = load_settings(values | {"DEPOT_FRED_SERIES": " VIXCLS, BAMLH0A0HYM2,",
                                         "DEPOT_MANUAL_SENTIMENT_PATH": str(path)})
    assert configured.fred_series == BOTH and configured.manual_sentiment_path == path
    assert str(path) not in repr(configured)
    with pytest.raises(ConfigurationError, match="DEPOT_FRED_SERIES"):
        load_settings(values | {"DEPOT_FRED_SERIES": "VIXCLS;BAMLH0A0HYM2"})
