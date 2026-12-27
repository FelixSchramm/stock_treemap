"""Financial calculations with explicit periods, missingness and assumptions."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from portfolio_dashboard.technicals import (
    RSI_PERIOD,
    SMA_LONG,
    SMA_MEDIUM,
    SMA_SHORT,
    ZONE_TOLERANCE,
    CrossSignal,
    ResistanceZone,
    SupportZone,
    rsi_history,
)

MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
RS_SMA = 50
BOLLINGER_PERIOD = 20
BOLLINGER_FACTOR = 2
SQUEEZE_PERIOD = 126
ATR_PERIOD = 14
ATR_STOP_FACTOR = 2
RELATIVE_VOLUME_PERIOD = 50
VOLUME_PROFILE_SESSIONS = 252
VOLUME_PROFILE_BINS = 24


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
    """Calculate actual ex-dividends of the twelve months up to each day / price.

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


def implied_target_fcf(
    base_fcf,
    market_cap,
    discount,
    terminal=0.025,
    ramp_years=3,
    growth_after=0.05,
    years=10,
):
    """Solve the cash flow F in year ``ramp_years`` that the market price implies.

    The path rises linearly from ``base_fcf`` (year 0, may be negative) to F in
    year ``ramp_years``, then grows by ``growth_after`` per year until ``years``,
    with perpetual growth ``terminal`` after that.

    :param base_fcf: latest annual cash flow, also zero or negative
    :param market_cap: current equity market value, positive
    :param discount: equity required return, greater than terminal growth
    :param terminal: perpetual growth after the explicit horizon
    :param ramp_years: year in which the path reaches F, 1..years
    :param growth_after: annual growth from the ramp end until ``years``
    :param years: explicit forecast years
    :return: F, or NaN when no F in [0, market_cap] matches the market value
    """
    if (
        discount <= terminal
        or not 1 <= ramp_years <= years
        or growth_after <= -1
        or market_cap <= 0
    ):
        raise ValueError("Invalid DCF assumptions")
    t = np.arange(1, years + 1)
    factors = 1 / (1 + discount) ** t

    def residual(target):
        """Return the modeled equity value for target cash flow F minus the market value."""
        ramp = base_fcf + (target - base_fcf) * t[:ramp_years] / ramp_years
        after = target * (1 + growth_after) ** (t[ramp_years:] - ramp_years)
        flows = np.concatenate([ramp, after])
        tail = flows[-1] * (1 + terminal) / (discount - terminal)
        return (flows * factors).sum() + tail * factors[-1] - market_cap

    if residual(0.0) * residual(market_cap) > 0:
        return np.nan
    return brentq(residual, 0.0, market_cap)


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


def rsi_series(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    """Compute the Wilder RSI for every session of a close series.

    Same rule as ``technicals.rsi``: the first average is the simple mean of the
    first ``period`` changes, afterwards ``(period - 1) / period`` smoothing. The
    first value sits on close ``period + 1``; earlier sessions stay NaN.

    :param close: chronological, gap-free split-adjusted closes
    :param period: smoothing length in sessions
    :return: RSI between 0 and 100, indexed like ``close``
    """
    clean, decimals = decimal_closes(close)
    return pd.Series(
        list(rsi_history(decimals, period)), index=clean.index[period:], dtype=object
    ).reindex(close.index)


def macd_frame(
    close: pd.Series,
) -> tuple[pd.DataFrame, pd.DatetimeIndex, pd.DatetimeIndex]:
    """Compute EMA12, EMA26, MACD, signal line, histogram and signal crossings.

    EMAs use ``ewm(span=n, adjust=False)`` from the first close. A crossing is a
    sign change of the histogram (``MACD - Signal``) with the same tie rule as the
    SMA crosses. The histogram of the first close is 0 by construction and no
    observation, so the first two sessions never count as a crossing.

    :param close: chronological split-adjusted closes
    :return: ``(frame, up_dates, down_dates)``; ``frame`` has the columns ``EMA12``,
        ``EMA26``, ``MACD``, ``Signal``, ``Histogramm``; the dates mark where MACD
        crosses the signal line upwards or downwards
    """
    fast = close.ewm(span=MACD_FAST, adjust=False).mean()
    slow = close.ewm(span=MACD_SLOW, adjust=False).mean()
    macd = fast - slow
    signal = macd.ewm(span=MACD_SIGNAL, adjust=False).mean()
    histogram = macd - signal
    frame = pd.DataFrame(
        {
            "EMA12": fast,
            "EMA26": slow,
            "MACD": macd,
            "Signal": signal,
            "Histogramm": histogram,
        }
    )
    previous = histogram.shift()
    previous.iloc[:2] = np.nan
    up = (previous <= 0) & (histogram > 0)
    down = (previous >= 0) & (histogram < 0)
    return frame, close.index[up], close.index[down]


def relative_strength(
    stock: pd.Series, benchmark: pd.Series, months: int, span: int = RS_SMA
) -> pd.DataFrame:
    """Compute the relative strength of a stock to a benchmark over a window.

    ``RS_t = 100 * (P_t / P_0) / (B_t / B_0)`` where day 0 is the first common
    trading day of the window. The ratio and its simple average are computed on
    the full common history and rebased with the same factor, so the average is
    already defined on the first window day.

    :param stock: chronological stock prices in the same currency as ``benchmark``
    :param benchmark: chronological benchmark prices; at least one common day
    :param months: window length in months, ending on the last common day
    :param span: window length of the simple average in common trading days
    :return: frame ``Relative Stärke`` and ``SMA50`` (NaN until ``span`` days exist)
        for the window; ``Relative Stärke`` starts at 100
    """
    ratio = (stock / benchmark).replace([np.inf, -np.inf], np.nan).dropna().sort_index()
    average = ratio.rolling(span).mean()
    window = ratio.loc[ratio.index[-1] - pd.DateOffset(months=months) :]
    start = window.iloc[0]
    return pd.DataFrame(
        {
            "Relative Stärke": window / start * 100,
            f"SMA{span}": average.loc[window.index] / start * 100,
        }
    )


def bollinger_frame(close: pd.Series) -> pd.DataFrame:
    """Compute Bollinger bands, bandwidth in percent and trailing squeeze flags.

    :param close: chronological, finite positive closes in trading currency
    :return: aligned frame with price, bands and bandwidth after 20 closes,
        and squeeze flags once 126 consecutive bandwidths are available
    """
    rolling = close.rolling(BOLLINGER_PERIOD)
    middle = rolling.mean()
    offset = BOLLINGER_FACTOR * rolling.std(ddof=0)
    upper, lower = middle + offset, middle - offset
    bandwidth = (upper - lower) / middle * 100
    minimum = bandwidth.rolling(SQUEEZE_PERIOD).min()
    squeeze = bandwidth.eq(minimum).astype("boolean").where(minimum.notna())
    return pd.DataFrame(
        {
            "Schlusskurs": close,
            "SMA20": middle,
            "Oberes Band": upper,
            "Unteres Band": lower,
            "Bandbreite": bandwidth,
            "Squeeze": squeeze,
        }
    )


def atr_frame(ohlc: pd.DataFrame) -> pd.DataFrame:
    """Compute true range, Wilder ATR and the distance and level of a 2×ATR stop.

    :param ohlc: chronological daily High, Low and Close in trading currency,
        complete and finite, with positive closes
    :return: aligned frame with close and true range, plus ATR and stop values
        from the 14th session onward
    """
    high, low, close = ohlc["High"], ohlc["Low"], ohlc["Close"]
    previous_close = close.shift()
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()], axis=1
    ).max(axis=1)
    seed = true_range.iloc[ATR_PERIOD - 1 :].astype(float)
    if not seed.empty:
        seed.iloc[0] = true_range.iloc[:ATR_PERIOD].mean()
    atr = seed.ewm(alpha=1 / ATR_PERIOD, adjust=False).mean().reindex(ohlc.index)
    distance = ATR_STOP_FACTOR * atr
    return pd.DataFrame(
        {
            "Schlusskurs": close,
            "True Range": true_range,
            "ATR (14)": atr,
            "Stop-Abstand": distance,
            "Stop-Abstand (%)": distance / close * 100,
            "Stop-Niveau": close - distance,
        }
    )


def positive_observations(series: pd.Series) -> pd.Series:
    """Keep only finite positive observations in their original order.

    :param series: daily prices or share volumes
    :return: numeric observations with unusable sessions omitted
    """
    numeric = pd.to_numeric(series, errors="coerce")
    return numeric[numeric.gt(0) & np.isfinite(numeric)]


def relative_volume(volume: pd.Series) -> pd.Series:
    """Divide each usable volume by the mean of the prior 50 usable volumes.

    :param volume: chronological daily share volumes
    :return: relative volume indexed by date, after the 50-observation warm-up
    """
    valid = positive_observations(volume)
    baseline = valid.shift().rolling(RELATIVE_VOLUME_PERIOD).mean()
    return (valid / baseline).dropna().rename("Relatives Volumen")


def on_balance_volume(close: pd.Series, volume: pd.Series) -> pd.Series:
    """Accumulate signed volume from zero, comparing consecutive usable closes.

    :param close: chronological daily closes
    :param volume: chronological daily share volumes on the same calendar
    :return: OBV in shares on dates with both usable volume and close
    """
    close = positive_observations(close).astype(float)
    volume = positive_observations(volume)
    valid = close.index.intersection(volume.index)
    direction = np.sign(close.loc[valid].diff()).fillna(0)
    return (direction * volume.loc[valid]).cumsum().rename("OBV")


class VolumeProfileUnavailable(ValueError):
    """The volume profile cannot be calculated from the supplied sessions."""


@dataclass(frozen=True, slots=True)
class VolumeProfile:
    """Volume per price step and one-based POC and value-area steps."""

    steps: pd.DataFrame
    poc: int
    value_area: tuple[int, int]
    missing_sessions: int


def volume_profile(history: pd.DataFrame, bins: int = VOLUME_PROFILE_BINS) -> VolumeProfile:
    """Group usable volumes by typical price and grow a contiguous 70% value area.

    :param history: chronological daily High, Low, Close and Volume
    :param bins: positive number of equal-width price steps
    :return: profile for the last 252 sessions and the count of skipped volumes
    :raises VolumeProfileUnavailable: if session coverage or price data is insufficient
    """
    window = history.tail(VOLUME_PROFILE_SESSIONS)
    volume = positive_observations(window["Volume"])
    missing = len(window) - len(volume)
    if len(window) < VOLUME_PROFILE_SESSIONS:
        raise VolumeProfileUnavailable(
            f"Das Volumenprofil braucht {VOLUME_PROFILE_SESSIONS} Handelstage. "
            f"Geladen sind {len(window)}, davon {missing} ohne gültiges Volumen."
        )
    if missing * 100 > 20 * len(window):
        raise VolumeProfileUnavailable(
            f"{missing} von {len(window)} Handelstagen ohne gültiges Volumen "
            "(mehr als 20 %)."
        )
    prices = window.loc[volume.index, ["High", "Low", "Close"]].apply(
        pd.to_numeric, errors="coerce"
    )
    if not (prices.gt(0) & np.isfinite(prices)).fillna(False).all().all() or not prices.Close.between(
        prices.Low, prices.High
    ).all():
        raise VolumeProfileUnavailable("Für das Volumenprofil fehlen gültige Tageskurse.")
    low, high = prices.Low.min(), prices.High.max()
    if low == high:
        raise VolumeProfileUnavailable("Für das Volumenprofil fehlt eine positive Preisspanne.")
    # Rounding the mean of three identical prices can put it outside the histogram.
    typical = prices.mean(axis=1).clip(lower=prices.Low, upper=prices.High)
    volumes, edges = np.histogram(
        typical, bins=bins, range=(low, high), weights=volume.to_numpy(dtype=float)
    )
    poc = left = right = int(volumes.argmax())
    covered = volumes[poc]
    total = volumes.sum()
    while 10 * covered < 7 * total:
        lower = volumes[left - 1] if left > 0 else -1
        upper = volumes[right + 1] if right < bins - 1 else -1
        if lower > upper:
            left -= 1
            covered += lower
        else:
            right += 1
            covered += upper

    steps = pd.DataFrame(
        {"Untergrenze": edges[:-1], "Obergrenze": edges[1:], "Volumen": volumes},
        index=pd.RangeIndex(1, bins + 1, name="Preisstufe"),
    )
    return VolumeProfile(steps, poc + 1, (left + 1, right + 1), missing)
