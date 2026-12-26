"""Technical signals from daily closes and the completed-session SMA200 status.

Pure domain logic like ``price_periods``: no provider, Streamlit, cache or
clock. The input is the split-adjusted closing series of one listing, oldest
first, whose last value is the current price (the same price the "Heute"
period uses). All prices stay in the trading currency. Only methods that work
with closes alone are used; pivots and volume profile need high/low/volume.
The daily SMA200 status uses completed regular sessions from the given history
and calendar. Missing values carry a stable reason code.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from portfolio_dashboard.market_data import PriceHistory
    from portfolio_dashboard.price_periods import SessionCalendar

# Swing lows: a close is the minimum of the trading days before and after it.
SWING_WINDOW = 5
SWING_MIN_DAYS = 60
MIN_SWING_TOUCHES = 2
# Candidates (and swing lows) at most this far apart form one zone.
ZONE_TOLERANCE = Decimal("0.015")
# Moving averages over closes.
SMA_SHORT = 20
SMA_MEDIUM = 50
SMA_LONG = 200
# Trend, Fibonacci and 52-week values need this many trading days.
LONG_MIN_DAYS = 200
YEAR_TRADING_DAYS = 252
FIBONACCI_LEVELS = (
    Decimal("0.236"),
    Decimal("0.382"),
    Decimal("0.5"),
    Decimal("0.618"),
    Decimal("0.786"),
)
# Trend rules.
TREND_SLOPE_LOOKBACK = 20  # SMA200 today versus this many trading days ago.
BOTTOM_NO_NEW_LOW_DAYS = 20
BOTTOM_MAX_ABOVE_LOW = Decimal("0.10")
CROSS_LOOKBACK = 20
# RSI after Wilder.
RSI_PERIOD = 14
RSI_OVERSOLD = Decimal(30)
RSI_OVERBOUGHT = Decimal(70)
# 12-1 price momentum: 11 months within the past year, skipping the latest month.
MOMENTUM_START_MONTHS = 12
MOMENTUM_END_MONTHS = 1
# Unified 52-week closing high distance: inclusive 52 calendar weeks back.
HIGH_52W_WEEKS = 52
# Experimental bottom candidate: minimum drawdown from the 52-week closing high.
BOTTOM_DRAWDOWN_THRESHOLD = Decimal("-20")
# Next support (and next resistance) prefers zones confirmed by this many different methods.
MIN_CONFLUENCE_STRENGTH = 2

INSUFFICIENT_HISTORY = "insufficient_history"
NO_SUPPORT_BELOW = "no_support_below"
NO_RESISTANCE_ABOVE = "no_resistance_above"


class Trend(Enum):
    UP = "Aufwärtstrend"
    SIDEWAYS = "Seitwärts"
    BOTTOMING = "Stabilisierung"
    DOWN = "Abwärtstrend"


# Sort rank: higher is "better"; descending sorting starts with uptrends.
TREND_RANK = {Trend.UP: 4, Trend.SIDEWAYS: 3, Trend.BOTTOMING: 2, Trend.DOWN: 1}

TREND_RULES = {
    Trend.UP: "Kurs > SMA50 > SMA200 und SMA200 höher als vor 20 Handelstagen",
    Trend.BOTTOMING: (
        "Kurs < SMA200, kein neues 52-Wochen-Tief in 20 Handelstagen, "
        "höchstens 10 % über dem 52-Wochen-Tief und Kurs > SMA20"
    ),
    Trend.DOWN: "Kurs < SMA50 < SMA200",
    Trend.SIDEWAYS: "keine der Regeln für Aufwärtstrend, Stabilisierung oder Abwärtstrend",
}


class SupportMethod(Enum):
    SWING_LOW = "Swing-Tief"
    MOVING_AVERAGE = "Gleitender Durchschnitt"
    FIBONACCI = "Fibonacci"
    YEAR_LOW = "52-Wochen-Tief"


class ResistanceMethod(Enum):
    SWING_HIGH = "Swing-Hoch"
    MOVING_AVERAGE = "Gleitender Durchschnitt"
    FIBONACCI = "Fibonacci"
    YEAR_HIGH = "52-Wochen-Hoch"


class CrossSignal(Enum):
    GOLDEN = "Golden Cross"
    DEATH = "Death Cross"


class Sma200Status(Enum):
    """Relation of the last completed close to its 200-session average."""

    ABOVE = "Über SMA200"
    AT = "Auf SMA200"
    BELOW = "Unter SMA200"


@dataclass(frozen=True, slots=True)
class Sma200Result:
    """Daily comparison or the reason why it is unavailable."""

    status: Sma200Status | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MomentumResult:
    """12-1 price momentum from completed sessions, or why it is unavailable."""

    percent: Decimal | None = None
    reason: str | None = None
    as_of_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    start_target: date | None = None
    end_target: date | None = None
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class High52wResult:
    """Distance to the 52-calendar-week closing high, or why it is unavailable."""

    percent: Decimal | None = None
    reason: str | None = None
    as_of_date: date | None = None
    window_start: date | None = None
    high_price: Decimal | None = None
    high_date: date | None = None
    current_close: Decimal | None = None
    currency: str | None = None
    actual_start_date: date | None = None


@dataclass(frozen=True, slots=True)
class ConfirmedLow:
    """Confirmed local closing low with its session date and split-adjusted close."""

    session_date: date
    close: Decimal


@dataclass(frozen=True, slots=True)
class BottomCandidateResult:
    """Experimental bottom-candidate evaluation from completed regular sessions."""

    available: bool = False
    is_candidate: bool = False
    reason: str | None = None
    drawdown_met: bool | None = None
    above_sma50_met: bool | None = None
    higher_low_met: bool | None = None
    drawdown_percent: Decimal | None = None
    as_of_date: date | None = None
    window_start: date | None = None
    high_price: Decimal | None = None
    high_date: date | None = None
    current_close: Decimal | None = None
    sma50: Decimal | None = None
    previous_low: ConfirmedLow | None = None
    latest_low: ConfirmedLow | None = None
    currency: str | None = None
    actual_start_date: date | None = None


@dataclass(frozen=True, slots=True)
class SwingZone:
    """Bundled swing lows or highs; ``price`` is the mean of the touching closes."""

    price: Decimal
    touches: int


@dataclass(frozen=True, slots=True)
class SupportCandidate:
    price: Decimal
    method: SupportMethod
    label: str  # e.g. "SMA200", "Fibonacci 61,8 %", "Swing-Tief (3 Berührungen)"


@dataclass(frozen=True, slots=True)
class SupportZone:
    """Candidates within the tolerance; ``price`` is their mean."""

    price: Decimal
    candidates: tuple[SupportCandidate, ...]

    @property
    def strength(self) -> int:
        """Number of different methods in the zone (1 to 4)."""
        return len({candidate.method for candidate in self.candidates})


@dataclass(frozen=True, slots=True)
class ResistanceCandidate:
    price: Decimal
    method: ResistanceMethod
    label: str  # e.g. "SMA200", "Fibonacci 38,2 %", "Swing-Hoch (3 Berührungen)"


@dataclass(frozen=True, slots=True)
class ResistanceZone:
    """Candidates within the tolerance; ``price`` is their mean."""

    price: Decimal
    candidates: tuple[ResistanceCandidate, ...]

    @property
    def strength(self) -> int:
        """Number of different methods in the zone (1 to 4)."""
        return len({candidate.method for candidate in self.candidates})


@dataclass(frozen=True, slots=True)
class TechnicalSignals:
    """Technical values of one listing; ``None`` means "n. v." with a reason."""

    current_price: Decimal | None = None
    currency: str | None = None
    trend: Trend | None = None
    trend_reason: str | None = None
    sma20: Decimal | None = None
    sma50: Decimal | None = None
    sma200: Decimal | None = None
    year_low: Decimal | None = None
    year_high: Decimal | None = None
    zones: tuple[SupportZone, ...] = ()  # Below the price, highest first.
    next_support: SupportZone | None = None
    support_reason: str | None = None
    resistance_zones: tuple[ResistanceZone, ...] = ()  # Above the price, lowest first.
    next_resistance: ResistanceZone | None = None
    resistance_reason: str | None = None
    rsi: Decimal | None = None
    rsi_reason: str | None = None
    high_distance_percent: Decimal | None = None
    high_reason: str | None = None
    cross: CrossSignal | None = None
    daily_sma200: Sma200Result = Sma200Result(reason="history_unavailable")
    momentum_12_1: MomentumResult = MomentumResult(reason="history_unavailable")
    high_52w: High52wResult | None = None
    bottom_candidate: BottomCandidateResult = BottomCandidateResult(
        reason="history_unavailable"
    )

    @property
    def resolved_high_52w(self) -> High52wResult:
        """Return the explicit 52-week result or bridge legacy distance-only fields.

        :return: Resolved ``High52wResult`` for display and sorting.
        """
        if self.high_52w is not None:
            return self.high_52w
        if self.high_distance_percent is not None:
            return High52wResult(
                percent=self.high_distance_percent,
                high_price=self.year_high,
                current_close=self.current_price,
                currency=self.currency,
            )
        return High52wResult(
            reason=self.high_reason or "history_unavailable",
            currency=self.currency,
        )

    @property
    def support_distance_percent(self) -> Decimal | None:
        """Distance from the price down to the next support (negative)."""
        if self.next_support is None or not self.current_price:
            return None
        return (self.next_support.price / self.current_price - 1) * 100

    @property
    def resistance_distance_percent(self) -> Decimal | None:
        """Distance from the price up to the next resistance.

        :return: positive percent, or None without a resistance or price
        """
        if self.next_resistance is None or not self.current_price:
            return None
        return (self.next_resistance.price / self.current_price - 1) * 100

    @property
    def trend_rule(self) -> str | None:
        return TREND_RULES[self.trend] if self.trend is not None else None

    @property
    def rsi_label(self) -> str | None:
        if self.rsi is None:
            return None
        if self.rsi < RSI_OVERSOLD:
            return "überverkauft"
        if self.rsi > RSI_OVERBOUGHT:
            return "überkauft"
        return "neutral"


def unavailable_signals(reason: str, currency: str | None = None) -> TechnicalSignals:
    """All values "n. v." with the same reason (no mapping, no history, ...)."""
    return TechnicalSignals(
        currency=currency,
        trend_reason=reason,
        support_reason=reason,
        resistance_reason=reason,
        rsi_reason=reason,
        high_reason=reason,
        daily_sma200=Sma200Result(reason=reason),
        momentum_12_1=MomentumResult(reason=reason, currency=currency),
        high_52w=High52wResult(reason=reason, currency=currency),
        bottom_candidate=BottomCandidateResult(reason=reason, currency=currency),
    )


def sma(closes: Sequence[Decimal], window: int, *, end: int | None = None) -> Decimal | None:
    """Simple moving average of the ``window`` closes before index ``end``."""
    stop = len(closes) if end is None else end
    if window <= 0 or stop < window:
        return None
    return sum(closes[stop - window:stop], Decimal(0)) / window


def daily_sma200(
    history: "PriceHistory", sessions: "SessionCalendar", now: datetime
) -> Sma200Result:
    """Compare the last completed regular close with its 200-session SMA.

    :param history: Previously fetched, split-adjusted listing history.
    :param sessions: Calendar for the listing's exchange.
    :param now: Aware evaluation time.
    :return: The comparison in trading currency, or a stable reason code.
    """
    from portfolio_dashboard.price_periods import (
        completed_sessions,
        has_unexpected_newer_bar,
        history_problem,
    )

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    problem = history_problem(history)
    if problem is not None:
        if problem == "history_unavailable" and history.warnings:
            problem = history.warnings[0].code
        return Sma200Result(reason=problem)
    local = now.astimezone(ZoneInfo(history.exchange_timezone))
    if not sessions.first_day <= local.date() <= sessions.last_day:
        return Sma200Result(reason="calendar_incomplete")
    window = sorted(completed_sessions(sessions, local))[-SMA_LONG:]
    if not window or has_unexpected_newer_bar(history, sessions, window[-1]):
        return Sma200Result(reason="calendar_incomplete")
    last_session = window[-1]
    close_time = datetime.combine(last_session, sessions.close_on(last_session), tzinfo=local.tzinfo)
    # A cached bar fetched before its own close can still contain an intraday price.
    if history.provenance.retrieved_at < close_time:
        return Sma200Result(reason="stale_history")
    days = set(window)
    prices = {}
    for point in history.points:
        if point.session_date not in days:
            continue
        if (
            point.session_date in prices
            or not point.close.is_finite()
            or point.close <= 0
        ):
            return Sma200Result(reason="invalid_history")
        prices[point.session_date] = point.close
    if last_session not in prices:
        return Sma200Result(reason="missing_current_close")
    if len(prices) < SMA_LONG:
        return Sma200Result(reason=INSUFFICIENT_HISTORY)

    # Cross-multiply to compare exactly even when the average needs more decimal places.
    total = sum(map(Fraction, prices.values()))
    scaled_close = Fraction(prices[last_session]) * SMA_LONG
    if scaled_close > total:
        return Sma200Result(Sma200Status.ABOVE)
    if scaled_close < total:
        return Sma200Result(Sma200Status.BELOW)
    return Sma200Result(Sma200Status.AT)


def momentum_12_1(
    history: "PriceHistory", sessions: "SessionCalendar", now: datetime
) -> MomentumResult:
    """Compute 12-1 price momentum from completed regular session closes.

    The as-of date is the last completed regular session. Calendar targets 12
    and 1 month earlier select valid split-adjusted closes at or before each
    target using the calendar and gap rules in ``price_periods``.

    :param history: Previously fetched, split-adjusted listing history.
    :param sessions: Calendar for the listing's exchange.
    :param now: Aware evaluation time.
    :return: Momentum percentage with reference dates, or a stable reason code.
    """
    from portfolio_dashboard.price_periods import (
        completed_sessions,
        has_unexpected_newer_bar,
        history_problem,
        reference_close_at_or_before,
        shift_months,
    )

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    currency = history.unit.currency if history.unit is not None else None
    problem = history_problem(history)
    if problem is not None:
        if problem == "history_unavailable" and history.warnings:
            problem = history.warnings[0].code
        return MomentumResult(reason=problem, currency=currency)
    local = now.astimezone(ZoneInfo(history.exchange_timezone))
    if not sessions.first_day <= local.date() <= sessions.last_day:
        return MomentumResult(reason="calendar_incomplete", currency=currency)
    as_of_date = max(completed_sessions(sessions, local), default=None)
    if as_of_date is None or has_unexpected_newer_bar(history, sessions, as_of_date):
        return MomentumResult(reason="calendar_incomplete", currency=currency)

    closes: dict[date, Decimal] = {}
    for point in history.points:
        if point.session_date not in sessions.sessions:
            continue
        if point.session_date in closes:
            return MomentumResult(
                reason="invalid_history", as_of_date=as_of_date, currency=currency
            )
        closes[point.session_date] = point.close

    start_target = shift_months(as_of_date, MOMENTUM_START_MONTHS)
    end_target = shift_months(as_of_date, MOMENTUM_END_MONTHS)
    expected_end = (
        max((d for d in sessions.sessions if d <= end_target), default=None)
        if end_target >= sessions.first_day
        else None
    )
    if start_target < sessions.first_day or expected_end is None:
        return MomentumResult(
            reason="calendar_incomplete",
            as_of_date=as_of_date,
            start_target=start_target,
            end_target=end_target,
            currency=currency,
        )
    # Guard against a history fetched before the expected 1-month reference session closed,
    # including when that unclosed session is missing and would otherwise be bridged back.
    end_close_time = datetime.combine(
        expected_end, sessions.close_on(expected_end), tzinfo=local.tzinfo
    )
    if history.provenance.retrieved_at < end_close_time:
        return MomentumResult(
            reason="stale_history",
            as_of_date=as_of_date,
            start_target=start_target,
            end_target=end_target,
            currency=currency,
        )
    start_date, start_close, start_reason = reference_close_at_or_before(
        start_target, closes, sessions
    )
    end_date, end_close, end_reason = reference_close_at_or_before(
        end_target, closes, sessions
    )
    if start_reason is not None:
        return MomentumResult(
            reason=start_reason,
            as_of_date=as_of_date,
            start_date=start_date,
            end_date=end_date,
            start_target=start_target,
            end_target=end_target,
            currency=currency,
        )
    if end_reason is not None:
        return MomentumResult(
            reason="invalid_history" if end_reason == "zero_reference" else end_reason,
            as_of_date=as_of_date,
            start_date=start_date,
            end_date=end_date,
            start_target=start_target,
            end_target=end_target,
            currency=currency,
        )
    if start_date is None or end_date is None or end_date <= start_date:
        return MomentumResult(
            reason="calendar_incomplete",
            as_of_date=as_of_date,
            start_date=start_date,
            end_date=end_date,
            start_target=start_target,
            end_target=end_target,
            currency=currency,
        )
    percent = (end_close - start_close) / start_close * Decimal(100)
    return MomentumResult(
        percent=percent,
        as_of_date=as_of_date,
        start_date=start_date,
        end_date=end_date,
        start_target=start_target,
        end_target=end_target,
        currency=currency,
    )


def _validated_52w_window(
    history: "PriceHistory", sessions: "SessionCalendar", now: datetime
) -> tuple[High52wResult, tuple[date, ...] | None, tuple[Decimal, ...] | None]:
    """Validate the inclusive 52-calendar-week completed-session window.

    :param history: Previously fetched, split-adjusted listing history.
    :param sessions: Calendar for the listing's exchange.
    :param now: Aware evaluation time.
    :return: ``(High52wResult, expected_window, window_closes)``; window tuples are
        ``None`` when coverage or validation fails.
    """
    from portfolio_dashboard.price_periods import (
        completed_sessions,
        has_unexpected_newer_bar,
        history_problem,
    )

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    currency = history.unit.currency if history.unit is not None else None
    problem = history_problem(history)
    if problem is not None:
        if problem == "history_unavailable" and history.warnings:
            problem = history.warnings[0].code
        return High52wResult(reason=problem, currency=currency), None, None
    local = now.astimezone(ZoneInfo(history.exchange_timezone))
    if not sessions.first_day <= local.date() <= sessions.last_day:
        return High52wResult(reason="calendar_incomplete", currency=currency), None, None
    as_of_date = max(completed_sessions(sessions, local), default=None)
    if as_of_date is None or has_unexpected_newer_bar(history, sessions, as_of_date):
        return High52wResult(reason="calendar_incomplete", currency=currency), None, None
    window_start = as_of_date - timedelta(weeks=HIGH_52W_WEEKS)
    if window_start < sessions.first_day:
        return (
            High52wResult(
                reason="calendar_incomplete",
                as_of_date=as_of_date,
                window_start=window_start,
                currency=currency,
            ),
            None,
            None,
        )
    # A cached bar fetched before the session close can still contain an intraday price.
    close_time = datetime.combine(as_of_date, sessions.close_on(as_of_date), tzinfo=local.tzinfo)
    if history.provenance.retrieved_at < close_time:
        return (
            High52wResult(
                reason="stale_history",
                as_of_date=as_of_date,
                window_start=window_start,
                currency=currency,
            ),
            None,
            None,
        )
    expected_window = tuple(
        sorted(day for day in sessions.sessions if window_start <= day <= as_of_date)
    )
    if not expected_window:
        return (
            High52wResult(
                reason="calendar_incomplete",
                as_of_date=as_of_date,
                window_start=window_start,
                currency=currency,
            ),
            None,
            None,
        )
    seen_dates: set[date] = set()
    closes: dict[date, Decimal] = {}
    for point in history.points:
        if point.session_date not in sessions.sessions or point.session_date > as_of_date:
            continue
        if point.session_date in seen_dates:
            return (
                High52wResult(
                    reason="invalid_history",
                    as_of_date=as_of_date,
                    window_start=window_start,
                    currency=currency,
                ),
                None,
                None,
            )
        seen_dates.add(point.session_date)
        if not point.close.is_finite() or point.close <= 0:
            if point.session_date >= window_start:
                return (
                    High52wResult(
                        reason="invalid_history",
                        as_of_date=as_of_date,
                        window_start=window_start,
                        currency=currency,
                    ),
                    None,
                    None,
                )
            continue
        closes[point.session_date] = point.close
    if as_of_date not in closes:
        return (
            High52wResult(
                reason="missing_current_close",
                as_of_date=as_of_date,
                window_start=window_start,
                currency=currency,
            ),
            None,
            None,
        )
    current_close = closes[as_of_date]
    earliest = min(closes)
    if earliest > expected_window[0]:
        return (
            High52wResult(
                reason=INSUFFICIENT_HISTORY,
                as_of_date=as_of_date,
                window_start=window_start,
                current_close=current_close,
                currency=currency,
                actual_start_date=earliest,
            ),
            None,
            None,
        )
    if any(day not in closes for day in expected_window):
        return (
            High52wResult(
                reason="unexpected_gap",
                as_of_date=as_of_date,
                window_start=window_start,
                current_close=current_close,
                currency=currency,
                actual_start_date=earliest,
            ),
            None,
            None,
        )
    window_closes = tuple(closes[day] for day in expected_window)
    high_date = expected_window[0]
    high_price = window_closes[0]
    for day, price in zip(expected_window[1:], window_closes[1:]):
        if price > high_price:
            high_price = price
            high_date = day
    percent = (
        Decimal(0)
        if current_close == high_price
        else (current_close / high_price - Decimal(1)) * Decimal(100)
    )
    return (
        High52wResult(
            percent=percent,
            as_of_date=as_of_date,
            window_start=window_start,
            high_price=high_price,
            high_date=high_date,
            current_close=current_close,
            currency=currency,
            actual_start_date=earliest,
        ),
        expected_window,
        window_closes,
    )


def high_52w_distance(
    history: "PriceHistory", sessions: "SessionCalendar", now: datetime
) -> High52wResult:
    """Compute distance to the 52-calendar-week closing high in trading currency.

    Uses the last completed regular session as as-of date and the inclusive
    calendar window ``[as_of_date - 52 weeks, as_of_date]`` over split-adjusted
    daily closes (no intraday quotes or highs). Requires history reaching at
    least the first expected regular session in the window and valid closes for
    every expected session in the window.

    :param history: Previously fetched, split-adjusted listing history.
    :param sessions: Calendar for the listing's exchange.
    :param now: Aware evaluation time.
    :return: ``High52wResult`` with distance percentage or a stable reason code.
    """
    result, _, _ = _validated_52w_window(history, sessions, now)
    return result


def experimental_bottom_candidate(
    history: "PriceHistory", sessions: "SessionCalendar", now: datetime
) -> BottomCandidateResult:
    """Evaluate the experimental three-part bottom candidate on completed closes.

    Reuses the 52-calendar-week completed-session window from ``high_52w_distance``
    and the ``SWING_WINDOW`` local-low definition from ``swing_low_indices``:

    1. Exact drawdown ``100 * (close / high_52w - 1) <= -20`` before rounding.
    2. Completed close strictly above its 50-session SMA before rounding.
    3. Latest confirmed local closing low strictly above the preceding one;
       a low needs ``SWING_WINDOW`` completed following sessions to confirm.

    :param history: Previously fetched, split-adjusted listing history.
    :param sessions: Calendar for the listing's exchange.
    :param now: Aware evaluation time.
    :return: ``BottomCandidateResult`` with criterion breakdown or reason code.
    """
    high_result, expected_window, window_closes = _validated_52w_window(
        history, sessions, now
    )
    if (
        high_result.percent is None
        or expected_window is None
        or window_closes is None
        or high_result.current_close is None
        or high_result.high_price is None
    ):
        return BottomCandidateResult(
            reason=high_result.reason or "history_unavailable",
            as_of_date=high_result.as_of_date,
            window_start=high_result.window_start,
            current_close=high_result.current_close,
            currency=high_result.currency,
            actual_start_date=high_result.actual_start_date,
        )
    if len(window_closes) < SMA_MEDIUM:
        return BottomCandidateResult(
            reason=INSUFFICIENT_HISTORY,
            as_of_date=high_result.as_of_date,
            window_start=high_result.window_start,
            current_close=high_result.current_close,
            currency=high_result.currency,
            actual_start_date=high_result.actual_start_date,
        )

    current_close = high_result.current_close
    high_price = high_result.high_price
    # Compare exact rational values before any display rounding.
    drawdown_met = (
        (Fraction(current_close) / Fraction(high_price) - 1) * 100
        <= Fraction(BOTTOM_DRAWDOWN_THRESHOLD)
    )
    sma50_window = window_closes[-SMA_MEDIUM:]
    sma50_value = sum(sma50_window, Decimal(0)) / SMA_MEDIUM
    above_sma50_met = Fraction(current_close) * SMA_MEDIUM > sum(
        map(Fraction, sma50_window)
    )
    confirmed_lows = tuple(
        ConfirmedLow(expected_window[index], window_closes[index])
        for index in swing_low_indices(window_closes)
    )
    previous_low = confirmed_lows[-2] if len(confirmed_lows) >= 2 else None
    latest_low = confirmed_lows[-1] if confirmed_lows else None
    higher_low_met = (
        previous_low is not None
        and latest_low is not None
        and latest_low.close > previous_low.close
    )
    return BottomCandidateResult(
        available=True,
        is_candidate=drawdown_met and above_sma50_met and higher_low_met,
        drawdown_met=drawdown_met,
        above_sma50_met=above_sma50_met,
        higher_low_met=higher_low_met,
        drawdown_percent=high_result.percent,
        as_of_date=high_result.as_of_date,
        window_start=high_result.window_start,
        high_price=high_price,
        high_date=high_result.high_date,
        current_close=current_close,
        sma50=sma50_value,
        previous_low=previous_low,
        latest_low=latest_low,
        currency=high_result.currency,
        actual_start_date=high_result.actual_start_date,
    )


def _wilder_averages(closes: Sequence[Decimal], period: int) -> Iterator[tuple[Decimal, Decimal]]:
    """Smooth gains and losses starting with their simple means.

    :param closes: split-adjusted closing prices, oldest first
    :param period: number of changes in the seed
    :yield: average gain and loss for each session with enough history
    """
    if len(closes) < period + 1:
        return
    changes = [b - a for a, b in zip(closes, closes[1:])]
    gain = sum((max(c, Decimal(0)) for c in changes[:period]), Decimal(0)) / period
    loss = sum((max(-c, Decimal(0)) for c in changes[:period]), Decimal(0)) / period
    yield gain, loss
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, Decimal(0))) / period
        loss = (loss * (period - 1) + max(-change, Decimal(0))) / period
        yield gain, loss


def _rsi_value(gain: Decimal, loss: Decimal) -> Decimal:
    """Return Wilder's RSI for one session.

    :param gain: smoothed gain
    :param loss: smoothed loss
    :return: RSI between zero and one hundred
    """
    if loss == 0:
        return Decimal(50) if gain == 0 else Decimal(100)
    return 100 - 100 / (1 + gain / loss)


def rsi_history(closes: Sequence[Decimal], period: int = RSI_PERIOD) -> Iterator[Decimal]:
    """Return the RSI values starting with close number ``period + 1``.

    :param closes: split-adjusted closing prices, oldest first
    :param period: smoothing period in sessions
    :return: iterator over RSI values in chronological order
    """
    return (_rsi_value(gain, loss) for gain, loss in _wilder_averages(closes, period))


def rsi(closes: Sequence[Decimal], period: int = RSI_PERIOD) -> Decimal | None:
    """Wilder RSI: simple mean of the first ``period`` changes, then smoothing."""
    last = None
    for last in _wilder_averages(closes, period):
        pass
    return _rsi_value(*last) if last is not None else None


def _cluster(prices: Sequence[Decimal]) -> list[list[int]]:
    """Group indices of ascending-sorted prices: within the tolerance of the zone's lowest."""
    order = sorted(range(len(prices)), key=lambda i: prices[i])
    groups: list[list[int]] = []
    for index in order:
        if groups and prices[index] <= prices[groups[-1][0]] * (1 + ZONE_TOLERANCE):
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def swing_low_indices(closes: Sequence[Decimal]) -> list[int]:
    """Return indices of confirmed local lows using ``SWING_WINDOW``.

    A close at index ``i`` is strictly lower than the ``SWING_WINDOW`` closes
    before it and not above the ``SWING_WINDOW`` closes after it. The strict
    comparison on the left keeps a flat run from counting several times.

    :param closes: Ordered closing prices, oldest first.
    :return: Ascending list of confirmed local-low indices.
    """
    indices = []
    for i in range(SWING_WINDOW, len(closes) - SWING_WINDOW):
        value = closes[i]
        if value < min(closes[i - SWING_WINDOW:i]) and value <= min(
            closes[i + 1:i + 1 + SWING_WINDOW]
        ):
            indices.append(i)
    return indices


def swing_lows(closes: Sequence[Decimal]) -> list[Decimal]:
    """Closes lower than the ``SWING_WINDOW`` days before and not above the days after.

    The strict comparison on one side keeps a flat run from counting several times.
    """
    return [closes[i] for i in swing_low_indices(closes)]


def swing_highs(closes: Sequence[Decimal]) -> list[Decimal]:
    """Closes higher than the ``SWING_WINDOW`` days before and not below the days after.

    Mirror image of :func:`swing_lows`: the lows of the negated series.

    :param closes: ordered closing prices, oldest first
    :return: swing-high closes in chronological order
    """
    return [closes[i] for i in swing_low_indices([close.copy_negate() for close in closes])]


def swing_zones(extremes: Sequence[Decimal]) -> tuple[SwingZone, ...]:
    """Bundle swing lows or highs at most ``ZONE_TOLERANCE`` apart, ascending by price."""
    return tuple(
        SwingZone(sum((extremes[i] for i in group), Decimal(0)) / len(group), len(group))
        for group in _cluster(extremes)
    )


def support_zones(
    candidates: Sequence[SupportCandidate], current: Decimal
) -> tuple[SupportZone, ...]:
    """Bundle the candidates below ``current`` into zones, highest zone first."""
    below = [c for c in candidates if c.price < current]
    zones = [
        SupportZone(
            sum((below[i].price for i in group), Decimal(0)) / len(group),
            tuple(below[i] for i in group),
        )
        for group in _cluster([c.price for c in below])
    ]
    return tuple(sorted(zones, key=lambda zone: zone.price, reverse=True))


def next_support(zones: Sequence[SupportZone]) -> SupportZone | None:
    """Highest zone with confluence, otherwise the nearest single-method zone."""
    ordered = sorted(zones, key=lambda zone: zone.price, reverse=True)
    confirmed = [z for z in ordered if z.strength >= MIN_CONFLUENCE_STRENGTH]
    if confirmed:
        return confirmed[0]
    return ordered[0] if ordered else None


def resistance_zones(
    candidates: Sequence[ResistanceCandidate], current: Decimal
) -> tuple[ResistanceZone, ...]:
    """Bundle the candidates above ``current`` into zones, lowest zone first.

    :param candidates: resistance candidates of all methods
    :param current: current price; candidates at or below it are dropped
    :return: zones whose price is the mean of their candidates, ascending
    """
    above = [c for c in candidates if c.price > current]
    return tuple(
        ResistanceZone(
            sum((above[i].price for i in group), Decimal(0)) / len(group),
            tuple(above[i] for i in group),
        )
        for group in _cluster([c.price for c in above])
    )


def next_resistance(zones: Sequence[ResistanceZone]) -> ResistanceZone | None:
    """Lowest zone with confluence, otherwise the nearest single-method zone.

    :param zones: resistance zones above the price, in any order
    :return: the next resistance, or None without zones
    """
    ordered = sorted(zones, key=lambda zone: zone.price)
    confirmed = [z for z in ordered if z.strength >= MIN_CONFLUENCE_STRENGTH]
    if confirmed:
        return confirmed[0]
    return ordered[0] if ordered else None


def _percent_label(level: Decimal) -> str:
    text = f"{level * 100:.1f}".replace(".", ",")
    return f"{text.removesuffix(',0')} %"


def _candidates(closes, sma20, sma50, sma200, year_low, year_high):
    candidates = []
    if len(closes) >= SWING_MIN_DAYS:
        for zone in swing_zones(swing_lows(closes)):
            if zone.touches >= MIN_SWING_TOUCHES:
                candidates.append(SupportCandidate(
                    zone.price, SupportMethod.SWING_LOW,
                    f"Swing-Tief ({zone.touches} Berührungen)",
                ))
    for label, value in (("SMA20", sma20), ("SMA50", sma50), ("SMA200", sma200)):
        if value is not None:
            candidates.append(SupportCandidate(value, SupportMethod.MOVING_AVERAGE, label))
    if year_low is not None and year_high is not None and year_high > year_low:
        for level in FIBONACCI_LEVELS:
            candidates.append(SupportCandidate(
                year_high - (year_high - year_low) * level,
                SupportMethod.FIBONACCI,
                f"Fibonacci {_percent_label(level)}",
            ))
    if year_low is not None:
        candidates.append(SupportCandidate(year_low, SupportMethod.YEAR_LOW, "52-Wochen-Tief"))
    return candidates


def _resistance_candidates(closes, sma20, sma50, sma200, year_low, year_high):
    """Mirror of :func:`_candidates`; ``resistance_zones`` keeps those above the price.

    :param closes: closing prices, oldest first, last value = current price
    :param sma20: SMA20 or None
    :param sma50: SMA50 or None
    :param sma200: SMA200 or None
    :param year_low: 52-week closing low or None
    :param year_high: 52-week closing high or None
    :return: candidates of all four methods, unfiltered
    """
    candidates = []
    if len(closes) >= SWING_MIN_DAYS:
        for zone in swing_zones(swing_highs(closes)):
            if zone.touches >= MIN_SWING_TOUCHES:
                candidates.append(ResistanceCandidate(
                    zone.price, ResistanceMethod.SWING_HIGH,
                    f"Swing-Hoch ({zone.touches} Berührungen)",
                ))
    for label, value in (("SMA20", sma20), ("SMA50", sma50), ("SMA200", sma200)):
        if value is not None:
            candidates.append(ResistanceCandidate(value, ResistanceMethod.MOVING_AVERAGE, label))
    if year_low is not None and year_high is not None and year_high > year_low:
        for level in FIBONACCI_LEVELS:
            candidates.append(ResistanceCandidate(
                year_high - (year_high - year_low) * level,
                ResistanceMethod.FIBONACCI,
                f"Fibonacci {_percent_label(level)}",
            ))
    if year_high is not None:
        candidates.append(ResistanceCandidate(year_high, ResistanceMethod.YEAR_HIGH, "52-Wochen-Hoch"))
    return candidates


def _trend(closes, current, sma20, sma50, sma200, year_low):
    previous_sma200 = sma(closes, SMA_LONG, end=len(closes) - TREND_SLOPE_LOOKBACK)
    if (
        current > sma50 > sma200
        and previous_sma200 is not None
        and sma200 > previous_sma200
    ):
        return Trend.UP
    recent_low = min(closes[-BOTTOM_NO_NEW_LOW_DAYS:])
    if (
        current < sma200
        and recent_low > year_low
        and current <= year_low * (1 + BOTTOM_MAX_ABOVE_LOW)
        and current > sma20
    ):
        return Trend.BOTTOMING
    if current < sma50 < sma200:
        return Trend.DOWN
    return Trend.SIDEWAYS


def _cross(closes) -> CrossSignal | None:
    """Most recent SMA50/SMA200 crossing within the last ``CROSS_LOOKBACK`` days."""
    n = len(closes)
    signal = None
    for end in range(n - CROSS_LOOKBACK + 1, n + 1):
        before = (sma(closes, SMA_MEDIUM, end=end - 1), sma(closes, SMA_LONG, end=end - 1))
        after = (sma(closes, SMA_MEDIUM, end=end), sma(closes, SMA_LONG, end=end))
        if None in before or None in after:
            continue
        if before[0] <= before[1] and after[0] > after[1]:
            signal = CrossSignal.GOLDEN
        elif before[0] >= before[1] and after[0] < after[1]:
            signal = CrossSignal.DEATH
    return signal


def technical_signals(
    closes: Sequence[Decimal], currency: str | None = None
) -> TechnicalSignals:
    """Evaluate the closing series (oldest first, last value = current price)."""
    closes = tuple(closes)
    if not closes or closes[-1] <= 0:
        return unavailable_signals("history_unavailable", currency)
    current = closes[-1]
    sma20 = sma(closes, SMA_SHORT)
    sma50 = sma(closes, SMA_MEDIUM)
    long_enough = len(closes) >= LONG_MIN_DAYS
    sma200 = sma(closes, SMA_LONG) if long_enough else None
    year = closes[-YEAR_TRADING_DAYS:]
    year_low = min(year) if long_enough else None
    year_high = max(year) if long_enough else None

    trend = cross = high_distance = None
    long_reason = None if long_enough else INSUFFICIENT_HISTORY
    if long_enough:
        trend = _trend(closes, current, sma20, sma50, sma200, year_low)
        cross = _cross(closes)
        high_distance = (current / year_high - 1) * 100

    zones = support_zones(_candidates(closes, sma20, sma50, sma200, year_low, year_high), current)
    support = next_support(zones)
    support_reason = None
    if support is None:
        support_reason = INSUFFICIENT_HISTORY if sma20 is None else NO_SUPPORT_BELOW
    above = resistance_zones(
        _resistance_candidates(closes, sma20, sma50, sma200, year_low, year_high), current
    )
    resistance = next_resistance(above)
    resistance_reason = None
    if resistance is None:
        resistance_reason = INSUFFICIENT_HISTORY if sma20 is None else NO_RESISTANCE_ABOVE
    rsi_value = rsi(closes)
    return TechnicalSignals(
        current_price=current,
        currency=currency,
        trend=trend,
        trend_reason=long_reason,
        sma20=sma20,
        sma50=sma50,
        sma200=sma200,
        year_low=year_low,
        year_high=year_high,
        zones=zones,
        next_support=support,
        support_reason=support_reason,
        resistance_zones=above,
        next_resistance=resistance,
        resistance_reason=resistance_reason,
        rsi=rsi_value,
        rsi_reason=None if rsi_value is not None else INSUFFICIENT_HISTORY,
        high_distance_percent=high_distance,
        high_reason=long_reason,
        cross=cross,
    )
