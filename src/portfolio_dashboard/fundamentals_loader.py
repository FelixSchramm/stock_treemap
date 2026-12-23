"""Protected fundamentals loading and cache selection (M8-05, #74 and #215).

``FundamentalsLoader.load(instruments, refresh=...)`` is the one entry point for
the portfolio and the Watchlist. It is called on use only: there is no scheduler
or background service. The loader

- checks access first: the validated owner in production, the loopback address in
  local mode. Demo and anonymous or foreign sessions are refused before the cache
  is read and before any provider is created or called. The check repeats before
  every provider call; no result is cached;
- resolves each instrument to an owner-verified identity (exact id, type and
  venue; names and tickers are never keys) and deduplicates by issuer, share class,
  security, source and scope, so portfolio and Watchlist share one retrieval;
- keeps the raw retrieval in the protected cache and repeats the deterministic
  normalization on every load;
- retrieves yfinance statements at most once per window (24 h by default) and at
  most ``max_fetches_per_load`` securities per call, with pauses, capped
  exponential backoff and no retry after a restriction. A manual refresh skips only
  the window, never backoff, a minimum interval or the batch limit;
- keeps the last complete yfinance retrieval when another one fails and flags it;
- selects EDGAR for verified US listings, with a separate UTC-day cache. yfinance
  supplies comparison values or the entire report set when EDGAR fails;
- separates the *age of the last retrieval* from the *age of the business reports*:
  a new retrieval of old reports does not make them recent (``issues_at`` and
  ``latest_period_end`` judge the reports).
"""

from __future__ import annotations

import importlib.metadata
import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from portfolio_dashboard.config import AppConfig, CacheTTLs
from portfolio_dashboard.fundamentals import (
    EvidenceKind,
    FieldProvenance,
    FlowPeriod,
    FundamentalField,
    FundamentalObservation,
    FundamentalReportSet,
    FundamentalSource,
    InstantPeriod,
    QualityIssue,
    SourceMismatch,
    VerifiedFundamentalIdentity,
)
from portfolio_dashboard.fundamentals_cache import (
    CODE_PATTERN,
    CacheRecord,
    FailedAttempt,
    FundamentalsStore,
    PrivateFundamentalsStore,
    StoredEdgarFetch,
    StoredFetch,
    store_key,
)
from portfolio_dashboard.fundamentals_config import (
    FundamentalSubject,
    FundamentalSubjects,
    load_fundamental_subjects,
    parse_fundamental_subjects,
)
from portfolio_dashboard.fundamentals_normalization import (
    FAILURE_ACCESS_RESTRICTED,
    FAILURE_UNEXPECTED_SCHEMA,
    NOT_SUPPLIED,
    NormalizedFundamentals,
    ProviderStatements,
    Suggestion,
    _fiscal_year_end_matches,
    build_report_set,
    normalize_statements,
)
from portfolio_dashboard.local_source import US_VENUE_HOURS
from portfolio_dashboard.models import Instrument, ValueStatus

if TYPE_CHECKING:
    from portfolio_dashboard.edgar import (
        EdgarClient,
        EdgarFetch,
        EdgarFundamentals,
    )
    from portfolio_dashboard.fundamentals_provider import FundamentalsProvider

LOADER_STATE_KEY = "own.fundamentals_loader"

# Notes: why a shown state is not a plain current one, or why nothing was fetched.
NOTE_WINDOW_EXPIRED = "retrieval_window_expired"
NOTE_REFRESH_FAILED = "refresh_failed"
NOTE_PACKAGE_CHANGED = "package_version_changed"
NOTE_BACKOFF = "backoff_active"
NOTE_TOO_SOON = "manual_refresh_too_soon"
NOTE_DEFERRED = "deferred_batch_limit"
NOTE_PROVIDER_BACKOFF = "provider_backoff"
NOTE_REPORT_SET_REJECTED = "report_set_rejected"
NOTE_UNCHANGED = "content_unchanged"
EDGAR_NO_DATED_SHARES = "edgar_no_dated_shares"
EDGAR_CURRENCY_MISMATCH = "edgar_currency_mismatch"
EDGAR_FISCAL_YEAR_END_MISMATCH = "edgar_fiscal_year_end_mismatch"
_STALE_NOTES = frozenset(
    {NOTE_WINDOW_EXPIRED, NOTE_REFRESH_FAILED, NOTE_PACKAGE_CHANGED}
)

_DATASET_FOR_PART = (
    ("annual_income", "annual_income"),
    ("annual_balance", "annual_balance"),
    ("annual_cashflow", "annual_cashflow"),
    ("info", "info"),
    ("dated_shares", "shares_full"),
)


class FundamentalsStatus(StrEnum):
    CURRENT = "current"  # Last retrieval within the window; reports may still be old.
    CACHED = "cached"  # Last complete retrieval shown, flagged (see ``notes``).
    UNAVAILABLE = "unavailable"  # No complete retrieval stored; nothing is invented.
    UNSUPPORTED = "unsupported"  # Identity outside the model; never retrieved.
    UNMAPPED = "unmapped"  # No owner-verified fundamentals identity for the listing.


@dataclass(frozen=True, slots=True)
class FetchPolicy:
    """Limits for retrievals; the defaults are the owner-reviewed starting values."""

    ttl_seconds: int = 86_400  # Retrieval window, 24 h.
    min_refetch_seconds: int = 3_600  # A manual refresh respects this minimum age.
    backoff_base_seconds: int = 300  # After a failure: doubles per consecutive one.
    backoff_max_seconds: int = 21_600
    restricted_base_seconds: int = (
        3_600  # After a restriction (throttling, 401/403/429).
    )
    restricted_max_seconds: int = 86_400
    pause_seconds: float = 3.0  # Between securities; the adapter pauses within one.
    max_fetches_per_load: int = 5

    def __post_init__(self) -> None:
        for name in (
            "ttl_seconds",
            "min_refetch_seconds",
            "backoff_base_seconds",
            "backoff_max_seconds",
            "restricted_base_seconds",
            "restricted_max_seconds",
            "max_fetches_per_load",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.pause_seconds < 0:
            raise ValueError("pause_seconds must be nonnegative")
        if (
            self.backoff_max_seconds < self.backoff_base_seconds
            or self.restricted_max_seconds < self.restricted_base_seconds
        ):
            raise ValueError("backoff maximum must not be below its base")

    @classmethod
    def from_ttls(cls, ttls: CacheTTLs) -> "FetchPolicy":
        return cls(ttl_seconds=ttls.fundamentals_seconds)


class FetchGate:
    """Process-wide serialization of provider calls, pause and restriction state.

    Streamlit sessions share a process, so all loaders use one gate: only one
    retrieval runs at a time, a second session finds the fresh cache afterwards,
    and a restriction seen by one session stops every session.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.last_call_at: datetime | None = None
        self.restricted_until: datetime | None = None


DEFAULT_GATE = FetchGate()


def installed_package_version() -> str:
    try:
        return importlib.metadata.version("yfinance")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


@dataclass(frozen=True, slots=True, repr=False)
class FundamentalsEntry:
    """What the loader knows about one instrument; values stay out of ``repr``."""

    status: FundamentalsStatus
    identity: VerifiedFundamentalIdentity | None = None
    normalized: NormalizedFundamentals | None = None
    report_set: FundamentalReportSet | None = None
    # When this exact content was first delivered; unchanged by a repeated
    # retrieval of the same content, so a manual input version stays valid.
    retrieved_at: datetime | None = None
    last_checked_at: datetime | None = None  # Latest successful retrieval.
    last_attempt_at: datetime | None = None  # Latest failed attempt, if any.
    failures: tuple[str, ...] = ()  # Sanitized codes of that failed attempt.
    notes: tuple[str, ...] = ()
    retry_after: datetime | None = None
    package_version: str | None = None
    edgar_status: str | None = None
    source_mismatches: tuple[SourceMismatch, ...] = ()
    control_status: FundamentalsStatus | None = None

    @property
    def stale(self) -> bool:
        return bool(_STALE_NOTES & set(self.notes))

    def retrieval_age(self, now: datetime) -> timedelta | None:
        """Age of the last successful retrieval, not of the business reports."""
        if self.last_checked_at is None:
            return None
        return max(timedelta(0), now - self.last_checked_at)

    @property
    def latest_period_end(self) -> date | None:
        """End of the newest delivered fiscal year; None stays unknown, never now."""
        if self.normalized is None and self.report_set is None:
            return None
        basis = self.normalized if self.normalized is not None else self.report_set
        ends = [
            o.period.end
            for o in basis.observations
            if isinstance(o.period, FlowPeriod) and o.status is ValueStatus.AVAILABLE
        ]
        return max(ends, default=None)

    @property
    def bridge_date(self) -> date | None:
        """Report or normalization bridge date, when either exists."""
        basis = self.normalized if self.normalized is not None else self.report_set
        return None if basis is None else basis.bridge_date

    def issues_at(self, valuation_at: datetime) -> tuple[QualityIssue, ...]:
        """Structural and age gate of the report set at the valuation time.

        A set that could not be built (withheld numbers, no annual period or share
        count) is reported by the normalization issues instead.
        """
        if self.report_set is not None:
            return self.report_set.issues_at(valuation_at)
        return () if self.normalized is None else self.normalized.issues


@dataclass(frozen=True, slots=True, repr=False)
class FundamentalsBundle:
    entries: Mapping[Instrument, FundamentalsEntry]
    loaded_at: datetime
    provider_calls: int = 0

    def entry(self, instrument: Instrument) -> FundamentalsEntry:
        return self.entries[instrument]


class FundamentalsLoader:
    """Cache-first loader; construction performs no IO and no provider access."""

    def __init__(
        self,
        subjects: FundamentalSubjects,
        provider: "FundamentalsProvider",
        store: FundamentalsStore,
        policy: FetchPolicy = FetchPolicy(),
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        package_version: str | None = None,
        gate: FetchGate | None = None,
        edgar: EdgarClient | None = None,
    ) -> None:
        self._subjects = subjects
        self._provider = provider
        self._store = store
        self._policy = policy
        self._clock = clock
        self._sleep = sleep
        self._package_version = package_version or installed_package_version()
        self._gate = DEFAULT_GATE if gate is None else gate
        self._edgar = edgar

    # --- public ---------------------------------------------------------------

    def load(
        self, instruments: Iterable[Instrument], *, refresh: bool = False
    ) -> FundamentalsBundle:
        """Return one entry per instrument; fetch only what is due and allowed.

        Raises ``PrivateStorageError`` (fixed messages) when access or the
        protected cache is unavailable; nothing is retrieved in that case.
        """
        self._store.require_access()
        wanted = list(dict.fromkeys(instruments))
        subject_of = {item: self._subjects.resolve(item) for item in wanted}
        keys: dict[tuple, FundamentalSubject] = {}
        for subject in subject_of.values():
            if subject is not None and not subject.identity.issues:
                keys.setdefault(subject.fetch_key, subject)
        records = {fk: self._store.get(store_key(fk)) or CacheRecord() for fk in keys}
        now = self._clock()
        due = []
        notes: dict[tuple, tuple[str, ...]] = {}
        for fk, record in records.items():
            is_due, why = self._due(record, now, refresh)
            notes[fk] = why
            if is_due:
                due.append(fk)
        # Never-loaded securities first, then the oldest retrieval.
        due.sort(
            key=lambda fk: (
                records[fk].success is not None,
                records[fk].success.checked_at if records[fk].success else now,
            )
        )
        calls = 0
        for fk in due:
            if calls >= self._policy.max_fetches_per_load:
                notes[fk] = (NOTE_DEFERRED,)
                continue
            records[fk], notes[fk], called = self._retrieve(keys[fk], refresh)
            calls += called
        now = self._clock()
        entries = {}
        edgar_calls = 0
        for item, subject in subject_of.items():
            if subject is None:
                entries[item] = FundamentalsEntry(FundamentalsStatus.UNMAPPED)
            elif subject.identity.issues:
                entries[item] = FundamentalsEntry(
                    FundamentalsStatus.UNSUPPORTED,
                    subject.identity,
                    notes=tuple(i.code for i in subject.identity.issues),
                )
            else:
                entry = self._entry(
                    subject, records[subject.fetch_key], now, notes[subject.fetch_key]
                )
                listing = subject.identity.listing.instrument
                mapping = listing.provider_mapping
                if (
                    self._edgar is not None
                    and listing.trading_venue in US_VENUE_HOURS
                    and mapping
                ):
                    stored, called = self._retrieve_edgar(
                        subject,
                        mapping.symbol.upper(),
                        edgar_calls < self._policy.max_fetches_per_load,
                    )
                    edgar_calls += called
                    entry = (
                        self._edgar_entry(subject, stored, entry)
                        if stored is not None
                        else replace(entry, edgar_status=NOTE_DEFERRED)
                    )
                entries[item] = entry
        return FundamentalsBundle(entries, self._clock(), calls)

    # --- decisions ------------------------------------------------------------

    def _fresh(self, success: StoredFetch | None, now: datetime) -> bool:
        return (
            success is not None
            and success.package_version == self._package_version
            and timedelta(0) <= now - success.checked_at
            and now - success.checked_at < timedelta(seconds=self._policy.ttl_seconds)
        )

    def _due(
        self, record: CacheRecord, now: datetime, refresh: bool
    ) -> tuple[bool, tuple[str, ...]]:
        success, attempt = record.success, record.attempt
        fresh = self._fresh(success, now)
        if success is not None and refresh and fresh:
            age = now - success.checked_at
            if age < timedelta(seconds=self._policy.min_refetch_seconds):
                return False, (NOTE_TOO_SOON,)
        if fresh and not refresh:
            return False, ()
        if attempt is not None and attempt.retry_after and now < attempt.retry_after:
            return False, (NOTE_BACKOFF,)
        return True, ()

    def _delay(self, consecutive: int, restricted: bool) -> timedelta:
        base, cap = (
            (self._policy.restricted_base_seconds, self._policy.restricted_max_seconds)
            if restricted
            else (self._policy.backoff_base_seconds, self._policy.backoff_max_seconds)
        )
        return timedelta(seconds=min(base * 2 ** min(consecutive - 1, 32), cap))

    # --- retrieval ------------------------------------------------------------

    def _retrieve(
        self, subject: FundamentalSubject, refresh: bool
    ) -> tuple[CacheRecord, tuple[str, ...], int]:
        """One serialized retrieval; returns the record, notes and call count (0/1)."""
        key = store_key(subject.fetch_key)
        with self._gate.lock:
            # Access is checked again before the cache read (another session may
            # have fetched meanwhile) and once more after the pause, right before
            # the provider call.
            self._store.require_access()
            record = self._store.get(key) or CacheRecord()
            now = self._clock()
            is_due, why = self._due(record, now, refresh)
            if not is_due:
                return record, why, 0
            restricted_until = self._gate.restricted_until
            if restricted_until is not None and now < restricted_until:
                return record, (NOTE_PROVIDER_BACKOFF,), 0
            self._pause(now)
            # The pause can last seconds; the session may have ended meanwhile.
            self._store.require_access()
            try:
                statements = self._provider.fetch(subject.identity)
            except Exception:  # noqa: BLE001 - the adapter never raises; a foreign one may
                statements = None  # Neither message nor type is kept.
            done = self._clock()
            self._gate.last_call_at = done
            codes = (
                ("request_provider_error",)
                if statements is None
                else self._failure_codes(subject, statements)
            )
            if codes:
                restricted = any(c.endswith(FAILURE_ACCESS_RESTRICTED) for c in codes)
                consecutive = 1 + (record.attempt.consecutive if record.attempt else 0)
                attempt = FailedAttempt(
                    done,
                    codes,
                    consecutive,
                    done + self._delay(consecutive, restricted),
                )
                self._store.save_failure(key, attempt)
                if restricted:
                    self._gate.restricted_until = attempt.retry_after
                return CacheRecord(record.success, attempt), (), 1
            success = self._success(record.success, statements, done)
            self._store.save_success(key, success)
            unchanged = (
                record.success is not None
                and success.statements is record.success.statements
            )
            return CacheRecord(success, None), (NOTE_UNCHANGED,) if unchanged else (), 1

    def _pause(self, now: datetime) -> None:
        last = self._gate.last_call_at
        if last is None:
            return
        wait = self._policy.pause_seconds - (now - last).total_seconds()
        if wait > 0:
            self._sleep(wait)

    def _retrieve_edgar(
        self, subject: FundamentalSubject, ticker: str, allow_fetch: bool
    ) -> tuple[StoredEdgarFetch | None, int]:
        """Return the response for this UTC day, including failures."""
        from portfolio_dashboard.edgar import (
            NOTE_FILED_AFTER_RETRIEVAL,
            EdgarFetch,
        )
        from portfolio_dashboard.edgar import (
            PROVIDER as EDGAR_PROVIDER,
        )

        source = FundamentalSource(EDGAR_PROVIDER, ticker)
        key = store_key(replace(subject.identity, source=source).data_key)
        with self._gate.lock:
            self._store.require_access()
            prior = self._store.get_edgar(key)
            day = self._clock().astimezone(UTC).date()
            if prior is not None and prior.checked_at.astimezone(UTC).date() == day:
                return prior, 0
            if not allow_fetch:
                return None, 0
            self._store.require_access()
            fetch = self._edgar.fetch(ticker)
            checked_at = self._clock()
            try:
                if (
                    prior is not None
                    and fetch.status is None
                    and prior.fetch.status is None
                    and fetch.cik == prior.fetch.cik
                    and json.dumps(fetch.facts, sort_keys=True)
                    == json.dumps(prior.fetch.facts, sort_keys=True)
                    and NOTE_FILED_AFTER_RETRIEVAL
                    not in self._normalize_edgar(subject, prior.fetch).notes
                ):
                    fetch = prior.fetch
                stored = StoredEdgarFetch(fetch, checked_at)
                self._store.save_edgar(key, stored)
            except (ValueError, RecursionError):
                # JSON can decode non-finite numbers that the protected codec rejects.
                stored = StoredEdgarFetch(
                    EdgarFetch(fetch.retrieved_at, status=FAILURE_UNEXPECTED_SCHEMA),
                    checked_at,
                )
                self._store.save_edgar(key, stored)
            return stored, 1

    def _failure_codes(
        self, subject: FundamentalSubject, statements: ProviderStatements
    ) -> tuple[str, ...]:
        """Sanitized codes of an unusable retrieval; empty means complete and consistent."""
        codes = [f"{f.dataset}_{f.code}" for f in statements.failures]
        if not codes:
            # Reported failures already explain missing parts (an aborted request
            # leaves all of them empty); only an unexplained gap is added.
            for part, dataset in _DATASET_FOR_PART:
                if getattr(statements, part) is None:
                    codes.append(f"{dataset}_empty")
        if not codes:
            normalized = normalize_statements(
                subject.identity, statements, subject.expectation
            )
            if normalized.numbers_withheld:
                # The new answer contradicts the owner's expectations: keep the
                # previous state rather than replacing it with withheld numbers.
                codes = ["numbers_withheld", *(i.code for i in normalized.issues)]
            elif (
                normalized.bridge_date is None
                or normalized.shares_period is None
                or any(i.code.endswith("_unexpected_schema") for i in normalized.issues)
            ):
                # Complete tables without recognizable rows or an annual period
                # (a changed layout) are no basis either; the old state stays.
                codes = ["no_usable_base", *(i.code for i in normalized.issues)]
        return tuple(
            dict.fromkeys(sorted(c for c in codes if CODE_PATTERN.fullmatch(c)))
        )

    def _success(
        self, prior: StoredFetch | None, statements: ProviderStatements, done: datetime
    ) -> StoredFetch:
        if prior is not None and (
            replace(statements, retrieved_at=prior.statements.retrieved_at)
            == prior.statements
        ):
            # Same content: it keeps its first delivery time, so report set and
            # input version stay stable; only the check time moves on.
            statements = prior.statements
        return StoredFetch(statements, self._package_version, done)

    # --- result ---------------------------------------------------------------

    @staticmethod
    def _normalize_edgar(
        subject: FundamentalSubject, fetch: EdgarFetch
    ) -> EdgarFundamentals:
        """Select EDGAR periods for the verified issuer and consolidation scope."""
        from portfolio_dashboard.edgar import normalize_company_facts

        identity = subject.identity
        return normalize_company_facts(
            fetch,
            issuer_id=identity.issuer_id,
            consolidation_scope=identity.consolidation_scope,
            for_valuation=True,
        )

    def _edgar_entry(
        self,
        subject: FundamentalSubject,
        stored: StoredEdgarFetch,
        control: FundamentalsEntry,
    ) -> FundamentalsEntry:
        """Select a complete source for the report set and keep yfinance as a control."""
        from portfolio_dashboard.edgar import (
            CURRENCY as EDGAR_CURRENCY,
        )
        from portfolio_dashboard.edgar import (
            reconcile_sources,
        )

        edgar = self._normalize_edgar(subject, stored.fetch)
        if edgar.status is not None:
            return replace(control, edgar_status=edgar.status)
        if subject.expectation.reporting_currency != EDGAR_CURRENCY:
            return replace(control, edgar_status=EDGAR_CURRENCY_MISMATCH)
        latest = edgar.observations[0].period
        if not _fiscal_year_end_matches(latest.end, subject.expectation):
            return replace(control, edgar_status=EDGAR_FISCAL_YEAR_END_MISMATCH)
        shares = next(
            o
            for o in edgar.observations
            if o.field is FundamentalField.OUTSTANDING_SHARES
        )
        if shares.status is not ValueStatus.AVAILABLE:
            return replace(control, edgar_status=EDGAR_NO_DATED_SHARES)

        normalized = _edgar_basis(subject, edgar, latest.end, shares)
        report_set = build_report_set(
            normalized,
            subject.capital_structure(shares.period.as_of),
            f"{edgar.report.report_set_id}/{edgar.retrieved_at.isoformat()}/{subject.owner_digest()}",
            subject.confirmations,
            report_source=shares.provenance.source,
        )
        return FundamentalsEntry(
            FundamentalsStatus.CURRENT,
            identity=subject.identity,
            normalized=normalized,
            report_set=report_set,
            retrieved_at=edgar.retrieved_at,
            last_checked_at=stored.checked_at,
            control_status=control.status,
            source_mismatches=(
                reconcile_sources(edgar, control.normalized)
                if control.normalized is not None
                else ()
            ),
        )

    def _entry(
        self,
        subject: FundamentalSubject,
        record: CacheRecord,
        now: datetime,
        extra: tuple[str, ...],
    ) -> FundamentalsEntry:
        success, attempt = record.success, record.attempt
        failures = () if attempt is None else attempt.codes
        common = {
            "identity": subject.identity,
            "last_attempt_at": None if attempt is None else attempt.at,
            "failures": failures,
            "retry_after": None if attempt is None else attempt.retry_after,
        }
        if success is None:
            return FundamentalsEntry(
                FundamentalsStatus.UNAVAILABLE, notes=extra, **common
            )
        notes = list(extra)
        if success.package_version != self._package_version:
            notes.append(NOTE_PACKAGE_CHANGED)
        if not (
            timedelta(0) <= now - success.checked_at
            and now - success.checked_at < timedelta(seconds=self._policy.ttl_seconds)
        ):
            notes.append(NOTE_WINDOW_EXPIRED)
        if attempt is not None:
            notes.append(NOTE_REFRESH_FAILED)
        normalized = normalize_statements(
            subject.identity, success.statements, subject.expectation
        )
        report_set = None
        if normalized.shares_period is not None:
            try:
                report_set = build_report_set(
                    normalized,
                    subject.capital_structure(normalized.shares_period.as_of),
                    f"{normalized.report.report_set_id}/{subject.owner_digest()}",
                    subject.confirmations,
                )
            except (TypeError, ValueError):
                notes.append(NOTE_REPORT_SET_REJECTED)
        stale = bool(_STALE_NOTES & set(notes))
        return FundamentalsEntry(
            FundamentalsStatus.CACHED if stale else FundamentalsStatus.CURRENT,
            normalized=normalized,
            report_set=report_set,
            retrieved_at=success.statements.retrieved_at,
            last_checked_at=success.checked_at,
            notes=tuple(dict.fromkeys(notes)),
            package_version=success.package_version,
            **common,
        )


def _edgar_basis(
    subject: FundamentalSubject,
    edgar: EdgarFundamentals,
    bridge_date: date,
    shares: FundamentalObservation,
) -> NormalizedFundamentals:
    """Supply manual slots and keep EDGAR book values as unconfirmed suggestions."""
    at = InstantPeriod(bridge_date)
    claims = {FundamentalField.MINORITY_CLAIMS, FundamentalField.PREFERRED_CLAIMS}
    suggestions = list(edgar.suggestions)
    observations = []
    for observation in edgar.observations:
        if observation.field in claims and observation.status is ValueStatus.AVAILABLE:
            suggestions.append(
                Suggestion(
                    observation.field, at, observation.value, "provider_book_value"
                )
            )
            observation = replace(observation, value=None, status=ValueStatus.MISSING)
        observations.append(observation)
    bridge_nwc = next(
        o
        for o in observations
        if (o.field is FundamentalField.OPERATING_NWC and o.period == at)
    )
    manual = FieldProvenance(
        shares.provenance.source,
        EvidenceKind.PROVIDER,
        NOT_SUPPLIED,
        "SEC EDGAR: no automatic value",
        "owner supplies and confirms",
        edgar.retrieved_at,
    )
    observations.extend(
        replace(
            bridge_nwc,
            field=field,
            value=None,
            status=ValueStatus.MISSING,
            provenance=manual,
        )
        for field in (
            FundamentalField.EXCESS_CASH,
            FundamentalField.NONOPERATING_ASSETS,
        )
    )
    observations.append(
        replace(
            shares,
            field=FundamentalField.INCREMENTAL_DILUTION,
            value=None,
            status=ValueStatus.MISSING,
            provenance=manual,
        )
    )
    from portfolio_dashboard.edgar import CURRENCY as EDGAR_CURRENCY

    return NormalizedFundamentals(
        subject.identity,
        edgar.report,
        EDGAR_CURRENCY,
        tuple(observations),
        tuple(suggestions),
        (),
        edgar.notes,
        bridge_date,
        shares.period,
        False,
        edgar.retrieved_at,
    )


# --- construction from private runtime configuration ---------------------------


def _loader(config: AppConfig, subjects: FundamentalSubjects) -> FundamentalsLoader:
    """Build the two read-only providers with the protected cache."""
    from portfolio_dashboard.edgar import EdgarClient
    from portfolio_dashboard.fundamentals_provider import YFinanceFundamentalsProvider
    from portfolio_dashboard.private_store import PrivateDatabase

    store = PrivateFundamentalsStore(PrivateDatabase())
    return FundamentalsLoader(
        subjects,
        YFinanceFundamentalsProvider(),
        store,
        FetchPolicy.from_ttls(config.ttls),
        edgar=EdgarClient(config.sec_user_agent, require_access=store.require_access),
    )


def build_local_fundamentals_loader(config: AppConfig) -> FundamentalsLoader | None:
    """Local mode: identities from ``PORTFOLIO_FUNDAMENTALS_FILE``; none, no loader."""
    path = config.source.fundamentals_file
    if not path:
        return None
    return _loader(config, load_fundamental_subjects(path))


def build_production_fundamentals_loader(
    config: AppConfig, entries: object
) -> FundamentalsLoader | None:
    """Production: ``[[fundamental]]`` from the host secrets; none, no loader."""
    if not entries:
        return None
    return _loader(config, parse_fundamental_subjects(entries))
