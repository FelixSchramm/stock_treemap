"""SEC EDGAR client, annual figures and source reconciliation for US issuers (#149, #150).

Second fundamentals source next to yfinance: annual EBIT, D&A, capex and the
inputs of an effective tax rate from the SEC ``companyfacts`` API, each with
filing date and accession number, plus operating NWC, financial debt, minority
and preferred claims at the bridge date and the cover-page share count.
``EdgarClient`` only retrieves (injectable fetcher, clock and throttle, so
tests need no network); ``normalize_company_facts`` is pure and maps one
retrieval onto the contracts of ``fundamentals``; ``reconcile_sources``
compares it with the yfinance normalization.

Rules (docs/FUNDAMENTALS_EDGAR.md):

- Annual means form 10-K or 10-K/A, ``fp == "FY"`` and 364 to 371 days.
  Quarterly, year-to-date and 10-Q facts never become annual figures.
- If several filings report the same period, the newest ``filed`` wins; an
  earlier differing value becomes a ``restated_<field>_<fiscal label>`` hint.
- A missing concept is a missing observation, never zero. The effective tax
  rate is only a ``Suggestion``, never an observation.
- Balance-sheet fields are instant facts of the 10-K at the bridge date (end of
  the newest annual period); operating-lease liabilities never enter the debt
  and only produce a hint. A source deviation above 1 % is a mismatch.
- Without a User-Agent no request is made; at most ten requests per second per
  process (SEC fair access). Failures are sanitized codes; the User-Agent,
  URLs and raw responses never appear in a status or log.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from threading import Lock

import requests

from portfolio_dashboard.fundamentals import (
    CurrentSharesPeriod,
    EvidenceKind,
    FieldProvenance,
    FlowPeriod,
    FundamentalField,
    FundamentalObservation,
    FundamentalSource,
    FundamentalUnit,
    InstantPeriod,
    PeriodKind,
    ReportIdentity,
    UnitKind,
)
from portfolio_dashboard.fundamentals_normalization import (
    FAILURE_ACCESS_RESTRICTED,
    FAILURE_EMPTY,
    FAILURE_IDENTITY_MISMATCH,
    FAILURE_PROVIDER_ERROR,
    FAILURE_TIMEOUT,
    FAILURE_UNEXPECTED_SCHEMA,
    MAX_ANNUAL_DAYS,
    MIN_ANNUAL_DAYS,
    NOT_SUPPLIED,
    SPLIT_BASIS_UNVERIFIED,
    NormalizedFundamentals,
    Suggestion,
    _aligned_end,
)
from portfolio_dashboard.fundamentals_provider import classify_error
from portfolio_dashboard.models import ValueStatus, _aware

PROVIDER = "sec-edgar"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
MIN_REQUEST_INTERVAL_SECONDS = 0.1  # SEC fair access: at most 10 requests/s.
REQUEST_TIMEOUT_SECONDS = 30
TAXONOMY = "us-gaap"
CURRENCY = "USD"
ANNUAL_FORMS = ("10-K", "10-K/A")
DAYS_PER_YEAR = 365.2425

EBIT_CONCEPTS = ("OperatingIncomeLoss",)
DA_CONCEPTS = (
    "DepreciationDepletionAndAmortization",
    "DepreciationAndAmortization",  # Fallback, marked in the provenance.
)
CAPEX_CONCEPTS = ("PaymentsToAcquirePropertyPlantAndEquipment",)
TAX_CONCEPT = "IncomeTaxExpenseBenefit"
PRETAX_CONCEPT = (
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
    "ExtraordinaryItemsNoncontrollingInterest"
)
FLOW_CONCEPTS = (
    (FundamentalField.EBIT, EBIT_CONCEPTS),
    (FundamentalField.DEPRECIATION_AMORTIZATION, DA_CONCEPTS),
    (FundamentalField.CAPEX, CAPEX_CONCEPTS),
)
TAX_RATE_BASIS = "effective_rate_income_tax_expense_over_pretax_income"

DEI_TAXONOMY = "dei"
SHARES_UNIT = "shares"
SHARES_CONCEPT = "EntityCommonStockSharesOutstanding"
CURRENT_DEBT_CONCEPTS = ("DebtCurrent", "LongTermDebtCurrent")
# The yfinance liquidity row "Cash Cash Equivalents And Short Term Investments"
# includes short-term investments, so they leave the NWC here as well.
SHORT_TERM_INVESTMENT_CONCEPTS = ("ShortTermInvestments", "MarketableSecuritiesCurrent")
OPERATING_LEASE_CONCEPTS = (
    "OperatingLeaseLiability",
    "OperatingLeaseLiabilityNoncurrent",
    "OperatingLeaseLiabilityCurrent",
)
# Balance-sheet fields at the bridge date: (field, terms, formula). A term is
# (sign, concepts, optional); it takes the first concept that reports a fact.
# A required term without a fact makes the field missing, an optional one adds
# nothing.
BALANCE_FIELDS = (
    (
        FundamentalField.OPERATING_NWC,
        (
            (1, ("AssetsCurrent",), False),
            (-1, ("CashAndCashEquivalentsAtCarryingValue",), False),
            (-1, SHORT_TERM_INVESTMENT_CONCEPTS, True),
            (-1, ("LiabilitiesCurrent",), False),
            (1, CURRENT_DEBT_CONCEPTS, False),
        ),
        "(current assets - liquidity) - (current liabilities - current debt)",
    ),
    (
        FundamentalField.FINANCIAL_DEBT,
        (
            (1, ("LongTermDebtNoncurrent",), False),
            (1, CURRENT_DEBT_CONCEPTS, False),
            (1, ("FinanceLeaseLiability",), True),
        ),
        "long-term debt + current debt + finance lease liability; "
        "operating leases excluded",
    ),
    (
        FundamentalField.MINORITY_CLAIMS,
        ((1, ("MinorityInterest",), False),),
        "reported book value",
    ),
    (
        FundamentalField.PREFERRED_CLAIMS,
        ((1, ("PreferredStockValue",), False),),
        "reported book value",
    ),
)
BALANCE_CONCEPTS = tuple(
    dict.fromkeys(
        concept
        for _field, terms, _formula in BALANCE_FIELDS
        for _sign, concepts, _optional in terms
        for concept in concepts
    )
)
SOURCE_TOLERANCE = Decimal("0.01")  # Relative, against the larger absolute value.

STATUS_USER_AGENT_MISSING = "edgar_user_agent_missing"
STATUS_CIK_NOT_FOUND = "edgar_cik_not_found"
STATUS_CIK_AMBIGUOUS = "edgar_cik_ambiguous"
STATUS_AMBIGUOUS_ANNUAL_PERIOD = "edgar_ambiguous_annual_period"
STATUSES = frozenset(
    {
        STATUS_USER_AGENT_MISSING,
        STATUS_CIK_NOT_FOUND,
        STATUS_CIK_AMBIGUOUS,
        STATUS_AMBIGUOUS_ANNUAL_PERIOD,
        FAILURE_TIMEOUT,
        FAILURE_ACCESS_RESTRICTED,
        FAILURE_PROVIDER_ERROR,
        FAILURE_EMPTY,
        FAILURE_UNEXPECTED_SCHEMA,
        FAILURE_IDENTITY_MISMATCH,
    }
)

NOTE_FACT_MALFORMED = "edgar_fact_malformed"
NOTE_FILED_AFTER_RETRIEVAL = "edgar_filed_after_retrieval"
NOTE_CONFLICTING_VALUES = "edgar_conflicting_values"
NOTE_CAPEX_SIGN = "capex_sign_unexpected"  # Same code as the yfinance path.
NOTE_OPERATING_LEASE = "operating_lease_not_in_debt"

Fetcher = Callable[[str, Mapping[str, str]], bytes]


class RequestThrottle:
    """Minimum spacing between request starts, shared by all clients of a process.

    The lock is held while waiting, so concurrent callers queue up instead of
    starting together once the interval has passed.
    """

    def __init__(
        self,
        interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """:param interval_seconds: minimum distance between two request starts.
        :param monotonic: clock in seconds; tests inject a fake.
        :param sleep: blocking wait; tests inject a fake that advances the clock.
        """
        if interval_seconds < 0:
            raise ValueError("interval must be nonnegative")
        self._interval = interval_seconds
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = Lock()
        self._next_start: float | None = None

    def wait(self) -> None:
        """Block until the next request may start and reserve that slot."""
        with self._lock:
            now = self._monotonic()
            if self._next_start is not None and now < self._next_start:
                self._sleep(self._next_start - now)
                now = max(self._monotonic(), self._next_start)
            self._next_start = now + self._interval


_PROCESS_THROTTLE = RequestThrottle()


def _http_get(url: str, headers: Mapping[str, str]) -> bytes:
    """Default fetcher: one GET with a timeout; an HTTP error status raises.

    :param url: fixed SEC endpoint.
    :param headers: request headers, exactly the configured User-Agent.
    :return: raw response body.
    """
    response = requests.get(url, headers=dict(headers), timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.content


@dataclass(frozen=True, slots=True, repr=False)
class EdgarFetch:
    """One retrieval: zero-padded CIK and parsed company facts, or a status."""

    retrieved_at: datetime
    cik: str | None = None
    facts: object = None
    status: str | None = None

    def __post_init__(self) -> None:
        _aware(self.retrieved_at, "retrieved_at")
        if self.status is not None and self.status not in STATUSES:
            raise ValueError("unknown status")
        if self.cik is not None and (
            not isinstance(self.cik, str)
            or len(self.cik) != 10
            or not self.cik.isascii()
            or not self.cik.isdigit()
        ):
            raise ValueError("cik must have 10 digits")
        if self.status is None and self.cik is None:
            raise ValueError("a successful fetch needs a cik")


def find_cik(payload: object, ticker: str) -> tuple[str | None, str | None]:
    """Look up the zero-padded CIK of a ticker in ``company_tickers.json``.

    :param payload: parsed ``company_tickers.json`` (index -> entry mapping).
    :param ticker: exchange ticker, compared case-insensitively.
    :return: ``(cik, None)`` or ``(None, status)``; several CIKs for one ticker
        are ambiguous and never guessed.
    """
    if not isinstance(payload, Mapping):
        return None, FAILURE_UNEXPECTED_SCHEMA
    wanted = ticker.strip().upper()
    ciks = set()
    for entry in payload.values():
        if not isinstance(entry, Mapping):
            continue
        symbol = entry.get("ticker")
        if not isinstance(symbol, str) or symbol.strip().upper() != wanted:
            continue
        cik = entry.get("cik_str")
        if type(cik) is not int or not 0 < cik < 10**10:
            return None, FAILURE_UNEXPECTED_SCHEMA
        ciks.add(cik)
    if not ciks:
        return None, STATUS_CIK_NOT_FOUND
    if len(ciks) > 1:
        return None, STATUS_CIK_AMBIGUOUS
    return f"{ciks.pop():010d}", None


class EdgarClient:
    """Read-only client for ``company_tickers.json`` and ``companyfacts``.

    One ``fetch`` makes at most two requests (ticker list, company facts), both
    through the shared throttle and with exactly the configured User-Agent.
    """

    def __init__(
        self,
        user_agent: str | None,
        *,
        fetcher: Fetcher = _http_get,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        throttle: RequestThrottle = _PROCESS_THROTTLE,
        require_access: Callable[[], None] = lambda: None,
    ) -> None:
        """:param user_agent: ``SEC_USER_AGENT`` from the configuration, or None.
        :param fetcher: ``(url, headers) -> bytes``; raises on transport errors.
        :param clock: retrieval time source.
        :param throttle: request spacing, by default shared by the process.
        :param require_access: host access check run immediately before each request.
        """
        self._user_agent = user_agent.strip() if isinstance(user_agent, str) else ""
        self._fetcher = fetcher
        self._clock = clock
        self._throttle = throttle
        self._require_access = require_access

    def fetch(self, ticker: str) -> EdgarFetch:
        """Retrieve the company facts of one ticker; never raises for SEC answers.

        :param ticker: exchange ticker of a US issuer.
        :return: the retrieval, or a status without data.
        """
        if not isinstance(ticker, str):
            raise TypeError("ticker must be a string")
        if not self._user_agent:
            return EdgarFetch(self._clock(), status=STATUS_USER_AGENT_MISSING)
        payload, status = self._get(TICKERS_URL)
        if status is None:
            cik, status = find_cik(payload, ticker)
        if status is not None:
            return EdgarFetch(self._clock(), status=status)
        facts, status = self._get(COMPANYFACTS_URL.format(cik=cik))
        return EdgarFetch(self._clock(), cik=cik, facts=facts, status=status)

    def _get(self, url: str) -> tuple[object, str | None]:
        """One throttled request.

        :param url: fixed SEC endpoint.
        :return: ``(parsed JSON, None)`` or ``(None, sanitized status)``.
        """
        self._throttle.wait()
        self._require_access()
        try:
            raw = self._fetcher(url, {"User-Agent": self._user_agent})
        except Exception as error:
            code = getattr(getattr(error, "response", None), "status_code", None)
            # SEC answers 404 for a company without XBRL facts: nothing to show.
            return None, FAILURE_EMPTY if code == 404 else classify_error(error)
        try:
            return json.loads(raw), None
        except (TypeError, ValueError, RecursionError):
            return None, FAILURE_UNEXPECTED_SCHEMA


# --- normalization ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Fact:
    start: date
    end: date
    value: Decimal
    accn: str
    filed: date
    fy: int
    form: str


@dataclass(frozen=True, slots=True)
class _Selection:
    newest: _Fact
    conflict: bool  # The newest filing reports two values for the period.
    earlier: _Fact | None  # Newest earlier filing with a different value.


class _UnexpectedSchema(Exception):
    pass


@dataclass(frozen=True, slots=True)
class RestatementHint:
    """An earlier filing reported a different value for the same period."""

    field: FundamentalField
    period: FlowPeriod
    old_value: Decimal
    new_value: Decimal
    old_accession: str
    new_accession: str

    @property
    def code(self) -> str:
        """:return: ``restated_<field>_<fiscal label>``."""
        return f"restated_{self.field.value}_{self.period.fiscal_label}"


@dataclass(frozen=True, slots=True)
class EdgarFundamentals:
    """Normalized figures of one retrieval; ``status`` None means success."""

    cik: str | None
    retrieved_at: datetime
    status: str | None
    report: ReportIdentity | None = None
    observations: tuple[FundamentalObservation, ...] = ()
    suggestions: tuple[Suggestion, ...] = ()
    restatements: tuple[RestatementHint, ...] = ()
    notes: tuple[str, ...] = ()


def _published_at(filed: date) -> datetime:
    """:return: 00:00 UTC of the filing date."""
    return datetime(filed.year, filed.month, filed.day, tzinfo=UTC)


def _parse_fact(raw: object, instant: bool = False) -> _Fact | None:
    """Typed fact, or None when a required key is absent or malformed.

    An instant fact (balance sheet, cover page) has no ``start``; it is stored
    with ``start == end``.
    """
    if not isinstance(raw, Mapping):
        return None
    try:
        end = date.fromisoformat(raw["end"])
        start = end if instant else date.fromisoformat(raw["start"])
        filed = date.fromisoformat(raw["filed"])
        number = raw["val"]
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            return None
        value = Decimal(str(number))
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None
    accn, fy, form = raw.get("accn"), raw.get("fy"), raw.get("form")
    if (
        not value.is_finite()
        or not isinstance(accn, str)
        or not accn.strip()
        or type(fy) is not int
        or not isinstance(form, str)
        or start > end
    ):
        return None
    return _Fact(start, end, value, accn, filed, fy, form)


def _annual_facts(
    taxonomy: Mapping,
    concept: str,
    retrieved_at: datetime,
    notes: list[str],
    *,
    unit: str = CURRENCY,
    instant: bool = False,
) -> list[_Fact]:
    """Facts of one concept from annual filings; an absent concept has none.

    :param taxonomy: the ``us-gaap`` or ``dei`` facts mapping.
    :param unit: unit key, USD by default.
    :param instant: balance-sheet or cover-page facts (a date, no duration).
    """
    entry = taxonomy.get(concept)
    if entry is None:
        return []
    units = entry.get("units") if isinstance(entry, Mapping) else None
    entries = units.get(unit, []) if isinstance(units, Mapping) else None
    if not isinstance(entries, list):
        raise _UnexpectedSchema
    facts = []
    for raw in entries:
        if isinstance(raw, Mapping) and (
            raw.get("form") not in ANNUAL_FORMS or raw.get("fp") != "FY"
        ):
            continue  # 10-Q and quarterly facts never become annual figures.
        fact = _parse_fact(raw, instant)
        if fact is None:
            notes.append(NOTE_FACT_MALFORMED)
        elif (
            not instant
            and not MIN_ANNUAL_DAYS <= (fact.end - fact.start).days + 1 <= MAX_ANNUAL_DAYS
        ):
            continue  # A 10-K may also carry quarter figures.
        elif _published_at(fact.filed) > retrieved_at:
            # Accepted after hours, dated the next business day: wait for it.
            notes.append(NOTE_FILED_AFTER_RETRIEVAL)
        else:
            facts.append(fact)
    return facts


def _select(facts: Sequence[_Fact]) -> dict[tuple[date, date], _Selection]:
    """Per period the newest filing wins; ties fall to the later accession."""
    history: dict[tuple[date, date], list[_Fact]] = {}
    for fact in sorted(facts, key=lambda f: (f.filed, f.accn)):
        history.setdefault((fact.start, fact.end), []).append(fact)
    selections = {}
    for key, reported in history.items():
        newest = reported[-1]
        selections[key] = _Selection(
            newest,
            any(f.accn == newest.accn and f.value != newest.value for f in reported),
            next(
                (
                    f
                    for f in reversed(reported)
                    if f.accn != newest.accn and f.value != newest.value
                ),
                None,
            ),
        )
    return selections


def _fiscal_labels(facts: Sequence[_Fact]) -> dict[tuple[date, date], str]:
    """Company fiscal year per period, from the newest filing that reports it.

    ``fy`` belongs to the filing, so the comparative years of a 10-K carry the
    filing's year; they are counted back from the filing's latest period end.
    """
    latest_end: dict[str, date] = {}
    for fact in facts:
        latest_end[fact.accn] = max(latest_end.get(fact.accn, fact.end), fact.end)
    newest: dict[tuple[date, date], _Fact] = {}
    for fact in sorted(facts, key=lambda f: (f.filed, f.accn)):
        newest[(fact.start, fact.end)] = fact
    return {
        key: "FY%d"
        % (fact.fy - round((latest_end[fact.accn] - fact.end).days / DAYS_PER_YEAR))
        for key, fact in newest.items()
    }


def _missing(
    field: FundamentalField,
    unit: FundamentalUnit,
    period: InstantPeriod | CurrentSharesPeriod,
    report: ReportIdentity,
    source: FundamentalSource,
    retrieved_at: datetime,
    concepts: Sequence[str],
    taxonomy: str,
) -> FundamentalObservation:
    """:return: a missing observation naming the absent concepts, never a zero."""
    return FundamentalObservation(
        field,
        None,
        ValueStatus.MISSING,
        unit,
        period,
        report,
        FieldProvenance(
            source,
            EvidenceKind.PROVIDER,
            f"{taxonomy}:{concepts[0]}",
            "SEC EDGAR companyfacts: no fact for "
            + " or ".join(f"{taxonomy}:{c}" for c in concepts),
            "missing; never replaced by zero",
            retrieved_at,
        ),
    )


def _balance_observations(
    instants: Mapping[str, Mapping[tuple[date, date], _Selection]],
    bridge: date,
    report: ReportIdentity,
    source: FundamentalSource,
    retrieved_at: datetime,
    notes: list[str],
    *,
    nwc_only: bool = False,
) -> list[FundamentalObservation]:
    """Balance-sheet observations of the annual filings at the bridge date.

    :param instants: per concept the selected instant facts, keyed ``(end, end)``.
    :param bridge: end of the newest annual period.
    :param notes: receives advisory codes (conflicts, operating leases).
    :param nwc_only: select only operating NWC for a historical balance date.
    :return: one observation per entry of ``BALANCE_FIELDS``; a required term
        without a fact makes the field missing, a conflict or a negative claim
        or debt makes it invalid.
    """
    key = (bridge, bridge)
    period = InstantPeriod(bridge)
    money = FundamentalUnit(UnitKind.MONEY, Decimal(1), CURRENCY)
    observations = []
    for field, terms, formula in BALANCE_FIELDS[:1] if nwc_only else BALANCE_FIELDS:
        total = Decimal(0)
        used: list[tuple[str, _Fact]] = []
        absent: Sequence[str] | None = None
        conflict = False
        for sign, concepts, optional in terms:
            hit = next(
                ((c, instants[c][key]) for c in concepts if key in instants[c]), None
            )
            if hit is not None:
                concept, selection = hit
                conflict = conflict or selection.conflict
                total += sign * selection.newest.value
                used.append((concept, selection.newest))
            elif not optional and absent is None:
                absent = concepts
        if absent is not None:
            observations.append(
                _missing(
                    field, money, period, report, source, retrieved_at, absent, TAXONOMY
                )
            )
            continue
        if conflict:
            notes.append(NOTE_CONFLICTING_VALUES)
        # Only a working capital may be negative; debt and claims are nonnegative.
        invalid = conflict or (field is not FundamentalField.OPERATING_NWC and total < 0)
        observations.append(
            FundamentalObservation(
                field,
                None if invalid else total,
                ValueStatus.INVALID if invalid else ValueStatus.AVAILABLE,
                money,
                period,
                report,
                FieldProvenance(
                    source,
                    EvidenceKind.PROVIDER,
                    "+".join(f"{TAXONOMY}:{c}@{f.accn}" for c, f in used),
                    f"SEC EDGAR companyfacts, instant facts of {bridge.isoformat()}",
                    formula,
                    retrieved_at,
                    published_at=_published_at(max(f.filed for _, f in used)),
                ),
            )
        )
    # Operating leases are never added silently (owner confirms the treatment).
    if not nwc_only and any(
        key in instants[c] and instants[c][key].newest.value > 0
        for c in OPERATING_LEASE_CONCEPTS
    ):
        notes.append(NOTE_OPERATING_LEASE)
    return observations


def _shares_observation(
    selections: Mapping[tuple[date, date], _Selection],
    bridge: date,
    report: ReportIdentity,
    source: FundamentalSource,
    retrieved_at: datetime,
    notes: list[str],
) -> FundamentalObservation:
    """Latest cover-page share count of the annual filings with its own date.

    :param selections: selected ``dei`` facts, keyed ``(end, end)``.
    :param bridge: only the placeholder date of a missing observation.
    :return: the count at its cover date; missing without any fact; invalid when
        the winning filing reports several counts (e.g. share classes) or a
        count that is not positive.
    """
    unit = FundamentalUnit(UnitKind.SHARES, Decimal(1))
    if not selections:
        return _missing(
            FundamentalField.OUTSTANDING_SHARES,
            unit,
            CurrentSharesPeriod(bridge, SPLIT_BASIS_UNVERIFIED),
            report,
            source,
            retrieved_at,
            (SHARES_CONCEPT,),
            DEI_TAXONOMY,
        )
    selection = selections[max(selections)]
    fact = selection.newest
    invalid = selection.conflict or fact.value <= 0
    if selection.conflict:
        notes.append(NOTE_CONFLICTING_VALUES)
    return FundamentalObservation(
        FundamentalField.OUTSTANDING_SHARES,
        None if invalid else fact.value,
        ValueStatus.INVALID if invalid else ValueStatus.AVAILABLE,
        unit,
        CurrentSharesPeriod(fact.end, SPLIT_BASIS_UNVERIFIED),
        report,
        FieldProvenance(
            source,
            EvidenceKind.PROVIDER,
            f"{DEI_TAXONOMY}:{SHARES_CONCEPT}@{fact.accn}",
            f"SEC EDGAR companyfacts {DEI_TAXONOMY}:{SHARES_CONCEPT}, "
            f"cover page of form {fact.form}",
            "unchanged; count on the cover date, split basis not verified",
            retrieved_at,
            published_at=_published_at(fact.filed),
        ),
    )


def _valuation_periods(
    periods: dict[tuple[date, date], FlowPeriod],
) -> dict[tuple[date, date], FlowPeriod]:
    """Select up to three unambiguous consecutive years ending at the latest date."""
    by_end: dict[date, list[FlowPeriod]] = {}
    for period in periods.values():
        by_end.setdefault(period.end, []).append(period)
    selected = {}
    end = max(by_end)
    for _ in range(3):
        candidates = by_end.get(end, [])
        if len(candidates) != 1 or any(
            p.fiscal_label == candidates[0].fiscal_label for p in selected.values()
        ):
            break
        period = candidates[0]
        selected[period.start, period.end] = period
        end = period.start - timedelta(days=1)
    return selected


def normalize_company_facts(
    fetch: EdgarFetch,
    *,
    issuer_id: str,
    consolidation_scope: str,
    for_valuation: bool = False,
) -> EdgarFundamentals:
    """Annual flow, balance-sheet and share observations; never raises for SEC data.

    :param fetch: result of ``EdgarClient.fetch``.
    :param issuer_id: owner-verified issuer the report belongs to.
    :param consolidation_scope: owner-verified consolidation scope.
    :param for_valuation: select the newest contiguous years and their NWC dates.
    :return: flow observations newest period first, then the balance-sheet and
        share observations at the bridge date, tax-rate suggestions, restatement
        hints and advisory notes; a status and no numbers when unusable.
    """
    if not isinstance(fetch, EdgarFetch):
        raise TypeError("fetch must be EdgarFetch")

    def failed(status: str, notes: Sequence[str] = ()) -> EdgarFundamentals:
        """:return: the status without numbers, notes deduplicated."""
        return EdgarFundamentals(
            fetch.cik, fetch.retrieved_at, status, notes=tuple(dict.fromkeys(notes))
        )

    if fetch.status is not None:
        return failed(fetch.status)
    payload = fetch.facts
    if not isinstance(payload, Mapping) or not isinstance(payload.get("facts"), Mapping):
        return failed(FAILURE_UNEXPECTED_SCHEMA)
    if payload.get("cik") != int(fetch.cik):
        return failed(FAILURE_IDENTITY_MISMATCH)  # The answer is another company's.
    us_gaap = payload["facts"].get(TAXONOMY)
    if us_gaap is None:
        return failed(FAILURE_EMPTY)
    dei = payload["facts"].get(DEI_TAXONOMY, {})  # Absent: the share count is missing.
    if not isinstance(us_gaap, Mapping) or not isinstance(dei, Mapping):
        return failed(FAILURE_UNEXPECTED_SCHEMA)
    notes: list[str] = []
    concepts = [c for _, names in FLOW_CONCEPTS for c in names]
    try:
        series = {
            c: _annual_facts(us_gaap, c, fetch.retrieved_at, notes)
            for c in (*concepts, TAX_CONCEPT, PRETAX_CONCEPT)
        }
        instants = {
            c: _select(_annual_facts(us_gaap, c, fetch.retrieved_at, notes, instant=True))
            for c in (*BALANCE_CONCEPTS, *OPERATING_LEASE_CONCEPTS)
        }
        cover = _select(
            _annual_facts(
                dei,
                SHARES_CONCEPT,
                fetch.retrieved_at,
                notes,
                unit=SHARES_UNIT,
                instant=True,
            )
        )
    except _UnexpectedSchema:
        return failed(FAILURE_UNEXPECTED_SCHEMA)
    flow_facts = [f for c in concepts for f in series[c]]
    if not flow_facts:
        return failed(FAILURE_EMPTY, notes)

    labels = _fiscal_labels(flow_facts)
    periods = {
        key: FlowPeriod(key[0], key[1], PeriodKind.FISCAL_YEAR, label, True)
        for key, label in sorted(labels.items(), key=lambda i: i[0][1], reverse=True)
    }
    if for_valuation:
        try:
            periods = _valuation_periods(periods)
        except OverflowError:  # No representable opening balance date.
            return failed(FAILURE_UNEXPECTED_SCHEMA, notes)
        if not periods:
            return failed(STATUS_AMBIGUOUS_ANNUAL_PERIOD, notes)
    selections = {c: _select(facts) for c, facts in series.items()}
    chosen = []  # (field, period key, concept, fallback, selection or None)
    for key in periods:
        for field, names in FLOW_CONCEPTS:
            # Per year: the preferred concept, else the marked fallback.
            concept = next((c for c in names if key in selections[c]), names[0])
            chosen.append(
                (field, key, concept, concept != names[0], selections[concept].get(key))
            )
    newest = max(
        (s.newest for *_, s in chosen if s is not None),
        key=lambda f: (f.filed, f.accn),
    )
    report = ReportIdentity(
        issuer_id, f"{PROVIDER}-{newest.accn}", newest.accn, consolidation_scope
    )
    source = FundamentalSource(PROVIDER, fetch.cik)
    money = FundamentalUnit(UnitKind.MONEY, Decimal(1), CURRENCY)
    observations: list[FundamentalObservation] = []
    restatements: list[RestatementHint] = []

    for field, key, concept, fallback, selection in chosen:
        period = periods[key]
        if selection is None:
            provenance = FieldProvenance(
                source,
                EvidenceKind.PROVIDER,
                f"{TAXONOMY}:{concept}",
                f"SEC EDGAR companyfacts: no annual fact for {TAXONOMY}:{concept}",
                "missing; never replaced by zero",
                fetch.retrieved_at,
            )
            observations.append(
                FundamentalObservation(
                    field, None, ValueStatus.MISSING, money, period, report, provenance
                )
            )
            continue
        fact = selection.newest
        normalization = (
            "reported positive; used as positive deduction"
            if field is FundamentalField.CAPEX
            else "unchanged; USD as reported"
        )
        if fallback:
            normalization += "; fallback concept, definition may differ from preferred"
            notes.append(f"fallback_concept_{field.value}")
        negative = field is not FundamentalField.EBIT and fact.value < 0
        if negative and field is FundamentalField.CAPEX:
            notes.append(NOTE_CAPEX_SIGN)
        if selection.conflict:
            notes.append(NOTE_CONFLICTING_VALUES)
        invalid = negative or selection.conflict
        provenance = FieldProvenance(
            source,
            EvidenceKind.PROVIDER,
            f"{TAXONOMY}:{concept}@{fact.accn}",
            f"SEC EDGAR companyfacts {TAXONOMY}:{concept}, form {fact.form}",
            normalization,
            fetch.retrieved_at,
            published_at=_published_at(fact.filed),
        )
        observations.append(
            FundamentalObservation(
                field,
                None if invalid else fact.value,
                ValueStatus.INVALID if invalid else ValueStatus.AVAILABLE,
                money,
                period,
                report,
                provenance,
            )
        )
        # A conflicting newest filing has no single new value to compare with.
        if selection.earlier is not None and not selection.conflict:
            restatements.append(
                RestatementHint(
                    field,
                    period,
                    selection.earlier.value,
                    fact.value,
                    selection.earlier.accn,
                    fact.accn,
                )
            )

    # The newest annual period ends at the bridge date of the newest 10-K.
    bridge = next(iter(periods))[1]
    observations += _balance_observations(
        instants, bridge, report, source, fetch.retrieved_at, notes
    )
    if for_valuation:
        for start, _ in periods:
            observations += _balance_observations(
                instants, start - timedelta(days=1), report, source, fetch.retrieved_at,
                notes, nwc_only=True,
            )
    observations.append(
        _shares_observation(cover, bridge, report, source, fetch.retrieved_at, notes)
    )

    suggestions = []
    for key, period in periods.items():
        # The operating rate stays manual, as on the yfinance path.
        observations.append(
            FundamentalObservation(
                FundamentalField.OPERATING_TAX_RATE,
                None,
                ValueStatus.MISSING,
                FundamentalUnit(UnitKind.RATE, Decimal(1)),
                period,
                report,
                FieldProvenance(
                    source,
                    EvidenceKind.PROVIDER,
                    NOT_SUPPLIED,
                    "SEC EDGAR: no source for the operating tax rate",
                    "no provider source for the operating rate",
                    fetch.retrieved_at,
                ),
            )
        )
        tax = selections[TAX_CONCEPT].get(key)
        pretax = selections[PRETAX_CONCEPT].get(key)
        if (
            tax is None
            or pretax is None
            or tax.conflict
            or pretax.conflict
            or pretax.newest.value <= 0
        ):
            continue
        rate = tax.newest.value / pretax.newest.value
        if 0 <= rate < 1:
            suggestions.append(
                Suggestion(
                    FundamentalField.OPERATING_TAX_RATE, period, rate, TAX_RATE_BASIS
                )
            )

    return EdgarFundamentals(
        fetch.cik,
        fetch.retrieved_at,
        None,
        report,
        tuple(observations),
        tuple(suggestions),
        tuple(restatements),
        tuple(dict.fromkeys(notes)),
    )


@dataclass(frozen=True, slots=True)
class SourceMismatch:
    """EDGAR and yfinance differ by more than the tolerance for one field and period."""

    field: FundamentalField
    period: FlowPeriod | InstantPeriod | CurrentSharesPeriod  # The EDGAR period.
    edgar_value: Decimal
    yfinance_value: Decimal
    deviation: Decimal  # Relative to the larger absolute value.

    @property
    def code(self) -> str:
        """:return: ``source_mismatch_<field>``."""
        return f"source_mismatch_{self.field.value}"


def _period_end(period: FlowPeriod | InstantPeriod | CurrentSharesPeriod) -> date:
    """:return: the period end, or the date of an instant or count."""
    return period.end if isinstance(period, FlowPeriod) else period.as_of


def reconcile_sources(
    edgar: EdgarFundamentals, yfinance: NormalizedFundamentals
) -> tuple[SourceMismatch, ...]:
    """Compare the available figures of both sources per field and period end.

    Only pairs with a usable number on both sides, period ends at most
    ``PERIOD_END_TOLERANCE_DAYS`` apart (nearest wins, as on the yfinance path)
    and the same unit (currency, scale) are compared; everything else has no
    counterpart and stays silent. The deviation is ``|a - b|`` over the larger
    absolute value.

    :param edgar: result of ``normalize_company_facts``.
    :param yfinance: result of ``normalize_statements`` for the same issuer.
    :return: one mismatch per pair above ``SOURCE_TOLERANCE``, in EDGAR order.
    """
    if not isinstance(edgar, EdgarFundamentals):
        raise TypeError("edgar must be EdgarFundamentals")
    if not isinstance(yfinance, NormalizedFundamentals):
        raise TypeError("yfinance must be NormalizedFundamentals")
    own = [o for o in edgar.observations if o.status is ValueStatus.AVAILABLE]
    fields = {o.field for o in own}
    other: dict[FundamentalField, dict[date, FundamentalObservation]] = {}
    for o in yfinance.observations:
        if o.status is ValueStatus.AVAILABLE and o.field in fields:
            other.setdefault(o.field, {})[_period_end(o.period)] = o
    mismatches = []
    for obs in own:
        # yfinance may date a 52/53-week year a few days off the SEC period end.
        ends = other.get(obs.field, {})
        match = ends.get(_aligned_end(tuple(ends), _period_end(obs.period)))
        if match is None or match.unit != obs.unit or match.value == obs.value:
            continue
        deviation = abs(obs.value - match.value) / max(abs(obs.value), abs(match.value))
        if deviation > SOURCE_TOLERANCE:
            mismatches.append(
                SourceMismatch(obs.field, obs.period, obs.value, match.value, deviation)
            )
    return tuple(mismatches)


__all__ = [
    "COMPANYFACTS_URL",
    "TICKERS_URL",
    "EdgarClient",
    "EdgarFetch",
    "EdgarFundamentals",
    "RequestThrottle",
    "RestatementHint",
    "SourceMismatch",
    "find_cik",
    "normalize_company_facts",
    "reconcile_sources",
]
