"""Index detail of Märkte: treemap, table rows and KPI block, offline and synthetic."""

from dataclasses import replace
from decimal import Decimal

import pytest
from streamlit.testing.v1 import AppTest
from test_indices import MEMBER, market
from test_watchlist_refresh import CLOSED

from portfolio_dashboard.demo import demo_watchlist_entries
from portfolio_dashboard.index_detail import _percent, build_figure, table_rows
from portfolio_dashboard.indices import Constituent, IndexBundle, IndexRow, money_label
from portfolio_dashboard.watchlist_quotes import PERIODS


def quoted_row(percents, member=MEMBER, cap=Decimal(1000), currency="EUR"):
    """Row whose periods Heute, Woche, Monat, Jahr carry the given percents."""
    quote = demo_watchlist_entries()[0]
    periods = tuple(replace(value, percent=Decimal(number))
                    for value, number in zip(quote.periods, percents))
    return IndexRow(member, replace(quote, periods=periods), cap, currency)


def page(bundle, periods):
    """Script of the AppTest: a period switch above the shared detail block."""
    import streamlit as st

    from portfolio_dashboard import index_detail

    period = st.segmented_control("Zeitraum", periods, default=periods[0], key="p") or periods[0]
    index_detail.render_bundle(bundle, period)


def test_caps_are_never_added_across_currencies_and_missing_rows_stay_in_table():
    rows = (IndexRow(MEMBER, market_cap=Decimal(100), currency="EUR"),
            IndexRow(Constituent("Zweites Beispiel", "SECOND"), market_cap=Decimal(50), currency="USD"),
            IndexRow(Constituent("Noch offen", None)))
    mixed = IndexBundle("DAX", rows, CLOSED)
    assert mixed.total_cap is None and mixed.cap_currency is None
    assert tuple(build_figure(mixed, "Heute").data[0].values) == (1, 1, 1)
    homogeneous = replace(mixed, rows=(rows[0], replace(rows[1], currency="EUR"), rows[2]))
    assert homogeneous.total_cap == 150
    assert tuple(build_figure(homogeneous, "Heute").data[0].values) == (100, 50)
    assert len(table_rows(homogeneous, "Heute")) == 3
    assert table_rows(homogeneous, "Heute")[2]["Marktkapitalisierung"] is None
    assert list(table_rows(homogeneous, "Heute")[0])[1] == "Kursentwicklung (%)"


def test_hover_labels_escape_sheet_html_and_zero_return_remains_a_number():
    provider, _, calendars = market()
    row = provider.fetch(replace(MEMBER, name="<b>Synthetic</b>"), CLOSED, calendars)
    periods = tuple(replace(value, percent=Decimal(0)) for value in row.quote.periods)
    row = replace(row, quote=replace(row.quote, periods=periods))
    bundle = IndexBundle("DAX", (row,), CLOSED)
    chart = build_figure(bundle, "Heute").data[0]
    assert chart.labels == ("&lt;b&gt;Synthetic&lt;/b&gt;",)
    assert chart.customdata[0][1] == "0,00 %"
    assert table_rows(bundle, "Heute")[0]["Kursentwicklung (%)"] == 0


@pytest.mark.parametrize(("value", "expected"), [
    (None, "NA"),
    (Decimal(5), "5,00 EUR"),
    (Decimal(1_500_000), "1,50 Mio. EUR"),
    (Decimal(12_000_000_000), "12,00 Mrd. EUR"),
    (Decimal(2_500_000_000_000), "2,50 Bio. EUR"),
])
def test_money_scales_to_million_billion_trillion_and_never_invents_a_value(value, expected):
    assert money_label(value, "EUR") == expected


@pytest.mark.parametrize(("value", "expected"), [
    (None, "NA"), (Decimal(0), "0,00 %"), (Decimal("1.5"), "+1,50 %"), (Decimal("-3"), "-3,00 %"),
])
def test_percent_is_signed_german_text_and_zero_is_not_missing(value, expected):
    assert _percent(value) == expected


def test_table_rows_name_missing_data_and_share_without_inventing_numbers():
    bare = IndexRow(Constituent("Ohne Kurs", None), note="NA · Ticker fehlt")
    rows = table_rows(IndexBundle("DAX", (quoted_row((5, -3, 0, 20)), bare), CLOSED), "Heute")
    assert rows[0]["Anteil (%)"] == 100 and rows[0]["Status"] == "Yahoo Finance"
    assert rows[0]["Kursentwicklung (%)"] == 5
    assert rows[1]["Kursentwicklung (%)"] is None and rows[1]["Anteil (%)"] is None
    assert rows[1]["Yahoo-Ticker"] == "NA" and rows[1]["Kursstand"] == "NA"
    assert rows[1]["Status"] == "NA · Ticker fehlt · NA für diesen Zeitraum"


def test_block_shows_four_kpis_treemap_and_the_complete_table():
    bundle = IndexBundle("DAX", (quoted_row((5, -3, 0, 20)),), CLOSED)
    app = AppTest.from_function(page, args=(bundle, PERIODS), default_timeout=30).run()
    assert not app.exception
    assert [metric.label for metric in app.metric] == [
        "Marktkapitalisierung", "Größter Gewinner", "Größter Verlierer", "Unternehmen",
    ]
    assert app.metric[0].value == "1000,00 EUR" and app.metric[3].value == "1"
    assert app.dataframe[0].value.columns[1] == "Kursentwicklung (%)"
    assert len(app.get("plotly_chart")) == 1


def test_winner_loser_and_table_change_with_the_selected_period():
    bundle = IndexBundle("DAX", (quoted_row((5, -3, 0, 20)),), CLOSED)
    app = AppTest.from_function(page, args=(bundle, PERIODS), default_timeout=30).run()
    assert app.metric[1].value == "+5,00 %" and app.metric[2].value == "NA"
    assert app.dataframe[0].value["Kursentwicklung (%)"].iloc[0] == 5
    app.segmented_control(key="p").set_value("Woche").run()
    assert app.metric[1].value == "NA" and app.metric[2].value == "-3,00 %"
    assert app.dataframe[0].value["Kursentwicklung (%)"].iloc[0] == -3
    app.segmented_control(key="p").set_value("Monat").run()
    assert app.metric[1].value == "NA" and app.metric[2].value == "NA"
    assert app.dataframe[0].value["Kursentwicklung (%)"].iloc[0] == 0


@pytest.mark.parametrize(("currencies", "weighting", "coverage"), [
    (("EUR", "EUR"), "Kachelgröße: verfügbare Marktkapitalisierung", "2/2 Werte verfügbar"),
    (("EUR", "USD"), "Gleiche Kachelgrößen", "Keine gemeinsame Kapitalisierungswährung verfügbar"),
])
def test_captions_say_how_tiles_are_sized_and_when_currencies_differ(currencies, weighting, coverage):
    rows = tuple(
        quoted_row((1, 1, 1, 1), Constituent(f"Beispiel {number}", f"SYN{number}.DE"), currency=currency)
        for number, currency in enumerate(currencies)
    )
    app = AppTest.from_function(page, args=(IndexBundle("DAX", rows, CLOSED), PERIODS), default_timeout=30).run()
    assert not app.exception
    texts = [caption.value for caption in app.caption]
    assert any(weighting in text for text in texts)
    assert coverage in texts
