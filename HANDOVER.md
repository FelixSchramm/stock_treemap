---
next_role: REVIEWER
current_issue: 212
current_pr: 287
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- Issue #201 via PR #284 in `agents/pi-backend` gemergt (`11da04e3d93eda80d31ec2942ed1b3fda8f4a2d0`) und geschlossen.
- Issue #211 via PR #285 in `agents/pi-backend` gemergt (`4fc88e4f2fefc786cc522c9f67eee9a613540c28`) und geschlossen. Review-Fixes (`7b31ae3`) schützten bestehende Quittungsstatus, verhinderten das Speichern bei gemischten gültigen/ungültigen Kopien derselben ID und ergänzten `docs/PI_BACKEND.md`. `uv run --locked ruff check .` und `uv run --locked pytest` (3.134 Tests) grün.
- Issue #202 via PR #286 in `agents/pi-backend` gemergt (`641970d22ce921b9652ed683197bda4d3cca8bba`) und geschlossen. Review-Fixes (`69d9064`) verlangten `ok is True` in `send_telegram`, fingen `sqlite3.Error` in `notify_run_failed` ab, führten Post-Switch-Update-Alerts aus `$CURRENT_LINK` aus und härteten die Restore-/SSD-Schritte in `docs/PI_BACKEND.md` (`stop *.service`, `umask 077`, lokales `mktemp`). `bash -n`, `uv run --locked ruff check .` und `uv run --locked pytest -q` (3.153 Tests) grün.

## In progress

- Issue #212: PR #287 (`issue-212-backend-verify` -> `agents/pi-backend`) offen für Review.
  - Neu: `src/portfolio_dashboard/backend/verify.py`, CLI `verify [--dir <path>]` (Default R2) in `src/portfolio_dashboard/backend/__main__.py`, `scripts/import_scenarios.py`, Abschnitt `Snapshot-Prüfung` und `Umstellung` (inkl. DCF-Szenario-Import) in `docs/PI_BACKEND.md`, `tests/test_backend_verify.py`.
  - Prüfungen: `uv run --locked ruff check .` (`All checks passed!`) und `uv run --locked pytest -q` (`3163 passed, 997 warnings in 582.24s`).

## Next step

- PR #287 (Issue #212) reviewen.
- Hinweis für #205: Der Editor nutzt `store_key(subject.fetch_key)` als `<identity key>` und optionales UUID4-`id` im JSON-Umschlag (siehe `docs/decisions.md`).

## Open questions / assumptions

- `export_demo` schreibt `generated_at = DEMO_TIMESTAMP` (`2026-10-23T12:00:00+00:00`). Konservative Annahme: `verify` prüft die 30-Stunden-Regel ohne Demo-Ausnahme streng gegen `now`; AC1 prüft den Demo-Export gegen `DEMO_TIMESTAMP + 1h` und zusätzlich einen aktuellen Snapshot gegen die echte Uhrzeit (`test_verify_dir_passes_with_wall_clock_now`).
