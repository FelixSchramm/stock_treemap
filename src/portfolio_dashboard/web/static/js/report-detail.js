/**
 * Minimal read-only report detail view (`#/berichte/<report_id>`, #549).
 *
 * Keeps history and PDF downloads reachable for all private readers without owner login, and offers no
 * write controls (deletion, retry and resolution live in the archive view of #550).
 */
import { api } from "./api.js";
import { el } from "./dom.js";
import {
  formatIsoDe,
  isReportId,
  localStatusView,
  metricsTable,
  replicaStatusView,
  scenariosSection,
  sourcesList,
  statementList,
  statusList,
  watchlistStatusView,
} from "./report-status.js";
import { note } from "./view.js";

/** Render optional attached DCF revisions with individual PDF links. */
function revisionsSection(reportId, revisions) {
  if (!Array.isArray(revisions) || !revisions.length) return null;
  return el(
    "div",
    { class: "position" },
    el("h3", null, "Angehängte DCF-Revisionen"),
    el(
      "ul",
      { class: "facts" },
      revisions.map((rev) => el(
        "li",
        null,
        `Revision ${rev.revision_number} (${formatIsoDe(rev.calculated_at)}) · `,
        el("a", { href: `/api/reports/${reportId}/pdf?revision=${rev.revision_number}` }, "PDF laden"),
      )),
    ),
  );
}

/**
 * Build the read-only detail view for one archived report.
 *
 * @param {?string} reportId Candidate 32-hex report identifier from the hash route.
 * @param {?{href: string, name: string}} origin Previous route for the back link.
 * @returns {Element} View that loads itself from `GET /api/reports/<report_id>`.
 */
export function reportDetailView(reportId, origin = null) {
  const back = el(
    "p",
    { class: "back" },
    el("a", { href: origin?.href ?? "#/start" }, origin ? `Zurück zu ${origin.name}` : "Zurück zu Start"),
  );
  const body = el("div", { class: "depot" }, note("Bericht wird geladen …"));
  const container = el("section", { class: "depot report-detail" }, back, body);

  if (!isReportId(reportId)) {
    body.replaceChildren(el("p", { class: "notice" }, "Ungültige Berichtskennung."));
    return container;
  }

  api(`/api/reports/${reportId}`)
    .then((detail) => {
      if (!container.isConnected) return;
      const listing = detail.listing ?? {};
      const identityLabel = detail.identity?.status === "verified" ? "Geprüft" : "Vorläufig (ungeprüft)";
      const statuses = detail.statuses ?? {};
      const listingMeta = [listing.symbol, listing.venue, listing.currency, listing.isin].filter(Boolean).join(" · ");
      const revNode = revisionsSection(reportId, detail.dcf_revisions);
      body.replaceChildren(
        el("h2", null, listing.name || listing.symbol || "Gespeicherter Bericht"),
        note([detail.origin_label, listingMeta].filter(Boolean).join(" · ")),
        el(
          "div",
          { class: "report-actions" },
          el("a", { class: "action", href: `/api/reports/${reportId}/pdf` }, "Als PDF herunterladen"),
        ),
        statusList([
          localStatusView(statuses.local),
          replicaStatusView(statuses.replica),
          watchlistStatusView(statuses.watchlist),
        ]),
        el(
          "dl",
          { class: "report-meta" },
          el("dt", null, "Identitätsstatus"),
          el("dd", null, identityLabel),
          el("dt", null, "Abgeschlossen am"),
          el("dd", null, formatIsoDe(detail.timestamps?.completed_at)),
          el("dt", null, "Datenstand"),
          el("dd", null, formatIsoDe(detail.timestamps?.as_of)),
          el("dt", null, "Archiviert am"),
          el("dd", null, formatIsoDe(detail.timestamps?.archived_at)),
        ),
        el("h3", null, "Zusammenfassung"),
        statementList(detail.summary),
        el("h3", null, "Chancen"),
        statementList(detail.opportunities),
        el("h3", null, "Risiken"),
        statementList(detail.risks),
        el("h3", null, "Kennzahlen"),
        metricsTable(detail.metrics),
        el("h3", null, "DCF-Ergebnisse"),
        scenariosSection(detail.scenarios, detail.dcf_origin),
        ...(revNode ? [revNode] : []),
        el("h3", null, "Quellen"),
        sourcesList(detail.sources),
      );
    })
    .catch((error) => {
      if (!container.isConnected) return;
      body.replaceChildren(
        el("p", { class: "notice" }, error.message || "Bericht konnte nicht geladen werden."),
      );
    });

  return container;
}
