# Journaldatenbank

Eigene SQLite-Datei für das Depot-Journal (Epic #477, [ADR 0018](adr/0018-journaldatenbank.md)). Sie speichert Instrumente, Buchungsfassungen, Watchlist-Einträge, manuelle Kurse und Hebeldaten für Konto `1`. Die Anbindung von Dashboard, Nachtlauf und MCP-Dienst ist in #478 geplant.

## Einstellung

Backend und MCP-Dienst lesen das Journal standardmäßig aus dem Sheet
(`PORTFOLIO_SOURCE=google_sheets`). Mit `PORTFOLIO_SOURCE=journal_db` und
`JOURNAL_DB_FILE` lesen Nachtlauf und MCP-Dienst (`list_transactions`) das
Journal aus der Datenbank, ohne eine Google-Sitzung aufzubauen; Sheet-ID und
Google-Zugangsdaten können dabei fehlen. Der Nachtlauf liest Depot, Watchlist und
Hebeldaten aus demselben SQLite-Snapshot; `PORTFOLIO_WATCHLIST_RANGE` wird dabei
nicht ausgewertet. Die Watchlist steht in Namensreihenfolge und hat keine
Sheet-Ersatzwerte. Eine Yahoo-Zuordnung bekommen nur geprüfte Einträge mit
vollständigem Listing, auch an den zusätzlichen Börsen der
[Watchlist](WATCHLIST_QUOTES.md). Ohne Anbieterwert bleibt ein Eintrag `n. v.`
mit Grund. Mit `journal_db` gehen bestätigte Käufe und Verkäufe an die
aktive Journaldatenbank. Watchlist-Änderungen, Korrekturen und Rücknahmen
sind für diese Quelle abgeschaltet. Der CLI-Befehl
`journal_db export` liest unabhängig von der Auswahl das Sheet und braucht dessen
Einstellungen.

Der schreibgeschützte Leser `DatabaseJournalSource` in
`portfolio_dashboard.journal_source` öffnet eine bestehende Datenbank mit
aktuellem Schema, liest Instrumente, gültige Buchungen, manuelle Kurse,
Watchlist und Hebeldaten in einem SQLite-Snapshot und wertet sie über
`build_portfolio` aus. Fehlt die Datei, ist sie gesperrt, hat sie ein anderes
Schema oder enthält sie einen unlesbaren Wert, gilt der Lesevorgang als
fehlgeschlagen (`journal_unavailable`), nicht als leeres Depot.

`JOURNAL_DB_FILE` enthält den absoluten Pfad der laufenden Datenbank. Ohne die Variable bleiben Zugriffe auf die laufende Datei aus. Erlaubt ist nur ein privater Ort:

- ohne Verweise (kein Symlink, kein `..`),
- außerhalb von Git-Checkouts, entpackten App-Verzeichnissen und dem installierten Paket,
- außerhalb der Web-Dateien (`static`, `public`) und der Snapshot-Ordner (`PORTFOLIO_SNAPSHOT_DIR`, `DEPOT_SNAPSHOT_DIR`, Verzeichnisse mit `manifest.json`),
- Verzeichnis mit Rechten 0700, Datei mit 0600, beide im Besitz des ausführenden Benutzers.

Die Datei ist nicht verschlüsselt.

## Öffnen und Anlegen

```python
from contextlib import closing

from portfolio_dashboard.journal_db import configured_journal_path, open_journal

path = configured_journal_path()
if path is not None:  # Ohne JOURNAL_DB_FILE ist die Funktion aus.
    with closing(open_journal(path, create=True)) as db:
        print(db.execute("PRAGMA user_version").fetchone()[0])
```

`create=True` legt eine fehlende Datei samt letztem Verzeichnis an; das Verzeichnis darüber muss bestehen. Ohne `create=True` wird eine fehlende Datei abgelehnt. Die Verbindung prüft Fremdschlüssel und wartet bis zu 5 Sekunden auf eine Schreibsperre. Bei jeder Ablehnung entsteht `JournalDbError` mit einem festen Text ohne Pfad.

## Migrationen

- Dateien `src/portfolio_dashboard/journal_db/migrations/NNNN_name.sql`, lückenlos ab `0001`.
- `PRAGMA user_version` ist der Stand der Datei. Jede Migration wird zusammen mit ihrer Nummer in einer Transaktion gespeichert.
- Beim Öffnen werden fehlende Migrationen sofort angewendet.
- Eine ausgelieferte Datei wird nicht mehr geändert; jede Änderung ist eine neue Nummer.
- Nur SQL, das Cloudflare D1 annimmt: kein `ATTACH`, `VACUUM`, `PRAGMA journal_mode`, `load_extension`, keine eigenen Funktionen und keine Transaktionsbefehle (`BEGIN`, `COMMIT` …) in der Datei. `tests/test_journal_db.py` prüft das für jede Migration.
- Migration `0002` legt `konto`, `instrument`, `buchung` und die Sicht `buchung_gueltig` an und fügt Konto `1` ein. Das Upgrade von Schema 1 ist additiv und hat keine destruktiven Schritte. `tests/test_journal_db_bookings.py` führt es an einer temporären Datei aus und prüft Zeilenerhalt, Integrität und Fremdschlüssel.
- Migration `0003` ergänzt die Eingabetabellen und die Vergabehistorie für interne IDs. Das Upgrade von Schema 2 erhält bestehende Zeilen ohne Lösch- oder Überschreibschritte. `tests/test_journal_db_inputs.py` probt es an einer temporären Datei mit synthetischen Instrumenten und Buchungsfassungen und prüft Integrität und Fremdschlüssel.
- Migration `0004` ergänzt Prüfwerte, Anfrage-IDs und den SQL-Schutz gegen mehrfach vergebene Broker-Referenzen. Der lokale Migrationsläufer berechnet die Prüfwerte aller Fassungen, auch für korrigierte oder entfernte Buchungen. Dafür setzt er den Änderungsschutz innerhalb derselben Transaktion kurz aus und stellt ihn vor dem Commit wieder her. Bestehende Buchungsfelder und Zeilen bleiben erhalten. `tests/test_journal_db_rules.py` prüft das Upgrade von Schema 3 und den Rückfall bei einem Fehler an temporären Dateien.
- Migration `0005` legt vier schreibgeschützte Sichten an. Das Upgrade von Schema 4 enthält keine Lösch- oder Überschreibschritte. `tests/test_journal_db_views.py` prüft Zeilenerhalt, Integrität und Schreibschutz an einer temporären SQLite-Datei mit synthetischen Daten.
- Migration `0006` ergänzt die leere Tabelle `journal_aktiv`. Sie kann genau einen Eintrag mit dem Aktivierungszeitpunkt in UTC aufnehmen. Alle vorhandenen Zeilen bleiben erhalten. Die Migration aktiviert die Datenbank nicht. `tests/test_journal_db_booking_service.py` prüft das Upgrade von Schema 5, den Zeilenerhalt und die Integritätsregeln an einer temporären Datei.
- Migration `0007` erhält bestehende Watchlist-Mitgliedschaften und ergänzt den Mitgliedschaftsstatus, die Fassung sowie Belege für bestätigte manuelle Kurse. Bestehende Kurszeilen und Buchungsfassungen bleiben erhalten. Hinweise zur Bestätigung stehen im [MCP-Handbuch](BOOKING_MCP.md#korrekturen-watchlist-und-manuelle-kurse).
- Migration `0008` ergänzt die leere Tabelle `journal_vergleich` für den [nächtlichen Vergleich](#nächtlicher-vergleich). Das Upgrade von Schema 7 ist additiv. `tests/test_journal_db_compare.py` prüft Zeilenerhalt, Integrität und die Regeln der Tabelle an einer temporären Datei.
- Migration `0009` ergänzt die leere Tabelle `journal_wechsel` für den Stand bei der [Umstellung](#umstellung) und den Export für den Rückweg. Das Upgrade von Schema 8 ist additiv. `tests/test_journal_db_switch.py` prüft Zeilenerhalt, Integrität und die Regeln der Tabelle an einer temporären Datei.

## Buchungen und Fassungen

- `JournalRepository` in `portfolio_dashboard.journal_db.bookings` arbeitet mit einer Verbindung aus `open_journal`. Schreibvorgänge stehen in `with db:`. Bei einem Fehler wird der gesamte Block zurückgerollt.
- `add_instrument` speichert die Spalten aus `Instrumente`. `geprueft` bleibt das Datum der Besitzerprüfung des Listings. `aktienform` ist für Aktien, `anteilsklasse` für ETFs. `instruments()` liefert die Stammdaten des Kontos.
- `add_booking` vergibt die nächste Nummer anhand aller Fassungen des Kontos. Auch entfernte Buchungen zählen mit. Die Nummernvergabe und das Schreiben laufen unter derselben SQLite-Schreibsperre.
- `correct_booking` und `remove_booking` hängen eine Fassung an die gültige Buchung an. `history(txn_id)` liefert auch frühere und entfernte Fassungen. Die Sicht `buchung_gueltig` liefert die höchste Fassung, sofern sie keine Entfernung ist.
- `valid_bookings()` liefert die gültigen Fassungen nach Tag und Buchungsnummer. `BookingVersion.as_transaction()` übergibt die Felder für die FIFO-Berechnung an `ledger.py`. Die Quellzeile ist `0`, weil es keine Sheet-Zeile gibt.
- Beträge und Stückzahlen werden als endliche `Decimal`-Werte übergeben. SQLite speichert sie als Text mit Dezimalpunkt, ohne Exponent und ohne überflüssige Nachkommastellen. Tage stehen im ISO-Format, Erfassungszeiten in UTC.
- Vor jeder Änderung prüft `check_booking` den daraus entstehenden Stand des Kontos mit dem FIFO-Ledger. Auch nachträgliche Korrekturen und Entfernungen dürfen keinen späteren Abgang ungedeckt lassen. War ein Instrument schon vorher fehlerhaft, etwa nach dem Upgrade von Schema 3, sperrt das weder Buchungen anderer Instrumente noch das Entfernen seiner Buchungen. Eine neue oder korrigierte Buchung für dieses Instrument muss seinen Stand in Ordnung bringen. Eine gesetzte Broker-Referenz darf je Konto nur einmal in den gültigen Fassungen erscheinen.
- Der Prüfwert ist SHA-256 über die kompakte JSON-Liste aus ISO-Tag, ISIN, Buchungsart, kanonischer Stückzahl und kanonischem Betrag. Dezimalwerte sind JSON-Strings. Ein fehlender Betrag ist `null`.
- Eine neue oder korrigierte Buchung ohne Broker-Referenz, deren Prüfwert bereits im gültigen Journal vorkommt, löst `moegliche_dublette` aus. Die Meldung in `BookingRejected.check.warnings` nennt die bestehende `txn_id`. Nach Prüfung erlaubt `bestaetigt=True` die Buchung. Fehler in `BookingRejected.check.errors` sperren sie weiterhin.
- Eine optionale `anfrage_id` gehört je Konto zu einer Buchung oder Korrektur. Ein erneuter Aufruf mit identischen Feldern liefert die ursprünglich gespeicherte Fassung, auch nach Korrektur oder Entfernung. Bei einer Korrektur gehören die Zielnummer und die Begründung zur Anfrage. Geänderte Felder mit derselben ID ergeben `request_id_conflict`.

## Watchlist, Kurse und Hebeldaten

- `add_instrument_without_isin` übernimmt einen Instrumentdatensatz mit leerer ISIN und vergibt unter der Schreibsperre die nächste interne ID des Kontos ab `X-00001`. Vergebene IDs bleiben nach dem Löschen des Instruments reserviert. `yahoo_symbol` und `geprueft` müssen für interne IDs leer bleiben.
- `add_watchlist_entry` nimmt ein bekanntes Instrument pro Konto einmal auf. `watchlist_entries` liefert die Notiz und die Kennzeichnung `provisional` für einen ungeprüften Kandidaten.
- `add_manual_price` hängt den EUR-Kurs mit Quelle `hand` oder `import` und UTC-Erfassungszeit an. Ein fehlender Kurstag bleibt als `NULL` gespeichert und wird als „Kursstand unbekannt“ ausgegeben. `manual_prices` liefert pro Tag den zuletzt hinzugefügten Eintrag, auch wenn die Systemuhr zwischendurch zurückgestellt wurde. Der neueste datierte Kurs steht zuerst, ein undatierter Kurs zuletzt.
- `add_derivative` speichert die Eingabespalten aus `LEVERAGE_COLUMNS` als Rohwerte. Berechnete Sheet-Spalten bleiben außerhalb der Datenbank. `derivative` liefert `None`, wenn kein Hebeldatensatz vorhanden ist.

### Ersatzkurse im Depot

Bei `PORTFOLIO_SOURCE=journal_db` hat ein bewertbarer Anbieterkurs Vorrang. Fehlt er, vergleicht der Tageslauf den letzten gespeicherten Schlusskurs des verifizierten Listings mit dem neuesten datierten manuellen EUR-Kurs. Der jüngere Kurstag gewinnt, am selben Tag der Schlusskurs. Ein Schlusskurs in Fremdwährung braucht den geprüften Wechselkurs nach EUR. Fehlt dieser, wird der Schlusskurs übersprungen und der Grund bleibt sichtbar. Ein undatierter manueller Kurs kommt zum Zug, wenn kein datierter Ersatzkurs verwendbar ist.

Depotposition, Tooltip und MCP-Depot nennen den Kurstag als „Letzter Kurs vom TT.MM.JJJJ“ oder „Kursstand unbekannt“, bei manuellen Einträgen mit „von Hand“. Das Datum macht das Alter sichtbar, eine Altersgrenze für Ersatzkurse gibt es nicht. Gespeicherte Schlusskurse entfallen aber nach 14 Tagen ([Marktdaten](MARKET_DATA.md)), danach bleibt nur ein manueller Kurs. Die Tagesänderung eines Ersatzkurses bleibt „n. v.“. Ohne verfügbaren Ersatzkurs bleibt die Position „n. v.“ mit Grund und geht nicht in die EUR-Summe ein. Für die Sheet-Quelle und die Renditehistorien gelten die bisherigen Regeln.

## Sheet-Export und Import

Der Betreiber führt den Export lokal mit dem Nur-Lese-Servicekonto aus. Es gelten `PORTFOLIO_SHEET_ID`, `PORTFOLIO_SHEETS_CREDENTIALS_FILE` und optional `PORTFOLIO_WATCHLIST_RANGE`. Der Export liest `Instrumente`, `Transaktionen`, `Kurse_manuell` und die konfigurierte Watchlist in einer Anfrage. Für das optionale Blatt `Derivate` gibt es eine eigene Anfrage. Die JSON-Datei enthält die gelesenen Zellwerte. Sie entsteht mit Rechten 0600 in einem privaten Verzeichnis außerhalb von Repository, Web-Dateien und Snapshot-Ordnern. Für jeden Export einen neuen Dateinamen wählen.

```bash
python -m portfolio_dashboard.journal_db export "$EXPORT_DATEI"
python -m portfolio_dashboard.journal_db import "$EXPORT_DATEI"
python -m portfolio_dashboard.journal_db import "$EXPORT_DATEI" --apply
```

Der Import braucht eine private, initialisierte Datei mit aktuellem Schema unter `JOURNAL_DB_FILE`. Bei einem älteren Stand zuerst eine Kopie sichern und das Upgrade separat mit `open_journal` wie oben beschrieben ausführen. Der Probelauf liest die Datenbank schreibgeschützt. Beide Importmodi prüfen den entstehenden Buchungsstand mit dem FIFO-Ledger und melden nur Anzahlen sowie bei Befunden Tabellen, Zeilennummern und Codes. Ein `null` für die Zeilennummer bezeichnet einen Befund ohne zugehörige Exportzeile. Abgelehnte Zeilen führen zu Exitcode 1.

Der Import zählt neue, unveränderte und geänderte Datensätze sowie fehlende aktive Buchungen. `txn_id` bleibt erhalten. Änderungen hängen eine Fassung mit Grund `import` an. Bei einer erneuten Aufnahme nach einer Entfernung entsteht die nächste Fassung. Stammdaten, Watchlist-Notizen und Hebeldaten werden über ihre Schlüssel aktualisiert. Die Watchlist braucht pro Zeile eine ISIN eines bekannten Instruments. Für manuelle Kurse gilt pro Instrument und Kurstag die letzte Zeile im Export. Ein geänderter Kurs hängt einen Preiseintrag an.

`--allow-removals` meldet im Probelauf die Folgen einer Entfernung. Zusammen mit `--apply` hängt es für jede fehlende aktive Buchung eine Entfernungsfassung an. Frühere Fassungen bleiben erhalten. Vor diesem Schritt die Anzahl fehlender Buchungen für genau diese Exportdatei prüfen. Beim Tausch von Broker-Referenzen zwischen Buchungen kann die Datenbank die Eindeutigkeit nur mit einem Zwischenschritt wahren. Der Import meldet solche Zyklen mit `broker_ref_cycle` und verlangt eine vorherige Klärung.

`--apply` übernimmt alle Änderungen in einer Transaktion. Sobald `journal_aktiv` einen Eintrag enthält, lehnt dieselbe Transaktion den schreibenden Import mit `journal_already_active` ab. Probelauf und Abgleich bleiben möglich. Bei einer Ablehnung oder einem Schreibfehler bleibt der vorherige Datenstand erhalten. Für den Rückweg nach einem erfolgreichen Import die veränderte Datei beiseitelegen und die private Kopie von vor dem Import nach dem unten beschriebenen Verfahren zurücklegen. Die Preise und Buchungsfassungen aus dem Import stehen weiterhin in der beiseitegelegten Datei. Die Tests in `tests/test_journal_db_import.py` proben Import, Upgrade von Schema 4, Zeilenerhalt und Integritätsregeln mit synthetischen Daten in temporären SQLite-Dateien.

## Abgleich mit einem eingefrorenen Export

```bash
python -m portfolio_dashboard.journal_db reconcile "$EXPORT_DATEI" --report "$BERICHT_DATEI"
```

Der Abgleich wertet den Export und die gültigen Buchungen aus `JOURNAL_DB_FILE` mit demselben FIFO-Ledger aus. Die Datenbank wird mit aktuellem Schema schreibgeschützt geöffnet. Je Instrument werden Stückzahl, offene Lose mit Datum, Stückzahl und Kosten, verbleibender Einstand sowie Verkäufe und Ausbuchungen mit realisiertem Ergebnis verglichen. Dazu kommen die Summen der erfassten Gebühren und Steuern, die Stammdaten, die Watchlist-Zugehörigkeit mit Notiz und Prüfflag, die manuellen Kurse je Kurstag und die rohen Hebeldaten. Die Dezimalwerte werden ohne Toleranz verglichen. Verschiedene Schreibweisen wie `10` und `10.00` sind gleich.

Ein Instrument mit denselben FIFO-Fehlercodes auf beiden Seiten zählt unter `equal_invalid`. Unterschiedliche Fehlerzustände und nicht auswertbare Eingabezeilen erscheinen als Abweichungen. Die Terminalausgabe enthält Anzahlen und Codes. Exitcode 0 steht für null Abweichungen, Exitcode 1 für Abweichungen oder einen fehlgeschlagenen Abgleich. Der JSON-Bericht hält die betroffenen Instrumente und Werte fest. Er braucht einen neuen Dateipfad in einem privaten Verzeichnis außerhalb von Repository, Web-Dateien und Snapshot-Ordnern und erhält Dateirechte 0600.

## Sternschema

Nach dem Öffnen mit `open_journal` stehen die Analysesichten auf derselben SQLite-Verbindung bereit. `fakt_buchung` enthält je `(konto_id, txn_id)` die gültige Fassung aus `buchung_gueltig`. `dim_instrument` hat den Schlüssel `(konto_id, isin)`, `dim_konto` den Schlüssel `konto_id`. `dim_datum` enthält jeden ISO-Tag mit einer gültigen Buchung oder einem datierten manuellen Kurs einmal. Frühere Fassungen, entfernte Buchungen und undatierte Kurse tragen keinen Tag bei.

`stueck_signiert` ist Dezimaltext mit einem Minuszeichen bei Verkauf und Ausbuchung. Betrag, Gebühr, Steuer und Kurs behalten ihren exakten Textwert oder `NULL` bei fehlender Angabe. SQL-Summen über Dezimalwerte sind Näherungen. Exakte Summen werden in Python aus den Textwerten mit `Decimal` und ausreichender Präzision berechnet. FIFO-Kosten und realisierte Ergebnisse kommen aus `ledger.py`.

**Nettostückzahl je Instrument als Näherung**

```sql
SELECT i.isin, i.name, SUM(CAST(f.stueck_signiert AS REAL)) AS netto_stueck
FROM fakt_buchung AS f
JOIN dim_instrument AS i ON i.konto_id = f.konto_id AND i.isin = f.isin
WHERE f.konto_id = 1
GROUP BY i.isin, i.name
ORDER BY i.isin;
```

**Anzahl der Buchungen je Tag und Buchungsart**

```sql
SELECT d.datum, f.art, COUNT(*) AS anzahl
FROM fakt_buchung AS f
JOIN dim_datum AS d ON d.datum = f.datum
WHERE f.konto_id = 1
GROUP BY d.datum, f.art
ORDER BY d.datum, f.art;
```

**Verkäufe mit den Geldwerten der gültigen Fassung**

```sql
SELECT txn_id, datum, isin, betrag_eur, gebuehr_eur, steuern_eur, kurs_eur
FROM fakt_buchung
WHERE konto_id = 1 AND art = 'Verkauf'
ORDER BY datum, txn_id;
```

## Verschlüsselte Sicherung

`JOURNAL_BACKUP_KEY_FILE` enthält den absoluten Pfad der Schlüsseldatei. Dafür ein eigenes Verzeichnis ohne Schreibrechte für andere wählen. Das Verzeichnis muss bestehen und außerhalb von Checkout, Web- und Snapshot-Ordnern liegen. `backup-key` erzeugt dort einmalig eine 32-Byte-Schlüsseldatei (0600) und lässt bestehende Dateien unverändert.

```bash
python -m portfolio_dashboard.journal_db backup-key --create "$JOURNAL_BACKUP_KEY_FILE"
```

Die Schlüsseldatei als Datei im Passwortmanager hinterlegen. Bei Kartenverlust wird genau diese Datei benötigt. Für den Upload gelten dieselben R2-Einstellungen wie beim [Pi-Backend](PI_BACKEND.md#umgebung): `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` und `R2_BUCKET`.

**Vor der ersten Sicherung die Bucket-Regeln prüfen:** Lifecycle- und Bucket-Lock-Regel der täglichen Sicherung dürfen nur für den Präfix `backup/master-` gelten ([Pi-Backend](PI_BACKEND.md#r2-bucket-und-zugangsdaten)). Mit dem Präfix `backup/` würde Cloudflare auch die Journalkopien nach 14 Tagen löschen, und die Sperre würde das Aufräumen mit `backup_pending` abbrechen.

Ein Import mit gespeicherten Änderungen legt nach dem Commit eine konsistente SQLite-Kopie an. Die Kopie wird mit gzip komprimiert und mit AES-256-GCM verschlüsselt, bevor sie unter `<JOURNAL_DB_FILE>.backups/` gespeichert und nach `backup/journal/` im privaten R2-Bucket übertragen wird. Im Importbericht steht das Ergebnis im Feld `backup`. Ein Sicherungsfehler lässt den bereits gespeicherten Import bestehen. `backup` erstellt auch ohne Import eine neue Sicherung. `backup --pending` eignet sich für einen Timer und überträgt die vorgemerkten Dateien erneut.

```bash
python -m portfolio_dashboard.journal_db backup
python -m portfolio_dashboard.journal_db backup --pending
```

- `backup_key_missing` oder `backup_key_invalid`: Schlüsselpfad, Zugriff und Dateirechte prüfen. Ohne gültigen Schlüssel wird keine neue Sicherung erstellt und nichts hochgeladen. Nach der Behebung mit `backup` eine neue Kopie erstellen.
- `backup_pending`: Der Upload oder die Aufbewahrung muss erneut versucht werden. Die lokale Datei mit Endung `.pending` bleibt bis zum bestätigten Upload erhalten. Ein neuer Versuch verwendet denselben Objektschlüssel.
- `backup_invalid` oder `backup_object_conflict` beim Nachsenden: Die betroffene Datei und den zugehörigen Schlüssel prüfen. Bei einem Konflikt liegt unter demselben R2-Objektschlüssel eine andere Datei. Die ausstehende Kopie bleibt für die Prüfung erhalten.
- `file_unavailable` beim Nachsenden: Eine Datei im Sicherungsverzeichnis ist nicht lesbar oder hat andere Rechte als 0600. Die übrigen Kopien werden trotzdem übertragen.
- `backup_local_failed` im Importbericht: Private Pfade, freien Speicher und Datenbankzugriff prüfen. Danach mit `backup` den gespeicherten Stand erneut sichern.

Lokal und in R2 bleiben alle Kopien der letzten 48 Stunden und zusätzlich je die neueste Kopie der letzten 30 Kalendertage einschließlich heute erhalten. Es gilt UTC. Die neueste Kopie bleibt unabhängig von ihrem Alter erhalten, auch wenn lange keine Buchung hinzukommt. Ältere Kopien werden bei Sicherungs- und Wiederholungsversuchen gelöscht. Ausstehende lokale Uploads werden bis zur erfolgreichen Übertragung aufgehoben.

### Wiederherstellung proben

Eine verschlüsselte Kopie aus R2 herunterladen und mit dem zugehörigen Schlüssel prüfen. Der Befehl stellt die Kopie in einem privaten temporären Verzeichnis wieder her, prüft SQLite-Integrität und Fremdschlüssel und entfernt die temporäre Datei anschließend. `newer_bookings` zählt Buchungsnummern mit einer neueren Fassung in der laufenden Datenbank unter `JOURNAL_DB_FILE`, einschließlich neu erfasster, korrigierter und entfernter Buchungen.

```bash
python -m portfolio_dashboard.journal_db restore-check "$SICHERUNGSDATEI"
```

### Nach Kartenverlust wiederherstellen

1. Die neueste erfolgreich hochgeladene Kopie unter `backup/journal/` herunterladen. Die Schlüsseldatei aus dem Passwortmanager in ein privates Verzeichnis zurückholen und mit Rechten 0600 unter `JOURNAL_BACKUP_KEY_FILE` eintragen.
2. Einen absoluten, freien Zielpfad außerhalb von Checkout, Web- und Snapshot-Ordnern in einem bestehenden Verzeichnis mit Rechten 0700 wählen. Der Code-Stand muss mindestens so neu sein wie das Schema der Sicherung; Kopien mit älterem Schema werden angenommen und unverändert zurückgeschrieben. Bei `backup_invalid` zunächst Schlüssel, Download und Code-Stand prüfen.

   ```bash
   python -m portfolio_dashboard.journal_db restore "$SICHERUNGSDATEI" "$NEUE_DB_DATEI"
   ```

3. Buchungen und Korrekturen seit der letzten hochgeladenen Kopie anhand der Sheet-Historie und der Abrechnungen prüfen und fehlende Änderungen nachtragen. Wenn die alte Datenbank noch lesbar ist, sie samt SQLite-Begleitdateien für den Abgleich aufheben und mit `restore-check` die Zahl der neueren Buchungen feststellen.
4. Erst danach `JOURNAL_DB_FILE` auf die wiederhergestellte Datei setzen. Hat die Kopie ein älteres Schema als der Code, das Upgrade wie unter [Migrationen](#migrationen) beschrieben zuerst an einer privaten Kopie erproben.

## Nächtlicher Vergleich

Mit `JOURNAL_COMPARE_ENABLED=1` läuft nach der Veröffentlichung des Tageslaufs ein Vergleich zwischen Sheet und Journaldatenbank — nur wenn `PORTFOLIO_SOURCE=google_sheets` gilt, `JOURNAL_DB_FILE` gesetzt ist und keine Aktiv-Markierung (`journal_aktiv`) vorliegt. Standardmäßig ist der Vergleich ausgeschaltet.

1. Die Sheet-Bereiche werden einmal als eingefrorener Export im Speicher gelesen.
2. Neue und geänderte Zeilen werden importiert (`allow_removals=False`); fehlende Buchungen bleiben stehen und zählen als `missing_booking`. Eine abgelehnte Zeile blockiert alle Importe dieser Nacht und zählt als Abweichung. Eine [Sicherung](#verschlüsselte-sicherung) legt dieser Import nicht an.
3. Danach folgen derselbe [Abgleich](#abgleich-mit-einem-eingefrorenen-export) wie bei `reconcile` und, wenn keine Zeile abgelehnt wurde, ein Vergleich der Ergebnisse beider Quellen: Positionen, Listings, Watchlist und Hebeldaten. Die Kursspalten der Watchlist und ein unlesbarer Handelskurs (`kurs_eur`) gehören zu keinem der beiden Depots und zählen nicht.
4. In `journal_vergleich` landen pro Tag nur Ergebnis, Abweichungszahl, Codes und Importzähler. Zwei Läufe am selben Tag zählen einmal; eine Abweichung dieses Tages gewinnt. Tage ohne Vergleich (z. B. Sheet nicht lesbar oder Lauf fehlgeschlagen) zählen weder noch setzen sie den Zähler zurück.
5. Fehler oder Abweichungen ändern weder Status noch Ergebnis des Depot-Laufs und verzögern die Veröffentlichung nicht. Abweichungen senden eine tägliche Betriebswarnung ausschließlich mit Anzahl und Codes.

Den Fortschritt (Ziel: `28 von 28` saubere Tage in Folge) zeigen:

```bash
python -m portfolio_dashboard.journal_db compare-status
```

und bei gesetztem `JOURNAL_COMPARE_ENABLED=1` das MCP-Werkzeug `get_status` im Feld `journal_compare`.

## Schreibgeschützte Kopie im Sheet

Mit `JOURNAL_SHEET_COPY_ENABLED=1` schreibt die Anwendung eine reine Lesekopie der aktiven Journaldatenbank in drei eigene Sheet-Reiter — nur wenn `PORTFOLIO_SOURCE=journal_db` gilt, `JOURNAL_DB_FILE` gesetzt ist und die Aktiv-Markierung (`journal_aktiv`) vorliegt. Standardmäßig ist die Kopie ausgeschaltet.

**Einrichtung durch den Eigentümer (einmalig):**

1. Im Ziel-Sheet drei leere Reiter mit genau diesen Namen anlegen:
   - `Kopie Transaktionen`
   - `Kopie Instrumente`
   - `Kopie Watchlist`
2. Die bereits vorhandenen getrennten Schreibzugangsdaten (`JOURNAL_WRITER_CREDENTIALS_FILE` oder `WATCHLIST_WRITER_CREDENTIALS_FILE` sowie `JOURNAL_WRITER_SHEET_ID` oder `WATCHLIST_WRITER_SHEET_ID`) bereitstellen. Der Leseschlüssel (`PORTFOLIO_SHEETS_CREDENTIALS_FILE`) wird abgewiesen.
3. `JOURNAL_SHEET_COPY_ENABLED=1` setzen.

Schritt 2 und 3 gelten für beide Dienste: `~/.config/depot-mcp.env` für die Kopie nach jeder Buchung und `~/.config/depot-backend.env` für die nächtliche Kopie.

**Verhalten und Schutzregeln:**

- Vor jedem Schreiben prüft der Schreiber, ob alle drei Reiter entweder vollständig leer sind oder in Zelle `A1` seine eigene Markierung (`Nur-Lese-Kopie aus der Journaldatenbank …`) als Klartext tragen. Enthält ein Reiter fremden Inhalt (oder eine Formel in `A1`), wird kein Reiter verändert und der Status lautet `Kopie nicht aktualisiert`.
- Der Schreiber lehnt jeden Bereich außerhalb der drei Reiter ab — auch bei veränderter Konfiguration. Bestehende Reiter, Formeln und Formatierungen werden nie verändert, und es werden keine Änderungen aus der Kopie zurückgelesen.
- Zeile 1 enthält den Zeitpunkt der Kopie sowie den Hinweis, dass Änderungen hier keine Wirkung haben. Zeile 2 enthält die Spaltenüberschriften.
- Jeder Lauf ersetzt den Inhalt der drei Reiter vollständig durch alle gültigen Buchungen (`buchung_gueltig`), Instrumente und aktiven Watchlist-Einträge (`aktiv = 1`) (`valueInputOption=RAW`). Texte, die mit `=`, `+`, `-` oder `@` beginnen, bleiben dadurch unveränderter Klartext und werden nie zu Formeln. Weniger Zeilen als beim vorherigen Lauf lassen keine alten Zeilen stehen.
- Jeder Reiter braucht zwei Zeilen mehr als Einträge. Neue Reiter haben 1000 Zeilen; reicht das nicht, bleibt die Kopie mit dem Code `tab_too_small` stehen, bis der Eigentümer Zeilen ergänzt.
- Es läuft immer nur eine Kopie. Eine zweite wartet bis zu 30 Sekunden und meldet danach `copy_busy`.
- Die Kopie läuft nach jeder gespeicherten Buchung, Korrektur oder Rücknahme (nicht bei manuellen Kursen) sowie nach der Veröffentlichung des Tageslaufs. Watchlist-Änderungen erscheinen bei der nächsten Buchung oder beim nächsten Tageslauf.
- Schlägt die Kopie fehl, bleibt die Buchung in der Datenbank gespeichert; die MCP-Antwort meldet im Feld `sheet_copy` den ausstehenden Stand (`status: "pending"`). Im Sheet bleibt so lange der vorige Stand mit seinem Zeitpunkt stehen. Der nächste Lauf schreibt den vollständigen Stand erneut und repariert die Kopie.

## Umstellung

Dieser Abschnitt führt den Eigentümer Schritt für Schritt durch die Vorbereitung, den Wechsel auf `journal_db`, die Kontrolle danach und den Rückweg zum Sheet. Die Befehle setzen die Aktiv-Markierung in der Datenbank; `PORTFOLIO_SOURCE` und den Neustart der Dienste übernimmt der Eigentümer selbst.

Zwischen gesetzter Aktiv-Markierung und umgestelltem `PORTFOLIO_SOURCE` (oder umgekehrt) können weder Sheet noch Datenbank beschrieben werden. Dieser Zustand ist gewollt und verhindert doppelte Änderungen.

### Einstellungen

Nachtlauf und MCP-Dienst lesen getrennte Umgebungsdateien: `~/.config/depot-backend.env` für das Backend und `~/.config/depot-mcp.env` für den MCP-Dienst. Alle hier genannten Variablen stehen als Referenz in `.env.example`.

| Einstellung | Datei | Bedeutung | Standard |
|---|---|---|---|
| `PORTFOLIO_SOURCE` | beide | Journalquelle: `google_sheets` oder `journal_db`. | `google_sheets` |
| `JOURNAL_DB_FILE` | beide | Absoluter Pfad zur privaten Journaldatenbank (Verzeichnis 0700, Datei 0600). | leer (aus) |
| `JOURNAL_COMPARE_ENABLED` | `depot-backend.env` | Mit `1` läuft der [nächtliche Vergleich](#nächtlicher-vergleich) bei `PORTFOLIO_SOURCE=google_sheets`. | leer (aus) |
| `JOURNAL_SHEET_COPY_ENABLED` | beide | Mit `1` schreibt die Anwendung die [schreibgeschützte Kopie im Sheet](#schreibgeschützte-kopie-im-sheet) bei aktivem `journal_db`. | leer (aus) |
| `JOURNAL_BACKUP_KEY_FILE` | beide | Absoluter Pfad der privaten 32-Byte-Schlüsseldatei (0600) für die [verschlüsselte Sicherung](#verschlüsselte-sicherung). | leer (aus) |
| `JOURNAL_WRITES_ENABLED` | `depot-mcp.env` | Mit `1` sind bestätigte Buchungen, Korrekturen, Watchlist-Änderungen und manuelle Kurse über den MCP-Dienst erlaubt. | leer (aus) |
| `JOURNAL_WRITER_SHEET_ID` | beide | Sheet-ID für die getrennten Schreibzugangsdaten (Buchungen und schreibgeschützte Kopie; Fallback `WATCHLIST_WRITER_SHEET_ID`). | leer |
| `JOURNAL_WRITER_CREDENTIALS_FILE` | beide | Pfad zur getrennten Schreib-Schlüsseldatei (Fallback `WATCHLIST_WRITER_CREDENTIALS_FILE`). | leer |
| `PORTFOLIO_SHEET_ID` | beide | Sheet-ID für Vergleichsphase, Export und den Abgleich der Kopie. | leer |
| `PORTFOLIO_SHEETS_CREDENTIALS_FILE` | beide | Nur-Lese-Servicekonto für Vergleichsphase und Export. | leer |
| `PORTFOLIO_WATCHLIST_RANGE` | beide | Optionaler A1-Bereich der Watchlist in Vergleichsphase und Export; bei `journal_db` ungenutzt. | leer |

Die R2-Zugangsdaten (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`) für die verschlüsselte Sicherung sind im [Pi-Backend](PI_BACKEND.md#umgebung) dokumentiert.

### Vergleichsphase

1. Private Journaldatenbank anlegen, aktuellen Stand aus dem Sheet exportieren, importieren und abgleichen (siehe [Sheet-Export und Import](#sheet-export-und-import) sowie [Abgleich mit einem eingefrorenen Export](#abgleich-mit-einem-eingefrorenen-export)).
2. Sicherungsschlüssel einmalig mit `backup-key --create` anlegen, im Passwortmanager sichern und `JOURNAL_BACKUP_KEY_FILE` setzen.
3. In `~/.config/depot-backend.env` `JOURNAL_DB_FILE` und `JOURNAL_COMPARE_ENABLED=1` setzen (`PORTFOLIO_SOURCE` bleibt `google_sheets`).
4. Fortschritt prüfen:

   ```bash
   python -m portfolio_dashboard.journal_db compare-status
   ```

   Erforderlich sind **28 saubere Tage in Folge**, ein höchstens 2 Tage alter letzter Vergleich, eine erfolgreich hochgeladene Sicherung der letzten 24 Stunden und keine ausstehenden Uploads.

### Umschalten

1. Vorbedingungen schreibgeschützt prüfen (Exitcode 0 bedeutet bereit):

   ```bash
   python -m portfolio_dashboard.journal_db switch-check
   ```

   Jede Bedingung liefert Ja/Nein und bei Ablehnung einen eigenen Code (`journal_already_active`, `compare_days_insufficient`, `compare_too_old`, `backup_too_old`, `backup_pending`, `backup_location`).
2. Änderungen übernehmen, die seit dem letzten nächtlichen Vergleich im Sheet dazugekommen sind. Die Prüfung erkennt sie nicht, und nach der Umstellung fehlen sie in der Datenbank. Ab diesem Export bis zum Ende der Umstellung nichts mehr im Sheet ändern. `reconcile` muss 0 Abweichungen melden:

   ```bash
   python -m portfolio_dashboard.journal_db export "$EXPORT_DATEI"
   python -m portfolio_dashboard.journal_db import "$EXPORT_DATEI" --apply
   python -m portfolio_dashboard.journal_db reconcile "$EXPORT_DATEI" --report "$BERICHT_DATEI"
   ```

3. Eine frische Sicherung anstoßen und ausstehende Uploads nachsenden:

   ```bash
   python -m portfolio_dashboard.journal_db backup
   python -m portfolio_dashboard.journal_db backup --pending
   ```

4. Aktiv-Markierung nach bestandener Prüfung setzen:

   ```bash
   python -m portfolio_dashboard.journal_db activate
   ```

   Ab diesem Moment lehnen Import (`--apply`), nächtlicher Vergleich und Sheet-Schreiber ab. Der Befehl speichert gleichzeitig den Ausgangsstand von Buchungen, manuellen Kursen, Watchlist und Instrumenten in `journal_wechsel`. Ohne diesen Ausgangsstand ist kein Export für den Rückweg möglich (`switch_baseline_missing`), deshalb die Markierung nie von Hand setzen.
5. In `~/.config/depot-backend.env` und `~/.config/depot-mcp.env` `PORTFOLIO_SOURCE=journal_db` setzen und `JOURNAL_COMPARE_ENABLED` entfernen oder leeren. Für die [schreibgeschützte Kopie](#schreibgeschützte-kopie-im-sheet) in beiden Dateien `JOURNAL_SHEET_COPY_ENABLED=1` sowie die Schreibzugangsdaten setzen; für Buchungen über MCP in `~/.config/depot-mcp.env` `JOURNAL_WRITES_ENABLED=1`.
6. Beide Dienste neu starten.

### Kontrolle nach der Umstellung

- Mit dem MCP-Werkzeug `list_transactions` prüfen, dass die Buchungen dem letzten Sheet-Stand entsprechen. Mit `JOURNAL_WRITES_ENABLED=1` nennt der Hinweis einer Buchungsvorschau (`preview_booking`) die Journaldatenbank als Ziel; die Vorschau speichert nichts.
- `get_status` zeigt das Alter der Daten, aber nicht die Journalquelle.
- Den nächsten Nachtlauf abwarten und prüfen, dass Depot, Watchlist, Rendite, Risiko und Hebeldaten ohne Google-Lesesitzung durchlaufen.
- Bei aktiviertem `JOURNAL_SHEET_COPY_ENABLED=1` prüfen, dass die drei Reiter `Kopie Transaktionen`, `Kopie Instrumente` und `Kopie Watchlist` den aktuellen Zeitstempel in Zelle `A1` tragen.
- Sicherstellen, dass `backup --pending` keine ausstehenden Uploads meldet und die erste Sicherung nach einer Buchung in R2 unter `backup/journal/` liegt.

### Rückweg

1. Alle Änderungen seit der Umstellung (Buchungen, Korrekturen, Entfernungen, neue Instrumente, Watchlist-Änderungen und manuelle Kurse) in eine neue private JSON-Datei (0600) in der Spaltenreihenfolge der Sheet-Tabellen exportieren:

   ```bash
   python -m portfolio_dashboard.journal_db changes-since-switch "$AENDERUNGEN_DATEI"
   ```

   Zahlenwerte stehen mit deutschem Dezimalkomma und Daten im ISO-Format, damit sie sich direkt in das Sheet übertragen lassen. Watchlist-Zeilen ungeprüfter Instrumente haben leere Yahoo-Spalten, weil die Datenbank den Hinweis dort nicht auswertet; er steht in der Zeile unter `instrumente`. Die Datenbank merkt sich den exportierten Stand.
2. Aktiv-Markierung entfernen:

   ```bash
   python -m portfolio_dashboard.journal_db deactivate
   ```

   Ohne Export (`changes_export_missing`) oder nach weiteren Änderungen seit dem letzten Export (`changes_export_stale`) lehnt `deactivate` ab und nennt den nötigen Befehl. Alle Buchungen und Fassungen bleiben in der Datenbank erhalten.
3. Die exportierten Zeilen aus `$AENDERUNGEN_DATEI` manuell in die Sheet-Tabellen `Instrumente`, `Transaktionen`, `Kurse_manuell` und die Watchlist übertragen. Eine Zeile mit vorhandener `txn_id` ersetzt die bisherige; Einträge aus `removed_bookings` und `removed_watchlist` im Sheet entfernen.
4. Mit einem Export und `reconcile` prüfen, dass 0 Abweichungen vorliegen. Vorher weder `import --apply` noch den nächtlichen Vergleich laufen lassen: Beide übernehmen die alten Sheet-Werte als neue Fassung in die Datenbank.
5. In `~/.config/depot-backend.env` und `~/.config/depot-mcp.env` wieder `PORTFOLIO_SOURCE=google_sheets` setzen, bei Bedarf `JOURNAL_SHEET_COPY_ENABLED` abschalten und `JOURNAL_COMPARE_ENABLED=1` setzen. Danach beide Dienste neu starten.

Watchlist-Einträge ohne ISIN stehen mit leerer ISIN im Export. Ihre interne Nummer kennt nur die Datenbank, deshalb bleiben sie nach dem Rückweg im Abgleich eine Abweichung.

### Andere Nutzer des Sheets

- **Streamlit-Produktionsmodus:** Liest unverändert direkt aus dem Google Sheet. Bei aktivem `journal_db` sieht die Streamlit-Ansicht Änderungen erst nach einem Rückweg oder in den schreibgeschützten Kopie-Reitern.
- **Sheet-Schreiber (`journal_writer.py`, `watchlist_writer.py`, `watchlist-sync`):** Prüfen bei gesetztem `JOURNAL_DB_FILE` die Aktiv-Markierung unter der Schreibsperre und verweigern jeden Schreibzugriff auf das Sheet, solange `journal_aktiv` gesetzt ist.
- **Watchlist-Synchronisation:** Mit `PORTFOLIO_SOURCE=journal_db` schreibt `watchlist-sync` in die Journaldatenbank statt ins Sheet ([Watchlist-Synchronisation](WATCHLIST_SYNC.md)).
- **Manuelle Sheet-Bearbeitung und Formeln:** Die bestehenden Reiter, Formeln und Formatierungen werden durch die Umstellung weder verändert noch gelöscht. Manuelle Änderungen im Sheet fließen bei `journal_db` nicht mehr in das Depot zurück; die drei `Kopie …`-Reiter sind reine Lesekopien.
- **CLI-Export:** `python -m portfolio_dashboard.journal_db export` liest unabhängig von `PORTFOLIO_SOURCE` weiterhin das Sheet (etwa für den Vergleich beim Rückweg).

## Sicherung, Fehlerfall und Rückweg

Migrationen gehen nur vorwärts. Vor dem ersten Öffnen mit einem neuen Code-Stand alle Datenbankverbindungen schließen. Die Datei kopieren, wenn keine Datei mit Endung `-journal`, `-wal` oder `-shm` mehr daneben liegt:

```bash
cp -p "$JOURNAL_DB_FILE" '<private Kopie>'
```

- **Migration schlägt fehl:** Der letzte vollständig gespeicherte Stand bleibt mit seinen Daten. Ursache beheben und erneut öffnen.
- **Kollision in Schema 3:** Mehrfach vergebene Broker-Referenzen in gültigen Fassungen brechen Migration `0004` ab. Mit Schema-3-Code an einer privaten Kopie die kollidierenden Buchungen anhand der Abrechnungen prüfen und berechtigte Korrekturen als neue Fassungen erfassen. Das Upgrade zuerst an dieser Kopie wiederholen.
- **Rückweg von Schema 5:** Bei einem Fehler in Migration `0005` bleiben Schema 4 und seine Daten nutzbar. Nach einem erfolgreichen Upgrade braucht der Schema-4-Code die private Kopie von vor dem Upgrade. Änderungen seit der Kopie bleiben in der beiseitegelegten Datei erhalten.
- **Rückweg von Schema 6:** Schlägt die Migration fehl, bleibt Schema 5 nutzbar. Nach erfolgreicher Migration braucht der Schema-5-Code die private Kopie von vor dem Upgrade. Sobald Buchungen in Schema 6 hinzugekommen sind, muss die neuere Datei für den Abgleich erhalten bleiben. Die Kopie allein enthält diese Buchungen nicht.
- **Rückweg von Schema 8 (Vergleichstabelle):** Schlägt Migration `0008` fehl, bleibt Schema 7 nutzbar. Die Tabelle `journal_vergleich` speichert ausschließlich Tageszähler und Fehlercodes (keine Namen, ISINs, Beträge, Pfade oder Sheet-IDs). Nach dem Upgrade muss bei gesetztem `JOURNAL_DB_FILE` die Datenbank vor dem nächsten Sheet-Schreibvorgang auf dem aktuellen Schema stehen, weil Sheet-Schreiber sonst zum Schutz der Aktiv-Markierung ablehnen. Für einen Rückweg auf Schema-7-Code die private Kopie von vor dem Upgrade verwenden; nach dem Rücklegen fehlen spätere Änderungen und Vergleichstage in der Kopie.
- **Rückweg von Schema 9 (Wechselstand):** Schlägt Migration `0009` fehl, bleibt Schema 8 nutzbar. Das Upgrade ist additiv und verändert keine vorhandenen Zeilen. Vor dem nächsten Sheet-Schreibvorgang muss die Datenbank bei gesetztem `JOURNAL_DB_FILE` auf Schema 9 aktualisiert sein. Für einen Rückweg auf Schema-8-Code die private Kopie von vor dem Upgrade zurücklegen; spätere Änderungen seit der Kopie bleiben in der beiseitegelegten Datei erhalten.
- **Datei ist neuer als der Code** (nach einem Zurücksetzen des Codes): Sie wird abgelehnt und nicht verändert. Den neueren Code wieder einspielen oder die Kopie zurücklegen; spätere Änderungen fehlen in der Kopie.
- **Kopie zurücklegen:** Schreiber anhalten, die Datei samt vorhandenen SQLite-Begleitdateien (`-journal`, `-wal`, `-shm`) gemeinsam wegschieben, dann die Kopie mit `cp -p` an den alten Platz legen. Alte Begleitdateien neben der Kopie können diese beschädigen.
- **Nach einem Absturz** liegt eventuell eine `-journal`-Datei neben der Datenbank. Nicht löschen: Das nächste Öffnen räumt sie auf.
