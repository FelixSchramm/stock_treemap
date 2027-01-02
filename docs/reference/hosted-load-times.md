# Ladezeiten des Hosted-Readers

Gemessen am 2. Januar 2027 auf einem Raspberry Pi 5 Model B mit vier Cortex-A76-Kernen, 8 GB RAM, Linux (aarch64) und Python 3.12.16. Der Speicherclient verzögerte jeden GET um 50 ms, auch den Abruf des fehlenden Live-Manifests.

```sh
uv run --offline python scripts/hosted_load_times.py --size small --delay-ms 50
uv run --offline python scripts/hosted_load_times.py --size large --delay-ms 50
```

Die Befehle verwenden die bereits installierte Projektumgebung unter Linux. Jede Zeile misst eine eigene FastAPI-App mit frischem Snapshot-Cache im selben Python-Prozess. Der Testclient ruft die Hosted-Routen mit einer synthetischen Besitzersitzung direkt über ASGI auf. Der Speicherclient liest die Objekte aus lokalen Dateien. Das bildet die GET-Latenz ab, während Netzwerkbandbreite, Browser, statische Folgeabrufe, Imports, Anmeldezeit und Vorbereitung der Fixtures außerhalb der Messung liegen.

Der Kaltstart umfasst App-Aufbau und Lifespan bis zur ersten View-Antwort, abzüglich der Anmeldung. Die Spalte „Erster Abruf“ zeigt den darin enthaltenen ersten GET. Der warme Abruf wiederholt ihn unmittelbar mit derselben App, also innerhalb der 60 Sekunden, in denen der Reader die Manifeste nicht neu liest. Danach kommen zwei Speicherabrufe hinzu, bei 50 ms Verzögerung rund 100 ms. Nach einer neuen Veröffentlichung lädt auch eine laufende App alle geänderten Dateien neu, bevor sie antwortet. Die Antwortgröße gibt die übertragenen Body-Bytes des warmen Abrufs wieder (gzip, wo die App komprimiert). Die Abrufspalten zählen Speicher-GETs je View-Aufruf. Der Spitzen-RSS ist der je Zeile zurückgesetzte Linux-Höchststand des gesamten Prozesses einschließlich Python und nativer Speicherbelegung. Zwischen den Zeilen gibt das Skript die vorherige App samt Snapshot aus den FastAPI-Caches frei. Der Prozess kann bereits zugewiesenen Speicher zur Wiederverwendung behalten.

`small` verwendet den mitgelieferten Demo-Snapshot. `large` ergänzt dessen vier Unternehmen um 196 künstliche Firmen mit Kopien der synthetischen SAP-Analyse unter neuen Schlüsseln. Watchlist und Bewertungsübersicht wiederholen ihre Demo-Zeilen bis 200 Einträge; „Innerer Wert“ zeigt davon 160, weil Fonds und Derivate dort entfallen. Depotbestand, Depotrisiko und Märkte behalten den Umfang der Demo. Die gespeicherte Depotrendite stammt aus 2.000 synthetischen Buchungen. Der Reader verarbeitet die daraus exportierten Ergebnisse. Beide Datensätze verwenden das Tagesformat ohne Live-Overlay.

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
| Dashboard | 76.2 | 11.5 | 3.8 | 872 | 0 | 0 | 217.4 |
| Datenstand | 18940.8 | 18912.1 | 6.9 | 414 | 203 | 0 | 850.4 |
| Start | 18924.9 | 18897.1 | 4.9 | 1311 | 203 | 0 | 850.4 |
| Depotbestand | 19075.5 | 19047.7 | 6.3 | 2832 | 203 | 0 | 853.2 |
| Depotrendite | 19106.6 | 19077.6 | 76.7 | 40896 | 203 | 0 | 854.1 |
| Depotrisiko | 18981.0 | 18952.7 | 5.3 | 1562 | 203 | 0 | 854.1 |
| Watchlist | 19070.3 | 19042.6 | 53.6 | 13381 | 203 | 0 | 853.9 |
| Märkte | 19000.0 | 18972.4 | 7.8 | 5550 | 203 | 0 | 853.9 |
| Unternehmensauswahl | 18941.3 | 18912.1 | 6.3 | 1810 | 203 | 0 | 853.9 |
| Technik | 19007.6 | 18978.4 | 8.0 | 8501 | 203 | 0 | 862.7 |
| Fundamental | 19196.3 | 19168.5 | 15.9 | 14114 | 203 | 0 | 882.1 |
| Sentiment | 19141.5 | 19111.0 | 11.8 | 11238 | 203 | 0 | 924.7 |
| Innerer Wert | 19184.8 | 19156.3 | 282.3 | 16720 | 203 | 0 | 881.1 |
| Handbuch | 546.5 | 518.4 | 18.5 | 45449 | 0 | 0 | 303.7 |

## Empfehlung für #479

Der kalte Einstieg über **Start** verfehlt die Grenze von 10 s: Beim großen Snapshot braucht er 18,9 s. Die anderen datenabhängigen Ansichten durchlaufen beim Kaltstart denselben Aufbau. Der Reader lädt und prüft dabei 200 Analysedateien zusätzlich zu den beiden Manifestabrufen und der Kerndatei. Allein die feste Verzögerung für 203 aufeinanderfolgende GETs ergibt 10,15 s.

Die warmen Abrufe bleiben unter der Grenze von 500 ms. Am langsamsten ist „Innerer Wert“ mit 282 ms; auch mit den zwei Manifestabrufen nach Ablauf der 60 Sekunden (rund 100 ms) läge er darunter.

Für #479 ist damit nur der kalte Einstieg über Start ein Anlass, D1 abzuwägen. Start selbst braucht keine der 200 Analysedateien. Zuerst sollte deshalb #721 umgesetzt werden: Die erste Antwort wartet dann nicht mehr auf diese Dateien, und eine zweite Datenkopie ist dafür nicht nötig. Erst eine neue Messung danach sollte über D1 entscheiden.
