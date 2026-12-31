# Private R2-Replik für Analyseberichte (`reports/v1/`)

Dieses Dokument beschreibt den isolierten R2-Replikationsadapter für angenommene
KI-Aktienberichte (`src/portfolio_dashboard/backend/report_r2.py`, Issue #546).
Er spiegelt Berichtsstände und inhaltsfreie Löschmarkierungen asynchron in den
bestehenden privaten Bucket (`R2_BUCKET`), ohne Snapshot-Veröffentlichungen
(`data/`), Live-Daten (`data/live/`), Datenbanksicherungen (`backup/`) oder
Watchlist-Aufträge zu beeinflussen.

## Grundprinzipien

- **Lokaler Master:** SQLite auf `hal` (`analysis_reports.sqlite3`) bedient
  alle Lesezugriffe (einschließlich PDF-Abrufen) und führt alle Schreibvorgänge
  aus. R2 ist eine asynchrone, wiederherstellbare Sekundärkopie.
- **Präfix- und Schlüssel-Isolation:** Jedes Objekt liegt ausschließlich unter
  `reports/v1/<opaque-id>.json`, wobei `<opaque-id>` die 32-stellige
  kleingeschriebene Hex-`report_id` ist. Vom Aufrufer wählbare Schlüssel,
  Pfadtrenner, Namen, Symbole oder ISINs werden abgewiesen. Der Adapter kann
  weder `data/`, `data/live/` noch `backup/` beschreiben oder löschen.
- **Kein öffentlicher Zugriff:** Es werden weder öffentliche ACLs noch
  signierte/presigned URLs erzeugt, und es gelangen keine Anmeldedaten,
  Roh-Anfragen, Roh-Statements oder Browser-Zugangsdaten in die Payloads.
- **Einzel-Schreiber-Sperre:** `ReportR2Adapter.drain(...)` arbeitet begrenzt
  (`limit`, Standard `20`) unter einer eigenen Sperrdatei `report_r2.lock` im
  Verzeichnis des Berichtsspeichers — getrennt von `watchlist_sync.lock`,
  `adhoc/llm.lock`, `adhoc/archive.lock` und `<DEPOT_DB_PATH>.lock`.

## Versioniertes Umschlagformat (`schema_version = 1`)

- **Aktiver Bericht (`kind = "report"`):** Enthält `schema_version`, `kind`,
  `report_id`, maßgebliche `generation`, `origin`, `run_id`, `archived_at`,
  `created_at`, `payload_sha256`, den bereinigten Schema-v1-Bericht (`report`),
  die getrennte Identitätsverknüpfung samt `original_source` (`identity`) sowie
  alle bestätigten DCF-Revisionen (`dcf_revisions`, aufsteigend nach
  `revision_number`, mit unveränderten `Decimal`-Werten). Maximalgröße:
  `1 MiB` UTF-8.
- **Inhaltsfreie Löschmarkierung (`kind = "deleted"`):** Ersetzt einen
  gelöschten Bericht exakt unter demselben Schlüssel `reports/v1/<report_id>.json`
  und enthält ausschließlich `schema_version`, `kind`, `report_id`,
  `generation` (`>= 2`) und `deleted_at`.

## Konsistenz, Retry und Trennung von Lokal- und Replikstatus

1. Vor jedem `PUT` liest der Adapter das bestehende R2-Objekt gegen. Eine höhere
   Generation im Bucket, ein Konflikt auf derselben Generation oder eine
   vorhandene Löschmarkierung verhindert jedes Überschreiben und jede
   Wiederbelebung gelöschter Berichte.
2. Nach jedem `PUT` — und sofort nach mehrdeutigen Transportfehlern
   (z. B. verlorener Bestätigung) — erfolgt eine Größen-, Byte- und
   SHA-256-Rückleseprüfung sowie vollständige Schema-Validierung.
3. Vor dem endgültigen `acked` wird der autoritative SQLite-Zustand erneut
   geprüft. Wurde der Bericht inzwischen gelöscht oder durch eine neuere
   DCF-Revision aktualisiert, wird der alte Claim verworfen.
4. Vorübergehende Fehler werden mit begrenztem Backoff (`60 s`, `300 s`,
   `1800 s`, `3600 s`, höchstens `max_attempts`) wiederholt und überleben
   Neustarts.
5. `get_replica_status(...)` liefert ausschließlich inhaltsfreie Zähler und
   Einträge. `local_state` (`active`/`deleted`) bleibt getrennt von
   `replica_status` (`pending`/`claimed`/`retryable`/`acked`/`failed`/`superseded`);
   `synced` ist erst `True`, wenn `acked` genau zur aktuellen
   `local_generation` vorliegt.

## Schreibgeschützte Offline-Wiederherstellungsprobe

- `read_all_envelopes()` listet `reports/v1/` vollständig seitenweise auf und
  bricht ohne Teilergebnis ab, sobald Paginierung unvollständig ist, fremde
  oder doppelte Schlüssel auftauchen oder ein Objekt zu groß, beschädigt oder
  inkompatibel ist.
- `rehearse_restore(target_store)` verlangt einen leeren isolierten Zielspeicher
  (`is_empty_for_restore()`), validiert vor dem ersten Schreibvorgang sämtliche
  Objekte, schließt gelöschte Berichte aus, speichert ihre inhaltsfreien
  Löschmarkierungen in `replica_tombstones` (Schema v3) und stellt aktive
  Berichte inklusive Herkunft, Datenstand und DCF-Revisionen wieder her.
- Es werden dabei **keine** Watchlist-Mitgliedschaftsaufträge
  (`watchlist_intents`) und **keine** R2-Upload-Aufträge (`replica_ops`)
  angelegt.
- `verify_restore_against_tombstones(...)` lehnt jedes ältere Replay ab, für
  das eine Löschmarkierung vorliegt.
- Schlägt eine Probe vor oder während der Übernahme in den isolierten
  Zielspeicher fehl, das temporäre Zielverzeichnis verwerfen und die Probe
  gegen ein neues leeres Verzeichnis wiederholen. Produktivspeicher werden
  niemals automatisch überschrieben.
