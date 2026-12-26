---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#393**: PR #395 merged. Tests share the demo snapshot and skip disk syncs.
- **#384**: PR #404 merged as `6a49384`. Faster Node, ad-hoc and theme tests.
- **#390**: PR #405 merged as `7c76d23`, no review fixes. Documentation only; for `193ced1`: 4542 passed, 1 skipped, ruff clean.
- **#350**: PR #406 merged as `0159672`, review fix in `5e1076e` (two outdated comments). `validate_output` takes linear time in the text length and reports malformed values as findings; for `5e1076e`: 4547 passed, 1 skipped, ruff clean.
- **#356**: PR #408 merged as `bab55ab`, review fixes in `b355f18` (skill: no compounded yearly rates in the rationale) and `588b5bd` (tests). The model is told the base year and forecast years 1 to 5; for `588b5bd`: 4555 passed, 1 skipped, ruff clean.
- **#123**: PR #410 merged as `e538a3c`, review fix in `2d0eaf4` (a malformed number format type now fails instead of showing the fraction). The Watchlist reader scales percent-formatted cells in `Veränd. (%)`; for `2d0eaf4`: 4582 passed, 1 skipped, ruff clean.
- **#166**: PR #411 merged as `5cbdb9d`, no review fixes. Shortened trading days use their real closing time (`SessionCalendar.close_on`); for `7c6dedd`: 4602 passed, 1 skipped, ruff clean.
- **#167**: PR #413 merged as `5b9eb8b`, no review fixes. The Depot marks periods and technical signals as "n. v." when the history has the wrong exchange time zone; for `4a9efea`: 4604 passed, 1 skipped, ruff clean.
- **#312**: PR #415 merged as `b388271`, no review fixes. The nightly run stores the releases the views filter (7 days back, 28 ahead, next Fed and ECB decision); for `5496790`: 4605 passed, 1 skipped, ruff clean.
- **#315**: PR #417 merged as `7530d91`, review fix in `e73bec2` (after a daily run without a price, the reason beside a live price names the missing start close). With a live price, week, month and year of a market quote and their breadth compare it with the stored period start close; for `e73bec2`: 4610 passed, 1 skipped, ruff clean.
- **#290**: PR #418 merged as `362df5e`, review fix in `12d02d2` (docs and test docstrings still named snapshot schema 2 as readable). The live files store `reference_date` with each Depot and Watchlist value; `SNAPSHOT_SCHEMA` is 4. For `12d02d2`: 4613 passed, 1 skipped, ruff clean.
- **#291**: PR #419 merged as `1c82f9a`, review fix in `1f59fc7` (the check of the published core held a read transaction during the quote request, so a write by `alert` made the live run fail). The live run publishes only when the stored daily results are those of the last confirmed core, and names that core in `core_sha256`; the reader ignores a live state for any other core. For `1f59fc7`: 4631 passed, 1 skipped, ruff clean.
- **#289**: PR #420 merged as `93ae787`, review fix in `9b44211` (a status file with a timestamp outside the UTC range made every page answer 500). The backend writes `run-<kind>.json` into the mirror and the web status line names a newer failed run; for `9b44211`: 4656 passed, 1 skipped, ruff clean.

## In progress

- Nothing. All issues of the epic #392 are merged into `agents/cleanup`.

## Next step

- Owner: review `agents/cleanup`, merge it into `main` and deploy it. Snapshot schema 4 is not deployed yet.

## Open questions / decisions taken

- #289: checked only with a fake R2 and the status line code in Node, not with real R2 or a real browser.
- #123: the new `spreadsheets.get` request is checked only against the public API schema, not against the live API; the owner should check one live Watchlist read after deployment (it fails as "n. v.", not with wrong values).
- Follow-ups outside this epic's issue list: #407 (`_matches` compares every number with every repeated citation; low impact because of the 64 KiB cap), #409 (the web label does not say that the first growth value is a total), #416 (after a rate decision passes, the following one can be missing until the next run) and #414 (live run and Technik signal card do not follow the time zone rule of #167; the card part needs an owner decision).

## Known pitfalls

- Never force-push `agents/cleanup`.
- `gh issue view <n>` fails without `--json` (deprecated Projects classic field).
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
