---
next_role: WORKER
current_issue: 508
current_pr: null
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

## Done

- Issue **#501** — PR **#720** merged as `067bc5e`: `scripts/hosted_load_times.py` measures the hosted reader offline, and `docs/reference/hosted-load-times.md` holds both tables and the recommendation for #479. With 200 synthetic companies every warm view stays below 500 ms, while the cold start takes about 19 s.
- Issue **#507** — PR **#719** merged as `79cc23c`: the browser keeps versioned code files for a year, everything else stays `private, no-store`, and logout or a lost session clears the cache.

## In progress

- Nothing. Issue **#508** has not been started.

## Next step

- `WORKER`: implement issue **#508** (container for the hosted web app with a tested way back) on a branch from `agents/private-hosting`.

## Open questions

- Follow-up **#721** (the first hosted answer waits for all analysis files) is open and not part of this run.

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
