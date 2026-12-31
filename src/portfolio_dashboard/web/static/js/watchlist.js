/**
 * Watchlist view `#/watchlist`: Zeitraum, KPIs, filters, heatmap treemap and list of `GET /api/watchlist`.
 * When the private report archive is enabled, Watchlist rows also link conservatively to dated reports
 * without ever guessing ambiguous or duplicate-symbol matches or touching snapshot payloads.
 */
import { fetchReportHistory } from "./api.js";
import { el } from "./dom.js";
import { lines, positionTable, searchPositions, sortPositions } from "./positions.js";
import { getReportSession, onPrivateClear, onReportSessionChange } from "./report-session.js";
import {
  formatIsoDe,
  matchWatchlistRowToReports,
  replicaStatusView,
  reportArchiveHref,
  reportDetailHref,
  watchlistStatusView,
} from "./report-status.js";
import { openSheet } from "./sheet.js";
import { termButton, termHeading } from "./term.js";
import { dataStatus, filterSelect, kpiTile, note, ORDERS, periodView, searchField, treemapArea } from "./view.js";

const REPORT_PAGE_LIMIT = 200;
const REPORT_MAX_PAGES = 5;

// Lives as long as the page, so changing tabs keeps the choices; a new start begins with "Heute".
const choice = {
  period: "heute", instrument_type: null, category: null, candidates: false, search: "", sort: null, order: null,
  all: false,
};

// Ephemeral in-memory report index for Watchlist membership links; cleared on sign-out.
let archiveState = { status: "idle", reports: [], error: null };
let archiveLoadPromise = null;
let archiveEpoch = 0;
let activeSessionListener = null;

onPrivateClear(() => {
  invalidateWatchlistReports();
});

onReportSessionChange(() => {
  if (activeSessionListener) activeSessionListener();
});

/** Drop the cached Watchlist report index so deleted reports disappear on the next visit. */
export function invalidateWatchlistReports() {
  archiveEpoch += 1;
  archiveState = { status: "idle", reports: [], error: null };
  archiveLoadPromise = null;
}

/** Load bounded report summaries when the protected archive is enabled. */
async function ensureReportsLoaded(force = false) {
  if (!getReportSession().enabled) {
    archiveState = { status: "disabled", reports: [], error: null };
    return archiveState;
  }
  if (archiveLoadPromise && !force) return archiveLoadPromise;
  if (!force && archiveState.status === "ready") return archiveState;

  const myEpoch = archiveEpoch;
  archiveState = { status: "loading", reports: [], error: null };
  const work = (async () => {
    try {
      const collected = [];
      let cursor = null;
      for (let page = 0; page < REPORT_MAX_PAGES; page += 1) {
        const answer = await fetchReportHistory({ limit: REPORT_PAGE_LIMIT, cursor });
        if (myEpoch !== archiveEpoch) return archiveState;
        if (Array.isArray(answer.items)) collected.push(...answer.items);
        cursor = typeof answer.next_cursor === "string" && answer.next_cursor ? answer.next_cursor : null;
        if (!cursor) break;
      }
      archiveState = { status: "ready", reports: collected, error: null };
    } catch (error) {
      if (myEpoch !== archiveEpoch) return archiveState;
      if (error.status === 404) {
        archiveState = { status: "disabled", reports: [], error: null };
      } else {
        archiveState = {
          status: "error",
          reports: [],
          error: error.message || "Berichtsarchiv ist derzeit nicht erreichbar.",
        };
      }
    }
    return archiveState;
  })();
  archiveLoadPromise = work;
  try {
    return await work;
  } finally {
    if (archiveLoadPromise === work) archiveLoadPromise = null;
  }
}

/** Build the report section shown inside a Watchlist row's detail sheet when archive is enabled. */
function buildRowReportSection(row, allRows) {
  if (!getReportSession().enabled || archiveState.status === "disabled") return null;
  if (archiveState.status === "idle" || archiveState.status === "loading") {
    return el("div", { class: "report-watchlist-sheet" }, el("h3", null, "Berichte"), note("Berichte werden geladen …"));
  }
  if (archiveState.status === "error") {
    return el(
      "div",
      { class: "report-watchlist-sheet" },
      el("h3", null, "Berichte"),
      el("p", { class: "notice" }, archiveState.error),
      el("div", { class: "report-actions" }, el("a", { class: "action", href: reportArchiveHref() }, "Berichte öffnen")),
    );
  }
  const match = matchWatchlistRowToReports(row, allRows, archiveState.reports);
  if (match.state === "ambiguous") {
    const filterHref = reportArchiveHref(row.listing?.symbol ? { symbol: row.listing.symbol } : {});
    return el(
      "div",
      { class: "report-watchlist-sheet" },
      el("h3", null, "Berichte"),
      el("p", { class: "notice" }, match.reason || "Keine eindeutige Zuordnung – kein Bericht automatisch geöffnet."),
      el("div", { class: "report-actions" }, el("a", { class: "action", href: filterHref }, "Im Berichtsarchiv prüfen")),
    );
  }
  if (match.state !== "linked") {
    return el(
      "div",
      { class: "report-watchlist-sheet" },
      el("h3", null, "Berichte"),
      note(
        archiveState.reports.length
          ? "Kein gespeicherter Bericht eindeutig mit diesem Watchlist-Eintrag verknüpft."
          : "Noch keine gespeicherten Berichte im Archiv.",
      ),
      el("div", { class: "report-actions" }, el("a", { class: "action", href: reportArchiveHref() }, "Berichtsarchiv öffnen")),
    );
  }

  const latestHref = reportDetailHref(match.latest.report_id);
  const filteredHref = reportArchiveHref({
    symbol: row.listing.symbol,
    venue: row.listing.venue,
    currency: row.listing.currency,
  });
  return el(
    "div",
    { class: "report-watchlist-sheet" },
    el("h3", null, "Berichte"),
    el(
      "div",
      { class: "report-actions" },
      latestHref && el("a", { class: "action", href: latestHref }, "Neuesten Bericht öffnen"),
      el("a", { class: "action", href: filteredHref }, `Alle im Archiv (${match.count})`),
    ),
    el(
      "ul",
      { class: "facts report-watchlist-history" },
      match.reports.map((entry) => {
        const href = reportDetailHref(entry.report_id);
        const replica = replicaStatusView(entry.statuses?.replica);
        const wl = watchlistStatusView(entry.statuses?.watchlist);
        const text = [
          formatIsoDe(entry.completed_at),
          entry.origin_label || entry.origin,
          entry.latest_dcf_revision ? `DCF Rev. ${entry.latest_dcf_revision}` : null,
          `R2: ${replica.badge}`,
          `Watchlist: ${wl.badge}`,
        ].filter(Boolean).join(" · ");
        return el("li", null, href ? el("a", { href }, text) : text);
      }),
    ),
  );
}

/**
 * Build the view and load its data.
 *
 * @returns {Element} View that fills itself once the server has answered.
 */
export function watchlistView() {
  return periodView({ name: "Watchlist", path: "/api/watchlist", choice, content: watchlistContent });
}

/** Open the detail sheet of one row: every value, all four periods and optional linked report history. */
function openRow(row, data) {
  const { name, ticker, detail_lines: details } = row;
  const { title, title_term: titleTerm } = data;
  const reportSection = buildRowReportSection(row, data.rows);
  openSheet(
    ticker ? `${name} (${ticker})` : name,
    el(
      "div",
      { class: "position" },
      termHeading("h3", title, titleTerm),
      lines(details),
      ...(reportSection ? [reportSection] : []),
    ),
  );
}

/**
 * Build everything below the Zeitraum. Search and filters redraw the map and the list; KPIs always
 * describe the whole Watchlist.
 *
 * @param {object} data Available view model of `/api/watchlist`.
 * @returns {Node[]} Nodes of the view.
 */
function watchlistContent(data) {
  const head = [
    ...(data.message ? [el("p", { class: "notice" }, data.message)] : []),
    el("h2", null, data.title),
  ];
  const archiveBar = el("div", { class: "report-watchlist-bar", hidden: true });
  let activeRow = null;

  /** Render the compact archive status/navigation bar when the report feature is enabled. */
  function drawArchiveBar() {
    if (!getReportSession().enabled || archiveState.status === "disabled") {
      archiveBar.hidden = true;
      archiveBar.replaceChildren();
      return;
    }
    archiveBar.hidden = false;
    if (archiveState.status === "error") {
      archiveBar.replaceChildren(
        el("span", { class: "note", role: "status" }, archiveState.error),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action",
              onclick: () => {
                const pending = ensureReportsLoaded(true);
                drawArchiveBar();
                pending.then(() => {
                  drawArchiveBar();
                  if (archiveBar.isConnected && activeRow && document.getElementById("sheet")?.open) openRow(activeRow, data);
                });
              },
            },
            "Erneut laden",
          ),
          el("a", { class: "action", href: reportArchiveHref() }, "Berichte öffnen"),
        ),
      );
      return;
    }
    const text = archiveState.status === "loading" || archiveState.status === "idle"
      ? "Berichtsarchiv wird geprüft …"
      : archiveState.reports.length
        ? `${archiveState.reports.length} ${archiveState.reports.length === 1 ? "Bericht" : "Berichte"} im Archiv`
        : "Noch keine gespeicherten Berichte im Archiv.";
    archiveBar.replaceChildren(
      el("span", { class: "note", role: "status" }, text),
      el("a", { class: "action", href: reportArchiveHref() }, "Berichtsarchiv öffnen"),
    );
  }

  function syncReports(force = false) {
    if (!getReportSession().enabled) {
      drawArchiveBar();
      return;
    }
    ensureReportsLoaded(force).then(() => {
      drawArchiveBar();
      if (archiveBar.isConnected && activeRow && document.getElementById("sheet")?.open) openRow(activeRow, data);
    });
  }

  activeSessionListener = () => {
    if (!archiveBar.isConnected) {
      activeSessionListener = null;
      return;
    }
    syncReports(false);
  };

  if (data.empty_note) {
    syncReports(false);
    return [...head, archiveBar, note(data.empty_note), dataStatus(data.data_status)];
  }

  const { instrument_type: type, category, sort } = data.filters;
  const map = treemapArea(`Treemap ${data.title}`, "Fläche: gleich gewichtet je Watchlist-Wert", true);
  const mapArea = el("div", { class: "depot map-area" });
  const list = el("div", { class: "depot" });

  function openTrackedRow(row) {
    activeRow = row;
    openRow(row, data);
    if (getReportSession().enabled && archiveState.status === "idle") {
      ensureReportsLoaded(false).then(() => {
        drawArchiveBar();
        if (archiveBar.isConnected && activeRow === row && document.getElementById("sheet")?.open) openRow(row, data);
      });
    }
  }

  /** Show the rows that pass search and filters, in the chosen order, as tiles and as list. */
  function update() {
    const [allTypes, allCategories] = [type.options[0], category.options[0]];
    const selected = data.rows.filter(
      (row) =>
        (choice.instrument_type === allTypes || row.kind === choice.instrument_type) &&
        (choice.category === allCategories || row.category === choice.category) &&
        (!choice.candidates || row.candidate),
    );
    const shown = sortPositions(
      searchPositions(selected, choice.search), choice.sort, choice.order === ORDERS[1],
    );
    const tiles = shown.map((row) => ({
      name: row.name,
      value: 1, // no EUR position value: every row gets the same area
      percent: row.period,
      scale: row.scale,
      tag: row.tag,
      tooltip: row.tooltip,
      onclick: () => openTrackedRow(row),
    }));
    mapArea.replaceChildren(
      ...(tiles.length ? map.show(tiles) : [note("Keine Watchlist-Einträge für die Heatmap sichtbar.")]),
    );
    map.draw();

    const filtered = choice.search.trim() || choice.instrument_type !== allTypes ||
      choice.category !== allCategories || choice.candidates;
    const count = filtered
      ? `${shown.length} von ${data.rows.length} Einträgen sichtbar`
      : `Alle ${data.rows.length} Einträge`;
    list.replaceChildren(
      note(`${count} · ${data.table_caption}`),
      shown.length
        ? positionTable(shown, openTrackedRow, "Watchlist-Übersicht", choice)
        : note("Keine Watchlist-Einträge für die aktuelle Filterauswahl."),
    );
  }

  const onchange = (event) => {
    choice.candidates = event.target.checked;
    update();
  };
  const candidates = el(
    "label",
    { class: "switch" },
    el("input", { type: "checkbox", checked: choice.candidates, onchange }),
    data.candidate_filter.label,
  );
  // The switch stays a plain switch: the name in the note next to it opens the term.
  const { label, term, note: rule } = data.candidate_filter;
  const [before, after] = rule.split(label);

  const nodes = [
    ...head,
    archiveBar,
    el("div", { class: "kpis" }, data.kpis.map(kpiTile)),
    ...data.kpi_captions.map(note),
    el(
      "div",
      { class: "filters list-controls" },
      searchField(choice, "Name, Ticker, Yahoo-Symbol, Kategorie", update),
      filterSelect(type, choice, "instrument_type", update),
      filterSelect(category, choice, "category", update),
      filterSelect(sort, choice, "sort", update),
      filterSelect({ label: "Reihenfolge", options: ORDERS }, choice, "order", update),
      candidates,
    ),
    el("p", { class: "note" }, before, termButton(label, term), after),
    el("h2", null, data.heatmap_title),
    mapArea,
    el("h2", null, "Watchlist-Übersicht"),
    list,
    dataStatus(data.data_status),
  ];
  update();
  drawArchiveBar();
  syncReports(false);
  return nodes;
}
