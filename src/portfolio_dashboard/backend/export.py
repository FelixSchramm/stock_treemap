"""Export a master DB snapshot into content-hashed SQLite files and a manifest."""

import gzip
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version
from itertools import chain
from pathlib import Path
from zoneinfo import ZoneInfo

from . import store
from .lock import backend_lock

SNAPSHOT_SCHEMA = 5
SNAPSHOT_DAYS = 400
LAST_RUNS_LIMIT = 50
_WAIT_SECONDS = 600
# One file per run kind in the local mirror, so a successful live run does not hide a failed daily run.
RUN_STATUS_FILE = "run-{}.json"
_LOG = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
DEMO_SNAPSHOT_DIR = Path(__file__).resolve().parent.parent / "demo_snapshot"

_CORE_SCOPES = ("depot", "watchlist", "valuation", "markets")
_CORE_ANALYSIS_NAMES = ("signal_card", "key_figures")
SOURCE_TIME_AREAS = ("depot", "watchlist", "markets", "fundamentals", "analysis")

_COMPANIES_DDL = """CREATE TABLE companies (
    key TEXT NOT NULL PRIMARY KEY, yahoo_symbol TEXT, isin TEXT, name TEXT NOT NULL,
    kind TEXT NOT NULL, currency TEXT, exchange TEXT, sources TEXT NOT NULL,
    scale TEXT, equity_form TEXT)"""
_RESULTS_DDL = """CREATE TABLE results (
    scope TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, as_of TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY(scope, key, name))"""
_SNAPSHOTS_DDL = """CREATE TABLE snapshots (
    day TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, written_at TEXT NOT NULL,
    PRIMARY KEY(day, kind))"""
_RUNS_DDL = """CREATE TABLE runs (
    id TEXT NOT NULL PRIMARY KEY, kind TEXT NOT NULL, started_at TEXT NOT NULL,
    finished_at TEXT, status TEXT NOT NULL CHECK(status IN ('running','ok','partial','failed')),
    code_version TEXT NOT NULL, error TEXT)"""


def _safe_key(key: str, symbol: str) -> str:
    """Validate that a stored company key is safe to embed in an object path.

    :param key: Company key from the master database.
    :param symbol: Verified Yahoo symbol recorded with the key.
    :return: The validated key.
    """
    from .analysis_store import company_key

    if not key or key in (".", "..") or company_key(symbol) != key:
        raise ValueError("Invalid company key for snapshot export")
    return key


def _compress_db(build: Callable[[sqlite3.Connection], None]) -> bytes:
    """Build an in-memory SQLite database and return deterministic gzip bytes.

    :param build: Callback that creates tables and inserts ordered rows.
    :return: Gzip-compressed SQLite database bytes with mtime zeroed.
    """
    with closing(sqlite3.connect(":memory:")) as conn:
        build(conn)
        conn.execute(f"PRAGMA user_version={SNAPSHOT_SCHEMA}")
        conn.commit()
        raw = conn.serialize()
    return gzip.compress(raw, mtime=0)


def _write_atomic(path: Path, data: bytes) -> None:
    """Atomically write bytes via a sibling temporary file, fsync and rename.

    :param path: Destination file path.
    :param data: Exact bytes to persist.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp_name)
        raise


def write_run_status(run: store.Run) -> None:
    """Store how ``run`` ended in the local mirror, also when nothing could be published (#289).

    Without ``DEPOT_SNAPSHOT_DIR`` there is no mirror and nothing is written. A failed write is
    only logged, because it must not change the result of the run.

    :param run: Finished run; ``error`` is one of the backend's fixed German texts.
    """
    mirror = os.environ.get("DEPOT_SNAPSHOT_DIR", "").strip()
    if not mirror:
        return
    try:
        data = json.dumps({
            "kind": run.kind, "status": run.status, "started_at": run.started_at.isoformat(),
            "finished_at": run.finished_at.isoformat(), "reason": run.error,
        }).encode()
        _write_atomic(Path(mirror).expanduser().resolve() / RUN_STATUS_FILE.format(run.kind), data)
    except (OSError, RuntimeError, ValueError):
        _LOG.warning("Laufstatus konnte nicht geschrieben werden.")


def _write_object(
    directory: Path, prefix: str, data: bytes, as_of: str | None, source_path: Path | None,
    *, suffix: str = ".sqlite.gz",
) -> dict[str, object]:
    """Write a content-addressed object and return its manifest metadata.

    :param directory: Snapshot directory.
    :param prefix: Relative object path before the hash and extension.
    :param data: Final serialized bytes.
    :param as_of: Latest ISO date covered by the object, or None if empty.
    :param source_path: Master database path, if backed by a file.
    :param suffix: File extension for the compressed object.
    :return: Manifest entry mapping.
    """
    digest = hashlib.sha256(data).hexdigest()
    object_name = f"{prefix}-{digest[:12]}{suffix}"
    path = directory / object_name
    if path.parent.resolve() / path.name == source_path:
        raise ValueError("Snapshot export would overwrite the master database")
    _write_atomic(path, data)
    return {"object": object_name, "sha256": digest, "size": len(data), "as_of": as_of}


def _export_core(db: sqlite3.Connection) -> tuple[bytes, str | None, datetime]:
    """Serialize the core snapshot database from the master DB.

    :param db: Open master SQLite connection.
    :return: Compressed bytes, latest data date and latest stored run or write time.
    """
    companies = db.execute(
        "SELECT key, yahoo_symbol, isin, name, kind, currency, exchange, sources, scale, equity_form "
        "FROM companies ORDER BY key"
    ).fetchall()
    scope_marks = ",".join("?" for _ in _CORE_SCOPES)
    name_marks = ",".join("?" for _ in _CORE_ANALYSIS_NAMES)
    results = db.execute(
        "SELECT scope, key, name, as_of, payload FROM results "
        f"WHERE scope IN ({scope_marks}) OR (scope = 'analysis' AND name IN ({name_marks})) "
        "ORDER BY scope, key, name",
        (*_CORE_SCOPES, *_CORE_ANALYSIS_NAMES),
    ).fetchall()

    max_snapshot_day = db.execute("SELECT MAX(day) FROM snapshots").fetchone()[0]
    if max_snapshot_day is not None:
        cutoff = (date.fromisoformat(max_snapshot_day) - timedelta(days=SNAPSHOT_DAYS - 1)).isoformat()
        snapshots = db.execute(
            # Readers need only the time of a day. Its payload stays in the master database: every
            # request, live run and export unpacks the whole core, which would grow each day.
            "SELECT day, kind, 'null', written_at FROM snapshots "
            "WHERE day >= ? ORDER BY day, kind",
            (cutoff,),
        ).fetchall()
    else:
        snapshots = []

    runs = db.execute(
        "SELECT id, kind, started_at, finished_at, status, code_version, error FROM runs "
        "WHERE id IN (SELECT id FROM runs ORDER BY started_at DESC, id DESC LIMIT ?) "
        "OR id IN ("
        "    SELECT id FROM ("
        "        SELECT id, ROW_NUMBER() OVER (PARTITION BY kind ORDER BY started_at DESC, id DESC) AS rn "
        "        FROM runs"
        "    ) WHERE rn = 1"
        ") "
        "ORDER BY started_at DESC, id DESC",
        (LAST_RUNS_LIMIT,),
    ).fetchall()

    def build(conn: sqlite3.Connection) -> None:
        """Insert the selected core rows in a deterministic order."""
        for ddl in (_COMPANIES_DDL, _RESULTS_DDL, _SNAPSHOTS_DDL, _RUNS_DDL):
            conn.execute(ddl)
        conn.executemany(
            "INSERT INTO companies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", companies
        )
        conn.executemany("INSERT INTO results VALUES (?, ?, ?, ?, ?)", results)
        conn.executemany("INSERT INTO snapshots VALUES (?, ?, ?, ?)", snapshots)
        conn.executemany("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)", runs)

    as_of = max(chain((row[3] for row in results), (row[0] for row in snapshots)), default=None)
    timestamps = chain((row[3] or row[2] for row in runs), (row[3] for row in snapshots))
    generated_at = max(map(datetime.fromisoformat, timestamps), default=datetime(1970, 1, 1, tzinfo=UTC))
    return _compress_db(build), as_of, generated_at.astimezone(UTC)


def _export_analysis(
    db: sqlite3.Connection, keys: list[str],
) -> Iterator[tuple[str, bytes, str | None]]:
    """Serialize each registered company's analysis separately to bound memory use.

    :param db: Open master SQLite connection.
    :param keys: Validated company keys in sorted order.
    :return: Iterator of company keys, compressed bytes and latest result dates.
    """
    for key in keys:
        rows = db.execute(
            "SELECT scope, key, name, as_of, payload FROM results "
            "WHERE scope = 'analysis' AND key = ? AND (name LIKE 'theme:%' OR name LIKE 'comparison:%') "
            "ORDER BY name",
            (key,),
        ).fetchall()

        def build(conn: sqlite3.Connection) -> None:
            """Insert this company's already ordered analysis rows."""
            conn.execute(_RESULTS_DDL)
            conn.executemany("INSERT INTO results VALUES (?, ?, ?, ?, ?)", rows)

        as_of = max((row[3] for row in rows), default=None)
        yield key, _compress_db(build), as_of


def _parse_utc_timestamp(raw: object) -> datetime | None:
    """Parse a timezone-aware ISO-8601 timestamp into UTC without inventing missing zones.

    :param raw: Raw JSON or SQLite timestamp value.
    :return: Aware UTC datetime, or ``None`` if absent, date-only, naive or invalid.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _parse_iso_date(raw: object) -> str | None:
    """Validate a strict ``YYYY-MM-DD`` calendar date string.

    :param raw: Raw SQLite ``as_of`` date value.
    :return: Normalized ISO date string, or ``None`` if invalid.
    """
    if not isinstance(raw, str) or len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return None


def _source_time_entry(
    stamps: list[datetime], total_count: int, as_of: str | None,
) -> dict[str, object]:
    """Summarize exact UTC timestamps alongside item coverage and an optional date.

    :param stamps: Valid aware UTC source timestamps observed in this scope.
    :param total_count: Total number of items belonging to this scope.
    :param as_of: Latest ISO date recorded for the scope, or ``None``.
    :return: JSON-serializable source-time coverage entry.
    """
    return {
        "oldest_at": min(stamps).isoformat() if stamps else None,
        "newest_at": max(stamps).isoformat() if stamps else None,
        "known_count": len(stamps),
        "total_count": total_count,
        "as_of": as_of,
    }


def _export_source_times(
    db: sqlite3.Connection, keys: list[str],
) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]]]:
    """Collect per-area and per-company source timestamps from recorded writes and inputs.

    :param db: Open master SQLite connection (read only).
    :param keys: Validated Yahoo-backed company keys exported as analysis files.
    :return: ``(area_times, analysis_times)`` mappings for the snapshot manifest.
    """
    area_times: dict[str, dict[str, object]] = {}

    for scope in ("depot", "watchlist"):
        row = db.execute(
            "SELECT results.as_of, snapshots.written_at "
            "FROM results LEFT JOIN snapshots "
            "ON snapshots.kind = results.scope AND snapshots.day = results.as_of "
            "WHERE results.scope = ? AND results.key = '' AND results.name = 'bundle'",
            (scope,),
        ).fetchone()
        if row is None:
            continue
        stamp = _parse_utc_timestamp(row[1])
        area_times[scope] = _source_time_entry(
            [stamp] if stamp is not None else [], 1, _parse_iso_date(row[0]),
        )

    market_row = db.execute(
        "SELECT bundle.as_of, bundle.payload, sources.payload FROM results AS bundle "
        "LEFT JOIN results AS sources ON sources.scope = 'markets' AND sources.key = '' "
        "AND sources.name = 'source_times' AND sources.as_of = bundle.as_of "
        "WHERE bundle.scope = 'markets' AND bundle.key = '' AND bundle.name = 'bundle'"
    ).fetchone()
    if market_row is not None:
        market_stamp: datetime | None = None
        try:
            market_payload = json.loads(market_row[1])
        except (ValueError, TypeError):
            market_payload = None
        if isinstance(market_payload, dict):
            market_stamp = _parse_utc_timestamp(market_payload.get("fetched_at"))
        stamps = [market_stamp] if market_stamp is not None else []
        total_count = 1
        if market_row[2] is not None:
            try:
                sources = json.loads(market_row[2])
            except (ValueError, TypeError):
                sources = {}
            if not isinstance(sources, dict):
                sources = {}
            owner_stamp = _parse_utc_timestamp(sources.get("bundle_fetched_at"))
            # A legacy writer can replace the bundle without replacing source metadata.
            if owner_stamp is None or market_stamp is None:
                stamps, total_count = [], 2
            elif owner_stamp == market_stamp:
                stamps = [stamp for key in ("quotes", "sentiment")
                          if (stamp := _parse_utc_timestamp(sources.get(key))) is not None]
                total_count = 2
        area_times["markets"] = _source_time_entry(stamps, total_count, _parse_iso_date(market_row[0]))

    detail_rows = db.execute(
        "SELECT as_of, payload FROM results WHERE scope = 'valuation' AND name = 'detail'"
    ).fetchall()
    if detail_rows:
        fund_stamps: list[datetime] = []
        fund_dates: list[str] = []
        for raw_as_of, raw_payload in detail_rows:
            if (parsed_day := _parse_iso_date(raw_as_of)) is not None:
                fund_dates.append(parsed_day)
            try:
                payload = json.loads(raw_payload)
            except (ValueError, TypeError):
                continue
            if isinstance(payload, dict) and isinstance(fund := payload.get("fundamentals"), dict):
                # Never use last_attempt_at (failed attempts) or valuation snapshots.written_at.
                stamp = (
                    _parse_utc_timestamp(fund.get("last_checked_at"))
                    or _parse_utc_timestamp(fund.get("retrieved_at"))
                )
                if stamp is not None:
                    fund_stamps.append(stamp)
        area_times["fundamentals"] = _source_time_entry(
            fund_stamps, len(detail_rows), max(fund_dates, default=None),
        )

    analysis_times: dict[str, dict[str, object]] = {}
    if keys:
        key_set = set(keys)
        datasets_by_key: dict[str, list[datetime]] = {}
        dataset_counts: dict[str, int] = {}
        for row_key, fetched_at in db.execute("SELECT key, fetched_at FROM datasets"):
            if row_key not in key_set:
                continue
            dataset_counts[row_key] = dataset_counts.get(row_key, 0) + 1
            stamp = _parse_utc_timestamp(fetched_at)
            if stamp is not None:
                datasets_by_key.setdefault(row_key, []).append(stamp)
        result_dates = {
            row_key: parsed_day
            for row_key, raw_as_of in db.execute(
                "SELECT key, MAX(as_of) FROM results WHERE scope = 'analysis' GROUP BY key"
            )
            if row_key in key_set and (parsed_day := _parse_iso_date(raw_as_of)) is not None
        }
        all_oldest: list[datetime] = []
        all_newest: list[datetime] = []
        all_dates: list[str] = []
        for key in keys:
            stamps = datasets_by_key.get(key, [])
            ds_total = dataset_counts.get(key, 0)
            company_as_of = result_dates.get(key)
            if company_as_of is not None:
                all_dates.append(company_as_of)
            if stamps:
                all_oldest.append(min(stamps))
                all_newest.append(max(stamps))
                analysis_times[key] = _source_time_entry(stamps, ds_total, company_as_of)
            elif ds_total > 0 or company_as_of is not None:
                analysis_times[key] = _source_time_entry([], ds_total or 1, company_as_of)
        area_times["analysis"] = {
            "oldest_at": min(all_oldest).isoformat() if all_oldest else None,
            "newest_at": max(all_newest).isoformat() if all_newest else None,
            "known_count": len(all_oldest),
            "total_count": len(keys),
            "as_of": max(all_dates, default=None),
        }

    return area_times, analysis_times


def export_snapshot(
    db: sqlite3.Connection,
    target_dir: str | Path,
) -> dict[str, object]:
    """Export the master DB snapshot into ``target_dir``, writing ``manifest.json`` last.

    :param db: Open master SQLite connection (read only).
    :param target_dir: Destination directory for the snapshot files.
    :return: The manifest dictionary written to ``manifest.json``.
    """
    version_num = db.execute("PRAGMA user_version").fetchone()[0]
    if not 2 <= version_num <= len(store._MIGRATIONS):
        raise ValueError(f"Unsupported master database version {version_num}")

    db_filename = db.execute("SELECT file FROM pragma_database_list WHERE name = 'main'").fetchone()[0]
    source_path = Path(db_filename).resolve() if db_filename else None
    out_dir = Path(target_dir).resolve()
    manifest_path = out_dir / "manifest.json"
    if manifest_path == source_path:
        raise ValueError("Snapshot export would overwrite the master database")

    keys = [
        _safe_key(key, symbol)
        for key, symbol in db.execute(
            "SELECT key, yahoo_symbol FROM companies WHERE yahoo_symbol IS NOT NULL ORDER BY key"
        )
    ]
    core_data, core_as_of, generated_at = _export_core(db)
    area_times, analysis_times = _export_source_times(db, keys)

    # Write data objects first so readers never observe a manifest referencing missing files.
    files = {"core": _write_object(out_dir, "core", core_data, core_as_of, source_path)}
    for key, data, as_of in _export_analysis(db, keys):
        prefix = f"analysis/{key}"
        entry = _write_object(out_dir, prefix, data, as_of, source_path)
        if key in analysis_times:
            entry["source_time"] = analysis_times[key]
        files[prefix] = entry

    manifest: dict[str, object] = {
        "snapshot_schema": SNAPSHOT_SCHEMA,
        "generated_at": generated_at.isoformat(),
        "code_version": version("portfolio-dashboard"),
        "files": files,
        "source_times": area_times,
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_atomic(manifest_path, manifest_bytes)
    return manifest


def export_from_path(
    db_path: str | Path,
    target_dir: str | Path,
) -> dict[str, object]:
    """Acquire the backend lock, open the master DB read-only and export a snapshot.

    :param db_path: Path to the master SQLite database.
    :param target_dir: Destination directory for the snapshot files.
    :return: The manifest dictionary written to ``manifest.json``.
    """
    path = Path(db_path).resolve()
    with backend_lock(path, wait_seconds=_WAIT_SECONDS):
        if not path.exists():
            raise FileNotFoundError("Master database not found")
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            # PEP 249 mode keeps all reads inside one consistent snapshot transaction.
            db.autocommit = False
            try:
                return export_snapshot(db, target_dir)
            finally:
                db.rollback()


def _populate_demo_store(db: sqlite3.Connection) -> None:
    """Populate an isolated master DB solely from the repository's synthetic fixtures.

    :param db: Empty migrated master SQLite connection.
    """
    from decimal import Decimal

    from portfolio_dashboard.config import load_config
    from portfolio_dashboard.demo import (
        DEMO_TIMESTAMP,
        demo_course_performances,
        demo_snapshot,
        demo_technical_signals,
        demo_valuation,
        demo_watchlist_bundle,
    )
    from portfolio_dashboard.exploration.demo import demo_bundle
    from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
    from portfolio_dashboard.fundamentals_demo import (
        DemoScenarioSource,
        demo_fundamentals_loader,
        demo_registry,
        demo_subjects,
    )
    from portfolio_dashboard.fundamentals_loader import (
        FundamentalsBundle,
        FundamentalsEntry,
        FundamentalsStatus,
    )
    from portfolio_dashboard.models import InstrumentType
    from portfolio_dashboard.private_store import PrivateDatabase
    from portfolio_dashboard.refresh import PERIOD_KEY_TO_ENUM, DashboardBundle
    from portfolio_dashboard.returns import portfolio_returns
    from portfolio_dashboard.scenarios import ScenarioRepository
    from portfolio_dashboard.valuation_demo import (
        demo_overview_signals,
        demo_overview_valuation,
    )
    from portfolio_dashboard.valuation_overview import (
        EvaluationContext,
        FundamentalsState,
        Status,
        build_rows,
        build_valuation_trend_matrix,
        collect_subjects,
        coverage,
    )

    from . import analysis_results, markets, valuation
    from .depot_performance import demo_depot_performance
    from .depot_risk import demo_depot_risk
    from .watchlist_risk import demo_watchlist_correlations

    day = DEMO_TIMESTAMP.astimezone(_BERLIN).date()
    snapshot = demo_snapshot()
    depot_val = demo_valuation(snapshot)
    course_perfs = {period: demo_course_performances(period) for period in PERIOD_KEY_TO_ENUM}
    depot = DashboardBundle(
        available=True,
        snapshot=snapshot,
        valuation=depot_val,
        returns=portfolio_returns(depot_val),
        course_performances=course_perfs,
        period_reasons={period: (None,) * len(depot_val.groups) for period in PERIOD_KEY_TO_ENUM},
        last_attempt_at=DEMO_TIMESTAMP,
        technical_signals=demo_technical_signals(),
    )
    watchlist = demo_watchlist_bundle()
    registry = demo_registry()
    overview_portfolio = demo_overview_valuation()
    overview_signals = demo_overview_signals()
    owners = demo_subjects()
    loader = demo_fundamentals_loader()

    with closing(PrivateDatabase(lambda: load_config({}))) as private_db:
        scenario_source = DemoScenarioSource(loader, ScenarioRepository(private_db))
        subjects = collect_subjects(
            overview_portfolio, watchlist.entries, registry, portfolio_signals=overview_signals
        )
        entries = {}
        resolved = {}
        documents = {}
        for subject in subjects:
            for instrument in subject.listing_instruments:
                owner = owners.resolve(instrument)
                if owner is None:
                    entries[instrument] = FundamentalsEntry(FundamentalsStatus.UNMAPPED)
                    continue
                resolved[subject.key] = (instrument, owner)
                entry = loader.load([instrument]).entry(instrument)
                entries[instrument] = entry
                documents[subject.key] = (
                    scenario_source.get(owner.identity) if entry.identity is not None else None
                )
                break
        fx_rates = {
            member.fx_rate.base_currency: member.fx_rate
            for group in overview_portfolio.groups
            for member in group.members
            if member.fx_rate is not None
        }
        state = FundamentalsState(FundamentalsBundle(entries, DEMO_TIMESTAMP), configured=True)
        rows = build_rows(
            subjects, EvaluationContext(registry, DEMO_TIMESTAMP, state, documents, fx_rates)
        )
        rows = tuple(
            row if not (
                row.status is Status.NO_DATA
                and row.key in documents
                and (documents[row.key] is None or not documents[row.key].scenarios)
            ) else _replace_missing_assumptions(row)
            for row in rows
        )
        details = {
            row.key: valuation._stock_detail(
                entries[resolved[row.key][0]],
                resolved[row.key][1],
                documents[row.key],
                row,
                DEMO_TIMESTAMP,
            )
            for row in rows
            if row.key in resolved
        }
    overview = valuation.ValuationOverview(
        rows, coverage(rows), build_valuation_trend_matrix(rows), ()
    )
    market_bundle = markets.demo_markets()

    with db:
        store.upsert_run(
            db,
            store.Run("demo", "daily", DEMO_TIMESTAMP, DEMO_TIMESTAMP, "ok", version("portfolio-dashboard")),
        )
        store.upsert_result(db, store.Result("depot", "", "bundle", day, depot))
        store.upsert_result(db, store.Result("depot", "", "listings", day, registry))
        store.upsert_snapshot(db, store.Snapshot(day, "depot", depot, DEMO_TIMESTAMP))
        open_values = [item.amount_eur for item in depot_val.positions]
        store.upsert_result(db, store.Result(
            "depot", "", "performance", day, demo_depot_performance(day, open_values)))
        store.upsert_result(db, store.Result(
            "depot", "", "risk", day, demo_depot_risk(day, open_values)))
        store.upsert_result(db, store.Result("watchlist", "", "bundle", day, watchlist))
        store.upsert_snapshot(db, store.Snapshot(day, "watchlist", watchlist, DEMO_TIMESTAMP))
        # The demo depot holds none of the demo Watchlist listings.
        store.upsert_result(db, store.Result("watchlist", "", "held", day, ()))
        store.upsert_result(db, store.Result(
            "watchlist", "", "correlation", day, demo_watchlist_correlations()))
        store.upsert_result(db, store.Result("valuation", "", "overview", day, overview))
        store.upsert_snapshot(db, store.Snapshot(day, "valuation", overview, DEMO_TIMESTAMP))
        for key, detail_payload in details.items():
            store.upsert_result(db, store.Result("valuation", key, "detail", day, detail_payload))
        store.upsert_result(db, store.Result("markets", "", "bundle", day, market_bundle))
        from .analysis_store import company_key

        for company in DEFAULT_COMPANIES:
            key = company_key(company.symbol)
            store.upsert_company(
                db,
                store.Company(
                    key, company.symbol, None, company.name, InstrumentType.STOCK.value,
                    company.currency, company.exchange, ("default",),
                    company.scale if company.scale is not None else Decimal(1),
                    company.equity_form.value if company.equity_form else None,
                ),
            )
            bundle = demo_bundle(company)
            for name, payload in analysis_results._results(bundle):
                store.upsert_result(db, store.Result("analysis", key, name, day, payload))


def _replace_missing_assumptions(row):
    """Mirror valuation.refresh_valuation's status mapping when scenarios are missing."""
    from dataclasses import replace

    from portfolio_dashboard.valuation_overview import Status

    return replace(row, status=Status.ASSUMPTIONS_MISSING, status_text=Status.ASSUMPTIONS_MISSING.value)


def export_demo(target_dir: str | Path) -> dict[str, object]:
    """Generate a complete synthetic snapshot into ``target_dir`` without secrets or network.

    :param target_dir: Destination directory for the demo snapshot.
    :return: The manifest dictionary written to ``manifest.json``.
    """
    with closing(store.open_store(":memory:")) as db:
        _populate_demo_store(db)
        return export_snapshot(db, target_dir)
