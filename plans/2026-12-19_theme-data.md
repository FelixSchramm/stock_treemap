# Theme-Daten (#195)

1. Vor jeder Codeänderung festhalten, was `build(...)` für die umzustellenden Themen zeichnet (`tests/theme_figures.py`, drei Demo-Unternehmen, alle Währungen und Renditebasen). Prüfen, dass die alte Ausgabe nicht von Währung und Renditebasis abhing.
2. `exploration/theme_data.py`: `ThemeData` mit Panels, Reihen, Overlays und Tabellenfeldern, JSON-Codec, `render_theme`, `slice_window`, `THEME_CONTROLS`. `Analysis`, `Panel` und `AnalysisUnavailable` ziehen dorthin, damit der Renderer ohne Rechenmodule auskommt. `Analysis.add` und `render_theme` teilen sich das Zeichnen der Spuren. Farbnamen löst `design.token_color` auf.
3. `charts.py`: Vorprüfungen nach `_currencies` auslagern. Die Zweige der Themen 1, 3, 9, 10, 12, 14–18, 20–22, 24–26 und 28 nach `compute_theme` verschieben; `build` ruft für sie `render_theme(compute_theme(...))` auf.
4. Tests: Vergleich mit dem festgehaltenen Stand nach JSON-Rundreise (AC1), `slice_window` gegen direkte Berechnung (AC2), Grund nicht verfügbarer Themen (AC3), statischer Importtest (AC4), `THEME_CONTROLS` (AC5). Danach vollständige Testsuite und Ruff ausführen.
5. Abschnitt „Theme-Daten“ in `docs/EXPLORATION.md` mit je einem Beispiel pro Art.
