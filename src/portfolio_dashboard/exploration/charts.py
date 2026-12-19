"""Native Plotly port of Financial Pipeline V4's 29 analysis themes.

No network or Streamlit imports. Missing resources invalidate only their topic.
"""

from decimal import Decimal

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from portfolio_dashboard import edgar
from portfolio_dashboard.design import (
    COLORS,
    DARK,
    DOWN,
    UP,
    VALUE_COLORS,
    style_figure,
)
from portfolio_dashboard.technicals import (
    INSUFFICIENT_HISTORY,
    RSI_OVERBOUGHT,
    RSI_OVERSOLD,
    RSI_PERIOD,
    CrossSignal,
    TechnicalSignals,
    technical_signals,
)
from portfolio_dashboard.treemap import (
    _TECH_REASON_LABELS,
    _german,
    format_percent,
    format_price,
    format_rsi,
)

from .calculations import (
    ATR_PERIOD,
    ATR_STOP_FACTOR,
    BOLLINGER_PERIOD,
    RELATIVE_VOLUME_PERIOD,
    SQUEEZE_PERIOD,
    VOLUME_PROFILE_SESSIONS,
    VolumeProfileUnavailable,
    atr_frame,
    bollinger_frame,
    dividend_yield,
    drawdown,
    equity_value,
    implied_growth,
    implied_target_fcf,
    macd_frame,
    monthly_returns,
    on_balance_volume,
    positive_observations,
    relative_strength,
    relative_volume,
    roic,
    rsi_series,
    support_band_bounds,
    trailing_four,
    trend_moving_averages,
    valid_calls,
    volume_profile,
)
from .data import currency_code, dates, prices, statement
from .theme_data import (
    Analysis,
    AnalysisUnavailable,
    HLine,
    Panel,
    ThemeData,
    render_theme,
)

DATA_ERRORS = (
    KeyError,
    ValueError,
    IndexError,
    TypeError,
    AttributeError,
    ZeroDivisionError,
)
GENERIC_FAILURE = (
    "n. v. – Yahoo liefert für diese Analyse keine ausreichenden oder zueinander "
    "passenden Daten. Fehlende Zahlen werden nicht ersetzt."
)

TECHNIK_AREA = "Technik"
FUNDAMENTAL_AREA = "Fundamental"
SENTIMENT_AREA = "Sentiment"
VALUATION_AREA = "Innerer Wert"
SIGNAL_AREA = "Signale"
FILINGS_AREA = "Meldungen"
SEC_EVENTS_TOPIC = 39

TAB_GROUPS = {
    TECHNIK_AREA: {
        SIGNAL_AREA: (),
        "Trend & Marken": (30,),
        "Momentum": (31, 32, 33),
        "Volatilität": (34, 35),
        "Volumen": (4, 36, 37, 38),
        "Rendite & Risiko": (1, 5, 6, 7, 8, 13),
    },
    FUNDAMENTAL_AREA: {
        "Geschäft": (10, 9, 3, 29, 22, 28),
        "Kapital & Bilanz": (20, 21, 23, 24, 14),
        "Bewertung": (26, 12, 27),
        FILINGS_AREA: (SEC_EVENTS_TOPIC,),
        VALUATION_AREA: (),
    },
    SENTIMENT_AREA: {
        "Analysten": (15, 16, 25),
        "Ergebnisse & Erwartungen": (2, 11),
        "Eigentümer & Insider": (18, 17),
        "Optionen": (19,),
    },
}
TITLES = {
    1: "Kurs in Euro",
    2: "Kurs und Quartalsergebnisse",
    3: "Cashflow je Quartal",
    4: "Kerzen und Volumen",
    5: "Was wurde aus 100?",
    6: "Monatsrenditen",
    7: "Verlust seit dem Hoch",
    8: "Rendite und Kursrisiko",
    9: "Cashflow und Investitionen",
    10: "Wachstum und Margen",
    11: "Reaktion auf Quartalszahlen",
    12: "Historisches KGV",
    13: "Vergleich mit dem Markt",
    14: "Dividende und Deckung",
    15: "Analysten-Konsens",
    16: "Kurszieländerungen",
    17: "Insider-Transaktionen",
    18: "Institutionelle Eigentümer",
    19: "Optionsvolatilität",
    20: "Bilanz und Zinsdeckung",
    21: "Kapitalrendite",
    22: "Gewinnqualität",
    23: "Kapitalverwendung",
    24: "Entwicklung je Aktie",
    25: "Schätzungen und Revisionen",
    26: "Bewertungsmultiplikatoren",
    27: "Reverse DCF",
    28: "Geschäftsmodell und Segmente",
    29: "Cashflow-Überleitung",
    30: "Trend und Unterstützungen",
    31: "RSI (14)",
    32: "MACD (12/26/9)",
    33: "Relative Stärke zum S&P 500",
    34: "Bollinger-Bänder (20, 2)",
    35: "ATR (14) und Stop-Abstand",
    36: "Relatives Volumen",
    37: "On-Balance-Volume (OBV)",
    38: "Volumenprofil",
    SEC_EVENTS_TOPIC: "Meldungen (SEC)",
}
CF = ["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow"]
CF_NAMES = dict(zip(CF, ["Operativer CF", "Cash-Capex", "Free Cashflow"]))
CASH_NOTE = "CFO − absoluter Cash-Capex = FCF. Berichtete Geschäftsjahresperioden; Cash-Capex trennt Erhaltungs- und Wachstumsinvestitionen nicht."
# Topics in reporting currency; their note names it.
BUSINESS_TOPICS = {3, 9, 10, 20, 21, 22, 23, 24, 25, 27, 29}
# Topics computed as ThemeData and drawn by render_theme; the others still draw
# their own figures in build (#216, #217, #218) or are comparison topics (#209).
DATA_THEMES = frozenset({1, 3, 9, 10, 12, 14, 15, 16, 17, 18, 20, 21, 22, 24, 25, 26, 28})


def cash(bundle, quarterly=False):
    frame = statement(bundle, "quarter_cash" if quarterly else "cash", CF).dropna()
    if frame.empty:
        raise AnalysisUnavailable("Cashflow-Positionen fehlen.")
    frame["Capital Expenditure"] = frame["Capital Expenditure"].abs()
    if not np.allclose(frame[CF[0]] - frame[CF[1]], frame[CF[2]], rtol=0.002, atol=1e6):
        raise AnalysisUnavailable(
            "Anbieter-FCF passt nicht zu operativem CF minus Cash-Capex."
        )
    return frame


def pe_series(bundle):
    symbol = bundle["symbol"]
    eps = dates(bundle["earnings"].dropna(subset=["Reported EPS"]))["Reported EPS"]
    eps = eps[~eps.index.duplicated()]
    consecutive = (
        eps.index.to_series().diff().dt.days.between(60, 130).rolling(3).sum().eq(3)
    )
    ttm = eps.rolling(4).sum().where(consecutive)
    ttm.index += pd.Timedelta(days=1)
    close = bundle["prices"][symbol].Close
    # Reindex with method keeps explicit missing EPS windows missing.
    known = ttm.reindex(close.index, method="ffill")
    return (close / known.where(known > 0)).rename("KGV")


def comparison_window(bundle, currency, total, months):
    history = prices(bundle, currency=currency, total=total)
    common = history.dropna()
    if len(common) < 2:
        raise AnalysisUnavailable("Keine gemeinsamen Vergleichstage.")
    end = common.index[-1]
    common = common.loc[end - pd.DateOffset(months=months) : end]
    if len(common) < 2:
        raise AnalysisUnavailable("Zu wenige Kurse im Vergleichszeitraum.")
    return history.loc[:end], common.index[0], end


def _trend_takeaway(signals: TechnicalSignals) -> str:
    """Format trend classification, next support and next resistance in one German sentence.

    :param signals: technical signals of the selected listing
    :return: one-sentence takeaway for the trend-and-supports card
    """
    if signals.trend is not None:
        trend_part = f"Trend: {signals.trend.value}"
    elif signals.trend_reason == INSUFFICIENT_HISTORY:
        trend_part = "Trend: n. v. (SMA200 n. v. – weniger als 200 Handelstage)"
    else:
        reason = _TECH_REASON_LABELS.get(signals.trend_reason or "", "Grund nicht verfügbar")
        trend_part = f"Trend: n. v. ({reason})"
    if signals.next_support is not None:
        price_text = format_price(signals.next_support.price, signals.currency)
        dist_text = format_percent(signals.support_distance_percent)
        support_part = (
            f"nächste Unterstützung bei {price_text} "
            f"({dist_text}, Stärke {signals.next_support.strength})"
        )
    else:
        reason = _TECH_REASON_LABELS.get(signals.support_reason or "", "Grund nicht verfügbar")
        support_part = f"nächste Unterstützung: n. v. ({reason})"
    if signals.next_resistance is not None:
        price_text = format_price(signals.next_resistance.price, signals.currency)
        dist_text = format_percent(signals.resistance_distance_percent)
        resistance_part = (
            f"nächster Widerstand bei {price_text} "
            f"({dist_text}, Stärke {signals.next_resistance.strength})"
        )
    else:
        reason = _TECH_REASON_LABELS.get(signals.resistance_reason or "", "Grund nicht verfügbar")
        resistance_part = f"nächster Widerstand: n. v. ({reason})"
    return f"{trend_part}; {support_part}; {resistance_part}."


def _build_trend_and_supports(
    analysis: Analysis, bundle: dict, quote_currency: str | None, months: int
) -> None:
    """Populate the trend-and-supports theme (30) in trading currency.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param quote_currency: listing trading currency or None
    :param months: visible window in months from the control bar
    :return: None
    """
    symbol = bundle["symbol"]
    close = bundle["prices"][symbol]["Close"]
    full, crosses, decimals = trend_moving_averages(close)
    if not decimals or decimals[-1] <= 0:
        raise AnalysisUnavailable("Keine gültigen Schlusskurse für Trend und Unterstützungen.")
    signals = technical_signals(decimals, quote_currency)
    end = full.index[-1]
    window = full.loc[end - pd.DateOffset(months=months) : end]
    if window.empty:
        raise AnalysisUnavailable("Keine Schlusskurse im gewählten Zeitraum.")

    unit = quote_currency or ""
    suffix = f" {unit}" if unit else ""
    fig = go.Figure()
    # Supports below the price in green, resistances above it in the second colour.
    for zones, nearest, color in (
        (signals.zones, signals.next_support, UP),
        (signals.resistance_zones, signals.next_resistance, DOWN),
    ):
        for zone in zones:
            low, high = support_band_bounds(zone)
            highlighted = zone == nearest
            fig.add_hrect(
                y0=low,
                y1=high,
                fillcolor=color,
                opacity=0.25 if highlighted else 0.10,
                line_width=1.5 if highlighted else 0,
                line_color=color,
                layer="below",
                annotation_text=f"Stärke {zone.strength}",
                annotation_position="right",
                annotation_font=dict(
                    size=11 if highlighted else 10,
                    color=color if highlighted else DARK["ink_secondary"],
                ),
            )

    line_styles = (
        ("Schlusskurs", DARK["ink"], 2),
        ("SMA20", COLORS[1], 1.5),
        ("SMA50", COLORS[6], 1.5),
        ("SMA200", COLORS[2], 1.5),
    )
    for col, color, width in line_styles:
        series = window[col]
        if col != "Schlusskurs" and series.dropna().empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=window.index,
                y=series,
                mode="lines",
                name=col,
                line=dict(color=color, width=width),
                connectgaps=False,
                hovertemplate=f"%{{x|%d.%m.%Y}}<br>{col}: %{{y:,.2f}}{suffix}<extra></extra>",
            )
        )

    visible_crosses = [
        cross for cross in crosses if window.index[0] <= cross.date <= window.index[-1]
    ]
    for signal_kind, marker_symbol, color in (
        (CrossSignal.GOLDEN, "triangle-up", UP),
        (CrossSignal.DEATH, "triangle-down", DOWN),
    ):
        points = [cross for cross in visible_crosses if cross.signal == signal_kind]
        if not points:
            continue
        label = signal_kind.value
        fig.add_trace(
            go.Scatter(
                x=[cross.date for cross in points],
                y=[cross.price for cross in points],
                mode="markers",
                name=label,
                marker=dict(symbol=marker_symbol, color=color, size=11),
                hovertemplate=(
                    f"{label}<br>%{{x|%d.%m.%Y}}<br>"
                    f"SMA50: %{{y:,.2f}}{suffix}<extra></extra>"
                ),
            )
        )

    fig.update_layout(height=340, hovermode="x unified", yaxis_title=unit)
    style_figure(fig)
    analysis.panels.append(
        Panel(
            f"{bundle['name']} · Schlusskurs und gleitende Durchschnitte",
            window,
            fig,
            unit,
        )
    )
    analysis.takeaway = _trend_takeaway(signals)
    short_note = (
        "SMA200 n. v. – weniger als 200 Handelstage. "
        if signals.sma200 is None
        else ""
    )
    currency_label = f" ({unit})" if unit else ""
    analysis.note = (
        f"{short_note}Splitbereinigte Schlusskurse in Handelswährung{currency_label}; "
        "SMA20/50/200 aus der gesamten geladenen Historie; "
        "Unterstützungszonen (grün) wie in Depot und Watchlist, Widerstandszonen (rot) "
        "spiegelbildlich über dem Kurs. Keine Anlageempfehlung."
    )


def _num(value: float, places: int = 2) -> str:
    """Format a float in German notation for a takeaway sentence.

    :param value: finite number
    :param places: decimal places
    :return: text such as "1.234,57"
    """
    return _german(Decimal(str(float(value))), places)


def _trading_closes(bundle: dict, label: str) -> pd.Series:
    """Return the cleaned split-adjusted close of the selected listing.

    :param bundle: analysis bundle of the selected company
    :param label: German name of the indicator for the error text
    :return: finite, positive closes in chronological order
    """
    close = bundle["prices"][bundle["symbol"]]["Close"].dropna().sort_index()
    clean = close[np.isfinite(close.astype(float))]
    if clean.empty or (clean <= 0).any():
        raise AnalysisUnavailable(f"n. v. – gültige positive Schlusskurse für {label} fehlen.")
    return clean


def _build_rsi(analysis: Analysis, bundle: dict, months: int) -> None:
    """Populate the RSI theme (31): Wilder RSI with bands at 30 and 70.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param months: visible window in months from the control bar
    :return: None
    """
    clean = _trading_closes(bundle, "den RSI")
    if len(clean) <= RSI_PERIOD:
        raise AnalysisUnavailable(
            f"n. v. – der RSI ({RSI_PERIOD}) braucht mindestens {RSI_PERIOD + 1} "
            f"Schlusskurse, geladen sind {len(clean)}."
        )
    exact = rsi_series(clean)
    full = exact.map(lambda value: float(round(value, 2)), na_action="ignore")
    window = full.loc[full.index[-1] - pd.DateOffset(months=months) :].rename("RSI (14)")
    window.index.name = "Datum"
    oversold, overbought = float(RSI_OVERSOLD), float(RSI_OVERBOUGHT)
    fig = go.Figure()
    for low, high, color, label, position in (
        (0, oversold, UP, "überverkauft", "inside bottom right"),
        (overbought, 100, DOWN, "überkauft", "inside top right"),
    ):
        fig.add_hrect(
            y0=low,
            y1=high,
            fillcolor=color,
            opacity=0.10,
            line_width=0,
            layer="below",
            annotation_text=label,
            annotation_position=position,
            annotation_font=dict(size=10, color=DARK["ink_secondary"]),
        )
    for level in (oversold, overbought):
        fig.add_hline(y=level, line=dict(color=DARK["ink_secondary"], width=1, dash="dot"))
    fig.add_trace(
        go.Scatter(
            x=window.index,
            y=window,
            mode="markers" if window.count() == 1 else "lines",
            name="RSI (14)",
            line=dict(color=COLORS[1], width=2),
            connectgaps=False,
            hovertemplate="%{x|%d.%m.%Y}<br>RSI (14): %{y:,.2f}<extra></extra>",
        )
    )
    fig.update_layout(height=340, hovermode="x unified", yaxis_title="RSI", yaxis_range=[0, 100])
    style_figure(fig)
    analysis.panels.append(
        Panel(f"{bundle['name']} · RSI (14)", window.to_frame(), fig, "RSI")
    )
    analysis.takeaway = (
        f"RSI (14) zuletzt {format_rsi(exact.iloc[-1])} am {window.index[-1]:%d.%m.%Y}; "
        f"Marken bei {RSI_OVERSOLD} und {RSI_OVERBOUGHT}."
    )
    analysis.note = (
        "Wilder-RSI aus splitbereinigten Schlusskursen in Handelswährung; Startwert ist "
        f"das einfache Mittel der ersten {RSI_PERIOD} Veränderungen, danach Wilder-Glättung "
        "über die gesamte geladene Historie, dann auf den Zeitraum zugeschnitten. "
        "Unter 30 gilt als überverkauft, über 70 als überkauft; das ist eine Einordnung, "
        "keine Anlageempfehlung."
    )


def _build_macd(
    analysis: Analysis, bundle: dict, quote_currency: str | None, months: int
) -> None:
    """Populate the MACD theme (32): MACD, signal line, histogram and crossings.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param quote_currency: listing trading currency or None
    :param months: visible window in months from the control bar
    :return: None
    """
    clean = _trading_closes(bundle, "den MACD")
    if len(clean) < 2:
        raise AnalysisUnavailable("n. v. – der MACD braucht mindestens zwei Schlusskurse.")
    full, up_dates, down_dates = macd_frame(clean)
    window = full.loc[full.index[-1] - pd.DateOffset(months=months) :].copy()
    window.index.name = "Datum"
    unit = quote_currency or ""
    suffix = f" {unit}" if unit else ""

    def hover(name: str) -> str:
        """Format the hover template of one MACD series.

        :param name: series label
        :return: Plotly hover template in the listing currency
        """
        return f"%{{x|%d.%m.%Y}}<br>{name}: %{{y:,.3f}}{suffix}<extra></extra>"

    fig = go.Figure()
    histogram = window["Histogramm"]
    fig.add_trace(
        go.Bar(
            x=window.index,
            y=histogram,
            name="Histogramm",
            marker_color=[UP if value >= 0 else DOWN for value in histogram],
            hovertemplate=hover("Histogramm"),
        )
    )
    for col, color in (("MACD", COLORS[1]), ("Signal", COLORS[6])):
        fig.add_trace(
            go.Scatter(
                x=window.index,
                y=window[col],
                mode="lines",
                name=col,
                line=dict(color=color, width=1.5),
                hovertemplate=hover(col),
            )
        )
    crossings = []
    for cross_dates, marker_symbol, color, direction in (
        (up_dates, "triangle-up", UP, "aufwärts"),
        (down_dates, "triangle-down", DOWN, "abwärts"),
    ):
        visible = window.index.intersection(cross_dates)
        crossings += [(stamp, direction) for stamp in visible]
        if visible.empty:
            continue
        label = f"MACD kreuzt Signal {direction}"
        fig.add_trace(
            go.Scatter(
                x=visible,
                y=window.loc[visible, "MACD"],
                mode="markers",
                name=label,
                marker=dict(symbol=marker_symbol, color=color, size=11),
                hovertemplate=f"{label}<br>%{{x|%d.%m.%Y}}<br>MACD: %{{y:,.3f}}{suffix}<extra></extra>",
            )
        )
    fig.update_layout(height=340, hovermode="x unified", yaxis_title=unit)
    style_figure(fig)
    analysis.panels.append(
        Panel(f"{bundle['name']} · MACD, Signallinie und Histogramm", window, fig, unit)
    )
    last = window.iloc[-1]
    relation = (
        "über" if last["Histogramm"] > 0 else "unter" if last["Histogramm"] < 0 else "auf"
    )
    if crossings:
        stamp, direction = max(crossings)
        crossing = f"letzte Kreuzung {direction} am {stamp:%d.%m.%Y}"
    else:
        crossing = "keine Kreuzung im gezeigten Zeitraum"
    analysis.takeaway = (
        f"MACD zuletzt {_num(last['MACD'], 3)}{suffix} {relation} der Signallinie "
        f"{_num(last['Signal'], 3)}{suffix} ({window.index[-1]:%d.%m.%Y}); {crossing}."
    )
    analysis.note = (
        "MACD = EMA12 − EMA26 der splitbereinigten Schlusskurse in Handelswährung, "
        "Signallinie = EMA9 des MACD, Histogramm = MACD − Signallinie. Die EMAs starten "
        "beim ersten Schlusskurs der geladenen Historie (rund 35 Handelstage Einschwingphase) "
        "und werden dann auf den Zeitraum zugeschnitten. Marker zeigen, wo der MACD die "
        "Signallinie kreuzt; das ist ein Hinweis auf wechselnde Dynamik, keine Anlageempfehlung."
    )


def _build_relative_strength(
    analysis: Analysis, bundle: dict, currency: str, total: bool, months: int
) -> None:
    """Populate the relative-strength theme (33) against the S&P 500.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param currency: comparison currency from the control bar
    :param total: True for the total-return approximation (SPY), else price return (^GSPC)
    :param months: visible window in months from the control bar
    :return: None
    """
    symbol, benchmark = bundle["symbol"], "SPY" if total else "^GSPC"
    if benchmark not in bundle["prices"] or benchmark not in bundle["currencies"]:
        raise AnalysisUnavailable(
            f"n. v. – die Benchmark-Reihe {benchmark} (S&P 500) fehlt in den geladenen "
            "Kursen; ohne sie ist die Relative Stärke nicht berechenbar."
        )
    pair = prices(bundle, (symbol, benchmark), currency, total).dropna()
    if len(pair) < 2:
        raise AnalysisUnavailable("n. v. – weniger als zwei gemeinsame Handelstage mit dem Benchmark.")
    frame = relative_strength(pair[symbol], pair[benchmark], months)
    if len(frame) < 2:
        raise AnalysisUnavailable("n. v. – weniger als zwei gemeinsame Handelstage im Vergleichszeitraum.")
    frame.index.name = "Datum"
    start, end = frame.index[0], frame.index[-1]
    fig = go.Figure()
    fig.add_hline(y=100, line=dict(color=DARK["ink_secondary"], width=1, dash="dot"))
    for col, color, width in (("Relative Stärke", COLORS[1], 2), ("SMA50", COLORS[6], 1.5)):
        count = frame[col].count()
        if count == 0:
            continue
        fig.add_trace(
            go.Scatter(
                x=frame.index,
                y=frame[col],
                mode="markers" if count == 1 else "lines",
                name=col,
                line=dict(color=color, width=width),
                connectgaps=False,
                hovertemplate=f"%{{x|%d.%m.%Y}}<br>{col}: %{{y:,.2f}}<extra></extra>",
            )
        )
    fig.update_layout(height=340, hovermode="x unified", yaxis_title="Start = 100")
    style_figure(fig)
    analysis.panels.append(
        Panel(
            f"{bundle['name']} gegenüber dem S&P 500", frame, fig, "Start = 100"
        )
    )
    last = frame.iloc[-1]
    if pd.isna(last["SMA50"]):
        average = "SMA50 n. v. – weniger als 50 gemeinsame Handelstage"
    else:
        average = "über ihrem SMA50" if last["Relative Stärke"] > last["SMA50"] else "nicht über ihrem SMA50"
    edge = format_percent(Decimal(str(round(float(last["Relative Stärke"]) - 100, 2))))
    analysis.takeaway = (
        f"Relative Stärke zuletzt {_num(last['Relative Stärke'])} (Start = 100): "
        f"{edge} gegenüber dem S&P 500 seit {start:%d.%m.%Y}; {average}."
    )
    kind = (
        "Gesamtrendite-Näherung aus bereinigten Kursen mit SPY"
        if total
        else "Kursrendite ohne Dividenden mit ^GSPC"
    )
    analysis.note = (
        f"{currency} · {kind} · {start:%d.%m.%Y}–{end:%d.%m.%Y}. "
        "RS = 100 × (Kurs / Startkurs) / (Benchmark / Startbenchmark); über 100 hat die "
        "Aktie den S&P 500 seit dem Start übertroffen. Der SMA50 läuft über die gesamte "
        "gemeinsame Historie und ist mit demselben Faktor auf Start = 100 umgerechnet. "
        "SPY ist eine investierbare Index-Näherung mit Fondskosten und Tracking-Abweichung. "
        "FX nur aus vorherigen Beobachtungen bis 7 Tage. Keine Anlageempfehlung."
    )


def _build_bollinger(
    analysis: Analysis, bundle: dict, quote_currency: str | None, months: int
) -> None:
    """Draw Bollinger bands and their bandwidth with squeeze markers.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param quote_currency: listing trading currency or None
    :param months: visible window in months
    :return: None
    """
    close = bundle["prices"][bundle["symbol"]]["Close"].sort_index().astype(float)
    if not (close.gt(0) & np.isfinite(close)).all():
        raise AnalysisUnavailable("n. v. – gültige positive Schlusskurse für die Bollinger-Bänder fehlen.")
    if len(close) < BOLLINGER_PERIOD:
        raise AnalysisUnavailable(
            f"n. v. – Bollinger-Bänder brauchen mindestens {BOLLINGER_PERIOD} "
            f"Schlusskurse, geladen sind {len(close)}."
        )
    full = bollinger_frame(close)
    window = full.loc[full.index[-1] - pd.DateOffset(months=months) :]
    window.index.name = "Datum"
    bands = window[["Schlusskurs", "SMA20", "Oberes Band", "Unteres Band"]]
    fig = analysis.add(
        f"{bundle['name']} · Schlusskurs und Bollinger-Bänder",
        bands,
        quote_currency or "",
        colors={"Oberes Band": COLORS[2], "Unteres Band": COLORS[2]},
    )
    fig.update_traces(mode="markers", selector=lambda trace: bands[trace.name].count() == 1)
    bandwidth = window["Bandbreite"]
    fig = analysis.add(
        "Bandbreite und Squeeze", bandwidth, "%",
        kind="scatter" if bandwidth.count() == 1 else "line",
    )
    squeezes = bandwidth[window["Squeeze"].fillna(False)]
    if not squeezes.empty:
        fig.add_scatter(
            x=squeezes.index, y=squeezes, name="Squeeze", mode="markers",
            marker=dict(symbol="diamond", color=COLORS[6], size=9),
            hovertemplate="Squeeze<br>%{x|%d.%m.%Y}<br>%{y:,.2f} %<extra></extra>",
        )
    analysis.panels[-1].data = window[["Bandbreite", "Squeeze"]]
    last_squeeze = window["Squeeze"].iloc[-1]
    if pd.isna(last_squeeze):
        squeeze = f"Squeeze n. v. – weniger als {SQUEEZE_PERIOD} Bandbreiten"
    elif last_squeeze:
        squeeze = f"Squeeze am {window.index[-1]:%d.%m.%Y}"
    else:
        squeeze = "aktuell kein Squeeze"
    analysis.takeaway = f"Bandbreite zuletzt {_num(bandwidth.iloc[-1])} % · {squeeze}."
    analysis.note = (
        "Splitbereinigte Schlusskurse in Handelswährung. Die Bänder liegen zwei "
        "Populationsstandardabweichungen über und unter dem SMA20. Die Bandbreite "
        "misst den Abstand der Bänder in Prozent des SMA20. Squeeze-Marker zeigen "
        f"das jeweilige Minimum der jüngsten {SQUEEZE_PERIOD} Bandbreiten einschließlich "
        "des aktuellen Handelstags."
    )


def _build_atr(
    analysis: Analysis, bundle: dict, quote_currency: str | None, months: int
) -> None:
    """Draw the price and 2×ATR stop line and report the latest stop distance.

    :param analysis: target ``Analysis`` container
    :param bundle: analysis bundle of the selected company
    :param quote_currency: listing trading currency or None
    :param months: visible window in months
    :return: None
    """
    raw = bundle["prices"][bundle["symbol"]]
    ohlc = raw.reindex(columns=["High", "Low", "Close"]).sort_index().astype(float)
    if len(ohlc) < ATR_PERIOD:
        raise AnalysisUnavailable(
            f"n. v. – der ATR braucht mindestens {ATR_PERIOD} Handelstage, "
            f"geladen sind {len(ohlc)}."
        )
    if not (ohlc.gt(0) & np.isfinite(ohlc)).all().all() or not ohlc.Close.between(ohlc.Low, ohlc.High).all():
        raise AnalysisUnavailable("n. v. – für den ATR fehlen gültige Hoch-, Tief- oder Schlusskurse.")
    full = atr_frame(ohlc)
    window = full.loc[full.index[-1] - pd.DateOffset(months=months) :]
    window.index.name = "Datum"
    unit = quote_currency or ""
    suffix = f" {unit}" if unit else ""
    fig = analysis.add(
        f"{bundle['name']} · Schlusskurs und Stop-Niveau",
        window[["Schlusskurs", "Stop-Niveau"]],
        unit,
        kind="scatter" if len(window) == 1 else "line",
        colors={"Stop-Niveau": DOWN},
    )
    fig.update_traces(
        mode="markers" if window["Stop-Niveau"].count() == 1 else "lines",
        line_dash="dash", selector=dict(name="Stop-Niveau"),
    )
    analysis.panels[-1].data = window
    last = window.iloc[-1]
    analysis.takeaway = (
        f"ATR ({ATR_PERIOD}) zuletzt {_num(last['ATR (14)'])}{suffix} · "
        f"Stop-Abstand {_num(last['Stop-Abstand'])}{suffix} "
        f"({_num(last['Stop-Abstand (%)'])} %) · Stop-Niveau {_num(last['Stop-Niveau'])}{suffix}."
    )
    analysis.note = (
        "Splitbereinigte Hoch-, Tief- und Schlusskurse in Handelswährung. Die True Range "
        "berücksichtigt Kurslücken zum Vortag. Ab dem ersten Mittel der True Range über "
        f"{ATR_PERIOD} Sitzungen läuft die Wilder-Glättung. Der Stop-Abstand ist "
        f"{ATR_STOP_FACTOR} × ATR, das Stop-Niveau ist Schlusskurs minus Stop-Abstand."
    )


def _build_relative_volume(analysis: Analysis, history: pd.DataFrame, months: int) -> None:
    """Draw relative-volume bars and the baseline on the visible date window.

    :param analysis: target analysis card
    :param history: chronological daily price and volume history
    :param months: visible window in months
    """
    start = history.index[-1] - pd.DateOffset(months=months)
    window = history.loc[start:, "Volume"]
    relative = relative_volume(history["Volume"]).loc[start:]
    skipped = len(window) - len(positive_observations(window))
    omission = f"Ohne gültiges Volumen ausgelassen ({skipped} von {len(window)} Handelstagen)."
    if relative.empty:
        raise AnalysisUnavailable(
            f"n. v. – im Zeitraum fehlt ein Volumenwert mit {RELATIVE_VOLUME_PERIOD} "
            f"vorherigen gültigen Beobachtungen. {omission}"
        )
    fig = analysis.add("Relatives Volumen je Handelstag", relative, "Faktor", kind="bar")
    fig.add_hline(y=1, line_color=DARK["ink_secondary"], line_dash="dot")
    analysis.takeaway = (
        f"Zuletzt {_num(relative.iloc[-1])}× des Durchschnitts ({relative.index[-1]:%d.%m.%Y}). "
        + omission
    )
    analysis.note = (
        f"Tagesvolumen geteilt durch den Durchschnitt der {RELATIVE_VOLUME_PERIOD} "
        "vorherigen gültigen Tagesvolumina in Aktien. Die Linie bei 1 markiert den Durchschnitt."
    )


def _build_obv(
    analysis: Analysis, history: pd.DataFrame, quote_currency: str | None, months: int
) -> None:
    """Draw OBV under the closing-price chart on a shared date axis.

    :param analysis: target analysis card
    :param history: chronological daily price and volume history
    :param quote_currency: listing trading currency
    :param months: visible window in months
    """
    start = history.index[-1] - pd.DateOffset(months=months)
    window = history.loc[start:]
    close = positive_observations(window["Close"]).rename("Schlusskurs")
    obv = on_balance_volume(history["Close"], history["Volume"]).loc[start:]
    valid_volume = len(positive_observations(window["Volume"]))
    skipped = len(window) - valid_volume
    omission = f"Ohne gültiges Volumen ausgelassen ({skipped} von {len(window)} Handelstagen)."
    if valid_volume > len(obv):
        omission += f" Weitere Auslassungen wegen fehlender Schlusskurse ({valid_volume - len(obv)})."
    if obv.empty:
        raise AnalysisUnavailable(f"n. v. – keine gültigen OBV-Beobachtungen im Zeitraum. {omission}")

    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, row_heights=[0.58, 0.42], vertical_spacing=0.07,
    )
    for row, (series, unit) in enumerate(((close, quote_currency or ""), (obv, "Aktien")), 1):
        fig.add_scatter(
            x=series.index, y=series, name=series.name,
            mode="markers" if len(series) == 1 else "lines",
            line_color=COLORS[row - 1], showlegend=False,
            hovertemplate=f"%{{x|%d.%m.%Y}}<br>{series.name}: %{{y:,.2f}} {unit}<extra></extra>",
            row=row, col=1,
        )
        fig.update_yaxes(title_text=unit, row=row, col=1)
    fig.update_layout(height=390, hovermode="x unified")
    analysis.panels.append(
        Panel("Schlusskurs und OBV", pd.concat([close, obv], axis=1).sort_index(), style_figure(fig))
    )
    analysis.takeaway = f"OBV zuletzt {_num(obv.iloc[-1], 0)} Aktien ({obv.index[-1]:%d.%m.%Y}). {omission}"
    analysis.note = (
        "Der OBV startet beim ersten gültigen Handelstag der geladenen Historie bei 0. "
        "Gegenüber dem vorigen gültigen Schlusskurs wird das Tagesvolumen bei einem Anstieg "
        "addiert, bei einem Rückgang abgezogen und bei gleichem Kurs nicht verrechnet."
    )


def _build_volume_profile(
    analysis: Analysis, history: pd.DataFrame, quote_currency: str | None
) -> None:
    """Draw the price and the fixed-window profile on a shared price axis.

    :param analysis: target analysis card
    :param history: chronological daily price and volume history
    :param quote_currency: listing trading currency
    """
    try:
        profile = volume_profile(history)
    except VolumeProfileUnavailable as exc:
        raise AnalysisUnavailable(f"n. v. – {exc}") from exc
    close = positive_observations(history["Close"].tail(VOLUME_PROFILE_SESSIONS))
    if close.index[-1] != history.index[-1]:
        raise AnalysisUnavailable("n. v. – der aktuelle Schlusskurs fehlt.")

    steps = profile.steps
    left, right = profile.value_area
    centres = (steps["Untergrenze"] + steps["Obergrenze"]) / 2
    area = steps.loc[left:right]
    lower, upper = area["Untergrenze"].iloc[0], area["Obergrenze"].iloc[-1]
    current = close.iloc[-1]
    unit = quote_currency or ""
    fig = make_subplots(
        rows=1, cols=2, shared_yaxes=True, column_widths=[0.62, 0.38], horizontal_spacing=0.06,
    )
    fig.add_scatter(
        x=close.index, y=close, name="Schlusskurs", line_color=COLORS[0], showlegend=False,
        hovertemplate=f"%{{x|%d.%m.%Y}}<br>Schlusskurs: %{{y:,.2f}} {unit}<extra></extra>",
        row=1, col=1,
    )
    fig.add_bar(
        x=steps["Volumen"], y=centres, orientation="h", name="Volumenprofil",
        width=steps["Obergrenze"] - steps["Untergrenze"], showlegend=False,
        marker_color=[
            COLORS[6] if step == profile.poc else COLORS[2] if left <= step <= right else DARK["axis"]
            for step in steps.index
        ],
        customdata=steps.reset_index()[["Preisstufe", "Untergrenze", "Obergrenze"]],
        hovertemplate=(
            "Stufe %{customdata[0]:.0f}<br>"
            f"%{{customdata[1]:,.2f}}–%{{customdata[2]:,.2f}} {unit}<br>"
            "%{x:,.0f} Aktien<extra></extra>"
        ),
        row=1, col=2,
    )
    fig.add_hrect(y0=lower, y1=upper, fillcolor=COLORS[2], opacity=0.15,
                  line_width=0, layer="below", row=1, col=1)
    fig.add_hline(y=centres.loc[profile.poc], line_color=COLORS[6], line_dash="dot")
    fig.add_hline(y=current, line_color=COLORS[0], line_dash="dash")
    fig.add_annotation(text="POC", xref="x2 domain", x=1, xanchor="right",
                       yref="y2", y=centres.loc[profile.poc], yshift=9, showarrow=False)
    fig.add_annotation(text="Kurs", xref="x domain", x=0, xanchor="left",
                       yref="y", y=current, yshift=9, showarrow=False)
    fig.update_yaxes(title_text=unit, row=1, col=1)
    fig.update_xaxes(tickformat="%m.%y", tickangle=0, nticks=3, row=1, col=1)
    fig.update_xaxes(title_text="Aktien", tickformat=".2s", nticks=3, row=1, col=2)
    fig.update_layout(height=390)
    analysis.panels.append(Panel("Aktien je Preisstufe", steps, style_figure(fig), "Aktien"))
    share = 100 * area["Volumen"].sum() / steps["Volumen"].sum()
    analysis.takeaway = (
        f"POC in Stufe {profile.poc} bei {_num(centres.loc[profile.poc])} {unit}. "
        f"Value Area {_num(lower)}–{_num(upper)} {unit} ({_num(share)} %). "
        f"Aktueller Schlusskurs {_num(current)} {unit}. "
        f"{profile.missing_sessions} von {VOLUME_PROFILE_SESSIONS} Handelstagen "
        "ohne gültiges Volumen ausgelassen."
    )
    analysis.note = (
        f"Die letzten {VOLUME_PROFILE_SESSIONS} Handelstage in Handelswährung. "
        "Das gesamte Tagesvolumen fällt in die Preisstufe des typischen Preises "
        "(Hoch + Tief + Schluss) / 3. Vom Point of Control (POC) aus umfasst die markierte "
        "Value Area benachbarte Stufen mit zusammen mindestens 70 % des gültigen Volumens."
    )


def _build_target_fcf(
    analysis: Analysis, cf: pd.DataFrame, fcf: float, cap: float, rates: np.ndarray
) -> None:
    """Populate the Reverse DCF theme (27) for a zero or negative base cash flow.

    A growth rate on a non-positive base is undefined, so the theme solves the
    year-3 cash flow the market value implies instead (``implied_target_fcf``).

    :param analysis: analysis to fill
    :param cf: annual cash-flow statement of the snapshot
    :param fcf: latest annual FCF, zero or negative
    :param cap: market capitalization, positive
    :param rates: equity required returns as fractions
    """
    ramp, growth_after, terminal, years = 3, 0.05, 0.025, 10
    analysis.add(
        f"Im Preis implizierter FCF in Jahr {ramp}",
        pd.Series(
            [
                implied_target_fcf(fcf, cap, r, terminal, ramp, growth_after, years)
                / 1e9
                for r in rates
            ],
            index=rates * 100,
            name=f"FCF Jahr {ramp}",
        ),
        "Mrd. USD",
        "bar",
    )
    analysis.note = (
        f"FCF-Basis: GJ {cf.index[-1].year} mit {_num(fcf / 1e9)} Mrd. USD, nicht positiv "
        "(etwa in einer Investitionsphase). Ein Wachstum auf diesen Wert ist nicht definiert, "
        f"daher zeigt das Thema den FCF in Jahr {ramp}, den der Börsenwert je Eigenkapitalrendite "
        f"voraussetzt. Annahmen: {ramp} Anlaufjahre mit linearem Anstieg vom Basiswert, danach "
        f"{_num(growth_after * 100, 1)} % Wachstum p. a. bis Jahr {years}, danach "
        f"{_num(terminal * 100, 1)} % ewiges Wachstum; konstante Aktienzahl. Ohne Balken: Kein FCF "
        "zwischen 0 und dem Börsenwert erklärt den Preis (n. v.). CFO−Capex als vereinfachter "
        "Eigenkapital-CF-Proxy, kein FCFF-Modell; kein zusätzlicher Nettoschuldenabzug; getrennt "
        "von ‚Innerer Wert‘."
    )


def _build_sec_events(bundle: dict) -> Analysis:
    """Build the filing table or report the resource-specific reason."""
    status = bundle.get("errors", {}).get("sec_events")
    if status in {edgar.STATUS_US_ONLY, edgar.STATUS_CIK_NOT_FOUND, edgar.STATUS_ADR_UNSUPPORTED}:
        raise AnalysisUnavailable(f"Noch nicht angebunden ({status}).")
    if status == edgar.STATUS_USER_AGENT_MISSING:
        raise AnalysisUnavailable(
            f"n. v. – Der SEC-User-Agent fehlt ({status})."
        )
    if status:
        raise AnalysisUnavailable(f"n. v. – SEC-Meldungen konnten nicht abgerufen werden ({status}).")
    events = bundle.get("sec_events")
    if events is None:
        raise AnalysisUnavailable("n. v. – SEC-Meldungen fehlen im Snapshot.")
    if not events:
        raise AnalysisUnavailable("Keine passenden SEC-Meldungen in den letzten 365 Tagen zum Abrufstand.")
    analysis = Analysis(
        TITLES[SEC_EVENTS_TOPIC],
        source="SEC EDGAR / Submissions",
        note="Bis zu 50 Meldungen aus 365 Tagen bis zum Abrufstand. Neueste Einreichung zuerst.",
    )
    analysis.table(
        "Einreichungen",
        pd.DataFrame(
            {
                "Datum": event.filing_date,
                "Formular": event.form,
                "Items": ", ".join(event.items),
                "Bezeichnung": event.label,
                "Kritisch": event.critical,
                "Link": event.link,
            }
            for event in events
        ),
    )
    return analysis


def _currencies(number, bundle):
    """Check the listing preconditions of a topic and return its display currencies.

    :param number: topic number
    :param bundle: analysis bundle of the selected company
    :return: currency that replaces "USD" in labels (None keeps them) and the
        reporting currency
    :raises AnalysisUnavailable: when the listing does not meet the topic's preconditions
    """
    symbol = bundle["symbol"]
    quote_currency = bundle["currencies"].get(symbol)
    report_currency = currency_code(bundle.get("info", {}).get("financialCurrency"))
    money = report_currency if number in BUSINESS_TOPICS else quote_currency
    if number == 11:
        money = "USD"  # Reactions are explicitly compared in USD against SPY.
    if number in (31, 32, 33, 34, 35, 36, 37, 38):
        money = None  # These panels already carry their final names and units.
    if number == 28:
        raise AnalysisUnavailable(
            "Noch nicht angebunden – Segmentumsätze und Segmentergebnisse brauchen eine Geschäftsberichtsquelle; Yahoo stellt keine einheitliche Segmenttabelle bereit."
        )
    if number in {11, 12} and bundle.get("exchange") not in {
        "NMS",
        "NGM",
        "NCM",
        "NYQ",
        "ASE",
    }:
        raise AnalysisUnavailable(
            "Noch nicht angebunden – Die Zuordnung von Veröffentlichungszeiten zu Handelssitzungen ist für diesen Börsenplatz noch nicht geprüft."
        )
    if number in {12, 27}:
        if report_currency != quote_currency or report_currency is None:
            raise AnalysisUnavailable(
                "n. v. – Kurs- und Berichtswährung unterscheiden sich oder sind unbekannt; EPS/FCF werden nicht ungeprüft mit dem Kurs verrechnet."
            )
        if bundle.get("equity_form") != "share":
            raise AnalysisUnavailable(
                "Noch nicht angebunden – Aktien-/ADR-Zuordnung für den Vergleich von Unternehmensgewinn und Kurs fehlt."
            )
    if number == 17 and (
        quote_currency != "USD"
        or bundle.get("exchange") not in {"NMS", "NYQ", "NGM", "NCM", "ASE"}
    ):
        raise AnalysisUnavailable(
            "n. v. – Die Währung der Insider-Transaktionswerte ist für dieses Listing nicht bestätigt."
        )
    if number in {3, 9, 10, 14, 20, 21, 22, 23, 24, 25, 27, 29}:
        if report_currency is None:
            raise AnalysisUnavailable(
                "n. v. – Berichtswährung fehlt in den Yahoo-Metadaten."
            )
    return money, report_currency


def compute_theme(number, bundle, currency="EUR", total=True, months=12) -> ThemeData:
    """Compute one topic as stored theme data with drawing hints.

    Only topics in ``DATA_THEMES``; the controls a topic depends on are listed in
    ``THEME_CONTROLS``.

    :param number: topic number
    :param bundle: analysis bundle of the selected company
    :param currency: comparison currency from the control bar
    :param total: True for the total-return approximation
    :param months: window in months from the control bar
    :return: theme data; an unavailable topic carries its German reason
    :raises ValueError: for a topic that still draws its own figure in ``build``
    """
    if number not in DATA_THEMES:
        raise ValueError(f"Topic {number} has no ThemeData form yet.")
    theme = ThemeData(number, TITLES[number])
    try:
        money, report_currency = _currencies(number, bundle)
        _compute(theme, number, bundle, months)
    except AnalysisUnavailable as exc:
        return ThemeData(number, TITLES[number], status="unavailable", reason=str(exc))
    except DATA_ERRORS:
        return ThemeData(number, TITLES[number], status="unavailable", reason=GENERIC_FAILURE)
    if money:
        theme.note = theme.note.replace("USD", money)
        for panel in theme.panels:
            panel.title = panel.title.replace("USD", money)
            panel.unit = panel.unit.replace("USD", money)
            panel.columns = [column.replace("USD", money) for column in panel.columns]
            for series in panel.series:
                series.name = series.name.replace("USD", money)
    if number in BUSINESS_TOPICS:
        theme.note = f"Berichtswährung: {report_currency}. " + theme.note
    return theme


def _compute(a, number, bundle, months):
    """Fill panels and note of a topic in ``DATA_THEMES``.

    :param a: target theme data
    :param number: topic number
    :param bundle: analysis bundle of the selected company
    :param months: window in months
    :return: None
    """
    symbol, name = bundle["symbol"], bundle["name"]
    if number in {3, 9}:
        cf = cash(bundle, number == 3)
        a.note = CASH_NOTE
        a.add(
            "Einzelperioden", cf.rename(columns=CF_NAMES) / 1e9, "Mrd. USD", "bar"
        )
        if number == 3:
            a.add(
                "Vier aufeinanderfolgende Quartale",
                trailing_four(cf).rename(columns=CF_NAMES) / 1e9,
                "Mrd. USD",
            )
            a.note += " TTM überbrückt keine fehlenden Quartale."
        else:
            revenue = statement(bundle, "income", ["Total Revenue"])[
                "Total Revenue"
            ]
            ratios = (
                cf[[CF[1], CF[2]]].div(revenue.where(revenue > 0), axis=0) * 100
            )
            a.add(
                "Investitionsintensität und FCF-Marge",
                ratios.rename(columns=CF_NAMES),
                "%",
            )
    elif number == 10:
        for resource, label in [("income", "Jahr"), ("quarter_income", "Quartal")]:
            inc = statement(
                bundle,
                resource,
                ["Total Revenue", "Net Income", "Operating Income", "Gross Profit"],
            )
            a.add(
                f"{label} · Umsatz und Gewinn",
                inc[["Total Revenue", "Net Income"]].rename(
                    columns={"Total Revenue": "Umsatz", "Net Income": "Gewinn"}
                )
                / 1e9,
                "Mrd. USD",
                "bar",
            )
            a.add(
                f"{label} · Margen",
                inc[["Gross Profit", "Operating Income", "Net Income"]].div(
                    inc["Total Revenue"].where(inc["Total Revenue"] > 0), axis=0
                )
                * 100,
                "%",
            )
            prior = inc["Total Revenue"].reindex(inc.index - pd.DateOffset(years=1))
            prior.index = inc.index
            a.add(
                f"{label} · Umsatzwachstum zum Vorjahr",
                ((inc["Total Revenue"] / prior.where(prior > 0) - 1) * 100).rename(
                    "Umsatzwachstum"
                ),
                "%",
            )
        a.note = "Jahre und Quartale getrennt. Wachstum nur bei vorhandenem Vorjahreszeitpunkt; Die Datumsachse zeigt die jeweiligen Berichtsperioden."
    elif number == 20:
        debt, liquid, leases = (
            "Total Debt",
            "Cash Cash Equivalents And Short Term Investments",
            "Capital Lease Obligations",
        )
        bs = statement(bundle, "balance", [debt, liquid, leases])
        a.add(
            "Schulden, Liquidität und Leasing",
            bs.rename(
                columns={
                    debt: "Gesamtschulden",
                    liquid: "Cash + kurzfristige Anlagen",
                    leases: "Leasing (enthalten, nicht addieren)",
                }
            )
            / 1e9,
            "Mrd. USD",
            "bar",
        )
        a.add(
            "Nettofinanzschulden-Proxy",
            ((bs[debt] - bs[liquid]) / 1e9).rename("Schulden minus Liquidität"),
            "Mrd. USD",
        )
        inc = statement(bundle, "income", ["Operating Income", "Interest Expense"])
        a.add(
            "Zinsdeckung",
            (
                inc["Operating Income"]
                / inc["Interest Expense"].where(inc["Interest Expense"] > 0)
            ).rename("EBIT / Zinsen"),
            "×",
        )
        a.note = "Leasing nicht doppelt zu Gesamtschulden addieren. Fälligkeiten und Covenants fehlen."
    elif number == 21:
        inc = statement(
            bundle,
            "income",
            [
                "Operating Income",
                "Tax Provision",
                "Pretax Income",
                "Total Revenue",
                "Research And Development",
            ],
        )
        capital = statement(bundle, "balance", ["Invested Capital"])["Invested Capital"]
        a.add(
            "Rendite auf durchschnittliches Kapital",
            roic(inc, capital).rename("ROIC"),
            "%",
        )
        capex = statement(bundle, "cash", ["Capital Expenditure"])[
            "Capital Expenditure"
        ].abs()
        a.add(
            "Investitionsintensität",
            pd.DataFrame(
                {"Cash-Capex": capex, "F&E": inc["Research And Development"]}
            ).div(inc["Total Revenue"].where(inc["Total Revenue"] > 0), axis=0)
            * 100,
            "% vom Umsatz",
        )
        a.note = "NOPAT / mittleres Jahresanfangs- und Endkapital, inkl. Goodwill. Berichtssteuerquote nur bei positivem Vorsteuergewinn und 0–100 %. Keine F&E-Aktivierung."
    elif number == 22:
        cf = statement(
            bundle,
            "cash",
            [CF[0], CF[2], "Stock Based Compensation", "Change In Working Capital"],
        )
        inc = statement(bundle, "income", ["Net Income", "Total Revenue"])
        a.add(
            "Gewinn und Zahlungsströme",
            pd.DataFrame(
                {
                    "Nettogewinn": inc["Net Income"],
                    "Operativer CF": cf[CF[0]],
                    "FCF": cf[CF[2]],
                }
            )
            / 1e9,
            "Mrd. USD",
            "bar",
        )
        a.add(
            "Einflüsse auf den operativen CF",
            cf[["Stock Based Compensation", "Change In Working Capital"]].div(
                inc["Total Revenue"].where(inc["Total Revenue"] > 0), axis=0
            )
            * 100,
            "% vom Umsatz",
        )
        a.note = "Aktienvergütung erhöht den operativen Cashflow, hat aber wirtschaftliche Kosten. Nicht doppelt vom bereits belasteten Gewinn abziehen."
    elif number == 24:
        inc = statement(
            bundle, "income", ["Diluted Average Shares", "Net Income", "Diluted EPS"]
        )
        a.add(
            "Durchschnittliche verwässerte Aktienzahl",
            (inc["Diluted Average Shares"] / 1e6).rename("Aktien"),
            "Mio.",
        )
        comparison = inc[["Net Income", "Diluted EPS"]].dropna()
        a.add(
            "Gewinn und EPS",
            comparison / comparison.iloc[0].replace(0, np.nan) * 100,
            "Start = 100",
        )
        fcf = statement(bundle, "cash", [CF[2]])[CF[2]]
        a.add(
            "Je Aktie",
            pd.DataFrame(
                {
                    "Verwässertes EPS": inc["Diluted EPS"],
                    "FCF je Aktie": fcf
                    / inc["Diluted Average Shares"].where(
                        inc["Diluted Average Shares"] > 0
                    ),
                }
            ),
            "USD",
        )
        a.note = "Periodendurchschnittliche verwässerte Aktien, keine aktuelle Stichtagszahl als historischer Nenner. FCF je Aktie ist ein Proxy."
    elif number == 1:
        close = prices(bundle, (symbol,), "EUR", False)[symbol].dropna()
        close = close.loc[close.index[-1] - pd.DateOffset(months=months) :]
        a.add(
            f"{name} · unbereinigter Schlusskurs",
            close.rename(symbol),
            "EUR",
            colors={symbol: "categorical:1"},
        )
        a.note = "USD-Schlusskurs mit Tages-FX in EUR, ohne Dividenden."
    elif number == 12:
        ratio = pe_series(bundle)
        panel = a.add("Vier zuletzt veröffentlichte Quartals-EPS", ratio, "×")
        panel.overlays.append(HLine(float(ratio.median()), "Historischer Median"))
        a.note = "Gewinne erst ab Folgetag; vier aufeinanderfolgende positive TTM-EPS. Yahoo-Earnings-EPS können von GAAP abweichen. Median ist kein fairer Wert."
    elif number == 14:
        payouts = dates(bundle["dividends"])
        close = bundle["prices"][symbol].Close.tail(1260)
        a.add(
            "Ausschüttung am Ex-Tag",
            payouts.loc[close.index[0] :].rename("Dividende"),
            "USD / Aktie",
            "bar",
        )
        a.add(
            "Tatsächliche Zwölfmonatsrendite",
            dividend_yield(payouts, close).rename("Dividendenrendite"),
            "%",
        )
        cf = statement(bundle, "cash", ["Cash Dividends Paid", CF[2]])
        inc = statement(bundle, "income", ["Net Income"])
        a.add(
            "Jährliche Ausschüttungsquote",
            pd.DataFrame(
                {
                    "vom Gewinn": cf["Cash Dividends Paid"].abs()
                    / inc["Net Income"].where(inc["Net Income"] > 0)
                    * 100,
                    "vom FCF": cf["Cash Dividends Paid"].abs()
                    / cf[CF[2]].where(cf[CF[2]] > 0)
                    * 100,
                }
            ),
            "%",
        )
        a.note = "Ex-Tage im vorangegangenen Kalenderjahr, nicht letzte Rate × 4. Jährliche Deckung nur bei positivem Gewinn bzw. FCF."
    elif number == 15:
        t = bundle["targets"]
        a.add(
            "Aktuelle Kursziele und Kurs",
            pd.Series(
                {k: t[k] for k in ("low", "mean", "median", "high", "current")},
                name="USD",
            ),
            "USD",
            "scatter",
        )
        cols = ["strongBuy", "buy", "hold", "sell", "strongSell"]
        rec = bundle["recommendations"].set_index("period")[cols]
        a.add(
            "Empfehlungsanteile",
            rec.div(rec.sum(axis=1).replace(0, np.nan), axis=0) * 100,
            "%",
            "stack",
        )
        a.table("Anzahl der Empfehlungen", rec)
        a.note = "Kursziele sind Meinungen; Minimum/Maximum sind keine Konfidenzintervalle. Rating- und Kurszielanzahl können abweichen."
    elif number == 16:
        data = dates(bundle["actions"])
        data = data.loc[
            (data.currentPriceTarget > 0) & (data.priorPriceTarget > 0)
        ].tail(12)
        labels = data.index.strftime("%d.%m.%y") + " · " + data.Firm.astype(str)
        frame = data[["priorPriceTarget", "currentPriceTarget"]].copy()
        frame.index = labels
        a.add(
            "Letzte zwölf gemeldete Änderungen",
            frame.rename(
                columns={"priorPriceTarget": "Vorher", "currentPriceTarget": "Nachher"}
            ),
            "USD",
            "bar",
        )
        a.table("Einzelmeldungen", data)
        a.note = (
            "Einzelne Analystenaktionen, kein rekonstruierter historischer Konsens."
        )
    elif number == 17:
        data = bundle["insiders"].copy()
        data["Datum"] = (
            pd.to_datetime(data["Start Date"]).dt.tz_localize(None).dt.normalize()
        )
        end = bundle["prices"][symbol].index[-1]
        data = data.loc[data.Datum.between(end - pd.DateOffset(years=1), end)]
        text = data.Text.fillna("")
        data["Art"] = np.where(
            text.str.startswith("Sale"),
            "Verkäufe",
            np.where(text.str.startswith("Purchase"), "Käufe", "Sonstige"),
        )
        valid = data.loc[(data.Value > 0) & data.Art.isin(["Käufe", "Verkäufe"])]
        if not valid.empty:
            table = (
                valid.pivot_table(
                    index="Datum", columns="Art", values="Value", aggfunc="sum"
                )
                .resample("ME")
                .sum(min_count=1)
            )
            a.add(
                "Gemeldete positive Transaktionswerte", table / 1e6, "Mio. USD", "bar"
            )
        a.table("Alle Meldungen inklusive unbekannter Werte", data)
        a.note = "Fehlende Werte bleiben unbekannt. Verkäufe allein sind kein Negativsignal; Verkaufspläne und Restbeteiligung fehlen."
    elif number == 18:
        data = (
            bundle["holders"]
            .dropna(subset=["Holder", "pctHeld"])
            .nlargest(10, "pctHeld")
            .copy()
        )
        a.add(
            "Gemeldeter Anteil",
            (data.set_index("Holder").pctHeld * 100).rename("Anteil"),
            "%",
            "bar",
        )
        data["Anteil (%)"] = data.pctHeld * 100
        data["Bestandsänderung (%)"] = data.pctChange * 100
        a.table(
            "Meldestichtage und Änderungen",
            data[["Holder", "Anteil (%)", "Bestandsänderung (%)", "Date Reported"]],
        )
        a.note = "Bestandsänderung ist relativ zum Vorbericht, keine Änderung in Prozentpunkten am Unternehmen. Meldedatum ≠ Abrufdatum."
    elif number == 25:
        for key, label, scale, unit in [
            ("estimates", "EPS", 1, "USD"),
            ("revenue_estimates", "Umsatz", 1e9, "Mrd. USD"),
        ]:
            data = bundle[key].reindex(["0y", "+1y"])
            a.add(
                f"{label} · laufendes / nächstes Geschäftsjahr",
                data[["low", "avg", "high"]] / scale,
                unit,
                "bar",
            )
            a.table(f"{label} · Analystenzahl", data[["numberOfAnalysts"]])
        trend = (
            bundle["eps_trend"]
            .reindex(["0y", "+1y"])[
                ["90daysAgo", "60daysAgo", "30daysAgo", "7daysAgo", "current"]
            ]
            .T
        )
        a.add("EPS-Rückblicke für identische Zielperioden", trend, "USD")
        a.add(
            "Revisionen letzte 30 Tage",
            bundle["eps_revisions"].reindex(["0y", "+1y"])[
                ["upLast30days", "downLast30days"]
            ],
            "Anzahl",
            "bar",
        )
        a.note = "0y = laufendes Geschäftsjahr, +1y = nächstes, laut Anbieter, nicht zwingend Kalenderjahre. Spannen sind keine Konfidenzintervalle; Rückblicke aus aktuellem Snapshot, keine selbst archivierte Historie."
    elif number == 26:
        for name in ["Trailing P/E", "Forward P/E", "Enterprise Value/EBITDA"]:
            row = bundle["valuation"].loc[name]
            historic = row.drop(labels="Current")
            historic.index = pd.to_datetime(historic.index)
            series = pd.concat(
                [
                    historic,
                    pd.Series(
                        [row["Current"]],
                        index=[
                            pd.Timestamp(bundle["retrieved_at"])
                            .tz_localize(None)
                            .normalize()
                        ],
                    ),
                ]
            ).sort_index()
            a.add(name, series.rename(name), "×")
        a.note = "Portal-KGV und rekonstruiertes Earnings-KGV können abweichen. Forward P/E enthält Schätzungen; EV/EBITDA berücksichtigt Cash-Investitionen nicht."


def build(number, bundle, currency="EUR", total=True, months=12):
    """Build one topic from the selected snapshot and display controls."""
    if number == SEC_EVENTS_TOPIC:
        return _build_sec_events(bundle)
    if number in DATA_THEMES:
        return render_theme(compute_theme(number, bundle, currency, total, months))
    a = Analysis(TITLES[number])
    symbol, name = bundle["symbol"], bundle["name"]
    tickers, names = bundle["comparison_symbols"], bundle["names"]
    quote_currency = bundle["currencies"].get(symbol)
    money, report_currency = _currencies(number, bundle)
    if number == 29:
        cf = cash(bundle)
        a.note = CASH_NOTE
        row = cf.iloc[-1] / 1e9
        values = [row[CF[0]], -row[CF[1]], row[CF[2]]]
        fig = go.Figure(
            go.Waterfall(
                x=["Operativer CF", "Cash-Capex", "Free Cashflow"],
                y=values,
                measure=["absolute", "relative", "total"],
                increasing=dict(marker_color=UP),
                decreasing=dict(marker_color=DOWN),
                totals=dict(marker_color=COLORS[2]),
                text=[f"{x:,.2f}" for x in values],
                hovertemplate="%{x}: %{y:,.2f} Mrd. USD<extra></extra>",
            )
        )
        fig.update_layout(height=390, yaxis_title="Mrd. USD")
        a.panels.append(
            Panel(
                f"Geschäftsjahr bis {cf.index[-1]:%d.%m.%Y}",
                cf.tail(1).rename(columns=CF_NAMES) / 1e9,
                style_figure(fig),
            )
        )
    elif number == 23:
        uses = [
            "Repurchase Of Capital Stock",
            "Cash Dividends Paid",
            "Purchase Of Business",
        ]
        funding = ["Issuance Of Debt", "Repayment Of Debt"]
        cf = statement(bundle, "cash", uses + funding + [CF[2]])
        fig = a.add(
            "Kapitalverwendung nach Capex",
            cf[uses]
            .abs()
            .rename(
                columns=dict(zip(uses, ["Rückkäufe", "Dividenden", "Akquisitionen"]))
            )
            / 1e9,
            "Mrd. USD",
            "stack",
        )
        fig.add_trace(
            go.Scatter(
                x=cf.index,
                y=cf[CF[2]] / 1e9,
                name="FCF nach Capex",
                line_color=DARK["ink"],
                hovertemplate="FCF: %{y:,.2f} Mrd. USD<extra></extra>",
            )
        )
        a.panels[-1].data["FCF nach Capex"] = cf[CF[2]] / 1e9
        a.add(
            "Finanzierung separat",
            cf[funding]
            .abs()
            .rename(columns=dict(zip(funding, ["Schuldenaufnahme", "Tilgung"])))
            / 1e9,
            "Mrd. USD",
            "bar",
        )
        a.note = "Bruttozahlungen; keine vollständige Cashflow-Überleitung. Rückkäufe zusammen mit Verwässerung beurteilen."
    elif number in {5, 6, 7, 8, 13}:
        history, start, end = comparison_window(bundle, currency, total, months)
        recent = history.loc[start:end]
        common = recent.dropna()
        colors = {names[t]: COLORS[i] for i, t in enumerate(tickers)}
        kind = (
            "Gesamtrendite-Näherung aus bereinigten Kursen"
            if total
            else "Kursrendite ohne Dividenden"
        )
        a.note = f"{currency} · {kind} · {start:%d.%m.%Y}–{end:%d.%m.%Y}. FX nur aus vorherigen Beobachtungen bis 7 Tage; Aktienkurse werden nicht aufgefüllt."
        if number == 5:
            a.add(
                "Gemeinsame Handelstage",
                (common / common.iloc[0] * 100).rename(columns=names),
                "Start = 100",
                colors=colors,
            )
        elif number == 6:
            returns = (
                monthly_returns(history, bundle["retrieved_at"]).rename(columns=names).T
            )
            returns.columns = returns.columns.strftime("%m/%Y")
            fig = go.Figure(
                go.Heatmap(
                    z=returns.to_numpy(),
                    x=returns.columns,
                    y=returns.index,
                    colorscale=VALUE_COLORS,
                    zmin=-10,
                    zmax=10,
                    zmid=0,
                    text=returns.map(
                        lambda x: "n. v." if pd.isna(x) else f"{x:+.1f}%"
                    ).to_numpy(),
                    texttemplate="%{text}",
                    textfont_color="white",
                    hoverongaps=False,
                    hovertemplate="%{y} · %{x}<br>%{z:+.2f}%<extra></extra>",
                    colorbar=dict(title="Rendite %", ticksuffix="%"),
                )
            )
            fig.update_layout(height=390)
            a.panels.append(
                Panel("Letzte zwölf vollständige Monate", returns, style_figure(fig))
            )
            a.note += " Unabhängig vom Zeitraumfilter: 12 vollständige Monate; Farbe bei ±10 % gesättigt, exakter Wert im Hover."
        elif number == 7:
            a.add(
                "Hoch aus der gesamten geladenen Historie",
                drawdown(history).loc[start:end].rename(columns=names),
                "%",
                colors=colors,
            )
            a.note += " Referenzhoch aus bis zu 10 Jahren vor dem Ausschnitt; kein garantiertes Allzeithoch."
        elif number == 8:
            rows = {}
            for ticker in tickers:
                series = recent[ticker].dropna()
                full = history[ticker].dropna()
                last_peak = full[full.eq(full.max())].index[-1]
                rows[names[ticker]] = {
                    "Zeitraum (%)": (series.iloc[-1] / series.iloc[0] - 1) * 100,
                    "Letzter Handelstag (%)": series.pct_change(fill_method=None).iloc[
                        -1
                    ]
                    * 100,
                    "Volatilität p. a. (%)": np.log(series / series.shift()).std()
                    * np.sqrt(252)
                    * 100,
                    "Max. Zeitraum-Drawdown (%)": drawdown(series).min(),
                    "Kalendertage seit 10J-Hoch": (end - last_peak).days,
                }
            a.table(
                "Vergleichbare Zeiträume, native Börsenkalender", pd.DataFrame(rows).T
            )
            a.note += " Volatilität: tägliche Log-Renditen × √252. Zeitraum-Drawdown startet am linken Rand, Hoch-Abstand nutzt Vorgeschichte."
        else:
            symbols = (symbol, "SPY", "QQQ") if total else (symbol, "^GSPC", "^NDX")
            bench = (
                prices(bundle, symbols, currency, total)
                .loc[start:end]
                .dropna()
                .reindex([start, end])
                .dropna()
            )
            if len(bench) != 2:
                raise AnalysisUnavailable(
                    "Benchmarks fehlen an gemeinsamen Start-/Endtagen."
                )
            bench = prices(bundle, symbols, currency, total).loc[start:end].dropna()
            idx = bench / bench.iloc[0] * 100
            a.add(
                f"{name} und US-Benchmarks",
                idx,
                "Start = 100",
                colors={
                    symbol: COLORS[1],
                    symbols[1]: COLORS[0],
                    symbols[2]: COLORS[2],
                },
            )
            a.add(
                f"{name} abzüglich US-Benchmark",
                pd.DataFrame({s: idx[symbol] - idx[s] for s in symbols[1:]}),
                "Prozentpunkte",
            )
            a.note += " SPY/QQQ sind bei Gesamtrendite investierbare Index-Näherungen mit Fondskosten und Tracking-Abweichung."
    elif number == 2:
        close = prices(bundle, (symbol,), "EUR", False)[symbol].dropna()
        close = close.loc[close.index[-1] - pd.DateOffset(months=months) :]
        fig = a.add(
            f"{name} · unbereinigter Schlusskurs",
            close.rename(symbol),
            "EUR",
            colors={symbol: COLORS[1]},
        )
        a.note = "USD-Schlusskurs mit Tages-FX in EUR, ohne Dividenden."
        eps = bundle["earnings"].dropna(subset=["Reported EPS", "EPS Estimate"])
        events = []
        for stamp, row in eps.iterrows():
            date = pd.Timestamp(stamp).tz_localize(None).normalize()
            if (
                close.index[0] <= date <= close.index[-1]
                and row["EPS Estimate"] > 0
            ):
                surprise = (row["Reported EPS"] / row["EPS Estimate"] - 1) * 100
                events.append((date, close.asof(date), surprise))
        for date, value, surprise in events:
            fig.add_trace(
                go.Scatter(
                    x=[date],
                    y=[value],
                    mode="markers",
                    showlegend=False,
                    marker=dict(
                        symbol="triangle-up" if surprise >= 0 else "triangle-down",
                        color=UP if surprise >= 0 else DOWN,
                        size=12,
                    ),
                    text=[f"EPS vs. Schätzung: {surprise:+.2f}%"],
                    hovertemplate="%{x}<br>%{text}<extra></extra>",
                )
            )
        if events:
            a.table(
                "Ereignisse",
                pd.DataFrame(
                    events, columns=["Datum", "Kurs EUR", "EPS-Abweichung (%)"]
                ),
            )
        a.note += " EPS-Abweichung ist kein Gewinnwachstum; Marker am Berichtstag, nicht am Reaktionstag."
    elif number == 4:
        full = bundle["prices"][symbol]
        frame = full.copy()
        for n in (20, 50):
            frame[f"SMA {n}"] = full.Close.rolling(n).mean()
        frame = frame.tail(60)
        fig = make_subplots(
            rows=2,
            cols=1,
            shared_xaxes=True,
            row_heights=[0.75, 0.25],
            vertical_spacing=0.08,
        )
        fig.add_trace(
            go.Candlestick(
                x=frame.index,
                open=frame.Open,
                high=frame.High,
                low=frame.Low,
                close=frame.Close,
                name="OHLC USD",
                increasing=dict(line_color=UP, fillcolor=DARK["surface"]),
                decreasing=dict(line_color=DOWN, fillcolor=DOWN),
            ),
            row=1,
            col=1,
        )
        for i, n in enumerate((20, 50)):
            fig.add_trace(
                go.Scatter(
                    x=frame.index,
                    y=frame[f"SMA {n}"],
                    name=f"SMA {n}",
                    line_color=COLORS[i + 1],
                ),
                row=1,
                col=1,
            )
        fig.add_trace(
            go.Bar(
                x=frame.index,
                y=frame.Volume / 1e6,
                name="Volumen (Mio.)",
                marker_color=DARK["axis"],
            ),
            row=2,
            col=1,
        )
        fig.update_layout(height=550, xaxis_rangeslider_visible=False)
        fig.update_yaxes(title_text="USD", row=1, col=1)
        fig.update_yaxes(title_text="Mio. Aktien", row=2, col=1)
        a.panels.append(Panel("Letzte 60 Handelstage", frame, style_figure(fig)))
        a.note = "Hohl: Schluss ≥ Eröffnung. Gefüllt: Schluss < Eröffnung. Nicht die Vortagsveränderung. SMA aus Vorgeschichte berechnet."
    elif number == 11:
        close = prices(bundle, (symbol, "SPY"), "USD", True).dropna()
        rows = []
        for stamp, row in (
            bundle["earnings"]
            .dropna(subset=["Reported EPS", "EPS Estimate"])
            .iterrows()
        ):
            local = pd.Timestamp(stamp)
            if local.tzinfo is not None:
                local = local.tz_convert("America/New_York")
            date = local.tz_localize(None).normalize()
            p = close.index.searchsorted(date)
            before = (local.hour, local.minute) < (9, 30)
            base, after = (p - 1, p) if before else (p, p + 1)
            if (
                base < 0
                or after >= len(close)
                or close.index[p] != date
                or row["EPS Estimate"] <= 0
            ):
                continue
            ret = (close.iloc[after] / close.iloc[base] - 1) * 100
            rows.append(
                {
                    "Datum": date,
                    "EPS-Abweichung (%)": (
                        row["Reported EPS"] / row["EPS Estimate"] - 1
                    )
                    * 100,
                    f"{symbol} (%)": ret[symbol],
                    f"{symbol} − SPY (pp)": ret[symbol] - ret.SPY,
                }
            )
        data = pd.DataFrame(rows).set_index("Datum")
        for col in [f"{symbol} (%)", f"{symbol} − SPY (pp)"]:
            fig = go.Figure(
                go.Scatter(
                    x=data["EPS-Abweichung (%)"],
                    y=data[col],
                    mode="markers",
                    text=data.index.strftime("%d.%m.%Y"),
                    marker=dict(color=COLORS[1], size=9),
                    hovertemplate="%{text}<br>EPS: %{x:+.2f}%<br>Reaktion: %{y:+.2f}<extra></extra>",
                )
            )
            fig.update_layout(
                height=350, xaxis_title="EPS über/unter Schätzung (%)", yaxis_title=col
            )
            a.panels.append(Panel(col, data, style_figure(fig)))
        a.note = "Erste Sitzung nach Veröffentlichung; vor 09:30 New York zählt die Berichtssitzung. Bereinigte USD-Renditen; einfache SPY-Renditedifferenz, keine Prognose."
    elif number == 19:
        spot = bundle["prices"][symbol].Close.iloc[-1]
        now = pd.Timestamp(bundle["retrieved_at"])
        fig = go.Figure()
        tables = []
        for i, (expiry, raw) in enumerate(bundle["options"].items()):
            valid = valid_calls(raw, spot, now).copy()
            if valid.empty:
                continue
            valid["Verfall"] = expiry
            tables.append(valid)
            fig.add_trace(
                go.Scatter(
                    x=valid.strike / spot,
                    y=valid.impliedVolatility * 100,
                    mode="markers",
                    name=expiry,
                    marker=dict(color=COLORS[i], size=8),
                    hovertemplate="Strike/Kurs: %{x:.2f}<br>IV: %{y:.2f}%<extra>%{fullData.name}</extra>",
                )
            )
        if not tables:
            raise AnalysisUnavailable(
                "Keine Optionsquotes erfüllen die Qualitätsfilter."
            )
        fig.update_layout(
            height=400, xaxis_title="Strike / letzter Kurs", yaxis_title="IV p. a. (%)"
        )
        a.panels.append(Panel("Gefilterte Calls", pd.concat(tables), style_figure(fig)))
        a.note = "±20 % vom Spot; Bid > 0; Ask ≥ Bid; Spread ≤20 % der Mitte; OI ≥10; letzter Trade ≤3 Tage; IV 1–300 %. Einzelpunkte, keine geglättete Kurve. Trade-Alter garantiert keine aktuelle Quote."
    elif number == 27:
        cf = cash(bundle)
        fcf = cf[CF[2]].iloc[-1]
        cap, shares = bundle["info"]["marketCap"], bundle["info"]["sharesOutstanding"]
        spot = bundle["prices"][symbol].Close.iloc[-1]
        # A zero or negative FCF (investment phase) is valid input for the ramp model.
        if not np.isfinite(fcf) or not all(
            np.isfinite(x) and x > 0 for x in (cap, shares, spot)
        ):
            raise AnalysisUnavailable(
                "Reverse DCF braucht einen endlichen FCF sowie positive, endliche Marktwerte."
            )
        if abs(cap / (shares * spot) - 1) > 0.05:
            raise AnalysisUnavailable(
                "Marktkapitalisierung, Aktienzahl und Kurs weichen um mehr als 5 % ab."
            )
        rates = np.array([0.08, 0.09, 0.10, 0.11, 0.12])
        if fcf <= 0:
            _build_target_fcf(a, cf, fcf, cap, rates)
        else:
            growths = np.array([0, 0.05, 0.10, 0.15, 0.20, 0.25])
            values = np.array(
                [[equity_value(fcf, g, r) / shares for g in growths] for r in rates]
            )
            diff = (values / spot - 1) * 100
            limit = max(1, np.nanmax(abs(diff)))
            fig = go.Figure(
                go.Heatmap(
                    x=growths * 100,
                    y=rates * 100,
                    z=diff,
                    customdata=values,
                    colorscale=VALUE_COLORS,
                    zmin=-limit,
                    zmax=limit,
                    zmid=0,
                    text=values,
                    texttemplate="%{text:.0f}",
                    textfont_color="white",
                    hovertemplate="Wachstum %{x:.0f}% · Rendite %{y:.0f}%<br>Wert: %{customdata:.2f} USD<br>Abstand zum Kurs: %{z:+.1f}%<extra></extra>",
                    colorbar=dict(title="Abstand %"),
                )
            )
            fig.update_layout(
                height=400,
                xaxis_title="FCF-Wachstum p. a. (%)",
                yaxis_title="Geforderte Eigenkapitalrendite (%)",
            )
            a.panels.append(
                Panel(
                    "Szenariowert USD je Aktie",
                    pd.DataFrame(values, index=rates * 100, columns=growths * 100),
                    style_figure(fig),
                )
            )
            a.add(
                "Im Preis impliziertes Wachstum",
                pd.Series(
                    [implied_growth(fcf, cap, r) * 100 for r in rates],
                    index=rates * 100,
                    name="FCF-Wachstum",
                ),
                "%",
            )
            a.note = f"FCF-Basis: GJ {cf.index[-1].year}. Zehn Jahre Wachstum, danach 2,5 %, konstante Aktienzahl. CFO−Capex als vereinfachter Eigenkapital-CF-Proxy, kein FCFF-Modell und keine Owner Earnings. Kein zusätzlicher Nettoschuldenabzug; getrennt von ‚Innerer Wert‘."
    elif number == 30:
        _build_trend_and_supports(a, bundle, quote_currency, months)
    elif number == 31:
        _build_rsi(a, bundle, months)
    elif number == 32:
        _build_macd(a, bundle, quote_currency, months)
    elif number == 33:
        _build_relative_strength(a, bundle, currency, total, months)
    elif number == 34:
        _build_bollinger(a, bundle, quote_currency, months)
    elif number == 35:
        _build_atr(a, bundle, quote_currency, months)
    elif number in (36, 37, 38):
        history = bundle["prices"][symbol].reindex(columns=["High", "Low", "Close", "Volume"]).sort_index()
        if history.empty:
            raise AnalysisUnavailable("n. v. – die Handelshistorie fehlt.")
        if number == 36:
            _build_relative_volume(a, history, months)
        elif number == 37:
            _build_obv(a, history, quote_currency, months)
        else:
            _build_volume_profile(a, history, quote_currency)
    else:
        raise AnalysisUnavailable("Unbekanntes Diagrammthema.")
    for panel in a.panels:
        if money:
            panel.title = panel.title.replace("USD", money)
            panel.unit = panel.unit.replace("USD", money)
            panel.data.columns = [
                str(c).replace("USD", money) for c in panel.data.columns
            ]
            if panel.figure is not None:
                for key in panel.figure.layout:
                    if key.startswith("yaxis") and panel.figure.layout[key].title.text:
                        panel.figure.layout[key].title.text = panel.figure.layout[
                            key
                        ].title.text.replace("USD", money)
                for trace in panel.figure.data:
                    if trace.name:
                        trace.name = trace.name.replace("USD", money)
                    if getattr(trace, "hovertemplate", None):
                        trace.hovertemplate = trace.hovertemplate.replace("USD", money)
    if money:
        a.note = a.note.replace("USD", money)
    if number in BUSINESS_TOPICS:
        a.note = f"Berichtswährung: {report_currency}. " + a.note
    return a
