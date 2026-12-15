# Handbuch als eigene Ansicht mit dezenten Hinweisen

1. Das Handbuch der Analysewerkzeuge als `src/portfolio_dashboard/handbook.md` ablegen: stabile Anker `<a id="…"></a>` vor jedem Kapitel, Abschnitt und jeder erklärten Passage, Formeln als `$$`-Blöcke, Codeverweise über Symbole statt Zeilennummern (`dcf.py#_compute.terminal`), das DCF-Schaubild als `handbook_dcf.svg`. Abschnitt 1.3 so fassen, dass er zu den Kacheln aus PR #175 und dem offenen PR #176 passt; die Kernformel steht je Abschnitt zuerst.
2. Reines Modul `handbook.py`: Markdown in Abschnitte zerlegen, Kurzfassung (erster Absatz und erste Formel) bilden, Codezeilen per `ast` aus dem laufenden Code bestimmen und Links auf GitHub (`main`) mit Zeile umschreiben.
3. `handbook_view.py`: Ansicht „Handbuch“ mit Inhaltsverzeichnis, Überschriften mit Anker und Sprung zum gewünschten Abschnitt; `hint()`/`hinted()` für das dezente ⓘ (Popover mit Definition, Formel und Sprung), Rückweg „Zurück zu …“.
4. Einbindung in `ui.py` als letzte Ansicht, Navigation nur über Sitzungsschlüssel; ⓘ an komplexen Stellen in Depot, Watchlist, Innerer Wert, Detailansicht und Analyse-Karten; Auswahl der Analyse bleibt beim Sprung erhalten.
5. CSS für das ⓘ in `MOBILE_ACCESSIBILITY_CSS` (44-px-Ziel, Fokusring, Beschriftung nur für Screenreader); Dokumentation in `docs/HANDBOOK.md`, `docs/MOBILE_ACCESSIBILITY.md` und README.
6. Tests für Parser, Codeverweise, Anker aller Hinweise, Ansicht und Sprung samt Rückweg; `uv run --locked ruff check .`, `uv run --locked pytest`, Sichtprüfung bei `1440 px` und `390 px`.
