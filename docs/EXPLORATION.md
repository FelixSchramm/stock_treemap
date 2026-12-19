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

Im bereits eingerichteten lokalen bzw. produktiven Modus bleibt der bestehende
Loopback-/Besitzerschutz des App-Einstiegs aktiv. Beim ersten Öffnen einer der drei Ansichten
werden die Unternehmensliste und die Analysedaten automatisch geladen:

1. **Microsoft (MSFT)** ist die Startauswahl, **Oracle (ORCL)**,
   **Alibaba (9988.HK)** und **SAP (SAP.DE)** sind die drei Vergleiche.
   Diese vier öffentlichen Standardwerte sind unabhängig vom privaten Sheet verfügbar.
2. Die vorhandenen Sheet-Quellen von **Depot** und **Watchlist** ergänzen die
   Auswahl automatisch beim ersten Öffnen in der Sitzung. Es werden keine
   Marktkurse für das gesamte Depot geladen.
3. Unter **Unternehmen** und **Vergleichsunternehmen** lässt sich die Auswahl
   ändern. Eine neue Auswahl lädt ihre Analysedaten, Benchmark- und FX-Reihen
   automatisch. Bis zu drei weitere Aktien können verglichen werden.
4. Der vorhandene **Aktualisieren**-Button oben liest die Sheet-Liste und die
   aktuelle Analyse erneut. Separate Sheet- und Analysedaten-Ladebuttons entfallen.

Hover, Filter, Themenwechsel und bereits geladene Auswahlen verwenden den
Sitzungscache. **Aktualisieren** wiederholt fehlgeschlagene Sheet- und Yahoo-Abrufe.
Für SEC-Meldungen gilt der unten beschriebene Tagescache.

Die vier Standardwerte haben explizite Yahoo-Listings. Für zusätzliche Unternehmen
werden vorhandene Zuordnungen aus der Listing-Konfiguration oder den unterstützten
Mapping-Spalten im Sheet verwendet. Anzeigenamen und freie Ticker werden
nicht automatisch als Mapping interpretiert. ETFs und fehlende Zuordnungen bleiben
mit **n. v.** und einer Erklärung sichtbar. Identische Listings aus Standardauswahl,
Depot und Watchlist werden zusammengeführt; verschiedene Handelsplätze bleiben getrennt.
Yahoo-Metadaten müssen Symbol, Aktienart, Handelsplatz und Währung bestätigen.
Das Sheet wird nicht verändert. Bestände, Gewichte und Einstandswerte werden
nicht für die Unternehmensanalyse übernommen.

Snapshots liegen pro Auswahl ausschließlich in der Streamlit-Sitzung, maximal
acht gleichzeitig. Beim Unternehmenswechsel erscheint kein fremder Datenstand.
Nach einer Stunde wird das Alter markiert; Aktualisierung erfolgt ausdrücklich.
Bei fehlgeschlagenem Abruf bleibt nur ein vorhandener Stand derselben Auswahl mit
ursprünglichem Zeitstempel erhalten. Scheitert das Lesen einer Sheet-Quelle,
bleibt deren zuvor geladene Liste erhalten und wird entsprechend gekennzeichnet.
Einzelne fehlende Yahoo-Ressourcen sperren nur die betroffenen Analysen.

Am Seitenende stehen drei getrennte aufklappbare Bereiche: **Glossar – Kennzahlen**,
**Glossar – Diagramme** und **Glossar – Datenquellen**. Sie bleiben auch bei
fehlgeschlagenen Abrufen und nicht verfügbaren Analysen erreichbar.
[Glossar und unverändertes Pipeline-Original](glossary.md).

## Gestaltung und Navigation

Die Seite ist wie die Startseite **Märkte im Überblick** aufgebaut und zeigt
mehrere Grafiken gleichzeitig:

1. **Kopf:** Unternehmensname als Überschrift, rechts daneben **Unternehmen** und
   **Vergleichswerte (max. 3)**. Abrufstand und Listenstände stehen in einer Zeile darunter.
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
für bestätigte US-Listings mit CIK. Der Client verwendet `SEC_USER_AGENT` und die gemeinsame
Abrufdrosselung. Der Prozess speichert das Ergebnis jedes Abrufversuchs pro Ticker,
User-Agent und UTC-Tag in einem begrenzten Cache. Ohne US-Listing oder CIK erscheint „Noch nicht angebunden“
(`edgar_us_only` bzw. `edgar_cik_not_found`). Als ADR gekennzeichnete Listings zeigen ebenfalls
„Noch nicht angebunden“ (`edgar_adr_unsupported`). Ohne User-Agent meldet die Karte
`edgar_user_agent_missing`. Der Demo-Modus zeigt für US-Listings erfundene Einreichungen.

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
  absoluten Cash-Capex geprüft. Fehlende Felder werden nicht als null interpretiert.
- Drawdown-Linie nutzt die geladene Vorgeschichte, die Risikoübersicht unterscheidet
  Zeitraum-Drawdown und Abstand zum Zehnjahreshoch.
- KGV verwendet bekannte Quartals-EPS erst ab dem Folgetag; fehlende Quartale
  unterbrechen die TTM-Basis. Median ist ausdrücklich kein fairer Wert. KGV und
  Earnings-Reaktionen sind nur für die geprüften US-Handelsplätze angebunden.
  KGV und Reverse DCF benötigen gleiche Kurs-/Berichtswährung und eine bestätigte
  Aktienbasis; unbestätigte Aktien-/ADR-Zuordnungen bleiben nicht verfügbar.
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
