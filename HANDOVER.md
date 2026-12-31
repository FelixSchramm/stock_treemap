---
next_role: REVIEWER
current_issue: 552
current_pr: 620
integration_branch: agents/analysis-reports
issues: [537, 538, 539, 540, 541, 542, 543, 544, 545, 546, 547, 548, 549, 550, 551, 552]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#537** — PR **#591** merged into `agents/analysis-reports` (`dc93295`; review fixes at `cb169e6`). Closed.
- Issue **#538** — PR **#592** merged into `agents/analysis-reports` (`9354b65`; review fix at `9b8c883`). Closed.
- Issue **#539** — PR **#593** merged into `agents/analysis-reports` (`5e1111b`; review fix at `8011d5a`). Closed.
- Issue **#540** — PR **#602** merged into `agents/analysis-reports` (`f1dafa2`; review fixes at `00b8a6b`). Closed.
- Issue **#541** — PR **#603** merged into `agents/analysis-reports` (`225f6df`; review fixes at `bc4e211`). Closed.
- Issue **#542** — PR **#605** merged into `agents/analysis-reports` (`b44aa36`; review fix at `9ba6dfe`; follow-up **#606**). Closed.
- Issue **#543** — PR **#607** merged into `agents/analysis-reports` (`7dd8e24`; review fixes at `3c663ef`; follow-up **#608**). Closed.
- Issue **#544** — PR **#609** merged into `agents/analysis-reports` (`7725020`; review fixes at `284f95f`). Closed.
- Issue **#545** — PR **#611** merged into `agents/analysis-reports` (`437666d`; review fixes at `96e90b7`). Closed.
- Issue **#546** — PR **#614** merged into `agents/analysis-reports` (`9522606`; review fixes at `7c5d695`). Closed.
- Issue **#547** — PR **#615** merged into `agents/analysis-reports` (`2299e2f`; review fixes at `c125994`). Closed.
- Issue **#548** — PR **#616** merged into `agents/analysis-reports` (`ae94cb7`; no review changes needed). Closed.
- Issue **#549** — PR **#617** merged into `agents/analysis-reports` (`80b025e`; review fixes at `bc243bf`, `03d82a8`). Closed.
- Issue **#550** — PR **#618** merged into `agents/analysis-reports` (`e222629`; review fixes at `8768c29`, `4d3c48f`). Closed.
- Issue **#551** — PR **#619** merged into `agents/analysis-reports` (`5cf5021`; review fixes at `cc3f109`). Closed.

## In progress

- Issue **#552** — PR **#620** (`issue-552-docs-guide` -> `agents/analysis-reports`): German walkthrough, Claude v1 export prompt, private setup, ADR 0012/0014 addenda, fault rehearsal, backup/restore and offline doc checks.

## Next step

- Review PR **#620** for issue **#552** as `REVIEWER`, verify CI checks are green, merge into `agents/analysis-reports` and close issue **#552**.

## Open questions / decisions taken

- Note: `gh issue view <n>` failed due to deprecated `projectCards`; use `gh issue view <n> --json number,title,state,labels,body,url`.

## Known pitfalls

- Never force-push `agents/analysis-reports`.
- Issue PRs target `agents/analysis-reports`, not the default branch; the reviewer closes issues manually after merging.
