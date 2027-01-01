"""Synthetic end-to-end coverage of every chart and the app navigation."""

import ast
import base64
import hashlib
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest
import theme_figures
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import handbook_view
from portfolio_dashboard.backend.export import DEMO_SNAPSHOT_DIR
from portfolio_dashboard.design import COLORS, DOWN, UP
from portfolio_dashboard.exploration import comparison
from portfolio_dashboard.exploration.calculations import (
    decimal_closes,
    implied_target_fcf,
    support_band_bounds,
)
from portfolio_dashboard.exploration.charts import (
    DATA_THEMES,
    FILINGS_AREA,
    GENERIC_FAILURE,
    SEC_EVENTS_TOPIC,
    SIGNAL_AREA,
    TAB_GROUPS,
    TITLES,
    VALUATION_AREA,
    AnalysisUnavailable,
    build,
    cash,
    compute_theme,
    pe_series,
)
from portfolio_dashboard.exploration.comparison import (
    COMPARISON_WINDOWS,
    ComparisonData,
    comparison_data,
    render_comparison,
)
from portfolio_dashboard.exploration.data import prices
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.selection import DEFAULT_COMPANIES
from portfolio_dashboard.exploration.summary import headline
from portfolio_dashboard.exploration.theme_data import (
    CHART_KINDS,
    OVERLAYS,
    THEME_CONTROLS,
    ThemeData,
    render_theme,
    slice_window,
)
from portfolio_dashboard.exploration.view import (
    COMPANY_KEY,
    COMPARE_KEY,
    CURRENCY_KEY,
    FUNDAMENTAL_AREA,
    GROUP_KEYS,
    MONTHS_KEY,
    RETURN_KEY,
    TECHNIK_AREA,
    _stored_theme,
)
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.technicals import rsi, technical_signals
from portfolio_dashboard.treemap import format_price, format_rsi
from portfolio_dashboard.ui import AREA_KEY, AREA_RADIO_KEY


@pytest.fixture
def bundle():
    return demo_bundle()


def _replace_demo_theme(monkeypatch, topic, theme, variant="default"):
    """Replace one stored theme while keeping the other demo data intact."""
    read = SnapshotCoordinator.analysis_results

    def patched(self, key):
        """Return the changed theme only for the main demo company."""
        results = read(self, key)
        name = f"theme:{topic}:{variant}"
        return {**results, name: theme.to_json()} if key == "MSFT" else results

    monkeypatch.setattr(SnapshotCoordinator, "analysis_results", patched)


@pytest.mark.parametrize("number", sorted(TITLES))
def test_all_topics_render_real_plotly_traces_from_synthetic_data(bundle, number):
    if number == 28:
        with pytest.raises(AnalysisUnavailable, match="Noch nicht angebunden"):
            build(number, bundle)
        return
    analysis = build(number, bundle)
    assert analysis.panels and analysis.note
    for panel in analysis.panels:
        assert not panel.data.empty
        if panel.figure is not None:
            assert len(panel.figure.data) > 0
            panel.figure.to_json()


@pytest.mark.parametrize("currency", ["EUR", "USD"])
@pytest.mark.parametrize("total", [False, True])
def test_comparison_choices_have_identical_rebased_start(bundle, currency, total):
    frame = build(5, bundle, currency, total, 36).panels[0].data
    np.testing.assert_allclose(frame.iloc[0], 100)
    assert len(frame) > 500


def _comparison_signature(analysis, number):
    """Fingerprint the comparison traces or table rows, independent of the notes."""
    if number == 8:
        [panel] = analysis.panels
        return {
            "companies": list(panel.data.index),
            "columns": list(panel.data.columns),
            "cells": panel.data.to_numpy().tolist(),
        }
    traces = []
    for panel in analysis.panels:
        for trace in panel.figure.data:
            if trace.type == "heatmap":
                traces.append((
                    trace.type, list(trace.x), list(trace.y),
                    theme_figures._matrix(np.round(trace.z, 8)), trace.text,
                ))
            else:
                traces.append((
                    trace.type, trace.name, theme_figures._x(trace.x),
                    theme_figures._y(np.round(trace.y, 8)),
                ))
    return hashlib.sha256(json.dumps(traces).encode()).hexdigest()


@pytest.mark.parametrize(("currency", "total"), theme_figures.VARIANTS)
def test_stored_comparison_preserves_demo_traces_and_risk_rows(bundle, currency, total):
    """AC1 and AC2: match the pre-change figures for every control setting."""
    frozen = json.loads(Path(__file__).with_name("comparison_figures.json").read_text())
    items = [
        comparison_data(bundle, symbol, currency, total)
        for symbol in bundle["comparison_symbols"]
    ]
    stored = [ComparisonData.from_json(item.to_json()) for item in items]
    assert stored == items
    main = next(item for item in stored if item.symbol == bundle["symbol"])
    for months in COMPARISON_WINDOWS:
        expected = frozen[f"{currency}|{total}|{months}"]
        for number in (5, 6, 7, 8, 13):
            selection = [main, *(item for item in stored if item is not main)] if number == 13 else stored
            rendered = render_theme(render_comparison(number, selection, months))
            theme_figures.same(expected[str(number)], _comparison_signature(rendered, number))
            assert rendered.note.startswith(f"{currency} ·")
            if months == 12:
                analysis = build(number, bundle, currency, total, months)
                theme_figures.same(expected[str(number)], _comparison_signature(analysis, number))


@pytest.mark.parametrize("number", (5, 6, 7, 8, 13))
@pytest.mark.parametrize(("listing_currency", "display_currency"), [("EUR", "USD"), ("USD", "EUR")])
def test_comparison_notes_keep_selected_display_currency(
    number, listing_currency, display_currency
):
    """Comparison notes reflect the selected display currency, not the listing currency (#253)."""
    dates = pd.bdate_range("2025-01-02", periods=2)
    closes = pd.DataFrame({"Close": [100.0, 110.0], "Adj Close": [100.0, 110.0]}, index=dates)
    synthetic = {
        "symbol": "SYNTH",
        "name": "Synthetik AG",
        "comparison_symbols": ("SYNTH",),
        "names": {"SYNTH": "Synthetik AG (SYNTH)"},
        "currencies": {"SYNTH": listing_currency, "SPY": "USD", "QQQ": "USD"},
        "prices": {
            "SYNTH": closes,
            "SPY": closes,
            "QQQ": closes,
            "EURUSD=X": pd.DataFrame({"Close": [1.2, 1.2]}, index=dates),
        },
        "retrieved_at": "2025-01-10T00:00:00+00:00",
    }

    assert build(number, synthetic, display_currency, True, 6).note.startswith(
        f"{display_currency} ·"
    )
    if number == 6:
        assert compute_theme(6, synthetic, display_currency, True, 6).note.startswith(
            f"{display_currency} ·"
        )


def test_comparison_risk_uses_each_company_window(bundle):
    """AC2: a later listing only shortens its own risk row."""
    peer = "MSFT"
    original = build(8, bundle, "USD", False, 6).panels[0].data
    short_history = bundle["prices"][peer].iloc[-60:-5]
    bundle["prices"][peer] = short_history
    analysis = build(8, bundle, "USD", False, 6)
    [panel] = analysis.panels
    pd.testing.assert_frame_equal(panel.data.drop(peer), original.drop(peer))
    expected = (short_history.Close.iloc[-1] / short_history.Close.iloc[0] - 1) * 100
    assert panel.data.loc[peer, "Zeitraum (%)"] == pytest.approx(expected)
    assert panel.data.loc[peer, "Zeitraum (%)"] != pytest.approx(original.loc[peer, "Zeitraum (%)"])
    assert "eigene Kursfenster" in analysis.note


def test_comparison_cards_share_prepared_data_within_a_page_render(bundle, monkeypatch):
    """Prepare a variant only once per company while drawing a group of cards."""
    calls = []

    def prepare(bundle, symbol, currency, total):
        """Record calls to the per-company calculator."""
        calls.append(symbol)
        return comparison_data(bundle, symbol, currency, total)

    monkeypatch.setattr("portfolio_dashboard.exploration.charts.comparison_data", prepare)
    variants = {}
    for number in (5, 6, 7, 8, 13):
        analysis = build(number, bundle, comparison_variants=variants)
        assert analysis.panels
    assert tuple(calls) == bundle["comparison_symbols"]


def test_render_comparison_has_no_calculation_imports():
    """AC3: forbid calculation imports and calls outside comparison_data."""
    module = ast.parse(Path(comparison.__file__).read_text())
    module.body = [
        node for node in module.body
        if not (isinstance(node, ast.FunctionDef) and node.name == "comparison_data")
    ]
    forbidden = {"calculations", "technicals", "dcf", "data", "streamlit"}
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            assert not forbidden.intersection(part for name in node.names for part in name.name.split("."))
        if isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".") + [alias.name for alias in node.names]
            assert not forbidden.intersection(parts)
        if isinstance(node, ast.Name):
            assert node.id != "comparison_data"


@pytest.mark.parametrize("missing_series", [False, True])
def test_missing_company_data_has_a_stored_reason(bundle, missing_series):
    """Missing or unusable prices survive storage as an explicit reason."""
    main = comparison_data(bundle, bundle["symbol"], "USD", False)
    peer = "ORCL"
    if missing_series:
        del bundle["prices"][peer]
        reason = "Kurs- oder FX-Reihe für ORCL fehlt"
    else:
        bundle["prices"][peer]["Close"] = np.nan
        reason = "Keine gültigen Kurse für ORCL"
    peer = ComparisonData.from_json(comparison_data(bundle, peer, "USD", False).to_json())
    assert reason in render_comparison(5, [main, peer], 6).reason
    assert reason in render_comparison(13, [peer], 6).reason
    assert render_comparison(13, [main, peer], 6) == render_comparison(13, [main], 6)


@pytest.mark.parametrize("problem", ["series", "endpoint", "invalid_price", "conflicting_prices"])
def test_unusable_benchmark_only_affects_market_theme(bundle, problem):
    """Preserve the market reason without discarding other comparison data."""
    reason = "Benchmarks fehlen an gemeinsamen Start-/Endtagen."
    if problem == "series":
        del bundle["prices"]["QQQ"]
    elif problem == "invalid_price":
        bundle["prices"]["QQQ"]["Adj Close"] = "ungültig"
    elif problem == "conflicting_prices":
        history = bundle["prices"]["QQQ"]
        conflict = history.iloc[-1:].copy()
        conflict["Adj Close"] *= 2
        bundle["prices"]["QQQ"] = pd.concat([history, conflict])
        reason = "Mehrere Benchmark-Kurswerte für denselben Handelstag."
    else:
        bundle["prices"]["QQQ"] = bundle["prices"]["QQQ"].iloc[:-1]
    main = comparison_data(bundle, bundle["symbol"], "USD", True)
    theme = render_comparison(13, [main], 6)
    assert theme.status == "unavailable"
    assert theme.reason == reason
    assert render_comparison(5, [main], 6).status == "ok"


def test_comparison_months_keep_gaps_and_ignore_the_selected_window(bundle):
    """Incomplete history preserves gaps in the company's monthly return row."""
    peer = "ORCL"
    history = bundle["prices"][peer]
    bundle["prices"][peer] = history[history.index.to_period("M") != pd.Period("2026-07", freq="M")]
    items = [comparison_data(bundle, s, "EUR", False) for s in (bundle["symbol"], peer)]
    short = render_comparison(6, items, 6)
    assert short == render_comparison(6, items, 60)
    [panel] = render_theme(short).panels
    assert len(panel.data.columns) == 12
    assert panel.data.columns[-1] == "09/2026"
    assert panel.data.loc[peer, ["07/2026", "08/2026"]].isna().all()
    assert pd.notna(panel.data.loc[peer, "09/2026"])


def test_comparison_months_align_snapshots_from_different_months(bundle):
    """Keep the latest twelve columns when an independently refreshed peer is stale."""
    main = comparison_data(bundle, bundle["symbol"], "USD", False)
    stale = comparison_data(bundle | {"retrieved_at": "2026-09-30T23:59:59+00:00"}, "ORCL", "USD", False)
    stored = [ComparisonData.from_json(item.to_json()) for item in (main, stale)]

    [panel] = render_theme(render_comparison(6, stored, 6)).panels
    assert len(panel.data.columns) == 12
    assert panel.data.columns[-1] == "09/2026"
    assert pd.notna(panel.data.loc[main.name, "09/2026"])
    assert pd.notna(panel.data.loc[stale.name, "08/2026"])
    assert pd.isna(panel.data.loc[stale.name, "09/2026"])


def test_comparison_round_trip_preserves_nullable_price_gaps(bundle):
    """Preserve nullable pandas prices as gaps in stored and rendered drawdowns."""
    peer = "ORCL"
    history = bundle["prices"][peer]
    gap = history.index[-10]
    history["Close"] = history["Close"].astype("Float64")
    history.loc[gap, "Close"] = pd.NA

    main = comparison_data(bundle, bundle["symbol"], "USD", False)
    item = ComparisonData.from_json(comparison_data(bundle, peer, "USD", False).to_json())
    assert item.daily[gap.isoformat()] is None
    [rebased] = render_theme(render_comparison(5, [main, item], 6)).panels
    assert gap not in rebased.data.index
    [drawdowns] = render_theme(render_comparison(7, [main, item], 6)).panels
    assert pd.isna(drawdowns.data.loc[gap, peer])
    assert pd.notna(drawdowns.data.loc[gap, main.name])


@pytest.mark.parametrize("days, reason", [
    (["2026-10-29"], "Keine gemeinsamen Vergleichstage."),
    (["2025-01-03", "2026-10-29"], "Zu wenige Kurse im Vergleichszeitraum."),
])
def test_comparison_requires_two_common_days_in_the_window(bundle, days, reason):
    """Do not show a rebased comparison with an empty or single-point overlap."""
    peer = "ORCL"
    bundle["prices"][peer] = bundle["prices"][peer].loc[pd.to_datetime(days)]
    items = [comparison_data(bundle, s, "USD", False) for s in (bundle["symbol"], peer)]
    assert render_comparison(5, items, 6).reason == reason
    assert render_comparison(13, items[1:], 6).reason == "Zu wenige Kurse im Vergleichszeitraum."


def test_comparison_risk_keeps_valid_rows_when_a_peer_has_one_price(bundle):
    """A one-session listing leaves only its own risk row unavailable."""
    peer = "ORCL"
    bundle["prices"][peer] = bundle["prices"][peer].iloc[-1:]
    main, short = [comparison_data(bundle, s, "USD", False) for s in (bundle["symbol"], peer)]
    reason = f"Zu wenige Kurse im Vergleichszeitraum für {peer}."

    analysis = render_theme(render_comparison(8, [main, short], 6))
    [panel] = analysis.panels
    [single] = render_theme(render_comparison(8, [main], 6)).panels
    pd.testing.assert_series_equal(panel.data.loc[main.name], single.data.loc[main.name])
    assert panel.data.loc[peer].isna().all()
    assert reason in analysis.note
    assert render_comparison(8, [short], 6).reason == reason


def test_comparison_rejects_empty_and_mixed_variants():
    """A comparison needs a selection with a shared currency and return basis."""
    assert render_comparison(5, [], 6).reason == "Keine Vergleichsunternehmen verfügbar."
    items = [ComparisonData("A", "A", "USD", False), ComparisonData("B", "B", "EUR", False)]
    assert render_comparison(5, items, 6).reason.startswith("Währung oder Renditebasis")


def test_comparison_json_validates_variant_types():
    """The snapshot codec rejects incompatible field types."""
    stored = json.loads(ComparisonData("A", "A", "EUR", True).to_json())
    stored["total"] = "true"
    with pytest.raises(TypeError, match="incompatible value"):
        ComparisonData.from_json(json.dumps(stored))


def test_fx_is_directional_and_never_uses_future_or_stale_rates():
    days = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-10"])
    raw = {
        "MSFT": pd.DataFrame({"Close": [100, 100, 100]}, index=days),
        "EURUSD=X": pd.DataFrame({"Close": [2]}, index=days[1:2]),
    }
    actual = prices(
        {"prices": raw, "currencies": {"MSFT": "USD"}}, ("MSFT",), "EUR", False
    ).MSFT
    assert np.isnan(actual.iloc[0])
    assert actual.iloc[1] == 50
    assert np.isnan(actual.iloc[2])
    # A native EUR series does not depend on FX being available.
    raw = {"SAP.DE": pd.DataFrame({"Close": [100, 110, 120]}, index=days)}
    assert (
        prices(
            {"prices": raw, "currencies": {"SAP.DE": "EUR"}}, ("SAP.DE",), "EUR", False
        ).iloc[-1, 0]
        == 120
    )


def test_fcf_mismatch_is_rejected(bundle):
    bundle["cash"].loc["Free Cash Flow"] *= 2
    with pytest.raises(ValueError, match="Anbieter-FCF"):
        cash(bundle)


@pytest.mark.parametrize("reported_revenue", [False, True])
def test_shared_revenue_in_annual_and_quarterly_charts(bundle, reported_revenue):
    """Revenue, margins and growth use the same source per period and preserve gaps."""
    for resource, start in (("income", "2022-12-31"), ("quarter_income", "2022-09-30")):
        periods = pd.date_range(start, periods=4, freq=pd.DateOffset(years=1))
        rows = {
            "Gross Profit": [30, 60, 60, 60],
            "Cost Of Revenue": [20, 40, np.nan, 40],
            "Operating Revenue": [999] * 4,
            "Operating Income": [40] * 4,
            "Net Income": [20] * 4,
        }
        if reported_revenue:
            rows["Total Revenue"] = [np.nan, np.nan, np.nan, 105]
        bundle[resource] = pd.DataFrame(rows, index=periods).T * 1e9

    panels = {panel.title: panel for panel in build(10, bundle).panels}
    latest = 105 if reported_revenue else 100
    for label, resource in (("Jahr", "income"), ("Quartal", "quarter_income")):
        revenue = panels[f"{label} · Umsatz und Gewinn"].data["Umsatz"]
        margins = panels[f"{label} · Margen"].data
        growth = panels[f"{label} · Umsatzwachstum zum Vorjahr"].data["Umsatzwachstum"]
        pd.testing.assert_index_equal(revenue.index, bundle[resource].columns)
        np.testing.assert_allclose(revenue, [50, 100, np.nan, latest])
        np.testing.assert_allclose(margins.iloc[1], [60, 40, 20])
        assert margins.iloc[2].isna().all()
        np.testing.assert_allclose(margins.iloc[3], np.array([60, 40, 20]) / latest * 100)
        np.testing.assert_allclose(growth, [np.nan, 100, np.nan, np.nan])
        assert panels[f"{label} · Margen"].figure.data[0].connectgaps is False


@pytest.mark.parametrize("topic", [9, 21, 22])
@pytest.mark.parametrize("missing_all", [False, True])
def test_shared_revenue_in_annual_cashflow_and_investment_ratios(bundle, topic, missing_all):
    """Every annual ratio uses derived revenue and gaps leave other charts available."""
    expected = build(topic, bundle).panels[1].data
    income = bundle["income"]
    fallback, gap, reported = income.columns[-3:]
    income.loc["Operating Revenue"] = 999e9
    if missing_all:
        income.loc["Total Revenue"] = np.nan
    else:
        income.loc["Cost Of Revenue"] = income.loc["Total Revenue"] - income.loc["Gross Profit"]
        income.loc["Total Revenue", [fallback, gap]] = np.nan
        income.loc["Cost Of Revenue", gap] = np.nan
        income.loc["Cost Of Revenue", reported] = 1e9

    panels = build(topic, bundle).panels
    if missing_all:
        assert len(panels) == 1
    else:
        actual = panels[1].data
        pd.testing.assert_frame_equal(actual.drop(index=gap), expected.drop(index=gap))
        assert actual.loc[gap].isna().all()


@pytest.mark.parametrize("net_income_present", [True, False])
def test_shared_revenue_all_missing_in_income_charts(bundle, net_income_present):
    """Reported net income remains usable even with no revenue in either statement."""
    for resource in ("income", "quarter_income"):
        income = bundle[resource]
        income.loc["Total Revenue"] = np.nan
        if not net_income_present:
            income.loc["Net Income"] = np.nan

    theme = compute_theme(10, bundle)
    if net_income_present:
        assert theme.status == "ok"
        assert [panel.title for panel in theme.panels] == [
            "Jahr · Umsatz und Gewinn", "Quartal · Umsatz und Gewinn",
        ]
    else:
        assert theme.status == "unavailable"
        assert not theme.panels


def test_shared_revenue_all_missing_with_no_cashflows_or_profit(bundle):
    """The cashflow breakdown still reports unavailable when every panel lacks data."""
    bundle["income"].loc[["Total Revenue", "Net Income"]] = np.nan
    bundle["cash"].loc[:, :] = np.nan

    theme = compute_theme(22, bundle)
    assert theme.status == "unavailable"
    assert not theme.panels


def test_financial_currency_and_reverse_dcf_snapshot_are_checked(bundle):
    bundle["info"]["financialCurrency"] = None
    with pytest.raises(ValueError, match="Berichtswährung"):
        build(9, bundle)
    bundle["info"]["financialCurrency"] = "USD"
    bundle["info"]["marketCap"] *= 2
    with pytest.raises(ValueError, match="5 %"):
        build(27, bundle)


@pytest.mark.parametrize("fcf", [-1e10, 0.0])
def test_reverse_dcf_with_nonpositive_base_shows_the_implied_year_three_cash_flow(
    bundle, fcf
):
    """AC5: a base FCF <= 0 solves F in year 3 for 8..12 % and states the parameters."""
    year = bundle["cash"].columns[-1]
    operating = bundle["cash"].loc["Operating Cash Flow", year]
    bundle["cash"].loc["Capital Expenditure", year] = -(operating - fcf)
    bundle["cash"].loc["Free Cash Flow", year] = fcf
    analysis = build(27, bundle)
    [panel] = analysis.panels
    assert panel.title == "Im Preis implizierter FCF in Jahr 3"
    assert panel.unit == "Mrd. USD"
    rates = [0.08, 0.09, 0.10, 0.11, 0.12]
    assert list(panel.data.index) == [8.0, 9.0, 10.0, 11.0, 12.0]
    cap = bundle["info"]["marketCap"]
    np.testing.assert_allclose(
        panel.data.iloc[:, 0], [implied_target_fcf(fcf, cap, r) / 1e9 for r in rates]
    )
    assert panel.data.iloc[:, 0].is_monotonic_increasing  # higher return, more cash
    for parameter in (
        "3 Anlaufjahre",
        "5,0 % Wachstum p. a. bis Jahr 10",
        "2,5 % ewiges Wachstum",
    ):
        assert parameter in analysis.note


def test_reverse_dcf_with_positive_base_keeps_the_implied_growth(bundle):
    titles = [panel.title for panel in build(27, bundle).panels]
    assert titles == ["Szenariowert USD je Aktie", "Im Preis impliziertes Wachstum"]


def test_pe_only_uses_known_consecutive_earnings_and_invalidates_gaps():
    eps = pd.to_datetime(
        ["2025-01-15", "2025-04-15", "2025-07-15", "2025-10-15", "2026-04-15"]
    )
    dates = pd.date_range("2025-10-15", "2026-04-17")
    bundle = {
        "symbol": "MSFT",
        "earnings": pd.DataFrame({"Reported EPS": [1] * 5}, index=eps),
        "prices": {"MSFT": pd.DataFrame({"Close": 100}, index=dates)},
    }
    result = pe_series(bundle)
    assert np.isnan(result.iloc[0])
    assert result.iloc[1] == 25
    assert np.isnan(result.loc["2026-04-16"])


def test_missing_optional_resource_does_not_affect_other_topics(bundle):
    del bundle["options"]
    assert build(9, bundle).panels
    with pytest.raises(AnalysisUnavailable, match="keine ausreichenden"):
        build(19, bundle)


def test_groups_cover_every_topic_exactly_once():
    topics = [topic for groups in TAB_GROUPS.values() for group in groups.values() for topic in group]
    assert sorted(topics) == sorted(TITLES)
    assert len(TITLES) == 39
    assert set(range(1, 40)) == set(topics)
    assert list(TAB_GROUPS["Technik"])[:3] == [SIGNAL_AREA, "Trend & Marken", "Momentum"]
    assert TAB_GROUPS["Technik"][SIGNAL_AREA] == ()
    assert 30 in TAB_GROUPS["Technik"]["Trend & Marken"]
    assert TAB_GROUPS["Technik"]["Momentum"] == (31, 32, 33)
    assert TAB_GROUPS["Technik"]["Volatilität"] == (34, 35)
    assert TAB_GROUPS["Technik"]["Volumen"] == (4, 36, 37, 38)
    assert 27 in TAB_GROUPS["Fundamental"]["Bewertung"]
    assert TAB_GROUPS[FUNDAMENTAL_AREA][FILINGS_AREA] == (39,)
    assert list(TAB_GROUPS[FUNDAMENTAL_AREA])[-2:] == [FILINGS_AREA, VALUATION_AREA]
    assert 19 in TAB_GROUPS["Sentiment"]["Optionen"]


@pytest.mark.parametrize("company", DEFAULT_COMPANIES, ids=lambda c: c.symbol)
def test_ui_all_topics_offline_and_return_to_depot(monkeypatch, company):
    """AC1: render all available themes and stored reasons through the directory source."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def forbidden(*args, **kwargs):
        """Fail if the dashboard calls any legacy analysis logic."""
        raise AssertionError("Demo attempted to compute or fetch analysis data")

    monkeypatch.setattr("portfolio_dashboard.snapshot_source.shared_demo_source",
                        lambda: SnapshotSource.from_dir(DEMO_SNAPSHOT_DIR))
    for target in (
        "portfolio_dashboard.exploration.data.fetch",
        "portfolio_dashboard.exploration.demo.demo_bundle",
        "portfolio_dashboard.exploration.charts.build",
        "portfolio_dashboard.exploration.summary.compute_key_figures",
        "portfolio_dashboard.exploration.technical_card.compute_signal_card",
        "portfolio_dashboard.fundamentals_loader.FundamentalsLoader.load",
        "portfolio_dashboard.technicals.technical_signals",
        "portfolio_dashboard.exploration.comparison.render_comparison",
    ):
        monkeypatch.setattr(target, forbidden)
    app = AppTest.from_file(
        str(Path(__file__).parents[1] / "app.py"), default_timeout=30
    ).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.selectbox(key=COMPANY_KEY).set_value(repr(company.key)).run()
    app.multiselect(key=COMPARE_KEY).set_value([]).run()
    assert not app.exception
    assert app.header[0].value == company.name
    coordinator = app.session_state["demo.coordinator"]
    figures, signal = coordinator.analysis_header(company.symbol)
    assert [(m.label, m.value) for m in app.metric] == [(f.label, f.value) for f in figures.figures]
    assert all(f"**{field.value}**" in [m.value for m in app.markdown] for field in signal.fields)
    variants = coordinator.analysis_results(company.symbol)
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA
    for tab, groups in TAB_GROUPS.items():
        app.radio(key=AREA_RADIO_KEY).set_value(tab).run()
        for group, topics in groups.items():
            if not topics:
                continue
            app.segmented_control(key=GROUP_KEYS[tab]).set_value(group).run()
            assert not app.exception, group
            if group == FILINGS_AREA:
                assert {CURRENCY_KEY, RETURN_KEY, MONTHS_KEY}.isdisjoint(
                    control.key for control in app.segmented_control
                )
            else:
                assert app.segmented_control(key=CURRENCY_KEY).value == "EUR"
                for key in (RETURN_KEY, MONTHS_KEY):
                    assert app.segmented_control(key=key).value is not None
            titles = [m.value for m in app.markdown]
            for topic in topics:
                assert f"**{TITLES[topic]}**" in titles, (group, topic)
            details = [e for e in app.expander if e.label == "Details"]
            themes = [ThemeData.from_json(variants[
                f"theme:{topic}:{THEME_CONTROLS[topic].variant('EUR', True, 12)}"
            ]) for topic in topics]
            expected = sum(theme.status == "ok" for theme in themes)
            assert len(details) == expected, group
            assert len(app.get("plotly_chart")) >= sum(
                any(panel.kind != "table" for panel in theme.panels) for theme in themes
            ), group
            assert [e.label for e in app.expander][-3:] == [
                "Glossar – Kennzahlen",
                "Glossar – Diagramme",
                "Glossar – Datenquellen",
            ]
            assert [w.value for w in app.warning] == [t.reason for t in themes if t.status != "ok"]
    app.radio(key=AREA_RADIO_KEY).set_value("Depot").run()
    assert not app.exception
    assert app.dataframe[0].value["Instrument"].tolist() == [
        "Demo-Aktie A",
        "Demo-Fonds B",
    ]


def test_filing_events_demo_renders_table_link_csv_and_xetra_coverage(monkeypatch):
    """AC4 and AC5 exercise the SEC theme from the dashboard's normal entry point."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def forbidden(*args, **kwargs):
        """Fail on any attempt to fetch filings in demo mode."""
        raise AssertionError("Demo attempted an EDGAR fetch")

    monkeypatch.setattr("portfolio_dashboard.edgar.filing_events", forbidden)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).set_value(FILINGS_AREA).run()
    assert not app.exception
    assert "**Meldungen (SEC)**" in [m.value for m in app.markdown]
    assert len(app.dataframe) == 2  # Card and its Details panel.
    table = app.dataframe[0]
    assert list(table.value) == ["Datum", "Formular", "Items", "Bezeichnung", "Kritisch", "Link"]
    assert table.value["Formular"].tolist() == ["8-K", "10-Q"]
    assert table.value["Kritisch"].tolist() == [True, False]
    assert table.value["Link"].str.startswith("https://example.invalid/").all()
    assert '"type": "link"' in table.proto.columns
    assert len(app.get("download_button")) == 1
    assert app.button(key="handbook-open-exploration-39-sec-meldungen")
    assert any("Synthetische Demonstration" in caption.value for caption in app.caption)
    xetra = next(company for company in DEFAULT_COMPANIES if company.exchange == "GER")
    app.selectbox(key=COMPANY_KEY).set_value(repr(xetra.key)).run()
    assert not app.exception
    assert [warning.value for warning in app.warning] == ["Noch nicht angebunden (edgar_us_only)."]
    assert not app.dataframe


def test_snapshot_controls_reuse_company_files_and_overlay_common_days(monkeypatch):
    """AC2/AC3: each chosen file is read once and the plotted lines align at 100."""
    from collections import Counter

    reads = Counter()

    class CountingSource(SnapshotSource):
        """Record every object lookup before the source's byte cache."""

        def read_object(self, entry, *, live=False):
            """Record the request and serve the synthetic directory object."""
            reads[entry["object"]] += 1
            return super().read_object(entry, live=live)

    source = CountingSource.from_dir(DEMO_SNAPSHOT_DIR)
    monkeypatch.setattr("portfolio_dashboard.snapshot_source.shared_demo_source", lambda: source)
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert sum(count for name, count in reads.items() if name.startswith("analysis/")) == 1
    app.multiselect(key=COMPARE_KEY).set_value([repr(c.key) for c in DEFAULT_COMPANIES[1:3]]).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Rendite & Risiko").run()

    def comparison_plot():
        """Read the three visible series from the rendered comparison plot."""
        assert not app.exception and not app.warning
        chart = next(chart for chart in app.get("plotly_chart") if chart.proto.id.endswith("exploration.5.0"))
        traces = go.Figure(json.loads(chart.proto.spec)).data
        assert len(traces) == 3
        assert len({trace.x[0] for trace in traces}) == 1
        for trace in traces:
            values = np.frombuffer(base64.b64decode(trace.y["bdata"]), dtype=trace.y["dtype"])
            assert values[0] == 100
        frame = next(df.value for df in app.dataframe if list(df.value.columns) == [t.name for t in traces])
        np.testing.assert_allclose(frame.iloc[0], 100)
        return frame

    annual_eur = comparison_plot()
    app.segmented_control(key=CURRENCY_KEY).set_value("USD").run()
    annual_usd = comparison_plot()
    assert not annual_eur.equals(annual_usd)
    app.segmented_control(key=MONTHS_KEY).set_value(36).run()
    assert len(comparison_plot()) > len(annual_usd)
    app.segmented_control(key=RETURN_KEY).set_value("Kursrendite").run()
    comparison_plot()
    manifest = source.read_manifest()
    assert {name: count for name, count in reads.items() if name.startswith("analysis/")} == {
        manifest.files[f"analysis/{company.symbol}"]["object"]: 1 for company in DEFAULT_COMPANIES[:3]
    }


def test_missing_comparison_file_keeps_the_main_company_available(monkeypatch):
    """Explain a missing peer and still draw the selected company's stored theme."""
    read_results = SnapshotCoordinator.analysis_results
    peer = DEFAULT_COMPANIES[1]
    monkeypatch.setattr(SnapshotCoordinator, "analysis_results",
                        lambda self, key: {} if key == peer.symbol else read_results(self, key))
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.multiselect(key=COMPARE_KEY).set_value([repr(peer.key)]).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Rendite & Risiko").run()
    assert not app.exception
    assert any(f"Vergleichsdaten für {peer.name} fehlen" in w.value for w in app.warning)
    app.multiselect(key=COMPARE_KEY).set_value([]).run()
    assert not app.exception and not app.warning
    assert any(chart.proto.id.endswith("exploration.5.0") for chart in app.get("plotly_chart"))


def test_missing_stored_theme_has_an_explicit_reason():
    """An incomplete analysis file can omit just one theme variant."""
    with pytest.raises(AnalysisUnavailable, match="Thema fehlt im Snapshot"):
        _stored_theme(5, {}, [], "EUR", True, 12)


@pytest.mark.parametrize("state", ["empty-registry", "missing-header", "invalid-signal-card"])
def test_analysis_header_handles_incomplete_core_results(monkeypatch, tmp_path, state):
    """Report missing core data or an invalid card through the analysis entry point."""
    from test_snapshot_source import _copy_demo_snapshot, _rewrite_core

    updates = {
        "empty-registry": "DELETE FROM companies",
        "missing-header": "DELETE FROM results WHERE scope = 'analysis'",
        "invalid-signal-card": "UPDATE results SET payload = '\"invalid card\"' WHERE name = 'signal_card'",
    }
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(updates[state]))
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    monkeypatch.setattr("portfolio_dashboard.snapshot_source.shared_demo_source",
                        lambda: SnapshotSource.from_dir(directory))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception and not app.metric
    if state == "empty-registry":
        assert not app.selectbox
        assert "Keine Unternehmen im Snapshot verfügbar." in [item.value for item in app.info]
    elif state == "missing-header":
        assert "n. v. – Kennzahlen fehlen im Snapshot." in [item.value for item in app.caption]
        assert "n. v. – Technische Signale fehlen im Snapshot." in [item.value for item in app.warning]
    else:
        assert [item.value for item in app.warning] == [SNAPSHOT_UNAVAILABLE_MESSAGE]


@pytest.mark.parametrize(
    "resources,reason",
    [
        ({"errors": {"sec_events": "edgar_cik_not_found"}}, "Noch nicht angebunden.*edgar_cik_not_found"),
        ({"errors": {"sec_events": "edgar_user_agent_missing"}}, "Der SEC-User-Agent fehlt.*edgar_user_agent_missing"),
        ({"errors": {"sec_events": "timeout"}}, "n. v.*timeout"),
        ({}, "SEC-Meldungen fehlen im Snapshot"),
        ({"sec_events": ()}, "Keine passenden SEC-Meldungen"),
    ],
)
def test_sec_theme_explains_unavailable_and_empty_event_resources(resources, reason):
    """SEC coverage, configuration and empty states have distinct explanations."""
    with pytest.raises(AnalysisUnavailable, match=reason):
        build(SEC_EVENTS_TOPIC, resources)


def test_stored_sec_table_preserves_calendar_dates_links_and_critical_flags():
    """AC3: each SEC column keeps its meaning when read from the snapshot."""
    bundle = demo_bundle()
    theme = ThemeData.from_json(compute_theme(SEC_EVENTS_TOPIC, bundle).to_json())
    panel, = theme.panels
    assert panel.kind == "table"
    assert dict(zip(panel.columns, panel.column_types)) == {
        "Datum": "calendar_date", "Formular": "text", "Items": "text",
        "Bezeichnung": "text", "Kritisch": "boolean", "Link": "link",
    }
    analysis = render_theme(theme)
    assert analysis.source == "SEC EDGAR / Submissions"
    rows = analysis.panels[0].data
    assert type(rows["Datum"].iloc[0]) is date
    assert rows["Kritisch"].dtype == bool
    assert rows["Kritisch"].tolist() == [True, False]
    assert rows["Link"].tolist() == [event.link for event in bundle["sec_events"]]


@pytest.mark.parametrize("legacy_area", ["Analyse", "Unternehmensanalyse"])
def test_legacy_analysis_area_opens_technik(monkeypatch, legacy_area):
    """Both persisted area names open the default technical sub-area."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30)
    app.session_state[AREA_KEY] = legacy_area
    app.run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == TECHNIK_AREA
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA


def test_technik_opens_with_the_signal_card_offline(monkeypatch):
    """The first sub-area shows the card for the selected stock without any provider call."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def forbidden(*_):
        raise AssertionError("Demo attempted a provider fetch")

    monkeypatch.setattr("portfolio_dashboard.exploration.data.fetch", forbidden)
    monkeypatch.setattr("portfolio_dashboard.exploration.technical_card.compute_signal_card", forbidden)
    monkeypatch.setattr("portfolio_dashboard.technicals.technical_signals", forbidden)
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception and not app.warning
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == SIGNAL_AREA
    assert not app.get("plotly_chart")
    texts = [m.value for m in app.markdown]
    assert "**Technische Signale**" in texts
    _, card = app.session_state["demo.coordinator"].analysis_header("MSFT")
    fields = card.fields
    assert len(fields) == 13
    for field in fields:
        assert field.label in texts and f"**{field.value}**" in texts
    # Signale hides the control bar while keeping its persisted selections intact.
    assert {c.key for c in app.segmented_control}.isdisjoint({CURRENCY_KEY, RETURN_KEY, MONTHS_KEY})
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volumen").run()
    app.segmented_control(key=CURRENCY_KEY).set_value("USD").run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value(SIGNAL_AREA).run()
    assert CURRENCY_KEY not in {c.key for c in app.segmented_control}
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volumen").run()
    assert app.segmented_control(key=CURRENCY_KEY).value == "USD"
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value(SIGNAL_AREA).run()
    # A field's hint leads to its handbook section.
    app.button(key="handbook-open-exploration-signal-6-unterstuetzungen").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-unterstuetzungen" in app.get("html")[0].proto.body


def test_render_signal_card_shows_stored_warning():
    """An unavailable card can render from its stored warning alone."""
    app = AppTest.from_string(
        'from portfolio_dashboard.exploration.signal_card_data import SignalCardData\n'
        'from portfolio_dashboard.exploration.view import render_signal_card\n'
        'render_signal_card(SignalCardData((), reason="n. v. – Kursdaten fehlen."))\n',
        default_timeout=30,
    ).run()
    assert not app.exception
    assert [warning.value for warning in app.warning] == ["n. v. – Kursdaten fehlen."]
    assert not app.markdown


def test_remembered_indices_area_opens_the_depot_in_demo_mode(monkeypatch):
    """Märkte is not offered in the demo, so the removed Indizes area falls back to Depot."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30)
    app.session_state[AREA_KEY] = "Indizes"
    app.run()
    assert not app.exception and not app.error
    assert app.radio(key=AREA_RADIO_KEY).value == "Depot"
    assert "Indizes" not in app.radio(key=AREA_RADIO_KEY).options
    assert app.dataframe


def test_tabs_share_controls_and_remember_their_sub_area(monkeypatch):
    """Shared controls and the last sub-area survive navigation through the dashboard."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.selectbox(key=COMPANY_KEY).select_index(1).run()
    company = app.selectbox(key=COMPANY_KEY).value
    comparisons = app.multiselect(key=COMPARE_KEY).value
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Rendite & Risiko").run()
    app.segmented_control(key=CURRENCY_KEY).set_value("USD").run()
    app.segmented_control(key=RETURN_KEY).set_value("Kursrendite").run()
    app.segmented_control(key=MONTHS_KEY).set_value(36).run()

    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    assert not app.exception
    assert app.selectbox(key=COMPANY_KEY).value == company
    assert app.multiselect(key=COMPARE_KEY).value == comparisons
    assert app.segmented_control(key=CURRENCY_KEY).value == "USD"
    assert app.segmented_control(key=RETURN_KEY).value == "Kursrendite"
    assert app.segmented_control(key=MONTHS_KEY).value == 36
    assert app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).value == "Geschäft"

    app.radio(key=AREA_RADIO_KEY).set_value("Depot").run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    assert not app.exception
    assert app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).value == "Rendite & Risiko"
    assert app.selectbox(key=COMPANY_KEY).value == company


@pytest.mark.parametrize("missing_object", [False, True], ids=["missing-entry", "missing-object"])
def test_tab_remembers_sub_area_when_a_company_has_no_analysis(monkeypatch, tmp_path, missing_object):
    """A missing analysis must not discard the tab's last sub-area."""
    from test_snapshot_source import (
        _copy_demo_snapshot,
        _load_manifest,
        _write_manifest,
    )

    directory = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(directory)
    if missing_object:
        (directory / manifest["files"]["analysis/ORCL"]["object"]).unlink()
    else:
        manifest["files"].pop("analysis/ORCL")
        _write_manifest(directory, manifest)
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    monkeypatch.setattr("portfolio_dashboard.snapshot_source.shared_demo_source",
                        lambda: SnapshotSource.from_dir(directory))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    app.multiselect(key=COMPARE_KEY).set_value([]).run()
    app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).set_value("Bewertung").run()
    app.segmented_control(key=MONTHS_KEY).set_value(36).run()
    company = app.selectbox(key=COMPANY_KEY).value
    app.selectbox(key=COMPANY_KEY).set_value(repr(DEFAULT_COMPANIES[1].key)).run()
    assert not app.exception
    assert any("Analysedaten noch nicht berechnet · Letzter Lauf: 23.10.2026, 12:00 UTC" in i.value for i in app.info)
    assert [control.key for control in app.segmented_control] == [GROUP_KEYS[FUNDAMENTAL_AREA]]
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.selectbox(key=COMPANY_KEY).set_value(company).run()
    app.radio(key=AREA_RADIO_KEY).set_value(FUNDAMENTAL_AREA).run()
    assert not app.exception
    assert app.segmented_control(key=GROUP_KEYS[FUNDAMENTAL_AREA]).value == "Bewertung"
    assert app.multiselect(key=COMPARE_KEY).value == []
    assert app.segmented_control(key=MONTHS_KEY).value == 36


def test_failed_live_refresh_preserves_old_snapshot(monkeypatch):
    """A failing snapshot read warns without throwing and keeps the selected company."""
    from portfolio_dashboard.exploration import view
    from portfolio_dashboard.snapshot_source import SnapshotError

    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(DEMO_SNAPSHOT_DIR))

    def fail(key):
        """Simulate an unreadable analysis object."""
        raise SnapshotError("n. v. – Snapshot vorübergehend nicht lesbar.")

    monkeypatch.setattr(coordinator, "analysis_results", fail)

    def wrapper():
        import streamlit as st

        from portfolio_dashboard.exploration import view

        view.render(demo=False, snapshot=st.session_state["snapshot"])

    app = AppTest.from_function(wrapper, default_timeout=30)
    app.session_state["snapshot"] = coordinator
    app.run()
    assert not app.exception
    assert any("vorübergehend nicht lesbar" in w.value for w in app.warning)
    assert app.selectbox(key=view.COMPANY_KEY).value is not None


def _trend_bundle(closes, *, currency="USD", symbol="SYNTH", start="2024-01-02"):
    """Build a minimal synthetic bundle for theme 30 chart-data tests."""
    index = pd.bdate_range(start, periods=len(closes))
    return {
        "symbol": symbol,
        "name": "Synthetik AG",
        "comparison_symbols": (symbol,),
        "names": {symbol: f"Synthetik AG ({symbol})"},
        "currencies": {symbol: currency},
        "prices": {symbol: pd.DataFrame({"Close": closes}, index=index)},
        "info": {"currency": currency},
        "retrieved_at": "2026-10-31T12:00:00+00:00",
    }


def test_trend_chart_marks_single_golden_cross_and_excludes_outside_window():
    """AC1: single upward SMA50/SMA200 cross in window gives one Golden Cross marker."""
    # 150 days at 120, 150 days at 80 (SMA50=80 < SMA200=90), then 60 days at 140.
    # For k in 1..50 after index 299:
    #   SMA50(299+k)  = 80 + 1.2*k
    #   SMA200(299+k) = 90 + 0.1*k   (140 replaces 120, +20/200 = +0.1 per day)
    # Equality at 80 + 1.2*k = 90 + 0.1*k -> 1.1*k = 10 -> k = 9.09..., so first k with
    # SMA50 > SMA200 is k = 10 (index 309).
    closes = [120.0] * 150 + [80.0] * 150 + [140.0] * 60
    synthetic = _trend_bundle(closes)
    expected_date = synthetic["prices"]["SYNTH"].index[309]

    analysis = build(30, synthetic, months=6)
    fig = analysis.panels[0].figure
    golden = [trace for trace in fig.data if trace.name == "Golden Cross"]
    death = [trace for trace in fig.data if trace.name == "Death Cross"]
    assert len(golden) == 1
    assert list(golden[0].x) == [expected_date]
    assert golden[0].marker.symbol == "triangle-up"
    assert "%{x|" in golden[0].hovertemplate
    assert death == []

    # Mirror series crosses downward once (Death Cross) at the same index 309.
    mirror = _trend_bundle([80.0] * 150 + [120.0] * 150 + [60.0] * 60)
    mirror_fig = build(30, mirror, months=6).panels[0].figure
    mirror_death = [trace for trace in mirror_fig.data if trace.name == "Death Cross"]
    assert len(mirror_death) == 1
    assert list(mirror_death[0].x) == [mirror["prices"]["SYNTH"].index[309]]
    assert mirror_death[0].marker.symbol == "triangle-down"
    assert [trace for trace in mirror_fig.data if trace.name == "Golden Cross"] == []

    # Extending 200 flat days after the cross pushes index 309 outside the 6-month window.
    later = _trend_bundle(closes + [140.0] * 200)
    later_fig = build(30, later, months=6).panels[0].figure
    assert [trace for trace in later_fig.data if trace.name == "Golden Cross"] == []
    assert [trace for trace in later_fig.data if trace.name == "Death Cross"] == []


def test_trend_chart_smas_match_technical_signals_and_use_full_history():
    """AC2: last-date SMAs match technical_signals to 2 decimals; full history seeds SMA200."""
    t = np.arange(450)
    closes = 100.0 + 0.15 * t + 8.0 * np.sin(t / 15.0)
    synthetic = _trend_bundle(closes, currency="EUR", symbol="SYNTH.DE")

    analysis_usd_ctrl = build(30, synthetic, currency="USD", total=True, months=6)
    analysis_eur_ctrl = build(30, synthetic, currency="EUR", total=False, months=6)
    panel = analysis_usd_ctrl.panels[0]
    table = panel.data

    # Currency and total-return controls do not alter the trading-currency series.
    pd.testing.assert_frame_equal(table, analysis_eur_ctrl.panels[0].data)
    assert panel.unit == "EUR"
    assert panel.figure.layout.yaxis.title.text == "EUR"
    assert table.index.name == "Datum"
    assert list(table.columns) == ["Schlusskurs", "SMA20", "SMA50", "SMA200"]
    # 450 sessions total with a 6-month window: SMA200 exists from the very first visible day.
    assert not pd.isna(table["SMA200"].iloc[0])

    _, decimals = decimal_closes(synthetic["prices"]["SYNTH.DE"]["Close"])
    signals = technical_signals(decimals, "EUR")
    traces = {trace.name: trace for trace in panel.figure.data}
    for col, expected in (
        ("SMA20", signals.sma20),
        ("SMA50", signals.sma50),
        ("SMA200", signals.sma200),
    ):
        assert expected is not None
        assert round(Decimal(str(table[col].iloc[-1])), 2) == round(expected, 2)
        assert round(Decimal(str(traces[col].y[-1])), 2) == round(expected, 2)


def test_trend_chart_support_bands_match_zones_and_highlight_next_support(bundle):
    """AC3: bands match technical_signals.zones in count and bounds; next_support is highlighted."""
    analysis = build(30, bundle, months=12)
    fig = analysis.panels[0].figure
    _, decimals = decimal_closes(bundle["prices"][bundle["symbol"]]["Close"])
    signals = technical_signals(decimals, bundle["currencies"][bundle["symbol"]])

    assert signals.zones and signals.next_support is not None
    shapes = list(fig.layout.shapes)
    annotations = list(fig.layout.annotations)
    assert len(shapes) == len(signals.zones)
    assert len(annotations) == len(signals.zones)

    highlighted_indices = []
    for index, (shape, annotation, zone) in enumerate(zip(shapes, annotations, signals.zones)):
        low, high = support_band_bounds(zone)
        assert shape.type == "rect"
        assert shape.y0 == pytest.approx(low)
        assert shape.y1 == pytest.approx(high)
        assert annotation.text == f"Stärke {zone.strength}"
        if shape.line.width and shape.line.width > 0:
            highlighted_indices.append(index)

    expected_highlight = signals.zones.index(signals.next_support)
    assert highlighted_indices == [expected_highlight]
    assert shapes[expected_highlight].opacity > max(
        s.opacity for i, s in enumerate(shapes) if i != expected_highlight
    )
    takeaway = headline(analysis)
    assert signals.trend.value in takeaway
    assert f"Stärke {signals.next_support.strength}" in takeaway

    # Strictly falling series has no support below the current close, only resistances above it.
    falling = _trend_bundle(np.linspace(200.0, 50.0, 260))
    falling_analysis = build(30, falling, months=12)
    assert not [s for s in falling_analysis.panels[0].figure.layout.shapes if s.fillcolor == UP]
    assert "keine Unterstützung unter dem Kurs" in headline(falling_analysis)


def test_trend_chart_resistance_bands_match_zones_and_highlight_next_resistance():
    """Bands above the price mirror the supports in a second colour; the nearest one is highlighted."""
    t = np.arange(450)
    synthetic = _trend_bundle(100.0 + 0.15 * t + 8.0 * np.sin(t / 15.0))
    analysis = build(30, synthetic, months=12)
    fig = analysis.panels[0].figure
    _, decimals = decimal_closes(synthetic["prices"]["SYNTH"]["Close"])
    signals = technical_signals(decimals, "USD")
    assert signals.resistance_zones and signals.next_resistance is not None

    shapes = [s for s in fig.layout.shapes if s.fillcolor == DOWN]
    assert len(shapes) == len(signals.resistance_zones)
    # Supports keep their bands and colour; resistances are drawn after them.
    assert len([s for s in fig.layout.shapes if s.fillcolor == UP]) == len(signals.zones)
    annotations = list(fig.layout.annotations)[len(signals.zones):]
    highlighted = []
    for index, (shape, annotation, zone) in enumerate(zip(shapes, annotations, signals.resistance_zones)):
        low, high = support_band_bounds(zone)
        assert shape.y0 == pytest.approx(low)
        assert shape.y1 == pytest.approx(high)
        assert annotation.text == f"Stärke {zone.strength}"
        if shape.line.width:
            highlighted.append(index)
    assert highlighted == [signals.resistance_zones.index(signals.next_resistance)]
    takeaway = headline(analysis)
    assert f"nächster Widerstand bei {format_price(signals.next_resistance.price, 'USD')}" in takeaway
    assert f"Stärke {signals.next_resistance.strength})" in takeaway

    # A close at its high has no resistance: no red band, and the takeaway says why.
    at_high = build(30, _trend_bundle(np.linspace(50.0, 200.0, 260)), months=12)
    assert not [s for s in at_high.panels[0].figure.layout.shapes if s.fillcolor == DOWN]
    assert "nächster Widerstand: n. v. (kein Widerstand über dem Kurs)" in headline(at_high)


def test_trend_chart_y_axis_excludes_off_range_zones():
    """Issue #251: distant historical zones must not stretch the visible y-axis."""
    t = np.arange(1500)
    crash = np.concatenate([
        280.0 + 20.0 * np.sin(t / 12.0),
        np.linspace(280.0 + 20.0 * np.sin(1499 / 12.0), 100.0, 300),
        100.0 + 5.0 * np.sin(np.arange(200) / 10.0),
    ])
    rally = np.concatenate([
        40.0 + 4.0 * np.sin(t / 12.0),
        np.linspace(40.0 + 4.0 * np.sin(1499 / 12.0), 200.0, 300),
        200.0 + 5.0 * np.sin(np.arange(200) / 10.0),
    ])
    for closes, far_color, expect_above in ((crash, DOWN, True), (rally, UP, False)):
        synthetic = _trend_bundle(closes, start="2018-01-02")
        analysis = build(30, synthetic, months=12)
        panel = analysis.panels[0]
        fig = panel.figure
        _, decimals = decimal_closes(synthetic["prices"]["SYNTH"]["Close"])
        signals = technical_signals(decimals, "USD")

        visible = panel.data.to_numpy(dtype=float)
        visible_low = float(np.nanmin(visible))
        visible_high = float(np.nanmax(visible))
        pad = (visible_high - visible_low) * 0.05

        assert fig.layout.yaxis.range is not None
        y_low, y_high = fig.layout.yaxis.range
        assert y_low == pytest.approx(visible_low - pad)
        assert y_high == pytest.approx(visible_high + pad)

        # Off-range zone stays in shapes (and signals/takeaway stay unchanged) but outside y-axis.
        far_zones = [s for s in fig.layout.shapes if s.fillcolor == far_color]
        if expect_above:
            assert any(s.y0 > y_high for s in far_zones)
            assert len(far_zones) == len(signals.resistance_zones)
        else:
            assert any(s.y1 < y_low for s in far_zones)
            assert len(far_zones) == len(signals.zones)
        assert signals.trend.value in headline(analysis)

        # Slicing a stored 60-month result refits the y-axis to the shorter 12-month window.
        sliced = render_theme(slice_window(compute_theme(30, synthetic, months=60), 12))
        assert list(sliced.panels[0].figure.layout.yaxis.range) == pytest.approx([y_low, y_high])


def test_trend_chart_short_history_omits_sma200_and_notes_reason():
    """AC4: 150 sessions omit the SMA200 trace and note the missing-history reason."""
    closes = np.linspace(100.0, 130.0, 150)
    synthetic = _trend_bundle(closes)

    analysis = build(30, synthetic, months=12)
    panel = analysis.panels[0]
    trace_names = [trace.name for trace in panel.figure.data]
    assert "Schlusskurs" in trace_names
    assert "SMA20" in trace_names
    assert "SMA50" in trace_names
    assert "SMA200" not in trace_names
    assert "Golden Cross" not in trace_names
    assert "Death Cross" not in trace_names
    assert panel.data["SMA200"].isna().all()

    expected_note = "SMA200 n. v. – weniger als 200 Handelstage"
    assert expected_note in headline(analysis)
    assert expected_note in analysis.note

    # Very short history (< 20 sessions) draws only the close line without failing.
    tiny = build(30, _trend_bundle(np.linspace(100.0, 105.0, 10)), months=6)
    assert [trace.name for trace in tiny.panels[0].figure.data] == ["Schlusskurs"]
    assert expected_note in headline(tiny)

    # Empty or non-positive last close raises AnalysisUnavailable instead of showing 0.
    with pytest.raises(AnalysisUnavailable):
        build(30, _trend_bundle([np.nan, np.inf]), months=6)
    with pytest.raises(AnalysisUnavailable):
        build(30, _trend_bundle([100.0, 0.0]), months=6)


def test_technik_trend_and_marken_renders_takeaway_details_and_handbook_hints(monkeypatch):
    """UI check: Technik > Trend & Marken shows card, takeaway, Details table and 4.1/4.5/4.7 hints."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Trend & Marken").run()
    assert not app.exception and not app.warning
    assert f"**{TITLES[30]}**" in [m.value for m in app.markdown]
    captions = [c.value for c in app.caption]
    assert any("Trend: Aufwärtstrend" in text and "Stärke 2" in text for text in captions)
    assert list(app.dataframe[0].value.columns) == ["Schlusskurs", "SMA20", "SMA50", "SMA200"]
    # Handbook hint offers jumps to sections 4.1, 4.5 and 4.7.
    for anchor in ("trend", "unterstuetzungen", "kreuzungen"):
        assert app.button(key=f"handbook-open-exploration-30-{anchor}") is not None
    app.button(key="handbook-open-exploration-30-kreuzungen").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-kreuzungen" in app.get("html")[0].proto.body


def _sine_closes(count=450):
    """Trending, oscillating closes: RSI and MACD move through their ranges."""
    t = np.arange(count)
    return 100.0 + 0.15 * t + 8.0 * np.sin(t / 15.0)


def _benchmark_bundle(stock, benchmark, *, price_benchmark=None, currency="USD"):
    """Build a bundle with the stock plus SPY and ^GSPC (USD), unadjusted equal to adjusted."""
    bundle = _trend_bundle(stock, currency=currency)
    index = bundle["prices"]["SYNTH"].index
    if currency == "EUR":
        bundle["prices"]["EURUSD=X"] = pd.DataFrame({"Close": 1.25}, index=index)
    for symbol, closes in (("SPY", benchmark), ("^GSPC", benchmark if price_benchmark is None else price_benchmark)):
        bundle["prices"][symbol] = pd.DataFrame({"Close": closes, "Adj Close": closes}, index=index)
        bundle["currencies"][symbol] = "USD"
    bundle["prices"]["SYNTH"]["Adj Close"] = stock
    return bundle


def test_rsi_theme_uses_the_full_history_and_matches_the_signal_rsi():
    """AC2: the last charted RSI equals technicals.rsi to 2 decimals; window values are not re-seeded."""
    synthetic = _trend_bundle(_sine_closes())
    analysis = build(31, synthetic, months=6)
    panel = analysis.panels[0]
    _, decimals = decimal_closes(synthetic["prices"]["SYNTH"]["Close"])
    table = panel.data["RSI (14)"]
    assert round(table.iloc[-1], 2) == round(float(rsi(decimals)), 2)
    assert round(float(panel.figure.data[0].y[-1]), 2) == round(float(rsi(decimals)), 2)
    assert 0 < len(table) < 450
    # The first visible day carries the RSI of the whole history before it, not a restart.
    first = list(synthetic["prices"]["SYNTH"].index).index(table.index[0])
    assert round(table.iloc[0], 2) == round(float(rsi(decimals[: first + 1])), 2)
    assert f"RSI (14) zuletzt {format_rsi(rsi(decimals))}" in headline(analysis)
    assert headline(analysis).endswith("Marken bei 30 und 70.")


def test_rsi_theme_draws_bands_at_30_and_70_and_needs_15_closes():
    """The bands are the same thresholds as the signal card; 14 closes give n. v. with a reason."""
    fig = build(31, _trend_bundle(_sine_closes()), months=12).panels[0].figure
    bands = sorted((shape.y0, shape.y1) for shape in fig.layout.shapes if shape.type == "rect")
    assert bands == [(0, 30), (70, 100)]
    lines = sorted(shape.y0 for shape in fig.layout.shapes if shape.type == "line")
    assert lines == [30, 70]
    assert list(fig.layout.yaxis.range) == [0, 100]
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*mindestens 15 Schlusskurse"):
        build(31, _trend_bundle(np.linspace(100.0, 110.0, 14)), months=12)
    first = build(31, _trend_bundle(np.linspace(100.0, 110.0, 15)), months=12)
    assert first.panels[0].figure.data[0].mode == "markers"


def test_macd_theme_marks_crossings_where_the_histogram_changes_sign():
    """Markers sit on days whose histogram flips sign; the table carries the EMAs for tracing."""
    synthetic = _trend_bundle(_sine_closes())
    analysis = build(32, synthetic, months=12)
    panel = analysis.panels[0]
    table = panel.data
    assert list(table.columns) == ["EMA12", "EMA26", "MACD", "Signal", "Histogramm"]
    assert table.index.name == "Datum"
    histogram = table["Histogramm"]
    previous = histogram.shift()
    traces = {trace.name: trace for trace in panel.figure.data}
    assert {"Histogramm", "MACD", "Signal"} <= set(traces)
    marked = 0
    for name, ok in (
        ("MACD kreuzt Signal aufwärts", lambda day: previous[day] <= 0 < histogram[day]),
        ("MACD kreuzt Signal abwärts", lambda day: previous[day] >= 0 > histogram[day]),
    ):
        for day in traces[name].x if name in traces else ():
            assert ok(pd.Timestamp(day)), (name, day)
            marked += 1
    assert marked > 0
    # Every sign flip inside the window is marked (the first row has no predecessor).
    flips = (previous.iloc[1:] * histogram.iloc[1:] < 0).sum()
    assert marked >= flips
    assert "MACD zuletzt" in headline(analysis)
    assert "letzte Kreuzung" in headline(analysis)


def test_macd_theme_without_crossing_says_so_and_rejects_invalid_closes():
    """A flat run has no crossing; non-positive closes raise instead of showing zeros."""
    flat = build(32, _trend_bundle([100.0] * 40), months=12)
    assert "keine Kreuzung im gezeigten Zeitraum" in headline(flat)
    assert [trace.name for trace in flat.panels[0].figure.data] == ["Histogramm", "MACD", "Signal"]
    with pytest.raises(AnalysisUnavailable):
        build(32, _trend_bundle([100.0, 0.0]), months=12)
    with pytest.raises(AnalysisUnavailable):
        build(32, _trend_bundle([100.0]), months=12)


def test_relative_strength_theme_follows_return_basis_and_ends_at_109_09():
    """AC3: stock 100 -> 120 against SPY 100 -> 110 ends at 109.09; Kursrendite uses ^GSPC."""
    stock = np.linspace(100.0, 120.0, 250)
    synthetic = _benchmark_bundle(stock, np.linspace(100.0, 110.0, 250), price_benchmark=np.linspace(100.0, 130.0, 250))
    total = build(33, synthetic, "USD", True, 12)
    table = total.panels[0].data
    assert list(table.columns) == ["Relative Stärke", "SMA50"]
    assert table["Relative Stärke"].iloc[0] == 100
    assert round(table["Relative Stärke"].iloc[-1], 2) == 109.09
    assert "+9,09 %" in headline(total)
    assert "über ihrem SMA50" in headline(total)
    # Price return takes the index: 100 * 1.2 / 1.3.
    price = build(33, synthetic, "USD", False, 12).panels[0].data
    assert round(price["Relative Stärke"].iloc[-1], 2) == 92.31
    assert "-7,69 %" in headline(build(33, synthetic, "USD", False, 12))
    assert total.panels[0].figure.layout.yaxis.title.text == "Start = 100"
    # The control bar's currency names the unit; a EUR listing must not rewrite "USD" in the note.
    euro = _benchmark_bundle(stock, np.linspace(100.0, 110.0, 250), currency="EUR")
    converted = build(33, euro, "USD", True, 12)
    assert converted.note.startswith("USD · Gesamtrendite-Näherung")
    assert round(converted.panels[0].data["Relative Stärke"].iloc[-1], 2) == 109.09


def test_relative_strength_theme_sma_is_defined_on_the_first_window_day():
    """AC: RS and SMA50 are computed on the full history and rebased; the window starts at 100."""
    t = np.arange(450)
    stock = 100.0 + 0.1 * t + 5.0 * np.sin(t / 20.0)
    bench = 100.0 + 0.05 * t
    synthetic = _benchmark_bundle(stock, bench)
    table = build(33, synthetic, "USD", True, 6).panels[0].data
    assert 0 < len(table) < 450
    assert table["Relative Stärke"].iloc[0] == 100
    assert not table["SMA50"].isna().any()
    ratio = pd.Series(stock / bench, index=synthetic["prices"]["SYNTH"].index)
    expected = ratio.rolling(50).mean().loc[table.index] * 100 / ratio.loc[table.index[0]]
    np.testing.assert_allclose(table["SMA50"], expected)
    # Fewer than 50 common days: no SMA50 line, and the takeaway names why.
    short = build(33, _benchmark_bundle(stock[:30], bench[:30]), "USD", True, 6)
    assert [trace.name for trace in short.panels[0].figure.data] == ["Relative Stärke"]
    assert "SMA50 n. v. – weniger als 50 gemeinsame Handelstage" in headline(short)


def test_relative_strength_without_benchmark_is_n_v_but_rsi_and_macd_render():
    """AC4: a missing S&P 500 series gives n. v. with a reason for theme 33 only."""
    synthetic = _benchmark_bundle(_sine_closes(), np.linspace(100.0, 110.0, 450))
    del synthetic["prices"]["SPY"]
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*SPY.*fehlt"):
        build(33, synthetic, "USD", True, 12)
    assert build(33, synthetic, "USD", False, 12).panels  # ^GSPC is still there
    assert build(31, synthetic, months=12).panels
    assert build(32, synthetic, months=12).panels
    del synthetic["prices"]["^GSPC"]
    with pytest.raises(AnalysisUnavailable, match=r"\^GSPC"):
        build(33, synthetic, "USD", False, 12)


def test_technik_momentum_renders_three_cards_with_handbook_hints(monkeypatch):
    """UI: Technik > Momentum shows RSI, MACD and RS with takeaways and hints to 4.6, 4.10 and 4.11."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Momentum").run()
    assert not app.exception and not app.warning
    titles = [m.value for m in app.markdown]
    for topic in (31, 32, 33):
        assert f"**{TITLES[topic]}**" in titles
    captions = [c.value for c in app.caption]
    assert any(text.startswith("RSI (14) zuletzt") for text in captions)
    assert any(text.startswith("MACD zuletzt") for text in captions)
    assert any(text.startswith("Relative Stärke zuletzt") for text in captions)
    for topic, anchor in ((31, "rsi"), (32, "macd"), (33, "relative-staerke")):
        assert app.button(key=f"handbook-open-exploration-{topic}-{anchor}") is not None
    app.button(key="handbook-open-exploration-32-macd").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-macd" in app.get("html")[0].proto.body


def test_technik_momentum_shows_n_v_for_rs_only_when_the_benchmark_is_missing(monkeypatch):
    """UI AC4: without SPY the RS card warns with n. v., RSI and MACD cards still draw."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def without_spy(*args):
        """Omit the total-return benchmark from the demo snapshot."""
        stripped = demo_bundle(*args)
        del stripped["prices"]["SPY"]
        return stripped

    _replace_demo_theme(monkeypatch, 33, compute_theme(33, without_spy(), "EUR", True, 12), "EUR:total:12")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Momentum").run()
    assert not app.exception
    assert len(app.warning) == 1
    assert app.warning[0].value.startswith("n. v.") and "SPY" in app.warning[0].value
    assert len(app.get("plotly_chart")) >= 2


def test_rsi_chart_rounds_ties_like_the_signal_card():
    """The Wilder seed is near 0.725, where binary arithmetic rounds differently."""
    closes = [100.0, 100.29] + [60.58] * 13
    analysis = build(31, _trend_bundle(closes))
    assert "0,72" in analysis.takeaway
    assert analysis.panels[0].figure.data[0].y[-1] == pytest.approx(0.72)
    assert analysis.panels[0].data.iloc[-1, 0] == pytest.approx(0.72)


@pytest.mark.parametrize("topic", [31, 32])
def test_momentum_rejects_nonpositive_close_inside_history(topic):
    """An invalid historical close would fabricate momentum on the next session."""
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*Schlusskurse"):
        build(topic, _trend_bundle([100] * 14 + [0, 100]))


@pytest.mark.parametrize("offset", [2, 1000])
def test_relative_strength_needs_two_common_sessions_in_window(offset):
    """Disjoint histories and isolated recent sessions both explain missing RS."""
    synthetic = _benchmark_bundle([100, 110], [100, 120])
    bench = synthetic["prices"]["SPY"]
    if offset == 2:
        bench.index = bench.index + pd.Timedelta(days=offset)
    else:
        dates = [bench.index[0], bench.index[1] + pd.Timedelta(days=offset)]
        bench.index = synthetic["prices"]["SYNTH"].index = dates
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*gemeinsame Handelstage"):
        build(33, synthetic, "USD", True, 6)


def _volatility_bundle(closes):
    """Supply synthetic highs and lows one unit from the close in trading currency."""
    synthetic = _trend_bundle(closes, currency="CHF")
    history = synthetic["prices"]["SYNTH"]
    history["High"] = history["Close"] + 1
    history["Low"] = history["Close"] - 1
    return synthetic


def _volume_bundle(closes, volumes):
    """Supply synthetic price ranges and daily share volumes."""
    synthetic = _volatility_bundle(closes)
    synthetic["prices"]["SYNTH"]["Volume"] = volumes
    return synthetic


def test_relative_volume_uses_prior_history_and_omits_zero_in_chart_window():
    """Bars start at the display boundary with their 50-session baselines intact."""
    synthetic = _volume_bundle([10] * 200, [100] * 198 + [0, 250])
    history = synthetic["prices"]["SYNTH"]
    start = history.index[-1] - pd.DateOffset(months=6)
    analysis = build(36, synthetic, months=6)
    panel, = analysis.panels
    trace, = panel.figure.data
    line, = panel.figure.layout.shapes
    assert pd.Timestamp(trace.x[0]) == history.loc[start:].index[0]
    assert trace.type == "bar" and trace.y[0] == 1 and trace.y[-1] == 2.5
    assert history.index[-2] not in trace.x
    assert line.y0 == line.y1 == 1
    assert f"Ohne gültiges Volumen ausgelassen (1 von {len(history.loc[start:])} Handelstagen)" in analysis.takeaway


def test_obv_shares_the_price_timeline_and_preserves_its_accumulated_value():
    """OBV keeps its origin before the visible window and skips invalid observations."""
    synthetic = _volume_bundle(np.arange(10, 210, dtype=float), [100] * 198 + [0, 250])
    history = synthetic["prices"]["SYNTH"]
    history.loc[history.index[-3], "Close"] = np.nan
    analysis = build(37, synthetic, currency="EUR", total=False, months=6)
    panel, = analysis.panels
    chart = panel.figure
    close, obv = chart.data
    assert close.xaxis == "x" and obv.xaxis == "x2"
    assert chart.layout.xaxis.matches == "x2"
    assert chart.layout.yaxis.title.text == "CHF"
    assert chart.layout.yaxis2.title.text == "Aktien"
    first = history.index.get_loc(pd.Timestamp(obv.x[0]))
    assert obv.y[0] == first * 100
    assert obv.y[-1] == obv.y[-2] + 250
    assert history.index[-2] in close.x and history.index[-2] not in obv.x
    assert history.index[-3] not in obv.x
    assert f"Ohne gültiges Volumen ausgelassen (1 von {len(history) - first} Handelstagen)" in analysis.takeaway
    assert "Weitere Auslassungen wegen fehlender Schlusskurse (1)" in analysis.takeaway


def test_obv_draws_a_marker_for_a_single_session():
    """The first usable session is visible at OBV zero without a line segment."""
    panel, = build(37, _volume_bundle([10], [100])).panels
    close, obv = panel.figure.data
    assert close.mode == obv.mode == "markers"
    assert list(obv.y) == [0]


def test_profile_uses_fixed_window_and_marks_current_price_even_without_volume():
    """AC2: the stored profile draws the same POC and value area beside the closing prices."""
    synthetic = _volume_bundle([10, 11] * 150 + [20], [100] * 300 + [0])
    history = synthetic["prices"]["SYNTH"]
    theme = ThemeData.from_json(compute_theme(38, synthetic, currency="EUR", total=False, months=6).to_json())
    assert theme.panels[0].kind == "hbar"
    analysis = render_theme(theme)
    panel, = analysis.panels
    price, bars = panel.figure.data
    fig = panel.figure
    assert len(price.x) == 252 and pd.Timestamp(price.x[0]) == history.index[-252]
    assert fig.layout.yaxis.title.text == "CHF" and fig.layout.yaxis2.matches == "y"
    assert fig.layout.xaxis.tickangle == 0 and fig.layout.xaxis.nticks == 3
    assert bars.orientation == "h" and len(bars.x) == 24
    assert sum(bars.x) == 25100
    assert len(set(bars.marker.color)) == 3
    poc, = [label for label in fig.layout.annotations if label.text == "POC"]
    assert poc.y == bars.y[16] == 11.0625
    assert bars.marker.color[16] == COLORS[6]
    zone, = [shape for shape in fig.layout.shapes if shape.type == "rect"]
    assert (zone.y0, zone.y1, zone.fillcolor) == (10, 12, COLORS[2])
    assert [i for i, color in enumerate(bars.marker.color, 1) if color == COLORS[2]] == [
        i for i in range(9, 25) if i != 17
    ]
    assert any(shape.y0 == shape.y1 == 20 for shape in fig.layout.shapes)
    assert {label.text for label in fig.layout.annotations} == {"POC", "Kurs"}
    assert "1 von 252 Handelstagen ohne gültiges Volumen ausgelassen" in analysis.takeaway
    assert "Aktueller Schlusskurs 20,00 CHF" in analysis.takeaway


def test_volume_profile_reports_missing_current_close():
    """A missing latest close cannot be used to mark the current price."""
    synthetic = _volume_bundle([10] * 251 + [np.nan], [100] * 251 + [0])
    with pytest.raises(AnalysisUnavailable, match="n. v. – der aktuelle Schlusskurs fehlt"):
        build(38, synthetic)


@pytest.mark.parametrize(
    ("topic", "reason"),
    [(36, "50 vorherigen gültigen"), (37, "keine gültigen OBV-Beobachtungen"),
     (38, "252 von 252 Handelstagen ohne gültiges Volumen")],
)
def test_volume_themes_have_explicit_reasons_when_volume_column_is_missing(topic, reason):
    """A missing column is treated as unusable volume in each new chart."""
    synthetic = _volatility_bundle([10] * 252)
    with pytest.raises(AnalysisUnavailable, match=f"n. v. – .*(?:{reason})"):
        build(topic, synthetic)


def test_volume_themes_have_an_explicit_reason_when_history_is_empty():
    """An empty chart history is handled without reading its last date."""
    with pytest.raises(AnalysisUnavailable, match="n. v. – die Handelshistorie fehlt"):
        build(36, _volume_bundle([], []))


def test_technik_volume_keeps_other_cards_and_handbook_hints_when_profile_is_unavailable(monkeypatch):
    """AC4–5: the offline sub-area remains usable when only the profile is unavailable."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")

    def missing_volume(*args):
        """Return synthetic data with just over 30 percent missing profile volumes."""
        synthetic = demo_bundle(*args)
        history = synthetic["prices"][synthetic["symbol"]]
        history.loc[history.index[-252:-176], "Volume"] = 0
        return synthetic

    _replace_demo_theme(monkeypatch, 38, compute_theme(38, missing_volume()))
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volumen").run()
    assert not app.exception
    assert len(app.get("plotly_chart")) == 3
    warning, = app.warning
    assert warning.value == (
        "n. v. – 76 von 252 Handelstagen ohne gültiges Volumen (mehr als 20 %)."
    )
    for topic, anchor in ((36, "relatives-volumen"), (37, "on-balance-volume"), (38, "volumenprofil")):
        assert app.button(key=f"handbook-open-exploration-{topic}-{anchor}")
    app.button(key="handbook-open-exploration-38-volumenprofil").click().run()
    assert not app.exception
    assert ".st-key-handbook-section-volumenprofil" in app.get("html")[0].proto.body


def test_bollinger_theme_marks_squeezes_in_second_panel_after_slicing_history():
    """The selected period clips existing squeeze signals and preserves trading currency."""
    synthetic = _volatility_bundle([9, 11] * 100 + [14])
    analysis = build(34, synthetic, "EUR", False, 6)
    bands, bandwidth = analysis.panels
    assert bands.figure.layout.yaxis.title.text == "CHF"
    assert bandwidth.figure.layout.yaxis.title.text == "%"
    assert bandwidth.data.index.equals(bands.data.index)
    assert bands.data["SMA20"].iloc[0] == 10
    traces = {trace.name: trace for trace in bandwidth.figure.data}
    history = synthetic["prices"]["SYNTH"]
    assert 0 < len(bandwidth.data) < len(history)
    assert list(traces["Squeeze"].x) == list(history.index[144:200])
    np.testing.assert_allclose(traces["Squeeze"].y, 40)
    assert "aktuell kein Squeeze" in analysis.takeaway
    assert "Squeeze am" in build(34, _volatility_bundle([9, 11] * 100)).takeaway


def test_atr_theme_draws_stop_level_and_uses_full_history():
    """A 6-month window retains the pre-window ATR and trading-currency stop."""
    synthetic = _volatility_bundle([10] * 400)
    panel, = build(35, synthetic, "EUR", False, 6).panels
    assert 0 < len(panel.data) < 400
    assert panel.figure.layout.yaxis.title.text == "CHF"
    traces = {trace.name: trace for trace in panel.figure.data}
    np.testing.assert_allclose(traces["Schlusskurs"].y, 10)
    np.testing.assert_allclose(traces["Stop-Niveau"].y, 6)
    np.testing.assert_allclose(panel.data["Stop-Abstand (%)"], 40)
    assert "Stop-Abstand 4,00 CHF (40,00 %)" in build(35, synthetic).takeaway


def test_bollinger_and_atr_draw_first_available_values():
    """A single band or stop observation is visible as a point."""
    bollinger = build(34, _volatility_bundle([10] * 20))
    assert bollinger.panels[0].figure.data[1].mode == "markers"
    assert [trace.name for trace in bollinger.panels[1].figure.data] == ["Bandbreite"]
    assert bollinger.panels[1].figure.data[0].mode == "markers"
    assert "Squeeze n. v." in bollinger.takeaway
    atr = build(35, _volatility_bundle([10] * 14))
    assert atr.panels[0].figure.data[1].mode == "markers"


def test_bollinger_rejects_invalid_latest_close():
    """An invalid last session cannot be replaced silently by an older bandwidth."""
    synthetic = _volatility_bundle([10.0] * 20 + [np.inf])
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*Schlusskurse"):
        build(34, synthetic)


def test_atr_draws_close_and_stop_for_one_visible_session():
    """After a long trading gap, both single-point traces remain visible."""
    synthetic = _volatility_bundle([10] * 20)
    history = synthetic["prices"]["SYNTH"]
    last = history.index[-1]
    synthetic["prices"]["SYNTH"] = history.rename(index={last: last + pd.DateOffset(years=1)})
    panel, = build(35, synthetic, months=6).panels
    assert len(panel.data) == 1
    assert [trace.mode for trace in panel.figure.data] == ["markers", "markers"]


@pytest.mark.parametrize("high", [None, np.inf, np.nan, 0, 8, 9.5])
def test_atr_rejects_missing_or_invalid_daily_ranges(high):
    """An incomplete or impossible range cannot produce a stop from partial data."""
    synthetic = _volatility_bundle([10] * 20)
    history = synthetic["prices"]["SYNTH"].astype(float)
    if high is None:
        del history["High"]
    else:
        history.loc[history.index[8], "High"] = high
    synthetic["prices"]["SYNTH"] = history
    with pytest.raises(AnalysisUnavailable, match=r"n\. v\..*Hoch-, Tief- oder Schlusskurse"):
        build(35, synthetic)
    assert build(34, synthetic).panels


@pytest.mark.parametrize(("topic", "minimum"), [(34, 20), (35, 14)])
def test_volatility_short_history_has_an_explicit_reason(topic, minimum):
    """AC5: neither indicator emits a value before its first complete window."""
    with pytest.raises(AnalysisUnavailable, match=rf"n\. v\..*mindestens {minimum}"):
        build(topic, _volatility_bundle([10] * (minimum - 1)))


def test_technik_volatility_renders_charts_and_handbook_hints(monkeypatch):
    """Open both volatility cards in demo mode and follow a chapter 4 hint."""
    monkeypatch.setenv("PORTFOLIO_MODE", "demo")
    app = AppTest.from_file(str(Path(__file__).parents[1] / "app.py"), default_timeout=30).run()
    app.radio(key=AREA_RADIO_KEY).set_value(TECHNIK_AREA).run()
    app.segmented_control(key=GROUP_KEYS[TECHNIK_AREA]).set_value("Volatilität").run()
    assert not app.exception and not app.warning
    titles = [item.value for item in app.markdown]
    assert all(f"**{TITLES[topic]}**" in titles for topic in (34, 35))
    assert "**Bandbreite und Squeeze**" in titles
    assert len(app.get("plotly_chart")) >= 3
    for topic, anchor in ((34, "bollinger-baender"), (35, "atr-stop-abstand")):
        assert app.button(key=f"handbook-open-exploration-{topic}-{anchor}") is not None
    app.button(key="handbook-open-exploration-35-atr-stop-abstand").click().run()
    assert not app.exception
    assert app.radio(key=AREA_RADIO_KEY).value == handbook_view.AREA
    assert ".st-key-handbook-section-atr-stop-abstand" in app.get("html")[0].proto.body


def test_first_rs_average_is_visible_and_window_starts_at_100():
    """The fiftieth common session has a single drawable SMA point."""
    bundle = _benchmark_bundle([25] * 50, [11] * 50)
    panel = build(33, bundle, "USD", True, 6).panels[0]
    assert panel.data.iloc[0, 0] == 100
    assert panel.figure.data[1].mode == "markers"


@pytest.mark.parametrize("topic", [31, 32])
def test_momentum_preserves_company_name(topic):
    """The listing currency must not replace letters within the company name."""
    bundle = _trend_bundle(_sine_closes(), currency="EUR")
    bundle["name"] = "USD Synthetik"
    assert bundle["name"] in build(topic, bundle).panels[0].title


@pytest.mark.parametrize("topic", [1, 2, 30])
def test_currency_formatting_preserves_company_name_and_symbol(topic):
    """Currency substitution must not rewrite display names or symbols (#269)."""
    eur_company = next(c for c in DEFAULT_COMPANIES if c.currency == "EUR")
    bundle = demo_bundle(company=eur_company)
    bundle["name"] = "USD Synthetik"
    symbol = "USD.DE"
    bundle["prices"][symbol] = bundle["prices"].pop(bundle["symbol"])
    bundle["currencies"][symbol] = "EUR"
    bundle["names"][symbol] = f"{bundle['name']} ({symbol})"
    bundle["symbol"] = symbol

    analysis = build(topic, bundle)
    panel = analysis.panels[0]
    assert panel.title.startswith("USD Synthetik")
    assert panel.unit == "EUR"
    if topic in (1, 2):
        assert symbol in panel.data.columns
        assert analysis.note.startswith("EUR-")


def test_currency_formatting_updates_currency_labels_and_units():
    """Currency-bearing titles, series names, units and heatmaps use the right currency (#269)."""
    eur_company = next(c for c in DEFAULT_COMPANIES if c.currency == "EUR")
    bundle = demo_bundle(company=eur_company)
    bundle["name"] = "USD Synthetik"

    assert build(3, bundle).panels[0].unit == "Mrd. EUR"
    candle_theme = compute_theme(4, bundle).panels[0]
    assert candle_theme.series[0].name == "OHLC EUR"
    assert candle_theme.y_title == "EUR"
    targets = compute_theme(15, bundle).panels[0]
    assert targets.unit == "EUR"
    assert targets.series[0].name == "EUR"
    dcf = compute_theme(27, bundle).panels[0]
    assert dcf.title == "Szenariowert EUR je Aktie"
    assert dcf.heatmap is not None and dcf.heatmap.value_unit == "EUR"


FROZEN_FIGURES = json.loads(theme_figures.PATH.read_text())
SLICE_THEMES = sorted(n for n in DATA_THEMES if THEME_CONTROLS[n].window == "slice")


def test_theme_data_docs_include_an_example_of_every_panel_and_overlay_kind(bundle):
    """AC3: each kind has a working theme and a JSON example in Theme-Daten."""
    panel_topics = {
        "line": 1, "bar": 3, "stack": 15, "scatter": 15, "candle": 4,
        "heatmap": 6, "waterfall": 29, "hbar": 38, "table": 39,
    }
    overlay_topics = {"hline": 12, "zone": 38, "band": 34, "marker": 2}
    assert set(panel_topics) == {*CHART_KINDS, "table"}
    assert set(overlay_topics) == set(OVERLAYS)

    topics = {*panel_topics.values(), *overlay_topics.values()}
    panels = {topic: compute_theme(topic, bundle).panels for topic in topics}
    for kind, topic in panel_topics.items():
        assert kind in {panel.kind for panel in panels[topic]}
    for kind, topic in overlay_topics.items():
        assert kind in {overlay.kind for panel in panels[topic] for overlay in panel.overlays}

    doc = (Path(__file__).parents[1] / "docs" / "EXPLORATION.md").read_text()
    theme_doc = doc.split("## Theme-Daten\n", 1)[1].split("\n## ", 1)[0]
    for heading, kinds in (("Panel-Arten", panel_topics), ("Overlays", overlay_topics)):
        section = theme_doc.split(f"### {heading}\n", 1)[1].split("\n### ", 1)[0]
        examples = re.findall(r"^```json\n(.*?)\n```$", section, flags=re.MULTILINE | re.DOTALL)
        assert sorted(json.loads(example)["kind"] for example in examples) == sorted(kinds)


def test_frozen_figures_cover_exactly_the_converted_themes():
    """Require a frozen reference for each supported company, topic and window."""
    assert set(theme_figures.CONVERTED) == DATA_THEMES
    assert set(FROZEN_FIGURES) == {theme_figures.key(*case) for case in theme_figures.cases()}


@pytest.mark.parametrize(
    "case", theme_figures.cases(), ids=lambda case: theme_figures.key(*case)
)
def test_converted_themes_draw_the_figures_of_the_previous_build(case):
    """AC1: stored, read back and drawn, every theme matches the frozen build."""
    symbol, number, months = case
    bundle = theme_figures.company_bundle(symbol)
    entry = FROZEN_FIGURES[theme_figures.key(*case)]
    detailed = number in theme_figures.TECHNIK_SEC
    variant_dependent = number in theme_figures.VARIANT_THEMES
    for currency, total in theme_figures.VARIANTS if variant_dependent else theme_figures.VARIANTS[:1]:
        expected = (
            entry["variants"][theme_figures._variant_key(currency, total)]
            if "variants" in entry
            else entry
        )
        theme = compute_theme(number, bundle, currency, total, months)
        stored = ThemeData.from_json(theme.to_json())
        assert stored == theme
        if number == 6:
            # The month rows now come from independent company snapshots.
            expected = {**expected, "note": theme.note}
        theme_figures.same(expected, theme_figures.outcome(lambda: render_theme(stored), detailed))
    if not variant_dependent:
        # Equal data for the opposite controls, so the one drawn variant stands for all of them.
        assert compute_theme(number, bundle, "USD", False, months) == theme


def test_build_draws_the_frozen_figure_for_the_selected_controls():
    """``build`` passes currency, return basis and window on; no default draws this figure."""
    bundle = theme_figures.company_bundle("MSFT")
    variants = FROZEN_FIGURES[theme_figures.key("MSFT", 33, 6)]["variants"]
    theme_figures.same(
        variants[theme_figures._variant_key("USD", False)],
        theme_figures.outcome(lambda: build(33, bundle, "USD", False, 6), detailed=True),
    )


@pytest.mark.parametrize("symbol", theme_figures.SYMBOLS)
@pytest.mark.parametrize("number", SLICE_THEMES)
def test_slice_themes_equal_the_longest_window_cut_to_size(symbol, number):
    """AC2: one stored 60-month result serves every shorter window."""
    bundle = theme_figures.company_bundle(symbol)
    longest = compute_theme(number, bundle, months=60)
    stored = longest.to_json()
    for months in (6, 12, 36):
        assert slice_window(longest, months) == compute_theme(number, bundle, months=months)
    assert longest.to_json() == stored


def test_some_converted_theme_is_a_slice_theme():
    """Keep the direct-versus-sliced comparison from passing on an empty set."""
    assert SLICE_THEMES == [1, 30, 31, 34, 35]


@pytest.mark.parametrize(
    "symbol, number", [("MSFT", 28), ("SAP.DE", 12), ("9988.HK", 17)]
)
def test_unavailable_theme_keeps_its_german_reason_through_storage(symbol, number):
    """AC3: the reason survives the JSON round trip and is shown as before."""
    bundle = theme_figures.company_bundle(symbol)
    reason = FROZEN_FIGURES[theme_figures.key(symbol, number, 12)]["unavailable"]
    stored = ThemeData.from_json(compute_theme(number, bundle).to_json())
    assert (stored.status, stored.reason, stored.panels) == ("unavailable", reason, [])
    with pytest.raises(AnalysisUnavailable) as raised:
        render_theme(stored)
    assert str(raised.value) == reason


def test_theme_controls_cover_every_topic():
    """AC5: every topic says which controls change its stored result."""
    assert set(THEME_CONTROLS) == set(TITLES)
    assert {n for n, c in THEME_CONTROLS.items() if c.comparison} == {5, 6, 7, 8, 13}
    assert {c.window for c in THEME_CONTROLS.values()} == {None, "slice", "values"}
    # Topic 1 is always drawn in EUR without dividends, whatever the control bar says.
    assert not (THEME_CONTROLS[1].currency or THEME_CONTROLS[1].total)


@pytest.mark.parametrize("topic", [5, 7, 8, 13])
def test_comparison_topics_use_per_company_storage(bundle, topic):
    """The ordinary compute_theme entry point only retains topic 6 for compatibility."""
    with pytest.raises(ValueError, match="no ThemeData form"):
        compute_theme(topic, bundle)


def test_theme_4_renders_candles_and_volume_in_two_panes(bundle):
    """AC2: theme 4 puts OHLC candles and SMAs in pane 0 and volume bars in pane 1."""
    stored = ThemeData.from_json(compute_theme(4, bundle).to_json())
    fig = render_theme(stored).panels[0].figure
    candle, sma20, sma50, volume = fig.data
    assert (candle.type, sma20.type, sma50.type, volume.type) == (
        "candlestick",
        "scatter",
        "scatter",
        "bar",
    )
    assert candle.xaxis == sma20.xaxis == sma50.xaxis == "x"
    assert candle.yaxis == sma20.yaxis == sma50.yaxis == "y"
    assert volume.xaxis == "x2" and volume.yaxis == "y2"
    assert fig.layout.xaxis.rangeslider.visible is False


def test_theme_29_keeps_waterfall_step_order_and_totals(bundle):
    """AC2: theme 29 preserves step labels, measures and exact arithmetic total."""
    stored = ThemeData.from_json(compute_theme(29, bundle).to_json())
    [trace] = render_theme(stored).panels[0].figure.data
    assert trace.type == "waterfall"
    assert list(trace.x) == ["Operativer CF", "Cash-Capex", "Free Cashflow"]
    assert list(trace.measure) == ["absolute", "relative", "total"]
    np.testing.assert_allclose(trace.y[0] + trace.y[1], trace.y[2])


def test_theme_27_heatmap_keeps_value_range_and_midpoint(bundle):
    """AC3: theme 27 retains symmetric zmin/zmax bounds and zmid=0 after JSON round trip."""
    theme = compute_theme(27, bundle)
    stored = ThemeData.from_json(theme.to_json())
    panel = render_theme(stored).panels[0]
    [trace] = panel.figure.data
    assert trace.type == "heatmap"
    assert trace.zmid == 0
    assert trace.zmin == -trace.zmax
    expected_limit = max(1, np.nanmax(np.abs(np.array(trace.z, dtype=float))))
    assert trace.zmax == pytest.approx(expected_limit)


def test_theme_2_controls_mark_values_because_table_is_row_numbered(bundle):
    """Theme 2 stays a values theme until its Ereignisse table is date-indexed."""
    assert THEME_CONTROLS[2].window == "values"
    theme = compute_theme(2, bundle, months=6)
    drawn = render_theme(ThemeData.from_json(theme.to_json()))
    assert [p.title for p in drawn.panels] == ["Demo-Unternehmen · unbereinigter Schlusskurs", "Ereignisse"]
    assert len(drawn.panels[0].figure.data) == 1 + len(drawn.panels[1].data)


def test_missing_resource_discards_partial_panels_and_stores_the_ui_reason(bundle):
    """An incomplete snapshot keeps the user-facing failure without provider details."""
    del bundle["eps_trend"]  # several panels of theme 25 have already been calculated
    stored = ThemeData.from_json(compute_theme(25, bundle).to_json())
    assert (stored.status, stored.reason, stored.panels) == ("unavailable", GENERIC_FAILURE, [])
    with pytest.raises(AnalysisUnavailable) as raised:
        render_theme(stored)
    assert str(raised.value) == GENERIC_FAILURE


def test_card_keeps_resource_status_when_stored_theme_is_incomplete():
    """A failed card load still exposes the resource status in the UI."""
    def card():
        """Render a synthetic incomplete card."""
        from portfolio_dashboard.exploration.view import _draw_card

        def broken():
            raise KeyError("targets")

        _draw_card(
            15, True, broken, lambda analysis: "",
            errors={"targets": "Anbieterressource nicht verfügbar."},
        )

    app = AppTest.from_function(card, default_timeout=30).run()
    assert not app.exception
    assert [warning.value for warning in app.warning] == [GENERIC_FAILURE]
    assert [expander.label for expander in app.expander] == ["Datenstatus"]


@pytest.mark.parametrize("target", ["unbekannt", "inf"])
def test_malformed_price_target_stores_unavailable_status(bundle, target):
    """An unusable provider value marks the snapshot before any app tries to draw it."""
    bundle["targets"]["mean"] = target
    stored = ThemeData.from_json(compute_theme(15, bundle).to_json())
    assert (stored.status, stored.reason, stored.panels) == ("unavailable", GENERIC_FAILURE, [])


def _price_target_change_bundle(bundle, exchange, currency):
    """Build a synthetic bundle with one price target change from 90 to 120."""
    symbol = bundle["symbol"]
    updated = dict(bundle)
    updated["exchange"] = exchange
    updated["currencies"] = {symbol: currency} if currency is not None else {}
    updated["actions"] = pd.DataFrame(
        {
            "Firm": ["Example Research"],
            "ToGrade": ["Buy"],
            "FromGrade": ["Hold"],
            "Action": ["up"],
            "priceTargetAction": ["Raises"],
            "currentPriceTarget": [120.0],
            "priorPriceTarget": [90.0],
        },
        index=pd.DatetimeIndex([pd.Timestamp("2026-06-15")]),
    )
    return updated


@pytest.mark.parametrize(
    ("exchange", "currency"),
    [
        ("GER", "EUR"),
        ("NYQ", "EUR"),
        ("NYQ", None),
    ],
)
def test_price_target_changes_hide_unconfirmed_currency(bundle, exchange, currency):
    """Topic 16 only labels USD on confirmed US USD listings."""
    theme = compute_theme(16, _price_target_change_bundle(bundle, exchange, currency))
    panel = theme.panels[0]
    assert panel.unit == "Währung unbestätigt"
    assert [list(s.y) for s in panel.series] == [[90.0], [120.0]]
    assert (
        "Yahoo nennt für diese Kursziele keine Währung; "
        "sie kann von der Handelswährung abweichen."
    ) in theme.note
    for forbidden in ("EUR", "USD"):
        assert forbidden not in panel.unit
        assert forbidden not in theme.note


def test_price_target_changes_keep_usd_for_us_listing(bundle):
    """Topic 16 keeps USD and its original note for a US venue quoted in USD."""
    theme = compute_theme(16, _price_target_change_bundle(bundle, "NMS", "USD"))
    panel = theme.panels[0]
    assert panel.unit == "USD"
    assert [list(s.y) for s in panel.series] == [[90.0], [120.0]]
    assert (
        theme.note
        == "Einzelne Analystenaktionen, kein rekonstruierter historischer Konsens."
    )


def test_current_price_targets_keep_listing_currency(bundle):
    """Topic 15 stays unchanged and keeps EUR for a German EUR listing."""
    theme = compute_theme(15, _price_target_change_bundle(bundle, "GER", "EUR"))
    assert theme.panels[0].unit == "EUR"


def _fcf_case_bundle(bundle, cash_overrides: dict, income_overrides: dict | None = None):
    """Build a copy of ``bundle`` with overridden annual cash and income rows."""
    updated = dict(bundle)
    cash_frame = bundle["cash"].copy()
    for row, value in cash_overrides.items():
        cash_frame.loc[row] = value
    updated["cash"] = cash_frame
    income_frame = bundle["income"].copy()
    for row, value in (income_overrides or {}).items():
        income_frame.loc[row] = value
    updated["income"] = income_frame
    return updated


_EXPECTED_FCF_NOTE = (
    "FCF n. v. für Perioden, in denen Capex fehlt oder nicht zum operativen Cashflow passt."
)


def test_topic_14_payout_ratio_uses_verified_fcf(bundle):
    """AC1: verified FCF yields exact payout ratios without hiding note."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": -3e9,
            "Free Cash Flow": 7e9,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    theme = compute_theme(14, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE not in theme.note
    panel = next(p for p in theme.panels if p.title == "Jährliche Ausschüttungsquote")
    by_name = {s.name: s.y for s in panel.series}
    assert set(by_name) == {"vom Gewinn", "vom FCF"}
    np.testing.assert_allclose(by_name["vom Gewinn"], 50.0)
    np.testing.assert_allclose(by_name["vom FCF"], 100.0 / 7.0)
    assert round(by_name["vom FCF"][-1], 2) == 14.29


@pytest.mark.parametrize(
    ("capex", "reported_fcf"),
    [
        (np.nan, 10e9),
        (-3e9, 8e9),
    ],
)
def test_topic_14_hides_unverified_fcf_and_keeps_earnings_ratio(
    bundle, capex, reported_fcf
):
    """AC2: missing or contradicting Capex hides 'vom FCF' and keeps 'vom Gewinn'."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": capex,
            "Free Cash Flow": reported_fcf,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    theme = compute_theme(14, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE in theme.note
    panel = next(p for p in theme.panels if p.title == "Jährliche Ausschüttungsquote")
    by_name = {s.name: s.y for s in panel.series}
    assert list(by_name) == ["vom Gewinn"]
    np.testing.assert_allclose(by_name["vom Gewinn"], 50.0)


def test_topics_22_23_24_omit_unverified_fcf_in_mixed_years(bundle):
    """AC2/AC3: only periods with verified Capex keep their FCF value."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": -3e9,
            "Free Cash Flow": 7e9,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    bad_year = case["cash"].columns[-1]
    case["cash"].loc["Capital Expenditure", bad_year] = np.nan
    case["cash"].loc["Free Cash Flow", bad_year] = 10e9

    for number, panel_title, fcf_name in (
        (14, "Jährliche Ausschüttungsquote", "vom FCF"),
        (22, "Gewinn und Zahlungsströme", "FCF"),
        (23, "Kapitalverwendung nach Capex", "FCF nach Capex"),
        (24, "Je Aktie", "FCF je Aktie"),
    ):
        theme = compute_theme(number, case)
        assert theme.status == "ok"
        assert _EXPECTED_FCF_NOTE in theme.note
        panel = next(p for p in theme.panels if p.title == panel_title)
        series = next(s for s in panel.series if s.name == fcf_name)
        assert series.y[-1] is None
        assert all(v is not None for v in series.y[:-1])


@pytest.mark.parametrize(
    ("number", "panel_title", "fcf_name", "kept_names"),
    [
        (22, "Gewinn und Zahlungsströme", "FCF", ["Nettogewinn", "Operativer CF"]),
        (
            23,
            "Kapitalverwendung nach Capex",
            "FCF nach Capex",
            ["Rückkäufe", "Dividenden", "Akquisitionen"],
        ),
        (24, "Je Aktie", "FCF je Aktie", ["Verwässertes EPS"]),
    ],
)
def test_topics_22_23_24_drop_fcf_series_when_no_year_qualifies(
    bundle, number, panel_title, fcf_name, kept_names
):
    """AC3: topics 22-24 drop the FCF series and keep remaining series and styling."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": np.nan,
            "Free Cash Flow": 10e9,
        },
    )
    theme = compute_theme(number, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE in theme.note
    panel = next(p for p in theme.panels if p.title == panel_title)
    names = [s.name for s in panel.series]
    assert fcf_name not in names
    assert names == kept_names
    if number == 23:
        assert panel.kind == "stack"
        acquisitions = panel.series[-1]
        assert acquisitions.name == "Akquisitionen"
        assert acquisitions.color is None
        assert acquisitions.kind is None


def test_topic_14_survives_empty_payout_panel(bundle):
    """AC4: missing Capex and Net Income drop the empty payout panel, not the card."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": np.nan,
            "Free Cash Flow": 10e9,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": np.nan},
    )
    theme = compute_theme(14, case)
    assert theme.status == "ok"
    assert [p.title for p in theme.panels] == [
        "Ausschüttung am Ex-Tag",
        "Tatsächliche Zwölfmonatsrendite",
    ]
    assert _EXPECTED_FCF_NOTE in theme.note


def test_verified_fcf_accepts_cash_tolerance_and_positive_capex(bundle):
    """Tolerance matches cash() (rtol=0.002, atol=1e6) and uses abs(Capex)."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": 3e9,
            "Free Cash Flow": 7.01e9,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    theme = compute_theme(22, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE not in theme.note
    panel = next(p for p in theme.panels if p.title == "Gewinn und Zahlungsströme")
    assert "FCF" in [s.name for s in panel.series]


def test_verified_fcf_does_not_add_note_when_no_fcf_was_reported(bundle):
    """No note is appended when the provider reported no FCF at all."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": np.nan,
            "Free Cash Flow": np.nan,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    theme = compute_theme(14, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE not in theme.note


def test_topic_14_drops_empty_fcf_series_when_verified_fcf_is_non_positive(bundle):
    """Verified negative FCF yields no 'vom FCF' series instead of an all-None line."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": -12e9,
            "Free Cash Flow": -2e9,
            "Cash Dividends Paid": -1e9,
        },
        {"Net Income": 2e9},
    )
    theme = compute_theme(14, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE not in theme.note
    panel = next(p for p in theme.panels if p.title == "Jährliche Ausschüttungsquote")
    assert [s.name for s in panel.series] == ["vom Gewinn"]


def test_topic_24_drops_empty_fcf_per_share_series_without_positive_shares(bundle):
    """Zero diluted shares omit 'FCF je Aktie' instead of an all-None line."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": -3e9,
            "Free Cash Flow": 7e9,
        },
        {"Diluted Average Shares": 0.0, "Diluted EPS": 2.0},
    )
    theme = compute_theme(24, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE not in theme.note
    panel = next(p for p in theme.panels if p.title == "Je Aktie")
    assert [s.name for s in panel.series] == ["Verwässertes EPS"]


def test_topic_23_keeps_verified_fcf_year_without_uses_or_funding(bundle):
    """A year with verified FCF is kept even when capital uses and funding are missing."""
    case = _fcf_case_bundle(
        bundle,
        {
            "Operating Cash Flow": 10e9,
            "Capital Expenditure": np.nan,
            "Free Cash Flow": 10e9,
            "Repurchase Of Capital Stock": np.nan,
            "Cash Dividends Paid": np.nan,
            "Purchase Of Business": np.nan,
            "Issuance Of Debt": 1e9,
            "Repayment Of Debt": np.nan,
        },
    )
    extra_year = case["cash"].columns[-1] + pd.DateOffset(years=1)
    case["cash"].loc["Operating Cash Flow", extra_year] = 10e9
    case["cash"].loc["Capital Expenditure", extra_year] = -3e9
    case["cash"].loc["Free Cash Flow", extra_year] = 7e9
    theme = compute_theme(23, case)
    assert theme.status == "ok"
    assert _EXPECTED_FCF_NOTE in theme.note
    panel = next(p for p in theme.panels if p.title == "Kapitalverwendung nach Capex")
    fcf_series = panel.series[-1]
    assert fcf_series.name == "FCF nach Capex"
    assert fcf_series.color == "neutral"
    assert fcf_series.kind == "line"
    assert fcf_series.y[-1] == pytest.approx(7.0)
    assert all(v is None for v in fcf_series.y[:-1])


@pytest.mark.parametrize(
    ("industry", "label"),
    [
        ("insurance-life", "Bei Versicherern"),
        ("banks-regional", "Bei Banken"),
        ("reit-office", "Bei Immobiliengesellschaften (REITs)"),
    ],
)
def test_reverse_dcf_is_blocked_for_financial_and_reit_industries(
    bundle, industry, label
):
    """AC5: topic 27 reports unavailable with industry-specific German reason."""
    updated = dict(bundle)
    updated["info"] = {**bundle["info"], "industryKey": industry}
    theme = compute_theme(27, updated)
    assert theme.status == "unavailable"
    assert (
        theme.reason
        == f"n. v. – {label} ist CFO − Capex kein freier Cashflow; der Reverse DCF ist dafür nicht geeignet."
    )


@pytest.mark.parametrize(
    "industry",
    ["software-infrastructure", "real-estate-services", None],
)
def test_reverse_dcf_allows_non_blocked_or_missing_industry(bundle, industry):
    """AC5: non-blocked industries and a missing industryKey keep working."""
    updated = dict(bundle)
    info = dict(bundle["info"])
    if industry is None:
        info.pop("industryKey", None)
    else:
        info["industryKey"] = industry
    updated["info"] = info
    theme = compute_theme(27, updated)
    assert theme.status == "ok"


def test_freezing_new_topics_preserves_the_preconversion_reference(tmp_path, monkeypatch):
    """Adding a topic cannot replace an existing reference with a converted figure."""
    path = tmp_path / "figures.json"
    frozen = {"MSFT|28|12": {"unavailable": "Früherer Hinweis"}}
    path.write_text(json.dumps(frozen))
    monkeypatch.setattr(theme_figures, "PATH", path)
    monkeypatch.setattr(theme_figures, "cases", lambda: [("MSFT", 28, 12), ("SAP.DE", 28, 12)])
    theme_figures.write()
    result = json.loads(path.read_text())
    assert result["MSFT|28|12"] == frozen["MSFT|28|12"]
    assert result["SAP.DE|28|12"] == FROZEN_FIGURES["SAP.DE|28|12"]
