# Plan für #608

1. Fehlende, leere und nur aus Leerzeichen bestehende Anteilsklassen mit direkt erzeugten ETF-Datensätzen prüfen. Erwartet wird jeweils `incomplete_listing` mit der Quellzeile.
2. Die bestehende Vollständigkeitsprüfung um die Textprüfung ergänzen und mit `tests/test_sheet_tables.py` sowie Ruff verifizieren.
