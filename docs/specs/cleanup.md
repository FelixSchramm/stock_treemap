# Cleanup: faster tests, consistent live quotes, special cases, ad-hoc analysis

Epic: #392. Integration branch: `agents/cleanup`.

## Goal
Remove known small defects of the private Pi web app and its nightly backend before anything new is built, and make
the test suite cheaper first, because every later issue runs it several times.

## Success criteria
- The full suite takes less time on the Pi with the same or a higher number of tests.
- A page never shows a live price beside a change, date or row that belongs to another state.
- Shortened trading days, percent cells in the Sheet and a wrong exchange time zone give a correct value or "n. v."
  with a reason.
- The web app says when the last backend run failed.

## Non-goals
- No new features, indicators, pages or data sources, no Sheet changes, no deployment.
- The Streamlit app will be retired soon, in a separate epic. Do not remove it here, do not improve it and do not add
  tests that only cover Streamlit. Where a shared function changes, keep Streamlit working with the smallest change.
- No relay branches in the GitHub CI; the suite runs on the Pi.

## Constraints
- The repository is public: synthetic data only, no real holdings, Sheet contents, provider responses, identifiers or
  credentials in code, tests, logs, issues or pull requests. No network calls in tests.
- Money, tax, locking, backup and privacy checks are never weakened to save time.
- The total number of tests must not drop; the relay stops if it does.
- `SNAPSHOT_SCHEMA` is 3 on `main`. If exported data change, raise it once to 4 in the first issue that needs it; later
  issues of this epic extend schema 4, which is not deployed before the epic ends. Schema 3 snapshots and live files
  must still load. Regenerate the demo snapshot with the command in `docs/PI_BACKEND.md`.
- Full suite: `uv run --locked pytest -q --disable-warnings -n 3`, one run at a time. No new runtime dependencies.
- German user interface and operator documents, English code and tests.

## Glossary
- **Daily state / core**: result of the nightly run, published as `core-<sha>.sqlite.gz` plus manifest.
- **Live state**: quotes between the nightly runs, published under `live/` with its own manifest.
- **Mirror**: local directory `DEPOT_SNAPSHOT_DIR` the web app reads; R2 holds the same files.
- **Reference close**: the close a change is measured against, e.g. the previous trading day for `Heute`.
