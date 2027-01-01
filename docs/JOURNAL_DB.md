# Journaldatenbank

Eigene SQLite-Datei für das Depot-Journal (Epic #477, [ADR 0018](adr/0018-journaldatenbank.md)). Sie speichert Instrumente, Buchungsfassungen, Watchlist-Einträge, manuelle Kurse und Hebeldaten für Konto `1`. Die Anbindung von Dashboard, Nachtlauf und MCP-Dienst ist in #478 geplant.

## Einstellung

`JOURNAL_DB_FILE` ist die einzige Einstellung: der absolute Pfad der Datei. Ohne die Variable ist die Funktion aus. Erlaubt ist nur ein privater Ort:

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

## Sicherung, Fehlerfall und Rückweg

Migrationen gehen nur vorwärts. Vor dem ersten Öffnen mit einem neuen Code-Stand die Datei kopieren, solange niemand schreibt und keine Datei mit Endung `-journal` daneben liegt:

```bash
cp -p "$JOURNAL_DB_FILE" '<private Kopie>'
```

- **Migration schlägt fehl:** Der letzte vollständig gespeicherte Stand bleibt mit seinen Daten. Ursache beheben und erneut öffnen.
- **Kollision in Schema 3:** Mehrfach vergebene Broker-Referenzen in gültigen Fassungen brechen Migration `0004` ab. Mit Schema-3-Code an einer privaten Kopie die kollidierenden Buchungen anhand der Abrechnungen prüfen und berechtigte Korrekturen als neue Fassungen erfassen. Das Upgrade zuerst an dieser Kopie wiederholen.
- **Rückweg von Schema 5:** Bei einem Fehler in Migration `0005` bleiben Schema 4 und seine Daten nutzbar. Nach einem erfolgreichen Upgrade braucht der Schema-4-Code die private Kopie von vor dem Upgrade. Änderungen seit der Kopie bleiben in der beiseitegelegten Datei erhalten.
- **Datei ist neuer als der Code** (nach einem Zurücksetzen des Codes): Sie wird abgelehnt und nicht verändert. Den neueren Code wieder einspielen oder die Kopie zurücklegen; spätere Änderungen fehlen in der Kopie.
- **Kopie zurücklegen:** Schreiber anhalten, die Datei und eine vorhandene `-journal`-Datei gemeinsam wegschieben, dann die Kopie mit `cp -p` an den alten Platz legen. Eine alte `-journal`-Datei neben der Kopie kann diese beschädigen.
- **Nach einem Absturz** liegt eventuell eine `-journal`-Datei neben der Datenbank. Nicht löschen: Das nächste Öffnen räumt sie auf.

Verschlüsselte Sicherung und geprobte Wiederherstellung sind noch nicht umgesetzt (#489).
