# Journal-Schreibadapter (Opt-in, #510)

`src/portfolio_dashboard/journal_writer.py` schreibt geprüfte Änderungen in das
Transaktionsjournal und die zugehörigen Nebenblätter des Besitzer-Sheets. Der
Adapter liegt neben `watchlist_writer.py` und teilt dessen Schreib-Scope
(`https://www.googleapis.com/auth/spreadsheets`), Schlüssel-Trennung,
Grid-Decoder und HTTP-Härtung. Alle bestehenden Leser bleiben unverändert auf
`spreadsheets.readonly`.

## Konfiguration und Aktivierung

Standardmäßig ist der Adapter ausgeschaltet (`enabled=False`). Aktiviert wird
er erst mit `JOURNAL_WRITES_ENABLED=1`:

| Variable | Pflicht bei Aktivierung | Bedeutung |
| --- | --- | --- |
| `JOURNAL_WRITES_ENABLED` | Ja (`1`) | Eigener Schalter für Journal-Schreibzugriffe. |
| `PORTFOLIO_SHEET_ID` | Ja | Konfigurierte Arbeitsmappe. |
| `JOURNAL_WRITER_SHEET_ID` | Ja (Fallback: `WATCHLIST_WRITER_SHEET_ID`) | Muss exakt `PORTFOLIO_SHEET_ID` entsprechen. |
| `JOURNAL_WRITER_CREDENTIALS_FILE` | Ja (Fallback: `WATCHLIST_WRITER_CREDENTIALS_FILE`) | Eigener Service-Account-Schlüssel; darf nicht dieselbe Datei wie `PORTFOLIO_SHEETS_CREDENTIALS_FILE` sein. |
| `REPORTS_OIDC_ISSUER` / `REPORTS_OIDC_OWNER_SUBJECT` | Beide oder keine | Bindet `expected_owner_ref` (SHA-256) an den konfigurierten Besitzer. |

## Erlaubte Blätter, Spalten und Restgrenzen

Weil der Google-Sheets-Schreib-Scope tabellenweit wirkt, erzwingt der Adapter
selbst alle engeren Grenzen:

- **Feste Blattrollen (`JournalTabRole`):** `Transaktionen`, `Käufe`,
  `Verkäufe` und `Depot`. Andere Blätter (etwa `Instrumente` oder `Watchlist`)
  sind ausgeschlossen.
- **Vordefinierte Schemata aus dem Repository:**
  - `Transaktionen` (`A1:L10000`, `sheet_tables.TRANSACTION_COLUMNS`): alle
    12 Eingabespalten, Anhängen in geprüfte leere Zeilen und gezielte
    Änderungen.
  - `Depot` (`A1:M2000`, `sheet_parser.SHEET_HEADERS`): ausschließlich die
    einzelne Spalte `Investiert (EUR)` (bzw. per expliziter Richtlinie
    `Investiert`) in einer bereits vorhandenen Zeile. Die Spalte `Anzahl` ist
    fest gesperrt; neue Zeilen im Depot-Blatt sind ausgeschlossen.
- **Offene Bestätigung für Live-Schreibzugriffe:** Die Spaltenköpfe von `Käufe`
  und `Verkäufe` sind im Repository nicht hinterlegt und werden daher nicht
  erraten. Ohne explizite `TabPolicy` werden Schreibversuche auf diese beiden
  Blätter vor jedem Netzaufruf abgelehnt (`tab_not_configured`). Vor einer
  Live-Aktivierung bestätigt der Besitzer die genauen Überschriften von
  `Käufe`, `Verkäufe` sowie ob das Depotblatt `Investiert (EUR)` oder
  `Investiert` nutzt.
- **Formel- und Schreibschutz:** Vor jedem Schreiben liest der Adapter per
  `spreadsheets.get` `userEnteredValue`, `effectiveValue` und Zellformat aller
  betroffenen Blätter. Jede Formel in einer Zielzelle oder einer anzufügenden
  Zeile stoppt den gesamten Änderungssatz. Alle Zellen eines Änderungssatzes
  gehen in einem einzigen `values:batchUpdate` (`valueInputOption="RAW"`) an
  feste A1-Bereiche heraus; es gibt keinen `values.append`-Aufruf.
- **Zahlen, Daten und Texte:** Beträge und Stückzahlen (`int` / `Decimal`, nie
  `float` oder `bool`) gehen als Zahlen ohne stilles Runden heraus. Daten
  (`datetime.date`) werden als Sheets-Seriennummer (Epoche `1899-12-30`)
  geschrieben. Texte mit führendem `=` bleiben wörtliche Strings;
  Steuerzeichen werden abgelehnt.

## Privates Änderungsprotokoll (SQLite)

`SqliteJournalChangeLog` speichert jedes Vorhaben in
`journal_change_log.sqlite3` (eigenes Verzeichnis `0700`, Datei `0600`, ohne
Symlinks oder Hardlinks, außerhalb von Repository-, Snapshot-, `public`- und
`static`-Ordnern). Bestehende Datenbanken (`analysis_reports.sqlite3`,
`private.sqlite3`, `watchlist_tuple_intents.sqlite3`) bleiben unverändert.

- **Felder:** `change_id` (32-stellige Hex-ID), `created_at`, `updated_at`,
  `tool`, `spreadsheet_id_hash` (SHA-256), `cells_before_json`,
  `cells_after_json` (typisierte Werte mit exaktem `Decimal`- und
  Datumserhalt), `state` (`geplant`, `geschrieben`, `unklar`) und `hint`.
- **Verlorene Antwort und Abgleich (`reconcile`):** Nach Zeitüberschreitung,
  HTTP-5xx oder fehlgeschlagener Rücklesung bleibt der Eintrag `unklar` (kein
  automatischer Neuversuch). Der nächste reine Leseabgleich entscheidet:
  - Alle Zielzellen entsprechen dem Nachher-Stand → `geschrieben`.
  - Keine Zielzelle wurde verändert (alle entsprechen dem Vorher-Stand) →
    `geplant`, sicher wiederholbar.
  - Teilweise geschrieben, unerwarteter Wert oder Formel → `unklar` mit
    deutschem Hinweis und ohne automatische Reparatur.
- **Wiederanlauf und Rückkehr:** Der Zustand liegt synchron (`synchronous=FULL`,
  `journal_mode=DELETE`, `secure_delete=ON`) auf Platte und überlebt einen
  Neustart. Bei Problemen `JOURNAL_WRITES_ENABLED=0` setzen, die
  Protokolldatei sichern (nie löschen, solange `unklar`-Einträge offen sind)
  und offene Einträge per `reconcile` oder direkt im Sheet prüfen. Es gibt
  keine destruktiven Migrationen an vorhandenen Datenbanken.

Prüfung (offline, synthetisch):
`uv run --locked pytest -q --disable-warnings tests/test_journal_writer.py`.
