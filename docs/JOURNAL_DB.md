# Journaldatenbank

Eigene SQLite-Datei für das Depot-Journal (Epic #477, [ADR 0018](adr/0018-journaldatenbank.md)). Sie speichert Instrumente und Buchungsfassungen für Konto `1`. Die Anbindung von Dashboard, Nachtlauf und MCP-Dienst ist in #478 geplant.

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

## Buchungen und Fassungen

- `JournalRepository` in `portfolio_dashboard.journal_db.bookings` arbeitet mit einer Verbindung aus `open_journal`. Schreibvorgänge stehen in `with db:`. Bei einem Fehler wird der gesamte Block zurückgerollt.
- `add_instrument` speichert die Spalten aus `Instrumente`. `geprueft` bleibt das Datum der Besitzerprüfung des Listings. `aktienform` ist für Aktien, `anteilsklasse` für ETFs. `instruments()` liefert die Stammdaten des Kontos.
- `add_booking` vergibt die nächste Nummer anhand aller Fassungen des Kontos. Auch entfernte Buchungen zählen mit. Die Nummernvergabe und das Schreiben laufen unter derselben SQLite-Schreibsperre.
- `correct_booking` und `remove_booking` hängen eine Fassung an die gültige Buchung an. `history(txn_id)` liefert auch frühere und entfernte Fassungen. Die Sicht `buchung_gueltig` liefert die höchste Fassung, sofern sie keine Entfernung ist.
- `valid_bookings()` liefert die gültigen Fassungen nach Tag und Buchungsnummer. `BookingVersion.as_transaction()` übergibt die Felder für die FIFO-Berechnung an `ledger.py`. Die Quellzeile ist `0`, weil es keine Sheet-Zeile gibt.
- Beträge und Stückzahlen werden als endliche `Decimal`-Werte übergeben. SQLite speichert sie als Text mit Dezimalpunkt, ohne Exponent und ohne überflüssige Nachkommastellen. Tage stehen im ISO-Format, Erfassungszeiten in UTC.

## Sicherung, Fehlerfall und Rückweg

Migrationen gehen nur vorwärts. Vor dem ersten Öffnen mit einem neuen Code-Stand die Datei kopieren, solange niemand schreibt und keine Datei mit Endung `-journal` daneben liegt:

```bash
cp -p "$JOURNAL_DB_FILE" '<private Kopie>'
```

- **Migration schlägt fehl:** Der letzte vollständig gespeicherte Stand bleibt mit seinen Daten. Ursache beheben und erneut öffnen.
- **Datei ist neuer als der Code** (nach einem Zurücksetzen des Codes): Sie wird abgelehnt und nicht verändert. Den neueren Code wieder einspielen oder die Kopie zurücklegen; spätere Änderungen fehlen in der Kopie.
- **Kopie zurücklegen:** Schreiber anhalten, die Datei und eine vorhandene `-journal`-Datei gemeinsam wegschieben, dann die Kopie mit `cp -p` an den alten Platz legen. Eine alte `-journal`-Datei neben der Kopie kann diese beschädigen.
- **Nach einem Absturz** liegt eventuell eine `-journal`-Datei neben der Datenbank. Nicht löschen: Das nächste Öffnen räumt sie auf.

Verschlüsselte Sicherung und geprobte Wiederherstellung sind noch nicht umgesetzt (#489).
