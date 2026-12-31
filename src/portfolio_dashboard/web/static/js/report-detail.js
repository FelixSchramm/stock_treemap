/**
 * Report detail view (`#/berichte/<report_id>`, #549 / #550).
 *
 * Readable by all private app devices with scenario revision picker, matching PDF download and safe
 * citation links (zero buttons for read-only readers). Owner-only controls allow status refresh,
 * Watchlist retry without AI, conflict resolution and separate confirmed single-report deletion.
 */
import { api, clearPrivateCache, post } from "./api.js";
import { el } from "./dom.js";
import {
  LOGIN_PATH,
  getReportSession,
  loadReportSession,
  onPrivateClear,
  onReportSessionChange,
  reportWriteHeaders,
} from "./report-session.js";
import {
  buildPdfHref,
  formatIsoDe,
  isReportId,
  localStatusView,
  metricsTable,
  replicaStatusView,
  reportArchiveHref,
  reportDetailHref,
  scenariosSection,
  sourcesList,
  statementList,
  statusList,
  watchlistStatusView,
} from "./report-status.js";
import { note } from "./view.js";
import { invalidateWatchlistReports } from "./watchlist.js";

const BASE_OPTION = "base";

let clearEpoch = 0;

onPrivateClear(() => {
  clearEpoch += 1;
});

/** Parse an optional `?revision=<N>` selector from the route query string. */
function parseRequestedRevision(query) {
  const params = new URLSearchParams(query || "");
  if (!params.has("revision")) return { present: false, number: null, invalid: false };
  const raw = params.get("revision") ?? "";
  if (!/^[1-9]\d*$/.test(raw)) return { present: true, number: null, invalid: true };
  return { present: true, number: Number(raw), invalid: false };
}

/** Find a DCF revision object by its 1-based revision number. */
function findRevision(revisions, number) {
  if (!Array.isArray(revisions) || !Number.isInteger(number)) return null;
  return revisions.find((rev) => rev.revision_number === number) ?? null;
}

/** Render optional attached DCF revisions with individual PDF links. */
function revisionsSection(reportId, revisions, selectedNumber) {
  if (!Array.isArray(revisions) || !revisions.length) return null;
  return el(
    "div",
    { class: "position" },
    el("h3", null, "Angehängte DCF-Revisionen"),
    el(
      "ul",
      { class: "facts" },
      revisions.map((rev) => {
        const active = rev.revision_number === selectedNumber;
        return el(
          "li",
          null,
          active
            ? el("strong", null, `Revision ${rev.revision_number} (${formatIsoDe(rev.calculated_at)}, ausgewählt)`)
            : `Revision ${rev.revision_number} (${formatIsoDe(rev.calculated_at)})`,
          " · ",
          el("a", { href: buildPdfHref(reportId, rev.revision_number) }, "PDF laden"),
        );
      }),
    ),
  );
}

/** Notify session state after an expired owner cookie (HTTP 401). */
async function refreshExpiredSession() {
  await loadReportSession({ force: true });
}

/**
 * Build the report detail view for one archived report.
 *
 * @param {?string} reportId Candidate 32-hex report identifier from the hash route.
 * @param {?{href: string, name: string}} [origin] Previous route for the back link.
 * @param {string} [query] Optional hash query string (for example `revision=2`).
 * @returns {Element} View that loads itself from `GET /api/reports/<report_id>`.
 */
export function reportDetailView(reportId, origin = null, query = "") {
  const backHref = origin?.href ?? reportArchiveHref();
  const backLabel = origin ? `Zurück zu ${origin.name}` : "Zurück zu Berichte";
  const back = el("p", { class: "back" }, el("a", { href: backHref }, backLabel));
  const body = el("div", { class: "depot" }, note("Bericht wird geladen …"));
  const container = el("section", { class: "depot report-detail" }, back, body);

  if (!isReportId(reportId)) {
    body.replaceChildren(el("p", { class: "notice" }, "Ungültige Berichtskennung."));
    return container;
  }

  let detail = null;
  let deletedResult = null;
  let selectedKey = BASE_OPTION;
  let revisionWarning = null;
  let sessionExpired = false;
  let busy = false;
  let ownerFeedback = null; // { isError, text, replicaOp }
  let confirmingDelete = false;
  let deleteChecked = false;
  let confirmingDismiss = false;
  let dismissChecked = false;
  let selectedInstrumentId = "";
  let associateChecked = false;
  let unsubSession = null;
  let unsubClear = null;

  /** Reset every ephemeral owner confirmation draft (called on sign-out or deletion). */
  function clearOwnerDrafts() {
    confirmingDelete = false;
    deleteChecked = false;
    confirmingDismiss = false;
    dismissChecked = false;
    selectedInstrumentId = "";
    associateChecked = false;
    ownerFeedback = null;
    busy = false;
  }

  /** Restore keyboard focus to the active control after redrawing `body`. */
  function restoreFocus(focusKey) {
    if (!focusKey || typeof body.querySelector !== "function") return;
    const target = body.querySelector(`[data-focus-key="${focusKey}"]`);
    if (target && !target.disabled && typeof target.focus === "function") target.focus();
  }

  /** Replace the displayed hash without leaving stale report IDs or broken revision params. */
  function replaceHash(nextHash) {
    if (typeof history?.replaceState === "function") {
      history.replaceState(null, "", nextHash);
    }
  }

  /** Resolve the currently selected scenario payload and its PDF download metadata. */
  function activeScenario() {
    const revisions = Array.isArray(detail?.dcf_revisions) ? detail.dcf_revisions : [];
    if (selectedKey !== BASE_OPTION) {
      const rev = findRevision(revisions, Number(selectedKey));
      if (rev) {
        return {
          revision: rev,
          scenarios: rev.scenarios,
          origin: rev.scenarios?.origin ?? detail.dcf_origin,
          dateLabel: `Ausgewählte Revision ${rev.revision_number} vom ${formatIsoDe(rev.calculated_at)}`,
          pdfHref: buildPdfHref(reportId, rev.revision_number),
          pdfLabel: `PDF für Revision ${rev.revision_number} herunterladen`,
        };
      }
    }
    return {
      revision: null,
      scenarios: detail.scenarios,
      origin: detail.dcf_origin,
      dateLabel: `Basis-Einschätzung (Stand ${formatIsoDe(detail.timestamps?.as_of)})`,
      pdfHref: buildPdfHref(reportId, null),
      pdfLabel: "Als PDF herunterladen",
    };
  }

  /** Execute one owner-authenticated action with double-submit and sign-out race guards. */
  async function runOwnerAction(path, payload, onSuccess) {
    if (busy || !detail) return;
    const session = getReportSession();
    if (!session.canWrite) {
      ownerFeedback = {
        isError: true,
        text: session.owner ? "Schreibzugriff ist derzeit pausiert." : "Sitzung abgelaufen. Bitte erneut anmelden.",
        replicaOp: null,
      };
      draw();
      return;
    }
    const myEpoch = clearEpoch;
    busy = true;
    ownerFeedback = null;
    draw();
    try {
      const answer = await post(path, payload, reportWriteHeaders());
      if (myEpoch !== clearEpoch || !container.isConnected) return;
      await onSuccess(answer);
    } catch (error) {
      if (myEpoch !== clearEpoch || !container.isConnected) return;
      if (error.status === 401) {
        clearOwnerDrafts();
        sessionExpired = true;
        await refreshExpiredSession();
        if (container.isConnected) draw();
        return;
      }
      ownerFeedback = {
        isError: true,
        text: error.message || "Aktion konnte nicht ausgeführt werden.",
        replicaOp: null,
      };
    } finally {
      if (myEpoch === clearEpoch) {
        busy = false;
        if (container.isConnected) draw();
      }
    }
  }

  /** Reload the latest server state without restarting AI. */
  async function reloadDetail(successMessage = null) {
    const myEpoch = clearEpoch;
    try {
      const fresh = await api(`/api/reports/${reportId}`);
      if (myEpoch !== clearEpoch || !container.isConnected) return;
      detail = fresh;
      if (selectedKey !== BASE_OPTION && !findRevision(detail.dcf_revisions, Number(selectedKey))) {
        selectedKey = BASE_OPTION;
        revisionWarning = "Die zuvor gewählte Revision ist nicht mehr vorhanden; Basis-Einschätzung wird angezeigt.";
      }
      if (successMessage) ownerFeedback = { isError: false, text: successMessage, replicaOp: null };
      draw();
    } catch (error) {
      if (myEpoch !== clearEpoch || !container.isConnected) return;
      if (error.status === 404) {
        detail = null;
        clearOwnerDrafts();
        clearPrivateCache();
        invalidateWatchlistReports();
        replaceHash(reportArchiveHref());
        body.replaceChildren(
          el("p", { class: "notice" }, "Dieser Bericht ist nicht mehr vorhanden."),
          el("p", null, el("a", { class: "action", href: reportArchiveHref() }, "Zum Berichtsarchiv")),
        );
        return;
      }
      ownerFeedback = {
        isError: true,
        text: error.message || "Status konnte nicht aktualisiert werden.",
        replicaOp: null,
      };
      draw();
    }
  }

  /** Build the owner-only control panel; returns null for private readers. */
  function buildOwnerControls() {
    const session = getReportSession();
    if (!session.enabled || !session.owner || !detail) return null;
    const watchlist = detail.statuses?.watchlist ?? {};
    const options = Array.isArray(watchlist.resolution_options) ? watchlist.resolution_options : [];
    const associateOpt = options.find((opt) => opt.action === "associate_instrument");
    const candidates = Array.isArray(associateOpt?.candidates) ? associateOpt.candidates : [];
    if (selectedInstrumentId && !candidates.some((c) => c.instrument_id === selectedInstrumentId)) {
      selectedInstrumentId = "";
      associateChecked = false;
    }

    const canWrite = session.canWrite && !busy;
    const feedbackNode = ownerFeedback
      ? el(
        "div",
        {
          class: ownerFeedback.isError ? "notice report-feedback" : "report-feedback",
          role: ownerFeedback.isError ? "alert" : "status",
        },
        el("p", null, ownerFeedback.text),
        ownerFeedback.isError && !session.owner && el("a", { class: "action", href: LOGIN_PATH }, "Erneut anmelden"),
      )
      : null;

    const statusActions = el(
      "div",
      { class: "report-actions" },
      el(
        "button",
        {
          type: "button",
          class: "action",
          disabled: busy,
          onclick: () => reloadDetail("Status aktualisiert (ohne KI-Aufruf)."),
        },
        "Status aktualisieren",
      ),
      watchlist.can_retry && el(
        "button",
        {
          type: "button",
          class: "action",
          disabled: !canWrite,
          onclick: () => runOwnerAction(
            `/api/reports/${reportId}/retry`,
            {
              expected_version: detail.version,
              expected_intent_status: watchlist.status,
            },
            async (answer) => {
              detail = { ...detail, statuses: { ...detail.statuses, watchlist: answer.watchlist } };
              ownerFeedback = { isError: false, text: answer.note || "Neuversuch vorgemerkt.", replicaOp: null };
            },
          ),
        },
        "Watchlist erneut versuchen",
      ),
      watchlist.can_dismiss && !confirmingDismiss && el(
        "button",
        {
          type: "button",
          class: "action",
          disabled: !canWrite,
          onclick: () => {
            confirmingDismiss = true;
            dismissChecked = false;
            draw();
          },
        },
        "Watchlist-Aktion verwerfen",
      ),
    );

    const dismissConfirm = confirmingDismiss
      ? el(
        "div",
        { class: "report-confirm-box", role: "group", "aria-label": "Watchlist-Aktion verwerfen" },
        el("p", null, "Die offene Watchlist-Aktion wird verworfen. Der gespeicherte Bericht bleibt erhalten."),
        el(
          "label",
          { class: "switch" },
          el("input", {
            type: "checkbox",
            "data-focus-key": "dismiss-confirm",
            checked: dismissChecked,
            disabled: !canWrite,
            onchange: (event) => {
              dismissChecked = Boolean(event.target.checked);
              draw();
            },
          }),
          "Ich bestätige das Verwerfen dieser Watchlist-Aktion.",
        ),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: !canWrite || !dismissChecked,
              onclick: () => runOwnerAction(
                `/api/reports/${reportId}/resolve`,
                { action: "dismiss", expected_version: detail.version, confirmed: true },
                async (answer) => {
                  confirmingDismiss = false;
                  dismissChecked = false;
                  detail = {
                    ...detail,
                    identity: answer.identity ?? detail.identity,
                    statuses: { ...detail.statuses, watchlist: answer.watchlist },
                  };
                  ownerFeedback = { isError: false, text: answer.note || "Aktion verworfen.", replicaOp: null };
                },
              ),
            },
            "Verwerfen bestätigen",
          ),
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: busy,
              onclick: () => {
                confirmingDismiss = false;
                dismissChecked = false;
                draw();
              },
            },
            "Abbrechen",
          ),
        ),
      )
      : null;

    const associateBox = candidates.length
      ? el(
        "div",
        { class: "report-resolve-box" },
        el("h4", null, "Mehrdeutige Zuordnung klären"),
        note("Wählen Sie ein bereits geprüftes, eindeutiges Instrument aus dem Katalog."),
        el(
          "label",
          null,
          "Geprüftes Instrument",
          el(
            "select",
            {
              "data-focus-key": "associate-select",
              disabled: !canWrite,
              onchange: (event) => {
                selectedInstrumentId = event.target.value;
                associateChecked = false;
                draw();
              },
            },
            el("option", { value: "", selected: !selectedInstrumentId }, "Bitte wählen …"),
            candidates.map((cand) => el(
              "option",
              { value: cand.instrument_id, selected: cand.instrument_id === selectedInstrumentId },
              `${cand.name} (${cand.symbol} · ${cand.venue} · ${cand.currency} · ${cand.isin})`,
            )),
          ),
        ),
        selectedInstrumentId && el(
          "label",
          { class: "switch" },
          el("input", {
            type: "checkbox",
            "data-focus-key": "associate-confirm",
            checked: associateChecked,
            disabled: !canWrite,
            onchange: (event) => {
              associateChecked = Boolean(event.target.checked);
              draw();
            },
          }),
          "Ich bestätige die Zuordnung dieses geprüften Instruments.",
        ),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: !canWrite || !selectedInstrumentId || !associateChecked,
              onclick: () => runOwnerAction(
                `/api/reports/${reportId}/resolve`,
                {
                  action: "associate_instrument",
                  instrument_id: selectedInstrumentId,
                  expected_version: detail.version,
                  confirmed: true,
                },
                async (answer) => {
                  selectedInstrumentId = "";
                  associateChecked = false;
                  detail = {
                    ...detail,
                    version: answer.version ?? detail.version,
                    identity: answer.identity ?? detail.identity,
                    statuses: {
                      ...detail.statuses,
                      replica: answer.replica_op ?? detail.statuses.replica,
                      watchlist: answer.watchlist,
                    },
                  };
                  ownerFeedback = { isError: false, text: answer.note || "Instrument zugeordnet.", replicaOp: null };
                },
              ),
            },
            "Instrument zuordnen",
          ),
        ),
      )
      : null;

    const deleteSection = el(
      "div",
      { class: "report-delete-zone" },
      el("h4", null, "Bericht löschen"),
      note(
        "Löscht ausschließlich diesen einzelnen Bericht auf hal und merkt eine inhaltsfreie Löschung in R2 vor. "
        + "Andere Berichte und die Google-Sheets-Watchlist bleiben unberührt.",
      ),
      !confirmingDelete && el(
        "div",
        { class: "report-actions" },
        el(
          "button",
          {
            type: "button",
            class: "action report-danger-outline",
            disabled: !canWrite,
            onclick: () => {
              confirmingDelete = true;
              deleteChecked = false;
              draw();
            },
          },
          "Bericht löschen",
        ),
      ),
      confirmingDelete && el(
        "div",
        { class: "report-confirm-box", role: "group", "aria-label": "Einzelnen Bericht löschen bestätigen" },
        el(
          "label",
          { class: "switch" },
          el("input", {
            type: "checkbox",
            "data-focus-key": "delete-confirm",
            checked: deleteChecked,
            disabled: !canWrite,
            onchange: (event) => {
              deleteChecked = Boolean(event.target.checked);
              draw();
            },
          }),
          "Ja, nur diesen Bericht auf hal und in R2 löschen (Watchlist bleibt unverändert).",
        ),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action report-danger",
              disabled: !canWrite || !deleteChecked,
              onclick: () => runOwnerAction(
                `/api/reports/${reportId}/delete`,
                { expected_version: detail.version, confirmed: true },
                async (answer) => {
                  deletedResult = answer;
                  detail = null;
                  clearOwnerDrafts();
                  clearPrivateCache();
                  invalidateWatchlistReports();
                  replaceHash(reportArchiveHref());
                  back.replaceChildren(el("a", { href: reportArchiveHref() }, "Zurück zu Berichte"));
                },
              ),
            },
            busy ? "Löschen …" : "Löschen bestätigen",
          ),
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: busy,
              onclick: () => {
                confirmingDelete = false;
                deleteChecked = false;
                draw();
              },
            },
            "Abbrechen",
          ),
        ),
      ),
    );

    return el(
      "section",
      { class: "report-owner-panel", "aria-label": "Besitzer-Aktionen" },
      el("h3", null, "Verwaltung & Synchronstatus (Besitzer)"),
      !session.writerEnabled && el(
        "p",
        { class: "notice" },
        "Schreibzugriff pausiert: Status kann geprüft, Änderungen können derzeit nicht gespeichert werden.",
      ),
      feedbackNode,
      statusActions,
      dismissConfirm,
      associateBox,
      deleteSection,
    );
  }

  /** Render the current report detail (or post-deletion confirmation). */
  function draw() {
    const activeEl = typeof document !== "undefined" ? document.activeElement : null;
    const focusKey = activeEl && body.contains?.(activeEl) ? activeEl.getAttribute?.("data-focus-key") : null;
    if (deletedResult) {
      const replica = deletedResult.replica_op ?? {};
      body.replaceChildren(
        el("h2", null, "Bericht gelöscht"),
        el(
          "p",
          { class: "notice", role: "status" },
          deletedResult.note || "Der Bericht wurde lokal gelöscht. Die Watchlist im Sheet blieb unverändert.",
        ),
        statusList([
          {
            name: "Lokaler Speicher",
            key: "cancelled",
            badge: "Gelöscht",
            label: "Eintrag wurde aus dem lokalen Archiv entfernt.",
            reason: null,
          },
          replicaStatusView(replica),
        ]),
        el(
          "div",
          { class: "report-actions" },
          el("a", { class: "action", href: reportArchiveHref() }, "Zum Berichtsarchiv"),
        ),
      );
      return;
    }
    if (!detail) return;

    const listing = detail.listing ?? {};
    const identityLabel = detail.identity?.status === "verified" ? "Geprüft" : "Vorläufig (ungeprüft)";
    const statuses = detail.statuses ?? {};
    const listingMeta = [listing.symbol, listing.venue, listing.currency, listing.isin].filter(Boolean).join(" · ");
    const revisions = Array.isArray(detail.dcf_revisions) ? detail.dcf_revisions : [];
    const active = activeScenario();
    const revNode = revisionsSection(reportId, revisions, active.revision?.revision_number ?? null);

    const picker = revisions.length
      ? el(
        "div",
        { class: "report-revision-picker" },
        el(
          "label",
          null,
          "Szenario-Stand",
          el(
            "select",
            {
              "data-focus-key": "revision-picker",
              onchange: (event) => {
                selectedKey = event.target.value;
                revisionWarning = null;
                replaceHash(
                  selectedKey === BASE_OPTION
                    ? reportDetailHref(reportId)
                    : reportDetailHref(reportId, Number(selectedKey)),
                );
                draw();
              },
            },
            el(
              "option",
              { value: BASE_OPTION, selected: selectedKey === BASE_OPTION },
              `Basis-Einschätzung (${formatIsoDe(detail.timestamps?.as_of)})`,
            ),
            revisions.map((rev) => el(
              "option",
              {
                value: String(rev.revision_number),
                selected: selectedKey === String(rev.revision_number),
              },
              `Revision ${rev.revision_number} · ${formatIsoDe(rev.calculated_at)}`,
            )),
          ),
        ),
        note(active.dateLabel),
      )
      : null;

    const ownerPanel = buildOwnerControls();

    body.replaceChildren(...[
      el("h2", null, listing.name || listing.symbol || "Gespeicherter Bericht"),
      note([detail.origin_label, listingMeta].filter(Boolean).join(" · ")),
      sessionExpired && el(
        "p",
        { class: "notice", role: "alert" },
        "Die Besitzer-Sitzung ist abgelaufen. Bitte erneut anmelden, um Änderungen auszuführen. ",
        el("a", { href: LOGIN_PATH }, "Anmelden"),
      ),
      revisionWarning && el("p", { class: "notice", role: "status" }, revisionWarning),
      picker,
      el(
        "div",
        { class: "report-actions" },
        el("a", { class: "action", href: active.pdfHref }, active.pdfLabel),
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
      scenariosSection(active.scenarios, active.origin),
      revNode,
      el("h3", null, "Quellen"),
      sourcesList(detail.sources),
      ownerPanel,
    ].filter(Boolean));
    restoreFocus(focusKey);
  }

  unsubSession = onReportSessionChange(() => {
    if (!container.isConnected) {
      unsubSession?.();
      unsubClear?.();
      return;
    }
    if (getReportSession().owner) sessionExpired = false;
    else clearOwnerDrafts();
    draw();
  });
  unsubClear = onPrivateClear(() => {
    if (!container.isConnected) {
      unsubSession?.();
      unsubClear?.();
      return;
    }
    clearOwnerDrafts();
    draw();
  });

  const requested = parseRequestedRevision(query);
  api(`/api/reports/${reportId}`)
    .then((loaded) => {
      if (!container.isConnected) return;
      detail = loaded;
      if (requested.present) {
        if (!requested.invalid && findRevision(detail.dcf_revisions, requested.number)) {
          selectedKey = String(requested.number);
        } else {
          selectedKey = BASE_OPTION;
          revisionWarning = "Die angeforderte Revision ist nicht verfügbar; die Basis-Einschätzung wird angezeigt.";
        }
      }
      draw();
    })
    .catch((error) => {
      if (!container.isConnected) return;
      body.replaceChildren(
        el("p", { class: "notice" }, error.message || "Bericht konnte nicht geladen werden."),
      );
    });

  return container;
}
