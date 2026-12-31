"""Deterministic fact bundle for the LLM stock analysis (#154).

``build_bundle`` turns the data the app already holds for one listing into a
versioned, JSON-serialisable document. Python computes every number; the LLM
only cites facts by ``id`` (``docs/ADHOC_ANALYSIS.md``). Each fact carries
``id``, ``value``, ``unit``, ``period``, ``source`` and ``as_of``; a missing value
is ``null`` with a ``reason``, never zero.

Privacy: only allowlisted fields enter the bundle. Sheet labels, comparison
listings, owner input versions, identity evidence, manual values, confirmations
and scenario texts are never read, so holdings and account data cannot leak.
"""

import json
import math
import numbers
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal

import numpy as np
import pandas as pd

from portfolio_dashboard.dcf import MODEL_VERSION, ScenarioValuationSet
from portfolio_dashboard.edgar import (
    CURRENCY as EDGAR_CURRENCY,
)
from portfolio_dashboard.edgar import (
    FILING_WINDOW_DAYS,
    SOURCE_TOLERANCE,
    EdgarFundamentals,
    FilingEvent,
    RestatementHint,
    SourceMismatch,
)
from portfolio_dashboard.edgar import (
    PROVIDER as EDGAR_PROVIDER,
)
from portfolio_dashboard.exploration.calculations import (
    implied_growth,
    implied_target_fcf,
)
from portfolio_dashboard.exploration.data import statement
from portfolio_dashboard.exploration.summary import bundle_history
from portfolio_dashboard.fundamentals import (
    CURRENT_SHARE_FIELDS,
    EvidenceKind,
    FlowPeriod,
    FundamentalField,
    FundamentalReportSet,
    FundamentalUnit,
    PeriodKind,
    UnitKind,
    WeightedSharesPeriod,
)
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.models import ValueStatus, _aware
from portfolio_dashboard.technicals import (
    INSUFFICIENT_HISTORY,
    High52wResult,
    _validated_52w_window,
)

SCHEMA_VERSION = 1
APP_SOURCE = "app"  # Placeholder facts that state why a whole input is absent.

# Reverse DCF as in Fundamental theme 27: CFO - capex base, constant share count.
# Unlike the theme, its spot is the last completed close, never an open bar.
RDCF_RATES = (0.08, 0.09, 0.10, 0.11, 0.12)
RDCF_TERMINAL_GROWTH = 0.025
RDCF_YEARS = 10
RDCF_RAMP_YEARS = 3
RDCF_GROWTH_AFTER_RAMP = 0.05
CASH_FLOW_ROWS = ["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow"]

# Current Yahoo multiples: fact id suffix -> info key.
MULTIPLES = {
    "trailing_pe": "trailingPE",
    "forward_pe": "forwardPE",
    "price_to_book": "priceToBook",
    "price_to_sales": "priceToSalesTrailing12Months",
    "ev_to_ebitda": "enterpriseToEbitda",
    "ev_to_revenue": "enterpriseToRevenue",
}
ESTIMATE_PERIODS = {"0y": "current_year", "+1y": "next_year"}
ESTIMATE_COLUMNS = ("avg", "low", "high", "numberOfAnalysts")
PRICE_TARGETS = ("low", "mean", "median", "high")


def _number(value: object) -> int | float | None:
    """:return: a finite JSON number; bools, text and NaN/infinity give None."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real | Decimal):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() and abs(number) < 2**53 else number


def _iso(value: date | datetime | pd.Timestamp | None) -> str | None:
    """:return: ISO text of a date or time; timestamps without a time become dates."""
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        value = value.date() if value == value.normalize() else value.to_pydatetime()
    return value.isoformat()


def _fact(
    fact_id: str,
    value: object,
    unit: str | None,
    period: dict | None,
    source: str,
    as_of: str,
    reason: str | None = None,
    **extra: object,
) -> dict:
    """Build one fact; a value that is not a finite number or text becomes null.

    :param fact_id: stable id the LLM cites.
    :param value: number or text; anything else is treated as missing.
    :param unit: currency code, ``fraction``, ``x``, ``shares``, ``count`` or None.
    :param period: ``{"date"}`` or ``{"start", "end"[, "label"]}``, None if current.
    :param source: provider or calculation that supplies the value.
    :param as_of: ISO time the value was known.
    :param reason: why the value is missing; ignored when a value exists.
    :param extra: further JSON-serialisable attributes.
    :return: fact dictionary.
    """
    value = value if isinstance(value, str) and value.strip() else _number(value)
    fact = {
        "id": fact_id,
        "value": value,
        "unit": unit,
        "period": period,
        "source": source,
        "as_of": as_of,
        **extra,
    }
    if value is None:
        fact["reason"] = reason or "not_available"
    return fact


def _year_tokens(ends: Iterable[date]) -> dict[date, str]:
    """``FY<end year>`` per period end, or full dates if two ends share a year.

    52/53-week years can end twice in one calendar year (early January and late
    December); the ids must stay unique.
    """
    ends = sorted(set(ends))
    if len({end.year for end in ends}) == len(ends):
        return {end: f"FY{end.year}" for end in ends}
    return {end: f"FY{end.isoformat()}" for end in ends}


def _flow_period(period: FlowPeriod) -> dict:
    return {
        "label": period.fiscal_label,
        "start": period.start.isoformat(),
        "end": period.end.isoformat(),
    }


def _unit(unit: FundamentalUnit | None) -> str | None:
    """:return: the bundle unit of a known fundamental unit, else None."""
    if unit is None or not unit.known:
        return None
    if unit.kind is UnitKind.MONEY:
        return unit.currency
    return "shares" if unit.kind is UnitKind.SHARES else "fraction"


def _edgar_unit(field: FundamentalField) -> str:
    """:return: the unit EDGAR uses for a field (scale 1, USD for amounts)."""
    if field in CURRENT_SHARE_FIELDS or field is FundamentalField.WEIGHTED_EPS_SHARES:
        return "shares"
    if field is FundamentalField.OPERATING_TAX_RATE:
        return "fraction"
    return EDGAR_CURRENCY


def _identity(analysis: Mapping, symbol: str, source: str, as_of: str) -> list[dict]:
    """Ticker, Yahoo name, venue and currencies; Sheet labels are never used."""
    info = analysis.get("info") or {}
    return [
        _fact("identity.ticker", symbol, None, None, source, as_of),
        _fact(
            "identity.name",
            info.get("longName") or info.get("shortName"),
            None, None, source, as_of, "not_in_provider_metadata",
        ),
        _fact("identity.exchange", analysis.get("exchange"), None, None, source, as_of),
        _fact(
            "identity.trading_currency",
            (analysis.get("currencies") or {}).get(symbol),
            None, None, source, as_of,
        ),
        _fact(
            "identity.reporting_currency",
            info.get("financialCurrency"),
            None, None, source, as_of, "not_in_provider_metadata",
        ),
    ]


def _completed_range(analysis: Mapping) -> tuple[High52wResult, Decimal | None]:
    """Evaluate the selected listing on completed sessions at the snapshot time.

    Calendar and window rules are those of the Technik tab, so an open session's
    bar never counts as a close.

    :return: 52-week result (reference date, last close, high) and the window's low.
    """
    history, calendar, observed_at, reason = bundle_history(analysis)
    if history is None:
        return High52wResult(reason=reason), None
    result, _, closes = _validated_52w_window(history, calendar, observed_at)
    return result, None if closes is None else min(closes)


def _price(
    analysis: Mapping,
    symbol: str,
    completed: High52wResult,
    low: Decimal | None,
    source: str,
    as_of: str,
) -> list[dict]:
    """Last completed close and the 52-week closing range of the selected listing."""
    currency = (analysis.get("currencies") or {}).get(symbol)
    frame = (analysis.get("prices") or {}).get(symbol)
    close = None if frame is None or "Close" not in frame else frame["Close"].dropna()
    info = analysis.get("info") or {}
    facts = [
        _fact(
            "price.market_cap", info.get("marketCap") if currency else None,
            currency, None, source, as_of,
            "not_in_provider_metadata" if currency else "currency_unknown",
        )
    ]
    if close is None or close.empty or currency is None:
        reason = "currency_unknown" if currency is None else "prices_unavailable"
        return facts + [
            _fact(f"price.{name}", None, currency, None, source, as_of, reason)
            for name in ("last_close", "high_52w", "low_52w")
        ]
    day = completed.as_of_date
    period = (
        None
        if completed.window_start is None
        else {"start": _iso(completed.window_start), "end": _iso(day)}
    )
    reason = completed.reason
    if reason == INSUFFICIENT_HISTORY:
        # A shorter history would understate the range; it stays missing instead.
        reason = "history_shorter_than_52_weeks"
    return facts + [
        _fact("price.last_close", completed.current_close, currency,
              None if day is None else {"date": _iso(day)}, source, as_of, reason),
        _fact("price.high_52w", completed.high_price, currency, period, source, as_of,
              reason),
        _fact("price.low_52w", low, currency, period, source, as_of, reason),
    ]


def _fundamentals(
    report_set: FundamentalReportSet | None,
    company_facts: EdgarFundamentals | None,
    status: str | None,
    as_of: str,
) -> list[dict]:
    """Provider evidence with source and publication date.

    Without a report set the SEC company facts are listed as they are. Manual
    amendments are owner input, not facts, and stay out.
    """
    if report_set is not None:
        provider = (report_set.report_source or report_set.identity.source).provider
        currency = report_set.currency
    elif company_facts is not None:
        provider, currency = EDGAR_PROVIDER, EDGAR_CURRENCY
    else:
        return [_fact("fund.report_set", None, None, None, APP_SOURCE, as_of,
                      status or "report_set_unavailable")]
    observations = []
    for observation in (report_set or company_facts).observations:
        period = observation.period
        if isinstance(period, WeightedSharesPeriod):
            period = period.period
        if observation.provenance.kind is not EvidenceKind.PROVIDER or (
            isinstance(period, FlowPeriod) and period.kind is not PeriodKind.FISCAL_YEAR
        ):
            continue
        observations.append((observation, period))
    tokens = _year_tokens(p.end for _, p in observations if isinstance(p, FlowPeriod))
    facts = [
        _fact("fund.provider", provider, None, None, provider, as_of),
        _fact("fund.currency", currency, None, None, provider, as_of),
    ]
    for observation, period in observations:
        flow = isinstance(period, FlowPeriod)
        unit = _unit(observation.unit)
        value = reason = None
        if observation.status is not ValueStatus.AVAILABLE:
            reason = f"{observation.status.value}: {observation.provenance.raw_definition}"
        elif unit is None:
            reason = "unknown_unit"
        else:
            value = observation.value * observation.unit.scale
        provenance = observation.provenance
        facts.append(
            _fact(
                f"fund.{observation.field.value}."
                + (tokens[period.end] if flow else period.as_of.isoformat()),
                value,
                unit,
                _flow_period(period) if flow else {"date": period.as_of.isoformat()},
                provenance.source.provider,
                _iso(provenance.retrieved_at),
                reason,
                published_at=_iso(provenance.published_at),
                reference=provenance.field_reference,
            )
        )
    return facts


def annual_revenue(income: object) -> pd.Series | None:
    """Return revenue per period, deriving values Yahoo no longer reports.

    Uses ``Total Revenue`` where present, otherwise ``Gross Profit + Cost Of Revenue``.
    ``Operating Revenue`` is never a substitute: it differs from revenue for some issuers.

    :param income: Provider income statement with line items as index and period ends as columns.
    :return: Numeric series by period end, or ``None`` when neither source has a value.
    """
    if not isinstance(income, pd.DataFrame) or income.empty:
        return None

    def row(name: str) -> pd.Series:
        """Read one line item as numbers, all missing when the provider omits it."""
        if name not in income.index:
            return pd.Series(float("nan"), index=income.columns)
        values = income.loc[name]
        if isinstance(values, pd.DataFrame):
            values = values.iloc[0]
        return pd.to_numeric(values, errors="coerce")

    revenue = row("Total Revenue").fillna(row("Gross Profit") + row("Cost Of Revenue"))
    return None if revenue.isna().all() else revenue


def _revenue(analysis: Mapping, source: str, as_of: str) -> list[dict]:
    """Annual Yahoo revenue in the reporting currency and its year-over-year change."""
    series = annual_revenue(analysis.get("income"))
    currency = (analysis.get("info") or {}).get("financialCurrency")
    if series is None or not currency:
        reason = "revenue_unavailable" if currency else "reporting_currency_unknown"
        return [_fact("revenue", None, currency, None, source, as_of, reason)]
    series = series.copy()
    series.index = pd.to_datetime(series.index)
    series = series.sort_index()
    ends = [timestamp.date() for timestamp in series.index]
    tokens = _year_tokens(ends)
    facts = []
    previous = None
    for end, value in zip(ends, series.tolist()):
        token = tokens[end]
        facts.append(
            _fact(f"revenue.{token}", value, currency, {"end": end.isoformat()},
                  source, as_of, "not_reported")
        )
        if previous is not None:
            prior_end, prior = previous
            growth, reason = None, "periods_not_consecutive"
            if 350 <= (end - prior_end).days <= 380:
                reason = "revenue_missing_or_base_not_positive"
                if _number(prior) is not None and prior > 0 and _number(value) is not None:
                    growth = value / prior - 1
            facts.append(
                _fact(f"revenue.growth.{token}", growth, "fraction",
                      {"start": prior_end.isoformat(), "end": end.isoformat()},
                      source, as_of, reason)
            )
        previous = end, value
    return facts


def _multiples(analysis: Mapping, source: str, as_of: str) -> list[dict]:
    """Current multiples from Yahoo metadata and the trailing P/E history."""
    info = analysis.get("info") or {}
    facts = [
        _fact(f"multiple.{name}", info.get(key), "x", None, source, as_of,
              "not_in_provider_metadata")
        for name, key in MULTIPLES.items()
    ]
    valuation = analysis.get("valuation")
    if valuation is None or "Trailing P/E" not in valuation.index:
        return facts + [
            _fact("pe_history", None, "x", None, source, as_of, "resource_unavailable")
        ]
    row = valuation.loc["Trailing P/E"].drop(labels="Current", errors="ignore")
    for label, value in row.items():
        day = pd.Timestamp(label).date().isoformat()
        facts.append(
            _fact(f"pe_history.{day}", value, "x", {"date": day}, source, as_of,
                  "not_reported")
        )
    return facts


def _estimates(analysis: Mapping, source: str, as_of: str) -> list[dict]:
    """Analyst EPS and revenue estimates and price targets."""
    info = analysis.get("info") or {}
    reporting = info.get("financialCurrency")
    trading = (analysis.get("currencies") or {}).get(analysis["symbol"])
    facts = []
    for name, key, unit in (
        ("eps", "estimates", f"{reporting}/share" if reporting else None),
        ("revenue", "revenue_estimates", reporting),
    ):
        frame = analysis.get(key)
        if frame is None:
            facts.append(_fact(f"estimate.{name}", None, unit, None, source, as_of,
                               "resource_unavailable"))
            continue
        for row, label in ESTIMATE_PERIODS.items():
            for column in ESTIMATE_COLUMNS:
                value = (
                    frame.at[row, column]
                    if row in frame.index and column in frame.columns
                    else None
                )
                facts.append(
                    _fact(
                        f"estimate.{name}.{label}.{column}",
                        value if unit else None,
                        "count" if column == "numberOfAnalysts" else unit,
                        {"label": row},
                        source,
                        as_of,
                        "not_reported" if unit else "reporting_currency_unknown",
                    )
                )
    targets = analysis.get("targets")
    for key in PRICE_TARGETS:
        facts.append(
            _fact(
                f"estimate.price_target.{key}",
                targets.get(key) if targets is not None and trading else None,
                trading, None, source, as_of,
                "resource_unavailable" if targets is None else "not_reported",
            )
        )
    return facts


def _reverse_dcf(
    analysis: Mapping, symbol: str, spot_close: Decimal | None, source: str, as_of: str
) -> list[dict]:
    """Implied growth (positive base) or implied year-3 cash flow, theme 27 rules."""
    info = analysis.get("info") or {}
    currency = info.get("financialCurrency")

    def unavailable(reason: str) -> list[dict]:
        return [_fact("rdcf.base_fcf", None, currency, None, source, as_of, reason)]

    if blocked := (analysis.get("errors") or {}).get("reverse_dcf"):
        return unavailable(blocked)
    if analysis.get("cash") is None:
        return unavailable("cash_flow_unavailable")
    if not currency or currency != (analysis.get("currencies") or {}).get(symbol):
        # Market value and cash flow must share one currency.
        return unavailable("currency_mismatch")
    flows = statement(analysis, "cash", CASH_FLOW_ROWS).dropna()
    if flows.empty:
        return unavailable("cash_flow_rows_missing")
    capex = flows["Capital Expenditure"].abs()
    if not np.allclose(
        flows["Operating Cash Flow"] - capex, flows["Free Cash Flow"],
        rtol=0.002, atol=1e6,
    ):
        return unavailable("provider_fcf_inconsistent")
    fcf = float(flows["Free Cash Flow"].iloc[-1])
    cap, shares = _number(info.get("marketCap")), _number(info.get("sharesOutstanding"))
    spot = _number(spot_close)
    if not all(x is not None and x > 0 for x in (cap, shares, spot)):
        return unavailable("market_values_unavailable")
    if abs(cap / (shares * spot) - 1) > 0.05:
        return unavailable("market_cap_inconsistent")
    end = _iso(flows.index[-1])
    facts = [
        _fact("rdcf.base_fcf", fcf, currency, {"end": end}, source, as_of),
        _fact("rdcf.market_cap", cap, currency, None, source, as_of),
        _fact("rdcf.terminal_growth", RDCF_TERMINAL_GROWTH, "fraction", None,
              APP_SOURCE, as_of),
        _fact("rdcf.years", RDCF_YEARS, "years", None, APP_SOURCE, as_of),
    ]
    if fcf <= 0:
        # A growth rate on a non-positive base is undefined (#152).
        facts += [
            _fact("rdcf.ramp_years", RDCF_RAMP_YEARS, "years", None, APP_SOURCE, as_of),
            _fact("rdcf.growth_after_ramp", RDCF_GROWTH_AFTER_RAMP, "fraction", None,
                  APP_SOURCE, as_of),
        ]
    for rate in RDCF_RATES:
        key = f"r{round(rate * 100):02d}"
        if fcf > 0:
            name, unit = "implied_growth", "fraction"
            value = implied_growth(fcf, cap, rate, RDCF_TERMINAL_GROWTH, RDCF_YEARS)
        else:
            name, unit = f"implied_fcf_year{RDCF_RAMP_YEARS}", currency
            value = implied_target_fcf(
                fcf, cap, rate, RDCF_TERMINAL_GROWTH, RDCF_RAMP_YEARS,
                RDCF_GROWTH_AFTER_RAMP, RDCF_YEARS,
            )
        facts += [
            _fact(f"rdcf.discount_rate.{key}", rate, "fraction", None, APP_SOURCE, as_of),
            _fact(f"rdcf.{name}.{key}", value, unit, None, APP_SOURCE, as_of,
                  "no_solution_in_search_range"),
        ]
    return facts


def _reconciliation(
    items: Iterable[SourceMismatch | RestatementHint] | None, as_of: str
) -> list[dict]:
    """EDGAR versus yfinance deviations and EDGAR restatements."""
    if items is None:
        return [_fact("recon.mismatch_count", None, "count", None, APP_SOURCE, as_of,
                      "reconciliation_unavailable")]
    items = tuple(items)
    for item in items:
        if not isinstance(item, SourceMismatch | RestatementHint):
            raise TypeError("reconciliation holds SourceMismatch or RestatementHint")
    mismatches = [i for i in items if isinstance(i, SourceMismatch)]
    restatements = [i for i in items if isinstance(i, RestatementHint)]
    tokens = _year_tokens(
        i.period.end for i in items if isinstance(i.period, FlowPeriod)
    )
    both = f"{EDGAR_PROVIDER}+yfinance"
    facts = [
        _fact("recon.tolerance", SOURCE_TOLERANCE, "fraction", None, APP_SOURCE, as_of),
        _fact("recon.mismatch_count", len(mismatches), "count", None, both, as_of),
        _fact("restatement.count", len(restatements), "count", None, EDGAR_PROVIDER,
              as_of),
    ]
    for item in mismatches:
        flow = isinstance(item.period, FlowPeriod)
        token = tokens[item.period.end] if flow else item.period.as_of.isoformat()
        prefix = f"recon.{item.field.value}.{token}"
        period = _flow_period(item.period) if flow else {"date": token}
        unit = _edgar_unit(item.field)
        facts += [
            _fact(f"{prefix}.deviation", item.deviation, "fraction", period, both, as_of),
            _fact(f"{prefix}.edgar", item.edgar_value, unit, period, EDGAR_PROVIDER,
                  as_of),
            _fact(f"{prefix}.yfinance", item.yfinance_value, unit, period, "yfinance",
                  as_of),
        ]
    for item in restatements:
        prefix = f"restatement.{item.field.value}.{tokens[item.period.end]}"
        period = _flow_period(item.period)
        unit = _edgar_unit(item.field)
        facts += [
            _fact(f"{prefix}.old", item.old_value, unit, period, EDGAR_PROVIDER, as_of,
                  reference=item.old_accession),
            _fact(f"{prefix}.new", item.new_value, unit, period, EDGAR_PROVIDER, as_of,
                  reference=item.new_accession),
        ]
    return facts


def _dcf(results: ScenarioValuationSet | None, as_of: str) -> list[dict]:
    """Per scenario the model value, target price and terminal share or the reason."""
    facts = []
    for scenario in Scenario:
        prefix = f"dcf.{scenario.value}"
        calculation = None if results is None else results.get(scenario)
        if calculation is None:
            reason = "valuation_unavailable" if results is None else "scenario_missing"
            facts += [
                _fact(f"{prefix}.{name}", None, None, None, MODEL_VERSION, as_of, reason)
                for name in ("value_per_share", "target_price", "terminal_value_share")
            ]
            continue
        result = calculation.result
        blocking = [issue.code for issue in result.issues if issue.blocking]
        reason = "blocked: " + ", ".join(blocking) if blocking else None
        unit = f"{result.currency}/share"
        at = _iso(result.valuation_at)
        facts += [
            _fact(f"{prefix}.value_per_share", result.value_per_share, unit, None,
                  result.model_version, at, reason,
                  limitations=list(calculation.limitations)),
            _fact(f"{prefix}.target_price", result.target_price, unit, None,
                  result.model_version, at, reason or "no_safety_margin"),
            _fact(f"{prefix}.terminal_value_share", result.terminal_value_share,
                  "fraction", None, result.model_version, at, reason),
        ]
    return facts


def _sec_events(
    events: tuple[FilingEvent, ...] | None, status: str | None, source: str, as_of: str
) -> list[dict]:
    """SEC filings of the last year, newest first, or the coverage reason."""
    facts = [_fact("sec.window_days", FILING_WINDOW_DAYS, "days", None, APP_SOURCE, as_of)]
    if events is None:
        return facts + [_fact("sec.event_count", None, "count", None, source, as_of,
                              status or "not_loaded")]
    facts.append(_fact("sec.event_count", len(events), "count", None, source, as_of))
    for number, event in enumerate(events, start=1):
        facts.append(
            _fact(
                f"sec.event.{number}",
                event.label,
                None,
                {"date": event.filing_date.isoformat()},
                source,
                as_of,
                form=event.form,
                items=list(event.items),
                critical=event.critical,
                url=event.link,
            )
        )
    return facts


def _quality(report_set: FundamentalReportSet | None, as_of: datetime) -> list[dict]:
    """Structural and age issues of the report set at the bundle time."""
    at = as_of.isoformat()
    if report_set is None:
        return [_fact("quality.report_set", None, None, None, APP_SOURCE, at,
                      "report_set_unavailable")]
    return [
        _fact(f"quality.{issue.status.value}.{issue.code}", issue.code, None, None,
              APP_SOURCE, at, blocking=issue.blocking)
        for issue in report_set.issues_at(as_of)
    ]


def dumps(bundle: dict) -> str:
    """:return: canonical JSON text: sorted keys, no NaN, identical for equal input."""
    return json.dumps(
        bundle, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    )


def build_bundle(
    analysis: Mapping,
    report_set: FundamentalReportSet | None,
    reconciliation: Iterable[SourceMismatch | RestatementHint] | None,
    valuation_results: ScenarioValuationSet | None,
    sec_events: tuple[FilingEvent, ...] | None,
    *,
    as_of: datetime,
    company_facts: EdgarFundamentals | None = None,
) -> dict:
    """Build the fact bundle the LLM may see for one listing.

    :param analysis: snapshot of the selected listing (``exploration.data.fetch``
        or the synthetic ``demo_bundle``); only allowlisted keys are read.
    :param report_set: selected fundamentals input, or None if unavailable.
    :param reconciliation: ``SourceMismatch`` and ``RestatementHint`` items, an
        empty iterable if none, or None if no comparison ran.
    :param valuation_results: DCF results per scenario, or None.
    :param sec_events: SEC filing events, or None if not loaded (the reason comes
        from the snapshot errors).
    :param as_of: bundle time, timezone-aware; also the time of the quality gate.
    :param company_facts: normalized SEC company facts of a listing whose identity
        nobody confirmed, so that it has no report set (#340).
    :return: JSON-compatible dictionary with sorted keys, ``schema_version`` 1.
    """
    _aware(as_of, "as_of")
    symbol = analysis["symbol"]
    synthetic = bool(analysis.get("synthetic"))
    source = "synthetic" if synthetic else "yahoo"
    snapshot_at = analysis.get("retrieved_at") or as_of.isoformat()
    errors = analysis.get("errors") or {}
    completed, low = _completed_range(analysis)
    sections = {
        "identity": _identity(analysis, symbol, source, snapshot_at),
        "price": _price(analysis, symbol, completed, low, source, snapshot_at),
        "fundamentals": _fundamentals(
            report_set, company_facts, errors.get("edgar_fundamentals"), as_of.isoformat()
        ),
        "revenue": _revenue(analysis, source, snapshot_at),
        "reconciliation": _reconciliation(reconciliation, as_of.isoformat()),
        "multiples": _multiples(analysis, source, snapshot_at),
        "estimates": _estimates(analysis, source, snapshot_at),
        "reverse_dcf": _reverse_dcf(
            analysis, symbol, completed.current_close, source, snapshot_at
        ),
        "dcf": _dcf(valuation_results, as_of.isoformat()),
        "sec_events": _sec_events(
            sec_events,
            errors.get("sec_events"),
            "synthetic" if synthetic else EDGAR_PROVIDER,
            snapshot_at,
        ),
        "data_quality": _quality(report_set, as_of),
    }
    bundle = {
        "schema_version": SCHEMA_VERSION,
        "as_of": as_of.isoformat(),
        "ticker": symbol,
        "synthetic": synthetic,
        "sections": sections,
    }
    # Round trip: fails early on anything not JSON-serialisable, sorts every key.
    return json.loads(dumps(bundle))


__all__ = ["SCHEMA_VERSION", "build_bundle", "dumps"]
