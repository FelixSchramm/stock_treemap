# Ad-hoc analysis goes live, follow-ups

Epic: #434. Integration branch: `agents/adhoc-live`.

## Goal
The ad-hoc analysis of a single share is built but needs manual runs on the Pi and has no login for the model. After this epic hal answers a request on its own. The epic also clears small follow-ups from earlier reviews.

## Success criteria
- Ticker, facts, consent, assessment and scenarios work without a command on the Pi, proven offline with fakes.
- The nightly run is `partial` only if something really failed.
- Texts and status names say what the code does (#407, #409, #416, #427, #431).

## Non-goals
- Activation on hal, a real model call, deployment, merge to `main`: separate steps by the owner's session.
- Streamlit changes beyond shared texts, FRED series, buy or sell advice, saving assessments.

## Constraints
- Off by default. Consent per request, at most five model starts per Berlin day. No paid API and no fallback to another provider.
- The token is a secret: only in the environment of `depot-adhoc.service` and of the isolated process.
- Only allowlisted public facts reach the model (`docs/ADHOC_ANALYSIS.md`).
- Tests are offline and synthetic. No real holdings, provider responses, tokens or private paths in GitHub.
- No new dependency. Never run `systemctl`, the installer or `~/.config` changes on the host.
- German UI and operator docs, English code and tests.

## Glossary
- **Ad-hoc run**: `python -m portfolio_dashboard.backend adhoc`; works on open facts requests, then on open assessments.
- **Facts / assessment**: the two request kinds. An assessment needs finished facts of the same browser session and consent.
- **partial**: run status in the table `runs` when a phase was incomplete.

## Learnings
- `treemap.group_status_label` returns "OK" only without any note, and `build_status_notes` lists every other row; a note there means a finding, never plain information.
- `_course_status_bundle` in `tests/test_refresh.py` builds a one-position refresh offline; pass `market_provider=_FakeMarketProvider(history_bars=...)` for a sound position.
- `ci.yml` does not run for PRs to `agents/adhoc-live`; the local full suite and ruff are the only checks.
- Theme notes (`a.note` in `exploration/charts.py`) are stored results: a changed note needs a new demo export (`docs/DEVELOPMENT.md`) and the same text in `tests/theme_figures.json`.
- The demo export is reproducible: unchanged code gives the same file hashes, so a diff in `demo_snapshot/` shows exactly what a change did.
- A table of a web view explains itself through its `caption`: `detailTable` in `web/static/js/valuation-detail.js` draws it as a note above the table, so no JavaScript change is needed.
- `revenue_growth[0]` runs from the last reported fiscal year to forecast year 1 and may cover two years; the demo base case shows it (16.64 % is twice 8 %, compounded).
- `analysis_output._check_numbers` deduplicates cited values (`set(facts)`) rather than `fact_ids` in `_statement`, so duplicate `unknown_fact_id` findings stay intact and in order while avoiding repeated value comparisons.
- `backend.markets.refresh_markets` keeps the earliest two future events per `economic_calendar.RATE_KEYS` beyond `LOOKAHEAD_DAYS`, while `economic_calendar.upcoming` still returns only the next decision per key.
- `exploration.data.OPTIONAL_DATASETS` defines the seven optional Yahoo datasets (`filings`, `actions`, `insiders`, `recommendations`, `holders`, `major`, `targets`); `_is_no_fundamentals_404` maps Yahoo's quoteSummary 404 (`"No fundamentals data found for symbol:"`) to `DatasetUnavailable("provider_empty") from None` only for them.
- `backend.analysis_data._record_reason` returns the sanitized failure reason (while `_record` stays boolean for `backend/performance_prices.py`); `provider_empty` on `OPTIONAL_DATASETS` is persisted in `fetches`, logged under `übersprungen`, and does not mark the run as `partial`.
- `backend.adhoc_llm._assess` checks stripped `CLAUDE_CODE_OAUTH_TOKEN` from `environ` after `runner_unavailable` and before `_count_start`, rejecting missing or blank values with `login_missing` (`rejected`) without updating `llm_starts.txt`.
- `backend.adhoc_llm._run_cli` passes only `CLAUDE_CODE_OAUTH_TOKEN` alongside the minimal `env` (`HOME`, `TMPDIR`, `PATH`, `LANG`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`); `stderr` goes to `DEVNULL` and `from None` suppresses exception chaining.
- `depot-adhoc.timer` übernimmt den Minutentakt von `depot-poll.timer`. Ist der Ad-hoc-Dienst beim Timertermin aktiv, läuft dieselbe Instanz weiter.
- `tests/test_backend_ops.py` verwendet für `systemd-analyze --user verify` ein temporäres `XDG_RUNTIME_DIR`, damit die Unit-Prüfung auch ohne Anmeldesitzung läuft.
- `adhocView(ticker, { live, interval })` in `web/static/js/adhoc.js` shows the timer texts only for `live`, which comes from `adhoc.live` in `GET /api/companies`; `adhoc` is missing there without the opt-in, so read it with `?.`.
- A request of the page keeps `started` and `answered`; judge an old state by `answered`, because the view stops polling while it is not shown.
- `ADHOC_BROWSER` in `tests/test_web_js.py` moves its fake clock only through `setTimeout`, so minutes of polling run at once; `test_a_ticker_runs_to_scenarios_and_no_model_starts_before_the_consent` is the offline end-to-end test.
