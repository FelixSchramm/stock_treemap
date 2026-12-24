---
next_role: WORKER
current_issue: 242
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #241 – PR #331 merged into `agents/web-app` and the issue is closed. `depot-web.service` runs the web app from the current release, `install_backend.sh --web` installs and enables it, `docs/WEB_APP.md` describes operation. Nothing was installed on the Pi (owner). Review fix: ADR 0015 links `docs/WEB_APP.md`.

## In progress

- Nothing.

## Next step

- `WORKER` implements #242 (`scripts/web_screenshots.py` and the parity checklist in `docs/WEB_APP.md`). The deviations known so far are the #242 entries in `docs/decisions.md`.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- #241: on the Pi the memory cgroup is disabled, so `MemoryMax=300M` has no effect until the owner enables it (`docs/WEB_APP.md`); the headroom then is small (about 210 MiB anonymous memory with demo data).
- #332: if `publish` fails during an update, `backend_update.sh` does not restart the web service and the next run does not catch up; until fixed, restart it by hand.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- #329: the web handbook shows formulas as LaTeX source, Streamlit typesets them. The owner decides whether an own LaTeX-to-MathML converter is worth it; otherwise #242 records the deviation.
- #330: the web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`. It is not part of the epic's issue list.
