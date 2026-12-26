/**
 * Depot › Risiko `#/depot/risiko`: the stored result of `GET /api/depot/risk`. The server calculates
 * and formats every figure and the length of every bar; here they are only laid out.
 */
import { shareBar } from "../kit/hbar.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { handbookLinks } from "./positions.js";
import { figureTable, kpiTile, note, storedView } from "./view.js";

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function riskView() {
  return storedView("Risiko", "/api/depot/risk", riskContent);
}

/** Build named rows with their figures, a bar where there is one, or the reason there are none. */
function figureList({ rows, empty }) {
  if (!rows.length) return note(empty);
  return el("ul", { class: "bar-list" }, rows.map(({ name, cells, bar, mark, detail }) => el(
    "li",
    null,
    el(
      "div",
      { class: "bar-head" },
      el("span", { class: "bar-name" }, name, mark && el("span", { class: "badge" }, mark)),
      cells.map(renderCell),
    ),
    // Only a negative share is marked among the bars, so its bar is outlined.
    bar !== null && shareBar(bar, Boolean(mark)),
    detail && note(detail),
  )));
}

/** Build the stress cases: rule, effect in euros and percent, affected names. */
function stressList(cases) {
  return el("ul", { class: "bar-list" }, cases.map(({ label, figures, affected }) => el(
    "li",
    { class: "kpi" },
    el("p", { class: "kpi-label" }, label),
    el("div", { class: "bar-head" }, figures.map(renderCell)),
    affected && el("p", { class: "kpi-note" }, affected),
  )));
}

/**
 * Build all parts of the page.
 *
 * @param {object} data Available view model of `/api/depot/risk`.
 * @returns {Node[]} Nodes of the view.
 */
function riskContent(data) {
  const { leverage, contributions, holdings, reports } = data;
  return [
    el("div", { class: "kpis performance" }, data.kpis.map(kpiTile)),
    ...data.notes.map(note),
    handbookLinks(data.hints),
    el("h2", null, "Klumpen"),
    ...data.concentration.flatMap((list) => [el("h3", null, list.title), figureList(list)]),
    el("h2", null, "Hebelprodukte"),
    figureTable(leverage.table),
    ...leverage.notes.map(note),
    el("h2", null, "Rückschläge"),
    stressList(data.stress),
    el("h2", null, "Risikobeitrag je Basiswert"),
    note("Anteil jedes Basiswerts an der Schwankung des Depots, zusammen 100 %."),
    figureList(contributions),
    el("h2", null, "Haltedauer je Kauf"),
    figureList(holdings),
    el("h2", null, "Nächste Quartalszahlen"),
    figureTable(reports),
  ];
}
