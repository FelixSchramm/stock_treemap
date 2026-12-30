---
next_role: WORKER
current_issue: 456
current_pr: null
integration_branch: agents/depot-usd
issues: [455, 456]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#455** / PR **#457** merged into `agents/depot-usd` (`148483723826c3f1b9b5136a8ac484556e462d03`, issue closed): keep EUR Sheet value when FX rate to EUR is missing in daily and live runs, with German label `"Wechselkurs fehlt"`.

## In progress

- (nothing in progress)

## Next step

- Implement issue **#456** (accept verified US listings in USD as Depot prices) as `WORKER` on a new branch off `agents/depot-usd`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/depot-usd`.
- Issue PRs target `agents/depot-usd`, not the default branch; the reviewer closes issues manually after merging.
