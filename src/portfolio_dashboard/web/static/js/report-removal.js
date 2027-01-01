/**
 * Owner-only removal decision prompts after confirmed external Watchlist removals (#550).
 *
 * Never shown to private readers or in demo mode. Never defaults to deletion, keeps Google Sheets
 * untouched, shows pending R2 cleanup and stale/blocked conflict states, and clears all state on sign-out.
 */
import { api, buildQuery, clearPrivateCache, post } from "./api.js";
import { el } from "./dom.js";
import {
  LOGIN_PATH,
  getReportSession,
  loadReportSession,
  onPrivateClear,
  onReportSessionChange,
  reportWriteHeaders,
} from "./report-session.js";
import { formatIsoDe, reportDetailHref } from "./report-status.js";
import { note } from "./view.js";
import { invalidateWatchlistReports } from "./watchlist.js";

const DECISIONS_PATH = "/api/reports/removal-decisions";
const SCOPE_TEXT = "hal und R2";

let clearEpoch = 0;
const decisionListeners = new Set();

onPrivateClear(() => {
  clearEpoch += 1;
});

/** Notify mounted removal-decision banners/views after a decision changes pending items. */
function notifyDecisionsChanged() {
  for (const listener of [...decisionListeners]) listener();
}

/** Derive a concise human-readable name for one removal question. */
export function questionDisplayName(question) {
  const reports = Array.isArray(question?.affected_reports) ? question.affected_reports : [];
  const names = [...new Set(
    reports
      .map((item) => (typeof item?.name === "string" && item.name.trim() ? item.name.trim() : null))
      .filter(Boolean),
  )];
  if (names.length === 1) return names[0];
  if (names.length > 1) return names.join(", ");
  const fallback = [question?.symbol, question?.venue, question?.currency].filter(Boolean).join(" · ");
  return fallback || "Entfernter Watchlist-Wert";
}

/** Format the report count in natural German. */
export function reportCountLabel(count) {
  return count === 1 ? "1 Bericht" : `${count} Berichte`;
}

/** Build the server payload for keep, dismiss or explicit delete on one removal question. */
function buildDecisionPayload(question, action) {
  const reportIds = Array.isArray(question.affected_report_ids) ? [...question.affected_report_ids] : [];
  const payload = {
    action,
    membership_loss_key: question.membership_loss_key,
    report_ids: reportIds,
    confirmed: true,
  };
  if (action === "delete") {
    const versions = {};
    for (const item of question.affected_reports ?? []) {
      if (item?.report_id && Number.isInteger(item.version)) versions[item.report_id] = item.version;
    }
    payload.versions = versions;
  }
  return payload;
}

/** Notify session state after an expired owner cookie (HTTP 401). */
async function handleExpiredSession() {
  await loadReportSession({ force: true });
}

/**
 * Create the full interactive owner-only removal decisions section for `#/berichte`.
 *
 * @param {object} [options]
 * @param {function(): void} [options.onChanged] Called after a confirmed decision changes archive data.
 * @returns {{element: Element, refresh: function(): Promise<void>}} Section node and manual reload handle.
 */
export function createRemovalDecisionsSection({ onChanged = () => {} } = {}) {
  const section = el("section", { class: "report-removal-section", hidden: true, "aria-label": "Entfernungsrückfragen" });
  let items = [];
  let includeDeferred = false;
  let loading = false;
  let loadError = null;
  let feedback = null; // { isError, text, replicaOps }
  let busyId = null;
  let confirmingDeleteId = null;
  let confirmDeleteChecked = false;
  let sessionExpired = false;
  let requestSeq = 0;
  let seenConnected = false;
  let unsubClear = null;
  let unsubSession = null;

  /** Restore focus to the active control after replacing section contents. */
  function restoreFocus(focusKey) {
    if (!focusKey || typeof section.querySelector !== "function") return;
    const match = section.querySelector(`[data-focus-key="${focusKey}"]`);
    if (match && !match.disabled && typeof match.focus === "function") match.focus();
  }

  /** Stop listening to session and sign-out events once the mounted section leaves the page. */
  function maybeCleanup() {
    if (section.isConnected) {
      seenConnected = true;
      return false;
    }
    if (seenConnected) {
      unsubClear?.();
      unsubSession?.();
      return true;
    }
    return false;
  }

  /** Drop any private in-memory state when the owner signs out. */
  function clearLocal({ keepExpired = false } = {}) {
    items = [];
    loadError = null;
    feedback = null;
    busyId = null;
    confirmingDeleteId = null;
    confirmDeleteChecked = false;
    loading = false;
    if (!keepExpired) sessionExpired = false;
    draw();
  }

  unsubClear = onPrivateClear(() => {
    if (maybeCleanup()) return;
    clearLocal();
  });

  /** Submit keep, dismiss (defer) or explicitly confirmed delete to the backend. */
  async function submitDecision(question, action) {
    if (busyId) return;
    const session = getReportSession();
    if (!session.canWrite) {
      feedback = {
        isError: true,
        text: session.owner
          ? "Schreibzugriff ist derzeit pausiert."
          : "Sitzung abgelaufen. Bitte erneut anmelden.",
        replicaOps: [],
      };
      draw();
      return;
    }
    if (action === "delete" && !confirmDeleteChecked) return;

    const myEpoch = clearEpoch;
    busyId = question.question_id;
    feedback = null;
    draw();
    try {
      const answer = await post(
        `${DECISIONS_PATH}/${question.question_id}`,
        buildDecisionPayload(question, action),
        reportWriteHeaders(),
      );
      if (myEpoch !== clearEpoch) return;
      confirmingDeleteId = null;
      confirmDeleteChecked = false;
      const replicaOps = Array.isArray(answer.replica_ops) ? answer.replica_ops : [];
      if (action === "delete") {
        clearPrivateCache();
        invalidateWatchlistReports();
      }
      feedback = {
        isError: false,
        text: answer.note || "Entscheidung wurde gespeichert.",
        replicaOps,
      };
      notifyDecisionsChanged();
      onChanged();
      await load();
    } catch (error) {
      if (myEpoch !== clearEpoch) return;
      if (error.status === 401) {
        sessionExpired = true;
        await handleExpiredSession();
        return;
      }
      feedback = {
        isError: true,
        text: error.message || "Entscheidung konnte nicht gespeichert werden.",
        replicaOps: [],
      };
      if (error.status === 409) {
        await load();
        notifyDecisionsChanged();
      }
    } finally {
      if (myEpoch === clearEpoch) {
        busyId = null;
        draw();
      }
    }
  }

  /** Render one question card with Behalten, Später and separate explicit deletion confirmation. */
  function renderCard(question) {
    const reports = Array.isArray(question.affected_reports) ? question.affected_reports : [];
    const count = reports.length || (Array.isArray(question.affected_report_ids) ? question.affected_report_ids.length : 0);
    const name = questionDisplayName(question);
    const session = getReportSession();
    const isBusy = busyId === question.question_id;
    const isConfirming = confirmingDeleteId === question.question_id;
    const deleteBlocked = !question.can_delete || !session.canWrite || isBusy;

    const reportLinks = reports.length
      ? el(
        "ul",
        { class: "facts report-removal-links" },
        reports.map((item) => {
          const href = reportDetailHref(item.report_id);
          const label = [item.name || item.symbol, formatIsoDe(item.completed_at)].filter(Boolean).join(" · ");
          return el("li", null, href ? el("a", { href }, label) : label);
        }),
      )
      : null;

    const confirmBox = el("input", {
      type: "checkbox",
      "data-focus-key": `confirm-${question.question_id}`,
      checked: confirmDeleteChecked,
      disabled: deleteBlocked,
      onchange: (event) => {
        confirmDeleteChecked = Boolean(event.target.checked);
        draw();
      },
    });

    const confirmation = isConfirming
      ? el(
        "div",
        { class: "report-confirm-box", role: "group", "aria-label": "Löschen bestätigen" },
        el(
          "p",
          null,
          count === 1
            ? `Es wird ausschließlich dieser 1 Bericht auf ${SCOPE_TEXT} gelöscht. `
            + "Die Google-Sheets-Watchlist bleibt unverändert. Der R2-Abgleich wird als ausstehende Löschung vorgemerkt."
            : `Es werden ausschließlich diese ${reportCountLabel(count)} auf ${SCOPE_TEXT} gelöscht. `
            + "Die Google-Sheets-Watchlist bleibt unverändert. Der R2-Abgleich wird als ausstehende Löschung vorgemerkt.",
        ),
        el(
          "label",
          { class: "switch" },
          confirmBox,
          `Ich bestätige das Löschen (${reportCountLabel(count)} · ${SCOPE_TEXT}).`,
        ),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action report-danger",
              disabled: deleteBlocked || !confirmDeleteChecked,
              onclick: () => submitDecision(question, "delete"),
            },
            isBusy ? "Löschen …" : "Löschen bestätigen",
          ),
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: isBusy,
              onclick: () => {
                confirmingDeleteId = null;
                confirmDeleteChecked = false;
                draw();
              },
            },
            "Abbrechen",
          ),
        ),
      )
      : null;

    return el(
      "article",
      { class: "report-removal-card", "data-question-id": question.question_id },
      el("h3", null, "Auch die Berichte löschen?"),
      el(
        "p",
        null,
        el("strong", null, name),
        ` · ${reportCountLabel(count)} · Umfang: ${SCOPE_TEXT}.`,
      ),
      note(
        "Dieser Wert wurde nach einer bestätigten Prüfung nicht mehr auf der Watchlist gefunden. "
        + "Die Berichte bleiben erhalten, bis Sie ausdrücklich entscheiden. Die Watchlist im Sheet wird nicht verändert.",
      ),
      question.deferred && el("p", { class: "badge", "data-state": "pending" }, "Zurückgestellt (Später)"),
      question.membership_ambiguous && el(
        "p",
        { class: "notice", role: "status" },
        "Mehrdeutige Watchlist-Zuordnung erkannt – Löschen ist derzeit gesperrt.",
      ),
      !question.can_delete && question.blocked_reason && el(
        "p",
        { class: "notice", role: "status" },
        question.blocked_reason,
      ),
      reportLinks,
      el(
        "div",
        { class: "report-actions" },
        el(
          "button",
          {
            type: "button",
            class: "action",
            disabled: !session.canWrite || isBusy,
            onclick: () => submitDecision(question, "keep"),
          },
          "Behalten",
        ),
        !question.deferred && el(
          "button",
          {
            type: "button",
            class: "action",
            disabled: !session.canWrite || isBusy,
            onclick: () => submitDecision(question, "dismiss"),
          },
          "Später",
        ),
        !isConfirming && el(
          "button",
          {
            type: "button",
            class: "action report-danger-outline",
            disabled: deleteBlocked,
            onclick: () => {
              confirmingDeleteId = question.question_id;
              confirmDeleteChecked = false;
              draw();
            },
          },
          "Berichte löschen",
        ),
      ),
      confirmation,
    );
  }

  /** Render the current removal-decisions state inside `section`. */
  function draw() {
    if (section.isConnected) seenConnected = true;
    const active = typeof document !== "undefined" ? document.activeElement : null;
    const focusKey = active && section.contains?.(active) ? active.getAttribute?.("data-focus-key") : null;
    const session = getReportSession();
    if (!session.enabled) {
      section.hidden = true;
      section.replaceChildren();
      return;
    }
    if (!session.owner) {
      if (!sessionExpired) {
        section.hidden = true;
        section.replaceChildren();
        return;
      }
      section.hidden = false;
      section.replaceChildren(
        el(
          "div",
          { class: "notice report-feedback", role: "alert" },
          el("p", null, "Die Besitzer-Sitzung ist abgelaufen. Bitte erneut anmelden, um Entfernungsrückfragen zu bearbeiten."),
          el("a", { class: "action", href: LOGIN_PATH }, "Erneut anmelden"),
        ),
      );
      return;
    }
    const shouldShow = Boolean(loading || loadError || feedback || items.length || includeDeferred);
    if (!shouldShow) {
      section.hidden = true;
      section.replaceChildren();
      return;
    }
    section.hidden = false;
    const toggle = el(
      "label",
      { class: "switch report-deferred-toggle" },
      el("input", {
        type: "checkbox",
        "data-focus-key": "include-deferred",
        checked: includeDeferred,
        disabled: loading,
        onchange: (event) => {
          includeDeferred = Boolean(event.target.checked);
          load();
        },
      }),
      "Zurückgestellte Rückfragen („Später“) anzeigen",
    );

    const feedbackNode = feedback
      ? el(
        "div",
        {
          class: feedback.isError ? "notice report-feedback" : "report-feedback",
          role: feedback.isError ? "alert" : "status",
        },
        el("p", null, feedback.text),
        feedback.isError && !session.owner && el("a", { class: "action", href: LOGIN_PATH }, "Erneut anmelden"),
        feedback.replicaOps.length > 0 && el(
          "ul",
          { class: "facts" },
          feedback.replicaOps.map((op) => el(
            "li",
            null,
            el("span", { class: "badge", "data-state": op.status === "acked" ? "present" : "pending" }, op.label || op.status),
            ` · R2-Bereinigung (${op.op_type === "delete" ? "Löschung" : op.op_type})`,
          )),
        ),
      )
      : null;

    section.replaceChildren(...[
      el(
        "div",
        { class: "report-section-head" },
        el("h2", null, "Entfernungsrückfragen"),
        el(
          "button",
          { type: "button", class: "action", disabled: loading, onclick: () => load() },
          loading ? "Prüfen …" : "Status neu laden",
        ),
      ),
      toggle,
      !session.writerEnabled && el(
        "p",
        { class: "notice" },
        "Der Schreibzugriff ist derzeit pausiert. Entscheidungen können erst nach Aktivierung gespeichert werden.",
      ),
      feedbackNode,
      loading && note("Entfernungsrückfragen werden geladen …"),
      loadError && el("p", { class: "notice", role: "alert" }, loadError),
      !loading && !loadError && !items.length && includeDeferred && note("Keine offenen oder zurückgestellten Rückfragen."),
      ...items.map(renderCard),
    ].filter(Boolean));
    restoreFocus(focusKey);
  }

  /** Load pending (and optionally deferred) removal decisions for the authenticated owner. */
  async function load() {
    const session = getReportSession();
    if (!session.enabled || !session.owner) {
      draw();
      return;
    }
    const myEpoch = clearEpoch;
    requestSeq += 1;
    const seq = requestSeq;
    loading = true;
    loadError = null;
    draw();
    try {
      const url = includeDeferred ? buildQuery(DECISIONS_PATH, { include_deferred: "true" }) : DECISIONS_PATH;
      const answer = await api(url);
      if (myEpoch !== clearEpoch || seq !== requestSeq) return;
      items = Array.isArray(answer.items) ? answer.items : [];
      if (confirmingDeleteId && !items.some((q) => q.question_id === confirmingDeleteId)) {
        confirmingDeleteId = null;
        confirmDeleteChecked = false;
      }
    } catch (error) {
      if (myEpoch !== clearEpoch || seq !== requestSeq) return;
      if (error.status === 401) {
        items = [];
        sessionExpired = true;
        await handleExpiredSession();
        return;
      }
      if (error.status === 404) {
        items = [];
        loadError = null;
      } else {
        loadError = error.message || "Entfernungsrückfragen konnten nicht geladen werden.";
      }
    } finally {
      if (myEpoch === clearEpoch && seq === requestSeq) {
        loading = false;
        draw();
      }
    }
  }

  unsubSession = onReportSessionChange((session) => {
    if (maybeCleanup()) return;
    if (session.enabled && session.owner) {
      sessionExpired = false;
      load();
    } else {
      clearLocal({ keepExpired: sessionExpired });
    }
  });
  draw();
  if (getReportSession().enabled && getReportSession().owner) load();

  return { element: section, refresh: load };
}

/**
 * Mount the compact owner-only banner that surfaces pending removal decisions on the next visit.
 *
 * Keeps destructive deletion inside `#/berichte` so a top banner never defaults to or triggers deletion.
 *
 * @param {Element} container Banner container node (`#report-removal-banner`).
 * @returns {function(): void} Cleanup callback.
 */
export function mountRemovalBanner(container) {
  let items = [];
  let loadError = null;
  let lastOwnerKey = null;
  let requestSeq = 0;

  /** Hide and empty the banner immediately. */
  function hide() {
    container.hidden = true;
    container.replaceChildren();
  }

  /** Render the current compact banner state. */
  function draw() {
    const session = getReportSession();
    if (!session.enabled || !session.owner || (!items.length && !loadError)) {
      hide();
      return;
    }
    container.hidden = false;
    if (loadError) {
      container.replaceChildren(
        el("span", { class: "report-removal-banner-text", role: "status" }, loadError),
        el("button", { type: "button", class: "report-bar-action", onclick: () => load() }, "Erneut prüfen"),
      );
      return;
    }
    const first = items[0];
    const name = questionDisplayName(first);
    const count = first.affected_reports?.length || first.affected_report_ids?.length || 0;
    const extra = items.length > 1 ? ` (+${items.length - 1} weitere)` : "";
    container.replaceChildren(
      el(
        "span",
        { class: "report-removal-banner-text", role: "status" },
        el("strong", null, "Auch die Berichte löschen? "),
        `${name} · ${reportCountLabel(count)} · Umfang: ${SCOPE_TEXT}${extra}`,
      ),
      el("a", { class: "report-bar-link", href: "#/berichte" }, "Prüfen & entscheiden"),
    );
  }

  /** Fetch pending removal decisions when the authenticated owner visits the app. */
  async function load() {
    const session = getReportSession();
    if (!session.enabled || !session.owner) {
      items = [];
      loadError = null;
      hide();
      return;
    }
    const myEpoch = clearEpoch;
    requestSeq += 1;
    const seq = requestSeq;
    loadError = null;
    try {
      const answer = await api(DECISIONS_PATH);
      if (myEpoch !== clearEpoch || seq !== requestSeq) return;
      items = Array.isArray(answer.items) ? answer.items : [];
    } catch (error) {
      if (myEpoch !== clearEpoch || seq !== requestSeq) return;
      if (error.status === 401 || error.status === 404) {
        items = [];
        loadError = null;
      } else {
        items = [];
        loadError = error.message || "Entfernungsrückfragen konnten nicht geprüft werden.";
      }
    }
    draw();
  }

  const unsubSession = onReportSessionChange((session) => {
    const ownerKey = session.enabled && session.owner ? "owner" : "none";
    if (ownerKey === "none") {
      lastOwnerKey = ownerKey;
      items = [];
      loadError = null;
      hide();
      return;
    }
    if (ownerKey !== lastOwnerKey) {
      lastOwnerKey = ownerKey;
      load();
    }
  });
  const unsubClear = onPrivateClear(() => {
    lastOwnerKey = "none";
    items = [];
    loadError = null;
    hide();
  });

  const unsubDecisions = () => {
    load();
  };
  decisionListeners.add(unsubDecisions);

  draw();
  if (getReportSession().enabled && getReportSession().owner) {
    lastOwnerKey = "owner";
    load();
  }
  return () => {
    unsubSession();
    unsubClear();
    decisionListeners.delete(unsubDecisions);
  };
}
