# Web handbook view (#240)

1. `GET /api/handbook` from `handbook.parse` with links resolved as in Streamlit, pictures served
   separately -> verify: API tests.
2. `js/markdown.js` (DOM through `el()` only) and `js/handbook.js` -> verify: JS renderer tests,
   including the whole real handbook.
3. Route `#/handbuch/<anchor>` with «Zurück» to the route of the hint; theme cards get the handbook
   links they still lacked (`HANDBOOK_SECTIONS` moves to `charts.py`, free of Streamlit)
   -> verify: navigation tests, anchor test.
4. Docs, full test suite, ruff, browser check at 390 and 1280 px.
