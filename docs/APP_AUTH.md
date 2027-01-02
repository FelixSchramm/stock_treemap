# Identitätsvertrag für Web-Produkte

Der Server übergibt `parse_identity_config()` seine Einstellungen. Fehlt
`APP_AUTH_MODE` und sind keine `APP_AUTH_*`-Werte gesetzt, bleibt der bisherige
Einstieg aktiv. `private` wählt den privaten Betrieb explizit und weist
Produkteinstellungen zurück. `demo` verwirft die Produkteinstellungen und
benötigt keine Zugangsdaten. Ein unbekannter Modus oder eine unvollständige
Hosted-Konfiguration führt zu einem Konfigurationsfehler.

Für `APP_AUTH_MODE=hosted` nennt [Anmeldung einrichten, betreiben und
zurückbauen](APP_AUTH_SETUP.md#einstellungen) alle Einstellungen, den Start,
die Betreiberschritte und den Rückbau.

`HostedProductSettings.browser` ist für die Ausgabe an den Browser vorgesehen.
Der Server behält die konfigurierte Origin und den aus dem Produktschlüssel
abgeleiteten Cookie-Namen. Zugangsdaten des Providers und eine etwaige
Besitzerbindung verwalten Provider-Adapter und Web-Host separat.

`SessionOperations` bindet einen Provider-Adapter an genau ein Produkt und
Projekt. Der Adapter prüft das Provider-Token beim Sitzungstausch und liefert
nach einer erfolgreichen Sitzungsprüfung Aussteller, Subjekt, Produkt und
E-Mail-Verifikationsstatus, dazu Name und E-Mail-Adresse, soweit der Provider sie
nennt. Beide sind vom Kontoinhaber gewählter Anzeigetext ohne Steuerzeichen,
höchstens 320 Zeichen lang, und gehen in keine Zugriffsentscheidung ein. Der
Web-Host entscheidet anhand der verifizierten
Identität über Rollen und Datenzugriff und entfernt beim lokalen Abmelden
das Sitzungscookie.

## Firebase-Sitzungen

`FirebaseSessions` nutzt das optionale Extra `firebase-auth` (`uv sync --locked
--extra firebase-auth`). Der Adapter lädt das Admin SDK erst beim Sitzungstausch
oder bei der Prüfung eines Sitzungscookies. Für die Serveranmeldung verwendet er
Application Default Credentials und übergibt die Projekt-ID ausdrücklich an das
SDK. Jedes Produkt braucht ein eigenes Firebase-Projekt. Die SDK-Option für den
Auth-Emulator wird im Hosted-Betrieb abgewiesen. Die App verwendet ausschließlich
Firebase Authentication.

Beim Tausch muss die Anmeldung über Google oder E-Mail/Passwort erfolgt sein,
die E-Mail-Adresse muss bestätigt sein und die Anmeldung darf standardmäßig
höchstens fünf Minuten zurückliegen. Firebase stellt das Cookie standardmäßig
für acht Stunden aus. Beide Fristen lassen sich beim Erzeugen des Adapters
setzen. Der Adapter lässt beide Tokenarten vom SDK auf Widerruf, gesperrte Konten
und Gültigkeit prüfen und bindet sie an das konfigurierte Projekt. Für die
Kontozuordnung liefert er bei Sitzungscookies den kanonischen Firebase-Aussteller
des Projekts und die Benutzer-ID. Der Web-Host muss die E-Mail-Verifikation vor
der Freigabe privater Daten berücksichtigen.

Bei fehlenden Zugangsdaten, Providerfehlern oder ungültigen Werten verweigert
der Adapter die Operation ohne Ausgabe von Token, Kennungen oder Fehlerdetails.
Die Vertragstests verwenden synthetische SDK-Antworten. [Firebase-Dokumentation zu Sitzungscookies](https://firebase.google.com/docs/auth/admin/manage-cookies)

## FastAPI-Sitzungs-API

Ein HTTPS-ASGI-Host übergibt die geparsten Hosted-Produkteinstellungen,
`FirebaseSessions` und die private Kontozuordnung an `AppAuth`. Der Web-Host
leitet den kanonischen Aussteller `https://securetoken.google.com/<Projekt>`
aus dem konfigurierten Provider-Projekt ab. Die optionale
`owner_subject`-Einstellung benennt das Besitzersubjekt in genau diesem
Projekt. Jedes andere verifizierte Konto braucht die
[Freigabe durch den Besitzer](#freigabe-neuer-konten); ohne diese Einstellung
kann niemand freigeben.
`create_app(source, app_auth=...)` wählt den Hosted-Einstieg. Mit `source=None`
steht er auch ohne Depotdaten zur Verfügung. Der bisherige HTTP-CLI-Einstieg weist `APP_AUTH_MODE=hosted` ab; der
Nur-Besitzer-Einstieg `python -m portfolio_dashboard.web.hosted` (#505) setzt
`owner_only=True` (Standard `False`), verlangt `HOST_OWNER_SUBJECT`, weist jedes
andere verifizierte Konto vor dem Anlegen eines Kontoeintrags oder einer Sitzung
mit 403 ab, blendet „Konto erstellen“ aus und registriert weder `/accounts` noch
`/api/accounts`. Der direkte Privatbetrieb und die Demo sind über ihre
bisherigen Einstiege verfügbar.

Öffentlich sind `GET /`, die einzeln freigegebenen Dateien der Anmeldeseite
und die unten aufgeführten Sitzungsrouten. Die Startseite lädt keine Depotdaten.
Alle weiteren Pfade verlangen eine verifizierte Besitzeranmeldung, auch
`/dashboard`, Downloads und neue Routen. Es gilt HTTP 401 ohne gültige Sitzung
und HTTP 403 für jedes andere Konto, auch für ein freigegebenes. Nur
`GET /dashboard` und `GET /accounts` leiten in beiden Fällen mit HTTP 303 auf `/`
um, damit eine eingefügte oder gemerkte Adresse bei der Anmeldung oder im eigenen
Bereich endet. Der Browser behält dabei das
URL-Fragment. Dieselbe Anmeldung liefert über `require_owner`
den verifizierten Besitzerkontext für weitere serverseitige Regeln.

Erfolgreiche Antworten (HTTP 200) für versionierte Dateien unter
`/assets/<version>/` tragen `Cache-Control: private, max-age=31536000, immutable`.
Diese Dateien enthalten ausschließlich öffentlich verfügbaren Projektcode und
statische Ressourcen. Der Browser darf sie ein Jahr speichern. Jeder Abruf
beim Server erfordert weiterhin eine gültige Besitzersitzung.

Für HTML (auch unter `/assets/`), APIs, unversionierte Dateien, Fehler,
Weiterleitungen und etwaige 304-Antworten gilt
`Cache-Control: private, no-store`. Hosted entfernt `ETag` und `Last-Modified`
und liefert bei bedingten Leseanfragen nach erfolgreicher Prüfung eine
frische Antwort. Der direkte Privatbetrieb behält seine ETag-Prüfung.

Die bestätigte Abmeldung und Antworten ohne gültige Sitzung bei der
Sitzungsabfrage oder beim Zugriff auf eine geschützte Route senden
`Clear-Site-Data: "cache"`. Damit kann der Browser den HTTP-Cache dieses
Ursprungs leeren.

Für einen Schreibaufruf fragt das Hosted-Dashboard den aktuellen CSRF-Nachweis
über `GET /api/auth/session` ab und sendet ihn als `X-CSRF-Token` mit. Für
temporäre Ad-hoc-Aufträge bleibt `X-Adhoc-Capability` erforderlich. Hosted
bindet den Schlüssel zusätzlich an die verifizierte Konto-ID. Bei einem
Wechsel der Besitzerbindung bleiben frühere Aufträge dem bisherigen Konto
zugeordnet.

| Route | Vertrag |
| --- | --- |
| `GET /api/auth/session` | Liefert `authenticated`, `owner`, `account_state` (`waiting`, `approved`, `rejected`, ohne Sitzung `null`) und `csrf_token` für den aktuellen Browser. Bei anonymen Aufrufen richtet der Server bei Bedarf einen zehn Minuten gültigen CSRF-Bootstrap ein. |
| `POST /api/auth/session` | Tauscht ein JSON-Objekt mit genau einem Feld `id_token` gegen eine Sitzung ein. Die Antwort hat dieselben Felder wie GET. Bei Erfolg ersetzt der Server Cookie und CSRF-Wert. Ein gesperrtes Konto erhält 423 und keine Sitzung. |
| `POST /api/auth/logout` | Antwortet mit 204 und löscht die lokale Sitzung und beide Cookies. Die CSRF-Prüfung funktioniert auch bei abgelaufener Sitzung. |
| `GET /api/accounts` | Nur Besitzer. Liefert unter `accounts` je Konto `id`, `name`, `email`, `created_at` (UTC) und `state`, neueste zuerst, ohne das Besitzerkonto. |
| `POST /api/accounts/{id}/{action}` | Nur Besitzer, mit `X-CSRF-Token`. `action` ist `approve`, `reject` oder `block`; Antwort 204. Unbekannte Konten und Aktionen sowie das eigene Konto ergeben 404. |

Die API verlangt HTTPS und exakt den Host der konfigurierten Origin. Mutationen
erfordern zusätzlich eine direkte private Verbindung, den exakten `Origin`-Header
und den aktuellen `X-CSRF-Token`. Der ASGI-Server muss die echte Gegenstelle
weitergeben. Bei Uvicorn ist dazu `proxy_headers=False` erforderlich.

Mit `APP_AUTH_TLS_PROXY=1` (nur für `python -m portfolio_dashboard.web.hosted`)
bleibt Uvicorn bei `proxy_headers=False`, `access_log=False` und `ws="none"`, weil
auch ein WebSocket-Aufbau Adresse und Abfrage protokollieren würde. Die App liest
die beiden Proxy-Header selbst:

- Das Schema gilt nur als HTTPS, wenn genau ein Header `X-Forwarded-Proto: https`
  vorliegt. Fehlt er oder gibt es `http`, mehrere Header oder eine Liste wie
  `https,http`, antwortet die API mit 403.
- Ohne private Gegenstelle sind genau drei Schreibaufrufe erlaubt:
  `POST /api/auth/session`, `POST /api/auth/logout` und `POST /api/dcf/preview`.
  Alle weiteren Schreibaufrufe werden auch von Loopback mit 403 abgewiesen.
- `Host`, `Origin`, CSRF-Nachweis, Cookie- und Besitzerprüfung bleiben unverändert.
  Proxy-Header geben niemals Identität oder Zugriff.
- Vor dem Lesen des Bodys und vor jedem Anbieteraufruf begrenzt der Prozess
  `POST /api/auth/session` im Speicher auf 10 Versuche je Minute und Client
  (letzter Eintrag von `X-Forwarded-For`, bei IPv6 dessen /64-Netz; nur dafür
  verwendet und nie protokolliert)
  sowie 60 Versuche je Minute insgesamt. Weitere Versuche erhalten 429 mit
  `Retry-After` und deutschem Hinweis; bestehende Sitzungen laufen weiter.
- Anonyme CSRF-Bootstraps sind signierte, zehn Minuten gültige Werte ohne
  serverseitigen Zustand vor der Anmeldung, sodass anonyme Abrufe von
  `GET /api/auth/session` den Besitzer nicht aussperren können.

`require_user` und `require_owner` prüfen vor
geschützten Aktionen erneut die Provider-Sitzung auf Gültigkeit und Widerruf
sowie den Freigabestand des Kontos.
Browser-Cookies sind hostgebunden und haben `Secure`, `HttpOnly`, `SameSite=Lax`
und `Path=/`. Alle Auth-Antworten tragen `Cache-Control: private, no-store`.
[OWASP-Leitfaden zu CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
[MDN-Referenz zu Cookie-Attributen](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)

Der Server hält die Sitzung bis zu acht Stunden im Speicher eines einzelnen
Prozesses. Ein Neustart erfordert eine neue Anmeldung. Die lokale Abmeldung
beendet diese Browsersitzung. Abgewiesene Provider-Prüfungen beim Tausch ergeben
eine allgemeine 401-Antwort, ein Fehler der Kontozuordnung eine allgemeine
503-Antwort.

Je Konto sind drei Sitzungen gleichzeitig möglich; die vierte Anmeldung beendet
die älteste Sitzung desselben Kontos. Insgesamt hält der Server höchstens 1024
Sitzungen und entfernt abgelaufene zuerst. Sind alle Plätze mit aktiven Sitzungen
belegt, erhält eine zusätzliche Anmeldung dieselbe allgemeine 503-Antwort. Nur der
Besitzer kommt dann noch hinein: Seine Anmeldung beendet die älteste Sitzung eines
anderen Kontos.

## Freigabe neuer Konten

Anmelden und ein Konto anlegen darf jeder, hinein lässt nur der Besitzer. Ein
bestätigtes neues Konto beginnt mit `waiting`.

| Stand | Anzeige | Wirkung |
| --- | --- | --- |
| `waiting` | wartet auf Freigabe | Anmeldung möglich, jede private Route antwortet mit 403. Die Seite zeigt die Warteseite. |
| `approved` | freigegeben | `require_user` lässt das Konto durch. Besitzerrouten bleiben gesperrt. |
| `rejected` | abgelehnt | Wie wartend, mit dem Hinweis „Nicht freigegeben“. |
| `blocked` | gesperrt | Offene Sitzungen enden sofort, die nächste Anfrage ist abgemeldet. Eine neue Anmeldung erhält 423. |

Der Besitzer kann jeden Stand wieder ändern. Eine Freigabe wirkt ab der nächsten
Anfrage derselben Sitzung; nach einer Sperre ist eine neue Anmeldung nötig. Der
Server liest den Stand bei jeder Anfrage neu. Lässt er sich nicht lesen, antwortet
er mit 503. Das Besitzerkonto braucht keine Freigabe.

Der Besitzer öffnet `/accounts` über „Konten“ in der Statusleiste des Dashboards,
ohne Depot über „Konten freigeben“ in „Mein Bereich“. Die Seite
(`web/account_admin.py`, `static/js/auth/accounts.js`) zeigt Name, E-Mail-Adresse,
Registrierungsdatum und Stand, keine Daten der Konten. Bei der Anmeldung per
E-Mail und Passwort kennt der Provider keinen Namen; dort steht „Ohne Namen“.
Beim Tabwechsel ist die Liste verdeckt und wird danach neu geladen; ohne
Besitzersitzung verlässt der Browser die Seite.

Ohne `app_auth` gibt es weder Seite noch Routen: Der private Tailnet-Betrieb
bleibt unverändert.

## Öffentliche Anmeldeseite

`APP_AUTH_FIREBASE_API_KEY` enthält den öffentlichen Schlüssel der Firebase-Web-App.
Der Browser verwendet die Projekt-ID aus `APP_AUTH_PROVIDER_PROJECT` und die
Standarddomain `<Projekt>.firebaseapp.com`. Bei fehlendem Web-Schlüssel bleiben
die Anmeldeaktionen deaktiviert. Mit `APP_AUTH_INTRO`,
`APP_AUTH_SIGN_IN_LABEL` und `APP_AUTH_EMPTY_AREA_TEXT` kann der Host den
deutschen Einführungstext, die Beschriftung der E-Mail-Anmeldung und den Text
des leeren persönlichen Bereichs überschreiben.

Der Browser lädt das modulare Firebase SDK erst für eine gewählte Aktion.
Er verwendet Google-Pop-ups oder E-Mail und Passwort, hält den SDK-Zustand im
Speicher und meldet das SDK nach dem Sitzungstausch ab. Das Token geht nur im
JSON-Body an die Sitzungs-API. Ein bestätigter Besitzer öffnet bei vorhandenem
Depot eine bekannte Ansicht aus dem lokalen URL-Fragment. Freie Unterpfade
werden auf den zugehörigen Bereich, unbekannte Ansichten auf Start zurückgeführt.
Queryparameter und externe Rücksprungziele werden verworfen. Jedes andere
bestätigte Konto bleibt auf der öffentlichen Seite (siehe „Persönlicher Bereich
und Abmelden“).
[Firebase-Dokumentation zur Web-Einrichtung](https://firebase.google.com/docs/web/setup)
[Google-Richtlinien zur Anmeldeschaltfläche](https://developers.google.com/identity/branding-guidelines)

Die Tests `test_public_login_in_chromium_at_supported_widths` und
`test_account_views_in_chromium_at_supported_widths` prüfen die Seite bei 390
und 1280 Pixeln mit abgefangenen Anfragen, auch per Tastatur. Playwright gehört
zu den Entwicklungsabhängigkeiten. Die Tests benötigen ein `chromium` im `PATH`
und werden sonst übersprungen. Die übrigen Vertragstests verwenden die
vorhandene Offline-JavaScript-Testumgebung. Alle Tests nutzen ein synthetisches
SDK; Versand und Aktionsseiten von Firebase sind nicht live geprüft.

### Registrierung, Bestätigung und Passwort

Die Seite wechselt ohne Adressänderung zwischen Anmeldung, Registrierung,
Bestätigung und Passwort-Zurücksetzen. Passwörter gehen nur an das Firebase
SDK, nie an die Produkt-API. Fehlertexte wählt die Seite nach dem Fehlercode;
Meldungen des Anbieters werden nicht angezeigt.

- **Konto erstellen:** Die Seite prüft Adresse, Mindestlänge (6 Zeichen) und
  Wiederholung, legt das Konto an und lässt Firebase die Bestätigungs-E-Mail
  senden. Verlangt das Projekt ein strengeres Passwort, erscheint ein Hinweis
  am Feld.
- **E-Mail bestätigen:** Ohne bestätigte Adresse gibt der Browser kein Token an
  die Sitzungs-API, auch nicht bei einer späteren Anmeldung. Je Seitenaufruf
  sind bis zu drei weitere E-Mails möglich. „Zur Anmeldung“ meldet das SDK ab;
  nach der Bestätigung folgt eine neue Anmeldung.
- **Passwort vergessen:** Bekannte, unbekannte und gesperrte Adressen erhalten
  dieselbe Rückmeldung. Nach Drosselung oder anderen Fehlern ist ein neuer
  Versuch möglich.
- **Google:** Auch die erste Google-Anmeldung mit bestätigter Adresse legt ein
  wartendes Konto an.

Die Links in den E-Mails öffnen die von Firebase gehosteten Aktionsseiten. Deren
Weiter-Link führt auf `APP_AUTH_ORIGIN` mit abschließendem Schrägstrich. Ist ein
Link abgelaufen, fordert man ihn auf der Anmeldeseite neu an.

Anmeldemethoden, autorisierte Domains, Vorlagen, Kontoverknüpfung und Grenzen des
Firebase-Projekts: [Firebase-Projekt vorbereiten](APP_AUTH_SETUP.md#firebase-projekt-vorbereiten).

### Persönlicher Bereich und Abmelden

Ein freigegebenes Mitglied und ein Besitzer ohne Depot sehen „Mein Bereich“: den
Text für den leeren Bereich (über `APP_AUTH_EMPTY_AREA_TEXT` konfigurierbar,
Standard: „Dein Bereich ist noch leer.“) und die Abmeldung. Ein wartendes
oder abgelehntes Konto sieht an derselben Stelle „Wartet auf Freigabe“
beziehungsweise „Nicht freigegeben“ mit „Status prüfen“ und „Abmelden“. Diese
Ansichten fragen nur die Sitzungs-API. Ein privates URL-Fragment wird dort aus der
Adresse entfernt. Kurse, Warteschlange, Berichte und Uploads
lädt diese Seite nicht.

Das Dashboard des Besitzers hat in der Statusleiste die Schaltfläche
„Abmelden“. Bei jedem Ende der Sitzung verwirft die Seite ihren Zustand: Der
API-Client leert den ETag-Cache und reicht weder offene noch neue Antworten
weiter, auch die Abfragen im Hintergrund enden. Ad-hoc-Schlüssel,
Import-Entwürfe und die Berichtssitzung werden gelöscht und die Seite wird
geleert. Danach lädt der Browser die öffentliche Seite neu. Helles oder dunkles
Design bleibt erhalten.

Die Sitzung wird erneut geprüft:

- Beim Wechsel des Tabs oder der App ist der Inhalt verdeckt, bis die Prüfung
  ihn bestätigt.
- Beim Zurück- und Vorblättern aus dem Browser-Speicher lädt die öffentliche
  Seite neu beziehungsweise prüft „Mein Bereich“ erneut.
- Lehnt der Server eine Anfrage mit 401 oder 403 ab, verdeckt das Dashboard den
  Inhalt sofort und fragt die Sitzung ab. Eine abgelaufene Sitzung fällt so
  spätestens mit der nächsten Statusabfrage nach 60 Sekunden auf.

Lässt sich der Besitzer nicht bestätigen, auch weil der Server nicht erreichbar
ist, verlässt der Browser das Dashboard. Zwei gleichzeitig sichtbare Fenster
erfahren von einer Abmeldung im anderen erst durch die nächste Abfrage.

Bestätigt der Server die Abmeldung nicht, sind die privaten Ansichten trotzdem
sofort geschlossen. Die Seite sagt, dass die Sitzung auf dem Server noch bis zu
acht Stunden gültig sein kann, und bietet „Erneut abmelden“ an. „Mein Bereich“
zeigt dann zugleich wieder die Anmeldung.

## Private Kontozuordnung

`AccountRepository.get_or_create()` liefert eine zufällige, dauerhafte Konto-ID
für das Tupel aus Produktschlüssel, kanonischem Aussteller und Subjekt.
Der Host übergibt ausschließlich das Ergebnis einer serverseitigen
Sitzungsprüfung. `SqliteAccountRepository` prüft Produkt, Aussteller und
E-Mail-Verifikation vor dem Öffnen der Datenbank. Die Datenbank speichert das
Tupel und die interne ID (`account_mapping`) und je Konto Freigabestand, Name,
E-Mail-Adresse und Zeitpunkt der ersten Anmeldung (`account_approval`). Name und
Adresse folgen der letzten Anmeldung. `state()`, `accounts()` und `set_state()`
gelten nur für Konten des konfigurierten Produkts und Ausstellers. Die
Registrierung vergibt keine Rechte und ordnet kein Depot zu. Die Besitzerbindung
liegt beim Host.

Der Host reserviert ein eigenes absolutes Verzeichnis in einem
dienstkontrollierten Elternverzeichnis. Der Adapter legt das Verzeichnis mit
`0700` und `identity.sqlite3` mit `0600` an. Unter `forbidden_roots` übergibt
der Host die absoluten Pfade seiner statischen Dateien, Snapshot-Ausgaben,
Master-, Ad-hoc- und Berichtsspeicher. Das gilt auch für noch nicht angelegte
Verzeichnisse. Die Identitätsdatenbank gehört weder in einen Snapshot noch in
eine öffentlich ausgelieferte Dateistruktur.

### Schema und Wiederherstellung

Aktuell ist Version 2. Der Schritt von Version 0 ist nur bei einer leeren,
unmarkierten Datenbank zulässig. Version 1 (nur `account_mapping`) erhält beim
ersten Zugriff die Tabelle `account_approval`; Konto-IDs bleiben gleich. Konten
ohne Eintrag darin gelten als wartend und erscheinen nach ihrer nächsten Anmeldung
in der Liste. Schema, Versionsmarkierung und erste Zuordnung werden gemeinsam
bestätigt. Weder Initialisierung noch Aktualisierung enthalten Lösch- oder
Umbauoperationen. Eine Programmversion mit Schema 1 weist Version 2 ab, deshalb
vor der Aktualisierung [sichern](APP_AUTH_SETUP.md#kontozuordnung-sichern). `tests/test_identity_store.py` prüft sie in temporären
SQLite-Dateien, einschließlich Integritätsregeln und abgebrochenem Commit.

Bei einem Speicherfehler wird die Transaktion zurückgerollt. Nach Behebung der
Ursache kann der Host die Anmeldung erneut durchführen. Bei einem unbekannten
Schema den Zugriff gesperrt lassen und die Datei sichern. Eine kompatible
Programmversion verwenden oder eine konsistente SQLite-Sicherung wiederherstellen.
Dafür die SQLite-Backup-Funktion nutzen oder die Datenbank bei gestopptem
Dienst sichern. Versionsnummer und Schema nicht von Hand zurücksetzen.
Löschen oder Ersetzen durch eine leere Datei verliert die bisherigen Konto-IDs
und kann Verweise auf Arbeitsbereiche unbrauchbar machen.

## Routentabelle (Hosted)

Diese Tabelle listet alle Routen von `python -m portfolio_dashboard.web.hosted`
(`owner_only=True`) mit `APP_AUTH_TLS_PROXY=1`. `tests/test_web_hosted.py` baut
die Liste aus `app.routes` nach und schlägt bei jeder nicht eingetragenen Route
fehl; `tests/test_web_isolation.py` prüft das Verhalten jeder Einstufung. Im direkten Privatmodus mit `AppAuth` gelten stattdessen die privaten
Netzregeln für Schreibaufrufe.

| Methode | Route | Einstufung | Hinweis |
| --- | --- | --- | --- |
| `GET` | `/` | öffentlich | Anmeldeseite ohne Depotdaten. |
| `GET` | `/health` | öffentlich | Liveness mit konstantem Text `ok`, unabhängig vom Snapshot-Speicher. |
| `GET` | `/static/tokens.css` | öffentlich | Farb- und Typografievariablen. |
| `GET` | `/static/app.css` | öffentlich | Basisstil der Seite. |
| `GET` | `/static/auth.css` | öffentlich | Stil der Anmeldung. |
| `GET` | `/static/fonts/GoogleSans-Medium.woff2` | öffentlich | Schriftdatei der Anmeldung. |
| `GET` | `/static/fonts/Questrial-Regular.woff2` | öffentlich | Schriftdatei der Anmeldung. |
| `GET` | `/static/icons/google-g.png` | öffentlich | Symbol der Google-Schaltfläche. |
| `GET` | `/static/icons/icon.svg` | öffentlich | Standardsymbol (oder konfiguriertes `APP_AUTH_LOGO`). |
| `GET` | `/static/js/api.js` | öffentlich | API-Client. |
| `GET` | `/static/js/auth/firebase.js` | öffentlich | Firebase-Web-Adapter. |
| `GET` | `/static/js/auth/login.js` | öffentlich | Ablauf der Anmeldung. |
| `GET` | `/static/js/auth/session.js` | öffentlich | Sitzungsstatus im Browser. |
| `GET` | `/static/js/landing.js` | öffentlich | Einstieg der Startseite. |
| `GET` | `/static/js/router.js` | öffentlich | Fragment-Navigation. |
| `GET` | `/api/auth/session` | öffentlich | Status oder anonymer CSRF-Bootstrap. |
| `POST` | `/api/auth/session` | öffentlich | Sitzungstausch mit CSRF, `Origin`, `Host` und Limit. |
| `POST` | `/api/auth/logout` | öffentlich | Lokale Abmeldung mit CSRF, `Origin` und `Host`. |
| `GET` | `/dashboard` | Besitzer lesen | 303 auf `/` ohne gültige Besitzersitzung. |
| `GET` | `/manifest.webmanifest` | Besitzer lesen | Web-App-Manifest. |
| `GET` | `/assets/{version}/{name:path}` | Besitzer lesen | Versionierte statische Dateien. |
| `GET` | `/static/{path:path}` | Besitzer lesen | Übrige Dateien unter `/static` (Mount). |
| `GET` | `/api/status` | Besitzer lesen | Snapshot-Stand und Datenalter. |
| `GET` | `/api/version` | Besitzer lesen | Code- und Asset-Version. |
| `GET` | `/api/handbook` | Besitzer lesen | Handbuchabschnitte. |
| `GET` | `/api/handbook/terms` | Besitzer lesen | Begriffserklärungen. |
| `GET` | `/api/handbook/images/{name}` | Besitzer lesen | Handbuchbilder. |
| `GET` | `/api/start` | Besitzer lesen | Startansicht. |
| `GET` | `/api/depot` | Besitzer lesen | Depotbestand. |
| `GET` | `/api/depot/performance` | Besitzer lesen | Depotrendite. |
| `GET` | `/api/depot/risk` | Besitzer lesen | Depotrisiko. |
| `GET` | `/api/watchlist` | Besitzer lesen | Watchlist. |
| `GET` | `/api/markets` | Besitzer lesen | Marktübersicht. |
| `GET` | `/api/markets/index/{name}` | Besitzer lesen | Indexdetail. |
| `GET` | `/api/valuation` | Besitzer lesen | Bewertungsübersicht. |
| `GET` | `/api/valuation/{identity:path}` | Besitzer lesen | Bewertungsdetail. |
| `GET` | `/api/companies` | Besitzer lesen | Unternehmensliste. |
| `GET` | `/api/analysis-help` | Besitzer lesen | Hilfe der Analysereiter. |
| `GET` | `/api/analysis/navigation` | Besitzer lesen | Navigation der Analysereiter. |
| `GET` | `/api/analysis/{key}` | Besitzer lesen | Unternehmensanalyse. |
| `GET` | `/api/requests` | Besitzer lesen | Verfügbarkeit von Aktualisierungsaufträgen. |
| `GET` | `/api/requests/{request_id}` | Besitzer lesen | Auftragsstatus. |
| `GET` | `/api/adhoc/requests/{request_id}` | Besitzer lesen | Status eines Ad-hoc-Auftrags. |
| `GET` | `/api/adhoc/requests/{request_id}/result` | Besitzer lesen | Ergebnis eines Ad-hoc-Auftrags. |
| `GET` | `/api/reports{path:path}` | Besitzer lesen | Berichte und Berichtsimport gibt es online nicht: 404. |
| `POST` | `/api/dcf/preview` | Besitzer schreiben | Ungespeicherte Vorschau mit CSRF, `Origin` und `Host`. |
| `POST` | `/api/assumptions/{identity:path}` | abgewiesen | 403 hinter dem TLS-Proxy. |
| `POST` | `/api/requests` | abgewiesen | 403 hinter dem TLS-Proxy. |
| `POST` | `/api/adhoc/requests` | abgewiesen | 403 hinter dem TLS-Proxy. |
| `POST` | `/api/adhoc/requests/{request_id}/valuation` | abgewiesen | 403 hinter dem TLS-Proxy. |
| `POST` | `/api/adhoc/requests/{request_id}/scenarios` | abgewiesen | 403 hinter dem TLS-Proxy. |
| `POST` | `/api/reports{path:path}` | abgewiesen | 403 hinter dem TLS-Proxy. |

Mit `owner_only=False` kommen zusätzlich `GET /accounts`,
`GET /static/js/auth/accounts.js`, `GET /static/js/dom.js` und
`GET /api/accounts` (Besitzer lesen; `/accounts` leitet mit 303 um) sowie
`POST /api/accounts/{account_id}/{action}` (direkt privat Besitzer schreiben,
hinter dem TLS-Proxy 403) hinzu.

## Nachweis der Trennung

`tests/test_web_isolation.py` prüft die Trennung offline über `create_app` mit
zwei synthetischen Produkten (Stock Tree mit Besitzer und Demodaten, eine
Bibliothek ohne beides), einem Besitzer und zwei gewöhnlichen Konten. Beide
Produkte teilen sich ein synthetisches SDK, das auch fremde Token annimmt.
Damit ist die Prüfung der App selbst nachgewiesen.

| Frage | Nachweis |
| --- | --- |
| Konten, Sitzungen und Gestaltung je Produkt | Gleiche Adresse und gleiches Subjekt ergeben getrennte Konto-IDs. Fremde Sitzungswerte und Token werden abgewiesen, Token vor der Kontoanlage. |
| Zugriff je Sitzungszustand | Anonym, unbestätigt, gesperrt, abgelaufen und widerrufen ergeben 401, wartende, freigegebene und abgelehnte Konten 403, jeweils ohne Ladezugriff. `GET /dashboard` und `GET /accounts` leiten stattdessen mit 303 um. |
| Kontowechsel | Verzögerte Anfrage, altes Cookie, Ad-hoc-Schlüssel und bedingte Anfragen liefern nichts vom Vorgänger, auch im Offline-Chromium. Token, Cookie-Werte, CSRF-Nachweise und Ad-hoc-Schlüssel stehen weder in Protokollen noch in HTML, Snapshot oder Web-Speicher des Browsers. |
| Fehlende Einstellungen oder Zugangsdaten | Kein Rückfall in den Privatbetrieb. Demo und direkter Privatbetrieb laufen ohne Admin SDK. |

Die Freigabe selbst prüfen `tests/test_web_auth.py`,
`tests/test_identity_store.py` und in zwei Offline-Browsern
`test_waiting_page_and_owner_decisions_in_chromium` bei 390 und 1280 Pixeln.

Die Browser-Prüfung braucht `chromium` im `PATH` und wird sonst übersprungen.
Nicht geprüft sind echtes Firebase (Tokenprüfung, Widerruf, Aktionsseiten), der
Zurück-Vorwärts-Speicher eines Browsers (die Rückkehr wird als Ereignis
nachgestellt) und mehr als ein Serverprozess.

### Verbleibende Kopplung an Stock Tree

Für die Trennung braucht ein zweites Produkt eigene Einstellungen und einen
eigenen Kontospeicher. Die Seite aus `web/public_login.py` gehört zum Host,
verwendet aber produktneutrale Standardtexte; Einführungstext, Beschriftung der
E-Mail-Anmeldung und Text für „Mein Bereich“ lassen sich über `APP_AUTH_INTRO`,
`APP_AUTH_SIGN_IN_LABEL` und `APP_AUTH_EMPTY_AREA_TEXT` setzen. Die
Browser-Module unter `js/auth/` nutzen den API-Client des Hosts (`js/api.js`),
und die Sitzungsschicht liegt in `web/app_auth.py`.
