"""Synthetic starter data, independent of UI libraries and external services."""

from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal

from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    Provenance,
    QuoteUnit,
    SnapshotStatus,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.sheet_parser import NumberLocale
from portfolio_dashboard.technicals import (
    BottomCandidateResult,
    ConfirmedLow,
    CrossSignal,
    High52wResult,
    MomentumResult,
    Sma200Result,
    Sma200Status,
    SupportCandidate,
    SupportMethod,
    SupportZone,
    TechnicalSignals,
    Trend,
)
from portfolio_dashboard.treemap import Performance, personal_performances
from portfolio_dashboard.valuations import PortfolioValuation, value_portfolio
from portfolio_dashboard.watchlist_quotes import (
    WatchlistBundle,
    WatchlistEntry,
    demo_entry,
    sheet_entry,
)
from portfolio_dashboard.watchlist_sheet import (
    BASIC_HEADERS,
    OPTIONAL_HEADERS,
    WatchlistSnapshot,
    parse_watchlist_rows,
)

# A fixed fixture timestamp is never presented as the current clock or live data.
DEMO_TIMESTAMP = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)

# Names, holdings and prices are invented, prefilled demo values: fixed EUR
# prices as a Sheet fallback (no provider, no live quote). Cost bases stay
# unknown, so the personal view shows "n. v.".
_DEMO_POSITIONS = (
    ("Demo-Aktie A", "DEMO-A", InstrumentType.STOCK, "10", "120", 1200.0),
    ("Demo-Fonds B", "DEMO-B", InstrumentType.ETF, "4", "200", 800.0),
)

# Fixed invented course percentages per period, in position order.
_DEMO_COURSE = {
    "Heute": ("1.25", "-0.80"),
    "Woche": ("-2.40", "0.60"),
    "Monat": ("4.10", "-3.30"),
    "Jahr": ("12.50", "7.25"),
}
_DEMO_REFERENCE = {
    "Heute": date(2026, 10, 22),
    "Woche": date(2026, 10, 16),
    "Monat": date(2026, 9, 23),
    "Jahr": date(2025, 10, 23),
}


def demo_snapshot() -> PortfolioSnapshot:
    """Return an offline model fixture with fixed prices and unknown cost basis."""
    return PortfolioSnapshot(
        attempted_at=DEMO_TIMESTAMP,
        status=SnapshotStatus.COMPLETE,
        positions=tuple(
            Position(
                name=name,
                quantity=Decimal(quantity),
                instrument=Instrument(kind, display_ticker=ticker),
                category="Demo",
                source_row=index,
                imported_at=DEMO_TIMESTAMP,
                valuation=Valuation(
                    Decimal(price),
                    ValueStatus.AVAILABLE,
                    Provenance(ValuationSource.SHEET, DEMO_TIMESTAMP),
                    QuoteUnit("EUR", Decimal("1")),
                ),
            )
            for index, (name, ticker, kind, quantity, price, _) in enumerate(
                _DEMO_POSITIONS, start=1
            )
        ),
    )


def demo_rows() -> list[dict[str, str | float]]:
    """Return fresh synthetic rows; never read configuration or contact providers."""
    return [
        {"Instrument": name, "Wert (EUR)": value}
        for name, _, _, _, _, value in _DEMO_POSITIONS
    ]


def demo_valuation(snapshot: PortfolioSnapshot) -> PortfolioValuation:
    """Value a synthetic snapshot offline (EUR only, no listings or FX)."""
    return value_portfolio(snapshot, ())


def demo_course_performances(period: str) -> tuple[Performance, ...]:
    """Fixed invented course percentages, one per valuation group."""
    return tuple(
        Performance(Decimal(percent), _DEMO_REFERENCE[period])
        for percent in _DEMO_COURSE[period]
    )


def _zone(*candidates: tuple[str, SupportMethod, str]) -> SupportZone:
    items = tuple(SupportCandidate(Decimal(p), m, label) for p, m, label in candidates)
    return SupportZone(sum((c.price for c in items), Decimal(0)) / len(items), items)


def demo_technical_signals() -> tuple[TechnicalSignals, ...]:
    """Fixed invented technical values, one per valuation group (no calculation)."""
    rising = (
        _zone(
            ("114.20", SupportMethod.SWING_LOW, "Swing-Tief (2 Berührungen)"),
            ("113.60", SupportMethod.MOVING_AVERAGE, "SMA50"),
        ),
        _zone(("104.80", SupportMethod.MOVING_AVERAGE, "SMA200")),
    )
    basing = (
        _zone(
            ("191.00", SupportMethod.YEAR_LOW, "52-Wochen-Tief"),
            ("189.90", SupportMethod.SWING_LOW, "Swing-Tief (3 Berührungen)"),
        ),
    )
    return (
        TechnicalSignals(
            current_price=Decimal("120"), currency="EUR", trend=Trend.UP,
            sma20=Decimal("117.40"), sma50=Decimal("113.60"), sma200=Decimal("104.80"),
            year_low=Decimal("92.10"), year_high=Decimal("124.00"),
            zones=rising, next_support=rising[0], rsi=Decimal("61.35"),
            high_distance_percent=Decimal("-3.23"), cross=None,
            daily_sma200=Sma200Result(Sma200Status.ABOVE),
            momentum_12_1=MomentumResult(
                Decimal("11.40"),
                as_of_date=date(2026, 10, 22),
                start_date=date(2025, 10, 22),
                end_date=date(2026, 9, 22),
                start_target=date(2025, 10, 22),
                end_target=date(2026, 9, 22),
                currency="EUR",
            ),
            high_52w=High52wResult(
                Decimal("-3.23"),
                as_of_date=date(2026, 10, 22),
                window_start=date(2025, 10, 23),
                high_price=Decimal("124.00"),
                high_date=date(2026, 9, 14),
                current_close=Decimal("120.00"),
                currency="EUR",
                actual_start_date=date(2025, 10, 23),
            ),
            bottom_candidate=BottomCandidateResult(
                available=True,
                is_candidate=False,
                drawdown_met=False,
                above_sma50_met=True,
                higher_low_met=True,
                drawdown_percent=Decimal("-3.23"),
                as_of_date=date(2026, 10, 22),
                window_start=date(2025, 10, 23),
                high_price=Decimal("124.00"),
                high_date=date(2026, 9, 14),
                current_close=Decimal("120.00"),
                sma50=Decimal("113.60"),
                previous_low=ConfirmedLow(date(2026, 6, 3), Decimal("104.20")),
                latest_low=ConfirmedLow(date(2026, 9, 25), Decimal("112.80")),
                currency="EUR",
                actual_start_date=date(2025, 10, 23),
            ),
        ),
        TechnicalSignals(
            current_price=Decimal("200"), currency="EUR", trend=Trend.BOTTOMING,
            sma20=Decimal("196.10"), sma50=Decimal("197.40"), sma200=Decimal("221.70"),
            year_low=Decimal("191.00"), year_high=Decimal("252.00"),
            zones=basing, next_support=basing[0], rsi=Decimal("27.80"),
            high_distance_percent=Decimal("-20.63"), cross=CrossSignal.DEATH,
            daily_sma200=Sma200Result(Sma200Status.BELOW),
            momentum_12_1=MomentumResult(
                Decimal("-4.25"),
                as_of_date=date(2026, 10, 22),
                start_date=date(2025, 10, 22),
                end_date=date(2026, 9, 22),
                start_target=date(2025, 10, 22),
                end_target=date(2026, 9, 22),
                currency="EUR",
            ),
            high_52w=High52wResult(
                Decimal("-20.63"),
                as_of_date=date(2026, 10, 22),
                window_start=date(2025, 10, 23),
                high_price=Decimal("252.00"),
                high_date=date(2026, 1, 15),
                current_close=Decimal("200.00"),
                currency="EUR",
                actual_start_date=date(2025, 10, 23),
            ),
            bottom_candidate=BottomCandidateResult(
                available=True,
                is_candidate=True,
                drawdown_met=True,
                above_sma50_met=True,
                higher_low_met=True,
                drawdown_percent=Decimal("-20.63"),
                as_of_date=date(2026, 10, 22),
                window_start=date(2025, 10, 23),
                high_price=Decimal("252.00"),
                high_date=date(2026, 1, 15),
                current_close=Decimal("200.00"),
                sma50=Decimal("197.40"),
                previous_low=ConfirmedLow(date(2026, 7, 20), Decimal("191.00")),
                latest_low=ConfirmedLow(date(2026, 10, 8), Decimal("194.80")),
                currency="EUR",
                actual_start_date=date(2025, 10, 23),
            ),
        ),
    )


def demo_personal_performances(
    valuation: PortfolioValuation,
) -> tuple[Performance, ...]:
    return personal_performances(portfolio_returns(valuation))


# Invented Watchlist rows in the sheet layout (A-D plus the optional columns):
# German and US mappings, a Sheet-only value and a row without any value.
_DEMO_WATCHLIST_ROWS = (
    ("Demo-Aktie DE", "45,20", "1,10", "0,50", "DEMO-DE", "Aktie", "DEMOA.DE", "GER", "EUR", "Demo", "XXDEMO000060"),
    ("Demo-ETF DE", "80,00", "-0,40", "-0,32", "DEMO-ETF", "ETF", "DEMOB.F", "FRA", "EUR", "Demo", "XXDEMO000078"),
    ("Demo-Aktie US", "90,00", "2,15", "1,90", "DEMO-US", "Aktie", "DEMOC", "NMS", "USD", "Demo", "XXDEMO000086"),
    ("Demo-Aktie NYSE", "30,50", "-1,75", "-0,54", "DEMO-NY", "Aktie", "DEMOD", "NYQ", "USD", "Demo", "XXDEMO000094"),
    ("Demo-Krypto", "1500,00", "-2,30", "-35,00", None, None, None, None, None, None, None),
    ("Demo-ohne Kurs", None, None, None, None, None, None, None, None, None, None),
)
# Fixed invented course percentages per mapped row: Heute, Woche, Monat, Jahr.
_DEMO_WATCHLIST_COURSE = {
    "Demo-Aktie DE": ("1.10", "-1.20", "3.40", "9.80"),
    "Demo-ETF DE": ("-0.40", "0.70", "-2.10", "5.60"),
    "Demo-Aktie US": ("2.15", "4.05", "-6.30", "18.90"),
    "Demo-Aktie NYSE": ("-1.75", "-0.55", "1.20", "-4.40"),
}
_DEMO_WATCHLIST_PRICES = {
    "Demo-Aktie DE": ("45.20", "EUR"),
    "Demo-ETF DE": ("80.00", "EUR"),
    "Demo-Aktie US": ("98.40", "USD"),
    "Demo-Aktie NYSE": ("33.10", "USD"),
}
_DEMO_WATCHLIST_SMA200 = {
    "Demo-Aktie DE": Sma200Result(Sma200Status.ABOVE),
    "Demo-ETF DE": Sma200Result(Sma200Status.AT),
    "Demo-Aktie US": Sma200Result(Sma200Status.BELOW),
    "Demo-Aktie NYSE": Sma200Result(reason="insufficient_history"),
}
_DEMO_WATCHLIST_MOMENTUM = {
    "Demo-Aktie DE": MomentumResult(
        Decimal("8.50"),
        as_of_date=date(2026, 10, 22),
        start_date=date(2025, 10, 22),
        end_date=date(2026, 9, 22),
        start_target=date(2025, 10, 22),
        end_target=date(2026, 9, 22),
        currency="EUR",
    ),
    "Demo-ETF DE": MomentumResult(
        Decimal("0.00"),
        as_of_date=date(2026, 10, 22),
        start_date=date(2025, 10, 22),
        end_date=date(2026, 9, 22),
        start_target=date(2025, 10, 22),
        end_target=date(2026, 9, 22),
        currency="EUR",
    ),
    "Demo-Aktie US": MomentumResult(
        Decimal("24.60"),
        as_of_date=date(2026, 10, 22),
        start_date=date(2025, 10, 22),
        end_date=date(2026, 9, 22),
        start_target=date(2025, 10, 22),
        end_target=date(2026, 9, 22),
        currency="USD",
    ),
    "Demo-Aktie NYSE": MomentumResult(
        Decimal("-6.15"),
        as_of_date=date(2026, 10, 22),
        start_date=date(2025, 10, 22),
        end_date=date(2026, 9, 22),
        start_target=date(2025, 10, 22),
        end_target=date(2026, 9, 22),
        currency="USD",
    ),
}
_DEMO_WATCHLIST_HIGH_52W = {
    "Demo-Aktie DE": High52wResult(
        Decimal("0.00"),
        as_of_date=date(2026, 10, 22),
        window_start=date(2025, 10, 23),
        high_price=Decimal("45.20"),
        high_date=date(2026, 10, 22),
        current_close=Decimal("45.20"),
        currency="EUR",
        actual_start_date=date(2025, 10, 23),
    ),
    "Demo-ETF DE": High52wResult(
        Decimal("-4.00"),
        as_of_date=date(2026, 10, 22),
        window_start=date(2025, 10, 23),
        high_price=Decimal("83.33"),
        high_date=date(2026, 5, 12),
        current_close=Decimal("80.00"),
        currency="EUR",
        actual_start_date=date(2025, 10, 23),
    ),
    "Demo-Aktie US": High52wResult(
        Decimal("-12.50"),
        as_of_date=date(2026, 10, 22),
        window_start=date(2025, 10, 23),
        high_price=Decimal("112.46"),
        high_date=date(2026, 7, 8),
        current_close=Decimal("98.40"),
        currency="USD",
        actual_start_date=date(2025, 10, 23),
    ),
    "Demo-Aktie NYSE": High52wResult(
        reason="insufficient_history",
        as_of_date=date(2026, 10, 22),
        window_start=date(2025, 10, 23),
        current_close=Decimal("33.10"),
        currency="USD",
        actual_start_date=date(2026, 3, 2),
    ),
}


def demo_watchlist_snapshot() -> WatchlistSnapshot:
    """Return the invented Watchlist rows parsed by the real Sheet parser."""
    return parse_watchlist_rows(
        (*BASIC_HEADERS, *OPTIONAL_HEADERS),
        _DEMO_WATCHLIST_ROWS,
        imported_at=DEMO_TIMESTAMP,
        number_locale=NumberLocale.GERMAN,
    ).snapshot


def demo_watchlist_entries() -> tuple[WatchlistEntry, ...]:
    """Mapped demo rows show invented values (origin demo); the others the Sheet value."""
    entries = []
    for item in demo_watchlist_snapshot().items:
        if item.name in _DEMO_WATCHLIST_COURSE:
            price, currency = _DEMO_WATCHLIST_PRICES[item.name]
            entry = demo_entry(
                item,
                (Decimal(p) for p in _DEMO_WATCHLIST_COURSE[item.name]),
                Decimal(price),
                QuoteUnit(currency, Decimal("1")),
                date(2026, 10, 22),
                DEMO_TIMESTAMP,
            )
            entries.append(
                replace(
                    entry,
                    daily_sma200=_DEMO_WATCHLIST_SMA200[item.name],
                    momentum_12_1=_DEMO_WATCHLIST_MOMENTUM[item.name],
                    high_52w=_DEMO_WATCHLIST_HIGH_52W[item.name],
                )
            )
        else:
            entries.append(sheet_entry(item))
    return tuple(entries)


def demo_watchlist_bundle() -> WatchlistBundle:
    """Offline Watchlist bundle; no Sheet, provider or clock access."""
    return WatchlistBundle(
        True, demo_watchlist_snapshot(), demo_watchlist_entries(), DEMO_TIMESTAMP
    )


class DemoWatchlist:
    """Static loader with the demo bundle; same ``load`` interface as the coordinator."""

    def load(self, *, refresh: bool = False) -> WatchlistBundle:
        return demo_watchlist_bundle()
