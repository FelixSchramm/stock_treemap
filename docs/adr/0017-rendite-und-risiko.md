# ADR 0017: Rendite und Risiko aus Journal, Sheet und gespeicherten Kursen

- **Datum:** 2026-12-25
- **Status:** Angenommen; Umsetzung Epic #357 (#358–#367)
- **Herkunft:** Besitzerentscheidungen vom 25.12.2026 (nur Web-App, alle automatisch berechenbaren Teile des Depotberichts); Rechenregeln technisch, siehe [Epic-Spezifikation](../specs/depot-performance.md).
- **Ergänzt:** [0001](0001-produktumfang.md) (historische Transaktionsrenditen waren ausgeschlossen), [0007](0007-bewertung-und-einstand.md) (realisierte Verkäufe, Dividenden und Steuern waren nicht enthalten)

## Kontext

„Seit Kauf“ zählt nur die Positionen, die noch im Depot liegen. Der Besitzer will sehen, was das Depot über alle Käufe, Verkäufe und Verluste gebracht hat, was dasselbe Geld an denselben Tagen in ETFs geworden wäre und wo das Risiko liegt. Das Journal aus [0012](0012-sheet-datenmodell.md) enthält dafür alle Buchungen.

## Entscheidung

Die Depot-Ansicht der Web-App erhält **Rendite** und **Risiko** neben **Bestand**, die Watchlist einen Filter. Alles wird ohne manuelle Pflege aus Journal, Sheet und gespeicherten Kursen im nächtlichen Lauf berechnet; die Web-App liest nur. Die bisherigen Kennzahlen aus 0007 bleiben unverändert.

### Zahlungsströme und Ergebnis

- **Nettokäufe:** `betrag_eur` von Kauf und Sparplan (inklusive Gebühren) minus `betrag_eur` von Verkauf. Eine Ausbuchung mit verknüpfter Einbuchung ist kein Zahlungsstrom.
- **Gewinn:** Wert minus Nettokäufe. **Realisiert** ist das FIFO-Ergebnis abgegebener Stücke, **offen** der Wert minus FIFO-Einstand der gehaltenen Stücke.
- **Wert eines Tages:** Stückzahl nach den Buchungen des Tages × Schlusskurs in EUR. Der letzte Punkt ist der Depotwert des gespeicherten Depot-Bundles, damit alle Depot-Bereiche übereinstimmen.
- **Steuern:** `steuern_eur` der Verkäufe, am Verkaufstag abgezogen. Keine angenommene Steuer auf offene Gewinne.
- **Geschätzte Dividenden:** vor dem Ex-Tag gehaltene Stücke × Bruttodividende je Stück in EUR, am Ex-Tag; immer als Schätzung gekennzeichnet.
- **Varianten:** vor Steuern ohne Dividenden (Hauptzahlen), nach gebuchten Steuern, mit geschätzten Dividenden.
- **Geldgewichtete Rendite:** XIRR über alle Zahlungsströme und den aktuellen Wert, Jahr mit 365 Tagen. „n. v.“ unter einem Jahr Historie oder ohne eindeutige Lösung. Ein einzelnes Jahr wird nicht annualisiert.
- **Zeitgewichtete Rendite:** Produkt der Tagesfaktoren (Wert + Verkäufe + Dividenden) / (Vortageswert + Käufe); ein Tag ohne Kapital zählt als 1. Der ETF-Vergleich enthält geschätzte Dividenden, weil thesaurierende ETFs ihre enthalten. Die Zahl reagiert stark auf Tage mit wenig Kapital; die Seite sagt das.

### Kurse

- **Splits:** Journalstückzahlen sind historisch, Kurse und Dividenden der Anbieter split-bereinigt. Sie werden mit allen Split-Verhältnissen nach dem jeweiligen Tag multipliziert, auch wenn das Instrument vor dem Split verkauft wurde. Kurse, Dividenden und Splits einer Reihe stammen aus demselben Abruf. Ein Split während der Haltedauer braucht die offene Regel aus 0012; bis dahin ist das Ergebnis „n. v.“ mit diesem Grund.
- **Vergleichs-ETFs:** MSCI World `EUNL.DE`, FTSE All-World `VWCE.DE`, S&P 500 `SXR8.DE`, Nasdaq 100 `SXRV.DE`, DAX `EXS1.DE`, alle thesaurierend und in EUR auf Xetra. Jeder Nettokauf eines Tages kauft Anteile zum Schlusskurs dieses Tages, ein Nettoverkauf verkauft welche. Bruchstücke sind erlaubt; ohne Handelstag zählt der letzte frühere Schlusskurs. Negative Anteile: „n. v.“ mit Grund.
- **Quelle je gehandeltem Instrument:** vom Besitzer geprüftes EUR-Listing, sonst geprüftes US-Listing, geteilt durch den EUR/USD-Kurs des Tages (110 USD bei EUR/USD 1,10 sind 100 EUR), sonst lineare Interpolation zwischen den eigenen Handelskursen und dem letzten Kurs aus `Kurse_manuell`. Interpolierte Instrumente werden gezählt und genannt. Das Depot selbst akzeptiert weiter nur EUR-Listings.

### Risiko

- **Kursrisiko der Hebelprodukte:** Stück × Kaufkurs × Hebel beim Kauf × (Basiswert heute ÷ Basiswert beim Kauf, beides in EUR), negativ bei Short-Produkten. Eingaben aus dem optionalen Blatt `Derivate`. Eine lineare Näherung, nie ein Preis des Produkts.
- **Klumpen:** je Basiswert (Aktien plus Kursrisiko der Hebelprodukte) und je Kategorie des Besitzers.
- **Rückschläge,** je einzeln, sonst unverändert: die zwei größten Basiswerte −20 %; die Kategorie mit dem größten Verlust bei −25 %; die schwankungsstärkste Position −50 %; der Basiswert mit dem größten Kursrisiko aus Hebelprodukten −20 %; alle Hebelprodukte wertlos. Ein Long-Produkt verliert höchstens seinen Wert.
- **Schwankung:** Standardabweichung der letzten 52 abgeschlossenen Wochenrenditen in EUR × √52 mit heutigen Gewichten, Hebelprodukte nach Kursrisiko; mindestens 26 Wochen. Daneben der MSCI World, die schwächste Woche und die Schwankung, wenn alle Hebelprodukte Bargeld wären.
- **Risikobeitrag:** Anteil eines Basiswerts an der Varianz der wöchentlichen Depotrendite; Summe 100 %.
- Haben mehr als 10 % der Positionssumme nach Kursrisiko keine Kursreihe, sind Schwankung und Beiträge „n. v.“.
- **Haltedauer:** Alter der verbleibenden FIFO-Lose; über 24 Monate alte sind markiert.
- **Berichtstermine:** nächster gespeicherter Termin jeder gehaltenen Aktie; keine neue Quelle.

### Watchlist

Kandidatenfilter: mindestens 20 % unter dem 52-Wochen-Hoch, negatives 12–1-Momentum, beide Werte vorhanden, nicht im Depot. Korrelation mit dem Depot aus wöchentlichen EUR-Renditen über 49 und 25 Wochen.

### Festlegungen zur Watchlist (#366)

- „Im Depot“ (#388) heißt: Die ISIN der Zeile (optionale Watchlist-Spalte `ISIN`) wird gehalten, oder das Yahoo-Symbol der Zeile steht in `Instrumente` bei einer gehaltenen ISIN. Ein Treffer genügt, im Zweifel also ein Kandidat zu wenig. Name und Kürzel zählen nicht, eine ISIN wird nicht aus ihnen abgeleitet. Ohne ISIN in der Zeile bleibt ein gehaltenes Papier ohne oder mit anderem `yahoo_symbol` (etwa anderer Handelsplatz) unerkannt; ADR und Originalaktie (zwei ISINs) gelten als verschiedene Papiere.
- Eine ISIN mit fehlerhaftem Journal (abgelehnte oder widersprüchliche Zeile) zählt als gehalten, weil ein Verkauf nicht belegt ist. Ohne gespeicherten Depotabgleich trifft kein Eintrag.
- Den Depotabgleich erneuert jeder Lauf, der die Watchlist liest, die Korrelationen nur der Schritt `depot-risk`.
- Die Korrelation vergleicht die Wochenrenditen der [Schwankung](#risiko) (heutige Gewichte) mit den Wochenrenditen des Werts aus den jüngsten 49 bzw. 25 Wochen, die beide haben. Ohne Depot-Schwankung ist sie mit deren Grund „n. v.“.
- Fremdwährungen werden mit dem Wechselkurs des Tages oder höchstens sieben Tage davor umgerechnet, aus den vom Analyseabruf gespeicherten Reihen, also vom Vortag.

### Allgemein

- **Unvollständiges Journal:** abgelehnte oder widersprüchliche Zeilen machen alle Rendite-Ergebnisse „n. v.“ mit deutschem Grund, nie eine Teilsumme. Eine offene Position ohne Wert macht die Kennzahlen „n. v.“; die Kurven enden am letzten vollständigen Tag.
- Geld ist exaktes `Decimal`; an den Browser gehen `{"display", "value", "tone"}`.
- `Result("depot", "", "performance")`, `Result("depot", "", "risk")`, `Result("watchlist", "", "held")` und `Result("watchlist", "", "correlation")` sind zusätzliche Zeilen der Kerndatei; `snapshot_schema` bleibt. Ein Snapshot ohne Zeile lädt und zeigt „noch nicht berechnet“.
- Nur synthetische Daten in Code, Tests, Logs, Issues und PRs; keine neuen Abhängigkeiten.

### Festlegungen aus dem Rechenkern (#358)

- Eine Einbuchung **ohne** Bezug zählt mit ihrem `betrag_eur` als Nettokauf (Gratiszuteilung: 0). Sonst ergäben realisiert und offen nicht den Gewinn.
- Eine Ausbuchung ohne Bezug ist ein Abgang ohne Erlös und steht mit den Verkäufen in der Liste der realisierten Ergebnisse.
- Eine verknüpfte Einbuchung behält den jüngsten Anschaffungstag der übernommenen FIFO-Lose; so wird kein Bestand älter dargestellt, als er ist.
- Die Kurven enthalten nur Tage, an denen jede gehaltene Position einen Kurs hat (sonst den letzten früheren). Die Reihe einer offenen Position ohne aktuellen Wert wird nicht über ihr Ende hinaus fortgeschrieben.
- Ohne ETF-Kurs am oder vor dem ersten Handelstag ist der Vergleich mit diesem ETF „n. v.“.
- XIRR braucht genau eine Nullstelle zwischen −99,99 % und 2.200.000 % pro Jahr; über 50 Jahre Historie gilt als Buchungsfehler.

### Festlegungen aus dem Rechenkern (#359)

- Die drei Varianten sind unabhängig voneinander: „nach gebuchten Steuern“ zieht nur die Steuern ab, „mit geschätzten Dividenden“ rechnet nur die Dividenden hinzu.
- Ein Verkauf ohne `steuern_eur` ist „nicht erfasst“; das Ergebnis nennt Tag und ISIN jedes solchen Verkaufs. Fehlt der Eintrag bei **allen** Verkäufen (insgesamt oder in einem Jahr), sind die Steuern dieses Zeitraums „n. v.“ statt 0, insgesamt auch die Variante nach Steuern. Sonst zählen die gebuchten Beträge; ein negativer Betrag ist eine Erstattung.
- Ein nicht lesbarer Wert in `steuern_eur` verwirft die Zeile nicht (Bestand und Einstand hängen nicht daran); die Steuer gilt als nicht erfasst und die Zeile wird gewarnt.
- Zeitgewichtet enthält immer die geschätzten Dividenden. „pro Jahr“ ist die auf 365 Tage umgerechnete Rendite, „n. v.“ unter einem Jahr. Fehlt an einem Tag ein Kurs, überbrückt der nächste vollständige Tag die Lücke, wenn es dort weder Buchung noch Dividende gibt (dann ist das exakt); sonst ist die Zahl „n. v.“.
- Die zeitgewichtete Rendite eines ETF ist seine Kursentwicklung von Schlusskurs zu Schlusskurs an den Tagen, an denen das Depot über Nacht Stücke hielt; Tage ohne Bestand zählen als 1. Sie hängt nicht von den Beträgen ab und bleibt auch dann, wenn die Nachbildung „n. v.“ ist. Beginnt die Kursreihe des ETF erst nach der ersten Buchung, ist sie „n. v.“.
- Stücke zwischen einer Ausbuchung und ihrer verknüpften Einbuchung gehören weiter zum Depot und zählen mit dem letzten Kurs des ausgebuchten Instruments. Sonst sähen die Tage dazwischen wie ein Totalverlust aus.
- Jahreswerte: Anfangswert ist der Wert am 31.12. des Vorjahres, Endwert der am 31.12. bzw. am Stichtag. Die geldgewichtete Rendite eines Jahres gilt für die Zeit vom ersten bis zum letzten Geld im Depot in diesem Jahr und wird nicht annualisiert; Monate ohne Kapital davor oder danach zählen nicht mit.
- Verkaufsbilanz: alle Abgänge mit Ergebnis, also auch eine Ausbuchung ohne Bezug. Gewinn, Verlust und „genau null“ werden auf ganze Cent beurteilt, damit Rundungsreste der FIFO-Aufteilung nicht als Verlust zählen. Die Ranglisten saldieren je Instrument und können sich bei weniger als zehn Instrumenten überschneiden.

### Festlegungen zu den Kursreihen (#360)

- Kurse und Dividenden gehandelter Werte werden so gespeichert, wie sie am Tag galten. Der Abruf reicht immer bis heute, damit auch ein Split nach dem Verkauf bekannt ist. Der Split-Tag selbst wird nicht korrigiert.
- „Während der Haltedauer“ heißt: Vor dem Split-Tag gekaufte Stücke waren am Split-Tag noch im Bestand, auch bei einem Verkauf an diesem Tag.
- Die Reihen der ETFs bleiben split-bereinigt. Ihre Anteile sind nachgebildet; ein Split darf ihren Wert nicht ändern.
- Eine Reihe darf höchstens sieben Tage vor dem Stichtag oder dem Verkauf enden; sonst gilt der Abruf als gescheitert und die gespeicherte Reihe bleibt. Ein früherer Schlusskurs von EUR/USD vertritt ebenfalls höchstens sieben Tage. Lücken innerhalb einer Reihe, etwa eine Handelsaussetzung, überbrückt der letzte Schlusskurs.
- Ein geprüftes Listing ohne Kursreihe wird nicht durch eine Schätzung ersetzt, sondern ist „n. v.“ mit Grund.
- Schätzung: Handelskurs ist `kurs_eur`, sonst `betrag_eur` ÷ `stueck`; bei mehreren Buchungen am Tag zählt die letzte. Ein Kurs von 0 gilt als fehlend. Eine Einbuchung zu 0 € und eine verknüpfte Ausbuchung ohne Kurs setzen keinen Kurs, eine Ausbuchung ohne Bezug und ohne Kurs setzt 0. Vor dem ersten und nach dem letzten bekannten Kurs bleibt die Reihe konstant. Ein undatierter Kurs aus `Kurse_manuell` gilt am Stichtag.
- Der ausgewiesene Anteil ist der höchste Anteil, den alle geschätzten Werte zusammen an einem vollständigen Tag am Depotwert hatten.

### Festlegungen aus dem Risikokern (#363)

- Prozentwerte beziehen sich auf den Depotwert; mit Hebelprodukten können die Klumpen zusammen mehr als 100 % ergeben, mit Short-Produkten (negatives Kursrisiko) auch weniger. Ohne Depotwert (offene Position ohne Wert) gibt es nur noch Kursrisiko je Hebelprodukt und Haltedauer, bei fehlerhaftem Journal gar nichts.
- Ein Hebelprodukt ist jede Position vom Typ `Derivat`; sein Basiswert ist `basiswert_isin`, sonst es selbst. Ohne Hebeldaten zählt es überall mit seinem Wert wie eine Long-Position, auch wenn es ein Short-Produkt ist. Sein Kursrisiko ist „n. v.“, ebenso die Summen, in denen es steckt. Ohne `basiswert_isin` hat es keine Kursreihe; die eigene Reihe eines Produkts zählt nie.
- „Größte“ Basiswerte (Anteil der drei größten, Rückschlag der zwei größten) sind nur solche mit positivem Kursrisiko. Der Rückschlag des größten Hebel-Kursrisikos rechnet nur Produkte mit Hebeldaten zur Auswahl und braucht ein positives (Long-)Kursrisiko; er trifft dann alle Positionen dieses Basiswerts. Positionen ohne Kategorie bilden keine Kategorie für den Rückschlag; verliert keine Kategorie, ist er „n. v.“.
- Die „schwankungsstärkste Position“ ist eine einzelne Position: Schwankung des Basiswerts × Betrag des Kursrisikos ÷ Wert. Sie verliert die Hälfte ihres Werts.
- Schwankung: Stichproben-Standardabweichung der Wochen der letzten 52 Kalenderwochen bis zum Stichtag, die **alle** verwendeten Reihen haben. Eine Reihe mit weniger als 26 solchen Wochen gilt als fehlend; bis 10 % der Positionssumme (Beträge) dürfen fehlen und zählen als unbewegt, ihr Risikobeitrag ist „n. v.“. Für die Schwankung ohne Hebelprodukte gilt die Grenze für die übrigen Positionen allein. Der MSCI World wird über dieselben Wochen gerechnet.
- Haltedauer: „älter als 24 Monate“ heißt, der Kauftag liegt mehr als zwei Kalenderjahre zurück.

### Festlegungen aus dem Tageslauf (#364)

- `fx_kauf` und `fx_jetzt` im Blatt `Derivate` sind Euro je Einheit der Basiswert-Währung (wie `GOOGLEFINANCE("CURRENCY:USDEUR")`); der Basiswert in Euro ist Kurs × Wechselkurs. Am 26.12.2026 am Blatt des Eigentümers geprüft; die frühere Annahme (Fremdwährung je Euro) war falsch.
- Eine Woche gilt ab Samstag als abgeschlossen; ihre Rendite trägt dieses Datum. Sie vergleicht die letzten Schlusskurse zweier aufeinanderfolgender Wochen. Fehlt einer davon oder liegt ein Split dazwischen, entfällt die Woche.
- Offene Positionen werden für die Schwankung mindestens über das letzte Jahr geladen, auch wenn sie jünger sind; sonst hätte ein Depot mit neuen Käufen monatelang keine Schwankung.
- Kursreihen gibt es nur für je gehandelte Werte. Ein Basiswert, der selbst nie gekauft wurde, geschätzte Reihen und Reihen, die mehr als sieben Tage vor dem Stichtag enden (Basiswert verkauft), zählen als fehlend.
- Ein fehlerhaftes Journal oder ein Split während der Haltedauer einer offenen Position macht das ganze Risiko „n. v.“. Eine Position ohne Zeile in `Instrumente` gilt als Position ohne Wert.
- Berichtstermine liegen nach dem Stichtag; ein Termin am Stichtag selbst zählt nicht.

### Festlegungen zum Starttag (#595)

- Mit einem Starttag wird das vollständige Journal zuerst geprüft; abgelehnte oder widersprüchliche Buchungen davor machen alle Kennzahlen weiter „n. v.“ mit dem bisherigen Grund.
- Alle Stücke, die aus Buchungen vor dem Starttag übrig sind, werden je ISIN zu einer unverknüpften Einbuchung am Starttag zusammengefasst, vor den Buchungen dieses Tages. Ihr Betrag ist der Anfangswert: Stückzahl × letzter nicht-negativer Schlusskurs in EUR vor dem Starttag. Die bestehende Regel zählt sie als Nettokauf, sodass Zahlungsströme, FIFO-Ergebnisse, XIRR, zeitgewichtete Rendite, Jahreswerte, Steuern, Verkaufsbilanz und ETF-Vergleiche ohne Sonderfälle daraus folgen.
- Gewinne, Verluste, Verkäufe, Steuern und Dividenden vor dem Starttag zählen nicht.
- Eine verknüpfte Ausbuchung vor dem Starttag, deren Einbuchung am oder nach dem Starttag ankommt, wird auf den Starttag verschoben (nach den Anfangseinbuchungen, vor den übrigen Buchungen des Tages). So bleiben die Stücke unterwegs im Depot und tragen ihren Anfangswert ohne Zahlungsstrom oder Doppelzählung auf die neue ISIN über.
- Fehlt für eine Anfangsposition ein Schlusskurs vor dem Starttag, liegt der Starttag nach dem Stichtag oder bleiben ab dem Starttag weder Anfangsbestand noch Buchungen, sind alle Kennzahlen „n. v.“ mit deutschem Grund ohne Instrumentennamen. Ein Starttag vor oder auf der ersten Buchung ändert nichts.

## Nicht enthalten

Streamlit-Ansichten, Kontostand, Einzahlungen, Zinsen, Quellensteuer, Kaufthesen, Kauf- und Verkaufsempfehlungen, Umschichtungsvorschläge, Kursszenarien aus angenommenem Gewinn und Bewertung, Handelssperren beim Broker, Änderungen am Sheet oder neue Buchungsarten.

## Alternativen

- Nur „Seit Kauf“: unterschlägt Verkäufe und Totalverluste.
- Nur Euro-Vorsprung gegenüber einem ETF: hängt stark vom Zeitpunkt der Einzahlungen ab; deshalb steht die zeitgewichtete Rendite daneben.
- Gepflegte Ergebnisliste im Sheet: manuelle Arbeit und Abweichungen vom Journal.

## Konsequenzen und Prüfung

Die Ergebnisse sind so vollständig wie das Journal und die Kursreihen; Lücken erscheinen als „n. v.“ mit Grund. Der Rechenkern `performance.py` ist rein und wird mit synthetischen Buchungen geprüft. Beispiel: Kauf 10 Stück für 1.000 €, Verkauf 5 für 700 €, Rest 650 € wert ergibt Nettokäufe 300 €, Gewinn 350 €, realisiert 200 €, offen 150 €. Bei ETF-Kursen 100, 140 und 120 € hält der Vergleich 5 Anteile für 600 € mit 300 € Gewinn; das Depot liegt 50 € vorn.
