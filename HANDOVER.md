---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/term-help
issues: [388, 397, 402, 398, 399, 400, 401, 403, 412]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #412: PR #432 merged into `agents/term-help` (`449c469`), issue closed. Full suite: 4764 passed, 1 skipped; ruff passed.
- #403: PR #430 merged into `agents/term-help` (`5c22ef4`), issue closed. Full suite: 4721 passed, 1 skipped; ruff passed.
- #401: PR #429 merged into `agents/term-help` (`51d1843`), issue closed. Full suite: 4718 passed, 1 skipped; ruff passed.
- #400: PR #428 merged into `agents/term-help` (`ccf00ad`), issue closed. Full suite: 4707 passed, 1 skipped; ruff passed.
- #399: PR #426 merged into `agents/term-help` (`98109de`), issue closed. Full suite: 4699 passed, 1 skipped; ruff passed.
- #398: PR #425 merged into `agents/term-help` (`f62f2ab`), issue closed. Full suite: 4691 passed, 1 skipped.
- #402: PR #424 merged (`6eda61a`), issue closed.
- #397: PR #423 merged (`fda64f1`), issue closed.
- #388: PR #422 merged (`9f1bcb0`), issue closed.

## In progress

- Nothing. All issues of the chain are merged into `agents/term-help`.

## Next step

- Owner: review `agents/term-help` and decide on the merge into `main` and the rollout (points below).

## Open questions / decisions taken

- Open for the owner: Risiko, Bestand, Watchlist and the company figures and signal card mark terms but show no hint line "Gepunktet unterstrichen …" (#398, #399 and #401 do not ask for one).
- #399: unmarked because the issue's lists omit them: Watchlist "Größter Gewinner/Verlierer", "Referenzdatum", "Status"; Bestand "Bewerteter Einstand" and the line "Gesamtergebnis seit dem ersten Kauf" (`docs/specs/term-help-texts.md` names Bestand for that term). Worker and reviewer followed the issue; the terms for "Referenzdatum", "Status" and the winner exist, so a mark is one line each.
- #400: "Größter Gewinner/Verlierer" in the index detail stay unmarked (not in the issue's list, the term exists).
- #403: "Glossar – Diagramme" still explains charts in a `<details>` (the issue names only "Kennzahlen"); the owner may drop it too, as every card now has its term.
- #401: with a shorter history the term of "Abstand zum Hoch" still says "52 Wochen"; the tile label ("seit …") and the detail line ("kürzere Historie") correct it. "Kurs" on the signal card stays unmarked.
- Follow-up #431 (no relay label): three texts say "Kalenderjahr" for the dividend yield, the code uses the last twelve months.
- Follow-up #427 (no relay label): a sound live position shows the status "Kurszuordnung: App" instead of "OK".
- Not verified: the term field on iOS Safari (needs the Popover API, iOS 17); the owner should try it once on the phone.
- For the owner at rollout (#412): the daily run then asks `data-api.ecb.europa.eu` once, without any setting.
- For the owner at rollout: `PORTFOLIO_WATCHLIST_RANGE` must include the column `ISIN`, and the Pi must have published snapshot schema 4 before the app with schema 5 is deployed (`docs/PI_BACKEND.md`).

## Known pitfalls

- Never force-push `agents/term-help`.
- Issue PRs target `agents/term-help`, not the default branch; the reviewer closes issues manually after merging.
- `gh issue view <n>` fails here (Projects classic deprecation); use `gh issue view <n> --json title,body,state,labels` (no comments).
