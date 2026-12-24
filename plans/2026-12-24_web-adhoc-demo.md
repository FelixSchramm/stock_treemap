# Web-App: Ad-hoc-Kürzel und Einschätzung mit erfundenen Daten (#156)

1. `web/views/adhoc.py`: Wertzellen für Faktenbündel und Modellantwort. Im Demo
   nimmt ein nachgebildeter Verbraucher hinter dem Client aus #153 die Aufträge
   an, ganz im Arbeitsspeicher; der echte Eingang nimmt weiter nur `facts`.
2. `static/js/adhoc.js`: Kürzelfeld, höchstens drei Kürzel, Abfrage bis zum
   Endzustand (20 Minuten), Zustimmung, Ansicht. Tabellen, Szenarien und der
   DCF-Editor (ohne Speichern) werden wiederverwendet. Sichtbar nur im Demo.
3. Zustände und Grenzen in `tests/test_web_js.py` und `tests/test_web_analysis.py`
   prüfen; bei 390 px und 1280 px hell und dunkel in Chromium ansehen.
