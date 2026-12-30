"""Offline tests for atomic refresh, read-only Sheet updates and failure states (M5-04)."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from portfolio_dashboard import handbook, local_source
from portfolio_dashboard.config import (
    AppConfig,
    CacheTTLs,
    LoginConfig,
    Mode,
    Provider,
    SourceConfig,
    SourceKind,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.local_source import build_local_coordinator, venue_calendars
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    FxObservation,
    HistoryPoint,
    PriceHistory,
    PriceObservation,
    VerifiedFxPair,
)
from portfolio_dashboard.models import (
    CostBasis,
    CostBasisStatus,
    DataWarning,
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_periods import SessionCalendar, session_calendar
from portfolio_dashboard.quote_cache import QuoteCache
from portfolio_dashboard.refresh import (
    DATA_UNAVAILABLE_TEXT,
    PortfolioRefreshCoordinator,
    format_snapshot_age,
)
from portfolio_dashboard.sheet_parser import (
    NumberLocale,
    SheetMetadata,
)
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
)
from portfolio_dashboard.sheets_adapter import JournalSheetsReader, read_leverage
from portfolio_dashboard.treemap import (
    SHEET_UNKNOWN_QUOTE_STATUS,
    Performance,
    build_kpis,
    build_position_details,
    build_status_notes,
    build_table_rows,
)
from portfolio_dashboard.ui import REFRESH_BUTTON_KEY, render_dashboard
from portfolio_dashboard.valuations import EurValuationStatus, value_portfolio

EUR = QuoteUnit("EUR", Decimal("1"))
USD = QuoteUnit("USD", Decimal("1"))
T0 = datetime(2026, 10, 23, 10, 0, tzinfo=UTC)


class _ReadOnlySheetResponse:
    """Synthetic HTTP response for read-only Sheets GET requests."""

    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.closed = False

    def json(self, **kwargs):
        return self._payload

    def close(self) -> None:
        self.closed = True


class _ReadOnlySheetSession:
    """Synthetic Sheets session that only permits GET and records calls."""

    def __init__(self, responses: list[_ReadOnlySheetResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
        allow_redirects: bool,
        verify: bool,
    ) -> _ReadOnlySheetResponse:
        self.calls.append(
            {
                "method": "GET",
                "url": url,
                "params": dict(params),
            }
        )
        return self.responses.pop(0)


class _FakeMarketProvider:
    """Deterministic offline market-data provider for refresh tests."""

    def __init__(
        self,
        *,
        quote_price: Decimal = Decimal("100"),
        observed_at: datetime = T0,
        fail_quotes: bool = False,
        history_bars: tuple[HistoryPoint, ...] = (),
    ) -> None:
        self.quote_price = quote_price
        self.observed_at = observed_at
        self.fail_quotes = fail_quotes
        self.history_bars = history_bars
        self.quote_calls = 0

    def latest_quote(self, instrument: Instrument) -> PriceObservation:
        self.quote_calls += 1
        prov = Provenance(
            ValuationSource.PROVIDER,
            self.observed_at,
            observed_at=self.observed_at,
            provider="yfinance",
        )
        if self.fail_quotes:
            return PriceObservation(
                Valuation(None, ValueStatus.MISSING, prov),
                AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            )
        return PriceObservation(
            Valuation(
                self.quote_price,
                ValueStatus.AVAILABLE,
                prov,
                instrument.quote_unit or EUR,
            ),
            AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        )

    def fx(self, pair: VerifiedFxPair) -> FxObservation:
        prov = Provenance(
            ValuationSource.PROVIDER,
            self.observed_at,
            observed_at=self.observed_at,
            provider="yfinance",
        )
        return FxObservation(pair, Decimal("0.90"), ValueStatus.AVAILABLE, prov)

    def history(
        self,
        instrument: Instrument,
        start: date,
        end: date,
        *,
        minimum_points: int = 2,
    ) -> PriceHistory:
        prov = Provenance(
            ValuationSource.PROVIDER,
            self.observed_at,
            observed_at=self.observed_at,
            provider="yfinance",
        )
        if len(self.history_bars) < minimum_points:
            return PriceHistory(ValueStatus.MISSING, prov)
        return PriceHistory(
            ValueStatus.AVAILABLE,
            prov,
            points=self.history_bars,
            unit=instrument.quote_unit or EUR,
            exchange_timezone="Europe/Berlin",
            adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
        )


def _sheet_metadata() -> SheetMetadata:
    return SheetMetadata(
        number_locale=NumberLocale.GERMAN,
        cost_basis_verified_remaining=True,
    )


def _sheet_payload(rows: list[list]) -> dict:
    """Journal tables (ADR 0012) for synthetic depot rows in the former A–M layout."""
    instruments = [list(INSTRUMENT_COLUMNS)]
    transactions = [list(TRANSACTION_COLUMNS)]
    prices = [list(PRICE_COLUMNS)]
    for number, row in enumerate(rows, 1):
        isin = f"XX{number:09d}{number % 10}"
        name, kind, quantity, price, cost, category = (
            row[0], row[2], row[3], row[6], row[8], row[11]
        )
        instruments.append([isin, name, kind, "", "", "", category, "", "", "", "", ""])
        amount = cost if isinstance(cost, (int, float)) else 1
        transactions.append(
            [f"T{number:05d}", 46000, isin, "Kauf", quantity, "", "", "", amount, "", "", ""]
        )
        if price not in ("", None):
            prices.append([isin, "", price])
    return {"valueRanges": [{"majorDimension": "ROWS", "values": table}
                            for table in (instruments, transactions, prices)]}


def _journal_reader(session) -> JournalSheetsReader:
    source = SourceConfig(kind=SourceKind.GOOGLE_SHEETS, spreadsheet_id="synthetic_sheet_id_123")
    return JournalSheetsReader(source, session, {"FRA": "EUR"})


def _sample_calendar() -> SessionCalendar:
    days = [
        date(2025, 10, 23),
        date(2026, 9, 23),
        date(2026, 10, 16),
        date(2026, 10, 22),
        date(2026, 10, 23),
    ]
    return session_calendar(
        days,
        time(9, 0),
        time(17, 30),
        date(2025, 10, 1),
        date(2026, 10, 23),
    )


def test_sheet_changes_appear_after_manual_refresh_without_write_access():
    payload_v1 = _sheet_payload(
        [
            [
                "Synthetik Aktie",
                "SYN-A",
                "Aktie",
                10,
                "FRA:SYNA",
                "EUR",
                100,
                1000,
                800,
                25,
                200,
                "Tech",
                100,
            ],
        ]
    )
    payload_v2 = _sheet_payload(
        [
            [
                "Synthetik Aktie",
                "SYN-A",
                "Aktie",
                15,
                "FRA:SYNA",
                "EUR",
                100,
                1500,
                1200,
                25,
                300,
                "Tech",
                75,
            ],
            [
                "Synthetik ETF",
                "SYN-E",
                "ETF",
                5,
                "FRA:SYNE",
                "EUR",
                100,
                500,
                450,
                11,
                50,
                "Welt",
                25,
            ],
        ]
    )
    session = _ReadOnlySheetSession(
        [
            _ReadOnlySheetResponse(200, payload_v1),
            _ReadOnlySheetResponse(200, payload_v2),
        ]
    )
    adapter = _journal_reader(session)
    now = T0
    provider = _FakeMarketProvider()
    cache = QuoteCache(
        provider=provider,
        ttls=CacheTTLs(quotes_seconds=300, history_seconds=3600, holdings_seconds=300),
        clock=lambda: now,
    )
    coordinator = PortfolioRefreshCoordinator(
        adapter.read,
        cache,
        clock=lambda: now,
    )

    bundle_initial = coordinator.load(refresh=False)
    assert bundle_initial.available
    assert bundle_initial.valuation.total_eur == Decimal("1000")
    assert len(bundle_initial.valuation.groups) == 1
    assert len(session.calls) == 1
    assert session.calls[0]["method"] == "GET"

    # Without refresh=True, TTL keeps the first snapshot without another GET.
    now = T0 + timedelta(seconds=30)
    bundle_cached = coordinator.load(refresh=False)
    assert len(session.calls) == 1
    assert bundle_cached.valuation.total_eur == Decimal("1000")

    # Manual refresh=True bypasses TTL, issues read-only GET, and swaps atomically.
    now = T0 + timedelta(minutes=2)
    bundle_refreshed = coordinator.load(refresh=True)
    assert len(session.calls) == 2
    assert all(call["method"] == "GET" for call in session.calls)
    assert not hasattr(session, "post")
    assert not hasattr(session, "put")
    assert bundle_refreshed.available
    assert not bundle_refreshed.using_cached_stand
    assert bundle_refreshed.valuation.total_eur == Decimal("2000")
    assert len(bundle_refreshed.valuation.groups) == 2
    assert bundle_refreshed.snapshot.attempted_at == now


def test_manual_sheet_values_without_timestamp_are_named_sheet_wert_kursstand_unbekannt():
    payload = _sheet_payload(
        [
            [
                "Manuelles Derivat",
                "DER-1",
                "Derivat",
                4,
                "",
                "EUR",
                100,
                400,
                "k. A.",
                "",
                "",
                "Derivate",
                100,
            ],
        ]
    )
    session = _ReadOnlySheetSession([_ReadOnlySheetResponse(200, payload)])
    adapter = _journal_reader(session)
    cache = QuoteCache(provider=_FakeMarketProvider(), clock=lambda: T0)
    coordinator = PortfolioRefreshCoordinator(
        adapter.read, cache, clock=lambda: T0
    )

    bundle = coordinator.load(refresh=False)
    perfs = bundle.performances_for("Kursentwicklung", "Heute")
    reasons = bundle.reasons_for("Kursentwicklung", "Heute")
    rows = build_table_rows(
        bundle.valuation, perfs, period_reasons=reasons
    )
    kpis = build_kpis(bundle.valuation, perfs)
    notes = build_status_notes(
        bundle.valuation, perfs, period_reasons=reasons
    )

    assert len(rows) == 1
    assert "Keine Kurszuordnung" in rows[0].status
    assert reasons == ("unverified_instrument",)
    assert SHEET_UNKNOWN_QUOTE_STATUS in rows[0].status
    assert SHEET_UNKNOWN_QUOTE_STATUS in kpis.total_status_note
    assert any(SHEET_UNKNOWN_QUOTE_STATUS in note for note in notes)


def _course_status_bundle(
    *, mapped, failure_code="provider_failure", sheet_price="100", history_code=None,
    market_provider=None,
):
    """Refresh a synthetic identified position without any provider network access."""
    instrument = Instrument(
        InstrumentType.STOCK,
        instrument_id="SYNTHETIC-IDENTITY",
        trading_venue="FRA",
        quote_unit=EUR,
    )
    listing = VerifiedListing(
        instrument=Instrument(
            InstrumentType.STOCK,
            instrument_id=instrument.instrument_id,
            trading_venue="FRA",
            quote_unit=EUR,
            provider_mapping=ProviderMapping("yfinance", "SYNTHETIC.F"),
        ),
        equity_form=EquityForm.SHARE,
    )
    position = Position(
        name="Synthetische Position",
        quantity=Decimal(2),
        instrument=instrument,
        category=None,
        source_row=2,
        imported_at=T0,
        valuation=(
            Valuation(Decimal(sheet_price), ValueStatus.AVAILABLE,
                      Provenance(ValuationSource.SHEET, T0), EUR)
            if sheet_price is not None else None
        ),
    )
    snapshot = PortfolioSnapshot(T0, SnapshotStatus.COMPLETE, (position,))

    class RejectedQuoteProvider(_FakeMarketProvider):
        def latest_quote(self, instrument):
            if history_code is not None:
                return super().latest_quote(instrument)
            self.quote_calls += 1
            return PriceObservation(
                Valuation(
                    None,
                    ValueStatus.MISSING,
                    Provenance(ValuationSource.PROVIDER, T0, provider="yfinance"),
                    warnings=(DataWarning(failure_code, "SYNTHETIC PRIVATE DETAIL"),),
                )
            )

        def history(self, instrument, start, end, *, minimum_points=2):
            return PriceHistory(
                ValueStatus.MISSING,
                Provenance(ValuationSource.PROVIDER, T0, provider="yfinance"),
                warnings=(DataWarning(history_code, "SYNTHETIC PRIVATE HISTORY"),),
            )

    provider = market_provider or RejectedQuoteProvider()
    coordinator = PortfolioRefreshCoordinator(
        lambda _: snapshot,
        QuoteCache(provider, clock=lambda: T0),
        listings=(listing,) if mapped else (),
        # Missing calendar must not mask mapping/rejected-quote reasons.
        calendars={"FRA": _sample_calendar()} if history_code or market_provider else {},
        clock=lambda: T0,
    )
    return coordinator.load(), provider


@pytest.mark.parametrize("sheet_price", ["100", None])
def test_missing_listing_is_named_even_with_identity_and_without_a_sheet_value(sheet_price):
    bundle, provider = _course_status_bundle(mapped=False, sheet_price=sheet_price)
    assert bundle.available
    assert provider.quote_calls == 0
    for period in ("Heute", "Woche", "Monat", "Jahr"):
        assert bundle.reasons_for("Kursentwicklung", period) == ("unverified_instrument",)
        rows = build_table_rows(
            bundle.valuation, bundle.performances_for("Kursentwicklung", period),
            period_reasons=bundle.reasons_for("Kursentwicklung", period),
        )
        assert "Keine Kurszuordnung" in rows[0].status
        assert "Kursabruf fehlgeschlagen" not in rows[0].status
        assert "Keine Kurszuordnung" in " ".join(build_position_details(rows)[0])
        assert "Keine Kurszuordnung" in " ".join(build_status_notes(
            bundle.valuation, bundle.performances_for("Kursentwicklung", period),
            period_reasons=bundle.reasons_for("Kursentwicklung", period),
        ))
    assert "Keine Kurszuordnung" in build_table_rows(
        bundle.valuation, (Performance(None),), is_personal_view=True
    )[0].status


def test_verified_listing_without_provider_mapping_still_groups_partial_holdings():
    instrument = Instrument(
        InstrumentType.STOCK, instrument_id="SYNTHETIC-IDENTITY", trading_venue="FRA",
        quote_unit=EUR,
    )
    listing = VerifiedListing(instrument=instrument, equity_form=EquityForm.SHARE)
    positions = tuple(
        Position(
            name="Synthetische Position", quantity=Decimal(1), instrument=instrument,
            category=None, source_row=row, imported_at=T0,
            valuation=Valuation(Decimal(100), ValueStatus.AVAILABLE,
                                Provenance(ValuationSource.SHEET, T0), EUR),
        )
        for row in (2, 3)
    )
    provider = _FakeMarketProvider()
    coordinator = PortfolioRefreshCoordinator(
        lambda _: PortfolioSnapshot(T0, SnapshotStatus.COMPLETE, positions),
        QuoteCache(provider, clock=lambda: T0),
        listings=(listing,),
        clock=lambda: T0,
    )
    bundle = coordinator.load()
    assert bundle.available and provider.quote_calls == 0
    assert len(bundle.valuation.groups) == 1
    assert bundle.valuation.total_eur == Decimal(200)


@pytest.mark.parametrize("sheet_price", ["100", None])
@pytest.mark.parametrize(("code", "reason"), [
    ("instrument_metadata_mismatch", "Instrument oder Handelsplatz weicht ab"),
    ("provider_failure", "Kursanbieter nicht erreichbar"),
    ("unknown_or_conflicting_unit", "Währung oder Kurseinheit unklar"),
    ("provider_backoff", "Abruf vorübergehend pausiert"),
    ("SYNTHETIC-UNKNOWN-CODE", "Kurs nicht verfügbar"),
])
def test_failed_listing_retains_codes_and_shows_only_safe_german_causes(code, reason, sheet_price):
    bundle, provider = _course_status_bundle(
        mapped=True, failure_code=code, sheet_price=sheet_price
    )
    assert bundle.available
    assert provider.quote_calls == 1
    assert code in {w.code for w in bundle.snapshot.positions[0].valuation.warnings}
    for period in ("Heute", "Woche", "Monat", "Jahr"):
        assert bundle.reasons_for("Kursentwicklung", period) == ("quote_unavailable",)
    perfs = bundle.performances_for("Kursentwicklung", "Heute")
    reasons = bundle.reasons_for("Kursentwicklung", "Heute")
    rows = build_table_rows(bundle.valuation, perfs, period_reasons=reasons)
    expected = f"Kursabruf fehlgeschlagen ({reason})"
    details = build_position_details(rows)
    notes = build_status_notes(bundle.valuation, perfs, period_reasons=reasons)
    for text in (rows[0].status, " ".join(details[0]), " ".join(notes)):
        assert expected in text
        assert "Keine Kurszuordnung" not in text
        assert code not in text
        assert "SYNTHETIC PRIVATE DETAIL" not in text
        assert "Keine Kurshistorie bei Sheet-Bewertung" not in text
    assert expected in build_table_rows(
        bundle.valuation, perfs, is_personal_view=True
    )[0].status


@pytest.mark.parametrize(("code", "reason"), [
    ("invalid_price", "Kurs ungültig"),
    ("provider_failure", "Kursanbieter nicht erreichbar"),
    ("SYNTHETIC-UNKNOWN-HISTORY", "Keine geprüften Tageskurse"),
])
def test_rejected_history_retains_safe_cause_in_all_status_surfaces(code, reason):
    bundle, provider = _course_status_bundle(mapped=True, history_code=code)
    assert bundle.available
    assert provider.quote_calls == 1
    assert bundle.snapshot.positions[0].valuation.provenance.source is ValuationSource.PROVIDER
    for period in ("Heute", "Woche", "Monat", "Jahr"):
        perfs = bundle.performances_for("Kursentwicklung", period)
        reasons = bundle.reasons_for("Kursentwicklung", period)
        assert reasons == ("history_unavailable",)
        assert perfs[0].percent is None
        assert code in {warning.code for warning in perfs[0].warnings}
        rows = build_table_rows(bundle.valuation, perfs, period_reasons=reasons)
        details = build_position_details(rows)
        notes = build_status_notes(bundle.valuation, perfs, period_reasons=reasons)
        for text in (rows[0].status, " ".join(details[0]), " ".join(notes)):
            assert f"Kurshistorie nicht verfügbar ({reason})" in text
            assert "Kursabruf fehlgeschlagen" not in text
            assert code not in text
            assert "SYNTHETIC PRIVATE HISTORY" not in text


def test_the_status_term_names_what_a_sound_mapped_position_shows():
    """#427: a current provider price and a complete history leave nothing to report."""
    bars = tuple(
        HistoryPoint(day, Decimal(90), Decimal(0))
        for day in (date(2025, 10, 23), date(2026, 9, 23), date(2026, 10, 16), date(2026, 10, 22))
    )
    bundle, _ = _course_status_bundle(
        mapped=True, market_provider=_FakeMarketProvider(history_bars=bars)
    )
    text = {term.anchor: term.text for term in handbook.terms(handbook.load())}["begriff-status"]

    for period in ("Heute", "Woche", "Monat", "Jahr"):
        (row,) = build_table_rows(
            bundle.valuation,
            bundle.performances_for("Kursentwicklung", period),
            period_reasons=bundle.reasons_for("Kursentwicklung", period),
        )
        assert row.percent is not None
        assert row.status == "OK"
        assert row.quote_mapping == "yfinance · SYNTHETIC.F · FRA"
    assert "„OK“ heißt: nichts zu melden." in text


def test_refresh_failure_retains_previous_atomic_bundle_with_age_or_shows_unavailable():
    payload_ok = _sheet_payload(
        [
            [
                "Synthetik Aktie",
                "SYN-A",
                "Aktie",
                10,
                "FRA:SYNA",
                "EUR",
                100,
                1000,
                800,
                25,
                200,
                "Tech",
                100,
            ],
        ]
    )
    session_fail_first = _ReadOnlySheetSession(
        [_ReadOnlySheetResponse(503, {})]
    )
    adapter_fail_first = _journal_reader(session_fail_first)
    now = T0
    cache_fail_first = QuoteCache(
        provider=_FakeMarketProvider(), clock=lambda: now
    )
    coord_fail_first = PortfolioRefreshCoordinator(
        adapter_fail_first.read, cache_fail_first, clock=lambda: now
    )

    unavailable_bundle = coord_fail_first.load(refresh=False)
    assert not unavailable_bundle.available
    assert DATA_UNAVAILABLE_TEXT in (unavailable_bundle.status_message or "")

    # Now test: initial success at T0, followed by failure at T0 + 15 minutes.
    session_then_fail = _ReadOnlySheetSession(
        [
            _ReadOnlySheetResponse(200, payload_ok),
            _ReadOnlySheetResponse(503, {}),
        ]
    )
    adapter_then_fail = _journal_reader(session_then_fail)
    cache_then_fail = QuoteCache(
        provider=_FakeMarketProvider(), clock=lambda: now
    )
    coord_then_fail = PortfolioRefreshCoordinator(
        adapter_then_fail.read, cache_then_fail, clock=lambda: now
    )

    first_bundle = coord_then_fail.load(refresh=False)
    assert first_bundle.available
    assert not first_bundle.using_cached_stand
    assert first_bundle.valuation.total_eur == Decimal("1000")

    now = T0 + timedelta(minutes=15)
    retained_bundle = coord_then_fail.load(refresh=True)
    assert retained_bundle.available
    assert retained_bundle.using_cached_stand
    assert retained_bundle.snapshot == first_bundle.snapshot
    assert retained_bundle.valuation == first_bundle.valuation
    assert retained_bundle.snapshot.attempted_at == T0
    assert "vor 15 Min." in retained_bundle.age_label(now)
    assert "vor 15 Min." in (retained_bundle.status_message or "")


def test_partial_coverage_and_status_reasons_for_history_identifier_and_cost():
    mapped_inst = Instrument(
        InstrumentType.STOCK,
        instrument_id="SYN-STOCK-1",
        display_ticker="SYN1",
        trading_venue="XETR",
        quote_unit=EUR,
        provider_mapping= VerifiedListing(
            instrument=Instrument(
                InstrumentType.STOCK,
                instrument_id="SYN-STOCK-1",
                display_ticker="SYN1",
                trading_venue="XETR",
                quote_unit=EUR,
            ),
            equity_form=EquityForm.SHARE,
        ).instrument.provider_mapping,
    )
    _ = mapped_inst
    p_stale_hist = Position(
        name="Alt-Kurs Aktie",
        quantity=Decimal("5"),
        instrument=Instrument(InstrumentType.STOCK, display_ticker="ALT"),
        category="Tech",
        source_row=1,
        imported_at=T0,
        cost_basis=CostBasis(Decimal("400"), CostBasisStatus.UNVERIFIED),
        valuation=Valuation(
            Decimal("100"),
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.SHEET, T0),
            EUR,
        ),
    )
    p_missing_price = Position(
        name="Unbewertete Position",
        quantity=Decimal("2"),
        instrument=Instrument(InstrumentType.ETF, display_ticker="UNV"),
        category="Welt",
        source_row=2,
        imported_at=T0,
        valuation=None,
    )
    snapshot = PortfolioSnapshot(
        T0, SnapshotStatus.COMPLETE, (p_stale_hist, p_missing_price)
    )
    valuation = value_portfolio(snapshot, ())
    perfs = (Performance(None), Performance(None))
    reasons = ("stale_quote", "unavailable_value")

    kpis = build_kpis(valuation, perfs)
    assert kpis.is_partial_total
    assert "Teilabdeckung (1 von 2 Positionen)" in kpis.total_status_note
    assert SHEET_UNKNOWN_QUOTE_STATUS in kpis.total_status_note

    course_rows = build_table_rows(
        valuation, perfs, period_reasons=reasons
    )
    assert "Kurs/Historie veraltet" in course_rows[0].status
    assert course_rows[1].status == "Kurs fehlt"

    personal_rows = build_table_rows(
        valuation, perfs, is_personal_view=True
    )
    assert "Einstand ungeprüft (Teilverkauf)" in personal_rows[0].status


def test_ui_renders_unavailable_error_when_failed_snapshot_has_no_prior_state():
    def app_script():
        from datetime import UTC, datetime

        from portfolio_dashboard.models import (
            DataWarning,
            PortfolioSnapshot,
            SnapshotStatus,
        )
        from portfolio_dashboard.treemap import Performance
        from portfolio_dashboard.ui import render_dashboard
        from portfolio_dashboard.valuations import value_portfolio

        failed = PortfolioSnapshot(
            datetime(2026, 10, 23, 12, 0, tzinfo=UTC),
            SnapshotStatus.FAILED,
            warnings=(DataWarning("sheet_unavailable", "Service unavailable"),),
        )
        val = value_portfolio(failed, ())
        render_dashboard(failed, None, val, lambda v, p: (Performance(None),))

    app = AppTest.from_function(app_script, default_timeout=30).run()
    assert not app.exception
    assert len(app.error) == 1
    assert DATA_UNAVAILABLE_TEXT in app.error[0].value
    assert len(app.dataframe) == 0


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (12, "vor 12 Sek."),
        (180, "vor 3 Min."),
        (3600, "vor 1 Std."),
        (5400, "vor 1 Std. 30 Min."),
        (172800, "vor 2 Tag(en)"),
    ],
)
def test_format_snapshot_age_in_german(seconds, expected):
    assert format_snapshot_age(T0, T0 + timedelta(seconds=seconds)) == expected


def test_refresh_button_in_demo_dashboard_runs_cleanly_offline():
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path), default_timeout=30).run()
    assert not app.exception
    assert app.button(key=REFRESH_BUTTON_KEY).disabled is True
    assert any("Demo-Modus" in c.value for c in app.caption)
    _ = render_dashboard
    _ = _sample_calendar


def test_coordinator_passes_the_journal_and_converts_us_listing_with_usdeur(monkeypatch):
    """AC2 (#456): the journal costs no second request; US listings convert via USDEUR=X."""
    seen_pairs: list[VerifiedFxPair] = []

    class _UsdProvider(_ConfigurableFxProvider):
        def __init__(self, _listings, listing_resolver=None):
            super().__init__(
                quote_price=Decimal("6.52"),
                fx_rate=Decimal("0.94"),
                fx_status=ValueStatus.AVAILABLE,
            )

        def fx(self, pair: VerifiedFxPair) -> FxObservation:
            seen_pairs.append(pair)
            return super().fx(pair)

    monkeypatch.setattr(local_source, "YFinanceProvider", _UsdProvider)
    payload = _sheet_payload(
        [["Synthetik Aktie", "", "Aktie", 500, "", "", 6.10, 3050, 2500, "", "", "Tech"]])
    row = payload["valueRanges"][0]["values"][1]
    row[3], row[8:] = "share", ["SYN", "NMS", "USD", 46000]
    session = _ReadOnlySheetSession(
        [_ReadOnlySheetResponse(200, payload), _ReadOnlySheetResponse(503, {})])
    config = AppConfig(
        Mode.LOCAL, SourceConfig(SourceKind.GOOGLE_SHEETS, "synthetic-source"),
        Provider.YFINANCE, CacheTTLs(), LoginConfig())
    coordinator = build_local_coordinator(config, session=session)
    assert coordinator.journal is None and coordinator.listings == ()

    bundle = coordinator.load(refresh=True)
    journal = coordinator.journal
    assert len(session.calls) == 1
    assert [t.quantity for t in journal.tables.transactions] == [500]
    assert [h.quantity for h in journal.ledger.holdings.values()] == [500]
    assert journal.tables.instruments[0].yahoo_venue == "NMS"
    assert len(coordinator.listings) == 1
    assert coordinator.listings[0].instrument.trading_venue == "NMS"
    assert coordinator.listings[0].instrument.quote_unit == USD
    assert len(seen_pairs) == 1
    pair = seen_pairs[0]
    assert (pair.base_unit, pair.quote_unit) == (USD, EUR)
    assert pair.mapping == ProviderMapping("yfinance", "USDEUR=X")
    assert pair.trading_venue == "CCY"
    assert bundle.valuation.positions[0].amount_eur == Decimal("3064.40")
    assert bundle.valuation.total_eur == Decimal("3064.40")

    # A failed read keeps the journal of the holdings still shown.
    assert coordinator.load(refresh=True).using_cached_stand
    assert len(session.calls) == 2 and coordinator.journal is journal


def test_the_depot_neither_requests_nor_needs_the_leverage_tab():
    """AC1 (#364): the depot loads the same whether the tab Derivate exists or not."""
    payload = _sheet_payload(
        [["Synthetik Aktie", "", "Aktie", 10, "", "", 100, 1000, 800, "", "", "Tech"]])
    session = _ReadOnlySheetSession([
        _ReadOnlySheetResponse(200, payload), _ReadOnlySheetResponse(400, {}),
        _ReadOnlySheetResponse(200, payload)])
    config = AppConfig(
        Mode.LOCAL, SourceConfig(SourceKind.GOOGLE_SHEETS, "synthetic-source"),
        Provider.YFINANCE, CacheTTLs(), LoginConfig())
    coordinator = build_local_coordinator(config, session=session)
    assert coordinator.load(refresh=True).valuation.total_eur == 1000
    assert not read_leverage(
        config.source, session, attempted_at=datetime(2026, 10, 23, tzinfo=UTC)).leverage
    bundle = coordinator.load(refresh=True)
    assert bundle.valuation.total_eur == 1000 and not bundle.using_cached_stand
    assert ["Derivate" in call["url"] for call in session.calls] == [False, True, False]


class _ConfigurableFxProvider(_FakeMarketProvider):
    """Market-data provider returning a configurable FX observation for refresh tests."""

    def __init__(
        self,
        *,
        quote_price: Decimal,
        fx_rate: Decimal | None = None,
        fx_status: ValueStatus = ValueStatus.AVAILABLE,
    ) -> None:
        super().__init__(quote_price=quote_price)
        self.fx_rate = fx_rate
        self.fx_status = fx_status

    def fx(self, pair: VerifiedFxPair) -> FxObservation:
        prov = Provenance(
            ValuationSource.PROVIDER,
            self.observed_at,
            observed_at=self.observed_at,
            provider="yfinance",
        )
        return FxObservation(pair, self.fx_rate, self.fx_status, prov)


def _usd_refresh_bundle(
    *,
    sheet_price: Decimal | None,
    fx_pairs: dict[str, VerifiedFxPair],
    fx_rate: Decimal | None = None,
    fx_status: ValueStatus = ValueStatus.AVAILABLE,
    quote_price: Decimal = Decimal("6.52"),
):
    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-US-001",
            trading_venue="NMS",
            quote_unit=USD,
            provider_mapping=ProviderMapping("yfinance", "SYNUS"),
        ),
        EquityForm.SHARE,
    )
    sheet_val = (
        Valuation(
            sheet_price,
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.SHEET, T0),
            EUR,
        )
        if sheet_price is not None
        else None
    )
    snapshot = PortfolioSnapshot(
        T0,
        SnapshotStatus.COMPLETE,
        (
            Position(
                "Synthetic US Stock",
                Decimal("500"),
                listing.instrument,
                None,
                1,
                T0,
                valuation=sheet_val,
            ),
        ),
    )
    provider = _ConfigurableFxProvider(
        quote_price=quote_price, fx_rate=fx_rate, fx_status=fx_status
    )
    coordinator = PortfolioRefreshCoordinator(
        lambda _at: snapshot,
        QuoteCache(provider, clock=lambda: T0),
        listings=(listing,),
        fx_pairs=fx_pairs,
        clock=lambda: T0,
    )
    return coordinator.load(refresh=True)


@pytest.mark.parametrize(
    "case",
    ["no_pair", "unavailable_fx", "reversed_pair"],
)
def test_usd_position_keeps_eur_sheet_value_when_fx_rate_missing(case):
    """AC1 (#455): without a usable USD->EUR rate, keep the EUR Sheet value with warnings."""
    usd_to_eur = VerifiedFxPair(USD, EUR, ProviderMapping("yfinance", "USDEUR=X"), "CCY")
    eur_to_usd = VerifiedFxPair(EUR, USD, ProviderMapping("yfinance", "EURUSD=X"), "CCY")
    if case == "no_pair":
        fx_pairs, fx_rate, fx_status = {}, None, ValueStatus.MISSING
    elif case == "unavailable_fx":
        fx_pairs, fx_rate, fx_status = {"USD": usd_to_eur}, None, ValueStatus.MISSING
    else:
        fx_pairs, fx_rate, fx_status = {"USD": eur_to_usd}, Decimal("1.06"), ValueStatus.AVAILABLE

    bundle = _usd_refresh_bundle(
        sheet_price=Decimal("6.10"),
        fx_pairs=fx_pairs,
        fx_rate=fx_rate,
        fx_status=fx_status,
    )
    pv = bundle.valuation.positions[0]
    assert pv.amount_eur == Decimal("3050.00")
    assert bundle.valuation.total_eur == Decimal("3050.00")
    assert pv.status is EurValuationStatus.AVAILABLE
    assert pv.position.valuation.provenance.source is ValuationSource.SHEET
    codes = {w.code for w in pv.position.valuation.warnings}
    assert {"price_source_fallback", "sheet_value_quote_time_unknown", "missing_fx_rate"} <= codes
    for period in ("Heute", "Woche", "Monat", "Jahr"):
        assert bundle.reasons_for("Kursentwicklung", period) == ("sheet_fallback",)

    perfs = bundle.performances_for("Kursentwicklung", "Heute")
    reasons = bundle.reasons_for("Kursentwicklung", "Heute")
    rows = build_table_rows(bundle.valuation, perfs, period_reasons=reasons)
    notes = build_status_notes(bundle.valuation, perfs, period_reasons=reasons)
    for text in (rows[0].status, " ".join(notes)):
        assert "Wechselkurs fehlt" in text
        assert "Kursabruf fehlgeschlagen" not in text
        assert "missing_fx_rate" not in text


def test_usd_position_without_fx_rate_and_sheet_price_stays_missing_fx():
    """AC2 (#455): without a rate or usable EUR Sheet value, amount_eur stays None."""
    bundle = _usd_refresh_bundle(sheet_price=None, fx_pairs={})
    pv = bundle.valuation.positions[0]
    assert pv.amount_eur is None
    assert pv.status is EurValuationStatus.MISSING_FX
    assert bundle.valuation.total_eur is None


def test_usd_position_with_valid_fx_rate_converts_normally():
    """AC4 (#455): with an explicit USD->EUR rate of 0.94, valuation is unchanged."""
    usd_to_eur = VerifiedFxPair(USD, EUR, ProviderMapping("yfinance", "USDEUR=X"), "CCY")
    bundle = _usd_refresh_bundle(
        sheet_price=Decimal("6.10"),
        fx_pairs={"USD": usd_to_eur},
        fx_rate=Decimal("0.94"),
        fx_status=ValueStatus.AVAILABLE,
    )
    pv = bundle.valuation.positions[0]
    assert pv.amount_eur == Decimal("3064.40")
    assert pv.status is EurValuationStatus.AVAILABLE
    assert pv.fx_rate is not None and pv.fx_rate.rate == Decimal("0.94")
    assert pv.position.valuation.provenance.source is ValuationSource.PROVIDER


def test_usd_listing_price_periods_use_us_calendar_and_trading_currency():
    """AC3 (#456): USD periods use America/New_York sessions and stay in USD."""
    eval_at = datetime(2026, 12, 29, 22, 0, tzinfo=UTC)  # 17:00 EST after US close
    calendars = venue_calendars(eval_at.date())
    us_sessions = sorted(d for d in calendars["NMS"].sessions if date(2025, 12, 29) <= d <= date(2026, 12, 29))
    history_bars = tuple(
        HistoryPoint(
            day,
            Decimal("0.89") if day == date(2025, 12, 29) else Decimal("6.52"),
            Decimal(0),
        )
        for day in us_sessions
    )

    class _UsHistoryProvider(_ConfigurableFxProvider):
        def history(self, instrument, start, end, *, minimum_points=2):
            prov = Provenance(
                ValuationSource.PROVIDER, eval_at, observed_at=None, provider="yfinance"
            )
            return PriceHistory(
                ValueStatus.AVAILABLE,
                prov,
                points=history_bars,
                unit=instrument.quote_unit,
                exchange_timezone="America/New_York",
                adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            )

    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-US-002",
            trading_venue="NMS",
            quote_unit=USD,
            provider_mapping=ProviderMapping("yfinance", "SYNUS"),
        ),
        EquityForm.SHARE,
    )
    snapshot = PortfolioSnapshot(
        eval_at,
        SnapshotStatus.COMPLETE,
        (Position("Synthetic US Stock", Decimal("500"), listing.instrument, None, 1, eval_at),),
    )
    usd_to_eur = VerifiedFxPair(USD, EUR, ProviderMapping("yfinance", "USDEUR=X"), "CCY")
    provider = _UsHistoryProvider(
        quote_price=Decimal("6.52"),
        fx_rate=Decimal("0.94"),
        fx_status=ValueStatus.AVAILABLE,
    )
    provider.observed_at = eval_at
    coordinator = PortfolioRefreshCoordinator(
        lambda _at: snapshot,
        QuoteCache(provider, clock=lambda: eval_at),
        listings=(listing,),
        fx_pairs={"USD": usd_to_eur},
        calendars=calendars,
        clock=lambda: eval_at,
    )
    bundle = coordinator.load(refresh=True)
    assert bundle.valuation.positions[0].amount_eur == Decimal("3064.40")
    year_perf = bundle.performances_for("Kursentwicklung", "Jahr")[0]
    assert year_perf.percent is not None
    assert year_perf.percent.quantize(Decimal("0.01")) == Decimal("632.58")
    assert bundle.reasons_for("Kursentwicklung", "Jahr") == (None,)


def test_running_quote_newer_than_run_start_is_accepted():
    """AC1 (#527): Depot compares the quote with its retrieval time, not the run start."""
    run_start = datetime(2026, 10, 28, 15, 0, tzinfo=UTC)  # 11:00:00 EDT
    observed = run_start + timedelta(seconds=40)
    retrieved = run_start + timedelta(seconds=41)
    calendars = venue_calendars(run_start.date())
    us_sessions = sorted(d for d in calendars["NMS"].sessions if date(2025, 10, 28) <= d <= date(2026, 10, 28))
    history_bars = tuple(HistoryPoint(day, Decimal("100"), Decimal(0)) for day in us_sessions)

    class _AdvancingProvider(_ConfigurableFxProvider):
        def history(self, instrument, start, end, *, minimum_points=2):
            prov = Provenance(ValuationSource.PROVIDER, retrieved, observed_at=None, provider="yfinance")
            return PriceHistory(
                ValueStatus.AVAILABLE, prov, points=history_bars, unit=instrument.quote_unit,
                exchange_timezone="America/New_York",
                adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            )

        def latest_quote(self, instrument):
            self.quote_calls += 1
            prov = Provenance(ValuationSource.PROVIDER, retrieved, observed_at=observed, provider="yfinance")
            return PriceObservation(
                Valuation(self.quote_price, ValueStatus.AVAILABLE, prov, instrument.quote_unit),
                AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            )

    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-US-527",
            trading_venue="NMS",
            quote_unit=USD,
            provider_mapping=ProviderMapping("yfinance", "SYN527"),
        ),
        EquityForm.SHARE,
    )
    snapshot = PortfolioSnapshot(
        run_start,
        SnapshotStatus.COMPLETE,
        (Position("Synthetic US Stock", Decimal("10"), listing.instrument, None, 1, run_start),),
    )
    usd_to_eur = VerifiedFxPair(USD, EUR, ProviderMapping("yfinance", "USDEUR=X"), "CCY")
    provider = _AdvancingProvider(quote_price=Decimal("110"), fx_rate=Decimal("0.94"))
    provider.observed_at = retrieved
    ticks = iter((run_start, retrieved))
    coordinator = PortfolioRefreshCoordinator(
        lambda _at: snapshot,
        QuoteCache(provider, clock=lambda: retrieved),
        listings=(listing,),
        fx_pairs={"USD": usd_to_eur},
        calendars=calendars,
        clock=lambda: next(ticks, retrieved),
    )
    bundle = coordinator.load(refresh=True)
    today = bundle.performances_for("Kursentwicklung", "Heute")[0]
    assert today.percent == Decimal(10)
    for label in ("Heute", "Woche", "Monat", "Jahr"):
        assert bundle.reasons_for("Kursentwicklung", label) == (None,)


def test_depot_technicals_use_last_completed_close_when_quote_is_stale():
    """#532 AC5: Depot trend and RSI use the last completed close (110) when Heute is stale."""
    from zoneinfo import ZoneInfo

    from portfolio_dashboard.refresh import _listing_period_results
    from portfolio_dashboard.technicals import technical_signals

    ny = ZoneInfo("America/New_York")
    run_start = datetime(2026, 10, 23, 9, 40, tzinfo=ny)
    stale_time = datetime(2026, 10, 22, 17, 20, tzinfo=ny)
    oct_15, oct_22 = date(2026, 10, 15), date(2026, 10, 22)
    calendars = venue_calendars(run_start.date())
    sessions = sorted(d for d in calendars["NMS"].sessions if date(2025, 10, 1) <= d <= oct_22)
    prices = {day: Decimal("100") for day in sessions}
    prices[oct_15] = Decimal("100")
    prices[oct_22] = Decimal("110")
    bars = tuple(HistoryPoint(day, prices[day], Decimal(0)) for day in sessions)

    class _StaleProvider(_ConfigurableFxProvider):
        def history(self, instrument, start, end, *, minimum_points=2):
            prov = Provenance(ValuationSource.PROVIDER, run_start, observed_at=None, provider="yfinance")
            return PriceHistory(
                ValueStatus.AVAILABLE, prov, points=bars, unit=instrument.quote_unit,
                exchange_timezone="America/New_York",
                adjustment_basis=AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
            )

    listing = VerifiedListing(
        Instrument(
            InstrumentType.STOCK,
            instrument_id="SYN-US-532",
            trading_venue="NMS",
            quote_unit=USD,
            provider_mapping=ProviderMapping("yfinance", "SYN532"),
        ),
        EquityForm.SHARE,
    )
    quote_obs = PriceObservation(
        Valuation(
            Decimal("110"),
            ValueStatus.AVAILABLE,
            Provenance(ValuationSource.PROVIDER, run_start, observed_at=stale_time, provider="yfinance"),
            USD,
        ),
        AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE,
    )
    perfs, reasons, signals = _listing_period_results(
        listing, quote_obs, calendars,
        QuoteCache(_StaleProvider(quote_price=Decimal("110"), fx_rate=Decimal("0.94")), clock=lambda: run_start),
        run_start, refresh=True,
    )
    expected = technical_signals(tuple(prices[day] for day in sessions), "USD")
    assert perfs["Heute"].percent is None and reasons["Heute"] == "stale_quote"
    assert perfs["Woche"].percent == Decimal(10) and reasons["Woche"] is None
    assert signals.current_price == Decimal("110")
    assert signals.trend == expected.trend
    assert signals.rsi == expected.rsi and signals.rsi is not None
