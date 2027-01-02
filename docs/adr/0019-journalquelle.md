# ADR 0019 – Gemeinsamer Lesevertrag für die Journalquelle

**Status** Angenommen (Epic #478, Issue #490). Ergänzt [ADR 0012](0012-sheet-datenmodell.md) und [ADR 0018](0018-journaldatenbank.md).

## Kontext

Tageslauf und MCP-Dienst benötigen das Depotjournal. Der Tageslauf liest
zusätzlich Watchlist und Hebeldaten. Dieselben fachlichen Ergebnisse sollen
später auch mit der SQLite-Journaldatenbank möglich sein.

## Entscheidung

`JournalSource` liefert für einen vorgegebenen Abrufzeitpunkt ein
`JournalReadResult`, einen optionalen Watchlist-Abruf und die Hebeldaten. Die
Sheet-Implementierung verwendet die vorhandenen lesenden Adapter. Sie behält
ihre separaten Abrufe und die vorhandene FIFO-Auswertung. Ein gescheiterter
Journalabruf hat den Status `FAILED` und keine Tabellen. Ein gültiges leeres
Journal hat den Status `COMPLETE` und Tabellen ohne Zeilen.

## Alternativen und Folgen

Ein gemeinsamer Abruf aller Tabellen würde fehlende optionale Blätter mit dem
Depotabruf koppeln. Die getrennten Methoden erlauben dem MCP-Dienst weiterhin,
das Journal einzeln zu lesen.

`PORTFOLIO_SOURCE` wird beim Start ausgewertet. Das Sheet bleibt der Standard.
`journal_db` braucht `JOURNAL_DB_FILE` und wird bis zur Umsetzung des Readers
mit einer festen Konfigurationsmeldung abgelehnt. Der Demo-Modus verwendet
synthetische Daten. [Backend-Konfiguration](../PI_BACKEND.md)
