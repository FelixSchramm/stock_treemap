---
next_role: WORKER
current_issue: 207
current_pr: null
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- PR #295 wurde als `9d01e3c` in `agents/pi-backend` gemergt (Review-Fixes in `ad83e6a`). Issue #213 ist geschlossen.
- PR #296 wurde als `e606d4c` in `agents/pi-backend` gemergt (Review ohne blockierende Befunde; `ruff`, AC3-Grep und 3.248 Tests bestanden). Issue #214 ist geschlossen.

## In progress

- Kein offener PR.

## Open questions

- Soll die anonyme Startseite vor dem Login (ohne Secrets/R2-Zugriff) dauerhaft nur Login + „Marktdaten sind zurzeit nicht verfügbar“ zeigen, oder später öffentliche Marktdaten aus R2 lesen? Aktuelle konservative Annahme gemäß ADR 0014: kein Yahoo-Abruf und kein R2-Zugriff vor Login.

## Next step

- Issue #207 auf einem neuen Issue-Branch von `agents/pi-backend` bearbeiten.
