/**
 * Fundamental › Innerer Wert: KPIs, 2x2 matrix and overview table of `GET /api/valuation` (#236).
 *
 * The server filters and sorts, because KPIs and matrix follow the choice.
 */
import { api } from "./api.js";
import { el } from "./dom.js";
import { handbookLinks, lines, positionTable } from "./positions.js";
import { openSheet } from "./sheet.js";
import { dataStatus, filterSelect, kpiTile, note, searchField } from "./view.js";

// Lives as long as the page, like the choices of the Watchlist.
const choice = { scope: null, search: "", show: null, sort: null, order: null };

/** Open the detail sheet of one row: every value as text, without hover. */
function openRow({ name, ticker, detail_lines: details }, hints) {
  openSheet(
    ticker ? `${name} (${ticker})` : name,
    el("div", { class: "position" }, lines(details), handbookLinks(hints)),
  );
}

/** Build the 2x2 matrix, two fields side by side on a wide screen, and the titles outside it. */
function matrixArea({ title, hints, caption, empty_note: emptyNote, cells, cell_empty_note: cellEmptyNote, summary, unassigned }) {
  const entry = ({ heading, listing, lines: texts }) => (
    el("li", null, el("strong", null, heading), listing, texts.map((text) => el("p", null, text)))
  );
  return el(
    "section",
    { class: "depot" },
    el("h2", null, title),
    handbookLinks(hints),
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
    note(data.measures.text),
    handbookLinks(data.measures.hints),
    matrixArea(data.matrix),
    el("h2", null, data.table_title),
    note(data.table_caption),
    data.rows.length
      ? positionTable(data.rows, (row) => openRow(row, data.measures.hints), data.table_title)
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

  /** Load the chosen rows; until then the previous ones stay visible, but dimmed. */
  async function load() {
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
        note(data.explain.text),
        handbookLinks(data.explain.hints),
        note(data.stand),
      );
      if (!data.empty_note && !filters.children.length) {
        const { scope: scopes, show: shows, sort: sorts, order: orders } = data.filters;
        filters.append(
          searchField(choice, "Name, Ticker, Kategorie", load),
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

  load();
  return el("div", { class: "depot" }, head, filters, content);
}
