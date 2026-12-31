"""2x2 DCF safety-margin and SMA200 trend matrix (#161): pure domain and UI tests.

All fixtures are synthetic and offline. Covers:
- AC1: Base-scenario safety margin via ``price_comparison`` (100/20% -> 80 reached,
  81 not reached, exact equality at target price, GBp/GBP scaling, EUR cross-currency,
  zero safety margin, blocked comparisons).
- AC2: Shared #158 ``daily_sma200`` status mapped to ``über SMA200`` and
  ``auf/unter SMA200`` (including exact SMA200 equality), verified listing
  attribution, traceable price/valuation stands, and real/local bundle wiring.
- AC3: Missing base scenario, missing safety margin, non-comparable currency/unit,
  missing/stale/insufficient trend data listed outside the four cells with reasons;
  each security appears at most once; excluded products stay outside.
- AC4: Descriptive German labels without buy/sell signals; synthetic demo covering
  all four cells, equality at target price and SMA200, and unassigned entries.
"""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from test_price_comparison import AS_OF, EUR, PENCE, POLICY, SHARE_ID, USD, model
from test_valuation_overview import by_name, evaluate, watchlist_items
from test_valuation_ui import (
    clean_environment,
    expander_labels,
    new_app,
    opened,
)

import portfolio_dashboard.valuation_view as view
from portfolio_dashboard.dcf import ScenarioCalculation
from portfolio_dashboard.demo import DEMO_TIMESTAMP, demo_watchlist_entries
from portfolio_dashboard.fundamentals_demo import (
    DEMO_MATRIX_EQUAL_ID,
    DEMO_MATRIX_NOT_REACHED_BELOW_ID,
    DEMO_MATRIX_REACHED_ABOVE_ID,
    DEMO_VALUED_ID,
    demo_fundamentals_loader,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    HistoryPoint,
    PriceHistory,
)
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_comparison import compare_to_price
from portfolio_dashboard.price_periods import SessionCalendar
from portfolio_dashboard.scenarios import SavedScenario
from portfolio_dashboard.technicals import (
    Sma200Result,
    Sma200Status,
    daily_sma200,
)
from portfolio_dashboard.valuation_demo import (
    demo_valuation_source,
)
from portfolio_dashboard.valuation_overview import (
    SCOPE_PORTFOLIO,
    SCOPE_WATCHLIST,
    EvaluationContext,
    FundamentalsState,
    MarginStatus,
    TrendBand,
    ValuationTrendMatrix,
    build_rows,
    build_valuation_trend_matrix,
    collect_subjects,
    filter_matrix,
    matrix_summary,
    safety_margin_status,
    trend_band_for,
)
from portfolio_dashboard.valuations import FxRate
from portfolio_dashboard.watchlist_quotes import demo_entry

D = Decimal
BERLIN = ZoneInfo("Europe/Berlin")


def _listing(
    unit: QuoteUnit = EUR,
    *,
    instrument_id: str = SHARE_ID,
    venue: str = "FRA",
    symbol: str = "SYN.F",
    equity_form: EquityForm = EquityForm.SHARE,
) -> VerifiedListing:
    return VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id=instrument_id,
            trading_venue=venue,
            quote_unit=unit,
            provider_mapping=ProviderMapping("synthetic-provider", symbol),
        ),
        equity_form=equity_form,
        isin=instrument_id,
    )


def _quote(
    price: str,
    unit: QuoteUnit = EUR,
    *,
    observed_at: datetime | None = AS_OF - timedelta(hours=1),
    retrieved_at: datetime = AS_OF,
    source: ValuationSource = ValuationSource.PROVIDER,
) -> Valuation:
    return Valuation(
        D(price),
        ValueStatus.AVAILABLE,
        Provenance(
            source,
            retrieved_at,
            observed_at,
            "synthetic-provider" if source is not ValuationSource.SHEET else None,
        ),
        unit,
    )


def _calendar(days: int = 210) -> tuple[SessionCalendar, tuple[date, ...]]:
    """Build ``days`` weekday sessions ending 2026-10-22."""
    found: list[date] = []
    cursor = date(2026, 10, 22)
    while len(found) < days:
        if cursor.weekday() < 5:
            found.append(cursor)
        cursor -= timedelta(days=1)
    sessions = tuple(reversed(found))
    return (
        SessionCalendar(
            sessions=frozenset(sessions),
            first_day=sessions[0],
            last_day=sessions[-1],
            open_time=time(9, 0),
            close_time=time(17, 30),
        ),
        sessions,
    )


def _history_for(
    sessions: tuple[date, ...],
    closes: tuple[Decimal, ...],
    *,
    retrieved_at: datetime,
) -> PriceHistory:
    points = tuple(
        HistoryPoint(day, close, D("1"))
        for day, close in zip(sessions, closes, strict=True)
    )
    return PriceHistory(
        status=ValueStatus.AVAILABLE,
        unit=EUR,
        provenance=Provenance(
            ValuationSource.PROVIDER, retrieved_at, retrieved_at, "yfinance"
        ),
        exchange_timezone="Europe/Berlin",
        adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        points=points,
    )


# --- AC1: Valuation axis via validated price_comparison -------------------------------


def test_ac1_exact_case_model_100_margin_20_price_80_vs_81():
    listing = _listing(EUR)
    calc: ScenarioCalculation = model("100", "EUR", target="80")
    cmp_80 = compare_to_price(
        calc, listing.instrument, _quote("80", EUR), (listing,), None, POLICY
    )
    cmp_81 = compare_to_price(
        calc, listing.instrument, _quote("81", EUR), (listing,), None, POLICY
    )
    cmp_below = compare_to_price(
        calc, listing.instrument, _quote("79.99", EUR), (listing,), None, POLICY
    )
    assert safety_margin_status(cmp_80, D("0.20")) == (MarginStatus.REACHED, None)
    assert safety_margin_status(cmp_below, D("0.20")) == (MarginStatus.REACHED, None)
    assert safety_margin_status(cmp_81, D("0.20")) == (MarginStatus.NOT_REACHED, None)


def test_ac1_zero_safety_margin_gbp_pence_and_cross_currency_eur():
    # Zero safety margin: price <= model value is reached.
    listing_eur = _listing(EUR)
    calc_zero = model("100", "EUR", target="100")
    cmp_at = compare_to_price(
        calc_zero, listing_eur.instrument, _quote("100", EUR), (listing_eur,), None, POLICY
    )
    cmp_above = compare_to_price(
        calc_zero, listing_eur.instrument, _quote("100.01", EUR), (listing_eur,), None, POLICY
    )
    assert safety_margin_status(cmp_at, D("0")) == (MarginStatus.REACHED, None)
    assert safety_margin_status(cmp_above, D("0")) == (MarginStatus.NOT_REACHED, None)

    # GBp (pence, scale 0.01) vs GBP model value: 150 GBp == 1.50 GBP target (25% off 2 GBP).
    listing_gbp = _listing(PENCE, venue="LSE", symbol="SYN.L")
    calc_gbp = model("2", "GBP", target="1.50")
    cmp_150 = compare_to_price(
        calc_gbp, listing_gbp.instrument, _quote("150", PENCE), (listing_gbp,), None, POLICY
    )
    cmp_151 = compare_to_price(
        calc_gbp, listing_gbp.instrument, _quote("151", PENCE), (listing_gbp,), None, POLICY
    )
    assert safety_margin_status(cmp_150, D("0.25")) == (MarginStatus.REACHED, None)
    assert safety_margin_status(cmp_151, D("0.25")) == (MarginStatus.NOT_REACHED, None)

    # Different currencies compared via EUR: 100 USD model * 0.80 = 80 EUR; 20% margin -> 64 EUR.
    fx = {
        "USD": FxRate(
            "USD",
            "EUR",
            D("0.80"),
            Provenance(ValuationSource.PROVIDER, AS_OF, AS_OF - timedelta(hours=1), "ecb"),
        )
    }
    calc_usd = model("100", "USD", target="80")
    cmp_64 = compare_to_price(
        calc_usd, listing_eur.instrument, _quote("64", EUR), (listing_eur,), fx, POLICY
    )
    cmp_64_01 = compare_to_price(
        calc_usd, listing_eur.instrument, _quote("64.01", EUR), (listing_eur,), fx, POLICY
    )
    assert safety_margin_status(cmp_64, D("0.20")) == (MarginStatus.REACHED, None)
    assert safety_margin_status(cmp_64_01, D("0.20")) == (MarginStatus.NOT_REACHED, None)


def test_ac1_and_ac3_missing_margin_and_blocked_comparisons_are_rejected():
    listing = _listing(EUR)
    calc_no_margin = model("100", "EUR", target=None)
    cmp_ok = compare_to_price(
        calc_no_margin, listing.instrument, _quote("80", EUR), (listing,), None, POLICY
    )
    status, reason = safety_margin_status(cmp_ok, None)
    assert status is None and "Sicherheitsabschlag" in reason

    # Missing FX (USD model vs EUR price without FX).
    calc_usd = model("100", "USD", target="80")
    cmp_no_fx = compare_to_price(
        calc_usd, listing.instrument, _quote("64", EUR), (listing,), None, POLICY
    )
    status, reason = safety_margin_status(cmp_no_fx, D("0.20"))
    assert status is None and "Wechselkurs fehlt" in reason

    # Unit mismatch (USD quote on EUR listing).
    calc_eur = model("100", "EUR", target="80")
    cmp_unit_mismatch = compare_to_price(
        calc_eur, listing.instrument, _quote("80", USD), (listing,), None, POLICY
    )
    status, reason = safety_margin_status(cmp_unit_mismatch, D("0.20"))
    assert status is None and "Kurseinheit" in reason

    # Price observed after as_of is blocked.
    cmp_future = compare_to_price(
        calc_eur,
        listing.instrument,
        _quote("80", EUR, observed_at=AS_OF + timedelta(hours=1)),
        (listing,),
        None,
        POLICY,
    )
    status, reason = safety_margin_status(cmp_future, D("0.20"))
    assert status is None and "Vergleichszeitpunkt" in reason


# --- AC2: Shared #158 daily SMA200 status and verified listing attribution ------------


def test_ac2_shared_daily_sma200_maps_above_at_below_and_missing():
    calendar, sessions = _calendar(205)
    window_200 = sessions[-200:]
    after_close = datetime(2026, 10, 22, 18, 0, tzinfo=BERLIN)
    before_close = datetime(2026, 10, 22, 15, 0, tzinfo=BERLIN)

    # Exact equality on SMA200 -> Sma200Status.AT -> auf/unter SMA200.
    flat = _history_for(window_200, (D("100"),) * 200, retrieved_at=after_close)
    at_result = daily_sma200(flat, calendar, after_close)
    assert at_result.status is Sma200Status.AT
    assert trend_band_for(at_result) == (TrendBand.AT_OR_BELOW_SMA200, None)
    assert TrendBand.AT_OR_BELOW_SMA200.value == "auf/unter SMA200"

    # Strictly above SMA200 -> Sma200Status.ABOVE -> über SMA200.
    rising = _history_for(
        window_200, (*(D("100"),) * 199, D("100.01")), retrieved_at=after_close
    )
    above_result = daily_sma200(rising, calendar, after_close)
    assert above_result.status is Sma200Status.ABOVE
    assert trend_band_for(above_result) == (TrendBand.ABOVE_SMA200, None)
    assert TrendBand.ABOVE_SMA200.value == "über SMA200"

    # Strictly below SMA200 -> Sma200Status.BELOW -> auf/unter SMA200.
    falling = _history_for(
        window_200, (*(D("100"),) * 199, D("99.99")), retrieved_at=after_close
    )
    below_result = daily_sma200(falling, calendar, after_close)
    assert below_result.status is Sma200Status.BELOW
    assert trend_band_for(below_result) == (TrendBand.AT_OR_BELOW_SMA200, None)

    # Stale history (fetched before close) -> unassigned with German reason.
    stale = _history_for(window_200, (D("100"),) * 200, retrieved_at=before_close)
    stale_result = daily_sma200(stale, calendar, after_close)
    band, reason = trend_band_for(stale_result)
    assert band is None and "vor dem letzten Handelsschluss" in reason

    # Insufficient history -> unassigned with German reason.
    short = _history_for(sessions[-150:], (D("100"),) * 150, retrieved_at=after_close)
    short_result = daily_sma200(short, calendar, after_close)
    band, reason = trend_band_for(short_result)
    assert band is None and "zu kurze Kurshistorie" in reason


def test_ac2_verified_listing_attribution_does_not_mix_venues_or_unverified_entries():
    source = demo_valuation_source()
    registry = source.listings
    # Portfolio has Demo-Aktie A on FRA; give FRA an insufficient_history signal while
    # Watchlist tracks the same security on a different venue (GER) with ABOVE.
    # Because the compared price comes from FRA, FRA's trend stays authoritative
    # instead of silently borrowing GER's SMA200.
    fra_missing_signals = (
        replace(
            source.portfolio_signals[0],
            daily_sma200=Sma200Result(reason="insufficient_history"),
        ),
        *source.portfolio_signals[1:],
    )
    subjects = collect_subjects(
        source.portfolio,
        demo_watchlist_entries(),
        registry,
        portfolio_signals=fra_missing_signals,
    )
    from test_valuation_overview import load_fundamentals

    loader = demo_fundamentals_loader()
    loaded = load_fundamentals(source, loader, subjects, refresh=False)
    rows = build_rows(
        subjects,
        EvaluationContext(
            registry,
            DEMO_TIMESTAMP,
            FundamentalsState(loaded.bundle, True, loaded.error),
            loaded.documents,
            demo=True,
        ),
    )
    matrix = build_valuation_trend_matrix(rows)
    unassigned = {item.row.name: item.reasons for item in matrix.unassigned}
    assert "Demo-Aktie A" in unassigned
    assert any("zu kurze Kurshistorie" in r for r in unassigned["Demo-Aktie A"])

    # When Watchlist tracks the EXACT SAME verified listing (FRA) with ABOVE while Depot
    # had sheet_fallback, the same verified listing's status is usable.
    fra_watch_item = watchlist_items(
        [
            [
                "Demo-Aktie FRA",
                "120,00",
                "1,0",
                "0,5",
                "DEMO-A",
                "Aktie",
                "DEMOA.F",
                "FRA",
                "EUR",
                "Demo",
            ]
        ]
    )[0]
    fra_watch_entry = replace(
        demo_entry(
            fra_watch_item,
            (D("1"), D("1"), D("1"), D("1")),
            D("120"),
            EUR,
            date(2026, 10, 22),
            DEMO_TIMESTAMP,
        ),
        daily_sma200=Sma200Result(Sma200Status.ABOVE),
    )
    subjects_same = collect_subjects(
        source.portfolio,
        (fra_watch_entry,),
        registry,
        portfolio_signals=fra_missing_signals,
    )
    rows_same = build_rows(
        subjects_same,
        EvaluationContext(
            registry,
            DEMO_TIMESTAMP,
            FundamentalsState(loaded.bundle, True, loaded.error),
            loaded.documents,
            demo=True,
        ),
    )
    matrix_same = build_valuation_trend_matrix(rows_same)
    cell = matrix_same.cell(MarginStatus.NOT_REACHED, TrendBand.ABOVE_SMA200)
    assert [entry.row.name for entry in cell.entries] == ["Demo-Aktie A"]
    assert cell.entries[0].listing_label == "DEMOA.F (FRA)"

    # Even when portfolio_signals is empty/omitted, Depot's FRA price must NOT
    # borrow Watchlist's GER SMA200 across venues.
    subjects_no_depot_signals = collect_subjects(
        source.portfolio,
        demo_watchlist_entries(),
        registry,
        portfolio_signals=(),
    )
    rows_no_depot_signals = build_rows(
        subjects_no_depot_signals,
        EvaluationContext(
            registry,
            DEMO_TIMESTAMP,
            FundamentalsState(loaded.bundle, True, loaded.error),
            loaded.documents,
            demo=True,
        ),
    )
    matrix_no_depot_signals = build_valuation_trend_matrix(rows_no_depot_signals)
    unassigned_no_signals = {
        item.row.name: item for item in matrix_no_depot_signals.unassigned
    }
    assert "Demo-Aktie A" in unassigned_no_signals
    assert unassigned_no_signals["Demo-Aktie A"].row.listing_label == "DEMOA.F (FRA)"
    assert any(
        "Kurshistorie nicht verfügbar" in r
        for r in unassigned_no_signals["Demo-Aktie A"].reasons
    )

    # Watchlist-only valued stock uses its verified Watchlist listing SMA200 and
    # exposes its session_date in price_stand_label.
    wl_only_entries = (demo_watchlist_entries()[0],)
    subjects_wl = collect_subjects(None, wl_only_entries, registry)
    rows_wl = build_rows(
        subjects_wl,
        EvaluationContext(
            registry,
            DEMO_TIMESTAMP,
            FundamentalsState(loaded.bundle, True, loaded.error),
            loaded.documents,
            demo=True,
        ),
    )
    matrix_wl = build_valuation_trend_matrix(rows_wl)
    wl_cell = matrix_wl.cell(MarginStatus.REACHED, TrendBand.ABOVE_SMA200)
    assert [entry.row.name for entry in wl_cell.entries] == ["Demo-Aktie DE"]
    assert wl_cell.entries[0].listing_label == "DEMOA.DE (GER)"
    assert "Kursstand 22.10.2026" in wl_cell.entries[0].price_stand_label


def test_ac2_portfolio_signals_length_mismatch_raises():
    source = demo_valuation_source()
    with pytest.raises(ValueError, match="portfolio_signals"):
        collect_subjects(
            source.portfolio,
            (),
            source.listings,
            portfolio_signals=source.portfolio_signals[:1],
        )


# --- AC3: Unassigned cases, deduplication, excluded products -------------------------


def test_ac3_unassigned_reasons_deduplication_and_excluded_products():
    # 1. Missing safety margin in base scenario -> unassigned with explicit reason.
    def drop_margin(document):
        saved = tuple(
            SavedScenario(replace(s.assumptions, safety_margin=None), s.model_version)
            if s.assumptions.scenario is Scenario.BASE
            else s
            for s in document.scenarios
        )
        return replace(document, scenarios=saved)

    rows_no_margin = evaluate(mutate=drop_margin)
    matrix_no_margin = build_valuation_trend_matrix(rows_no_margin)
    assert matrix_no_margin.assigned_count == 0
    reasons_a = next(
        item.reasons
        for item in matrix_no_margin.unassigned
        if item.row.name == "Demo-Aktie A"
    )
    assert any("Sicherheitsabschlag im Basisszenario fehlt" in r for r in reasons_a)

    # 2. Partial valuation missing base scenario -> unassigned with explicit reason.
    def drop_base(document):
        saved = tuple(
            s for s in document.scenarios if s.assumptions.scenario is not Scenario.BASE
        )
        return replace(document, scenarios=saved)

    rows_no_base = evaluate(mutate=drop_base)
    matrix_no_base = build_valuation_trend_matrix(rows_no_base)
    assert matrix_no_base.assigned_count == 0
    reasons_base = next(
        item.reasons
        for item in matrix_no_base.unassigned
        if item.row.name == "Demo-Aktie A"
    )
    assert any("Basisszenario fehlt" in r for r in reasons_base)

    # 3. Each valued security appears at most once even if duplicate rows are supplied;
    #    excluded products (ETFs) appear in neither cells nor unassigned.
    rows = evaluate()
    first = by_name(rows)["Demo-Aktie A"]
    matrix = build_valuation_trend_matrix((*rows, first))
    all_names = [
        entry.row.name for cell in matrix.cells for entry in cell.entries
    ] + [item.row.name for item in matrix.unassigned]
    assert all_names.count("Demo-Aktie A") == 1
    assert "Demo-Fonds B" not in all_names
    assert "Demo-ETF DE" not in all_names


# --- AC4: Synthetic demo covers all 4 cells, equalities, unassigned, UI & local ------


def test_ac4_synthetic_demo_matrix_covers_all_four_cells_equalities_and_unassigned():
    rows = evaluate()
    matrix = build_valuation_trend_matrix(rows)

    assert matrix.assigned_count == 4
    assert len(matrix.unassigned) == 4
    assert matrix.considered_count == 8

    reached_above = matrix.cell(MarginStatus.REACHED, TrendBand.ABOVE_SMA200)
    reached_below = matrix.cell(MarginStatus.REACHED, TrendBand.AT_OR_BELOW_SMA200)
    not_reached_above = matrix.cell(MarginStatus.NOT_REACHED, TrendBand.ABOVE_SMA200)
    not_reached_below = matrix.cell(
        MarginStatus.NOT_REACHED, TrendBand.AT_OR_BELOW_SMA200
    )

    assert [e.row.name for e in reached_above.entries] == ["Demo-Aktie Wert"]
    assert [e.row.name for e in reached_below.entries] == ["Demo-Aktie Ziel"]
    assert [e.row.name for e in not_reached_above.entries] == ["Demo-Aktie A"]
    assert [e.row.name for e in not_reached_below.entries] == ["Demo-Aktie Trend"]

    # Equality at BOTH target price and SMA200 in Demo-Aktie Ziel.
    equal_entry = reached_below.entries[0]
    assert equal_entry.compared_price_label == equal_entry.compared_target_label == "108,12 EUR"
    assert equal_entry.discount_label == "+20,00 %"
    assert equal_entry.margin_label == "20,00 %"
    assert equal_entry.sma200_label == "Auf SMA200"
    assert equal_entry.listing_label == "DEMOZ.F (FRA)"
    assert "23.10.2026" in equal_entry.price_stand_label
    assert "Annahmen vom 23.10.2026" in equal_entry.valuation_stand_label

    # Unassigned entries carry concrete reasons.
    unassigned = {item.row.name: item.reasons for item in matrix.unassigned}
    assert set(unassigned) == {
        "Demo-Aktie US",
        "Demo-Aktie NYSE",
        "Demo-Krypto",
        "Demo-ohne Kurs",
    }
    assert any("Basisszenario fehlt" in r for r in unassigned["Demo-Aktie US"])
    assert any("Modell nicht unterstützt" in r for r in unassigned["Demo-Aktie NYSE"])
    assert any("zu kurze Kurshistorie" in r for r in unassigned["Demo-Aktie NYSE"])
    assert any("Zuordnung fehlt" in r for r in unassigned["Demo-Krypto"])

    # No banned buy/sell signal wording in any matrix title, entry or reason.
    banned = (
        "kaufen",
        "verkaufen",
        "kaufsignal",
        "verkaufssignal",
        "unterbewertet",
        "überbewertet",
        "empfehl",
    )
    texts = [cell.title for cell in matrix.cells]
    for cell in matrix.cells:
        for entry in cell.entries:
            texts.extend(
                (
                    entry.sma200_label,
                    entry.price_stand_label,
                    entry.valuation_stand_label,
                    entry.listing_label,
                )
            )
    for item in matrix.unassigned:
        texts.extend(item.reasons)
    combined = " ".join(texts).lower()
    assert not any(word in combined for word in banned)


def test_ac4_ui_renders_2x2_matrix_above_overview_and_follows_filters(monkeypatch):
    clean_environment(monkeypatch)
    monkeypatch.setenv("PORTFOLIO_WATCHLIST_RANGE", "Synthetic!A1:J400")
    app = opened()
    assert not app.exception and not app.error
    assert [s.value for s in app.subheader][:3] == [
        "Innerer Wert",
        "DCF-Sicherheitsabschlag und SMA200-Status",
        "Bewertungsübersicht",
    ]
    markdown_text = "\n".join(m.value for m in app.markdown)
    for expected in (
        "Sicherheitsabschlag erreicht · über SMA200 (1)",
        "Sicherheitsabschlag erreicht · auf/unter SMA200 (1)",
        "Sicherheitsabschlag nicht erreicht · über SMA200 (1)",
        "Sicherheitsabschlag nicht erreicht · auf/unter SMA200 (1)",
        "Demo-Aktie Wert",
        "Demo-Aktie Ziel",
        "Demo-Aktie A",
        "Demo-Aktie Trend",
        "Auf SMA200",
        "DEMOZ.F (FRA)",
        "Kurs 108,12 EUR ≤ Zielpreis 108,12 EUR",
    ):
        assert expected in markdown_text

    assert "Nicht zugeordnete Titel (4)" in expander_labels(app)
    unassigned_exp = next(
        e for e in app.expander if e.label.startswith("Nicht zugeordnete Titel")
    )
    unassigned_text = "\n".join(m.value for m in unassigned_exp.markdown)
    for expected in (
        "Demo-Aktie US",
        "Demo-Aktie NYSE",
        "Demo-Krypto",
        "Demo-ohne Kurs",
        "zu kurze Kurshistorie",
    ):
        assert expected in unassigned_text

    # Scope filter updates matrix counts cleanly.
    app.radio(key=view.SCOPE_KEY).set_value(SCOPE_PORTFOLIO).run()
    assert "Nicht zugeordnete Titel (0)" in expander_labels(app)
    app.radio(key=view.SCOPE_KEY).set_value(SCOPE_WATCHLIST).run()
    assert "Nicht zugeordnete Titel (4)" in expander_labels(app)
    wl_markdown = "\n".join(m.value for m in app.markdown)
    assert "Sicherheitsabschlag nicht erreicht · über SMA200 (1)" in wl_markdown
    assert "Sicherheitsabschlag erreicht · über SMA200 (0)" in wl_markdown


def test_ac2_local_mode_displays_stored_valuation_matrix(monkeypatch, tmp_path):
    """Show the stored matrix from the directory snapshot with the Depot filter."""
    from test_snapshot_source import _configure_local_dir, _copy_demo_snapshot

    clean_environment(monkeypatch)
    directory = _copy_demo_snapshot(tmp_path)
    _configure_local_dir(monkeypatch, directory)

    def forbidden(*args, **kwargs):
        """Detect recalculation of the published matrix from the Depot bundle."""
        raise AssertionError("The directory snapshot already contains the matrix")

    monkeypatch.setattr(view, "build_valuation_trend_matrix", forbidden)
    app = opened(new_app().run())
    app.radio(key=view.SCOPE_KEY).set_value(SCOPE_PORTFOLIO).run()
    assert not app.exception and not app.error
    assert "Nicht zugeordnete Titel (0)" in expander_labels(app)
    text = "\n".join(m.value for m in app.markdown)
    assert "Sicherheitsabschlag erreicht · über SMA200 (1)" in text
    assert "Sicherheitsabschlag erreicht · auf/unter SMA200 (1)" in text
    assert "Sicherheitsabschlag nicht erreicht · über SMA200 (1)" in text
    assert "Sicherheitsabschlag nicht erreicht · auf/unter SMA200 (1)" in text
    coordinator = app.session_state["own.coordinator"]
    matrix = coordinator.valuation_overview().matrix
    assert {entry.row.key for cell in matrix.cells for entry in cell.entries} == {
        DEMO_VALUED_ID,
        DEMO_MATRIX_REACHED_ABOVE_ID,
        DEMO_MATRIX_EQUAL_ID,
        DEMO_MATRIX_NOT_REACHED_BELOW_ID,
    }


def test_filter_matrix_single_row_and_empty_selection():
    """AC2: single-row and empty filters keep cell membership and summaries."""
    rows = evaluate()
    matrix = build_valuation_trend_matrix(rows)
    target_row = by_name(rows)["Demo-Aktie Ziel"]

    single = filter_matrix(matrix, (target_row,))
    assert single.assigned_count == 1
    assert len(single.unassigned) == 0
    assert single.considered_count == 1
    assert [
        e.row.name
        for e in single.cell(MarginStatus.REACHED, TrendBand.AT_OR_BELOW_SMA200).entries
    ] == ["Demo-Aktie Ziel"]
    assert all(
        len(cell.entries) == 0
        for cell in single.cells
        if not (
            cell.margin_status is MarginStatus.REACHED
            and cell.trend_band is TrendBand.AT_OR_BELOW_SMA200
        )
    )
    assert matrix_summary(single) == (
        "Zugeordnet: 1 von 1 betrachteten Aktien · Nicht zugeordnet: 0."
    )

    empty = filter_matrix(matrix, ())
    assert empty.assigned_count == 0
    assert len(empty.unassigned) == 0
    assert empty.considered_count == 0
    assert all(len(cell.entries) == 0 for cell in empty.cells)
    assert matrix_summary(empty) == (
        "Zugeordnet: 0 von 0 betrachteten Aktien · Nicht zugeordnet: 0."
    )


def test_fresh_process_imports_and_isolation():
    """AC3: overview re-exports match valuation_matrix and avoid UI/provider imports."""
    script = """
import sys
import portfolio_dashboard.valuation_matrix as matrix_mod
import portfolio_dashboard.valuation_rows as rows_mod

forbidden = (
    "streamlit",
    "yfinance",
    "portfolio_dashboard.web",
    "portfolio_dashboard.backend",
    "portfolio_dashboard.fundamentals_loader",
    "portfolio_dashboard.snapshot_source",
    "portfolio_dashboard.valuation_overview",
)
loaded = sorted(m for m in sys.modules if m.startswith(forbidden))
assert not loaded, f"Unexpected imports in valuation_matrix: {loaded}"

import portfolio_dashboard.valuation_overview as overview_mod

for name in (
    "MarginStatus",
    "TrendBand",
    "MATRIX_ROW_ORDER",
    "MATRIX_COLUMN_ORDER",
    "MatrixEntry",
    "MatrixCell",
    "UnassignedMatrixEntry",
    "ValuationTrendMatrix",
    "safety_margin_status",
    "trend_band_for",
    "build_valuation_trend_matrix",
    "filter_matrix",
    "matrix_entry_texts",
    "matrix_summary",
    "unassigned_texts",
    "MATRIX_TITLE",
    "MATRIX_CAPTION",
    "MATRIX_EMPTY_NOTE",
    "MATRIX_CELL_EMPTY_NOTE",
    "ALL_ASSIGNED_NOTE",
):
    assert getattr(overview_mod, name) is getattr(matrix_mod, name), name

for name in ("Status", "ScenarioView", "OverviewRow", "comparison_reason_text"):
    assert getattr(overview_mod, name) is getattr(rows_mod, name), name
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_matrix_codec_round_trip_after_extraction():
    """AC3: snapshots encoded with existing $type tags and enum names still decode."""
    from portfolio_dashboard.backend.codec import decode, encode

    matrix = build_valuation_trend_matrix(evaluate())
    serialized = json.loads(json.dumps(encode(matrix)))
    assert serialized["$type"] == "ValuationTrendMatrix"
    assert serialized["cells"][0]["$type"] == "MatrixCell"
    assert serialized["cells"][0]["margin_status"] == "REACHED"
    assert serialized["cells"][0]["trend_band"] == "ABOVE_SMA200"
    assert serialized["cells"][0]["entries"][0]["row"]["$type"] == "OverviewRow"
    assert decode(ValuationTrendMatrix, serialized) == matrix
