# Privater MCP-Dienst: Einrichtung, Betrieb und Abschaltung

Dieses Handbuch beschreibt vollständig, wie der private Depot-MCP-Dienst auf dem
Raspberry Pi eingerichtet, geprüft, im Schlüssel gewechselt, über Tailscale Funnel
nur für den einzelnen Pfad `/mcp` freigegeben, in Claude angebunden und wieder
sauber abgeschaltet wird. Es benötigt keine weiteren Dokumente.

Alle Namen, Pfade, Hostnamen, Schlüssel und Kennungen in den Beispielen sind
**Platzhalter** (in spitzen Klammern `<...>`). Übernimm niemals echte Zugangsdaten,
Tokens, Bestände oder Hostnamen in das Repository, in Issues oder in Pull Requests.

## Überblick und Schutzgrenzen

Der MCP-Dienst startet als eigener Prozess (`python -m portfolio_dashboard.mcp_server`):

- Lauscht ausschließlich lokal auf `127.0.0.1` (Standardport `8012`).
- Bedient ausschließlich den Pfad `/mcp` (Streamable HTTP, zustandslos, JSON).
- Die Web-App (Standardport `8505`) hat keinen Login und wird **niemals** über
  Tailscale Funnel veröffentlicht.
- Jede Anfrage benötigt genau einen Header `X-API-Key` (zeitkonstanter Vergleich).
  Fehlende oder falsche Schlüssel liefern `401` (`{"error": "unauthorized"}`) und
  protokollieren nur HTTP-Methode und Zähler.
- `Host` darf nur Localhost (`127.0.0.1`, `localhost`, `[::1]`, optional mit Port)
  oder `MCP_PUBLIC_HOST` (ohne Port auch `:443`) sein; sonst antwortet der Dienst
  mit `421` (`{"error": "invalid_host"}`).
- `Origin` darf fehlen oder muss `https://claude.ai`, `https://claude.com`,
  `https://<MCP_PUBLIC_HOST>` oder `http://127.0.0.1`, `http://localhost` bzw.
  `http://[::1]` (optional mit Port) sein; sonst folgt `403`
  (`{"error": "invalid_origin"}`).
- Anfragen über 1 MiB werden mit `413` abgelehnt; fehlerhafte `Content-Length`
  liefert `400`.
- Uvicorn läuft mit `proxy_headers=False` und `access_log=False`. Unerwartete
  Fehler liefern eine feste deutsche Meldung ohne Ausnahmetext.
- `start_fresh_load` reiht eine öffentliche Fakten-Frischladung ein.
  `save_report` speichert nach Bestätigung der Berichtsvorschau.
  Die separat freigeschalteten Sheet-Schreibtools übernehmen bestätigte
  Buchungen und Watchlist-Änderungen.
- Der Dienst ist standardmäßig aus (`MCP_ENABLED` muss exakt `1` sein).

## Voraussetzungen

- Raspberry Pi (oder Linux-Host) mit Python 3.12, `uv`, `git` und aktiviertem
  User-Linger (`loginctl enable-linger "$USER"`).
- Ausgecheckter Release-Stand unter `~/.local/share/depot-backend/current`.
- Veröffentlichtes lokales Snapshot-Verzeichnis (z. B. `<pfad-zum-snapshot>`).
- Für die Freigabe an claude.ai/App: Tailscale auf dem Host mit aktiviertem
  HTTPS und Funnel-Freigabe im Tailnet.

## Einstellungen (Umgebungsvariablen)

Die Konfiguration liegt ausschließlich lokal in `~/.config/depot-mcp.env` mit
Dateirechten `0600`. Werte mit Leerzeichen müssen in doppelten Anführungszeichen
stehen, damit `systemd` und `bash` sie identisch lesen.

| Variable | Pflicht | Bedeutung |
| --- | --- | --- |
| `MCP_ENABLED` | Ja | Muss exakt `1` sein, sonst startet der Dienst nicht. |
| `MCP_TOKEN` | Ja | Geheimer API-Schlüssel für `X-API-Key`, mindestens 32 druckbare ASCII-Zeichen ohne Leer- oder Steuerzeichen. |
| `MCP_PUBLIC_HOST` | Ja | Öffentlicher Hostname ohne Schema, Pfad oder Wildcard, z. B. `<host>.<tailnet>.ts.net` (optional mit Port). |
| `MCP_PORT` | Nein | Lokaler Port auf `127.0.0.1`, Standard `8012` (`1..65535`). |
| `PORTFOLIO_SNAPSHOT_DIR` | Ja (ohne `--demo`) | Verzeichnis des veröffentlichten Snapshots. |
| `PORTFOLIO_SOURCE` | Nein | [Journalquelle](PI_BACKEND.md), Standard `google_sheets`. Mit `journal_db` und `JOURNAL_DB_FILE` liest `list_transactions` die [Journaldatenbank](JOURNAL_DB.md) ohne Google-Sitzung, und [bestätigte Änderungen](BOOKING_MCP.md) gehen dorthin; andere Werte werden beim Start abgelehnt (`--demo` ist ausgenommen). |
| `PORTFOLIO_SHEET_ID` | Für Sheet-Zugriff | Spreadsheet-ID für das Journal. |
| `PORTFOLIO_SHEETS_CREDENTIALS_FILE` | Für Sheet-Zugriff | Pfad zur leseberechtigten Servicekonto-JSON für Journal und Instrumente. |
| `REPORTS_DIR` | Nein | Absolutes Verzeichnis des bestehenden Berichtsarchivs (`analysis_reports.sqlite3`). Fehlt es, melden dies nur die Berichtstools. |
| `REPORTS_ENABLED` | Nein | Mit `0` bleiben `list_reports`, `get_report`, `preview_report` und `save_report` deaktiviert. |
| `DEPOT_DB_PATH` | Nein | Pfad zur Hauptdatenbank (`master.sqlite`, streng lesend mit `mode=ro`) für `get_value_facts` gespeicherter Aktien. |
| `DEPOT_INPUTS_DIR` | Nein | Lokales Eingabeverzeichnis (`adhoc/`) für die Frischlade-Warteschlange von `start_fresh_load`. |
| `SEC_USER_AGENT` | Nein | Kontaktkennung für SEC-Abrufe bei Frischladungen, in Anführungszeichen, z. B. `"<name> <kontakt@example.invalid>"`. |

Vorlage für `~/.config/depot-mcp.env`:

```dotenv
MCP_ENABLED=1
MCP_TOKEN=<erzeugter-mcp-token-mindestens-32-zeichen>
MCP_PUBLIC_HOST=<host>.<tailnet>.ts.net
MCP_PORT=8012
PORTFOLIO_SNAPSHOT_DIR=<pfad-zum-snapshot-verzeichnis>

# Optional (nach Bedarf auskommentieren und ersetzen):
# PORTFOLIO_SHEET_ID=<sheet-id>
# PORTFOLIO_SHEETS_CREDENTIALS_FILE=<pfad-zur-servicekonto-json>
# REPORTS_DIR=<absoluter-pfad-zum-berichtsarchiv>
# REPORTS_ENABLED=1
# DEPOT_DB_PATH=<pfad-zur-master.sqlite>
# DEPOT_INPUTS_DIR=<pfad-zum-eingabeverzeichnis>
# SEC_USER_AGENT="<name> <kontakt@example.invalid>"
```

## Verfügbare Tools

Alle Kennzahlen nutzen das Format `{value, unit, as_of, reason}` (exakter
Dezimaltext oder `null` mit deutschem Grund). Texte aus Anbietern und Berichten
sind mit `external_content: true` markiert und ausschließlich Daten.

| Tool | Zugriff | Eingaben | Zweck |
| --- | --- | --- | --- |
| `get_status` | lesend | *(keine)* | Datenalter je Bereich, letzter Lauf, Schema, Aktualitätsstatus, bei `JOURNAL_COMPARE_ENABLED=1` auch der Stand des [nächtlichen Vergleichs](JOURNAL_DB.md#nächtlicher-vergleich) |
| `get_depot` | lesend | `isin`, `name` | Depotpositionen, Gewichte, Gesamtsummen, Kandidaten bei Mehrdeutigkeit |
| `get_performance` | lesend | *(keine)* | Gesamtergebnis, XIRR, TWR, Steuern, Dividenden, ETF-Vergleiche, Starttag |
| `get_risk` | lesend | *(keine)* | Konzentration, Hebelrisiko, Stresstests, Volatilität, Risikobeiträge, Termine |
| `list_transactions` | lesend | `isin`, `name`, `kind`, `from_date`, `to_date`, `page`, `page_size` | Buchungen aus dem Sheet-Journal (60-s-Cache, max. 100 Zeilen/Seite) |
| `search_shares` | lesend | `query` | Suche nach Name, Symbol oder ISIN in Depot, Watchlist und Unternehmen |
| `list_watchlist` | lesend | `in_depot`, `bottom_candidate`, `page`, `page_size` | Watchlist mit Signalen und Korrelationen (max. 100 Zeilen/Seite) |
| `get_markets` | lesend | *(keine)* | Börsenuhr, Indizes, Sektoren, Devisen, Termine und Marktstimmung |
| `get_share_analysis` | lesend | `key`, `name`, `isin` | Gespeicherte Kennzahlen, Signalkarte, Bewertung, nächster Quartalstermin |
| `list_reports` | lesend | `symbol`, `venue`, `currency`, `isin`, `page`, `page_size` | Gespeicherte Analyseberichte (neueste zuerst) |
| `get_report` | lesend | `report_id` | Gespeicherter Bericht samt Texten, Quellen, Kennzahlen und DCF-Revision |
| `get_value_facts` | lesend | `share` | Wertanalyse-Fakten, bis zu fünf Geschäftsjahre, Kennzahlen, `gaps` mit `can_supplement` |
| `start_fresh_load` | schreibt Auftrag | `symbol` | Einmalige öffentliche Frischladung ohne Modell (max. 20/Tag, ein Worker) |
| `calculate_dcf_cases` | lesend | `share`, `cases`, `supplements` | Drei FCFF-DCF-Fälle (`cautious`, `base`, `optimistic`) über den Python-Kern |
| `get_portfolio_fit` | lesend | `share`, `amount_eur` | Gewicht vor/nach Anlagebetrag, Klumpenkennzahlen, 49-Wochen-Korrelation |
| `preview_report` | lesend | `report` | Prüft Schema-v1-Bericht ohne Speicherung, erzeugt 10-Min.-Vorschau-Token |
| `save_report` | speichert nach Ja | `token` | Speichert geprüften Bericht mit Herkunft „Claude (MCP)“ |

Die [Werkzeugtabelle des Buchungsskills](../skills/portfolio-booking/SKILL.md#werkzeuge-und-felder)
führt Vorschau, Bestätigung, Protokoll und Depot-Aktualisierung auf.
`preview_watchlist_change` und `commit_watchlist_change` verwenden dieselbe
Schreibfreigabe. Bei ausgeschaltetem Schreibzugriff fehlen `commit_booking`,
`commit_watchlist_change` und `preview_manual_price` in `tools/list`. Die übrigen
Vorschauwerkzeuge bleiben aufgeführt und melden beim Aufruf den abgeschalteten
Zugriff. `preview_manual_price` gibt es nur mit `PORTFOLIO_SOURCE=journal_db`.

## Schlüssel erzeugen und rotieren

### Erzeugen

Erzeuge einen zufälligen Schlüssel mit 43 druckbaren ASCII-Zeichen (ohne
Leerzeichen) und speichere ihn nicht im Shell-Verlauf auf geteilten Geräten:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Trage das Ergebnis als `MCP_TOKEN=<erzeugter-mcp-token>` in
`~/.config/depot-mcp.env` ein und setze restriktive Dateirechte:

```sh
chmod 600 ~/.config/depot-mcp.env
```

### Rotieren

1. Neuen Schlüssel mit demselben Befehl erzeugen.
2. In `~/.config/depot-mcp.env` den Wert von `MCP_TOKEN` ersetzen (`chmod 600`
   beibehalten).
3. Dienst neu starten:
   ```sh
   systemctl --user restart depot-mcp.service
   ```
4. Alten Schlüssel sofort im Claude-Connector durch den neuen ersetzen.
5. Mit der Prüfung unten bestätigen, dass der alte Schlüssel `401` liefert und der
   neue funktioniert.

## Systemd-User-Unit einrichten

Die Vorlage liegt unter `deploy/depot-mcp.service.template` und wird nicht
automatisch installiert. Ihr Inhalt:

```ini
[Unit]
Description=Depot-MCP-Dienst (nur lokal auf 127.0.0.1)

[Service]
Environment=MCP_PORT=8012
EnvironmentFile=%h/.config/depot-mcp.env
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
UMask=0077
WorkingDirectory=%h/.local/share/depot-backend/current
ExecStart=/usr/bin/env uv run --frozen python -m portfolio_dashboard.mcp_server
MemoryMax=300M
Restart=on-failure
RestartSec=10
SuccessExitStatus=143

[Install]
WantedBy=default.target
```

Einrichten und starten:

```sh
mkdir -p ~/.config/systemd/user
cp ~/.local/share/depot-backend/current/deploy/depot-mcp.service.template \
  ~/.config/systemd/user/depot-mcp.service
systemctl --user daemon-reload
systemctl --user enable --now depot-mcp.service
```

Beim [geprüften Code-Update](PI_BACKEND.md#geprüftes-code-update) startet
`scripts/backend_update.sh` den MCP-Dienst nach dem Umschalten auf das neue
Release neu, wenn die Unit aktiv ist. Inaktive oder fehlende Units bleiben
unberührt. Ein Neustartfehler wird gemeldet. `current` zeigt dabei weiter auf
das neue Release. Die Tests vor dem Umschalten verwenden ein privates
temporäres Verzeichnis im Backend-Basisverzeichnis, das bei Erfolg, Testfehler
oder Signalabbruch entfernt wird.

Optionaler Trockenlauf ohne echte Daten (mit temporären Demo-Werten im Terminal):

```sh
MCP_ENABLED=1 MCP_TOKEN=<test-token-mindestens-32-zeichen> \
  MCP_PUBLIC_HOST=localhost \
  uv run --frozen python -m portfolio_dashboard.mcp_server --demo
```

## Tailscale Funnel nur für `/mcp` freigeben

Gib ausschließlich den einzelnen Pfad `/mcp` frei — niemals `/` und niemals den
Port der Web-App (`8505`):

```sh
tailscale funnel --bg --set-path=/mcp http://127.0.0.1:8012/mcp
```

Konfiguration prüfen (prüfe, dass nur `/mcp` auf `http://127.0.0.1:8012/mcp`
zeigt):

```sh
tailscale funnel status
tailscale funnel status --json
```

Wichtig: `MCP_PUBLIC_HOST` in `~/.config/depot-mcp.env` muss exakt dem
Hostnamen aus `tailscale funnel status` entsprechen (ohne `https://` und ohne
`/mcp`).

## Connector in Claude und Skill einrichten

1. Öffne in Claude (App oder `claude.ai`) die Connector-/MCP-Einstellungen und
   lege einen neuen benutzerdefinierten Connector an:
   - **URL:** `https://<host>.<tailnet>.ts.net/mcp`
   - **Authentifizierungs-Header:** `X-API-Key: <erzeugter-mcp-token>`
2. Lade die Datei `skills/value-analysis/SKILL.md` aus diesem Repository als
   eigenen Skill in Claude hoch, falls du die geführte Wertanalyse nutzen willst.
3. Teste die Verbindung mit einer einfachen Lesefrage wie „Welchen Datenstand hat
   das Depot?“ (`get_status`).

## Buchungen einrichten und betreiben

Der Schreibzugriff ist standardmäßig aus und bleibt im Demo-Modus aus. Vor der
Freigabe bestätigt der Besitzer die OIDC-Bindung. Ohne Layoutdatei pflegst du
`Käufe`, `Verkäufe` und `Investiert (EUR)` bestehender Positionen von Hand. Mit
`JOURNAL_LAYOUT_FILE` schreibt jede Buchung diese Blätter zusammen mit
`Transaktionen`. Prüfe in jeder Vorschau, welche Blätter die Buchung
tatsächlich ändert.

Für eine spätere Freigabe ergänzt der Besitzer lokal `~/.config/depot-mcp.env`:

```dotenv
PORTFOLIO_SHEET_ID=<arbeitsmappen-id>
PORTFOLIO_SHEETS_CREDENTIALS_FILE=<absoluter-pfad-zur-lese-json>
JOURNAL_WRITES_ENABLED=1
JOURNAL_WRITER_SHEET_ID=<arbeitsmappen-id>
JOURNAL_WRITER_CREDENTIALS_FILE=<absoluter-pfad-zur-schreib-json>
JOURNAL_CHANGE_LOG_DIR=<absolutes-privates-protokollverzeichnis>
# Optional: Nebenblätter und Investiert automatisch pflegen
JOURNAL_LAYOUT_FILE=<absoluter-pfad-zur-layout-json>
REPORTS_OIDC_ISSUER=https://<oidc-aussteller>
REPORTS_OIDC_OWNER_SUBJECT=<besitzer-subjekt>
```

Beide IDs müssen dieselbe Arbeitsmappe bezeichnen. Das bisherige Dienstkonto
behält Leserechte. Gib einem separaten Dienstkonto Bearbeitungsrechte für
diese Arbeitsmappe und halte seine JSON-Datei lokal mit Rechten `0600`.
Das Protokollverzeichnis liegt außerhalb von Repository, Snapshot und öffentlich
ausgelieferten Verzeichnissen und hat Rechte `0700`. Bei fehlender gültiger
Konfiguration bleiben die Buchungstools gesperrt. Starte den Dienst nach der
Konfiguration mit `systemctl --user restart depot-mcp.service` neu.

Für die Layoutdatei kopierst du `deploy/journal-layout.example.json` in ein
privates Verzeichnis außerhalb von Repository, Snapshot und öffentlichen
Ordnern, setzt die Rechte mit `chmod 600` und trägst deine Blatttitel und
Überschriften ein. Das Schema beschreibt
[JOURNAL_WRITER.md](JOURNAL_WRITER.md#private-layoutdatei-659). Trage im
Depotblatt für jede Position die ISIN in die dort genannte Spalte ein und halte
in den Nebenblättern über einer Summenzeile leere Zeilen frei. Ist die Datei
ungültig, nennen die Buchungstools den Grund; die Lesetools laufen weiter.
Benennst du ein Blatt oder eine Spalte um, passe die Datei an und starte den
Dienst neu.

Der [Buchungsskill](../skills/portfolio-booking/SKILL.md) kann dann als eigener
Claude-Skill hinzugefügt werden. Er zeigt die Vorschau für Beleg, Screenshot
oder CSV und fordert ein ausdrückliches Ja vor dem Schreiben. Nach einem
erfolgreichen Commit kann der Dienst mit `DEPOT_INPUTS_DIR` und
`PORTFOLIO_SNAPSHOT_DIR` einen lokalen Depot-Aktualisierungsauftrag einreihen.
Ohne Warteschlange übernimmt der nächste konfigurierte nächtliche Lauf.

### Änderungsprotokoll und Status „unklar“

`journal_change_log.sqlite3` (Rechte `0600`) hält pro Änderungs-ID die
Zielzellen, ihre Vorher- und Nachher-Werte, den Zustand und einen
Hinweis fest. `list_changes` zeigt die jüngsten Einträge, solange die
Buchungstools eingerichtet und eingeschaltet sind.

Wenn eine Schreibantwort fehlt, die Rücklesung scheitert oder ein Vorgang
als `unklar` gemeldet wird, pausiere weitere Buchungen. Sichere das private
Protokoll und gleiche die Zielzellen anhand der Änderungs-ID mit dem aktuellen
Sheet ab. Prüfe bei einer neuen Depot-Zeile auch die Zeilenlage, Nachbarformeln
und Summen. Für den manuellen Abgleich genügen der Protokolleintrag und der
lesende Zugriff aufs Sheet. Der serverseitige Adapter
`SheetsJournalWriter.reconcile` ist eine Python-Schnittstelle für den
Abgleich. Er braucht eine Freigabe für dieselbe Arbeitsmappe, die
Änderungs-ID und das im Protokoll gespeicherte Werkzeug. Er liest das Sheet
und kann den Status im Protokoll aktualisieren. Der MCP-Connector bietet
dafür kein Werkzeug an.

- **Alle Zielzellen entsprechen dem Nachher-Stand.** Die Buchung ist vorhanden
  (`geschrieben`). Erfasse sie kein zweites Mal.
- **Alle Zielzellen entsprechen dem Vorher-Stand.** Der Abgleich kann den
  Status auf `geplant` setzen. Sobald der erste Vorgang sicher abgeschlossen
  ist und der Besitzer den Vorher-Stand bestätigt hat, erstelle eine frische
  Vorschau und hole eine neue Bestätigung ein.
- **Teilweise, abweichend oder mit Formelwarnung.** Der Zustand bleibt
  `unklar`. Der Besitzer klärt die betroffenen Zellen und Formeln anhand des
  Belegs und der Sheet-Versionshistorie und entscheidet über die gezielte
  manuelle Korrektur. Ändere das Protokoll nicht per SQL und lösche es nicht.

Der [Schreibadapter](JOURNAL_WRITER.md#privates-änderungsprotokoll-sqlite)
beschreibt die Zustände im Detail.

### Schreibzugriff abschalten und von Hand buchen

Setze lokal `JOURNAL_WRITES_ENABLED=0` und führe
`systemctl --user restart depot-mcp.service` aus. Damit sind Buchungs- und
Watchlist-Änderungen über MCP aus. Lesezugriff und Berichtsarchiv sind separat
schaltbar. Bei dauerhaftem Rückbau kann der Besitzer dem Schreibkonto die
Bearbeitungsrechte entziehen. Bewahre das Protokoll privat auf.

Der bisherige Weg über den Google-Sheets-Connector bleibt verfügbar. Prüfe vor
der Rückkehr den letzten MCP-Vorgang im Journal auf bereits geschriebene
Zeilen, kläre offene Vorgänge und übertrage dann ausstehende Buchungen nach dem
bisherigen Ablauf in `Transaktionen` und gegebenenfalls in die Nebenblätter.
Die Formel in `Depot` für die Stückzahl bleibt erhalten.

## Prüfungen

### Dienst, Port und Protokolle

```sh
systemctl --user status depot-mcp.service
ss -ltnp 'sport = :8012'
journalctl --user -u depot-mcp.service -n 50
```

Erwartung: Der Prozess ist `active (running)` und lauscht **ausschließlich** auf
`127.0.0.1:8012` (nicht auf `0.0.0.0`). Im Protokoll stehen keine Schlüssel,
Header, Beträge oder Bestände.

### HTTP-Schutzgrenzen und Toolliste

Setze die Zugangsdaten nur für diese Prüfshell (nicht in Skripte committen):

```sh
MCP_CHECK_TOKEN='<erzeugter-mcp-token>'
MCP_CHECK_HOST='<host>.<tailnet>.ts.net'
```

1. **Ohne Schlüssel muss `401` kommen:**
   ```sh
   curl -i -sS -X POST http://127.0.0.1:8012/mcp \
     -H "Host: ${MCP_CHECK_HOST}" \
     -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
   ```
2. **Mit falschem `Host` muss `421` kommen:**
   ```sh
   curl -i -sS -X POST http://127.0.0.1:8012/mcp \
     -H "Host: fremd.example.invalid" \
     -H "X-API-Key: ${MCP_CHECK_TOKEN}" \
     -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
   ```
3. **Mit gültigem Schlüssel muss `200` und die Werkzeugliste kommen:**
   ```sh
   curl -i -sS -X POST http://127.0.0.1:8012/mcp \
     -H "Host: ${MCP_CHECK_HOST}" \
     -H "X-API-Key: ${MCP_CHECK_TOKEN}" \
     -H 'Accept: application/json, text/event-stream' \
     -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
   ```
4. **Öffentlicher Pfad ohne Schlüssel muss `401` liefern (und fremde Pfade wie `/`
   dürfen nicht zum Dienst führen):**
   ```sh
   curl -i -sS "https://${MCP_CHECK_HOST}/mcp"
   curl -i -sS "https://${MCP_CHECK_HOST}/"
   ```
5. Danach die Shell-Variablen löschen:
   ```sh
   unset MCP_CHECK_TOKEN MCP_CHECK_HOST
   ```

## Abschalten und Rückbau

### Sofort abschalten (Funnel schließen und Dienst stoppen)

```sh
tailscale funnel --set-path=/mcp off
systemctl --user disable --now depot-mcp.service
```

Prüfen, dass nichts mehr erreichbar ist:

```sh
tailscale funnel status
ss -ltnp 'sport = :8012'
systemctl --user status depot-mcp.service
```

Erwartung: Kein `/mcp`-Eintrag in `tailscale funnel status`, kein Lauscher auf
Port `8012` und der Dienst steht auf `inactive (dead)` / `disabled`.

### Vollständiger Rückbau (optional)

```sh
rm -f ~/.config/systemd/user/depot-mcp.service
rm -f ~/.config/depot-mcp.env
systemctl --user daemon-reload
```

Entferne den benutzerdefinierten Connector danach in den Claude-Einstellungen.
Die bestehende Hauptdatenbank, der Snapshot und das Berichtsarchiv bleiben beim
Abschalten unverändert erhalten.

## Häufige Fehler

| Anzeichen | Ursache und Abhilfe |
| --- | --- |
| Start bricht mit `MCP-Dienst ist deaktiviert` oder `MCP-Konfiguration` ab | `MCP_ENABLED=1`, `MCP_TOKEN` (>= 32 druckbare ASCII-Zeichen), `MCP_PUBLIC_HOST`, `MCP_PORT` oder `PORTFOLIO_SNAPSHOT_DIR` prüfen. |
| `401 unauthorized` | `X-API-Key` fehlt, ist doppelt vorhanden oder weicht von `MCP_TOKEN` ab. |
| `421 invalid_host` | `MCP_PUBLIC_HOST` stimmt nicht mit dem aufgerufenen Hostnamen überein. |
| `403 invalid_origin` | Anfrage stammt von einer nicht erlaubten `Origin` (erlaubt: fehlend, `https://claude.ai`, `https://claude.com`, `https://<MCP_PUBLIC_HOST>`, `http://127.0.0.1` / `http://localhost` / `http://[::1]`). |
| `list_transactions` meldet Zugriffsfehler | `PORTFOLIO_SHEET_ID` und `PORTFOLIO_SHEETS_CREDENTIALS_FILE` prüfen. Die Buchungsvorschau braucht denselben Lesezugriff. |
| Berichtstools melden „nicht eingerichtet“ | `REPORTS_DIR` (absolut) und `REPORTS_ENABLED` prüfen; im Demo-Modus ist das Archiv bewusst aus. |
| `get_value_facts` findet keine gespeicherte Aktie | `DEPOT_DB_PATH` prüfen oder für unbekannte Aktien `start_fresh_load` (benötigt `DEPOT_INPUTS_DIR`) nutzen. |
| Funnel liefert `404` | Mit `tailscale funnel status --json` prüfen, ob `--set-path=/mcp` auf `http://127.0.0.1:8012/mcp` zeigt. |
