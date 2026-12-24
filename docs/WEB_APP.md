# Web-App

Die Web-App „Depot“ zeigt den Stand des [Pi-Backends](PI_BACKEND.md) auf Handy und Desktop
([ADR 0015](adr/0015-web-app.md)). Sie läuft neben der Streamlit-App, liest nur den Snapshot und
legt Aktualisierungsaufträge und DCF-Annahmen für das Backend ab. Ein Login gibt es nicht: Den
Zugang regelt allein das Tailnet.

## Lokal starten

Mit dem synthetischen Demo-Snapshot, ohne Netzwerk und Zugangsdaten:

```sh
uv run --locked python -m portfolio_dashboard.web --demo
```

Danach ist die App unter `http://127.0.0.1:8505` erreichbar. Mit einem eigenen Snapshot
(Verzeichnis mit `manifest.json`):

```sh
PORTFOLIO_SNAPSHOT_DIR='<Snapshot-Verzeichnis>' uv run --locked python -m portfolio_dashboard.web
```

## Variablen

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `PORTFOLIO_SNAPSHOT_DIR` | Ja, außer mit `--demo` | Verzeichnis des Snapshots. Auf dem Pi derselbe Pfad wie `DEPOT_SNAPSHOT_DIR`, der Spiegel des Backends. |
| `DEPOT_INPUTS_DIR` | Für **Aktualisieren** und das Speichern von Annahmen | Eingabeverzeichnis des Backends, in das die App Aufträge und DCF-Annahmen schreibt. |
| `DEPOT_WEB_HOST` | Auf dem Pi ja | Adresse, auf der die App lauscht, Vorgabe `127.0.0.1`. Auf dem Pi seine Tailnet-Adresse. |
| `DEPOT_WEB_PORT` | Nein | Port, Vorgabe 8505. |

## Betrieb auf dem Pi

Voraussetzungen: Das [Pi-Backend](PI_BACKEND.md#installation-und-timer) ist eingerichtet, Tailscale
läuft, und der Stand, den `depot-update.service` ausrollt (`origin/main`), enthält die Web-App.

### Einträge in der Env-Datei

Backend und Web-App teilen sich `~/.config/depot-backend.env` (Modus `0600`). Für die Web-App
braucht sie diese Zeilen, Pfade absolut:

```dotenv
DEPOT_SNAPSHOT_DIR=<Snapshot-Verzeichnis>
PORTFOLIO_SNAPSHOT_DIR=<dasselbe Snapshot-Verzeichnis>
DEPOT_INPUTS_DIR=<Eingabeverzeichnis>
DEPOT_WEB_HOST=<Tailnet-Adresse-des-Pi>
```

systemd setzt in dieser Datei keine Variablen ineinander ein, der Snapshot-Pfad steht deshalb
zweimal darin. Die Tailnet-Adresse zeigt `tailscale ip -4`. Nie `0.0.0.0` eintragen: Sonst liest
jedes Gerät im Heimnetz das Depot ohne Login. War `DEPOT_SNAPSHOT_DIR` bisher nicht gesetzt, füllt
erst der nächste `daily`- oder `publish`-Lauf das Verzeichnis.

### Installieren

```sh
~/.local/share/depot-backend/current/scripts/install_backend.sh --web
```

Das Skript installiert zusätzlich zu den Backend-Units `depot-web.service` und aktiviert den
Dienst. Ohne `--web` bleibt die Web-App außen vor. Der Dienst

- startet `python -m portfolio_dashboard.web` aus `~/.local/share/depot-backend/current`,
- lauscht auf `DEPOT_WEB_HOST`, Port 8505,
- startet nach einem Fehler alle 10 Sekunden neu (nach einem Boot, bis die Tailnet-Adresse da ist),
- legt Dateien nur für den Besitzer lesbar an (`UMask=0077`),
- darf höchstens 300 MiB Arbeitsspeicher belegen (`MemoryMax=300M`, siehe
  [Speichergrenze](#speichergrenze)).

Nach Änderungen an der Env-Datei:

```sh
systemctl --user restart depot-web.service
```

### Updates

Nach einem erfolgreichen Code-Update startet [`backend_update.sh`](PI_BACKEND.md#geprüftes-code-update)
den Dienst neu. Eine geöffnete App bemerkt den neuen Stand über `/api/version` und lädt sich
innerhalb einer Minute neu. Geänderte Unit-Dateien übernimmt das Update nicht; dafür
`install_backend.sh --web` erneut ausführen und den Dienst neu starten.

### Abschalten

`backend_update.sh` startet den installierten Web-Dienst auch dann, wenn er deaktiviert ist. Zum
Abschalten deshalb auch die Unit-Datei entfernen:

```sh
systemctl --user disable --now depot-web.service
rm ~/.config/systemd/user/depot-web.service
systemctl --user daemon-reload
```

### Speichergrenze

systemd setzt `MemoryMax` nur durch, wenn der Kernel Speicher je Dienst abrechnet. Raspberry Pi OS
schaltet das oft ab; dann bleibt die Grenze ohne Wirkung. Die Ausgabe von

```sh
cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service/cgroup.controllers
```

muss `memory` enthalten. Sonst `cgroup_enable=memory` an die Zeile in `/boot/firmware/cmdline.txt`
anhängen und den Pi neu starten.

Die Grenze ist knapp: Mit dem Demo-Snapshot belegt allein der Python-Prozess nach dem Aufruf der
Ansichten rund 210 MiB fest (rund 270 MiB samt geladenen Bibliotheken). Beendet der Kernel den
Dienst wegen Speichermangels (`oom-kill` im Protokoll), mit
`systemctl --user edit depot-web.service` einen höheren Wert setzen:

```ini
[Service]
MemoryMax=450M
```

## Tailnet-URL

```text
http://<Tailnet-Name-oder-Adresse-des-Pi>:8505
```

Die Adresse gilt auf jedem Gerät im Tailnet, auch auf dem Pi selbst; `127.0.0.1` antwortet dort
nicht, sobald `DEPOT_WEB_HOST` die Tailnet-Adresse ist. Keinen Proxy davorschalten (`tailscale
serve`, Reverse Proxy): Aktualisieren und Speichern lehnt die App dann mit 403 ab. Die App **nie
über Tailscale Funnel** veröffentlichen, sie hat keinen Login.

## Auf den Home-Bildschirm (iPhone)

1. Tailscale auf dem iPhone verbinden.
2. Die [Tailnet-URL](#tailnet-url) in Safari öffnen.
3. **Teilen** antippen, dann **Zum Home-Bildschirm**.
4. Den Namen „Depot“ übernehmen und **Hinzufügen** antippen; fragt iOS nach „Als Web-App öffnen“,
   eingeschaltet lassen.

„Depot“ startet dann ohne Browserleisten. Die App arbeitet nicht offline: Ohne Tailnet-Verbindung
lädt sie nicht.

## Protokolle

```sh
systemctl --user status depot-web.service
journalctl --user -u depot-web.service -n 100
journalctl --user -u depot-web.service -f
```

## Fehlersuche

| Anzeichen | Ursache und Abhilfe |
|---|---|
| Die Seite lädt nicht | Ist Tailscale auf dem Gerät verbunden und läuft der Dienst? Ohne `DEPOT_WEB_HOST` lauscht er nur auf `127.0.0.1`. |
| Protokoll: `Web-Konfiguration fehlt: PORTFOLIO_SNAPSHOT_DIR` | Variable in der Env-Datei eintragen, Dienst neu starten. |
| Protokoll: `could not bind on any address` | Kurz nach dem Boot normal, bis Tailscale steht. Bleibt es dabei, `DEPOT_WEB_HOST` mit `tailscale ip -4` vergleichen. |
| Protokoll: `address already in use` | Ein anderes Programm belegt den Port: `ss -ltnp 'sport = :8505'`. |
| Statuszeile meldet keinen oder einen alten Datenstand | `PORTFOLIO_SNAPSHOT_DIR` prüfen; dann die Backend-Läufe (`journalctl --user -u 'depot-*'`). |
| „Aktualisieren ist nicht eingerichtet: DEPOT_INPUTS_DIR fehlt.“ | Variable in der Env-Datei eintragen, Dienst neu starten. |
| Ein Auftrag bleibt auf „wartet“ | `PORTFOLIO_SNAPSHOT_DIR` und `DEPOT_SNAPSHOT_DIR` müssen gleich sein, `depot-poll.timer` muss laufen (`systemctl --user list-timers 'depot-*'`). |
| „Aufträge sind nur direkt aus dem Tailnet möglich.“ | Der Zugriff läuft über einen Proxy oder eine Adresse außerhalb des Tailnets; die [Tailnet-URL](#tailnet-url) direkt aufrufen. |
| Protokoll: `oom-kill` | Siehe [Speichergrenze](#speichergrenze). |
