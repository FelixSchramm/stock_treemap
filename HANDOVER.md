---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- PR #295 wurde als `9d01e3c` in `agents/pi-backend` gemergt (Review-Fixes in `ad83e6a`). Issue #213 ist geschlossen.
- PR #296 wurde als `e606d4c` in `agents/pi-backend` gemergt (Review ohne blockierende Befunde; `ruff`, AC3-Grep und 3.248 Tests bestanden). Issue #214 ist geschlossen.
- PR #297 wurde als `814c7a5` in `agents/pi-backend` gemergt (Review-Fixes in `764e09b`; `ruff`, `tests/test_handbook.py` 22 passed, AC2-Grep, AC3-Links und 3.248 Tests bestanden; Folge-Issue #298 für vorbestehende veraltete Doku-Stellen). Issue #207 ist geschlossen.

## In progress

- Keine offenen Arbeiten; alle Issues in der Liste auf `agents/pi-backend` sind abgeschlossen.

## Open questions

- Soll die anonyme Startseite vor dem Login (ohne Secrets/R2-Zugriff) dauerhaft nur Login + „Marktdaten sind zurzeit nicht verfügbar“ zeigen, oder später öffentliche Marktdaten aus R2 lesen? Aktuelle konservative Annahme gemäß ADR 0014: kein Yahoo-Abruf und kein R2-Zugriff vor Login.

## Next step

- Keine weiteren Relay-Issues offen. Vor der Umstellung/Übernahme in `main` die offenen Fragen und den Besitzer-Abnahmelauf gemäß `docs/PI_BACKEND.md` klären; Folge-Issue #298 separat bearbeiten.
