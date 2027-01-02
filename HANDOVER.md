---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

## Done

- Issue **#502** is closed. [PR **#724**](https://github.com/FelixSchramm/stock_treemap/pull/724) merged after review fixes (Cloud Run start steps, result of the check after switching off, costs, settings test) and a green full GitHub suite. It was the last issue in the list.

## In progress

- Nothing.

## Next step

- `DONE`: all issues of the epic are merged into `agents/private-hosting`. Nothing is online; the guide for the owner is `docs/HOSTING.md`.

## Open questions

- Owner: choice of the provider (ADR 0020) and of the storage key. A second bucket needs a code change in the worker and a change to ADR 0014.
- Follow-up **#721** tracks the wait for all analysis files before the first hosted data response.
