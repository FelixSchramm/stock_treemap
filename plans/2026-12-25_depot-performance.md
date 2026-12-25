# Depot › Rendite und Risiko

Status: am 25.12.2026 freigegeben, nur Web-App (Epic #357), am selben Tag um alle automatisch
berechenbaren Teile des Depotberichts erweitert. Rechenregeln und Vertrag für die Umsetzung:
[`docs/specs/depot-performance.md`](../docs/specs/depot-performance.md). Alle Beispiele sind synthetisch.

## Ziel

Die Depot-Ansicht zeigt, was das Depot über alle Käufe, Verkäufe und Verluste hinweg gebracht hat, was
dasselbe Geld an denselben Tagen in ETFs geworden wäre und wo das Risiko liegt. „Seit Kauf“ zählt
bisher nur die Positionen, die noch im Depot liegen.

## Ort

| Stelle | Inhalt |
|---|---|
| Web-App, Tab „Depot“ | Unterbereiche **Bestand** (`#/depot`, unverändert), **Rendite** (`#/depot/rendite`) und **Risiko** (`#/depot/risiko`) |
| Bestand, unter den Kennzahlen | Eine Zeile „Gesamtergebnis seit dem ersten Kauf“ mit Link auf Rendite |
| Web-App, Tab „Watchlist“ | Filter „Unter Druck, nicht im Depot“ und Korrelation mit dem Depot |
| Handbuch, Kapitel 3 | Neue Abschnitte 3.3 „Gesamtergebnis und ETF-Vergleich“ und 3.4 „Depotrisiko“ |

Kein eigener Tab: Die Tableiste ist auf dem Handy mit acht Bereichen in zwei Reihen voll.

## Seite „Rendite“

1. **Kennzahlen:** Gewinn nach allen Käufen und Verkäufen; geldgewichtete Rendite pro Jahr;
   zeitgewichtete Rendite neben der des MSCI World; realisiert und offen.
2. **Vergleich mit fünf ETFs:** Endwert, Gewinn, geldgewichtet pro Jahr, zeitgewichtet gesamt und pro Jahr.
3. **Diagramm „Wert der Anlagen in Euro“:** Depot, MSCI World, ein wählbarer zweiter ETF (Vorgabe
   Nasdaq 100), Nettokäufe gestrichelt; Rauten an den drei größten Handelstagen.
4. **Diagramm „Gewinn oder Verlust nach Abzug der Nettokäufe“** mit denselben Reihen.
5. **Diagramm „100 Euro seit dem ersten Kauf“:** zeitgewichtet, mit geschätzten Dividenden.
6. **Rechenvarianten:** vor Steuern, nach gezahlten Steuern, mit geschätzten Dividenden.
7. **Jahr für Jahr:** Nettokäufe, Gewinn, realisiert, Steuern, geld- und zeitgewichtete Rendite, dazu die
   Jahresrenditen der fünf ETFs.
8. **Verkäufe:** Zahl der Gewinne und Verluste mit Summen, die fünf besten und fünf schwächsten Werte.
9. **Hinweise:** Stichtag, geschätzte Kursstrecken, Aussagekraft der zeitgewichteten Rendite.

Ein Ausschnitt (Gesamt, 3 Jahre, 1 Jahr) ändert nur die Zeitachse der ersten beiden Diagramme. Jede
Reihe behält ihre Farbe, egal welcher ETF gewählt ist.

## Seite „Risiko“

1. **Kennzahlen:** Anteil der drei größten Basiswerte, Schwankung pro Jahr neben dem MSCI World,
   schwächste Woche, Kursrisiko der Hebelprodukte.
2. **Klumpen:** je Basiswert (Aktie plus Hebelprodukt) und je Kategorie.
3. **Hebelprodukte:** Wert, Kursrisiko, Wirkung von 1 % Kursänderung des Basiswerts.
4. **Rückschläge:** fünf Fälle nach festen Regeln, in Euro und Prozent des Depots.
5. **Risikobeitrag** je Basiswert.
6. **Haltedauer je Kauf** nach FIFO, älter als 24 Monate markiert.
7. **Nächste Quartalszahlen** der offenen Aktien.

## Arbeitspakete

| Issue | Inhalt | Fertig, wenn |
|---|---|---|
| #358 | ADR 0017 und Rechenkern: Nettokäufe, ETF-Nachbildung, XIRR, realisiert | Beispiel unten und „realisiert + offen = Gewinn“ stimmen auf den Cent |
| #359 | Rechenkern: zeitgewichtet, Steuern, Dividenden, Jahreswerte, Verkaufsbilanz | Alle Varianten an handgerechneten Beispielen geprüft |
| #360 | Kurse und Dividenden aller gehandelten Werte und der fünf ETFs | Split nach Verkauf, USD, Schätzung und Ausfall getestet |
| #361 | Tageslauf, Snapshot und Demo für Rendite | Depotwert und Rendite stimmen im selben Lauf überein |
| #362 | Web-Ansicht „Rendite“ | Alle neun Teile bei 390 und 1280 px, hell und dunkel |
| #363 | Rechenkern Risiko und Haltedauer | Hebel, Rückschläge, Schwankung und Lots an Beispielen geprüft |
| #364 | Blatt `Derivate` lesen, Tageslauf und Snapshot für Risiko | Ohne das Blatt läuft das Depot unverändert weiter |
| #365 | Web-Ansicht „Risiko“ | Alle sieben Teile bei 390 und 1280 px, hell und dunkel |
| #366 | Watchlist: Filter und Korrelation | Treffer entsprechen der Regel, Werte im Depot fehlen |
| #367 | Gesamttest, Doku, Checkliste für den Abgleich | Ruff und Pytest grün; der Besitzer vergleicht die echten Werte lokal |

Beispiel zu #358: Kauf für 1.000 €, Verkauf der Hälfte für 700 €, Rest heute 650 € wert. Nettokäufe 300 €,
Gewinn 350 €, davon realisiert 200 € und offen 150 €.

Der Tab „Depot“ bekommt in `router.js` wie „Märkte“ `open: true` und liest den zweiten Teil der Route
selbst. `subs` bleibt den Analyse-Tabs vorbehalten, weil `shell.js` und `refresh.js` daran hängen.

## Nicht enthalten

- Kaufthesen, Kauf- und Umschichtungsvorschläge, Kursszenarien aus angenommenem Gewinn und Bewertung:
  Sie brauchen ein Urteil und lassen sich nicht aus den Daten berechnen.
- Handelssperren einzelner Werte beim Broker: Sie stehen in keiner Datenquelle.
- Kontostand, Einzahlungen, Zinsen und Quellensteuer: Sie stehen nicht im Journal.

## Entscheidungen

- 25.12.2026: Umsetzung nur in der Web-App, Streamlit bleibt unverändert.
- 25.12.2026: alles aufnehmen, was sich automatisch berechnen lässt.
- Reihenfolge laut Vorschlag: nach der Marktstimmung (#129); es läuft immer nur ein Relay-Lauf.
