"""Private SQLite repository for versioned AI analysis reports (#539).

This module stores accepted v1 analysis reports (:mod:`portfolio_dashboard.analysis_report`)
outside snapshots, legacy ``private_store`` tables, the ad-hoc cleanup root and
public/static directories. It separates content-free deduplication markers,
immutable report payloads, identity links (provisional vs. verified with their
original source), append-only DCF revisions, watchlist membership intents,
independent R2 replication operations and durable removal decisions.

Standard library plus :mod:`portfolio_dashboard.analysis_report` only: no UI,
Google Sheets, R2 network calls or automatic investment judgments. The schema,
migration checks and recovery guidance are documented in
``docs/ANALYSIS_REPORT_STORE.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable
from uuid import uuid4

from portfolio_dashboard.analysis_report import (
    SCHEMA_VERSION as REPORT_SCHEMA_VERSION,
)
from portfolio_dashboard.analysis_report import (
    AnalysisReport,
    AvailableScenarios,
    IngestedReport,
    ReportOrigin,
    ReportScenarios,
    ReportValidationError,
    ScenarioResult,
    UnavailableScenarios,
    bind_report,
    decode_report,
    encode_report,
)
from portfolio_dashboard.intrinsic_models import Scenario

DATABASE_FILENAME = "analysis_reports.sqlite3"
APPLICATION_ID = 0x41525054  # "ARPT" — distinct from legacy private_store.
SCHEMA_VERSION = 4
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MAX_KEY_LENGTH = 128
MAX_LOSS_KEY_LENGTH = 256
MAX_SOURCE_LENGTH = 128
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_SECONDS = 300
DEFAULT_RETRY_AFTER_SECONDS = 60

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ERROR_CODE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_FORBIDDEN_CONTROL_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_SCENARIO_KEYS = tuple(item.value for item in Scenario)
_AVAILABLE_SCENARIO_KEYS = frozenset({"status", "origin", "as_of", "results", "note"})
_UNAVAILABLE_SCENARIO_KEYS = frozenset({"status", "origin", "reason", "source_ids", "as_of"})
_SCENARIO_RESULT_KEYS = frozenset({"value_per_share", "unit", "source_ids"})

# Schema v1 DDL. Content-free tables (report_keys, watchlist_intents,
# replica_ops, removal_decisions) never store report payloads or listings.
_DDL_REPORT_KEYS = (
    "CREATE TABLE report_keys ("
    "report_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(report_id) = 32 AND report_id NOT GLOB '*[^0-9a-f]*'), "
    "origin TEXT NOT NULL CHECK (origin IN ('web_assessment', 'claude_import')), "
    "run_id TEXT NOT NULL "
    "CHECK (length(run_id) > 0 AND length(run_id) <= 128 AND run_id = trim(run_id)), "
    "payload_sha256 TEXT NOT NULL "
    "CHECK (length(payload_sha256) = 64 AND payload_sha256 NOT GLOB '*[^0-9a-f]*'), "
    "state TEXT NOT NULL CHECK (state IN ('active', 'deleted')), "
    "generation INTEGER NOT NULL CHECK (generation >= 1), "
    "created_at TEXT NOT NULL CHECK (length(created_at) > 0), "
    "deleted_at TEXT, "
    "UNIQUE (origin, run_id), "
    "CHECK ((state = 'active' AND deleted_at IS NULL) "
    "OR (state = 'deleted' AND deleted_at IS NOT NULL)))"
)
_DDL_TRG_REPORT_KEYS_GUARD = (
    "CREATE TRIGGER trg_report_keys_monotone "
    "BEFORE UPDATE OF generation, state ON report_keys "
    "WHEN NEW.generation < OLD.generation "
    "OR (OLD.state = 'deleted' AND NEW.state != 'deleted') "
    "OR (OLD.state = 'active' AND NEW.generation = OLD.generation AND NEW.state = 'active') "
    "BEGIN SELECT RAISE(ABORT, 'report key state or generation regression'); END"
)
_DDL_REPORT_RECORDS = (
    "CREATE TABLE report_records ("
    "report_id TEXT PRIMARY KEY NOT NULL "
    "REFERENCES report_keys(report_id) ON DELETE RESTRICT, "
    "schema_version INTEGER NOT NULL CHECK (schema_version = 1), "
    "completed_at TEXT NOT NULL CHECK (length(completed_at) > 0), "
    "completed_epoch_us INTEGER NOT NULL, "
    "as_of TEXT NOT NULL CHECK (length(as_of) > 0), "
    "archived_at TEXT NOT NULL CHECK (length(archived_at) > 0), "
    "archived_epoch_us INTEGER NOT NULL)"
)
_DDL_IDX_REPORT_HISTORY = (
    "CREATE INDEX idx_report_records_history "
    "ON report_records (completed_epoch_us DESC, archived_epoch_us DESC, report_id ASC)"
)
_DDL_REPORT_PAYLOADS = (
    "CREATE TABLE report_payloads ("
    "report_id TEXT PRIMARY KEY NOT NULL "
    "REFERENCES report_records(report_id) ON DELETE CASCADE, "
    "payload_json TEXT NOT NULL CHECK (length(payload_json) > 0), "
    "payload_sha256 TEXT NOT NULL "
    "CHECK (length(payload_sha256) = 64 AND payload_sha256 NOT GLOB '*[^0-9a-f]*'))"
)
_DDL_TRG_PAYLOAD_IMMUTABLE = (
    "CREATE TRIGGER trg_report_payloads_immutable "
    "BEFORE UPDATE ON report_payloads "
    "BEGIN SELECT RAISE(ABORT, 'report payload is immutable'); END"
)
_DDL_REPORT_IDENTITIES = (
    "CREATE TABLE report_identities ("
    "report_id TEXT PRIMARY KEY NOT NULL "
    "REFERENCES report_records(report_id) ON DELETE CASCADE, "
    "symbol TEXT NOT NULL CHECK (length(symbol) > 0), "
    "venue TEXT NOT NULL CHECK (length(venue) > 0), "
    "currency TEXT NOT NULL CHECK (length(currency) = 3), "
    "isin TEXT CHECK (isin IS NULL OR length(isin) = 12), "
    "share_form TEXT CHECK (share_form IS NULL OR share_form IN ('share', 'adr')), "
    "identity_status TEXT NOT NULL CHECK (identity_status IN ('provisional', 'verified')), "
    "original_source TEXT NOT NULL "
    "CHECK (length(original_source) > 0 AND original_source = trim(original_source)), "
    "verified_instrument_id TEXT, "
    "verified_source TEXT, "
    "verified_at TEXT, "
    "CHECK ("
    "(identity_status = 'provisional' AND verified_instrument_id IS NULL "
    "AND verified_source IS NULL AND verified_at IS NULL) "
    "OR (identity_status = 'verified' "
    "AND verified_instrument_id IS NOT NULL AND length(verified_instrument_id) > 0 "
    "AND verified_instrument_id = trim(verified_instrument_id) "
    "AND verified_source IS NOT NULL AND length(verified_source) > 0 "
    "AND verified_source = trim(verified_source) "
    "AND verified_at IS NOT NULL)))"
)
_DDL_IDX_IDENTITY_LISTING = (
    "CREATE INDEX idx_report_identities_listing "
    "ON report_identities (symbol, venue, currency)"
)
_DDL_REPORT_DCF_REVISIONS = (
    "CREATE TABLE report_dcf_revisions ("
    "report_id TEXT NOT NULL REFERENCES report_records(report_id) ON DELETE CASCADE, "
    "revision_number INTEGER NOT NULL CHECK (revision_number >= 1), "
    "revision_id TEXT NOT NULL UNIQUE "
    "CHECK (length(revision_id) = 32 AND revision_id NOT GLOB '*[^0-9a-f]*'), "
    "generation INTEGER NOT NULL CHECK (generation >= 2), "
    "idempotency_key TEXT NOT NULL "
    "CHECK (length(idempotency_key) > 0 AND length(idempotency_key) <= 128 "
    "AND idempotency_key = trim(idempotency_key)), "
    "calculated_at TEXT NOT NULL CHECK (length(calculated_at) > 0), "
    "calculated_epoch_us INTEGER NOT NULL, "
    "recorded_at TEXT NOT NULL CHECK (length(recorded_at) > 0), "
    "payload_json TEXT NOT NULL CHECK (length(payload_json) > 0), "
    "payload_sha256 TEXT NOT NULL "
    "CHECK (length(payload_sha256) = 64 AND payload_sha256 NOT GLOB '*[^0-9a-f]*'), "
    "PRIMARY KEY (report_id, revision_number), "
    "UNIQUE (report_id, idempotency_key))"
)
_DDL_TRG_DCF_IMMUTABLE = (
    "CREATE TRIGGER trg_report_dcf_revisions_immutable "
    "BEFORE UPDATE ON report_dcf_revisions "
    "BEGIN SELECT RAISE(ABORT, 'dcf revision is immutable'); END"
)
_DDL_WATCHLIST_INTENTS = (
    "CREATE TABLE watchlist_intents ("
    "intent_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(intent_id) = 32 AND intent_id NOT GLOB '*[^0-9a-f]*'), "
    "report_id TEXT NOT NULL UNIQUE "
    "REFERENCES report_keys(report_id) ON DELETE RESTRICT, "
    "status TEXT NOT NULL "
    "CHECK (status IN ('pending', 'claimed', 'retryable', 'done', 'failed', 'cancelled')), "
    "attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0), "
    "max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts >= 1), "
    "claim_token TEXT, "
    "claimed_at TEXT, "
    "claimed_epoch_us INTEGER, "
    "next_attempt_at TEXT NOT NULL CHECK (length(next_attempt_at) > 0), "
    "next_attempt_epoch_us INTEGER NOT NULL, "
    "last_error_code TEXT, "
    "finished_at TEXT, "
    "created_at TEXT NOT NULL CHECK (length(created_at) > 0), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "CHECK ("
    "(status = 'claimed' AND claim_token IS NOT NULL AND length(claim_token) = 32 "
    "AND claimed_at IS NOT NULL AND claimed_epoch_us IS NOT NULL AND finished_at IS NULL) "
    "OR (status IN ('pending', 'retryable', 'failed') AND claim_token IS NULL "
    "AND claimed_at IS NULL AND claimed_epoch_us IS NULL AND finished_at IS NULL) "
    "OR (status IN ('done', 'cancelled') AND claim_token IS NULL "
    "AND claimed_at IS NULL AND claimed_epoch_us IS NULL AND finished_at IS NOT NULL)), "
    "CHECK (attempts <= max_attempts))"
)
_DDL_TRG_INTENT_TRANSITION = (
    "CREATE TRIGGER trg_watchlist_intents_transition "
    "BEFORE UPDATE OF status ON watchlist_intents "
    "WHEN OLD.status != NEW.status AND NOT ("
    "(OLD.status = 'pending' AND NEW.status IN ('claimed', 'cancelled')) "
    "OR (OLD.status = 'retryable' AND NEW.status IN ('claimed', 'cancelled')) "
    "OR (OLD.status = 'claimed' AND NEW.status IN ('done', 'retryable', 'failed', 'cancelled')) "
    "OR (OLD.status = 'failed' AND NEW.status = 'cancelled')) "
    "BEGIN SELECT RAISE(ABORT, 'invalid watchlist intent transition'); END"
)
_DDL_IDX_INTENT_DUE = (
    "CREATE INDEX idx_watchlist_intents_due "
    "ON watchlist_intents (status, next_attempt_epoch_us, created_at, intent_id)"
)
_DDL_REPLICA_OPS = (
    "CREATE TABLE replica_ops ("
    "op_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(op_id) = 32 AND op_id NOT GLOB '*[^0-9a-f]*'), "
    "report_id TEXT NOT NULL REFERENCES report_keys(report_id) ON DELETE RESTRICT, "
    "generation INTEGER NOT NULL CHECK (generation >= 1), "
    "op_type TEXT NOT NULL CHECK (op_type IN ('upsert', 'delete')), "
    "status TEXT NOT NULL "
    "CHECK (status IN ('pending', 'claimed', 'retryable', 'acked', 'failed', 'superseded')), "
    "attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0), "
    "max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts >= 1), "
    "claim_token TEXT, "
    "claimed_at TEXT, "
    "claimed_epoch_us INTEGER, "
    "next_attempt_at TEXT NOT NULL CHECK (length(next_attempt_at) > 0), "
    "next_attempt_epoch_us INTEGER NOT NULL, "
    "last_error_code TEXT, "
    "finished_at TEXT, "
    "superseded_by_generation INTEGER, "
    "created_at TEXT NOT NULL CHECK (length(created_at) > 0), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "UNIQUE (report_id, generation), "
    "CHECK ("
    "(status = 'claimed' AND claim_token IS NOT NULL AND length(claim_token) = 32 "
    "AND claimed_at IS NOT NULL AND claimed_epoch_us IS NOT NULL "
    "AND finished_at IS NULL AND superseded_by_generation IS NULL) "
    "OR (status IN ('pending', 'retryable', 'failed') AND claim_token IS NULL "
    "AND claimed_at IS NULL AND claimed_epoch_us IS NULL "
    "AND finished_at IS NULL AND superseded_by_generation IS NULL) "
    "OR (status = 'acked' AND claim_token IS NULL AND claimed_at IS NULL "
    "AND claimed_epoch_us IS NULL AND finished_at IS NOT NULL "
    "AND superseded_by_generation IS NULL) "
    "OR (status = 'superseded' AND claim_token IS NULL AND claimed_at IS NULL "
    "AND claimed_epoch_us IS NULL AND finished_at IS NOT NULL "
    "AND superseded_by_generation IS NOT NULL AND superseded_by_generation > generation)), "
    "CHECK (attempts <= max_attempts))"
)
_DDL_TRG_REPLICA_TRANSITION = (
    "CREATE TRIGGER trg_replica_ops_transition "
    "BEFORE UPDATE OF status ON replica_ops "
    "WHEN OLD.status != NEW.status AND NOT ("
    "(OLD.status = 'pending' AND NEW.status = 'claimed') "
    "OR (OLD.status = 'retryable' AND NEW.status = 'claimed') "
    "OR (OLD.status = 'claimed' AND NEW.status IN ('acked', 'retryable', 'failed')) "
    "OR (OLD.op_type = 'upsert' AND NEW.status = 'superseded' "
    "AND OLD.status IN ('pending', 'retryable', 'claimed', 'failed') "
    "AND NEW.superseded_by_generation > OLD.generation)) "
    "BEGIN SELECT RAISE(ABORT, 'invalid replica op transition'); END"
)
_DDL_IDX_REPLICA_DUE = (
    "CREATE INDEX idx_replica_ops_due "
    "ON replica_ops (status, next_attempt_epoch_us, created_at, op_id)"
)
_DDL_REMOVAL_DECISIONS = (
    "CREATE TABLE removal_decisions ("
    "decision_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(decision_id) = 32 AND decision_id NOT GLOB '*[^0-9a-f]*'), "
    "membership_loss_key TEXT NOT NULL UNIQUE "
    "CHECK (length(membership_loss_key) > 0 AND length(membership_loss_key) <= 256 "
    "AND membership_loss_key = trim(membership_loss_key)), "
    "decision TEXT NOT NULL CHECK (decision IN ('keep', 'delete')), "
    "affected_report_ids_sha256 TEXT NOT NULL "
    "CHECK (length(affected_report_ids_sha256) = 64 "
    "AND affected_report_ids_sha256 NOT GLOB '*[^0-9a-f]*'), "
    "decided_at TEXT NOT NULL CHECK (length(decided_at) > 0))"
)
_DDL_REMOVAL_DECISION_REPORTS = (
    "CREATE TABLE removal_decision_reports ("
    "decision_id TEXT NOT NULL "
    "REFERENCES removal_decisions(decision_id) ON DELETE RESTRICT, "
    "report_id TEXT NOT NULL "
    "REFERENCES report_keys(report_id) ON DELETE RESTRICT, "
    "PRIMARY KEY (decision_id, report_id))"
)
_DDL_TRG_REMOVAL_IMMUTABLE = (
    "CREATE TRIGGER trg_removal_decisions_immutable "
    "BEFORE UPDATE ON removal_decisions "
    "BEGIN SELECT RAISE(ABORT, 'removal decision is immutable'); END"
)
_DDL_TRG_REMOVAL_REPORTS_IMMUTABLE = (
    "CREATE TRIGGER trg_removal_decision_reports_immutable "
    "BEFORE UPDATE ON removal_decision_reports "
    "BEGIN SELECT RAISE(ABORT, 'removal decision link is immutable'); END"
)

_V1_OBJECTS: tuple[tuple[str, str, str], ...] = (
    ("table", "report_keys", _DDL_REPORT_KEYS),
    ("trigger", "trg_report_keys_monotone", _DDL_TRG_REPORT_KEYS_GUARD),
    ("table", "report_records", _DDL_REPORT_RECORDS),
    ("index", "idx_report_records_history", _DDL_IDX_REPORT_HISTORY),
    ("table", "report_payloads", _DDL_REPORT_PAYLOADS),
    ("trigger", "trg_report_payloads_immutable", _DDL_TRG_PAYLOAD_IMMUTABLE),
    ("table", "report_identities", _DDL_REPORT_IDENTITIES),
    ("index", "idx_report_identities_listing", _DDL_IDX_IDENTITY_LISTING),
    ("table", "report_dcf_revisions", _DDL_REPORT_DCF_REVISIONS),
    ("trigger", "trg_report_dcf_revisions_immutable", _DDL_TRG_DCF_IMMUTABLE),
    ("table", "watchlist_intents", _DDL_WATCHLIST_INTENTS),
    ("trigger", "trg_watchlist_intents_transition", _DDL_TRG_INTENT_TRANSITION),
    ("index", "idx_watchlist_intents_due", _DDL_IDX_INTENT_DUE),
    ("table", "replica_ops", _DDL_REPLICA_OPS),
    ("trigger", "trg_replica_ops_transition", _DDL_TRG_REPLICA_TRANSITION),
    ("index", "idx_replica_ops_due", _DDL_IDX_REPLICA_DUE),
    ("table", "removal_decisions", _DDL_REMOVAL_DECISIONS),
    ("table", "removal_decision_reports", _DDL_REMOVAL_DECISION_REPORTS),
    ("trigger", "trg_removal_decisions_immutable", _DDL_TRG_REMOVAL_IMMUTABLE),
    ("trigger", "trg_removal_decision_reports_immutable", _DDL_TRG_REMOVAL_REPORTS_IMMUTABLE),
)

_DDL_TRG_INTENT_TRANSITION_V2 = (
    "CREATE TRIGGER trg_watchlist_intents_transition "
    "BEFORE UPDATE OF status ON watchlist_intents "
    "WHEN OLD.status != NEW.status AND NOT ("
    "(OLD.status = 'pending' AND NEW.status IN ('claimed', 'cancelled')) "
    "OR (OLD.status = 'retryable' AND NEW.status IN ('claimed', 'cancelled')) "
    "OR (OLD.status = 'claimed' AND NEW.status IN ('done', 'retryable', 'failed', 'cancelled')) "
    "OR (OLD.status = 'failed' AND NEW.status IN ('pending', 'cancelled'))) "
    "BEGIN SELECT RAISE(ABORT, 'invalid watchlist intent transition'); END"
)
# Schema v2 adds content-free sync state (SHA-256 identity digest only), confirmed
# membership tracking and durable pending removal questions.
_DDL_WATCHLIST_SYNC_STATES = (
    "CREATE TABLE watchlist_sync_states ("
    "intent_id TEXT PRIMARY KEY NOT NULL "
    "REFERENCES watchlist_intents(intent_id) ON DELETE RESTRICT, "
    "phase TEXT NOT NULL "
    "CHECK (phase IN ('queued', 'dispatched', 'paused', 'done', 'cancelled')), "
    "identity_digest TEXT "
    "CHECK (identity_digest IS NULL OR (length(identity_digest) = 64 "
    "AND identity_digest NOT GLOB '*[^0-9a-f]*')), "
    "retry_step INTEGER NOT NULL DEFAULT 0 CHECK (retry_step >= 0 AND retry_step <= 3), "
    "total_attempts INTEGER NOT NULL DEFAULT 0 CHECK (total_attempts >= 0), "
    "dispatched_at TEXT, "
    "last_attempt_at TEXT, "
    "last_outcome TEXT CHECK (last_outcome IS NULL OR last_outcome IN "
    "('written', 'already_present', 'conflict', 'refused', 'unknown', "
    "'transient_retry', 'cancelled')), "
    "last_error_code TEXT, "
    "recovery_action TEXT NOT NULL DEFAULT 'none' CHECK (recovery_action IN "
    "('none', 'wait_retry', 'explicit_retry', 'reconcile', 'manual_review', "
    "'fix_credentials', 'fix_layout')), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "CHECK ((phase = 'dispatched' AND dispatched_at IS NOT NULL) OR phase != 'dispatched'))"
)
_DDL_IDX_WATCHLIST_SYNC_IDENTITY = (
    "CREATE INDEX idx_watchlist_sync_identity "
    "ON watchlist_sync_states (identity_digest, phase)"
)
_DDL_WATCHLIST_CONFIRMED_MEMBERSHIPS = (
    "CREATE TABLE watchlist_confirmed_memberships ("
    "identity_key TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(identity_key) > 0 AND length(identity_key) <= 128 "
    "AND identity_key = trim(identity_key)), "
    "identity_kind TEXT NOT NULL CHECK (identity_kind IN ('isin', 'tuple')), "
    "isin TEXT CHECK (isin IS NULL OR length(isin) = 12), "
    "symbol TEXT CHECK (symbol IS NULL OR length(symbol) > 0), "
    "venue TEXT CHECK (venue IS NULL OR length(venue) > 0), "
    "currency TEXT CHECK (currency IS NULL OR length(currency) = 3), "
    "origin TEXT NOT NULL CHECK (origin IN ('app_created', 'observed')), "
    "state TEXT NOT NULL CHECK (state IN ('present', 'absent')), "
    "confirmed_at TEXT NOT NULL CHECK (length(confirmed_at) > 0), "
    "last_seen_at TEXT NOT NULL CHECK (length(last_seen_at) > 0), "
    "absent_since TEXT, "
    "CHECK ((identity_kind = 'isin' AND isin IS NOT NULL) "
    "OR (identity_kind = 'tuple' AND isin IS NULL AND symbol IS NOT NULL "
    "AND venue IS NOT NULL AND currency IS NOT NULL)), "
    "CHECK ((state = 'present' AND absent_since IS NULL) "
    "OR (state = 'absent' AND absent_since IS NOT NULL)))"
)
_DDL_WATCHLIST_REMOVAL_QUESTIONS = (
    "CREATE TABLE watchlist_removal_questions ("
    "question_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(question_id) = 32 AND question_id NOT GLOB '*[^0-9a-f]*'), "
    "membership_loss_key TEXT NOT NULL UNIQUE "
    "CHECK (length(membership_loss_key) > 0 AND length(membership_loss_key) <= 256 "
    "AND membership_loss_key = trim(membership_loss_key)), "
    "identity_key TEXT NOT NULL "
    "REFERENCES watchlist_confirmed_memberships(identity_key) ON DELETE RESTRICT, "
    "status TEXT NOT NULL CHECK (status IN ('pending', 'invalidated', 'resolved')), "
    "detected_at TEXT NOT NULL CHECK (length(detected_at) > 0), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0), "
    "invalidated_at TEXT, "
    "resolved_at TEXT, "
    "CHECK ((status = 'pending' AND invalidated_at IS NULL AND resolved_at IS NULL) "
    "OR (status = 'invalidated' AND invalidated_at IS NOT NULL AND resolved_at IS NULL) "
    "OR (status = 'resolved' AND resolved_at IS NOT NULL AND invalidated_at IS NULL)))"
)
_DDL_WATCHLIST_REMOVAL_QUESTION_REPORTS = (
    "CREATE TABLE watchlist_removal_question_reports ("
    "question_id TEXT NOT NULL "
    "REFERENCES watchlist_removal_questions(question_id) ON DELETE RESTRICT, "
    "report_id TEXT NOT NULL "
    "REFERENCES report_keys(report_id) ON DELETE RESTRICT, "
    "PRIMARY KEY (question_id, report_id))"
)
_DDL_IDX_WATCHLIST_REMOVAL_ONE_PENDING = (
    "CREATE UNIQUE INDEX idx_watchlist_removal_one_pending "
    "ON watchlist_removal_questions (identity_key) WHERE status = 'pending'"
)

_V2_ADDED_OBJECTS: tuple[tuple[str, str, str], ...] = (
    ("table", "watchlist_sync_states", _DDL_WATCHLIST_SYNC_STATES),
    ("index", "idx_watchlist_sync_identity", _DDL_IDX_WATCHLIST_SYNC_IDENTITY),
    ("table", "watchlist_confirmed_memberships", _DDL_WATCHLIST_CONFIRMED_MEMBERSHIPS),
    ("table", "watchlist_removal_questions", _DDL_WATCHLIST_REMOVAL_QUESTIONS),
    ("table", "watchlist_removal_question_reports", _DDL_WATCHLIST_REMOVAL_QUESTION_REPORTS),
    ("index", "idx_watchlist_removal_one_pending", _DDL_IDX_WATCHLIST_REMOVAL_ONE_PENDING),
)
_V2_OBJECTS: tuple[tuple[str, str, str], ...] = tuple(
    ("trigger", "trg_watchlist_intents_transition", _DDL_TRG_INTENT_TRANSITION_V2)
    if name == "trg_watchlist_intents_transition"
    else (kind, name, sql)
    for kind, name, sql in _V1_OBJECTS
) + _V2_ADDED_OBJECTS

# Schema v3 adds content-free replica tombstones recorded during offline R2 restore
# so older report envelopes can never revive a deleted report on replay.
_DDL_REPLICA_TOMBSTONES = (
    "CREATE TABLE replica_tombstones ("
    "report_id TEXT PRIMARY KEY NOT NULL "
    "CHECK (length(report_id) = 32 AND report_id NOT GLOB '*[^0-9a-f]*'), "
    "generation INTEGER NOT NULL CHECK (generation >= 2), "
    "deleted_at TEXT NOT NULL CHECK (length(deleted_at) > 0))"
)
_DDL_TRG_REPLICA_TOMBSTONES_GUARD = (
    "CREATE TRIGGER trg_replica_tombstones_monotone "
    "BEFORE UPDATE ON replica_tombstones "
    "WHEN NEW.generation < OLD.generation "
    "BEGIN SELECT RAISE(ABORT, 'replica tombstone generation regression'); END"
)

_V3_ADDED_OBJECTS: tuple[tuple[str, str, str], ...] = (
    ("table", "replica_tombstones", _DDL_REPLICA_TOMBSTONES),
    ("trigger", "trg_replica_tombstones_monotone", _DDL_TRG_REPLICA_TOMBSTONES_GUARD),
)
_V3_OBJECTS: tuple[tuple[str, str, str], ...] = _V2_OBJECTS + _V3_ADDED_OBJECTS

# Schema v4 persists deferred (dismissed) removal questions without clearing them
# permanently, and fixes trg_watchlist_intents_transition to permit retryable -> pending
# on explicit owner retry or validated instrument resolution.
_DDL_TRG_INTENT_TRANSITION_V4 = (
    "CREATE TRIGGER trg_watchlist_intents_transition "
    "BEFORE UPDATE OF status ON watchlist_intents "
    "WHEN OLD.status != NEW.status AND NOT ("
    "(OLD.status = 'pending' AND NEW.status IN ('claimed', 'cancelled')) "
    "OR (OLD.status = 'retryable' AND NEW.status IN ('pending', 'claimed', 'cancelled')) "
    "OR (OLD.status = 'claimed' AND NEW.status IN ('done', 'retryable', 'failed', 'cancelled')) "
    "OR (OLD.status = 'failed' AND NEW.status IN ('pending', 'cancelled'))) "
    "BEGIN SELECT RAISE(ABORT, 'invalid watchlist intent transition'); END"
)
_DDL_WATCHLIST_REMOVAL_DEFERRALS = (
    "CREATE TABLE watchlist_removal_deferrals ("
    "question_id TEXT PRIMARY KEY NOT NULL "
    "REFERENCES watchlist_removal_questions(question_id) ON DELETE RESTRICT, "
    "dismissed_at TEXT NOT NULL CHECK (length(dismissed_at) > 0), "
    "updated_at TEXT NOT NULL CHECK (length(updated_at) > 0))"
)
_V4_ADDED_OBJECTS: tuple[tuple[str, str, str], ...] = (
    ("table", "watchlist_removal_deferrals", _DDL_WATCHLIST_REMOVAL_DEFERRALS),
)
_V4_OBJECTS: tuple[tuple[str, str, str], ...] = tuple(
    ("trigger", "trg_watchlist_intents_transition", _DDL_TRG_INTENT_TRANSITION_V4)
    if name == "trg_watchlist_intents_transition"
    else (kind, name, sql)
    for kind, name, sql in _V3_OBJECTS
) + _V4_ADDED_OBJECTS

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: tuple(sql for _, _, sql in _V1_OBJECTS),
    2: (
        "DROP TRIGGER trg_watchlist_intents_transition",
        _DDL_TRG_INTENT_TRANSITION_V2,
        *(sql for _, _, sql in _V2_ADDED_OBJECTS),
    ),
    3: tuple(sql for _, _, sql in _V3_ADDED_OBJECTS),
    4: (
        "DROP TRIGGER trg_watchlist_intents_transition",
        _DDL_TRG_INTENT_TRANSITION_V4,
        *(sql for _, _, sql in _V4_ADDED_OBJECTS),
    ),
}
SCHEMAS: dict[int, list[tuple[str, str, str]]] = {
    1: sorted(_V1_OBJECTS, key=lambda item: item[1]),
    2: sorted(_V2_OBJECTS, key=lambda item: item[1]),
    3: sorted(_V3_OBJECTS, key=lambda item: item[1]),
    4: sorted(_V4_OBJECTS, key=lambda item: item[1]),
}

_ERRORS = {
    "path": (
        "Privater Berichtsspeicher nicht verfügbar: absolutes, eigenes Verzeichnis "
        "außerhalb von Snapshot, Legacy-Ablage, Ad-hoc-Ordner und statischen Dateien erforderlich."
    ),
    "permissions": (
        "Privater Berichtsspeicher verweigert: eigenes Verzeichnis (0700) und reguläre "
        "Dateien (0600) ohne Symlinks erforderlich."
    ),
    "incompatible": (
        "Berichtsdatenbank hat ein unbekanntes oder inkompatibles Schema; "
        "keine automatische Neuerstellung oder Kürzung."
    ),
    "corrupt": (
        "Berichtsdatenbank ist beschädigt; geschützte Sicherung prüfen. "
        "Keine automatische Neuerstellung."
    ),
    "busy": "Berichtsdatenbank ist gerade gesperrt; Änderung nicht gespeichert.",
    "conflict": "Widersprüchliche Daten für denselben Berichtsschlüssel oder Vorgang.",
    "deleted_replay": "Der Bericht zu diesem Lauf wurde bereits gelöscht und wird nicht erneut angelegt.",
    "not_found": "Der angeforderte Bericht oder Eintrag wurde nicht gefunden.",
    "transition": "Ungültiger Statusübergang für diesen Synchronisationsauftrag.",
    "dispatched": (
        "Bereits abgesendeter Auftrag muss zuerst abgeglichen werden und "
        "kann nicht blind abgebrochen werden."
    ),
    "invalid_input": "Ungültige Eingabe für den Berichtsspeicher.",
    "data": "Berichtsdatenbank enthält ungültige Daten.",
    "stale_version": "Der Bericht wurde zwischenzeitlich geändert. Bitte neu laden.",
    "question_not_pending": "Diese Entfernungsrückfrage ist nicht mehr offen.",
    "question_mismatch": "Die übermittelten Berichte oder Schlüssel passen nicht zur Rückfrage.",
    "membership_not_absent": (
        "Löschen blockiert: Die Watchlist-Zugehörigkeit ist nicht mehr als entfernt bestätigt."
    ),
    "membership_ambiguous": (
        "Löschen blockiert: Die Watchlist-Zugehörigkeit ist mehrdeutig."
    ),
}


class ReportStoreError(ValueError):
    """Fixed error codes and German messages; never leaks paths, SQL errors or payloads."""

    def __init__(self, code: str) -> None:
        """:param code: Stable error code from ``_ERRORS``."""
        self.code = code
        super().__init__(_ERRORS[code])


class IdentityStatus(StrEnum):
    """Verification state of a stored listing identity link."""

    PROVISIONAL = "provisional"
    VERIFIED = "verified"


class WatchlistIntentStatus(StrEnum):
    """Lifecycle states of a durable watchlist membership intent."""

    PENDING = "pending"
    CLAIMED = "claimed"
    RETRYABLE = "retryable"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ReplicaOpType(StrEnum):
    """Replication operation queued for the independent private R2 store."""

    UPSERT = "upsert"
    DELETE = "delete"


class ReplicaOpStatus(StrEnum):
    """Lifecycle states of a durable R2 replication operation."""

    PENDING = "pending"
    CLAIMED = "claimed"
    RETRYABLE = "retryable"
    ACKED = "acked"
    FAILED = "failed"
    SUPERSEDED = "superseded"


class RemovalDecisionKind(StrEnum):
    """Explicit owner choice after a confirmed watchlist membership loss."""

    KEEP = "keep"
    DELETE = "delete"


class WatchlistSyncPhase(StrEnum):
    """Durable operational phase of a watchlist membership delivery."""

    QUEUED = "queued"
    DISPATCHED = "dispatched"
    PAUSED = "paused"
    DONE = "done"
    CANCELLED = "cancelled"


class WatchlistRecoveryAction(StrEnum):
    """Suggested owner or scheduler recovery action without private payloads."""

    NONE = "none"
    WAIT_RETRY = "wait_retry"
    EXPLICIT_RETRY = "explicit_retry"
    RECONCILE = "reconcile"
    MANUAL_REVIEW = "manual_review"
    FIX_CREDENTIALS = "fix_credentials"
    FIX_LAYOUT = "fix_layout"


class MembershipOrigin(StrEnum):
    """How a confirmed Watchlist membership was first recorded."""

    APP_CREATED = "app_created"
    OBSERVED = "observed"


class MembershipState(StrEnum):
    """Latest verified presence state for a confirmed Watchlist membership."""

    PRESENT = "present"
    ABSENT = "absent"


class RemovalQuestionStatus(StrEnum):
    """Lifecycle states of a pending owner question after confirmed removal."""

    PENDING = "pending"
    INVALIDATED = "invalidated"
    RESOLVED = "resolved"


@dataclass(frozen=True, slots=True)
class WatchlistSyncState:
    """Content-free delivery state for one watchlist intent."""

    intent_id: str
    phase: WatchlistSyncPhase
    identity_digest: str | None
    retry_step: int
    total_attempts: int
    dispatched_at: datetime | None
    last_attempt_at: datetime | None
    last_outcome: str | None
    last_error_code: str | None
    recovery_action: WatchlistRecoveryAction
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ConfirmedMembership:
    """Confirmed Watchlist membership keyed by stable ISIN or exact listing tuple."""

    identity_key: str
    identity_kind: str
    isin: str | None
    symbol: str | None
    venue: str | None
    currency: str | None
    origin: MembershipOrigin
    state: MembershipState
    confirmed_at: datetime
    last_seen_at: datetime
    absent_since: datetime | None = None


@dataclass(frozen=True, slots=True)
class RemovalQuestion:
    """Pending, invalidated or resolved owner question after verified removal."""

    question_id: str
    membership_loss_key: str
    identity_key: str
    status: RemovalQuestionStatus
    affected_report_ids: tuple[str, ...]
    detected_at: datetime
    updated_at: datetime
    invalidated_at: datetime | None = None
    resolved_at: datetime | None = None
    dismissed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """Explicitly verified identity metadata supplied outside the untrusted report."""

    instrument_id: str
    source: str
    verified_at: datetime

    def __post_init__(self) -> None:
        _require_clean_text(self.instrument_id, MAX_KEY_LENGTH)
        _require_clean_text(self.source, MAX_SOURCE_LENGTH)
        _require_utc(self.verified_at)


@dataclass(frozen=True, slots=True)
class ReportIdentity:
    """Separated identity link retaining the listing's original source."""

    symbol: str
    venue: str
    currency: str
    isin: str | None
    share_form: str | None
    status: IdentityStatus
    original_source: str
    verified_instrument_id: str | None = None
    verified_source: str | None = None
    verified_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class StoredReport:
    """Immutable stored report with its server metadata, identity link and generation."""

    report_id: str
    generation: int
    ingested: IngestedReport
    identity: ReportIdentity
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class DcfRevision:
    """One append-only DCF scenario revision attached to a stored report."""

    report_id: str
    revision_number: int
    revision_id: str
    generation: int
    idempotency_key: str
    calculated_at: datetime
    recorded_at: datetime
    scenarios: ReportScenarios
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class WatchlistIntent:
    """Content-free pending action to ensure watchlist membership."""

    intent_id: str
    report_id: str
    status: WatchlistIntentStatus
    attempts: int
    max_attempts: int
    next_attempt_at: datetime
    created_at: datetime
    updated_at: datetime
    claim_token: str | None = None
    claimed_at: datetime | None = None
    last_error_code: str | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReplicaOp:
    """Content-free R2 replication operation keyed by opaque report ID and generation."""

    op_id: str
    report_id: str
    generation: int
    op_type: ReplicaOpType
    status: ReplicaOpStatus
    attempts: int
    max_attempts: int
    next_attempt_at: datetime
    created_at: datetime
    updated_at: datetime
    claim_token: str | None = None
    claimed_at: datetime | None = None
    last_error_code: str | None = None
    finished_at: datetime | None = None
    superseded_by_generation: int | None = None


@dataclass(frozen=True, slots=True)
class SaveReportResult:
    """Result of committing a report together with its intent and replica operation."""

    report: StoredReport
    created: bool
    intent: WatchlistIntent
    replica_op: ReplicaOp


@dataclass(frozen=True, slots=True)
class DeleteReportResult:
    """Summary of a confirmed deletion and its durable follow-up records."""

    report_id: str
    deleted: bool
    generation: int
    cancelled_intent: WatchlistIntent | None
    delete_op: ReplicaOp


@dataclass(frozen=True, slots=True)
class RemovalDecision:
    """Durable owner decision keyed to an exact membership loss and affected report IDs."""

    decision_id: str
    membership_loss_key: str
    decision: RemovalDecisionKind
    affected_report_ids: tuple[str, ...]
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class HistoryCursor:
    """Stable keyset cursor matching ``(completed_at DESC, archived_at DESC, report_id ASC)``."""

    completed_epoch_us: int
    archived_epoch_us: int
    report_id: str

    def __post_init__(self) -> None:
        if type(self.completed_epoch_us) is not int or type(self.archived_epoch_us) is not int:
            raise ReportStoreError("invalid_input")
        _require_opaque_id(self.report_id)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """Compact summary row returned by bounded history pagination."""

    report_id: str
    origin: ReportOrigin
    run_id: str
    generation: int
    completed_at: datetime
    as_of: date | datetime
    archived_at: datetime
    identity: ReportIdentity
    latest_dcf_revision: int | None
    watchlist_status: WatchlistIntentStatus | None
    replica_status: ReplicaOpStatus | None
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ReplicaSource:
    """Authoritative local snapshot used to build an R2 report or tombstone envelope."""

    report_id: str
    state: str
    generation: int
    created_at: datetime
    deleted_at: datetime | None = None
    origin: ReportOrigin | None = None
    run_id: str | None = None
    archived_at: datetime | None = None
    payload_sha256: str | None = None
    report: AnalysisReport | None = None
    identity: ReportIdentity | None = None
    dcf_revisions: tuple[DcfRevision, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplicaStatusRow:
    """Content-free join of local report state and its latest R2 replica operation."""

    report_id: str
    local_state: str
    local_generation: int
    op_id: str | None
    op_type: ReplicaOpType | None
    replica_status: ReplicaOpStatus | None
    replica_generation: int | None
    attempts: int
    max_attempts: int
    next_attempt_at: datetime | None
    last_error_code: str | None
    updated_at: datetime | None
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class HistoryPage:
    """One bounded page of report history and its optional continuation cursor."""

    items: tuple[HistoryEntry, ...]
    next_cursor: HistoryCursor | None


@dataclass(frozen=True, slots=True)
class ReportKeyLookup:
    """Active report, deletion marker, or absent key when both fields are empty."""

    report: StoredReport | None = None
    deleted: bool = False


@runtime_checkable
class AnalysisReportRepository(Protocol):
    """Repository boundary allowing later hosted storage without changing callers."""

    def save_report(
        self,
        ingested: IngestedReport,
        *,
        original_source: str | None = None,
        verified_identity: VerifiedIdentity | None = None,
    ) -> SaveReportResult:
        """Store an accepted report atomically with its intent and R2 replica op."""
        ...

    def get_report(self, report_id: str) -> StoredReport | None:
        """Return an active report by opaque ID, or ``None`` if absent or deleted."""
        ...

    def get_report_by_key(self, origin: ReportOrigin, run_id: str) -> StoredReport | None:
        """Return an active report by ``(origin, run_id)``, or ``None`` if absent or deleted."""
        ...

    def lookup_report_key(self, origin: ReportOrigin, run_id: str) -> ReportKeyLookup:
        """Read an active report or detect a deleted or absent key without deleted content."""
        ...

    def list_history(
        self,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: HistoryCursor | None = None,
        symbol: str | None = None,
        venue: str | None = None,
        currency: str | None = None,
        identity_status: IdentityStatus | None = None,
    ) -> HistoryPage:
        """Return one bounded page ordered by analysis time descending."""
        ...

    def attach_dcf_revision(
        self,
        report_id: str,
        scenarios: ReportScenarios,
        *,
        calculated_at: datetime,
        idempotency_key: str,
    ) -> tuple[DcfRevision, bool]:
        """Attach an immutable DCF revision and enqueue a higher-generation R2 upsert."""
        ...

    def list_dcf_revisions(self, report_id: str) -> tuple[DcfRevision, ...]:
        """Return all DCF revisions of an active report in revision order."""
        ...

    def get_dcf_revision(self, report_id: str, revision_number: int) -> DcfRevision | None:
        """Return one DCF revision of an active report, or ``None``."""
        ...

    def claim_intent(
        self, intent_id: str | None = None, *, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> WatchlistIntent | None:
        """Claim a due watchlist intent for an active report."""
        ...

    def retry_intent(
        self,
        intent_id: str,
        *,
        claim_token: str,
        retry_after_seconds: int = DEFAULT_RETRY_AFTER_SECONDS,
        error_code: str = "transient_error",
        permanent: bool = False,
    ) -> WatchlistIntent:
        """Return a claimed intent to ``retryable`` or mark it ``failed``."""
        ...

    def finish_intent(self, intent_id: str, *, claim_token: str) -> WatchlistIntent:
        """Mark a claimed intent as ``done`` for an active report."""
        ...

    def claim_replica_op(
        self, op_id: str | None = None, *, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> ReplicaOp | None:
        """Claim a due R2 replication operation."""
        ...

    def retry_replica_op(
        self,
        op_id: str,
        *,
        claim_token: str,
        retry_after_seconds: int = DEFAULT_RETRY_AFTER_SECONDS,
        error_code: str = "transient_error",
        permanent: bool = False,
    ) -> ReplicaOp:
        """Return a claimed replica op to ``retryable`` or mark it ``failed``."""
        ...

    def finish_replica_op(self, op_id: str, *, claim_token: str) -> ReplicaOp:
        """Mark a claimed replica op as ``acked``."""
        ...

    def delete_report(self, report_id: str) -> DeleteReportResult:
        """Permanently delete a report, its revisions and unsent membership work."""
        ...

    def record_removal_decision(
        self,
        membership_loss_key: str,
        report_ids: Sequence[str],
        decision: RemovalDecisionKind,
    ) -> tuple[RemovalDecision, bool]:
        """Record an explicit owner decision for an exact membership loss."""
        ...

    def get_removal_decision(self, membership_loss_key: str) -> RemovalDecision | None:
        """Return the recorded decision for ``membership_loss_key``, or ``None``."""
        ...


def _require_utc(value: object) -> datetime:
    """Validate an aware UTC datetime object."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ReportStoreError("invalid_input")
    return value.astimezone(UTC)


def _to_epoch_us(value: datetime) -> int:
    """Convert an aware UTC datetime to exact microseconds since Unix epoch."""
    delta = _require_utc(value) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _parse_utc(value: object) -> datetime:
    """Parse a stored UTC ISO-8601 timestamp."""
    if type(value) is not str:
        raise ReportStoreError("data")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ReportStoreError("data") from None
    if parsed.utcoffset() != timedelta(0):
        raise ReportStoreError("data")
    return parsed.astimezone(UTC)


def _parse_as_of(value: object) -> date | datetime:
    """Parse a stored ISO date or UTC timestamp."""
    if type(value) is not str:
        raise ReportStoreError("data")
    if len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ReportStoreError("data") from None
    return _parse_utc(value)


def _require_opaque_id(value: object) -> str:
    """Validate a 32-char lowercase hex opaque identifier."""
    if type(value) is not str or not _HEX32_RE.fullmatch(value):
        raise ReportStoreError("invalid_input")
    return value


def _require_clean_text(value: object, max_length: int) -> str:
    """Validate a trimmed, non-blank single-line string without control chars."""
    if type(value) is not str or not value or len(value) > max_length:
        raise ReportStoreError("invalid_input")
    if value != value.strip() or _FORBIDDEN_CONTROL_RE.search(value):
        raise ReportStoreError("invalid_input")
    return value


def _require_sha256_digest(value: object) -> str:
    """Validate a 64-char lowercase hex SHA-256 digest."""
    if type(value) is not str or not _SHA256_RE.fullmatch(value):
        raise ReportStoreError("invalid_input")
    return value


def _require_error_code(value: object) -> str:
    """Validate a short fixed error code so free-form text never enters sync queues."""
    if type(value) is not str or not _ERROR_CODE_RE.fullmatch(value):
        raise ReportStoreError("invalid_input")
    return value


def _sha256_hex(text: str) -> str:
    """Return the lowercase SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encode_scenarios(scenarios: ReportScenarios) -> str:
    """Serialize validated DCF scenarios deterministically with exact decimals."""
    if isinstance(scenarios, AvailableScenarios):
        body: dict[str, object] = {
            "status": "available",
            "origin": scenarios.origin,
            "as_of": _format_temporal(scenarios.as_of),
            "results": {
                scenario.value: {
                    "value_per_share": format(result.value_per_share, "f")
                    if result.value_per_share != 0
                    else "0",
                    "unit": result.unit,
                    "source_ids": list(result.source_ids),
                }
                for scenario, result in scenarios.by_scenario().items()
            },
            "note": scenarios.note,
        }
    elif isinstance(scenarios, UnavailableScenarios):
        body = {
            "status": "unavailable",
            "origin": scenarios.origin,
            "reason": scenarios.reason,
            "source_ids": list(scenarios.source_ids),
            "as_of": None if scenarios.as_of is None else _format_temporal(scenarios.as_of),
        }
    else:
        raise ReportStoreError("invalid_input")
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _format_temporal(value: date | datetime) -> str:
    """Format a date or UTC datetime canonically."""
    if isinstance(value, datetime):
        return _require_utc(value).isoformat()
    return value.isoformat()


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON object keys when loading stored DCF scenarios."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ReportStoreError("data")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    """Reject NaN/Infinity tokens when loading stored DCF scenarios."""
    raise ReportStoreError("data")


def _decode_scenarios(payload_json: str) -> ReportScenarios:
    """Reconstruct validated :data:`ReportScenarios` from canonical stored JSON."""
    try:
        raw = json.loads(
            payload_json,
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_constant,
        )
    except ReportStoreError:
        raise
    except (ValueError, RecursionError):
        raise ReportStoreError("data") from None
    if not isinstance(raw, dict):
        raise ReportStoreError("data")
    status = raw.get("status")
    try:
        if status == "available" and set(raw) == _AVAILABLE_SCENARIO_KEYS:
            results_raw = raw["results"]
            if not isinstance(results_raw, dict) or set(results_raw) != set(_SCENARIO_KEYS):
                raise ReportStoreError("data")
            parsed: dict[str, ScenarioResult] = {}
            for name in _SCENARIO_KEYS:
                item = results_raw[name]
                if not isinstance(item, dict) or set(item) != _SCENARIO_RESULT_KEYS:
                    raise ReportStoreError("data")
                raw_value = item["value_per_share"]
                raw_sources = item["source_ids"]
                if type(raw_value) is not str or not isinstance(raw_sources, list):
                    raise ReportStoreError("data")
                parsed[name] = ScenarioResult(
                    value_per_share=Decimal(raw_value),
                    unit=item["unit"],
                    source_ids=tuple(raw_sources),
                )
            return AvailableScenarios(
                origin=raw["origin"],
                as_of=_parse_as_of(raw["as_of"]),
                cautious=parsed["cautious"],
                base=parsed["base"],
                optimistic=parsed["optimistic"],
                note=raw["note"],
            )
        if status == "unavailable" and set(raw) == _UNAVAILABLE_SCENARIO_KEYS:
            raw_sources = raw["source_ids"]
            if not isinstance(raw_sources, list):
                raise ReportStoreError("data")
            return UnavailableScenarios(
                origin=raw["origin"],
                reason=raw["reason"],
                source_ids=tuple(raw_sources),
                as_of=None if raw["as_of"] is None else _parse_as_of(raw["as_of"]),
            )
    except (ArithmeticError, ReportValidationError, TypeError, ValueError):
        raise ReportStoreError("data") from None
    raise ReportStoreError("data")


def _check_private_regular(path: Path) -> None:
    """Reject symlinks, hardlinks, wrong owners or group/world permissions."""
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or (hasattr(os, "getuid") and info.st_uid != os.getuid())
        or (os.name == "posix" and info.st_mode & 0o177)
    ):
        raise ReportStoreError("permissions")


def _check_forbidden_location(resolved: Path, forbidden_roots: tuple[Path, ...]) -> None:
    """Refuse checkouts, runtime trees, snapshots, legacy stores, ad-hoc and public dirs."""
    module_root = Path(__file__).resolve()
    builtin_roots = (
        module_root.parents[2],
        module_root.parent / "web" / "static",
        Path(sys.prefix).resolve(),
        Path("/app"),
        Path("/tmp"),
        Path("/"),
    )
    for base in builtin_roots:
        if resolved == base or (
            base not in {Path("/"), Path("/tmp")} and resolved.is_relative_to(base)
        ):
            raise ReportStoreError("path")
    for root in forbidden_roots:
        if resolved == root or resolved.is_relative_to(root) or root.is_relative_to(resolved):
            raise ReportStoreError("path")
    for part in (resolved, *resolved.parents):
        if part.name in {"adhoc", "public", "static"} or part.name.endswith(".snapshot"):
            raise ReportStoreError("path")
        git = part / ".git"
        if (
            git.is_file()
            or (git / "HEAD").is_file()
            or ((part / "app.py").is_file() and (part / "pyproject.toml").is_file())
            or (part / "private.sqlite3").exists()
            or (part / "manifest.json").exists()
        ):
            raise ReportStoreError("path")


def _normalize_forbidden_roots(roots: Iterable[str | Path]) -> tuple[Path, ...]:
    """Validate and resolve caller-supplied forbidden directories."""
    resolved_roots: list[Path] = []
    for raw in roots:
        if not raw:
            raise ReportStoreError("path")
        try:
            root = Path(raw)
        except (TypeError, ValueError):
            raise ReportStoreError("path") from None
        if not root.is_absolute():
            raise ReportStoreError("path")
        resolved_roots.append(root.resolve(strict=False))
    return tuple(resolved_roots)


def _prepare_database_path(
    directory: str | Path, forbidden_roots: tuple[Path, ...]
) -> tuple[Path, bool]:
    """Validate private directory rules and exclusively create the DB file on first use."""
    if not directory:
        raise ReportStoreError("path")
    try:
        path = Path(directory)
    except (TypeError, ValueError):
        raise ReportStoreError("path") from None
    # Never accept relative paths, home expansion or implicit fallback locations.
    if not path.is_absolute():
        raise ReportStoreError("path")
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise ReportStoreError("permissions")
    resolved = path.resolve(strict=False)
    _check_forbidden_location(resolved, forbidden_roots)
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
    except PermissionError:
        raise ReportStoreError("permissions") from None
    except FileExistsError:
        raise ReportStoreError("path") from None
    except OSError:
        raise ReportStoreError("path") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or (hasattr(os, "getuid") and info.st_uid != os.getuid())
        or (os.name == "posix" and info.st_mode & 0o077)
    ):
        raise ReportStoreError("permissions")
    database = path / DATABASE_FILENAME
    created = False
    try:
        fd = os.open(
            database,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
    except FileExistsError:
        pass
    except PermissionError:
        raise ReportStoreError("permissions") from None
    except OSError:
        raise ReportStoreError("path") from None
    else:
        os.close(fd)
        created = True
    try:
        _check_private_regular(database)
        if not created:
            # Wait briefly if another process just created the file before its
            # initial schema commit; a permanently empty file still fails closed.
            deadline = time.monotonic() + 2.0
            while database.stat().st_size == 0:
                if time.monotonic() >= deadline:
                    raise ReportStoreError("incompatible")
                time.sleep(0.01)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(database) + suffix)
            try:
                _check_private_regular(sidecar)
            except FileNotFoundError:
                pass
    except PermissionError:
        raise ReportStoreError("permissions") from None
    except ReportStoreError:
        raise
    except OSError:
        raise ReportStoreError("path") from None
    return database, created


def _validate_existing_schema(connection: sqlite3.Connection) -> int:
    """Verify integrity, application ID, version and exact DDL without writing."""
    if [row[0] for row in connection.execute("PRAGMA quick_check").fetchall()] != ["ok"]:
        raise ReportStoreError("corrupt")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    application = connection.execute("PRAGMA application_id").fetchone()[0]
    if application != APPLICATION_ID or not 1 <= version <= SCHEMA_VERSION:
        raise ReportStoreError("incompatible")
    actual = [
        tuple(row)
        for row in connection.execute(
            "SELECT type, name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    if actual != SCHEMAS[version]:
        raise ReportStoreError("incompatible")
    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise ReportStoreError("corrupt")
    return version


def _migrate_schema(connection: sqlite3.Connection, *, created: bool) -> None:
    """Initialize a new DB or upgrade an older validated schema atomically."""
    if [row[0] for row in connection.execute("PRAGMA quick_check").fetchall()] != ["ok"]:
        raise ReportStoreError("corrupt")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    application = connection.execute("PRAGMA application_id").fetchone()[0]
    actual = [
        tuple(row)
        for row in connection.execute(
            "SELECT type, name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    if version == 0:
        if not created or application not in (0, APPLICATION_ID) or actual:
            raise ReportStoreError("incompatible")
    elif application != APPLICATION_ID or not 1 <= version <= SCHEMA_VERSION:
        raise ReportStoreError("incompatible")
    elif actual != SCHEMAS[version]:
        raise ReportStoreError("incompatible")
    for target in range(version + 1, SCHEMA_VERSION + 1):
        for statement in MIGRATIONS[target]:
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {target}")
    if version == 0:
        connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    upgraded = [
        tuple(row)
        for row in connection.execute(
            "SELECT type, name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    if upgraded != SCHEMAS[SCHEMA_VERSION]:
        raise ReportStoreError("incompatible")
    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise ReportStoreError("corrupt")


def _row_to_identity(row: sqlite3.Row) -> ReportIdentity:
    """Decode a ``report_identities`` row into :class:`ReportIdentity`."""
    try:
        status = IdentityStatus(row["identity_status"])
    except ValueError:
        raise ReportStoreError("data") from None
    return ReportIdentity(
        symbol=row["symbol"],
        venue=row["venue"],
        currency=row["currency"],
        isin=row["isin"],
        share_form=row["share_form"],
        status=status,
        original_source=row["original_source"],
        verified_instrument_id=row["verified_instrument_id"],
        verified_source=row["verified_source"],
        verified_at=None if row["verified_at"] is None else _parse_utc(row["verified_at"]),
    )


def _row_to_intent(row: sqlite3.Row) -> WatchlistIntent:
    """Decode a ``watchlist_intents`` row into :class:`WatchlistIntent`."""
    try:
        status = WatchlistIntentStatus(row["status"])
    except ValueError:
        raise ReportStoreError("data") from None
    return WatchlistIntent(
        intent_id=row["intent_id"],
        report_id=row["report_id"],
        status=status,
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        next_attempt_at=_parse_utc(row["next_attempt_at"]),
        created_at=_parse_utc(row["created_at"]),
        updated_at=_parse_utc(row["updated_at"]),
        claim_token=row["claim_token"],
        claimed_at=None if row["claimed_at"] is None else _parse_utc(row["claimed_at"]),
        last_error_code=row["last_error_code"],
        finished_at=None if row["finished_at"] is None else _parse_utc(row["finished_at"]),
    )


def _row_to_sync_state(row: sqlite3.Row) -> WatchlistSyncState:
    """Decode a ``watchlist_sync_states`` row into :class:`WatchlistSyncState`."""
    try:
        phase = WatchlistSyncPhase(row["phase"])
        recovery = WatchlistRecoveryAction(row["recovery_action"])
    except ValueError:
        raise ReportStoreError("data") from None
    return WatchlistSyncState(
        intent_id=row["intent_id"],
        phase=phase,
        identity_digest=row["identity_digest"],
        retry_step=row["retry_step"],
        total_attempts=row["total_attempts"],
        dispatched_at=None if row["dispatched_at"] is None else _parse_utc(row["dispatched_at"]),
        last_attempt_at=None if row["last_attempt_at"] is None else _parse_utc(row["last_attempt_at"]),
        last_outcome=row["last_outcome"],
        last_error_code=row["last_error_code"],
        recovery_action=recovery,
        updated_at=_parse_utc(row["updated_at"]),
    )


def _row_to_confirmed_membership(row: sqlite3.Row) -> ConfirmedMembership:
    """Decode a ``watchlist_confirmed_memberships`` row."""
    try:
        origin = MembershipOrigin(row["origin"])
        state = MembershipState(row["state"])
    except ValueError:
        raise ReportStoreError("data") from None
    return ConfirmedMembership(
        identity_key=row["identity_key"],
        identity_kind=row["identity_kind"],
        isin=row["isin"],
        symbol=row["symbol"],
        venue=row["venue"],
        currency=row["currency"],
        origin=origin,
        state=state,
        confirmed_at=_parse_utc(row["confirmed_at"]),
        last_seen_at=_parse_utc(row["last_seen_at"]),
        absent_since=None if row["absent_since"] is None else _parse_utc(row["absent_since"]),
    )


def _row_to_replica_op(row: sqlite3.Row) -> ReplicaOp:
    """Decode a ``replica_ops`` row into :class:`ReplicaOp`."""
    try:
        op_type = ReplicaOpType(row["op_type"])
        status = ReplicaOpStatus(row["status"])
    except ValueError:
        raise ReportStoreError("data") from None
    return ReplicaOp(
        op_id=row["op_id"],
        report_id=row["report_id"],
        generation=row["generation"],
        op_type=op_type,
        status=status,
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        next_attempt_at=_parse_utc(row["next_attempt_at"]),
        created_at=_parse_utc(row["created_at"]),
        updated_at=_parse_utc(row["updated_at"]),
        claim_token=row["claim_token"],
        claimed_at=None if row["claimed_at"] is None else _parse_utc(row["claimed_at"]),
        last_error_code=row["last_error_code"],
        finished_at=None if row["finished_at"] is None else _parse_utc(row["finished_at"]),
        superseded_by_generation=row["superseded_by_generation"],
    )


def _row_to_dcf_revision(row: sqlite3.Row) -> DcfRevision:
    """Decode a ``report_dcf_revisions`` row into :class:`DcfRevision`."""
    payload_json = row["payload_json"]
    if _sha256_hex(payload_json) != row["payload_sha256"]:
        raise ReportStoreError("corrupt")
    return DcfRevision(
        report_id=row["report_id"],
        revision_number=row["revision_number"],
        revision_id=row["revision_id"],
        generation=row["generation"],
        idempotency_key=row["idempotency_key"],
        calculated_at=_parse_utc(row["calculated_at"]),
        recorded_at=_parse_utc(row["recorded_at"]),
        scenarios=_decode_scenarios(payload_json),
        payload_sha256=row["payload_sha256"],
    )


def _row_to_stored_report(row: sqlite3.Row) -> StoredReport:
    """Decode a joined active report row into :class:`StoredReport`."""
    payload_json = row["payload_json"]
    if _sha256_hex(payload_json) != row["payload_sha256"]:
        raise ReportStoreError("corrupt")
    try:
        origin = ReportOrigin(row["origin"])
        report = decode_report(payload_json)
        ingested = bind_report(
            report,
            origin=origin,
            archived_at=_parse_utc(row["archived_at"]),
        )
    except (ReportValidationError, ValueError):
        raise ReportStoreError("data") from None
    return StoredReport(
        report_id=row["report_id"],
        generation=row["generation"],
        ingested=ingested,
        identity=_row_to_identity(row),
        payload_sha256=row["payload_sha256"],
    )


def _sqlite_error(error: sqlite3.Error) -> ReportStoreError:
    """Map raw SQLite failures to fixed safe error codes."""
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return ReportStoreError("busy")
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return ReportStoreError("corrupt")
    if code in (sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):
        return ReportStoreError("permissions")
    if code == sqlite3.SQLITE_CONSTRAINT:
        return ReportStoreError("conflict")
    return ReportStoreError("path")


class SqliteAnalysisReportStore:
    """Single-writer private SQLite implementation of :class:`AnalysisReportRepository`."""

    def __init__(
        self,
        directory: str | Path,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        id_factory: Callable[[], str] = lambda: uuid4().hex,
        forbidden_roots: Iterable[str | Path] = (),
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        failpoint: Callable[[str], None] | None = None,
    ) -> None:
        """Configure the private store without opening or touching the filesystem.

        :param directory: Absolute private directory outside snapshots, legacy stores,
            the ad-hoc cleanup root and static/public trees.
        :param clock: UTC clock callback used for operational timestamps.
        :param id_factory: Generator returning 32-char lowercase hex opaque IDs.
        :param forbidden_roots: Additional absolute roots the store must stay outside of.
        :param max_attempts: Maximum delivery attempts for intents and replica ops.
        :param failpoint: Optional stage callback for deterministic rollback tests.
        """
        if type(max_attempts) is not int or max_attempts < 1:
            raise ReportStoreError("invalid_input")
        self._directory = directory
        self._clock = clock
        self._id_factory = id_factory
        self._forbidden_roots = _normalize_forbidden_roots(forbidden_roots)
        self._max_attempts = max_attempts
        self._failpoint = failpoint

    def _now(self) -> tuple[datetime, str, int]:
        """Return the current clock timestamp as ``(datetime, iso_str, epoch_us)``."""
        now = _require_utc(self._clock())
        return now, now.isoformat(), _to_epoch_us(now)

    def _new_id(self) -> str:
        """Generate and validate a new opaque 32-char lowercase hex ID."""
        return _require_opaque_id(self._id_factory())

    def _hit(self, stage: str) -> None:
        """Invoke the optional failpoint hook at a transactional boundary."""
        if self._failpoint is not None:
            self._failpoint(stage)

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        """Open, validate/migrate and commit or roll back one isolated SQLite operation."""
        connection: sqlite3.Connection | None = None
        try:
            database, created = _prepare_database_path(self._directory, self._forbidden_roots)
            connection = sqlite3.connect(database, timeout=5.0, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA temp_store = MEMORY")
            if not created:
                # Inspect schema read-only first so incompatible or corrupt files
                # are never modified, truncated or migrated implicitly.
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == SCHEMA_VERSION:
                    _validate_existing_schema(connection)
                elif not write:
                    raise ReportStoreError("incompatible")
                else:
                    connection.execute("PRAGMA secure_delete = ON")
                    connection.execute("PRAGMA synchronous = FULL")
                    connection.execute("BEGIN IMMEDIATE")
                    _migrate_schema(connection, created=False)
                    connection.commit()
            else:
                connection.execute("PRAGMA secure_delete = ON")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("BEGIN IMMEDIATE")
                _migrate_schema(connection, created=True)
                connection.commit()
            if write:
                connection.execute("PRAGMA secure_delete = ON")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("BEGIN IMMEDIATE")
            else:
                connection.execute("BEGIN")
        except ReportStoreError:
            if connection is not None:
                connection.close()
            raise
        except sqlite3.Error as error:
            if connection is not None:
                connection.close()
            raise _sqlite_error(error) from None
        except PermissionError:
            if connection is not None:
                connection.close()
            raise ReportStoreError("permissions") from None
        except (OSError, RuntimeError):
            if connection is not None:
                connection.close()
            raise ReportStoreError("path") from None

        try:
            yield connection
            if write:
                connection.commit()
            else:
                connection.rollback()
        except ReportStoreError:
            raise
        except sqlite3.Error as error:
            raise _sqlite_error(error) from None
        finally:
            connection.close()

    def _fetch_active_report(
        self, connection: sqlite3.Connection, report_id: str
    ) -> StoredReport | None:
        """Load one active report joined with metadata, payload and identity."""
        row = connection.execute(
            "SELECT k.report_id, k.origin, k.generation, "
            "r.archived_at, p.payload_json, p.payload_sha256, "
            "i.symbol, i.venue, i.currency, i.isin, i.share_form, "
            "i.identity_status, i.original_source, "
            "i.verified_instrument_id, i.verified_source, i.verified_at "
            "FROM report_keys k "
            "JOIN report_records r ON r.report_id = k.report_id "
            "JOIN report_payloads p ON p.report_id = k.report_id "
            "JOIN report_identities i ON i.report_id = k.report_id "
            "WHERE k.report_id = ? AND k.state = 'active'",
            (report_id,),
        ).fetchone()
        return None if row is None else _row_to_stored_report(row)

    def save_report(
        self,
        ingested: IngestedReport,
        *,
        original_source: str | None = None,
        verified_identity: VerifiedIdentity | None = None,
    ) -> SaveReportResult:
        """Store an accepted report atomically with its intent and R2 replica op.

        Re-delivering the same ``(origin, run_id)`` with an identical normalized
        payload returns the existing record without creating duplicates. A changed
        payload raises ``ReportStoreError("conflict")``; replaying a deleted key
        raises ``ReportStoreError("deleted_replay")``.

        :param ingested: Validated :class:`IngestedReport` bound to server metadata.
        :param original_source: Listing provenance label; defaults to ``ingested.origin.value``.
        :param verified_identity: Explicit verification metadata; when omitted, the
            listing stays ``provisional`` even if it carries an ISIN.
        :return: :class:`SaveReportResult` with ``created=True`` only for new inserts.
        """
        if not isinstance(ingested, IngestedReport):
            raise ReportStoreError("invalid_input")
        if verified_identity is not None and not isinstance(verified_identity, VerifiedIdentity):
            raise ReportStoreError("invalid_input")
        report: AnalysisReport = ingested.report
        if report.schema_version != REPORT_SCHEMA_VERSION:
            raise ReportStoreError("invalid_input")
        source_label = (
            ingested.origin.value
            if original_source is None
            else _require_clean_text(original_source, MAX_SOURCE_LENGTH)
        )
        payload_json = encode_report(report)
        payload_sha256 = _sha256_hex(payload_json)
        archived_utc = _require_utc(ingested.archived_at)
        archived_at = archived_utc.isoformat()
        archived_epoch_us = _to_epoch_us(archived_utc)
        completed_utc = _require_utc(report.completed_at)
        completed_at = completed_utc.isoformat()
        completed_epoch_us = _to_epoch_us(completed_utc)
        as_of = _format_temporal(report.as_of)

        with self._transaction(write=True) as connection:
            existing = connection.execute(
                "SELECT report_id, payload_sha256, state FROM report_keys "
                "WHERE origin = ? AND run_id = ?",
                (ingested.origin.value, report.run_id),
            ).fetchone()
            if existing is not None:
                if existing["state"] == "deleted":
                    raise ReportStoreError("deleted_replay")
                if existing["payload_sha256"] != payload_sha256:
                    raise ReportStoreError("conflict")
                report_id = existing["report_id"]
                stored = self._fetch_active_report(connection, report_id)
                intent_row = connection.execute(
                    "SELECT * FROM watchlist_intents WHERE report_id = ?", (report_id,)
                ).fetchone()
                op_row = connection.execute(
                    "SELECT * FROM replica_ops WHERE report_id = ? "
                    "ORDER BY generation DESC LIMIT 1",
                    (report_id,),
                ).fetchone()
                if stored is None or intent_row is None or op_row is None:
                    raise ReportStoreError("corrupt")
                return SaveReportResult(
                    report=stored,
                    created=False,
                    intent=_row_to_intent(intent_row),
                    replica_op=_row_to_replica_op(op_row),
                )

            _, now_iso, now_epoch_us = self._now()
            report_id = self._new_id()
            intent_id = self._new_id()
            op_id = self._new_id()

            connection.execute(
                "INSERT INTO report_keys "
                "(report_id, origin, run_id, payload_sha256, state, generation, created_at, deleted_at) "
                "VALUES (?, ?, ?, ?, 'active', 1, ?, NULL)",
                (report_id, ingested.origin.value, report.run_id, payload_sha256, now_iso),
            )
            connection.execute(
                "INSERT INTO report_records "
                "(report_id, schema_version, completed_at, completed_epoch_us, "
                "as_of, archived_at, archived_epoch_us) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    report.schema_version,
                    completed_at,
                    completed_epoch_us,
                    as_of,
                    archived_at,
                    archived_epoch_us,
                ),
            )
            connection.execute(
                "INSERT INTO report_payloads (report_id, payload_json, payload_sha256) "
                "VALUES (?, ?, ?)",
                (report_id, payload_json, payload_sha256),
            )
            status = IdentityStatus.VERIFIED if verified_identity is not None else IdentityStatus.PROVISIONAL
            connection.execute(
                "INSERT INTO report_identities "
                "(report_id, symbol, venue, currency, isin, share_form, identity_status, "
                "original_source, verified_instrument_id, verified_source, verified_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    report.listing.symbol,
                    report.listing.venue,
                    report.listing.currency,
                    report.listing.isin,
                    None if report.listing.share_form is None else report.listing.share_form.value,
                    status.value,
                    source_label,
                    None if verified_identity is None else verified_identity.instrument_id,
                    None if verified_identity is None else verified_identity.source,
                    None if verified_identity is None else verified_identity.verified_at.isoformat(),
                ),
            )
            self._hit("after_report_record")

            connection.execute(
                "INSERT INTO watchlist_intents "
                "(intent_id, report_id, status, attempts, max_attempts, "
                "next_attempt_at, next_attempt_epoch_us, created_at, updated_at) "
                "VALUES (?, ?, 'pending', 0, ?, ?, ?, ?, ?)",
                (intent_id, report_id, self._max_attempts, now_iso, now_epoch_us, now_iso, now_iso),
            )
            self._hit("after_watchlist_intent")

            connection.execute(
                "INSERT INTO replica_ops "
                "(op_id, report_id, generation, op_type, status, attempts, max_attempts, "
                "next_attempt_at, next_attempt_epoch_us, created_at, updated_at) "
                "VALUES (?, ?, 1, 'upsert', 'pending', 0, ?, ?, ?, ?, ?)",
                (op_id, report_id, self._max_attempts, now_iso, now_epoch_us, now_iso, now_iso),
            )
            self._hit("after_replica_op")

            stored = self._fetch_active_report(connection, report_id)
            intent_row = connection.execute(
                "SELECT * FROM watchlist_intents WHERE intent_id = ?", (intent_id,)
            ).fetchone()
            op_row = connection.execute(
                "SELECT * FROM replica_ops WHERE op_id = ?", (op_id,)
            ).fetchone()
            if stored is None or intent_row is None or op_row is None:
                raise ReportStoreError("corrupt")
            return SaveReportResult(
                report=stored,
                created=True,
                intent=_row_to_intent(intent_row),
                replica_op=_row_to_replica_op(op_row),
            )

    def get_report(self, report_id: str) -> StoredReport | None:
        """Return an active report by opaque ID, or ``None`` if absent or deleted.

        :param report_id: Opaque 32-char lowercase hex report ID.
        :return: :class:`StoredReport` or ``None``.
        """
        _require_opaque_id(report_id)
        with self._transaction(write=False) as connection:
            return self._fetch_active_report(connection, report_id)

    def get_report_by_key(self, origin: ReportOrigin, run_id: str) -> StoredReport | None:
        """Return an active report by ``(origin, run_id)``, or ``None`` if absent or deleted.

        :param origin: Server-assigned report origin.
        :param run_id: Run identifier bound to that origin.
        :return: :class:`StoredReport` or ``None``.
        """
        return self.lookup_report_key(origin, run_id).report

    def lookup_report_key(self, origin: ReportOrigin, run_id: str) -> ReportKeyLookup:
        """Read a report key and any active report in one read transaction.

        :param origin: Server-assigned report origin.
        :param run_id: Run identifier bound to that origin.
        :return: The active report, a content-free deletion marker, or an absent key.
        """
        if not isinstance(origin, ReportOrigin):
            raise ReportStoreError("invalid_input")
        normalized_run_id = _require_clean_text(run_id, MAX_KEY_LENGTH)
        with self._transaction(write=False) as connection:
            row = connection.execute(
                "SELECT report_id, state FROM report_keys WHERE origin = ? AND run_id = ?",
                (origin.value, normalized_run_id),
            ).fetchone()
            if row is None:
                return ReportKeyLookup()
            if row["state"] == "deleted":
                return ReportKeyLookup(deleted=True)
            return ReportKeyLookup(report=self._fetch_active_report(connection, row["report_id"]))

    def list_history(
        self,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: HistoryCursor | None = None,
        symbol: str | None = None,
        venue: str | None = None,
        currency: str | None = None,
        identity_status: IdentityStatus | None = None,
        instrument_id: str | None = None,
    ) -> HistoryPage:
        """Return bounded history sorted by analysis time descending with stable tie-breakers.

        :param limit: Maximum entries to return (``1..200``).
        :param cursor: Optional continuation cursor from the previous page.
        :param symbol: Optional exact listing symbol filter.
        :param venue: Optional exact listing venue filter.
        :param currency: Optional exact listing currency filter.
        :param identity_status: Optional filter for ``provisional`` or ``verified`` links.
        :param instrument_id: Optional exact verified instrument ID filter.
        :return: :class:`HistoryPage` with entries and optional next cursor.
        """
        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ReportStoreError("invalid_input")
        if cursor is not None and not isinstance(cursor, HistoryCursor):
            raise ReportStoreError("invalid_input")
        if identity_status is not None and not isinstance(identity_status, IdentityStatus):
            raise ReportStoreError("invalid_input")

        clauses = ["k.state = 'active'"]
        params: list[object] = []
        if symbol is not None:
            clauses.append("i.symbol = ?")
            params.append(_require_clean_text(symbol, 32))
        if venue is not None:
            clauses.append("i.venue = ?")
            params.append(_require_clean_text(venue, 64))
        if currency is not None:
            clauses.append("i.currency = ?")
            params.append(_require_clean_text(currency, 8))
        if identity_status is not None:
            clauses.append("i.identity_status = ?")
            params.append(identity_status.value)
        if instrument_id is not None:
            clauses.append("i.verified_instrument_id = ?")
            params.append(_require_clean_text(instrument_id, MAX_KEY_LENGTH))
        if cursor is not None:
            clauses.append(
                "(r.completed_epoch_us < ? "
                "OR (r.completed_epoch_us = ? AND r.archived_epoch_us < ?) "
                "OR (r.completed_epoch_us = ? AND r.archived_epoch_us = ? AND r.report_id > ?))"
            )
            params.extend((
                cursor.completed_epoch_us,
                cursor.completed_epoch_us,
                cursor.archived_epoch_us,
                cursor.completed_epoch_us,
                cursor.archived_epoch_us,
                cursor.report_id,
            ))
        params.append(limit + 1)
        sql = (
            "SELECT k.report_id, k.origin, k.run_id, k.generation, "
            "r.completed_at, r.completed_epoch_us, r.as_of, r.archived_at, r.archived_epoch_us, "
            "i.symbol, i.venue, i.currency, i.isin, i.share_form, "
            "i.identity_status, i.original_source, "
            "i.verified_instrument_id, i.verified_source, i.verified_at, "
            "(SELECT json_extract(p.payload_json, '$.listing.name') FROM report_payloads p "
            " WHERE p.report_id = k.report_id) AS name, "
            "(SELECT MAX(d.revision_number) FROM report_dcf_revisions d "
            " WHERE d.report_id = k.report_id) AS latest_dcf_revision, "
            "w.status AS watchlist_status, "
            "(SELECT o.status FROM replica_ops o "
            " WHERE o.report_id = k.report_id ORDER BY o.generation DESC LIMIT 1) AS replica_status "
            "FROM report_keys k "
            "JOIN report_records r ON r.report_id = k.report_id "
            "JOIN report_identities i ON i.report_id = k.report_id "
            "LEFT JOIN watchlist_intents w ON w.report_id = k.report_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY r.completed_epoch_us DESC, r.archived_epoch_us DESC, r.report_id ASC "
            "LIMIT ?"
        )
        with self._transaction(write=False) as connection:
            rows = connection.execute(sql, params).fetchall()
        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items: list[HistoryEntry] = []
        for row in page_rows:
            try:
                origin = ReportOrigin(row["origin"])
                watchlist_status = (
                    None
                    if row["watchlist_status"] is None
                    else WatchlistIntentStatus(row["watchlist_status"])
                )
                replica_status = (
                    None
                    if row["replica_status"] is None
                    else ReplicaOpStatus(row["replica_status"])
                )
            except ValueError:
                raise ReportStoreError("data") from None
            items.append(
                HistoryEntry(
                    report_id=row["report_id"],
                    origin=origin,
                    run_id=row["run_id"],
                    generation=row["generation"],
                    completed_at=_parse_utc(row["completed_at"]),
                    as_of=_parse_as_of(row["as_of"]),
                    archived_at=_parse_utc(row["archived_at"]),
                    identity=_row_to_identity(row),
                    latest_dcf_revision=row["latest_dcf_revision"],
                    watchlist_status=watchlist_status,
                    replica_status=replica_status,
                    name=row["name"],
                )
            )
        next_cursor = None
        if has_more and page_rows:
            last = page_rows[-1]
            next_cursor = HistoryCursor(
                completed_epoch_us=last["completed_epoch_us"],
                archived_epoch_us=last["archived_epoch_us"],
                report_id=last["report_id"],
            )
        return HistoryPage(items=tuple(items), next_cursor=next_cursor)

    def attach_dcf_revision(
        self,
        report_id: str,
        scenarios: ReportScenarios,
        *,
        calculated_at: datetime,
        idempotency_key: str,
    ) -> tuple[DcfRevision, bool]:
        """Attach an immutable DCF revision and queue a higher-generation R2 upsert.

        :param report_id: Opaque ID of an active report.
        :param scenarios: Validated :class:`AvailableScenarios` or :class:`UnavailableScenarios`.
        :param calculated_at: UTC timestamp of the confirmed DCF calculation.
        :param idempotency_key: Unique key per report preventing duplicate revisions on retry.
        :return: ``(revision, created)`` where ``created`` is False on idempotent replay.
        """
        _require_opaque_id(report_id)
        calc_utc = _require_utc(calculated_at)
        key = _require_clean_text(idempotency_key, MAX_KEY_LENGTH)
        payload_json = _encode_scenarios(scenarios)
        payload_sha256 = _sha256_hex(payload_json)

        with self._transaction(write=True) as connection:
            report_key = connection.execute(
                "SELECT state, generation FROM report_keys WHERE report_id = ?", (report_id,)
            ).fetchone()
            if report_key is None:
                raise ReportStoreError("not_found")
            if report_key["state"] == "deleted":
                raise ReportStoreError("deleted_replay")
            existing = connection.execute(
                "SELECT * FROM report_dcf_revisions "
                "WHERE report_id = ? AND idempotency_key = ?",
                (report_id, key),
            ).fetchone()
            if existing is not None:
                if existing["payload_sha256"] != payload_sha256:
                    raise ReportStoreError("conflict")
                return _row_to_dcf_revision(existing), False

            _, now_iso, now_epoch_us = self._now()
            new_generation = report_key["generation"] + 1
            revision_number = connection.execute(
                "SELECT COALESCE(MAX(revision_number), 0) + 1 FROM report_dcf_revisions "
                "WHERE report_id = ?",
                (report_id,),
            ).fetchone()[0]
            revision_id = self._new_id()
            op_id = self._new_id()

            connection.execute(
                "UPDATE report_keys SET generation = ? WHERE report_id = ?",
                (new_generation, report_id),
            )
            connection.execute(
                "INSERT INTO report_dcf_revisions "
                "(report_id, revision_number, revision_id, generation, idempotency_key, "
                "calculated_at, calculated_epoch_us, recorded_at, payload_json, payload_sha256) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    report_id,
                    revision_number,
                    revision_id,
                    new_generation,
                    key,
                    calc_utc.isoformat(),
                    _to_epoch_us(calc_utc),
                    now_iso,
                    payload_json,
                    payload_sha256,
                ),
            )
            self._hit("after_dcf_revision")

            # Supersede stale unacknowledged upserts so replication uploads the latest state.
            connection.execute(
                "UPDATE replica_ops SET status = 'superseded', claim_token = NULL, "
                "claimed_at = NULL, claimed_epoch_us = NULL, finished_at = ?, "
                "superseded_by_generation = ?, updated_at = ? "
                "WHERE report_id = ? AND op_type = 'upsert' "
                "AND status IN ('pending', 'retryable', 'claimed', 'failed')",
                (now_iso, new_generation, now_iso, report_id),
            )
            connection.execute(
                "INSERT INTO replica_ops "
                "(op_id, report_id, generation, op_type, status, attempts, max_attempts, "
                "next_attempt_at, next_attempt_epoch_us, created_at, updated_at) "
                "VALUES (?, ?, ?, 'upsert', 'pending', 0, ?, ?, ?, ?, ?)",
                (
                    op_id,
                    report_id,
                    new_generation,
                    self._max_attempts,
                    now_iso,
                    now_epoch_us,
                    now_iso,
                    now_iso,
                ),
            )
            self._hit("after_replica_op")
            row = connection.execute(
                "SELECT * FROM report_dcf_revisions WHERE report_id = ? AND revision_number = ?",
                (report_id, revision_number),
            ).fetchone()
            return _row_to_dcf_revision(row), True

    def list_dcf_revisions(self, report_id: str) -> tuple[DcfRevision, ...]:
        """Return all DCF revisions of an active report ordered by revision number ascending.

        :param report_id: Opaque ID of the report.
        :return: Tuple of :class:`DcfRevision` (empty if absent, deleted or no revisions).
        """
        _require_opaque_id(report_id)
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT d.* FROM report_dcf_revisions d "
                "JOIN report_keys k ON k.report_id = d.report_id "
                "WHERE d.report_id = ? AND k.state = 'active' "
                "ORDER BY d.revision_number ASC",
                (report_id,),
            ).fetchall()
        return tuple(_row_to_dcf_revision(row) for row in rows)

    def get_dcf_revision(self, report_id: str, revision_number: int) -> DcfRevision | None:
        """Return one DCF revision of an active report, or ``None`` if absent or deleted.

        :param report_id: Opaque ID of the report.
        :param revision_number: Positive 1-based revision number.
        :return: :class:`DcfRevision` or ``None``.
        """
        _require_opaque_id(report_id)
        if type(revision_number) is not int or revision_number < 1:
            raise ReportStoreError("invalid_input")
        with self._transaction(write=False) as connection:
            row = connection.execute(
                "SELECT d.* FROM report_dcf_revisions d "
                "JOIN report_keys k ON k.report_id = d.report_id "
                "WHERE d.report_id = ? AND d.revision_number = ? AND k.state = 'active'",
                (report_id, revision_number),
            ).fetchone()
        return None if row is None else _row_to_dcf_revision(row)

    def _claim_queue_row(
        self,
        connection: sqlite3.Connection,
        *,
        table: str,
        id_column: str,
        target_id: str | None,
        require_active: bool,
        lease_seconds: int,
    ) -> sqlite3.Row | None:
        """Claim one due item or reclaim an expired lease with a fresh claim token."""
        if type(lease_seconds) is not int or lease_seconds < 1:
            raise ReportStoreError("invalid_input")
        _, now_iso, now_epoch_us = self._now()
        lease_cutoff = now_epoch_us - lease_seconds * 1_000_000
        active_join = (
            "JOIN report_keys k ON k.report_id = q.report_id" if require_active else ""
        )
        active_clause = "AND k.state = 'active'" if require_active else ""
        where_target = f"AND q.{id_column} = ?" if target_id is not None else ""
        params: list[object] = [now_epoch_us, lease_cutoff]
        if target_id is not None:
            params.append(_require_opaque_id(target_id))
        while True:
            row = connection.execute(
                f"SELECT q.* FROM {table} q {active_join} "
                f"WHERE ((q.status IN ('pending', 'retryable') AND q.next_attempt_epoch_us <= ?) "
                f"OR (q.status = 'claimed' AND q.claimed_epoch_us <= ?)) "
                f"{active_clause} {where_target} "
                f"ORDER BY q.next_attempt_epoch_us ASC, q.created_at ASC, q.{id_column} ASC LIMIT 1",
                params,
            ).fetchone()
            if row is None:
                return None
            row_id = row[id_column]
            if row["attempts"] >= row["max_attempts"]:
                connection.execute(
                    f"UPDATE {table} SET status = 'failed', claim_token = NULL, "
                    "claimed_at = NULL, claimed_epoch_us = NULL, last_error_code = 'lease_exhausted', "
                    f"updated_at = ? WHERE {id_column} = ?",
                    (now_iso, row_id),
                )
                if table == "watchlist_intents":
                    connection.execute(
                        "UPDATE watchlist_sync_states SET phase = 'paused', "
                        "last_error_code = 'lease_exhausted', "
                        "recovery_action = CASE WHEN dispatched_at IS NOT NULL "
                        "THEN 'reconcile' ELSE 'manual_review' END, "
                        "updated_at = ? WHERE intent_id = ?",
                        (now_iso, row_id),
                    )
                if target_id is not None:
                    return None
                continue
            token = self._new_id()
            connection.execute(
                f"UPDATE {table} SET status = 'claimed', attempts = attempts + 1, "
                "claim_token = ?, claimed_at = ?, claimed_epoch_us = ?, updated_at = ? "
                f"WHERE {id_column} = ?",
                (token, now_iso, now_epoch_us, now_iso, row_id),
            )
            return connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} = ?", (row_id,)
            ).fetchone()

    def _retry_queue_row(
        self,
        connection: sqlite3.Connection,
        *,
        table: str,
        id_column: str,
        item_id: str,
        claim_token: str,
        retry_after_seconds: int,
        error_code: str,
        permanent: bool,
    ) -> sqlite3.Row:
        """Return a claimed queue row to ``retryable`` or mark it permanently ``failed``."""
        _require_opaque_id(item_id)
        _require_opaque_id(claim_token)
        _require_error_code(error_code)
        if type(retry_after_seconds) is not int or retry_after_seconds < 0:
            raise ReportStoreError("invalid_input")
        if type(permanent) is not bool:
            raise ReportStoreError("invalid_input")
        row = connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ?", (item_id,)
        ).fetchone()
        if row is None:
            raise ReportStoreError("not_found")
        if row["status"] != "claimed" or row["claim_token"] != claim_token:
            raise ReportStoreError("transition")
        now_dt, now_iso, _ = self._now()
        if permanent or row["attempts"] >= row["max_attempts"]:
            connection.execute(
                f"UPDATE {table} SET status = 'failed', claim_token = NULL, "
                "claimed_at = NULL, claimed_epoch_us = NULL, last_error_code = ?, updated_at = ? "
                f"WHERE {id_column} = ?",
                (error_code, now_iso, item_id),
            )
        else:
            next_dt = now_dt + timedelta(seconds=retry_after_seconds)
            connection.execute(
                f"UPDATE {table} SET status = 'retryable', claim_token = NULL, "
                "claimed_at = NULL, claimed_epoch_us = NULL, next_attempt_at = ?, "
                f"next_attempt_epoch_us = ?, last_error_code = ?, updated_at = ? "
                f"WHERE {id_column} = ?",
                (next_dt.isoformat(), _to_epoch_us(next_dt), error_code, now_iso, item_id),
            )
        return connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ?", (item_id,)
        ).fetchone()

    def _finish_queue_row(
        self,
        connection: sqlite3.Connection,
        *,
        table: str,
        id_column: str,
        item_id: str,
        claim_token: str,
        done_status: str,
        require_active: bool,
    ) -> sqlite3.Row:
        """Complete a claimed queue row while preventing stale or replayed acknowledgements."""
        _require_opaque_id(item_id)
        _require_opaque_id(claim_token)
        row = connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ?", (item_id,)
        ).fetchone()
        if row is None:
            raise ReportStoreError("not_found")
        if row["status"] != "claimed" or row["claim_token"] != claim_token:
            raise ReportStoreError("transition")
        if require_active:
            state = connection.execute(
                "SELECT state FROM report_keys WHERE report_id = ?", (row["report_id"],)
            ).fetchone()
            if state is None or state["state"] != "active":
                raise ReportStoreError("transition")
        _, now_iso, _ = self._now()
        connection.execute(
            f"UPDATE {table} SET status = ?, claim_token = NULL, claimed_at = NULL, "
            "claimed_epoch_us = NULL, last_error_code = NULL, finished_at = ?, updated_at = ? "
            f"WHERE {id_column} = ?",
            (done_status, now_iso, now_iso, item_id),
        )
        return connection.execute(
            f"SELECT * FROM {table} WHERE {id_column} = ?", (item_id,)
        ).fetchone()

    def claim_intent(
        self, intent_id: str | None = None, *, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> WatchlistIntent | None:
        """Claim a due watchlist intent belonging to an active report.

        :param intent_id: Optional specific intent ID to claim.
        :param lease_seconds: Seconds before an unfinished claim may be reclaimed.
        :return: Claimed :class:`WatchlistIntent`, or ``None`` if none is due.
        """
        with self._transaction(write=True) as connection:
            row = self._claim_queue_row(
                connection,
                table="watchlist_intents",
                id_column="intent_id",
                target_id=intent_id,
                require_active=True,
                lease_seconds=lease_seconds,
            )
        return None if row is None else _row_to_intent(row)

    def retry_intent(
        self,
        intent_id: str,
        *,
        claim_token: str,
        retry_after_seconds: int = DEFAULT_RETRY_AFTER_SECONDS,
        error_code: str = "transient_error",
        permanent: bool = False,
    ) -> WatchlistIntent:
        """Schedule a retry or fail a claimed watchlist intent.

        :param intent_id: Opaque intent ID.
        :param claim_token: Active claim token returned by :meth:`claim_intent`.
        :param retry_after_seconds: Backoff delay before the next claim attempt.
        :param error_code: Short fixed ASCII error code (no raw payloads).
        :param permanent: If True, mark ``failed`` instead of ``retryable``.
        :return: Updated :class:`WatchlistIntent`.
        """
        with self._transaction(write=True) as connection:
            row = self._retry_queue_row(
                connection,
                table="watchlist_intents",
                id_column="intent_id",
                item_id=intent_id,
                claim_token=claim_token,
                retry_after_seconds=retry_after_seconds,
                error_code=error_code,
                permanent=permanent,
            )
        return _row_to_intent(row)

    def finish_intent(self, intent_id: str, *, claim_token: str) -> WatchlistIntent:
        """Mark a claimed watchlist intent as ``done``.

        :param intent_id: Opaque intent ID.
        :param claim_token: Active claim token returned by :meth:`claim_intent`.
        :return: Updated :class:`WatchlistIntent`.
        """
        with self._transaction(write=True) as connection:
            row = self._finish_queue_row(
                connection,
                table="watchlist_intents",
                id_column="intent_id",
                item_id=intent_id,
                claim_token=claim_token,
                done_status=WatchlistIntentStatus.DONE.value,
                require_active=True,
            )
        return _row_to_intent(row)

    def claim_replica_op(
        self, op_id: str | None = None, *, lease_seconds: int = DEFAULT_LEASE_SECONDS
    ) -> ReplicaOp | None:
        """Claim a due R2 replication operation (upsert or durable delete).

        :param op_id: Optional specific operation ID to claim.
        :param lease_seconds: Seconds before an unfinished claim may be reclaimed.
        :return: Claimed :class:`ReplicaOp`, or ``None`` if none is due.
        """
        with self._transaction(write=True) as connection:
            row = self._claim_queue_row(
                connection,
                table="replica_ops",
                id_column="op_id",
                target_id=op_id,
                require_active=False,
                lease_seconds=lease_seconds,
            )
        return None if row is None else _row_to_replica_op(row)

    def retry_replica_op(
        self,
        op_id: str,
        *,
        claim_token: str,
        retry_after_seconds: int = DEFAULT_RETRY_AFTER_SECONDS,
        error_code: str = "transient_error",
        permanent: bool = False,
    ) -> ReplicaOp:
        """Schedule a retry or fail a claimed R2 replication operation.

        :param op_id: Opaque operation ID.
        :param claim_token: Active claim token returned by :meth:`claim_replica_op`.
        :param retry_after_seconds: Backoff delay before the next claim attempt.
        :param error_code: Short fixed ASCII error code (no raw payloads).
        :param permanent: If True, mark ``failed`` instead of ``retryable``.
        :return: Updated :class:`ReplicaOp`.
        """
        with self._transaction(write=True) as connection:
            row = self._retry_queue_row(
                connection,
                table="replica_ops",
                id_column="op_id",
                item_id=op_id,
                claim_token=claim_token,
                retry_after_seconds=retry_after_seconds,
                error_code=error_code,
                permanent=permanent,
            )
        return _row_to_replica_op(row)

    def finish_replica_op(self, op_id: str, *, claim_token: str) -> ReplicaOp:
        """Mark a claimed R2 replication operation as ``acked``.

        :param op_id: Opaque operation ID.
        :param claim_token: Active claim token returned by :meth:`claim_replica_op`.
        :return: Updated :class:`ReplicaOp`.
        """
        with self._transaction(write=True) as connection:
            row = self._finish_queue_row(
                connection,
                table="replica_ops",
                id_column="op_id",
                item_id=op_id,
                claim_token=claim_token,
                done_status=ReplicaOpStatus.ACKED.value,
                require_active=False,
            )
        return _row_to_replica_op(row)

    def _delete_report_in_tx(
        self, connection: sqlite3.Connection, report_id: str
    ) -> DeleteReportResult:
        """Execute a confirmed deletion inside the caller's writer transaction."""
        key_row = connection.execute(
            "SELECT state, generation FROM report_keys WHERE report_id = ?", (report_id,)
        ).fetchone()
        if key_row is None:
            raise ReportStoreError("not_found")
        if key_row["state"] == "deleted":
            intent_row = connection.execute(
                "SELECT * FROM watchlist_intents WHERE report_id = ?", (report_id,)
            ).fetchone()
            delete_row = connection.execute(
                "SELECT * FROM replica_ops WHERE report_id = ? AND op_type = 'delete' "
                "ORDER BY generation DESC LIMIT 1",
                (report_id,),
            ).fetchone()
            if delete_row is None:
                raise ReportStoreError("corrupt")
            return DeleteReportResult(
                report_id=report_id,
                deleted=False,
                generation=key_row["generation"],
                cancelled_intent=(
                    None
                    if intent_row is None or intent_row["status"] != WatchlistIntentStatus.CANCELLED.value
                    else _row_to_intent(intent_row)
                ),
                delete_op=_row_to_replica_op(delete_row),
            )

        _, now_iso, now_epoch_us = self._now()
        new_generation = key_row["generation"] + 1
        op_id = self._new_id()

        # Deleting report_records cascades to immutable payload, identity link
        # and all DCF revisions; secure_delete zeroes freed pages in SQLite.
        connection.execute("DELETE FROM report_records WHERE report_id = ?", (report_id,))
        connection.execute(
            "UPDATE report_keys SET state = 'deleted', generation = ?, deleted_at = ? "
            "WHERE report_id = ?",
            (new_generation, now_iso, report_id),
        )
        self._hit("after_report_delete")

        # Cancel any unsent or in-flight membership work without touching done rows.
        connection.execute(
            "UPDATE watchlist_intents SET status = 'cancelled', claim_token = NULL, "
            "claimed_at = NULL, claimed_epoch_us = NULL, last_error_code = 'report_deleted', "
            "finished_at = ?, updated_at = ? "
            "WHERE report_id = ? AND status IN ('pending', 'retryable', 'claimed', 'failed')",
            (now_iso, now_iso, report_id),
        )
        intent_row = connection.execute(
            "SELECT * FROM watchlist_intents WHERE report_id = ?", (report_id,)
        ).fetchone()
        if intent_row is not None and intent_row["status"] == WatchlistIntentStatus.CANCELLED.value:
            connection.execute(
                "UPDATE watchlist_sync_states SET phase = 'cancelled', "
                "last_outcome = 'cancelled', last_error_code = 'report_deleted', "
                "recovery_action = 'none', updated_at = ? WHERE intent_id = ?",
                (now_iso, intent_row["intent_id"]),
            )
        self._hit("after_intent_cancel")

        # Supersede stale uploads and enqueue one content-free durable R2 deletion.
        connection.execute(
            "UPDATE replica_ops SET status = 'superseded', claim_token = NULL, "
            "claimed_at = NULL, claimed_epoch_us = NULL, finished_at = ?, "
            "superseded_by_generation = ?, updated_at = ? "
            "WHERE report_id = ? AND op_type = 'upsert' "
            "AND status IN ('pending', 'retryable', 'claimed', 'failed')",
            (now_iso, new_generation, now_iso, report_id),
        )
        connection.execute(
            "INSERT INTO replica_ops "
            "(op_id, report_id, generation, op_type, status, attempts, max_attempts, "
            "next_attempt_at, next_attempt_epoch_us, created_at, updated_at) "
            "VALUES (?, ?, ?, 'delete', 'pending', 0, ?, ?, ?, ?, ?)",
            (
                op_id,
                report_id,
                new_generation,
                self._max_attempts,
                now_iso,
                now_epoch_us,
                now_iso,
                now_iso,
            ),
        )
        self._hit("after_replica_op")

        delete_row = connection.execute(
            "SELECT * FROM replica_ops WHERE op_id = ?", (op_id,)
        ).fetchone()
        return DeleteReportResult(
            report_id=report_id,
            deleted=True,
            generation=new_generation,
            cancelled_intent=(
                None
                if intent_row is None or intent_row["status"] != WatchlistIntentStatus.CANCELLED.value
                else _row_to_intent(intent_row)
            ),
            delete_op=_row_to_replica_op(delete_row),
        )

    def delete_report(self, report_id: str) -> DeleteReportResult:
        """Delete one report and its revisions while keeping other reports and done membership.

        Leaves only a content-free deduplication marker in ``report_keys``, cancels
        unsent watchlist work, supersedes stale uploads and queues a durable content-free
        R2 deletion operation at the next monotone generation.

        :param report_id: Opaque ID of the report to delete.
        :return: :class:`DeleteReportResult` (``deleted=False`` on idempotent repeat).
        """
        _require_opaque_id(report_id)
        with self._transaction(write=True) as connection:
            return self._delete_report_in_tx(connection, report_id)

    def delete_report_if_version(self, report_id: str, expected_generation: int) -> DeleteReportResult:
        """Atomically delete an active report only when its current generation matches.

        Raises ``ReportStoreError("not_found")`` when absent or already deleted, and
        ``ReportStoreError("stale_version")`` when active at another generation.

        :param report_id: Opaque 32-char lowercase hex report ID.
        :param expected_generation: Expected current positive integer generation.
        :return: :class:`DeleteReportResult` with ``deleted=True`` and queued R2 delete op.
        """
        _require_opaque_id(report_id)
        if type(expected_generation) is not int or expected_generation < 1:
            raise ReportStoreError("invalid_input")
        with self._transaction(write=True) as connection:
            key_row = connection.execute(
                "SELECT state, generation FROM report_keys WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if key_row is None or key_row["state"] != "active":
                raise ReportStoreError("not_found")
            if int(key_row["generation"]) != expected_generation:
                raise ReportStoreError("stale_version")
            return self._delete_report_in_tx(connection, report_id)

    def associate_verified_instrument(
        self,
        report_id: str,
        *,
        expected_generation: int,
        verified_identity: VerifiedIdentity,
    ) -> tuple[StoredReport, WatchlistIntent, ReplicaOp]:
        """Atomically link a validated verified instrument and re-queue undispatched sync work.

        Preserves ``original_source``, original listing fields and immutable report
        payload; bumps ``report_keys.generation``, supersedes stale lower-generation
        R2 upserts and queues a fresh R2 upsert for the new generation.

        :param report_id: Opaque ID of the active report.
        :param expected_generation: Expected current report generation.
        :param verified_identity: Server-validated verified instrument metadata.
        :return: ``(updated_report, requeued_intent, replica_upsert_op)``.
        """
        _require_opaque_id(report_id)
        if type(expected_generation) is not int or expected_generation < 1:
            raise ReportStoreError("invalid_input")
        if not isinstance(verified_identity, VerifiedIdentity):
            raise ReportStoreError("invalid_input")
        with self._transaction(write=True) as connection:
            key_row = connection.execute(
                "SELECT state, generation FROM report_keys WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if key_row is None or key_row["state"] != "active":
                raise ReportStoreError("not_found")
            if int(key_row["generation"]) != expected_generation:
                raise ReportStoreError("stale_version")
            intent_row = connection.execute(
                "SELECT * FROM watchlist_intents WHERE report_id = ?", (report_id,)
            ).fetchone()
            if intent_row is None:
                raise ReportStoreError("transition")
            if intent_row["status"] not in (
                WatchlistIntentStatus.PENDING.value,
                WatchlistIntentStatus.RETRYABLE.value,
                WatchlistIntentStatus.FAILED.value,
            ):
                raise ReportStoreError("transition")
            state_row = connection.execute(
                "SELECT dispatched_at FROM watchlist_sync_states WHERE intent_id = ?",
                (intent_row["intent_id"],),
            ).fetchone()
            if state_row is not None and state_row["dispatched_at"] is not None:
                raise ReportStoreError("dispatched")
            identity_row = connection.execute(
                "SELECT identity_status, verified_instrument_id FROM report_identities "
                "WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if (
                identity_row is not None
                and identity_row["identity_status"] == IdentityStatus.VERIFIED.value
                and identity_row["verified_instrument_id"] != verified_identity.instrument_id
            ):
                raise ReportStoreError("conflict")

            _, now_iso, now_epoch_us = self._now()
            new_generation = expected_generation + 1
            connection.execute(
                "UPDATE report_identities SET identity_status = 'verified', "
                "verified_instrument_id = ?, verified_source = ?, verified_at = ? "
                "WHERE report_id = ?",
                (
                    verified_identity.instrument_id,
                    verified_identity.source,
                    verified_identity.verified_at.astimezone(UTC).isoformat(),
                    report_id,
                ),
            )
            connection.execute(
                "UPDATE report_keys SET generation = ? WHERE report_id = ?",
                (new_generation, report_id),
            )
            connection.execute(
                "UPDATE watchlist_intents SET status = 'pending', attempts = 0, "
                "claim_token = NULL, claimed_at = NULL, claimed_epoch_us = NULL, "
                "next_attempt_at = ?, next_attempt_epoch_us = ?, "
                "last_error_code = 'owner_resolved', updated_at = ? "
                "WHERE intent_id = ?",
                (now_iso, now_epoch_us, now_iso, intent_row["intent_id"]),
            )
            if state_row is None:
                connection.execute(
                    "INSERT INTO watchlist_sync_states "
                    "(intent_id, phase, identity_digest, retry_step, total_attempts, "
                    "dispatched_at, last_attempt_at, last_outcome, last_error_code, "
                    "recovery_action, updated_at) "
                    "VALUES (?, 'queued', NULL, 0, 0, NULL, NULL, NULL, 'owner_resolved', 'none', ?)",
                    (intent_row["intent_id"], now_iso),
                )
            else:
                connection.execute(
                    "UPDATE watchlist_sync_states SET phase = 'queued', retry_step = 0, "
                    "last_error_code = 'owner_resolved', recovery_action = 'none', updated_at = ? "
                    "WHERE intent_id = ?",
                    (now_iso, intent_row["intent_id"]),
                )

            connection.execute(
                "UPDATE replica_ops SET status = 'superseded', claim_token = NULL, "
                "claimed_at = NULL, claimed_epoch_us = NULL, finished_at = ?, "
                "superseded_by_generation = ?, updated_at = ? "
                "WHERE report_id = ? AND op_type = 'upsert' "
                "AND status IN ('pending', 'retryable', 'claimed', 'failed')",
                (now_iso, new_generation, now_iso, report_id),
            )
            op_id = self._new_id()
            connection.execute(
                "INSERT INTO replica_ops "
                "(op_id, report_id, generation, op_type, status, attempts, max_attempts, "
                "next_attempt_at, next_attempt_epoch_us, created_at, updated_at) "
                "VALUES (?, ?, ?, 'upsert', 'pending', 0, ?, ?, ?, ?, ?)",
                (
                    op_id,
                    report_id,
                    new_generation,
                    self._max_attempts,
                    now_iso,
                    now_epoch_us,
                    now_iso,
                    now_iso,
                ),
            )
            stored = self._fetch_active_report(connection, report_id)
            updated_intent = connection.execute(
                "SELECT * FROM watchlist_intents WHERE intent_id = ?",
                (intent_row["intent_id"],),
            ).fetchone()
            op_row = connection.execute(
                "SELECT * FROM replica_ops WHERE op_id = ?", (op_id,)
            ).fetchone()
            assert stored is not None
            return stored, _row_to_intent(updated_intent), _row_to_replica_op(op_row)

    def record_removal_decision(
        self,
        membership_loss_key: str,
        report_ids: Sequence[str],
        decision: RemovalDecisionKind,
    ) -> tuple[RemovalDecision, bool]:
        """Record an explicit owner decision keyed to an exact membership loss.

        When ``decision`` is ``DELETE``, affected active reports are deleted in the
        same transaction. Replaying the same decision is idempotent; conflicting
        choices or report sets for the same loss key raise ``ReportStoreError("conflict")``.

        :param membership_loss_key: Stable identifier for the exact membership loss event.
        :param report_ids: Non-empty sequence of affected opaque report IDs.
        :param decision: Explicit owner choice (``KEEP`` or ``DELETE``).
        :return: ``(record, created)`` where ``created`` is False on idempotent replay.
        """
        loss_key = _require_clean_text(membership_loss_key, MAX_LOSS_KEY_LENGTH)
        if not isinstance(decision, RemovalDecisionKind):
            raise ReportStoreError("invalid_input")
        if isinstance(report_ids, (str, bytes)) or not report_ids:
            raise ReportStoreError("invalid_input")
        normalized_ids = tuple(sorted(_require_opaque_id(item) for item in report_ids))
        if len(set(normalized_ids)) != len(normalized_ids):
            raise ReportStoreError("invalid_input")
        ids_sha256 = _sha256_hex(json.dumps(list(normalized_ids), separators=(",", ":")))

        with self._transaction(write=True) as connection:
            existing = connection.execute(
                "SELECT * FROM removal_decisions WHERE membership_loss_key = ?", (loss_key,)
            ).fetchone()
            if existing is not None:
                if (
                    existing["decision"] != decision.value
                    or existing["affected_report_ids_sha256"] != ids_sha256
                ):
                    raise ReportStoreError("conflict")
                linked = tuple(
                    row["report_id"]
                    for row in connection.execute(
                        "SELECT report_id FROM removal_decision_reports "
                        "WHERE decision_id = ? ORDER BY report_id ASC",
                        (existing["decision_id"],),
                    ).fetchall()
                )
                return (
                    RemovalDecision(
                        decision_id=existing["decision_id"],
                        membership_loss_key=existing["membership_loss_key"],
                        decision=RemovalDecisionKind(existing["decision"]),
                        affected_report_ids=linked,
                        decided_at=_parse_utc(existing["decided_at"]),
                    ),
                    False,
                )

            for report_id in normalized_ids:
                if connection.execute(
                    "SELECT 1 FROM report_keys WHERE report_id = ?", (report_id,)
                ).fetchone() is None:
                    raise ReportStoreError("not_found")

            now_dt, now_iso, _ = self._now()
            decision_id = self._new_id()
            connection.execute(
                "INSERT INTO removal_decisions "
                "(decision_id, membership_loss_key, decision, affected_report_ids_sha256, decided_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (decision_id, loss_key, decision.value, ids_sha256, now_iso),
            )
            connection.executemany(
                "INSERT INTO removal_decision_reports (decision_id, report_id) VALUES (?, ?)",
                [(decision_id, report_id) for report_id in normalized_ids],
            )
            connection.execute(
                "DELETE FROM watchlist_removal_deferrals WHERE question_id IN ("
                "SELECT question_id FROM watchlist_removal_questions "
                "WHERE membership_loss_key = ? AND status = 'pending')",
                (loss_key,),
            )
            connection.execute(
                "UPDATE watchlist_removal_questions "
                "SET status = 'resolved', resolved_at = ?, updated_at = ? "
                "WHERE membership_loss_key = ? AND status = 'pending'",
                (now_iso, now_iso, loss_key),
            )
            self._hit("after_removal_decision")

            if decision is RemovalDecisionKind.DELETE:
                for report_id in normalized_ids:
                    self._delete_report_in_tx(connection, report_id)
                self._hit("after_removal_deletes")

            return (
                RemovalDecision(
                    decision_id=decision_id,
                    membership_loss_key=loss_key,
                    decision=decision,
                    affected_report_ids=normalized_ids,
                    decided_at=now_dt,
                ),
                True,
            )

    def get_removal_decision(self, membership_loss_key: str) -> RemovalDecision | None:
        """Return a durable removal decision by its exact membership loss key.

        :param membership_loss_key: Stable identifier for the exact membership loss event.
        :return: :class:`RemovalDecision` or ``None`` if no decision was recorded.
        """
        loss_key = _require_clean_text(membership_loss_key, MAX_LOSS_KEY_LENGTH)
        with self._transaction(write=False) as connection:
            row = connection.execute(
                "SELECT * FROM removal_decisions WHERE membership_loss_key = ?", (loss_key,)
            ).fetchone()
            if row is None:
                return None
            linked = tuple(
                item["report_id"]
                for item in connection.execute(
                    "SELECT report_id FROM removal_decision_reports "
                    "WHERE decision_id = ? ORDER BY report_id ASC",
                    (row["decision_id"],),
                ).fetchall()
            )
        return RemovalDecision(
            decision_id=row["decision_id"],
            membership_loss_key=row["membership_loss_key"],
            decision=RemovalDecisionKind(row["decision"]),
            affected_report_ids=linked,
            decided_at=_parse_utc(row["decided_at"]),
        )

    def list_intents(self, report_id: str | None = None) -> tuple[WatchlistIntent, ...]:
        """Return stored watchlist intents, optionally filtered to one opaque report ID."""
        params: tuple[object, ...] = ()
        where = ""
        if report_id is not None:
            _require_opaque_id(report_id)
            where = "WHERE report_id = ?"
            params = (report_id,)
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                f"SELECT * FROM watchlist_intents {where} ORDER BY created_at ASC, intent_id ASC",
                params,
            ).fetchall()
        return tuple(_row_to_intent(row) for row in rows)

    def list_replica_ops(self, report_id: str | None = None) -> tuple[ReplicaOp, ...]:
        """Return stored R2 replication operations ordered by report and generation."""
        params: tuple[object, ...] = ()
        where = ""
        if report_id is not None:
            _require_opaque_id(report_id)
            where = "WHERE report_id = ?"
            params = (report_id,)
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                f"SELECT * FROM replica_ops {where} "
                "ORDER BY report_id ASC, generation ASC, op_id ASC",
                params,
            ).fetchall()
        return tuple(_row_to_replica_op(row) for row in rows)

    def read_replica_source(self, report_id: str) -> ReplicaSource | None:
        """Read the authoritative local report or deletion marker for R2 replication.

        :param report_id: Opaque 32-char lowercase hex report ID.
        :return: :class:`ReplicaSource` snapshot, or ``None`` if no key exists.
        """
        _require_opaque_id(report_id)
        with self._transaction(write=False) as connection:
            key_row = connection.execute(
                "SELECT report_id, origin, run_id, payload_sha256, state, generation, "
                "created_at, deleted_at FROM report_keys WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            if key_row is None:
                return None
            if key_row["state"] == "deleted":
                return ReplicaSource(
                    report_id=key_row["report_id"],
                    state="deleted",
                    generation=key_row["generation"],
                    created_at=_parse_utc(key_row["created_at"]),
                    deleted_at=_parse_utc(key_row["deleted_at"]),
                )
            if key_row["state"] != "active":
                raise ReportStoreError("data")
            stored = self._fetch_active_report(connection, report_id)
            if stored is None or stored.payload_sha256 != key_row["payload_sha256"]:
                raise ReportStoreError("corrupt")
            if stored.ingested.report.run_id != key_row["run_id"]:
                raise ReportStoreError("corrupt")
            rev_rows = connection.execute(
                "SELECT * FROM report_dcf_revisions WHERE report_id = ? "
                "ORDER BY revision_number ASC",
                (report_id,),
            ).fetchall()
            revisions = tuple(_row_to_dcf_revision(row) for row in rev_rows)
            return ReplicaSource(
                report_id=stored.report_id,
                state="active",
                generation=stored.generation,
                created_at=_parse_utc(key_row["created_at"]),
                origin=stored.ingested.origin,
                run_id=stored.ingested.report.run_id,
                archived_at=stored.ingested.archived_at,
                payload_sha256=stored.payload_sha256,
                report=stored.ingested.report,
                identity=stored.identity,
                dcf_revisions=revisions,
            )

    def list_replica_status_rows(
        self, *, limit: int = DEFAULT_PAGE_SIZE
    ) -> tuple[ReplicaStatusRow, ...]:
        """Return content-free local state joined with the latest replica op per report.

        :param limit: Maximum entries to return (``1..200``).
        :return: Tuple of :class:`ReplicaStatusRow` ordered newest first.
        """
        if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
            raise ReportStoreError("invalid_input")
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT k.report_id, k.state AS local_state, k.generation AS local_generation, "
                "o.op_id, o.op_type, o.status AS replica_status, "
                "o.generation AS replica_generation, o.attempts, o.max_attempts, "
                "o.next_attempt_at, o.last_error_code, o.updated_at, o.finished_at "
                "FROM report_keys k "
                "LEFT JOIN replica_ops o ON o.op_id = ("
                "  SELECT o2.op_id FROM replica_ops o2 "
                "  WHERE o2.report_id = k.report_id "
                "  ORDER BY o2.generation DESC, o2.op_id ASC LIMIT 1"
                ") "
                "ORDER BY k.created_at DESC, k.report_id ASC "
                "LIMIT ?",
                (limit,),
            ).fetchall()
        result: list[ReplicaStatusRow] = []
        for row in rows:
            try:
                op_type = None if row["op_type"] is None else ReplicaOpType(row["op_type"])
                replica_status = (
                    None
                    if row["replica_status"] is None
                    else ReplicaOpStatus(row["replica_status"])
                )
            except ValueError:
                raise ReportStoreError("data") from None
            result.append(
                ReplicaStatusRow(
                    report_id=row["report_id"],
                    local_state=row["local_state"],
                    local_generation=row["local_generation"],
                    op_id=row["op_id"],
                    op_type=op_type,
                    replica_status=replica_status,
                    replica_generation=row["replica_generation"],
                    attempts=0 if row["attempts"] is None else row["attempts"],
                    max_attempts=self._max_attempts if row["max_attempts"] is None else row["max_attempts"],
                    next_attempt_at=(
                        None if row["next_attempt_at"] is None else _parse_utc(row["next_attempt_at"])
                    ),
                    last_error_code=row["last_error_code"],
                    updated_at=None if row["updated_at"] is None else _parse_utc(row["updated_at"]),
                    finished_at=None if row["finished_at"] is None else _parse_utc(row["finished_at"]),
                )
            )
        return tuple(result)

    @staticmethod
    def _is_empty_for_restore_in_tx(connection: sqlite3.Connection) -> bool:
        """Return True when every report, queue, decision, watchlist and tombstone table is empty."""
        tables = (
            "report_keys",
            "report_records",
            "report_payloads",
            "report_identities",
            "report_dcf_revisions",
            "watchlist_intents",
            "watchlist_sync_states",
            "watchlist_confirmed_memberships",
            "watchlist_removal_questions",
            "watchlist_removal_question_reports",
            "watchlist_removal_deferrals",
            "replica_ops",
            "replica_tombstones",
            "removal_decisions",
            "removal_decision_reports",
        )
        return all(
            connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None
            for table in tables
        )

    def is_empty_for_restore(self) -> bool:
        """Return True when no reports, queues, watchlist rows, decisions or tombstones exist yet."""
        with self._transaction(write=False) as connection:
            return self._is_empty_for_restore_in_tx(connection)

    def has_tombstone(self, report_id: str) -> int | None:
        """Return the deletion generation for ``report_id``, or ``None`` if not deleted."""
        _require_opaque_id(report_id)
        with self._transaction(write=False) as connection:
            key_row = connection.execute(
                "SELECT state, generation FROM report_keys WHERE report_id = ?",
                (report_id,),
            ).fetchone()
            tomb_row = connection.execute(
                "SELECT generation FROM replica_tombstones WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        candidates: list[int] = []
        if key_row is not None and key_row["state"] == "deleted":
            candidates.append(int(key_row["generation"]))
        if tomb_row is not None:
            candidates.append(int(tomb_row["generation"]))
        return max(candidates) if candidates else None

    @staticmethod
    def _validate_deletion_marker(
        report_id: str,
        generation: int,
        deleted_at: datetime,
    ) -> str:
        """Validate a deletion marker and return its canonical UTC ISO timestamp."""
        _require_opaque_id(report_id)
        if type(generation) is not int or generation < 2:
            raise ReportStoreError("invalid_input")
        return _require_utc(deleted_at).isoformat()

    @staticmethod
    def _restore_deletion_marker_in_tx(
        connection: sqlite3.Connection,
        *,
        report_id: str,
        generation: int,
        deleted_iso: str,
    ) -> bool:
        """Insert or advance a deletion marker inside the caller's write transaction."""
        key_row = connection.execute(
            "SELECT state, generation FROM report_keys WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        if key_row is not None and key_row["state"] == "active":
            if key_row["generation"] >= generation:
                raise ReportStoreError("conflict")
        existing = connection.execute(
            "SELECT generation, deleted_at FROM replica_tombstones WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        if existing is not None:
            if existing["generation"] > generation:
                raise ReportStoreError("conflict")
            if existing["generation"] == generation:
                if existing["deleted_at"] != deleted_iso:
                    raise ReportStoreError("conflict")
                return False
            connection.execute(
                "UPDATE replica_tombstones SET generation = ?, deleted_at = ? "
                "WHERE report_id = ?",
                (generation, deleted_iso, report_id),
            )
            return True
        connection.execute(
            "INSERT INTO replica_tombstones (report_id, generation, deleted_at) "
            "VALUES (?, ?, ?)",
            (report_id, generation, deleted_iso),
        )
        return True

    def restore_deletion_marker(
        self,
        *,
        report_id: str,
        generation: int,
        deleted_at: datetime,
    ) -> bool:
        """Persist a content-free R2 deletion marker without creating report or intent rows.

        :param report_id: Opaque 32-char lowercase hex report ID.
        :param generation: Monotone deletion generation (``>= 2``).
        :param deleted_at: UTC deletion timestamp.
        :return: ``True`` when inserted or advanced, ``False`` on identical replay.
        """
        deleted_iso = self._validate_deletion_marker(report_id, generation, deleted_at)
        with self._transaction(write=True) as connection:
            return self._restore_deletion_marker_in_tx(
                connection,
                report_id=report_id,
                generation=generation,
                deleted_iso=deleted_iso,
            )

    @staticmethod
    def _validate_restore_report_inputs(
        *,
        report_id: str,
        generation: int,
        origin: ReportOrigin,
        run_id: str,
        archived_at: datetime,
        created_at: datetime,
        payload_sha256: str,
        report: AnalysisReport,
        identity: ReportIdentity,
        dcf_revisions: Sequence[DcfRevision],
    ) -> tuple[str, str, str, datetime, datetime, datetime, list[tuple[DcfRevision, str]]]:
        """Validate all inputs for restoring a single report snapshot."""
        _require_opaque_id(report_id)
        if type(generation) is not int or generation < 1:
            raise ReportStoreError("invalid_input")
        if not isinstance(origin, ReportOrigin):
            raise ReportStoreError("invalid_input")
        if not isinstance(report, AnalysisReport) or report.schema_version != REPORT_SCHEMA_VERSION:
            raise ReportStoreError("invalid_input")
        if not isinstance(identity, ReportIdentity):
            raise ReportStoreError("invalid_input")
        clean_run_id = _require_clean_text(run_id, MAX_KEY_LENGTH)
        if clean_run_id != report.run_id:
            raise ReportStoreError("invalid_input")
        clean_sha = _require_sha256_digest(payload_sha256)
        payload_json = encode_report(report)
        if _sha256_hex(payload_json) != clean_sha:
            raise ReportStoreError("invalid_input")
        archived_utc = _require_utc(archived_at)
        created_utc = _require_utc(created_at)
        completed_utc = _require_utc(report.completed_at)
        if (
            identity.symbol != report.listing.symbol
            or identity.venue != report.listing.venue
            or identity.currency != report.listing.currency
            or identity.isin != report.listing.isin
            or identity.share_form
            != (None if report.listing.share_form is None else report.listing.share_form.value)
        ):
            raise ReportStoreError("invalid_input")
        _require_clean_text(identity.original_source, MAX_SOURCE_LENGTH)
        if identity.status is IdentityStatus.PROVISIONAL:
            if (
                identity.verified_instrument_id is not None
                or identity.verified_source is not None
                or identity.verified_at is not None
            ):
                raise ReportStoreError("invalid_input")
        elif identity.status is IdentityStatus.VERIFIED:
            if (
                identity.verified_instrument_id is None
                or identity.verified_source is None
                or identity.verified_at is None
            ):
                raise ReportStoreError("invalid_input")
            _require_clean_text(identity.verified_instrument_id, MAX_KEY_LENGTH)
            _require_clean_text(identity.verified_source, MAX_SOURCE_LENGTH)
            _require_utc(identity.verified_at)
        else:
            raise ReportStoreError("invalid_input")

        encoded_revisions: list[tuple[DcfRevision, str]] = []
        last_gen = 1
        seen_idem: set[str] = set()
        for expected_num, rev in enumerate(dcf_revisions, start=1):
            if not isinstance(rev, DcfRevision):
                raise ReportStoreError("invalid_input")
            if (
                rev.report_id != report_id
                or rev.revision_number != expected_num
                or rev.generation > generation
                or rev.generation <= last_gen
                or rev.idempotency_key in seen_idem
            ):
                raise ReportStoreError("invalid_input")
            _require_opaque_id(rev.revision_id)
            _require_clean_text(rev.idempotency_key, MAX_KEY_LENGTH)
            _require_utc(rev.calculated_at)
            _require_utc(rev.recorded_at)
            rev_json = _encode_scenarios(rev.scenarios)
            if _sha256_hex(rev_json) != _require_sha256_digest(rev.payload_sha256):
                raise ReportStoreError("invalid_input")
            encoded_revisions.append((rev, rev_json))
            last_gen = rev.generation
            seen_idem.add(rev.idempotency_key)

        return (
            clean_run_id,
            clean_sha,
            payload_json,
            archived_utc,
            created_utc,
            completed_utc,
            encoded_revisions,
        )

    @staticmethod
    def _restore_report_snapshot_in_tx(
        connection: sqlite3.Connection,
        *,
        report_id: str,
        generation: int,
        origin: ReportOrigin,
        clean_run_id: str,
        clean_sha: str,
        payload_json: str,
        archived_utc: datetime,
        created_utc: datetime,
        completed_utc: datetime,
        report: AnalysisReport,
        identity: ReportIdentity,
        encoded_revisions: Sequence[tuple[DcfRevision, str]],
    ) -> bool:
        """Insert a validated report snapshot inside the caller's write transaction."""
        if connection.execute(
            "SELECT 1 FROM replica_tombstones WHERE report_id = ?", (report_id,)
        ).fetchone() is not None:
            raise ReportStoreError("deleted_replay")
        by_id = connection.execute(
            "SELECT origin, run_id, payload_sha256, state, generation "
            "FROM report_keys WHERE report_id = ?",
            (report_id,),
        ).fetchone()
        if by_id is not None:
            if by_id["state"] == "deleted":
                raise ReportStoreError("deleted_replay")
            if (
                by_id["generation"] == generation
                and by_id["origin"] == origin.value
                and by_id["run_id"] == clean_run_id
                and by_id["payload_sha256"] == clean_sha
            ):
                existing_revs = connection.execute(
                    "SELECT revision_number, revision_id, generation, payload_sha256 "
                    "FROM report_dcf_revisions WHERE report_id = ? ORDER BY revision_number ASC",
                    (report_id,),
                ).fetchall()
                expected_revs = [
                    (rev.revision_number, rev.revision_id, rev.generation, rev.payload_sha256)
                    for rev, _ in encoded_revisions
                ]
                if [tuple(row) for row in existing_revs] == expected_revs:
                    return False
            raise ReportStoreError("conflict")
        by_key = connection.execute(
            "SELECT state FROM report_keys WHERE origin = ? AND run_id = ?",
            (origin.value, clean_run_id),
        ).fetchone()
        if by_key is not None:
            raise ReportStoreError(
                "deleted_replay" if by_key["state"] == "deleted" else "conflict"
            )

        connection.execute(
            "INSERT INTO report_keys "
            "(report_id, origin, run_id, payload_sha256, state, generation, created_at, deleted_at) "
            "VALUES (?, ?, ?, ?, 'active', ?, ?, NULL)",
            (
                report_id,
                origin.value,
                clean_run_id,
                clean_sha,
                generation,
                created_utc.isoformat(),
            ),
        )
        connection.execute(
            "INSERT INTO report_records "
            "(report_id, schema_version, completed_at, completed_epoch_us, "
            "as_of, archived_at, archived_epoch_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                report_id,
                report.schema_version,
                completed_utc.isoformat(),
                _to_epoch_us(completed_utc),
                _format_temporal(report.as_of),
                archived_utc.isoformat(),
                _to_epoch_us(archived_utc),
            ),
        )
        connection.execute(
            "INSERT INTO report_payloads (report_id, payload_json, payload_sha256) "
            "VALUES (?, ?, ?)",
            (report_id, payload_json, clean_sha),
        )
        connection.execute(
            "INSERT INTO report_identities "
            "(report_id, symbol, venue, currency, isin, share_form, identity_status, "
            "original_source, verified_instrument_id, verified_source, verified_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report_id,
                identity.symbol,
                identity.venue,
                identity.currency,
                identity.isin,
                identity.share_form,
                identity.status.value,
                identity.original_source,
                identity.verified_instrument_id,
                identity.verified_source,
                None if identity.verified_at is None else identity.verified_at.isoformat(),
            ),
        )
        for rev, rev_json in encoded_revisions:
            connection.execute(
                "INSERT INTO report_dcf_revisions "
                "(report_id, revision_number, revision_id, generation, idempotency_key, "
                "calculated_at, calculated_epoch_us, recorded_at, payload_json, payload_sha256) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rev.report_id,
                    rev.revision_number,
                    rev.revision_id,
                    rev.generation,
                    rev.idempotency_key,
                    rev.calculated_at.isoformat(),
                    _to_epoch_us(rev.calculated_at),
                    rev.recorded_at.isoformat(),
                    rev_json,
                    rev.payload_sha256,
                ),
            )
        return True

    def restore_report_snapshot(
        self,
        *,
        report_id: str,
        generation: int,
        origin: ReportOrigin,
        run_id: str,
        archived_at: datetime,
        created_at: datetime,
        payload_sha256: str,
        report: AnalysisReport,
        identity: ReportIdentity,
        dcf_revisions: Sequence[DcfRevision],
    ) -> bool:
        """Restore one validated R2 report snapshot with zero watchlist or replica actions.

        Rejects deleted replays, stale generations and conflicting payloads.

        :param report_id: Original opaque 32-char lowercase hex report ID.
        :param generation: Authoritative generation from the replica envelope.
        :param origin: Server-assigned report origin.
        :param run_id: Run identifier bound to ``origin``.
        :param archived_at: Original UTC archival timestamp.
        :param created_at: Original UTC creation timestamp of ``report_keys``.
        :param payload_sha256: Verified SHA-256 of canonical ``encode_report(report)``.
        :param report: Validated :class:`AnalysisReport`.
        :param identity: Separated :class:`ReportIdentity` link.
        :param dcf_revisions: Ordered confirmed :class:`DcfRevision` records.
        :return: ``True`` if inserted, ``False`` on identical replay.
        """
        (
            clean_run_id,
            clean_sha,
            payload_json,
            archived_utc,
            created_utc,
            completed_utc,
            encoded_revisions,
        ) = self._validate_restore_report_inputs(
            report_id=report_id,
            generation=generation,
            origin=origin,
            run_id=run_id,
            archived_at=archived_at,
            created_at=created_at,
            payload_sha256=payload_sha256,
            report=report,
            identity=identity,
            dcf_revisions=dcf_revisions,
        )
        with self._transaction(write=True) as connection:
            return self._restore_report_snapshot_in_tx(
                connection,
                report_id=report_id,
                generation=generation,
                origin=origin,
                clean_run_id=clean_run_id,
                clean_sha=clean_sha,
                payload_json=payload_json,
                archived_utc=archived_utc,
                created_utc=created_utc,
                completed_utc=completed_utc,
                report=report,
                identity=identity,
                encoded_revisions=encoded_revisions,
            )

    def restore_snapshot_batch(
        self,
        *,
        tombstones: Sequence[tuple[str, int, datetime]],
        reports: Sequence[dict[str, object]],
    ) -> bool:
        """Atomically restore deletion markers and report snapshots into an empty store.

        Re-checks emptiness inside the single write transaction so concurrent callers
        or mid-batch errors never leave a partially restored store.

        :param tombstones: Sequence of ``(report_id, generation, deleted_at)`` tuples.
        :param reports: Sequence of keyword dicts accepted by :meth:`restore_report_snapshot`.
        :return: ``True`` if applied, ``False`` if the target store was not empty.
        """
        validated_tombstones = [
            (rid, gen, self._validate_deletion_marker(rid, gen, deleted_at))
            for rid, gen, deleted_at in tombstones
        ]
        validated_reports = [
            (item, self._validate_restore_report_inputs(**item))  # type: ignore[arg-type]
            for item in reports
        ]
        with self._transaction(write=True) as connection:
            if not self._is_empty_for_restore_in_tx(connection):
                return False
            for rid, gen, deleted_iso in validated_tombstones:
                self._restore_deletion_marker_in_tx(
                    connection,
                    report_id=rid,
                    generation=gen,
                    deleted_iso=deleted_iso,
                )
            for item, (
                clean_run_id,
                clean_sha,
                payload_json,
                archived_utc,
                created_utc,
                completed_utc,
                encoded_revisions,
            ) in validated_reports:
                self._restore_report_snapshot_in_tx(
                    connection,
                    report_id=item["report_id"],  # type: ignore[arg-type]
                    generation=item["generation"],  # type: ignore[arg-type]
                    origin=item["origin"],  # type: ignore[arg-type]
                    clean_run_id=clean_run_id,
                    clean_sha=clean_sha,
                    payload_json=payload_json,
                    archived_utc=archived_utc,
                    created_utc=created_utc,
                    completed_utc=completed_utc,
                    report=item["report"],  # type: ignore[arg-type]
                    identity=item["identity"],  # type: ignore[arg-type]
                    encoded_revisions=encoded_revisions,
                )
            return True

    def _upsert_confirmed_membership_in_tx(
        self,
        connection: sqlite3.Connection,
        *,
        identity_key: str,
        identity_kind: str,
        isin: str | None,
        symbol: str | None,
        venue: str | None,
        currency: str | None,
        origin: MembershipOrigin,
        now_iso: str,
    ) -> None:
        """Record or refresh a confirmed present membership without losing ``app_created``."""
        _require_clean_text(identity_key, MAX_KEY_LENGTH)
        if identity_kind not in ("isin", "tuple") or not isinstance(origin, MembershipOrigin):
            raise ReportStoreError("invalid_input")
        existing = connection.execute(
            "SELECT origin FROM watchlist_confirmed_memberships WHERE identity_key = ?",
            (identity_key,),
        ).fetchone()
        if existing is None:
            connection.execute(
                "INSERT INTO watchlist_confirmed_memberships "
                "(identity_key, identity_kind, isin, symbol, venue, currency, origin, "
                "state, confirmed_at, last_seen_at, absent_since) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'present', ?, ?, NULL)",
                (identity_key, identity_kind, isin, symbol, venue, currency, origin.value, now_iso, now_iso),
            )
            return
        # Never downgrade an app-created origin to observed.
        effective_origin = (
            MembershipOrigin.APP_CREATED.value
            if existing["origin"] == MembershipOrigin.APP_CREATED.value
            or origin is MembershipOrigin.APP_CREATED
            else MembershipOrigin.OBSERVED.value
        )
        connection.execute(
            "UPDATE watchlist_confirmed_memberships "
            "SET isin = ?, symbol = ?, venue = ?, currency = ?, origin = ?, "
            "state = 'present', last_seen_at = ?, absent_since = NULL "
            "WHERE identity_key = ?",
            (isin, symbol, venue, currency, effective_origin, now_iso, identity_key),
        )

    def get_watchlist_sync_state(self, intent_id: str) -> WatchlistSyncState | None:
        """Return content-free delivery state for one watchlist intent, or ``None``."""
        _require_opaque_id(intent_id)
        with self._transaction(write=False) as connection:
            row = connection.execute(
                "SELECT * FROM watchlist_sync_states WHERE intent_id = ?", (intent_id,)
            ).fetchone()
        return None if row is None else _row_to_sync_state(row)

    def list_watchlist_sync_states(self) -> tuple[WatchlistSyncState, ...]:
        """Return all stored content-free watchlist sync state rows."""
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT * FROM watchlist_sync_states ORDER BY updated_at DESC, intent_id ASC"
            ).fetchall()
        return tuple(_row_to_sync_state(row) for row in rows)

    def has_unresolved_dispatched_sibling(self, intent_id: str, identity_digest: str) -> bool:
        """Return True if another non-terminal intent for the same identity was dispatched."""
        _require_opaque_id(intent_id)
        _require_sha256_digest(identity_digest)
        with self._transaction(write=False) as connection:
            row = connection.execute(
                "SELECT 1 FROM watchlist_sync_states s "
                "JOIN watchlist_intents w ON w.intent_id = s.intent_id "
                "WHERE s.intent_id != ? AND s.identity_digest = ? "
                "AND s.dispatched_at IS NOT NULL AND w.status NOT IN ('done', 'cancelled') "
                "LIMIT 1",
                (intent_id, identity_digest),
            ).fetchone()
        return row is not None

    def mark_intent_dispatched(
        self,
        intent_id: str,
        *,
        claim_token: str,
        identity_digest: str,
    ) -> WatchlistSyncState:
        """Commit a durable ``dispatched`` marker before invoking the Sheet writer."""
        _require_opaque_id(intent_id)
        _require_opaque_id(claim_token)
        _require_sha256_digest(identity_digest)
        with self._transaction(write=True) as connection:
            row = connection.execute(
                "SELECT w.status, w.claim_token, k.state FROM watchlist_intents w "
                "JOIN report_keys k ON k.report_id = w.report_id "
                "WHERE w.intent_id = ?",
                (intent_id,),
            ).fetchone()
            if row is None:
                raise ReportStoreError("not_found")
            if (
                row["status"] != WatchlistIntentStatus.CLAIMED.value
                or row["claim_token"] != claim_token
                or row["state"] != "active"
            ):
                raise ReportStoreError("transition")
            _, now_iso, _ = self._now()
            existing = connection.execute(
                "SELECT dispatched_at, retry_step, total_attempts FROM watchlist_sync_states "
                "WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO watchlist_sync_states "
                    "(intent_id, phase, identity_digest, retry_step, total_attempts, "
                    "dispatched_at, last_attempt_at, last_outcome, last_error_code, "
                    "recovery_action, updated_at) "
                    "VALUES (?, 'dispatched', ?, 0, 1, ?, ?, NULL, NULL, 'reconcile', ?)",
                    (intent_id, identity_digest, now_iso, now_iso, now_iso),
                )
            else:
                dispatched_at = existing["dispatched_at"] or now_iso
                connection.execute(
                    "UPDATE watchlist_sync_states SET phase = 'dispatched', "
                    "identity_digest = ?, total_attempts = total_attempts + 1, "
                    "dispatched_at = ?, last_attempt_at = ?, recovery_action = 'reconcile', "
                    "updated_at = ? WHERE intent_id = ?",
                    (identity_digest, dispatched_at, now_iso, now_iso, intent_id),
                )
            updated = connection.execute(
                "SELECT * FROM watchlist_sync_states WHERE intent_id = ?", (intent_id,)
            ).fetchone()
        return _row_to_sync_state(updated)

    def record_intent_sync_outcome(
        self,
        intent_id: str,
        *,
        claim_token: str,
        phase: WatchlistSyncPhase,
        retry_step: int,
        outcome: str,
        error_code: str | None,
        recovery_action: WatchlistRecoveryAction,
        identity_digest: str | None = None,
        retry_after_seconds: int | None = None,
        permanent: bool = False,
        increment_attempt: bool = True,
        clear_dispatched: bool = False,
        confirmed_membership: tuple[str, str, str | None, str | None, str | None, str | None, MembershipOrigin] | None = None,
    ) -> WatchlistIntent:
        """Atomically update ``watchlist_intents``, ``watchlist_sync_states`` and confirmed membership."""
        _require_opaque_id(intent_id)
        _require_opaque_id(claim_token)
        if (
            not isinstance(phase, WatchlistSyncPhase)
            or not isinstance(recovery_action, WatchlistRecoveryAction)
            or type(retry_step) is not int
            or not 0 <= retry_step <= 3
            or outcome not in (
                "written", "already_present", "conflict", "refused", "unknown", "transient_retry", "cancelled"
            )
            or type(permanent) is not bool
            or type(increment_attempt) is not bool
            or type(clear_dispatched) is not bool
        ):
            raise ReportStoreError("invalid_input")
        if identity_digest is not None:
            _require_sha256_digest(identity_digest)
        if error_code is not None:
            _require_error_code(error_code)

        with self._transaction(write=True) as connection:
            if phase is WatchlistSyncPhase.DONE:
                intent_row = self._finish_queue_row(
                    connection,
                    table="watchlist_intents",
                    id_column="intent_id",
                    item_id=intent_id,
                    claim_token=claim_token,
                    done_status=WatchlistIntentStatus.DONE.value,
                    require_active=True,
                )
            elif phase in (WatchlistSyncPhase.QUEUED, WatchlistSyncPhase.PAUSED, WatchlistSyncPhase.DISPATCHED):
                delay = 0 if retry_after_seconds is None else retry_after_seconds
                intent_row = self._retry_queue_row(
                    connection,
                    table="watchlist_intents",
                    id_column="intent_id",
                    item_id=intent_id,
                    claim_token=claim_token,
                    retry_after_seconds=delay,
                    error_code=error_code or "transient_error",
                    permanent=permanent or phase is WatchlistSyncPhase.PAUSED,
                )
            else:
                raise ReportStoreError("invalid_input")

            _, now_iso, _ = self._now()
            existing = connection.execute(
                "SELECT identity_digest, total_attempts, dispatched_at "
                "FROM watchlist_sync_states WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
            effective_phase = phase
            if intent_row["status"] == WatchlistIntentStatus.FAILED.value:
                effective_phase = WatchlistSyncPhase.PAUSED
            if existing is None:
                dispatched_at = None
                if effective_phase is WatchlistSyncPhase.DISPATCHED:
                    effective_phase = WatchlistSyncPhase.PAUSED
                connection.execute(
                    "INSERT INTO watchlist_sync_states "
                    "(intent_id, phase, identity_digest, retry_step, total_attempts, "
                    "dispatched_at, last_attempt_at, last_outcome, last_error_code, "
                    "recovery_action, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        intent_id,
                        effective_phase.value,
                        identity_digest,
                        retry_step,
                        1 if increment_attempt else 0,
                        dispatched_at,
                        now_iso,
                        outcome,
                        error_code,
                        recovery_action.value,
                        now_iso,
                    ),
                )
            else:
                dispatched_at = None if clear_dispatched else existing["dispatched_at"]
                if effective_phase is WatchlistSyncPhase.DISPATCHED and dispatched_at is None:
                    effective_phase = WatchlistSyncPhase.QUEUED
                total = existing["total_attempts"] + (1 if increment_attempt else 0)
                digest = identity_digest if identity_digest is not None else existing["identity_digest"]
                connection.execute(
                    "UPDATE watchlist_sync_states SET phase = ?, identity_digest = ?, "
                    "retry_step = ?, total_attempts = ?, dispatched_at = ?, last_attempt_at = ?, "
                    "last_outcome = ?, last_error_code = ?, recovery_action = ?, updated_at = ? "
                    "WHERE intent_id = ?",
                    (
                        effective_phase.value,
                        digest,
                        retry_step,
                        total,
                        dispatched_at,
                        now_iso,
                        outcome,
                        error_code,
                        recovery_action.value,
                        now_iso,
                        intent_id,
                    ),
                )
            if phase is WatchlistSyncPhase.DONE and confirmed_membership is not None:
                kind, key, isin, symbol, venue, currency, origin = confirmed_membership
                self._upsert_confirmed_membership_in_tx(
                    connection,
                    identity_key=key,
                    identity_kind=kind,
                    isin=isin,
                    symbol=symbol,
                    venue=venue,
                    currency=currency,
                    origin=origin,
                    now_iso=now_iso,
                )
        return _row_to_intent(intent_row)

    def cancel_intent(
        self,
        intent_id: str,
        *,
        expected_generation: int | None = None,
    ) -> WatchlistIntent:
        """Cancel an undispatched watchlist intent; refuse already dispatched work.

        :param intent_id: Opaque 32-char lowercase hex intent ID.
        :param expected_generation: Optional report generation checked atomically inside
            the write transaction (raises ``stale_version`` on mismatch).
        :return: Updated cancelled :class:`WatchlistIntent`.
        """
        _require_opaque_id(intent_id)
        if expected_generation is not None and (
            type(expected_generation) is not int or expected_generation < 1
        ):
            raise ReportStoreError("invalid_input")
        with self._transaction(write=True) as connection:
            intent_row = connection.execute(
                "SELECT w.*, k.state AS report_state, k.generation AS report_generation "
                "FROM watchlist_intents w "
                "JOIN report_keys k ON k.report_id = w.report_id "
                "WHERE w.intent_id = ?",
                (intent_id,),
            ).fetchone()
            if intent_row is None:
                raise ReportStoreError("not_found")
            if expected_generation is not None:
                if intent_row["report_state"] != "active":
                    raise ReportStoreError("not_found")
                if int(intent_row["report_generation"]) != expected_generation:
                    raise ReportStoreError("stale_version")
            if intent_row["status"] in (
                WatchlistIntentStatus.DONE.value,
                WatchlistIntentStatus.CANCELLED.value,
            ):
                raise ReportStoreError("transition")
            state_row = connection.execute(
                "SELECT dispatched_at, total_attempts, identity_digest "
                "FROM watchlist_sync_states WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
            if state_row is not None and state_row["dispatched_at"] is not None:
                raise ReportStoreError("dispatched")
            _, now_iso, _ = self._now()
            connection.execute(
                "UPDATE watchlist_intents SET status = 'cancelled', claim_token = NULL, "
                "claimed_at = NULL, claimed_epoch_us = NULL, last_error_code = 'cancelled_by_owner', "
                "finished_at = ?, updated_at = ? WHERE intent_id = ?",
                (now_iso, now_iso, intent_id),
            )
            if state_row is None:
                connection.execute(
                    "INSERT INTO watchlist_sync_states "
                    "(intent_id, phase, identity_digest, retry_step, total_attempts, "
                    "dispatched_at, last_attempt_at, last_outcome, last_error_code, "
                    "recovery_action, updated_at) "
                    "VALUES (?, 'cancelled', NULL, 0, 0, NULL, NULL, 'cancelled', "
                    "'cancelled_by_owner', 'none', ?)",
                    (intent_id, now_iso),
                )
            else:
                connection.execute(
                    "UPDATE watchlist_sync_states SET phase = 'cancelled', "
                    "last_outcome = 'cancelled', last_error_code = 'cancelled_by_owner', "
                    "recovery_action = 'none', updated_at = ? WHERE intent_id = ?",
                    (now_iso, intent_id),
                )
            updated = connection.execute(
                "SELECT * FROM watchlist_intents WHERE intent_id = ?", (intent_id,)
            ).fetchone()
        return _row_to_intent(updated)

    def request_intent_retry(
        self,
        intent_id: str,
        *,
        expected_generation: int | None = None,
        expected_status: WatchlistIntentStatus | None = None,
    ) -> WatchlistIntent:
        """Re-queue a paused or backoff-waiting intent without restarting AI.

        :param intent_id: Opaque 32-char lowercase hex intent ID.
        :param expected_generation: Optional report generation checked atomically inside
            the write transaction (raises ``stale_version`` on mismatch).
        :param expected_status: Optional intent status checked atomically inside the
            write transaction (raises ``conflict`` on mismatch).
        :return: Updated queued :class:`WatchlistIntent`.
        """
        _require_opaque_id(intent_id)
        if expected_generation is not None and (
            type(expected_generation) is not int or expected_generation < 1
        ):
            raise ReportStoreError("invalid_input")
        if expected_status is not None and not isinstance(expected_status, WatchlistIntentStatus):
            raise ReportStoreError("invalid_input")
        with self._transaction(write=True) as connection:
            intent_row = connection.execute(
                "SELECT w.*, k.state AS report_state, k.generation AS report_generation "
                "FROM watchlist_intents w "
                "JOIN report_keys k ON k.report_id = w.report_id "
                "WHERE w.intent_id = ?",
                (intent_id,),
            ).fetchone()
            if intent_row is None:
                raise ReportStoreError("not_found")
            if intent_row["report_state"] != "active":
                raise ReportStoreError("transition")
            if (
                expected_generation is not None
                and int(intent_row["report_generation"]) != expected_generation
            ):
                raise ReportStoreError("stale_version")
            if expected_status is not None and intent_row["status"] != expected_status.value:
                raise ReportStoreError("conflict")
            if intent_row["status"] not in (
                WatchlistIntentStatus.FAILED.value,
                WatchlistIntentStatus.RETRYABLE.value,
            ):
                raise ReportStoreError("transition")
            _, now_iso, now_epoch_us = self._now()
            connection.execute(
                "UPDATE watchlist_intents SET status = 'pending', attempts = 0, "
                "claim_token = NULL, claimed_at = NULL, claimed_epoch_us = NULL, "
                "next_attempt_at = ?, next_attempt_epoch_us = ?, "
                "last_error_code = 'manual_retry', updated_at = ? WHERE intent_id = ?",
                (now_iso, now_epoch_us, now_iso, intent_id),
            )
            state_row = connection.execute(
                "SELECT dispatched_at FROM watchlist_sync_states WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
            if state_row is None:
                connection.execute(
                    "INSERT INTO watchlist_sync_states "
                    "(intent_id, phase, identity_digest, retry_step, total_attempts, "
                    "dispatched_at, last_attempt_at, last_outcome, last_error_code, "
                    "recovery_action, updated_at) "
                    "VALUES (?, 'queued', NULL, 0, 0, NULL, NULL, NULL, 'manual_retry', 'none', ?)",
                    (intent_id, now_iso),
                )
            else:
                dispatched = state_row["dispatched_at"] is not None
                next_phase = WatchlistSyncPhase.DISPATCHED.value if dispatched else WatchlistSyncPhase.QUEUED.value
                next_recovery = (
                    WatchlistRecoveryAction.RECONCILE.value
                    if dispatched
                    else WatchlistRecoveryAction.NONE.value
                )
                connection.execute(
                    "UPDATE watchlist_sync_states SET phase = ?, retry_step = 0, "
                    "last_error_code = 'manual_retry', recovery_action = ?, updated_at = ? "
                    "WHERE intent_id = ?",
                    (next_phase, next_recovery, now_iso, intent_id),
                )
            updated = connection.execute(
                "SELECT * FROM watchlist_intents WHERE intent_id = ?", (intent_id,)
            ).fetchone()
        return _row_to_intent(updated)

    def list_confirmed_memberships(self) -> tuple[ConfirmedMembership, ...]:
        """Return all confirmed Watchlist memberships ordered by identity key."""
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT * FROM watchlist_confirmed_memberships ORDER BY identity_key ASC"
            ).fetchall()
        return tuple(_row_to_confirmed_membership(row) for row in rows)

    def list_removal_questions(
        self, *, status: RemovalQuestionStatus | None = None
    ) -> tuple[RemovalQuestion, ...]:
        """Return stored removal questions with their linked opaque report IDs."""
        if status is not None and not isinstance(status, RemovalQuestionStatus):
            raise ReportStoreError("invalid_input")
        where = "" if status is None else "WHERE q.status = ?"
        params: tuple[object, ...] = () if status is None else (status.value,)
        with self._transaction(write=False) as connection:
            rows = connection.execute(
                "SELECT q.*, d.dismissed_at AS deferred_at "
                "FROM watchlist_removal_questions q "
                "LEFT JOIN watchlist_removal_deferrals d ON d.question_id = q.question_id "
                f"{where} "
                "ORDER BY q.detected_at ASC, q.question_id ASC",
                params,
            ).fetchall()
            questions: list[RemovalQuestion] = []
            for row in rows:
                linked = tuple(
                    item["report_id"]
                    for item in connection.execute(
                        "SELECT report_id FROM watchlist_removal_question_reports "
                        "WHERE question_id = ? ORDER BY report_id ASC",
                        (row["question_id"],),
                    ).fetchall()
                )
                questions.append(
                    RemovalQuestion(
                        question_id=row["question_id"],
                        membership_loss_key=row["membership_loss_key"],
                        identity_key=row["identity_key"],
                        status=RemovalQuestionStatus(row["status"]),
                        affected_report_ids=linked,
                        detected_at=_parse_utc(row["detected_at"]),
                        updated_at=_parse_utc(row["updated_at"]),
                        invalidated_at=None if row["invalidated_at"] is None else _parse_utc(row["invalidated_at"]),
                        resolved_at=None if row["resolved_at"] is None else _parse_utc(row["resolved_at"]),
                        dismissed_at=None if row["deferred_at"] is None else _parse_utc(row["deferred_at"]),
                    )
                )
        return tuple(questions)

    def defer_removal_question(self, question_id: str) -> RemovalQuestion:
        """Persist deferral (dismissal) of a pending removal question without deleting reports."""
        _require_opaque_id(question_id)
        with self._transaction(write=True) as connection:
            row = connection.execute(
                "SELECT * FROM watchlist_removal_questions WHERE question_id = ?",
                (question_id,),
            ).fetchone()
            if row is None:
                raise ReportStoreError("not_found")
            if row["status"] != RemovalQuestionStatus.PENDING.value:
                raise ReportStoreError("question_not_pending")
            now_dt, now_iso, _ = self._now()
            existing = connection.execute(
                "SELECT dismissed_at FROM watchlist_removal_deferrals WHERE question_id = ?",
                (question_id,),
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO watchlist_removal_deferrals (question_id, dismissed_at, updated_at) "
                    "VALUES (?, ?, ?)",
                    (question_id, now_iso, now_iso),
                )
                dismissed_at = now_dt
            else:
                connection.execute(
                    "UPDATE watchlist_removal_deferrals SET updated_at = ? WHERE question_id = ?",
                    (now_iso, question_id),
                )
                dismissed_at = _parse_utc(existing["dismissed_at"])
            linked = tuple(
                item["report_id"]
                for item in connection.execute(
                    "SELECT report_id FROM watchlist_removal_question_reports "
                    "WHERE question_id = ? ORDER BY report_id ASC",
                    (question_id,),
                ).fetchall()
            )
            return RemovalQuestion(
                question_id=row["question_id"],
                membership_loss_key=row["membership_loss_key"],
                identity_key=row["identity_key"],
                status=RemovalQuestionStatus(row["status"]),
                affected_report_ids=linked,
                detected_at=_parse_utc(row["detected_at"]),
                updated_at=_parse_utc(row["updated_at"]),
                invalidated_at=None if row["invalidated_at"] is None else _parse_utc(row["invalidated_at"]),
                resolved_at=None if row["resolved_at"] is None else _parse_utc(row["resolved_at"]),
                dismissed_at=dismissed_at,
            )

    def record_removal_decision_checked(
        self,
        question_id: str,
        membership_loss_key: str,
        report_ids: Sequence[str],
        decision: RemovalDecisionKind,
        *,
        expected_versions: Mapping[str, int] | None = None,
        require_absent_unambiguous: bool = False,
    ) -> tuple[RemovalDecision, bool, tuple[DeleteReportResult, ...]]:
        """Atomically verify question binding, report versions and membership before deciding.

        Prevents check-then-write races on destructive deletion: re-verifies inside
        one write transaction that ``question_id`` is ``pending``, bound to the exact
        ``membership_loss_key`` and ``report_ids``, every expected report version
        matches an active report, and (for ``DELETE``) the membership is still
        confirmed ``absent`` without an ambiguous ``present`` sibling.

        :param question_id: Opaque ID of the removal question.
        :param membership_loss_key: Bound membership loss key displayed to the owner.
        :param report_ids: Exact displayed set of affected opaque report IDs.
        :param decision: Explicit owner decision (``KEEP`` or ``DELETE``).
        :param expected_versions: Mapping ``report_id -> generation``; required for ``DELETE``.
        :param require_absent_unambiguous: Enforce confirmed absent, non-ambiguous membership.
        :return: ``(record, created, delete_results)``.
        """
        _require_opaque_id(question_id)
        loss_key = _require_clean_text(membership_loss_key, MAX_LOSS_KEY_LENGTH)
        if not isinstance(decision, RemovalDecisionKind):
            raise ReportStoreError("invalid_input")
        if isinstance(report_ids, (str, bytes)) or not report_ids:
            raise ReportStoreError("invalid_input")
        normalized_ids = tuple(sorted(_require_opaque_id(item) for item in report_ids))
        if len(set(normalized_ids)) != len(normalized_ids):
            raise ReportStoreError("invalid_input")
        if decision is RemovalDecisionKind.DELETE and expected_versions is None:
            raise ReportStoreError("invalid_input")
        if expected_versions is not None:
            if set(expected_versions.keys()) != set(normalized_ids):
                raise ReportStoreError("question_mismatch")
            for ver in expected_versions.values():
                if type(ver) is not int or ver < 1:
                    raise ReportStoreError("invalid_input")

        ids_sha256 = _sha256_hex(json.dumps(list(normalized_ids), separators=(",", ":")))
        with self._transaction(write=True) as connection:
            question = connection.execute(
                "SELECT * FROM watchlist_removal_questions WHERE question_id = ?",
                (question_id,),
            ).fetchone()
            if question is None:
                raise ReportStoreError("not_found")
            if question["membership_loss_key"] != loss_key:
                raise ReportStoreError("question_mismatch")
            linked = tuple(
                row["report_id"]
                for row in connection.execute(
                    "SELECT report_id FROM watchlist_removal_question_reports "
                    "WHERE question_id = ? ORDER BY report_id ASC",
                    (question_id,),
                ).fetchall()
            )
            if linked != normalized_ids:
                raise ReportStoreError("question_mismatch")

            existing = connection.execute(
                "SELECT * FROM removal_decisions WHERE membership_loss_key = ?", (loss_key,)
            ).fetchone()
            if existing is not None:
                if (
                    decision is RemovalDecisionKind.KEEP
                    and existing["decision"] == decision.value
                    and existing["affected_report_ids_sha256"] == ids_sha256
                ):
                    return (
                        RemovalDecision(
                            decision_id=existing["decision_id"],
                            membership_loss_key=existing["membership_loss_key"],
                            decision=RemovalDecisionKind(existing["decision"]),
                            affected_report_ids=linked,
                            decided_at=_parse_utc(existing["decided_at"]),
                        ),
                        False,
                        (),
                    )
                raise ReportStoreError("conflict")

            if question["status"] != RemovalQuestionStatus.PENDING.value:
                raise ReportStoreError("question_not_pending")

            if expected_versions is not None:
                for report_id in normalized_ids:
                    key_row = connection.execute(
                        "SELECT state, generation FROM report_keys WHERE report_id = ?",
                        (report_id,),
                    ).fetchone()
                    if key_row is None or key_row["state"] != "active":
                        raise ReportStoreError("stale_version")
                    if int(key_row["generation"]) != expected_versions[report_id]:
                        raise ReportStoreError("stale_version")

            if decision is RemovalDecisionKind.DELETE and require_absent_unambiguous:
                member = connection.execute(
                    "SELECT * FROM watchlist_confirmed_memberships WHERE identity_key = ?",
                    (question["identity_key"],),
                ).fetchone()
                if member is None or member["state"] != MembershipState.ABSENT.value:
                    raise ReportStoreError("membership_not_absent")
                if member["isin"] is not None:
                    sibling = connection.execute(
                        "SELECT 1 FROM watchlist_confirmed_memberships "
                        "WHERE identity_key != ? AND state = 'present' AND isin = ? LIMIT 1",
                        (question["identity_key"], member["isin"]),
                    ).fetchone()
                    if sibling is not None:
                        raise ReportStoreError("membership_ambiguous")
                if member["symbol"] is not None:
                    sibling = connection.execute(
                        "SELECT 1 FROM watchlist_confirmed_memberships "
                        "WHERE identity_key != ? AND state = 'present' AND symbol = ? LIMIT 1",
                        (question["identity_key"], member["symbol"]),
                    ).fetchone()
                    if sibling is not None:
                        raise ReportStoreError("membership_ambiguous")

            now_dt, now_iso, _ = self._now()
            decision_id = self._new_id()
            connection.execute(
                "INSERT INTO removal_decisions "
                "(decision_id, membership_loss_key, decision, affected_report_ids_sha256, decided_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (decision_id, loss_key, decision.value, ids_sha256, now_iso),
            )
            connection.executemany(
                "INSERT INTO removal_decision_reports (decision_id, report_id) VALUES (?, ?)",
                [(decision_id, report_id) for report_id in normalized_ids],
            )
            connection.execute(
                "DELETE FROM watchlist_removal_deferrals WHERE question_id = ?",
                (question_id,),
            )
            connection.execute(
                "UPDATE watchlist_removal_questions "
                "SET status = 'resolved', resolved_at = ?, updated_at = ? "
                "WHERE question_id = ? AND status = 'pending'",
                (now_iso, now_iso, question_id),
            )
            delete_results: list[DeleteReportResult] = []
            if decision is RemovalDecisionKind.DELETE:
                for report_id in normalized_ids:
                    delete_results.append(self._delete_report_in_tx(connection, report_id))
            return (
                RemovalDecision(
                    decision_id=decision_id,
                    membership_loss_key=loss_key,
                    decision=decision,
                    affected_report_ids=normalized_ids,
                    decided_at=now_dt,
                ),
                True,
                tuple(delete_results),
            )

    def apply_membership_observation(
        self,
        *,
        present: Sequence[tuple[str, str, str | None, str | None, str | None, str | None]],
        absent_keys: Sequence[str],
        observed_at: datetime,
    ) -> tuple[int, int, int]:
        """Commit one complete authoritative Watchlist membership observation atomically.

        Reappearing identities invalidate stale ``pending`` questions. Verified
        removals mark the membership ``absent`` and create at most one ``pending``
        owner question when linked active reports exist — never deleting reports
        and never modifying completed ``watchlist_intents``.

        :param present: Tuples ``(identity_key, identity_kind, isin, symbol, venue, currency)``.
        :param absent_keys: Confirmed prior ``identity_key`` values proven absent.
        :param observed_at: UTC timestamp of the authoritative complete refresh.
        :return: ``(confirmed_removed_count, questions_created, questions_invalidated)``.
        """
        obs_dt = _require_utc(observed_at)
        obs_iso = obs_dt.isoformat()
        questions_created = 0
        questions_invalidated = 0
        confirmed_removed = 0
        with self._transaction(write=True) as connection:
            for key, kind, isin, symbol, venue, currency in present:
                self._upsert_confirmed_membership_in_tx(
                    connection,
                    identity_key=key,
                    identity_kind=kind,
                    isin=isin,
                    symbol=symbol,
                    venue=venue,
                    currency=currency,
                    origin=MembershipOrigin.OBSERVED,
                    now_iso=obs_iso,
                )
                connection.execute(
                    "DELETE FROM watchlist_removal_deferrals WHERE question_id IN ("
                    "SELECT question_id FROM watchlist_removal_questions "
                    "WHERE identity_key = ? AND status = 'pending')",
                    (key,),
                )
                cursor = connection.execute(
                    "UPDATE watchlist_removal_questions "
                    "SET status = 'invalidated', invalidated_at = ?, updated_at = ? "
                    "WHERE identity_key = ? AND status = 'pending'",
                    (obs_iso, obs_iso, key),
                )
                questions_invalidated += cursor.rowcount

            for identity_key in sorted(set(absent_keys)):
                _require_clean_text(identity_key, MAX_KEY_LENGTH)
                member = connection.execute(
                    "SELECT * FROM watchlist_confirmed_memberships WHERE identity_key = ?",
                    (identity_key,),
                ).fetchone()
                if member is None:
                    continue
                absent_since = member["absent_since"] or obs_iso
                if member["state"] != MembershipState.ABSENT.value:
                    connection.execute(
                        "UPDATE watchlist_confirmed_memberships "
                        "SET state = 'absent', absent_since = ? WHERE identity_key = ?",
                        (absent_since, identity_key),
                    )
                    confirmed_removed += 1
                if member["identity_kind"] == "isin":
                    if (
                        member["symbol"] is not None
                        and member["venue"] is not None
                        and member["currency"] is not None
                    ):
                        report_rows = connection.execute(
                            "SELECT k.report_id FROM report_keys k "
                            "JOIN report_identities i ON i.report_id = k.report_id "
                            "WHERE k.state = 'active' AND ("
                            "i.isin = ? OR (i.isin IS NULL AND i.symbol = ? "
                            "AND i.venue = ? AND i.currency = ?)) "
                            "ORDER BY k.report_id ASC",
                            (member["isin"], member["symbol"], member["venue"], member["currency"]),
                        ).fetchall()
                    else:
                        report_rows = connection.execute(
                            "SELECT k.report_id FROM report_keys k "
                            "JOIN report_identities i ON i.report_id = k.report_id "
                            "WHERE k.state = 'active' AND i.isin = ? "
                            "ORDER BY k.report_id ASC",
                            (member["isin"],),
                        ).fetchall()
                else:
                    report_rows = connection.execute(
                        "SELECT k.report_id FROM report_keys k "
                        "JOIN report_identities i ON i.report_id = k.report_id "
                        "WHERE k.state = 'active' AND i.isin IS NULL "
                        "AND i.symbol = ? AND i.venue = ? AND i.currency = ? "
                        "ORDER BY k.report_id ASC",
                        (member["symbol"], member["venue"], member["currency"]),
                    ).fetchall()
                report_ids = tuple(row["report_id"] for row in report_rows)
                if not report_ids:
                    continue
                pending = connection.execute(
                    "SELECT 1 FROM watchlist_removal_questions "
                    "WHERE identity_key = ? AND status = 'pending' LIMIT 1",
                    (identity_key,),
                ).fetchone()
                if pending is not None:
                    continue
                loss_key = f"wl-loss:{_sha256_hex(f'{identity_key}|{absent_since}')}"
                decided = connection.execute(
                    "SELECT 1 FROM removal_decisions WHERE membership_loss_key = ? LIMIT 1",
                    (loss_key,),
                ).fetchone()
                if decided is not None:
                    continue
                question_id = self._new_id()
                connection.execute(
                    "INSERT INTO watchlist_removal_questions "
                    "(question_id, membership_loss_key, identity_key, status, "
                    "detected_at, updated_at, invalidated_at, resolved_at) "
                    "VALUES (?, ?, ?, 'pending', ?, ?, NULL, NULL)",
                    (question_id, loss_key, identity_key, obs_iso, obs_iso),
                )
                connection.executemany(
                    "INSERT INTO watchlist_removal_question_reports (question_id, report_id) "
                    "VALUES (?, ?)",
                    [(question_id, report_id) for report_id in report_ids],
                )
                questions_created += 1
        return confirmed_removed, questions_created, questions_invalidated


__all__ = [
    "APPLICATION_ID",
    "DATABASE_FILENAME",
    "DEFAULT_LEASE_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_RETRY_AFTER_SECONDS",
    "MAX_PAGE_SIZE",
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "SCHEMAS",
    "AnalysisReportRepository",
    "ConfirmedMembership",
    "DeleteReportResult",
    "DcfRevision",
    "HistoryCursor",
    "HistoryEntry",
    "HistoryPage",
    "IdentityStatus",
    "MembershipOrigin",
    "MembershipState",
    "RemovalDecision",
    "RemovalDecisionKind",
    "RemovalQuestion",
    "RemovalQuestionStatus",
    "ReplicaOp",
    "ReplicaOpStatus",
    "ReplicaOpType",
    "ReplicaSource",
    "ReplicaStatusRow",
    "ReportIdentity",
    "ReportStoreError",
    "SaveReportResult",
    "SqliteAnalysisReportStore",
    "StoredReport",
    "VerifiedIdentity",
    "WatchlistIntent",
    "WatchlistIntentStatus",
    "WatchlistRecoveryAction",
    "WatchlistSyncPhase",
    "WatchlistSyncState",
]
