# Coding Rules

Coding standards and behavioral guidelines for all work in this repo.
Referenced from `AGENTS.md`; applies to every session and every role.

## General Coding Standards
- Write code, identifiers, commit messages, pull request titles and descriptions, and review comments in English. User-facing texts and the docs in `docs/` stay German, as in the existing code. Keep it simple and do not use emojis.
- Follow PEP 8 coding style for Python; use `snake_case` for variables and functions.
- Use reStructuredText (reST) format for all Python docstrings (`:param name: description` and `:return: description`).
- Linting with `ruff check` (rules in `pyproject.toml`); no formatter is enforced, match the surrounding code.
- Dependencies are managed with `uv` (`pyproject.toml` + `uv.lock`); CI runs with `--locked`.
- Keep domain calculations independent from UI and external services.

## Testing
- Run `uv run --locked ruff check .` and the tests for the changed area, e.g. `uv run --locked pytest -q tests/test_web_js.py`. The full suite runs in CI on every pull request to `main` or `agents/**`; merge only when it is green for the PR's head commit. IP sockets are blocked in tests (`pytest-socket`); never use live network responses as fixtures.
- Never run the full suite on the Pi (host `hal`), not with `-n` or split into parts either: on 2026-12-31 it used up the memory and brought the host down. Run one pytest process at a time there, on single files and without `-n`.
- `parametrize` values must be the same in every process (no `uuid4()`, current time or sets), or `-n` cannot collect the tests.
- Write deterministic tests for financially meaningful calculations and import edge cases.
- Report the exact commands and results; never claim an unrun check passed.

## Commit & Branching Conventions
- Use conventional commits (https://www.conventionalcommits.org/).
- Feature branches per issue: `issue-NN-<short-slug>`, branched off the configured integration branch (e.g. `agents/integration`).
- Reference the issue number in each commit (e.g. `fix: show n. v. for missing FX rates (#42)`).
- Keep the PR reviewable: one issue, small commits, clear description, exact test evidence and unresolved risks.
- Explain the WHY in the commit message body when it is not obvious.
- Keep commits small and focused: one commit = one logical change.

## Documentation Requirements
- Every code module needs a Markdown file or a module-level docstring; a new feature or calculation rule gets or updates its page in `docs/`.
- Every function needs a docstring.
- Inline comments: Focus on WHY, not WHAT.

## Plans
- Implementation and execution plans are always stored under `plans/` and committed to the repository (never ignored in `.gitignore`).
- File name format: `YYYY-MM-DD_name.md` (current date + short slug), e.g. `2026-06-25_api-integration.md`.

# Behavioral Guidelines

Behavioral guidelines to reduce common LLM coding mistakes.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.
- In autonomous chain sessions nobody can answer: record the open question and
  your chosen assumption in `HANDOVER.md` instead, pick the conservative
  option, and continue.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Before writing new code, take the first option that fully works (Decision Ladder):
skip it (YAGNI) -> reuse code already in the repo -> standard library -> OS/CLI tools
(`git`, `gh`, coreutils) -> an existing dependency -> a one-liner -> minimal own code.
Never trade away correctness, validation at trust boundaries, or error handling that prevents data loss.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Review Checklist

**Read the callers, not only the diff. No concrete failing case, no finding.**

- Bugs and missed edge cases: empty input, last item, rounding, time zones, malformed data.
- Check-then-write races and shared state between concurrent processes.
- Unbounded growth: files, logs, caches, or lists that only grow.
- O(n^2) work or repeated I/O on input that can get large.
- New branches, parsers, and bug fixes without a test that fails when they break.
- Data correctness, privacy boundaries (see `AGENTS.md`), failure states, and behavior changes outside the issue's scope.
- Report only actionable findings with severity, evidence and the needed change; separate blocking defects from preferences.
- Prefer fixes that delete code over fixes that add layers or config.

## 5. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" -> "Write tests for invalid inputs, then make them pass"
- "Fix the bug" -> "Write a test that reproduces it, then make it pass"
- "Refactor X" -> "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] -> verify: [check]
2. [Step] -> verify: [check]
3. [Step] -> verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.
