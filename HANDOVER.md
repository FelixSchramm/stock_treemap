---
next_role: REVIEWER
current_issue: 242
current_pr: 333
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #241 – PR #331 merged into `agents/web-app` and the issue is closed. `depot-web.service` runs the web app from the current release, `install_backend.sh --web` installs and enables it, `docs/WEB_APP.md` describes operation. Nothing was installed on the Pi (owner). Review fix: ADR 0015 links `docs/WEB_APP.md`.

## In progress

- #242 – PR #333 (branch `issue-242-web-acceptance`) is open and waits for review: `scripts/web_screenshots.py`, its tests and the parity checklist in `docs/WEB_APP.md`.

## Next step

- `REVIEWER` reviews PR #333. The smoke test skips here because no `chromium` is on PATH (not installed); the PR lists the run with Debian's Chromium.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- #241: on the Pi the memory cgroup is disabled, so `MemoryMax=300M` has no effect until the owner enables it (`docs/WEB_APP.md`); the headroom then is small (about 210 MiB anonymous memory with demo data).
- #332: if `publish` fails during an update, `backend_update.sh` does not restart the web service and the next run does not catch up; until fixed, restart it by hand.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- #329 (formulas as LaTeX source) and #330 (no key-figure row) are recorded in the parity checklist; the owner decides whether to fix them.
- The checklist names gaps without an issue: SMA200 count on Depot; glossary, control explanation and default comparisons on the analysis tabs, controls shown on „Signale“ and „Meldungen“; the two refresh notes. The owner decides which become issues.
- The epic's parity check still lacks the owner's side-by-side check with real data and on the iPhone.
