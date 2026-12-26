/**
 * Depot view `#/depot`: Zeitraum, KPIs, filters, treemap and position list of `GET /api/depot`.
 */
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { handbookLinks, openPosition, positionTable, searchPositions, sortPositions } from "./positions.js";
import { dataStatus, filterSelect, kpiTile, note, ORDERS, periodView, searchField, treemapArea } from "./view.js";

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = {
  period: "heute", instrument_type: null, category: null, hideMissing: null,
  search: "", sort: null, order: null,
};

/**
 * Build the links between the sub-areas, shown at the top of every Depot view.
 *
 * @param {?string} sub Second part of the route; anything but "rendite" and "risiko" is Bestand.
 * @returns {Element} Navigation.
 */
export function depotNav(sub) {
  const link = (href, name, current) => el("a", { href, "aria-current": current && "page" }, name);
  return el(
    "nav",
    { class: "analysis-nav", "aria-label": "Depot-Bereiche" },
    link("#/depot", "Bestand", sub !== "rendite" && sub !== "risiko"),
    link("#/depot/rendite", "Rendite", sub === "rendite"),
    link("#/depot/risiko", "Risiko", sub === "risiko"),
  );
}

/** Build the line with the result since the first purchase, which leads to Rendite. */
function totalResult(total) {
  return el(
    "div",
    { class: "total-result" },
    `${total.label}: `,
    renderCell(total),
    ` (${total.note}) · `,
    el("a", { href: "#/depot/rendite" }, "Rendite ansehen"),
  );
}

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function depotView() {
  return periodView({ name: "Depot", path: "/api/depot", choice, content: depotContent });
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
  const map = treemapArea(`Treemap ${data.title}`, "Fläche: EUR-Positionswert");
  const breadth = el("div", { class: "breadth" });
  const mapArea = el("div", { class: "depot map-area" });
  const list = el("div", { class: "depot" });
  let selected = []; // positions that pass type and category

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
    const evaluable = selected.filter((position) => position.above_sma200 !== null);
    breadth.replaceChildren(
      note(
        `${evaluable.filter((position) => position.above_sma200).length} von ${evaluable.length} auswertbaren ` +
        `Positionen über dem SMA200 · ${selected.length - evaluable.length} ohne ausreichende Daten`,
      ),
      handbookLinks(data.hints.sma200),
    );
    const valued = selected.filter((position) => position.value_eur.value > 0);
    const hiding = hide && choice.hideMissing;
    const visible = valued.filter((position) => !hiding || position.period.value !== null);
    const tiles = visible.map((position) => ({
      name: position.name,
      value: position.value_eur.value,
      percent: position.period,
      scale: position.scale,
      tooltip: position.tooltip,
      onclick: () => openPosition(position, data),
    }));
    const omitted = selected.length - valued.length;
    mapArea.replaceChildren(
      ...(tiles.length ? map.show(tiles) : [note("Keine Position für die Treemap sichtbar.")]),
      ...(hiding ? [note(hide.note)] : []),
      ...(omitted ? [note(`${omitted} Position(en) ohne positiven EUR-Wert: keine Kachel.`)] : []),
    );
    map.draw();
    updateList();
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
    el("div", { class: "kpis lead" }, data.kpis.map(kpiTile)),
    note(data.kpi_caption),
    ...(data.coverage_note ? [note(data.coverage_note)] : []),
    // Null without a stored result.
    ...(data.total_result ? [totalResult(data.total_result)] : []),
    el(
      "div",
      { class: "filters" },
      filterSelect(type, choice, "instrument_type", update),
      filterSelect(category, choice, "category", update),
      hide && hideSwitch(),
    ),
    breadth,
    mapArea,
    el("h2", null, "Positionsübersicht"),
    note(data.table_captions.periods),
    el(
      "div",
      { class: "filters list-controls" },
      searchField(choice, "Name oder Ticker", updateList),
      filterSelect(data.filters.sort, choice, "sort", updateList),
      filterSelect({ label: "Reihenfolge", options: ORDERS }, choice, "order", updateList),
    ),
    list,
    ...data.table_notes.map(note),
    dataStatus(data.data_status),
  ];
  update();
  return nodes;
}
