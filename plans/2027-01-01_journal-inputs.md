# Plan für #485

1. Migration 0003 für Watchlist, manuelle Kurse, Hebeldaten und interne IDs ergänzen. Schema 2 mit synthetischen Stammdaten und Buchungsfassungen in einer temporären Datei aktualisieren und die Integrität prüfen.
2. Die Eingaben über das kontogebundene Repository speichern und lesen. Kursauswahl mit dem Sheet vergleichen, fehlende Daten prüfen und die Nummernvergabe mit zwei Schreibern testen.
3. Migration und Rückweg dokumentieren. Lokal die Journal-Testdateien und Ruff ausführen. Die Gesamtsuite läuft auf GitHub.
