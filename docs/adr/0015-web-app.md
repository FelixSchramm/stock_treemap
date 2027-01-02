# ADR 0015: Web-App auf dem Pi mit FastAPI, liest nur den Snapshot

- **Datum:** 2026-12-23
- **Status:** Angenommen; Umsetzung Epic #208 (#219–#242), Grundgerüst mit #219
- **Geändert:** 2026-12-24, Besitzerentscheidung: Die Web-App liefert die CI-Schrift Questrial selbst aus; ursprünglich galt „ohne Webfont“. 2026-12-28: Der Browser behält die statischen Dateien dauerhaft, siehe Nachtrag; ursprünglich galt auch für sie `no-cache`.
- **Herkunft:** Besitzerentscheidungen vom 18.12.2026 in Epic #208 (Datenpfad, Arbeitsteilung, Wertzellen, eigene Diagramme, kein Offline-Modus, Name, Gestaltung) und dort bestätigte Annahmen (Zugriff über das Tailnet, nur `fastapi` und `uvicorn`, Port 8505, Streamlit parallel); Endpunkte, Caching und Prüfregeln technisch.
- **Ergänzt:** [0014](0014-pi-backend-und-r2.md) (Snapshot als Schnittstelle des Frontends), [0003](0003-login-und-zugriff.md) (die Web-App ist nur im Tailnet erreichbar und hat keinen Login)

## Kontext

Die Streamlit-App rechnet bei jedem Klick das ganze Skript neu, wirkt auf dem Handy träge und lässt sich nicht wie eine eigene App auf den Startbildschirm legen. Seit [ADR 0014](0014-pi-backend-und-r2.md) rechnet der Pi alles vorab und veröffentlicht einen Snapshot, der ausdrücklich als Schnittstelle für ein späteres Frontend gedacht ist. Der Besitzer will eine schnelle Web-App für Handy und Rechner, die auf dem Pi neben Job-Monitor und Relay-Dashboard läuft.

## Entscheidung

**Server.** Ein FastAPI-Server im selben Paket (`src/portfolio_dashboard/web/`, Start mit `python -m portfolio_dashboard.web`) läuft unter uvicorn auf `DEPOT_WEB_HOST` (Vorgabe `127.0.0.1`) und `DEPOT_WEB_PORT` (Vorgabe 8505; 8503/8504 belegt der Job-Monitor, 8766 das Relay). Neue Abhängigkeiten sind nur `fastapi` und `uvicorn`.

**Datenpfad.** Der Server liest denselben Snapshot wie die Streamlit-App, ausschließlich über `snapshot_source.py` (#203) und `backend/codec.py` (#192): auf dem Pi das Verzeichnis aus `PORTFOLIO_SNAPSHOT_DIR` (wie der lokale Streamlit-Modus; derselbe Pfad, in den das Backend über `DEPOT_SNAPSHOT_DIR` spiegelt, #210), mit `--demo` den mitgelieferten synthetischen Snapshot. R2 kommt erst hinzu, wenn die App woanders läuft. Es gibt keinen zweiten Datenvertrag und keinen Zugriff auf die Hauptdatenbank, Yahoo oder das Sheet; der Server-Import lädt weder Streamlit noch yfinance noch Google-Login-Code.

**Arbeitsteilung.** Der Server baut je Ansicht ein View-Model mit den vorhandenen Python-Formatierern und darf, was ADR 0014 der Streamlit-App erlaubt (Varianten wählen, `slice_window`, `render_comparison` für Vergleichsfirmen), dazu die DCF-Entwurfsvorschau (`POST /api/dcf/preview`, rechnet mit `dcf`, schreibt nichts). Jeder angezeigte Wert kommt als Wertzelle `{"display", "value", "tone"}`; `display` stammt vom Formatierer, den Streamlit nutzt (`treemap.format_eur`, `format_percent`, …), damit beide Apps denselben Text zeigen, und „n. v.“ trägt immer einen deutschen Grund. Der Browser holt, ordnet an und zeichnet; Geld, Prozent und Gründe formatiert er nicht.

**Browser.** ES-Module unter `web/static/` ohne Build-Schritt, ohne externe Bibliothek, ohne fremde Schriftquelle und ohne `innerHTML` (nur der `el()`-Baukasten). Diagramme zeichnet ein eigenes SVG-Kit (Treemap, Linie mit Bändern, Zonen und Markierungen, Kerzen mit Volumen, Balken, Heatmap, Wasserfall, Sparkline); Analyse-Themen zeichnet ein einziger Renderer aus `ThemeData` (ADR 0014), der nur nach Panel- und Overlay-Art verzweigt, nie nach Themennummer. Gestaltung mit den Tokens aus `ci.json` (dunkel zuerst, hell als zweites) und den Mustern von swiss-jobs-monitor `web_v3` (Tableiste, Seitenleiste ab 1024 px, Detail-Sheet, Theme-Umschalter) sowie einer Statusleiste für das Datenalter. Die CI-Schrift Questrial liefert der Server selbst aus (`web/static/fonts/`, WOFF2 mit OFL-Lizenz), weil Century Gothic und Questrial auf dem iPhone fehlen. Name auf dem Startbildschirm „Depot“, Icon im CI-Stil. Kein Offline-Modus und kein Service Worker: Die App braucht den Pi.

**Status und Version.** `GET /api/status` meldet `generated_at` (Tagesstand), `live_at` (neuere Live-Datei), `age_minutes` (Alter des neuesten Stands), `snapshot_schema`, den letzten Lauf (`last_run`), `stale` mit deutschem `reason` und den Bannertext `message`. `stale` folgt der Regel des Streamlit-Banners (#203) und ist wahr, sobald die Daten nicht ohne Hinweis gezeigt werden dürfen: älter als ein Handelstag, letzter Lauf fehlgeschlagen, `snapshot_schema` passt nicht („App und Daten passen nicht zusammen – Pi-Update ausstehend“) oder kein gültiger Snapshot. Der Demo-Snapshot gilt nie als veraltet. `GET /api/version` meldet die Code-Version und die jüngste Änderungszeit unter `web/static/`; ändert sich die Antwort, lädt eine offene App neu.

**Auslieferung.** `/` liefert `index.html`, `/static/…` die Dateien unter `web/static/`. Gzip, wenn der Browser es annimmt; `ETag` und `304` auf `If-None-Match`; `Cache-Control: no-cache`, weil die Dateinamen ohne Build-Schritt über Deploys gleich bleiben und der Browser daher jedes Mal nachfragen muss. Die automatische API-Dokumentation (`/docs`) ist abgeschaltet, sie lüde fremde Skripte.

**Rahmen der App.** `/static/tokens.css` (CSS-Variablen; dunkel ist die Vorgabe, hell gilt unter `data-theme="light"`) und `/manifest.webmanifest` erzeugt der Server aus `ci.json`, mit denselben Regeln für `ETag` und `no-cache`. Die Theme-Wahl liegt in `localStorage`, `?theme=light|dark` überschreibt sie (für Screenshots). Auf dem Handy steht die Tableiste mit den acht Bereichen in zwei Reihen unten, damit jeder Bereich mit einem Tipp erreichbar ist, ab 1024 px als Seitenleiste links. Das Detail-Sheet ist ein natives modales `<dialog>`.

**Zugriff.** Nur über das Tailnet, ohne Login. Schreibende Endpunkte (`POST`) nehmen nur Anfragen von `100.64.0.0/10` oder `127.0.0.1` an; Anfragen mit `Forwarded`, `X-Forwarded-For` oder `X-Real-IP` erhalten 403 (#238). uvicorn übernimmt deshalb keine Proxy-Header als Client-Adresse. Aufträge und DCF-Annahmen schreibt der Server nach `DEPOT_INPUTS_DIR`, wo `poll` sie liest (#201, #211). Nach einem Code-Update startet `backend_update.sh` den Dienst `depot-web.service` neu (#202, #241).

**Streamlit bleibt** parallel in Betrieb; seine Ablösung ist eine eigene Entscheidung.

## Alternativen

- Nur Streamlit weiterentwickeln: bleibt auf dem Handy träge, kein App-Verhalten auf dem Startbildschirm, Layout eng begrenzt.
- Browser formatiert Rohwerte selbst: zweite Formatierungslogik neben Python, Texte weichen von Streamlit ab.
- Diagrammbibliothek (z. B. Plotly.js) oder Build-Kette mit npm und Bundler: großer Download, externe Abhängigkeit, Build-Schritt beim Update auf dem Pi.
- Server liest die Hauptdatenbank direkt: zweiter Datenvertrag neben dem Snapshot und Gefahr halber Stände während eines Laufs.
- Offline-Modus mit Service Worker: am 18.12.2026 verworfen; erst bei öffentlichem Hosting neu prüfen.

## Konsequenzen

Beide Apps zeigen denselben Stand mit denselben Texten, solange sie denselben Snapshot lesen. Die Web-App ist nur erreichbar, wenn der Pi läuft, und nur so frisch wie der letzte Export; das Alter zeigt `/api/status`. Bis zur Parität (#242) laufen beide Apps nebeneinander, und jede neue Ansicht braucht ein View-Model auf dem Server und eine Zeichnung im Browser. Öffentliches Hosting, Login, spontane Ticker und LLM-Analysen sind nicht Teil dieser Entscheidung.

## Nachtrag 2026-12-28: Statische Dateien unter ihrem Inhalts-Hash

Ersetzt für die Dateien, die `index.html` lädt, die Regel „`no-cache`, weil die Dateinamen gleich bleiben“ aus **Auslieferung**. Anlass: Jeder Kaltstart fragte rund 40 Dateien einzeln nach; unterwegs bestimmte das den Seitenaufbau.

- **Pfad.** `/` nennt die Dateien unter `/assets/<Version>/…`. Die Version ist ein Hash über Namen und Inhalt aller Dateien unter `web/static/` samt dem erzeugten `tokens.css`. Einen Build-Schritt gibt es weiterhin nicht: Der Server rechnet die Version beim ersten Aufruf und nach einer Änderung im Verzeichnis neu. Module importieren einander relativ und bleiben dadurch in derselben Version.
- **Cache.** Diese Antworten tragen `max-age=31536000, immutable`. `/`, `/manifest.webmanifest`, `/api/…` und dieselben Dateien unter `/static/…` (Icons im Manifest, alte Lesezeichen) behalten `no-cache` mit `ETag`.
- **Kein Gemisch.** Der Server liefert genau die Bytes, über die er den Hash gebildet hat. Eine fremde Version beantwortet er mit 404 und `no-store`, nie mit neuerem Inhalt unter altem Pfad. Fehlt einer Seite deshalb ein Skript, lädt sie sich einmal neu.
- **Offene App.** `/api/version` nennt zusätzlich die Version (`assets`). Eine App, die der Browser oder der Startbildschirm mit alten Dateien aus dem Speicher holt, erkennt das an der ersten Antwort und lädt neu.

## Nachtrag 2027-01-02: Hosted-Einstieg nur für den Besitzer (#505)

Für den Online-Betrieb allein für den Besitzer ergänzt `python -m portfolio_dashboard.web.hosted`
(`build_app` als ASGI-Factory) den bestehenden Einstieg `python -m portfolio_dashboard.web`. Der
bisherige Einstieg bleibt unverändert und weist `APP_AUTH_MODE=hosted` weiterhin ab.

- **Anmeldung und Besitzerbindung.** Der Hosted-Einstieg setzt `FirebaseSessions`,
  `SqliteAccountRepository`, `AppAuth(..., owner_only=True)` und `create_app` zusammen.
  `APP_AUTH_MODE=hosted`, die Pflichtwerte aus `APP_AUTH_*`, `HOST_OWNER_SUBJECT` und ein absolutes
  `HOST_IDENTITY_DIR` sind erforderlich; fehlende oder widersprüchliche Einstellungen beenden den Start
  mit einer deutschen Meldung, die den Namen der Einstellung nennt und nie ihren Wert. Es gibt keinen
  Rückfall auf einen Betrieb ohne Anmeldung.
- **Datenquelle.** Genau eine Quelle wird übergeben: entweder `PORTFOLIO_SNAPSHOT_DIR` oder alle vier
  nur lesenden R2-Einstellungen (`R2_ENDPOINT`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`,
  `R2_SECRET_ACCESS_KEY`) über `SnapshotSource.from_r2`.
- **Nur-Besitzer-Modus.** Mit `owner_only=True` (Standard `False`, damit der Freigabeablauf aus #553
  für spätere Mehrbenutzer-Hosts erhalten bleibt) weist `AppAuth` jedes andere verifizierte Konto beim
  Sitzungstausch mit HTTP 403 und fester deutscher Meldung ab, bevor ein Kontoeintrag oder eine Sitzung
  entsteht und ohne Snapshot-Lesezugriff. Die Anmeldeseite blendet „Konto erstellen“ aus, `/accounts`
  und `/api/accounts` werden nicht registriert, und die Links dorthin entfallen.
- **Flüchtiges Identitätsverzeichnis.** `HOST_IDENTITY_DIR` darf bei jedem Neustart leer sein; der
  Besitzer erhält dann eine neue interne Konto-ID, von der nichts sonst abhängt.
- **Grenzen.** `proxy_headers` bleibt abgeschaltet; Proxy-Vertrauen regelt allein `APP_AUTH_TLS_PROXY`
  (#506, [APP_AUTH.md](../APP_AUTH.md)). Die Anbieterwahl (#502) bleibt eine eigene Entscheidung.

## Referenzen

- Epic #208, Spec `docs/specs/web-app.md` (Branch `agents/web-app`); Betrieb und Bedienung in [WEB_APP.md](../WEB_APP.md) (#241)
- [0003](0003-login-und-zugriff.md), [0013](0013-analyse-tabs.md), [0014](0014-pi-backend-und-r2.md)
