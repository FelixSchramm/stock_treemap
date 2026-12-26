/**
 * Märkte view `#/maerkte`: market clock, calendar, breadth, treemap, tables and market sentiment of
 * `GET /api/markets`, and the index detail `#/maerkte/<index>` of `GET /api/markets/index/<name>`.
 */
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { named } from "./positions.js";
import { termHeading } from "./term.js";
import { kpiTile, lineArea, note, periodView, treemapArea } from "./view.js";

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = { period: "heute", group: null };

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function marketsView() {
  return periodView({ name: "Märkte", path: "/api/markets", choice, content: marketsContent });
}

/**
 * Build the detail of one index and load its data; the Zeitraum is the one of the overview.
 *
 * @param {string} sub Second part of the route, the percent-encoded name of the index.
 * @returns {Element} Back link and a view that fills itself once the server has answered.
 */
export function indexView(sub) {
  let name = sub;
  try {
    name = decodeURIComponent(sub);
  } catch {
    // A hand-typed "%" stays as it is; the server does not know such an index.
  }
  return el(
    "div",
    null,
    el("p", { class: "back" }, el("a", { href: "#/maerkte" }, "← Zurück zur Übersicht")),
    periodView({ name, path: `/api/markets/index/${encodeURIComponent(name)}`, choice, content: indexContent }),
  );
}

/** Build the current level of the index with its change and the one-year curve. */
function indexLevel({ label, term, help, period, change, curve, ...value }) {
  return [
    el(
      "div",
      { class: "kpi" },
      el("p", { class: "kpi-label" }, named({ label, term })),
      renderCell(value),
      el("p", { class: "kpi-note" }, renderCell(change), ` ${period}`),
    ),
    curve.x.length > 0 && lineArea({ series: [curve], label: `Verlauf ${curve.name}` }),
    note(help),
  ];
}

/**
 * Build everything below the Zeitraum of the index detail.
 *
 * @param {object} data Available view model of `/api/markets/index/<name>`.
 * @returns {Node[]} Nodes of the view.
 */
function indexContent(data) {
  const map = treemapArea(`Treemap ${data.name}`, data.area);
  const heading = "Unternehmen im Index";
  return [
    el("h2", null, data.title),
    note(data.stand),
    ...(data.level ? indexLevel(data.level) : []),
    el("div", { class: "kpis" }, data.kpis.map(kpiTile)),
    ...map.show(data.tiles),
    note(data.caption),
    el("h2", null, heading),
    symbolTable(data.members, heading),
  ].filter(Boolean);
}

/** Address of the index detail, `null` for a symbol without one. */
export function detailHref({ name, detail }) {
  return detail ? `#/maerkte/${encodeURIComponent(name)}` : null;
}

/** Build one box per exchange with its local time and status. */
function clock(venues) {
  return el(
    "ul",
    { class: "clock" },
    venues.map(({ label, time, status }) => el(
      "li",
      { class: "kpi", "data-status": status },
      el("p", { class: "venue" }, label),
      note(`${time} · ${status}`),
    )),
  );
}

/** Build the releases of one calendar column. */
function eventList(events) {
  return el(
    "ul",
    { class: "events" },
    events.map(({ when, name, meta, rate }) => el(
      "li",
      { class: rate ? "event rate" : "event" },
      note(when),
      el("p", { class: "event-name" }, name),
      note(meta),
    )),
  );
}

/** Build the calendar: upcoming releases per column, the last released ones collapsed. */
export function calendar({ title, columns, notes, empty_note: emptyNote, released_label: releasedLabel }) {
  return [
    el("h2", null, title),
    el(
      "div",
      { class: "event-columns" },
      columns.map(({ name, upcoming, released }) => el(
        "div",
        null,
        el("h3", null, name),
        upcoming.length ? eventList(upcoming) : note(emptyNote),
        released.length > 0 &&
          el("details", { class: "data-status" }, el("summary", null, releasedLabel), eventList(released)),
      )),
    ),
    ...notes.map(note),
  ];
}

/** Build the table of symbols with price and all four periods; an index with a detail view is a link. */
function symbolTable(symbols, label) {
  return el(
    "div",
    // Focusable, so a keyboard user can scroll to the columns off screen.
    { class: "table-scroll symbols", role: "region", "aria-label": label, tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, symbols[0].fields.map((field) => el("th", { scope: "col" }, named(field))))),
      el("tbody", null, symbols.map((symbol) => el(
        "tr",
        null,
        el("th", { scope: "row" }, symbol.detail ? el("a", { href: detailHref(symbol) }, symbol.name) : symbol.name),
        symbol.fields.slice(1).map((field) => el("td", null, renderCell(field))),
      ))),
    ),
  );
}

/** Build the card of one market-wide indicator; texts and badges come from the server. */
function sentimentCard({
  label, term, unit, rating, badges, warning, as_of: asOf, fetched_at: fetchedAt,
  source_name: sourceName, source_url: sourceUrl, attribution, ...value
}) {
  return el(
    "li",
    { class: "kpi" },
    el("p", { class: "kpi-label" }, named({ label, term })),
    el("p", { class: "badges" }, badges.map((badge) => el("span", { class: "badge", "data-badge": badge }, badge))),
    renderCell(value),
    note(`Einheit: ${unit}`),
    rating && note(`Einstufung: ${rating}`),
    asOf && note(`Datenstand: ${asOf}`),
    asOf && fetchedAt && note(`Abruf: ${fetchedAt}`),
    warning && note(warning),
    el(
      "p",
      { class: "note source" },
      "Quelle: ",
      el("a", { href: sourceUrl, target: "_blank", rel: "noopener" }, sourceName),
      ` · ${attribution}`,
    ),
  );
}

/** Build the market-wide sentiment section; an older snapshot has no indicators. */
function sentiment({ title, disclaimer, indicators, empty_note: emptyNote }) {
  return [
    el("h2", null, title),
    note(disclaimer),
    indicators.length ? el("ul", { class: "sentiment" }, indicators.map(sentimentCard)) : note(emptyNote),
  ];
}

/**
 * Build everything below the Zeitraum. "Ansicht" picks the group of breadth, treemap and table.
 *
 * @param {object} data Available view model of `/api/markets`.
 * @returns {Node[]} Nodes of the view.
 */
function marketsContent(data) {
  const names = data.groups.map((group) => group.name);
  if (!names.includes(choice.group)) [choice.group] = names;
  const map = treemapArea("Treemap Märkte", "Fläche: gleiche Kachelgrößen, keine Gewichtung");
  const groupArea = el("div", { class: "depot" });
  const switcher = el(
    "div",
    { class: "segments", role: "group", "aria-label": "Ansicht" },
    names.map((name) => {
      const onclick = () => {
        choice.group = name;
        update();
      };
      return el("button", { type: "button", value: name, onclick }, name);
    }),
  );

  /** Show breadth, treemap and table of the chosen group. */
  function update() {
    for (const button of switcher.children) {
      button.setAttribute("aria-pressed", button.getAttribute("value") === choice.group);
    }
    const { title, title_term: titleTerm, kpis, symbols, caption } =
      data.groups.find((group) => group.name === choice.group);
    const tiles = symbols.map((symbol) => ({
      name: symbol.name,
      value: 1, // indices and sector ETFs have no common size: every tile gets the same area
      percent: symbol.period,
      scale: symbol.scale,
      tag: symbol.tag,
      tooltip: symbol.tooltip,
      href: detailHref(symbol),
    }));
    groupArea.replaceChildren(
      termHeading("h2", title, titleTerm),
      el("div", { class: "kpis" }, kpis.map(kpiTile)),
      ...map.show(tiles),
      note(caption),
      symbolTable(symbols, title),
    );
    map.draw();
  }

  const nodes = [
    ...(data.clock.length
      ? [termHeading("h2", "Börsenuhr", "begriff-boersenuhr"), clock(data.clock)]
      : []),
    ...calendar(data.events),
    switcher,
    groupArea,
    termHeading("h2", data.assets.title, data.assets.title_term),
    symbolTable(data.assets.symbols, data.assets.title),
    note(data.stand),
    ...sentiment(data.market_sentiment),
  ];
  update();
  return nodes;
}
