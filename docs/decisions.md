# Entscheidungen

- #158 – Der SMA200-Tagesstatus setzt Schlusskurse für alle 200 erwarteten abgeschlossenen regulären Sitzungen voraus.
- #158 – Die Depotbreite folgt Typ- und Kategoriefilter der Tabelle und berücksichtigt auch aktive Positionsgruppen ohne Kachel.
- #159 – Kursmomentum 12–1 nutzt die Kalender- und Lückenregeln aus `price_periods.py` auf Basis der letzten abgeschlossenen Sitzung und bleibt in beiden Tabellen numerisch (Formatierung nur über Styler) mit fehlenden Werten am Ende.
