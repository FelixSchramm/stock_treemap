---
next_role: REVIEWER
current_issue: 199
current_pr: 280
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- Issue #198 ist über PR #279 (`e0b471a`) geprüft, korrigiert (`775ba43`: `shift_months`-Vorzeichen in `_demo_quote`) und nach `agents/pi-backend` gemergt; Issue #198 ist geschlossen.

## In progress

- Issue #199 (Snapshot-Export in ein Verzeichnis, `SNAPSHOT_SCHEMA = 1`, `export --dir` / `export --demo`, eingecheckter Demo-Snapshot) ist in PR #280 (`issue-199-backend-export`, Commit `8361056`) umgesetzt.
- Prüfstand: `uv run --locked ruff check .` grün, `uv run --locked pytest`: 2997 passed.

## Next step

- PR #280 prüfen (insbesondere Dateinamen/Hashes, Schreibreihenfolge, Read-only-Export, AC1–AC5 sowie die Demo-Snapshot-Größe von ~11 MB für die vier `DEFAULT_COMPANIES`-Analysedateien).
