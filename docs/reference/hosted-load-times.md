# Ladezeiten des Hosted-Readers

Gemessen am 2. Januar 2027 auf einem Raspberry Pi 5 Model B mit vier Cortex-A76-Kernen, 8 GB RAM, Linux (aarch64) und Python 3.12.16. Der Speicherclient verzögerte jeden GET um 50 ms, auch den Abruf des fehlenden Live-Manifests.

```sh
uv run --offline python scripts/hosted_load_times.py --size small --delay-ms 50
uv run --offline python scripts/hosted_load_times.py --size large --delay-ms 50
```

Die Befehle verwenden die bereits installierte Projektumgebung unter Linux. Jede Zeile misst eine eigene FastAPI-App mit frischem Snapshot-Cache im selben Python-Prozess. Der Testclient ruft die Hosted-Routen mit einer synthetischen Besitzersitzung direkt über ASGI auf. Der Speicherclient liest die Objekte aus lokalen Dateien. Das bildet die GET-Latenz ab, während Netzwerkbandbreite, Browser, statische Folgeabrufe, Imports, Anmeldezeit und Vorbereitung der Fixtures außerhalb der Messung liegen.

Der Kaltstart umfasst App-Aufbau und Lifespan bis zur ersten View-Antwort, abzüglich der Anmeldung. Die Spalte „Erster Abruf“ zeigt den darin enthaltenen ersten GET. Der warme Abruf wiederholt ihn unmittelbar mit derselben App. Die Antwortgröße gibt die übertragenen Body-Bytes des warmen Abrufs wieder (gzip, wo die App komprimiert). Die Abrufspalten zählen Speicher-GETs je View-Aufruf. Der Spitzen-RSS ist der je Zeile zurückgesetzte Linux-Höchststand des gesamten Prozesses einschließlich Python und nativer Speicherbelegung. Zwischen den Zeilen gibt das Skript die vorherige App samt Snapshot aus den FastAPI-Caches frei. Der Prozess kann bereits zugewiesenen Speicher zur Wiederverwendung behalten.

`small` verwendet den mitgelieferten Demo-Snapshot. `large` ergänzt dessen vier Unternehmen um 196 künstliche Firmen mit Kopien der synthetischen SAP-Analyse unter neuen Schlüsseln. Die gespeicherte Depotrendite stammt aus 2.000 synthetischen Buchungen. Der Reader verarbeitet die daraus exportierten Ergebnisse. Beide Datensätze verwenden das Tagesformat ohne Live-Overlay.

## Messwerte

**small** · 4 Unternehmen · 9 Buchungen · 50 ms

| Ansicht | Kaltstart (ms) | Erster Abruf (ms) | Warmer Abruf (ms) | Antwort (Byte) | Speicherabrufe zuerst | Speicherabrufe warm | Spitzen-RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dashboard | 76.6 | 10.8 | 3.3 | 872 | 0 | 0 | 201.0 |
| Datenstand | 574.1 | 545.6 | 2.8 | 414 | 7 | 0 | 235.5 |
| Start | 570.1 | 542.5 | 3.3 | 1311 | 7 | 0 | 236.0 |
| Depotbestand | 588.4 | 560.3 | 5.1 | 2824 | 7 | 0 | 236.0 |
| Depotrendite | 602.5 | 574.2 | 21.9 | 29406 | 7 | 0 | 237.1 |
| Depotrisiko | 598.4 | 570.9 | 3.9 | 1562 | 7 | 0 | 237.6 |
| Watchlist | 574.3 | 546.6 | 5.1 | 3293 | 7 | 0 | 237.9 |
| Märkte | 575.3 | 546.5 | 6.7 | 5550 | 7 | 0 | 238.0 |
| Unternehmensauswahl | 570.0 | 542.6 | 2.7 | 484 | 7 | 0 | 238.1 |
| Technik | 650.5 | 622.8 | 5.8 | 8501 | 7 | 0 | 245.4 |
| Fundamental | 660.3 | 632.7 | 13.7 | 14114 | 7 | 0 | 282.1 |
| Sentiment | 642.7 | 614.0 | 9.6 | 11238 | 7 | 0 | 285.1 |
| Innerer Wert | 621.9 | 593.7 | 18.2 | 4123 | 7 | 0 | 288.0 |
| Handbuch | 600.8 | 572.0 | 19.4 | 45449 | 0 | 0 | 289.6 |

**large** · 200 Unternehmen · 2000 Buchungen · 50 ms

| Ansicht | Kaltstart (ms) | Erster Abruf (ms) | Warmer Abruf (ms) | Antwort (Byte) | Speicherabrufe zuerst | Speicherabrufe warm | Spitzen-RSS (MiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Dashboard | 74.8 | 11.2 | 3.5 | 872 | 0 | 0 | 208.3 |
| Datenstand | 19372.3 | 19344.6 | 4.2 | 414 | 203 | 0 | 835.4 |
| Start | 19320.1 | 19291.8 | 4.9 | 1311 | 203 | 0 | 835.8 |
| Depotbestand | 19440.8 | 19412.6 | 6.3 | 2832 | 203 | 0 | 836.3 |
| Depotrendite | 19386.8 | 19358.6 | 77.0 | 40896 | 203 | 0 | 841.3 |
| Depotrisiko | 19331.7 | 19303.0 | 5.2 | 1562 | 203 | 0 | 840.9 |
| Watchlist | 19293.0 | 19265.5 | 6.5 | 3293 | 203 | 0 | 841.0 |
| Märkte | 19262.3 | 19226.9 | 7.9 | 5550 | 203 | 0 | 840.6 |
| Unternehmensauswahl | 19342.7 | 19315.0 | 6.0 | 1810 | 203 | 0 | 841.0 |
| Technik | 19359.7 | 19332.0 | 8.0 | 8501 | 203 | 0 | 852.0 |
| Fundamental | 19435.4 | 19407.7 | 15.7 | 14114 | 203 | 0 | 864.5 |
| Sentiment | 19383.0 | 19354.1 | 11.0 | 11238 | 203 | 0 | 862.0 |
| Innerer Wert | 19413.8 | 19386.1 | 17.7 | 4123 | 203 | 0 | 853.8 |
| Handbuch | 554.9 | 527.4 | 18.4 | 45449 | 0 | 0 | 238.9 |

## Empfehlung für #479

Der kalte Einstieg über **Start** ist der konkrete Fall für die D1-Abwägung. Beim großen Snapshot braucht Start 19,3 s und überschreitet damit die Grenze von 10 s. Die anderen datenabhängigen Ansichten durchlaufen beim Kaltstart denselben Aufbau. Der Reader lädt und prüft dabei 200 Analysedateien zusätzlich zu den beiden Manifestabrufen und der Kerndatei. Allein die feste Verzögerung für 203 aufeinanderfolgende GETs ergibt 10,15 s.

Das Maximum von 77 ms über alle warmen Abrufe bleibt unter der Grenze von 500 ms. Für #479 sollte eine mögliche zweite Datenkopie daran gemessen werden, wie viele Speicherabrufe sie beim kalten Einstieg einspart.
