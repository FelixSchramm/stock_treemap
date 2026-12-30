"""Price and dividend series of the performance core (#360), synthetic and offline."""

import logging
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from test_sheet_tables import (
    DERIV,
    ETF,
    LOOSE,
    NOW,
    STOCK,
    VENUES,
    buy,
    instruments,
    journal,
    prices,
    stock,
)
from yfinance.exceptions import YFRateLimitError

from portfolio_dashboard.backend import store
from portfolio_dashboard.backend.performance_prices import (
    COMPARISON_ETFS,
    NO_PRICE_REASON,
    NOT_LOADED_REASON,
    SPLIT_REASON,
    STALE_REASON,
    StoredSeries,
    load_performance_prices,
    refresh_performance_prices,
)
from portfolio_dashboard.performance import build_performance
from portfolio_dashboard.sheet_tables import build_portfolio, parse_tables
from portfolio_dashboard.sheets_adapter import JournalReadResult

TODAY = date(2026, 3, 12)  # a Thursday
STARTED = datetime(2026, 3, 12, 22, 15, tzinfo=UTC)
SYMBOL = "SYN.DE"


def d(day, month=3, year=2026):
    return date(year, month, day)


class Yahoo:
    """Serve invented daily bars and record every request."""

    def __init__(self):
        """Start with five flat ETFs."""
        self.now, self.sleeps, self.requests = STARTED, [], []
        self.series = {s: ("GER", "EUR", {d(1, 1): 100, TODAY: 100}) for s in COMPARISON_ETFS}
        self.events, self.failures, self.metadata = {}, {}, {}

    def add(self, symbol, closes, venue="GER", currency="EUR", dividends=(), splits=()):
        """Define the split-adjusted closes and events of one symbol."""
        self.series[symbol] = (venue, currency, closes)
        self.events[symbol] = (dict(dividends), dict(splits))
        return self

    def clock(self):
        """Current fake time."""
        return self.now

    def sleep(self, seconds):
        """Record a pause and advance the clock."""
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)

    def ticker(self, symbol):
        """Build a yfinance-like ticker."""
        provider = self

        class Ticker:
            """Only the calls the module may use."""

            def history(self, *, start, end, interval, auto_adjust, actions, timeout, raise_errors):
                """Return the bars of the half-open window."""
                assert (interval, auto_adjust, actions, raise_errors) == ("1d", False, True, True)
                provider.requests.append((symbol, start, end))
                if symbol in provider.failures:
                    raise provider.failures[symbol]
                _, _, closes = provider.series[symbol]
                dividends, splits = provider.events.get(symbol, ({}, {}))
                days = sorted(day for day in {*closes, *dividends, *splits}
                              if start <= day.isoformat() < end)
                return pd.DataFrame({
                    "Close": [float(closes.get(day, "nan")) for day in days],
                    "Dividends": [float(dividends.get(day, 0)) for day in days],
                    "Stock Splits": [float(splits.get(day, 0)) for day in days],
                }, index=pd.DatetimeIndex(days, tz="Europe/Berlin"))

            def get_history_metadata(self):
                """Return the identity of the listing."""
                venue, currency, _ = provider.series[symbol]
                return {"symbol": symbol, "exchangeName": venue, "currency": currency,
                        **provider.metadata.get(symbol, {})}

        return Ticker()

    def requested(self):
        """Requested symbols without the ETFs, then forget all requests."""
        symbols = [symbol for symbol, _, _ in self.requests if symbol not in COMPARISON_ETFS]
        self.requests.clear()
        return symbols


@pytest.fixture
def db(tmp_path):
    """A fresh master store."""
    with closing(store.open_store(tmp_path / "master.sqlite")) as connection:
        yield connection


def read(instrument_rows, rows, price_rows=()):
    """The journal as the Sheet reader returns it."""
    tables = parse_tables(instruments(*instrument_rows), journal(*rows), prices(*price_rows))
    result = build_portfolio(tables, imported_at=NOW, venues=VENUES)
    return JournalReadResult(result.snapshot, result.listings, tables, result.ledger)


def book(txn_id, day, kind="Kauf", qty=10, amount=1000, isin=STOCK, ref="", price=""):
    """One journal row."""
    row = buy(txn_id, isin, qty, amount, day.isoformat(), kind, ref)
    row[5] = price
    return row


def refresh(db, sheet, yahoo, started=STARTED, *, missing_only=False):
    """Run the nightly or missing-only load with the fake provider."""
    yahoo.now = started
    return refresh_performance_prices(
        db, sheet, started, ticker_factory=yahoo.ticker, sleep=yahoo.sleep, clock=yahoo.clock,
        missing_only=missing_only)


SOLD = [book("T1", d(2)), book("T2", d(4), "Verkauf", amount=1100)]
HELD = [book("T1", d(2))]


def test_sold_before_a_split_keeps_the_prices_and_dividends_of_that_time(db):
    """AC1: also when the split or dividend row has no close."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, d(4): 12, TODAY: 13},
                        dividends={d(3): "0.5"}, splits={d(10): 3})
    sheet = read([stock()], SOLD)
    assert refresh(db, sheet, yahoo)
    result = load_performance_prices(db, sheet, TODAY)
    series = result.instruments[STOCK]
    assert series.closes == {d(2): 30, d(4): 36}
    assert series.dividends == {d(3): Decimal("1.5")}
    assert not series.estimated and result.problem is None and result.missing == {}


def test_an_open_position_gets_a_year_of_closes_for_the_risk_figures(db):
    """However young it is; a sold one keeps its holding period (#364)."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, TODAY: 13}).add("SYN2.DE", {d(2): 10, d(4): 13})
    sold = [book("T3", d(2), isin=ETF), book("T4", d(4), "Verkauf", isin=ETF)]
    assert refresh(db, read([stock(), stock(ETF, "SYN2.DE")], [*HELD, *sold]), yahoo)
    starts = {symbol: date.fromisoformat(start) for symbol, start, _ in yahoo.requests}
    assert starts[SYMBOL] == starts["EUNL.DE"] == TODAY - timedelta(weeks=54)
    assert starts["SYN2.DE"] == d(2) - timedelta(days=7)


def test_the_split_day_itself_needs_no_correction(db):
    """AC1: bought on the split day; reverse and repeated splits multiply."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, d(3): 11, d(5): 12, d(6): 13},
                        dividends={d(3): 1, d(2): 1}, splits={d(3): 3, d(5): "0.5"})
    sheet = read([stock()], [book("T1", d(3)), book("T2", d(4), "Verkauf")])
    assert refresh(db, sheet, yahoo)
    series = load_performance_prices(db, sheet, TODAY).instruments[STOCK]
    assert series.closes == {d(2): 15, d(3): Decimal("5.5")}
    assert series.dividends == {d(2): Decimal("1.5"), d(3): Decimal("0.5")}


@pytest.mark.parametrize("rows", [
    HELD,
    [book("T1", d(2)), book("T2", d(5), "Verkauf")],  # sold on the split day
    [book("T1", d(2)), book("T2", d(9), "Verkauf")],
])
def test_a_split_while_held_is_unavailable_with_the_open_rule(db, rows):
    """AC2: nothing is guessed, and a sold instrument is still loaded only once."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, d(5): 11, d(9): 12, TODAY: 12}, splits={d(5): 3})
    sheet = read([stock()], rows)
    assert refresh(db, sheet, yahoo)
    result = load_performance_prices(db, sheet, TODAY)
    assert STOCK not in result.instruments
    assert result.missing[STOCK] == result.problem == SPLIT_REASON
    assert "ADR 0012" in SPLIT_REASON
    yahoo.requested()
    refresh(db, sheet, yahoo)
    assert yahoo.requested() == ([SYMBOL] if rows is HELD else [])


def test_us_listing_is_converted_at_the_rate_of_the_day_or_the_last_earlier_one(db):
    """AC3: closes and dividends; the journal keeps it out of the depot (AC6)."""
    sheet = read([stock(symbol="SYN", venue="NMS", currency="USD")], HELD)
    yahoo = Yahoo().add("SYN", {d(2): 110, d(3): 120, TODAY: 125}, "NMS", "USD",
                        dividends={d(3): "2.4"})
    yahoo.add("EURUSD=X", {d(2): "1.1", d(4): 2, TODAY: "1.25"}, "CCY", "USD")
    assert refresh(db, sheet, yahoo)
    assert yahoo.requested() == ["EURUSD=X", "SYN"]
    series = load_performance_prices(db, sheet, TODAY).instruments[STOCK]
    assert series.closes[d(2)] == 100 and series.closes[TODAY] == 100
    assert series.closes[d(3)] == Decimal(120) / Decimal("1.1")
    assert series.dividends == {d(3): Decimal("2.4") / Decimal("1.1")}
    assert sheet.listings == () and sheet.snapshot.positions[0].instrument.trading_venue is None


@pytest.mark.parametrize("rates", [None, {TODAY: 1}, {d(20, 2): 1}])
def test_missing_rates_fail_the_us_listing_instead_of_using_a_far_one(db, rates):
    """No rate at all, only a later one, or one older than a week."""
    other = stock(ETF, "SYN2", "NYQ", "USD")
    sheet = read([stock(symbol="SYN", venue="NMS", currency="USD"), other],
                 [*HELD, book("T3", d(2), isin=ETF)])
    yahoo = Yahoo().add("SYN", {d(2): 110, TODAY: 110}, "NMS", "USD")
    yahoo.add("SYN2", {d(2): 1, TODAY: 1}, "NYQ", "USD")
    yahoo.add("EURUSD=X", rates or {}, "CCY", "USD")
    if rates is None:
        yahoo.failures["EURUSD=X"] = ConnectionError("synthetic")
    assert not refresh(db, sheet, yahoo)
    # One failed rate request is not repeated for the next listing.
    assert yahoo.requested() == (["EURUSD=X"] if rates is None else ["EURUSD=X", "SYN", "SYN2"])
    assert load_performance_prices(db, sheet, TODAY).missing[STOCK] == NOT_LOADED_REASON


def test_without_a_listing_the_series_is_interpolated_counted_and_weighed(db):
    """AC4: trade price 10 on 2 March, manual price 20 on 12 March."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 30, d(6): 30, TODAY: 10})
    sheet = read(
        [stock(), [DERIV, "Synthetik Long", "Derivat", *[""] * 9]],
        [book("T1", d(2)), book("T2", d(2), isin=DERIV, amount=105, price=10)],
        [[DERIV, "2026-03-04", 99], [DERIV, "2026-03-12", 20]],
    )
    assert refresh(db, sheet, yahoo)
    assert yahoo.requested() == [SYMBOL]
    result = load_performance_prices(db, sheet, TODAY)
    series = result.instruments[DERIV]
    assert series.estimated and series.dividends == {}
    assert series.closes == {d(day): 8 + day for day in (2, 3, 4, 5, 6, 9, 10, 11, 12)}
    assert result.estimated_count == 1
    # 12 March: 10 × 20 € estimated next to 10 × 10 €.
    assert result.largest_estimated_share_percent.quantize(Decimal("0.01")) == Decimal("66.67")


def test_estimates_follow_sales_knock_outs_and_transfers(db):
    """A knock-out ends at zero; a free allotment or linked transfer sets no price."""
    sheet = read(
        [[isin, "Synthetik", "Derivat", *[""] * 9] for isin in (DERIV, LOOSE, ETF)],
        [
            book("T1", d(2), isin=DERIV, amount=100), book("T2", d(4), "Ausbuchung", isin=DERIV, amount=""),
            book("T3", d(7), "Einbuchung", isin=LOOSE, amount=0),  # a Saturday
            book("T4", d(9), "Verkauf", isin=LOOSE, amount=50),
            book("T5", d(2), isin=ETF, amount=70),
            book("T6", d(4), "Ausbuchung", isin=ETF, amount=""),
            book("T7", d(6), "Einbuchung", isin=STOCK, qty=5, amount="", ref="T6"),
        ],
        [[STOCK, "", 8]],
    )
    result = load_performance_prices(db, sheet, TODAY)
    closes = {isin: dict(series.closes) for isin, series in result.instruments.items()}
    assert closes[DERIV] == {d(2): 10, d(3): 5, d(4): 0}
    assert closes[LOOSE] == {d(7): 5, d(9): 5}
    # The units leave on the day the other ISIN takes them over.
    assert closes[ETF] == {d(2): 7, d(3): 7, d(4): 7, d(5): 7, d(6): 7}
    assert closes[STOCK][d(6)] == closes[STOCK][TODAY] == 8
    assert result.estimated_count == 4 and result.largest_estimated_share_percent == 100


@pytest.mark.parametrize(("amount", "price"), [(0, ""), ("", 0), (0, 0)])
def test_a_linked_transfer_booked_at_zero_is_no_loss(db, amount, price):
    """Its units move on to the other ISIN, so zero is not their price."""
    sheet = read(
        [[isin, "Synthetik", "Derivat", *[""] * 9] for isin in (DERIV, LOOSE)],
        [
            book("T1", d(2), isin=DERIV, amount=70),
            book("T2", d(4), "Ausbuchung", isin=DERIV, amount=amount, price=price),
            book("T3", d(4), "Einbuchung", isin=LOOSE, amount=amount, price=price, ref="T2"),
        ],
        [[LOOSE, "", 8]],
    )
    result = load_performance_prices(db, sheet, TODAY)
    assert result.instruments[DERIV].closes == {d(2): 7, d(3): 7, d(4): 7}
    assert set(result.instruments[LOOSE].closes.values()) == {8}


def test_a_zero_trade_price_falls_back_to_the_amount(db):
    """A buy that cost money was not free."""
    sheet = read([[DERIV, "Synthetik", "Derivat", *[""] * 9]],
                 [book("T1", d(2), isin=DERIV, amount=70, price=0)])
    closes = load_performance_prices(db, sheet, TODAY).instruments[DERIV].closes
    assert set(closes.values()) == {7}


def test_without_any_own_price_there_is_no_series_and_no_share(db):
    """An allotment without a price stays "n. v."."""
    sheet = read([[DERIV, "Synthetik", "Derivat", *[""] * 9]],
                 [book("T1", d(2), "Einbuchung", isin=DERIV, amount=0),
                  book("T2", d(2), isin=LOOSE, amount=10)])
    result = load_performance_prices(db, sheet, TODAY)
    assert result.missing[DERIV] == NO_PRICE_REASON
    assert result.estimated_count == 1 and result.largest_estimated_share_percent is None


def test_only_open_positions_and_etfs_are_loaded_every_night(db):
    """AC5: a sold instrument again only after a changed range or listing."""
    held = stock(ETF, "OPEN.DE")
    rows = [*SOLD, book("T3", d(2), isin=ETF)]
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, d(4): 10}).add("OPEN.DE", {d(2): 1, TODAY: 1})
    yahoo.add("NEW.DE", {d(2): 10, d(4): 10})
    sheet = read([stock(), held], rows)
    assert refresh(db, sheet, yahoo) and yahoo.requested() == [SYMBOL, "OPEN.DE"]
    assert refresh(db, sheet, yahoo)
    assert {symbol for symbol, _, _ in yahoo.requests} == {*COMPARISON_ETFS, "OPEN.DE"}
    yahoo.requested()
    # Still sold, but first held earlier, then also held later.
    for day in (d(27, 2), d(6)):
        rows += [book(f"T{day}a", day), book(f"T{day}b", day, "Verkauf")]
        sheet = read([stock(), held], rows)
        assert refresh(db, sheet, yahoo) and yahoo.requested() == [SYMBOL, "OPEN.DE"]
        assert refresh(db, sheet, yahoo) and yahoo.requested() == ["OPEN.DE"]
    relisted = read([stock(symbol="NEW.DE"), held], rows)
    assert load_performance_prices(db, relisted, TODAY).missing == {STOCK: NOT_LOADED_REASON}
    refresh(db, relisted, yahoo)
    assert yahoo.requested() == ["NEW.DE", "OPEN.DE"]


def test_a_failed_request_keeps_the_stored_series_until_it_is_stale(db, caplog):
    """AC5: the run is partial; logs name no symbol, ISIN or provider text."""
    caplog.set_level(logging.DEBUG)
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, TODAY: 12})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    yahoo.failures = dict.fromkeys((SYMBOL, "EUNL.DE"), ConnectionError(f"{SYMBOL} synthetic-detail"))
    assert not refresh(db, sheet, yahoo, STARTED + timedelta(days=1))
    result = load_performance_prices(db, sheet, TODAY + timedelta(days=7))
    assert result.instruments[STOCK].closes == {d(2): 10, TODAY: 12} and set(result.etfs) == set(COMPARISON_ETFS)
    late = load_performance_prices(db, sheet, TODAY + timedelta(days=8))
    assert late.missing == dict.fromkeys((STOCK, *COMPARISON_ETFS), STALE_REASON) and not late.etfs
    assert store.latest_fetch(db, STOCK, "performance_prices").status == "failed"
    assert "Rendite-Kurse" in caplog.text
    for private in (SYMBOL, STOCK, "synthetic-detail"):
        assert private not in caplog.text


def test_a_truncated_response_keeps_the_stored_series(db):
    """AC5: a series that ends too early counts as a failed request."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, TODAY: 12})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    yahoo.add(SYMBOL, {d(2): 10})
    assert not refresh(db, sheet, yahoo, STARTED + timedelta(days=1))
    series = load_performance_prices(db, sheet, TODAY + timedelta(days=1)).instruments[STOCK]
    assert series.closes == {d(2): 10, TODAY: 12}


def test_a_truncated_response_of_a_sold_instrument_is_requested_again(db):
    """AC5: it is loaded once, so an incomplete series must not be the last word."""
    yahoo = Yahoo().add(SYMBOL, {d(20, 2): 10})
    sheet = read([stock()], [book("T1", d(20, 2)), book("T2", d(4), "Verkauf")])
    assert not refresh(db, sheet, yahoo)
    yahoo.add(SYMBOL, {d(20, 2): 10, d(4): 12})
    assert refresh(db, sheet, yahoo)
    assert load_performance_prices(db, sheet, TODAY).instruments[STOCK].closes[d(4)] == 12


@pytest.mark.parametrize("broken", [
    {"exchangeName": "FRA"}, {"currency": "USD"}, {"symbol": "OTHER"}, "nan", "negative", "empty",
])
def test_an_unexpected_response_is_no_series(db, broken):
    """Wrong listing, negative close or no close in the holding period."""
    closes = {"negative": {d(2): -1}, "nan": {d(2): "nan"}, "empty": {d(11): 5}}
    yahoo = Yahoo().add(SYMBOL, closes.get(broken, {d(2): 10}) if isinstance(broken, str) else {d(2): 10})
    if isinstance(broken, dict):
        yahoo.metadata[SYMBOL] = broken
    sheet = read([stock()], SOLD)
    assert not refresh(db, sheet, yahoo)
    assert load_performance_prices(db, sheet, TODAY).missing[STOCK] == NOT_LOADED_REASON


def test_requests_are_paced_and_stop_after_five_throttles(db):
    """The rules of the analysis step apply; all pending series count as failed."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, TODAY: 10})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo) and yahoo.sleeps == [1] * 5
    yahoo.failures = dict.fromkeys((*COMPARISON_ETFS, SYMBOL), YFRateLimitError())
    yahoo.requests.clear()
    assert not refresh(db, sheet, yahoo, STARTED + timedelta(days=1))
    assert len(yahoo.requests) == 5
    assert store.latest_fetch(db, STOCK, "performance_prices").status == "rate_limited"
    assert load_performance_prices(db, sheet, TODAY).missing == {}


def test_an_etf_split_does_not_change_its_simulated_value(db):
    """ETF units are simulated, so the series stays split-adjusted and available."""
    yahoo = Yahoo().add("SXRV.DE", {d(2): 10, TODAY: 12}, splits={d(5): 3})
    yahoo.add(SYMBOL, {d(2): 100, TODAY: 100})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    result = load_performance_prices(db, sheet, TODAY)
    assert result.etfs["SXRV.DE"].closes == {d(2): 10, TODAY: 12} and result.problem is None


def test_the_newest_empty_close_comes_from_the_quote_of_that_day(db):
    """Yahoo leaves it empty at times although the metadata has the price."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 10, TODAY: "nan"})
    yahoo.metadata[SYMBOL] = {"regularMarketPrice": 12.5,
                              "regularMarketTime": pd.Timestamp("2026-03-12 17:35", tz="Europe/Berlin")}
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    assert load_performance_prices(db, sheet, TODAY).instruments[STOCK].closes[TODAY] == Decimal("12.5")


def test_an_empty_or_faulty_journal_requests_nothing(db):
    """The performance is "n. v." then anyway."""
    yahoo = Yahoo()
    assert refresh(db, read([stock()], []), yahoo)
    assert refresh(db, read([stock()], [book("T1", d(2), "Verkauf")]), yahoo)
    assert yahoo.requests == []


def test_the_series_feed_the_performance_core(db):
    """Bought on a Sunday: the close of the Friday before values that day."""
    yahoo = Yahoo().add(SYMBOL, {d(27, 2): 100, d(2): 104, TODAY: 110}, dividends={d(2): 2})
    for symbol in COMPARISON_ETFS:
        yahoo.add(symbol, {d(27, 2): 50, TODAY: 60})
    sheet = read([stock()], [book("T1", d(1))])
    assert refresh(db, sheet, yahoo)
    series = load_performance_prices(db, sheet, TODAY)
    result = build_performance(
        sheet.tables.transactions, as_of=TODAY, values={STOCK: Decimal(1100)},
        closes={isin: s.closes for isin, s in series.instruments.items()},
        dividends={isin: s.dividends for isin, s in series.instruments.items()},
        etf_closes={symbol: s.closes for symbol, s in series.etfs.items()},
    )
    assert [(p.day, p.value_eur) for p in result.curve] == [
        (d(1), 1000), (d(2), 1040), (TODAY, 1100)]
    assert result.dividends_eur.value == 20
    assert [c.gain_eur.value for c in result.comparisons] == [200] * 5


def test_missing_only_requests_only_the_new_eur_position_and_matches_daily(db, tmp_path):
    """#531 AC1: two stored positions and all ETFs leave exactly one request."""
    yahoo = (
        Yahoo()
        .add(SYMBOL, {d(2): 100, TODAY: 110})
        .add("SYN2.DE", {d(2): 50, TODAY: 55})
        .add("SYN3.DE", {d(2): 80, TODAY: 84})
    )
    existing = [stock(), stock(ETF, "SYN2.DE")]
    existing_rows = [book("T1", d(2)), book("T2", d(2), isin=ETF)]
    assert refresh(db, read(existing, existing_rows), yahoo)
    yahoo.requests.clear()

    sheet = read([*existing, stock(LOOSE, "SYN3.DE")], [*existing_rows, book("T3", d(2), isin=LOOSE)])
    assert refresh(db, sheet, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["SYN3.DE"]
    prices = load_performance_prices(db, sheet, TODAY)
    assert prices.missing == {}

    with closing(store.open_store(tmp_path / "daily.sqlite")) as daily_db:
        assert refresh(daily_db, sheet, yahoo)
        daily_prices = load_performance_prices(daily_db, sheet, TODAY)
    values = {STOCK: Decimal(1100), ETF: Decimal(550), LOOSE: Decimal(840)}
    perf_kwargs = lambda p: dict(  # noqa: E731
        as_of=TODAY, values=values,
        closes={isin: s.closes for isin, s in p.instruments.items()},
        dividends={isin: s.dividends for isin, s in p.instruments.items()},
        etf_closes={symbol: s.closes for symbol, s in p.etfs.items()},
    )
    assert prices == daily_prices
    assert build_performance(sheet.tables.transactions, **perf_kwargs(prices)) == build_performance(
        sheet.tables.transactions, **perf_kwargs(daily_prices)
    )


def test_missing_only_requests_fx_once_only_when_a_missing_position_is_us(db):
    """#531 AC2: a missing US listing triggers EURUSD=X once; a stored US listing does not."""
    yahoo = (
        Yahoo()
        .add(SYMBOL, {d(2): 100, TODAY: 110})
        .add("SYN2.DE", {d(2): 50, TODAY: 55})
        .add("SYN3", {d(2): 110, TODAY: 125}, venue="NMS", currency="USD")
        .add("EURUSD=X", {d(2): "1.1", TODAY: "1.25"}, venue="CCY", currency="USD")
    )
    existing = [stock(), stock(ETF, "SYN2.DE")]
    existing_rows = [book("T1", d(2)), book("T2", d(2), isin=ETF)]
    assert refresh(db, read(existing, existing_rows), yahoo)
    yahoo.requests.clear()

    sheet_us = read(
        [*existing, stock(LOOSE, "SYN3", "NMS", "USD")],
        [*existing_rows, book("T3", d(2), isin=LOOSE)],
    )
    assert refresh(db, sheet_us, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["EURUSD=X", "SYN3"]
    assert load_performance_prices(db, sheet_us, TODAY).missing == {}

    # A stored US listing must not trigger EURUSD=X when only a new EUR position is missing.
    yahoo.add("SYN4.DE", {d(2): 40, TODAY: 42}).requests.clear()
    sheet_eur = read(
        [*existing, stock(LOOSE, "SYN3", "NMS", "USD"), stock(DERIV, "SYN4.DE")],
        [*existing_rows, book("T3", d(2), isin=LOOSE), book("T4", d(2), isin=DERIV)],
    )
    assert refresh(db, sheet_eur, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["SYN4.DE"]


@pytest.mark.parametrize("relist", [
    {"symbol": "NEW.DE"},
    {"venue": "FRA"},
])
def test_missing_only_skips_stored_series_and_refetches_changed_listings(db, relist):
    """#531 AC3: stored series cause no requests, including stale ones; changed listings refetch."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 100, TODAY: 110})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    yahoo.requests.clear()

    assert refresh(db, sheet, yahoo, missing_only=True)
    assert yahoo.requests == []
    # Stale series are not renewed in missing_only mode.
    assert refresh(db, sheet, yahoo, STARTED + timedelta(days=10), missing_only=True)
    assert yahoo.requests == []

    changed = read([stock(**relist)], HELD)
    yahoo.add(relist.get("symbol", SYMBOL), {d(2): 100, TODAY: 110}, venue=relist.get("venue", "GER"))
    assert refresh(db, changed, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == [relist.get("symbol", SYMBOL)]


def test_missing_only_refetches_missing_or_mismatched_etf(db):
    """#531 AC3: comparison ETFs follow the same listing check."""
    yahoo = Yahoo().add(SYMBOL, {d(2): 100, TODAY: 110})
    sheet = read([stock()], HELD)
    assert refresh(db, sheet, yahoo)
    with db:
        db.execute("DELETE FROM datasets WHERE key = ? AND name = 'performance_prices'", ("EUNL.DE",))
    yahoo.requests.clear()
    assert refresh(db, sheet, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["EUNL.DE"]

    # Overwrite another ETF with a different venue.
    with db:
        stored = store.get_dataset(db, "VWCE.DE", "performance_prices", StoredSeries).payload
        wrong = StoredSeries(
            "VWCE.DE", "FRA", stored.first, stored.last,
            stored.closes, stored.dividends, stored.splits,
        )
        store.upsert_dataset(db, store.Dataset("VWCE.DE", "performance_prices", TODAY, STARTED, wrong))
    yahoo.requests.clear()
    assert refresh(db, sheet, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["VWCE.DE"]


def test_missing_only_failed_request_marks_gap_and_preserves_other_series(db):
    """#531 AC4: failing the missing symbol returns False and keeps stored series untouched."""
    yahoo = (
        Yahoo()
        .add(SYMBOL, {d(2): 100, TODAY: 110})
        .add("SYN2.DE", {d(2): 50, TODAY: 55})
    )
    yahoo.failures["SYN3.DE"] = ConnectionError("synthetic")
    existing = [stock(), stock(ETF, "SYN2.DE")]
    existing_rows = [book("T1", d(2)), book("T2", d(2), isin=ETF)]
    assert refresh(db, read(existing, existing_rows), yahoo)
    before = load_performance_prices(db, read(existing, existing_rows), TODAY)
    yahoo.requests.clear()

    sheet = read([*existing, stock(LOOSE, "SYN3.DE")], [*existing_rows, book("T3", d(2), isin=LOOSE)])
    assert not refresh(db, sheet, yahoo, missing_only=True)
    assert [symbol for symbol, _, _ in yahoo.requests] == ["SYN3.DE"]
    after = load_performance_prices(db, sheet, TODAY)
    assert after.missing == {LOOSE: NOT_LOADED_REASON}
    assert after.instruments == before.instruments
    assert after.etfs == before.etfs
