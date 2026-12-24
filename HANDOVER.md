---
next_role: REVIEWER
current_issue: 241
current_pr: 331
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## In progress

- #241 – PR #331 (`issue-241-web-service`) is open against `agents/web-app`: `depot-web.service`, `install_backend.sh --web` and `docs/WEB_APP.md`.

## Next step

- `REVIEWER` reviews PR #331.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.
- The full `-n 3` run had one failure in `test_default_company_is_kept_in_the_address_and_tab_links` (web analysis view, untouched by the PR; passes alone and in a 700-test parallel run).

## Open questions

- #241: on the Pi the memory cgroup is disabled, so `MemoryMax=300M` has no effect until the owner enables it (`docs/WEB_APP.md`); the headroom then is small (about 210 MiB anonymous memory with demo data).
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- #329: the web handbook shows formulas as LaTeX source, Streamlit typesets them. The owner decides whether an own LaTeX-to-MathML converter is worth it; otherwise #242 records the deviation.
- #330: the web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`. It is not part of the epic's issue list.
