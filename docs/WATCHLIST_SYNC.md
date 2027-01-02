# Watchlist-Synchronisation und Abgleich (#545)

`src/portfolio_dashboard/watchlist_sync.py` verbindet die dauerhafte
Ausgangswarteschlange (`watchlist_intents` in `analysis_reports.sqlite3`,
[ANALYSIS_REPORT_STORE.md](ANALYSIS_REPORT_STORE.md)) mit dem
Opt-in-Schreibadapter ([WATCHLIST_WRITER.md](WATCHLIST_WRITER.md)).
Alle Zustandsanzeigen und Protokollzeilen bleiben inhaltsfrei (opake IDs, feste
Fehlercodes, Zeitstempel und Zähler — keine Berichte, Namen, Symbole, ISINs,
Arbeitsmappen-IDs oder Zugangsdaten).

Mit `PORTFOLIO_SOURCE=journal_db` schreibt derselbe Ablauf in die
[Journaldatenbank](BOOKING_MCP.md#korrekturen-watchlist-und-manuelle-kurse) statt ins Sheet.

## Sperren und Ausführung

- **Eigene Einzel-Schreiber-Sperre:** `watchlist_sync.lock` im konfigurierten
  `REPORTS_DIR` (`wait_seconds=0`), streng getrennt von `adhoc/llm.lock`,
  `adhoc/archive.lock` und `<DEPOT_DB_PATH>.lock`. Parallele Abläufe liefern
  sofort `status="busy"`, ohne Modellläufe oder Depot-Aktualisierungen zu
  blockieren.
- **Unabhängiges Kommando:**
  - `python -m portfolio_dashboard.backend watchlist-sync [--limit N]` führt
    genau einen begrenzten Abbau ohne Modell-, Depot- oder R2-Abhängigkeit aus
    (z. B. auch für bestätigte Importe).
  - `python -m portfolio_dashboard.backend watchlist-sync --status` zeigt den
    kompakten inhaltsfreien Status ohne Schreibversuch oder
    Schreibschlüssel.
  - `python -m portfolio_dashboard.backend watchlist-sync --retry <INTENT_ID>`
    reiht einen pausierten oder wartenden Auftrag zur Live-Prüfung neu ein,
    ohne die KI erneut zu starten.
  - `python -m portfolio_dashboard.backend watchlist-sync --cancel <INTENT_ID>`
    bricht einen noch nicht abgesendeten Auftrag ab. Bereits abgesendete
    Aufträge werden verweigert und müssen zuerst abgeglichen werden.
- **Worker-Anbindung:** `backend adhoc` ruft nach `run_assessments` einmalig
  einen begrenzten Abbau außerhalb von `llm.lock` auf, ohne dass
  `ADHOC_LLM_ENABLED=1` erforderlich ist.

## Wiederholungen, Abgleich und Pausen

- **Vorab-Prüfung:** Vor jedem möglichen Schreiben liest der Koordinator das
  Sheet schreibgeschützt (`inspect_membership`). Bereits vorhandene Einträge
  werden direkt als `done` abgeschlossen, ohne `dispatched_at` zu setzen oder
  ein `POST` zu senden.
- **Transiente Fehler vor dem Schreiben:** Ausschließlich gesicherte
  Vorab-Lesefehler (`sheet_timeout`, `sheet_transport_error`,
  `sheet_rate_limited`, `sheet_unavailable` ohne `written_ranges`) und eine nicht
  verfügbare Journaldatenbank (`journal_db_unavailable`) werden mit
  begrenztem Backoff wiederholt: **1 Minute, 5 Minuten, 30 Minuten**, danach
  Pause (`failed` / `paused`).
- **Sofortige Pause:** Berechtigungs- und Zugangsdatenfehler, Konflikte,
  mehrdeutige externe Änderungen, nicht unterstützte Layouts, volle Bereiche
  sowie unsichere Antworten (`unknown`) pausieren sofort mit passender
  `recovery_action` (`fix_credentials`, `fix_layout`, `reconcile`,
  `manual_review`). Der Abruf gespeicherter Berichte bleibt davon unberührt.
- **Abgesendete Aufträge und Abstürze:** Vor jedem `ensure_membership`-Aufruf
  speichert der Koordinator `dispatched_at` atomar. Nach verlorener Antwort
  oder Prozessabbruch prüft der nächste Lauf zuerst das frische Sheet
  schreibgeschützt:
  - `ALREADY_PRESENT` -> Abschluss als `done` ohne erneutes Anhängen.
  - `ADD_WATCHLIST_EXISTING_INSTRUMENT` -> ergänzt nur die fehlende
    Watchlist-Zeile, ohne das bestehende `Instrumente`-Blatt oder manuelle
    Zeilen zu überschreiben.
  - Nicht beweisbares Ergebnis -> sofortige Pause (`uncertain_previous_write` /
    `reconcile`); kein blindes Anhängen.
- **Keine Atomizität gegen fremde Schreiber:** Der Koordinator serialisiert
  ausschließlich eigene Schreiber und bricht bei beobachteten Abweichungen ab.

## Mitgliedschaftsbeobachtung

Nach autoritativen, erfolgreichen und vollständigen Sheet-Aktualisierungen
(`SnapshotStatus.COMPLETE`, nicht aus dem Cache, ohne `watchlist_row_limit`,
`cached_holdings_snapshot`, `FALLBACK`-Zeilen oder `invalid_isin`-Warnungen)
gleicht `observe_watchlist_membership` (u. a. am Ende von `depot-watchlist` in
`backend/daily.py`, falls `REPORTS_ENABLED=1` und `REPORTS_WRITER_ENABLED=1`)
stabile Identitäten (`isin:<ISIN>` oder `tuple:<SYMBOL>:<VENUE>:<CURRENCY>`)
gegen `watchlist_confirmed_memberships` ab:

- Fehlgeschlagene, partielle, veraltete oder mehrdeutige Stände sowie
  Zeilenverschiebungen und Identitätskonflikte werden nie als Entfernung
  gewertet.
- Ein bestätigtes Verschwinden mit aktiven verknüpften Berichten erzeugt
  höchstens **eine** offene Besitzerfrage (`watchlist_removal_questions`),
  löscht niemals Berichte, verändert niemals abgeschlossene `done`-Aufträge
  und fügt nie automatisch wieder hinzu.
- Erscheint derselbe Titel erneut, wird eine offene veraltete Frage als
  `invalidated` markiert.

## Migration und Wiederherstellung

Schema v2 in `analysis_reports.sqlite3` ist additiv (siehe
[ANALYSIS_REPORT_STORE.md](ANALYSIS_REPORT_STORE.md#migration-destruktive-schritte-und-wiederherstellung)).
Tests laufen ausschließlich offline mit synthetischen Daten,
`FakeSheetsSession` und temporären Verzeichnissen:
`uv run --locked pytest tests/test_watchlist_sync.py tests/test_analysis_report_store.py -q --disable-warnings`.
