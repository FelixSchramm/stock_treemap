"""Offline end-to-end checks of Depot › Rendite and Risiko (#367).

Synthetic journal → nightly steps → exported snapshot → API, one test per page. Only the
Sheet session, the price providers and the later nightly steps are replaced.
"""

from contextlib import closing
from datetime import date, timedelta
from functools import partial
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_backend_daily import (  # noqa: F401  (fixtures)
    DAY,
    DEPOT_SYMBOLS,
    LEVERAGE_ROW,
    NOW,
    _tab,
    series,
    settings,
    sources,
)
from test_sheet_tables import buy, instruments, journal, prices
from test_watchlist_refresh import Response

from portfolio_dashboard import handbook
from portfolio_dashboard.backend import daily, store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.export import export_snapshot
from portfolio_dashboard.backend.performance_prices import COMPARISON_ETFS
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web.server import create_app
from portfolio_dashboard.web.views.depot_performance import (
    NOT_CALCULATED_MESSAGE as PERFORMANCE_NOT_CALCULATED,
)
from portfolio_dashboard.web.views.depot_risk import (
    NOT_CALCULATED_MESSAGE as RISK_NOT_CALCULATED,
)

FIRST_DAY, SALE_DAY = date(2024, 1, 15), date(2025, 6, 2)
DIVIDEND_DAY = date(2024, 5, 13)
STOCK_1, STOCK_2 = "XX0000000011", "XX0000000022"
UNLISTED, PRODUCT = "XX0000000033", "XX0000000044"
REJECTED = "Das Journal enthält abgelehnte Zeilen."


def _sheet_tables(case):
    """Instrumente, Transaktionen and Kurse_manuell of one case.

    The fake depot quotes every listed position at 111.11 EUR.
    """
    listed = [
        [isin, f"Synthetic stock {n}", "Aktie", "share", "", "", "Demo", "", symbol, "GER", "EUR", 46000]
        for n, (isin, symbol) in enumerate(zip((STOCK_1, STOCK_2), DEPOT_SYMBOLS), 1)
    ]
    day = FIRST_DAY.isoformat()
    sale = buy("T3", STOCK_1, 5, 700, SALE_DAY.isoformat(), "Verkauf")
    sale[7] = 50  # booked tax
    rows = [buy("T1", STOCK_1, 10, 1000, day), buy("T2", STOCK_2, 10, 1000, day), sale]
    manual = []
    if case == "estimated":
        listed.append([UNLISTED, "Synthetic unlisted", "Aktie", "share", "", "", "Demo", "", "", "", "", ""])
        rows.append(buy("T4", UNLISTED, 4, 400, day))
        manual.append([UNLISTED, "", 150])
    if case in ("leverage", "no_tab"):
        listed.append(
            [PRODUCT, "Synthetic product", "Derivat", "", "", STOCK_1, "Hebel", "", "", "", "", ""])
        rows.append(buy("T4", PRODUCT, 50, 150, day))
        manual.append([PRODUCT, "", 4])
    if case == "incomplete":
        rows.append(buy("T4", "", 1, 5, day))
    return instruments(*listed), journal(*rows), prices(*manual)


def _closes(step, modulus):
    """Weekly closes from the first purchase on: 100 plus ``week * step`` modulo ``modulus``."""
    weeks = range((DAY - FIRST_DAY).days // 7 + 1)
    return {FIRST_DAY + timedelta(weeks=w): 100 + (w * step) % modulus for w in weeks}


def _run_night(config, sheet, yahoo, monkeypatch, tmp_path, case, step=None):
    """Run the nightly steps on the synthetic Sheet and return a client of the exported snapshot.

    :param case: which Sheet to serve; the tab Derivate exists only for "leverage".
    :param step: a single step to run and export, or None for the whole nightly run.
    """
    transport = sheet()
    _, watchlist, _ = transport.events
    body = {"valueRanges": [
        {"majorDimension": "ROWS", "values": table} for table in _sheet_tables(case)
    ]}
    tab = _tab([PRODUCT, *LEVERAGE_ROW[1:]]) if case == "leverage" else Response({}, 400)
    transport.events = iter((Response(body), watchlist, tab))
    # The ETFs cost 100 on both booking days and 150 on the valuation day.
    for symbol in COMPARISON_ETFS:
        yahoo.add(symbol, _closes(1, 2) | {DAY: 150})
    for size, symbol in enumerate(DEPOT_SYMBOLS, 2):
        dividends = {DIVIDEND_DAY: 2} if symbol == DEPOT_SYMBOLS[0] else {}
        yahoo.add(symbol, _closes(size, 7), dividends=dividends)

    target = tmp_path / "snapshot"
    if step:
        assert main(["daily", step]) == 0
        with closing(store.open_store(config.db_path)) as db:
            export_snapshot(db, target)
    else:
        for name in ("refresh_valuation", "refresh_analysis_data", "refresh_markets"):
            monkeypatch.setattr(daily, name, Mock(return_value=True))
        monkeypatch.setattr(daily, "refresh_analysis_results", Mock())
        run = daily.run_daily(
            config, clock=lambda: NOW, publish=lambda db, *_: export_snapshot(db, target),
            ticker_factory=yahoo.ticker, sleep=lambda _: None,
        )
        # A rejected row makes the run partial; it still stores and publishes the results.
        assert run.status == ("partial" if case == "incomplete" else "ok"), run.error
    return TestClient(create_app(SnapshotSource.from_dir(target), clock=lambda: NOW))


@pytest.fixture
def night(settings, sources, series, monkeypatch, tmp_path):  # noqa: F811
    """A nightly run of one case, as ``night(case, step=None)``."""
    return partial(_run_night, settings, sources[0], series, monkeypatch, tmp_path)


def _kpis(body):
    """Display text per key figure label."""
    return {kpi["label"]: kpi["display"] for kpi in body["kpis"]}


def _linked_sections(client, body):
    """Titles of the served handbook sections the page links to, by a hint line or a term."""
    book = handbook.load()
    served = {section["anchor"] for section in client.get("/api/handbook").json()["sections"]}
    terms = client.get("/api/handbook/terms").json()
    anchors = list(dict.fromkeys(
        [hint["anchor"] for hint in body.get("hints", [])]
        + [terms[kpi["term"]]["detail"] for kpi in body["kpis"] if "term" in kpi]))
    assert set(anchors) <= served
    return [book.section(anchor).title for anchor in anchors]


def _displays(*tables):
    """All cell texts of some tables."""
    return {cell["display"] for table in tables for row in table["rows"] for cell in row}


def _cells(bar_list):
    """All cell texts of one bar list."""
    return {cell["display"] for row in bar_list["rows"] for cell in row["cells"]}


@pytest.mark.parametrize("case", ["complete", "estimated", "incomplete", "no_tab", "no_results"])
def test_rendite_end_to_end(night, case):
    """AC1: Depot › Rendite shows what the journal and the prices give, and names every gap."""
    client = night(case, step="depot-watchlist" if case == "no_results" else None)
    body = client.get("/api/depot/performance").json()
    bestand = client.get("/api/depot").json()

    assert bestand["available"] is True
    if case == "no_results":
        assert body == {"available": False, "message": PERFORMANCE_NOT_CALCULATED}
        assert bestand["total_result"] is None
        return
    assert body["available"] is True
    kpis = _kpis(body)
    if case == "incomplete":
        assert set(kpis.values()) == {"n. v."}
        assert {kpi["reason"] for kpi in body["kpis"]} == {REJECTED}
        assert {row[1]["display"] for row in body["variants"]["table"]["rows"]} == {"n. v."}
        assert body["years"]["table"]["empty"] == f"n. v.: {REJECTED}"
        return
    assert _linked_sections(client, body) == ["3.3 Gesamtergebnis und ETF-Vergleich"]
    total = kpis["Gesamtergebnis seit dem ersten Kauf"]
    assert bestand["total_result"]["display"] == total
    assert "n. v." not in kpis.values()
    estimate = next(note for note in body["notes"] if "Kursreihe" in note)
    if case == "complete":
        # 2.000 bought and 700 sold; 5 units of stock 1 and 10 of stock 2 at 111,11 remain.
        assert total == "+366,65 EUR"
        assert (kpis["Realisiert"], kpis["Offen"]) == ("+200,00 EUR", "+166,65 EUR")
        # The same money buys 20 and sells 7 MSCI World units; 13 are worth 1.950.
        assert kpis["Vorsprung zum MSCI World"] == "-283,35 EUR"
        assert "n. v." not in _displays(
            body["comparison"], body["years"]["table"], body["years"]["etf_table"])
        # Booked tax of the sale and 10 units held on the ex-date times 2 EUR.
        assert [kpi["display"] for kpi in body["variants"]["kpis"]] == ["50,00 EUR", "20,00 EUR"]
        assert estimate == "Keine Kursreihe ist geschätzt."
    else:
        # A position without a listing is estimated: the unlisted stock or the leverage product.
        name, expected = (
            ("Synthetic unlisted", "+566,65 EUR") if case == "estimated"
            else ("Synthetic product", "+416,65 EUR"))
        assert total == expected
        assert estimate.startswith("Geschätzte Kursreihen")
        assert name in estimate


@pytest.mark.parametrize("case", ["complete", "estimated", "incomplete", "no_tab", "no_results"])
def test_risiko_end_to_end(night, case):
    """AC1: Depot › Risiko shows exposure, volatility and lots, and names every gap."""
    client = night(
        "leverage" if case == "complete" else case,
        step="depot-watchlist" if case == "no_results" else None)
    body = client.get("/api/depot/risk").json()

    if case == "no_results":
        assert body == {"available": False, "message": RISK_NOT_CALCULATED}
        return
    assert body["available"] is True
    kpis = _kpis(body)
    if case == "incomplete":
        assert set(kpis.values()) == {"n. v."}
        assert {kpi["reason"] for kpi in body["kpis"]} == {REJECTED}
        assert body["concentration"][0]["empty"] == f"n. v.: {REJECTED}"
        assert body["holdings"] == {"rows": [], "empty": f"n. v.: {REJECTED}"}
        return
    assert _linked_sections(client, body) == ["3.4 Depotrisiko"]
    assert [row["name"] for row in body["holdings"]["rows"]][:2] == [
        "Synthetic stock 1", "Synthetic stock 2"]
    if case == "complete":
        # 50 units bought at 3 EUR with leverage 4, the underlying rose by 10 %.
        assert kpis["Kursrisiko der Hebelprodukte"] == "660,00 EUR"
        assert "n. v." not in kpis.values()
        assert body["leverage"]["notes"] == []
        assert body["contributions"]["rows"]
    elif case == "estimated":
        # The unlisted position is above 10 % of the exposure and has no observed series.
        assert kpis["Schwankung pro Jahr, Depot"] == "n. v."
        assert _cells(body["contributions"]) == {"n. v."}
        assert kpis["Drei größte Basiswerte"] == "100,00 %"
    else:
        assert kpis["Kursrisiko der Hebelprodukte"] == "n. v."
        assert body["leverage"]["notes"] == [
            "Import-Hinweis (leverage_tab_missing): Das Blatt Derivate fehlt."]
        assert body["concentration"][1]["rows"]
