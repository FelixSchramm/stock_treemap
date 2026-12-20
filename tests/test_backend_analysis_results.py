"""Verify the offline analysis-results command and its stored data contract."""

import gzip
import json
from contextlib import closing
from datetime import timedelta
from itertools import product
from unittest.mock import Mock

import pytest
from pandas.testing import assert_frame_equal
from test_backend_analysis_data import (
    WEDNESDAY,
    A,
    B,
    FakeClock,
    FakeYahoo,
    make_settings,
    register,
    run,
    store_demo_bundle,
)

from portfolio_dashboard.backend import daily, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.analysis_store import bundle_from_store
from portfolio_dashboard.exploration.charts import (
    GENERIC_FAILURE,
    TITLES,
    AnalysisUnavailable,
    build,
)
from portfolio_dashboard.exploration.comparison import ComparisonData, comparison_data
from portfolio_dashboard.exploration.demo import demo_bundle
from portfolio_dashboard.exploration.key_figures_data import KeyFiguresData
from portfolio_dashboard.exploration.signal_card_data import SignalCardData
from portfolio_dashboard.exploration.summary import key_figures
from portfolio_dashboard.exploration.technical_card import compute_signal_card
from portfolio_dashboard.exploration.theme_data import (
    THEME_CONTROLS,
    ThemeData,
    render_theme,
    slice_window,
)

_CURRENCIES = ("EUR", "USD")
_BASES = ("total", "price")
_MONTHS = (6, 12, 36, 60)
_COMPARISONS = tuple(product(_CURRENCIES, _BASES))


@pytest.fixture
def settings(tmp_path):
    """Provide an isolated analysis database to each test."""
    return make_settings(tmp_path)


@pytest.fixture(scope="module")
def demo_results(tmp_path_factory):
    """Run the results step once with a complete synthetic company and sockets blocked."""
    config = make_settings(tmp_path_factory.mktemp("analysis-results"))
    expected = demo_bundle()
    key = expected["symbol"]
    expected["comparison_symbols"] = (key,)
    store_demo_bundle(config, expected)
    result = daily.run_daily(config, step="analysis-results", clock=FakeClock(WEDNESDAY))
    assert result.status == "ok", result.error
    with closing(store.open_store(config.db_path)) as db:
        bundle = bundle_from_store(db, key)
        rows = dict(db.execute("SELECT name, payload FROM results WHERE scope='analysis' AND key=?", (key,)))
        header = store.get_result(db, "analysis", key, "key_figures", KeyFiguresData)
    return bundle, rows, header


def _theme_variants():
    """Enumerate the expected result keys and their applicable display controls."""
    assert TITLES.keys() == THEME_CONTROLS.keys()
    for number, controls in THEME_CONTROLS.items():
        for currency, basis, window in product(
            _CURRENCIES if controls.currency else ("",),
            _BASES if controls.total else ("",),
            _MONTHS if controls.window == "values" else ("",),
        ):
            suffix = ":".join(filter(None, (currency, basis, str(window)))) or "default"
            months = _MONTHS if controls.window == "slice" else (window or 12,)
            yield f"theme:{number}:{suffix}", number, currency or "EUR", basis != "price", months


def test_stores_exact_theme_and_comparison_variants_and_header(demo_results):
    """AC1: persist every requested variant and decode each result format."""
    bundle, rows, header = demo_results
    assert rows.keys() == (
        {name for name, *_ in _theme_variants()}
        | {f"comparison:{currency}:{basis}" for currency, basis in _COMPARISONS}
        | {"signal_card", "key_figures"}
    )
    assert all(ThemeData.from_json(json.loads(rows[name])).number == n for name, n, *_ in _theme_variants())
    for currency, basis in _COMPARISONS:
        data = ComparisonData.from_json(json.loads(rows[f"comparison:{currency}:{basis}"]))
        assert data == comparison_data(bundle, bundle["symbol"], currency, basis == "total")
    assert SignalCardData.from_json(json.loads(rows["signal_card"])) == compute_signal_card(bundle)
    assert header.as_of == WEDNESDAY.date()
    assert header.payload == KeyFiguresData(tuple(key_figures(bundle)))


@pytest.mark.parametrize(("name", "number", "currency", "total", "windows"), tuple(_theme_variants()))
def test_stored_theme_renders_like_build(demo_results, name, number, currency, total, windows):
    """AC2: match panel data, Plotly figures and unavailable reasons at each window."""
    bundle, rows, _ = demo_results
    stored = ThemeData.from_json(json.loads(rows[name]))
    for months in windows:
        theme = slice_window(stored, months) if THEME_CONTROLS[number].window == "slice" else stored
        if theme.status == "unavailable":
            with pytest.raises(AnalysisUnavailable) as original:
                build(number, bundle, currency, total, months)
            with pytest.raises(AnalysisUnavailable) as replay:
                render_theme(theme)
            assert str(replay.value) == str(original.value)
            continue
        expected = build(number, bundle, currency, total, months)
        actual = render_theme(theme)
        assert (actual.title, actual.note, actual.source, actual.takeaway) == (
            expected.title, expected.note, expected.source, expected.takeaway,
        )
        for stored_panel, panel in zip(actual.panels, expected.panels, strict=True):
            assert (stored_panel.title, stored_panel.unit) == (panel.title, panel.unit)
            assert_frame_equal(stored_panel.data, panel.data)
            if panel.figure is None:
                assert stored_panel.figure is None
            else:
                assert stored_panel.figure.to_json() == panel.figure.to_json()


@pytest.mark.parametrize("option_data", [False, True])
def test_stores_unavailable_options_with_existing_reason(settings, option_data):
    """AC3: absent chains and a provider with no expirations keep today's messages."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)
    yahoo = FakeYahoo(clock, faults={
        "options": Mock(return_value=()) if option_data else Mock(side_effect=RuntimeError),
    })
    run(settings, clock, yahoo)
    yahoo.calls.clear()
    assert run(settings, clock, yahoo, step="analysis-results").status == "ok"
    assert yahoo.calls == []
    with closing(store.open_store(settings.db_path)) as db:
        payload = store.get_result(db, "analysis", A, "theme:19:default", str).payload
        bundle = bundle_from_store(db, A)
    theme = ThemeData.from_json(payload)
    with pytest.raises(AnalysisUnavailable) as raised:
        build(19, bundle)
    assert (theme.status, theme.reason, theme.panels) == ("unavailable", str(raised.value), [])
    if option_data:
        assert theme.reason == "Keine Optionsquotes erfüllen die Qualitätsfilter."


def test_demo_results_fit_gzip_budget_without_network(demo_results):
    """AC4: compress the JSON for every result in the socket-blocked test run."""
    _, rows, _ = demo_results
    payload = json.dumps({name: json.loads(value) for name, value in rows.items()})
    assert len(gzip.compress(payload.encode(), mtime=0)) < 3_000_000


def test_invalid_adjusted_prices_leave_other_results_available(settings):
    """Store unavailable total-return variants if adjusted closes are supplied as text."""
    register(settings, A)
    clock = FakeClock(WEDNESDAY)

    def adjusted_close_as_text(frame):
        """Keep valid unadjusted prices alongside the incompatible adjusted closes."""
        return frame.assign(**{"Adj Close": frame["Adj Close"].astype(str)})

    yahoo = FakeYahoo(clock, {(A, "prices"): adjusted_close_as_text})
    assert run(settings, clock, yahoo).status == "ok"
    result = run(settings, clock, yahoo, step="analysis-results")
    assert result.status == "ok", result.error
    with closing(store.open_store(settings.db_path)) as db:
        total = store.get_result(db, "analysis", A, "comparison:EUR:total", str).payload
        price = store.get_result(db, "analysis", A, "comparison:EUR:price", str).payload
        total_theme = store.get_result(db, "analysis", A, "theme:5:EUR:total:6", str).payload
        price_theme = store.get_result(db, "analysis", A, "theme:1:default", str).payload
    assert ComparisonData.from_json(total).reason == GENERIC_FAILURE
    assert ComparisonData.from_json(price).daily
    assert ThemeData.from_json(total_theme).reason == GENERIC_FAILURE
    assert ThemeData.from_json(price_theme).status == "ok"


def test_results_step_cli_filters_and_stores_missing_history(settings, monkeypatch):
    """Apply both filters without fetching and persist a complete unavailable company."""
    register(settings, B, A)
    monkeypatch.setattr("portfolio_dashboard.backend.__main__.load_settings", lambda: settings)
    for name in ("_load_bundles", "refresh_analysis_data"):
        monkeypatch.setattr(daily, name, Mock(side_effect=AssertionError("Unexpected provider call")))
    assert main(["daily", "analysis-results", "--limit", "1"]) == 0
    with closing(store.open_store(settings.db_path)) as db:
        assert {k for (k,) in db.execute("SELECT DISTINCT key FROM results")} == {A}
    assert main(["daily", "analysis-results", "--only", B, "--limit", "1"]) == 0
    assert main(["daily", "analysis-results", "--only", "UNKNOWN"]) == 1
    with closing(store.open_store(settings.db_path)) as db:
        rows = dict(db.execute("SELECT key, count(*) FROM results GROUP BY key"))
        assert rows == dict.fromkeys((A, B), len(list(_theme_variants())) + len(_COMPARISONS) + 2)
        header = store.get_result(db, "analysis", B, "key_figures", KeyFiguresData).payload
        signal = SignalCardData.from_json(store.get_result(db, "analysis", B, "signal_card", str).payload)
        data = ComparisonData.from_json(
            store.get_result(db, "analysis", B, "comparison:EUR:total", str).payload,
        )
        assert not header.figures and header.reason
        assert not signal.fields and signal.reason
        assert not data.daily and data.reason


def test_result_write_failure_keeps_previous_company_results(settings, monkeypatch):
    """Rollback the company's writes together if an update fails partway through."""
    register(settings, A)
    assert daily.run_daily(settings, step="analysis-results", clock=FakeClock(WEDNESDAY)).status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        before = list(map(tuple, db.execute("SELECT * FROM results ORDER BY name")))

    upsert = store.upsert_result

    def fail_on_header(db, record):
        """Fail after the new run has written the other result types."""
        if record.name == "key_figures":
            raise RuntimeError("Synthetic write failure")
        upsert(db, record)

    monkeypatch.setattr(store, "upsert_result", fail_on_header)
    next_day = FakeClock(WEDNESDAY + timedelta(days=1))
    result = daily.run_daily(settings, step="analysis-results", clock=next_day)
    assert result.status == "failed"
    assert result.error == "Die Analyseergebnisse konnten nicht gespeichert werden."
    with closing(store.open_store(settings.db_path)) as db:
        assert list(map(tuple, db.execute("SELECT * FROM results ORDER BY name"))) == before


def test_refresh_replaces_obsolete_variants_only_for_selected_company(settings):
    """Drop obsolete result names while honoring the company and scope boundaries."""
    register(settings, A, B)
    obsolete = "theme:1:12"
    with closing(store.open_store(settings.db_path)) as db, db:
        for scope, key in (("analysis", A), ("analysis", B), ("valuation", A)):
            store.upsert_result(db, store.Result(scope, key, obsolete, WEDNESDAY.date(), "old"))

    result = daily.run_daily(settings, step="analysis-results", only=A, clock=FakeClock(WEDNESDAY))
    assert result.status == "ok"
    with closing(store.open_store(settings.db_path)) as db:
        assert store.get_result(db, "analysis", A, obsolete, str) is None
        assert store.get_result(db, "analysis", A, "theme:1:default", str) is not None
        assert store.get_result(db, "analysis", B, obsolete, str).payload == "old"
        assert store.get_result(db, "valuation", A, obsolete, str).payload == "old"
