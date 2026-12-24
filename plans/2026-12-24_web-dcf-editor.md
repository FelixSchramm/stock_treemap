# DCF-Editor in der Web-App mit Vorschau und Speichern (#239)

1. Texte und Regeln des Streamlit-Editors nach `valuation_detail.py` bzw.
   `valuation_snapshot.py` ziehen, damit beide Apps dieselben Felder, Prüfungen
   und Sätze verwenden.
2. `web/views/valuation_editor.py`: Formular, Entwurfsvorschau (rechnet mit `dcf`,
   schreibt nichts) und das zu speichernde Dokument.
3. `POST /api/dcf/preview` und `POST /api/assumptions/<Kennung>`; Speichern nur,
   wenn Revision und Datenversion noch zum Snapshot passen (sonst Konflikttext),
   über `LocalRequestClient.submit_assumptions`.
4. `static/js/valuation-editor.js` im Detail-Blatt; Vorschau verzögert, Status des
   Auftrags über die Abfrage aus `refresh.js`.
5. Tests in `test_web_valuation.py` und `test_web_requests.py`, Testsuite, Ruff,
   Ansicht bei 390 px und 1280 px.
