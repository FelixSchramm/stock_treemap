"""Loader behavior with a controlled clock, a scripted fake provider and invented data.

No network, no yfinance, no real identity. The clock only moves when a test says so.
"""

import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from test_edgar import CIK, FakeFetcher, companyfacts, fact, http_error, instant
from test_fundamentals_normalization import (
    EXPECTATION,
    INFO,
    RETRIEVED,
    SHARES_DATE,
    StatementTable,
    by_field,
    statements,
)

from portfolio_dashboard.config import Mode
from portfolio_dashboard.edgar import (
    COMPANYFACTS_URL,
    TICKERS_URL,
    EdgarClient,
    RequestThrottle,
)
from portfolio_dashboard.fundamentals import (
    FundamentalField,
    FundamentalSource,
    IssuerKind,
    QualityStatus,
    VerifiedFundamentalIdentity,
)
from portfolio_dashboard.fundamentals_cache import (
    MemoryFundamentalsStore,
    PrivateFundamentalsStore,
    store_key,
)
from portfolio_dashboard.fundamentals_config import (
    FundamentalSubject,
    FundamentalSubjects,
)
from portfolio_dashboard.fundamentals_loader import (
    NOTE_BACKOFF,
    NOTE_DEFERRED,
    NOTE_PACKAGE_CHANGED,
    NOTE_PROVIDER_BACKOFF,
    NOTE_REFRESH_FAILED,
    NOTE_TOO_SOON,
    NOTE_UNCHANGED,
    NOTE_WINDOW_EXPIRED,
    FetchGate,
    FetchPolicy,
    FundamentalsLoader,
    FundamentalsStatus,
)
from portfolio_dashboard.fundamentals_normalization import (
    FetchFailure,
    OwnerConfirmations,
    ProviderStatements,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    ProviderMapping,
    QuoteUnit,
    ValueStatus,
)
from portfolio_dashboard.private_store import PrivateDatabase, PrivateStorageError
from portfolio_dashboard.scenario_codec import decode_document, encode_document
from portfolio_dashboard.valuation_detail import adopt_report_set, new_document

START = RETRIEVED
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class Clock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def make_subject(
    name: str = "a",
    *,
    venue: str = "synthetic-venue",
    source: str | None = None,
    issuer_kind: IssuerKind = IssuerKind.NONFINANCIAL,
    confirmations: OwnerConfirmations = OwnerConfirmations(),
) -> FundamentalSubject:
    identity = VerifiedFundamentalIdentity(
        VerifiedListing(
            Instrument(
                InstrumentType.STOCK,
                instrument_id=f"synthetic-share-{name}",
                trading_venue=venue,
                quote_unit=QuoteUnit("EUR", Decimal(1)),
            ),
            equity_form=EquityForm.SHARE,
        ),
        f"synthetic-class-{name}",
        f"synthetic-issuer-{name}",
        FundamentalSource("yfinance", source or f"SYN.{name.upper()}"),
        "synthetic-group",
        issuer_kind,
        "synthetic-identity-proof",
        START,
    )
    return FundamentalSubject(
        identity,
        EXPECTATION,
        1,
        "synthetic-class-proof",
        START,
        confirmations,
    )


def instrument(subject: FundamentalSubject) -> Instrument:
    return subject.identity.listing.instrument


class FakeProvider:
    """Scripted answers; each step is a callable ``clock_time -> ProviderStatements``."""

    def __init__(self, clock: Clock, *script) -> None:
        self.clock = clock
        self.script = list(script)
        self.calls: list[str] = []

    def fetch(self, identity):
        self.calls.append(identity.source.entity_id)
        step = self.script.pop(0) if self.script else good()
        if isinstance(step, BaseException):
            raise step
        return step(self.clock.now)


def good(**overrides):
    return lambda now: statements(retrieved_at=now, **overrides)


def failed(dataset="request", code="provider_error", **overrides):
    return lambda now: ProviderStatements(
        now, failures=(FetchFailure(dataset, code),), **overrides
    )


def partial_without_balance(now):
    full = statements(retrieved_at=now)
    return replace(
        full,
        annual_balance=None,
        failures=(FetchFailure("annual_balance", "timeout"),),
    )


def build(
    *subjects,
    script=(),
    clock=None,
    policy=FetchPolicy(),
    store=None,
    gate=None,
    package="1.7.0",
    sleep=None,
    edgar=None,
):
    clock = clock or Clock()
    provider = FakeProvider(clock, *script)
    sleeps: list[float] = []
    loader = FundamentalsLoader(
        FundamentalSubjects(tuple(subjects)),
        provider,
        store or MemoryFundamentalsStore(),
        policy,
        clock=clock,
        sleep=sleep or sleeps.append,
        package_version=package,
        gate=gate or FetchGate(),
        edgar=edgar,
    )
    loader.sleeps = sleeps
    return loader, provider, clock


# --- cache hit, expiry and forced refresh -----------------------------------------


def test_first_load_fetches_once_and_the_window_serves_later_loads_from_the_cache():
    subject = make_subject()
    loader, provider, clock = build(subject)
    first = loader.load([instrument(subject)])
    entry = first.entry(instrument(subject))
    assert (first.provider_calls, entry.status) == (1, FundamentalsStatus.CURRENT)
    assert entry.notes == () and entry.failures == ()
    assert entry.last_checked_at == START and entry.retrieved_at == START
    clock.advance(DAY - timedelta(seconds=1))
    again = loader.load([instrument(subject)])
    assert again.provider_calls == 0 and provider.calls == ["SYN.A"]
    assert again.entry(instrument(subject)).status is FundamentalsStatus.CURRENT
    assert again.entry(instrument(subject)).report_set == entry.report_set


def test_expired_window_triggers_exactly_one_new_retrieval():
    subject = make_subject()
    loader, provider, clock = build(subject)
    loader.load([instrument(subject)])
    clock.advance(DAY)  # Exactly at the limit the window is over.
    bundle = loader.load([instrument(subject)])
    assert bundle.provider_calls == 1 and len(provider.calls) == 2
    entry = bundle.entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CURRENT
    assert entry.last_checked_at == START + DAY


def test_configured_window_is_used():
    subject = make_subject()
    loader, provider, clock = build(subject, policy=FetchPolicy(ttl_seconds=600))
    loader.load([instrument(subject)])
    clock.advance(timedelta(seconds=599))
    assert loader.load([instrument(subject)]).provider_calls == 0
    clock.advance(timedelta(seconds=1))
    assert loader.load([instrument(subject)]).provider_calls == 1


def test_forced_refresh_skips_the_window_but_respects_the_minimum_age():
    subject = make_subject()
    loader, provider, clock = build(subject)
    loader.load([instrument(subject)])
    clock.advance(timedelta(minutes=30))
    too_soon = loader.load([instrument(subject)], refresh=True)
    assert too_soon.provider_calls == 0
    assert NOTE_TOO_SOON in too_soon.entry(instrument(subject)).notes
    assert too_soon.entry(instrument(subject)).status is FundamentalsStatus.CURRENT
    clock.advance(timedelta(minutes=30))
    forced = loader.load([instrument(subject)], refresh=True)
    assert forced.provider_calls == 1 and len(provider.calls) == 2


def test_forced_refresh_obeys_backoff():
    subject = make_subject()
    loader, provider, clock = build(subject, script=[good(), failed()])
    loader.load([instrument(subject)])
    clock.advance(2 * HOUR)
    assert loader.load([instrument(subject)], refresh=True).provider_calls == 1
    clock.advance(timedelta(seconds=10))  # Inside the 300 s backoff.
    blocked = loader.load([instrument(subject)], refresh=True)
    assert blocked.provider_calls == 0
    assert NOTE_BACKOFF in blocked.entry(instrument(subject)).notes
    assert len(provider.calls) == 2


# --- failure, backoff and recovery --------------------------------------------------


def test_backoff_doubles_up_to_the_cap_and_blocks_between_attempts():
    subject = make_subject()
    policy = FetchPolicy(backoff_base_seconds=100, backoff_max_seconds=250)
    loader, provider, clock = build(subject, script=[failed()] * 4, policy=policy)
    waits = []
    for _ in range(4):
        entry = loader.load([instrument(subject)]).entry(instrument(subject))
        waits.append((entry.retry_after - clock.now).total_seconds())
        clock.advance(timedelta(seconds=waits[-1] - 1))
        assert loader.load([instrument(subject)]).provider_calls == 0
        clock.advance(timedelta(seconds=1))
    assert waits == [100, 200, 250, 250]
    assert len(provider.calls) == 4


def test_restriction_is_not_retried_and_waits_much_longer():
    subject = make_subject()
    loader, provider, clock = build(
        subject, script=[failed("info", "access_restricted")]
    )
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.UNAVAILABLE
    assert entry.failures == ("info_access_restricted",)
    assert entry.retry_after - clock.now == timedelta(hours=1)
    clock.advance(timedelta(minutes=59))
    assert loader.load([instrument(subject)]).provider_calls == 0
    assert len(provider.calls) == 1  # Not even one in-cycle retry.


def test_a_restriction_stops_every_other_retrieval_in_the_process():
    first, second = make_subject("a"), make_subject("b")
    gate = FetchGate()
    loader, provider, clock = build(
        first, second, script=[failed("info", "access_restricted")], gate=gate
    )
    bundle = loader.load([instrument(first), instrument(second)])
    assert bundle.provider_calls == 1 and provider.calls == ["SYN.A"]
    other = bundle.entry(instrument(second))
    assert other.status is FundamentalsStatus.UNAVAILABLE
    assert NOTE_PROVIDER_BACKOFF in other.notes
    # A second loader (another session) shares the gate and also stays away.
    sibling, sibling_provider, _ = build(first, second, gate=gate, clock=clock)
    assert sibling.load([instrument(second)]).provider_calls == 0
    assert sibling_provider.calls == []
    clock.advance(timedelta(hours=1))
    assert loader.load([instrument(second)]).provider_calls == 1


def test_partial_failure_keeps_the_last_complete_state_flagged_and_never_merges():
    subject = make_subject()
    loader, provider, clock = build(subject, script=[good(), partial_without_balance])
    good_entry = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    bundle = loader.load([instrument(subject)])
    entry = bundle.entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CACHED
    assert {NOTE_WINDOW_EXPIRED, NOTE_REFRESH_FAILED} <= set(entry.notes)
    assert entry.stale and entry.failures == ("annual_balance_timeout",)
    # Exactly the earlier complete retrieval: its time, its numbers, its report set.
    assert entry.retrieved_at == START and entry.last_checked_at == START
    assert entry.last_attempt_at == clock.now
    assert entry.report_set == good_entry.report_set
    assert entry.retrieval_age(clock.now) == DAY


def test_new_fields_are_not_mixed_into_the_old_statements():
    subject = make_subject()
    changed = good(
        annual_income=StatementTable(
            {
                label: {end: value * 2 for end, value in cells.items()}
                for label, cells in statements().annual_income.rows.items()
            }
        ),
        annual_cashflow=None,  # The new answer lacks a whole dataset.
    )
    loader, _, clock = build(subject, script=[good(), changed])
    before = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    after = loader.load([instrument(subject)]).entry(instrument(subject))
    assert "annual_cashflow_empty" in after.failures
    ebit_before = by_field(before.normalized, FundamentalField.EBIT)
    ebit_after = by_field(after.normalized, FundamentalField.EBIT)
    assert [o.value for o in ebit_after] == [o.value for o in ebit_before]


def test_recovery_after_an_outage_clears_the_failure_state():
    subject = make_subject()
    loader, provider, clock = build(subject, script=[good(), failed(), failed()])
    loader.load([instrument(subject)])
    clock.advance(DAY)
    outage = loader.load([instrument(subject)]).entry(instrument(subject))
    assert outage.status is FundamentalsStatus.CACHED
    clock.advance(timedelta(seconds=300))
    still = loader.load([instrument(subject)]).entry(instrument(subject))
    assert still.status is FundamentalsStatus.CACHED
    clock.advance(timedelta(seconds=600))
    recovered = loader.load([instrument(subject)]).entry(instrument(subject))
    assert recovered.status is FundamentalsStatus.CURRENT
    assert recovered.failures == () and recovered.last_attempt_at is None
    assert recovered.last_checked_at == clock.now
    assert recovered.notes == (NOTE_UNCHANGED,)  # Same content as before the outage.
    assert len(provider.calls) == 4


def test_without_any_success_no_state_is_invented_and_a_restart_does_not_either():
    subject = make_subject()
    loader, provider, clock = build(subject, script=[failed("info", "timeout")])
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.UNAVAILABLE
    assert entry.normalized is None and entry.report_set is None
    assert entry.retrieved_at is None and entry.last_checked_at is None
    assert entry.latest_period_end is None and entry.bridge_date is None
    assert entry.issues_at(clock.now) == ()
    # "Restart": a new loader and an empty store, same private mapping.
    fresh, fresh_provider, _ = build(subject, script=[failed()], clock=clock)
    again = fresh.load([instrument(subject)]).entry(instrument(subject))
    assert again.status is FundamentalsStatus.UNAVAILABLE and again.report_set is None


def test_a_throttled_unchanged_world_never_serves_a_state_after_a_package_change():
    subject = make_subject()
    store = MemoryFundamentalsStore()
    old, _, clock = build(subject, store=store, package="1.7.0")
    old.load([instrument(subject)])
    new, provider, _ = build(
        subject, store=store, package="1.8.0", clock=clock, script=[failed()]
    )
    entry = new.load([instrument(subject)]).entry(instrument(subject))
    # Due despite the open window, failed, so the old state is shown flagged.
    assert provider.calls == ["SYN.A"]
    assert entry.status is FundamentalsStatus.CACHED
    assert {NOTE_PACKAGE_CHANGED, NOTE_REFRESH_FAILED} <= set(entry.notes)
    assert entry.package_version == "1.7.0"


def test_an_answer_that_contradicts_the_owner_does_not_replace_the_old_state():
    subject = make_subject()
    wrong_currency = good(info={**INFO, "financialCurrency": "USD"})
    loader, _, clock = build(subject, script=[good(), wrong_currency])
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CACHED
    assert "numbers_withheld" in entry.failures
    assert entry.report_set == first.report_set


def renamed_income(now):
    """A changed layout: the tables are present but no known row label matches."""
    income = statements().annual_income
    renamed = StatementTable(
        {label.replace(" ", ""): cells for label, cells in income.rows.items()}
    )
    return statements(retrieved_at=now, annual_income=renamed)


def test_an_unrecognizable_layout_does_not_replace_the_old_state():
    subject = make_subject()
    loader, _, clock = build(subject, script=[good(), renamed_income])
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CACHED
    assert "no_usable_base" in entry.failures
    assert "annual_income_unexpected_schema" in entry.failures
    assert entry.report_set == first.report_set and entry.retrieved_at == START


def test_an_unrecognizable_first_layout_stays_unavailable():
    subject = make_subject()
    loader, _, _ = build(subject, script=[renamed_income])
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.UNAVAILABLE
    assert "annual_income_unexpected_schema" in entry.failures
    assert entry.report_set is None and entry.last_checked_at is None


def test_first_answer_that_contradicts_the_owner_stays_unavailable():
    subject = make_subject()
    loader, _, _ = build(
        subject, script=[good(info={**INFO, "financialCurrency": "USD"})]
    )
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.UNAVAILABLE
    assert "numbers_withheld" in entry.failures and entry.report_set is None


def test_a_raising_provider_is_a_sanitized_failure_with_backoff():
    subject = make_subject()
    loader, provider, clock = build(
        subject, script=[RuntimeError("SECRET-SYMBOL-AND-URL")]
    )
    bundle = loader.load([instrument(subject)])
    entry = bundle.entry(instrument(subject))
    assert entry.failures == ("request_provider_error",)
    assert "SECRET" not in repr(entry) + repr(bundle)
    assert loader.load([instrument(subject)]).provider_calls == 0


# --- business age is separate from the retrieval age ---------------------------------


def test_a_new_retrieval_does_not_make_old_reports_recent():
    subject = make_subject(confirmations=OwnerConfirmations(True, True, True))
    clock = Clock(datetime(2026, 8, 1, 9, 0, tzinfo=UTC))
    loader, _, _ = build(subject, clock=clock)  # Provider re-delivers the FY2024 set.
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CURRENT
    assert entry.last_checked_at == clock.now  # The retrieval is fresh ...
    assert entry.latest_period_end == date(2024, 12, 31)  # ... the reports are not.
    issues = {(i.status, i.code) for i in entry.issues_at(clock.now)}
    assert (QualityStatus.STALE, "annual_report_age") in issues
    assert (QualityStatus.STALE, "bridge_age") in issues
    assert (QualityStatus.STALE, "share_count_age") in issues


def test_unknown_publication_date_stays_unknown_after_every_retrieval():
    subject = make_subject()
    loader, _, clock = build(subject)
    loader.load([instrument(subject)])
    clock.advance(2 * DAY)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    observations = entry.normalized.observations
    assert all(o.provenance.published_at is None for o in observations)
    assert all(o.provenance.reported_at is None for o in observations)
    assert any(
        i.status is QualityStatus.UNKNOWN_PUBLICATION
        for i in entry.issues_at(clock.now)
    )


def test_identical_content_keeps_its_delivery_time_and_input_version():
    subject = make_subject()
    loader, _, clock = build(subject)
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    second = loader.load([instrument(subject)]).entry(instrument(subject))
    assert NOTE_UNCHANGED in second.notes
    assert second.retrieved_at == first.retrieved_at == START
    assert second.last_checked_at == START + DAY
    assert second.report_set.input_version == first.report_set.input_version
    assert second.report_set == first.report_set


def test_changed_content_gets_a_new_delivery_time_and_input_version():
    subject = make_subject()
    more_shares = good(dated_shares=((SHARES_DATE, Decimal(10_100_000)),))
    loader, _, clock = build(subject, script=[good(), more_shares])
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    clock.advance(DAY)
    second = loader.load([instrument(subject)]).entry(instrument(subject))
    assert NOTE_UNCHANGED not in second.notes
    assert second.retrieved_at == START + DAY
    assert second.report_set.input_version != first.report_set.input_version


def test_owner_confirmations_change_the_input_version_not_the_retrieval():
    plain, confirmed = (
        make_subject(),
        make_subject(confirmations=OwnerConfirmations(True, False, False)),
    )
    store = MemoryFundamentalsStore()
    one, _, clock = build(plain, store=store)
    first = one.load([instrument(plain)]).entry(instrument(plain))
    two, provider, _ = build(confirmed, store=store, clock=clock)
    second = two.load([instrument(confirmed)]).entry(instrument(confirmed))
    assert provider.calls == []  # Same cached retrieval ...
    assert second.report_set.input_version != first.report_set.input_version


# --- deduplication, mapping and limits -------------------------------------------------


def test_portfolio_and_watchlist_listings_of_one_security_share_one_retrieval():
    depot = make_subject("a", venue="venue-depot", source="SYN.SHARED")
    watch = make_subject("a", venue="venue-watchlist", source="SYN.SHARED")
    watch = replace(
        watch,
        identity=replace(
            watch.identity,
            listing=replace(
                watch.identity.listing,
                instrument=replace(
                    watch.identity.listing.instrument, provider_mapping=None
                ),
            ),
        ),
    )
    loader, provider, _ = build(depot, watch)
    bundle = loader.load([instrument(depot), instrument(watch)])
    assert bundle.provider_calls == 1 and provider.calls == ["SYN.SHARED"]
    left, right = bundle.entry(instrument(depot)), bundle.entry(instrument(watch))
    assert left.status is right.status is FundamentalsStatus.CURRENT
    assert left.report_set.input_version == right.report_set.input_version
    # Separate calls (Watchlist view after the portfolio view) hit the cache.
    assert loader.load([instrument(watch)]).provider_calls == 0
    assert len(provider.calls) == 1


def test_duplicate_instruments_in_one_call_are_one_entry_and_one_retrieval():
    subject = make_subject()
    loader, provider, _ = build(subject)
    bundle = loader.load([instrument(subject), instrument(subject)])
    assert len(bundle.entries) == 1 and bundle.provider_calls == 1


def test_unmapped_and_unsupported_instruments_trigger_no_retrieval():
    mapped = make_subject("a")
    bank = make_subject("bank", issuer_kind=IssuerKind.BANK)
    stranger = Instrument(
        InstrumentType.STOCK,
        instrument_id="synthetic-unknown",
        trading_venue="synthetic-venue",
        quote_unit=QuoteUnit("EUR", Decimal(1)),
    )
    loader, provider, _ = build(mapped, bank)
    bundle = loader.load([stranger, instrument(bank)])
    assert bundle.provider_calls == 0 and provider.calls == []
    assert bundle.entry(stranger).status is FundamentalsStatus.UNMAPPED
    unsupported = bundle.entry(instrument(bank))
    assert unsupported.status is FundamentalsStatus.UNSUPPORTED
    assert unsupported.notes == ("instrument_model",)
    assert unsupported.report_set is None


def test_batch_limit_defers_the_rest_and_the_next_call_continues():
    subjects = [make_subject(name) for name in "abc"]
    loader, provider, clock = build(
        *subjects, policy=FetchPolicy(max_fetches_per_load=2)
    )
    items = [instrument(s) for s in subjects]
    first = loader.load(items)
    assert first.provider_calls == 2
    deferred = first.entry(items[2])
    assert deferred.status is FundamentalsStatus.UNAVAILABLE
    assert deferred.notes == (NOTE_DEFERRED,)
    second = loader.load(items)
    assert second.provider_calls == 1 and provider.calls == ["SYN.A", "SYN.B", "SYN.C"]
    assert all(e.status is FundamentalsStatus.CURRENT for e in second.entries.values())


def test_never_loaded_securities_come_before_refreshing_old_ones():
    old, new = make_subject("a"), make_subject("b")
    loader, provider, clock = build(
        old, new, policy=FetchPolicy(max_fetches_per_load=1)
    )
    loader.load([instrument(old)])
    clock.advance(2 * DAY)
    loader.load([instrument(old), instrument(new)])
    assert provider.calls == ["SYN.A", "SYN.B"]


def test_pauses_separate_retrievals_but_not_the_first():
    subjects = [make_subject(name) for name in "ab"]
    loader, provider, clock = build(*subjects, policy=FetchPolicy(pause_seconds=3))
    loader.load([instrument(s) for s in subjects])
    assert loader.sleeps == [
        3.0
    ]  # Clock stood still: the full pause before the second.
    clock.advance(2 * HOUR)  # Past the minimum age of a forced refresh.
    loader.load([instrument(s) for s in subjects], refresh=True)
    assert loader.sleeps == [3.0, 3.0]  # Only the second of the pair waits again.


def test_concurrent_sessions_retrieve_once():
    subject = make_subject()
    gate, store = FetchGate(), MemoryFundamentalsStore()
    loaders = [
        build(subject, gate=gate, store=store)[0],
        build(subject, gate=gate, store=store)[0],
    ]
    release = threading.Event()
    calls = []

    class Slow:
        def fetch(self, identity):
            calls.append(identity.source.entity_id)
            release.wait(timeout=5)
            return statements(retrieved_at=START)

    for loader in loaders:
        loader._provider = Slow()
    results = []
    threads = [
        threading.Thread(
            target=lambda each=each: results.append(each.load([instrument(subject)]))
        )
        for each in loaders
    ]
    for thread in threads:
        thread.start()
    release.set()
    for thread in threads:
        thread.join(timeout=10)
    assert calls == ["SYN.A"]
    assert [r.entry(instrument(subject)).status for r in results] == [
        FundamentalsStatus.CURRENT
    ] * 2


def test_policy_validation_and_default_window():
    assert FetchPolicy().ttl_seconds == 86_400
    for bad in (
        {"ttl_seconds": 0},
        {"pause_seconds": -1},
        {"max_fetches_per_load": 0},
        {"backoff_base_seconds": 10, "backoff_max_seconds": 5},
    ):
        with pytest.raises(ValueError):
            FetchPolicy(**bad)


# --- access: owner, loopback, demo -------------------------------------------------


class GuardedStore(MemoryFundamentalsStore):
    """Memory store whose access check can be switched, counting every call."""

    def __init__(self) -> None:
        super().__init__()
        self.allowed = True
        self.checks = 0
        self.reads = 0

    def require_access(self) -> None:
        self.checks += 1
        if not self.allowed:
            raise PrivateStorageError("access")

    def get(self, key):
        self.reads += 1
        return super().get(key)


def test_refused_access_reads_nothing_and_retrieves_nothing():
    subject = make_subject()
    store = GuardedStore()
    store.allowed = False
    loader, provider, _ = build(subject, store=store)
    with pytest.raises(PrivateStorageError) as error:
        loader.load([instrument(subject)])
    assert error.value.code == "access"
    assert store.reads == 0 and provider.calls == []


def test_access_is_checked_again_right_before_the_provider_call():
    subject = make_subject()
    store = GuardedStore()
    loader, provider, _ = build(subject, store=store)

    original = store.require_access

    def revoked_after_first_check():
        original()
        if store.checks >= 1:
            store.allowed = False  # The session ends between the checks.

    store.require_access = revoked_after_first_check
    with pytest.raises(PrivateStorageError):
        loader.load([instrument(subject)])
    assert provider.calls == []
    assert store.checks == 2


def test_session_ending_during_the_pause_stops_the_second_retrieval():
    subjects = [make_subject(name) for name in "ab"]
    store = GuardedStore()

    def session_ends_while_waiting(seconds):
        store.allowed = False

    loader, provider, _ = build(
        *subjects,
        store=store,
        policy=FetchPolicy(pause_seconds=3),
        sleep=session_ends_while_waiting,
    )
    with pytest.raises(PrivateStorageError) as error:
        loader.load([instrument(s) for s in subjects])
    assert error.value.code == "access"
    assert provider.calls == ["SYN.A"]  # The second security is never fetched.


def private_loader(tmp_path, mode, *, user=None, address="127.0.0.1", **kwargs):
    from portfolio_dashboard.config import (
        AppConfig,
        CacheTTLs,
        LoginConfig,
        Provider,
        SourceConfig,
    )

    login = LoginConfig(
        enabled=True,
        owner_issuer="https://accounts.google.com",
        owner_subject="synthetic-owner",
        client_id="synthetic-client",
    )
    directory = tmp_path / "private"
    database = PrivateDatabase(
        lambda: AppConfig(
            mode, SourceConfig(), Provider.SYNTHETIC, CacheTTLs(), login, str(directory)
        ),
        user=lambda: user or {},
        server_address=lambda: address,
    )
    subject = kwargs.pop("subject", None) or make_subject()
    loader, provider, clock = build(
        subject, store=PrivateFundamentalsStore(database), **kwargs
    )
    return loader, provider, clock, subject, directory


@pytest.mark.parametrize(
    "case",
    ["anonymous", "foreign", "expired", "demo", "non-loopback"],
)
def test_foreign_sessions_demo_and_remote_local_never_reach_provider_or_disk(
    tmp_path, monkeypatch, case
):
    import portfolio_dashboard.auth as auth
    from portfolio_dashboard.config import Mode

    now = 2_000_000_000
    monkeypatch.setattr(auth.time, "time", lambda: now)
    owner = {
        "is_logged_in": True,
        "iss": "https://accounts.google.com",
        "sub": "synthetic-owner",
        "aud": "synthetic-client",
        "iat": now - 60,
        "exp": now + 60,
    }
    mode, user, address = Mode.PRODUCTION, {}, "127.0.0.1"
    if case == "foreign":
        user = owner | {"sub": "synthetic-other"}
    elif case == "expired":
        user = owner | {"exp": now}
    elif case == "demo":
        mode = Mode.DEMO
    elif case == "non-loopback":
        mode, address = Mode.LOCAL, "0.0.0.0"
    loader, provider, _, subject, directory = private_loader(
        tmp_path, mode, user=user, address=address
    )
    with pytest.raises(PrivateStorageError) as error:
        loader.load([instrument(subject)])
    assert error.value.code in {"access", "local"}
    assert provider.calls == []
    assert not directory.exists()


def test_owner_session_loads_persists_and_survives_a_restart(tmp_path, monkeypatch):
    import portfolio_dashboard.auth as auth
    from portfolio_dashboard.config import Mode

    now = 2_000_000_000
    monkeypatch.setattr(auth.time, "time", lambda: now)
    owner = {
        "is_logged_in": True,
        "iss": "https://accounts.google.com",
        "sub": "synthetic-owner",
        "aud": "synthetic-client",
        "iat": now - 60,
        "exp": now + 60,
    }
    loader, provider, clock, subject, directory = private_loader(
        tmp_path, Mode.PRODUCTION, user=owner
    )
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    assert provider.calls == ["SYN.A"] and first.status is FundamentalsStatus.CURRENT
    # Restart: new loader, new gate, new database handle, same protected directory.
    clock.advance(HOUR)
    again, provider2, _, _, _ = private_loader(
        tmp_path, Mode.PRODUCTION, user=owner, subject=subject, clock=clock
    )
    restored = again.load([instrument(subject)]).entry(instrument(subject))
    assert provider2.calls == []
    assert restored.status is FundamentalsStatus.CURRENT
    assert restored.report_set == first.report_set
    assert restored.last_checked_at == START
    assert restored.retrieval_age(clock.now) == HOUR
    # No identifier is a column or a file name; the file is owner-only.
    assert [p.name for p in directory.iterdir()] == ["private.sqlite3"]
    assert (directory / "private.sqlite3").stat().st_mode & 0o077 == 0
    assert store_key(subject.fetch_key) not in str(directory)


def test_local_mode_on_loopback_works_without_login(tmp_path):
    from portfolio_dashboard.config import Mode

    loader, provider, _, subject, _ = private_loader(tmp_path, Mode.LOCAL)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.status is FundamentalsStatus.CURRENT and provider.calls == ["SYN.A"]


def test_missing_protected_directory_means_no_retrieval(tmp_path):
    from portfolio_dashboard.config import (
        AppConfig,
        CacheTTLs,
        LoginConfig,
        Mode,
        Provider,
        SourceConfig,
    )

    database = PrivateDatabase(
        lambda: AppConfig(
            Mode.LOCAL,
            SourceConfig(),
            Provider.SYNTHETIC,
            CacheTTLs(),
            LoginConfig(),
            None,
        ),
        server_address=lambda: "127.0.0.1",
    )
    subject = make_subject()
    loader, provider, _ = build(subject, store=PrivateFundamentalsStore(database))
    with pytest.raises(PrivateStorageError) as error:
        loader.load([instrument(subject)])
    assert error.value.code == "path" and provider.calls == []


# --- demo -----------------------------------------------------------------------------------


def test_demo_loader_is_synthetic_offline_and_writes_nothing(tmp_path):
    code = (
        "import os, sys\n"
        f"os.chdir({str(tmp_path)!r})\n"
        "from portfolio_dashboard.fundamentals_demo import (\n"
        "    DEMO_FUNDAMENTALS_INSTRUMENT, demo_fundamentals_loader)\n"
        "bundle = demo_fundamentals_loader().load([DEMO_FUNDAMENTALS_INSTRUMENT])\n"
        "entry = bundle.entry(DEMO_FUNDAMENTALS_INSTRUMENT)\n"
        "assert entry.status.value == 'current' and entry.report_set is not None\n"
        "assert bundle.provider_calls == 1\n"
        "assert 'yfinance' not in sys.modules\n"
        "assert not os.listdir('.')\n"
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True)


def test_demo_loader_has_the_real_interface_and_no_gaps_to_hide():
    from portfolio_dashboard.fundamentals_demo import (
        DEMO_FUNDAMENTALS_INSTRUMENT,
        demo_fundamentals_loader,
    )

    loader = demo_fundamentals_loader()
    first = loader.load([DEMO_FUNDAMENTALS_INSTRUMENT])
    entry = first.entry(DEMO_FUNDAMENTALS_INSTRUMENT)
    assert entry.latest_period_end == date(2025, 12, 31)
    # The demo is deliberately unconfirmed and incomplete like real owner input.
    codes = {i.code for i in entry.issues_at(entry.last_checked_at + DAY) if i.blocking}
    assert {"ebit_definition", "operating_tax_rate"} <= codes
    assert loader.load([DEMO_FUNDAMENTALS_INSTRUMENT]).provider_calls == 0


def test_entries_do_not_print_numbers_or_identifiers():
    subject = make_subject()
    loader, _, _ = build(subject)
    bundle = loader.load([instrument(subject)])
    text = repr(bundle) + repr(bundle.entry(instrument(subject)))
    assert "synthetic" not in text and "SYN." not in text and "150000000" not in text


def test_observation_values_are_available_numbers_not_defaults():
    subject = make_subject()
    loader, _, _ = build(subject)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    ebit = by_field(entry.normalized, FundamentalField.EBIT)
    assert all(o.status is ValueStatus.AVAILABLE for o in ebit)


# --- EDGAR control and UTC cache -------------------------------------------------------------


def us_subject(name="a", venue="NMS"):
    """Build a verified US listing with a different symbol for the control provider."""
    subject = make_subject(name, venue=venue)
    listing = subject.identity.listing
    listing = replace(
        listing,
        instrument=replace(
            listing.instrument,
            quote_unit=QuoteUnit("USD", Decimal(1)),
            provider_mapping=ProviderMapping("yfinance", f"SYN{name.upper()}"),
        ),
    )
    return replace(
        subject,
        identity=replace(subject.identity, listing=listing),
        expectation=replace(subject.expectation, reporting_currency="USD"),
    )


def edgar_facts():
    """Synthetic EDGAR years with a hole before the active chain."""
    ends = [f"{year}-12-31" for year in (2024, 2023, 2022, 2020)]
    annual = [
        fact(
            amount * 1_000_000,
            end,
            start=f"{end[:4]}-01-01",
            filed="2025-02-25",
            fy=2024,
        )
        for amount, end in zip((180, 140, 130, 120), ends)
    ]
    balances = [*ends[:3], "2021-12-31"]
    return companyfacts(
        dei=[instant(10_000_000, "2025-02-27", filed="2025-02-28", fy=2024)],
        OperatingIncomeLoss=annual,
        DepreciationDepletionAndAmortization=[dict(f, val=20_000_000) for f in annual],
        PaymentsToAcquirePropertyPlantAndEquipment=[
            dict(f, val=44_000_000) for f in annual
        ],
        AssetsCurrent=[
            instant(amount * 1_000_000, end, filed="2025-02-25", fy=2024)
            for amount, end in zip((300, 290, 280, 270), balances)
        ],
        CashAndCashEquivalentsAtCarryingValue=[
            instant(100_000_000, end, filed="2025-02-25", fy=2024) for end in balances
        ],
        LiabilitiesCurrent=[
            instant(200_000_000, end, filed="2025-02-25", fy=2024) for end in balances
        ],
        DebtCurrent=[
            instant(50_000_000, end, filed="2025-02-25", fy=2024) for end in balances
        ],
        LongTermDebtNoncurrent=[
            instant(70_000_000, ends[0], filed="2025-02-25", fy=2024)
        ],
        MinorityInterest=[instant(5_000_000, ends[0], filed="2025-02-25", fy=2024)],
    )


def edgar_provider(clock, payload, *, require_access=lambda: None):
    """Use the real SEC adapter with an offline fetcher and no real time delays."""
    url = COMPANYFACTS_URL.format(cik=CIK)
    fetcher = FakeFetcher(
        {
            TICKERS_URL: {
                "0": {"ticker": "SYNA", "cik_str": int(CIK)},
                "1": {"ticker": "SYNB", "cik_str": int(CIK)},
            },
            url: payload,
        }
    )
    client = EdgarClient(
        "Synthetic synthetic@example.invalid",
        fetcher=fetcher,
        clock=clock,
        throttle=RequestThrottle(0),
        require_access=require_access,
    )
    return client, fetcher, url


def usd_control():
    """Return fake yfinance statements in the US listing's verified currency."""
    return good(info=dict(INFO, currency="USD", financialCurrency="USD"))


@pytest.mark.parametrize("venue", ["NMS", "NGM", "NCM", "NYQ", "ASE", "PCX"])
def test_edgar_us_listing_uses_sec_facts_with_yfinance_as_control(venue):
    """AC1: select the SEC chain, keep its provenance and reconcile the control."""
    subject = us_subject(venue=venue)
    xetra = make_subject("xetra", venue="GER")
    xetra = replace(
        xetra,
        identity=replace(
            xetra.identity,
            listing=replace(
                xetra.identity.listing,
                instrument=replace(
                    instrument(xetra),
                    provider_mapping=ProviderMapping("yfinance", "SYNB"),
                ),
            ),
        ),
    )
    clock = Clock()
    edgar, fetcher, url = edgar_provider(clock, edgar_facts())
    loader, provider, _ = build(
        subject, xetra, script=(usd_control(), good()), clock=clock, edgar=edgar
    )
    bundle = loader.load([instrument(subject), instrument(xetra)])
    entry = bundle.entry(instrument(subject))
    report = entry.report_set
    assert provider.calls == ["SYN.A", "SYN.XETRA"]
    assert [call[0] for call in fetcher.calls] == [TICKERS_URL, url]
    assert bundle.entry(instrument(xetra)).report_set.report_source is None
    assert report.identity == subject.identity
    assert {o.provenance.source.provider for o in report.observations} == {"sec-edgar"}
    ebit = by_field(report, FundamentalField.EBIT)
    assert [(o.period.end.year, o.value) for o in ebit] == [
        (2024, Decimal(180_000_000)),
        (2023, Decimal(140_000_000)),
        (2022, Decimal(130_000_000)),
    ]
    assert ebit[0].provenance.published_at.date() == date(2025, 2, 25)
    nwc = by_field(report, FundamentalField.OPERATING_NWC)
    assert {o.period.as_of.year: o.value for o in nwc} == {
        2024: Decimal(50_000_000),
        2023: Decimal(40_000_000),
        2022: Decimal(30_000_000),
        2021: Decimal(20_000_000),
    }
    assert not {
        "minimum_history",
        "mixed_flow_periods",
        "historical_components",
        "capital_bridge",
        "current_shares",
    } & {i.code for i in report.issues_at(clock())}
    assert (
        by_field(report, FundamentalField.MINORITY_CLAIMS)[0].status
        is ValueStatus.MISSING
    )
    assert any(
        s.field is FundamentalField.MINORITY_CLAIMS and s.value == 5_000_000
        for s in entry.normalized.suggestions
    )
    mismatch = next(
        m for m in entry.source_mismatches if m.field is FundamentalField.EBIT
    )
    assert (mismatch.edgar_value, mismatch.yfinance_value) == (180_000_000, 150_000_000)
    assert mismatch.code == "source_mismatch_ebit"


def test_edgar_cache_survives_new_loader_and_rechecks_at_utc_midnight(tmp_path):
    """AC1: refresh and a new loader hit the stored attempt until midnight UTC."""
    subject = us_subject()
    clock = Clock(datetime(2025, 3, 16, 0, 30, tzinfo=timezone(HOUR)))
    edgar, fetcher, url = edgar_provider(clock, edgar_facts())
    kwargs = dict(subject=subject, script=(usd_control(),), clock=clock, edgar=edgar)
    loader, _, _, _, _ = private_loader(tmp_path, Mode.LOCAL, **kwargs)
    first = loader.load([instrument(subject)]).entry(instrument(subject))
    other, _, _, _, _ = private_loader(tmp_path, Mode.LOCAL, **kwargs)
    same_day = other.load([instrument(subject)], refresh=True).entry(
        instrument(subject)
    )
    assert same_day.report_set == first.report_set
    assert len(fetcher.calls) == 2

    clock.advance(HOUR)
    new_day = other.load([instrument(subject)]).entry(instrument(subject))
    assert [call[0] for call in fetcher.calls] == [TICKERS_URL, url] * 2
    assert new_day.last_checked_at == clock()
    assert (
        new_day.report_set == first.report_set
    )  # no new manual review for identical data


@pytest.mark.parametrize(
    "case, code",
    [
        ("timeout", "timeout"),
        ("schema", "unexpected_schema"),
        ("nested_json", "unexpected_schema"),
        ("opening_date", "unexpected_schema"),
        ("first_year", "edgar_no_dated_shares"),
        ("shares", "edgar_no_dated_shares"),
        ("currency", "edgar_currency_mismatch"),
        ("fiscal_end", "edgar_fiscal_year_end_mismatch"),
        ("ambiguous", "edgar_ambiguous_annual_period"),
    ],
)
def test_edgar_failure_selects_only_yfinance_and_caches_the_failure(case, code):
    """AC2: every unusable SEC basis falls back to one source with a status."""
    from requests.exceptions import Timeout

    subject = us_subject()
    info = dict(INFO, currency="USD", financialCurrency="USD")
    payload = edgar_facts()
    control = usd_control()
    if case == "timeout":
        payload = Timeout("synthetic transport error")
    elif case == "schema":
        payload = {"facts": []}
    elif case == "nested_json":
        payload = b"[" * 10_000 + b"]" * 10_000
    elif case in ("opening_date", "first_year"):
        start = "0001-01-01" if case == "opening_date" else "0001-01-02"
        payload = companyfacts(
            OperatingIncomeLoss=[fact(10, "0001-12-31", start=start, filed="2025-01-01")]
        )
    elif case == "shares":
        del payload["facts"]["dei"]
    elif case == "currency":
        subject = replace(subject, expectation=EXPECTATION)
        control = good(info=dict(info, financialCurrency="EUR"))
    elif case == "fiscal_end":
        subject = replace(
            subject,
            expectation=replace(
                subject.expectation, fiscal_year_end_month=6, fiscal_year_end_day=30
            ),
        )

        def with_june_ends(now):
            """Align the synthetic yfinance tables with the verified June year-end."""
            full = control_year(now)
            return replace(
                full,
                **{
                    name: StatementTable(
                        {
                            label: {
                                date(end.year, 6, 30): val for end, val in row.items()
                            }
                            for label, row in getattr(full, name).rows.items()
                        }
                    )
                    for name in ("annual_income", "annual_balance", "annual_cashflow")
                },
            )

        control_year, control = control, with_june_ends
    else:
        flows = payload["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]["USD"]
        flows.append(dict(flows[0], start="2024-01-02"))

    clock = Clock()
    edgar, fetcher, url = edgar_provider(clock, payload)
    loader, _, _ = build(subject, script=(control,), clock=clock, edgar=edgar)
    item = instrument(subject)
    for _ in range(2):
        entry = loader.load([item]).entry(item)
        assert entry.edgar_status == code
        assert entry.source_mismatches == ()
        assert {
            o.provenance.source.provider for o in entry.report_set.observations
        } == {"yfinance"}
    assert [call[0] for call in fetcher.calls] == [TICKERS_URL, url]


def test_edgar_gaps_stay_missing_without_yfinance_and_short_history_is_explicit():
    """A missing SEC year or historical balance never borrows a control value."""
    subject = us_subject()
    payload = edgar_facts()
    concepts = payload["facts"]["us-gaap"]
    for field in (
        "OperatingIncomeLoss",
        "DepreciationDepletionAndAmortization",
        "PaymentsToAcquirePropertyPlantAndEquipment",
    ):
        del concepts[field]["units"]["USD"][1]
    del concepts["AssetsCurrent"]["units"]["USD"][1]
    clock = Clock()
    edgar, _, _ = edgar_provider(clock, payload)
    loader, _, _ = build(subject, script=(failed(),), clock=clock, edgar=edgar)
    entry = loader.load([instrument(subject)]).entry(instrument(subject))
    assert entry.edgar_status is None and entry.source_mismatches == ()
    assert [
        o.period.end.year for o in by_field(entry.report_set, FundamentalField.EBIT)
    ] == [2024]
    assert (
        by_field(entry.report_set, FundamentalField.OPERATING_NWC)[1].status
        is ValueStatus.MISSING
    )
    assert "minimum_history" in {i.code for i in entry.issues_at(clock())}


def test_edgar_batch_limit_defers_only_uncached_listings():
    """A cached SEC hit leaves room for the next listing in a later batch."""
    first, second = us_subject(), us_subject("b")
    clock = Clock()
    edgar, fetcher, _ = edgar_provider(clock, edgar_facts())
    loader, _, _ = build(
        first,
        second,
        script=(usd_control(), usd_control()),
        clock=clock,
        edgar=edgar,
        policy=FetchPolicy(max_fetches_per_load=1),
    )
    items = [instrument(first), instrument(second)]
    assert loader.load(items).entry(items[1]).edgar_status == NOTE_DEFERRED
    assert len(fetcher.calls) == 2
    assert (
        loader.load(items).entry(items[1]).report_set.report_source.provider
        == "sec-edgar"
    )
    assert len(fetcher.calls) == 4


def test_edgar_checks_access_between_requests():
    """Revocation during the SEC ticker lookup blocks the companyfacts request."""
    subject = us_subject()
    clock = Clock()
    store = GuardedStore()
    checks = []

    def authorize_request():
        """End the fake owner session after the first request."""
        if checks:
            store.allowed = False
        checks.append(True)
        store.require_access()

    edgar, fetcher, _ = edgar_provider(
        clock, edgar_facts(), require_access=authorize_request
    )
    loader, _, _ = build(
        subject, script=(usd_control(),), clock=clock, store=store, edgar=edgar
    )
    with pytest.raises(PrivateStorageError) as error:
        loader.load([instrument(subject)])
    assert error.value.code == "access"
    assert [call[0] for call in fetcher.calls] == [TICKERS_URL]


def test_edgar_report_round_trips_and_can_replace_saved_yfinance_inputs():
    """The provider changes without changing the saved scenario's security key."""
    subject = us_subject()
    clock = Clock()
    edgar, fetcher, url = edgar_provider(clock, http_error(404))
    loader, _, _ = build(
        subject, script=(usd_control(), usd_control()), clock=clock, edgar=edgar
    )
    item = instrument(subject)
    first = loader.load([item]).entry(item)
    doc = new_document(first.report_set, clock())
    fetcher.answers[url] = edgar_facts()
    clock.advance(DAY)
    newer = loader.load([item]).entry(item)
    adopted = adopt_report_set(doc, newer.report_set, clock())
    assert decode_document(encode_document(adopted)) == adopted
    assert adopted.originals.identity.data_key == doc.originals.identity.data_key
    yfinance_observation = first.report_set.observations[0]
    with pytest.raises(ValueError, match="unverified fundamental source"):
        replace(
            newer.report_set,
            observations=(
                replace(yfinance_observation, report=newer.report_set.report),
            ),
        )


def test_edgar_reconsiders_later_filed_facts_on_daily_recheck(tmp_path):
    """A later filing becomes eligible even when SEC repeats the same response."""
    subject = us_subject()
    clock = Clock()
    payload = edgar_facts()
    ebit = payload["facts"]["us-gaap"]["OperatingIncomeLoss"]["units"]["USD"]
    ebit.append(
        dict(ebit[0], val=181_000_000, filed="2025-03-16", accn="synthetic-amendment")
    )
    edgar, _, _ = edgar_provider(clock, payload)
    loader, _, _, _, _ = private_loader(
        tmp_path,
        Mode.LOCAL,
        subject=subject,
        script=(usd_control(), usd_control()),
        clock=clock,
        edgar=edgar,
    )
    item = instrument(subject)
    initial = loader.load([item]).entry(item)
    assert by_field(initial.report_set, FundamentalField.EBIT)[0].value == 180_000_000
    clock.advance(DAY)
    later = loader.load([item]).entry(item)
    assert by_field(later.report_set, FundamentalField.EBIT)[0].value == 181_000_000
    assert later.report_set.input_version != initial.report_set.input_version


def test_edgar_response_with_nonfinite_json_falls_back(tmp_path):
    """A nonfinite SEC payload must never escape or poison the private cache."""
    subject = us_subject()
    clock = Clock()
    payload = edgar_facts()
    payload["synthetic-nonfinite"] = float("inf")
    edgar, fetcher, _ = edgar_provider(clock, payload)
    loader, _, _, _, _ = private_loader(
        tmp_path,
        Mode.LOCAL,
        subject=subject,
        script=(usd_control(),),
        clock=clock,
        edgar=edgar,
    )
    for _ in range(2):
        entry = loader.load([instrument(subject)]).entry(instrument(subject))
        assert entry.edgar_status == "unexpected_schema"
        assert entry.report_set.report_source is None
    assert len(fetcher.calls) == 2
