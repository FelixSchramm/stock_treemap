/**
 * Depot › Rendite `#/depot/rendite`: the stored result of `GET /api/depot/performance`. The server
 * formats every figure; here the ETF is chosen and the time axis of the euro charts is cropped.
 */
import { color, DASHES } from "../kit/line.js";
import { el, svg } from "./dom.js";
import { termHeading, termHint } from "./term.js";
import { figureTable, filterSelect, kpiTile, lineArea, note, storedView } from "./view.js";

// Lives as long as the page, like the choices of Bestand.
const choice = { etf: null, range: "Gesamt" };

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function performanceView() {
  return storedView("Rendite", "/api/depot/performance", performanceContent);
}

/**
 * Keep the series of the chosen ETF and the points from a day on; nothing is calculated.
 *
 * @param {object} panel Panel of `kit/line.js`, but the `x` of a series is its position in `days`; a series
 *   with `option` belongs to that ETF.
 * @param {string[][]} days Ascending ISO days the series share.
 * @param {string} etf Chosen ETF.
 * @param {?string} from First ISO day to show, null for all.
 * @returns {object} Panel to draw.
 */
export function visiblePanel(panel, days, etf, from) {
  const inRange = (day) => from === null || day >= from;
  return {
    ...panel,
    series: panel.series.filter((one) => !one.option || one.option === etf).map((one) => {
      const x = days[one.x];
      const start = x.filter((day) => !inRange(day)).length; // days ascend
      return { ...one, x: x.slice(start), y: one.y.slice(start), text: one.text.slice(start) };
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
function chartNodes({ title, term, panel, note: text }, days, from) {
  const shown = visiblePanel(panel, days, choice.etf, from);
  return [termHeading("h2", title, term), chartLegend(shown), lineArea(shown), ...(text ? [note(text)] : [])];
}

/** Build the three charts with the choice of the ETF and of the crop of the euro charts. */
function chartArea({ etf, ranges, days, euro, index }) {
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
    charts.replaceChildren(...euro.flatMap((chart) => chartNodes(chart, days, from)), ...chartNodes(index, days, null));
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
  const hint = termHint();
  return [
    el("div", { class: "kpis performance" }, data.kpis.map(kpiTile)),
    note(`Stand ${data.data_date}`),
    ...(data.start_note ? [note(data.start_note)] : []),
    ...(hint ? [hint] : []),
    termHeading("h2", "Vergleich mit fünf ETFs", "begriff-etf-vergleich"),
    figureTable(comparison),
    note(comparison.note),
    ...chartArea(data.charts),
    termHeading("h2", "Rechenvarianten", "begriff-rechenvarianten"),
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
