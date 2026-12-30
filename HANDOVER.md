---
next_role: REVIEWER
current_issue: 525
current_pr: 535
integration_branch: agents/data-integrity
issues: [524, 525, 526, 527, 528, 529, 530, 531, 532]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#524** (PR **#534**, merge `4fe53bf`): Kurszieländerungen (topic 16) label `USD` only for US venues (`US_VENUE_HOURS`) quoted in `USD`; otherwise `Währung unbestätigt` with an explicit note.

## In progress

- Issue **#525** (PR **#535**, branch `issue-525-fcf-reverse-dcf`): verified annual FCF in topics 14/22/23/24 and shared `BLOCKED_INDUSTRIES` reverse DCF gate in topic 27.

## Next step

- Review and merge PR **#535** for issue **#525** as `REVIEWER`.

## Open questions / decisions taken

- `test_dividend_yield_does_not_depend_on_payout_ratio_inputs` in `tests/test_exploration_summary.py` was updated because dropping an empty payout panel now keeps topic 14 `ok` with its two dividend panels instead of raising `AnalysisUnavailable`.
- Full `-n 3` pytest run before that single test edit: `1 failed, 4922 passed, 1 skipped`; re-ran `ruff check .` + `tests/test_exploration_summary.py` (`23 passed`) afterwards.

## Known pitfalls

- Never force-push `agents/data-integrity`.
- Issue PRs target `agents/data-integrity`, not the default branch; the reviewer closes issues manually after merging.
