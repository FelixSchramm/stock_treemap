# SQLite-Hauptdatenbank des Pi-Backends

`backend.store.open_store(path)` öffnet die lokale Datenbank im WAL-Modus. Beim
ersten Öffnen legt die Funktion Schema 1 an. Jede Migration und die zugehörige
Versionsnummer (`PRAGMA user_version`) werden zusammen gespeichert. Eine höhere
als die unterstützte Version führt zum Abbruch.

Ein Backend-Lauf öffnet seine Verbindung in einem privaten Datenverzeichnis.
Der Aufrufer fasst zusammengehörige Änderungen mit `with db:` zusammen und
schließt die Verbindung nach dem Lauf. Ein synthetisches Beispiel:

```python
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal

from portfolio_dashboard.backend import store

with closing(store.open_store(path)) as db, db:
    stand = store.Dataset("DEMO", "income", date(2026, 12, 17),
                          datetime(2026, 12, 18, tzinfo=UTC), Decimal("0.30"))
    store.upsert_dataset(db, stand)
    assert store.get_dataset(db, "DEMO", "income", Decimal) == stand
```

- `runs` enthält den Status je Lauf, `companies` die Stammdaten je Schlüssel
  und `prices` die Kursbalken je Schlüssel und Handelstag. Dezimalkurse stehen
  als Text, fehlende Kurse als SQL-`NULL` in der Datenbank.
- `upsert_dataset` schreibt den jüngsten guten Stand und den erfolgreichen
  Versuch. `record_fetch_failure` schreibt nur einen Versuch mit Fehlergrund.
  Ein Abrufversuch ist durch Schlüssel, Datensatzname und UTC-Zeitpunkt
  bestimmt. `prune_fetches` entfernt Versuche, die älter als 90 Tage sind;
  die Aufbewahrungsfrist ist als Parameter einstellbar.
- `results` hält je Bereich, Schlüssel und Name das aktuelle Ergebnis,
  `live_quotes` den letzten Kurs je Schlüssel und `alerts` eine Markierung je
  Warnungsart und Tag. Ein erneuter Snapshot für denselben Tag und dieselbe
  Art ersetzt genau diesen Tagesstand. Alle anderen Tagesstände bleiben erhalten.
- `request_queue` hält Auftrags-ID, Art, Zeitpunkte und die gemeinsame Lauf-ID
  zusammengefasster Aktualisierungsaufträge. Damit kann `poll` eine ausstehende
  Statusmeldung nachholen und die gestarteten Vollaktualisierungen des Tages
  zählen. Die Zuordnungen laufen nach sieben Tagen ab.

Die Payload-Spalten enthalten JSON mit sortierten Objektschlüsseln. Beim Lesen
gibt der Aufrufer den erwarteten Python-Typ an. Der Codec rekonstruiert
`Decimal` aus der gespeicherten Zeichenfolge und Zeitstempel aus ISO-Text mit
UTC-Offset. Bei einer Union von Dataclasses wählt der Klassenname in `$type`
eine der im Typhinweis deklarierten Klassen aus.
