"""Tests for ``GET /api/companies`` and ``GET /api/analysis/…`` of the web app (#229).

The API is checked against the bundled demo snapshot, whose stored themes, key figures and
signal cards are what the Streamlit analysis tabs draw.
"""

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from conftest import real_copy
from fastapi.testclient import TestClient
from test_snapshot_source import (
    _copy_demo_snapshot,
    _load_manifest,
    _rewrite_core,
    _write_manifest,
)
from test_web_depot import _cells, _client
from test_web_shell import _run

from portfolio_dashboard.analysis_report import (
    ReportOrigin,
    SourceKind,
    UnavailableScenarios,
    bind_report,
    decode_report,
    encode_report,
)
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS
from portfolio_dashboard.exploration import view
from portfolio_dashboard.exploration.charts import (
    GENERIC_FAILURE,
    SIGNAL_AREA,
    TAB_GROUPS,
    VALUATION_AREA,
)
from portfolio_dashboard.exploration.help_texts import CONTEXT_TEXT
from portfolio_dashboard.exploration.key_figures_data import KeyFigure, KeyFiguresData
from portfolio_dashboard.exploration.signal_card_data import (
    SIGNAL_CARD_NOTE,
    SignalCardData,
)
from portfolio_dashboard.exploration.theme_data import (
    PanelData,
    SeriesData,
    ThemeData,
    slice_window,
)
from portfolio_dashboard.snapshot_source import (
    SNAPSHOT_UNAVAILABLE_MESSAGE,
    SnapshotCoordinator,
    SnapshotSource,
)
from portfolio_dashboard.treemap import (
    NOT_AVAILABLE,
    format_price,
    technical_reason_label,
)
from portfolio_dashboard.web.server import (
    ADHOC_HEADER,
    UNKNOWN_ADHOC_MESSAGE,
    create_app,
)
from portfolio_dashboard.web.views.adhoc import (
    ASSESSMENT_TITLE,
    LEGACY_OPPORTUNITIES_MISSING_TEXT,
    REJECTED_TEXT,
    SCENARIOS_UNAVAILABLE_TEXT,
    WEB_SOURCED_NOTE,
    DemoAdhocClient,
    assessment_report,
    assessment_view,
    facts_view,
)
from portfolio_dashboard.web.views.analysis import _key_figures, _signals, _theme_cell

NOT_COMPUTED = "Analysedaten noch nicht berechnet · Letzter Lauf: 23.10.2026, 12:00 UTC"
RISK = {"tab": "technik", "sub": "rendite-risiko"}


@pytest.fixture(scope="module")
def demo() -> TestClient:
    """Serve the bundled demo snapshot."""
    return _client(SnapshotSource.from_demo())


@pytest.fixture(scope="module")
def stored() -> SnapshotCoordinator:
    """Read the same demo snapshot without the web server."""
    return SnapshotCoordinator(SnapshotSource.from_demo())


def _analysis(client: TestClient, key: str = "MSFT", **params: object) -> dict:
    """Ask for one sub-area of a company."""
    response = client.get(f"/api/analysis/{key}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _themes(body: dict) -> dict[int, dict]:
    """Index the themes of an answer by number."""
    return {theme["number"]: theme for theme in body["themes"]}


def _patch_results(monkeypatch, key: str, change) -> None:
    """Change the stored analysis results of one company, keeping the others."""
    read = SnapshotCoordinator.analysis_results

    def patched(self, name):
        """Return changed results for ``key`` only."""
        results = read(self, name)
        return change(dict(results)) if name == key else results

    monkeypatch.setattr(SnapshotCoordinator, "analysis_results", patched)


def test_companies_come_in_streamlit_order_with_one_group_each(tmp_path, demo):
    """The Depot group wins over Watchlist, and both over the default selection."""
    body = demo.get("/api/companies").json()

    assert [(entry["key"], entry["name"], entry["group"]) for entry in body["companies"]] == [
        ("MSFT", "Microsoft", "standard"),
        ("ORCL", "Oracle", "standard"),
        ("9988.HK", "Alibaba", "standard"),
        ("SAP.DE", "SAP", "standard"),
    ]
    assert body["groups"] == [
        {"key": "depot", "label": "Depot"},
        {"key": "watchlist", "label": "Watchlist"},
        {"key": "standard", "label": "Standardauswahl"},
    ]

    # Streamlit starts with these comparisons, less the selected company.
    assert body["comparisons"] == ["MSFT", "ORCL", "9988.HK", "SAP.DE"]

    directory = _copy_demo_snapshot(tmp_path)
    sources = {"MSFT": ["default", "watchlist", "depot"], "ORCL": ["watchlist"], "SAP.DE": ["depot"]}

    def mutate(conn):
        """Register the companies with other origins."""
        conn.executemany(
            "UPDATE companies SET sources = ? WHERE key = ?",
            [(json.dumps(origins), key) for key, origins in sources.items()],
        )

    _rewrite_core(directory, mutate)
    changed = _client(SnapshotSource.from_dir(directory)).get("/api/companies").json()
    assert {entry["key"]: entry["group"] for entry in changed["companies"]} == {
        "MSFT": "depot", "ORCL": "watchlist", "9988.HK": "standard", "SAP.DE": "depot",
    }


def test_navigation_follows_the_theme_mapping_and_the_routes_of_the_browser(demo):
    """Tabs, sub-areas and numbers are those of #180, the keys those of ``router.js``."""
    tabs = demo.get("/api/analysis/navigation").json()["tabs"]

    assert {
        tab["name"]: {sub["name"]: tuple(sub["themes"]) for sub in tab["subs"]} for tab in tabs
    } == TAB_GROUPS
    assert {
        sub["name"]: sub["special"] for tab in tabs for sub in tab["subs"] if sub["special"]
    } == {SIGNAL_AREA: "signals", VALUATION_AREA: "valuation"}

    routes = _run(
        """
        const { TABS } = await load("router.js");
        console.log(JSON.stringify(TABS.filter((tab) => tab.subs).map((tab) => [tab.id, tab.subs])));
        """
    )
    assert [
        [tab["key"], {sub["key"]: sub["name"] for sub in tab["subs"]}] for tab in tabs
    ] == routes


def test_comparison_theme_overlays_three_companies_from_100(demo):
    """AC1: theme 5 with two peers has three series that start at 100 on the same day."""
    body = _analysis(demo, **RISK, compare="ORCL,SAP.DE")

    assert [theme["number"] for theme in body["themes"]] == [1, 5, 6, 7, 8, 13]
    assert {theme["status"] for theme in body["themes"]} == {"ok"}
    series = _themes(body)[5]["panels"][0]["series"]
    assert [item["name"] for item in series] == ["Microsoft (MSFT)", "Oracle (ORCL)", "SAP (SAP.DE)"]
    assert [item["y"][0] for item in series] == [100, 100, 100]
    assert len({item["x"][0] for item in series}) == 1
    assert _themes(body)[8]["panels"][0]["labels"] == [item["name"] for item in series]


def test_window_cuts_a_slice_theme_and_other_controls_choose_a_stored_variant(demo, stored):
    """AC2: ``months`` cuts theme 30; theme 33 is the variant of all three controls."""
    results = stored.analysis_results("MSFT")
    full = ThemeData.from_json(results["theme:30:default"])
    theme = _themes(_analysis(demo, tab="technik", sub="trend-marken", months=12))[30]

    assert theme["panels"] == json.loads(slice_window(full, 12).to_json())["panels"]
    for shown, whole in zip(theme["panels"][0]["series"], full.panels[0].series, strict=True):
        assert 0 < len(shown["x"]) < len(whole.x)
        assert shown["x"][-1] == whole.x[-1]
        start = pd.Timestamp(whole.x[-1]) - pd.DateOffset(months=12)
        assert pd.Timestamp(shown["x"][0]) >= start

    for currency, total, basis, months in (("EUR", True, "total", 12), ("USD", False, "price", 36)):
        body = _analysis(
            demo, tab="technik", sub="momentum", currency=currency, total=total, months=months,
        )
        variant = json.loads(results[f"theme:33:{currency}:{basis}:{months}"])
        assert _themes(body)[33]["panels"] == variant["panels"]


def test_switching_controls_loads_no_file_again():
    """AC2: every company file is read once, whatever currency, basis or window follows."""
    reads = Counter()

    class CountingSource(SnapshotSource):
        """Count every object lookup before the byte cache of the source."""

        def read_object(self, entry, *, live=False):
            """Record the lookup and serve the synthetic object."""
            reads[entry["object"].rsplit("-", 1)[0]] += 1
            return super().read_object(entry, live=live)

    client = _client(CountingSource.from_demo())
    _analysis(client)
    assert reads == {"core": 1, "analysis/MSFT": 1}

    first = _analysis(client, **RISK, compare="ORCL,SAP.DE")
    loaded = {"core": 1, "analysis/MSFT": 1, "analysis/ORCL": 1, "analysis/SAP.DE": 1}
    assert reads == loaded

    second = _analysis(client, **RISK, compare="ORCL,SAP.DE", currency="USD")
    _analysis(client, **RISK, compare="ORCL,SAP.DE", currency="USD", total=False, months=60)
    assert _themes(first)[5]["panels"] != _themes(second)[5]["panels"]
    assert reads == loaded


def test_peers_are_loaded_only_for_comparison_themes():
    """A sub-area without comparison themes does not wait for the files of the peers."""
    loaded = []

    class RecordingSource(SnapshotSource):
        """Record which objects are looked up."""

        def read_object(self, entry, *, live=False):
            """Record the lookup and serve the synthetic object."""
            loaded.append(entry["object"])
            return super().read_object(entry, live=live)

    _analysis(_client(RecordingSource.from_demo()), tab="technik", sub="momentum", compare="ORCL")

    assert not [name for name in loaded if "ORCL" in name]


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"compare": "MSFT,ORCL,SAP.DE,9988.HK"}, "höchstens drei Vergleichsfirmen"),
        ({"tab": "depot"}, "Unbekannter Bereich"),
        ({"tab": "sentiment", "sub": "signale"}, "Unbekannter Bereich"),
        ({"currency": "CHF"}, "Währungen EUR, USD"),
        ({"months": 7}, "Zeiträume 6, 12, 36, 60 Monate"),
        ({"months": "jahr"}, "Zeiträume 6, 12, 36, 60 Monate"),
        ({"total": "ja"}, "Gesamtrendite"),
    ],
)
def test_unknown_controls_are_rejected_with_a_german_message(demo, params, message):
    """AC3: four comparison keys, like any unknown control, are a 422."""
    response = demo.get("/api/analysis/MSFT", params=params)

    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_unknown_or_not_yet_computed_company_is_404_with_the_last_run(tmp_path, demo):
    """AC4: an unregistered key and a registered company without a file get the same note."""
    unknown = demo.get("/api/analysis/UNBEKANNT")
    assert (unknown.status_code, unknown.json()["detail"]) == (404, NOT_COMPUTED)

    directory = _copy_demo_snapshot(tmp_path)
    manifest = _load_manifest(directory)
    del manifest["files"]["analysis/ORCL"]
    _write_manifest(directory, manifest)
    client = _client(SnapshotSource.from_dir(directory))

    assert "ORCL" in [entry["key"] for entry in client.get("/api/companies").json()["companies"]]
    missing = client.get("/api/analysis/ORCL")
    assert (missing.status_code, missing.json()["detail"]) == (404, NOT_COMPUTED)

    # As a peer it explains the comparison themes and leaves the others alone.
    themes = _themes(_analysis(client, **RISK, compare="ORCL"))
    reason = "n. v. – Vergleichsdaten für Oracle fehlen oder sind ungültig."
    assert {number: theme["reason"] for number, theme in themes.items()} == {
        1: "", 5: reason, 6: reason, 7: reason, 8: reason, 13: "",
    }


def test_unreadable_company_file_is_named_and_does_not_break_another_company(tmp_path):
    """A damaged file makes its company unavailable and, as a peer, only the comparison."""
    directory = _copy_demo_snapshot(tmp_path)
    entry = _load_manifest(directory)["files"]["analysis/ORCL"]
    real_copy(directory / entry["object"]).write_bytes(b"corrupt")
    client = _client(SnapshotSource.from_dir(directory))

    assert _analysis(client, "ORCL") == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}
    themes = _themes(_analysis(client, **RISK, compare="ORCL"))
    assert themes[1]["status"] == "ok"
    assert "Vergleichsdaten für Oracle fehlen" in themes[5]["reason"]


def test_comparison_ignores_the_company_itself_and_repeated_keys(demo):
    """A link keeps its peers when the company changes to one of them."""
    own = _themes(_analysis(demo, **RISK, compare="MSFT"))
    assert own == _themes(_analysis(demo, **RISK))
    assert len(own[5]["panels"][0]["series"]) == 1

    twice = _themes(_analysis(demo, **RISK, compare="ORCL,MSFT,ORCL"))
    assert len(twice[5]["panels"][0]["series"]) == 2


def test_unknown_peer_is_named_instead_of_dropped(demo):
    """A key that is no longer in the snapshot does not vanish from the comparison silently."""
    themes = _themes(_analysis(demo, **RISK, compare="ALT"))

    assert themes[5]["status"] == "unavailable"
    assert themes[5]["reason"] == "n. v. – Vergleichsdaten für ALT fehlen oder sind ungültig."


@pytest.mark.parametrize("key", ["MSFT", "ORCL", "9988.HK", "SAP.DE"])
def test_header_and_signal_card_carry_the_stored_texts(demo, stored, key):
    """Key figures and signals read as in Streamlit; every "n. v." has a reason."""
    body = _analysis(demo, key, tab="technik")
    figures, card = stored.analysis_header(key)

    assert (body["tab"], body["sub"], body["themes"]) == ("technik", "signale", [])
    assert body["company"]["key"] == key
    assert [
        (tile["label"], tile["display"], tile["delta"] and tile["delta"]["display"])
        for tile in body["key_figures"]["figures"]
    ] == [(figure.label, figure.value, figure.delta) for figure in figures.figures]
    assert [tile["term"] for tile in body["key_figures"]["figures"]] == [
        f"begriff-{name}"
        for name in ("kursentwicklung", "hoch-52w", "kgv", "fcf-marge", "roic", "dividendenrendite")
    ]
    assert [
        (field["label"], field["display"], field["detail"]) for field in body["signals"]["fields"]
    ] == [(field.label, field.value, field.detail) for field in card.fields]
    # #401 AC6: no label names a term the handbook lacks.
    marked = [*body["key_figures"]["figures"], *body["signals"]["fields"]]
    assert {item["term"] for item in marked if "term" in item} <= set(demo.get("/api/handbook/terms").json())
    # The stored technical help stays on the server; the field only says how old the figure is.
    assert all(
        tile["help"] is None or (tile["help"] in figure.help and len(tile["help"]) < 50)
        for tile, figure in zip(body["key_figures"]["figures"], figures.figures, strict=True)
    )
    assert body["signals"]["note"] == SIGNAL_CARD_NOTE
    assert body["signals"]["reason"] == card.reason
    for cell, field in zip(body["signals"]["fields"], card.fields, strict=True):
        assert cell.get("reason") == (
            technical_reason_label(field.reason) if NOT_AVAILABLE in field.value else None
        )
    missing = [cell for cell in _cells(body) if cell["display"].startswith(NOT_AVAILABLE)]
    assert missing
    assert all(cell["tone"] == "na" and cell["reason"] for cell in missing)


def test_signal_card_terms_still_lead_to_every_former_handbook_section(demo, stored):
    """#401 AC3: each section the card linked is the "Mehr im Handbuch" of one of its terms."""
    anchors = {
        "trend", "rsi", "unterstuetzungen", "widerstaende", "hoch-52w", "kreuzungen", "sma200",
        "momentum", "boden-kandidat",
    }
    fields = _analysis(demo, tab="technik")["signals"]["fields"]
    terms = demo.get("/api/handbook/terms").json()

    assert {field.anchor for field in stored.analysis_header("MSFT")[1].fields} == anchors
    assert anchors <= {terms[field["term"]]["detail"] for field in fields if "term" in field}
    assert [field["label"] for field in fields if "term" not in field] == ["Kurs"]


@pytest.mark.parametrize(
    ("label", "help_text", "term", "detail"),
    [
        ("Kurs · seit 01.02.2026", "Letzter Schlusskurs am 30.10.2026 in Handelswährung.",
         "begriff-kursentwicklung", "Letzter Schlusskurs am 30.10.2026"),
        ("Abstand zum Hoch · seit 01.02.2026",
         "… (12,00 USD am 03.03.2026, Stand 30.10.2026; kürzere Historie); Kurve: …",
         "begriff-hoch-52w", "Stand 30.10.2026; kürzere Historie"),
        ("Dividendenrendite", "Ex-Dividenden / Kurs. Yahoo meldet keine.", "begriff-dividendenrendite", None),
        ("Neue Kennzahl", "Stand 30.10.2026.", None, "Stand 30.10.2026"),
    ],
)
def test_key_figure_takes_its_term_and_date_from_label_and_help(label, help_text, term, detail):
    """#401: the label names the term, the field only the date of the stored help."""
    [tile] = _key_figures(KeyFiguresData((KeyFigure(label, "1", help=help_text),)))["figures"]

    assert (tile.get("term"), tile["help"]) == (term, detail)


def test_gap_of_a_key_figure_names_only_its_reason(demo):
    """#401 AC2: the reason stands without the definition; a figure stored without one still has its help."""
    help_text = "Definition. Stand 30.06.2026: Verlust."
    new, old = _key_figures(KeyFiguresData((
        KeyFigure("KGV", help=help_text, reason="Stand 30.06.2026: Verlust."),
        KeyFigure("KGV", help=help_text),
    )))["figures"]

    assert (new["reason"], new["help"]) == ("Stand 30.06.2026: Verlust.", "Stand 30.06.2026")
    assert (old["reason"], old["help"]) == (help_text, "Stand 30.06.2026")


def test_snapshot_stored_before_the_reason_field_still_renders(tmp_path):
    """#401 AC2: key figures of an older snapshot lack ``reason``."""
    def drop_reasons(conn):
        """Rewrite every stored header into the old form."""
        rows = conn.execute("SELECT rowid, payload FROM results WHERE name = 'key_figures'").fetchall()
        for rowid, payload in rows:
            data = json.loads(payload)
            for figure in data["figures"]:
                del figure["reason"]
            conn.execute("UPDATE results SET payload = ? WHERE rowid = ?", (json.dumps(data), rowid))

    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, drop_reasons)

    figures = _analysis(_client(SnapshotSource.from_dir(directory)), "SAP.DE")["key_figures"]["figures"]

    missing = [figure for figure in figures if figure["display"] == NOT_AVAILABLE]
    assert missing and all(figure["reason"] and figure["term"] for figure in missing)


def test_signal_card_is_part_of_its_own_sub_area_only(demo):
    """Theme sub-areas deliver themes and the key figures, not the card."""
    body = _analysis(demo, tab="fundamental", sub="bewertung")

    assert body["signals"] is None
    assert [theme["number"] for theme in body["themes"]] == [26, 12, 27]
    assert body["key_figures"]["figures"]


@pytest.mark.parametrize(
    ("delta", "tone"),
    [("+6,5 %", "up"), ("-0,1 Pp.", "down"), ("+0,0 Pp.", "neutral"), ("-0,0 %", "neutral")],
)
def test_change_of_a_key_figure_has_the_tone_of_its_sign(delta, tone):
    """A change that rounds to zero is neither a gain nor a loss."""
    tiles = _key_figures(KeyFiguresData((KeyFigure("ROIC", "1,0 %", delta),)))["figures"]

    assert tiles[0]["delta"] == {"display": delta, "value": None, "tone": tone}


def test_missing_header_and_card_name_their_reason():
    """Without stored tiles or fields the answer says why instead of showing nothing."""
    assert _key_figures(None) == {
        "figures": [], "reason": "n. v. – Kennzahlen fehlen im Snapshot.",
    }
    assert _key_figures(KeyFiguresData((), "n. v. – Grund"))["reason"] == "n. v. – Grund"
    assert _signals(None)["reason"] == "n. v. – Technische Signale fehlen im Snapshot."
    assert _signals(SignalCardData(())) == _signals(None)
    warned = _signals(SignalCardData((), "n. v. – Grund"))
    assert (warned["fields"], warned["reason"]) == ([], "n. v. – Grund")


def test_invalid_stored_card_makes_the_company_unavailable(tmp_path):
    """The core file is damaged for this company, as Streamlit warns."""
    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute(
        "UPDATE results SET payload = '\"invalid card\"' WHERE name = 'signal_card'"
    ))

    body = _analysis(_client(SnapshotSource.from_dir(directory)))

    assert body == {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}


def test_missing_and_unreadable_themes_are_unavailable_with_a_reason(demo, monkeypatch):
    """One bad theme keeps its place and leaves its neighbours readable."""

    def change(results):
        """Drop theme 26 and damage theme 12."""
        del results["theme:26:default"]
        return {**results, "theme:12:default": '{"panels": [{}]}'}

    _patch_results(monkeypatch, "MSFT", change)
    themes = _themes(_analysis(demo, tab="fundamental", sub="bewertung"))

    assert (themes[26]["status"], themes[26]["reason"]) == (
        "unavailable", "n. v. – Thema fehlt im Snapshot.",
    )
    assert (themes[12]["status"], themes[12]["reason"]) == ("unavailable", GENERIC_FAILURE)
    assert themes[12]["title"] == "Historisches KGV"
    assert themes[27]["status"] == "ok"


def test_invalid_stored_chart_number_stays_local_to_its_theme(demo, monkeypatch):
    """A corrupt chart number is reported on its card and leaves its sibling available."""
    broken = ThemeData(26, "Fehlerhaft", panels=[PanelData(
        "line", "Preis", series=[SeriesData("Kurs", ["2026-01-03"], ["unlesbar"])],
    )])
    _patch_results(monkeypatch, "MSFT", lambda results: {**results, "theme:26:default": broken.to_json()})
    themes = _themes(_analysis(demo, tab="fundamental", sub="bewertung"))

    assert (themes[26]["status"], themes[26]["reason"]) == ("unavailable", GENERIC_FAILURE)
    assert themes[27]["status"] == "ok"


def test_theme_names_its_source_and_falls_back_to_the_first_sentence_of_the_note(
    tmp_path, demo, monkeypatch
):
    """Card texts are those of Streamlit; only the bundled demo is called synthetic."""
    theme = ThemeData(20, "Bilanz", note="Berichtswährung USD. Erster Satz. Zweiter Satz.")
    own = ThemeData(21, "Kapital", note="Notiz.", takeaway="Eigene Aussage.")
    _patch_results(monkeypatch, "MSFT", lambda results: {
        **results, "theme:20:default": theme.to_json(), "theme:21:default": own.to_json(),
    })
    params = {"tab": "fundamental", "sub": "kapital-bilanz"}

    shown = _themes(_analysis(demo, **params))
    assert shown[20]["takeaway"] == "Erster Satz."
    assert shown[21]["takeaway"] == "Eigene Aussage."
    assert shown[20]["source"] == "Synthetische Demonstration"

    real = _client(SnapshotSource.from_dir(_copy_demo_snapshot(tmp_path)))
    assert _themes(_analysis(real, **params))[20]["source"] == "Yahoo Finance / yfinance"


def test_trend_api_formats_stored_points_and_details(demo, monkeypatch):
    """The browser receives a formatted price, the exact source value and the stored calendar day."""
    price = Decimal("1234.565")
    stamp = "2026-01-03T23:30:00-05:00"
    theme = ThemeData(30, "Trend", panels=[PanelData(
        "line", "Preis", unit="USD", series=[SeriesData("SMA50", [stamp], [price])],
    )])
    _patch_results(monkeypatch, "MSFT", lambda results: {**results, "theme:30:default": theme.to_json()})

    panel = _themes(_analysis(demo, tab="technik", sub="trend-marken"))[30]["panel_views"][0]
    assert panel["hover"][0][0] == {"display": format_price(price, "USD"), "value": str(price), "tone": "neutral"}
    assert panel["details"]["rows"][0][1] == {"display": "1.234,565", "value": str(price), "tone": "neutral"}
    assert panel["x_values"][0] == {"display": "03.01.2026", "value": stamp, "tone": "neutral"}


@pytest.mark.parametrize(
    ("value", "kind", "display"),
    [
        (9.634689689135723, "number", "9,6347"),
        (12.5000000001, "number", "12,5"),
        (1234567.0, "number", "1.234.567,0"),
        (0.00001234, "number", "0,00001234"),
        ("0.123456", "decimal", "0,123456"),
    ],
)
def test_table_floats_show_at_most_four_decimals_and_keep_the_stored_value(value, kind, display):
    """Theme tables round floats as Streamlit's do; exact decimals, tiny values and the CSV value stay whole."""
    assert _theme_cell(value, kind) == {"display": display, "value": value, "tone": "neutral"}


def test_without_a_snapshot_or_companies_both_endpoints_say_so(tmp_path):
    """No snapshot and an empty registry answer with a German message."""
    empty = _client(SnapshotSource.from_dir(tmp_path / "none"))
    unavailable = {"available": False, "message": SNAPSHOT_UNAVAILABLE_MESSAGE}
    assert empty.get("/api/companies").json() == unavailable
    assert _analysis(empty) == unavailable

    directory = _copy_demo_snapshot(tmp_path)
    _rewrite_core(directory, lambda conn: conn.execute("DELETE FROM companies"))
    client = _client(SnapshotSource.from_dir(directory))
    assert client.get("/api/companies").json() == {
        "available": False, "message": "Keine Unternehmen im Snapshot verfügbar.",
    }
    assert client.get("/api/analysis/MSFT").status_code == 404


def test_help_carries_the_texts_of_streamlit(demo):
    """#335: glossary and classification are shared; only the operation is worded for the web app.

    #403 AC4: the glossary of key figures is left out, the marks and the handbook explain it.
    """
    body = demo.get("/api/analysis-help").json()

    glossary = (Path(view.__file__).with_name("glossary.md")).read_text(encoding="utf-8")
    assert [section["title"] for section in body["glossary"]] == [
        f"Glossar – {line[3:]}" for line in glossary.splitlines()
        if line.startswith("## ") and line != "## Kennzahlen"
    ]
    assert all(section["body"] in glossary for section in body["glossary"])
    assert body["usage"]["title"] == "Bedienung und Einordnung"
    assert CONTEXT_TEXT in body["usage"]["body"]
    assert "Doppelklick" not in body["usage"]["body"]


# Ad-hoc analysis of the demo (#156)

ADHOC = "/api/adhoc/requests"


def _browser_session() -> TestClient:
    """Serve the demo to one browser in the Tailnet."""
    return TestClient(create_app(SnapshotSource.from_demo()), client=("100.101.1.2", 50000))


def _file(client: TestClient, headers: dict, **body: object) -> tuple[str, dict]:
    """File one request and return its id and the session header."""
    response = client.post(ADHOC, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"], {ADHOC_HEADER: response.json()["capability"]}


def _states(client: TestClient, request_id: str, headers: dict) -> list[tuple[str, str]]:
    """Ask until the request is final."""
    states = []
    for _ in range(5):
        answer = client.get(f"{ADHOC}/{request_id}", headers=headers).json()
        states.append((answer["status"], answer["label"]))
        if answer["final"]:
            break
    return states


def _finished(client: TestClient, headers: dict, **body: object) -> tuple[str, dict, dict]:
    """File a request, wait for it and return id, header and result."""
    request_id, headers = _file(client, headers, **body)
    assert _states(client, request_id, headers) == [("queued", "wartet"), ("running", "läuft"), ("done", "fertig")]
    response = client.get(f"{ADHOC}/{request_id}/result", headers=headers)
    assert response.status_code == 200, response.text
    return request_id, headers, response.json()["result"]


def _rows(view: dict, title: str) -> dict[str, list[dict]]:
    """Index one table of a facts view by its row labels."""
    [table] = [table for table in view["tables"] if table["title"] == title]
    return {row[0]: row[1:] for row in table["rows"]}


def test_only_the_demo_offers_the_adhoc_controls(tmp_path, demo):
    """Without the operator's opt-in a real server offers no ad-hoc controls."""
    offered = demo.get("/api/companies").json()["adhoc"]
    assert "ETF" in offered["note"] and offered["live"] is False

    real = _client(SnapshotSource.from_dir(_copy_demo_snapshot(tmp_path)))

    assert "adhoc" not in real.get("/api/companies").json()


def test_demo_adhoc_facts_are_dated_german_cells_with_reasons():
    """AC2 and AC4: an invented listing with dated facts, reverse DCF and "n. v." with a reason."""
    client = _browser_session()

    _, _, view = _finished(client, {}, kind="facts", ticker=" orcl ")

    assert view["ticker"] == "ORCL"
    assert view["note"].startswith("Synthetische Demonstration")
    assert view["as_of"] == "31.10.2026, 12:00 UTC"
    assert view["valuation"]["note"] is None
    assert "Kürzel ORCL, Börsenplatz NYQ" in view["valuation"]["form"]["facts"]
    assert "statements" not in view
    price = _rows(view, "Kurs")["Letzter Schlusskurs"]
    assert [cell["display"] for cell in price] == ["181,58 USD", "30.10.2026", "Synthetisch"]
    assert _rows(view, "Umsatz")["Umsatzwachstum GJ 2026"][0]["display"] == "8,64 %"
    assert _rows(view, "Umsatz")["Umsatz GJ 2026"][0]["display"] == "220,00 Mrd. USD"
    assert _rows(view, "Reverse DCF")["Eingepreistes FCF-Wachstum bei 10 % Rendite"][0]["display"] == "7,20 %"
    missing = _rows(view, "Bewertungskennzahlen")["KGV (erwartet)"][0]
    assert missing == {
        "display": "n. v.", "value": None, "tone": "na",
        "reason": "Nicht in den Angaben des Anbieters enthalten.",
    }
    assert all(cell["display"] for table in view["tables"] for row in table["rows"] for cell in row[1:])


def test_demo_adhoc_bank_has_facts_but_no_valuation():
    """A specific limitation takes the place of the valuation."""
    _, _, view = _finished(_browser_session(), {}, kind="facts", ticker="bank")

    assert view["valuation"] == {
        "form": None,
        "note": "Für Banken ist der DCF-Rechner nicht geeignet.",
    }


@pytest.mark.parametrize(
    ("ticker", "code", "reason"),
    [
        ("ETF", "adhoc_not_equity", "Nicht unterstützt: Die Ad-hoc-Analyse gilt nur für Aktien."),
        ("FEHLER", "adhoc_data_unavailable", "Für dieses Kürzel sind keine Daten verfügbar."),
    ],
)
def test_demo_adhoc_unsupported_or_unavailable_data_has_a_german_reason(ticker, code, reason):
    """AC2: a failed request names why and has no result."""
    client = _browser_session()
    request_id, headers = _file(client, {}, kind="facts", ticker=ticker)

    assert _states(client, request_id, headers)[-1] == ("failed", f"fehlgeschlagen: {reason}")

    answer = client.get(f"{ADHOC}/{request_id}", headers=headers).json()
    assert (answer["code"], answer["reason"]) == (code, reason)
    assert client.get(f"{ADHOC}/{request_id}/result", headers=headers).status_code == 404


def test_demo_assessment_has_title_sources_timestamps_model_and_skill_version():
    """AC3: every statement names its sources; a number from the web alone is marked."""
    client = _browser_session()
    facts_id, headers, _ = _finished(client, {}, kind="facts", ticker="ORCL")

    _, _, view = _finished(client, headers, kind="assessment", ticker="ORCL", facts_id=facts_id, consent=True)

    assert (view["title"], view["rejected"]) == (ASSESSMENT_TITLE, None)
    assert view["meta"] == [
        "Modell: Demo (kein Modellaufruf)", "Skill-Version: 3", "Stand der Fakten: 31.10.2026, 12:00 UTC",
    ]
    assert [section["title"] for section in view["sections"]][:6] == [
        "Zusammenfassung", "Geschäftsmodell", "Chancen", "Risiken", "Plausibilität", "Ereignisse",
    ]
    statements = [statement for section in view["sections"] for statement in section["statements"]]
    assert all(statement["sources"] for statement in statements)
    assert statements[0]["sources"][0] == {
        "text": "Umsatz GJ 2026: 220,00 Mrd. USD · 30.06.2026 · Synthetisch", "url": None,
    }
    flagged = [statement["text"] for statement in statements if statement["flag"] == WEB_SOURCED_NOTE]
    assert flagged == ["Ein einzelner Großkunde soll für 40 % des Umsatzes stehen."]
    assert view["drivers"]["header"] == ["Treiber", "Vorsichtig", "Basis", "Optimistisch"]
    wacc = next(row for row in view["drivers"]["rows"] if row[0] == "Kapitalkosten (WACC)")
    assert [cell["display"] for cell in wacc[1:]] == ["10,00 %", "9,00 %", "8,00 %"]
    # The first growth value covers two fiscal years at 8 % each, and the caption says so (#409).
    growth = next(row for row in view["drivers"]["rows"] if row[0].startswith("Umsatzwachstum"))
    assert growth[2]["display"].startswith("16,64 % · 8,00 %")
    assert "erste Wert das gesamte Wachstum seit dem letzten berichteten" in view["drivers"]["caption"]


def test_demo_assessment_needs_consent_and_finished_facts_of_the_same_session():
    """AC3: without the ticked consent or for other facts nothing is filed."""
    client = _browser_session()
    facts_id, mine, _ = _finished(client, {}, kind="facts", ticker="ORCL")
    pending_id, _ = _file(client, mine, kind="facts", ticker="MSFT")
    _, theirs = _file(client, {}, kind="facts", ticker="ORCL")
    wanted = {"kind": "assessment", "ticker": "ORCL", "facts_id": facts_id, "consent": True}

    refused = [
        ({**wanted, "consent": False}, mine),
        ({key: value for key, value in wanted.items() if key != "consent"}, mine),
        ({**wanted, "consent": "true"}, mine),
        (wanted, theirs),
        (wanted, {}),
        ({**wanted, "ticker": "MSFT"}, mine),
        ({**wanted, "ticker": "MSFT", "facts_id": pending_id}, mine),
        ({**wanted, "facts_id": None}, mine),
    ]

    for body, headers in refused:
        assert client.post(ADHOC, json=body, headers=headers).status_code == 422, body
    first, _ = _file(client, mine, **wanted)
    # A second request for the same facts joins the pending one.
    assert _file(client, mine, **wanted)[0] == first
    assert client.get(f"{ADHOC}/{first}", headers=theirs).json() == {"detail": UNKNOWN_ADHOC_MESSAGE}


def test_demo_discarded_assessment_has_no_result():
    """AC3: a discarded answer is reported, and there is nothing to fetch."""
    client = _browser_session()
    facts_id, headers, _ = _finished(client, {}, kind="facts", ticker="VERWORFEN")
    request_id, _ = _file(
        client, headers, kind="assessment", ticker="VERWORFEN", facts_id=facts_id, consent=True,
    )

    assert _states(client, request_id, headers)[-1] == ("failed", f"fehlgeschlagen: {REJECTED_TEXT}")

    assert REJECTED_TEXT.startswith("Ergebnis verworfen")
    assert client.get(f"{ADHOC}/{request_id}/result", headers=headers).status_code == 404


def _stored_demo_answer() -> tuple[dict, dict]:
    """Return the stored assessment and its bundle, as the demo consumer writes them."""
    consumer = DemoAdhocClient(lambda: datetime(2026, 10, 31, tzinfo=UTC))
    facts, capability = consumer.submit("facts", "ORCL")
    for _ in range(3):
        consumer.status(facts.id, capability)
    job, _ = consumer.submit("assessment", "ORCL", capability, facts_id=facts.id, consent=True)
    for _ in range(3):
        consumer.status(job.id, capability)
    return consumer._store.result(job.id), consumer._store.result(facts.id)["bundle"]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda result: result["output"]["summary"][0].update(fact_ids=["fund.ebit.FY1999"]),
        lambda result: result["output"]["risks"][0].update(text="Geheime Modellaussage mit 999 %."),
        lambda result: result["output"].update(summary="Geheime Modellaussage"),
        lambda result: result["output"]["summary"][0].update(text="\ud800"),
        lambda result: result.pop("model"),
        lambda result: result.update(as_of=None),
        lambda result: result.update(output=None),
        # The validator has no upper bound for this driver, but nobody can read such a number.
        lambda result: result["output"]["scenario_drivers"]["base"].update(nwc_pct_revenue_change=1e30),
    ],
)
def test_assessment_view_draws_nothing_the_validator_rejects(tamper):
    """AC3: a rejected or unreadable result shows no model content."""
    result, bundle = _stored_demo_answer()
    assert assessment_view(result, bundle)["rejected"] is None

    tamper(result)

    assert assessment_view(result, bundle) == {"title": ASSESSMENT_TITLE, "rejected": REJECTED_TEXT}


def test_web_sourced_number_in_the_reason_of_an_investment_phase_is_marked():
    """AC3: the reason stands in the table of drivers and carries the same note as a statement."""
    result, bundle = _stored_demo_answer()
    base = result["output"]["scenario_drivers"]["base"]
    base["investment_phase_reason"] = "Der Ausbau kostet 55 Mrd. USD."
    base["rationale"]["urls"] = ["https://example.com/demo/ausbau"]

    reasons = assessment_view(result, bundle)["drivers"]["rows"][-1][1:]

    assert [cell["display"] for cell in reasons] == [
        "keiner", f"Der Ausbau kostet 55 Mrd. USD. ({WEB_SOURCED_NOTE})", "keiner",
    ]


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("currency_mismatch", "Handels- und Berichtswährung unterscheiden sich."),
        ("missing: SEC EDGAR companyfacts: no annual fact", "Fehlt beim Anbieter oder ist dort unbrauchbar."),
        ("edgar_adr_unsupported", "SEC-Daten werden für ADRs nicht abgerufen."),
        ("edgar_cik_not_found", "Nicht verfügbar (edgar_cik_not_found)."),
        (None, "Nicht verfügbar (ohne Angabe)."),
    ],
)
def test_missing_adhoc_fact_names_its_reason_in_german(code, reason):
    """AC2: a fact without a value is "n. v." with a reason, never zero."""
    _, bundle = _stored_demo_answer()
    bundle["sections"]["price"][0].update(value=None, reason=code)

    cell = _rows(facts_view({"bundle": bundle}), "Kurs")["Börsenwert"][0]

    assert (cell["display"], cell["reason"]) == ("n. v.", reason)


@pytest.mark.parametrize("code", [
    "history_unavailable", "calendar_incomplete", "exchange_timezone_mismatch",
    "missing_current_close", "unexpected_gap", "invalid_history",
])
def test_completed_session_reasons_have_german_texts(code):
    """#264: none of the price reasons reaches the page as a raw code."""
    _, bundle = _stored_demo_answer()
    bundle["sections"]["price"][0].update(value=None, reason=code)

    cell = _rows(facts_view({"bundle": bundle}), "Kurs")["Börsenwert"][0]

    assert code not in cell["reason"]


def test_demo_adhoc_records_expire_after_24_hours_and_are_dropped():
    """The demo keeps its records in memory, so they must not pile up."""
    moment = [datetime(2026, 10, 31, tzinfo=UTC)]
    consumer = DemoAdhocClient(lambda: moment[0])
    old, capability = consumer.submit("facts", "ORCL")
    for _ in range(3):
        consumer.status(old.id, capability)
    moment[0] += timedelta(hours=23)
    young, _ = consumer.submit("facts", "MSFT", capability)
    moment[0] += timedelta(hours=1)

    assert consumer.status(old.id, capability) is None
    assert consumer.result(old.id, capability) is None
    consumer.cleanup()

    assert {request_id for _, request_id in consumer._store._records} == {young.id}


def test_assessment_report_maps_v2_opportunities_and_round_trips():
    """AC1 (#538): v2 opportunities map with citations and round-trip through analysis_report v1."""
    result, bundle = _stored_demo_answer()
    mapped = assessment_report(
        result,
        bundle,
        run_id="run-538-v2",
        facts_id=result["facts_id"],
        bundle_facts_id=result["facts_id"],
    )

    assert mapped.opportunities_reason is None
    assert mapped.output_schema_version == 2
    assert mapped.skill_version == 3
    assert mapped.model == result["model"]
    assert mapped.report.opportunities
    assert mapped.report.summary
    assert mapped.report.risks
    assert mapped.report.listing.symbol == bundle["ticker"]
    assert mapped.report.listing.venue == "NYQ"
    assert mapped.report.listing.currency == "USD"
    assert mapped.report.metrics.last_close.unit == "USD/share"
    assert mapped.report.scenarios == UnavailableScenarios(
        origin="web_assessment",
        reason=SCENARIOS_UNAVAILABLE_TEXT,
        as_of=datetime.fromisoformat(bundle["as_of"]),
    )

    encoded = encode_report(mapped.report)
    decoded = decode_report(encoded)
    assert decoded == mapped.report
    ingested = bind_report(
        decoded,
        origin=ReportOrigin.WEB_ASSESSMENT,
        archived_at=datetime(2026, 10, 31, 12, 5, tzinfo=UTC),
    )
    assert ingested.origin is ReportOrigin.WEB_ASSESSMENT


def test_assessment_report_rejects_nonexistent_opportunity_fact():
    """AC1 (#538): a claim in opportunities citing an unknown fact is rejected before archival."""
    result, bundle = _stored_demo_answer()
    result["output"]["opportunities"].append(
        {"text": "Erfundene Chance.", "fact_ids": ["fund.ebit.FY1999"], "urls": []}
    )

    with pytest.raises(ValueError, match="unknown_fact_id"):
        assessment_report(
            result,
            bundle,
            run_id="run-538-bad-opp",
            facts_id=result["facts_id"],
            bundle_facts_id=result["facts_id"],
        )


def test_legacy_v1_assessment_stays_readable_with_missing_opportunities_reason():
    """AC2 (#538): legacy v1 keeps an empty opportunities list and explicit reason, never scenarios."""
    result, bundle = _stored_demo_answer()
    result["output"]["schema_version"] = 1
    del result["output"]["opportunities"]
    result["skill_version"] = 2

    view = assessment_view(result, bundle)
    assert view["rejected"] is None
    chancen = next(section for section in view["sections"] if section["title"] == "Chancen")
    assert chancen["statements"] == [{"text": LEGACY_OPPORTUNITIES_MISSING_TEXT, "flag": None, "sources": []}]

    mapped = assessment_report(
        result,
        bundle,
        run_id="run-538-v1",
        facts_id=result["facts_id"],
        bundle_facts_id=result["facts_id"],
    )
    assert mapped.output_schema_version == 1
    assert mapped.skill_version == 2
    assert mapped.report.opportunities == ()
    assert mapped.opportunities_reason == LEGACY_OPPORTUNITIES_MISSING_TEXT
    assert decode_report(encode_report(mapped.report)) == mapped.report


def test_assessment_report_binds_facts_id_preserves_warnings_and_excludes_private_data():
    """AC3 (#538): two bundles for the same symbol cannot swap; private markers never enter the report."""
    result, bundle = _stored_demo_answer()
    other_bundle = {
        **bundle,
        "as_of": "2026-10-31T13:00:00+00:00",
        "sections": {
            **bundle["sections"],
            "price": [
                {**fact, "value": 999.0} if fact["id"] == "price.last_close" else fact
                for fact in bundle["sections"]["price"]
            ],
        },
    }
    with pytest.raises(ValueError, match="facts_id_mismatch"):
        assessment_report(
            result,
            other_bundle,
            run_id="run-538-swap",
            facts_id=result["facts_id"],
            bundle_facts_id="other-facts-id",
        )
    with pytest.raises(ValueError, match="as_of_mismatch"):
        assessment_report(
            result,
            other_bundle,
            run_id="run-538-swap",
            facts_id=result["facts_id"],
            bundle_facts_id=result["facts_id"],
        )

    assert assessment_view(result, other_bundle)["rejected"] == REJECTED_TEXT

    # Attach private markers, owner overrides, prompts, secrets, full statements and web-sourced claim.
    result["prompt"] = "SECRET-PROMPT"
    result["CLAUDE_CODE_OAUTH_TOKEN"] = "SECRET-TOKEN"
    result["output"]["opportunities"].append(
        {"text": "Web-Chance über 3,5 Mrd. USD.", "fact_ids": [], "urls": ["https://example.com/opp"]}
    )
    bundle["statements"] = "PRIVATE-STATEMENTS"
    bundle["positions"] = ["PRIVATE-POSITION"]
    bundle["sections"]["dcf"] = [
        {"id": "dcf.base.value_per_share", "value": 123, "unit": "USD/share", "period": None,
         "source": "fcff-dcf", "as_of": bundle["as_of"]}
    ]
    bundle["sections"]["data_quality"].append(
        {"id": "quality.manually_supplemented.tax", "value": "PRIVATE-OVERRIDE", "unit": None,
         "period": None, "source": "app", "as_of": bundle["as_of"]}
    )

    mapped = assessment_report(
        result,
        bundle,
        run_id="run-538-sanitized",
        facts_id=result["facts_id"],
        bundle_facts_id=result["facts_id"],
        valuation_code="PRIVATE-RAW-REASON",
    )
    assert mapped.facts_id == result["facts_id"]
    assert mapped.model == result["model"]
    assert mapped.skill_version == 3
    assert any(
        w.code == "web_sourced_number" and w.path.startswith("opportunities[")
        for w in mapped.warnings
    )
    assert any(source.kind is SourceKind.WEB for source in mapped.report.sources)
    encoded = encode_report(mapped.report)
    for secret in ("SECRET-PROMPT", "SECRET-TOKEN", "PRIVATE-STATEMENTS", "PRIVATE-POSITION",
                   "PRIVATE-OVERRIDE", "PRIVATE-RAW-REASON", "dcf.base.value_per_share"):
        assert secret not in encoded


def test_assessment_report_keeps_summary_for_unsupported_security_with_blocked_fcf_and_dcf():
    """AC4 (#538): blocked issuer keeps summary while FCF and DCF stay unavailable with explicit reasons."""
    result, bundle = _stored_demo_answer()
    bundle["sections"]["reverse_dcf"] = [
        {"id": "rdcf.base_fcf", "value": None, "unit": "USD", "period": None,
         "source": "yahoo", "as_of": bundle["as_of"], "reason": "issuer_bank"}
    ]
    # Remove rdcf citations from summary so the assessment stays valid without reverse DCF facts.
    result["output"]["summary"] = [
        {"text": "Der Umsatz stieg zuletzt um 8,64 % auf 220 Mrd. USD.",
         "fact_ids": ["revenue.FY2026", "revenue.growth.FY2026"], "urls": []}
    ]

    mapped = assessment_report(
        result,
        bundle,
        run_id="run-538-bank",
        facts_id=result["facts_id"],
        bundle_facts_id=result["facts_id"],
        valuation_code="issuer_bank",
    )
    assert mapped.report.summary
    assert mapped.report.metrics.eligible_fcf.value is None
    assert mapped.report.metrics.eligible_fcf.reason == DCF_BLOCKS["issuer_bank"]
    assert mapped.report.scenarios == UnavailableScenarios(
        origin="web_assessment",
        reason=DCF_BLOCKS["issuer_bank"],
        as_of=datetime.fromisoformat(bundle["as_of"]),
    )
    assert decode_report(encode_report(mapped.report)) == mapped.report


def test_assessment_report_degrades_out_of_domain_metrics_without_orphan_sources():
    """Invalid provider metric values or units become unavailable with a reason instead of crashing."""
    result, bundle = _stored_demo_answer()
    # Keep only revenue.FY2026 cited so market_cap and revenue.growth sources would be orphans if added.
    result["output"]["summary"] = [
        {"text": "Der Umsatz lag bei 220 Mrd. USD.", "fact_ids": ["revenue.FY2026"], "urls": []}
    ]
    result["output"]["opportunities"] = []
    for scenario in result["output"]["scenario_drivers"].values():
        scenario["rationale"] = {
            "text": "Umsatzbasis bekannt.", "fact_ids": ["revenue.FY2026"], "urls": []
        }
    for fact in bundle["sections"]["price"]:
        if fact["id"] == "price.market_cap":
            fact["value"] = 0
    for fact in bundle["sections"]["revenue"]:
        if fact["id"] == "revenue.growth.FY2026":
            fact["value"] = -1.0
    for fact in bundle["sections"]["reverse_dcf"]:
        if fact["id"] == "rdcf.base_fcf":
            fact["unit"] = "GBp"

    mapped = assessment_report(
        result,
        bundle,
        run_id="run-538-domain",
        facts_id=result["facts_id"],
        bundle_facts_id=result["facts_id"],
    )
    metrics = mapped.report.metrics
    assert metrics.market_cap.value is None
    assert metrics.market_cap.reason == "Wert außerhalb des zulässigen Bereichs."
    assert metrics.revenue_yoy_growth.value is None
    assert metrics.revenue_yoy_growth.reason == "Wert außerhalb des zulässigen Bereichs."
    assert metrics.eligible_fcf.value is None
    assert metrics.eligible_fcf.reason == "Währung oder Einheit ungültig."
    source_ids = {source.id for source in mapped.report.sources}
    assert "price.market_cap" not in source_ids
    assert "revenue.growth.FY2026" not in source_ids
    assert "rdcf.base_fcf" not in source_ids
    assert decode_report(encode_report(mapped.report)) == mapped.report
