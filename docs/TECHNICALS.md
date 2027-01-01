# Technische Kennzahlen je Position (#144)

Die Positionsübersicht zeigt neben der Kursentwicklung, **wo eine Aktie charttechnisch steht**: Trend, nächste Unterstützung mit Stärke, RSI (14) und Abstand zum 52-Wochen-Hoch. Die Kennzahlen sind eine Einordnung, **keine Anlageempfehlung**.

## Datenbasis

- Grundlage ist dieselbe Tageshistorie, die die App beim Aktualisieren für die Kursperioden lädt (`refresh._listing_period_results` → `QuoteCache.history`, Kalenderspanne etwa 400 Kalendertage). Es gibt **keine zusätzlichen Yahoo-Abfragen**.
- `PriceHistory.points` enthält je Handelstag nur den splitbereinigten Schlusskurs. Alle Methoden kommen deshalb mit Schlusskursen aus; Hoch, Tief und Volumen werden nicht verwendet.
- Die Reihe besteht aus den Schlusskursen der Kalendersitzungen vor dem aktuellen Kursdatum, gefolgt vom **aktuellen Kurs**. Das ist derselbe Kurs, den `price_period_returns` für „Heute“ verwendet: während der Sitzung der Live-Kurs, sonst der Schlusskurs der letzten abgeschlossenen Sitzung.
- Alle Preise stehen in der **Handelswährung** der Position, wie bei den Kursperioden.
- Positionen ohne verifizierte Kurszuordnung, ohne aktuellen Kurs oder ohne Historie erhalten „n. v.“ mit Grund. Es wird kein Ersatzwert erfunden.

## Fachmodul `technicals.py`

Reine Fachlogik nach dem Muster von `price_periods.py`: kein Zugriff auf Provider, Streamlit, Cache oder Systemzeit. Eingabe ist die Schlusskursreihe (älteste zuerst, letzter Wert = aktueller Kurs), Ausgabe das unveränderliche Objekt `TechnicalSignals`. Fehlende Werte sind `None` mit stabilem Grund:

| Grund | Bedeutung |
| --- | --- |
| `insufficient_history` | Zu wenige Handelstage für die Kennzahl |
| `no_support_below` | Kein Kandidat liegt unter dem Kurs (z. B. neues Allzeittief) |
| `no_resistance_above` | Kein Kandidat liegt über dem Kurs (z. B. neues Allzeithoch) |
| `history_unavailable` | Keine Kurshistorie |
| Grund der Kursperiode | z. B. `unverified_instrument`, `quote_unavailable`, `sheet_fallback`, `inactive` |

Alle Schwellenwerte sind benannte Konstanten im Modul.

## Unterstützungen

Es zählen nur Werte **unterhalb** des aktuellen Kurses.

| Methode | Regel | Mindestdaten |
| --- | --- | --- |
| Swing-Tiefs | Ein Schlusskurs liegt unter den 5 Handelstagen davor und nicht über den 5 Handelstagen danach (`SWING_WINDOW`). Tiefs, die höchstens 1,5 % auseinanderliegen (`ZONE_TOLERANCE`), bilden eine Zone; ihr Preis ist der Mittelwert. Eine Zone zählt ab 2 Berührungen (`MIN_SWING_TOUCHES`). | 60 Handelstage (`SWING_MIN_DAYS`) |
| Gleitende Durchschnitte | SMA20, SMA50, SMA200 der Schlusskurse | 20 / 50 / 200 Handelstage |
| Fibonacci-Retracements | Spanne zwischen 52-Wochen-Hoch und -Tief der Schlusskurse (letzte 252 Handelstage); Marken bei 23,6 / 38,2 / 50 / 61,8 / 78,6 % unter dem Hoch | 200 Handelstage (`LONG_MIN_DAYS`) |
| 52-Wochen-Tief | Niedrigster Schlusskurs der letzten 252 Handelstage (`YEAR_TRADING_DAYS`) | 200 Handelstage |

Die strenge Bedingung auf der linken Seite des Swing-Fensters verhindert, dass eine flache Strecke mehrfach als Tief zählt.

**Konfluenz:** Alle Kandidaten unter dem Kurs werden aufsteigend sortiert und mit 1,5 % Toleranz zum niedrigsten Wert der Zone gebündelt. Der Zonenpreis ist der Mittelwert der Kandidaten. Die **Stärke** ist die Anzahl verschiedener Methoden in der Zone (1 bis 4); SMA20, SMA50 und SMA200 zählen zusammen als eine Methode. Die **nächste Unterstützung** ist die höchste Zone mit Stärke von mindestens 2 (`MIN_CONFLUENCE_STRENGTH`). Gibt es keine, gilt die nächstgelegene Zone mit Stärke 1. Der **Abstand** ist `(Zonenpreis / Kurs − 1) × 100` und damit negativ.

## Widerstände (#186)

Das Gegenstück zu den Unterstützungen: Es zählen nur Werte **oberhalb** des aktuellen Kurses, dieselben Konstanten (`SWING_WINDOW`, `MIN_SWING_TOUCHES`, `ZONE_TOLERANCE`, `MIN_CONFLUENCE_STRENGTH`) und keine eigenen Schwellen.

| Methode | Regel | Mindestdaten |
| --- | --- | --- |
| Swing-Hochs | Ein Schlusskurs liegt über den 5 Handelstagen davor und nicht unter den 5 Handelstagen danach (`swing_highs`, die Swing-Tiefs der negierten Reihe). Hochs innerhalb von 1,5 % bilden eine Zone, ab 2 Berührungen. | 60 Handelstage |
| Gleitende Durchschnitte | SMA20, SMA50, SMA200, soweit über dem Kurs | 20 / 50 / 200 Handelstage |
| Fibonacci-Retracements | dieselben Marken wie bei den Unterstützungen, soweit über dem Kurs | 200 Handelstage |
| 52-Wochen-Hoch | Höchster Schlusskurs der letzten 252 Handelstage | 200 Handelstage |

**Konfluenz** wie bei den Unterstützungen, aber aufsteigend: `resistance_zones` bündelt die Kandidaten über dem Kurs, der Zonenpreis ist der Mittelwert, die Stärke die Zahl verschiedener Methoden. Der **nächste Widerstand** (`next_resistance`) ist die niedrigste Zone mit Stärke von mindestens 2, sonst die nächstgelegene Zone mit Stärke 1. Der **Abstand** (`resistance_distance_percent`) ist `(Zonenpreis / Kurs − 1) × 100` und damit positiv.

`TechnicalSignals` trägt `resistance_zones` (nächste zuerst), `next_resistance` und `resistance_reason` (`no_resistance_above`, `insufficient_history`) mit Standardwerten; bestehende Aufrufer und die Depot- und Watchlist-Spalten bleiben unverändert. Liegt der Kurs auf dem höchsten Schluss der Historie, gibt es keinen Kandidaten darüber, und die Signalkarte zeigt „n. v. – kein Widerstand über dem Kurs“.

Tests: `test_resistance_zones_bundle_candidates_above_the_price`, `test_current_close_at_the_high_has_no_resistance` und die Spiegeltests in `tests/test_technicals.py`.

## Trend

Feste Reihenfolge, die erste zutreffende Regel gilt:

| Trend | Regel |
| --- | --- |
| Aufwärtstrend | Kurs > SMA50 > SMA200 und SMA200 heute höher als vor 20 Handelstagen (`TREND_SLOPE_LOOKBACK`) |
| Stabilisierung | Kurs < SMA200, kein neues 52-Wochen-Tief in den letzten 20 Handelstagen (`BOTTOM_NO_NEW_LOW_DAYS`), Kurs höchstens 10 % über dem 52-Wochen-Tief (`BOTTOM_MAX_ABOVE_LOW`) und Kurs > SMA20 (ehemals „Bodenbildung“ aus #147, umbenannt mit #162, sodass die Oberfläche nur eine Bodenregel vermittelt) |
| Abwärtstrend | Kurs < SMA50 < SMA200 |
| Seitwärts | alle übrigen Fälle |
| n. v. | weniger als 200 Handelstage oder Historie nicht verfügbar |

Für die Steigung der SMA200 braucht es 220 Handelstage. Bei 200 bis 219 Handelstagen greift die Aufwärtstrend-Regel deshalb nicht; die übrigen Regeln gelten. Mit der geladenen Spanne von etwa 400 Kalendertagen liegen normalerweise rund 270 Handelstage vor.

## SMA200-Tagesstatus und Depotbreite (#158)

- Depot und Watchlist verwenden die vorhandene Tageshistorie und den Börsenkalender. Der Schlusskurs der letzten abgeschlossenen regulären Sitzung wird in Handelswährung mit dem einfachen Mittel der letzten 200 regulären Schlusskurse einschließlich dieser Sitzung verglichen. Der Vergleich verwendet die Kurse ohne Anzeigerundung. Die laufende Sitzung fließt erst nach Handelsschluss ein. Die mehrstufige Trendklasse folgt weiterhin ihrer eigenen Regel.
- Die Spalte „SMA200“ in beiden Tabellen und der Text auf Depot-Kacheln zeigen „Über SMA200“, „Auf SMA200“ oder „Unter SMA200“. Fehlen verlässliche Schlusskurse im 200-Sitzungen-Fenster, steht dort „n. v.“. Tabelle, Positionsdetails und Kachel-Tooltip nennen den Grund. Dazu zählt auch eine Historie, die vor Schluss der letzten abgeschlossenen Sitzung abgerufen wurde.
- Widerspricht die gemeldete Börsenzeitzone dem Handelsplatz oder liegt ein neuerer Tageskurs an einem laut Kalender handelsfreien Tag vor, erscheint ebenfalls „n. v.“. An verkürzten Handelstagen zählt der neue Schlusskurs ab dem früheren Schluss dieses Tages ([PRICE_PERIODS.md](PRICE_PERIODS.md#verkürzte-handelstage)).
- Die Kennzahl oberhalb der Depot-Treemap zählt jede aktive Positionsgruppe der gefilterten Auswahl einmal. Der Zähler umfasst nur Positionen über dem SMA200. Im Nenner zählen alle auswertbaren Positionen einschließlich Gleichständen. Die Anzahl ohne ausreichende Daten wird separat angezeigt, auch wenn der Nenner null ist. Der Schalter für fehlende Periodenrenditen wirkt auf die Kacheln. Die Zählung folgt der Auswahl in der Positionstabelle und schließt auch Positionen ohne EUR-Wert ein.

## Kursmomentum 12–1 (#159)

- Depot und Watchlist zeigen die numerisch sortierbare Spalte **„Kursmomentum 12–1 (%)“** direkt hinter `SMA200`. Sie misst die elfmonatige Kursentwicklung innerhalb des zurückliegenden Jahres und klammert den jüngsten Monat aus.
- **Kursbasis:** bereits geladene, splitbereinigte Tagesschlusskurse in Handelswährung (`YAHOO_SPLIT_ADJUSTED_PRICE`), ohne Dividenden, FX oder zusätzliche Provider-Abfragen.
- **Stichtag und Referenzdaten:** Stichtag ist die letzte abgeschlossene reguläre Handelssitzung des Börsenkalenders. Ausgehend vom Stichtag werden die Kalenderziele 12 Monate und 1 Monat zurück bestimmt (Monatsende begrenzt, z. B. 31. März → 28./29. Februar). Für beide Ziele gilt jeweils der letzte gültige Schlusskurs am oder vor dem Zieldatum nach den Kalender- und Lückenregeln aus `price_periods.py` (Wochenenden und Feiertage zählen nicht als Lücke; höchstens `MAX_MISSING_SESSIONS` = 2 fehlende erwartete Sitzungen werden überbrückt).
- **Formel:** `100 × (Schlusskurs vor 1 Monat / Schlusskurs vor 12 Monaten − 1)`. Kursänderungen im ausgelassenen jüngsten Monat und laufende Intraday-Kurse verändern den Wert bei gleichem Stichtag nicht.
- **Gründe für „n. v.“:** u. a. `insufficient_history`, `unexpected_gap`, `zero_reference`, `unknown_adjustment_basis`, `calendar_incomplete`, `invalid_history`, `stale_history`, `exchange_timezone_mismatch`, `history_unavailable` sowie Mapping- und Anbietergründe.
- **Sortierung und Methodik:** Positive, negative und Nullwerte sortieren in beiden Tabellen numerisch (Spaltenkopf und Auswahlfeld `Sortierung`), fehlende Werte (`n. v.`) stehen immer am Ende. Der Hinweis unter beiden Tabellen nennt Kursbasis, Referenzdaten und den ausgelassenen Monat; die Details ohne Hover nennen zusätzlich die konkreten Referenzdaten und den Stichtag oder den Grund für „n. v.“.

## Abstand zum 52-Wochen-Schlusshoch (#160)

- **Gemeinsame Regel für Technik, Depot und Watchlist:** Die Fachfunktion `high_52w_distance` in `technicals.py` bewertet den Abstand des letzten abgeschlossenen regulären Schlusskurses zum höchsten splitbereinigten Tagesschlusskurs der zurückliegenden **52 Kalenderwochen** in Handelswährung (`YAHOO_SPLIT_ADJUSTED_PRICE`, ohne Dividenden, FX oder zusätzliche Provider-Abrufe).
- **Stichtag und Fenstergrenzen:** Stichtag (`as_of_date`) ist die letzte abgeschlossene reguläre Handelssitzung des Börsenkalenders. Eine laufende Sitzung und Intraday-Spitzen (einschließlich Tageshoch/`High`) gehen nicht ein; eine Historie, die vor Handelsschluss des Stichtags abgerufen wurde, ergibt `stale_history`. Das Auswertungsfenster umfasst alle erwarteten regulären Handelssitzungen im inklusiven Kalenderzeitraum `[Stichtag − 52 Wochen, Stichtag]` (364 Kalendertage zurück einschließlich des Starttags; ein Hoch genau einen Kalendertag vor `Stichtag − 52 Wochen` zählt nicht mehr).
- **Formel:** `100 × (Schlusskurs / höchster Schlusskurs − 1)`. Ein Hoch von 100 und ein aktueller Schlusskurs von 96 ergeben `−4 %`; ein neues oder eingestelltes Schlusshoch ergibt `0 %`. Bei gleichem Höchstkurs wird das früheste Datum im Fenster genannt.
- **Abdeckung am Beginn und Datenlücken:** Für einen vollen 52-Wochen-Wert muss die Historie mindestens bis zur ersten erwarteten regulären Handelssitzung im 52-Wochen-Fenster zurückreichen (`earliest <= first_expected`). Reicht die Historie nicht so weit zurück, ist das 52-Wochen-Ergebnis `n. v.` (`insufficient_history`) und gelangt in Depot und Watchlist nicht als voller 52-Wochen-Wert in die Sortierung (die Details nennen das tatsächliche Startdatum; die Signalkarte unter **Technik** weist eine lückenfreie kürzere Historie ausdrücklich mit ihrem tatsächlichen Startdatum „seit TT.MM.JJJJ“ statt „52 Wochen“ aus). Fehlt der Schlusskurs des Stichtags (`missing_current_close`), fehlt eine andere erwartete reguläre Sitzung innerhalb des 52-Wochen-Fensters (`unexpected_gap`; Wochenenden und Börsenfeiertage zählen nicht als Lücke) oder liegt ein ungültiger/doppelter Schlusskurs vor (`invalid_history`), wird in allen drei Ansichten `n. v.` mit Grund ausgewiesen.
- **Sortierbare Spalte in Depot und Watchlist:** Depot (weiterverwendete Spalte `Abstand 52W-Hoch (%)`) und Watchlist zeigen die numerisch sortierbare Prozent-Spalte (Spaltenkopf und Auswahl `Sortierung`); fehlende Werte und zu kurze Historien (`n. v.`) stehen stets am Ende.
- **Abgrenzung zu #147 (Trend und Unterstützungen):** Die bestehenden Trend- und Unterstützungsregeln aus #147 (`technical_signals`: Stabilisierung, 52-Wochen-Tief und Fibonacci-Retracements über die letzten bis zu 252 Handelsbeobachtungen ab 200 Tagen inklusive aktuellem Kurs) bleiben von der Umstellung der Anzeigekennzahl `Abstand 52W-Hoch (%)` gesondert unberührt.

## Experimenteller Boden-Kandidat (#162)

- **Anzeigeort und Zweck:** Die aufklappbaren **Positionsdetails ohne Hover** im Depot zeigen den Hinweis **„Möglicher Boden · experimentell“** als **experimentelle Beobachtung (keine Anlageempfehlung)**, sobald alle drei Bedingungen gleichzeitig auf Basis abgeschlossener regulärer Handelssitzungen vorliegen (`technicals.experimental_bottom_candidate`). Die bisherige Trendbezeichnung „Bodenbildung“ aus #147 heißt deshalb „Stabilisierung“, sodass die Oberfläche nur eine Bodenregel vermittelt.
- **Gemeinsame Tages- und Fensterbasis:** Stichtag (`as_of_date`) ist die letzte abgeschlossene reguläre Handelssitzung im inklusiven 52-Kalenderwochen-Fenster `[Stichtag − 52 Wochen, Stichtag]` auf splitbereinigten Tagesschlusskursen in Handelswährung — identisch zu #160 (`high_52w_distance`), ohne Intraday-Kurse und ohne zusätzliche Provider-Abfragen.
- **Die drei Bedingungen (alle erforderlich, Vergleich vor Rundung):**
  1. **Drawdown zum 52-Wochen-Schlusshoch:** `100 × (Schlusskurs / 52-Wochen-Schlusshoch − 1) ≤ −20` (`BOTTOM_DRAWDOWN_THRESHOLD = -20`, exakt vor Rundung; Hoch 100 und Schluss 80 erfüllen die Bedingung, 80,01 nicht).
  2. **Schlusskurs über SMA50:** Der letzte abgeschlossene Schlusskurs liegt strikt über dem einfachen Mittel der letzten 50 abgeschlossenen regulären Schlusskurse (`SMA_MEDIUM = 50`, exakt vor Rundung).
  3. **Höheres bestätigtes lokales Tief:** Das jüngste bestätigte lokale Schlusstief im 52-Wochen-Fenster liegt strikt über dem unmittelbar vorangehenden bestätigten lokalen Schlusstief (`latest_low > previous_low`; Gleichstand erfüllt die Bedingung nicht). Verwendet wird dasselbe Swing-Fenster wie in #147 (`SWING_WINDOW = 5`, `swing_low_indices`: strikt tiefer als die 5 vorangehenden und nicht höher als die 5 folgenden regulären Schlusskurse). Ein neues Tief darf erst nach Abschluss der fünften Folgesitzung zum Hinweis beitragen; spätere Sitzungen lösen frühere Auswertungen nicht rückwirkend aus.
- **Transparenz und Datenqualität:** Die Detailansicht nennt Drawdown mit Bezugszeitraum, Schlusskurs und SMA50 sowie Datum und Wert der beiden letzten bestätigten lokalen Tiefs. Bei ausreichenden Daten und mindestens einer verfehlten Bedingung werden erfüllte und offene Kriterien einzeln ausgewiesen (ohne den Hinweis „Möglicher Boden · experimentell“). Bei fehlender oder zu kurzer Historie, fehlender 52-Wochen-Fensterabdeckung, Lücken, veraltetem Abruf (`stale_history`), abweichender Börsenzeitzone oder fehlender Kurszuordnung steht „n. v.“ mit festem deutschem Grund.

## Weitere Kennzahlen

- **RSI (14)** nach Wilder: Der erste Durchschnitt von Gewinnen und Verlusten ist das einfache Mittel der ersten 14 Veränderungen, danach geglättet mit `(alt × 13 + neu) / 14`. Einordnung „überverkauft“ unter 30, „überkauft“ über 70, sonst „neutral“. Mindestens 15 Schlusskurse. Referenz im Test: die Beispielreihe von Wilder (wie bei StockCharts veröffentlicht) ergibt nach 15 Kursen 70,46 und nach 20 Kursen 57,92.
- **Kreuzungssignal:** „Golden Cross“ oder „Death Cross“, wenn die SMA50 die SMA200 in den letzten 20 Handelstagen (`CROSS_LOOKBACK`) gekreuzt hat; bei mehreren Kreuzungen zählt die jüngste. Sonst leer. Benötigt 220 Handelstage.

Bei weniger als 200 Handelstagen sind Trend, Fibonacci und SMA200 „n. v.“ mit `insufficient_history`; `Abstand 52W-Hoch (%)` folgt der eigenen 52-Kalenderwochen-Regel oben. SMA20, SMA50 und RSI werden trotzdem berechnet, wenn ihre Mindestdaten reichen.

## Anzeige in der Positionsübersicht

Die Spalten stehen direkt hinter `Heute (%)`:

| Spalte | Anzeige | Sortierwert |
| --- | --- | --- |
| Trend | Aufwärtstrend / Seitwärts / Stabilisierung / Abwärtstrend / n. v. | Rang 4 bis 1 in dieser Reihenfolge |
| Nächste Unterstützung | Preis mit Währung, z. B. „147,80 USD“ | Preis |
| Abstand Unterstützung (%) | z. B. „-5,25 %“ | Prozentwert |
| Stärke | 1–4 | Zahl |
| RSI (14) | z. B. „28,40 (überverkauft)“ | RSI |
| Abstand 52W-Hoch (%) | z. B. „-12,30 %“ | Prozentwert |

- Die Werte bleiben numerisch; deutsche Formatierung, Währung und Trendname betreffen nur die Anzeige. So sortieren die Spaltenköpfe korrekt.
- Das Auswahlfeld `Sortierung` enthält alle neuen Spalten (absteigend). `n. v.` steht immer am Ende, Tie-Breaker ist der Name A–Z.
- `Positionsdetails ohne Hover` zeigt zusätzlich die angewendete Trendregel, alle Unterstützungszonen mit beteiligten Methoden, die nächste Unterstützung, RSI, Abstand zum 52-Wochen-Hoch, das Kreuzungssignal und den experimentellen Boden-Kandidaten (mit Kriterienstatus oder Grund bei „n. v.“).
- Unter der Tabelle steht: „Technische Kennzahlen aus Tagesschlusskursen in Handelswährung. Keine Anlageempfehlung.“
- Zeitraumwahl und Kursentwicklungs-Schalter der Treemap verändern die neuen Spalten nicht.
- Die Werte liegen im `DashboardBundle` (`technical_signals`, in derselben Reihenfolge wie `valuation.groups`) und werden mit dem Bundle atomar ausgetauscht.

## Signalkarte in Technik › Signale (#184)

Der erste Bereich von Technik zeigt dieselben Kennzahlen für die gewählte Aktie des geladenen Snapshots. `exploration/technical_card.py` wandelt die Schlusskurse des Snapshots über `str` in `Decimal` und ruft `technical_signals` auf; SMA200-Status, Momentum 12–1, 52-Wochen-Hoch und Boden-Kandidat laufen wie in `refresh._listing_period_results` über eine `PriceHistory` und den Börsenkalender (`local_source.venue_calendar`). „Jetzt“ ist `retrieved_at` des Snapshots, nie die Uhr. Die `PriceHistory` baut `summary.bundle_history`, dieselbe Funktion wie bei der Kachel „Abstand zum Hoch“, damit beide denselben Wert zeigen. Gleiche Schlussreihe ergibt damit dieselben Zahlen wie in Depot und Watchlist. `technicals.py` und deren Spalten bleiben unverändert.

- Ohne Sitzungskalender der Börse (`calendar_incomplete`) sind SMA200-Status, Momentum 12–1, Boden-Kandidat und 52-Wochen-Hoch „n. v.“; die übrigen Felder bleiben sichtbar.
- Weicht die Zeitzone des Anbieters von der des Handelsplatzes ab (`exchange_timezone_mismatch`), bleiben dieselben vier sitzungsbasierten Felder „n. v.“ mit Grund. Im **Depot** (Tages- und Live-Lauf) werden Kursperioden und technische Signale als „n. v.“ (`exchange_timezone_mismatch`) geführt; der Live-Lauf ersetzt „Heute“ nicht durch einen ungeprüften gespeicherten Schlusskurs, aktualisiert aber Live-Kurs und Positionswert. In der **Signalkarte** unter **Technik › Signale** bleiben die schlusskursbasierten Felder (z. B. Trend, Unterstützungen, RSI) sichtbar, tragen aber jeweils den kurzen Hinweis „Börsenzeitzone passt nicht zum Handelsplatz; Wert kann um eine Sitzung abweichen.“ (Eigentümerentscheidung 31.12.2026, #414). Felder, die bereits „n. v.“ sind, behalten ihren Grund ohne diesen Zusatz. Ohne Abweichung bleibt die Signalkarte unverändert ohne Hinweis.
- Das Kreuzungssignal braucht die SMA200: unter 200 Schlusskursen steht „n. v. (zu kurze Kurshistorie)“, sonst „keines“, wenn in den letzten 20 Handelstagen nichts kreuzte.
- Fehlende oder nicht endliche Schlusskurse werden verworfen und nie als Preis behandelt.
- In der Web-App öffnet der Name eines Feldes (außer „Kurs“) seine
  [Erklärung](HANDBOOK.md#begriffe-in-der-web-app); Streamlit zeigt daneben ein ⓘ.
- `compute_signal_card` speichert die fertigen Anzeigetexte, Grundcodes und Handbuchanker als `SignalCardData` (siehe [Theme-Daten](EXPLORATION.md#theme-daten)).
- Tests: `tests/test_technical_card.py` (Handrechnung 1…250, Gleichheit mit `technical_signals`, kurze Historie, fehlender Kalender) und `test_technik_opens_with_the_signal_card_offline` in `tests/test_exploration.py`.

## Demo

Die Demo zeigt feste, erfundene Werte (`demo.demo_technical_signals` und `demo.demo_watchlist_entries`): Demo-Aktie A im Aufwärtstrend, über dem SMA200 mit positivem Kursmomentum 12–1 und verfehltem Drawdown-Kriterium beim experimentellen Boden-Kandidaten; Demo-Fonds B in Stabilisierung mit Death Cross, unter dem SMA200, negativem Kursmomentum 12–1 und dem Hinweis „Möglicher Boden · experimentell“ in den Positionsdetails. In der Demo-Watchlist sind für SMA200 auch „Auf SMA200“ und „n. v.“, für Kursmomentum 12–1 positive, negative, Nullwerte und „n. v.“ sowie für „Abstand 52W-Hoch (%)“ ein neues Schlusshoch (`0,00 %`), negative Abstände und „n. v.“ bei zu kurzer Historie bzw. fehlender Zuordnung sichtbar.

## Gesamtabnahme #157 (#163)

Geprüfter Commit: `e5433c7` auf `agents/epic-157` (15.12.2026). Er enthält den Head von PR #147 (`06faab5`) und die Teil-PRs #164 (#158), #168 (#159), #169 (#160), #170 (#161) und #171 (#162). Ein Probe-Merge gegen `origin/main` (`3841f9b`) ist konfliktfrei, 33 Commits über `main`.

- **Befehle:** `uv run --locked ruff check .` meldet keine Befunde. `uv run --locked pytest` ergibt 2070 bestanden, 0 fehlgeschlagen.
- **Demo** (`PORTFOLIO_MODE=demo`, Headless-Chromium, 1440 px und 390 px):
  - Depot: Trendspalte, Kachelzeile „Über/Unter SMA200“ und Depotkennzahl „1 von 2 auswertbaren Positionen über dem SMA200 · 0 ohne ausreichende Daten“.
  - Positionsübersicht: sortierbare technische Spalten, Kursmomentum 12–1 und Abstand 52W-Hoch.
  - Positionsdetails: „Möglicher Boden · experimentell“ bei Demo-Fonds B, Kriterienstatus 2/3 bei Demo-Aktie A.
  - Watchlist: SMA200-Status inklusive „Auf SMA200“ und „n. v.“, Kursmomentum positiv, negativ, 0,00 % und „n. v.“, 52W-Hoch inklusive 0,00 % und kurzer Historie.
  - Fundamental › Innerer Wert: 2×2-Matrix aus DCF-Sicherheitsabschlag und SMA200 mit vier zugeordneten und vier nicht zugeordneten Titeln (mit Grund). ETFs sind ausgeschlossen.
  - Bei 390 px umbrechen Tabellen und Details ohne Hover. Breite Tabellen scrollen horizontal.
- **Gleiche Werte über die Ansichten:** Demo-Aktie A steht in Depot, Treemap und Fundamental › Innerer Wert jeweils „Über SMA200“. Demo-Aktie NYSE zeigt in Watchlist und Fundamental › Innerer Wert jeweils „n. v. (zu kurze Kurshistorie)“. Automatisch abgedeckt durch `test_depot_and_watchlist_match_for_same_listing_and_as_of_date` (#159), `test_three_views_agree_on_same_listing_and_as_of_date` (#160) und `test_ac2_shared_daily_sma200_maps_above_at_below_and_missing` (#161).
- **Kurze Historien und fehlende DCF-Daten:** abgedeckt durch die Tests zu `insufficient_history` und `test_no_document_means_assumptions_missing_even_with_current_fundamentals`. Sichtbar in der Demo als „Annahmen fehlen“, „Modell nicht unterstützt“ und „Zuordnung fehlt“.
- **Grenze des Boden-Kandidaten:** Ein Rückgang um mindestens 20 % wird vor der Rundung geprüft. Hoch 100 und Schluss 80 erfüllen die Bedingung, 80,01 nicht (`test_drawdown_threshold_is_evaluated_before_rounding`, `test_each_condition_missed_individually_and_equal_lows_tie`).
- **Offener Befund, kein Blocker:** Streamlit 1.66 zeigt leere Zellen in `st.dataframe` als graues „None“ statt „n. v.“, weil `na_rep` des Stylers dort nicht greift. Das betrifft Watchlist (Kursmomentum, 52W-Hoch) und Depot („Seit Kauf“, bestand schon auf `main`). Der Wert bleibt erkennbar und erscheint nie als 0,00 %. Der Befund ist als #172 nachverfolgt.

## Nicht im Umfang

Pivot-Punkte und Volumenprofil (brauchen Hoch, Tief und Volumen in `HistoryPoint`), Widerstände oberhalb des Kurses, weitere nicht vereinbarte technische Spalten in der Watchlist, technische Spalten im Indexdetail von Märkte, Marken im Kurschart, Alarme sowie Kauf- oder Verkaufsempfehlungen.
