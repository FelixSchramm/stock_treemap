"""Offline tests for bounded watchlist intent delivery and reconciliation (#545).

Uses temporary SQLite stores, synthetic reports, fake Sheets sessions and an
injectable UTC clock; pytest blocks IP sockets throughout. Covers AC1-AC5,
parallel drainers, lost acknowledgements, bounded backoff (1/5/30 min + pause),
clock jumps, revoked credentials, manual removal, reordering, reappearance,
partial reads, privacy of status/logs and independent CLI execution.
"""

from __future__ import annotations

import copy
import json
import logging
import subprocess
import sys
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from requests.exceptions import Timeout

from portfolio_dashboard.analysis_report import ReportOrigin, bind_report, decode_report
from portfolio_dashboard.analysis_report_store import (
    MembershipOrigin,
    MembershipState,
    RemovalDecisionKind,
    RemovalQuestionStatus,
    ReportStoreError,
    SqliteAnalysisReportStore,
    WatchlistIntentStatus,
    WatchlistRecoveryAction,
    WatchlistSyncPhase,
)
from portfolio_dashboard.backend import __main__ as backend_main
from portfolio_dashboard.backend.daily import _observe_watchlist_safely
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.journal_db import backup, open_journal
from portfolio_dashboard.journal_db.bookings import JournalRepository
from portfolio_dashboard.journal_db_watchlist import DatabaseWatchlistMembershipWriter
from portfolio_dashboard.models import (
    DataWarning,
    InstrumentType,
    Provenance,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_tables import INSTRUMENT_COLUMNS, InstrumentRecord
from portfolio_dashboard.watchlist_identity import ResolutionAction
from portfolio_dashboard.watchlist_quotes import WatchlistBundle
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    OPTIONAL_HEADERS,
    WatchlistItem,
    WatchlistMapping,
    WatchlistRowStatus,
    WatchlistSnapshot,
)
from portfolio_dashboard.watchlist_sync import (
    RETRY_BACKOFF_SECONDS,
    cancel_watchlist_intent,
    drain_from_environ,
    drain_watchlist_intents,
    get_watchlist_sync_status,
    identity_digest,
    observe_watchlist_membership,
    retry_watchlist_intent,
    stable_identity_key,
)
from portfolio_dashboard.watchlist_writer import (
    FakeSheetsSession,
    FakeWatchlistMembershipWriter,
    MembershipWriteRequest,
    MembershipWriteResult,
    MembershipWriteStatus,
    SheetsWatchlistMembershipWriter,
    SqliteTupleAssociationStore,
    TupleAssociationState,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    _FakeHttpResponse,
    cell_empty,
    cell_value,
)

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "analysis_report_v1.example.json"
BASE_TIME = datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
SHEET_ID = "synthetic-sync-workbook"
OWNER_REF = compute_owner_ref("https://issuer.example.invalid", "owner-sub-sync")
WL_RANGE = "'Watchlist'!A1:K10"
WL_HEADERS = (*BASIC_HEADERS, *OPTIONAL_HEADERS)
ISIN_1 = "DE0000000017"
SYMBOL_1 = "BSAG.DE"
SECRET_SUMMARY_TOKEN = "PRIVATE-SYNTHETIC-SENTINEL-TEXT-999"


class _FakeClock:
    """Deterministic aware UTC clock supporting forward and backward jumps."""

    def __init__(self, start: datetime = BASE_TIME) -> None:
        self._now = start

    def __call__(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now += delta
        return self._now

    def set(self, value: datetime) -> datetime:
        self._now = value
        return self._now


class _SeqIds:
    """Deterministic 32-char lowercase hex ID generator."""

    def __init__(self, start: int = 1) -> None:
        self._next = start
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            val = self._next
            self._next += 1
        return f"{val:032x}"


def _sample_report(
    *,
    run_id: str,
    completed_at: str = "2026-12-31T07:30:00+00:00",
    symbol: str = SYMBOL_1,
    venue: str = "GER",
    currency: str = "EUR",
    isin: str | None = ISIN_1,
    name: str = "Beispiel Synthetik AG",
    origin: ReportOrigin = ReportOrigin.WEB_ASSESSMENT,
    archived_at: datetime = BASE_TIME,
):
    payload = copy.deepcopy(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
    payload["run_id"] = run_id
    payload["completed_at"] = completed_at
    payload["summary"][0]["text"] = f"{SECRET_SUMMARY_TOKEN} {run_id}"
    payload["listing"]["name"] = name
    payload["listing"]["symbol"] = symbol
    payload["listing"]["venue"] = venue
    payload["listing"]["currency"] = currency
    if isin is None:
        payload["listing"].pop("isin", None)
    else:
        payload["listing"]["isin"] = isin
    payload["metrics"]["last_close"]["unit"] = f"{currency}/share"
    return bind_report(decode_report(json.dumps(payload)), origin=origin, archived_at=archived_at)


def _inst_headers() -> list[dict[str, object]]:
    return [cell_value(col) for col in INSTRUMENT_COLUMNS]


def _inst_row(
    *,
    isin: str = ISIN_1,
    name: str = "Beispiel Synthetik AG",
    typ: str = "Aktie",
    aktienform: str = "share",
    yahoo_symbol: str = SYMBOL_1,
    yahoo_venue: str = "GER",
    waehrung: str = "EUR",
    geprueft: str = "",
) -> list[dict[str, object]]:
    vals = [isin, name, typ, aktienform, "", "", "Demo", "", yahoo_symbol, yahoo_venue, waehrung, geprueft]
    return [cell_empty() if v == "" else cell_value(v) for v in vals]


def _wl_header_row() -> list[dict[str, object]]:
    return [cell_value(h) for h in WL_HEADERS]


def _wl_row(
    *,
    name: str = "Beispiel Synthetik AG",
    symbol: str = SYMBOL_1,
    exchange: str = "GER",
    currency: str = "EUR",
    isin: str | None = ISIN_1,
    typ: str = "Aktie",
) -> list[dict[str, object]]:
    row = [
        cell_value(name),
        cell_empty(),
        cell_empty(),
        cell_empty(),
        cell_empty(),
        cell_value(typ),
        cell_value(symbol),
        cell_value(exchange),
        cell_value(currency),
        cell_empty(),
        cell_empty() if isin is None else cell_value(isin),
    ]
    return row


def _make_workbook(
    *,
    instruments: list[list[dict[str, object]]] | None = None,
    watchlist: list[list[dict[str, object]]] | None = None,
    wl_headers: list[dict[str, object]] | None = None,
) -> dict[str, dict[str, list[list[dict[str, object]]]]]:
    return {
        SHEET_ID: {
            "Instrumente": [_inst_headers(), *(instruments or [])],
            "Watchlist": [wl_headers or _wl_header_row(), *(watchlist or [])],
        }
    }


def _make_env(
    tmp_path: Path,
    *,
    clock: _FakeClock | None = None,
    instruments: list[list[dict[str, object]]] | None = None,
    watchlist: list[list[dict[str, object]]] | None = None,
    wl_headers: list[dict[str, object]] | None = None,
):
    clk = clock or _FakeClock()
    reports_dir = tmp_path / "reports"
    store = SqliteAnalysisReportStore(reports_dir, clock=clk, id_factory=_SeqIds())
    assoc = SqliteTupleAssociationStore(reports_dir)
    session = FakeSheetsSession(
        _make_workbook(instruments=instruments, watchlist=watchlist, wl_headers=wl_headers)
    )
    config = WatchlistWriterConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        watchlist_range=WL_RANGE,
        allow_new_instruments=False,
        expected_owner_ref=OWNER_REF,
    )
    writer = SheetsWatchlistMembershipWriter(config, session, association_store=assoc, clock=clk)
    return store, assoc, session, writer, reports_dir, clk


def _drain(store, writer, lock_dir: Path, clock: _FakeClock, **kwargs):
    return drain_watchlist_intents(
        store,
        writer,
        lock_dir=lock_dir,
        spreadsheet_id=SHEET_ID,
        owner_ref=OWNER_REF,
        clock=clock,
        **kwargs,
    )


def _post_count(session: FakeSheetsSession) -> int:
    return sum(1 for req in session.requests if req["method"] == "POST")


def _wl_item(
    name: str,
    row: int,
    *,
    symbol: str | None = SYMBOL_1,
    exchange: str | None = "GER",
    currency: str | None = "EUR",
    isin: str | None = ISIN_1,
    status: WatchlistRowStatus = WatchlistRowStatus.MAPPED,
    warnings: tuple[DataWarning, ...] = (),
) -> WatchlistItem:
    mapping = (
        WatchlistMapping(symbol, exchange, currency, InstrumentType.STOCK)
        if status is WatchlistRowStatus.MAPPED and symbol and exchange and currency
        else None
    )
    return WatchlistItem(
        name=name,
        source_row=row,
        sheet_price=Valuation(
            None,
            ValueStatus.MISSING,
            Provenance(ValuationSource.SHEET, BASE_TIME),
        ),
        status=status,
        mapping=mapping,
        instrument_type=InstrumentType.STOCK if status is WatchlistRowStatus.MAPPED else None,
        isin=isin,
        warnings=warnings,
    )


def _snapshot(
    items: tuple[WatchlistItem, ...],
    *,
    status: SnapshotStatus = SnapshotStatus.COMPLETE,
    attempted_at: datetime = BASE_TIME,
    warnings: tuple[DataWarning, ...] = (),
) -> WatchlistSnapshot:
    return WatchlistSnapshot(attempted_at, status, items, warnings)


def test_ac1_two_assessments_and_parallel_drains_create_one_membership(tmp_path: Path) -> None:
    """AC1: Two dated reports for one share plus parallel drains append only once."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    first = store.save_report(_sample_report(run_id="run-1"))
    second = store.save_report(
        _sample_report(
            run_id="run-2",
            completed_at="2026-12-31T08:05:00+00:00",
            origin=ReportOrigin.CLAUDE_IMPORT,
        )
    )
    assert first.report.report_id != second.report.report_id
    assert len(store.list_history().items) == 2

    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        res = _drain(store, writer, reports_dir, clock)
        results.append(res.status)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert "ok" in results
    assert set(results) <= {"ok", "busy"}
    assert _post_count(session) == 1

    # Simulated restart draining again must stay a complete no-op.
    restarted_store = SqliteAnalysisReportStore(reports_dir, clock=clock)
    res_after = _drain(restarted_store, writer, reports_dir, clock)
    assert res_after.status == "ok"
    assert res_after.processed == 0
    assert _post_count(session) == 1

    intents = restarted_store.list_intents()
    assert all(intent.status is WatchlistIntentStatus.DONE for intent in intents)
    memberships = restarted_store.list_confirmed_memberships()
    assert len(memberships) == 1
    assert memberships[0].origin is MembershipOrigin.APP_CREATED
    assert memberships[0].identity_key == f"isin:{ISIN_1}"


def test_ac2_lost_response_reconciles_without_second_append_isin_and_tuple(tmp_path: Path) -> None:
    """AC2: Response loss after Sheet commit reconciles read-only with zero second POST."""
    for idx, (isin, subdir) in enumerate(((ISIN_1, "with_isin"), (None, "isinless"))):
        base = tmp_path / subdir
        base.mkdir(mode=0o700)
        instruments = [_inst_row()] if isin is not None else []
        store, assoc, session, writer, reports_dir, clock = _make_env(
            base, instruments=instruments
        )
        saved = store.save_report(_sample_report(run_id=f"lost-{idx}", isin=isin))
        session.drop_post_response = True

        first_drain = _drain(store, writer, reports_dir, clock)
        assert first_drain.paused == 1
        assert _post_count(session) == 1
        state = store.get_watchlist_sync_state(saved.intent.intent_id)
        assert state is not None
        assert state.dispatched_at is not None
        assert state.recovery_action is WatchlistRecoveryAction.RECONCILE

        if isin is None:
            link = assoc.get_by_tuple(SYMBOL_1, "GER", "EUR")
            assert link is not None and link.state is TupleAssociationState.UNKNOWN

        # Explicit retry after restoring network reconciles fresh row without appending.
        session.drop_post_response = False
        retry_watchlist_intent(store, saved.intent.intent_id)
        second_drain = _drain(store, writer, reports_dir, clock)
        assert second_drain.completed == 1
        assert _post_count(session) == 1
        assert store.list_intents(saved.report.report_id)[0].status is WatchlistIntentStatus.DONE
        assert store.list_confirmed_memberships()[0].origin is MembershipOrigin.APP_CREATED
        if isin is None:
            link = assoc.get_by_tuple(SYMBOL_1, "GER", "EUR")
            assert link is not None and link.state is TupleAssociationState.CONFIRMED


def test_ac2_unproven_lost_write_pauses_instead_of_reappending(tmp_path: Path) -> None:
    """AC2: When a dispatched write is missing on fresh read, pause for review without POST."""
    store, _, session, writer, reports_dir, clock = _make_env(tmp_path)
    saved = store.save_report(_sample_report(run_id="unproven-tuple", isin=None))

    # Simulate timeout on POST before the row ever reached the Sheet.
    session.post_hook = lambda _n: Timeout("synthetic drop before apply")
    first = _drain(store, writer, reports_dir, clock)
    assert first.paused == 1
    assert _post_count(session) == 1

    # On retry, fresh read still shows row absent; never blindly append again.
    session.post_hook = None
    retry_watchlist_intent(store, saved.intent.intent_id)
    second = _drain(store, writer, reports_dir, clock)
    assert second.paused == 1
    assert _post_count(session) == 1
    state = store.get_watchlist_sync_state(saved.intent.intent_id)
    assert state is not None
    assert state.last_error_code == "uncertain_previous_write"
    assert state.recovery_action is WatchlistRecoveryAction.RECONCILE


def test_ac3_transient_backoff_1_5_30_then_pause_and_reports_stay_readable(tmp_path: Path) -> None:
    """AC3: Transient pre-write outages follow 1, 5, 30 min backoff then pause."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    saved = store.save_report(_sample_report(run_id="backoff-1"))
    session.get_hook = lambda _n: _FakeHttpResponse(503, {})

    for expected_delay in RETRY_BACKOFF_SECONDS:
        before = clock()
        res = _drain(store, writer, reports_dir, clock)
        assert res.retried == 1
        intent = store.list_intents(saved.report.report_id)[0]
        assert intent.status is WatchlistIntentStatus.RETRYABLE
        assert intent.next_attempt_at == before + timedelta(seconds=expected_delay)
        # Report retrieval stays available throughout outages.
        assert store.get_report(saved.report.report_id) is not None
        # Running early must not burn another attempt.
        assert _drain(store, writer, reports_dir, clock).processed == 0
        clock.advance(timedelta(seconds=expected_delay))

    # Fourth consecutive failure pauses immediately with no automatic retry.
    final = _drain(store, writer, reports_dir, clock)
    assert final.paused == 1
    intent = store.list_intents(saved.report.report_id)[0]
    assert intent.status is WatchlistIntentStatus.FAILED
    assert _post_count(session) == 0
    assert store.get_report(saved.report.report_id) is not None


def test_database_outage_is_retried_before_the_entry_is_written(tmp_path: Path, monkeypatch) -> None:
    """A journal database that is briefly unavailable follows the backoff of a Sheet outage."""
    monkeypatch.setattr(backup, "backup_after_write", lambda path: None)
    clock = _FakeClock()
    reports_dir = tmp_path / "reports"
    store = SqliteAnalysisReportStore(reports_dir, clock=clock, id_factory=_SeqIds())
    path = tmp_path / "private" / "journal.db"
    with closing(open_journal(path, create=True)) as db, db:
        JournalRepository(db).add_instrument(InstrumentRecord(
            ISIN_1, "Beispiel Synthetik AG", InstrumentType.STOCK, 0,
            yahoo_symbol=SYMBOL_1, yahoo_venue="GER", currency="EUR", equity_form=EquityForm.SHARE,
        ))
        db.execute("INSERT INTO journal_aktiv VALUES (1, '2026-12-01T00:00:00Z')")
    writer = DatabaseWatchlistMembershipWriter(
        path, WatchlistWriterConfig(spreadsheet_id=SHEET_ID, expected_owner_ref=OWNER_REF),
    )
    store.save_report(_sample_report(run_id="journal-db"))

    unavailable = path.rename(path.with_name("moved.db"))
    assert _drain(store, writer, reports_dir, clock).retried == 1
    unavailable.rename(path)
    clock.advance(timedelta(seconds=RETRY_BACKOFF_SECONDS[0]))
    assert _drain(store, writer, reports_dir, clock).completed == 1
    with closing(open_journal(path)) as db:
        assert [entry.isin for entry in JournalRepository(db).watchlist_entries()] == [ISIN_1]


@pytest.mark.parametrize(
    ("setup_kind", "expected_recovery"),
    [
        ("permission_403", WatchlistRecoveryAction.FIX_CREDENTIALS),
        ("revoked_401", WatchlistRecoveryAction.FIX_CREDENTIALS),
        ("bad_headers", WatchlistRecoveryAction.FIX_LAYOUT),
        ("partial_row", WatchlistRecoveryAction.MANUAL_REVIEW),
    ],
)
def test_ac3_permanent_errors_pause_immediately(
    tmp_path: Path,
    setup_kind: str,
    expected_recovery: WatchlistRecoveryAction,
) -> None:
    """AC3: Permission errors, unsupported layouts and ambiguous edits pause on attempt 1."""
    wl_headers = None
    watchlist = None
    if setup_kind == "bad_headers":
        wl_headers = [cell_value("Falsch"), *[cell_value(h) for h in WL_HEADERS[1:]]]
    elif setup_kind == "partial_row":
        watchlist = [[cell_value("Manuell"), cell_empty(), cell_empty(), cell_empty(), cell_empty(), cell_empty(), cell_value(SYMBOL_1)]]

    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path,
        instruments=[_inst_row()],
        watchlist=watchlist,
        wl_headers=wl_headers,
    )
    if setup_kind == "permission_403":
        session.get_hook = lambda _n: _FakeHttpResponse(403, {})
    elif setup_kind == "revoked_401":
        session.get_hook = lambda _n: _FakeHttpResponse(401, {})

    saved = store.save_report(_sample_report(run_id=f"perm-{setup_kind}"))
    res = _drain(store, writer, reports_dir, clock)
    assert res.paused == 1
    assert _post_count(session) == 0
    state = store.get_watchlist_sync_state(saved.intent.intent_id)
    assert state is not None
    assert state.phase is WatchlistSyncPhase.PAUSED
    assert state.recovery_action is expected_recovery
    assert store.get_report(saved.report.report_id) is not None


def test_ac4_retry_cancel_and_dispatched_guard(tmp_path: Path) -> None:
    """AC4: Cancel before dispatch prevents write; dispatched work must reconcile separately."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    # 1) Cancellation before dispatch prevents any Sheet POST.
    r_cancel = store.save_report(_sample_report(run_id="cancel-pre"))
    cancelled = cancel_watchlist_intent(store, r_cancel.intent.intent_id)
    assert cancelled.status is WatchlistIntentStatus.CANCELLED
    assert _drain(store, writer, reports_dir, clock).processed == 0
    assert _post_count(session) == 0

    # 2) Already dispatched work refuses blind cancel and reconciles via explicit retry.
    r_disp = store.save_report(_sample_report(run_id="disp-1"))
    session.drop_post_response = True
    assert _drain(store, writer, reports_dir, clock).paused == 1
    with pytest.raises(ReportStoreError) as exc:
        cancel_watchlist_intent(store, r_disp.intent.intent_id)
    assert exc.value.code == "dispatched"

    session.drop_post_response = False
    requeued = retry_watchlist_intent(store, r_disp.intent.intent_id)
    assert requeued.status is WatchlistIntentStatus.PENDING
    assert _drain(store, writer, reports_dir, clock).completed == 1
    assert _post_count(session) == 1

    # 3) Completed action stays complete after external removal.
    removed = observe_watchlist_membership(
        store, _snapshot((), attempted_at=clock.advance(timedelta(minutes=5)))
    )
    assert removed.confirmed_removed_count == 1
    assert store.list_intents(r_disp.report.report_id)[0].status is WatchlistIntentStatus.DONE
    assert _drain(store, writer, reports_dir, clock).processed == 0


def test_ac4_removal_observation_reappearance_decision_and_guards(tmp_path: Path) -> None:
    """AC4: Verified disappearance queues one question; noise/conflicts/reorders do not."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    saved = store.save_report(_sample_report(run_id="obs-1"))
    assert _drain(store, writer, reports_dir, clock).completed == 1

    # Row reorder (row 2 -> row 9) never triggers removal.
    t1 = clock.advance(timedelta(minutes=1))
    reordered = observe_watchlist_membership(
        store, _snapshot((_wl_item("Beispiel", 9),), attempted_at=t1)
    )
    assert reordered.observed is True
    assert reordered.confirmed_removed_count == 0
    assert store.list_removal_questions() == ()

    # Failed, partial, clipped, cached and non-authoritative refreshes are ignored.
    t2 = clock.advance(timedelta(minutes=1))
    assert not observe_watchlist_membership(
        store, _snapshot((), status=SnapshotStatus.FAILED, attempted_at=t2, warnings=(DataWarning("sheet_timeout", "timeout"),))
    ).observed
    assert not observe_watchlist_membership(
        store, _snapshot((), status=SnapshotStatus.PARTIAL, attempted_at=t2, warnings=(DataWarning("incomplete_row", "partial"),))
    ).observed
    assert not observe_watchlist_membership(
        store, _snapshot((), warnings=(DataWarning("watchlist_row_limit", "clipped"),), attempted_at=t2)
    ).observed
    assert not observe_watchlist_membership(store, _snapshot((), attempted_at=t2), using_cached_stand=True).observed
    assert not observe_watchlist_membership(store, _snapshot((), attempted_at=t2), authoritative=False).observed
    bundle = WatchlistBundle(True, _snapshot((), attempted_at=t2), (), t2, True, "cached")
    assert not observe_watchlist_membership(store, bundle).observed

    # Broken FALLBACK row or invalid_isin warning or matching symbol conflict blocks removal.
    fallback = _wl_item("Kaputt", 3, status=WatchlistRowStatus.FALLBACK)
    assert observe_watchlist_membership(store, _snapshot((fallback,), attempted_at=t2)).confirmed_removed_count == 0
    invalid_isin_item = _wl_item(
        "Defekt ISIN", 3, isin=None, status=WatchlistRowStatus.SHEET_ONLY,
        warnings=(DataWarning("invalid_isin", "ungueltig"),),
    )
    assert observe_watchlist_membership(store, _snapshot((invalid_isin_item,), attempted_at=t2)).confirmed_removed_count == 0
    conflict_sym = _wl_item("Anderes", 3, isin=None, symbol=SYMBOL_1)
    assert observe_watchlist_membership(store, _snapshot((conflict_sym,), attempted_at=t2)).confirmed_removed_count == 0
    overlong_tuple = _wl_item("Zu Lang", 4, isin=None, symbol="L" * 130)
    overlong_obs = observe_watchlist_membership(
        store, _snapshot((overlong_tuple,), attempted_at=t2)
    )
    assert overlong_obs.observed is True
    assert overlong_obs.present_count == 0
    assert overlong_obs.confirmed_removed_count == 0
    assert overlong_obs.skipped_conflicts >= 1

    # Complete authoritative absence creates exactly ONE pending owner question and keeps report.
    t3 = clock.advance(timedelta(minutes=1))
    obs1 = observe_watchlist_membership(store, _snapshot((), attempted_at=t3))
    obs2 = observe_watchlist_membership(store, _snapshot((), attempted_at=clock.advance(timedelta(minutes=1))))
    assert obs1.questions_created == 1
    assert obs2.questions_created == 0
    assert store.list_confirmed_memberships()[0].state is MembershipState.ABSENT
    questions = store.list_removal_questions(status=RemovalQuestionStatus.PENDING)
    assert len(questions) == 1
    assert questions[0].affected_report_ids == (saved.report.report_id,)
    assert store.get_report(saved.report.report_id) is not None
    assert _post_count(session) == 1  # never auto-re-added

    # Reappearance invalidates the stale pending question.
    t4 = clock.advance(timedelta(minutes=1))
    reappear = observe_watchlist_membership(store, _snapshot((_wl_item("Beispiel", 4),), attempted_at=t4))
    assert reappear.questions_invalidated == 1
    assert store.list_confirmed_memberships()[0].state is MembershipState.PRESENT
    assert store.list_removal_questions(status=RemovalQuestionStatus.PENDING) == ()
    assert store.list_removal_questions(status=RemovalQuestionStatus.INVALIDATED)[0].question_id == questions[0].question_id

    # A new disappearance creates a fresh question; recording an owner decision resolves it.
    t5 = clock.advance(timedelta(minutes=1))
    observe_watchlist_membership(store, _snapshot((), attempted_at=t5))
    new_q = store.list_removal_questions(status=RemovalQuestionStatus.PENDING)[0]
    store.record_removal_decision(new_q.membership_loss_key, new_q.affected_report_ids, RemovalDecisionKind.KEEP)
    assert store.list_removal_questions(status=RemovalQuestionStatus.PENDING) == ()
    assert store.list_removal_questions(status=RemovalQuestionStatus.RESOLVED)[0].question_id == new_q.question_id


def test_ac5_crash_after_instrument_creation_or_before_ack_converges(tmp_path: Path) -> None:
    """AC5: Crash after creating Instrumente row or after membership write converges safely."""
    manual_row = _wl_row(name="Manuelle Zeile", symbol="MAN.DE", exchange="GER", currency="EUR", isin="DE0000000090")
    existing_inst = _inst_row(isin=ISIN_1, name="Beispiel Synthetik AG", geprueft="")
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path,
        instruments=[existing_inst],
        watchlist=[manual_row],
    )
    saved = store.save_report(_sample_report(run_id="crash-inst"))
    claimed = store.claim_intent(saved.intent.intent_id, lease_seconds=60)
    assert claimed is not None and claimed.claim_token is not None
    ident = stable_identity_key(ISIN_1, SYMBOL_1, "GER", "EUR")
    assert ident is not None
    store.mark_intent_dispatched(
        claimed.intent_id,
        claim_token=claimed.claim_token,
        identity_digest=identity_digest(ident[1]),
    )
    # Lease expires after simulated crash between creating Instrumente and writing Watchlist.
    clock.advance(timedelta(seconds=61))
    res = _drain(store, writer, reports_dir, clock, lease_seconds=60)
    assert res.completed == 1
    assert _post_count(session) == 1
    post_req = next(r for r in session.requests if r["method"] == "POST")
    # Only Watchlist was written; Instrumente and the manual row remain untouched.
    assert all(entry["range"].startswith("'Watchlist'!") for entry in post_req["json"]["data"])
    assert session.workbooks[SHEET_ID]["Watchlist"][1] == manual_row
    assert session.workbooks[SHEET_ID]["Instrumente"][1] == existing_inst

    # Second crash scenario: row written to Watchlist, process dies before ack.
    saved2 = store.save_report(_sample_report(run_id="crash-ack"))
    claimed2 = store.claim_intent(saved2.intent.intent_id, lease_seconds=60)
    assert claimed2 is not None and claimed2.claim_token is not None
    store.mark_intent_dispatched(
        claimed2.intent_id,
        claim_token=claimed2.claim_token,
        identity_digest=identity_digest(ident[1]),
    )
    clock.advance(timedelta(seconds=61))
    res2 = _drain(store, writer, reports_dir, clock, lease_seconds=60)
    assert res2.completed == 1
    assert _post_count(session) == 1  # zero second POST


def test_clock_jump_backward_and_sibling_dispatched_block(tmp_path: Path) -> None:
    """Backward clock jump never retries early; unresolved dispatched sibling blocks duplicate POST."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    first = store.save_report(_sample_report(run_id="clk-1"))
    session.get_hook = lambda _n: _FakeHttpResponse(503, {})
    assert _drain(store, writer, reports_dir, clock).retried == 1

    # Backward clock jump of 2 hours must not fire an early retry.
    clock.advance(timedelta(hours=-2))
    session.get_hook = None
    assert _drain(store, writer, reports_dir, clock).processed == 0
    assert _post_count(session) == 0

    # Jump forward past backoff; inject lost response on first, then add second assessment.
    clock.advance(timedelta(hours=3))
    session.post_hook = lambda _n: Timeout("drop")
    assert _drain(store, writer, reports_dir, clock).paused == 1
    session.post_hook = None
    # Remove row from fake sheet to simulate unproven first write.
    session.workbooks[SHEET_ID]["Watchlist"] = [_wl_header_row()]
    second = store.save_report(_sample_report(run_id="clk-2"))
    res = _drain(store, writer, reports_dir, clock)
    assert res.paused == 1
    assert _post_count(session) == 1  # sibling paused instead of appending blindly
    state2 = store.get_watchlist_sync_state(second.intent.intent_id)
    assert state2 is not None and state2.last_error_code == "sibling_write_uncertain"
    assert store.list_intents(first.report.report_id)[0].status is WatchlistIntentStatus.FAILED


def test_status_and_logs_contain_no_private_payload_or_identifiers(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Content-free status output and logs never expose summaries, names, symbols or ISINs."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    store.save_report(_sample_report(run_id="privacy-run"))
    caplog.set_level(logging.INFO, logger="portfolio_dashboard.watchlist_sync")
    drain_res = _drain(store, writer, reports_dir, clock)
    status = get_watchlist_sync_status(store)

    combined = json.dumps(status.to_dict()) + json.dumps(drain_res.to_dict()) + caplog.text
    for secret in (SECRET_SUMMARY_TOKEN, SYMBOL_1, ISIN_1, "Beispiel Synthetik AG", SHEET_ID, OWNER_REF):
        assert secret not in combined


def test_cli_watchlist_sync_independent_of_llm_and_daily_hook_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI watchlist-sync --status/--retry/--cancel and drain work without model/depot/R2 settings."""
    reports_dir = tmp_path / "reports"
    clock = _FakeClock()
    store, _, session, writer, _, _ = _make_env(tmp_path, clock=clock, instruments=[_inst_row()])
    saved_cancel = store.save_report(_sample_report(run_id="cli-cancel", origin=ReportOrigin.CLAUDE_IMPORT))
    saved_drain = store.save_report(_sample_report(run_id="cli-drain", origin=ReportOrigin.CLAUDE_IMPORT))

    monkeypatch.setenv("REPORTS_ENABLED", "1")
    monkeypatch.setenv("REPORTS_WRITER_ENABLED", "1")
    monkeypatch.setenv("REPORTS_DIR", str(reports_dir))
    for absent in ("ADHOC_ENABLED", "ADHOC_LLM_ENABLED", "CLAUDE_CODE_OAUTH_TOKEN", "DEPOT_DB_PATH", "R2_BUCKET"):
        monkeypatch.delenv(absent, raising=False)

    assert backend_main.main(["watchlist-sync", "--status"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"pending": 2}
    assert SECRET_SUMMARY_TOKEN not in json.dumps(payload)

    assert backend_main.main(["watchlist-sync", "--cancel", saved_cancel.intent.intent_id]) == 0
    cancel_out = json.loads(capsys.readouterr().out)
    assert cancel_out["status"] == "cancelled"

    # Explicit drain + --retry via CLI without any LLM configuration.
    config = WatchlistWriterConfig(
        enabled=True,
        spreadsheet_id=SHEET_ID,
        watchlist_range=WL_RANGE,
        allow_new_instruments=False,
        expected_owner_ref=OWNER_REF,
    )
    session.get_hook = lambda _n: _FakeHttpResponse(403, {})
    monkeypatch.setattr(
        "portfolio_dashboard.watchlist_sync.load_watchlist_sync_runtime",
        lambda _env, forbidden_roots=(): (store, writer, config, reports_dir),
    )
    assert backend_main.main(["watchlist-sync", "--limit", "5"]) == 0
    drain_out = json.loads(capsys.readouterr().out)
    assert drain_out["paused"] == 1

    session.get_hook = None
    assert backend_main.main(["watchlist-sync", "--retry", saved_drain.intent.intent_id]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "pending"
    # --retry opens its own store and stamps the intent with the real time; the drain must not look earlier.
    clock.set(datetime.now(UTC))
    assert backend_main.main(["watchlist-sync", "--limit", "5"]) == 0
    assert json.loads(capsys.readouterr().out)["completed"] == 1
    assert _post_count(session) == 1

    # backend adhoc triggers one bounded drain outside llm.lock even with ADHOC_LLM_ENABLED off.
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(mode=0o700)
    monkeypatch.setenv("ADHOC_ENABLED", "1")
    monkeypatch.setenv("DEPOT_INPUTS_DIR", str(inputs_dir))
    drained_calls: list[int] = []
    monkeypatch.setattr(
        backend_main,
        "drain_from_environ",
        lambda _env, forbidden_roots=(): (drained_calls.append(1) or None),
    )
    assert backend_main._adhoc_command() == 0
    assert drained_calls == [1]

    # Daily hook stays non-fatal even when REPORTS_DIR is forbidden/broken.
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path / "missing_parent" / "reports"))
    bundle = WatchlistBundle(True, _snapshot((), attempted_at=BASE_TIME), (), BASE_TIME, False, None)
    _observe_watchlist_safely(tmp_path / "depot.sqlite3", bundle, BASE_TIME)


def test_fake_writer_without_inspect_pauses_when_dispatched(tmp_path: Path) -> None:
    """Custom writers lacking inspect_membership pause safely on already-dispatched intents."""
    reports_dir = tmp_path / "reports"
    clock = _FakeClock()
    store = SqliteAnalysisReportStore(reports_dir, clock=clock, id_factory=_SeqIds())
    saved = store.save_report(_sample_report(run_id="no-inspect"))
    claimed = store.claim_intent(saved.intent.intent_id, lease_seconds=60)
    assert claimed is not None and claimed.claim_token is not None
    store.mark_intent_dispatched(
        claimed.intent_id,
        claim_token=claimed.claim_token,
        identity_digest=identity_digest(f"isin:{ISIN_1}"),
    )
    clock.advance(timedelta(seconds=61))

    class MinimalWriter:
        called = False

        def ensure_membership(self, request: MembershipWriteRequest, *, grant: WatchlistWriteGrant | None = None):
            self.called = True
            return FakeWatchlistMembershipWriter(expected_owner_ref=OWNER_REF, spreadsheet_id=SHEET_ID).ensure_membership(request, grant=grant)

    writer = MinimalWriter()
    res = _drain(store, writer, reports_dir, clock, lease_seconds=60)
    assert res.paused == 1
    assert writer.called is False
    state = store.get_watchlist_sync_state(saved.intent.intent_id)
    assert state is not None and state.last_error_code == "reconcile_unsupported"


def test_pre_post_refusal_and_conflict_do_not_wedge_intent(tmp_path: Path) -> None:
    """Pre-POST refusals and conflicts never leave a dispatched marker blocking cancel or retry."""
    # 1) PROPOSE_INSTRUMENT_AND_WATCHLIST with allow_new_instruments=False pauses before dispatch.
    store, _, session, writer, reports_dir, clock = _make_env(tmp_path, instruments=[_inst_row()])
    saved = store.save_report(_sample_report(run_id="new-inst-disallowed"))

    class ProposingWriter:
        ensure_calls = 0

        def inspect_membership(self, request, *, grant=None):
            return MembershipWriteResult(
                status=MembershipWriteStatus.REFUSED,
                reason="propose_new_instrument",
                message="proposal",
                resolution_action=ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST,
            )

        def ensure_membership(self, request, *, grant=None):
            self.ensure_calls += 1
            return writer.ensure_membership(request, grant=grant)

    proposing = ProposingWriter()
    res = _drain(store, proposing, reports_dir, clock, allow_new_instruments=False)
    assert res.paused == 1
    assert proposing.ensure_calls == 0
    assert _post_count(session) == 0
    state = store.get_watchlist_sync_state(saved.intent.intent_id)
    assert state is not None
    assert state.dispatched_at is None
    assert state.last_error_code == "instrument_write_not_permitted"
    assert state.recovery_action is WatchlistRecoveryAction.FIX_CREDENTIALS

    # Explicit retry after enabling allow_new_instruments proceeds to ensure_membership.
    retry_watchlist_intent(store, saved.intent.intent_id)
    res2 = _drain(store, proposing, reports_dir, clock, allow_new_instruments=True)
    assert res2.completed == 1
    assert proposing.ensure_calls == 1
    assert _post_count(session) == 1

    # 2) Pre-POST REFUSED with empty written_ranges inside ensure_membership clears dispatched_at.
    base2 = tmp_path / "prepost_refused"
    base2.mkdir(mode=0o700)
    store2, _, session2, real_writer, reports_dir2, clock2 = _make_env(
        base2, instruments=[_inst_row()]
    )
    saved2 = store2.save_report(_sample_report(run_id="range-full"))

    class RefusingWriter:
        def inspect_membership(self, request, *, grant=None):
            return real_writer.inspect_membership(request, grant=grant)

        def ensure_membership(self, request, *, grant=None):
            return MembershipWriteResult(
                status=MembershipWriteStatus.REFUSED,
                reason="watchlist_range_full",
                message="full",
                written_ranges=(),
            )

    res3 = _drain(store2, RefusingWriter(), reports_dir2, clock2)
    assert res3.paused == 1
    state2 = store2.get_watchlist_sync_state(saved2.intent.intent_id)
    assert state2 is not None and state2.dispatched_at is None
    assert state2.last_error_code == "watchlist_range_full"
    # Pre-POST refusal remains cancellable.
    cancelled = cancel_watchlist_intent(store2, saved2.intent.intent_id)
    assert cancelled.status is WatchlistIntentStatus.CANCELLED
    assert _post_count(session2) == 0


def test_invalid_clock_get_report_error_and_missing_owner_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid clock skips claiming; store errors surface; missing owner ref skips credentials."""
    store, _, session, writer, reports_dir, clock = _make_env(
        tmp_path, instruments=[_inst_row()]
    )
    saved = store.save_report(_sample_report(run_id="clk-invalid"))
    naive_clock = lambda: datetime(2026, 12, 31, 8, 0)  # noqa: E731
    res = drain_watchlist_intents(
        store,
        writer,
        lock_dir=reports_dir,
        spreadsheet_id=SHEET_ID,
        owner_ref=OWNER_REF,
        clock=naive_clock,
    )
    assert res.status == "error"
    assert res.error_code == "invalid_clock"
    assert res.processed == 0
    assert store.list_intents(saved.report.report_id)[0].status is WatchlistIntentStatus.PENDING

    # Store errors during get_report propagate as drain errors rather than silently skipping.
    def fail_get(_report_id: str):
        raise ReportStoreError("busy")

    monkeypatch.setattr(store, "get_report", fail_get)
    err_res = _drain(store, writer, reports_dir, clock)
    assert err_res.status == "error"
    assert err_res.error_code == "busy"
    assert _post_count(session) == 0

    # Missing expected_owner_ref avoids building the writer session and reports missing_grant.
    reader_key = tmp_path / "reader.json"
    writer_key = tmp_path / "writer.json"
    reader_key.write_text("{}", encoding="utf-8")
    writer_key.write_text("{}", encoding="utf-8")
    build_calls: list[int] = []
    monkeypatch.setattr(
        "portfolio_dashboard.watchlist_sync.build_writer_session",
        lambda *_args, **_kwargs: build_calls.append(1),
    )
    env = {
        "REPORTS_ENABLED": "1",
        "REPORTS_WRITER_ENABLED": "1",
        "WATCHLIST_WRITER_ENABLED": "1",
        "REPORTS_DIR": str(tmp_path / "env_reports"),
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "WATCHLIST_WRITER_SHEET_ID": SHEET_ID,
        "PORTFOLIO_WATCHLIST_RANGE": WL_RANGE,
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_key),
        "WATCHLIST_WRITER_CREDENTIALS_FILE": str(writer_key),
    }
    disabled_res = drain_from_environ(env)
    assert disabled_res.status == "disabled"
    assert disabled_res.error_code == "missing_grant"
    assert build_calls == []


def test_watchlist_sync_imports_without_ui_cloud_or_network() -> None:
    """Sync coordinator stays isolated from UI, LLM, boto3, yfinance and sockets."""
    code = """
import importlib.abc
import socket
import sys

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in {'streamlit', 'fastapi', 'plotly', 'yfinance', 'boto3', 'google'}:
            raise AssertionError(f'Forbidden import: {fullname}')

sys.meta_path.insert(0, Blocker())
socket.create_connection = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('No network allowed'))
socket.socket.connect = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('No network allowed'))
import portfolio_dashboard.watchlist_sync as mod
assert mod.RETRY_BACKOFF_SECONDS == (60, 300, 1800)
"""
    subprocess.run([sys.executable, "-c", code], check=True)
