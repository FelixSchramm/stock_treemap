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

Depot, Watchlist und Märkte verwenden die gespeicherten Tageswerte. Ein jüngerer Live-Stand ergänzt Kurse, EUR-Bewertung und die entsprechenden Werte für **Heute**. Für **Seit Kauf** stammen Bewertung und Rendite aus demselben Tagesstand. Fehlt bei einem Live-Kurs das Referenzdatum, erscheint es als „n. v.“. Börsenuhr, Wirtschaftstermine und Indexdetails stammen ebenfalls aus dem Snapshot.

Über der Ansicht steht der jüngste verwendbare Datenstand in UTC. Der Hinweis nennt einen gespeicherten fehlgeschlagenen Lauf und warnt bei einem Tagesstand mit mehr als 24 Stunden auf Handelstagen in Deutschland oder den USA. Maßgeblich ist der Kalendertag in Berlin. Wochenenden und gemeinsame Börsenfeiertage zählen bei dieser Frist nicht mit. Vor der Anmeldung bleibt die öffentliche Marktstartseite verfügbar.

Für einen lokalen Test eignet sich `PORTFOLIO_SNAPSHOT_DIR=src/portfolio_dashboard/demo_snapshot` zusammen mit `PORTFOLIO_MODE=local` und `--server.address 127.0.0.1`.

Technik, Fundamental und Sentiment laden die Unternehmensliste, Kennzahlen und Signalkarten
aus der Kerndatei. Themen und Vergleichsreihen liegen in den Analysedateien der ausgewählten
Unternehmen. Innerer Wert verwendet die gespeicherte Übersicht, Matrix und Detailansicht.
Nur ein gültiger, geänderter DCF-Entwurf wird in der App berechnet.
Der Bewertungsstand zeigt den Zeitpunkt der gespeicherten Bewertung. Ein neuer
Backend-Lauf für einen anderen Bereich verschiebt diesen Zeitpunkt nicht.

Snapshot-Schema 2 ergänzt den Szenariostand für den Editor mit den gespeicherten manuellen
Ergänzungen. In Schema 1 bleiben die gespeicherten Ergebnisse sichtbar. Bei bereits
gespeicherten Annahmen steht der Editor nach Veröffentlichung des Szenariostands zur Verfügung.
