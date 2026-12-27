---
next_role: REVIEWER
current_issue: 436
current_pr: 445
integration_branch: agents/adhoc-live
issues: [427, 431, 409, 407, 416, 435, 436, 437, 438]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#427**: PR #439 merged, issue closed. A sound live position reads "OK".
- **#431**: PR #440 merged, issue closed. The dividend yield texts name the twelve months up to each day.
- **#409**: PR #441 merged, issue closed. A caption above the driver table says the first growth value is a total.
- **#407**: PR #442 merged, issue closed. Each number is compared with the distinct cited values only; findings stay unchanged.
- **#416**: PR #443 merged, issue closed. `refresh_markets` keeps the next two future decisions per `RATE_KEYS`.
- **#435**: PR #444 merged, issue closed. Missing optional Yahoo datasets (`provider_empty` / HTTP 404 "No fundamentals data found") no longer mark the nightly run as `partial`.

## In progress

- **#436**: PR #445 open against `agents/adhoc-live` (`issue-436-cli-oauth-token`).

## Next step

- Review PR #445 for #436 as `REVIEWER`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/adhoc-live`.
- `gh issue view <n>` fails on a Projects (classic) error without `--json` (e.g. `--json title,body,state,labels`).
- Issue PRs target `agents/adhoc-live`, not the default branch; the reviewer closes issues manually after merging.
