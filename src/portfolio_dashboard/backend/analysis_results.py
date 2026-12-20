"""Compute and store per-company analysis results from local datasets."""

from itertools import product

from portfolio_dashboard.exploration.charts import (
    DATA_ERRORS,
    GENERIC_FAILURE,
    compute_theme,
)
from portfolio_dashboard.exploration.comparison import (
    COMPARISON_WINDOWS,
    ComparisonData,
    comparison_data,
    render_comparison,
)
from portfolio_dashboard.exploration.summary import compute_key_figures
from portfolio_dashboard.exploration.technical_card import compute_signal_card
from portfolio_dashboard.exploration.theme_data import THEME_CONTROLS

from . import store
from .analysis_store import bundle_from_store, selected_companies

_CURRENCIES = ("EUR", "USD")
_RETURN_BASES = {True: "total", False: "price"}
_WINDOWS = {"slice": (max(COMPARISON_WINDOWS),), "values": COMPARISON_WINDOWS}


def _results(bundle):
    """Yield the result names and payloads for a single analysis bundle."""
    comparisons = {}
    symbol = bundle["symbol"]
    for currency, total in product(_CURRENCIES, _RETURN_BASES):
        try:
            variant = comparison_data(bundle, symbol, currency, total)
        except DATA_ERRORS:
            name = bundle["names"].get(symbol, symbol)
            variant = ComparisonData(symbol, name, currency, total, reason=GENERIC_FAILURE)
        comparisons[currency, total] = variant
        yield f"comparison:{currency}:{_RETURN_BASES[total]}", variant.to_json()

    for number, controls in THEME_CONTROLS.items():
        currencies = _CURRENCIES if controls.currency else ("EUR",)
        bases = _RETURN_BASES if controls.total else (True,)
        windows = _WINDOWS.get(controls.window, (12,))
        for currency, total, months in product(currencies, bases, windows):
            parts = []
            if controls.currency:
                parts.append(currency)
            if controls.total:
                parts.append(_RETURN_BASES[total])
            if controls.window == "values":
                parts.append(str(months))
            label = ":".join(parts) or "default"
            if controls.comparison:
                theme = render_comparison(number, [comparisons[currency, total]], months)
            else:
                theme = compute_theme(number, bundle, currency, total, months)
            yield f"theme:{number}:{label}", theme.to_json()

    yield "signal_card", compute_signal_card(bundle).to_json()
    yield "key_figures", compute_key_figures(bundle)


def refresh_analysis_results(db, day, *, only=None, limit=None):
    """Replace each selected company's results in a single transaction."""
    for company in selected_companies(db, only, limit):
        with db:
            bundle = bundle_from_store(db, company.key)
            db.execute("DELETE FROM results WHERE scope = 'analysis' AND key = ?", (company.key,))
            for name, payload in _results(bundle):
                store.upsert_result(db, store.Result("analysis", company.key, name, day, payload))
