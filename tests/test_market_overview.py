"""Start-page market data with synthetic Yahoo boundaries; all IP sockets stay blocked."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from test_watchlist_refresh import CLOSED, RUNNING, FakeYahoo, close_of

from portfolio_dashboard import market_overview
from portfolio_dashboard.market_data import (
    AdjustmentBasis,
    PriceObservation,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.market_overview import (
    ASSETS,
    CLOCK,
    DAILY_BAR_INDICES,
    EUROPE_SECTORS,
    GROUPS,
    US_SECTORS,
    WORLD_INDICES,
    MarketQuote,
    breadth,
    load_quotes,
    market_calendars,
    market_clock,
)
from portfolio_dashboard.price_periods import session_calendar
from portfolio_dashboard.watchlist_quotes import PERIODS

CALENDARS = market_calendars(date(2026, 10, 28))
ALL = (*WORLD_INDICES, *US_SECTORS, *EUROPE_SECTORS, *ASSETS)
TOKYO_BREAK = datetime(2026, 10, 28, 3, 0, tzinfo=UTC)  # 12:00 JST


def fake(now, symbols=ALL, **overrides):
    yahoo = FakeYahoo(CALENDARS, lambda: now)
    for item in symbols:
        spec = {"exchangeTimezoneName": item.timezone, "frame_exchange": item.calendar or "GER"}
        yahoo.add(item.symbol, item.exchange, item.currency, **(spec | overrides.get(item.symbol, {})))
    return yahoo


def by_symbol(quotes):
    return {quote.item.symbol: quote for quote in quotes}


def test_symbol_lists_are_unique_and_every_calendar_exists():
    assert len(WORLD_INDICES) == 15 and len(US_SECTORS) == 11 and len(EUROPE_SECTORS) == 19
    assert len({item.symbol for item in ALL}) == len(ALL)
    assert {item.calendar for item in ALL} - {None} <= set(CALENDARS)
    assert {key for _, key, _ in CLOCK} <= set(CALENDARS)
    assert set(GROUPS) == {"Weltindizes", "Branchen USA", "Branchen Europa"}
    assert all(item.calendar is None for item in ASSETS)


def test_london_calendar_has_its_hours_and_holidays():
    london = CALENDARS["LSE"]
    assert (london.open_time, london.close_time) == (time(8), time(16, 30))
    assert date(2026, 10, 28) in london.sessions
    assert date(2026, 4, 3) not in london.sessions  # Good Friday
    assert date(2026, 12, 28) not in london.sessions  # Boxing Day, substitute Monday


def test_closed_markets_get_all_periods_from_the_last_closes():
    quotes = by_symbol(load_quotes(WORLD_INDICES, CLOSED, ticker_factory=fake(CLOSED).factory,
                                   calendars=CALENDARS))
    assert all(quote.percent(period) is not None for quote in quotes.values() for period in PERIODS)
    dax = quotes["^GDAXI"]
    today, previous = close_of(date(2026, 10, 28)), close_of(date(2026, 10, 27))
    assert dax.percent("Heute") == (Decimal(str(today)) - Decimal(str(previous))) / Decimal(str(previous)) * 100
    assert dax.market_open is False and dax.current_date == date(2026, 10, 28)
    # Each period names the close it compares with, so a curve can start exactly there.
    for period in PERIODS:
        reference = dict(dax.closes)[dax.start(period)]
        assert dax.percent(period) == (dax.price - reference) / reference * 100
    assert dax.closes[0][0] == dax.start("Jahr") <= date(2025, 10, 28)


def test_running_session_uses_the_live_quote_only_where_trading():
    yahoo = fake(RUNNING, WORLD_INDICES)
    quotes = by_symbol(load_quotes(WORLD_INDICES, RUNNING, ticker_factory=yahoo.factory,
                                   calendars=CALENDARS))
    assert quotes["^GSPC"].market_open is True and quotes["^GSPC"].price == Decimal("111.11")
    assert quotes["^N225"].market_open is False  # 00:00 JST, the next day
    assert yahoo.quote_calls("^GSPC") and not yahoo.quote_calls("^N225")


class FixedStampTicker:
    """Wrap a fake ticker with an explicit quote observation timestamp."""

    def __init__(self, inner, stamp):
        self.inner, self.stamp = inner, stamp

    def history(self, **kwargs):
        return self.inner.history(**kwargs)

    def get_history_metadata(self):
        return {**self.inner.get_history_metadata(), "regularMarketTime": pd.Timestamp(self.stamp)}


def test_quote_newer_than_run_start_uses_provider_clock():
    now = RUNNING  # 11:00:00 EDT
    observed = now + timedelta(seconds=40)
    retrieved = now + timedelta(seconds=45)
    yahoo = fake(now, WORLD_INDICES[7:8])
    (quote,) = load_quotes(
        WORLD_INDICES[7:8],
        now,
        ticker_factory=lambda symbol: FixedStampTicker(yahoo.factory(symbol), observed),
        calendars=CALENDARS,
        clock=lambda: retrieved,
    )
    assert quote.price == Decimal("111.11") and quote.market_open is True
    assert all(quote.percent(period) is not None for period in PERIODS)
    assert "missing_quote" not in quote.reasons.values()
    assert "stale_quote" not in quote.reasons.values()


def test_run_start_decides_running_session_after_clock_passes_close():
    now = datetime(2026, 10, 28, 16, 29, 50, tzinfo=UTC)  # 17:29:50 CET, close is 17:30
    observed = datetime(2026, 10, 28, 16, 29, 55, tzinfo=UTC)
    retrieved = datetime(2026, 10, 28, 16, 30, 5, tzinfo=UTC)  # 17:30:05 CET
    yahoo = fake(now, WORLD_INDICES[:1])
    (quote,) = load_quotes(
        WORLD_INDICES[:1],
        now,
        ticker_factory=lambda symbol: FixedStampTicker(yahoo.factory(symbol), observed),
        calendars=CALENDARS,
        clock=lambda: retrieved,
    )
    assert quote.market_open is True and quote.price == Decimal("111.11")
    assert all(quote.percent(period) is not None for period in PERIODS)
    assert yahoo.quote_calls("^GDAXI")


def test_tokyo_midday_break_keeps_the_morning_quote():
    quote = load_quotes(WORLD_INDICES[11:12], TOKYO_BREAK, ticker_factory=fake(TOKYO_BREAK).factory,
                        calendars=CALENDARS)[0]
    assert quote.item.name == "Nikkei 225"
    assert quote.market_open is False and quote.price == Decimal("111.11")
    assert quote.current_date == date(2026, 10, 28)


@pytest.mark.parametrize("override", [{"exchangeName": "OTHER"}, {"currency": "EUR"},
                                      {"exchangeTimezoneName": "Europe/Berlin"}])
def test_mismatching_metadata_turns_only_that_symbol_into_na(override):
    yahoo = fake(CLOSED, WORLD_INDICES, **{"^HSI": override})
    quotes = by_symbol(load_quotes(WORLD_INDICES, CLOSED, ticker_factory=yahoo.factory,
                                   calendars=CALENDARS))
    assert all(value is None for value in quotes["^HSI"].percents.values())
    assert quotes["^HSI"].price is None and not quotes["^HSI"].closes
    assert quotes["^GDAXI"].percent("Heute") is not None


def test_missing_calendar_never_invents_sessions():
    calendars = {key: value for key, value in CALENDARS.items() if key != "LSE"}
    yahoo = fake(CLOSED, WORLD_INDICES[4:5])
    (quote,) = load_quotes(WORLD_INDICES[4:5], CLOSED, ticker_factory=yahoo.factory, calendars=calendars)
    assert quote.item.name == "FTSE 100" and quote.price is None and not yahoo.calls


class FixedBarsTicker:
    """Serve synthetic daily bars with explicit closes for specific dates."""

    def __init__(self, inner, overrides):
        self.inner, self.overrides = inner, overrides

    def history(self, **kwargs):
        frame = self.inner.history(**kwargs).copy()
        for index in frame.index:
            override = self.overrides.get(index.date())
            if override is not None:
                frame.loc[index, "Close"] = override
        return frame

    def get_history_metadata(self):
        return self.inner.get_history_metadata()


def _asset_observation(item, price: str, observed: datetime) -> PriceObservation:
    """Build a synthetic checked quote observation for a 24-hour market symbol."""
    provenance = Provenance(ValuationSource.PROVIDER, CLOSED, observed.astimezone(ZoneInfo(item.timezone)), "yfinance")
    valuation = Valuation(Decimal(price), ValueStatus.AVAILABLE, provenance, QuoteUnit(item.currency, Decimal(1)))
    return PriceObservation(valuation, AdjustmentBasis.YAHOO_SPLIT_ADJUSTED_PRICE)


def test_24_hour_market_uses_provider_previous_close_and_same_day_quote():
    """#528 AC1: same-day quote replaces the last bar and compares against Yahoo's previous close."""
    bitcoin = ASSETS[3]
    yahoo = fake(CLOSED, ASSETS)
    overrides = {
        date(2026, 10, 21): 64.0,
        date(2026, 10, 27): 84.0,
        date(2026, 10, 28): 80.5,
    }
    observed = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
    asset_quotes = {bitcoin.symbol: (_asset_observation(bitcoin, "80", observed), Decimal("82"))}
    (quote,) = load_quotes(
        (bitcoin,), CLOSED,
        ticker_factory=lambda s: FixedBarsTicker(yahoo.factory(s), overrides),
        calendars=CALENDARS, asset_quotes=asset_quotes,
    )
    assert quote.item.name == "Bitcoin" and quote.price == Decimal("80")
    assert quote.closes[-1] == (date(2026, 10, 28), Decimal("80"))
    assert "Heute" not in quote.starts and not quote.reasons
    assert round(quote.percent("Heute"), 2) == Decimal("-2.44")
    assert quote.start("Woche") == date(2026, 10, 21)
    assert quote.percent("Woche") == Decimal("25")


@pytest.mark.parametrize(
    ("quote_day", "prev_close", "expected_price", "expected_week"),
    [
        (date(2026, 10, 28), None, Decimal("80"), Decimal("25")),
        (date(2026, 10, 28), Decimal("0"), Decimal("80"), Decimal("25")),
        (date(2026, 10, 28), Decimal("-1"), Decimal("80"), Decimal("25")),
        (date(2026, 10, 28), Decimal("NaN"), Decimal("80"), Decimal("25")),
        (date(2026, 10, 27), Decimal("82"), Decimal("80.5"), (Decimal("80.5") - Decimal("64")) / Decimal("64") * 100),
    ],
)
def test_24_hour_market_without_usable_reference_never_falls_back_to_bar(
    quote_day, prev_close, expected_price, expected_week,
):
    """#528 AC3: missing/invalid reference or another day yields missing_reference_close."""
    bitcoin = ASSETS[3]
    yahoo = fake(CLOSED, ASSETS)
    overrides = {
        date(2026, 10, 21): 64.0,
        date(2026, 10, 27): 84.0,
        date(2026, 10, 28): 80.5,
    }
    observed = datetime.combine(quote_day, time(12, 0), UTC)
    asset_quotes = {bitcoin.symbol: (_asset_observation(bitcoin, "80", observed), prev_close)}
    (quote,) = load_quotes(
        (bitcoin,), CLOSED,
        ticker_factory=lambda s: FixedBarsTicker(yahoo.factory(s), overrides),
        calendars=CALENDARS, asset_quotes=asset_quotes,
    )
    assert quote.price == expected_price
    assert quote.percent("Heute") is None
    assert quote.reasons["Heute"] == "missing_reference_close"
    assert quote.percent("Woche") == expected_week


def test_24_hour_market_without_asset_quote_keeps_bar_price_and_marks_today_missing():
    """#528 AC4: without a v7 quote row, price stays the last bar and Heute is missing."""
    bitcoin = ASSETS[3]
    (quote,) = load_quotes((bitcoin,), CLOSED, ticker_factory=fake(CLOSED, ASSETS).factory, calendars=CALENDARS)
    last = Decimal(str(close_of(date(2026, 10, 28))))
    week = Decimal(str(close_of(date(2026, 10, 21))))
    assert quote.price == last
    assert quote.percent("Heute") is None and quote.reasons["Heute"] == "missing_reference_close"
    assert quote.percent("Woche") == (last - week) / week * 100


@pytest.mark.parametrize("symbol", sorted(DAILY_BAR_INDICES))
@pytest.mark.parametrize("extra,missing,reference", [
    (date(2026, 10, 28), None, date(2026, 10, 27)),  # a bar on a day the exchange calendar calls closed
    (None, date(2026, 10, 27), date(2026, 10, 26)),  # no bar on a trading day
])
def test_stoxx_indices_follow_their_own_daily_bars(symbol, extra, missing, reference):
    """Yahoo's STOXX bars match no exchange calendar, so a different day must not empty the tile."""
    german = CALENDARS["GER"]
    calendars = {**CALENDARS, "GER": replace(german, sessions=german.sessions - {extra})}
    bars = replace(german, sessions=german.sessions - {missing})
    item = next(item for item in WORLD_INDICES if item.symbol == symbol)
    yahoo = FakeYahoo({"BARS": bars}, lambda: CLOSED)
    yahoo.add(symbol, item.exchange, item.currency, exchangeTimezoneName=item.timezone, frame_exchange="BARS")
    (quote,) = load_quotes((item,), CLOSED, ticker_factory=yahoo.factory, calendars=calendars)
    last, previous = (Decimal(str(close_of(day))) for day in (date(2026, 10, 28), reference))
    assert (quote.price, quote.current_date) == (last, date(2026, 10, 28))
    assert quote.percent("Heute") == (last - previous) / previous * 100
    assert all(quote.percent(period) is not None for period in PERIODS) and not quote.reasons


def test_24_hour_market_with_weekend_bars_keeps_a_whole_year():
    days = [date(2025, 9, 1) + timedelta(days=n) for n in range(430)]
    yahoo = FakeYahoo({**CALENDARS, "ALL": session_calendar(days, time(0), time(23, 59), days[0], days[-1])},
                      lambda: CLOSED)
    bitcoin = ASSETS[3]
    yahoo.add(bitcoin.symbol, bitcoin.exchange, bitcoin.currency,
              exchangeTimezoneName=bitcoin.timezone, frame_exchange="ALL")
    (quote,) = load_quotes((bitcoin,), CLOSED, ticker_factory=yahoo.factory, calendars=CALENDARS)
    year = Decimal(str(close_of(date(2025, 10, 28))))
    assert quote.item.name == "Bitcoin"
    assert quote.start("Jahr") == date(2025, 10, 28) == quote.closes[0][0]
    assert quote.percent("Jahr") == (quote.price - year) / year * 100
    assert len(quote.closes) == 366  # a fixed 260 bars spanned only about eight and a half months


def test_24_hour_market_without_a_year_of_bars_has_no_year_change():
    closes = tuple((date(2026, 10, 1) + timedelta(days=n), Decimal(100 + n)) for n in range(28))
    assert market_overview._close_period(closes, "Jahr") == (None, None)
    assert market_overview._close_period(closes, "Woche") == (Decimal(7) / Decimal(120) * 100, date(2026, 10, 21))


class EmptyBarTicker:
    """Daily bars with an empty close: inside the history and/or as the newest bar."""

    def __init__(self, inner, empty_days, stamp):
        self.inner, self.empty_days, self.stamp = inner, empty_days, stamp

    def history(self, **kwargs):
        frame = self.inner.history(**kwargs)
        frame.loc[[day for day in frame.index if day.date() in self.empty_days], "Close"] = float("nan")
        return frame

    def get_history_metadata(self):
        return {**self.inner.get_history_metadata(), "regularMarketPrice": 222.22,
                "regularMarketTime": self.stamp}


@pytest.mark.parametrize(
    ("stamp", "expected"),
    [
        (pd.Timestamp("2026-10-28 15:45", tz="Asia/Tokyo"), Decimal("222.22")),  # same session
        (pd.Timestamp("2026-10-27 15:45", tz="Asia/Tokyo"), None),  # another day: no fill
    ],
)
def test_empty_newest_bar_is_filled_only_from_the_same_sessions_quote(stamp, expected):
    now = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)  # 18:00 JST, after the close
    yahoo = fake(now, WORLD_INDICES[11:12])
    empty = {date(2026, 10, 28), date(2026, 9, 1)}  # newest bar and one quiet day

    def factory(symbol):
        return EmptyBarTicker(yahoo.factory(symbol), empty, stamp)

    (quote,) = load_quotes(WORLD_INDICES[11:12], now, ticker_factory=factory, calendars=CALENDARS)
    assert quote.price == expected
    if expected is None:  # the session's close stays missing: NA, not the previous close
        assert quote.percent("Heute") is None and quote.current_date == date(2026, 10, 28)
        assert quote.reasons["Heute"] == "missing_current_close"
    else:
        assert quote.percent("Jahr") is not None and date(2026, 9, 1) not in dict(quote.closes)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (TOKYO_BREAK, {"Tokio": "Mittagspause", "Hongkong": "offen", "New York": "geschlossen"}),
        (RUNNING, {"Frankfurt": "offen", "London": "offen", "New York": "offen", "Tokio": "geschlossen"}),
        (datetime(2026, 12, 25, 15, 0, tzinfo=UTC), {"Frankfurt": "geschlossen", "London": "geschlossen"}),
    ],
)
def test_market_clock_judges_each_exchange_in_its_own_time(moment, expected):
    clocks = {clock.label: clock for clock in market_clock(moment, CALENDARS)}
    assert {label: clocks[label].status for label in expected} == expected
    assert clocks["Tokio"].local_time.utcoffset() == timedelta(hours=9)


def test_market_clock_outside_the_calendar_span_is_unknown():
    later = datetime(2030, 1, 7, 12, 0, tzinfo=UTC)
    assert {clock.status for clock in market_clock(later, CALENDARS)} == {"unbekannt"}


def test_breadth_counts_gainers_losers_and_ignores_na():
    def quote(symbol, percent):
        item = market_overview.MarketSymbol(symbol, symbol, "", "GER", "EUR", "Europe/Berlin", "GER")
        return MarketQuote(item, {"Heute": percent})

    quotes = (quote("A", Decimal(2)), quote("B", Decimal(-1)), quote("C", None), quote("D", Decimal(0)))
    result = breadth(quotes, "Heute")
    assert (result.up, result.down, result.quoted, result.total) == (1, 1, 3, 4)
    assert result.best.item.symbol == "A" and result.worst.item.symbol == "B"
    assert breadth((), "Heute").best is None


def test_history_completer_restores_dropped_ger_etf_close():
    """#530 AC1: a GER ETF restores Oct 27 close 102 so Heute at 09:40 Berlin is 2 %."""
    from portfolio_dashboard.backend.live_data import complete_listing_history

    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 10, 28, 9, 40, tzinfo=berlin)
    oct_26, oct_27 = date(2026, 10, 26), date(2026, 10, 27)
    etf = EUROPE_SECTORS[0]
    yahoo = fake(now, (etf,), **{etf.symbol: {"quote": 104.04}})
    yahoo.empty_closes.add(oct_27)
    def factory(symbol):
        return FixedBarsTicker(yahoo.factory(symbol), {oct_26: 100.0})
    key = (etf.exchange, etf.symbol, QuoteUnit(etf.currency, Decimal(1)))
    stored = {key: {oct_26: Decimal("100"), oct_27: Decimal("102")}}

    (without,) = load_quotes((etf,), now, ticker_factory=factory, calendars=CALENDARS, clock=lambda: now)
    assert without.percent("Heute") is None
    assert without.reasons["Heute"] == "missing_reference_close"

    (completed,) = load_quotes(
        (etf,),
        now,
        ticker_factory=factory,
        calendars=CALENDARS,
        clock=lambda: now,
        history_completer=lambda k, tz, h, cal: complete_listing_history(k, tz, h, stored, cal),
    )
    assert completed.price == Decimal("104.04")
    assert completed.percent("Heute") == Decimal("2")
    assert completed.start("Heute") == oct_27
    assert "Heute" not in completed.reasons


def test_history_completer_skips_assets_and_daily_bar_indices():
    """#530 AC4: 24-hour ASSETS and DAILY_BAR_INDICES never invoke history_completer."""
    stoxx = tuple(item for item in WORLD_INDICES if item.symbol in DAILY_BAR_INDICES)
    targets = (*ASSETS, *stoxx)
    yahoo = fake(CLOSED, targets)
    seen = []

    def record(key, tz, history, calendar):
        seen.append(key[1])
        return history

    load_quotes(targets, CLOSED, ticker_factory=yahoo.factory, calendars=CALENDARS, history_completer=record)
    assert seen == []


def test_stale_quote_uses_last_completed_close_and_date_on_market_tile():
    """#532 AC5: market tile shows 110 with 22 Oct when only the running quote is stale."""
    ny = ZoneInfo("America/New_York")
    now = datetime(2026, 10, 23, 9, 40, tzinfo=ny)
    observed = datetime(2026, 10, 22, 17, 20, tzinfo=ny)
    oct_15, oct_22 = date(2026, 10, 15), date(2026, 10, 22)
    symbol = WORLD_INDICES[7]  # S&P 500 (NYQ)
    yahoo = fake(now, (symbol,))
    bars = {day: 100.0 for day in CALENDARS[symbol.calendar].sessions if day < oct_22}
    bars[oct_15] = 100.0
    bars[oct_22] = 110.0

    def factory(name):
        return FixedStampTicker(FixedBarsTicker(yahoo.factory(name), bars), observed)

    (quote,) = load_quotes(
        (symbol,), now, ticker_factory=factory, calendars=CALENDARS, clock=lambda: now
    )
    assert quote.price == Decimal("110")
    assert quote.current_date == oct_22
    assert quote.market_open is True
    assert quote.percent("Heute") is None
    assert quote.reasons["Heute"] == "stale_quote"
    assert quote.percent("Woche") == Decimal("10")
    assert quote.start("Woche") == oct_15
