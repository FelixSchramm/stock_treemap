"""Read-only snapshot source and coordinator without UI or provider imports.

Reads the published backend snapshot (``r2``, local ``PORTFOLIO_SNAPSHOT_DIR``,
or the bundled ``demo_snapshot/``) using plain thread-safe caching helpers so
both Streamlit and the planned web API server can reuse this module.
"""

import gzip
import hashlib
import json
import sqlite3
import threading
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from botocore.exceptions import BotoCoreError, ClientError

from portfolio_dashboard.backend import store
from portfolio_dashboard.backend.alerts import is_trading_day
from portfolio_dashboard.backend.codec import decode
from portfolio_dashboard.backend.export import (
    DEMO_SNAPSHOT_DIR,
    RUN_STATUS_FILE,
    SNAPSHOT_SCHEMA,
    SOURCE_TIME_AREAS,
)
from portfolio_dashboard.backend.markets import (
    GroupBreadth,
    MarketBundle,
    MarketGroup,
    VenueSessions,
    group_breadth,
)
from portfolio_dashboard.backend.r2 import _LIVE_OBJECT, _SNAPSHOT_OBJECT
from portfolio_dashboard.backend.verify import (
    _HEX64,
    _parse_generated_at,
    _safe_local_file,
)
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.economic_calendar import EconomicEvent
from portfolio_dashboard.exploration.key_figures_data import KeyFiguresData
from portfolio_dashboard.exploration.signal_card_data import SignalCardData
from portfolio_dashboard.indices import IndexBundle
from portfolio_dashboard.instruments import (
    VerifiedListing,
    _validate_registry,
    resolve_listing,
)
from portfolio_dashboard.market_overview import Breadth, MarketQuote, period_curve
from portfolio_dashboard.models import (
    DataWarning,
    PortfolioSnapshot,
    PositionActivity,
    Provenance,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.performance import DepotPerformance, Figure
from portfolio_dashboard.portfolio_risk import DepotRisk
from portfolio_dashboard.price_periods import price_change_percent
from portfolio_dashboard.refresh import (
    DashboardBundle,
    _format_timestamp,
    format_snapshot_age,
)
from portfolio_dashboard.treemap import Performance
from portfolio_dashboard.valuation_snapshot import ValuationDetail, ValuationOverview
from portfolio_dashboard.valuations import EurValuationStatus, ValuationGroup
from portfolio_dashboard.watchlist_quotes import (
    PERIODS,
    WatchlistBundle,
    WatchlistEntry,
    WatchlistEntryStatus,
    WatchlistOrigin,
    WatchlistPeriodValue,
)
from portfolio_dashboard.watchlist_sheet import WatchlistSnapshot

MANIFEST_TTL_SECONDS = 60
DEFAULT_OBJECT_CACHE_SIZE = 32
# A local file is read again in a millisecond, so its bytes need not stay beside the decoded content.
LOCAL_OBJECT_CACHE_SIZE = 2
ANALYSIS_CACHE_SIZE = 8
MAX_TRADING_AGE = timedelta(hours=24)
SUPPORTED_SCHEMAS = (SNAPSHOT_SCHEMA, SNAPSHOT_SCHEMA - 1)

SCHEMA_MISMATCH_MESSAGE = "App und Daten passen nicht zusammen – Pi-Update ausstehend"
SNAPSHOT_UNAVAILABLE_MESSAGE = "Daten nicht verfügbar: Snapshot fehlt oder ist ungültig."

_BERLIN = ZoneInfo("Europe/Berlin")
_RUN_LABELS = {
    "daily": "Tageslauf",
    "live": "Live-Lauf",
    "request": "Auftragslauf",
}
AREA_LABELS = {
    "depot": "Depot",
    "watchlist": "Watchlist",
    "markets": "Märkte",
    "fundamentals": "Fundamentaldaten",
    "analysis": "Analyse",
}
_R2_REQUIRED_FIELDS = ("endpoint", "bucket", "access_key_id", "secret_access_key")


class SnapshotError(RuntimeError):
    """Safe German error raised when snapshot metadata or objects cannot be used."""


class _SnapshotObjectMissing(SnapshotError):
    """Distinguish a missing object from invalid data or a transport failure."""


class SnapshotSchemaError(SnapshotError):
    """Raised when a daily snapshot uses an unsupported ``snapshot_schema``."""

    def __init__(self) -> None:
        """Create a schema error with the app's fixed compatibility message."""
        super().__init__(SCHEMA_MISMATCH_MESSAGE)


@dataclass(frozen=True, slots=True)
class SourceTime:
    """UTC source or write coverage for one data area or company analysis."""

    oldest_at: datetime | None = None
    newest_at: datetime | None = None
    known_count: int = 0
    total_count: int = 0
    as_of: date | None = None


@dataclass(frozen=True, slots=True)
class SnapshotManifest:
    """Validated metadata parsed from ``manifest.json`` or ``live/manifest.json``."""

    snapshot_schema: int
    generated_at: datetime
    code_version: str | None
    files: dict[str, dict[str, object]]
    digest: str
    core_sha256: str | None = None  # Live only: the daily core its rows belong to.
    source_times: dict[str, SourceTime] = field(default_factory=dict)
    analysis_source_times: dict[str, SourceTime] = field(default_factory=dict)
    has_source_times: bool = False


@dataclass(frozen=True, slots=True)
class RunStatus:
    """Minimal run record extracted from the core snapshot's ``runs`` table."""

    kind: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    error: str | None


@dataclass(frozen=True, slots=True)
class SnapshotBanner:
    """Header banner state derived from manifest freshness and stored run outcomes."""

    available: bool
    schema_mismatch: bool
    effective_at: datetime | None
    daily_at: datetime | None
    live_at: datetime | None
    stale: bool
    failed_run: RunStatus | None
    reason: str | None
    message: str
    version: tuple[str | None, ...]
    generated_at: datetime | None = None
    depot_age_unknown: bool = False
    source_time_fallback: bool = False
    area_lines: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _R2Settings:
    """Validated R2 read configuration without exposing secret values in ``repr``."""

    endpoint: str
    bucket: str
    access_key_id: str
    secret_access_key: str

    def __repr__(self) -> str:
        """Identify the endpoint and bucket without credentials."""
        return f"_R2Settings(endpoint={self.endpoint!r}, bucket={self.bucket!r})"


class _ManifestCache:
    """Thread-safe TTL cache storing raw manifest bytes (or ``None`` when absent)."""

    def __init__(self) -> None:
        """Start with no cached manifests."""
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[datetime, bytes | None]] = {}

    def get(
        self,
        key: str,
        loader: Callable[[], bytes | None],
        *,
        now: datetime,
        ttl_seconds: float,
        refresh: bool,
    ) -> bytes | None:
        """Return cached manifest bytes while fresh, otherwise invoke ``loader``."""
        with self._lock:
            entry = self._entries.get(key)
            if not refresh and entry is not None:
                fetched_at, payload = entry
                age = (now - fetched_at).total_seconds()
                if 0 <= age < ttl_seconds:
                    return payload
            payload = loader()
            self._entries[key] = (now, payload)
            return payload


class _ObjectCache:
    """Thread-safe LRU cache for verified, content-hashed snapshot objects."""

    def __init__(self, max_entries: int = DEFAULT_OBJECT_CACHE_SIZE) -> None:
        """Set the maximum number of retained objects."""
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, object, object], bytes] = OrderedDict()

    def get(self, key: tuple[str, object, object], loader: Callable[[], bytes]) -> bytes:
        """Return bytes verified against the same manifest metadata."""
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached
        data = loader()
        with self._lock:
            self._entries[key] = data
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return data


def _read_r2_object(client: Any, bucket: str, key: str) -> bytes | None:
    """Fetch one object from R2, returning ``None`` only when the key is missing."""
    try:
        with closing(client.get_object(Bucket=bucket, Key=key)["Body"]) as body:
            return body.read()
    except ClientError as error:
        if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
    except (BotoCoreError, OSError):
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None


def _read_local_object(root: Path, relative_name: str) -> bytes | None:
    """Read a regular non-symlink file inside ``root``, returning ``None`` if absent."""
    try:
        path = _safe_local_file(root, relative_name)
        return path.read_bytes() if path is not None else None
    except OSError:
        return None


def _parse_iso_date(raw: object) -> date | None:
    """Parse a strict ``YYYY-MM-DD`` date string without inventing a time of day.

    :param raw: Raw JSON value for ``as_of``.
    :return: Parsed ``date`` or ``None`` if absent or invalid.
    """
    if not isinstance(raw, str) or len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _parse_source_time(raw: object) -> SourceTime | None:
    """Parse one optional ``source_time`` entry without accepting naive or inverted bounds.

    :param raw: Raw JSON mapping describing area or company timestamp coverage.
    :return: Validated ``SourceTime``, or ``None`` if ``raw`` is not a mapping.
    """
    if not isinstance(raw, dict):
        return None
    oldest_at = _parse_generated_at(raw.get("oldest_at"))
    newest_at = _parse_generated_at(raw.get("newest_at"))
    if (
        (oldest_at is None) != (newest_at is None)
        or (oldest_at is not None and newest_at is not None and oldest_at > newest_at)
    ):
        oldest_at = newest_at = None
    raw_known = raw.get("known_count")
    raw_total = raw.get("total_count")
    known_count = raw_known if type(raw_known) is int and raw_known >= 0 else 0
    total_count = raw_total if type(raw_total) is int and raw_total >= 0 else 0
    if oldest_at is None:
        known_count = 0
    if known_count > total_count:
        total_count = known_count
    return SourceTime(
        oldest_at=oldest_at,
        newest_at=newest_at,
        known_count=known_count,
        total_count=total_count,
        as_of=_parse_iso_date(raw.get("as_of")),
    )


def _parse_manifest(raw: bytes, *, live: bool = False) -> SnapshotManifest:
    """Decode and validate a daily or live manifest JSON payload.

    :param raw: Exact UTF-8 bytes of the manifest.
    :param live: True for ``live/manifest.json``, False for the daily manifest.
    :return: Validated ``SnapshotManifest``.
    """
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
    if not isinstance(data, dict):
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)

    schema = data.get("snapshot_schema")
    if type(schema) is not int or schema not in SUPPORTED_SCHEMAS:
        raise SnapshotSchemaError()

    generated_at = _parse_generated_at(data.get("generated_at"))
    if generated_at is None:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)

    raw_files = data.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
    if not live and "core" not in raw_files:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)

    pattern = _LIVE_OBJECT if live else _SNAPSHOT_OBJECT
    suffix = ".json.gz" if live else ".sqlite.gz"
    files: dict[str, dict[str, object]] = {}
    analysis_source_times: dict[str, SourceTime] = {}
    for logical, entry in raw_files.items():
        if not isinstance(logical, str) or not isinstance(entry, dict):
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
        object_name = entry.get("object")
        digest = entry.get("sha256")
        size = entry.get("size")
        if (
            not isinstance(object_name, str)
            or not pattern.fullmatch(object_name)
            or not object_name.startswith(f"{logical}-")
            or not isinstance(digest, str)
            or not _HEX64.fullmatch(digest)
            or not object_name.endswith(f"-{digest[:12]}{suffix}")
        ):
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
        if size is not None and (type(size) is not int or size < 1):
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
        files[logical] = dict(entry)
        if not live and logical.startswith("analysis/"):
            parsed_company_time = _parse_source_time(entry.get("source_time"))
            if parsed_company_time is not None:
                analysis_source_times[logical.removeprefix("analysis/")] = parsed_company_time

    has_source_times = not live and "source_times" in data
    source_times: dict[str, SourceTime] = {}
    if has_source_times and isinstance(raw_source_times := data.get("source_times"), dict):
        for area, raw_entry in raw_source_times.items():
            if area in SOURCE_TIME_AREAS:
                parsed_area_time = _parse_source_time(raw_entry)
                if parsed_area_time is not None:
                    source_times[area] = parsed_area_time

    code_version = data.get("code_version")
    core_sha256 = data.get("core_sha256")
    return SnapshotManifest(
        snapshot_schema=schema,
        generated_at=generated_at,
        code_version=code_version if isinstance(code_version, str) else None,
        files=files,
        digest=hashlib.sha256(raw).hexdigest(),
        core_sha256=core_sha256 if isinstance(core_sha256, str) else None,
        source_times=source_times,
        analysis_source_times=analysis_source_times,
        has_source_times=has_source_times,
    )


def _verify_object(data: bytes, entry: Mapping[str, object]) -> bytes:
    """Confirm that downloaded bytes match manifest size and SHA-256."""
    expected_size = entry.get("size")
    if expected_size is not None and len(data) != expected_size:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
    return data


def _decompress_gzip(data: bytes) -> bytes:
    """Decompress gzipped snapshot content into memory with safe error translation."""
    try:
        return gzip.decompress(data)
    except (EOFError, OSError, zlib.error):
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None


def _open_snapshot_db(compressed_bytes: bytes) -> sqlite3.Connection:
    """Open an exported SQLite database in memory with read-only queries."""
    raw = _decompress_gzip(compressed_bytes)
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(raw)
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    except (sqlite3.Error, ValueError):
        conn.close()
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
    if user_version not in SUPPORTED_SCHEMAS:
        conn.close()
        raise SnapshotSchemaError()
    return conn


def _read_runs(conn: sqlite3.Connection) -> tuple[RunStatus, ...]:
    """Read stored runs newest-first from the in-memory core database."""
    try:
        rows = conn.execute(
            "SELECT kind, status, started_at, finished_at, error FROM runs "
            "ORDER BY started_at DESC, id DESC"
        ).fetchall()
    except sqlite3.Error:
        return ()
    result: list[RunStatus] = []
    for kind, status, started_raw, finished_raw, error in rows:
        started_at = _parse_generated_at(started_raw)
        if started_at is None:
            continue
        finished_at = _parse_generated_at(finished_raw) if finished_raw is not None else None
        result.append(
            RunStatus(
                kind=str(kind),
                status=str(status),
                started_at=started_at,
                finished_at=finished_at,
                error=error if isinstance(error, str) and error.strip() else None,
            )
        )
    return tuple(result)


def _parse_run_status(raw: bytes | None, kind: str) -> RunStatus | None:
    """Decode the status file the backend wrote for ``kind``; a missing or broken one is ``None``."""
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
        status, reason = data["status"], data["reason"]
        started_at = _parse_generated_at(data["started_at"])
        finished_at = _parse_generated_at(data["finished_at"])
        if data["kind"] != kind:
            return None
    except (ValueError, OverflowError, RecursionError, KeyError, TypeError):
        return None
    if status not in ("ok", "partial", "failed") or started_at is None or finished_at is None:
        return None
    if reason is not None and not isinstance(reason, str):
        return None
    return RunStatus(kind, status, started_at, finished_at, reason if reason and reason.strip() else None)


def _select_failed_run(runs: tuple[RunStatus, ...]) -> RunStatus | None:
    """Return the latest failed daily run, or the latest overall run if it failed."""
    if not runs:
        return None
    ordered = sorted(runs, key=lambda r: r.finished_at or r.started_at, reverse=True)
    latest_daily = next((r for r in ordered if r.kind == "daily"), None)
    if latest_daily is not None and latest_daily.status == "failed":
        return latest_daily
    if ordered[0].status == "failed":
        return ordered[0]
    return None


def _decode_result[T](conn: sqlite3.Connection, scope: str, name: str, payload_type: type[T]) -> T | None:
    """Decode one typed JSON result row from ``results`` where ``key == ''``."""
    try:
        row = conn.execute(
            "SELECT payload FROM results WHERE scope = ? AND key = '' AND name = ?",
            (scope, name),
        ).fetchone()
    except sqlite3.Error:
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
    return _decode_payload(payload_type, None if row is None else row[0])


def _decode_payload[T](payload_type: type[T], raw: str | None) -> T | None:
    """Decode an optional stored result without exposing its contents on failure."""
    if raw is None:
        return None
    try:
        return decode(payload_type, json.loads(raw))
    except (TypeError, ValueError, KeyError, InvalidOperation, OverflowError, RecursionError):
        raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None


def _decode_core(
    compressed_bytes: bytes,
) -> tuple[
    DashboardBundle,
    tuple[VerifiedListing, ...],
    WatchlistBundle | None,
    MarketBundle | None,
    tuple[RunStatus, ...],
    tuple[store.Company, ...],
    dict[tuple[str, str, str], str],
    datetime | None,
]:
    """Read core bundles and retain optional results for lazy decoding."""
    with closing(_open_snapshot_db(compressed_bytes)) as conn:
        depot = _decode_result(conn, "depot", "bundle", DashboardBundle)
        if depot is None:
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
        listings = _decode_result(conn, "depot", "listings", tuple[VerifiedListing, ...]) or ()
        watchlist = _decode_result(conn, "watchlist", "bundle", WatchlistBundle)
        markets = _decode_result(conn, "markets", "bundle", MarketBundle)
        runs = _read_runs(conn)
        try:
            companies = store.list_companies(conn)
            results = {
                (scope, key, name): payload
                for scope, key, name, payload in conn.execute(
                    "SELECT scope, key, name, payload FROM results WHERE scope IN ('analysis', 'valuation') "
                    "OR (scope = 'depot' AND name IN ('performance', 'risk')) "
                    "OR (scope = 'watchlist' AND name IN ('held', 'correlation'))"
                )
            }
            valuation_stamp = conn.execute(
                "SELECT snapshots.written_at FROM snapshots JOIN results ON snapshots.day = results.as_of "
                "WHERE snapshots.kind = 'valuation' AND results.scope = 'valuation' "
                "AND results.key = '' AND results.name = 'overview'"
            ).fetchone()
        except (sqlite3.Error, TypeError, ValueError, KeyError, InvalidOperation, RecursionError):
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
    valuation_at = _parse_generated_at(valuation_stamp[0]) if valuation_stamp is not None else None
    return depot, listings, watchlist, markets, runs, companies, results, valuation_at


def _overlay_depot(
    daily: DashboardBundle, live_payload: object, live_at: datetime
) -> DashboardBundle:
    """Apply precomputed live depot valuations and Today returns without recalculating."""
    if not isinstance(live_payload, dict):
        return daily
    try:
        total_eur = decode(Decimal | None, live_payload.get("total_eur"))
        raw_positions = live_payload.get("positions", ())
        raw_groups = live_payload.get("groups", ())
        if not isinstance(raw_positions, list) or not isinstance(raw_groups, list):
            return daily
        pos_updates: dict[int, dict[str, Any]] = {}
        for item in raw_positions:
            if not isinstance(item, dict) or type(item.get("source_row")) is not int:
                return daily
            pos_updates[item["source_row"]] = item
        group_updates: dict[tuple[int, ...], dict[str, Any]] = {}
        for item in raw_groups:
            if not isinstance(item, dict) or not isinstance(item.get("source_rows"), list):
                return daily
            rows_key = tuple(sorted(item["source_rows"]))
            group_updates[rows_key] = item

        updated_positions = []
        updated_pos_vals = []
        by_row = {}
        for pv in daily.valuation.positions:
            row = pv.position.source_row
            live_row = pos_updates.get(row)
            if live_row is None:
                updated_positions.append(pv.position)
                updated_pos_vals.append(pv)
                by_row[row] = pv
                continue
            source = live_row.get("source")
            position = pv.position
            if source in ("live", "cached_live"):
                price = decode(Decimal | None, live_row.get("price"))
                unit = decode(QuoteUnit | None, live_row.get("unit"))
                observed_at = decode(datetime | None, live_row.get("observed_at"))
                if price is not None and unit is not None:
                    prov_source = (
                        ValuationSource.CACHED_PROVIDER
                        if source == "cached_live"
                        else ValuationSource.PROVIDER
                    )
                    provenance = Provenance(
                        prov_source,
                        observed_at or live_at,
                        observed_at=observed_at,
                        provider="yfinance",
                    )
                    warnings = ()
                    if live_row.get("quote_reason") == "quote_fetch_failed":
                        warnings = (DataWarning("quote_fetch_failed", "Kursabruf fehlgeschlagen"),)
                    position = replace(
                        position,
                        valuation=Valuation(
                            price=price,
                            unit=unit,
                            status=ValueStatus.AVAILABLE,
                            provenance=provenance,
                            warnings=warnings,
                        ),
                    )
            amount_eur = decode(Decimal | None, live_row.get("amount_eur"))
            weight_fraction = decode(Decimal | None, live_row.get("weight_fraction"))
            val_status_raw = live_row.get("valuation_status")
            val_status = (
                EurValuationStatus(val_status_raw)
                if isinstance(val_status_raw, str)
                else pv.status
            )
            new_pv = replace(
                pv,
                position=position,
                amount_eur=amount_eur,
                weight_fraction=weight_fraction,
                status=val_status,
            )
            updated_positions.append(position)
            updated_pos_vals.append(new_pv)
            by_row[row] = new_pv

        daily_today_perfs = daily.course_performances.get(
            "Heute", (Performance(None),) * len(daily.valuation.groups)
        )
        daily_today_reasons = daily.period_reasons.get(
            "Heute", (None,) * len(daily.valuation.groups)
        )
        updated_groups = []
        today_perfs = []
        today_reasons = []
        for idx, group in enumerate(daily.valuation.groups):
            members = tuple(by_row[m.position.source_row] for m in group.members)
            rows_key = tuple(sorted(m.position.source_row for m in group.members))
            live_group = group_updates.get(rows_key)
            if live_group is None:
                updated_groups.append(replace(group, members=members))
                today_perfs.append(daily_today_perfs[idx])
                today_reasons.append(daily_today_reasons[idx])
                continue
            amount_eur = decode(Decimal | None, live_group.get("amount_eur"))
            weight_fraction = decode(Decimal | None, live_group.get("weight_fraction"))
            today = decode(Decimal | None, live_group.get("today"))
            today_reason = live_group.get("today_reason")
            first = next(
                (m for m in members if m.position.activity is PositionActivity.ACTIVE),
                members[0],
            )
            live_row = pos_updates.get(first.position.source_row, {})
            if live_row.get("source") == "daily":
                reference = daily_today_perfs[idx]
            else:
                # Files of the previous version have no reference date, which stays "n. v.".
                reference = Performance(None, decode(date | None, live_row.get("reference_date")))
            updated_groups.append(
                ValuationGroup(members, amount_eur, weight_fraction)
            )
            today_perfs.append(
                replace(reference, percent=today)
            )
            today_reasons.append(today_reason if isinstance(today_reason, str) else None)
    except (TypeError, ValueError, KeyError, IndexError, InvalidOperation, OverflowError):
        return daily

    new_snapshot = replace(
        daily.snapshot,
        attempted_at=live_at,
        positions=tuple(updated_positions),
    )
    new_valuation = replace(
        daily.valuation,
        snapshot=new_snapshot,
        positions=tuple(updated_pos_vals),
        groups=tuple(updated_groups),
        total_eur=total_eur,
    )
    return replace(
        daily,
        snapshot=new_snapshot,
        valuation=new_valuation,
        course_performances={**daily.course_performances, "Heute": tuple(today_perfs)},
        period_reasons={**daily.period_reasons, "Heute": tuple(today_reasons)},
        last_attempt_at=live_at,
    )


def _overlay_watchlist(
    daily: WatchlistBundle, live_payload: object, live_at: datetime
) -> WatchlistBundle:
    """Apply live price and Today fields to a decoded ``WatchlistBundle``."""
    if not isinstance(live_payload, list):
        return daily
    try:
        updates = {
            item["source_row"]: item
            for item in live_payload
            if isinstance(item, dict) and type(item.get("source_row")) is int
        }
        entries: list[WatchlistEntry] = []
        for entry in daily.entries:
            row = updates.get(entry.item.source_row)
            if row is None or row.get("source") not in ("live", "cached_live"):
                entries.append(entry)
                continue
            source = row["source"]
            cached = source == "cached_live"
            today = decode(Decimal | None, row.get("today"))
            raw_reason = row.get("today_reason")
            reason = raw_reason if isinstance(raw_reason, str) and raw_reason.strip() else None
            if today is None:
                new_today = WatchlistPeriodValue(
                    "Heute",
                    None,
                    WatchlistOrigin.NONE,
                    reason or "quote_unavailable",
                )
            else:
                new_today = WatchlistPeriodValue(
                    "Heute",
                    today,
                    WatchlistOrigin.CACHED_PROVIDER if cached else WatchlistOrigin.PROVIDER,
                    reason,
                    decode(date | None, row.get("reference_date")),
                )
            price = decode(Decimal | None, row.get("price"))
            unit = decode(QuoteUnit | None, row.get("unit"))
            observed_at = decode(datetime | None, row.get("observed_at"))
            current_date = decode(date | None, row.get("current_date"))
            price_origin = entry.price_origin
            if price is not None and unit is not None:
                price_origin = (
                    WatchlistOrigin.CACHED_PROVIDER if cached else WatchlistOrigin.PROVIDER
                )
            entries.append(
                replace(
                    entry,
                    status=WatchlistEntryStatus.CACHED if cached else WatchlistEntryStatus.LIVE,
                    periods=(new_today, *entry.periods[1:]),
                    price=price if price is not None else entry.price,
                    price_unit=unit if unit is not None else entry.price_unit,
                    price_origin=price_origin,
                    current_date=current_date or entry.current_date,
                    retrieved_at=observed_at or entry.retrieved_at,
                    age_text=format_snapshot_age(observed_at, live_at) if cached and observed_at else None,
                )
            )
    except (TypeError, ValueError, KeyError, InvalidOperation, OverflowError):
        return daily
    return replace(daily, entries=tuple(entries), last_attempt_at=live_at)


def _overlay_markets(
    daily: MarketBundle, live_payload: object, live_at: datetime
) -> MarketBundle:
    """Apply live market quotes to a decoded ``MarketBundle``.

    The live file carries price and Today. Week, month and year compare a live price with the
    stored close at the start of the period, and their breadth follows.

    :param daily: Market result of the daily run.
    :param live_payload: Decoded JSON of the live markets file.
    :param live_at: Generation time of the live file.
    :return: Updated bundle, or ``daily`` if the payload is unusable.
    """
    if not isinstance(live_payload, dict):
        return daily
    try:
        groups: dict[str, MarketGroup] = {}
        for name, group in daily.groups.items():
            raw_group = live_payload.get(name)
            if not isinstance(raw_group, dict) or not isinstance(raw_group.get("entries"), list):
                groups[name] = group
                continue
            by_symbol = {
                item["symbol"]: item
                for item in raw_group["entries"]
                if isinstance(item, dict) and isinstance(item.get("symbol"), str)
            }
            new_entries = []
            for entry in group.entries:
                row = by_symbol.get(entry.quote.item.symbol)
                if row is None or row.get("source") not in ("live", "cached_live"):
                    new_entries.append(entry)
                    continue
                price = decode(Decimal | None, row.get("price"))
                current_date = decode(date | None, row.get("current_date"))
                today = decode(Decimal | None, row.get("today"))
                raw_reason = row.get("today_reason")
                reason = raw_reason if isinstance(raw_reason, str) and raw_reason.strip() else None
                percents = {**entry.quote.percents, "Heute": today}
                reasons = dict(entry.quote.reasons)
                if today is None:
                    reasons["Heute"] = reason or "quote_unavailable"
                else:
                    reasons.pop("Heute", None)
                starts = dict(entry.quote.starts)
                if price is not None:
                    closes = dict(entry.quote.closes)
                    for period in PERIODS[1:]:
                        start_close = closes.get(entry.quote.start(period))
                        if start_close:
                            percents[period] = price_change_percent(price, start_close)
                        else:
                            # Never keep last night's change beside a live price.
                            percents[period] = starts[period] = None
                            # Without a daily price the stored reason names that price, which now exists.
                            if entry.quote.price is None or period not in reasons:
                                reasons[period] = "missing_reference_close"
                quote = replace(
                    entry.quote,
                    percents=percents,
                    price=price if price is not None else entry.quote.price,
                    current_date=current_date or entry.quote.current_date,
                    starts=starts,
                    reasons=reasons,
                )
                status = "ok" if quote.price is not None else entry.status
                entry_reason = None if quote.price is not None else entry.reason
                new_entries.append(replace(
                    entry, quote=quote, status=status, reason=entry_reason,
                    year_curve=period_curve(quote, "Jahr") if price is not None else entry.year_curve,
                ))
            quotes = [entry.quote for entry in new_entries]
            breadth = dict(group.breadth)
            breadth.update({period: group_breadth(quotes, period) for period in PERIODS[1:]})
            if "breadth" in raw_group:
                breadth["Heute"] = decode(GroupBreadth, raw_group["breadth"])
            groups[name] = MarketGroup(tuple(new_entries), breadth)
    except (TypeError, ValueError, KeyError, InvalidOperation, OverflowError):
        return daily
    return replace(daily, fetched_at=live_at, groups=groups)


def trading_day_elapsed(start: datetime, end: datetime) -> timedelta:
    """Measure elapsed UTC time falling on German or US regular trading days.

    Weekends and shared market closures do not accrue staleness, so Monday
    morning after Friday's run stays well under one trading day while a 30-hour
    gap across mid-week trading days exceeds ``MAX_TRADING_AGE``.

    :param start: Timezone-aware snapshot generation timestamp.
    :param end: Timezone-aware current clock timestamp.
    :return: Elapsed duration occurring on ``GER``/``NYQ`` trading days.
    """
    start_utc = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)
    if end_utc <= start_utc:
        return timedelta(0)
    current = start_utc.astimezone(_BERLIN).date()
    last = end_utc.astimezone(_BERLIN).date()
    elapsed = timedelta(0)
    while current <= last:
        if is_trading_day(current):
            day_start = datetime.combine(current, time.min, _BERLIN).astimezone(UTC)
            day_end = datetime.combine(current + timedelta(days=1), time.min, _BERLIN).astimezone(UTC)
            overlap_start = max(start_utc, day_start)
            overlap_end = min(end_utc, day_end)
            if overlap_end > overlap_start:
                elapsed += overlap_end - overlap_start
        current += timedelta(days=1)
    return elapsed


def is_snapshot_stale(daily_at: datetime, now: datetime) -> bool:
    """Return whether a daily snapshot is older than one trading day."""
    wall_age = now.astimezone(UTC) - daily_at.astimezone(UTC)
    if wall_age < MAX_TRADING_AGE:
        return False
    # Any two-week span exceeds one trading day even across holiday clusters,
    # avoiding multi-decade calendar scans for epoch-dated empty snapshots.
    if wall_age >= timedelta(days=14):
        return True
    return trading_day_elapsed(daily_at, now) > MAX_TRADING_AGE


def format_source_time(area: str, source_time: SourceTime | None, now: datetime) -> str:
    """Format one area's source timestamp coverage into concise German status text.

    :param area: Canonical area name from ``SOURCE_TIME_AREAS``.
    :param source_time: Parsed coverage entry, or ``None`` if absent.
    :param now: Reference timezone-aware clock timestamp.
    :return: German status line describing the area's data age.
    """
    label = AREA_LABELS.get(area, area)
    if source_time is None:
        return f"{label}: nicht enthalten"
    if source_time.oldest_at is None or source_time.newest_at is None:
        if source_time.as_of is not None:
            return f"{label}: Datum {source_time.as_of:%d.%m.%Y}, Zeitstempel unbekannt"
        return f"{label}: Datenalter unbekannt"
    old_stamp = _format_timestamp(source_time.oldest_at.astimezone(UTC))
    old_age = format_snapshot_age(source_time.oldest_at, now)
    partial = (
        f"{source_time.known_count}/{source_time.total_count} mit Zeitstempel"
        if source_time.known_count < source_time.total_count
        else None
    )
    if source_time.oldest_at == source_time.newest_at:
        detail = f"{old_age}, {partial}" if partial is not None else old_age
        return f"{label}: {old_stamp} ({detail})"
    new_stamp = _format_timestamp(source_time.newest_at.astimezone(UTC))
    coverage = partial or f"{source_time.known_count}/{source_time.total_count}"
    return f"{label}: {old_stamp} – {new_stamp} ({coverage}, älteste {old_age})"


def format_area_status_lines(
    daily_manifest: SnapshotManifest,
    live_manifest: SnapshotManifest | None,
    now: datetime,
) -> tuple[str, ...]:
    """Build per-area German data-age lines for manifests carrying ``source_times``.

    :param daily_manifest: Validated daily snapshot manifest.
    :param live_manifest: Newer active live manifest, or ``None``.
    :param now: Reference timezone-aware clock timestamp.
    :return: Ordered tuple of status lines, empty for legacy manifests without ``source_times``.
    """
    if not daily_manifest.has_source_times:
        return ()
    lines: list[str] = []
    if live_manifest is not None and live_manifest.generated_at > daily_manifest.generated_at:
        live_stamp = _format_timestamp(live_manifest.generated_at.astimezone(UTC))
        lines.append(f"Live-Kurse: {live_stamp} ({format_snapshot_age(live_manifest.generated_at, now)})")
    for area in SOURCE_TIME_AREAS:
        lines.append(format_source_time(area, daily_manifest.source_times.get(area), now))
    depot_time = daily_manifest.source_times.get("depot")
    depot_at = depot_time.oldest_at if depot_time is not None else None
    if depot_at is None or daily_manifest.generated_at != depot_at:
        gen_stamp = _format_timestamp(daily_manifest.generated_at.astimezone(UTC))
        lines.append(f"Manifest erzeugt: {gen_stamp}")
    return tuple(lines)


def build_banner(
    daily_manifest: SnapshotManifest,
    live_manifest: SnapshotManifest | None,
    runs: tuple[RunStatus, ...],
    now: datetime,
    *,
    demo: bool = False,
) -> SnapshotBanner:
    """Compose the status banner shown above the dashboard tabs.

    Modern manifests carrying ``source_times`` measure staleness against the Depot's
    actual source/write timestamp rather than ``generated_at``, so a partial company
    refresh or live overlay cannot clear an old Depot warning. Legacy manifests
    without ``source_times`` fall back to ``generated_at``.

    :param daily_manifest: Validated daily snapshot manifest.
    :param live_manifest: Newer live manifest if present, else ``None``.
    :param runs: Stored run history from the core database.
    :param now: Reference aware clock timestamp.
    :param demo: True suppresses staleness/run-failure warnings for synthetic data.
    :return: Prepared ``SnapshotBanner`` with German text.
    """
    generated_at = daily_manifest.generated_at
    live_at = (
        live_manifest.generated_at
        if live_manifest is not None and live_manifest.generated_at > generated_at
        else None
    )
    has_source_times = daily_manifest.has_source_times
    depot_time = daily_manifest.source_times.get("depot") if has_source_times else None
    if has_source_times:
        daily_at = depot_time.oldest_at if depot_time is not None else None
        depot_age_unknown = daily_at is None
        source_time_fallback = False
    else:
        daily_at = generated_at
        depot_age_unknown = False
        source_time_fallback = True
    effective_at = live_at or daily_at
    stamp = (
        _format_timestamp(effective_at.astimezone(UTC))
        if effective_at is not None
        else "unbekannt"
    )
    version = (daily_manifest.digest, live_manifest.digest if live_at is not None else None)
    area_lines = format_area_status_lines(daily_manifest, live_manifest if live_at is not None else None, now)
    if demo:
        demo_effective = live_at or generated_at
        demo_stamp = _format_timestamp(demo_effective.astimezone(UTC))
        return SnapshotBanner(
            available=True,
            schema_mismatch=False,
            effective_at=demo_effective,
            daily_at=daily_at,
            live_at=live_at,
            stale=False,
            failed_run=None,
            reason=None,
            message=f"Datenstand: {demo_stamp} (synthetisch)",
            version=version,
            generated_at=generated_at,
            depot_age_unknown=False,
            source_time_fallback=source_time_fallback,
            area_lines=area_lines,
        )

    stale = depot_age_unknown or (daily_at is not None and is_snapshot_stale(daily_at, now))
    failed_run = _select_failed_run(runs)
    reasons: list[str] = []
    if failed_run is not None:
        label = _RUN_LABELS.get(failed_run.kind, "Lauf")
        detail = f"Letzter {label} fehlgeschlagen"
        if failed_run.error:
            detail += f" ({failed_run.error})"
        reasons.append(detail)
    if depot_age_unknown:
        if depot_time is not None and depot_time.as_of is not None:
            reasons.append(
                f"Depot-Datenalter unbekannt (Datum {depot_time.as_of:%d.%m.%Y}, keine Uhrzeit)"
            )
        else:
            reasons.append("Depot-Datenalter unbekannt")
    elif stale and daily_at is not None:
        depot_stamp = _format_timestamp(daily_at.astimezone(UTC))
        if live_at is not None:
            base = "Depot-Stand" if has_source_times else "Tagesstand"
            reasons.append(
                f"{base} vom {depot_stamp} ({format_snapshot_age(daily_at, now)}) ist älter als ein Handelstag"
            )
        elif has_source_times:
            reasons.append(f"Depot-Stand vom {depot_stamp} ist älter als ein Handelstag")
        else:
            reasons.append("Daten sind älter als ein Handelstag")

    reason = " · ".join(reasons) if reasons else None
    if reason is not None:
        if effective_at is not None:
            message = f"Datenstand: {stamp} · Alter: {format_snapshot_age(effective_at, now)} · Grund: {reason}"
        else:
            message = f"Datenstand: {stamp} · Grund: {reason}"
    else:
        message = f"Datenstand: {stamp}"
    return SnapshotBanner(
        available=True,
        schema_mismatch=False,
        effective_at=effective_at,
        daily_at=daily_at,
        live_at=live_at,
        stale=stale,
        failed_run=failed_run,
        reason=reason,
        message=message,
        version=version,
        generated_at=generated_at,
        depot_age_unknown=depot_age_unknown,
        source_time_fallback=source_time_fallback,
        area_lines=area_lines,
    )


def validate_r2_settings(settings: object) -> _R2Settings:
    """Validate Streamlit's ``[r2]`` secret mapping without echoing secret values.

    :param settings: Raw ``st.secrets.get("r2")`` mapping.
    :return: Validated ``_R2Settings``.
    """
    if not isinstance(settings, Mapping):
        raise ConfigurationError("Produktivkonfiguration fehlt: r2.")
    values: dict[str, str] = {}
    for field_name in _R2_REQUIRED_FIELDS:
        raw = settings.get(field_name)
        if not isinstance(raw, str):
            raise ConfigurationError(f"Produktivkonfiguration fehlt: r2.{field_name}.")
        cleaned = raw.strip()
        if not cleaned or cleaned.startswith("<") or cleaned == "CHANGE_ME":
            raise ConfigurationError(f"Produktivkonfiguration fehlt: r2.{field_name}.")
        values[field_name] = cleaned
    try:
        parsed = urlsplit(values["endpoint"])
    except ValueError:
        raise ConfigurationError("HTTPS-Endpunkt erforderlich: r2.endpoint.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigurationError("HTTPS-Endpunkt erforderlich: r2.endpoint.")
    return _R2Settings(**values)


class SnapshotSource:
    """Read-only accessor for one snapshot backend (``r2``, ``dir``, or ``demo``)."""

    def __init__(
        self,
        name: str,
        read_daily: Callable[[str], bytes | None],
        read_live: Callable[[str], bytes | None],
        *,
        manifest_ttl_seconds: float = MANIFEST_TTL_SECONDS,
        max_entries: int = DEFAULT_OBJECT_CACHE_SIZE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Configure the daily and live readers and their independent cache entries."""
        self.name = name
        self._read_daily = read_daily
        self._read_live = read_live
        self._manifest_ttl = manifest_ttl_seconds
        self._clock = clock
        self._manifest_cache = _ManifestCache()
        self._object_cache = _ObjectCache(max_entries=max_entries)

    @classmethod
    def from_dir(
        cls,
        directory: str | Path,
        *,
        manifest_ttl_seconds: float = MANIFEST_TTL_SECONDS,
        max_entries: int = LOCAL_OBJECT_CACHE_SIZE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> "SnapshotSource":
        """Create a source reading a local snapshot directory (``PORTFOLIO_SNAPSHOT_DIR``)."""
        root = Path(directory).expanduser().resolve()
        live_root = root / "live"

        def read_live(relative_name: str) -> bytes | None:
            """Read from a live directory under the same snapshot root."""
            if live_root.is_symlink():
                return None
            return _read_local_object(live_root, relative_name)

        return cls(
            "dir",
            lambda relative_name: _read_local_object(root, relative_name),
            read_live,
            manifest_ttl_seconds=manifest_ttl_seconds,
            max_entries=max_entries,
            clock=clock,
        )

    @classmethod
    def from_demo(
        cls,
        *,
        manifest_ttl_seconds: float = MANIFEST_TTL_SECONDS,
        max_entries: int = LOCAL_OBJECT_CACHE_SIZE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> "SnapshotSource":
        """Create a source reading the bundled synthetic ``demo_snapshot/`` directory."""
        source = cls.from_dir(
            DEMO_SNAPSHOT_DIR,
            manifest_ttl_seconds=manifest_ttl_seconds,
            max_entries=max_entries,
            clock=clock,
        )
        source.name = "demo"
        return source

    @classmethod
    def from_r2(
        cls,
        client: Any,
        bucket: str,
        *,
        manifest_ttl_seconds: float = MANIFEST_TTL_SECONDS,
        max_entries: int = DEFAULT_OBJECT_CACHE_SIZE,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> "SnapshotSource":
        """Create a read-only source backed by an S3-compatible Cloudflare R2 client."""
        return cls(
            "r2",
            lambda name: _read_r2_object(client, bucket, f"data/{name}"),
            lambda name: _read_r2_object(client, bucket, f"data/live/{name}"),
            manifest_ttl_seconds=manifest_ttl_seconds,
            max_entries=max_entries,
            clock=clock,
        )

    def read_manifest(self, *, refresh: bool = False) -> SnapshotManifest:
        """Read, cache (60 s) and validate the daily ``manifest.json``."""
        now = self._clock()
        raw = self._manifest_cache.get(
            "daily",
            lambda: self._read_daily("manifest.json"),
            now=now,
            ttl_seconds=self._manifest_ttl,
            refresh=refresh,
        )
        if raw is None:
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE)
        return _parse_manifest(raw, live=False)

    def read_live_manifest(self, *, refresh: bool = False) -> SnapshotManifest | None:
        """Read, cache (60 s) and validate ``live/manifest.json`` when present and usable."""
        try:
            raw = self._manifest_cache.get(
                "live",
                lambda: self._read_live("manifest.json"),
                now=self._clock(),
                ttl_seconds=self._manifest_ttl,
                refresh=refresh,
            )
            return _parse_manifest(raw, live=True) if raw is not None else None
        except SnapshotError:
            return None

    def read_run_status(self) -> tuple[RunStatus, ...]:
        """Read the run status files of the local mirror, uncached; the backend never puts them in R2."""
        if self.name != "dir":
            return ()
        files = ((kind, self._read_daily(RUN_STATUS_FILE.format(kind))) for kind in _RUN_LABELS)
        return tuple(run for kind, raw in files if (run := _parse_run_status(raw, kind)) is not None)

    def read_object(self, entry: Mapping[str, object], *, live: bool = False) -> bytes:
        """Fetch and verify a content-hashed object, caching its bytes by object name."""
        object_name = str(entry["object"])
        path = f"live/{object_name}" if live else object_name
        cache_key = path, entry["sha256"], entry.get("size")
        reader = self._read_live if live else self._read_daily

        def load() -> bytes:
            """Read and verify bytes before making them reusable."""
            data = reader(object_name)
            if data is None:
                raise _SnapshotObjectMissing(SNAPSHOT_UNAVAILABLE_MESSAGE)
            return _verify_object(data, entry)

        return self._object_cache.get(cache_key, load)

    def read_live_json(self, manifest: SnapshotManifest, area: str) -> object | None:
        """Read and JSON-decode one optional live area file, returning ``None`` on error."""
        entry = manifest.files.get(area)
        if entry is None:
            return None
        try:
            raw = _decompress_gzip(self.read_object(entry, live=True))
            return json.loads(raw.decode("utf-8"))
        except (SnapshotError, ValueError, RecursionError):
            return None


@lru_cache(maxsize=4)
def shared_dir_source(directory: str | Path) -> SnapshotSource:
    """Return a shared ``SnapshotSource`` for one directory path."""
    return SnapshotSource.from_dir(directory)


@lru_cache(maxsize=1)
def shared_demo_source() -> SnapshotSource:
    """Return the shared ``SnapshotSource`` for the bundled ``demo_snapshot/``."""
    return SnapshotSource.from_demo()


def build_r2_source(settings: object) -> SnapshotSource:
    """Validate ``[r2]`` secrets and return a shared read-only R2 ``SnapshotSource``."""
    return _r2_source(validate_r2_settings(settings))


def _build_s3_client(config: _R2Settings) -> Any:
    """Create a boto3 S3 client configured for Cloudflare R2."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=config.endpoint,
        region_name="auto",
        aws_access_key_id=config.access_key_id,
        aws_secret_access_key=config.secret_access_key,
        config=Config(request_checksum_calculation="when_required"),
    )


@lru_cache(maxsize=4)
def _r2_source(config: _R2Settings) -> SnapshotSource:
    """Reuse the read-only client and caches for one R2 configuration."""
    try:
        client = _build_s3_client(config)
    except (BotoCoreError, ValueError):
        raise ConfigurationError("Produktivkonfiguration ungültig: r2.") from None
    return SnapshotSource.from_r2(client, config.bucket)


class SnapshotWatchlistLoader:
    """Watchlist loader facade backed by a ``SnapshotCoordinator``."""

    def __init__(self, coordinator: "SnapshotCoordinator") -> None:
        """Use the same snapshot state as the Depot."""
        self._coordinator = coordinator

    def load(self, *, refresh: bool = False) -> WatchlistBundle:
        """Return the decoded Watchlist bundle (with newer live overlay when available)."""
        return self._coordinator.watchlist_bundle(refresh=refresh)

    def read_selection(self) -> WatchlistSnapshot:
        """Return the stored Watchlist snapshot for the exploration catalog."""
        return self.load().snapshot


class SnapshotMarketsLoader:
    """Märkte loader facade serving precomputed quotes, indices, events and sessions."""

    def __init__(self, coordinator: "SnapshotCoordinator") -> None:
        """Use the same snapshot state as the other areas."""
        self._coordinator = coordinator

    def load_quotes(self, group: str) -> tuple[datetime, tuple[MarketQuote, ...]]:
        """Return stored timestamp and quotes for one market group."""
        bundle = self._coordinator.markets_bundle()
        if bundle is None:
            return datetime.now(UTC), ()
        market_group = bundle.groups.get(group)
        if market_group is None:
            return bundle.fetched_at, ()
        return bundle.fetched_at, tuple(entry.quote for entry in market_group.entries)

    def load_index(self, name: str) -> IndexBundle | None:
        """Return the stored ``IndexBundle`` for ``name``, or ``None`` if absent."""
        bundle = self._coordinator.markets_bundle()
        if bundle is None:
            return None
        market_index = bundle.indices.get(name)
        return market_index.bundle if market_index is not None else None

    def load_breadth(self, group: str, period: str) -> Breadth | None:
        """Return the prepared counts and resolve stored symbols to displayed quotes."""
        bundle = self._coordinator.markets_bundle()
        market_group = bundle.groups.get(group) if bundle is not None else None
        summary = market_group.breadth.get(period) if market_group is not None else None
        if summary is None:
            return None
        quotes = {entry.quote.item.symbol: entry.quote for entry in market_group.entries}
        return Breadth(
            summary.up, summary.down, summary.quoted, summary.total,
            quotes.get(summary.best), quotes.get(summary.worst),
        )

    def load_events(self, day: date) -> tuple[tuple[EconomicEvent, ...], bool]:
        """Return the stored economic calendar events and Yahoo availability flag."""
        _ = day
        bundle = self._coordinator.markets_bundle()
        if bundle is None:
            return (), False
        return bundle.events, bundle.yahoo_events_available

    def sessions(self) -> tuple[VenueSessions, ...]:
        """Return stored exchange session schedules for the market clock."""
        bundle = self._coordinator.markets_bundle()
        return bundle.sessions if bundle is not None else ()


@dataclass(frozen=True, slots=True)
class _LoadedSnapshot:
    """Decoded snapshot state cached until the manifest or live-manifest digest changes."""

    version: tuple[str | None, ...]
    daily_manifest: SnapshotManifest
    live_manifest: SnapshotManifest | None
    runs: tuple[RunStatus, ...]
    depot: DashboardBundle
    daily_depot: DashboardBundle
    listings: tuple[VerifiedListing, ...]
    watchlist: WatchlistBundle | None
    markets: MarketBundle | None
    retry_live_at: datetime | None
    companies: tuple[store.Company, ...]
    results: dict[tuple[str, str, str], str]
    valuation_at: datetime | None


class SnapshotCoordinator:
    """Serve dashboard views from a pinned version of a ``SnapshotSource``."""

    def __init__(
        self,
        source: SnapshotSource,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        demo: bool = False,
    ) -> None:
        """Keep decoded state for this source and reference clock."""
        self._source = source
        self._clock = clock
        self._demo = demo
        self._cached: _LoadedSnapshot | None = None
        # The decoded daily core by its metadata: a newer live file changes only the values laid over it.
        self._core: tuple[tuple[object, object, object] | None, tuple] = (None, ())
        self._pinned: _LoadedSnapshot | None = None
        # Last decoded performance with the stored text it came from.
        self._performance: tuple[str | None, DepotPerformance | None] = (None, None)
        self._analysis: OrderedDict[tuple[object, object, object], dict[str, str]] = OrderedDict()

    def _load_state(self, *, refresh: bool = False) -> _LoadedSnapshot:
        """Read manifests, reuse decoded state if unchanged, and apply newer live data."""
        if self._pinned is not None:
            return self._pinned
        daily_manifest = self._source.read_manifest(refresh=refresh)
        live_manifest = self._source.read_live_manifest(refresh=refresh)
        live_active = (
            live_manifest is not None
            and live_manifest.generated_at > daily_manifest.generated_at
            # Live rows carry only row numbers, which another core can assign to other listings.
            and live_manifest.core_sha256 == daily_manifest.files["core"]["sha256"]
        )
        effective_live = live_manifest if live_active else None
        version = (
            daily_manifest.digest,
            effective_live.digest if effective_live is not None else None,
        )
        cached = self._cached
        now = self._clock()
        if (
            not refresh and cached is not None and cached.version[:2] == version
            and (cached.retry_live_at is None or now < cached.retry_live_at)
        ):
            return cached
        core = daily_manifest.files["core"]
        core_key = core["object"], core["sha256"], core.get("size")
        if self._core[0] != core_key:
            self._core = core_key, _decode_core(self._source.read_object(core))
        depot, listings, watchlist, markets, runs, companies, results, valuation_at = self._core[1]
        daily_depot = depot
        retry_live_at = None
        if effective_live is not None:
            live_at = effective_live.generated_at
            live_depot = _overlay_depot(depot, self._source.read_live_json(effective_live, "depot"), live_at)
            live_watchlist = watchlist if watchlist is None else _overlay_watchlist(
                watchlist, self._source.read_live_json(effective_live, "watchlist"), live_at
            )
            live_markets = markets if markets is None else _overlay_markets(
                markets, self._source.read_live_json(effective_live, "markets"), live_at
            )
            applied = tuple(
                area
                for area, before, after in (
                    ("depot", depot, live_depot),
                    ("watchlist", watchlist, live_watchlist),
                    ("markets", markets, live_markets),
                )
                if after is not before
            )
            if any(
                area in effective_live.files and before is not None and area not in applied
                for area, before in (("depot", depot), ("watchlist", watchlist), ("markets", markets))
            ):
                retry_live_at = now + timedelta(seconds=MANIFEST_TTL_SECONDS)
            version = (*version, *applied)
            if not applied:
                effective_live = None
            depot, watchlist, markets = live_depot, live_watchlist, live_markets
        self._cached = _LoadedSnapshot(
            version, daily_manifest, effective_live, runs, depot, daily_depot, listings, watchlist, markets,
            retry_live_at, companies, results, valuation_at,
        )
        return self._cached

    def status(self, *, refresh: bool = False, pin: bool = False) -> SnapshotBanner:
        """Return the banner and optionally hold that version until the next status call."""
        self._pinned = None
        try:
            state = self._load_state(refresh=refresh)
        except SnapshotSchemaError:
            return SnapshotBanner(
                available=False,
                schema_mismatch=True,
                effective_at=None,
                daily_at=None,
                live_at=None,
                stale=False,
                failed_run=None,
                reason=SCHEMA_MISMATCH_MESSAGE,
                message=SCHEMA_MISMATCH_MESSAGE,
                version=(None, None),
            )
        except SnapshotError as exc:
            message = str(exc) or SNAPSHOT_UNAVAILABLE_MESSAGE
            return SnapshotBanner(
                available=False,
                schema_mismatch=False,
                effective_at=None,
                daily_at=None,
                live_at=None,
                stale=False,
                failed_run=None,
                reason=message,
                message=message,
                version=(None, None),
            )
        # Read at every call: a run that published nothing leaves both manifests unchanged (#289).
        newest = max((run.finished_at or run.started_at for run in state.runs), default=None)
        newer = tuple(
            run for run in self._source.read_run_status() if newest is None or run.finished_at > newest
        )
        state = replace(state, runs=state.runs + newer)
        if pin:
            self._pinned = state
        banner = build_banner(
            state.daily_manifest, state.live_manifest, state.runs, self._clock(), demo=self._demo,
        )
        return replace(banner, version=state.version)

    def load(self, *, refresh: bool = False, daily: bool = False) -> DashboardBundle:
        """Return the daily bundle or its version with newer live Today values applied."""
        state = self._load_state(refresh=refresh)
        return state.daily_depot if daily else state.depot

    @property
    def listings(self) -> tuple[VerifiedListing, ...]:
        """Return the verified listing registry stored with the current core snapshot."""
        return self._load_state().listings

    @property
    def companies(self) -> tuple[store.Company, ...]:
        """Return the company registry stored in the core file."""
        return self._load_state().companies

    @property
    def last_run_at(self) -> datetime:
        """Return the latest recorded run time or the manifest's publication timestamp."""
        state = self._load_state()
        return max(
            (run.finished_at or run.started_at for run in state.runs),
            default=state.daily_manifest.generated_at,
        )

    @property
    def last_run(self) -> RunStatus | None:
        """Return the latest recorded run, ordered like ``last_run_at``, or ``None``."""
        return max(self._load_state().runs, key=lambda run: run.finished_at or run.started_at, default=None)

    @property
    def daily_at(self) -> datetime:
        """Return the data stand of the core file, independent of live prices."""
        return self._load_state().daily_manifest.generated_at

    @property
    def snapshot_schema(self) -> int:
        """Return the ``snapshot_schema`` of the daily manifest in use."""
        return self._load_state().daily_manifest.snapshot_schema

    @property
    def valuation_at(self) -> datetime | None:
        """Return the time when the published valuation overview was calculated."""
        return self._load_state().valuation_at

    @property
    def source_times(self) -> Mapping[str, SourceTime]:
        """Return per-area source timestamp coverage from the active daily manifest."""
        return self._load_state().daily_manifest.source_times

    def source_time(self, area: str) -> SourceTime | None:
        """Return the source timestamp coverage for one area, or ``None`` if absent."""
        return self._load_state().daily_manifest.source_times.get(area)

    def analysis_source_time(self, key: str) -> SourceTime | None:
        """Return one company's source timestamp coverage from the manifest without loading its object."""
        return self._load_state().daily_manifest.analysis_source_times.get(key)

    def analysis_results(self, key: str) -> Mapping[str, str]:
        """Load a company's stored variants once per content-hashed object name."""
        entry = self._load_state().daily_manifest.files.get(f"analysis/{key}")
        if entry is None:
            return {}
        cache_key = entry["object"], entry["sha256"], entry.get("size")
        if cache_key not in self._analysis:
            try:
                with closing(_open_snapshot_db(self._source.read_object(entry))) as conn:
                    self._analysis[cache_key] = {
                        variant: decode(str, json.loads(raw))
                        for variant, raw in conn.execute(
                            "SELECT name, payload FROM results WHERE scope = 'analysis' AND key = ?",
                            (key,),
                        )
                    }
            except _SnapshotObjectMissing:
                return {}
            except (sqlite3.Error, TypeError, ValueError, RecursionError):
                raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None
            if len(self._analysis) > ANALYSIS_CACHE_SIZE:
                self._analysis.popitem(last=False)
        self._analysis.move_to_end(cache_key)
        return self._analysis[cache_key]

    def analysis_header(self, key: str) -> tuple[KeyFiguresData | None, SignalCardData | None]:
        """Read stored KPI tiles and the signal card from the core file."""
        results = self._load_state().results
        figures = _decode_payload(KeyFiguresData, results.get(("analysis", key, "key_figures")))
        raw_card = _decode_payload(str, results.get(("analysis", key, "signal_card")))
        try:
            return figures, None if raw_card is None else SignalCardData.from_json(raw_card)
        except (TypeError, ValueError, KeyError, RecursionError):
            raise SnapshotError(SNAPSHOT_UNAVAILABLE_MESSAGE) from None

    def depot_performance(self) -> DepotPerformance | None:
        """Read the stored performance; None if the snapshot has none yet."""
        raw = self._load_state().results.get(("depot", "", "performance"))
        # Decoding takes a few tenths of a second on the Pi and Bestand asks on every load.
        if raw is not self._performance[0]:
            self._performance = raw, _decode_payload(DepotPerformance, raw)
        return self._performance[1]

    def depot_risk(self) -> DepotRisk | None:
        """Read the stored risk figures; None if the snapshot has none yet."""
        return _decode_payload(DepotRisk, self._load_state().results.get(("depot", "", "risk")))

    def watchlist_held(self) -> tuple[str, ...] | None:
        """Read the ISINs and Yahoo symbols of the held securities; None if not stored yet."""
        return _decode_payload(
            tuple[str, ...], self._load_state().results.get(("watchlist", "", "held")))

    def watchlist_correlations(self) -> dict[str, tuple[Figure, ...]] | None:
        """Read the correlations per Yahoo symbol; None if not stored yet."""
        return _decode_payload(
            dict[str, tuple[Figure, ...]],
            self._load_state().results.get(("watchlist", "", "correlation")))

    def valuation_overview(self) -> ValuationOverview | None:
        """Read stored rows, KPIs and matrix from the core file."""
        return _decode_payload(
            ValuationOverview, self._load_state().results.get(("valuation", "", "overview")),
        )

    def valuation_detail(self, key: str) -> ValuationDetail | None:
        """Read stored detail for one security from the core file."""
        return _decode_payload(
            ValuationDetail, self._load_state().results.get(("valuation", key, "detail")),
        )

    def watchlist_bundle(self, *, refresh: bool = False) -> WatchlistBundle:
        """Return the decoded ``WatchlistBundle``, or an unavailable bundle if absent."""
        bundle = self._load_state(refresh=refresh).watchlist
        if bundle is not None:
            return bundle
        now = self._clock()
        return WatchlistBundle(
            available=False,
            snapshot=WatchlistSnapshot(
                now,
                SnapshotStatus.FAILED,
                (),
                warnings=(DataWarning("watchlist_missing", "Watchlist fehlt im Snapshot."),),
            ),
            entries=(),
            last_attempt_at=now,
            status_message="Daten nicht verfügbar: Watchlist fehlt im Snapshot.",
        )

    def watchlist_loader(self) -> SnapshotWatchlistLoader:
        """Return a Watchlist loader facade reusing this coordinator."""
        return SnapshotWatchlistLoader(self)

    def markets_bundle(self, *, refresh: bool = False) -> MarketBundle | None:
        """Return the decoded ``MarketBundle`` (with live overlay when newer)."""
        return self._load_state(refresh=refresh).markets

    def markets_loader(self) -> SnapshotMarketsLoader:
        """Return a Märkte loader facade reusing this coordinator."""
        return SnapshotMarketsLoader(self)

    def read_selection(self) -> tuple[PortfolioSnapshot, Mapping[int, VerifiedListing]]:
        """Expose Depot positions and verified listings for the exploration catalog."""
        state = self._load_state()
        _validate_registry(state.listings)
        by_key = {
            (listing.instrument.instrument_id, listing.instrument.trading_venue): listing
            for listing in state.listings
        }
        mappings = {}
        for position in state.depot.snapshot.positions:
            instrument = position.instrument
            candidate = by_key.get((instrument.instrument_id, instrument.trading_venue))
            listing = resolve_listing(instrument, (candidate,)) if candidate is not None else None
            if listing is not None and listing.instrument.provider_mapping is not None:
                mappings[position.source_row] = listing
        return state.depot.snapshot, mappings
