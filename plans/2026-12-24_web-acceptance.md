# Web app acceptance: screenshots and parity checklist (#242)

1. `scripts/web_screenshots.py`: demo server on a free loopback port, `chromium --headless
   --screenshot` per route, width and theme. Verify: pictures of the exact size with loaded data.
2. `tests/test_web_screenshots.py`: one route end to end (skips without Chromium), failure branches,
   route list against `router.js`. Verify: `uv run --locked pytest` and `ruff check`.
3. `docs/WEB_APP.md`: how to run the script and the parity checklist per tab. Verify: each claim
   against the Streamlit view code and the screenshots.

Found while verifying step 1 (Chromium 156, Debian):

- A window is at least 500 px wide, `--window-size=390` only crops the picture. Each route therefore
  sits in a frame of exactly 390 px.
- `--virtual-time-budget` only waits for the app's requests when frame and app are the same site, so
  the frame page comes from a second loopback server (no security flags needed).
- `scrollbar-gutter: stable` reserves 15 px even with `--hide-scrollbars`; the phone frame is 15 px
  wider and the picture cuts them off.

Out of scope: fixing the gaps the checklist names, retiring Streamlit.
