"""Pure parsers for the three inputs of the market sentiment indicators.

No network or file access: the caller passes the bytes of a FRED CSV download, of
the ECB CSV answer or of the operator's manual JSON file. A rejected input becomes
a reading without a value and with a reason, never zero. Observation dates and
``recorded_at`` after the Berlin day of ``fetched_at`` are rejected, because
``market_sentiment`` would count a future date as fresh. Formats:
``docs/MARKET_SENTIMENT.md``.
"""

import csv
import io
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from portfolio_dashboard.market_sentiment import (
    BERLIN,
    CATALOG,
    RetrievalKind,
    SentimentReading,
)

# Indicators with an optional FRED adapter and their series.
FRED_SERIES = {"vix": "VIXCLS", "high_yield_spread": "BAMLH0A0HYM2"}
# Indicators that the ECB answers without approval, by their series key; all others are manual only.
ECB_SERIES = {
    "ciss_euro": "CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX",
    "ciss_us": "CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX",
}
_ECB_COLUMNS = {"KEY", "TIME_PERIOD", "OBS_VALUE"}
# Indicators with a closed scale; a number outside it is no value.
_SCALES = {"fear_and_greed": (0, 100)} | dict.fromkeys(ECB_SERIES, (0, 1))
_MANUAL_FIELDS = {"indicator_id", "value", "as_of", "source_url", "label", "recorded_at"}


def _berlin_day(fetched_at: datetime) -> date:
    """Return the Berlin calendar day of the retrieval.

    :param fetched_at: timezone-aware retrieval time
    :return: the latest day an observation may carry
    :raises ValueError: if ``fetched_at`` is naive
    """
    if fetched_at.utcoffset() is None:
        raise ValueError("fetched_at must be timezone-aware")
    return fetched_at.astimezone(BERLIN).date()


def _decimal(raw: object) -> Decimal | None:
    """Read an exact finite number from text or a JSON number.

    :param raw: text or ``Decimal``; every other type is refused
    :return: the number, ``None`` if there is none
    """
    if not isinstance(raw, str | Decimal):
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _in_scale(indicator_id: str, value: Decimal) -> bool:
    """Say whether a number lies on the scale of its indicator, if that scale is closed.

    :param indicator_id: catalog ID
    :param value: finite number
    :return: whether the number may be a value of the indicator
    """
    if indicator_id not in _SCALES:
        return True
    low, high = _SCALES[indicator_id]
    return low <= value <= high


def _day(raw: object, today: date) -> date | None:
    """Read an ISO date that is not in the future.

    :param raw: untrusted date text
    :param today: latest accepted day
    :return: the date, ``None`` if unusable
    """
    try:
        day = date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    return day if day <= today else None


def _moment(raw: object, today: date) -> datetime | None:
    """Read a timezone-aware ISO timestamp that is not after ``today`` in Berlin.

    :param raw: untrusted timestamp text
    :param today: latest accepted Berlin day
    :return: the timestamp, ``None`` if unusable
    """
    try:
        moment = datetime.fromisoformat(raw)
        if moment.utcoffset() is None or moment.astimezone(BERLIN).date() > today:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return moment


def _is_safe_url(raw: object) -> bool:
    """Accept only a plain HTTPS address with a host and without credentials.

    :param raw: untrusted URL
    :return: whether the URL may be stored and linked
    """
    # urlsplit silently drops tabs and line breaks, so check the raw text first.
    if not isinstance(raw, str) or not raw.isprintable() or " " in raw:
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None


def _unapproved(indicator_id: str, fetched_at: datetime) -> SentimentReading:
    """Build the gap of an indicator that has neither a feed nor a manual entry.

    :param indicator_id: catalog ID
    :param fetched_at: retrieval time
    :return: reading without a value
    """
    return SentimentReading(indicator_id, RetrievalKind.UNAPPROVED_DISABLED,
                            fetched_at=fetched_at, reason="feed_unapproved_no_manual")


def parse_fred_csv(indicator_id: str, raw_bytes: bytes, fetched_at: datetime) -> SentimentReading:
    """Take the most recent valid observation from a FRED CSV download.

    Missing (``.``), unreadable and future rows are skipped. An indicator without
    a FRED series never gets a value from the bytes.

    :param indicator_id: catalog ID
    :param raw_bytes: content of the CSV file
    :param fetched_at: timezone-aware retrieval time
    :return: the observation, or a reading without a value and with a reason
    :raises KeyError: for an ID outside the catalog
    :raises ValueError: if ``fetched_at`` is naive
    """
    today = _berlin_day(fetched_at)
    series = FRED_SERIES.get(indicator_id)
    if series is None:
        return _unapproved(CATALOG[indicator_id].id, fetched_at)

    def gap(reason: str) -> SentimentReading:
        """Build the reading for a file without a usable value."""
        return SentimentReading(indicator_id, RetrievalKind.OFFICIAL_CSV,
                                fetched_at=fetched_at, reason=reason)

    try:
        text = raw_bytes.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except (UnicodeDecodeError, csv.Error):
        return gap("fred_unreadable")
    if not rows or rows[0] not in (["DATE", series], ["observation_date", series]):
        return gap("fred_unreadable")
    observations = []
    for row in rows[1:]:
        if len(row) != 2:
            continue
        day, value = _day(row[0], today), _decimal(row[1])
        if day is not None and value is not None:
            observations.append((day, value))
    if not observations:
        return gap("fred_no_valid_value")
    as_of, value = max(observations, key=lambda observation: observation[0])
    return SentimentReading(indicator_id, RetrievalKind.OFFICIAL_CSV, value, as_of, fetched_at)


def parse_ecb_csv(raw_bytes: bytes, fetched_at: datetime) -> dict[str, SentimentReading]:
    """Take the most recent valid observation of each CISS series from the ECB's CSV answer.

    Columns are found by name. Empty, non-numeric, infinite and future rows, values
    outside 0 to 1 and rows of other series are skipped.

    :param raw_bytes: content of the answer
    :param fetched_at: timezone-aware retrieval time
    :return: one reading per ID in ``ECB_SERIES``, with its value or a reason
    :raises ValueError: if ``fetched_at`` is naive
    """
    today = _berlin_day(fetched_at)

    def gap(indicator_id: str, reason: str) -> SentimentReading:
        """Build the reading of a series without a usable value."""
        return SentimentReading(indicator_id, RetrievalKind.OFFICIAL_CSV,
                                fetched_at=fetched_at, reason=reason)

    try:
        reader = csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig"), newline=""), strict=True)
        columns, rows = set(reader.fieldnames or ()), list(reader)
    except (UnicodeDecodeError, csv.Error):
        columns, rows = set(), []
    if not _ECB_COLUMNS <= columns:
        return {key: gap(key, "ecb_unreadable") for key in ECB_SERIES}
    readings = {}
    for indicator_id, series in ECB_SERIES.items():
        observations = []
        for row in rows:
            if row["KEY"] != series:
                continue
            day, value = _day(row["TIME_PERIOD"], today), _decimal(row["OBS_VALUE"])
            if day is not None and value is not None and _in_scale(indicator_id, value):
                observations.append((day, value))
        if not observations:
            readings[indicator_id] = gap(indicator_id, "ecb_no_valid_value")
            continue
        as_of, value = max(observations, key=lambda observation: observation[0])
        readings[indicator_id] = SentimentReading(
            indicator_id, RetrievalKind.OFFICIAL_CSV, value, as_of, fetched_at,
        )
    return readings


def _fields(pairs: list[tuple[str, object]]) -> dict:
    """Keep a JSON object; a repeated key adds a ``None`` key so the row is rejected.

    :param pairs: key/value pairs of one object
    :return: the object
    """
    fields = dict(pairs)
    return fields if len(fields) == len(pairs) else {**fields, None: None}


def _manual_reading(entry: dict, indicator_id: str, fetched_at: datetime,
                    today: date) -> SentimentReading:
    """Validate one manual entry of a known indicator.

    :param entry: decoded JSON object
    :param indicator_id: its catalog ID
    :param fetched_at: retrieval time
    :param today: Berlin day of the retrieval
    :return: the reading, or a gap naming the first defect
    """
    def gap(reason: str) -> SentimentReading:
        """Build the reading for a rejected entry."""
        return SentimentReading(indicator_id, RetrievalKind.MANUAL,
                                fetched_at=fetched_at, reason=reason)

    label = entry.get("label")
    if not entry.keys() <= _MANUAL_FIELDS or not isinstance(label, str | None):
        return gap("manual_invalid_entry")
    value = _decimal(entry.get("value"))
    if value is None or not _in_scale(indicator_id, value):
        return gap("manual_invalid_value")
    as_of = _day(entry.get("as_of"), today)
    recorded_at = _moment(entry.get("recorded_at"), today)
    if as_of is None or recorded_at is None:
        return gap("manual_invalid_date")
    source_url = entry.get("source_url")
    if not _is_safe_url(source_url):
        return gap("manual_unsafe_source")
    return SentimentReading(indicator_id, RetrievalKind.MANUAL, value, as_of, fetched_at,
                            source_url, label, recorded_at)


def _preference(reading: SentimentReading) -> tuple:
    """Rank entries of one indicator: a value beats a gap, then the newest dates.

    :param reading: reading of a manual entry
    :return: sort key
    """
    return reading.value is not None, reading.as_of, reading.recorded_at


def parse_manual_sentiment(
    raw_bytes: bytes, fetched_at: datetime
) -> tuple[dict[str, SentimentReading], tuple[tuple[int, str], ...]]:
    """Read the operator's JSON array of manual values.

    Every entry is judged on its own. Of several valid entries for one indicator
    the latest observation wins, then the latest ``recorded_at``.

    :param raw_bytes: content of the JSON file
    :param fetched_at: timezone-aware retrieval time
    :return: readings by indicator ID, and ``(array index, reason code)`` of every
        rejected entry. An indicator without a feed is always present; one with a
        feed only if the file names it, so that the feed's reason is not replaced.
        An unreadable file yields a gap for every indicator.
    :raises ValueError: if ``fetched_at`` is naive
    """
    today = _berlin_day(fetched_at)
    try:
        # _decimal turns an unusable number into None, so it only costs its own entry.
        entries = json.loads(raw_bytes.decode("utf-8-sig"), parse_float=_decimal,
                             parse_int=_decimal, object_pairs_hook=_fields)
    except (ValueError, RecursionError):
        entries = None
    if not isinstance(entries, list):
        return {key: SentimentReading(key, RetrievalKind.MANUAL, fetched_at=fetched_at,
                                      reason="manual_file_unreadable")
                for key in CATALOG}, ()
    readings: dict[str, SentimentReading] = {}
    rejected = []
    for index, entry in enumerate(entries):
        indicator_id = entry.get("indicator_id") if isinstance(entry, dict) else None
        if not isinstance(indicator_id, str) or indicator_id not in CATALOG:
            rejected.append((index, "manual_unknown_indicator"))
            continue
        reading = _manual_reading(entry, indicator_id, fetched_at, today)
        if reading.value is None:
            rejected.append((index, reading.reason))
        current = readings.get(indicator_id)
        if current is None or _preference(reading) > _preference(current):
            readings[indicator_id] = reading
    for key in CATALOG:
        if key not in FRED_SERIES and key not in ECB_SERIES:
            readings.setdefault(key, _unapproved(key, fetched_at))
    return readings, tuple(rejected)
