"""Measure the owner-only hosted reader with synthetic snapshots in one Linux process."""

import argparse
import gc
import gzip
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

from botocore.exceptions import ClientError
from fastapi.dependencies import models as dependency_models
from fastapi.testclient import TestClient

from portfolio_dashboard.backend import export, store
from portfolio_dashboard.backend.depot_performance import demo_journal_result
from portfolio_dashboard.backend.performance_prices import COMPARISON_ETFS
from portfolio_dashboard.demo import DEMO_TIMESTAMP, demo_snapshot, demo_valuation
from portfolio_dashboard.identity.config import (
    BrowserProductSettings,
    HostedProductSettings,
)
from portfolio_dashboard.identity.firebase import firebase_id_token_issuer
from portfolio_dashboard.identity.session import VerifiedIdentity
from portfolio_dashboard.identity.store import SqliteAccountRepository
from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.performance import DepotPerformance, build_performance
from portfolio_dashboard.snapshot_source import SnapshotSource, _open_snapshot_db
from portfolio_dashboard.valuation_matrix import build_valuation_trend_matrix
from portfolio_dashboard.valuation_overview import coverage
from portfolio_dashboard.valuation_snapshot import ValuationOverview
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.web.app_auth import AppAuth
from portfolio_dashboard.web.server import create_app

_ORIGIN = "https://benchmark.example.test"
_OWNER = "synthetic-owner"
_PRODUCT = "benchmark"
_ISSUER = firebase_id_token_issuer("benchmark-project")
_LARGE_COMPANIES = 200
_LARGE_BOOKINGS = 2_000
_VIEWS = (
    ("Dashboard", "/dashboard"),
    ("Datenstand", "/api/status"),
    ("Start", "/api/start"),
    ("Depotbestand", "/api/depot"),
    ("Depotrendite", "/api/depot/performance"),
    ("Depotrisiko", "/api/depot/risk"),
    ("Watchlist", "/api/watchlist"),
    ("Märkte", "/api/markets"),
    ("Unternehmensauswahl", "/api/companies"),
    ("Technik", "/api/analysis/MSFT?tab=technik"),
    ("Fundamental", "/api/analysis/MSFT?tab=fundamental"),
    ("Sentiment", "/api/analysis/MSFT?tab=sentiment"),
    ("Innerer Wert", "/api/valuation"),
    ("Handbuch", "/api/handbook"),
)


class _Storage:
    """Read only mapped snapshot objects after the same delay for each attempted GET."""

    def __init__(self, objects: dict[str, Path], delay_ms: int) -> None:
        """Start with an empty call counter and an immutable test fixture."""
        self.objects = objects
        self.delay = delay_ms / 1000
        self.calls = 0

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        """Return a fresh file body, or simulate R2's missing-key response."""
        self.calls += 1
        sleep(self.delay)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": self.objects[Key].open("rb")}


class _Sessions:
    """Recognize only the fixed synthetic owner during the offline session exchange."""

    def create_session(self, id_token: str, /) -> str | None:
        """Exchange the fixture token for its synthetic provider session."""
        return "fixture-session" if id_token == "fixture-token" else None

    def verify_session(self, session_value: str, /) -> VerifiedIdentity | None:
        """Return the benchmark identity for its matching session."""
        return VerifiedIdentity(_ISSUER, _OWNER, _PRODUCT, True) if session_value == "fixture-session" else None


def _clock() -> datetime:
    """Keep data age and manifest TTL constant during all requests."""
    return DEMO_TIMESTAMP


def _large_performance() -> DepotPerformance:
    """Compute a stored return from the demo positions and a history of 999 closed trades."""
    day = DEMO_TIMESTAMP.date()
    positions = demo_valuation(demo_snapshot()).positions
    opens = tuple(
        Transaction(f"open-{i}", day, item.position.instrument.instrument_id,
                    TransactionKind.BUY, item.position.quantity, i, amount_eur=item.amount_eur)
        for i, item in enumerate(positions, 1)
    )
    closed_key = "SYNTHETIC-CLOSED"
    history = tuple(
        Transaction(f"trade-{row}", day - timedelta(days=_LARGE_BOOKINGS - row), closed_key,
                    TransactionKind.BUY if row % 2 == 0 else TransactionKind.SALE,
                    Decimal(1), row + len(opens),
                    amount_eur=Decimal("10.00") if row % 2 == 0 else Decimal("10.01"),
                    tax_eur=Decimal(0))
        for row in range(_LARGE_BOOKINGS - len(opens))
    )
    performance = build_performance(
        opens + history, as_of=day,
        values={item.position.instrument.instrument_id: item.amount_eur for item in positions},
        closes={closed_key: {txn.day: txn.amount_eur for txn in history}},
        etf_closes={symbol: {txn.day: Decimal(100) for txn in history} | {day: Decimal(100)}
                    for symbol in COMPARISON_ETFS},
    )
    return DepotPerformance(performance, {closed_key: "Synthetische Altposition"}, (), Decimal(0), {})


def _scale_lists(core: sqlite3.Connection, company_count: int) -> None:
    """Repeat the demo rows of the valuation overview and the Watchlist, whose answers grow with each company."""
    stored = store.get_result(core, "valuation", "", "overview", ValuationOverview)
    rows = stored.payload.rows
    rows += tuple(
        replace(rows[i % len(rows)], index=i, key=f"SYN{i:03d}", name=f"Synthetisches Unternehmen {i}")
        for i in range(len(rows), company_count)
    )
    overview = ValuationOverview(rows, coverage(rows), build_valuation_trend_matrix(rows), stored.payload.notes)
    store.upsert_result(core, replace(stored, payload=overview))

    stored = store.get_result(core, "watchlist", "", "bundle", WatchlistBundle)
    entries = stored.payload.entries
    entries += tuple(
        replace(entries[i % len(entries)],
                item=replace(entries[i % len(entries)].item, name=f"Synthetisches Unternehmen {i}"))
        for i in range(len(entries), company_count)
    )
    store.upsert_result(core, replace(stored, payload=replace(stored.payload, entries=entries)))


def _large_snapshot(directory: Path, company_count: int) -> dict[str, Path]:
    """Expand the demo core and add full-size synthetic analysis objects using a demo template."""
    demo = export.DEMO_SNAPSHOT_DIR
    manifest = json.loads((demo / "manifest.json").read_bytes())
    files = manifest["files"]
    objects = {f"data/{entry['object']}": demo / entry["object"] for entry in files.values()}
    old_core = files["core"]
    template = files["analysis/SAP.DE"]

    with (
        closing(_open_snapshot_db((demo / old_core["object"]).read_bytes())) as core,
        closing(_open_snapshot_db((demo / template["object"]).read_bytes())) as analysis,
    ):
        core.execute("PRAGMA query_only = OFF")
        analysis.execute("PRAGMA query_only = OFF")
        companies = store.list_companies(core)
        prototype = next(company for company in companies if company.key == "SAP.DE")
        for index in range(len(companies), company_count):
            key = f"SYN{index:03d}"
            store.upsert_company(
                core, replace(prototype, key=key, yahoo_symbol=key, name=f"Synthetisches Unternehmen {index}"),
            )
            core.execute(
                "INSERT INTO results SELECT scope, ?, name, as_of, payload "
                "FROM results WHERE scope = 'analysis' AND key = ?",
                (key, prototype.key),
            )
            analysis.execute("UPDATE results SET key = ?", (key,))
            analysis.commit()
            prefix = f"analysis/{key}"
            files[prefix] = export._write_object(
                directory, prefix, gzip.compress(analysis.serialize(), compresslevel=1, mtime=0),
                template["as_of"], None,
            )
            objects[f"data/{files[prefix]['object']}"] = directory / files[prefix]["object"]
        _scale_lists(core, company_count)
        store.upsert_result(
            core, store.Result("depot", "", "performance", DEMO_TIMESTAMP.date(), _large_performance()),
        )
        core.commit()
        files["core"] = export._write_object(
            directory, "core", gzip.compress(core.serialize(), mtime=0), old_core["as_of"], None,
        )

    del objects[f"data/{old_core['object']}"]
    objects[f"data/{files['core']['object']}"] = directory / files["core"]["object"]
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return objects | {"data/manifest.json": manifest_path}


@contextmanager
def _client(storage: _Storage, directory: Path) -> Iterator[TestClient]:
    """Start the hosted app and its lifespan with real owner auth backed by a synthetic provider."""
    browser = BrowserProductSettings(_PRODUCT, "benchmark-project", "Benchmark", "icon.svg", "dark")
    product = HostedProductSettings(browser, _ORIGIN)
    accounts = SqliteAccountRepository(directory, product_key=_PRODUCT, issuer=_ISSUER, forbidden_roots=())
    auth = AppAuth(product, _Sessions(), accounts, owner_subject=_OWNER, owner_only=True)
    source = SnapshotSource.from_r2(storage, "synthetic-bucket", clock=_clock)
    with TestClient(create_app(source, app_auth=auth, clock=_clock), base_url=_ORIGIN,
                    client=("127.0.0.1", 42000), headers={"Accept-Encoding": "gzip"}) as client:
        yield client


def _sign_in(client: TestClient) -> None:
    """Use the session API and its CSRF proof to obtain an owner cookie."""
    url = "/api/auth/session"
    csrf = client.get(url).raise_for_status().json()["csrf_token"]
    client.post(url, headers={"Origin": _ORIGIN, "X-CSRF-Token": csrf},
                json={"id_token": "fixture-token"}).raise_for_status()


def _clear_route_caches() -> None:
    """Release FastAPI's cached handlers so older apps do not retain their snapshots."""
    dependency_models._is_gen_callable_cached.cache_clear()
    dependency_models._is_async_gen_callable_cached.cache_clear()
    dependency_models._is_coroutine_callable_cached.cache_clear()


def _measure(objects: dict[str, Path], delay_ms: int, directory: Path, label: str, url: str) -> str:
    """Measure one isolated view from setup to warm response and format a Markdown row."""
    storage = _Storage(objects, delay_ms)
    _clear_route_caches()
    gc.collect()
    Path("/proc/self/clear_refs").write_text("5", encoding="ascii")
    began = perf_counter()
    with _client(storage, directory) as client:
        startup = perf_counter() - began
        _sign_in(client)
        began = perf_counter()
        first = client.get(url).raise_for_status()
        first_time = perf_counter() - began
        first_calls = storage.calls
        began = perf_counter()
        warm = client.get(url).raise_for_status()
        warm_time = perf_counter() - began
        warm_calls = storage.calls - first_calls
        peak_kib = next(int(line.split()[1]) for line in Path("/proc/self/status").read_text().splitlines()
                       if line.startswith("VmHWM:"))
    for response in (first, warm):
        if response.headers["content-type"].startswith("application/json") and (
            response.json().get("available") is False
            or (url == "/api/status" and response.json()["snapshot_schema"] is None)
        ):
            raise RuntimeError(f"Synthetische Daten für {label} fehlen.")
    size = int(warm.headers.get("content-length", len(warm.content)))
    return (f"| {label} | {(startup + first_time) * 1000:.1f} | {first_time * 1000:.1f} | "
            f"{warm_time * 1000:.1f} | {size} | {first_calls} | {warm_calls} | {peak_kib / 1024:.1f} |")


def main(argv: Sequence[str] | None = None) -> None:
    """Run the selected synthetic fixture and print its measurements."""
    parser = argparse.ArgumentParser(description="Ladezeiten des Hosted-Readers unter Linux messen.")
    parser.add_argument("--size", choices=("small", "large"), default="small")
    parser.add_argument("--delay-ms", type=int, default=50, help="Feste Verzögerung pro Speicherabruf in ms.")
    args = parser.parse_args(argv)
    if args.delay_ms < 0:
        parser.error("--delay-ms muss mindestens 0 sein.")
    with TemporaryDirectory(prefix="hosted-load-times-") as work:
        root = Path(work).resolve()
        if args.size == "large":
            objects = _large_snapshot(root / "snapshot", _LARGE_COMPANIES)
            companies, bookings = _LARGE_COMPANIES, _LARGE_BOOKINGS
        else:
            demo = export.DEMO_SNAPSHOT_DIR
            objects = {f"data/{path.relative_to(demo).as_posix()}": path
                       for path in demo.rglob("*") if path.is_file()}
            companies = sum(key.startswith("data/analysis/") for key in objects)
            bookings = len(demo_journal_result(DEMO_TIMESTAMP).tables.transactions)
        print(f"**{args.size}** · {companies} Unternehmen · {bookings} Buchungen · {args.delay_ms} ms\n", flush=True)
        print("| Ansicht | Kaltstart (ms) | Erster Abruf (ms) | Warmer Abruf (ms) | Antwort (Byte) | "
              "Speicherabrufe zuerst | Speicherabrufe warm | Spitzen-RSS (MiB) |")
        print("|---|---:|---:|---:|---:|---:|---:|---:|")
        for index, (label, url) in enumerate(_VIEWS):
            print(_measure(objects, args.delay_ms, root / f"identity-{index}", label, url), flush=True)


if __name__ == "__main__":
    main()
