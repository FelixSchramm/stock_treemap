# Geschützte Berichts-Endpunkte (Historie, Details, Löschung, Wiederherstellung)

Dieses Dokument beschreibt die geschützten FastAPI-Endpunkte in
`src/portfolio_dashboard/web/report_routes.py` (Issue #547). Sie machen jeden
gespeicherten Bericht unabhängig von der aktuellen Watchlist-Zugehörigkeit und
dem kurzlebigen Ad-hoc-Auftrag auffindbar und verwaltbar.

## Endpunkte und Zugriffsregeln

Alle Pfade liegen hinter `ReportBoundaryGuard` (nur direktes privates Netz
ohne Proxy-Header, erlaubter `Host`) und `_PrivateNoStore`
(`Cache-Control: private, no-store`, `Referrer-Policy: no-referrer`,
`X-Content-Type-Options: nosniff`, kein `ETag`). Im Demo-Modus werden die
Endpunkte nicht installiert.

| Methode & Pfad | Zugriff | Zweck |
| --- | --- | --- |
| `GET /api/reports` | `private_reader` | Paginierte Übersicht (neueste zuerst), filterbar nach `instrument_id`, `symbol`, `venue`, `currency`, `identity_status`, `limit` (`1..200`), opakem `cursor`. Keine Schreibvorgänge, keine Entfernungsrückfragen. |
| `GET /api/reports/{report_id}` | `private_reader` | Vollständige Details, Herkunft, Zeitstempel, Belege, DCF-Revisionen sowie getrennte Statuswerte für lokalen Speicher, R2-Abgleich und Watchlist (inkl. Konfliktgrund und validierten Lösungsoptionen). Keine Schreibvorgänge, keine Entfernungsrückfragen. |
| `GET /api/reports/{report_id}/pdf` | `private_reader` | Erzeugt im Speicher eine A4-PDF-Kopie (`application/pdf`, sicherer Dateiname `bericht-<id>-rev<N>.pdf` bzw. `-basis.pdf`) aus derselben bereinigten Detailansicht (`src/portfolio_dashboard/report_pdf.py`, Issue #548). Optional genau ein Selektor: `?revision=<N>` (1-basiert) oder `?revision_id=<32-hex>`. |
| `GET /api/reports/removal-decisions` | `require_owner(require_writer=False)` | Nur für den authentifizierten Besitzer: offene Entfernungsrückfragen nach bestätigter Watchlist-Entfernung (optional `?include_deferred=true`). |
| `POST /api/reports/removal-decisions/{question_id}` | `require_owner(require_writer=True)` | Besitzerentscheidung `keep`, `dismiss` (dauerhaft zurückstellen ohne Löschen) oder `delete` (nur mit `confirmed: true`, exakter `membership_loss_key`, exakt angezeigtem `report_ids`-Set, aktuellen `versions` und zweiter Mitgliedschaftsprüfung). |
| `POST /api/reports/{report_id}/delete` | `require_owner(require_writer=True)` | Einzellöschung mit `expected_version` und `confirmed: true`. Lässt andere Berichte und Sheet-Zeilen unberührt und merkt eine inhaltsfreie R2-Löschung (`pending`) vor. |
| `POST /api/reports/{report_id}/retry` | `require_owner(require_writer=True)` | Stellt pausierte oder auf Neuversuch wartende Watchlist-Aufträge (`failed`/`retryable`) erneut in die Warteschlange (`pending`). Ruft niemals Claude auf. |
| `POST /api/reports/{report_id}/resolve` | `require_owner(require_writer=True)` | `dismiss` verwirft einen nicht abgesendeten Watchlist-Auftrag ohne Berichtslöschung. `associate_instrument` verknüpft ein bereits geprüftes, eindeutiges und kompatibles Instrument aus dem aktuellen Katalog und merkt die sichere Watchlist-Übertragung erneut vor. |

## Anzeige im Archiv und im PDF

Die Historie liefert den gespeicherten Firmennamen als `name`. Das Archiv zeigt
ihn in der Überschrift und führt Symbol, Handelsplatz und Währung einmal auf.
Kennzahlen und DCF-Szenarien verwenden in Detailansicht und PDF dieselben Felder
`label` und `display_value` für deutsche Beschriftungen und Zahlenformate.
Für kleine Werte zeigt die Formatierung bei Bedarf mehr Nachkommastellen an,
damit Werte ungleich null erkennbar bleiben. Die exakten Dezimalwerte und
Einheiten bleiben zusätzlich in den JSON-Antworten.

## Sicherheits- und Konsistenzgrenzen

- **Prüfungsreihenfolge:** Berechtigungsprüfungen laufen vor dem Auswerten von
  Query-Parametern, dem Lesen von Anfragekörpern oder jedem Speicherzugriff.
- **Unbekannte / gelöschte IDs:** Liefern `404`; veraltete Versionen,
  abweichende Mengen, bereits abgesendete Aufträge oder mehrdeutige bzw.
  wiedererschienene Watchlist-Zeilen liefern `409`.
- **Keine Sheet-Direktänderungen:** Keine Anfrage darf `geprueft` setzen,
  beliebige Zellen schreiben oder eine Watchlist-Zeile entfernen. Unerwartete
  JSON-Felder werden mit `422` abgelehnt.
- **Entfernungsrückfragen:** Destruktives Löschen über eine
  Entfernungsrückfrage prüft sowohl die aktuelle lokale
  `watchlist_confirmed_memberships`-Lage (inkl. Mehrdeutigkeitsprüfung über
  ISIN/Symbol) als auch eine optionale zweite Nur-Lese-Prüfung
  (`report_membership_checker`) und revalidiert Frage, exaktes ID-Set und
  Versionen atomar in einer SQLite-Schreibtransaktion. Später hinzugefügte
  Berichte werden niemals automatisch mitgelöscht.
- **Kein Snapshot-Fallback:** Die Historie funktioniert auch bei deaktivierter
  KI (`adhoc=None`) und greift niemals auf öffentliche Snapshots oder
  Browser-Caches zurück.
- **PDF-Ausgabe (#548):** Die PDF-Erzeugung nutzt ausschließlich ReportLab-`Canvas`
  mit explizitem Zeilenumbruch und lokal vorhandenen Schriften (bevorzugt
  DejaVu Sans, offline-Fallback Vera) — kein HTML/XML-Parser (`Paragraph`), keine
  entfernten Ressourcen, keine anklickbaren Links und keine temporären Dateien.
  Unbekannte, gelöschte oder zu einem anderen Bericht gehörende Revisionen liefern
  `404` ohne Rückfall auf die neueste Revision; Renderfehler liefern `500` ohne
  Berichtstext in Antwort oder Log.
