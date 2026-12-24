"""Prepare per-company comparison data and overlay stored variants without Streamlit."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..backend.codec import decode, encode
from .theme_data import THEME_CONTROLS, AnalysisUnavailable, ThemeData, slice_window

COMPARISON_TITLES = {
    5: "Was wurde aus 100?",
    6: "Monatsrenditen",
    7: "Verlust seit dem Hoch",
    8: "Rendite und Kursrisiko",
    13: "Vergleich mit dem Markt",
}
COMPARISON_WINDOWS = (6, 12, 36, 60)
RISK_COLUMNS = (
    "Zeitraum (%)",
    "Letzter Handelstag (%)",
    "Volatilität p. a. (%)",
    "Max. Zeitraum-Drawdown (%)",
    "Kalendertage seit 10J-Hoch",
)


@dataclass(frozen=True)
class ComparisonData:
    """One company's comparison variant, with market panels stored as ThemeData JSON."""

    symbol: str
    name: str
    currency: str
    total: bool
    daily: dict[str, float | None] = field(default_factory=dict)
    monthly: dict[str, float | None] = field(default_factory=dict)
    drawdowns: dict[str, float | None] = field(default_factory=dict)
    risk: dict[int, tuple[float | None, ...]] = field(default_factory=dict)
    market: dict[int, str] = field(default_factory=dict)
    reason: str = ""

    def to_json(self) -> str:
        """Serialise this variant with the typed snapshot codec."""
        return json.dumps(encode(self), ensure_ascii=False, allow_nan=False)

    @classmethod
    def from_json(cls, text: str) -> "ComparisonData":
        """Restore a variant from its typed JSON."""
        return decode(cls, json.loads(text))


def _stored_values(series: pd.Series) -> dict[str, float | None]:
    """Encode chronological observations with ISO dates and explicit gaps."""
    return {
        stamp.isoformat(): float(value) if np.isfinite(value) else None
        for stamp, value in series.items()
    }


def _comparison_note(item: ComparisonData, period: str = "") -> str:
    """Describe the stored variant and, where applicable, the displayed dates."""
    basis = (
        "Gesamtrendite-Näherung aus bereinigten Kursen"
        if item.total
        else "Kursrendite ohne Dividenden"
    )
    return (
        f"{item.currency} · {basis}{period}. "
        "FX nur aus vorherigen Beobachtungen bis 7 Tage; Aktienkurse werden nicht aufgefüllt."
    )


def _market_theme(item, company_name, prices, start, end) -> ThemeData:
    """Prepare both market panels for the company's window and benchmark calendar."""
    theme = ThemeData(13, COMPARISON_TITLES[13])
    window = prices.loc[start:end].dropna()
    if not window.index.is_unique:
        theme.status = "unavailable"
        theme.reason = "Mehrere Benchmark-Kurswerte für denselben Handelstag."
        return theme
    if len(window) < 2 or window.index[0] != start or window.index[-1] != end:
        theme.status = "unavailable"
        theme.reason = "Benchmarks fehlen an gemeinsamen Start-/Endtagen."
        return theme

    symbol, first, second = window.columns
    indexed = window / window.iloc[0] * 100
    theme.add(
        f"{company_name} und US-Benchmarks", indexed, "Start = 100",
        colors={symbol: "categorical:1", first: "categorical:0", second: "categorical:2"},
    )
    theme.add(
        f"{company_name} abzüglich US-Benchmark",
        pd.DataFrame({s: indexed[symbol] - indexed[s] for s in (first, second)}),
        "Prozentpunkte",
    )
    theme.note = _comparison_note(item, f" · {start:%d.%m.%Y}–{end:%d.%m.%Y}")
    theme.note += (
        " SPY/QQQ sind bei Gesamtrendite investierbare Index-Näherungen "
        "mit Fondskosten und Tracking-Abweichung."
    )
    return theme


def comparison_data(bundle: dict, symbol: str, currency: str, total: bool) -> ComparisonData:
    """Compute one company's variant independently of the comparison selection.

    :param bundle: analysis bundle containing the company, FX and benchmark histories
    :param symbol: company symbol
    :param currency: EUR or USD
    :param total: True for the total-return approximation
    :return: stored daily and monthly series, risk rows and market comparisons
    """
    # Keep provider and calculation modules out of the stored-data rendering path.
    from .calculations import drawdown, monthly_returns
    from .data import prices

    name = bundle.get("names", {}).get(symbol, symbol)
    try:
        daily = prices(bundle, (symbol,), currency, total)[symbol].astype(float).sort_index()
        observed = daily.dropna()
    except KeyError:
        return ComparisonData(symbol, name, currency, total, reason=f"n. v. – Kurs- oder FX-Reihe für {name} fehlt.")
    if observed.empty:
        return ComparisonData(symbol, name, currency, total, reason=f"n. v. – Keine gültigen Kurse für {name}.")

    asof = bundle["retrieved_at"]
    last_month = pd.Timestamp(asof).tz_localize(None).to_period("M").start_time - pd.Timedelta(days=1)
    months = pd.date_range(end=last_month, periods=12, freq="ME")
    monthly = monthly_returns(daily, asof).reindex(months)
    item = ComparisonData(
        symbol, name, currency, total, _stored_values(daily), _stored_values(monthly),
        _stored_values(drawdown(daily)),
    )

    benchmarks = ("SPY", "QQQ") if total else ("^GSPC", "^NDX")
    try:
        benchmark_prices = prices(bundle, benchmarks, currency, total)
    except (KeyError, TypeError):
        benchmark_prices = pd.DataFrame(columns=benchmarks, dtype=float)
    market_prices = pd.concat([daily, benchmark_prices], axis=1, sort=False).sort_index()
    company_name = name.removesuffix(f" ({symbol})")
    if symbol == bundle.get("symbol"):
        company_name = bundle.get("name", company_name)
    end = observed.index[-1]
    last_peak = observed[observed.eq(observed.max())].index[-1]
    for window in COMPARISON_WINDOWS:
        series = observed.loc[end - pd.DateOffset(months=window):end]
        if len(series) < 2:
            continue
        row = (
            (series.iloc[-1] / series.iloc[0] - 1) * 100,
            (series.iloc[-1] / series.iloc[-2] - 1) * 100,
            np.log(series / series.shift()).std() * np.sqrt(252) * 100,
            drawdown(series).min(),
            (end - last_peak).days,
        )
        item.risk[window] = tuple(float(value) if np.isfinite(value) else None for value in row)
        item.market[window] = _market_theme(item, company_name, market_prices, series.index[0], end).to_json()
    return item


def _overlay(items: list[ComparisonData], attribute: str) -> pd.DataFrame:
    """Stack stored chronological series by date while retaining missing observations."""
    series = [
        pd.Series(getattr(item, attribute), dtype=float, name=item.name)
        for item in items
    ]
    frame = pd.concat(series, axis=1)
    frame.index = pd.DatetimeIndex(frame.index)
    return frame.sort_index()


def render_comparison(number: int, items: list[ComparisonData], months: int) -> ThemeData:
    """Assemble a comparison theme from stored data, ready for any theme renderer.

    :param number: comparison theme number
    :param items: selected variants, main company first
    :param months: window in months
    :return: theme data or an unavailable theme with a German reason
    """
    theme = ThemeData(number, COMPARISON_TITLES[number])
    try:
        if not items:
            raise AnalysisUnavailable("Keine Vergleichsunternehmen verfügbar.")
        main = items[0]
        if number == 13:
            if months not in main.market:
                raise AnalysisUnavailable(main.reason or "Zu wenige Kurse im Vergleichszeitraum.")
            return ThemeData.from_json(main.market[months])

        for item in items:
            if item.reason:
                raise AnalysisUnavailable(item.reason)
            if (item.currency, item.total) != (main.currency, main.total):
                raise AnalysisUnavailable("Währung oder Renditebasis der Vergleichsdaten stimmen nicht überein.")
        theme.note = _comparison_note(main)
        if number == 6:
            returns = _overlay(items, "monthly").tail(12).T
            returns.columns = returns.columns.strftime("%m/%Y")
            theme.heatmap(
                "Letzte zwölf vollständige Monate", returns,
                text=returns.map(lambda x: "n. v." if pd.isna(x) else f"{x:+.1f}%").to_numpy(),
                zmin=-10, zmax=10, zmid=0, colorbar_title="Rendite %", colorbar_suffix="%", height=390,
            )
            theme.note += (
                " Unabhängig vom Zeitraumfilter: 12 vollständige Monate; "
                "Farbe bei ±10 % gesättigt, exakter Wert im Hover."
            )
        elif number == 8:
            missing = [item.name for item in items if months not in item.risk]
            if missing:
                reason = f"Zu wenige Kurse im Vergleichszeitraum für {', '.join(missing)}."
                if len(missing) == len(items):
                    raise AnalysisUnavailable(reason)
                theme.note += f" n. v. – {reason}"
            empty_row = (None,) * len(RISK_COLUMNS)
            rows = pd.DataFrame(
                [item.risk.get(months, empty_row) for item in items],
                index=[item.name for item in items], columns=RISK_COLUMNS, dtype=float,
            )
            theme.table("Vergleichbare Zeiträume, native Börsenkalender", rows)
            theme.note += (
                " Jede Zeile nutzt das eigene Kursfenster bis zum letzten verfügbaren Handelstag des Unternehmens. "
                "Volatilität: tägliche Log-Renditen × √252. Zeitraum-Drawdown startet am linken Rand, "
                "Hoch-Abstand nutzt Vorgeschichte."
            )
        else:
            common = _overlay(items, "daily").dropna()
            if len(common) < 2:
                raise AnalysisUnavailable("Keine gemeinsamen Vergleichstage.")
            end = common.index[-1]
            common = common.loc[end - pd.DateOffset(months=months):end]
            if len(common) < 2:
                raise AnalysisUnavailable("Zu wenige Kurse im Vergleichszeitraum.")
            start = common.index[0]
            theme.note = _comparison_note(main, f" · {start:%d.%m.%Y}–{end:%d.%m.%Y}")
            colors = {item.name: f"categorical:{i}" for i, item in enumerate(items)}
            if number == 5:
                theme.add("Gemeinsame Handelstage", common / common.iloc[0] * 100, "Start = 100", colors=colors)
            else:
                theme.add(
                    "Hoch aus der gesamten geladenen Historie",
                    _overlay(items, "drawdowns").loc[start:end], "%", colors=colors,
                )
                theme.note += (
                    " Referenzhoch aus bis zu 10 Jahren vor dem Ausschnitt; kein garantiertes Allzeithoch."
                )
    except AnalysisUnavailable as exc:
        return ThemeData(number, COMPARISON_TITLES[number], status="unavailable", reason=str(exc))
    return theme


def stored_comparison(
    symbol: str, name: str, results: Mapping[str, str], currency: str, total: bool
) -> ComparisonData:
    """Read one company's stored variant, or say in German that it is missing.

    :param symbol: company symbol
    :param name: company name for the reason
    :param results: stored analysis results of the company, empty if there are none
    :param currency: EUR or USD
    :param total: True for the total-return approximation
    :return: stored variant, or one that carries only a reason
    """
    try:
        return ComparisonData.from_json(results[f"comparison:{currency}:{'total' if total else 'price'}"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return ComparisonData(
            symbol, name, currency, total,
            reason=f"n. v. – Vergleichsdaten für {name} fehlen oder sind ungültig.",
        )


def stored_theme(
    number: int, results: Mapping[str, str], comparisons: list[ComparisonData],
    currency: str, total: bool, months: int,
) -> ThemeData:
    """Select a stored theme variant, cut it to the window or assemble the comparison.

    :param number: theme number
    :param results: stored analysis results of the selected company
    :param comparisons: variants of the selected company and its peers, empty without peers
    :param currency: EUR or USD
    :param total: True for the total-return approximation
    :param months: window in months
    :return: theme data as shown for these controls
    :raises AnalysisUnavailable: if the snapshot has no such theme
    """
    controls = THEME_CONTROLS[number]
    if controls.comparison and comparisons:
        return render_comparison(number, comparisons, months)
    name = f"theme:{number}:{controls.variant(currency, total, months)}"
    if name not in results:
        raise AnalysisUnavailable("n. v. – Thema fehlt im Snapshot.")
    theme = ThemeData.from_json(results[name])
    return slice_window(theme, months) if controls.window == "slice" else theme
