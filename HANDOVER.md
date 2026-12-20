---
next_role: REVIEWER
current_issue: 213
current_pr: 295
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- PR #294 wurde als `149f10d` in `agents/pi-backend` gemergt (Review-Fixes in `54aad48`). Issue #206 ist geschlossen.

## In progress

- PR #295 für Issue #213 (`issue-213-remove-analysis-valuation-legacy`): Yahoo- und Rechenpfade aus `exploration/view.py`, `valuation_view.py`, `valuation_detail_view.py` sowie verwaiste Aufrufer in `ui.py` entfernt; UI-Tests auf Demo-Snapshot umgestellt; AC1/AC2-Tests ergänzt (`3246 passed`, Baseline `3244`).

## Open questions

- Soll die anonyme Startseite vor dem Login (ohne Secrets/R2-Zugriff) dauerhaft nur Login + „Marktdaten sind zurzeit nicht verfügbar“ zeigen, oder später öffentliche Marktdaten aus R2 lesen? Aktuelle konservative Annahme gemäß ADR 0014: kein Yahoo-Abruf und kein R2-Zugriff vor Login.

## Next step

- PR #295 (Issue #213) reviewen.
