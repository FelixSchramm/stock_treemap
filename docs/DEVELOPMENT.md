# Entwicklung, Betrieb und Konfiguration

Technische Detaildokumentation zum [Depot-Dashboard](../README.md): lokale Entwicklung, Laufzeitkonfiguration, Betriebsmodi, Besitzerprüfung und PR-Ablauf.

## Entwickeln und prüfen

Voraussetzungen: [uv](https://docs.astral.sh/uv/) und Python 3.12 (in `.python-version` festgehalten). `pyproject.toml` beschreibt das Projekt; `uv.lock` sperrt die tatsächlich geprüften Versionen einschließlich der Entwicklungswerkzeuge.

```bash
uv sync --locked
uv run --locked streamlit run app.py
```

Der Demo-Einstieg benötigt weder Netzwerkzugriff noch Secrets, Login oder eine persönliche Tickerliste. `PORTFOLIO_MODE=demo` ist der Standard; reale Quellen- und Login-Einstellungen werden in diesem Modus verworfen. Der Start des lokalen Servers ist keine Veröffentlichung und richtet keinen geschützten Produktivbetrieb ein.

```bash
uv run --locked ruff check .
uv run --locked pytest
uv run --locked python -c "from portfolio_dashboard.demo import demo_rows; print(demo_rows())"
```

Die Tests führen den Streamlit-Einstieg aus und prüfen die sichtbaren synthetischen Zeilen und Zeitraumwechsel. Zusätzlich importiert ein frischer Python-Prozess die Fachmodule mit gesperrten UI-/Provider-Imports und Netzwerkverbindungen. In der Cloud können schreibgeschützte Home-Verzeichnisse einen abweichenden Cache benötigen: `export UV_CACHE_DIR=/workspace/.cache/uv XDG_CACHE_HOME=/workspace/.cache`.

Der deutsche Demo-Aufbau verwendet das native dunkle Streamlit-Theme, einen Depotkopf und einen ausdrücklich synthetischen, festen Datenstand. Jede neue Sitzung startet im **Depot** mit **Kursentwicklung / Heute**; die Auswahl **Ansicht** wechselt zwischen **Depot**, **Watchlist** ([Doku](WATCHLIST_VIEW.md)), **Technik**, **Fundamental** (mit **Innerer Wert**: [Übersicht](VALUATION_OVERVIEW.md), [Detail und Annahmen](VALUATION_DETAIL.md)), **Sentiment** ([Doku](EXPLORATION.md)) und **Handbuch** und behält den gewählten Zeitraum (in der Watchlist ohne **Seit Kauf**: dort erscheint **Heute**, die Depotauswahl bleibt erhalten). Die Auswahl **Zeitraum** bietet die Kursperioden **Heute, Woche, Monat, Jahr** und als fünfte Option **Seit Kauf** (Meine Entwicklung); die gewählte Option bleibt für die laufende Sitzung erhalten. Die Demo zeigt eine Treemap mit festen, erfundenen EUR-Preisen und Kursprozenten ([`docs/TREEMAP.md`](TREEMAP.md)); die Seit-Kauf-Ansicht bleibt ohne verifizierten Einstand „n. v.“. Sie berechnet keine echten Renditen und setzt keinen bestätigten tatsächlichen Einstand voraus. Der Produktiveinstieg zeigt nach Besitzerfreigabe das eigene Depot (siehe [Produktivmodus](#produktivmodus-mit-login)).

Die Detail- und Annahmenansicht (#80, [Doku](VALUATION_DETAIL.md)) besteht aus dem reinen Modul [`valuation_detail.py`](../src/portfolio_dashboard/valuation_detail.py) (Parser, Validierung, Formular → Annahmen, Rechenweg, Sensitivität; keine Uhr, kein Streamlit) und der Darstellung [`valuation_detail_view.py`](../src/portfolio_dashboard/valuation_detail_view.py). Gespeichert wird über `OverviewSource.scenario_saver` (`ScenarioRepository.save` der privaten Ablage; Produktion `valuation_view.private_source`, Demo eine temporäre Datenbank je Sitzung). Im Streamlit-Zustand liegen Entwürfe unter `valuation.edit.*`/`valuation.manual.*`, Schaltflächen unter `valuation.act.*`; `valuation.detail_key` ist der Einstieg (wird gelesen und gelöscht), `valuation.detail_current` die geöffnete Aktie. Tests: `tests/test_valuation_detail.py` (rein) und `tests/test_valuation_detail_ui.py` (AppTests).

Die kleinen UI-Helfer stehen in [`ui.py`](../src/portfolio_dashboard/ui.py). `dashboard.course_period` speichert den gewählten Zeitraum für die aktuelle Sitzung; das Auswahlfeld hat einen eigenen Widget-Schlüssel und wird bei jedem Lauf daraus vorbelegt. [`demo.py`](../src/portfolio_dashboard/demo.py) liefert dafür einen ausschließlich synthetischen `PortfolioSnapshot` mit festen Sheet-Preisen und ohne bestätigten Einstand sowie separate, vorgegebene Tabellenwerte.

Direkt unter **Bewerteter Depotwert** blendet der standardmäßig aktive Schalter **Positionen ohne Kursentwicklung ausblenden** die Treemap-Kacheln ohne Prozentwert der gewählten Kursperiode aus. Der Hinweis nennt die Anzahl dieser bewerteten Positionen und ihren EUR-Wert im Gesamtbestand. Depotwert, Gewichte und Kennzahlen bleiben vollständig; Tabelle, Positionsdetails und Datenstatus zeigen die Positionen weiterhin. Bei **Seit Kauf** gibt es diesen Filter nicht.

### Laufzeitkonfiguration und Testdaten

[`config.py`](../src/portfolio_dashboard/config.py) lädt typisierte Einstellungen aus exportierten Umgebungsvariablen. [`.env.example`](../.env.example) dokumentiert ausschließlich Standardwerte und Platzhalter; die Anwendung lädt `.env`-Dateien nicht automatisch. Secret-Werte gehören in die serverseitige Secret-Verwaltung des gewählten Hosts. Sie dürfen weder in Git noch in Kommandozeilen oder Logs erscheinen. Quelldatei, Tabellenbereich und Besitzerkennungen werden ebenfalls vertraulich behandelt.

- `PORTFOLIO_MODE`: `demo`, `local` oder `production`. Demo verwendet nur synthetische Daten und liest weder `st.user` noch Auth-Secrets. `local` liest ein Snapshot-Verzeichnis über `PORTFOLIO_SNAPSHOT_DIR` ohne Login auf Loopback (siehe [Lokal mit eigenen Daten](#lokal-mit-eigenen-daten)). Produktion bleibt ohne vollständige Konfiguration und gültige Besitzerfreigabe geschlossen.
- `JOURNAL_DB_FILE`: optionaler absoluter Pfad der [Journaldatenbank](JOURNAL_DB.md); ohne die Variable ist sie aus. `JOURNAL_BACKUP_KEY_FILE` ist der absolute Pfad des Schlüssels für ihre [Sicherung](JOURNAL_DB.md#verschlüsselte-sicherung).
- Depot, Watchlist und Märkte lesen in der App ausschließlich aus einem [Snapshot](SNAPSHOT_SOURCE.md). Die Quellkonfiguration für Sheets, Watchlist-Bereich und Kursanbieter sowie `PORTFOLIO_QUOTES_TTL_SECONDS`, `PORTFOLIO_HOLDINGS_TTL_SECONDS`, `PORTFOLIO_HISTORY_TTL_SECONDS`, `PORTFOLIO_FUNDAMENTALS_TTL_SECONDS`, `SEC_USER_AGENT` und `PORTFOLIO_FUNDAMENTALS_FILE` gehören zum [Pi-Backend](PI_BACKEND.md); `config.load_config` prüft diese Werte weiterhin mit, weil `backend/settings.py` es wiederverwendet. Details zu Abruffristen und SEC EDGAR stehen in [PI_BACKEND.md](PI_BACKEND.md), [FUNDAMENTALS_CACHE.md](FUNDAMENTALS_CACHE.md) und [FUNDAMENTALS_EDGAR.md](FUNDAMENTALS_EDGAR.md).
- `PORTFOLIO_LOGIN_PROVIDER=google` und `PORTFOLIO_OWNER_ISSUER` / `PORTFOLIO_OWNER_SUBJECT`: explizit freigegebene, vertrauliche Besitzeridentität. Sie wird kontrolliert aus validierten Claims festgelegt (#31), niemals aus dem ersten Login oder einer E-Mail abgeleitet. Der Issuer muss exakt dem konfigurierten Wert entsprechen.
- OIDC-Client, Cookie-Secret, HTTPS-Callback mit Pfad `/oauth2callback` und der feste Google-Metadatenendpunkt stehen ausschließlich im serverseitigen Streamlit-Abschnitt `[auth]`, siehe [Platzhalter](../.streamlit/secrets.example.toml). `load_config(auth_settings=...)` erhält denselben Abschnitt wie Streamlits Login-/Callback-Implementierung. Frühere `PORTFOLIO_OIDC_*` / `PORTFOLIO_COOKIE_SECRET`-Umgebungsvariablen ersetzen ihn nicht. Zusätzliche Provider-/Validierungs-Overrides und Token-Freigaben werden abgelehnt. Keine Auth-Credentials werden für Sheets verwendet.

Fehlende Platzhalter, ungültige Werte und fehlende Besitzerkonfiguration sperren den Produktiveinstieg. Fehlermeldungen nennen nur Feldnamen; Konfigurationsrepräsentationen geben keine vertraulichen Inhalte aus. `synthetic_import_cases()` in [`fixtures.py`](../src/portfolio_dashboard/fixtures.py) stellt ausschließlich erfundene Aktien-/ETF-/Derivatefälle mit EUR/USD/GBP, fehlenden, Null- und negativen Werten bereit. Die [Tabellen-Parser](SHEET_PARSER.md) validieren übergebene Zeilen offline; der getrennte [Sheets-Adapter](SHEETS_ADAPTER.md) liest sie in einem Abruf. Der Einstand der verbleibenden Stücke folgt nach FIFO aus dem Journal.

### Lokal mit eigenen Daten

`PORTFOLIO_MODE=local` liest ein Snapshot-Verzeichnis über `PORTFOLIO_SNAPSHOT_DIR`. Der Modus läuft ohne Login und ist auf Loopback-Adressen beschränkt (Nachtrag in [ADR 0003](adr/0003-login-und-zugriff.md)). Bestand und Einstand stammen aus dem Journal `Transaktionen`, Ersatzkurse aus `Kurse_manuell` ([Datenquelle](DATA_SOURCE.md)).

Kurszuordnungen stehen ausschließlich im Tab `Instrumente`. Live-Kurse und Kursperioden erhält eine Position nur, wenn ihr Listing vollständig ist, `geprueft` ein Datum trägt und der Handelsplatz ein unterstützter Yahoo-Börsencode ist (`local_source.DEPOT_VENUES`): `GER` (Xetra, 9:00–17:30), `FRA`, `STU`, `MUN` oder `DUS` (8:00–22:00) in EUR sowie `NMS`, `NGM`, `NCM`, `NYQ`, `ASE` oder `PCX` (09:30–16:00 America/New_York) in USD mit den jeweiligen Börsenfeiertagen. US-Listings werden über `USDEUR=X` in EUR umgerechnet, Kursperioden bleiben in der Handelswährung; fehlt ein Wechselkurs, bleibt der EUR-Sheet-Wert („Wechselkurs fehlt“) erhalten. `geprueft` setzt nur der Besitzer; wer Symbol, Handelsplatz oder Währung ändert, leert es. Derivate bleiben beim Sheet-Wert. Es gibt keine automatische Symbolsuche oder Produktableitung; ein technisch gültiges, aber falsch zugeordnetes Symbol lässt sich durch die Metadatenprüfung allein nicht erkennen. Details: [Marktdaten](MARKET_DATA.md).

`PORTFOLIO_FUNDAMENTALS_FILE` (mit `PORTFOLIO_PRIVATE_DATA_DIR`, Format in [FUNDAMENTALS_CACHE.md](FUNDAMENTALS_CACHE.md)) wird im Pi-Backend ausgewertet ([PI_BACKEND.md](PI_BACKEND.md)), nicht von der lokalen Streamlit-App.

```bash
export PORTFOLIO_MODE=local
export PORTFOLIO_SNAPSHOT_DIR='<Verzeichnis mit manifest.json>'
uv run --locked streamlit run app.py --server.address 127.0.0.1
```

Ein privates Snapshot-Verzeichnis gehört außerhalb des Repositorys. Für Hosting gilt der Produktivmodus mit Login.

#### Backend lokal gegen ein Verzeichnis ausführen

Um einen lokalen Snapshot mit dem Backend zu erzeugen und zu prüfen, werden `export --dir` und `verify --dir` genutzt (ausführlich in [PI_BACKEND.md](PI_BACKEND.md)):

```bash
export DEPOT_DB_PATH='<Pfad zur lokalen master.sqlite>'
uv run --locked python -m portfolio_dashboard.backend export --dir '<Snapshot-Verzeichnis>'
uv run --locked python -m portfolio_dashboard.backend verify --dir '<Snapshot-Verzeichnis>'
```

Der eingecheckte synthetische Demo-Snapshot unter `src/portfolio_dashboard/demo_snapshot/` wird ohne Zugangsdaten oder Netzwerk neu erzeugt mit:

```bash
uv run --locked python -m portfolio_dashboard.backend export --demo src/portfolio_dashboard/demo_snapshot
```

### Web-App (FastAPI, im Aufbau)

Die Web-App aus Epic #208 ([ADR 0015](adr/0015-web-app.md)) liest denselben Snapshot wie Streamlit und läuft daneben. Sie lauscht auf `DEPOT_WEB_HOST` (Vorgabe `127.0.0.1`) und `DEPOT_WEB_PORT` (Vorgabe 8505); `--demo` liefert den synthetischen Demo-Snapshot, sonst ist `PORTFOLIO_SNAPSHOT_DIR` Pflicht:

```bash
uv run --locked python -m portfolio_dashboard.web --demo
PORTFOLIO_SNAPSHOT_DIR='<Verzeichnis mit manifest.json>' uv run --locked python -m portfolio_dashboard.web
```

**Aktualisieren** und das Speichern von DCF-Annahmen brauchen zusätzlich `DEPOT_INPUTS_DIR`, das lokale Eingabeverzeichnis des Backends ([SNAPSHOT_SOURCE.md](SNAPSHOT_SOURCE.md#aktualisieren-in-der-web-app-238)). Ohne die Variable und mit `--demo` sind beide Knöpfe mit Hinweis gesperrt.

Bisher gibt es `GET /api/status` (Tagesstand `generated_at`, `live_at`, `age_minutes`, `snapshot_schema`, `last_run`, `stale` mit deutschem `reason` nach der Regel des Streamlit-Banners), `GET /api/version` (Code-Version, jüngste Änderungszeit unter `web/static/` und Version der ausgelieferten Dateien), `GET /api/handbook` und `GET /api/handbook/images/<Datei>` (Handbuch, [HANDBOOK.md](HANDBOOK.md#web-app)), `GET /api/start` (View-Model der Startseite, [START_VIEW.md](START_VIEW.md)), `GET /api/depot?period=heute|woche|monat|jahr|seit-kauf` (View-Model des Depots, siehe unten), `GET /api/watchlist?period=heute|woche|monat|jahr` (View-Model der Watchlist, [WATCHLIST_VIEW.md](WATCHLIST_VIEW.md#web-app)), `GET /api/markets?period=heute|woche|monat|jahr` (View-Model der Märkte, [MARKETS_VIEW.md](MARKETS_VIEW.md#web-app)), `GET /api/markets/index/<Name>?period=heute|woche|monat|jahr` (Indexdetail, [MARKETS_VIEW.md](MARKETS_VIEW.md#indexdetail)), `GET /api/valuation` (Bewertungsübersicht „Innerer Wert“, [WEB_ANALYSIS.md](WEB_ANALYSIS.md#innerer-wert)), `GET /api/valuation/<Kennung>` (Bewertungsdetail einer Aktie, [VALUATION_DETAIL.md](VALUATION_DETAIL.md#web-app-237)), `POST /api/dcf/preview` und `POST /api/assumptions/<Kennung>` (DCF-Editor, [VALUATION_DETAIL.md](VALUATION_DETAIL.md#editor-in-der-web-app-239)), `GET /api/companies`, `GET /api/analysis/navigation`, `GET /api/analysis/<Schlüssel>` und `GET /api/analysis-help` (Analyse-Tabs, [EXPLORATION.md](EXPLORATION.md#web-app)), `GET`/`POST /api/requests` und `GET /api/requests/<id>` (Aktualisierungsaufträge, [SNAPSHOT_SOURCE.md](SNAPSHOT_SOURCE.md#aktualisieren-in-der-web-app-238)) sowie `/` und `/static/…`. Diese beiden und die JSON-Antworten der `GET`-Endpunkte kommen mit gzip, `ETag`/`304` und `Cache-Control: no-cache`. Betrieb auf dem Pi, Variablen und Fehlersuche: [WEB_APP.md](WEB_APP.md).

`GET /api/depot` (#222) liefert, was die Streamlit-Ansicht „Depot“ zeigt: KPIs, Filter- und Sortieroptionen, Positionen (Wertzellen, Tooltip, Tabellenspalten, Technikzeilen, Import-Hinweise), Tabellenhinweise, Handbuchverweise und Datenstatus. Jede Zahl ist eine Wertzelle `{display, value, tone}` mit dem Text der Streamlit-Formatierer; „n. v.“ trägt zusätzlich `reason`. Der Browser filtert und sortiert selbst; `scale` je Position nennt die Enden der Farbskala. Die Ansicht dazu ist `#/depot` (#223, Liste und Details #224), Regeln in [TREEMAP.md](TREEMAP.md). „Heute“ (Vorgabe) nutzt eine neuere Live-Datei, „Seit Kauf“ immer den Tagesstand. Ein anderer `period` ergibt 422, ohne nutzbaren Snapshot antwortet der Endpunkt mit `available: false` und `message`.

### Produktivmodus mit Login

`PORTFOLIO_MODE=production` zeigt Depot, Watchlist und Märkte aus dem privaten R2-Bucket. Die App liest das serverseitige Secret `[r2]` nach bestandener Besitzerprüfung und prüft den Zugriff vor jedem erneuten Rendern. Die Listing-Registry liegt im Snapshot. Die Vorlage steht in [`secrets.example.toml`](../.streamlit/secrets.example.toml), die Einrichtung in [Community Cloud](COMMUNITY_CLOUD.md).

Ohne geprüftes Listing bleibt es beim Sheet-Wert aus `Kurse_manuell`. **Keine Kurszuordnung**, **Kursabruf fehlgeschlagen (deutscher Grund)** und ein abgelehnter Historienabruf sind in Tabelle, Positionsdetails und Datenstatus getrennt erkennbar. Fehlertexte enthalten ausschließlich feste deutsche Ursachen, keine Provider-Rohantworten oder Ausnahmetexte.

### Besitzerprüfung und Sitzungen

[`auth.py`](../src/portfolio_dashboard/auth.py) verwendet die unterstützten APIs `st.login()`, `st.user` und `st.logout()` mit dem `streamlit[auth]`-Extra (Authlib). Streamlit/Authlib prüfen den OIDC-Callback einschließlich Signatur, Issuer, Audience, State und Nonce; die Anwendung implementiert keine eigene JWT-Prüfung und nimmt keine Claims aus Browserparametern entgegen. Vor jedem Datenladen und Rendern in `app.py` prüft der Server erneut `is_logged_in`, die exakte Besitzerkombination `iss` / `sub`, die Client-Audience und endliche, zeitlich gültige `iat` / `exp`. Entscheidungen werden nicht in Session State oder einem Cache gespeichert. Bestands-/Kursabrufe und künftige Exporte bleiben unter derselben Sperre; Exporte existieren derzeit nicht.

Streamlits Identitätscookie kann 30 Tage bestehen und verlängert die ID-Token-Gültigkeit nicht. Abgelaufene Tokens sperren den nächsten App-Lauf und erfordern Abmelden/erneute Anmeldung. **Von dieser App abmelden** ruft das SDK auf und beendet den Lauf vor jedem Loader. Ein neues anonymes Fenster bleibt gesperrt; beim Öffnen eines neuen Tabs kann ein noch gültiges Identitätscookie die Anmeldung wiederherstellen, wonach erneut die Besitzerfreigabe geprüft wird. Bereits laufende Tabs besitzen eigenständige Sitzungen und werden durch die App-Abmeldung eines anderen Tabs nicht automatisch abgemeldet. Eine bereits sichtbare Anzeige wird nicht fern-gelöscht; beim nächsten Lauf gelten wieder die Freigabe- und Ablaufprüfungen. Dies ist keine globale Abmeldung vom Google-Konto.

Die synthetischen Tests prüfen den tatsächlichen Einstieg mit anonymen, fremden, fehlenden, abgelaufenen und fehlerhaften Claims sowie der erlaubten Besitzeridentität. Sie überwachen beide Demo-Loader und den Renderer, blockieren Netzwerk-/Credential-Dateizugriffe und prüfen erneute Läufe, Login-/Logout-Aufrufe, erneutes Öffnen und unabhängige Tabs. AppTest ersetzt dabei `st.user` serverseitig und simuliert keine OIDC-Weiterleitung oder Browsercookies. Echter Login, Cookies/mehrere Browser-Tabs, HTTPS und Callback am Zielhost bleiben nach #31 / #34 separat zu prüfen. Synthetische Freigabe belegt keine echte Einrichtung.

### Automatische Prüfung und PR-Ablauf

Der Workflow [CI](../.github/workflows/ci.yml) prüft Pull Requests nach `main` und nach allen Integrationsbranches (`agents/**`) sowie Pushes auf `main`, `agents/integration` und `agents/batch-1`. Er verwendet Python 3.12, uv 0.12.23 und die gesperrten Entwicklungsabhängigkeiten. Dieselben drei Schritte lokal, aber nicht auf dem Raspberry Pi, dort nur einzelne Testdateien:

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked pytest
```

Ruff prüft Python-Fehler, ungenutzte/undefinierte Namen und Importreihenfolge im gesamten Quellbaum. Pytest führt die gezielten Tests unter `tests/` aus; ein fehlgeschlagener Test beendet den CI-Job mit Fehler. Auf GitHub laufen die Tests mit vier Prozessen (`-n 4`); Ausgabe, Exit-Code und der getestete Commit (`commit.txt`, bei einem PR der von GitHub erzeugte Merge aus Head und Zielbranch) liegen danach drei Tage lang als Artefakt `relay-check` bereit. `pytest-socket` sperrt IP-Sockets standardmäßig über die Pytest-Konfiguration. Lokale Unix-Sockets bleiben für Streamlits asyncio-Ereignisschleife erlaubt; der separate Fachmodul-Importtest sperrt auch diese. Fixtures bleiben synthetisch. CI erhält keine Produktions-Secrets und benötigt weder echtes Sheet noch Kursanbieterzugang. Nur Checkout, Werkzeug- und Dependency-Installation benötigen Netzwerkzugriff.

Der Workflow [Relay check](../.github/workflows/relay-check.yml) führt die ganze Testsuite eines Integrationsbranches auf GitHub aus, damit das Relay sie nach einem Merge nicht auf dem Raspberry Pi laufen lassen muss. Er startet nur von Hand oder durch das Relay, z. B. `gh workflow run relay-check.yml --ref agents/integration`, und erst dann, wenn er auf `main` liegt. Umgebung und Rechte entsprechen der CI. Er führt `uv run --frozen pytest -p no:cacheprovider -rs -n 4` aus und legt die vollständige Ausgabe (`output.txt`) und den Exit-Code (`exit_code.txt`) drei Tage lang als Artefakt `relay-check` ab, auch bei fehlgeschlagenen Tests; der Job ist dann rot. Läufe brechen sich nicht gegenseitig ab. Namen und Dateien der Artefakte beider Workflows liest das Relay, deshalb nur zusammen mit `agent-relay` ändern. Ist es dort eingestellt, übernimmt das Relay nach einem Merge das grüne CI-Ergebnis des PR und startet Relay check nicht, wenn seit dem getesteten Stand auf dem Integrationsbranch nur Markdown-Notizen neu oder geändert sind: `HANDOVER.md`, `docs/decisions.md`, `docs/handovers/` und `docs/specs/`. Tests dürfen den Inhalt dieser Dateien deshalb nicht lesen.

Den Browser-Code der Web-App (`src/portfolio_dashboard/web/static/`, ES-Module ohne Build-Schritt und ohne npm-Pakete) testen `tests/test_web_js.py`, `tests/test_web_shell.py`, `tests/test_web_treemap.py`, `tests/test_web_positions.py`, `tests/test_web_watchlist.py`, `tests/test_web_markets.py`, `tests/test_web_valuation.py`, `tests/test_web_handbook.py` und `tests/test_web_requests.py` im selben Pytest-Lauf: `tests/js_runtime.py` führt die Module mit `node`, ersatzweise `bun` aus, `tests/fake_dom.mjs` ersetzt das DOM. Ohne beide Laufzeiten werden diese Tests mit „node or bun not found on PATH“ übersprungen; die statische Prüfung auf HTML-parsende DOM-Aufrufe läuft immer.

Für jede Aufgabe von `agents/integration` einen kurzen Issue-Branch anlegen und einen PR zurück nach `agents/integration` öffnen. Abhängige, noch offene PRs und deren Basis-Commit ausdrücklich im PR nennen. Vor dem Zusammenführen müssen der Check **Locked install, lint, tests (Python 3.12)** und die unabhängige fachliche Prüfung erfolgreich sein. Exakte Befehle, Commit-SHA und den tatsächlichen Actions-Lauf im PR dokumentieren; ein lokaler Erfolg ist kein CI-Nachweis. Diese Vorgabe konfiguriert keinen Branch-Schutz und erteilt keine Merge-Freigabe.

Live-Prüfungen gehören in einen getrennten, ausdrücklich autorisierten Ablauf nach Auswahl der Hosting-Umgebung und ihrer Secret-Verwaltung: echte Sheet-/Kursabrufe, Login/Besitzerzugriff und geschützte HTTPS-URL gemäß [ADR 0009](adr/0009-betrieb-und-qualitaet.md). Sie laufen nicht in diesem CI-Workflow; synthetische Tests belegen keine Provider-Verfügbarkeit. Private Antworten und Credentials dürfen weder Test-Fixtures noch Logs oder PR-Anhänge werden.

Kursdaten stammen aus `yfinance` (inoffiziell, Kurse können verzögert sein). Keine Anlageberatung.

Sheet-ID und Dokumentlinks gehören in lokale Konfiguration oder `docs/private/`, nicht in das Repository. `docs/DATA_SOURCE.md` beschreibt ausschließlich das allgemeine Importschema.

Die Watchlist ist ausschließlich das Watchlist-Blatt im Sheet; die App pflegt keine eigene Liste.
Die Zuordnung von Blattzeilen zu geprüften Titeln (Bewertungsschlüssel) und die explizit
konfigurierte SQLite-Ablage für Szenarien sind in [PRIVATE_WATCHLIST.md](PRIVATE_WATCHLIST.md)
dokumentiert. Demo verwendet ausschließlich temporäre synthetische Daten.
