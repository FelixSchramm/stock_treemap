"""Journal tables and batch reader (ADR 0012) with synthetic rows only."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from requests.exceptions import Timeout

from portfolio_dashboard.config import SourceConfig, SourceKind
from portfolio_dashboard.instruments import EquityForm, resolve_listing
from portfolio_dashboard.local_source import DEPOT_VENUES, US_VENUE_HOURS
from portfolio_dashboard.models import (
    CostBasisStatus,
    InstrumentType,
    SnapshotStatus,
    ValueStatus,
)
from portfolio_dashboard.portfolio_risk import Leverage
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    LEVERAGE_COLUMNS,
    LEVERAGE_RANGE,
    PRICE_COLUMNS,
    TABLE_RANGES,
    TRANSACTION_COLUMNS,
    InstrumentRecord,
    TableSchemaError,
    build_portfolio,
    parse_day,
    parse_leverage,
    parse_tables,
    verified_listings,
)
from portfolio_dashboard.sheets_adapter import JournalSheetsReader, read_leverage

NOW = datetime(2026, 11, 8, 12, tzinfo=UTC)
VENUES = {"GER": "EUR", "FRA": "EUR"}
STOCK, ETF, DERIV, LOOSE = "XX0000000001", "XX0000000002", "XX0000000003", "XX0000000004"


def instruments(*rows):
    return [list(INSTRUMENT_COLUMNS), *rows]


def stock(isin=STOCK, symbol="SYN.DE", venue="GER", currency="EUR", verified=46334, form="share"):
    return [isin, "Synthetik AG", "Aktie", form, "", "", "Tech", "ETR:SYN", symbol, venue,
            currency, verified]


def journal(*rows):
    return [list(TRANSACTION_COLUMNS), *rows]


def buy(txn_id, isin, qty, amount, day=46000, kind="Kauf", ref=""):
    return [txn_id, day, isin, kind, qty, "", "", "", amount, ref, "", ""]


def prices(*rows):
    return [list(PRICE_COLUMNS), *rows]


def portfolio(instrument_rows, transaction_rows, price_rows=()):
    tables = parse_tables(instruments(*instrument_rows), journal(*transaction_rows),
                          prices(*price_rows))
    return build_portfolio(tables, imported_at=NOW, venues=VENUES)


def test_held_stock_gets_listing_cost_basis_and_sheet_fallback():
    result = portfolio(
        [stock()],
        [buy("T1", STOCK, 10, 1000), buy("T2", STOCK, 4, "", kind="Verkauf")[:8] + [500, "", "", ""]],
        [[STOCK, 46330, "123,5"]],
    )
    (position,) = result.snapshot.positions
    assert result.snapshot.status is SnapshotStatus.COMPLETE
    assert position.quantity == 6 and position.name == "Synthetik AG"
    assert position.instrument.instrument_id == STOCK
    assert position.instrument.trading_venue == "GER"
    assert position.instrument.display_ticker == "SYN"
    assert position.cost_basis.status is CostBasisStatus.VERIFIED_REMAINING
    assert position.cost_basis.amount_eur == 600
    assert position.valuation.price == Decimal("123.5")
    assert position.valuation.provenance.observed_at.date() == date(2026, 11, 4)
    (listing,) = result.listings
    assert listing.equity_form is EquityForm.SHARE
    assert listing.instrument.provider_mapping.symbol == "SYN.DE"
    assert resolve_listing(position.instrument, result.listings) == listing


def test_unverified_or_unsupported_listings_give_no_registry_entry():
    for row in (stock(verified=""), stock(venue="JPX", currency="JPY", symbol="SYN.T")):
        result = portfolio([row], [buy("T1", STOCK, 1, 10)])
        assert result.listings == ()
        assert result.snapshot.positions[0].instrument.trading_venue is None


@pytest.mark.parametrize("venue", sorted(US_VENUE_HOURS))
def test_us_listings_in_usd_are_accepted_for_the_depot(venue):
    """AC1 (#456): verified US listings in USD produce one VerifiedListing."""
    tables = parse_tables(
        instruments(stock(symbol="SYN", venue=venue, currency="USD")),
        journal(buy("T1", STOCK, 10, 1000)),
        prices(),
    )
    result = build_portfolio(tables, imported_at=NOW, venues=DEPOT_VENUES)
    (listing,) = result.listings
    assert listing.instrument.trading_venue == venue
    assert listing.instrument.quote_unit.currency == "USD"
    assert listing.instrument.provider_mapping.symbol == "SYN"


def test_us_listing_in_eur_is_rejected_with_incomplete_listing_warning():
    """AC1 (#456): a US venue with currency EUR yields no listing and incomplete_listing."""
    tables = parse_tables(
        instruments(stock(symbol="SYN", venue="NMS", currency="EUR")),
        journal(buy("T1", STOCK, 10, 1000)),
        prices(),
    )
    result = build_portfolio(tables, imported_at=NOW, venues=DEPOT_VENUES)
    assert result.listings == ()
    assert [w.code for w in result.snapshot.warnings] == ["incomplete_listing"]


def test_incomplete_or_duplicate_listings_are_dropped_with_row_warnings():
    result = portfolio([stock(form="")], [])
    assert result.listings == () and result.snapshot.warnings[0].code == "incomplete_listing"
    result = portfolio([stock(), stock(isin=ETF)[:2] + ["ETF", "", "Acc"] + stock()[5:]], [])
    assert result.listings == ()
    assert {w.code for w in result.snapshot.warnings} == {"duplicate_yahoo_symbol"}


def test_etf_needs_share_class_and_derivatives_never_get_listings():
    etf = [ETF, "Synthetik ETF (Acc)", "ETF", "", "Acc", "", "ETF", "", "SYNE.DE", "GER", "EUR", 46334]
    deriv = [DERIV, "Synthetik Long (Open-End)", "Derivat", "", "", STOCK, "", "", "SYNL.DE", "GER",
             "EUR", 46334]
    result = portfolio([etf, deriv], [])
    assert [listing.instrument.instrument_type for listing in result.listings] == [InstrumentType.ETF]


@pytest.mark.parametrize("share_class", [None, "", "   "])
def test_direct_etf_listing_warns_for_missing_or_blank_share_class(share_class):
    """Direct ETF records without nonblank share class text yield a row warning."""
    record = InstrumentRecord(
        isin=ETF,
        name="Synthetik ETF",
        instrument_type=InstrumentType.ETF,
        source_row=2,
        share_class=share_class,
        yahoo_symbol="SYNE.DE",
        yahoo_venue="GER",
        currency="EUR",
        verified_on=NOW.date(),
    )

    listings, warnings = verified_listings([record], VENUES)

    assert listings == ()
    (warning,) = warnings
    assert (warning.code, warning.field, warning.source_row) == (
        "incomplete_listing", "instrumente", record.source_row,
    )


def test_zero_holdings_are_skipped_and_missing_price_stays_missing():
    result = portfolio(
        [stock(), [ETF, "Ohne Kurs", "Aktie", "share", "", "", "", "", "", "", "", ""]],
        [buy("T1", STOCK, 1, 10), [*buy("T2", STOCK, 1, "")[:3], "Verkauf", 1, "", "", "", 12, "", "", ""],
         buy("T3", ETF, 2, 20)],
    )
    (position,) = result.snapshot.positions
    assert position.name == "Ohne Kurs"
    assert position.valuation.status is ValueStatus.MISSING


def test_undated_formula_price_has_unknown_time_and_dated_entry_wins():
    result = portfolio([stock()], [buy("T1", STOCK, 1, 10)], [[STOCK, "", 99], [STOCK, 46320, 50]])
    assert result.snapshot.positions[0].valuation.price == 50
    result = portfolio([stock()], [buy("T1", STOCK, 1, 10)], [[STOCK, "", 99], [STOCK, "", ""]])
    valuation = result.snapshot.positions[0].valuation
    assert valuation.price == 99 and valuation.provenance.observed_at is None
    assert valuation.warnings[0].code == "unknown_price_time"


@pytest.mark.parametrize(("cell", "tax", "codes"), [
    ("", None, []),
    (0, Decimal(0), []),
    ("1.234,50 €", Decimal("1234.50"), []),
    ("-5", Decimal(-5), []),
    ("synthetisch", None, ["invalid_tax"]),
])
def test_tax_of_a_sale_is_read_and_a_bad_cell_keeps_the_row(cell, tax, codes):
    sale = ["T2", 46000, STOCK, "Verkauf", 1, "", "", cell, 12, "", "", ""]
    tables = parse_tables(instruments(stock()), journal(buy("T1", STOCK, 2, 20), sale), prices())
    assert [t.tax_eur for t in tables.transactions] == [None, tax]
    assert [w.code for w in tables.warnings] == codes
    assert tables.rejected_rows == 0 and not tables.incomplete


@pytest.mark.parametrize(("cell", "price", "codes"), [
    ("", None, []),
    ("12,50 €", Decimal("12.5"), []),
    (0, Decimal(0), []),
    ("-5", None, ["invalid_trade_price"]),
    ("synthetisch", None, ["invalid_trade_price"]),
])
def test_trade_price_is_read_and_a_bad_cell_keeps_the_row(cell, price, codes):
    row = buy("T1", STOCK, 2, 20)
    row[5] = cell
    tables = parse_tables(instruments(stock()), journal(row), prices())
    assert [t.price_eur for t in tables.transactions] == [price]
    assert [w.code for w in tables.warnings] == codes
    assert tables.rejected_rows == 0 and not tables.incomplete


def test_bad_transaction_row_makes_that_isin_unavailable_and_snapshot_partial():
    result = portfolio(
        [stock(), [ETF, "Andere", "Aktie", "share", "", "", "", "", "", "", "", ""]],
        [buy("T1", STOCK, 1, 10), buy("T2", STOCK, "x", 10), buy("T3", ETF, 1, 10)],
    )
    assert result.snapshot.status is SnapshotStatus.PARTIAL
    assert [p.name for p in result.snapshot.positions] == ["Andere"]
    codes = {w.code for w in result.snapshot.warnings}
    assert {"invalid_transaction", "journal_unavailable"} <= codes


def test_journal_isin_without_instrument_row_is_reported():
    result = portfolio([], [buy("T1", STOCK, 1, 10)])
    assert result.snapshot.status is SnapshotStatus.PARTIAL
    assert result.snapshot.warnings[0].code == "unknown_isin"


def test_invalid_instrument_rows_and_duplicates_are_ignored_without_values_in_warnings():
    result = portfolio([["kein-isin", "Name", "Aktie"] + [""] * 9, stock(), stock()], [])
    codes = [w.code for w in result.snapshot.warnings]
    assert codes == ["invalid_instrument", "duplicate_isin"]
    assert all("kein-isin" not in w.message for w in result.snapshot.warnings)


def test_schema_errors_name_table_and_column():
    with pytest.raises(TableSchemaError, match="transaktionen: Spalte 'art'"):
        parse_tables(instruments(), [["txn_id", "datum", "isin"]], prices())
    with pytest.raises(TableSchemaError, match="Überschriftenzeile"):
        parse_tables([], journal(), prices())


def test_dates_accept_serials_german_and_iso_text():
    assert parse_day(46334) == parse_day("08.11.2026") == parse_day("2026-11-08") == date(2026, 11, 8)
    assert parse_day(True) is None and parse_day("8/11/2026") is None


class Response:
    def __init__(self, payload, status=200):
        self.status_code, self.payload, self.closed = status, payload, False

    def json(self, **kwargs):
        return self.payload

    def close(self):
        self.closed = True


class Session:
    def __init__(self, response):
        self.response, self.calls = response, []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


SOURCE = SourceConfig(SourceKind.GOOGLE_SHEETS, "synthetic-source")


def payload(*tables):
    return {"valueRanges": [{"majorDimension": "ROWS", "values": t} for t in tables]}


def test_reader_issues_one_bounded_batch_get_and_builds_the_depot():
    session = Session(Response(payload(instruments(stock()), journal(buy("T1", STOCK, 2, 20)),
                                       prices())))
    result = JournalSheetsReader(SOURCE, session, VENUES).read(attempted_at=NOW)
    (url, kwargs), = session.calls
    assert "/values:batchGet?" in url and url.count("ranges=") == len(TABLE_RANGES)
    assert kwargs["allow_redirects"] is False and kwargs["verify"] is True
    assert kwargs["params"]["valueRenderOption"] == "UNFORMATTED_VALUE"
    assert result.snapshot.positions[0].quantity == 2 and len(result.listings) == 1
    assert session.response.closed
    # Journal and ledger come from the same request as the holdings.
    assert [t.txn_id for t in result.tables.transactions] == ["T1"]
    assert result.ledger.holdings[STOCK].quantity == 2
    assert STOCK not in repr(result)


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (Response({}, status=403), "sheet_permission_denied"),
        (Response({"valueRanges": []}), "sheet_invalid_response"),
        (Response({"valueRanges": [{"values": [[{"x": 1}]]}] * 3}), "sheet_invalid_response"),
        (Response(payload([["isin"]], journal(), prices())), "sheet_schema_error"),
        (ConnectionError("synthetic-private-detail"), "sheet_transport_error"),
    ],
)
def test_reader_failures_are_neutral(response, code):
    result = JournalSheetsReader(SOURCE, Session(response), VENUES).read(attempted_at=NOW)
    assert result.snapshot.status is SnapshotStatus.FAILED and result.listings == ()
    assert result.tables is None and result.ledger is None
    assert result.snapshot.warnings[0].code == code
    assert "synthetic-private-detail" not in repr(result) + result.snapshot.warnings[0].message


def leverage_row(isin=DERIV, direction="Long", factor=4, bought=125, fx_bought="0,80",
                 price="3,00 €", now=137.5, fx_now=0.8):
    """One row of the optional tab Derivate with an underlying in USD."""
    return [isin, direction, factor, bought, fx_bought, price, now, fx_now]


def test_leverage_rows_convert_the_underlying_to_eur():
    leverage, warnings = parse_leverage([
        list(LEVERAGE_COLUMNS), leverage_row(), [], leverage_row(LOOSE, " short ")])
    assert warnings == ()
    assert leverage[DERIV] == Leverage(False, Decimal(4), Decimal(3), Decimal(100), Decimal(110))
    assert leverage[LOOSE].short is True


@pytest.mark.parametrize("bad", [
    {"isin": "synthetic-secret"}, {"direction": "synthetic-secret"}, {"direction": ""},
    {"factor": 0}, {"factor": -2}, {"bought": "synthetic-secret"}, {"fx_bought": ""},
    {"fx_now": 0}, {"price": None}, {"now": "#N/A"},
])
def test_an_invalid_leverage_row_costs_only_its_product(bad):
    """AC2 (#364): the warning names the row, never the cell."""
    leverage, (warning,) = parse_leverage([
        list(LEVERAGE_COLUMNS), leverage_row(LOOSE), leverage_row(**bad)])
    assert list(leverage) == [LOOSE]
    assert (warning.code, warning.field, warning.source_row) == ("invalid_leverage", "derivate", 3)
    assert "synthetic-secret" not in warning.message


def test_the_first_of_two_leverage_rows_counts():
    leverage, (warning,) = parse_leverage([
        list(LEVERAGE_COLUMNS), leverage_row(factor=4), leverage_row(factor=9)])
    assert leverage[DERIV].factor == 4
    assert (warning.code, warning.source_row) == ("duplicate_isin", 3)


def test_further_columns_between_the_required_ones_are_ignored():
    """The owner's tab ends at N; every required column must be inside the range."""
    headers = ["isin", "name", "basiswert_symbol", "basiswert_waehrung", "basispreis_waehrung",
               "richtung", "hebel_kauf", "basiswert_kauf", "fx_kauf", "kurs_kauf_eur",
               "basiswert_jetzt", "fx_jetzt", "kurs_geschaetzt_eur", "veraenderung_seit_kauf"]
    cells = dict(zip(LEVERAGE_COLUMNS, leverage_row(), strict=True))
    leverage, warnings = parse_leverage([headers, [cells.get(name, "") for name in headers]])
    assert (list(leverage), warnings) == ([DERIV], ())
    last_column = LEVERAGE_RANGE.split(":")[1][0]
    assert ord(last_column) - ord("A") + 1 >= len(headers)


def test_the_leverage_tab_has_its_own_single_request():
    """A missing tab fails a whole batch, so it must not share the journal request."""
    assert not any("Derivate" in cell_range for cell_range in TABLE_RANGES)
    session = Session(Response(payload([list(LEVERAGE_COLUMNS), leverage_row()])))
    result = read_leverage(SOURCE, session, attempted_at=NOW)
    (url, kwargs), = session.calls
    assert url.count("ranges=") == 1 and "Derivate" in url
    assert kwargs["allow_redirects"] is False and kwargs["verify"] is True
    assert (list(result.leverage), result.warnings, result.complete) == ([DERIV], (), True)
    assert session.response.closed and DERIV not in repr(result)


@pytest.mark.parametrize(("response", "code", "complete"), [
    (Response({}, status=400), "leverage_tab_missing", True),
    (Response({}, status=503), "sheet_unavailable", False),
    (Response({}, status=302), "sheet_http_error", False),
    (Response(payload([["isin", "synthetic-secret"]])), "sheet_schema_error", False),
    (Response(payload([])), "sheet_schema_error", False),
    (Response({"valueRanges": []}), "sheet_invalid_response", False),
    (Timeout("synthetic-secret"), "sheet_timeout", False),
])
def test_an_unusable_leverage_tab_gives_one_reason_without_a_row(response, code, complete):
    """AC1 (#364): only a tab that does not exist is a normal state."""
    result = read_leverage(SOURCE, Session(response), attempted_at=NOW)
    warning, = result.warnings
    assert (warning.code, warning.source_row) == (code, None)
    assert result.leverage == {} and result.complete is complete
    assert "synthetic-secret" not in warning.message
