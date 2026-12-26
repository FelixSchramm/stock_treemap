"""Collect the market sentiment readings of one run and keep the last valid values.

The ECB stress index needs no approval and is asked once per run. The optional FRED
feeds are off unless the operator approved the series, and the manual JSON file is
read only if a path is configured. The table ``datasets`` keeps the last valid
reading per indicator and source, so an outage falls back to it with its original
dates. Rules: ``docs/MARKET_SENTIMENT.md``.
"""

import logging
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import requests

from portfolio_dashboard.market_sentiment import (
    CATALOG,
    ReadingStatus,
    RetrievalKind,
    SentimentReading,
    choose_reading,
    evaluate_status,
)
from portfolio_dashboard.market_sentiment_parsers import (
    ECB_SERIES,
    FRED_SERIES,
    parse_ecb_csv,
    parse_fred_csv,
    parse_manual_sentiment,
)

from . import store

_LOG = logging.getLogger(__name__)
_FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
# Both series in one request; the last observations bridge gaps at the end.
_ECB_URL = "https://data-api.ecb.europa.eu/service/data/CISS/D.U2+US.Z0Z.4F.EC.SS_CIN.IDX"
_ECB_PARAMS = {"lastNObservations": 10, "format": "csvdata", "detail": "dataonly"}
_TIMEOUT_SECONDS = 15


def _fetch_feed(
    indicator_id: str, now: datetime, fred_series: Collection[str], http_get: Callable
) -> SentimentReading:
    """Request the feed of an indicator, but only if its series is approved.

    :param indicator_id: catalog ID
    :param now: start of the run
    :param fred_series: approved FRED series
    :param http_get: transport with the signature of ``requests.get``
    :return: the observation, or a gap with its reason
    """
    series = FRED_SERIES.get(indicator_id)
    if series not in fred_series:
        return SentimentReading(indicator_id, RetrievalKind.UNAPPROVED_DISABLED,
                                fetched_at=now, reason="feed_unapproved_no_manual")
    try:
        response = http_get(_FRED_URL, params={"id": series}, timeout=_TIMEOUT_SECONDS)
        response.raise_for_status()
    except requests.RequestException:
        return SentimentReading(indicator_id, RetrievalKind.OFFICIAL_CSV,
                                fetched_at=now, reason="fred_unavailable")
    return parse_fred_csv(indicator_id, response.content, now)


def _fetch_ecb(now: datetime, http_get: Callable) -> dict[str, SentimentReading]:
    """Request both CISS series with one call; they need no key and no approval.

    :param now: start of the run
    :param http_get: transport with the signature of ``requests.get``
    :return: by indicator ID the observation, or a gap with its reason
    """
    try:
        response = http_get(_ECB_URL, params=_ECB_PARAMS, timeout=_TIMEOUT_SECONDS)
        response.raise_for_status()
    except requests.RequestException:
        return {key: SentimentReading(key, RetrievalKind.OFFICIAL_CSV,
                                      fetched_at=now, reason="ecb_unavailable") for key in ECB_SERIES}
    return parse_ecb_csv(response.content, now)


def _read_manual(path: Path | None, now: datetime) -> dict[str, SentimentReading]:
    """Read the operator's file; log rejected entries by position, never by content.

    :param path: configured file, ``None`` if manual values are not used
    :param now: start of the run
    :return: readings by indicator ID, without the indicators that have no entry
    """
    if path is None:
        return {}
    try:
        raw = path.read_bytes()
    except OSError:
        return {key: SentimentReading(key, RetrievalKind.MANUAL, fetched_at=now,
                                      reason="manual_file_missing") for key in CATALOG}
    readings, rejected = parse_manual_sentiment(raw, now)
    for index, reason in rejected:
        _LOG.warning("Manueller Stimmungswert abgelehnt · Position=%s · Grund=%s", index, reason)
    return {key: reading for key, reading in readings.items() if reading.retrieval is RetrievalKind.MANUAL}


def _remember(
    db: sqlite3.Connection, indicator_id: str, source: RetrievalKind,
    reading: SentimentReading | None, now: datetime,
) -> SentimentReading | None:
    """Store a valid reading, or replace a failed one with the last valid reading.

    :param db: master database inside the caller's transaction
    :param indicator_id: catalog ID
    :param source: feed or manual file
    :param reading: result of this run
    :param now: start of the run
    :return: the reading, or the retained one with the reason of the outage
    """
    # A colon cannot occur in a company key, which shares this table.
    key = f"sentiment:{indicator_id}"
    if reading is None or reading.retrieval is not source:
        # Switched off or withdrawn by the operator: a later outage must not bring the value back.
        db.execute("DELETE FROM datasets WHERE key = ? AND name = ?", (key, source.value))
        return reading
    if reading.value is not None:
        store.upsert_dataset(db, store.Dataset(key, source.value, reading.as_of, now, reading))
        return reading
    store.record_fetch_failure(db, key, source.value, now, reading.reason)
    last = store.get_dataset(db, key, source.value, SentimentReading)
    return reading if last is None else replace(last.payload, reason=reading.reason)


def _choose(
    feed: SentimentReading, manual: SentimentReading | None, now: datetime
) -> SentimentReading:
    """Choose the reading to show; a stale one also names the outage of the other source.

    :param feed: feed reading or its retained value
    :param manual: manual reading or its retained value, if there is one
    :param now: start of the run
    :return: the chosen reading with unchanged value and dates
    """
    chosen = choose_reading(feed, manual, now)
    if chosen.reason is None and evaluate_status(chosen, now) is ReadingStatus.STALE:
        for source in (feed, manual):
            if source is not None and source.retrieval is not RetrievalKind.UNAPPROVED_DISABLED and source.reason:
                return replace(chosen, reason=source.reason)
    return chosen


def refresh_sentiment(
    db: sqlite3.Connection, now: datetime, *, fred_series: Collection[str] = (),
    manual_path: Path | None = None, http_get: Callable | None = None,
) -> tuple[SentimentReading, ...]:
    """Resolve all indicators and remember the valid readings of this run.

    :param db: open master database
    :param now: timezone-aware start of the run
    :param fred_series: approved FRED series; no other series is requested
    :param manual_path: optional file with manual values
    :param http_get: transport with the signature of ``requests.get``
    :return: one reading per indicator in catalog order
    """
    manual = _read_manual(manual_path, now)
    get = http_get or requests.get
    feeds = {key: _fetch_feed(key, now, fred_series, get) for key in CATALOG if key not in ECB_SERIES}
    feeds |= _fetch_ecb(now, get)
    with db:
        return tuple(
            _choose(
                _remember(db, key, RetrievalKind.OFFICIAL_CSV, feeds[key], now),
                _remember(db, key, RetrievalKind.MANUAL, manual.get(key), now),
                now,
            )
            for key in CATALOG
        )
