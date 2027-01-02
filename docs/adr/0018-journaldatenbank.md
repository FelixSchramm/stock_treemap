# ADR 0018: Depot-Journal in einer eigenen SQLite-Datenbank

- **Datum:** 2027-01-01
- **Status:** Angenommen; Umsetzung Epic #477
- **Herkunft:** [Epic-Spezifikation](../specs/d1-journal.md)
- **Ergänzt:** [0012](0012-sheet-datenmodell.md) (Transaktionsjournal im Sheet)

## Kontext

Das Journal liegt bisher nur im Sheet. Eine kleine Datenbank soll es vollständig halten und das Sheet später ersetzen können. Dieses Epic baut die Datenbank, einen wiederholbaren Import, einen exakten Vergleich und eine verschlüsselte Sicherung. Das Dashboard verwendet sie noch nicht.

## Entscheidung

- **Technik:** lokale SQLite-Datei über die Standardbibliothek. Das SQL bleibt in dem Umfang, den Cloudflare D1 annimmt.
- **Ort:** `JOURNAL_DB_FILE` schaltet die Datenbank ein; ohne die Variable verhält sich die App wie bisher. Die Datei ist privat (0600, Verzeichnis 0700) und liegt außerhalb von Repository, Web-Dateien und Snapshot-Ordnern ([Regeln](../JOURNAL_DB.md)). Die lebende Datei wird nicht verschlüsselt.
- **Schema:** nummerierte SQL-Dateien, Stand in `PRAGMA user_version`, je Migration eine Transaktion, nur vorwärts. Eine neuere Datei wird abgelehnt.
- **Werte:** Dezimalzahlen als kanonischer Text und in Python als `Decimal`, nie als Float; Datumswerte als ISO-Text.
- **Konten:** `konto_id` gehört von Anfang an zu jeder Tabelle mit Besitzerbezug; es gibt nur das Konto `1`.
- **Journal:** alle Buchungen und die Instrumente, auf die sie verweisen. Eine Buchung hat `konto_id` und `txn_id` (`T00011`). Korrektur und Entfernung ergänzen eine neue Fassung unter derselben Nummer und überschreiben nie. Gültig ist die höchste Fassung, außer sie ist eine Entfernung.
- **Rechnen:** FIFO nur in `ledger.py`; am selben Tag zählt die Reihenfolge der `txn_id`.
- **Auswertung:** nur lesende Stern-Sichten (Views) auf dem Journal, keine gespeicherten Stern-Tabellen.
- **Quelle:** Das Sheet bleibt die Quelle und wird nur gelesen; kein Schreiben, kein neuer Scope.
- **Sicherung:** verschlüsselt, bevor sie den Rechner verlässt; die Wiederherstellung wird per Befehl und Test geprobt.
- **Datenschutz:** Code, Tests und PRs enthalten nur synthetische Daten. Meldungen tragen Codes und Zeilennummern, keine Werte oder Pfade.
- **Sprache:** Tabellennamen, Meldungen an den Besitzer und Anleitungen deutsch, Code englisch.

## Nicht enthalten

Lesen oder Buchen im Dashboard, Nachtlauf und MCP über die Datenbank (#478); Wechsel der Quelle, Cloudflare-Konto, entfernte D1-Datenbank, Depots anderer Nutzer; Data Vault, gespeicherte Stern-Tabellen, Splits, Dividenden.

## Alternativen

- Nur das Sheet behalten: Die Historie einer korrigierten Buchung gehört dann nicht zum Journal.
- Sofort Cloudflare D1: braucht Konto, Netzwerk und Zugangsdaten, bevor Import und Vergleich belegt sind.
- Migrationswerkzeug wie Alembic: eine zusätzliche Abhängigkeit für wenige SQL-Dateien.

## Konsequenzen und Prüfung

Eine aktualisierte Datei läuft nicht mit älterem Code; der Rückweg ist eine vorher gezogene Kopie. `tests/test_journal_db.py` prüft Ort, Rechte, Migrationen und das SQL mit synthetischen Dateien unterhalb von `tmp_path`.
