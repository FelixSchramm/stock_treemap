"""Tests for ``GET /api/companies`` and ``GET /api/analysis/…`` of the web app (#229).

The API is checked against the bundled demo snapshot, whose stored themes, key figures and
signal cards are what the Streamlit analysis tabs draw.
"""

import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_snapshot_source import (
    _copy_demo_snapshot,
    _load_manifest,
    _rewrite_core,
    _write_manifest,
)
from test_web_depot import _cells, _client
from test_web_shell import _run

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
    (directory / entry["object"]).write_bytes(b"corrupt")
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
        (tile["label"], tile["display"], tile["delta"] and tile["delta"]["display"], tile["help"])
        for tile in body["key_figures"]["figures"]
    ] == [(figure.label, figure.value, figure.delta, figure.help) for figure in figures.figures]
    assert [
        (field["label"], field["display"], field["detail"], field["hints"][0]["anchor"])
        for field in body["signals"]["fields"]
    ] == [(field.label, field.value, field.detail, field.anchor) for field in card.fields]
    assert body["signals"]["note"] == SIGNAL_CARD_NOTE
    assert body["signals"]["reason"] == card.reason
    for cell, field in zip(body["signals"]["fields"], card.fields, strict=True):
        assert cell.get("reason") == (
            technical_reason_label(field.reason) if NOT_AVAILABLE in field.value else None
        )
    missing = [cell for cell in _cells(body) if cell["display"].startswith(NOT_AVAILABLE)]
    assert missing
    assert all(cell["tone"] == "na" and cell["reason"] for cell in missing)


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
    """#335: glossary and classification are shared; only the operation is worded for the web app."""
    body = demo.get("/api/analysis-help").json()

    glossary = (Path(view.__file__).with_name("glossary.md")).read_text(encoding="utf-8")
    assert [section["title"] for section in body["glossary"]] == [
        f"Glossar – {line[3:]}" for line in glossary.splitlines() if line.startswith("## ")
    ]
    assert all(section["body"] in glossary for section in body["glossary"])
    assert body["usage"]["title"] == "Bedienung und Einordnung"
    assert CONTEXT_TEXT in body["usage"]["body"]
    assert "Doppelklick" not in body["usage"]["body"]
