# Watchlist-Zuordnung und private SQLite-Ablage

Es gibt genau eine Watchlist: das Watchlist-Blatt im Google Sheet
([ADR 0011](adr/0011-watchlist.md), [Blattschema](DATA_SOURCE.md#watchlist-blatt),
[Parser](SHEET_PARSER.md#watchlist-parser)). Hinzufügen, Ändern und Entfernen
erfolgen ausschließlich dort; die App pflegt keine zweite Liste (#95, Besitzer-
entscheid vom 25.10.2026). Die private SQLite-Ablage dient nur noch Szenarien und
manuellen Ergänzungen ([PRIVATE_SCENARIOS.md](PRIVATE_SCENARIOS.md), #76). Weder
Watchlist noch Zuordnung lösen DCF, Provider- oder Sheetabruf aus; Depotimport,
Mengen, Einstand und Marktpreisbewertungen bleiben unverändert.

## Zuordnung zu Portfolio und Bewertungsschlüssel

`portfolio_dashboard.watchlist` ist rein, offline und ohne Speicherzugriff.
`link_portfolio(items, positions, listings)` erhält die geparsten Zeilen
(`WatchlistSnapshot.items`, ein Tuple von `WatchlistItem`), die Depotpositionen
und die Registry geprüfter `VerifiedListing`-Einträge ([INSTRUMENT_MAPPING.md](INSTRUMENT_MAPPING.md))
und liefert je Zeile genau eine `WatchlistMembership` in Blattreihenfolge; keine
Zeile entfällt. Sie enthält `item`, `in_portfolio`, `valuation_key`, `status`
(`IdentityStatus`), `explanation`, bei geprüften Zeilen `listing`/`instrument`
der Registry. Weder Name, Ticker, Zeilennummer noch eine Zelle des Blatts wird je
zur `instrument_id`. Mengen, Einstand und Positionen werden nicht verändert.

**Regel für eine geprüfte Zeile.** Das Blatt liefert nur einen Kandidaten
(`Yahoo-Symbol`, `Handelsplatz`, `Währung`; Parserstatus `MAPPED`). Er gilt erst als
geprüfte Identität, wenn er **genau** mit einem Eintrag der bereits geprüften
Registry übereinstimmt:

- `provider_mapping` ist `yfinance` mit demselben Symbol,
- `trading_venue` ist derselbe Yahoo-`exchangeName`,
- `quote_unit` hat dieselbe Währung und den Faktor 1,
- eine angegebene `Typ`-Spalte widerspricht dem geprüften Typ nicht (leer ist erlaubt).

Der Bewertungsschlüssel ist die `instrument_id` des **Registryeintrags**, nicht
ein Wert aus dem Blatt. Dieselbe geprüfte Aktie hat daher in Portfolio und Watchlist
denselben Schlüssel, auch auf einem anderen geprüften Handelsplatz; die unveränderte
`FundamentalRegistry.resolve(membership.instrument)` liefert denselben Berichtssatz
wie für die Portfolioaktie. Andere Anteilsklassen, ADRs und andere Papiere behalten
eigene Schlüssel. `in_portfolio` ist wahr, wenn eine Position zur selben geprüften
`instrument_id` auflöst.

Alle anderen Zeilen bleiben sichtbar, erhalten aber **keinen** Bewertungsschlüssel:

| `IdentityStatus` | Bedeutung | Schlüssel |
| --- | --- | --- |
| `VERIFIED` | Kandidat entspricht einer geprüften Aktie der Registry | ja |
| `VERIFIED_NOT_STOCK` | entspricht einem geprüften Nicht-Aktien-Listing (ETF) | nein (kein Bewertungsmodell) |
| `UNMATCHED` | Kandidat fehlt in der Registry oder widerspricht ihr (Symbol, Platz, Währung, Einheit, Typ) | nein |
| `NO_CANDIDATE` | Zeile nur A–D, unvollständige/widersprüchliche Angabe, Derivat (Parser `SHEET_ONLY`/`FALLBACK`) | nein |

Ein Schlüssel macht aus einer Zeile weder eine Bewertung noch einen Kurs. Eine
geprüfte Aktie kann fachlich weiterhin ausgeschlossen sein (ADR 0010).

**Offene Besitzerfrage (#95).** ADR 0011 hat nicht entschieden, ob eine Blattzeile
*allein* (ohne Eintrag in der geprüften Registry) für die Bewertung nach ADR 0010
als Identität gilt, etwa über zusätzliche Spalten wie ISIN oder Anteilsklasse.
Bis zur Entscheidung gilt die enge Regel oben: Blatt-Kandidaten werden nur gegen
bereits geprüfte Registryeinträge bestätigt und nehmen keine Identitätsentscheidung
vorweg. Um eine Watchlist-Aktie ohne Depotposition zu bewerten, ist ihr Listing in
die geprüfte Registry aufzunehmen: eine Zeile in `Instrumente` mit EUR-Listing und `geprueft` ([ADR 0012](adr/0012-sheet-datenmodell.md)).

## Entfernte SQLite-Watchlist und Altbestand

`WatchlistRepository`, `WatchlistEntry`, `WatchlistConflict` und `MappingStatus`
(#75) sind entfernt. Die App liest oder schreibt die SQLite-Tabelle `watchlist`
nicht mehr und migriert, verschiebt oder löscht ihre Zeilen nicht.

Behandlung bestehender privater Datenbanken (Entscheidung zu #95):

- Die Tabelle `watchlist` bleibt unverändert (Schema inzwischen `SCHEMA_VERSION = 4`); die Tabelle `watchlist` ist
  weiterhin Teil der erwarteten Struktur. Eine alte Datenbank (Schema 1 oder 2) mit
  Zeilen startet daher wie bisher, wird bei Schema 1 nur um `scenario_versions`
  ergänzt und bleibt für Szenarien voll funktionsfähig.
- Die Zeilen werden nie gelesen oder geparst. Auch ungültige alte Nutzdaten können
  den Start oder Szenarien nicht mehr stören; sie werden aber auch nicht angezeigt.
- Keine stille Datenvernichtung: weder `DROP`, `DELETE` noch Umbenennung. Neue
  Datenbanken legen die Tabelle leer an (ein einheitliches Schema; keine Weiche
  zwischen alten und neuen Stores) und nichts schreibt hinein.
- Wer die alten Einträge noch braucht, überträgt sie selbst in das Watchlist-Blatt
  und sichert die Datenbank wie unten beschrieben. Das Entfernen der leeren oder
  veralteten Tabelle wäre eine eigene Migration (neue Schemaversion mit
  ausdrücklicher Besitzerfreigabe) und ist nicht Teil von #95.

## Datenpfad und Zugriff

Für Local/Produktion `PORTFOLIO_PRIVATE_DATA_DIR` ausdrücklich auf ein eigenes
absolutes Verzeichnis außerhalb von Checkout, Python-Installation und `/app`
setzen. Es gibt keinen privaten Standardpfad und keinen Speicherfallback.
Auch bei einer Wheel-Installation prüft der Dienst die serverseitigen Vorfahren
des Datenpfads auf Git-Checkouts (einschließlich `.git`-Dateien bei Worktrees)
und entpackte App-Wurzeln mit `app.py` und `pyproject.toml`. Die Prüfung hängt
nicht vom aktuellen Arbeitsverzeichnis oder Browserangaben ab.
Ohne Pfad funktionieren die übrigen App-Funktionen weiter; jede angeforderte
private Speicheroperation meldet einen Fehler statt Erfolg. Der Elternordner
muss bestehen. Der Dienst erstellt das Blattverzeichnis mit `0700` und
`private.sqlite3` mit `0600`; vorhandene zu offene Rechte, fremde Besitzer,
Symlinks und mehrfach verlinkte Datenbankdateien werden verweigert. POSIX-Rechte
werden soweit vom Betriebssystem unterstützt geprüft. Ein eigener Ordner
unter dem Home-Verzeichnis ist geeignet; Pfade und private Datensätze gehören
nicht in Kommandozeilenprotokolle oder GitHub.

Jede Transaktion liest die **aktuelle** Serverkonfiguration neu. Produktion
prüft `st.user` mit `owner_is_authorized` einschließlich Ablauf und Besitzer-
Allowlist **vor jedem** privaten Lesen/Schreiben. Local prüft jedes Mal dieselbe
Loopback-Liste wie `app.py`: `127.0.0.1`, `localhost`, `::1`. Ein gespeichertes
Repository-Objekt ist keine dauerhafte Freigabe. Konfigurations-, Identitäts-
und Adresscallbacks sind ausschließlich vertrauenswürdige Serververdrahtung,
niemals Eingaben aus Browserparametern. Kein Auth-Ergebnis wird gecacht.

Demo ignoriert den konfigurierten privaten Pfad vollständig und verwendet eine
leere temporäre Datenbank pro `PrivateDatabase`-Handle, ausschließlich für
synthetische Daten. `close()` entfernt nur diese temporären Demodaten; private
Datenbanken werden niemals automatisch gelöscht. Keine temporäre Demoänderung
verspricht Haltbarkeit über Neustarts.

## SQLite-Vertrag für #76

`PrivateDatabase.transaction()` ist die gemeinsame kleine Speicherschnittstelle
für weitere Repositories. Sie prüft Zugriff/Pfad/Schema und liefert genau für
die Dauer des Kontextblocks eine SQLite-Verbindung. Parametrisierte Statements
verwenden. Beim erfolgreichen Verlassen wird committet, bei Fehlern zurückgerollt
und die Verbindung geschlossen. Verbindungen oder private Ergebnisse gehören
nicht in globale Streamlit-Caches. Die Konfiguration wird je Aufruf neu gelesen.

`APPLICATION_ID`, `SCHEMA_VERSION = 4`, `MIGRATIONS` und `SCHEMAS` in
`private_store.py` kennzeichnen und prüfen das Format. Version 1 enthält
ausschließlich die seit #95 ungenutzte Tabelle `watchlist` (siehe oben).
Die erste Schemaanlage wird atomar vor der ersten Fachänderung committet;
ein abgelehnter Eintrag beschädigt keinen neuen Store. Jede weitere Migration
muss Version, SQL und die explizite erwartete Schemaprüfung gemeinsam ergänzen.
Version 2 ergänzt `scenario_versions` für #76 ohne Änderung der Watchlist-Tabelle
und erhält deren Daten. Version 3 ergänzt `fundamentals_cache` für #74 (rohe Fundamentalabrufe, [FUNDAMENTALS_CACHE.md](FUNDAMENTALS_CACHE.md)).
Version 4 ergänzt `scenario_request_receipts` für #468 (idempotente Szenario-Einreichung mit Fremdschlüssel auf `scenario_versions`, [PRIVATE_SCENARIOS.md](PRIVATE_SCENARIOS.md)).
`PrivateDatabase.require_real_access()` prüft Besitzer bzw. Loopback ohne Dateizugriff und lehnt Demo ab.
Die private Szenarioablage verwendet denselben
Transaktions- und Zugriffspfad und eigene fachliche Versionen und JSON-Codecs.

`BEGIN IMMEDIATE` serialisiert kurze Operationen aus unabhängigen Sitzungen und
Prozessen. Schreibende Sitzungen warten höchstens zwei Sekunden auf SQLite;
beim ersten Dateianlegen wartet ein zweiter Initialisierer ebenfalls begrenzt.
Bei Belegung `PrivateStorageError(code="busy")` behandeln und nach erneutem
Laden wiederholen. Das ist für die kleine Einzelbenutzeranwendung bestimmt,
nicht für eine gemeinsam gemountete Netzwerkdatei oder mehrere Server.

## Fehler, Sicherung und Wiederherstellung

`PrivateStorageError.code` unterscheidet Zugriff, Local-Grenze, Pfad/Rechte,
Belegung, Beschädigung, unbekanntes Schema und ungültige gespeicherte Daten.
Meldungen enthalten keine Pfade, SQL-Fehler oder privaten Werte. Keine
Operation loggt Listen oder Datenbankinhalte. Die Datenbank ist **nicht
verschlüsselt**; Dateirechte ersetzen keine geschützte Host-/Backupsicherung.

`quick_check`, App-Kennung, Schemafassung und erwartete Tabellenstruktur werden
vor Zugriff geprüft. Beschädigte, leere/trunkierte vorhandene, fremde oder
zukünftige Datenbanken werden niemals still überschrieben oder als leere
Liste angezeigt. Ein unterbrochener erster Schemaaufbau kann eine leere
Datei hinterlassen; auch diese muss ausdrücklich geprüft werden.

Für eine Sicherung App/Schreibzugriffe stoppen und die vollständige Datenbank
auf geschützten privaten Speicher kopieren. Eventuelle SQLite-Journale/WAL-
Dateien nicht während eines laufenden Schreibvorgangs einzeln wegkopieren oder
löschen. Zur Wiederherstellung die App stoppen, den beschädigten Stand privat
aufbewahren und eine passende konsistente Sicherung mit denselben restriktiven
Rechten zurückspielen. Bei unbekannter neuer Schemafassung die passende
App-Version verwenden. Kein automatischer Downgrade oder Datenverlust-Fallback.

Im Container ist bei privater Nutzung ein vom Besitzer bereitgestelltes
persistentes Volume **außerhalb `/app`** erforderlich; UID 10001 muss den eigenen
Ordner lesen/schreiben können. Es wird kein Volume gekauft oder bereitgestellt.
Ohne über Neustarts erhaltenes Host-/Volume-Verzeichnis gibt es keine
Neustartgarantie. Git-/Container-Ignore-Regeln schließen Datenbanken, Sidecars,
Backups und gängige Watchlistdateien zusätzlich aus; sie ersetzen nicht das
Verbot privater Daten im Checkout oder Image.

## Opt-in-Schreibpfad, Betrieb und Störungsprobe (#552)

Dieser Abschnitt fasst die privaten Einstellungen (nur per Name, ohne echte
Werte), den reversiblen Betrieb, die Störungsprobe sowie Sicherung und
Wiederherstellung für das Berichtsarchiv (`analysis_reports.sqlite3`) und den
optionalen Watchlist-Schreibadapter ([WATCHLIST_WRITER.md](WATCHLIST_WRITER.md),
[WATCHLIST_SYNC.md](WATCHLIST_SYNC.md)) zusammen. Die bestehende App und alle
Leser bleiben unverändert schreibgeschützt.

### Private Einstellungen (nur Namen, keine Werte)

| Gruppe | Variablenname | Zweck / Schutzgrenze |
| --- | --- | --- |
| Haupt- & Schreibschalter | `REPORTS_ENABLED`, `REPORTS_WRITER_ENABLED` | Standard aus (`0`/leer). Lesezugriff benötigt nur `REPORTS_ENABLED=1`; alle Schreibzugriffe benötigen zusätzlich `REPORTS_WRITER_ENABLED=1`. |
| Lesezugriff & Host-Grenze | `REPORTS_ALLOWED_HOSTS` | Exakte Positivliste ohne Wildcards für `private_reader` (direktes privates Netz ohne Proxy-Header). |
| Besitzer-Login (OIDC) | `REPORTS_OIDC_ISSUER`, `REPORTS_OIDC_OWNER_SUBJECT`, `REPORTS_OIDC_CLIENT_ID`, `REPORTS_OIDC_CLIENT_SECRET`, `REPORTS_OIDC_ORIGIN`, `REPORTS_OIDC_METADATA_URL`, `REPORTS_OIDC_CALLBACK_PATH` | Exakter `sub`-Abgleich über `owner_is_authorized` (kein E-Mail-Fallback), PKCE S256, `Origin` + `X-Report-CSRF`. Details: [ANALYSIS_REPORT_ACCESS.md](ANALYSIS_REPORT_ACCESS.md). |
| Lokaler Berichtsspeicher | `REPORTS_DIR` | Absolutes privates Verzeichnis (`0700`) für `analysis_reports.sqlite3` (`0600`), getrennt von `private.sqlite3`, Snapshots und `<DEPOT_INPUTS_DIR>/adhoc/`. |
| Sheet-Leser (unverändert) | `PORTFOLIO_SHEET_ID`, `PORTFOLIO_WATCHLIST_RANGE`, `PORTFOLIO_SHEETS_CREDENTIALS_FILE` | Lesen ausschließlich mit `spreadsheets.readonly`. |
| Sheet-Schreiber (Opt-in) | `WATCHLIST_WRITER_ENABLED`, `WATCHLIST_WRITER_SHEET_ID`, `WATCHLIST_WRITER_CREDENTIALS_FILE`, `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS` | Separater Schalter, muss exakt `PORTFOLIO_SHEET_ID` matchen und einen **anderen** Schlüssel als `PORTFOLIO_SHEETS_CREDENTIALS_FILE` verwenden. `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS` erlaubt optional neue ungeprüfte Zeilen in `Instrumente` (Vorgabe: aus). |
| R2-Replik (bestehender Bucket) | `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | Schreibt für Berichte ausschließlich unter `reports/v1/<report_id>.json`; niemals `data/`, `data/live/` oder `backup/`. |

**Restzugriff auf Dateiebene:** Google Sheets bietet für den notwendigen
Schreib-Scope (`https://www.googleapis.com/auth/spreadsheets`) keine
zellengenaue Sperre. Deshalb begrenzt der Adapter selbst Arbeitsmappe,
Tab-Namen, Überschriften und Eingabespalten; Formeln bleiben unangetastet.

**Ungeprüfte Mitgliedschaft vs. `geprueft`:** Ein neuer Watchlist-Kandidat oder
ein optionales neues Instrument wird immer ungeprüft eingetragen
(`identity_status="provisional"`, `verified_on=None`). Die Spalte `geprueft` in
`Instrumente` liegt niemals in der Schreibmaske und wird ausschließlich vom
Besitzer direkt im Sheet gesetzt.

### Synthetische Störungsprobe (Ausfall, unbekannte Antwort, Review)

Vor jeder Aktivierung mit echten Daten läuft die Offline-Probe ausschließlich
mit synthetischen Eingaben, `FakeSheetsSession` und temporären Ordnern
(`uv run --locked pytest tests/test_watchlist_sync.py tests/test_watchlist_writer.py -q --disable-warnings`):

1. **Vorübergehender Ausfall vor dem Schreiben:** Simuliertes
   `sheet_timeout` / `sheet_rate_limited` beim Vorab-Lesen ohne
   `written_ranges`. Erwartung: begrenzter Backoff (`1 min`, `5 min`, `30 min`),
   danach Pause (`failed`/`paused`); `done`-Einträge bleiben unverändert.
2. **Unbekannte Antwort nach dem Absenden:** `dispatched_at` ist gesetzt,
   danach bricht die Antwort ab (`unknown`). Erwartung: keine blinde
   Wiederholung; der nächste Lauf prüft zuerst schreibgeschützt das frische
   Sheet und schließt entweder als `done` ab oder pausiert mit
   `uncertain_previous_write` / `reconcile`.
3. **Konflikt / Review:** Abweichende ISIN, Währung, Handelsplatz, fehlende
   Spalte oder formelgebundenes Layout ohne ISIN ergibt `needs_review` bzw.
   `manual_review` ohne Schreibzugriff.

**Sicheres Abschalten, Entleeren und Wiederabgleich vor einem Restore:**

1. Schreibzugriffe abschalten (`WATCHLIST_WRITER_ENABLED=0`,
   `REPORTS_WRITER_ENABLED=0`), Lesezugriff kann mit `REPORTS_ENABLED=1`
   weiterlaufen.
2. Offene Aufträge inhaltsfrei prüfen:
   `python -m portfolio_dashboard.backend watchlist-sync --status`.
3. Nicht abgesendete Aufträge bei Bedarf unter Quarantäne stellen bzw.
   abbrechen (`watchlist-sync --cancel <INTENT_ID>`). Bereits abgesendete
   Aufträge werden verweigert und müssen zuerst abgeglichen werden.
4. Vor jedem `--retry <INTENT_ID>` gegen das **aktuelle** Google Sheet
   abgleichen, ob der Eintrag inzwischen vorhanden ist.
5. Beim Neustart dürfen bereits abgeschlossene Aktionen (`done` oder
   `cancelled`) **niemals** zurückgesetzt oder erneut ausgeführt werden.

### Lokale Sicherung, isolierte R2-Wiederherstellung und #477–#482

- **24-Stunden-Ablauf vs. dauerhafte Berichte:** Rohaufträge, Ergebnisse,
  Freigaben und `archive_status/` unter `<DEPOT_INPUTS_DIR>/adhoc/` verfallen
  nach 24 Stunden. Bereits angenommene Berichte, DCF-Revisionen,
  Entfernungsentscheidungen und `replica_tombstones` liegen dauerhaft in
  `analysis_reports.sqlite3` und als Replik unter `reports/v1/` im bestehenden
  privaten `R2_BUCKET`.
- **Lokale Offline-Sicherung:** Schreiber stoppen und eine konsistente Kopie
  mit `0600` anlegen:
  `(umask 077 && sqlite3 "$REPORTS_DIR/analysis_reports.sqlite3" ".backup /pfad/zur/sicherung.sqlite3")`
  (Sidecars nie einzeln während eines Schreibvorgangs kopieren oder löschen).
- **Isolierte R2-Wiederherstellungsprobe (`reports/v1/`):**
  `ReportR2Adapter.rehearse_restore(target_store)` prüft sämtliche Objekte
  unter `reports/v1/` vollständig seitenweise, verlangt einen leeren
  isolierten Zielspeicher (`is_empty_for_restore()`), stellt aktive Berichte
  samt Herkunft und DCF-Revisionen atomar wieder her, übernimmt
  Löschmarkierungen (`kind="deleted"`) in `replica_tombstones` und lehnt
  veraltete Replays über `verify_restore_against_tombstones(...)` ab.
  Dabei werden **keine** `watchlist_intents` und **keine** `replica_ops`
  angelegt; ein produktiver Speicher wird niemals automatisch überschrieben.
- **Umgang mit offenen Uploads und Löschungen bei Wiederherstellung:**
  Ausstehende `upsert`- und `delete`-Aufträge (`replica_ops` im Status
  `pending`/`retryable`) werden vor dem Zurückspielen protokolliert. Nach
  Wiederherstellung aus einem älteren lokalen Backup verhindert
  `replica_tombstones` (plus Gegenprüfung des aktuellen `reports/v1/`-Stands)
  die Wiederbelebung bereits gelöschter Berichte.
- **Übergang zur späteren Migration (#477–#482):** Die künftige
  Journal-Migration muss für jeden Bericht die opake `report_id`, `origin`,
  `run_id`, den UTC-Zeitstempel (`archived_at`), die getrennte
  Identitätsverknüpfung (`provisional` vs. `verified`), sämtliche
  DCF-Revisionen, `replica_tombstones` sowie offene `watchlist_intents` und
  `replica_ops` unverändert erhalten, ohne abgeschlossene Aktionen
  zurückzusetzen.
