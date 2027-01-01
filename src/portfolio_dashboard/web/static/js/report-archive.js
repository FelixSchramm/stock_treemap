/**
 * Protected report archive view (`#/berichte`, #550).
 *
 * Lists dated reports across old imports, removed Watchlist shares and unresolved entries.
 * Readable by all private app devices without owner login; owner-only removal decisions appear
 * exclusively for authenticated owners.
 */
import { fetchReportHistory } from "./api.js";
import { el } from "./dom.js";
import { createRemovalDecisionsSection } from "./report-removal.js";
import { getReportSession, onReportSessionChange } from "./report-session.js";
import {
  formatIsoDe,
  localStatusView,
  replicaStatusView,
  reportArchiveHref,
  reportDetailHref,
  reportEntryLabel,
  watchlistStatusView,
} from "./report-status.js";
import { note } from "./view.js";

const PAGE_LIMIT = 50;
const FILTER_OPTIONS = [
  { value: "all", label: "Alle Berichte" },
  { value: "removed", label: "Ohne Watchlist-Verknüpfung" },
  { value: "unresolved", label: "Ungeklärt / Prüfung nötig" },
  { value: "claude_import", label: "Claude-Import" },
  { value: "web_assessment", label: "Web-Einschätzung" },
];

/** Read optional archive query filters from the route query string. */
function parseArchiveQuery(query) {
  const params = new URLSearchParams(query || "");
  const clean = (key) => {
    const val = params.get(key);
    return val && val.trim() ? val.trim() : null;
  };
  const filter = clean("filter");
  return {
    symbol: clean("symbol"),
    venue: clean("venue"),
    currency: clean("currency"),
    filter: FILTER_OPTIONS.some((opt) => opt.value === filter) ? filter : "all",
  };
}

/** Decide whether one report entry matches the active client filter and search query. */
function matchesFilter(entry, filter, search) {
  if (filter === "removed" && entry.watchlist_linked) return false;
  if (filter === "claude_import" && entry.origin !== "claude_import") return false;
  if (filter === "web_assessment" && entry.origin !== "web_assessment") return false;
  if (filter === "unresolved") {
    const wlKey = watchlistStatusView(entry.statuses?.watchlist).key;
    const repKey = replicaStatusView(entry.statuses?.replica).key;
    const provisional = entry.identity?.status !== "verified";
    if (!provisional && wlKey !== "review" && wlKey !== "pending" && repKey !== "review") return false;
  }
  const needle = search.trim().toLowerCase();
  if (!needle) return true;
  const id = entry.identity ?? {};
  return [
    reportEntryLabel(entry),
    id.symbol,
    id.venue,
    id.currency,
    entry.origin_label,
    entry.origin,
    entry.statuses?.watchlist?.label,
    entry.statuses?.replica?.label,
  ]
    .filter(Boolean)
    .some((text) => String(text).toLowerCase().includes(needle));
}

/** Render one compact status badge pair. */
function compactBadge(status) {
  return el("span", { class: "badge", "data-state": status.key }, `${status.name}: ${status.badge}`);
}

/** Render one dated report row in the archive list. */
function renderEntryRow(entry) {
  const href = reportDetailHref(entry.report_id);
  const label = reportEntryLabel(entry);
  const id = entry.identity ?? {};
  const listing = [id.symbol, id.venue, id.currency].filter(Boolean).join(" · ");
  const metaParts = [
    listing !== label && listing,
    entry.identity?.status === "verified" ? "Geprüft" : "Vorläufig",
    entry.watchlist_linked ? "In Watchlist" : "Nicht auf Watchlist",
    entry.latest_dcf_revision ? `DCF Rev. ${entry.latest_dcf_revision}` : null,
  ].filter(Boolean);
  const local = localStatusView({ ...entry.statuses?.local, archived_at: entry.archived_at });
  const replica = replicaStatusView(entry.statuses?.replica);
  const watchlist = watchlistStatusView(entry.statuses?.watchlist);

  return el(
    "article",
    { class: "report-archive-item" },
    el(
      "div",
      { class: "report-archive-head" },
      el("h3", null, href ? el("a", { href }, label) : label),
      el("span", { class: "badge", "data-state": "none" }, entry.origin_label || entry.origin || "Bericht"),
    ),
    el("p", { class: "note report-archive-meta" }, metaParts.join(" · ")),
    el(
      "p",
      { class: "note report-archive-dates" },
      `Abgeschlossen: ${formatIsoDe(entry.completed_at)} · Stand: ${formatIsoDe(entry.as_of)} · `
      + `Archiviert: ${formatIsoDe(entry.archived_at)}`,
    ),
    el(
      "div",
      { class: "badges report-archive-badges", "aria-label": "Status" },
      compactBadge(local),
      compactBadge(replica),
      compactBadge(watchlist),
    ),
    href && el(
      "div",
      { class: "report-actions" },
      el("a", { class: "action", href }, "Bericht öffnen"),
    ),
  );
}

/**
 * Build the `#/berichte` archive view.
 *
 * @param {string} [query] Optional hash query string (`symbol`, `venue`, `currency`, `filter`).
 * @param {?{href: string, name: string}} [origin] Previous route for the back link.
 * @returns {Element} View element that loads itself from `GET /api/reports`.
 */
export function reportsArchiveView(query = "", origin = null) {
  const routeFilters = parseArchiveQuery(query);
  let activeFilter = routeFilters.filter;
  let searchText = "";
  let entries = [];
  let nextCursor = null;
  let loading = false;
  let loadingMore = false;
  let loadError = null;
  let requestSeq = 0;

  const listArea = el("div", { class: "depot report-archive-list" });
  const toolbarStatus = el("p", { class: "note", role: "status" });
  const ownerLinks = el("div", { class: "report-actions" });
  const refreshButton = el("button", { type: "button", class: "action" }, "Archiv aktualisieren");

  const removal = createRemovalDecisionsSection({
    onChanged: () => load({ reset: true }),
  });

  const back = el(
    "p",
    { class: "back" },
    el("a", { href: origin?.href ?? "#/watchlist" }, origin ? `Zurück zu ${origin.name}` : "Zurück zur Watchlist"),
  );

  const filterSelect = el(
    "label",
    null,
    "Ansicht",
    el(
      "select",
      {
        onchange: (event) => {
          activeFilter = event.target.value;
          drawList();
        },
      },
      FILTER_OPTIONS.map((opt) => el(
        "option",
        { value: opt.value, selected: opt.value === activeFilter },
        opt.label,
      )),
    ),
  );

  const searchInput = el(
    "label",
    { class: "search" },
    "Suche",
    el("input", {
      type: "search",
      value: searchText,
      placeholder: "Symbol, Börse, Herkunft, Status",
      oninput: (event) => {
        searchText = event.target.value;
        drawList();
      },
    }),
  );

  const listingScope = [routeFilters.symbol, routeFilters.venue, routeFilters.currency].filter(Boolean);
  const scopeNotice = listingScope.length
    ? el(
      "div",
      { class: "report-scope-bar" },
      el("span", { class: "note" }, `Gefiltert auf Listing: ${listingScope.join(" · ")}`),
      el("a", { class: "action", href: reportArchiveHref() }, "Alle Berichte anzeigen"),
    )
    : null;

  const container = el(
    "section",
    { class: "depot report-archive" },
    back,
    el(
      "p",
      { class: "note" },
      "Unabhängiges Berichtsarchiv: auch entfernte Watchlist-Werte, ältere Claude-Importe und ungeklärte Einträge "
      + "bleiben hier auffindbar. Die normale Aktualisierung lädt nur Marktdaten – den Archiv- und Synchronstatus "
      + "prüfen Sie separat über „Archiv aktualisieren“.",
    ),
    ownerLinks,
    removal.element,
    scopeNotice,
    el(
      "div",
      { class: "filters report-archive-controls" },
      searchInput,
      filterSelect,
      refreshButton,
    ),
    toolbarStatus,
    listArea,
  );

  /** Update owner-only shortcut links without affecting read-only readers. */
  function drawOwnerLinks() {
    const session = getReportSession();
    if (session.enabled && session.owner) {
      ownerLinks.replaceChildren(
        el("a", { class: "action", href: "#/import" }, "Claude-Import öffnen"),
      );
    } else {
      ownerLinks.replaceChildren();
    }
  }

  /** Redraw the filtered report list, empty/error states and pagination control. */
  function drawList() {
    refreshButton.disabled = loading;
    refreshButton.textContent = loading ? "Laden …" : "Archiv aktualisieren";
    if (loading && !entries.length) {
      toolbarStatus.textContent = "";
      listArea.replaceChildren(note("Berichtsarchiv wird geladen …"));
      return;
    }
    if (loadError) {
      toolbarStatus.textContent = "";
      listArea.replaceChildren(
        el("p", { class: "notice", role: "alert" }, loadError),
        el(
          "div",
          { class: "report-actions" },
          el("button", { type: "button", class: "action", onclick: () => load({ reset: true }) }, "Erneut laden"),
        ),
      );
      return;
    }
    if (!entries.length) {
      toolbarStatus.textContent = "0 Berichte geladen.";
      listArea.replaceChildren(
        note(
          listingScope.length
            ? "Für dieses Listing wurden keine gespeicherten Berichte gefunden."
            : "Im Berichtsarchiv sind noch keine gespeicherten Berichte vorhanden.",
        ),
      );
      return;
    }
    const visible = entries.filter((entry) => matchesFilter(entry, activeFilter, searchText));
    toolbarStatus.textContent = visible.length === entries.length
      ? `${entries.length} ${entries.length === 1 ? "Bericht" : "Berichte"} angezeigt`
      : `${visible.length} von ${entries.length} Berichten sichtbar`;
    const children = visible.length
      ? visible.map(renderEntryRow)
      : [note("Keine Berichte für die aktuelle Filterauswahl.")];
    if (nextCursor) {
      children.push(el(
        "div",
        { class: "report-actions" },
        el(
          "button",
          {
            type: "button",
            class: "action",
            disabled: loadingMore,
            onclick: () => load({ reset: false }),
          },
          loadingMore ? "Weitere werden geladen …" : "Weitere Berichte laden",
        ),
      ));
    }
    listArea.replaceChildren(...children);
  }

  /** Fetch the first or next page of active reports from `GET /api/reports`. */
  async function load({ reset }) {
    requestSeq += 1;
    const seq = requestSeq;
    if (reset) {
      loading = true;
      loadError = null;
    } else {
      loadingMore = true;
    }
    drawList();
    try {
      const answer = await fetchReportHistory({
        limit: PAGE_LIMIT,
        cursor: reset ? null : nextCursor,
        symbol: routeFilters.symbol,
        venue: routeFilters.venue,
        currency: routeFilters.currency,
      });
      if (seq !== requestSeq) return;
      const incoming = Array.isArray(answer.items) ? answer.items : [];
      entries = reset ? incoming : [...entries, ...incoming];
      nextCursor = typeof answer.next_cursor === "string" && answer.next_cursor ? answer.next_cursor : null;
    } catch (error) {
      if (seq !== requestSeq) return;
      if (error.status === 404) {
        loadError = "Das Berichtsarchiv ist in diesem Betriebsmodus nicht aktiviert.";
      } else {
        loadError = error.message || "Das Berichtsarchiv konnte nicht geladen werden.";
      }
      if (reset) {
        entries = [];
        nextCursor = null;
      }
    } finally {
      if (seq === requestSeq) {
        loading = false;
        loadingMore = false;
        drawList();
      }
    }
  }

  refreshButton.addEventListener("click", () => {
    load({ reset: true });
    if (getReportSession().enabled && getReportSession().owner) removal.refresh();
  });

  const unsubSession = onReportSessionChange(() => {
    if (!container.isConnected) {
      unsubSession();
      return;
    }
    drawOwnerLinks();
  });
  drawOwnerLinks();
  load({ reset: true });
  return container;
}
