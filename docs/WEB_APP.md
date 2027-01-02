# Web-App

Die Web-App „Depot“ zeigt den Stand des [Pi-Backends](PI_BACKEND.md) auf Handy und Desktop
([ADR 0015](adr/0015-web-app.md)). Sie läuft neben der Streamlit-App, liest nur den Snapshot und
legt Aktualisierungsaufträge und DCF-Annahmen für das Backend ab. Der hier beschriebene Betrieb hat
kein Login: Den Zugang regelt allein das Tailnet. Daneben gibt es den standardmäßig ausgeschalteten
[Hosted-Betrieb mit Anmeldung](#hosted-betrieb-mit-anmeldung).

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
| `ADHOC_ENABLED` | Nein | `1` schaltet Bedienung und Endpunkte der [Ad-hoc-Analyse](ADHOC_ANALYSIS.md#betrieb-342) ein, sofern `DEPOT_INPUTS_DIR` gesetzt ist. Vorgabe: aus. Die Aufträge bearbeiten die optionalen Units `depot-adhoc.path` und `depot-adhoc.timer` oder ein Aufruf von Hand; Modellstarts brauchen dort zusätzlich `ADHOC_LLM_ENABLED=1`. Die Demo zeigt die Ad-hoc-Bedienung unabhängig davon, mit [erfundenen Daten](ADHOC_ANALYSIS.md#web-oberfläche-156). |
| `DEPOT_WEB_HOST` | Auf dem Pi ja | Adresse, auf der die App lauscht, Vorgabe `127.0.0.1`. Auf dem Pi seine Tailnet-Adresse. |
| `DEPOT_WEB_PORT` | Nein | Port, Vorgabe 8505. |
| `APP_AUTH_MODE` | Nein | Ungesetzt oder `private`: Betrieb ohne Login wie hier beschrieben. `demo`: wie `--demo`. `hosted` weist dieser Befehl ab, siehe [Hosted-Betrieb](#hosted-betrieb-mit-anmeldung). |

## Fehlgeschlagene Läufe

Die Statuszeile (`GET /api/status`) nennt einen fehlgeschlagenen Lauf mit
seinem Grund, auch wenn er nichts veröffentlicht hat. Datenstand und Werte
bleiben die des letzten guten Snapshots. Dazu liest die App die
[Laufstatus-Dateien](PI_BACKEND.md#laufstatus-im-spiegel) des Spiegels und
berücksichtigt jede, die jünger ist als alle Läufe im Snapshot. Fehlende,
unlesbare oder ältere Dateien ändern nichts.

Es gilt dieselbe Regel wie für die Läufe im Snapshot: Ein fehlgeschlagener
Tageslauf bleibt sichtbar, bis ein Tageslauf gelingt. Ein fehlgeschlagener
Live- oder Auftragslauf verschwindet mit dem nächsten erfolgreichen Lauf.

## Depot › Rendite

**Depot** hat die Unterbereiche **Bestand** (`#/depot`), **Rendite** (`#/depot/rendite`) und
[**Risiko**](#depot--risiko) (`#/depot/risiko`); ein unbekannter zweiter Teil öffnet Bestand. Unter den
Kennzahlen von Bestand steht „Gesamtergebnis seit
dem ersten Kauf“ mit Link auf Rendite.

Rechenregeln, Kursquellen, Grenzen, je ein durchgerechnetes Beispiel und die Checkliste für den Abgleich
mit dem eigenen Report: [Rendite und Risiko](DEPOT_PERFORMANCE.md). In Rendite und Risiko öffnet ein
Tipp auf eine gepunktet unterstrichene Kennzahl, Spalten- oder Abschnittsüberschrift ein Feld mit ihrer
[Erklärung](HANDBOOK.md#begriffe-in-der-web-app) und dem Sprung zu Abschnitt 3.3 (Rendite) oder 3.4
(Risiko). Die [Watchlist](WATCHLIST_VIEW.md#web-app) hat dazu den
Filter „Unter Druck, nicht im Depot“ und die Korrelation mit dem Depot.

Rendite zeigt nur das im [Tageslauf gespeicherte Ergebnis](PI_BACKEND.md#rendite-im-tageslauf)
(`GET /api/depot/performance`, Rechenregeln in [ADR 0017](adr/0017-rendite-und-risiko.md)): Kennzahlen,
Vergleich mit fünf ETFs, die Diagramme „Wert der Anlagen in Euro“, „Gewinn oder Verlust nach Abzug der
Nettokäufe“ und „100 Euro seit dem ersten Kauf“, Rechenvarianten, Jahreswerte, Verkäufe und Hinweise.

- Die Diagramme zeigen Depot, MSCI World und einen wählbaren ETF (Vorgabe Nasdaq 100); jede Reihe
  behält Farbe und Linienart.
- **Gesamt**, **3 Jahre** und **1 Jahr** kürzen nur die Zeitachse der beiden Euro-Diagramme.
- Live-Kurse ändern die Rendite nicht; untertags kann sie vom Depotwert im Bestand abweichen.
- Fehlt an Tagen der Kurs einer gehaltenen Position, überbrücken die Linien diese Tage; das steht dann
  unter den Euro-Diagrammen.
- Ohne gespeichertes Ergebnis steht „noch nicht berechnet, nächster Tageslauf“ da, und Bestand lässt
  seine Zeile weg. Ein Wert ohne Zahl heißt „n. v.“ mit Grund.

## Depot › Risiko

Risiko zeigt nur das im [Tageslauf gespeicherte Ergebnis](PI_BACKEND.md#risiko-im-tageslauf)
(`GET /api/depot/risk`, Rechenregeln in [ADR 0017](adr/0017-rendite-und-risiko.md)), in dieser
Reihenfolge:

1. Kennzahlen: Anteil der drei größten Basiswerte, Schwankung pro Jahr neben dem MSCI World und ohne
   Hebelprodukte, schwächste Woche, Kursrisiko der Hebelprodukte.
2. Klumpen je Basiswert und je Kategorie als waagrechte Balken.
3. Hebelprodukte mit Wert, Kursrisiko und Wirkung von +1 % im Basiswert, dazu die Hinweise zum Blatt
   `Derivate`.
4. Rückschläge mit der Regel in Worten, Euro, Prozent und den betroffenen Namen.
5. Risikobeitrag je Basiswert.
6. Haltedauer je Kauf, ältester zuerst, mit der Marke „über 24 Monate“.
7. Nächste Quartalszahlen der offenen Aktien, der nächste Termin zuerst.

- Alle Zahlen sind lineare Näherungen mit den heutigen Gewichten. Die Rückschläge überschneiden sich
  und dürfen nicht addiert werden. Nichts davon ist eine Anlageberatung.
- Ein negativer Balken ist nur umrandet und heißt „netto short“ (Klumpen) oder „dämpft“ (Risikobeitrag).
- Ohne gespeichertes Ergebnis steht „noch nicht berechnet, nächster Tageslauf“ da. Ohne
  Hebelprodukte sagt Teil 3 das, statt eine leere Tabelle zu zeigen. Ein Wert ohne Zahl heißt „n. v.“
  mit Grund.
- **Aktualisieren** erneuert auch das Risiko mit den gespeicherten Kursreihen (und fehlenden für das
  aktuelle Listing); die Prozente beziehen sich auf den dort genannten Depotwert.

## Marktstimmung

Am Ende von **Märkte** stehen sechs marktweite Kennzahlen. Sie sind reine Information, keine
Anlageberatung und kein Handelssignal.

| Kennzahl | Einheit | Herkunft und Nutzungsrecht |
|---|---|---|
| Fear & Greed Index (USA) | 0–100 | nur manuell, CNN Business wird nicht abgerufen |
| VIX | Punkte | manuell oder FRED-Reihe `VIXCLS` (Cboe), Abruf erst nach Freigabe |
| VDAX-NEW | Punkte | nur manuell, STOXX wird nicht abgerufen |
| High-Yield-Spread (USA) | % | manuell oder FRED-Reihe `BAMLH0A0HYM2` (ICE Data Indices), Abruf erst nach Freigabe |
| Stressindex Euroraum und USA (EZB) | 0–1 | New CISS der EZB, frei nutzbar mit Quellenangabe, Abruf ohne Einstellung |

- **Manuelle Werte:** private JSON-Datei auf dem Pi mit `indicator_id`, `value`, `as_of`,
  `recorded_at`, `source_url` (`https`) und optional `label`.
- **Ersatzregel:** aktueller Abruf, sonst aktueller manueller Wert, sonst der jüngste gültige
  ältere Wert mit Datum und Herkunft, sonst „n. v.“ mit Grund, nie 0.
- **Alter:** bis vier Berliner Kalendertage „Aktuell“ bzw. „Manuell“, ab fünf „Veraltet“; beim
  Stressindex bis 14 Tage, weil die EZB ihre Werte meist wöchentlich veröffentlicht.
- **Geprüfter Weg:** Pi-Lauf, Snapshot (mit und ohne Kennzahlen), `GET /api/markets` und Anzeige, offline
  mit synthetischen Daten; von den echten Anbietern ist nur der EZB-Abruf einmal von Hand geprüft.

Die Web-App liest nur den Snapshot. Regeln, Datei-Schema, Betrieb, Rollback und Prüfbefehle:
[Marktstimmung](MARKET_SENTIMENT.md).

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
Dienst. Ohne `--web` bleibt die Web-App außen vor. Lief der Dienst schon, übernimmt er eine
geänderte Unit erst mit einem Neustart. Der Dienst

- startet `python -m portfolio_dashboard.web` aus `~/.local/share/depot-backend/current`,
- lauscht auf `DEPOT_WEB_HOST`, Port 8505,
- startet nach einem Fehler alle 10 Sekunden neu (nach einem Boot, bis die Tailnet-Adresse da ist),
- legt Dateien nur für den Besitzer lesbar an (`UMask=0077`),
- weckt mit `DEPOT_WAKE_DIR` nach einem Auftrag sofort [`depot-poll`](PI_BACKEND.md#aktualisierungsaufträge),
- darf höchstens 300 MiB Arbeitsspeicher belegen (`MemoryMax=300M`, siehe
  [Speichergrenze](#speichergrenze)).

Nach Änderungen an der Env-Datei:

```sh
systemctl --user restart depot-web.service
```

### Updates

Nach einem erfolgreichen Code-Update startet [`backend_update.sh`](PI_BACKEND.md#geprüftes-code-update)
den Dienst neu. Eine geöffnete App bemerkt den neuen Stand über `/api/version` und lädt sich
innerhalb einer Minute neu. Skripte, Stile und Schrift behält der Browser dauerhaft, weil ihr Pfad
eine Version aus ihrem Inhalt trägt ([ADR 0015](adr/0015-web-app.md)); nach einem Update holt er sie
unter dem neuen Pfad, der Browser-Cache muss nie geleert werden. Geänderte Unit-Dateien übernimmt das
Update nicht; dafür `install_backend.sh --web` erneut ausführen und den Dienst neu starten.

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

## Hosted-Betrieb mit Anmeldung

Nicht eingerichtet und standardmäßig aus. Er ist ein eigener HTTPS-Prozess neben `depot-web.service`
mit eigenem Firebase-Projekt; der Dienst oben bleibt dafür unverändert.

- **Umfang online:** Start, Depot (Bestand, Rendite, Risiko), Watchlist, Märkte (inkl. Indexdetail),
  Technik, Fundamental (inkl. Innerer Wert und ungespeicherter DCF-Vorschau), Sentiment und Handbuch.
- **Nicht angeboten:** „Aktualisieren“, Annahmen speichern, Ad-hoc-Analyse, Berichte und
  Berichtsimport. Der Hosted-Einstieg übergibt keinen ihrer Clients oder Speicher.
- **Nur zum Lesen:** Statt der Hinweise zu `DEPOT_INPUTS_DIR` zeigt die App den einen Text
  „Online nur zum Lesen. Aktualisiert wird jede Nacht.“ Schaltflächen für nicht verfügbare Funktionen
  und die Berichtsleiste bleiben verborgen; Links auf `#/berichte` oder `#/import` öffnen Start. Im
  DCF-Editor gibt es keinen Speichern-Knopf, Änderungen aktualisieren nur die Vorschau. Direkte
  Aufrufe abgewiesener Routen antworten mit 403 (hinter `APP_AUTH_TLS_PROXY=1`), 404 (nicht
  registrierte Berichtsrouten) oder 503 (direkter Hosted-Betrieb) und einer festen deutschen Meldung,
  ohne Dateien zu schreiben.
- **Einrichten:** Einstellungen, Firebase-Projekt, Start und Besitzerzuordnung stehen in
  [Anmeldung einrichten, betreiben und zurückbauen](APP_AUTH_SETUP.md). Fehlt eine Pflichtangabe,
  startet er nicht.
- **Zurückbauen:** zuerst den Hosted-Prozess und den Weg dorthin schließen. Nie dessen Adresse auf
  diese App ohne Login umlegen. Die Kontozuordnung behalten und sichern
  ([Abschalten und Rückbau](APP_AUTH_SETUP.md#abschalten-und-rückbau)).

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
| Ein Auftrag bleibt auf „wartet“ | `PORTFOLIO_SNAPSHOT_DIR` und `DEPOT_SNAPSHOT_DIR` müssen gleich sein, `depot-poll.timer` muss laufen (`systemctl --user list-timers 'depot-*'`). Startet er erst nach Minuten, `systemctl --user status depot-poll.path` prüfen. |
| „Aufträge sind nur direkt aus dem Tailnet möglich.“ | Der Zugriff läuft über einen Proxy oder eine Adresse außerhalb des Tailnets; die [Tailnet-URL](#tailnet-url) direkt aufrufen. |
| Protokoll: `oom-kill` | Siehe [Speichergrenze](#speichergrenze). |

## Screenshots

```sh
uv run --locked python scripts/web_screenshots.py <Zielverzeichnis>
```

Das Skript startet die App mit `--demo` auf einem freien Port von `127.0.0.1` und nimmt mit
`chromium --headless --screenshot` die Startseite, alle Tabs und Unterbereiche sowie alle
Indexdetails bei 390 und 1280 px in Dunkel und Hell auf. Die Dateinamen folgen dem Muster
`<Route>-<Breite>-<Thema>.png` (132 Bilder). `--route depot` (mehrfach möglich) beschränkt auf
einzelne Routen, etwa `--route 'maerkte/S&P 500'`. `--height` ändert die Bildhöhe (Vorgabe 3000 px, längere
Ansichten sind unten abgeschnitten). Es braucht ein `chromium` im `PATH`, sonst endet es mit
`chromium not found on PATH`. Detail-Blätter und der DCF-Editor öffnen erst nach einem Tipp und
sind auf keinem Bild.

## Parität mit Streamlit

Stand 24.12.2026. Geprüft mit dem Demo-Snapshot: die [Screenshots](#screenshots) (jede Route in
mindestens einer Breite und einem Thema angesehen) und ein Vergleich mit dem Code der
Streamlit-Ansichten. Tippen, Blätter, DCF-Editor und ein Aktualisierungslauf sind nur durch die
Tests belegt. **Nicht geprüft:** Streamlit und Web-App nebeneinander mit echten Daten, iPhone und
Home-Screen-App; das bleibt dem Besitzer.

`[x]` heißt in der Web-App vorhanden (mit genannter Abweichung), `[ ]` heißt, es fehlt.

### Start

Streamlit hat dafür keine eigene Ansicht: Kurven und Termine stehen dort unter „Märkte“.
Einzelheiten: [Start-Ansicht](START_VIEW.md#abweichungen-von-streamlit).

- [x] Kurven für DAX, S&P 500, EUR/USD, Gold, Öl (Brent) und Bitcoin: sechs Kacheln. Abweichung:
  eigener Zeitraum je Kachel (Vorgabe „Jahr“), DAX und S&P 500 als Linie statt Fläche, keine
  Werte beim Zeigen.
- [x] Nächste Termine USA und Europa: unter den Kacheln statt darüber.

### Depot

- [x] Datenstand: in der Statusleiste.
- [x] Zeitraum Heute bis Seit Kauf. Abweichung: nicht mit der Watchlist gemeinsam.
- [x] Kennzahlen (Depotwert, Positionen, Gewinner, Verlierer; bei „Seit Kauf“ G/V, Rendite und
  Einstand).
- [x] Schalter „Positionen ohne Kursentwicklung ausblenden“, Filter Instrumenttyp und Kategorie.
- [x] Zeile „x von y auswertbaren Positionen über dem SMA200“, folgt den Filtern.
- [x] Treemap mit Farblegende. Abweichung: ohne den Hinweis zur Barrierefreiheit.
- [x] Positionsübersicht. Abweichung: `Sortierung`, `Reihenfolge` und Suche statt Sortieren am
  Spaltenkopf.
- [x] Positionsdetails ohne Hover: Tipp auf Kachel oder Zeile öffnet das Detail-Blatt.
- [x] Datenstatus & Hinweise.
- [x] Handbuchhinweise. Abweichung: statt ⓘ [antippbare Begriffe](HANDBOOK.md#begriffe-in-der-web-app)
  an Kennzahlen, Spaltenköpfen und im Detail-Blatt.

### Watchlist

Einzelheiten: [Watchlist](WATCHLIST_VIEW.md#web-app).

- [x] Zeitraum (vier Kurszeiträume). Abweichung: eigene Wahl nur für die Watchlist.
- [x] Kennzahlen, Suche, Filter, Sortierung.
- [x] Heatmap, Höhe wie in Streamlit. Abweichung: kein Kürzel; eine Kachel, die zu klein für die Prozentzahl ist,
  zeigt nur den gekürzten Namen.
- [x] Übersichtstabelle. Abweichung: kein Sortieren am Spaltenkopf, zuerst 20 Zeilen mit „Alle anzeigen“.
- [x] Details ohne Hover (Detail-Blatt) und Datenstatus & Hinweise.
- [x] Handbuchhinweise. Abweichung: statt ⓘ antippbare Begriffe, wie im Depot.

### Märkte

Einzelheiten: [Märkte](MARKETS_VIEW.md#web-app).

- [x] Börsenuhr, Termine mit „Zuletzt veröffentlicht“, Ansicht, Zeitraum, Marktbreite.
- [x] Treemap. Abweichung: nicht nach Regionen verschachtelt, die Region steht auf der Kachel.
- [x] „Index öffnen“: Kacheln und Namen sind verlinkt, die Auswahlliste entfällt.
- [x] Kurven für DAX, S&P 500, Devisen und Rohstoffe: nur auf „Start“; hier stehen Tabellen.
- [x] Indexdetail (Stand, Kennzahlen, Treemap, Tabelle). Abweichung: keine Indexauswahl, kein
  Sortieren am Spaltenkopf, Kurve mit Achsen statt Fläche.
- [x] [Marktstimmung](#marktstimmung): nur in der Web-App, Streamlit zeigt sie nicht.
- [x] Handbuchhinweise. Abweichung: statt ⓘ antippbare Begriffe, wie im Depot.

### Technik

Die Punkte zu Auswahl, Karten und Glossar gelten ebenso für Fundamental und Sentiment.

- [x] Unternehmen und bis zu drei Vergleichswerte, mit Suchfeld. Wie in Streamlit sind anfangs die
  Standardunternehmen als Vergleich gewählt; ein Link behält seine eigene Wahl.
- [x] Währung, Renditebasis, Zeitraum als Auswahllisten; die Wahl steht in der Adresse.
  Abweichung: Diese Felder und die Vergleichswerte erscheinen nur in Unterbereichen, in denen sie
  etwas ändern.
- [x] Erklärung, für welche Diagramme Währung, Renditebasis und Zeitraum gelten.
- [x] Überschrift mit Unternehmen und Handelswährung und die Kennzahlenzeile über den Themen.
  Abweichung: Ein Tipp auf den Namen einer Kennzahl öffnet ihre
  [Erklärung](HANDBOOK.md#begriffe-in-der-web-app), auch ohne Wert.
- [x] Signale, Trend & Marken, Momentum, Volatilität, Volumen, Rendite & Risiko mit denselben
  Themen, Details, Tabellen, CSV und Quelle.
- [x] Thema 8 „Rendite und Kursrisiko“: wie in Streamlit nutzt jede Zeile das eigene Kursfenster
  ihres Unternehmens, nicht ein gemeinsames.
- [x] Diagramme. Abweichung: Werte durch Antippen oder Pfeiltasten, kein Zoomen, Reihen nicht über
  die Legende ausblendbar, eine Karte je Zeile statt zwei.
- [x] Glossar-Aufklapper und „Bedienung und Einordnung“ samt Link zur Originalanalyse. Abweichung:
  Der Text zur Bedienung beschreibt die Web-App, und „Glossar – Kennzahlen“ entfällt (#403).
- [x] Handbuchhinweise. Abweichung: statt ⓘ ist die Überschrift jeder Themenkarte ein
  [antippbarer Begriff](HANDBOOK.md#begriffe-in-der-web-app).

### Fundamental

- [x] Geschäft, Kapital & Bilanz, Bewertung, Meldungen (Tabelle mit „Dokument öffnen“).
- [x] Innerer Wert, Übersicht: Kennzahlen, Filter, Matrix, Tabelle, ausgeschlossene Produktarten,
  Datenstatus. Abweichung: keine Wahl „Darstellung“ (Zeilentipp öffnet das Blatt), Matrixeinträge
  als Textzeilen ohne Farbtöne, Tabelle zuerst mit 20 Zeilen und „Alle anzeigen“.
- [x] Innerer Wert, Detail: Szenarien, Geschäftszahlen, Quellen, Sensitivität, Modellgrenzen
  ([Detailansicht](VALUATION_DETAIL.md#web-app-237)).
- [x] Innerer Wert, Handbuchhinweise. Abweichung: statt ⓘ antippbare Begriffe, wie im Depot.

Für die Themenkarten gelten die Punkte unter [Technik](#technik).

### Sentiment

- [x] Analysten, Ergebnisse & Erwartungen, Eigentümer & Insider, Optionen. Wie in Streamlit ohne
  eigenes Datum an Analysten- und Optionsdaten.
- [x] Kategorienamen an der Achse. Abweichung: Überlappende entfallen, Ablesung und Tabelle nennen
  sie.

Für die Themenkarten gelten die Punkte unter [Technik](#technik).

### Handbuch

- [x] Alle Abschnitte, Inhaltsverzeichnis und Bilder.
- [x] Sprung aus einem Hinweis und „Zurück“. Abweichung: „Zurück“ nur nach einem Hinweis.
- [x] Gesetzte Formeln.

### Aktualisieren

Einzelheiten: [Aktualisieren](SNAPSHOT_SOURCE.md#aktualisieren-in-der-web-app-238).

- [x] Knopf: in der Statusleiste jeder Ansicht. Er beauftragt wie Streamlit auf den Analyse-Tabs
  einen Lauf für das Unternehmen, sonst (auch „Innerer Wert“) einen vollen Lauf.
- [x] Status „wartet“, „läuft“, „fertig“, „fehlgeschlagen“; bei „fertig“ lädt die Ansicht neu.
- [x] Im Demo-Modus gesperrt, mit Hinweis.
- [x] Hinweise, was ein Lauf umfasst („… dauert einige Minuten“) und dass Analysedaten nachts
  aktualisiert werden: unter der Statusleiste, wo Aufträge möglich sind.

### DCF-Editor

Einzelheiten: [Editor](VALUATION_DETAIL.md#editor-in-der-web-app-239).

- [x] Felder je Szenario mit denselben Prüfungen, Fehlertexten und Hilfen.
- [x] Vorschau, Speichern, Konflikthinweis; Entwürfe bleiben bis zum Neuladen oder neuen Stand.
- [ ] Manuelle Ergänzungen bearbeiten: nur in Streamlit, die Web-App zeigt sie an.
