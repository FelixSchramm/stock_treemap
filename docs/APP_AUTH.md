# Identitätsvertrag für Web-Produkte

Der Server übergibt `parse_identity_config()` seine Einstellungen. Fehlt
`APP_AUTH_MODE` und sind keine `APP_AUTH_*`-Werte gesetzt, bleibt der bisherige
Einstieg aktiv. `private` wählt den privaten Betrieb explizit und weist
Produkteinstellungen zurück. `demo` verwirft die Produkteinstellungen und
benötigt keine Zugangsdaten. Ein unbekannter Modus oder eine unvollständige
Hosted-Konfiguration führt zu einem Konfigurationsfehler.

Für `APP_AUTH_MODE=hosted` sind folgende Servereinstellungen erforderlich.

| Einstellung | Wert |
| --- | --- |
| `APP_AUTH_PRODUCT_KEY` | Eindeutiger Schlüssel je Produkt. Er beginnt mit einem ASCII-Kleinbuchstaben und enthält bis zu 63 Kleinbuchstaben, Ziffern und Bindestriche insgesamt. |
| `APP_AUTH_PROVIDER_PROJECT` | Eigenes Projekt beim Identitätsanbieter für jedes Produkt. |
| `APP_AUTH_ORIGIN` | HTTPS-Origin mit DNS-Namen (keine IP-Adresse) genau in der Schreibweise des Browsers, ohne Schrägstrich am Ende. Standardport 443 entfällt. |
| `APP_AUTH_DISPLAY_NAME` | Anzeigename des Produkts. |
| `APP_AUTH_LOGO`, `APP_AUTH_THEME` | Lokaler Dateiname unter `web/static/icons/` (`.svg`, `.png` oder `.webp`) und Gestaltung `light` oder `dark`. Bei unbekannten Werten greift das gebündelte Symbol beziehungsweise die dunkle Gestaltung. |

`HostedProductSettings.browser` ist für die Ausgabe an den Browser vorgesehen.
Der Server behält die konfigurierte Origin und den aus dem Produktschlüssel
abgeleiteten Cookie-Namen. Zugangsdaten des Providers und eine etwaige
Besitzerbindung verwalten Provider-Adapter und Web-Host separat.

`SessionOperations` bindet einen Provider-Adapter an genau ein Produkt und
Projekt. Der Adapter prüft das Provider-Token beim Sitzungstausch und liefert
nach einer erfolgreichen Sitzungsprüfung Aussteller, Subjekt, Produkt und
E-Mail-Verifikationsstatus. Der Web-Host entscheidet anhand der verifizierten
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
Projekt. Ohne diese Einstellung erhalten verifizierte Konten Mitgliederrechte.
`create_app(source, app_auth=...)` wählt den Hosted-Einstieg. Mit `source=None`
steht er auch ohne Depotdaten zur Verfügung. Der bisherige HTTP-CLI-Einstieg
weist `APP_AUTH_MODE=hosted` ab. Der direkte Privatbetrieb und die Demo sind
über ihre bisherigen Einstiege verfügbar.

Öffentlich sind `GET /`, die einzeln freigegebenen Dateien der Anmeldeseite
und die unten aufgeführten Sitzungsrouten. Die Startseite lädt keine Depotdaten.
Alle weiteren Pfade verlangen eine verifizierte Besitzeranmeldung, auch
`/dashboard`, Downloads und neue Routen. Es gilt HTTP 401 ohne gültige Sitzung
und HTTP 403 für Mitglieder. Nur `GET /dashboard` leitet in beiden Fällen mit
HTTP 303 auf `/` um, damit eine eingefügte oder gemerkte Adresse bei der
Anmeldung oder im eigenen Bereich endet. Der Browser behält dabei das
URL-Fragment. Dieselbe Anmeldung liefert über `require_owner`
den verifizierten Besitzerkontext für weitere serverseitige Regeln.

Hosted-Antworten tragen `Cache-Control: private, no-store`. Bedingte
Leseanfragen liefern nach erfolgreicher Prüfung eine frische Antwort. Für
einen Schreibaufruf fragt das Hosted-Dashboard den aktuellen CSRF-Nachweis
über `GET /api/auth/session` ab und sendet ihn als `X-CSRF-Token` mit. Für
temporäre Ad-hoc-Aufträge bleibt `X-Adhoc-Capability` erforderlich. Hosted
bindet den Schlüssel zusätzlich an die verifizierte Konto-ID. Bei einem
Wechsel der Besitzerbindung bleiben frühere Aufträge dem bisherigen Konto
zugeordnet.

| Route | Vertrag |
| --- | --- |
| `GET /api/auth/session` | Liefert `authenticated`, `owner` und `csrf_token` für den aktuellen Browser. Bei anonymen Aufrufen richtet der Server bei Bedarf einen zehn Minuten gültigen CSRF-Bootstrap ein. |
| `POST /api/auth/session` | Tauscht ein JSON-Objekt mit genau einem Feld `id_token` gegen eine Sitzung ein. Die Antwort hat dieselben Felder wie GET. Bei Erfolg ersetzt der Server Cookie und CSRF-Wert. |
| `POST /api/auth/logout` | Antwortet mit 204 und löscht die lokale Sitzung und beide Cookies. Die CSRF-Prüfung funktioniert auch bei abgelaufener Sitzung. |

Die API verlangt HTTPS und exakt den Host der konfigurierten Origin. Mutationen
erfordern zusätzlich eine direkte private Verbindung, den exakten `Origin`-Header
und den aktuellen `X-CSRF-Token`. Der ASGI-Server muss die echte Gegenstelle
weitergeben. Bei Uvicorn ist dazu `proxy_headers=False` erforderlich.
`require_user` und `require_owner` prüfen vor
geschützten Aktionen erneut die Provider-Sitzung auf Gültigkeit und Widerruf.
Browser-Cookies sind hostgebunden und haben `Secure`, `HttpOnly`, `SameSite=Lax`
und `Path=/`. Alle Auth-Antworten tragen `Cache-Control: private, no-store`.
[OWASP-Leitfaden zu CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)
[MDN-Referenz zu Cookie-Attributen](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie)

Der Server hält die Sitzung bis zu acht Stunden im Speicher eines einzelnen
Prozesses. Ein Neustart erfordert eine neue Anmeldung. Die lokale Abmeldung
beendet diese Browsersitzung. Abgewiesene Provider-Prüfungen beim Tausch ergeben
eine allgemeine 401-Antwort, ein Fehler der Kontozuordnung eine allgemeine
503-Antwort.

## Öffentliche Anmeldeseite

`APP_AUTH_FIREBASE_API_KEY` enthält den öffentlichen Schlüssel der Firebase-Web-App.
Der Browser verwendet die Projekt-ID aus `APP_AUTH_PROVIDER_PROJECT` und die
Standarddomain `<Projekt>.firebaseapp.com`. Bei fehlendem Web-Schlüssel bleiben
die Anmeldeaktionen deaktiviert. Mit `APP_AUTH_INTRO` und
`APP_AUTH_SIGN_IN_LABEL` kann der Host den deutschen Einführungstext und die
Beschriftung der E-Mail-Anmeldung überschreiben.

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
  Mitgliedskonto an.

Die Links in den E-Mails öffnen die von Firebase gehosteten Aktionsseiten. Deren
Weiter-Link führt auf `APP_AUTH_ORIGIN` mit abschließendem Schrägstrich. Ist ein
Link abgelaufen, fordert man ihn auf der Anmeldeseite neu an.

Im Firebase-Projekt ist vor dem Betrieb einzustellen:

- Die Anmeldemethoden E-Mail/Passwort und Google aktivieren.
- Den Hostnamen aus `APP_AUTH_ORIGIN` als autorisierte Domain eintragen. Sonst
  lehnt Firebase den Versand ab
  ([Weiter-Links](https://firebase.google.com/docs/auth/web/passing-state-in-email-actions)).
- Den [Schutz vor E-Mail-Aufzählung](https://docs.cloud.google.com/identity-platform/docs/admin/email-enumeration-protection)
  eingeschaltet lassen. Die Registrierung meldet eine vergebene Adresse trotzdem
  an den Browser; die Seite formuliert dazu neutral.
- Die [Kontoverknüpfung](https://firebase.google.com/docs/auth/users) bewusst
  wählen. Die App verknüpft selbst nie Konten und ordnet nach Produkt,
  Aussteller und Subjekt zu. Mit der Voreinstellung „ein Konto je
  E-Mail-Adresse“ kann Firebase jedoch eine Google-Anmeldung mit dem bestehenden
  Konto derselben Adresse zusammenführen, wenn Google für die Adresse maßgeblich
  ist (etwa `@gmail.com`). Ein unbestätigtes Passwort wird dabei ersetzt. Die
  Alternative „mehrere Konten je E-Mail-Adresse“ liefert laut Firebase bei
  Google-Anmeldungen keine E-Mail-Adresse. Die App verlangt eine bestätigte
  Adresse, deshalb vor einem Wechsel mit einem Testprojekt prüfen.

### Persönlicher Bereich und Abmelden

Ein Mitglied und ein Besitzer ohne Depot sehen „Mein Bereich“: den Hinweis, dass
zum Konto noch kein Depot gehört, und die Abmeldung. Ein privates URL-Fragment
wird dort aus der Adresse entfernt. Kurse, Warteschlange, Berichte und Uploads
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
E-Mail-Verifikation vor dem Öffnen der Datenbank. Die Datenbank speichert nur
das Tupel und die interne ID. Die Registrierung vergibt keine Rechte und
ordnet kein Depot zu. Die Besitzerbindung liegt beim Host.

Der Host reserviert ein eigenes absolutes Verzeichnis in einem
dienstkontrollierten Elternverzeichnis. Der Adapter legt das Verzeichnis mit
`0700` und `identity.sqlite3` mit `0600` an. Unter `forbidden_roots` übergibt
der Host die absoluten Pfade seiner statischen Dateien, Snapshot-Ausgaben,
Master-, Ad-hoc- und Berichtsspeicher. Das gilt auch für noch nicht angelegte
Verzeichnisse. Die Identitätsdatenbank gehört weder in einen Snapshot noch in
eine öffentlich ausgelieferte Dateistruktur.

### Schema und Wiederherstellung

Version 1 ist das erste Schema. Der Schritt von Version 0 ist nur bei einer
leeren, unmarkierten Datenbank zulässig. Schema, Versionsmarkierung und erste
Zuordnung werden gemeinsam bestätigt. Bestehende Zuordnungen bleiben bei
weiteren Anmeldungen erhalten. Die Initialisierung enthält keine Lösch- oder
Umbauoperationen. `tests/test_identity_store.py` prüft sie in temporären
SQLite-Dateien, einschließlich Integritätsregeln und abgebrochenem Commit.

Bei einem Speicherfehler wird die Transaktion zurückgerollt. Nach Behebung der
Ursache kann der Host die Anmeldung erneut durchführen. Bei einem unbekannten
Schema den Zugriff gesperrt lassen und die Datei sichern. Eine kompatible
Programmversion verwenden oder eine konsistente SQLite-Sicherung wiederherstellen.
Dafür die SQLite-Backup-Funktion nutzen oder die Datenbank bei gestopptem
Dienst sichern. Versionsnummer und Schema nicht von Hand zurücksetzen.
Löschen oder Ersetzen durch eine leere Datei verliert die bisherigen Konto-IDs
und kann Verweise auf Arbeitsbereiche unbrauchbar machen.

## Nachweis der Trennung

`tests/test_web_isolation.py` prüft die Trennung offline über `create_app` mit
zwei synthetischen Produkten (Stock Tree mit Besitzer und Demodaten, eine
Bibliothek ohne beides), einem Besitzer und zwei gewöhnlichen Konten. Beide
Produkte teilen sich ein synthetisches SDK, das auch fremde Token annimmt.
Damit ist die Prüfung der App selbst nachgewiesen.

| Frage | Nachweis |
| --- | --- |
| Konten, Sitzungen und Gestaltung je Produkt | Gleiche Adresse und gleiches Subjekt ergeben getrennte Konto-IDs. Fremde Sitzungswerte und Token werden abgewiesen, Token vor der Kontoanlage. |
| Zugriff je Sitzungszustand | Anonym, unbestätigt, abgelaufen und widerrufen ergeben 401, ein Mitglied 403, jeweils ohne Ladezugriff. `GET /dashboard` leitet stattdessen mit 303 um. |
| Kontowechsel | Verzögerte Anfrage, altes Cookie, Ad-hoc-Schlüssel und bedingte Anfragen liefern nichts vom Vorgänger, auch im Offline-Chromium. Token, Cookie-Werte, CSRF-Nachweise und Ad-hoc-Schlüssel stehen weder in Protokollen noch in HTML, Snapshot oder Web-Speicher des Browsers. |
| Fehlende Einstellungen oder Zugangsdaten | Kein Rückfall in den Privatbetrieb. Demo und direkter Privatbetrieb laufen ohne Admin SDK. |

Die Browser-Prüfung braucht `chromium` im `PATH` und wird sonst übersprungen.
Nicht geprüft sind echtes Firebase (Tokenprüfung, Widerruf, Aktionsseiten), der
Zurück-Vorwärts-Speicher eines Browsers (die Rückkehr wird als Ereignis
nachgestellt) und mehr als ein Serverprozess.

### Verbleibende Kopplung an Stock Tree

Für die Trennung braucht ein zweites Produkt eigene Einstellungen und einen
eigenen Kontospeicher. Die Seite aus `web/public_login.py` gehört zum Host: Ihr
Text für „Mein Bereich“ und der voreingestellte Einführungstext sprechen vom
Depot. Ein anderes Produkt liefert dafür eine eigene Seite. Die Browser-Module
unter `js/auth/` nutzen den API-Client des Hosts (`js/api.js`), und die
Sitzungsschicht liegt in `web/app_auth.py`.
