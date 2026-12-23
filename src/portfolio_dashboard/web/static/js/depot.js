/**
 * Depot view `#/depot`: Zeitraum, KPIs, filters, treemap and position list of `GET /api/depot`.
 */
import { legend, render } from "../kit/treemap.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { openPosition, positionTable, searchPositions, sortPositions } from "./positions.js";

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = {
  period: "heute", instrument_type: null, category: null, hideMissing: null,
  search: "", sort: null, order: null,
};
// Streamlit's "Sortierung" descends; a click on its column headers also ascends.
const ORDERS = ["Absteigend", "Aufsteigend"];

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function depotView() {
  // Built once per view, so a keyboard user keeps the focus on the chosen Zeitraum.
  const periods = el("div", { class: "segments", role: "group", "aria-label": "Zeitraum" });
  const content = el("div", { class: "depot" }, note("Depot wird geladen …"));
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
      data = await api(`/api/depot?period=${choice.period}`);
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
    content.replaceChildren(...(data.available ? depotContent(data) : [note(data.message)]));
    content.removeAttribute("aria-busy");
  }

  load();
  return el("div", null, periods, content);
}

/** Build a small secondary text. */
function note(text) {
  return el("p", { class: "note" }, text);
}

/** Build one KPI tile. */
function kpiTile(kpi) {
  return el(
    "div",
    { class: "kpi" },
    el("p", { class: "kpi-label" }, kpi.label),
    renderCell(kpi),
    kpi.note && el("p", { class: "kpi-note", title: kpi.help }, kpi.note),
  );
}

/**
 * Build everything below the Zeitraum. Filters redraw only the map and the list; KPIs always describe
 * the whole depot.
 *
 * @param {object} data Available view model of `/api/depot`.
 * @returns {Node[]} Nodes of the view.
 */
function depotContent(data) {
  const { instrument_type: type, category } = data.filters;
  const hide = data.hide_missing; // null for "Seit Kauf", which always shows every tile
  const map = el("div", { class: "treemap" });
  const mapArea = el("div", { class: "depot map-area" });
  const list = el("div", { class: "depot" });
  let selected = []; // positions that pass type and category
  let tiles = [];
  let scale;

  /** Draw the map at the size its container has now; a hidden one has none. */
  function draw() {
    if (!tiles.length || !map.clientWidth) return;
    map.replaceChildren(
      render(tiles, map.clientWidth, map.clientHeight, scale.high.value, `Treemap ${data.title}`),
    );
  }

  /** List the selected positions that match the search, in the chosen order. */
  function updateList() {
    const shown = sortPositions(
      searchPositions(selected, choice.search), choice.sort, choice.order === ORDERS[1],
    );
    const total = data.positions.length;
    list.replaceChildren(
      note(
        (shown.length < total
          ? `${shown.length} von ${total} aktiven Positionen sichtbar`
          : `Alle ${total} aktiven Positionen inkl. Datenlücken`) + ` · ${data.table_captions.weight}`,
      ),
      shown.length
        ? positionTable(shown, (position) => openPosition(position, data))
        : note("Keine Positionen für die aktuelle Filterauswahl."),
    );
  }

  /** Apply filters and switch. */
  function update() {
    selected = data.positions.filter(
      (position) =>
        (choice.instrument_type === type.options[0] || position.kind === choice.instrument_type) &&
        (choice.category === category.options[0] || position.categories.includes(choice.category)),
    );
    const valued = selected.filter((position) => position.value_eur.value > 0);
    const hiding = hide && choice.hideMissing;
    const visible = valued.filter((position) => !hiding || position.period.value !== null);
    tiles = visible.map((position) => ({
      name: position.name,
      value: position.value_eur.value,
      percent: position.period,
      tooltip: position.tooltip,
      onclick: () => openPosition(position, data),
    }));
    scale = visible.map((position) => position.scale)
      .reduce((widest, own) => (own.high.value > widest.high.value ? own : widest), visible[0]?.scale);
    const capped = visible.some(({ period }) => Math.abs(period.value) > scale.high.value);
    const omitted = selected.length - valued.length;
    mapArea.replaceChildren(
      ...(tiles.length
        ? [
          map,
          legend(scale),
          note(
            "Fläche: EUR-Positionswert. Farbskala symmetrisch um 0 %" +
            `${capped ? "; größere Werte sind nur farblich begrenzt, Zahlen bleiben unverändert" : ""}.`,
          ),
        ]
        : [note("Keine Position für die Treemap sichtbar.")]),
      ...(hiding ? [note(hide.note)] : []),
      ...(omitted ? [note(`${omitted} Position(en) ohne positiven EUR-Wert: keine Kachel.`)] : []),
    );
    draw();
    updateList();
  }

  /** Build one select; a remembered option the data no longer has falls back to the default. */
  function filterSelect(filter, key) {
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

  /** Build the switch that hides tiles without a course return. */
  function hideSwitch() {
    choice.hideMissing ??= hide.default;
    const onchange = (event) => {
      choice.hideMissing = event.target.checked;
      update();
    };
    return el(
      "label",
      { class: "switch" },
      el("input", { type: "checkbox", checked: choice.hideMissing, onchange }),
      hide.label,
    );
  }

  /** Build the search field of the list. */
  function searchField() {
    const oninput = (event) => {
      choice.search = event.target.value;
      updateList();
    };
    return el(
      "label",
      { class: "search" },
      "Suche",
      el("input", { type: "search", value: choice.search, placeholder: "Name oder Ticker", oninput }),
    );
  }

  const { label: statusLabel, notes: statusNotes, empty_note: emptyNote } = data.data_status;
  const nodes = [
    ...(data.message ? [el("p", { class: "notice" }, data.message)] : []),
    el("h2", null, data.title),
    el("div", { class: "kpis" }, data.kpis.map(kpiTile)),
    note(data.kpi_caption),
    ...(data.coverage_note ? [note(data.coverage_note)] : []),
    el(
      "div",
      { class: "filters" },
      filterSelect(type, "instrument_type"),
      filterSelect(category, "category"),
      hide && hideSwitch(),
    ),
    mapArea,
    el("h2", null, "Positionsübersicht"),
    note(data.table_captions.periods),
    el(
      "div",
      { class: "filters list-controls" },
      searchField(),
      filterSelect(data.filters.sort, "sort"),
      filterSelect({ label: "Reihenfolge", options: ORDERS }, "order"),
    ),
    list,
    ...data.table_notes.map(note),
    el(
      "details",
      { class: "data-status" },
      el("summary", null, `${statusLabel} (${statusNotes.length})`),
      statusNotes.length
        ? el("ul", { class: "facts" }, statusNotes.map((entry) => el("li", null, entry)))
        : note(emptyNote),
    ),
  ];
  update();
  // Draws once the view has a size, and again when the phone turns or the window changes.
  new ResizeObserver(draw).observe(map);
  return nodes;
}
