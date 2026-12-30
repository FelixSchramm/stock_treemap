"""Synthetic reader and Yahoo boundaries of the index loader; all IP sockets remain blocked."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from test_watchlist_refresh import CLOSED, RUNNING, FakeYahoo, close_of

from portfolio_dashboard.indices import (
    Constituent,
    IndexBundle,
    IndexMarketData,
    IndexRow,
    IndexSourceError,
    IndicesLoader,
    index_period_kpis,
)
from portfolio_dashboard.local_source import venue_calendars

MEMBER = Constituent("Synthetische Beispiel AG", "SYN.DE")
SECRET = "synthetic-private-detail"


def market(now=CLOSED, info_overrides=None, history_overrides=None, cache_info=False, *,
           clock=None, quote_time=None):
    calendars = venue_calendars(now.date())
    yahoo = FakeYahoo(calendars, lambda: now)
    yahoo.add("SYN.DE", "GER", "EUR", **(history_overrides or {}))
    class Ticker:
        info_calls = []

        def __init__(self, symbol):
            self.inner = yahoo.factory(symbol)

        def get_info(self):
            self.info_calls.append(1)
            return {
                "symbol": "SYN.DE", "exchange": "GER", "currency": "EUR",
                "quoteType": "EQUITY", "exchangeTimezoneName": "Europe/Berlin",
                "marketCap": 12_000_000_000, **(info_overrides or {}),
            }

        def history(self, **kwargs):
            return self.inner.history(**kwargs)

        def get_history_metadata(self):
            meta = self.inner.get_history_metadata()
            if quote_time is not None:
                meta = {**meta, "regularMarketTime": quote_time}
            return meta
    return IndexMarketData(
        Ticker, cache_info=cache_info, clock=clock or (lambda: now)
    ), yahoo, calendars


@pytest.mark.parametrize("cache_info", [False, True])
def test_daily_info_cache_skips_repeat_identity_requests_but_not_prices(cache_info):
    provider, yahoo, calendars = market(cache_info=cache_info)
    rows = [provider.fetch(MEMBER, CLOSED, calendars) for _ in range(2)]
    assert rows[0] == rows[1] and rows[1].market_cap == Decimal(12_000_000_000)
    assert len(provider._ticker.info_calls) == (1 if cache_info else 2)
    assert len(yahoo.history_calls("SYN.DE")) == 2


def test_info_cache_expires_with_the_utc_day():
    class Ticker:
        calls = 0

        def get_info(self):
            Ticker.calls += 1
            return {"symbol": "SYN.DE", "private": SECRET}

    provider = IndexMarketData(cache_info=True)
    day = CLOSED.date()
    assert provider._info(Ticker(), "SYN.DE", day) == ({"symbol": "SYN.DE", "private": SECRET}, False)
    provider._remember("SYN.DE", day, {"symbol": "SYN.DE", "private": SECRET})
    info, cached = provider._info(Ticker(), "SYN.DE", day)
    assert cached and "private" not in info  # only checked fields kept
    assert provider._info(Ticker(), "SYN.DE", day + timedelta(days=1))[1] is False
    assert Ticker.calls == 2


@pytest.mark.parametrize("partial", [
    {"symbol": None},                  # throttled answer without identity
    {"quoteType": None},
    {"marketCap": None},               # identity fine, but no market cap yet
    {"exchangeTimezoneName": "Asia/Tokyo"},
])
def test_unchecked_or_incomplete_info_is_not_cached_for_the_day(partial):
    provider, yahoo, calendars = market(info_overrides=partial, cache_info=True)
    first = provider.fetch(MEMBER, CLOSED, calendars)
    provider.fetch(MEMBER, CLOSED, calendars)
    assert first.note is not None and first.note.startswith("NA")
    assert len(provider._ticker.info_calls) == 2  # retried, not frozen until midnight
    assert provider._infos == {}


@pytest.mark.parametrize("now", [CLOSED, RUNNING])
def test_real_price_engine_and_cap_with_synthetic_yahoo(now):
    provider, yahoo, calendars = market(now)
    row = provider.fetch(MEMBER, now, calendars)
    assert row.market_cap == Decimal(12_000_000_000) and row.currency == "EUR"
    assert row.quote is not None
    assert all(value.percent is not None for value in row.quote.periods)
    expected_price = Decimal("111.11") if now == RUNNING else Decimal(str(close_of(now.date())))
    assert row.quote.price == expected_price
    previous = Decimal(str(close_of(now.date() - timedelta(days=1))))
    assert row.percent("Heute") == (expected_price - previous) / previous * 100
    assert len(yahoo.quote_calls("SYN.DE")) == (1 if now == RUNNING else 0)
    assert len(yahoo.history_calls("SYN.DE")) == 1


def test_index_member_accepts_quote_newer_than_run_start():
    now = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)  # 11:00:00 CET
    observed = now + timedelta(seconds=40)
    retrieved = now + timedelta(seconds=45)
    provider, _, calendars = market(now, clock=lambda: retrieved, quote_time=observed)
    row = provider.fetch(MEMBER, now, calendars)
    assert row.quote is not None and row.quote.price == Decimal("111.11")
    assert all(value.percent is not None for value in row.quote.periods)
    assert all(value.reason not in {"missing_quote", "stale_quote"} for value in row.quote.periods)


@pytest.mark.parametrize("overrides", [
    {"symbol": "OTHER.DE"}, {"quoteType": "ETF"}, {"currency": "GBp"},
    {"exchangeTimezoneName": "America/New_York"}, {"exchange": None},
])
def test_unconfirmed_identity_never_gets_a_cap_or_price(overrides):
    provider, yahoo, calendars = market(info_overrides=overrides)
    row = provider.fetch(MEMBER, CLOSED, calendars)
    assert row.market_cap is None and row.quote is None and "NA" in row.note
    assert not yahoo.calls


@pytest.mark.parametrize("value", [None, 0, -5, float("nan"), float("inf"), True, "12000000"])
def test_missing_or_invalid_cap_does_not_hide_valid_quotes(value):
    provider, _, calendars = market(info_overrides={"marketCap": value})
    row = provider.fetch(MEMBER, CLOSED, calendars)
    assert row.market_cap is None and row.percent("Heute") is not None


def test_conflicting_history_metadata_rejects_the_entire_company_value():
    provider, _, calendars = market(history_overrides={"currency": "USD"})
    row = provider.fetch(MEMBER, CLOSED, calendars)
    assert row.market_cap is None and row.percent("Heute") is None
    assert "widersprechen" in row.note


def test_unsupported_exchange_shows_cap_but_does_not_invent_calendar():
    provider, yahoo, calendars = market(info_overrides={"exchange": "OTHER"})
    row = provider.fetch(MEMBER, CLOSED, calendars)
    assert row.market_cap is not None and row.quote is None
    assert "wird noch angebunden" in row.note and not yahoo.calls


# (invented constituent, Yahoo symbol, exchangeName, currency, exchange time zone)
TOKYO = ("Synthetische Tokio KK", "1234.T", "JPX", "JPY", "Asia/Tokyo")
HONG_KONG = ("Synthetische Hongkong Ltd", "0123.HK", "HKG", "HKD", "Asia/Hong_Kong")
ASIA_RUNNING = datetime(2026, 10, 28, 2, 0, tzinfo=UTC)  # 11:00 JST, 10:00 HKT


def asian_market(listing, now, **info_overrides):
    _, symbol, exchange, currency, timezone = listing
    calendars = venue_calendars(now.date())
    yahoo = FakeYahoo(calendars, lambda: now)
    yahoo.add(symbol, exchange, currency, exchangeTimezoneName=timezone)

    class Ticker:
        def __init__(self, requested):
            self.inner = yahoo.factory(requested)

        def get_info(self):
            return {
                "symbol": symbol, "exchange": exchange, "currency": currency, "quoteType": "EQUITY",
                "exchangeTimezoneName": timezone, "marketCap": 5_000_000_000_000, **info_overrides,
            }

        def history(self, **kwargs):
            return self.inner.history(**kwargs)

        def get_history_metadata(self):
            return self.inner.get_history_metadata()

    return IndexMarketData(Ticker), yahoo, calendars


@pytest.mark.parametrize(
    ("listing", "now", "market_open"),
    [
        (TOKYO, CLOSED, False),
        (HONG_KONG, CLOSED, False),
        (TOKYO, ASIA_RUNNING, True),
        (HONG_KONG, ASIA_RUNNING, True),
        (TOKYO, datetime(2026, 10, 28, 3, 0, tzinfo=UTC), False),  # 12:00 JST, midday break
        (HONG_KONG, datetime(2026, 10, 28, 4, 30, tzinfo=UTC), False),  # 12:30 HKT, midday break
    ],
)
def test_asian_constituent_gets_periods_and_cap_in_its_currency(listing, now, market_open):
    name, symbol, _, currency, _ = listing
    provider, yahoo, calendars = asian_market(listing, now)
    row = provider.fetch(Constituent(name, symbol), now, calendars)
    assert row.market_cap == Decimal(5_000_000_000_000) and row.currency == currency
    assert row.note is None and row.quote is not None
    assert all(value.percent is not None for value in row.quote.periods)
    assert row.quote.market_open is market_open
    # Within the session, including its midday break, today's price is the live quote.
    in_session = now != CLOSED
    expected = Decimal("111.11") if in_session else Decimal(str(close_of(now.date())))
    assert row.quote.price == expected
    assert len(yahoo.quote_calls(symbol)) == (1 if in_session else 0)


@pytest.mark.parametrize(("listing", "currency"), [(HONG_KONG, "USD"), (TOKYO, "HKD")])
def test_asian_constituent_in_a_foreign_currency_is_rejected(listing, currency):
    name, symbol, *_ = listing
    provider, yahoo, calendars = asian_market(listing, CLOSED, currency=currency)
    row = provider.fetch(Constituent(name, symbol), CLOSED, calendars)
    assert row.market_cap is None and row.quote is None
    assert row.note == "NA · Yahoo-Zuordnung nicht bestätigt" and not yahoo.calls


class Source:
    def __init__(self):
        self.reads, self.fail = [], False

    def list_indices(self):
        return ("DAX", "MDAX")

    def read(self, name):
        self.reads.append(name)
        if self.fail:
            raise IndexSourceError("Index-Daten nicht verfügbar")
        return (MEMBER,)


class Market:
    def __init__(self):
        self.calls = []

    def fetch(self, member, now, calendars):
        self.calls.append(member)
        return IndexRow(member, market_cap=Decimal(500), currency="EUR")


def test_loading_is_lazy_per_index_and_refresh_failure_keeps_atomic_previous_stand():
    source, provider = Source(), Market()
    now = [CLOSED]
    loader = IndicesLoader(source, provider, clock=lambda: now[0])
    assert loader.list_indices() == ("DAX", "MDAX") and not provider.calls
    dax = loader.load("DAX")
    assert loader.load("DAX") is dax and source.reads == ["DAX"]
    loader.load("MDAX")
    source.fail = True
    failed = loader.load("DAX", refresh=True)
    assert failed.rows is dax.rows and failed.fetched_at == CLOSED
    assert failed.warning and failed.available
    now[0] += timedelta(days=1)
    assert loader.load("DAX").warning
    fresh_loader = IndicesLoader(source, provider, clock=lambda: now[0])
    assert not fresh_loader.load("DAX").available
    source.fail = False
    assert loader.load("DAX", refresh=True).fetched_at == now[0]


def test_missing_rows_skip_provider_and_do_not_expose_transport_errors():
    calls = []
    def broken(symbol):
        calls.append(symbol)
        raise RuntimeError(SECRET)
    provider = IndexMarketData(broken)
    calendars = venue_calendars(CLOSED.date())
    assert SECRET not in provider.fetch(MEMBER, CLOSED, calendars).note
    missing = Constituent("Ohne Zuordnung", None, "NA · Ticker fehlt")
    duplicate = replace(MEMBER, note="NA · doppelt")
    assert provider.fetch(missing, CLOSED, calendars).market_cap is None
    assert provider.fetch(duplicate, CLOSED, calendars).market_cap is None
    assert calls == [MEMBER.symbol]


def test_history_completer_restores_index_member_close_and_counts_in_breadth():
    """#530 AC2: index member restores Oct 27 close 102 so Heute is 2 % and counted in breadth."""
    from portfolio_dashboard.backend.live_data import complete_listing_history
    from portfolio_dashboard.models import QuoteUnit

    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 10, 28, 9, 40, tzinfo=berlin)
    oct_26, oct_27 = date(2026, 10, 26), date(2026, 10, 27)
    calendars = venue_calendars(now.date())
    yahoo = FakeYahoo(calendars, lambda: now)
    yahoo.add("SYN.DE", "GER", "EUR", quote=104.04)
    yahoo.empty_closes.add(oct_27)

    class Ticker:
        def __init__(self, symbol):
            self.inner = yahoo.factory(symbol)

        def get_info(self):
            return {
                "symbol": "SYN.DE", "exchange": "GER", "currency": "EUR",
                "quoteType": "EQUITY", "exchangeTimezoneName": "Europe/Berlin",
                "marketCap": 12_000_000_000,
            }

        def history(self, **kwargs):
            frame = self.inner.history(**kwargs).copy()
            for index in frame.index:
                if index.date() == oct_26:
                    frame.loc[index, "Close"] = 100.0
            return frame

        def get_history_metadata(self):
            return self.inner.get_history_metadata()

    key = ("GER", "SYN.DE", QuoteUnit("EUR", Decimal(1)))
    stored = {key: {oct_26: Decimal("100"), oct_27: Decimal("102")}}

    without_row = IndexMarketData(Ticker, clock=lambda: now).fetch(MEMBER, now, calendars)
    assert without_row.percent("Heute") is None
    assert without_row.quote.period("Heute").reason == "missing_reference_close"
    assert index_period_kpis(IndexBundle("Demo", (without_row,), now), "Heute").quoted == 0

    with_row = IndexMarketData(
        Ticker,
        clock=lambda: now,
        history_completer=lambda k, tz, h, cal: complete_listing_history(k, tz, h, stored, cal),
    ).fetch(MEMBER, now, calendars)
    assert with_row.percent("Heute") == Decimal("2")
    assert with_row.quote.period("Heute").reason is None
    kpis = index_period_kpis(IndexBundle("Demo", (with_row,), now), "Heute")
    assert kpis.quoted == 1 and kpis.winner.percent == Decimal("2")
