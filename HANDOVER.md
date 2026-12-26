---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/depot-performance
issues: [358, 359, 360, 361, 362, 363, 364, 365, 366, 367]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#358** (ADR 0017, disposal and lot records, performance core): PR #378 merged as `f5030f9`, issue closed (4303 passed, 1 skipped; ruff clean).
- **#359** (time-weighted return, taxes, dividends, yearly figures, sales summary): PR #379 merged as `1a9ee5b`, issue closed (4332 passed, 1 skipped; ruff clean).
- **#360** (price and dividend histories for every traded instrument and five comparison ETFs): PR #380 merged as `9f6d15a`, issue closed (4369 passed, 1 skipped; ruff clean).
- **#361** (nightly step `depot-performance`, snapshot result, demo data): PR #381 merged as `263f002`, issue closed (4379 passed, 1 skipped; ruff clean).
- **#362** (web app: Depot sub-area Rendite): PR #382 merged as `2e18077`, issue closed (4394 passed, 1 skipped; ruff clean).
- **#363** (pure risk core `portfolio_risk.py`): PR #383 merged as `9482658`, issue closed (4429 passed, 1 skipped, 1 timeout under load that passed when re-run, see #384; ruff clean).
- **#364** (optional Sheet tab `Derivate`, nightly step `depot-risk`, snapshot result, demo data): PR #385 merged as `cc6257b`, issue closed (4475 passed, 1 skipped; ruff clean).
- **#365** (web app: Depot sub-area Risiko): PR #386 merged as `cf24da9`, issue closed (4487 passed, 1 skipped; ruff clean).
- **#366** (Watchlist: filter for beaten-down candidates and correlation with the portfolio): PR #387 merged as `dcdd220`, issue closed (4516 passed, 1 skipped; ruff clean).
- **#367** (end-to-end checks, handbook 3.3 and 3.4, documentation): PR #389 merged as `27fa1c7`, issue closed (4535 passed, 1 skipped; ruff clean).

## In progress

- Nothing.

## Next step

- All issues of the epic are merged into `agents/depot-performance`; the epic #357 is still open. The owner checks the real figures (checklist in `docs/DEPOT_PERFORMANCE.md`) and decides about merging the branch into `main`.
- Follow-up outside the epic's issue list: #390 (two rule wordings in ADR 0017).

## Open questions / decisions taken

- A verified listing Yahoo no longer serves stays "n. v." and keeps each run partial until the owner clears `geprueft` (then it is estimated). Assumption for the owner to confirm, documented in ADR 0017 and `docs/PI_BACKEND.md`.
- #362: the gain chart also draws the Nettokäufe line, the literal reading of "the euro charts". Assumption for the owner to confirm; it flattens the gain curves when much more is invested than gained, and a dashed zero line would be the alternative.
- #363: "most volatile position −50 %" is read as one position losing half its value; a short product without leverage data counts as long at its value. Assumptions for the owner to confirm, documented in ADR 0017.
- #364: `fx_kauf` and `fx_jetzt` in the tab `Derivate` are read as foreign currency per euro (like EUR/USD). Assumption for the owner to confirm, documented in `docs/DATA_SOURCE.md`.
- #364: an underlying that was never traded itself has no price series (#360 loads traded instruments only), so above 10 % of the exposure volatility and risk contributions are "n. v.". Loading verified listings of such underlyings would need extra requests; the owner decides.
- #366: the Watchlist has no ISIN, so "held" means the same Yahoo symbol as in `Instrumente`; a held security listed under another symbol still shows as a candidate. The owner decides in #388; documented in ADR 0017.

## Known pitfalls

- Never force-push `agents/depot-performance`.
- The full suite takes about 12 to 16 minutes on the Pi: run it in the background.
- Node-based web tests can hit their 60 s timeout when the Pi is busy (#384); re-run the file alone before looking for a defect.
- CI does not run for PRs against `agents/depot-performance`; the local full suite is the only check.
- Issue PRs target `agents/depot-performance`, not the default branch; the reviewer closes issues manually after merging.
