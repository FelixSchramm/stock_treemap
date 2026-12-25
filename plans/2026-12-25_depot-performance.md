# Depot › Rendite: Gesamtergebnis und ETF-Vergleich

Status: am 25.12.2026 freigegeben, nur Web-App (Epic #357). Vertrag für die Umsetzung ist
[`docs/specs/depot-performance.md`](../docs/specs/depot-performance.md). Alle Beispiele sind synthetisch.

## Ziel

Die Depot-Ansicht zeigt, was das Depot über alle Käufe, Verkäufe und Verluste hinweg gebracht hat
und was dasselbe Geld an denselben Tagen in einem ETF geworden wäre. „Seit Kauf“ zählt bisher nur
die Positionen, die noch im Depot liegen.

## Ort

| Stelle | Inhalt |
|---|---|
| Web-App, Tab „Depot“ | Unterbereiche **Bestand** (`#/depot`, unverändert) und **Rendite** (`#/depot/rendite`, neu), Aufbau wie bei den Analyse-Tabs |
| Bestand, unter den Kennzahlen | Eine Zeile „Gesamtergebnis seit dem ersten Kauf“ mit Link auf Rendite |
| Handbuch, Kapitel 3 | Neuer Abschnitt 3.3 „Gesamtergebnis und ETF-Vergleich“, verlinkt von der Seite |

Kein eigener Tab: Die Tableiste ist auf dem Handy mit acht Bereichen in zwei Reihen voll.

## Seite „Rendite“

1. **Kennzahlen:** Gewinn nach allen Käufen und Verkäufen mit Rendite pro Jahr; realisiert (Gewinne
   und Verluste getrennt); offen; Vorsprung vor MSCI World und Nasdaq 100.
2. **Vergleich:** Tabelle mit Wert, Gewinn und Rendite pro Jahr für Depot und beide ETFs, dazu die
   Nettokäufe.
3. **Diagramm „Wert der Anlagen in Euro“:** Depot, MSCI World, Nasdaq 100, Nettokäufe gestrichelt;
   Rauten an den drei Tagen mit den größten Nettokäufen oder -verkäufen.
4. **Diagramm „Gewinn oder Verlust nach Abzug der Nettokäufe“:** Depot und beide ETFs, Nulllinie.
5. **Jahr für Jahr:** Nettokäufe, Gewinn von Depot und ETFs, davon realisiert.
6. **Hinweise:** Stichtag, geschätzte Kursstrecken, vor Steuern, Depot ohne Dividenden.

Ein Ausschnitt (Gesamt, 3 Jahre, 1 Jahr) ändert nur die Zeitachse beider Diagramme, nicht die
Rechnung. Farben: die ersten drei Kategoriefarben aus `ci.json`, Nettokäufe `secondary`.

## Rechenregeln

- **Nettokäufe:** Käufe und Sparpläne inkl. Gebühr minus Verkaufserlöse (`betrag_eur`). Ein Umtausch
  (Ausbuchung mit verknüpfter Einbuchung) ist kein Zahlungsstrom. Steuern bleiben außen vor.
- **Depotwert eines Tages:** Stückzahl laut Journal × Tagesschluss in EUR. Der letzte Punkt ist der
  Depotwert desselben Tageslaufs, damit Bestand und Rendite übereinstimmen.
- **Splits:** Journal-Stückzahlen sind historisch, Yahoo-Schlusskurse splitbereinigt. Der Kurs eines
  Tages wird deshalb mit allen späteren Splitfaktoren multipliziert, auch wenn der Split nach dem
  Verkauf liegt. Kurse und Splits stammen immer aus demselben Abruf. Ein Split während der Haltedauer
  braucht die in ADR 0012 offene Regel; bis dahin ist das Ergebnis „n. v.“ mit diesem Grund.
- **ETF-Vergleich:** Jeder Nettokauf kauft am selben Tag ETF-Anteile zum Tagesschluss, jeder
  Nettoverkauf verkauft sie (Bruchstücke erlaubt, ohne Handelstag der letzte Schluss davor).
  MSCI World `EUNL.DE`, Nasdaq 100 `SXRV.DE`, beide thesaurierend in EUR. Würde der ETF-Bestand
  negativ, ist der Vergleich „n. v.“ mit Grund.
- **Gewinn:** Wert minus kumulierte Nettokäufe. Er entspricht realisiert (FIFO) plus offen; ein Test
  prüft diese Gleichheit.
- **Rendite pro Jahr:** interner Zinsfuß der Zahlungsströme mit dem heutigen Wert (XIRR, 365 Tage).
  „n. v.“ bei weniger als einem Jahr Historie oder ohne eindeutige Lösung.
- **Kurse für alle je gehandelten Werte:** zuerst das geprüfte EUR-Listing, sonst das geprüfte
  US-Listing × EUR/USD. Ohne Kursreihe wird linear zwischen den eigenen Handelskursen und dem Kurs
  aus `Kurse_manuell` geschätzt; die Seite nennt Anzahl und größten Anteil am Depotwert. Endwert,
  Gewinn und Rendite pro Jahr hängen nicht von der Schätzung ab, die Tabelle „Jahr für Jahr“ über
  die Werte zum Jahresende schon.
- **Unvollständiges Journal:** Bei abgelehnten oder widersprüchlichen Buchungen zeigt die Seite „n. v.“
  mit Grund statt einer falschen Summe. Fehlt der Wert einer aktiven Position, sind die Kennzahlen
  „n. v.“, die Kurve bleibt bis zum letzten vollständigen Tag.

Beispiel: Kauf für 1.000 €, Verkauf der Hälfte für 700 €, Rest heute 650 € wert. Nettokäufe 300 €,
Gewinn 350 €, davon realisiert 200 € und offen 150 €.

## Datenfluss

`Transaktionen` → neuer Schritt `depot-performance` im Tageslauf (23:15) → SQLite
`Result("depot", "", "performance")` → Core-Datei des Snapshots → `GET /api/depot/performance` →
Ansicht. Die App rechnet nichts nach.

- Verkaufte Werte werden einmal geladen (erster Kauf bis letzter Verkauf), aktive Werte und ETFs
  jede Nacht vollständig. Scheitert ein Abruf, gilt die gespeicherte Reihe weiter und der Lauf meldet
  „unvollständig“.
- Das Ergebnis ist ein zusätzlicher Eintrag; `snapshot_schema` bleibt 2. Fehlt er, zeigt die Seite
  „noch nicht berechnet, nächster Tageslauf“.

## Arbeitspakete

| Nr. | Inhalt | Dateien | Fertig, wenn |
|---|---|---|---|
| 1 | ADR 0017 (erweitert 0001 und 0007) und Rechenkern | `performance.py` neu; `ledger.py` um Verkäufe mit Datum, Erlös, Einstand | Tests decken Beispiel oben, Teilverkauf, Umtausch, Totalverlust, negativen ETF-Bestand, XIRR und „realisiert + offen = Gewinn“ ab |
| 2 | Kursreihen aller gehandelten Werte | `backend/performance_prices.py` neu; Journal aus `sheets_adapter.py`/`local_source.py` durchreichen | Split nach Verkauf, USD-Umrechnung, Schätzung und fehlgeschlagener Abruf getestet; das Depot akzeptiert weiter nur EUR-Listings |
| 3 | Tageslauf, Snapshot, Demo | `backend/daily.py`, `export.py`, `snapshot_source.py` | Demo-Snapshot enthält das Ergebnis; ein Snapshot ohne Eintrag lädt fehlerfrei |
| 4 | Web-Ansicht | `web/views/depot_performance.py`, `web/server.py`, `static/js/depot-performance.js`, `router.js`, `shell.js`, `depot.js` | Route, Link und beide Diagramme bei 390 und 1280 px, hell und dunkel; Analyse-Tabs unverändert |
| 5 | Doku und Abnahme | `docs/DEPOT_PERFORMANCE.md`, Handbuch 3.3, `docs/WEB_APP.md`, `scripts/web_screenshots.py` | Ruff und Pytest grün; der Besitzer vergleicht die echten Werte lokal mit seinem Depotbericht |

Reihenfolge 1 bis 5, jedes Paket baut auf dem vorigen auf. In Paket 4 bekommt der Tab „Depot“ in
`router.js` wie „Märkte“ `open: true` und liest den zweiten Teil der Route selbst. `subs` bleibt den
Analyse-Tabs vorbehalten, weil `shell.js` und `refresh.js` daran hängen.

## Nicht enthalten

- Steuern, Dividenden, Kontostand und Einzahlungen. Dividenden bräuchten eine neue Buchungsart im
  Journal.
- Zeitgewichtete Rendite: Bei sehr kleinem Anfangskapital hängt sie stark von einzelnen Tagen ab.
- Liste der verkauften Werte, Stresstest, Klumpenrisiko: eigene Themen.

## Entscheidungen

- 25.12.2026: Umsetzung nur in der Web-App, Streamlit bleibt unverändert.
- Reihenfolge laut Vorschlag: nach der Marktstimmung (#129); es läuft immer nur ein Relay-Lauf.
