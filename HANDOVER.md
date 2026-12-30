---
next_role: REVIEWER
current_issue: 462
current_pr: 575
integration_branch: agents/fundamentals-coverage
issues: [459, 460, 461, 462, 463, 464]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#459** merged via PR **#572** (`e644c80`): weekly analysis datasets now catch up midweek when missing, failed with a passing reason, or at least seven Berlin calendar days old. Issue #459 closed.
- Issue **#460** merged via PR **#573** (`98a3ca8`): `refresh_analysis_data` now orders selected companies with Depot (`depot` in `sources`) first, then never-attempted and oldest `info` attempts, then key (`--limit` still selects by key first). Issue #460 closed.
- Issue **#461** merged via PR **#574** (`bf7f14e`): mapped shares without blocking identity issues or a `ScenarioConflict` now load on any day when neither the stored entry nor a saved scenario document supplies a report matching the current owner inputs. Issue #461 closed.

## In progress

- Issue **#462** (`issue-462-watchlist-equity-form`, commit `3a440b4`) open as PR **#575**: Watchlist shares now take `equity_form` from a unique checked stock record in `Instrumente` matching Yahoo symbol, venue and currency; Depot listings keep precedence. `uv run --locked ruff check .` passed; `uv run --locked pytest -q --disable-warnings -n 3`: 5052 passed, 1 skipped.

## Next step

- Review PR **#575** for issue **#462** as `REVIEWER`.

## Open questions / decisions taken

- No open questions.

## Known pitfalls

- Never force-push `agents/fundamentals-coverage`.
- Issue PRs target `agents/fundamentals-coverage`, not the default branch; the reviewer closes issues manually after merging.
