# Term help: tap a figure, read what it means

Epic: #396. Integration branch: `agents/term-help`.

## Goal
The owner reads the web app on a phone and is not a developer. A tap on the name of a figure opens a small field that
explains it in everyday German, without leaving the page. Today a line "Im Handbuch: …" leads away to a long page that
starts with formulas. The Streamlit app had such a field (ⓘ, `docs/HANDBOOK.md`); the web app only got the link.

## Success criteria
- Every figure that needs an explanation has one on every page, reached by one tap on its label or column heading.
- A tap elsewhere, Escape or scrolling the page closes the field. Page, scroll position and an open sheet stay as they are.
- The pages look calmer than before: no added icons, and the lines "Im Handbuch: …" are gone.
- All texts live in `src/portfolio_dashboard/handbook.md`; code holds only the anchors.
- One way to open an explanation: terms and the reason of "n. v." use the same field, look and closing rules. A `<details>`
  only holds further content (lists, tables, forms), never the explanation of a word or a figure.
- No explanation exists only as a `title` attribute, which a phone never shows (exception: the theme switch).

## Non-goals
- Streamlit pages (beyond keeping them working), new figures, changed calculations or changed labels.
- Help on hover, a guided tour, a search for terms, an on/off setting.
- Marks on self-explanatory names: Name, Ticker, Typ, Kategorie, Währung, Stückzahl, Jahr, plain ETF names, filters, buttons.
- Marks inside table cells, treemap tiles or charts. Only labels, column headings and section headings.

## Constraints
- **Look:** the label itself is the button: same font, size and colour as now, with a thin dotted underline in a muted token
  colour. No icon. The open label gets a solid accent underline. Marking must not change the height or wrapping of a tile or
  table row. The tap area is enlarged without moving the layout (aim for 44 px, at least 24 px) and is as wide as the text, not the tile. No browser tap
  highlight. If label and "n. v." stand in one tile, their tap areas do not overlap (label grows up, "n. v." down).
- **Field:** one shared element for the whole app, a small card below the whole tile of the tapped label, so the explained
  value stays visible (in a table below the heading cell; above if there is no room below). At most 360 px wide, 16 px from
  the screen edges, at most half the screen high, then it scrolls inside. It may cover the tab bar. Title, text, optional
  muted detail line ("Stand 30.06.2026"), link "Mehr im Handbuch". No close button.
  Existing tokens, light and dark. At most one field is open; a tap on another term replaces it, a second tap on the same
  term closes it.
- **Native means:** the browser's Popover API (`popover="auto"`), no library. An open modal `<dialog>` makes everything outside
  it inert, so inside the detail sheet the field must be a child of that dialog. Light dismiss by touch
  has been unreliable on iOS (WebKit bug 267688): also close with our own `pointerdown` listener (capture). The first tap
  outside only closes: swallow the click that follows, except on another mark, which switches directly.
- **Accessibility:** labels are real `<button>` elements, reachable by keyboard; Escape closes and the focus returns.
- **DOM:** only through `el()` and `markdown()`; never parsed HTML.
- **Texts:** `term-help-texts.md` holds the checked texts; the rest follows the same style: two to four short
  sentences, at most 450 characters, everyday German. Say what the figure tells, what counts in and, where it helps, how to read high and low. No formula, no code or module name, no unexplained jargon, no buy or
  sell advice. They must agree with the detailed section and the code; if in doubt the code wins.
- The repository is public: invented examples only, no holdings or figures of the owner.

## Glossary
- **Term:** one explained name, a passage in the handbook chapter "Begriffe kurz erklärt", anchor `begriff-<name>`.
- **Detail section:** the existing handbook section a term links to, for example `#gesamtergebnis`.
- **Mark:** the dotted underline that shows a label can be tapped.
- **Field:** the small card with the explanation.
- **Reason:** the text behind "n. v.". It opens in the field under the title "Warum „n. v.“?", without a handbook link. No mark
  if the visible text already contains the reason.

## Learnings

- `SNAPSHOT_SCHEMA` is 5 on `agents/term-help` (4 on `main`). A new field on an exported dataclass needs a bump, because older readers reject unknown fields; later issues of this epic extend schema 5. A new optional result row needs none.
- After a change to exported data regenerate the demo snapshot (`python -m portfolio_dashboard.backend export --demo src/portfolio_dashboard/demo_snapshot`) and delete the files its manifest no longer names; the export keeps them.
- The GitHub CI does not run for pull requests against `agents/term-help`; the full suite on the Pi (about 6 minutes with `-n 3`) is the only check before a merge.
- A figure gets its mark by `term="begriff-…"` in `_kpi()` (`web/views/depot.py`) or by `termButton(label, anchor, detail)` (`js/term.js`). The field is placed next to `mark.closest(".kpi")`, else the `th`, else the mark itself. Texts keep their no-break spaces.
- `showRoute()`, the sheet's `close` event and a `MutationObserver` in `js/term.js` close the field; a redraw that removes the open mark needs no `closeTerm()` of its own.
- `renderCell()` (`js/cell.js`) marks every cell with a `reason` its text does not name; the server sends one only if `display` contains "n. v.". Such marks are `.term` buttons too, so a test or selector for labels must not count every `.term`.
- Tap areas in `app.css`: in a `.kpi` the label grows up and "n. v." down (8 px at most, or it reaches the label of the next tile); inside table cells the area fills the 44 px row.
- New general rules for buttons need `:not(.term)`. Stacking: marks have no `z-index`, sticky first table column 1, page and sheet head 2, tab bar 3.
- Tables of `figureTable()` (`js/view.js`) name their terms in `terms`, a map from column heading to anchor (`_table(..., terms=)` in `web/views/depot_performance.py`); a heading missing from `columns` is ignored silently, so test that every key is a column. Fixed section headings use `termHeading(tag, label, anchor)` (`js/term.js`).
- One term can head several tables: check its text against every row it stands above, not only against the tile. `test_every_term_of_a_view_model_is_in_the_handbook` also finds anchors in `static/js/*.js`, but only in double quotes.
- Lists and sheets: a field of `positionTable()` marks its heading by `term` (`_named()` in `web/views/depot.py`). A detail line comes as `{label, text, term}` from `_line()`, which splits Streamlit's text; `lines()` (`js/positions.js`) takes such objects and plain strings. A sheet heading uses `title_term`.
- Sheet lines (`.position .facts li`) are 24 px high so that marks below each other do not overlap; keep that for new lists of marks.
- The demo depot holds only sheet prices, so its labels differ from live ones. Check a text that quotes a label against the refresh path too; `_course_status_bundle()` in `tests/test_refresh.py` builds a live position offline.
- An explanation the view already holds, such as the help of an editor input, opens through `textButton(label, title, text)` (`js/term.js`), without a handbook link. The mark of an input stands outside any `<label>`, the input gets its name by `aria-label`, and the field opens below the whole `.field`.
- `detailTable()` (`js/valuation-detail.js`) and `figureTable()` take `terms`; `named({label, term})` (`js/positions.js`) builds any other name of a view model. The ad-hoc analysis shares the calculation, sensitivity and editor parts, so a mark there appears in both.
- `OPEN_MARKS` in `tests/test_web_markets.py` taps every mark below a node and returns label, title, text and links; use it to hold the list of handbook targets of a page.
- Key figures of a company: the server sends `term` and `help`, the detail line with only the date of the stored help (`_figure()` in `web/views/analysis.py`). `KeyFigure.reason` is the cause of an "n. v." alone, `KeyFigure.help` stays Streamlit's tooltip. The signal card takes its terms from `SIGNAL_TERMS`.
- An input with a help text takes `helpName(label, help)` (`js/valuation-editor.js`) above it and its name by `aria-label`; the ad-hoc form uses it too.
- Every theme card has its term in `THEME_TERMS` (`web/views/analysis.py`); a new theme needs an entry there and a passage "Themenkarten" in the handbook. The text must agree with `_compute()` in `exploration/charts.py` and the detailed section.
- A term text may link further sections as `[…](#anchor)`; the field renders Markdown. The length limit counts the visible words only.
- Tests in `tests/test_handbook.py` fail on an unused term, a `title:` attribute in the browser code, a new `<details>` or a glossary figure without its place in the handbook (`GLOSSARY_COVER`).
- Market sentiment: the stale limit (`stale_after_days`) and the shown `decimals` are fields of `IndicatorDefinition` in `CATALOG`; closed scales are in `_SCALES` (`market_sentiment_parsers.py`) and hold for feed and manual values. This replaces "only Fear & Greed has a range check" in `market-sentiment.md`.
- Every run of the `markets` step asks the ECB without any setting. A test that runs it must replace `requests.get`, for example with `FakeFeeds` from `tests/test_market_sentiment_fetch.py`.
