# Technik, Fundamental und Sentiment: Financial Pipeline in Streamlit

Die Ansichten **Technik**, **Fundamental** und **Sentiment** stehen in der Navigation nach
**Watchlist** und vor **Märkte** (nur live) und **Handbuch**. Sie gliedern 39 Themen
nach Methode. Die Karten zeigen Plotly-Charts oder interaktive Tabellen und bieten
CSV-Downloads. Die Originalskripte, PNGs und die eingefrorene
Baseline im Pipeline-Repository bleiben unverändert.

![Unternehmensanalyse vor der Aufteilung in drei Ansichten, ausschließlich synthetische Daten](images/exploration-demo.png)

## Start

```sh
uv sync --locked
uv run --locked streamlit run app.py
```

Unter **Ansicht** beispielsweise **Technik** auswählen. Standardmäßig läuft das
Dashboard vollständig offline mit deutlich markierten synthetischen Beispielen.
Bekannte Symbole im Demo-Modus stehen **nicht** für echte Marktdaten.

Im lokalen und produktiven Modus gilt der Loopback- bzw. Besitzerschutz.
Die Unternehmensauswahl stammt aus der Kerndatei des veröffentlichten Snapshots.
Sie enthält die vom Pi registrierten Unternehmen aus Standardauswahl, Depot und Watchlist.
Microsoft (MSFT) ist in der Demo die Startauswahl, Oracle (ORCL), Alibaba (9988.HK)
und SAP (SAP.DE) sind als Vergleiche vorausgewählt.

Die App lädt die Analysedatei beim ersten Aufruf eines Unternehmens. Für Vergleichsthemen
lädt sie auch die Dateien der gewählten Vergleichswerte. Sie hält die Dateien nach ihrem
Inhaltsnamen in einem begrenzten Cache. Änderungen an Währung, Renditebasis und Zeitraum
verwenden die gespeicherten Varianten oder schneiden gespeicherte Zeitreihen zu.
Ohne Vergleichsauswahl zeichnet die App die gespeicherte Variante des Hauptunternehmens.
Der Titel „Analysedaten noch nicht berechnet“ erscheint bei einer fehlenden oder leeren
Datei zusammen mit dem Zeitpunkt des letzten Laufs. **Aktualisieren** liest den
veröffentlichten Stand erneut.

Am Seitenende stehen drei getrennte aufklappbare Bereiche: **Glossar – Kennzahlen**,
**Glossar – Diagramme** und **Glossar – Datenquellen**. Sie bleiben auch bei
fehlgeschlagenen Abrufen und nicht verfügbaren Analysen erreichbar.
[Glossar und unverändertes Pipeline-Original](glossary.md).

## Umsatz in den Fundamentalthemen

Die Diagramme und umsatzbezogenen Kennzahlen verwenden je Geschäftsjahr oder
Quartal den gemeldeten Gesamtumsatz (`Total Revenue`). Fehlt er, ergibt sich der
Umsatz aus Bruttogewinn plus Umsatzkosten, sofern beide Werte vorliegen.
`Operating Revenue` ist dafür ausgeschlossen. Ohne Umsatzquelle bleibt die
Berichtsperiode eine Lücke, auch bei Margen und umsatzbezogenen Quoten.
Das Vorjahreswachstum setzt auch einen positiven Umsatz zum entsprechenden
Vorjahreszeitpunkt voraus.
Hat keine Periode eine Umsatzquelle, entfallen die Diagramme der Quoten; die
Kachel **FCF-Marge** zeigt dann „n. v.“ mit dem Grund.

## Gestaltung und Navigation

Die Seite ist wie die Startseite **Märkte im Überblick** aufgebaut und zeigt
mehrere Grafiken gleichzeitig:

1. **Kopf:** Unternehmensname als Überschrift, rechts daneben **Unternehmen** und
   **Vergleichswerte (max. 3)**. Symbol und Handelswährung stehen darunter. Der Datenstand steht im Banner.
2. **Kennzahlen:** sechs Kacheln mit Kurs (1 Jahr, Sparkline), Abstand zum
   52-Wochen-Hoch, KGV, FCF-Marge, ROIC und Dividendenrendite. KGV, FCF-Marge, ROIC
   und Dividendenrendite werden über dieselbe Themenberechnung wie die Charts
   ermittelt (`exploration/summary.py`) und erben deren Prüfungen. Scheitert eine
   Prüfung, zeigt die Kachel **n. v.**, der Grund steht im Tooltip. Das KGV gilt
   daher wie das Thema „Historisches KGV“ nur für geprüfte US-Handelsplätze.
   KGV, FCF-Marge und ROIC zeigen immer die **jüngste Periode**: Ist sie dort
   ungültig (z. B. negatives TTM-EPS, Vorsteuerverlust, fehlender Umsatz), steht
   **n. v.** mit Grund statt eines älteren Werts. Die Veränderung zur Vorperiode
   erscheint nur, wenn auch die direkt vorangehende Periode gültig ist. Die
   Dividendenrendite wird direkt aus Ex-Dividenden und Kurs berechnet und hängt
   nicht an der Ausschüttungsquote. Meldet Yahoo eine leere Dividendenhistorie,
   steht **keine**; scheitert der Abruf, steht **n. v.**
   Bei weniger als einem Jahr Kurshistorie nennt die Kurskachel das tatsächliche
   Startdatum. „Abstand zum Hoch“ verwendet dieselbe 52-Kalenderwochen-Regel wie
   Depot und Watchlist (`technicals.high_52w_distance`: letzter abgeschlossener
   splitbereinigter Schlusskurs gegen das höchste Schlussniveau der letzten
   52 Kalenderwochen in Handelswährung, ohne laufende Sitzung und Intraday-Spitzen;
   lückenfreie kürzere Historien werden ausdrücklich mit „seit TT.MM.JJJJ“ statt
   „52 Wochen“ ausgewiesen, Lücken oder fehlende Schlusskurse ergeben **n. v.**).
3. **Steuerleiste:** **Bereich**, **Währung**, **Renditebasis** und **Zeitraum**
   (6 Monate, 1, 3 oder 5 Jahre) sind bei den Chartthemen sichtbar.
   **Meldungen** verwendet ein festes Fenster ohne Steuerleiste.
   Ein Segment lässt sich nicht abwählen. Der Bereich **Signale** zeigt keine Themen
   und blendet Währung, Renditebasis und Zeitraum aus; ihre Werte bleiben erhalten. Währung, Renditebasis und Zeitraum gelten für Kurs- und
   Marktvergleiche. „Trend und Unterstützungen“, „RSI (14)“, „MACD (12/26/9)“
   und die beiden Volatilitätskarten nutzen splitbereinigte Kurse in Handelswährung
   (der Zeitraum gilt). „Kurs in
   Euro“ und „Kurs und Quartalsergebnisse“
   zeigen stets den splitbereinigten, nicht dividendenbereinigten Kurs in EUR (der
   Zeitraum gilt), „Kerzen und Volumen“ 60 Handelstage und das Volumenprofil 252
   Handelstage in Handelswährung. Der Zeitraum gilt für relatives Volumen und OBV.
   „Reaktion auf Quartalszahlen“ zeigt USD-Gesamtrenditen gegen SPY über die volle
   Historie, „Historisches KGV“ die volle Historie, „Dividende und Deckung“ fünf
   Jahre, Monatsrenditen die letzten zwölf vollständigen Monate.
   Geschäftszahlen bleiben in Berichtswährung.
4. **Themenkarten:** Bereiche mit Diagrammen zeigen die Karten im 2-Spalten-Raster
   (auf schmalen Displays untereinander). „Meldungen“ zeigt die Tabelle über die
   gesamte Breite. Die Diagrammkarten enthalten den Haupt-Chart und eine Zeile
   Kernaussage, die automatisch aus der Hauptreihe
   entsteht (letzter Wert mit Datum und Veränderung; bei Berichtsperioden wird
   das Vergleichsdatum genannt, damit Lücken sichtbar bleiben). Ohne datierte
   Reihe, bei „Insider-Transaktionen“ oder bei einem Fehler steht dort der erste
   Satz der Methodik-Notiz. Weitere Panels, Tabellen, CSV-Download und
   Notiz liegen eingeklappt unter **Details**.

Alle drei Ansichten teilen sich Unternehmen, Vergleichswerte, Währung, Renditebasis
und Zeitraum. Jede merkt sich ihren zuletzt geöffneten Bereich, auch beim Wechsel ins
Handbuch. Die Nummern 1 bis 29 entsprechen den Themen der Financial-Pipeline-V4.
Die eigenen Technik-Themen belegen 30 bis 38, die SEC-Meldungen Nummer 39.

| Ansicht | Bereich | Themen |
| --- | --- | --- |
| Technik | Signale | keine (Signalkarte) |
| Technik | Trend & Marken | 30 |
| Technik | Momentum | 31, 32, 33 |
| Technik | Volatilität | 34, 35 |
| Technik | Volumen | 4, 36, 37, 38 |
| Technik | Rendite & Risiko | 1, 5, 6, 7, 8, 13 |
| Fundamental | Geschäft | 10, 9, 3, 29, 22, 28 |
| Fundamental | Kapital & Bilanz | 20, 21, 23, 24, 14 |
| Fundamental | Bewertung | 26, 12, 27 |
| Fundamental | Meldungen | 39 |
| Fundamental | Innerer Wert | keine (Bewertungsübersicht mit eigener Aktienauswahl, [Doku](VALUATION_OVERVIEW.md)) |
| Sentiment | Analysten | 15, 16, 25 |
| Sentiment | Ergebnisse & Erwartungen | 2, 11 |
| Sentiment | Eigentümer & Insider | 18, 17 |
| Sentiment | Optionen | 19 |

Die Rechenwege erklärt das [Handbuch](../src/portfolio_dashboard/handbook.md): Technik in
Kapitel 4 und 6.1, Fundamental in 6.2 (Innerer Wert in Kapitel 5) und Sentiment in 6.3.

**Meldungen** zeigt für die gewählte Aktie Einreichungsdatum, Formular, Items, Bezeichnung,
Kennzeichen und einen Link zum Primärdokument. Unter „Details“ steht der CSV-Download.
Die Tabelle enthält höchstens 50 Einreichungen, neueste zuerst, vom UTC-Datum des
Snapshots (`retrieved_at`) bis einschließlich 365 Kalendertage davor. Sie enthält 8-K,
10-K, 10-Q sowie die zugehörigen verspäteten und geänderten Jahres- und Quartalsberichte.
Die Einstufung erklärt das [Handbuch](../src/portfolio_dashboard/handbook.md#sec-meldungen).

Der Abruf verwendet [SEC EDGAR Submissions](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
für bestätigte US-Listings mit geprüfter Stammaktie und CIK. Der Client verwendet `SEC_USER_AGENT` und die gemeinsame
Abrufdrosselung. Der Prozess speichert das Ergebnis jedes Abrufversuchs pro Ticker,
User-Agent und UTC-Tag in einem begrenzten Cache. Ohne US-Listing oder CIK erscheint „Noch nicht angebunden“
(`edgar_us_only` bzw. `edgar_cik_not_found`). Als ADR gekennzeichnete Listings zeigen ebenfalls
„Noch nicht angebunden“ (`edgar_adr_unsupported`). Ist die Aktienform nicht geprüft, meldet
die Karte „Noch nicht angebunden – Aktienform ungeprüft“ (`edgar_equity_form_unknown`).
Das betrifft Werte, die nur aus der Watchlist stammen, sofern die Tabelle `Instrumente`
keine eindeutige geprüfte Zeile mit gleichem Yahoo-Symbol, Handelsplatz und gleicher Währung
samt `aktienform` führt: Ein ADR ohne 8-K, 10-K und 10-Q sähe sonst wie ein Unternehmen ohne
Meldungen aus. In diesem Fall gibt es keinen Abruf, und früher gespeicherte Einreichungen
werden nicht angezeigt. Die SEC-Fundamentaldaten des Nachtlaufs bleiben davon unberührt.
Ohne User-Agent meldet die Karte `edgar_user_agent_missing`. Der Demo-Modus zeigt für
US-Listings mit geprüfter Stammaktie erfundene Einreichungen.

**Signale** ist der erste Bereich von Technik und öffnet beim ersten Besuch. Er zeigt
unter den Kennzahlen eine Signalkarte der gewählten Aktie mit dreizehn Feldern in fünf
Zeilen: Trend, Kurs, RSI (14); SMA20, SMA50, SMA200 (je mit dem Abstand des Kurses in %);
nächste Unterstützung und nächster Widerstand (je mit Stärke und Abstand zum Kurs),
Abstand zum 52-Wochen-Hoch; Golden/Death Cross, SMA200-Status, Momentum 12–1;
Boden-Kandidat. Liegt der Kurs auf seinem Höchststand, steht beim Widerstand
„n. v. – kein Widerstand über dem Kurs“. Die Werte kommen aus denselben
Funktionen wie die Spalten in Depot und Watchlist (`technicals.technical_signals` für die
Schlussreihe, `daily_sma200`, `momentum_12_1`, `high_52w_distance` und
`experimental_bottom_candidate` für abgeschlossene Sitzungen); die Umsetzung steht in
`exploration/technical_card.py`. Basis sind die splitbereinigten Schlusskurse des
geladenen Snapshots in Handelswährung, nicht die Währungsauswahl der Steuerleiste;
„jetzt“ ist der Abrufzeitpunkt des Snapshots, nie die Uhrzeit des Aufrufs. Jedes Feld
zeigt ein ⓘ mit dem passenden Handbuchabschnitt. Ist ein Wert nicht berechenbar, steht
**n. v.** mit deutschem Grund, nie 0. Hat die Börse des Titels keinen Sitzungskalender,
zeigen SMA200-Status, Momentum 12–1, Boden-Kandidat und Abstand zum 52-Wochen-Hoch
„n. v. (Börsenkalender unvollständig)“; Trend, Durchschnitte, RSI, Unterstützung,
Widerstand und Kreuzung bleiben sichtbar. Bei weniger als 200 Schlusskursen sind Trend, SMA200,
Kreuzung und 52-Wochen-Hoch „n. v. (zu kurze Kurshistorie)“.

**Trend & Marken** folgt auf Signale und zeigt Thema **30 („Trend und
Unterstützungen“)**: den splitbereinigten Schlusskurs im gewählten Zeitraum der
Steuerleiste in Handelswährung zusammen mit SMA20, SMA50 und SMA200 aus der
gesamten geladenen Historie (`exploration/calculations.py:trend_moving_averages`).
Kreuzungen von SMA50 und SMA200 im sichtbaren Fenster werden als „Golden Cross“
bzw. „Death Cross“ mit Datum im Hover markiert. Die Unterstützungszonen aus
`technicals.technical_signals` liegen als waagerechte Bänder mit „Stärke n“
hinter dem Kurs, die nächste Unterstützung (`next_support`) ist hervorgehoben.
Die Widerstandszonen (`resistance_zones`, Handbuch 4.9) liegen als Bänder in einer
zweiten Farbe (rot) über dem Kurs, der nächste Widerstand (`next_resistance`) ist
ebenso hervorgehoben. Die Kernaussage fasst Trendklasse, nächste Unterstützung und
nächsten Widerstand in einem Satz zusammen; bei weniger als 200 Handelstagen
entfällt die SMA200-Linie und die Karte nennt „SMA200 n. v. – weniger als 200
Handelstage“. Das ⓘ der Karte verweist auf die Handbuchabschnitte 4.1, 4.5, 4.9
und 4.7.

**Momentum** zeigt drei Themen, die Stärke und Richtung der Kursbewegung über die Zeit
statt nur als letzten Wert darstellen:

- **31 „RSI (14)“:** der Wilder-RSI als Linie im gewählten Zeitraum mit Marken bei 30
  (überverkauft) und 70 (überkauft). Die Glättung läuft über die gesamte geladene
  Historie und ist erst danach auf den Zeitraum zugeschnitten
  (`exploration/calculations.py:rsi_series`); der letzte Wert entspricht auf zwei
  Nachkommastellen dem RSI der Signalkarte (`technicals.rsi`). Das ⓘ führt zu 4.6.
- **32 „MACD (12/26/9)“:** MACD (EMA12 − EMA26), Signallinie (EMA9 des MACD) und
  Histogramm; die EMAs starten beim ersten Schlusskurs der Historie
  (`calculations.macd_frame`). Marker zeigen, wo der MACD die Signallinie nach oben
  oder unten kreuzt; die erste Sitzung zählt nie als Kreuzung. Das ⓘ führt zu 4.10.
- **33 „Relative Stärke zum S&P 500“:** RS = 100 · (P_t / P_0) / (B_t / B_0) mit dem
  ersten gemeinsamen Handelstag des Zeitraums als Start, dazu ihr SMA50. RS und SMA50
  werden über die gesamte gemeinsame Historie berechnet und mit demselben Faktor auf
  Start = 100 umgerechnet (`calculations.relative_strength`). Benchmark ist SPY bei der
  Renditebasis „Gesamtrendite-Näherung“ und ^GSPC bei „Kursrendite“, umgerechnet wie
  Thema 13 mit der gewählten Währung (`data.prices`). Fehlt die Benchmark im Snapshot,
  zeigt nur diese Karte „n. v.“ mit Grund; RSI und MACD bleiben sichtbar. Bei weniger
  als 50 gemeinsamen Handelstagen entfällt der SMA50. Das ⓘ führt zu 4.11.

Nur die Relative Stärke folgt der Währungs- und der Renditeauswahl; RSI und MACD
rechnen in Handelswährung. Keines der drei Themen ist eine Anlageempfehlung.

**Volatilität** verwendet die geladene Kurshistorie in Handelswährung. Der Zeitraum
begrenzt die Anzeige nach der Berechnung.

- **34 „Bollinger-Bänder (20, 2)“** zeigt den Kurs, den SMA20 und die Bänder bei
  SMA20 ± 2 Populationsstandardabweichungen derselben 20 Schlusskurse.
  Das zweite Panel unter „Details“ zeigt den Bandabstand als Prozentsatz des
  SMA20. „Squeeze“ markiert das Minimum über 126 berechenbare Bandbreiten bis
  einschließlich der jeweiligen Sitzung. Bei weniger als 20 Schlusskursen steht
  „n. v.“ mit Grund. Das ⓘ führt zu 4.12.
- **35 „ATR (14) und Stop-Abstand“** startet beim Mittel der ersten 14 True Ranges
  einschließlich Hoch minus Tief am ersten Tag und glättet danach nach Wilder.
  Die Karte nennt 2 × ATR in Handelswährung und als Prozentsatz des Schlusskurses.
  Sie zeichnet den Schlusskurs abzüglich dieses Abstands als gestricheltes
  Stop-Niveau. Bei weniger als 14 Sitzungen oder ungültigen Hoch-, Tief- oder
  Schlusskursen steht „n. v.“ mit Grund. Das ⓘ führt zu 4.13.

**Volumen** ergänzt die Kerzen (4) um drei Karten aus der geladenen Tageshistorie.
Das Volumen wird in Aktien gemessen.

- **36 „Relatives Volumen“** teilt das Tagesvolumen durch den Durchschnitt der 50
  vorherigen gültigen Volumina. Die Referenzlinie steht bei 1. Das ⓘ führt zu 4.14.
- **37 „On-Balance-Volume (OBV)“** startet bei 0 und summiert Tagesvolumina mit dem
  Vorzeichen der Kursänderung seit der vorherigen gültigen Sitzung. Die Kurve steht
  unter dem Schlusskurs in Handelswährung. Das ⓘ führt zu 4.15.
- **38 „Volumenprofil“** ordnet die Volumina der jüngsten 252 Sitzungen nach ihrem
  typischen Preis 24 gleich breiten Stufen zu. Kurs und Profil teilen die Preisachse.
  Point of Control, 70-%-Value-Area und aktueller Schlusskurs sind markiert.
  Bei mehr als 20 % fehlendem oder ungültigem Volumen steht „n. v.“ mit Grund.
  Das ⓘ führt zu 4.16.

Die Themen erscheinen in der jeweiligen Ansicht genau einmal. Der Bereich ist ein Segment-Schalter
wie auf der Startseite und kein `st.tabs`: so berechnet ein Rerun nur die Themen
des sichtbaren Bereichs. Mehrere Kennzahlen eines Themas stehen in getrennten
Panels, niemals auf einer Doppelachse. Die Karten zeigen die Figuren aus
`charts.py` in einheitlicher Höhe (280 px); die Chartlogik bleibt unverändert.
Hover, Zoom und Legendenauswahl funktionieren direkt in Plotly. Tabelle und
Download machen die Zahlen auch ohne Hover erreichbar.

Die CI 1.3 liegt unter `src/portfolio_dashboard/ci.json`. `design.py` verwendet die
Tokens für Plotly und die Dashboard-Oberfläche. Die Treemap behält ihre fachliche
Farbzuordnung (Rot/Grau/Grün); Typografie, Flächen, Kennzahlenkarten und Kopfzeile
folgen nun derselben CI. Questrial wird lokal inklusive OFL-Lizenz unter `static/`
geliefert; keine Google-Fonts-Anfrage beim App-Aufruf. Die Streamlit-Theme-Datei
enthält die entsprechenden Grundfarben. Bei einer CI-Aktualisierung diese Datei
zusammen mit den Tokens abgleichen.

**Warum Plotly?** Bereits im Dashboard vorhanden, native Kerzen, Wasserfälle,
Heatmaps, Hover und Bildexport. Altair wäre für verknüpfte statistische Selektionen
interessant; ECharts für spezielle Interaktionen bei sehr großen Datenmengen.
Für diese Finanzanalysen entsteht durch eine zweite Chart-Bibliothek kein klarer
Mehrwert. Matplotlib bleibt im Pipeline-Projekt für statische Exportgrafiken.

## Datenregeln und Herkunft

Ausgangsstand: [Financial Pipeline, Commit 52133fc](https://github.com/FelixSchramm/real-time-stock-market-pipeline/tree/52133fcaba5a734567880cab191a826d1ade6bab/data_exploration/v4).
`calculations.py` übernimmt die V4-Rechenfunktionen; `data.py` übernimmt die
Statement-/FX-Konventionen mit einem neuen sessionbasierten Abruf. `charts.py`
portiert `business.py` und `market.py` ohne Matplotlib-Abhängigkeit.

- FX nur aus vorherigen Beobachtungen, maximal sieben Tage. Keine Zukunftskurse,
  keine aufgefüllten Aktienkurse. Native EUR/USD-Reihen brauchen keinen unnötigen FX-Abruf.
- EUR/USD und Kurs-/Gesamtrenditewahl gelten für die Vergleichsanalysen.
  Geschäftszahlen verwenden die gemeldete Berichtswährung und tatsächlichen
  Berichtsperioden. Kursdiagramme verwenden die bestätigte Handelswährung.
  Nicht bestätigte Untereinheiten oder fehlende FX-Reihen führen zu **n. v.**.
- Gesamtrendite ist eine Näherung aus `Adj Close`, ohne persönliche Steuern/Gebühren.
- TTM erfordert vier aufeinanderfolgende Quartale. FCF wird gegen CFO minus
  absoluten Cash-Capex geprüft (Toleranz `rtol=0,002`, `atol=1 Mio.`). Fehlende
  Felder werden nicht als null interpretiert. In den Themen 14, 22, 23 und 24
  erscheint der jährliche FCF nur für Perioden, in denen Capex vorhanden ist und
  zur Anbieterzeile passt; qualifiziert keine Periode, entfällt die FCF-Reihe
  (und ein dadurch leeres Panel, nicht die ganze Karte). Wird mindestens ein
  berichteter FCF ausgeblendet, ergänzt der Hinweis: „FCF n. v. für Perioden, in
  denen Capex fehlt oder nicht zum operativen Cashflow passt.“
- Drawdown-Linie nutzt die geladene Vorgeschichte, die Risikoübersicht unterscheidet
  Zeitraum-Drawdown und Abstand zum Zehnjahreshoch. Jede Zeile der Risikoübersicht
  nutzt das eigene Kursfenster bis zum letzten verfügbaren Handelstag des Unternehmens.
  Bei einem späteren Börsenstart beginnt nur die betroffene Zeile später. Fehlt
  dieser Zeile ein zweiter Kurs im Fenster, bleiben ihre Werte mit Grund offen.
- KGV verwendet bekannte Quartals-EPS erst ab dem Folgetag; fehlende Quartale
  unterbrechen die TTM-Basis. Median ist ausdrücklich kein fairer Wert. KGV und
  Earnings-Reaktionen sind nur für die geprüften US-Handelsplätze angebunden.
  KGV und Reverse DCF benötigen gleiche Kurs-/Berichtswährung und eine bestätigte
  Aktienbasis; unbestätigte Aktien-/ADR-Zuordnungen bleiben nicht verfügbar.
  Für Banken (`banks-*`), Versicherer (`insurance-*`) und REITs (`reit-*`) ist
  der Reverse DCF (Thema 27) über die gemeinsame Zuordnung
  `exploration/data.py:BLOCKED_INDUSTRIES` gesperrt (`n. v. – Bei … ist
  CFO − Capex kein freier Cashflow; der Reverse DCF ist dafür nicht geeignet.`);
  ein fehlender `industryKey` sperrt die Karte anders als in der Ad-hoc-Analyse
  nicht.
- Reverse DCF bleibt ein vereinfachter Eigenkapital-Cashflow-Proxy aus V4.
  Er ersetzt **nicht** den bestehenden FCFF-Rechenkern unter **Fundamental › Innerer Wert**.
  Bei positivem FCF-Basiswert zeigt er das im Preis implizierte Wachstum
  (`implied_growth`). Ist der Basiswert null oder negativ (etwa in einer
  Investitionsphase), ist ein Wachstum darauf nicht definiert; dann zeigt er je
  Eigenkapitalrendite 8 bis 12 % den im Preis implizierten FCF in Jahr 3
  (`implied_target_fcf`): linearer Anstieg vom Basiswert bis Jahr 3 (3 Anlaufjahre),
  danach 5 % Wachstum p. a. bis Jahr 10, danach 2,5 % ewiges Wachstum. Gesucht wird
  F zwischen 0 und dem Börsenwert (`brentq`); ohne Lösung bleibt der Wert **n. v.**
  Die Parameter stehen im Hinweis des Themas.
- Geschäftssegmente zeigen **Noch nicht angebunden**: Yahoo liefert keine
  einheitliche Segmenttabelle. Die feste Microsoft-Berichtstabelle der alten
  Analyse wird nicht für andere Unternehmen angezeigt.
- Insider-Transaktionswerte benötigen bestätigte USD-Werte eines US-Listings.
  Marktvergleiche mit SPY/QQQ bzw. S&P 500/Nasdaq-100 sind ausdrücklich US-Referenzen.
- Analysten-, Eigentümer- und Optionsdaten sind Snapshots. Meldedatum und
  Abrufdatum sind unterschiedliche Größen; Optionsquotes werden auf Qualität gefiltert.
- **Kurszieländerungen** (Thema 16) tragen nur dann die Einheit `USD`, wenn das Listing
  an einem US-Börsenplatz (`US_VENUE_HOURS`) in `USD` notiert; sonst lautet die Einheit
  „Währung unbestätigt“ mit dem Hinweis, dass Yahoo keine Währung für diese Kursziele
  nennt und sie von der Handelswährung abweichen kann.

## Theme-Daten

Ein Thema wird als `ThemeData` gespeichert (`exploration/theme_data.py`). Es enthält
nur Daten und Zeichenhinweise, die an keine Diagramm-Bibliothek gebunden sind. Der Pi
rechnet ein Thema einmal (`charts.compute_theme`) und speichert es mit `to_json()`.
Die App liest es mit `ThemeData.from_json()` und zeichnet es mit `render_theme`
(Plotly, Farben aus `design.py`). Die geplante Web-App (#208) zeichnet dieselben
Daten mit SVG. `render_theme` unterscheidet nur Panel- und Overlay-Arten, nie die
Themennummer. Es importiert keine Rechenmodule (`calculations`, `technicals`, `dcf`,
`exploration/data`); ein statischer Test prüft beides. Braucht ein Thema mehr, bekommt
es eine neue Art, die hier dokumentiert wird.

`build(...)` zeichnet alle Themen über `render_theme`. Für die Vergleichsthemen
5, 6, 7, 8 und 13 bereitet `comparison_data` pro Unternehmen und Variante
(EUR/USD × Kurs-/Gesamtrendite) ein `ComparisonData` vor. Das Format speichert
konvertierte Tageskurse, Drawdowns seit dem Hoch der geladenen Historie, die
letzten zwölf vollständigen Monatsrenditen sowie Risikozeilen und Marktvergleiche
für 6, 12, 36 und 60 Monate. Der typisierte Codec speichert die Reihen mit
ISO-Daten und expliziten Lücken. Jeder Marktvergleich steckt als `ThemeData`-JSON
in der Variante. Die Vergleichskarten teilen die vorbereiteten Varianten
innerhalb eines Seitenaufbaus.

`render_comparison` bringt gespeicherte Varianten ohne Streamlit in `ThemeData`-Form.
Thema 5 setzt die Kurse an den gemeinsamen Handelstagen auf Start = 100. Thema 7
zeigt die gespeicherten Drawdowns auf den nativen Handelstagen innerhalb der
gemeinsamen Fenstergrenzen. Die Themen 6 und 8 stellen die vorbereiteten Zeilen
untereinander. Bei unterschiedlichen Abrufmonaten zeigt Thema 6 die zwölf
Monate bis zum jüngsten gespeicherten Monatsende. Für Thema 13 steht das
Hauptunternehmen an erster Stelle der Auswahl. Seine beiden US-Benchmarks
müssen an dessen Start- und Endhandelstag vorliegen. Kurstage mit mehreren
Werten machen den Marktvergleich ungültig.

Außerhalb der Vergleichsthemen reicht `build(...)` das Ergebnis von
`compute_theme` direkt an den Renderer weiter. Die Technik-Indikatoren nutzen
die reinen Funktionen in `exploration/calculations.py` und `technicals.py`.

Die Signalkarte hat ein eigenes Format `SignalCardData`. `compute_signal_card`
bereitet die Anzeigetexte in Handelswährung zum Stichtag `retrieved_at` vor.
`to_json()` und `from_json()` verwenden den typisierten Speicher-Codec.
Jedes Feld in `fields` enthält `label`, `value`, den Handbuchanker `anchor`
sowie optional `detail` und den Grundcode `reason`. Fehlen die Kursdaten für
die gesamte Karte, ist `fields` leer und `reason` enthält den deutschen Warntext.
`render_signal_card` zeichnet die geordneten Felder und die Handbuchlinks oder
zeigt den Warntext. Ein Test prüft die Anzeige nach der JSON-Rundreise.

**Felder.** `ThemeData` hat `number`, `title`, `status` (`ok` oder `unavailable`),
`reason` (deutscher Grund bei `unavailable`), `note`, `takeaway`, `panels` und
`source` (Quellenangabe). Ein
Panel hat `kind`, `title`, `unit`, `x_type` (`date`, `category` oder `number`),
`x_name`, `series`, `overlays`, die optionalen Zeichenhinweise `x_title`,
`y_title`, `y2_title`, `height`, `heatmap`, `steps`, `label_type` sowie die
Tabellenfelder `labels`, `columns`, `column_types` und `rows`. Eine Reihe hat
`name`, `x`, `y`, `axis` (`y` oder `y2`), `pane` (0 = Hauptbereich, 1 = unterer
Bereich, etwa für Volumen) und optional `color`, `kind` (`line`, `bar`, `open`,
`high`, `low`, `close` für gemischte Panels wie Thema 4 und 23) und `text`
(Hover-Text je Punkt).

**JSON.** Datumswerte stehen als ISO-Text (`2026-10-30`, mit Uhrzeit nur wenn nötig),
Zahlen als JSON-Zahlen und Lücken als `null`. Exakte Werte (`Decimal`) stehen als Text,
in Tabellen mit dem Spaltentyp `decimal`. Die SEC-Tabelle speichert das Einreichungsdatum
als `calendar_date`, die Kritisch-Markierung als `boolean` und Dokument-URLs als `link`.
Andere Texte in einer Reihe machen das Thema `unavailable`. NaN und Unendlich werden nie
geschrieben.

**Farben** sind CI-Namen, nie Hex-Werte: `categorical:<i>` (Platz in der Palette),
`up`, `down`, `neutral`, `secondary` und `axis`. Ohne `color` gilt `categorical:<Position der
Reihe im Panel>`. Farbskalen heißen ebenfalls nach ihrem CI-Namen (derzeit
`diverging_returns`). Die Hex-Werte ordnen nur `design.token_color` und
`design.color_scale` zu.

**Details.** Bei einem Diagramm bilden die Reihen auch die Detailtabelle: eine Spalte
je Reihe, Zeilen nach `x`, Indexname `x_name`. Hat ein Diagramm eigene Tabellenfelder,
zeigen die Details stattdessen diese Zeilen.

### Panel-Arten

Die Beispiele sind gekürzt; Felder mit Standardwert fehlen.

`line` – Linien, eine je Reihe (Thema 1):

```json
{"kind": "line", "title": "Demo-Unternehmen · unbereinigter Schlusskurs", "unit": "EUR",
 "x_type": "date",
 "series": [{"name": "MSFT", "x": ["2026-10-29", "2026-10-30"], "y": [166.36, 166.56],
             "color": "categorical:1"}]}
```

`bar` – gruppierte Balken (Thema 3):

```json
{"kind": "bar", "title": "Einzelperioden", "unit": "Mrd. USD", "x_type": "date",
 "series": [{"name": "Operativer CF", "x": ["2026-03-31", "2026-06-30"], "y": [24.03, 24.75]},
            {"name": "Free Cashflow", "x": ["2026-03-31", "2026-06-30"], "y": [16.02, 16.5]}]}
```

`stack` – gestapelte Balken (Thema 15):

```json
{"kind": "stack", "title": "Empfehlungsanteile", "unit": "%", "x_type": "category",
 "x_name": "period",
 "series": [{"name": "strongBuy", "x": ["-1m", "0m"], "y": [29.03, 31.25]},
            {"name": "buy", "x": ["-1m", "0m"], "y": [45.16, 50.0]}]}
```

`scatter` – einzelne Punkte mit Hover je Punkt (Themen 11, 15, 19); optionale
`text`-Listen liefern die Hover-Texte, `x_title`/`y_title` benennen die Achsen und
`label_type` erhält bei numerischer x-Achse einen Datumsindex der Detailtabelle:

```json
{"kind": "scatter", "title": "Aktuelle Kursziele und Kurs", "unit": "USD",
 "x_type": "category",
 "series": [{"name": "USD", "x": ["high", "current"], "y": [236.05, 181.58]}]}
```

`candle` – OHLC-Kerzen (`kind`: `open`, `high`, `low`, `close`) mit optionalen
Linien auf `pane` 0 und Volumenbalken auf `pane` 1 (Thema 4):

```json
{"kind": "candle", "title": "Letzte 60 Handelstage", "x_type": "date",
 "y_title": "USD", "y2_title": "Mio. Aktien", "height": 550,
 "series": [{"name": "OHLC USD", "x": ["2026-10-30"], "y": [180.0], "kind": "open"},
            {"name": "Volumen (Mio.)", "x": ["2026-10-30"], "y": [12.3], "pane": 1,
             "color": "axis", "kind": "bar"}]}
```

`heatmap` – Matrix mit `x`/`y`-Beschriftungen, `z`-Werten, Zelltexten,
Wertebereich (`zmin`, `zmax`), Mittelpunkt (`zmid`) und Farbskala als Token-Name
(Themen 6 und 27):

```json
{"kind": "heatmap", "title": "Letzte zwölf vollständige Monate", "height": 390,
 "heatmap": {"x": ["10/2025"], "y": ["MSFT"], "z": [[1.5]], "text": [["+1.5%"]],
             "zmin": -10, "zmax": 10, "zmid": 0, "colorscale": "diverging_returns",
             "colorbar_title": "Rendite %", "colorbar_suffix": "%"}}
```

`waterfall` – geordnete Schritte mit Beschriftung, Wert und `measure`
(`absolute`, `relative` oder `total`, Thema 29):

```json
{"kind": "waterfall", "title": "Geschäftsjahr bis 30.06.2026", "y_title": "Mrd. USD",
 "height": 390,
 "steps": [{"label": "Operativer CF", "value": 99.0, "measure": "absolute", "text": "99.00"},
           {"label": "Cash-Capex", "value": -33.0, "measure": "relative", "text": "-33.00"},
           {"label": "Free Cashflow", "value": 66.0, "measure": "total", "text": "66.00"}]}
```

`hbar` – waagerechte Balken mit gemeinsamem Preismaßstab für Schlusskurs und
Volumenprofil (Thema 38). Die Rollen in `hbar` verweisen auf die Spalten der
Detailtabelle. Ihre Unter- und Obergrenzen bestimmen Mitte und Breite je Stufe.
`colors` enthält die bereits zugeordneten Farben für POC, Value Area und übrige
Stufen. Linien markieren POC und Schlusskurs, eine Zone markiert die Value Area.

```json
{"kind": "hbar", "title": "Aktien je Preisstufe", "unit": "Aktien",
 "x_type": "date", "label_type": "number", "x_title": "Aktien", "y_title": "USD",
 "series": [{"name": "Schlusskurs", "x": ["2026-10-30"], "y": [158.2]}],
 "hbar": {"name": "Volumenprofil", "value_column": "Volumen",
          "lower_column": "Untergrenze", "upper_column": "Obergrenze", "colors": ["categorical:6"]},
 "labels": [1], "columns": ["Untergrenze", "Obergrenze", "Volumen"],
 "column_types": ["number", "number", "number"], "rows": [[158.0, 159.0, 1234]]}
```

`table` – Tabelle ohne Diagramm (Themen 15 und 39); `labels` sind die Zeilenbeschriftungen:

```json
{"kind": "table", "title": "Anzahl der Empfehlungen", "x_type": "category",
 "x_name": "period", "labels": ["-2m", "-1m", "0m"],
 "columns": ["strongBuy", "buy"], "column_types": ["number", "number"],
 "rows": [[8, 15], [9, 14], [10, 16]]}
```

### Overlays

`hline` – waagerechte Linie mit optionaler Beschriftung (Thema 12):

```json
{"kind": "hline", "value": 12.75, "label": "Historischer Median"}
```

`zone` – waagerechter Bereich, optional mit Farbe, etwa für eine Unterstützungszone:

```json
{"kind": "zone", "low": 160.5, "high": 163.0, "label": "Stärke 3", "color": "up"}
```

`band` – Bereich zwischen zwei Reihen desselben Panels, benannt nach `lower` und
`upper`. Die Füllung hat die Farbe der oberen Reihe. Mit `fill: false` zeigen die
Bollinger-Bänder wie bisher nur ihre zwei Grenzlinien (Thema 34):

```json
{"kind": "band", "lower": "Unteres Band", "upper": "Oberes Band", "fill": false}
```

`marker` – einzelner markierter Punkt. Punkte mit gleicher Beschriftung und Farbe
bilden einen Legendeneintrag. Namenlose Marker mit `text` bleiben einzelne
Hover-Punkte ohne Legendeneintrag (Thema 2). `up` und `down` zeichnen ein Dreieck
nach oben bzw. unten, alle anderen eine Raute:

```json
{"kind": "marker", "x": "2026-09-14", "y": 158.2, "label": "Golden Cross", "color": "up"}
```

### Steuerung und Zeitraum

`THEME_CONTROLS` nennt je Thema, ob es von der Währung (`currency`), der Renditebasis
(`total`) und dem Zeitraum (`window`) abhängt. `slice` heißt, dass der Zeitraum nur
gespeicherte Reihen zuschneidet. `values` heißt, dass er Werte oder Texte ändert.
`comparison` kennzeichnet die Vergleichsthemen 5, 6, 7, 8 und 13 (#209). Thema 2
steht bis zur Umstellung seiner Tabelle „Ereignisse“ auf einen Datumsindex auf
`values`.

`slice_window(theme, months)` schneidet Reihen, Marker und datierte Tabellenzeilen
auf die letzten `months` Monate. Das Fenster endet am jüngsten Datum der Reihen und
datierten Zeilenbeschriftungen. Liefern nur Marker ein Datum, endet das Fenster am
jüngsten Marker. Ein gespeichertes Ergebnis für 60 Monate
genügt so auch für 6, 12 und 36 Monate.

`tests/theme_figures.json` hält fest, was `build(...)` vor der Umstellung gezeichnet
hat: Spuren, Achsentitel, Linien, Tabellen und Hinweis für drei Demo-Unternehmen. Vor
dem Umstellen eines weiteren Themas wird es in `tests/theme_figures.py` unter
`CONVERTED` ergänzt. Danach läuft `uv run --locked python tests/theme_figures.py` auf
dem noch unveränderten Code. Der Befehl ergänzt nur fehlende Referenzfälle.

## Web-App

Die Web-App ([ADR 0015](adr/0015-web-app.md), #229) liest dieselben gespeicherten Ergebnisse.
`web/views/analysis.py` baut die View-Models; Variante, Zeitfenster und Vergleich wählen
`stored_theme` und `stored_comparison` in `exploration/comparison.py` für beide Apps.

- `GET /api/companies`: Schlüssel, Name und Gruppe (`depot`, `watchlist`, `standard`) je
  Unternehmen in der Reihenfolge der Streamlit-Auswahl. Bei mehreren Herkünften gilt die erste
  Gruppe in dieser Reihenfolge.
- `GET /api/analysis/navigation`: Tabs, Bereiche und Themennummern aus `TAB_GROUPS`. Die
  Schlüssel sind die der Browser-Adressen (`trend-marken`). `special` kennzeichnet die Bereiche
  ohne Themen: `signals` (Signale) und `valuation` (Innerer Wert).
- `GET /api/analysis/<Schlüssel>`: Kennzahlen und Themen eines Bereichs, bei Signale die
  Signalkarte.

Technik, Fundamental und Sentiment teilen sich die Unternehmenswahl. Die Suche filtert
die Firmen nach Name und Schlüssel in den Gruppen Depot, Watchlist und Standardauswahl.
Zur Auswahl gehören bis zu drei verschiedene Vergleichsunternehmen sowie Währung,
Renditebasis und Zeitraum. Tab- und Unterbereichslinks tragen diese Auswahl im
URL-Fragment, zum Beispiel `#/technik/signale?c=MSFT&cur=USD`. Die übrigen Parameter
heißen `compare`, `total` und `months`. Beim Wechsel auf einen bereits besuchten Tab öffnet
sich während derselben Sitzung der dort zuletzt gewählte Unterbereich.

**Technik → Signale** zeigt die gespeicherten Werte, Details und Verweise auf die
Handbuchabschnitte. Ein fehlender Wert zeigt seinen Grund beim Antippen.

| Parameter | Werte | Vorgabe |
|---|---|---|
| `tab`, `sub` | Schlüssel aus der Navigation | Technik, erster Bereich des Tabs |
| `currency` | `EUR`, `USD` | `EUR` |
| `total` | `true` (Gesamtrendite-Näherung), `false` (Kursrendite) | `true` |
| `months` | `6`, `12`, `36`, `60` | `12` |
| `compare` | bis zu drei Schlüssel, mit Komma getrennt | keine |

Ein Thema kommt als `ThemeData` (siehe oben). Der Server ergänzt nur, was die Streamlit-Karte
beim Zeichnen ergänzt: ohne `takeaway` den ersten Satz des Hinweises, in der Demo die Quelle
„Synthetische Demonstration“ und unter `term` den
[Begriff](HANDBOOK.md#begriffe-in-der-web-app) hinter der Überschrift der Karte. Kennzahlen und Signalfelder sind Wertzellen. Ihr `value` ist
`null`, weil der Pi nur den fertigen Text speichert.

Unbekannte Auswahl und mehr als drei Vergleichsfirmen ergeben 422. Ein unbekanntes oder noch
nicht berechnetes Unternehmen ergibt 404 mit „Analysedaten noch nicht berechnet“ und dem letzten
Lauf. Fehlt nur eine Vergleichsfirma, nennen die Themen 5, 6, 7 und 8 den Grund. Das eigene
Unternehmen in `compare` wird übergangen, damit ein Link beim Wechsel des Unternehmens gültig
bleibt. Ein fehlendes oder beschädigtes Thema ist einzeln `unavailable`.

Beide Apps halten bis zu acht entpackte Analysedateien nach ihrem Inhaltsnamen im Speicher (rund
15 MB je Datei) und bis zu 32 gepackte Objekte. Ein Wechsel von Währung, Renditebasis oder
Zeitraum liest daher keine Datei erneut. Dateien der Vergleichsfirmen lädt der Server nur für
Bereiche mit Vergleichsthemen.

## Prüfung und Grenzen

Tests verwenden ausschließlich synthetische Daten und gesperrte IP-Netzwerkzugriffe:

```sh
uv run --locked pytest
uv run --locked ruff check .
```

Tests prüfen alle 39 Themen einschließlich ausdrücklich nicht angebundener
Analysen, Navigation, Rückkehr zum Depot, FX-Richtung/Alter, TTM-Lücken, ROIC,
Ausschüttungsperioden, KGV-Verfügbarkeit, DCF-Inversion und Quote-Filter.
Zusätzliche Tests prüfen Sheet-Mappings, Zusammenführung von Depot und Watchlist,
Unternehmenswechsel ohne fremde Cache-Daten, Erhalt des letzten Stands bei Fehlern,
Berichtswährungen, Metadatenabgleich und den Besitzerschutz vor dem Sheet-Zugriff.
Die Sheet-Anbindung wird mit synthetischen Adapterantworten getestet; ein Abruf
des privaten Google Sheets ist kein Bestandteil dieser Prüfung.
Abschlussprüfung am 04.11.2026: **1.802 Tests bestanden**, zwei bestehende
yfinance/Pandas-Deprecation-Warnungen; der vollständige Ruff-Lauf ist fehlerfrei.
Die Demo wurde in Chromium auf Desktop und mit 390 px Breite geprüft; der lokal
gelieferte CI-Font wurde geladen und es trat kein horizontaler Seitenüberlauf auf.
Ein zusätzlicher öffentlicher Live-Abruf bestätigte die vier Standard-Listings
und renderte Kursverlauf sowie Aktienvergleich. Anbieterantworten wurden nicht
als Dateien oder Testdaten gespeichert.

Im Bestandsnotebook `exploratory_analysis/01_msft_api_rundgang.ipynb` wurden vor
dem Merge ausschließlich Importformatierung und einzeilige Anweisungen korrigiert,
damit auch der vollständige CI-Lint-Lauf besteht. Berechnungen, Ausgaben und
Metadaten bleiben erhalten; die Gleichheit des Rechencodes wurde per AST-Abgleich
geprüft. Das Financial-Pipeline-Repository bleibt unverändert.
Zugangsdaten wurden nicht geändert.
