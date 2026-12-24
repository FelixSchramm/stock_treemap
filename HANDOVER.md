---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #242 closed. PR #333 merged into `agents/web-app` as `a353f7a` with the screenshot script and the parity checklist in [docs/WEB_APP.md](docs/WEB_APP.md).

## In progress

- None.

## Next step

- The owner still needs to compare Streamlit and the web app side by side with real data and check the iPhone, including home-screen use.

## Open questions

- The Pi memory cap depends on the owner enabling the memory cgroup. See [docs/WEB_APP.md](docs/WEB_APP.md#speichergrenze).
- #301 tracks the CI trigger for this branch. #332 tracks the missed web-service restart after a failed publish.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- The parity checklist tracks formulas (#329), analysis key figures (#330), Depot SMA200 breadth (#334), analysis controls and help (#335), and refresh notes (#336).
