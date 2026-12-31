# Watchlist-Schreibadapter (Opt-in, #544)

`src/portfolio_dashboard/watchlist_writer.py` synchronisiert eine geprüfte
Watchlist-Entscheidung ([WATCHLIST_IDENTITY.md](WATCHLIST_IDENTITY.md)) mit dem
bestehenden Google Sheet ([ADR 0011](adr/0011-watchlist.md),
[ADR 0012](adr/0012-sheet-datenmodell.md) samt Umsetzungsnachtrag). Der Adapter
ist vollständig getrennt von `sheets_session.py` und `sheets_adapter.py`; alle
bestehenden Leser behalten unverändert ihren Scope `spreadsheets.readonly`.

## Konfiguration und Aktivierung

Standardmäßig ist der Adapter ausgeschaltet (`enabled=False`). Aktiviert wird
er nur, wenn alle drei Schalter ausdrücklich auf `1` stehen:

| Variable | Pflicht bei Aktivierung | Bedeutung |
| --- | --- | --- |
| `REPORTS_ENABLED` | Ja (`1`) | Hauptschalter des Berichtsepos. |
| `REPORTS_WRITER_ENABLED` | Ja (`1`) | Schalter für schreibende Berichtsvorgänge. |
| `WATCHLIST_WRITER_ENABLED` | Ja (`1`) | Eigener Schalter für Watchlist-Schreibzugriffe. |
| `PORTFOLIO_SHEET_ID` | Ja | Konfigurierte Arbeitsmappe. |
| `WATCHLIST_WRITER_SHEET_ID` | Ja | Muss exakt `PORTFOLIO_SHEET_ID` entsprechen. |
| `PORTFOLIO_WATCHLIST_RANGE` | Ja | Fester Watchlist-Bereich (`A..D` bis `A..T`, max. 2.000 Zeilen, keine Journal-/Registerblätter). |
| `WATCHLIST_WRITER_CREDENTIALS_FILE` | Ja | Eigener Service-Account-Schlüssel; darf nicht dieselbe Datei wie `PORTFOLIO_SHEETS_CREDENTIALS_FILE` sein. |
| `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS` | Nein (`1`) | Erlaubt zusätzlich das Anlegen vollständiger ungeprüfter Zeilen in `Instrumente` (Vorgabe: aus). |
| `REPORTS_OIDC_ISSUER` / `REPORTS_OIDC_OWNER_SUBJECT` | Beide oder keine | Bindet `expected_owner_ref` (SHA-256) an den konfigurierten Besitzer. |

## Restzugriff und Schutzgrenzen

Die Google-Sheets-Dateifreigabe kann breiter sein als einzelne beschreibbare
Zellen, weil der notwendige API-Scope `SHEETS_WRITE_SCOPE`
(`https://www.googleapis.com/auth/spreadsheets`) tabellenweit wirkt. Die
engeren Grenzen erzwingt deshalb der Adapter selbst:

- **Keine Client-Steuerung:** `MembershipWriteRequest` enthält weder
  Arbeitsmappen-ID, Blattnamen, Zellbereich noch Zugangsdaten.
- **Server-seitige Freigabe:** Jeder Aufruf von `ensure_membership` verlangt
  ein `WatchlistWriteGrant` mit passendem `owner_ref`, `spreadsheet_id`,
  `intent_id`, `report_id` und UTC-`granted_at`. Neue Zeilen in `Instrumente`
  verlangen zusätzlich sowohl `config.allow_new_instruments` als auch
  `grant.allow_new_instrument`.
- **Getrennter Lese-/Schreibschlüssel:** `build_writer_session` lehnt die
  Aktivierung ab, solange `enabled` nicht `True` ist oder der Pfad dem
  lesenden Schlüssel entspricht. Fehler und `repr()` enthalten weder Pfade noch
  Schlüsselinhalte oder E-Mail-Adressen.
- **Tabellen- und Formelgrenze:** Vor jedem Schreiben liest der Adapter per
  `spreadsheets.get` gemeinsam `userEnteredValue` und `effectiveValue` der
  konfigurierten Watchlist und von `Instrumente`. Erwartete Tab-Titel,
  Überschriften (ohne Formeln, ohne doppelte optionale Spalten) und
  Eingabespalten werden streng geprüft.
- **Formelgebundene Layouts:** Wenn `Yahoo-Symbol`, `Handelsplatz` und
  `Währung` Formeln sind, schreibt der Adapter ausschließlich `Position` und
  `ISIN` in freie, kompatible Eingabezellen. Alle Formeln (auch Preis-,
  Änderungs- und Zuordnungsformeln) bleiben unangetastet und werden beim
  Rücklesen exakt verglichen.
- **Neue Instrumente:** Fehlt ein vollständiges Instrument mit gültiger ISIN
  und ist das Anlegen erlaubt, schreibt der Adapter die erlaubten Felder und
  die Watchlist-Zellen in einem einzelnen `values:batchUpdate`
  (`valueInputOption="RAW"`). `geprueft`, `basiswert_isin` und `google_symbol`
  liegen niemals in der Schreibmaske; `geprueft` bleibt nachweislich leer.
  Teilweise bestehende Zeilen werden nie automatisch repariert.
- **Literale Strings:** Alle Werte werden als `RAW`-Strings geschrieben;
  Zeichenketten mit führendem `=` bleiben wörtliche Strings (`stringValue`,
  keine Formel). Steuerzeichen und überlange Texte werden abgelehnt.
- **Keine Wiederholung auf Verdacht:** `retryable` ist stets `False`. Eine
  vorab entstandene gleichwertige Mitgliedschaft ergibt `already_present` ohne
  Schreibvorgang; abweichende Daten ergeben `conflict`, unsichere Antworten
  oder fehlgeschlagene Rücklesungen ergeben `unknown`.

## Zuordnung ohne ISIN

Für Vorschläge ohne ISIN (`ADD_WATCHLIST_CANDIDATE`, nur bei nicht
formelgebundenen Zuordnungsspalten) speichert `SqliteTupleAssociationStore` das
exakte Tupel `(symbol, venue, currency)` zusammen mit `intent_id`, `report_id`
und Zustand (`prepared`, `confirmed`, `unknown`) in einer eigenen privaten
Datei (`watchlist_tuple_intents.sqlite3`, Verzeichnis `0700`, Datei `0600`,
ohne Schemaänderung an `analysis_reports.sqlite3`). Freitextnamen, frühere
Zeilennummern oder leere berechnete Symbole gelten nie als Mitgliedschaftsnachweis.

## Austauschbare Schnittstelle und Offline-Tests

`WatchlistMembershipWriter` definiert die schmale Schnittstelle für die
spätere Journal-Migration (#477–#482). `FakeSheetsSession` und
`FakeWatchlistMembershipWriter` ermöglichen vollständige Offline-Tests mit
Formel- und Rohwertgittern sowie Fehlerinjektion (verlorene Antwort, veränderte
Formel, unerwartetes Tab, Formelauswertung, voller Bereich).

Prüfung: `uv run --locked pytest tests/test_watchlist_writer.py -q --disable-warnings`.
Es werden ausschließlich synthetische Daten ohne Live-Zugriff verwendet.
