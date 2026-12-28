/**
 * Watchlist view `#/watchlist`: Zeitraum, KPIs, filters, heatmap treemap and list of `GET /api/watchlist`.
 * The server marks the rows of the candidate filter; the view only filters.
 */
import { el } from "./dom.js";
import { lines, positionTable, searchPositions, sortPositions } from "./positions.js";
import { openSheet } from "./sheet.js";
import { termButton, termHeading } from "./term.js";
import { dataStatus, filterSelect, kpiTile, note, ORDERS, periodView, searchField, treemapArea } from "./view.js";

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = {
  period: "heute", instrument_type: null, category: null, candidates: false, search: "", sort: null, order: null,
  all: false,
};

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function watchlistView() {
  return periodView({ name: "Watchlist", path: "/api/watchlist", choice, content: watchlistContent });
}

/** Open the detail sheet of one row: every value and all four periods as text, without hover. */
function openRow({ name, ticker, detail_lines: details }, { title, title_term: titleTerm }) {
  openSheet(
    ticker ? `${name} (${ticker})` : name,
    el(
      "div",
      { class: "position" },
      termHeading("h3", title, titleTerm),
      lines(details),
    ),
  );
}

/**
 * Build everything below the Zeitraum. Search and filters redraw the map and the list; KPIs always
 * describe the whole Watchlist.
 *
 * @param {object} data Available view model of `/api/watchlist`.
 * @returns {Node[]} Nodes of the view.
 */
function watchlistContent(data) {
  const head = [
    ...(data.message ? [el("p", { class: "notice" }, data.message)] : []),
    el("h2", null, data.title),
  ];
  if (data.empty_note) return [...head, note(data.empty_note), dataStatus(data.data_status)];

  const { instrument_type: type, category, sort } = data.filters;
  const map = treemapArea(`Treemap ${data.title}`, "Fläche: gleich gewichtet je Watchlist-Wert", true);
  const mapArea = el("div", { class: "depot map-area" });
  const list = el("div", { class: "depot" });

  /** Show the rows that pass search and filters, in the chosen order, as tiles and as list. */
  function update() {
    const [allTypes, allCategories] = [type.options[0], category.options[0]];
    const selected = data.rows.filter(
      (row) =>
        (choice.instrument_type === allTypes || row.kind === choice.instrument_type) &&
        (choice.category === allCategories || row.category === choice.category) &&
        (!choice.candidates || row.candidate),
    );
    const shown = sortPositions(
      searchPositions(selected, choice.search), choice.sort, choice.order === ORDERS[1],
    );
    const tiles = shown.map((row) => ({
      name: row.name,
      value: 1, // no EUR position value: every row gets the same area
      percent: row.period,
      scale: row.scale,
      tag: row.tag,
      tooltip: row.tooltip,
      onclick: () => openRow(row, data),
    }));
    mapArea.replaceChildren(
      ...(tiles.length ? map.show(tiles) : [note("Keine Watchlist-Einträge für die Heatmap sichtbar.")]),
    );
    map.draw();

    const filtered = choice.search.trim() || choice.instrument_type !== allTypes ||
      choice.category !== allCategories || choice.candidates;
    const count = filtered
      ? `${shown.length} von ${data.rows.length} Einträgen sichtbar`
      : `Alle ${data.rows.length} Einträge`;
    list.replaceChildren(
      note(`${count} · ${data.table_caption}`),
      shown.length
        ? positionTable(shown, (row) => openRow(row, data), "Watchlist-Übersicht", choice)
        : note("Keine Watchlist-Einträge für die aktuelle Filterauswahl."),
    );
  }

  const onchange = (event) => {
    choice.candidates = event.target.checked;
    update();
  };
  const candidates = el(
    "label",
    { class: "switch" },
    el("input", { type: "checkbox", checked: choice.candidates, onchange }),
    data.candidate_filter.label,
  );
  // The switch stays a plain switch: the name in the note next to it opens the term.
  const { label, term, note: rule } = data.candidate_filter;
  const [before, after] = rule.split(label);

  const nodes = [
    ...head,
    el("div", { class: "kpis" }, data.kpis.map(kpiTile)),
    ...data.kpi_captions.map(note),
    el(
      "div",
      { class: "filters list-controls" },
      searchField(choice, "Name, Ticker, Yahoo-Symbol, Kategorie", update),
      filterSelect(type, choice, "instrument_type", update),
      filterSelect(category, choice, "category", update),
      filterSelect(sort, choice, "sort", update),
      filterSelect({ label: "Reihenfolge", options: ORDERS }, choice, "order", update),
      candidates,
    ),
    el("p", { class: "note" }, before, termButton(label, term), after),
    el("h2", null, data.heatmap_title),
    mapArea,
    el("h2", null, "Watchlist-Übersicht"),
    list,
    dataStatus(data.data_status),
  ];
  update();
  return nodes;
}
