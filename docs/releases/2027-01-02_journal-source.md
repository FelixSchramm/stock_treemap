---
epic: 478
branch: agents/journal-source
status: abgenommen, ausgeschaltet
issues: 10
---
# Journal über Sheet oder Datenbank

Nachtlauf, Rendite, Risiko, Watchlist und MCP-Dienst können das Journal jetzt wahlweise aus dem Sheet oder aus der Journal-Datenbank lesen, und Buchungen können in die Datenbank gehen. Ohne neue Einstellungen bleibt das Sheet die Quelle.

## Neu

- `PORTFOLIO_SOURCE` wählt die Quelle: `google_sheets` (Standard) oder `journal_db` (#490 bis #493).
- Fehlt bei der Datenbank ein aktueller Kurs, gilt der letzte bekannte Kurs mit Datum, auch von Hand eingetragen. Ohne Kurs steht dort „n. v.“, nie 0 (#494).
- Buchungen, Korrekturen, Rücknahmen, Watchlist-Änderungen und manuelle Kurse gehen an genau ein Ziel. Ist die Datenbank aktiv, ist das Schreiben ins Sheet gesperrt (#693, #694).
- Nächtlicher Vergleich von Sheet und Datenbank mit Zähler für Tage ohne Abweichung (#495).
- Lesekopie der Datenbank in drei eigenen Reitern im Sheet (#695).
- Befehle zum Prüfen, Umschalten und Zurückwechseln. Umschalten geht erst nach 28 Tagen in Folge ohne Abweichung und mit frischer Sicherung (#696).

## Was du tun musst

Für den Merge nichts. Die Vergleichsphase und das Umschalten beschreibt die [Anleitung](../JOURNAL_DB.md#umstellung).

## Pakete und Dienste

Keine neuen Pakete, Dienste oder Timer. Neue Einstellungen, alle aus: `JOURNAL_COMPARE_ENABLED`, `JOURNAL_SHEET_COPY_ENABLED`.

## Abnahme

- 623 betroffene Tests mit `umask 077` bestanden, einer übersprungen, `ruff check` ohne Befund.
- Änderungen an Nachtlauf, Kurswahl und MCP-Start sowie die Umschaltung gelesen. Im Diff stehen nur synthetische Daten.
- Hinweis auf den letzten Kurs bei 390 px Breite in der Demo angesehen.
- Nicht erprobt: Vergleich, Buchung und Kopie mit dem echten Sheet und einer echten Datenbank.

## Offene Punkte

- #703: Gespeicherte Schlusskurse gelten höchstens 14 Tage als Ersatz. Danach braucht es einen Kurs von Hand.
- #707: Im Sheet gelöschte Zeilen außerhalb der Buchungen und einzelne Formelfehler setzen den Zähler der 28 Tage zurück. Vor der Vergleichsphase klären.
- #710: Watchlist-Einträge ohne ISIN bleiben nach einem Rückweg eine Abweichung.
- #701: Einige Hinweistexte der Watchlist sprechen auch bei der Datenbank vom Sheet.

## Details

[Anleitung](../JOURNAL_DB.md), [Spezifikation](../specs/journal-source.md)
