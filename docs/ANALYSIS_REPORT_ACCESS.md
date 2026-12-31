# Zugriffsschutz für KI-Aktienberichte

Dieses Dokument beschreibt den zuschaltbaren Zugriffsschutz für das private
Berichtsarchiv (`src/portfolio_dashboard/web/report_access.py`, Issue #540).
Die bestehende Web-App, `_WriteGuard`, `X-Adhoc-Capability` und der
Demo-Modus bleiben unverändert.

## Grundprinzip

- **Standard aus:** Ohne `REPORTS_ENABLED=1` werden weder Auth-Routen noch
  Sitzungsspeicher oder OIDC-Bibliotheken geladen. Der bisherige temporäre
  Ad-hoc-Ablauf bleibt vollständig erhalten.
- **Demo isoliert:** Bei `SnapshotSource.from_demo()` (`--demo`) werden
  Betreiber-Einstellungen für `REPORTS_*` vollständig ignoriert.
- **Getrennte Rechte:**
  - `private_reader`: Lesezugriff (Listen, Details, Verlauf, PDFs) ohne neuen
    Login, ausschließlich direkt aus dem erlaubten privaten Netz
    (`100.64.0.0/10` oder `127.0.0.1/32`), ohne Weiterleitungs-Header und mit
    exakt passendem `Host`-Header. Funktioniert auch bei fehlender
    Besitzeranmeldung, abgelaufener/fremder/abgemeldeter Sitzung, ausgeschaltetem
    Schreiber und abgeschaltetem Ad-hoc-Worker.
  - `require_owner`: Schreibzugriffe, Import-Vorschau, Import-Bestätigung, Sync,
    Besitzerentscheidungen und Einschätzungen mit Archivierung erfordern eine
    serverseitig geprüfte Besitzer-Sitzung, bei ändernden Methoden zusätzlich
    exaktes `Origin` und `X-Report-CSRF`. Ein privates Netz, gefälschte
    Identitäts-Header oder `X-Adhoc-Capability` reichen allein niemals aus.
- **Unabhängiger Schreibschalter:** `REPORTS_WRITER_ENABLED=1` schaltet
  dauerhafte Schreibzugriffe getrennt frei (Vorgabe: aus).

## Umgebungsvariablen

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `REPORTS_ENABLED` | Nein | `1` aktiviert Zugriffsschutz und Auth-Endpunkte unter `/api/reports/auth/`. Vorgabe: aus. |
| `REPORTS_WRITER_ENABLED` | Nein | `1` erlaubt Schreiboperationen nach Besitzerprüfung. Vorgabe: aus. |
| `REPORTS_ALLOWED_HOSTS` | Für Lesezugriff ohne OIDC | Kommagetrennte Positivliste exakter `host[:port]`-Einträge (keine Wildcards). |
| `REPORTS_OIDC_ISSUER` | Für Besitzer-Login | Exakte HTTPS-Issuer-URL (z. B. Google OIDC), ohne Query, Fragment oder Userinfo. |
| `REPORTS_OIDC_OWNER_SUBJECT` | Für Besitzer-Login | Exaktes `sub` des Besitzers; kein E-Mail-Fallback. |
| `REPORTS_OIDC_CLIENT_ID` | Für Besitzer-Login | OIDC-Client-ID. |
| `REPORTS_OIDC_CLIENT_SECRET` | Für Besitzer-Login | OIDC-Client-Secret (nur serverseitig). |
| `REPORTS_OIDC_ORIGIN` | Für Besitzer-Login | Privater HTTPS-Origin (z. B. `https://depot.example.ts.net`). Daraus wird `redirect_uri` fest abgeleitet und in `allowed_hosts` aufgenommen. |
| `REPORTS_OIDC_METADATA_URL` | Nein | Optionale Discovery-URL (muss HTTPS und denselben Origin wie der Issuer haben). |
| `REPORTS_OIDC_CALLBACK_PATH` | Nein | Vorgabe `/api/reports/auth/callback` (muss unter `/api/reports/` liegen). |
| `REPORTS_DIR` | Für Archivierung | Absolutes privates Verzeichnis für `analysis_reports.sqlite3` (nur aktiv bei `REPORTS_ENABLED=1` und `REPORTS_WRITER_ENABLED=1`). |

Fehlende oder unvollständige OIDC-Einstellungen sperren nur Schreibzugriffe
(`503`), ohne private Lesezugriffe über `REPORTS_ALLOWED_HOSTS` abzuschwächen.
Die eigentliche HTTPS-Terminierung ohne Proxy-Weiterleitungs-Header sowie die
Pflege realer Zugangsdaten sind separate Betreiberaufgaben.

## Prüfungsreihenfolge (`require_owner`)

1. **Netzgrenze und Host (`403`):** Direkte Peer-Adresse in `PRIVATE_NETWORKS`,
   keiner der Weiterleitungs-Header (`Forwarded`, `X-Forwarded-For`,
   `X-Real-IP`, `X-Forwarded-Host`, `X-Forwarded-Proto`,
   `X-Original-Forwarded-For`, `CF-Connecting-IP`, `True-Client-IP`, `Via`) und
   genau ein erlaubter `Host`-Header — vor jedem Routing, Body-Lesen oder
   Nachschlagen.
2. **Besitzerkonfiguration (`503`):** Vollständige, gültige OIDC-Einstellung.
3. **Sitzung und Ansprüche (`401`/`403`):** Eindeutiges Cookie
   `__Host-depot_reports_session`, serverseitiger Eintrag im begrenzten
   `ReportSessionStore` und erneute Prüfung über `owner_claims.owner_is_authorized`
   gegen den aktuellen Zeitstempel (`iss`, `sub`, `aud`, `azp`, `iat`, `exp`).
4. **Same-Origin und CSRF (`403`):** Bei `POST`, `PUT`, `PATCH`, `DELETE` genau
   ein exakt passender `Origin`-Header und genau ein passender
   `X-Report-CSRF`-Header (`hmac.compare_digest`).
5. **Schreibschalter (`503`):** Bei `require_writer=True` muss
   `REPORTS_WRITER_ENABLED=1` gesetzt sein.

## OIDC-Fluss, Cookies und Antwort-Header

- **Authlib mit PKCE S256:** `/api/reports/auth/login` erzeugt eine frische
  serverseitige Transaktion (10 Min. Gültigkeit) mit `state`, `nonce` und PKCE
  S256 (Scope `openid`, `trust_env=False`).
- **Callback-Prüfung:** Der Callback verbraucht den ausstehenden Zustand atomar
  (kein Replay), prüft `issuer`, HTTPS-Endpunkte und lässt nur asymmetrische
  Signaturalgorithmen (`RS*`, `ES*`, `PS*`) zu. `id_token`-Zeitstempel werden
  mit `leeway=0` geprüft. Nicht-Besitzer erhalten `403`, ungültige oder
  abgelaufene Callbacks `401` — jeweils ohne Sitzungsanlage.
- **Sitzung und Cookie:** Bei Erfolg wird eine neue Sitzungs-ID rotiert und nur
  mit minimalen Identitätsansprüchen (ohne Provider-Tokens) auf dem Server
  gespeichert (maximal 8 Stunden bzw. Token-`exp`, höchstens 128 Einträge). Das
  Cookie trägt `Secure; HttpOnly; SameSite=Lax; Path=/` ohne `Domain`.
- **Abmeldung:** `POST /api/reports/auth/logout` prüft `Origin` und (bei aktiver
  Sitzung) `X-Report-CSRF`, löscht den serverseitigen Eintrag sofort und
  entfernt das Cookie. Auch bei abgeschaltetem Schreiber nutzbar.
- **Caching und Schutz-Header:** Jede Antwort unter `/api/reports` — auch
  Fehler, `403` und unerwartete `500` — erhält `Cache-Control: private, no-store`,
  `Referrer-Policy: no-referrer` und `X-Content-Type-Options: nosniff`, ohne
  `ETag`/`304`. `/api/adhoc/` behält `Cache-Control: no-store`.

## Serverseitige Archivierungsgenehmigung

Ist `REPORTS_ENABLED=1` aktiv, verlangt `POST /api/adhoc/requests` für
`kind="assessment"` zusätzlich zur bestehenden Einzel-Zustimmung (`consent=true`)
die geprüfte Besitzer-Sitzung (mit `Origin`, `X-Report-CSRF` und aktivem
Schreiber) sowie — sofern `archive` nicht ausdrücklich `false` ist — die
Bestätigung des Archivierungshinweises (`archival_notice=true`).

Die Berechtigung wird serverseitig über `archival/<job-id>.json` im privaten
Ad-hoc-Verzeichnis an Job-ID, Session-Hash, Ticker, `facts_id`, Hinweisversion
und den domänengetrennten Besitzer-Hash (`owner_ref`) gebunden — niemals aus
Client-Feldern wie `owner_id` oder `isin`. Die Datei wird vor
`requests/<job-id>.json` geschrieben und nach 24 Stunden gemeinsam mit dem Job
bereinigt.

## Automatische Archivierung und DCF-Revisionen

- **Nachverarbeitung ohne Web-Stack:** `analysis_report_capture.py` überführt
  abgeschlossene, genehmigte Einschätzungen außerhalb von `llm.lock` in den
  v1-Vertrag und speichert Bericht, Watchlist-Intent und R2-Auftrag transaktional
  in `analysis_reports.sqlite3`. Das Modell wird für Wiederholungsversuche nie
  erneut gestartet.
- **Begrenzte Wiederherstellung:** `backend adhoc` führt
  `recover_unarchived_assessments` vor `run_facts` (und damit vor `cleanup()`)
  aus. Bei Speicherfehlern bleibt der vorläufige Stand unter `done` bis zum
  regulären 24-Stunden-Ablauf erhalten; `archive_status/<job-id>.json` meldet
  den getrennten Zustand `unsaved` (höchstens 5 Versuche bei vorübergehenden
  Fehlern) und legt keinen Sheet-Schreibauftrag an. Nach expliziter Löschung
  verhindert `deleted_replay` eine Wiederherstellung.
- **Szenarien-Anbindung:** Für genehmigte Aufträge verlangt
  `POST /api/adhoc/requests/{id}/scenarios` bei aktiviertem `REPORTS_ENABLED=1`
  sowohl die Besitzer-Sitzung (inklusive passendem `owner_ref`, `Origin`,
  `X-Report-CSRF` und `REPORTS_WRITER_ENABLED=1`) als auch den ursprünglichen
  `X-Adhoc-Capability`-Header. Es speichert ausschließlich abgeleitete Werte,
  Sicherheitsmargen (soweit verfügbar), Einheiten, Herkunft und Stichtag als
  DCF-Revision mit neuem R2-Auftrag — ohne Watchlist-Änderung. Blockierte
  Bewertungen, identische Wiederholungen, fremde Fähigkeiten und gelöschte
  Berichte legen keine Revision an.
- **Rückfall/Recovery:** `archive_status/` enthält keinen Berichtsinhalt und
  verfällt nach 24 Stunden zusammen mit dem Job. Bestehende Berichte bleiben
  von der Bereinigung unberührt; bei Schema- oder Datenbankproblemen gilt die
  Offline-Sicherung bzw. R2-Wiederherstellung aus
  [`docs/ANALYSIS_REPORT_STORE.md`](ANALYSIS_REPORT_STORE.md).
