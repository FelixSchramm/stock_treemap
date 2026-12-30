---
next_role: DONE
current_issue: null
current_pr: null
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
- Issue **#462** merged via PR **#575** (`f3c4bb8`): Watchlist shares now take `equity_form` from a unique checked stock record in `Instrumente` matching Yahoo symbol, venue and currency; Depot listings keep precedence. Issue #462 closed.
- Issue **#463** merged via PR **#576** (`bff7632`): added `fundamentals-drafts --out <path>` backend subcommand (`backend/fundamentals_drafts.py`) generating mode-`0600` non-overwriting TOML drafts for unmapped active Depot shares with `# TODO:` lines for owner-judgment and missing fields and count-only stdout. Issue #463 closed.
- Issue **#464** merged via PR **#577** (`70b0986`): documented the read-only SQL query (`sqlite3 -readonly "$DEPOT_DB_PATH"`) and German reason/next-step table in `docs/PI_BACKEND.md`, verified directly from the doc by `tests/test_backend_analysis_data.py::test_documented_missing_datasets_query`. Review fix (`4064c39`) added `Wertpapierart` (`quoteType`) to `metadata_mismatch`. Issue #464 closed.

## In progress

- None.

## Next step

- Epic issues #459–#464 are merged into `agents/fundamentals-coverage`. Owner handles integration into `main`, activation on hal, and live checks.

## Open questions / decisions taken

- No open questions.

## Known pitfalls

- Never force-push `agents/fundamentals-coverage`.
- Issue PRs target `agents/fundamentals-coverage`, not the default branch; the reviewer closes issues manually after merging.
