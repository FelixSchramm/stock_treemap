---
next_role: REVIEWER
current_issue: 214
current_pr: 296
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- PR #295 wurde als `9d01e3c` in `agents/pi-backend` gemergt (Review-Fixes in `ad83e6a`). Issue #213 ist geschlossen.

## In progress

- PR #296 (`issue-214-app-config-runtime-guard`) für Issue #214 ist offen und bereit zum Review (Konfiguration ohne Sheet-Einstellungen, verschobene Runtime-Imports, Subprocess-Import-Guard und Socket-blockierter Tab-Test).

## Open questions

- Soll die anonyme Startseite vor dem Login (ohne Secrets/R2-Zugriff) dauerhaft nur Login + „Marktdaten sind zurzeit nicht verfügbar“ zeigen, oder später öffentliche Marktdaten aus R2 lesen? Aktuelle konservative Annahme gemäß ADR 0014: kein Yahoo-Abruf und kein R2-Zugriff vor Login.

## Next step

- PR #296 (Issue #214) prüfen und nach Freigabe in `agents/pi-backend` mergen.
