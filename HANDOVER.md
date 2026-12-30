---
next_role: WORKER
current_issue: 525
current_pr: null
integration_branch: agents/data-integrity
issues: [524, 525, 526, 527, 528, 529, 530, 531, 532]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#524** (PR **#534**, merge `4fe53bf`): Kurszieländerungen (topic 16) label `USD` only for US venues (`US_VENUE_HOURS`) quoted in `USD`; otherwise `Währung unbestätigt` with an explicit note.

## In progress

- (none)

## Next step

- Implement issue **#525** as `WORKER` on a new branch off `agents/data-integrity`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/data-integrity`.
- Issue PRs target `agents/data-integrity`, not the default branch; the reviewer closes issues manually after merging.
