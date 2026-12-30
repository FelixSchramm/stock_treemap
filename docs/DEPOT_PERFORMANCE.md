# Rendite und Risiko

Die Web-App zeigt unter **Depot** neben **Bestand** die Bereiche **Rendite** (`#/depot/rendite`) und
**Risiko** (`#/depot/risiko`), in der Watchlist einen Filter mit Korrelationen. Alles entsteht ohne
manuelle Pflege aus Journal, Sheet und gespeicherten Kursen im nächtlichen Lauf; ein `full`-Auftrag
ergänzt fehlende Kursreihen und erneuert Rendite, Risiko und Watchlist-Korrelationen. Die Web-App liest
nur ([Pi-Backend](PI_BACKEND.md)). Entscheidung und Feinheiten stehen in
[ADR 0017](adr/0017-rendite-und-risiko.md), die Erklärung für die Oberfläche in den Abschnitten 3.3 und
3.4 des [Handbuchs](HANDBOOK.md). Alle Zahlen in den Beispielen sind erfunden.

## Rendite

### Rechenregeln

- **Nettokäufe:** `betrag_eur` von Kauf und Sparplan (mit Gebühren) minus `betrag_eur` von Verkauf. Eine
  Ausbuchung mit verknüpfter Einbuchung ist kein Zahlungsstrom. Eine Einbuchung ohne Bezug zählt mit ihrem
  `betrag_eur` als Kauf, eine Ausbuchung ohne Bezug ist ein Abgang ohne Erlös.
- **Gewinn:** Wert minus Nettokäufe. **Realisiert** ist das FIFO-Ergebnis abgegebener Stücke, **offen** der
  Wert minus FIFO-Einstand der gehaltenen; zusammen ergeben sie den Gewinn.
- **Wert eines Tages:** Stückzahl nach den Buchungen des Tages mal Schlusskurs in EUR. Der letzte Punkt ist
  der Depotwert des gespeicherten Depot-Laufs.
- **Geldgewichtete Rendite pro Jahr:** XIRR über alle Zahlungsströme und den aktuellen Wert, Jahr mit
  365 Tagen. Unter einem Jahr Historie oder ohne eindeutige Lösung „n. v.“.
- **Zeitgewichtete Rendite:** Produkt der Tagesfaktoren (Wert + Verkäufe + Dividenden) / (Vortageswert +
  Käufe); ein Tag ohne Kapital zählt als 1. Sie enthält geschätzte Dividenden, weil die ETFs ihre mit
  einrechnen.
- **Steuern und Dividenden:** gebuchte `steuern_eur` der Verkäufe; Dividenden geschätzt als vor dem Ex-Tag
  gehaltene Stücke mal Bruttodividende je Stück in EUR. Beide sind getrennte Varianten der Hauptzahlen.
- **ETF-Vergleich:** Jeder Nettokauf eines Tages kauft Anteile zum Schlusskurs, ein Nettoverkauf verkauft
  welche: MSCI World `EUNL.DE`, FTSE All-World `VWCE.DE`, S&P 500 `SXR8.DE`, Nasdaq 100 `SXRV.DE`, DAX
  `EXS1.DE`. Der Vorsprung in Euro steht nie allein, die zeitgewichtete Rendite steht daneben.

### Kursquellen

Je gehandeltem Instrument gilt die erste verfügbare Quelle. Kurse kommen von Yahoo über `yfinance`.

1. Vom Besitzer geprüftes EUR-Listing (`geprueft` in `Instrumente`).
2. Geprüftes US-Listing, geteilt durch den EUR/USD-Kurs des Tages. Auch als
   Depotkurs zählen geprüfte US-Listings in USD (`local_source.DEPOT_VENUES`):
   Dort werden sie über `USDEUR=X` in EUR umgerechnet, Kursperioden bleiben in
   der Handelswährung (USD), und ohne passenden Wechselkurs bleibt der
   EUR-Sheet-Wert („Wechselkurs fehlt“) erhalten.
3. Ohne geprüftes Listing: lineare **Schätzung** zwischen den eigenen Handelskursen und dem letzten Kurs aus
   `Kurse_manuell`. Die Seite nennt geschätzte Werte und ihren höchsten Anteil am Depotwert.

Kurse, Dividenden und Splits einer Reihe stammen aus demselben Abruf. Eine Reihe darf höchstens sieben Tage
vor dem Stichtag oder dem Verkauf enden, sonst gilt der Abruf als gescheitert und die gespeicherte Reihe
bleibt. Ein geprüftes Listing ohne Reihe wird nicht geschätzt, sondern ist „n. v.“ mit Grund.

### Grenzen

- Abgelehnte oder widersprüchliche Journalzeilen und ein Split während der Haltedauer (Regel aus
  ADR 0012 noch offen) machen alle Ergebnisse „n. v.“, nie eine Teilsumme.
- Eine offene Position ohne Wert macht die Kennzahlen „n. v.“; die Kurven enden am letzten vollständigen Tag.
- Kein Kontostand, keine Einzahlungen, Zinsen, Quellensteuer oder angenommene Steuer auf offene Gewinne.
- Ein geprüftes Listing, das Yahoo nicht mehr führt, bleibt „n. v.“ und hält jeden Lauf auf `partial`, bis
  `geprueft` entfernt wird; dann wird geschätzt.
- Live-Kurse ändern das Ergebnis nicht; untertags kann es vom Bestand abweichen.

### Beispiel

Synthetisch: Die „Beispiel AG“ zahlt am 01.07.2024 eine Dividende von 2 € je Stück, Stichtag ist der
02.01.2026.

| Datum | Buchung | Kurs Beispiel AG | Kurs MSCI World |
| --- | --- | --- | --- |
| 02.01.2024 | Kauf 10 Stück für 1.000 € | 100 € | 100 € |
| 01.07.2024 | Dividende 2 € je Stück | 100 € | 100 € |
| 02.01.2025 | Verkauf 5 Stück für 700 €, Steuern 50 € | 140 € | 140 € |
| 02.01.2026 | Stichtag, 5 Stück im Bestand | 130 € | 120 € |

Nettokäufe sind 1.000 − 700 = 300 €, der Wert 5 · 130 = 650 €. Der ETF kauft 10 Anteile, verkauft 700 / 140 =
5 und hält 5 · 120 = 600 €. Zeitgewichtet ergibt sich 1,02 · 1,40 · 650/700 = 1,326.

| Kennzahl | Anzeige |
| --- | --- |
| Gesamtergebnis seit dem ersten Kauf | +350,00 EUR |
| Vorsprung zum MSCI World | +50,00 EUR |
| Geldgewichtete Rendite pro Jahr | +22,84 % |
| Zeitgewichtet, Depot | +32,60 % |
| Zeitgewichtet, MSCI World | +20,00 % |
| Realisiert | +200,00 EUR |
| Offen | +150,00 EUR |

| Anlage | Endwert | Gewinn | Geldgewichtet pro Jahr | Zeitgewichtet gesamt | Zeitgewichtet pro Jahr |
| --- | --- | --- | --- | --- | --- |
| MSCI World | 600,00 EUR | +300,00 EUR | +19,96 % | +20,00 % | +9,53 % |

| Variante | Gewinn | Geldgewichtet pro Jahr |
| --- | --- | --- |
| Vor Steuern, ohne Dividenden | +350,00 EUR | +22,84 % |
| Nach gebuchten Steuern | +300,00 EUR | +19,39 % |
| Mit geschätzten Dividenden | +370,00 EUR | +24,41 % |

| Summe | Betrag |
| --- | --- |
| Gebuchte Steuern | 50,00 EUR |
| Geschätzte Dividenden | 20,00 EUR |

## Risiko

### Rechenregeln

- **Kursrisiko eines Hebelprodukts:** Stück · Kaufkurs · Hebel beim Kauf · (Basiswert jetzt / Basiswert beim
  Kauf, beides in EUR), bei Short negativ. Eingaben aus dem optionalen Blatt `Derivate`; `fx_kauf` und
  `fx_jetzt` sind Euro je Einheit der Fremdwährung. Eine lineare Näherung, nie ein Preis des Produkts.
- **Klumpen:** je Basiswert (Aktien plus Kursrisiko) und je Kategorie, in Prozent des Depotwerts.
- **Rückschläge,** je einzeln: die zwei größten Basiswerte −20 %; die Kategorie mit dem größten Verlust bei
  −25 %; die schwankungsstärkste Position −50 %; der Basiswert mit dem größten Kursrisiko aus
  Hebelprodukten −20 %; alle Hebelprodukte wertlos. Ein Long-Produkt verliert höchstens seinen Wert.
- **Schwankung:** Stichproben-Standardabweichung der wöchentlichen EUR-Renditen der letzten 52 Wochen mal
  √52, heutige Gewichte, mindestens 26 Wochen, die alle verwendeten Reihen haben. Eine Woche ist ab Samstag
  abgeschlossen.
- **Risikobeitrag:** Anteil eines Basiswerts an der Varianz der Depotrendite, zusammen 100 %.
- **Haltedauer** nach FIFO, über 24 Monate markiert. **Berichtstermine:** nächster gespeicherter Termin jeder
  gehaltenen Aktie.
- **Watchlist:** Filter „Unter Druck, nicht im Depot“ (mindestens 20 % unter dem 52-Wochen-Hoch, Momentum
  12–1 unter 0 %, nicht im Depot, beide Werte vorhanden) und Korrelation mit dem Depot über 49 und
  25 Wochen ([Watchlist](WATCHLIST_VIEW.md), ADR 0017).

### Grenzen

- Haben mehr als 10 % der Positionssumme keine Kursreihe, sind Schwankung und Beiträge „n. v.“. Geschätzte
  Reihen und Basiswerte, die selbst nie gehandelt wurden, haben keine.
- Ohne das Blatt `Derivate` sind die Zahlen der Hebelprodukte „n. v.“, der Rest läuft weiter.
- Ein Hebelprodukt ohne Hebeldaten (Blatt oder Zeile fehlt oder ist ungültig) zählt in Klumpen, Rückschlägen
  und Schwankung mit seinem Wert wie eine Long-Position, auch wenn es ein Short-Produkt ist.
- Ein fehlerhaftes Journal oder ein Split während der Haltedauer einer offenen Position macht alles „n. v.“.
- „Im Depot“ heißt für den Watchlist-Filter: gleiches Yahoo-Symbol in `Instrumente`.
- Die Werte sind keine Anlageberatung; die Rückschläge überschneiden sich und dürfen nicht addiert werden.

### Beispiel

Synthetisch, Stichtag 02.01.2026, Depotwert 2.000 €. Die Wochenrenditen wechseln 52 Wochen lang das
Vorzeichen; alle Werte bewegen sich gleichgerichtet.

| Position | Wert | Kategorie | Wochenrendite | Kauf |
| --- | --- | --- | --- | --- |
| Beispiel AG, 10 Stück | 1.000 € | Technik | ±2 % | 10.01.2023 |
| Muster SE, 5 Stück | 600 € | Industrie | ±1 % | 03.03.2025 |
| Welt-ETF, 2 Stück | 200 € | Welt | ±1 % | 02.06.2025 |
| Hebelprodukt H, 50 Stück | 200 € | Technik | wie Beispiel AG | 01.10.2025 |

Hebeldaten: long, Hebel 4, Kaufkurs 3 €, Basiswert Beispiel AG beim Kauf 100 €, jetzt 110 €. Der MSCI World
bewegt sich um ±1 %. Das Kursrisiko ist 50 · 3 · 4 · 110/100 = 660 €, der Klumpen Beispiel AG also
1.000 + 660 = 1.660 €. Die Depotrendite je Woche ist ±2,06 %, ihre Standardabweichung 2,06 % · √(52/51), pro
Jahr mal √52.

| Kennzahl | Anzeige |
| --- | --- |
| Drei größte Basiswerte | 123,00 % |
| Schwankung pro Jahr, Depot | 15,00 % |
| Schwankung pro Jahr, MSCI World | 7,28 % |
| Schwankung ohne Hebelprodukte | 10,19 % |
| Schwächste Woche | -2,06 % |
| Kursrisiko der Hebelprodukte | 660,00 EUR |

| Basiswert | Anteil | Betrag |
| --- | --- | --- |
| Beispiel AG | 83,00 % | 1.660,00 EUR |
| Muster SE | 30,00 % | 600,00 EUR |
| Welt-ETF | 10,00 % | 200,00 EUR |

| Kategorie | Anteil | Betrag |
| --- | --- | --- |
| Technik | 83,00 % | 1.660,00 EUR |
| Industrie | 30,00 % | 600,00 EUR |
| Welt | 10,00 % | 200,00 EUR |

| Produkt | Basiswert | Wert | Kursrisiko | Bei +1 % im Basiswert |
| --- | --- | --- | --- | --- |
| Hebelprodukt H | Beispiel AG | 200,00 EUR | 660,00 EUR | +6,60 EUR |

| Rückschlag | In Euro | In Prozent |
| --- | --- | --- |
| Die zwei größten Basiswerte fallen um 20 %. | -452,00 EUR | -22,60 % |
| Die Kategorie mit dem größten Verlust fällt um 25 %. | -415,00 EUR | -20,75 % |
| Die schwankungsstärkste Position verliert die Hälfte ihres Werts. | -100,00 EUR | -5,00 % |
| Der Basiswert mit dem größten Kursrisiko aus Hebelprodukten fällt um 20 %. | -332,00 EUR | -16,60 % |
| Alle Hebelprodukte verlieren ihren ganzen Wert. | -200,00 EUR | -10,00 % |

| Basiswert | Risikobeitrag |
| --- | --- |
| Beispiel AG | 80,58 % |
| Muster SE | 14,56 % |
| Welt-ETF | 4,85 % |

| Kauf | Alter | Marke |
| --- | --- | --- |
| Beispiel AG | 1.088 Tage | über 24 Monate |
| Muster SE | 305 Tage | – |
| Welt-ETF | 214 Tage | – |
| Hebelprodukt H | 93 Tage | – |

## Checkliste für den Abgleich mit dem eigenen Report

Der Abgleich läuft nur beim Besitzer, lokal mit den echten Daten. Die Werte verlassen den Rechner nicht.

**Vorbereitung.** Einen nächtlichen Lauf abwarten oder `uv run --locked python -m portfolio_dashboard.backend daily`
ausführen ([Pi-Backend](PI_BACKEND.md)), die Web-App öffnen und den „Stand“ auf der Seite mit dem
Stichtag des Reports vergleichen.

**Erwartete Gründe für Abweichungen.**

- **Schlusskurs:** Die Seite rechnet mit dem Schlusskurs ihres Laufs, ein Report oft mit einem anderen Kurs
  oder Handelsplatz.
- **Stichtag:** Der Report ist zu einer anderen Zeit erstellt als der „Stand“ der Seite.
- **Geschätzte Kursreihe:** Werte ohne geprüftes Listing werden linear geschätzt (in den Hinweisen genannt).
  Das ändert Kurven, zeitgewichtete Rendite und Schwankung.
- **Zeitgewichtete Rendite an Tagen mit wenig Kapital:** Solche Tage wiegen so viel wie alle anderen und
  können die Zahl stark bewegen.
- **Weitere:** Dividenden sind geschätzt, Steuern nur die gebuchten, Hebelprodukte nur linear genähert.

**Rendite** (`#/depot/rendite`)

- [ ] „Gesamtergebnis seit dem ersten Kauf“ (auch die Zeile unter den Kennzahlen im Bestand)
- [ ] „Vorsprung zum MSCI World“
- [ ] „Geldgewichtete Rendite pro Jahr“
- [ ] „Zeitgewichtet, Depot“
- [ ] „Zeitgewichtet, MSCI World“
- [ ] „Realisiert“
- [ ] „Offen“
- [ ] „Gebuchte Steuern“
- [ ] „Geschätzte Dividenden“
- [ ] Vergleich mit den fünf ETFs: Endwert, Gewinn und Renditen
- [ ] Jahr für Jahr: Nettokäufe, Gewinn, realisiert, Steuern, Renditen
- [ ] Verkäufe: Zahl und Summen der Gewinne und Verluste, die Ranglisten
- [ ] Diagramme: Verlauf von Wert, Gewinn und Nettokäufen passt zu den Käufen; „100 Euro seit dem ersten
      Kauf“

**Risiko** (`#/depot/risiko`)

- [ ] „Drei größte Basiswerte“
- [ ] „Schwankung pro Jahr, Depot“
- [ ] „Schwankung pro Jahr, MSCI World“
- [ ] „Schwankung ohne Hebelprodukte“
- [ ] „Schwächste Woche“
- [ ] „Kursrisiko der Hebelprodukte“
- [ ] Klumpen je Basiswert und Kategorie
- [ ] Hebelprodukte: Wert, Kursrisiko, Wirkung von 1 %; Hinweise zum Blatt `Derivate`
- [ ] Rückschläge und Risikobeiträge
- [ ] Haltedauer je Kauf und Termine der nächsten Quartalszahlen
- [ ] Watchlist: Filtertreffer entsprechen der Regel, gehaltene Werte fehlen; „Korrelation Depot 49 W“ und
      „Korrelation Depot 25 W“

**Ergebnis melden.** Im Issue steht nur „bestanden“ oder eine Beschreibung ohne echte Daten: welche Kennzahl,
ob sie höher oder niedriger ist als erwartet, ob der Unterschied nach Rundung oder deutlich aussieht, und
welche Art von Buchung oder Wert beteiligt sein könnte (z. B. „Split“, „US-Listing“, „geschätzte Reihe“),
am besten mit einem erfundenen Beispiel, das den Fehler nachstellt. Keine Beträge, Stückzahlen, Namen,
ISINs, Screenshots, Sheet-Links oder Konto-Angaben.
