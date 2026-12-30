"""Pure price-only returns for today, week, month and year (ADR 0006).

No provider access, clock or UI. The caller injects the aware ``now`` and the
expected regular sessions of the exchange (explicit dates, no calendar library).
History and quote must share the split-adjusted, dividend-unadjusted basis of
market_data; prices are compared as given and are never adjusted again here.
Every period returns either a percent or "n. v." with a stable reason code.
"""

import calendar
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from zoneinfo import ZoneInfo

from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    PriceHistory,
    PriceObservation,
)
from portfolio_dashboard.models import QuoteUnit, ValueStatus

# Expected sessions that may lack a bar before a reference date is rejected.
MAX_MISSING_SESSIONS = 2


class PricePeriod(Enum):
    TODAY = "today"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


@dataclass(frozen=True, slots=True)
class SessionCalendar:
    """Expected regular sessions in exchange-local dates plus regular hours.

    ``early_closes`` maps a shortened trading day to its closing time; every
    other day closes at ``close_time``. Ask ``close_on`` for a given day.
    ``break_start``..``break_end`` is an optional midday break (Tokyo, Hong
    Kong): no trading, so the market is not open, but the session has not
    finished either and the morning's last price stays today's current price.
    ``first_day``..``last_day`` is the span the set is complete for. It must
    reach from the oldest period target to the local exchange date; outside it
    the result is "calendar_incomplete" instead of bridging backwards.
    """

    sessions: frozenset[date]
    open_time: time
    close_time: time
    first_day: date
    last_day: date
    break_start: time | None = None
    break_end: time | None = None
    early_closes: Mapping[date, time] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        if not all(type(day) is date for day in self.sessions):
            raise TypeError("sessions must be dates")
        if not self.open_time < self.close_time:
            raise ValueError("open_time must be before close_time")
        if not self.first_day <= self.last_day:
            raise ValueError("first_day must not be after last_day")
        if (self.break_start is None) != (self.break_end is None):
            raise ValueError("break_start and break_end must be given together")
        if self.break_start is not None and not (
            self.open_time < self.break_start < self.break_end < self.close_time
        ):
            raise ValueError("the break must lie within the regular hours")
        if not all(self.open_time < close < self.close_time for close in self.early_closes.values()):
            raise ValueError("an early close must lie within the regular hours")

    def close_on(self, day: date) -> time:
        """Closing time of the session on ``day`` (exchange-local)."""
        return self.early_closes.get(day, self.close_time)

    def in_break(self, clock: time) -> bool:
        """True during the midday break (exchange-local ``clock``)."""
        return (
            self.break_start is not None
            and self.break_start <= clock < self.break_end
        )


def session_calendar(
    sessions: Iterable[date],
    open_time: time,
    close_time: time,
    first_day: date,
    last_day: date,
    break_start: time | None = None,
    break_end: time | None = None,
    early_closes: Mapping[date, time] | None = None,
) -> SessionCalendar:
    return SessionCalendar(
        frozenset(sessions),
        open_time,
        close_time,
        first_day,
        last_day,
        break_start,
        break_end,
        dict(early_closes or {}),
    )


def session_closed_between(
    sessions: SessionCalendar, timezone: str, since: datetime, until: datetime
) -> bool:
    """True if a regular session ended after ``since`` and no later than ``until``.

    A daily history fetched at ``since`` cannot carry the final close of such a
    session: it was fetched before the close (the last bar then holds an
    intraday state, or the day's bar is still missing). Both instants must be
    aware; the close is placed in the exchange's own time zone, so DST changes
    shift its UTC instant and holidays/weekends (not in the calendar) never count.
    """
    zone = ZoneInfo(timezone)
    first = since.astimezone(zone).date()
    last = until.astimezone(zone).date()
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if day not in sessions.sessions:
            continue
        close = datetime.combine(day, sessions.close_on(day), tzinfo=zone)
        if since < close.astimezone(UTC) <= until:
            return True
    return False


def completed_sessions(sessions: SessionCalendar, local: datetime) -> Iterable[date]:
    """Yield regular sessions completed at the exchange-local time."""
    today, clock = local.date(), local.time()
    return (
        day
        for day in sessions.sessions
        if day < today or (day == today and clock >= sessions.close_on(day))
    )


def has_unexpected_newer_bar(history: PriceHistory, sessions: SessionCalendar, day: date) -> bool:
    """Return whether a later bar contradicts the supplied exchange calendar."""
    return any(
        point.session_date > day and point.session_date not in sessions.sessions
        for point in history.points
    )


@dataclass(frozen=True, slots=True)
class PeriodReturn:
    period: PricePeriod
    percent: Decimal | None = None
    reason: str | None = None  # Stable code when percent is None ("n. v.").
    market_open: bool | None = None
    current_date: date | None = None
    reference_date: date | None = None
    target_date: date | None = None
    current_price: Decimal | None = None
    reference_price: Decimal | None = None
    unit: QuoteUnit | None = None

    @property
    def available(self) -> bool:
        return self.percent is not None


def shift_months(day: date, months: int) -> date:
    """Shift ``day`` back by ``months`` calendar months, clamping to month-end.

    :param day: Starting calendar date.
    :param months: Number of calendar months to subtract.
    :return: Shifted calendar date clamped to the target month's last day.
    """
    index = day.year * 12 + day.month - 1 - months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def reference_close_at_or_before(
    target: date,
    closes: Mapping[date, Decimal],
    sessions: SessionCalendar,
) -> tuple[date | None, Decimal | None, str | None]:
    """Select the valid close at or before ``target`` under calendar and gap rules.

    :param target: Calendar target date.
    :param closes: Available closing prices keyed by expected session date.
    :param sessions: Exchange session calendar.
    :return: Tuple of ``(reference_date, close, reason)`` where ``reason`` is None on success.
    """
    if target < sessions.first_day:
        return None, None, "calendar_incomplete"
    candidates = sorted(
        (d for d in sessions.sessions if d <= target), reverse=True
    )[: MAX_MISSING_SESSIONS + 1]
    if not candidates:
        return None, None, "calendar_incomplete"
    if not any(d <= target for d in closes):
        return None, None, "insufficient_history"
    for day in candidates:
        if day in closes:
            price = closes[day]
            if not price.is_finite() or price < 0:
                return day, None, "invalid_history"
            if price == 0:
                return day, None, "zero_reference"
            return day, price, None
    return candidates[0], None, "unexpected_gap"


def _target(period: PricePeriod, current: date) -> date:
    if period is PricePeriod.WEEK:
        return current - timedelta(days=7)
    if period is PricePeriod.MONTH:
        return shift_months(current, 1)
    return shift_months(current, 12)  # 29 Feb falls back to 28 Feb.


def price_period_returns(
    history: PriceHistory,
    quote: PriceObservation | None,
    sessions: SessionCalendar,
    now: datetime,
) -> dict[PricePeriod, PeriodReturn]:
    """Return all four periods; ``now`` must be timezone-aware."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    problem = history_problem(history)
    in_session = running = current_date = today = None
    if problem is None:
        local = now.astimezone(ZoneInfo(history.exchange_timezone))
        today, clock = local.date(), local.time()
        in_session = (
            today in sessions.sessions
            and sessions.open_time <= clock < sessions.close_on(today)
        )
        # A midday break pauses trading, not the session: the quote stays current.
        running = in_session and not sessions.in_break(clock)
        closes = {
            point.session_date: point.close
            for point in history.points
            if point.session_date in sessions.sessions
        }
        current_date = current = None
        if not sessions.first_day <= today <= sessions.last_day:
            problem = "calendar_incomplete"
        elif in_session:
            current_date, current, problem = _live_quote(
                history, quote, sessions, local
            )
        else:
            current_date = max(completed_sessions(sessions, local), default=None)
            current = closes.get(current_date)
            if current_date is None:
                problem = "calendar_incomplete"
            elif current is None:
                problem = "missing_current_close"
        if problem is None and has_unexpected_newer_bar(history, sessions, current_date):
            problem = "calendar_incomplete"
    if problem == "stale_quote":
        today_result = PeriodReturn(
            PricePeriod.TODAY,
            reason=problem,
            market_open=running,
            current_date=today,
            unit=history.unit,
        )
        # Only "Heute" depends on today's quote; reuse the last completed close
        # before the running session for the longer periods, as before the open.
        last_date = max(completed_sessions(sessions, local), default=None)
        last_close = closes.get(last_date)
        if last_date is None:
            fallback_problem = "calendar_incomplete"
        elif last_close is None:
            fallback_problem = "missing_current_close"
        elif has_unexpected_newer_bar(history, sessions, last_date):
            fallback_problem = "calendar_incomplete"
        else:
            fallback_problem = None
        longer = (PricePeriod.WEEK, PricePeriod.MONTH, PricePeriod.YEAR)
        if fallback_problem is not None:
            known = fallback_problem != "calendar_incomplete"
            others = {
                period: PeriodReturn(
                    period,
                    reason=fallback_problem,
                    market_open=running if known else None,
                    current_date=last_date if known else None,
                    unit=history.unit,
                )
                for period in longer
            }
        else:
            others = {
                period: _period(
                    period, history.unit, running, last_date, last_close, closes, sessions
                )
                for period in longer
            }
        return {PricePeriod.TODAY: today_result, **others}
    if problem is not None:
        # Keep the dates that are known: the expected session and its state.
        known = problem != "calendar_incomplete"
        shown = current_date or (today if in_session and known else None)
        return {
            period: PeriodReturn(
                period,
                reason=problem,
                market_open=running if known else None,
                current_date=shown if known else None,
                unit=history.unit,
            )
            for period in PricePeriod
        }
    return {
        period: _period(
            period, history.unit, running, current_date, current, closes, sessions
        )
        for period in PricePeriod
    }


def history_problem(history: PriceHistory) -> str | None:
    """Return the reason a history cannot be used for price comparisons."""
    if history.status is not ValueStatus.AVAILABLE or not history.points:
        return "history_unavailable"
    if history.adjustment_basis is not AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE:
        return "unknown_adjustment_basis"
    if history.unit is None or history.exchange_timezone is None:
        return "history_unavailable"
    return None


def _live_quote(history, quote, sessions, local):
    if (
        quote is None
        or quote.valuation.status is not ValueStatus.AVAILABLE
        or quote.valuation.price is None
    ):
        return None, None, "missing_quote"
    if quote.adjustment_basis is not history.adjustment_basis:
        return None, None, "unknown_adjustment_basis"
    if quote.valuation.unit != history.unit:
        return None, None, "unit_mismatch"
    observed = quote.valuation.provenance.observed_at
    if observed is None:
        return None, None, "missing_quote_time"
    observed = observed.astimezone(local.tzinfo)
    # Compare against the quote's own retrieval time, not the run start, so a
    # fresh quote fetched later in the same run is not rejected as future data.
    retrieved = quote.valuation.provenance.retrieved_at
    # A quote left from a previous session is not today's running price.
    if (
        observed.date() != local.date()
        or not sessions.open_time <= observed.time() < sessions.close_on(local.date())
        or observed > retrieved
    ):
        return None, None, "stale_quote"
    return observed.date(), quote.valuation.price, None


def price_change_percent(current: Decimal, reference: Decimal) -> Decimal:
    """Return the percentage change against a nonzero reference close."""
    return (current - reference) / reference * 100


def _period(period, unit, running, current_date, current, closes, sessions):
    def result(reason=None, *, reference_date=None, reference=None, target=None):
        percent = None
        if reason is None:
            percent = price_change_percent(current, reference)
        return PeriodReturn(
            period,
            percent,
            reason,
            running,
            current_date,
            reference_date,
            target,
            current,
            reference,
            unit,
        )

    if period is PricePeriod.TODAY:
        target = max((d for d in sessions.sessions if d < current_date), default=None)
        if target is None:
            return result("calendar_incomplete", target=target)
        if target in closes:
            if closes[target] == 0:
                return result("zero_reference", reference_date=target, target=target)
            return result(reference_date=target, reference=closes[target], target=target)
        return result("missing_reference_close", reference_date=target, target=target)

    target = _target(period, current_date)
    reference_date, reference, reason = reference_close_at_or_before(
        target, closes, sessions
    )
    return result(reason, reference_date=reference_date, reference=reference, target=target)
