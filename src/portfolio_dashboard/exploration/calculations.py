"""Financial calculations with explicit periods, missingness and assumptions."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from portfolio_dashboard.technicals import (
    SMA_LONG,
    SMA_MEDIUM,
    SMA_SHORT,
    ZONE_TOLERANCE,
    CrossSignal,
    ResistanceZone,
    SupportZone,
)


def drawdown(series):
    """Return drawdown from the full supplied history, in percentage points.

    :param series: observed prices
    :return: drawdowns
    """
    return (series / series.cummax() - 1) * 100


def monthly_returns(prices, asof):
    """Use only completed calendar months and never forward-fill missing prices.

    :param prices: native-calendar prices
    :param asof: snapshot date
    :return: last twelve completed monthly returns in percentage points
    """
    cutoff = pd.Timestamp(asof).tz_localize(None).to_period("M").start_time
    monthly = prices.resample("ME").last()
    return (
        monthly.loc[monthly.index < cutoff].pct_change(fill_method=None).tail(12) * 100
    )


def trailing_four(frame):
    """Sum exactly four consecutive quarters, never bridge missing periods.

    :param frame: chronological quarterly statement
    :return: trailing-twelve-month amounts
    """
    frame = frame.sort_index()
    complete = (
        frame.index.to_series().diff().dt.days.between(60, 120).rolling(3).sum().eq(3)
    )
    return frame.rolling(4, min_periods=4).sum().where(complete, axis=0)


def dividend_yield(dividends, close):
    """Calculate actual ex-dividends over the prior calendar year / price.

    :param dividends: full ex-dividend history
    :param close: split-consistent USD closes
    :return: trailing yield in percent
    """
    cumulative = dividends.groupby(level=0).sum().sort_index().cumsum()
    end = cumulative.reindex(close.index, method="ffill").fillna(0)
    start = cumulative.reindex(
        close.index - pd.DateOffset(years=1), method="ffill"
    ).fillna(0)
    start.index = close.index
    return (end - start) / close * 100


def roic(income, invested):
    """Calculate NOPAT / mean opening and closing invested capital.

    Uses reported annual effective tax; unusual tax rates remain missing.
    Yahoo invested capital includes goodwill; no excess-cash/R&D restatement.

    :param income: operating income, tax provision and pretax income
    :param invested: invested-capital series with a prior-year observation
    :return: percent ROIC
    """
    tax = income["Tax Provision"] / income["Pretax Income"]
    tax = tax.where(tax.between(0, 1) & income["Pretax Income"].gt(0))
    invested = invested.sort_index()
    consecutive = invested.index.to_series().diff().dt.days.between(330, 400)
    capital = (invested + invested.shift()) / 2
    capital = capital.where(consecutive & capital.gt(0))
    return income["Operating Income"] * (1 - tax) / capital.reindex(income.index) * 100


def valid_calls(calls, spot, now):
    """Reject stale trades, invalid quotes, wide spreads and unusable IV.

    Last trade is only a freshness proxy, not an exchange quote timestamp.

    :param calls: Yahoo call chain
    :param spot: underlying USD close
    :param now: timezone-aware retrieval time
    :return: filtered chain, sorted by strike
    """
    midpoint = (calls["bid"] + calls["ask"]) / 2
    recent = pd.to_datetime(calls["lastTradeDate"], utc=True)
    valid = (
        calls["bid"].gt(0)
        & calls["ask"].ge(calls["bid"])
        & ((calls["ask"] - calls["bid"]) / midpoint).le(0.20)
        & calls["openInterest"].ge(10)
        & calls["strike"].between(spot * 0.8, spot * 1.2)
        & calls["impliedVolatility"].between(0.01, 3)
        & recent.between(now - pd.Timedelta(days=3), now)
    )
    return calls.loc[valid].sort_values("strike")


def equity_value(fcf, growth, discount, terminal=0.025, years=10):
    """Discount a constant-growth equity cash-flow proxy plus terminal value.

    :param fcf: latest annual CFO minus cash capex
    :param growth: annual cash-flow growth assumption
    :param discount: equity required return, greater than terminal growth
    :param terminal: perpetual growth after explicit horizon
    :param years: explicit forecast years
    :return: modeled total equity value in the input currency
    """
    if discount <= terminal or years < 1 or fcf <= 0 or growth <= -1:
        raise ValueError("Invalid DCF assumptions")
    t = np.arange(1, years + 1)
    future = fcf * (1 + growth) ** t
    return (future / (1 + discount) ** t).sum() + future[-1] * (1 + terminal) / (
        discount - terminal
    ) / (1 + discount) ** years


def implied_growth(fcf, market_cap, discount, terminal=0.025, years=10):
    """Solve growth required to match market capitalization; no extrapolation.

    :param fcf: positive base cash flow
    :param market_cap: current equity market value
    :param discount: equity required return
    :param terminal: perpetual growth
    :param years: explicit forecast years
    :return: annual growth, or NaN when outside the [-50%, 100%] search range
    """

    def residual(growth):
        """Return modeled equity value minus the observed market value."""
        return equity_value(fcf, growth, discount, terminal, years) - market_cap

    if residual(-0.5) * residual(1.0) > 0:
        return np.nan
    return brentq(residual, -0.5, 1.0)


@dataclass(frozen=True, slots=True)
class SmaCross:
    """One SMA50/SMA200 crossing point on the daily close series."""

    date: pd.Timestamp
    price: float
    signal: CrossSignal


def decimal_closes(series: pd.Series) -> tuple[pd.Series, tuple[Decimal, ...]]:
    """Clean a close series and return exact chronological ``Decimal`` closes.

    Non-finite values are dropped like missing closes; sorting the index keeps
    the series chronological. Both outputs align one-to-one so chart averages
    match ``technicals.technical_signals``.

    :param series: split-adjusted closing prices indexed by session date
    :return: ``(clean_series, decimal_values)``
    """
    clean = series.replace([np.inf, -np.inf], np.nan).dropna().sort_index()
    decimals = tuple(
        value if isinstance(value, Decimal) else Decimal(str(float(value)))
        for value in clean
    )
    return clean, decimals


def _exact_sma_series(closes: Sequence[Decimal], window: int) -> list[Decimal | None]:
    """Compute rolling simple moving averages exactly via ``Fraction`` prefix sums.

    :param closes: chronological ``Decimal`` closing prices
    :param window: positive window length in trading sessions
    :return: list aligned with ``closes`` containing ``None`` before ``window`` days
    """
    prefix: list[Fraction] = [Fraction(0)]
    for price in closes:
        prefix.append(prefix[-1] + Fraction(price))
    averages: list[Decimal | None] = [None] * len(closes)
    for index in range(window - 1, len(closes)):
        total = prefix[index + 1] - prefix[index + 1 - window]
        averages[index] = Decimal(total.numerator) / Decimal(total.denominator * window)
    return averages


def trend_moving_averages(
    close: pd.Series,
) -> tuple[pd.DataFrame, tuple[SmaCross, ...], tuple[Decimal, ...]]:
    """Compute SMA20, SMA50, SMA200 and all SMA50/SMA200 crosses on full history.

    Follows the exact ``Decimal`` average and crossing rules of ``technicals.py``:
    Golden Cross when ``SMA50(t-1) <= SMA200(t-1)`` and ``SMA50(t) > SMA200(t)``;
    Death Cross when ``SMA50(t-1) >= SMA200(t-1)`` and ``SMA50(t) < SMA200(t)``.

    :param close: full split-adjusted closing series in trading currency
    :return: ``(frame, crosses, decimals)`` where ``frame`` is indexed by ``Datum``
        with columns ``Schlusskurs``, ``SMA20``, ``SMA50``, ``SMA200``
    """
    clean, decimals = decimal_closes(close)
    sma20 = _exact_sma_series(decimals, SMA_SHORT)
    sma50 = _exact_sma_series(decimals, SMA_MEDIUM)
    sma200 = _exact_sma_series(decimals, SMA_LONG)
    crosses: list[SmaCross] = []
    for index in range(SMA_LONG, len(decimals)):
        prev50, prev200 = sma50[index - 1], sma200[index - 1]
        curr50, curr200 = sma50[index], sma200[index]
        if None in (prev50, prev200, curr50, curr200):
            continue
        if prev50 <= prev200 and curr50 > curr200:
            crosses.append(SmaCross(clean.index[index], float(curr50), CrossSignal.GOLDEN))
        elif prev50 >= prev200 and curr50 < curr200:
            crosses.append(SmaCross(clean.index[index], float(curr50), CrossSignal.DEATH))
    frame = pd.DataFrame(
        {
            "Schlusskurs": [float(value) for value in decimals],
            "SMA20": [np.nan if value is None else float(value) for value in sma20],
            "SMA50": [np.nan if value is None else float(value) for value in sma50],
            "SMA200": [np.nan if value is None else float(value) for value in sma200],
        },
        index=clean.index,
    )
    frame.index.name = "Datum"
    return frame, tuple(crosses), decimals


def support_band_bounds(zone: SupportZone | ResistanceZone) -> tuple[float, float]:
    """Return lower and upper price bounds of a support or resistance zone band.

    Spans all candidates in the zone and at least ``ZONE_TOLERANCE`` around
    ``zone.price`` so single-candidate zones remain visible as horizontal bands.

    :param zone: support or resistance zone from ``technicals.technical_signals``
    :return: ``(low, high)`` band bounds in trading currency
    """
    half = ZONE_TOLERANCE / 2
    low = min((candidate.price for candidate in zone.candidates), default=zone.price)
    high = max((candidate.price for candidate in zone.candidates), default=zone.price)
    low = min(low, zone.price * (1 - half))
    high = max(high, zone.price * (1 + half))
    return float(low), float(high)
