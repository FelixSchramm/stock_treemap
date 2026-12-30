---
next_role: REVIEWER
current_issue: 466
current_pr: 579
integration_branch: agents/depot-reliability
issues: [466, 467, 468, 469, 470, 471, 472, 473, 474, 475]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#466**: PR **#579** (`issue-466-area-source-times` -> `agents/depot-reliability`) ready for review.

## Next step

- Review PR **#579** for issue **#466** as `REVIEWER`.

## Open questions / decisions taken

- `demo_snapshot/manifest.json` was left without `source_times` so existing demo snapshot tests also exercise the old-manifest compatibility path.

## Known pitfalls

- Never force-push `agents/depot-reliability`.
- Issue PRs target `agents/depot-reliability`, not the default branch; the reviewer closes issues manually after merging.
