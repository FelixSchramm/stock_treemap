"""Tests for snapshot_source, SnapshotCoordinator and snapshot-backed app views."""

import gzip
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import streamlit as st
from botocore.exceptions import ClientError, EndpointConnectionError
from conftest import copy_demo_snapshot
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import snapshot_overlay, snapshot_source, start_view
from portfolio_dashboard.backend import codec, markets
from portfolio_dashboard.backend.export import SNAPSHOT_SCHEMA
from portfolio_dashboard.config import ConfigurationError, Mode, SourceKind, load_config
from portfolio_dashboard.snapshot_overlay import (
    apply_live_overlays,
    is_live_overlay_active,
)
from portfolio_dashboard.snapshot_source import (
    MANIFEST_TTL_SECONDS,
    REFRESH_FAILED_MESSAGE,
    SCHEMA_MISMATCH_MESSAGE,
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    RunStatus,
    SnapshotCoordinator,
    SnapshotError,
    SnapshotSchemaError,
    SnapshotSource,
    build_banner,
    is_snapshot_stale,
    trading_day_elapsed,
    validate_r2_settings,
)
from portfolio_dashboard.treemap import build_table_rows
from portfolio_dashboard.ui import (
    AREA_RADIO_KEY,
    COURSE_PERIOD_KEY,
    REFRESH_BUTTON_KEY,
    WATCHLIST_BUNDLE_KEY,
)
from portfolio_dashboard.watchlist_quotes import WatchlistEntryStatus, WatchlistOrigin
from portfolio_dashboard.watchlist_view import NO_VALUE, build_rows

APP_PATH = Path(__file__).parents[1] / "app.py"
BERLIN = ZoneInfo("Europe/Berlin")


def test_snapshot_app_imports_valuation_results_without_backend_worker():
    """Keep the valuation producer and its provider wiring out of the reader."""
    code = (
        "import sys, portfolio_dashboard.ui\n"
        "assert 'portfolio_dashboard.backend.valuation' not in sys.modules\n"
        "assert 'yfinance' not in sys.modules\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def _copy_demo_snapshot(tmp_path: Path) -> Path:
    """Copy the bundled synthetic demo snapshot into an isolated directory."""
    return copy_demo_snapshot(tmp_path / "snapshot")


def _load_manifest(directory: Path) -> dict:
    """Read the manifest of a synthetic snapshot."""
    return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))


def _write_manifest(directory: Path, manifest: dict) -> None:
    """Write stable JSON for the synthetic manifest."""
    (directory / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def test_analysis_cache_reloads_named_object_and_retries_invalid_content(tmp_path):
    """Keep the original data pinned until a new manifest is selected."""
    directory = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    assert coordinator.status(pin=True).available
    before = coordinator.analysis_results("MSFT")
    assert before

    manifest = _load_manifest(directory)
    entry = manifest["files"]["analysis/MSFT"]
    original = (directory / entry["object"]).read_bytes()
    changed = gzip.compress(gzip.decompress(original), compresslevel=1, mtime=0)
    digest = hashlib.sha256(changed).hexdigest()
    entry.update(object=f"analysis/MSFT-{digest[:12]}.sqlite.gz", sha256=digest, size=len(changed))
    published = directory / entry["object"]
    published.write_bytes(b"corrupt")
    _write_manifest(directory, manifest)
    assert coordinator.analysis_results("MSFT") is before

    assert coordinator.status(refresh=True, pin=True).available
    with pytest.raises(SnapshotError, match="Snapshot fehlt oder ist ungültig"):
        coordinator.analysis_results("MSFT")
    published.write_bytes(changed)
    after = coordinator.analysis_results("MSFT")
    assert after == before and after is not before


def _rewrite_core(directory: Path, mutate, *, schema: int | None = None) -> dict:
    """Rewrite the core SQLite file inside ``directory``, updating manifest hash and size."""
    manifest = _load_manifest(directory)
    old_core_name = manifest["files"]["core"]["object"]
    old_core_path = directory / old_core_name
    raw = gzip.decompress(old_core_path.read_bytes())
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.deserialize(raw)
        mutate(conn)
        if schema is not None:
            conn.execute(f"PRAGMA user_version={schema}")
        conn.commit()
        new_raw = conn.serialize()
    compressed = gzip.compress(new_raw, mtime=0)
    digest = hashlib.sha256(compressed).hexdigest()
    new_name = f"core-{digest[:12]}.sqlite.gz"
    (directory / new_name).write_bytes(compressed)
    if schema is not None:
        manifest["snapshot_schema"] = schema
    manifest["files"]["core"] = {
        "object": new_name,
        "sha256": digest,
        "size": len(compressed),
        "as_of": manifest["files"]["core"]["as_of"],
    }
    _write_manifest(directory, manifest)
    return manifest


def _write_live_snapshot(
    directory: Path,
    generated_at: datetime,
    payloads: dict[str, object],
    *,
    schema: int = SNAPSHOT_SCHEMA,
) -> dict:
    """Write ``live/*.json.gz`` objects and a ``live/manifest.json`` for the current core of ``directory``."""
    live_dir = directory / "live"
    live_dir.mkdir(exist_ok=True)
    files = {}
    for area, payload in payloads.items():
        encoded = json.dumps(
            codec.encode(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        compressed = gzip.compress(encoded, mtime=0)
        digest = hashlib.sha256(compressed).hexdigest()
        name = f"{area}-{digest[:12]}.json.gz"
        (live_dir / name).write_bytes(compressed)
        files[area] = {
            "object": name,
            "sha256": digest,
            "size": len(compressed),
            "as_of": generated_at.date().isoformat(),
        }
    manifest = {
        "snapshot_schema": schema,
        "generated_at": generated_at.isoformat(),
        "code_version": "0.1.0",
        "core_sha256": _load_manifest(directory)["files"]["core"]["sha256"],
        "files": files,
    }
    (live_dir / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def _build_live_payloads(coordinator: SnapshotCoordinator, observed_at: datetime) -> dict:
    """Build valid live payloads that visibly change Today in Depot, Watchlist and Märkte."""
    depot = coordinator.load()
    positions = []
    for pv in depot.valuation.positions:
        val = pv.position.valuation
        positions.append({
            "source_row": pv.position.source_row,
            "price": (val.price + Decimal("5")) if val is not None else None,
            "unit": val.unit if val is not None else None,
            "observed_at": observed_at,
            "current_date": observed_at.date(),
            "today": Decimal("9.50"),
            "today_reason": None,
            "source": "live",
            "quote_reason": None,
            "amount_eur": (pv.amount_eur + Decimal("50")) if pv.amount_eur is not None else None,
            "weight_fraction": pv.weight_fraction,
            "valuation_status": pv.status.value,
        })
    groups = [
        {
            "source_rows": [m.position.source_row for m in group.members],
            "amount_eur": (group.amount_eur + Decimal("50")) if group.amount_eur is not None else None,
            "weight_fraction": group.weight_fraction,
            "today": Decimal("9.50") if idx == 0 else Decimal("-3.25"),
            "today_reason": None,
        }
        for idx, group in enumerate(depot.valuation.groups)
    ]
    depot_live = {
        "total_eur": depot.valuation.total_eur + Decimal("100"),
        "status": depot.valuation.status.value,
        "positions": positions,
        "groups": groups,
    }
    watchlist = coordinator.watchlist_bundle()
    watch_live = [
        {
            "source_row": entry.item.source_row,
            "price": (entry.price + Decimal("1")) if entry.price is not None else None,
            "unit": entry.price_unit,
            "observed_at": observed_at,
            "current_date": observed_at.date(),
            "today": Decimal("7.77") if idx == 0 else None,
            "today_reason": None if idx == 0 else "missing_reference_close",
            "source": "live" if idx == 0 else "cached_live",
            "quote_reason": None,
        }
        for idx, entry in enumerate(watchlist.entries)
    ]
    market_bundle = coordinator.markets_bundle()
    assert market_bundle is not None
    world = market_bundle.groups["Weltindizes"]
    first_quote = world.entries[0].quote
    markets_live = {
        "Weltindizes": {
            "entries": [
                {
                    "symbol": first_quote.item.symbol,
                    "price": first_quote.price + Decimal("10"),
                    "unit": None,
                    "observed_at": observed_at,
                    "current_date": observed_at.date(),
                    "today": Decimal("4.44"),
                    "today_reason": None,
                    "source": "live",
                    "quote_reason": None,
                }
            ],
            "breadth": markets.GroupBreadth(
                up=1, down=0, quoted=1, total=len(world.entries),
                best=first_quote.item.symbol, worst=first_quote.item.symbol,
            ),
        }
    }
    return {"depot": depot_live, "watchlist": watch_live, "markets": markets_live}


class FakeR2Client:
    """In-memory read-only S3 client modeling Cloudflare R2 under ``data/``."""

    def __init__(self, objects: dict[str, bytes], *, error_code: str = "NoSuchKey") -> None:
        """Start with a fixed set of synthetic R2 objects."""
        self._objects = dict(objects)
        self._error_code = error_code
        self.calls: list[tuple[str, str]] = []
        self.offline = False

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        """Record reads and return an in-memory object stream."""
        self.calls.append((Bucket, Key))
        if self.offline:
            raise ClientError(
                {"Error": {
                    "Code": "ServiceUnavailable",
                    "Message": f"https://synthetic-storage.example.test {Bucket} {Key} synthetic-object-name",
                }},
                "GetObject",
            )
        if Key not in self._objects:
            raise ClientError({"Error": {"Code": self._error_code}}, "GetObject")
        return {"Body": io.BytesIO(self._objects[Key])}

    def put_object(self, *args, **kwargs):
        """Fail if the read-only reader attempts to publish."""
        raise AssertionError("Snapshot reader must never write to R2")


def _r2_objects_from_dir(directory: Path) -> dict[str, bytes]:
    """Mirror the synthetic snapshot under the R2 data prefix."""
    return {
        f"data/{path.relative_to(directory).as_posix()}": path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


def _configure_local_dir(monkeypatch, directory: Path) -> None:
    """Configure AppTest for a loopback-only fixture."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PORTFOLIO_MODE", "local")
    monkeypatch.setenv("PORTFOLIO_SNAPSHOT_DIR", str(directory))
    original = st.get_option
    monkeypatch.setattr(
        st,
        "get_option",
        lambda key: "127.0.0.1" if key == "server.address" else original(key),
    )


# --- AC5: no streamlit import ----------------------------------------------------


def test_import_snapshot_source_leaves_streamlit_and_yfinance_out_of_sys_modules():
    """Check the reader's imports in a clean Python process."""
    code = (
        "import sys; "
        "import portfolio_dashboard.snapshot_source; "
        "assert 'streamlit' not in sys.modules, 'streamlit was imported'; "
        "assert 'yfinance' not in sys.modules, 'yfinance was imported'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


# --- config & r2 validation ------------------------------------------------------


def test_local_config_accepts_snapshot_dir_without_sheet_settings_and_demo_ignores_it():
    """Check that only local mode reads the snapshot directory setting."""
    cfg = load_config({"PORTFOLIO_MODE": "local", "PORTFOLIO_SNAPSHOT_DIR": "/synthetic/snap"})
    assert cfg.mode is Mode.LOCAL
    assert cfg.source.kind is SourceKind.SNAPSHOT
    assert cfg.snapshot_dir == "/synthetic/snap"
    assert "/synthetic/snap" not in repr(cfg)

    demo_cfg = load_config({"PORTFOLIO_MODE": "demo", "PORTFOLIO_SNAPSHOT_DIR": "/synthetic/snap"})
    assert demo_cfg.mode is Mode.DEMO
    assert demo_cfg.snapshot_dir is None

    with pytest.raises(ConfigurationError) as exc:
        load_config({"PORTFOLIO_MODE": "local", "PORTFOLIO_SNAPSHOT_DIR": "<SECRET_PATH>"})
    assert "PORTFOLIO_SNAPSHOT_DIR" in str(exc.value)
    assert "SECRET_PATH" not in str(exc.value)


def test_local_mode_without_snapshot_dir_stops_with_safe_message(monkeypatch):
    """Show the missing setting before trying to open a local snapshot."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PORTFOLIO_MODE", "local")
    original = st.get_option
    monkeypatch.setattr(
        st,
        "get_option",
        lambda key: "127.0.0.1" if key == "server.address" else original(key),
    )
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert [e.value for e in app.error] == ["Lokale Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR."]
    assert not app.radio


@pytest.mark.parametrize(
    "settings",
    [
        None,
        {},
        {"endpoint": "http://example.r2.cloudflarestorage.com", "bucket": "b", "access_key_id": "k", "secret_access_key": "s"},
        {"endpoint": "https://user@example.r2.cloudflarestorage.com", "bucket": "b", "access_key_id": "k", "secret_access_key": "s"},
        {"endpoint": "https://example.r2.cloudflarestorage.com?x=1", "bucket": "b", "access_key_id": "k", "secret_access_key": "s"},
        {"endpoint": "https://example.r2.cloudflarestorage.com", "bucket": "<BUCKET>", "access_key_id": "k", "secret_access_key": "s"},
        {"endpoint": "https://example.r2.cloudflarestorage.com", "bucket": "b", "access_key_id": "CHANGE_ME", "secret_access_key": "synthetic-secret"},
    ],
)
def test_validate_r2_settings_rejects_invalid_values_without_leaking_secrets(settings):
    """Keep invalid credential values out of the error message."""
    with pytest.raises(ConfigurationError) as exc:
        validate_r2_settings(settings)
    assert "synthetic-secret" not in str(exc.value)


def test_validate_r2_settings_hides_credentials_in_repr():
    """Keep credential values out of the configuration representation."""
    cfg = validate_r2_settings({
        "endpoint": "https://example.r2.cloudflarestorage.com",
        "bucket": "synthetic-bucket",
        "access_key_id": "synthetic-key-id",
        "secret_access_key": "synthetic-secret-key",
    })
    assert "synthetic-key-id" not in repr(cfg)
    assert "synthetic-secret-key" not in repr(cfg)


# --- caching, integrity & R2 source ----------------------------------------------


def test_manifest_cache_respects_60s_ttl_and_refresh_flag(tmp_path):
    """Refetch an expired or explicitly refreshed manifest."""
    snap = _copy_demo_snapshot(tmp_path)
    now = [datetime(2026, 10, 23, 13, 0, tzinfo=UTC)]
    reads = []

    def read_daily(name):
        """Record reads for cache assertions."""
        reads.append(name)
        return (snap / name).read_bytes() if (snap / name).is_file() else None

    source = SnapshotSource("dir", read_daily, lambda _: None, clock=lambda: now[0])
    source.read_manifest()
    now[0] += timedelta(seconds=59)
    source.read_manifest()
    assert reads == ["manifest.json"]

    now[0] += timedelta(seconds=2)
    source.read_manifest()
    assert reads == ["manifest.json", "manifest.json"]

    source.read_manifest(refresh=True)
    assert len(reads) == 3


def test_object_cache_evicts_least_recently_used_entry():
    """Keep recently read objects within the configured cache size."""
    reads = []

    def make_entry(payload: bytes) -> dict:
        """Produce the metadata for one synthetic object."""
        digest = hashlib.sha256(payload).hexdigest()
        return {"object": f"core-{digest[:12]}.sqlite.gz", "sha256": digest, "size": len(payload)}

    blobs = {
        "a": make_entry(b"payload-a"),
        "b": make_entry(b"payload-b"),
        "c": make_entry(b"payload-c"),
    }
    raw_by_name = {
        blobs["a"]["object"]: b"payload-a",
        blobs["b"]["object"]: b"payload-b",
        blobs["c"]["object"]: b"payload-c",
    }

    def read_daily(name):
        """Record reads for cache assertions."""
        reads.append(name)
        return raw_by_name[name]

    source = SnapshotSource("dir", read_daily, lambda _: None, max_entries=2)
    source.read_object(blobs["a"])
    source.read_object(blobs["b"])
    source.read_object(blobs["a"])  # refresh LRU order: b is now oldest
    source.read_object(blobs["c"])  # evicts b
    source.read_object(blobs["a"])  # cache hit
    assert reads == [blobs["a"]["object"], blobs["b"]["object"], blobs["c"]["object"]]
    source.read_object(blobs["b"])  # evicted earlier -> refetched
    assert len(reads) == 4


def test_cached_object_still_matches_manifest_metadata():
    """Reject revised metadata for a previously verified object name."""
    data = b"synthetic object"
    digest = hashlib.sha256(data).hexdigest()
    entry = {"object": f"core-{digest[:12]}.sqlite.gz", "sha256": digest, "size": len(data)}
    source = SnapshotSource("dir", lambda name: data, lambda name: None)
    assert source.read_object(entry) == data
    with pytest.raises(SnapshotError):
        source.read_object({**entry, "size": len(data) + 1})


def test_r2_source_reads_prefix_and_handles_missing_live_and_errors(tmp_path):
    """Exercise the R2 paths and both optional and required reads."""
    snap = _copy_demo_snapshot(tmp_path)
    client = FakeR2Client(_r2_objects_from_dir(snap))
    source = SnapshotSource.from_r2(client, "synthetic-bucket")
    coordinator = SnapshotCoordinator(source, clock=lambda: datetime(2026, 10, 23, 14, 0, tzinfo=UTC))

    bundle = coordinator.load()
    assert bundle.valuation.total_eur == Decimal("2000")
    assert ("synthetic-bucket", "data/manifest.json") in client.calls
    assert ("synthetic-bucket", "data/live/manifest.json") in client.calls
    assert coordinator.status().available

    forbidden = FakeR2Client({}, error_code="AccessDenied")
    with pytest.raises(SnapshotError, match="Snapshot fehlt"):
        SnapshotSource.from_r2(forbidden, "synthetic-bucket").read_manifest()


def test_r2_transport_failure_for_optional_live_manifest_keeps_the_daily_bundle(tmp_path, monkeypatch):
    """Keep the daily stand available if only the optional live read fails."""
    client = FakeR2Client(_r2_objects_from_dir(_copy_demo_snapshot(tmp_path)))
    get_object = client.get_object

    def offline(*, Bucket, Key):
        """Simulate an R2 endpoint failure for the live prefix."""
        if Key.startswith("data/live/"):
            raise EndpointConnectionError(endpoint_url="https://synthetic.example.invalid")
        return get_object(Bucket=Bucket, Key=Key)

    monkeypatch.setattr(client, "get_object", offline)
    coordinator = SnapshotCoordinator(SnapshotSource.from_r2(client, "synthetic-bucket"))
    assert coordinator.status().available
    assert coordinator.status().live_at is None
    assert coordinator.load().valuation.total_eur == Decimal("2000")


@pytest.mark.parametrize("retain", [True, False], ids=["hosted", "other"])
def test_only_the_hosted_app_pauses_after_a_failed_manifest_read(tmp_path, monkeypatch, retain):
    """AC2: the pause starts when the slow read ends; the other apps try again at once as before."""
    client = FakeR2Client(_r2_objects_from_dir(_copy_demo_snapshot(tmp_path)))
    get_object = client.get_object
    now = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    pause = timedelta(seconds=MANIFEST_TTL_SECONDS)

    def slow_failure(*, Bucket, Key):
        """Advance the clock while the storage does not answer."""
        nonlocal now
        if client.offline:
            now += pause
        return get_object(Bucket=Bucket, Key=Key)

    monkeypatch.setattr(client, "get_object", slow_failure)
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=retain)
    client.offline = True
    assert not coordinator.status().available
    assert client.calls == [("synthetic-bucket", "data/manifest.json")]

    client.offline = False
    assert coordinator.status(refresh=True).available is not retain
    assert (len(client.calls) == 1) is retain
    now += pause
    assert coordinator.status().available


@pytest.mark.parametrize("damage", ["live-manifest", "live-timestamp", "live-object", "analysis"])
def test_hosted_cold_start_shows_the_core_beside_a_broken_file(tmp_path, damage):
    """AC4/AC5: after a restart, one broken live or analysis file does not empty the dashboard."""
    snap = _copy_demo_snapshot(tmp_path)
    now = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    daily = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    live = _write_live_snapshot(snap, now, _build_live_payloads(daily, now))
    intact = _r2_objects_from_dir(snap)
    client = FakeR2Client(intact)
    logical, entry = next(
        (name, entry) for name, entry in _load_manifest(snap)["files"].items() if name.startswith("analysis/")
    )
    if damage == "live-manifest":
        client._objects["data/live/manifest.json"] = b"{"
    elif damage == "live-timestamp":
        client._objects["data/live/manifest.json"] = json.dumps(
            live | {"generated_at": "9999-12-31T23:59:59-01:00"}
        ).encode()
    elif damage == "live-object":
        del client._objects[f"data/live/{live['files']['watchlist']['object']}"]
    else:
        del client._objects[f"data/{entry['object']}"]
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=True)

    for _ in range(3):
        banner = coordinator.status()
        assert banner.available and banner.stale and REFRESH_FAILED_MESSAGE in banner.reason
        assert banner.live_at is None
    assert coordinator.load() == daily.load()
    company = logical.removeprefix("analysis/")
    assert bool(coordinator.analysis_results(company)) is (damage != "analysis")
    for path in ("data/manifest.json", "data/live/manifest.json"):
        assert client.calls.count(("synthetic-bucket", path)) == 1

    client._objects.update(intact)
    now += timedelta(seconds=MANIFEST_TTL_SECONDS)
    recovered = coordinator.status()
    assert recovered.live_at == datetime.fromisoformat(live["generated_at"]) and REFRESH_FAILED_MESSAGE not in (recovered.reason or "")
    assert coordinator.analysis_results(company)


@pytest.mark.parametrize("damage", ["missing-core", "timestamp"])
def test_hosted_cold_start_without_a_readable_core_recovers(tmp_path, damage):
    """AC4: without a readable core the app reports missing data instead of failing."""
    snap = _copy_demo_snapshot(tmp_path)
    now = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    intact = _r2_objects_from_dir(snap)
    client = FakeR2Client(intact)
    manifest = _load_manifest(snap)
    if damage == "missing-core":
        del client._objects[f"data/{manifest['files']['core']['object']}"]
    else:
        client._objects["data/manifest.json"] = json.dumps(
            manifest | {"generated_at": "9999-12-31T23:59:59-01:00"}
        ).encode()
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=True)
    first = coordinator.status()
    calls = len(client.calls)
    assert not first.available and first.reason == SNAPSHOT_UNAVAILABLE_MESSAGE
    assert coordinator.status() == first and len(client.calls) == calls

    client._objects.update(intact)
    now += timedelta(seconds=MANIFEST_TTL_SECONDS)
    assert coordinator.status().available


@pytest.mark.parametrize("bounded", [True, False])
def test_only_the_bounded_r2_client_gives_up_early(bounded):
    """Short limits belong to the hosted reader; request uploads keep the SDK defaults."""
    settings = snapshot_source.validate_r2_settings({
        "endpoint": "https://r2.example.invalid", "bucket": "unit-test-bucket",
        "access_key_id": "synthetic-key", "secret_access_key": "synthetic-secret",
    })
    config = snapshot_source._build_s3_client(settings, bounded=bounded).meta.config
    assert (config.connect_timeout, config.read_timeout) == ((2, 3) if bounded else (60, 60))
    assert (config.retries.get("total_max_attempts") == 2) is bounded


@pytest.mark.parametrize("damage", ["missing-core", "damaged-core", "missing-analysis", "invalid-analysis", "timestamp"])
def test_hosted_rejects_an_incomplete_daily_snapshot(tmp_path, damage):
    """AC5: neither a new core nor a changed manifest becomes visible until it is complete."""
    snap = _copy_demo_snapshot(tmp_path)
    original = _load_manifest(snap)
    generated_at = datetime.fromisoformat(original["generated_at"])
    now = generated_at
    pause = timedelta(seconds=MANIFEST_TTL_SECONDS)
    client = FakeR2Client(_r2_objects_from_dir(snap))
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=True)
    first = coordinator.status()
    previous = coordinator.load()

    updated = _rewrite_core(snap, lambda conn: conn.execute("DELETE FROM runs"))
    assert updated["files"]["core"]["object"] != original["files"]["core"]["object"]
    updated["generated_at"] = (generated_at + pause).isoformat()
    _write_manifest(snap, updated)
    candidate = _r2_objects_from_dir(snap)
    client._objects.update(candidate)
    core_path = f"data/{updated['files']['core']['object']}"
    logical, analysis = next((name, entry) for name, entry in updated["files"].items() if name != "core")
    if damage == "missing-core":
        del client._objects[core_path]
    elif damage == "damaged-core":
        client._objects[core_path] = b"corrupt"
    elif damage == "missing-analysis":
        updated["files"][logical] = {
            **analysis, "object": f"{logical}-{'0' * 12}.sqlite.gz", "sha256": "0" * 64,
        }
    elif damage == "invalid-analysis":
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(f"PRAGMA user_version={SNAPSHOT_SCHEMA}")
            data = gzip.compress(conn.serialize(), mtime=0)
        digest = hashlib.sha256(data).hexdigest()
        name = f"{logical}-{digest[:12]}.sqlite.gz"
        updated["files"][logical] = {"object": name, "sha256": digest, "size": len(data)}
        client._objects[f"data/{name}"] = data
    else:
        updated["generated_at"] = "9999-12-31T23:59:59-01:00"
    client._objects["data/manifest.json"] = json.dumps(updated).encode()

    now += pause
    warning = coordinator.status()
    assert warning.available and warning.stale
    assert REFRESH_FAILED_MESSAGE in warning.reason
    assert warning.version == first.version and warning.generated_at == generated_at
    assert coordinator.load() is previous
    calls = len(client.calls)
    client._objects.update(candidate)
    assert coordinator.status(refresh=True) == warning
    assert len(client.calls) == calls

    now += pause
    recovered = coordinator.status()
    assert recovered.available and not recovered.stale and recovered.reason is None
    assert recovered.generated_at == generated_at + pause
    assert recovered.version != first.version and coordinator.last_run is None


@pytest.mark.parametrize("failure", ["manifest", "missing-object", "invalid-overlay"])
def test_hosted_keeps_a_complete_live_overlay(tmp_path, monkeypatch, failure):
    """AC2/AC5: a failing live read preserves all previously applied areas."""
    snap = _copy_demo_snapshot(tmp_path)
    now = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    pause = timedelta(seconds=MANIFEST_TTL_SECONDS)
    baseline = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    _write_live_snapshot(snap, now, _build_live_payloads(baseline, now))
    client = FakeR2Client(_r2_objects_from_dir(snap))
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=True)
    first = coordinator.status()
    assert first.live_at == now
    previous = (coordinator.load(), coordinator.watchlist_bundle(), coordinator.markets_bundle())

    now += pause
    payloads = _build_live_payloads(baseline, now)
    if failure == "invalid-overlay":
        payloads["watchlist"] = {"not": "an overlay"}
    live = _write_live_snapshot(snap, now, payloads)
    candidate = _r2_objects_from_dir(snap)
    client._objects.update(candidate)
    if failure == "manifest":
        get_object = client.get_object

        def offline_live(*, Bucket, Key):
            """Fail storage access to the live manifest alone."""
            if Key == "data/live/manifest.json":
                client.calls.append((Bucket, Key))
                raise EndpointConnectionError(endpoint_url="https://synthetic-live.example.test")
            return get_object(Bucket=Bucket, Key=Key)

        monkeypatch.setattr(client, "get_object", offline_live)
    elif failure == "missing-object":
        del client._objects[f"data/live/{live['files']['watchlist']['object']}"]

    client.calls.clear()
    warning = coordinator.status()
    assert warning.available and warning.stale and REFRESH_FAILED_MESSAGE in warning.reason
    assert warning.version == first.version and warning.live_at == first.live_at
    assert (coordinator.load(), coordinator.watchlist_bundle(), coordinator.markets_bundle()) == previous
    for _ in range(100):
        assert coordinator.status(refresh=True) == warning
    for path in ("data/manifest.json", "data/live/manifest.json"):
        assert client.calls.count(("synthetic-bucket", path)) == 1


@pytest.mark.parametrize("location", ["manifest", "core", "live"])
def test_hosted_reports_unsupported_schema_and_invalidates_fallback(tmp_path, location):
    """AC6: compatibility errors block old data even if the next refresh is offline."""
    snap = _copy_demo_snapshot(tmp_path)
    now = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    pause = timedelta(seconds=MANIFEST_TTL_SECONDS)
    client = FakeR2Client(_r2_objects_from_dir(snap))
    source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now)
    coordinator = SnapshotCoordinator(source, clock=lambda: now, retain_snapshot=True)
    assert coordinator.status().available
    if location == "live":
        _write_live_snapshot(snap, now, {"depot": {}}, schema=SNAPSHOT_SCHEMA + 1)
    elif location == "core":
        manifest = _rewrite_core(snap, lambda conn: None, schema=SNAPSHOT_SCHEMA + 1)
        manifest["snapshot_schema"] = SNAPSHOT_SCHEMA
        _write_manifest(snap, manifest)
    else:
        manifest = _load_manifest(snap)
        manifest["snapshot_schema"] = SNAPSHOT_SCHEMA + 1
        _write_manifest(snap, manifest)
    client._objects.update(_r2_objects_from_dir(snap))

    now += pause
    mismatch = coordinator.status()
    assert not mismatch.available and mismatch.schema_mismatch
    assert mismatch.reason == SCHEMA_MISMATCH_MESSAGE
    assert coordinator.status(refresh=True) == mismatch
    with pytest.raises(SnapshotSchemaError):
        coordinator.load()

    now += pause
    client.offline = True
    assert not coordinator.status().available


def test_dir_source_rejects_symlink_and_corrupt_objects(tmp_path):
    """Report unsafe or damaged local snapshot objects."""
    snap = _copy_demo_snapshot(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (snap / "manifest.json").unlink()
    (snap / "manifest.json").symlink_to(outside)
    assert not SnapshotCoordinator(SnapshotSource.from_dir(snap)).status().available

    snap2 = _copy_demo_snapshot(tmp_path / "two")
    manifest = _load_manifest(snap2)
    core_path = snap2 / manifest["files"]["core"]["object"]
    core_path.write_bytes(b"corrupt-bytes")
    assert not SnapshotCoordinator(SnapshotSource.from_dir(snap2)).status().available


def test_build_r2_source_and_core_decode_use_no_temp_files(tmp_path, monkeypatch):
    """Open the downloaded core from memory."""
    import tempfile

    snap = _copy_demo_snapshot(tmp_path)
    client = FakeR2Client(_r2_objects_from_dir(snap))
    created = []
    monkeypatch.setattr(tempfile, "mkstemp", lambda *a, **kw: created.append(1))
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", lambda *a, **kw: created.append(1))

    import boto3

    monkeypatch.setattr(boto3, "client", lambda *a, **kw: client)
    source = snapshot_source.build_r2_source({
        "endpoint": "https://r2.example.invalid",
        "bucket": "unit-test-bucket",
        "access_key_id": "synthetic-key",
        "secret_access_key": "synthetic-secret",
    })
    bundle = SnapshotCoordinator(source).load()
    assert bundle.valuation.total_eur == Decimal("2000")
    assert created == []


def test_read_selection_and_missing_core_sections(tmp_path):
    """Serve stored selections and handle absent optional bundles."""
    snap = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    snapshot, mappings = coordinator.read_selection()
    assert len(snapshot.positions) == 2
    assert isinstance(mappings, dict)
    assert coordinator.watchlist_loader().read_selection().items
    markets_loader = coordinator.markets_loader()
    assert markets_loader.load_quotes("Unbekannt")[1] == ()
    assert markets_loader.load_index("Unbekannt") is None
    assert markets_loader.load_breadth("Weltindizes", "Unbekannt") is None

    _rewrite_core(snap, lambda conn: conn.execute("DELETE FROM results WHERE scope IN ('watchlist', 'markets')"))
    stripped = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert not stripped.watchlist_bundle().available
    assert stripped.markets_loader().load_quotes("Weltindizes")[1] == ()
    assert stripped.markets_loader().load_index("DAX") is None
    assert stripped.markets_loader().load_events(date(2026, 10, 23)) == ((), False)
    assert stripped.markets_loader().sessions() == ()
    assert stripped.markets_loader().load_breadth("Weltindizes", "Heute") is None


def test_the_performance_is_optional_and_decoded_only_on_request(tmp_path):
    """AC2 (#361): no row means missing; a broken row does not block the depot."""
    snap = _copy_demo_snapshot(tmp_path)
    stored = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    total = stored.load().valuation.total_eur
    assert stored.depot_performance().performance.value_eur.value == total
    assert stored.depot_performance().start is None

    def drop_start(conn):
        raw = conn.execute(
            "SELECT payload FROM results WHERE scope = 'depot' AND name = 'performance'"
        ).fetchone()[0]
        payload = json.loads(raw)
        payload.pop("start", None)
        conn.execute(
            "UPDATE results SET payload = ? WHERE scope = 'depot' AND name = 'performance'",
            (json.dumps(payload),),
        )

    _rewrite_core(snap, drop_start)
    without_start = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert without_start.depot_performance().start is None

    row = "results WHERE scope = 'depot' AND name = 'performance'"
    _rewrite_core(snap, lambda conn: conn.execute(f"DELETE FROM {row}"))
    missing = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert missing.load().valuation.total_eur == total
    assert missing.depot_performance() is None

    _rewrite_core(snap, lambda conn: conn.execute(
        "INSERT INTO results VALUES ('depot', '', 'performance', '2026-10-23', '{}')"))
    broken = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert broken.load().valuation.total_eur == total
    with pytest.raises(snapshot_source.SnapshotError):
        broken.depot_performance()


def test_the_risk_is_optional_and_decoded_only_on_request(tmp_path):
    """AC4 (#364): no row means missing; a broken row does not block the depot."""
    snap = _copy_demo_snapshot(tmp_path)
    stored = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    total = stored.load().valuation.total_eur
    assert stored.depot_risk().risk.value_eur.value > total  # plus the leverage product

    row = "results WHERE scope = 'depot' AND name = 'risk'"
    _rewrite_core(snap, lambda conn: conn.execute(f"DELETE FROM {row}"))
    missing = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert missing.load().valuation.total_eur == total
    assert missing.depot_risk() is None and missing.depot_performance() is not None

    _rewrite_core(snap, lambda conn: conn.execute(
        "INSERT INTO results VALUES ('depot', '', 'risk', '2026-10-23', '{}')"))
    broken = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert broken.load().valuation.total_eur == total
    with pytest.raises(snapshot_source.SnapshotError):
        broken.depot_risk()


# --- AC1: dir demo snapshot renders Depot, Watchlist, Märkte offline -------------


def test_dir_demo_snapshot_renders_depot_watchlist_and_markets_offline(tmp_path, monkeypatch):
    """Render all three areas from the directory with legacy loaders raising (AC1)."""
    from portfolio_dashboard import economic_calendar, market_overview
    from portfolio_dashboard.refresh import PortfolioRefreshCoordinator
    from portfolio_dashboard.watchlist_refresh import WatchlistRefreshCoordinator

    snap = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, snap)
    expected = SnapshotCoordinator(SnapshotSource.from_dir(snap)).load().valuation.total_eur

    def forbidden(*args, **kwargs):
        """Fail when the app attempts a legacy Sheet or Yahoo load."""
        raise AssertionError("Snapshot app attempted legacy Sheet or Yahoo fetch")

    monkeypatch.setattr(PortfolioRefreshCoordinator, "load", forbidden)
    monkeypatch.setattr(WatchlistRefreshCoordinator, "load", forbidden)
    monkeypatch.setattr(market_overview, "load_quotes", forbidden)
    monkeypatch.setattr(economic_calendar, "load_events", forbidden)

    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).options == [
        "Depot", "Watchlist", "Technik", "Fundamental", "Sentiment", "Märkte", "Handbuch",
    ]
    assert expected == Decimal("2000")
    assert app.metric[0].value == "2.000,00 EUR"
    assert any("Datenstand: 23.10.2026, 12:00 UTC" in w.value for w in app.warning)

    app.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    assert not app.exception and not app.error
    assert len(app.dataframe[0].value) == 6

    app.radio(key=AREA_RADIO_KEY).set_value("Märkte").run()
    assert not app.exception and not app.error
    assert any(m.label == "Im Plus" for m in app.metric)
    assert len(app.get("plotly_chart")) == 1

    # Opening an index detail also stays strictly on the stored snapshot.
    app.query_params[start_view.INDEX_PARAM] = "DAX"
    app.run()
    assert not app.exception and not app.error
    assert app.subheader[0].value == "DAX · Heute"


# --- AC2: live overlay newer vs older --------------------------------------------


def test_newer_live_file_updates_today_and_banner_while_older_is_ignored(tmp_path, monkeypatch):
    """Match Today values and the banner to the newest applicable data."""
    snap = _copy_demo_snapshot(tmp_path)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    daily_at = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    older_at = daily_at - timedelta(minutes=15)
    newer_at = daily_at + timedelta(minutes=15)

    payloads = _build_live_payloads(base_coord, older_at)
    _write_live_snapshot(snap, older_at, payloads)

    older_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert older_coord.status().effective_at == daily_at
    assert older_coord.load().valuation.total_eur == Decimal("2000")
    assert older_coord.load().performances_for("Kursentwicklung", "Heute")[0].percent == Decimal("1.25")
    assert older_coord.watchlist_bundle().entries[0].period("Heute").percent != Decimal("7.77")
    assert older_coord.markets_bundle().groups["Weltindizes"].entries[0].quote.percent("Heute") != Decimal("4.44")

    # Equal timestamp is also ignored.
    _write_live_snapshot(snap, daily_at, payloads)
    equal_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert equal_coord.status().effective_at == daily_at
    assert equal_coord.load().valuation.total_eur == Decimal("2000")

    # Newer live file updates Depot, Watchlist, Märkte and the banner timestamp.
    newer_payloads = _build_live_payloads(base_coord, newer_at)
    newer_payloads["watchlist"][1]["observed_at"] = newer_at - timedelta(minutes=15)
    _write_live_snapshot(snap, newer_at, newer_payloads)
    newer_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    banner = newer_coord.status()
    assert banner.effective_at == newer_at
    assert banner.message == "Datenstand: 23.10.2026, 12:15 UTC"
    depot = newer_coord.load()
    assert depot.valuation.total_eur == Decimal("2100")
    assert depot.performances_for("Kursentwicklung", "Heute")[0].percent == Decimal("9.50")
    assert depot.performances_for("Kursentwicklung", "Heute")[0].reference_date is None
    watchlist = newer_coord.watchlist_bundle()
    assert watchlist.entries[0].period("Heute").percent == Decimal("7.77")
    assert watchlist.entries[0].status is WatchlistEntryStatus.LIVE
    assert watchlist.entries[1].period("Heute").origin is WatchlistOrigin.NONE
    assert watchlist.entries[1].status is WatchlistEntryStatus.CACHED
    assert watchlist.entries[1].age_text == "vor 15 Min."
    assert watchlist.entries[0].period("Heute").reference_date is None
    world = newer_coord.markets_bundle().groups["Weltindizes"]
    assert world.entries[0].quote.percent("Heute") == Decimal("4.44")
    assert world.breadth["Heute"].up == 1
    live_breadth = newer_coord.markets_loader().load_breadth("Weltindizes", "Heute")
    assert live_breadth.quoted == 1
    assert live_breadth.best.percent("Heute") == Decimal("4.44")

    # Verify the change is visible in AppTest and updates on refresh.
    _configure_local_dir(monkeypatch, snap)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert app.metric[0].value == "2.100,00 EUR"
    assert app.metric[2].value == "+9,50 %"
    assert any("23.10.2026, 12:15 UTC" in item.value for item in (*app.caption, *app.warning))

    # The purchase returns are daily figures, so the values alongside them must
    # come from the same bundle.
    app.session_state[COURSE_PERIOD_KEY] = "Seit Kauf"
    app.run()
    assert not app.exception
    assert app.metric[0].value == "2.000,00 EUR"


def test_live_runs_reuse_the_decoded_core_without_keeping_older_live_values(tmp_path, monkeypatch):
    """Every live file is laid over the untouched daily core, which is decoded once per core file."""
    snap = _copy_demo_snapshot(tmp_path)
    now = datetime(2026, 10, 23, 12, 45, tzinfo=UTC)
    decoded = []
    decode_core = snapshot_source._decode_core
    monkeypatch.setattr(snapshot_source, "_decode_core", lambda data: decoded.append(1) or decode_core(data))
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: now)
    daily = coordinator.load(), coordinator.watchlist_bundle(), coordinator.markets_bundle()
    before = codec.encode(daily)
    payloads = _build_live_payloads(coordinator, now)

    _write_live_snapshot(snap, now - timedelta(minutes=30), payloads)
    assert coordinator.load(refresh=True).valuation.total_eur == Decimal("2100")
    assert coordinator.load(daily=True) is daily[0]
    # The next live file names no Watchlist, whose earlier live values must go.
    payloads["depot"]["total_eur"] = Decimal("2200")
    del payloads["watchlist"]
    _write_live_snapshot(snap, now - timedelta(minutes=15), payloads)
    assert coordinator.load(refresh=True).valuation.total_eur == Decimal("2200")
    fresh = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: now)
    fresh_state = fresh.load(), fresh.watchlist_bundle(), fresh.markets_bundle()
    state = coordinator.load(), coordinator.watchlist_bundle(), coordinator.markets_bundle()
    assert codec.encode(state) == codec.encode(fresh_state)
    assert state[1] == daily[1]
    assert codec.encode(daily) == before
    assert len(decoded) == 2  # once per coordinator

    _rewrite_core(snap, lambda conn: conn.execute("DELETE FROM runs"))
    assert coordinator.load(refresh=True).valuation.total_eur == Decimal("2000")
    assert coordinator.last_run is None and len(decoded) == 3


def test_a_broken_core_is_not_kept_as_decoded(tmp_path):
    """After an unreadable core the next request reads the file again."""
    snap = _copy_demo_snapshot(tmp_path)
    path = snap / _load_manifest(snap)["files"]["core"]["object"]
    intact = path.read_bytes()
    path.write_bytes(b"corrupt")
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    assert not coordinator.status().available
    path.write_bytes(intact)
    assert coordinator.status().available


def test_local_sources_keep_few_raw_files_and_r2_many(tmp_path):
    """Only files that are slow to fetch stay in memory beside their decoded content."""
    snap = _copy_demo_snapshot(tmp_path)
    coordinator = SnapshotCoordinator(source := SnapshotSource.from_dir(snap))
    keys = [name.removeprefix("analysis/") for name in _load_manifest(snap)["files"] if name != "core"]
    first = [coordinator.analysis_results(key) for key in keys]
    assert len(keys) == 4 and len(source._object_cache._entries) == 2
    assert all(coordinator.analysis_results(key) is texts for key, texts in zip(keys, first, strict=True))
    assert SnapshotSource.from_r2(None, "b")._object_cache._max_entries == 32


def test_live_file_without_reference_date_shows_none(tmp_path):
    """#290 AC3: live rows without ``reference_date`` still load and show no date."""
    snap = _copy_demo_snapshot(tmp_path)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    newer_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    _write_live_snapshot(snap, newer_at, _build_live_payloads(base_coord, newer_at))

    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    depot = coordinator.load()
    performances = depot.performances_for("Kursentwicklung", "Heute")
    assert performances[0].percent == Decimal("9.50")
    assert {row.reference_date for row in build_table_rows(depot.valuation, performances)} == {"n. v."}
    row = build_rows(coordinator.watchlist_bundle().entries, "Heute")[0]
    # The Watchlist marks every absent value, this date included, with a dash.
    assert (row.percent, row.reference_date) == (Decimal("7.77"), NO_VALUE)


def _assert_shows_daily_state(snap: Path, live_at: datetime) -> None:
    """Require the values and time stamp of the daily core in every area with live data."""
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: live_at)
    banner = coordinator.status()
    assert banner.available and banner.live_at is None
    assert banner.effective_at == datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    assert coordinator.load().valuation.total_eur == Decimal("2000")
    assert coordinator.watchlist_bundle().entries[0].period("Heute").percent != Decimal("7.77")
    assert coordinator.markets_bundle().groups["Weltindizes"].entries[0].quote.percent("Heute") != Decimal("4.44")


def test_live_state_of_another_core_is_ignored(tmp_path):
    """#291 AC2: live rows for core A must not land on the rows of the loaded core B."""
    snap = _copy_demo_snapshot(tmp_path)
    live_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: live_at)
    payloads = _build_live_payloads(coordinator, live_at)
    _write_live_snapshot(snap, live_at, payloads)
    assert coordinator.status(refresh=True).live_at == live_at

    _rewrite_core(snap, lambda conn: conn.execute("DELETE FROM snapshots"))
    _assert_shows_daily_state(snap, live_at)
    # The running app drops the live values too, and shows them again once they name core B.
    assert coordinator.status(refresh=True).live_at is None
    assert coordinator.load().valuation.total_eur == Decimal("2000")
    _write_live_snapshot(snap, live_at, payloads)
    assert coordinator.status(refresh=True).live_at == live_at
    assert coordinator.load().valuation.total_eur == Decimal("2100")


@pytest.mark.parametrize("schema", [SNAPSHOT_SCHEMA, SNAPSHOT_SCHEMA - 1])
@pytest.mark.parametrize("fields", [{}, {"core_sha256": None}, {"core_sha256": 5}])
def test_live_manifest_without_a_core_is_ignored(tmp_path, schema, fields):
    """#291 AC4: a live manifest of the previous version is no error and changes no value."""
    snap = _copy_demo_snapshot(tmp_path)
    live_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    payloads = _build_live_payloads(SnapshotCoordinator(SnapshotSource.from_dir(snap)), live_at)
    manifest = _write_live_snapshot(snap, live_at, payloads, schema=schema)
    del manifest["core_sha256"]
    (snap / "live" / "manifest.json").write_text(json.dumps(manifest | fields), encoding="utf-8")
    _assert_shows_daily_state(snap, live_at)


def test_malformed_live_reference_date_keeps_the_daily_state(tmp_path):
    """#290: an unreadable date discards the area overlay like any other malformed field."""
    snap = _copy_demo_snapshot(tmp_path)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    newer_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    payloads = _build_live_payloads(base_coord, newer_at)
    for item in (*payloads["depot"]["positions"], *payloads["watchlist"]):
        item["reference_date"] = "not-a-date"
    _write_live_snapshot(snap, newer_at, payloads)

    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert coordinator.load().valuation.total_eur == base_coord.load().valuation.total_eur
    assert coordinator.watchlist_bundle().entries == base_coord.watchlist_bundle().entries


def test_refresh_uses_one_manifest_for_banner_and_depot(tmp_path, monkeypatch):
    """Keep the rendered bundle on the version selected for the banner."""
    snap = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, snap)
    newer_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    payloads = _build_live_payloads(coordinator, newer_at)
    read = SnapshotSource.read_live_manifest

    def publish_after_read(self, *, refresh=False, strict=False):
        """Simulate publication while the app renders the previous version."""
        manifest = read(self, refresh=refresh, strict=strict)
        if refresh and manifest is None:
            _write_live_snapshot(snap, newer_at, payloads)
        return manifest

    monkeypatch.setattr(SnapshotSource, "read_live_manifest", publish_after_read)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.button(key=REFRESH_BUTTON_KEY).click().run()
    assert not app.exception
    assert app.warning[0].value.startswith("Datenstand: 23.10.2026, 12:00 UTC")
    assert app.metric[0].value == "2.000,00 EUR"

    app.button(key=REFRESH_BUTTON_KEY).click().run()
    assert app.warning[0].value.startswith("Datenstand: 23.10.2026, 12:15 UTC")
    assert app.metric[0].value == "2.100,00 EUR"


def test_live_object_can_recover_with_unchanged_manifest(tmp_path):
    """Retry a temporarily unavailable area and invalidate its cached UI bundle."""
    snap = _copy_demo_snapshot(tmp_path)
    newer_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    clock = [newer_at]
    coordinator = SnapshotCoordinator(
        SnapshotSource.from_dir(snap, clock=lambda: clock[0]), clock=lambda: clock[0]
    )
    manifest = _write_live_snapshot(
        snap, newer_at, _build_live_payloads(coordinator, newer_at)
    )
    watch_object = snap / "live" / manifest["files"]["watchlist"]["object"]
    content = watch_object.read_bytes()
    watch_object.unlink()
    before = coordinator.status(refresh=True)
    assert before.effective_at == newer_at
    assert coordinator.watchlist_bundle().entries[0].period("Heute").percent != Decimal("7.77")

    watch_object.write_bytes(content)
    clock[0] += timedelta(seconds=60)
    after = coordinator.status()
    assert after.effective_at == newer_at
    assert after.version != before.version
    assert coordinator.watchlist_bundle().entries[0].period("Heute").percent == Decimal("7.77")


def test_invalid_or_incompatible_live_manifest_is_ignored(tmp_path):
    """Keep the usable daily data when an optional live file fails."""
    snap = _copy_demo_snapshot(tmp_path)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    newer_at = datetime(2026, 10, 23, 12, 30, tzinfo=UTC)
    _write_live_snapshot(snap, newer_at, _build_live_payloads(base_coord, newer_at), schema=SNAPSHOT_SCHEMA - 2)
    coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert coord.status().effective_at == datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    assert coord.load().valuation.total_eur == Decimal("2000")

    # Corrupt live depot object keeps daily depot intact.
    manifest = _write_live_snapshot(snap, newer_at, _build_live_payloads(base_coord, newer_at))
    (snap / "live" / manifest["files"]["depot"]["object"]).write_bytes(b"broken")
    coord2 = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert coord2.load().valuation.total_eur == Decimal("2000")
    assert coord2.status().live_at == newer_at

    for area in ("watchlist", "markets"):
        (snap / "live" / manifest["files"][area]["object"]).unlink()
    coord3 = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    assert coord3.status().effective_at == datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


# --- AC3: snapshot_schema N-1 renders; N-2 shows mismatch note -------------------


def test_schema_n_minus_1_renders_and_n_minus_2_blocks_tabs(tmp_path, monkeypatch):
    """Render the previous schema and block the older schema in AppTest."""
    snap_ok = _copy_demo_snapshot(tmp_path / "n_minus_1")
    _rewrite_core(snap_ok, lambda conn: None, schema=SNAPSHOT_SCHEMA - 1)
    _configure_local_dir(monkeypatch, snap_ok)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == "Depot"
    assert app.metric[0].value == "2.000,00 EUR"

    snap_old = _copy_demo_snapshot(tmp_path / "n_minus_2")
    _rewrite_core(snap_old, lambda conn: None, schema=SNAPSHOT_SCHEMA - 2)
    _configure_local_dir(monkeypatch, snap_old)
    app_old = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app_old.exception
    assert [e.value for e in app_old.error] == [SCHEMA_MISMATCH_MESSAGE]
    assert not app_old.radio and not app_old.dataframe

    with pytest.raises(SnapshotSchemaError):
        SnapshotSource.from_dir(snap_old).read_manifest()


def test_market_sentiment_is_read_and_missing_in_the_previous_schema(tmp_path):
    """#345 AC3: a result without the ``sentiment`` field keeps the rest of the market view."""
    directory = _copy_demo_snapshot(tmp_path)
    current = SnapshotCoordinator(SnapshotSource.from_dir(directory)).markets_bundle()
    assert len(current.sentiment) == 6

    def drop_sentiment(conn):
        """Write the market bundle without the ``sentiment`` field."""
        where = "WHERE scope = 'markets' AND name = 'bundle'"
        payload = json.loads(conn.execute(f"SELECT payload FROM results {where}").fetchone()[0])
        del payload["sentiment"]
        conn.execute(f"UPDATE results SET payload = ? {where}", (json.dumps(payload),))

    _rewrite_core(directory, drop_sentiment, schema=SNAPSHOT_SCHEMA - 1)
    previous = SnapshotCoordinator(SnapshotSource.from_dir(directory)).markets_bundle()
    assert previous == replace(current, sentiment=())


@pytest.mark.parametrize("bad_schema", [SNAPSHOT_SCHEMA + 1, True, "1", None])
def test_other_unsupported_schemas_show_mismatch_message(tmp_path, bad_schema):
    """Use the compatibility message for unsupported schema values."""
    snap = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(snap)
    manifest["snapshot_schema"] = bad_schema
    _write_manifest(snap, manifest)
    banner = SnapshotCoordinator(SnapshotSource.from_dir(snap)).status()
    assert not banner.available and banner.schema_mismatch
    assert banner.message == SCHEMA_MISMATCH_MESSAGE


# --- AC4: trading-day staleness & failed runs ------------------------------------


def test_staleness_wednesday_30h_warns_but_monday_after_friday_does_not():
    # Wednesday 2026-12-16 14:00 CET, manifest 30 h old (Tuesday 08:00 CET).
    """Count trading days across weekdays, weekends and holidays."""
    wed_now = datetime(2026, 12, 16, 14, 0, tzinfo=BERLIN).astimezone(UTC)
    wed_gen = wed_now - timedelta(hours=30)
    assert trading_day_elapsed(wed_gen, wed_now) == timedelta(hours=30)
    assert is_snapshot_stale(wed_gen, wed_now)
    assert not is_snapshot_stale(wed_now - timedelta(hours=24), wed_now)

    # Monday 2026-12-14 08:00 CET after Friday 2026-12-11 23:15 CET run.
    mon_now = datetime(2026, 12, 14, 8, 0, tzinfo=BERLIN).astimezone(UTC)
    fri_gen = datetime(2026, 12, 11, 23, 15, tzinfo=BERLIN).astimezone(UTC)
    assert trading_day_elapsed(fri_gen, mon_now) == timedelta(hours=8, minutes=45)
    assert not is_snapshot_stale(fri_gen, mon_now)

    # Tuesday 2026-12-15 09:00 CET after Friday 23:15 CET (Monday's run missed).
    tue_now = datetime(2026, 12, 15, 9, 0, tzinfo=BERLIN).astimezone(UTC)
    assert is_snapshot_stale(fri_gen, tue_now)

    # Christmas weekend: both GER and NYQ are closed on Dec 25 (Fri), Dec 26 (Sat) and Dec 27 (Sun).
    thu_gen = datetime(2026, 12, 24, 23, 15, tzinfo=BERLIN).astimezone(UTC)
    after_christmas = datetime(2026, 12, 28, 9, 0, tzinfo=BERLIN).astimezone(UTC)
    assert not is_snapshot_stale(thu_gen, after_christmas)

    # Epoch-dated snapshot returns stale immediately without scanning decades.
    assert is_snapshot_stale(datetime(1970, 1, 1, tzinfo=UTC), wed_now)


def test_banner_reports_failed_daily_run_and_rechecks_staleness_on_clock_advance(tmp_path):
    """Recheck data age and surface a failed daily run recorded in the core."""
    snap = _copy_demo_snapshot(tmp_path)
    fri_gen = datetime(2026, 12, 11, 23, 15, tzinfo=BERLIN).astimezone(UTC)
    manifest = _load_manifest(snap)
    manifest["generated_at"] = fri_gen.isoformat()
    _write_manifest(snap, manifest)

    clock = [datetime(2026, 12, 14, 8, 0, tzinfo=BERLIN).astimezone(UTC)]
    coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: clock[0])
    monday_banner = coord.status()
    assert not monday_banner.stale and monday_banner.failed_run is None
    assert monday_banner.message == "Datenstand: 11.12.2026, 22:15 UTC"

    # The same cached manifest ages as the app clock advances.
    clock[0] = datetime(2026, 12, 16, 14, 0, tzinfo=BERLIN).astimezone(UTC)
    assert coord.status().stale
    manifest["generated_at"] = (clock[0] - timedelta(hours=30)).isoformat()
    _write_manifest(snap, manifest)
    wednesday = coord.status(refresh=True)
    assert wednesday.stale
    assert "Alter:" in wednesday.message and "älter als ein Handelstag" in wednesday.message

    # Failed daily run triggers the German failure reason even after a successful live run.
    manifest["generated_at"] = fri_gen.isoformat()
    _write_manifest(snap, manifest)
    _rewrite_core(
        snap,
        lambda conn: conn.executemany(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("r1", "daily", fri_gen.isoformat(), fri_gen.isoformat(), "failed", "0.1.0", "Abruf fehlgeschlagen."),
                ("r2", "live", (fri_gen + timedelta(minutes=30)).isoformat(), (fri_gen + timedelta(minutes=30)).isoformat(), "ok", "0.1.0", None),
            ],
        ),
    )
    failed_coord = SnapshotCoordinator(
        SnapshotSource.from_dir(snap),
        clock=lambda: datetime(2026, 12, 14, 8, 0, tzinfo=BERLIN).astimezone(UTC),
    )
    failed_banner = failed_coord.status()
    assert failed_banner.failed_run is not None
    assert "Letzter Tageslauf fehlgeschlagen" in failed_banner.message
    assert "Abruf fehlgeschlagen." in failed_banner.message


def test_banner_with_newer_live_and_stale_daily_names_both():
    """Show a newer live timestamp alongside the stale daily baseline."""
    daily_at = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
    live_at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    now = datetime(2026, 12, 16, 12, 5, tzinfo=UTC)
    daily_manifest = snapshot_source.SnapshotManifest(1, daily_at, "0.1.0", {}, "d")
    live_manifest = snapshot_source.SnapshotManifest(1, live_at, "0.1.0", {}, "l")
    banner = build_banner(daily_manifest, live_manifest, (), now)
    assert banner.stale and banner.effective_at == live_at
    assert "16.12.2026, 12:00 UTC" in banner.message
    assert "Tagesstand vom 15.12.2026, 02:00 UTC" in banner.message

    failed = RunStatus("live", "failed", live_at, live_at, "Timeout")
    live_fail = build_banner(daily_manifest, None, (failed,), daily_at + timedelta(hours=1))
    assert "Letzter Live-Lauf fehlgeschlagen (Timeout)" in live_fail.message


def test_venue_clocks_derives_open_break_closed_and_unknown_from_stored_sessions():
    """Resolve venue-local clock labels against the stored session windows."""
    berlin = ZoneInfo("Europe/Berlin")
    tokyo = ZoneInfo("Asia/Tokyo")
    d = date(2026, 12, 16)
    ger = markets.VenueSessions(
        "Frankfurt", "GER", "Europe/Berlin",
        {
            d: markets.TradingSession(
                datetime(2026, 12, 16, 9, 0, tzinfo=berlin),
                datetime(2026, 12, 16, 17, 30, tzinfo=berlin),
                None, None,
            ),
            date(2026, 12, 25): None,
        },
    )
    jpx = markets.VenueSessions(
        "Tokio", "JPX", "Asia/Tokyo",
        {
            d: markets.TradingSession(
                datetime(2026, 12, 16, 9, 0, tzinfo=tokyo),
                datetime(2026, 12, 16, 15, 30, tzinfo=tokyo),
                datetime(2026, 12, 16, 11, 30, tzinfo=tokyo),
                datetime(2026, 12, 16, 12, 30, tzinfo=tokyo),
            ),
        },
    )
    clocks = start_view.venue_clocks((ger, jpx), datetime(2026, 12, 16, 10, 0, tzinfo=berlin))
    assert [c.status for c in clocks] == ["offen", "geschlossen"]
    lunch = start_view.venue_clocks((jpx,), datetime(2026, 12, 16, 12, 0, tzinfo=tokyo))
    assert lunch[0].status == "Mittagspause"
    holiday = start_view.venue_clocks((ger,), datetime(2026, 12, 25, 10, 0, tzinfo=berlin))
    assert holiday[0].status == "geschlossen"
    unknown = start_view.venue_clocks((ger,), datetime(2026, 12, 20, 10, 0, tzinfo=berlin))
    assert unknown[0].status == "unbekannt"


def test_app_refreshes_watchlist_when_live_manifest_changes(tmp_path, monkeypatch):
    """Show new Watchlist values in an existing session."""
    snap = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, snap)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value("Watchlist").run()
    assert not app.exception
    before = app.session_state[WATCHLIST_BUNDLE_KEY]
    assert before.entries[0].period("Heute").percent != Decimal("7.77")

    newer_at = datetime(2026, 10, 23, 12, 45, tzinfo=UTC)
    _write_live_snapshot(snap, newer_at, _build_live_payloads(base_coord, newer_at))
    app.button(key=REFRESH_BUTTON_KEY).click().run()
    assert not app.exception
    after = app.session_state[WATCHLIST_BUNDLE_KEY]
    assert after.entries[0].period("Heute").percent == Decimal("7.77")


def test_source_times_match_across_dir_and_fake_r2_without_loading_analysis_objects(tmp_path):
    """AC1/AC4 (#466): local and fake R2 readers agree, ignore mtimes and skip analysis fetches."""
    from portfolio_dashboard.backend import export, store

    db_path = tmp_path / "master.sqlite"
    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct23_day = date(2026, 10, 23)
    oct28 = datetime(2026, 10, 28, 11, 59, tzinfo=UTC)
    oct28_day = date(2026, 10, 28)

    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", oct23, oct23, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("depot", "", "bundle", oct23_day, {"cash": "10"}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "depot", {"cash": "10"}, oct23))
        store.upsert_result(db, store.Result("markets", "", "bundle", oct23_day, {"fetched_at": oct23.isoformat()}))
        store.upsert_company(db, store.Company("AAA", "AAA", None, "AAA", "stock", "USD", "NMS", ("default",)))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct28_day, oct28, {"rows": 2}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct28_day, '{"v":2}'))

    snap_dir = tmp_path / "snapshot"
    export.export_from_path(db_path, snap_dir)
    # Shift filesystem mtime far into the future to confirm it is never consulted.
    future_epoch = datetime(2035, 1, 1, tzinfo=UTC).timestamp()
    for path in snap_dir.rglob("*"):
        if path.is_file():
            os.utime(path, (future_epoch, future_epoch))

    dir_source = SnapshotSource.from_dir(snap_dir)
    r2_client = FakeR2Client(_r2_objects_from_dir(snap_dir))
    r2_source = SnapshotSource.from_r2(r2_client, "synthetic-bucket")

    dir_manifest = dir_source.read_manifest()
    r2_manifest = r2_source.read_manifest()
    assert dir_manifest.source_times == r2_manifest.source_times
    assert dir_manifest.analysis_source_times == r2_manifest.analysis_source_times
    assert dir_manifest.source_times["depot"].oldest_at == oct23
    assert dir_manifest.source_times["depot"].newest_at == oct23
    assert dir_manifest.source_times["markets"].oldest_at == oct23
    assert "watchlist" not in dir_manifest.source_times
    assert dir_manifest.analysis_source_times["AAA"].oldest_at == oct28
    assert dir_manifest.analysis_source_times["AAA"].known_count == 1
    assert dir_manifest.analysis_source_times["AAA"].total_count == 1
    assert not any("analysis/" in key for _, key in r2_client.calls)

    # Also verify coordinator helpers read from manifest metadata without loading analysis objects.
    demo_dir = _copy_demo_snapshot(tmp_path / "demo_wrap")
    exported_manifest = _load_manifest(snap_dir)
    demo_manifest = _load_manifest(demo_dir)
    demo_manifest["source_times"] = exported_manifest["source_times"]
    demo_manifest["files"]["analysis/MSFT"]["source_time"] = exported_manifest["files"]["analysis/AAA"]["source_time"]
    _write_manifest(demo_dir, demo_manifest)

    dir_coord = SnapshotCoordinator(SnapshotSource.from_dir(demo_dir))
    r2_coord_client = FakeR2Client(_r2_objects_from_dir(demo_dir))
    r2_coord = SnapshotCoordinator(SnapshotSource.from_r2(r2_coord_client, "synthetic-bucket"))

    assert dir_coord.source_times == r2_coord.source_times
    assert dir_coord.source_time("depot") == r2_coord.source_time("depot")
    assert dir_coord.source_time("watchlist") is None
    assert dir_coord.analysis_source_time("MSFT") == r2_coord.analysis_source_time("MSFT")
    assert dir_coord.analysis_source_time("MSFT").oldest_at == oct28
    assert not any("analysis/" in key for _, key in r2_coord_client.calls)


def test_old_manifest_without_source_times_still_loads(tmp_path):
    """AC4 (#466): supported manifests lacking source_times remain readable."""
    snap_dir = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(snap_dir)
    assert "source_times" not in manifest

    coord = SnapshotCoordinator(SnapshotSource.from_dir(snap_dir))
    assert coord.status().available
    assert coord.source_times == {}
    assert coord.source_time("depot") is None
    assert coord.analysis_source_time("MSFT") is None


def test_parse_source_time_rejects_naive_inverted_partial_and_unknown_entries(tmp_path):
    """AC3 (#466): invalid optional source_time values never invent exact timestamps."""
    snap_dir = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(snap_dir)
    manifest["source_times"] = {
        "depot": {"oldest_at": "2026-10-23", "newest_at": "2026-10-23", "known_count": 5, "total_count": 1, "as_of": "2026-10-23"},
        "watchlist": {"oldest_at": "2026-10-28T12:00:00+00:00", "newest_at": "2026-10-23T12:00:00+00:00", "known_count": 2, "total_count": 2},
        "markets": {"oldest_at": "2026-10-23T12:00:00+00:00", "newest_at": None, "known_count": 1, "total_count": 1},
        "fundamentals": "not-a-mapping",
        "unknown_area": {"oldest_at": "2026-10-23T12:00:00+00:00", "newest_at": "2026-10-23T12:00:00+00:00", "known_count": 1, "total_count": 1},
    }
    _write_manifest(snap_dir, manifest)

    parsed = SnapshotSource.from_dir(snap_dir).read_manifest()
    assert set(parsed.source_times) == {"depot", "watchlist", "markets"}
    assert parsed.source_times["depot"] == snapshot_source.SourceTime(
        oldest_at=None, newest_at=None, known_count=0, total_count=1, as_of=date(2026, 10, 23),
    )
    assert parsed.source_times["watchlist"].oldest_at is None
    assert parsed.source_times["watchlist"].known_count == 0
    assert parsed.source_times["markets"].oldest_at is None
    assert parsed.source_times["markets"].known_count == 0


def test_company_only_export_keeps_depot_stale_until_depot_refreshes(tmp_path):
    """AC1/AC3/AC4 (#467): partial refresh and live overlay never clear a stale Depot."""
    from portfolio_dashboard.backend import export, store

    oct23 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    oct23_day = date(2026, 10, 23)
    oct28_1159 = datetime(2026, 10, 28, 11, 59, tzinfo=UTC)
    oct28_1200 = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    oct28_day = date(2026, 10, 28)

    db_path = tmp_path / "master.sqlite"
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("daily-1", "daily", oct23, oct23, "ok", "0.1.0"))
        store.upsert_result(db, store.Result("depot", "", "bundle", oct23_day, {"cash": "10"}))
        store.upsert_snapshot(db, store.Snapshot(oct23_day, "depot", {"cash": "10"}, oct23))
        store.upsert_result(db, store.Result("markets", "", "bundle", oct23_day, {"fetched_at": oct23.isoformat()}))
        store.upsert_company(db, store.Company("AAA", "AAA", None, "AAA", "stock", "USD", "NMS", ("default",)))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct23_day, oct23, {"rows": 2}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct23_day, '{"v":2}'))

    # Request-only company refresh updates analysis and manifest generated_at, not Depot.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_run(db, store.Run("req-1", "request", oct28_1159, oct28_1159, "ok", "0.1.0"))
        store.upsert_dataset(db, store.Dataset("AAA", "prices", oct28_day, oct28_1159, {"rows": 3}))
        store.upsert_result(db, store.Result("analysis", "AAA", "theme:1:default", oct28_day, '{"v":2}'))

    exported_dir = tmp_path / "exported"
    export.export_from_path(db_path, exported_dir)
    exported_manifest = _load_manifest(exported_dir)

    snap_dir = _copy_demo_snapshot(tmp_path / "snap")
    manifest = _load_manifest(snap_dir)
    manifest["generated_at"] = exported_manifest["generated_at"]
    manifest["source_times"] = exported_manifest["source_times"]
    _write_manifest(snap_dir, manifest)

    # At Wednesday 2026-10-28 12:00 UTC: Depot from Oct 23 noon is stale.
    coord = SnapshotCoordinator(SnapshotSource.from_dir(snap_dir), clock=lambda: oct28_1200)
    stale_banner = coord.status()
    assert stale_banner.stale is True
    assert stale_banner.depot_age_unknown is False
    assert stale_banner.source_time_fallback is False
    assert stale_banner.daily_at == oct23
    assert stale_banner.generated_at == oct28_1159
    assert stale_banner.effective_at == oct23
    assert "23.10.2026, 12:00 UTC" in stale_banner.message
    assert "23.10.2026, 12:00 UTC" in (stale_banner.reason or "")
    joined_areas = "\n".join(stale_banner.area_lines)
    for label in ("Depot:", "Watchlist: nicht enthalten", "Märkte:", "Fundamentaldaten:", "Analyse:", "Manifest erzeugt:"):
        assert label in joined_areas

    # Weekend boundary: Friday Oct 23 12:00 UTC checked Monday Oct 26 07:00 UTC (08:00 CET) stays fresh in UI.
    monday_morning = datetime(2026, 10, 26, 7, 0, tzinfo=UTC)
    monday_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap_dir), clock=lambda: monday_morning)
    assert monday_coord.status().stale is False

    # Newer live overlay keeps its own timestamp and cannot clear the stale Depot baseline.
    live_dir = snap_dir / "live"
    live_dir.mkdir()
    live_bytes = gzip.compress(b'{"total_eur": null, "positions": [], "groups": []}', mtime=0)
    live_sha = hashlib.sha256(live_bytes).hexdigest()
    live_obj = f"depot-{live_sha[:12]}.json.gz"
    (live_dir / live_obj).write_bytes(live_bytes)
    live_manifest = {
        "snapshot_schema": snapshot_source.SNAPSHOT_SCHEMA,
        "generated_at": oct28_1200.isoformat(),
        "core_sha256": manifest["files"]["core"]["sha256"],
        "files": {
            "depot": {
                "object": live_obj,
                "sha256": live_sha,
                "size": len(live_bytes),
            },
        },
    }
    (live_dir / "manifest.json").write_text(json.dumps(live_manifest), encoding="utf-8")
    live_banner = build_banner(
        SnapshotSource.from_dir(snap_dir).read_manifest(),
        SnapshotSource.from_dir(snap_dir).read_live_manifest(),
        (),
        oct28_1200,
    )
    assert live_banner.stale is True
    assert live_banner.live_at == oct28_1200
    assert live_banner.daily_at == oct23
    assert live_banner.effective_at == oct28_1200
    assert "28.10.2026, 12:00 UTC" in live_banner.message
    assert "23.10.2026, 12:00 UTC" in live_banner.message
    assert any(line.startswith("Live-Kurse: 28.10.2026, 12:00 UTC") for line in live_banner.area_lines)

    # An actual fresh Depot update clears the age warning.
    with closing(store.open_store(db_path)) as db, db:
        store.upsert_result(db, store.Result("depot", "", "bundle", oct28_day, {"cash": "12"}))
        store.upsert_snapshot(db, store.Snapshot(oct28_day, "depot", {"cash": "12"}, oct28_1159))
    refreshed_dir = tmp_path / "exported_fresh"
    export.export_from_path(db_path, refreshed_dir)
    manifest["source_times"] = _load_manifest(refreshed_dir)["source_times"]
    _write_manifest(snap_dir, manifest)
    fresh_banner = SnapshotCoordinator(SnapshotSource.from_dir(snap_dir), clock=lambda: oct28_1200).status()
    assert fresh_banner.stale is False
    assert fresh_banner.reason is None
    assert fresh_banner.daily_at == oct28_1159


def test_banner_identifies_unknown_depot_age_and_keeps_failed_run_notice(tmp_path):
    """AC2/AC4 (#467): modern manifests without valid Depot UTC time warn explicitly."""
    now = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    snap_dir = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(snap_dir)
    manifest["generated_at"] = (now - timedelta(minutes=1)).isoformat()
    manifest["source_times"] = {
        "depot": {"oldest_at": None, "newest_at": None, "known_count": 0, "total_count": 1, "as_of": "2026-10-23"},
    }
    _write_manifest(snap_dir, manifest)

    parsed = SnapshotSource.from_dir(snap_dir).read_manifest()
    failed = RunStatus("daily", "failed", now - timedelta(hours=1), now - timedelta(minutes=30), "Netzwerkfehler")
    banner = build_banner(parsed, None, (failed,), now)
    assert banner.stale is True
    assert banner.depot_age_unknown is True
    assert banner.daily_at is None
    assert banner.effective_at is None
    assert "Letzter Tageslauf fehlgeschlagen (Netzwerkfehler)" in (banner.reason or "")
    assert "Depot-Datenalter unbekannt" in (banner.reason or "")
    assert "23.10.2026" in (banner.reason or "")
    assert "unbekannt" in banner.message

    # Missing depot entry inside source_times is also flagged as unknown age.
    manifest["source_times"] = {}
    _write_manifest(snap_dir, manifest)
    missing_banner = build_banner(SnapshotSource.from_dir(snap_dir).read_manifest(), None, (), now)
    assert missing_banner.stale is True
    assert missing_banner.depot_age_unknown is True
    assert missing_banner.reason == "Depot-Datenalter unbekannt"


# --- #472: extracted pure live overlay module ------------------------------------


def test_import_snapshot_overlay_has_no_storage_network_provider_or_ui_access():
    """AC3 (#472): overlay module stays pure and preserves existing re-exports."""
    import ast

    source_path = Path(snapshot_overlay.__file__)
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    forbidden_imports = {
        "boto3", "botocore", "fastapi", "gspread", "gzip", "http", "io",
        "json", "os", "pathlib", "requests", "socket", "sqlite3", "streamlit",
        "threading", "urllib", "uvicorn", "yfinance", "zlib",
    }
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden_imports)
    called_names = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "open" not in called_names

    code = (
        "import sys, portfolio_dashboard.snapshot_overlay; "
        "blocked = {'streamlit', 'yfinance', 'boto3', 'botocore', 'gspread', 'fastapi', 'uvicorn'}; "
        "assert blocked.isdisjoint(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", code], check=True)

    assert snapshot_source._overlay_depot is snapshot_overlay._overlay_depot
    assert snapshot_source._overlay_watchlist is snapshot_overlay._overlay_watchlist
    assert snapshot_source._overlay_markets is snapshot_overlay._overlay_markets


@pytest.mark.parametrize(
    ("live_offset_minutes", "live_digest", "daily_digest", "expected"),
    [
        (15, "a" * 64, "a" * 64, True),
        (0, "a" * 64, "a" * 64, False),
        (-15, "a" * 64, "a" * 64, False),
        (15, "b" * 64, "a" * 64, False),
        (15, None, "a" * 64, False),
        (15, None, None, False),
    ],
)
def test_is_live_overlay_active_checks_recency_and_digest(
    live_offset_minutes, live_digest, daily_digest, expected
):
    """AC1 (#472): live overlay requires strictly newer timestamp and matching core digest."""
    daily_at = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    live_at = daily_at + timedelta(minutes=live_offset_minutes)
    assert is_live_overlay_active(daily_at, daily_digest, live_at, live_digest) is expected


def test_apply_live_overlays_tracks_applied_areas_and_retry_without_io(tmp_path):
    """AC1/AC2/AC3 (#472): direct overlay helper reports applied areas and retry needs."""
    snap = _copy_demo_snapshot(tmp_path)
    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    depot = base_coord.load()
    watchlist = base_coord.watchlist_bundle()
    markets_bundle = base_coord.markets_bundle()
    live_at = datetime(2026, 10, 23, 12, 15, tzinfo=UTC)
    payloads = {
        area: codec.encode(payload)
        for area, payload in _build_live_payloads(base_coord, live_at).items()
    }

    # All valid payloads apply cleanly with no retry required.
    ok = apply_live_overlays(
        depot,
        watchlist,
        markets_bundle,
        payloads,
        live_at,
        expected_areas=("depot", "watchlist", "markets"),
    )
    assert ok.applied == ("depot", "watchlist", "markets")
    assert ok.retry_needed is False
    assert ok.depot.valuation.total_eur == Decimal("2100")

    # A broken optional payload leaves that bundle untouched and requests retry.
    broken = apply_live_overlays(
        depot,
        watchlist,
        markets_bundle,
        {**payloads, "watchlist": {"not": "a list"}},
        live_at,
        expected_areas=("depot", "watchlist", "markets"),
    )
    assert broken.applied == ("depot", "markets")
    assert broken.retry_needed is True
    assert broken.watchlist is watchlist
    assert broken.depot.valuation.total_eur == Decimal("2100")

    # No usable payloads keeps every daily bundle object unchanged.
    empty = apply_live_overlays(
        depot,
        watchlist,
        markets_bundle,
        {"depot": None, "watchlist": None, "markets": None},
        live_at,
        expected_areas=("depot",),
    )
    assert empty.applied == ()
    assert empty.retry_needed is True
    assert empty.depot is depot
    assert empty.watchlist is watchlist
    assert empty.markets is markets_bundle


def test_fake_r2_live_overlay_valid_stale_digest_and_damaged_optional_object(tmp_path):
    """AC1/AC2/AC4 (#472): fake R2 exercises valid, stale, mismatched, damaged and old-baseline paths."""
    snap = _copy_demo_snapshot(tmp_path / "r2_src")
    daily_at = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    stale_at = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    older_at = daily_at - timedelta(minutes=15)
    newer_at = daily_at + timedelta(minutes=15)

    # Mark Depot source_time to Oct 23 while manifest generated_at stays Oct 23.
    manifest = _load_manifest(snap)
    manifest["source_times"] = {
        "depot": {
            "oldest_at": daily_at.isoformat(),
            "newest_at": daily_at.isoformat(),
            "known_count": 1,
            "total_count": 1,
        }
    }
    _write_manifest(snap, manifest)

    base_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap))
    payloads = _build_live_payloads(base_coord, newer_at)

    def make_r2_coordinator(now_box: list[datetime]) -> tuple[SnapshotCoordinator, FakeR2Client]:
        """Build a coordinator over a fresh FakeR2Client loaded from ``snap``."""
        client = FakeR2Client(_r2_objects_from_dir(snap))
        source = SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: now_box[0])
        return SnapshotCoordinator(source, clock=lambda: now_box[0]), client

    # 1. Valid newer live overlay matches the directory source.
    _write_live_snapshot(snap, newer_at, payloads)
    dir_coord = SnapshotCoordinator(SnapshotSource.from_dir(snap), clock=lambda: newer_at)
    r2_coord, _ = make_r2_coordinator([newer_at])
    assert r2_coord.status().live_at == newer_at
    assert r2_coord.load().valuation.total_eur == dir_coord.load().valuation.total_eur == Decimal("2100")
    assert r2_coord.watchlist_bundle().entries[0].period("Heute").percent == Decimal("7.77")
    assert r2_coord.markets_bundle().groups["Weltindizes"].entries[0].quote.percent("Heute") == Decimal("4.44")

    # 2. Stale (older and equal) live manifests leave daily data untouched.
    for ts in (older_at, daily_at):
        _write_live_snapshot(snap, ts, payloads)
        stale_coord, _ = make_r2_coordinator([newer_at])
        assert stale_coord.status().live_at is None
        assert stale_coord.load().valuation.total_eur == Decimal("2000")
        assert stale_coord.watchlist_bundle().entries[0].period("Heute").percent != Decimal("7.77")
        assert stale_coord.markets_bundle().groups["Weltindizes"].entries[0].quote.percent("Heute") != Decimal("4.44")

    # 3. Mismatched core_sha256 leaves daily data untouched.
    live_manifest = _write_live_snapshot(snap, newer_at, payloads)
    live_manifest["core_sha256"] = "0" * 64
    (snap / "live" / "manifest.json").write_text(json.dumps(live_manifest), encoding="utf-8")
    mismatch_coord, _ = make_r2_coordinator([newer_at])
    assert mismatch_coord.status().live_at is None
    assert mismatch_coord.load().valuation.total_eur == Decimal("2000")

    # 4. Damaged optional watchlist object keeps daily fallback and retries after TTL.
    live_manifest = _write_live_snapshot(snap, stale_at, _build_live_payloads(base_coord, stale_at))
    watch_key = f"data/live/{live_manifest['files']['watchlist']['object']}"
    objects = _r2_objects_from_dir(snap)
    intact_watch = objects[watch_key]
    objects[watch_key] = b"corrupt-bytes"
    clock = [stale_at]
    client = FakeR2Client(objects)
    retry_coord = SnapshotCoordinator(
        SnapshotSource.from_r2(client, "synthetic-bucket", clock=lambda: clock[0]),
        clock=lambda: clock[0],
    )
    before = retry_coord.status()
    assert before.live_at == stale_at
    # An old Depot baseline remains flagged even with a newer live overlay active.
    assert before.stale is True
    assert before.daily_at == daily_at
    assert retry_coord.load().valuation.total_eur == Decimal("2100")
    assert retry_coord.markets_bundle().groups["Weltindizes"].entries[0].quote.percent("Heute") == Decimal("4.44")
    assert retry_coord.watchlist_bundle().entries[0].period("Heute").percent != Decimal("7.77")

    client._objects[watch_key] = intact_watch
    clock[0] += timedelta(seconds=60)
    after = retry_coord.status()
    assert after.stale is True
    assert after.version != before.version
    assert retry_coord.watchlist_bundle().entries[0].period("Heute").percent == Decimal("7.77")
