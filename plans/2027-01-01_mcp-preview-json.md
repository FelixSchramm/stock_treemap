# Strikte JSON-Prüfung der MCP-Berichtsvorschau (#634)

1. Doppelte Schlüssel, lange Dezimalzahlen und übergroße Berichte mit synthetischen HTTP-Anfragen nachstellen.
2. Den unveränderten Bericht aus der authentifizierten HTTP-Anfrage lesen und mit dem vorhandenen Berichtsdecoder prüfen. JSON-Objekt und JSON-Text bleiben als Tool-Parameter verfügbar.
3. Ablehnung, Vorschau und Speicherung in beiden HTTP-Protokollpfaden gezielt testen. Die vorhandenen Berichts- und MCP-Tests sowie Ruff ausführen.
