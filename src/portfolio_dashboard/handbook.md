# Handbuch der Analysewerkzeuge

Das Dashboard rechnet in sechs Bereichen, vom Markt bis zur einzelnen Bilanz. Jedes Kapitel führt ein Werkzeug in drei Schritten ein: Definition, Formel und Umsetzung in Python mit Datei und Zeile.

<a id="begriffe"></a>
## Begriffe kurz erklärt

Diese kurzen Erklärungen öffnet die Web-App, wenn man eine gepunktet unterstrichene Bezeichnung antippt. Sie sind nach Seiten geordnet; „Mehr dazu“ führt zum ausführlichen Abschnitt.

<a id="begriffe-bestand"></a>
### Depot › Bestand

<a id="begriff-depotwert"></a>
**Bewerteter Depotwert.** Der heutige Wert aller gehaltenen Positionen in Euro: Stückzahl mal Kurs, bei fremden Währungen umgerechnet. Positionen ohne Kurs oder Wechselkurs fehlen in der Summe. Die Zeile darunter sagt, ob alles bewertet ist und ob ältere Kurse oder Werte aus dem Sheet darin stecken. Filter ändern die Zahl nicht.
[Mehr dazu](#eur-bewertung)

<a id="begriff-groesster-gewinner"></a>
**Größter Gewinner und Verlierer.** Der Wert mit dem höchsten Plus und der mit dem tiefsten Minus im gewählten Zeitraum, gemessen in Prozent, nicht in Euro. Ein kleiner Posten kann hier also vor einem großen stehen. Werte ohne Angabe zählen nicht mit. Gibt es gar kein Plus oder gar kein Minus, steht dort keine Zahl.
[Mehr dazu](#kennzahlen)

<a id="begriff-kursentwicklung"></a>
**Kursentwicklung.** Um wie viel Prozent sich der Kurs im gewählten Zeitraum verändert hat, vom Schlusskurs am Anfang bis jetzt. Dividenden und Wechselkurse sind nicht enthalten. „Heute“ vergleicht mit dem Schluss des vorigen Handelstags.
[Mehr dazu](#kursperioden)

<a id="begriff-seit-kauf"></a>
**Seit Kauf.** Gewinn oder Verlust gegenüber dem Kaufpreis der Stücke, die noch im Depot liegen. Schon verkaufte Stücke, Dividenden und Steuern zählen nicht mit. Die Zahl sagt nicht, wie lange der Kauf her ist.
[Mehr dazu](#rendite-seit-kauf)

<a id="begriff-anteil"></a>
**Anteil am bewerteten Gesamtdepot.** So viel von 100 € Depotwert stecken in dieser Position. Gerechnet wird mit allen Positionen, die einen Wert haben, auch wenn ein Filter gerade weniger zeigt. Fehlt bei einer Position der Wert, sind die Anteile der anderen etwas zu hoch.
[Mehr dazu](#eur-bewertung)

<a id="begriff-trend"></a>
**Trend.** Fasst die Richtung des Kurses in einem Wort zusammen. Dafür wird der Kurs mit seinem Durchschnitt der letzten 50 und 200 Handelstage verglichen. „Stabilisierung“ heißt: nach einem Rückgang kein neues Tief und wieder etwas Halt. Der Trend beschreibt die Vergangenheit, er sagt nichts voraus.
[Mehr dazu](#trend)

<a id="begriff-sma200"></a>
**SMA200.** Der Durchschnitt der letzten 200 Schlusskurse, also etwa der letzten zehn Monate. „Über SMA200“ heißt, der Kurs liegt höher als dieser Durchschnitt, der längere Weg zeigt eher nach oben. „Unter SMA200“ heißt das Gegenteil.
[Mehr dazu](#sma200)

<a id="begriff-rsi"></a>
**RSI (14).** Vergleicht auf einer Skala von 0 bis 100, wie stark die Kursgewinne und die Verluste der letzten Handelstage waren. Über 70 gilt als „überkauft“: Der Kurs ist zuletzt schnell gestiegen. Unter 30 gilt als „überverkauft“: Er ist schnell gefallen. Beides kann lange so bleiben und ist kein Signal zum Handeln.
[Mehr dazu](#rsi)

<a id="begriff-momentum"></a>
**Kursmomentum 12–1.** Wie sich der Kurs von vor zwölf Monaten bis vor einem Monat verändert hat. Der letzte Monat bleibt draußen, weil kurze Bewegungen sich oft wieder umkehren. Eine positive Zahl heißt, der Wert lief über den längeren Zeitraum gut.
[Mehr dazu](#momentum)

<a id="begriff-hoch-52w"></a>
**Abstand zum 52-Wochen-Hoch.** Wie weit der letzte Schlusskurs unter dem höchsten Schlusskurs der letzten 52 Wochen liegt. 0 % heißt, er steht gerade auf diesem Hoch. −20 % heißt, er liegt ein Fünftel darunter.
[Mehr dazu](#hoch-52w)

<a id="begriff-unterstuetzung"></a>
**Unterstützung.** Ein Kurs unter dem heutigen, bei dem ein Rückgang früher schon gestoppt hat oder rechnerisch stoppen könnte. Die Stärke von 1 bis 4 zählt, wie viele Rechenwege auf dieselbe Stelle zeigen. Eine Garantie ist das nicht, der Kurs kann auch durchfallen.
[Mehr dazu](#unterstuetzungen)

<a id="begriff-kreuzung"></a>
**Golden Cross und Death Cross.** Zwei Durchschnittslinien kreuzen sich, die der letzten 50 und die der letzten 200 Handelstage. Geht die kürzere nach oben durch, heißt das Golden Cross, nach unten Death Cross. Gemeldet wird nur, was in den letzten 20 Handelstagen passiert ist.
[Mehr dazu](#kreuzungen)

<a id="begriff-boden-kandidat"></a>
**Boden-Kandidat.** Ein Versuch, das mögliche Ende eines Kursrutsches zu erkennen. Drei Bedingungen müssen erfüllt sein: mindestens 20 % unter dem 52-Wochen-Hoch, Kurs wieder über dem Durchschnitt der letzten 50 Tage und das letzte Tief höher als das davor. „2/3“ heißt, zwei davon gelten. Das ist eine Beobachtung, keine Empfehlung.
[Mehr dazu](#boden-kandidat)

<a id="begriff-datenstand"></a>
**Datenstand.** Von wann der Kurs stammt, mit dem die Position bewertet ist. Gehören mehrere Zeilen zusammen, zählt der älteste Kurs. Steht „Kursstand unbekannt“ da, ist kein sicherer Zeitpunkt bekannt, etwa bei einem Wert aus dem Sheet. Die Zeit, zu der die Daten abgeholt wurden, ist damit nicht gemeint.
[Mehr dazu](#konventionen)

<a id="begriff-referenzdatum"></a>
**Referenzdatum.** Der Tag, mit dessen Schlusskurs der heutige Kurs verglichen wird, um die Veränderung eines Zeitraums zu berechnen. Fällt der gesuchte Tag auf ein Wochenende oder einen Feiertag, zählt der letzte Handelstag davor. Jeder Zeitraum hat sein eigenes Datum.
[Mehr dazu](#kursperioden)

<a id="begriff-kurszuordnung"></a>
**Kurszuordnung.** Bei welchem Anbieter, unter welchem Kürzel und an welchem Handelsplatz die Kurse für diese Position geholt werden. Es gilt die geprüfte Zuordnung aus dem Tab „Instrumente“ im Sheet. Ohne Zuordnung gibt es keine Kurse vom Anbieter und keine Kennzahlen aus dem Kursverlauf.
[Mehr dazu](#konventionen)

<a id="begriff-status"></a>
**Status.** Sagt, ob bei dieser Position Daten fehlen oder nur eingeschränkt gelten. „OK“ heißt: nichts zu melden. Sonst steht da der Grund, zum Beispiel ein fehlender Kurs, ein älterer gespeicherter Kurs oder ein Wert aus dem Sheet. Bewertet werden die Daten, nicht die Anlage.
[Mehr dazu](#eur-bewertung)

<a id="begriffe-rendite"></a>
### Depot › Rendite

<a id="begriff-gesamtergebnis"></a>
**Gesamtergebnis.** Was das Depot seit dem ersten Kauf oder einem gesetzten Starttag insgesamt gebracht hat: heutiger Wert plus alle Verkäufe minus alle Käufe. Ist ein Starttag gesetzt, zählen frühere Buchungen nicht; vorhandene Stücke gehen mit ihrem letzten Wert davor ein. Gerechnet ist vor Steuern und ohne Dividenden.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-vorsprung"></a>
**Vorsprung zum MSCI World.** So viel Euro mehr oder weniger hat das Depot gebracht als ein ETF auf den MSCI World, der an denselben Tagen für dieselben Beträge ge- und verkauft worden wäre. Verkaufte Werte zählen mit, nicht nur die heutigen Positionen. Im ETF stecken Dividenden schon drin, beim Depot fehlen sie hier. Das kostet das Depot im Vergleich etwas.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-geldgewichtet"></a>
**Geldgewichtete Rendite pro Jahr.** Wie ein Sparzins: Mit wie viel Prozent im Jahr hat sich das eingesetzte Geld verzinst? Zeiten mit viel Geld im Depot zählen stärker als Zeiten mit wenig. Ein großer Kauf kurz vor einem Rückgang drückt die Zahl also deutlich. Beim Depot zählen verkaufte Werte mit, Dividenden und Steuern nur, wenn es dabeisteht.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-zeitgewichtet"></a>
**Zeitgewichtete Rendite.** Zeigt, wie gut die Auswahl der Werte war, egal wann wie viel Geld im Depot lag. Jeder Tag zählt gleich viel, als hätte man am Anfang 100 € angelegt und nie etwas nachgekauft oder entnommen. Verkaufte Werte und geschätzte Dividenden sind enthalten. Tage mit sehr wenig Geld im Depot können die Zahl stark verschieben.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-realisiert"></a>
**Realisiert.** Gewinn oder Verlust aus allem, was im betrachteten Zeitraum verkauft oder wertlos ausgebucht ist. Dabei gelten die zuerst gekauften Stücke als zuerst verkauft; ein Anfangsbestand geht mit seinem Wert vor dem Starttag ein. Realisiert und Offen ergeben zusammen das Gesamtergebnis.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-offen"></a>
**Offen.** Gewinn oder Verlust der Stücke, die noch im Depot liegen: heutiger Wert minus ihren Einstand; bei einem Anfangsbestand zählt der letzte Wert vor dem Starttag. Die Zahl steht erst fest, wenn verkauft wird. Realisiert und Offen ergeben zusammen das Gesamtergebnis.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-nettokaeufe"></a>
**Nettokäufe.** Alle Käufe minus alle Verkäufe im selben Zeitraum; ein gesetzter Starttag zählt einen Anfangsbestand wie einen Kauf an diesem Tag. Eine positive Zahl heißt, es kam Geld ins Depot. Eine negative heißt, es wurde mehr verkauft als gekauft.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-etf-vergleich"></a>
**Vergleich mit ETFs.** Was wäre, wenn jeder Kauf und jeder Verkauf stattdessen in diesen ETF gegangen wäre, am selben Tag und mit demselben Betrag? So ist der Zeitpunkt für alle gleich und es zählt nur, worin das Geld steckte. Der Endwert zeigt, was heute im Depot läge.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-endwert"></a>
**Endwert.** Was am Ende da ist: beim Depot der Wert aller gehaltenen Stücke, bei einem ETF der Wert der Anteile, die dieselben Käufe und Verkäufe ergeben hätten. Der Stand ist der der letzten Berechnung (nächtlicher Lauf oder vollständige Aktualisierung), Live-Kurse ändern ihn nicht.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-gewinn"></a>
**Gewinn.** Gewinn oder Verlust in Euro: Wert am Ende minus Wert am Anfang minus das, was unterm Strich dazugekauft wurde. Nachkaufen allein ist also noch kein Gewinn. Beim Depot zählen Steuern und Dividenden nur mit, wenn die Zeile das sagt, in einem ETF stecken die Dividenden schon drin.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-zeitgewichtet-jahr"></a>
**Zeitgewichtete Rendite pro Jahr.** Die zeitgewichtete Rendite, umgerechnet auf ein Jahr. So viel Prozent Jahr für Jahr, mit Zinseszins, ergäben zusammen die gesamte zeitgewichtete Rendite. So lassen sich auch verschieden lange Zeiträume vergleichen.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-geldgewichtet-kalenderjahr"></a>
**Geldgewichtete Rendite im Kalenderjahr.** Wie sich das eingesetzte Geld in diesem einen Kalenderjahr verzinst hat. Zeiten mit viel Geld im Depot zählen stärker als Zeiten mit wenig. Das erste und das laufende Jahr sind kürzer und werden nicht auf ein volles Jahr hochgerechnet.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-steuern"></a>
**Gebuchte Steuern.** Die Steuern, die laut den Buchungen bei Verkäufen abgezogen wurden. Nichts davon wird geschätzt, und Steuern auf noch nicht verkaufte Stücke oder auf Dividenden fehlen. Verkäufe ohne Steuerangabe zählen nicht mit, die Seite nennt sie unter „Hinweise“.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-dividenden-geschaetzt"></a>
**Geschätzte Dividenden.** Dividenden stehen nicht in den Buchungen und werden deshalb geschätzt: gehaltene Stücke mal Dividende je Stück, vor Steuern. Im Gesamtergebnis sind sie nicht enthalten, in der zeitgewichteten Rendite schon.
[Mehr dazu](#gesamtergebnis)

<a id="begriff-rechenvarianten"></a>
**Rechenvarianten.** Dasselbe Ergebnis auf drei Arten gerechnet. Die erste Zeile ist wie oben auf der Seite, vor Steuern und ohne Dividenden. Die zweite zieht die gebuchten Steuern ab, die dritte zählt stattdessen die geschätzten Dividenden dazu.
[Mehr dazu](#gesamtergebnis)

<a id="begriffe-risiko"></a>
### Depot › Risiko

<a id="begriff-basiswerte"></a>
**Basiswert.** Die Aktie oder der Index, von dem ein Wert abhängt. Aktie und Hebelprodukt auf dieselbe Firma zählen hier zusammen. Weil Hebelprodukte mit ihrem Kursrisiko zählen, können die Anteile zusammen über 100 % liegen. Ein hoher Anteil heißt, dass viel an wenigen Namen hängt.
[Mehr dazu](#depotrisiko)

<a id="begriff-schwankung"></a>
**Schwankung pro Jahr.** Wie stark der Wert von Woche zu Woche auf und ab ging, hochgerechnet auf ein Jahr. Je höher die Zahl, desto heftiger die Ausschläge, nach oben wie nach unten. Gerechnet wird mit den Kursen der letzten 52 Wochen und so, als wäre das Depot die ganze Zeit wie heute zusammengesetzt gewesen. Der MSCI World daneben dient als Maßstab.
[Mehr dazu](#depotrisiko)

<a id="begriff-schwankung-ohne-hebel"></a>
**Schwankung ohne Hebelprodukte.** Dieselbe Rechnung wie bei der Schwankung pro Jahr, nur zählen alle Hebelprodukte wie Bargeld, das sich nicht bewegt. Der Unterschied zur Schwankung des Depots zeigt, ob die Hebelprodukte mehr Unruhe hineinbringen oder sie dämpfen.
[Mehr dazu](#depotrisiko)

<a id="begriff-schwaechste-woche"></a>
**Schwächste Woche.** Das schlechteste Wochenergebnis aus den letzten 52 Wochen. Gerechnet wird mit der heutigen Zusammensetzung des Depots. Die Zahl sagt also, was so eine Woche mit dem heutigen Depot gemacht hätte, nicht was damals wirklich passiert ist.
[Mehr dazu](#depotrisiko)

<a id="begriff-kursrisiko-hebel"></a>
**Kursrisiko der Hebelprodukte.** Hebelprodukte bewegen mehr Geld, als sie gekostet haben. Die Zahl zeigt, wie viel Euro in Aktien ungefähr dieselbe Bewegung ergäben: Bei 600 € Kursrisiko und 1 % Kursanstieg sind es rund 6 € Gewinn, bei 1 % Rückgang rund 6 € Verlust. Produkte, die auf fallende Kurse setzen, werden abgezogen. Es ist eine Näherung, kein Preis.
[Mehr dazu](#depotrisiko)

<a id="begriff-plus-ein-prozent"></a>
**Bei +1 % im Basiswert.** So viel Euro gewinnt oder verliert das Hebelprodukt ungefähr, wenn die Aktie oder der Index dahinter um 1 % steigt. Ein Minus heißt, das Produkt setzt auf fallende Kurse. Fällt der Kurs um 1 %, dreht sich das Vorzeichen um. Es ist eine Näherung, kein Preis.
[Mehr dazu](#depotrisiko)

<a id="begriff-rueckschlaege"></a>
**Rückschläge.** Fünf Was-wäre-wenn-Fälle: Was würde das heutige Depot verlieren, wenn genau das passiert und alles andere gleich bleibt? Die Fälle überschneiden sich, deshalb darf man sie nicht zusammenzählen. Sie sagen nichts darüber, wie wahrscheinlich ein Rückschlag ist.
[Mehr dazu](#depotrisiko)

<a id="begriff-risikobeitrag"></a>
**Risikobeitrag.** Wie viel jeder Basiswert zum Auf und Ab des ganzen Depots beiträgt, zusammen 100 %. Ein kleiner Posten mit wilden Kursen kann mehr beitragen als ein großer ruhiger. Steht „dämpft“ dabei, hat er die Schwankung verringert.
[Mehr dazu](#depotrisiko)

<a id="begriff-haltedauer"></a>
**Haltedauer.** Wie lange die noch gehaltenen Stücke schon im Depot liegen, je Kauf in Tagen, der älteste zuerst. Als verkauft gelten immer die zuerst gekauften Stücke, deshalb stehen hier nur die Reste. Markiert ist, was länger als 24 Monate gehalten wird.
[Mehr dazu](#depotrisiko)

<a id="begriffe-watchlist"></a>
### Watchlist

<a id="begriff-datenabdeckung"></a>
**Datenabdeckung.** Bei wie vielen Werten der Watchlist für den gewählten Zeitraum eine Kursentwicklung vorliegt. „5 von 6“ heißt, bei einem fehlt sie. Werte aus dem Sheet zählen mit, auch wenn ihr Kursstand unbekannt ist. Fehlende Werte erscheinen nie als 0 %.
[Mehr dazu](#kennzahlen)

<a id="begriff-korrelation"></a>
**Korrelation mit dem Depot.** Zeigt, ob sich der Wert in den letzten 49 oder 25 gemeinsamen Wochen ähnlich bewegt hat wie das Depot. Nahe 1 heißt fast immer in dieselbe Richtung, um 0 kein Zusammenhang, unter 0 eher entgegengesetzt. Ein Wert nahe 1 bringt wenig Ausgleich ins Depot.
[Mehr dazu](#watchlist-filter)

<a id="begriff-quelle"></a>
**Quelle.** Woher der Wert des gewählten Zeitraums kommt: vom Kursanbieter Yahoo, aus einem früher gespeicherten Stand oder als Ersatzwert aus dem Sheet. Beim Ersatzwert ist unbekannt, von wann er ist. Fehlt der Wert, steht hier der Grund.
[Mehr dazu](#konventionen)

<a id="begriff-kursstand"></a>
**Kursstand.** Der Handelstag, von dem der gezeigte Kurs stammt. „Börse geöffnet“ heißt, der Kurs kann sich an diesem Tag noch ändern. „Zwischengespeichert“ heißt, es konnte kein neuer Kurs geholt werden und der frühere wird gezeigt. Bei einem Ersatzwert aus dem Sheet ist der Tag unbekannt.
[Mehr dazu](#kursperioden)

<a id="begriff-unter-druck"></a>
**Unter Druck, nicht im Depot.** Ein Filter für Werte, die mindestens 20 % unter ihrem höchsten Schlusskurs der letzten 52 Wochen liegen, ein negatives Kursmomentum 12–1 haben und nicht im Depot sind. Fehlt eine der beiden Zahlen, fällt der Wert heraus. Das ist eine Auswahlregel, keine Empfehlung.
[Mehr dazu](#watchlist-filter)

<a id="begriffe-maerkte"></a>
### Märkte

<a id="begriff-boersenuhr"></a>
**Börsenuhr.** Zeigt, ob die Börsen in Tokio, Hongkong, Frankfurt, London und New York gerade handeln. Die Uhrzeit ist die Ortszeit dort. „Unbekannt“ heißt, der gespeicherte Handelskalender reicht für diesen Tag nicht aus.
[Mehr dazu](#boersenuhr)

<a id="begriff-marktbreite"></a>
**Im Plus.** So viele Werte der Gruppe sind im gewählten Zeitraum gestiegen. Daran sieht man, ob ein Anstieg von vielen getragen wird oder nur von wenigen. Werte ohne Kurs zählen weder als gestiegen noch als gefallen.
[Mehr dazu](#marktbreite)

<a id="begriff-staerkster-wert"></a>
**Stärkster und Schwächster Wert.** Der Wert der Gruppe mit der höchsten und der mit der niedrigsten Veränderung im gewählten Zeitraum, gemessen in Prozent. Steigt alles, ist auch der schwächste im Plus, fällt alles, ist auch der stärkste im Minus. Werte ohne Kurs zählen nicht mit.
[Mehr dazu](#marktbreite)

<a id="begriff-weltindizes"></a>
**Weltindizes.** Ein Index fasst die Kurse vieler Aktien eines Landes oder einer Region in einer Zahl zusammen, etwa der DAX. Alle Kacheln sind gleich groß, die Farbe zeigt die Veränderung im gewählten Zeitraum. Wo eine Mitgliederliste vorliegt, zeigt ein Antippen die größten Unternehmen des Index.
[Mehr dazu](#weltindizes)

<a id="begriff-branchen"></a>
**Branchen.** Eine Branche fasst Firmen mit ähnlichem Geschäft zusammen, etwa Banken oder Energie. Für jede steht hier ein börsengehandelter Fonds, in den USA auf Aktien aus dem S&P 500, in Europa aus dem STOXX Europe 600. So sieht man, welche Branchen gerade besser oder schlechter laufen als andere.
[Mehr dazu](#weltindizes)

<a id="begriff-devisen-rohstoffe"></a>
**Devisen und Rohstoffe.** Märkte, die fast rund um die Uhr handeln: der Wechselkurs von Euro zu Dollar, Gold, Öl der Sorte Brent und Bitcoin. „Heute“ vergleicht hier mit dem Kurs des vorigen Tages.
[Mehr dazu](#weltindizes)

<a id="begriff-indexstand"></a>
**Indexstand.** Der jüngste vorliegende Punktestand des Index. Punkte sind kein Geldbetrag, wichtig ist, wie sie sich verändern. Darunter steht die Veränderung im gewählten Zeitraum, die Kurve zeigt das letzte Jahr.
[Mehr dazu](#indexdetail)

<a id="begriff-marktkapitalisierung"></a>
**Marktkapitalisierung.** Was alle Aktien einer Firma zusammen an der Börse kosten: Kurs mal Anzahl der Aktien. Die Kachel oben zählt die Werte aller Unternehmen der Liste zusammen, soweit sie vorliegen. Große Zahlen heißen große Firmen, nicht unbedingt gute.
[Mehr dazu](#indexdetail)

<a id="begriff-indexunternehmen"></a>
**Unternehmen.** So viele Firmen stehen in der Liste, höchstens die 50 größten des Index. Die Zeile darunter sagt, für wie viele davon eine Kursentwicklung vorliegt.
[Mehr dazu](#indexdetail)

<a id="begriff-indexanteil"></a>
**Anteil im Index.** So viel Prozent macht diese Firma an der Summe der Börsenwerte aller Unternehmen der Liste aus. Danach richtet sich die Größe ihrer Kachel. Die offiziellen Gewichte des Index können anders sein, und bei verschiedenen Währungen gibt es keinen Anteil.
[Mehr dazu](#indexdetail)

<a id="begriff-fear-and-greed"></a>
**Fear & Greed Index (USA).** Ein Stimmungswert von CNN für den US-Aktienmarkt auf einer Skala von 0 bis 100. Niedrige Werte heißen, die Anleger sind ängstlich, hohe, dass sie gierig und sehr zuversichtlich sind. Der Wert wird von Hand eingetragen und kann deshalb fehlen oder älter sein. Er beschreibt die Stimmung und ist kein Signal zum Handeln.
[Mehr dazu](#marktstimmung)

<a id="begriff-vix"></a>
**VIX.** Zeigt, wie starke Schwankungen die Börse für den US-Index S&P 500 in den nächsten 30 Tagen erwartet, abgelesen an Optionspreisen. Hohe Werte heißen Nervosität, niedrige Ruhe. In welche Richtung die Kurse gehen, sagt der VIX nicht.
[Mehr dazu](#marktstimmung)

<a id="begriff-vdax-new"></a>
**VDAX-NEW.** Zeigt, wie starke Schwankungen die Börse für den deutschen Index DAX in den nächsten 30 Tagen erwartet, abgelesen an Optionspreisen. Hohe Werte heißen Nervosität, niedrige Ruhe. In welche Richtung die Kurse gehen, sagt er nicht.
[Mehr dazu](#marktstimmung)

<a id="begriff-high-yield-spread"></a>
**High-Yield-Spread.** So viel mehr Zinsen müssen US-Firmen mit schwacher Bonität zahlen als der amerikanische Staat. Steigt der Aufschlag, haben Geldgeber mehr Sorge vor Ausfällen. Ein niedriger Wert zeigt, dass sie gelassen sind.
[Mehr dazu](#marktstimmung)

<a id="begriff-stressindex"></a>
**Stressindex.** Der CISS der Europäischen Zentralbank misst, wie angespannt die Finanzmärkte im Euroraum und in den USA sind. 0 heißt ruhig, 1 heißt schwerer Stress. In ruhigen Zeiten liegt er meist unter 0,1, in der Finanzkrise 2008 lag er um 0,9. Über einzelne Aktien sagt er nichts.
[Mehr dazu](#marktstimmung)

<a id="begriffe-analyse"></a>
### Technik und Unternehmenskennzahlen

<a id="begriff-sma"></a>
**Gleitender Durchschnitt (SMA).** Der Durchschnitt der letzten 20, 50 oder 200 Schlusskurse. Er glättet das tägliche Auf und Ab, damit die Richtung zu erkennen ist. Je mehr Tage, desto ruhiger und träger die Linie.
[Mehr dazu](#trend)

<a id="begriff-widerstand"></a>
**Widerstand.** Das Gegenstück zur Unterstützung: ein Kurs über dem heutigen, bei dem Anstiege früher gestoppt haben oder rechnerisch stoppen könnten. Steht der Kurs auf seinem höchsten Stand, gibt es darüber keinen.
[Mehr dazu](#widerstaende)

<a id="begriff-kgv"></a>
**KGV.** Kurs geteilt durch den Gewinn je Aktie der letzten vier Quartale. Ein KGV von 20 heißt, man zahlt das Zwanzigfache eines Jahresgewinns. Hohe Werte bedeuten oft, dass viel Wachstum erwartet wird. Bei Verlust gibt es kein KGV.
[Mehr dazu](#kgv)

<a id="begriff-fcf-marge"></a>
**FCF-Marge.** Wie viel von 100 € Umsatz am Jahresende als freies Geld übrig bleibt, nachdem laufende Kosten und Investitionen bezahlt sind. Mit diesem Geld kann eine Firma Schulden tilgen, Dividenden zahlen oder zukaufen. „Pp.“ darunter ist die Veränderung zum Vorjahr in Prozentpunkten. Die Balken zeigen die letzten Geschäftsjahre.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-roic"></a>
**ROIC.** Wie viel Gewinn eine Firma im Jahr aus dem Geld macht, das in ihrem Geschäft steckt. 15 % heißt: 15 € nach Steuern auf je 100 € eingesetztes Kapital. Hohe Werte über viele Jahre sprechen für ein starkes Geschäft. Zwischen Branchen sind die Unterschiede groß.
[Mehr dazu](#roic)

<a id="begriff-dividendenrendite"></a>
**Dividendenrendite.** Die Dividenden der letzten zwölf Monate im Verhältnis zum heutigen Kurs. 2 % heißt: 2 € Dividende auf 100 € Aktienwert. Sie steigt auch dann, wenn der Kurs fällt. Eine hohe Zahl allein ist deshalb noch kein gutes Zeichen.
[Mehr dazu](#analyse-fundamental)

<a id="begriffe-karten-technik"></a>
### Technik · Themenkarten

<a id="begriff-karte-kurs-euro"></a>
**Kurs in Euro.** Der Schlusskurs der Aktie im gewählten Zeitraum, jeden Tag in Euro umgerechnet. Die Linie enthält damit auch das Auf und Ab des Wechselkurses. Dividenden sind nicht eingerechnet.
[Mehr dazu](#analyse-technik)

<a id="begriff-karte-trend"></a>
**Trend und Unterstützungen.** Der Kurs mit seinen Durchschnitten der letzten 20, 50 und 200 Handelstage; Marken zeigen, wo sich die Linien über 50 und 200 Tage kreuzen ([Golden Cross und Death Cross](#kreuzungen)). Grüne Bänder sind [Unterstützungen](#unterstuetzungen) unter dem Kurs, rote [Widerstände](#widerstaende) darüber. Das jeweils nächste Band ist kräftiger gefärbt.
[Mehr dazu](#trend)

<a id="begriff-karte-macd"></a>
**MACD (12/26/9).** Vergleicht einen schnellen mit einem trägeren Durchschnitt des Kurses, um zu zeigen, ob der Schwung zu- oder abnimmt. Liegt die MACD-Linie über der Signallinie, ihrem eigenen Durchschnitt, hat der Schwung zuletzt zugenommen, darunter hat er nachgelassen. Die Balken zeigen den Abstand beider Linien. Das ist keine Vorhersage.
[Mehr dazu](#macd)

<a id="begriff-karte-relative-staerke"></a>
**Relative Stärke zum S&P 500.** Setzt die Aktie ins Verhältnis zum US-Index S&P 500, der Start zählt als 100. Über 100 heißt, die Aktie lief seit dem Start besser als der Index, unter 100 schlechter. Die zweite Linie ist der Durchschnitt der letzten 50 Tage. Währung und Dividenden folgen der Auswahl oben.
[Mehr dazu](#relative-staerke)

<a id="begriff-karte-bollinger"></a>
**Bollinger-Bänder (20, 2).** Zwei Bänder um den Durchschnitt der letzten 20 Schlusskurse zeigen, wie stark der Kurs um ihn schwankt. Enge Bänder heißen eine ruhige Phase, weite eine unruhige. „Squeeze“ markiert Tage, an denen die Bänder so eng waren wie sonst nie in den letzten 126 Handelstagen. In welche Richtung es weitergeht, sagt das nicht.
[Mehr dazu](#bollinger-baender)

<a id="begriff-karte-atr"></a>
**ATR (14) und Stop-Abstand.** Die übliche Spanne zwischen Tief und Hoch eines Tages samt Sprüngen über Nacht, gemittelt über rund 14 Handelstage. Die gestrichelte Linie liegt zwei solche Spannen unter dem Schlusskurs, das ist der Stop-Abstand. Er ist nur eine Rechengröße für die Schwankung und keine Empfehlung zu verkaufen.
[Mehr dazu](#atr-stop-abstand)

<a id="begriff-karte-kerzen"></a>
**Kerzen und Volumen.** Die letzten 60 Handelstage, je Tag eine Kerze mit Start-, Höchst-, Tiefst- und Schlusskurs, dazu die Durchschnitte über 20 und 50 Tage. Eine hohle Kerze heißt, der Tag schloss mindestens so hoch, wie er begann, eine gefüllte heißt darunter. Die Balken zeigen, wie viele Aktien gehandelt wurden. Der gewählte Zeitraum ändert daran nichts.
[Mehr dazu](#analyse-technik)

<a id="begriff-karte-relatives-volumen"></a>
**Relatives Volumen.** Wie viel an einem Tag gehandelt wurde im Vergleich zum Durchschnitt der 50 Handelstage davor. 1 heißt normal, 2 doppelt so viel. Ungewöhnlich hohe Werte fallen oft mit Nachrichten zusammen, sagen aber nicht, wohin der Kurs geht.
[Mehr dazu](#relatives-volumen)

<a id="begriff-karte-obv"></a>
**On-Balance-Volume (OBV).** Eine laufende Summe der gehandelten Aktien: An Tagen mit steigendem Kurs kommt die Menge dazu, an Tagen mit fallendem wird sie abgezogen. Steigt die Linie, wurde an guten Tagen mehr gehandelt als an schlechten. Die Höhe selbst sagt wenig, es zählt die Richtung.
[Mehr dazu](#on-balance-volume)

<a id="begriff-karte-volumenprofil"></a>
**Volumenprofil.** Zeigt für die letzten 252 Handelstage, rund ein Jahr, in welchen Preisbereichen wie viele Aktien gehandelt wurden. „POC“ markiert die Stufe mit dem meisten Handel, die Fläche den Bereich darum, auf den mindestens 70 % des Handels entfallen. Der gewählte Zeitraum ändert daran nichts.
[Mehr dazu](#volumenprofil)

<a id="begriff-karte-aus-100"></a>
**Was wurde aus 100?** Alle gewählten Aktien starten am selben Tag bei 100, so lassen sie sich trotz verschiedener Kurse vergleichen. Ein Stand von 130 heißt 30 % Zuwachs seit dem Start. Währung, Zeitraum und Dividenden folgen der Auswahl oben.
[Mehr dazu](#analyse-technik)

<a id="begriff-karte-monatsrenditen"></a>
**Monatsrenditen.** Um wie viel Prozent jede gewählte Aktie in jedem der letzten zwölf vollen Monate gestiegen oder gefallen ist. Grün steht für Gewinn, rot für Verlust, je kräftiger, desto mehr, bis höchstens 10 %. Der gewählte Zeitraum ändert daran nichts.
[Mehr dazu](#analyse-technik)

<a id="begriff-karte-verlust-hoch"></a>
**Verlust seit dem Hoch.** Wie weit der Kurs an jedem Tag unter dem höchsten Stand lag, den er bis dahin erreicht hatte. 0 heißt, er steht auf einem Hoch, −30 % heißt knapp ein Drittel darunter. So sieht man, wie tief Rückschläge waren und wie lange die Erholung dauerte. Frühere Höchststände zählen höchstens zehn Jahre zurück.
[Mehr dazu](#kursrisiko)

<a id="begriff-karte-rendite-risiko"></a>
**Rendite und Kursrisiko.** Eine Tabelle, die je Aktie Ertrag und Risiko nebeneinanderstellt: Gewinn oder Verlust, Stärke der Schwankungen, tiefster Rückgang und Tage seit dem Höchststand der letzten zehn Jahre. Hohe Schwankung heißt, der Kurs schlug heftig aus. Jede Zeile endet am letzten Handelstag ihrer eigenen Börse.
[Mehr dazu](#kursrisiko)

<a id="begriff-karte-marktvergleich"></a>
**Vergleich mit dem Markt.** Die Aktie und die US-Indizes S&P 500 und Nasdaq-100 starten bei 100. Die zweite Grafik zeigt, um wie viele Punkte die Aktie vorn oder hinten liegt, über null heißt vorn. Auch bei Firmen außerhalb der USA wird mit diesen US-Werten verglichen, nicht mit dem Heimatmarkt.
[Mehr dazu](#analyse-technik)

<a id="begriffe-karten-fundamental"></a>
### Fundamental · Themenkarten

<a id="begriff-karte-wachstum-margen"></a>
**Wachstum und Margen.** Umsatz ist der Wert von allem, was die Firma verkauft hat, Gewinn der Rest nach allen Kosten und Steuern. Die Margen sagen, wie viel Prozent vom Umsatz auf den verschiedenen Stufen übrig bleiben. Dazu kommt, wie stark der Umsatz gegenüber dem Vorjahr gewachsen ist, je Jahr und je Quartal.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-cashflow-investitionen"></a>
**Cashflow und Investitionen.** Wie viel Geld das laufende Geschäft in jedem Jahr eingebracht hat, wie viel davon in Anlagen wie Gebäude oder Technik floss und was frei übrig blieb. Die zweite Grafik zeigt, wie viel Prozent vom Umsatz investiert wurden und frei übrig blieben.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-cashflow-quartal"></a>
**Cashflow je Quartal.** Wie viel Geld das laufende Geschäft in jedem Quartal eingebracht hat, wie viel davon in Anlagen floss und was frei übrig blieb. Die zweite Grafik zählt jeweils vier Quartale zusammen, damit Schwankungen innerhalb eines Jahres weniger stören.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-ueberleitung"></a>
**Cashflow-Überleitung.** Zeigt für das letzte Geschäftsjahr in drei Schritten, was vom Geld aus dem laufenden Geschäft nach den Investitionen in Anlagen übrig blieb. Der letzte Balken ist das frei verfügbare Geld. Ist er negativ, wurde mehr investiert, als das Geschäft einbrachte.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-gewinnqualitaet"></a>
**Gewinnqualität.** Stellt den ausgewiesenen Gewinn neben das Geld, das wirklich hereinkam und frei übrig blieb. Liegt das Geld dauerhaft unter dem Gewinn, lohnt ein zweiter Blick. Die zweite Grafik zeigt, wie Bezahlung in Aktien und im Tagesgeschäft gebundenes Geld den Zufluss verändern.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-segmente"></a>
**Geschäftsmodell und Segmente.** Soll zeigen, welche Geschäftsbereiche der Firma wie viel Umsatz und Gewinn bringen. Dafür ist noch keine Datenquelle angebunden. Deshalb bleibt die Karte leer und nennt nur den Grund.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-bilanz"></a>
**Bilanz und Zinsdeckung.** Wie viele Schulden die Firma hat, wie viel Geld und kurzfristige Anlagen dagegenstehen und was nach Abzug bleibt. Die Zinsdeckung sagt, wie oft der Gewinn aus dem Geschäft die Zinsen bezahlen könnte, höher ist bequemer. Unter 1 heißt, das Geschäft verdient die Zinsen nicht.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-kapitalrendite"></a>
**Kapitalrendite.** Wie viel die Firma im Jahr nach Steuern aus dem Geld macht, das in ihrem Geschäft steckt. Die zweite Grafik zeigt, wie viel Prozent vom Umsatz in Anlagen und in Forschung fließen. Hohe Renditen über viele Jahre sprechen für ein starkes Geschäft, zwischen Branchen sind die Unterschiede groß.
[Mehr dazu](#roic)

<a id="begriff-karte-kapitalverwendung"></a>
**Kapitalverwendung.** Wofür die Firma ihr Geld ausgegeben hat: Rückkauf eigener Aktien, Dividenden und Übernahmen. Die Linie zeigt, was nach den Investitionen in Anlagen frei übrig war. Darunter steht getrennt, wie viele Schulden neu aufgenommen und wie viele zurückgezahlt wurden.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-je-aktie"></a>
**Entwicklung je Aktie.** Wie viel Gewinn und freies Geld auf eine einzelne Aktie entfallen und wie sich die Zahl der Aktien ändert. Gibt die Firma neue aus, verteilt sich der Gewinn auf mehr Stücke, kauft sie eigene zurück, auf weniger. Gerechnet wird mit dem Jahresdurchschnitt, einschließlich der Aktien, die noch entstehen können.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-dividende-deckung"></a>
**Dividende und Deckung.** Die Balken zeigen, was je Aktie ausgeschüttet wurde, die Linie, wie viel Prozent des Kurses das auf zwölf Monate war. Die Ausschüttungsquote sagt, wie viel vom Gewinn und vom freien Geld an die Aktionäre ging. Über 100 % heißt, es wurde mehr gezahlt, als in dem Jahr hereinkam.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-multiplikatoren"></a>
**Bewertungsmultiplikatoren.** Wie teuer die Aktie im Verhältnis zu dem ist, was die Firma verdient, in drei Maßen: KGV mit den letzten Gewinnen, KGV mit geschätzten künftigen Gewinnen und Firmenwert samt Schulden im Verhältnis zum Gewinn vor Zinsen, Steuern und Abschreibungen. Die Werte liefert Yahoo. Hoch heißt oft, dass viel Wachstum erwartet wird.
[Mehr dazu](#analyse-fundamental)

<a id="begriff-karte-historisches-kgv"></a>
**Historisches KGV.** Wie hoch das KGV an jedem Tag war, gerechnet mit den damals schon bekannten Gewinnen je Aktie der letzten vier Quartale. Die Linie „Historischer Median“ ist der mittlere Wert dieser Reihe. Sie zeigt, wie die Aktie früher bewertet war, und ist kein fairer Preis.
[Mehr dazu](#kgv)

<a id="begriff-karte-reverse-dcf"></a>
**Reverse DCF.** Rechnet rückwärts: Wie stark müsste das freie Geld der Firma zehn Jahre lang wachsen, damit der heutige Kurs gerechtfertigt wäre? Das hängt davon ab, welche Rendite man verlangt, deshalb stehen mehrere Fälle nebeneinander. Ist zuletzt kein freies Geld geblieben, zeigt die Karte, wie viel es in drei Jahren sein müsste. Es ist eine grobe Schätzung und keine Kursprognose.
[Mehr dazu](#reverse-dcf)

<a id="begriff-karte-sec"></a>
**Meldungen (SEC).** Die Pflichtmeldungen der letzten zwölf Monate an die US-Börsenaufsicht SEC, höchstens 50, die neueste zuerst. „Kritisch“ markiert Anlässe wie eine Insolvenz, einen Wechsel der Prüfer oder der Führung und verspätete oder korrigierte Berichte. Die Karte gibt es nur für geprüfte US-Aktien.
[Mehr dazu](#sec-meldungen)

<a id="begriffe-karten-sentiment"></a>
### Sentiment · Themenkarten

<a id="begriff-karte-konsens"></a>
**Analysten-Konsens.** Was Analysten, also Fachleute bei Banken und Analysehäusern, gerade von der Aktie halten: ihre Kursziele neben dem heutigen Kurs und wie viele zum Kaufen, Halten oder Verkaufen raten. Das sind Meinungen. Die Spanne der Kursziele sagt nicht, wo der Kurs sicher landet.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-kursziele"></a>
**Kurszieländerungen.** Die letzten zwölf gemeldeten Fälle, in denen ein Analysehaus sein Kursziel geändert oder bestätigt hat, mit dem Wert vorher und nachher. Die Tabelle nennt jede Meldung einzeln. Es sind Einzelstimmen, kein Durchschnitt aller Analysten.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-schaetzungen"></a>
**Schätzungen und Revisionen.** Welchen Gewinn je Aktie und welchen Umsatz Analysten für das laufende und das nächste Geschäftsjahr erwarten, von der niedrigsten bis zur höchsten Schätzung. Dazu kommt, wie sich die Erwartungen in den letzten 90 Tagen verschoben haben und wie oft sie zuletzt angehoben oder gesenkt wurden. Schätzungen sind keine Zusagen.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-quartalsergebnisse"></a>
**Kurs und Quartalsergebnisse.** Der Kurs in Euro mit einer Marke an den Tagen, an denen die Firma Quartalszahlen gemeldet hat. Grün heißt, der Gewinn je Aktie war mindestens so hoch wie von Analysten geschätzt, rot heißt darunter. Ob der Gewinn gewachsen ist, sagt die Marke nicht.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-reaktion-zahlen"></a>
**Reaktion auf Quartalszahlen.** Jeder Punkt ist eine Meldung von Quartalszahlen: nach rechts, wie weit der Gewinn über oder unter der Schätzung lag, nach oben, wie sich der Kurs am ersten Handelstag danach bewegte. Die zweite Grafik zieht die Bewegung des US-Markts ab. Eine Ursache belegt das nicht. Bisher gibt es die Karte nur für US-Börsen.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-institutionen"></a>
**Institutionelle Eigentümer.** Die zehn größten gemeldeten Aktienpakete von Fonds, Banken und anderen Großanlegern, als Anteil an der Firma. Die Tabelle nennt den Stichtag jeder Meldung und wie sich das Paket seit der vorherigen verändert hat. Die Angaben sind oft schon Monate alt.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-insider"></a>
**Insider-Transaktionen.** Käufe und Verkäufe, die Menschen mit Einblick in die Firma, etwa Vorstände, mit deren Aktien gemeldet haben, je Monat im letzten Jahr. Verkäufe allein sind kein Warnzeichen, dafür gibt es viele Gründe. Die Meldungen können lückenhaft oder verspätet sein.
[Mehr dazu](#analyse-sentiment)

<a id="begriff-karte-optionen"></a>
**Optionsvolatilität.** Aus den Preisen von Optionen, also Verträgen auf künftige Kurse, lässt sich ablesen, wie starke Schwankungen der Markt erwartet. Jeder Punkt ist eine Kaufoption, die genug gehandelt wird, nach vereinbartem Preis und Ablauftermin. Höher heißt mehr erwartete Unruhe. In welche Richtung, sagt die Zahl nicht.
[Mehr dazu](#optionen)

<a id="begriffe-innerer-wert"></a>
### Fundamental › Innerer Wert

<a id="begriff-abdeckung-modellwert"></a>
**Mit und ohne Modellwert.** Für wie viele der betrachteten Aktien die eigene Rechnung einen Wert liefert: „Mit Modellwert“ heißt in mindestens einem Szenario, „Alle drei Szenarien“ in allen dreien, „Ohne Modellwert“ in keinem. ETFs und Derivate zählen nicht mit. Der Modellwert ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#dcf)

<a id="begriff-modellwert"></a>
**Modellwert (Vorsichtig, Basis, Optimistisch).** Was eine Aktie nach einer eigenen Rechnung wert sein könnte: alle erwarteten künftigen Überschüsse der Firma, umgerechnet auf den Stichtag der Annahmen. Die drei Szenarien rechnen mit vorsichtigen, mittleren und optimistischen Annahmen. Es ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#szenarien)

<a id="begriff-kurs-abschlag"></a>
**Kurs-Abschlag zum Basiswert.** Wie weit der Kurs unter dem Modellwert liegt, gemessen am Modellwert; in der Übersicht zählt der mittlere (Basis). Beispiel: Kurs 80 €, Modellwert 100 €, also 20 % Abschlag. Eine negative Zahl heißt, der Kurs liegt darüber. Der Modellwert ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#kursvergleich)

<a id="begriff-wert-ueber-kurs"></a>
**Basiswert über Kurs.** Derselbe Abstand wie beim Kurs-Abschlag, aber gemessen am Kurs. Beispiel: Kurs 80 €, Modellwert 100 €, also liegt der Modellwert 25 % über dem Kurs. Eine negative Zahl heißt, er liegt darunter. Der Modellwert ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#kursvergleich)

<a id="begriff-zielpreis"></a>
**Zielpreis und Sicherheitsabschlag.** Der Modellwert minus ein selbst gewählter Puffer, der Sicherheitsabschlag; in der Übersicht zählt der mittlere Modellwert (Basis). Beispiel: Modellwert 100 €, Puffer 20 %, also Zielpreis 80 €. Der Puffer fängt Fehler in den Annahmen ab. Es ist eine Schätzung, keine Kursprognose und kein Kursziel von Analysten.
[Mehr dazu](#zielpreis)

<a id="begriff-wert-je-aktie"></a>
**Wert je Aktie.** Was eine einzelne Aktie nach der eigenen Rechnung wert sein könnte, mit den Annahmen des jeweiligen Szenarios. Dafür wird der Wert der ganzen Firma nach Abzug der Schulden auf die Aktien verteilt. Es ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#dcf)

<a id="begriff-terminalwert"></a>
**Terminalwertanteil.** Wie viel vom Modellwert der Firma aus der fernen Zukunft stammt, also aus der Zeit nach den fünf geplanten Jahren. Je höher der Anteil, desto mehr hängt das Ergebnis an Annahmen, die sich schwer prüfen lassen. Ab 75 % weist die Seite darauf hin. Der Modellwert ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#dcf)

<a id="begriff-matrix"></a>
**Matrix aus Abschlag und Trend.** Vier Felder, die zwei Fragen verbinden. Die Zeilen: Ist im mittleren Szenario der Sicherheitsabschlag erreicht, liegt der Kurs also höchstens beim Zielpreis? Die Spalten: Liegt der letzte Schlusskurs über seinem Durchschnitt der letzten 200 Handelstage oder nicht? Die Zuordnung beruht auf einer Schätzung und ist weder Kursprognose noch Empfehlung.
[Mehr dazu](#matrix)

<a id="begriff-rechenweg"></a>
**Rechenweg.** Zeigt Schritt für Schritt, wie aus den eigenen Annahmen der Wert je Aktie entsteht: erst die fünf geplanten Jahre, dann die Zeit danach, dann Schulden und Bargeld, zuletzt die Zahl der Aktien. Künftige Beträge werden abgezinst, weil Geld in ferner Zukunft heute weniger wert ist. Das Ergebnis ist eine Schätzung und keine Kursprognose.
[Mehr dazu](#dcf)

<a id="begriff-sensitivitaet"></a>
**Sensitivität (WACC und Wachstum).** Zeigt, wie sich der Wert je Aktie ändert, wenn zwei Annahmen anders ausfallen. WACC ist die Verzinsung, die Geldgeber verlangen: Ein höherer WACC senkt in der Regel den Wert. Das Wachstum sagt, wie stark die Firma nach den fünf geplanten Jahren noch jedes Jahr zulegt. Schon kleine Änderungen verschieben die Schätzung oft deutlich, eine Kursprognose ist sie nicht.
[Mehr dazu](#szenarien)

<a id="konventionen"></a>
## Konventionen

Alle Kennzahlen entstehen in reinen Python-Modulen ohne Oberfläche und ohne Systemuhr. Sie rechnen mit `Decimal` statt mit Gleitkommazahlen und geben für fehlende Werte „n. v.“ mit einem festen Grundcode aus, nie eine stille Null.

**Verweise auf den Code.** Ein Verweis wie [price_periods.py](price_periods.py#price_period_returns) nennt Datei und Zeile in `src/portfolio_dashboard/` und führt auf GitHub zu dieser Zeile im Zweig `main`. Das Dashboard bestimmt die Zeile beim Anzeigen aus dem laufenden Code. Läuft ein anderer Stand als `main`, etwa ein lokaler Zweig, kann die Zeile auf GitHub abweichen.

**Datenbasis.**

- Alle angezeigten Werte werden vom [Pi-Backend](../../docs/PI_BACKEND.md) vorab berechnet, als Snapshot nach Cloudflare R2 veröffentlicht und zum jeweils angezeigten Datenstand dargestellt. Die App selbst ruft weder das Sheet noch Kursanbieter ab (Ausnahme ohne Netzabruf: ungespeicherte Entwürfe im DCF-Editor und die Überlagerung frei gewählter Vergleichsfirmen aus gespeicherten Vergleichsdaten).
- Positionen, Stückzahlen und Einstände liest `parse_sheet_rows` im Backend aus dem Google Sheet ([sheet_parser.py](sheet_parser.py#parse_sheet_rows)). Der Demo-Modus ersetzt sie durch den mitgelieferten synthetischen Snapshot.
- Kurse und Tageshistorien liefert Yahoo über `yfinance` im `YFinanceProvider` ([market_data.py](market_data.py#YFinanceProvider)). Der `QuoteCache` hält sie zwischen den Abrufen ([quote_cache.py](quote_cache.py#QuoteCache)).
- Ein Tagespunkt `HistoryPoint` enthält nur Sitzungsdatum, Schlusskurs und Split-Faktor ([market_data.py](market_data.py#HistoryPoint)). Die Kurse sind splitbereinigt, aber nicht um Dividenden bereinigt ([market_data.py](market_data.py#AdjustmentBasis)). Hoch, Tief und Volumen gehen in keine Depot-Kennzahl ein.
- Reguläre Handelstage je Börse beschreibt ein `SessionCalendar` aus der Bibliothek `exchange_calendars` ([price_periods.py](price_periods.py#SessionCalendar)). Feiertage zählen so nicht als fehlende Daten.
- Ein Aktualisierungslauf bündelt alle Ergebnisse im `DashboardBundle` und tauscht es als Ganzes aus ([refresh.py](refresh.py#DashboardBundle)). Tabelle, Kacheln und Details zeigen deshalb immer denselben Stand.

**Notation.**

| Symbol | Bedeutung |
| --- | --- |
| P\_t | Schlusskurs der regulären Sitzung t in Handelswährung |
| P\_0 | aktueller Kurs: während der Sitzung der laufende Kurs, sonst der letzte Schluss |
| P\_ref | Referenzschlusskurs am oder vor dem Zieldatum |
| n | Fensterlänge in Handelstagen |
| r | Veränderung in Prozentpunkten (20 bedeutet 20 %) |

Die Grundformel fast aller Kursveränderungen lautet:

$$
r = 100 \cdot \left( \frac{P_0}{P_{\mathrm{ref}}} - 1 \right)
$$

**Fehlende Werte.** Die Anzeige „n. v.“ steht in `NOT_AVAILABLE` ([treemap.py](treemap.py#NOT_AVAILABLE)). Jeder Rechenweg liefert dazu einen stabilen Code wie `insufficient_history`, `unexpected_gap` oder `stale_quote`. Feste Tabellen übersetzen die Codes in deutsche Texte ([treemap.py](treemap.py#_PERIOD_REASON_LABELS), [treemap.py](treemap.py#_TECH_REASON_LABELS)).

<a id="markt-und-makro"></a>
## 1 Markt und Makro

Die Ansicht **Märkte** erscheint nach dem Login und im lokalen Modus, nicht in der Demo. Sie ordnet den Handelstag ein, bevor das Depot ins Spiel kommt: Welche Börsen offen sind, wie breit der Markt steigt, wo Indizes und Sektoren stehen und welche Termine anstehen. Die Marktdaten lädt das Pi-Backend aus öffentlichen Quellen (Kurse von Yahoo Finance, Termine zusätzlich aus einer gepflegten Liste) und stellt sie über den Snapshot bereit.

<a id="boersenuhr"></a>
### 1.1 Börsenuhr

**Definition.** Die Börsenuhr zeigt für Tokio, Hongkong, Frankfurt, London und New York den Status „offen“, „Mittagspause“, „geschlossen“ oder „unbekannt“. Grundlage sind Ortszeit und Handelskalender des jeweiligen Platzes.

**Regel.** Eine Börse ist offen, wenn der Ortstag d eine reguläre Sitzung im Kalender S ist und die Ortszeit τ innerhalb der Handelszeit liegt. Tokio und Hongkong haben zusätzlich eine Mittagspause. Deckt der Kalender den Tag nicht ab, lautet der Status „unbekannt“.

$$
\text{offen} \iff d \in S \;\wedge\; t_{\text{open}} \le \tau < t_{\text{close}}
$$

**Umsetzung.**

- `market_clock` prüft die Regel je Platz ohne Datenabruf ([market_overview.py](market_overview.py#market_clock)).
- Plätze und Zeitzonen stehen in `CLOCK` ([market_overview.py](market_overview.py#CLOCK)), die Kalender liefert `market_calendars` ([market_overview.py](market_overview.py#market_calendars)).
- `_render_clock` zeichnet die farbigen Statuspunkte ([start_view.py](start_view.py#_render_clock)).

<a id="marktbreite"></a>
### 1.2 Marktbreite

**Definition.** Die Marktbreite zählt, wie viele Werte einer Gruppe im gewählten Zeitraum gestiegen oder gefallen sind. Anders als ein gewichteter Index zeigt sie, ob ein Anstieg von vielen Werten getragen wird oder nur von wenigen großen.

**Formel.** Mit r\_i als Veränderung des Werts i gilt:

$$
N_{+} = \#\{\, i : r_i > 0 \,\}, \qquad N_{-} = \#\{\, i : r_i < 0 \,\}
$$

Werte ohne Kurs zählen weder zu N₊ noch zu N₋. Daneben stehen der stärkste und der schwächste Wert, also das Maximum und das Minimum der r\_i.

**Umsetzung.** `breadth` zählt und bestimmt die Extreme ([market_overview.py](market_overview.py#breadth)). `_render_breadth` zeigt „Im Plus: N₊ von N“ ([start_view.py](start_view.py#_render_breadth)).

<a id="weltindizes"></a>
### 1.3 Weltindizes, Sektor-ETFs und Anlageklassen

**Definition.** Die Übersicht verfolgt 15 Weltindizes in Europa, Amerika und Asien sowie 11 US-Sektoren über die Select-Sector-SPDR-ETFs. Hinzu kommen 19 europäische Sektoren über die iShares-STOXX-Europe-600-Sektor-ETFs und EUR/USD, Gold, Brent und Bitcoin. Die Sektor-ETFs ersetzen Sektorindizes, die Yahoo nicht verlässlich führt.

**Formel.** Indizes und ETFs nutzen die Kursperioden aus [Kapitel 2.1](#kursperioden). Devisen, Rohstoffe und Krypto handeln rund um die Uhr. „Heute“ vergleicht für sie mit dem von Yahoo in derselben Kursantwort genannten Vortagesschluss (`regularMarketPreviousClose`), ohne Referenzdatum. Im Nacht- und Volllauf ersetzt ein Kurs desselben lokalen Tags den Schlusskurs des letzten Tagesbalkens, sodass Kurs und alle vier Zeiträume denselben Stand beschreiben. Fehlt ein nutzbarer Kurs oder Vortagesschluss oder liegen Kurs und letzter Balken an verschiedenen Tagen, zeigt „Heute“ „n. v.“ (`missing_reference_close`) ohne Rückgriff auf den vorigen Tagesbalken. Euro Stoxx 50 und STOXX Europe 600 vergleichen „Heute“ weiter mit dem vorherigen Tagesbalken, weil deren Tagesbalken bei Yahoo keinem Börsenkalender folgen. Woche, Monat und Jahr vergleichen mit dem letzten Tagesschluss am oder vor demselben Zieldatum wie in Kapitel 2.1:

$$
r = 100 \cdot \left( \frac{P_{\text{letzter}}}{P_{\text{ref}}} - 1 \right), \qquad P_{\text{ref}} = \text{letzter Tagesschluss am oder vor dem Ziel}
$$

Reichen die Tagesschlüsse nicht bis zum Ziel zurück, gibt es für den Zeitraum keinen Wert.

**Darstellung.** Eine Treemap zeigt gleich große Kacheln je Region oder Sektor, die Farbe ist die Periodenrendite (Farbskala in [Kapitel 2.2](#treemap)). Darunter stehen Kacheln für DAX, S&P 500, Devisen, Rohstoffe und Bitcoin mit Kurs, Veränderung und Kurve. Die Kurve läuft vom Schlusskurs am Vergleichstag bis zum aktuellen Kurs, sodass Prozentwert und Kurve zusammenpassen. Ein Klick auf eine Indexkachel oder die Auswahl „Index öffnen“ unter der Treemap öffnet die Mitglieder des Index ([Kapitel 1.4](#indexdetail)).

**Umsetzung.**

- Geprüfte Symbole: `WORLD_INDICES` ([market_overview.py](market_overview.py#WORLD_INDICES)), `US_SECTORS` ([market_overview.py](market_overview.py#US_SECTORS)), `EUROPE_SECTORS` ([market_overview.py](market_overview.py#EUROPE_SECTORS)), `ASSETS` ([market_overview.py](market_overview.py#ASSETS)).
- `_fetch` lädt Historie und Kurs je Symbol und verwirft Antworten mit falscher Zeitzone ([market_overview.py](market_overview.py#_fetch)); `previous_close` liest den Vortagesschluss der geprüften Antwort ([backend/live_data.py](backend/live_data.py#previous_close)). `load_quotes` ruft bis zu acht Symbole parallel ab ([market_overview.py](market_overview.py#load_quotes)).
- `_close_period` rechnet Woche, Monat und Jahr der rund um die Uhr gehandelten Märkte und der beiden STOXX-Indizes ([market_overview.py](market_overview.py#_close_period)), `_last_year` kürzt die Tagesschlüsse auf ein Jahr ab dem Jahresvergleichskurs ([market_overview.py](market_overview.py#_last_year)).
- `build_market_figure` baut die Treemap ([start_view.py](start_view.py#build_market_figure)), `_render_trend_tile` die Kacheln ([start_view.py](start_view.py#_render_trend_tile)) und `_period_curve` deren Kurve vom Vergleichskurs bis zum aktuellen Kurs ([start_view.py](start_view.py#_period_curve)).

<a id="indexdetail"></a>
### 1.4 Indexdetail in Märkte

**Definition.** Für jeden Weltindex mit fester Mitgliederliste, etwa DAX, MDAX, Euro Stoxx 50, S&P 500, Nasdaq 100, Dow Jones, Hang Seng und Nikkei 225, zeigt Märkte die bis zu 50 größten Mitglieder. Dazu gehören der Indexstand mit Veränderung und Einjahreskurve, vier Kennzahlen, eine Treemap und eine vollständige Tabelle. Die Mitglieder stehen in `index_members.csv`; die Index-Blätter im Google Sheet werden nicht gelesen.

**Formel.** Die Kachelfläche ist der Anteil an der Summe der verfügbaren Marktkapitalisierungen MC:

$$
w_i = \frac{MC_i}{\sum_j MC_j}
$$

Das sind Unternehmensgrößen, keine offiziellen Indexgewichte mit Streubesitzfaktor. Haben die Mitglieder verschiedene Kapitalisierungswährungen, wird nichts addiert und alle Kacheln sind gleich groß.

**Kennzahlen.** Summe der Marktkapitalisierung, größter Gewinner und größter Verlierer der Periode sowie die Zahl der Unternehmen mit Kursentwicklung.

**Umsetzung.**

- `IndexBundle.total_cap` summiert nur bei einheitlicher Währung ([indices.py](indices.py#IndexBundle.total_cap)).
- `IndexMarketData.fetch` prüft je Mitglied Symbol, Wertpapierart, Währung, Börse und Zeitzone, bevor ein Kurs zählt ([indices.py](indices.py#IndexMarketData.fetch)).
- `build_figure` gewichtet die Treemap ([index_detail.py](index_detail.py#build_figure)), `table_rows` baut die Tabelle mit Anteil in Prozent ([index_detail.py](index_detail.py#table_rows)), `render_bundle` die vier Kennzahlen ([index_detail.py](index_detail.py#render_bundle)).
- `render_index_level` zeigt Indexstand, Veränderung im gewählten Zeitraum und Einjahreskurve aus den Weltindex-Kursen von Kapitel 1.3 ([start_view.py](start_view.py#render_index_level)); fehlt der Kurs, entfällt nur diese Kachel. In Märkte führt ein Klick auf eine Indexkachel oder die Auswahl „Index öffnen“ zu den 50 größten Mitgliedern aus `index_members` mit Stand 14.11.2026 ([index_members.py](index_members.py#members)); die Auswahl „Index“ im Detail wechselt den Index, der URL-Parameter `index` hält die Ansicht ([start_view.py](start_view.py#_pick_index)).

<a id="wirtschaftskalender"></a>
### 1.5 Wirtschaftskalender

**Definition.** Der Kalender zeigt die nächsten marktbewegenden Veröffentlichungen für USA und Europa in Berliner Zeit, mit Vorwert und ohne Prognosen. Er verfolgt 18 Terminarten in den Gruppen Zinsen, Inflation, Arbeitsmarkt und Konjunktur, etwa Fed- und EZB-Entscheid, CPI, Arbeitsmarktbericht, BIP, ISM und ZEW.

**Regeln.**

- Das Fenster reicht 28 Tage voraus. Der nächste Fed- und der nächste EZB-Entscheid erscheinen immer, auch wenn sie später liegen.
- Der Rückblick zeigt Veröffentlichungen der letzten 7 Tage mit tatsächlichem Wert.
- Zwei Quellen werden zusammengeführt: eine gepflegte Liste bis Ende 2027 und der Yahoo-Kalender für rund 4 Wochen. Je Terminart und Berliner Kalendertag bleibt ein Eintrag, die Uhrzeit kommt aus der Liste, die Werte von Yahoo.

**Umsetzung.**

- `EVENT_TYPES` beschreibt die Terminarten mit Region, Gruppe und Einheit ([economic_calendar.py](economic_calendar.py#EVENT_TYPES)).
- `merge_events` führt die Quellen zusammen ([economic_calendar.py](economic_calendar.py#merge_events)), `upcoming` wählt die kommenden Termine ([economic_calendar.py](economic_calendar.py#upcoming)), `last_released` die veröffentlichten ([economic_calendar.py](economic_calendar.py#last_released)).
- `list_ends` warnt, wenn die gepflegte Liste in weniger als 60 Tagen endet ([economic_calendar.py](economic_calendar.py#list_ends)). `_render_events` zeigt beide Spalten ([start_view.py](start_view.py#_render_events)).

<a id="marktstimmung"></a>
### 1.6 Marktstimmung

**Definition.** Sechs marktweite Kennzahlen zeigen am Ende von Märkte in der Web-App, wie angespannt oder gelassen die Börsen sind: der Fear & Greed Index (USA, 0 bis 100), der VIX (erwartete Schwankung des S&P 500), der VDAX-NEW (erwartete Schwankung des DAX), der High-Yield-Spread (USA, Zinsaufschlag schwacher Schuldner in Prozent) und der Stressindex CISS der EZB, getrennt für den Euroraum und die USA (0 bis 1). Sie beschreiben die Stimmung und sind kein Signal zum Handeln. Es gibt keinen Gesamtwert.

**Regel.** Fear & Greed und VDAX-NEW werden nur von Hand erfasst. VIX und High-Yield-Spread kommen von FRED, sobald die Reihe freigegeben ist, sonst ebenfalls von Hand. Der Stressindex kommt ohne Freigabe von der EZB und steht mit drei Nachkommastellen da. Ein Wert gilt bis zum vierten Kalendertag nach seiner Beobachtung als aktuell, danach als veraltet; beim Stressindex bis zum 14. Tag, weil die EZB seine Tageswerte meist nur einmal je Woche veröffentlicht. Ohne Wert steht „n. v.“ mit Grund, nie 0.

**Umsetzung.** `CATALOG` nennt die sechs Kennzahlen mit Einheit und Quelle ([market_sentiment.py](market_sentiment.py#CATALOG)), `evaluate_status` bestimmt den Status ([market_sentiment.py](market_sentiment.py#evaluate_status)), `_market_sentiment` baut die Karten ([web/views/markets.py](web/views/markets.py#_market_sentiment)).

<a id="kursentwicklung"></a>
## 2 Kursentwicklung

Depot und Watchlist messen die reine Kursveränderung in Handelswährung über vier Zeiträume. Die Treemap zeigt dabei Größe und Richtung jeder Position auf einen Blick.

<a id="kursperioden"></a>
### 2.1 Kursperioden

**Definition.** Die Kursrendite eines Zeitraums ist die Veränderung des aktuellen Kurses gegenüber einem Referenzschlusskurs. Sie enthält keine Dividenden und keine Währungsumrechnung. Das Dashboard kennt die Zeiträume Heute, Woche, Monat und Jahr.

**Formel.**

$$
r = 100 \cdot \left( \frac{P_0}{P_{\mathrm{ref}}} - 1 \right), \qquad P_{\mathrm{ref}} = P_{t^*}, \quad t^* = \max\{\, t \in S : t \le \text{Ziel} \,\}
$$

**Zieldatum je Zeitraum.**

| Zeitraum | Ziel ausgehend vom aktuellen Sitzungstag | Referenzkurs |
| --- | --- | --- |
| Heute | vorherige reguläre Sitzung | deren Schlusskurs |
| Woche | 7 Kalendertage zurück | letzter Schluss am oder vor dem Ziel |
| Monat | 1 Kalendermonat zurück, Monatsende gekappt | letzter Schluss am oder vor dem Ziel |
| Jahr | 12 Kalendermonate zurück, 29.02. wird 28.02. | letzter Schluss am oder vor dem Ziel |

**Datenqualität.** P₀ ist während der Sitzung der laufende Kurs, sonst der Schluss der letzten abgeschlossenen Sitzung. Ein Kurs aus einer früheren Sitzung gilt nicht als laufend (`stale_quote`): dann ist nur „Heute“ „n. v.“, während Woche, Monat und Jahr wie vor der Eröffnung ab dem letzten abgeschlossenen Schlusskurs rechnen (fehlt dieser, `missing_current_close`). Fehlen vor dem Ziel mehr als zwei erwartete Sitzungen in Folge, lautet das Ergebnis „n. v.“ (`unexpected_gap`).

**Umsetzung.**

- `price_period_returns` berechnet alle vier Zeiträume in einem Durchgang ([price_periods.py](price_periods.py#price_period_returns)). Die Formel steht in der inneren Funktion `result` von `_period` ([price_periods.py](price_periods.py#_period.result)).
- `_target` und `shift_months` bestimmen das Zieldatum ([price_periods.py](price_periods.py#_target), [price_periods.py](price_periods.py#shift_months)).
- `reference_close_at_or_before` sucht den Referenzschluss mit höchstens `MAX_MISSING_SESSIONS = 2` Lücken ([price_periods.py](price_periods.py#reference_close_at_or_before), [price_periods.py](price_periods.py#MAX_MISSING_SESSIONS)).
- `_live_quote` prüft, ob der laufende Kurs aus der heutigen Sitzung stammt ([price_periods.py](price_periods.py#_live_quote)).
- `_listing_period_results` verbindet Kurs, Historie und Kalender einer Position ([refresh.py](refresh.py#_listing_period_results)).

<a id="treemap"></a>
### 2.2 Depot-Treemap und Watchlist-Heatmap

**Definition.** Eine Treemap teilt eine Fläche in Rechtecke, deren Größe proportional zu einem Gewicht ist. Im Depot ist das Gewicht der EUR-Wert einer geprüften Instrumentgruppe, die Farbe die Entwicklung des gewählten Zeitraums. Die Watchlist hat keine Positionswerte und zeigt deshalb gleich große Kacheln.

**Fläche.** Nur Gruppen mit positivem EUR-Wert V erhalten eine Kachel:

$$
a_i = A \cdot \frac{V_i}{\sum_j V_j}
$$

**Farbskala.** Die Skala ist symmetrisch um 0 %. Ihre Grenze s ist der größte sichtbare Betrag, mindestens 1 % und höchstens 50 %:

$$
s = \min\!\left( \max\!\left( \max_i |r_i| ,\, 1 \right),\, 50 \right)
$$

Jede Kachel liegt an der Position x auf der Skala. Ihre Farbe mischt Neutralgrau mit Grün oder Rot im Verhältnis |x|:

$$
x_i = \max\!\left( -1,\, \min\!\left( 1,\, \frac{r_i}{s} \right) \right), \qquad c_i = c_{\text{grau}} + |x_i| \cdot \left( c_{\pm} - c_{\text{grau}} \right)
$$

Die Farbe wird bei 50 % gekappt, die Beschriftung zeigt immer den ungekürzten Wert. Fehlt die Kennzahl, bleibt die Fläche erhalten und die Kachel ist dunkelgrau.

**Barrierefreiheit.** Weiße Schrift erreicht auf allen Skalenfarben das Kontrastverhältnis K ≥ 4,5 : 1 nach WCAG 2.1 (Stufe AA). K folgt aus der relativen Leuchtdichte L der linearisierten Farbkanäle:

$$
L = 0{,}2126\,R + 0{,}7152\,G + 0{,}0722\,B, \qquad K = \frac{L_{\text{hell}} + 0{,}05}{L_{\text{dunkel}} + 0{,}05}
$$

**Umsetzung.**

- `build_treemap` baut je Gruppe eine Kachel mit Fläche, Farbe, Beschriftung und Tooltip ([treemap.py](treemap.py#build_treemap)).
- `color_scale` bestimmt s ([treemap_colors.py](treemap_colors.py#color_scale)), `color_for` mischt die Farbe ([treemap_colors.py](treemap_colors.py#color_for)). Die Grenzen und RGB-Werte stehen in [treemap_colors.py](treemap_colors.py#COLOR_CAP_PERCENT).
- `contrast_ratio` und `_relative_luminance` setzen WCAG 2.1 um ([treemap_colors.py](treemap_colors.py#contrast_ratio), [treemap_colors.py](treemap_colors.py#_relative_luminance)).
- `build_watchlist_treemap` gibt jeder Watchlist-Zeile dasselbe Gewicht ([watchlist_view.py](watchlist_view.py#build_watchlist_treemap)). `treemap_figure` zeichnet beide mit Plotly ([ui.py](ui.py#treemap_figure)).

<a id="watchlist-filter"></a>
**Filter „Unter Druck, nicht im Depot“.** Nur in der Web-App lässt sich die Watchlist auf Werte einschränken, die mindestens 20 % unter ihrem 52-Wochen-Hoch liegen, ein negatives Kursmomentum 12–1 haben und nicht im Depot sind. Beide Werte müssen vorhanden sein; die Seite nennt, bei wie vielen Einträgen sie fehlen. „Im Depot“ heißt: Die ISIN aus der optionalen Watchlist-Spalte `ISIN` wird gehalten, oder das Yahoo-Symbol der Zeile steht in `Instrumente` bei einer gehaltenen ISIN. Name und Kürzel zählen nicht. Ohne ISIN in der Zeile wird ein gehaltenes Papier mit anderem Symbol nicht erkannt; ADR und Originalaktie haben verschiedene ISINs und gelten als verschiedene Papiere. Die Spalten „Korrelation Depot 49 W“ und „Korrelation Depot 25 W“ vergleichen die Wochenrenditen des Werts in EUR mit denen des Depots mit heutigen Gewichten ([Kapitel 3.4](#depotrisiko)). Filter und Korrelation sind Rechenregeln, keine Empfehlung.

Umsetzung: `is_candidate` ([watchlist_view.py](watchlist_view.py#is_candidate)), `held_identifiers` ([backend/watchlist_risk.py](backend/watchlist_risk.py#held_identifiers)) und `correlations` ([portfolio_risk.py](portfolio_risk.py#correlations)).

<a id="kennzahlen"></a>
### 2.3 Kennzahlen

**Definition.** Die Kopfzeile fasst den gewählten Zeitraum in vier Werten zusammen. Alle Anteile nennen ihre Bezugsmenge, damit fehlende Kurse sichtbar bleiben.

| Kennzahl | Depot | Watchlist |
| --- | --- | --- |
| Umfang | bewerteter Depotwert in EUR, aktive Positionen | beobachtete Werte |
| Abdeckung | x von y Positionen bewertet | x von y Werten mit Kennzahl, Sheet-Ersatzwerte gesondert |
| Größter Gewinner | höchstes r > 0; bei Gleichstand der höhere EUR-Wert | höchstes r > 0; bei Gleichstand der Name |
| Größter Verlierer | niedrigstes r < 0 | niedrigstes r < 0 |

**Umsetzung.** `build_kpis` rechnet die Depot-Kennzahlen aus dem ungefilterten Bestand ([treemap.py](treemap.py#build_kpis)). Das Gegenstück für die Watchlist steht in [watchlist_view.py](watchlist_view.py#build_kpis).

<a id="depot-und-rendite"></a>
## 3 Depot und Rendite

Das Depot wird in EUR bewertet und gewichtet. Die Rendite seit Kauf vergleicht diesen Wert mit dem bestätigten Einstand. Beide Rechnungen sind exakt und erfinden weder Kurs noch Wechselkurs noch Einstand. [Gesamtergebnis](#gesamtergebnis) und [Depotrisiko](#depotrisiko) zeigt die Web-App unter Depot › Rendite und Risiko.

<a id="eur-bewertung"></a>
### 3.1 EUR-Bewertung und Gewichtung

**Definition.** Der EUR-Wert einer aktiven Long-Position ist Stückzahl mal Kurs, umgerechnet in Euro. Nur positive Stückzahlen gelten als aktiv. Positionen mit derselben geprüften Instrumentidentität bilden eine Gruppe, die als eine Kachel erscheint.

**Formel.** Mit Stückzahl q, Kurs P, Einheitenfaktor k und Wechselkurs FX gilt:

$$
V = q \cdot P \cdot k \cdot FX_{\text{Währung} \to \text{EUR}}, \qquad w_i = \frac{V_i}{\sum_j V_j}
$$

Der Faktor k rechnet Untereinheiten um, etwa britische Pence in Pfund mit k = 0,01. Das Gewicht w gilt nur für bewertete Positionen und ist undefiniert, wenn die Summe null ist.

**Regeln.**

- Ein Fremdwährungskurs braucht einen Wechselkurs genau in Richtung Währung → EUR. Eine Umkehrung des Gegenkurses findet nicht statt.
- Fehlt eine Eingabe, steht statt einer Zahl ein Status wie `MISSING_FX`, `FX_DIRECTION_MISMATCH` oder `INACTIVE`.
- Die Abdeckung ist eine Zählquote: bewertete Zeilen geteilt durch aktive Zeilen. Sie sagt nichts über den Wertanteil der fehlenden Positionen.
- Produkte und Summen laufen mit so hoher Decimal-Genauigkeit, dass nichts gerundet wird. Ein nicht darstellbares Ergebnis löst einen Fehler aus statt einer stillen Rundung.

**Umsetzung.**

- `value_position` bewertet eine Position ([valuations.py](valuations.py#value_position)). Die Faktoren q, P und k stehen in [valuations.py](valuations.py#_value_position.factors), die Einheit k in `QuoteUnit` ([models.py](models.py#QuoteUnit)).
- `value_portfolio` summiert und gewichtet ([valuations.py](valuations.py#value_portfolio)), das Gewicht w rechnet die innere Funktion `weight` ([valuations.py](valuations.py#value_portfolio.weight)).
- Exakte Arithmetik: `_total` ([valuations.py](valuations.py#_total)), `_product` ([valuations.py](valuations.py#_product)), `_fraction` ([valuations.py](valuations.py#_fraction)). Die Abdeckung steht in `coverage_fraction` ([valuations.py](valuations.py#PortfolioValuation.coverage_fraction)).
- `group_positions` bildet die Gruppen aus geprüften Listings ([instruments.py](instruments.py#group_positions)).

<a id="rendite-seit-kauf"></a>
### 3.2 Rendite seit Kauf

**Definition.** Die Rendite seit Kauf ist der unrealisierte Gewinn oder Verlust einer aktiven Position gegenüber ihrem verbleibenden, bestätigten EUR-Einstand. Dividenden, realisierte Verkäufe, Steuern und Gebühren fließen nicht ein.

**Formel.** Mit EUR-Wert V und Einstand C gilt je Position:

$$
G = V - C, \qquad r = 100 \cdot \frac{G}{C} = 100 \cdot \left( \frac{V}{C} - 1 \right)
$$

Für eine Gruppe oder das ganze Depot werden Werte und Einstände der geeigneten Positionen getrennt summiert:

$$
r_{\text{Depot}} = 100 \cdot \frac{\sum_i V_i - \sum_i C_i}{\sum_i C_i}
$$

**Einordnung.** Die Kennzahl ist eine einfache Haltedauerrendite. Sie ist weder annualisiert noch zeit- oder geldgewichtet und berücksichtigt keine Kaufzeitpunkte. Zwei Positionen mit gleichem r können deshalb sehr verschieden lange gehalten worden sein.

**Regeln.**

- Der Einstand muss bestätigt und positiv sein. Sonst lautet der Status `MISSING_COST`, `INVALID_COST`, `UNVERIFIED_COST` oder `NONPOSITIVE_COST`.
- Ein beobachteter Wert von null ergibt −100 %.
- Eine Gruppe erhält nur dann einen Prozentwert, wenn alle aktiven Mitglieder geeignet sind. Die Depotsumme rechnet über alle geeigneten Positionen.
- Erst wird subtrahiert, dann geteilt, dann mit 100 multipliziert. So bleiben kleine Gewinne exakt.

**Umsetzung.**

- `personal_return` prüft Status und Einstand und rechnet G und r ([returns.py](returns.py#personal_return)), mit `_gain` ([returns.py](returns.py#_gain)) und `_percent` ([returns.py](returns.py#_percent)).
- `_aggregate` summiert Gruppen und Depot ([returns.py](returns.py#_aggregate)), `portfolio_returns` führt alles zusammen ([returns.py](returns.py#portfolio_returns)).
- `personal_performances` liefert die Werte für die Ansicht „Seit Kauf“ ([treemap.py](treemap.py#personal_performances)).

<a id="gesamtergebnis"></a>
### 3.3 Gesamtergebnis und ETF-Vergleich

**Definition.** Das Gesamtergebnis ist, was das Depot über alle Käufe, Verkäufe und Verluste gebracht hat: der Wert heute minus die Nettokäufe. Anders als die Rendite seit Kauf zählt es verkaufte Positionen mit.

**Formel.** Mit dem Wert V, den Käufen und Sparplänen K (mit Gebühren, dazu Einbuchungen ohne Bezug mit ihrem Betrag) und den Verkaufserlösen S gilt:

$$
G = V - (K - S)
$$

Realisiert ist das FIFO-Ergebnis der abgegebenen Stücke, offen der Wert minus Einstand der gehaltenen. Zusammen ergeben sie G.

**Geldgewichtete Rendite pro Jahr.** Sie berücksichtigt, wann wie viel Geld floss (XIRR). Mit den Zahlungen C (Käufe negativ, Verkäufe und der Wert heute positiv) und den Tagen d seit der ersten Zahlung ist sie die Rate x, für die gilt:

$$
\sum_i \frac{C_i}{(1 + x)^{d_i / 365}} = 0
$$

Unter einem Jahr Historie oder ohne eindeutige Lösung steht „n. v.“.

**Zeitgewichtete Rendite.** Sie zeigt die Auswahl der Werte, unabhängig davon, wann Geld floss. Jeder Tag zählt mit seinem Faktor f aus dem Wert V, den Verkäufen S, den geschätzten Dividenden D, dem Vortageswert und den Käufen K:

$$
f_t = \frac{V_t + S_t + D_t}{V_{t-1} + K_t}, \qquad r_{\text{zeit}} = 100 \cdot (f_1 \cdot f_2 \cdot \dots \cdot f_n - 1)
$$

Ein Tag ohne Kapital zählt als 1. Die Zahl reagiert stark auf Tage mit wenig Kapital.

**ETF-Vergleich.** Jeder Nettokauf eines Tages kauft Anteile zum Schlusskurs, ein Nettoverkauf verkauft welche. Verglichen wird mit fünf thesaurierenden ETFs in Euro: MSCI World (`EUNL.DE`), FTSE All-World (`VWCE.DE`), S&P 500 (`SXR8.DE`), Nasdaq 100 (`SXRV.DE`) und DAX (`EXS1.DE`). Ein Vorsprung in Euro hängt am Zeitpunkt der Käufe, deshalb steht die zeitgewichtete Rendite daneben.

**Varianten.** Die Hauptzahlen sind vor Steuern und ohne Dividenden. Daneben stehen das Ergebnis nach den gebuchten Steuern der Verkäufe und mit geschätzten Dividenden (vor dem Ex-Tag gehaltene Stücke mal Bruttodividende in Euro).

**Starttag.** Ohne gesetzten Starttag (`PORTFOLIO_PERFORMANCE_START`) zählt das Depot ab der ersten Buchung. Ist ein Starttag gesetzt, bleiben frühere Käufe und Verkäufe unberücksichtigt; jede offene Position aus der Zeit davor beginnt am Starttag als Anfangsbestand zum letzten Schlusskurs in Euro vor dem Starttag, und ein bereits gestarteter, noch nicht eingetroffener Übertrag behält diesen Anfangswert ohne Zahlungsfluss.

**Regeln.**

- Abgelehnte oder widersprüchliche Journalzeilen machen alle Ergebnisse „n. v.“, ebenso ein Split während der Haltedauer. Eine Teilsumme gibt es nie.
- Kurse kommen aus dem geprüften EUR-Listing, sonst aus dem geprüften US-Listing, geteilt durch EUR/USD, sonst werden sie linear zwischen den eigenen Handelskursen geschätzt. Geschätzte Werte nennt die Seite.
- Berechnet wird im nächtlichen Lauf; eine vollständige Aktualisierung lädt nur fehlende Kursreihen nach und erneuert das Ergebnis. Live-Kurse ändern das Ergebnis nicht.
- Ein durchgerechnetes Beispiel steht in [docs/DEPOT_PERFORMANCE.md](../../docs/DEPOT_PERFORMANCE.md).

**Umsetzung.**

- `build_performance` rechnet alle Zahlen ([performance.py](performance.py#build_performance)), `xirr` die geldgewichtete Rendite ([performance.py](performance.py#xirr)), `_time_weighted` die zeitgewichtete ([performance.py](performance.py#_time_weighted)) und `_comparison` die ETF-Nachbildung ([performance.py](performance.py#_comparison)).
- Kursreihen laden und lesen `refresh_performance_prices` und `load_performance_prices` ([backend/performance_prices.py](backend/performance_prices.py#load_performance_prices)).
- Den Lauf speichert `refresh_depot_performance` ([backend/depot_performance.py](backend/depot_performance.py#refresh_depot_performance)), die Seite baut `performance_view` ([web/views/depot_performance.py](web/views/depot_performance.py#performance_view)).

<a id="depotrisiko"></a>
### 3.4 Depotrisiko

**Definition.** Das Depotrisiko zeigt, worin sich das Geld ballt, was Hebelprodukte und Rückschläge kosten können und wie stark das Depot schwankt. Alle Zahlen sind lineare Näherungen mit den heutigen Gewichten und keine Anlageberatung.

**Formel.** Das Kursrisiko E eines Hebelprodukts folgt aus Stückzahl n, Kaufkurs P, Hebel H beim Kauf und dem Basiswert U beim Kauf und jetzt, beides in Euro. Bei einem Short-Produkt ist E negativ:

$$
E = n \cdot P \cdot H \cdot \frac{U_{\text{jetzt}}}{U_{\text{Kauf}}}
$$

Die Eingaben stehen im optionalen Blatt `Derivate`. E ist eine Näherung, nie ein Preis des Produkts.

**Klumpen.** Je Basiswert zählen Aktien und Kursrisiko zusammen, je Kategorie ebenso; die Anteile beziehen sich auf den Depotwert. Weil bei Hebelprodukten das Kursrisiko statt des Werts zählt, ergeben sie zusammen dann nicht 100 %.

**Rückschläge.** Fünf Fälle, jeder für sich: die zwei größten Basiswerte fallen um 20 %; die Kategorie mit dem größten Verlust fällt um 25 %; die schwankungsstärkste Position verliert die Hälfte ihres Werts; der Basiswert mit dem größten Kursrisiko aus Hebelprodukten fällt um 20 %; alle Hebelprodukte werden wertlos. Ein Long-Produkt verliert höchstens seinen Wert.

**Schwankung.** Die Standardabweichung der wöchentlichen Depotrenditen in Euro aus den letzten 52 Kalenderwochen, auf ein Jahr gerechnet; mindestens 26 Wochen, die alle verwendeten Reihen haben:

$$
\sigma_{\text{Jahr}} = \sqrt{52} \cdot \operatorname{Stabw}(r_{\text{Depot}})
$$

Daneben stehen der MSCI World über dieselben Wochen, die schwächste Woche und die Schwankung, wenn alle Hebelprodukte Bargeld wären.

**Risikobeitrag.** Der Anteil eines Basiswerts u mit Gewicht w (Kursrisiko durch Depotwert) an der Varianz der Depotrendite; zusammen 100 %:

$$
b_u = 100 \cdot \frac{\operatorname{Cov}(w_u \cdot r_u, r_{\text{Depot}})}{\operatorname{Var}(r_{\text{Depot}})}
$$

**Regeln.**

- Haben mehr als 10 % der Positionssumme keine Kursreihe, sind Schwankung und Beiträge „n. v.“. Geschätzte Reihen zählen als fehlend.
- Haltedauer ist das Alter der verbleibenden FIFO-Lose; über 24 Monate alte sind markiert. Berichtstermine sind die nächsten gespeicherten Termine der gehaltenen Aktien.
- Ein fehlerhaftes Journal oder ein Split während der Haltedauer einer offenen Position macht alles „n. v.“. Fehlt das Blatt `Derivate`, sind nur die Zahlen der Hebelprodukte „n. v.“.
- Ein Hebelprodukt ohne Hebeldaten zählt in Klumpen, Rückschlägen und Schwankung mit seinem Wert wie eine Long-Position, auch wenn es ein Short-Produkt ist.
- Ein durchgerechnetes Beispiel steht in [docs/DEPOT_PERFORMANCE.md](../../docs/DEPOT_PERFORMANCE.md).

**Umsetzung.**

- `build_risk` rechnet alle Zahlen ([portfolio_risk.py](portfolio_risk.py#build_risk)), mit `_stress` für die Rückschläge ([portfolio_risk.py](portfolio_risk.py#_stress)), `_volatility` für Schwankung und Beiträge ([portfolio_risk.py](portfolio_risk.py#_volatility)) und `Leverage.exposure` für das Kursrisiko ([portfolio_risk.py](portfolio_risk.py#Leverage.exposure)).
- Das Blatt `Derivate` liest `parse_leverage` ([sheet_tables.py](sheet_tables.py#parse_leverage)). Den Lauf speichert `refresh_depot_risk` ([backend/depot_risk.py](backend/depot_risk.py#refresh_depot_risk)), die Seite baut `risk_view` ([web/views/depot_risk.py](web/views/depot_risk.py#risk_view)).

<a id="technische-analyse"></a>
## 4 Technische Analyse

Die technischen Kennzahlen lesen Tagesschlusskurse in Handelswährung; nur ATR (4.13) und die Volumenkennzahlen (4.14 bis 4.16) brauchen zusätzlich Hoch, Tief und Volumen. Sie ordnen ein, wo ein Wert charttechnisch steht, und sind keine Anlageempfehlung. Drei Rechenwege teilen sich die Arbeit:

| Familie | Datenbasis | Kennzahlen | Einstieg |
| --- | --- | --- | --- |
| Schlussreihe | Schlüsse früherer Sitzungen, am Ende der aktuelle Kurs P₀ | Trend, Unterstützungen, Widerstände, RSI, Kreuzungen | `technical_signals` ([technicals.py](technicals.py#technical_signals)) |
| Abgeschlossene Sitzungen | nur Schlüsse abgeschlossener regulärer Sitzungen, Stichtag T | SMA200-Status, Momentum 12–1, 52W-Hoch, Boden-Kandidat | `_listing_period_results` ([refresh.py](refresh.py#_listing_period_results)) |
| Tageshistorie | gesamte geladene Historie mit Eröffnung, Hoch, Tief, Schluss und Volumen; der Zeitraum schneidet erst nach der Berechnung zu (Volumenprofil: feste 252 Sitzungen) | MACD, Relative Stärke, Bollinger-Bänder, ATR, relatives Volumen, OBV, Volumenprofil | [exploration/calculations.py](exploration/calculations.py) |

Die Schlussreihe baut `_listing_technicals` aus der bereits geladenen Historie, ohne zusätzlichen Abruf ([refresh.py](refresh.py#_listing_technicals)). Alle Schwellen stehen als benannte Konstanten am Kopf von [technicals.py](technicals.py#SWING_WINDOW). Die Signalkarte unter Technik › Signale zeigt die ersten beiden Familien für die gewählte Aktie des geladenen Snapshots; `bundle_signals` ([exploration/technical_card.py](exploration/technical_card.py#bundle_signals)) ruft dieselben Funktionen auf und nimmt als „jetzt“ den Abrufzeitpunkt des Snapshots.

<a id="trend"></a>
### 4.1 Gleitende Durchschnitte und Trend

**Definition.** Der einfache gleitende Durchschnitt SMA ist das arithmetische Mittel der letzten n Schlusskurse. Das Dashboard nutzt n = 20, 50 und 200. Aus der Lage von Kurs und Durchschnitten leitet es einen von vier Trends ab.

$$
\mathrm{SMA}_n(t) = \frac{1}{n} \sum_{k=0}^{n-1} P_{t-k}
$$

**Trendregeln.** Die Regeln werden in dieser Reihenfolge geprüft, die erste zutreffende gilt. Das 52-Wochen-Tief ist hier das Minimum der letzten 252 Schlüsse.

| Trend | Regel | Sortierrang |
| --- | --- | --- |
| Aufwärtstrend | P₀ > SMA50 > SMA200 und SMA200 höher als vor 20 Handelstagen | 4 |
| Stabilisierung | P₀ < SMA200, kein neues 52-Wochen-Tief in 20 Handelstagen, P₀ höchstens 10 % über dem 52-Wochen-Tief und P₀ > SMA20 | 2 |
| Abwärtstrend | P₀ < SMA50 < SMA200 | 1 |
| Seitwärts | keine der drei Regeln trifft zu | 3 |

Unter 200 Handelstagen ist der Trend „n. v.“ mit `insufficient_history`. SMA20 und SMA50 werden trotzdem berechnet, sobald ihre Fenster gefüllt sind.

**Umsetzung.** `sma` ([technicals.py](technicals.py#sma)), `_trend` ([technicals.py](technicals.py#_trend)), die Regeltexte `TREND_RULES` ([technicals.py](technicals.py#TREND_RULES)) und die Ränge `TREND_RANK` ([technicals.py](technicals.py#TREND_RANK)).

<a id="sma200"></a>
### 4.2 SMA200-Status und Depotbreite

**Definition.** Der SMA200-Status vergleicht den letzten abgeschlossenen Schluss P\_T mit dem Mittel der letzten 200 abgeschlossenen Sitzungen. Ergebnis ist „Über“, „Auf“ oder „Unter SMA200“. Die Depotbreite zählt, wie viele auswertbare Positionen über ihrem SMA200 liegen.

**Formel.** Der Vergleich multipliziert über Kreuz und kommt so ohne Division und ohne Rundung aus:

$$
\text{Über} \iff 200 \cdot P_T > \sum_{k=0}^{199} P_{T-k}, \qquad \text{Auf} \iff 200 \cdot P_T = \sum_{k=0}^{199} P_{T-k}
$$

$$
B = \frac{\#\{\text{Positionen über SMA200}\}}{\#\{\text{auswertbare Positionen}\}}
$$

**Datenqualität.** Es braucht 200 gültige Schlüsse im Fenster (`insufficient_history`). Der Abruf muss nach dem Sitzungsschluss liegen, sonst könnte der letzte Balken noch ein Intraday-Kurs sein (`stale_history`). Doppelte oder nicht positive Kurse ergeben `invalid_history`.

**Umsetzung.** `daily_sma200` ([technicals.py](technicals.py#daily_sma200)) mit dem exakten Vergleich über `Fraction` ab [technicals.py](technicals.py#daily_sma200.total). Die Depotbreite zählt [ui.py](ui.py#render_dashboard.sma200_results). Die Treemap-Kacheln nennen den Status über `build_treemap` ([treemap.py](treemap.py#build_treemap)).

<a id="momentum"></a>
### 4.3 Kursmomentum 12–1

**Definition.** Das Momentum 12–1 ist die Kursveränderung von vor zwölf Monaten bis vor einem Monat. Der jüngste Monat bleibt ausgeklammert, weil sehr kurzfristige Bewegungen sich häufig umkehren. Die Kennzahl folgt der Momentum-Forschung nach Jegadeesh und Titman (1993).

**Formel.** Stichtag T ist die letzte abgeschlossene reguläre Sitzung. Die beiden Referenzkurse sind die letzten gültigen Schlüsse am oder vor den Kalenderzielen, mit der Lückenregel aus [Kapitel 2.1](#kursperioden):

$$
M_{12-1} = 100 \cdot \left( \frac{P_{T - 1\,\mathrm{Monat}}}{P_{T - 12\,\mathrm{Monate}}} - 1 \right)
$$

Dividenden und Wechselkurse fließen nicht ein. Lag der Abruf vor dem Schluss der Referenzsitzung von vor einem Monat, lautet das Ergebnis `stale_history`.

**Umsetzung.** `momentum_12_1` ([technicals.py](technicals.py#momentum_12_1)), die Formel in [technicals.py](technicals.py#momentum_12_1.percent), die Monatsgrenzen in `MOMENTUM_START_MONTHS` und `MOMENTUM_END_MONTHS` ([technicals.py](technicals.py#MOMENTUM_START_MONTHS)).

<a id="hoch-52w"></a>
### 4.4 Abstand zum 52-Wochen-Schlusshoch

**Definition.** Der Abstand misst, wie weit der letzte abgeschlossene Schluss unter dem höchsten Schluss der letzten 52 Kalenderwochen liegt. Das Fenster \[T − 52 Wochen, T\] ist inklusiv. Intraday-Hochs zählen nicht.

$$
D_{52W} = 100 \cdot \left( \frac{P_T}{H_{52W}} - 1 \right), \qquad H_{52W} = \max_{t \in [T - 52\,\mathrm{W},\; T]} P_t
$$

D ist nie positiv, ein neues Schlusshoch ergibt genau 0,00 %. Jede erwartete Sitzung im Fenster braucht einen gültigen Schluss, sonst `unexpected_gap`.

**Umsetzung.** `high_52w_distance` ([technicals.py](technicals.py#high_52w_distance)) nutzt das geprüfte Fenster aus `_validated_52w_window` ([technicals.py](technicals.py#_validated_52w_window)), die Formel steht in [technicals.py](technicals.py#_validated_52w_window.percent). Ein älterer Wert aus 252 Handelstagen ([technicals.py](technicals.py#technical_signals)) wird in [refresh.py](refresh.py#_listing_period_results) durch diese Kalenderregel ersetzt. So zeigen Depot, Watchlist und Technik denselben Wert.

<a id="unterstuetzungen"></a>
### 4.5 Unterstützungen

**Definition.** Eine Unterstützung ist ein Kursniveau unter dem aktuellen Kurs, an dem Käufe einen Rückgang gebremst haben oder rechnerisch bremsen könnten. Vier Methoden liefern Kandidaten, nahe beieinanderliegende Kandidaten bilden eine Zone.

1. **Swing-Tief:** Ein Schluss liegt strikt unter den 5 vorangehenden und nicht über den 5 folgenden Schlüssen. Erst ab 60 Handelstagen, Tiefs innerhalb von 1,5 % werden gebündelt, eine Zone braucht mindestens 2 Berührungen.
2. **Gleitende Durchschnitte:** SMA20, SMA50 und SMA200.
3. **Fibonacci-Retracements:** zwischen 52-Wochen-Tief L und 52-Wochen-Hoch H der letzten 252 Schlüsse.
4. **52-Wochen-Tief** selbst.

**Formeln.**

$$
\text{Swing-Tief bei } i \iff P_i < \min_{1 \le k \le 5} P_{i-k} \;\wedge\; P_i \le \min_{1 \le k \le 5} P_{i+k}
$$

$$
F_\ell = H - (H - L) \cdot \ell, \qquad \ell \in \{0{,}236;\ 0{,}382;\ 0{,}5;\ 0{,}618;\ 0{,}786\}
$$

Kandidaten unter P₀ werden aufsteigend sortiert. Ein Kandidat gehört zur Zone, solange er höchstens 1,5 % über deren niedrigstem Preis liegt. Der Zonenpreis ist der Mittelwert, die Stärke die Zahl verschiedener Methoden in der Zone (1 bis 4).

$$
p \le p_{\min} \cdot (1 + 0{,}015), \qquad A_{\text{Unterst.}} = 100 \cdot \left( \frac{p_{\text{Zone}}}{P_0} - 1 \right)
$$

Als nächste Unterstützung gilt die höchste Zone mit Stärke von mindestens 2, sonst die nächstgelegene Zone.

**Umsetzung.**

- `swing_low_indices` ([technicals.py](technicals.py#swing_low_indices)), `swing_zones` ([technicals.py](technicals.py#swing_zones)) und die Bündelung `_cluster` ([technicals.py](technicals.py#_cluster)).
- `_candidates` sammelt alle vier Methoden ([technicals.py](technicals.py#_candidates)), die Fibonacci-Stufen stehen in `FIBONACCI_LEVELS` ([technicals.py](technicals.py#FIBONACCI_LEVELS)).
- `support_zones` ([technicals.py](technicals.py#support_zones)), `next_support` ([technicals.py](technicals.py#next_support)), die Stärke `SupportZone.strength` ([technicals.py](technicals.py#SupportZone.strength)) und der Abstand `support_distance_percent` ([technicals.py](technicals.py#TechnicalSignals.support_distance_percent)).

<a id="rsi"></a>
### 4.6 RSI (14)

**Definition.** Der Relative Strength Index nach Wilder (1978) setzt die mittleren Tagesgewinne ins Verhältnis zu den mittleren Tagesverlusten und skaliert das Ergebnis auf 0 bis 100. Unter 30 gilt ein Wert als überverkauft, über 70 als überkauft, dazwischen als neutral.

**Formel.** Aus dem mittleren Tagesgewinn Ḡ und dem mittleren Tagesverlust V̄ ergibt sich:

$$
\mathrm{RSI} = 100 - \frac{100}{1 + \bar{G} / \bar{V}}
$$

Mit den Tagesveränderungen Δ beginnt der Mittelwert als einfaches Mittel der ersten 14 Werte und wird danach geglättet:

$$
\bar{G}_{14} = \frac{1}{14} \sum_{k=1}^{14} \max(\Delta_k, 0), \qquad \bar{G}_t = \frac{13\,\bar{G}_{t-1} + \max(\Delta_t, 0)}{14}
$$

Die Verluste V̄ folgen derselben Regel mit max(−Δ, 0). Ohne Verluste ist der RSI 100, ohne jede Veränderung 50. Er braucht mindestens 15 Schlüsse. Der Test prüft Wilders Beispielreihe: 70,46 nach 15 und 57,92 nach 20 Kursen ([tests/test_technicals.py](../../tests/test_technicals.py#test_rsi_matches_the_documented_reference_values)).

**Umsetzung.** `rsi` ([technicals.py](technicals.py#rsi)), die Einordnung `rsi_label` ([technicals.py](technicals.py#TechnicalSignals.rsi_label)), die Anzeige `format_rsi` ([treemap.py](treemap.py#format_rsi)).

Das Diagramm unter Technik › Momentum zeigt den RSI über die Zeit mit Marken bei 30 und 70. `rsi_series` ([exploration/calculations.py](exploration/calculations.py#rsi_series)) rechnet dieselbe Wilder-Glättung für jede Sitzung der gesamten Historie und schneidet erst danach auf den Zeitraum zu; Diagramm und Tabelle runden denselben Dezimalwert wie die Signalkarte auf zwei Nachkommastellen ([tests/test_exploration_calculations.py](../../tests/test_exploration_calculations.py#test_rsi_series_last_value_matches_technicals_rsi)).

<a id="kreuzungen"></a>
### 4.7 Golden Cross und Death Cross

**Definition.** Ein Golden Cross liegt vor, wenn der SMA50 den SMA200 von unten nach oben kreuzt, ein Death Cross im umgekehrten Fall. Das Dashboard meldet die jüngste Kreuzung der letzten 20 Handelstage.

$$
\text{Golden Cross bei } t \iff \mathrm{SMA}_{50}(t-1) \le \mathrm{SMA}_{200}(t-1) \;\wedge\; \mathrm{SMA}_{50}(t) > \mathrm{SMA}_{200}(t)
$$

Der Death Cross kehrt beide Vergleiche um. Das volle Fenster von 20 Tagen ist ab 220 Schlusskursen prüfbar.

**Umsetzung.** `_cross` ([technicals.py](technicals.py#_cross)) mit `CROSS_LOOKBACK = 20` ([technicals.py](technicals.py#CROSS_LOOKBACK)).

<a id="boden-kandidat"></a>
### 4.8 Experimenteller Boden-Kandidat

**Definition.** Der Hinweis „Möglicher Boden · experimentell“ erscheint, wenn drei Bedingungen zugleich gelten. Er ist eine experimentelle Beobachtung, keine Anlageempfehlung. Grundlage ist dasselbe 52-Wochen-Fenster wie in [Kapitel 4.4](#hoch-52w).

1. **Rückgang:** mindestens 20 % unter dem 52-Wochen-Schlusshoch.
2. **Kurs über SMA50:** P\_T liegt strikt über dem Mittel der letzten 50 Schlüsse.
3. **Höheres Tief:** Das jüngste bestätigte lokale Tief liegt strikt über dem vorangehenden. Ein Tief gilt erst nach 5 weiteren abgeschlossenen Sitzungen als bestätigt.

$$
100 \cdot \left( \frac{P_T}{H_{52W}} - 1 \right) \le -20 \;\wedge\; 50 \cdot P_T > \sum_{k=0}^{49} P_{T-k} \;\wedge\; T_{\text{jüngst}} > T_{\text{davor}}
$$

Alle Vergleiche laufen exakt vor jeder Rundung. Ein Hoch von 100 und ein Schluss von 80 erfüllen die erste Bedingung, ein Schluss von 80,01 nicht ([tests/test_bottom_candidate.py](../../tests/test_bottom_candidate.py#test_drawdown_threshold_is_evaluated_before_rounding)).

**Umsetzung.** `experimental_bottom_candidate` ([technicals.py](technicals.py#experimental_bottom_candidate)) prüft die drei Bedingungen ab [technicals.py](technicals.py#experimental_bottom_candidate.drawdown_met). Die Schwelle steht in `BOTTOM_DRAWDOWN_THRESHOLD` ([technicals.py](technicals.py#BOTTOM_DRAWDOWN_THRESHOLD)), die Anzeige mit Kriterienstatus in `format_bottom_candidate` ([treemap.py](treemap.py#format_bottom_candidate)).

<a id="widerstaende"></a>
### 4.9 Widerstände

**Definition.** Ein Widerstand ist ein Kursniveau über dem aktuellen Kurs, an dem Anstiege bisher gestoppt haben oder rechnerisch stoppen könnten. Er ist das Gegenstück zur Unterstützung ([Kapitel 4.5](#unterstuetzungen)): dieselben vier Methoden spiegelbildlich, dieselbe Zonenbildung, dieselben Schwellen. Nahe beieinanderliegende Kandidaten bilden eine Zone.

1. **Swing-Hoch:** Ein Schluss liegt strikt über den 5 vorangehenden und nicht unter den 5 folgenden Schlüssen. Erst ab 60 Handelstagen, Hochs innerhalb von 1,5 % werden gebündelt, eine Zone braucht mindestens 2 Berührungen.
2. **Gleitende Durchschnitte:** SMA20, SMA50 und SMA200, soweit sie über dem Kurs liegen.
3. **Fibonacci-Retracements:** dieselben Marken F\_ℓ wie in Kapitel 4.5 zwischen 52-Wochen-Tief und 52-Wochen-Hoch der letzten 252 Schlüsse, soweit sie über dem Kurs liegen.
4. **52-Wochen-Hoch** selbst.

**Formeln.**

$$
\text{Swing-Hoch bei } i \iff P_i > \max_{1 \le k \le 5} P_{i-k} \;\wedge\; P_i \ge \max_{1 \le k \le 5} P_{i+k}
$$

Kandidaten über P₀ werden aufsteigend sortiert. Ein Kandidat gehört zur Zone, solange er höchstens 1,5 % über deren niedrigstem Preis liegt. Der Zonenpreis ist der Mittelwert, die Stärke die Zahl verschiedener Methoden in der Zone (1 bis 4).

$$
p \le p_{\min} \cdot (1 + 0{,}015), \qquad A_{\text{Widerst.}} = 100 \cdot \left( \frac{p_{\text{Zone}}}{P_0} - 1 \right)
$$

Als nächster Widerstand gilt die niedrigste Zone mit Stärke von mindestens 2, sonst die nächstgelegene Zone. Der Abstand ist positiv. Liegt der Kurs auf seinem Höchststand, gibt es keinen Kandidaten darüber; die Anzeige lautet dann „n. v. – kein Widerstand über dem Kurs“ mit dem Code `no_resistance_above`, unter 20 Schlüssen `insufficient_history`.

Beispiel bei P₀ = 100: Ein Swing-Hoch bei 110,25 (Hochs bei 110 und 110,5) und das 52-Wochen-Hoch bei 111 bilden eine Zone bei 110,625 mit Stärke 2, ein SMA200 bei 130 eine zweite mit Stärke 1 ([tests/test_technicals.py](../../tests/test_technicals.py#test_resistance_zones_bundle_candidates_above_the_price)).

**Umsetzung.**

- `swing_highs` ([technicals.py](technicals.py#swing_highs)) spiegelt die Swing-Tiefs, `swing_zones` ([technicals.py](technicals.py#swing_zones)) und `_cluster` ([technicals.py](technicals.py#_cluster)) bündeln wie bei den Unterstützungen.
- `_resistance_candidates` sammelt alle vier Methoden ([technicals.py](technicals.py#_resistance_candidates)).
- `resistance_zones` ([technicals.py](technicals.py#resistance_zones)), `next_resistance` ([technicals.py](technicals.py#next_resistance)), die Stärke `ResistanceZone.strength` ([technicals.py](technicals.py#ResistanceZone.strength)) und der Abstand `resistance_distance_percent` ([technicals.py](technicals.py#TechnicalSignals.resistance_distance_percent)).

<a id="macd"></a>
### 4.10 MACD (12/26/9)

**Definition.** Der Moving Average Convergence Divergence vergleicht einen schnellen mit einem langsamen exponentiellen Durchschnitt (EMA) des Schlusskurses. Liegt der MACD über seiner Signallinie, hat die kurzfristige Dynamik zuletzt zugenommen, darunter hat sie nachgelassen. Das Histogramm zeigt den Abstand beider Linien. Der MACD ist ein Hinweis auf wechselnde Dynamik, keine Anlageempfehlung.

**Formeln.** MACD, Signallinie und Histogramm:

$$
\mathrm{MACD}_t = \mathrm{EMA}_{12}(t) - \mathrm{EMA}_{26}(t), \qquad S_t = \mathrm{EMA}_9(\mathrm{MACD})_t, \qquad H_t = \mathrm{MACD}_t - S_t
$$

Jeder EMA startet beim ersten Schlusskurs und glättet mit α = 2 / (n + 1), in pandas `ewm(span=n, adjust=False)`:

$$
\mathrm{EMA}_n(0) = P_0, \qquad \mathrm{EMA}_n(t) = \alpha \, P_t + (1 - \alpha) \, \mathrm{EMA}_n(t-1)
$$

Eine Kreuzung liegt vor, wenn das Histogramm sein Vorzeichen wechselt: aufwärts bei H\_(t−1) ≤ 0 und H\_t > 0, abwärts bei H\_(t−1) ≥ 0 und H\_t < 0. Das Histogramm der ersten Sitzung ist per Konstruktion 0 und zählt nicht als Beobachtung, die ersten rund 35 Handelstage sind Einschwingphase. Wie die Unternehmensanalyse in Kapitel 6 rechnet der MACD mit pandas statt mit `Decimal`.

Beispiel mit den Schlusskursen 10 und 11: EMA12 = 10 + 2/13 = 10,153846, EMA26 = 10 + 2/27 = 10,074074, MACD = 0,079772, Signallinie = 0,2 · 0,079772 = 0,015954 und Histogramm = 0,063818 ([tests/test_exploration_calculations.py](../../tests/test_exploration_calculations.py#test_macd_matches_hand_computed_second_day)).

**Umsetzung.** `macd_frame` ([exploration/calculations.py](exploration/calculations.py#macd_frame)) rechnet über die gesamte Historie. `_compute_macd` ([exploration/charts.py](exploration/charts.py#_compute_macd)) schneidet auf den Zeitraum zu und speichert die Diagrammdaten für Technik › Momentum.

<a id="relative-staerke"></a>
### 4.11 Relative Stärke zum S&P 500

**Definition.** Die Relative Stärke vergleicht die Entwicklung einer Aktie mit der des S&P 500 im selben Zeitraum. Beide Reihen starten am ersten gemeinsamen Handelstag bei 100; die Kennzahl steigt, solange die Aktie stärker zulegt (oder weniger verliert) als der Index, und liegt über 100, wenn sie ihn seit dem Start übertroffen hat. Sie ist nicht der RSI aus [Kapitel 4.6](#rsi).

**Formel.** Mit dem Kurs P der Aktie, dem Stand B der Benchmark und dem Starttag 0 des Zeitraums:

$$
\mathrm{RS}_t = 100 \cdot \frac{P_t / P_0}{B_t / B_0}
$$

Der SMA50 ist das einfache Mittel der letzten 50 Quotienten P/B auf gemeinsamen Handelstagen. Er läuft über die gesamte geladene Historie und wird mit demselben Faktor 100 / (P₀ / B₀) umgerechnet wie die RS, damit er am Start des Zeitraums nicht neu anlaufen muss.

Beispiel: Steigt die Aktie von 100 auf 120 und die Benchmark von 100 auf 110, ist RS = 100 · 1,2 / 1,1 = 109,09 ([tests/test_exploration_calculations.py](../../tests/test_exploration_calculations.py#test_relative_strength_ends_at_109_09_for_120_against_110)).

**Datenbasis.** Als Benchmark dient bei der Renditebasis „Gesamtrendite-Näherung“ der ETF SPY auf bereinigten Kursen (Fondskosten und Tracking-Abweichung), bei „Kursrendite“ der Index ^GSPC. Beide Reihen kommen aus demselben Snapshot und werden wie in Karte 13 mit früheren Wechselkursen von höchstens 7 Tagen Alter in die gewählte Währung umgerechnet ([exploration/data.py](exploration/data.py#prices)). Anders als die übrigen Kennzahlen dieses Kapitels folgt die Relative Stärke deshalb der Währungs- und der Renditeauswahl. Fehlt die Benchmark im Snapshot, steht „n. v.“ mit Grund; RSI und MACD bleiben davon unberührt.

**Umsetzung.** `relative_strength` ([exploration/calculations.py](exploration/calculations.py#relative_strength)) berechnet die Reihen. `_compute_relative_strength` ([exploration/charts.py](exploration/charts.py#_compute_relative_strength)) bereitet die Diagrammdaten auf.

<a id="bollinger-baender"></a>
### 4.12 Bollinger-Bänder (20, 2)

**Definition.** Die Bänder beschreiben, wie stark die letzten 20 splitbereinigten Schlusskurse in Handelswährung um ihren gleitenden Durchschnitt streuen. Engere Bänder zeigen eine ruhigere Phase. Ein „Squeeze“ markiert eine Bandbreite, die dem Minimum der letzten 126 Handelstage mit berechneter Bandbreite entspricht. Das Fenster schließt den aktuellen Handelstag ein. Auch gleiche Minima erhalten eine Markierung.

**Formeln.** Für den SMA20 $M_t$ und die Populationsstandardabweichung $\sigma_t$ derselben 20 Schlusskurse (Varianz mit Teiler 20) gilt

$$
U_t = M_t + 2\sigma_t, \qquad L_t = M_t - 2\sigma_t, \qquad \mathrm{Bandbreite}_t = 100 \cdot \frac{U_t - L_t}{M_t}.
$$

Bei 20 konstanten Schlusskursen von 10 fallen beide Bänder mit dem Mittel bei 10 zusammen. Die Bandbreite beträgt 0 %. Bei abwechselnd 9 und 11 betragen das Mittel 10 und die Standardabweichung 1. Die Bänder liegen bei 12 und 8, die Bandbreite beträgt 40 %.

**Anzeige.** Die Kursgrafik zeigt Schlusskurs, SMA20 und beide Bänder. Das zweite Panel unter „Details“ zeigt Bandbreite und Squeeze-Marker. Die Berechnung verwendet die gesamte geladene Historie, die Zeitraumwahl begrenzt die Anzeige. Bei weniger als 20 Schlusskursen oder einem ungültigen Schlusskurs steht „n. v.“ mit Grund. Für den ersten möglichen Squeeze braucht es 145 Schlusskurse, damit 126 Bandbreiten vorliegen. Die Berechnung steht in [exploration/calculations.py](exploration/calculations.py#bollinger_frame).

<a id="atr-stop-abstand"></a>
### 4.13 ATR (14) und Stop-Abstand

**Definition.** Die Average True Range (ATR) misst die typische Tagesspanne in Handelswährung. Die True Range berücksichtigt mit dem vorigen Schlusskurs auch Kurslücken. Sie verwendet die splitbereinigten Hochs, Tiefs und Schlusskurse des Snapshots.

**Formeln.** Mit Tageshoch $H_t$, Tagestief $L_t$ und Schlusskurs $C_t$ gilt

$$
\mathrm{TR}_t = \max\{H_t-L_t, |H_t-C_{t-1}|, |L_t-C_{t-1}|\}.
$$

Am ersten Tag der geladenen Historie zählt $H_1-L_1$. Der erste ATR ist der Mittelwert der ersten 14 True Ranges. Danach gilt die Wilder-Glättung $\mathrm{ATR}_t = (13\,\mathrm{ATR}_{t-1} + \mathrm{TR}_t)/14$.

Der Stop-Abstand ist $2\,\mathrm{ATR}_t$ in Handelswährung oder $100 \cdot 2\,\mathrm{ATR}_t/C_t$ in Prozent des Schlusskurses. Die gestrichelte Linie zeigt das rechnerische Stop-Niveau $C_t - 2\,\mathrm{ATR}_t$ unter dem Kurs.

Bei 15 Sitzungen mit Hoch 11, Tief 9 und Schlusskurs 10 beträgt der ATR 2. Der Abstand beträgt 4 beziehungsweise 40 %, das Stop-Niveau liegt bei 6. Folgt auf Schlusskurs 10 eine Sitzung mit Hoch 13 und Tief 12, ergibt die Kurslücke eine True Range von 3.

**Anzeige.** Die Karte zeigt die jüngsten Werte, die Tabelle unter „Details“ enthält True Range, ATR, Abstände und Stop-Niveau je Handelstag. Bei weniger als 14 Sitzungen, ungültigen Kursen oder einem Schlusskurs außerhalb der Tagesspanne steht „n. v.“ mit Grund. Das Stop-Niveau ist eine Rechengröße zur Einordnung der Schwankung. Die Berechnung steht in [exploration/calculations.py](exploration/calculations.py#atr_frame).

<a id="relatives-volumen"></a>
### 4.14 Relatives Volumen

Das relative Volumen teilt das Tagesvolumen in Aktien durch den Durchschnitt der 50 vorherigen gültigen Tagesvolumina. Ein Wert über 1 bedeutet mehr Handel als im Durchschnitt. Bei 50 Sitzungen mit je 100 Aktien und heute 250 Aktien beträgt das relative Volumen 2,5.

Die Balken stehen über oder unter der Referenzlinie bei 1. Sitzungen ohne positives, endliches Volumen werden übersprungen und im sichtbaren Zeitraum gezählt. Die Berechnung zieht dafür auch frühere Sitzungen aus der geladenen Historie heran. Ohne einen Wert mit 50 vorherigen gültigen Volumina im sichtbaren Zeitraum steht „n. v.“ mit Grund. Die Berechnung steht in [exploration/calculations.py](exploration/calculations.py#relative_volume).

<a id="on-balance-volume"></a>
### 4.15 On-Balance-Volume (OBV)

Der OBV summiert Tagesvolumina in Aktien. Er startet bei 0. Bei einem höheren splitbereinigten Schlusskurs wird das Tagesvolumen addiert, bei einem tieferen abgezogen. Bei gleichem Schlusskurs bleibt die Summe gleich. Aus Schlusskursen 10, 11, 11 und 10 mit Volumina 100, 200, 300 und 400 ergibt sich der OBV-Verlauf 0, 200, 200 und −200.

Sitzungen ohne gültiges Volumen oder ohne gültigen Schlusskurs entfallen beim OBV. Nach einer Lücke zählt der vorige Schlusskurs mit gültigem Volumen. Die Karte zeigt die Kurve unter dem Schlusskurs in Handelswährung und zählt die ausgelassenen Sitzungen im sichtbaren Zeitraum. Der OBV wird über die geladene Historie berechnet und danach auf den Zeitraum zugeschnitten. Die Berechnung steht in [exploration/calculations.py](exploration/calculations.py#on_balance_volume).

<a id="volumenprofil"></a>
### 4.16 Volumenprofil

Das Profil verwendet die jüngsten 252 geladenen Handelstage. Für die Sitzungen mit gültigem Volumen reicht das Profil vom tiefsten Tief bis zum höchsten Hoch, aufgeteilt in 24 gleich breite Preisstufen in Handelswährung. Das Tagesvolumen in Aktien fällt vollständig in die Stufe seines typischen Preises $(Hoch + Tief + Schluss)/3$. Die Stufen zählen von 1 aufwärts. Ein Preis genau auf einer Stufengrenze zählt zur höheren Stufe, das höchste Hoch zur letzten Stufe.

Der Point of Control (POC) ist die Stufe mit dem größten Volumen. Bei Gleichstand zählt die tiefere Stufe. Die Value Area startet beim POC und wächst jeweils um die benachbarte Stufe mit mehr Volumen, bei Gleichstand nach oben. Sie endet, sobald mindestens 70 % des gültigen Volumens erreicht sind. Bei vier Stufen mit Volumina 10, 60, 20 und 10 liegt der POC in Stufe 2 und die Value Area umfasst mit den Stufen 2 und 3 genau 80 %.

Die horizontalen Balken stehen neben dem Kurs auf derselben Preisachse. Die Karte markiert POC, Value Area und den aktuellen Schlusskurs. Das Profil bündelt die Sitzungen mit gültigem Volumen und zählt die ausgelassenen Sitzungen. Bei mehr als 20 % ohne gültiges Volumen, weniger als 252 geladenen Sitzungen oder fehlenden Kursvoraussetzungen steht „n. v.“ mit Grund. Die Berechnung steht in [exploration/calculations.py](exploration/calculations.py#volume_profile).

<a id="fundamentale-bewertung"></a>
## 5 Fundamentale Bewertung

Der Bereich „Innerer Wert“ unter Fundamental schätzt den Wert je Aktie mit einem FCFF-DCF aus eigenen, versionierten Annahmen und vergleicht ihn mit dem geprüften Börsenkurs. Das Ergebnis ist eine Modellschätzung zum Stichtag der Annahmen, kein Kaufsignal und kein Konfidenzintervall. Bewertet werden nur einzelne Stammaktien von Nichtfinanzunternehmen, ETFs und Derivate sind ausgeschlossen.

<a id="dcf"></a>
### 5.1 FCFF-DCF

**Definition.** Der Discounted-Cash-Flow-Ansatz bewertet ein Unternehmen als Barwert seiner künftigen freien Cashflows. FCFF ist der Cashflow an alle Kapitalgeber, abgezinst wird mit den gewichteten Kapitalkosten WACC. Auf fünf explizite Prognosejahre folgt ein Restwert nach der Werttreiberformel FCFF = NOPAT × (1 − g / ROIC).

![FCFF-DCF: vom Plan zum Wert je Aktie](handbook_dcf.svg)

Links stehen die fünf Prognosejahre, rechts der Restwert. Beide Barwerte ergeben den operativen Wert. Die Eigenkapitalbrücke führt zum Wert je Aktie, aus dem Zielpreis und Kursvergleich folgen.

**Formeln.** Der operative Wert ist die Summe der Barwerte aus fünf Prognosejahren und dem Restwert:

$$
V_{\mathrm{op}} = \sum_{t=1}^{5} \frac{\mathrm{FCFF}_t}{(1 + \mathrm{WACC})^t} + \frac{TV_5}{(1 + \mathrm{WACC})^5}
$$

Freier Cashflow der Jahre 1 bis 5 mit operativem Steuersatz T:

$$
\mathrm{FCFF}_t = \mathrm{EBIT}_t \cdot (1 - T_t) + \mathrm{D\&A}_t - \mathrm{Capex}_t - \Delta \mathrm{NWC}_t, \qquad t = 1, \dots, 5
$$

Restwert am Ende von Jahr 5 mit nachhaltigem Wachstum g und Kapitalrendite ROIC:

$$
\mathrm{NOPAT}_6 = \mathrm{NOPAT}_5 \cdot (1 + g), \qquad \mathrm{FCFF}_6 = \mathrm{NOPAT}_6 \cdot \left( 1 - \frac{g}{\mathrm{ROIC}} \right), \qquad TV_5 = \frac{\mathrm{FCFF}_6}{\mathrm{WACC} - g}
$$

Vom operativen Wert zum Wert je Aktie führt die Eigenkapitalbrücke. C ist überschüssiges Cash, N nichtoperatives Vermögen, D Finanzschulden, P Vorzugsansprüche und M Minderheitsansprüche:

$$
E = V_{\mathrm{op}} + C + N - D - P - M, \qquad W = \frac{E}{\text{ausstehende Aktien} + \text{Verwässerung}}
$$

**Gültigkeit.** Die Rechnung läuft nur mit WACC > 0, 0 ≤ g < WACC, ROIC > 0, g < ROIC und positiver Aktienzahl. Ein nicht positiver FCFF₆, operativer Wert oder Eigenkapitalwert ergibt einen Sperrgrund statt einer Zahl.

**Konventionen.** Alle Zahlungen fallen am Jahresende an, eine Halbjahreskonvention gibt es nicht. Gerechnet wird mit 50 signifikanten Stellen und Bankrundung, ohne Zwischenrundung. Stammen mindestens 75 % des operativen Werts aus dem Restwert, erscheint der Hinweis „Wert hängt überwiegend vom Restwert ab“.

$$
\frac{TV_5 / (1 + \mathrm{WACC})^5}{V_{\mathrm{op}}} \ge 0{,}75
$$

**Umsetzung.**

- `calculate_scenario` rechnet ein Szenario mit Rechenweg ([dcf.py](dcf.py#calculate_scenario)). NOPAT und FCFF der Prognosejahre entstehen in `_numbers` ([dcf.py](dcf.py#_numbers)).
- `_discount` prüft die Raten ([dcf.py](dcf.py#_discount)), `_compute` diskontiert ([dcf.py](dcf.py#_compute)): Barwerte ([dcf.py](dcf.py#_compute.value)), Restwert ([dcf.py](dcf.py#_compute.terminal)), Restwertanteil ([dcf.py](dcf.py#_compute.terminal_share)), Eigenkapitalbrücke ([dcf.py](dcf.py#_compute.equity)) und Wert je Aktie ([dcf.py](dcf.py#_compute.per_share)).
- Die Rechengenauigkeit setzt `_context` ([dcf.py](dcf.py#_context)), die 75-%-Schwelle `TERMINAL_DOMINANCE_THRESHOLD` ([dcf.py](dcf.py#TERMINAL_DOMINANCE_THRESHOLD)).

<a id="szenarien"></a>
### 5.2 Szenarien und Sensitivität

**Definition.** Drei unabhängige Szenarien – vorsichtig, Basis und optimistisch – rechnen mit je eigenen Annahmen. Sie ergeben eine Spanne, kein Konfidenzintervall. Liegt „vorsichtig“ über „optimistisch“, bleibt die Zuordnung bestehen und ein Hinweis macht es sichtbar.

**Sensitivität.** Ein Gitter aus 5 × 5 Zellen rechnet das Szenario für benachbarte Werte von WACC und g neu, in der Mitte steht das Szenario selbst. Die Achsen sind symmetrisch um den Annahmewert c:

$$
\text{Achse} = \{\, c + k \cdot \Delta \;:\; k = -2, \dots, 2 \,\}
$$

Die Schrittweite Δ ist wählbar, für WACC 0,5, 1 oder 2 Prozentpunkte, für g 0,25, 0,5 oder 1 Prozentpunkt. Jede Zelle rechnet FCFF₆ samt Reinvestition neu. Ungültige Kombinationen wie g ≥ WACC bleiben leer und nennen ihren Grund.

**Umsetzung.** `calculate_scenarios` ([dcf.py](dcf.py#calculate_scenarios)) liefert ein `ScenarioValuationSet` mit `value_range` ([dcf.py](dcf.py#ScenarioValuationSet.value_range)). `centered_axis` ([dcf.py](dcf.py#centered_axis)) und `calculate_sensitivity` ([dcf.py](dcf.py#calculate_sensitivity)) bauen das Gitter. Die Schrittweiten stehen in [valuation_detail.py](valuation_detail.py#WACC_STEPS).

<a id="kursvergleich"></a>
### 5.3 Kursvergleich

**Definition.** Der Kursvergleich stellt den Modellwert W je Aktie einem geprüften Börsenkurs P derselben Aktie gegenüber. Beide stehen in derselben Währung, notfalls umgerechnet über EUR mit geprüften Wechselkursen. Zwei Bezugsgrößen werden bewusst getrennt:

$$
\text{Kurs-Abschlag zum Modellwert} = 100 \cdot \left( 1 - \frac{P}{W} \right), \qquad \text{Modellwert über Kurs} = 100 \cdot \left( \frac{W}{P} - 1 \right)
$$

Beispiel: Kurs 80 und Modellwert 100 ergeben 20 % Abschlag, aber 25 % Modellwert über Kurs. Liegt der Kurs über dem Modellwert, sind beide Werte negativ.

**Umsetzung.** `compare_to_price` rechnet beide Formeln ([price_comparison.py](price_comparison.py#compare_to_price)). Das Ergebnis `PriceComparison` ([price_comparison.py](price_comparison.py#PriceComparison)) trägt Rechenweg, Wechselkursprüfungen und Hinweise weiter. `compare_scenarios_to_price` vergleicht alle drei Szenarien ([price_comparison.py](price_comparison.py#compare_scenarios_to_price)).

<a id="zielpreis"></a>
### 5.4 Sicherheitsabschlag und Zielpreis

**Definition.** Der Sicherheitsabschlag s ist ein persönlicher Puffer gegen Fehler im Modell, nach dem Prinzip der Sicherheitsmarge von Graham. Der Zielpreis Z ist der Basiswert abzüglich dieses Puffers. Der Abschlag gilt als erreicht, wenn der Kurs höchstens beim Zielpreis liegt.

$$
Z = W_{\mathrm{Basis}} \cdot (1 - s), \quad 0 \le s < 1, \qquad \text{erreicht} \iff P \le Z \iff 1 - \frac{P}{W_{\mathrm{Basis}}} \ge s
$$

**Umsetzung.** Der Zielpreis entsteht in `calculate_scenario` ([dcf.py](dcf.py#calculate_scenario)). `safety_margin_status` klassifiziert ([valuation_matrix.py](valuation_matrix.py#safety_margin_status)), `_compared_target_price` rechnet den Zielpreis in die Vergleichswährung ([valuation_matrix.py](valuation_matrix.py#_compared_target_price)).

<a id="matrix"></a>
### 5.5 Matrix aus Sicherheitsabschlag und SMA200

**Definition.** Die Matrix verbindet Bewertung und Trend. Die Zeilen fragen, ob der Sicherheitsabschlag im Basisszenario erreicht ist, die Spalten, ob der letzte Schluss über dem SMA200 liegt ([Kapitel 4.2](#sma200)).

|  | Über SMA200 | Auf oder unter SMA200 |
| --- | --- | --- |
| Sicherheitsabschlag erreicht | Kurs ≤ Zielpreis, Trend intakt | Kurs ≤ Zielpreis, Trend schwach |
| Sicherheitsabschlag nicht erreicht | Kurs > Zielpreis, Trend intakt | Kurs > Zielpreis, Trend schwach |

Jede geprüfte Aktie erscheint höchstens einmal. Fehlt eine Achse, steht sie mit allen Gründen unter „Nicht zugeordnete Titel“.

**Umsetzung.** `build_valuation_trend_matrix` ([valuation_matrix.py](valuation_matrix.py#build_valuation_trend_matrix)) mit den Achsen `_valuation_axis_status` ([valuation_matrix.py](valuation_matrix.py#_valuation_axis_status)) und `trend_band_for` ([valuation_matrix.py](valuation_matrix.py#trend_band_for)). `render_matrix` zeigt die vier Felder ([valuation_view.py](valuation_view.py#render_matrix)).

<a id="unternehmensanalyse"></a>
## 6 Unternehmensanalyse

Die Ansichten „Technik“, „Fundamental“ und „Sentiment“ zeigen 39 Themen zur gewählten Aktie, gegliedert in Bereiche. Kurse, Abschlüsse und Schätzungen kommen von Yahoo, die Einreichungen unter „Meldungen“ von SEC EDGAR. Die Unternehmensanalyse verwendet pandas und NumPy. Die Abschnitte 6.1 bis 6.3 führen die Themen je Ansicht und Bereich in der Reihenfolge der Oberfläche auf.

**Gemeinsame Regeln.** Alle Diagramme entstehen in `build` ([exploration/charts.py](exploration/charts.py#build)). Passt eine Quelle nicht, erscheint „n. v.“ oder „Noch nicht angebunden“ mit Grund statt einer Schätzung. Kurse gibt es als Gesamtrendite-Näherung aus bereinigten Kursen oder als reine Kursrendite. Währungen werden nur mit früheren Wechselkursen von höchstens 7 Tagen Alter umgerechnet ([exploration/data.py](exploration/data.py#prices)). Die Kopfkennzahlen, darunter der Abstand zum 52-Wochen-Hoch nach [Kapitel 4.4](#hoch-52w), liefert `key_figures` ([exploration/summary.py](exploration/summary.py#key_figures)).

<a id="analyse-technik"></a>
### 6.1 Technik

Technik ordnet Kurs, Trend, Dynamik, Schwankung und Handelsvolumen der gewählten Aktie in sechs Bereichen. Die Rechenwege der neuen Kennzahlen stehen in Kapitel 4; die Tabelle nennt je Thema den Abschnitt. Trend, RSI, MACD, Relative Stärke, Bollinger-Bänder, ATR, relatives Volumen und OBV rechnen über die gesamte geladene Tageshistorie und schneiden erst danach auf den Zeitraum der Steuerleiste zu. Die Kerzen (60 Handelstage) und das Volumenprofil (252 Sitzungen) haben ein festes Fenster. Alle rechnen in Handelswährung, nur die Relative Stärke folgt der Währungs- und der Renditeauswahl.

**Begriffe der Kurskarten.** Die **Kursrendite** ist die Veränderung des unbereinigten Schlusskurses ohne Dividenden. Die **Gesamtrendite-Näherung** ist die Veränderung der von Yahoo bereinigten Kurse („Adj Close“), ohne persönliche Steuern und Gebühren. **OHLC** steht für Eröffnung, Hoch, Tief und Schluss eines Handelstags.

| Bereich | Nr. | Diagramm | Rechenweg | Handbuch und Code |
| --- | --- | --- | --- | --- |
| Signale | – | Signalkarte | 13 Felder mit Trend, Kurs, RSI, SMA20, SMA50, SMA200, nächster Unterstützung, nächstem Widerstand, Abstand zum 52-Wochen-Hoch, Kreuzung, SMA200-Status, Momentum 12–1 und Boden-Kandidat; dieselben Funktionen wie in Depot und Watchlist | [4.1](#trend) bis [4.9](#widerstaende), [exploration/technical_card.py](exploration/technical_card.py#bundle_signals) |
| Trend & Marken | 30 | Trend und Unterstützungen | SMA20, SMA50 und SMA200, Kreuzungen von SMA50 und SMA200, Bänder der Unterstützungen und Widerstände | [4.1](#trend), [4.5](#unterstuetzungen), [4.7](#kreuzungen), [4.9](#widerstaende), [exploration/calculations.py](exploration/calculations.py#trend_moving_averages) |
| Momentum | 31 | RSI (14) | Wilder-RSI als Linie mit Marken bei 30 und 70 | [4.6](#rsi), [exploration/calculations.py](exploration/calculations.py#rsi_series) |
| Momentum | 32 | MACD (12/26/9) | EMA12 minus EMA26, Signallinie, Histogramm und Kreuzungen | [4.10](#macd), [exploration/calculations.py](exploration/calculations.py#macd_frame) |
| Momentum | 33 | Relative Stärke zum S&P 500 | Aktie gegen SPY bzw. ^GSPC auf Start = 100 mit SMA50 | [4.11](#relative-staerke), [exploration/calculations.py](exploration/calculations.py#relative_strength) |
| Volatilität | 34 | Bollinger-Bänder (20, 2) | SMA20 ± 2 Populationsstandardabweichungen, Bandbreite und Squeeze | [4.12](#bollinger-baender), [exploration/calculations.py](exploration/calculations.py#bollinger_frame) |
| Volatilität | 35 | ATR (14) und Stop-Abstand | Wilder-ATR und 2 × ATR als rechnerischer Stop-Abstand | [4.13](#atr-stop-abstand), [exploration/calculations.py](exploration/calculations.py#atr_frame) |
| Volumen | 04 | Kerzen und Volumen | Eröffnung, Hoch, Tief, Schluss der letzten 60 Handelstage mit SMA20, SMA50 und Volumen | [exploration/charts.py](exploration/charts.py#build) |
| Volumen | 36 | Relatives Volumen | Tagesvolumen geteilt durch den Durchschnitt der 50 vorherigen gültigen Volumina | [4.14](#relatives-volumen), [exploration/calculations.py](exploration/calculations.py#relative_volume) |
| Volumen | 37 | On-Balance-Volume (OBV) | Summe der Tagesvolumina mit dem Vorzeichen der Kursänderung | [4.15](#on-balance-volume), [exploration/calculations.py](exploration/calculations.py#on_balance_volume) |
| Volumen | 38 | Volumenprofil | Volumen der jüngsten 252 Sitzungen in 24 Preisstufen mit Point of Control und 70-%-Value-Area | [4.16](#volumenprofil), [exploration/calculations.py](exploration/calculations.py#volume_profile) |
| Rendite & Risiko | 01 | Kurs in Euro | USD-Schluss geteilt durch EUR/USD des Tages, ohne Dividenden | [exploration/charts.py](exploration/charts.py#build) |
| Rendite & Risiko | 05 | Was wurde aus 100? | Kurse auf gemeinsamen Handelstagen, Start = 100 | [exploration/charts.py](exploration/charts.py#build) |
| Rendite & Risiko | 06 | Monatsrenditen | letzte 12 abgeschlossene Kalendermonate aus Monatsultimo-Kursen, ohne Auffüllen | [exploration/calculations.py](exploration/calculations.py#monthly_returns) |
| Rendite & Risiko | 07 | Verlust seit dem Hoch | Drawdown gegenüber dem bisherigen Höchstkurs | [exploration/calculations.py](exploration/calculations.py#drawdown) |
| Rendite & Risiko | 08 | Rendite und Kursrisiko | Zeitraumrendite, Volatilität p. a., maximaler Drawdown, Tage seit dem 10-Jahres-Hoch | [exploration/charts.py](exploration/charts.py#build) |
| Rendite & Risiko | 13 | Vergleich mit dem Markt | Aktie, SPY und QQQ auf Start = 100 und Abstand in Prozentpunkten | [exploration/charts.py](exploration/charts.py#build) |

Der Vergleich mit dem Markt indexiert den Kurs P\_t auf den Start des Zeitraums und misst den Abstand zur Benchmark in Prozentpunkten:

$$
I_t = 100 \cdot \frac{P_t}{P_{\text{Start}}}, \qquad \Delta I_t = I_t^{\text{Aktie}} - I_t^{\text{Benchmark}}
$$

<a id="kursrisiko"></a>
**Kursrisiko.** Der Drawdown DD misst, wie weit der Kurs unter seinem bisherigen Höchststand liegt. Die Volatilität σ ist die Schwankung der täglichen Log-Renditen, hochgerechnet auf ein Jahr mit 252 Handelstagen.

$$
DD_t = 100 \cdot \left( \frac{P_t}{\max_{s \le t} P_s} - 1 \right), \qquad \sigma_{\text{p.a.}} = \operatorname{sd}\!\left( \ln \frac{P_t}{P_{t-1}} \right) \cdot \sqrt{252}
$$

Der maximale Drawdown ist das Minimum von DD im Zeitraum. Die Monatsrenditen vergleichen Monatsultimo-Kurse, P\_m ist der letzte Kurs des Kalendermonats m:

$$
r_m = 100 \cdot \left( \frac{P_m}{P_{m-1}} - 1 \right)
$$

<a id="analyse-fundamental"></a>
### 6.2 Fundamental

Fundamental zeigt Geschäftszahlen, Kapitalqualität, Bewertungsmultiplikatoren und SEC-Meldungen. Geschäftszahlen bleiben in der Berichtswährung der Abschlüsse. Der letzte Bereich „Innerer Wert“ enthält die Bewertungsübersicht und die Detail- und Annahmenansicht mit dem FCFF-DCF aus [Kapitel 5](#fundamentale-bewertung) sowie eine eigene Aktienauswahl.

| Bereich | Nr. | Diagramm | Rechenweg | Code |
| --- | --- | --- | --- | --- |
| Geschäft | 10 | Wachstum und Margen | Umsatz und Gewinn; Brutto-, operative und Nettomarge in % vom Umsatz; Umsatzwachstum zum Vorjahr | [exploration/charts.py](exploration/charts.py#build) |
| Geschäft | 09 | Cashflow und Investitionen | operativer CF, Cash-Capex, FCF; Capex und FCF in % vom Umsatz | [exploration/charts.py](exploration/charts.py#build) |
| Geschäft | 03 | Cashflow je Quartal | operativer CF, Capex und FCF je Quartal; TTM als Summe von genau vier aufeinanderfolgenden Quartalen | [exploration/calculations.py](exploration/calculations.py#trailing_four) |
| Geschäft | 29 | Cashflow-Überleitung | Wasserfall vom operativen CF über Cash-Capex zum FCF des jüngsten Geschäftsjahres | [exploration/charts.py](exploration/charts.py#build) |
| Geschäft | 22 | Gewinnqualität | Nettogewinn, operativer CF und FCF nebeneinander; aktienbasierte Vergütung und Working-Capital-Veränderung in % vom Umsatz | [exploration/charts.py](exploration/charts.py#build) |
| Geschäft | 28 | Geschäftsmodell und Segmente | noch nicht angebunden, Yahoo liefert keine einheitliche Segmenttabelle | [exploration/charts.py](exploration/charts.py#build) |
| Kapital & Bilanz | 20 | Bilanz und Zinsdeckung | Schulden, Liquidität und Leasing; Nettofinanzschulden als Schulden minus Liquidität; Zinsdeckung EBIT / Zinsaufwand | [exploration/charts.py](exploration/charts.py#build) |
| Kapital & Bilanz | 21 | Kapitalrendite | ROIC auf das mittlere investierte Kapital; Capex und F&E in % vom Umsatz | [exploration/calculations.py](exploration/calculations.py#roic) |
| Kapital & Bilanz | 23 | Kapitalverwendung | Rückkäufe, Dividenden und Akquisitionen gegen den FCF; Schuldenaufnahme und Tilgung getrennt | [exploration/charts.py](exploration/charts.py#build) |
| Kapital & Bilanz | 24 | Entwicklung je Aktie | verwässerte Aktienzahl; Gewinn und EPS auf Start = 100; FCF je verwässerter Aktie | [exploration/charts.py](exploration/charts.py#build) |
| Kapital & Bilanz | 14 | Dividende und Deckung | Ausschüttung am Ex-Tag; Rendite der letzten 12 Monate; Ausschüttungsquote vom Gewinn und vom FCF | [exploration/calculations.py](exploration/calculations.py#dividend_yield) |
| Bewertung | 26 | Bewertungsmultiplikatoren | Trailing P/E, Forward P/E und EV/EBITDA des Anbieters, Verlauf und aktueller Wert | [exploration/charts.py](exploration/charts.py#build) |
| Bewertung | 12 | Historisches KGV | Kurs geteilt durch die Summe der vier zuletzt veröffentlichten Quartals-EPS, Median als Linie | [exploration/charts.py](exploration/charts.py#pe_series) |
| Bewertung | 27 | Reverse DCF | FCF-Wachstum, das den aktuellen Börsenwert erklärt; bei FCF ≤ 0 der implizierte FCF in Jahr 3 | [exploration/calculations.py](exploration/calculations.py#implied_growth) |
| Meldungen | 39 | Meldungen (SEC) | SEC-Einreichungen am Abrufdatum und bis zu 365 Tage davor, höchstens 50, neueste zuerst | [edgar.py](edgar.py#filing_events) |
| Innerer Wert | – | Bewertungsübersicht, Detail- und Annahmenansicht | FCFF-DCF, Szenarien, Sicherheitsabschlag und Kursvergleich | [Kapitel 5](#fundamentale-bewertung) |

$$
\mathrm{FCF} = \mathrm{CFO} - |\mathrm{Capex}|, \qquad \mathrm{TTM}_q = \sum_{k=0}^{3} X_{q-k}
$$

Der FCF des Anbieters muss bis auf 0,2 % oder 1 Mio. zu CFO minus Capex passen, sonst bleibt das Diagramm leer ([exploration/charts.py](exploration/charts.py#cash)). TTM gilt nur, wenn zwischen den Quartalen jeweils 60 bis 120 Tage liegen.

**Begriffe aus den Abschlüssen.** Diese Größen kommen auf den Themenkarten vor.

| Begriff | Bedeutung und Grenze |
| --- | --- |
| Umsatz | Gemeldete Erlöse einer Berichtsperiode; das ist noch kein Zahlungseingang. |
| EBIT (Operating Income) | Ergebnis aus dem laufenden Geschäft vor Finanzierung und Steuern; es gilt die Definition des Anbieters. |
| Nettogewinn (Net Income) | Gewinn nach Finanzierung, Steuern und sonstigen Effekten. |
| Brutto-, operative und Nettomarge | Das jeweilige Ergebnis geteilt durch den Umsatz. |
| CFO (Operating Cash Flow) | Zahlungsstrom aus der laufenden Geschäftstätigkeit. |
| Capex | Bar bezahlte Investitionen. In der Cashflow-Überleitung als Abfluss, sonst als positiver Betrag. |
| FCF (Free Cashflow) | CFO minus Capex. Kein garantierter nachhaltiger Ertrag. |
| TTM (Trailing Twelve Months) | Summe von vier aufeinanderfolgenden Quartalen. Ein fehlendes Quartal unterbricht die Reihe. |
| SBC (Stock Based Compensation) | Bezahlung in Aktien. Sie mindert den operativen Cashflow nicht, ist wirtschaftlich aber nicht kostenlos. |
| Working Capital | Im Tagesgeschäft gebundenes Geld; gezeigt wird die gemeldete Wirkung auf den Cashflow. |
| EPS | Gewinn je Aktie. Das EPS einer Quartalsmeldung und das verwässerte EPS des Abschlusses können verschieden definiert sein. |
| Forward P/E | Kurs geteilt durch den geschätzten künftigen Gewinn je Aktie. |
| EV/EBITDA | Unternehmenswert samt Schulden geteilt durch das Ergebnis vor Zinsen, Steuern und Abschreibungen. Investitionen bleiben außen vor. |

<a id="roic"></a>
**Kapitalrendite (ROIC).** Der ROIC setzt den operativen Gewinn nach Steuern ins Verhältnis zum investierten Kapital IC, gemittelt aus Anfangs- und Endbestand des Jahres. Er zeigt, wie viel ein Unternehmen auf das Kapital verdient, das in seinem Geschäft gebunden ist.

$$
\mathrm{ROIC} = 100 \cdot \frac{\mathrm{EBIT} \cdot (1 - T_{\text{eff}})}{\tfrac{1}{2}\left( IC_{t-1} + IC_t \right)}
$$

Zinsdeckung ICR und Dividendenrendite DY der letzten zwölf Monate:

$$
\mathrm{ICR} = \frac{\mathrm{EBIT}}{\text{Zinsaufwand}}, \qquad DY_t = 100 \cdot \frac{\sum_{\text{Ex-Tage in } (t - 1\,\mathrm{J},\, t]} D}{P_t}
$$

Die effektive Steuerquote T\_eff gilt nur bei positivem Vorsteuergewinn und zwischen 0 und 100 %. Das investierte Kapital IC enthält Goodwill, F&E wird nicht aktiviert.

<a id="kgv"></a>
**Historisches KGV.** Das Kurs-Gewinn-Verhältnis teilt den Kurs durch den Gewinn je Aktie der vier zuletzt veröffentlichten Quartale. Sein Verlauf zeigt, wie der Markt die Aktie früher bewertet hat.

$$
\mathrm{KGV}_t = \frac{P_t}{\sum_{k=1}^{4} \mathrm{EPS}_{q_k}}
$$

Die Quartals-EPS zählen erst ab dem Folgetag ihrer Veröffentlichung und nur bei positiver Summe. Der historische Median ist eine Orientierung, kein fairer Wert.

<a id="reverse-dcf"></a>
**Reverse DCF.** Der umgekehrte DCF fragt, welches Wachstum der aktuelle Börsenwert bereits einpreist. Das Modell rechnet zehn Jahre mit konstantem Wachstum g und danach 2,5 % ewiges Wachstum. Gesucht ist das g\*, bei dem der Modellwert der Börsenkapitalisierung MC entspricht:

$$
V(g, r) = \sum_{t=1}^{10} \frac{\mathrm{FCF}\,(1+g)^t}{(1+r)^t} + \frac{\mathrm{FCF}\,(1+g)^{10}\,(1 + 0{,}025)}{(r - 0{,}025)\,(1+r)^{10}}, \qquad V(g^*, r) = MC
$$

g\* wird mit dem Brent-Verfahren im Bereich −50 % bis 100 % gelöst, für Renditeforderungen r von 8 bis 12 %. Das Modell nutzt CFO minus Capex als vereinfachten Eigenkapital-Cashflow und ist bewusst getrennt vom FCFF-Modell aus [Kapitel 5](#fundamentale-bewertung). Es läuft nur, wenn Marktkapitalisierung, Aktienzahl und Kurs um höchstens 5 % voneinander abweichen ([exploration/charts.py](exploration/charts.py#build), `equity_value` in [exploration/calculations.py](exploration/calculations.py#equity_value)).

Ist der letzte FCF null oder negativ (etwa in einer Investitionsphase), ist ein Wachstum darauf nicht definiert. Dann zeigt das Thema den FCF F in Jahr 3, den der Börsenwert voraussetzt: Der Cashflow steigt linear vom Basiswert FCF₀ auf F in Jahr 3, wächst danach um 5 % p. a. bis Jahr 10 und anschließend um 2,5 % ewig:

$$
\mathrm{FCF}_t = \mathrm{FCF}_0 + (F - \mathrm{FCF}_0)\,\frac{t}{3} \;\; (t \le 3), \qquad \mathrm{FCF}_t = F \cdot 1{,}05^{\,t-3} \;\; (3 < t \le 10), \qquad \sum_{t=1}^{10} \frac{\mathrm{FCF}_t}{(1+r)^t} + \frac{\mathrm{FCF}_{10}\,(1 + 0{,}025)}{(r - 0{,}025)\,(1+r)^{10}} = MC
$$

F wird mit dem Brent-Verfahren zwischen 0 und MC gelöst; ohne Lösung bleibt der Wert n. v. (`implied_target_fcf` in [exploration/calculations.py](exploration/calculations.py#implied_target_fcf)).

<a id="sec-meldungen"></a>
**Meldungen (SEC).** Die Tabelle gibt es nur für US-Listings, deren Stammaktie geprüft ist. Bei einem ADR oder einer ungeprüften Aktienform, etwa bei einem Wert nur aus der Watchlist ohne eindeutigen geprüften Eintrag in `Instrumente`, nennt die Karte diesen Grund, statt „keine Meldungen“ zu zeigen. Das Archivdokument öffnet sich über den Link in der Tabelle. „Kritisch“ markiert bei 8-K die Items 1.03 (Insolvenz oder Zwangsverwaltung), 2.06 (wesentliche Wertminderungen), 4.01 (Wechsel des Abschlussprüfers), 4.02 (frühere Abschlüsse oder Prüfberichte nicht verlässlich) und 5.02 (Wechsel in Führung oder Aufsichtsgremium). Bei einer kritischen 8-K nennt die Bezeichnung die kritischen Meldeanlässe. Bei normalen 8-K stehen dort die bekannten Bezeichnungen und die Nummern unbekannter Items. Die Spalte „Items“ enthält in beiden Fällen alle gemeldeten Nummern.

Die Formulare NT 10-K und NT 10-Q (verspätete Berichte) sowie 10-K/A und 10-Q/A (geänderte Berichte) gelten ebenfalls als kritisch. Reguläre 10-K und 10-Q sowie die übrigen 8-K-Einreichungen werden als normale Meldungen geführt. Weitere Angaben liefert das [SEC-Formular 8-K](https://www.sec.gov/about/form8-k.pdf).

<a id="analyse-sentiment"></a>
### 6.3 Sentiment

Sentiment zeigt, was Analysten erwarten und was Eigentümer, Insider und der Optionsmarkt melden oder preisen. Analysten-, Eigentümer- und Optionsdaten sind Snapshots; Meldedatum und Abrufdatum sind unterschiedliche Größen.

Die **Analysten-Spanne** reicht von der niedrigsten bis zur höchsten Schätzung und ist kein Konfidenzintervall. Der **Abrufstand** ist der Zeitpunkt unseres Abrufs, der **Meldestichtag** der Zeitpunkt der berichteten Information; beide können weit auseinanderliegen.

| Bereich | Nr. | Diagramm | Rechenweg | Code |
| --- | --- | --- | --- | --- |
| Analysten | 15 | Analysten-Konsens | Kursziele (Minimum, Mittel, Median, Maximum) neben dem Kurs; Anteile der Empfehlungen in % | [exploration/charts.py](exploration/charts.py#build) |
| Analysten | 16 | Kurszieländerungen | letzte 12 gemeldete Änderungen, Kursziel vorher und nachher | [exploration/charts.py](exploration/charts.py#build) |
| Analysten | 25 | Schätzungen und Revisionen | EPS- und Umsatzschätzungen für laufendes und nächstes Geschäftsjahr, EPS-Trend über 90 Tage, Revisionen der letzten 30 Tage | [exploration/charts.py](exploration/charts.py#build) |
| Ergebnisse & Erwartungen | 02 | Kurs und Quartalsergebnisse | Schlusskurs in EUR, am Berichtstag ein Marker mit der EPS-Überraschung | [exploration/charts.py](exploration/charts.py#build) |
| Ergebnisse & Erwartungen | 11 | Reaktion auf Quartalszahlen | Rendite der ersten Sitzung nach der Veröffentlichung und Abstand zu SPY; vor 09:30 New York zählt die Berichtssitzung | [exploration/charts.py](exploration/charts.py#build) |
| Eigentümer & Insider | 18 | Institutionelle Eigentümer | 10 größte gemeldete Anteile, Bestandsänderung relativ zum Vorbericht | [exploration/charts.py](exploration/charts.py#build) |
| Eigentümer & Insider | 17 | Insider-Transaktionen | gemeldete Käufe und Verkäufe der letzten 12 Monate je Monat; nur für bestätigte USD-Listings | [exploration/charts.py](exploration/charts.py#build) |
| Optionen | 19 | Optionsvolatilität | implizite Volatilität gefilterter Calls gegen das Verhältnis von Strike zu Kurs | [exploration/calculations.py](exploration/calculations.py#valid_calls) |

Die EPS-Überraschung S\_EPS vergleicht das berichtete mit dem geschätzten Ergebnis je Aktie:

$$
S_{\mathrm{EPS}} = 100 \cdot \left( \frac{\mathrm{EPS}_{\text{berichtet}}}{\mathrm{EPS}_{\text{geschätzt}}} - 1 \right)
$$

<a id="optionen"></a>
**Optionsvolatilität.** Die implizite Volatilität ist die Schwankung, die der Optionspreis für die Aktie erwartet. Das Diagramm zeigt sie für Calls über dem Verhältnis von Strike K zu Kurs S. Ein Call zählt nur, wenn alle Qualitätsfilter greifen: Bid > 0, Ask ≥ Bid, Open Interest ≥ 10, implizite Volatilität 1 bis 300 % und letzter Handel höchstens 3 Tage alt. Dazu kommen Spread und Strike-Bereich:

$$
m = \frac{K}{S} \in [0{,}8;\ 1{,}2], \qquad \frac{\mathrm{Ask} - \mathrm{Bid}}{(\mathrm{Ask} + \mathrm{Bid}) / 2} \le 0{,}2
$$

<a id="literatur"></a>
## Literatur und Quellen

**Projektdokumente** (Stand Commit `80392da`):

- [docs/TECHNICALS.md](../../docs/TECHNICALS.md): technische Kennzahlen und Gesamtabnahme #157
- [docs/PRICE_PERIODS.md](../../docs/PRICE_PERIODS.md): Kursperioden und Lückenregeln
- [docs/EUR_VALUATION.md](../../docs/EUR_VALUATION.md) und [docs/PERSONAL_RETURNS.md](../../docs/PERSONAL_RETURNS.md): Bewertung und Rendite seit Kauf
- [docs/TREEMAP.md](../../docs/TREEMAP.md): Treemap, Farbskala und Kennzahlen
- [docs/DEPOT_PERFORMANCE.md](../../docs/DEPOT_PERFORMANCE.md): Gesamtergebnis, ETF-Vergleich und Depotrisiko
- [docs/DCF_CALCULATION.md](../../docs/DCF_CALCULATION.md), [docs/PRICE_COMPARISON.md](../../docs/PRICE_COMPARISON.md) und [docs/adr/0010-innerer-wert-fcff.md](../../docs/adr/0010-innerer-wert-fcff.md): FCFF-DCF und Kursvergleich
- [docs/EXPLORATION.md](../../docs/EXPLORATION.md): Technik, Fundamental und Sentiment
- [docs/ECONOMIC_CALENDAR.md](../../docs/ECONOMIC_CALENDAR.md): Wirtschaftskalender

**Fachliteratur** (aus dem Gedächtnis zitiert, nicht online geprüft):

- Brent, R. P. (1973): Algorithms for Minimization without Derivatives. Englewood Cliffs: Prentice-Hall. Nullstellensuche im Reverse DCF (6.2).
- Damodaran, A. (2012): Investment Valuation. 3. Aufl., Hoboken: Wiley. DCF-Grundlagen (5.1).
- Graham, B.; Dodd, D. (1934): Security Analysis. New York: McGraw-Hill. Sicherheitsmarge (5.4).
- Jegadeesh, N. (1990): Evidence of Predictable Behavior of Security Returns. Journal of Finance 45 (3), 881–898. Kurzfristige Umkehr, Grund für den ausgeklammerten Monat (4.3).
- Jegadeesh, N.; Titman, S. (1993): Returns to Buying Winners and Selling Losers. Journal of Finance 48 (1), 65–91. Momentum (4.3).
- Koller, T.; Goedhart, M.; Wessels, D. (2020): Valuation – Measuring and Managing the Value of Companies. 7. Aufl., Hoboken: Wiley. Werttreiberformel und Eigenkapitalbrücke (5.1).
- Murphy, J. J. (1999): Technical Analysis of the Financial Markets. New York: New York Institute of Finance. Gleitende Durchschnitte, Unterstützungen, Kreuzungen (4.1, 4.5, 4.7).
- Shneiderman, B. (1992): Tree Visualization with Tree-Maps: 2-d Space-Filling Approach. ACM Transactions on Graphics 11 (1), 92–99. Treemap (2.2).
- Wilder, J. W. (1978): New Concepts in Technical Trading Systems. Greensboro: Trend Research. RSI (4.6).
- W3C (2018): [Web Content Accessibility Guidelines (WCAG) 2.1](https://www.w3.org/TR/WCAG21/). Kontrastverhältnis (2.2).
