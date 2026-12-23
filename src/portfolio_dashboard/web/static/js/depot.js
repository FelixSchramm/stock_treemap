/**
 * Depot view `#/depot`: Zeitraum, KPIs, filters and treemap of `GET /api/depot`.
 */
import { legend, render } from "../kit/treemap.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = { period: "heute", instrument_type: null, category: null, hideMissing: null };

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
 * Build everything below the Zeitraum. Filters redraw only the map; KPIs always describe the whole depot.
 *
 * @param {object} data Available view model of `/api/depot`.
 * @returns {Node[]} Nodes of the view.
 */
function depotContent(data) {
  const { instrument_type: type, category } = data.filters;
  const hide = data.hide_missing; // null for "Seit Kauf", which always shows every tile
  const map = el("div", { class: "treemap" });
  const mapArea = el("div", { class: "depot" });
  let tiles = [];
  let scale;

  /** Draw the map at the size its container has now; a hidden one has none. */
  function draw() {
    if (!tiles.length || !map.clientWidth) return;
    map.replaceChildren(
      render(tiles, map.clientWidth, map.clientHeight, scale.high.value, `Treemap ${data.title}`),
    );
  }

  /** Apply filters and switch. */
  function update() {
    const selected = data.positions.filter(
      (position) =>
        (choice.instrument_type === type.options[0] || position.kind === choice.instrument_type) &&
        (choice.category === category.options[0] || position.categories.includes(choice.category)),
    );
    const valued = selected.filter((position) => position.value_eur.value > 0);
    const hiding = hide && choice.hideMissing;
    const visible = valued.filter((position) => !hiding || position.period.value !== null);
    tiles = visible.map(({ name, value_eur, period, tooltip }) => (
      { name, value: value_eur.value, percent: period, tooltip }
    ));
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
  ];
  update();
  // Draws once the view has a size, and again when the phone turns or the window changes.
  new ResizeObserver(draw).observe(map);
  return nodes;
}
