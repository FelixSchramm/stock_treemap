# Container und Betriebsparameter

Bereitet den einzelnen Python-Container aus [ADR 0009](adr/0009-betrieb-und-qualitaet.md) vor. Dieses Dokument bestellt, veröffentlicht und konfiguriert keinen Hosting-Dienst; Anbieter, Konto, URL und Budget sind Besitzerentscheidungen (#34).

## Bauen und lokal starten (Demo)

```bash
docker build -t portfolio-dashboard:local .
docker run --rm -p 127.0.0.1:8501:8501 portfolio-dashboard:local
```

Das Image installiert mit `uv sync --locked --no-dev --no-editable` exakt die Versionen aus `uv.lock` (uv 0.12.23 wie in der CI, Python 3.12). Es enthält nur `app.py`, `.streamlit/config.toml` und das installierte Paket `portfolio_dashboard`, läuft als Nicht-Root-Benutzer und startet standardmäßig mit `PORTFOLIO_MODE=demo` ohne Secrets und ohne Volumes.

## Parameter

| Parameter | Wert / Bedeutung |
| --- | --- |
| Port | `8501` (`STREAMLIT_SERVER_PORT`) |
| Host | `0.0.0.0` im Container (`STREAMLIT_SERVER_ADDRESS`); Veröffentlichung nur über den Reverse-Proxy des Hosts |
| Startbefehl | `streamlit run app.py` |
| Healthcheck | `GET /_stcore/health` auf `127.0.0.1:8501`; Streamlits eigener Liveness-Endpunkt, antwortet `ok` ohne Depotdaten und ohne Login |
| Modus | `PORTFOLIO_MODE=demo` (Standard) oder `production` |
| Startmeldung | `STREAMLIT_LOGGER_HIDE_WELCOME_MESSAGE=true`: Streamlit ermittelt sonst im Headless-Modus beim Start die externe IP über `checkip.amazonaws.com` und schreibt sie als "External URL" ins Log |
| Weitere Einstellungen | Variablen aus [`.env.example`](../.env.example); der Container liest keine `.env`-Datei |

## Reverse-Proxy und WebSockets

- HTTPS-Terminierung durch den Host; der OIDC-Callback `/oauth2callback` muss über dieselbe HTTPS-URL erreichbar sein.
- Streamlit benötigt WebSocket-Weiterleitung (`Upgrade`/`Connection`-Header) für `/_stcore/stream` und lange Leerlauf-Timeouts.
- Der Proxy muss den originalen `Host`-Header durchreichen (nicht auf die Upstream-Adresse umschreiben, nginx: `proxy_set_header Host $host;`); sonst lehnt Streamlit die WebSocket-Verbindung ab. Alternativ `STREAMLIT_BROWSER_SERVER_ADDRESS` auf den öffentlichen Hostnamen setzen.
- XSRF-Schutz bleibt aktiv; ihn zur Fehlerbehebung abzuschalten oder den Login zu umgehen ist nicht zulässig (ADR 0009).
- Ausgehend sind HTTPS-Aufrufe zu Google (OIDC) und Cloudflare R2 erforderlich.

## Secret-Injektion (Produktion)

Es gibt keine Secrets im Image und keine im Build-Kontext. Der Host injiziert zur Laufzeit:

- `PORTFOLIO_*`-Variablen als Umgebungsvariablen über seine Secret-Verwaltung (nicht in Kommandozeilen oder Logs).
- Die Streamlit-Abschnitte `[auth]`, `[r2]` und optional `[[fundamental]]` als schreibgeschützte Datei `/app/.streamlit/secrets.toml` (Vorlage: [`secrets.example.toml`](../.streamlit/secrets.example.toml)). Sheet-ID und Servicekonto liegen ausschließlich im [Pi-Backend](PI_BACKEND.md), nicht in der App.

Das Image enthält keine private Datenbank und erzeugt kein persistentes Volume. Für die
optionale private Ablage (Szenarien) muss der Besitzer zur Laufzeit einen eigenen persistenten
Ordner außerhalb `/app` mit `PORTFOLIO_PRIVATE_DATA_DIR` konfigurieren und UID 10001
Zugriff mit restriktiven Rechten geben; siehe [Watchlist-Zuordnung und private Ablage](PRIVATE_WATCHLIST.md).
Demo ignoriert den privaten Pfad und verwendet nur temporäre synthetische Daten.
Der Kurscache ist rekonstruierbar. Rollback: vorheriges funktionierendes Image-Tag
behalten; bei späteren Datenbankmigrationen zusätzlich Schema-Kompatibilität prüfen.

## Build-Kontext

`.dockerignore` schließt Git-Historie, `.env*`, Schlüssel-/Credential-Dateien, `secrets`, `data`, `exports`, Caches, Logs, `docs/private`, `tickers.txt`, `heatmap.html` und `secrets.toml` (jeweils in jedem Verzeichnis, auch unter `src/`) sowie Tests aus. Zusätzlich kopiert das Dockerfile nur eine ausdrückliche Dateiliste, nie `COPY . .`.

## Prüfung des Images

```bash
docker build -t portfolio-dashboard:check .
docker run -d --name pd-check -p 127.0.0.1:8501:8501 portfolio-dashboard:check
docker inspect --format '{{.State.Health.Status}}' pd-check   # healthy
docker run --rm --entrypoint sh portfolio-dashboard:check -c 'find /app -not -path "/app/.venv/*"'
docker rm -f pd-check && docker rmi portfolio-dashboard:check
```

Nur Basis-Image und Paketinstallation benötigen Netzwerk. Der Demo-Lauf ruft weder Sheets noch Kursanbieter auf. Healthcheck und Image-Inhalt am Zielhost bleiben Teil von #34.

## Hosted-Web-App

Das Ziel `web` desselben Dockerfiles enthält das Extra `firebase-auth`. Es startet
`python -m portfolio_dashboard.web.hosted` als UID 10001 und bindet im Container an
`0.0.0.0`. Der Port kommt aus `DEPOT_WEB_PORT` oder `PORT` der Plattform, sonst
gilt `8505`. GitHub CI baut beide Ziele und startet `web` mit synthetischen
Einstellungen. Die Images bleiben auf dem Runner.

- Die Plattform übergibt die [Hosted-Einstellungen](APP_AUTH_SETUP.md#einstellungen)
  zur Laufzeit. Dazu gehören die Nur-Lese-Zugangsdaten für R2 und die Firebase-Identität
  der Laufzeitumgebung. Zwischen TLS-Proxy und Container genügt HTTP mit
  `APP_AUTH_TLS_PROXY=1` gemäß [Proxy-Regeln](APP_AUTH_SETUP.md#hosted-starten).
- Das Root-Dateisystem kann schreibgeschützt sein. Richte ein flüchtiges,
  für UID 10001 beschreibbares `/tmp` ein (zum Beispiel als tmpfs) und setze
  `HOST_IDENTITY_DIR=/tmp/identity`. Der Dienst benötigt kein persistentes Volume.
  Nach einem Neustart meldet sich der Besitzer erneut an.
- Der öffentliche Prozesscheck ist `GET /health`. Er liefert HTTP 200 mit `ok`
  auch bei ausgefallenem Snapshot-Speicher. Prüfe den Datenzugriff separat mit
  einer Besitzersitzung.

### Aktualisieren und zurückrollen

Halte vor einer Änderung den aktuell laufenden Web-Image-Digest, die Version des
Rechenworkers und einen vollständigen, lesbaren Snapshot dieses Stands fest. Bei
einem Image aus einer Registry lautet die unveränderliche Referenz
`<registry>/<image>@sha256:<digest>`. Bewahre das vorige Image und den Snapshot
mitsamt Manifest und referenzierten Objekten bis zum Ende der Prüfung auf.

1. **Aktualisieren.** Starte zuerst die Web-App mit dem neuen Digest. Ihr Reader
   unterstützt das aktuelle und das unmittelbar vorherige Snapshot-Schema.
   Führe die [anonyme Hosted-Prüfung](HOSTED_CHECK.md) aus und prüfe als Besitzer
   den bisherigen Datenstand. Aktualisiere erst dann den Rechenworker. Warte
   auf eine vollständige Veröffentlichung und prüfe Schema und Zeitstempel
   über `/api/status` sowie die Anzeige im Depot.
2. **Zurückrollen.** Rolle zuerst den Rechenworker zurück und beende
   Veröffentlichungen der neuen Version. Veröffentliche einen vollständigen
   Tagesstand im vorigen Schema durch den zurückgesetzten Worker oder stelle
   das passende Manifest mit allen referenzierten Objekten wieder her. Ein
   veröffentlichter Live-Stand muss ebenfalls aus der alten Version stammen
   und zum Tagesstand passen. Prüfe den vorigen Datenstand mit der noch laufenden
   Web-App. Starte erst danach das Web-Image mit dem vorigen Digest und prüfe
   `/health`, Anmeldung und Depot erneut.
