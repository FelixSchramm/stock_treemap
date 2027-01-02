# Buchungsvorschau und Bestätigung über MCP

## Aktive Journaldatenbank (#693, #694)

Mit `PORTFOLIO_SOURCE=journal_db` nutzt der private MCP-Dienst die
[Journaldatenbank](JOURNAL_DB.md) als Buchungsziel. Der vorhandene MCP-Zugangsschutz,
`JOURNAL_WRITES_ENABLED=1` und der Aktivmarker in `journal_aktiv` sind
Voraussetzungen. Die Umschaltung und das Setzen des Markers erfolgen separat.

`preview_booking` und `preview_bookings` lesen das Journal schreibgeschützt.
Sie zeigen Stückzahl und Kosten vor und nach der Buchung, betroffene Verkäufe
und Warnungen. Stammdaten einer neuen Position werden mit dem ersten Kauf
gespeichert. Dubletten verlangen eine ausdrückliche Bestätigung der betroffenen
Zeile. Setze dazu in einer erneuten Sammelvorschau `accept_warnings=true` an dieser
Zeile. Bei der Einzelvorschau genügt der gleichnamige Parameter.

`commit_booking` prüft den Journalstand unter einer Schreibsperre und speichert
alle geplanten Buchungen atomar. Ein Token gilt zehn Minuten. Ein erneuter
Aufruf mit demselben Token bestätigt eine bereits gespeicherte Buchung anhand
ihrer Anfrage-ID, auch nach einem Neustart. Ungespeicherte Vorschauen brauchen
nach einem Neustart ein neues Token.

Nach dem Commit folgen Rücklesung, Sicherung und Dashboard-Aktualisierung.
Eine ausstehende Sicherung oder Aktualisierung wird im Ergebnis separat
gemeldet. Der MCP-Dienst braucht dafür die Einstellungen der
[Sicherung](JOURNAL_DB.md#verschlüsselte-sicherung); den Grund eines Fehlers
nennt sein Log unter `booking_backup_pending`. Nach einem Absturz kann der Status
unbekannt sein. Eine lokal ausstehende Kopie kann mit `journal_db backup --pending`
übertragen werden.
Falls noch keine Sicherung erstellt wurde, erstellt `journal_db backup` eine
neue. Eine fehlende Aktualisierung übernimmt der Nachtlauf. Mit eingeschalteter
[Kopie im Sheet](JOURNAL_DB.md#schreibgeschützte-kopie-im-sheet) nennt das Feld
`sheet_copy` deren Stand.

### Korrekturen, Watchlist und manuelle Kurse

- `preview_correction(txn_id, changes?, remove?, accept_warnings?, reason?)`
  prüft die Änderung und ihre Auswirkungen auf den FIFO-Bestand. Ein optionaler
  Grund wird mit der neuen Fassung gespeichert. Bei `remove=true` entfällt
  `changes`. Entfernte Buchungen bleiben mit ihrer ursprünglichen ID in der
  Historie. Verknüpfte Umbuchungen prüft der Besitzer von Hand, auch bei einer
  Rücknahme.
- `list_changes(limit?)` liest die Buchungsfassungen einschließlich der ersten
  Buchung. Nutze die `change_id` für `preview_undo(change_id)`. Die Rücknahme
  kann nur an der aktuellen Fassung ansetzen und setzt die früheren Werte in
  einer neuen Fassung wieder ein. Neue Fassungen und spätere Fehlbestände
  können die Rücknahme sperren. Beide Vorschauen werden mit
  `commit_booking(token)` bestätigt.
- `preview_watchlist_change` und `commit_watchlist_change` ändern die
  Mitgliedschaft. Beim Entfernen und erneutem Hinzufügen bleiben Instrument,
  Buchungen, Kurse und Watchlist-Notiz erhalten. Ein bereits gehaltenes
  Instrument kann unabhängig vom Depotbestand auf der Watchlist stehen.
  Ein neuer Eintrag ohne ISIN benötigt einen Wertpapiertyp und erhält eine
  interne Nummer. Die Anlage neuer Stammdaten mit ISIN braucht
  `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS=1`. Der Bericht-Abgleich schreibt
  ebenfalls nur ins ausgewählte Journal und braucht im Datenbankmodus
  zusätzlich zu seinen Bericht-Schaltern `JOURNAL_WRITES_ENABLED=1`.
- Im Datenbankmodus prüft `preview_manual_price(isin, day, price_eur)` den
  Aktivmarker und die Kursangaben. Für ein synthetisches Instrument lauten
  die Eingabefelder `{"isin": "XX0000000001", "day": "2026-01-07", "price_eur": "17.25"}`.
  Der Betrag muss positiv und das Kursdatum darf höchstens heute sein.
  Bestätige mit `commit_booking(token)`. Der Kurs steht bei der nächsten
  Depot-Aktualisierung als datierter Ersatzkurs zur Verfügung.

Ohne `JOURNAL_WRITES_ENABLED=1` sind `commit_booking` und
`commit_watchlist_change` in beiden Modi gesperrt. `geprueft` bleibt eine
Entscheidung des Besitzers.

## Sheet-Journal (#512)

`src/portfolio_dashboard/mcp_server/booking_tools.py` verbindet den reinen
Planer (`booking_plan.py`) mit dem abgesicherten Schreibadapter
(`journal_writer.py`) über zwei MCP-Tools:

- **`preview_booking`** (nur lesend, `readOnlyHint: true`): prüft eine
  abgeschlossene Buchung (`Kauf`, `Sparplan` oder `Verkauf`; Knock-out als
  `Verkauf` zum Restwert), schreibt nichts ins Sheet und legt keine
  `journal_change_log.sqlite3`-Datei an. Liefert die neue Journalzeile,
  Stückzahl und Kosten vor/nach, das realisierte Ergebnis bei Verkäufen,
  Fehler/Warnungen sowie bei fehlerfreier Prüfung ein 10 Minuten gültiges
  Vorschau-Token.
- **`preview_bookings(rows)`** (nur lesend, `readOnlyHint: true`, #513): prüft
  bis zu 50 abgeschlossene Buchungen in Reihenfolge von Datum und Eingabe,
  jeweils aufbauend auf den vorherigen Zeilen (z. B. Kauf und späterer Verkauf
  derselben Aktie in einem Lauf). Zeilen mit bekannter `broker_ref` und
  übereinstimmenden Eckdaten werden als `skipped` ausgewiesen; gleiche Zeilen
  ohne `broker_ref` bleiben Warnungen. Unterschiedliche, nicht-leere
  `broker_ref`-Werte (echte Teilausführungen) werden beide ohne
  Dublettenwarnung übernommen. Ein einziger Fehler verhindert jedes Token und
  nennt Zeile und Grund jeder fehlerhaften Zeile.
- **`commit_booking(token)`** (schreibend, idempotent): akzeptiert
  ausschließlich das opake Vorschau-Token (aus `preview_booking` oder
  `preview_bookings`). Vor dem Schreiben liest es das Journal erneut ein und
  vergleicht einen SHA-256-Fingerabdruck über alle nicht-leeren Zellen (Werte
  und Formeln). Bei jeder Abweichung lehnt es mit „Bitte neue Vorschau“ ab und
  schreibt nichts. Sammelvorschauen gehen in einem einzelnen
  Schreibaufruf raus; eine verlorene Antwort wird wie in #510
  über das Änderungsprotokoll (`unklar` / `reconcile`) aufgelöst.
- **Neue Position beim Erstkauf (#514):** Ist eine gekaufte ISIN (`Kauf` oder
  `Sparplan`) noch nicht in `Instrumente` vorhanden, verlangt `preview_booking`
  `name`, `instrument_type` (`Aktie` oder `ETF`, keine Derivate) und
  `category`. Ohne diese Felder gibt es kein Token, und alle fehlenden Felder
  werden benannt. Mit vollständigen Angaben plant die Vorschau eine neue Zeile
  in `Instrumente` (mit `geprueft` leer), eine Zeile in `Kurse_manuell` sowie
  eine neue Zeile im Positionsblock von `Depot` (nie in den Zeilen 2 bis 9 und
  nie unterhalb der letzten Position; Nachbarformeln werden angepasst). Beim
  Bestätigen gehen alle Änderungen in einem atomaren
  `spreadsheets:batchUpdate`-Aufruf heraus. Bestehende Instrumente werden
  unverändert wiederverwendet.
- **`preview_watchlist_change` / `commit_watchlist_change` (#514):** Prüft und
  übernimmt das Hinzufügen oder Entfernen einer einzelnen Aktie auf der
  Watchlist mit demselben Vorschau-Token-Prinzip. Hinzufügen nutzt die
  Identitätsregeln und den Schreiber aus #536 (bereits vorhandene ISIN ergibt
  „nichts zu tun“; unklare Aktienform/ADR oder Anteilsklasse erzeugt eine
  Rückfrage ohne Token). Entfernen leert nur die literalen Eingabezellen genau
  dieser Zeile, lässt Formeln unverändert und führt die Löschung nur aus, wenn
  ISIN und Symbol beim Bestätigen noch übereinstimmen. Jede Änderung wird im
  Änderungsprotokoll (`journal_change_log.sqlite3`) erfasst.
- **`preview_correction`, `list_changes` und `preview_undo` (#515):**
  Korrigiert oder entfernt eine vorhandene Buchung über dasselbe
  Vorschau-Token-Prinzip; alle Vorschauen werden über `commit_booking(token)`
  in einer einzigen Schreibanfrage übernommen. Die `txn_id`
  bleibt bei Korrekturen erhalten; beim Entfernen bleibt eine leere Zeile und
  die ID wird nicht wiederverwendet (das Änderungsprotokoll prüft dazu sowohl
  `cells_before` als auch `cells_after`). Die Korrekturvorschau zeigt beide
  Zeilen (vorher/nachher), Stückzahl, Kosten sowie jeden späteren Verkauf mit
  geändertem FIFO-Ergebnis; spätere Fehlbestände, verknüpfte Umbuchungen sowie
  fehlende oder mehrdeutige Nebenblattzeilen (ohne Raten, mit Zeilennummern)
  werden abgelehnt. `list_changes` listet Korrekturen und Rücknahmen neueste
  zuerst, ohne die Protokolldatei anzulegen. `preview_undo` stellt exakt die
  protokollierten Vorher-Zellen wieder her und lehnt ab, sobald eine dieser
  Zellen inzwischen verändert wurde.
- **`get_refresh_status` und `refresh` in `commit_booking` (#516).** Nach
  einem erfolgreich geschriebenen Commit (`WRITTEN`) reiht der MCP-Dienst
  einen lokalen `full`-Auftrag ein und gibt `refresh` mit Status `wartet` in
  der Buchungsantwort zurück. Weitere Commits teilen sich diesen Auftrag
  während seiner ersten 60 Sekunden. Der Poller kann ihn anschließend
  starten und alle Buchungen dieser Minute aus dem Journal lesen.
  Wiederholte Commits rufen das gespeicherte Ergebnis ab. Nur neue,
  erfolgreich geschriebene Commits lösen eine Aktualisierung aus.
  Schlägt das Einreihen fehl oder fehlen `DEPOT_INPUTS_DIR` und/oder
  `PORTFOLIO_SNAPSHOT_DIR`, bleibt die Buchung gespeichert und die Antwort
  verweist auf den nächsten nächtlichen Lauf.
  `get_refresh_status(request_id?)` liest den Auftragsstatus (`wartet`,
  `läuft`, `fertig`, `fehlgeschlagen`). Bei `fertig` wird der
  Manifest-Cache sofort neu geladen, damit `get_depot` die neuen Stückzahlen
  liefert. Bei einem fehlgeschlagenen Lauf bleibt die Buchung gespeichert.

## Nebenblätter und Investiert mit Layoutdatei (#659)

Ohne `JOURNAL_LAYOUT_FILE` ändern Buchungen auf bestehende Positionen nur
`Transaktionen`. Mit einer gültigen
[Layoutdatei](JOURNAL_WRITER.md#private-layoutdatei-659) plant jede Vorschau
zusätzlich das Nebenblatt und `Investiert (EUR)`; `commit_booking` schreibt alle
drei Blätter in einer atomaren Anfrage.

- **Kauf und Sparplan** ergänzen das Kaufblatt, **Verkäufe** das Verkaufsblatt
  mit den angepassten Formeln der Zeile darüber. `row_changes` nennt jedes
  Blatt unter seinem festen Namen (`Käufe`, `Verkäufe`, `Depot`).
- **Vor dem Schreiben gestoppt** wird die gesamte Buchung bei geänderten
  Überschriften (`changed_headers`), belegter Zielzeile oder Summenzeile direkt
  unter dem letzten Eintrag (`side_tab_row_in_use`), fehlender Formel zum
  Kopieren (`formula_source_missing`), fehlender oder mehrfacher ISIN im
  Depotblatt (`missing_side_tab_row`, `ambiguous_side_tab_row`), Formel oder
  Text in `Investiert (EUR)` und unbekanntem Blatttitel.
- **Sammelvorschau:** Mehrere Buchungen einer Position ergeben eine gemeinsame
  Änderung von `Investiert (EUR)`. Eine neue Position und Buchungen auf
  bestehende Positionen brauchen getrennte Vorschauen (`mixed_new_position`).
- **Neue Position:** Die eingefügte Depot-Zeile erhält die ISIN in der
  ISIN-Spalte; weitere Spalten rechts von `M` bleiben leer. Verweist eine zu
  kopierende Formel auf das Depotblatt, ist die Position von Hand anzulegen
  (`formula_refers_to_depot`).
- **Rückwirkende Buchungen** ändern `Investiert (EUR)` um die Kostendifferenz
  des heutigen Bestands. Ändert sich dadurch der FIFO-Einstand späterer
  Verkäufe, nennt die Warnung `later_sales_changed` deren IDs. Ihre Zeilen im
  Verkaufsblatt passt der Dienst nicht an. Ändert sich über eine verknüpfte
  Umbuchung der Einstand einer anderen Position, nennt
  `other_position_cost_changed` deren ISIN; auch dort prüfst du `Investiert (EUR)`
  von Hand.
- **Korrektur und Rücknahme** umfassen die Nebenblätter und erhalten Formeln.
- **Fingerabdruck:** Formelergebnisse außerhalb von `Transaktionen` zählen nicht
  mit, weil sich Kurse laufend ändern. Geänderte Formeln und Werte zählen.

## Regeln und Schutzgrenzen

- **Eigener Schalter (Standard: aus):** Erst mit `JOURNAL_WRITES_ENABLED=1`,
  getrenntem Schreibschlüssel (`JOURNAL_WRITER_CREDENTIALS_FILE` bzw.
  `WATCHLIST_WRITER_CREDENTIALS_FILE`), passender `JOURNAL_WRITER_SHEET_ID`,
  absolutem privatem `JOURNAL_CHANGE_LOG_DIR` und Besitzerbindung
  (`REPORTS_OIDC_ISSUER` / `REPORTS_OIDC_OWNER_SUBJECT`) sind Buchungen aktiv.
  Im Demo-Modus oder bei ausgeschaltetem Schalter meldet die Vorschau, dass
  Buchungen deaktiviert sind. Eine konfigurierte `JOURNAL_DB_FILE` muss vor
  einem Sheet-Schreibaufruf mit aktuellem Schema lesbar sein. Ein gesetzter Aktivmarker
  sperrt Sheet-Buchungen und Sheet-Watchlist-Änderungen. Fehlt bei `JOURNAL_WRITES_ENABLED=1` eine
  Pflichtangabe, bleiben nur die Buchungstools gesperrt; der lesende MCP-Dienst
  läuft weiter. Dasselbe gilt bei einer ungültigen Layoutdatei; die Tools
  nennen dann den Grund, ohne Titel oder Überschriften zu zitieren.
- **Warnungen und Fehler:** Fehler erhalten nie ein Token. Warnungen erhalten
  erst in einer neuen Vorschau mit `accept_warnings=true` ein Token.
- **Wiederholung und Parallelität:** Tokens werden nur als SHA-256-Hash im
  Speicher gehalten (begrenzt auf `MAX_PREVIEWS`, 10 Minuten gültig). Eine
  einzelne Sperre serialisiert `commit_booking`; parallele oder wiederholte
  Aufrufe mit demselben Token liefern das erste Ergebnis ohne erneutes
  Schreiben. Abgelaufene und unbekannte Tokens werden abgelehnt.
- **Rücklesung:** Nach erfolgreichem Schreiben liest `commit_booking`
  `Transaktionen` erneut ein und prüft alle 12 Spalten der Zielzeile, die
  `txn_id` sowie Stückzahl vor und nach der Buchung.
- **Leere Zellen bei `APPEND_EMPTY`:** `booking_plan.py` erzeugt alle 12
  Journalspalten inklusive leerer Zellen; vor der Übergabe an
  `SheetsJournalWriter` entfernt `commit_booking` nur `EMPTY`-Einträge aus
  `APPEND_EMPTY`-Zeilen, damit der Schreiber seine strenge Prüfung behält.

## Offene Punkte vor Live-Aktivierung

- Der Besitzer legt die Layoutdatei mit den echten Titeln und Überschriften auf
  dem Server an und trägt im Depotblatt je Position die ISIN ein. Bis dahin
  schreibt der MCP-Buchungspfad für bestehende Positionen ausschließlich geprüfte
  neue Zeilen in `Transaktionen`.
- `REPORTS_OIDC_ISSUER` und `REPORTS_OIDC_OWNER_SUBJECT` müssen für die
  serverseitige Besitzerbindung der Schreibfreigabe gesetzt sein; es wird
  keine Identität erraten.

Prüfung (offline, synthetisch):
`uv run --locked pytest -q --disable-warnings tests/test_mcp_booking_tools.py tests/test_journal_layout.py tests/test_mcp_booking_refresh.py`.
