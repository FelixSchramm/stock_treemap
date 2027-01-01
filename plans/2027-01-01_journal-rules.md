# Plan für #486

1. Migration 0004 ergänzen. Schema 3 mit synthetischen Buchungsfassungen aktualisieren und Zeilenerhalt, Prüfwerte, SQL-Schutz und den atomaren Abbruch bei kollidierenden Broker-Referenzen prüfen.
2. Buchungen und Fassungsänderungen unter der vorhandenen Schreibsperre mit dem FIFO-Ledger prüfen. Dublettenbestätigung und Wiederholungen einer Anfrage mit zwei Verbindungen testen.
3. Verhalten und Rückweg dokumentieren. Lokal die betroffenen Journal-Testdateien und Ruff ausführen. Die Gesamtsuite läuft in GitHub CI.
