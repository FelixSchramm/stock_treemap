/**
 * Start view `#/start`: the market tiles of `GET /api/start`, each with its own Zeitraum and sparkline,
 * and the upcoming releases. A tile of an index with a detail view opens `#/maerkte/<index>`.
 */
import { sparkline } from "../kit/sparkline.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { calendar, detailHref } from "./markets.js";
import { note } from "./view.js";

// Chosen Zeitraum per tile name; lives as long as the page, so changing tabs keeps it.
const chosen = new Map();

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function startView() {
  const content = el("div", { class: "depot" }, note("Start wird geladen …"));

  /** Fill the view with the answer of the server, or say why there is none. */
  async function load() {
    let data;
    try {
      data = await api("/api/start");
    } catch (error) {
      data = { available: false, message: error.message };
    }
    content.replaceChildren(...(data.available ? startContent(data) : [note(data.message)]));
  }

  load();
  return content;
}

/**
 * Build one tile; its Zeitraum control redraws this tile only.
 *
 * @param {object} data Entry of `tiles` of the view model.
 * @param {{key: string, label: string}[]} periods Zeiträume in display order.
 * @param {string} fallback Zeitraum of a tile without a choice.
 * @returns {Element} Tile.
 */
function marketTile(data, periods, fallback) {
  const change = el("div", { class: "tile-change" });
  const curve = el("div", null);
  const buttons = periods.map(({ key, label }) => {
    const onclick = () => {
      chosen.set(data.name, key);
      show(key);
    };
    // Plain text, as a button must not hold the mark of a missing value: once chosen, the value above has it.
    const { display, tone } = data.periods[key].change;
    return el(
      "button",
      { type: "button", value: key, onclick },
      el("span", { class: "period" }, label),
      " ",
      el("span", { class: `tone-${tone}` }, display),
    );
  });

  /** Show change and curve of one Zeitraum. */
  function show(period) {
    const { label } = periods.find(({ key }) => key === period);
    const { change: cell, curve: values } = data.periods[period];
    change.replaceChildren(renderCell(cell), el("span", { class: "note" }, label));
    // The line takes the colour of the change it belongs to.
    curve.setAttribute("class", `tile-curve tone-${cell.tone}`);
    const line = sparkline(values, `Verlauf ${data.name}, ${label}`);
    curve.replaceChildren(line ?? note("Keine Kurve für diesen Zeitraum."));
    for (const button of buttons) button.setAttribute("aria-pressed", button.getAttribute("value") === period);
  }

  show(chosen.get(data.name) ?? fallback);
  const href = detailHref(data);
  return el(
    "section",
    { class: "tile" },
    // The link covers the whole tile (app.css), so a tap anywhere but the controls opens the detail.
    el("h3", null, href ? el("a", { class: "tile-link", href }, data.name) : data.name),
    el("div", { class: "tile-price" }, renderCell(data.price)),
    change,
    curve,
    el("div", { class: "tile-periods", role: "group", "aria-label": `Zeitraum ${data.name}` }, buttons),
  );
}

/**
 * Build the whole view.
 *
 * @param {object} data Available view model of `/api/start`.
 * @returns {Node[]} Nodes of the view.
 */
function startContent(data) {
  return [
    el("h2", null, "Märkte im Überblick"),
    el("div", { class: "tiles" }, data.tiles.map((tile) => marketTile(tile, data.periods, data.default_period))),
    note(data.note),
    ...calendar(data.events),
    note(data.stand),
  ];
}
