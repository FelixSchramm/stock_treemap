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

## Non-goals
- Streamlit pages (beyond keeping them working), new figures, changed calculations or changed labels.
- Help on hover, a guided tour, a search for terms, an on/off setting.
- Marks on self-explanatory names: Name, Ticker, Typ, Kategorie, Währung, Stückzahl, Jahr, plain ETF names, filters, buttons.
- Marks inside table cells, treemap tiles or charts. Only labels, column headings and section headings.

## Constraints
- **Look:** the label itself is the button: same font, size and colour as now, with a thin dotted underline in a muted token
  colour. No icon. Marking must not change the height or wrapping of a tile or table row. The tap area is enlarged
  without moving the layout (aim for 44 px, at least 24 px).
- **Field:** one shared element for the whole app, a small card next to the tapped label (at most 340 px wide, 16 px away
  from the screen edges, above the label if there is no room below). Title, text, link "Mehr im Handbuch". No close button.
  Existing tokens, light and dark. At most one field is open; a tap on another term replaces it, a second tap on the same
  term closes it.
- **Native means:** the browser's Popover API (`popover="auto"`), no library. An open modal `<dialog>` makes everything outside
  it inert, so inside the detail sheet the field must be a child of that dialog.
- **Accessibility:** labels are real `<button>` elements, reachable by keyboard; Escape closes and the focus returns.
- **DOM:** only through `el()` and `markdown()`; never parsed HTML.
- **Texts:** two to four short sentences, at most 450 characters, everyday German. Say what the figure tells, what counts in
  and, where it helps, how to read high and low. No formula, no code or module name, no unexplained jargon, no buy or
  sell advice. They must agree with the detailed section and the code; if in doubt the code wins.
- The repository is public: invented examples only, no holdings or figures of the owner.

## Glossary
- **Term:** one explained name, a passage in the handbook chapter "Begriffe kurz erklärt", anchor `begriff-<name>`.
- **Detail section:** the existing handbook section a term links to, for example `#gesamtergebnis`.
- **Mark:** the dotted underline that shows a label can be tapped.
- **Field:** the small card with the explanation.
