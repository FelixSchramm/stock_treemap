---
next_role: REVIEWER
current_issue: 399
current_pr: 426
integration_branch: agents/term-help
issues: [388, 397, 402, 398, 399, 400, 401, 403, 412]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #398: PR #425 merged into `agents/term-help` (`f62f2ab`), issue closed. Full suite: 4691 passed, 1 skipped.
- #402: PR #424 merged (`6eda61a`), issue closed.
- #397: PR #423 merged (`fda64f1`), issue closed.
- #388: PR #422 merged (`9f1bcb0`), issue closed.

## In progress

- #399: PR #426 open against `agents/term-help` (branch `issue-399-term-help-bestand-watchlist`). Full suite: 4698 passed, 1 skipped; ruff passed.

## Next step

- Review PR #426 as `REVIEWER`.

## Open questions / decisions taken

- Open for the owner: Risiko, Bestand and Watchlist mark terms but show no hint line "Gepunktet unterstrichen …" (#398 and #399 do not ask for one).
- #399: unmarked because the issue's lists omit them: Watchlist "Größter Gewinner/Verlierer", "Referenzdatum", "Status"; Bestand "Bewerteter Einstand" and the line "Gesamtergebnis seit dem ersten Kauf" (`docs/specs/term-help-texts.md` names Bestand for that term). The worker followed the issue.
- Not verified: the term field on iOS Safari (needs the Popover API, iOS 17); the owner should try it once on the phone.
- For the owner at rollout: `PORTFOLIO_WATCHLIST_RANGE` must include the column `ISIN`, and the Pi must have published snapshot schema 4 before the app with schema 5 is deployed (`docs/PI_BACKEND.md`).

## Known pitfalls

- Never force-push `agents/term-help`.
- Issue PRs target `agents/term-help`, not the default branch; the reviewer closes issues manually after merging.
- `gh issue view <n>` fails here (Projects classic deprecation); use `gh issue view <n> --json title,body,state,labels` (no comments).
