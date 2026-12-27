## Kennzahlen
| Begriff | Bedeutung und Grenze |
|---|---|
| Umsatz | Gemeldete Erlöse einer Berichtsperiode; kein Zahlungszufluss. |
| EBIT / Operating Income | Operatives Ergebnis vor Finanzierung und Steuern; Anbieterdefinition beachten. |
| Nettogewinn / Net Income | Gewinn nach Finanzierung, Steuern und sonstigen Effekten. |
| Brutto-, operative und Nettomarge | Entsprechendes Ergebnis geteilt durch Umsatz. |
| CFO / Operating Cash Flow | Zahlungsstrom aus der laufenden Geschäftstätigkeit. |
| Capex | Cash-Investitionen. In der Cashflow-Überleitung als Abfluss, sonst als positiver Betrag. |
| FCF / Free Cash Flow | CFO minus absoluter Cash-Capex; Anbieter-FCF wird auf diese Gleichung geprüft. Kein garantierter nachhaltiger Ertrag. |
| TTM | Trailing Twelve Months: Summe von vier aufeinanderfolgenden Quartalen. Fehlende Quartale unterbrechen die Reihe. |
| ROIC | Operativer Gewinn nach berichteten Steuern / durchschnittliches investiertes Kapital aus Anfang und Ende der Periode, inklusive Goodwill. |
| SBC / Stock Based Compensation | Aktienbasierte Vergütung; nicht zahlungswirksam im operativen CF, aber wirtschaftlich nicht kostenlos. |
| Working Capital | Bindung/Freisetzung operativen Umlaufkapitals; hier gemeldeter Cashflow-Effekt. |
| EPS | Gewinn je Aktie. Yahoo-Earnings-EPS und verwässertes Abschluss-EPS können unterschiedlich definiert sein. |
| KGV / P/E | Kurs geteilt durch Gewinn je Aktie. Nur bei passender Währung und Aktienbasis; historischer Median ist kein fairer Wert. |
| Forward P/E | Kurs geteilt durch geschätzten zukünftigen Gewinn je Aktie. |
| EV/EBITDA | Unternehmenswert / Ergebnis vor Zinsen, Steuern und Abschreibungen. Cash-Investitionen bleiben außen vor. |
| Reverse DCF | Gesuchtes FCF-Wachstum, das unter festgelegten Renditeannahmen den Kurs erklärt. Vereinfachter Eigenkapital-Cashflow-Proxy, **nicht** das FCFF-Modell unter „Fundamental › Innerer Wert“. |
| Kursrendite | Veränderung des unbereinigten Schlusskurses; keine Dividenden. |
| Gesamtrendite-Näherung | Veränderung von Yahoo `Adj Close`, inklusive Anbieterbereinigungen. Ohne persönliche Steuern und Gebühren. |
| Drawdown | Abstand zum bisher beobachteten Hoch. Linie nutzt die geladene Vorgeschichte; Zeitraum-Maximalverlust nur das gewählte Fenster. |
| Volatilität | Stichprobenstandardabweichung täglicher Log-Renditen × √252; kein Maß für Insolvenzrisiko. |
| OHLC / SMA | Eröffnung, Hoch, Tief, Schluss / gleitender Durchschnitt von 20 oder 50 Handelstagen. |
| EPS-Überraschung | Berichtetes EPS relativ zur Analystenschätzung; kein EPS-Wachstum. |
| Dividendenrendite TTM | Tatsächliche Ausschüttungen der zwölf Monate bis zum jeweiligen Tag / Kurs. Nicht letzte Rate × 4. |
| Analysten-Spanne | Niedrigste bis höchste Schätzung; **kein** Konfidenzintervall. |
| Implizite Volatilität (IV) | In Optionspreisen enthaltene annualisierte Schwankungserwartung. Keine Richtungsprognose. |
| Abrufstand / Meldestichtag | Zeitpunkt unseres Abrufs / Zeitpunkt der berichteten Information. Beide können weit auseinanderliegen. |

## Diagramme

Die Nummern verweisen auf die ursprünglichen V4-Themen.

### Technik · Momentum

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 31 | RSI (14) | Wie stark waren die jüngsten Kursgewinne gegenüber den Verlusten, und lag der Wert über 70 oder unter 30? |
| 32 | MACD (12/26/9) | Gewinnt oder verliert die kurzfristige Dynamik gegenüber der längerfristigen, und wann kreuzt der MACD seine Signallinie? |
| 33 | Relative Stärke zum S&P 500 | Hat sich die Aktie seit dem Start besser oder schlechter entwickelt als der S&P 500? Über 100 heißt besser. |

### Technik · Volatilität

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 34 | Bollinger-Bänder (20, 2) | Wie stark streuen die Schlusskurse gegenüber dem SMA20, und erreicht die Bandbreite ihr Minimum über 126 Sitzungen? |
| 35 | ATR (14) und Stop-Abstand | Wie groß ist die typische Tagesspanne einschließlich Kurslücken, und wo liegt der rechnerische Abstand von zwei ATR unter dem Schlusskurs? |

### Technik · Volumen

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 04 | Kerzen und Volumen | Wie verliefen einzelne Handelstage vom Eröffnungs- bis zum Schlusskurs, und wie viel wurde gehandelt? |
| 36 | Relatives Volumen | Wie hoch ist das Tagesvolumen im Verhältnis zum Durchschnitt der vorherigen 50 gültigen Tagesvolumina? |
| 37 | On-Balance-Volume (OBV) | Wie entwickeln sich die mit der Kursrichtung vorzeichenbehafteten Tagesvolumina in Summe? |
| 38 | Volumenprofil | In welchen Preisstufen lag das meiste Volumen der letzten 252 Handelstage? |

### Technik · Rendite & Risiko

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 01 | Kurs in Euro | Wie hat sich der Aktienkurs in EUR entwickelt? Einstieg mit wählbarem Zeitraum. |
| 05 | Was wurde aus 100? | Wie hätten sich gleich große Anfangsbeträge in den ausgewählten Aktien entwickelt? Alle starten bei 100. |
| 06 | Monatsrenditen | In welchen der zwölf vollständigen Monate gab es Gewinne oder Verluste? |
| 07 | Verlust seit dem Hoch | Wie weit liegt der Kurs unter seinem bisher beobachteten Hoch, und wie lange dauern Erholungen? |
| 08 | Rendite und Kursrisiko | Wie stehen Ertrag, Schwankungen und Verluste der verglichenen Aktien zueinander? |
| 13 | Vergleich mit dem Markt | Wie steht die Aktie gegenüber den US-Referenzen S&P 500 und Nasdaq-100 da? Kein lokaler Marktindex. |

### Fundamental · Geschäft

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 10 | Wachstum und Margen | Wie entwickeln sich Umsatz und Profitabilität über die Berichtsperioden? |
| 09 | Cashflow und Investitionen | Wie viel operatives Geld bleibt nach Cash-Investitionen jährlich übrig? |
| 03 | Cashflow je Quartal | Wie verändert sich der Cashflow kurzfristig und auf Basis von vier aufeinanderfolgenden Quartalen? |
| 29 | Cashflow-Überleitung | Wie wird aus operativem Cashflow durch Abzug des Cash-Capex der Free Cashflow? |
| 22 | Gewinnqualität | Wird der ausgewiesene Gewinn durch operative Zahlungsströme und Free Cashflow gestützt? |
| 28 | Geschäftsmodell und Segmente | Welche Geschäftsbereiche tragen Umsatz und Ergebnis? Die benötigte Segmentquelle ist noch nicht angebunden. |

### Fundamental · Kapital & Bilanz

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 20 | Bilanz und Zinsdeckung | Wie stehen Liquidität, Schulden und die Fähigkeit zur Zinszahlung zueinander? |
| 21 | Kapitalrendite | Wie produktiv arbeitet das im Unternehmen gebundene Kapital? |
| 23 | Kapitalverwendung | Wie verteilt sich das Geld auf Investitionen, Ausschüttungen und weitere Verwendungen? |
| 24 | Entwicklung je Aktie | Wie entwickeln sich Ergebnis und Cashflow auf Basis der berichteten Aktienzahl? |
| 14 | Dividende und Deckung | Wie hoch sind die tatsächlichen Ausschüttungen, und wie werden sie durch Gewinn und Cashflow gedeckt? |

### Fundamental · Bewertung

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 26 | Bewertungsmultiplikatoren | Welche Bewertungsverhältnisse meldet Yahoo, und wie haben sie sich verändert? |
| 12 | Historisches KGV | Wie stand der Kurs zu den zu diesem Zeitpunkt bekannten Gewinnen? Der historische Median ist kein fairer Wert. |
| 27 | Reverse DCF | Welches zukünftige FCF-Wachstum erklärt den aktuellen Preis unter verschiedenen Renditeannahmen? |

### Fundamental · Meldungen

| Nr. | Tabelle | Was lässt sich daraus ablesen? |
|---|---|---|
| 39 | Meldungen (SEC) | Welche SEC-Einreichungen liegen zum Abrufstand vor? Formular und Items beschreiben die Meldungsart. „Kritisch“ markiert ausgewählte Meldeanlässe. |

### Sentiment · Analysten

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 15 | Analysten-Konsens | Wie verteilen sich aktuelle Empfehlungen und Kursziele? Momentaufnahme, keine Prognosegarantie. |
| 16 | Kurszieländerungen | Welche einzelnen Analystenmeldungen wurden veröffentlicht? Kein historischer Konsens. |
| 25 | Schätzungen und Revisionen | Welche Gewinne und Umsätze werden für gleiche Zielperioden erwartet, und wie verändern sich diese Erwartungen? |

### Sentiment · Ergebnisse & Erwartungen

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 02 | Kurs und Quartalsergebnisse | Wie verlief der Kurs um veröffentlichte Quartalszahlen, und wie lagen die Gewinne gegenüber den Schätzungen? |
| 11 | Reaktion auf Quartalszahlen | Wie bewegte sich die Aktie um Ergebnisveröffentlichungen gegenüber dem Markt? Keine Aussage über die Ursache. |

### Sentiment · Eigentümer & Insider

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 18 | Institutionelle Eigentümer | Welche gemeldeten institutionellen Bestände liegen zu welchen Stichtagen vor? |
| 17 | Insider-Transaktionen | Welche Käufe und Verkäufe wurden gemeldet? Die Daten können lückenhaft oder verzögert sein. |

### Sentiment · Optionen

| Nr. | Diagramm | Was lässt sich daraus ablesen? |
|---|---|---|
| 19 | Optionsvolatilität | Welche Schwankungen sind in ausreichend liquiden Optionspreisen enthalten? Keine Richtungsprognose. |

## Datenquellen

### Verfügbarkeit und Unternehmensauswahl

**n. v. (NA)** heißt „nicht verfügbar“: Eine Quelle liefert keine ausreichenden Daten,
Metadaten widersprechen dem gewählten Listing oder eine Berechnung ist fachlich
nicht sinnvoll. Eine unbekannte Zahl wird niemals als null ersetzt.
**Noch nicht angebunden** bezeichnet eine fehlende Datenquelle oder eine noch
nicht geprüfte Zuordnung. Andere Analysen bleiben trotzdem nutzbar.

Technik, Fundamental und Sentiment starten automatisch mit Microsoft und den Vergleichen
Oracle, Alibaba in Hongkong und SAP auf Xetra. Diese vier Standardwerte haben explizite Yahoo-Listings.
Weitere Unternehmen kommen automatisch aus Depot und Watchlist im Google Sheet.
Für sie gilt die vorhandene Yahoo-Zuordnung; ein Anzeigename oder ein freier Ticker
ist keine bestätigte Zuordnung. Fehlende Zuordnungen bleiben mit Erklärung sichtbar.
Doppelte identische Listings werden zusammengeführt; unterschiedliche Handelsplätze
bleiben unterscheidbar. Die Auswahl lässt sich darunter ändern; neue Auswahlen
laden ihre Daten automatisch. Es werden nur die gewählte Aktie, höchstens drei
Vergleichsaktien und benötigte Benchmark-/FX-Reihen abgerufen. Ein Themenwechsel
verwendet den Sitzungscache. „Aktualisieren“ oben liest Sheet und Analyse erneut
und wiederholt fehlgeschlagene Sheet- und Yahoo-Abrufe. Für SEC gilt ein Tagescache.
Das Sheet wird nicht verändert.

### Yahoo Finance und Abdeckung

Die Nummerierung folgt V4. `t = yf.Ticker(gewähltes_symbol)`.
„Yahoo“ bedeutet: angebunden **sofern der Anbieter für das Unternehmen Daten liefert**.
Das ist keine Abdeckungs- oder Qualitätsgarantie.

| Nr. | Diagramm | Quelle / Funktion | Verfügbarkeit |
|---|---|---|---|
| 01 | Kurs in EUR | `t.history(auto_adjust=False)`, FX-Historie | Yahoo, FX erforderlich |
| 02 | Kurs und Ergebnisse | `t.get_earnings_dates()`, Historie | Yahoo, EPS-Schätzungen erforderlich |
| 03 | Cashflow je Quartal und TTM | `t.quarterly_cashflow` | Yahoo; TTM nur mit vier lückenlosen Quartalen |
| 04 | Kerzen und Volumen | `t.history()` | Yahoo, native Handelswährung |
| 05 | Indexierter Vergleich | Historien der gewählten Sheet-Aktien + FX | Yahoo; gemeinsame Start-/Endtage |
| 06 | Monatsrenditen | Historien + FX | Zwölf vollständige Monate |
| 07 | Drawdown | Historien + FX | Hoch aus bis zu zehn Jahren |
| 08 | Rendite und Risiko | Historien + FX | Berechnete Kennzahlen |
| 09 | Jährlicher Cashflow | `t.cashflow`, `t.income_stmt` | Yahoo |
| 10 | Wachstum und Margen | `t.income_stmt`, `t.quarterly_income_stmt` | Yahoo, tatsächliche Berichtsperioden |
| 11 | Earnings-Reaktion | Earnings + Aktien-/SPY-Historie | US-Handelssitzungen geprüft; andere Börsenplätze noch nicht angebunden |
| 12 | Rekonstruiertes KGV | Earnings + Historie | Nur geprüfte Aktienbasis, gleiche Währung, geprüfte US-Ereigniszuordnung |
| 13 | US-Marktvergleich | Aktie + SPY/QQQ bzw. S&P 500/Nasdaq-100 | US-Referenz, auch bei ausländischen Unternehmen ausdrücklich kein lokaler Marktindex |
| 14 | Dividende und Deckung | `t.dividends`, `t.cashflow`, `t.income_stmt` | Yahoo |
| 15 | Analystenkonsens | `t.analyst_price_targets`, `t.recommendations` | Yahoo-Snapshot |
| 16 | Kurszieländerungen | `t.upgrades_downgrades` | Einzelmeldungen, kein historischer Konsens |
| 17 | Insider | `t.insider_transactions` | US-Listings in USD; sonst Transaktionswährung noch nicht bestätigt |
| 18 | Institutionen | `t.institutional_holders` | Anteile und Meldedaten; Snapshot |
| 19 | Optionen | `t.options`, `t.option_chain(expiry)` | Nur Quotes mit ausreichender Liquidität/Aktualität |
| 20 | Bilanz und Zinsdeckung | `t.balance_sheet`, `t.income_stmt` | Yahoo |
| 21 | ROIC | Bilanz + GuV + Cashflow | Anfangs-/Endkapital und gültige Steuerquote erforderlich |
| 22 | Gewinnqualität | GuV + Cashflow | Yahoo |
| 23 | Kapitalverwendung | `t.cashflow` | Yahoo |
| 24 | Entwicklung je Aktie | GuV + Cashflow | Verwässerte durchschnittliche Aktien laut Abschluss, nicht automatisch ADR-Einheiten |
| 25 | Schätzungen und Revisionen | `t.earnings_estimate`, `t.revenue_estimate`, `t.eps_trend`, `t.eps_revisions` | Yahoo-Snapshot für identische Zielperioden |
| 26 | Portal-Multiplikatoren | `t.get_valuation_measures()` | Yahoo; andere Gewinnbasis als 12 möglich |
| 27 | Reverse DCF | Cashflow + `t.info` + Kurs | Gleiche Währung, geprüfte Aktienbasis und konsistenter Snapshot erforderlich |
| 28 | Geschäftssegmente | Geschäftsberichte / Segmentquelle | **Noch nicht angebunden. Keine festen Microsoft-Zahlen als Ersatz.** |
| 29 | Cashflow-Überleitung | `t.cashflow` | CFO − Cash-Capex = FCF, letztes vollständiges Geschäftsjahr |
| 31 | RSI (14) | `t.history()` | Yahoo, native Handelswährung; mindestens 15 Schlusskurse |
| 32 | MACD (12/26/9) | `t.history()` | Yahoo, native Handelswährung; Einschwingphase der ersten rund 35 Handelstage |
| 33 | Relative Stärke zum S&P 500 | Historien der Aktie und von SPY bzw. ^GSPC + FX | Yahoo; ohne Benchmark-Reihe „n. v.“ mit Grund, die übrigen Themen bleiben nutzbar |
| 34 | Bollinger-Bänder (20, 2) | `t.history()` | Schlusskurse in Handelswährung; mindestens 20 Schlusskurse |
| 35 | ATR (14) und Stop-Abstand | `t.history()` | Hoch, Tief und Schlusskurs in Handelswährung; mindestens 14 Handelstage |
| 36 | Relatives Volumen | `t.history()` | Volumen in Aktien; 50 frühere gültige Beobachtungen |
| 37 | On-Balance-Volume (OBV) | `t.history()` | Schlusskurs in Handelswährung und Volumen in Aktien |
| 38 | Volumenprofil | `t.history()` | Hoch, Tief und Schlusskurs in Handelswährung; Volumen in Aktien; 252 Handelstage |

### SEC EDGAR

| Nr. | Tabelle | Quelle | Verfügbarkeit |
|---|---|---|---|
| 39 | Meldungen (SEC) | SEC EDGAR Submissions, mit Archivlink je Einreichung | Bestätigtes US-Listing mit geprüfter Stammaktie (ADRs und ungeprüfte Aktienformen ausgenommen), CIK (SEC-Unternehmenskennung) und konfigurierter User-Agent. Bis zu 50 Einreichungen aus 365 Tagen zum Abrufstand. |

### Währungen und Perioden
Kurse und Kerzen stehen in der bestätigten Handelswährung, Geschäftszahlen in
`financialCurrency`. Eine Einheit wie Pence wird ohne bestätigte Normalisierung
nicht stillschweigend als Pfund behandelt. Bei widersprüchlichen Metadaten wird
kein Diagramm mit einer geratenen Einheit erzeugt. EUR/USD gilt für die
Vergleichsgrafiken; eine EUR-Ansicht ändert nicht die Währung der Geschäftsberichte.
FX darf nur aus vorherigen Beobachtungen und höchstens sieben Kalendertagen stammen.
Juni ist **kein** universelles Geschäftsjahresende: relevant sind die gelieferten
Berichtsperioden des gewählten Unternehmens.

Das ursprüngliche API-Glossar der Financial Pipeline ist zusätzlich unverändert
unter `docs/reference/financial-pipeline-glossary.md` archiviert. Seine alten
„open“-Statusangaben und die MSFT-Nummerierung sind historisch. Die Tabelle oben
beschreibt die aktuelle Dashboard-Anbindung.
