"""Export a master DB snapshot into content-hashed SQLite files and a manifest."""

import gzip
import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from zoneinfo import ZoneInfo

from . import store
from .analysis_store import company_key
from .lock import backend_lock

SNAPSHOT_SCHEMA = 1
SNAPSHOT_DAYS = 400
LAST_RUNS_LIMIT = 50
_WAIT_SECONDS = 600
_BERLIN = ZoneInfo("Europe/Berlin")
DEMO_SNAPSHOT_DIR = Path(__file__).resolve().parent.parent / "demo_snapshot"

_CORE_SCOPES = ("depot", "watchlist", "valuation", "markets")
_CORE_ANALYSIS_NAMES = ("signal_card", "key_figures")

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


def _safe_key(key: str) -> str:
    """Validate that a stored company key is safe to embed in an object path.

    :param key: Company key from the master database.
    :return: The validated key.
    """
    if not key or key in (".", "..") or company_key(key) != key:
        raise ValueError(f"Invalid company key for snapshot export: {key!r}")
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


def _file_entry(object_name: str, data: bytes, as_of: str | None) -> dict[str, object]:
    """Build the manifest metadata entry for one exported object.

    :param object_name: Relative object path below the snapshot directory.
    :param data: Final serialized bytes written for the object.
    :param as_of: Latest ISO date covered by the object, or None if empty.
    :return: Manifest entry mapping.
    """
    return {
        "object": object_name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "as_of": as_of,
    }


def _max_date(*values: str | None) -> str | None:
    """Return the latest non-empty ISO date string among the inputs.

    :param values: Candidate ISO date strings or None.
    :return: Maximum date string or None if all inputs are absent.
    """
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _export_core(db: sqlite3.Connection) -> tuple[str, bytes, str | None]:
    """Serialize the core snapshot database from the master DB.

    :param db: Open master SQLite connection.
    :return: Tuple of ``(object_name, gzip_bytes, as_of)``.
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
        cutoff = (date.fromisoformat(max_snapshot_day) - timedelta(days=SNAPSHOT_DAYS)).isoformat()
        snapshots = db.execute(
            "SELECT day, kind, payload, written_at FROM snapshots "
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
        for ddl in (_COMPANIES_DDL, _RESULTS_DDL, _SNAPSHOTS_DDL, _RUNS_DDL):
            conn.execute(ddl)
        conn.executemany(
            "INSERT INTO companies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", companies
        )
        conn.executemany("INSERT INTO results VALUES (?, ?, ?, ?, ?)", results)
        conn.executemany("INSERT INTO snapshots VALUES (?, ?, ?, ?)", snapshots)
        conn.executemany("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)", runs)

    data = _compress_db(build)
    digest = hashlib.sha256(data).hexdigest()
    result_as_of = max((row[3] for row in results), default=None)
    snapshot_as_of = max((row[0] for row in snapshots), default=None)
    return f"core-{digest[:12]}.sqlite.gz", data, _max_date(result_as_of, snapshot_as_of)


def _export_analysis(db: sqlite3.Connection) -> list[tuple[str, str, bytes, str | None]]:
    """Serialize one analysis SQLite database per company with theme or comparison results.

    :param db: Open master SQLite connection.
    :return: List of ``(key, object_name, gzip_bytes, as_of)`` ordered by key.
    """
    keys = [
        row[0]
        for row in db.execute(
            "SELECT DISTINCT key FROM results "
            "WHERE scope = 'analysis' AND (name LIKE 'theme:%' OR name LIKE 'comparison:%') "
            "ORDER BY key"
        ).fetchall()
    ]
    exported = []
    for raw_key in keys:
        key = _safe_key(raw_key)
        rows = db.execute(
            "SELECT scope, key, name, as_of, payload FROM results "
            "WHERE scope = 'analysis' AND key = ? AND (name LIKE 'theme:%' OR name LIKE 'comparison:%') "
            "ORDER BY name",
            (raw_key,),
        ).fetchall()

        def build(conn: sqlite3.Connection, _rows=rows) -> None:
            conn.execute(_RESULTS_DDL)
            conn.executemany("INSERT INTO results VALUES (?, ?, ?, ?, ?)", _rows)

        data = _compress_db(build)
        digest = hashlib.sha256(data).hexdigest()
        as_of = max((row[3] for row in rows), default=None)
        exported.append((key, f"analysis/{key}-{digest[:12]}.sqlite.gz", data, as_of))
    return exported


def export_snapshot(
    db: sqlite3.Connection,
    target_dir: str | Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """Export the master DB snapshot into ``target_dir``, writing ``manifest.json`` last.

    :param db: Open master SQLite connection (read only).
    :param target_dir: Destination directory for the snapshot files.
    :param clock: Callable returning a timezone-aware generation timestamp.
    :return: The manifest dictionary written to ``manifest.json``.
    """
    version_num = db.execute("PRAGMA user_version").fetchone()[0]
    if version_num != len(store._MIGRATIONS):
        raise ValueError(f"Unsupported master database version {version_num}")

    out_dir = Path(target_dir)
    core_name, core_data, core_as_of = _export_core(db)
    analyses = _export_analysis(db)

    # Write data objects first so readers never observe a manifest referencing missing files.
    files: dict[str, dict[str, object]] = {"core": _file_entry(core_name, core_data, core_as_of)}
    _write_atomic(out_dir / core_name, core_data)
    for key, obj_name, data, as_of in analyses:
        _write_atomic(out_dir / obj_name, data)
        files[f"analysis/{key}"] = _file_entry(obj_name, data, as_of)

    generated_at = clock()
    if generated_at.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")

    manifest: dict[str, object] = {
        "snapshot_schema": SNAPSHOT_SCHEMA,
        "generated_at": generated_at.isoformat(),
        "code_version": version("portfolio-dashboard"),
        "files": files,
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_atomic(out_dir / "manifest.json", manifest_bytes)
    return manifest


def export_from_path(
    db_path: str | Path,
    target_dir: str | Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, object]:
    """Acquire the backend lock, open the master DB read-only and export a snapshot.

    :param db_path: Path to the master SQLite database.
    :param target_dir: Destination directory for the snapshot files.
    :param clock: Callable returning a timezone-aware generation timestamp.
    :return: The manifest dictionary written to ``manifest.json``.
    """
    path = Path(db_path)
    with backend_lock(path, wait_seconds=_WAIT_SECONDS):
        if not path.exists():
            raise FileNotFoundError(f"Master database not found: {path}")
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            # PEP 249 mode keeps all reads inside one consistent snapshot transaction.
            db.autocommit = False
            try:
                return export_snapshot(db, target_dir, clock=clock)
            finally:
                db.rollback()


def _populate_demo_store(db: sqlite3.Connection) -> None:
    """Populate an isolated master DB solely from the repository's synthetic fixtures.

    :param db: Empty migrated master SQLite connection.
    """
    from decimal import Decimal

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

    with closing(PrivateDatabase()) as private_db:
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
        store.upsert_result(db, store.Result("watchlist", "", "bundle", day, watchlist))
        store.upsert_snapshot(db, store.Snapshot(day, "watchlist", watchlist, DEMO_TIMESTAMP))
        store.upsert_result(db, store.Result("valuation", "", "overview", day, overview))
        store.upsert_snapshot(db, store.Snapshot(day, "valuation", overview, DEMO_TIMESTAMP))
        for key, detail_payload in details.items():
            store.upsert_result(db, store.Result("valuation", key, "detail", day, detail_payload))
        store.upsert_result(db, store.Result("markets", "", "bundle", day, market_bundle))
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
    from portfolio_dashboard.demo import DEMO_TIMESTAMP

    with closing(store.open_store(":memory:")) as db:
        _populate_demo_store(db)
        return export_snapshot(db, target_dir, clock=lambda: DEMO_TIMESTAMP)
