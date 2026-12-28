"""Tests for ``GET /api/valuation``, its detail and Fundamental › Innerer Wert of the web app (#236, #237).

The API is checked against the stored overview and the Streamlit demo, which read the same
bundled snapshot. The view runs against real answers, so a field the server does not
deliver fails here.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime
from functools import lru_cache
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from test_dcf import AT, base_report, doc_plan
from test_snapshot_source import _copy_demo_snapshot, _rewrite_core
from test_valuation_ui import expander_labels, metrics, opened
from test_web_depot import _by_label, _cells, _client
from test_web_markets import OPEN_MARKS
from test_web_positions import FIELD, SHEET, _demo_streamlit
from test_web_shell import _run

import portfolio_dashboard.valuation_detail as vd
import portfolio_dashboard.valuation_view as streamlit_view
from portfolio_dashboard import handbook
from portfolio_dashboard.dcf import (
    LIMIT_INVESTMENT_PHASE,
    MODEL_VERSION,
    calculate_scenario,
)
from portfolio_dashboard.intrinsic_models import Scenario
from portfolio_dashboard.price_comparison import ComparisonReason
from portfolio_dashboard.request_client import CONFLICT_TEXT
from portfolio_dashboard.scenarios import SavedScenario
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.valuation_overview import (
    MISSING_DETAIL_MESSAGE,
    MISSING_OVERVIEW_MESSAGE,
    NO_ROWS_NOTE,
    SCOPE_WATCHLIST,
    SHOW_UNVALUED,
    SHOW_VALUED,
    SORT_BY_DISCOUNT,
    SORT_BY_TICKER,
    SORT_DESC,
    build_valuation_trend_matrix,
    coverage,
    sort_rows,
)
from portfolio_dashboard.valuation_snapshot import ValuationDetail, ValuationOverview
from portfolio_dashboard.web.server import (
    FORBIDDEN_MESSAGE,
    UNKNOWN_FILTER_MESSAGE,
    UNKNOWN_STOCK_MESSAGE,
    create_app,
)
from portfolio_dashboard.web.views.valuation import _row, valuation_view
from portfolio_dashboard.web.views.valuation_detail import DEMO_DETAIL_NOTE, detail_view
from portfolio_dashboard.web.views.valuation_editor import KEEP_NOTE, editor_view

# The Streamlit widget of each query parameter of the endpoint.
WIDGETS = {
    "scope": ("radio", streamlit_view.SCOPE_KEY),
    "q": ("text_input", streamlit_view.QUERY_KEY),
    "show": ("selectbox", streamlit_view.SHOW_KEY),
    "sort": ("selectbox", streamlit_view.SORT_FIELD_KEY),
    "order": ("selectbox", streamlit_view.SORT_ORDER_KEY),
}


def _overview() -> ValuationOverview:
    """Return the stored overview of the bundled demo snapshot."""
    return SnapshotCoordinator(SnapshotSource.from_demo(), demo=True).valuation_overview()


@lru_cache
def _answer(query: str = "") -> str:
    """Return the server's answer for the demo snapshot as JSON text."""
    response = _client(SnapshotSource.from_demo()).get(f"/api/valuation?{query}")
    assert response.status_code == 200, response.text
    return response.text


def _body(**params: str) -> dict:
    """Return the demo answer as a mapping of its own, free to change."""
    return json.loads(_answer(urlencode(params)))


# The demo stock with all three scenarios, one without assumptions and one without a report.
VALUED = "DEMO-FUNDAMENTALS-E"
UNASSUMED = "DEMO-FUNDAMENTALS-C"
UNSUPPORTED = "DEMO-FUNDAMENTALS-D"


def _detail_body(identity: str = VALUED) -> dict:
    """Return the server's detail of one demo stock."""
    response = _client(SnapshotSource.from_demo()).get(f"/api/valuation/{identity}")
    assert response.status_code == 200, response.text
    return response.json()


def _stored(identity: str = VALUED) -> tuple:
    """Return the stored overview row and detail of one demo stock."""
    coordinator = SnapshotCoordinator(SnapshotSource.from_demo(), demo=True)
    row = next(row for row in coordinator.valuation_overview().rows if row.detail_key == identity)
    return row, coordinator.valuation_detail(identity)


def _texts(table: dict) -> list[list[str]]:
    """Return the shown texts of one detail table, row by row."""
    return [[label, *(cell["display"] for cell in cells)] for label, *cells in table["rows"]]


def _lines(lines: list[dict]) -> list[str]:
    """Return the sheet lines as they read on the page."""
    return [line["label"] + line["text"] for line in lines]


def _scenarios(body: dict) -> dict[str, dict]:
    """Index the scenarios of a detail answer by their label."""
    return {scenario["label"]: scenario for scenario in body["scenarios"]}


def _with_base(detail: ValuationDetail, **changes) -> ValuationDetail:
    """Change the stored detail of the base scenario."""
    return replace(detail, scenarios=tuple(
        replace(item, **changes) if item.saved.assumptions.scenario is Scenario.BASE else item
        for item in detail.scenarios
    ))


def _displays(row: dict) -> dict[str, str]:
    """Return the table texts of one row by column."""
    return {field["label"]: field["display"] for field in row["fields"]}


@pytest.mark.parametrize("params", [
    {},
    {"scope": SCOPE_WATCHLIST},
    {"q": "us"},
    {"q": "gibt es nicht"},
    {"show": SHOW_UNVALUED, "sort": SORT_BY_TICKER},
    {"show": SHOW_VALUED, "sort": SORT_BY_DISCOUNT, "order": SORT_DESC},
])
def test_api_rows_kpis_and_matrix_show_the_streamlit_texts(monkeypatch, params):
    """AC1: with the demo snapshot both apps show the same rows and KPI texts."""
    body = _body(**params)
    app = opened(_demo_streamlit(monkeypatch))
    for name, value in params.items():
        widget, key = WIDGETS[name]
        getattr(app, widget)(key=key).set_value(value)
        app.run()
    assert not app.exception

    table = app.dataframe[0].value.to_dict("records") if app.dataframe else []
    assert [_displays(row) for row in body["rows"]] == table
    assert {kpi["label"]: kpi["display"] for kpi in body["kpis"]} == metrics(app)

    markdown = [item.value for item in app.markdown]
    matrix = body["matrix"]
    # Without any considered stock both apps show the note instead of the four fields.
    if not matrix["empty_note"]:
        assert all(f"**{cell['title']}**" in markdown for cell in matrix["cells"])
    captions = [caption.value for caption in app.caption]
    matrix_caption = matrix["empty_note"] or matrix["summary"]
    assert {body["table_caption"], *body["kpi_captions"], matrix_caption} <= set(captions)
    labels = expander_labels(app)
    for section in (body["excluded"], body["data_status"]):
        assert f"{section['label']} ({len(section['notes'])})" in labels


def test_default_answer_holds_the_stored_rows_and_the_stored_texts():
    """AC1: rows follow ``sort_rows`` and ``to_display_dict``; details are the rows' lines."""
    body = _body()
    rows = [row for row in sort_rows(_overview().rows) if row.considered]

    assert [_displays(row) for row in body["rows"]] == [row.to_display_dict() for row in rows]
    assert [_lines(row["detail_lines"]) for row in body["rows"]] == [list(row.detail_lines()[1:]) for row in rows]
    assert body["stand"] == "Bewertungsstand: 23.10.2026, 12:00 UTC"
    assert body["demo_note"] and body["empty_note"] is None
    assert body["matrix"]["title_term"] == "begriff-matrix"


def test_a_stock_without_assumptions_says_so():
    """AC2: the status is "Annahmen fehlen", and its missing values name that reason."""
    body = _body()
    row = next(row for row in body["rows"] if row["name"] == "Demo-Aktie US")
    fields = _by_label(row["fields"])

    assert fields["Status"]["display"] == "Annahmen fehlen"
    assert (fields["Basis"]["display"], fields["Basis"]["reason"]) == ("n. v.", "Annahmen fehlen")
    assert any(note.startswith("Demo-Aktie US: Annahmen fehlen – ") for note in body["data_status"]["notes"])


def test_missing_values_carry_a_reason_and_no_value_is_coloured_as_a_signal():
    """Every "n. v." names its cause; a discount is neither gain nor loss."""
    cells = list(_cells(_body()))

    assert {cell["tone"] for cell in cells} == {"neutral", "na"}
    missing = [cell for cell in cells if "n. v." in cell["display"]]
    assert missing and all(cell["reason"] != "Grund nicht verfügbar" for cell in missing)
    empty = _body(q="gibt es nicht")
    assert _by_label(empty["kpis"])["Mit Modellwert"]["reason"] == "Keine Aktie im aktuellen Filter"
    assert _by_label(empty["kpis"])["Mit Modellwert"]["value"] is None


def test_a_target_price_missing_for_the_safety_margin_names_it():
    """A valued row without a safety margin has no target price, for that reason."""
    valued = next(row for row in _overview().rows if row.has_model_value)

    row = _row(replace(valued, base_safety_margin=None, target_label="n. v."))

    assert _by_label(row["fields"])["Zielpreis (Basis)"]["reason"] == "Sicherheitsabschlag im Basisszenario fehlt"


def test_an_overview_without_rows_says_that_there_is_nothing():
    """Neither depot nor Watchlist entries: the Streamlit sentence instead of a table."""
    overview = ValuationOverview((), coverage(()), build_valuation_trend_matrix(()), ())

    body = valuation_view(
        overview, valuation_at=None, demo=False,
        scope="Alle", query="", show="Alle Einträge", sort_by="Name", descending=False,
    )

    assert body["empty_note"] == NO_ROWS_NOTE
    assert body["rows"] == [] and body["demo_note"] is None
    assert body["stand"] == "Bewertungsstand: n. v. – Zeitstempel fehlt im Snapshot."


@pytest.mark.parametrize("name", ["scope", "show", "sort", "order"])
def test_an_unknown_choice_is_rejected(name):
    """Only the offered options filter and sort."""
    response = _client(SnapshotSource.from_demo()).get("/api/valuation", params={name: "x"})

    assert response.status_code == 422
    assert response.json() == {"detail": UNKNOWN_FILTER_MESSAGE}


@pytest.mark.parametrize(("statement", "message"), [
    ("DELETE FROM results WHERE scope = 'valuation'", MISSING_OVERVIEW_MESSAGE),
    ("UPDATE results SET payload = '[]' WHERE scope = 'valuation'", SNAPSHOT_UNAVAILABLE_MESSAGE),
])
def test_a_missing_or_broken_overview_answers_with_its_reason(tmp_path, statement, message):
    """Valuation results not yet published, or unreadable ones."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(statement))

    body = _client(SnapshotSource.from_dir(directory)).get("/api/valuation").json()

    assert body == {"available": False, "message": message}


def test_unusable_snapshot_answers_with_its_reason(tmp_path):
    """Without a snapshot the view gets ``available: false`` and the German message."""
    body = _client(SnapshotSource.from_dir(tmp_path)).get("/api/valuation").json()

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def test_detail_shows_the_stored_base_value_and_the_price_comparison():
    """AC1: value per share and both measures of ``docs/PRICE_COMPARISON.md``, as stored."""
    row, detail = _stored()
    body = _detail_body()
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)

    comparison = body["price_comparison"]
    assert comparison["texts"] == [
        f"Kursvergleich (Basis, gespeicherter Stand): {row.comparison_text} – {row.position_text}",
        "Persönlicher Zielpreis (Basis, gespeichert): 108,12 EUR · Sicherheitsabschlag: 20,00 %",
    ]
    assert "Kurs-Abschlag zum Modellwert +11,21 % (bezogen auf den Modellwert)" in row.comparison_text
    shown = {cells[0]: cells[1:] for cells in _texts(comparison["table"])}
    assert shown["Basis"] == [
        "135,15 EUR", "108,12 EUR", "11,21 % Abschlag", "12,63 % Modellwert über Kurs", "73,89 %",
    ]
    assert shown["Basis"][0] == vd.format_per_share(base.value_per_share, "EUR")
    assert shown["Basis"][2:4] == list(base.comparison_labels)
    assert set(comparison["table"]["terms"]) == set(comparison["table"]["header"][1:])
    assert body["demo_note"] == DEMO_DETAIL_NOTE and body["notice"] is None


def test_detail_shows_history_assumptions_path_and_sensitivity_as_stored():
    """Scope: the tables are the stored ones; the assumptions name their revision."""
    _, detail = _stored()
    body = _detail_body()

    history, bridge = body["history"]["tables"]
    assert [history["header"], *_texts(history)] == [list(detail.history.header), *map(list, detail.history.rows)]
    assert [bridge["header"], *_texts(bridge)] == [list(detail.bridge.header), *map(list, detail.bridge.rows)]
    assert body["history"]["sources"]["notes"] == list(detail.sources)
    assert body["data_notes"]["notes"] == list(detail.data_notes)
    assert body["manual"]["notes"] == [line for _, line in vd.manual_lines(detail.document)]

    scenarios = _scenarios(body)
    assert list(scenarios) == ["Vorsichtig", "Basis", "Optimistisch"]
    assert body["scenario_choice"] == {"label": "Szenario", "default": "Basis"}
    base = scenarios["Basis"]
    stored = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)
    assert base["notices"] == []
    assert base["assumptions"]["lines"][0] == (
        "Revision 1, Annahmenversion demo-assumptions-v1. "
        "Bewertungsstichtag 23.10.2026, bestätigt am 23.10.2026."
    )
    years, rates, terminal = base["assumptions"]["tables"]
    assert _texts(years)[0] == ["EBIT (Mio. EUR)", "160,00", "170,00", "180,00", "190,00", "200,00"]
    assert _texts(rates)[0] == ["WACC (Kapitalkostensatz)", "10,00 %"]
    assert _texts(terminal)[1] == ["Folgejahr: Investitionen (Capex)", "52,64"]

    path = stored.calculation_path
    steps = base["calculation"]["steps"]
    assert [_texts(step["table"]) for step in steps] == [
        [list(row) for row in table.rows] for table in (path.years, path.terminal, path.bridge, path.value_lines)
    ]
    assert steps[1]["note"] == f"Terminalwertanteil am operativen Wert: {path.terminal_share}"
    assert scenarios["Optimistisch"]["calculation"]["steps"][1]["warning"].startswith("Terminalwertdominanz")
    assert base["calculation"]["kpis"][0]["display"] == "135,15 EUR"
    assert base["calculation"]["title_term"] == "begriff-rechenweg"
    assert [kpi["term"] for kpi in base["calculation"]["kpis"]] == [
        "begriff-wert-je-aktie", "begriff-zielpreis", "begriff-terminalwert",
    ]
    assert base["sensitivity"]["title_term"] == "begriff-sensitivitaet"

    sensitivity = base["sensitivity"]
    assert (sensitivity["wacc"]["default"], sensitivity["growth"]["default"]) == (
        "1,00 Prozentpunkte", "0,50 Prozentpunkte",
    )
    assert len(sensitivity["variants"]) == len(stored.sensitivity) == 9
    for shown, variant in zip(sensitivity["variants"], stored.sensitivity, strict=True):
        assert _texts(shown["table"]) == [list(row) for row in variant.view.table.rows]
    assert base["limits"]["lines"] == list(vd.model_limit_lines(stored.limitations))


def test_every_overview_row_with_a_detail_answers_and_explains_missing_values():
    """Every "n. v." of every demo detail names its cause."""
    keys = [row["detail_key"] for row in _body()["rows"] if row["detail_key"]]
    assert {VALUED, UNASSUMED, UNSUPPORTED} <= set(keys)

    for key in keys:
        body = _detail_body(key)
        assert body["available"]
        for cell in _cells(body):
            assert cell["tone"] in {"neutral", "na"}
            if "n. v." in cell["display"]:
                assert cell["reason"] != "Grund nicht verfügbar"


def test_a_stock_without_assumptions_shows_its_history_and_no_value():
    """Without stored scenarios every value names that, and there is no path or grid."""
    body = _detail_body(UNASSUMED)

    value = body["price_comparison"]["table"]["rows"][1][1]
    assert (value["display"], value["reason"]) == ("n. v.", "Annahmen fehlen")
    base = _scenarios(body)["Basis"]
    assert base["notices"] == ["Für „Basis“ sind noch keine Annahmen gespeichert."]
    assert base["assumptions"] is None and base["sensitivity"] is None
    assert base["calculation"]["empty_note"] == vd.NO_PATH_TEXT
    assert body["history"]["tables"] and body["manual"] is None


def test_a_stock_without_a_report_says_so_instead_of_tables():
    """An unsupported stock keeps the reasons of its row."""
    row, _ = _stored(UNSUPPORTED)

    body = _detail_body(UNSUPPORTED)

    assert body["notice"] == {"text": vd.NO_REPORT_TEXT, "lines": list(row.reasons)}
    assert body["history"] is None and body["scenarios"] == []


@pytest.mark.parametrize("identity", ["unbekannt", "a/b", "", "Demo-Aktie A"])
def test_an_unknown_identity_answers_404_with_a_german_note(identity):
    """AC2: only the detail keys of the stored overview are served; a name is none."""
    response = _client(SnapshotSource.from_demo()).get(f"/api/valuation/{identity}")

    assert response.status_code == 404
    assert response.json() == {"detail": UNKNOWN_STOCK_MESSAGE}


@pytest.mark.parametrize(("statement", "message"), [
    ("DELETE FROM results WHERE scope = 'valuation' AND name = 'detail'", MISSING_DETAIL_MESSAGE),
    ("DELETE FROM results WHERE scope = 'valuation'", MISSING_OVERVIEW_MESSAGE),
    ("UPDATE results SET payload = '[]' WHERE scope = 'valuation' AND name = 'detail'", SNAPSHOT_UNAVAILABLE_MESSAGE),
])
def test_a_missing_or_broken_detail_answers_with_its_reason(tmp_path, statement, message):
    """A stock may have no published detail yet, or an unreadable one."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(statement))

    response = _client(SnapshotSource.from_dir(directory)).get(f"/api/valuation/{VALUED}")

    assert response.json() == {"available": False, "message": message}


def test_detail_of_an_unusable_snapshot_answers_with_its_reason(tmp_path):
    """Without a snapshot the sheet gets the German message."""
    body = _client(SnapshotSource.from_dir(tmp_path)).get(f"/api/valuation/{VALUED}").json()

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


# A blocked comparison carries no key figures.
_BLOCKED = dict.fromkeys((
    "discount_to_model_percent", "distance_to_model_percent", "comparison_currency",
    "compared_model_value", "compared_price", "position",
))


@pytest.mark.parametrize(("comparison_changes", "reason"), [
    (
        {**_BLOCKED, "comparison_reasons": (ComparisonReason.FX_MISSING,)},
        "Kein Kursvergleich: Wechselkurs fehlt",
    ),
    (None, "Kein Kurs vorhanden"),
])
def test_a_value_without_a_price_comparison_names_why(comparison_changes, reason):
    """The value stays; both measures are "n. v." with their cause."""
    row, detail = _stored()
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)
    comparison = None if comparison_changes is None else replace(base.comparison, **comparison_changes)

    body = detail_view(row, _with_base(detail, comparison=comparison, comparison_labels=()), demo=False)

    _, value, _, discount, distance, _ = body["price_comparison"]["table"]["rows"][1]
    assert value["display"] == "135,15 EUR" and body["demo_note"] is None
    assert [(cell["display"], cell["reason"]) for cell in (discount, distance)] == [("n. v.", reason)] * 2


def test_a_scenario_without_a_value_names_the_reason_of_the_row():
    """A blocked scenario shows the cause at its values and above its assumptions."""
    row, detail = _stored()
    views = tuple(
        replace(view, value=None, reason="gesperrt", comparison=None) if view.scenario is Scenario.BASE else view
        for view in row.scenarios
    )
    blocked = vd.SensitivityView(None, (), ("Grund der Sperre",))
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)

    body = detail_view(
        replace(row, scenarios=views),
        _with_base(
            detail, value_per_share=None, target_price=None, comparison=None, comparison_labels=(),
            sensitivity=(replace(base.sensitivity[0], view=blocked),),
        ),
        demo=False,
    )

    cells = body["price_comparison"]["table"]["rows"][1][1:]
    assert [cell.get("reason") for cell in cells[:4]] == ["gesperrt"] * 4
    scenario = _scenarios(body)["Basis"]
    assert scenario["notices"] == ["Kein Wert je Aktie: gesperrt"]
    [variant] = scenario["sensitivity"]["variants"]
    assert variant["table"] is None and variant["blocked"] == ["Grund der Sperre"]


@pytest.mark.parametrize(("blocked", "target_reason"), [
    (False, "Kein Sicherheitsabschlag eingetragen"),
    (True, "gesperrt"),
])
def test_a_missing_safety_margin_is_named_even_in_a_blocked_scenario(blocked, target_reason):
    """The margin is empty because nobody entered it, not because the scenario has no value."""
    row, detail = _stored()
    if blocked:
        row = replace(row, scenarios=tuple(
            replace(view, value=None, reason="gesperrt", comparison=None) if view.scenario is Scenario.BASE else view
            for view in row.scenarios
        ))
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)
    lines = base.calculation_path.value_lines
    emptied = tuple((label, "n. v.") for label, _ in lines.rows)
    path = replace(base.calculation_path, value_lines=replace(lines, rows=emptied))

    body = detail_view(row, _with_base(detail, calculation_path=path), demo=False)

    (margin_label, margin), (target_label, target) = _scenarios(body)["Basis"]["calculation"]["steps"][3]["table"]["rows"][-2:]
    assert margin_label.startswith("Sicherheitsabschlag") and target_label.startswith("Zielpreis")
    assert margin["reason"] == "Kein Sicherheitsabschlag eingetragen"
    assert target["reason"] == target_reason


def test_a_grid_cell_without_a_value_opens_its_numbered_reason():
    """The number in the cell points at the reason below the grid."""
    row, detail = _stored()
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)
    grid = vd.SensitivityView(
        vd.TableData(("", "g 1,00 %", "g 2,00 %"), (("WACC 2,00 %", "n. v. (2) ●", "12,00"),)),
        ("(1) eins", "(2) zwei"),
        (),
    )

    body = detail_view(row, _with_base(detail, sensitivity=(replace(base.sensitivity[0], view=grid),)), demo=False)

    [variant] = _scenarios(body)["Basis"]["sensitivity"]["variants"]
    [[label, missing, present]] = variant["table"]["rows"]
    assert (label, missing["tone"], missing["reason"]) == ("WACC 2,00 %", "na", "(2) zwei")
    assert present == {"display": "12,00", "value": None, "tone": "neutral"}


def test_an_investment_phase_and_a_missing_derived_value_are_explained():
    """The reason of the phase stands with the assumptions; a history gap has a cause."""
    row, detail = _stored()
    base = next(item for item in detail.scenarios if item.saved.assumptions.scenario is Scenario.BASE)
    saved = replace(
        base.saved, assumptions=replace(base.saved.assumptions, investment_phase_reason="Ausbau"),
    )
    history = vd.TableData(("Kennzahl", "GJ"), (("FCFF (abgeleitet)", "n. v."),))

    body = detail_view(row, replace(_with_base(detail, saved=saved), history=history), demo=False)

    assert "Grund der Investitionsphase: Ausbau" in _scenarios(body)["Basis"]["assumptions"]["lines"]
    [[_, cell]] = body["history"]["tables"][0]["rows"]
    assert (cell["display"], cell["reason"]) == ("n. v.", "Für die Ableitung fehlt eine Angabe")


def test_an_earlier_report_hides_the_manual_values_and_an_edgar_failure_is_named():
    """Manual values of another report are not applied; the source check is listed."""
    row, detail = _stored()
    report = replace(detail.fundamentals.report_set, input_version="neuer-bericht")
    entry = replace(detail.fundamentals, report_set=report, edgar_status="http_404")

    body = detail_view(row, replace(detail, fundamentals=entry), demo=False)

    assert body["manual"] is None
    assert "SEC EDGAR nicht verfügbar (http_404). Datenbasis yfinance." in body["data_notes"]["notes"]


def _browser(script: str, *queries: dict[str, str], details: tuple[str, ...] = (VALUED,)) -> object:
    """Open ``#/fundamental/innerer-wert`` in the shell with the demo answers and run ``script``.

    :param script: Module code using ``view``, ``requests`` and the helpers of ``SHEET``.
    :param queries: Parameters of each further request the script triggers, in the browser's order.
    :param details: Stocks whose stored detail the server answers.
    :return: Parsed JSON the script prints.
    """
    client = _client(SnapshotSource.from_demo())
    paths = ["/api/analysis/navigation", "/api/companies", "/api/valuation?"]
    paths += [f"/api/valuation?{urlencode(query)}" for query in queries]
    paths += [f"/api/valuation/{key}" for key in details]
    paths.append("/api/handbook/terms")
    answers = {path: client.get(path).json() for path in paths}
    return _run(
        f"""
        const answers = {json.dumps(answers)};
        const {{ showRoute }} = await load("shell.js");
        const tabbar = document.createElement("nav");
        const view = document.createElement("main");
        const requests = [];
        globalThis.history = {{ replaceState: () => {{}} }};
        globalThis.fetch = async (path) => {{
          requests.push(path);
          return new Response(JSON.stringify(answers[path] ?? {{ available: false, message: `? ${{path}}` }}));
        }};
        const tick = () => new Promise((resolve) => setTimeout(resolve, 20));
        const all = (node, tag) => node.tag ? [
          ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
        ] : [];
        const text = (node) => node.tag ? node.children.map(text).join("") : node.data;
        const classed = (node, name) => all(node, "div").filter((one) => one.attributes.class === name);
        {SHEET}
        showRoute("#/fundamental/innerer-wert", tabbar, view);
        await tick();
        {script}
        """
    )


def test_view_shows_kpis_matrix_and_table_without_company_controls():
    """Scope: no company picker and no analysis controls, as in Streamlit (#181)."""
    body = _body()

    shown = _browser("""
        const [kpis] = classed(view, "kpis");
        tap(rows(view)[0]);
        console.log(JSON.stringify({
          labels: all(view, "label").map((label) => label.children[0].data),
          current: all(view, "a").filter((link) => link.attributes["aria-current"]).map(text),
          kpis: classed(kpis, "kpi").map((tile) => tile.children.slice(0, 2).map(text)),
          matrix: classed(view, "matrix").flatMap((matrix) => all(matrix, "h3")).map(text),
          entries: classed(view, "matrix").flatMap((matrix) => all(matrix, "strong")).map(text),
          headings: all(view, "h2").map(text),
          table: rows(view).map((row) => [text(all(row, "th")[0]), ...all(row, "td").map(text)]),
          marks: rows(view).map((row) => all(row, "td").map((cell) => all(cell, "button").length)),
          sections: all(view, "summary").map(text).filter((label) => label.endsWith(")")),
          sheet: [sheetTitle.textContent, items()],
          requests,
        }));
    """)

    assert shown["labels"] == ["Suche", "Bestand", "Anzeige", "Sortierung", "Reihenfolge"]
    assert shown["current"] == ["Innerer Wert"]
    assert shown["kpis"] == [[kpi["label"], kpi["display"]] for kpi in body["kpis"]]
    assert shown["matrix"] == [cell["title"] for cell in body["matrix"]["cells"]]
    assert shown["entries"] == [
        entry["heading"] for cell in body["matrix"]["cells"] for entry in cell["entries"]
    ]
    assert shown["headings"] == [body["matrix"]["title"], body["table_title"]]
    # A cell with a reason shows its text and carries the mark that opens the reason.
    assert shown["table"] == [
        [row["name"], *(field["display"] for field in row["fields"][1:])] for row in body["rows"]
    ]
    assert shown["marks"] == [
        [int("reason" in field and field["reason"] not in field["display"]) for field in row["fields"][1:]]
        for row in body["rows"]
    ]
    assert shown["sections"][-2:] == ["Ausgeschlossene Produktarten (2)", "Datenstatus & Hinweise (4)"]
    first = body["rows"][0]
    assert shown["sheet"] == [f"{first['name']} ({first['ticker']})", _lines(first["detail_lines"])]
    assert shown["requests"] == [
        "/api/analysis/navigation", "/api/companies", "/api/valuation?",
        f"/api/valuation/{first['detail_key']}",
    ]


def test_sheet_shows_the_stored_detail_and_switches_scenario_and_steps():
    """AC1 in the browser: stored value and comparison, one scenario and one grid at a time."""
    detail = _detail_body()
    optimistic = _scenarios(detail)["Optimistisch"]
    wide = next(
        variant for variant in _scenarios(detail)["Basis"]["sensitivity"]["variants"]
        if (variant["wacc"], variant["growth"]) == ("2,00 Prozentpunkte", "0,50 Prozentpunkte")
    )

    shown = _browser("""
        tap(rows(view)[0]);
        await tick();
        const kpis = () => classed(sheetBody, "kpi").map((tile) => tile.children.slice(0, 2).map(text));
        const pressed = () => all(sheetBody, "button")
          .filter((button) => button.attributes["aria-pressed"] === "true").map(text);
        const grid = () => all(sheetBody, "div")
          .find((one) => one.attributes["aria-label"]?.startsWith("Sensitivität"));
        const cells = () => all(grid(), "tr").slice(1).map((row) => row.children.map(text));
        const first = {
          headings: all(sheetBody, "h3").map(text),
          paragraphs: all(sheetBody, "p").map(text),
          links: all(sheetBody, "a").map((link) => link.attributes.href),
          pressed: pressed(),
          kpis: kpis(),
        };
        select(sheetBody, "Schrittweite WACC", "2,00 Prozentpunkte");
        const wide = cells();
        all(sheetBody, "button").find((button) => text(button) === "Optimistisch").listeners.click();
        console.log(JSON.stringify({ first, wide, pressed: pressed(), kpis: kpis(), requests: requests.length }));
    """)

    first = shown["first"]
    assert first["headings"] == [
        "Szenariowerte und Kursvergleich", "Historische Geschäftszahlen", "Zukunftsannahmen", "Rechenweg",
        "Sensitivität: WACC und Wachstum", "Modellgrenzen",
    ]
    assert detail["price_comparison"]["texts"][0] in first["paragraphs"]
    # #400: the marks replace the lines "Im Handbuch"; no field is open yet.
    assert first["links"] == []
    assert first["pressed"] == ["Basis"]
    assert first["kpis"][0] == ["Wert je Aktie (Basis)", "135,15 EUR"]
    assert shown["wide"] == _texts(wide["table"])
    assert shown["pressed"] == ["Optimistisch"]
    assert shown["kpis"][0] == [kpi[key] for kpi in [optimistic["calculation"]["kpis"][0]] for key in ("label", "display")]
    # Scenario and step widths are chosen from the one answer.
    assert shown["requests"] == 4


def test_sheet_keeps_the_values_of_the_row_without_a_stored_detail():
    """An unavailable detail keeps the text lines; a row without a detail asks for nothing."""
    body = _body()
    first, second = body["rows"][0], body["rows"][1]
    path = f"/api/valuation/{first['detail_key']}"
    # A second view asks with the choices the first one has taken over from the filters.
    again = {"scope": "Alle", "show": "Alle Einträge", "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(f"""
        answers[{json.dumps(path)}] = {{ available: false, message: {json.dumps(MISSING_DETAIL_MESSAGE)} }};
        tap(rows(view)[0]);
        await tick();
        const failed = {{ items: items(), notes: all(sheetBody, "p").map(text) }};
        answers[{json.dumps(f"/api/valuation?{urlencode(again)}")}].rows[1].detail_key = null;
        showRoute("#/fundamental/innerer-wert", tabbar, view);
        await tick();
        requests.length = 0;
        tap(rows(view)[1]);
        await tick();
        console.log(JSON.stringify({{ failed, items: items(), requests }}));
    """, again, details=())

    assert shown["failed"]["items"] == _lines(first["detail_lines"])
    assert shown["failed"]["notes"][-1] == MISSING_DETAIL_MESSAGE
    assert shown["items"] == _lines(second["detail_lines"])
    assert shown["requests"] == []


def test_filters_request_the_chosen_rows_and_keep_their_fields():
    """Filters and search redraw what the server answers; the search field is not rebuilt."""
    unvalued = {"scope": "Alle", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}
    searched = {"scope": "Alle", "q": "us", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(
        f"""
        const search = all(view, "input")[0];
        select(view, "Anzeige", {json.dumps(SHOW_UNVALUED)});
        await tick();
        const unvalued = listed(view);
        requests.length = 0;
        // One request after the last letter, not one for each.
        for (const value of ["u", "us"]) {{
          search.listeners.input({{ target: {{ value }} }});
          await tick();
        }}
        const early = requests.length;
        await new Promise((resolve) => setTimeout(resolve, 300));
        console.log(JSON.stringify({{
          requests: [early, requests.length], unvalued, searched: listed(view), kept: all(view, "input")[0] === search,
        }}));
        """,
        unvalued,
        searched,
    )

    assert shown == {
        "requests": [0, 1],
        "unvalued": [row["name"] for row in _body(**unvalued)["rows"]],
        "searched": ["Demo-Aktie US"],
        "kept": True,
    }


def test_a_choice_while_typing_asks_once_with_the_typed_text():
    """A select changed during the pause sends the text along and the pause ends."""
    query = {"scope": "Alle", "q": "us", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(
        f"""
        requests.length = 0;
        all(view, "input")[0].listeners.input({{ target: {{ value: "us" }} }});
        select(view, "Anzeige", {json.dumps(SHOW_UNVALUED)});
        await new Promise((resolve) => setTimeout(resolve, 300));
        console.log(JSON.stringify([requests, listed(view)]));
        """,
        query,
    )

    assert shown == [[f"/api/valuation?{urlencode(query)}"], ["Demo-Aktie US"]]


def test_a_long_overview_starts_with_20_rows():
    """The button below the table adds the other rows, also for the next visit."""
    again = {"scope": "Alle", "show": "Alle Einträge", "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(f"""
        const more = () => all(view, "button").filter((button) => text(button).startsWith("Alle anzeigen"));
        const path = {json.dumps(f"/api/valuation?{urlencode(again)}")};
        const [first] = answers[path].rows;
        answers[path].rows = Array.from({{ length: 30 }}, (_, index) => ({{ ...first, name: `Demo ${{index}}` }}));
        const open = async () => {{ showRoute("#/fundamental/innerer-wert", tabbar, view); await tick(); }};
        await open();
        const seen = [[listed(view).length, more().map(text)]];
        more()[0].listeners.click();
        seen.push([listed(view).length, more().map(text)]);
        await open();
        seen.push([listed(view).length, more().map(text)]);
        console.log(JSON.stringify(seen));
    """, again)

    assert shown == [[20, ["Alle anzeigen (30)"]], [30, []], [30, []]]


def test_an_answer_from_a_newer_snapshot_updates_the_valuation_stand():
    """The time above the filters belongs to the rows below them, not to the first answer."""
    query = {"scope": "Alle", "show": SHOW_UNVALUED, "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(
        f"""
        const search = all(view, "input")[0];
        answers[{json.dumps(f"/api/valuation?{urlencode(query)}")}].stand = "Bewertungsstand: neu";
        select(view, "Anzeige", {json.dumps(SHOW_UNVALUED)});
        await tick();
        console.log(JSON.stringify({{
          stands: all(view, "p").map(text).filter((line) => line.startsWith("Bewertungsstand")),
          kept: all(view, "input").length === 1 && all(view, "input")[0] === search,
        }}));
        """,
        query,
    )

    assert shown == {"stands": ["Bewertungsstand: neu"], "kept": True}


# --- editor and draft preview (#239) -------------------------------------------------

DEMO_NOW = datetime(2026, 10, 23, 13, 0, tzinfo=UTC)


def _poster(now: datetime = DEMO_NOW, address: str = "127.0.0.1") -> TestClient:
    """Create a client of the demo snapshot that may ``POST``."""
    return TestClient(create_app(SnapshotSource.from_demo(), clock=lambda: now), client=(address, 50000))


def _draft(editor: dict, label: str = "Basis", *, fields: dict | None = None, **changes) -> dict:
    """Return the body the browser posts for one scenario of ``editor`` after some input."""
    scenario = next(item for item in editor["scenarios"] if item["label"] == label)
    return {
        "scenario": scenario["key"],
        "values": {**scenario["values"], **(fields or {})},
        "first_year_end": scenario["first_year_end"],
        "confirmed": scenario["confirmed"],
        "investment_phase": scenario["investment_phase"],
        "base_revision": editor["base_revision"],
        "data_version": editor["data_version"],
        **changes,
    }


def _preview(
    draft: dict, identity: str = VALUED, client: TestClient | None = None,
) -> dict:
    """Post one draft and return the editor state."""
    response = (client or _poster()).post("/api/dcf/preview", json={"identity": identity, "draft": draft})
    assert response.status_code == 200, response.text
    return response.json()


def _demo_editor(identity: str = VALUED) -> dict:
    """Return the editor of one demo stock as the server sends it."""
    return _poster().get(f"/api/valuation/{identity}").json()["editor"]


def _value_per_share(state: dict) -> str:
    """Return the shown value per share of a preview."""
    return state["preview"]["calculation"]["kpis"][0]["display"]


def test_preview_of_the_base_assumptions_of_the_dcf_tests_shows_the_dcf_value(monkeypatch):
    """AC1: the same input gives the same value per share as ``dcf``, as the same text."""
    report = base_report()
    plan = doc_plan(report, Scenario.BASE)
    _, demo = _stored()
    detail = replace(
        demo, fundamentals=replace(demo.fundamentals, report_set=report),
        document=None, revision=None, scenarios=(),
    )
    monkeypatch.setattr(SnapshotCoordinator, "valuation_detail", lambda self, key: detail)
    client = _poster(AT)
    editor = client.get(f"/api/valuation/{VALUED}").json()["editor"]
    form = vd.form_from_saved(SavedScenario(plan, MODEL_VERSION), vd.new_document(report, AT), AT.date())

    state = _preview(
        _draft(editor, fields=dict(form.values), first_year_end=form.first_year_end.isoformat(), confirmed=True),
        client=client,
    )

    expected = vd.format_per_share(calculate_scenario(report, plan).result.value_per_share, "EUR")
    assert state["errors"] == {}
    assert _value_per_share(state) == expected == "127,65 EUR"
    assert state["preview"]["calculation"]["steps"][3]["table"]["rows"][1][1]["display"] == expected


def test_editor_seeds_each_scenario_with_the_stored_values_and_their_status():
    """The fields carry the labels of the Streamlit editor and start at the stored assumptions."""
    editor = _demo_editor()
    _, detail = _stored()

    assert (editor["base_revision"], editor["data_version"]) == (detail.revision, detail.document.data_version)
    # #403: the list of field explanations is gone, each input has its mark; the units stay visible.
    assert editor["intro"] == [vd.EDITOR_INTRO, vd.field_units_note("EUR"), KEEP_NOTE]
    assert "help" not in editor
    assert list(editor["fields"]) == list(vd.FIELD_IDS)
    assert editor["fields"]["y1.ebit"]["label"] == "Jahr 1: EBIT (Mio. EUR)"
    # A phone keypad without a minus sign must not block a negative EBIT or NWC change.
    assert editor["fields"]["y1.ebit"]["inputmode"] is None
    assert editor["fields"]["y1.capex"]["inputmode"] == "decimal"
    assert editor["save_disabled"] == "Demo-Modus: Speichern ist deaktiviert."
    assert [scenario["label"] for scenario in editor["scenarios"]] == ["Vorsichtig", "Basis", "Optimistisch"]
    base = editor["scenarios"][1]
    assert (base["values"]["y1.ebit"], base["values"]["wacc"], base["confirmed"]) == ("160", "10", True)
    assert base["state"]["status"] == "Gespeichert: Revision 1, Annahmenversion demo-assumptions-v1."
    assert base["state"]["preview"] is None and base["state"]["errors"] == {}
    assert base["state"]["year_titles"][0] == "Prognosejahr 1 (Geschäftsjahr bis 31.12.2027)"


def test_preview_of_changed_input_is_unsaved_and_names_the_stored_value():
    """A changed margin moves the target price only; an untouched draft has no preview."""
    editor = _demo_editor()

    assert _preview(_draft(editor))["preview"] is None
    state = _preview(_draft(editor, fields={"margin": "30"}))

    assert state["status"] == "Nicht gespeicherte Änderungen: Die Vorschau unten ist noch nicht gespeichert."
    value, target, _ = state["preview"]["calculation"]["kpis"]
    assert (value["display"], target["display"]) == ("135,15 EUR", "94,61 EUR")
    assert state["preview"]["stored_note"] == "Gespeichert (Revision 1): Wert je Aktie 135,15 EUR"
    assert state["preview"]["calculation"]["caption"].startswith(
        "Szenario „Basis“ – Vorschau (nicht gespeichert, rechnerisch als bestätigt behandelt)."
    )
    assert len(state["preview"]["sensitivity"]["variants"]) == 9
    assert state["gaps"] is None and state["terminal_note"].startswith("Abgeleitet: NOPAT Jahr 5 = 160,00 Mio. EUR")
    assert state["capex"]["input"] == "52,64"


def test_preview_names_every_invalid_field_and_shows_no_value():
    """The messages are those of the Streamlit editor; the date is checked like the date input."""
    editor = _demo_editor()

    state = _preview(_draft(editor, fields={"y1.ebit": "1.000,5", "growth": "20"}, first_year_end="1999-12-31"))

    assert state["errors"]["y1.ebit"] == vd.NUMBER_HELP
    assert state["errors"]["growth"].startswith("Das Wachstum g muss unter dem WACC liegen")
    assert state["errors"]["first_year_end"] == vd.FIRST_YEAR_ERROR
    assert state["preview"] is None
    assert state["status"].endswith("(2 Felder offen oder fehlerhaft).")
    assert state["year_titles"][0] == "Prognosejahr 1"
    assert _preview(_draft(editor, first_year_end=""))["errors"] == {"first_year_end": vd.FIRST_YEAR_ERROR}


def test_preview_of_an_unconfirmed_draft_lists_why_it_would_get_no_value():
    """The preview calculates as if confirmed and says so; the overview would show no value."""
    state = _preview(_draft(_demo_editor(), confirmed=False))

    assert _value_per_share(state) == "135,15 EUR"
    assert "gespeichert kein Wert in der Übersicht" in state["preview"]["calculation"]["caption"]
    assert state["gaps"]["title"] == vd.GAPS_TEXT and state["gaps"]["lines"]


def test_preview_explains_a_blocked_value_and_an_investment_phase(monkeypatch):
    """Without a value the reason stands above the figures and at each empty cell."""
    state = _preview(_draft(_demo_editor(), fields={"wacc": "999999999999"}))

    assert state["preview"]["notices"][0].startswith(vd.BLOCKED_TEXT)
    value = state["preview"]["calculation"]["kpis"][0]
    assert value["display"] == "n. v." and "Eigenkapital" in value["reason"]

    calculate = vd.preview_calculation
    monkeypatch.setattr(vd, "preview_calculation", lambda *args: replace(
        calculate(*args), limitations=(LIMIT_INVESTMENT_PHASE,),
    ))
    phase = _preview(_draft(
        _demo_editor(), fields={"phase_reason": "Ausbau"}, investment_phase=True,
    ))
    assert phase["preview"]["notices"] == [f"{vd.PHASE_NOTE}Ausbau"]


def test_preview_of_numbers_beyond_the_format_answers_with_an_error_instead_of_failing():
    """Derived figures of absurd input do not fit the number format."""
    editor = _demo_editor()
    huge = {f"y{n}.ebit": "1000000000000" for n in range(1, 6)} | {f"y{n}.tax": "0" for n in range(1, 6)}
    huge |= {"roic": "999999999999", "wacc": "2,000000000001", "growth": "2"}

    state = _preview(_draft(editor, fields=huge))
    # The helper of the next year overflows as well once growth is far above ROIC.
    terminal = _preview(_draft(editor, fields={
        "y5.ebit": "999999999999", "growth": "9,99", "roic": "0,000000000001",
    }))

    assert state["errors"] == {"_form": vd.GENERIC_ERROR} and state["preview"] is None
    assert terminal["terminal_note"] is None and "growth" in terminal["errors"]


def test_editor_of_a_stock_without_scenarios_report_or_current_state():
    """No stored state starts empty; without a report or a current state there is no form."""
    first = _demo_editor(UNASSUMED)
    assert first["base_revision"] == 0
    base = first["scenarios"][1]
    assert base["values"]["wacc"] == "" and base["confirmed"] is False
    assert base["state"]["status"] == "Die Vorschau erscheint, sobald alle Pflichtangaben gültig sind."
    assert base["state"]["terminal_note"] == vd.TERMINAL_WAITING_TEXT

    assert _demo_editor(UNSUPPORTED) is None
    _, detail = _stored()
    assert editor_view(replace(detail, document=None), now=DEMO_NOW, save_blocked=None) == {
        "note": vd.NO_CURRENT_STATE_TEXT,
    }


@pytest.mark.parametrize("changes", [{"base_revision": 0}, {"data_version": "andere"}])
def test_preview_of_a_draft_on_another_stored_state_is_a_conflict(changes):
    """Input typed against an earlier state is never calculated on the current one."""
    response = _poster().post(
        "/api/dcf/preview", json={"identity": VALUED, "draft": _draft(_demo_editor(), **changes)},
    )

    assert (response.status_code, response.json()) == (409, {"detail": CONFLICT_TEXT})


def test_preview_is_guarded_and_answers_for_unknown_and_unavailable_stocks(tmp_path):
    """The endpoint is a ``POST`` of the Tailnet like the others and knows the same stocks as the detail."""
    draft = _draft(_demo_editor())
    body = {"identity": VALUED, "draft": draft}

    forbidden = _poster(address="192.168.1.5").post("/api/dcf/preview", json=body)
    assert (forbidden.status_code, forbidden.json()) == (403, {"detail": FORBIDDEN_MESSAGE})
    assert _poster().post("/api/dcf/preview", json={**body, "identity": "unbekannt"}).status_code == 404
    empty = TestClient(create_app(SnapshotSource.from_dir(tmp_path)), client=("127.0.0.1", 50000))
    assert _preview(draft, client=empty) == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


# Fake timers for the debounce and the answers of the preview; ``elapse`` lets the pause pass.
EDITING = """
const realTimeout = setTimeout;
const timers = new Map();
let timerId = 0;
globalThis.setTimeout = (run, ms) => ms < 500 ? realTimeout(run, ms) : (timers.set(++timerId, run), timerId);
globalThis.clearTimeout = (id) => timers.delete(id);
const elapse = async () => {
  const due = [...timers.values()];
  timers.clear();
  due.forEach((run) => run());
  await tick();
};
const posted = [];
let replies = [];
const get = globalThis.fetch;
globalThis.fetch = async (path, options = {}) => {
  if (options.method !== "POST") return get(path);
  posted.push([path, JSON.parse(options.body)]);
  const [status, content] = replies.shift();
  return new Response(JSON.stringify(content), { status });
};
const byId = (id) => {
  const find = (node) => node.tag ? [
    ...(node.attributes.id === id ? [node] : []), ...node.children.flatMap(find),
  ] : [];
  return find(sheetBody)[0];
};
const type = (id, value) => byId(`draft-${id}`).listeners.input({ target: { value } });
const press = (label) => all(sheetBody, "button").find((button) => text(button) === label).listeners.click();
const kpis = () => classed(sheetBody, "kpi").map((tile) => text(tile.children[1]));
"""


def test_editor_previews_after_a_pause_and_keeps_the_input_across_scenarios():
    """Typing asks once after the pause; the preview replaces the stored results of its scenario only."""
    editor = _demo_editor()
    draft = _draft(editor, fields={"margin": "30"})
    state = _preview(draft)

    shown = _browser(EDITING + f"""
        replies = [[200, {json.dumps(state)}]];
        tap(rows(view)[0]);
        await tick();
        const stored = kpis();
        type("margin", "3");
        type("margin", "30");
        const before = posted.length;
        await elapse();
        const preview = {{ kpis: kpis(), paragraphs: all(sheetBody, "p").map(text) }};
        press("Optimistisch");
        const other = [kpis(), byId("draft-margin").attributes.value];
        press("Basis");
        console.log(JSON.stringify({{
          stored, before, posted, preview, other,
          back: [kpis(), byId("draft-margin").attributes.value],
          save: all(sheetBody, "button").find((button) => text(button).startsWith("Szenario")).disabled,
        }}));
    """)

    assert shown["before"] == 0
    assert shown["posted"] == [["/api/dcf/preview", {"identity": VALUED, "draft": draft}]]
    assert shown["stored"][1] == "108,12 EUR"
    assert shown["preview"]["kpis"][1] == "94,61 EUR"
    assert state["status"] in shown["preview"]["paragraphs"]
    assert state["preview"]["stored_note"] in shown["preview"]["paragraphs"]
    assert shown["other"][0][1] != "94,61 EUR"
    assert shown["other"][1] == editor["scenarios"][2]["values"]["margin"]
    assert shown["back"] == [shown["preview"]["kpis"], "30"]
    # The demo never saves.
    assert shown["save"] is True


def test_editor_shows_errors_at_typed_fields_and_takes_over_the_capex_suggestion():
    """An empty field stays quiet until saving was tried; the suggestion becomes the input."""
    editor = _demo_editor()
    invalid = _preview(_draft(editor, fields={"wacc": "x", "margin": ""}))
    invalid["errors"]["margin"] = "nur nach Speicherversuch"
    valid = _preview(_draft(editor, fields={"margin": "30"}))

    shown = _browser(EDITING + f"""
        replies = [[200, {json.dumps(invalid)}], [200, {json.dumps(valid)}], [200, {json.dumps(valid)}]];
        tap(rows(view)[0]);
        await tick();
        type("margin", "");
        type("wacc", "x");
        await elapse();
        const errors = ["wacc", "margin"].map((id) => [
          text(byId(`draft-${{id}}-error`)), byId(`draft-${{id}}`).attributes["aria-invalid"],
        ]);
        const stored = kpis();
        type("wacc", "10");
        await elapse();
        press({json.dumps(vd.COPY_CAPEX_LABEL)});
        await elapse();
        console.log(JSON.stringify({{
          errors, stored, capex: byId("draft-t.capex").value, sent: posted.at(-1)[1].draft.values["t.capex"],
        }}));
    """)

    assert shown["errors"] == [[f"Fehler: {vd.NUMBER_HELP}", "true"], ["", "false"]]
    # Without a preview the stored results stay.
    assert shown["stored"][1] == "108,12 EUR"
    assert shown["capex"] == shown["sent"] == "52,64"


@pytest.mark.parametrize(("status", "content"), [
    (409, {"detail": CONFLICT_TEXT}),
    (200, {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}),
])
def test_editor_drops_an_outdated_preview_when_the_next_one_fails(status, content):
    """Figures of an earlier input must not stay below the newer one; a conflict offers a reload."""
    valid = _preview(_draft(_demo_editor(), fields={"margin": "30"}))

    shown = _browser(EDITING + f"""
        replies = [[200, {json.dumps(valid)}], [{status}, {json.dumps(content)}]];
        tap(rows(view)[0]);
        await tick();
        type("margin", "30");
        await elapse();
        type("margin", "31");
        await elapse();
        const reload = all(sheetBody, "button").map(text).includes("Gespeicherten Stand neu laden");
        console.log(JSON.stringify({{ kpis: kpis(), reload, paragraphs: all(sheetBody, "p").map(text) }}));
    """)

    assert shown["kpis"][1] == "108,12 EUR"
    assert content.get("detail", content.get("message")) in shown["paragraphs"]
    assert shown["reload"] is (status == 409)


# The demo detail with saving enabled, before and after a save; ``open`` taps the first row.
SAVING = """
const stock = Object.keys(answers).find((path) => path.startsWith("/api/valuation/"));
const before = answers[stock];
before.editor.save_disabled = null;
const after = structuredClone(before);
after.editor.base_revision += 1;
after.detail_lines = ["neue Übersicht"];
const done = { status: "done", label: "fertig", final: true, reload: true };
const saved = [200, { id: "a", label: "wartet" }];
const conflict = [409, { detail: "Konflikt" }];
const open = async () => { tap(rows(view)[0]); await tick(); };
const saveButton = () => all(sheetBody, "button").find((button) => text(button).startsWith("Szenario"));
const save = async () => { saveButton().listeners.click(); await tick(); };
const shows = (message) => all(sheetBody, "p").map(text).includes(message);
"""


def test_a_finished_save_updates_the_reopened_sheet_and_the_newest_list():
    """The run takes a while: sheet and view may have been closed and opened again until it is done."""
    again = {"scope": "Alle", "show": "Alle Einträge", "sort": "Name", "order": "Aufsteigend"}

    shown = _browser(EDITING + SAVING + """
        replies = [saved];
        await open();
        await save();
        showRoute("#/fundamental/innerer-wert", tabbar, view);
        await tick();
        await open();
        const waiting = shows("Bewertung wartet");
        answers[stock] = after;
        answers["/api/requests/a"] = done;
        // The list no longer holds the row, as with "Nur ohne Modellwert" after the first valuation.
        answers[requests.findLast((path) => path.startsWith("/api/valuation?"))] = {
          available: false, message: "neue Liste",
        };
        await elapse();
        await tick();
        const list = text(view).includes("neue Liste");
        const overview = all(sheetBody, "li").map(text).includes("neue Übersicht");
        replies = [saved];
        await save();
        console.log(JSON.stringify({
          waiting, list, overview, revision: posted.at(-1)[1].base_revision - before.editor.base_revision,
        }));
    """, again)

    assert shown == {"waiting": True, "list": True, "overview": True, "revision": 1}


def test_a_conflict_ends_with_the_state_it_was_about():
    """A newer state in the sheet is no conflict, not even for a preview of the input it replaced."""
    shown = _browser(EDITING + SAVING + """
        replies = [conflict, conflict];
        await open();
        await save();
        const refused = shows("Konflikt");
        type("margin", "31");
        answers[stock] = after;
        await open();
        const reopened = shows("Konflikt");
        await elapse();
        console.log(JSON.stringify({ refused, reopened, late: shows("Konflikt"), left: replies.length }));
    """)

    assert shown == {"refused": True, "reopened": False, "late": False, "left": 0}


def test_a_preview_refused_during_an_own_save_does_not_end_the_wait():
    """The snapshot changes before the browser hears "fertig"; the saved input is no conflict."""
    shown = _browser(EDITING + SAVING + """
        replies = [saved, conflict];
        await open();
        await save();
        timers.clear();  // The next question for the state of the run is still to come.
        type("margin", "31");
        await elapse();
        console.log(JSON.stringify([
          shows("Bewertung wartet"), saveButton().disabled,
          all(sheetBody, "button").map(text).includes("Gespeicherten Stand neu laden"),
        ]));
    """)

    assert shown == [True, True, False]


def _terms(node: object) -> set[str]:
    """Collect every handbook anchor a view model names."""
    if isinstance(node, list):
        return set().union(*map(_terms, node))
    if not isinstance(node, dict):
        return set()
    own = {node[key] for key in ("term", "title_term") if key in node} | set(node.get("terms", {}).values())
    return own.union(*map(_terms, node.values()))


def test_names_carry_their_terms_instead_of_the_measure_paragraphs():
    """#400: KPIs, columns, matrix and sheet lines name their term; the paragraphs above the table are gone."""
    body = _body()

    assert "measures" not in body and isinstance(body["explain"], str)
    assert not any("Abdeckung =" in caption for caption in body["kpi_captions"])
    assert [kpi.get("term") for kpi in body["kpis"]] == [None, *["begriff-abdeckung-modellwert"] * 3]
    row = body["rows"][0]
    assert {field["label"]: field["term"] for field in row["fields"] if "term" in field} == {
        **dict.fromkeys(("Vorsichtig", "Basis", "Optimistisch"), "begriff-modellwert"),
        "Kurs-Abschlag zum Basiswert (% des Basiswerts)": "begriff-kurs-abschlag",
        "Basiswert über Kurs (% des Kurses)": "begriff-wert-ueber-kurs",
        "Zielpreis (Basis)": "begriff-zielpreis",
    }
    assert [(line["label"], line["term"]) for line in row["detail_lines"] if "term" in line] == [
        ("Modellwert Vorsichtig", "begriff-modellwert"),
        ("Modellwert Basis", "begriff-modellwert"),
        ("Modellwert Optimistisch", "begriff-modellwert"),
        ("Kursvergleich", "begriff-kurs-abschlag"),
        ("Persönlicher Zielpreis", "begriff-zielpreis"),
        ("Sicherheitsabschlag", "begriff-zielpreis"),
        ("Trend", "begriff-sma200"),
    ]
    assert _detail_body()["price_comparison"]["table"]["terms"] == {
        "Wert je Aktie": "begriff-wert-je-aktie",
        "Zielpreis": "begriff-zielpreis",
        "Kurs zum Modellwert": "begriff-kurs-abschlag",
        "Modellwert zum Kurs": "begriff-wert-ueber-kurs",
        "Terminalwertanteil": "begriff-terminalwert",
    }


def test_model_terms_say_estimate_and_both_measures_what_they_refer_to():
    """#400 AC2, AC3."""
    texts = {term.anchor: term.text for term in handbook.terms(handbook.load())}

    model = (_terms(_body()) | _terms(_detail_body())) - {"begriff-sma200"}
    assert len(model) >= 10
    for anchor in model:
        assert "Schätzung" in texts[anchor] and "Kursprognose" in texts[anchor], anchor
    below, above = texts["begriff-kurs-abschlag"], texts["begriff-wert-ueber-kurs"]
    for explanation in (below, above):
        assert "Kurs 80\u00a0€, Modellwert 100\u00a0€" in explanation
    assert "gemessen am Modellwert" in below and "20\u00a0% Abschlag" in below
    assert "gemessen am Kurs" in above and "25\u00a0% über dem Kurs" in above


def test_marks_of_page_and_sheet_lead_to_the_sections_linked_before():
    """#400 AC4, AC5: the former "Im Handbuch" targets stay reachable; in the sheet the field is its child."""
    shown = _browser(f"""
        const byClass = (node, name) => (node.children ?? []).flatMap(
          (child) => [...(child.attributes?.class === name ? [child] : []), ...byClass(child, name)],
        );
        const flush = tick;
        {FIELD}
        {OPEN_MARKS}
        const page = await openMarks(view, field);
        tap(rows(view)[0]);
        await tick();
        const detail = await openMarks(sheetBody, field);
        console.log(JSON.stringify({{
          page, detail, inDialog: field().parent === dialog, open: sheet.open,
          hints: [view, sheetBody].map((root) => byClass(root, "hints").length),
        }}));
    """)

    def links(marks: list) -> set[str]:
        return {link.removeprefix("#/handbuch/") for *_, found in marks for link in found}

    assert links(shown["page"]) | links(shown["detail"]) >= {
        "dcf", "kursvergleich", "zielpreis", "matrix", "szenarien",
    }
    # The sheet explains its figures itself, since the page below it is out of reach.
    assert links(shown["detail"]) >= {"dcf", "kursvergleich", "zielpreis", "szenarien"}
    assert shown["inDialog"] and shown["open"]
    assert shown["hints"] == [0, 0]


# The sheet in a dialog, the one field and the DCF editor of the first stock; needs ``EDITING``.
EDITOR_MARKS = """
globalThis.innerHeight = 844;
const dialog = document.createElement("dialog");
dialog.append(sheetBody);
const field = () => [...document.body.children, ...dialog.children]
  .find((node) => node.attributes.id === "term-field");
const termsIn = (node) => all(node, "button").filter((button) => button.attributes.class === "term");
const touch = (mark) => mark.listeners.click({ preventDefault() {}, detail: 1 });
tap(rows(view)[0]);
await tick();
const editor = all(sheetBody, "details").find((one) => one.attributes.class === "editor");
"""


def test_every_editor_input_has_a_mark_with_its_help_that_leaves_the_input_alone():
    """#400 AC7: the mark is no part of a label; the field names the input and holds its help, without a link."""
    editor = _demo_editor()

    shown = _browser(EDITING + EDITOR_MARKS + """
        const seen = [];
        const plain = [];
        for (const control of [...all(editor, "input"), ...all(editor, "textarea")]) {
          const name = control.attributes["aria-label"];
          if (!name) { plain.push(control.parent.children.map(text).join("")); continue; }
          const wrapper = control.parent.tag === "label" ? control.parent.parent : control.parent;
          const [mark] = termsIn(wrapper);
          wrapper.rect = { top: 100, bottom: 300 };
          document.activeElement = null;
          touch(mark);
          const [title, explanation, ...rest] = field().children;
          seen.push({
            id: control.attributes.id ?? null, name, mark: text(mark), title: text(title), help: text(explanation),
            more: rest.length, label: mark.closest("label") !== null, focused: document.activeElement === control,
            below: field().style.top,
          });
          touch(mark);
        }
        await elapse();
        console.log(JSON.stringify({ seen, plain, posted }));
    """)

    helps = {
        **{f"draft-{key}": (value["label"], value["help"]) for key, value in editor["fields"].items()},
        "draft-first-year-end": (editor["period"]["label"], editor["period"]["help"]),
        None: (editor["phase"]["label"], editor["phase"]["help"]),
    }
    assert {one["id"]: (one["name"], one["help"]) for one in shown["seen"]} == helps
    assert len(shown["seen"]) == len(helps)
    for one in shown["seen"]:
        assert one["mark"] == one["title"] == one["name"], one
        assert (one["more"], one["label"], one["focused"]) == (0, False, False), one
    # A text field is explained below the input, which so stays visible.
    assert {one["below"] for one in shown["seen"] if one["id"]} == {"308px"}
    # Only the confirmation explains itself; no preview was asked, so no input changed.
    assert shown["plain"] == [editor["confirm_label"]]
    assert shown["posted"] == []


def test_a_field_in_the_sheet_keeps_the_unsaved_entries():
    """#400 AC4: a tap on a term neither redraws the sheet nor drops what was typed."""
    editor = _demo_editor()
    state = _preview(_draft(editor, fields={"margin": "30"}))

    shown = _browser(EDITING + EDITOR_MARKS + f"""
        replies = [[200, {json.dumps(state)}]];
        type("margin", "30");
        await elapse();
        const input = byId("draft-margin");
        const before = kpis();
        const results = termsIn(sheetBody).find((mark) => text(mark).startsWith("Wert je Aktie ("));
        touch(results);
        await tick();
        const explained = text(field().children[0]);
        const inDialog = field().parent === dialog;
        touch(results);
        press("Optimistisch");
        press("Basis");
        await elapse();
        console.log(JSON.stringify({{
          explained, inDialog, open: sheet.open, same: byId("draft-margin").attributes.value,
          kept: kpis().join() === before.join(), posted: posted.length, first: input.attributes.id,
        }}));
    """)

    assert shown == {
        "explained": "Wert je Aktie", "inDialog": True, "open": True, "same": "30", "kept": True,
        "posted": 1, "first": "draft-margin",
    }
