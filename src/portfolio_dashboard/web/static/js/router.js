/**
 * Hash routes `#/<tab>` and `#/<tab>/<sub-area>` with an optional query; anything unknown opens Start.
 *
 * `subs` lists the fixed sub-areas of an analysis tab (the same names as in Streamlit). `open` tabs take
 * any second part, which their view reads itself (`#/depot/rendite`, `#/maerkte/<index>`,
 * `#/handbuch/<anchor>`).
 */

export const TABS = [
  { id: "start", name: "Start" },
  { id: "depot", name: "Depot", open: true },
  { id: "watchlist", name: "Watchlist" },
  { id: "maerkte", name: "Märkte", open: true },
  {
    id: "technik",
    name: "Technik",
    subs: {
      "signale": "Signale",
      "trend-marken": "Trend & Marken",
      "momentum": "Momentum",
      "volatilitaet": "Volatilität",
      "volumen": "Volumen",
      "rendite-risiko": "Rendite & Risiko",
    },
  },
  {
    id: "fundamental",
    name: "Fundamental",
    subs: {
      "geschaeft": "Geschäft",
      "kapital-bilanz": "Kapital & Bilanz",
      "bewertung": "Bewertung",
      "meldungen": "Meldungen",
      "innerer-wert": "Innerer Wert",
    },
  },
  {
    id: "sentiment",
    name: "Sentiment",
    subs: {
      "analysten": "Analysten",
      "ergebnisse-erwartungen": "Ergebnisse & Erwartungen",
      "eigentuemer-insider": "Eigentümer & Insider",
      "optionen": "Optionen",
    },
  },
  { id: "handbuch", name: "Handbuch", open: true },
];

export const IMPORT_ROUTE = { id: "import", name: "Claude-Import" };
export const REPORTS_ROUTE = { id: "berichte", name: "Berichte", open: true };
export const REPORT_DETAIL_ROUTE = { id: "berichte", name: "Bericht", open: true };

/** Rebuild a known return view using static routes and no query or free-form sub-area. */
export function resumeView(hash) {
  const { tab, sub } = parseRoute(hash);
  if (sub === null) return `#/${tab.id}`;
  if (tab.subs || (tab.id === "depot" && ["bestand", "rendite", "risiko"].includes(sub))) {
    return `#/${tab.id}/${sub}`;
  }
  return `#/${tab.id}`;
}

/**
 * Read a location hash.
 *
 * @param {string} hash `location.hash`, for example `#/fundamental/innerer-wert`.
 * @returns {{tab: object, sub: ?string, query: string}} Tab, optional second part and query.
 */
export function parseRoute(hash) {
  const [path, ...query] = hash.split("?");
  const [, id, sub = null] = /^#\/([^/]+)(?:\/([^/]+))?$/.exec(path) ?? [];
  if (id === IMPORT_ROUTE.id && sub === null) {
    return { tab: IMPORT_ROUTE, sub: null, query: query.join("?") };
  }
  if (id === REPORTS_ROUTE.id) {
    return { tab: sub === null ? REPORTS_ROUTE : REPORT_DETAIL_ROUTE, sub, query: query.join("?") };
  }
  const tab = TABS.find((candidate) => candidate.id === id);
  // hasOwn: `#/technik/constructor` must not pass as a sub-area.
  if (!tab || (sub !== null && !tab.open && !Object.hasOwn(tab.subs ?? {}, sub))) {
    return { tab: TABS[0], sub: null, query: "" };
  }
  return { tab, sub, query: query.join("?") };
}
