"""Tests for the private SQLite analysis report repository (#539), synthetic data only."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

import portfolio_dashboard.analysis_report_store as store_mod
from portfolio_dashboard.analysis_report import (
    AvailableScenarios,
    ReportOrigin,
    ScenarioResult,
    UnavailableScenarios,
    bind_report,
    decode_report,
    encode_report,
)
from portfolio_dashboard.analysis_report_store import (
    APPLICATION_ID,
    DATABASE_FILENAME,
    MAX_PAGE_SIZE,
    SCHEMA_VERSION,
    AnalysisReportRepository,
    IdentityStatus,
    RemovalDecisionKind,
    ReplicaOpStatus,
    ReplicaOpType,
    ReportKeyLookup,
    ReportStoreError,
    SqliteAnalysisReportStore,
    VerifiedIdentity,
    WatchlistIntentStatus,
)

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "analysis_report_v1.example.json"
BASE_TIME = datetime(2026, 10, 31, 15, 0, 0, tzinfo=UTC)


class _FakeClock:
    """Deterministic UTC clock for expiry, backoff, ordering and reopen tests."""

    def __init__(self, start: datetime = BASE_TIME) -> None:
        self._now = start

    def __call__(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now += delta
        return self._now


class _SeqIds:
    """Deterministic opaque 32-hex ID generator."""

    def __init__(self, start: int = 1) -> None:
        self._next = start
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            value = self._next
            self._next += 1
        return f"{value:032x}"


def _sample_payload(
    *,
    run_id: str = "run-001",
    completed_at: str = "2026-10-31T14:25:00+00:00",
    symbol: str = "BSAG.DE",
    venue: str = "GER",
    currency: str = "EUR",
    isin: str | None = "DE0000000017",
    summary_text: str | None = None,
) -> dict[str, object]:
    """Return a mutable synthetic v1 report dictionary derived from the example fixture."""
    payload = copy.deepcopy(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
    payload["run_id"] = run_id
    payload["completed_at"] = completed_at
    payload["listing"]["symbol"] = symbol
    payload["listing"]["venue"] = venue
    payload["listing"]["currency"] = currency
    if isin is None:
        payload["listing"].pop("isin", None)
    else:
        payload["listing"]["isin"] = isin
    payload["metrics"]["last_close"]["unit"] = f"{currency}/share"
    if summary_text is not None:
        payload["summary"][0]["text"] = summary_text
    return payload


def _ingested(
    payload: dict[str, object],
    *,
    origin: ReportOrigin = ReportOrigin.WEB_ASSESSMENT,
    archived_at: datetime = BASE_TIME,
):
    """Decode and bind a synthetic report payload with server metadata."""
    return bind_report(decode_report(json.dumps(payload)), origin=origin, archived_at=archived_at)


def _available_scenarios(
    *,
    base: str = "140.2500",
    currency: str = "EUR",
    origin: str = "app-dcf-v2",
) -> AvailableScenarios:
    """Build a valid three-case DCF scenario revision with exact decimals."""
    unit = f"{currency}/share"
    return AvailableScenarios(
        origin=origin,
        as_of=datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        cautious=ScenarioResult(Decimal("110.10"), unit, ("dcf-rev-src",)),
        base=ScenarioResult(Decimal(base), unit, ("dcf-rev-src",)),
        optimistic=ScenarioResult(Decimal("175.80"), unit, ("dcf-rev-src",)),
        note="Synthetische spätere DCF-Revision.",
    )


def _raw_db(directory: Path) -> sqlite3.Connection:
    """Open the temporary test DB directly for integrity and content-absence assertions."""
    conn = sqlite3.connect(directory / DATABASE_FILENAME)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _make_store(
    directory: Path,
    *,
    clock: _FakeClock | None = None,
    ids: _SeqIds | None = None,
    **kwargs,
) -> SqliteAnalysisReportStore:
    """Construct a store handle over a temporary directory with deterministic defaults."""
    return SqliteAnalysisReportStore(
        directory,
        clock=clock or _FakeClock(),
        id_factory=ids or _SeqIds(),
        **kwargs,
    )


def _table_counts(directory: Path) -> dict[str, int]:
    """Count rows in every store table without mutating the database."""
    tables = (
        "report_keys",
        "report_records",
        "report_payloads",
        "report_identities",
        "report_dcf_revisions",
        "watchlist_intents",
        "replica_ops",
        "removal_decisions",
        "removal_decision_reports",
    )
    conn = _raw_db(directory)
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
    finally:
        conn.close()


@pytest.mark.parametrize("stage", ["after_report_record", "after_watchlist_intent", "after_replica_op"])
def test_ac1_forced_fault_rolls_back_and_retry_commits_once(tmp_path: Path, stage: str) -> None:
    """AC1: forced fault between report, intent and replica op leaves nothing; retry commits once."""
    db_dir = tmp_path / "reports"
    failing = _make_store(
        db_dir,
        failpoint=lambda hit: (_ for _ in ()).throw(RuntimeError("injected")) if hit == stage else None,
    )
    assert isinstance(failing, AnalysisReportRepository)
    entry = _ingested(_sample_payload(run_id="ac1-run"))

    with pytest.raises(RuntimeError, match="injected"):
        failing.save_report(entry)

    assert all(count == 0 for count in _table_counts(db_dir).values())

    healthy = _make_store(db_dir)
    saved = healthy.save_report(entry)
    assert saved.created is True
    assert saved.report.generation == 1
    assert saved.intent.status is WatchlistIntentStatus.PENDING
    assert saved.replica_op.op_type is ReplicaOpType.UPSERT
    assert saved.replica_op.status is ReplicaOpStatus.PENDING
    assert saved.replica_op.generation == 1
    assert saved.replica_op.report_id == saved.report.report_id

    counts = _table_counts(db_dir)
    assert counts["report_keys"] == 1
    assert counts["report_records"] == 1
    assert counts["report_payloads"] == 1
    assert counts["report_identities"] == 1
    assert counts["watchlist_intents"] == 1
    assert counts["replica_ops"] == 1

    # Verify strict private permissions and no legacy watchlist table.
    if os.name == "posix":
        assert stat.S_IMODE(db_dir.lstat().st_mode) == 0o700
        assert stat.S_IMODE((db_dir / DATABASE_FILENAME).lstat().st_mode) == 0o600
    conn = _raw_db(db_dir)
    try:
        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall()
        }
        assert "watchlist" not in names
        assert "scenario_versions" not in names
    finally:
        conn.close()


def test_ac2_parallel_delivery_conflict_and_independent_run(tmp_path: Path) -> None:
    """AC2: parallel identical delivery deduplicates; changed payload conflicts; new run adds row."""
    db_dir = tmp_path / "reports"
    payload_a = _sample_payload(run_id="same-run", completed_at="2026-10-31T14:25:00Z")
    # Reordered keys and explicit +00:00 normalize identically via decode_report/encode_report.
    payload_b = dict(reversed(list(_sample_payload(run_id="same-run", completed_at="2026-10-31T14:25:00+00:00").items())))
    ingested_a = _ingested(payload_a)
    ingested_b = _ingested(payload_b)

    barrier = threading.Barrier(2)
    results: list = []
    errors: list[BaseException] = []
    shared_ids = _SeqIds()

    def deliver(item):
        worker_store = _make_store(db_dir, ids=shared_ids)
        try:
            barrier.wait(timeout=5)
            results.append(worker_store.save_report(item))
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    t1 = threading.Thread(target=deliver, args=(ingested_a,))
    t2 = threading.Thread(target=deliver, args=(ingested_b,))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not errors
    assert len(results) == 2
    assert results[0].report.report_id == results[1].report.report_id
    assert sorted(item.created for item in results) == [False, True]
    counts = _table_counts(db_dir)
    assert counts["report_records"] == 1
    assert counts["watchlist_intents"] == 1
    assert counts["replica_ops"] == 1

    store = _make_store(db_dir, ids=shared_ids)
    changed = _sample_payload(run_id="same-run", summary_text="Geänderte synthetische Aussage.")
    with pytest.raises(ReportStoreError) as exc_info:
        store.save_report(_ingested(changed))
    assert exc_info.value.code == "conflict"

    # A different run_id or origin creates a second dated report even with identical metrics.
    second = store.save_report(_ingested(_sample_payload(run_id="second-run")))
    third = store.save_report(
        _ingested(_sample_payload(run_id="same-run"), origin=ReportOrigin.CLAUDE_IMPORT)
    )
    assert second.created is True
    assert third.created is True
    assert len({results[0].report.report_id, second.report.report_id, third.report.report_id}) == 3
    assert _table_counts(db_dir)["report_records"] == 3


def test_ac3_history_order_pagination_and_identity_distinction(tmp_path: Path) -> None:
    """AC3: sorts by analysis time desc, keeps older imports behind newer, preserves original source."""
    db_dir = tmp_path / "reports"
    clock = _FakeClock()
    store = _make_store(db_dir, clock=clock)

    newer = store.save_report(
        _ingested(
            _sample_payload(run_id="newer", completed_at="2026-11-02T10:00:00Z"),
            archived_at=datetime(2026, 11, 2, 10, 5, tzinfo=UTC),
        ),
        original_source="web_assessment:synthetic",
    )
    # Imported later, but older analysis time must not replace newer analysis at head.
    older = store.save_report(
        _ingested(
            _sample_payload(run_id="older", completed_at="2026-10-20T10:00:00Z"),
            origin=ReportOrigin.CLAUDE_IMPORT,
            archived_at=datetime(2026, 11, 3, 12, 0, tzinfo=UTC),
        ),
        original_source="claude_export:manual",
        verified_identity=VerifiedIdentity(
            instrument_id="inst-synth-bsag",
            source="registry:manual",
            verified_at=datetime(2026, 11, 3, 12, 1, tzinfo=UTC),
        ),
    )
    # Three reports with identical completed_at and archived_at test stable tie-breaking.
    same_ts = datetime(2026, 11, 1, 8, 0, tzinfo=UTC)
    ties = [
        store.save_report(
            _ingested(
                _sample_payload(run_id=f"tie-{idx}", completed_at=same_ts.isoformat()),
                archived_at=same_ts,
            )
        )
        for idx in range(3)
    ]

    # Even with an ISIN, omitted verified_identity must remain provisional.
    assert newer.report.identity.isin == "DE0000000017"
    assert newer.report.identity.status is IdentityStatus.PROVISIONAL
    assert newer.report.identity.original_source == "web_assessment:synthetic"
    assert older.report.identity.status is IdentityStatus.VERIFIED
    assert older.report.identity.original_source == "claude_export:manual"
    assert older.report.identity.verified_instrument_id == "inst-synth-bsag"

    page1 = store.list_history(limit=2)
    page2 = store.list_history(limit=2, cursor=page1.next_cursor)
    page3 = store.list_history(limit=2, cursor=page2.next_cursor)
    assert page3.next_cursor is None

    ordered_ids = [item.report_id for item in (*page1.items, *page2.items, *page3.items)]
    expected_ties = sorted(item.report.report_id for item in ties)
    assert ordered_ids == [newer.report.report_id, *expected_ties, older.report.report_id]

    provisional_only = store.list_history(identity_status=IdentityStatus.PROVISIONAL)
    verified_only = store.list_history(identity_status=IdentityStatus.VERIFIED)
    assert len(provisional_only.items) == 4
    assert [item.report_id for item in verified_only.items] == [older.report.report_id]
    assert store.list_history(symbol="MISSING.DE").items == ()

    for bad_limit in (0, -1, MAX_PAGE_SIZE + 1, True):
        with pytest.raises(ReportStoreError) as exc_info:
            store.list_history(limit=bad_limit)
        assert exc_info.value.code == "invalid_input"


def test_dcf_revisions_and_payload_immutability(tmp_path: Path) -> None:
    """DCF revisions attach append-only, preserve decimals, bump generation and supersede upserts."""
    db_dir = tmp_path / "reports"
    store = _make_store(db_dir)
    saved = store.save_report(_ingested(_sample_payload(run_id="dcf-host")))
    report_id = saved.report.report_id

    rev1, created1 = store.attach_dcf_revision(
        report_id,
        _available_scenarios(base="140.2500"),
        calculated_at=datetime(2026, 11, 1, 9, 5, tzinfo=UTC),
        idempotency_key="dcf-req-1",
    )
    assert created1 is True
    assert rev1.revision_number == 1
    assert rev1.generation == 2

    # Idempotent replay returns same revision without advancing generation.
    rev1_replay, created_replay = store.attach_dcf_revision(
        report_id,
        _available_scenarios(base="140.2500"),
        calculated_at=datetime(2026, 11, 1, 9, 5, tzinfo=UTC),
        idempotency_key="dcf-req-1",
    )
    assert created_replay is False
    assert rev1_replay == rev1

    with pytest.raises(ReportStoreError) as conflict_err:
        store.attach_dcf_revision(
            report_id,
            _available_scenarios(base="141.0000"),
            calculated_at=datetime(2026, 11, 1, 9, 5, tzinfo=UTC),
            idempotency_key="dcf-req-1",
        )
    assert conflict_err.value.code == "conflict"

    unavailable = UnavailableScenarios(origin="app-dcf-v2", reason="issuer_bank")
    rev2, created2 = store.attach_dcf_revision(
        report_id,
        unavailable,
        calculated_at=datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        idempotency_key="dcf-req-2",
    )
    assert created2 is True
    assert rev2.revision_number == 2
    assert rev2.generation == 3

    revisions = store.list_dcf_revisions(report_id)
    assert [item.revision_number for item in revisions] == [1, 2]
    loaded_rev1 = store.get_dcf_revision(report_id, 1)
    assert loaded_rev1 is not None
    assert isinstance(loaded_rev1.scenarios, AvailableScenarios)
    assert loaded_rev1.scenarios.base.value_per_share == Decimal("140.2500")
    assert format(loaded_rev1.scenarios.base.value_per_share, "f") == "140.2500"
    assert store.get_dcf_revision(report_id, 99) is None

    ops = store.list_replica_ops(report_id)
    assert [(op.generation, op.op_type, op.status, op.superseded_by_generation) for op in ops] == [
        (1, ReplicaOpType.UPSERT, ReplicaOpStatus.SUPERSEDED, 2),
        (2, ReplicaOpType.UPSERT, ReplicaOpStatus.SUPERSEDED, 3),
        (3, ReplicaOpType.UPSERT, ReplicaOpStatus.PENDING, None),
    ]

    conn = _raw_db(db_dir)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE report_payloads SET payload_json = '{}'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE report_dcf_revisions SET idempotency_key = 'tampered'")
    finally:
        conn.close()


def test_intent_lifecycle_lease_reclaim_and_constrained_transitions(tmp_path: Path) -> None:
    """Intents support claim/retry/lease-reclaim/finish and reject invalid SQL or API transitions."""
    db_dir = tmp_path / "reports"
    clock = _FakeClock()
    store = _make_store(db_dir, clock=clock, max_attempts=3)
    saved = store.save_report(_ingested(_sample_payload(run_id="intent-run")))
    intent_id = saved.intent.intent_id

    first_claim = store.claim_intent(lease_seconds=60)
    assert first_claim is not None and first_claim.attempts == 1
    assert store.claim_intent(lease_seconds=60) is None

    # Wrong token or short free-form error text fails safely.
    with pytest.raises(ReportStoreError) as bad_tok:
        store.retry_intent(intent_id, claim_token="0" * 32)
    assert bad_tok.value.code == "transition"
    with pytest.raises(ReportStoreError) as bad_code:
        store.retry_intent(intent_id, claim_token=first_claim.claim_token, error_code="raw secret text!")
    assert bad_code.value.code == "invalid_input"

    retried = store.retry_intent(
        intent_id,
        claim_token=first_claim.claim_token,
        retry_after_seconds=120,
        error_code="sheets_timeout",
    )
    assert retried.status is WatchlistIntentStatus.RETRYABLE
    assert retried.claim_token is None
    assert store.claim_intent() is None

    clock.advance(timedelta(seconds=120))
    second_claim = store.claim_intent(lease_seconds=60)
    assert second_claim is not None and second_claim.attempts == 2

    # Expired lease can be reclaimed with a new token; stale worker is rejected.
    clock.advance(timedelta(seconds=61))
    reclaimed = store.claim_intent(lease_seconds=60)
    assert reclaimed is not None and reclaimed.attempts == 3
    assert reclaimed.claim_token != second_claim.claim_token
    with pytest.raises(ReportStoreError) as stale_err:
        store.finish_intent(intent_id, claim_token=second_claim.claim_token)
    assert stale_err.value.code == "transition"

    done = store.finish_intent(intent_id, claim_token=reclaimed.claim_token)
    assert done.status is WatchlistIntentStatus.DONE
    with pytest.raises(ReportStoreError) as replay_err:
        store.finish_intent(intent_id, claim_token=reclaimed.claim_token)
    assert replay_err.value.code == "transition"

    # Trigger guards forbid rewinding terminal states or lowering generation.
    conn = _raw_db(db_dir)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE watchlist_intents SET status = 'pending', finished_at = NULL WHERE intent_id = ?",
                (intent_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE report_keys SET generation = 0 WHERE report_id = ?",
                (saved.report.report_id,),
            )
    finally:
        conn.close()


def test_lookup_report_key_distinguishes_absent_active_and_deleted(tmp_path: Path) -> None:
    """The key lookup returns an active report or a content-free result scoped by origin."""
    store = _make_store(tmp_path / "reports")
    origin = ReportOrigin.CLAUDE_IMPORT
    run_id = "lookup-key-test"
    assert store.lookup_report_key(origin, run_id) == ReportKeyLookup()
    saved = store.save_report(_ingested(_sample_payload(run_id=run_id), origin=origin))
    assert store.lookup_report_key(origin, run_id) == ReportKeyLookup(report=saved.report)
    assert store.get_report_by_key(origin, run_id) == saved.report

    store.delete_report(saved.report.report_id)
    assert store.lookup_report_key(origin, run_id) == ReportKeyLookup(deleted=True)
    assert store.get_report_by_key(origin, run_id) is None
    assert store.lookup_report_key(ReportOrigin.WEB_ASSESSMENT, run_id) == ReportKeyLookup()

    with pytest.raises(ReportStoreError) as invalid:
        store.lookup_report_key("claude_import", run_id)  # type: ignore[arg-type]
    assert invalid.value.code == "invalid_input"


def test_ac4_deletion_supersedes_uploads_cancels_intent_and_blocks_replay(tmp_path: Path) -> None:
    """AC4: delete removes report/revisions, queues content-free delete, cancels unsent work, preserves others."""
    db_dir = tmp_path / "reports"
    clock = _FakeClock()
    store = _make_store(db_dir, clock=clock)

    payload_a = _sample_payload(
        run_id="delete-me",
        symbol="DELA.DE",
        isin="DE0000000017",
        summary_text="Einzigartiger geheimer Löschtest-Inhalt 987654.",
    )
    payload_b = _sample_payload(run_id="keep-me", symbol="KEEP.DE", isin=None)
    rep_a = store.save_report(_ingested(payload_a))
    rep_b = store.save_report(_ingested(payload_b))
    id_a = rep_a.report.report_id
    id_b = rep_b.report.report_id

    store.attach_dcf_revision(
        id_a,
        _available_scenarios(base="99.99"),
        calculated_at=BASE_TIME + timedelta(minutes=10),
        idempotency_key="rev-a-1",
    )
    # Claim both A's stale R2 upload and A's unsent watchlist intent before deleting A.
    stale_upload = store.claim_replica_op(
        next(op.op_id for op in store.list_replica_ops(id_a) if op.status is ReplicaOpStatus.PENDING)
    )
    assert stale_upload is not None
    claimed_intent_a = store.claim_intent(rep_a.intent.intent_id)
    assert claimed_intent_a is not None

    # Finish B's watchlist intent so we verify existing membership survives deletion of A.
    claimed_intent_b = store.claim_intent(rep_b.intent.intent_id)
    assert claimed_intent_b is not None
    store.finish_intent(rep_b.intent.intent_id, claim_token=claimed_intent_b.claim_token)

    # A forced fault during delete rolls back every part of the deletion.
    faulting_store = _make_store(
        db_dir,
        clock=clock,
        failpoint=lambda hit: (_ for _ in ()).throw(RuntimeError("del-fault"))
        if hit == "after_intent_cancel"
        else None,
    )
    with pytest.raises(RuntimeError, match="del-fault"):
        faulting_store.delete_report(id_a)
    assert store.get_report(id_a) is not None
    assert len(store.list_dcf_revisions(id_a)) == 1

    deleted = store.delete_report(id_a)
    assert deleted.deleted is True
    assert deleted.generation == 3
    assert deleted.cancelled_intent is not None
    assert deleted.cancelled_intent.status is WatchlistIntentStatus.CANCELLED
    assert deleted.delete_op.op_type is ReplicaOpType.DELETE
    assert deleted.delete_op.generation == 3
    assert deleted.delete_op.status is ReplicaOpStatus.PENDING

    # Idempotent repeat returns deleted=False without enqueueing another delete op.
    repeated = store.delete_report(id_a)
    assert repeated.deleted is False
    assert repeated.delete_op.op_id == deleted.delete_op.op_id

    # Stale upload and in-flight intent workers are rejected after deletion.
    with pytest.raises(ReportStoreError) as stale_ack:
        store.finish_replica_op(stale_upload.op_id, claim_token=stale_upload.claim_token)
    assert stale_ack.value.code == "transition"
    with pytest.raises(ReportStoreError) as stale_finish:
        store.finish_intent(rep_a.intent.intent_id, claim_token=claimed_intent_a.claim_token)
    assert stale_finish.value.code == "transition"

    # Durable delete op itself cannot be superseded by raw SQL, and can be acked.
    conn = _raw_db(db_dir)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE replica_ops SET status = 'superseded', superseded_by_generation = 9, "
                "finished_at = '2026-11-01T00:00:00+00:00' WHERE op_id = ?",
                (deleted.delete_op.op_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE report_keys SET state = 'active', deleted_at = NULL WHERE report_id = ?",
                (id_a,),
            )
        assert conn.execute("SELECT COUNT(*) FROM report_records WHERE report_id = ?", (id_a,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM report_payloads WHERE report_id = ?", (id_a,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM report_identities WHERE report_id = ?", (id_a,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM report_dcf_revisions WHERE report_id = ?", (id_a,)).fetchone()[0] == 0
        # Ensure zero deleted content or listing data sits in surviving queue/marker tables.
        surviving_dump = json.dumps([
            [dict(row) for row in conn.execute(f"SELECT * FROM {table}").fetchall()]
            for table in ("report_keys", "watchlist_intents", "replica_ops")
        ])
        for forbidden_text in ("DELA.DE", "DE0000000017", "987654", "Beispiel Software"):
            assert forbidden_text not in surviving_dump
    finally:
        conn.close()

    delete_claim = store.claim_replica_op(deleted.delete_op.op_id)
    assert delete_claim is not None
    acked = store.finish_replica_op(delete_claim.op_id, claim_token=delete_claim.claim_token)
    assert acked.status is ReplicaOpStatus.ACKED

    # Replaying the deleted job or attaching a revision to it is blocked.
    with pytest.raises(ReportStoreError) as replay_err:
        store.save_report(_ingested(payload_a))
    assert replay_err.value.code == "deleted_replay"
    with pytest.raises(ReportStoreError) as rev_err:
        store.attach_dcf_revision(
            id_a,
            _available_scenarios(),
            calculated_at=BASE_TIME + timedelta(hours=1),
            idempotency_key="after-delete",
        )
    assert rev_err.value.code == "deleted_replay"

    # Unrelated report B and its completed watchlist membership remain intact.
    assert store.get_report(id_a) is None
    assert store.list_dcf_revisions(id_a) == ()
    assert store.get_report(id_b) is not None
    assert store.list_intents(id_b)[0].status is WatchlistIntentStatus.DONE


def test_removal_decision_keep_delete_and_conflict(tmp_path: Path) -> None:
    """Durable removal decisions bind exact membership loss keys and affected report IDs."""
    db_dir = tmp_path / "reports"
    store = _make_store(db_dir)
    rep1 = store.save_report(_ingested(_sample_payload(run_id="loss-1")))
    rep2 = store.save_report(_ingested(_sample_payload(run_id="loss-2")))
    id1, id2 = rep1.report.report_id, rep2.report.report_id

    kept, created = store.record_removal_decision("sheet-loss:evt-1", [id2, id1], RemovalDecisionKind.KEEP)
    assert created is True
    assert kept.affected_report_ids == tuple(sorted((id1, id2)))
    assert store.get_removal_decision("sheet-loss:evt-1") == kept
    assert store.get_report(id1) is not None

    # Identical replay (even reversed order) is idempotent; conflict is rejected.
    same, created_again = store.record_removal_decision("sheet-loss:evt-1", [id1, id2], RemovalDecisionKind.KEEP)
    assert created_again is False
    assert same == kept
    with pytest.raises(ReportStoreError) as conflict_err:
        store.record_removal_decision("sheet-loss:evt-1", [id1, id2], RemovalDecisionKind.DELETE)
    assert conflict_err.value.code == "conflict"

    # Delete decision deletes affected report atomically; failpoint rolls back both.
    failing = _make_store(
        db_dir,
        failpoint=lambda hit: (_ for _ in ()).throw(RuntimeError("rm-fault"))
        if hit == "after_removal_deletes"
        else None,
    )
    with pytest.raises(RuntimeError, match="rm-fault"):
        failing.record_removal_decision("sheet-loss:evt-2", [id1], RemovalDecisionKind.DELETE)
    assert store.get_removal_decision("sheet-loss:evt-2") is None
    assert store.get_report(id1) is not None

    decided, created_del = store.record_removal_decision("sheet-loss:evt-2", [id1], RemovalDecisionKind.DELETE)
    assert created_del is True
    assert decided.decision is RemovalDecisionKind.DELETE
    assert store.get_report(id1) is None
    assert store.get_report(id2) is not None

    conn = _raw_db(db_dir)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE removal_decisions SET decision = 'keep' WHERE decision_id = ?", (decided.decision_id,))
    finally:
        conn.close()


def test_ac5_reopen_after_25_hours_retains_history(tmp_path: Path) -> None:
    """AC5: reopening after 25 hours retains reports, revisions, intents and decisions."""
    db_dir = tmp_path / "reports"
    clock = _FakeClock()
    store1 = _make_store(db_dir, clock=clock)
    saved = store1.save_report(_ingested(_sample_payload(run_id="persist-25h")))
    store1.attach_dcf_revision(
        saved.report.report_id,
        _available_scenarios(),
        calculated_at=BASE_TIME + timedelta(minutes=5),
        idempotency_key="persist-rev-1",
    )
    store1.record_removal_decision("loss-keep-25h", [saved.report.report_id], RemovalDecisionKind.KEEP)

    clock.advance(timedelta(hours=25))
    store2 = _make_store(db_dir, clock=clock)
    loaded = store2.get_report(saved.report.report_id)
    assert loaded is not None
    assert encode_report(loaded.ingested.report) == encode_report(saved.report.ingested.report)
    assert len(store2.list_history().items) == 1
    assert len(store2.list_dcf_revisions(saved.report.report_id)) == 1
    assert store2.get_removal_decision("loss-keep-25h") is not None


@pytest.mark.parametrize("tamper", ["future_version", "bad_app_id", "extra_table", "version_zero", "corrupt_bytes"])
def test_ac5_unsupported_or_corrupt_schema_fails_without_truncation(tmp_path: Path, tamper: str) -> None:
    """AC5: unsupported version, foreign app ID, altered DDL or corrupt bytes fail without modifying the file."""
    db_dir = tmp_path / "reports"
    db_dir.mkdir(mode=0o700)
    db_path = db_dir / DATABASE_FILENAME

    if tamper == "corrupt_bytes":
        db_path.write_bytes(b"not-a-sqlite-database-at-all")
        expected_code = "corrupt"
    else:
        conn = sqlite3.connect(db_path)
        try:
            if tamper == "future_version":
                conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                conn.execute("PRAGMA user_version = 99")
            elif tamper == "bad_app_id":
                conn.execute("PRAGMA application_id = 123456")
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif tamper == "extra_table":
                store_mod._migrate_schema(conn, created=True)
                conn.execute("CREATE TABLE stray (id INTEGER PRIMARY KEY)")
            elif tamper == "version_zero":
                conn.execute("CREATE TABLE stray (id INTEGER PRIMARY KEY)")
            conn.commit()
        finally:
            conn.close()
        expected_code = "incompatible"

    db_path.chmod(0o600)
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    store = _make_store(db_dir)

    with pytest.raises(ReportStoreError) as read_err:
        store.list_history()
    assert read_err.value.code == expected_code
    with pytest.raises(ReportStoreError) as write_err:
        store.save_report(_ingested(_sample_payload(run_id="must-fail")))
    assert write_err.value.code == expected_code
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before


def test_disposable_migration_upgrade_preserves_rows_and_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upgrade a populated v1 disposable DB to v2, verify rollback, row preservation and constraints."""
    db_dir = tmp_path / "reports"
    db_dir.mkdir(mode=0o700)
    db_path = db_dir / DATABASE_FILENAME
    ids = _SeqIds()

    # Build a genuine populated schema v1 disposable database directly from SCHEMAS[1].
    v1_conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        v1_conn.execute("PRAGMA foreign_keys = ON")
        v1_conn.execute("BEGIN IMMEDIATE")
        for statement in store_mod.MIGRATIONS[1]:
            v1_conn.execute(statement)
        v1_conn.execute("PRAGMA user_version = 1")
        v1_conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        report_id = "1" * 32
        intent_id = "2" * 32
        op_id = "3" * 32
        decision_id = "4" * 32
        payload_json = encode_report(decode_report(json.dumps(_sample_payload(run_id="mig-v1"))))
        payload_sha = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        stamp = "2026-10-31T15:00:00+00:00"
        epoch_us = 1_793_458_800_000_000
        v1_conn.execute(
            "INSERT INTO report_keys VALUES (?, 'web_assessment', 'mig-v1', ?, 'active', 1, ?, NULL)",
            (report_id, payload_sha, stamp),
        )
        v1_conn.execute(
            "INSERT INTO report_records VALUES (?, 1, ?, ?, '2026-10-31', ?, ?)",
            (report_id, stamp, epoch_us, stamp, epoch_us),
        )
        v1_conn.execute(
            "INSERT INTO report_payloads VALUES (?, ?, ?)",
            (report_id, payload_json, payload_sha),
        )
        v1_conn.execute(
            "INSERT INTO report_identities VALUES (?, 'BSAG.DE', 'GER', 'EUR', 'DE0000000017', 'share', 'provisional', 'web_assessment', NULL, NULL, NULL)",
            (report_id,),
        )
        v1_conn.execute(
            "INSERT INTO watchlist_intents VALUES (?, ?, 'failed', 4, 5, NULL, NULL, NULL, ?, ?, 'sheet_unavailable', NULL, ?, ?)",
            (intent_id, report_id, stamp, epoch_us, stamp, stamp),
        )
        v1_conn.execute(
            "INSERT INTO replica_ops VALUES (?, ?, 1, 'upsert', 'pending', 0, 5, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL, ?, ?)",
            (op_id, report_id, stamp, epoch_us, stamp, stamp),
        )
        ids_sha = hashlib.sha256(json.dumps([report_id], separators=(",", ":")).encode("utf-8")).hexdigest()
        v1_conn.execute(
            "INSERT INTO removal_decisions VALUES (?, 'v1-loss-1', 'keep', ?, ?)",
            (decision_id, ids_sha, stamp),
        )
        v1_conn.execute(
            "INSERT INTO removal_decision_reports VALUES (?, ?)",
            (decision_id, report_id),
        )
        v1_conn.execute("COMMIT")
    finally:
        v1_conn.close()
    db_path.chmod(0o600)

    # Read-only access to an unmigrated v1 DB must fail closed without mutating it.
    reader = _make_store(db_dir, ids=ids)
    with pytest.raises(ReportStoreError) as ro_err:
        reader.get_report(report_id)
    assert ro_err.value.code == "incompatible"

    # Failed v2 migration must roll back atomically (including DROP/CREATE TRIGGER) leaving v1 intact.
    original_v2 = store_mod.MIGRATIONS[2]
    monkeypatch.setattr(
        store_mod,
        "MIGRATIONS",
        {**store_mod.MIGRATIONS, 2: (*original_v2, "INVALID SQL TO FORCE ROLLBACK")},
    )
    with pytest.raises(ReportStoreError):
        reader.save_report(_ingested(_sample_payload(run_id="mig-fail")))
    conn = _raw_db(db_dir)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM report_records").fetchone()[0] == 1
        # Original v1 trigger must still reject failed -> pending.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE watchlist_intents SET status = 'pending' WHERE intent_id = ?",
                (intent_id,),
            )
    finally:
        conn.close()

    # Valid v2 migration upgrades cleanly, preserves all v1 rows and enforces new constraints.
    monkeypatch.setattr(store_mod, "MIGRATIONS", {**store_mod.MIGRATIONS, 2: original_v2})
    reopened = _make_store(db_dir, ids=ids)
    second = reopened.save_report(_ingested(_sample_payload(run_id="mig-after-v2")))
    assert second.created is True
    assert reopened.get_report(report_id) is not None
    assert reopened.get_removal_decision("v1-loss-1") is not None
    assert len(reopened.list_history().items) == 2
    assert len(reopened.list_replica_ops(report_id)) == 1

    # v2 trigger permits explicit retry (failed -> pending) on preserved v1 intent.
    retried = reopened.request_intent_retry(intent_id)
    assert retried.status is WatchlistIntentStatus.PENDING

    conn = _raw_db(db_dir)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # FK + CHECK constraints on v2 tables.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO watchlist_sync_states VALUES (?, 'dispatched', NULL, 0, 1, NULL, NULL, NULL, NULL, 'reconcile', ?)",
                (intent_id, stamp),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO watchlist_sync_states VALUES (?, 'queued', 'not-sha256', 0, 0, NULL, NULL, NULL, NULL, 'none', ?)",
                (intent_id, stamp),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO watchlist_confirmed_memberships VALUES ('tuple:BAD', 'tuple', NULL, 'SYN.DE', 'GER', 'EUR', 'observed', 'present', ?, ?, '2026-10-31T15:01:00+00:00')",
                (stamp, stamp),
            )
        conn.execute(
            "INSERT INTO watchlist_confirmed_memberships VALUES ('isin:DE0000000017', 'isin', 'DE0000000017', 'BSAG.DE', 'GER', 'EUR', 'observed', 'absent', ?, ?, ?)",
            (stamp, stamp, stamp),
        )
        conn.execute(
            "INSERT INTO watchlist_removal_questions VALUES (?, 'loss-a', 'isin:DE0000000017', 'pending', ?, ?, NULL, NULL)",
            ("a" * 32, stamp, stamp),
        )
        # Partial unique index allows at most one pending question per identity_key.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO watchlist_removal_questions VALUES (?, 'loss-b', 'isin:DE0000000017', 'pending', ?, ?, NULL, NULL)",
                ("b" * 32, stamp, stamp),
            )
    finally:
        conn.close()


def test_ac5_forbidden_and_inaccessible_paths_fail_closed(tmp_path: Path) -> None:
    """AC5: forbidden locations, symlinks and loose permissions fail without creating a fallback DB."""
    repo_root = Path(__file__).resolve().parents[1]
    snapshot_dir = tmp_path / "snap"
    snapshot_dir.mkdir(mode=0o700)
    (snapshot_dir / "manifest.json").write_text("{}", encoding="utf-8")

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir(mode=0o700)
    (legacy_dir / "private.sqlite3").write_bytes(b"")

    forbidden_custom = tmp_path / "custom_inputs"
    bad_paths: list[tuple[str | Path, tuple[Path, ...], str]] = [
        ("", (), "path"),
        ("relative/reports", (), "path"),
        (Path("/tmp"), (), "path"),
        (repo_root / "reports", (), "path"),
        (repo_root / "src" / "portfolio_dashboard" / "web" / "static", (), "path"),
        (tmp_path / "public" / "reports", (), "path"),
        (tmp_path / "static" / "reports", (), "path"),
        (tmp_path / "adhoc" / "reports", (), "path"),
        (tmp_path / "master.sqlite.snapshot" / "reports", (), "path"),
        (snapshot_dir, (), "path"),
        (legacy_dir, (), "path"),
        (forbidden_custom / "nested", (forbidden_custom,), "path"),
        (forbidden_custom, (forbidden_custom / "child",), "path"),
        (tmp_path / "missing_parent" / "reports", (), "path"),
    ]
    for target, roots, expected in bad_paths:
        store = SqliteAnalysisReportStore(target, forbidden_roots=roots)
        with pytest.raises(ReportStoreError) as exc_info:
            store.list_history()
        assert exc_info.value.code == expected

    # Symlink directory, loose dir permissions, loose file permissions and hardlink must fail.
    real_dir = tmp_path / "real_reports"
    real_dir.mkdir(mode=0o700)
    link_dir = tmp_path / "link_reports"
    link_dir.symlink_to(real_dir)
    with pytest.raises(ReportStoreError) as sym_err:
        _make_store(link_dir).list_history()
    assert sym_err.value.code == "permissions"

    loose_dir = tmp_path / "loose_dir"
    loose_dir.mkdir()
    loose_dir.chmod(0o755)  # The umask (0077 in the nightly update) would narrow a mkdir mode.
    with pytest.raises(ReportStoreError) as dir_err:
        _make_store(loose_dir).list_history()
    assert dir_err.value.code == "permissions"

    store = _make_store(real_dir)
    store.save_report(_ingested(_sample_payload(run_id="perm-check")))
    db_file = real_dir / DATABASE_FILENAME
    db_file.chmod(0o644)
    with pytest.raises(ReportStoreError) as file_err:
        store.list_history()
    assert file_err.value.code == "permissions"
    db_file.chmod(0o600)

    hardlink = tmp_path / "hardlink.sqlite3"
    os.link(db_file, hardlink)
    with pytest.raises(ReportStoreError) as link_err:
        store.list_history()
    assert link_err.value.code == "permissions"
    hardlink.unlink()

    if os.name == "posix" and os.geteuid() != 0:
        locked_dir = tmp_path / "locked_dir"
        locked_dir.mkdir(mode=0o000)
        try:
            with pytest.raises(ReportStoreError) as locked_err:
                _make_store(locked_dir).list_history()
            assert locked_err.value.code == "permissions"
        finally:
            locked_dir.chmod(0o700)


def test_claim_skips_lease_exhausted_row_and_claims_next_due(tmp_path: Path) -> None:
    """An expired exhausted queue item is marked failed without starving later due items."""
    db_dir = tmp_path / "reports"
    clock = _FakeClock()
    store = _make_store(db_dir, clock=clock, max_attempts=1)
    first = store.save_report(_ingested(_sample_payload(run_id="exhaust-1")))
    clock.advance(timedelta(seconds=1))
    second = store.save_report(_ingested(_sample_payload(run_id="exhaust-2")))

    # Claim only the first intent/op and let its lease expire at max_attempts=1.
    claimed_intent = store.claim_intent(first.intent.intent_id, lease_seconds=60)
    claimed_op = store.claim_replica_op(first.replica_op.op_id, lease_seconds=60)
    assert claimed_intent is not None and claimed_op is not None
    clock.advance(timedelta(seconds=61))

    # A single unscoped claim must mark the first failed and immediately return the second.
    next_intent = store.claim_intent(lease_seconds=60)
    next_op = store.claim_replica_op(lease_seconds=60)
    assert next_intent is not None and next_intent.intent_id == second.intent.intent_id
    assert next_op is not None and next_op.op_id == second.replica_op.op_id

    first_intent = store.list_intents(first.report.report_id)[0]
    first_op = store.list_replica_ops(first.report.report_id)[0]
    assert first_intent.status is WatchlistIntentStatus.FAILED
    assert first_intent.last_error_code == "lease_exhausted"
    assert first_op.status is ReplicaOpStatus.FAILED
    assert first_op.last_error_code == "lease_exhausted"


def test_disposable_migration_v2_to_v3_preserves_rows_and_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrade a populated v2 disposable DB to v3, verify rollback, row preservation and constraints."""
    db_dir = tmp_path / "reports-v2"
    db_dir.mkdir(mode=0o700)
    db_path = db_dir / DATABASE_FILENAME
    ids = _SeqIds(start=100)

    v2_conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        v2_conn.execute("PRAGMA foreign_keys = ON")
        v2_conn.execute("BEGIN IMMEDIATE")
        for target in (1, 2):
            for statement in store_mod.MIGRATIONS[target]:
                v2_conn.execute(statement)
            v2_conn.execute(f"PRAGMA user_version = {target}")
        v2_conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        report_id = "a" * 32
        intent_id = "b" * 32
        op_id = "c" * 32
        payload_json = encode_report(decode_report(json.dumps(_sample_payload(run_id="mig-v2"))))
        payload_sha = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
        stamp = "2026-10-31T15:00:00+00:00"
        epoch_us = 1_793_458_800_000_000
        v2_conn.execute(
            "INSERT INTO report_keys VALUES (?, 'web_assessment', 'mig-v2', ?, 'active', 1, ?, NULL)",
            (report_id, payload_sha, stamp),
        )
        v2_conn.execute(
            "INSERT INTO report_records VALUES (?, 1, ?, ?, '2026-10-31', ?, ?)",
            (report_id, stamp, epoch_us, stamp, epoch_us),
        )
        v2_conn.execute(
            "INSERT INTO report_payloads VALUES (?, ?, ?)",
            (report_id, payload_json, payload_sha),
        )
        v2_conn.execute(
            "INSERT INTO report_identities VALUES (?, 'BSAG.DE', 'GER', 'EUR', 'DE0000000017', 'share', 'provisional', 'web_assessment', NULL, NULL, NULL)",
            (report_id,),
        )
        v2_conn.execute(
            "INSERT INTO watchlist_intents VALUES (?, ?, 'pending', 0, 5, NULL, NULL, NULL, ?, ?, NULL, NULL, ?, ?)",
            (intent_id, report_id, stamp, epoch_us, stamp, stamp),
        )
        v2_conn.execute(
            "INSERT INTO replica_ops VALUES (?, ?, 1, 'upsert', 'pending', 0, 5, NULL, NULL, NULL, ?, ?, NULL, NULL, NULL, ?, ?)",
            (op_id, report_id, stamp, epoch_us, stamp, stamp),
        )
        v2_conn.execute(
            "INSERT INTO watchlist_sync_states VALUES (?, 'queued', NULL, 0, 0, NULL, NULL, NULL, NULL, 'none', ?)",
            (intent_id, stamp),
        )
        v2_conn.execute("COMMIT")
    finally:
        v2_conn.close()
    db_path.chmod(0o600)

    # Read-only access to an unmigrated v2 DB fails closed without mutating it.
    reader = _make_store(db_dir, ids=ids)
    with pytest.raises(ReportStoreError) as ro_err:
        reader.get_report(report_id)
    assert ro_err.value.code == "incompatible"

    # Failed v3 migration rolls back atomically leaving user_version=2 and existing rows intact.
    original_v3 = store_mod.MIGRATIONS[3]
    monkeypatch.setattr(
        store_mod,
        "MIGRATIONS",
        {**store_mod.MIGRATIONS, 3: (*original_v3, "INVALID SQL TO FORCE ROLLBACK")},
    )
    with pytest.raises(ReportStoreError):
        reader.save_report(_ingested(_sample_payload(run_id="mig-v3-fail")))
    conn = _raw_db(db_dir)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM report_records").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM watchlist_sync_states").fetchone()[0] == 1
        assert conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'replica_tombstones'"
        ).fetchone() is None
    finally:
        conn.close()

    # Valid v3 migration preserves all v2 rows and enforces tombstone CHECK + trigger constraints.
    monkeypatch.setattr(store_mod, "MIGRATIONS", {**store_mod.MIGRATIONS, 3: original_v3})
    reopened = _make_store(db_dir, ids=ids)
    after = reopened.save_report(_ingested(_sample_payload(run_id="mig-after-v3")))
    assert after.created is True
    assert reopened.get_report(report_id) is not None
    assert len(reopened.list_watchlist_sync_states()) == 1
    assert len(reopened.list_replica_ops(report_id)) == 1
    assert len(reopened.list_history().items) == 2

    tomb_id = "d" * 32
    assert reopened.restore_deletion_marker(
        report_id=tomb_id,
        generation=2,
        deleted_at=BASE_TIME,
    ) is True
    assert reopened.has_tombstone(tomb_id) == 2

    conn = _raw_db(db_dir)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO replica_tombstones VALUES ('not-hex', 2, ?)", (stamp,)
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO replica_tombstones VALUES (?, 1, ?)", ("e" * 32, stamp)
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE replica_tombstones SET generation = 1 WHERE report_id = ?",
                (tomb_id,),
            )
    finally:
        conn.close()


def test_is_empty_for_restore_checks_v2_watchlist_tables(tmp_path: Path) -> None:
    """is_empty_for_restore() must return False when v2 watchlist tables contain rows."""
    db_dir = tmp_path / "restore-check"
    store = _make_store(db_dir, ids=_SeqIds(start=200))
    assert store.is_empty_for_restore() is True

    # Trigger schema creation on the disposable DB without inserting any report rows.
    conn = _raw_db(db_dir) if (db_dir / DATABASE_FILENAME).exists() else None
    if conn is None:
        store.restore_deletion_marker(report_id="a" * 32, generation=2, deleted_at=BASE_TIME)
        conn = _raw_db(db_dir)
        conn.execute("DELETE FROM replica_tombstones")
        conn.commit()
    try:
        assert store.is_empty_for_restore() is True
        conn.execute(
            "INSERT INTO watchlist_confirmed_memberships VALUES "
            "('isin:DE0000000017', 'isin', 'DE0000000017', NULL, NULL, NULL, "
            "'observed', 'present', ?, ?, NULL)",
            ("2026-10-31T15:00:00+00:00", "2026-10-31T15:00:00+00:00"),
        )
        conn.commit()
        assert store.is_empty_for_restore() is False

        conn.execute(
            "INSERT INTO watchlist_removal_questions VALUES "
            "(?, 'loss-1', 'isin:DE0000000017', 'pending', ?, ?, NULL, NULL)",
            ("b" * 32, "2026-10-31T15:05:00+00:00", "2026-10-31T15:05:00+00:00"),
        )
        conn.commit()
        assert store.is_empty_for_restore() is False

        conn.execute("DELETE FROM watchlist_removal_questions")
        conn.execute("DELETE FROM watchlist_confirmed_memberships")
        conn.commit()
        assert store.is_empty_for_restore() is True
    finally:
        conn.close()


def test_v4_deferrals_retryable_and_checked_mutations(tmp_path: Path) -> None:
    """v4 persists removal deferrals, allows retryable->pending and checks versions atomically."""
    store = _make_store(tmp_path)
    saved = store.save_report(_ingested(_sample_payload(run_id="v4-run-1")))
    rid = saved.report.report_id
    intent_id = saved.intent.intent_id

    # retryable -> pending works with v4 trigger.
    claimed = store.claim_intent(intent_id)
    assert claimed is not None and claimed.claim_token is not None
    retried = store.retry_intent(intent_id, claim_token=claimed.claim_token, error_code="sheet_timeout")
    assert retried.status is WatchlistIntentStatus.RETRYABLE
    requeued = store.request_intent_retry(intent_id)
    assert requeued.status is WatchlistIntentStatus.PENDING

    # Deferral persists across reopen and clears when membership observation invalidates question.
    store.apply_membership_observation(
        present=(("isin:DE0000000017", "isin", "DE0000000017", "BSAG.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=BASE_TIME,
    )
    store.apply_membership_observation(
        present=(),
        absent_keys=("isin:DE0000000017",),
        observed_at=BASE_TIME + timedelta(hours=1),
    )
    questions = store.list_removal_questions()
    assert len(questions) == 1
    deferred = store.defer_removal_question(questions[0].question_id)
    assert deferred.dismissed_at is not None
    reopened = _make_store(tmp_path)
    assert reopened.list_removal_questions()[0].dismissed_at is not None
    reopened.apply_membership_observation(
        present=(("isin:DE0000000017", "isin", "DE0000000017", "BSAG.DE", "GER", "EUR"),),
        absent_keys=(),
        observed_at=BASE_TIME + timedelta(hours=2),
    )
    assert reopened.list_removal_questions()[0].dismissed_at is None
    with pytest.raises(ReportStoreError) as exc:
        reopened.request_intent_retry(intent_id, expected_generation=99)
    assert exc.value.code == "stale_version"
    with pytest.raises(ReportStoreError) as exc:
        reopened.request_intent_retry(
            intent_id,
            expected_generation=1,
            expected_status=WatchlistIntentStatus.FAILED,
        )
    assert exc.value.code == "conflict"
    with pytest.raises(ReportStoreError) as exc:
        reopened.cancel_intent(intent_id, expected_generation=99)
    assert exc.value.code == "stale_version"

    verified = VerifiedIdentity(
        instrument_id="DE0000000017",
        source="instrumente",
        verified_at=BASE_TIME + timedelta(hours=3),
    )
    updated_report, _, _ = reopened.associate_verified_instrument(
        rid,
        expected_generation=1,
        verified_identity=verified,
    )
    assert updated_report.generation == 2
    other_verified = VerifiedIdentity(
        instrument_id="DE0000000099",
        source="instrumente",
        verified_at=BASE_TIME + timedelta(hours=4),
    )
    with pytest.raises(ReportStoreError) as exc:
        reopened.associate_verified_instrument(
            rid,
            expected_generation=2,
            verified_identity=other_verified,
        )
    assert exc.value.code == "conflict"

    with pytest.raises(ReportStoreError) as exc:
        reopened.delete_report_if_version(rid, 99)
    assert exc.value.code == "stale_version"
    deleted = reopened.delete_report_if_version(rid, 2)
    assert deleted.deleted is True
    with pytest.raises(ReportStoreError) as exc:
        reopened.delete_report_if_version(rid, 3)
    assert exc.value.code == "not_found"


def test_store_imports_without_ui_cloud_or_network() -> None:
    """Repository module stays isolated from UI, provider, Google, boto3 and sockets."""
    code = """
import importlib.abc
import socket
import sys

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in {'streamlit', 'fastapi', 'pandas', 'plotly', 'yfinance', 'boto3', 'google'}:
            raise AssertionError(f'Forbidden import: {fullname}')

sys.meta_path.insert(0, Blocker())
socket.socket = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('No network allowed'))
import portfolio_dashboard.analysis_report_store as mod
assert mod.SCHEMA_VERSION == 4
"""
    subprocess.run([sys.executable, "-c", code], check=True)
