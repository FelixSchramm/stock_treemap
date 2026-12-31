"""Tests for ``GET /api/depot``: parity with Streamlit, periods, live values and "n. v."."""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest
from test_snapshot_source import (
    _build_live_payloads,
    _configure_local_dir,
    _copy_demo_snapshot,
    _rewrite_core,
    _write_live_snapshot,
)

from portfolio_dashboard.backend import codec
from portfolio_dashboard.backend.performance_prices import COMPARISON_ETFS
from portfolio_dashboard.ledger import Lot, Transaction, TransactionKind
from portfolio_dashboard.models import (
    CostBasis,
    CostBasisStatus,
    DataWarning,
    Position,
    SnapshotStatus,
    Valuation,
    ValueStatus,
)
from portfolio_dashboard.performance import DepotPerformance, build_performance
from portfolio_dashboard.portfolio_risk import (
    DepotRisk,
    Leverage,
    ReportDate,
    RiskPosition,
    StressRule,
    build_risk,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.technicals import unavailable_signals
from portfolio_dashboard.treemap import (
    BOTTOM_CANDIDATE_LABEL,
    TECH_RSI,
    TECH_TREND,
    TECHNICALS_NOTE,
    format_eur,
    format_percent,
    technical_reason_label,
)
from portfolio_dashboard.ui import (
    FILTER_CATEGORY_KEY,
    FILTER_TYPE_KEY,
    PERIOD_RADIO_KEY,
    SORT_FIELD_KEY,
)
from portfolio_dashboard.valuations import value_portfolio
from portfolio_dashboard.web.server import create_app
from portfolio_dashboard.web.views.depot import _LINE_TERMS, _line, depot_view
from portfolio_dashboard.web.views.depot_performance import (
    ETFS,
    NOT_CALCULATED_MESSAGE,
    performance_view,
    total_result,
)
from portfolio_dashboard.web.views.depot_risk import (
    NO_LEVERAGE_MESSAGE,
    risk_view,
)
from portfolio_dashboard.web.views.depot_risk import (
    NOT_CALCULATED_MESSAGE as RISK_NOT_CALCULATED_MESSAGE,
)

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"
DAILY_AT = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


def _client(source: SnapshotSource, now: datetime = DAILY_AT + timedelta(hours=1)) -> TestClient:
    """Create a test client for ``source`` with a fixed clock."""
    return TestClient(create_app(source, clock=lambda: now))


def _depot(source: SnapshotSource, period: str) -> dict:
    """Fetch the Depot view model of one period."""
    response = _client(source).get("/api/depot", params={"period": period})
    assert response.status_code == 200, response.text
    return response.json()


def _demo_bundle() -> DashboardBundle:
    """Return the decoded daily depot state of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo()).load()


def _revalued(bundle: DashboardBundle, change: Callable[[Position], Position]) -> DashboardBundle:
    """Apply ``change`` to every position and value the synthetic depot again."""
    snapshot = replace(bundle.snapshot, positions=tuple(map(change, bundle.snapshot.positions)))
    valuation = value_portfolio(snapshot, ())
    return replace(
        bundle, snapshot=snapshot, valuation=valuation, returns=portfolio_returns(valuation),
    )


def _snapshot_dir(tmp_path: Path, change: Callable[[DashboardBundle], DashboardBundle]) -> Path:
    """Copy the demo snapshot and replace its stored depot bundle with a changed one."""
    directory = _copy_demo_snapshot(tmp_path)
    where = "WHERE scope = 'depot' AND key = '' AND name = 'bundle'"

    def mutate(conn):
        """Rewrite the one depot result row."""
        (raw,) = conn.execute(f"SELECT payload FROM results {where}").fetchone()
        bundle = change(codec.decode(DashboardBundle, json.loads(raw)))
        conn.execute(
            f"UPDATE results SET payload = ? {where}", (json.dumps(codec.encode(bundle)),)
        )

    _rewrite_core(directory, mutate)
    return directory


def _without_price(position: Position) -> Position:
    """Remove the price of the second synthetic position."""
    if position.source_row != 2:
        return position
    return replace(
        position,
        valuation=Valuation(None, ValueStatus.MISSING, position.valuation.provenance),
    )


def _by_label(entries: list[dict]) -> dict[str, dict]:
    """Index KPIs or table fields by their German label."""
    return {entry["label"]: entry for entry in entries}


def _cells(node: object) -> Iterator[dict]:
    """Yield every value cell below ``node``."""
    if isinstance(node, dict):
        if "display" in node:
            yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _cells(item)


@pytest.fixture
def demo_app(monkeypatch) -> AppTest:
    """Run the Streamlit demo, which reads the same bundled snapshot."""
    for name in tuple(os.environ):
        if name.startswith("PORTFOLIO_"):
            monkeypatch.delenv(name)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception
    return app


def _shown_metrics(app: AppTest) -> list[tuple]:
    """Return label, value and small line of every Streamlit metric."""
    return [(metric.label, metric.value, metric.delta or None) for metric in app.metric]


def _served_kpis(body: dict) -> list[tuple]:
    """Return the same triple for every KPI of the view model."""
    return [(kpi["label"], kpi["display"], kpi["note"]) for kpi in body["kpis"]]


@pytest.mark.parametrize(
    ("period", "segment"), [("heute", "Heute"), ("woche", "Woche"), ("seit-kauf", "Seit Kauf")]
)
def test_demo_texts_equal_the_streamlit_depot(demo_app, period, segment):
    """AC1: KPIs, captions, filters, table columns and data status read as in Streamlit."""
    demo_app.segmented_control(key=PERIOD_RADIO_KEY).set_value(segment).run()
    body = _depot(SnapshotSource.from_demo(), period)

    depot_value = body["kpis"][0]
    assert depot_value["label"] == "Bewerteter Depotwert"
    assert depot_value["display"] == demo_app.metric[0].value == "2.000,00 EUR"
    assert _served_kpis(body) == _shown_metrics(demo_app)

    filters = body["filters"]
    for name, key in (
        ("instrument_type", FILTER_TYPE_KEY),
        ("category", FILTER_CATEGORY_KEY),
        ("sort", SORT_FIELD_KEY),
    ):
        widget = demo_app.selectbox(key=key)
        assert (filters[name]["label"], filters[name]["options"]) == (widget.label, widget.options)
        assert filters[name]["options"][0] == widget.value

    captions = [caption.value for caption in demo_app.caption]
    assert body["kpi_caption"] in captions
    assert body["coverage_note"] is None or body["coverage_note"] in captions
    assert all(f"• {note}" in captions for note in body["data_status"]["notes"])
    assert all(note in captions for note in body["table_notes"])

    # The browser counts this line over the filtered positions (#334).
    known = [position["above_sma200"] for position in body["positions"] if position["above_sma200"] is not None]
    assert (
        f"{sum(known)} von {len(known)} auswertbaren Positionen über dem SMA200 · "
        f"{len(body['positions']) - len(known)} ohne ausreichende Daten"
    ) in captions

    table = demo_app.dataframe[0].value
    for position in body["positions"]:
        assert [field["label"] for field in position["fields"]] == list(table.columns)
    assert [position["name"] for position in body["positions"]] == list(table["Instrument"])
    fields = _by_label(body["positions"][0]["fields"])
    assert fields["Status"]["display"] == table["Status"].iloc[0]
    assert fields["Referenzdatum"]["display"] == table["Referenzdatum"].iloc[0]


def test_demo_positions_carry_cells_tooltip_and_technical_lines():
    """A position serves its identity, value cells, tile tooltip and detail lines."""
    body = _depot(SnapshotSource.from_demo(), "heute")
    first = body["positions"][0]

    assert (first["id"], first["name"], first["ticker"], first["kind"]) == (
        1, "Demo-Aktie A", "DEMO-A", "Aktie",
    )
    assert first["categories"] == ["Demo"]
    assert first["currency"]["display"] == "EUR"
    assert first["quantity"] == {"display": "10", "value": 10.0, "tone": "neutral"}
    assert first["value_eur"] == {"display": "1.200,00 EUR", "value": 1200.0, "tone": "neutral"}
    assert first["weight"] == {"display": "60,00 %", "value": 60.0, "tone": "neutral"}
    assert first["period"] == {"display": "+1,25 %", "value": 1.25, "tone": "up"}
    assert body["positions"][1]["period"] == {"display": "-0,80 %", "value": -0.8, "tone": "down"}
    assert first["tooltip"][0] == "Demo-Aktie A (DEMO-A)"
    assert "Entwicklung: +1,25 %" in first["tooltip"]
    assert first["tooltip"][-1] == "Über SMA200"
    assert any(line["label"] == "Unterstützungszonen" for line in first["technical_lines"])
    assert body["hide_missing"]["note"] == (
        "0 Positionen (0,00 EUR) ohne Kursentwicklung ausgeblendet"
    )
    assert body["periods"][-1] == {"key": "seit-kauf", "label": "Seit Kauf"}


@pytest.mark.parametrize(
    ("percent", "low", "high"),
    [
        ("-12.34", "-12,34 %", "+12,34 %"),
        ("0.4", "-1,00 %", "+1,00 %"),
        ("72.4", "-50,00 %", "+50,00 %"),
        (None, "-1,00 %", "+1,00 %"),
    ],
)
def test_position_names_the_colour_scale_it_needs(percent, low, high):
    """Both ends follow Streamlit's limits of 1 % and 50 % and are symmetric around zero (#223)."""
    bundle = _demo_bundle()
    today = tuple(
        replace(performance, percent=None if percent is None else Decimal(percent))
        for performance in bundle.course_performances["Heute"]
    )

    scale = depot_view(
        replace(bundle, course_performances={**bundle.course_performances, "Heute": today}),
        "heute",
    )["positions"][0]["scale"]

    assert (scale["low"]["display"], scale["high"]["display"]) == (low, high)
    assert scale["low"]["value"] == -scale["high"]["value"]


def test_default_period_is_today():
    """Without a query parameter the endpoint answers for "Heute"."""
    body = _client(SnapshotSource.from_demo()).get("/api/depot").json()

    assert (body["period"], body["title"]) == ("heute", "Kursentwicklung · Heute")


def test_since_purchase_returns_the_personal_gain_cells(tmp_path):
    """AC2: "seit-kauf" serves gain, return and cost basis of the verified positions."""
    cost = CostBasis(Decimal("1000"), CostBasisStatus.VERIFIED_REMAINING)
    directory = _snapshot_dir(
        tmp_path,
        lambda bundle: _revalued(
            bundle,
            lambda position: replace(position, cost_basis=cost)
            if position.source_row == 1 else position,
        ),
    )

    body = _depot(SnapshotSource.from_dir(directory), "seit-kauf")
    kpis = _by_label(body["kpis"])

    assert kpis["G/V seit Kauf (EUR)"] == {
        "label": "G/V seit Kauf (EUR)", "display": "+200,00 EUR", "value": 200.0,
        "tone": "up", "note": None, "term": "begriff-seit-kauf",
    }
    assert kpis["Rendite seit Kauf (%)"]["term"] == "begriff-seit-kauf"
    assert body["title_term"] == "begriff-seit-kauf"
    assert kpis["Rendite seit Kauf (%)"]["display"] == "+20,00 %"
    assert kpis["Bewerteter Einstand"]["display"] == "1.000,00 EUR"
    assert body["coverage_note"] == (
        "Einstandsvergleich: 1 von 2 Positionen mit vollständigem Einstand."
    )
    assert body["hide_missing"] is None
    first, second = body["positions"]
    assert first["period"] == {"display": "+20,00 %", "value": 20.0, "tone": "up"}
    assert second["period"]["tone"] == "na"
    assert second["period"]["reason"].endswith("Einstand fehlt")


def test_since_purchase_without_cost_basis_names_the_coverage():
    """AC2: the demo has no cost basis, so the personal cells are "n. v." with a reason."""
    gain = _by_label(_depot(SnapshotSource.from_demo(), "seit-kauf")["kpis"])[
        "G/V seit Kauf (EUR)"
    ]

    assert (gain["display"], gain["tone"]) == ("n. v.", "na")
    assert gain["reason"] == "0 von 2 Positionen mit vollständigem Einstand"


@pytest.mark.parametrize(("offset", "live"), [(15, True), (-15, False)])
def test_today_uses_a_live_file_only_when_newer_than_the_daily_state(tmp_path, offset, live):
    """AC2: a newer live file supplies "heute"; an older one and "seit-kauf" stay daily."""
    directory = _copy_demo_snapshot(tmp_path)
    live_at = DAILY_AT + timedelta(minutes=offset)
    coordinator = SnapshotCoordinator(SnapshotSource.from_dir(directory))
    _write_live_snapshot(directory, live_at, _build_live_payloads(coordinator, live_at))
    source = SnapshotSource.from_dir(directory)

    today = _depot(source, "heute")
    since_purchase = _depot(source, "seit-kauf")

    total, value, percent = (
        ("2.100,00 EUR", "1.250,00 EUR", "+9,50 %")
        if live else ("2.000,00 EUR", "1.200,00 EUR", "+1,25 %")
    )
    assert today["kpis"][0]["display"] == total
    assert today["positions"][0]["value_eur"]["display"] == value
    assert today["positions"][0]["period"]["display"] == percent
    assert since_purchase["kpis"][0]["display"] == "2.000,00 EUR"


def test_position_without_price_shows_the_streamlit_reason(tmp_path, monkeypatch):
    """AC3: its cells have tone "na" and the reason of the Streamlit status."""
    directory = _snapshot_dir(tmp_path, lambda bundle: _revalued(bundle, _without_price))
    body = _depot(SnapshotSource.from_dir(directory), "heute")
    _configure_local_dir(monkeypatch, directory)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()
    assert not app.exception

    missing = body["positions"][-1]
    assert missing["name"] == "Demo-Fonds B"
    for name in ("value_eur", "weight"):
        assert (missing[name]["display"], missing[name]["tone"]) == ("n. v.", "na")
        assert missing[name]["reason"] == "Kurs fehlt"
    assert missing["currency"]["reason"] == "Kurs fehlt"
    assert missing["tooltip"] == []  # No tile without a value.
    assert "Demo-Fonds B (DEMO-B): Kurs fehlt" in body["data_status"]["notes"]
    assert "• Demo-Fonds B (DEMO-B): Kurs fehlt" in [caption.value for caption in app.caption]
    assert _served_kpis(body) == _shown_metrics(app)


@pytest.mark.parametrize("period", ["heute", "seit-kauf"])
def test_every_missing_value_carries_a_reason(tmp_path, period):
    """Every "n. v." cell has tone "na" and a German reason."""
    directory = _snapshot_dir(
        tmp_path,
        lambda bundle: replace(
            _revalued(bundle, _without_price),
            course_performances={},
            technical_signals=(unavailable_signals("quote_unavailable"),) * 2,
        ),
    )

    body = _depot(SnapshotSource.from_dir(directory), period)

    missing = [cell for cell in _cells(body) if cell["display"] == "n. v."]
    assert missing
    assert all(cell["tone"] == "na" and cell["reason"] not in ("", "OK") for cell in missing)
    fields = _by_label(body["positions"][0]["fields"])
    assert fields[TECH_TREND]["reason"] == "kein aktueller Kurs"
    assert fields[TECH_RSI]["reason"] == "kein aktueller Kurs"
    assert fields["SMA200"]["reason"] == "kein aktueller Kurs"


def test_weight_without_a_positive_total_names_the_cause():
    """Valued positions of a worthless depot have no share, though their price is known."""
    body = depot_view(
        _revalued(
            _demo_bundle(),
            lambda position: replace(
                position, valuation=replace(position.valuation, price=Decimal(0))
            ),
        ),
        "heute",
    )

    first = body["positions"][0]
    assert first["value_eur"]["display"] == "0,00 EUR"
    assert first["weight"] == {
        "display": "n. v.", "value": None, "tone": "na",
        "reason": "Ohne positiven Gesamtwert gibt es keinen Anteil",
    }


def test_hidden_positions_are_counted_as_in_streamlit(tmp_path, monkeypatch):
    """The switch names number and value of the positions without a course return."""

    def without_second_return(bundle: DashboardBundle) -> DashboardBundle:
        """Remove today's return of the second synthetic position."""
        first, second = bundle.course_performances["Heute"]
        today = (first, replace(second, percent=None))
        return replace(
            bundle, course_performances={**bundle.course_performances, "Heute": today}
        )

    directory = _snapshot_dir(tmp_path, without_second_return)
    note = _depot(SnapshotSource.from_dir(directory), "heute")["hide_missing"]["note"]
    _configure_local_dir(monkeypatch, directory)
    app = AppTest.from_file(str(APP_PATH), default_timeout=30).run()

    assert note == "1 Positionen (800,00 EUR) ohne Kursentwicklung ausgeblendet"
    assert note in [caption.value for caption in app.caption]


def test_every_sort_option_names_a_field_or_the_position_name():
    """The browser finds the sort key of each option without a table of its own."""
    body = _depot(SnapshotSource.from_demo(), "heute")

    labels = {field["label"] for field in body["positions"][0]["fields"]}
    assert set(body["filters"]["sort"]["options"]) - labels == {"Name"}


def test_without_technical_signals_the_technical_columns_are_left_out():
    """Like Streamlit, a bundle without signals shows no technical columns or their note."""
    body = depot_view(replace(_demo_bundle(), technical_signals=()), "heute")
    position = body["positions"][0]

    labels = [field["label"] for field in position["fields"]]
    assert TECH_TREND not in labels and "SMA200" in labels
    assert body["table_notes"] == []
    assert position["technical_lines"] == [
        {
            "label": "SMA200", "term": "begriff-sma200",
            "text": ": n. v. (Kurshistorie nicht verfügbar)",
        },
        {
            "label": "Kursmomentum 12–1 (%)", "term": "begriff-momentum",
            "text": ": n. v. (Kurshistorie nicht verfügbar)",
        },
    ]


def test_every_explained_name_of_the_depot_carries_its_term():
    """#399: figures, columns and technical lines name their term; plain names carry none."""
    body = _depot(SnapshotSource.from_demo(), "heute")
    position = body["positions"][0]
    kpis = _by_label(body["kpis"])

    assert {kpi["label"]: kpi.get("term") for kpi in body["kpis"]} == {
        "Bewerteter Depotwert": "begriff-depotwert",
        "Aktive Positionen": None,
        "Größter Gewinner": "begriff-groesster-gewinner",
        "Größter Verlierer": "begriff-groesster-gewinner",
    }
    # The full name goes into the detail line of the field.
    assert kpis["Größter Gewinner"]["help"] == "Demo-Aktie A"
    assert body["title_term"] == "begriff-kursentwicklung"
    # The method paragraphs are gone; the note that nothing here is advice stays.
    assert body["table_notes"] == [TECHNICALS_NOTE]
    assert "Keine Anlageempfehlung" in TECHNICALS_NOTE
    columns = {
        field["label"]: field["term"].removeprefix("begriff-")
        for field in position["fields"] if "term" in field
    }
    assert columns == {
        "Seit Kauf (%)": "seit-kauf",
        **{f"{period} (%)": "kursentwicklung" for period in ("Jahr", "Monat", "Woche", "Heute")},
        "Trend": "trend",
        "Nächste Unterstützung": "unterstuetzung",
        "Abstand Unterstützung (%)": "unterstuetzung",
        "Stärke": "unterstuetzung",
        "RSI (14)": "rsi",
        "Abstand 52W-Hoch (%)": "hoch-52w",
        "SMA200": "sma200",
        "Kursmomentum 12–1 (%)": "momentum",
        "Anteil am bewerteten Gesamtdepot (%)": "anteil",
        "Datenstand": "datenstand",
        "Referenzdatum": "referenzdatum",
        "Kurszuordnung": "kurszuordnung",
        "Status": "status",
    }
    assert [
        (line["label"], line["term"].removeprefix("begriff-"))
        for line in position["technical_lines"]
    ] == [
        ("SMA200", "sma200"),
        ("Kursmomentum 12–1 (%)", "momentum"),
        ("Trend", "trend"),
        ("Nächste Unterstützung", "unterstuetzung"),
        ("Unterstützungszonen", "unterstuetzung"),
        ("RSI (14)", "rsi"),
        ("Abstand 52W-Hoch", "hoch-52w"),
        ("Kreuzungssignal", "kreuzung"),
        ("Boden-Kandidat", "boden-kandidat"),
    ]


@pytest.mark.parametrize(("line", "label"), [
    (f"{BOTTOM_CANDIDATE_LABEL} (experimentelle Beobachtung): a: b", BOTTOM_CANDIDATE_LABEL),
    ("Boden-Kandidat (experimentelle Beobachtung): n. v. (x)", "Boden-Kandidat"),
    ("Typ: ETF", "Typ"),
    ("Hinweis: Datum: offen", "Hinweis"),
])
def test_a_detail_line_splits_behind_its_name(line, label):
    """#399: label and text are the line of Streamlit; only an explained name has a term."""
    split = _line(line, _LINE_TERMS)

    assert (split["label"], split["label"] + split["text"]) == (label, line)
    assert split.get("term") == _LINE_TERMS.get(label)


def test_uncategorised_position_matches_the_extra_category_option():
    """The browser filters by ``categories``, which mirror the Streamlit options."""
    bundle = _revalued(
        _demo_bundle(),
        lambda position: replace(position, category=None) if position.source_row == 2 else position,
    )

    body = depot_view(bundle, "heute")

    assert body["filters"]["category"]["options"] == ["Alle", "Demo", "Ohne Kategorie"]
    assert [position["categories"] for position in body["positions"]] == [
        ["Demo"], ["Ohne Kategorie"],
    ]


def test_sold_out_positions_and_an_empty_depot_are_not_listed():
    """Only active positions are listed, each with its own values; none is no error."""
    bundle = _demo_bundle()
    sold = _revalued(
        bundle,
        lambda position: replace(position, quantity=Decimal(0))
        if position.source_row == 1 else position,
    )
    empty = replace(sold, snapshot=replace(sold.snapshot, positions=()))
    empty_valuation = value_portfolio(empty.snapshot, ())
    empty = replace(
        empty, valuation=empty_valuation, returns=portfolio_returns(empty_valuation),
        course_performances={}, period_reasons={}, technical_signals=(),
    )
    (only,) = depot_view(sold, "heute")["positions"]
    body = depot_view(empty, "heute")

    assert (only["id"], only["name"], only["period"]["display"]) == (2, "Demo-Fonds B", "-0,80 %")
    assert body["positions"] == []
    assert body["kpis"][0]["display"] == "0,00 EUR"
    assert body["kpis"][2]["reason"] == "Bezugsmenge: 0 von 0 aktiven Positionen mit Kennzahl"


@pytest.mark.parametrize(("percent", "tone"), [("0.001", "neutral"), ("-0.006", "down")])
def test_tone_follows_the_shown_decimals(percent, tone):
    """A value that reads "0,00 %" is neutral; one that reads "-0,01 %" is a loss."""
    bundle = _demo_bundle()
    today = tuple(
        replace(performance, percent=Decimal(percent))
        for performance in bundle.course_performances["Heute"]
    )

    body = depot_view(
        replace(bundle, course_performances={**bundle.course_performances, "Heute": today}),
        "heute",
    )

    assert body["positions"][0]["period"]["tone"] == tone


@pytest.mark.parametrize("period", ["gestern", "", "Heute"])
def test_unknown_period_returns_422_with_a_german_message(period):
    """AC4: only the five period keys are accepted."""
    response = _client(SnapshotSource.from_demo()).get("/api/depot", params={"period": period})

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Unbekannter Zeitraum. Erlaubt sind: heute, woche, monat, jahr, seit-kauf."
    }


def test_without_snapshot_the_view_is_unavailable_with_the_reason(tmp_path):
    """A missing snapshot answers with the German banner message instead of positions."""
    body = _depot(SnapshotSource.from_dir(tmp_path), "heute")

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def test_failed_holdings_are_unavailable():
    """A failed import shows no empty depot but the reason, as Streamlit does."""
    bundle = _demo_bundle()
    snapshot = replace(
        bundle.snapshot, status=SnapshotStatus.FAILED, positions=(),
        warnings=(DataWarning("synthetic_failure", "Synthetic failure."),),
    )
    failed = replace(bundle, snapshot=snapshot)

    assert depot_view(failed, "heute") == {
        "available": False,
        "message": "Daten nicht verfügbar: Keine gültigen Depotdaten vorhanden.",
    }


def test_kept_previous_state_is_announced():
    """The message of a failed refresh that kept the previous state is passed on."""
    message = "Aktualisierung fehlgeschlagen – synthetischer Hinweis"
    bundle = replace(_demo_bundle(), using_cached_stand=True, status_message=message)

    assert depot_view(bundle, "heute")["message"] == message


def test_unknown_reason_code_is_never_shown_raw():
    """A new reason code reads as a German fallback, not as its identifier."""
    assert technical_reason_label("something_new") == "Grund nicht verfügbar"
    assert technical_reason_label("stale_quote") == "Kurs/Historie veraltet"


def _stored_performance() -> DepotPerformance:
    """Return the decoded performance of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo()).depot_performance()


def _performance_row(tmp_path: Path, statement: str) -> Path:
    """Copy the demo snapshot and run ``statement`` on its stored performance row."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(
        directory,
        lambda db: db.execute(f"{statement} WHERE scope = 'depot' AND name = 'performance'"),
    )
    return directory


def _displays(row: list[dict]) -> list[str]:
    """Return the shown texts of one table row."""
    return [cell["display"] for cell in row]


def test_demo_performance_shows_the_stored_figures_in_all_parts():
    """#362 AC1: key figures, table, charts, variants, years, sales and notes match the result."""
    stored = _stored_performance()
    figures = stored.performance
    response = _client(SnapshotSource.from_demo()).get("/api/depot/performance")
    body = response.json()

    assert response.status_code == 200
    assert (body["available"], body["data_date"]) == (True, "23.10.2026")
    assert "start_note" not in body
    assert body["charts"]["index"]["title"] == "100 Euro seit dem ersten Kauf"
    assert body["years"]["note"] == (
        "Das erste Jahr zählt ab der ersten Buchung, das laufende bis zum 23.10.2026. "
        "Keine Rendite ist auf ein Jahr hochgerechnet."
    )
    msci, *_ = figures.comparisons
    assert [(kpi["label"], kpi["display"]) for kpi in body["kpis"]] == [
        ("Gesamtergebnis seit dem ersten Kauf", "+510,00 EUR"),
        ("Vorsprung zum MSCI World", format_eur(msci.lead_eur.value, signed=True)),
        ("Geldgewichtete Rendite pro Jahr", format_percent(figures.xirr_percent.value)),
        ("Zeitgewichtet, Depot", format_percent(figures.twr.total_percent.value)),
        ("Zeitgewichtet, MSCI World", format_percent(msci.twr.total_percent.value)),
        ("Realisiert", "+30,00 EUR"),
        ("Offen", "+480,00 EUR"),
    ]
    # #397 AC1: every tile at the top names its term; the two time-weighted ones share one.
    assert [kpi["term"] for kpi in body["kpis"]] == [
        f"begriff-{name}" for name in (
            "gesamtergebnis", "vorsprung", "geldgewichtet", "zeitgewichtet", "zeitgewichtet",
            "realisiert", "offen",
        )
    ]
    # #398 AC3: the other figures of the scope name their term, the sales tiles do not.
    assert [kpi["term"] for kpi in body["variants"]["kpis"]] == [
        "begriff-steuern", "begriff-dividenden-geschaetzt"]
    assert not any("term" in kpi for kpi in body["sales"]["kpis"])
    assert "hints" not in body
    assert body["comparison"]["terms"] == {
        "Endwert": "begriff-endwert",
        "Gewinn": "begriff-gewinn",
        "Geldgewichtet pro Jahr": "begriff-geldgewichtet",
        "Zeitgewichtet gesamt": "begriff-zeitgewichtet",
        "Zeitgewichtet pro Jahr": "begriff-zeitgewichtet-jahr",
    }
    assert body["variants"]["table"]["terms"] == {
        "Gewinn": "begriff-gewinn", "Geldgewichtet pro Jahr": "begriff-geldgewichtet"}
    # A year is not annualised, so its money-weighted return has its own term.
    assert body["years"]["table"]["terms"] == {
        "Nettokäufe": "begriff-nettokaeufe",
        "Gewinn": "begriff-gewinn",
        "Realisiert": "begriff-realisiert",
        "Steuern": "begriff-steuern",
        "Geldgewichtet": "begriff-geldgewichtet-kalenderjahr",
        "Zeitgewichtet": "begriff-zeitgewichtet",
    }
    assert not any("terms" in table for table in [body["years"]["etf_table"], *body["sales"]["tables"]])
    # Every named column exists, or its mark would silently be missing.
    for table in (body["comparison"], body["variants"]["table"], body["years"]["table"]):
        assert set(table["terms"]) <= set(table["columns"])
    charts = body["charts"]
    assert [chart["term"] for chart in (*charts["euro"], charts["index"])] == [
        None, "begriff-nettokaeufe", "begriff-zeitgewichtet"]
    assert tuple(ETFS) == COMPARISON_ETFS
    rows = body["comparison"]["rows"]
    assert [row[0]["display"] for row in rows] == [
        "Depot", "MSCI World", "FTSE All-World", "S&P 500", "Nasdaq 100", "DAX",
    ]
    assert _displays(rows[1]) == [
        "MSCI World", format_eur(msci.value_eur.value),
        format_eur(msci.gain_eur.value, signed=True), format_percent(msci.xirr_percent.value),
        format_percent(msci.twr.total_percent.value), format_percent(msci.twr.annual_percent.value),
    ]

    charts = body["charts"]
    assert charts["etf"]["options"] == ["Nasdaq 100", "FTSE All-World", "S&P 500", "DAX"]
    assert [entry["from"] for entry in charts["ranges"]] == [None, "2023-10-24", "2025-10-23"]
    value, gain = (chart["panel"] for chart in charts["euro"])
    expected = [
        ("Depot", "categorical:0", None),
        ("MSCI World", "categorical:1", None),
        ("FTSE All-World", "categorical:2", "FTSE All-World"),
        ("S&P 500", "categorical:3", "S&P 500"),
        ("Nasdaq 100", "categorical:4", "Nasdaq 100"),
        ("DAX", "categorical:5", "DAX"),
        ("Nettokäufe", "secondary", None),
    ]
    for panel in (value, gain):
        assert [(s["name"], s["color"], s.get("option")) for s in panel["series"]] == expected
        assert panel["series"][-1]["dash"] == "dash"
        assert [o["x"] for o in panel["overlays"]] == [
            trade.day.isoformat() for trade in figures.largest_trades
        ]
    assert value["series"][0]["text"][-1] == "2.000,00 EUR"
    assert gain["series"][0]["text"][-1] == "+510,00 EUR"
    # All demo curves cover the same days, so the answer names them once.
    assert charts["days"] == [[point.day.isoformat() for point in figures.curve]]
    assert {s["x"] for panel in (value, gain, charts["index"]["panel"]) for s in panel["series"]} == {0}
    assert value["series"][0]["y"] == [float(round(point.value_eur, 2)) for point in figures.curve]
    assert value["overlays"][0]["y"] in value["series"][0]["y"]
    assert value["overlays"][0]["text"] == "Nettokauf 540,00 EUR"
    index = charts["index"]["panel"]["series"]
    assert [s["name"] for s in index] == [name for name, *_ in expected[:-1]]
    assert index[0]["y"][-1] == float(round(figures.twr.index[-1].level_eur, 2))

    assert [_displays(row)[:2] for row in body["variants"]["table"]["rows"]] == [
        ["Vor Steuern, ohne Dividenden", "+510,00 EUR"],
        ["Nach gebuchten Steuern", "+467,80 EUR"],
        ["Mit geschätzten Dividenden", "+555,60 EUR"],
    ]
    assert [kpi["display"] for kpi in body["variants"]["kpis"]] == ["42,20 EUR", "45,60 EUR"]
    years = body["years"]
    assert [row[0]["display"] for row in years["table"]["rows"]] == ["2023", "2024", "2025", "2026"]
    assert _displays(years["table"]["rows"][2])[:5] == [
        "2025", "-640,00 EUR", "+179,46 EUR", "+180,00 EUR", "42,20 EUR",
    ]
    assert years["etf_table"]["columns"] == ["Jahr", "Depot", *(name for name, _ in ETFS.values())]
    assert years["etf_table"]["rows"][0][2]["display"] == "+23,79 %"
    sales = body["sales"]
    assert [(k["label"], k["display"], k["note"]) for k in sales["kpis"]] == [
        ("Gewinne", "+180,00 EUR", "Verkäufe: 2"), ("Verluste", "-150,00 EUR", "Verkäufe: 1"),
    ]
    best, weakest = sales["tables"]
    assert (best["label"], _displays(best["rows"][0])) == (
        "Fünf beste Werte", ["Demo-Zertifikat D", "+120,00 EUR"])
    assert _displays(weakest["rows"][0]) == ["Demo-Aktie C", "-150,00 EUR"]

    notes = " | ".join(body["notes"])
    for text in (
        "Stand 23.10.2026", "Geschätzte Kursreihen", "Demo-Zertifikat D", "17,63 %.",
        "Dividenden sind geschätzt", "Alle Verkäufe haben einen Steuereintrag.",
        "Tage mit wenig Kapital",
    ):
        assert text in notes


def test_missing_figures_show_their_german_reason_and_the_notes_name_the_gaps():
    """#362 AC5: an ETF without a series, a sale without a tax entry and an ISIN without a name."""
    stored = _stored_performance()
    reason = "Die Kursreihe endet zu früh."
    bookings = (
        (1, date(2026, 1, 2), TransactionKind.BUY, 4, "400", None),
        (2, date(2026, 3, 6), TransactionKind.SALE, 2, "220", None),
    )
    performance = build_performance(
        [
            Transaction(
                f"S{row}", day, "XXDEMO000011", kind, Decimal(units), row,
                amount_eur=Decimal(amount), tax_eur=tax,
            )
            for row, day, kind, units, amount, tax in bookings
        ],
        as_of=date(2026, 3, 13),
        values={"XXDEMO000011": Decimal("240")},
        closes={"XXDEMO000011": {date(2026, 1, 2): Decimal(100), date(2026, 3, 6): Decimal(110)}},
        etf_closes={symbol: {} for symbol in COMPARISON_ETFS},
    )

    body = performance_view(replace(
        stored, performance=performance, names={}, estimated=(),
        missing={"EUNL.DE": reason},
    ))

    lead, xirr, msci = body["kpis"][1], body["kpis"][2], body["kpis"][4]
    for cell in (lead, msci):
        assert (cell["display"], cell["reason"]) == ("n. v.", reason)
    assert msci["note"] == f"pro Jahr n. v.: {reason}"
    assert xirr["reason"] == "Weniger als ein Jahr Historie."
    taxes = body["variants"]["kpis"][0]
    assert taxes["display"] == "n. v."
    assert taxes["reason"]
    assert body["years"]["etf_table"]["rows"][0][2]["reason"] == reason
    assert body["sales"]["tables"][0]["rows"][0][0]["display"] == "XXDEMO000011"
    notes = " | ".join(body["notes"])
    assert "Steuern nicht erfasst bei: XXDEMO000011 (06.03.2026)." in notes
    assert f"Ohne Kursreihe: MSCI World. {reason}" in notes
    assert "Keine Kursreihe ist geschätzt." in notes


def test_euro_charts_say_that_days_without_a_price_are_bridged():
    """#362: a sold instrument without a series leaves a gap the line would hide."""
    first, bought, sold, last = (
        date(2025, 1, 3), date(2025, 2, 7), date(2025, 8, 1), date(2026, 3, 6))
    closes = {first + timedelta(weeks=week): Decimal(100 + week) for week in range(62)}
    performance = build_performance(
        [
            Transaction(
                f"S{row}", day, isin, kind, Decimal(1), row, amount_eur=Decimal(100), tax_eur=tax)
            for row, (day, isin, kind, tax) in enumerate((
                (first, "XXDEMO000011", TransactionKind.BUY, None),
                (bought, "XXDEMO000029", TransactionKind.BUY, None),
                (sold, "XXDEMO000029", TransactionKind.SALE, Decimal(0)),
            ), 1)
        ],
        as_of=last, values={"XXDEMO000011": Decimal(161)}, closes={"XXDEMO000011": closes},
        etf_closes={symbol: closes for symbol in COMPARISON_ETFS},
    )

    charts = performance_view(replace(_stored_performance(), performance=performance))["charts"]

    for chart in charts["euro"]:
        days = charts["days"][chart["panel"]["series"][0]["x"]]
        assert days[-1] == "2026-03-06"
        assert not [day for day in days if "2025-02-07" <= day < "2025-08-01"]
        assert "überbrückt" in chart["note"]
    demo = performance_view(_stored_performance())["charts"]["euro"]
    assert [chart["note"] for chart in demo] == [None, None]


def test_faulty_journal_leaves_only_reasons():
    """#362 AC5: with rejected rows every figure, table and chart says why, and nothing raises."""
    stored = _stored_performance()
    reason = "Das Journal enthält abgelehnte Zeilen."
    performance = build_performance(
        (), as_of=date(2026, 10, 23), values={}, closes={},
        etf_closes={symbol: {} for symbol in COMPARISON_ETFS}, rejected_rows=1,
    )

    body = performance_view(replace(stored, performance=performance, estimated=()))

    assert {(k["display"], k["reason"]) for k in body["kpis"]} == {("n. v.", reason)}
    assert body["years"]["table"]["rows"] == []
    assert body["years"]["table"]["empty"] == f"n. v.: {reason}"
    assert body["sales"] == {"kpis": [], "tables": [], "note": f"n. v.: {reason}"}
    value = body["charts"]["euro"][0]
    assert body["charts"]["days"] == [()]
    assert all(series["y"] == [] for series in value["panel"]["series"])
    assert value["panel"]["overlays"] == []
    assert reason in value["note"]
    assert "Alle Verkäufe haben einen Steuereintrag." not in body["notes"]


def test_performance_view_names_the_start_day_and_explains_the_opening_holding():
    """#597 AC1-AC3, AC5: with start set, headings, notes and Bestand line name it."""
    stored = replace(_stored_performance(), start=date(2024, 6, 3))
    body = performance_view(stored)

    assert body["kpis"][0]["label"] == "Gesamtergebnis seit 03.06.2024"
    assert total_result(stored)["label"] == "Gesamtergebnis seit 03.06.2024"
    assert body["charts"]["index"]["title"] == "100 Euro seit 03.06.2024"
    assert body["charts"]["index"]["panel"]["label"] == "100 Euro seit 03.06.2024"
    assert body["start_note"] == (
        "Ab 03.06.2024: frühere Käufe und Verkäufe zählen nicht, "
        "bereits gehaltene Stücke gehen mit ihrem Wert zu diesem Tag ein."
    )
    assert body["years"]["note"] == (
        "Das erste Jahr zählt ab dem 03.06.2024, das laufende bis zum 23.10.2026. "
        "Keine Rendite ist auf ein Jahr hochgerechnet."
    )
    serialized = json.dumps(body, ensure_ascii=False)
    assert "ersten Kauf" not in serialized
    assert "ersten Buchung" not in serialized


def test_bestand_names_the_total_result_of_the_stored_run():
    """#362: the line below the key figures, the same for every Zeitraum."""
    line = {
        "label": "Gesamtergebnis seit dem ersten Kauf", "note": "Stand 23.10.2026",
        "display": "+510,00 EUR", "value": 510.0, "tone": "up",
    }

    assert _depot(SnapshotSource.from_demo(), "heute")["total_result"] == line
    assert _depot(SnapshotSource.from_demo(), "seit-kauf")["total_result"] == line


@pytest.mark.parametrize(("statement", "message"), [
    ("DELETE FROM results", NOT_CALCULATED_MESSAGE),
    ("UPDATE results SET payload = '{}'", SNAPSHOT_UNAVAILABLE_MESSAGE),
])
def test_without_usable_performance_rendite_says_why_and_bestand_omits_the_line(
    tmp_path, statement, message
):
    """#362 AC4: no stored or a broken result is no 500 and leaves Bestand usable."""
    source = SnapshotSource.from_dir(_performance_row(tmp_path, statement))
    response = _client(source).get("/api/depot/performance")
    bestand = _depot(source, "heute")

    assert response.status_code == 200
    assert response.json() == {"available": False, "message": message}
    assert "noch nicht berechnet, nächster Tageslauf" in NOT_CALCULATED_MESSAGE
    assert bestand["available"] is True
    assert bestand["total_result"] is None
    assert bestand["positions"]


def test_the_stored_performance_is_decoded_once_per_snapshot_version():
    """Bestand asks on every load, so an unchanged snapshot is not decoded again."""
    coordinator = SnapshotCoordinator(SnapshotSource.from_demo())

    assert coordinator.depot_performance() is coordinator.depot_performance()


def _stored_risk() -> DepotRisk:
    """Return the decoded risk of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo()).depot_risk()


def _built_risk(positions: tuple[RiskPosition, ...], **kwargs) -> DepotRisk:
    """Build a risk result of synthetic positions without any price series, unless given."""
    arguments = {"as_of": date(2026, 10, 23), "lots": (), "leverage": {}, "returns": {},
                 "benchmark": {}, **kwargs}
    return DepotRisk(build_risk(positions, **arguments), {}, ())


def test_demo_risk_shows_the_stored_figures_in_all_seven_parts():
    """#365 AC1: every part of the page repeats the stored result, named and formatted."""
    stored = _stored_risk()
    risk = stored.risk
    response = _client(SnapshotSource.from_demo()).get("/api/depot/risk")
    body = response.json()

    def share(figure):
        """Format a percentage without a plus sign."""
        return format_percent(figure.value).lstrip("+")

    assert response.status_code == 200
    assert body["available"] is True
    # #398 AC3, AC5: every tile and both columns of the scope name their term; the handbook line is gone.
    assert [kpi["term"] for kpi in body["kpis"]] == [
        f"begriff-{name}" for name in (
            "basiswerte", "schwankung", "schwankung", "schwankung-ohne-hebel", "schwaechste-woche",
            "kursrisiko-hebel",
        )
    ]
    assert body["leverage"]["table"]["terms"] == {
        "Kursrisiko": "begriff-kursrisiko-hebel",
        "Bei +1 % im Basiswert": "begriff-plus-ein-prozent",
    }
    assert set(body["leverage"]["table"]["terms"]) <= set(body["leverage"]["table"]["columns"])
    assert "terms" not in body["reports"]
    assert "hints" not in body
    assert [(kpi["label"], kpi["display"]) for kpi in body["kpis"]] == [
        ("Drei größte Basiswerte", share(risk.top_three_percent)),
        ("Schwankung pro Jahr, Depot", share(risk.volatility.percent)),
        ("Schwankung pro Jahr, MSCI World", share(risk.volatility.benchmark_percent)),
        ("Schwankung ohne Hebelprodukte", share(risk.volatility.without_leverage_percent)),
        ("Schwächste Woche", format_percent(risk.volatility.worst_week_percent.value)),
        ("Kursrisiko der Hebelprodukte", format_eur(risk.leverage_eur.value)),
    ]
    assert body["kpis"][4]["note"] == "Woche bis 18.07.2026"

    by_underlying, by_category = body["concentration"]
    assert [(row["name"], [c["display"] for c in row["cells"]]) for row in by_underlying["rows"]] == [
        (stored.names[c.key], [format_percent(c.percent).lstrip("+"), format_eur(c.exposure_eur)])
        for c in risk.underlyings
    ]
    assert [row["name"] for row in by_category["rows"]] == ["Demo-Technologie", "Demo-Welt"]
    # Below 100 % of the depot the bar is as long as the share.
    assert [row["bar"] for row in by_underlying["rows"]] == [
        pytest.approx(float(c.percent)) for c in risk.underlyings
    ]

    (product,) = risk.products
    assert [_displays(row) for row in body["leverage"]["table"]["rows"]] == [[
        "Demo-Hebelprodukt E", "Demo-Aktie A", format_eur(product.value_eur),
        format_eur(product.exposure_eur.value), format_eur(product.move_eur.value, signed=True),
    ]]
    assert body["leverage"]["notes"] == []

    assert [_displays(case["figures"]) for case in body["stress"]] == [
        [format_eur(case.effect_eur.value, signed=True), format_percent(case.percent.value)]
        for case in risk.stress
    ]
    assert {cell["tone"] for case in body["stress"] for cell in case["figures"]} == {"down"}
    assert [case.rule for case in risk.stress] == list(StressRule)
    assert body["stress"][0]["label"] == "Die zwei größten Basiswerte fallen um 20 %."
    assert [case["affected"] for case in body["stress"]][:3] == [
        "Betroffen: Demo-Aktie A, Demo-Fonds B", "Betroffen: Demo-Technologie",
        "Betroffen: Demo-Hebelprodukt E",
    ]

    assert [(row["name"], row["cells"][0]["display"]) for row in body["contributions"]["rows"]] == [
        (stored.names[one.underlying], share(one.percent))
        for one in risk.volatility.contributions
    ]
    holdings = [
        (row["name"], row["cells"][0]["display"], row["mark"], row["detail"])
        for row in body["holdings"]["rows"]
    ]
    assert holdings[0] == (
        "Demo-Aktie A", "1.386 Tage", "über 24 Monate", "4 Stück, gekauft am 06.01.2023")
    assert holdings[-1] == (
        "Demo-Hebelprodukt E", "168 Tage", None, "50 Stück, gekauft am 08.05.2026")
    assert [detail[-10:] for *_, detail in holdings] == [
        lot.day.strftime("%d.%m.%Y") for lot in risk.lots
    ]
    assert [_displays(row) for row in body["reports"]["rows"]] == [["Demo-Aktie A", "12.11.2026"]]

    disclaimer, reference = body["notes"]
    for text in ("lineare Näherungen", "heutigen Gewichten", "nicht addiert", "Anlageberatung"):
        assert text in disclaimer
    assert "Stand 23.10.2026" in reference and format_eur(risk.value_eur.value) in reference


def test_risk_without_leverage_products_says_so_and_keeps_only_row_notes():
    """#365 AC2: no empty table; the note on a missing tab matters only with products."""
    stored = _built_risk((RiskPosition("XXDEMO000011", Decimal(1), Decimal(100)),))
    warnings = (
        DataWarning("leverage_tab_missing", "Das Blatt Derivate fehlt.", "derivate"),
        DataWarning("unknown_product", "Unbekanntes Produkt.", "derivate", 3),
    )

    body = risk_view(replace(stored, leverage_warnings=warnings))

    assert body["leverage"]["table"]["rows"] == []
    assert body["leverage"]["table"]["empty"] == NO_LEVERAGE_MESSAGE
    assert body["leverage"]["notes"] == ["Import-Hinweis (unknown_product): Zeile 3: Unbekanntes Produkt."]
    lost = body["stress"][4]
    assert (lost["figures"][0]["display"], lost["affected"]) == (
        "0,00 EUR", "Betroffen: keine Position")


def test_risk_figures_without_a_value_show_their_german_reason():
    """#365 AC3: a product without data, no price series, no report date and an unnamed ISIN."""
    stored = _built_risk(
        (
            RiskPosition("XXDEMO000011", Decimal(1), Decimal(100)),
            RiskPosition("XXDEMO000052", Decimal(1), Decimal(50), leveraged=True),
        ),
        leverage_problem="Das Blatt Derivate fehlt.",
    )
    stored = replace(
        stored,
        report_dates=(ReportDate("XXDEMO000011", None, "Keine Berichtstermine gespeichert."),),
        leverage_warnings=(
            DataWarning("leverage_tab_missing", "Das Blatt Derivate fehlt.", "derivate"),),
    )

    body = risk_view(stored)

    volatility = body["kpis"][1:5]
    assert {kpi["display"] for kpi in volatility} == {"n. v."}
    assert all(kpi["reason"] for kpi in volatility)
    exposure = body["kpis"][5]
    assert (exposure["display"], exposure["reason"]) == ("n. v.", "Das Blatt Derivate fehlt.")
    (row,) = body["leverage"]["table"]["rows"]
    assert _displays(row) == ["XXDEMO000052", "nicht angegeben", "50,00 EUR", "n. v.", "n. v."]
    assert row[3]["reason"] == "Das Blatt Derivate fehlt."
    assert len(body["leverage"]["notes"]) == 1
    (contribution, _) = body["contributions"]["rows"]
    assert (contribution["bar"], contribution["cells"][0]["display"]) == (None, "n. v.")
    assert contribution["cells"][0]["reason"]
    # A case nothing qualifies for has no affected names, only its reason.
    third = body["stress"][2]
    (figure,) = third["figures"]
    assert (figure["display"], third["affected"]) == ("n. v.", None)
    assert figure["reason"].startswith("Keine Position mit mindestens")
    (report,) = body["reports"]["rows"]
    assert (report[1]["display"], report[1]["reason"]) == (
        "n. v.", "Keine Berichtstermine gespeichert.")


def test_faulty_journal_gives_the_risk_page_only_reasons():
    """#365 AC3: nothing reads as "no products", "no purchases" or "no stocks" for a wrong journal."""
    reason = "Das Journal enthält abgelehnte Zeilen."
    stored = _built_risk(
        (RiskPosition("XXDEMO000052", Decimal(1), Decimal(50), leveraged=True),), problem=reason)

    body = risk_view(stored)

    assert {(k["display"], k["reason"]) for k in body["kpis"]} == {("n. v.", reason)}
    for part in (
        *body["concentration"], body["contributions"], body["leverage"]["table"], body["holdings"],
        body["reports"],
    ):
        assert (part["rows"], part["empty"]) == ([], f"n. v.: {reason}")
    assert {(case["figures"][0]["reason"], case["affected"]) for case in body["stress"]} == {
        (reason, None)}
    assert f"n. v.: {reason}" in body["notes"][1]


def test_sold_out_depot_has_no_purchases_or_stocks_instead_of_unknown_ones():
    """#365 AC3: without positions a sound journal knows that its lists are empty."""
    body = risk_view(_built_risk(()))

    assert body["kpis"][0]["reason"] == "Das Depot hat keinen Wert."
    assert [part["empty"] for part in (body["leverage"]["table"], body["holdings"], body["reports"])] == [
        NO_LEVERAGE_MESSAGE, "Keine offenen Käufe.", "Keine offenen Aktien."]


def test_short_exposure_and_damping_contribution_are_marked_in_words():
    """#365 AC4: a negative figure is named, not only coloured or signed; bars stay in bounds."""
    weeks = [date(2026, 4, 4) + timedelta(weeks=week) for week in range(28)]
    swings = {week: Decimal("0.01") if i % 2 else Decimal("-0.01") for i, week in enumerate(weeks)}
    stored = _built_risk(
        (
            RiskPosition("XXDEMO000011", Decimal(1), Decimal(300)),
            RiskPosition(
                "XXDEMO000052", Decimal(1), Decimal(100), None, True, "XXDEMO000029"),
        ),
        lots=(Lot(date(2026, 10, 22), "XXDEMO000011", Decimal("1.5"), Decimal(300)),),
        leverage={"XXDEMO000052": Leverage(
            True, Decimal(5), Decimal(100), Decimal(10), Decimal(10))},
        returns={"XXDEMO000011": swings, "XXDEMO000029": swings},
        benchmark=swings,
    )

    body = risk_view(stored)

    by_underlying, by_category = body["concentration"]
    long, short = by_underlying["rows"]
    assert (long["mark"], short["mark"]) == (None, "netto short")
    assert short["cells"][1]["display"] == "-500,00 EUR"
    # The largest share is above 100 % and fills the width; the others scale with it.
    assert (short["bar"], long["bar"]) == (100.0, 60.0)
    assert by_category["rows"][0]["name"] == "Ohne Kategorie"
    # The short product dominates, so the share A moves against the portfolio.
    assert [row["mark"] for row in body["contributions"]["rows"]] == ["dämpft", None]
    assert body["stress"][1]["affected"] is None
    (lot,) = body["holdings"]["rows"]
    assert (lot["cells"][0]["display"], lot["mark"], lot["detail"]) == (
        "1 Tag", None, "1,5 Stück, gekauft am 22.10.2026")


def test_report_dates_are_listed_soonest_first_and_unknown_ones_last():
    """#365: the next reports lead."""
    stored = replace(_stored_risk(), report_dates=(
        ReportDate("XXDEMO000011", None, "Kein geprüftes Listing."),
        ReportDate("XXDEMO000029", date(2026, 12, 1)),
        ReportDate("XXDEMO000052", date(2026, 11, 1)),
    ))

    assert [row[0]["display"] for row in risk_view(stored)["reports"]["rows"]] == [
        "Demo-Hebelprodukt E", "Demo-Fonds B", "Demo-Aktie A",
    ]


@pytest.mark.parametrize(("statement", "message"), [
    ("DELETE FROM results", RISK_NOT_CALCULATED_MESSAGE),
    ("UPDATE results SET payload = '{}'", SNAPSHOT_UNAVAILABLE_MESSAGE),
])
def test_without_usable_risk_the_page_says_why(tmp_path, statement, message):
    """#365 AC2, AC5: no stored or a broken result is no 500 and leaves Bestand usable."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(
        directory,
        lambda db: db.execute(f"{statement} WHERE scope = 'depot' AND name = 'risk'"),
    )
    source = SnapshotSource.from_dir(directory)

    response = _client(source).get("/api/depot/risk")

    assert response.status_code == 200
    assert response.json() == {"available": False, "message": message}
    assert "noch nicht berechnet, nächster Tageslauf" in RISK_NOT_CALCULATED_MESSAGE
    assert _depot(source, "heute")["positions"]
