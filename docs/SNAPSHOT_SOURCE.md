# Snapshot-Daten für Depot, Watchlist und Märkte

Im Demo-Modus liest die App den mitgelieferten synthetischen Snapshot. Lokal verwendet sie `PORTFOLIO_SNAPSHOT_DIR` mit `manifest.json` und den dazugehörigen Dateien. Im Produktivmodus liest sie den privaten R2-Bucket nach der Besitzerprüfung. Im Streamlit-Abschnitt `[r2]` stehen `endpoint` (HTTPS), `bucket`, `access_key_id` und `secret_access_key`.

Der Reader speichert das Tages- und Live-Manifest je Quelle für 60 Sekunden zwischen. Die Antwort auf **Aktualisieren** enthält den verfügbaren veröffentlichten Stand. Der separate Pi-Auftrag folgt mit #205. Dateien mit Inhalts-Hash im Namen liegen in einem begrenzten Cache. Die App prüft die Integrität der Objekte und öffnet die Kerndatei im Arbeitsspeicher. Sie akzeptiert das aktuelle und das unmittelbar vorherige Snapshot-Schema.

Depot, Watchlist und Märkte verwenden die gespeicherten Tageswerte. Ein jüngerer Live-Stand ergänzt Kurse, EUR-Bewertung und die entsprechenden Werte für **Heute**. Für **Seit Kauf** stammen Bewertung und Rendite aus demselben Tagesstand. Fehlt bei einem Live-Kurs das Referenzdatum, erscheint es als „n. v.“. Börsenuhr, Wirtschaftstermine und Indexdetails stammen ebenfalls aus dem Snapshot.

Über der Ansicht steht der jüngste verwendbare Datenstand in UTC. Der Hinweis nennt einen gespeicherten fehlgeschlagenen Lauf und warnt bei einem Tagesstand mit mehr als 24 Stunden auf Handelstagen in Deutschland oder den USA. Maßgeblich ist der Kalendertag in Berlin. Wochenenden und gemeinsame Börsenfeiertage zählen bei dieser Frist nicht mit. Vor der Anmeldung bleibt die öffentliche Marktstartseite verfügbar.

Für einen lokalen Test mit allen drei Ansichten eignet sich `PORTFOLIO_SNAPSHOT_DIR=src/portfolio_dashboard/demo_snapshot` zusammen mit `PORTFOLIO_MODE=local` und `--server.address 127.0.0.1`.
