---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/depot-usd
issues: [455, 456]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#455** / PR **#457** merged into `agents/depot-usd` (`148483723826c3f1b9b5136a8ac484556e462d03`, issue closed): keep EUR Sheet value when FX rate to EUR is missing in daily and live runs, with German label `"Wechselkurs fehlt"`.

- Issue **#456** / PR **#476** merged into `agents/depot-usd` (`291e521fb276e55b8c885eead78d189a0ebb8891`, issue closed): accept verified US listings (`NMS`, `NGM`, `NCM`, `NYQ`, `ASE`, `PCX`) in USD as Depot prices, convert via explicit `USDEUR=X` (`CCY`), drop redundant US extension in `backend/performance_prices.py`, update tests (AC1–AC4) and living docs including `docs/DATA_SOURCE.md` (AC5).

## In progress

- None.

## Next step

- Epic **#454** issues `[455, 456]` are merged into `agents/depot-usd`; ready for owner review/integration.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/depot-usd`.
- Issue PRs target `agents/depot-usd`, not the default branch; the reviewer closes issues manually after merging.
