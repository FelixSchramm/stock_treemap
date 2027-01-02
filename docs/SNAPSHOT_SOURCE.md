# Snapshot-Daten im Dashboard

Im Demo-Modus liest die App den mitgelieferten synthetischen Snapshot. Lokal verwendet sie `PORTFOLIO_SNAPSHOT_DIR` mit `manifest.json` und den dazugehörigen Dateien. Im Produktivmodus liest sie den privaten R2-Bucket nach der Besitzerprüfung. Im Streamlit-Abschnitt `[r2]` stehen `endpoint` (HTTPS), `bucket`, `access_key_id` und `secret_access_key`.

Der Reader speichert das Tages- und Live-Manifest je Quelle für 60 Sekunden zwischen.
Dateien mit Inhalts-Hash im Namen liegen in einem begrenzten Cache. Die App prüft die
Integrität der Objekte und öffnet die Kerndatei im Arbeitsspeicher. Sie akzeptiert das
aktuelle und das unmittelbar vorherige Snapshot-Schema.

Im Produktivmodus (nach Login und Besitzerprüfung) legt **Aktualisieren** einen Auftrag
unter `inputs/requests/<uuid4>.json` an: auf Depot, Watchlist, Märkte und Innerer Wert als
`full` (dauert einige Minuten), auf den Analyse-Tabs als `company` mit dem Schlüssel des
gezeigten Unternehmens. Die Analysedaten aller Unternehmen werden nachts aktualisiert.
Solange ein Auftrag offen ist, verhindert die App einen zweiten Auftrag und fragt alle
10 Sekunden `data/status/<id>.json` ab („wartet“, „läuft“, „fertig“ oder
„fehlgeschlagen“ mit Grund). Nach `fertig` lädt die App den Snapshot genau einmal neu.
Nach 30 Minuten ohne Endstatus erscheint „Status unbekannt – später neu laden“.

Im DCF-Editor schreibt Speichern eine Annahmen-Datei unter
`inputs/assumptions/<Identität>/<ISO-Zeit>.json` mit der Basisrevision und stellt einen
gekoppelten `valuation`-Auftrag ein. Bei einem Revisionskonflikt (`conflict`) zeigt die App
„Annahmen wurden inzwischen geändert – bitte neu laden“. Im Demo-Modus sind beide
Schaltflächen mit Hinweis deaktiviert; es wird nichts geschrieben. Im lokalen Modus ohne
R2 lädt **Aktualisieren** direkt den lokalen Snapshot neu.

Depot, Watchlist und Märkte verwenden die gespeicherten Tageswerte. Ein jüngerer Live-Stand ergänzt Kurse, EUR-Bewertung und die entsprechenden Werte für **Heute**. In **Märkte** und auf der Startseite folgen auch **Woche**, **Monat**, **Jahr** und deren Marktbreite dem Live-Kurs ([Märkte-Ansicht](MARKETS_VIEW.md#web-app)). Für **Seit Kauf** stammen Bewertung und Rendite aus demselben Tagesstand. Zur Live-Veränderung **Heute** zeigen Depot und Watchlist das Datum ihres Referenzschlusskurses. Fehlt es (kein Referenzschlusskurs), steht im Depot „n. v.“ und in der Watchlist „—“. Börsenuhr, Wirtschaftstermine und Indexdetails stammen ebenfalls aus dem Snapshot.

Ein Live-Stand gilt nur, wenn sein Manifest in `core_sha256` die geladene Kerndatei nennt.
Nennt es eine andere oder keine (Live-Dateien der vorherigen Version), zeigt die App die
Tageswerte mit ihrem eigenen Zeitstempel ([Live-Kurse](PI_BACKEND.md#live-kurse)).

Über der Ansicht steht der jüngste verwendbare Datenstand in UTC. Der Hinweis nennt einen gespeicherten fehlgeschlagenen Lauf und warnt bei einem Tagesstand mit mehr als 24 Stunden auf Handelstagen in Deutschland oder den USA. Maßgeblich ist der Kalendertag in Berlin. Wochenenden und gemeinsame Börsenfeiertage zählen bei dieser Frist nicht mit. Vor der Anmeldung bleibt die öffentliche Marktstartseite verfügbar.

Für einen lokalen Test eignet sich `PORTFOLIO_SNAPSHOT_DIR=src/portfolio_dashboard/demo_snapshot` zusammen mit `PORTFOLIO_MODE=local` und `--server.address 127.0.0.1`.

Technik, Fundamental und Sentiment laden die Unternehmensliste, Kennzahlen und Signalkarten
aus der Kerndatei. Themen und Vergleichsreihen liegen in den Analysedateien der ausgewählten
Unternehmen. Innerer Wert verwendet die gespeicherte Übersicht, Matrix und Detailansicht.
Nur ein gültiger, geänderter DCF-Entwurf wird in der App berechnet.
Der Bewertungsstand zeigt den Zeitpunkt der gespeicherten Bewertung. Ein neuer
Backend-Lauf für einen anderen Bereich verschiebt diesen Zeitpunkt nicht.

Die [Rendite](PI_BACKEND.md#rendite-im-tageslauf) ist eine zusätzliche Zeile der
Kerndatei ohne neues Schema. `SnapshotCoordinator.depot_performance()` liefert sie
oder `None`, wenn der Snapshot sie noch nicht hat. Live-Stände ändern sie nicht.
Für das [Risiko](PI_BACKEND.md#risiko-im-tageslauf) gilt dasselbe mit `depot_risk()`.

Snapshot-Schema 2 ergänzt den Szenariostand für den Editor mit den gespeicherten manuellen
Ergänzungen. Schema 3 ergänzt den Marktstand um die [Marktstimmung](MARKET_SENTIMENT.md).
Schema 4 ergänzt die Live-Dateien um das Referenzdatum der Veränderung **Heute** und das
Live-Manifest um die zugehörige Kerndatei. Schema 5 ergänzt die Watchlist-Einträge um die ISIN.
Die Schemas 1 bis 3 werden nicht mehr gelesen.

## Speicherausfall im Hosted-Dashboard (#504)

Im schreibgeschützten Hosted-Modus hält der Prozess den letzten vollständigen
Stand im Arbeitsspeicher. Dazu gehören die Kerndaten, die komprimierten
Analysedateien und die zugehörigen Live-Werte. Der Speicherbedarf wächst mit
der Größe der veröffentlichten Analysedateien. Unveränderte Dateien werden beim
Wechsel auf einen neuen Stand wiederverwendet.

Schlägt das Lesen oder Prüfen eines neuen Stands fehl, bleiben die bisherigen
Werte verfügbar. Die Statusleiste und `/api/status` melden den Abruffehler und
zeigen das weiterlaufende Alter der vorhandenen Daten. Die nächste Anfrage nach
60 Sekunden löst einen weiteren Abruf aus. Ist nach einem Neustart nur eine Live- oder
Analysedatei unlesbar, erscheint der Tagesstand ohne Live-Werte mit demselben Hinweis.
Ohne lesbare Kerndatei erscheint der Hinweis auf fehlende Daten, bis ein Abruf gelingt.
Ein inkompatibles Schema zeigt den eigenen Update-Hinweis und sperrt die Datenansichten.
Der R2-Reader des Hosted-Dashboards wartet je Versuch bis zu zwei Sekunden auf die
Verbindung und bis zu drei Sekunden auf einen Lesevorgang. Pro SDK-Aufruf gibt es
höchstens zwei Versuche. Die anderen Apps behalten ihr bisheriges Verhalten.

## Quellenzeiten je Datenbereich (#466)

Um eine neu veröffentlichte Generation (`generated_at`) vom tatsächlichen Datenalter zu
trennen, enthält das Tages-Manifest optional `source_times` je Datenbereich sowie optional
`source_time` je Eintrag `files["analysis/<Schlüssel>"]`. Das Snapshot-Schema bleibt
unverändert (Schema 5); ältere unterstützte Manifeste ohne diese Felder werden weiter
geladen (`source_times == {}`, `analysis_source_times == {}`). Dateisystem- oder
Objekt-Änderungszeiten werden nicht verwendet.

Jeder Eintrag hat dasselbe Format (`SourceTime` in `snapshot_source.py`):

- `oldest_at`: ältester bekannter UTC-Zeitstempel (`YYYY-MM-DDTHH:MM:SS+00:00`) oder `null`.
- `newest_at`: jüngster bekannter UTC-Zeitstempel oder `null`.
- `known_count`: Anzahl der Einträge mit bekanntem exakten UTC-Zeitstempel.
- `total_count`: Gesamtanzahl der im Bereich vorhandenen Einträge.
- `as_of`: optionales ISO-Kalenderdatum (`YYYY-MM-DD`, z. B. Berliner Laufdatum) oder `null`.

Bereiche und Datenherkunft:

- `depot` und `watchlist`: gespeicherter Schreibzeitpunkt aus `snapshots.written_at` zum
  jeweiligen `results`-Tag (`scope='depot'|'watchlist', key='', name='bundle'`). Eine fehlende
  Watchlist hat keinen Eintrag in `source_times`.
- `markets`: Quellzeiten für Kurse und Marktstimmung aus `results`
  (`scope='markets', key='', name='source_times'`). Bei einem unvollständigen oder
  für den Tagesvergleich unbrauchbaren Yahoo-Kursabruf und beim Rückgriff auf
  eine bereits verfügbare Kurshistorie bleibt die vorige Kurszeit erhalten.
  Fehlt eine gültige vorige Kurszeit, ist sie unbekannt. Für
  die Marktstimmung zählt der älteste Abrufzeitpunkt der angezeigten Werte, auch bei einem
  übernommenen Wert. `total_count` ist 2. Zu älteren Marktständen ohne passende
  Quellzeiten liefert `MarketBundle.fetched_at` wie bisher einen Zeitstempel
  (`total_count` ist 1).
- `fundamentals`: aggregierte Zeiten aus `valuation`-Detailzeilen (`scope='valuation',
  name='detail'`), ausschließlich aus `fundamentals.last_checked_at` (Fallback:
  `fundamentals.retrieved_at`). `last_attempt_at` (fehlgeschlagene Versuche) und
  `snapshots.written_at` (Rechenzeitpunkt, weiter über `SnapshotCoordinator.valuation_at`)
  werden nicht verwendet. Es werden keine privaten Unternehmens- oder Identitäts-IDs im
  Manifest veröffentlicht.
- `analysis`: auf Bereichsebene über alle exportierten Yahoo-Unternehmen aggregiert
  (`total_count` = Anzahl exportierter Unternehmen, `known_count` = Anzahl mit mindestens
  einem gültigen `datasets.fetched_at`). Auf Unternehmensebene steht `source_time` direkt am
  jeweiligen Manifest-Eintrag (`files["analysis/<Schlüssel>"]`), sodass der Reader keine
  Analysedateien beim Start laden muss. `known_count` und `total_count` zählen dort die
  gespeicherten Datensätze des Unternehmens.

Regeln für fehlende, reine Datums- und gemischte Zeitstände:

- Fehlende Bereiche entfallen aus `source_times`.
- Reine Datumsquellen (nur `as_of`, kein passender zeitzonenbehafteter UTC-Zeitstempel)
  behalten `oldest_at = null`, `newest_at = null`, `known_count = 0` und `as_of`. Es wird
  nie eine Uhrzeit erfunden.
- Gemischte Bereiche zeigen mit `oldest_at` und `newest_at` die gesamte Spannweite und mit
  `known_count < total_count` fehlende Einzelzeitstempel, sodass alte Eingänge nicht frisch
  wirken.
- Fehlgeschlagene Abrufe lassen `datasets.fetched_at` bzw. `last_checked_at` / `retrieved_at`
  unverändert und erneuern den Datenstand nicht.
- Lokaler Reader (`SnapshotSource.from_dir`) und R2-Reader (`SnapshotSource.from_r2`) werten
  dieselben Manifest-Bytes aus und liefern über `SnapshotCoordinator.source_times`,
  `source_time(area)` und `analysis_source_time(key)` identische Metadaten.

## Datenalter in Prüfung und Statusanzeige (#467)

Die Erzeugungszeit des Manifests (`generated_at`), das tatsächliche Depot-Datenalter
(`source_times.depot.oldest_at`) und ein jüngerer Live-Stand (`live_at`) werden getrennt
ausgewertet und ausgewiesen:

- **Teilaktualisierung vs. Depot-Alter**: Ein reiner Firmen- oder Analyselauf erneuert nur
  `generated_at` und die betroffene Analysedatei. Ist `source_times` vorhanden, misst die
  Altersprüfung in beiden Dashboards (`build_banner`, `/api/status`) sowie in
  `backend/verify.py` (lokales Verzeichnis und R2) das Depot-Alter gegen
  `source_times.depot.oldest_at`, sodass ein veraltetes Depot trotz frischem Manifest als
  veraltet markiert bzw. abgelehnt wird. Ein jüngerer Live-Stand behält seinen eigenen
  Zeitstempel (`live_at`), kann eine veraltete Depot-Basis aber nicht freischalten.
- **Getrennte Fristen**: `backend/verify.py` hält seine strikte 30-Stunden-Grenze
  (Echtzeit, unabhängig vom Handelskalender). Banner und `/api/status` halten die
  Handelstagsregel (24 Stunden auf `GER`/`NYQ`-Handelstagen nach Berliner Kalendertag).
  Wochenenden bleiben daher im UI unauffällig, während `verify.py` die 30-Stunden-Grenze
  weiterhin meldet.
- **Alt-Manifeste und unbekanntes Alter**: Fehlt `source_times` im Manifest (z. B.
  unterstützte ältere Snapshots und `demo_snapshot/`), fällt die Prüfung klar erkennbar auf
  `generated_at` zurück. Ist `source_times` vorhanden, fehlt jedoch `depot` oder trägt
  keinen gültigen zeitzonenbehafteten UTC-Zeitstempel (etwa reine Datumsangabe), wird ein
  unbekanntes Depot-Datenalter gemeldet (`stale=true` bzw. Fehler in `verify.py`).
- **Bereichszeiten in beiden Clients**: `/api/status` liefert `generated_at`, `daily_at`,
  `live_at`, `depot_age_unknown`, `source_time_fallback`, `areas` und `area_lines`
  getrennt für Depot, Watchlist, Märkte, Fundamentaldaten und Analyse (plus aktive
  Live-Kurse und abweichende Manifest-Erzeugungszeit). Web-Statusleiste und
  Streamlit-Banner zeigen diese Zeilen aufklappbar unter **Datenalter je Bereich**; ein
  fehlender optionaler Bereich macht ein gültiges Depot nicht ungültig.
- Fehlgeschlagene Läufe, Demo-Verhalten (`stale=false`, synthetisch) und unterstützte
  Schemas bleiben unverändert.

## Aktualisieren in der Web-App (#238)

Der Knopf **Aktualisieren** steht in der Statusleiste jeder Ansicht. Auf Technik, Fundamental und
Sentiment beauftragt er einen `company`-Lauf für das gezeigte Unternehmen, sonst einen `full`-Lauf,
auch unter „Innerer Wert“, weil die Übersicht alle Aktien umfasst. Darunter steht „wartet“, „läuft“,
„fertig“ oder „fehlgeschlagen“ mit Grund. Die App fragt alle 10 Sekunden nach, höchstens 30 Minuten
lang, danach steht dort „Status unbekannt – später neu laden“. Bei „fertig“ lädt sie Ansicht und
Datenstand neu, ein geöffnetes Detail-Blatt bleibt offen. Das Handbuch bleibt an der Lesestelle stehen.
Unter der Statusleiste steht, was ein Lauf der offenen Ansicht umfasst (`notes` von `GET /api/requests`).

- `POST /api/requests` mit `{"kind": "full"|"company"|"valuation", "key": …}` legt
  `DEPOT_INPUTS_DIR/requests/<uuid4>.json` an ([Format](PI_BACKEND.md#aktualisierungsaufträge)).
  Liegt dort schon ein Auftrag derselben Art mit demselben Schlüssel, auch ein laufender, liefert der
  Server dessen ID. Unbekannte Art oder unpassender Schlüssel ergeben 422.
- `GET /api/requests/<id>` liest `status/<id>.json` im Snapshot-Verzeichnis und liefert `status`,
  `label`, `final` und `reload`. Ohne Statusdatei gilt der Auftrag als wartend. Das Backend muss dafür
  über `DEPOT_SNAPSHOT_DIR` in dasselbe Verzeichnis spiegeln. Bei „fertig“ liest der Server das
  Manifest sofort neu, statt es bis zu 60 Sekunden aus dem Cache zu nehmen.
- `GET /api/requests` meldet mit `available` und `message`, ob Aufträge möglich sind. Im Demo-Modus
  und ohne `DEPOT_INPUTS_DIR` ist der Knopf mit Hinweis gesperrt, die beiden anderen Endpunkte
  antworten mit 503.

Jeder `POST` muss direkt aus dem Tailnet (`100.64.0.0/10`) oder von `127.0.0.1` kommen und darf weder
`Forwarded` noch `X-Forwarded-For` oder `X-Real-IP` tragen, sonst antwortet der Server mit 403
([ADR 0015](adr/0015-web-app.md)). Ein Body ohne `Content-Type: application/json` ergibt 422, damit
keine fremde Website über den Browser des Besitzers einen Auftrag auslöst. Dieselben Regeln gelten für
die [DCF-Vorschau und das Speichern von Annahmen](VALUATION_DETAIL.md#editor-in-der-web-app-239).
