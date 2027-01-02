# ADR 0020: Plattformneutraler Container für die Hosted-Web-App

- **Datum:** 2027-01-02
- **Status:** Angenommen; **Anbieterwahl offen**
- **Herkunft:** Epic #480 (Issue #502, aufbauend auf #505–#509 und #501); Anbieterentscheidung bleibt beim Besitzer.
- **Ergänzt:** [0009](0009-betrieb-und-qualitaet.md), [0014](0014-pi-backend-und-r2.md), [0015](0015-web-app.md)

## Kontext

Die Web-App soll für den Besitzer allein online erreichbar sein, ohne dass der Rechenworker
einen öffentlichen Eingang benötigt ([ADR 0014](0014-pi-backend-und-r2.md)). Der Anbieter
(Google Cloud Run, Fly.io, Cloudflare Containers oder ein Tunnel zum eigenen Server) ist noch
nicht ausgewählt; das Repository darf weder an einen bestimmten Anbieter gebunden sein noch
echte Konten, Domains, Buckets oder Zugangsdaten enthalten.

## Entscheidung

Die Hosted-Web-App wird als **plattformneutraler Container** ausgeliefert (`Dockerfile`,
Build-Ziel `web`), sodass derselbe unveränderliche Image-Digest ohne Codeänderung auf
beliebigen Container-Plattformen läuft:

- **Einstieg und Identität:** `python -m portfolio_dashboard.web.hosted` mit dem Extra
  `firebase-auth`, `APP_AUTH_MODE=hosted`, `owner_only=True` und `APP_AUTH_TLS_PROXY=1` hinter
  dem TLS-Proxy des Anbieters. Fehlende oder widersprüchliche Einstellungen beenden den Start.
- **Konfiguration allein über Umgebungsvariablen:** keine `.env`-Datei, keine Secrets und keine
  privaten Daten im Image. Der Port kommt aus `--port`, `DEPOT_WEB_PORT`, `PORT` oder `8505`.
- **Zustandslos und unprivilegiert:** UID 10001, auch mit schreibgeschütztem Root-Dateisystem lauffähig,
  ein flüchtiges `/tmp` für `HOST_IDENTITY_DIR` und genau ein Prozess (In-Memory-Sitzungen).
- **Nur-Lese-Zugriff auf Snapshots:** ausschließlich Lesezugriff auf den veröffentlichten Snapshot
  (`R2_*` oder lokales Verzeichnis); die App hat keinen Schreibschlüssel.
- **Plattformunabhängiger Liveness-Endpunkt und Prüfpfad:** `GET /health` liefert `ok` ohne
  Speicher- oder Sitzungszugriff; die externe Prüfung `python -m portfolio_dashboard.web.hosted_check`
  arbeitet rein über HTTPS gegen beliebige Anbieter.
- **Release- und Rückrollreihenfolge:** unveränderliche Image-Digests; Web-Image wird vor dem
  Rechenworker aktualisiert und nach dessen Rückkehr zum vorigen Snapshot-Schema zurückgerollt
  ([CONTAINER.md](../CONTAINER.md#aktualisieren-und-zurückrollen)).
- **Anbieterwahl bleibt offen:** Der Vergleich und die Empfehlung (Google Cloud Run in
  `europe-west1`) stehen in [HOSTING.md](../HOSTING.md); die Entscheidung und Buchung erfolgen
  erst durch den Besitzer.

## Alternativen

- **Plattformspezifischer Wrapper im Repository** (z. B. Cloudflare-Worker-Skript oder
  Terraform-Module für einen Anbieter): bindet das Repository frühzeitig an eine Plattform und
  erschwert den Wechsel.
- **Betrieb direkt auf dem Rechenworker über Tunnel:** koppelt die Erreichbarkeit an Heimnetz,
  Strom und Arbeitsspeicher des Rechenworkers (widerspricht ADR 0014).
- **Streamlit-Container für den öffentlichen Einstieg:** behält die höheren Ladezeiten und
  WebSocket-Anforderungen aus ADR 0015 bei.

## Konsequenzen

Ein späterer Anbieterwechsel beschränkt sich auf das Bereitstellen desselben Images, das Setzen
der Umgebungsvariablen, die Anpassung der Domain/Origin und die Prüfung mit `hosted_check`.
Die Speicherplanung berücksichtigt den Spitzenwert von 924,7 MiB aus #501 (mindestens 2 GiB RAM).
Solange ein Anbieter nicht gewählt und gebucht ist, werden weder Registries noch Deployments im
Repository hinterlegt.

## Referenzen

- [HOSTING.md](../HOSTING.md) — Anbietervergleich, Einstellungen, Schritt-für-Schritt-Einrichtung, Notfallplan
- [CONTAINER.md](../CONTAINER.md) — Build-Ziel `web`, Betriebsparameter, Digest-Rollback
- [HOSTED_CHECK.md](../HOSTED_CHECK.md) — anonyme Betriebsprüfung
- [Ladezeiten des Hosted-Readers](../reference/hosted-load-times.md) — Messwerte aus #501
