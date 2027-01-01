"""Key figures and one-line takeaways for the analysis page.

No network or Streamlit imports. Fundamental figures reuse ``charts.build`` so
the KPI tiles apply exactly the same currency, listing and data checks as the
corresponding topic charts; a failed check shows "n. v." with its reason.
"""

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from portfolio_dashboard.local_source import venue_calendar
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
)
from portfolio_dashboard.models import (
    Provenance,
    QuoteUnit,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.technicals import (
    INSUFFICIENT_HISTORY,
    High52wResult,
    high_52w_distance,
)
from portfolio_dashboard.treemap import _MARKET_FAILURE_LABELS, _TECH_REASON_LABELS
from portfolio_dashboard.watchlist_sheet import EXCHANGES

from .calculations import dividend_yield
from .charts import DATA_ERRORS, GENERIC_FAILURE, TITLES, AnalysisUnavailable, build
from .data import currency_code, dates
from .key_figures_data import NA, KeyFigure, KeyFiguresData

# Statement series have at most a few dozen points; daily prices have hundreds.
PERIODIC_MAX_POINTS = 40
# Main series would show only one side (insider purchases without sales).
NOTE_ONLY = {TITLES[17]}


def number(value, places=1, sign=False):
    """Format a float in German notation.

    :param value: number to format
    :param places: decimal places
    :param sign: prefix positive values with "+"
    :return: formatted text, e.g. "1.234,5" or "+2,0"
    """
    text = f"{value:{'+' if sign else ''},.{places}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".").replace("-", "−")


def delta(value, unit):
    """Format a metric delta; Streamlit colors it only with an ASCII minus.

    :param value: signed change
    :param unit: unit suffix, e.g. "%" or "Pp."
    :return: text such as "+1,2 %" or "-0,4 Pp."
    """
    return f"{number(value, sign=True).replace('−', '-')} {unit}"


def _last(series):
    """Return the last observation if present, never an older one.

    :param series: chronological values
    :return: last value or None when missing
    """
    series = series.replace([np.inf, -np.inf], np.nan)
    if series.empty or pd.isna(series.iloc[-1]):
        return None
    return float(series.iloc[-1])


def _unavailable(label, help_text, reason):
    """Build an "n. v." tile of a fundamental figure.

    :param label: tile label
    :param help_text: definition of the figure
    :param reason: cause, or ``NA`` if there is none to name
    :return: KeyFigure whose ``help`` is the definition with the cause behind it
    """
    return KeyFigure(
        label,
        help=f"{help_text} {reason}",
        reason=_reason_text(None) if reason == NA else reason,
    )


def _periodic(bundle, topic, panel, column, label, unit, help_text, missing):
    """Build a fundamental tile from the latest period of a topic panel.

    The latest period of the unfiltered series counts: if the topic marks it
    invalid (NaN, e.g. negative TTM EPS or a pre-tax loss), the tile shows
    "n. v." instead of falling back to an older value.

    :param bundle: analysis bundle
    :param topic: topic number in ``charts.TITLES``
    :param panel: panel index within the topic
    :param column: data column of the panel
    :param label: tile label
    :param unit: unit suffix of the value
    :param help_text: explanation shown in the tooltip
    :param missing: reason shown when the latest period has no valid value
    :return: KeyFigure, "n. v." with reason on failed checks
    """
    try:
        raw = build(topic, bundle).panels[panel].data[column]
    except IndexError:
        # A topic omits a panel in which no period has a value.
        return _unavailable(label, help_text, missing)
    except DATA_ERRORS as exc:
        reason = str(exc) if isinstance(exc, AnalysisUnavailable) and str(exc) != GENERIC_FAILURE else NA
        return _unavailable(label, help_text, reason)
    raw = raw.replace([np.inf, -np.inf], np.nan)
    if raw.empty:
        return KeyFigure(label, help=help_text, reason=_reason_text(None))
    stamp = raw.index[-1]
    if pd.isna(raw.iloc[-1]):
        return _unavailable(label, help_text, f"Stand {stamp:%d.%m.%Y}: {missing}")
    value = float(raw.iloc[-1])
    change = None
    # Only the directly preceding period is a valid comparison.
    if len(raw) > 1 and unit == "%" and not pd.isna(raw.iloc[-2]):
        change = delta(value - float(raw.iloc[-2]), "Pp.")
    chart = [float(x) for x in raw.dropna().tail(PERIODIC_MAX_POINTS)]
    return KeyFigure(
        label,
        f"{number(value)} {unit}".strip(),
        change,
        chart if len(chart) > 1 else None,
        "bar" if len(chart) <= PERIODIC_MAX_POINTS // 4 else "line",
        f"{help_text} Stand {stamp:%d.%m.%Y}.",
    )


def _format_high_percent(percent: Decimal) -> str:
    """Format a Decimal distance percentage in German notation without ``-0,00``.

    :param percent: Distance percentage to format.
    :return: German percentage string with two decimal places.
    """
    rounded = percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    if rounded == 0:
        rounded = Decimal("0.00")
    return f"{number(float(rounded), 2)} %"


def _reason_text(code: str | None) -> str:
    """Translate a technical reason code to a fixed German description.

    :param code: Stable reason code or None.
    :return: German description; unknown codes are never echoed.
    """
    if not code:
        return "Grund nicht verfügbar"
    return _TECH_REASON_LABELS.get(code) or _MARKET_FAILURE_LABELS.get(
        code, "Grund nicht verfügbar"
    )


def high_52w_from_bundle(bundle, *, sessions=None, now: datetime | None = None) -> High52wResult:
    """Evaluate the unified 52-week closing high distance for an analysis bundle.

    :param bundle: Analysis bundle of the selected company.
    :param sessions: Optional exchange ``SessionCalendar`` override for deterministic tests.
    :param now: Optional aware evaluation timestamp; defaults to ``bundle["retrieved_at"]``.
    :return: ``High52wResult`` using the shared completed-session 52-week rule.
    """
    result, _, _ = _evaluate_high_52w(bundle, sessions=sessions, now=now)
    return result


def bundle_history(bundle, *, sessions=None, now: datetime | None = None):
    """Build the session-based ``PriceHistory`` and exchange calendar of a bundle.

    Shared by the 52-week KPI tile and the Technik signal card so both evaluate
    the same series with the same calendar and the same "now".

    :param bundle: Analysis bundle of the selected company.
    :param sessions: Optional exchange ``SessionCalendar`` override.
    :param now: Optional aware evaluation timestamp; defaults to ``bundle["retrieved_at"]``.
    :return: ``(history, calendar, eval_time, reason)``; ``history`` is None and
        ``reason`` a stable reason code when the series cannot be evaluated by session.
    """
    symbol = bundle["symbol"]
    currency = (bundle.get("currencies") or {}).get(symbol) or ""
    raw_stamp = bundle.get("retrieved_at")
    retrieved_at: datetime | None = None
    if raw_stamp is not None:
        if not isinstance(raw_stamp, str):
            return None, None, None, "calendar_incomplete"
        try:
            retrieved_at = datetime.fromisoformat(raw_stamp)
        except ValueError:
            return None, None, None, "calendar_incomplete"
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            return None, None, None, "calendar_incomplete"
    eval_time = now if now is not None else retrieved_at
    if eval_time is None or eval_time.tzinfo is None or eval_time.utcoffset() is None:
        return None, None, None, "calendar_incomplete"
    provenance_time = retrieved_at if retrieved_at is not None else eval_time

    exchange = bundle.get("exchange")
    exchange_info = EXCHANGES.get(exchange) if isinstance(exchange, str) else None
    info_tz = (bundle.get("info") or {}).get("exchangeTimezoneName")
    if exchange_info is not None:
        tz_name = exchange_info[0]
        if isinstance(info_tz, str) and info_tz and info_tz != tz_name:
            return None, None, None, "exchange_timezone_mismatch"
    elif isinstance(info_tz, str) and info_tz and sessions is not None:
        tz_name = info_tz
    elif sessions is not None:
        tz_name = "UTC"
    else:
        return None, None, None, "calendar_incomplete"

    calendar = (
        sessions
        if sessions is not None
        else venue_calendar(exchange, eval_time.astimezone(ZoneInfo(tz_name)).date())
    )
    if calendar is None:
        return None, None, None, "calendar_incomplete"

    frame = (bundle.get("prices") or {}).get(symbol)
    if frame is None or "Close" not in frame:
        return None, None, None, "history_unavailable"
    points: list[HistoryPoint] = []
    for idx, raw_val in frame["Close"].items():
        if isinstance(raw_val, Decimal):
            dec_val = raw_val
        elif pd.isna(raw_val):
            dec_val = Decimal("NaN")
        else:
            dec_val = Decimal(str(float(raw_val)))
        points.append(HistoryPoint(pd.Timestamp(idx).date(), dec_val, Decimal(0)))
    unit = QuoteUnit(currency, Decimal(1)) if currency else None
    history = PriceHistory(
        status=ValueStatus.AVAILABLE if points else ValueStatus.MISSING,
        provenance=Provenance(ValuationSource.PROVIDER, provenance_time, provider="yfinance"),
        unit=unit,
        exchange_timezone=tz_name,
        adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        points=tuple(points),
    )
    return history, calendar, eval_time, None


def _evaluate_high_52w(bundle, *, sessions=None, now: datetime | None = None):
    """Run ``high_52w_distance`` on the bundle's close series and return series context.

    :param bundle: Analysis bundle of the selected company.
    :param sessions: Optional exchange ``SessionCalendar`` override.
    :param now: Optional aware evaluation timestamp.
    :return: Tuple of ``(High52wResult, calendar_or_none, close_points)``.
    """
    currency = (bundle.get("currencies") or {}).get(bundle["symbol"]) or ""
    history, calendar, eval_time, reason = bundle_history(bundle, sessions=sessions, now=now)
    if history is None:
        return High52wResult(reason=reason, currency=currency or None), None, ()
    return high_52w_distance(history, calendar, eval_time), calendar, history.points


def _high_52w_figure(bundle, currency: str, *, sessions=None, now: datetime | None = None) -> KeyFigure:
    """Build the "Abstand zum Hoch" KPI tile using the unified 52-week closing rule.

    Shorter histories without internal gaps are labelled with their actual start date
    and never presented as a 52-week value; any gap or missing close yields "n. v.".

    :param bundle: Analysis bundle of the selected company.
    :param currency: Trading currency code or empty string.
    :param sessions: Optional exchange ``SessionCalendar`` override.
    :param now: Optional aware evaluation timestamp.
    :return: ``KeyFigure`` for the distance-to-high tile.
    """
    result, calendar, points = _evaluate_high_52w(bundle, sessions=sessions, now=now)
    if result.percent is not None and calendar is not None:
        closes = {
            point.session_date: point.close
            for point in points
            if point.session_date in calendar.sessions
            and result.window_start <= point.session_date <= result.as_of_date
        }
        ordered_days = sorted(closes)
        series = pd.Series([float(closes[d]) for d in ordered_days], index=ordered_days)
        distance = (series / series.cummax() - 1) * 100
        high_text = f"{number(float(result.high_price), 2)} {currency}".strip()
        return KeyFigure(
            "Abstand zum Hoch",
            _format_high_percent(result.percent),
            None,
            [float(x) for x in distance] if len(distance) > 1 else None,
            "area",
            f"Abstand zum höchsten splitbereinigten Schlusskurs der letzten 52 Kalenderwochen "
            f"({high_text} am {result.high_date:%d.%m.%Y}, Stand {result.as_of_date:%d.%m.%Y}); "
            "Kurve: Abstand zum jeweils bisherigen Hoch.",
        )

    if (
        result.reason == INSUFFICIENT_HISTORY
        and calendar is not None
        and result.actual_start_date is not None
        and result.as_of_date is not None
    ):
        expected_short = tuple(
            sorted(
                day
                for day in calendar.sessions
                if result.actual_start_date <= day <= result.as_of_date
            )
        )
        short_closes = {
            point.session_date: point.close
            for point in points
            if point.session_date in calendar.sessions
            and result.actual_start_date <= point.session_date <= result.as_of_date
        }
        if expected_short and all(
            day in short_closes and short_closes[day].is_finite() and short_closes[day] > 0
            for day in expected_short
        ):
            high_date = expected_short[0]
            high_price = short_closes[high_date]
            for day in expected_short[1:]:
                if short_closes[day] > high_price:
                    high_price = short_closes[day]
                    high_date = day
            current_close = short_closes[result.as_of_date]
            short_percent = (
                Decimal(0)
                if current_close == high_price
                else (current_close / high_price - Decimal(1)) * Decimal(100)
            )
            series = pd.Series(
                [float(short_closes[d]) for d in expected_short], index=expected_short
            )
            distance = (series / series.cummax() - 1) * 100
            high_text = f"{number(float(high_price), 2)} {currency}".strip()
            return KeyFigure(
                f"Abstand zum Hoch · seit {result.actual_start_date:%d.%m.%Y}",
                _format_high_percent(short_percent),
                None,
                [float(x) for x in distance] if len(distance) > 1 else None,
                "area",
                f"Abstand zum höchsten splitbereinigten Schlusskurs seit "
                f"{result.actual_start_date:%d.%m.%Y} ({high_text} am {high_date:%d.%m.%Y}, "
                f"Stand {result.as_of_date:%d.%m.%Y}; kürzere Historie); "
                "Kurve: Abstand zum jeweils bisherigen Hoch.",
            )
        return KeyFigure(
            "Abstand zum Hoch",
            NA,
            None,
            None,
            "area",
            "Abstand zum höchsten splitbereinigten Schlusskurs: "
            f"{NA} ({_reason_text('unexpected_gap')}).",
            _reason_text("unexpected_gap"),
        )

    return KeyFigure(
        "Abstand zum Hoch",
        NA,
        None,
        None,
        "area",
        "Abstand zum höchsten splitbereinigten Schlusskurs der letzten 52 Kalenderwochen: "
        f"{NA} ({_reason_text(result.reason)}).",
        _reason_text(result.reason),
    )


def key_figures(bundle, *, sessions=None, now: datetime | None = None):
    """Build the KPI row: price, distance to high, P/E, FCF margin, ROIC, yield.

    :param bundle: analysis bundle of the selected company
    :param sessions: optional exchange ``SessionCalendar`` override
    :param now: optional aware evaluation timestamp
    :return: list of six KeyFigure tiles
    """
    symbol = bundle["symbol"]
    currency = bundle["currencies"].get(symbol) or ""
    close = bundle["prices"][symbol].Close.dropna()
    end = close.index[-1]
    year_ago = end - pd.DateOffset(years=1)
    year = close.loc[year_ago:]
    # Shorter histories are labelled with their real start, not as one year.
    full_year = close.index[0] <= year_ago
    span = "1 Jahr" if full_year else f"seit {year.index[0]:%d.%m.%Y}"
    change = (year.iloc[-1] / year.iloc[0] - 1) * 100 if year.iloc[0] > 0 else None
    price = KeyFigure(
        f"Kurs in {currency} · {span}" if currency else f"Kurs · {span}",
        number(year.iloc[-1], 2),
        None if change is None else delta(change, "%"),
        [float(x) for x in year],
        "area",
        f"Letzter Schlusskurs am {end:%d.%m.%Y} in Handelswährung, splitbereinigt, "
        f"nicht dividendenbereinigt; Veränderung {'über ein Jahr' if full_year else span} "
        "ohne Dividenden.",
    )
    drawdown = _high_52w_figure(bundle, currency, sessions=sessions, now=now)
    return [
        price,
        drawdown,
        _periodic(
            bundle,
            12,
            0,
            "KGV",
            "KGV",
            "×",
            "Kurs / Summe der vier zuletzt veröffentlichten Quartals-EPS "
            "(wie Thema „Historisches KGV“).",
            "Die Summe der letzten vier Quartals-EPS ist negativ oder unvollständig.",
        ),
        _periodic(
            bundle,
            9,
            1,
            "Free Cashflow",
            "FCF-Marge",
            "%",
            "Free Cashflow / Umsatz des letzten Geschäftsjahres "
            "(wie Thema „Cashflow und Investitionen“).",
            "Umsatz oder Cashflow-Positionen fehlen für diese Periode, oder der Umsatz "
            "ist nicht positiv.",
        ),
        _periodic(
            bundle,
            21,
            0,
            "ROIC",
            "ROIC",
            "%",
            "NOPAT / mittleres investiertes Kapital des letzten Geschäftsjahres "
            "(wie Thema „Kapitalrendite“).",
            "Nicht berechenbar, z. B. Vorsteuerverlust, ungewöhnliche Steuerquote "
            "oder fehlendes investiertes Kapital.",
        ),
        _dividend(bundle),
    ]


def compute_key_figures(bundle) -> KeyFiguresData:
    """Prepare the analysis header, including the caption for missing prices."""
    try:
        return KeyFiguresData(tuple(key_figures(bundle)))
    except DATA_ERRORS:
        return KeyFiguresData((), "Kennzahlen: n. v. – Kursdaten reichen nicht für die Kopfzeile.")


def _dividend(bundle):
    """Dividend yield over the prior twelve months, as in topic 14.

    Computed directly from ex-dividends and closes so that missing payout-ratio
    inputs (topic 14, panel 3) do not hide a computable yield.

    :param bundle: analysis bundle
    :return: KeyFigure
    """
    label = "Dividendenrendite"
    help_text = "Ex-Dividenden der letzten zwölf Monate / Kurs (wie Thema „Dividende und Deckung“)."
    try:
        if currency_code(bundle.get("info", {}).get("financialCurrency")) is None:
            raise AnalysisUnavailable(
                "n. v. – Berichtswährung fehlt in den Yahoo-Metadaten."
            )
        payouts = dates(bundle["dividends"])
        close = bundle["prices"][bundle["symbol"]].Close.tail(1260)
        if close.dropna().empty:
            raise AnalysisUnavailable("Kurse fehlen.")
        if payouts.dropna().empty:
            return KeyFigure(
                label,
                "keine",
                help=f"{help_text} Yahoo meldet keine Ex-Dividenden für dieses Unternehmen.",
            )
        series = dividend_yield(payouts, close).replace([np.inf, -np.inf], np.nan)
    except DATA_ERRORS as exc:
        return _unavailable(label, help_text, str(exc) if isinstance(exc, AnalysisUnavailable) else NA)
    value = _last(series)
    if value is None:
        return KeyFigure(label, help=help_text, reason=_reason_text(None))
    chart = [float(x) for x in series.dropna().tail(260)]
    return KeyFigure(
        label,
        f"{number(value, 2)} %",
        None,
        chart if len(chart) > 1 else None,
        "line",
        f"{help_text} Stand {series.index[-1]:%d.%m.%Y}; Kurve: ein Jahr.",
    )


def note_sentence(note):
    """First sentence of a topic note, skipping the reporting-currency prefix.

    :param note: ``Analysis.note``
    :return: one sentence or empty text
    """
    for sentence in note.split(". "):
        sentence = sentence.strip().rstrip(".")
        if sentence and not sentence.startswith("Berichtswährung"):
            return sentence + "."
    return ""


def _main_column(data, focus):
    """Prefer the selected company's column, then a close price, then the first.

    :param data: panel data
    :param focus: labels identifying the selected company
    :return: column label
    """
    for label in (*focus, "Close"):
        if label in data.columns:
            return label
    return data.columns[0]


def _is_periodic(series):
    """Statement-like series: observations at least about a month apart.

    :param series: dated values without gaps
    :return: True for monthly or sparser data, False for daily prices
    """
    if len(series) < 2:
        return True
    return series.index.to_series().diff().median() >= pd.Timedelta(days=25)


def _amount_places(value):
    """Two decimals for small amounts (e.g. 0,24 USD dividend), else one.

    :param value: amount to format
    :return: decimal places
    """
    return 2 if abs(value) < 10 else 1


def headline(analysis, focus=()):
    """Summarize the main series of an analysis in one German sentence.

    Uses the first chart panel on a date axis: last value with date and the
    change to the previous observation (statements, named with its date) or over
    the shown range (daily series). Without a dated, unit-labelled series, or
    for topics whose main series would be one-sided, the topic note is used.

    :param analysis: ``theme_data.Analysis``
    :param focus: symbol and name of the selected company
    :return: one-line takeaway
    """
    if analysis.takeaway:
        return analysis.takeaway
    fallback = note_sentence(analysis.note)
    if analysis.title in NOTE_ONLY:
        return fallback
    panel = next((p for p in analysis.panels if p.figure is not None), None)
    if panel is None or panel.data.empty or not panel.figure.data:
        return fallback
    axis = pd.Index(
        panel.figure.data[0].x if panel.figure.data[0].x is not None else []
    )
    dated = isinstance(panel.data.index, pd.DatetimeIndex)
    if not dated or not pd.api.types.is_datetime64_any_dtype(axis):
        return fallback
    # The y-axis title carries the reporting currency after build()'s USD swap.
    unit = panel.figure.layout.yaxis.title.text or ""
    if not unit:
        return fallback
    column = _main_column(panel.data, focus)
    series = panel.data[column].replace([np.inf, -np.inf], np.nan).dropna()
    if series.empty:
        return fallback
    label = "Schlusskurs" if column == "Close" else column
    last, stamp = float(series.iloc[-1]), series.index[-1]
    periodic = _is_periodic(series)
    relative = unit.startswith("%") or unit == "×"
    places = 1 if relative else (_amount_places(last) if periodic else 2)
    if unit == "Start = 100":
        return f"{label}: aus 100 wurden {number(last)} ({stamp:%d.%m.%Y})."
    text = f"{label} zuletzt {number(last, places)} {unit} ({stamp:%d.%m.%Y})"
    if len(series) < 2:
        return text + "."
    # Periodic comparisons name the compared date: gaps stay visible.
    first = float(series.iloc[-2] if periodic else series.iloc[0])
    before = series.index[-2]
    if relative:
        if periodic:
            return text + f", am {before:%d.%m.%Y} {number(first, places)} {unit}."
        low, high = number(series.min(), places), number(series.max(), places)
        return text + f", Spanne {low} bis {high} {unit}."
    if first <= 0 or last <= 0:
        return text + "."
    change = number((last / first - 1) * 100, sign=True)
    scope = f"ggü. {before:%d.%m.%Y}" if periodic else "im gezeigten Zeitraum"
    return text + f", {change} % {scope}."
