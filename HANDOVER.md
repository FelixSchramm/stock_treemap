---
next_role: REVIEWER
current_issue: 526
current_pr: 564
integration_branch: agents/data-integrity
issues: [524, 525, 526, 527, 528, 529, 530, 531, 532]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#524** (PR **#534**, merge `4fe53bf`): Kurszieländerungen (topic 16) label `USD` only for US venues (`US_VENUE_HOURS`) quoted in `USD`; otherwise `Währung unbestätigt` with an explicit note.
- Issue **#525** (PR **#535**, merge `dcaf1c9`): verified annual FCF (`_verified_fcf`, `_add_if_present`) in topics 14/22/23/24, preserved topic 23 FCF-only years and omitted empty FCF series in topics 14/24, and shared `BLOCKED_INDUSTRIES` reverse DCF gate in topic 27.

## In progress

- Issue **#526** (PR **#564**, branch `issue-526-live-lock-wait`): `live` waits up to 120 seconds (`_LOCK_WAIT_SECONDS`) for the backend lock and logs one warning when skipping; `docs/PI_BACKEND.md`, `docs/decisions.md` and `tests/test_backend_live.py` updated.

## Next step

- Review PR **#564** for issue **#526** as `REVIEWER`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/data-integrity`.
- Issue PRs target `agents/data-integrity`, not the default branch; the reviewer closes issues manually after merging.
