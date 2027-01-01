# Plan für #682

1. Migration 0005 mit den vier Analysesichten ergänzen. Das Upgrade von Schema 4 an einer temporären SQLite-Datei auf Zeilenerhalt, Fremdschlüssel und Schreibschutz prüfen.
2. Sichten mit synthetischen Buchungen prüfen. Die Stückzahl mit dem FIFO-Ledger vergleichen und Fassungen, Dimensionsschlüssel sowie Dezimaltexte abdecken.
3. Drei SQL-Abfragen und den Rückweg dokumentieren. Die Abfragen direkt aus der Anleitung im Test ausführen. Lokal die betroffenen Testdateien und Ruff ausführen. Die Gesamtsuite läuft in GitHub CI.
