# Ad-hoc-Analyse: Faktenbündel, Skill und Prüfung der LLM-Antwort

[#154](https://github.com/FelixSchramm/stock_treemap/issues/154), Epic
[#148](https://github.com/FelixSchramm/stock_treemap/issues/148)
([Spezifikation](specs/adhoc-analysis.md)). Für die qualitative Einschätzung durch ein
LLM legt dieses Dokument fest, **was das LLM sehen darf** und **wie seine Antwort geprüft
wird**. Python rechnet jede Zahl; das LLM bewertet, zitiert und schlägt Treiber vor.

| Teil | Datei | Aufgabe |
| --- | --- | --- |
| Faktenbündel | [`analysis_bundle.py`](../src/portfolio_dashboard/analysis_bundle.py) | `build_bundle(...)` baut aus vorhandenen Daten ein deterministisches JSON |
| Skill | [`skills/stock-analysis/SKILL.md`](../skills/stock-analysis/SKILL.md) | Vorgehen des LLM und Ausgabevertrag mit vollständigem Beispiel (Englisch) |
| Prüfung | [`analysis_output.py`](../src/portfolio_dashboard/analysis_output.py) | `validate_output(output, bundle)`, nur Standardbibliothek |

Nicht Teil von #154: Auftragswarteschlange, Pi-Worker, CLI-Aufruf, Oberfläche und die
Umrechnung der Treiber in DCF-Annahmen (seit #341: Abschnitt
[Szenarien aus den Treibern](#szenarien-aus-den-treibern-341)). Die Ablage für Aufträge und Ergebnisse beschreibt
der folgende Abschnitt, den CLI-Aufruf der Abschnitt
[Modell-Einschätzung](#modell-einschätzung-155), die Ansicht in der Web-App der Abschnitt
[Web-Oberfläche](#web-oberfläche-156).

## Aufträge und Ergebnisse (#153)

Die Web-App legt Ad-hoc-Aufträge nur lokal auf dem Pi ab und gibt Status und Ergebnis
allein an die Browser-Sitzung heraus, die den Auftrag gestellt hat. Ein Auftrag bleibt
„wartet“, bis ein [Ad-hoc-Lauf](#betrieb-342) ihn bearbeitet (auf dem Pi startet ihn der
optionale Timer, sonst ein Aufruf von Hand) oder der Auftrag abläuft.

| Teil | Datei | Aufgabe |
| --- | --- | --- |
| Ablage | [`backend/adhoc.py`](../src/portfolio_dashboard/backend/adhoc.py) | `AdhocStore`: Dateiformat, Ablauf, Löschen, Aufrufe für den Verbraucher |
| Zugriff | [`request_client.py`](../src/portfolio_dashboard/request_client.py) | `AdhocRequestClient`: Sitzungsschlüssel, Wiederverwendung offener Aufträge |
| API | [`web/server.py`](../src/portfolio_dashboard/web/server.py) | Endpunkte unter `/api/adhoc/` |

### Standardmäßig aus

Die Endpunkte antworten mit 503 („Die Ad-hoc-Analyse ist nicht aktiviert.“), solange
nicht **beides** gesetzt ist: `ADHOC_ENABLED=1` (genau dieser Wert) und
`DEPOT_INPUTS_DIR`. `DEPOT_INPUTS_DIR` muss außerhalb der Snapshot-Verzeichnisse liegen. Der
Demo-Modus hängt von beidem nicht ab: Er beantwortet die Endpunkte immer selbst aus dem
Arbeitsspeicher und schreibt nie in `DEPOT_INPUTS_DIR` ([Demo](#demo)).

### API

| Aufruf | Eingabe | Antwort |
| --- | --- | --- |
| `POST /api/adhoc/requests` | JSON `{"kind": "facts", "ticker": " orcl "}`; bei `assessment` zusätzlich `facts_id` und `consent` | `{"id", "ticker": "ORCL", "capability"}` |
| `GET /api/adhoc/requests/<id>` | Kopfzeile `X-Adhoc-Capability` | `{"id", "status", "label", "reason", "code", "final"}` |
| `GET /api/adhoc/requests/<id>/result` | Kopfzeile `X-Adhoc-Capability` | `{"id", "result"}` mit fertigen Anzeigewerten, sobald der Auftrag `done` ist |
| `POST /api/adhoc/requests/<id>/valuation` | Kopfzeile; JSON mit den [Bestätigungen](#bewertung-einer-sitzung-342) | vorläufiger Report-Satz mit Editor; 422 mit `errors` je Feld, solange etwas fehlt |
| `POST /api/adhoc/requests/<id>/scenarios` | Kopfzeile; `<id>` einer Einschätzung; dieselben Bestätigungen | drei gerechnete Szenarien und ihre Formulare für den Editor |
| `POST /api/dcf/preview` | Kopfzeile; `{"session": {"facts_id", "inputs"}, "draft"}` statt `{"identity", "draft"}` | ungespeicherte Vorschau |

- `kind`: `facts` oder `assessment`. Eine Einschätzung braucht `consent` (`true`) und in
  `facts_id` einen fertigen `facts`-Auftrag derselben Sitzung für dasselbe Kürzel, sonst 422.
- Die drei letzten Aufrufe schreiben nichts. Die Bestätigungen kommen mit jedem Aufruf neu.
- `ticker`: Leerzeichen am Rand fallen weg, Buchstaben werden groß. Danach gelten ein bis
  zehn Zeichen aus `A–Z`, `0–9`, Punkt und Bindestrich, beginnend mit Buchstabe oder
  Ziffer. Sonst 422; geschrieben wird dann nichts.
- `status`: `queued` („wartet“), `running` („läuft“), `done` („fertig“), `failed`
  (auch für abgelehnte Aufträge) oder `conflict` wie bei den Aktualisierungsaufträgen;
  `reason` ist ein deutscher Text, `code` ein fester Fehlercode.
- `POST` nimmt die bestehende Schreibsperre: nur aus dem Tailnet oder vom Pi selbst,
  mit Proxy-Kopfzeile 403.
- Jede Antwort unter `/api/adhoc/` trägt `Cache-Control: no-store` und kein `ETag`.

### Sitzungsschlüssel

Beim ersten Auftrag ohne Kopfzeile erzeugt der Server einen zufälligen Schlüssel
(`secrets.token_urlsafe(32)`) und gibt ihn in der Antwort zurück. Weitere Aufträge
derselben Sitzung senden ihn in `X-Adhoc-Capability`. Der Browser darf ihn nur im
Arbeitsspeicher halten. Er steht nie in Adresse oder Protokoll; die Dateien enthalten
nur seinen SHA-256-Wert.

Ein offener Auftrag derselben Sitzung für dasselbe Kürzel (und dieselben Fakten) wird wiederverwendet (gleiche
`id`); nach `done`, `failed` oder `rejected` entsteht ein neuer. Zwei Sitzungen teilen nie
einen Auftrag. Ohne passenden Schlüssel, für unbekannte und für abgelaufene Aufträge
antworten Status und Ergebnis gleich mit 404.

### Dateiformat

Unter `DEPOT_INPUTS_DIR/adhoc/`, je Auftrag `<uuid4>.json`, Ordner nur für den Besitzer
(0700), Dateien 0600, atomar geschrieben:

| Datei | Schreibt | Inhalt |
| --- | --- | --- |
| `requests/<id>.json` | Web-App | `{"id", "kind", "ticker", "requested_at", "session"}`: `requested_at` ISO 8601 mit Zeitzone, `session` SHA-256 des Sitzungsschlüssels (hex); Art `assessment` zusätzlich `facts_id` und `consent` ([Auftrag](#auftrag)) |
| `status/<id>.json` | Verbraucher | `{"id", "status", "reason"?, "code"?}` mit `status` aus `running`, `done`, `failed`, `rejected` |
| `results/<id>.json` | Verbraucher | `{"id", "result": {…}}` (JSON ohne NaN) |

Ein Verbraucher nutzt `AdhocStore.pending()` (offene Aufträge, älteste zuerst),
`report(id, status, reason=…, code=…)` und `finish(id, result)`; `finish` schreibt erst das
Ergebnis, dann `done`. Für unbekannte oder abgelaufene Aufträge wird nichts geschrieben.

Der gewöhnliche `poll` liest nur `requests/` und `assumptions/` direkt unter
`DEPOT_INPUTS_DIR` und damit keine Ad-hoc-Datei. Nichts davon geht nach R2, ins Sheet
oder in eine Datenbank.

### Ablauf und Löschen

- 24 Stunden nach `requested_at` sind Status und Ergebnis nicht mehr abrufbar.
- Die Web-App löscht abgelaufene Dateien beim Start und danach alle 15 Minuten, auch ohne
  Aufrufe; der Fakten-Worker löscht sie zu Beginn jedes Laufs. Läuft beides nicht oder ist die Funktion abgeschaltet, bleiben die Dateien liegen
  (nicht abrufbar); der Ordner `adhoc/` darf dann gelöscht werden.
- Gelöscht werden nur eigene Dateien: `<uuid4>.json` und Reste abgebrochener
  Schreibvorgänge. Fremde Dateien, Ordner und Verknüpfungen bleiben. Ohne lesbaren Auftrag
  zählen 24 Stunden ab dem letzten Schreiben.

## Fakten-Worker (#340)

[`backend/adhoc_facts.py`](../src/portfolio_dashboard/backend/adhoc_facts.py) verarbeitet auf
dem Pi die offenen `facts`-Aufträge, je Lauf jeden einmal, älteste zuerst. **Standardmäßig ist
kein Dienst und kein Timer aktiv**; optional richtet `./scripts/install_backend.sh --adhoc`
`depot-adhoc.path` und `depot-adhoc.timer` ein ([Betrieb](#betrieb-342)). Von Hand:

```sh
ADHOC_ENABLED=1 DEPOT_INPUTS_DIR=<Eingabeverzeichnis> SEC_USER_AGENT=<Kontakt> \
  uv run --locked python -m portfolio_dashboard.backend adhoc
```

| Variable | Pflicht | Bedeutung |
| --- | --- | --- |
| `ADHOC_ENABLED` | Ja | Nur der Wert `1`; sonst endet der Befehl mit Exitcode 1. |
| `DEPOT_INPUTS_DIR` | Ja | Dasselbe Verzeichnis wie bei der Web-App. |
| `SEC_USER_AGENT` | Nein | Ohne die Kennung gibt es keinen SEC-Abruf; der Grund steht in den Fakten. |

Exitcode 0 heißt, dass der Lauf durchkam; ob ein Auftrag gelang, steht in seinem Status.
Datenbank, Sheet und R2 braucht der Befehl nicht und öffnet sie nicht. Er schreibt nur unter
`DEPOT_INPUTS_DIR/adhoc/` (Status, Ergebnis, `facts.lock`). Der Zwischenspeicher von
yfinance (abgefragte Kürzel) liegt in einem temporären Ordner, der mit dem Lauf verschwindet. Das Listing wird
nirgends eingetragen.

### Ablauf

1. Abgelaufene Dateien löschen. Abgelaufene und fehlerhafte Aufträge lösen keinen Abruf aus.
2. Mit den Yahoo-Metadaten das Listing prüfen: gleiches Kürzel, Aktie, Börsenplatz aus
   `watchlist_sheet.EXCHANGES`, dazu passende Währung.
3. Daten mit `exploration.data.fetch` laden, bei US-Listings auch die Firmendaten der SEC.
4. Das [Faktenbündel](#faktenbündel) bauen, die Jahresabschlüsse und die datierte Aktienzahl
   dazulegen und alles mit `finish` speichern.

Fertige Aufträge werden nicht erneut abgerufen. Ein zweiter gleichzeitiger Lauf endet
sofort. Ein Auftrag, den ein abgebrochener Lauf auf „läuft“ hinterließ, wird als
`interrupted` beendet. Aufträge der Art `assessment` bearbeitet danach derselbe Befehl
([Betrieb](#betrieb-342)).

### Ergebnis

`{"bundle": …, "statements": …, "valuation": {"code", "reason"}}`. `valuation` nennt, warum
der Worker keinen inneren Wert liefert. Er kann Emittentenart und Aktienform nicht prüfen und
erfindet sie nicht. Es gibt deshalb nie einen Report-Satz und nie ein DCF-Ergebnis.

`statements` sind die unveränderten Jahresabschlüsse von Yahoo mit der datierten Aktienzahl.
Daraus baut die [Sitzung](#bewertung-einer-sitzung-342) ihren Report-Satz. `null` steht dort,
wenn ein Teil fehlt oder ungültig ist und bei `issuer_bank`, `issuer_insurer`, `issuer_reit`
und `listing_adr`. Weder Browser noch Modell erhalten dieses Feld.

| Code | Ursache | Reverse DCF |
| --- | --- | --- |
| `identity_unconfirmed` | Normalfall: Emittentenart und Aktienform sind nicht bestätigt. | ja |
| `issuer_bank`, `issuer_insurer`, `issuer_reit` | Branche laut Yahoo | gesperrt |
| `issuer_kind_unknown` | Branche fehlt, oder ein anderer Finanzwert | gesperrt |
| `listing_adr` | Der Yahoo-Name nennt ADR, ADS, GDR oder „Depositary“. | gesperrt |
| `listing_adr_possible` | US-Börsenplatz, aber Sitz nicht nachweislich in den USA | gesperrt |

`listing_adr_possible` trifft auch echte Stammaktien ausländischer Firmen, weil Yahoo ein ADR
meist nicht kennzeichnet. Ist der Reverse DCF gesperrt, steht der Code als Grund in
`rdcf.base_fcf`.

Für SEC-Daten gilt die Regel aus #261: Die Aktienform ist ungeprüft, also gibt es keine
SEC-Meldungen (`edgar_equity_form_unknown`). Die Firmendaten der SEC hängen nicht an der
Aktienform; sie stehen als datierte Fakten im Abschnitt `fundamentals`, wie im Report-Satz nur
die neuesten, höchstens drei lückenlosen Geschäftsjahre. Ist schon das neueste Jahr nicht
eindeutig, fehlen sie mit `edgar_ambiguous_annual_period`. Für erkannte ADRs und
Listings außerhalb der USA entfällt jeder SEC-Abruf.

### Fehlercodes

| Code | Status | Ursache |
| --- | --- | --- |
| `adhoc_not_equity` | `rejected` | ETF, Fonds, Index oder unbekannte Art |
| `adhoc_identity_mismatch` | `rejected` | Yahoo meldet ein anderes Kürzel. |
| `adhoc_unknown_venue` | `rejected` | Börsenplatz fehlt oder wird nicht unterstützt. |
| `adhoc_unknown_currency` | `rejected` | Währung fehlt, ist unbekannt oder passt nicht zum Börsenplatz. |
| `adhoc_data_unavailable` | `failed` | Kürzel unbekannt, Kurse fehlen oder der Abruf scheiterte. |
| `interrupted` | `failed` | Ein früherer Lauf brach ab. |

Das Protokoll nennt bei einem unerwarteten Fehler nur dessen Typ, nie das Kürzel.

### Aufräumen

Jeder Lauf löscht zuerst Dateien, deren Auftrag 24 Stunden alt ist. Um alles sofort zu
entfernen, die Web-App anhalten und den Ordner `DEPOT_INPUTS_DIR/adhoc/` löschen. Nach einem
harten Abbruch kann im temporären Verzeichnis des Systems ein Ordner `adhoc-facts-*` liegen
bleiben; auch er darf gelöscht werden.

## Modell-Einschätzung (#155)

[`backend/adhoc_llm.py`](../src/portfolio_dashboard/backend/adhoc_llm.py) lässt die Fakten
eines fertigen `facts`-Auftrags einmal von der lokalen `claude`-CLI einschätzen:

```python
run_assessment(store, request_id, environ, *, timeout_seconds=900, daily_limit=5)
```

`run_assessments(store, environ)` ruft sie für jeden offenen Auftrag einmal auf; das tut nur
der [Ad-hoc-Lauf](#betrieb-342), standardmäßig kein aktiver Dienst, Timer oder Endpunkt
(optional `depot-adhoc.timer` über `./scripts/install_backend.sh --adhoc`).

Der Prozess meldet sich mit dem Abo-Token des Eigentümers aus `CLAUDE_CODE_OAUTH_TOKEN` an;
andere Zugangsdaten (etwa API-Schlüssel) erhält er nicht.

### Einstellungen

| Einstellung | Vorgabe | Bedeutung |
| --- | --- | --- |
| `ADHOC_LLM_ENABLED` | aus | Nur der Wert `1` erlaubt Modellstarts, unabhängig von `ADHOC_ENABLED`. |
| `CLAUDE_CODE_OAUTH_TOKEN` | fehlt | Abo-Token für die Anmeldung der `claude`-CLI; fehlt es oder ist es leer, endet der Auftrag mit `login_missing`, ohne Prozessstart. |
| `PATH` | – | Hier wird das Programm `claude` gesucht. Name, Argumente und Modell stehen fest im Code. |
| `timeout_seconds` | 900 | Zeitlimit; danach endet die ganze Prozessgruppe. |
| `daily_limit` | 5 | Modellstarts je Kalendertag in Berlin. |

### Auftrag

Ein Einschätzungsauftrag liegt wie jeder andere unter `requests/<id>.json`, hat die Art
`assessment` und zwei weitere Felder: `facts_id` (Auftrag, dessen Fakten das Modell lesen
darf) und `consent` (`true` nur nach ausdrücklicher Zustimmung zu genau diesem Lauf).
`AdhocStore.add(ASSESSMENT_KIND, ticker, session, facts_id=…, consent=…)` legt ihn an.

Das Ergebnis des `facts`-Auftrags muss das Faktenbündel im Feld `bundle` enthalten. Der
Runner liest es selbst aus der Ablage, damit niemand ein fremdes Bündel übergeben kann.
Auftrag, Faktenauftrag und Bündel müssen dasselbe Kürzel nennen, beide Aufträge zur selben
Sitzung gehören und noch gültig sein.

### Was das Modell sieht

- Auf der Standardeingabe das Faktenbündel, beschränkt auf eine Positivliste von
  Abschnitten und Feldern. Es fehlen der Abschnitt `dcf` (seine Werte folgen aus
  persönlichen Annahmen) und Qualitätshinweise auf manuelle Ergänzungen oder offene
  Bestätigungen. Die Antwort wird gegen genau dieses gekürzte Bündel geprüft.
- Als Systemprompt den Text des Skills, einen festen Zusatz (keine Werkzeuge, kein Web,
  nur URLs aus dem Bündel; Aussagen aus Modellwissen zitieren `identity.name` und sind
  damit nicht belegt) und die [Prognosejahre](#prognosejahre-356).
- Nichts weiter. Der Prozess läuft ohne Shell und ohne Werkzeuge in einem neuen, leeren
  Ordner, der zugleich sein `HOME` ist. Der Runner versucht danach, den Ordner zu löschen.
  Der Prozess erbt keine Umgebungsvariablen. Neben den festen Minimalwerten (`HOME`, `TMPDIR`,
  `PATH`, `LANG`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`) erhält er allein
  `CLAUDE_CODE_OAUTH_TOKEN` – also keinen API-Schlüssel. Er lädt weder
  Projektanweisungen noch Einstellungen oder MCP-Server.

### Prognosejahre (#356)

Der Zusatz nennt Bewertungsstichtag (Tag des Modelllaufs, UTC), das Basisjahr und die
Geschäftsjahresenden der Jahre 1 bis 5 nach derselben Regel wie die
[Umrechnung](#szenarien-aus-den-treibern-341) (`first_year_end_after`, `year_period`). Er
sagt, dass `revenue_growth[0]` das gesamte Wachstum vom Basisjahr bis Jahr 1 ist, und nennt
die noch nicht berichteten Jahre dazwischen. Das Basisjahr ist das neueste `revenue.FY…`
des Bündels. Fehlt ein solcher Fakt, steht im Zusatz, dass das Geschäftsjahresende
unbekannt ist, und er nennt kein Jahr. Hat ein Umsatzfakt kein lesbares Stichtagsdatum,
endet der Auftrag mit `facts_invalid`, ohne Modellstart.

Gerechnet wird erst beim Anzeigen, bis zu 24 Stunden später. Fällt der Beginn eines
Geschäftsjahrs dazwischen, ist Jahr 1 dort schon das folgende Jahr.

### Ablauf und Grenzen

- Es läuft höchstens ein Auftrag, gesichert durch `adhoc/llm.lock`. Die Sperre des
  Backends bleibt frei; `poll` wartet nie auf die CLI. Ein zweiter Aufruf liefert `busy`,
  sein Auftrag bleibt „wartet“.
- Jeder Auftrag startet das Modell höchstens einmal; ein weiterer Aufruf liefert den
  gespeicherten Ausgang. Liegt zu denselben Fakten schon eine Einschätzung vor, wird ein
  neuer Auftrag abgelehnt. Nach einem Fehler ist ein neuer Auftrag möglich.
- Der Worker liest abgeschlossene Einschätzungen für die Duplikatprüfung einmal pro
  Sperrabschnitt ein und ergänzt neue Abschlüsse direkt. Zur Archivierung gibt er
  `adhoc/llm.lock` frei. Beim nächsten Sperrabschnitt liest er den Stand erneut ein.
- `adhoc/llm_starts.txt` enthält je Start des Tages eine Zeile. Auch fehlgeschlagene Starts
  zählen. Wer den Ordner `adhoc/` löscht, setzt den Zähler zurück.

### Ergebnis

`{"output", "facts_id", "model", "skill_version", "as_of", "completed_at", "warnings"}`:
die geprüfte Antwort mit ihren Zitaten, die ID des zugehörigen Faktenauftrags,
Modell, Skill-Version, Zeitpunkt des Bündels, Abschlusszeitpunkt in UTC und die
nicht blockierenden Befunde (`web_sourced_number`) als `{"code", "path", "detail"}`.
Neue Einschätzungen des Runners verlangen `schema_version` 2 mit dem Abschnitt
`opportunities`.

### Fehlercodes

`rejected` heißt: Es wurde kein Modell gestartet.

| Code | Status | Ursache |
| --- | --- | --- |
| `llm_disabled` | `rejected` | `ADHOC_LLM_ENABLED` ist nicht `1`. |
| `consent_missing` | `rejected` | Der Auftrag enthält keine Zustimmung. |
| `facts_unavailable` | `rejected` | Fakten unbekannt, abgelaufen, nicht fertig oder aus einer anderen Sitzung (bewusst nicht unterschieden). |
| `facts_invalid` | `rejected` | Bündel unvollständig, andere Schemaversion oder anderes Kürzel. |
| `duplicate_request` | `rejected` | Zu diesen Fakten liegt bereits eine Einschätzung vor. |
| `runner_unavailable` | `rejected` | `claude` steht nicht im `PATH`, oder die Skill-Datei fehlt. |
| `login_missing` | `rejected` | `CLAUDE_CODE_OAUTH_TOKEN` fehlt oder ist leer. |
| `daily_limit_reached` | `rejected` | Tageslimit erreicht. |
| `interrupted` | `failed` | Ein früherer Lauf brach ab, zum Beispiel durch einen Neustart; er wird nicht wiederholt. |
| `cli_failed` | `failed` | Die CLI ließ sich nicht ausführen oder endete mit einem Fehlercode (steht im Grund). |
| `cli_timeout` | `failed` | Zeitlimit überschritten. Der Code bleibt auch bei einem Fehler während der anschließenden Bereinigung erhalten. |
| `invalid_output` | `failed` | Antwort unlesbar, größer als 64 KiB oder mit blockierendem Befund; der Grund nennt nur die Codes der Befunde. |

Nur als Rückgabewert, ohne geschriebenen Status: `expired_input` (Auftrag unbekannt oder
abgelaufen) und `busy`.

## Betrieb (#342)

Alles ist standardmäßig aus und wird einzeln eingeschaltet:

| Schritt | Wirkung |
| --- | --- |
| `ADHOC_ENABLED=1` und `DEPOT_INPUTS_DIR` für die Web-App | Bedienelemente und Endpunkte |
| `python -m portfolio_dashboard.backend adhoc` ([Aufruf](#fakten-worker-340)) von Hand oder per optionalen Units `depot-adhoc.path` und `depot-adhoc.timer` | bearbeitet einmal die offenen Faktenaufträge, danach die offenen Einschätzungen |
| zusätzlich `ADHOC_LLM_ENABLED=1` für diesen Befehl | erlaubt Modellstarts; sonst endet jede Einschätzung mit `llm_disabled` |
| `~/.config/claude-token.env` (Modus `0600`) | hält `CLAUDE_CODE_OAUTH_TOKEN`; nur `depot-adhoc.service` lädt sie als optionale `EnvironmentFile=-` |

Eine Einschätzung setzt fertige Fakten voraus. Eine neue Analyse braucht deshalb **zwei
Läufe**: einen für die Fakten und nach der Zustimmung im Browser einen für das Modell. Mit
Timer startet der Pi beide von selbst.
Mit den optionalen Units startet ein neuer Auftrag den Dienst sofort, auf demselben Weg wie
[`poll`](PI_BACKEND.md#aktualisierungsaufträge); ein Auftrag während eines Laufs löst danach
einen weiteren aus. Der Timer prüft alle fünf Minuten als Reserve. Ist der Dienst dann noch
aktiv, läuft die bestehende Instanz weiter.

Für den Timer in `~/.config/depot-backend.env` den Schalter `ADHOC_ENABLED=1` und dasselbe
`DEPOT_INPUTS_DIR` wie für die Web-App setzen. Für Modellstarts zusätzlich
`ADHOC_LLM_ENABLED=1` setzen. Der Dienst findet `claude` beispielsweise in
`~/.local/bin`. Die optionale Datei `~/.config/claude-token.env` mit Modus `0600` anlegen,
bevor der Token als `CLAUDE_CODE_OAUTH_TOKEN=<Abo-Token>` eingetragen wird.

**Timer einrichten und prüfen:** `scripts/install_backend.sh` installiert und aktiviert
mit `--adhoc` Timer und Pfad-Unit und installiert den zugehörigen Dienst. Die Option ist mit
`--web` kombinierbar.

```sh
./scripts/install_backend.sh --adhoc
systemctl --user list-timers 'depot-*'
journalctl --user -u depot-adhoc.service -n 100
```

Die Fakten laufen auch ohne Token-Datei. Fehlt bei ansonsten gültiger Modellkonfiguration
der Token, endet die Einschätzung mit `login_missing`. Der Ad-hoc-Lauf und `poll`
verwenden getrennte Sperren. `TimeoutStartSec=5400` lässt Platz für fünf Modellstarts à
900 Sekunden plus Faktenabruf.

**Grenzen:** höchstens fünf Modellstarts je Tag, 15 Minuten je Start, 24 Stunden je Auftrag,
drei Kürzel je Browser-Seite. Die Ansicht fragt 20 Minuten nach dem Status; danach das Kürzel
erneut wählen, solange der Auftrag gültig ist.

**Abschalten:** Timer und Pfad-Unit mit
`systemctl --user disable --now depot-adhoc.timer depot-adhoc.path` deaktivieren
und einen laufenden Dienst mit `systemctl --user stop depot-adhoc.service` (von Hand mit
Strg+C) beenden; der unterbrochene Auftrag endet beim nächsten Lauf als `interrupted`.
`ADHOC_LLM_ENABLED` weglassen verhindert Modellstarts. `ADHOC_ENABLED` entfernen und die
Web-App neu starten schaltet Bedienelemente und Endpunkte ab. Danach darf
`DEPOT_INPUTS_DIR/adhoc/` gelöscht werden.

## Bewertung einer Sitzung (#342)

[`analysis_session.py`](../src/portfolio_dashboard/analysis_session.py) verbindet die
Jahresabschlüsse des Fakten-Workers mit den Bestätigungen einer Browser-Sitzung zu einem
vorläufigen Report-Satz. Eine gespeicherte Aktie braucht es dafür nicht. Der Weg gespeicherter
Aktien ist unverändert.

Nichts ist vorausgewählt oder vorausgefüllt. Fehlt eine Angabe, wird nichts gerechnet, und der
Grund steht am Feld:

| Angabe | Zulässig |
| --- | --- |
| Emittentenart | nur „Kein Finanzunternehmen“; Bank, Versicherer und REIT sperren |
| Aktienform | nur „Stammaktie, kein ADR“ |
| Stammaktienklassen | nur „Genau eine“ |
| EBIT-Definition, Splitbasis, Leasing, Gesamtprüfung | je ein Häkchen |
| Steuersatz je Geschäftsjahr, überschüssige Liquidität, nichtoperative Vermögenswerte, Vorzugs- und Minderheitsansprüche, Verwässerung | eigener Wert nach den Regeln der [manuellen Ergänzung](PRIVATE_SCENARIOS.md); auch eine 0 muss eingetragen werden |

- Eine Angabe des Anbieters steht als Hinweis unter dem Feld und wird nie von selbst übernommen.
- Banken, Versicherer, REITs und ADRs laut Yahoo sowie Listings ohne verwertbare Abschlüsse
  erhalten statt des Formulars den Grund. `issuer_kind_unknown` und `listing_adr_possible`
  sperren nur den Reverse DCF; hier entscheidet die Bestätigung.
- Jedes Ergebnis trägt den Hinweis `session_confirmed_inputs`: bestätigt für diese Sitzung,
  weder extern geprüft noch gespeichert.
- Eine geänderte Angabe nimmt die Bestätigung samt Vorschau zurück. Ein Entwurf passt nur zu
  dem Kürzel, den Fakten und Werten, mit denen er geöffnet wurde, sonst 409.

**Szenarien des Modells:** Nach Einschätzung und Bestätigung rechnet die App die
[drei Szenarien](#szenarien-aus-den-treibern-341) und zeigt Wert je Aktie, letzten Schlusskurs
und Sicherheitsmarge. „Für diese Sitzung übernehmen“ schreibt die Annahmen in den Editor der
Vorschau; das eigene Häkchen bleibt offen. Der Server prüft dabei erneut Sitzung, Ablauf,
Fakten und Antwort. Eine abgelaufene oder fremde Sitzung erhält 404.

Bestätigungen und Annahmen liegen nur im Arbeitsspeicher der Seite. Sie überstehen einen
Wechsel der Ansicht, aber weder ein Neuladen noch das Verdrängen durch ein viertes Kürzel.

## Web-Oberfläche (#156)

Die Ansicht gibt es im Demo-Modus
(`uv run --locked python -m portfolio_dashboard.web --demo`) und auf einem Server, der sie
[eingeschaltet](#betrieb-342) hat.

| Teil | Datei | Aufgabe |
| --- | --- | --- |
| Ansicht | [`web/static/js/adhoc.js`](../src/portfolio_dashboard/web/static/js/adhoc.js) | Kürzelfeld, Auswahl, Status, Tabellen, Bestätigungen, Zustimmung, Übernahme |
| Anzeigewerte | [`web/views/adhoc.py`](../src/portfolio_dashboard/web/views/adhoc.py) | `listing_view`, `session_view`, `assessment_view`, `proposal_view` und der Demo-Ersatz `DemoAdhocClient` |

### Bedienung

- In **Technik**, **Fundamental** und **Sentiment** steht unter der Firmenauswahl das Feld
  „Ticker ad hoc“ (nicht bei „Innerer Wert“, das keine Firmenauswahl hat). Nach „Ad hoc
  laden“ ist das Kürzel gewählt und steht in der Auswahl unter „ad hoc“.
- „Einschätzung zu … vorbereiten“ lädt die gewählte Firma aus Depot, Watchlist oder
  Standardauswahl als Ad-hoc-Kürzel. Übermittelt wird nur ihr geprüftes öffentliches Kürzel,
  weder Herkunft noch Bestand oder Annahmen. Ohne geprüftes Kürzel fehlt der Knopf.
- Höchstens drei Kürzel; ein viertes verdrängt das älteste samt seinen Eingaben. Kürzel und
  Sitzungsschlüssel liegen nur im Arbeitsspeicher: Neu laden verwirft alles. Nichts davon
  kommt in die Adresse, den Browserspeicher oder das Sheet.
- Bei gewähltem Ad-hoc-Kürzel sind Vergleich, Währung, Renditebasis und Zeitraum
  ausgeblendet.
- Der Status wird alle zwei Sekunden abgefragt, bis der Auftrag fertig oder fehlgeschlagen
  ist, höchstens 20 Minuten lang und nur, solange die Ansicht des Kürzels angezeigt wird.
  Nach 20 Minuten steht dort „Status unbekannt – später neu laden“.
- Auf einem echten Server (`adhoc.live` in `GET /api/companies`) erklärt die Ansicht den
  Stand: Ein wartender Auftrag startet von selbst, mit den Units aus [Betrieb](#betrieb-342) sofort; die Fakten
  brauchen etwa eine Minute, das Modell einige Minuten. Wartet ein Auftrag fünf Minuten
  nach dem Absenden noch, steht dort, dass der Lauf auf dem Pi nicht aktiv zu sein scheint
  und der Auftrag gültig bleibt; der Hinweis verschwindet mit dem nächsten Zustand. Er kann
  auch erscheinen, während der Lauf noch an einem früheren Modellstart arbeitet. Die Demo
  zeigt diese Zusätze nicht.
- Über der Zustimmung steht auf einem echten Server „Höchstens fünf Einschätzungen pro
  Tag.“. Ist das Limit erreicht oder fehlt die Anmeldung auf dem Pi, nennt die Ansicht genau
  das und zeigt keinen Inhalt des Modells.
- Die Fakten stehen je Abschnitt in einer Tabelle mit Wert, Stand und Quelle; ein fehlender
  Wert ist „n. v.“ mit Grund.
- Die Bewertung ist die ungespeicherte Vorschau des DCF-Editors, ohne Knopf zum Speichern;
  sie erscheint erst nach den [Bestätigungen](#bewertung-einer-sitzung-342).
- „Analyse anfordern“ ist erst nach dem eigenen, nie vorausgewählten Häkchen aktiv. Die
  Antwort trägt „LLM-Einschätzung, keine geprüfte Kennzahl“, Modell, Skill-Version, Stand
  der Fakten und je Aussage ihre Quellen; eine Zahl, die nur eine Webquelle belegt, ist
  markiert. Vor der Anzeige wird die Antwort wie im Runner erneut geprüft. Eine abgelehnte
  Antwort zeigt nur „Ergebnis verworfen: …“ und keinen Inhalt des Modells. Über der
  Treibertabelle steht, dass der erste Wert beim Umsatzwachstum das gesamte Wachstum seit dem
  letzten berichteten Geschäftsjahr ist (#409).

### Demo

`DemoAdhocClient` ersetzt Ablage und Pi-Worker: Die Aufträge bleiben im Arbeitsspeicher des
Servers, jede Statusabfrage rückt einen Auftrag einen Schritt weiter (wartet, läuft, fertig).
Fakten, Modellantwort und Bewertung sind erfunden; es gibt keinen Netz- oder Modellaufruf.
`ADHOC_ENABLED` und `ADHOC_LLM_ENABLED` spielen keine Rolle. Bewertungsstichtag ist der Stand
der erfundenen Fakten, damit die Demo nicht veraltet.

| Kürzel | zeigt |
| --- | --- |
| `ETF` | nicht unterstützt |
| `FEHLER` | Datenabruf scheitert |
| `BANK` | keine Bewertung |
| `VERWORFEN` | Einschätzung verworfen |
| jedes andere | Fakten, Bewertung und Einschätzung |

### Prüfung der Darstellung

Am 25.12.2026 lief der ganze Weg der Demo mit Playwright 1.65.3 und dem headless Chromium bei
390 und 1280 Pixeln Breite, jeweils hell und dunkel: Angebot zur gewählten Firma, Kürzel `ORCL`,
leeres Formular (Fehler je Feld, kein Editor), Bestätigung, Einschätzung, Übernahme der
Szenarien, Vorschau. In allen vier Varianten gab es keinen waagerechten Überlauf, keinen
Eintrag im Browserspeicher und als einzige Konsolenmeldung die erwartete Antwort 422 auf das leere
Formular. Danach erhielten die Auswahlfelder die Größe der
Eingabefelder und die Übernahme eine Meldung; diese beiden Änderungen wurden bei 390 Pixeln hell
und 1280 Pixeln dunkel erneut geprüft.

## Faktenbündel

```python
build_bundle(analysis, report_set, reconciliation, valuation_results, sec_events, *, as_of, company_facts=None)
```

| Parameter | Inhalt |
| --- | --- |
| `analysis` | Snapshot des gewählten Listings aus `exploration.data.fetch` (oder `demo_bundle`) |
| `report_set` | gewählter `FundamentalReportSet` oder `None` |
| `reconciliation` | `SourceMismatch` (EDGAR gegen yfinance) und `RestatementHint`; leer = keine, `None` = kein Abgleich |
| `valuation_results` | `ScenarioValuationSet` der drei Szenarien oder `None` |
| `sec_events` | `FilingEvent`s oder `None`; der Grund steht dann in `analysis["errors"]["sec_events"]` |
| `as_of` | Zeitpunkt des Bündels mit Zeitzone; zugleich Stichtag der Qualitätsprüfung |
| `company_facts` | normalisierte SEC-Firmendaten eines Listings ohne bestätigte Identität, also ohne `report_set` ([Fakten-Worker](#fakten-worker-340)) |

Das Bündel löst keine Anbieterabrufe aus. Ergebnis: `schema_version` 1, `as_of`,
`ticker`, `synthetic` und `sections`. `dumps(bundle)` erzeugt den kanonischen Text
(sortierte Schlüssel, kein NaN); gleiche Eingaben ergeben byte-gleiches JSON.

### Fakten

Jeder Fakt hat `id`, `value`, `unit`, `period`, `source` und `as_of`. Ein fehlender
Wert ist `null` mit `reason` (zum Beispiel `not_in_provider_metadata`,
`missing: SEC EDGAR companyfacts: no annual fact for …`), nie 0. Einheiten:
Währungscode (volle Einheiten), `<Währung>/share`, `fraction` (0,12 = 12 %), `x`,
`shares`, `count`, `years`, `days`. `period` ist `{"date"}`, `{"start", "end"}` oder
bei Jahreswerten zusätzlich `label`; aktuelle Werte haben `null`.

Geschäftsjahre heißen `FY<Endjahr>` (`fund.ebit.FY2025`). Enden zwei Jahre im selben
Kalenderjahr (52/53-Wochen-Jahre), steht das volle Enddatum in der ID
(`FY2022-01-01`), damit IDs eindeutig bleiben.

| Abschnitt | Inhalt | Quelle |
| --- | --- | --- |
| `identity` | Ticker, Yahoo-Name, Börsenplatz, Handels- und Berichtswährung | Snapshot |
| `price` | Schluss der letzten abgeschlossenen Sitzung, 52-Wochen-Hoch/-Tief der Schlusskurse (kürzere Historie: `null`), aktueller Börsenwert ([Schlusskurs und Live-Kurs](#schlusskurs-und-live-kurs-264)) | Snapshot |
| `fundamentals` | Anbieterbelege des Report-Satzes je Feld und Periode mit `published_at` und `reference` (EDGAR: Konzept und Accession-Nummer); EDGAR ist für US-Emittenten primär | `report_set` |
| `revenue` | Jahresumsatz und Veränderung zum Vorjahr (nur bei aufeinanderfolgenden Jahren und positivem Vorjahr) | Snapshot |
| `reconciliation` | Toleranz, Abweichungen EDGAR/yfinance (`.deviation`, `.edgar`, `.yfinance`), Restatements (`.old`, `.new`) | `reconciliation` |
| `multiples` | aktuelle Multiples aus den Yahoo-Metadaten, historisches KGV (`pe_history.<Datum>`) | Snapshot |
| `estimates` | Analystenschätzungen für Gewinn je Aktie und Umsatz (laufendes und nächstes Jahr), Kursziele | Snapshot |
| `reverse_dcf` | Regeln von Thema 27: impliziertes FCF-Wachstum je Eigenkapitalrendite 8–12 %, bei FCF ≤ 0 der implizierte FCF in Jahr 3; mit Annahmen als Fakten | Snapshot |
| `dcf` | je Szenario Wert je Aktie, Zielpreis, Terminalwertanteil oder `blocked: <Codes>` | `valuation_results` |
| `sec_events` | Meldungen der letzten 365 Tage mit Formular, Items, Kennzeichen „kritisch“ und Link | `sec_events` |
| `data_quality` | `issues_at(as_of)` des Report-Satzes mit `blocking` | `report_set` |

Der Reverse DCF verlangt dieselbe Währung für Cashflow und Börsenwert; sonst steht
`currency_mismatch` als Grund. Steht in `analysis["errors"]["reverse_dcf"]` ein Code, wird
nicht gerechnet, und der Code ist der Grund.

### Schlusskurs und Live-Kurs (#264)

Yahoo liefert während der Handelszeit als letzte Tageszeile den noch offenen Tag, also
einen Live-Kurs. `price.last_close`, `price.high_52w`, `price.low_52w` und der Kurs der
Prüfung im Reverse DCF zählen ihn nicht. Sie stammen aus der letzten **abgeschlossenen**
Sitzung zum Abrufzeitpunkt des Snapshots (`analysis["retrieved_at"]`, nicht `as_of`) nach
dem Börsenkalender des Handelsplatzes, mit derselben Regel wie im Tab Technik
([TECHNICALS.md](TECHNICALS.md)). An verkürzten Handelstagen zählt der Schluss ab der
früheren Schlusszeit ([PRICE_PERIODS.md](PRICE_PERIODS.md#verkürzte-handelstage)).

| Grund | Bedeutung | Letzter Schluss |
| --- | --- | --- |
| `history_shorter_than_52_weeks` | Historie deckt 52 Wochen nicht ab; Hoch und Tief fehlen | bleibt |
| `unexpected_gap` | im 52-Wochen-Fenster fehlen Handelstage; Hoch und Tief fehlen | bleibt |
| `missing_current_close` | die Zeile der letzten abgeschlossenen Sitzung fehlt; kein älterer Kurs ersetzt sie | fehlt |
| `calendar_incomplete` | Handelsplatz oder Zeitraum ohne Kalender, oder eine spätere Zeile an einem handelsfreien Tag | fehlt |
| `invalid_history`, `exchange_timezone_mismatch` | ungültige oder doppelte Tageskurse; Börsenzeitzone passt nicht zum Handelsplatz | fehlt |

`price.market_cap`, die Multiples und die Kursziele bleiben die aktuellen Angaben des
Anbieters. Weicht der Börsenwert um mehr als 5 % von Aktienzahl × letztem Schlusskurs ab,
auch wegen einer großen Bewegung am laufenden Tag, steht im Reverse DCF
`market_cap_inconsistent`. Thema 27 der Aktienanalyse rechnet weiter mit der letzten
Tageszeile und kann deshalb während der Handelszeit vom Bündel abweichen.

### Datenschutz

Das Bündel liest nur Felder einer festen Positivliste. Nie hinein gelangen:
Sheet-Bezeichnungen (`analysis["name"]`), Vergleichslistings und deren Fehler,
Depotdaten in der Sitzung, Eingabeversionen (enthalten den Besitzer-Digest),
Belegreferenzen der Identität, manuelle Ergänzungen und ihre Begründungen,
Szenariotexte, Bestätigungsreferenzen und die `source_references` der DCF-Ergebnisse.
Ein Test legt Markierungen in ein synthetisches Depot und in diese Felder und
durchsucht das JSON.

## Skill

`skills/stock-analysis/SKILL.md` (Englisch, Skill-Version 3) beschreibt das Bündel,
das Vorgehen nach Value-Investing (Geschäftsmodell, Burggraben, Fundamentaldaten,
Multiples, Lesen des DCF, Sicherheitsmarge), die Plausibilitätsprüfungen
(Einmaleffekte, Quellenabweichungen, Restatements, unplausible Annahmen), die
Websuche nach aktuellen Ereignissen mit URLs, drei Treibervorschläge und den
Ausgabevertrag. Jahr 1 ist das erste Geschäftsjahr, das nicht vor dem Bewertungsstichtag
beginnt; `revenue_growth[0]` ist das gesamte Wachstum vom letzten berichteten Geschäftsjahr
bis Jahr 1, auch über ein noch nicht berichtetes Jahr hinweg. Alle Texte der Antwort sind
deutsch. Das JSON-Beispiel ist auf das
synthetische Demo-Bündel abgestimmt; ein Test liest es aus der Datei und prüft es.

## Ausgabevertrag und Prüfung

Die Antwort ist ein JSON-Objekt mit `schema_version` 2 (Legacy-Version 1 bleibt
lesbar, fehlendes `opportunities` wird dann ausdrücklich begründet und nie aus
einem positiven Szenario abgeleitet), den Abschnitten `summary`, `business_model`,
`opportunities`, `risks`, `plausibility`, `events` (Listen von Aussagen) und
`scenario_drivers` (je ein Treibersatz für `cautious`, `base`, `optimistic`). Eine
Aussage ist `{"text", "fact_ids", "urls"}`.

`validate_output` liefert `Finding(code, path, detail)` in Dokumentreihenfolge. Die
Antwort gilt als gültig, wenn kein Befund `blocking` ist; nur `web_sourced_number`
blockiert nicht.

| Code | Bedeutung |
| --- | --- |
| `invalid_output`, `unsupported_schema_version` | kein Objekt bzw. andere Schemaversion |
| `missing_section`, `invalid_section` | Pflichtabschnitt fehlt oder hat den falschen Typ |
| `invalid_statement` | Text fehlt, `fact_ids`/`urls` sind keine Textlisten |
| `uncited_statement` | weder `fact_ids` noch `urls` |
| `unknown_fact_id` | ID nicht im Bündel |
| `insecure_url`, `invalid_url` | `http://` bzw. kein `https://` mit Host |
| `unverified_number` | Zahl im Text passt zu keinem zitierten Fakt |
| `web_sourced_number` | Zahl nur durch eine URL belegt (zulässig, markiert) |
| `missing_scenario`, `missing_driver`, `invalid_driver` | Szenario oder Treiber fehlt, falscher Typ, nicht fünf Jahreswerte oder Zahl außerhalb des Float-Bereichs |
| `driver_out_of_bounds_<treiber>` | Treiber außerhalb der Grenzen |
| `growth_not_below_wacc`, `roic_not_above_growth` | g ≥ WACC bzw. ROIC ≤ g |

### Zahlen im Text

- Eine Zahl muss einem zitierten Fakt auf 0,5 % relativ (bezogen auf den Fakt)
  entsprechen. „EBIT von 22,0 Mrd. USD“ passt zu 21 950 000 000 (0,23 %), „25 Mrd.“
  nicht.
- Formate: deutsch und englisch (`1.234,5`, `1,234.5`, `12,3`). `1.234` und `1,234`
  sind mehrdeutig; beide Lesarten zählen. Unlesbare Token wie `1.2.3` passen nie.
- Prozent (`%`, „Prozent“, „percent“) vergleicht als Bruch und als Prozentwert.
  Skalen: `Tsd.`, `Mio.`, `Mrd.`, `Bio.`, `Milliarden` usw., angehängt `k`, `m`, `mn`,
  `bn`, `tn`, `x`. In Spannen („8–12 %“, „5 bis 7 Mio.“) übernimmt die erste Zahl die
  Einheit der zweiten.
- Vorzeichen zählen nicht; Verluste stehen im Wortlaut.
- Keine Zahlen sind Jahre von 1900 bis 2100, Datumsangaben (`31.12.2025`,
  `2025-12-31`, `12/31/2025`, „31. Dezember“, „December 31, 2025“), an Buchstaben
  geklebte Token (`10-K`, `Q3`, `FY2025`, `COVID-19`, `5G`, „52-Wochen-Hoch“) und
  Nummern nach „Item“. Ein per Bindestrich angehängtes Skalen- oder Prozentwort bleibt
  ein Betrag und wird geprüft („40-Milliarden-Programm“, „30-Prozent-Anteil“).
  Alle anderen Zahlen werden geprüft, auch kleine Anzahlen; der Skill verlangt dafür
  Zahlwörter.
- Ist eine Zahl nicht durch einen Fakt gedeckt, die Aussage aber durch eine gültige
  `https`-URL, entsteht `web_sourced_number`, sonst `unverified_number`.

### Treiber

| Treiber | Grenze |
| --- | --- |
| `revenue_growth` | fünf Werte, je > −1 |
| `ebit_margin` | fünf Werte, je −1 bis 1 |
| `tax_rate` | 0 bis unter 1 |
| `da_pct_revenue`, `capex_pct_revenue` | ≥ 0 |
| `nwc_pct_revenue_change` | endliche Zahl |
| `wacc` | 0,04 bis 0,20 |
| `terminal_growth` | 0 ≤ g < WACC |
| `sustainable_roic` | > g |
| `investment_phase_reason` | `null` oder Text |
| `rationale` | Aussage wie oben |

WACC, g, ROIC und Margen folgen dem Issue; Steuerquote, D&A, Capex und Umsatzwachstum
spiegeln den Eingabevertrag des DCF ([DCF-Rechner](DCF_CALCULATION.md)), damit eine
spätere Umrechnung nicht scheitert. Die Begründung darf die eigenen Treiberwerte des
Szenarios wiederholen; Zahlen in `investment_phase_reason` prüft dieselbe Regel mit
den Zitaten der Begründung.

## Szenarien aus den Treibern (#341)

[`analysis_scenarios.py`](../src/portfolio_dashboard/analysis_scenarios.py) rechnet die
Treiber einer Modellantwort gegen einen `FundamentalReportSet` in drei vorläufige
DCF-Szenarien um. Das Modul speichert nichts, ruft nichts ab und startet kein Modell. Die
Web-App ruft es über die [Sitzung](#bewertung-einer-sitzung-342) auf.

`analysis_scenarios(output, bundle, report_set, price=..., policy=...)` prüft zuerst und
rechnet dann mit `calculate_scenarios` und `compare_scenarios_to_price`
([DCF-Rechner](DCF_CALCULATION.md), [Kursvergleich](PRICE_COMPARISON.md)). `bundle` ist das
Faktenbündel, das das Modell erhalten hat; `policy.as_of` ist zugleich der
Bewertungsstichtag t = 0.

| Code (`AnalysisScenarioError`) | Auslöser; es wird nichts gerechnet |
| --- | --- |
| `invalid_analysis_output` | blockierender Befund oder eine Antwort, die auch der [CLI-Aufruf](#modell-einschätzung-155) verwirft (Größe, `NaN`, unlesbare Zeichen) |
| `analysis_input_mismatch` | das Bündel gehört zu einem anderen Kürzel als der Report-Satz |
| `revenue_base_unavailable` | kein passender Basisumsatz |

**Basisumsatz** ist der neueste Jahresumsatz `revenue.FY…` des Bündels. Er muss positiv
sein, in der Berichtswährung vorliegen und zum letzten Geschäftsjahr des Report-Satzes
gehören (Stichtage höchstens 10 Tage auseinander). Ein älteres Jahr ersetzt ihn nie.

Die fünf Prognosejahre beginnen wie im Szenario-Editor mit dem ersten Geschäftsjahr, das
nicht vor t = 0 beginnt. Liegt dazwischen ein noch nicht berichtetes Jahr, erhält es keine
eigene Rate: Der Umsatz des ersten Prognosejahrs ist Basisumsatz × (1 + Wachstum 1).
`revenue_growth[0]` umfasst deshalb auch dieses Jahr; Skill und Lauf sagen das dem Modell.

| Größe je Jahr t = 1 bis 5 | Rechnung |
| --- | --- |
| Umsatz | Umsatz(t−1) × (1 + `revenue_growth[t]`), Umsatz(0) = Basisumsatz |
| EBIT | Umsatz × `ebit_margin[t]` |
| D&A, Capex | Umsatz × `da_pct_revenue` bzw. `capex_pct_revenue` |
| ΔNWC | `nwc_pct_revenue_change` × (Umsatz(t) − Umsatz(t−1)) |

Im Folgejahr gilt NOPAT₆ = NOPAT₅ × (1 + g) und Netto-Reinvestition = NOPAT₆ × g ÷ ROIC.
D&A wächst mit g, die ganze Netto-Reinvestition steht als Capex über der D&A (ΔNWC = 0).
Nur bei negativem NOPAT₆ steht sie im ΔNWC, weil Capex nicht negativ sein kann; der Rechner
sperrt diesen Fall ohnehin.

- `investment_phase_reason` wird in die Annahmen übernommen und wirkt wie der Grund des
  Eigentümers ([DCF-Rechner](DCF_CALCULATION.md)).
- Ohne `confirmed_at` und `confirmation_reference` gibt es keinen Wert
  (`scenario_confirmation`); das Modul bestätigt nie selbst.
- Das Modell schlägt keine Sicherheitsmarge vor, deshalb gibt es keinen Zielpreis. Die
  angezeigte Sicherheitsmarge ist der Abschlag des Kurses zum Modellwert
  (`discount_to_model_percent`), negativ bei einem Kurs über dem Modellwert.

[`analysis_demo.py`](../src/portfolio_dashboard/analysis_demo.py) liefert mit
`demo_analysis()` ohne Netz ein erfundenes Bündel, eine gültige Antwort und die drei
berechneten Szenarien. Ihr erster Wachstumswert umfasst zwei Jahre (FY2026 und FY2027).

## Tests

`tests/test_request_client.py` (Ablage, Sitzungsschlüssel, Ablauf, Löschen) und
`tests/test_web_requests.py` (API mit nachgebildetem Verbraucher, Abschaltung, Trennung
vom `poll`), offline mit temporären Ordnern und zwei Sitzungen.

`tests/test_backend_adhoc.py` (Listingprüfung, SEC-Regel, gesperrte Emittenten, Sitzung,
Ablauf, keine anderen Schreibzugriffe) mit nachgebildetem Yahoo und SEC.

`tests/test_web_adhoc_session.py` (ganzer Weg über den temporären Eingang: Bestätigungen,
Vorschau, Szenarien, keine Schreibzugriffe, fremde und abgelaufene Sitzung, Modell aus,
unbrauchbare Antwort, Zeitlimit) mit einem gestellten Programm `claude`.

`tests/test_web_analysis.py` (Anzeigewerte, Abläufe und Ablehnungen der Demo) und
`tests/test_web_js.py` (Ansicht im nachgebauten DOM: Zustände, Abfragegrenzen, drei Kürzel,
Zustimmung, Text statt HTML, kein Speichern).

`tests/test_analysis_scenarios.py` (Umrechnung, Ablehnungen, Basisumsatz und die drei
Demo-Szenarien gegen eine eigene Nachrechnung).

`tests/test_backend_adhoc_llm.py` (Freigaben, Datenschutz-Marker, Sperre, Duplikate im
Auftragsstapel, Tageslimit, Zeitlimit, Prüfung der Antwort) mit gestellter Uhr und
einem Skript namens `claude` als einzigem Programm im `PATH`; die echte CLI wird nie gestartet.

`tests/test_analysis_bundle.py` (Byte-Gleichheit, Pflichtschlüssel, Gründe, Abschnitte,
Reverse DCF in beiden Modi, Abgleich, Datenschutz-Marker) und
`tests/test_analysis_output.py` (Skill-Beispiel, Zitate, Zahlenformate, Treiber,
nur Standardbibliothek), beide offline und synthetisch.

## Analyseberichte und Claude-Export (#552)

Dieser Abschnitt führt einen Web-Lauf und einen Export der externen
Claude-Value-Analyse in dasselbe datierte Berichtsarchiv zusammen. Details zu
den einzelnen Bausteinen stehen in [ANALYSIS_REPORT.md](ANALYSIS_REPORT.md),
[ANALYSIS_REPORT_ACCESS.md](ANALYSIS_REPORT_ACCESS.md),
[ANALYSIS_REPORT_IMPORT.md](ANALYSIS_REPORT_IMPORT.md),
[ANALYSIS_REPORT_ROUTES.md](ANALYSIS_REPORT_ROUTES.md),
[ANALYSIS_REPORT_STORE.md](ANALYSIS_REPORT_STORE.md) und
[REPORT_R2_REPLICA.md](REPORT_R2_REPLICA.md).

### Durchlauf: Web-Lauf und Claude-Export im selben Archiv

1. **Web-Einschätzung (automatisch gespeichert):**
   - Der angemeldete Besitzer sendet `POST /api/adhoc/requests` mit
     `kind="assessment"`, Einzel-Zustimmung (`consent=true`) und bestätigtem
     Archivierungshinweis (`archival_notice=true`, sofern `archive` nicht
     ausdrücklich `false` ist).
   - Der Server speichert die Freigabe unter `archival/<job-id>.json` in
     `<DEPOT_INPUTS_DIR>/adhoc/`. Diese Rohdaten verfallen nach 24 Stunden.
   - `python -m portfolio_dashboard.backend adhoc` validiert das Ergebnis und
     überführt es über `analysis_report_capture.py` (außerhalb von `llm.lock`)
     in das Berichtsschema v1 (`origin="web_assessment"`). Das klappt auch,
     wenn der Browser-Tab längst geschlossen ist.
   - Spätere bestätigte DCF-Berechnungen über
     `POST /api/adhoc/requests/{id}/scenarios` erfordern Besitzer-Sitzung und
     `X-Adhoc-Capability` und werden als datierte DCF-Revision an denselben
     Bericht angehängt (ohne Watchlist-Änderung und ohne zweites Modell-Run).
   - Schlägt das Speichern vorübergehend fehl, meldet `archive_status/<job-id>.json`
     den getrennten Zustand `unsaved`; `recover_unarchived_assessments` wiederholt
     begrenzt vor dem 24-Stunden-Ablauf, ohne die KI erneut zu starten.

2. **Claude-Value-Analyse-Export (Vorschau und Bestätigung):**
   - Die externe Claude-Value-Analyse gibt ein abgeschlossenes JSON-Dokument
     nach Schema v1 (`docs/schemas/analysis_report_v1.schema.json`) aus. Das
     geprüfte synthetische Referenzbeispiel liegt in
     [`docs/schemas/analysis_report_v1.example.json`](schemas/analysis_report_v1.example.json)
     und lässt sich direkt mit `decode_report` parsen.
   - Unter `#/import` schickt der Besitzer das JSON zuerst an
     `POST /api/reports/import/preview` (Streaming-Limit `256 KiB`). Die Vorschau
     hat keine dauerhafte Wirkung: Abbrechen legt weder Bericht noch
     Watchlist-Auftrag noch R2-Auftrag an.
   - Die Bestätigung sendet `{"preview_token": "...", "confirmed": true, "report": { ... }}`
     an `POST /api/reports/import/confirm`. Erst hier bindet der Server
     `origin="claude_import"`, den UTC-Archivierungszeitpunkt und den Status
     `provisional` (selbst wenn eine ISIN enthalten ist) und speichert Bericht,
     Watchlist-Auftrag und R2-Auftrag atomar.
   - Ein identischer Wiederholungslauf mit derselben `(origin, run_id)` legt
     keine Dublette an (`created: false`); veränderter Inhalt oder ein bereits
     gelöschter Schlüssel liefert `409`.

3. **Gemeinsames Archiv, DCF-Zuordnung und PDF-Kopien:**
   - Beide Herkünfte erscheinen sortiert nach `completed_at` (mit stabilen
     Tie-Breakern `archived_at` und `report_id`) unter `#/berichte`
     (`GET /api/reports`) und `#/berichte/<id>` (`GET /api/reports/{report_id}`).
   - `scenarios` weist für jede Berechnung `origin`, `as_of` und entweder alle
     drei Fälle (`cautious`, `base`, `optimistic`) mit gemeinsamer Einheit
     (`<CUR>/share`) oder `status: "unavailable"` mit Begründung aus. Spätere
     Web-DCF-Läufe hängen sich als nummerierte Revisionen an den Ursprungsbericht.
   - Jeder private Leser (`private_reader`: direktes privates Netz ohne
     Weiterleitungs-Header, erlaubter `Host`) kann Historie, Details und PDFs
     über `GET /api/reports/{report_id}/pdf` (optional `?revision=<N>` oder
     `?revision_id=<32-hex>`, kein Rückfall auf die neueste Revision) ohne neuen
     Login öffnen. Schreibvorgänge, Importe, Wiederholungen, Konfliktlösungen
     und Entfernungsentscheidungen sind ausschließlich dem angemeldeten Besitzer
     (`require_owner` mit `Origin` und `X-Report-CSRF`) vorbehalten.
   - **Grenze heruntergeladener PDFs:** PDFs werden erst beim Abruf im Speicher
     erzeugt (kein Persistieren, keine externen Links, kein Berichtstext in
     Metadaten). Bereits auf einem Endgerät gespeicherte PDF-Kopien liegen
     außerhalb der App und werden bei einer späteren Berichtslöschung **nicht**
     nachträglich entfernt oder gesperrt.

4. **Verzögerte Besitzerfrage nach Entfernung im Sheet:**
   - Entfernt der Besitzer einen Titel direkt im Google Sheet, fragt die App
     erst nach einem zuverlässigen, vollständigen Refresh (`SnapshotStatus.COMPLETE`,
     nicht aus dem Cache, ohne Limit-, Fallback- oder ISIN-Warnungen) beim
     nächsten Besuch über `GET /api/reports/removal-decisions`.
   - Bis zur ausdrücklichen Antwort bleiben alle verknüpften Berichte erhalten.
   - `POST /api/reports/removal-decisions/{question_id}` erlaubt:
     - `keep`: Berichte dauerhaft behalten, Frage schließen.
     - `dismiss`: Frage zurückstellen ohne Löschen (`watchlist_removal_deferrals`).
     - `delete`: nur mit `confirmed: true`, exaktem `membership_loss_key`,
       exakter `report_ids`-Liste, aktuellen `versions` und zweiter
       Nur-Lese-Prüfung gegen das Sheet.
   - **Ausstehende Löschungen und fremde Sicherungen:** Eine bestätigte Löschung
     entfernt den Bericht sofort lokal (SQLite mit `secure_delete = ON`) und
     reiht eine inhaltsfreie Löschmarkierung (`replica_ops` `delete`,
     `kind: "deleted"` unter `reports/v1/<report_id>.json`) für R2 ein. Solange
     der R2-Abgleich noch nicht gelaufen ist, gilt die Löschung als ausstehend
     (`pending`), und die alte R2-Kopie existiert bis zur Übertragung weiter.
     Frühere Offline-Sicherungen (z. B. lokale `sqlite3 .backup`-Dateien oder
     fremde Backups außerhalb der App) werden nicht umgeschrieben; beim
     späteren Zurückspielen schützt `replica_tombstones` gegen das stille
     Wiederbeleben gelöschter Berichte.

### Kopierbare Export-Anweisung für die Claude Value Analyse

Die externe Drive-Skill-Datei wird hier nicht geändert. Der folgende Block kann
direkt in eine laufende oder künftige Claude-Value-Analyse-Sitzung kopiert
werden, um ein kompatibles Schema-v1-JSON zu erzeugen:

```text
Gib am Ende deiner abgeschlossenen Aktienanalyse zusätzlich genau ein JSON-Objekt
gemäß schema_version 1 aus (keine zusätzlichen Kommentare im JSON-Block, keine
Markdown-Formatierung innerhalb von Textwerten).

Halte dich strikt an dieses geschlossene Format mit genau elf Schlüsseln auf
oberster Ebene (keine Zusatzfelder wie origin, report_id, archived_at oder Status):
1. schema_version: Ganzzahl 1
2. run_id: stabile Lauf-ID matching [A-Za-z0-9][A-Za-z0-9._:-]{0,127}
3. completed_at: UTC-Zeitstempel ISO-8601 (Z oder +00:00)
4. as_of: Datenstand (YYYY-MM-DD oder ISO-8601 UTC)
5. listing: {name, symbol, venue, currency, optional isin, optional share_form: "share"|"adr"}
6. summary: nicht-leere Liste von {text, source_ids}
7. opportunities: Liste von {text, source_ids} (darf leer sein)
8. risks: Liste von {text, source_ids} (darf leer sein)
9. metrics: genau die fünf Schlüssel last_close, market_cap, latest_annual_revenue,
   revenue_yoy_growth, eligible_fcf. Jede Kennzahl enthält value, unit, period
   ({label, start, end}), provenance, as_of, source_ids, reason.
   Fehlt ein Wert, setze value auf null und nenne einen nicht-leeren reason
   (niemals still 0 eintragen); ist ein Wert vorhanden, setze reason auf null.
   - last_close: > 0, unit "<listing.currency>/share"
   - market_cap: > 0, unit ISO-4217
   - latest_annual_revenue: >= 0, unit ISO-4217 (Berichtswährung getrennt)
   - revenue_yoy_growth: > -1, unit "fraction" (z. B. 0.084 für 8,4 %)
   - eligible_fcf: endliche Zahl (auch negativ), unit ISO-4217
10. sources: nicht-leere Liste eindeutiger Quellen
    {id, kind: "filing"|"market_data"|"fundamentals"|"model"|"web", label, url, published_at, reference}.
    Nur absolute https://-URLs ohne Zugangsdaten; Typ "web" erfordert eine URL.
11. scenarios:
    - Wenn drei Szenarien berechnet wurden: status "available", origin, as_of,
      results mit genau den drei Schlüsseln cautious, base, optimistic
      (je {value_per_share >= 0, unit "<CUR>/share" identisch, source_ids}).
    - Sonst: status "unavailable", origin, reason (ohne Feld results).

Verwende keine NaN/Infinity-Werte, keine doppelten Schlüssel und keine
Steuerzeichen. Orientiere dich an docs/schemas/analysis_report_v1.example.json
(vollständig synthetisches Beispiel).
```

### Aktivierung und Abschaltung (reversibel)

- **Vorgabe (aus):** Ohne `REPORTS_ENABLED=1` bleiben Archiv-Routen,
  Besitzer-Login, R2-Replikation und Watchlist-Schreiber vollständig inaktiv.
- **Lesezugriff aktivieren:** `REPORTS_ENABLED=1`, `REPORTS_ALLOWED_HOSTS` und
  `REPORTS_DIR` setzen (ohne `REPORTS_WRITER_ENABLED=1` bleiben alle
  Schreibvorgänge gesperrt).
- **Schreibzugriff aktivieren:** Zusätzlich `REPORTS_WRITER_ENABLED=1` sowie
  die vollständigen `REPORTS_OIDC_*`-Variablen setzen.
- **Watchlist-Schreiber getrennt aktivieren:** Erst nach erfolgreicher
  Trockenprobe `WATCHLIST_WRITER_ENABLED=1`, `WATCHLIST_WRITER_SHEET_ID` und
  den separaten Schlüssel `WATCHLIST_WRITER_CREDENTIALS_FILE` setzen (optional
  `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS=1`).
- **Sofort abschalten (ohne Datenverlust):** Zuerst
  `WATCHLIST_WRITER_ENABLED=0` und `REPORTS_WRITER_ENABLED=0` setzen und
  Dienste neu laden; damit bleiben `GET /api/reports`, Details und PDFs weiter
  lesbar. Für vollständige Abschaltung zusätzlich `REPORTS_ENABLED=0`.
  Gespeicherte Berichte in `analysis_reports.sqlite3` und `reports/v1/` bleiben
  dabei unverändert erhalten.
