/**
 * Fundamental › Innerer Wert: KPIs, 2x2 matrix and overview table of `GET /api/valuation` (#236);
 * a tap on a row opens its detail (`valuation-detail.js`).
 *
 * The server filters and sorts, because KPIs and matrix follow the choice.
 */
import { api } from "./api.js";
import { el } from "./dom.js";
import { positionTable } from "./positions.js";
import { termHeading } from "./term.js";
import { openDetail } from "./valuation-detail.js";
import { dataStatus, filterSelect, kpiTile, note, searchField } from "./view.js";

// Lives as long as the page, like the choices of the Watchlist.
const choice = { scope: null, search: "", show: null, sort: null, order: null, all: false };
// Pause after a letter in the search before the server is asked, in milliseconds.
const TYPING_PAUSE = 250;
// Loads the newest list again: a save may end after the user has left the view and come back.
let reloadList;

/** Build the 2x2 matrix, two fields side by side on a wide screen, and the titles outside it. */
function matrixArea({ title, title_term: titleTerm, caption, empty_note: emptyNote, cells, cell_empty_note: cellEmptyNote, summary, unassigned }) {
  const entry = ({ heading, listing, lines: texts }) => (
    el("li", null, el("strong", null, heading), listing, texts.map((text) => el("p", null, text)))
  );
  return el(
    "section",
    { class: "depot" },
    termHeading("h2", title, titleTerm),
    note(caption),
    emptyNote ? note(emptyNote) : [
      el("div", { class: "matrix" }, cells.map((cell) => el(
        "div",
        { class: "kpi" },
        el("h3", null, cell.title),
        cell.entries.length ? el("ul", { class: "facts" }, cell.entries.map(entry)) : note(cellEmptyNote),
      ))),
      note(summary),
      dataStatus(unassigned),
    ],
  );
}

/** Build everything below the filters. */
function valuationContent(data) {
  if (data.empty_note) return [note(data.empty_note)];
  return [
    el("div", { class: "kpis" }, data.kpis.map(kpiTile)),
    ...data.kpi_captions.map(note),
    matrixArea(data.matrix),
    el("h2", null, data.table_title),
    note(data.table_caption),
    data.rows.length
      ? positionTable(data.rows, (row) => openDetail(row, () => reloadList()), data.table_title, choice)
      : note(data.no_rows_note),
    dataStatus(data.excluded),
    dataStatus(data.data_status),
  ];
}

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function valuationView() {
  const head = el("div", { class: "depot" });
  // Built once, so the search field keeps the focus while the answers change below it.
  const filters = el("div", { class: "filters list-controls" });
  const content = el("div", { class: "depot" }, note("Innerer Wert wird geladen …"));
  let latest = 0;
  let typing;

  /** Load the chosen rows; until then the previous ones stay visible, but dimmed. */
  async function load() {
    clearTimeout(typing); // this request already carries the typed text
    const request = ++latest;
    content.setAttribute("aria-busy", true);
    const { scope, search, show, sort, order } = choice;
    const params = new URLSearchParams(
      Object.entries({ scope, q: search, show, sort, order }).filter(([, value]) => value),
    );
    let data;
    try {
      data = await api(`/api/valuation?${params}`);
    } catch (error) {
      data = { available: false, message: error.message };
    }
    // A slow answer must not replace the choice made after it.
    if (request !== latest) return;
    if (data.available) {
      // Redrawn with every answer: a newer snapshot brings its own time.
      head.replaceChildren(
        ...(data.demo_note ? [el("p", { class: "notice" }, data.demo_note)] : []),
        note(data.explain),
        note(data.stand),
      );
      if (!data.empty_note && !filters.children.length) {
        const { scope: scopes, show: shows, sort: sorts, order: orders } = data.filters;
        filters.append(
          searchField(choice, "Name, Ticker, Kategorie", () => {
            clearTimeout(typing);
            typing = setTimeout(load, TYPING_PAUSE);
          }),
          filterSelect(scopes, choice, "scope", load),
          filterSelect(shows, choice, "show", load),
          filterSelect(sorts, choice, "sort", load),
          filterSelect(orders, choice, "order", load),
        );
      }
    }
    content.replaceChildren(...(data.available ? valuationContent(data) : [note(data.message)]));
    content.removeAttribute("aria-busy");
  }

  reloadList = load;
  load();
  return el("div", { class: "depot" }, head, filters, content);
}
