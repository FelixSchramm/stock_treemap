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
| `JOURNAL_LAYOUT_FILE` | Nein | Absoluter Pfad der privaten Layoutdatei für Nebenblätter und `Depot` (siehe [Private Layoutdatei](#private-layoutdatei-659)). |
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
- **Nebenblätter nur mit Layoutdatei:** Die Spaltenköpfe von `Käufe` und
  `Verkäufe` sind im Repository nicht hinterlegt und werden nicht erraten. Ohne
  [Layoutdatei](#private-layoutdatei-659) werden Schreibversuche auf diese
  beiden Blätter vor jedem Netzaufruf abgelehnt (`tab_not_configured`).
- **Formel- und Schreibschutz:** Vor jedem Schreiben liest der Adapter per
  `spreadsheets.get` `userEnteredValue`, `effectiveValue` und Zellformat aller
  betroffenen Blätter. Jede Formel in einer Zielzelle oder einer anzufügenden
  Zeile stoppt den gesamten Änderungssatz. Alle Zellen eines Änderungssatzes
  gehen in einem einzigen `values:batchUpdate` (`valueInputOption="RAW"`) an
  feste A1-Bereiche heraus; es gibt keinen `values.append`-Aufruf. Mit
  Layoutdatei gelten die Abweichungen unter „Schreiben mit Layoutdatei“.
- **Zahlen, Daten und Texte:** Beträge und Stückzahlen (`int` / `Decimal`, nie
  `float` oder `bool`) gehen als Zahlen ohne stilles Runden heraus. Daten
  (`datetime.date`) werden als Sheets-Seriennummer (Epoche `1899-12-30`)
  geschrieben. Texte mit führendem `=` bleiben wörtliche Strings;
  Steuerzeichen werden abgelehnt.

## Private Layoutdatei (#659)

`JOURNAL_LAYOUT_FILE` beschreibt die echten Blatttitel und Spaltenköpfe, damit
eine Buchung `Transaktionen`, das passende Nebenblatt und `Investiert (EUR)`
gemeinsam ändert. Ohne die Variable bleibt alles beim bisherigen Verhalten.
Titel und Überschriften stehen ausschließlich in dieser Datei auf dem Server.
Das Repository enthält nur das synthetische Beispiel
[`deploy/journal-layout.example.json`](../deploy/journal-layout.example.json).

**Ablage:** absoluter Pfad ohne `..` und ohne Symlinks, außerhalb von
Repository, Snapshot-, `public`- und `static`-Ordnern, Eigentümer ist der
Dienstnutzer, Rechte `0600`, höchstens 64 KiB.

**Aufbau** (`version` ist `1`; unbekannte, fehlende oder doppelte Schlüssel
werden abgelehnt):

| Schlüssel | Inhalt |
| --- | --- |
| `purchases`, `sales` | je ein Nebenblatt für Käufe/Sparpläne und Verkäufe |
| `….title` | Blatttitel |
| `….headers` | vollständige erste Zeile ab Spalte A in Reihenfolge, höchstens 26 Spalten; `""` für Spalten ohne Überschrift |
| `….fields` | Zuordnung Planerfeld → Überschrift |
| `….formula_columns` | Spalten, deren Formel aus der Zeile darüber kopiert wird |
| `….never_written` | Spalten, die nie beschrieben werden |
| `depot.title` | Titel des Depotblatts; die Spalten `A:M` bleiben beim bekannten Schema |
| `depot.isin_column` | Überschrift der ISIN-Spalte rechts von `A:M` |

- Jede benannte Spalte steht genau einmal in `fields`, `formula_columns` oder
  `never_written`.
- Planerfelder: `txn_id`, `datum`, `isin`, `name`, `google_symbol`, `art`,
  `stueck`, `kurs_eur`, `gebuehr_eur`, `steuern_eur`, `betrag_eur`,
  `broker_ref` und `notiz`; nur unter `sales` zusätzlich `fifo_cost_eur`,
  `fifo_cost_source`, `realized_before_tax_eur` und `realized_after_tax_eur`.
- Damit Korrekturen ihre Zeile finden, braucht ein Nebenblatt `txn_id` oder
  `datum`, `stueck` und eine Kennung (`isin`, `google_symbol` oder `name`).
- Eine ungültige Datei sperrt nur die Buchungstools. Der deutsche Grund nennt
  den Schlüssel, nie Titel, Überschriften oder den Pfad.

### Schreiben mit Layoutdatei

- **Ein Auftrag:** Alle Zellen gehen typisiert in einem atomaren
  `spreadsheets:batchUpdate` (`updateCells`) heraus. Texte mit führendem `=`
  bleiben auch hier Text.
- **Zielzeile:** die Zeile nach dem letzten Eintrag mit eingetragenem Datum, ohne
  Datumsspalte nach der letzten `txn_id`. Summenzeilen zählen nie als Eintrag, auch
  nicht mit berechnetem Datum. Die Zielzeile darf nur Formeln enthalten,
  die genau der Zeile darüber entsprechen. Ein fester Wert, eine andere Formel
  oder eine Summenzeile stoppt die gesamte Buchung. Der Adapter fügt in
  Nebenblättern keine Zeilen ein: Halte über einer Summenzeile leere Zeilen
  frei, die der Summenbereich bereits umfasst.
- **Formeln:** stammen nur aus der Zeile darüber und werden auf die neue
  Zeilennummer angepasst. Der Adapter liest diese Zeile selbst und lehnt jede
  andere Formel ab (`formula_source_mismatch`). Fehlt dort eine Formel, stoppt
  die Buchung; die erste Zeile eines Nebenblatts legst du daher von Hand an.
- **Datum:** `=DATE(j;m;t)` bzw. `=DATUM(j;m;t)` zählt in Datumsspalten als
  Datum. Neue Datumswerte erhalten Seriennummer und Datumsformat. Die Rücknahme
  einer Datumskorrektur stellt denselben Tag als Wert wieder her, nicht den
  Formeltext.
- **Depot:** Die Zeile wird nur über die ISIN gefunden. Summen- und
  Vergleichszeilen ohne `Typ` zählen nicht, auch wenn sie eine ISIN tragen.
  Keine oder mehrere Treffer sowie Formel oder Text in `Investiert (EUR)`
  stoppen die Buchung.
- **Überschriften:** Die erste Zeile der Nebenblätter muss bis Spalte Z exakt
  der Layoutdatei entsprechen, sonst wird nichts geschrieben.
- **Rücknahme:** Die Rücknahme einer Buchung entfernt auch die dabei kopierten
  Formeln, sofern sie unverändert sind. Entfernt `preview_correction` eine
  Buchung, bleiben die Formeln stehen.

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
`uv run --locked pytest -q --disable-warnings tests/test_journal_writer.py tests/test_journal_layout.py`.
