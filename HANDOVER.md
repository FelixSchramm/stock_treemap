---
next_role: REVIEWER
current_issue: 206
current_pr: 294
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- PR #293 wurde als `a51b0ec` in `agents/pi-backend` gemergt (Review-Fixes in `5800553`). Issue #205 ist geschlossen.

## In progress

- PR #294 (`issue-206-remove-app-legacy-paths`, Commit `910ab37`) setzt Issue #206 um und wartet auf Review.

## Open questions

- Soll die anonyme Startseite vor dem Login (ohne Secrets/R2-Zugriff) dauerhaft nur Login + „Marktdaten sind zurzeit nicht verfügbar“ zeigen, oder später öffentliche Marktdaten aus R2 lesen? Aktuelle konservative Annahme gemäß ADR 0014: kein Yahoo-Abruf und kein R2-Zugriff vor Login.

## Next step

- PR #294 für Issue #206 prüfen (Tests: `3244 passed`, Ruff grün, Netto-Testanzahl `+2`).
