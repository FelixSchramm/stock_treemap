/**
 * Depot › Rendite `#/depot/rendite`: the stored result of `GET /api/depot/performance`. The server
 * formats every figure; here the ETF is chosen and the time axis of the euro charts is cropped.
 */
import { color, DASHES } from "../kit/line.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el, svg } from "./dom.js";
import { filterSelect, kpiTile, lineArea, note } from "./view.js";

// Lives as long as the page, like the choices of Bestand.
const choice = { etf: null, range: "Gesamt" };

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function performanceView() {
  const content = el("div", { class: "depot" }, note("Rendite wird geladen …"));
  api("/api/depot/performance")
    .catch((error) => ({ available: false, message: error.message }))
    .then((data) => content.replaceChildren(...(data.available ? performanceContent(data) : [note(data.message)])));
  return content;
}

/**
 * Keep the series of the chosen ETF and the points from a day on; nothing is calculated.
 *
 * @param {object} panel Panel of `kit/line.js`; a series with `option` belongs to that ETF.
 * @param {string} etf Chosen ETF.
 * @param {?string} from First ISO day to show, null for all.
 * @returns {object} Panel to draw.
 */
export function visiblePanel(panel, etf, from) {
  const inRange = (day) => from === null || day >= from;
  return {
    ...panel,
    series: panel.series.filter((one) => !one.option || one.option === etf).map((one) => {
      const start = one.x.filter((day) => !inRange(day)).length; // days ascend
      return { ...one, x: one.x.slice(start), y: one.y.slice(start), text: one.text.slice(start) };
    }),
    overlays: panel.overlays.filter((one) => inRange(one.x)),
  };
}

/** Name the series with their line styles, so they differ without colour too. */
function chartLegend({ series, overlays }) {
  return el(
    "ul",
    { class: "theme-legend" },
    series.map((one) => el(
      "li",
      null,
      svg(
        "svg",
        { width: 28, height: 8, "aria-hidden": "true" },
        svg("line", {
          x1: 0, x2: 28, y1: 4, y2: 4, style: `stroke: ${color(one.color)}`,
          "stroke-width": one.width, "stroke-dasharray": DASHES[one.dash],
        }),
      ),
      one.name,
    )),
    overlays.length > 0 && el("li", null, "◆ größte Handelstage"),
  );
}

/** Build heading, legend, chart and note of one chart. */
function chartNodes({ title, panel, note: text }, from) {
  const shown = visiblePanel(panel, choice.etf, from);
  return [el("h2", null, title), chartLegend(shown), lineArea(shown), ...(text ? [note(text)] : [])];
}

/** Build a table of value cells; the first cell of a row is its heading. */
function figureTable({ label, columns, rows, empty }) {
  if (!rows.length) return note(empty);
  return el(
    "div",
    // Focusable, so a keyboard user can scroll to the columns off screen.
    { class: "table-scroll figures", role: "region", "aria-label": label, tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, columns.map((column) => el("th", { scope: "col" }, column)))),
      el("tbody", null, rows.map(([first, ...rest]) => el(
        "tr",
        null,
        el("th", { scope: "row" }, renderCell(first)),
        rest.map((cell) => el("td", null, renderCell(cell))),
      ))),
    ),
  );
}

/** Build the three charts with the choice of the ETF and of the crop of the euro charts. */
function chartArea({ etf, ranges, euro, index }) {
  const charts = el("div", { class: "depot" });
  const buttons = ranges.map(({ label }) => el("button", {
    type: "button",
    onclick: () => {
      choice.range = label;
      draw();
    },
  }, label));

  /** Mark the chosen crop and draw all charts for both choices. */
  function draw() {
    for (const [i, button] of buttons.entries()) {
      button.setAttribute("aria-pressed", ranges[i].label === choice.range);
    }
    const { from } = ranges.find((range) => range.label === choice.range);
    charts.replaceChildren(...euro.flatMap((chart) => chartNodes(chart, from)), ...chartNodes(index, null));
  }

  // Sets `choice.etf`, so it is built before the first drawing.
  const select = filterSelect(etf, choice, "etf", draw);
  draw();
  return [
    el("div", { class: "filters" }, select),
    el("div", { class: "segments", role: "group", "aria-label": "Zeitraum der Euro-Diagramme" }, buttons),
    charts,
  ];
}

/**
 * Build all parts of the page.
 *
 * @param {object} data Available view model of `/api/depot/performance`.
 * @returns {Node[]} Nodes of the view.
 */
function performanceContent(data) {
  const { comparison, variants, years, sales } = data;
  return [
    el("div", { class: "kpis performance" }, data.kpis.map(kpiTile)),
    note(`Stand ${data.data_date}`),
    el("h2", null, "Vergleich mit fünf ETFs"),
    figureTable(comparison),
    note(comparison.note),
    ...chartArea(data.charts),
    el("h2", null, "Rechenvarianten"),
    figureTable(variants.table),
    el("div", { class: "kpis" }, variants.kpis.map(kpiTile)),
    el("h2", null, "Jahr für Jahr"),
    figureTable(years.table),
    el("h3", null, years.etf_table.label),
    figureTable(years.etf_table),
    note(years.note),
    el("h2", null, "Verkäufe"),
    el("div", { class: "kpis" }, sales.kpis.map(kpiTile)),
    ...sales.tables.flatMap((table) => [el("h3", null, table.label), figureTable(table)]),
    note(sales.note),
    el("h2", null, "Hinweise"),
    el("ul", { class: "facts" }, data.notes.map((entry) => el("li", null, entry))),
  ];
}
