/**
 * Shared pure formatting and safe DOM helpers for report statuses, citations, metrics and scenarios.
 *
 * Never parses markup, never displays raw JSON and allows source links only for credential-free `https://` URLs.
 */
import { el } from "./dom.js";
import { note } from "./view.js";

const HEX32_RE = /^[0-9a-f]{32}$/;
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_TIME_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/;

const SCENARIO_LABELS = {
  bear: "Pessimistisch (Bear)",
  base: "Basis (Base)",
  bull: "Optimistisch (Bull)",
};

const DCF_ORIGIN_LABELS = {
  web_assessment: "Web-Einschätzung",
  claude_import: "Claude-Import (extern)",
  session_confirmed_inputs: "Bestätigte Sitzungsannahmen",
  unavailable: "Nicht verfügbar",
};

const SOURCE_KIND_LABELS = {
  filing: "Pflichtmitteilung",
  company_release: "Unternehmensmitteilung",
  provider_fact: "Anbieterdatum",
  web: "Webquelle",
  user_input: "Benutzerangabe",
};

const WATCHLIST_OUTCOME_MAP = {
  written: { key: "added", badge: "Hinzugefügt", label: "Watchlist-Zeile hinzugefügt." },
  already_present: { key: "present", badge: "Vorhanden", label: "Bereits in der Watchlist vorhanden." },
  conflict: { key: "review", badge: "Prüfung nötig", label: "Konflikt bei der Watchlist-Zuordnung; Prüfung nötig." },
  refused: { key: "review", badge: "Prüfung nötig", label: "Watchlist-Übertragung pausiert; Prüfung nötig." },
  unknown: { key: "review", badge: "Prüfung nötig", label: "Ergebnis des Schreibversuchs unklar; Prüfung nötig." },
  transient_retry: { key: "pending", badge: "Ausstehend", label: "Vorübergehender Fehler; Neuversuch ausstehend." },
  cancelled: { key: "cancelled", badge: "Verworfen", label: "Offene Watchlist-Aktion verworfen." },
};

const REPLICA_STATUS_MAP = {
  pending: { key: "pending", badge: "Ausstehend", label: "R2-Abgleich ausstehend" },
  claimed: { key: "pending", badge: "Läuft", label: "R2-Abgleich läuft" },
  retryable: { key: "pending", badge: "Ausstehend", label: "R2-Abgleich wartet auf Neuversuch" },
  acked: { key: "present", badge: "Gespiegelt", label: "R2-Abgleich bestätigt" },
  failed: { key: "review", badge: "Fehlgeschlagen", label: "R2-Abgleich fehlgeschlagen" },
  superseded: { key: "cancelled", badge: "Ersetzt", label: "Durch neuere Version ersetzt" },
  none: { key: "none", badge: "Nicht vorgemerkt", label: "Kein R2-Eintrag vorgemerkt" },
};

/** Tell whether `value` is a canonical 32-character lowercase hex report ID. */
export const isReportId = (value) => typeof value === "string" && HEX32_RE.test(value);

/** Build the in-app detail link for a validated report ID, or `null` otherwise. */
export const reportDetailHref = (reportId) => (isReportId(reportId) ? `#/berichte/${reportId}` : null);

/** Tell whether `url` is a credential-free absolute `https://` URL safe for clickable citations. */
export function isHttpsUrl(url) {
  if (typeof url !== "string" || !url.trim()) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" && !parsed.username && !parsed.password;
  } catch {
    return false;
  }
}

/** Format an ISO date or UTC timestamp in German without browser-timezone shifts. */
export function formatIsoDe(value) {
  if (typeof value !== "string" || !value.trim()) return "n. v.";
  const dateOnly = ISO_DATE_RE.exec(value);
  if (dateOnly) return `${dateOnly[3]}.${dateOnly[2]}.${dateOnly[1]}`;
  const withTime = ISO_TIME_RE.exec(value);
  if (withTime) {
    const suffix = value.endsWith("Z") || value.endsWith("+00:00") ? " UTC" : "";
    return `${withTime[3]}.${withTime[2]}.${withTime[1]}, ${withTime[4]}:${withTime[5]}${suffix}`;
  }
  return value;
}

/** Map a DCF origin identifier to a concise German label. */
export function formatDcfOrigin(origin) {
  if (typeof origin !== "string" || !origin.trim()) return "n. v.";
  return Object.hasOwn(DCF_ORIGIN_LABELS, origin) ? DCF_ORIGIN_LABELS[origin] : origin;
}

/** Describe the local SQLite save status independently from R2 and Watchlist. */
export function localStatusView(local) {
  if (!local || local.status !== "saved") {
    return { title: "Lokaler Speicher", key: "pending", badge: "Ausstehend", label: "Noch nicht bestätigt", reason: null };
  }
  const when = local.archived_at ? ` (${formatIsoDe(local.archived_at)})` : "";
  return {
    title: "Lokaler Speicher",
    key: "saved",
    badge: "Gespeichert",
    label: `${local.label || "Lokal gespeichert"}${when}`,
    reason: null,
  };
}

/** Describe the independent R2 replication status. */
export function replicaStatusView(replica) {
  const status = replica?.status ?? "none";
  const mapped = Object.hasOwn(REPLICA_STATUS_MAP, status) ? REPLICA_STATUS_MAP[status] : REPLICA_STATUS_MAP.none;
  return {
    title: "R2-Abgleich",
    key: mapped.key,
    badge: mapped.badge,
    label: replica?.label || mapped.label,
    reason: replica?.reason || null,
  };
}

/** Describe the Watchlist membership/intent status with distinct pending, present, added and review labels. */
export function watchlistStatusView(watchlist) {
  if (!watchlist) {
    return { title: "Watchlist", key: "none", badge: "Unbekannt", label: "Kein Status verfügbar", reason: null };
  }
  // Check active/cancelled statuses before last_outcome because a retry leaves the prior outcome stored.
  if (watchlist.status === "pending" || watchlist.status === "claimed" || watchlist.status === "retryable") {
    return {
      title: "Watchlist",
      key: "pending",
      badge: "Ausstehend",
      label: watchlist.label || "Watchlist-Übertragung ausstehend",
      reason: watchlist.reason || null,
    };
  }
  if (watchlist.status === "cancelled") {
    return {
      title: "Watchlist",
      key: "cancelled",
      badge: "Verworfen",
      label: watchlist.label || "Watchlist-Aktion verworfen",
      reason: watchlist.reason || null,
    };
  }
  const outcome = watchlist.last_outcome;
  if (outcome && Object.hasOwn(WATCHLIST_OUTCOME_MAP, outcome)) {
    const mapped = WATCHLIST_OUTCOME_MAP[outcome];
    return {
      title: "Watchlist",
      key: mapped.key,
      badge: mapped.badge,
      label: watchlist.label || mapped.label,
      reason: watchlist.reason || null,
    };
  }
  if (watchlist.status === "done") {
    if (watchlist.membership_state === "present") {
      return {
        title: "Watchlist",
        key: "present",
        badge: "Vorhanden",
        label: watchlist.label || "In der Watchlist vorhanden.",
        reason: watchlist.reason || null,
      };
    }
    if (watchlist.membership_state === "absent") {
      return {
        title: "Watchlist",
        key: "review",
        badge: "Prüfung nötig",
        label: watchlist.label || "Bitte Watchlist-Status prüfen.",
        reason: watchlist.reason || null,
      };
    }
    return {
      title: "Watchlist",
      key: "none",
      badge: "Abgeschlossen",
      label: watchlist.label || "Watchlist-Übertragung abgeschlossen (Details im Bericht).",
      reason: watchlist.reason || null,
    };
  }
  if (watchlist.status === "failed") {
    return {
      title: "Watchlist",
      key: "review",
      badge: "Prüfung nötig",
      label: watchlist.label || "Watchlist-Übertragung pausiert",
      reason: watchlist.reason || null,
    };
  }
  if (watchlist.membership_state === "present") {
    return {
      title: "Watchlist",
      key: "present",
      badge: "Vorhanden",
      label: "Bereits in der Watchlist vorhanden",
      reason: watchlist.reason || null,
    };
  }
  return {
    title: "Watchlist",
    key: "none",
    badge: "Kein Auftrag",
    label: watchlist.label || "Kein Watchlist-Auftrag",
    reason: watchlist.reason || null,
  };
}

/** Render independent local save, R2 replication and Watchlist status rows. */
export function statusList(entries) {
  return el(
    "ul",
    { class: "report-statuses", "aria-label": "Speicher- und Abgleichstatus" },
    entries.map((entry) => el(
      "li",
      { class: "report-status-row" },
      el("span", { class: "report-status-name" }, entry.title),
      el("span", { class: "badge", "data-state": entry.key }, entry.badge),
      el("span", { class: "report-status-label" }, entry.label),
      entry.reason && el("span", { class: "note report-status-reason" }, entry.reason),
    )),
  );
}

/** Render cited statements with safe source ID references. */
export function statementList(items) {
  if (!Array.isArray(items) || !items.length) return note("Keine Angaben.");
  return el(
    "ul",
    { class: "facts report-statements" },
    items.map((item) => el(
      "li",
      null,
      el("span", null, item.text),
      Array.isArray(item.source_ids) && item.source_ids.length > 0 && el(
        "span",
        { class: "note report-source-refs" },
        ` [Quellen: ${item.source_ids.join(", ")}]`,
      ),
    )),
  );
}

/** Render the source list; only credential-free `https://` URLs become clickable links. */
export function sourcesList(sources) {
  if (!Array.isArray(sources) || !sources.length) return note("Keine Quellen hinterlegt.");
  return el(
    "ul",
    { class: "facts report-sources" },
    sources.map((source) => {
      const kind = Object.hasOwn(SOURCE_KIND_LABELS, source.kind) ? SOURCE_KIND_LABELS[source.kind] : source.kind;
      const meta = [source.id, kind, source.published_at ? formatIsoDe(source.published_at) : null, source.reference]
        .filter(Boolean)
        .join(" · ");
      const label = source.label || source.url || source.id;
      return el(
        "li",
        null,
        isHttpsUrl(source.url)
          ? el("a", { href: source.url, target: "_blank", rel: "noopener noreferrer" }, label)
          : el("span", null, label),
        meta && el("span", { class: "note" }, ` (${meta})`),
      );
    }),
  );
}

/** Render the metrics table with values, units, period, provenance and missing reasons. */
export function metricsTable(metrics) {
  const entries = Object.entries(metrics ?? {});
  if (!entries.length) return note("Keine Kennzahlen enthalten.");
  return el(
    "div",
    { class: "table-scroll theme-table", role: "region", "aria-label": "Kennzahlen", tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, ["Kennzahl", "Wert", "Zeitraum", "Stand", "Herkunft / Grund"].map((col) => (
        el("th", { scope: "col" }, col)
      )))),
      el("tbody", null, entries.map(([name, metric]) => {
        const valueText = metric.value !== null && metric.value !== undefined
          ? `${metric.value}${metric.unit ? ` ${metric.unit}` : ""}`
          : "n. v.";
        const periodText = metric.period?.label || (metric.period?.end ? formatIsoDe(metric.period.end) : "n. v.");
        const detail = metric.reason || metric.provenance || "n. v.";
        return el(
          "tr",
          null,
          el("th", { scope: "row" }, name),
          el("td", null, valueText),
          el("td", null, periodText),
          el("td", null, formatIsoDe(metric.as_of)),
          el("td", null, detail),
        );
      })),
    ),
  );
}

/** Render DCF origin and either all three scenario results or the explicit unavailable reason. */
export function scenariosSection(scenarios, dcfOrigin) {
  const originText = formatDcfOrigin(dcfOrigin ?? scenarios?.origin);
  if (!scenarios || scenarios.status !== "available") {
    return el(
      "div",
      { class: "position" },
      el("p", null, el("strong", null, "DCF-Ursprung: "), originText),
      el("p", { class: "notice" }, scenarios?.reason || "Keine DCF-Szenarien verfügbar."),
    );
  }
  const rows = Object.entries(scenarios.results ?? {}).map(([key, item]) => el(
    "tr",
    null,
    el("th", { scope: "row" }, Object.hasOwn(SCENARIO_LABELS, key) ? SCENARIO_LABELS[key] : key),
    el("td", null, `${item.value_per_share} ${item.unit}`),
    el("td", null, Array.isArray(item.source_ids) && item.source_ids.length ? item.source_ids.join(", ") : "n. v."),
  ));
  return el(
    "div",
    { class: "position" },
    el("p", null, el("strong", null, "DCF-Ursprung: "), originText),
    scenarios.as_of && note(`Stand der Szenarien: ${formatIsoDe(scenarios.as_of)}`),
    el(
      "div",
      { class: "table-scroll theme-table", role: "region", "aria-label": "DCF-Szenarien", tabindex: "0" },
      el(
        "table",
        null,
        el("thead", null, el("tr", null, ["Szenario", "Wert je Aktie", "Quellen"].map((col) => (
          el("th", { scope: "col" }, col)
        )))),
        el("tbody", null, rows),
      ),
    ),
    scenarios.note && note(scenarios.note),
  );
}
