"""Deterministic value-analysis fact builder for stored and fresh-loaded shares (#520).

Pure domain module with no MCP, Streamlit or network imports. Both stored shares
(loaded read-only from the master database) and finished fresh loads
(``backend.adhoc_facts``) go through :func:`build_value_facts` so both paths
return the exact same answer shape.

Every figure carries ``value`` (exact plain decimal text or text, or ``None``),
``unit``, ``currency``, ``period``, ``source``, ``as_of`` and ``reason`` (German
explanation whenever ``value`` is ``None``). Missing values are never replaced
with zeros, and trading and reporting currencies are never mixed without an
explicitly reported FX conversion.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from statistics import stdev

import pandas as pd

from portfolio_dashboard.analysis_bundle import (
    ESTIMATE_COLUMNS,
    ESTIMATE_PERIODS,
    MULTIPLES,
    PRICE_TARGETS,
    _completed_range,
    _iso,
    _number,
    _year_tokens,
    annual_revenue,
)
from portfolio_dashboard.analysis_session import HARD_BLOCKS
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS
from portfolio_dashboard.edgar import EdgarFundamentals
from portfolio_dashboard.exploration.data import BLOCKED_INDUSTRIES, FX
from portfolio_dashboard.exploration.summary import _reason_text, bundle_history
from portfolio_dashboard.exploration.technical_card import bundle_signals
from portfolio_dashboard.fundamentals import FundamentalReportSet
from portfolio_dashboard.local_source import US_VENUE_HOURS
from portfolio_dashboard.models import _aware
from portfolio_dashboard.portfolio_risk import _MIN_WEEKS, _WEEKS
from portfolio_dashboard.technicals import INSUFFICIENT_HISTORY

VALUE_FACTS_SCHEMA_VERSION = 1
MAX_ANNUAL_YEARS = 5
_MAX_FX_AGE_DAYS = 7

_ADR_NAME_RE = re.compile(r"\b(?:ADR|ADS|GDR)S?\b|\bDEPOSITARY\b", re.IGNORECASE)

_INCOME_NET_INCOME_ROWS = ("Net Income", "Net Income Common Stockholders")
_INCOME_OPERATING_ROWS = ("Operating Income", "EBIT")
_INCOME_GROSS_ROWS = ("Gross Profit",)
_INCOME_SHARES_ROWS = ("Diluted Average Shares", "Basic Average Shares")
_BALANCE_EQUITY_ROWS = (
    "Stockholders Equity",
    "Common Stock Equity",
    "Total Equity Gross Minority Interest",
)
_BALANCE_ASSETS_ROWS = ("Total Assets",)
_BALANCE_DEBT_ROWS = ("Total Debt",)
_CASH_CFO_ROWS = ("Operating Cash Flow",)
_CASH_CAPEX_ROWS = ("Capital Expenditure", "Purchase Of PPE")

_HIST_MULTIPLE_ROWS = {
    "pe": ("Trailing P/E", "PeRatio", "P/E"),
    "pb": ("Price/Book", "Price To Book", "PbRatio", "P/B"),
    "ps": ("Price/Sales", "Price To Sales", "PsRatio", "P/S"),
}

_CURRENCY_MISMATCH_REASON = (
    "Handelswährung ({trading}) und Berichtswährung ({reporting}) weichen ab; "
    "ohne Wechselkurs wird keine Kennzahl gemischt."
)


def _format_decimal(value: Decimal, *, max_decimals: int = 8) -> str:
    """Format a finite ``Decimal`` as exact plain decimal text without scientific notation.

    :param value: Finite ``Decimal`` value.
    :param max_decimals: Maximum fractional digits kept when rounding non-exact quotients.
    :return: Plain decimal string without trailing zeros or ``-0``.
    """
    if value == 0:
        return "0"
    text = f"{value:f}"
    if "." in text:
        integer, frac = text.split(".", 1)
        if len(frac) > max_decimals:
            rounded = value.quantize(Decimal(1).scaleb(-max_decimals))
            if rounded == 0:
                return "0"
            text = f"{rounded:f}"
            integer, frac = text.split(".", 1) if "." in text else (text, "")
        frac = frac.rstrip("0")
        return f"{integer}.{frac}" if frac else integer
    return text


def _to_decimal(value: object) -> Decimal | None:
    """Convert a finite numeric value (excluding booleans) to ``Decimal``."""
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    number = _number(value)
    if number is None:
        return None
    dec = Decimal(str(number))
    return dec if dec.is_finite() else None


def _figure(
    value: object,
    unit: str | None,
    *,
    currency: str | None = None,
    period: dict[str, object] | None = None,
    source: str,
    as_of: str,
    reason: str | None = None,
    fx_conversion: dict[str, object] | None = None,
    external_content: bool = False,
) -> dict[str, object]:
    """Build one value-analysis figure dict with complete provenance.

    :param value: Numeric value, non-empty text string, or ``None``.
    :param unit: Measurement unit (e.g. ``USD``, ``shares``, ``fraction``, ``%``, ``x``).
    :param currency: ISO currency code when monetary, else ``None``.
    :param period: Period descriptor dict or ``None`` for current values.
    :param source: Source identifier (e.g. ``yahoo``, ``synthetic``, ``calculated``).
    :param as_of: ISO date or timezone-aware timestamp string.
    :param reason: German explanation returned whenever ``value`` is ``None``.
    :param fx_conversion: Optional FX conversion record when currencies differed.
    :param external_content: Mark untrusted provider text explicitly.
    :return: JSON-ready figure dictionary.
    """
    formatted: str | None
    if isinstance(value, str):
        stripped = value.strip()
        formatted = stripped if stripped else None
    else:
        dec = _to_decimal(value)
        formatted = _format_decimal(dec) if dec is not None else None
    payload: dict[str, object] = {
        "value": formatted,
        "unit": unit,
        "currency": currency,
        "period": period,
        "source": source,
        "as_of": as_of,
        "reason": None if formatted is not None else (reason or "Wert nicht verfügbar."),
    }
    if fx_conversion is not None:
        payload["fx_conversion"] = fx_conversion
    if external_content:
        payload["external_content"] = True
    return payload


def _gap(
    field: str,
    *,
    period: str | None,
    unit: str | None,
    currency: str | None,
    reason: str,
    can_supplement: bool,
    code: str | None = None,
) -> dict[str, object]:
    """Build one structured gap entry for ``value_facts["gaps"]``."""
    return {
        "field": field,
        "period": period,
        "unit": unit,
        "currency": currency,
        "reason": reason,
        "can_supplement": can_supplement,
        "code": code,
    }


def _block_from_analysis(analysis: Mapping, info: Mapping) -> dict[str, str] | None:
    """Derive a DCF block code and German reason from listing metadata when absent."""
    equity_form = analysis.get("equity_form")
    names = f"{info.get('longName') or ''} {info.get('shortName') or ''}"
    if equity_form == "adr" or _ADR_NAME_RE.search(names):
        code = "listing_adr"
        return {"code": code, "reason": DCF_BLOCKS[code]}
    industry = info.get("industryKey")
    if isinstance(industry, str) and industry:
        if block := BLOCKED_INDUSTRIES.get(industry.split("-")[0]):
            return {"code": block, "reason": DCF_BLOCKS[block]}
    sector = info.get("sectorKey")
    if sector == "financial-services":
        code = "issuer_kind_unknown"
        return {"code": code, "reason": DCF_BLOCKS[code]}
    exchange = analysis.get("exchange")
    if exchange in US_VENUE_HOURS and info.get("country") and info.get("country") != "United States":
        code = "listing_adr_possible"
        return {"code": code, "reason": DCF_BLOCKS[code]}
    return None


def _statement_row(frame: object, candidates: Sequence[str]) -> tuple[pd.Series | None, str | None]:
    """Return the first matching statement row with finite non-null values and its label."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return None, None
    for row_name in candidates:
        if row_name in frame.index:
            series = frame.loc[row_name].copy()
            if isinstance(series, pd.DataFrame):
                series = series.iloc[0]
            series.index = pd.to_datetime(series.index)
            series = series.sort_index()
            if series.dropna().shape[0] > 0:
                return series, row_name
    return None, None


def _statement_dates(frame: object) -> list[date]:
    """Return sorted unique annual period-end dates with at least one finite numeric value."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return []
    dates: set[date] = set()
    for idx, label in enumerate(frame.columns):
        try:
            ts = pd.Timestamp(label)
        except (TypeError, ValueError):
            continue
        if pd.isna(ts):
            continue
        if any(_to_decimal(val) is not None for val in frame.iloc[:, idx]):
            dates.add(ts.date())
    return sorted(dates)


def _value_at(frame: object, candidates: Sequence[str], period_end: date) -> tuple[Decimal | None, str | None]:
    """Extract the numeric value for ``period_end`` from the first matching row."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return None, None
    for row_name in candidates:
        if row_name not in frame.index:
            continue
        row = frame.loc[row_name]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[0]
        for label, raw in row.items():
            try:
                day = pd.Timestamp(label).date()
            except (TypeError, ValueError):
                continue
            if day == period_end:
                dec = _to_decimal(raw)
                if dec is not None:
                    return dec, row_name
    return None, None


def _usd_rate(
    analysis: Mapping,
    currency: str,
    on_date: date | None,
) -> tuple[Decimal | None, date | None, str | None]:
    """Return ``USD per 1 unit of currency`` from stored FX prices without network access."""
    if currency == "USD":
        return Decimal(1), on_date, "USD"
    entry = FX.get(currency)
    if entry is None:
        return None, None, None
    pair, quoted_per_usd = entry
    frame = (analysis.get("prices") or {}).get(pair)
    if not isinstance(frame, pd.DataFrame) or "Close" not in frame:
        return None, None, None
    closes = frame["Close"].dropna()
    if closes.empty:
        return None, None, None
    closes = closes.copy()
    closes.index = pd.to_datetime(closes.index).tz_localize(None).normalize()
    closes = closes.sort_index()
    if on_date is not None:
        closes = closes.loc[closes.index <= pd.Timestamp(on_date)]
    if closes.empty:
        return None, None, None
    rate = _to_decimal(closes.iloc[-1])
    if rate is None or rate <= 0:
        return None, None, None
    rate_date = closes.index[-1].date()
    if on_date is not None and rate_date < on_date - timedelta(days=_MAX_FX_AGE_DAYS):
        return None, None, None
    usd_per_unit = (Decimal(1) / rate) if quoted_per_usd else rate
    return usd_per_unit, rate_date, pair


def _fx_conversion(
    analysis: Mapping,
    from_currency: str | None,
    to_currency: str | None,
    *,
    on_date: date | None,
    source: str,
) -> tuple[Decimal | None, dict[str, object] | None]:
    """Compute FX factor converting ``from_currency`` amounts into ``to_currency``."""
    if not from_currency or not to_currency:
        return None, None
    if from_currency == to_currency:
        return Decimal(1), None
    from_usd, from_date, from_pair = _usd_rate(analysis, from_currency, on_date)
    to_usd, to_date, to_pair = _usd_rate(analysis, to_currency, on_date)
    if from_usd is None or to_usd is None or to_usd <= 0:
        return None, None
    rate = from_usd / to_usd
    pairs = [pair for pair in (from_pair, to_pair) if pair and pair != "USD"]
    dates = [day for day in (from_date, to_date) if day is not None]
    eff_date = min(dates).isoformat() if dates else None
    return rate, {
        "from": from_currency,
        "to": to_currency,
        "rate": _format_decimal(rate, max_decimals=6),
        "pair": "/".join(pairs),
        "as_of": eff_date,
        "source": source,
    }


def _currency_reason(trading: str | None, reporting: str | None) -> str:
    """Return a German reason explaining missing or unconvertible currencies."""
    if not trading and not reporting:
        return "Handels- und Berichtswährung fehlen."
    if not trading:
        return "Handelswährung fehlt."
    if not reporting:
        return "Berichtswährung fehlt."
    return _CURRENCY_MISMATCH_REASON.format(trading=trading, reporting=reporting)


def _annual_volatility(
    analysis: Mapping,
    source: str,
    fallback_as_of: str,
    *,
    last_completed_day: date | None = None,
) -> dict[str, object]:
    """Compute annualized sample volatility of weekly returns matching ``portfolio_risk``."""
    history, _calendar, observed_at, reason = bundle_history(analysis)
    if history is None:
        return _figure(
            None, "%", source=source, as_of=fallback_as_of, reason=_reason_text(reason)
        )
    # Exclude any in-progress session bar so volatility only uses completed closes.
    completed = [
        (point.session_date, float(point.close))
        for point in history.points
        if point.close is not None
        and point.close > 0
        and (last_completed_day is None or point.session_date <= last_completed_day)
    ]
    if not completed:
        return _figure(
            None, "%", source=source, as_of=observed_at.isoformat(),
            reason="Keine gültigen Schlusskurse für die Volatilität verfügbar.",
        )
    series = pd.Series(
        [val for _, val in completed],
        index=pd.to_datetime([day for day, _ in completed]),
    ).sort_index()
    weekly = series.resample("W-FRI").last().dropna().tail(_WEEKS + 1)
    if len(weekly) < _MIN_WEEKS + 1:
        return _figure(
            None, "%", source=source, as_of=observed_at.isoformat(),
            reason=f"Zu kurze Kurshistorie für die Volatilität (mindestens {_MIN_WEEKS} Wochen erforderlich).",
        )
    returns = [
        Decimal(str(cur / prev - 1))
        for prev, cur in zip(weekly.iloc[:-1].tolist(), weekly.iloc[1:].tolist(), strict=True)
        if prev > 0 and math.isfinite(cur / prev - 1)
    ]
    if len(returns) < _MIN_WEEKS:
        return _figure(
            None, "%", source=source, as_of=observed_at.isoformat(),
            reason=f"Zu kurze Kurshistorie für die Volatilität (mindestens {_MIN_WEEKS} Wochen erforderlich).",
        )
    vol_pct = stdev(returns) * Decimal(_WEEKS).sqrt() * Decimal(100)
    period = {"start": weekly.index[0].date().isoformat(), "end": weekly.index[-1].date().isoformat()}
    return _figure(
        vol_pct.quantize(Decimal("0.01")),
        "%",
        period=period,
        source="calculated",
        as_of=weekly.index[-1].date().isoformat(),
    )


def _technicals(
    analysis: Mapping,
    source: str,
    as_of: str,
    *,
    last_completed_day: date | None = None,
) -> dict[str, object]:
    """Build trend, moving averages, RSI, 52-week high distance and volatility figures."""
    unavailable = _figure(
        None, None, source=source, as_of=as_of,
        reason="Kursdaten reichen nicht für technische Kennzahlen.",
    )
    vol_fig = _annual_volatility(analysis, source, as_of, last_completed_day=last_completed_day)
    try:
        signals = bundle_signals(analysis)
    except (KeyError, TypeError, ValueError):
        return {
            "trend": unavailable,
            "trend_rule": None,
            "sma20": {**unavailable, "unit": None},
            "sma50": {**unavailable, "unit": None},
            "sma200": {**unavailable, "unit": None},
            "rsi_14": {**unavailable, "unit": "Punkte"},
            "sma200_status": unavailable,
            "momentum_12_1": {**unavailable, "unit": "%"},
            "distance_to_52w_high": {**unavailable, "unit": "%"},
            "volatility_annualized": vol_fig,
        }
    currency = signals.currency
    short_reason = _reason_text(signals.trend_reason or INSUFFICIENT_HISTORY)
    high = signals.resolved_high_52w
    high_date = high.as_of_date.isoformat() if high.as_of_date is not None else as_of
    high_period = (
        {"start": high.window_start.isoformat(), "end": high.as_of_date.isoformat()}
        if high.window_start is not None and high.as_of_date is not None
        else ({"date": high.as_of_date.isoformat()} if high.as_of_date is not None else None)
    )
    daily_sma = signals.daily_sma200
    momentum = signals.momentum_12_1
    return {
        "trend": _figure(
            signals.trend.value if signals.trend is not None else None,
            None,
            source="calculated",
            as_of=high_date,
            reason=_reason_text(signals.trend_reason),
        ),
        "trend_rule": signals.trend_rule if signals.trend is not None else None,
        "sma20": _figure(
            signals.sma20, currency, currency=currency, source="calculated",
            as_of=high_date, reason=short_reason,
        ),
        "sma50": _figure(
            signals.sma50, currency, currency=currency, source="calculated",
            as_of=high_date, reason=short_reason,
        ),
        "sma200": _figure(
            signals.sma200, currency, currency=currency, source="calculated",
            as_of=high_date, reason=short_reason,
        ),
        "rsi_14": _figure(
            signals.rsi, "Punkte", source="calculated",
            as_of=high_date, reason=_reason_text(signals.rsi_reason),
        ),
        "sma200_status": _figure(
            daily_sma.status.value if daily_sma.status is not None else None,
            None,
            period={"date": high_date} if high.as_of_date is not None else None,
            source="calculated",
            as_of=high_date,
            reason=_reason_text(daily_sma.reason),
        ),
        "momentum_12_1": _figure(
            momentum.percent,
            "%",
            period={"date": high_date} if high.as_of_date is not None else None,
            source="calculated",
            as_of=high_date,
            reason=_reason_text(momentum.reason),
        ),
        "distance_to_52w_high": _figure(
            high.percent,
            "%",
            period=high_period,
            source="calculated",
            as_of=high_date,
            reason=_reason_text(high.reason),
        ),
        "volatility_annualized": vol_fig,
    }


def _estimates(
    analysis: Mapping,
    trading_currency: str | None,
    reporting_currency: str | None,
    source: str,
    as_of: str,
) -> dict[str, object]:
    """Serialize analyst EPS/revenue estimates and price targets with explicit currencies."""
    result: dict[str, object] = {}
    for name, key, unit, currency in (
        ("eps", "estimates", f"{reporting_currency}/share" if reporting_currency else None, reporting_currency),
        ("revenue", "revenue_estimates", reporting_currency, reporting_currency),
    ):
        frame = analysis.get(key)
        section: dict[str, object] = {}
        for row, label in ESTIMATE_PERIODS.items():
            cols: dict[str, object] = {}
            for col in ESTIMATE_COLUMNS:
                val = (
                    frame.at[row, col]
                    if isinstance(frame, pd.DataFrame) and row in frame.index and col in frame.columns
                    else None
                )
                is_count = col == "numberOfAnalysts"
                cols[col] = _figure(
                    val if (is_count or currency) else None,
                    "count" if is_count else unit,
                    currency=None if is_count else currency,
                    period={"label": row},
                    source=source,
                    as_of=as_of,
                    reason=(
                        "Berichtswährung unbekannt."
                        if not is_count and not currency
                        else "Keine Schätzung im Datenbestand."
                    ),
                )
            section[label] = cols
        result[name] = section

    targets = analysis.get("targets")
    price_targets: dict[str, object] = {}
    for key in PRICE_TARGETS:
        raw = targets.get(key) if isinstance(targets, Mapping) and trading_currency else None
        price_targets[key] = _figure(
            raw,
            trading_currency,
            currency=trading_currency,
            source=source,
            as_of=as_of,
            reason="Handelswährung unbekannt." if not trading_currency else "Kein Kursziel verfügbar.",
        )
    result["price_target"] = price_targets
    return result


def _ratio_figure(
    numerator: Decimal | None,
    denominator: Decimal | None,
    *,
    unit: str,
    period: dict[str, object] | None,
    source: str,
    as_of: str,
    missing_reason: str,
    non_positive_reason: str,
    fx_conversion: dict[str, object] | None = None,
) -> dict[str, object]:
    """Compute a safe ratio figure returning ``None`` with a German reason when undefined."""
    if numerator is None or denominator is None:
        return _figure(None, unit, period=period, source=source, as_of=as_of, reason=missing_reason)
    if denominator <= 0:
        return _figure(
            None, unit, period=period, source=source, as_of=as_of, reason=non_positive_reason
        )
    return _figure(
        numerator / denominator,
        unit,
        period=period,
        source=source,
        as_of=as_of,
        fx_conversion=fx_conversion,
    )


def _historical_multiples(
    analysis: Mapping,
    trading_currency: str | None,
    reporting_currency: str | None,
    source: str,
    as_of: str,
) -> dict[str, list[dict[str, object]]]:
    """Return stored historical P/E, P/B and P/S multiples without silent currency mixing."""
    valuation = analysis.get("valuation")
    out: dict[str, list[dict[str, object]]] = {"pe": [], "pb": [], "ps": []}
    if not isinstance(valuation, pd.DataFrame) or valuation.empty:
        return out
    currencies_match = bool(trading_currency and reporting_currency and trading_currency == reporting_currency)
    for key, row_candidates in _HIST_MULTIPLE_ROWS.items():
        row_name = next((name for name in row_candidates if name in valuation.index), None)
        if row_name is None:
            continue
        series = valuation.loc[row_name]
        if isinstance(series, pd.DataFrame):
            series = series.iloc[0]
        series = series.drop(labels="Current", errors="ignore")
        for label, raw in series.items():
            try:
                day = pd.Timestamp(label).date()
            except (TypeError, ValueError):
                continue
            period = {"date": day.isoformat()}
            if currencies_match:
                out[key].append(
                    _figure(
                        raw, "x", period=period, source=source, as_of=day.isoformat(),
                        reason="Historisches Multiplikatorfeld fehlt.",
                    )
                )
            else:
                _, fx_info = _fx_conversion(
                    analysis, trading_currency, reporting_currency, on_date=day, source=source
                )
                out[key].append(
                    _figure(
                        None, "x", period=period, source=source, as_of=day.isoformat(),
                        reason=_currency_reason(trading_currency, reporting_currency),
                        fx_conversion=fx_info,
                    )
                )
        out[key].sort(key=lambda item: (item["period"] or {}).get("date", ""))
    return out


def _staleness_gap(
    field: str,
    latest_date: date | None,
    reference_end: date,
    *,
    unit: str | None,
    currency: str | None,
    can_supplement: bool,
    label: str,
) -> dict[str, object] | None:
    """Return a staleness gap when ``latest_date`` is older than ``reference_end``."""
    if latest_date is None or latest_date >= reference_end:
        return None
    return _gap(
        field,
        period=latest_date.isoformat(),
        unit=unit,
        currency=currency,
        reason=f"{label} (Stand {latest_date.isoformat()}) ist älter als der letzte Jahresabschluss ({reference_end.isoformat()}).",
        can_supplement=can_supplement,
        code="stale",
    )


def build_value_facts(
    analysis: Mapping,
    *,
    as_of: datetime,
    source_kind: str = "stored",
    isin: str | None = None,
    valuation_block: Mapping[str, str] | None = None,
    report_set: FundamentalReportSet | None = None,
    company_facts: EdgarFundamentals | None = None,
) -> dict[str, object]:
    """Build the unified value-analysis facts payload for a stored or fresh-loaded share.

    :param analysis: Analysis bundle dict (from ``bundle_from_store``, ``demo_bundle`` or ``data.fetch``).
    :param as_of: Timezone-aware evaluation timestamp.
    :param source_kind: ``"stored"`` or ``"fresh_load"``.
    :param isin: Optional ISIN from registry/snapshot when known.
    :param valuation_block: Optional ``{"code", "reason"}`` from ``adhoc_facts``.
    :param report_set: Optional verified fundamental report set (reserved for completeness).
    :param company_facts: Optional SEC company facts (reserved for provenance checks).
    :return: JSON-serialisable dictionary with identical shape for stored and fresh-loaded shares.
    """
    del report_set, company_facts  # Reserved for later revisions without changing the signature.
    _aware(as_of, "as_of")
    as_of_iso = as_of.astimezone(UTC).isoformat()
    symbol = analysis["symbol"]
    synthetic = bool(analysis.get("synthetic"))
    source = "synthetic" if synthetic else "yahoo"
    snapshot_at = analysis.get("retrieved_at") or as_of_iso
    info = analysis.get("info") or {}

    trading_currency = (analysis.get("currencies") or {}).get(symbol) or info.get("currency")
    reporting_currency = info.get("financialCurrency")
    if isinstance(trading_currency, str):
        trading_currency = trading_currency.strip().upper() or None
    if isinstance(reporting_currency, str):
        reporting_currency = reporting_currency.strip().upper() or None
    currencies_match = bool(
        trading_currency and reporting_currency and trading_currency == reporting_currency
    )

    completed, low_52w = _completed_range(analysis)
    close_date = completed.as_of_date
    fx_factor, fx_info = _fx_conversion(
        analysis, trading_currency, reporting_currency, on_date=close_date, source=source
    )

    # Determine DCF block status (hard block => can_supplement is False everywhere).
    block_dict = dict(valuation_block) if valuation_block is not None else _block_from_analysis(analysis, info)
    block_code = block_dict.get("code") if block_dict else None
    block_reason = block_dict.get("reason") if block_dict else None
    hard_blocked = block_code in HARD_BLOCKS
    can_supplement_missing = not hard_blocked

    gaps: list[dict[str, object]] = []
    if hard_blocked:
        gaps.append(
            _gap(
                "equity_form" if block_code == "listing_adr" else "issuer_kind",
                period=None,
                unit=None,
                currency=None,
                reason=block_reason or DCF_BLOCKS.get(block_code or "", "DCF nicht anwendbar."),
                can_supplement=False,
                code=block_code,
            )
        )

    listing = {
        "symbol": _figure(symbol, None, source=source, as_of=snapshot_at),
        "name": _figure(
            info.get("longName") or info.get("shortName") or analysis.get("name"),
            None, source=source, as_of=snapshot_at,
            reason="Name fehlt in den Anbieterdaten.", external_content=True,
        ),
        "exchange": _figure(
            analysis.get("exchange"), None, source=source, as_of=snapshot_at,
            reason="Börsenplatz unbekannt.",
        ),
        "isin": _figure(isin, None, source="app", as_of=snapshot_at, reason="ISIN unbekannt."),
        "equity_form": _figure(
            analysis.get("equity_form"), None, source=source, as_of=snapshot_at,
            reason="Aktienform nicht bestätigt.",
        ),
        "trading_currency": _figure(
            trading_currency, None, source=source, as_of=snapshot_at,
            reason="Handelswährung unbekannt.",
        ),
        "reporting_currency": _figure(
            reporting_currency, None, source=source, as_of=snapshot_at,
            reason="Berichtswährung unbekannt.",
        ),
    }

    close_period = {"date": _iso(close_date)} if close_date is not None else None
    range_period = (
        {"start": _iso(completed.window_start), "end": _iso(close_date)}
        if completed.window_start is not None and close_date is not None
        else None
    )
    market_cap_dec = _to_decimal(info.get("marketCap")) if trading_currency else None
    shares_out_dec = _to_decimal(info.get("sharesOutstanding"))
    last_close_dec = completed.current_close

    price = {
        "last_close": _figure(
            last_close_dec, trading_currency, currency=trading_currency,
            period=close_period, source=source, as_of=snapshot_at,
            reason=_reason_text(completed.reason),
        ),
        "market_cap": _figure(
            market_cap_dec, trading_currency, currency=trading_currency,
            source=source, as_of=snapshot_at,
            reason="Handelswährung fehlt." if not trading_currency else "Marktkapitalisierung fehlt.",
        ),
        "high_52w": _figure(
            completed.high_price, trading_currency, currency=trading_currency,
            period=range_period, source=source, as_of=snapshot_at,
            reason=_reason_text(completed.reason),
        ),
        "low_52w": _figure(
            low_52w, trading_currency, currency=trading_currency,
            period=range_period, source=source, as_of=snapshot_at,
            reason=_reason_text(completed.reason),
        ),
        "shares_outstanding": _figure(
            shares_out_dec, "shares", source=source, as_of=snapshot_at,
            reason="Aktuelle Aktienzahl fehlt.",
        ),
    }

    if trading_currency is None:
        gaps.append(
            _gap(
                "trading_currency", period=None, unit=None, currency=None,
                reason="Handelswährung fehlt.", can_supplement=can_supplement_missing, code="missing",
            )
        )
    if reporting_currency is None:
        gaps.append(
            _gap(
                "reporting_currency", period=None, unit=None, currency=None,
                reason="Berichtswährung fehlt.", can_supplement=can_supplement_missing, code="missing",
            )
        )

    # Annual statements (up to 5 newest fiscal years, sorted oldest -> newest).
    income = analysis.get("income")
    balance = analysis.get("balance")
    cash = analysis.get("cash")
    income_dates = _statement_dates(income)
    balance_dates = _statement_dates(balance)
    cash_dates = _statement_dates(cash)
    all_dates = sorted(set(income_dates) | set(balance_dates) | set(cash_dates))
    selected_dates = all_dates[-MAX_ANNUAL_YEARS:]
    tokens = _year_tokens(selected_dates)
    last_annual_end = all_dates[-1] if all_dates else None

    if last_annual_end is None:
        gaps.append(
            _gap(
                "annual_statements", period=None, unit=reporting_currency,
                currency=reporting_currency,
                reason="Keine Jahresabschlüsse im Datenbestand vorhanden.",
                can_supplement=can_supplement_missing, code="missing",
            )
        )
    else:
        for field_key, dates_list, label in (
            ("income_statement", income_dates, "Gewinn- und Verlustrechnung"),
            ("balance_sheet", balance_dates, "Bilanz"),
            ("cash_flow_statement", cash_dates, "Kapitalflussrechnung"),
        ):
            latest_stmt = dates_list[-1] if dates_list else None
            if latest_stmt is None:
                gaps.append(
                    _gap(
                        field_key, period=tokens.get(last_annual_end, f"FY{last_annual_end.year}"),
                        unit=reporting_currency, currency=reporting_currency,
                        reason=f"{label} fehlt.", can_supplement=can_supplement_missing, code="missing",
                    )
                )
            elif stale := _staleness_gap(
                field_key, latest_stmt, last_annual_end,
                unit=reporting_currency, currency=reporting_currency,
                can_supplement=can_supplement_missing, label=label,
            ):
                gaps.append(stale)

    # Check if current share count date is older than last annual report when known.
    if last_annual_end is not None and shares_out_dec is None:
        gaps.append(
            _gap(
                "outstanding_shares", period=last_annual_end.isoformat(),
                unit="shares", currency=None,
                reason="Aktuelle Aktienzahl fehlt.",
                can_supplement=can_supplement_missing, code="missing",
            )
        )

    rev_list: list[dict[str, object]] = []
    ni_list: list[dict[str, object]] = []
    oi_list: list[dict[str, object]] = []
    eq_list: list[dict[str, object]] = []
    assets_list: list[dict[str, object]] = []
    debt_list: list[dict[str, object]] = []
    cfo_list: list[dict[str, object]] = []
    capex_list: list[dict[str, object]] = []
    fcf_list: list[dict[str, object]] = []
    shares_list: list[dict[str, object]] = []

    revenue_series = annual_revenue(income)
    revenue_frame = None if revenue_series is None else revenue_series.to_frame("Total Revenue").T

    gross_margin_list: list[dict[str, object]] = []
    op_margin_list: list[dict[str, object]] = []
    net_margin_list: list[dict[str, object]] = []
    fcf_margin_list: list[dict[str, object]] = []
    eq_ratio_list: list[dict[str, object]] = []
    roe_list: list[dict[str, object]] = []

    latest_rev: Decimal | None = None
    latest_ni: Decimal | None = None
    latest_eq: Decimal | None = None

    for end in selected_dates:
        label = tokens[end]
        period = {"label": label, "end": end.isoformat()}
        rev, _ = _value_at(revenue_frame, ("Total Revenue",), end)
        ni, _ = _value_at(income, _INCOME_NET_INCOME_ROWS, end)
        oi, _ = _value_at(income, _INCOME_OPERATING_ROWS, end)
        gp, _ = _value_at(income, _INCOME_GROSS_ROWS, end)
        sh, _ = _value_at(income, _INCOME_SHARES_ROWS, end)
        eq, _ = _value_at(balance, _BALANCE_EQUITY_ROWS, end)
        assets, _ = _value_at(balance, _BALANCE_ASSETS_ROWS, end)
        debt, _ = _value_at(balance, _BALANCE_DEBT_ROWS, end)
        cfo, _ = _value_at(cash, _CASH_CFO_ROWS, end)
        capex, _ = _value_at(cash, _CASH_CAPEX_ROWS, end)

        # AC1: FCF strictly requires both CFO and CapEx; never fall back silently if CapEx is missing.
        fcf: Decimal | None = None
        fcf_reason: str | None = None
        if cfo is None and capex is None:
            fcf_reason = "Operativer Cashflow und Investitionen (Capex) fehlen; Free Cash Flow nicht berechenbar."
        elif capex is None:
            fcf_reason = "Investitionen (Capex) fehlen; Free Cash Flow nicht berechenbar."
        elif cfo is None:
            fcf_reason = "Operativer Cashflow fehlt; Free Cash Flow nicht berechenbar."
        else:
            fcf = cfo - abs(capex)

        rev_list.append(
            _figure(
                rev, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Umsatz fehlt für {label}.",
            )
        )
        ni_list.append(
            _figure(
                ni, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Nettoergebnis fehlt für {label}.",
            )
        )
        oi_list.append(
            _figure(
                oi, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Operatives Ergebnis (EBIT) fehlt für {label}.",
            )
        )
        eq_list.append(
            _figure(
                eq, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Eigenkapital fehlt für {label}.",
            )
        )
        assets_list.append(
            _figure(
                assets, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Bilanzsumme fehlt für {label}.",
            )
        )
        debt_list.append(
            _figure(
                debt, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Finanzschulden fehlen für {label}.",
            )
        )
        cfo_list.append(
            _figure(
                cfo, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Operativer Cashflow fehlt für {label}.",
            )
        )
        capex_list.append(
            _figure(
                capex, reporting_currency, currency=reporting_currency, period=period,
                source=source, as_of=snapshot_at, reason=f"Investitionen (Capex) fehlen für {label}.",
            )
        )
        fcf_list.append(
            _figure(
                fcf, reporting_currency, currency=reporting_currency, period=period,
                source="calculated", as_of=snapshot_at, reason=fcf_reason,
            )
        )
        shares_list.append(
            _figure(
                sh, "shares", period=period, source=source, as_of=snapshot_at,
                reason=f"Aktienzahl fehlt für {label}.",
            )
        )

        # Derived margins and balance ratios share reporting_currency (never mix trading currency).
        gross_margin_list.append(
            _ratio_figure(
                gp, rev, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=f"Bruttoergebnis oder Umsatz fehlt für {label}.",
                non_positive_reason=f"Bruttomarge nicht definiert (Umsatz <= 0) für {label}.",
            )
        )
        op_margin_list.append(
            _ratio_figure(
                oi, rev, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=f"EBIT oder Umsatz fehlt für {label}.",
                non_positive_reason=f"Operative Marge nicht definiert (Umsatz <= 0) für {label}.",
            )
        )
        net_margin_list.append(
            _ratio_figure(
                ni, rev, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=f"Nettoergebnis oder Umsatz fehlt für {label}.",
                non_positive_reason=f"Nettomarge nicht definiert (Umsatz <= 0) für {label}.",
            )
        )
        fcf_margin_list.append(
            _ratio_figure(
                fcf, rev, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=fcf_reason or f"Umsatz fehlt für {label}.",
                non_positive_reason=f"FCF-Marge nicht definiert (Umsatz <= 0) für {label}.",
            )
        )
        eq_ratio_list.append(
            _ratio_figure(
                eq, assets, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=f"Eigenkapital oder Bilanzsumme fehlt für {label}.",
                non_positive_reason=f"Eigenkapitalquote nicht definiert (Bilanzsumme <= 0) für {label}.",
            )
        )
        roe_list.append(
            _ratio_figure(
                ni, eq, unit="fraction", period=period, source="calculated", as_of=snapshot_at,
                missing_reason=f"Nettoergebnis oder Eigenkapital fehlt für {label}.",
                non_positive_reason=f"Eigenkapitalrendite nicht definiert (Eigenkapital <= 0) für {label}.",
            )
        )

        # Record structured missing-value gaps for each fiscal year.
        for field_name, val, unit, currency, missing_msg in (
            ("revenue", rev, reporting_currency, reporting_currency, f"Umsatz fehlt für {label}."),
            ("net_income", ni, reporting_currency, reporting_currency, f"Nettoergebnis fehlt für {label}."),
            ("ebit", oi, reporting_currency, reporting_currency, f"Operatives Ergebnis (EBIT) fehlt für {label}."),
            ("equity", eq, reporting_currency, reporting_currency, f"Eigenkapital fehlt für {label}."),
            ("total_assets", assets, reporting_currency, reporting_currency, f"Bilanzsumme fehlt für {label}."),
            ("financial_debt", debt, reporting_currency, reporting_currency, f"Finanzschulden fehlen für {label}."),
            ("operating_cash_flow", cfo, reporting_currency, reporting_currency, f"Operativer Cashflow fehlt für {label}."),
            ("capex", capex, reporting_currency, reporting_currency, f"Investitionen (Capex) fehlen für {label}."),
            ("weighted_eps_shares", sh, "shares", None, f"Durchschnittliche Aktienzahl fehlt für {label}."),
        ):
            if val is None:
                gaps.append(
                    _gap(
                        field_name, period=label, unit=unit, currency=currency,
                        reason=missing_msg, can_supplement=can_supplement_missing, code="missing",
                    )
                )

        if end == last_annual_end:
            latest_rev, latest_ni, latest_eq = rev, ni, eq

    # Current multiples computed from own figures with explicit FX conversion when needed (AC2).
    market_cap_reporting: Decimal | None = None
    market_cap_reason: str | None = None
    if not trading_currency or not reporting_currency:
        market_cap_reason = _currency_reason(trading_currency, reporting_currency)
    elif market_cap_dec is None:
        market_cap_reason = "Marktkapitalisierung fehlt."
    elif currencies_match:
        market_cap_reporting = market_cap_dec
    elif fx_factor is not None:
        market_cap_reporting = market_cap_dec * fx_factor
    else:
        market_cap_reason = _currency_reason(trading_currency, reporting_currency)

    last_close_reporting: Decimal | None = None
    last_close_reason: str | None = None
    if not trading_currency or not reporting_currency:
        last_close_reason = _currency_reason(trading_currency, reporting_currency)
    elif last_close_dec is None:
        last_close_reason = _reason_text(completed.reason)
    elif currencies_match:
        last_close_reporting = last_close_dec
    elif fx_factor is not None:
        last_close_reporting = last_close_dec * fx_factor
    else:
        last_close_reason = _currency_reason(trading_currency, reporting_currency)

    estimates = _estimates(analysis, trading_currency, reporting_currency, source, snapshot_at)
    fwd_eps_raw = (
        estimates["eps"]["current_year"]["avg"]["value"]  # type: ignore[index]
    )
    fwd_eps = Decimal(fwd_eps_raw) if isinstance(fwd_eps_raw, str) else None

    current_multiples = {
        "pe_trailing": _ratio_figure(
            market_cap_reporting, latest_ni, unit="x", period=None, source="calculated",
            as_of=snapshot_at,
            missing_reason=market_cap_reason or "Letztes Nettoergebnis fehlt.",
            non_positive_reason="KGV nicht definiert (Nettoergebnis <= 0).",
            fx_conversion=fx_info if not currencies_match else None,
        ),
        "pe_forward": _ratio_figure(
            last_close_reporting, fwd_eps, unit="x", period={"label": "0y"}, source="calculated",
            as_of=snapshot_at,
            missing_reason=last_close_reason or "EPS-Schätzung (0y) fehlt.",
            non_positive_reason="Forward-KGV nicht definiert (EPS-Schätzung <= 0).",
            fx_conversion=fx_info if not currencies_match else None,
        ),
        "pb": _ratio_figure(
            market_cap_reporting, latest_eq, unit="x", period=None, source="calculated",
            as_of=snapshot_at,
            missing_reason=market_cap_reason or "Letztes Eigenkapital fehlt.",
            non_positive_reason="KBV nicht definiert (Eigenkapital <= 0).",
            fx_conversion=fx_info if not currencies_match else None,
        ),
        "ps": _ratio_figure(
            market_cap_reporting, latest_rev, unit="x", period=None, source="calculated",
            as_of=snapshot_at,
            missing_reason=market_cap_reason or "Letzter Umsatz fehlt.",
            non_positive_reason="KUV nicht definiert (Umsatz <= 0).",
            fx_conversion=fx_info if not currencies_match else None,
        ),
    }

    provider_current: dict[str, object] = {}
    for name, info_key in MULTIPLES.items():
        if currencies_match:
            provider_current[name] = _figure(
                info.get(info_key), "x", source=source, as_of=snapshot_at,
                reason="Multiplikator fehlt in den Anbieterdaten.",
            )
        else:
            provider_current[name] = _figure(
                None, "x", source=source, as_of=snapshot_at,
                reason=_currency_reason(trading_currency, reporting_currency),
                fx_conversion=fx_info,
            )

    return {
        "schema_version": VALUE_FACTS_SCHEMA_VERSION,
        "source_kind": source_kind,
        "as_of": as_of_iso,
        "synthetic": synthetic,
        "listing": listing,
        "currencies": {
            "trading": trading_currency,
            "reporting": reporting_currency,
            "match": currencies_match,
            "fx_conversion": fx_info if not currencies_match else None,
        },
        "price": price,
        "financials": {
            "years": [tokens[end] for end in selected_dates],
            "revenue": rev_list,
            "net_income": ni_list,
            "operating_income": oi_list,
            "equity": eq_list,
            "total_assets": assets_list,
            "debt": debt_list,
            "operating_cash_flow": cfo_list,
            "capex": capex_list,
            "free_cash_flow": fcf_list,
            "shares": shares_list,
        },
        "derived": {
            "margins": {
                "gross_margin": gross_margin_list,
                "operating_margin": op_margin_list,
                "net_margin": net_margin_list,
                "fcf_margin": fcf_margin_list,
            },
            "equity_ratio": eq_ratio_list,
            "return_on_equity": roe_list,
        },
        "multiples": {
            "current": current_multiples,
            "provider_current": provider_current,
            "historical": _historical_multiples(
                analysis, trading_currency, reporting_currency, source, snapshot_at
            ),
        },
        "estimates": estimates,
        "technicals": _technicals(analysis, source, snapshot_at, last_completed_day=close_date),
        "valuation_block": {
            "blocked": hard_blocked,
            "code": block_code,
            "reason": block_reason,
        },
        "gaps": gaps,
    }


__all__ = ["VALUE_FACTS_SCHEMA_VERSION", "build_value_facts"]
