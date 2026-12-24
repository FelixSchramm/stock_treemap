"""Tests for ``GET /api/depot``: parity with Streamlit, periods, live values and "n. v."."""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
from portfolio_dashboard.models import (
    CostBasis,
    CostBasisStatus,
    DataWarning,
    Position,
    SnapshotStatus,
    Valuation,
    ValueStatus,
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
    TECH_RSI,
    TECH_TREND,
    TECHNICALS_NOTE,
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
from portfolio_dashboard.web.views.depot import depot_view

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
    assert any(line.startswith("Unterstützungszonen: ") for line in first["technical_lines"])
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
        "tone": "up", "note": None,
    }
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
    assert TECHNICALS_NOTE not in body["table_notes"]
    assert position["technical_lines"] == [
        "SMA200: n. v. (Kurshistorie nicht verfügbar)",
        "Kursmomentum 12–1 (%): n. v. (Kurshistorie nicht verfügbar)",
    ]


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
