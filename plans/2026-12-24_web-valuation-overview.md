# „Innerer Wert“ in der Web-App: Übersicht, Kennzahlen, Matrix (#236)

1. Texte und Matrix-Filter der Streamlit-Ansicht nach `valuation_overview.py`
   ziehen, damit der Web-Server sie ohne Streamlit nutzt.
2. `GET /api/valuation` filtert und sortiert auf dem Server, weil Kennzahlen und
   Matrix der Auswahl folgen. Tests vergleichen mit dem Streamlit-Demo.
3. Ansicht ohne Unternehmensauswahl und Steuerleiste; Testsuite und Ruff prüfen,
   bei 390 px und 1280 px in Chromium ansehen.
