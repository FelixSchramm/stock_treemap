# Kursperioden (Heute, Woche, Monat, Jahr)

`portfolio_dashboard.price_periods` setzt [ADR 0006](adr/0006-kursentwicklung.md)
als reine Fachlogik um: kein Provider-, Streamlit- oder Systemzeitzugriff.
`price_period_returns(history, quote, sessions, now)` liefert für alle vier
`PricePeriod`-Werte ein `PeriodReturn` mit Prozent `(P_aktuell / P_Referenz − 1) × 100`
in Handelswährung oder „n. v.“ (`percent is None`) mit stabilem `reason`.
Kurs-, Referenz- und Zieldatum sowie die Einheit bleiben im Ergebnis sichtbar;
bei Fehlern, die die erwartete Sitzung kennen (z. B. `missing_current_close`,
Quote-Gründe), bleiben `current_date` und `market_open` erhalten.

## Eingaben

- `history`/`quote`: `PriceHistory`/`PriceObservation` aus `market_data`. Beide
  müssen `YAHOO_SPLIT_ADJUSTED_PRICE` tragen (Split-bereinigt, ohne Dividenden);
  die Schlusskurse werden unverändert verglichen und nie ein zweites Mal
  adjustiert. `split_ratio` wird nur als Ereignis geführt, nicht angewendet.
  FX und Dividenden fließen nicht ein.
- `sessions`: `SessionCalendar` mit erwarteten regulären Handelstagen
  (lokale Börsendaten, explizit vom Aufrufer, keine Kalenderbibliothek) sowie
  Öffnungs-/Schlusszeit, optional eine Mittagspause (`break_start`/`break_end`)
  und je verkürztem Handelstag ein früherer Schluss (`early_closes`, siehe
  [Verkürzte Handelstage](#verkürzte-handelstage)).
  `first_day`/`last_day` geben die Abdeckung des Kalenders an. Liegt das lokale
  Börsendatum außerhalb, reicht ein Zieltag vor `first_day`, oder enthält die
  Historie neuere Balken an Tagen, die der Kalender nicht führt, ergibt sich
  `calendar_incomplete` (kein Rückwärtsüberbrücken über einen abgelaufenen
  Kalender).
  Die Kalender der deutschen und US-Handelsplätze (`local_source.venue_calendars`,
  US-Feiertage inklusive Wochenend-Ersatzregel) beschreibt
  [WATCHLIST_QUOTES.md](WATCHLIST_QUOTES.md#us-kalender). Für die übrigen
  Handelsplätze (`local_source.INTL_VENUES`, #134) liefert `exchange_calendars`
  die Sitzungstage; die Abdeckung endet dort, wo die Bibliothek Feiertage kennt.
- `now`: zeitzonenbewusster Zeitpunkt (injiziert); die Börsenzeitzone stammt
  aus der Historie.

### Verkürzte Handelstage

An verkürzten Tagen gilt für alle Vergleiche mit der Schlusszeit der frühere
Schluss dieses Tages (`SessionCalendar.close_on`): laufende Sitzung, letzter
abgeschlossener Handelstag, Frische einer Historie, Börsenuhr und gespeicherte
Sitzungszeiten. Die Zeiten stammen aus `exchange_calendars` (#166): US-Plätze aus
`XNYS`, Xetra (`GER`) aus `XETR`, die übrigen Plätze und London aus ihrem eigenen
Börsenkalender. Tage, die die Bibliothek nicht kennt, behalten die reguläre
Schlusszeit. Endet ein halber Tag bis zum Ende der Mittagspause (Hongkong), hat er
keine Pause. Nicht modelliert sind späte Eröffnungen, außerplanmäßige Schließungen
und frühere Schlüsse der übrigen deutschen Plätze (`FRA`, `STU`, `MUN`, `DUS`).

## Regeln

- Läuft die Sitzung (Handelstag, Öffnung <= lokale Zeit < Schluss), zählt der
  Kurs der Quote (muss vom heutigen Tag, innerhalb der Sitzung und nicht nach
  dem eigenen Abrufzeitpunkt `retrieved_at` liegen, gleiche Einheit/Basis).
  Stammt die Quote aus einer früheren Sitzung oder liegt sie nach ihrem
  Abrufzeitpunkt, ist nur „Heute“ „n. v.“ (`stale_quote`, z. B. bei
  verzögerten Kursen kurz nach Öffnung oder Instrumenten ohne Handel am Tag);
  Woche, Monat und Jahr rechnen dann wie vor der Eröffnung ab dem letzten
  abgeschlossenen Schlusskurs vor der laufenden Sitzung (fehlt dieser,
  `missing_current_close`). Alle übrigen Quote-Gründe (z. B. `missing_quote`,
  `missing_quote_time`, `unit_mismatch`, `unknown_adjustment_basis`) lassen
  alle vier Perioden auf „n. v.“. Ein Kurs nach dem Laufstart bleibt gültig,
  solange er vor seinem Abruf liegt. Der unvollständige heutige
  Historienbalken wird ignoriert. Sonst gilt die letzte abgeschlossene
  Sitzung (Wochenende, Feiertag, vor Öffnung, nach Schluss) mit ihrem
  Schlusskurs.
- Mittagspause (`break_start` <= lokale Zeit < `break_end`, nur Tokio und
  Hongkong, `local_source.LUNCH_BREAKS`, #133): Die Sitzung ist nicht beendet,
  es zählt weiter die Quote mit dem letzten Kurs des Vormittags. Weil nicht
  gehandelt wird, ist `market_open` in der Pause `False`.
- Heute: Referenz ist der Schluss der vorherigen erwarteten Sitzung.
- Woche: 7 Kalendertage vor dem Kursdatum; Monat/Jahr: ein Kalendermonat/-jahr
  davor, Tag auf Monatsende begrenzt (29. Februar wird zum 28. Februar).
- Referenz ist der Schluss der letzten erwarteten Sitzung am oder vor dem
  Zieltag. Fehlen Balken erwarteter Sitzungen, werden höchstens
  `MAX_MISSING_SESSIONS` (2) übersprungen; danach `unexpected_gap`. Nicht
  erwartete Tage (Feiertage) zählen nicht als Lücke.

## Gründe für „n. v.“

`history_unavailable`, `unknown_adjustment_basis`, `missing_quote`,
`missing_quote_time`, `stale_quote`, `unit_mismatch`, `calendar_incomplete`,
`missing_current_close`, `missing_reference_close` (Heute), `insufficient_history`
(Historie beginnt nach dem Zieltag, z. B. neu gelistet), `unexpected_gap`,
`zero_reference`.

Im Depot gilt außerdem `exchange_timezone_mismatch`: Meldet die Historie eine
andere Zeitzone als der Handelsplatz (`watchlist_sheet.EXCHANGES`), sind alle
vier Perioden und alle technischen Signale „n. v.“, auch Trend, Unterstützungen,
Widerstände und RSI. Die Bewertung der Position aus dem aktuellen Kurs bleibt
davon unberührt.
