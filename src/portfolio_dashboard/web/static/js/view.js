/**
 * Parts the Depot, Watchlist, Märkte and Innerer-Wert views share: Zeitraum, KPI tiles, filter fields, tables of value
 * cells, treemap area, line chart area and data status.
 */
import { render as renderLines } from "../kit/line.js";
import { legend, render } from "../kit/treemap.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { termButton } from "./term.js";

// Streamlit's "Sortierung" descends; a click on its column headers also ascends.
export const ORDERS = ["Absteigend", "Aufsteigend"];
const LINE_HEIGHT = 240;

/** Build a small secondary text. */
export function note(text) {
  return el("p", { class: "note" }, text);
}

/** Build one KPI tile; with a `term` its label is a button that explains it. */
export function kpiTile(kpi) {
  return el(
    "div",
    { class: "kpi" },
    el("p", { class: "kpi-label" }, kpi.term ? termButton(kpi.label, kpi.term, kpi.help) : kpi.label),
    // A note below that already gives the reason leaves nothing for a mark to add.
    renderCell(kpi.note?.includes(kpi.reason) ? { ...kpi, reason: undefined } : kpi),
    // A phone shows no `title`, so `help` is a line of the term's field.
    kpi.note && el("p", { class: "kpi-note" }, kpi.note),
  );
}

/**
 * Build a view over the stored result of one endpoint, which has no Zeitraum.
 *
 * @param {string} name Name for the loading text.
 * @param {string} path API path.
 * @param {function(object): Node[]} build Builder of an available view model.
 * @returns {Element} View that fills itself once the server has answered.
 */
export function storedView(name, path, build) {
  const content = el("div", { class: "depot" }, note(`${name} wird geladen …`));
  api(path)
    .catch((error) => ({ available: false, message: error.message }))
    .then((data) => content.replaceChildren(...(data.available ? build(data) : [note(data.message)])));
  return content;
}

/**
 * Build a table of value cells; the first cell of a row is its heading. A column heading named in `terms`
 * is a button that explains it.
 */
export function figureTable({ label, columns, rows, empty, terms = {} }) {
  if (!rows.length) return note(empty);
  return el(
    "div",
    // Focusable, so a keyboard user can scroll to the columns off screen.
    { class: "table-scroll figures", role: "region", "aria-label": label, tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, columns.map((column) => (
        el("th", { scope: "col" }, terms[column] ? termButton(column, terms[column]) : column)
      )))),
      el("tbody", null, rows.map(([first, ...rest]) => el(
        "tr",
        null,
        el("th", { scope: "row" }, renderCell(first)),
        rest.map((cell) => el("td", null, renderCell(cell))),
      ))),
    ),
  );
}

/**
 * Build a view with the Zeitraum control over the view model of one endpoint.
 *
 * @param {{name: string, path: string, choice: {period: string}, content: function(object): Node[]}} view
 *   Name for the loading text, API path, remembered choices and the builder of an available view model.
 * @returns {Element} View that fills itself once the server has answered.
 */
export function periodView({ name, path, choice, content: build }) {
  // Built once per view, so a keyboard user keeps the focus on the chosen Zeitraum.
  const periods = el("div", { class: "segments", role: "group", "aria-label": "Zeitraum" });
  const content = el("div", { class: "depot" }, note(`${name} wird geladen …`));
  let latest = 0;

  /** Mark the chosen Zeitraum. */
  function markPeriod() {
    for (const button of periods.children) {
      button.setAttribute("aria-pressed", button.getAttribute("value") === choice.period);
    }
  }

  /** Load the chosen Zeitraum; until then the previous one stays visible, but dimmed. */
  async function load() {
    latest += 1;
    const request = latest;
    content.setAttribute("aria-busy", true);
    let data;
    try {
      data = await api(`${path}?period=${choice.period}`);
    } catch (error) {
      data = { available: false, message: error.message };
    }
    // A slow answer must not replace the Zeitraum chosen after it.
    if (request !== latest) return;
    if (data.available && !periods.children.length) {
      periods.append(...data.periods.map(({ key, label }) => {
        const onclick = () => {
          choice.period = key;
          markPeriod();
          load();
        };
        return el("button", { type: "button", value: key, onclick }, label);
      }));
      markPeriod();
    }
    content.replaceChildren(...(data.available ? build(data) : [note(data.message)]));
    content.removeAttribute("aria-busy");
  }

  load();
  return el("div", null, periods, content);
}

/**
 * Build one select; a remembered option the data no longer has falls back to the first one.
 *
 * @param {{label: string, options: string[]}} filter Label and options.
 * @param {object} choice Remembered choices.
 * @param {string} key Entry of `choice` this select sets.
 * @param {function(): void} update Redraws what depends on it.
 * @returns {Element} Labelled select.
 */
export function filterSelect(filter, choice, key, update) {
  if (!filter.options.includes(choice[key])) [choice[key]] = filter.options;
  const onchange = (event) => {
    choice[key] = event.target.value;
    update();
  };
  return el(
    "label",
    null,
    filter.label,
    el("select", { onchange },
      // Without a value the browser reports the text with its inner spaces collapsed.
      filter.options.map((option) => (
        el("option", { value: option, selected: option === choice[key] }, option)
      ))),
  );
}

/**
 * Build the search field over `choice.search`.
 *
 * @param {{search: string}} choice Remembered choices.
 * @param {string} placeholder What the search looks into.
 * @param {function(): void} update Redraws what depends on it.
 * @returns {Element} Labelled search field.
 */
export function searchField(choice, placeholder, update) {
  const oninput = (event) => {
    choice.search = event.target.value;
    update();
  };
  return el(
    "label",
    { class: "search" },
    "Suche",
    el("input", { type: "search", value: choice.search, placeholder, oninput }),
  );
}

/**
 * Height of a map with equal tiles, the rule of `ui.heatmap_height` in the Streamlit app.
 *
 * @param {number} count Number of tiles.
 * @returns {number} 480 px up to 24 tiles, then 4 px more per tile up to 1400 px.
 */
export function mapHeight(count) {
  return Math.min(1400, Math.max(480, 480 + (count - 24) * 4));
}

/**
 * Treemap with its legend and scale note, redrawn when its size changes.
 *
 * @param {string} label Accessible name of the map.
 * @param {string} area What the area of a tile stands for.
 * @param {boolean} [grows] Make the map higher with many tiles, for tiles of equal size.
 * @returns {{show: function(object[]): Node[], draw: function(): void}} `show` takes at least one tile of
 *   `render` with the `scale` `{low, high}` it needs on its own and returns the nodes; `draw` draws the
 *   map once the nodes are on the page.
 */
export function treemapArea(label, area, grows = false) {
  const map = el("div", { class: "treemap" });
  let tiles = [];
  let scale;

  /** Draw the map at the size its container has now; a hidden one has none. */
  function draw() {
    if (!tiles.length || !map.clientWidth) return;
    map.replaceChildren(render(tiles, map.clientWidth, map.clientHeight, scale.high.value, label));
  }

  /** Take over the tiles; the widest own scale is the scale of all of them. */
  function show(shown) {
    tiles = shown;
    if (grows) map.setAttribute("style", `height: ${mapHeight(tiles.length)}px`);
    scale = tiles.map((tile) => tile.scale)
      .reduce((widest, own) => (own.high.value > widest.high.value ? own : widest));
    const capped = tiles.some(({ percent }) => Math.abs(percent.value) > scale.high.value);
    return [
      map,
      legend(scale),
      note(
        `${area}. Farbskala symmetrisch um 0 %` +
        `${capped ? "; größere Werte sind nur farblich begrenzt, Zahlen bleiben unverändert" : ""}.`,
      ),
    ];
  }

  // Draws once the view has a size, and again when the phone turns or the window changes.
  new ResizeObserver(draw).observe(map);
  return { show, draw };
}

/**
 * Chart drawn at the width of its container, redrawn when that width changes.
 *
 * @param {object} chart `chart` of `render` in `kit/line.js`, or of `draw`.
 * @param {number} height SVG height in pixels.
 * @param {function(object, number, number): Element[]} draw Another `render` of the kit.
 * @returns {Element} Container that draws itself once it is on the page.
 */
export function lineArea(chart, height = LINE_HEIGHT, draw = renderLines) {
  const node = el("div", { class: "line-chart" });
  let width;
  new ResizeObserver(() => {
    // Only a new width redraws: a readout that wraps changes the height and must keep its selection.
    if (!node.clientWidth || node.clientWidth === width) return;
    width = node.clientWidth;
    node.replaceChildren(...draw(chart, width, height));
  }).observe(node);
  return node;
}

/**
 * Build a collapsed list of notes, such as the data status.
 *
 * @param {{label: string, notes: string[], empty_note: string, caption: (string|undefined)}} status
 *   For example `data_status` of the view model; `caption` explains the list.
 * @returns {Element} Collapsed section.
 */
export function dataStatus({ label, notes, empty_note: emptyNote, caption }) {
  return el(
    "details",
    { class: "data-status" },
    el("summary", null, `${label} (${notes.length})`),
    caption && note(caption),
    notes.length
      ? el("ul", { class: "facts" }, notes.map((entry) => el("li", null, entry)))
      : note(emptyNote),
  );
}
