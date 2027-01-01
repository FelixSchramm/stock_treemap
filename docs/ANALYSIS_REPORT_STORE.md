# Privater SQLite-Berichtsspeicher (Schema v4)

Dieses Dokument beschreibt den lokalen, privaten SQLite-Speicher für angenommene
KI-Aktienberichte (`src/portfolio_dashboard/analysis_report_store.py`, Issue #539,
erweitert auf Schema v2 in Issue #545, Schema v3 in Issue #546 und Schema v4 in
Issue #547).
Er ist vollständig getrennt von veröffentlichten Snapshots, der Legacy-Datenbank
`private.sqlite3` (`private_store.py`), der stillgelegten `watchlist`-Tabelle,
dem Ad-hoc-Bereinigungsordner (`DEPOT_INPUTS_DIR/adhoc/`) und öffentlichen bzw.
statischen Verzeichnissen.

## Speicherort und Dateischutz

- Dateiname: `analysis_reports.sqlite3` in einem explizit übergebenen,
  absoluten eigenen Verzeichnis außerhalb von Checkout, `sys.prefix`, `/app`,
  `/tmp`, `web/static`, `public`, `static`, `adhoc`, `*.snapshot`,
  Verzeichnissen mit `private.sqlite3` oder `manifest.json` sowie zusätzlich
  übergebenen `forbidden_roots`.
- Berechtigungen: Verzeichnis `0700`, Datenbankdatei und etwaige Sidecars
  (`-journal`, `-wal`, `-shm`) reguläre Dateien mit `0600`, einem Hardlink und
  passender Eigentümer-UID. Symlinks irgendwo im Pfad oder zu weite Rechte
  führen sofort zum Abbruch (`ReportStoreError`), ohne Fallback auf `/tmp` oder
  ein öffentliches Verzeichnis und ohne automatisches `chmod`.
- Betriebsmodi: `PRAGMA trusted_schema = OFF`, `PRAGMA foreign_keys = ON`,
  `PRAGMA temp_store = MEMORY`, `PRAGMA secure_delete = ON`,
  `PRAGMA synchronous = FULL` und `BEGIN IMMEDIATE` für alle Schreibvorgänge.
  Die Datei nutzt bewusst das Rollback-Journal (`DELETE`), damit gelöschte
  Inhalte sofort überschrieben werden und keine `0644`-WAL/SHM-Sidecars unter
  offener `umask` entstehen.
- Aufbewahrung: Es gibt keine automatische 24-Stunden-Löschung; Berichte,
  Revisionen und Entscheidungen bleiben auch nach Ablauf des Ad-hoc-Fensters
  erhalten.

## Tabellenmodell (Schema v4, `application_id = 0x41525054`)

| Tabelle | Zweck | Inhalt / Besonderheiten |
| --- | --- | --- |
| `report_keys` | Minimale Deduplizierungsmarkierung | `report_id` (32-stellige opake Hex-ID), `UNIQUE(origin, run_id)`, `payload_sha256`, `state` (`active`/`deleted`), monotone `generation >= 1`, Zeitstempel. Kein Berichtsinhalt, kein Listing. Trigger verhindert Rückfall von `generation` oder Reaktivierung nach `deleted`. |
| `report_records` | Aktiver Berichtskopf | Zeitstempel (`completed_at`, `completed_epoch_us`, `as_of`, `archived_at`, `archived_epoch_us`) und Index für stabile Sortierung `completed_epoch_us DESC, archived_epoch_us DESC, report_id ASC`. |
| `report_payloads` | Unveränderlicher Berichtsinhalt | Kanonisches Schema-v1-JSON plus `payload_sha256`. `BEFORE UPDATE`-Trigger blockiert Änderungen; Löschung nur über Kaskade aus `report_records`. |
| `report_identities` | Getrennte Identitätsverknüpfung | `symbol`, `venue`, `currency`, optional `isin`/`share_form`, `identity_status` (`provisional`/`verified`) und unveränderliche `original_source`. Eine ISIN allein setzt niemals `verified`. |
| `report_dcf_revisions` | Optionale DCF-Revisionen | Append-only-Revisionen (`revision_number`, opake `revision_id`, `generation`, `UNIQUE(report_id, idempotency_key)`), kanonisches Szenarien-JSON mit exakten `Decimal`-Strings und `BEFORE UPDATE`-Trigger. |
| `watchlist_intents` | Watchlist-Mitgliedschaftsauftrag | Inhaltsfrei (nur `intent_id`, opake `report_id`, Zustand, Versuche, `claim_token`, Fehlercode). Zustandsübergänge sind per Trigger auf `pending -> claimed -> done/retryable/failed`, `failed -> pending` (nur expliziter Besitzer-Retry) und `-> cancelled` begrenzt; `done` und `cancelled` sind Endzustände. |
| `watchlist_sync_states` | Inhaltsfreier Synchronisationszustand (v2) | 1:1-Erweiterung zu `watchlist_intents` mit `phase` (`queued`/`dispatched`/`paused`/`done`/`cancelled`), SHA-256-`identity_digest` (keine Klartext-Symbole oder ISINs), `retry_step` (0..3), `total_attempts`, `dispatched_at`, `last_attempt_at`, `last_outcome`, `last_error_code` und `recovery_action`. |
| `watchlist_confirmed_memberships` | Bestätigte Mitgliedschaften (v2) | Stabile Identität (`isin:<ISIN>` oder `tuple:<SYMBOL>:<VENUE>:<CURRENCY>`), Herkunft (`app_created`/`observed`), Zustand (`present`/`absent`) und Zeitstempel (`confirmed_at`, `last_seen_at`, `absent_since`). |
| `watchlist_removal_questions` / `watchlist_removal_question_reports` / `watchlist_removal_deferrals` | Offene Entfernungsfragen (v2, v4) | Höchstens eine offene (`pending`) Frage je `identity_key` (partieller Unique-Index `idx_watchlist_removal_one_pending`), verknüpft mit den aktiven betroffenen `report_id`-Werten. Wiedererscheinen setzt `invalidated`; eine gespeicherte Besitzerentscheidung setzt `resolved`. `watchlist_removal_deferrals` (v4) speichert eine vorübergehende Zurückstellung (`dismissed_at`), die bei Auflösung oder Invalidierung gelöscht wird. |
| `replica_ops` | Unabhängige R2-Warteschlange | Inhaltsfrei (nur `op_id`, opake `report_id`, `generation`, `op_type` `upsert`/`delete`, Zustand). Neuere Revisionen und Löschungen markieren ältere offene `upsert`-Aufträge als `superseded`; `delete`-Aufträge können nicht verdrängt werden. |
| `replica_tombstones` | Inhaltsfreie R2-Löschmarkierungen (v3) | Nur `report_id`, monotone `generation >= 2` und `deleted_at`. Trigger `trg_replica_tombstones_monotone` verhindert Rückfälle. Verhindert bei späterem Replay älterer R2-Objekte die Wiederbelebung gelöschter Berichte nach einer Offline-Wiederherstellung. |
| `removal_decisions` / `removal_decision_reports` | Dauerhafte Entfernungsentscheidungen | Unveränderliche Entscheidung (`keep`/`delete`) je eindeutigem `membership_loss_key` und verknüpften opaken `report_id`-Werten (FK auf `report_keys`). |

## Repository-Schnittstelle

`AnalysisReportRepository` definiert die austauschbare Speichergrenze für
späteren gehosteten Speicher; `SqliteAnalysisReportStore` ist die lokale
Einzel-Schreiber-Implementierung:

- `save_report`: speichert Bericht, Identitätslink, Watchlist-Intent und
  R2-`upsert` (`generation = 1`) in einer Transaktion. Wiederholte Lieferung
  derselben `(origin, run_id)` mit identischem normalisierten Payload liefert
  den bestehenden Eintrag (`created = False`); geänderter Payload wirft
  `conflict`, Wiederholung nach Löschung wirft `deleted_replay`.
- `get_report`, `get_report_by_key`, `list_history`: Lesezugriff (per opaker
  `report_id` oder `(origin, run_id)` über den bestehenden
  `UNIQUE(origin, run_id)`-Index ohne Schemaänderung) und begrenzte
  Keyset-Pagination (`limit` `1..200`) nach Analysezeitpunkt absteigend mit
  stabilen Tie-Breakern (`archived_at DESC`, `report_id ASC`). Ältere Importe
  verdrängen niemals neuere Analysen.
- `lookup_report_key`: unterscheidet in einer Lesetransaktion aktive, gelöschte
  und unbekannte Schlüssel. Gelöschte Schlüssel liefern nur eine Löschmarkierung.
- `attach_dcf_revision`, `list_dcf_revisions`, `get_dcf_revision`: fügt
  unveränderliche DCF-Revisionen mit idempotentem Schlüssel an, erhöht die
  `generation` und ersetzt offene ältere R2-`upsert`-Aufträge.
- `claim_intent`, `retry_intent`, `finish_intent` sowie `claim_replica_op`,
  `retry_replica_op`, `finish_replica_op`: atomares Reservieren mit
  `claim_token` und Lease-Ablauf, Wiederholung/Fehlerbehandlung mit kurzem
  Fehlercode und endgültiges Abschließen ohne Replay.
- `delete_report`, `record_removal_decision`, `get_removal_decision`:
  entfernt Bericht, Payload, Identitätslink und DCF-Revisionen, bricht offene
  Watchlist-Aufträge ab (bereits erledigte `done`-Einträge und andere Berichte
  bleiben unangetastet), verdrängt offene `upsert`-Aufträge und erzeugt genau
  einen inhaltsfreien R2-`delete`-Auftrag mit höherer `generation`.

## Migration, destruktive Schritte und Wiederherstellung

- **Schema-Upgrade v3 -> v4:** Rein additiv und ohne destruktive Änderungen:
  legt die leere Tabelle `watchlist_removal_deferrals` an und erweitert
  `trg_watchlist_intents_transition`, sodass explizites erneutes Einreihen
  auch aus `retryable -> pending` zulässig ist. Alle bestehenden v1/v2/v3-Zeilen
  bleiben unverändert erhalten.
- **Schema-Upgrade v2 -> v3:** Rein additiv und ohne destruktive Änderungen:
  legt die leere Tabelle `replica_tombstones` sowie den Trigger
  `trg_replica_tombstones_monotone` an. Alle bestehenden v1/v2-Zeilen und
  Beziehungen bleiben unverändert erhalten.
- **Schema-Upgrade v1 -> v2:** Das Upgrade ist rein additiv und ohne
  destruktive Zeilenänderungen: `trg_watchlist_intents_transition` wird
  transaktional ersetzt (erlaubt `failed -> pending` für expliziten
  Besitzer-Retry) und die Tabellen `watchlist_sync_states`,
  `watchlist_confirmed_memberships`, `watchlist_removal_questions` sowie
  `watchlist_removal_question_reports` (samt Indizes) werden leer angelegt.
  Alle bestehenden v1-Zeilen bleiben unverändert erhalten.
- **Erstschema / Upgrades:** `open` prüft bei bestehenden Dateien zuerst
  schreibgeschützt `PRAGMA user_version`, `PRAGMA application_id`,
  `PRAGMA quick_check`, das exakte DDL gegen `SCHEMAS[version]` und
  `PRAGMA foreign_key_check`. Unbekannte, neuere oder manipulierte Schemata
  brechen ohne Veränderung oder Kürzung ab (`incompatible`/`corrupt`).
  Migrationen laufen geschlossen in `BEGIN IMMEDIATE` zusammen mit der
  Erhöhung von `PRAGMA user_version`.
- **Legacy-Daten:** Es werden keine Daten aus `private.sqlite3` gelesen,
  übernommen oder verändert.
- **Destruktive Schritte:** Die Schema-Upgrades v1 -> v2 und v2 -> v3 enthalten
  keine destruktiven Datenänderungen. `delete_report` (und
  `record_removal_decision` mit `RemovalDecisionKind.DELETE`) löscht Zeilen
  aus `report_records`, `report_payloads`, `report_identities` und
  `report_dcf_revisions` endgültig und überschreibt freigegebene Seiten über
  `PRAGMA secure_delete = ON`. Erhalten bleiben nur die inhaltsfreie
  Deduplizierungsmarkierung in `report_keys`, der abgeschlossene bzw.
  abgebrochene Intent-Status, die R2-`delete`-Operation und ggf. der Eintrag
  in `removal_decisions`.
- **Rollback und Recovery:** Vor jedem Schema-Upgrade den Schreiber stoppen
  und eine konsistente Offline-Sicherung mit `sqlite3 <db> ".backup <ziel>"`
  (Rechte `0600`) anlegen. Schlägt eine Migration fehl, rollt die
  Transaktion (einschließlich `DROP/CREATE TRIGGER` bzw. `CREATE TABLE`)
  vollständig zurück, sodass die vorherige `PRAGMA user_version` unverändert
  bleibt. Ein Rücksprung auf v1- oder v2-Code nach erfolgreichem Upgrade
  erfordert das Zurückspielen der Vorab-Sicherung (älterer Code lehnt eine
  höhere `user_version` ohne Änderung ab). Nach Beschädigung oder
  versehentlichem Löschen niemals leer neu initialisieren, sondern aus der
  Offline-Sicherung oder der privaten R2-Replik (`reports/v1/`, siehe
  `docs/REPORT_R2_REPLICA.md`) wiederherstellen.
  Bei späteren Datenbank-Fixes kann nach bestätigter Löschung zusätzlich
  `VACUUM` ausgeführt werden, um freie Seiten physisch neu zu packen.
