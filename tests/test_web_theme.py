"""Browser tests for the shared ThemeData renderer (#231)."""

import json
import re
from decimal import Decimal

import pytest
from test_web_shell import _run

from portfolio_dashboard.exploration.theme_data import PanelData, SeriesData, ThemeData
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotSource
from portfolio_dashboard.web.server import STATIC_DIR
from portfolio_dashboard.web.views.analysis import _theme_view

KINDS = {"line", "bar", "stack", "scatter", "candle", "heatmap", "waterfall", "hbar", "table"}
DOM = """
document.createElement("div").constructor.prototype.clientWidth = 350;
globalThis.ResizeObserver = class {
  constructor(draw) { this.draw = draw; }
  observe() { this.draw(); }
};
const all = (node, tag) => node.tag ? [
  ...(node.tag === tag ? [node] : []), ...node.children.flatMap((child) => all(child, tag)),
] : [];
const text = (node) => node.data ?? node.children.map(text).join("");
"""


@pytest.fixture(scope="module")
def stored():
    """Provide the bundled synthetic analysis results."""
    return SnapshotCoordinator(SnapshotSource.from_demo())


def _theme(*panels, **fields):
    """Build the same panel and theme shape the API returns."""
    return json.dumps(_theme_view(ThemeData(99, "Test", panels=list(panels), **fields)))


def _draw(theme, script):
    """Render a single theme and inspect the resulting DOM."""
    return _run(
        DOM + f"""
        const {{ renderTheme }} = await load("theme.js");
        const card = renderTheme({theme});
        {script}
        """
    )


def test_theme_renderer_never_compares_theme_numbers():
    """AC1: theme numbers stay out of chart dispatch."""
    source = (STATIC_DIR / "js" / "theme.js").read_text(encoding="utf-8")
    operand = r'(?:\bnumber\b|\[\s*["\']number["\']\s*\])'
    operator = r"(?:===?|!==?|[<>]=?)"
    theme_number = re.compile(
        rf"{operand}\s*{operator}|{operator}\s*(?:\w+\s*\.?\s*)?{operand}|switch\s*\([^)]*{operand}"
    )
    for example in ("number === 30", "theme.number == 30", '30 === theme["number"]', "switch (number)"):
        assert theme_number.search(example)
    assert not theme_number.search(source)


@pytest.mark.parametrize("company", ["MSFT", "ORCL", "9988.HK", "SAP.DE"])
def test_all_supported_demo_panels_render(stored, tmp_path, company):
    """AC2: every supported panel of every stored demo variant has one finite SVG or one table."""
    themes = []
    for key, raw in stored.analysis_results(company).items():
        if key.startswith("theme:"):
            theme = json.loads(raw)
            theme["panels"] = [p for p in theme["panels"] if p["kind"] in KINDS]
            if theme["panels"]:
                themes.append(_theme_view(ThemeData.from_json(json.dumps(theme))))
    assert {panel["kind"] for theme in themes for panel in theme["panels"]} == KINDS
    data = tmp_path / "themes.json"
    data.write_text(json.dumps(themes), encoding="utf-8")
    results = _run(
        DOM + f"""
        const {{ readFileSync }} = await import("node:fs");
        const themes = JSON.parse(readFileSync({json.dumps(str(data))}, "utf8"));
        const {{ renderTheme }} = await load("theme.js");
        const drawings = (panel) => [all(panel, "svg").length, all(panel, "table").length];
        const invalid = (node) => node.tag && (
          Object.values(node.attributes).some((value) => /\\b(?:NaN|Infinity|undefined)\\b/.test(value))
          || node.children.some(invalid)
        );
        console.log(JSON.stringify(themes.flatMap((theme) =>
          all(renderTheme(theme), "section").map((panel) => [...drawings(panel), Boolean(invalid(panel))])
        )));
        """
    )
    expected = [
        [0, 1, False] if panel["kind"] == "table" else [1, 0, False]
        for theme in themes for panel in theme["panels"]
    ]
    assert results == expected


def test_unknown_panel_keeps_the_other_panels_and_shows_german_note():
    """AC4: an unknown drawing hint leaves the card and its sibling panel usable."""
    tables, content = _draw(
        _theme(PanelData("constructor", "Später"), PanelData("table", "Heute", columns=["A"])),
        'console.log(JSON.stringify([all(card, "table").length, text(card)]));',
    )
    assert tables == 1
    assert "SpäterDiese Diagrammart wird noch nicht unterstützt." in content

    raw = ThemeData(99, "Test", panels=[PanelData("constructor", "Später")]).to_json()
    assert "Diese Diagrammart wird noch nicht unterstützt." in _draw(raw, "console.log(JSON.stringify(text(card)));")


def test_unavailable_theme_shows_the_stored_reason():
    """Unavailable is a card with the stored German reason."""
    result = _draw(
        _theme(PanelData("table", "Alt"), status="unavailable", reason="Keine Schlusskurse vorhanden."),
        'console.log(JSON.stringify([all(card, "section").length, text(card)]));',
    )
    assert result == [0, "TestKeine Schlusskurse vorhanden."]


def test_details_and_csv_use_stored_rows_with_safe_links_and_formula_text():
    """Explicit details win, with localized table cells and safely escaped raw CSV values."""
    panel = PanelData(
        "line", "Verlauf", series=[SeriesData("Linie", ["2026-01-03"], [100])],
        x_name="Kategorie", label_type="category", labels=["A", "B"],
        columns=["Datum", "Hinweis", "Gültig", "Link", "Betrag", "Anzahl"],
        column_types=["calendar_date", "text", "boolean", "link", "decimal", "number"],
        rows=[
            ["2026-01-02", '=Funktion("Text, mehr")', False, "https://example.test/a", Decimal("-2.5"), 2**53 + 1],
            [None, "Eintrag", True, "javascript:alert(1)", Decimal("1234.5"), 1],
        ],
    )
    result = _draw(
        _theme(panel, note="Hinweis zum Thema.", takeaway="Ergebnis.", source="Synthetische Daten"),
        """
        const [details] = all(card, "details");
        const closed = all(card, "table").length;
        const toggle = () => details.listeners.toggle({ currentTarget: details });
        toggle();
        const stillClosed = all(card, "table").length;
        details.open = true;
        toggle();
        toggle();
        const links = all(card, "a").map((link) => link.attributes.href ?? null);
        const cells = all(card, "td").map(text);
        const [mark] = all(card, "button").filter((one) => one.attributes.class === "term");
        let file, download, revoked;
        URL.createObjectURL = (blob) => { file = blob; return "blob:test"; };
        URL.revokeObjectURL = (url) => { revoked = url; };
        document.createElement("a").constructor.prototype.click = function () { download = this.attributes; };
        all(card, "button").find((one) => one.attributes.class !== "term").listeners.click();
        await new Promise((done) => setTimeout(done, 0));
        globalThis.innerHeight = 844;
        mark.listeners.click({ preventDefault() {}, detail: 1 });
        console.log(JSON.stringify({
          closed, stillClosed, cells, links, download, revoked, type: file.type, csv: await file.text(),
          tables: all(card, "table").length, copy: all(card, "p").map(text),
          missing: text(document.body.children.find((one) => one.attributes.id === "term-field")),
        }));
        """,
    )
    assert result == {
        "closed": 0, "stillClosed": 0, "tables": 1,
        "cells": ["02.01.2026", '=Funktion("Text, mehr")', "Nein", "Dokument öffnen", "-2,5",
                  "9.007.199.254.740.993", "n. v.", "Eintrag", "Ja", "Dokument öffnen", "1.234,5", "1"],
        "links": ["https://example.test/a", None],
        "download": {"download": "analyse_1.csv", "href": "blob:test"},
        "revoked": "blob:test", "type": "text/csv;charset=utf-8",
        "csv": (
            'Kategorie,Datum,Hinweis,Gültig,Link,Betrag,Anzahl\r\n'
            'A,2026-01-02,"\'=Funktion(""Text, mehr"")",false,https://example.test/a,-2.5,9007199254740993\r\n'
            'B,,Eintrag,true,javascript:alert(1),1234.5,1\r\n'
        ),
        "copy": ["Ergebnis.", "Hinweis zum Thema.", "03.01.2026 · Linie 100,00", "Quelle: Synthetische Daten"],
        "missing": "Warum „n. v.“?Kein Wert in den gespeicherten Paneldaten.",
    }


def test_series_details_preserve_unmatched_and_repeated_values_without_legend():
    """Fallback table aligns repeated values by occurrence and preserves gaps."""
    panel = PanelData(
        "scatter", "Punkte", x_type="number", show_legend=False,
        series=[SeriesData("A", [1, 1], [1, 2], text=["Erster Punkt", "Zweiter Punkt"]),
                SeriesData("B", [1, 2], [3, None])],
    )
    result = _draw(
        _theme(panel),
        """
        const [details] = all(card, "details");
        details.open = true;
        details.listeners.toggle({ currentTarget: details });
        all(card, "svg")[0].listeners.keydown({ key: "ArrowLeft", preventDefault: () => {} });
        console.log(JSON.stringify({
          legend: all(card, "ul").length,
          rows: all(card, "tr").map((row) => row.children.map((cell) => text(all(cell, "summary")[0] ?? cell))),
          readout: text(all(card, "p")[0]),
        }));
        """,
    )
    assert result == {
        "legend": 0, "rows": [["Index", "A", "B"], ["1", "1", "3"], ["1", "2", "n. v."], ["2", "n. v.", "n. v."]],
        "readout": "1 · A 1,00 Erster Punkt · A 2,00 Zweiter Punkt · B 3,00",
    }
