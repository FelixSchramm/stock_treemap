# Buchungen in der Journaldatenbank (#693)

1. Aktivmarker per additiver Migration ergänzen und den schreibenden Import unter der SQLite-Schreibsperre sperren. Upgrade und Integrität an einer temporären Kopie prüfen.
2. MCP-Vorschau und Bestätigung für die Datenbank anbinden. Eingabeprüfung und FIFO wiederverwenden. Einzel- und Sammelbuchungen, Ablauf, veraltete Vorschau und Wiederholung prüfen.
3. Sicherung und Aktualisierung nach dem Commit separat melden. Berechtigungen und Fehlerpfade mit synthetischen Daten prüfen und die betroffenen Tests sowie Ruff ausführen.
