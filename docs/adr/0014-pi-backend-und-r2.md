# ADR 0014: Pi-Backend rechnet vorab, Cloudflare R2 als einzige Datenquelle der App

- **Datum:** 2026-12-18
- **Status:** Umgesetzt in Epic #191 (#192–#207, #209–#214, #216–#218) auf Branch `agents/pi-backend`
- **Herkunft:** Besitzerentscheidungen vom 18.12.2026 (Pi statt GitHub-Cron, Takt, Umfang, R2 mit einem Bucket, App nur R2, Betrieb); Dateiformate, Schema und Prüfregeln technisch.
- **Ersetzt teilweise:** [0004](0004-google-sheets.md) (die App liest das Sheet nicht mehr selbst), [0005](0005-instrumente-und-kursdaten.md) (Kursabruf und Cache in der App), [0009](0009-betrieb-und-qualitaet.md) (Betrieb um den Pi ergänzt)

## Kontext

Die Streamlit-App holt heute beim Aufruf Sheet, Kurse, Fundamentaldaten und Marktdaten und rechnet Bewertung, Indikatoren und DCF, während der Besitzer wartet. Streamlit Community Cloud hat flüchtigen Speicher, Yahoo drosselt, und jede Ansicht rechnet dasselbe erneut. Der Besitzer will mittelfristig von Streamlit weg (eigenes Frontend als Web-App für Handy und Rechner) und hat einen dauerhaft laufenden Raspberry Pi.

## Entscheidung

**Rechnen auf dem Pi.** Ein Backend im selben Paket (`python -m portfolio_dashboard.backend`) läuft als systemd-User-Timer auf dem Pi des Besitzers, nicht als GitHub-Cron:

- Gesamtlauf täglich 23:15 Europe/Berlin: Depot, Watchlist, Analysedaten und -themen aller Aktien aus Depot, Watchlist und Standardauswahl, Innerer Wert, Märkte.
- Live-Kurse alle 15 Minuten, solange ein Handelsplatz von Depot oder Watchlist geöffnet ist.
- Aufträge aus der App (Aktualisieren, neue DCF-Annahmen): der Pi prüft jede Minute.
- Fundamentaldaten wöchentlich (sonntags) und am Tag nach einem bekannten Berichtstermin; Analysten, Kursziele und Optionen täglich.

**Speicher.** Eine SQLite-Hauptdatenbank auf dem Pi mit versioniertem Schema; Tagesstände werden nie gelöscht. Exakte Werte (`Decimal`) werden als Text gespeichert. Ablage vorerst auf der SD-Karte, Pfad konfigurierbar für die spätere SSD. Tägliche Sicherung lokal und in R2.

**Transport über einen privaten Cloudflare-R2-Bucket** mit den Bereichen `data/` (schreibt nur der Pi: Manifest, Kerndatei, eine Analysedatei je Aktie, Live-Datei, Auftragsstatus), `inputs/` (schreibt die App: Aufträge, DCF-Annahmen) und `backup/`. Schutz allein über Zugriffsrechte, keine zusätzliche Verschlüsselung. Das Manifest wird zuletzt geschrieben, damit die App nie einen halben Stand sieht. Der Pi behandelt alles unter `inputs/` als unsichere Eingabe und prüft es; `data/` schreibt er bei jedem Export aus der Hauptdatenbank neu.

**Die App liest nur noch.** Sie lädt den Snapshot aus R2 (lokal aus einem Verzeichnis, im Demo-Modus aus einem mitgelieferten synthetischen Snapshot), wählt vorberechnete Varianten, schneidet Zeitfenster zu und zeichnet. Sie ruft weder Yahoo noch das Sheet auf und rechnet nichts; ist der Stand alt oder der letzte Lauf fehlgeschlagen, zeigt sie Alter und Grund. Einen Rückfall auf eigene Abrufe gibt es nicht. Zwei Ausnahmen, beide ohne Netzabruf: Die frei wählbaren Vergleichsfirmen legt die App aus den gespeicherten Vergleichsdaten je Firma übereinander (gemeinsame Handelstage, Start = 100), und ungespeicherte Entwürfe im DCF-Editor rechnet sie sofort selbst; gespeichert und verbindlich gerechnet wird auf dem Pi. Analyse-Themen werden als `ThemeData` gespeichert: Daten plus Zeichenhinweise ohne Bindung an eine Diagramm-Bibliothek (Diagrammart, Reihen, Zonen, Bänder, Markierungen, Farben als CI-Namen). Streamlit zeichnet sie mit Plotly, die geplante Web-App (#208) mit eigenem SVG. Die App bleibt vorerst auf Streamlit Community Cloud mit Google-Login ([0003](0003-login-und-zugriff.md)).

**Quelle bleibt das Sheet** für Depot und Watchlist ([0012](0012-sheet-datenmodell.md)); nur der Leser zieht auf den Pi um.

**Betrieb.** Code-Update auf dem Pi nur nach grünen Tests in einem eigenen Release-Verzeichnis; Warnungen über den bestehenden Telegram-Bot des Relays und als Hinweis in der App. Einzige neue Abhängigkeit ist `boto3` für die S3-Schnittstelle von R2.

## Alternativen

- GitHub-Actions-Cron: kein dauerhafter Speicher, Tagesstände nur über Artefakte oder Commits, öffentliches Repository.
- Zwei Buckets (Ergebnisse nur lesbar für die App): sicherer gegen versehentliches Überschreiben, vom Besitzer zugunsten eines Buckets verworfen; der Pi stellt `data/` bei jedem Lauf wieder her.
- App rechnet bei veralteten Daten selbst: hält den gesamten Abruf- und Rechencode in der App und erschwert den Wechsel des Frontends.
- App auf dem Pi hosten: später möglich, aber dann hinge der Zugriff von unterwegs am Pi und seiner Freigabe ins Internet.

## Konsequenzen

Die Ansichten zeigen den Stand des letzten Laufs, „Heute“ bis zu 15 Minuten alt. Spontane Analysen beliebiger Ticker sind ohne Pi-Lauf nicht mehr möglich (folgen mit dem LLM-Epic über Aufträge). Fällt der Pi aus, bleibt die App mit dem letzten Stand benutzbar. Das Snapshot-Format (Manifest, `core-<hash>.sqlite.gz`, `analysis/<key>-<hash>.sqlite.gz`, Live-Dateien; Objektnamen mit Inhalts-Hash, Manifest zuletzt, `SNAPSHOT_SCHEMA` versioniert) ist die Schnittstelle für das spätere Frontend. Echte Bestände, Sheet-ID und Zugangsdaten stehen nur in `~/.config/depot-backend.env` auf dem Pi und in den Streamlit-Secrets, nie im Repository.

## Referenzen

- Epic #191, Spec `docs/specs/pi-backend.md` (Branch `agents/pi-backend`); Betriebshandbuch [PI_BACKEND.md](../PI_BACKEND.md)
- [0013](0013-analyse-tabs.md)

## Nachtrag (Umsetzung Epic #191)

Umgesetzt wurden:

- Das Pi-Backend (`python -m portfolio_dashboard.backend`) mit den Befehlen `daily`, `live`, `poll`, `export` (inkl. `export --demo`), `publish`, `verify` und `alert` sowie der SQLite-Hauptdatenbank, Prozesssperre (`flock`), Telegram-Warnungen (`alerts.py`), Systemd-User-Units (`deploy/systemd/`), Update- und Installationsskripten (`scripts/backend_update.sh`, `scripts/install_backend.sh`) und dem Szenario-Import (`scripts/import_scenarios.py`).
- R2-Veröffentlichung unter `data/` (Manifest zuletzt, Objektnamen mit Inhalts-Hash, `SNAPSHOT_SCHEMA`, die zwei jüngsten Manifestgenerationen), Auftrags- und Annahmenqueue unter `inputs/` mit Status unter `data/status/<id>.json` sowie tägliche Sicherungen unter `backup/` (mit `results` und `live_quotes` absichtlich geleert).
- Die Streamlit-App liest ausschließlich den Snapshot (R2 im Modus `production`, Verzeichnis im Modus `local`, `src/portfolio_dashboard/demo_snapshot/` im Modus `demo`). Die bisherigen Live-Abruf- und Berechnungspfade der App wurden entfernt; das Secret `[r2]` ersetzt das bisherige Servicekonto-Secret in der App.

Abweichungen bzw. Konkretisierungen gegenüber dem ursprünglichen Entwurf:

- Vor dem Login zeigt die App keine öffentlichen Marktdaten mehr, sondern nur Google-Login und den Hinweis „Marktdaten sind zurzeit nicht verfügbar“ (kein Yahoo- und kein R2-Zugriff vor Login).
- Der Live-Timer (`depot-live.timer`) läuft montags bis freitags 08:00–22:15 Europe/Berlin alle 15 Minuten; asiatische Handelsplätze außerhalb dieses Fensters werden nur im Tageslauf aktualisiert.
- `poll` prüft ab 09:00 Uhr Europe/Berlin zusätzlich auf veraltete Daten nach einem Handelstag an `GER` oder `NYQ` und sendet höchstens einmal täglich die Warnung `stale_data`.
- `export` legt für die Demo einen eingecheckten synthetischen Snapshot unter `src/portfolio_dashboard/demo_snapshot/` ab.

## Nachtrag (Nachholung wöchentlicher Analysedatensätze, #459)

Abweichend vom rein sonntäglichen Rhythmus holt der Analyseabruf einen
wöchentlichen Datensatz auch an anderen Tagen nach, wenn sein letzter
Abrufversuch in `fetches` fehlt, mit einem vorübergehenden Grund endete
(`yahoo_rate_limited`, `access_restricted`, `timeout`, `provider_error`) oder
mindestens sieben Berliner Kalendertage zurückliegt. Dauerhafte Gründe wie
`provider_empty` werden erst wieder regulär sonntags, nach einem
Ergebnistermin oder nach sieben Tagen angefragt.

## Nachtrag: Privates Berichtsarchiv unter `reports/v1/` (#546, #552)

Neben `data/`, `inputs/` und `backup/` nutzt derselbe private Cloudflare-R2-Bucket
(`R2_BUCKET`) ein eigenes, streng isoliertes Präfix `reports/v1/` für die
asynchrone Replikation angenommener KI-Aktienberichte
(`src/portfolio_dashboard/backend/report_r2.py`,
[REPORT_R2_REPLICA.md](../REPORT_R2_REPLICA.md)):

- **Lokaler Master auf `hal`:** Alle Lese- und Schreibzugriffe (inklusive
  PDF-Abrufen) laufen gegen die private SQLite-Datei `analysis_reports.sqlite3`
  (`REPORTS_DIR`). R2 dient ausschließlich als wiederherstellbare Sekundärkopie;
  es gibt keinen Live-Failover und keinen zweiten Schreiber.
- **Präfix-Isolation und Schlüssel:** Objekte heißen ausschließlich
  `reports/v1/<32-hex-report_id>.json`. Der Replikationsadapter darf weder
  `data/`, `data/live/` noch `backup/` lesen, schreiben oder löschen. Es gibt
  keine öffentlichen ACLs, keine signierten URLs und keine Browser-Zugangsdaten.
- **Aufbewahrung und Löschmarkierungen:** Rohdaten unter
  `<DEPOT_INPUTS_DIR>/adhoc/` verfallen nach 24 Stunden. Berichte und
  DCF-Revisionen bleiben dauerhaft erhalten. Bestätigte Löschungen ersetzen
  das Objekt durch eine inhaltsfreie Löschmarkierung (`kind: "deleted"`) und
  schützen bei einer isolierten Wiederherstellungsprobe (`rehearse_restore`)
  über `replica_tombstones` gegen das Wiederbeleben älterer Kopien.
- **Keine automatische Rückwirkung:** Eine Wiederherstellung aus `reports/v1/`
  läuft nur in einen leeren isolierten Zielspeicher und legt weder
  `watchlist_intents` noch `replica_ops` an. Hinweise zur späteren
  Journal-Migration (#477–#482) stehen in
  [PRIVATE_WATCHLIST.md](../PRIVATE_WATCHLIST.md#lokale-sicherung-isolierte-r2-wiederherstellung-und-477482).
