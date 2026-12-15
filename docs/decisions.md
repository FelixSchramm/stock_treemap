# Entscheidungen

- #158 – Der SMA200-Tagesstatus setzt Schlusskurse für alle 200 erwarteten abgeschlossenen regulären Sitzungen voraus.
- #158 – Die Depotbreite folgt Typ- und Kategoriefilter der Tabelle und berücksichtigt auch aktive Positionsgruppen ohne Kachel.
- #159 – Kursmomentum 12–1 nutzt die Kalender- und Lückenregeln aus `price_periods.py` auf Basis der letzten abgeschlossenen Sitzung und bleibt in beiden Tabellen numerisch (Formatierung nur über Styler) mit fehlenden Werten am Ende.
- #160 – Abstand zum 52-Wochen-Schlusshoch (`technicals.high_52w_distance`) nutzt das inklusive Kalenderfenster `[Stichtag − 52 Wochen, Stichtag]` über alle erwarteten abgeschlossenen regulären Sitzungen (ohne Intraday-Spitzen, ohne Lücken); kürzere Historien erscheinen in Depot/Watchlist als `n. v.` am Sortierende und in Analyse mit ihrem tatsächlichen Startdatum, während die Trend- und Unterstützungsregeln aus #147 unverändert bleiben.
