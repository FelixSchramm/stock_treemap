/**
 * Position list and detail sheet of the Depot view: every fact of a position without hover (#224).
 */
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { openSheet } from "./sheet.js";
import { termButton, termHeading } from "./term.js";

// Rows a long list draws at first: more than a phone shows at once, few enough to lay out quickly.
const FIRST_ROWS = 20;

/**
 * Keep the positions whose name or ticker contains the query, ignoring case. A position with its own
 * `search` texts (Watchlist) is matched against those instead.
 *
 * @param {{name: string, ticker: ?string, search: (string[]|undefined)}[]} positions Positions of the
 *   view model.
 * @param {string} query Typed text.
 * @returns {object[]} Matching positions in their order.
 */
export function searchPositions(positions, query) {
  const needle = query.trim().toLowerCase();
  return positions.filter(({ name, ticker, search }) =>
    (search ?? [name, ticker ?? ""]).some((text) => text.toLowerCase().includes(needle)));
}

/**
 * Sort like `treemap.sort_table_rows`: a missing value always comes last, ties go by name A-Z.
 *
 * @param {object[]} positions Positions of the view model.
 * @param {string} column Label of a field, or "Name" for the position's name.
 * @param {boolean} ascending Direction of the present values.
 * @returns {object[]} Sorted copy.
 */
export function sortPositions(positions, column, ascending) {
  const cell = (position) =>
    column === "Name"
      ? { display: position.name, value: null, tone: "neutral" }
      // Without technical signals a sort option has no field: every value is missing then.
      : position.fields.find((field) => field.label === column) ?? { value: null, tone: "na" };
  // A column with a number anywhere sorts by number, a text column by its text.
  const numeric = positions.some((position) => cell(position).value !== null);
  const key = (position) => {
    const { display, value, tone } = cell(position);
    if (numeric) return value;
    return tone === "na" ? null : display.toLowerCase();
  };
  const compare = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  return [...positions].sort((a, b) => {
    const [x, y] = [key(a), key(b)];
    return (
      (x === null) - (y === null) ||
      (ascending ? compare(x, y) : compare(y, x)) ||
      compare(a.name.toLowerCase(), b.name.toLowerCase()) ||
      a.id - b.id
    );
  });
}

/** Build a name of the view model: with a `term` it is a button that explains it. */
export function named({ label, term }) {
  return term ? termButton(label, term) : label;
}

/** Build one line per entry: a text, or `{label, text, term}` whose label may carry a mark. */
export function lines(entries) {
  return el("ul", { class: "facts" }, entries.map((entry) => (
    el("li", null, typeof entry === "string" ? entry : [named(entry), entry.text])
  )));
}

/**
 * Open the detail sheet of one position: its tile tooltip, technical lines, data status and all
 * table values.
 *
 * @param {object} position Position of the view model.
 * @param {object} data View model it belongs to, for the title and its term.
 */
export function openPosition(position, { title, title_term: titleTerm }) {
  const { name, ticker, tooltip, fields } = position;
  const status = fields.find((field) => field.label === "Status");
  openSheet(
    ticker ? `${name} (${ticker})` : name,
    el(
      "div",
      { class: "position" },
      termHeading("h3", title, titleTerm),
      // The first tooltip line is the heading of the sheet.
      tooltip.length
        ? lines(tooltip.slice(1))
        : el("p", { class: "note" }, "Ohne positiven EUR-Wert keine Kachel; alle Werte stehen unten."),
      el("h3", null, "Technik"),
      lines(position.technical_lines),
      el("h3", null, "Datenstatus"),
      lines([{ ...status, text: `: ${status.display}` }, ...position.warnings]),
      // Without a tooltip this is the only place with the position's values.
      el(
        "details",
        { open: !tooltip.length },
        el("summary", null, "Alle Werte"),
        el("dl", null, fields.map((field) => [el("dt", null, named(field)), el("dd", null, renderCell(field))])),
      ),
    ),
  );
}

/**
 * Build the table with the columns of the Streamlit table; a tap on a row opens the sheet.
 *
 * @param {object[]} positions Positions to list, at least one.
 * @param {function(object): void} open Opens the sheet of a position.
 * @param {string} [label] Accessible name of the table.
 * @param {{all: boolean}} [choice] Remembered choices of a view with a long list. Until `all` is set, only the
 *   first rows are drawn, with a button for the others below them.
 * @returns {Element} Scrollable table.
 */
export function positionTable(positions, open, label = "Positionsübersicht", choice = { all: true }) {
  const row = (position) => {
    // A tap on "n. v." shows its reason instead of the sheet.
    const onclick = (event) => {
      if (!event.target.closest(".term")) open(position);
    };
    return el(
      "tr",
      { onclick },
      // The button opens the sheet by keyboard; its click reaches the row.
      el(
        "th", { scope: "row" }, el("button", { type: "button" }, position.name),
        position.price_note ? el("span", { class: "position-price-note" }, position.price_note) : null,
      ),
      position.fields.slice(1).map((field) => el("td", null, renderCell(field))),
    );
  };
  const body = el("tbody", null, (choice.all ? positions : positions.slice(0, FIRST_ROWS)).map(row));
  const table = el(
    "div",
    // Focusable, so a keyboard user can scroll to the columns off screen.
    { class: "table-scroll", role: "region", "aria-label": label, tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, positions[0].fields.map((field) => el("th", { scope: "col" }, named(field))))),
      body,
    ),
  );
  if (body.children.length === positions.length) return table;
  const list = el("div", { class: "depot" }, table);
  const onclick = () => {
    choice.all = true;
    const added = positions.slice(FIRST_ROWS).map(row);
    body.append(...added);
    list.replaceChildren(table);
    // The button is gone: go on at the first new row, which a screen reader then reads.
    added[0].children[0].children[0].focus({ preventScroll: true });
  };
  list.append(el("button", { type: "button", class: "action", onclick }, `Alle anzeigen (${positions.length})`));
  return list;
}
