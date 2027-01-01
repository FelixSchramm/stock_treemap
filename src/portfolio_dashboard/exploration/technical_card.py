"""Signal card of the Technik tab: ``TechnicalSignals`` of the selected stock.

No Streamlit or network imports. The close series of the analysis bundle goes
through the same ``technicals`` functions as the Depot and Watchlist columns, so
both show the same numbers for the same price series. Session-based results
(SMA200 status, 12-1 momentum, 52-week high, bottom candidate) use the bundle's
``retrieved_at`` as "now", never the wall clock.
"""

from dataclasses import replace
from decimal import Decimal

import numpy as np

from portfolio_dashboard.technicals import (
    CROSS_LOOKBACK,
    INSUFFICIENT_HISTORY,
    NO_RESISTANCE_ABOVE,
    BottomCandidateResult,
    TechnicalSignals,
    daily_sma200,
    experimental_bottom_candidate,
    high_52w_distance,
    momentum_12_1,
    technical_signals,
    unavailable_signals,
)
from portfolio_dashboard.treemap import (
    format_high_52w,
    format_momentum_12_1,
    format_percent,
    format_price,
    format_rsi,
    format_sma200,
)

from .charts import DATA_ERRORS
from .signal_card_data import CardField, SignalCardData
from .summary import NA, _reason_text, bundle_history

TIMEZONE_MISMATCH = "exchange_timezone_mismatch"
TIMEZONE_MISMATCH_NOTE = (
    "Börsenzeitzone passt nicht zum Handelsplatz; "
    "Wert kann um eine Sitzung abweichen."
)


def compute_signal_card(bundle: dict, currency: str | None = None) -> SignalCardData:
    """Prepare the card from closing prices in trading currency at retrieval time.

    :param bundle: analysis bundle of the selected company
    :param currency: confirmed trading currency, defaults to the bundle's listing currency
    :return: ordered card fields or the German warning for insufficient input
    """
    try:
        if currency is not None:
            currencies = (bundle.get("currencies") or {}) | {bundle["symbol"]: currency}
            bundle = {**bundle, "currencies": currencies}
        return SignalCardData(card_fields(bundle_signals(bundle)))
    except DATA_ERRORS:
        return SignalCardData((), reason="n. v. – Kursdaten reichen nicht für die Signalkarte.")


def _closes(bundle) -> tuple[Decimal, ...]:
    """Convert the split-adjusted closes of the selected stock to ``Decimal``.

    Non-finite values are dropped like missing closes; they never become prices.

    :param bundle: analysis bundle of the selected company
    :return: closes, oldest first
    :raises KeyError: if the bundle has no ``Close`` column for its symbol
    """
    close = bundle["prices"][bundle["symbol"]]["Close"]
    close = close.replace([np.inf, -np.inf], np.nan).dropna()
    return tuple(
        value if isinstance(value, Decimal) else Decimal(str(float(value)))
        for value in close
    )


def bundle_signals(bundle, *, sessions=None) -> TechnicalSignals:
    """Evaluate the technical signals of the bundle like the Depot does.

    :param bundle: analysis bundle of the selected company
    :param sessions: optional exchange ``SessionCalendar`` override
    :return: ``TechnicalSignals``; unavailable session results carry a reason code
    :raises KeyError: if the bundle has no ``Close`` column for its symbol
    """
    currency = (bundle.get("currencies") or {}).get(bundle["symbol"]) or None
    signals = technical_signals(_closes(bundle), currency)
    history, calendar, now, reason = bundle_history(bundle, sessions=sessions)
    if history is None:
        fixed = unavailable_signals(reason, currency)
        daily, momentum, high_52w, bottom = (
            fixed.daily_sma200,
            fixed.momentum_12_1,
            fixed.high_52w,
            fixed.bottom_candidate,
        )
    else:
        daily = daily_sma200(history, calendar, now)
        momentum = momentum_12_1(history, calendar, now)
        high_52w = high_52w_distance(history, calendar, now)
        bottom = experimental_bottom_candidate(history, calendar, now)
    return replace(
        signals,
        daily_sma200=daily,
        momentum_12_1=momentum,
        high_52w=high_52w,
        high_distance_percent=high_52w.percent,
        high_reason=high_52w.reason,
        bottom_candidate=bottom,
    )


def _missing(reason: str | None) -> str:
    """Format "n. v." with the fixed German reason.

    :param reason: stable reason code or None
    :return: text such as "n. v. (zu kurze Kurshistorie)"
    """
    return f"{NA} ({_reason_text(reason)})"


def _no_resistance(reason: str | None) -> str:
    """Text of an empty resistance field.

    A price at its high has no resistance above it; that is a finding, not a data
    gap, so it reads "n. v. – kein Widerstand über dem Kurs" instead of a reason in brackets.

    :param reason: stable reason code or None
    :return: "n. v." with the German reason
    """
    if reason == NO_RESISTANCE_ABOVE:
        return f"{NA} – {_reason_text(reason)}"
    return _missing(reason)


def _bottom_value(result: BottomCandidateResult) -> str:
    """Compact status of the experimental bottom candidate.

    :param result: evaluated bottom-candidate result
    :return: "Kandidat", "nicht erfüllt (k/3)" or "n. v." with reason
    """
    if not result.available:
        return _missing(result.reason)
    if result.is_candidate:
        return "Kandidat"
    met = sum(
        bool(flag)
        for flag in (result.drawdown_met, result.above_sma50_met, result.higher_low_met)
    )
    return f"nicht erfüllt ({met}/3)"


def card_fields(signals: TechnicalSignals) -> tuple[CardField, ...]:
    """Lay out the card: every field shows a value or "n. v." with its reason.

    :param signals: signals of one listing, see :func:`bundle_signals`
    :return: thirteen fields in display order (three per row)
    """
    currency = signals.currency
    price = signals.current_price
    short = signals.trend_reason or INSUFFICIENT_HISTORY

    def average(label, value):
        """Format one moving average and its distance from the closing price."""
        if value is None:
            return CardField(label, _missing(short), "trend", reason=short)
        detail = (
            f"Abstand des Kurses: {format_percent((price / value - 1) * 100)}"
            if price is not None and value > 0
            else None
        )
        return CardField(label, format_price(value, currency), "trend", detail)

    trend = signals.trend
    support = signals.next_support
    resistance = signals.next_resistance
    high = signals.resolved_high_52w
    if signals.cross is not None:
        cross = signals.cross.value
    elif signals.trend_reason is not None:
        cross = _missing(signals.trend_reason)  # The crossing needs the SMA200.
    else:
        cross = "keines"
    momentum = signals.momentum_12_1
    fields = (
        CardField(
            "Trend",
            trend.value if trend is not None else _missing(signals.trend_reason),
            "trend",
            f"Regel: {signals.trend_rule}" if trend is not None else None,
            reason=signals.trend_reason if trend is None else None,
        ),
        CardField(
            "Kurs",
            format_price(price, currency) if price is not None else _missing(signals.trend_reason),
            "trend",
            "letzter Schlusskurs" if price is not None else None,
            reason=signals.trend_reason if price is None else None,
        ),
        CardField(
            "RSI (14)",
            format_rsi(signals.rsi) if signals.rsi is not None else _missing(signals.rsi_reason),
            "rsi",
            reason=signals.rsi_reason if signals.rsi is None else None,
        ),
        average("SMA20", signals.sma20),
        average("SMA50", signals.sma50),
        average("SMA200", signals.sma200),
        CardField(
            "Nächste Unterstützung",
            format_price(support.price, currency) if support is not None
            else _missing(signals.support_reason),
            "unterstuetzungen",
            f"{format_percent(signals.support_distance_percent)} zum Kurs, Stärke {support.strength}"
            if support is not None else None,
            reason=signals.support_reason if support is None else None,
        ),
        CardField(
            "Nächster Widerstand",
            format_price(resistance.price, currency) if resistance is not None
            else _no_resistance(signals.resistance_reason),
            "widerstaende",
            f"{format_percent(signals.resistance_distance_percent)} zum Kurs, Stärke {resistance.strength}"
            if resistance is not None else None,
            reason=signals.resistance_reason if resistance is None else None,
        ),
        CardField(
            "Abstand zum 52-Wochen-Hoch",
            format_high_52w(high),
            "hoch-52w",
            f"Hoch {format_price(high.high_price, currency)} am {high.high_date:%d.%m.%Y}"
            if high.percent is not None
            and high.high_price is not None
            and high.high_date is not None
            else None,
            reason=high.reason if high.percent is None else None,
        ),
        CardField(
            "Golden/Death Cross", cross, "kreuzungen",
            f"SMA50 gegen SMA200, letzte {CROSS_LOOKBACK} Handelstage",
            reason=signals.trend_reason if signals.cross is None else None,
        ),
        CardField(
            "SMA200-Status", format_sma200(signals.daily_sma200), "sma200",
            reason=signals.daily_sma200.reason if signals.daily_sma200.status is None else None,
        ),
        CardField(
            "Momentum 12–1",
            format_momentum_12_1(momentum),
            "momentum",
            f"Stichtag {momentum.as_of_date:%d.%m.%Y}, jüngster Monat ausgeklammert"
            if momentum.percent is not None and momentum.as_of_date is not None else None,
            reason=momentum.reason if momentum.percent is None else None,
        ),
        CardField(
            "Boden-Kandidat",
            _bottom_value(signals.bottom_candidate),
            "boden-kandidat",
            "experimentell, keine Anlageempfehlung",
            reason=signals.bottom_candidate.reason if not signals.bottom_candidate.available else None,
        ),
    )
    mismatch = any(
        result.reason == TIMEZONE_MISMATCH
        for result in (
            signals.daily_sma200,
            signals.momentum_12_1,
            signals.resolved_high_52w,
            signals.bottom_candidate,
        )
    )
    if not mismatch:
        return fields
    return tuple(
        replace(
            field,
            detail=f"{field.detail} · {TIMEZONE_MISMATCH_NOTE}"
            if field.detail
            else TIMEZONE_MISMATCH_NOTE,
        )
        if field.reason is None and not field.value.startswith(NA)
        else field
        for field in fields
    )
