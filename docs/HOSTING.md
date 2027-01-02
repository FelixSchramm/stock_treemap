# Hosting-Anleitung und Anbietervergleich

Diese Anleitung hilft dem Besitzer, einen Anbieter anhand aktueller, belegter Fakten zu wählen
und die Hosted-App Schritt für Schritt online zu bringen. Sie bestellt, konfiguriert und
veröffentlicht nichts. Anbieter, Konto, Domain und Budget bleiben Entscheidungen des Besitzers
(siehe [ADR 0020](adr/0020-plattformneutraler-container.md)).

Alle Beispiele verwenden ausschließlich Platzhalter (`<projekt>`, `<bucket>`, `<konto-id>`,
`<dienstname>`, `<region>`, `depot.example.invalid`). Die konkreten Werte stehen nur beim
Besitzer, nie im Repository.

## Was nur der Besitzer tun kann (und erwartete Kosten)

Ohne diese manuellen Schritte des Besitzers geht die Hosted-App nicht online:

1. **Anbieterkonto und Zahlungsmittel anlegen** (inklusive Budgetlimit/Kostenwarnung).
2. **Entscheidung zum R2-Speicherschlüssel treffen** (eigener zweiter Bucket für veröffentlichte
   Snapshots oder bewusste Akzeptanz des Gesamt-Buckets, siehe [Speicherschlüssel](#speicherschlüssel-und-seine-reichweite)).
3. **Eigenes Firebase-Projekt anlegen**, Anmeldemethoden (E-Mail/Passwort und Google) aktivieren
   und die eigene `User UID` als `HOST_OWNER_SUBJECT` auslesen.
4. **Domain und DNS-Einträge verwalten** (z. B. `depot.example.invalid`).
5. **Secrets beim Anbieter hinterlegen** (R2-Nur-Lese-Schlüssel, ggf. Dienstkonto/ADC,
   Konfiguration).
6. **Container-Image bereitstellen und Dienst starten** (Digest festhalten).
7. **Wiederkehrende Prüfung aktivieren** (systemd-User-Timer auf dem Rechenworker, siehe
   [HOSTED_CHECK.md](HOSTED_CHECK.md)).

**Erwartete monatliche Kosten (Einzelnutzung, Stand 02.01.2027):**

- **Reiner Betrieb des Web-Containers:** je nach Wahl voraussichtlich **~0 USD/Monat**
  (Google Cloud Run, Tier 1, `min-instances=0` innerhalb des Always-Free-Kontingents),
  **ab 5 USD/Monat** (Cloudflare Containers auf Workers Paid) oder **ca. 15,45 USD/Monat**
  (Fly.io `shared-cpu-2x`, 2 GiB in Frankfurt im Dauerbetrieb; mit Auto-Stop niedriger).
- **Wirkung der Prüfung alle 15 Minuten** (höchstens 2.976 Läufe im Monat, eigene Rechnung):
  Sie weckt einen ruhenden Dienst. Cloud Run bleibt selbst bei angenommenen 30 s Laufzeit je
  Lauf mit 1 vCPU und 2 GiB kostenlos (89.280 vCPU-s, 178.560 GiB-s). Cloudflare berechnet auch den
  Nachlauf: `standard-1` mit 10 Minuten Nachlauf kostet so rund **23 USD/Monat** statt 5.
- **Cloud Run ohne Kaltstart** (`min-instances=1`, 1 vCPU, 2 GiB, 30 Tage Leerlauf, Tier 1):
  rechnerisch rund **19,44 USD/Monat**.
- **Anmeldung (Firebase Authentication):** **0 USD/Monat** für E-Mail und Google
  ([Grenzen und Kosten](APP_AUTH_SETUP.md#grenzen-und-kosten)). Cloud Run braucht ein
  Rechnungskonto; liegt der Dienst im Firebase-Projekt, gilt dort
  [Blaze statt Spark](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans).
- **Zusatzkosten (nicht geprüft):** eigene Domain, möglicher externer Load Balancer (bei Cloud Run
  in `europe-west3`), Container-Registry-Speicher, Secret-Manager-Aufrufe sowie der bestehende
  R2-Bucket.

## Was geht online, was bleibt auf dem Rechenworker?

| Bereich | Ort | Begründung |
|---|---|---|
| Hosted-App (`Dockerfile`, Ziel `web`, `python -m portfolio_dashboard.web.hosted`) | Online-Anbieter | Nur lesende Ansichten über Snapshot-Daten, hinter Anmeldung und Besitzerprüfung. |
| `GET /health` | Online-Anbieter | Öffentlicher Liveness-Check (`ok`), liest keinen Snapshot und nennt keine Version. |
| Snapshot-Speicher (R2, nur lesend) | Objektspeicher | Die Hosted-App erhält nur Lesezugriff und schreibt nie nach R2. |
| Rechenworker (`daily`, `live`, `poll`), Hauptdatenbank, Journalquelle (Sheet oder SQLite) | Rechenworker | Enthält Zugangsdaten für Sheet, Yahoo, EDGAR und Telegram. |
| Private Web-App ohne Login, MCP-Dienst, Berichtsarchiv, Ad-hoc-Verarbeitung | Rechenworker | Bleibt ausschließlich privat (z. B. Tailnet). |
| Wiederkehrende Prüfung (`depot-hosted-check.timer`) und Telegram-Warnungen | Rechenworker | Prüft die öffentliche URL anonym alle 15 Minuten ([HOSTED_CHECK.md](HOSTED_CHECK.md)). |

**Was sieht ein Besucher ohne Konto?**

- `GET /`: die Anmeldeseite ohne Depotdaten, ohne „Konto erstellen“ (`owner_only=True`).
- `GET /health`: HTTP 200 mit dem festen Text `ok`.
- `GET /dashboard`: HTTP 303-Weiterleitung auf `/`.
- Alle privaten API-Routen (`/api/depot`, `/api/watchlist`, `/api/markets`, `/api/valuation`,
  `/api/companies`, …): HTTP 401 ohne gültige Sitzung.
- Alle Antworten tragen `Cache-Control: private, no-store` ohne `ETag` und `Last-Modified`.
- Vollständige Aufstellung: [Routentabelle (Hosted)](APP_AUTH.md#routentabelle-hosted).

Online sind Schreibaktionen für Aktualisieren, Speichern und Berichte abgeschaltet; nur
Abmelden, Sitzungstausch und die ungespeicherte DCF-Vorschau (`POST /api/dcf/preview`) sind
hinter dem TLS-Proxy erlaubt.

## Speicher- und Ladezeit-Basis (#501, #508)

Die Messung aus [Ladezeiten des Hosted-Readers](reference/hosted-load-times.md) (#501, gemessen
am 02.01.2027 auf einem Raspberry Pi 5 mit 8 GB RAM, Python 3.12.16, 50 ms GET-Verzögerung)
ergibt:

| Größe | Kaltstart `Start` | Höchster warmer Abruf | Speicherabrufe kalt | Spitzen-RSS |
|---|---:|---:|---:|---:|
| `small` (4 Unternehmen, 9 Buchungen) | 570,1 ms | 21,9 ms (`Depotrendite`) | 7 | 201,0–289,6 MiB |
| `large` (200 Unternehmen, 2.000 Buchungen) | 18.924,9 ms | 282,3 ms (`Innerer Wert`) | 203 | 850,4–924,7 MiB |

- **Speicherbedarf:** Bei 200 Unternehmen erreicht der Prozess **924,7 MiB** Spitzen-RSS, weil
  alle Analysedateien im Arbeitsspeicher liegen. **1 GiB RAM reicht dafür nicht sicher aus.**
  Die Planung rechnet deshalb mit **mindestens 2 GiB RAM**.
- **Kaltstart:** Solange alle 200 Analysedateien vor der ersten Antwort geladen werden (#721 offen),
  summieren sich 203 sequenzielle GETs bei 50 ms Verzögerung auf mindestens 10,15 s reine Wartezeit
  (gemessen 18,9 s für `Start`), zuzüglich des Container-Kaltstarts beim Anbieter.
- **Container-Daten (#508):** Das Ziel `web` läuft als UID 10001 mit schreibgeschütztem
  Root-Dateisystem und einem flüchtigen `/tmp`-tmpfs (siehe [CONTAINER.md](CONTAINER.md#hosted-web-app)).
  Die Image-Größe und der zusätzliche Container-RSS-Overhead wurden in #508 auf CI **nicht gemessen**
  (**nicht geprüft**).

## Anbietervergleich

Stand der Preis- und Limitangaben: **02.01.2027**. Anbieter ändern Tarife und Grenzen ohne
Ankündigung; vor einer Bestellung direkt auf den verlinkten offiziellen Seiten gegenprüfen.
Was sich nicht belastbar prüfen ließ, ist als **nicht geprüft** markiert.

| Kriterium | Google Cloud Run | Fly.io | Cloudflare Containers | Tunnel zum eigenen Server (Cloudflare Tunnel) |
|---|---|---|---|---|
| **Monatskosten (1 Nutzer)** | Always Free je Rechnungskonto: 2 Mio. Anfragen, 180.000 vCPU-s, 360.000 GiB-s (auf Basis Tier 1). Danach Tier 1 (`europe-west1`): 0,00002400 USD/vCPU-s, 0,00000250 USD/GiB-s, 0,40 USD/Mio. Anfragen; Tier 2 (`europe-west3`): 0,00003360 USD/vCPU-s, 0,00000350 USD/GiB-s. Mit `min-instances=0` voraussichtlich **~0 USD/Monat** für Compute/Anfragen. `min-instances=1`: Leerlauf 0,0000025 USD je vCPU-s und GiB-s (Tier 1). Zusatzdienste (Registry, Secret Manager, LB, Egress): **nicht geprüft**. | Frankfurt (`fra`, 30 Tage Dauerlauf): `shared-cpu-1x`/1 GiB ca. **7,73 USD/Monat** (zu knapp); `shared-cpu-2x`/2 GiB ca. **15,45 USD/Monat** (Basis USA: 13,39 USD). Mit `auto_stop_machines = "stop"`: sekundengenaue Abrechnung + 0,15 USD/GB/Monat Root-FS. Egress EU: 0,02 USD/GB. Geteilte IPv4 und Anycast-IPv6 inklusive. Konkrete Einzelnutzungsrechnung: **nicht geprüft**. | Erfordert **Workers Paid** ab **5 USD/Monat** (kein Free Tier). Inklusive: 25 GiB-h RAM, 200 GB-h Disk, 375 vCPU-min, 1 TB Egress EU/NA. Darüber: 0,0000025 USD/GiB-s RAM, 0,00000007 USD/GB-s Disk, 0,000020 USD/vCPU-s CPU, 0,025 USD/GB Egress (auch zu R2). Mehrkosten für Workers/Durable Objects: **nicht geprüft**. | Zero Trust Free Plan: 0 USD, Grenze 50 Nutzer. Strom/Internet des eigenen Servers fallen ohnehin an (genaue Kosten: **nicht geprüft**). |
| **Kaltstart** | Mit `min-instances=0` entsteht ein Container-Kaltstart (konkreter Wert für dieses Image: **nicht geprüft**), und der Besitzer muss sich neu anmelden. Mit `min-instances=1` entfällt beides in der Regel gegen laufende Kosten. | Mit `auto_stop_machines = "stop"` laut Doku ca. **≥ 2 s**; mit `suspend` wenige hundert ms (Uhr-/Snapshot-Hinweise beachten). Konkreter Wert für dieses Image: **nicht geprüft**. | Laut Doku typischerweise **1–3 s** aus dem Stopp-Zustand. Konkreter Wert für dieses Image: **nicht geprüft**. | Keiner (dauerhaft laufender Prozess). |
| **Speicher** | 128 MiB (Gen 1) bzw. 512 MiB (Gen 2) bis **32 GiB** konfigurierbar; **2 GiB** passend für #501. | Frei nach Preset skalierbar; **2 GiB** (`shared-cpu-2x`) passend für #501. | Vordefiniert: `basic` 1 GiB (zu knapp), `standard-1` **4 GiB** (1/2 vCPU, 8 GB Disk) bis `standard-4` (12 GiB). Eigene Größen sind konfigurierbar. | Begrenzt durch den eigenen Server (bei 8 GB RAM neben Rechenworker und DB eng; Dauerbetrieb **nicht geprüft**). |
| **Region in der EU** | u. a. `europe-west1` (Belgien, Tier 1), `europe-west3` (Frankfurt, Tier 2), `europe-west4` (Niederlande), `europe-north1` (Finnland). | u. a. `fra` (Frankfurt), `ams` (Amsterdam). | Regionale Constraints `WEUR`/`EEUR` bzw. Jurisdiktion `eu` (Durable Objects). | Eigener Serverstandort; EU-Bindung für das Cloudflare-Tunnel-Relay: **nicht geprüft**. |
| **TLS und eigene Domain** | Direkte Domain-Mappings (automatisches Zertifikat) in `europe-west1`, `europe-west4`, `europe-north1`, **nicht** in `europe-west3`. Sie sind eine Preview, und Google empfiehlt sie wegen der Latenz nicht für den Produktivbetrieb. Alternative: externer Load Balancer. Firebase Hosting scheidet aus: Es reicht nur das Cookie `__session` durch, die Anmeldung braucht ihr eigenes. | Eigene Domain kostenlos; erste 10 Single-Hostname-Zertifikate (Let's Encrypt) je Organisation kostenlos, danach 0,10 USD/Monat (Wildcard 1,00 USD/Monat). | Custom Domain über den vorgeschalteten Cloudflare Worker; automatisches Edge-Zertifikat. | Universal SSL über Cloudflare DNS; keine Portweiterleitung nötig. |
| **Wer beendet TLS?** | Google (Cloud-Run-Domain-Mapping bzw. externer Load Balancer). | Fly Proxy. | Cloudflare Edge (Worker). | Cloudflare Edge (Daten werden dort entschlüsselt und über den Tunnel weitergereicht). |
| **Wie kommen Secrets hinein?** | Secret Manager (Umgebungsvariable oder Datei); Firebase Admin SDK nutzt angehängtes Dienstkonto (ADC), kein JSON-Schlüssel nötig. | `fly secrets set` (verschlüsselte Umgebungsvariablen); für Firebase Admin SDK Dienstkontoschlüssel nötig. | Worker Secrets, beim `container.start()` über `env` übergeben; für Firebase Admin SDK Dienstkontoschlüssel nötig. | Lokale geschützte Datei (`0600`); für Firebase Admin SDK Dienstkontoschlüssel nötig. |
| **Aufwand** | Gering bis mittel: ein Google-Konto mit Firebase, kein Dienstkontoschlüssel, `Dockerfile`-Target läuft direkt. | Gering: `fly.toml` und `fly deploy`; separates Konto und Dienstkontoschlüssel für Firebase nötig. | Mittel bis hoch: zusätzlicher Worker-/Durable-Object-Wrapper nötig, separates Dienstkontoschlüssel-Handling. | Gering beim Aufbau, hoch beim Betriebsrisiko (hängt an Heimnetz, Strom und Rechenworker). |

**Offizielle Quellen (geprüft am 02.01.2027):**

- Google Cloud Run:
  [Preise](https://cloud.google.com/run/pricing),
  [Speicherlimits](https://cloud.google.com/run/docs/configuring/services/memory-limits),
  [Domain-Mappings](https://cloud.google.com/run/docs/mapping-custom-domains),
  [Min-Instanzen](https://cloud.google.com/run/docs/configuring/min-instances),
  [Container-Vertrag](https://cloud.google.com/run/docs/container-contract),
  [Öffentlicher Zugriff](https://cloud.google.com/run/docs/authenticating/public),
  [Cookies hinter Firebase Hosting](https://firebase.google.com/docs/hosting/manage-cache),
  [Secrets](https://cloud.google.com/run/docs/configuring/services/secrets).
- Fly.io:
  [Preise](https://fly.io/docs/about/pricing/),
  [Auto-Stop/Start](https://fly.io/docs/launch/autostop-autostart/),
  [Secrets](https://fly.io/docs/apps/secrets/),
  [Eigene Domains](https://fly.io/docs/networking/custom-domain/).
- Cloudflare Containers & Tunnel:
  [Containers-Preise](https://developers.cloudflare.com/containers/pricing/),
  [Instanztypen](https://developers.cloudflare.com/containers/platform/limits/),
  [Kaltstart](https://developers.cloudflare.com/containers/faq/),
  [Region](https://developers.cloudflare.com/containers/concepts/placement/),
  [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/),
  [Zero-Trust-Tarife](https://www.cloudflare.com/plans/zero-trust-services/).
- Cloudflare R2:
  [API-Tokens](https://developers.cloudflare.com/r2/api/tokens/),
  [Temporary Credentials](https://developers.cloudflare.com/r2/api/s3/temporary-credentials/).

## Empfehlung

**Empfehlung: Google Cloud Run** in `europe-west1` (Belgien, Tier 1) mit **2 GiB RAM**,
`--min-instances=0`, `--max-instances=1` (ein Prozess wegen In-Memory-Sitzungen),
`APP_AUTH_TLS_PROXY=1` und einem eigenen, minimal berechtigten Dienstkonto.

**Gründe:**

1. **Kein exportierter Dienstkontoschlüssel:** Weil Firebase Authentication im selben
   Google-Ökosystem liegt, reicht das angehängte Dienstkonto über Application Default Credentials.
   Damit entfällt das größte Sicherheitsrisiko der übrigen Varianten (abgeflossene
   Dienstkontoschlüssel können laut Firebase Token für beliebige Nutzer signieren).
2. **Passender Speicher und niedrige Kosten:** 2 GiB decken den #501-Höchstwert von 924,7 MiB
   mit Reserve ab, ohne auf 4 GiB zu springen. Bei Einzelnutzung und `min-instances=0` bleibt
   der Compute-Anteil voraussichtlich im Always-Free-Kontingent.
3. **Unverändertes Image:** Das bestehende `web`-Target aus `Dockerfile` startet ohne
   Plattform-Wrapper.
4. **Unabhängig vom Rechenworker:** Fällt der Rechenworker aus, bleibt der letzte veröffentlichte
   Stand online sichtbar (Ausfallverhalten siehe [ADR 0014](adr/0014-pi-backend-und-r2.md)).

**Preis dafür:** Im Leerlauf fährt Cloud Run die Instanz herunter. Danach ist eine neue Anmeldung
nötig, und die erste Datenansicht wartet auf Kaltstart und Snapshot (siehe oben). Die Prüfung kann
dann `SLOW_RESPONSE` melden. Wen das stört, der wählt `--min-instances=1`.
Eine eigene Domain ist nicht zwingend: Die `run.app`-Adresse des Dienstes hat bereits TLS und
umgeht die Preview der Domain-Mappings.

**Wann eine andere Wahl besser ist:**

- **Fly.io** (`fra`, `shared-cpu-2x`, 2 GiB): wenn das Dashboard ohne Kaltstart in Frankfurt
  laufen soll (ca. 15,45 USD/Monat im Dauerlauf) oder ausdrücklich nicht bei Google Cloud liegen soll.
- **Cloudflare Containers** (`standard-1`, 4 GiB, `eu`): wenn ohnehin ein Workers-Paid-Konto
  besteht, man alles bei einem Anbieter bündeln will und der kleine Worker-Wrapper akzeptabel ist.
- **Cloudflare Tunnel zum eigenen Server:** nur für vorübergehende Tests, wenn Abhängigkeit von
  Heimnetz, Strom und demselben Rechner akzeptiert wird.

## Einstellungen

Diese Tabelle nennt alle Umgebungsvariablen, die der Hosted-Einstieg
(`python -m portfolio_dashboard.web.hosted`) und die Identitätskonfiguration
(`identity/config.py`) lesen oder ausdrücklich verbieten. Die Bedeutung der Anmeldewerte ist im
[Identitätsvertrag](APP_AUTH.md) und in [APP_AUTH_SETUP.md](APP_AUTH_SETUP.md#einstellungen)
beschrieben.

| Einstellung | Pflicht | Quelle / Zweck |
|---|---|---|
| `APP_AUTH_MODE` | Ja | `hosted` für den Online-Betrieb; ohne diesen Wert startet der Prozess nicht. |
| `APP_AUTH_PRODUCT_KEY` | Ja | Eindeutiger Schlüssel je Produkt (ASCII-Kleinbuchstaben, Ziffern, Bindestriche, max. 63 Zeichen). |
| `APP_AUTH_PROVIDER_PROJECT` | Ja | ID des eigenen Firebase-Projekts (`<projekt>`). |
| `APP_AUTH_ORIGIN` | Ja | Exakte HTTPS-Origin ohne Schrägstrich und ohne `:443`, z. B. `https://depot.example.invalid`. |
| `APP_AUTH_DISPLAY_NAME` | Ja | Anzeigename in der Oberfläche. |
| `APP_AUTH_LOGO` | Ja | Dateiname unter `web/static/icons/`. |
| `APP_AUTH_THEME` | Ja | `light` oder `dark`. |
| `APP_AUTH_FIREBASE_API_KEY` | Nein | Web-API-Schlüssel (nur für Firebase-APIs beschränken); ohne ihn ist die Anmeldung aus. |
| `APP_AUTH_INTRO` | Nein | Deutscher Einführungstext der Startseite. |
| `APP_AUTH_SIGN_IN_LABEL` | Nein | Beschriftung der E-Mail-Anmeldung. |
| `APP_AUTH_EMPTY_AREA_TEXT` | Nein | Deutscher Text für einen leeren Bereich. |
| `APP_AUTH_TLS_PROXY` | Nein | `1` hinter dem Plattform-TLS-Proxy; sonst `0` oder leer. |
| `HOST_OWNER_SUBJECT` | Ja | Firebase-`User UID` des einzigen erlaubten Besitzers. |
| `HOST_IDENTITY_DIR` | Ja | Absolutes privates Verzeichnis für `identity.sqlite3`, im Container z. B. `/tmp/identity`. |
| `PORTFOLIO_SNAPSHOT_DIR` | Alternativ | Lokales Snapshot-Verzeichnis; entweder dies oder alle vier `R2_*`-Variablen, nie beides. |
| `R2_ENDPOINT` | Alternativ | `https://<konto-id>.r2.cloudflarestorage.com` (ohne Zugangsdaten, Query oder Fragment). |
| `R2_BUCKET` | Alternativ | Name des privaten Buckets (`<bucket>`). |
| `R2_ACCESS_KEY_ID` | Alternativ | Nur-lesende Zugriffs-ID für R2. |
| `R2_SECRET_ACCESS_KEY` | Alternativ | Nur-lesender geheimer Schlüssel für R2. |
| `DEPOT_WEB_HOST` | Nein | Bind-Adresse (Vorgabe `127.0.0.1`, im Container `0.0.0.0`). |
| `DEPOT_WEB_PORT` | Nein | Port vor `PORT` (Vorgabe sonst `8505`). |
| `PORT` | Nein | Von Container-Plattformen gesetzter Port (Fallback nach `DEPOT_WEB_PORT`, vor `8505`). |
| `FIREBASE_AUTH_EMULATOR_HOST` | Verboten | Darf im Hosted-Betrieb **nicht** gesetzt sein; sonst bricht der Start ab. |

*Hinweis zu Google-Zugangsdaten:* Auf Google Cloud Run reicht ein angehängtes Dienstkonto über
Application Default Credentials. Außerhalb von Google Cloud erwartet das Firebase Admin SDK
`GOOGLE_APPLICATION_CREDENTIALS` als Pfad zu einer privaten Schlüsseldatei (Modus `0600`).

### Einstellungen der Betriebsprüfung

Diese Variablen liest der Rechenworker beim Ausführen der Vorlage
`deploy/depot-hosted-check.service.template` (siehe [HOSTED_CHECK.md](HOSTED_CHECK.md)):

| Einstellung | Pflicht | Quelle / Zweck |
|---|---|---|
| `DEPOT_HOSTED_CHECK_URL` | Ja | Zu prüfende HTTPS-Origin (wie `APP_AUTH_ORIGIN`) in `~/.config/depot-hosted-check.env`. |
| `DEPOT_DB_PATH` | Bei Alarm | Pfad zur vorhandenen Worker-Datenbank für die Deduplizierung der Telegram-Meldungen. |
| `TELEGRAM_BOT_TOKEN` | Nein | Optionales Telegram-Token für Betriebswarnungen. |
| `TELEGRAM_CHAT_ID` | Nein | Optionale Telegram-Chat-ID für Betriebswarnungen. |

## Speicherschlüssel und seine Reichweite

Die Hosted-App liest ausschließlich den veröffentlichten Snapshot (`data/`) über
`SnapshotSource.from_r2`. Ein **langlebiges Dashboard-API-Token** von Cloudflare R2 mit der
Berechtigung **Object Read only** gilt jedoch immer für einen **ganzen Bucket** — eine
Einschränkung auf ein Präfix wie `data/` gibt es dort nicht
([R2 API-Tokens](https://developers.cloudflare.com/r2/api/tokens/), Stand 02.01.2027).

In dem bestehenden Bucket aus [ADR 0014](adr/0014-pi-backend-und-r2.md) liegen neben `data/`
aber auch `backup/`, `inputs/` und `reports/v1/`. Ein abgeflossener Nur-Lese-Schlüssel für
diesen Bucket könnte deshalb sämtliche Sicherungen, Eingaben und das Berichtsarchiv lesen.

Es gibt zwei bewusste Optionen:

| Option | Vorteil | Nachteil / Entscheidung |
|---|---|---|
| **A: Zweiter Bucket nur für veröffentlichte Snapshots** | Kleinste Berechtigung: Der Schlüssel der Hosted-App kann weder `backup/` noch `inputs/` oder `reports/v1/` lesen. | Noch nicht sofort nutzbar: Der Rechenworker kennt nur einen Bucket (`R2_BUCKET`) und braucht vorher eine Code-Anpassung. ADR 0014 hatte zwei Buckets verworfen, die Entscheidung wäre also zu ändern. |
| **B: Bestehenden Bucket akzeptieren** | Sofort nutzbar ohne Änderung an ADR 0014 oder am Publisher. | Größere Reichweite bei einem Schlüsselabfluss: alle Präfixe des Buckets sind lesbar (Schreiben/Löschen bleibt ausgeschlossen). |

*Hinweis zu Temporary Credentials:* R2 unterstützt kurzlebige, auf Präfixe beschränkte
Zugangsdaten ([Temporary Credentials](https://developers.cloudflare.com/r2/api/s3/temporary-credentials/)).
Der Hosted-Einstieg unterstützt aktuell kein `X-Amz-Security-Token` und müsste dafür erweitert
werden; er nutzt daher die beiden statischen `R2_*`-Schlüsselvariablen.

## Schritt-für-Schritt-Einrichtung

Bei jedem Schritt stehen **Ort**, **Aktion**, **Erwartetes Ergebnis** und der **Nachweis (#509)**
mit dem Prüfkommando aus [HOSTED_CHECK.md](HOSTED_CHECK.md):

```sh
uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"
```

### 1. Speicherschlüssel (R2)

- **Ort:** Cloudflare-Dashboard › R2 › Overview › Account Details › API Tokens › Manage.
- **Aktion:** Nach Entscheidung für Option A (eigener Bucket) oder B (bestehender Bucket) ein
  **Account API token** mit Berechtigung **Object Read only** erstellen und unter
  „Apply to specific buckets only“ auf genau `<bucket>` beschränken. `R2_ACCESS_KEY_ID`,
  `R2_SECRET_ACCESS_KEY` und den Endpunkt `https://<konto-id>.r2.cloudflarestorage.com` im
  Secret-Speicher des Anbieters ablegen (nie ins Repository).
- **Erwartetes Ergebnis:** Es existiert ein Nur-Lese-Token ausschließlich für `<bucket>`. Ein
  Schreibversuch mit diesem Token schlägt fehl.
- **Nachweis (#509):** Nach dem Start im Schritt 3 bestätigt
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
  über die Betriebsprüfung (`OK`, Exitcode 0), dass die App erreichbar und privat abgesichert ist;
  die Datenlesung selbst prüft der Besitzer zusätzlich per Anmeldung im Dashboard (wie in
  [CONTAINER.md](CONTAINER.md#hosted-web-app) beschrieben).

### 2. Anmeldeprojekt (Firebase)

- **Ort:** Firebase-Konsole (eigenes Projekt `<projekt>`).
- **Aktion:** Die Schritte in [Firebase-Projekt vorbereiten](APP_AUTH_SETUP.md#firebase-projekt-vorbereiten)
  ausführen: nur E-Mail/Passwort und Google aktivieren, Schutz vor E-Mail-Aufzählung aktiv lassen,
  `localhost` entfernen, deutsche Vorlagen prüfen, Web-API-Schlüssel auf
  `identitytoolkit.googleapis.com` und `securetoken.googleapis.com` beschränken, Besitzerkonto
  anlegen und dessen `User UID` für `HOST_OWNER_SUBJECT` notieren. Als autorisierte Domain
  zunächst die vorläufige HTTPS-Domain des Anbieters (später `depot.example.invalid`) eintragen.
- **Erwartetes Ergebnis:** Nur E-Mail/Passwort und Google sind aktiv; `HOST_OWNER_SUBJECT` ist
  bekannt; kein Emulator (`FIREBASE_AUTH_EMULATOR_HOST`) ist gesetzt.
- **Nachweis (#509):** Nach dem Start im Schritt 3 prüft
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
  das Anmeldeformular auf `/` (`id="auth-form"`) und liefert keinen Befund `SIGN_IN_INVALID`
  oder `PRIVATE_OPEN` (Exitcode 0).

### 3. Start (Container bereitstellen und starten)

- **Ort:** Build-Maschine / Registry und Konsole bzw. CLI des gewählten Anbieters
  (Empfehlung: Google Cloud Run, Region `europe-west1`).
- **Aktion:** Das Ziel `web` aus `Dockerfile` für `linux/amd64` bauen
  (`docker build --platform linux/amd64 --target web .`; ein auf einem ARM-Rechner ohne
  `--platform` gebautes Image startet auf Cloud Run nicht), in eine private Registry schieben und den
  unveränderlichen **Image-Digest** (`<registry>/<image>@sha256:<digest>`) notieren. Den Dienst
  mit **2 GiB RAM**, einer Instanz (`max-instances=1`), `min-instances=0` (bzw. `1` gegen
  Kaltstarts) und beschreibbarem `/tmp` starten, das übrige Dateisystem schreibgeschützt, wo die
  Plattform das anbietet (Cloud Run: beschreibbar, aber nur im Arbeitsspeicher). Alle
  Pflichtwerte aus [Einstellungen](#einstellungen), die Datenquelle, `APP_AUTH_FIREBASE_API_KEY`
  (ohne ihn ist die Anmeldung aus, was die Prüfung nicht meldet), `APP_AUTH_TLS_PROXY=1`,
  `HOST_IDENTITY_DIR=/tmp/identity` und `APP_AUTH_ORIGIN` (zunächst HTTPS-URL des Anbieters)
  setzen.
- **Zusätzlich bei Cloud Run:**
  - Ein eigenes Dienstkonto statt des voreingestellten anhängen. Es braucht im Firebase-Projekt
    [`roles/firebaseauth.admin`](https://firebase.google.com/docs/projects/iam/roles-predefined-product)
    (sonst scheitert jede Anmeldung) und für die hinterlegten Secrets
    `roles/secretmanager.secretAccessor`. Eine engere eigene Rolle ist **nicht geprüft**.
  - Unter „Authentication“ **Allow public access** wählen. Sonst weist Google jeden Besucher vor der
    Anmeldeseite ab. Den Zugang regelt die App selbst.
- **Erwartetes Ergebnis:** Der Prozess läuft als UID 10001, `GET /health` antwortet mit HTTP 200
  und `ok`, `/` zeigt das Anmeldeformular und `/api/depot` liefert HTTP 401.
- **Nachweis (#509):** Mit `DEPOT_HOSTED_CHECK_URL` auf die vorläufige HTTPS-URL des Dienstes
  ausführen:
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`.
  Erwartet: Ausgabe `OK Die Hosted-Prüfung war erfolgreich.` und Exitcode `0`. Meldet sie nach
  längerer Ruhe nur `SLOW_RESPONSE`, war das der Kaltstart; dann sofort wiederholen.

### 4. Prüfung (Besitzersitzung und regelmäßiger Timer)

- **Ort:** Eigener Browser und Rechenworker.
- **Aktion:** Im Browser als Besitzer anmelden und `/api/status`, Depot, Watchlist, Märkte und
  Analysen prüfen; anschließend ein zweites Konto testen (erwartet HTTP 403 ohne Zugriff) und
  wieder abmelden. Auf dem Rechenworker `~/.config/depot-hosted-check.env` mit
  `DEPOT_HOSTED_CHECK_URL` anlegen und die Vorlagen `deploy/depot-hosted-check.service.template`
  und `deploy/depot-hosted-check.timer.template` übernehmen und aktivieren (siehe
  [HOSTED_CHECK.md](HOSTED_CHECK.md#wiederkehrende-prüfung)).
- **Erwartetes Ergebnis:** Nur der Besitzer sieht Daten; der Timer läuft alle 15 Minuten und
  meldet Befunde einmal täglich per Telegram.
- **Nachweis (#509):**
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
  liefert `OK` (Exitcode `0`).

### 5. Domain (Eigene Domain und TLS)

- **Ort:** Konsole des Anbieters, DNS-Verwaltung der Domain `depot.example.invalid` und
  Firebase-Konsole.
- **Aktion:** Domain-Mapping beim Anbieter einrichten, die angezeigten DNS-Einträge setzen,
  warten bis das TLS-Zertifikat aktiv ist. Danach `APP_AUTH_ORIGIN` auf
  `https://depot.example.invalid` ändern, in Firebase die autorisierte Domain aktualisieren
  (alte Test-Domain entfernen) und den Dienst neu starten. Auf dem Rechenworker
  `DEPOT_HOSTED_CHECK_URL` in `~/.config/depot-hosted-check.env` auf die neue Adresse setzen; unter
  der alten meldet der Timer sonst `PRIVATE_STATUS`.
- **Erwartetes Ergebnis:** `https://depot.example.invalid` ist mit gültigem Zertifikat erreichbar;
  die alte Origin ist nicht mehr für die Anmeldung zugelassen.
- **Nachweis (#509):** Mit `DEPOT_HOSTED_CHECK_URL="https://depot.example.invalid"` ausführen:
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`.
  Erwartet: kein `TLS_INVALID`, kein `CACHE_POLICY`, Ausgabe `OK` und Exitcode `0`.

### 6. Rückweg (Rollback ohne Anbieter-Support)

- **Ort:** Rechenworker und Konsole bzw. CLI des Anbieters.
- **Aktion:** Ausschließlich über eigene Rechte (kein Support-Ticket erforderlich) die
  Reihenfolge aus [Aktualisieren und zurückrollen](CONTAINER.md#aktualisieren-und-zurückrollen)
  befolgen: zuerst den Rechenworker auf die vorige Version zurücksetzen und einen vollständigen
  Snapshot im vorigen Schema veröffentlichen (inkl. passendem Live-Stand); erst danach den
  Web-Dienst auf den vorher festgehaltenen Digest `<registry>/<image>@sha256:<alter-digest>`
  umstellen.
- **Erwartetes Ergebnis:** Der Dienst läuft mit dem alten Digest und liest den vorigen
  vollständigen Snapshot; nach dem Neustart ist eine neue Anmeldung nötig.
- **Nachweis (#509):**
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
  liefert nach dem Rollback `OK` (Exitcode `0`). Danach Datenstand und Depot als Besitzer prüfen.

### 7. Abschalten (Vollständiger Rückbau ohne Anbieter-Support)

- **Ort:** Konsole bzw. CLI des Anbieters, DNS-Verwaltung, Cloudflare-Dashboard, Firebase-Konsole
  und Rechenworker.
- **Aktion:** Ausschließlich in Selbstbedienung (kein Support-Ticket erforderlich):
  1. Hosted-Dienst stoppen bzw. löschen (und auf dem Rechenworker `depot-hosted-check.timer`
     deaktivieren, um Fehlalarme zu vermeiden).
  2. DNS-Eintrag für `depot.example.invalid` entfernen.
  3. **Nie** unter derselben Domain auf `python -m portfolio_dashboard.web` ohne Login umstellen
     (siehe [Abschalten und Rückbau](APP_AUTH_SETUP.md#abschalten-und-rückbau)).
  4. R2-API-Token widerrufen, nicht mehr benötigte autorisierte Domains in Firebase entfernen
     (optional Anmeldemethoden deaktivieren) und etwaige Dienstkontoschlüssel löschen.
- **Erwartetes Ergebnis:** Die Adresse ist nicht mehr erreichbar, der Schlüssel ist ungültig und
  der private Dienst auf dem Rechenworker bleibt unverändert.
- **Nachweis (#509):** Sobald der DNS-Eintrag entfernt und seine Gültigkeitsdauer (TTL) abgelaufen
  ist, ergibt
  `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
  Exitcode `1` mit dem Befund `UNREACHABLE`. Vorher oder unter der Adresse des Anbieters kann noch
  die Plattform antworten. Eine Fehlerseite mit 404 ergibt ebenfalls Exitcode `1`, aber mit
  `HEALTH_INVALID` und `SIGN_IN_INVALID`. `OK` oder `PRIVATE_OPEN` darf nie erscheinen.

## Notfallplan: Schlüssel abgeflossen oder Konto verloren

### Fall 1: R2-Schlüssel abgeflossen

1. **Sofort im Cloudflare-Dashboard** unter R2 › API Tokens das betroffene Token **widerrufen**.
2. **Prüfen, welche Reichweite der Schlüssel hatte:** Bei Option B (`Object Read only` auf dem
   Gesamt-Bucket) davon ausgehen, dass `data/`, `backup/`, `inputs/` und `reports/v1/` gelesen
   werden konnten. Schreibzugriffe waren mit einem `Object Read only`-Token nicht möglich.
3. **Neues Token anlegen** (bei Bedarf Wechsel auf Option A mit eigenem Snapshot-Bucket), im
   Anbieter-Secret aktualisieren und den Dienst neu starten.
4. **Betriebsprüfung ausführen:** `uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"`
   und Besitzeranmeldung samt Datenstand prüfen.

### Fall 2: Dienstkontoschlüssel oder Firebase-API-Schlüssel kompromittiert

- **Dienstkontoschlüssel (falls außerhalb von Cloud Run genutzt):** Sofort in Google Cloud IAM
  deaktivieren und löschen, alle Firebase-Sitzungen widerrufen (`auth.revoke_refresh_tokens(uid)`
  oder Passwortwechsel, siehe [Abmelden und Widerruf](APP_AUTH_SETUP.md#abmelden-und-widerruf)),
  neues Dienstkonto/Schlüssel ausstellen und den Hosted-Dienst neu starten.
- **Web-API-Schlüssel:** Er ist öffentlich und kein Geheimnis. Beschränkung auf
  `identitytoolkit.googleapis.com` und `securetoken.googleapis.com` prüfen; bei Bedarf rotieren.
  Nicht auf HTTP-Referrer beschränken: Die Anmeldeseite sendet keinen (`no-referrer`).

### Fall 3: Konto beim Hosting- oder DNS-Anbieter verloren

1. **Annahme:** Die Hosted-App kann vom verlorenen Konto aus nicht mehr abgeschaltet werden,
   und ein Angreifer könnte Secrets im Dienst einsehen.
2. **Zugriff von außen kappen:**
   - Im **Cloudflare-Dashboard** das R2-Token sofort widerrufen (stoppt den Snapshot-Zugriff).
   - In der **Firebase-Konsole** (sofern getrennt erreichbar) die autorisierte Domain entfernen
     und Anmeldemethoden abschalten bzw. das Besitzerkonto sperren (`auth.revoke_refresh_tokens`).
   - Falls das Google-Konto selbst betroffen ist: Google-Kontowiederherstellung starten und
     sofort ein separates Konto für die Abschaltung der Domain nutzen.
   - Falls das Cloudflare-Konto betroffen ist: Das R2-Token lässt sich nicht widerrufen. Den
     Hosted-Dienst stoppen, die Veröffentlichung auf dem Rechenworker anhalten, das Konto
     wiederherstellen und den ganzen Bucket als gelesen betrachten.
3. **Datenverlust vermeiden:** Die Quelldaten und die SQLite-Hauptdatenbank liegen auf dem
   Rechenworker und bleiben vom Verlust des Hosting-Kontos unberührt.
4. **Neustart auf neuem Konto:** Erst nach neuem R2-Token, neuem Dienst und aktualisiertem
   DNS-Eintrag wieder mit [Schritt 3](#3-start-container-bereitstellen-und-starten) beginnen.
