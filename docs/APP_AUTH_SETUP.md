# Anmeldung einrichten, betreiben und zurückbauen

Diese Anleitung beschreibt den Hosted-Betrieb mit Anmeldung. Er ist ausgeschaltet, solange
`APP_AUTH_MODE` nicht `hosted` ist, und kein Teil der [bisherigen Web-App](WEB_APP.md) ohne Login.
Verhalten und Schnittstellen stehen im [Identitätsvertrag](APP_AUTH.md). Nichts davon ist mit echtem
Firebase geprüft; Projekt, Zugangsdaten und Veröffentlichung bleiben Betreiberaufgaben.

Die Arbeitsanweisung für Agenten, die dasselbe Muster in ein Produkt einbauen, liegt im Repository
unter [`skills/implement-app-auth/SKILL.md`](../skills/implement-app-auth/SKILL.md) (Englisch). Sie
wird nicht global installiert; man nennt dem Agenten diesen Pfad.

## Zuständigkeiten

| Wer | Entscheidet über |
|---|---|
| Anbieter (Firebase Authentication) | Konten, Passwörter, E-Mails, Adressbestätigung, Token, Sperren und Widerruf. Eine erfolgreiche Anmeldung gibt keine Rechte im Produkt. |
| Host (die Produkt-App) | Sitzung, öffentliche Routen, Netzgrenze, Besitzerzuordnung und jede Zugriffsprüfung. |
| Datenhoheit | Der Altbestand gehört allein dem ausdrücklich zugeordneten Besitzer. Jedes andere Konto wartet auf dessen [Freigabe](#konten-freigeben) und beginnt danach mit einem leeren Bereich. Die interne Konto-ID kennzeichnet ein Konto und gewährt nichts. |

Produkte teilen weder Anbieterprojekt noch Cookies, Sitzungen oder Konten. Es gibt kein SSO.

## Einstellungen

Der Server liest diese Einstellungen. „Im Browser“ heißt: Jeder Besucher kann den Wert sehen.
Ohne Pflichtwert startet der Hosted-Betrieb nicht.

| Einstellung | Pflicht | Im Browser | Bedeutung |
|---|---|---|---|
| `APP_AUTH_MODE` | Ja | Nein | `hosted` für diesen Betrieb. |
| `APP_AUTH_PRODUCT_KEY` | Ja | Ja, in den Cookie-Namen | Eindeutiger Schlüssel je Produkt: ein ASCII-Kleinbuchstabe, danach Kleinbuchstaben, Ziffern und Bindestriche, höchstens 63 Zeichen. |
| `APP_AUTH_PROVIDER_PROJECT` | Ja | Ja | Eigenes Firebase-Projekt je Produkt und Umgebung. |
| `APP_AUTH_ORIGIN` | Ja | Ja, als Rücksprungziel | Die eine erlaubte HTTPS-Origin mit DNS-Namen (keine IP-Adresse), genau wie der Browser sie schreibt: ohne Schrägstrich am Ende und ohne den Port 443. |
| `APP_AUTH_DISPLAY_NAME` | Ja | Ja | Anzeigename des Produkts. |
| `APP_AUTH_LOGO` | Ja | Ja | Dateiname unter `web/static/icons/` (`.svg`, `.png`, `.webp`); sonst das gebündelte Symbol. |
| `APP_AUTH_THEME` | Ja | Ja | `light` oder `dark`; sonst dunkel. |
| `APP_AUTH_FIREBASE_API_KEY` | Nein | Ja | Web-API-Schlüssel des Projekts. Ohne ihn sind die Anmeldeaktionen deaktiviert. |
| `APP_AUTH_INTRO` | Nein | Ja | Deutscher Einführungstext der Startseite. |
| `APP_AUTH_SIGN_IN_LABEL` | Nein | Ja | Beschriftung der E-Mail-Anmeldung. |
| `APP_AUTH_EMPTY_AREA_TEXT` | Nein | Ja | Deutscher Text für einen leeren persönlichen Bereich („Mein Bereich“). |
| `APP_AUTH_TLS_PROXY` | Nein | Nein | `1` hinter dem TLS-Proxy einer Hosting-Plattform (nur für `python -m portfolio_dashboard.web.hosted`); sonst aus (`0` oder leer). |
| `HOST_OWNER_SUBJECT` | Ja | Nein | Firebase-UID des einzigen erlaubten Besitzers für `python -m portfolio_dashboard.web.hosted`. |
| `HOST_IDENTITY_DIR` | Ja | Nein | Absolutes privates Verzeichnis für `identity.sqlite3` (darf bei jedem Neustart leer sein). |
| `PORTFOLIO_SNAPSHOT_DIR` | Alternativ | Nein | Lokales Snapshot-Verzeichnis. Entweder dies oder alle vier `R2_*`-Einstellungen setzen, nie beides. |
| `R2_ENDPOINT` | Alternativ | Nein | HTTPS-Endpunkt des S3-kompatiblen Speichers (ohne Zugangsdaten, Query oder Fragment). |
| `R2_BUCKET` | Alternativ | Nein | Name des privaten Buckets. |
| `R2_ACCESS_KEY_ID` | Alternativ | Nein | Nur-lesende Zugriffs-ID für `data/`. |
| `R2_SECRET_ACCESS_KEY` | Alternativ | Nein | Nur-lesender geheimer Schlüssel für `data/`. |

**Browser-Konfiguration** sind die Werte mit „Ja“. Der Web-API-Schlüssel ist kein Geheimnis, solange
er auf die Firebase-APIs beschränkt ist; er braucht `identitytoolkit.googleapis.com` und
`securetoken.googleapis.com`
([API-Schlüssel](https://firebase.google.com/docs/projects/api-keys)).

**Server-Zugangsdaten** erreichen nie den Browser, das Repository oder Protokolle:

- Application Default Credentials für das Admin SDK, bevorzugt ein an die Laufzeitumgebung
  angehängtes Dienstkonto. Außerhalb von Google Cloud sonst `GOOGLE_APPLICATION_CREDENTIALS` mit dem
  Pfad einer Schlüsseldatei (Modus `0600`, außerhalb des Repositorys). Firebase rät von solchen
  Schlüsseln ab: Mit einem abgeflossenen Dienstkontoschlüssel des Projekts lassen sich Token für
  beliebige Nutzer signieren ([Admin SDK einrichten](https://firebase.google.com/docs/admin/setup)).
- Die [Kontozuordnung](#kontozuordnung-sichern) und die Besitzerzuordnung.

## Firebase-Projekt vorbereiten

Betreiberaufgaben in der Firebase-Konsole, je Produkt und Umgebung:

- **Anmeldemethoden:** E-Mail/Passwort und Google aktivieren, sonst nichts, auch nicht die
  E-Mail-Link-Anmeldung. Die App nimmt nur Token der Anbieter `password` und `google.com` an
  ([Google-Anmeldung](https://firebase.google.com/docs/auth/web/google-signin)).
- **Erlaubte Origins:** Die App selbst erlaubt genau `APP_AUTH_ORIGIN`. In Firebase den Hostnamen
  daraus als autorisierte Domain eintragen, sonst lehnt Firebase den Mailversand ab
  ([Weiter-Links](https://firebase.google.com/docs/auth/web/passing-state-in-email-actions)). Die
  Anmeldung läuft über `<Projekt>.firebaseapp.com`. Voreingestellte, nicht benötigte Domains (etwa
  `localhost`) aus dem Produktivprojekt entfernen.
- **Vorlagen** unter Authentication > Templates: „Bestätigung der E-Mail-Adresse“ und „Passwort
  zurücksetzen“. Absendername, Antwortadresse und Betreff prüfen; den Text kann man laut Firebase bei
  der Passwort-Mail ändern. Die App fordert deutsche Mails an. Die Aktions-URL **nicht** auf die App
  umstellen: Sie hat keinen eigenen Handler, die Links müssen auf die Seiten von Firebase führen
  ([Vorlagen](https://support.google.com/firebase/answer/7000714)).
- **Schutz vor E-Mail-Aufzählung** eingeschaltet lassen
  ([Dokumentation](https://docs.cloud.google.com/identity-platform/docs/admin/email-enumeration-protection)).
  Die Registrierung meldet eine vergebene Adresse trotzdem an den Browser; die Seite formuliert dazu
  neutral.
- **[Kontoverknüpfung](https://firebase.google.com/docs/auth/users)** bewusst wählen. Die App
  verknüpft selbst nie Konten und ordnet nach Produkt, Aussteller und Subjekt zu. Mit der
  Voreinstellung „ein Konto je E-Mail-Adresse“ kann Firebase jedoch eine Google-Anmeldung mit dem
  bestehenden Konto derselben Adresse zusammenführen, wenn Google für die Adresse maßgeblich ist
  (etwa `@gmail.com`). Ein unbestätigtes Passwort wird dabei ersetzt. Die Alternative „mehrere Konten
  je E-Mail-Adresse“ liefert laut Firebase bei Google-Anmeldungen keine E-Mail-Adresse. Die App
  verlangt eine bestätigte Adresse, deshalb vor einem Wechsel mit einem Testprojekt prüfen.

## Grenzen und Kosten

Stand 01.01.2027. Firebase kann Grenzen ohne Ankündigung ändern, vor dem Betrieb nachsehen:
[Limits](https://firebase.google.com/docs/auth/limits),
[Preise](https://firebase.google.com/pricing),
[Identity-Platform-Preise](https://cloud.google.com/identity-platform/pricing).

| Grenze | Spark (ohne Zahlungsmittel) | Blaze |
|---|---|---|
| Bestätigungs-E-Mails pro Tag | 1.000 | 100.000 |
| Passwort-Zurücksetzen pro Tag | 150 | 10.000 |
| Neue Konten | 100 pro Stunde und IP-Adresse | 100 pro Stunde und IP-Adresse |

- Dieser Aufbau braucht die Umstellung auf „Identity Platform“ nicht. Mit ihr sind E-Mail und
  Google bis 50.000 monatlich aktive Nutzer kostenlos, darüber kostenpflichtig, und auf Spark gilt
  zusätzlich eine Grenze von 3.000 aktiven Nutzern pro Tag.
- SMS sind kostenpflichtig und werden nicht verwendet.
- Blaze verlangt ein Zahlungsmittel und kann Kosten erzeugen.

## Hosted starten

Der Befehl `python -m portfolio_dashboard.web` weist `hosted` weiterhin ab. Der eigene Einstieg
`python -m portfolio_dashboard.web.hosted` setzt `FirebaseSessions`, `SqliteAccountRepository`,
`AppAuth(..., owner_only=True)` und `create_app` zusammen und lässt ausschließlich das konfigurierte
Besitzerkonto hinein. Er verlangt `HOST_OWNER_SUBJECT`, `HOST_IDENTITY_DIR` und genau eine
Datenquelle: entweder `PORTFOLIO_SNAPSHOT_DIR` oder alle vier `R2_*`-Einstellungen (nur lesend
über `SnapshotSource.from_r2`). Er kann nie eine App ohne `app_auth` zurückgeben.

```sh
uv run --locked --extra firebase-auth python -m portfolio_dashboard.web.hosted \
  --host <private-Adresse> --port <Port-der-Origin> \
  --ssl-certfile <Zertifikat> --ssl-keyfile <Schlüssel>
```

Ohne `--host` und `--port` gelten `DEPOT_WEB_HOST` (Vorgabe `127.0.0.1`) und `DEPOT_WEB_PORT`
(Vorgabe `8505`). `--ssl-certfile` und `--ssl-keyfile` müssen gemeinsam angegeben werden.
Uvicorn läuft immer mit `proxy_headers=False` und `access_log=False`.

Fehlversuche bleiben geschlossen: Fehlende, ungültige oder widersprüchliche Pflichteinstellungen
beenden den Start mit einer deutschen Meldung, die den Namen der Einstellung nennt und nie ihren
Wert. Fehlende Zugangsdaten oder Anbieterfehler ergeben 401, ein anderes verifiziertes Konto erhält
403 ohne Kontoeintrag, Sitzungscookie oder Snapshot-Lesezugriff, Fehler der Kontozuordnung ergeben
503. Keiner führt in den Betrieb ohne Login. `FIREBASE_AUTH_EMULATOR_HOST` darf nicht gesetzt sein.

- **Nur direkte private Verbindungen (Standard):** Anmelden und jeder andere `POST` gelingt nur von
  Loopback oder aus dem Tailnet, ohne Weiterleitungs-Header. TLS endet dann in Uvicorn selbst. Ein
  TCP-Weiterleiter setzt keine solchen Header, sähe wie eine direkte Verbindung aus und darf deshalb
  nicht davorstehen. Eine private Adresse allein gibt keine Identität.
- **Hinter einem TLS-Proxy (`APP_AUTH_TLS_PROXY=1`):** Nur einschalten, wenn der Plattform-Proxy
  TLS beendet und der einzige Weg zum Prozess ist. Die App liest selbst genau einen
  `X-Forwarded-Proto: https`-Header und den letzten Eintrag von `X-Forwarded-For` (nur für das
  Anmeldelimit: 10 Versuche/Minute je Client, 60 insgesamt). Ohne private Gegenstelle sind nur
  `POST /api/auth/session`, `POST /api/auth/logout` und `POST /api/dcf/preview` erlaubt; alle
  übrigen Schreibaufrufe liefern 403. Siehe [Routentabelle](APP_AUTH.md#routentabelle-hosted).
- **Nur-Besitzer-Modus:** `python -m portfolio_dashboard.web.hosted` setzt `owner_only=True`.
  Die Anmeldeseite blendet „Konto erstellen“ aus, `/accounts` und `/api/accounts` werden nicht
  registriert (404 für den Besitzer, 401/403 für andere), und im Dashboard entfällt der Link
  „Konten“.
- **Verzeichnis der Kontozuordnung:** absoluter Pfad ohne symbolische Links, Elternverzeichnis
  vorhanden, nur für den Dienstbenutzer zugänglich. Es darf weder in Snapshot- oder Web-Verzeichnissen
  liegen noch sie enthalten, und kein Pfadteil heißt `static`, `public`, `snapshot`, `snapshots`,
  `demo_snapshot` oder endet auf `.snapshot`. Geprüft wird erst bei der ersten Anmeldung (503).
  Im Nur-Besitzer-Modus darf das Verzeichnis bei jedem Neustart leer sein: Der Besitzer erhält dann
  eine neue interne Konto-ID, von der nichts sonst abhängt.
- **Weitere Speicher:** Der Einstieg übergibt weder `requests` noch Ad-hoc- oder Berichtsspeicher,
  „Aktualisieren“ ist damit aus.
- **Ein Prozess:** Sitzungen liegen im Speicher. Ein Neustart meldet alle ab, mehrere Instanzen
  werden nicht unterstützt.

### Besitzer ausdrücklich zuordnen

`python -m portfolio_dashboard.web.hosted` startet nicht ohne `HOST_OWNER_SUBJECT`. Der Betreiber
liest in der Firebase-Konsole unter Authentication > Users die „User UID“ des Besitzerkontos, trägt
sie als `HOST_OWNER_SUBJECT` ein und startet den Einstieg. Die Zuordnung gilt nur mit passendem
Produkt, Projekt und bestätigter Adresse. Registrierung, Reihenfolge, Name oder E-Mail-Adresse
machen niemanden zum Besitzer. Wird das Konto gelöscht und neu angelegt, hat es eine neue UID. Das
Besitzerkonto braucht keine Freigabe; jedes andere Konto wird bereits beim Sitzungstausch mit 403
abgewiesen.

### Konten freigeben

Der Freigabeablauf ist in `python -m portfolio_dashboard.web.hosted` abgeschaltet (`owner_only=True`)
und greift nur bei einem späteren Mehrbenutzer-Host, der `AppAuth(..., owner_only=False)` ausdrücklich
so baut. Dort darf jeder ein Konto anlegen, hinein kommt es erst durch den Besitzer. Er meldet sich
an, öffnet „Konten“ in der Statusleiste (ohne Depot „Konten freigeben“ in „Mein Bereich“) und wählt
je Konto **Freigeben**, **Ablehnen** oder **Sperren**. Es gibt keine Benachrichtigung per Mail;
wartende Konten stehen nur auf dieser Seite. Auch diese Aktionen brauchen die direkte private
Verbindung. Vor der Freigabe die E-Mail-Adresse prüfen: Den Namen wählt der Kontoinhaber selbst.
Wirkung je Stand: [Freigabe neuer Konten](APP_AUTH.md#freigabe-neuer-konten).

### Private Besitzerfreigabe für Berichte (#540)

Die Schreibfreigabe des Berichtsarchivs ist ein eigener Schalter und unabhängig von `APP_AUTH_*`:
`REPORTS_ENABLED=1` mit den `REPORTS_OIDC_*`-Werten, siehe
[Zugriffsschutz für KI-Aktienberichte](ANALYSIS_REPORT_ACCESS.md). `APP_AUTH_MODE=private` oder ein
fehlender Modus schalten für sich keine Anmeldung ein und nehmen keine weiteren
`APP_AUTH_*`-Einstellungen an. Private Berichtsaufrufe behalten die Netzregel. Das `sub` dieser
OIDC-Anmeldung ist nicht die Firebase-UID. Im Hosted-Betrieb liegen Berichtsrouten zusätzlich hinter
der Besitzerprüfung der App.

## Abmelden und Widerruf

| Vorgang | Wirkung |
|---|---|
| „Abmelden“ in der App | Beendet die Sitzung dieses Browsers sofort. Andere Geräte bleiben angemeldet, das Firebase-Konto bleibt unverändert. |
| „Sperren“ unter „Konten“ | Beendet alle Sitzungen des Kontos in dieser App und verweigert neue. Umkehrbar durch „Freigeben“; das Firebase-Konto bleibt unverändert. |
| „Ablehnen“ unter „Konten“ | Verweigert ab der nächsten Anfrage den Zugriff, die Anmeldung selbst bleibt möglich. |
| Neustart der App | Beendet alle Sitzungen dieser App. |
| Konto in Firebase sperren oder löschen | Gilt ab der nächsten geschützten Anfrage, weil die App jedes Mal auf Widerruf prüft. Löschen vergibt bei neuer Registrierung eine neue Konto-ID; Sperren ist umkehrbar. |
| `auth.revoke_refresh_tokens(uid)` (Admin SDK) oder neues Passwort | Widerruft alle Sitzungen des Kontos, auch auf anderen Geräten. |

Quellen: [Sitzungen verwalten](https://firebase.google.com/docs/auth/admin/manage-sessions),
[Sitzungscookies](https://firebase.google.com/docs/auth/admin/manage-cookies). Die Abmeldung des
Berichtsarchivs (#540) ist davon getrennt.

## Kontozuordnung sichern

`identity.sqlite3` verbindet Anbieterkonten mit den internen Konto-IDs und hält Freigabestand, Name,
E-Mail-Adresse und Registrierungsdatum. Geht sie verloren, erhalten alle Konten neue IDs und warten
erneut auf die Freigabe. Vor einem Programm-Update sichern: Das Update von Schema 1 auf 2 passiert beim
ersten Zugriff, eine ältere Programmversion startet damit keine Anmeldung mehr (503). Eine
Wiederherstellung setzt auch spätere Freigaben und Sperren zurück, danach die Liste prüfen. Die
Sicherung läuft auch bei laufender App:

```sh
umask 077
python3 -c 'import pathlib, sqlite3, sys
source = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
target = sqlite3.connect(sys.argv[2])
source.backup(target)' <Identitätsverzeichnis>/identity.sqlite3 <Sicherungsdatei>
```

Wiederherstellen: App stoppen, die alte `identity.sqlite3` samt einer vorhandenen
`identity.sqlite3-journal` beiseitelegen, die Sicherung als `identity.sqlite3` mit Modus `0600`
zurücklegen (Verzeichnis `0700`, Eigentümer ist der Dienstbenutzer) und die App starten.
Sicherungen sind privat. Zum Schema siehe
[Schema und Wiederherstellung](APP_AUTH.md#schema-und-wiederherstellung).

## Künftige Importe je Konto

Heute haben Mitglieder keine Daten und keine Datenrouten. Bevor ein Import oder eine Zuweisung je
Konto benutzt wird, muss gelten:

- Der Server leitet das Konto aus `require_user(request).account_id` ab, nie aus der Anfrage.
  `require_user` lässt nur freigegebene Konten durch.
- Jede Liste, Detailansicht, Änderung, Datei, jeder Auftrag, Worker und Cache ist auf dieses Konto
  beschränkt.
- Die Route ist ausdrücklich für Mitglieder freigegeben (`public_routes` in `AppAuth.install`) und
  prüft selbst mit `require_user`. Alle anderen Routen bleiben dem Besitzer vorbehalten.
- `tests/test_web_isolation.py` prüft sie mit zwei Konten.
- Der Altbestand des Besitzers wird keinem Mitglied zugewiesen.

## Abschalten und Rückbau

1. **Zuerst den Zugang schließen:** den Hosted-Prozess stoppen und prüfen, dass der Port nicht mehr
   lauscht (`ss -ltn`). Einen DNS- oder Proxy-Eintrag dorthin entfernen.
2. **Optional eine sichere Startseite:** `python -m portfolio_dashboard.web.hosted` beendet den
   Start, sobald `HOST_OWNER_SUBJECT` oder die Datenquelle fehlt, und lässt sich deshalb nicht als
   leere Startseite starten. Den Prozess gestoppt lassen, oder die Anmeldeaktionen in Firebase
   deaktivieren. Wer ausdrücklich eine Startseite ohne Depot, Besitzer und Web-API-Schlüssel braucht,
   baut separat `create_app(None, app_auth=AppAuth(..., owner_only=False))` ohne
   `APP_AUTH_FIREBASE_API_KEY`.
3. **Nie** unter derselben Adresse, DNS-Namen oder Proxy auf
   `python -m portfolio_dashboard.web` zurückfallen und dafür `APP_AUTH_*` entfernen: Dieser Einstieg
   hat kein Login und würde das private Depot ausliefern. Der
   [private Dienst](WEB_APP.md#betrieb-auf-dem-pi) bleibt unverändert an seiner Tailnet-Adresse.
4. **Kontozuordnung behalten** und [sichern](#kontozuordnung-sichern). Mit demselben
   Produktschlüssel, Projekt und Verzeichnis gelten nach dem Wiedereinschalten dieselben Konto-IDs.

## Zweites Produkt nachstellen

Ohne Zugangsdaten, Netzwerk und Firebase-Extra, mit synthetischem SDK:

```sh
uv run --locked pytest -q --disable-warnings tests/test_app_auth_guide.py tests/test_web_isolation.py
```

`tests/test_app_auth_guide.py` liest den Startbefehl (`python -m portfolio_dashboard.web.hosted`)
und führt diesen Einstieg sowie den Sicherungsbefehl aus dieser Anleitung unverändert aus, baut damit
Stock Tree und eine zweite Produktkonfiguration nur aus Einstellungen und prüft das Abweisen
fehlender Einstellungen sowie Sicherung, Wiederherstellung und Neustart mit leerem
Identitätsverzeichnis. Die Werte der beiden Produkte stehen in `tests/test_web_isolation.py` (`_TREE`,
`_LIBRARY`). Die Browser-Prüfungen dort brauchen `chromium` im `PATH` und werden sonst übersprungen.
Für ein eigenes zweites Produkt bleiben Texte und Seite des Hosts zu ersetzen, siehe
[Verbleibende Kopplung](APP_AUTH.md#verbleibende-kopplung-an-stock-tree).

## Offene Entscheidungen zum Hosting (#480)

Die Anmeldung ist davon unabhängig und trifft keine dieser Entscheidungen:

- Plattform, Kosten, Domain und Zertifikate (#502).
- Welche Routen und Daten gehostet werden, etwa Lesen aus R2 oder D1 (#503, #504).
- Öffentliche Anmeldung: Vertrauen in einen Proxy und Lockerung der Regel für direkte private
  Verbindungen, dazu Schutz vor Missbrauch (#506; der Nur-Besitzer-Start liegt in #505).
- Sitzungsspeicher für Neustarts und mehrere Instanzen.
- Dauerhafter Ort der Kontozuordnung (SQLite-Datei oder ein D1-Adapter hinter `AccountRepository`)
  und deren Sicherung.
- Wie die Laufzeit an Zugangsdaten kommt.
- Cache-Regeln (#507), Vorschau, Rollout und Rückbau (#508), Überwachung (#509).
- Rechtstexte sowie öffentliche Marktdaten (#115).
