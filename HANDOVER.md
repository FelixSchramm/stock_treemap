---
next_role: REVIEWER
current_issue: 538
current_pr: 592
integration_branch: agents/analysis-reports
issues: [537, 538, 539, 540, 541, 542, 543, 544, 545, 546, 547, 548, 549, 550, 551, 552]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#537** — PR **#591** merged into `agents/analysis-reports` (`dc93295`; review fixes at `cb169e6`). Closed.

## In progress

- Issue **#538** — PR **#592** (`issue-538-cited-opportunities`) ready for review (`uv run --locked ruff check .` clean; `uv run --locked pytest -q --disable-warnings -n 3`: `5219 passed, 1 skipped`).

## Next step

- Review PR **#592** for issue **#538** as `REVIEWER`.

## Open questions / decisions taken

- Note: `gh issue view <n>` failed due to deprecated `projectCards`; use `gh issue view <n> --json number,title,state,labels,body,url`.

## Known pitfalls

- Never force-push `agents/analysis-reports`.
- Issue PRs target `agents/analysis-reports`, not the default branch; the reviewer closes issues manually after merging.
