# Buchungsplanung (#511)

`src/portfolio_dashboard/booking_plan.py` plant einen abgeschlossenen `Kauf`,
`Sparplan` oder `Verkauf` (inklusive Knock-out als `Verkauf` zum Restwert) als
reine, geprüfte Menge von Sheet-Änderungen – ohne I/O, Netzwerk oder
Schreibzugriff.

## Regeln

- **Zugelassene Buchungsarten:** nur `Kauf`, `Sparplan` und `Verkauf`. Andere
  Arten, Zukunftsdaten (`datum > today`) und unbekannte ISINs erzeugen Fehler
  mit deutscher Begründung.
- **Betrag, Gebühr und Steuer:**
  - `Kauf` / `Sparplan`: `betrag_eur = stueck × kurs_eur + gebuehr_eur`.
    Standardgebühr ist `1 EUR` beim `Kauf` und `0 EUR` beim `Sparplan`;
    `steuern_eur` bleibt leer.
  - `Verkauf`: `gebuehr_eur` bleibt im Journal leer; `betrag_eur` ist der Erlös
    nach Gebühren (mit übergebener `fee_eur` gegen `stueck × kurs_eur - fee_eur`
    geprüft); `steuern_eur` wird laut Beleg übernommen oder als `0` gesetzt.
  - Abweichungen größer als `0,02 EUR` erzeugen einen Fehler mit Rechenweg.
- **`txn_id`:** fortlaufend (`T00001`, `T00002`, …) über dem höchsten vorhandenen
  Wert inklusive `reserved_txn_ids`; Lücken werden nie wiederverwendet.
- **Dubletten:** gleiche Kombination aus Datum, ISIN, Art und Stückzahl erzeugt
  die Warnung „möglicherweise doppelt“ mit der vorhandenen `txn_id`. Eine bereits
  vergebene `broker_ref` ist ein Fehler.
- **Bestand und FIFO:** Prüfung gegen den Bestand am Buchungstag (auch wenn ein
  späterer Kauf den Fehlbestand decken würde). Der FIFO-Einstand für `Verkäufe`
  stammt vom Beleg (`beleg`) oder wird über `ledger.py` bestimmt (`berechnet`)
  und entsprechend markiert.
- **`Investiert`:** Kauf addiert `betrag_eur`; Teilverkauf zieht den
  FIFO-Einstand ab; Komplettverkauf lässt den Wert unverändert; ein neuer Kauf
  nach Komplettverkauf startet wieder mit seinem `betrag_eur`. Gibt es für
  dieselbe ISIN bereits spätere Buchungen, ändert sich der Wert um die
  Kostendifferenz des heutigen Bestands.
- **Nebenblätter:** Für `Käufe` und `Verkäufe` rät der Planer keine
  Spaltenköpfe. Nur wenn der Aufrufer ein explizites `SideTabTarget` übergibt,
  wird die passende `RowChange`-Eintragung erzeugt. `journal_layout.py` leitet es
  aus der [privaten Layoutdatei](JOURNAL_WRITER.md#private-layoutdatei-659) ab,
  einschließlich der kopierten Formeln.
- **Gegenprüfung:** Die geplante Journalzeile wird zusammen mit den bestehenden
  Buchungen über `sheet_tables.parse_tables` und `ledger.build_ledger` geprüft.

Prüfung (offline, synthetisch):
`uv run --locked pytest -q --disable-warnings tests/test_booking_plan.py`.
