"""SEC EDGAR client and annual flow figures for US issuers (#149).

Second fundamentals source next to yfinance: annual EBIT, D&A, capex and the
inputs of an effective tax rate from the SEC ``companyfacts`` API, each with
filing date and accession number. ``EdgarClient`` only retrieves (injectable
fetcher, clock and throttle, so tests need no network);
``normalize_company_facts`` is pure and maps one retrieval onto the contracts
of ``fundamentals``.

Rules (docs/FUNDAMENTALS_EDGAR.md):

- Annual means form 10-K or 10-K/A, ``fp == "FY"`` and 364 to 371 days.
  Quarterly, year-to-date and 10-Q facts never become annual figures.
- If several filings report the same period, the newest ``filed`` wins; an
  earlier differing value becomes a ``restated_<field>_<fiscal label>`` hint.
- A missing concept is a missing observation, never zero. The effective tax
  rate is only a ``Suggestion``, never an observation.
- Without a User-Agent no request is made; at most ten requests per second per
  process (SEC fair access). Failures are sanitized codes; the User-Agent,
  URLs and raw responses never appear in a status or log.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from threading import Lock

import requests

from portfolio_dashboard.fundamentals import (
    EvidenceKind,
    FieldProvenance,
    FlowPeriod,
    FundamentalField,
    FundamentalObservation,
    FundamentalSource,
    FundamentalUnit,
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
    Suggestion,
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

STATUS_USER_AGENT_MISSING = "edgar_user_agent_missing"
STATUS_CIK_NOT_FOUND = "edgar_cik_not_found"
STATUS_CIK_AMBIGUOUS = "edgar_cik_ambiguous"
STATUSES = frozenset(
    {
        STATUS_USER_AGENT_MISSING,
        STATUS_CIK_NOT_FOUND,
        STATUS_CIK_AMBIGUOUS,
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


@dataclass(frozen=True, slots=True)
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
        if self.cik is not None and (len(self.cik) != 10 or not self.cik.isdigit()):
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
    ) -> None:
        """:param user_agent: ``SEC_USER_AGENT`` from the configuration, or None.
        :param fetcher: ``(url, headers) -> bytes``; raises on transport errors.
        :param clock: retrieval time source.
        :param throttle: request spacing, by default shared by the process.
        """
        self._user_agent = user_agent.strip() if isinstance(user_agent, str) else ""
        self._fetcher = fetcher
        self._clock = clock
        self._throttle = throttle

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
        try:
            raw = self._fetcher(url, {"User-Agent": self._user_agent})
        except Exception as error:
            code = getattr(getattr(error, "response", None), "status_code", None)
            # SEC answers 404 for a company without XBRL facts: nothing to show.
            return None, FAILURE_EMPTY if code == 404 else classify_error(error)
        try:
            return json.loads(raw), None
        except (TypeError, ValueError):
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
    """Normalized annual flows of one retrieval; ``status`` None means success."""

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


def _parse_fact(raw: object) -> _Fact | None:
    """Typed fact, or None when a required key is absent or malformed."""
    if not isinstance(raw, Mapping):
        return None
    try:
        start = date.fromisoformat(raw["start"])
        end = date.fromisoformat(raw["end"])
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
    us_gaap: Mapping, concept: str, retrieved_at: datetime, notes: list[str]
) -> list[_Fact]:
    """Annual USD facts of one concept; an absent concept has none."""
    entry = us_gaap.get(concept)
    if entry is None:
        return []
    units = entry.get("units") if isinstance(entry, Mapping) else None
    entries = units.get(CURRENCY, []) if isinstance(units, Mapping) else None
    if not isinstance(entries, list):
        raise _UnexpectedSchema
    facts = []
    for raw in entries:
        if isinstance(raw, Mapping) and (
            raw.get("form") not in ANNUAL_FORMS or raw.get("fp") != "FY"
        ):
            continue  # 10-Q and quarterly facts never become annual figures.
        fact = _parse_fact(raw)
        if fact is None:
            notes.append(NOTE_FACT_MALFORMED)
        elif not MIN_ANNUAL_DAYS <= (fact.end - fact.start).days + 1 <= MAX_ANNUAL_DAYS:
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


def normalize_company_facts(
    fetch: EdgarFetch, *, issuer_id: str, consolidation_scope: str
) -> EdgarFundamentals:
    """Annual flow observations of one retrieval; never raises for SEC data.

    :param fetch: result of ``EdgarClient.fetch``.
    :param issuer_id: owner-verified issuer the report belongs to.
    :param consolidation_scope: owner-verified consolidation scope.
    :return: observations newest period first, tax-rate suggestions, restatement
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
    if not isinstance(us_gaap, Mapping):
        return failed(FAILURE_UNEXPECTED_SCHEMA)
    notes: list[str] = []
    concepts = [c for _, names in FLOW_CONCEPTS for c in names]
    try:
        series = {
            c: _annual_facts(us_gaap, c, fetch.retrieved_at, notes)
            for c in (*concepts, TAX_CONCEPT, PRETAX_CONCEPT)
        }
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


__all__ = [
    "COMPANYFACTS_URL",
    "TICKERS_URL",
    "EdgarClient",
    "EdgarFetch",
    "EdgarFundamentals",
    "RequestThrottle",
    "RestatementHint",
    "find_cik",
    "normalize_company_facts",
]
